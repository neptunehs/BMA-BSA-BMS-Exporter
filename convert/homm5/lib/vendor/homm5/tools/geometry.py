"""Nival geometry container decoder -- `bin/Geometries/<uid>`.

Port of `vendor/homm5-editor-main/src/scene/geometry.ts`
(`extractMeshesStructured` / `decodeMeshGroup`), documented in
`vendor/homm5-editor-main/docs/GEOMETRY_FORMAT.md`. Evidence anchors and the
verification I re-ran are recorded in homm5/notes/01-formats.md §2.

Container grammar (a record is `<tag:u8> <size field>` where the size field is
width-flagged: an EVEN byte is its own length, an odd one means a u32 sits there
and the length is (v-1)/2):

  /4  u32 version
  /1  root
    /2  the mesh list
      /2  u32 block count   (== <NumMeshes> in the Model.xdb)
      /1  ... one block per named mesh, in <MeshNames> order
        /2  u32 group count (== <MaterialQuantities>[i])
        /1  ... one group per material slice:
          /2 positions   count x float3
          /3 vertices    count x 20 B  (uv, uv2, normal, tangent, binormal)
          /4 skin        count x 24 B  (4x f32 weight, 4x u8 weight, 4x u8 bone)
          /5 remap       count x u16   render vertex -> position
          /6 first twin  count x u16
          /7 triangles   count x 3 u16 (into render vertices)
          /8../12 junk fields
    /3  one byte
  /0 /2 /5 three empty records closing every file

Vertex attributes (per render vertex, 20 bytes):
  0..3   UV     2x SIGNED int16 / 2048
  4..7   uv2    unused here
  8..10  normal packed bytes, stored z,y,x (a D3DCOLOR is B,G,R,A)
  12..15 tangent, 16..19 binormal (same packing)

Skin binding is per POSITION (expanded through the remap), which is what
docs/ANIMATION_FORMAT.md §4 proves: the four floats sum to 1.000 on every
position of the earth elemental and every index is in range.
"""

from __future__ import annotations

import struct

UV_SCALE = 2048.0


class GeometryError(Exception):
    pass


def size_at(b, off):
    """Width-flagged size field -> (byte length, data offset)."""
    s = b[off]
    if s & 1:
        v = struct.unpack_from('<I', b, off)[0] & 0xffffffff
        return (v - 1) // 2, off + 4
    return s // 2, off + 1


class Rec:
    __slots__ = ('tag', 'at', 'len', 'end')

    def __init__(self, tag, at, ln, end):
        self.tag = tag
        self.at = at
        self.len = ln
        self.end = end

    def __repr__(self):
        return 'Rec(tag=%d len=%d)' % (self.tag, self.len)


def records_in(b, start, end):
    out = []
    p = start
    while p + 1 < end:
        tag = b[p]
        ln, at = size_at(b, p + 1)
        if ln < 0 or at + ln > end:
            break
        out.append(Rec(tag, at, ln, at + ln))
        p = at + ln
    return out


def counted_array(b, start, end):
    """A `01 08 <count> 02 <size> <data>` array -> (count, at, len)."""
    recs = records_in(b, start, end)
    count_rec = next((r for r in recs if r.tag == 1 and r.len == 4), None)
    data_rec = next((r for r in recs if r.tag == 2 and r.len > 4), None)
    if count_rec is None or data_rec is None:
        return None
    return (struct.unpack_from('<I', b, count_rec.at)[0], data_rec.at,
            data_rec.len)


class Mesh:
    __slots__ = ('positions', 'normals', 'uvs', 'indices', 'vertex_count',
                 'tri_count', 'weights', 'bone_indices', 'block', 'group',
                 'material_index')

    def __init__(self):
        self.positions = []
        self.normals = []
        self.uvs = []
        self.indices = []
        self.vertex_count = 0
        self.tri_count = 0
        self.weights = None      # list[list[float]] per render vertex
        self.bone_indices = None  # list[list[int]] per render vertex
        self.block = 0
        self.group = 0
        self.material_index = 0

    def bbox(self):
        xs = self.positions[0::3]
        ys = self.positions[1::3]
        zs = self.positions[2::3]
        return ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))


