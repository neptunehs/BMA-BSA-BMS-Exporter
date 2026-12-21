#!/usr/bin/env python3
"""
BMA to glTF converter - generates.gltf (JSON) +.bin files from BMA+BSA.

Verbatim conversion convention (spec: 
"glTF Conversion Conventions", 2026-07-19):
 - Vertices/normals written RAW (no inv Ry180) - engine reads vertex data
 RAW (the engine). 2026-08-05: POSITION uses **render space**
 (non-adaptive ``(v+1)/2`` — engine renders raw/mainscale, bms_reader
 decodes sx*2/512−1; task 08-05-fix-blender-skinning-bind-transform).
 - IBM = BMA 16 floats as-is (no x75) - row-major flat reinterpreted as
 glTF column-major = exact transpose; engine P = bind x world_anim
 (row-vector, the original binary) <=> glTF
 jointWorld x IBM = P^T. Verified numerically 2026-07-19 on imp.bma:
 |P^T - jointWorld x IBM| = 0.0 for all 57 non-root bones (frame 50).
 - Animation translation/quaternion written RAW.
 - JOINTS_0 = slot->global via per-group bone_remap + vert->group map.
 - Rest pose = bind pose from inv(IBM) hierarchy chain, emitted as node
 TRS (glTF 2.0 forbids node "matrix" together with animated TRS).

Usage:
 python bma_to_gltf.py models/imp.bma output/imp.gltf
 python bma_to_gltf.py models/imp.bma output/imp.gltf --bsa animation/imp_idle.bsa
"""
import json
import math
import os
import struct
import sys
from typing import Any, Dict, List, Tuple


# ----------------------------------------------------------------------
# Small 3x3 / quaternion helpers (row-major 3x3, 9 floats)
# ----------------------------------------------------------------------

def _mat3_transpose(m: List[float]) -> List[float]:
    return [m[0], m[3], m[6],
            m[1], m[4], m[7],
            m[2], m[5], m[8]]


def _mat3_mul(a: List[float], b: List[float]) -> List[float]:
    """Row-major 3x3 multiply: r = a x b."""
    r = [0.0] * 9
    for i in range(3):
        for j in range(3):
            r[i * 3 + j] = (a[i * 3 + 0] * b[0 * 3 + j]
                            + a[i * 3 + 1] * b[1 * 3 + j]
                            + a[i * 3 + 2] * b[2 * 3 + j])
    return r


def _mat3_mul_vec(m: List[float], v: List[float]) -> List[float]:
    """Row-major 3x3 x column vec."""
    return [m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
            m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
            m[6] * v[0] + m[7] * v[1] + m[8] * v[2]]


def _mat3_to_quat(m: List[float]) -> Tuple[float, float, float, float]:
    """Stable mat3->quat (Shepperd's 4-branch), column-vector convention.

 Returns (x, y, z, w) - glTF rotation order. Input must be (near-)
 orthonormal; bind rotations in original game files are orthonormal
 to ~1e-6 (verified 2026-07-19 on imp.bma).
 """
    m00, m01, m02 = m[0], m[1], m[2]
    m10, m11, m12 = m[3], m[4], m[5]
    m20, m21, m22 = m[6], m[7], m[8]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    # Normalize to guard against tiny numerical drift
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    return (x / n, y / n, z / n, w / n)


