#!/usr/bin/env python3
"""Viewer 2 attach-point PTB preview: simulation glue and world-space geometry.

Contract: ``the specification`` §13.2/§13.3,
``the specification`` §2.1/§2.11/§2.12/§2.14/§2.16,
``the specification`` §10.4, and
``the specification`` §9.1.

Hard rules implemented here:

* The **only** simulator is ``tools/ps_viewer/ptb_sim.py``; this module never
  re-implements emission, updaters, random numbers or particle lifetimes.
* The fixed tick is 100 Hz (``ptb_sim.TICK``); one render frame advances
  ``floor(dt*100)`` ticks, capped at :data:`MAX_TICKS_PER_FRAME`.
* ``pos`` from the model's ``AttachPoints`` record is **model/root-space
  absolute** (bma-viewer.md §10.4), never a bone-local offset.
* The engine composition is ``SRT(record)``, then ``* bone[bone_index]`` when
  ``mesh+0x1D0 & 1``, then ``* bone[0]`` unconditionally.  The status line
  carries ``slot-transform=engine-composition`` and names that rule.
* Host mesh for ``0x0F``/``0x10`` is the loaded model, fed to ``ptb_sim``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
import struct
from pathlib import Path
import sys
import zipfile

import numpy as np

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import ptb_io  # noqa: E402
import ptb_sim  # noqa: E402

TICK = float(ptb_sim.TICK)          # 0.01 s, 100 Hz (ptb-player.md §2.1)
MAX_TICKS_PER_FRAME = 5             # ptb-player.md / spec §13.2
DEFAULT_MAX_PARTICLES = 2000
ENGINE_SIZE_COEFF = 0.7071067690849304  # 1/sqrt(2), engine size coefficient
COLOR_BYTE = 255.0

#: status token mandated by spec §13.2 until the engine order is re-checked.
SLOT_TRANSFORM_TOKEN = "slot-transform=engine-composition"
SLOT_TRANSFORM_RULE = "slot-transform-rule=S@R@T@P[bone]@P[0]"


def mat_identity() -> np.ndarray:
    return np.eye(4, dtype=np.float64)


def mat_trans(x: float, y: float, z: float) -> np.ndarray:
    out = np.eye(4, dtype=np.float64)
    out[3, :3] = (float(x), float(y), float(z))
    return out


def mat_scale(s: float) -> np.ndarray:
    out = np.eye(4, dtype=np.float64)
    out[0, 0] = out[1, 1] = out[2, 2] = float(s)
    return out


def mat_yaw_pitch_roll(yaw: float, pitch: float, roll: float) -> np.ndarray:
    """``D3DXMatrixRotationYawPitchRoll`` = ``Ry * Rx * Rz``, row-vector form."""
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    ry = np.array(((cy, 0.0, -sy), (0.0, 1.0, 0.0), (sy, 0.0, cy)), dtype=np.float64)
    rx = np.array(((1.0, 0.0, 0.0), (0.0, cp, sp), (0.0, -sp, cp)), dtype=np.float64)
    rz = np.array(((cr, sr, 0.0), (-sr, cr, 0.0), (0.0, 0.0, 1.0)), dtype=np.float64)
    out = np.eye(4, dtype=np.float64)
    out[:3, :3] = ry @ rx @ rz
    return out


def slot_matrix(pos, rot, scale, bone_skinning: np.ndarray | None = None,
                root_skinning: np.ndarray | None = None) -> np.ndarray:
    """Implemented slot rule: ``S @ R @ T @ P[bone] @ P[0]``.

    ``record = mesh+0xB0+slot*32`` with ``bone_index = record[0]`` (``<= 0``
    means "no slot").  ``SRT(record)`` is multiplied by ``bone[bone_index]``
    when ``mesh+0x1D0 & 1``, then by ``bone[0]`` unconditionally.  At bind pose
    every ``P`` is identity, so the slot sits exactly at ``pos``.
    """
    m = mat_scale(float(scale))
    m = m @ mat_yaw_pitch_roll(float(rot[0]), float(rot[1]), float(rot[2]))
    m = m @ mat_trans(float(pos[0]), float(pos[1]), float(pos[2]))
    if bone_skinning is not None:
        m = m @ np.asarray(bone_skinning, dtype=np.float64).reshape(4, 4)
    if root_skinning is not None:
        m = m @ np.asarray(root_skinning, dtype=np.float64).reshape(4, 4)
    return m


# ---------------------------------------------------------------- host mesh


class ModelHostMesh:
    """``ptb_sim`` host mesh adapter over the already loaded ``Model2``.

    ``ptb_sim`` needs ``pos``, ``nrm``, ``pick_triangle(rng)`` and ``center()``
    (it consumes them for ``0x0F`` meshemission / ``0x10`` meshcenter).  The
    vertex data is the model's decoded file geometry: the engine uses the
    current skinned pose, this preview uses bind pose, exactly like the
    documented host-mesh limitation (ptb-player.md §2.11).
    """

    def __init__(self, model, path: str | None = None):
        self.path = path or str(getattr(model, "path", "<model>"))
        self.pos = [tuple(float(c) for c in row) for row in np.asarray(model.V)[:, :3]]
        self.nrm = [tuple(float(c) for c in row) for row in np.asarray(model.NRM)[:, :3]]
        if len(self.nrm) != len(self.pos):
            self.nrm = [(0.0, 1.0, 0.0)] * len(self.pos)
        subs: list[list[tuple[int, int, int]]] = []
        indices = np.asarray(model.indices)
        for group in model.groups:
            start, count = int(group[2]), int(group[3])
            tris = []
            for offset in range(start, start + (count - count % 3), 3):
                a, b, c = (int(indices[offset]), int(indices[offset + 1]),
                           int(indices[offset + 2]))
                if a != b and b != c and a != c:
                    tris.append((a, b, c))
            if tris:
                subs.append(tris)
        if not subs:
            raise ValueError("%s: model has no triangles for host-mesh emission"
                             % self.path)
        self.subs = subs
        xs = self.pos
        self.bbox_min = (min(p[0] for p in xs), min(p[1] for p in xs),
                         min(p[2] for p in xs))
        self.bbox_max = (max(p[0] for p in xs), max(p[1] for p in xs),
                         max(p[2] for p in xs))

    @property
    def ntri(self) -> int:
        return sum(len(s) for s in self.subs)

    def pick_triangle(self, rng):
        si = rng.next() % len(self.subs) if len(self.subs) > 1 else 0
        sub = self.subs[si]
        ti = (rng.next() % len(sub)) if sub else 0
        return sub[ti]

    def center(self):
        lo, hi = self.bbox_min, self.bbox_max
        return ((lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5, (lo[2] + hi[2]) * 0.5)


# ---------------------------------------------------------------- textures


def _normalise_dds_name(name: str) -> str:
    return (name or "").strip().strip("\x00 ").replace("\\", "/")


class TextureResolver:
    """Resolve a ``.ptb`` texture name to DDS bytes; never writes anything.

    Search order: absolute path, explicitly supplied directories, the ``.ptb``
    directory, the model directory, the repo ``textures/`` tree and the repo
    root.  ``kfs`` archives are read with ``zipfile`` (read-only): the shipped
    game stores most ``.ptb``/texture files inside ``.kfs`` containers.
    """

    def __init__(self, dirs=(), kfs_paths=()):
        self.dirs = [Path(os.path.abspath(os.fspath(d))) for d in dirs if d]
        self.kfs_paths = [Path(os.path.abspath(os.fspath(k))) for k in kfs_paths if k]
        self.missing: set[str] = set()
        self.errors: list[str] = []

    def add_dir(self, path) -> None:
        if not path:
            return
        candidate = Path(os.path.abspath(os.fspath(path)))
        if candidate not in self.dirs:
            self.dirs.append(candidate)

    def resolve_bytes(self, name: str) -> bytes | None:
        raw = _normalise_dds_name(name)
        if not raw:
            return None
        base = os.path.basename(raw)
        direct = Path(raw)
        if direct.is_absolute() and direct.is_file():
            return direct.read_bytes()
        for folder in self.dirs:
            for candidate in (folder / raw, folder / base):
                try:
                    if candidate.is_file():
                        return candidate.read_bytes()
                except OSError:
                    continue
        for kfs in self.kfs_paths:
            try:
                with zipfile.ZipFile(kfs) as archive:
                    names = [n for n in archive.namelist()
                             if os.path.basename(n).lower() == base.lower()]
                    if names:
                        return archive.read(names[0])
            except (OSError, zipfile.BadZipFile) as exc:
                self.errors.append("%s:%s" % (kfs.name, exc))
        return None


class PtbResolver:
    """Resolve a ``.ptb`` reference to bytes (loose file or ``.kfs`` member)."""

    def __init__(self, dirs=(), kfs_paths=()):
        self.dirs = [Path(os.path.abspath(os.fspath(d))) for d in dirs if d]
        self.kfs_paths = [Path(os.path.abspath(os.fspath(k))) for k in kfs_paths if k]
        self.errors: list[str] = []

    def add_dir(self, path) -> None:
        if not path:
            return
        candidate = Path(os.path.abspath(os.fspath(path)))
        if candidate not in self.dirs:
            self.dirs.append(candidate)

    def resolve_bytes(self, name: str) -> tuple[bytes | None, str]:
        raw = _normalise_dds_name(name)
        if not raw:
            return None, "empty-name"
        direct = Path(raw)
        if direct.is_absolute() and direct.is_file():
            return direct.read_bytes(), str(direct)
        base = os.path.basename(raw)
        for folder in self.dirs:
            for candidate in (folder / raw, folder / base):
                try:
                    if candidate.is_file():
                        return candidate.read_bytes(), str(candidate)
                except OSError:
                    continue
        for kfs in self.kfs_paths:
            try:
                with zipfile.ZipFile(kfs) as archive:
                    names = [n for n in archive.namelist()
                             if os.path.basename(n).lower() == base.lower()]
                    if names:
                        return archive.read(names[0]), "%s:%s" % (kfs.name, names[0])
            except (OSError, zipfile.BadZipFile) as exc:
                self.errors.append("%s:%s" % (kfs.name, exc))
        return None, "not-found"


# ---------------------------------------------------------------- blend


def effect_blend_triple(state) -> tuple[int, int, int]:
    """``(D3DRS_BLENDOP, D3DRS_SRCBLEND, D3DRS_DESTBLEND)`` from ``particle_blend``.

    Identity mapping from ptb-player.md §2.12 / ptb-format.md §11.7.  A missing
    field (0) falls back to the engine default ``(1, 5, 2)``.
    """
    effect = getattr(state, "effect", state)
    values = []
    for key in ("blend0", "blend1", "blend2"):
        try:
            values.append(int(effect.get_field(key)))
        except Exception:
            values.append(0)
    if min(values) <= 0:
        return (1, 5, 2)
    return tuple(values)  # type: ignore[return-value]


def blend_label(triple) -> str:
    op_names = {1: "add", 2: "sub", 3: "revsub", 4: "min", 5: "max"}
    src_names = {1: "zero", 2: "one", 5: "srcalpha", 6: "invsrcalpha"}
    op, src, dst = triple
    return "%s/%s/%s" % (op_names.get(op, op), src_names.get(src, src),
                         src_names.get(dst, dst))


def sheet_rect(layer_bits: int, frames_dim: int, frame: int):
    """Sprite-sheet block ``(u0, u1, v0, v1)`` — ptb-player.md §2.16."""
    dim = int(frames_dim) or 1
    if dim < 1:
        dim = 1
    f = int(frame)
    if layer_bits & 0x40:
        c = f % dim
        r = (f // dim) % dim
        return (c / dim, (c + 1) / dim, r / dim, (r + 1) / dim)
    if layer_bits & 0x1000:
        c = f % dim
        return (c / dim, (c + 1) / dim, 0.0, 1.0)
    return (0.0, 1.0, 0.0, 1.0)


def sheet_uv_base(layer_bits: int, frames_dim: int, frame: int):
    """Literal ``(ub, vb, step)`` base used by the type-1 triangle."""
    dim = int(frames_dim) or 1
    if dim < 1:
        dim = 1
    f = int(frame)
    if layer_bits & 0x40:
        step = 1.0 / dim
        return ((f % dim) * step, (f // dim) * step, step)
    if layer_bits & 0x1000:
        step = 1.0 / dim
        return ((f % dim) * step, 0.0, step)
    return (0.0, 0.0, 1.0)


def _sheet_rect_vec(layer_bits: int, frames_dim: int, frames: np.ndarray):
    """Vectorised :func:`sheet_rect`: arrays ``(u0, u1, v0, v1)`` per particle."""
    dim = int(frames_dim) or 1
    if dim < 1:
        dim = 1
    f = frames.astype(np.float64, copy=False)
    if layer_bits & 0x40:
        c = np.mod(f, dim)
        r = np.mod(np.floor(f / dim), dim)
        return (c / dim, (c + 1.0) / dim, r / dim, (r + 1.0) / dim)
    if layer_bits & 0x1000:
        c = np.mod(f, dim)
        zeros = np.zeros_like(f)
        ones = np.ones_like(f)
        return (c / dim, (c + 1.0) / dim, zeros, ones)
    ones = np.ones_like(f)
    zeros = np.zeros_like(f)
    return (zeros, ones, zeros, ones)


def _sheet_uv_base_vec(layer_bits: int, frames_dim: int, frames: np.ndarray):
    """Vectorised :func:`sheet_uv_base`: arrays ``(ub, vb, step)``."""
    dim = int(frames_dim) or 1
    if dim < 1:
        dim = 1
    f = frames.astype(np.float64, copy=False)
    if layer_bits & 0x40:
        step = 1.0 / dim
        return (np.mod(f, dim) * step, np.floor(f / dim) * step,
                np.full_like(f, step))
    if layer_bits & 0x1000:
        step = 1.0 / dim
        return (np.mod(f, dim) * step, np.zeros_like(f), np.full_like(f, step))
    return (np.zeros_like(f), np.zeros_like(f), np.ones_like(f))


# ---------------------------------------------------------------- geometry


@dataclass
class DrawBatch:
    """One effect's world-space triangles plus the states they need."""

    effect: str
    texture: str
    blend: tuple[int, int, int]
    pos: np.ndarray            # (N, 3) float32 world positions
    rgba: np.ndarray           # (N, 4) float32
    uv: np.ndarray             # (N, 2) float32
    kind: str = "billboard"    # informational: billboard | triangle | ribbon | mesh
    notes: tuple[str, ...] = ()
    normal: np.ndarray | None = None   # (N, 3) float32 world normals (mesh only)
    spec_texture: str = ""             # mesh material texture slots
    env_texture: str = ""
    env_mask_texture: str = ""
    material: tuple | None = None      # (c_diff, c_lum, c_spec, c_env, family)

    @property
    def vertex_count(self) -> int:
        return int(self.pos.shape[0])


