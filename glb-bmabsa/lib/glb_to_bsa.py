#!/usr/bin/env python3
"""
GLB/glTF animation → BSA Converter — pure stdlib Python.

Reads glTF animation channels from a GLB/glTF file and produces a
King's Bounty: Crossworlds ``.bsa`` file (v2.0), mirroring
``fbx_to_bsa.py`` production conventions EXACTLY.

Usage:
 python glb_to_bsa.py anim.glb model.bma output.bsa [options]

Options:
 --game-scale N Position divisor (default 0.75 — glTF METRES; FBX cm
 path uses 75, so 75/100 = 0.75 gives identical game
 units; ).
 --fps N Frame rate for sampling (default 30).

Conventions mirrored from the FBX path :
 - Per-frame per-bone locals: S=diag(1,1,-1) conjugation quat(-qx,-qy,qz,qw),
 pos(tx/gs, ty/gs, -tz/gs). (2026-09-28 RH→LH mirror; helper shared with
 fbx_to_bsa.)
 - 3 dummy identities prepended (Scene Root / rootdummy / bone01).
 - BSA v2.0 (version_lo=0, version_hi=2, no trail).
 - Bone-name matching: BMA names ↔ glTF node names (direct, then reverse
 of the pipeline renames, then ``mixamorig:`` prefix fallback).

glTF animation sampling
=======================
Channels reference a sampler (input = time accessor, output = per-key
value, interpolation LINEAR/STEP). The per-node LOCAL TRS from the
channels is composed through the glTF node hierarchy (including, for
Blender-exported files, an Armature root node that carries the Z-up→Y-up
rotation + cm→m scale) to obtain per-frame WORLD matrices in glTF Y-up
metres. BSA locals are then derived as
``local = world[child] × inv(world[parent])`` (root real bone uses its own
world) — see and
. 2026-08-07 variant D: the root bone ×100
is ADAPTIVE — Blender-exported roots carry rs≈0.01 in the world rotation
block (→ ×100 to recover the FBX cm frame), bma_to_glb variant D /
mesh2motion roots are rs≈1.0 all-metre (→ no ×100).

glTF quaternions are (x,y,z,w); the engine convention is also (x,y,z,w).
CUBICSPLINE samplers are approximated with LINEAR (PRD open question;
documented limitation — Mixamo exports LINEAR/STEP after Blender
conversion).
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
from typing import Dict, List, Optional, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bsa_io import write_bsa
from glb_reader import (
    GlbError,
    read_glb,
    read_acc,
    read_scalar_times,
    node_names,
)

# Reuse the FBX path's conjugation helpers + BMA skeleton reader.
from fbx_to_bsa import (
    _conjugate_quat,
    _conjugate_pos,
    _read_bma_skeleton,
)


# ── Quaternion / matrix helpers ─────────────────────────────────────


def _quat_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _quat_to_mat(q: Tuple[float, float, float, float]) -> List[float]:
    """Quaternion (x,y,z,w) → 4x4 row-major rotation matrix (16 floats)."""
    x, y, z, w = q
    xx, xy, xz = x * x, x * y, x * z
    yy, yz, zz = y * y, y * z, z * z
    wx, wy, wz = w * x, w * y, w * z
    return [
        1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy), 0.0,
        2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx), 0.0,
        2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy), 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat_mul(a: List[float], b: List[float]) -> List[float]:
    """4x4 row-major matrix multiply: a × b (16 floats each)."""
    out = [0.0] * 16
    for r in range(4):
        for c in range(4):
            s = 0.0
            for k in range(4):
                s += a[r * 4 + k] * b[k * 4 + c]
            out[r * 4 + c] = s
    return out


def _mat4_inv(m: List[float]) -> List[float]:
    """Invert a 4x4 matrix (row-major 16 floats). Pure stdlib adjugate."""
    a = m
    b00 = a[5]*a[10]*a[15] + a[6]*a[11]*a[13] + a[7]*a[9]*a[14] - a[5]*a[11]*a[14] - a[6]*a[9]*a[15] - a[7]*a[10]*a[13]
    b01 = a[1]*a[11]*a[14] + a[2]*a[9]*a[15] + a[3]*a[10]*a[13] - a[1]*a[10]*a[15] - a[2]*a[11]*a[13] - a[3]*a[9]*a[14]
    b02 = a[1]*a[6]*a[15] + a[2]*a[7]*a[13] + a[3]*a[5]*a[14] - a[1]*a[7]*a[14] - a[2]*a[5]*a[15] - a[3]*a[6]*a[13]
    b03 = a[1]*a[7]*a[10] + a[2]*a[5]*a[11] + a[3]*a[6]*a[9] - a[1]*a[6]*a[11] - a[2]*a[7]*a[9] - a[3]*a[5]*a[10]
    b10 = a[4]*a[11]*a[14] + a[6]*a[8]*a[15] + a[7]*a[10]*a[12] - a[4]*a[10]*a[15] - a[6]*a[11]*a[12] - a[7]*a[8]*a[14]
    b11 = a[0]*a[10]*a[15] + a[2]*a[11]*a[12] + a[3]*a[8]*a[14] - a[0]*a[11]*a[14] - a[2]*a[8]*a[15] - a[3]*a[10]*a[12]
    b12 = a[0]*a[7]*a[14] + a[2]*a[4]*a[15] + a[3]*a[6]*a[12] - a[0]*a[6]*a[15] - a[2]*a[7]*a[12] - a[3]*a[4]*a[14]
    b13 = a[0]*a[6]*a[11] + a[2]*a[7]*a[8] + a[3]*a[4]*a[10] - a[0]*a[7]*a[10] - a[2]*a[4]*a[11] - a[3]*a[6]*a[8]
    b20 = a[4]*a[9]*a[15] + a[5]*a[11]*a[12] + a[7]*a[8]*a[13] - a[4]*a[11]*a[13] - a[5]*a[8]*a[15] - a[7]*a[9]*a[12]
    b21 = a[0]*a[11]*a[13] + a[1]*a[8]*a[15] + a[3]*a[9]*a[12] - a[0]*a[9]*a[15] - a[1]*a[11]*a[12] - a[3]*a[8]*a[13]
    b22 = a[0]*a[5]*a[15] + a[1]*a[7]*a[12] + a[3]*a[4]*a[13] - a[0]*a[7]*a[13] - a[1]*a[4]*a[15] - a[3]*a[5]*a[12]
    b23 = a[0]*a[7]*a[9] + a[1]*a[4]*a[11] + a[3]*a[5]*a[8] - a[0]*a[5]*a[11] - a[1]*a[7]*a[8] - a[3]*a[4]*a[9]
    b30 = a[4]*a[10]*a[13] + a[5]*a[8]*a[14] + a[6]*a[9]*a[12] - a[4]*a[9]*a[14] - a[5]*a[10]*a[12] - a[6]*a[8]*a[13]
    b31 = a[0]*a[9]*a[14] + a[1]*a[10]*a[12] + a[2]*a[8]*a[13] - a[0]*a[10]*a[13] - a[1]*a[8]*a[14] - a[2]*a[9]*a[12]
    b32 = a[0]*a[6]*a[13] + a[1]*a[4]*a[14] + a[2]*a[5]*a[12] - a[0]*a[5]*a[14] - a[1]*a[6]*a[12] - a[2]*a[4]*a[13]
    b33 = a[0]*a[5]*a[10] + a[1]*a[6]*a[8] + a[2]*a[4]*a[9] - a[0]*a[6]*a[9] - a[1]*a[4]*a[10] - a[2]*a[5]*a[8]
    det = a[0]*b00 + a[1]*b10 + a[2]*b20 + a[3]*b30
    if abs(det) < 1e-12:
        return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    inv_det = 1.0 / det
    return [
        b00*inv_det, b01*inv_det, b02*inv_det, b03*inv_det,
        b10*inv_det, b11*inv_det, b12*inv_det, b13*inv_det,
        b20*inv_det, b21*inv_det, b22*inv_det, b23*inv_det,
        b30*inv_det, b31*inv_det, b32*inv_det, b33*inv_det,
    ]


def _mat_to_quat_trans(m: List[float]) -> Tuple[Tuple[float, float, float],
                                                 Tuple[float, float, float, float]]:
    """Extract (pos, quat) from a 4x4 row-major matrix.

 COLUMN-vector convention: translation at [3,7,11] (glTF world/local
 matrices). Quaternion extraction mirrors mathutils_lite.Matrix4.
 """
    tx, ty, tz = m[3], m[7], m[11]
    r00, r01, r02 = m[0], m[1], m[2]
    r10, r11, r12 = m[4], m[5], m[6]
    r20, r21, r22 = m[8], m[9], m[10]
    trace = r00 + r11 + r22
    if trace > 0.0:
        s = 0.5 / math.sqrt(trace + 1.0)
        qw = 0.25 / s
        qx = (r21 - r12) * s
        qy = (r02 - r20) * s
        qz = (r10 - r01) * s
    else:
        if r00 > r11 and r00 > r22:
            s = 2.0 * math.sqrt(1.0 + r00 - r11 - r22)
            qw = (r21 - r12) / s
            qx = 0.25 * s
            qy = (r01 + r10) / s
            qz = (r02 + r20) / s
        elif r11 > r22:
            s = 2.0 * math.sqrt(1.0 + r11 - r00 - r22)
            qw = (r02 - r20) / s
            qx = (r01 + r10) / s
            qy = 0.25 * s
            qz = (r12 + r21) / s
        else:
            s = 2.0 * math.sqrt(1.0 + r22 - r00 - r11)
            qw = (r10 - r01) / s
            qx = (r02 + r20) / s
            qy = (r12 + r21) / s
            qz = 0.25 * s
    # Normalise
    n = math.sqrt(qx*qx + qy*qy + qz*qz + qw*qw)
    if n > 1e-9:
        qx, qy, qz, qw = qx/n, qy/n, qz/n, qw/n
    return (tx, ty, tz), (qx, qy, qz, qw)


# ── glTF animation extraction ──────────────────────────────────────


def _node_rest_local(gltf: dict, node: dict) -> List[float]:
    """Static node local matrix (row-major 16 floats, COLUMN-vector layout:
 translation at [3,7,11])."""
    if node.get("matrix"):
        flat = node["matrix"]
        # glTF matrix is column-major: flat[c*4+r] = M[r][c]
        m = [0.0] * 16
        for r in range(4):
            for c in range(4):
                m[r * 4 + c] = float(flat[c * 4 + r])
        return m
    t = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    tr = node.get("translation", [0, 0, 0])
    rot = node.get("rotation", [0, 0, 0, 1])
    sc = node.get("scale", [1, 1, 1])
    rm = _quat_to_mat((float(rot[0]), float(rot[1]), float(rot[2]), float(rot[3])))
    s = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    s[0] = float(sc[0]); s[5] = float(sc[1]); s[10] = float(sc[2])
    m = _mat_mul(rm, s)  # R·S
    # Translation at column 3 (indices [3,7,11]) — column-vector convention
    m[3] = float(tr[0]); m[7] = float(tr[1]); m[11] = float(tr[2])
    return m


def _sample_channel(gltf: dict, buf: bytes, sampler: dict, path: str,
                    time: float) -> Optional[Tuple[float, ...]]:
    """Sample a glTF channel at *time* (seconds). LINEAR default,
 STEP supported, CUBICSPLINE approximated with LINEAR. *path* is the
 target path ('translation'/'rotation'/'scale') — quaternions use SLERP."""
    interp = sampler.get("interpolation", "LINEAR")
    times = read_scalar_times(gltf, sampler["input"], buf)
    output = read_acc(gltf, sampler["output"], buf)
    if not times:
        return None

    # CUBICSPLINE: glTF stores 3×count output elements per key
    # (in-tangent, VALUE, out-tangent). We approximate with LINEAR on the
    # VALUE elements only (the documented PRD limitation) — reading
    # output[lo]/output[hi] directly would sample tangent vectors, silently
    # corrupting the result.
    cubic = interp == "CUBICSPLINE"
    out_stride = 3 if cubic else 1
    out_off = 1 if cubic else 0

    if time <= times[0]:
        return tuple(float(v) for v in output[out_off])
    if time >= times[-1]:
        return tuple(float(v) for v in output[out_stride * (len(times) - 1) + out_off])
    lo, hi = 0, len(times) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if times[mid] <= time:
            lo = mid
        else:
            hi = mid
    t0, t1 = times[lo], times[hi]
    if t1 <= t0:
        return tuple(float(v) for v in output[out_stride * lo + out_off])
    if interp == "STEP":
        return tuple(float(v) for v in output[out_stride * lo + out_off])

    f = (time - t0) / (t1 - t0)
    a = output[out_stride * lo + out_off]
    b = output[out_stride * hi + out_off]

    # Quaternion channels: SLERP with shortest-path sign handling, matching
    # the engine's D3DXQuaternionSlerp (and ufbx's evaluate). Component-wise
    # lerp+normalize is WRONG when consecutive keys are nearly antipodal
    # (sign flip) — it produces a degenerate intermediate quaternion.
    # glTF LINEAR rotation interpolation is defined as slerp in practice;
    # the raw component lerp only coincides for small angles.
    if path == "rotation" and len(a) >= 4 and len(b) >= 4:
        ax, ay, az, aw = (float(a[0]), float(a[1]), float(a[2]), float(a[3]))
        bx, by, bz, bw = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        dot = ax*bx + ay*by + az*bz + aw*bw
        if dot < 0.0:
            bx, by, bz, bw = -bx, -by, -bz, -bw
            dot = -dot
        if dot > 0.9995:
            # Nearly parallel — linear interp + normalize (safe)
            qx = ax + (bx - ax) * f
            qy = ay + (by - ay) * f
            qz = az + (bz - az) * f
            qw = aw + (bw - aw) * f
        else:
            theta = math.acos(min(1.0, max(-1.0, dot)))
            sin_theta = math.sin(theta)
            if abs(sin_theta) < 1e-9:
                return tuple(float(v) for v in a)
            wa = math.sin((1.0 - f) * theta) / sin_theta
            wb = math.sin(f * theta) / sin_theta
            qx = wa * ax + wb * bx
            qy = wa * ay + wb * by
            qz = wa * az + wb * bz
            qw = wa * aw + wb * bw
        n = math.sqrt(qx*qx + qy*qy + qz*qz + qw*qw)
        if n > 1e-9:
            qx, qy, qz, qw = qx/n, qy/n, qz/n, qw/n
        return (qx, qy, qz, qw)

    # Linear channels (translation/scale): component lerp
    vals = [float(a[i]) + (float(b[i]) - float(a[i])) * f
            for i in range(min(len(a), len(b)))]
    return tuple(vals)


def build_node_channels(gltf: dict, buf: bytes
                        ) -> Tuple[Dict[int, dict], float, float]:
    """Group animation channels by node → {path: (sampler,...)}.

 Returns (channels_by_node, duration, t0) where duration = last key time
 − first key time and t0 = earliest key time across all samplers.
 Blender's glTF export shifts the imported FBX key grid by +1 frame
 (keys at t=0.0417..5.2083 for the FBX's native 0..5.1667), so sampling
 on ``t0 + k/fps`` reproduces the FBX path's ``t = k/fps`` grid.
 """
    anims = gltf.get("animations", [])
    if not anims:
        raise GlbError("No animations found in GLB")
    anim = anims[0]
    channels = anim.get("channels", [])
    samplers = anim.get("samplers", [])
    if not channels:
        raise GlbError("Animation has no channels")

    by_node: Dict[int, dict] = {}
    t_min = None
    t_max = 0.0
    for ch in channels:
        node = ch["target"]["node"]
        path = ch["target"]["path"]
        sampler = samplers[ch["sampler"]]
        by_node.setdefault(node, {})[path] = sampler
        t = read_scalar_times(gltf, sampler["input"], buf)
        if t:
            t_min = min(t_min, t[0]) if t_min is not None else t[0]
            t_max = max(t_max, t[-1])
    t0 = t_min if t_min is not None else 0.0
    return by_node, t_max - t0, t0


def _local_at(gltf: dict, buf: bytes, node: dict,
              channels: Dict[str, dict], time: float) -> List[float]:
    """Animated local matrix for *node* at *time* (row-major 16 floats).

 Uses animation channels for translation/rotation/scale when present,
 else the node's static TRS (rest pose). *channels* is the resolved
 ``{path: sampler}`` dict for this node.
 """
    # Start from static
    t = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    tr = node.get("translation", [0, 0, 0])
    rot = node.get("rotation", [0, 0, 0, 1])
    sc = node.get("scale", [1, 1, 1])

    if "translation" in channels:
        val = _sample_channel(gltf, buf, channels["translation"], "translation", time)
        if val and len(val) >= 3:
            tr = val
    if "rotation" in channels:
        val = _sample_channel(gltf, buf, channels["rotation"], "rotation", time)
        if val and len(val) >= 4:
            rot = val
    if "scale" in channels:
        val = _sample_channel(gltf, buf, channels["scale"], "scale", time)
        if val and len(val) >= 3:
            sc = val

    rm = _quat_to_mat((float(rot[0]), float(rot[1]), float(rot[2]), float(rot[3])))
    s = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    s[0] = float(sc[0]); s[5] = float(sc[1]); s[10] = float(sc[2])
    m = _mat_mul(rm, s)
    # Column-vector convention: translation at column 3 ([3,7,11])
    m[3] = float(tr[0]); m[7] = float(tr[1]); m[11] = float(tr[2])
    return m


def extract_gltf_worlds(gltf: dict, buf: bytes, fps: float,
                        node_channels: Dict[int, dict], duration: float,
                        t0: float = 0.0
                        ) -> Tuple[List[str], List[List[List[float]]],
                                   List[List[List[float]]], int]:
    """Compute per-frame LOCAL and WORLD matrices for every node.

 Returns ``(node_names, locals_per_frame, worlds_per_frame, frame_count)``
 where each entry is a 16-float row-major matrix (COLUMN-vector
 convention, translation at [3,7,11]). Locals come from the animation
 channels (node TRS); worlds are composed parent-first. Sampled on a
 uniform grid ``t = t0 + k/fps`` (t0 = earliest GLB key time, so the
 grid matches the FBX path's ``t = k/fps`` evaluation).
 """
    names = node_names(gltf)
    nodes = gltf.get("nodes", [])
    n = len(nodes)
    children_map: Dict[int, int] = {}
    for i, node in enumerate(nodes):
        for ch in node.get("children", []):
            children_map[ch] = i

    frame_count = int(math.floor(duration * fps)) + 1
    locals_all: List[List[List[float]]] = []
    worlds_all: List[List[List[float]]] = []
    for k in range(frame_count):
        t = t0 + k / fps
        local = []
        for i, node in enumerate(nodes):
            chans = node_channels.get(i, {})
            m = _local_at(gltf, buf, node, chans, t)
            local.append(m)
        world = [None] * n

        def compute_world(i: int) -> List[float]:
            if world[i] is not None:
                return world[i]
            p = children_map.get(i)
            if p is None:
                world[i] = local[i]
            else:
                # glTF / column-vector convention: world = parent × local
                world[i] = _mat_mul(compute_world(p), local[i])
            return world[i]

        for i in range(n):
            compute_world(i)
        locals_all.append(local)
        worlds_all.append(world)
    return names, locals_all, worlds_all, frame_count


# ── Bone-name matching ─────────────────────────────────────────────


def _reverse_mesh2motion(tb: str) -> Optional[str]:
    """Reverse of glb_to_bma._normalize_mesh2motion_name.

 ``L UpperArm`` → ``upperarm_l``, ``R UpperArm`` → ``upperarm_r``,
 ``L LowerArm`` → ``lowerarm_l``, ``L Thigh`` → ``thigh_l``, etc.
 Returns None when *tb* is not a ``L/R <Base>`` pipeline name.
 """
    parts = tb.split(None, 1)
    if len(parts) != 2 or parts[0] not in ("L", "R"):
        return None
    side = parts[0].lower()
    base = parts[1]
    # CamelCase → snake_case: "UpperArm" → "upper_arm" → then "upperarm_l"
    # (mesh2motion writes the base without the underscore, e.g.
    # ``upperarm_l``, ``lowerarm_l``, ``upperleg_l`` — so strip underscores).
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", base).lower().replace("_", "")
    return snake + "_" + side


def build_name_map(bma_names: List[str], gltf_names: List[str]
                   ) -> Dict[str, Optional[str]]:
    """Map BMA bone names → glTF node names.

 Matching order :
 1. exact
 2. ``mixamorig:`` prefix fallback
 3. reverse of the Mixamo pipeline renames (``L UpperArm``→``LeftArm``)
 4. reverse of the mesh2motion renames (``L UpperArm``→``upperarm_l``)
 — a mesh2motion GLB whose nodes keep ``upperarm_l`` names must
 still map, otherwise the bone silently becomes identity ("T-pose"
 masking a mapping failure).
 """
    name_map: Dict[str, Optional[str]] = {}
    for tb in bma_names:
        if tb in gltf_names:
            name_map[tb] = tb
        elif ("mixamorig:" + tb) in gltf_names:
            name_map[tb] = "mixamorig:" + tb
        else:
            rev = None
            rev_map = {
                "L UpperArm": "LeftArm", "R UpperArm": "RightArm",
                "L Thigh": "LeftUpLeg", "R Thigh": "RightUpLeg",
            }
            for new_sfx, orig_sfx in rev_map.items():
                if tb.endswith(new_sfx):
                    rev = tb[:-len(new_sfx)] + orig_sfx
                    break
            candidates = []
            if rev:
                candidates.append(rev)
            msm = _reverse_mesh2motion(tb)
            if msm:
                candidates.append(msm)
            matched = None
            for cand in candidates:
                if cand in gltf_names:
                    matched = cand
                    break
                if ("mixamorig:" + cand) in gltf_names:
                    matched = "mixamorig:" + cand
                    break
            name_map[tb] = matched
    return name_map


# ── Main ───────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert GLB/glTF animation to KB:CW BSA (v2.0)",
    )
    parser.add_argument("glb", help="Input animation GLB/glTF")
    parser.add_argument("skeleton", help="BMA file (.bma) — bone names/count")
    parser.add_argument("output", help="Output BSA file")
    parser.add_argument("--game-scale", type=float, default=None,
                        help="Explicit position divisor. If omitted, an auto value is "
                             "used (see --auto-scale / --bma-ref-scale).")
    parser.add_argument("--auto-scale", default=None, metavar="REF_BMA",
                        help="cross-rig SIZE ref only (same-rig skeleton required): "
                             "gs = GLB mesh Yspan / ref BMA head v_end Y "
                             "(same formula as `glb_to_bma --auto-scale`). Use when the "
                             "paired BMA was also made with `--auto-scale REF`. "
                             "This selects the *size* reference only — it does NOT "
                             "retarget an animation from a different skeleton; for that "
                             "use `npz_to_bsa`. "
                             "Model size is then multiplied by --auto-scale-factor.")
    parser.add_argument("--auto-scale-factor", type=float, default=1.0,
                        help="Post-auto model-size multiplier (default 1.0; may be <1). "
                             "gs /= factor, so 2.0 makes the model 2x larger.")
    parser.add_argument("--bma-ref-scale", type=float, default=None,
                        help="SAME-RIG auto: gs = (input mesh Yspan / paired BMA mesh "
                             "Yspan) / factor — model size = BMA size x factor (factor 1.0 "
                             "= exactly match the paired BMA). DEFAULT when neither "
                             "--game-scale nor --auto-scale is given (factor 1.0).")
    parser.add_argument("--fps", type=float, default=30.0,
                        help="Frame rate (default 30)")
    parser.add_argument("--allow-rig-mismatch", action="store_true", default=False,
                        help="Write anyway when the same-rig guard detects a skeleton "
                             "mismatch (share of disagreeing bone lengths above 20 percent). This "
                             "legacy path transplants the source locals verbatim and does "
                             "NOT retarget, so the result will be wrong unless you really "
                             "know the two skeletons agree. Use npz_to_bsa instead.")
    args = parser.parse_args()

    if not args.skeleton.lower().endswith(".bma"):
        print("[error] Only .bma skeleton source supported", file=sys.stderr)
        sys.exit(1)
    print(f"[info] Reading skeleton from BMA: {args.skeleton}")
    all_names = _read_bma_skeleton(args.skeleton)
    full_count = len(all_names)
    real_names = all_names[3:]
    print(f"[info] Skeleton: {full_count} total ({len(real_names)} real + 3 dummies)")

    print(f"[info] Extracting animation from GLB: {args.glb}")
    try:
        gltf, buf = read_glb(args.glb)
    except GlbError as e:
        print(f"[error] Failed to parse GLB: {e}", file=sys.stderr)
        sys.exit(1)

    node_channels, duration, t0 = build_node_channels(gltf, buf)
    if duration <= 0:
        print("[error] Animation duration is zero", file=sys.stderr)
        sys.exit(1)

    gltf_names, locals_all, worlds_all, frame_count = extract_gltf_worlds(
        gltf, buf, args.fps, node_channels, duration, t0)
    print(f"[info] Frames: {frame_count}, FPS: {args.fps}, "
          f"Duration: {duration:.3f}s, Animated nodes: {len(node_channels)}")

    # Build node-index lookup + hierarchy for local derivation
    nodes = gltf.get("nodes", [])
    children_map: Dict[int, int] = {}
    for i, node in enumerate(nodes):
        for ch in node.get("children", []):
            children_map[ch] = i
    name_to_idx = {gltf_names[i]: i for i in range(len(gltf_names))}

    # BMA bone → glTF node index
    name_map = build_name_map(real_names, gltf_names)
    mapped = sum(1 for v in name_map.values() if v is not None)
    print(f"[info] Bone name matching: {mapped}/{len(real_names)} mapped")
    unmatched = [k for k, v in name_map.items() if v is None]
    if unmatched:
        # HARD ERROR, not a warning: an unmapped bone silently becomes an
        # identity local in the BSA → a "T-pose" BSA that MASKs the mapping
        # failure (the skeleton renders but never animates). The user must
        # see this loudly. (The 3 dummy bones are already stripped; the
        # Taunt fixture maps 65/65.)
        print(f"  [error] Unmatched bones: {unmatched[:20]}"
              f"{'...' if len(unmatched) > 20 else ''}", file=sys.stderr)
        print("  [error] Refusing to write a BSA with unmapped bones "
              "(would silently produce a T-pose). Fix the BMA/GLB name "
              "mismatch or use bone_name_convert.py.", file=sys.stderr)
        sys.exit(1)

    real_node_idx = []
    for tb in real_names:
        g = name_map.get(tb)
        real_node_idx.append(name_to_idx.get(g) if g is not None else -1)

    real_names_set = set(real_names)
    mapped_gltf_names = set()
    for tb in real_names:
        g = name_map.get(tb)
        if g is not None:
            mapped_gltf_names.add(g)
    mapped_node_indices = {name_to_idx[g] for g in mapped_gltf_names
                           if g in name_to_idx}

    # Build conjugated frames. The glTF animation CHANNELS carry each
    # node's parent-relative local TRS — the same quantity the FBX path's
    # ufbx_evaluate_transform returns. Blender's export keeps bone/anim
    # values in the FBX's native cm frame (the armature node carries the
    # cm→m scale 0.01 and the Z-up→Y-up rotation), so the channel locals
    # already match the FBX locals and are conjugated + divided by
    # game_scale exactly like fbx_to_bsa.
    #
    # The ROOT real bone (Hips) is a child of the Armature node in
    # Blender-exported GLB (or the scene root itself in bma_to_glb variant
    # D / mesh2motion output) but of dummy bone01 (identity) in the engine
    # hierarchy. Its channel local is relative to that parent — we must
    # use its WORLD (which folds the parent transform in) so the engine's
    # composition reproduces the FBX world. Other bones' parents are real
    # bones, so channel locals are used directly. The ×100 below is
    # adaptive: rs≈0.01 (Blender Armature bake) → ×100; rs≈1.0 (all-metre
    # variant D / mesh2motion) → no ×100.
    if args.game_scale is not None:
        gs = args.game_scale
        print(f"[info] --game-scale={gs:.4f} (explicit)")
    elif args.auto_scale:
        from auto_game_scale import compute_game_scale, source_head_y_from_bma
        _h = source_head_y_from_bma(args.auto_scale)
        gs = compute_game_scale(args.glb, _h) / args.auto_scale_factor
        print(f"[info] auto (cross-rig): ref head Y={_h:.4f}, "
              f"x factor {args.auto_scale_factor:g} -> --game-scale={gs:.4f}")
    else:
        from auto_game_scale import same_rig_game_scale, target_mesh_yspan
        _f = args.bma_ref_scale if args.bma_ref_scale is not None else 1.0
        gs = same_rig_game_scale(target_mesh_yspan(args.glb), args.skeleton) / _f
        print(f"[info] auto (same-rig BMA ref): input/BMA mesh x factor {_f:g} "
              f"-> --game-scale={gs:.4f}")
    frames = []
    for f_idx in range(frame_count):
        locals_m = locals_all[f_idx]
        worlds = worlds_all[f_idx]
        frame_bones = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)) for _ in range(3)]
        for ni, nidx in enumerate(real_node_idx):
            if nidx < 0:
                frame_bones.append(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
                continue
            parent = children_map.get(nidx)
            parent_is_real = (parent is not None
                              and parent in mapped_node_indices)
            if parent_is_real:
                # Normal bone: channel local is parent-relative (cm frame),
                # identical to the FBX local
                local_m = locals_m[nidx]
            else:
                # Root real bone: use its WORLD. The world translation is
                # in glTF metres. For Blender-exported GLB the world also
                # folds in the Armature cm→m scale 0.01 (baked into the
                # rotation block) — multiply by 100 to recover the FBX cm
                # frame so the game_scale (75, FBX cm) applies uniformly.
                # 2026-08-07 variant D: the ×100 is ADAPTIVE. Detect
                # whether the root world rotation block carries the Blender
                # 0.01 bake (rs≈0.01) vs. no scale (rs≈1.0 — bma_to_glb
                # variant D / mesh2motion all-metre output). The
                # renormalisation (÷rs) is unconditional (a no-op at
                # rs≈1.0) so the extracted quaternion is always a pure
                # rotation (mirrors glb_to_bma._ibm_to_wb).
                local_m = list(worlds[nidx])
                c0 = math.sqrt(local_m[0]*local_m[0] + local_m[4]*local_m[4] + local_m[8]*local_m[8])
                c1 = math.sqrt(local_m[1]*local_m[1] + local_m[5]*local_m[5] + local_m[9]*local_m[9])
                c2 = math.sqrt(local_m[2]*local_m[2] + local_m[6]*local_m[6] + local_m[10]*local_m[10])
                rs = (c0 + c1 + c2) / 3.0
                if rs > 1e-9:
                    for i in (0, 1, 2, 4, 5, 6, 8, 9, 10):
                        local_m[i] /= rs
                if abs(rs - 0.01) < 0.05:
                    # Blender export (Armature 0.01 baked into the root
                    # world rotation block) → recover the FBX cm frame ×100.
                    local_m[3] *= 100.0
                    local_m[7] *= 100.0
                    local_m[11] *= 100.0
                # else: rs≈1.0 (bma_to_glb variant D / mesh2motion,
                # metres) — no ×100; the metre translation is divided by
                # game_scale (0.75 for variant D GLB) below exactly like
                # every other bone.
            pos, quat = _mat_to_quat_trans(local_m)
            cq = _conjugate_quat(quat)
            cp = _conjugate_pos(pos)
            cp = (cp[0] / gs, cp[1] / gs, cp[2] / gs)
            frame_bones.append((cp, cq))
        frames.append(frame_bones)

    # Same-rig guard (2026-10-20) — parity with the in-tree pipeline module.
    # Contract: the pipeline contract "续（2026-10-20，legacy 同 rig 契约 + 守卫）" (c)/(e);
    # criterion: the BSA format notes "同 rig 判据：逐骨'局部平移比 + 离群占比'".
    from same_rig_guard import enforce as _enforce_same_rig
    if not _enforce_same_rig(args.skeleton, frames[0],
                             srclabel=os.path.basename(args.glb),
                             allow_mismatch=args.allow_rig_mismatch):
        sys.exit(1)

    header = {
        "version_lo": 0,
        "version_hi": 2,
        "label_anim_header": 0x00146521,
        "reserved": 0,
        "bone_count": full_count,
    }
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    write_bsa(args.output, header, frames)
    file_size = os.path.getsize(args.output)
    print(f"[ok] Wrote {args.output}: {len(frames)} frames, "
          f"{full_count} bones ({file_size} bytes)")


if __name__ == "__main__":
    main()