def _build_vert_to_group_map(indices: List[int], groups_list: list,
                             vert_count: int) -> List[int]:
    """Per-vertex -> first group that references it (port of
 bma_writer._build_vert_to_group_map, adapted for bms_reader tuple
 groups: (vfmt, mat_id, idx_off, idx_sz, vert_off, bones_per_vert,
 bone_remap)).
 """
    if not groups_list:
        return [0] * vert_count
    group_vert_sets = []
    for g in groups_list:
        if isinstance(g, dict):
            start = g.get("idx_off", 0)
            count = g.get("idx_sz", 0)
        else:
            start, count = g[2], g[3]
        end = min(start + count, len(indices))
        verts_in_group = set()
        for j in range(start, end):
            vi = indices[j]
            if 0 <= vi < vert_count:
                verts_in_group.add(vi)
        group_vert_sets.append(verts_in_group)
    vert_to_group = [0] * vert_count
    for vi in range(vert_count):
        for gi, vset in enumerate(group_vert_sets):
            if vi in vset:
                vert_to_group[vi] = gi
                break
    return vert_to_group


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Convert BMA+BSA to glTF")
    parser.add_argument("bma", help="Input .bma file")
    parser.add_argument("output", help="Output .gltf file")
    parser.add_argument("--bsa", help="Optional .bsa animation file")
    parser.add_argument("--frame-rate", type=int, default=30)
    args = parser.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) or ".")
    from bms_reader import read_bms
    from bsa_io import read_bsa

    mesh = read_bms(args.bma)
    if not mesh["is_bma"]:
        print("[error] Not a BMA file")
        sys.exit(1)

    hdr, frames = None, None
    if args.bsa:
        hdr, frames = read_bsa(args.bsa)

    converter = BmaToGltf(mesh, frames, args.frame_rate)
    converter.write(args.output)