def _append_quad(positions, colors, uvs, corners, quad_uvs, rgba) -> None:
    """Emit one quad as two TRIANGLELIST triangles (6 vertices).

    The D3D9 pass uses ``DrawPrimitiveUP(TRIANGLELIST)`` (ptb_render), which
    requires a vertex count divisible by 3, so the 4 corners are expanded to
    ``0,1,2, 0,2,3``.  ``CULLMODE=none`` makes the winding irrelevant.
    """
    for index in (0, 1, 2, 0, 2, 3):
        corner = corners[index]
        positions.append((float(corner[0]), float(corner[1]), float(corner[2])))
        colors.append(rgba)
        uvs.append(quad_uvs[index])


def _camera_yaw(camera) -> float:
    forward = np.asarray(camera.forward, dtype=np.float64)
    return math.atan2(float(forward[2]), float(forward[0]))


def _axis_plane_basis(axis_type: int, camera):
    """Local plane axes for type 4 (``0``=XY, ``1``=XZ, ``2``=YZ, ``3``=Y-billboard).

    Returns two 3-vectors or ``None`` for the engine's invalid branch
    (``axis_type >= 4``), which the caller reports instead of guessing.
    """
    if axis_type == 0:
        return (np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0)))
    if axis_type == 1:
        return (np.array((1.0, 0.0, 0.0)), np.array((0.0, 0.0, 1.0)))
    if axis_type == 2:
        return (np.array((0.0, 1.0, 0.0)), np.array((0.0, 0.0, 1.0)))
    if axis_type == 3:
        yaw_e = -_camera_yaw(camera)
        return (np.array((math.cos(yaw_e), 0.0, math.sin(yaw_e))),
                np.array((0.0, 1.0, 0.0)))
    return None


