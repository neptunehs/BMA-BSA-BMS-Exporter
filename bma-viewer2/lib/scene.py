"""Model2 data layer and native GPU resources for BMA Viewer 2 M3b2b2.

``read_bms`` is the single file parser.  This module reproduces the old model's
semantic arrays without constructing the old matplotlib/DDS-decoding ``Model``.
Texture bytes are never decoded in Python; they are handed to D3DX in memory.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import struct
import sys
import zipfile
from typing import Sequence

import numpy as np

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from bma_material_edit import family_of  # noqa: E402
from bma_model import (  # noqa: E402
    _parse_mat_strs,
    _parse_mat_vec3,
    _vec3,
    build_vert_to_group,
)
from bms_reader import (  # noqa: E402
    LABEL_MESH_INDICES,
    LABEL_MESH_VERTICES_SKINNED,
    VFMT1_SIZE,
    VFMT3_SIZE,
    VFMT5_SIZE,
    VFMT7_SIZE,
    read_bms,
)
from d3d9_scene import TANGENT_STRIDE, VERTEX_STRIDE  # noqa: E402
from material_state import material_render_state as _material_render_state  # noqa: E402


#: v5 (version <= 0x40005) fixed-structure material record, per
#: ``bms-format.md`` "v5 Fixed-Structure Material Format" (``engine-routine``):
#: 6 length-prefixed strings + 22 fixed fields (80 B) + 2 x 20 B type-5 blobs.
V5_MATERIAL_STRING_COUNT = 6
V5_MATERIAL_FIELD_BYTES = 80
V5_MATERIAL_BLOB_BYTES = 40

#: Fallback env colour when the parser produced no ``cEnv`` for that index.
#: It mirrors the legacy parser (``bma_model.Model``), which the equality gate
#: (``accept_m2``) compares array-for-array, so the value is a **parity**
#: choice, not an engine default.  It is also unobservable: a material block
#: cannot lack ``cEnv`` when its family samples ``texEnv``
#: (``bma-material-format.md`` 1.9.1 rows 38/39/40 declare it in the fixed
#: parameter table, and the block parser rejects a table that does not match),
#: and families without ``texEnv`` never read the constant.
C_ENV_FALLBACK = (1.0, 1.0, 1.0)

#: Texture resolution/read failures that must become `texture=error` status,
#: never escape the render path.  ``BadZipFile`` and ``struct.error`` are not
#: ``OSError`` subclasses; a corrupt ``.kfs`` can raise either.
_TEXTURE_READ_ERRORS = (OSError, ValueError, zipfile.BadZipFile, struct.error)


def _parse_v5_material_records(raw: bytes) -> list[dict]:
    """Decode v5 fixed-structure material records; raises on a truncated blob.

    Only ``strings[1]`` (S2) has a documented meaning: the texture name.  The
    22 positional fields are returned raw and are not interpreted here.
    """
    records: list[dict] = []
    offset = 0
    total = len(raw)

    def read_string() -> str:
        nonlocal offset
        if offset + 4 > total:
            raise ValueError("v5 material: truncated string length at %d" % offset)
        length = struct.unpack_from("<I", raw, offset)[0]
        offset += 4
        if length > 255 or offset + length + 1 > total:
            raise ValueError("v5 material: string length %d at %d" % (length, offset))
        text = raw[offset:offset + length].split(b"\x00", 1)[0].decode("ascii", "ignore")
        offset += length + 1
        return text

    while offset < total:
        strings = [read_string() for _ in range(V5_MATERIAL_STRING_COUNT)]
        need = V5_MATERIAL_FIELD_BYTES + V5_MATERIAL_BLOB_BYTES
        if offset + need > total:
            raise ValueError("v5 material: truncated fixed block at %d" % offset)
        fields = list(struct.unpack_from("<20I", raw, offset))
        offset += V5_MATERIAL_FIELD_BYTES + V5_MATERIAL_BLOB_BYTES
        records.append({"strings": strings, "fields": fields})
    return records


# v5 texture slots: string index -> viewer role.  Anchors: the five
# engine-routine string copies in engine-routine (C 2757935-2757939 / 2758093-2758096)
# plus the "no material %s%s%s" message (C 2758041-2758053).
V5_TEXTURE_SLOTS = (
    ("diffuse", 1),   # S2 -> +480
    ("specular", 2),  # S3 -> +736
    ("env", 3),       # S4 -> +992
    ("normal", 4),    # S5 -> +1248 (bump)
    ("envmask", 5),   # S6 -> +1504
)

# engine-routine class tree (C 2757876-2758323); vtable names are the anchors.
V5_CLASS_BY_COMBINATION = {
    (True, True, True, True): "FXMaterial_BumpSpecularEnvmask_c",
    (True, True, True, False): "FXMaterial_BumpSpecularEnvbump_c",
    (True, True, False, False): "FXMaterial_BumpSpecular_c",
    (True, True, False, True): "FXMaterial_Diffuse_c",   # engine prints "no material"
    (True, False, True, True): "FXMaterial_Diffuse_c",
    (True, False, True, False): "FXMaterial_Diffuse_c",
    (True, False, False, True): "FXMaterial_Diffuse_c",
    (True, False, False, False): "FXMaterial_Diffuse_c",
    (False, True, True, True): "FXMaterial_SpecularEnvmask_c",
    (False, True, True, False): "FXMaterial_SpecularEnv_c",
    (False, True, False, False): "FXMaterial_Specular_c",
    (False, True, False, True): "FXMaterial_Diffuse_c",
    (False, False, True, True): "FXMaterial_DiffuseEnvmask_c",
    (False, False, True, False): "FXMaterial_DiffuseEnv_c",
    (False, False, False, True): "FXMaterial_Diffuse_c",
    (False, False, False, False): "FXMaterial_Diffuse_c",
}


def v5_texture_name(strings: Sequence[str], slot: int) -> str:
    """Return a v5 texture slot name, treating ``""``/``"none"`` as absent.

    ``engine-routine`` (C 2523839-2523853) is a resource-table lookup, so the
    exporter's ``"none"`` placeholder is exactly "no texture".
    """
    if not 0 <= slot < len(strings):
        return ""
    name = (strings[slot] or "").strip()
    if not name or name.lower() == "none":
        return ""
    return name


def v5_blend_mode(op: int, src: int, dst: int) -> int:
    """Map the v5 raw D3D blend triple to the 0..6 mode (engine-routine).

    C 2620816-2620857; the returned enum is the same one the v6+ payload stores
    directly, so ``bma-material-format.md`` 1.5 applies unchanged.
    """
    op, src, dst = int(op), int(src), int(dst)
    if op == 0:
        return 0
    if op == 1:
        if src == 2 and dst == 2:
            return 1
        if src == 5:
            if dst == 2:
                return 2
            if dst == 6:
                return 3
        if (src == 3 and dst == 2) or (src == 5 and dst == 4):
            return 2
        if src == 2 and dst == 5:
            return 1
    if op == 3:
        if src == 5 and dst == 2:
            return 5
        if src == 2 and dst == 2:
            return 4
    return 0


def v5_material_class(specular: bool, env: bool, bump: bool,
                      envmask: bool) -> tuple[str, str]:
    """Return ``(engine class, note)`` for the four presence tests.

    The combination table is the literal ``engine-routine`` tree; combinations the
    engine does not implement fall back to ``FXMaterial_Diffuse_c`` after
    printing "no material ... yet".
    """
    key = (bump, specular, env, envmask)
    engine_class = V5_CLASS_BY_COMBINATION[key]
    if engine_class != "FXMaterial_Diffuse_c":
        return engine_class, ""
    if not any(key):
        return engine_class, ""
    return engine_class, "unsupported-combination"


def _v5_field_float(fields: Sequence[int], index: int) -> float:
    """Read one v5 positional field as a float32 bit pattern."""
    value = struct.unpack_from("<f", struct.pack("<I", int(fields[index]) & 0xFFFFFFFF))[0]
    return value if math.isfinite(value) else 0.0


#: v5 engine class -> Viewer 2 family.  Only ``FXMaterial_Diffuse_c`` has a
#: verified stage map (one diffuse sampler); the other legacy classes are named
#: ``v5:<Class>`` so they stay explicit unknowns instead of inventing stages.
V5_FAMILY_BY_CLASS = {
    "FXMaterial_Diffuse_c": "k_diffuse",
}


def _v5_material_semantics(record: dict) -> dict:
    """Decode one v5 record into the fields the engine actually consumes.

    Anchors (``bma-viewer2.md`` 5.1.2): ``engine-routine`` C 2758334-2758407 for
    the offsets, ``engine-routine`` C 2620816-2620857 for the blend triple, and
    ``engine-routine`` C 2757876-2758323 for the class selection.
    """
    strings = list(record["strings"])
    fields = list(record["fields"])
    textures = {role: v5_texture_name(strings, slot)
                for role, slot in V5_TEXTURE_SLOTS}
    engine_class, note = v5_material_class(
        bool(textures["specular"]), bool(textures["env"]),
        bool(textures["normal"]), bool(textures["envmask"]))
    family = V5_FAMILY_BY_CLASS.get(engine_class, "v5:" + engine_class)
    # F16 stores the complement: material+0x12C = 255 - F16 (C 2758312).
    opacity = 255 - int(fields[15])
    opacity = 0 if opacity < 0 else (255 if opacity > 255 else opacity)
    return {
        "strings": strings,
        "fields": fields,
        "textures": textures,
        "engine_class": engine_class,
        "note": note,
        "family": family,
        "diffuse": textures["diffuse"],
        "specular": textures["specular"],
        "env": textures["env"],
        "normal": textures["normal"],
        "envmask": textures["envmask"],
        "flags": int(fields[0]),
        "alpharef": int(fields[14]),
        "opacity": opacity,
        "blend": v5_blend_mode(fields[16], fields[17], fields[18]),
        # Two colour groups; corpus values are raw and unmapped (5.1.2 E).
        "colour1": tuple(_v5_field_float(fields, i) for i in (4, 5, 6)),
        "colour2": tuple(_v5_field_float(fields, i) for i in (7, 8, 9)),
    }


# ---------------------------------------------------------------------------
# v6+ material block walker.
#
# ``bms-format.md`` "BMS 材质主线" documents the block header as
# ``[key][NUL][u32 name_len][name][NUL][56 B fixed body]``: the type-0 entry
# carries a *second* length-prefixed string (the material name), and the old
# viewer's walker misread ``name_len`` as ``vt`` and rejected every named block.
# Viewer 2 cannot modify ``tools/bma_viewer/``, so the corrected walker lives
# here.  Differences from ``bma_model._walk_mat_blocks``:
#
# * the u32 after the key is the material-name length, not a value type;
# * the 57-byte ``params`` payload starts at the NUL after the name
#   (``payload[0]`` = name#2 length = 0 in the corpus);
# * value type 3 (16 B vector/constant, ``bma-material-format.md`` §1.9.1) is
#   accepted, so ``k_diffuseclip`` / ``k_solid`` / ``k_alphadecal`` blocks parse;
# * v6 detects the next block by an invalid value type instead of ``vt == 0``,
#   so multi-block files whose blocks carry names do not desync.
# ---------------------------------------------------------------------------

MATERIAL_VALUE_TYPES = frozenset((2, 3, 4, 5, 6))


def _read_mat_entry_v2(raw: bytes, pos: int):
    """Read one entry header -> ``(key, name_len, payload_off)`` or ``(None,)*3``."""
    n = len(raw)
    if pos + 8 > n:
        return None, None, None
    klen = struct.unpack_from("<I", raw, pos)[0]
    if klen == 0 or klen > 64 or pos + 4 + klen + 5 > n:
        return None, None, None
    key = raw[pos + 4:pos + 4 + klen].decode("utf-8", "replace")
    p = pos + 4 + klen
    if raw[p] != 0:
        return None, None, None
    name_len = struct.unpack_from("<I", raw, p + 1)[0]
    if name_len > 255:
        return None, None, None
    return key, name_len, p + 5


def _read_mat_value_v2(raw: bytes, off: int, vt: int, tg_size: int):
    """Read one value -> ``(value, next_pos)``; unknown type/overrun -> ``(None, None)``."""
    n = len(raw)
    if vt == 6:
        if off + 4 > n:
            return None, None
        sl = struct.unpack_from("<I", raw, off)[0]
        if sl > 4096 or off + 4 + sl + 1 > n:
            return None, None
        return raw[off + 4:off + 4 + sl].decode("utf-8", "replace"), off + 4 + sl + 1
    if vt == 0:
        if off + 57 > n:
            return None, None
        return raw[off:off + 57], off + 57
    if vt == 2:
        if off + 4 > n:
            return None, None
        return struct.unpack_from("<f", raw, off)[0], off + 4
    if vt == 3:
        # 16 B vector/constant (cColor, vCameraPos, vTex0, vClipBounds, fogInfo).
        if off + 16 > n:
            return None, None
        return bytes(raw[off:off + 16]), off + 16
    if vt == 4:
        if off + 16 > n:
            return None, None
        return tuple(struct.unpack_from("<4f", raw, off)), off + 16
    if vt == 5:
        if off + tg_size > n:
            return None, None
        return bytes(raw[off:off + tg_size]), off + tg_size
    return None, None


def _walk_mat_blocks_v2(raw: bytes, version: int):
    """Split ``material_data_raw`` into ``[{shader, name, params, entries}]``.

    Returns ``None`` when the bytes do not fit the v6+ layout (v5 fixed
    structure, unknown value type, overrun), matching the old walker's contract.
    """
    if not raw:
        return None
    has_v21 = version >= 0x00040007
    tg_size = 32 if version >= 0x00040008 else (20 if has_v21 else 80)
    blocks = []
    p, n = 0, len(raw)
    while p < n:
        key, name_len, off = _read_mat_entry_v2(raw, p)
        if key is None:
            return None
        if off + name_len + 1 > n:
            return None
        name = raw[off:off + name_len].decode("utf-8", "replace")
        params_off = off + name_len
        if raw[params_off] != 0:
            return None
        if params_off + 57 > n:
            return None
        params = raw[params_off:params_off + 57]
        p = params_off + 57
        entries = {}
        if has_v21:
            if p + 4 > n:
                return None
            count = struct.unpack_from("<I", raw, p)[0]
            p += 4
            if count > 4096:
                return None
            for _ in range(count):
                k2, t2, off2 = _read_mat_entry_v2(raw, p)
                if k2 is None:
                    return None
                v2, p = _read_mat_value_v2(raw, off2, t2, tg_size)
                if p is None:
                    return None
                entries[k2] = v2
        else:
            while p < n:
                k2, t2, off2 = _read_mat_entry_v2(raw, p)
                if k2 is None:
                    return None
                if t2 not in MATERIAL_VALUE_TYPES:
                    break
                v2, p = _read_mat_value_v2(raw, off2, t2, tg_size)
                if p is None:
                    return None
                entries[k2] = v2
        blocks.append({"shader": key, "name": name,
                       "params": params, "entries": entries})
    return blocks or None


#: Legacy shader keys that name a native family without the ``k_`` prefix.
#: ``diffuse``/``specular`` also exist in ``bma_material_edit._SHADER_ALIASES``;
#: ``specularenv`` is the corpus alias whose 10 entries match ``k_specularenv``
#: byte-for-byte (``bms-format.md`` "BMS 旧 shader 名").
LEGACY_FAMILY_ALIASES = {
    "diffuse": "k_diffuse",
    "specular": "k_specular",
    "specularenv": "k_specularenv",
}


def _family_of(shader: str):
    """Family name for a shader key, honouring the corpus legacy aliases."""
    family = family_of(shader)
    if family:
        return family
    return LEGACY_FAMILY_ALIASES.get(shader)


# Corrected section 6.5 layout: independent FLOAT2 UV at 28, bones at 36,
# weights at 40, with position.w fixed to 1.0 and no overlapping elements.
VERTEX_DTYPE = np.dtype({
    "names": ["position", "normal", "uv", "bones", "weights"],
    "formats": [("<f4", (4,)), ("<f4", (3,)), ("<f4", (2,)),
                "<u4", "<u4"],
    "offsets": [0, 16, 28, 36, 40],
    "itemsize": VERTEX_STRIDE,
})
if VERTEX_DTYPE.itemsize != VERTEX_STRIDE:
    raise AssertionError("Model2 native vertex stride must be exactly 44 bytes")

_EQUALITY_ARRAYS = ("V", "UV", "NRM", "gb", "gw", "T", "Tm", "Tg")
_FALLBACK_COLORS = (
    (0.86, 0.42, 0.16, 1.0),
    (0.20, 0.68, 0.82, 1.0),
    (0.72, 0.30, 0.62, 1.0),
    (0.42, 0.74, 0.34, 1.0),
)
TEXTURE_ROLES = ("diffuse", "normal", "specular", "env", "envmask", "lumi")
UV_ROLE_PARAMETERS = {
    "base": "tgDiffuse",
    "specular": "tgSpecular",
    "normal": "tgMixed",
    "lumi": "tgLumiMap",
}


@dataclass(frozen=True)
class UvTransform:
    """One decoded TexGen2 transform and its explicit provenance.

    ``speed_u/speed_v`` are the file's scroll rates (UV per second) and
    ``rotation_speed`` the mode-1 angular rate (radians per second); both are
    multiplied by the animated ``elapsed`` time.  ``scale_u/scale_v`` are
    dimensionless multipliers (1.0 = original size) because the engine's
    ``/2048`` in ``engine-routine`` cancels the fixed-point vertex-UV unit that
    ``bms_reader`` already divides out (bma-material-format.md 1.4.1).
    """

    role: str
    parameter: str
    mode: int | None
    speed_u: float = 0.0
    speed_v: float = 0.0
    scale_u: float = 1.0
    scale_v: float = 1.0
    pivot_u: float = 0.0
    pivot_v: float = 0.0
    rotation_speed: float = 0.0
    animation_values: tuple[float, ...] = ()
    state: str = "identity"  # active | identity | fallback
    animation: str = "not-present"  # mode0-scroll | mode1-rotate | not-present
    source: str = "default"
    warning: str = ""

    @property
    def is_identity(self) -> bool:
        if self.state == "fallback" or self.mode is None:
            return True
        if self.mode == 1:
            return self.rotation_speed == 0.0
        return (self.speed_u == 0.0 and self.speed_v == 0.0
                and self.scale_u == 1.0 and self.scale_v == 1.0)

    def matrix_at(self, elapsed: float = 0.0) -> tuple[float, ...]:
        """Return ``(a, b, tx, c, d, ty)`` for ``u'=u*a+v*b+tx``.

        This is the engine's two-vector layout (the game executable C 2621661-2670):
        ``[+0x10] = (a, b, tx, ty)`` and ``[+0x20] = (c, 0, d, 0)``.
        Mode 0 scrolls by ``speed * elapsed``; mode 1 rotates about the UV
        pivot by ``rotation_speed * elapsed`` radians.
        """
        if self.state == "fallback" or self.mode is None:
            return (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        if self.mode == 0:
            return (self.scale_u, 0.0, self.speed_u * elapsed,
                    0.0, self.scale_v, self.speed_v * elapsed)
        angle = self.rotation_speed * elapsed
        cos_angle, sin_angle = math.cos(angle), math.sin(angle)
        one_minus = 1.0 - cos_angle
        return (cos_angle, -sin_angle,
                self.pivot_u * one_minus + self.pivot_v * sin_angle,
                sin_angle, cos_angle,
                self.pivot_v * one_minus - self.pivot_u * sin_angle)

    def apply(self, u: float, v: float, elapsed: float = 0.0) -> tuple[float, float]:
        if self.state == "fallback":
            return float(u), float(v)
        a, b, tx, c, d, ty = self.matrix_at(elapsed)
        return (float(u) * a + float(v) * b + tx,
                float(u) * c + float(v) * d + ty)

    @property
    def status_text(self) -> str:
        mode = "none" if self.mode is None else str(self.mode)
        return ("state=%s;mode=%s;speed=(%.9g,%.9g);scale=(%.9g,%.9g);"
                "pivot=(%.9g,%.9g);rate=%.9g;animation=%s;source=%s" %
                (self.state, mode, self.speed_u, self.speed_v,
                 self.scale_u, self.scale_v, self.pivot_u, self.pivot_v,
                 self.rotation_speed, self.animation, self.source))


def identity_uv_transform(role: str = "", parameter: str = "",
                          source: str = "default") -> UvTransform:
    """Return a neutral transform for inactive roles or the A/B off control."""
    return UvTransform(role=role, parameter=parameter, mode=None,
                       source=source, state="identity",
                       animation="not-present")


def parse_type5_uv(blob: bytes | None, version: int,
                   role: str = "", parameter: str = "") -> UvTransform:
    """Decode the version-gated type-5 TexGen2 state without modifying it.

    v6 stores the full 80-byte object and the TexGen2 state starts at +48.
    v7/v8 serialize the same state directly: five floats (20 bytes) or all
    eight floats (32 bytes).  The first word is an integer mode, not a float.
    The next four floats are ``speedU, speedV, scaleU, scaleV``: the speeds are
    UV-per-second scroll rates (not static offsets) and the scales are
    dimensionless multipliers (bma-material-format.md 1.4.1).
    """
    try:
        version = int(version)
    except (TypeError, ValueError, OverflowError):
        return UvTransform(role, parameter, None, state="fallback",
                           source="type5", warning="invalid-version")
    if version not in (0x00040006, 0x00040007, 0x00040008):
        return UvTransform(role, parameter, None, state="fallback",
                           source="type5", warning="unsupported-version")
    if version == 0x00040008:
        expected_size, state_offset, source = 32, 0, "type5-v8"
    elif version == 0x00040007:
        expected_size, state_offset, source = 20, 0, "type5-v7"
    else:
        expected_size, state_offset, source = 80, 48, "type5-v6"

    if blob is None:
        return UvTransform(role, parameter, None, state="fallback",
                           source=source, warning="missing-blob")
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        return UvTransform(role, parameter, None, state="fallback",
                           source=source, warning="invalid-blob-type")
    raw = bytes(blob)
    if len(raw) != expected_size:
        return UvTransform(
            role, parameter, None, state="fallback", source=source,
            warning="bad-size:%d!=%d" % (len(raw), expected_size))

    mode = struct.unpack_from("<I", raw, state_offset)[0]
    if mode not in (0, 1):
        return UvTransform(role, parameter, mode, state="fallback",
                           source=source, warning="unknown-mode:%d" % mode)
    speed_u, speed_v, scale_u, scale_v = struct.unpack_from(
        "<4f", raw, state_offset + 4)
    animation_values: tuple[float, ...] = ()
    if expected_size >= state_offset + 32:
        animation_values = struct.unpack_from("<3f", raw, state_offset + 20)
    numeric = (speed_u, speed_v, scale_u, scale_v, *animation_values)
    if not all(math.isfinite(value) for value in numeric):
        return UvTransform(
            role, parameter, mode, state="fallback", source=source,
            warning="non-finite")
    pivot_u, pivot_v, rotation_speed = (
        (animation_values + (0.0, 0.0, 0.0))[:3]
        if mode == 1 else (0.0, 0.0, 0.0))
    if mode == 1:
        state = "identity" if rotation_speed == 0.0 else "active"
        animation = "not-present" if rotation_speed == 0.0 else "mode1-rotate"
    else:
        state = ("identity" if (speed_u, speed_v, scale_u, scale_v)
                 == (0.0, 0.0, 1.0, 1.0) else "active")
        animation = ("mode0-scroll" if (speed_u or speed_v) else "not-present")
    return UvTransform(
        role=role, parameter=parameter, mode=mode,
        speed_u=speed_u, speed_v=speed_v,
        scale_u=scale_u, scale_v=scale_v,
        pivot_u=pivot_u, pivot_v=pivot_v, rotation_speed=rotation_speed,
        animation_values=animation_values, state=state,
        animation=animation,
        source=source)


OPACITY_CURVE_OFFSET = 29      # payload [29:57] = the 7 floats of +0x130..+0x148
OPACITY_CURVE_SIZE = 28


@dataclass(frozen=True)
class OpacityCurve:
    """The engine's 7-float opacity flicker state (``+0x130..+0x148``).

    Fields and formula are the exact ones read from ``engine-routine``
    (C 2621708-2621767, ASM 1346408-1346529); see
    ``bma-material-format.md`` 1.4.1 and ``bma-viewer2.md`` 7.7.
    """

    fade_min: float
    fade_max: float
    fade_jitter: float
    period_min: float
    period_max: float
    elapsed: float
    period_current: float

    def status_text(self) -> str:
        return ("triangle(min=%.9g,max=%.9g,jitter=%.9g,period=(%.9g,%.9g))" %
                (self.fade_min, self.fade_max, self.fade_jitter,
                 self.period_min, self.period_max))


def parse_opacity_curve(params: bytes) -> OpacityCurve | None:
    """Decode payload ``[29:57]``; short or non-finite payloads yield ``None``."""
    if not params or len(params) < OPACITY_CURVE_OFFSET + OPACITY_CURVE_SIZE:
        return None
    values = struct.unpack_from("<7f", params, OPACITY_CURVE_OFFSET)
    if not all(math.isfinite(value) for value in values):
        return None
    return OpacityCurve(*values)


class EngineRandom:
    """MSVC CRT ``rand()`` clone (default seed 1) used by the flicker curve.

    The engine calls the process-wide CRT ``rand()``; ``engine-routine`` divides the
    result by 32767.0 (ASM 1346442/1346515).  Reproducing the LCG keeps the
    viewer deterministic *and* numerically identical to the engine for the same
    dt sequence.
    """

    __slots__ = ("_seed",)

    def __init__(self, seed: int = 1):
        self._seed = int(seed) & 0xFFFFFFFF

    def rand(self) -> int:
        self._seed = (self._seed * 214013 + 2531011) & 0xFFFFFFFF
        return (self._seed >> 16) & 0x7FFF

    def unit(self) -> float:
        return self.rand() / 32767.0


class OpacityFlicker:
    """Stateful ``engine-routine``/``engine-routine`` opacity curve for one material.

    ``opacity`` starts at the file value because the engine only rewrites
    ``+0x12C`` on the first update tick.  ``step(dt, rand01)`` reproduces the
    engine's two ``rand()`` draws (period only on wrap, jitter every tick).
    """

    __slots__ = ("curve", "elapsed", "period_current", "opacity", "warning")

    def __init__(self, curve: OpacityCurve, file_opacity: int):
        self.curve = curve
        self.elapsed = float(curve.elapsed)
        self.period_current = float(curve.period_current)
        self.opacity = int(file_opacity)
        self.warning = ""

    def step(self, dt: float, rand01) -> int:
        """Advance one frame and return the new 0..255 opacity."""
        curve = self.curve
        dt = float(dt)
        if not math.isfinite(dt) or dt < 0.0:
            self.warning = "non-finite-dt"
            return self.opacity
        self.elapsed += dt
        if self.elapsed > self.period_current:
            self.elapsed -= self.period_current
            self.period_current = (curve.period_min
                                   + (curve.period_max - curve.period_min) * rand01())
            if self.period_current > 0.0:
                self.elapsed -= math.floor(self.elapsed / self.period_current) * self.period_current
        span = curve.fade_max - curve.fade_min
        if self.period_current > 0.0 and math.isfinite(self.period_current):
            if 0.5 * self.period_current <= self.elapsed:
                value = (self.period_current - self.elapsed) * span
            else:
                value = self.elapsed * span
            value = curve.fade_min + (value + value) / self.period_current
        else:
            # Engine path: division by a zero/non-finite period produces NaN and
            # engine-routine maps NaN to its upper bound (255).  No guessing.
            value = float("nan")
            self.warning = "non-positive-period"
        # ASM 1346510: the jitter draw happens every frame, even at jitter 0.
        value -= curve.fade_jitter * rand01()
        if math.isnan(value):
            opacity = 255
        else:
            opacity = int(min(max(value * 255.0, 0.0), 255.0))
        self.opacity = opacity
        return opacity


@dataclass(frozen=True)
class MaterialStageMap:
    """Native sampler stages for one material family (spec section 1.9.1)."""

    family: str
    diffuse: int | None = None
    normal: int | None = None
    specular: int | None = None
    env: int | None = None
    envmask: int | None = None
    lumi: int | None = None
    normal_parameter: str = ""
    diffuse_parameter: str = "texDiffuse"
    ps_variant: str = "diffuse"
    approximate: bool = False
    approximation_reason: str = ""

    @property
    def role_stages(self) -> dict[str, int]:
        return {role: int(stage) for role, stage in (
            ("diffuse", self.diffuse),
            ("normal", self.normal),
            ("specular", self.specular),
            ("env", self.env),
            ("envmask", self.envmask),
            ("lumi", self.lumi),
        ) if stage is not None}

    @property
    def shader_key(self) -> tuple[str, tuple[tuple[str, int], ...]]:
        return self.ps_variant, tuple(sorted(self.role_stages.items()))

    @property
    def sampler_map_label(self) -> str:
        return ";".join("%s:s%d" % (role, stage)
                        for role, stage in sorted(self.role_stages.items()))


def _stage_map(family: str, **kwargs) -> MaterialStageMap:
    return MaterialStageMap(family=family, **kwargs)


# This is the single source of truth consumed by parsing, GPU binding, shader
# generation and acceptance.  Stage numbers are per-family, never global.
_FAMILY_STAGE_MAPS = {
    # Character/prop families with M3b1 PS structure.  Normal families use the
    # M3b2b1 tangent-space normal-map PS when a raw VFMT7 frame is available.
    "k_bumpomni": _stage_map("k_bumpomni", diffuse=1, normal=3,
                             normal_parameter="texMixed", ps_variant="normal-map"),
    # BumpSpecular also samples the stage-2 directional cube; BMA has no env
    # parameter, so the loader binds the solid-cube fallback.
    "k_bumpspecular": _stage_map("k_bumpspecular", diffuse=3, normal=1, env=2,
                                 normal_parameter="texMixed", ps_variant="normal-map"),
    "k_diffuseomnibump": _stage_map("k_diffuseomnibump", diffuse=1, normal=0,
                                    normal_parameter="texNormal", ps_variant="normal-map"),
    "k_diffuse": _stage_map("k_diffuse", diffuse=3),
    "k_diffuselumi": _stage_map("k_diffuselumi", diffuse=3, lumi=2,
                                ps_variant="lumi"),
    "k_diffusemasklumi": _stage_map("k_diffusemasklumi", diffuse=3, lumi=2,
                                    ps_variant="lumi-mask"),
    "k_specular": _stage_map("k_specular", diffuse=3, specular=1,
                             ps_variant="specular"),
    "k_specularenv": _stage_map("k_specularenv", diffuse=3, specular=1, env=2,
                                ps_variant="specular-env"),
    "k_specularenvmask": _stage_map("k_specularenvmask", diffuse=3, specular=1,
                                    env=2, envmask=4,
                                    ps_variant="specular-env-mask"),
    "k_specularenvspecmask": _stage_map(
        "k_specularenvspecmask", diffuse=3, specular=1, env=2,
        ps_variant="specular-env"),
    "k_specularenvspecmask_uvanim": _stage_map(
        "k_specularenvspecmask_uvanim", diffuse=3, specular=1, env=2,
        ps_variant="specular-env"),

    # Remaining native families keep their verified albedo stage.  Their
    # terrain/decal/sky/levels-specific passes are outside M3b1, so the diffuse
    # PS is an explicit approximation rather than an unknown-family fallback.
    "k_alphadecal": _stage_map("k_alphadecal", diffuse=1, approximate=True,
                               approximation_reason="decal-pass=not-implemented"),
    "k_alphadecalhf": _stage_map("k_alphadecalhf", diffuse=1, approximate=True,
                                 approximation_reason="decal-pass=not-implemented"),
    "k_landscape": _stage_map("k_landscape", diffuse=0,
                              diffuse_parameter="texLayer0", approximate=True,
                              approximation_reason="terrain-layers=not-implemented"),
    "k_levelsdiffuse": _stage_map("k_levelsdiffuse", diffuse=3, approximate=True,
                                  approximation_reason="levels-remap=not-implemented"),
    "k_levelsspecial": _stage_map("k_levelsspecial", diffuse=3, approximate=True,
                                  approximation_reason="landscape-blend=not-implemented"),
    "k_solid": _stage_map("k_solid", diffuse=0, approximate=True,
                          approximation_reason="solid-terrain-pass=not-implemented"),
    "k_skyarena": _stage_map("k_skyarena", diffuse=0, approximate=True,
                             approximation_reason="sky-shader=not-implemented"),
    "k_skydiffuse": _stage_map("k_skydiffuse", diffuse=0, approximate=True,
                               approximation_reason="sky-shader=not-implemented"),
    "k_texture": _stage_map("k_texture", diffuse=0, approximate=True,
                            approximation_reason="texture-shader=not-implemented"),
    "k_treeleaf": _stage_map("k_treeleaf", diffuse=3, approximate=True,
                             approximation_reason="treeleaf-shader=not-implemented"),
    "k_diffuseclip": _stage_map("k_diffuseclip", diffuse=3, approximate=True,
                                approximation_reason="landscape-blend=not-implemented"),
}


def material_stage_map(family: str) -> MaterialStageMap:
    """Return a fresh immutable stage map; unknown families use diffuse s0."""
    normalized = _family_of(family or "unknown") or family or "unknown"
    known = _FAMILY_STAGE_MAPS.get(normalized)
    if known is not None:
        return known
    return MaterialStageMap(family=normalized, diffuse=0, ps_variant="diffuse",
                            approximate=True,
                            approximation_reason="unknown-family")


def _material_vec4(value, default: Sequence[float]) -> tuple[float, float, float, float]:
    if isinstance(value, (tuple, list)) and len(value) >= 4:
        try:
            result = tuple(float(v) for v in value[:4])
        except (TypeError, ValueError):
            result = tuple(float(v) for v in default)
    else:
        result = tuple(float(v) for v in default)
    if not all(np.isfinite(result)):
        result = tuple(float(v) for v in default)
    return result


def _pack_bone_colors(lanes: np.ndarray) -> np.ndarray:
    """Pack file lane bytes as little-endian A8R8G8B8 D3DCOLOR values.

    File lanes [0,1,2,3] become HLSL components [.z,.y,.x,.w], matching the
    engine shader's lane order.  The numeric value is b0 | b1<<8 | b2<<16 |
    b3<<24, whose memory bytes are exactly the original four slot/weight bytes.
    """
    lanes = np.asarray(lanes, dtype=np.uint32)
    return (lanes[:, 0]
            | (lanes[:, 1] << 8)
            | (lanes[:, 2] << 16)
            | (lanes[:, 3] << 24))


def _raw_vertex_span(path: str, mesh: dict) -> tuple[bytes, int, int] | None:
    """Locate the layer-0 skinned vertex span from structured section labels.

    ``read_bms`` intentionally normalises semantic slot bytes and does not
    expose the source file offset.  GPU streams need the original bytes, so
    this bounded lookup validates ``MeshVerticesSkinned`` count/stride and the
    following ``MeshIndices`` label.  It never guesses an offset from a texture
    token or scans arbitrary vertex-sized windows.
    """
    nvert = int(len(mesh["verts"]))
    if not mesh["is_bma"] or nvert == 0:
        return None
    vfmt = int(mesh["groups"][0][0]) if mesh["groups"] else 0
    sizes = {1: VFMT1_SIZE, 3: VFMT3_SIZE, 5: VFMT5_SIZE, 7: VFMT7_SIZE}
    if vfmt not in sizes:
        raise ValueError("unsupported raw vertex format: %d" % vfmt)
    if vfmt not in (3, 7):
        return None

    data = Path(path).read_bytes()
    marker = struct.pack("<I", LABEL_MESH_VERTICES_SKINNED)
    index_marker = struct.pack("<I", LABEL_MESH_INDICES)
    fmt_size = sizes[vfmt]
    span = int(mesh["layers"]) * nvert * fmt_size
    candidates: list[int] = []
    search = 0
    while True:
        offset = data.find(marker, search)
        if offset < 0:
            break
        count_offset = offset + 4
        if count_offset + 4 <= len(data):
            count = struct.unpack_from("<I", data, count_offset)[0]
            start = count_offset + 4
            end = start + span
            if (count == nvert and end + 4 <= len(data)
                    and data[end:end + 4] == index_marker):
                candidates.append(start)
        search = offset + 1
    if len(candidates) != 1:
        raise ValueError(
            "raw vertex span lookup expected one MeshVerticesSkinned array, "
            "found %d" % len(candidates))
    return data, candidates[0], fmt_size


def _raw_vertex_slot_bytes(path: str, mesh: dict,
                           span: tuple[bytes, int, int] | None = None) -> np.ndarray:
    """Recover original slot bytes, including 0x54/0xFF zero-weight padding."""
    nvert = int(len(mesh["verts"]))
    located = _raw_vertex_span(path, mesh) if span is None else span
    if located is None:
        return np.zeros((nvert, 4), dtype=np.uint8)
    data, start, fmt_size = located
    vfmt = int(mesh["groups"][0][0])
    slot_offset = 16 if vfmt == 3 else 24
    slots = np.zeros((nvert, 4), dtype=np.uint8)
    for vi in range(nvert):
        offset = start + vi * fmt_size + slot_offset
        slots[vi] = np.frombuffer(data, dtype=np.uint8, count=4, offset=offset)
    return slots


def _pack_normal_color(vector: Sequence[float]) -> int:
    """Pack XYZ as the file's little-endian A8R8G8B8 D3DCOLOR dword."""
    values = np.asarray(vector, dtype=np.float64)
    if values.shape != (3,) or not np.isfinite(values).all():
        raise ValueError("packed normal requires three finite components")
    bytes_xyz = np.clip(np.rint((values + 1.0) * 127.5), 0, 255).astype(np.uint8)
    return (int(bytes_xyz[2]) | (int(bytes_xyz[1]) << 8)
            | (int(bytes_xyz[0]) << 16) | 0xFF000000)