def struct_layout(b):
    """-> (mesh_block_count, [ (block, [group Rec, ...]) ]) or None."""
    top = records_in(b, 0, len(b))
    root = next((r for r in top if r.tag == 1), None)
    if root is None:
        return None
    outer = next((r for r in records_in(b, root.at, root.end) if r.tag == 2), None)
    if outer is None:
        return None
    blocks = [r for r in records_in(b, outer.at, outer.end) if r.tag == 1]
    if not blocks:
        return None
    out = []
    for bi, block in enumerate(blocks):
        groups = [r for r in records_in(b, block.at, block.end) if r.tag == 1]
        out.append((bi, groups))
    return out


def decode_group(b, start, end, want_skin=True):
    parts = records_in(b, start, end)

    def of(tag):
        r = next((x for x in parts if x.tag == tag), None)
        return counted_array(b, r.at, r.end) if r is not None else None

    pos_a, vert_a, remap_a, tri_a = of(2), of(3), of(5), of(7)
    skin_a = of(4) if want_skin else None
    if not pos_a or not tri_a or not vert_a or not remap_a:
        return None
    pos_count, pos_at, pos_len = pos_a
    vert_count, vert_at, vert_len = vert_a
    remap_count, remap_at, remap_len = remap_a
    tri_count, tri_at, tri_len = tri_a
    if pos_len < pos_count * 12 or tri_len < tri_count * 6:
        return None
    if remap_count != vert_count or pos_count == 0:
        return None

    stride = vert_len // vert_count
    if stride < 4:
        return None
    n = vert_count
    m = Mesh()
    m.vertex_count = n
    m.tri_count = tri_count

    # Render vertices are the real vertex list: a corner shared by faces with
    # different UVs appears once per distinct UV. tag 5 maps render vertex ->
    # position, so positions expand through it and the UVs survive.
    positions = [0.0] * (n * 3)
    uvs = [0.0] * (n * 2)
    normals = [0.0] * (n * 3)

    # The skin binding sits in tag 4, stored once per POSITION exactly like the
    # positions, so it expands through the same remap. A tag-4 array of another
    # width means the mesh is not skinned.
    skin_stride = (skin_a[2] // skin_a[0]
                   if skin_a and skin_a[0] == pos_count and skin_a[0] > 0 else 0)
    skin = skin_stride == 24
    weights = [None] * n
    bone_indices = [None] * n
    skin_at = skin_a[1] if skin else 0

    for i in range(n):
        src = struct.unpack_from('<H', b, remap_at + i * 2)[0]
        if src >= pos_count:
            return None
        px, py, pz = struct.unpack_from('<fff', b, pos_at + src * 12)
        positions[i * 3] = px
        positions[i * 3 + 1] = py
        positions[i * 3 + 2] = pz
        # UVs are SIGNED 16-bit fixed point over 2048, not floats.
        u, v = struct.unpack_from('<hh', b, vert_at + i * stride)
        uvs[i * 2] = u / UV_SCALE
        uvs[i * 2 + 1] = v / UV_SCALE
        if stride >= 11:
            # Stored z, y, x (D3DCOLOR = B,G,R,A): byte 8 is z, 10 is x.
            normals[i * 3] = (b[vert_at + i * stride + 10] - 128) / 127.0
            normals[i * 3 + 1] = (b[vert_at + i * stride + 9] - 128) / 127.0
            normals[i * 3 + 2] = (b[vert_at + i * stride + 8] - 128) / 127.0
        if skin:
            at = skin_at + src * 24
            w = struct.unpack_from('<4f', b, at)
            bi = (b[at + 20], b[at + 21], b[at + 22], b[at + 23])
            weights[i] = list(w)
            bone_indices[i] = list(bi)

    indices = [0] * (tri_count * 3)
    for i in range(tri_count * 3):
        v = struct.unpack_from('<H', b, tri_at + i * 2)[0]
        if v >= n:
            return None
        indices[i] = v

    m.positions = positions
    m.uvs = uvs
    m.normals = normals
    m.indices = indices
    m.weights = weights if skin else None
    m.bone_indices = bone_indices if skin else None
    return m


def decode(b, want_skin=True):
    """Decode every mesh group of a geometry file -> [Mesh] or None."""
    layout = struct_layout(b)
    if layout is None:
        return None
    meshes = []
    for bi, groups in layout:
        for gi, group in enumerate(groups):
            m = decode_group(b, group.at, group.end, want_skin)
            if m is not None:
                m.block = bi
                m.group = gi
                meshes.append(m)
    return meshes or None


def block_group_counts(b):
    layout = struct_layout(b)
    if layout is None:
        return []
    return [len(groups) for _, groups in layout]


def load(path, want_skin=True):
    with open(path, 'rb') as fh:
        return decode(fh.read(), want_skin)