def _axis_quad_3d(center, hx, hy, rot16, plane):
    """Type-4 corners in the particle's local 3D plane (before the slot matrix)."""
    theta = (rot16 or 0.0) * math.pi / 32768.0
    cs, sn = math.cos(theta), math.sin(theta)
    a0, a1 = hx * cs, hx * sn
    b0, b1 = -hy * sn, hy * cs
    axis_a, axis_b = plane

    def corner(sa, sb):
        return center + (sa * a0 + sb * b0) * axis_a + (sa * a1 + sb * b1) * axis_b

    corners = [corner(-1.0, -1.0), corner(-1.0, 1.0),
               corner(1.0, 1.0), corner(1.0, -1.0)]
    return corners


def _f32_bits(value) -> float:
    """Effect tail dwords store raw IEEE-754 bits (ptb-format §11.10-H)."""
    try:
        return struct.unpack("<f", struct.pack("<I", int(value) & 0xFFFFFFFF))[0]
    except Exception:
        return 0.0


def _mat3_mul(a, b):
    """Row-vector 3x3 product: ``(v @ a) @ b == v @ _mat3_mul(a, b)``."""
    return tuple(
        tuple(a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]
              for j in range(3))
        for i in range(3))


def _rot_x(t):
    """``D3DXMatrixRotationX(t)``, 3x3."""
    c, s = math.cos(t), math.sin(t)
    return ((1.0, 0.0, 0.0), (0.0, c, s), (0.0, -s, c))


def _rot_y(t):
    """``D3DXMatrixRotationY(t)``, 3x3."""
    c, s = math.cos(t), math.sin(t)
    return ((c, 0.0, -s), (0.0, 1.0, 0.0), (s, 0.0, c))


def _rot_z(t):
    """``D3DXMatrixRotationZ(t)``, 3x3."""
    c, s = math.cos(t), math.sin(t)
    return ((c, s, 0.0), (-s, c, 0.0), (0.0, 0.0, 1.0))


def _rot_yaw_pitch_roll(yaw, pitch, roll):
    """``D3DXMatrixRotationYawPitchRoll`` = Ry(yaw) * Rx(pitch) * Rz(roll)."""
    return _mat3_mul(_mat3_mul(_rot_y(yaw), _rot_x(pitch)), _rot_z(roll))


def _mesh_rotation(axis_type, rot_rad):
    """Engine ``R_axis`` switch at 0x809e60: 0=Ry(t+pi/2), 1=Rx(t+pi/2), 2=Rz(t).

    Axis 3/4 is the camera-facing branch of that switch; it is not implemented
    here, so it returns ``None`` and the caller records ``MISSING-AXIS`` rather
    than passing identity off as exact (``tools/ps_viewer/ptb_player.py``
    ``mesh_rotation`` does the same).
    """
    try:
        axis = int(axis_type)
    except Exception:
        axis = 0
    if axis == 0:
        return _rot_y(rot_rad + math.pi / 2.0)
    if axis == 1:
        return _rot_x(rot_rad + math.pi / 2.0)
    if axis == 2:
        return _rot_z(rot_rad)
    return None


def _bms_shader_key(raw) -> str:
    """Shader token of a BMS material block: ``<u32 len><key>`` (bms-format).

    BMS stores the bare token (``diffuse``) while BMA stores ``k_diffuse``; both
    spellings are accepted.  A token outside :data:`MESH_FAMILY_TERMS` is
    returned as-is so the renderer can report it instead of guessing.
    """
    try:
        if len(raw) < 8:
            return ""
        size = struct.unpack_from("<I", raw, 0)[0]
        if not 0 < size <= 64 or 4 + size > len(raw):
            return ""
        token = raw[4:4 + size].split(b"\x00")[0].decode("ascii", "replace")
    except Exception:
        return ""
    token = token.strip()
    if not token:
        return ""
    if token in MESH_FAMILY_TERMS:
        return token
    if "k_" + token in MESH_FAMILY_TERMS:
        return "k_" + token
    return token


