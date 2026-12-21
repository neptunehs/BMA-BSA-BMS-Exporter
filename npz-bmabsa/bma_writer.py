#!/usr/bin/env python3
"""
BMA Writer — write King's Bounty: Crossworlds .bma (skinned mesh) files
from WaveFront .obj + companion α JSON.

The companion JSON is produced by ``bma_reader.py --alpha`` and preserves
all non-geometric data: skeleton, per-vertex bone assignments, fragment
bone remap tables, and file header metadata.

Usage:
    python bma_writer.py input.obj input.json output.bma [options]

Options:
    --tex TEXTURE        Diffuse texture name (default: "" = no texture, white shader).
    --tex-specular FILE  Specular texture name (default: "" = fallback "white.dds").
    --tex-env FILE       Environment map texture name (default: "" = fallback "white.dds").
    --flip-v             Flip V texture coordinate before writing (default: True).

Round-trip verification:
    python bma_reader.py model.bma -o out.obj  (alpha JSON written by default)

    python bma_reader.py roundtrip.bma -o verify.obj
    # compare verify.obj with out.obj
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import struct
import sys
from typing import Any, Dict, List, Optional, Tuple


# ──────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────

# Engine label hash (the engine label-hash routine): lowercase char, rotate by pos%32, XOR accumulate
def label_hash(s: str) -> int:
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1f
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h

LABEL_MESH_HEADER      = label_hash("MeshHeader")        # 0x0000A34B (header magic)
LABEL_SKELETON2        = label_hash("Skeleton2")          # 0x00001441 (skinned type sig)
LABEL_MESH_MATERIALS   = label_hash("MeshMaterials")      # 0x0005535B
LABEL_MESH_FRAGMENTS   = label_hash("MeshFragmentsSkinned") # 0x02238ECB
LABEL_MESH_VERTICES    = label_hash("MeshVerticesSkinned") # 0x01119C6B
LABEL_MESH_INDICES     = label_hash("MeshIndices")         # 0x000141FB

MESH_UV_SCALE = 2048.0
MESH_NO_BONE = 255


# ──────────────────────────────────────────────────────────────────────
# Round-trip Detection & Slot→Global Conversion
# ──────────────────────────────────────────────────────────────────────

def _detect_roundtrip(
    vert_bones: List[List[int]],
    bones_list: List[dict],
) -> bool:
    """Detect if *vert_bones* contains palette slot indices (roundtrip) or
    global bone indices (FBX pipeline).

    If the skeleton has more than 16 bones but all non-255 vertex bone values
    are ≤ 15, the data must be slot indices from the round-trip pipeline.
    With ≤ 16 bones, global and slot indices are indistinguishable and the
    conversion would be a no-op, so we skip detection.
    """
    bone_count = len(bones_list)
    if bone_count <= 16:
        return False

    for vb in vert_bones:
        for b in vb:
            if b != 255 and b > 15:
                return False  # Found a global index → FBX pipeline

    return True  # All non-255 values in [0,15] with >16 bones → slot indices


def _build_vert_to_group_map(
    indices: List[int],
    groups_list: List[dict],
    vert_count: int,
) -> List[int]:
    """Build a per-vertex mapping to the first group that references it.

    Each group's index range ``[idx_off, idx_off+idx_sz)`` spans a contiguous
    chunk of the flat index buffer.  Every vertex referenced by any index in
    that range is considered to belong to that group.  A vertex may be
    referenced by multiple groups (boundary case); the first matching group
    wins.

    Returns a list of group indices, one per vertex, defaulting to 0.
    """
    if not groups_list:
        return [0] * vert_count

    # Build per-group sets of referenced vertex indices
    group_vert_sets = []
    for g in groups_list:
        start = g.get("idx_off", 0)
        count = g.get("idx_sz", 0)
        end = min(start + count, len(indices))
        verts_in_group = set()
        for j in range(start, end):
            vi = indices[j]
            if 0 <= vi < vert_count:
                verts_in_group.add(vi)
        group_vert_sets.append(verts_in_group)

    # For each vertex find the first group that contains it
    vert_to_group = [0] * vert_count
    for vi in range(vert_count):
        for gi, vset in enumerate(group_vert_sets):
            if vi in vset:
                vert_to_group[vi] = gi
                break

    return vert_to_group


def _convert_slot_to_global(
    vert_bones: List[List[int]],
    groups_list: List[dict],
    indices: List[int],
) -> List[List[int]]:
    """Convert palette slot indices (0-15) to global bone indices.

    Uses each group's ``bone_remap[16]`` table to resolve slot → global.
    Slot 255 (NO_BONE) is passed through unchanged.  Slot values outside
    the remap table length fall back to the NO_BONE sentinel (255), never
    to slot 0 -- slot 0 is a real bone ( "NO_BONE Handling").
    """
    if not groups_list:
        return vert_bones

    vert_count = len(vert_bones)
    vert_to_group = _build_vert_to_group_map(indices, groups_list, vert_count)

    result: List[List[int]] = []
    for vi, bones in enumerate(vert_bones):
        gi = vert_to_group[vi]
        remap = groups_list[gi].get("bone_remap", list(range(16)))
        global_bones = []
        for b in bones:
            if b == 255:
                global_bones.append(255)
            elif 0 <= b < len(remap):
                global_bones.append(remap[b])
            else:
                global_bones.append(255)  # NO_BONE sentinel, NOT slot 0
        result.append(global_bones)

    return result


# ──────────────────────────────────────────────────────────────────────
# OBJ Parsing (imported from bms_writer)
# ──────────────────────────────────────────────────────────────────────

# We reuse the parser from bms_writer.
from bms_writer import parse_obj, ObjData  # noqa: E402


# ──────────────────────────────────────────────────────────────────────
# Packing Helpers
# ──────────────────────────────────────────────────────────────────────

def pack_pos_skinned(
    pos: Tuple[float, float, float], scale: float, adaptive: bool = True
) -> Tuple[int, int, int, int]:
    """
    Pack a skinned-mesh vertex position.

    **Adaptive** (flags bit 0x20000000 set)::

        packed = coord * scale

    **Non-adaptive** (flags bit 0x20000000 clear)::

        packed = coord * ps        (ps = 512)

    The 4th short holds the per-vertex **scale** (``ps``), used by the engine for
    decode via ``coord = raw / ps`` (both adaptive and non-adaptive BMA).
    (2026-08-27: non-adaptive pack was ``(coord+1)*ps*0.5`` with a ``*2/ps-1``
    decode — that normalized [-1,1] convention belongs to non-adaptive BMS
    (static), not BMA. Original non-adaptive BMA stores raw = coord*512; the
    engine divides by ps. See  correction + 88-file evidence.)
    """
    x, y, z = pos
    if adaptive:
        px = int(round(x * scale))
        py = int(round(y * scale))
        pz = int(round(z * scale))
        ps_val = int(scale) & 0xFFFF
    else:
        ps_val = 0x0200
        px = int(round(x * ps_val))
        py = int(round(y * ps_val))
        pz = int(round(z * ps_val))
    # Clamp to signed 16-bit range, then mask to unsigned
    px = max(-32768, min(32767, px)) & 0xFFFF
    py = max(-32768, min(32767, py)) & 0xFFFF
    pz = max(-32768, min(32767, pz)) & 0xFFFF
    # In non‑adaptive mode the engine divides by ps (not mainscale) to
    # reconstruct the position, so we store the canonical value 0x0200 (512)
    # that every original non‑adaptive BMA uses.  Zero would cause the
    # engine to fall back to mainscale and produce deformed geometry.
    ps = ps_val
    return (px, py, pz, ps)


def pack_normal(normal: Tuple[float, float, float]) -> int:
    """
    Pack a unit normal into a DWORD.

    Matches ``PackVector`` in the reference SDK exporter::

        comp = int((1.0 + value) * 127.5), clamped to [0, 255]
        result = Z | (Y << 8) | (X << 16) | (0xFF << 24)
    """
    nx, ny, nz = normal
    r = int(round((1.0 + nx) * 127.5))
    g = int(round((1.0 + ny) * 127.5))
    b = int(round((1.0 + nz) * 127.5))
    r = max(0, min(255, r))
    g = max(0, min(255, g))
    b = max(0, min(255, b))
    # Z | Y<<8 | X<<16 | 0xFF<<24
    return (b) | (g << 8) | (r << 16) | (0xFF << 24)


def pack_uv(uv: Tuple[float, float]) -> Tuple[int, int]:
    """
    Pack a UV coordinate pair into unsigned 16-bit shorts.

    Matches ``PackTex`` in the reference SDK exporter with MESH_UV_SCALE = 2048.0::

        packed = value * 2048.0

    UV coordinates are packed as-is (u * 2048).  Do NOT fold into [0,1) —
    original game BMAs legitimately store UV > 1 (tiling textures; e.g.
    elf.bma up to v=29), and the engine reads UV as SHORT2 (signed).  Folding
    collapses distinct UVs and breaks wrap-addressed triangles crossing the
    0/1 boundary (see  → UV V 方向约定, 2026-08-03).
    """
    u, v = uv
    pu = int(u * MESH_UV_SCALE + 0.5) & 0xFFFF
    pv = int(v * MESH_UV_SCALE + 0.5) & 0xFFFF
    return (pu, pv)


# ──────────────────────────────────────────────────────────────────────
# JSON Parsing
# ──────────────────────────────────────────────────────────────────────

def load_alpha_json(path: str) -> dict:
    """Load the companion α JSON file."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ──────────────────────────────────────────────────────────────────────
