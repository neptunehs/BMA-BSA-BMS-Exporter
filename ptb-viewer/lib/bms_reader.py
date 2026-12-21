#!/usr/bin/env python3
"""
Pure-Python reader for King's Bounty: Crossworlds .bms / .bma files.
Converts to WaveFront OBJ (mirrors BmaBms2OBJ.exe behaviour).

Usage:
  python bms_reader.py model.bms [-o output.obj] [--extract-normals] [--flip-v]
"""

import argparse
import base64
import json
import math
import os
import struct
import sys

# ── Label Hash ───────────────────────────────────────────────────────
# Engine's engine-routine: lowercase char, rotate left by (pos%32), XOR accumulate

def label_hash(s: str) -> int:
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1f
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h

# ── Section Labels (engine engine-routine + engine-routine) ─────────────

# Format
VERSION_SENTINEL = 0x00040006

# Header labels
LABEL_MESH_HEADER      = label_hash("MeshHeader")       # 0x0000A34B
LABEL_SKELETON2        = label_hash("Skeleton2")         # 0x00001441

# Section labels
LABEL_MESH_MATERIALS         = label_hash("MeshMaterials")        # 0x0005535B
LABEL_MESH_FRAGMENTS_SKINNED = label_hash("MeshFragmentsSkinned") # 0x02238ECB
LABEL_MESH_FRAGMENTS_STATIC  = label_hash("MeshFragmentsStatic")  # 0x010C4ECB
LABEL_MESH_FRAGMENTS_TILED   = label_hash("MeshFragmentsTiled")   # 0x008A6ECB
LABEL_MESH_VERTICES_SKINNED  = label_hash("MeshVerticesSkinned")  # 0x01119C6B
LABEL_MESH_VERTICES_STATIC   = label_hash("MeshVerticesStatic")   # 0x00867C6B
LABEL_MESH_VERTICES_TILED    = label_hash("MeshVerticesTiled")    # 0x00456C6B
LABEL_MESH_INDICES           = label_hash("MeshIndices")           # 0x000141FB
LABEL_MESH_BONE_BOXES        = label_hash("MeshBoneBoxes")         # 0x000564EB

# Shadow labels
LABEL_SHADOW_GEOMETRY    = label_hash("ShadowGeometry")    # 0x000AA057
LABEL_SHADOW_INDEX_BUF   = label_hash("ShadowIndexBuffer") # 0x0050E957
LABEL_SHADOW_VERTEX_BUF  = label_hash("ShadowVertexBuffer")# 0x00A1EB17
LABEL_SHADOW_FRAGMENTS   = label_hash("ShadowFragments")   # 0x0016B997

VFMT1_SIZE = 16
VFMT3_SIZE = 24
VFMT5_SIZE = 24
VFMT7_SIZE = 32

# ── Header flags (engine engine-routine) ─────────────────────────────────
FLAG_SKINNED  = 0x01
FLAG_TILED    = 0x02
FLAG_LAYERED  = 0x08        # vertex/index arrays hold `layers` copies (layer 0 = mesh)
FLAG_ADAPTIVE = 0x20000000

# Engine layer count: layers = ((flags & 8) ? 0xB : 0) + 1
#   the engine 2787503 / 2787507; the engine 1608646-1608661
#   (`and cl,8` / `neg`/`sbb` / `and 0Bh` / `inc` -> var_660)
# A layered file repeats the WHOLE vertex array and the WHOLE index array `layers`
# times, back to back.  Layer 0 is the mesh itself (its indices are [0, vert_count-1]);
# layers 1..N-1 are additional copies that this reader skips (NOT preserved on
# round-trip -- see bms-format.md "Layered Vertex/Index Arrays").
LAYER_BIT_COUNT = 0xB

def to_s16(v: int) -> int:
    return v - 0x10000 if v >= 0x8000 else v

def unpack_normal(dw: int):
    nx = ((dw >> 16) & 0xFF) / 127.5 - 1.0
    ny = ((dw >> 8) & 0xFF) / 127.5 - 1.0
    nz = (dw & 0xFF) / 127.5 - 1.0
    return nx, ny, nz