#: (use specular term, env mask kind) for the five dispatched mesh families.
#: env mask kind: 0 = no env term, 1 = cEnv only (SpecularEnv), 2 = texEnvmask
#: (SpecularEnvmask), 3 = the specular DDS itself (SpecularEnvSpecmask).
MESH_FAMILY_TERMS = {
    "k_diffuse": (False, 0),
    "k_specular": (True, 0),
    "k_specularenv": (True, 1),
    "k_specularenvmask": (True, 2),
    "k_specularenvspecmask": (True, 3),
}


def mesh_family_terms(family):
    """Family -> (use_specular, env_mask_kind); unknown keeps spec+env and is noted."""
    return MESH_FAMILY_TERMS.get(family, (True, 3))


class _MeshInstanceCache:
    """Type-5 ``particle_effect_mesh`` instances (viewer-debug transform)."""

    def __init__(self, resolver: TextureResolver, search_dirs=()):
        self.resolver = resolver
        self.search_dirs = [Path(os.path.abspath(os.fspath(d))) for d in search_dirs if d]
        self.cache: dict[str, tuple | None] = {}
        self.missing: set[str] = set()

    def _find(self, name: str) -> Path | None:
        base = os.path.basename(_normalise_dds_name(name))
        for folder in self.search_dirs:
            candidate = folder / base
            if candidate.is_file():
                return candidate
        return None

    def mesh(self, name: str):
        key = _normalise_dds_name(name).lower()
        if not key:
            return None
        if key in self.cache:
            return self.cache[key]
        path = self._find(name)
        if path is None:
            self.cache[key] = None
            self.missing.add(os.path.basename(_normalise_dds_name(name)))
            return None
        try:
            from bms_reader import read_bms  # scripts/bms_reader.py
            mesh = read_bms(str(path))
            verts = np.asarray([v["pos"] for v in mesh["verts"]], dtype=np.float64)[:, :3]
            normals = np.asarray([v.get("normal", (0.0, 0.0, 1.0))
                                  for v in mesh["verts"]], dtype=np.float64)[:, :3]
            uv = np.asarray([v.get("uv", (0.0, 0.0)) for v in mesh["verts"]],
                            dtype=np.float64)
            indices = np.asarray(mesh["indices"], dtype=np.int64)
            tri = indices[: len(indices) - len(indices) % 3].reshape(-1, 3)
            # K_Diffuse material constants: the type-5 mesh is drawn through the
            # mesh material pipeline, so the same cDiffuse /
            # cLuminosity the model renderer uses must shade the instance.
            c_diff = (1.0, 1.0, 1.0)
            c_lum = (0.0, 0.0, 0.0)
            try:
                from bma_model import _parse_mat_vec3  # scripts/bma_model.py
                raw = mesh.get("material_data_raw") or b""
                parsed = _parse_mat_vec3(raw, b"cDiffuse")
                if parsed:
                    c_diff = tuple(parsed[0][:3])
                parsed = _parse_mat_vec3(raw, b"cLuminosity")
                if parsed:
                    c_lum = tuple(parsed[0][:3])
            except Exception:
                pass
            spec_tex = ""
            env_tex = ""
            env_mask_tex = ""
            c_spec = (0.0, 0.0, 0.0)
            c_env = (0.0, 0.0, 0.0)
            try:
                from bma_model import _parse_mat_strs, _parse_mat_vec3
                raw = mesh.get("material_data_raw") or b""
                found = _parse_mat_strs(raw, b"texSpecular")
                if found:
                    spec_tex = found[0]
                found = _parse_mat_strs(raw, b"texEnv")
                if found:
                    env_tex = found[0]
                found = _parse_mat_vec3(raw, b"cSpecular")
                if found:
                    c_spec = tuple(found[0][:3])
                found = _parse_mat_vec3(raw, b"cEnv")
                if found:
                    c_env = tuple(found[0][:3])
                found = _parse_mat_strs(raw, b"texEnvmask")
                if found:
                    env_mask_tex = found[0]
            except Exception:
                pass
            family = _bms_shader_key(mesh.get("material_data_raw") or b"")
            if not family:
                # No readable shader token: slot-presence inference only.
                family = ("k_specularenvspecmask" if spec_tex and env_tex
                          else "k_specular" if spec_tex else "k_diffuse")
            data = (verts, normals, uv, tri, c_diff, c_lum,
                    spec_tex, env_tex, c_spec, c_env, family, env_mask_tex)
        except Exception:
            data = None
        self.cache[key] = data
        if data is None:
            self.missing.add(os.path.basename(_normalise_dds_name(name)))
        return data


# ---------------------------------------------------------------- preview


@dataclass
class PreviewSlot:
    """Selected attachment frame: model slot record or atom-root coord."""

    key: str
    kind: str                     # "slot" | "root"
    slot: int | None
    bone: int
    pos: tuple[float, float, float]
    rot: tuple[float, float, float]
    scale: float
    ptb_name: str

    def label(self) -> str:
        if self.kind == "root":
            return "atomic-root"
        return "slot %d  b%d" % (self.slot, int(self.bone))


