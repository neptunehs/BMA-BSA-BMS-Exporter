"""
FBX Interpreter — converts parsed FBXElem tree into typed Python data classes.

Coordinates: FBX native Y-up throughout. No axis conversion.
Bind matrix: inv(world_bind) stored in D3D column-major format.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from .fbx_parse import FBXElem, parse as fbx_parse
from . import data_types as dt
from .mathutils_lite import Matrix4, Vector3


# ── FBX element helper functions ─────────────────────────────────

def elem_find_first(elem: FBXElem, elem_id: bytes) -> Optional[FBXElem]:
    """Find first child element with given id."""
    for child in elem.elems:
        if child.id == elem_id:
            return child
    return None


def elem_find_all(elem: FBXElem, elem_id: bytes) -> List[FBXElem]:
    """Find all child elements with given id."""
    return [child for child in elem.elems if child.id == elem_id]


def elem_prop_first(elem: FBXElem) -> Any:
    """Return first property of element, or None."""
    return elem.props[0] if elem.props else None


def elem_uuid(elem: Optional[FBXElem]) -> Optional[int]:
    """Extract int64 UID from a node element (first property)."""
    if elem is not None and elem.props:
        return int(elem.props[0])
    return None


def elem_name_class(elem: Optional[FBXElem]) -> Tuple[str, str]:
    """Extract (name, class) from a node element (props 1 and 2).

    FBX stores name and class combined: props[1] = "name\\0\\x01class".
    After parsing, props[1] may be the tag (e.g. b'Model') and
    props[2] the subtype, or props[1] name + props[2] class separately.
    """
    if elem is None or len(elem.props) < 2:
        return ("", "")
    p1 = elem.props[1]
    p2 = elem.props[2] if len(elem.props) >= 3 else b''
    # Try splitting combined format first
    if isinstance(p1, bytes):
        raw = p1
        sep = b'\x00\x01'
        if sep in raw:
            parts = raw.split(sep, 1)
            return (parts[0].decode("utf-8", errors="replace"), parts[1].decode("utf-8", errors="replace"))
        # Try null byte separator
        if b'\x00' in raw:
            parts = raw.split(b'\x00', 1)
            name = parts[0].decode("utf-8", errors="replace").strip('\x00').strip()
            cls = parts[1].decode("utf-8", errors="replace").strip('\x00').strip() if parts[1:] else ""
            if cls:
                return (name, cls)
        # Single bytes string - decode as name
        name = raw.decode("utf-8", errors="replace").strip('\x00').strip()
        cls_raw = p2 if isinstance(p2, bytes) else str(p2).encode()
        cls = cls_raw.decode("utf-8", errors="replace").strip('\x00').strip() if cls_raw else ""
        return (name, cls)
    return (str(p1), str(p2))


# ── Data Classes ──────────────────────────────────────────────────

@dataclass
class FBXBone:
    name: str
    parent_idx: int
    bind_matrix: List[float]          # LOCAL (parent-relative) bind, 16 floats row-major
    bind_matrix_world: List[float]    # WORLD bind, 16 floats row-major
    head: Tuple[float, float, float]
    tail: Tuple[float, float, float]


@dataclass
class FBXSkeleton:
    bones: List[FBXBone] = field(default_factory=list)


@dataclass
class FBXMeshData:
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    normals: List[Tuple[float, float, float]] = field(default_factory=list)
    uvs: List[Tuple[float, float]] = field(default_factory=list)
    faces: List[Tuple[int, int, int]] = field(default_factory=list)  # triangle faces


@dataclass
class FBXSkinData:
    bone_indices: List[List[int]] = field(default_factory=list)   # per-vertex bone indices
    weights_dword: List[int] = field(default_factory=list)        # per-vertex packed DWORD


@dataclass
class FBXAnimFrame:
    data: Dict[str, Tuple[float, float, float, float, float, float, float]] = field(default_factory=dict)
    # bone_name → (qx, qy, qz, qw, tx, ty, tz)


@dataclass
class FBXAnimation:
    frames: List[FBXAnimFrame] = field(default_factory=list)
    bone_names: List[str] = field(default_factory=list)


# ── FBXInterpreter ────────────────────────────────────────────────

class FBXInterpreter:
    """Interprets a parsed FBXElem tree into typed data classes."""

    def __init__(self, root: FBXElem, fbx_version: int):
        self._root = root
        self._fbx_version = fbx_version
        self._objects: Dict[int, FBXElem] = {}       # uid → FBXElem
        self._objects_by_uuid = self._objects        # alias for external code
        self._connections: List[Tuple[str, int, int, str]] = []  # (type, src, dst, prop)

        # Populate objects and connections
        objects_elem = elem_find_first(root, b'Objects')
        if objects_elem:
            for obj in objects_elem.elems:
                if obj.props and isinstance(obj.props[0], (int, np.integer)):
                    uid = int(obj.props[0])
                    self._objects[uid] = obj

        conns_elem = elem_find_first(root, b'Connections')
        if conns_elem:
            for c in conns_elem.elems:
                if len(c.props) >= 3:
                    p0 = elem_prop_first(c)
                    ctype = "OO" if (isinstance(p0, str) and p0 == "OO") or (isinstance(p0, bytes) and p0 == b"OO") else "OP"
                    src = int(c.props[1]) if isinstance(c.props[1], (int, np.integer)) else 0
                    dst = int(c.props[2]) if isinstance(c.props[2], (int, np.integer)) else 0
                    prop = c.props[3] if len(c.props) >= 4 else ""
                    self._connections.append((ctype, src, dst, prop))

    # ── Skeleton Extraction ──────────────────────────────────────

    def extract_skeleton(self) -> FBXSkeleton:
        """Build skeleton hierarchy from FBX objects + connections."""
        bone_uuids: List[int] = []
        bone_names: Dict[int, str] = {}
        bone_parents: Dict[int, int] = {}
        world_bind_matrices: Dict[int, Matrix4] = {}

        # Step 1: Find all LimbNode nodes (bones)
        # Mixamo FBX has both Model (id=b'Model', class=LimbNode) and
        # NodeAttribute (id=b'NodeAttribute', class=LimbNode) nodes.
        # Only Model nodes represent actual bones — skip NodeAttribute duplicates.
        for uid, obj in self._objects.items():
            if obj.id != b'Model':
                continue
            if len(obj.props) >= 3:
                p2 = obj.props[2]
                if isinstance(p2, bytes):
                    cls = p2.decode("utf-8", errors="replace").strip('\x00').strip()
                    if cls == "LimbNode":
                        name_raw = obj.props[1] if len(obj.props) >= 2 else b''
                        name = name_raw.decode("utf-8", errors="replace").strip('\x00').strip() if isinstance(name_raw, bytes) else str(name_raw)
                        sep_idx = name.find('\x00\x01')
                        if sep_idx >= 0:
                            name = name[:sep_idx]
                        elif '\x00' in name:
                            name = name.split('\x00')[0]
                        bone_uuids.append(uid)
                        bone_names[uid] = name

        # Step 2: Build parent-child relationships from connections
        # FBX Model→Model OO connections: child(src) → parent(dst)
        for ctype, src, dst, prop in self._connections:
            if ctype == "OO" and src in bone_names and dst in bone_names:
                bone_parents[src] = dst  # src is child of dst

        # Step 3: Find BindPose matrices
        # Mixamo FBX uses id=b'Pose' with props[2]=b'BindPose'
        for uid, obj in self._objects.items():
            if obj.id != b'Pose':
                continue
            p2 = obj.props[2] if len(obj.props) >= 3 and isinstance(obj.props[2], bytes) else b''
            if p2 != b'BindPose':
                continue
            for pose_node in obj.elems:
                    node_id = elem_uuid(elem_find_first(pose_node, b'Node'))
                    matrix_elem = elem_find_first(pose_node, b'Matrix')
                    if node_id is not None and matrix_elem and matrix_elem.props:
                        flat = list(matrix_elem.props[0])
                        world_bind_matrices[node_id] = Matrix4.from_list(flat)

        # Step 4: Order bones (parents before children)
        # Preserve original FBX Model node order (deterministic).
        ordered_uuids = []
        remaining = list(bone_uuids)  # list preserves insertion order from self._objects
        processed = set()
        while remaining:
            for i, uid in enumerate(remaining):
                parent = bone_parents.get(uid)
                if parent is None or parent in processed:
                    ordered_uuids.append(uid)
                    processed.add(uid)
                    remaining.pop(i)
                    break
            else:
                break  # safety: circular parentage

        # Step 5: Create bone list
        name_to_idx: Dict[int, int] = {}
        bones_list: List[FBXBone] = []

        for uid in ordered_uuids:
            bname = bone_names.get(uid, f"bone_{uid}")
            parent_idx = -1
            parent_uid = bone_parents.get(uid)
            if parent_uid is not None and parent_uid in name_to_idx:
                parent_idx = name_to_idx[parent_uid]

            world_bind = world_bind_matrices.get(uid, Matrix4.identity())

            # Compute local bind: local = inv(parent_world) × child_world
            if parent_idx >= 0 and ordered_uuids[parent_idx] in world_bind_matrices:
                parent_world = world_bind_matrices[ordered_uuids[parent_idx]]
                parent_inv = parent_world.inverted_safe()
                local_bind = parent_inv @ world_bind
            else:
                local_bind = world_bind

            # Extract head/tail
            tx, ty, tz = world_bind.to_translation()
            m = world_bind._m.reshape(4, 4)
            tz_x = float(m[2, 0])
            tz_y = float(m[2, 1])
            tz_z = float(m[2, 2])
            bone_len = math.sqrt(tz_x * tz_x + tz_y * tz_y + tz_z * tz_z)
            if bone_len < 0.001:
                bone_len = 5.0

            head = (float(tx), float(ty), float(tz))
            tail = (float(tx + tz_x * bone_len), float(ty + tz_y * bone_len), float(tz + tz_z * bone_len))

            bone = FBXBone(
                name=bname,
                parent_idx=parent_idx,
                bind_matrix=local_bind.to_list(),
                bind_matrix_world=world_bind.to_list(),
                head=head,
                tail=tail,
            )
            name_to_idx[uid] = len(bones_list)
            bones_list.append(bone)

        # Build uuid→index map. Some FBX files use NodeAttribute UUIDs in
        # cluster→bone connections instead of Model UUIDs.
        self._bone_name_to_idx: Dict[int, int] = dict(name_to_idx)  # Model uid→idx
        for uid, obj in self._objects.items():
            if obj.id == b'NodeAttribute':
                p2 = obj.props[2] if len(obj.props) >= 3 and isinstance(obj.props[2], bytes) else b''
                if p2 == b'LimbNode':
                    # Find which bone this NodeAttribute belongs to via OO connection
                    for ctype2, src2, dst2, prop2 in self._connections:
                        if ctype2 == "OO" and src2 == uid and dst2 in name_to_idx:
                            self._bone_name_to_idx[uid] = name_to_idx[dst2]
                            break
                        elif ctype2 == "OO" and dst2 == uid and src2 in name_to_idx:
                            self._bone_name_to_idx[uid] = name_to_idx[src2]
                            break

        self._bone_name_to_idx_by_name: Dict[str, int] = {}   # name→idx
        for bi, b in enumerate(bones_list):
            self._bone_name_to_idx_by_name[b.name] = bi
        self._objects_by_uuid = self._objects  # alias for external code
        self._skeleton = FBXSkeleton(bones=bones_list)
        return self._skeleton

    # ── Mesh + Skin Extraction ──────────────────────────────────

    def extract_mesh(self) -> FBXMeshData:
        """Extract geometry data from ALL FBX meshes (merged)."""
        mesh_data = FBXMeshData()

        geom_elems = [(uid, obj) for uid, obj in self._objects.items() if obj.id == b'Geometry']
        if not geom_elems:
            return mesh_data

        for gi, (uid, geom_elem) in enumerate(geom_elems):
            vert_offset = len(mesh_data.positions)
            geom_vert_count = 0

            # Read vertex positions
            verts_elem = elem_find_first(geom_elem, b'Vertices')
            if verts_elem and verts_elem.props:
                flat = verts_elem.props[0]
                for i in range(0, len(flat), 3):
                    mesh_data.positions.append((float(flat[i]), float(flat[i+1]), float(flat[i+2])))
                geom_vert_count = len(flat) // 3

            # Read polygon indices (triangulate, with vertex offset)
            poly_elem = elem_find_first(geom_elem, b'PolygonVertexIndex')
            if poly_elem and poly_elem.props:
                indices = [int(x) for x in poly_elem.props[0]]
                face_start = 0
                for i, idx in enumerate(indices):
                    if idx < 0:
                        poly = indices[face_start:i] + [(-idx) - 1]
                        for j in range(1, len(poly) - 1):
                            mesh_data.faces.append((poly[0] + vert_offset, poly[j] + vert_offset, poly[j + 1] + vert_offset))
                        face_start = i + 1

            # Read normals (per-vertex for this geometry)
            self._extract_layer_element(geom_elem, b'LayerElementNormal', mesh_data, 'normals', geom_vert_count)

            # Read UVs (per-vertex for this geometry)
            self._extract_layer_element(geom_elem, b'LayerElementUV', mesh_data, 'uvs', geom_vert_count)

        return mesh_data

    def _extract_layer_element(self, geom_elem, elem_id, mesh_data, attr, geom_vert_count=0):
        """Extract per-vertex attribute from a LayerElement, handling one geometry node."""
        layer = elem_find_first(geom_elem, elem_id)
        if layer is None:
            return

        mapping = elem_prop_first(elem_find_first(layer, b'MappingInformationType'))
        ref = elem_prop_first(elem_find_first(layer, b'ReferenceInformationType'))
        direct_names = [b'Normals', b'Direct'] if attr == 'normals' else [b'UV', b'Direct']
        index_names = [b'NormalsIndex', b'Indexes'] if attr == 'normals' else [b'UVIndex', b'Indexes']
        direct_elem = None
        for dn in direct_names:
            direct_elem = elem_find_first(layer, dn)
            if direct_elem is not None:
                break
        index_elem = None
        if ref == b'IndexToDirect':
            for inn in index_names:
                index_elem = elem_find_first(layer, inn)
                if index_elem is not None:
                    break

        if direct_elem is None or not direct_elem.props:
            return

        data_array = direct_elem.props[0]
        stride = 3 if attr == 'normals' else 2
        vcount = geom_vert_count if geom_vert_count > 0 else len(mesh_data.positions)
        target_list = mesh_data.normals if attr == 'normals' else mesh_data.uvs
        append = target_list.append

        if mapping == b'ByPolygonVertex':
            indices = [int(x) for x in index_elem.props[0]] if index_elem else None
            if indices:
                # IndexToDirect: map face-corner index → vertex, take first UV per vertex
                first_idx_of_vert = [-1] * vcount
                poly_elem = elem_find_first(geom_elem, b'PolygonVertexIndex')
                if poly_elem and poly_elem.props:
                    raw = [int(x) for x in poly_elem.props[0]]
                    fc = 0  # face-corner counter
                    pi = 0
                    for i, idx in enumerate(raw):
                        if idx < 0:
                            verts_in_poly = raw[pi:i] + [(-idx) - 1]
                            for v in verts_in_poly:
                                if 0 <= v < vcount and first_idx_of_vert[v] < 0:
                                    first_idx_of_vert[v] = indices[fc] if fc < len(indices) else 0
                                fc += 1
                            pi = i + 1
                next_fallback = 0
                for vi in range(vcount):
                    idx = first_idx_of_vert[vi]
                    if idx < 0:
                        idx = min(next_fallback, (len(data_array) // stride) - 1)
                        next_fallback = idx + 1
                    off = idx * stride
                    if attr == 'normals':
                        append((float(data_array[off]), float(data_array[off+1]), float(data_array[off+2])))
                    else:
                        append((float(data_array[off]), 1.0 - float(data_array[off+1])))
            else:
                # Direct: data is in face-corner order. Take first vcount entries.
                for i in range(min(vcount, len(data_array) // stride)):
                    off = i * stride
                    if attr == 'normals':
                        append((float(data_array[off]), float(data_array[off+1]), float(data_array[off+2])))
                    else:
                        append((float(data_array[off]), 1.0 - float(data_array[off+1])))
        elif mapping in (b'ByVertex', b'ByVertice'):
            n = min(vcount, len(data_array) // stride)
            for i in range(n):
                off = i * stride
                if attr == 'normals':
                    append((float(data_array[off]), float(data_array[off+1]), float(data_array[off+2])))
                else:
                    append((float(data_array[off]), 1.0 - float(data_array[off+1])))
        elif mapping == b'AllSame':
            if data_array:
                if attr == 'normals':
                    val = (float(data_array[0]), float(data_array[1]), float(data_array[2]))
                    for _ in range(vcount):
                        append(val)
                else:
                    val = (float(data_array[0]), 1.0 - float(data_array[1]))
                    for _ in range(vcount):
                        append(val)

    def extract_skin(self) -> FBXSkinData:
        """Extract skinning data from ALL mesh geometries (merged).

        FBX Cluster order is not guaranteed to match skeleton bone order.
        Each Cluster must be resolved through its linked Model/LimbNode; using
        the cluster list position as a bone index scrambles skin weights on many
        exported FBX files and produces severe spikes / stretched triangles.
        """
        skin_data = FBXSkinData()

        if not hasattr(self, '_skeleton') or not hasattr(self, '_bone_name_to_idx'):
            self.extract_skeleton()
        bone_uid_to_idx: Dict[int, int] = getattr(self, '_bone_name_to_idx', {})
        skeleton_bone_count = len(getattr(self, '_skeleton', FBXSkeleton()).bones)

        vertices = len(self._mesh_data.positions) if hasattr(self, '_mesh_data') else 0

        if vertices == 0:
            self._mesh_data = self.extract_mesh()
            vertices = len(self._mesh_data.positions)

        # Find all Mesh models (body + weapon etc.)
        mesh_uids = []
        for uid, obj in self._objects.items():
            if obj.id == b'Model':
                p2 = obj.props[2] if len(obj.props) >= 3 and isinstance(obj.props[2], bytes) else b''
                if p2 == b'Mesh':
                    mesh_uids.append(uid)

        if not mesh_uids:
            return skin_data

        # For each Mesh model: Geometry → Skin → Clusters.
        # Vertex offsets are needed when multiple geometries are merged; cluster
        # offsets are NOT valid bone indices, so they are intentionally not used.
        vert_offset = 0
        per_vert_weights: Dict[int, List[Tuple[int, float]]] = {}

        for mesh_uid in mesh_uids:
            # Find Geometry connected to this Mesh model
            geom_uid = None
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == mesh_uid:
                    if src in self._objects and self._objects[src].id == b'Geometry':
                        geom_uid = src
                        break
            if geom_uid is None:
                for ctype, src, dst, prop in self._connections:
                    if ctype == "OO" and src == mesh_uid:
                        if dst in self._objects and self._objects[dst].id == b'Geometry':
                            geom_uid = dst
                            break
            if geom_uid is None:
                continue

            # Find Skin deformer connected to this geometry
            skin_uid = None
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == geom_uid:
                    if src in self._objects:
                        obj = self._objects[src]
                        if obj.id == b'Deformer' and len(obj.props) >= 3 and obj.props[2] == b'Skin':
                            skin_uid = src
                            break
            if skin_uid is None:
                geom = self._objects.get(geom_uid)
                ve = elem_find_first(geom, b'Vertices') if geom else None
                if ve and ve.props:
                    vert_offset += len(ve.props[0]) // 3
                continue

            # Find clusters (bone weights) connected to skin
            local_clusters = []
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == skin_uid and src in self._objects:
                    obj = self._objects[src]
                    if len(obj.props) >= 3 and obj.props[2] == b'Cluster':
                        local_clusters.append(src)

            # Resolve every Cluster to the actual linked skeleton Model.
            local_cluster_set = set(local_clusters)
            cluster_to_bone: Dict[int, int] = {}
            for ctype, src, dst, prop in self._connections:
                if dst in local_cluster_set and src in bone_uid_to_idx:
                    cluster_to_bone[dst] = bone_uid_to_idx[src]
                elif src in local_cluster_set and dst in bone_uid_to_idx:
                    cluster_to_bone[src] = bone_uid_to_idx[dst]
            # Fallback: try OP connections with "Model" property (Mixamo variant)
            if len(cluster_to_bone) < len(local_clusters):
                for ctype, src, dst, prop in self._connections:
                    if ctype == "OP" and prop == "Model":
                        if dst in local_cluster_set and src in bone_uid_to_idx:
                            cluster_to_bone[dst] = bone_uid_to_idx[src]
                        elif src in local_cluster_set and dst in bone_uid_to_idx:
                            cluster_to_bone[src] = bone_uid_to_idx[dst]

            # Process clusters with vertex offset
            geom_vert_count = 0
            warned_unlinked = False
            for ci, cluster_uid in enumerate(local_clusters):
                bone_idx = cluster_to_bone.get(cluster_uid)
                if bone_idx is None:
                    if ci < skeleton_bone_count:
                        bone_idx = ci
                        if not warned_unlinked:
                            print("[warning] Some skin clusters are not linked to bones; "
                                  "falling back to local cluster order for this mesh.")
                            warned_unlinked = True
                    else:
                        continue

                cluster = self._objects[cluster_uid]
                indexes_elem = elem_find_first(cluster, b'Indexes')
                weights_elem = elem_find_first(cluster, b'Weights')
                if indexes_elem is None or weights_elem is None:
                    continue
                idxs = [int(x) for x in indexes_elem.props[0]]
                wts = [float(x) for x in weights_elem.props[0]]
                for vi, w in zip(idxs, wts):
                    gvi = vi + vert_offset
                    if gvi < vertices and w > 0:
                        if gvi not in per_vert_weights:
                            per_vert_weights[gvi] = []
                        per_vert_weights[gvi].append((bone_idx, w))

            # Advance vertex offset
            geom = self._objects.get(geom_uid)
            ve = elem_find_first(geom, b'Vertices') if geom else None
            if ve and ve.props:
                vert_offset += len(ve.props[0]) // 3

        # Build output arrays
        for vi in range(vertices):
            wlist = per_vert_weights.get(vi, [])
            wlist.sort(key=lambda x: -x[1])
            top4 = wlist[:4]

            bones = [255, 255, 255, 255]
            weights_arr = [0, 0, 0, 0]
            total = sum(w[1] for w in top4)
            for i, (ci, w) in enumerate(top4):
                bones[i] = ci
                if total > 0:
                    weights_arr[i] = int(round(w / total * 255))
            if total > 0 and top4:
                weights_arr[0] = max(0, min(255, weights_arr[0] + (255 - sum(weights_arr))))

            packed = weights_arr[0] | (weights_arr[1] << 8) | (weights_arr[2] << 16) | (weights_arr[3] << 24)

            skin_data.bone_indices.append(bones)
            skin_data.weights_dword.append(packed)

        return skin_data

    # ── Animation Extraction ─────────────────────────────────────

    def extract_animation(self) -> FBXAnimation:
        """Extract animation curves from FBX."""
        anim = FBXAnimation()

        # Find AnimationStack
        stack_elem = None
        for uid, obj in self._objects.items():
            if len(obj.props) >= 3:
                if obj.props[2] == b'AnimationStack' if isinstance(obj.props[2], bytes) else False:
                    stack_elem = obj
                    break

        if stack_elem is None:
            return anim

        # Find layer
        layer = elem_find_first(stack_elem, b'Members')
        if layer is None:
            for child in stack_elem.elems:
                if child.id == b'AnimationLayer' or (len(child.props) >= 3 and child.props[2] == b'AnimationLayer'):
                    layer = child
                    break

        # Find curve nodes connected to this layer
        layer_uid = None
        for uid, obj in self._objects.items():
            if obj is layer:
                layer_uid = uid
                break

        curve_node_uuids = []
        if layer_uid is not None:
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == layer_uid:
                    if src in self._objects:
                        obj = self._objects[src]
                        if len(obj.props) >= 3 and obj.props[2] == b'AnimationCurveNode':
                            curve_node_uuids.append(src)

        # For each curve node, find 3 curves (X, Y, Z) for rotation and translation
        per_bone_curves: Dict[str, Dict[str, Tuple[List[int], List[float]]]] = {}

        for cn_uid in curve_node_uuids:
            cn = self._objects[cn_uid]
            # Find which bone this curve node connects to
            bone_name = ""
            for ctype, src, dst, prop in self._connections:
                if ctype == "OP" and src == cn_uid:
                    bone_name = str(prop) if prop else ""
                    break

            if not bone_name:
                continue

            # Find curves
            for ctype, src, dst, prop in self._connections:
                if ctype == "OP" and dst == cn_uid and src in self._objects:
                    curve = self._objects[src]
                    if len(curve.props) >= 3 and curve.props[2] == b'AnimationCurve':
                        channel = str(prop) if prop else ""
                        key_time = elem_find_first(curve, b'KeyTime')
                        key_value = elem_find_first(curve, b'KeyValue')
                        if key_time and key_value and key_time.props and key_value.props:
                            times = [int(t) for t in key_time.props[0]]
                            values = [float(v) for v in key_value.props[0]]
                            if bone_name not in per_bone_curves:
                                per_bone_curves[bone_name] = {}
                            per_bone_curves[bone_name][channel] = (times, values)

        if not per_bone_curves:
            return anim

        # Determine frame count from first curve found
        frame_count = 0
        fbxtime_per_sec = 46186158000.0
        fps = 30.0
        for bname, channels in per_bone_curves.items():
            for channel, (times, values) in channels.items():
                if times:
                    max_time = max(times)
                    frame_count = max(frame_count, int(max_time * fps / fbxtime_per_sec) + 1)
                    break

        if frame_count == 0:
            frame_count = 30

        # Sample curves at each frame
        bone_names = list(per_bone_curves.keys())
        anim.bone_names = bone_names

        for fi in range(frame_count):
            frame = FBXAnimFrame()
            ktime = fi * fbxtime_per_sec / fps
            for bname in bone_names:
                channels = per_bone_curves[bname]
                # Sample rotation (d|X, d|Y, d|Z) and translation
                rx, ry, rz = 0.0, 0.0, 0.0
                tx, ty, tz = 0.0, 0.0, 0.0
                for ch, (times, values) in channels.items():
                    val = self._sample_curve(times, values, ktime)
                    if ch == 'd|X':
                        rx = val
                    elif ch == 'd|Y':
                        ry = val
                    elif ch == 'd|Z':
                        rz = val
                    elif ch == 'X':
                        tx = val
                    elif ch == 'Y':
                        ty = val
                    elif ch == 'Z':
                        tz = val
                # Convert Euler XYZ (degrees) to quaternion
                rx_rad, ry_rad, rz_rad = math.radians(rx), math.radians(ry), math.radians(rz)
                cx, cy, cz = math.cos(rx_rad * 0.5), math.cos(ry_rad * 0.5), math.cos(rz_rad * 0.5)
                sx, sy, sz = math.sin(rx_rad * 0.5), math.sin(ry_rad * 0.5), math.sin(rz_rad * 0.5)
                qw = cx * cy * cz + sx * sy * sz
                qx = sx * cy * cz - cx * sy * sz
                qy = cx * sy * cz + sx * cy * sz
                qz = cx * cy * sz - sx * sy * cz
                frame.data[bname] = (qx, qy, qz, qw, tx, ty, tz)
            anim.frames.append(frame)

        return anim

    # ── Backward-compatible lookup methods ─────────────────────────

    def get_by_uuid(self, uid: int) -> Optional[FBXElem]:
        """Backward-compat: get FBXElem by UUID."""
        return self._objects.get(uid)


    def get_parents(self, uid: int) -> List[int]:
        """Get parent UUIDs of a node via OO connections.

        In FBX OO connections: (OO, child, parent). src=child, dst=parent.
        """
        parents = []
        for ctype, src, dst, prop in self._connections:
            if ctype == "OO" and src == uid:
                parents.append(dst)
            # AnimationCurveNode→Model uses OP connections
            if ctype == "OP" and src == uid:
                parents.append(dst)
        return parents


    def get_children(self, uid: int) -> List[int]:
        """Get child UUIDs of a node via OO and OP connections.

        In FBX connections: (OO/OP, child, parent). src=child, dst=parent.
        AnimationCurve → AnimationCurveNode is OP, else OO.
        """
        children = []
        for ctype, src, dst, prop in self._connections:
            if dst == uid:
                children.append(src)
        return children


    @staticmethod
    def _sample_curve(times: List[int], values: List[float], ktime: float) -> float:
        """Sample a curve at a given ktime using linear interpolation."""
        if not times:
            return 0.0
        if ktime <= times[0]:
            return values[0]
        if ktime >= times[-1]:
            return values[-1]
        for i in range(len(times) - 1):
            if times[i] <= ktime < times[i + 1]:
                t = (ktime - times[i]) / (times[i + 1] - times[i])
                return values[i] * (1.0 - t) + values[i + 1] * t
        return values[-1]


# ── Backward-compatible exports ────────────────────────────────────

def elem_name(elem):
    """Backward-compat: return the name string of an FBXElem."""
    return elem_name_class(elem)[0]


def _model_class(elem):
    """Backward-compat: return the model class string (e.g. b'LimbNode').

    Uses props[2] directly (e.g. b'LimbNode', b'Mesh', b'Null'),
    NOT the embedded class in props[1] (which is 'Model' for all Model nodes).
    """
    if elem is not None and elem.props and len(elem.props) >= 3:
        cls = elem.props[2]
        if isinstance(cls, bytes):
            return cls
        if isinstance(cls, str):
            return cls.encode("utf-8", errors="replace")
    name, cls = elem_name_class(elem)
    if isinstance(cls, str):
        return cls.encode("utf-8", errors="replace")
    return cls if isinstance(cls, bytes) else str(cls).encode()


from .mathutils_lite import Matrix4 as _Matrix4  # re-export
Matrix4 = _Matrix4
from . import data_types as data_types  # re-export