def read_bms(path: str, strict_verify: bool = False):
    with open(path, "rb") as fh:
        data = fh.read()

    def read_label(expected_name: str = ""):
        nonlocal pos
        val = struct.unpack("<I", data[pos:pos+4])[0]
        if expected_name:
            expected = label_hash(expected_name)
            if strict_verify:
                assert val == expected, \
                    f"At offset {pos}: expected label '{expected_name}' (0x{expected:08X}), got 0x{val:08X}"
        pos += 4
        return val

    pos = 0
    version = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
    hdr_label = read_label()
    assert hdr_label == LABEL_MESH_HEADER, \
        f"Not a BMA/BMS file (expected MeshHeader 0x{LABEL_MESH_HEADER:08X}, got 0x{hdr_label:08X})"

    flags = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
    adaptive = bool(flags & 0x20000000)
    # 2026-10-16 (round 4): flags bit3 (0x08) = LAYERED.  The engine computes
    #   layers = ((flags & 8) ? 0xB : 0) + 1
    # (the engine 2787503/2787507, the engine 1608646-1608661), i.e. 12 layers when
    # bit3 is set, else 1.  The corpus survey (models/, 2684 files) found 242
    # bit3 files -- ALL of them .bms, 0 .bma -- and 240 of those 242 are exactly
    # the files this reader used to fail on ("unpack requires a buffer of ...").
    layers = (LAYER_BIT_COUNT if (flags & FLAG_LAYERED) else 0) + 1

    # Engine default (engine-routine constructor): 512.0.
    # Non-adaptive files do NOT store mainscale in the header.
    mainscale = 512.0
    if adaptive:
        mainscale = struct.unpack("<f", data[pos:pos+4])[0]; pos += 4

    # First section label after MeshHeader flags:
    #   LABEL_SKELETON2 = BMA (skeleton follows)
    #   LABEL_MESH_MATERIALS = BMS (no skeleton, materials directly)
    section_label = read_label()
    is_bma = (section_label == LABEL_SKELETON2)
    if is_bma:
        assert section_label == LABEL_SKELETON2, \
            f"Expected Skeleton2 label 0x{LABEL_SKELETON2:08X}, got 0x{section_label:08X}"
    else:
        assert section_label == LABEL_MESH_MATERIALS, \
            f"Unknown section label 0x{section_label:08X} (not Skeleton2 nor MeshMaterials)"

    # ── Skeleton (BMA only) ───────────────────────────────────────
    # Format per bone (verified against real game files):
    #   [4]  name_len (DWORD length of name string)
    #   [L]  name (L = name_len bytes, UTF-8)
    #   [1]  NUL terminator
    #   [4]  parent index (int32)
    #   [12] vStart (3 floats)
    #   [12] vEnd (3 floats)
    #   [12] bsCenter (3 floats)
    #   [4]  bsRange (float)
    #   [4]  bFlags (DWORD)
    #   [64] tmInitial (16 floats = 4x4 matrix, row-major)
    # Total: 121 + name_len
    skeleton = []  # list of (name, parent, v_start, v_end, bs_center, bs_range, flags, matrix_16)
    if is_bma:
        skel_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        for _ in range(skel_count):
            name_len = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
            name = data[pos:pos+name_len].decode("utf-8", errors="replace"); pos += name_len
            pos += 1  # skip NUL terminator after name (C++ SerializeString always writes it)
            parent = struct.unpack("<i", data[pos:pos+4])[0]; pos += 4
            v_start = struct.unpack("<fff", data[pos:pos+12]); pos += 12  # Vector3
            v_end = struct.unpack("<fff", data[pos:pos+12]); pos += 12
            bs_center = struct.unpack("<fff", data[pos:pos+12]); pos += 12
            bs_range = struct.unpack("<f", data[pos:pos+4])[0]; pos += 4
            bflags = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
            matrix = struct.unpack("<16f", data[pos:pos+64]); pos += 64  # 4x4 matrix
            skeleton.append((name, parent, v_start, v_end, bs_center, bs_range, bflags, matrix))

    # ── Materials ──────────────────────────────────────────────────
    # After skeleton (BMA) or after header (BMS), the MeshMaterials
    # label precedes material data.
    # For BMA, the skeleton ends and we find MeshMaterials here.
    # For BMS, section_label already consumed the MeshMaterials label.
    if not is_bma:
        pass  # MeshMaterials label was already consumed as section_label
    mat_label = read_label() if is_bma else section_label
    if strict_verify:
        assert mat_label == LABEL_MESH_MATERIALS, \
            f"Expected MeshMaterials at materials start, got 0x{mat_label:08X}"
    mat_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
    mat_data_start = pos  # save for opaque material data capture
    fragment_label = LABEL_MESH_FRAGMENTS_STATIC if not is_bma else LABEL_MESH_FRAGMENTS_SKINNED
    mat_buf = data[pos:pos+mat_count*1024]

    # Find the fragment section label (which marks end of materials)
    marker_off = -1
    for i in range(len(mat_buf) - 4):
        if struct.unpack("<I", mat_buf[i:i+4])[0] == fragment_label:
            marker_off = pos + i
            break
    assert marker_off >= 0, f"Fragment section label 0x{fragment_label:08X} not found after materials"

    # Capture raw material data (for opaque round-trip preservation)
    # NOTE: captured for BOTH BMA and BMS (2026-08-03). Previously BMS returned
    # b"" here, which made round-tripping v5 files lose the original material
    # and caused the game to freeze (v5 files must NOT get v6+ key-value material).
    material_data_raw = data[mat_data_start:marker_off]

    # Extract texDiffuse textures
    tex_names = []
    search_start = pos
    search_end = marker_off
    while True:
        idx = data.find(b"texDiffuse", search_start, search_end)
        if idx < 0:
            break
        path_len = struct.unpack("<I", data[idx+15:idx+19])[0]
        tex_name = data[idx+19:idx+19+path_len].decode("utf-8", errors="replace")
        tex_names.append(tex_name)
        search_start = idx + 19 + path_len

    pos = marker_off + 4  # skip marker

    # ── Groups / Fragments ─────────────────────────────────────────
    part_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4

    groups = []
    for i in range(part_count):
        vfmt = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        mat_id = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        idx_off = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        idx_sz = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        vert_off = 0
        bones_per_vert = 0
        bone_remap = []
        if (version & 0xFF) >= 7:
            vert_off = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
        if is_bma:
            bones_per_vert = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
            bone_remap = list(data[pos:pos+16]); pos += 16
        groups.append((vfmt, mat_id, idx_off, idx_sz, vert_off, bones_per_vert, bone_remap))

    # MeshVertices section label between groups and vertex data.
    vert_label = read_label()
    expected_vert_label = LABEL_MESH_VERTICES_SKINNED if is_bma else LABEL_MESH_VERTICES_STATIC
    if strict_verify:
        assert vert_label == expected_vert_label, \
            f"Expected vert label 0x{expected_vert_label:08X}, got 0x{vert_label:08X}"

    # ── Vertices ───────────────────────────────────────────────────
    vert_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4

    vfmt_primary = groups[0][0] if groups else 1
    if vfmt_primary == 1:
        fmt_size = VFMT1_SIZE
    elif vfmt_primary == 3:
        fmt_size = VFMT3_SIZE
    elif vfmt_primary == 5:
        fmt_size = VFMT5_SIZE
    elif vfmt_primary == 7:
        fmt_size = VFMT7_SIZE
    else:
        raise ValueError(f"Unknown VFMT {vfmt_primary}")

    verts = []
    for i in range(vert_count):
        raw = data[pos:pos+fmt_size]; pos += fmt_size
        off = 0
        px, py, pz, ps = struct.unpack("<HHHH", raw[off:off+8]); off += 8
        sx, sy, sz = to_s16(px), to_s16(py), to_s16(pz)

        # ── Position decode: chosen by MESH KIND, not by the adaptive flag ──
        #   skinned .bma (Skeleton2 present): raw = coord * scale
        #                                     decode = raw / scale
        #   static  .bms (no Skeleton2)     : raw = (1 + coord) * scale / 2
        #                                     decode = 2 * raw / scale - 1
        # The adaptive flag only decides where `scale` comes from:
        #   ps (per-vertex WORD, == (int)mainscale) or the header mainscale
        #   (512.0 when the header has no mainscale field).
        #
        # 2026-10-16: this was previously branching on `adaptive`, which made
        # ADAPTIVE .bms files decode as `raw/scale` (half size, +0.5 offset).
        # Evidence: 85 same-name .bms/.bma twin pairs -- with the .bma side
        # decoded at `raw/scale`, 36 twins' bounding boxes agree (max|d| <=
        # 0.05) ONLY under `2*raw/scale - 1` on the .bms side (30 of those are
        # ADAPTIVE .bms) and 0/85 agree under `raw/scale`; whole-corpus ground
        # statistics over models/ (2684 files) agree (see bms-format.md
        # "Adaptive Scaling").
        # 2026-08-27 (kept): the old shared `*2-1` formula was also wrong for
        # non-adaptive BMA -- an 88-file bind-alignment scan aligns `packed/ps`
        # with each file's embedded bind skeleton at median IoU 0.480 (better
        # in 86/88) while `*2-1` scores 0.018 (better in 0/88).
        # The scale source (2026-10-25 correction, bms-format.md "Practical
        # difference"): for ADAPTIVE files the engine decodes positions with
        # c8.z = 1 / header-float-mainscale and overwrites the pos_w WORD with
        # (short)(int)mainscale (the disassembly 2787722-2787724), so `ps` is a TRUNCATED
        # value -- preferring it scales every coordinate by
        # mainscale/int(mainscale) (measured: 113/167 homm5 adaptive .bms have a
        # fractional mainscale; polySurface394 read back +1.256 on ~298 units
        # while the quantisation step is 0.02). Only non-adaptive files, whose
        # header carries no scale field, fall back to `ps` and then to 512.0.
        if adaptive:
            scale = mainscale
        else:
            scale = ps if ps else mainscale
        if is_bma:
            dx = sx / scale
            dy = sy / scale
            dz = sz / scale
        else:
            dx = (sx * 2.0 / scale) - 1.0
            dy = (sy * 2.0 / scale) - 1.0
            dz = (sz * 2.0 / scale) - 1.0

        nrm = struct.unpack("<I", raw[off:off+4])[0]; off += 4
        nx, ny, nz = unpack_normal(nrm)

        s_vec, t_vec = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        if vfmt_primary in (5, 7):
            s_raw = struct.unpack("<I", raw[off:off+4])[0]; off += 4
            t_raw = struct.unpack("<I", raw[off:off+4])[0]; off += 4
            s_vec = unpack_normal(s_raw)
            t_vec = unpack_normal(t_raw)

        pu, pv = struct.unpack("<HH", raw[off:off+4]); off += 4
        u = pu / 2048.0
        v = pv / 2048.0

        bones = []
        weights = 0
        if vfmt_primary in (3, 7):
            bones = list(raw[off:off+4]); off += 4
            weights = struct.unpack("<I", raw[off:off+4])[0]; off += 4

        # Bones are stored as palette slot indices (0-15 per group).
        # c10.w=255 cancels D3DCOLOR → a0.x = byte = slot index. No remap needed.
        # A weight-0 lane may carry any byte (engine data uses 0x54/0xFF/0x10);
        # it is normalised to 255 after the read loop below.
        verts.append({
            "pos": (dx, dy, dz),
            "normal": (nx, ny, nz),
            "uv": (u, v),
            "s": s_vec,
            "t": t_vec,
            "bones": list(bones),
            "weights": weights,
        })

    # ── Layered vertex arrays (flags bit3) ─────────────────────────
    # Layers 1..N-1 follow layer 0 contiguously (same fmt_size each).  Measured on
    # layered corpus files: the vertex span is vert_count * fmt_size * 12 (e.g.
    # aut_stones06: 288 B/vert = 12 x 24 B).  Engine loop bound `v128 * *(this+28)`
    # with `*(this+28)` = layers (the engine 2787726-2787730).
    if layers > 1:
        pos += (layers - 1) * vert_count * fmt_size

    # MeshIndices section label between vertices and index data
    idx_label = read_label()
    if strict_verify:
        assert idx_label == LABEL_MESH_INDICES, \
            f"Expected MeshIndices label 0x{LABEL_MESH_INDICES:08X}, got 0x{idx_label:08X}"

    # ── Indices ────────────────────────────────────────────────────
    idx_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
    indices = list(struct.unpack(f"<{idx_count}H", data[pos:pos+idx_count*2])); pos += idx_count*2

    # ── Layered index arrays (flags bit3) ──────────────────────────
    # Index layer L = layer 0 words + L * vert_count (measured identity on layered
    # files); each extra layer is idx_count * 2 bytes.  Index span measured =
    # idx_count * 24 for 12 layers.  Engine: per-layer count `... / v128` and read
    # size `2 * v128 * v136` (the engine 2787744-2787755, the engine 1609076-1609116).
    if layers > 1:
        pos += (layers - 1) * idx_count * 2

    # Bones are palette slot indices (no slot→global remap needed; the bone_remap
    # table is applied by the engine at render time, not by the reader).
    # Normalise the NO_BONE sentinel to a single internal value (255).
    #
    # 2026-10-12 (docs/bma-nobone-sentinel-resolution.md): the rule is widened
    # from `b == 84` to `b > 15`.  The vertex byte is a *slot* index, so the
    # valid domain for a live lane is 0-15; anything above that is by
    # definition a padding marker.  The 806-file models/ census proves this is safe:
    # 1,653,511 weighted lanes, EVERY one in [0,15].  The 806-file models/
    # census shows only TWO pad values -- 0x54 (88.43 %) and 0xFF (11.57 %).
    # A third value, 0x10, was reported earlier but came from atoms/, which is
    # NOT an original-game corpus (see the retraction in bma-format.md), so it
    # is NOT engine behaviour.  NOTE: widening b == 84 -> b > 15 is therefore a
    # ROBUSTNESS GENERALISATION, not a fix -- on all 806 files the old rule
    # already mapped both real pads to 255.
    # NOTE: a real bone 84 can only ever appear in a group's bone_remap table,
    # never in a vertex lane -- so no bone_count guard is needed (the old spec
    # claim "only when bone_count <= 84" was wrong, and the code never had one).
    for vi in range(len(verts)):
        verts[vi]['bones'] = [255 if b > 15 else b for b in verts[vi]['bones']]

    # ── Trailing data (BMA: MeshBoneBoxes tail, preserve opaque) ───
    trailing_data_raw = data[pos:] if is_bma and pos < len(data) else b""

    # ── Shadow geometry (BMS only) ─────────────────────────────────
    shadow_indices = []
    shadow_verts = []
    if not is_bma and pos < len(data):
        remaining = len(data) - pos
        if remaining >= 4:
            label_geo = struct.unpack("<I", data[pos:pos+4])[0]
            if label_geo == LABEL_SHADOW_GEOMETRY:
                pos += 4
                label_ib = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
                if label_ib == LABEL_SHADOW_INDEX_BUF:
                    si_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
                    shadow_indices = list(struct.unpack(f"<{si_count}H", data[pos:pos+si_count*2])); pos += si_count*2
                label_vb = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
                if label_vb == LABEL_SHADOW_VERTEX_BUF:
                    sv_count = struct.unpack("<I", data[pos:pos+4])[0]; pos += 4
                    for _ in range(sv_count):
                        # Engine shadow vertex record = 12 bytes:
                        #   s16 x / s16 y / s16 z / WORD w (unconditionally rewritten
                        #   with (int)mainscale at load) / 2 unused bytes.
                        # the engine 2787832-2787838: read(...,12),
                        #   `*(_WORD *)(v72 + 6) = (int)mainscale`, `v72 += 12`;
                        # the engine 1609304 (`mov edx,0Ch` stride) / 1609332
                        #   (`push 0Ch`) / 1609339 (`mov [ebx+6],ax`) / 1609344.
                        # The old reader used `<hhhh` (8 bytes) and desynced the tail.
                        sv = struct.unpack("<hhhh", data[pos:pos+8]); pos += 12
                        shadow_verts.append(sv)

    return {
        "version": version,
        "flags": flags,
        "is_bma": is_bma,
        "adaptive": adaptive,
        "layers": layers,
        "mainscale": mainscale,
        "tex_names": tex_names,
        "groups": groups,
        "verts": verts,
        "indices": indices,
        "shadow_indices": shadow_indices,
        "shadow_verts": shadow_verts,
        "skeleton": skeleton,
        "material_data_raw": material_data_raw,
        "trailing_data_raw": trailing_data_raw,
    }