# Material Section Builder
# ──────────────────────────────────────────────────────────────────────

# Shader parameter block for k_specularenvspecmask (57 bytes raw value data,
# excludes the 4-byte value_type written by _write_mat_key).
# These are NOT floats — they are raw DWORD fields interpreted by the engine.
# DWORDs: [ 0]=0x0000fb00  [ 1]=0x00000000  [ 2]=0x00000000  [ 3]=0x00000300
#         [ 4]=0x00000000  [ 5]=0x00000000  [ 6]=0x0000ff00  [ 7]=0x00000000
#         [ 8]=0x80000000  [ 9]=0x4ccccd3f  [10]=0x8000003e  [11]=0x0000003f
#         [12]=0x00000040  [13]=0xcccccd00  [14]=partial(0x0a3d)
_DEFAULT_SHADER_PARAMS = bytes.fromhex(
    "00fb0000000000000000000000030000"
    "000000000000000000ff000000000000"
    "000000803fcdcc4c3e0000803f000000"
    "4000000000cdcccc3d"
)

# Shader parameter block for k_diffuse (57 bytes, type-0 vt=0), extracted
# verbatim from original models/archer.bma (2026-07-31).
# Differs from k_specularenvspecmask: DWORD[0]=0x00008000 (vs 0x0000fb00),
# DWORD[3]=0x00000200 (vs 0x00000300); DWORDs [4]-[14] identical.  DWORDs
# (2026-07-31 byte-level verification against models/archer.bma):
#   [ 0]=0x00008000  [ 1]=0x00000000  [ 2]=0x00000000  [ 3]=0x00000200
#   [ 4]=0x00000000  [ 5]=0x00000000  [ 6]=0x0000ff00  [ 7]=0x00000000
#   [ 8]=0x80000000  [ 9]=0x4ccccd3f  [10]=0x8000003e  [11]=0x0000003f
#   [12]=0x00000040  [13]=0xcccccd00  [14]=partial(0x3d)
_DEFAULT_KDiffuse_PARAMS = bytes.fromhex(
    "00800000000000000000000000020000"
    "000000000000000000ff000000000000"
    "000000803fcdcc4c3e0000803f000000"
    "4000000000cdcccc3d"
)

# Binary blob for tgDiffuse / tgSpecular (type‑5, 80 bytes).
# Both use the same data; the blobs appear to be pre‑computed lightmap/ambient‑occlusion
# data that the engine reads directly.  If truncated the game crashes with a BEX / stack
# overflow because it reads past the buffer.
_DEFAULT_TG_BLOB = bytes.fromhex(
    "00000000cdcdcdcdcdcdcdcdcdcdcdcd0000003a"
    "000000000000000000000000000000000000003a"
    "0000000000000000000000000000000000000000"
    "0000803f0000803f000000000000000000000000"
)

# Default MeshBoneBoxes (0x000564EB) tail data (328 bytes: label + count + box data + additional sections).
# The game engine expects this full section block after indices for skinned models.
_DEFAULT_TAIL_TEMPLATE = bytes.fromhex(
    "eb64050000000000e1df020009000000"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "00000000000000000000000000000000"
    "0000000000000000000000000000803f"
    "8f5e050003000000000000004d640500"
    "0000000000000000"
)

def _write_mat_key(buf: bytearray, key: bytes, value_type: int, value: bytes) -> None:
    buf.extend(struct.pack("<I", len(key)))
    buf.extend(key)
    buf.extend(b"\x00")
    buf.extend(struct.pack("<I", value_type))
    buf.extend(value)

def _write_mat_str(buf: bytearray, key: bytes, value: str) -> None:
    """Write a type-6 (string) material entry."""
    encoded = value.encode("utf-8", errors="replace")
    _write_mat_key(buf, key, 6,
        struct.pack("<I", len(encoded)) + encoded + b"\x00")

def _write_mat_floats4(buf: bytearray, key: bytes, *floats: float) -> None:
    """Write a type-4 (4 floats) material entry."""
    _write_mat_key(buf, key, 4, struct.pack("<4f", *floats))

def _write_mat_shader_params(buf: bytearray,
                              params: bytes | None = None) -> None:
    """Write a type-0 (k_specularenvspecmask) entry with 57-byte shader params."""
    _write_mat_key(buf, b"k_specularenvspecmask", 0,
                   params if params is not None else _DEFAULT_SHADER_PARAMS)

def _write_mat_k_diffuse_params(buf: bytearray,
                                 params: bytes | None = None) -> None:
    """Write a type-0 (k_diffuse) entry with 57-byte shader params.

    k_diffuse is the shader used by no-spec models (archer.bma style).
    type0 entries carry the vt=0 field (4 bytes) + 57-byte params — this
    is the original-game format (2026-07-31 byte-level verification).
    """
    _write_mat_key(buf, b"k_diffuse", 0,
                   params if params is not None else _DEFAULT_KDiffuse_PARAMS)

def _write_mat_half(buf: bytearray, key: bytes, value: float) -> None:
    """Write a type-2 entry with a single float32 (NOT half-float despite the name)."""
    _write_mat_key(buf, key, 2, struct.pack("<f", value))

def _write_mat_tg_blob(buf: bytearray, key: bytes) -> None:
    """Write a type-5 (tgDiffuse / tgSpecular) 80-byte blob entry."""
    _write_mat_key(buf, key, 5, _DEFAULT_TG_BLOB)

