#!/usr/bin/env python3
"""
Direct FBX → BSA converter (pure Python, no Blender).

Reads a Mixamo animation FBX and BMA file, outputs BSA animation file
in King's Bounty: Crossworlds format (v2.0).

Coordinate system: Ry180 共轭约定（2026-07-30）。
FBX locals 通过 ufbx_evaluate_transform 完整求值（含 PreRotation），
写出前做 Ry180 共轭：quat (-qx,qy,-qz,qw), pos (-tx/gs,ty/gs,-tz/gs)。

Usage::
    python scripts/fbx_to_bsa.py animation.fbx model.bma output.bsa \\
        [--game-scale 75] [--fps 30]

Algorithm:
    1. Parse FBX via ufbx_adapter (evaluated frames with PreRotation)
    2. Apply Ry180 conjugation: quat(-qx,qy,-qz,qw), pos(-tx/gs,ty/gs,-tz/gs)
    3. Build per-frame data: 3 dummy identities + conjugated real bones
    4. Write BSA via bsa_io.write_bsa()
"""

import argparse
import os
import struct
import sys
from typing import Dict, List, Optional, Tuple

from bsa_io import write_bsa

# ── Conjugation helpers (Ry180 similarity transform) ──────────────────


def _conjugate_quat(q: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Apply Ry180 conjugation to a quaternion: (qx,qy,qz,qw) → (-qx,qy,-qz,qw).

    This is the quaternion form of R·q·R where R = Ry180.
    For a unit quaternion representing rotation, this conjugates the rotation
    by 180° around Y: X and Z axes are flipped.
    """
    return (-q[0], q[1], -q[2], q[3])


def _conjugate_pos(pos: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Apply Ry180 conjugation to a position: (tx,ty,tz) → (-tx,ty,-tz)."""
    return (-pos[0], pos[1], -pos[2])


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

    # 2. Extract per-frame evaluated locals from FBX via ufbx
    print(f"[info] Extracting evaluated frames from FBX: {args.fbx}")
    from ufbx_adapter import extract_evaluated_frames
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
    name_map: Dict[str, Optional[str]] = {}
    for tb in real_names:
        if tb in fbx_bone_names:
            name_map[tb] = tb
        else:
            mm_name = "mixamorig:" + tb
            if mm_name in fbx_bone_names:
                name_map[tb] = mm_name
            else:
                # Try reverse rename
                rev_map = {
                    "L UpperArm": "LeftArm", "R UpperArm": "RightArm",
                    "L Thigh": "LeftUpLeg", "R Thigh": "RightUpLeg",
                }
                rev = None
                for new_sfx, orig_sfx in rev_map.items():
                    if tb.endswith(new_sfx):
                        rev = tb[:-len(new_sfx)] + orig_sfx
                        break
                if rev and rev in fbx_bone_names:
                    name_map[tb] = rev
                elif rev and ("mixamorig:" + rev) in fbx_bone_names:
                    name_map[tb] = "mixamorig:" + rev
                else:
                    name_map[tb] = None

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