class BmaToGltf:
    """Convert BMA+BSA data to glTF 2.0."""

    def __init__(self, mesh: dict, bsa_frames: list = None, fps: int = 30):
        self._mesh = mesh
        self._frames = bsa_frames
        self._fps = fps

        # glTF accumulator
        self._nodes: List[dict] = []
        self._meshes: List[dict] = []
        self._skins: List[dict] = []
        self._accessors: List[dict] = []
        self._buffer_views: List[dict] = []
        self._samplers: List[dict] = []
        self._images: List[dict] = []
        self._textures: List[dict] = []
        self._materials: List[dict] = []
        self._animations: List[dict] = []
        self._scene_nodes: List[int] = []

        self._buffer_data = bytearray()
        self._accessor_count = 0
        self._buffer_view_count = 0
        self._node_count = 0

    def _add_buffer_view(self, data: bytes, target: int = None) -> int:
        """Add a binary buffer view, return its index."""
        idx = self._buffer_view_count
        info = {"buffer": 0, "byteOffset": len(self._buffer_data), "byteLength": len(data)}
        if target is not None:
            info["target"] = target
        self._buffer_views.append(info)
        self._buffer_data.extend(data)
        self._buffer_view_count += 1
        return idx

    def _add_accessor(self, bv_idx: int, count: int, comp_type: int, data_type: str,
                      min_max: Tuple[List[float], List[float]] = None) -> int:
        """Add an accessor, return its index."""
        idx = self._accessor_count
        info = {
            "bufferView": bv_idx,
            "byteOffset": 0,
            "componentType": comp_type,
            "count": count,
            "type": data_type,
        }
        if min_max:
            info["min"] = min_max[0]
            info["max"] = min_max[1]
        self._accessors.append(info)
        self._accessor_count += 1
        return idx

    def _bytes_for(self, values: list, dtype: str) -> bytes:
        """Pack values into bytes."""
        if dtype == "float":
            return struct.pack(f"<{len(values)}f", *values)
        elif dtype == "ushort":
            return struct.pack(f"<{len(values)}H", *values)
        elif dtype == "ubyte":
            return struct.pack(f"<{len(values)}B", *values)
        else:
            raise ValueError(f"Unknown dtype: {dtype}")

    def _compute_min_max(self, values: list, stride: int) -> Tuple[List[float], List[float]]:
        """Compute per-component min/max for a flat array."""
        n = len(values) // stride
        if n == 0:
            return ([0] * stride, [0] * stride)
        mins = [float("inf")] * stride
        maxs = [float("-inf")] * stride
        for i in range(n):
            for j in range(stride):
                v = values[i * stride + j]
                if v < mins[j]:
                    mins[j] = v
                if v > maxs[j]:
                    maxs[j] = v
        return (mins, maxs)

    def _build_skeleton(self):
        """Build node hierarchy for bones (verbatim convention).

 IBM verbatim = BMA 16 floats as-is. BMA row-major flat
 [m0..m15] reinterpreted as glTF column-major = exact transpose:
 glTF IBM_math = B_eng^T (engine bind read RAW at the engine,
 the original binary). Engine P = bind x world_anim (row-vector,
 child-first world = local x world_parent, the original binary)
 <=> glTF jointWorld x IBM = P^T. No /75, no axis rotation -
 verified numerically 2026-07-19 (imp.bma: error 0.0, 57 bones).

 Rest pose = bind pose from inv(IBM) chain, emitted as node TRS
 (glTF 2.0 forbids node "matrix" + animated TRS on the same node):
 jointWorld_i = inverse(IBM_i) = [R^T | -R^T.t] (3x3 orthonormal)
 local_i = inv(jointWorld_parent) x jointWorld_i (column-vector)
 root bones (parent < 0): local_i = jointWorld_i
 """
        skel = self._mesh["skeleton"]
        self._bone_list = skel
        self._bone_node_indices = []

        # jointWorld per bone: R (9 floats row-major) + t (3 floats).
        # IBM_i (glTF math) = B_eng^T with translation (m12,m13,m14) in the
        # last column. inverse([R|t]) = [R^T | -R^T.t]:
        # R_jw = (B_eng^T 3x3)^T = B_eng 3x3 (rows of stored matrix)
        # t_jw = -(B_eng 3x3). (m12,m13,m14)
        jw_rot: List[List[float]] = []
        jw_pos: List[List[float]] = []
        for bdata in skel:
            m = bdata[7]
            itx, ity, itz = m[12], m[13], m[14]
            rot = [m[0], m[1], m[2],
                   m[4], m[5], m[6],
                   m[8], m[9], m[10]]
            t = [-(m[0] * itx + m[1] * ity + m[2] * itz),
                 -(m[4] * itx + m[5] * ity + m[6] * itz),
                 -(m[8] * itx + m[9] * ity + m[10] * itz)]
            jw_rot.append(rot)
            jw_pos.append(t)

        for bi, bdata in enumerate(skel):
            name, parent = bdata[0], bdata[1]
            if parent >= 0 and parent < len(skel):
                rp, tp = jw_rot[parent], jw_pos[parent]
                rc, tc = jw_rot[bi], jw_pos[bi]
                rp_t = _mat3_transpose(rp)
                # local_R = R_parent^T x R_child (column-vector composition)
                lr = _mat3_mul(rp_t, rc)
                # local_t = R_parent^T. (t_child - t_parent)
                lt = _mat3_mul_vec(rp_t, [tc[0] - tp[0], tc[1] - tp[1],
                                          tc[2] - tp[2]])
            else:
                lr = jw_rot[bi]
                lt = list(jw_pos[bi])
            # Zero out sub-pixel float noise (<1e-8)
            lt = [0.0 if abs(v) < 1e-8 else v for v in lt]
            qx, qy, qz, qw = _mat3_to_quat(lr)
            node = {
                "name": name,
                "translation": [lt[0], lt[1], lt[2]],
                "rotation": [qx, qy, qz, qw],
            }
            self._nodes.append(node)
            self._bone_node_indices.append(self._node_count)
            self._node_count += 1

        # Build parent-child links
        for bi, bdata in enumerate(skel):
            name, parent, *_ = bdata
            if parent >= 0 and parent < len(skel):
                self._nodes[parent].setdefault("children", []).append(self._bone_node_indices[bi])

        # Root bones go to scene
        for bi, bdata in enumerate(skel):
            name, parent, *_ = bdata
            if parent < 0:
                self._scene_nodes.append(self._bone_node_indices[bi])

        # Also add the mesh node to scene (done in _build_mesh if skin exists)

    def _build_mesh(self):
        """Build mesh geometry and skin."""
        verts = self._mesh["verts"]
        indices = self._mesh["indices"]
        if not verts or not indices:
            return

        # --- Vertex positions (float3, verbatim - engine reads RAW, the engine) ---
        # 2026-08-05 (engine-skinning-formula research): bms_reader decodes
        # NON-adaptive verts as sx*2/512−1, but engine renders raw/mainscale.
        # v_render = (v_decode+1)/2. Without this the mesh shifts off the
        # skeleton for original non-adaptive files (皮骨分离 + 手部错位).
        pos_flat = []
        non_adaptive = not bool(self._mesh.get("adaptive", True))
        for v in verts:
            p = v["pos"]
            if non_adaptive:
                p = ((p[0] + 1.0) / 2.0, (p[1] + 1.0) / 2.0, (p[2] + 1.0) / 2.0)
            pos_flat.extend([p[0], p[1], p[2]])
        bv = self._add_buffer_view(self._bytes_for(pos_flat, "float"), 34962)
        pos_acc = self._add_accessor(bv, len(verts), 5126, "VEC3",
                                     self._compute_min_max(pos_flat, 3))

        # --- Normals (float3, verbatim) ---
        nrm_flat = []
        for v in verts:
            n = v["normal"] if isinstance(v["normal"], (list, tuple)) else [0, 0, 1]
            nrm_flat.extend([n[0], n[1], n[2]])
        nrm_bv = self._add_buffer_view(self._bytes_for(nrm_flat, "float"), 34962)
        nrm_acc = self._add_accessor(nrm_bv, len(verts), 5126, "VEC3",
                                     self._compute_min_max(nrm_flat, 3))

        # --- UVs (float2) ---
        uv_flat = []
        for v in verts:
            u = v["uv"] if isinstance(v["uv"], (list, tuple)) else [0, 0]
            uv_flat.extend([u[0], u[1]])
        uv_bv = self._add_buffer_view(self._bytes_for(uv_flat, "float"), 34962)
        uv_acc = self._add_accessor(uv_bv, len(verts), 5126, "VEC2",
                                    self._compute_min_max(uv_flat, 2))

        # --- Indices (ushort or uint) ---
        use_ushort = max(indices) < 65536
        idx_dtype = "ushort" if use_ushort else "uint"
        idx_comp = 5123 if use_ushort else 5125
        idx_bv = self._add_buffer_view(self._bytes_for(indices, idx_dtype), 34963)
        idx_acc = self._add_accessor(idx_bv, len(indices), idx_comp, "SCALAR")

        # --- Skin joints (ubyte4) + weights (float4) ---
        # Vertex bones from bms_reader are palette SLOT indices (0-15 per
        # group, 255 = NO_BONE after 84->255 conversion). glTF JOINTS_0
        # must index into the skin's GLOBAL joints array, so convert
        # slot->global via each vertex's group bone_remap table.
        # (bms_reader groups are tuples: (vfmt, mat_id, idx_off, idx_sz,
        # vert_off, bones_per_vert, bone_remap).)
        groups_list = self._mesh.get("groups") or []
        indices_flat = self._mesh.get("indices") or []
        vert_to_group = _build_vert_to_group_map(indices_flat, groups_list,
                                                 len(verts))

        def _group_remap(gi: int) -> list:
            if 0 <= gi < len(groups_list):
                g = groups_list[gi]
                remap = g.get("bone_remap", []) if isinstance(g, dict) else g[6]
                if remap:
                    return remap
            return list(range(16))

        joint_flat = []
        weight_flat = []
        for vi, v in enumerate(verts):
            bones = v.get("bones", [0, 0, 0, 0])
            w_raw = v.get("weights", 0)
            w = [(w_raw >> (i * 8)) & 0xFF for i in range(4)]
            # Normalize weights; 255 (BMA "no bone") -> joint 0 (weight is
            # always 0 for those slots in valid data, so skinning unaffected)
            total = sum(w) or 255
            remap = _group_remap(vert_to_group[vi])
            for bi2 in range(4):
                j = bones[bi2] if bi2 < len(bones) else 0
                if j == 255:
                    joint_flat.append(0)
                elif 0 <= j < len(remap):
                    gj = remap[j]
                    joint_flat.append(gj - 1 if gj > 0 else 0)
                else:
                    joint_flat.append(0)  # slot out of remap range -> root
                weight_flat.append(w[bi2] / total if bi2 < len(w) else 0)

        joint_bv = self._add_buffer_view(self._bytes_for(joint_flat, "ubyte"), 34962)
        joint_acc = self._add_accessor(joint_bv, len(verts), 5121, "VEC4")

        weight_bv = self._add_buffer_view(self._bytes_for(weight_flat, "float"), 34962)
        weight_acc = self._add_accessor(weight_bv, len(verts), 5126, "VEC4",
                                        self._compute_min_max(weight_flat, 4))

        # --- Mesh ---
        prim = {
            "attributes": {
                "POSITION": pos_acc,
                "NORMAL": nrm_acc,
                "TEXCOORD_0": uv_acc,
                "JOINTS_0": joint_acc,
                "WEIGHTS_0": weight_acc,
            },
            "indices": idx_acc,
        }

        tex_name = None
        if self._mesh.get("tex_names"):
            tex_name = self._mesh["tex_names"][0]

        if tex_name:
            mat_idx = len(self._materials)
            rgb_name = tex_name.replace(".dds", ".png").replace(".tga", ".png")

            self._textures.append({"source": 0, "sampler": 0})
            self._images.append({"uri": rgb_name})
            self._samplers.append({})

            self._materials.append({
                "pbrMetallicRoughness": {
                    "baseColorTexture": {"index": 0},
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.8,
                },
            })
            prim["material"] = mat_idx

        mesh_idx = len(self._meshes)
        self._meshes.append({"primitives": [prim]})

        # --- Skin (only if bones have weights) ---
        bone_count = len(self._bone_list) if hasattr(self, "_bone_list") else 0
        has_skin = any(v.get("bones") for v in verts[:5]) and bone_count > 0

        if has_skin:
            # Inverse bind matrices - VERBATIM: BMA 16 floats as-is.
            # BMA row-major flat [m0..m15] (m3=m7=m11=0, m15=1) written
            # into glTF's column-major MAT4 = exact transpose of the
            # engine bind matrix; this is precisely what makes
            # jointWorld x IBM == P^T (engine P = bind x world_anim).
            # No x75, no rotation - original bind |T| (~0.69) matches the
            # vertex bbox (+-3 units), proving no /75 in original files.
            # Skip bone 0 (scene root) from joints list - Blender treats
            # the skeleton root as the armature, not a bone; including
            # scene root would shift all other joint indices by 1.
            ibm_flat = []
            joint_indices = []
            bone_count_real = 0
            for bi, bdata in enumerate(self._bone_list):
                if bi == 0:
                    continue  # skip scene root in joint list
                _, _, _, _, _, _, _, m = bdata
                ibm_flat.extend([
                    m[0], m[1], m[2], 0.0,
                    m[4], m[5], m[6], 0.0,
                    m[8], m[9], m[10], 0.0,
                    m[12], m[13], m[14], 1.0,
                ])
                joint_indices.append(self._bone_node_indices[bi])
                bone_count_real += 1

            ibm_bv = self._add_buffer_view(self._bytes_for(ibm_flat, "float"))
            ibm_acc = self._add_accessor(ibm_bv, bone_count_real, 5126, "MAT4")

            self._skins.append({
                "inverseBindMatrices": ibm_acc,
                "skeleton": self._bone_node_indices[1] if len(self._bone_node_indices) > 1 else self._bone_node_indices[0],
                "joints": joint_indices,
            })

            # Create mesh node with skin
            mesh_node_idx = self._node_count
            self._nodes.append({
                "name": "Mesh",
                "mesh": mesh_idx,
                "skin": len(self._skins) - 1 if self._skins else None,
            })
            self._scene_nodes.append(mesh_node_idx)
            self._node_count += 1
        else:
            # Create mesh node without skin
            mesh_node_idx = self._node_count
            self._nodes.append({"name": "Mesh", "mesh": mesh_idx})
            self._scene_nodes.append(mesh_node_idx)
            self._node_count += 1

    def _build_animation(self):
        """Build animation from BSA frames."""
        if not self._frames:
            return

        n_frames = len(self._frames)
        n_bones = len(self._frames[0])
        bone_count = len(self._bone_list) if hasattr(self, "_bone_list") else 0

        if bone_count == 0:
            return

        channels = []
        samplers = []

        for bi in range(min(n_bones, bone_count)):
            # Skip bone 0 (scene root) — not in skin.joints
            if bi == 0:
                continue
            node_idx = self._bone_node_indices[bi]

            # Collect translation + rotation keyframes
            times = []
            trans = []
            rots = []

            for fi in range(n_frames):
                pos, quat = self._frames[fi][bi]
                time = fi / self._fps
                times.append(time)

                # BSA bone translations written verbatim (no inv Ry180).
                # The glTF node local transform = transpose of the engine
                # D3D local matrix built from the same (pos, quat) values -
                # verbatim TRS in glTF's column-vector convention yields
                # exactly that transpose ( "glTF Conversion
                # Conventions" for the derivation + 0.0-error verification).
                trans.extend([pos[0], pos[1], pos[2]])

                # Quaternion: (x, y, z, w) - glTF uses (x, y, z, w) too
                rots.extend([quat[0], quat[1], quat[2], quat[3]])

            # Keyframe times accessor
            time_bv = self._add_buffer_view(self._bytes_for(times, "float"))
            time_acc = self._add_accessor(time_bv, n_frames, 5126, "SCALAR",
                                          self._compute_min_max(times, 1))

            # Translation accessor
            trans_bv = self._add_buffer_view(self._bytes_for(trans, "float"))
            trans_acc = self._add_accessor(trans_bv, n_frames, 5126, "VEC3",
                                           self._compute_min_max(trans, 3))

            # Rotation accessor
            rot_bv = self._add_buffer_view(self._bytes_for(rots, "float"))
            rot_acc = self._add_accessor(rot_bv, n_frames, 5126, "VEC4",
                                         self._compute_min_max(rots, 4))

            # Add sampler and channel for translation
            s_idx = len(samplers)
            samplers.append({
                "input": time_acc,
                "output": trans_acc,
                "interpolation": "LINEAR",
            })
            channels.append({
                "sampler": s_idx,
                "target": {"node": node_idx, "path": "translation"},
            })

            # Add sampler and channel for rotation
            s_idx = len(samplers)
            samplers.append({
                "input": time_acc,
                "output": rot_acc,
                "interpolation": "LINEAR",
            })
            channels.append({
                "sampler": s_idx,
                "target": {"node": node_idx, "path": "rotation"},
            })

        if channels:
            self._animations.append({
                "name": "animation",
                "channels": channels,
                "samplers": samplers,
            })

    def write(self, path: str):
        """Write glTF file and associated.bin."""
        self._build_skeleton()
        self._build_mesh()
        self._build_animation()

        # Build root glTF object
        root = {
            "asset": {"version": "2.0", "generator": "bma_to_gltf.py"},
            "scene": 0,
            "scenes": [{"nodes": self._scene_nodes}],
            "nodes": self._nodes,
        }

        # Only include non-empty arrays
        if self._meshes:
            root["meshes"] = self._meshes
        if self._accessors:
            root["accessors"] = self._accessors
        if self._buffer_views:
            root["bufferViews"] = self._buffer_views
        if self._skins:
            root["skins"] = self._skins
        if self._materials:
            root["materials"] = self._materials
        if self._textures:
            root["textures"] = self._textures
        if self._images:
            root["images"] = self._images
        if self._samplers:
            root["samplers"] = self._samplers
        if self._animations:
            root["animations"] = self._animations

        # Write.bin file
        base = os.path.splitext(path)[0]
        bin_path = base + ".bin"
        with open(bin_path, "wb") as f:
            f.write(self._buffer_data)

        # Write.gltf with buffer reference
        root["buffers"] = [{"uri": os.path.basename(bin_path), "byteLength": len(self._buffer_data)}]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(root, f, indent=2, ensure_ascii=False)

        print(f"[ok] Wrote {path} ({len(self._buffer_data)}B buffer)")
        print(f"     {len(self._bone_list)} bones, {len(self._mesh['verts'])} verts",
              file=sys.stderr)
        if self._animations:
            print(f"     Animation: {len(self._animations[0]['channels'])} channels",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