def write_obj(mesh, dst: str, extract_normals: bool = True, flip_v: bool = True,
              extract_materials: bool = True):
    with open(dst, "w") as f:
        # MTL reference
        if extract_materials and mesh["tex_names"]:
            mtl_path = os.path.splitext(dst)[0] + ".mtl"
            f.write(f"mtllib {os.path.basename(mtl_path)}\n")

        # Positions
        for v in mesh["verts"]:
            px, py, pz = v["pos"]
            f.write(f"v {px:.9f} {py:.9f} {pz:.9f}\n")

        # UVs (flip V per converter default)
        for v in mesh["verts"]:
            u, vt = v["uv"]
            if flip_v:
                vt = 1.0 - vt
            f.write(f"vt {u:.9f} {vt:.9f}\n")

        # Normals
        if extract_normals:
            for v in mesh["verts"]:
                nx, ny, nz = v["normal"]
                f.write(f"vn {nx:.9f} {ny:.9f} {nz:.9f}\n")

        # Faces
        base_vert = 1
        for gi, g in enumerate(mesh["groups"]):
            vfmt, mat_id, idx_off, idx_sz, vert_off, _, _ = g
            f.write(f"g Group_#{gi}\n")
            if extract_materials and mesh["tex_names"]:
                f.write(f"usemtl material_#{mat_id}\n")
            f.write("s 1\n")
            actual_sz = idx_sz - (idx_sz % 3)
            for j in range(idx_off, idx_off + actual_sz, 3):
                i0 = mesh["indices"][j] + 1 + base_vert - 1
                i1 = mesh["indices"][j+1] + 1 + base_vert - 1
                i2 = mesh["indices"][j+2] + 1 + base_vert - 1
                if extract_normals:
                    f.write(f"f {i0}/{i0}/{i0} {i1}/{i1}/{i1} {i2}/{i2}/{i2}\n")
                else:
                    f.write(f"f {i0}/{i0} {i1}/{i1} {i2}/{i2}\n")

    # MTL file
    if extract_materials and mesh["tex_names"]:
        mtl_path = os.path.splitext(dst)[0] + ".mtl"
        with open(mtl_path, "w") as f:
            for i, tex in enumerate(mesh["tex_names"]):
                f.write(f"newmtl material_#{i}\n")
                f.write("Ka 0.200000 0.200000 0.200000\n")
                f.write("Kd 0.800000 0.800000 0.800000\n")
                f.write("Ks 0.000000 0.000000 0.000000\n")
                f.write("Ns 0.000000\n")
                f.write(f"map_Kd .\\{tex}\n")