def _default_tangent_bytes(nvert: int) -> bytes:
    """Return an explicit T=+X, B=+Y frame in the file's s/t dword order.

    KB's measured VFMT7 convention is ``s = dP/dv`` and ``t = dP/du`` while
    normal-map Y follows D3D's downward V, hence the shader uses ``T = t`` and
    ``B = -s``.  The default frame therefore stores ``s = -Y``, ``t = +X``.
    """
    s = _pack_normal_color((0.0, -1.0, 0.0))
    t = _pack_normal_color((1.0, 0.0, 0.0))
    return np.tile(np.array((s, t), dtype="<u4"), (int(nvert), 1)).tobytes()


def _raw_vfmt7_tangent_bytes(mesh: dict,
                             span: tuple[bytes, int, int]) -> bytes:
    """Copy the two original VFMT7 s/t dwords per vertex without decoding."""
    nvert = int(len(mesh["verts"]))
    data, start, fmt_size = span
    if fmt_size != VFMT7_SIZE:
        raise ValueError("raw tangent stream requires VFMT7")
    stream = np.empty((nvert, TANGENT_STRIDE), dtype=np.uint8)
    for vi in range(nvert):
        offset = start + vi * fmt_size + 12
        stream[vi] = np.frombuffer(data, dtype=np.uint8, count=8, offset=offset)
    return stream.tobytes()


