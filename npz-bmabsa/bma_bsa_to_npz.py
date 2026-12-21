#!/usr/bin/env python3
"""
BMA(+BSA) -> NPZ lossless exporter.

Spec: the format notes

  自有格式块: 读取器 (bms_reader.read_bms / bsa_io.read_bsa) 原样数值,
  禁止任何坐标/缩放/空间转换 (Ry180 共轭 / 除 75 / render-space / slot->global)。

  可选 --smpl-h: 派生 SMPL-H 52 关节兼容块 (HY-Motion load_npz 消费)。
  契约依据 「可选 SMPL-H 兼容块」节 + 插件
  hymotion/utils/retarget_fbx.py 的 load_npz (URL 见 spec 留痕)。

依赖: 仅 numpy。读取器为纯 stdlib。

CLI: python bma_bsa_to_npz.py <model.bma> <out.npz> [--bsa <anim.bsa>] [--smpl-h]
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bms_reader import read_bms
from bsa_io import read_bsa


# ---------------------------------------------------------------------------
# 自有格式块
# ---------------------------------------------------------------------------

def _bma_arrays(mesh):
    """Convert read_bms dict -> flat numpy arrays (spec BMA 必填键)."""
    skel = mesh["skeleton"]
    groups = mesh["groups"]
    verts = mesh["verts"]

    out = {
        "version": np.uint32(mesh["version"]),
        "flags": np.uint32(mesh["flags"]),
        "adaptive": np.bool_(mesh["adaptive"]),
        "mainscale": np.float32(mesh["mainscale"]),
        "is_bma": np.bool_(mesh["is_bma"]),
    }

    nv = len(verts)
    if nv:
        out["verts_pos"] = np.asarray([v["pos"] for v in verts], dtype=np.float32)
        out["verts_normal"] = np.asarray([v["normal"] for v in verts], dtype=np.float32)
        out["verts_uv"] = np.asarray([v["uv"] for v in verts], dtype=np.float32)
        bones = np.full((nv, 4), 255, dtype=np.uint8)
        for i, v in enumerate(verts):
            b = v["bones"]
            bones[i, :len(b)] = b
        out["verts_bones"] = bones
        out["verts_weights"] = np.asarray([v["weights"] for v in verts], dtype=np.uint32)
    else:
        out["verts_pos"] = np.zeros((0, 3), dtype=np.float32)
        out["verts_normal"] = np.zeros((0, 3), dtype=np.float32)
        out["verts_uv"] = np.zeros((0, 2), dtype=np.float32)
        out["verts_bones"] = np.zeros((0, 4), dtype=np.uint8)
        out["verts_weights"] = np.zeros((0,), dtype=np.uint32)

    out["indices"] = np.asarray(mesh["indices"], dtype=np.uint16)

    if groups:
        out["group_vfmt"] = np.asarray([g[0] for g in groups], dtype=np.uint32)
        out["group_mat_id"] = np.asarray([g[1] for g in groups], dtype=np.uint32)
        out["group_idx_off"] = np.asarray([g[2] for g in groups], dtype=np.uint32)
        out["group_idx_sz"] = np.asarray([g[3] for g in groups], dtype=np.uint32)
        out["group_vert_off"] = np.asarray([g[4] for g in groups], dtype=np.uint32)
        out["group_bones_per_vert"] = np.asarray([g[5] for g in groups], dtype=np.uint32)
        out["group_bone_remap"] = np.asarray([g[6] for g in groups], dtype=np.uint8)
    else:
        for k in ("group_vfmt", "group_mat_id", "group_idx_off", "group_idx_sz",
                  "group_vert_off", "group_bones_per_vert"):
            out[k] = np.zeros((0,), dtype=np.uint32)
        out["group_bone_remap"] = np.zeros((0, 16), dtype=np.uint8)

    nb = len(skel)
    if skel:
        out["bone_names"] = np.array([b[0] for b in skel], dtype=np.str_)
        out["parents"] = np.asarray([b[1] for b in skel], dtype=np.int32)
        out["bone_v_start"] = np.asarray([b[2] for b in skel], dtype=np.float32)
        out["bone_v_end"] = np.asarray([b[3] for b in skel], dtype=np.float32)
        out["bone_bs_center"] = np.asarray([b[4] for b in skel], dtype=np.float32)
        out["bone_bs_range"] = np.asarray([b[5] for b in skel], dtype=np.float32)
        out["bone_flags"] = np.asarray([b[6] for b in skel], dtype=np.uint32)
        out["bind_matrices"] = np.asarray([b[7] for b in skel], dtype=np.float32)
    else:
        out["bone_names"] = np.array([], dtype=np.str_)
        out["parents"] = np.zeros((0,), dtype=np.int32)
        for k in ("bone_v_start", "bone_v_end", "bone_bs_center"):
            out[k] = np.zeros((0, 3), dtype=np.float32)
        out["bone_bs_range"] = np.zeros((0,), dtype=np.float32)
        out["bone_flags"] = np.zeros((0,), dtype=np.uint32)
        out["bind_matrices"] = np.zeros((0, 16), dtype=np.float32)

    tex = mesh["tex_names"]
    out["tex_names"] = np.array(tex, dtype=np.str_) if tex else np.array([], dtype=np.str_)

    out["mesh_skel_count"] = np.uint32(nb)
    return out


def _bsa_arrays(header, frames):
    """Convert read_bsa (header, frames) -> flat numpy arrays (spec BSA 可选键).

    frames[f][b] = (pos, quat) (bsa_io._read_bones:44-54).
    """
    fc = header["frame_count"]
    bc = header["bone_count"]
    quats = np.zeros((fc, bc, 4), dtype=np.float32)
    poss = np.zeros((fc, bc, 3), dtype=np.float32)
    for f, frame in enumerate(frames):
        for b, (pos, quat) in enumerate(frame):
            quats[f, b] = quat
            poss[f, b] = pos
    return {
        "bsa_version_packed": np.uint32(header["version_packed"]),
        "bsa_frame_count": np.uint32(fc),
        "bsa_bone_count": np.uint32(bc),
        "anim_quats": quats,
        "anim_positions": poss,
    }


# ---------------------------------------------------------------------------
# 可选 SMPL-H 兼容块 (--smpl-h)
# ---------------------------------------------------------------------------

# 22 身体关节顺序与 load_npz 的 names 前 22 项一致 (retarget_fbx.py)。
SMPLH_NAMES_22 = [
    "Pelvis", "L_Hip", "R_Hip", "Spine1", "L_Knee", "R_Knee", "Spine2",
    "L_Ankle", "R_Ankle", "Spine3", "L_Foot", "R_Foot", "Neck", "L_Collar",
    "R_Collar", "Head", "L_Shoulder", "R_Shoulder", "L_Elbow", "R_Elbow",
    "L_Wrist", "R_Wrist",
]

# 22 身体关节 -> 游戏骨名 (bip01 命名; -H 节映射表)。
SMPLH_BONE_MAP = [
    "bip01 pelvis",       # Pelvis
    "bip01 l thigh",      # L_Hip
    "bip01 r thigh",      # R_Hip
    "bip01 spine",        # Spine1
    "bip01 l calf",       # L_Knee
    "bip01 r calf",       # R_Knee
    "bip01 spine1",       # Spine2
    "bip01 l foot",       # L_Ankle
    "bip01 r foot",       # R_Ankle
    "bip01 spine2",       # Spine3
    "bip01 l foot",       # L_Foot (无脚趾, 复用 foot)
    "bip01 r foot",       # R_Foot
    "bip01 neck",         # Neck
    "bip01 l clavicle",   # L_Collar
    "bip01 r clavicle",   # R_Collar
    "bip01 head",         # Head
    "bip01 l upperarm",   # L_Shoulder
    "bip01 r upperarm",   # R_Shoulder
    "bip01 l forearm",    # L_Elbow
    "bip01 r forearm",    # R_Elbow
    "bip01 l hand",       # L_Wrist
    "bip01 r hand",       # R_Wrist
]

# SMPL-H mean (relaxed) hand pose, 顺序 index,middle,pinky,ring,thumb (retarget_fbx.py
# LEFT_HAND_MEAN_AA / RIGHT_HAND_MEAN_AA, 45 = 15 关节 x 3 rotvec)。
SMPLH_LEFT_HAND_MEAN_AA = np.array([
    0.1117,  0.0429, -0.4164,  0.1088, -0.0660, -0.7562, -0.0964, -0.0909,
    -0.1885, -0.1181,  0.0509, -0.5296, -0.1437,  0.0552, -0.7049, -0.0192,
    -0.0923, -0.3379, -0.4570, -0.1963, -0.6255, -0.2147, -0.0660, -0.5069,
    -0.3697, -0.0603, -0.0795, -0.1419, -0.0859, -0.6355, -0.3033, -0.0579,
    -0.6314, -0.1761, -0.1321, -0.3734,  0.8510,  0.2769, -0.0915, -0.4998,
    0.0266,  0.0529,  0.5356,  0.0460, -0.2774])
SMPLH_RIGHT_HAND_MEAN_AA = np.array([
    0.1117, -0.0429,  0.4164,  0.1088,  0.0660,  0.7562, -0.0964,  0.0909,
    0.1885, -0.1181, -0.0509,  0.5296, -0.1437, -0.0552,  0.7049, -0.0192,
    0.0923,  0.3379, -0.4570,  0.1963,  0.6255, -0.2147,  0.0660,  0.5069,
    -0.3697,  0.0603,  0.0795, -0.1419,  0.0859,  0.6355, -0.3033,  0.0579,
    0.6314, -0.1761,  0.1321,  0.3734,  0.8510, -0.2769,  0.0915, -0.4998,
    -0.0266, -0.0529,  0.5356, -0.0460,  0.2774])

# SMPL-H 22 身体关节的父索引 (load_npz parents 数组前 22 项)。
# 注意: 与游戏层级不同 (如 L_Hip 在游戏里父骨是 bip01 spine, 在 SMPL-H 里是 Pelvis),
# 因此 rot6d 必须重算为相对 SMPL-H 父的局部旋转。
SMPLH_PARENTS_22 = np.array([-1, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 9, 9,
                             12, 13, 14, 16, 17, 18, 19], dtype=np.int32)

# 手部关节在 SMPL-H 52 中的父索引 (load_npz parents 数组, 22..51)。
# 每指 3 节: 首节父 = 腕(20/21), 后两节父 = 前节。
SMPLH_HAND_OFFSETS = {
    "L": (20, 22),  # (wrist_smpl_idx, first_hand_idx); L_Hand=22..36
    "R": (21, 37),  # R_Hand=37..51
}
HAND_SEG_LEN = 0.05  # v1 名义手指段长(游戏单位); 指序几何验证留待后续 (spec 留痕)


def _rotvec_to_mat(rv):
    """Rotvec -> 3x3 rotation matrix (rodrigues, 无 scipy 依赖)."""
    angle = np.linalg.norm(rv)
    if angle < 1e-12:
        return np.eye(3)
    ax = rv / angle
    K = np.array([[0, -ax[2], ax[1]],
                  [ax[2], 0, -ax[0]],
                  [-ax[1], ax[0], 0]], dtype=np.float64)
    return np.eye(3) + np.sin(angle) * K + (1.0 - np.cos(angle)) * (K @ K)


def _quat_to_mat(q):
    """Quaternion (x,y,z,w) -> 3x3 rotation matrix (标准列向量约定)."""
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)


def _mat_to_rot6d(m):
    """3x3 旋转矩阵 -> 6D 表示 (与 retarget_fbx.py rot6d_to_matrix_np 互逆)."""
    return m[:, :2].flatten()


def _fk_frames(quats, poss, parents):
    """逐帧列向量 FK (world[i] = world[parent] @ Q_local[i]).

    返回 (world_rot, world_pos), 均为 (F, B, 3, 3) / (F, B, 3)。
    约定对齐 load_npz 的 FK: world[i] = world[parent] @ rot_mats[i]
    (retarget_fbx.py), 与引擎 child-first 行向量合成互为转置, 物理位置不变。
    """
    fc, bc = quats.shape[0], quats.shape[1]
    world_rot = np.zeros((fc, bc, 3, 3), dtype=np.float64)
    world_pos = np.zeros((fc, bc, 3), dtype=np.float64)
    for f in range(fc):
        for i in range(bc):
            q = quats[f, i]
            p = poss[f, i]
            r = _quat_to_mat(q)
            par = parents[i]
            if par < 0:
                world_rot[f, i] = r
                world_pos[f, i] = p
            else:
                world_rot[f, i] = world_rot[f, par] @ r
                world_pos[f, i] = world_pos[f, par] + world_rot[f, par] @ p
    return world_rot, world_pos


def _mean_hand_world(wrist_pos, wrist_world_R, hand_rotvecs, seg_len):
    """mean hand pose 手部 15 关节世界位置 (v1 占位: 腕 + 名义段长 FK)."""
    rots = np.stack([_rotvec_to_mat(rv) for rv in hand_rotvecs])  # (15,3,3) 局部旋转
    world_pos = np.zeros((15, 3), dtype=np.float64)
    world_R = np.zeros((15, 3, 3), dtype=np.float64)
    for i in range(15):
        seg = i % 3
        if seg == 0:
            R_parent = wrist_world_R
            ppos = wrist_pos
        else:
            R_parent = world_R[i - 1]
            ppos = world_pos[i - 1]
        world_R[i] = R_parent @ rots[i]
        world_pos[i] = ppos + world_R[i] @ np.array([seg_len, 0.0, 0.0])
    return world_pos


def _smplh_arrays(mesh, quats, poss):
    """生成 SMPL-H 52 关节兼容块 (spec 可选 SMPL-H 节)。"""
    skel = mesh["skeleton"]
    parents = np.array([b[1] for b in skel], dtype=np.int32)
    name2idx = {b[0]: i for i, b in enumerate(skel)}

    idx = [name2idx.get(n) for n in SMPLH_BONE_MAP]
    missing = [n for n, i in zip(SMPLH_BONE_MAP, idx) if i is None]
    if missing:
        raise ValueError(f"缺少 SMPL-H 22 骨映射所需骨骼: {missing}")

    world_rot, world_pos = _fk_frames(quats, poss, parents)

    fc = quats.shape[0]
    root_i = idx[0]
    kps = np.zeros((fc, 52, 3), dtype=np.float32)
    for j, gi in enumerate(idx):
        kps[:, j, :] = world_pos[:, gi, :] - world_pos[:, root_i, :]
    transl = world_pos[:, root_i, :].astype(np.float32)

    # 22 身体关节局部旋转 6D: 相对 SMPL-H 父的局部旋转 (load_npz 的 rot_mats),
    # 使 load_npz FK (world[i] = world[parent] @ rot_mats[i]) 精确复现游戏世界旋转。
    rot6d = np.zeros((fc, 22, 6), dtype=np.float32)
    for j in range(22):
        m = world_rot[:, idx[j], :, :]
        pj = SMPLH_PARENTS_22[j]
        if pj >= 0:
            m = np.linalg.inv(world_rot[:, idx[pj], :, :]) @ m
        for f in range(fc):
            rot6d[f, j] = _mat_to_rot6d(m[f])

    root_mat = world_rot[:, root_i, :, :].astype(np.float32)

    # 手部 30 关节 (mean hand pose 占位): 位置 = 腕 + mean FK, 旋转由 load_npz 注入
    l_wrist_i = idx[SMPLH_NAMES_22.index("L_Wrist")]
    r_wrist_i = idx[SMPLH_NAMES_22.index("R_Wrist")]
    for side, (wrist_smpl, first_h) in SMPLH_HAND_OFFSETS.items():
        hand_rotvecs = (SMPLH_LEFT_HAND_MEAN_AA if side == "L"
                        else SMPLH_RIGHT_HAND_MEAN_AA).reshape(15, 3)
        gi = l_wrist_i if side == "L" else r_wrist_i
        for f in range(fc):
            hpos = _mean_hand_world(world_pos[f, gi], world_rot[f, gi],
                                    hand_rotvecs, HAND_SEG_LEN)
            kps[f, first_h:first_h + 15, :] = (hpos - world_pos[f, root_i])

    return {
        "smplh_keypoints3d": kps,
        "smplh_transl": transl,
        "smplh_rot6d": rot6d,
        "smplh_root_rotations_mat": root_mat,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model", help="input model .bma")
    ap.add_argument("out", help="output .npz")
    ap.add_argument("--bsa", default=None, help="optional animation .bsa")
    ap.add_argument("--smpl-h", action="store_true",
                    help="append SMPL-H 52-joint block (needs --bsa)")
    args = ap.parse_args()

    if args.smpl_h and not args.bsa:
        print("[warn] --smpl-h 需要 --bsa, 忽略 SMPL-H 块", file=sys.stderr)
        args.smpl_h = False

    mesh = read_bms(args.model)
    arrays = _bma_arrays(mesh)

    if args.bsa:
        header, frames = read_bsa(args.bsa)
        arrays.update(_bsa_arrays(header, frames))
        if args.smpl_h:
            arrays.update(_smplh_arrays(mesh, arrays["anim_quats"], arrays["anim_positions"]))

    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    np.savez_compressed(args.out, **arrays)
    print(f"wrote {args.out} ({len(arrays)} keys)")


if __name__ == "__main__":
    main()