def write_alpha_json(mesh, dst_json: str) -> None:
    """
    Write the companion α JSON file for BMA/BMS roundtrip (2026-08-03:
    BMS now supported too — the JSON preserves material_data for v5 files).

    Preserves all data not representable in OBJ:
      - skeleton (bone hierarchy, matrices, bounding spheres)  [BMA only]
      - per-vertex bone indices and weights                   [BMA only]
      - fragment bone remap tables                            [BMA only]
      - raw material-section bytes (material_data)            [BOTH BMA and BMS]
      - version, flags, and mainscale
    """
    # ── Build bone entries ────────────────────────────────────────
    bones_json = []
    for sk in mesh["skeleton"]:
        name, parent, v_start, v_end, bs_center, bs_range, bflags, matrix = sk
        bones_json.append({
            "name": name,
            "parent": parent,
            "v_start": list(v_start),
            "v_end": list(v_end),
            "bs_center": list(bs_center),
            "bs_range": bs_range,
            "flags": bflags,
            "matrix": list(matrix),
        })

    # ── Build vertex bone/weight entries ──────────────────────────
    verts_json = []
    for v in mesh["verts"]:
        verts_json.append({
            "bones": v["bones"],
            "weights": v["weights"],
        })

    # ── Build group entries ───────────────────────────────────────
    groups_json = []
    for g in mesh["groups"]:
        vfmt, mat_id, idx_off, idx_sz, vert_off, bones_per_vert, bone_remap = g
        groups_json.append({
            "vfmt": vfmt,
            "mat_id": mat_id,
            "idx_off": idx_off,
            "idx_sz": idx_sz,
            "vert_off": vert_off,
            "bones_per_vert": bones_per_vert,
            "bone_remap": bone_remap,
        })

    # ── Build root ────────────────────────────────────────────────
    root = {
        "version": mesh["version"],
        "flags": mesh["flags"],
        "mainscale": mesh["mainscale"],
        "bones": bones_json,
        "vertices": verts_json,
        "groups": groups_json,
        "material_data": base64.b64encode(mesh["material_data_raw"]).decode(),
        "tail_data": base64.b64encode(mesh["trailing_data_raw"]).decode(),
    }

    os.makedirs(os.path.dirname(dst_json) or ".", exist_ok=True)
    with open(dst_json, "w", encoding="utf-8") as f:
        json.dump(root, f, indent=2, ensure_ascii=False)
    print(f"[ok] Wrote {dst_json}  ({len(bones_json)} bones, {len(verts_json)} verts)")