def solid_dds_bytes(color: Sequence[float], size: int = 1) -> bytes:
    """Create a tiny uncompressed A8R8G8B8 DDS for visible missing-map fallback.

    This is texture *generation*, not DDS decoding.  The generated bytes still
    enter the GPU through the same D3DX InMemoryEx path as real textures.
    """
    size = int(size)
    if size <= 0:
        raise ValueError("solid DDS size must be positive")
    if len(color) not in (3, 4):
        raise ValueError("color must be RGB or RGBA")
    rgba = [float(color[0]), float(color[1]), float(color[2]),
            float(color[3]) if len(color) == 4 else 1.0]
    rgba = [0.0 if not np.isfinite(v) else min(1.0, max(0.0, v)) for v in rgba]
    r, g, b, a = (int(round(v * 255.0)) for v in rgba)
    pixel = bytes((b, g, r, a))
    header = struct.pack(
        "<31I",
        124, 0x0000100F, size, size, 0, size * 4, 0,
        *([0] * 11),
        32, 0x41, 0, 32,
        0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000,
        0x1000, 0, 0, 0, 0)
    return b"DDS " + header + pixel * (size * size)


def solid_cube_dds_bytes(color: Sequence[float], size: int = 1) -> bytes:
    """Create a six-face A8R8G8B8 cubemap DDS for a missing environment map."""
    size = int(size)
    if size <= 0:
        raise ValueError("solid cube DDS size must be positive")
    if len(color) not in (3, 4):
        raise ValueError("color must be RGB or RGBA")
    rgba = [float(color[0]), float(color[1]), float(color[2]),
            float(color[3]) if len(color) == 4 else 1.0]
    rgba = [0.0 if not np.isfinite(v) else min(1.0, max(0.0, v)) for v in rgba]
    r, g, b, a = (int(round(v * 255.0)) for v in rgba)
    pixel = bytes((b, g, r, a))
    # DDSD_CUBEMAP plus DDSCAPS_TEXTURE|COMPLEX|CUBEMAP and all six faces.
    header = struct.pack(
        "<31I",
        124, 0x0000100F, size, size, 0, size * 4, 0,
        *([0] * 11),
        32, 0x41, 0, 32,
        0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000,
        0x00003208, 0x0000FE00, 0, 0, 0)
    return b"DDS " + header + pixel * (size * size * 6)