def _build_material_block(
    tex_name: str,
    tex_specular: str = "white.dds",
    tex_env: str = "white.dds",
    c_luminosity: Optional[List[float]] = None,
    c_diffuse: Optional[List[float]] = None,
    c_specular: Optional[List[float]] = None,
    c_env: Optional[List[float]] = None,
    f_shadow_transp: Optional[float] = None,
    shader_params: Optional[bytes] = None,
) -> bytes:
    """Dynamically build a complete material block for k_specularenvspecmask.

    Constructs all 11 material entries in the exact order required by the engine:
      1. k_specularenvspecmask (type-0, 61B: key + vt=0 + 57B params)
      2. texDiffuse  (type-6, texture path)
      3. texSpecular (type-6, texture path)
      4. texEnv      (type-6, texture path)
      5. cLuminosity (type-4, 4 floats)
      6. cDiffuse    (type-4, 4 floats)
      7. cSpecular   (type-4, 4 floats)
      8. cEnv        (type-4, 4 floats)
      9. fShadowTransp (type-2, 1 float32)
     10. tgDiffuse   (type-5, 80-byte blob)
     11. tgSpecular  (type-5, 80-byte blob)

    The 11 entries are a FIXED sequence — do NOT omit texSpecular/texEnv
    when the model has no specular texture.  The engine parses the entry
    stream by fixed order; omitting entries shifts the stream and the
    engine misreads a type-4 entry as a type-6 string → BEX crash at
    00824173 (mutant v02, 2026-07-31).  Models WITHOUT a specular texture
    must use the k_diffuse shader instead (make_k_diffuse_material_section,
    archer.bma style — 6 entries that structurally have no spec/env).
    See  "无 specular 时换 k_diffuse shader".

    NOTE: ``texDiffuse`` may be empty (``""``) — the engine uses default white
    shading via ``cDiffuse`` when texDiffuse is empty.  This is the intentional
    fix for the "purple model" missing-texture problem.

    Optional brightness params (2026-08-06,  "材质亮度参数透传"):
    when a value is provided it overrides the template default; ``None`` keeps
    the template default so existing callers (fbx/glb forward paths, maria)
    are unaffected.  glb_to_bma restores the ORIGINAL game-material params
    (e.g. imp.bma cLuminosity=0 / cEnv=0.804, not 0.306/0.988) through
    glTF material extras.gameMaterial → these overrides.

    ``shader_params`` (2026-08-07,  "type0 shader params 透传"):
    57-byte type0 shader feature flags (e.g. imp.bma DWORD[3]=0x00000200 vs
    the demon/archdemon template DWORD[3]=0x00000300 — file-specific).
    ``None`` = ``_DEFAULT_SHADER_PARAMS`` template; passing the original
    bytes makes the material block byte-identical to the source file.
    """
    buf = bytearray()

    _write_mat_shader_params(buf, shader_params)

    _write_mat_str(buf, b"texDiffuse", tex_name or "")
    _write_mat_str(buf, b"texSpecular", tex_specular or "")
    _write_mat_str(buf, b"texEnv", tex_env or "cubenv_glass.dds")

    _write_mat_floats4(buf, b"cLuminosity", *(
        c_luminosity if c_luminosity is not None else (0.306, 0.306, 0.306, 1.0)))
    _write_mat_floats4(buf, b"cDiffuse", *(
        c_diffuse if c_diffuse is not None else (1.0, 1.0, 1.0, 1.0)))
    # Neutral gray specular color (original demon.bma convention
    # [0.6,0.6,0.6,0.6]).  The old hardcoded archdemon red
    # [0.682,0.043,0.043] tinted non-red models (e.g. teal mutant)
    # with a red specular overlay (2026-07-31).
    _write_mat_floats4(buf, b"cSpecular", *(
        c_specular if c_specular is not None else (0.6, 0.6, 0.6, 0.6)))
    _write_mat_floats4(buf, b"cEnv", *(
        c_env if c_env is not None else (0.988, 0.988, 0.988, 1.0)))

    # fShadowTransp arrives as either a plain float (API caller) or a
    # 1-element list (glb_to_bma extras.gameMaterial — type-2 parsed as
    # [float]); normalize before packing.
    fst = f_shadow_transp
    if isinstance(fst, (list, tuple)):
        fst = fst[0] if fst else None
    _write_mat_half(buf, b"fShadowTransp",
                    fst if fst is not None else 1.0)

    _write_mat_tg_blob(buf, b"tgDiffuse")
    _write_mat_tg_blob(buf, b"tgSpecular")

    return bytes(buf)

def make_default_material_section(
    mat_count: int,
    tex_name: str,
    tex_specular: str = "white.dds",
    tex_env: str = "white.dds",
    c_luminosity: Optional[List[float]] = None,
    c_diffuse: Optional[List[float]] = None,
    c_specular: Optional[List[float]] = None,
    c_env: Optional[List[float]] = None,
    f_shadow_transp: Optional[float] = None,
    shader_params: Optional[bytes] = None,
) -> bytes:
    """Build game-compatible material data using a known-good template.
    
    Returns only the data block (no MAT_END_BMA — the caller adds it).

    Optional brightness params are threaded through to
    ``_build_material_block`` (see its docstring; ``None`` = template default).
    ``shader_params`` (57B type0 shader feature flags) is likewise optional
    (2026-08-07 type0 shader params 透传; ``None`` = template default).
    """
    data = bytearray()
    block = _build_material_block(tex_name, tex_specular, tex_env,
                                  c_luminosity, c_diffuse, c_specular,
                                  c_env, f_shadow_transp, shader_params)
    for _ in range(mat_count):
        data.extend(block)
    return bytes(data)


def _build_k_diffuse_block(
    tex_name: str,
    c_luminosity: Optional[List[float]] = None,
    c_diffuse: Optional[List[float]] = None,
    f_shadow_transp: Optional[float] = None,
    k_diffuse_params: Optional[bytes] = None,
) -> bytes:
    """Build one k_diffuse material block (6 entries, archer.bma style).

    The k_diffuse shader block structurally has no spec/env entries:
    k_diffuse + texDiffuse + cLuminosity + cDiffuse + fShadowTransp +
    tgDiffuse — byte-identical layout to original ``models/archer.bma``
    (material_data 307B, verified 2026-07-31).

    Optional brightness params (2026-08-06,  "材质亮度参数透传"):
    ``None`` = template defaults; glb_to_bma restores ORIGINAL k_diffuse
    values (e.g. archer cLuminosity=0.082) through extras.gameMaterial.

    ``k_diffuse_params`` (2026-08-07,  "type0 shader params
    透传"): 57-byte k_diffuse type0 shader feature flags; ``None`` =
    ``_DEFAULT_KDiffuse_PARAMS`` template.
    """
    buf = bytearray()
    _write_mat_k_diffuse_params(buf, k_diffuse_params)
    _write_mat_str(buf, b"texDiffuse", tex_name or "")
    # cLuminosity [1.0,1.0,1.0,1.0] — user-confirmed 2026-07-31 (spec
    #  "cLuminosity 调高到 0.5 → 0.8 → 1.0"). Multiplicative
    # brightness coefficient; archer.bma's 0.082 too dark for k_diffuse
    # models whose diffuse map is dark (mutant 0.425 vs maria 0.748).
    # 0.5/0.8 (v05/v06) still darker than demon; 1.0 (v07) = shader default.
    # NOT the BMS k_diffuse template's [0,0,0,1] — BMA convention differs.
    _write_mat_floats4(buf, b"cLuminosity", *(
        c_luminosity if c_luminosity is not None else (1.0, 1.0, 1.0, 1.0)))
    _write_mat_floats4(buf, b"cDiffuse", *(
        c_diffuse if c_diffuse is not None else (1.0, 1.0, 1.0, 1.0)))
    fst = f_shadow_transp
    if isinstance(fst, (list, tuple)):
        fst = fst[0] if fst else None
    _write_mat_half(buf, b"fShadowTransp",
                    fst if fst is not None else 1.0)
    _write_mat_tg_blob(buf, b"tgDiffuse")
    return bytes(buf)


def make_k_diffuse_material_section(
    mat_count: int,
    tex_name: str,
    c_luminosity: Optional[List[float]] = None,
    c_diffuse: Optional[List[float]] = None,
    f_shadow_transp: Optional[float] = None,
    k_diffuse_params: Optional[bytes] = None,
) -> bytes:
    """Build material data using the k_diffuse shader (no-spec models).

    Six entries per material (archer.bma style) — this is the correct way
    for models WITHOUT a specular texture to omit texSpecular/texEnv:
    the k_diffuse block has no spec/env entries by structure, so the
    engine's fixed-order entry parsing never misaligns (unlike omitting
    entries from k_specularenvspecmask, which crashed at 00824173).
    See  "无 specular 时换 k_diffuse shader".

    Optional brightness params are threaded through to
    ``_build_k_diffuse_block`` (``None`` = template defaults).
    ``k_diffuse_params`` (57B type0 shader feature flags) is likewise
    optional (2026-08-07 type0 shader params 透传).
    """
    data = bytearray()
    block = _build_k_diffuse_block(tex_name, c_luminosity, c_diffuse,
                                   f_shadow_transp, k_diffuse_params)
    for _ in range(mat_count):
        data.extend(block)
    return bytes(data)


# ──────────────────────────────────────────────────────────────────────
# Bone Section Builder
# ──────────────────────────────────────────────────────────────────────