def main():
    parser = argparse.ArgumentParser(
        description="Read King's Bounty .bms/.bma and write .obj (pure Python).",
    )
    parser.add_argument("input", help="Input .bms or .bma file")
    parser.add_argument("-o", "--output", help="Output .obj path (default: input path + .obj)")
    parser.add_argument("--extract-normals", action="store_true", default=False,
                        help="Extract vertex normals")
    parser.add_argument("--flip-v", action="store_true", default=True,
                        help="Flip V texture coordinate (default: True)")
    parser.add_argument("--no-materials", action="store_true",
                        help="Skip material extraction")
    parser.add_argument("--alpha", action="store_true", default=None,
                        help="Write companion α JSON for roundtrip "
                             "(default: auto for BMA, off for BMS; "
                             "BMS JSON preserves material_data for v5 files)")
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] File not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    # Route BMA files to bma_reader.py
    ext = os.path.splitext(args.input)[1].lower()
    if ext == ".bma":
        print(f"[error] Use bma_reader.py for .bma files:\n"
              f"        python bma_reader.py {args.input} [options]", file=sys.stderr)
        sys.exit(1)

    print(f"[info] Reading {args.input} ...")
    mesh = read_bms(args.input)
    print(f"       {'BMA' if mesh['is_bma'] else 'BMS'} | "
          f"{len(mesh['verts'])} verts, {len(mesh['indices'])} indices, "
          f"{len(mesh['groups'])} groups")

    dst = args.output or os.path.splitext(args.input)[0] + ".obj"
    write_obj(mesh, dst,
              extract_normals=args.extract_normals,
              flip_v=args.flip_v,
              extract_materials=not args.no_materials)
    print(f"[ok] Wrote {dst}")

    # Write companion JSON for BMA (and BMS since 2026-08-03 — BMS alpha JSON
    # preserves the original v5 fixed-structure material via material_data).
    do_alpha = args.alpha if args.alpha is not None else mesh["is_bma"]
    if do_alpha:
        dst_json = os.path.splitext(dst)[0] + ".json"
        write_alpha_json(mesh, dst_json)


if __name__ == "__main__":
    main()