@dataclass
class MaterialTextureSet:
    """COM handles and resolved paths for one material's active texture roles."""

    handles: dict[str, object | None]
    paths: dict[str, Path | None]


class Model2:
    """BMA/BMS semantics plus byte-exact native vertex/index streams."""

    def __init__(self, path, texture_resolver=None):
        self._src = os.path.abspath(os.fspath(path))
        self.path = Path(self._src)
        self.texture_resolver = texture_resolver
        mesh = read_bms(self._src)
        self.mesh = mesh
        self.is_bma = bool(mesh["is_bma"])
        self.version = int(mesh["version"])
        self.flags = int(mesh["flags"])
        self.adaptive = bool(mesh["adaptive"])
        self.layers = int(mesh["layers"])
        self.mainscale = float(mesh["mainscale"])
        self.vfmt = int(mesh["groups"][0][0]) if mesh["groups"] else 0
        self.tangent_status = (
            "raw-vfmt7" if self.is_bma and self.vfmt == 7 else "default")

        skel = mesh["skeleton"] if self.is_bma else []
        self.nbone = len(skel)
        self.bone_names = [bone[0] for bone in skel]
        self.parents = np.array([bone[1] for bone in skel], dtype=np.int32)
        if self.nbone:
            self.binds = np.array([bone[7] for bone in skel],
                                  dtype=np.float64).reshape(self.nbone, 4, 4)
            self.joints = np.linalg.inv(self.binds)[:, 3, :3].astype(np.float64)
        else:
            self.binds = np.zeros((0, 4, 4), dtype=np.float64)
            self.joints = np.zeros((0, 3), dtype=np.float64)

        verts = mesh["verts"]
        self.nvert = len(verts)
        self.V = np.array([v["pos"] for v in verts], dtype=np.float64)
        self.UV = np.array([v["uv"] for v in verts], dtype=np.float64)
        self.NRM = np.array([v["normal"] for v in verts], dtype=np.float64)
        bones_arr = np.array([v["bones"] for v in verts], dtype=np.int32)
        if self.nvert and bones_arr.size == 0:
            bones_arr = np.zeros((self.nvert, 4), dtype=np.int32)
        weights_u32 = np.array([v["weights"] for v in verts], dtype=np.uint32)
        self.normalized_slot_bones = bones_arr.astype(np.uint8)
        raw_span = _raw_vertex_span(self._src, mesh)
        self.slot_bones = _raw_vertex_slot_bytes(self._src, mesh, raw_span)
        self._tangent_stream = (
            _raw_vfmt7_tangent_bytes(mesh, raw_span)
            if self.tangent_status == "raw-vfmt7" and raw_span is not None
            else _default_tangent_bytes(self.nvert))
        if len(self._tangent_stream) != self.nvert * TANGENT_STRIDE:
            raise AssertionError("tangent stream must contain exactly 8 bytes per vertex")
        self.weight_bytes = np.empty((self.nvert, 4), dtype=np.uint8)
        for lane in range(4):
            self.weight_bytes[:, lane] = ((weights_u32 >> (8 * lane)) & 0xFF).astype(
                np.uint8)

        self.groups = mesh["groups"]
        self.ngroups = len(self.groups)
        self.indices = np.asarray(mesh["indices"], dtype=np.uint16)
        self.vert_to_group = np.asarray(
            build_vert_to_group(mesh["indices"], self.groups, self.nvert),
            dtype=np.int32)

        # Resolve group-local palette slots to global bones exactly like Model.
        self.gb = np.full((self.nvert, 4), -1, dtype=np.int32)
        self.gw = np.zeros((self.nvert, 4), dtype=np.int32)
        if self.is_bma and self.nbone:
            if not self.groups:
                # build_vert_to_group() returns zeros when there are no
                # groups, so remaps[0] used to surface as a bare IndexError.
                raise ValueError(
                    "BMA has %d bones but no groups; group-local palette "
                    "slots cannot be resolved" % self.nbone)
            remaps = [group[6] for group in self.groups]
            for vi in range(self.nvert):
                remap = remaps[int(self.vert_to_group[vi])]
                nr = len(remap)
                for lane in range(4):
                    slot = int(bones_arr[vi, lane])
                    if slot < 0 or slot >= nr:
                        continue
                    global_bone = int(remap[slot])
                    if global_bone == 255 or global_bone >= self.nbone:
                        continue
                    weight = int((weights_u32[vi] >> (8 * lane)) & 0xFF)
                    if weight <= 0:
                        continue
                    self.gb[vi, lane] = global_bone
                    self.gw[vi, lane] = weight

        max_weight = self.gw.max(axis=1)
        self.dom = np.full(self.nvert, -1, dtype=np.int32)
        weighted = max_weight > 0
        best_lane = self.gw.argmax(axis=1)
        self.dom[weighted] = self.gb[weighted, best_lane[weighted]]

        tri_by_vert: list[list[int]] = [[] for _ in range(self.nvert)]
        tri_list: list[tuple[int, int, int]] = []
        tri_group: list[int] = []
        for gi, group in enumerate(self.groups):
            start, count = int(group[2]), int(group[3])
            actual = count - (count % 3)
            for j in range(start, start + actual, 3):
                a, b, c = (int(self.indices[j]),
                           int(self.indices[j + 1]),
                           int(self.indices[j + 2]))
                tri_list.append((a, b, c))
                tri_group.append(gi)
                row = len(tri_list) - 1
                tri_by_vert[a].append(row)
                tri_by_vert[b].append(row)
                tri_by_vert[c].append(row)
        self.T = np.array(tri_list, dtype=np.int32)
        self.Tg = np.array(tri_group, dtype=np.int32)
        self.ntris = self.T.shape[0]
        self.Tm = np.array([self.groups[int(g)][1] for g in self.Tg],
                           dtype=np.int32)

        self.influenced = np.zeros(self.nbone, dtype=np.int64)
        self.dominant = np.zeros(self.nbone, dtype=np.int64)
        self.tri_inf = np.zeros((self.ntris, self.nbone), dtype=bool)
        for vi in range(self.nvert):
            affected = {int(self.gb[vi, lane]) for lane in range(4)
                        if int(self.gb[vi, lane]) >= 0}
            if not affected:
                continue
            affected_list = list(affected)
            for tri in tri_by_vert[vi]:
                self.tri_inf[tri, affected_list] = True
            for bone in affected_list:
                self.influenced[bone] += 1
            dominant = int(self.dom[vi])
            if dominant >= 0:
                self.dominant[dominant] += 1

        self._material_raw = mesh.get("material_data_raw") or b""
        self._mesh_tex_names = list(mesh["tex_names"])
        self._parse_materials()

    def _parse_materials(self) -> None:
        blocks = _walk_mat_blocks_v2(self._material_raw, self.version)
        v5_records = None
        if not blocks and self.version <= 0x40005 and self._material_raw:
            # v5 fixed structure (bms-format.md "v5 Fixed-Structure Material
            # Format", engine-routine).  Without this the 9 shipped v5 models parse
            # to 0 materials and every group material id indexes out of range.
            try:
                v5_records = _parse_v5_material_records(self._material_raw)
            except Exception:
                v5_records = None
        if v5_records:
            self.material_parser = "v5-fixed"
            count = len(v5_records)
            self._v5_materials = [_v5_material_semantics(record)
                                  for record in v5_records]
            self.tex_names = [info["diffuse"] for info in self._v5_materials]
            self.shaders = [info["family"] for info in self._v5_materials]
            self.shader_families = [info["family"] for info in self._v5_materials]
            self.c_lums = [(0.0, 0.0, 0.0)] * count
            self.c_diffs = [(1.0, 1.0, 1.0)] * count
            self.c_specs = [(0.0, 0.0, 0.0)] * count
            self.c_envs = [C_ENV_FALLBACK] * count
            self.c_tints = [(1.0, 1.0, 1.0)] * count
            self.c_spec_alphas = [1.0] * count
            self.c_env_alphas = [1.0] * count
            self.tex_spec_names = [info["specular"] for info in self._v5_materials]
            self.tex_env_names = [info["env"] for info in self._v5_materials]
            self.tex_lumi_names = [""] * count
            self.materials = [{
                "index": index,
                "shader": info["family"],
                "family": info["family"],
                "params": b"",
                "entries": {},
                "alpharef": info["alpharef"],
                "blend": info["blend"],
                "flags": info["flags"],
                "opacity": info["opacity"],
                "opacity_curve": None,
                # Positional fields stay available raw; the semantics used for
                # rendering are the ones in bma-viewer2.md 5.1.2.  The two
                # colour groups are kept raw because no consumer was read.
                "v5_strings": tuple(info["strings"]),
                "v5_fields": tuple(info["fields"]),
                "v5_class": info["engine_class"],
                "v5_note": info["note"],
                "v5_colour1": info["colour1"],
                "v5_colour2": info["colour2"],
            } for index, info in enumerate(self._v5_materials)]

            # Texture roles come straight from the engine's four presence
            # tests (engine-routine); only the class's own samplers are bound.
            self.texture_roles = []
            self.texture_role_keys = []
            self.disabled_texture_roles = []
            for info in self._v5_materials:
                roles = {role: "" for role in TEXTURE_ROLES}
                keys = {role: "" for role in TEXTURE_ROLES}
                roles["diffuse"] = info["diffuse"]
                keys["diffuse"] = "texDiffuse"
                engine_class = info["engine_class"]
                if engine_class in ("FXMaterial_Specular_c",
                                    "FXMaterial_SpecularEnv_c",
                                    "FXMaterial_SpecularEnvmask_c",
                                    "FXMaterial_BumpSpecular_c",
                                    "FXMaterial_BumpSpecularEnvbump_c",
                                    "FXMaterial_BumpSpecularEnvmask_c"):
                    roles["specular"] = info["specular"]
                    keys["specular"] = "texSpecular"
                if engine_class in ("FXMaterial_SpecularEnv_c",
                                    "FXMaterial_SpecularEnvmask_c",
                                    "FXMaterial_DiffuseEnv_c",
                                    "FXMaterial_DiffuseEnvmask_c",
                                    "FXMaterial_BumpSpecularEnvbump_c",
                                    "FXMaterial_BumpSpecularEnvmask_c"):
                    roles["env"] = info["env"]
                    keys["env"] = "texEnv"
                if engine_class in ("FXMaterial_DiffuseEnvmask_c",
                                    "FXMaterial_SpecularEnvmask_c",
                                    "FXMaterial_BumpSpecularEnvmask_c"):
                    roles["envmask"] = info["envmask"]
                    keys["envmask"] = "texEnvmask"
                if engine_class in ("FXMaterial_BumpSpecular_c",
                                    "FXMaterial_BumpSpecularEnvbump_c",
                                    "FXMaterial_BumpSpecularEnvmask_c"):
                    roles["normal"] = info["normal"]
                    keys["normal"] = "texBump"
                self.texture_roles.append(roles)
                self.texture_role_keys.append(keys)
                self.disabled_texture_roles.append({})
            self.tex_normal_names = [info["normal"] for info in self._v5_materials]
            self.tex_envmask_names = [info["envmask"] for info in self._v5_materials]
            self.tex_bump_names = [""] * count
        elif blocks:
            self.material_parser = "versioned-blocks"
            self.materials = []
            for i, block in enumerate(blocks):
                entries = block["entries"]
                params = block["params"]
                alpharef = struct.unpack_from("<I", params, 1)[0] if len(params) >= 5 else 128
                blend = struct.unpack_from("<I", params, 5)[0] if len(params) >= 9 else 0
                flags = struct.unpack_from("<I", params, 13)[0] if len(params) >= 17 else 0
                opacity = struct.unpack_from("<I", params, 25)[0] if len(params) >= 29 else 255
                self.materials.append({
                    "index": i,
                    "shader": block["shader"],
                    "family": _family_of(block["shader"]) or block["shader"],
                    "params": params,
                    "entries": entries,
                    "alpharef": int(alpharef),
                    "blend": int(blend),
                    "flags": int(flags),
                    "opacity": int(opacity),
                    # +0x130..+0x148 flicker curve (bma-material-format.md 1.4.1).
                    "opacity_curve": parse_opacity_curve(params),
                })
            self.shaders = [block["shader"] for block in blocks]
            self.shader_families = [_family_of(shader) or shader for shader in self.shaders]
            spec_fams = {"k_specular", "k_specularenv", "k_specularenvmask",
                         "k_specularenvspecmask", "k_specularenvspecmask_uvanim"}
            env_fams = {"k_specularenv", "k_specularenvmask",
                        "k_specularenvspecmask", "k_specularenvspecmask_uvanim"}
            lumi_fams = {"k_diffuselumi", "k_diffusemasklumi"}
            bump_fams = {"k_bumpomni", "k_bumpspecular"}

            def diffuse_name(i: int, block) -> str:
                entries = block["entries"]
                for key in ("texDiffuse", "texLayer0"):
                    value = entries.get(key)
                    if isinstance(value, str) and value.strip():
                        return value
                return self._mesh_tex_names[i] if i < len(self._mesh_tex_names) else ""

            self.tex_names = [diffuse_name(i, block) for i, block in enumerate(blocks)]
            self.tex_spec_names = [
                block["entries"].get("texSpecular", "")
                if self.shader_families[i] in spec_fams else ""
                for i, block in enumerate(blocks)]
            self.tex_env_names = [
                block["entries"].get("texEnv", "")
                if self.shader_families[i] in env_fams else ""
                for i, block in enumerate(blocks)]
            self.tex_lumi_names = [
                block["entries"].get("texLumiMap", "")
                if self.shader_families[i] in lumi_fams else ""
                for i, block in enumerate(blocks)]

            roles: list[dict[str, str]] = []
            role_keys: list[dict[str, str]] = []
            disabled_roles: list[dict[str, str]] = []
            for i, block in enumerate(blocks):
                family = self.shader_families[i]
                entries = block["entries"]
                stage = material_stage_map(family)
                material_roles = {role: "" for role in TEXTURE_ROLES}
                material_keys = {role: "" for role in TEXTURE_ROLES}
                material_roles["diffuse"] = self.tex_names[i]
                diffuse_key = stage.diffuse_parameter
                if not entries.get(diffuse_key) and entries.get("texLayer0"):
                    diffuse_key = "texLayer0"
                material_keys["diffuse"] = (
                    diffuse_key if entries.get(diffuse_key) else "")
                if stage.normal is not None:
                    key = stage.normal_parameter
                    material_roles["normal"] = entries.get(key, "")
                    material_keys["normal"] = key
                if stage.specular is not None:
                    material_roles["specular"] = entries.get("texSpecular", "")
                    material_keys["specular"] = "texSpecular"
                if stage.env is not None:
                    material_roles["env"] = entries.get("texEnv", "")
                    material_keys["env"] = "texEnv"
                if stage.envmask is not None:
                    material_roles["envmask"] = entries.get("texEnvmask", "")
                    material_keys["envmask"] = "texEnvmask"
                if stage.lumi is not None:
                    material_roles["lumi"] = entries.get("texLumiMap", "")
                    material_keys["lumi"] = "texLumiMap"
                roles.append(material_roles)
                role_keys.append(material_keys)
                disabled = {}
                if family in bump_fams:
                    # Declared in the file/template but state=2 and unbound on
                    # the ps_2_0 path (bma-material-format section 1.9.1).
                    disabled["texBump"] = entries.get("texBump", "")
                    disabled["texSpecular"] = entries.get("texSpecular", "")
                disabled_roles.append(disabled)
            self.texture_roles = roles
            self.texture_role_keys = role_keys
            self.disabled_texture_roles = disabled_roles
            self.tex_normal_names = [item["normal"] for item in roles]
            self.tex_envmask_names = [item["envmask"] for item in roles]
            self.tex_bump_names = [item.get("texBump", "") for item in disabled_roles]
            self.c_lums = [(_vec3(block["entries"].get("cLuminosity")) or (0.0, 0.0, 0.0))
                           for block in blocks]
            self.c_diffs = [(_vec3(block["entries"].get("cDiffuse")) or (1.0, 1.0, 1.0))
                            for block in blocks]
            self.c_specs = [(_vec3(block["entries"].get("cSpecular")) or (0.0, 0.0, 0.0))
                            for block in blocks]
            self.c_envs = [(_vec3(block["entries"].get("cEnv")) or C_ENV_FALLBACK)
                           for block in blocks]
            self.c_tints = [(_vec3(block["entries"].get("cColor")) or (1.0, 1.0, 1.0))
                            for block in blocks]
            self.c_spec_alphas = [
                _material_vec4(block["entries"].get("cSpecular"),
                               (0.0, 0.0, 0.0, 1.0))[3]
                for block in blocks]
            self.c_env_alphas = [
                _material_vec4(block["entries"].get("cEnv"),
                               (1.0, 1.0, 1.0, 1.0))[3]
                for block in blocks]
        else:
            # Legacy fixed/v5 material fallback: preserve Model's field values.
            self.material_parser = "legacy-scan"
            self.tex_names = _parse_mat_strs(self._material_raw, b"texDiffuse") or self._mesh_tex_names
            self.shaders = [token.decode("ascii", "ignore")
                            for token in re.findall(
                                rb"k_[A-Za-z0-9_]+", self._material_raw)]
            self.shader_families = [_family_of(shader) or shader for shader in self.shaders]
            self.c_lums = _parse_mat_vec3(self._material_raw, b"cLuminosity")
            self.c_diffs = _parse_mat_vec3(self._material_raw, b"cDiffuse")
            self.c_specs = _parse_mat_vec3(self._material_raw, b"cSpecular")
            self.c_envs = _parse_mat_vec3(self._material_raw, b"cEnv")
            self.c_tints = (_parse_mat_vec3(self._material_raw, b"cColor")
                            or [(1.0, 1.0, 1.0)])
            self.tex_spec_names = _parse_mat_strs(self._material_raw, b"texSpecular")
            self.tex_env_names = _parse_mat_strs(self._material_raw, b"texEnv")
            self.tex_lumi_names = _parse_mat_strs(self._material_raw, b"texLumiMap")
            self.materials = [{
                "index": i,
                "shader": self.shaders[i] if i < len(self.shaders) else "unknown",
                "family": (self.shader_families[i]
                           if i < len(self.shader_families) else "unknown"),
                "params": b"",
                "entries": {},
                "alpharef": 128,
                "blend": 0,
                "flags": 0,
                "opacity": 255,
                "opacity_curve": None,
            } for i in range(max(len(self.tex_names), len(self.shaders)))]

        count = len(self.materials)
        if not hasattr(self, "texture_roles"):
            self.texture_roles = []
            self.texture_role_keys = []
            for i in range(count):
                roles = {role: "" for role in TEXTURE_ROLES}
                keys = {role: "" for role in TEXTURE_ROLES}
                roles["diffuse"] = self.tex_names[i] if i < len(self.tex_names) else ""
                roles["specular"] = (self.tex_spec_names[i]
                                     if i < len(self.tex_spec_names) else "")
                roles["env"] = self.tex_env_names[i] if i < len(self.tex_env_names) else ""
                roles["lumi"] = self.tex_lumi_names[i] if i < len(self.tex_lumi_names) else ""
                keys["diffuse"] = "texDiffuse"
                if roles["specular"]:
                    keys["specular"] = "texSpecular"
                if roles["env"]:
                    keys["env"] = "texEnv"
                if roles["lumi"]:
                    keys["lumi"] = "texLumiMap"
                self.texture_roles.append(roles)
                self.texture_role_keys.append(keys)
            self.tex_normal_names = [""] * count
            self.tex_envmask_names = [""] * count
            self.tex_bump_names = [""] * count
            self.disabled_texture_roles = [{} for _ in range(count)]
            self.c_spec_alphas = [1.0] * count
            self.c_env_alphas = [1.0] * count

        # Type-5 values stay byte-exact in ``materials[*]["entries"]``.  This
        # derived table is read-only and follows the file version gate.
        self.uv_transforms: list[dict[str, UvTransform]] = []
        self.uv_warnings: list[str] = []
        for index, material in enumerate(self.materials):
            entries = material.get("entries", {})
            stage = self.material_stage_map(index)
            transforms = {
                role: parse_type5_uv(entries.get(parameter), self.version,
                                     role, parameter)
                for role, parameter in UV_ROLE_PARAMETERS.items()
            }
            self.uv_transforms.append(transforms)
            relevant = ["base"]
            if stage.specular is not None:
                relevant.append("specular")
            if stage.normal is not None:
                relevant.append("normal")
            if stage.lumi is not None:
                relevant.append("lumi")
            for role in relevant:
                transform = transforms[role]
                if transform.warning:
                    self.uv_warnings.append(
                        "material=%d;role=%s;parameter=%s;warning=%s" %
                        (index, role, transform.parameter, transform.warning))

        self.tex_name = self.tex_names[0] if self.tex_names else ""
        self.two_sided = np.array([bool(material["flags"] & 1)
                                   for material in self.materials], dtype=bool)
        self.writes_depth = np.array([not bool(material["flags"] & 4)
                                      for material in self.materials], dtype=bool)
        self.blend_modes = np.array([material["blend"]
                                     for material in self.materials], dtype=np.int32)
        self.alpha_refs = np.array([material["alpharef"]
                                    for material in self.materials], dtype=np.int32)

    def resolve_texture(self, name: str) -> Path | None:
        """Resolve a material texture without decoding it or traversing game trees."""
        name = (name or "").strip("\x00 ").strip()
        if not name:
            return None
        cleaned = Path(name.replace("\\", "/"))
        candidates = []
        if cleaned.is_absolute():
            candidates.append(cleaned)
        else:
            candidates.extend((
                self.path.parent / cleaned,
                self.path.parent / cleaned.name,
                _REPO_ROOT / "textures" / cleaned,
                _REPO_ROOT / "textures" / cleaned.name,
                _REPO_ROOT / cleaned,
                _REPO_ROOT / cleaned.name,
            ))
        seen: set[str] = set()
        for candidate in candidates:
            key = os.path.normcase(os.path.abspath(os.fspath(candidate)))
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                return candidate
        # v5 records store the legacy TGA name (bms-format.md v5 fixed structure,
        # S2), but the shipped corpus and the game store DDS (`*.vmpd` inside
        # `.kfs`).  Retry the same stem as .dds instead of dropping the texture.
        if cleaned.suffix.lower() == ".tga":
            for candidate in candidates:
                if candidate.suffix.lower() != ".tga":
                    continue
                alias = candidate.with_suffix(".dds")
                key = os.path.normcase(os.path.abspath(os.fspath(alias)))
                if key in seen:
                    continue
                seen.add(key)
                if alias.is_file():
                    return alias
        return None

    def resolve_texture_source(self, name: str):
        """Resolve a texture to a readable source (local file or game archive).

        `local` keeps the old `resolve_texture()` behaviour and wraps the path;
        `game` delegates to `GameTextureResolver` (spec §5.1.4).  Returning an
        object with `read_bytes()` lets the renderer load ZIP members without
        pretending they are files on disk.
        """
        cleaned = (name or "").strip("\x00 ").strip()
        if not cleaned:
            return None
        if self.texture_resolver is not None:
            return self.texture_resolver.resolve(cleaned)
        path = self.resolve_texture(cleaned)
        if path is None:
            return None
        from game_lookup import TextureSource
        return TextureSource("file", path, label=str(path))

    def material_tint(self, material_index: int) -> tuple[float, float, float]:
        if not self.materials:
            return (1.0, 1.0, 1.0)
        index = int(material_index)
        if not 0 <= index < len(self.materials):
            return (1.0, 1.0, 1.0)
        # The shipped uploader case 0 writes VS c27 = cDiffuse*colorA
        # (colorA=(1,1,1)); the lumi D term is (N.L)*cDiffuse, and the c1
        # uploader case 0 builds c1 with cDiffuse*colorB.  cDiffuse is part of
        # the lumi tint for both families (previously forced to 1 by mistake).
        diffuse = (self.c_diffs[index]
                   if index < len(self.c_diffs) else (1.0, 1.0, 1.0))
        tint = self.c_tints[index] if index < len(self.c_tints) else (1.0, 1.0, 1.0)
        return tuple(float(np.clip(diffuse[i] * tint[i], 0.0, 1.0)) for i in range(3))

    def fallback_color(self, material_index: int) -> tuple[float, float, float, float]:
        tint = self.material_tint(material_index)
        # White/black/gray fallbacks look like a silently untextured model.  Use
        # a diagnostic material hue unless the file already supplies a colour.
        if sum(tint) < 0.15 or max(tint) - min(tint) < 0.08:
            return _FALLBACK_COLORS[int(material_index) % len(_FALLBACK_COLORS)]
        return (tint[0], tint[1], tint[2], 1.0)

    def material_stage_map(self, material_index: int) -> MaterialStageMap:
        index = int(material_index)
        if not 0 <= index < len(self.materials):
            raise IndexError("material index out of range: %d" % index)
        return material_stage_map(self.materials[index]["family"])

    def material_ps_variant(self, material_index: int) -> str:
        return self.material_stage_map(material_index).ps_variant

    def material_uv_transform(self, material_index: int, role: str) -> UvTransform:
        """Return one role's immutable TexGen2 transform (base/specular/normal/lumi)."""
        index = int(material_index)
        if not 0 <= index < len(self.uv_transforms):
            raise IndexError("material index out of range: %d" % index)
        try:
            return self.uv_transforms[index][role]
        except KeyError as exc:
            raise ValueError("unknown UV role: %s" % role) from exc

    def material_uv_state(self, material_index: int) -> str:
        """Aggregate the roles used by this material family for status output."""
        index = int(material_index)
        stage = self.material_stage_map(index)
        roles = ["base"]
        if stage.specular is not None:
            roles.append("specular")
        if stage.normal is not None:
            roles.append("normal")
        if stage.lumi is not None:
            roles.append("lumi")
        states = {self.material_uv_transform(index, role).state for role in roles}
        if "fallback" in states:
            return "fallback"
        return "active" if "active" in states else "identity"

    def material_uv_animation(self, material_index: int) -> str:
        """Return the effective TexGen2 animation kind for this material.

        ``+0x20`` bit5 is the engine's update gate (the game executable engine-routine): when it
        is clear the transform is still parsed, but ``elapsed`` never advances,
        so the material reports ``not-present`` rather than a scroll/rotation.
        """
        index = int(material_index)
        if not int(self.materials[index]["flags"]) & 0x20:
            return "not-present"
        stage = self.material_stage_map(index)
        roles = ["base"]
        if stage.specular is not None:
            roles.append("specular")
        if stage.normal is not None:
            roles.append("normal")
        if stage.lumi is not None:
            roles.append("lumi")
        kinds = {self.material_uv_transform(index, role).animation
                 for role in roles}
        for kind in ("mode1-rotate", "mode0-scroll"):
            if kind in kinds:
                return kind
        return "not-present"

    def material_uv_elapsed(self, material_index: int, uv_time: float) -> float:
        """Engine gate: only ``+0x20`` bit5 advances the TexGen2 ``elapsed``."""
        index = int(material_index)
        flags = int(self.materials[index]["flags"])
        return float(uv_time) if flags & 0x20 else 0.0

    @property
    def has_uv_animation(self) -> bool:
        """True when any material both enables bit5 and carries an animation."""
        for index, material in enumerate(self.materials):
            if not int(material["flags"]) & 0x20:
                continue
            if any(transform.animation != "not-present"
                   for transform in self.uv_transforms[index].values()):
                return True
        return False

    def material_opacity_curve(self, material_index: int) -> OpacityCurve | None:
        """The file's ``+0x130..+0x148`` curve, or ``None`` when absent."""
        index = int(material_index)
        if not 0 <= index < len(self.materials):
            raise IndexError("material index out of range: %d" % index)
        return self.materials[index].get("opacity_curve")

    def material_opacity_animation(self, material_index: int) -> bool:
        """Engine gate ``+0x20`` bit10: the curve rewrites opacity every frame.

        ``engine-routine`` C 2643610-2643628 only calls ``engine-routine`` when
        ``flags & 0x400`` is set, so a declared-but-ungated curve is
        ``not-present`` rather than an invented animation.
        """
        index = int(material_index)
        if not 0 <= index < len(self.materials):
            raise IndexError("material index out of range: %d" % index)
        material = self.materials[index]
        if not int(material["flags"]) & 0x400:
            return False
        return material.get("opacity_curve") is not None

    @property
    def has_opacity_animation(self) -> bool:
        """True when any material enables bit10 with a complete curve."""
        return any(self.material_opacity_animation(index)
                   for index in range(len(self.materials)))

    @property
    def has_time_varying_materials(self) -> bool:
        """True when the viewer must advance the shared animation clock."""
        return self.has_uv_animation or self.has_opacity_animation

    def opacity_flickers(self) -> dict[int, "OpacityFlicker"]:
        """Fresh per-material flicker state seeded from the file (t=0 static)."""
        return {index: OpacityFlicker(material["opacity_curve"],
                                      int(material["opacity"]))
                for index, material in enumerate(self.materials)
                if self.material_opacity_animation(index)}

    def material_render_state(self, material_index: int,
                              alpha_test_override: bool = False,
                              opacity: int | None = None):
        """Resolve this material's payload through the shared M3b2a table.

        ``opacity`` overrides the file value with the current bit10 flicker
        value (``engine-routine`` overwrites ``+0x12C`` every tick).  The render
        state and the PS alpha must use the same value, or a gated material can
        promote blend 0->3 while still writing the file opacity.
        """
        index = int(material_index)
        if not 0 <= index < len(self.materials):
            raise IndexError("material index out of range: %d" % index)
        material = self.materials[index]
        return _material_render_state(
            material["flags"], material["blend"], material["alpharef"],
            opacity=material["opacity"] if opacity is None else opacity,
            alpha_test_override=alpha_test_override)

    def vertex_bytes(self) -> bytes:
        """Pack decoded V/NRM/UV plus byte-exact bones/weights at stride 44."""
        vertices = np.zeros(self.nvert, dtype=VERTEX_DTYPE)
        vertices["position"][:, :3] = self.V.astype(np.float32)
        vertices["position"][:, 3] = 1.0
        vertices["normal"] = self.NRM.astype(np.float32)
        vertices["uv"] = self.UV.astype(np.float32)
        vertices["bones"] = _pack_bone_colors(self.slot_bones)
        vertices["weights"] = _pack_bone_colors(self.weight_bytes)
        return vertices.tobytes()

    def tangent_bytes(self) -> bytes:
        """Return stride-8 stream1: raw VFMT7 s/t dwords or an explicit default."""
        return self._tangent_stream

    def index_bytes(self) -> bytes:
        if len(self.indices) and int(self.indices.max()) >= 65536:
            raise ValueError("Model2 requires INDEX16 indices")
        return self.indices.astype("<u2", copy=False).tobytes()

    def create_gpu_resources(self, scene) -> "ModelGpuResources":
        return ModelGpuResources(self, scene)


