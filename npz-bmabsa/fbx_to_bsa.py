#!/usr/bin/env python3
"""
Direct FBX → BSA converter (pure Python, no Blender).

Reads a Mixamo animation FBX and BMA file, outputs BSA animation file
in King's Bounty: Crossworlds format (v2.0).

Coordinate system: Ry180 共轭约定（2026-07-30）。
FBX locals 通过完整求值（含 PreRotation、cubic/AUTO-tangent 插值）得到，
写出前做 Ry180 共轭：quat (-qx,qy,-qz,qw), pos (-tx/gs,ty/gs,-tz/gs)。

> **2026-08-03（08-03-restore-legacy-fbx-reader）**: 默认求值端为纯 Python
> ``fbx_reader.fbx_evaluate``（ufbx_evaluate_transform 语义的 py 移植）。
> ``--ufbx`` 为 dev-only 对照 flag（调用 ``fbx_to_json.exe`` 的 C 侧
> ``node_evaluated``）；gui/ 副本已移除该 flag。

Usage::
    python fbx_to_bsa.py animation.fbx model.bma output.bsa \\
        [--game-scale 75] [--fps 30]

Algorithm:
    1. Parse FBX via pure-python fbx_evaluate (evaluated frames with PreRotation)
    2. Apply Ry180 conjugation: quat(-qx,qy,-qz,qw), pos(-tx/gs,ty/gs,-tz/gs)
    3. Build per-frame data: 3 dummy identities + conjugated real bones
    4. Write BSA via bsa_io.write_bsa()
"""

import argparse
import math
import os
import struct
import sys
from typing import Dict, List, Optional, Tuple

import numpy as np

from bsa_io import write_bsa

# ── Constants ──────────────────────────────────────────────────────────
FBX_KTIME_PER_SEC = 46186158000.0  # FBX 2010+ ktime ticks per second

# ── Conjugation helpers (Ry180 similarity transform) ──────────────────