def _patch_bone_flags(bones: List[dict]) -> None:
    """Ensure every bone has a non-zero flags field.

    The game engine flags bones with bit 0 (0x01) as a basic requirement.
    Bones with zero flags cause a NULL-pointer dereference at 00804F63.
    Side-affinity bits (0x04=left, 0x10=right) follow the convention seen
    in original KB:CW BMA files.

    Handles any bone naming convention (Mixamo ``mixamorig:``-prefixed,
    engine-renamed ``L UpperArm``/``R UpperArm``/``L Thigh``/``R Thigh``,
    bare humanoid, or custom).  For skeletons that follow the standard
    humanoid layout this assigns correct left/right/center flags.
    """
    for b in bones:
        f = b.get("flags", 0)
        if f != 0:
            continue
        name = b.get("name", "")
        # Strip any known prefix to get the short bone name
        short = name
        if name.startswith("mixamorig:"):
            short = name[len("mixamorig:"):]

        # Root / dummy bones
        if short in ("scene root", "dummy01", "bone01"):
            f = 0x01
        # Engine-renamed patterns (Direct FBX pipeline normalizes Mixamo
        # names to these suffix patterns so the engine's role-matching
        # function the engine Skeleton2 reader can identify left/right arm and leg bones).
        elif short in ("L UpperArm", "L Thigh"):
            f = 0x07  # visible | center-spine | left
        elif short in ("R UpperArm", "R Thigh"):
            f = 0x13  # visible | center-spine | right
        # Mixamo / standard humanoid naming
        elif short.startswith("Left"):
            f = 0x07 if not short.endswith(("End", "Toe_End")) else 0x05
        elif short.startswith("Right"):
            f = 0x13 if not short.endswith(("End", "Toe_End")) else 0x11
        elif short == "Hips":
            f = 0x03
        elif short in ("Spine", "Spine1", "Spine2", "Neck", "Head", "HeadTop_End"):
            f = 0x03
        else:
            f = 0x01
        b["flags"] = f


def make_skeleton_section(bones: List[dict]) -> bytes:
    """
    Build the raw ``Skeleton2`` section data.

    Each bone is serialised as::

        [4]  name_len (DWORD)
        [L]  name (L = name_len bytes, UTF-8)
        [1]  NUL terminator
        [4]  parent index (int32)
        [12] vStart (3 × float)
        [12] vEnd (3 × float)
        [12] bsCenter (3 × float)
        [4]  bsRange (float)
        [4]  bFlags (DWORD)
        [64] tmInitial (16 × float = 4×4 matrix, row-major)

    Total per bone: 121 + name_len.
    """
    data = bytearray()

    # Bone count
    data.extend(struct.pack("<I", len(bones)))

    for b in bones:
        name_bytes = b["name"].encode("utf-8", errors="replace")
        # 4-byte length prefix
        data.extend(struct.pack("<I", len(name_bytes)))
        # name bytes
        data.extend(name_bytes)
        # NUL terminator (C++ SerializeString always writes it)
        data.extend(b"\x00")
        # parent
        data.extend(struct.pack("<i", b["parent"]))
        # vStart
        data.extend(struct.pack("<fff", *b["v_start"]))
        # vEnd
        data.extend(struct.pack("<fff", *b["v_end"]))
        # bsCenter
        data.extend(struct.pack("<fff", *b["bs_center"]))
        # bsRange
        data.extend(struct.pack("<f", b["bs_range"]))
        # flags
        data.extend(struct.pack("<I", b["flags"]))
        # matrix (16 floats)
        data.extend(struct.pack("<16f", *b["matrix"]))

    return bytes(data)


# ──────────────────────────────────────────────────────────────────────
# BMA Writer
# ──────────────────────────────────────────────────────────────────────

