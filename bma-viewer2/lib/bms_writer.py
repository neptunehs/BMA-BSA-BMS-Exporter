#!/usr/bin/env python3
"""
BMS Writer — write King's Bounty: Crossworlds .bms (static mesh) files
from WaveFront .obj data, optionally preserving material/tail data via
companion α JSON.

Usage:
    python bms_writer.py input.obj output.bms [options]

Options:
    --flip-v           Flip V texture coordinate (default: True).
    --tex TEXTURE      Diffuse texture name (default: "texture.tga").
    --tex-specular TX  Specular texture name; non-empty → k_specularenvspecmask
                        11-entry material block (default: empty → k_diffuse).
    --version HEX      BMS file version in hex (default: 0x00040008).
    --vfmt N           Vertex format: 1 (16 B) or 5 (24 B); default 1.
    --alpha JSON       α JSON from bma_reader --alpha (or bms_reader --alpha for BMS);
                        preserves material_data and tail_data for roundtrip.

Format reference: the specification (engine-decompilation based);
    the specification for the shared vertex/material layout.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import struct
import sys
from typing import List, Tuple, Optional


# ──────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────

# Engine label hash (engine-routine): lowercase char, rotate by pos%32, XOR accumulate
def label_hash(s: str) -> int:
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1f
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h

LABEL_MESH_HEADER       = label_hash("MeshHeader")         # 0x0000A34B
LABEL_MESH_MATERIALS    = label_hash("MeshMaterials")      # 0x0005535B
LABEL_MESH_FRAGMENTS    = label_hash("MeshFragmentsStatic") # 0x010C4ECB
LABEL_MESH_VERTICES     = label_hash("MeshVerticesStatic")  # 0x00867C6B
LABEL_MESH_INDICES      = label_hash("MeshIndices")         # 0x000141FB

FLAG_ADAPTIVE = 0x20000000
MESH_UV_SCALE = 2048.0  # UV divisor used by the game files (engine-side constant
                        # not yet located; corpus-measured, see bms-format.md)

# Vertex format IDs (as seen in game files)
VFMT_PACKPOS = 1  # VFMT 1: packed pos + normal + UV (16 B)
VFMT_BUMP = 5     # VFMT 5: packed pos + normal + S + T + UV (24 B)


# ──────────────────────────────────────────────────────────────────────
# OBJ Parsing
# ──────────────────────────────────────────────────────────────────────

class ObjData:
    """Holds parsed WaveFront OBJ data."""

    def __init__(self) -> None:
        self.positions: List[Tuple[float, float, float]] = []
        self.texcoords: List[Tuple[float, float]] = []
        self.normals: List[Tuple[float, float, float]] = []
        # faces: list of (pos_idx, tex_idx, norm_idx) triplets
        self.faces: List[Tuple[int, int, int]] = []

    def validate(self) -> None:
        """Basic sanity checks."""
        if not self.positions:
            raise ValueError("OBJ has no vertex positions (v records)")
        if not self.faces:
            raise ValueError("OBJ has no face definitions (f records)")


def parse_obj(path: str, flip_v: bool = False) -> ObjData:
    """
    Parse a WaveFront OBJ file.

    Args:
        path: Path to .obj file.
        flip_v: If True, apply ``v = 1.0 - v``.

    Returns:
        An ObjData instance.

    Raises:
        FileNotFoundError, ValueError on parse errors.
    """
    obj = ObjData()
    line_no = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line_no += 1
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if not parts:
                continue
            cmd = parts[0]

            if cmd == "v":
                if len(parts) < 4:
                    continue
                try:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                except ValueError as e:
                    raise ValueError(f"Bad vertex at line {line_no}: {e}")
                obj.positions.append((x, y, z))

            elif cmd == "vt":
                if len(parts) < 2:
                    continue
                try:
                    u = float(parts[1])
                    v = float(parts[2]) if len(parts) > 2 else 0.0
                except ValueError as e:
                    raise ValueError(f"Bad texcoord at line {line_no}: {e}")
                if flip_v:
                    v = 1.0 - v
                obj.texcoords.append((u, v))

            elif cmd == "vn":
                if len(parts) < 4:
                    continue
                try:
                    xn, yn, zn = (
                        float(parts[1]),
                        float(parts[2]),
                        float(parts[3]),
                    )
                except ValueError as e:
                    raise ValueError(f"Bad normal at line {line_no}: {e}")
                obj.normals.append((xn, yn, zn))

            elif cmd == "f":
                # Support "f v1 v2 v3", "f v1/vt1 v2/vt2 v3/vt3",
                # "f v1/vt1/vn1 ..." and "f v1//vn1 ..."
                def _parse_vertex(token: str) -> Tuple[int, int, int]:
                    """Parse a single vertex reference like 'v', 'v/t', 'v/t/n', 'v//n'."""
                    subs = token.split("/")
                    # OBJ indices are 1-based; we convert to 0-based here.
                    vi = int(subs[0]) - 1 if subs[0] else 0
                    ti = int(subs[1]) - 1 if len(subs) > 1 and subs[1] else -1
                    ni = int(subs[2]) - 1 if len(subs) > 2 and subs[2] else -1
                    return (vi, ti, ni)

                if len(parts) < 4:
                    continue  # skip degenerate
                for token in parts[1:]:
                    obj.faces.append(_parse_vertex(token))

    obj.validate()

    # Auto-generate texcoords if missing
    if not obj.texcoords:
        obj.texcoords = [(0.0, 0.0)] * len(obj.positions)
        print("[info] No vt records found; using (0,0) for all vertices.")

    # Auto-generate normals if missing
    if not obj.normals:
        print("[info] No vn records found; computing flat normals.")
        obj.normals = _compute_flat_normals(obj)

    return obj


def _compute_flat_normals(obj: ObjData) -> List[Tuple[float, float, float]]:
    """Compute per-vertex normals as the average of incident face normals.

    Expects faces to be triangulated (obj.faces is a flat list of vertex
    references where every consecutive triple forms a triangle).
    """
    normals: List[Tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * len(
        obj.positions
    )

    # Process faces as triangles (obj.faces is a flat list of vert refs)
    for i in range(0, len(obj.faces), 3):
        if i + 2 >= len(obj.faces):
            break
        v0 = obj.faces[i][0]
        v1 = obj.faces[i + 1][0]
        v2 = obj.faces[i + 2][0]
        if v0 < 0 or v1 < 0 or v2 < 0:
            continue
        if v0 >= len(obj.positions) or v1 >= len(obj.positions) or v2 >= len(obj.positions):
            continue
        p0 = obj.positions[v0]
        p1 = obj.positions[v1]
        p2 = obj.positions[v2]
        # cross product
        ux = p1[0] - p0[0]
        uy = p1[1] - p0[1]
        uz = p1[2] - p0[2]
        vx = p2[0] - p0[0]
        vy = p2[1] - p0[1]
        vz = p2[2] - p0[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length > 0:
            nx /= length
            ny /= length
            nz /= length

        def _add_norm(idx: int, nn: Tuple[float, float, float]) -> None:
            if 0 <= idx < len(normals):
                ox, oy, oz = normals[idx]
                normals[idx] = (ox + nn[0], oy + nn[1], oz + nn[2])

        _add_norm(v0, (nx, ny, nz))
        _add_norm(v1, (nx, ny, nz))
        _add_norm(v2, (nx, ny, nz))

    # Normalise
    out: List[Tuple[float, float, float]] = []
    for n in normals:
        ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
        if ln > 0:
            out.append((n[0] / ln, n[1] / ln, n[2] / ln))
        else:
            out.append((0.0, 1.0, 0.0))  # fallback UP
    return out


# ──────────────────────────────────────────────────────────────────────
# BMS Packing Helpers
# ──────────────────────────────────────────────────────────────────────

def _clamp_s16(v: int) -> int:
    """Clamp to the signed 16-bit range positions are read back with."""
    if v < -32768:
        return -32768
    if v > 32767:
        return 32767
    return v


def compute_adaptive_scale(positions: List[Tuple[float, float, float]]) -> float:
    """
    Compute the adaptive mainscale for a static .bms.

    Static .bms files use the mesh-kind rule (bms-format.md "Adaptive Scaling")::

        packed = (1.0 + coord) * scale / 2      # .bms (static)
        packed = coord * scale                  # .bma (skinned) -- not this writer

    The 4th component stores scale truncated to (s16), so the effective
    per-vertex scale is ``int(scale)``.  Keep ``int(scale) ≤ 65535``
    so the 4th-component storage does not overflow.

    Strategy:
      Set scale so that the coordinate SPAN fills TARGET_MAX::

        scale = TARGET_MAX / max_abs

      then cap it so the largest raw value ``(1 + max_abs) * scale / 2``
      stays inside the s16 range the engine reads positions with (a mesh
      whose |coord| is small would otherwise saturate).
    """
    TARGET_MAX = 30000.0

    max_abs = 0.0
    for x, y, z in positions:
        max_abs = max(max_abs, abs(x), abs(y), abs(z))

    # Guard against degenerate input (all coords == 0).
    if max_abs < 1e-6:
        max_abs = 1e-6

    scale = TARGET_MAX / max_abs

    # Clamp to keep the 4th-component WORD readable as unsigned 16-bit.
    if scale > 65535.0:
        scale = 65535.0

    # Ensure minimum useful precision.
    if scale < 100.0:
        scale = 100.0

    # 2026-10-16: with the static .bms form `raw = (1 + coord) * scale / 2`
    # the largest raw is `(1 + max_abs) * scale / 2`; cap the scale so it
    # cannot exceed s16 (else _clamp_s16 would flatten the extreme geometry).
    max_scale = 65534.0 / (1.0 + max_abs)
    if scale > max_scale:
        scale = max_scale

    return scale


def pack_pos_adaptive(
    pos: Tuple[float, float, float], scale: float
) -> Tuple[int, int, int, int]:
    """
    Pack a static-.bms vertex position with an adaptive mainscale.

    Uses the static form of the mesh-kind rule (bms-format.md
    "Adaptive Scaling")::

        packed = int((1.0 + coord) * scale * 0.5 + 0.5)

    2026-10-16: this used to be ``packed = coord * scale``, which is the
    SKINNED (.bma) rule -- every static mesh written with it came out
    half-size and shifted +0.5 in game.  Evidence: 85 same-name .bms/.bma
    twin pairs (36 agree only under the static form, 0/85 under
    ``coord * scale``) plus whole-corpus ground statistics over models/.

    The 4th component stores the truncated integer scale so the reader
    can retrieve it as a per-vertex scale::

        reader: scale = ps if ps else mainscale

    Values are clamped to s16 (the engine reads them through ``to_s16``).
    Returns (x, y, z, scale_as_u16) as unsigned 16-bit integers.
    """
    x, y, z = pos
    px = _clamp_s16(int((1.0 + x) * scale * 0.5 + 0.5))
    py = _clamp_s16(int((1.0 + y) * scale * 0.5 + 0.5))
    pz = _clamp_s16(int((1.0 + z) * scale * 0.5 + 0.5))
    ps = int(scale) & 0xFFFF
    return (px & 0xFFFF, py & 0xFFFF, pz & 0xFFFF, ps)


def pack_pos_non_adaptive(
    pos: Tuple[float, float, float]
) -> Tuple[int, int, int, int]:
    """
    Pack a static-.bms vertex position at the non-adaptive scale (512).

    Same static form, scale fixed at 512::

        packed = int((1.0 + coord) * 256.0 + 0.5)

    The 4th component is set to 0; the reader falls back to mainscale=512.0.

    2026-10-16: the old ``max(0, min(511, ...))`` clamp was wrong -- the
    original corpus stores raw values outside [0, 511] (measured span
    -0.8*scale .. +1.4*scale over the non-adaptive .bms files in models/),
    so the clamp silently flattened anything wider than +/-1 game units.
    Clamped to s16 instead (bms-format.md "Adaptive Scaling").

    Returns (x, y, z, 0) as unsigned 16-bit integers.
    """
    x, y, z = pos
    px = _clamp_s16(int((1.0 + x) * 256.0 + 0.5))
    py = _clamp_s16(int((1.0 + y) * 256.0 + 0.5))
    pz = _clamp_s16(int((1.0 + z) * 256.0 + 0.5))
    return (px & 0xFFFF, py & 0xFFFF, pz & 0xFFFF, 0)


def pack_normal(normal: Tuple[float, float, float]) -> int:
    """
    Pack a unit normal into a DWORD.

    Formula measured over the whole models/ corpus (2684 files, 3,217,751
    vertices, all four mesh kinds -- see bms-format.md / bma-format.md):

        comp = int((1.0 + value) * 127.5), clamped to [0, 255]
        result = Z | (Y << 8) | (X << 16) | (0xFF << 24)
    """
    nx, ny, nz = normal
    r = int((1.0 + nx) * 127.5)
    g = int((1.0 + ny) * 127.5)
    b = int((1.0 + nz) * 127.5)
    r = max(0, min(r, 255))
    g = max(0, min(g, 255))
    b = max(0, min(b, 255))
    # Z | Y<<8 | X<<16 | 0xFF<<24
    return (b) | (g << 8) | (r << 16) | (0xFF << 24)


def pack_uv(uv: Tuple[float, float]) -> Tuple[int, int]:
    """
    Pack a UV coordinate pair into unsigned 16-bit shorts.

    Uses MESH_UV_SCALE = 2048.0 (corpus-measured UV divisor):

        packed = int(value * 2048.0 + 0.5)

    UV coordinates are packed as-is (u * 2048).  Do NOT fold into [0,1) —
    original game BMAs legitimately store UV > 1 (tiling textures), and the
    engine reads UV as SHORT2 (signed).  Folding collapses distinct UVs and
    breaks wrap-addressed triangles crossing the 0/1 boundary (see spec
    pipeline.md → UV V 方向约定, 2026-08-03).
    """
    u, v = uv
    pu = int(u * MESH_UV_SCALE + 0.5)
    pv = int(v * MESH_UV_SCALE + 0.5)
    # Mask to 16 bits (matching WORD overflow behavior)
    pu &= 0xFFFF
    pv &= 0xFFFF
    return (pu, pv)


# ──────────────────────────────────────────────────────────────────────
# Material Section Builder
# ──────────────────────────────────────────────────────────────────────

# BMS material block helpers (independent from BMA writer).
#
# Most original game BMS files use k_diffuse as the shader param key,
# NOT k_specularenvspecmask (which is the BMA skinned-mesh convention).
# The BMS material block is also simpler: no texSpecular, texEnv,
# cSpecular, cEnv, or tgSpecular entries.

# k_diffuse shader param value extracted from abbey.bms (type-0, 57 bytes).
# This is the canonical default for simple static meshes.
_DEFAULT_SHADER_PARAMS = bytes.fromhex(
    "00860000000000000000000000020000"
    "000000000000000000ff000000000000"
    "000000803fcdcc4c3e0000803f000000"
    "4000000000cdcccc3d"
)

# k_specularenvspecmask shader param value extracted from alchemist.bms
# (type-0, 57 bytes, block 1 at material_data offset 0, 2026-08-04).
# Differs from the k_diffuse template: DWORD[0]=0x00008000 (vs 0x00008600),
# DWORD[3]=0x00000300 (vs 0x00000200); DWORDs [4]-[14] identical.
# DWORDs:
#   [ 0]=0x00008000  [ 1]=0x00000000  [ 2]=0x00000000  [ 3]=0x00000300
#   [ 4]=0x00000000  [ 5]=0x00000000  [ 6]=0x0000ff00  [ 7]=0x00000000
#   [ 8]=0x80000000  [ 9]=0x4ccccd3f  [10]=0x8000003e  [11]=0x0000003f
#   [12]=0x00000040  [13]=0xcccccd00  [14]=partial(0x3d)
_SPEC_SHADER_PARAMS = bytes.fromhex(
    "00800000000000000000000000030000"
    "000000000000000000ff000000000000"
    "000000803fcdcc4c3e0000803f000000"
    "4000000000cdcccc3d"
)

_DEFAULT_TG_BLOB = bytes.fromhex(
    "00000000cdcdcdcdcdcdcdcdcdcdcdcd0000003a"
    "000000000000000000000000000000000000003a"
    "0000000000000000000000000000000000000000"
    "0000803f0000803f000000000000000000000000"
)

# type-5 (tgDiffuse) value size is version-gated (engine-routine the disassembly C 2758480):
#   version <  0x40007 → 80 B (legacy raw blob, _DEFAULT_TG_BLOB above)
#   version == 0x40007 → 20 B (5 u32, engine-routine)
#   version >= 0x40008 → 32 B (8 u32, engine-routine)
# Defaults extracted from original game BMS files (models/cube.bms for v8,
# common v7 pattern with texture id = 0).
_TG_BLOB_V7 = bytes.fromhex(
    "0100000005000000000000000000000000000000"
)
_TG_BLOB_V8 = bytes.fromhex(
    "0000000000000000000000000000803f0000803f"
    "000000000000000000000000"
)

def _write_mat_key(buf: bytearray, key: bytes, value_type: int, value: bytes) -> None:
    buf.extend(struct.pack("<I", len(key)))
    buf.extend(key)
    buf.extend(b"\x00")
    buf.extend(struct.pack("<I", value_type))
    buf.extend(value)

def _write_mat_str(buf: bytearray, key: bytes, value: str) -> None:
    encoded = value.encode("utf-8", errors="replace")
    _write_mat_key(buf, key, 6,
        struct.pack("<I", len(encoded)) + encoded + b"\x00")

def _write_mat_floats4(buf: bytearray, key: bytes, *floats: float) -> None:
    _write_mat_key(buf, key, 4, struct.pack("<4f", *floats))

def _write_mat_shader_params(buf: bytearray) -> None:
    """Write a type-0 entry with k_diffuse shader params for static meshes."""
    _write_mat_key(buf, b"k_diffuse", 0, _DEFAULT_SHADER_PARAMS)

def _write_mat_half(buf: bytearray, key: bytes, value: float) -> None:
    _write_mat_key(buf, key, 2, struct.pack("<f", value))

def _write_mat_tg_blob(buf: bytearray, key: bytes, version: int) -> None:
    """Write a type-5 tgDiffuse entry with the version-appropriate value size."""
    if version >= 0x00040008:
        blob = _TG_BLOB_V8
    elif version >= 0x00040007:
        blob = _TG_BLOB_V7
    else:
        blob = _DEFAULT_TG_BLOB
    _write_mat_key(buf, key, 5, blob)

def _build_material_block(tex_name: str, version: int) -> bytes:
    """Build one BMS material block using k_diffuse (simple static mesh).

    Mirrors the common original game BMS pattern (abbey.bms, anchor.bms,
    absorbent_magic.bms, etc.): only the six entries that simple static
    meshes need.  No specular/env entries — those are only present in
    ``k_specularenvspecmask`` BMS files (e.g. alchemist.bms), which
    this default template does NOT target.

    For version >= 0x00040007 the engine reads an extra ``v21`` field
    (= param count) after the fixed 28-byte header block, before the
    key-value params (engine-routine the disassembly C 2758442). Omitting it desyncs the
    param loop → freeze (2026-08-03, Milestone-2 root cause, v8 confirmed).
    """
    buf = bytearray()
    _write_mat_shader_params(buf)
    if version >= 0x00040007:
        # v21 = number of key-value params that follow (texDiffuse,
        # cLuminosity, cDiffuse, fShadowTransp, tgDiffuse = 5).
        buf.extend(struct.pack("<I", 5))
    _write_mat_str(buf, b"texDiffuse", tex_name or "")
    _write_mat_floats4(buf, b"cLuminosity", 0.0, 0.0, 0.0, 1.0)
    _write_mat_floats4(buf, b"cDiffuse", 1.0, 1.0, 1.0, 1.0)
    _write_mat_half(buf, b"fShadowTransp", 1.0)
    _write_mat_tg_blob(buf, b"tgDiffuse", version)
    return bytes(buf)


def make_material_section(mat_count: int, tex_name: str, version: int) -> bytes:
    """Build material section using BMS k_diffuse (simple static mesh) format.

    Each material block follows the common original game BMS pattern
    (abbey.bms, anchor.bms): k_diffuse → texDiffuse → cLuminosity →
    cDiffuse → fShadowTransp → tgDiffuse.
    """
    data = bytearray()
    block = _build_material_block(tex_name, version)
    data.extend(block * mat_count)

    # MeshFragmentsStatic label (marks end of material data)
    data.extend(struct.pack("<I", LABEL_MESH_FRAGMENTS))
    return bytes(data)


def _build_spec_material_block(
    tex_name: str, tex_specular: str, tex_env: str, version: int
) -> bytes:
    """Build one BMS material block using k_specularenvspecmask (11 entries).

    Byte-verified against models/alchemist.bms (v6, block 1 at material_data
    offset 0..568, 2026-08-04 — see spec bms-format.md → "v6+
    k_specularenvspecmask Material Template").  Entry order is FIXED; do not
    omit entries (engine parses the stream by fixed order).

    Version gating is the same engine rule as the k_diffuse template
    (engine-routine, the disassembly C 2758442 / 2758480):
      v6  → no v21 field, tg blobs 80 B
      v7  → v21 = 10 (param count), tg blobs 20 B
      v8+ → v21 = 10, tg blobs 32 B
    """
    buf = bytearray()
    _write_mat_key(buf, b"k_specularenvspecmask", 0, _SPEC_SHADER_PARAMS)
    if version >= 0x00040007:
        # v21 = number of key-value params that follow (texDiffuse,
        # texSpecular, texEnv, cLuminosity, cDiffuse, cSpecular, cEnv,
        # fShadowTransp, tgDiffuse, tgSpecular = 10).
        buf.extend(struct.pack("<I", 10))
    _write_mat_str(buf, b"texDiffuse", tex_name or "")
    _write_mat_str(buf, b"texSpecular", tex_specular or "")
    _write_mat_str(buf, b"texEnv", tex_env or "cubenv_glass.dds")
    # cLuminosity [0.078] and cEnv [1,1,0.6,1] = alchemist.bms values.
    _write_mat_floats4(buf, b"cLuminosity", 0.078, 0.078, 0.078, 1.0)
    _write_mat_floats4(buf, b"cDiffuse", 1.0, 1.0, 1.0, 1.0)
    # Neutral gray specular (alchemist.bms block 1 value, also the 2026-07-31
    # BMA neutral-gray decision — archdemon red tinted non-red models).
    _write_mat_floats4(buf, b"cSpecular", 0.6, 0.6, 0.6, 0.6)
    _write_mat_floats4(buf, b"cEnv", 1.0, 1.0, 0.6, 1.0)
    _write_mat_half(buf, b"fShadowTransp", 1.0)
    _write_mat_tg_blob(buf, b"tgDiffuse", version)
    _write_mat_tg_blob(buf, b"tgSpecular", version)
    return bytes(buf)


def make_material_section_spec(
    mat_count: int, tex_name: str, tex_specular: str, version: int
) -> bytes:
    """Build material section using BMS k_specularenvspecmask format.

    Each material block follows the original game BMS pattern
    (alchemist.bms): k_specularenvspecmask → texDiffuse → texSpecular →
    texEnv → cLuminosity → cDiffuse → cSpecular → cEnv → fShadowTransp →
    tgDiffuse → tgSpecular (11 entries, version-gated v21/tg size).
    """
    data = bytearray()
    block = _build_spec_material_block(
        tex_name, tex_specular, "cubenv_glass.dds", version
    )
    data.extend(block * mat_count)

    # MeshFragmentsStatic label (marks end of material data)
    data.extend(struct.pack("<I", LABEL_MESH_FRAGMENTS))
    return bytes(data)


# ──────────────────────────────────────────────────────────────────────
# v5 Fixed-Structure Material (engine-routine) — 2026-08-03 freeze fix
# ──────────────────────────────────────────────────────────────────────
#
# For v5 files (version <= 0x00040005), the engine parses material entries
# with engine-routine (the disassembly C 2758334-2758407) which uses a FIXED structure —
# NOT the v6+ string-key (k_diffuse/texDiffuse/...) format. Writing the
# v6+ key-value format into a v5 file makes engine-routine read garbage
# lengths (S4=1024, S5/S6≈4GB), and engine-routine copies length+1 bytes into
# a 256-byte stack buffer without clamping (the disassembly ASM 1602505-1602544) →
# stack overflow → game freeze.
#
# This template reproduces the archer_arrow.bms (v5) material bytes exactly.

def _write_v5_str(buf: bytearray, s: str) -> None:
    """Write a v5 length-prefixed string: [4B len][len bytes][1B NUL]."""
    encoded = s.encode("utf-8", errors="replace")
    buf.extend(struct.pack("<I", len(encoded)))
    buf.extend(encoded)
    buf.extend(b"\x00")


def _build_v5_material_block(tex_name: str) -> bytes:
    """Build one v5 fixed-structure material block (engine-routine layout).

    Field order matches engine-routine read sequence (the disassembly C 2758334-2758407).
    Template values decoded from models/archer_arrow.bms (181 bytes).
    """
    buf = bytearray()
    _write_v5_str(buf, "")               # S1  (the disassembly C 2758364)
    _write_v5_str(buf, tex_name or "")   # S2  (the disassembly C 2758365)
    _write_v5_str(buf, "none")           # S3  (the disassembly C 2758366)
    _write_v5_str(buf, "none")           # S4  (the disassembly C 2758367)
    _write_v5_str(buf, "none")           # S5  (the disassembly C 2758370)
    _write_v5_str(buf, "none")           # S6  (the disassembly C 2758371)
    buf.extend(struct.pack("<I", 2))           # v25 (the disassembly C 2758373)
    buf.extend(struct.pack("<I", 0))           # v7a (the disassembly C 2758375)
    buf.extend(struct.pack("<I", 0))           # v7b (the disassembly C 2758376)
    buf.extend(struct.pack("<I", 0))           # v7c (the disassembly C 2758377)
    buf.extend(struct.pack("<f", 1.0))         # v8  (the disassembly C 2758378)
    buf.extend(struct.pack("<f", 1.0))         # v9  (the disassembly C 2758379)
    buf.extend(struct.pack("<f", 1.0))         # v10 (the disassembly C 2758380)
    # v11-13 = 0.2117647 (float bits 0x3E58D8DA). Use the exact original
    # DWORD from archer_arrow.bms — struct.pack('<f', 0.2117647) yields
    # 0x3E58D8D8 (2 ULP off), which would break byte-exact template roundtrip.
    buf.extend(struct.pack("<I", 0x3E58D8DA))  # v11 (the disassembly C 2758381)
    buf.extend(struct.pack("<I", 0x3E58D8DA))  # v12 (the disassembly C 2758382)
    buf.extend(struct.pack("<I", 0x3E58D8DA))  # v13 (the disassembly C 2758383)
    buf.extend(struct.pack("<I", 0))           # v14a (ASM 1552258)
    buf.extend(struct.pack("<I", 0))           # v14b (ASM 1552265)
    buf.extend(struct.pack("<I", 0))           # v15 (ASM 1552272)
    buf.extend(struct.pack("<f", 1.0))         # v24 (the disassembly C 2758390)
    buf.extend(struct.pack("<I", 128))         # v26 (the disassembly C 2758391)
    buf.extend(struct.pack("<I", 0))           # v27 (the disassembly C 2758392)
    buf.extend(struct.pack("<I", 0))           # v28 (the disassembly C 2758393)
    buf.extend(struct.pack("<I", 0))           # v29 (the disassembly C 2758394)
    buf.extend(struct.pack("<I", 0))           # v30 (the disassembly C 2758395)
    buf.extend(struct.pack("<I", 0))           # v31 (the disassembly C 2758396)
    buf.extend(b"\x00" * 20)                   # v16 (engine-routine, 5×u32, ver<0x40008)
    buf.extend(b"\x00" * 20)                   # v17 (engine-routine, 5×u32, ver<0x40008)
    return bytes(buf)


def make_material_section_v5(mat_count: int, tex_name: str) -> bytes:
    """Build material section for v5 files (version <= 0x00040005).

    Uses the fixed structure parsed by engine-routine — required because v5
    files MUST NOT contain v6+ key-value material (freeze cause, 2026-08-03).
    """
    data = bytearray()
    block = _build_v5_material_block(tex_name)
    data.extend(block * mat_count)

    # MeshFragmentsStatic label (marks end of material data)
    data.extend(struct.pack("<I", LABEL_MESH_FRAGMENTS))
    return bytes(data)


# ──────────────────────────────────────────────────────────────────────
# BMS Writer
# ──────────────────────────────────────────────────────────────────────

def write_bms(
    obj: ObjData,
    dst: str,
    tex_name: str = "texture.tga",
    tex_specular: str = "",
    version: int = 0x00040008,
    vfmt: int = 1,
    alpha_data: dict | None = None,
    flags: int | None = None,
) -> None:
    """
    Write a complete BMS file from parsed OBJ data.

    Args:
        obj: Parsed OBJ data (V-flip should be applied during parse).
        dst: Output path for .bms file.
        tex_name: Diffuse texture filename stored in material section.
        tex_specular: Specular texture filename (since 2026-08-04).
            Non-empty → k_specularenvspecmask 11-entry material block;
            empty → k_diffuse 6-entry block (default, unchanged).
        version: BMS file version (default 0x00040008).
        vfmt: Vertex format – 1 (16 B) or 5 (24 B).
        flags: Bitfield (0x20000000 = adaptive, 0x00000000 = non-adaptive).
            If None, derived from alpha_data or defaults to FLAG_ADAPTIVE.
    """
    # ── Prepare data ──────────────────────────────────────────────

    # Since the OBJ uses per-face vertex references (faces list contains
    # individual (v, vt, vn) triplets per corner), we need to de-duplicate
    # unique vertex combinations so that each gets its own entry in the
    # BMS vertex buffer.

    # Build a mapping from (vi, ti, ni) to a unique vertex index
    vert_map: dict[Tuple[int, int, int], int] = {}
    vert_attrs: List[Tuple[float, float, float]] = []    # position
    vert_tex: List[Tuple[float, float]] = []               # UV
    vert_nrm: List[Tuple[float, float, float]] = []        # normal

    for vi, ti, ni in obj.faces:
        key = (vi, ti, ni)
        if key not in vert_map:
            vert_map[key] = len(vert_attrs)
            # position
            if 0 <= vi < len(obj.positions):
                vert_attrs.append(obj.positions[vi])
            else:
                vert_attrs.append((0.0, 0.0, 0.0))
            # texcoord
            if 0 <= ti < len(obj.texcoords):
                vert_tex.append(obj.texcoords[ti])
            else:
                vert_tex.append((0.0, 0.0))
            # normal
            if 0 <= ni < len(obj.normals):
                vert_nrm.append(obj.normals[ni])
            else:
                vert_nrm.append((0.0, 1.0, 0.0))

    vert_count = len(vert_attrs)
    index_count = len(obj.faces)

    # Build index buffer (16-bit unsigned shorts)
    if vert_count > 0xFFFF:
        print(
            f"[warning] {vert_count} unique vertices exceed 16-bit range; "
            "may not render correctly in the game engine."
        )
    indices = [
        vert_map[(vi, ti, ni)] for vi, ti, ni in obj.faces
    ]

    # ── Compute adaptive scale ───────────────────────────────────

    mainscale = compute_adaptive_scale(vert_attrs)

    # ── Determine flags ──────────────────────────────────────────

    if flags is not None:
        pass  # caller-supplied
    elif alpha_data and "flags" in alpha_data:
        flags = alpha_data["flags"]
    else:
        flags = FLAG_ADAPTIVE  # default: adaptive

    # ── Layered flag (bit3, 0x08) must NEVER be written ─────────────
    # The writer always emits exactly ONE vertex array and ONE index array, but
    # `flags & 0x08` tells the engine the file holds 12 layers
    # (layers = ((flags & 8) ? 0xB : 0) + 1, the engine 2787503/2787507) -> the engine
    # would over-read the vertex/index sections by 12x.  The corpus has 242 bit3
    # files (all .bms); layers 1..11 cannot be round-tripped (see bms-format.md
    # "Layered Vertex/Index Arrays"), so the bit is cleared and the loss is warned
    # about instead of being emitted (2026-10-16 round 4).
    if flags & 0x08:
        print(f"WARNING: input flags 0x{flags:08X} has bit3 (layered mesh, 12 layers); "
              f"writing a single-layer file (layers 1..11 are NOT preserved) and "
              f"clearing the bit.", file=sys.stderr)
        flags &= ~0x08

    adaptive = bool(flags & FLAG_ADAPTIVE)
    if not adaptive:
        # Non-adaptive mode: engine ignores header mainscale, uses 512.0 default
        mainscale = 512.0

    # ── Build material data ───────────────────────────────────────

    mat_count = 1
    if alpha_data and alpha_data.get("material_data"):
        raw = base64.b64decode(alpha_data["material_data"])
        # α JSON stores material data WITHOUT the fragment label; re-append it.
        # Verbatim write-back preserves both v5 fixed-structure and v6+
        # key-value materials (byte-identical, including length).
        mat_data = raw + struct.pack("<I", LABEL_MESH_FRAGMENTS)
        mat_count = len(alpha_data.get("groups", [1]))
    elif version <= 0x00040005:
        # v5 (<= 0x00040005): engine parses materials with engine-routine's FIXED
        # structure (the disassembly C 2758334-2758407). The v6+ key-value format would be
        # misread as garbage lengths (freeze, see spec bms-format.md). Use the
        # v5 fixed-structure template (archer_arrow values, S2 = tex_name).
        if tex_specular:
            print(
                "[warning] --tex-specular ignored: v5 fixed-structure material "
                "(engine-routine) has no specular field (spec bms-format.md)."
            )
        mat_data = make_material_section_v5(mat_count, tex_name)
    elif tex_specular:
        # k_specularenvspecmask 11-entry block (2026-08-04; alchemist.bms
        # template, 268 original BMS use this shader). texEnv defaults to
        # cubenv_glass.dds inside _build_spec_material_block.
        mat_data = make_material_section_spec(mat_count, tex_name, tex_specular, version)
    else:
        mat_data = make_material_section(mat_count, tex_name, version)
    # IMPORTANT: Do NOT pad material data to 1024 bytes.
    #
    # The BmaBMS reader reads MatCount*1024 bytes into a buffer and
    # searches for the 0x010C4ECB marker inside that buffer.
    # It then uses the marker's FILE position (not buffer position)
    # to find PartCount immediately after the marker.
    #
    # As long as the marker is within the first 1024 bytes from the
    # start of material data (offset 24 in the file), the reader will
    # find it.  Our material data is ~200 bytes — well within 1024.

    # ── Build group / fragment entries ────────────────────────────

    # For version >= 0x40007: each entry is 20 bytes (5 DWORDs)
    # For version <= 0x40006: each entry is 16 bytes (4 DWORDs)
    group_has_vertex_offset = (version & 0xFF) >= 7

    def _make_group_entry(
        vfmt_id: int,
        mat_id: int,
        idx_off: int,
        idx_sz: int,
        vert_off: int,
    ) -> bytes:
        """Build a single BMS_GRUPA entry."""
        parts = [
            struct.pack("<I", vfmt_id),
            struct.pack("<I", mat_id),
            struct.pack("<I", idx_off),
            struct.pack("<I", idx_sz),
        ]
        if group_has_vertex_offset:
            parts.append(struct.pack("<I", vert_off))
        return b"".join(parts)

    # Single group containing all vertices
    group_entry = _make_group_entry(
        vfmt_id=vfmt,
        mat_id=0,
        idx_off=0,
        idx_sz=index_count,
        vert_off=0,
    )

    # ── Pack vertex data ──────────────────────────────────────────

    vertex_payload = bytearray()
    for i in range(vert_count):
        pos = vert_attrs[i]
        nrm = vert_nrm[i]
        uv = vert_tex[i]

        if adaptive:
            packed_pos = pack_pos_adaptive(pos, mainscale)
        else:
            packed_pos = pack_pos_non_adaptive(pos)
        # Pack as WORD (unsigned short); the reader reinterprets as `short`
        vertex_payload.extend(struct.pack("<HHHH", *packed_pos))

        packed_nrm = pack_normal(nrm)
        vertex_payload.extend(struct.pack("<I", packed_nrm))

        if vfmt == 5:
            # VFMT 5: includes S (binormal) and T (tangent).
            # We compute a simple unit-length S/T from the normal.
            # This is a rough approximation; a proper S/T would require
            # tangent-space computation from mesh topology.
            s_vec = _compute_binormal(nrm)
            t_vec = _compute_tangent(nrm, s_vec)
            vertex_payload.extend(struct.pack("<I", pack_normal(s_vec)))
            vertex_payload.extend(struct.pack("<I", pack_normal(t_vec)))

        packed_u, packed_v = pack_uv(uv)
        vertex_payload.extend(struct.pack("<HH", packed_u, packed_v))

    # ── Assemble file ─────────────────────────────────────────────

    out = bytearray()

    # Header
    out.extend(struct.pack("<I", version))  # version
    out.extend(struct.pack("<I", LABEL_MESH_HEADER))    # MeshHeader section label
    out.extend(struct.pack("<I", flags))                # flags (adaptive or non-adaptive)
    if adaptive:
        out.extend(struct.pack("<f", mainscale))        # adaptive mainscale (absent for non-adaptive)
    out.extend(struct.pack("<I", LABEL_MESH_MATERIALS))  # MeshMaterials section label

    # Material section
    out.extend(struct.pack("<I", mat_count))
    out.extend(mat_data)

    # Part / group section (immediately after the marker, NOT after padding!)
    part_count = 1
    out.extend(struct.pack("<I", part_count))
    out.extend(group_entry)

    # MeshVerticesStatic label before vertex data
    out.extend(struct.pack("<I", LABEL_MESH_VERTICES))

    # Vertex data
    out.extend(struct.pack("<I", vert_count))
    out.extend(vertex_payload)

    # MeshIndices section label between vertex and index data
    out.extend(struct.pack("<I", LABEL_MESH_INDICES))

    # Index data
    out.extend(struct.pack("<I", index_count))
    for idx in indices:
        out.extend(struct.pack("<H", idx))

    # Tail data (shadow geometry, submeshes, etc.) from α JSON
    if alpha_data and alpha_data.get("tail_data"):
        tail_bytes = base64.b64decode(alpha_data["tail_data"])
        out.extend(tail_bytes)

    # ── Write ─────────────────────────────────────────────────────

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "wb") as fh:
        fh.write(out)

    # Report
    vfmt_size = 16 if vfmt == 1 else 24
    print(f"[ok] Wrote {dst}")
    print(f"     Vertices : {vert_count}")
    print(f"     Indices  : {index_count}")
    print(f"     VFMT     : {vfmt} ({vfmt_size} B/vert)")
    print(f"     Scale    : {mainscale:.4f}")
    print(f"     Size     : {len(out)} bytes")


def write_bms_groups(
    dst: str,
    positions: List[Tuple[float, float, float]],
    normals: List[Tuple[float, float, float]],
    uvs: List[Tuple[float, float]],
    indices: List[int],
    groups: List[dict],
    material_blocks: List[bytes],
    version: int = 0x00040008,
    vfmt: int = 5,
    flags: int = FLAG_ADAPTIVE,
    mainscale: Optional[float] = None,
    tangents: Optional[List[Tuple[Tuple[float, float, float],
                                   Tuple[float, float, float]]]] = None,
    tail_data: bytes = b"",
    verbose: bool = True,
) -> None:
    """Write a multi-fragment / multi-material static ``.bms``.

    WHY THIS EXISTS (2026-11-03, KB2 static props)
    ----------------------------------------------
    ``write_bms`` writes exactly ONE group and ONE material.  Original static
    meshes routinely use several: ``models/alchemist.bms`` has 3 groups with
    ``mat_id`` 0/1/2 over ONE shared vertex buffer (all ``vert_off == 0``,
    indices global).  A multi-material GLB therefore cannot be represented by
    ``write_bms`` without silently collapsing slots — the exact failure that
    turned the KB2 barn's 4 materials into 1.

    LAYOUT CONTRACT (evidence: bms-format.md §Multi-fragment / §Fragment):
      * one shared vertex buffer, all groups report ``vertex_offset = 0``;
      * group record = ``(vfmt, material_id, index_offset, index_count,
        vertex_offset)`` for version >= 0x40007 (4 DWORDs for v6);
      * ``index_offset`` is an ELEMENT offset into the single MeshIndices
        array; groups are expected to be contiguous but this writer does not
        require it;
      * ``material_blocks[i]`` is the raw serialized material block for
        ``material_id == i`` (build it with ``bms_material_edit.build_block``);
      * all groups must share one ``vfmt`` because the vertex buffer is shared.

    The single-material ``write_bms`` path is untouched so existing callers
    keep byte-identical output.
    """
    n_vert = len(positions)
    if n_vert == 0:
        raise ValueError("write_bms_groups: empty positions")
    if len(normals) != n_vert or len(uvs) != n_vert:
        raise ValueError("write_bms_groups: positions/normals/uvs length mismatch")
    if not groups:
        raise ValueError("write_bms_groups: at least one group is required")
    if not material_blocks:
        raise ValueError("write_bms_groups: at least one material block is required")
    if vfmt not in (VFMT_PACKPOS, VFMT_BUMP):
        raise ValueError(f"write_bms_groups: unsupported vfmt {vfmt}")

    for i, g in enumerate(groups):
        gv = int(g.get("vfmt", vfmt))
        if gv != vfmt:
            raise ValueError(
                f"write_bms_groups: group {i} vfmt {gv} != shared vertex vfmt {vfmt}")
        mat = int(g.get("material_id", i))
        if not 0 <= mat < len(material_blocks):
            raise ValueError(
                f"write_bms_groups: group {i} material_id {mat} out of range "
                f"0..{len(material_blocks)-1}")

    # Resolve index ranges (allow explicit offsets; default = contiguous).
    resolved = []
    cursor = 0
    for i, g in enumerate(groups):
        ioff = int(g.get("index_offset", cursor))
        icnt = int(g.get("index_count", -1))
        if icnt < 0:
            raise ValueError(f"write_bms_groups: group {i} missing index_count")
        if ioff != cursor:
            # A legal gap is possible in principle, but silently accepting it
            # would hide a caller bug; require contiguous groups.
            raise ValueError(
                f"write_bms_groups: group {i} index_offset {ioff} != running "
                f"cursor {cursor} (groups must be contiguous)")
        if ioff + icnt > len(indices):
            raise ValueError(
                f"write_bms_groups: group {i} range {ioff}+{icnt} exceeds "
                f"index buffer {len(indices)}")
        resolved.append((int(g.get("vfmt", vfmt)), int(g.get("material_id", i)),
                         ioff, icnt))
        cursor += icnt
    if cursor != len(indices):
        raise ValueError(
            f"write_bms_groups: groups cover {cursor} indices but buffer has "
            f"{len(indices)}")

    # Layered flag cannot be represented by this writer (single layer).
    if flags & 0x08:
        print("WARNING: write_bms_groups: flags bit3 (layered) cleared; "
              "the writer emits one vertex/index layer.", file=sys.stderr)
        flags &= ~0x08
    adaptive = bool(flags & FLAG_ADAPTIVE)
    if mainscale is None:
        mainscale = compute_adaptive_scale(positions) if adaptive else 512.0
    elif not adaptive:
        mainscale = 512.0

    # Vertex payload.
    vertex_payload = bytearray()
    for i in range(n_vert):
        pos = positions[i]
        nrm = normals[i]
        uv = uvs[i]
        packed_pos = (pack_pos_adaptive(pos, mainscale) if adaptive
                      else pack_pos_non_adaptive(pos))
        vertex_payload.extend(struct.pack("<HHHH", *packed_pos))
        vertex_payload.extend(struct.pack("<I", pack_normal(nrm)))
        if vfmt == VFMT_BUMP:
            if tangents is not None:
                s_vec, t_vec = tangents[i]
            else:
                s_vec = _compute_binormal(nrm)
                t_vec = _compute_tangent(nrm, s_vec)
            vertex_payload.extend(struct.pack("<I", pack_normal(s_vec)))
            vertex_payload.extend(struct.pack("<I", pack_normal(t_vec)))
        packed_u, packed_v = pack_uv(uv)
        vertex_payload.extend(struct.pack("<HH", packed_u, packed_v))

    out = bytearray()
    out.extend(struct.pack("<I", version))
    out.extend(struct.pack("<I", LABEL_MESH_HEADER))
    out.extend(struct.pack("<I", flags))
    if adaptive:
        out.extend(struct.pack("<f", mainscale))
    out.extend(struct.pack("<I", LABEL_MESH_MATERIALS))
    out.extend(struct.pack("<I", len(material_blocks)))
    for block in material_blocks:
        out.extend(block)
    out.extend(struct.pack("<I", LABEL_MESH_FRAGMENTS))
    out.extend(struct.pack("<I", len(resolved)))
    group_has_vertex_offset = (version & 0xFF) >= 7
    for gv, mat, ioff, icnt in resolved:
        out.extend(struct.pack("<IIII", gv, mat, ioff, icnt))
        if group_has_vertex_offset:
            out.extend(struct.pack("<I", 0))
    out.extend(struct.pack("<I", LABEL_MESH_VERTICES))
    out.extend(struct.pack("<I", n_vert))
    out.extend(vertex_payload)
    out.extend(struct.pack("<I", LABEL_MESH_INDICES))
    out.extend(struct.pack("<I", len(indices)))
    for idx in indices:
        out.extend(struct.pack("<H", int(idx)))
    out.extend(tail_data)

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "wb") as fh:
        fh.write(out)
    if verbose:
        print(f"[ok] Wrote {dst}")
        print(f"     Vertices : {n_vert}")
        print(f"     Indices  : {len(indices)}")
        print(f"     Groups   : {len(resolved)}")
        print(f"     Materials: {len(material_blocks)}")
        print(f"     VFMT     : {vfmt} ({16 if vfmt == VFMT_PACKPOS else 24} B/vert)")
        print(f"     Scale    : {mainscale:.4f}")
        print(f"     Size     : {len(out)} bytes")


def _compute_binormal(normal: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Compute an arbitrary unit-length binormal (S) orthogonal to *normal*."""
    nx, ny, nz = normal
    # Cross with an axis not parallel to the normal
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
    """Compute tangent (T) as cross-product of normal × binormal (orthogonalises)."""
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
# CLI
# ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Write a King's Bounty: Crossworlds .bms file from .obj",
    )
    parser.add_argument("input", help="Source WaveFront OBJ file")
    parser.add_argument("output", help="Output BMS file path")
    parser.add_argument(
        "--flip-v",
        action="store_true",
        default=True,
        help="Flip V texture coordinate (default: True, matches bms_reader default)",
    )
    parser.add_argument(
        "--tex",
        default="texture.tga",
        help="Diffuse texture name (default: texture.tga)",
    )
    parser.add_argument(
        "--tex-specular",
        default="",
        help="Specular texture name (since 2026-08-04); non-empty → "
             "k_specularenvspecmask 11-entry material block "
             "(texEnv defaults to cubenv_glass.dds, cSpecular neutral gray). "
             "Ignored for version <= 0x00040005 (v5 fixed-structure material).",
    )
    parser.add_argument(
        "--version",
        type=lambda s: int(s, 16),
        default=0x00040008,
        help="BMS version in hex (default: 0x00040008)",
    )
    parser.add_argument(
        "--vfmt",
        type=int,
        choices=[1, 5],
        default=1,
        help="Vertex format: 1 (16 B) or 5 (24 B, with S/T). Default: 1",
    )
    parser.add_argument(
        "--alpha",
        type=str,
        default=None,
        help="α JSON companion (from bma_reader or bms_reader --alpha); preserves material_data + tail_data",
    )

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    alpha_data = None
    if args.alpha:
        if not os.path.isfile(args.alpha):
            print(f"[error] α JSON not found: {args.alpha}", file=sys.stderr)
            sys.exit(1)
        with open(args.alpha, "r", encoding="utf-8") as f:
            alpha_data = json.load(f)

    print(f"[info] Parsing {args.input} ...")
    obj = parse_obj(args.input, flip_v=args.flip_v)
    print(f"       {len(obj.positions)} positions, "
          f"{len(obj.texcoords)} texcoords, "
          f"{len(obj.normals)} normals, "
          f"{len(obj.faces)} face corners")

    write_bms(
        obj,
        args.output,
        tex_name=args.tex,
        tex_specular=args.tex_specular,
        version=args.version,
        vfmt=args.vfmt,
        alpha_data=alpha_data,
    )


if __name__ == "__main__":
    main()