def _conjugate_quat(q: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Apply S=diag(1,1,-1) conjugation to a quaternion: (qx,qy,qz,qw) → (-qx,-qy,qz,qw).

    This is the quaternion form of R·q·R where R = Ry180.
    For a unit quaternion representing rotation, this conjugates the rotation
    by 180° around Y: X and Z axes are flipped.
    """
    return (-q[0], -q[1], q[2], q[3])


def _conjugate_pos(pos: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Apply S=diag(1,1,-1) conjugation to a position: (tx,ty,tz) → (tx,ty,-tz)."""
    return (pos[0], pos[1], -pos[2])


def _quat_mul(a, b):
    """Multiply two quaternions (x,y,z,w)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _euler_to_quaternion(x_deg: float, y_deg: float, z_deg: float) -> Tuple[float, float, float, float]:
    """Convert Euler XYZ (degrees) to quaternion (x,y,z,w)."""
    cx = math.cos(math.radians(x_deg) * 0.5)
    sx = math.sin(math.radians(x_deg) * 0.5)
    cy = math.cos(math.radians(y_deg) * 0.5)
    sy = math.sin(math.radians(y_deg) * 0.5)
    cz = math.cos(math.radians(z_deg) * 0.5)
    sz = math.sin(math.radians(z_deg) * 0.5)
    qx = sx * cy * cz - cx * sy * sz
    qy = cx * sy * cz + sx * cy * sz
    qz = cx * cy * sz - sx * sy * cz
    qw = cx * cy * cz + sx * sy * sz
    return (qx, qy, qz, qw)


# ── Curve Sampling (linear helper used by v_bsa_verify path) ─────────


def _sample_curve(times: np.ndarray, values: np.ndarray, ktime: int) -> float:
    """Linear interpolation at *ktime* (FBX ktime units)."""
    if len(times) == 0:
        return 0.0
    if ktime <= times[0]:
        return float(values[0])
    if ktime >= times[-1]:
        return float(values[-1])
    idx = int(np.searchsorted(times, ktime, side="right") - 1)
    idx = max(0, min(idx, len(times) - 2))
    t0 = float(times[idx])
    t1 = float(times[idx + 1])
    v0 = float(values[idx])
    v1 = float(values[idx + 1])
    if t1 == t0:
        return v0
    t = (ktime - t0) / (t1 - t0)
    return v0 * (1.0 - t) + v1 * t


# ── Animation curve extraction (pure-python; v_bsa_verify compat) ─────


def extract_curves(fbx_path: str) -> Tuple:
    """Parse FBX and extract all animation curves (pure-python fbx_reader).

    Restored 2026-08-03 for ``v_bsa_verify.py`` (v_bsa_verify.py:28
    imports ``extract_curves``/``_match_bone_names``/``FBX_KTIME_PER_SEC``).

    Returns a 5-tuple:
        ``(interp, bone_curves, duration_sec, min_ktime, rest_pose_positions)``

    where:
        - ``interp``: ``FBXInterpreter`` with skeleton pre-extracted
        - ``bone_curves[bone_name]`` = ``{ 'translate': [X, Y, Z], 'rotate': [X, Y, Z] }``
          with each axis ``Optional[Tuple[ktimes_ndarray, values_ndarray]]``
        - ``duration_sec``: total animation duration
        - ``min_ktime``: start time in FBX ktime units
        - ``rest_pose_positions[bone_name]``: LOCAL (parent-relative) position
    """
    from fbx_reader.fbx_parse import parse
    from fbx_reader.fbx_interpreter import FBXInterpreter
    from fbx_reader.fbx_evaluate import extract_animation_curves

    print(f"[info] Parsing FBX: {fbx_path}")
    root_elem, fbx_version = parse(fbx_path)
    interp = FBXInterpreter(root_elem, fbx_version)
    interp.extract_skeleton()

    bone_curves_raw, time_begin, time_end = extract_animation_curves(interp)
    duration_sec = time_end - time_begin
    min_ktime = int(time_begin * FBX_KTIME_PER_SEC)

    bone_curves: Dict[str, Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]]] = {}
    for bname, props in bone_curves_raw.items():
        curves: Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]] = {
            "translate": [None, None, None],
            "rotate": [None, None, None],
        }
        for pname, axes in props.items():
            key = None
            if pname == "Lcl Translation":
                key = "translate"
            elif pname == "Lcl Rotation":
                key = "rotate"
            if key is None:
                continue
            for ai, c in enumerate(axes):
                if c is not None and c.keys:
                    ktimes = np.array([int(k["time"] * FBX_KTIME_PER_SEC) for k in c.keys],
                                      dtype=np.int64)
                    values = np.array([k["value"] for k in c.keys], dtype=np.float32)
                    curves[key][ai] = (ktimes, values)
        if any(c is not None for c in curves["translate"]) or any(c is not None for c in curves["rotate"]):
            bone_curves[bname] = curves

    # Rest-pose LOCAL (parent-relative) positions from world bind matrices
    rest_pose_positions: Dict[str, Tuple[float, float, float]] = {}
    skel = interp._skeleton
    if skel:
        for bone in skel.bones:
            m = bone.bind_matrix_world
            wx, wy, wz = m[3], m[7], m[11]
            p = bone.parent_idx
            if p >= 0 and p < len(skel.bones):
                pm = skel.bones[p].bind_matrix_world
                dx, dy, dz = wx - pm[3], wy - pm[7], wz - pm[11]
                lx = pm[0] * dx + pm[4] * dy + pm[8] * dz
                ly = pm[1] * dx + pm[5] * dy + pm[9] * dz
                lz = pm[2] * dx + pm[6] * dy + pm[10] * dz
            else:
                lx, ly, lz = wx, wy, wz
            rest_pose_positions[bone.name] = (lx, ly, lz)

    print(f"[info] Extracted curves for {len(bone_curves)} bones, duration={duration_sec:.3f}s")
    return interp, bone_curves, duration_sec, min_ktime, rest_pose_positions


# ── Bone Name Matching ────────────────────────────────────────────────

# Reverse of fbx_to_bma._normalize_bone_name (Mixamo ← pipeline rename)
_REVERSE_BONE_RENAME = {
    "L UpperArm": "LeftArm",
    "R UpperArm": "RightArm",
    "L Thigh": "LeftUpLeg",
    "R Thigh": "RightUpLeg",
}


def _match_bone_names(
    target_names: List[str],
    fbx_bone_names: List[str],
) -> Dict[str, Optional[str]]:
    """Build mapping ``target_name → FBX_bone_name``.

    Matching priority:
        1. Exact match
        2. ``mixamorig:{target}`` if target lacks prefix
        3. Reverse pipeline rename (``L UpperArm`` → ``LeftArm`` etc.)
        4. None (unmatched)
    """
    fbx_set = set(fbx_bone_names)
    name_map: Dict[str, Optional[str]] = {}

    for tb in target_names:
        if tb in fbx_set:
            name_map[tb] = tb
            continue
        mm_name = "mixamorig:" + tb
        if mm_name in fbx_set:
            name_map[tb] = mm_name
            continue
        rev = None
        for new_sfx, orig_sfx in _REVERSE_BONE_RENAME.items():
            if tb.endswith(new_sfx):
                rev = tb[:-len(new_sfx)] + orig_sfx
                break
        if rev and rev in fbx_set:
            name_map[tb] = rev
        elif rev and ("mixamorig:" + rev) in fbx_set:
            name_map[tb] = "mixamorig:" + rev
        else:
            name_map[tb] = None

    return name_map


# ── BMA Skeleton Reader ──────────────────────────────────────────────


def _read_bma_skeleton(bma_path: str) -> List[str]:
    """Read bone names from a BMA file's skeleton section."""
    with open(bma_path, "rb") as f:
        data = f.read()

    flags = struct.unpack_from("<I", data, 8)[0]
    adaptive = bool(flags & 0x20000000)
    pos = 12 if adaptive else 8
    pos += 4
    pos += 4  # skip Skeleton2 label
    bone_count = struct.unpack_from("<I", data, pos)[0]; pos += 4

    names = []
    for _ in range(bone_count):
        name_len = struct.unpack_from("<I", data, pos)[0]; pos += 4
        name = data[pos:pos + name_len].decode("utf-8", errors="replace"); pos += name_len
        pos += 1  # NUL
        pos += 4 + 12 + 12 + 12 + 4 + 4 + 64
        names.append(name)

    return names


# ── Main ───────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Direct FBX → BSA converter (pure Python, no Blender)."
    )
    parser.add_argument("fbx", help="Input animation FBX (e.g., Taunt.fbx)")
    parser.add_argument("skeleton", help="BMA file (.bma) — bone count/source")
    parser.add_argument("output", help="Output BSA file")
    parser.add_argument("--game-scale", type=float, default=75.0,
                        help="Position divisor (default 75 = FBX cm to game units)")
    parser.add_argument("--fps", type=float, default=30.0,
                        help="Frame rate (default 30)")
    parser.add_argument("--ufbx", action="store_true", default=False,
                        help="DEV-ONLY: use ufbx reader (fbx_to_json.exe C-side "
                             "node_evaluated) as a cross-check against the "
                             "pure-python fbx_evaluate (default). gui/ copies "
                             "drop this flag.")
    args = parser.parse_args()

    # 1. Read target bone list from BMA
    if not args.skeleton.lower().endswith(".bma"):
        print("[error] Only .bma skeleton source supported", file=sys.stderr)
        sys.exit(1)
    print(f"[info] Reading skeleton from BMA: {args.skeleton}")
    all_names = _read_bma_skeleton(args.skeleton)
    full_count = len(all_names)
    real_names = all_names[3:]
    print(f"[info] Skeleton: {full_count} total ({len(real_names)} real + 3 dummies)")

    # 2. Extract per-frame evaluated locals from FBX
    print(f"[info] Extracting evaluated frames from FBX: {args.fbx}")
    if args.ufbx:
        from ufbx_adapter import extract_evaluated_frames
    else:
        from fbx_reader.fbx_evaluate import extract_evaluated_frames
    skeleton, frame_data, duration_sec, fps_actual, prerotations = \
        extract_evaluated_frames(args.fbx, args.fps)

    fps = args.fps
    frame_count = len(frame_data)
    if frame_count == 0:
        print("[error] No animation frames found", file=sys.stderr)
        sys.exit(1)
    print(f"[info] Frames: {frame_count}, FPS: {fps}, "
          f"Duration: {duration_sec:.3f}s, "
          f"PreRotations: {len(prerotations)}")

    # 3. Build bone name map: BMA names → evaluated frame bone names
    fbx_bone_names = [b.name for b in skeleton.bones]
    name_map = _match_bone_names(real_names, fbx_bone_names)

    mapped = sum(1 for v in name_map.values() if v is not None)
    print(f"[info] Bone name matching: {mapped}/{len(real_names)} mapped")
    unmatched = [k for k, v in name_map.items() if v is None]
    if unmatched:
        print(f"  [warn] Unmatched bones: {unmatched[:10]}{'...' if len(unmatched) > 10 else ''}")

    # 4. Build conjugated frames
    gs = args.game_scale
    frames = []
    for f_idx in range(frame_count):
        # First 3 bones: dummy identities (conjugation preserves identity)
        frame_bones = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)) for _ in range(3)]

        for tb_name in real_names:
            fbx_name = name_map.get(tb_name)
            if fbx_name is None or fbx_name not in frame_data[f_idx]:
                frame_bones.append(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
                continue

            pos, quat = frame_data[f_idx][fbx_name]

            # Apply Ry180 conjugation + divide by game_scale
            cq = _conjugate_quat(quat)
            cp = _conjugate_pos(pos)
            cp = (cp[0] / gs, cp[1] / gs, cp[2] / gs)

            frame_bones.append((cp, cq))

        frames.append(frame_bones)

    # 5. Write BSA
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
    print(f"[ok] Wrote {args.output}: {len(frames)} frames, {full_count} bones ({file_size} bytes)")


if __name__ == "__main__":
    main()