def write_bma(
    obj: ObjData,
    alpha: dict,
    dst: str,
    tex_name: str = "",
    tex_specular: str = "",
    tex_env: str = "",
    flip_v: bool = False,
    no_partition: bool = False,
    preserve_groups: bool = True,
    c_luminosity: Optional[List[float]] = None,
    c_diffuse: Optional[List[float]] = None,
    c_specular: Optional[List[float]] = None,
    c_env: Optional[List[float]] = None,
    f_shadow_transp: Optional[float] = None,
    shader_params: Optional[bytes] = None,
    k_diffuse_params: Optional[bytes] = None,
    vert_mat: Optional[List[int]] = None,
) -> None:
    """
    Write a complete BMA file from parsed OBJ data and companion JSON.

    By default vertices are partitioned by body region into multiple groups,
    each with its own 16-slot bone palette.  This fixes column+cone artefacts
    on models with >16 active bones (see  ``Single-Group 16-Slot
    Palette → Column+Cone``).

    Pass ``no_partition=True`` (or ``--no-partition`` on the CLI) to fall back
    to a single global 16-slot palette.  Single-group mode is kept for
    compatibility but should not be used for >16-bone models.

    Args:
        obj: Parsed OBJ data (V-flip applied during parse if requested).
        alpha: The companion α JSON dict (skeleton, vertex bones, groups).
        dst: Output path for .bma file.
        tex_name: Diffuse texture filename (default: "" = no texture, white shader).
        tex_specular: Specular texture filename.  Empty (default) → the
            k_diffuse shader (6 entries, archer.bma style, no spec/env).
            Non-empty → k_specularenvspecmask (11 fixed entries).
        tex_env: Environment map texture filename (only used when
            tex_specular is non-empty; k_diffuse has no texEnv entry).
        flip_v: If True, apply ``v = 1.0 - v`` to UVs.
        no_partition: If True, use a single global 16-slot palette instead of
            multi-group body-region partitioning.
        c_luminosity/c_diffuse/c_specular/c_env/f_shadow_transp: Optional
            material-block brightness overrides ( "材质亮度参数
            透传").  ``None`` → template defaults (0.306/1/0.6/0.988/1.0 for
            k_specularenvspecmask; 1.0/1.0/1.0 for k_diffuse).  glb_to_bma
            passes the ORIGINAL game-material params (from glTF
            extras.gameMaterial) so read-back BMA matches the original.
        shader_params: Optional 57-byte k_specularenvspecmask type0 shader
            feature flags ( "type0 shader params 透传",
            2026-08-07).  ``None`` → ``_DEFAULT_SHADER_PARAMS`` template
            (demon/archdemon DWORD[3]=0x00000300).  glb_to_bma passes the
            ORIGINAL bytes (e.g. imp.bma DWORD[3]=0x00000200) so the
            read-back material block is byte-identical.  Only used when a
            k_specularenvspecmask material is written (tex_specular non-empty).
        k_diffuse_params: Optional 57-byte k_diffuse type0 shader feature
            flags.  ``None`` → ``_DEFAULT_KDiffuse_PARAMS`` template.  Only
            used when a k_diffuse material is written (tex_specular empty).
    """
    # ── Extract data ──────────────────────────────────────────────

    version = alpha["version"]
    flags = alpha["flags"]
    # 2026-10-16 (round 4): never emit bit3.  This writer writes ONE vertex/index
    # layer, but `flags & 0x08` makes the engine expect 12 and over-read both
    # sections (layers = ((flags & 8) ? 0xB : 0) + 1, the game executable 2787503/2787507).
    # No .bma in the corpus has bit3 (all 242 bit3 files are .bms) -> defensive.
    if flags & 0x08:
        print("WARNING: alpha JSON flags 0x%08X has bit3 (layered mesh, 12 layers); "
              "writing a single-layer file (layers 1..11 are NOT preserved) and "
              "clearing the bit." % flags, file=sys.stderr)
        flags &= ~0x08
    mainscale = alpha["mainscale"]
    bones_list = alpha["bones"]
    _patch_bone_flags(bones_list)
    verts_json = alpha["vertices"]
    groups_list = alpha["groups"]

    # ── Preserve original vertex order ────────────────────────────

    # IMPORTANT: Do NOT re-order or de-duplicate vertices.
    # The BMA vertex buffer stores vertices in a fixed order used by
    # both indices AND per-vertex bone data (from JSON α).  If we
    # re-order, fragment vertex ranges (vert_off, vert_count) and
    # bone assignments would all become misaligned.
    #
    # Instead, keep every vertex at its original JSON/OBJ index and
    # use the OBJ's face vertex indices (vi) directly as the index
    # buffer.  The reader always writes OBJ positions in the same
    # order as BMA vertices, so vi (0-based) is the BMA vertex index.
    vert_count = len(verts_json)

    vert_attrs = obj.positions[:vert_count] if len(obj.positions) >= vert_count else (
        obj.positions + [(0.0, 0.0, 0.0)] * (vert_count - len(obj.positions))
    )
    vert_tex = obj.texcoords[:vert_count] if len(obj.texcoords) >= vert_count else (
        obj.texcoords + [(0.0, 0.0)] * (vert_count - len(obj.texcoords))
    )
    vert_nrm = obj.normals[:vert_count] if len(obj.normals) >= vert_count else (
        obj.normals + [(0.0, 1.0, 0.0)] * (vert_count - len(obj.normals))
    )
    vert_bones = [v["bones"] for v in verts_json]
    vert_weights = [v["weights"] for v in verts_json]

    # 2026-08-27 fragment/mat_id 分块保留: per-vertex mat_id threaded from
    # glb_to_bma (each vertex's primitive material index).  None → single-
    # material (FBX/glTF single-mat paths unchanged).
    if vert_mat is None:
        vert_mat = [v.get("mat", 0) for v in verts_json]

    # Extract vertex indices from (vi, ti, ni) triplets
    indices = [v[0] for v in obj.faces]
    index_count = len(indices)
    if index_count > 0xFFFF:
        print(
            f"[warning] {index_count} indices exceed 16-bit range; "
            "may not render correctly in the game engine."
        )

    # ── Determine vertex format from JSON groups ─────────────────
    vfmt_primary = groups_list[0]["vfmt"] if groups_list else 3
    base_vfmt = vfmt_primary & 0x7  # mask off high bits (adaptive, skinned)
    if base_vfmt == 3:
        vert_byte_size = 24
    elif base_vfmt == 7:
        vert_byte_size = 32
    else:
        print(f"[error] Unsupported vertex format VFMT {vfmt_primary}")
        sys.exit(1)

    # ── Round-trip detection → Path A or B ──────────────────────
    #
    # Path A (preserve_groups=True + roundtrip detected):
    #   Keep the ORIGINAL group structure (bone_remap, idx ranges) intact.
    #   Slot indices stay as-is — no slot→global→repartition→global→slot
    #   round-trip overhead.  Vertices are NOT reordered; indices stay valid.
    #
    # Path B (default):
    #   Convert slot→global, then repartition vertices into 9 body regions
    #   (or single-group with --no-partition), building new palettes.
    #
    is_roundtrip = _detect_roundtrip(vert_bones, bones_list)

    if is_roundtrip and preserve_groups:
        # ── Path A: preserve original group structure ─────────────────
        print(f"[info] Roundtrip + preserve_groups — keeping {len(groups_list)} "
              f"original group(s), skipping repartition")
        # Normalise group entries (ensure all required fields)
        for g in groups_list:
            remap = list(g.get("bone_remap", []))
            if len(remap) < 16:
                # Pad with 255; the engine replaces 255→0 at load time
                remap.extend([255] * (16 - len(remap)))
            g["bone_remap"] = remap[:16]
            g.setdefault("vfmt", vfmt_primary)
            g.setdefault("mat_id", 0)
            g.setdefault("vert_off", 0)
            g.setdefault("bones_per_vert", 1)
        # vert_bones stay as slot indices (no slot→global conversion)
        # indices stay as-is from OBJ parsing
        # vert_attrs / vert_nrm / vert_tex stay as-is (no reorder)

    else:
        # ── Path B: slot→global → repartition ─────────────────────────
        if is_roundtrip:
            vert_bones = _convert_slot_to_global(vert_bones, groups_list, indices)

        # ── Greedy bone-footprint partitioning ───────────────────
        if not no_partition:
            (groups_list, indices, vert_attrs, vert_bones, vert_weights,
             vert_nrm, vert_tex) = _greedy_grouping(
                vert_bones, vert_weights, indices,
                vert_attrs, vert_nrm, vert_tex,
                bones_list, vfmt_primary,
                vert_mat=vert_mat,
            )
            vert_count = len(vert_bones)
            vert_count = len(vert_attrs)

        else:
            # ── Single-group palette (--no-partition fallback) ─────────
            # Build a 16-slot palette from the most-used bones, then remap
            # all vertex bone indices to 0-15.  Bones not in the palette
            # inherit their nearest ancestor bone that IS in the palette.
            from collections import Counter
            bone_usage: Counter = Counter()
            for vb in vert_bones:
                for b in vb:
                    if b != 255:
                        bone_usage[b] += 1
            sorted_bones = [b for b, _ in bone_usage.most_common()]
            palette = sorted_bones[:16]
            FORCE_BONES: list[int] = []
            for i, b in enumerate(bones_list):
                if b["name"].endswith("LeftUpLeg"):
                    FORCE_BONES.append(i)
                elif b["name"].endswith("RightUpLeg"):
                    FORCE_BONES.append(i)
            modified_slots: set[int] = set()
            for fb in FORCE_BONES:
                if fb not in palette:
                    essential = {3, 4, 5, 6, 7, 8}
                    for i in range(len(palette)-1, -1, -1):
                        if i in modified_slots:
                            continue
                        pb = palette[i]
                        if pb not in essential:
                            palette[i] = fb
                            modified_slots.add(i)
                            break
            slot_of_global = {g: s for s, g in enumerate(palette)}
            for vi in range(len(vert_bones)):
                slots_temp = [slot_of_global.get(b, -1) for b in vert_bones[vi]]
                vert_bones[vi] = []
                for si, s in enumerate(slots_temp):
                    # --- zero-weight lane rule (canonical, 2026-10-12) ---
                    # 1) the sentinel byte is a MARKER, not a bone index: it must never
                    #    reach the palette lookup.  palette_16 is padded to 16 entries with
                    #    255, so 255 IS a key in slot_of_global and a (bone 255, weight>0)
                    #    lane would otherwise resolve to a real slot (<=15) -- and the
                    #    reader's `b > 15 -> 255` cannot undo that.  Reachable because
                    #    _convert_slot_to_global writes 255 for an out-of-range slot
                    #    WITHOUT clearing the weight.
                    # 2) zero-weight rule, unconditional.  Checked BEFORE
                    #    the palette lookup because the palette is built from bones with
                    #    non-zero weight *somewhere* in the group, so `bone in palette,
                    #    weight 0 here` is the ordinary case for any vertex influenced by
                    #    fewer than 4 bones.
                    w = (vert_weights[vi] >> (si * 8)) & 0xFF
                    if w == 0:
                        vert_bones[vi].append(MESH_NO_BONE)
                        continue
                    # 3) only now do we resolve the slot
                    if s >= 0:
                        vert_bones[vi].append(s)
                    else:
                        # weight > 0 and no slot: a genuine partition loss.  Slot 0 is a
                        # real bone, so the weight is cleared.
                        vert_bones[vi].append(0)
                        vert_weights[vi] &= ~(0xFF << (si * 8))
                        # This copy has no dropped_bones accounting (bma_writer.py
                        # does; recorded in the notes).
            if groups_list:
                remap_16 = palette + [palette[-1]] * (16 - len(palette))
                groups_list[0]["bone_remap"] = remap_16[:16]

    # ── Determine adaptive vs non-adaptive mode ───────────────────

    adaptive_mode = bool(flags & 0x20000000)

    # ── Compute pack scale ────────────────────────────────────────
    # header_mainscale is the reference scale written to the BMA header.
    # When positions are in game units (÷75 from FBX cm), max_abs ≈ 1-5
    # for humanoid models. safe_pack_scale = 32000 / max_abs gives the
    # scale that maximizes s16 precision. ps = int(mainscale) matches
    # the original game convention (verified over 806 game BMA files).
    max_abs_pos = max(abs(p[0]) for p in vert_attrs)
    max_abs_pos = max(max_abs_pos, max(abs(p[1]) for p in vert_attrs))
    max_abs_pos = max(max_abs_pos, max(abs(p[2]) for p in vert_attrs))
    if adaptive_mode:
        safe_pack_scale = 32000.0 / max_abs_pos if max_abs_pos > 0 else 15000.0
        if safe_pack_scale > 15000.0:
            safe_pack_scale = 15000.0
        header_mainscale = safe_pack_scale
        print(f"[info] Pack scale: {safe_pack_scale:.2f} (max_coord: {max_abs_pos:.2f})")
    else:
        header_mainscale = 15000.0
        safe_pack_scale = mainscale
        if max_abs_pos > 127:
            print(f"[warn] Non-adaptive vertex coord {max_abs_pos:.2f} exceeds ±127 unit range — "
                  f"packed s16 will overflow; switch to adaptive mode or rescale the model.")

    # ── Pack vertex data ──────────────────────────────────────────

    vertex_payload = bytearray()
    for i in range(vert_count):
        pos = vert_attrs[i]
        nrm = vert_nrm[i]
        uv = vert_tex[i]

        # Position: pack (adaptive or non-adaptive)
        scaled_pos = (pos[0], pos[1], pos[2])
        packed_pos = pack_pos_skinned(scaled_pos, safe_pack_scale, adaptive=adaptive_mode)
        vertex_payload.extend(struct.pack("<HHHH", *packed_pos))

        # Normal
        packed_nrm = pack_normal(nrm)
        vertex_payload.extend(struct.pack("<I", packed_nrm))

        # S/T tangents (VFMT 7 only)
        if vfmt_primary == 7:
            # If the original OBJ was extracted with --extract-normals,
            # normals are present. Compute simple orthogonal S/T.
            s_vec = _compute_binormal(nrm)
            t_vec = _compute_tangent(nrm, s_vec)
            vertex_payload.extend(struct.pack("<I", pack_normal(s_vec)))
            vertex_payload.extend(struct.pack("<I", pack_normal(t_vec)))

        # UV
        packed_u, packed_v = pack_uv(uv)
        vertex_payload.extend(struct.pack("<HH", packed_u, packed_v))

        # Bones (4 BYTEs) — palette slot indices (0-15 per group).
        # Engine the engine palette upload builds a 16-slot GPU palette from bone_remap[16],
        # uploads 48 float4 to c48+ (3 float4/slot × 16 slots).
        # c10.w=255 cancels D3DCOLOR normalization → a0.x = byte = slot index.
        bones = vert_bones[i]
        for b in bones:
            vertex_payload.extend(struct.pack("B", b))

        # Weights (packed DWORD)
        vertex_payload.extend(struct.pack("<I", vert_weights[i]))

    # ── Build group entries ───────────────────────────────────────

    group_has_vertex_offset = (version & 0xFF) >= 7
    # NOTE: The original game engine (version 0x00040006) does NOT support
    # vert_off in group entries.  Even though the structures generically
    # allow it for version >= 7, no shipping BMA uses it.  The engine reads
    # 36-byte group entries regardless.
    # Our multi-group approach relies on ABSOLUTE indices (not relative to
    # vert_off), so we keep version 6 and let the engine ignore vert_off.

    group_payload = bytearray()
    for g in groups_list:
        group_payload.extend(struct.pack("<I", g["vfmt"]))
        group_payload.extend(struct.pack("<I", g["mat_id"]))
        group_payload.extend(struct.pack("<I", g["idx_off"]))
        group_payload.extend(struct.pack("<I", g["idx_sz"]))
        if group_has_vertex_offset:
            group_payload.extend(struct.pack("<I", g["vert_off"]))
        # BMA-specific fields
        group_payload.extend(struct.pack("<I", g["bones_per_vert"]))
        remap = g["bone_remap"]
        # Exactly 16 unsigned chars
        for j in range(16):
            group_payload.extend(struct.pack("B", remap[j] if j < len(remap) else 255))

    # ── Assemble file ─────────────────────────────────────────────

    out = bytearray()

    # Header
    out.extend(struct.pack("<I", version))  # version
    out.extend(struct.pack("<I", LABEL_MESH_HEADER))    # MeshHeader section label
    out.extend(struct.pack("<I", flags))                # flags (includes adaptive + skinned)
    if adaptive_mode:
        out.extend(struct.pack("<f", header_mainscale))  # mainscale field only in adaptive mode
    out.extend(struct.pack("<I", LABEL_SKELETON2))      # Skeleton2 section label

    # Skeleton section (BMA only)
    skel_data = make_skeleton_section(bones_list)
    out.extend(skel_data)

    # MeshMaterials section label (between skeleton and materials)
    out.extend(struct.pack("<I", LABEL_MESH_MATERIALS))  # MeshMaterials hash

    # Material section — prefer preserved opaque data from α JSON
    mat_raw = base64.b64decode(alpha.get("material_data", "")) if alpha.get("material_data") else b""
    if mat_raw and (b"k_specularenvspecmask" in mat_raw or b"k_diffuse" in mat_raw):
        # Preserved data has valid shader header (spec or diffuse) — use as-is
        mat_count = max(mat_raw.count(b"texDiffuse"), 1)
        out.extend(struct.pack("<I", mat_count))
        out.extend(mat_raw)
    elif mat_raw:
        # Preserved data missing shader header — rebuild with template,
        # extracting the texDiffuse name from the original data.
        idx = mat_raw.find(b"texDiffuse")
        if idx >= 0:
            str_len_off = idx + len(b"texDiffuse") + 1 + 4
            if str_len_off + 4 <= len(mat_raw):
                name_len = struct.unpack_from("<I", mat_raw, str_len_off)[0]
                if str_len_off + 4 + name_len <= len(mat_raw):
                    tex_name = mat_raw[str_len_off+4:str_len_off+4+name_len].decode("utf-8", errors="replace")
        out.extend(struct.pack("<I", 1))
        if tex_specular:
            out.extend(make_default_material_section(
                1, tex_name, tex_specular, tex_env,
                c_luminosity, c_diffuse, c_specular, c_env, f_shadow_transp,
                shader_params))
        else:
            out.extend(make_k_diffuse_material_section(
                1, tex_name, c_luminosity, c_diffuse, f_shadow_transp,
                k_diffuse_params))
    else:
        # No preserved material data — write a single default material
        # with empty texDiffuse so the engine uses white/default shading.
        # Shader choice (2026-07-31): with a specular texture →
        # k_specularenvspecmask (11 entries); without → k_diffuse
        # (6 entries, archer.bma style — omitting spec/env entries from
        # k_specularenvspecmask crashed the engine at 00824173).
        out.extend(struct.pack("<I", 1))
        if tex_specular:
            out.extend(make_default_material_section(
                1, tex_name, tex_specular, tex_env,
                c_luminosity, c_diffuse, c_specular, c_env, f_shadow_transp,
                shader_params))
        else:
            out.extend(make_k_diffuse_material_section(
                1, tex_name, c_luminosity, c_diffuse, f_shadow_transp,
                k_diffuse_params))
    out.extend(struct.pack("<I", LABEL_MESH_FRAGMENTS))

    # Part / group section (right after fragment section label)
    part_count = len(groups_list)
    out.extend(struct.pack("<I", part_count))
    out.extend(group_payload)

    # MeshVerticesSkinned label before vertex data
    out.extend(struct.pack("<I", LABEL_MESH_VERTICES))

    # Vertex data
    out.extend(struct.pack("<I", vert_count))
    out.extend(vertex_payload)

    # MeshIndices label between vertex and index data
    out.extend(struct.pack("<I", LABEL_MESH_INDICES))

    # Index data
    out.extend(struct.pack("<I", index_count))
    for idx in indices:
        out.extend(struct.pack("<H", idx))

    # ── Trailing opaque data (BMA: MeshBoneBoxes etc.) ──────────────
    # The engine expects this section after indices and crashes if absent.
    raw_tail = alpha.get("tail_data", "") or ""
    if raw_tail:
        try:
            out.extend(base64.b64decode(raw_tail))
        except Exception:
            out.extend(_DEFAULT_TAIL_TEMPLATE)
    else:
        out.extend(_DEFAULT_TAIL_TEMPLATE)

    # ── Write ─────────────────────────────────────────────────────

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "wb") as fh:
        fh.write(out)

    # Report
    print(f"[ok] Wrote {dst}")
    print(f"     Vertices : {vert_count}")
    print(f"     Indices  : {index_count}")
    print(f"     VFMT     : {vfmt_primary} ({vert_byte_size} B/vert)")
    print(f"     Scale    : {mainscale:.4f}")
    print(f"     Bones    : {len(bones_list)}")
    print(f"     Groups   : {len(groups_list)}")
    print(f"     Size     : {len(out)} bytes")