def texture_cache_key(kind: str, source) -> tuple:
    """Identity of a resolved texture for ``ModelGpuResources._texture_cache``.

    ``TextureSource.__str__`` returns its display ``label``; a custom resolver
    may set that to a constant (e.g. ``label='delivery'``), which made every
    material and role share the first loaded texture.  Key by the source
    location instead and keep ``label`` for status text only.
    """
    path = getattr(source, "path", None)
    member = getattr(source, "member", None)
    if path is None:
        return (kind, os.path.normcase(str(source)), member)
    return (kind, os.path.normcase(os.fspath(path)), member)


class ModelGpuResources:
    """Own one Model2 declaration, VB/IB and per-role D3DX textures."""

    def __init__(self, model: Model2, scene):
        self.model = model
        self.scene = scene
        self.declaration = None
        self.vertex_buffer = None
        self.tangent_buffer = None
        self.index_buffer = None
        # Backwards-compatible diffuse aliases used by M2 acceptance.
        self.texture_handles: list = []
        self.texture_paths: list[object | None] = []
        self.texture_status: list[str] = []
        self.material_textures: list[MaterialTextureSet] = []
        self._texture_cache: dict[tuple[str, str], object] = {}
        self._fallback_cache: dict[tuple[str, tuple[int, int, int, int]], object] = {}
        self.released = False
        try:
            if model.nvert <= 0 or model.ntris <= 0:
                raise ValueError("Model2 has no renderable vertices/triangles")
            self.declaration = scene.create_vertex_declaration()
            self.vertex_buffer = scene.create_vertex_buffer(
                model.vertex_bytes(), stride=VERTEX_STRIDE)
            self.tangent_buffer = scene.create_vertex_buffer(
                model.tangent_bytes(), stride=TANGENT_STRIDE)
            self.index_buffer = scene.create_index_buffer(model.index_bytes())
            for index, material in enumerate(model.materials):
                stage = model.material_stage_map(index)
                handles: dict[str, object | None] = {role: None for role in TEXTURE_ROLES}
                paths: dict[str, Path | None] = {role: None for role in TEXTURE_ROLES}
                names = model.texture_roles[index]
                for role in TEXTURE_ROLES:
                    if role not in stage.role_stages:
                        continue
                    name = names.get(role, "")
                    texture, path = self._load_role_texture(index, role, name)
                    handles[role] = texture
                    paths[role] = path
                self.material_textures.append(MaterialTextureSet(handles, paths))
                self.texture_handles.append(handles["diffuse"])
                self.texture_paths.append(paths["diffuse"])
                for key, name in model.disabled_texture_roles[index].items():
                    if name:
                        self.texture_status.append(
                            "texture=disabled:%s:%s;reason=unbound-ps2"
                            % (key, name))
        except BaseException:
            self.release()
            raise

    def _load_role_texture(self, material_index: int, role: str, name: str):
        name = (name or "").strip("\x00 ").strip()
        prefix = "" if role == "diffuse" else role + ":"
        try:
            source = self.model.resolve_texture_source(name)
            if source is None or getattr(source, "kind", "file") in (
                    "rar", "unknown"):
                texture = None
            else:
                kind = "cube" if role == "env" else "2d"
                key = texture_cache_key(kind, source)
                texture = self._texture_cache.get(key)
                if texture is None:
                    data = source.read_bytes()
                    if role == "env":
                        texture = self.scene.load_cube_texture_memory(
                            data, label=str(source))
                    else:
                        texture = self.scene.load_texture_memory(
                            data, label=str(source))
                    self._texture_cache[key] = texture
        except _TEXTURE_READ_ERRORS as exc:
            # Resolution/read failures (including a corrupt .kfs and a
            # resolver error) must become an explicit status, never escape.
            if role == "normal":
                self.texture_status.append(
                    "texture=normal:error:%s;fallback=diffuse;detail=%s"
                    % (name or "<empty>", exc))
                return None, None
            self.texture_status.append(
                "texture=%serror:%s;fallback=%s;detail=%s"
                % (prefix, name or "<empty>",
                   "solid-cube" if role == "env" else "solid", exc))
            return self._fallback_texture(material_index, role), None

        if source is None:
            # A missing normal map selects the diffuse PS fallback in
            # StaticRenderer.  Do not manufacture an unused solid normal and
            # then misleadingly report it as the render fallback.
            if role == "normal":
                self.texture_status.append(
                    "texture=normal:missing:%s;fallback=diffuse"
                    % (name or "<empty>",))
                return None, None
            self.texture_status.append(
                "texture=%smissing:%s;fallback=%s"
                % (prefix, name or "<empty>", "solid-cube" if role == "env" else "solid"))
            return self._fallback_texture(material_index, role), None

        source_kind = getattr(source, "kind", "file")
        if source_kind in ("rar", "unknown"):
            # The engine can mount RAR packs, but stdlib cannot decompress
            # them.  A container that is neither ZIP nor RAR is not readable
            # either.  Report the reason; never fabricate pixels.
            reason = ("archive-rar" if source_kind == "rar"
                      else "unknown-container")
            if role == "normal":
                self.texture_status.append(
                    "texture=normal:unavailable:%s;reason=%s;"
                    "fallback=diffuse" % (name or "<empty>", reason))
                return None, None
            self.texture_status.append(
                "texture=%sunavailable:%s;reason=%s;fallback=%s"
                % (prefix, name or "<empty>", reason,
                   "solid-cube" if role == "env" else "solid"))
            return self._fallback_texture(material_index, role), None
        source_note = ""
        if self.model.texture_resolver is not None:
            tag = "game-loose" if source.kind == "file" else "game-archive"
            source_note = ";source=%s:%s" % (tag, source.label)
        self.texture_status.append(
            "texture=%sok:%s;mips=%d%s%s"
            % (prefix, name or "<empty>", self.scene.texture_level_count(texture),
               "" if source.name.lower() == Path(name).name.lower()
               else ";alias=%s" % (source.name,), source_note))
        return texture, source

    def _fallback_texture(self, material_index: int, role: str):
        if role == "diffuse":
            color = self.model.fallback_color(material_index)
        else:
            color = {
                "normal": (0.50, 0.50, 1.00, 1.0),
                "specular": (0.90, 0.55, 0.15, 1.0),
                "env": (0.20, 0.45, 0.75, 1.0),
                "envmask": (0.75, 0.25, 0.65, 1.0),
                "lumi": (0.45, 0.08, 0.35, 1.0),
            }[role]
        key = tuple(int(round(channel * 255.0)) for channel in color)
        kind = "cube" if role == "env" else "2d"
        cache_key = (kind, key)
        texture = self._fallback_cache.get(cache_key)
        if texture is None:
            normalized = tuple(channel / 255.0 for channel in key)
            if role == "env":
                texture = self.scene.load_cube_texture_memory(
                    solid_cube_dds_bytes(normalized),
                    label="fallback-cube-%d-%d-%d-%d" % key)
            else:
                texture = self.scene.load_texture_memory(
                    solid_dds_bytes(normalized),
                    label="fallback-%s-%d-%d-%d-%d" % ((role,) + key))
            self._fallback_cache[cache_key] = texture
        return texture

    @property
    def material_count(self) -> int:
        return len(getattr(self, "material_textures", self.texture_handles))

    def texture_for(self, material_index: int, role: str):
        return self.material_textures[int(material_index)].handles[role]

    def bind(self, scene) -> None:
        if self.released:
            raise RuntimeError("ModelGpuResources 已释放")
        scene.set_vertex_declaration(self.declaration)
        scene.set_stream_source(0, self.vertex_buffer, 0, VERTEX_STRIDE)
        scene.set_stream_source(1, self.tangent_buffer, 0, TANGENT_STRIDE)
        scene.set_indices(self.index_buffer)

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        errors: list[str] = []
        candidates = list(getattr(self, "texture_handles", []))
        for material in getattr(self, "material_textures", []):
            candidates.extend(material.handles.values())
        # Constructor/load failures can leave a successfully created texture in
        # a cache before it is attached to MaterialTextureSet.  Cache values are
        # owned references too and must participate in cleanup/deduplication.
        candidates.extend(getattr(self, "_texture_cache", {}).values())
        candidates.extend(getattr(self, "_fallback_cache", {}).values())
        handles = []
        seen_pointers: set[int] = set()
        for texture in candidates:
            if not texture:
                continue
            pointer = self.scene._pointer_value(texture)
            if pointer not in seen_pointers:
                seen_pointers.add(pointer)
                handles.append(texture)
        for texture in handles:
            try:
                self.scene.release_resource(texture)
            except Exception as exc:  # cleanup must continue through all COM refs
                errors.append("texture: %r" % (exc,))
        for label, handle in (("index-buffer", self.index_buffer),
                              ("tangent-buffer", self.tangent_buffer),
                              ("vertex-buffer", self.vertex_buffer),
                              ("vertex-declaration", self.declaration)):
            if handle:
                try:
                    self.scene.release_resource(handle)
                except Exception as exc:
                    errors.append("%s: %r" % (label, exc))
        self.texture_handles.clear()
        self.texture_paths.clear()
        if hasattr(self, "material_textures"):
            self.material_textures.clear()
        self._texture_cache.clear()
        self._fallback_cache.clear()
        self.declaration = self.vertex_buffer = self.tangent_buffer = self.index_buffer = None
        if errors:
            raise OSError("ModelGpuResources release 失败: " + "; ".join(errors))

    def __enter__(self) -> "ModelGpuResources":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.release()
        return False