class PtbPreview:
    """One selected slot -> ``ptb_sim.Sim`` instance -> world-space geometry."""

    def __init__(self, model, rows, *, atom=None, seed: int = 1,
                 ptb_resolver: PtbResolver | None = None,
                 texture_resolver: TextureResolver | None = None,
                 mesh_dirs=(), max_particles: int = DEFAULT_MAX_PARTICLES):
        self.model = model
        self.rows = list(rows or ())
        self.atom = atom
        self.seed = int(seed)
        self.ptb_resolver = ptb_resolver or PtbResolver()
        self.texture_resolver = texture_resolver or TextureResolver()
        mesh_search = list(mesh_dirs) + [Path(d) for d in self.texture_resolver.dirs]
        self.mesh_cache = _MeshInstanceCache(self.texture_resolver, search_dirs=mesh_search)
        self.max_particles = int(max_particles)
        # Viewport height in pixels; PtbRenderer sets this from the D3D9 scene
        # so the type-2 point-sprite size can be converted to world units.
        self.viewport = 512
        self._texture_exists: dict[str, bool] = {}
        self.host_mesh = None
        self.sim = None
        self.sim_error = ""
        self.ptb_name = ""
        self.ptb_source = ""
        self.selected: PreviewSlot | None = None
        self.clamped = False
        self.axis_notes: set[str] = set()
        self.unknown_types: set[int] = set()
        self.mesh_missing: set[str] = set()
        self.missing_textures: set[str] = set()
        self._bone_palette = None
        self._frame = None
        self._last_ticks = 0

    # -- animation ----------------------------------------------------------
    def set_bone_matrices(self, bone_matrix=None) -> None:
        """Supply the current frame's per-bone skinning matrix array (``P``)."""
        self._bone_palette = bone_matrix

    def _bone_matrix_for(self, bone: int):
        palette = self._bone_palette
        if palette is None or bone <= 0:
            return None
        try:
            if bone >= len(palette):
                return None
            return np.asarray(palette[bone], dtype=np.float64).reshape(4, 4)
        except Exception:
            return None

    def _root_bone_matrix(self):
        """Return ``P[0]`` for the engine's unconditional final multiply."""
        palette = self._bone_palette
        if palette is None:
            return None
        try:
            return np.asarray(palette[0], dtype=np.float64).reshape(4, 4)
        except Exception:
            return None

    # -- selection ----------------------------------------------------------
    def _row_for(self, key):
        if str(key) == "root":
            if self.atom is None:
                return None
            for entry in self.atom.root_entries():
                coord = entry.coord or (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
                return PreviewSlot(
                    key="root", kind="root", slot=None, bone=0,
                    pos=(coord[0], coord[1], coord[2]),
                    rot=(coord[3], coord[4], coord[5]),
                    scale=float(coord[6]), ptb_name="")
            return None
        try:
            index = int(key)
        except (TypeError, ValueError):
            return None
        for row in self.rows:
            if row.slot == index:
                return PreviewSlot(
                    key=str(index), kind="slot", slot=index, bone=int(row.bone),
                    pos=row.pos, rot=row.rot, scale=float(row.scale),
                    ptb_name="")
        return None

    def set_slot(self, key, ptb_name: str, data: bytes | None = None) -> bool:
        """Rebuild the sim for ``key`` with ``ptb_name``; returns True on success."""
        slot = self._row_for(key)
        self.sim = None
        self.sim_error = ""
        self.ptb_name = ptb_name or ""
        self.ptb_source = ""
        self.clamped = False
        self.axis_notes.clear()
        self.unknown_types.clear()
        self.mesh_missing.clear()
        self.missing_textures.clear()
        self._frame = None
        self._last_ticks = 0
        if slot is None:
            self.selected = None
            self.sim_error = "ptb-slot-unknown:%s" % (key,)
            return False
        slot.ptb_name = ptb_name or ""
        self.selected = slot
        if slot.kind == "slot" and slot.bone <= 0:
            # Engine: bone_index <= 0 => NULL slot => atom-root fallback, never a
            # bone-following effect.  No particles, explicit status.
            self.sim_error = "NEEDS-SLOT:slot%d-bone%d" % (slot.slot, slot.bone)
            return False
        if not ptb_name:
            self.sim_error = "ptb-none"
            return False
        if data is None:
            data, source = self.ptb_resolver.resolve_bytes(ptb_name)
            self.ptb_source = source
            if data is None:
                self.sim_error = "MISSING:ptb:%s" % (ptb_name,)
                return False
        else:
            self.ptb_source = "<bytes>"
        try:
            ptb = ptb_io.load(bytes(data))
        except Exception as exc:
            self.sim_error = "ptb-parse-error:%s:%s" % (type(exc).__name__, exc)
            return False
        if self.host_mesh is None:
            try:
                self.host_mesh = ModelHostMesh(self.model)
            except Exception as exc:
                self.host_mesh = None
                self.sim_error = "NEEDS-HOST:%s" % (exc,)
        self.seed += 1                       # new seed per selection
        try:
            self.sim = ptb_sim.Sim(ptb, seed=self.seed, host_mesh=self.host_mesh)
        except Exception as exc:
            self.sim = None
            self.sim_error = "ptb-sim-error:%s:%s" % (type(exc).__name__, exc)
            return False
        return True

    def clear(self) -> None:
        self.sim = None
        self.selected = None
        self.ptb_name = ""
        self.ptb_source = ""
        self.sim_error = ""
        self.clamped = False
        self._frame = None
        self._last_ticks = 0

    @property
    def active(self) -> bool:
        return self.sim is not None and self.selected is not None

    # -- time ---------------------------------------------------------------
    def advance(self, dt_seconds: float) -> int:
        """Advance ``floor(dt*100)`` ticks, capped at 5 (spec §13.2)."""
        if self.sim is None:
            return 0
        if dt_seconds is None or not math.isfinite(float(dt_seconds)):
            return 0
        ticks = int(math.floor(max(0.0, float(dt_seconds)) / TICK))
        if ticks > MAX_TICKS_PER_FRAME:
            ticks = MAX_TICKS_PER_FRAME
        if self.sim.live > self.max_particles:
            self.clamped = True
            self._last_ticks = 0
            return 0
        for _ in range(ticks):
            self.sim.step()
        self._last_ticks = ticks
        return ticks

    def run_ticks(self, ticks: int) -> None:
        """Deterministic tick advance for headless/selfcheck use."""
        if self.sim is None:
            return
        for _ in range(max(0, int(ticks))):
            self.sim.step()
        self._last_ticks = int(ticks)

    # -- transforms ---------------------------------------------------------
    def slot_matrix(self) -> np.ndarray:
        if self.selected is None:
            return mat_identity()
        bone = self._bone_matrix_for(self.selected.bone) if self.selected.kind == "slot" else None
        root = self._root_bone_matrix() if self.selected.kind == "slot" else None
        return slot_matrix(self.selected.pos, self.selected.rot,
                           self.selected.scale, bone, root)

    def _fx_scale(self, effect) -> float:
        try:
            return float(effect.get_field("effect_scaling")) or 0.0
        except Exception:
            return 0.0

    def _type0_scale(self, effect) -> float:
        """Host scaling factor ``b``.

        The engine multiplies by the effect module's ``+0x1a0`` when
        ``effect_scaling`` is set (ptb-format.md §B.7.9.5).  The module
        constructor writes ``+0x1a0 = 1.0`` (0x80FE26 reads the 1.0 constant
        at 0x00882BE0) and the .ptb deserializer never writes that field, so
        the default module scale is exactly 1.0; a host scale is applied
        separately by ``--effect-scale``.
        """
        return 1.0

    # -- geometry -----------------------------------------------------------
    def collect(self, camera) -> list[DrawBatch]:
        """World-space triangles for every effect, sharing the model camera."""
        if self.sim is None or self.selected is None:
            return []
        slot_m = self.slot_matrix()
        rot3 = slot_m[:3, :3]
        right = np.asarray(camera.right, dtype=np.float64)
        up = np.asarray(camera.up, dtype=np.float64)
        batches: list[DrawBatch] = []
        for state in self.sim.effects:
            if not state.particles:
                continue
            texture = _normalise_dds_name(getattr(state.effect, "tex", "") or "")
            blend = effect_blend_triple(state)
            layer_bits = int(getattr(state, "layer", 0) or 0)
            dim = int(getattr(state, "frames_dim", 1) or 1)
            ptype = int(getattr(state, "ptype", 0))
            if ptype in (0, 1, 4) or ptype == 2:
                batch = self._billboard_batch(state, slot_m, right, up, texture,
                                              blend, layer_bits, dim, ptype, camera)
            elif ptype == 3:
                batch = self._ribbon_batch(state, slot_m, right, up, texture,
                                           blend, layer_bits)
            elif ptype == 5:
                batch = self._mesh_batch(state, slot_m, texture, blend)
            else:
                self.unknown_types.add(ptype)
                self.sim_error = self.sim_error or "MISSING-TYPE:%d" % ptype
                continue
            if batch is not None and batch.vertex_count:
                batches.append(batch)
        return batches

    def _billboard_batch(self, state, slot_m, right, up, texture, blend,
                         layer_bits, dim, ptype, camera):
        """Vectorised billboard/triangle batch (type 0/1/2/4).

        The per-particle Python loop only copies the simulator record; all
        corner/UV/colour math runs on numpy arrays so ~1000 live particles stay
        well inside the §5 CPU budget (ptb_sim itself remains the only physics).
        """
        alive = [p for p in state.particles if p.flags & 1]
        if not alive:
            return None
        count = len(alive)
        local = np.ones((count, 4), dtype=np.float64)
        size = np.empty(count, dtype=np.float64)
        size2 = np.empty(count, dtype=np.float64)
        rot = np.empty(count, dtype=np.float64)
        frames = np.empty(count, dtype=np.int64)
        rgba = np.empty((count, 4), dtype=np.float64)
        for index, p in enumerate(alive):
            local[index, 0] = p.px
            local[index, 1] = p.py
            local[index, 2] = p.pz
            size[index] = abs(p.size)
            size2[index] = abs(getattr(p, "size2", p.size))
            rot[index] = float(p.rot or 0.0)
            frames[index] = int(p.frame)
            rgba[index] = (min(1.0, max(0.0, p.r)), min(1.0, max(0.0, p.g)),
                           min(1.0, max(0.0, p.b)), min(1.0, max(0.0, p.a)))
        centers = (local @ np.asarray(slot_m, dtype=np.float64))[:, :3]
        notes: list[str] = []
        b = self._type0_scale(state.effect)
        slot_scale = abs(float(self.selected.scale)) or 1.0
        coeff = ENGINE_SIZE_COEFF * b * slot_scale / 512.0
        hx = size * coeff
        hy = size2 * coeff
        theta = rot * (math.pi / 32768.0)
        cos_t = np.cos(theta)
        sin_t = np.sin(theta)

        if ptype == 1:
            # One triangle per particle (ptb-format.md §B.7.9.3).
            rx = hx * 2.0
            ry = hy * 2.0
            corners = np.empty((count, 3, 3), dtype=np.float64)
            for k, (deg_x, deg_y) in enumerate(((60.0, -30.0), (180.0, 90.0),
                                                (-60.0, -150.0))):
                corners[:, k, :] = (
                    centers
                    + np.sin(theta + math.radians(deg_x))[:, None] * rx[:, None] * right
                    + np.sin(theta + math.radians(deg_y))[:, None] * ry[:, None] * up)
            ub, vb, step = _sheet_uv_base_vec(layer_bits, dim, frames)
            uv = np.empty((count, 3, 2), dtype=np.float64)
            uv[:, 0, 0] = ub - 0.5
            uv[:, 0, 1] = vb + step
            uv[:, 1, 0] = ub + 0.5
            uv[:, 1, 1] = vb - step
            uv[:, 2, 0] = ub + step + 0.5
            uv[:, 2, 1] = vb + step
            return DrawBatch(
                effect=getattr(state.effect, "name", "?") or "?",
                texture=texture, blend=blend,
                pos=corners.reshape(-1, 3).astype(np.float32),
                rgba=np.repeat(rgba[:, None, :], 3, axis=1).reshape(-1, 4).astype(np.float32),
                uv=uv.reshape(-1, 2).astype(np.float32),
                kind="triangle")

        if ptype == 2:
            # Point sprites: no texcoord input in the engine, so the whole
            # texture is drawn on a rot-ignoring square (ptb-format.md §B.7.7).
            # Point sprites: the engine vertex shader (0x00893BC4) writes
            # oPts = PSIZE * c8.x / |r0|, a depth-dependent diameter in PIXELS;
            # c8.x = (layer&0x1000) ? 1.0 : (s/512)*327.67.  Convert to world
            # units so the on-screen size matches the editor.
            layer = int(getattr(state, "layer", 0) or 0)
            s = abs(float(self.selected.scale)) or 1.0
            point_coeff = 1.0 if (layer & 0x1000) else (s / 512.0) * 327.67
            eye = np.asarray(camera.eye, dtype=np.float64)
            distance = np.linalg.norm(centers - eye, axis=1)
            pixels = np.clip(size * point_coeff / np.maximum(distance, 1e-6),
                            1.0, 64.0)   # D3D9 POINTSIZE_MIN/MAX
            world_per_pixel = 2.0 * float(camera.half_height) / max(
                float(self.viewport), 1.0)
            hx = pixels * world_per_pixel * 0.5
            hy = hx
            cos_t = np.ones_like(theta)
            sin_t = np.zeros_like(theta)
            notes.append("type2=point-sprite-pixel-size")
        axis_type = 0
        if ptype == 4:
            try:
                axis_type = int(self._effect_field(state.effect, "axis_type", 0))
            except Exception:
                axis_type = 0
            plane = _axis_plane_basis(axis_type, camera)
            if plane is None:
                self.axis_notes.add("%s:axis%d"
                                    % (getattr(state.effect, "name", "?") or "?", axis_type))
                return None
            axis_a, axis_b = plane
            a0 = hx * cos_t
            a1 = hx * sin_t
            b0 = -hy * sin_t
            b1 = hy * cos_t
            corners = np.empty((count, 4, 3), dtype=np.float64)
            for k, (sa, sb) in enumerate(((-1.0, -1.0), (-1.0, 1.0),
                                          (1.0, 1.0), (1.0, -1.0))):
                corners[:, k, :] = (centers
                                    + (sa * a0 + sb * b0)[:, None] * axis_a
                                    + (sa * a1 + sb * b1)[:, None] * axis_b)
        else:
            a_vec = (hx * cos_t)[:, None] * right + (hx * sin_t)[:, None] * up
            b_vec = (-hy * sin_t)[:, None] * right + (hy * cos_t)[:, None] * up
            corners = np.stack((centers - a_vec - b_vec,
                                centers - a_vec + b_vec,
                                centers + a_vec + b_vec,
                                centers + a_vec - b_vec), axis=1)

        if ptype == 2:
            ones = np.ones(count, dtype=np.float64)
            zeros = np.zeros(count, dtype=np.float64)
            u0, u1, v0, v1 = zeros, ones, zeros, ones
        else:
            u0, u1, v0, v1 = _sheet_rect_vec(layer_bits, dim, frames)
        uv4 = np.stack((np.stack((u1, v1), axis=1), np.stack((u1, v0), axis=1),
                        np.stack((u0, v0), axis=1), np.stack((u0, v1), axis=1)),
                       axis=1)
        order = (0, 1, 2, 0, 2, 3)   # quad -> two TRIANGLELIST triangles
        return DrawBatch(
            effect=getattr(state.effect, "name", "?") or "?",
            texture=texture, blend=blend,
            pos=corners[:, order, :].reshape(-1, 3).astype(np.float32),
            rgba=np.repeat(rgba[:, None, :], 6, axis=1).reshape(-1, 4).astype(np.float32),
            uv=uv4[:, order, :].reshape(-1, 2).astype(np.float32),
            kind="billboard",
            notes=tuple(sorted(set(notes))))

    def _ribbon_batch(self, state, slot_m, right, up, texture, blend, layer_bits):
        """Type 3 ribbons: side vector in the camera XY plane (ptb-player.md §2.14)."""
        effect = state.effect
        try:
            strips = int(self._effect_field(effect, "lightning_segments", 1) or 1)
            width = float(self._effect_field(effect, "lightning_width", 0.25) or 0.0)
            vscale = float(self._effect_field(effect, "lightning_scale", 1.0) or 0.0)
            step = int(self._effect_field(effect, "lightning_step", 0) or 0)
        except Exception:
            strips, width, vscale, step = 1, 0.25, 1.0, 0
        strips = max(1, min(64, strips))
        if width <= 0.0:
            width = 0.25
        step = max(0, step)
        slot_scale = abs(float(self.selected.scale)) or 1.0
        pts = []
        for p in state.particles:
            if not (p.flags & 1):
                continue
            world = np.array((p.px, p.py, p.pz, 1.0), dtype=np.float64) @ slot_m
            pts.append((world[:3], p))
        positions = []
        colors = []
        uvs = []
        for si in range(strips):
            prev = None
            prev_pair = None
            counter = 0
            v_acc = 0.0
            for i in range(si, len(pts), strips):
                center, p = pts[i]
                cx = float(np.dot(center, right))
                cy = float(np.dot(center, up))
                if prev is None:
                    prev = (center, cx, cy)
                    continue
                if counter > 0:
                    counter -= 1
                    continue
                dx, dy = cx - prev[1], cy - prev[2]
                dist = math.hypot(dx, dy)
                if dist <= 1e-9:
                    continue
                v_acc += dist * vscale
                k = (width * slot_scale) / (dist + dist)
                side = (-dy * k) * right + (dx * k) * up
                pair = (center, side, v_acc)
                if prev_pair is not None:
                    a_center, a_side, a_v = prev_pair
                    b_center, b_side, b_v = pair
                    quad = (a_center - a_side, a_center + a_side,
                            b_center + b_side, b_center - b_side)
                    rgba = (max(0.0, min(1.0, p.r)), max(0.0, min(1.0, p.g)),
                            max(0.0, min(1.0, p.b)), max(0.0, min(1.0, p.a)))
                    uv = ((1.0, a_v), (0.0, a_v), (0.0, b_v), (1.0, b_v))
                    _append_quad(positions, colors, uvs, quad, uv, rgba)
                prev_pair = pair
                prev = (center, cx, cy)
                counter = step
        if not positions:
            return None
        return DrawBatch(
            effect=getattr(effect, "name", "?") or "?",
            texture=texture, blend=blend,
            pos=np.asarray(positions, dtype=np.float32),
            rgba=np.asarray(colors, dtype=np.float32),
            uv=np.asarray(uvs, dtype=np.float32), kind="ribbon")

    def _mesh_batch(self, state, slot_m, texture, blend):
        effect = state.effect
        name = getattr(effect, "mesh", "") or ""
        if not name:
            self.mesh_missing.add("<no-mesh-slot>")
            return None
        data = self.mesh_cache.mesh(name)
        if data is None:
            self.mesh_missing.add(os.path.basename(_normalise_dds_name(name)))
            return None
        (verts, normals, uv, tri, c_diff, c_lum, spec_tex, env_tex,
         c_spec, c_env, family, env_mask_tex) = data
        try:
            axis_type = int(self._effect_field(effect, "axis_type", 0))
        except Exception:
            axis_type = 0
        # R_anim = D3DXMatrixRotationYawPitchRoll(effect+0x1920/24/28); the three
        # dwords are raw IEEE-754 read as radians with no unit conversion
        # (ptb-format §11.10-H; the shipped corpus is all zero = identity).
        ram = np.eye(3)
        try:
            yaw = _f32_bits(self._effect_field(effect, "effect_rot0", 0))
            pitch = _f32_bits(self._effect_field(effect, "effect_rot1", 0))
            roll = _f32_bits(self._effect_field(effect, "effect_rot2", 0))
            if yaw or pitch or roll:
                ram = np.asarray(_rot_yaw_pitch_roll(yaw, pitch, roll),
                                 dtype=np.float64)
        except Exception:
            ram = np.eye(3)
        rot3 = np.asarray(slot_m, dtype=np.float64)[:3, :3]
        positions = []
        colors = []
        uvs = []
        normals_out = []
        for p in state.particles:
            if not (p.flags & 1):
                continue
            # Engine: S = diag(size, size2, size, 1); size2 is the Y axis.
            # slot_m already carries the slot scale, so do not multiply it here.
            sx = abs(p.size) / 512.0
            sy = abs(getattr(p, "size2", p.size)) / 512.0
            sz = abs(p.size) / 512.0
            theta = float(p.rot) * math.pi / 32768.0
            r_axis = _mesh_rotation(axis_type, theta)
            if r_axis is None:
                self.axis_notes.add("type5-axis%d:%s" % (
                    axis_type, getattr(effect, "name", "?") or "?"))
                r_axis = np.eye(3)
            r3 = ram @ np.asarray(r_axis, dtype=np.float64)
            scale_vec = np.array((sx, sy, sz))
            local = (verts * scale_vec) @ r3 + np.array((p.px, p.py, p.pz))
            # Normal transform: inverse-transpose of the full instance matrix
            # M = diag(scale) * R_anim * R_axis * slot_rotation (row-vector).
            m3 = np.diag(scale_vec) @ r3 @ rot3
            try:
                n_mat = np.linalg.inv(m3).T
            except np.linalg.LinAlgError:
                n_mat = r3 @ rot3
            n_local = normals @ n_mat
            length = np.linalg.norm(n_local, axis=1, keepdims=True)
            n_local = n_local / np.where(length == 0.0, 1.0, length)
            homogeneous = np.concatenate(
                (local, np.ones((len(local), 1), dtype=np.float64)), axis=1)
            world = homogeneous @ slot_m
            world = world[:, :3]
            base_rgba = np.array((max(0.0, min(1.0, p.r)), max(0.0, min(1.0, p.g)),
                                  max(0.0, min(1.0, p.b)), max(0.0, min(1.0, p.a))))
            for a, b, c in tri:
                for index in (int(a), int(b), int(c)):
                    positions.append(tuple(world[index]))
                    # The per-pixel mesh shader applies the material family; the
                    # vertex colour only carries the particle RGBA.
                    colors.append(tuple(base_rgba))
                    normals_out.append(tuple(n_local[index]))
                    uvs.append((float(uv[index][0]), float(uv[index][1])))
        if not positions:
            return None
        return DrawBatch(
            effect=getattr(effect, "name", "?") or "?",
            texture=texture, blend=blend,
            pos=np.asarray(positions, dtype=np.float32),
            rgba=np.asarray(colors, dtype=np.float32),
            uv=np.asarray(uvs, dtype=np.float32),
            kind="mesh",
            notes=("mesh-instance=engine-mesh-material",
                   "mesh-family=%s" % (family or "unknown")),
            normal=np.asarray(normals_out, dtype=np.float32),
            spec_texture=spec_tex, env_texture=env_tex,
            env_mask_texture=env_mask_tex,
            material=(tuple(c_diff), tuple(c_lum), tuple(c_spec),
                      tuple(c_env), family))

    @staticmethod
    def _effect_field(effect, name, default=0):
        try:
            value = effect.get_field(name)
        except Exception:
            return default
        return default if value is None else value

    _camera_ref = None

    def particle_counts(self) -> tuple[int, int]:
        if self.sim is None:
            return 0, 0
        records = 0
        alive = 0
        for state in self.sim.effects:
            records += len(state.particles)
            alive += sum(1 for p in state.particles if p.flags & 1)
        return records, alive

    def centroid(self) -> tuple[float, float, float] | None:
        if self.sim is None:
            return None
        m = self.slot_matrix()
        total = np.zeros(3, dtype=np.float64)
        count = 0
        for state in self.sim.effects:
            for p in state.particles:
                if not (p.flags & 1):
                    continue
                total += (np.array((p.px, p.py, p.pz, 1.0)) @ m)[:3]
                count += 1
        if not count:
            return None
        return tuple(float(v) for v in (total / count))

    def missing_map_ids(self) -> list[int]:
        if self.sim is None:
            return []
        out: set[int] = set()
        for state in self.sim.effects:
            _ok, _approx, miss = ptb_sim.scan_ids(state.effect)
            out |= set(miss)
        return sorted(out)

    def status(self) -> list[str]:
        """Status tokens mandated by spec §13.3 (no silent empty frame)."""
        lines: list[str] = []
        if self.selected is None:
            lines.append("ptb=none")
            if self.sim_error:
                lines.append(self.sim_error)
            return lines
        slot = self.selected
        lines.append("slot=%s bone=%d pos=(%.4g,%.4g,%.4g) rot=(%.4g,%.4g,%.4g) "
                     "scale=%.4g" % (slot.key, slot.bone,
                                     slot.pos[0], slot.pos[1], slot.pos[2],
                                     slot.rot[0], slot.rot[1], slot.rot[2],
                                     slot.scale))
        if self.sim is None:
            lines.append("ptb=%s" % (self.ptb_name or "-"))
            if self.sim_error:
                lines.append(self.sim_error)
            return lines
        records, alive = self.particle_counts()
        blend = "-"
        if self.sim.effects:
            blend = blend_label(effect_blend_triple(self.sim.effects[0]))
        lines.append("ptb=%s particles=%d live=%d blend=%s"
                     % (self.ptb_name, records, alive, blend))
        lines.append(SLOT_TRANSFORM_TOKEN)
        lines.append(SLOT_TRANSFORM_RULE)
        lines.append("ptb-pass=post-model-no-clear")
        lines.append("host-mesh=bind-pose:%s" % (getattr(self.host_mesh, "path", "-"),))
        if self.ptb_source:
            lines.append("ptb-source=%s" % (self.ptb_source,))
        if slot.kind == "slot":
            for row in self.rows:
                if row.slot == slot.slot and row.warnings:
                    lines.append("slot-warning=%s" % ";".join(row.warnings))
        if any(self._fx_scale(state.effect) for state in self.sim.effects):
            lines.append("effect-scaling=module+0x1a0=1.0")
        if self.clamped:
            lines.append("ptb-clamped:particles>%d" % self.max_particles)
        missing = self.missing_map_ids()
        if missing:
            lines.append("MISSING:%s" % ",".join("0x%02X" % i for i in missing))
        if self.sim.missing_host:
            lines.append("NEEDS-HOST:%s"
                         % ",".join("0x%02X" % i for i in sorted(self.sim.missing_host)))
        if self.mesh_missing:
            lines.append("NEEDS-MESH:%s" % ",".join(sorted(self.mesh_missing)))
        if self.axis_notes:
            lines.append("MISSING-AXIS:%s" % ",".join(sorted(self.axis_notes)))
        if self.unknown_types:
            lines.append("MISSING-TYPE:%s"
                         % ",".join(str(t) for t in sorted(self.unknown_types)))
        if self.sim.approx_notes:
            lines.append("APPROX:%s" % ",".join(sorted(self.sim.approx_notes)))
        if self.sim.unresolved:
            lines.append("MISSING-EFFECT:%s" % ",".join(sorted(self.sim.unresolved)))
        textures = sorted({_normalise_dds_name(getattr(s.effect, "tex", "") or "")
                           for s in self.sim.effects
                           if _normalise_dds_name(getattr(s.effect, "tex", "") or "")})
        missing_tex = []
        for name in textures:
            key = name.lower()
            known = self._texture_exists.get(key)
            if known is None:
                known = self.texture_resolver.resolve_bytes(name) is not None
                self._texture_exists[key] = known
            if not known:
                self.missing_textures.add(key)
                missing_tex.append(name)
        if missing_tex:
            lines.append("MISSING-TEX:%s" % ",".join(missing_tex))
        return lines

    def release(self) -> None:
        self.sim = None
        self.selected = None


def effect_texture_names(preview: PtbPreview) -> list[str]:
    """Texture names referenced by the active sim (for the GPU texture cache)."""
    if preview.sim is None:
        return []
    names = []
    for state in preview.sim.effects:
        name = _normalise_dds_name(getattr(state.effect, "tex", "") or "")
        if name and name not in names:
            names.append(name)
    return names