# ──────────────────────────────────────────────────────────────────────
# Tangent helpers (same as bms_writer)
# ──────────────────────────────────────────────────────────────────────

def _compute_binormal(normal: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Compute an arbitrary unit-length binormal (S) orthogonal to *normal*."""
    nx, ny, nz = normal
    ax, ay, az = (0.0, 1.0, 0.0) if abs(ny) < 0.9 else (1.0, 0.0, 0.0)
    sx = ay * nz - az * ny
    sy = az * nx - ax * nz
    sz = ax * ny - ay * nx
    ln = math.sqrt(sx * sx + sy * sy + sz * sz)
    if ln > 1e-12:
        return (sx / ln, sy / ln, sz / ln)
    return (1.0, 0.0, 0.0)


def _compute_tangent(
    normal: Tuple[float, float, float],
    binormal: Tuple[float, float, float],
) -> Tuple[float, float, float]:
    """Compute tangent (T) as cross-product of normal × binormal."""
    nx, ny, nz = normal
    sx, sy, sz = binormal
    tx = ny * sz - nz * sy
    ty = nz * sx - nx * sz
    tz = nx * sy - ny * sx
    ln = math.sqrt(tx * tx + ty * ty + tz * tz)
    if ln > 1e-12:
        return (tx / ln, ty / ln, tz / ln)
    return (0.0, 0.0, 1.0)


# ──────────────────────────────────────────────────────────────────────
# Greedy bone-footprint grouping
# ──────────────────────────────────────────────────────────────────────

def _greedy_grouping(
    vert_bones: List[List[int]],
    vert_weights: List[int],
    indices: List[int],
    vert_attrs: List[Tuple[float, float, float]],
    vert_nrm: List[Tuple[float, float, float]],
    vert_tex: List[Tuple[float, float]],
    bones_list: List[dict],
    vfmt_primary: int,
    vert_mat: Optional[List[int]] = None,
) -> Tuple[List[dict], List[int], List[Tuple[float, float, float]],
           List[List[int]], List[int],
           List[Tuple[float, float, float]], List[Tuple[float, float]]]:
    """Partition faces into groups by greedy bone-footprint clustering.

    Each FACE (triangle) is assigned to the first group whose 16-bone palette
    can accommodate ALL THREE of its vertices' bones (the union).  This
    matches the original Skyfallen exporter's ``ExpFragment_c::CanAdd()``
    logic.  Faces that share bone sets naturally end up in the same group.

    **2026-08-27 fragment/mat_id 分块保留** ( "fragment/mat_id
    分块保留"): when ``vert_mat`` (per-vertex mat_id, length == vertex count)
    is given, the greedy assignment is **mat-constrained** — a face only joins
    a group whose mat_id equals the face's own mat (cross-mat faces force a
    new group), and each emitted group carries ``mat_id`` = its face's mat.
    Without ``vert_mat`` (None) behaviour is unchanged (every group mat_id=0
    — single-material FBX / forward paths).

    Returns (groups_list, indices, vert_attrs, vert_bones, vert_weights)
    with vertices reordered by group and bone indices converted to slots.
    """
    from collections import Counter

    vert_count = len(vert_bones)
    index_count = len(indices)
    assert index_count % 3 == 0
    face_count = index_count // 3

    # Step 1: bone footprint per vertex (non-zero-weight bones only)
    vert_bone_set: list[set[int]] = [set() for _ in range(vert_count)]
    for vi in range(vert_count):
        for si, b in enumerate(vert_bones[vi]):
            if b == 255:
                continue
            w = (vert_weights[vi] >> (si * 8)) & 0xFF
            if w > 0:
                vert_bone_set[vi].add(b)

    # Step 2: bone footprint per face (= union of its 3 vertices' bones)
    face_bone_set: list[set[int]] = [set() for _ in range(face_count)]
    for fi in range(face_count):
        for k in range(3):
            face_bone_set[fi].update(vert_bone_set[indices[fi * 3 + k]])

    # Step 2b: per-face mat_id (first vertex's mat; faces are single-mat in
    # real files — bma_to_glb emits one primitive per mat_id).
    face_mat: list[int] = [0] * face_count
    has_mat = vert_mat is not None and len(vert_mat) == vert_count
    if has_mat:
        for fi in range(face_count):
            face_mat[fi] = vert_mat[indices[fi * 3]]

    # Step 3: greedy face assignment (matches Skyfallen CanAdd())
    group_bones: list[set[int]] = []   # palette bone set per group
    group_mat: list[int] = []          # mat_id per group (2026-08-27)
    group_faces: list[list[int]] = []  # face indices per group
    face_group = [-1] * face_count

    # Sort faces by bone-set size descending (most-constrained first)
    face_order = sorted(range(face_count), key=lambda i: -len(face_bone_set[i]))

    for fi in face_order:
        fbs = face_bone_set[fi]
        fm = face_mat[fi]
        assigned = False
        for gi, gb in enumerate(group_bones):
            if len(gb | fbs) <= 16 and (not has_mat or group_mat[gi] == fm):
                group_bones[gi] = gb | fbs
                group_faces[gi].append(fi)
                face_group[fi] = gi
                assigned = True
                break
        if not assigned:
            gi = len(group_bones)
            group_bones.append(set(fbs))
            group_mat.append(fm)
            group_faces.append([fi])
            face_group[fi] = gi

    # Faces whose union was empty -> group 0 (mat 0)
    for fi in range(face_count):
        if face_group[fi] < 0:
            if group_faces:
                group_faces[0].append(fi)
                face_group[fi] = 0
            else:
                group_bones.append(set())
                group_mat.append(0)
                group_faces.append([fi])
                face_group[fi] = 0

    num_groups = len(group_bones)

    # Step 4: each group builds its OWN vertex array (duplicates shared vertices)
    group_idx_ranges: list[list[int]] = [[] for _ in range(num_groups)]
    for fi in range(face_count):
        gi = face_group[fi]
        group_idx_ranges[gi].extend([fi * 3, fi * 3 + 1, fi * 3 + 2])

    # Duplicate vertices shared across groups — each group gets its own copy
    # so that per-group bone_remap interpretation is always consistent.
    new_vert_attrs: list[Tuple[float, float, float]] = []
    new_vert_nrm:   list[Tuple[float, float, float]] = []
    new_vert_tex:   list[Tuple[float, float]] = []
    new_vert_bones: list[List[int]] = []
    new_vert_weights: list[int] = []

    global_to_new: dict[int, int] = {}  # original vi -> new global vi
    group_vert_ranges: list[tuple[int, int, int]] = []

    for gi in range(num_groups):
        # Collect unique original vertex indices referenced by this group's faces
        vi_set: set[int] = set()
        for fi in group_idx_ranges[gi]:
            pass  # fi is a position in index buffer, find which face
        vi_set = set()
        for pos in group_idx_ranges[gi]:
            fi = pos // 3
            for k in range(3):
                vi_set.add(indices[fi * 3 + k])

        vert_start = len(new_vert_attrs)
        for vi in sorted(vi_set):
            new_vert_attrs.append(vert_attrs[vi])
            new_vert_nrm.append(vert_nrm[vi])
            new_vert_tex.append(vert_tex[vi])
            new_vert_bones.append(list(vert_bones[vi]))
            new_vert_weights.append(vert_weights[vi])
            global_to_new[(gi << 20) | vi] = len(new_vert_attrs) - 1

        count = len(new_vert_attrs) - vert_start
        if count > 0:
            group_vert_ranges.append((gi, vert_start, count))

    vert_attrs = new_vert_attrs
    vert_nrm   = new_vert_nrm
    vert_tex   = new_vert_tex
    vert_bones = new_vert_bones
    vert_weights = new_vert_weights

    # Step 5: remap indices to the duplicated vertex buffer
    new_indices: list[int] = []
    for fi in range(face_count):
        gi = face_group[fi]
        for k in range(3):
            vi = indices[fi * 3 + k]
            new_indices.append(global_to_new[(gi << 20) | vi])
    indices = new_indices

    # Step 6: gather index ranges per group (already in group_idx_ranges)
    sorted_indices: list[int] = []
    for gi in range(num_groups):
        for pos in group_idx_ranges[gi]:
            sorted_indices.append(indices[pos])
    indices = sorted_indices

    # Step 8: build palette + convert global to slot per group
    new_groups: list[dict] = []
    idx_cursor = 0

    for gi, vert_off, vert_count_r in group_vert_ranges:
        idx_count = len(group_idx_ranges[gi])
        if idx_count == 0:
            continue

        # Use the CanAdd-guaranteed bone set directly.
        # group_bones[gi] is the union of all faces' vertices' bones,
        # guaranteed by CanAdd to fit in ≤16.  Don't frequency-rebuild,
        # which might drop low-frequency but critical secondary bones.
        palette_16 = sorted(group_bones[gi])

        while len(palette_16) < 16:
            palette_16.append(255)
        palette_16 = palette_16[:16]

        slot_of_global = {g: s for s, g in enumerate(palette_16)}
        # Ensure ALL non-zero-weight bones per vertex are in the palette
        for vi in range(vert_off, vert_off + vert_count_r):
            for si in range(4):
                b = vert_bones[vi][si]
                if b == 255:
                    continue
                w = (vert_weights[vi] >> (si * 8)) & 0xFF
                if w > 0 and b not in slot_of_global:
                    if 255 in palette_16:
                        palette_16[palette_16.index(255)] = b
                        slot_of_global = {g: s for s, g in enumerate(palette_16)}

        # --- Eviction pass: if palette is full and bones are still missing,
        # replace the palette bone used by the fewest vertices in this group.
        # Count per-bone usage (vertices with non-zero weight referencing each bone)
        bone_usage: Counter = Counter()
        for vi in range(vert_off, vert_off + vert_count_r):
            for si in range(4):
                b = vert_bones[vi][si]
                if b == 255:
                    continue
                w = (vert_weights[vi] >> (si * 8)) & 0xFF
                if w > 0:
                    bone_usage[b] += 1

        still_missing: set[int] = set()
        for vi in range(vert_off, vert_off + vert_count_r):
            for si in range(4):
                b = vert_bones[vi][si]
                if b == 255:
                    continue
                w = (vert_weights[vi] >> (si * 8)) & 0xFF
                if w > 0 and b not in slot_of_global:
                    still_missing.add(b)

        if still_missing and 255 not in palette_16:
            # Build eviction candidates: palette bones sorted by usage ascending
            palette_bones = [b for b in palette_16 if b != 255]
            palette_bones.sort(key=lambda b: bone_usage.get(b, 0))
            unused = [b for b in palette_bones if bone_usage.get(b, 0) == 0]
            for b_missing in sorted(still_missing):
                if b_missing in slot_of_global:
                    continue
                if unused:
                    evict = unused.pop(0)
                elif palette_bones:
                    evict = palette_bones.pop(0)
                else:
                    break
                slot_idx = palette_16.index(evict)
                palette_16[slot_idx] = b_missing
                slot_of_global = {g: s for s, g in enumerate(palette_16)}
            still_missing = {b for b in still_missing if b not in slot_of_global}

        slot_of_global = {g: s for s, g in enumerate(palette_16)}
        missing_bones = set()
        for vi in range(vert_off, vert_off + vert_count_r):
            vi_bones = list(vert_bones[vi])
            vert_bones[vi] = []
            for si, b in enumerate(vi_bones):
                # --- zero-weight lane rule (canonical, 2026-10-12) ---
                # 1) the sentinel byte is a MARKER, not a bone index: it must never
                #    reach the palette lookup.  palette_16 is padded to 16 entries with
                #    255, so 255 IS a key in slot_of_global and a (bone 255, weight>0)
                #    lane would otherwise resolve to a real slot (<=15) -- and the
                #    reader's `b > 15 -> 255` cannot undo that.  Reachable because
                #    _convert_slot_to_global writes 255 for an out-of-range slot
                #    WITHOUT clearing the weight.
                if b == 255:
                    vert_bones[vi].append(MESH_NO_BONE)
                    continue
                # 2) zero-weight rule, unconditional.  Checked BEFORE
                #    the palette lookup because the palette is built from bones with
                #    non-zero weight *somewhere* in the group, so `bone in palette,
                #    weight 0 here` is the ordinary case for any vertex influenced by
                #    fewer than 4 bones.
                w = (vert_weights[vi] >> (si * 8)) & 0xFF
                if w == 0:
                    vert_bones[vi].append(MESH_NO_BONE)
                    continue
                # 3) only now do we resolve the slot
                s = slot_of_global.get(b, -1)
                if s >= 0:
                    vert_bones[vi].append(s)
                else:
                    # weight > 0 and no slot: a genuine partition loss.  Slot 0 is a
                    # real bone, so the weight is cleared.
                    vert_bones[vi].append(0)
                    vert_weights[vi] &= ~(0xFF << (si * 8))
                    if b != 255:
                        missing_bones.add(b)
        if missing_bones:
            print(f"[warn] Group {gi}: {len(missing_bones)} bone(s) not in 16-slot palette: {sorted(missing_bones)}")

        new_groups.append({
            "vfmt": vfmt_primary,
            # 2026-08-27 fragment/mat_id 分块保留: group mat_id inherited from
            # its face's mat (vert_mat-constrained greedy); 0 for no-vert_mat
            # callers (unchanged single-material behaviour).
            "mat_id": group_mat[gi] if has_mat else 0,
            "idx_off": idx_cursor,
            "idx_sz": idx_count,
            "vert_off": vert_off,
            "bones_per_vert": 4,
            "bone_remap": palette_16,
        })
        idx_cursor += idx_count

    print(f"[info] Greedy-partitioned into {len(new_groups)} group(s):")
    for gi, g in enumerate(new_groups):
        _, vo, vc = group_vert_ranges[gi]
        short_pal = ", ".join(str(b) for b in g["bone_remap"][:4])
        print(f"       Group {gi}: {vc} verts, {g['idx_sz']} idx, "
              f"mat_id={g['mat_id']}, palette=[{short_pal}, ...])")

    return new_groups, indices, vert_attrs, vert_bones, vert_weights, vert_nrm, vert_tex


def _get_primary_bone(
    bones_arr: List[int], weights_val: int
) -> int:
    """Return the slot index with the highest weight for a vertex.

    The *weights_val* DWORD packs 4 byte-weights (one per bone slot)::

        weight[b] = (weights_val >> (b * 8)) & 0xFF    # 0..255
    """
    max_w = -1
    primary = bones_arr[0] if bones_arr and bones_arr[0] != 255 else -1
    for s in range(4):
        b = bones_arr[s]
        if b == 255:
            continue
        w = (weights_val >> (s * 8)) & 0xFF
        if w > max_w:
            max_w = w
            primary = b
    return primary


# ──────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Write a King's Bounty: Crossworlds .bma file from .obj + α JSON",
    )
    parser.add_argument("input", help="Source WaveFront OBJ file")
    parser.add_argument("alpha_json", help="Companion α JSON file (from bma_reader --alpha)")
    parser.add_argument("output", help="Output BMA file path")
    parser.add_argument(
        "--flip-v",
        action="store_true",
        default=True,
        help="Flip V texture coordinate (default: True, matches bms_reader default)",
    )
    parser.add_argument(
        "--tex",
        default="",
        help="Diffuse texture name (default: empty = use white shader)",
    )
    parser.add_argument(
        "--tex-specular",
        default="",
        help="Specular texture name (default: empty string = white.dds fallback)",
    )
    parser.add_argument(
        "--tex-env",
        default="",
        help="Environment map texture name (default: empty string = white.dds fallback)",
    )
    parser.add_argument(
        "--no-partition",
        action="store_true",
        default=False,
        help="Disable multi-group body-region partitioning.  Use a single "
             "global 16-slot bone palette instead.  WARNING: models with >16 "
             "active bones will exhibit column+cone artefacts.",
    )
    parser.add_argument(
        "--no-preserve-groups",
        action="store_true",
        default=False,
        help="Disable roundtrip group preservation.  By default, when "
             "roundtrip slot-index data is detected the writer keeps the "
             "original group structure.  Pass this flag to force "
             "repartitioning even for roundtrip input.",
    )

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input OBJ not found: {args.input}", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(args.alpha_json):
        print(f"[error] α JSON not found: {args.alpha_json}", file=sys.stderr)
        sys.exit(1)

    print(f"[info] Parsing {args.input} ...")
    obj = parse_obj(args.input, flip_v=args.flip_v)
    print(f"       {len(obj.positions)} positions, "
          f"{len(obj.texcoords)} texcoords, "
          f"{len(obj.normals)} normals, "
          f"{len(obj.faces)} face corners")

    print(f"[info] Loading α JSON {args.alpha_json} ...")
    alpha = load_alpha_json(args.alpha_json)
    print(f"       {len(alpha['bones'])} bones, "
          f"{len(alpha['vertices'])} vertices, "
          f"{len(alpha['groups'])} groups")

    write_bma(
        obj,
        alpha,
        args.output,
        tex_name=args.tex,
        tex_specular=args.tex_specular,
        tex_env=args.tex_env,
        flip_v=args.flip_v,
        no_partition=args.no_partition,
        preserve_groups=not args.no_preserve_groups,
    )


if __name__ == "__main__":
    main()