def assert_model_equal(model2: Model2, legacy) -> None:
    """Fail with the exact field/shape when Model2 semantics diverge from Model."""
    for name in _EQUALITY_ARRAYS:
        got = getattr(model2, name)
        want = getattr(legacy, name)
        if not np.array_equal(got, want) or got.shape != want.shape:
            raise AssertionError(
                "%s mismatch: Model2 shape=%s dtype=%s Model shape=%s dtype=%s"
                % (name, got.shape, got.dtype, want.shape, want.dtype))
    for name in ("parents", "binds", "joints", "dom", "influenced",
                 "dominant", "tri_inf"):
        if not np.array_equal(getattr(model2, name), getattr(legacy, name)):
            raise AssertionError("%s mismatch" % name)
    for name in ("bone_names", "groups", "tex_names", "tex_spec_names",
                 "tex_env_names", "tex_lumi_names", "shaders",
                 "shader_families", "c_lums", "c_diffs", "c_specs",
                 "c_envs", "c_tints"):
        if getattr(model2, name) != getattr(legacy, name):
            raise AssertionError("%s mismatch" % name)
    for name in ("version", "is_bma", "nvert", "nbone", "ngroups", "ntris",
                 "tex_name"):
        if getattr(model2, name) != getattr(legacy, name):
            raise AssertionError("%s mismatch" % name)
