#!/usr/bin/env python3
"""npz_to_bsa.py — 把原版游戏动画(NPZ 自有格式)重定向到新模型骨架并输出 BSA。

契约: 「下游重定向契约」节。
纯计算(FK + 矩阵/四元数),不经过外部动画模型;依据 HY-Motion
`retarget_fbx.py:retarget_animation`(世界旋转 `t_rot = s_rot × inv(s_rest) × t_rest`、
根位置 proxy-bone)。

坐标空间: 引擎空间全程计算(npz 的 BSA/bind 本就引擎原生);目标 FBX/GLB rest
用 `R' = Rc·R·Rc`、`t' = Rc·t/gs` 转引擎空间,输出即引擎空间,无需末次共轭。

【2026-08-20/08-24 修复】引擎是 **D3D 行向量 child-first**: `W[i] = L[i] @ W[parent]`,
局部旋转 = `q2m(q).T`、平移在第 4 行。`_load_source` 用显式 child-first 行向量 FK
(非旧 parent-first `_fk_frames`);`_target_engine` 的 `R' = Rc·R^T·Rc`(行向量);
重定向加 aim 求解器 + L/R 互换 + 头/颈 look-at;`_retarget` 自顶向下 child-first
组装 `L_rot = WR[j] @ inv(W_rot[parent])`;输出无需 `_sigma4` 共轭。
"""
import argparse
import json
import math
import os
from collections import defaultdict

import numpy as np

from bma_bsa_to_npz import _quat_to_mat
from bone_name_convert import to_canonical_name
from bsa_io import write_bsa
from fbx_up_axis import up_to_y_matrix
from graft_part import graft_target_engine, load_graft, reject_part_adjust_args
from npz_pipeline import transfer as _tf

_RC = np.diag([1.0, 1.0, -1.0])  # Ry180 共轭 (Rc = diag(-1,1,-1))

ROOT_CANONICAL = "mixamorig:hips"
_FINGER_KEYWORDS = ("index", "middle", "ring", "pinky", "thumb", "toe", "finger")
_LIMB_KEYWORDS = ("upperarm", "forearm", "thigh", "calf", "shoulder", "elbow",
                  "knee", "shin", "lowerarm")
_HEIGHT_KEYWORDS = ("hips", "spine", "neck", "head", "arm", "leg", "foot", "ankle",
                    "knee", "shoulder", "elbow", "pelvis", "joint", "mixamo")


def _mat_to_quat(m):
    """3x3 旋转矩阵(列向量约定) -> 四元数 (x,y,z,w)。与 _quat_to_mat 互逆."""
    m = np.asarray(m, dtype=np.float64)
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        qw = 0.25 * s
        qx = (m[2, 1] - m[1, 2]) / s
        qy = (m[0, 2] - m[2, 0]) / s
        qz = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        qw = (m[2, 1] - m[1, 2]) / s
        qx = 0.25 * s
        qy = (m[0, 1] + m[1, 0]) / s
        qz = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        qw = (m[0, 2] - m[2, 0]) / s
        qx = (m[0, 1] + m[1, 0]) / s
        qy = 0.25 * s
        qz = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        qw = (m[1, 0] - m[0, 1]) / s
        qx = (m[0, 2] + m[2, 0]) / s
        qy = (m[1, 2] + m[2, 1]) / s
        qz = 0.25 * s
    n = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return (qx / n, qy / n, qz / n, qw / n)


def _rotation_between(a, b):
    """3x3 旋转 R 使 R @ a == b (列向量, Gram-Schmidt/Rodrigues, 同 solve_rotation_between_vectors).

    单位化 a,b; 平行返回 ±I(同向 I / 反向 180°), 否则 axis-angle。"""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    a = a / (np.linalg.norm(a) + 1e-12)
    b = b / (np.linalg.norm(b) + 1e-12)
    v = np.cross(a, b)
    c = float(np.dot(a, b))
    s = float(np.linalg.norm(v))
    if s < 1e-12:
        if c > 0.0:
            return np.eye(3)
        # 反向: 绕任一垂直于 a 的轴转 180°
        ax = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(ax) < 1e-6:
            ax = np.cross(a, [0.0, 1.0, 0.0])
        ax = ax / np.linalg.norm(ax)
        return 2.0 * np.outer(ax, ax) - np.eye(3)
    K = np.array([[0.0, -v[2], v[1]],
                  [v[2], 0.0, -v[0]],
                  [-v[1], v[0], 0.0]])
    return np.eye(3) + K + (K @ K) * ((1.0 - c) / (s * s))


def _swap_left_right(pairs, src_names, tgt_names):
    """L/R 互换: 目标 rig 经 Ry180 共轭生成,骨骼 L/R 相对源镜像。

    对源映射骨,若其 canonical 名带 Left/Right(肢体/手/指/肩/腿/脚),把目标骨改映到
    同 core 的**对侧**目标骨(源 Left → 目标 Right、源 Right → 目标 Left)。
    否则源 L 臂会映射到目标同名侧,导致目标手臂交叉(镜像世界)。
    """
    tgt_canon = {}
    for j, nm in enumerate(tgt_names):
        tgt_canon.setdefault(to_canonical_name(nm).lower(), j)
    new = dict(pairs)
    for i, j in list(pairs.items()):
        cl = to_canonical_name(src_names[i]).lower()
        if cl.startswith("mixamorig:left"):
            opp = "mixamorig:right" + cl[len("mixamorig:left"):]
        elif cl.startswith("mixamorig:right"):
            opp = "mixamorig:left" + cl[len("mixamorig:right"):]
        else:
            continue
        j_opp = tgt_canon.get(opp)
        if j_opp is not None:
            new[i] = j_opp
    return new


def _pairs_mirrored(src, tgt, pairs, min_votes=2):
    """检测源/目标骨架 chirality 是否镜像(2026-08-26)。

    对已映射且 canonical 带 Left/Right 的对, 多数票比较 rest 世界 x 符号:
    源 Left 骨 rest x 与其映射目标骨 rest x 异号 ⇒ 该对镜像。镜像票占多 ⇒ True,
    即"目标 rig 的 Right 占据源 Left 的世界侧", 配对应按世界侧换边。
    依据(实测): maria LeftHand rest x=-0.84 vs 源 bip01 l hand +0.62 (
    2026-08-20 条); 骑手腿 LeftUpLeg x=-0.129 vs bip02 l thigh +0.094 (08-26 条)。
    """
    agree = disagree = 0
    for i, j in pairs.items():
        cl = to_canonical_name(src["names"][i]).lower()
        if not (cl.startswith("mixamorig:left") or cl.startswith("mixamorig:right")):
            continue
        sx = float(src["rest_pos"][i][0])
        tx = float(tgt["rest_wpos"][j][0])
        if abs(sx) < 1e-6 or abs(tx) < 1e-6:
            continue
        if (sx > 0) == (tx > 0):
            agree += 1
        else:
            disagree += 1
    return disagree >= min_votes and disagree > agree


def _swap_pairs_lr_scoped(pairs, src_names, tgt_names, src_filter):
    """对满足 src_filter 的映射对做 Left/Right 换边(2026-08-26)。

    与 _swap_left_right 的区别: 目标侧只在 mixamorig:* 骨里找对侧 canonical,
    不会撞到复合目标里先出现的同 canonical 骨(如马 bip01 r thigh), 也不动
    filter 之外的层(马层精确名配对)。用于复合/骑马目标的骑手层。
    """
    tgt_by_canon = {}
    for j, nm in enumerate(tgt_names):
        if nm.lower().startswith("mixamorig:"):
            tgt_by_canon.setdefault(to_canonical_name(nm).lower(), j)
    out = dict(pairs)
    for i, j in pairs.items():
        if not src_filter(src_names[i]):
            continue
        cl = to_canonical_name(src_names[i]).lower()
        if cl.startswith("mixamorig:left"):
            opp = "mixamorig:right" + cl[len("mixamorig:left"):]
        elif cl.startswith("mixamorig:right"):
            opp = "mixamorig:left" + cl[len("mixamorig:right"):]
        else:
            continue
        j2 = tgt_by_canon.get(opp)
        if j2 is not None:
            out[i] = j2
    return out


def _weights_of(w):
    """Peel a packed skinning-weight DWORD into 4 bytes (low byte first)."""
    w = int(w)
    return [(w >> (8 * k)) & 0xff for k in range(4)]


def _weapon_cluster(verts_pos, verts_bones, verts_weights, indices, group_idx_off,
                    group_idx_sz, group_bone_remap, group_bones_per_vert,
                    parents, names, rest_pos, threshold=0.8):
    """Generic weapon-cluster detection (source NPZ / target FBX shared core).

    Conventions: vertex -> fragment via ``indices[off:off+sz]`` (NOT group_vert_off);
    dominant global bone per vertex via ``group_bone_remap`` (slot->global) with
    weights from ``verts_weights`` (low byte first); cluster = verts whose dominant
    bone == b; weapon bone = the cluster whose max spacing from ``rest_pos[b]``
    exceeds ``threshold`` (game units), preferring a hand/finger-descendant bone
    (via ``parents``), longest-extending wins.

    Returns ``(weapon_bone_idx, blade_world_rest, is_hand_descendent)`` or None.
    ``blade_world_rest`` = normalize(farthest cluster vertex - rest_pos[weapon]).
    """
    gset = [set(indices[int(group_idx_off[g]):int(group_idx_off[g]) + int(group_idx_sz[g])].tolist())
            for g in range(len(group_idx_off))]
    vert_dom = np.full(verts_pos.shape[0], -1, dtype=np.int32)
    for g in range(len(group_idx_off)):
        rm = group_bone_remap[g]
        bpv = int(group_bones_per_vert[g])
        for v in gset[g]:
            best, bw = -1, -1
            for s in range(bpv):
                ww = _weights_of(verts_weights[v])[s]
                if ww > bw:
                    bw, best = ww, int(verts_bones[v, s])
            if 0 <= best < len(rm):
                vert_dom[v] = int(rm[best])
    clust = defaultdict(list)
    for v in range(verts_pos.shape[0]):
        b = vert_dom[v]
        if b >= 0:
            clust[b].append(v)

    def hand_desc(b):
        nb_ = names[int(b)].lower()
        if (_is_hand_bone(nb_) or "finger" in nb_ or "thumb" in nb_):
            return True
        p = int(parents[b])
        while p >= 0:
            np_ = names[int(p)].lower()
            if (_is_hand_bone(np_) or "finger" in np_ or "thumb" in np_):
                return True
            p = int(parents[int(p)])
        return False

    cands = []
    for b, vs in clust.items():
        if not vs:
            continue
        dmax = float(np.linalg.norm(verts_pos[vs] - rest_pos[b], axis=1).max())
        if dmax > threshold:
            cands.append((b, dmax, hand_desc(b)))
    if not cands:
        return None
    hand_cands = [c for c in cands if c[2]]
    pick = hand_cands if hand_cands else cands
    weapon_bone = max(pick, key=lambda c: c[1])[0]
    vs = clust[weapon_bone]
    dmax = np.linalg.norm(verts_pos[vs] - rest_pos[weapon_bone], axis=1)
    farvi = vs[int(dmax.argmax())]
    blade_world_rest = verts_pos[farvi] - rest_pos[weapon_bone]
    blade_world_rest = blade_world_rest / (np.linalg.norm(blade_world_rest) + 1e-12)
    return (weapon_bone, blade_world_rest, hand_desc(weapon_bone))


def _source_weapon(src, d):
    """Detect the SOURCE weapon bone + its blade-local direction (engine space).

    ``src`` = dict from ``_load_source`` (names/parents/world_rot/rest_rot/rest_pos);
    ``d`` = raw NPZ dict (verts_pos/verts_bones/verts_weights/group_bone_remap/
    group_idx_off/group_idx_sz/indices). Returns
    ``(weapon_bone_idx, blade_local, blade_world_rest)`` or None (no weapon).
    """
    names = src["names"]
    parents = src["parents"]
    rest_pos = src["rest_pos"]
    rest_rot = src["rest_rot"]
    res = _weapon_cluster(
        np.asarray(d["verts_pos"], dtype=np.float64),
        np.asarray(d["verts_bones"], dtype=np.uint8),
        np.asarray(d["verts_weights"], dtype=np.uint32),
        np.asarray(d["indices"], dtype=np.int64),
        np.asarray(d["group_idx_off"], dtype=np.int64),
        np.asarray(d["group_idx_sz"], dtype=np.int64),
        np.asarray(d["group_bone_remap"], dtype=np.uint8),
        np.asarray(d["group_bones_per_vert"], dtype=np.int64),
        parents, names, rest_pos)
    if res is None:
        return None
    weapon_bone, blade_world_rest, _ = res
    blade_local = rest_rot[weapon_bone].T @ blade_world_rest
    return (weapon_bone, blade_local, blade_world_rest)


def _target_weapon_blade(target_path, gs=75.0, up_axis="y"):
    """Detect the TARGET weapon hand + rest blade world direction (engine space).

    Only FBX targets are supported (GLB returns None -> blade-align stays off).
    Clustering runs in FBX/world space (mesh positions vs bone bind translation),
    then the blade direction is converted to engine space (``@ _RC``, gs drops on
    the normalized direction). Returns ``(weapon_bone_idx, blade_world_engine)``
    or None.

    ``up_axis`` (2026-09-19): FBX target up-axis normalization; must match the
    value used for the BMA (``fbx_to_bma --up-axis``). See 
    "FBX up-axis 归一".
    """
    if os.path.splitext(target_path)[1].lower() != ".fbx":
        return None
    from fbx_reader.fbx_interpreter import FBXInterpreter
    from fbx_reader.fbx_parse import parse

    root_elem, fbx_version = parse(target_path)
    interp = FBXInterpreter(root_elem, fbx_version)
    skel = interp.extract_skeleton()
    mesh = interp.extract_mesh()
    skin = interp.extract_skin()
    names = [b.name for b in skel.bones]
    parents = np.array([b.parent_idx for b in skel.bones], dtype=np.int32)
    W_col = np.stack([np.array(b.bind_matrix_world, dtype=np.float64).reshape(4, 4)
                      for b in skel.bones])
    verts_fbx = np.array(mesh.positions, dtype=np.float64).reshape(-1, 3)
    # up-axis 归一（与 _load_target_fbx 同款，contract: ）: 列向量世界
    # world' = R @ world ⇒ 旋转块左乘 R、平移 t @ R.T；顶点行向量 v @ R.T。
    if up_axis not in (None, "y"):
        R = up_to_y_matrix(up_axis)
        W_col = W_col.copy()
        W_col[:, :3, :3] = R @ W_col[:, :3, :3]
        W_col[:, :3, 3] = W_col[:, :3, 3] @ R.T
        verts_fbx = verts_fbx @ R.T
    # Convert mesh + bone rest positions to ENGINE space (game units + Ry180) so the
    # generic cluster threshold (>0.8 game units) behaves like the source NPZ path.
    rest_pos_fbx = W_col[:, :3, 3].astype(np.float64)
    rest_pos = (rest_pos_fbx / gs) @ _RC
    verts_pos = (verts_fbx / gs) @ _RC
    # skin: per-vertex dominant bone indices + packed weights
    bones = np.array(skin.bone_indices, dtype=np.int64).reshape(-1, 4)
    weights = np.array(skin.weights_dword, dtype=np.uint32).reshape(-1)
    # build a dummy fragment layout: one group covering all verts (no per-face split
    # needed for clustering) -> index = 0..nv-1, remap = identity over nb bones.
    nb = len(names)
    indices = np.arange(verts_pos.shape[0], dtype=np.int64)
    group_idx_off = np.array([0], dtype=np.int64)
    group_idx_sz = np.array([verts_pos.shape[0]], dtype=np.int64)
    # each vert picks dominant bone directly (skin already per-vertex)
    res = _weapon_cluster(verts_pos, bones, weights, indices, group_idx_off,
                          group_idx_sz, np.arange(nb, dtype=np.uint8).reshape(1, nb),
                          np.array([4], dtype=np.int64), parents, names, rest_pos)
    if res is None:
        return None
    weapon_bone, blade_world_engine, _ = res
    return (weapon_bone, blade_world_engine)


def _is_hand_bone(name, src_names=None):
    n = str(name).lower()
    return ("hand" in n) and not any(k in n for k in ("finger", "thumb"))


def _nearest_hand_ancestor(src, bone_idx):
    """Nearest ancestor (incl. itself) whose name is a hand bone (no finger/thumb)."""
    parents = src["parents"]
    names = src["names"]
    p = int(bone_idx)
    while p >= 0:
        if _is_hand_bone(names[p]):
            return p
        p = int(parents[p])
    return None


def _other_hand(src, hand):
    """Another hand bone on a different arm than ``hand`` (or None)."""
    names = src["names"]
    for h, nm in enumerate(names):
        if _is_hand_bone(nm) and h != hand:
            return h
    return None


def _is_two_handed(src, h1, h2, threshold=0.4):
    """True if the source holds the weapon two-handed (hands closer than threshold)."""
    wp = src["world_pos"]
    dist = np.linalg.norm(wp[:, h1, :] - wp[:, h2, :], axis=1)
    return bool(np.mean(dist) < threshold)


def _load_source(npz_path):
    """读 NPZ 自有格式块;返回源骨骼信息 + FK 世界旋转/位置(引擎空间,游戏单位)。

    引擎 = D3D 行向量 child-first: W_rot[i] = L_rot[i] @ W_rot[parent],
    W_pos[i] = L_pos[i] @ W_rot[parent] + W_pos[parent], 其中 L_rot = _quat_to_mat(q).T,
    L_pos = poss(第 4 行)。源 rest 世界 = inv(bind)(行约定, T at row3)。
    """
    d = np.load(npz_path, allow_pickle=True)
    names = [str(x) for x in d["bone_names"]]
    parents = np.asarray(d["parents"], dtype=np.int32)
    binds = np.asarray(d["bind_matrices"], dtype=np.float64)
    quats = np.asarray(d["anim_quats"], dtype=np.float64)
    poss = np.asarray(d["anim_positions"], dtype=np.float64)
    if quats.shape[0] == 0:
        raise SystemExit("NPZ 无 BSA 动画块(anim_quats 为空)。用 bma_bsa_to_npz.py --bsa 重新导出。")
    fc, bc = quats.shape[0], quats.shape[1]
    # 引擎 row child-first: L_rot[f,i] = q2m(q).T, W[i] = L[i] @ W[parent]
    L_rot = np.zeros((fc, bc, 3, 3), dtype=np.float64)
    for f in range(fc):
        for i in range(bc):
            L_rot[f, i] = _quat_to_mat(quats[f, i]).T
    L_pos = poss                                                 # (fc,bc,3)
    world_rot = np.zeros((fc, bc, 3, 3), dtype=np.float64)
    world_pos = np.zeros((fc, bc, 3), dtype=np.float64)
    for f in range(fc):
        for i in range(bc):
            p = int(parents[i])
            # 引擎门(E1 ASM:1158045-1158056): 只有 raw parent > 0 才合成; p <= 0 视为根。
            # (旧码 p < 0 才视为根、p == 0 会与 slot0 合成; 对全部已核源块 slot0-2 恒等
            #  ⇒ 数值无变化, 语义对齐; 。)
            if p <= 0:
                world_rot[f, i] = L_rot[f, i]
                world_pos[f, i] = L_pos[f, i]
            else:
                world_rot[f, i] = np.einsum('ij,jk->ik', L_rot[f, i], world_rot[f, p])
                world_pos[f, i] = np.einsum('i,ij->j', L_pos[f, i], world_rot[f, p]) + world_pos[f, p]
    # 源 rest 世界 = inv(bind); bind 行主序 T at [12,13,14](row3),行约定
    rest_world = np.stack([np.linalg.inv(b.reshape(4, 4)) for b in binds])
    return {
        "names": names,
        "parents": parents,
        "world_rot": world_rot,   # (F,B,3,3) row engine world rot
        "world_pos": world_pos,   # (F,B,3) row engine world pos
        "rest_rot": rest_world[:, :3, :3],
        "rest_pos": rest_world[:, 3, :3],
        # 源**局部**平移（= NPZ anim_positions 原值）。M6.3 same_rig 分支按
        # 「Animation」逐骨原样复制它；从世界反推会引入一次往返误差，故直取。
        "lpos": L_pos,
    }


def _load_target_fbx(path, up_axis="auto"):
    from fbx_reader.fbx_interpreter import FBXInterpreter
    from fbx_reader.fbx_parse import parse
    from fbx_up_axis import detect_up_axis

    root_elem, fbx_version = parse(path)
    interp = FBXInterpreter(root_elem, fbx_version)
    skel = interp.extract_skeleton()
    bones = skel.bones
    names = [b.name for b in bones]
    parents = np.array([b.parent_idx for b in bones], dtype=np.int32)
    # bind_matrix_world: 16 floats 行主序、列向量布局 T at [3,7,11]
    W_col = np.stack([np.array(b.bind_matrix_world, dtype=np.float64).reshape(4, 4)
                      for b in bones])
    # up-axis 归一（2026-09-19）: Z-up 目标（Hunyuan / Blender Z-up 导出；FBX 头
    # 可能误声明 UpAxis=Y）必须先旋到 Y-up，否则 BMA(已归一) 与 BSA(未归一) 空间
    # 不一致 ⇒ P≠I。GLB 目标不走本函数（已 art-space）。契约: 
    # "FBX up-axis 归一"。返回解析后的轴供 target weapon 检测复用同一次归一。
    axis = up_axis
    if axis == "auto":
        axis = detect_up_axis(None, skel)
    if axis not in (None, "y"):
        R = up_to_y_matrix(axis)
        W_col = W_col.copy()
        W_col[:, :3, :3] = R @ W_col[:, :3, :3]
        W_col[:, :3, 3] = W_col[:, :3, 3] @ R.T
    return names, parents, W_col, axis


def _load_target_glb(path):
    from glb_reader import read_glb, node_names
    from glb_to_bsa import _node_rest_local

    gltf, buf = read_glb(path)
    all_names = node_names(gltf)
    nodes = gltf.get("nodes", [])
    n = len(nodes)
    parent_of = np.full(n, -1, dtype=np.int32)
    for i, node in enumerate(nodes):
        for ch in node.get("children", []):
            parent_of[ch] = i
    local_m = [np.array(_node_rest_local(gltf, node), dtype=np.float64).reshape(4, 4)
               for node in nodes]
    # glTF 列向量: world = parent @ local (父先子后)
    W_col = np.zeros((n, 4, 4), dtype=np.float64)
    resolved = np.zeros(n, dtype=bool)

    def resolve(i):
        if resolved[i]:
            return
        p = int(parent_of[i])
        if p >= 0:
            resolve(p)
            W_col[i] = W_col[p] @ local_m[i]
        else:
            W_col[i] = local_m[i]
        resolved[i] = True

    for i in range(n):
        resolve(i)

    # 2026-08-21 格式修正: GLB 存在 skins[0].joints 时,目标骨架 =
    # 该 joints 数组(顺序 = joints 序, 与 glb_to_bma 骨序一致),过滤非关节容器节点
    # (Mesh/Armature/geometry_*);父经全节点父链解析,父非关节 → 根(-1)。无 skins 保持
    # 旧行为(全节点)。【2026-08-27 重应用】此修正曾在 2026-08-24 git checkout 恢复时丢失。
    skins = gltf.get("skins", [])
    if skins and skins[0].get("joints"):
        joints = [int(j) for j in skins[0]["joints"]]
        jset = set(joints)
        names = [all_names[j] for j in joints]
        par = np.full(len(joints), -1, dtype=np.int32)
        for k, j in enumerate(joints):
            p = int(parent_of[j])
            if p in jset:
                par[k] = joints.index(p)
        return names, par, W_col[joints]
    return all_names, parent_of, W_col


def _target_engine(names, parents, W_col, gs):
    """目标 FBX/GLB rest 转引擎空间(行向量): R' = Rc·R^T·Rc, t' = Rc·t/gs.

    返回 rest 世界/局部,均为行向量约定(旋转 [:3,:3], 平移 row3)。
    R^T: W_col 为列向量布局,行向量旋转 = 列旋转转置(实测与 BMA inv(bind) 一致)。
    """
    n = len(names)
    rot_e = _RC @ W_col[:, :3, :3].transpose(0, 2, 1) @ _RC   # (n,3,3) row world rot
    pos_e = (W_col[:, :3, 3] / gs) @ _RC                       # (n,3)  row world pos
    # 行向量布局: T at row3; child-first local = W[child] @ inv(W[parent])
    world = np.zeros((n, 4, 4), dtype=np.float64)
    local = np.zeros((n, 4, 4), dtype=np.float64)
    for j in range(n):
        m = np.eye(4)
        m[:3, :3] = rot_e[j]
        m[3, :3] = pos_e[j]
        m[3, 3] = 1.0
        world[j] = m
    for j in range(n):
        p = int(parents[j])
        if p >= 0:
            local[j] = world[j] @ np.linalg.inv(world[p])
        else:
            local[j] = world[j].copy()
    return {
        "names": names,
        "parents": parents,
        "rest_wrot": world[:, :3, :3],
        "rest_wpos": world[:, 3, :3],
        "rest_lrot": local[:, :3, :3],
        "rest_lpos": local[:, 3, :3],
    }


def _build_pairs(src_names, tgt_names, extra=None):
    """骨映射: 索引式决策模型(见 ``npz_pipeline.correspondence``)。

    - 显式覆盖(``extra`` / ``--mapping``): 解析为**索引**, 缺失/歧义/冲突一律报错,
      绝不静默回退到自动匹配(旧实现会静默丢弃找不到的目标名)。
    - 自动阶段: exact(精确名) → canonical(bone_name_convert 归一) → family/side。
    - 只保留双方都存在的骨对。返回 {源索引: 目标索引}。

    契约: 「M2.4 索引式对应决策模型」。
    """
    from npz_pipeline.correspondence import resolve_mapping

    res = resolve_mapping({"names": list(src_names)}, {"names": list(tgt_names)},
                          overrides=extra)
    return dict(res.pairs)


def _find_root_pair(src, tgt, pairs):
    """根对 = 源 canonical == mixamorig:hips(游戏 bip01)或名含 hips/pelvis 的映射对."""
    for i, j in pairs.items():
        s = src["names"][i].lower()
        t = tgt["names"][j].lower()
        if to_canonical_name(src["names"][i]).lower() == ROOT_CANONICAL \
                or "hips" in t or "pelvis" in s:
            return (i, j)
    return None


def _select_root_pair(src, tgt, pairs, positions=None):
    """运动契约: 动态位移载体与语义骨盆分离, 位移只施加一次(M2)。

    返回 ``((源索引, 目标索引) | None, MotionContract)``。语义骨盆是"名字/角色"
    概念; 位移载体是"该骨自身局部平移逐帧变化"的动态事实
    (``correspondence.detect_motion_carriers``)。当骨盆之上还有已映射的载体时,
    用最上层载体作代理源, 避免把继承来的运动二次施加。
    """
    from npz_pipeline.correspondence import select_motion_contract

    mc = select_motion_contract(src, tgt, pairs, positions)
    if mc.root_source_index is None or mc.target_root_index is None:
        return None, mc
    return (mc.root_source_index, mc.target_root_index), mc


def _load_target_regions(path):
    """目标 BMA 的实测权重区域(用于对应决策的几何证据)。

    仅原生 ``.bma`` 目标提供(FBX/GLB 路径保持原有纯名字/规范化行为, 见  第 5 条的范围说明)。只读; 失败返回 ``None``(不阻断旧路径)。
    """
    from npz_pipeline.correspondence import measure_weighted_regions

    try:
        from bms_reader import read_bms
        mesh = read_bms(path)
        if not mesh.get("is_bma"):
            return None
        return measure_weighted_regions(mesh)
    except Exception:
        return None


def _skeleton_height(rest_wpos, names):
    """骨架高 = 关键词骨 rest 世界 Y 的 max−min (参考 get_skeleton_height)."""
    ys = []
    for j, nm in enumerate(names):
        if any(k in nm.lower() for k in _HEIGHT_KEYWORDS):
            h = float(rest_wpos[j, 1])
            if abs(h) < 1e-6:
                continue
            ys.append(h)
    if not ys:
        return 1.0
    return max(ys) - min(ys)


def _target_fk_pos(t_world_rot, t_lpos, t_parents, n):
    """Target world positions from world rotations + rest local (engine child-first).

    Row-vector convention: W_pos[i] = L_pos[i] @ W_rot[parent] + W_pos[parent]
    (matches _target_engine / check_skin_sim.compose_engine). Used by the generic
    arm-height compensation to locate the sword hand/hip/shoulder-joint per frame.
    """
    wp = np.zeros((n, 3), dtype=np.float64)
    for j in range(n):
        p = int(t_parents[j])
        if p < 0:
            wp[j] = t_lpos[j]
        else:
            wp[j] = t_lpos[j] @ t_world_rot[p] + wp[p]
    return wp


# 平移通道策略分支判据。同 rig 判据 = 逐骨 rest 世界位置重合
# 且 scale≈1。本机实测：hercules 同 rig(scale=1.0, dev=0.0) vs bowman 跨 rig(1.0892, 2.0176)。
_SAME_RIG_SCALE_TOL = 1e-3
_SAME_RIG_REST_TOL = 1e-3


def _retarget(src, tgt, pairs, root_pair, scale, use_aim=False,
              src_weapon=None, tgt_weapon=None, fix_head_height=False,
              rider_foot_ik=False, legacy_world_transport=False,
              base_pose_align=False):
    """重定向(引擎行向量空间). 返回 (L_rot(F,N,3,3), L_pos(F,N,3), PolicyReport).

    - **普通骨**用本  权威式 `t_world = T_rest @ inv(S_rest) @ S_anim`
      (行向量, 真逆); 旧 `S_anim @ S_rest.T @ T_rest` 是列公式套行矩阵, 已更正。
    - 每个策略都有名字、前置条件与逐次运行记录(`npz_pipeline.transfer.PolicyReport`):
      aim / head look-at / finger-neutral / weapon / unmapped-child / root-proxy /
      arm-height / spine-head-height / rider-foot-ik(见 )。
    - 肢体骨(_LIMB_KEYWORDS + 有 mapped 子骨)用 aim 求解器。
    - 头/颈 look-at: 仅链末端 head, 且目标假定脸轴确为 -Z(0.85 门)。
    - 武器(泛化): src_weapon/tgt_weapon 均存在时,把目标持剑手逐帧旋转到使目标武器
      沿源武器刀身方向;并按源是否双手握决定对侧手的世界姿态。
    - 根位移: 行点代理(M2.2, 补逆不改正方向), 只施加在唯一根槽。
    - **平移通道策略(M6.3)**: same_rig → 逐骨世界位置运输(同 rig 下精确, Animation);
      cross_rig → Skeleton(仅根走 proxy, 其余保持目标 rest 局部)。
      `legacy_world_transport=True` 强制走旧的全骨运输。
    - **基座姿态对齐(M6.10)**: `base_pose_align=True` 时参考取 `T_base.rot = S_rest.rot`
      ⇒ `T_W = S_W`（完整帧对齐源；对应 Unreal "Retargeted Base Pose"），并把映射骨的
      局部偏移换成源方向×目标长度（否则关节位置会因两套 rig 的父帧约定差 E 而错位）。
      与 `use_aim` 互斥（aim 会再覆盖肢体骨）。
    - child-first 自顶向下组装 L_rot = WR[j] @ inv(W_rot[parent]); L_pos = rest 局部;
      引擎门 p <= 0 视为根(E1 ASM:1158045-1158056)。
    """
    report = _tf.PolicyReport()
    fc = src["world_rot"].shape[0]
    n = len(tgt["names"])
    s_wrot, s_wpos = src["world_rot"], src["world_pos"]
    s_rest_rot, s_rest_pos = src["rest_rot"], src["rest_pos"]
    t_wrot, t_wpos = tgt["rest_wrot"], tgt["rest_wpos"]
    t_lpos = tgt["rest_lpos"]
    t_parents = tgt["parents"]
    s_parents = src["parents"]

    def source_rest_rot_for(s_idx):
        """neutral_fingers: 手指骨用源父 rest 旋转作 s_rest (参考 retarget_fbx)."""
        if any(k in src["names"][s_idx].lower() for k in _FINGER_KEYWORDS):
            p = int(s_parents[s_idx])
            if p >= 0:
                return s_rest_rot[p]
        return s_rest_rot[s_idx]

    def source_child(s_idx):
        """源骨架中直接 child(且已映射)的索引."""
        for k in range(len(s_parents)):
            if int(s_parents[k]) == s_idx and k in pairs:
                return k
        return None

    # 目标世界旋转(引擎行向量): 先全量置 rest 世界, 映射骨覆盖; 未映射骨在下方
    # 「映射/补偿全部完成后」按父跟随(rest 局部), 见 。
    t_world_rot = np.broadcast_to(t_wrot[None, :, :, :], (fc, n, 3, 3)).copy()
    ordinary_bones, aim_bones, finger_bones = [], [], []
    # aim 覆盖的父骨的被映射子骨: 其 rest 局部平移承载 aim 方向, 不做世界平移传输
    # (「M2 后续修正（2026-09-20）」aim-child 豁免)。
    aim_child_targets: set = set()
    aim_singular = []
    for i, j in pairs.items():
        if use_aim and any(k in src["names"][i].lower() for k in _LIMB_KEYWORDS):
            sc = source_child(i)
            if sc is not None:
                tc = pairs[sc]
                # 源动画方向(逐帧, 引擎空间): s_v = normalize(源世界[子骨] - 源世界[骨])
                s_v = s_wpos[:, sc, :] - s_wpos[:, i, :]       # (fc,3)
                s_v = s_v / (np.linalg.norm(s_v, axis=1, keepdims=True) + 1e-12)
                # 目标 rest 方向: t_v = normalize(目标rest世界[子骨] - 目标rest世界[骨])
                t_v = t_wpos[tc] - t_wpos[j]
                t_v = t_v / (np.linalg.norm(t_v) + 1e-12)
                # 源 rest 方向(源 rest twist 的轴)
                s_v_rest = s_rest_pos[sc] - s_rest_pos[i]
                s_v_rest = s_v_rest / (np.linalg.norm(s_v_rest) + 1e-12)
                twist_s_rest = _tf.swing_twist(
                    _tf.mat_to_quat(s_rest_rot[i].T), s_v_rest)[0]
                _op = _tf.ordinary_operator(t_wrot[j], source_rest_rot_for(i))
                _n_sing = 0
                for f in range(fc):
                    _dot = float(np.clip(np.dot(t_v, s_v[f]), -1.0, 1.0))
                    if math.degrees(math.acos(_dot)) >= _tf.SWING_TWIST_SINGULARITY_DEG:
                        # 奇异：swing 轴不定 → 该帧退回普通 rest 相对式并计数(如实报告)
                        t_world_rot[f, j] = _tf.row_mul(_op[None], s_wrot[f:f + 1, i])[0]
                        _n_sing += 1
                        continue
                    # rotation_between 是列向量旋转(R@a=b); 行向量世界旋转需右乘其转置
                    aim = _rotation_between(t_v, s_v[f])
                    # M6.6 swing-twist：方向由 swing(aim) 给，滚转取源相对 rest 的 twist
                    # delta（Aero `retarget_fbx.py:2810-2811` 的 `delta_twist*aim*t_rest`；
                    # 行向量等价 = `t_rest @ aimᵀ @ dtwᵀ`）。
                    twist_s = _tf.swing_twist(_tf.mat_to_quat(s_wrot[f, i].T), s_v[f])[0]
                    dtw = _tf.quat_mul(twist_s, _tf.quat_conj(twist_s_rest))
                    t_world_rot[f, j] = t_wrot[j] @ aim.T @ _tf.quat_to_mat(dtw).T
                if _n_sing:
                    aim_singular.append((int(j), _n_sing))
                aim_child_targets.add(int(tc))
                aim_bones.append(int(j))
                continue
        # 普通 row-space rest-relative(本  权威式, 行向量):
        #   t_world = T_rest @ inv(S_rest) @ S_anim
        # 旧式 `S_anim @ S_rest.T @ T_rest` 是把外部参考的**列向量**公式套在行矩阵上,
        # 对一般帧不是同一个算子(非交换 rest + 已知源增量下残差 0.31207, 重参数化
        # 0.24314; rest-only / 同 rig / 整体世界旋转都不能判别)。用**真逆**而非转置:
        # E3 证实 Skeleton2 bind 逐骨原样读且不做正交性校验(C:2521122-2521135 /
        # ASM:1160956-1160966), 故 S_rest 不保证 SO(3); 已核实资产偏差 <= 1.24e-6。
        s_rest_for_i = source_rest_rot_for(i)
        # §M6.10 基座姿态对齐：参考换成 T_base。本实现取 T_base.rot = S_rest.rot
        # ⇒ 算子 = I ⇒ **T_W = S_W**（完整帧对齐源）。局部偏移在下方按源方向重表。
        op = _tf.ordinary_operator(s_rest_for_i if base_pose_align else t_wrot[j],
                                   s_rest_for_i)
        t_world_rot[:, j] = _tf.row_mul(np.broadcast_to(op[None], (fc, 3, 3)),
                                        s_wrot[:, i])
        ordinary_bones.append(int(j))
        if any(k in src["names"][i].lower() for k in _FINGER_KEYWORDS):
            finger_bones.append(int(j))
    report.add(_tf.POLICY_ORDINARY, bool(ordinary_bones),
               "mapped bone not overridden by aim/head/finger/weapon",
               f"{len(ordinary_bones)} bone(s) use T_rest @ inv(S_rest) @ S_anim "
               f"(true inverse)", ordinary_bones)
    report.add(_tf.POLICY_AIM, bool(aim_bones),
               "use_aim and source name is a limb keyword and a mapped source child exists",
               f"{len(aim_bones)} aimed bone(s) via swing-twist: direction from the aim swing, "
               f"roll from the source twist delta (Aero `delta_twist*aim*t_rest`); "
               f"{len(aim_singular)} bone(s) hit the "
               f"{_tf.SWING_TWIST_SINGULARITY_DEG:g}deg swing singularity on some frames and "
               "fell back to the ordinary operator there",
               aim_bones)
    report.add(_tf.POLICY_FINGER, bool(finger_bones),
               "source name is a finger/toe keyword and a parent exists",
               f"{len(finger_bones)} bone(s) use the parent rest as S_rest",
               finger_bones)

    # 头/颈 look-at: 源 rest 局部 Z 与目标 rest 局部 Z 反向 且 目标前向确为 -Z(face) 时启用
    # 【2026-08-29 修正】仅对链末端 head 骨启用 look-at: neck 是连接骨, 其世界朝向由
    # 源链逐级传递(rest 相对式)已正确; look-at 对 neck 按"脸轴对齐"会注入错误仰角。
    # unicorn/pony 实测: 源 neck rest +Z world=(0,-0.5,-0.86)(脖子自然前倾), 目标 neck
    # rest +Z=(0,0,1), dot<0 误触发 look-at, 目标 neck 被转到朝下后仰, 而 head 网格
    # 60% 权重绑在 neck 链(glb joints 6/7) → 整个头部被拉起, 游戏内=脸朝上。
    # (head 是链末端、朝向独立, look-at 对其合理; neck 参与 look-at 仅 maria 场景
    #  曾依赖, 现 neck 由 rest 相对式处理, -08-29 留痕)
    head_evaluated, head_fired = [], []
    for i, j in pairs.items():
        nm = src["names"][i].lower()
        if "neck" in nm or "head" not in nm:
            continue
        head_evaluated.append(int(j))
        if np.dot(s_rest_rot[i].T @ np.array([0.0, 0.0, 1.0]),
                  t_wrot[j].T @ np.array([0.0, 0.0, 1.0])) < 0.0:
            t_face_rest = t_wrot[j].T @ np.array([0.0, 0.0, -1.0])
            t_face_rest = t_face_rest / (np.linalg.norm(t_face_rest) + 1e-12)
            face_gate = float(np.dot(t_face_rest, np.array([0.0, 0.0, -1.0])))
            if face_gate > _tf.HEAD_LOOKAT_FACE_AXIS_MIN:
                for f in range(fc):
                    # row-vector 世界旋转下局部 +Z 世界方向 = R 第 3 行 = R.T @ e3
                    # (2026-08-29: 旧 `s_wrot @ (0,0,1)` 取第 3 列, 非对称旋转下
                    #  ≠第3行, 致源脸方向错置朝上, 见 )
                    s_face = s_wrot[f, i].T @ np.array([0.0, 0.0, 1.0])
                    s_face = s_face / (np.linalg.norm(s_face) + 1e-12)
                    t_world_rot[f, j] = t_wrot[j] @ _rotation_between(t_face_rest, s_face).T
                head_fired.append(int(j))
    report.add(_tf.POLICY_HEAD_LOOKAT, bool(head_fired),
               "source name contains 'head' (never 'neck'), source/target rest local "
               f"+Z are reversed, and the target's assumed face axis passes the "
               f"{_tf.HEAD_LOOKAT_FACE_AXIS_MIN} gate",
               f"{len(head_evaluated)} head bone(s) evaluated, {len(head_fired)} fired",
               head_fired)

    # 泛化武器(2026-08-24 泛化版本, 无 maria 硬编码): 目标持剑手逐帧对齐源武器刀身
    # (通用 box29-weld 效果 — 不再依赖 per-model BMA bind), 并按源是否双手握决定是否
    # 把源另一只手的绝对世界姿态传给目标对侧手(双手)或让对侧臂自然放松(单手).
    weapon_blade_bones: list = []
    weapon_hand_bones: list = []
    if src_weapon is not None and tgt_weapon is not None:
        s_wb, _s_blade_local, s_blade_rest = src_weapon
        t_wb, t_blade_rest = tgt_weapon
        j_sword = next((j for i, j in pairs.items() if j == t_wb), None)
        if j_sword is not None:
            # 目标刀身常量参考向量 v(手 rest 世界旋转 @ rest 刀身世界向)。
            v = t_wrot[j_sword] @ t_blade_rest
            v = v / (np.linalg.norm(v) + 1e-12)
            for f in range(fc):
                # 源武器刀身世界向 = 引擎蒙皮(bind@world)相对增量作用到 rest 刀身向:
                #   s_blade = 世界旋转^T @ rest_世界旋转 @ rest_刀身向
                # (2026-08-24/08-25 修正: 旧 `s_wrot @ blade_local` 把 rest_blade 当作
                #  绝对旋转直接作用到世界, 未做 bind@world 的 delta 增量, 方向错置朝上。
                #  check_skin_sim.sim_bma 权威公式 w' = ph @ (bind @ world) 实证源刀身向朝下。)
                s_blade = s_wrot[f, s_wb].T @ s_rest_rot[s_wb] @ s_blade_rest
                s_blade = s_blade / (np.linalg.norm(s_blade) + 1e-12)
                # 目标手世界旋转解为 R 使目标渲染刀身 = R.T @ v == source_blade:
                #   R = rotation_between(source_blade, v)  =>  R.T @ v = source_blade。
                t_world_rot[f, j_sword] = _rotation_between(s_blade, v)
            weapon_blade_bones.append(int(j_sword))
        # 源持剑手 = 武器骨的手祖先; 对侧手 = 另一只手骨
        sword_hand = _nearest_hand_ancestor(src, s_wb)
        other_hand = _other_hand(src, sword_hand) if sword_hand is not None else None
        two_handed = (sword_hand is not None and other_hand is not None
                      and _is_two_handed(src, sword_hand, other_hand))
        if sword_hand is not None:
            # 源持剑臂上所有已映射手/指骨 -> 源持剑手世界姿态
            for i2, j2 in pairs.items():
                if _nearest_hand_ancestor(src, i2) == sword_hand and j2 != j_sword:
                    t_world_rot[:, j2] = s_wrot[:, sword_hand]
                    weapon_hand_bones.append(int(j2))
        if two_handed:
            # 源另一(非持剑)手 -> 目标对侧手(双臂不折: 映射已做 L/R 互换)
            for i2, j2 in pairs.items():
                if _nearest_hand_ancestor(src, i2) == other_hand:
                    t_world_rot[:, j2] = s_wrot[:, other_hand]
                    weapon_hand_bones.append(int(j2))
    report.add(_tf.POLICY_WEAPON_BLADE, bool(weapon_blade_bones),
               "both a source weapon cluster and a target weapon hand were detected "
               "and the target weapon bone is mapped",
               (f"{len(weapon_blade_bones)} target weapon hand(s) aligned to the "
                f"source blade direction"
                if weapon_blade_bones else
                "inactive: source/target weapon detection or the weapon-bone pair is "
                "missing"), weapon_blade_bones)
    report.add(_tf.POLICY_WEAPON_HANDS, bool(weapon_hand_bones),
               "weapon policy active and the source has a hand ancestor "
               f"(two_handed={two_handed if src_weapon is not None and tgt_weapon is not None else 'n/a'})",
               f"{len(weapon_hand_bones)} hand/finger bone(s) took the source hand world pose",
               weapon_hand_bones)

    # ---- generic arm-height compensation (2026-08-25) ----
    # 通用、由源派生的剑臂抬高：源剑手骨(源 BSA)相对源髋的每帧高度, 作为目标剑手应达到的
    # 每帧高度。把目标持剑臂的上臂骨绕肩关节(竖直平面, 世界 X 横向轴)旋转, 使目标剑手世界 Y
    # (rel-hip) 精确匹配源剑手 rel-hip Y。前臂/剑手的世界旋转(aim + blade-align)保持不变,
    # 故仅位置被抬高、剑刃朝向不被破坏。这是对 L/R 互换下 aim 求解器未做镜像补偿导致的
    # 剑臂过低(hand rel-hip y≈0.30 vs 源 0.42, 剑尖插进脚)的通用修正, 无任何 maria 常量。
    arm_height_bones: list = []
    if src_weapon is not None and tgt_weapon is not None and root_pair is not None:
        t_wb, _ = tgt_weapon
        s_wb, _, _ = src_weapon
        j_sword = next((j for i, j in pairs.items() if j == t_wb), None)
        src_hand = _nearest_hand_ancestor(src, s_wb)
        if j_sword is not None and src_hand is not None:
            # 剑臂上臂骨 = j_sword 的祖先中源映射名含 "upperarm" 的骨(用 pairs 反查,
            # 因为目标 FK 骨名是 Mixamo 的 RightArm/RightForeArm, 不含 "upperarm" 字面)。
            pairs_inv = {jj: ii for ii, jj in pairs.items()}
            j_up = -1
            cur = int(t_parents[j_sword])
            for _ in range(4):
                if cur < 0:
                    break
                if cur in pairs_inv and "upperarm" in src["names"][pairs_inv[cur]].lower():
                    j_up = cur
                    break
                cur = int(t_parents[cur])
            if j_up >= 0:
                i_root, j_root = root_pair
                j_fore = int(t_parents[j_sword])
                for f in range(fc):
                    wp = _target_fk_pos(t_world_rot[f], t_lpos, t_parents, n)
                    hand = wp[j_sword]
                    fore = wp[j_fore]
                    joint = wp[j_up]
                    hip = wp[j_root]
                    target_rel_y = float(s_wpos[f, src_hand][1] - s_wpos[f, i_root][1])
                    # 抬高上臂: 前臂端(肘)随上臂世界旋转绕世界 X 轴(肩关节)转; 手相对肘刚性。
                    # 故 (Rx@eb).y == target_rel_y - (joint.y - hip.y) - hd.y (eb=肘偏移, hd=手-肘偏移)
                    eb = fore - joint
                    hd = hand - fore
                    target = target_rel_y - (joint[1] - hip[1]) - hd[1]
                    ay, az = eb[1], eb[2]
                    r = math.hypot(ay, az)
                    if r > 1e-9:
                        phi = math.atan2(az, ay)
                        base = math.acos(float(np.clip(target / r, -1.0, 1.0)))
                        theta = base - phi
                        alt = -base - phi
                        if abs(alt) < abs(theta):
                            theta = alt
                        Rx = np.array([[1.0, 0.0, 0.0],
                                       [0.0, math.cos(theta), -math.sin(theta)],
                                       [0.0, math.sin(theta), math.cos(theta)]])
                        # 行向量世界旋转右乘 Rx^T => 绕世界 X 轴(肩关节)旋转整条臂
                        t_world_rot[f, j_up] = t_world_rot[f, j_up] @ Rx.T
                arm_height_bones.append(int(j_up))
    report.add(_tf.POLICY_ARM_HEIGHT, bool(arm_height_bones),
               "weapon policy active and a root pair exists and a mapped 'upperarm' "
               "ancestor of the weapon hand was found",
               f"{len(arm_height_bones)} upper-arm bone(s) raised so the target weapon "
               "hand matches the source hand height relative to the hip",
               arm_height_bones)

    # ---- generic spine/head position compensation (option B, off by default) ----
    # 目标骨架脊柱比源短(丢中间骨, 如 spine2/neck1)时, 头端世界位置相对髋会下沉
    # (纯几何: 源/目标每骨旋转轴角一致, 但链长/节数不同). 本补偿把目标头端世界高度
    # 钉到源头端世界高度(绕颈枢轴, 世界 X 轴, 最小旋转), 用一个可选开关(默认关闭).
    head_height_neck = None
    if fix_head_height and root_pair is not None:
        i_root, j_root = root_pair
        i_head = None
        for i in pairs:
            nm = src["names"][i].lower()
            if "head" in nm and "top" not in nm and "end" not in nm:
                i_head = i
                break
        if i_head is not None and i_head in pairs:
            j_head = pairs[i_head]
            j_neck = int(t_parents[j_head])
            for f in range(fc):
                wp = _target_fk_pos(t_world_rot[f], t_lpos, t_parents, n)
                head = wp[j_head]
                hip = wp[j_root]
                pivot = wp[j_neck]
                target_rel_y = s_wpos[f, i_head][1] - s_wpos[f, i_root][1]
                need_y = target_rel_y - (pivot[1] - hip[1])
                ay, az = head[1] - pivot[1], head[2] - pivot[2]
                r = math.hypot(ay, az)
                if r > 1e-9:
                    phi = math.atan2(az, ay)
                    base = math.acos(float(np.clip(need_y / r, -1.0, 1.0)))
                    theta = base - phi
                    alt = -base - phi
                    if abs(alt) < abs(theta):
                        theta = alt
                    Rx = np.array([[1.0, 0.0, 0.0],
                                   [0.0, math.cos(theta), -math.sin(theta)],
                                   [0.0, math.sin(theta), math.cos(theta)]])
                    # 行向量世界旋转右乘 Rx^T => 绕世界 X 轴(颈枢轴)旋转
                    t_world_rot[f, j_neck] = t_world_rot[f, j_neck] @ Rx.T
            head_height_neck = int(j_neck)
    report.add(_tf.POLICY_SPINE_HEIGHT, head_height_neck is not None,
               "--fix-head-height and a root pair exists and a mapped source head "
               "bone was found",
               (f"target neck #{head_height_neck} rotated each frame so the head end "
                "matches the source head height" if head_height_neck is not None
                else "inactive (option off by default, or no mapped head/root pair)"),
               (() if head_height_neck is None else (head_height_neck,)))

    # ---- rider foot IK (2026-08-26, 通用端效器钉位, 零模型常量) ----
    # 骑手段长与源骑手不一致时(旋转传输不保端效器位置), 每帧把目标脚踝钉到源脚踝
    # 世界位置(共骑同一匹马⇒引擎空间同系), 用目标自身 rest 段长解 2 骨 IK;
    # 弯腿平面极向量 = 源膝盖; twist 保持(delta 旋转只重瞄轴)。链检测走映射对+
    # canonical(foot, 排除 toe) + parents 链验证; 段长一致时退化 ≈ aim 结果。
    foot_ik_chains: list = []
    if rider_foot_ik:
        chains = []
        pairs_inv = {j: i for i, j in pairs.items()}
        for i_foot, j_foot in pairs.items():
            cname = to_canonical_name(src["names"][i_foot]).lower()
            if "foot" not in cname or "toe" in cname:
                continue
            j_calf = int(t_parents[j_foot])
            i_calf = pairs_inv.get(j_calf)
            if i_calf is None:
                continue
            j_thigh = int(t_parents[j_calf])
            i_thigh = pairs_inv.get(j_thigh)
            if i_thigh is None:
                continue
            if int(s_parents[i_calf]) != i_thigh or int(s_parents[i_foot]) != i_calf:
                continue
            chains.append((i_thigh, i_calf, i_foot, j_thigh, j_calf, j_foot))
        t_wpos_all = tgt["rest_wpos"]
        foot_ik_chains = list(chains)
        for i_thigh, i_calf, i_foot, j_thigh, j_calf, j_foot in chains:
            l1 = float(np.linalg.norm(t_wpos_all[j_calf] - t_wpos_all[j_thigh]))
            l2 = float(np.linalg.norm(t_wpos_all[j_foot] - t_wpos_all[j_calf]))
            v1_rest = t_wpos_all[j_calf] - t_wpos_all[j_thigh]
            v2_rest = t_wpos_all[j_foot] - t_wpos_all[j_calf]
            n1 = float(np.linalg.norm(v1_rest)); n2 = float(np.linalg.norm(v2_rest))
            if n1 < 1e-9 or n2 < 1e-9 or l1 + l2 < 1e-6:
                continue
            v1_rest = v1_rest / n1; v2_rest = v2_rest / n2

            def _rot_around(v, axis, ang):
                c, s = math.cos(ang), math.sin(ang)
                return v * c + np.cross(axis, v) * s + axis * (float(np.dot(axis, v)) * (1.0 - c))

            for f in range(fc):
                wp = _target_fk_pos(t_world_rot[f], t_lpos, t_parents, n)
                H = wp[j_thigh]
                T = s_wpos[f, i_foot]
                d_vec = T - H
                d = float(np.linalg.norm(d_vec))
                if d < 1e-9:
                    continue
                d_cl = min(max(d, abs(l1 - l2) + 1e-6), l1 + l2 - 1e-6)
                d_hat = d_vec / d
                cos_a = (l1 * l1 + d_cl * d_cl - l2 * l2) / (2.0 * l1 * d_cl)
                a_hip = math.acos(min(1.0, max(-1.0, cos_a)))
                pole = s_wpos[f, i_calf] - H
                n_axis = np.cross(d_hat, pole)
                nn = float(np.linalg.norm(n_axis))
                if nn < 1e-9:
                    n_axis = np.cross(d_hat, np.array([0.0, 0.0, 1.0]))
                    nn = float(np.linalg.norm(n_axis))
                    if nn < 1e-9:
                        continue
                n_axis = n_axis / nn
                u_a = _rot_around(d_hat, n_axis, a_hip)
                u_b = _rot_around(d_hat, n_axis, -a_hip)
                K_a = H + u_a * l1; K_b = H + u_b * l1
                u1 = u_a if float(np.linalg.norm(K_a - (H + pole))) <= float(np.linalg.norm(K_b - (H + pole))) else u_b
                K = H + u1 * l1
                u2 = T - K
                nu = float(np.linalg.norm(u2))
                if nu < 1e-9:
                    continue
                u2 = u2 / nu
                # 当前世界轴 = t_v @ inv(R_rest) @ R_cur (行向量; aim 求解器同推导)
                a_cur = v1_rest @ t_wrot[j_thigh].T @ t_world_rot[f, j_thigh]
                D = _rotation_between(a_cur, u1)
                t_world_rot[f, j_thigh] = t_world_rot[f, j_thigh] @ D.T
                a_cur2 = v2_rest @ t_wrot[j_calf].T @ t_world_rot[f, j_calf]
                D2 = _rotation_between(a_cur2, u2)
                t_world_rot[f, j_calf] = t_world_rot[f, j_calf] @ D2.T
    report.add(_tf.POLICY_FOOT_IK, bool(foot_ik_chains),
               "rider_foot_ik and a mapped thigh->calf->foot chain exists",
               f"{len(foot_ik_chains)} leg chain(s) pinned to the source ankle world "
               "position", tuple(int(c[5]) for c in foot_ik_chains))

    # 未映射的目标骨跟随父骨(保持 rest 局部旋转), 与原版 HY-Motion `get_fbx_world()`
    # (hymotion/utils/retarget_fbx.py L3093-3108: world = parent_world @ rest_local)及
    # 「未映射的目标骨保持 rest 局部旋转/平移(恒值)」一致。
    # 此前未映射骨被全量初始化为 rest 世界、不再覆盖 ⇒ 世界旋转被钉死(只随父平移)。
    # 父先子后顺序(目标骨架契约: KB 马/Hunyuan 均满足)保证 `t_world_rot[:, p]` 已就绪。
    mapped_targets = set(pairs.values())
    unmapped_followed = []
    for j in range(n):
        if j in mapped_targets:
            continue
        p = int(t_parents[j])
        if p < 0:
            continue  # root: keep rest world
        rest_local = t_wrot[j] @ t_wrot[p].T           # row-vector rest local
        t_world_rot[:, j] = np.einsum("ij,fjk->fik", rest_local, t_world_rot[:, p])
        unmapped_followed.append(int(j))
    report.add(_tf.POLICY_UNMAPPED_CHILD, bool(unmapped_followed),
               "target bone is unmapped and has a parent (parents are processed "
               "before children in the target slot order)",
               f"{len(unmapped_followed)} bone(s) follow their parent keeping the "
               "rest local", unmapped_followed)

    # child-first 自顶向下组装局部旋转: L_rot = WR[j] @ inv(W_rot[parent])
    # 引擎门(E1 ASM:1158045-1158056): 只有 raw parent > 0 才合成, 故 p <= 0 视为根
    # (此前为 p < 0, 对已核样本数值相同、语义已对齐)。
    L_rot = np.zeros((fc, n, 3, 3), dtype=np.float64)
    for j in range(n):
        p = int(t_parents[j])
        if p <= 0:
            L_rot[:, j] = t_world_rot[:, j]
        else:
            L_rot[:, j] = t_world_rot[:, j] @ t_world_rot[:, p].transpose(0, 2, 1)

    # ── 平移通道策略 (2026-09-24) ─────────────────────
    # **取代** §M3.8 /「M2 后续修正」的「对每个已映射骨运输世界位置」。行业标准
    # (Unreal Retarget Manager / Godot)：只有"平移带动画"的骨用 Animation(Scaled)
    # (Root / IK / 武器 / marker / Pelvis)，**其余所有骨用 Skeleton = 目标 rest 局部**。
    # 实测后果：逐骨世界位置运输会破坏骨长（Head 3.01% / UpperArm 2.66% / Neck 2.40%），
    # 因为传输半径 = |t_rest_pos[j] − scale·s_rest_pos[i]|，跨 rig 时 ≠ 目标 rest 骨长。
    # 分两支（判据见 §M6.3；hercules 同 rig 1.0/0.0 vs bowman 跨 rig 1.0892/2.0176）：
    #   same_rig  → Animation：**逐骨世界位置运输**。同 rig 下 t_rest == s_rest ⇒
    #               传输半径 == 目标骨长 ⇒ 运输**精确**，且能一并吸收 rotation 策略
    #               (finger-neutral/aim) 造成的世界差（hercules 同 rig 回归靠这支）。
    #   cross_rig → Skeleton：仅根走 proxy；其余已映射骨保持目标 rest 局部（骨长不变）。
    # `legacy_world_transport=True` 保留旧的全骨运输，仅供 A/B 与回滚。
    inv_s_rest_rot = np.linalg.inv(s_rest_rot)          # (B,3,3) 真逆 (M3)
    inv_world_rot = np.linalg.inv(t_world_rot)          # (fc,n,3,3) 父帧逆 (M2)
    t_wpos_desired = np.zeros((fc, n, 3), dtype=np.float64)
    transferred_targets: set = set()
    j_root = None
    root_local_disp = None
    x_local = None
    same_rig = False
    if pairs and abs(scale - 1.0) < _SAME_RIG_SCALE_TOL:
        dev = max(float(np.linalg.norm(np.asarray(t_wpos[j], dtype=np.float64)
                                       - np.asarray(s_rest_pos[i], dtype=np.float64)))
                  for i, j in pairs.items())
        same_rig = dev < _SAME_RIG_REST_TOL
    if root_pair is not None:
        i_root, j_root = root_pair
        # 根 proxy 的 disp/x_local 计算与**世界**语义不变(M2.2 行点变换)。
        disp, x_local = _tf.root_proxy_displacement(
            s_rest_rot[i_root], s_rest_pos[i_root], s_wrot[:, i_root],
            s_wpos[:, i_root], np.asarray(t_wpos[j_root], dtype=np.float64), scale)
        t_wpos_desired[:, j_root] = (
            np.asarray(t_wpos[j_root], dtype=np.float64)[None, :] + disp)
        transferred_targets.add(int(j_root))
        p_root = int(t_parents[j_root])
        pw = np.eye(3)[None, :, :] if p_root <= 0 else t_world_rot[:, p_root]
        # 仅 raw parent <= 0 的根沿用旧应用形式(不改变既有 FBX/GLB 输出)。
        root_local_disp = np.einsum("fi,fij->fj", disp, np.linalg.inv(pw))
    if same_rig or legacy_world_transport:
        for i, j in pairs.items():
            j = int(j)
            if j_root is not None and j == int(j_root):
                continue
            if j in aim_child_targets:
                continue                          # aim-child 豁免(见上)
            c = (np.asarray(t_wpos[j], dtype=np.float64)
                 - scale * np.asarray(s_rest_pos[i], dtype=np.float64)) @ inv_s_rest_rot[i]
            t_wpos_desired[:, j] = (np.einsum("k,fkj->fj", c, s_wrot[:, i])
                                    + scale * s_wpos[:, i])
            transferred_targets.add(j)
    if same_rig:
        _tr_detail = (f"same rig (scale={scale:.6f}, rest dev < {_SAME_RIG_REST_TOL:g}); the "
                      "all-bone world transport is EXACT here (t_rest == s_rest), so "
                      f"{len(transferred_targets)} bone(s) take the source-deformed world "
                      "position (Animation mode)")
    elif legacy_world_transport:
        _tr_detail = (f"LEGACY all-bone world transport: {len(transferred_targets)} bone(s) "
                      "take the source-deformed world position")
    else:
        _tr_detail = ("cross rig; Skeleton mode: only the root takes a transported world "
                      "position, every other mapped bone keeps the target rest local "
                      "(bone lengths preserved)")
    report.add(_tf.POLICY_TRANSLATION, bool(transferred_targets),
               "translation policy by rig relationship : "
               "same rig -> all-bone world transport (exact there; Animation); "
               "cross rig -> Skeleton (rest locals) with only the root transported; "
               "--legacy-world-transport forces the superseded all-bone transport",
               _tr_detail, sorted(transferred_targets))

    # 局部平移组装(父先子后): 传输骨由指定世界反推, 其余保持 rest 局部。
    L_pos = np.broadcast_to(t_lpos[None, :, :], (fc, n, 3)).copy()
    if base_pose_align:
        # §M6.10 式 a 的配套：旋转已 = S_W，但目标的局部偏移方向在**目标自己的父帧约定**
        # 里，与源约定差一个 E（实测骨段方向会从 26.62° 恶化到 89.69°）。故把映射骨的
        # 局部偏移换成**源方向 × 目标长度**（比例由目标决定，不引入源比例）。
        for i, j in pairs.items():
            if j in transferred_targets:
                continue                      # 根/proxy 由世界运输决定，不动
            p, ip = int(t_parents[j]), int(s_parents[i])
            if p < 0 or ip < 0:
                continue
            l_src = np.einsum("i,ij->j", s_rest_pos[i] - s_rest_pos[ip],
                              np.linalg.inv(s_rest_rot[ip]))
            ns, nt = float(np.linalg.norm(l_src)), float(np.linalg.norm(t_lpos[j]))
            if ns < 1e-9 or nt < 1e-9:
                continue
            L_pos[:, j] = l_src * (nt / ns)
    world_pos = np.zeros((fc, n, 3), dtype=np.float64)
    for j in range(n):
        p = int(t_parents[j])
        if j in transferred_targets:
            if p <= 0:
                if root_local_disp is not None and j == j_root:
                    L_pos[:, j] = t_lpos[j] + root_local_disp   # 无父根: 旧形式
                else:
                    L_pos[:, j] = t_wpos_desired[:, j]
            else:
                L_pos[:, j] = np.einsum(
                    "fi,fij->fj", t_wpos_desired[:, j] - world_pos[:, p],
                    inv_world_rot[:, p])
        if p <= 0:
            world_pos[:, j] = L_pos[:, j]
        else:
            world_pos[:, j] = (np.einsum("fi,fij->fj", L_pos[:, j],
                                         t_world_rot[:, p]) + world_pos[:, p])

    # 根位置 proxy-bone 记录(2026-08-20: 世界位移不做 off_root 旋转; 【M2.2】行点
    # 变换; 【2026-09-20】局部改由动画父链反推, **世界**语义与 disp/x_local 不变)。
    if root_pair is not None:
        i_root, j_root = root_pair
        report.add(_tf.POLICY_ROOT_PROXY, True,
                   "a mapped motion contract root exists (dynamic carrier or "
                   "semantic pelvis)",
                   f"source '{src['names'][i_root]}'#{i_root} -> target "
                   f"'{tgt['names'][j_root]}'#{j_root}; scale={scale:.6f}; "
                   f"x_local={np.round(x_local, 4).tolist()}; world position kept, "
                   "local derived through the animated parent; displacement applied "
                   "once at this slot only", (j_root,))
    else:
        report.add(_tf.POLICY_ROOT_PROXY, False,
                   "a mapped motion contract root exists (dynamic carrier or "
                   "semantic pelvis)",
                   "no mapped root pair; root translation stays rest")

    return L_rot, L_pos, report


def _part_anchor_index(j, parents, part_set):
    """部件骨 ``j`` 的挂载锚点索引 = 沿父链上溯到的首个**非部件骨**。

    BMA 侧 ``graft_part._prepare_components`` 用同一拓扑定义 ``mount_tgt``; 这里独立
    按 ``parents`` 上溯, 保证锚点与真实 BSA 父链一致(源/目标各自的部件集由调用方给出)。
    循环或无可达锚点 ⇒ 报错(不得静默产出错误锚点)。
    """
    cur = int(parents[j])
    seen = set()
    while cur in part_set:
        if cur in seen:
            raise ValueError(f"graft: 部件骨链存在环 (index {cur})")
        seen.add(cur)
        cur = int(parents[cur])
    if cur < 0:
        raise ValueError(f"graft: 部件骨 {j} 无可达锚点 (raw parent {cur})")
    return cur


def _bone_world_chain(L_rot, L_pos, parents, j):
    """由**已写出的**局部 ``L_rot/L_pos`` 组合骨 ``j`` 的逐帧世界 (fc,4,4)。

    引擎门(E1 ASM:1158045-1158056): 只有 raw parent > 0 才合成, ``p <= 0`` 视为根
    (与 ``_retarget`` 组装局部时的门一致), 故 ``W = L[j] @ L[parent] @ ... @ L[root]``。
    """
    fc = L_rot.shape[0]
    chain = []
    cur = int(j)
    while cur > 0 and cur not in chain:
        chain.append(cur)
        cur = int(parents[cur])
    W = np.broadcast_to(np.eye(4, dtype=np.float64), (fc, 4, 4)).copy()
    for b in reversed(chain):
        L = np.zeros((fc, 4, 4), dtype=np.float64)
        L[:, :3, :3] = L_rot[:, b]
        L[:, 3, :3] = L_pos[:, b]
        L[:, 3, 3] = 1.0
        W = np.matmul(L, W)
    return W


def _frame_world4(rot, pos, i):
    """(fc,3,3)+(fc,3) → (fc,4,4) 行向量世界 (齐次行 [0,0,0,1])。"""
    n = rot.shape[0]
    W = np.zeros((n, 4, 4), dtype=np.float64)
    W[:, :3, :3] = rot[:, i]
    W[:, 3, :3] = pos[:, i]
    W[:, 3, 3] = 1.0
    return W


def _graft_drive_part_bones(L_rot, L_pos, src, tgt, pairs, src_part_idxs, tgt_part_idxs,
                            base_pose_fix=True):
    """把 graft 部件骨**刚性焊到目标挂载骨**上, 保留源的「部件相对其锚点」关系。

    【2026-09-20 取代】旧实现(2026-08-29 Bug11 修正版)写
    ``L_tgt = W_src[box] @ inv(W_tgt[parent])``, 使 ``W_tgt[box](f) == W_src[box](f)``
    —— 部件被钉在**源**绝对世界。跨 rig 时目标手骨世界 ≠ 源手骨世界, 部件因此离开目标手
    (bowman idle 实测弓根↔RightHand **0.4259** vs 源 0.1129; 见 
    「目标锚点相对刚性焊（2026-09-20 修正）」节)。现行策略(行向量/引擎空间):

        Q_src(f)       = W_src[part](f) @ inv(W_src[anchor_src](f))
        W_tgt[part](f) = Q_src(f) @ W_tgt[anchor_tgt](f)
        L_tgt[part](f) = W_tgt[part](f) @ inv(W_tgt[parent](f))

    - 锚点 = 目标部件骨沿 ``tgt["parents"]`` 上溯到的首个非部件骨(即 BMA 侧 ``mount_tgt``;
      弓→``RightHand``、箭袋→``Spine2``)。源锚点同法上溯。
    - ``W_tgt[*]`` 由**已写出的** ``L_rot/L_pos`` 沿父链组合 ⇒ 反推的局部就是引擎将要
      组合出的世界; ``parent`` 用真实目标 BSA 父骨(链顶=锚点, 内层=同链上一部件骨)。
    - **不变量**: ①相对变换 = 源关系 ``Q_src(f)``(实测 66 帧恒定); ②当
      ``W_tgt[anchor](f) == W_src[anchor](f)`` 时逐位复现旧结果
      (``Q_src @ W_src[anchor] == W_src[part]``); ③接触 = 源接触距离; ④刚体无漂移/无剪切。
    - 行向量约定下「部件相对锚点」= ``W_part @ inv(W_anchor)``; 任务书闭式
      ``W_anchor @ inv(H_t) @ A_t_rest`` 是列约定写法, 且误用**绑定** rest 关系
      (bowman 弓绑定关系 0.626 vs 动画握持 0.1129) ⇒ 实测 0.863/0.626, 见 spec 对照表。
    - ``tgt`` 的 ``rest_*`` 是静态 rest, 本策略不使用。``pairs`` 参数保留以兼容调用方
      (焊接只读两 rig 自身的 ``parents`` 拓扑, 不依赖名字映射)。
    """
    t_parents = tgt["parents"]
    s_parents = src["parents"]
    s_rot, s_pos = src["world_rot"], src["world_pos"]   # (fc,bc,3,3)/(fc,bc,3)
    part_t = [int(j) for j in tgt_part_idxs]
    part_s = [int(i) for i in src_part_idxs]
    if len(part_t) != len(part_s):
        raise ValueError("graft: 源/目标部件骨数量不一致 (%d vs %d); 调用方必须先按名对齐"
                         % (len(part_s), len(part_t)))
    # 位置配对必须同名: 否则会把 A 源的部件关系焊到 B 目标骨上(错位=静默错误输出)。
    s_names, t_names = src.get("names"), tgt.get("names")
    if s_names is not None and t_names is not None:
        bad = [(str(s_names[i]), str(t_names[j]))
               for i, j in zip(part_s, part_t)
               if str(s_names[i]) != str(t_names[j])]
        if bad:
            raise ValueError("graft: 源/目标部件骨配对错位(不同名): %s%s"
                             % (bad[:4], " ..." if len(bad) > 4 else ""))
    t_part_set = set(part_t)
    s_part_set = set(part_s)

    # 每个部件骨的锚点(目标/源各自上溯; 两侧由 graft 构造按名对应)。
    t_anchor = {j: _part_anchor_index(j, t_parents, t_part_set) for j in part_t}

    # §M6.4 常量基座修正（2026-09-24；2026-09-25 更正为作用到**完整** Q）。
    # C_a = S_rest[anchor_src] @ inv(T_rest[anchor_tgt])：把「源锚点 rest 基」换成
    # 「目标锚点 rest 基」。**必须同时作用于 Q 的旋转与平移**：只改旋转会让握把偏移
    # （在源锚点坐标系里）被目标锚点旋转乘 ⇒ 方向差 E ⇒ 弓"距离对、方向错"（游戏内=飘在手外）。
    # 依据：目标锚骨 rest 世界朝向与源锚骨差一个常量（bowman 手实测 137.79°），
    # 纯刚性焊会让部件整体偏转该常量（实测弓世界朝向误差 138.18°）；乘 C 后部件
    # **世界朝向**复现源（实测 138.18° → 0.3942°，20 剪辑），且位置落在目标手里。
    # 默认开启；回退 = `--legacy-part-weld`。
    s_rest_rot = src.get("rest_rot")
    t_rest_rot = tgt.get("rest_wrot")
    anchor_fix = {}
    for j, i in zip(part_t, part_s):
        a = t_anchor[j]
        if a in anchor_fix:
            continue
        if s_rest_rot is None or t_rest_rot is None or not base_pose_fix:
            anchor_fix[a] = np.eye(3)
        else:
            sa = _part_anchor_index(i, s_parents, s_part_set)
            anchor_fix[a] = np.matmul(np.asarray(s_rest_rot[sa], dtype=np.float64),
                                      np.linalg.inv(np.asarray(t_rest_rot[a],
                                                               dtype=np.float64)))

    anchor_world = {}          # 目标锚点逐帧世界(按锚点缓存)
    part_world = {}            # 部件逐帧世界 = Q'(=Q_src @ C) @ W_anchor
    for j, i in zip(part_t, part_s):
        a = t_anchor[j]
        if a not in anchor_world:
            anchor_world[a] = _bone_world_chain(L_rot, L_pos, t_parents, a)
        sa = _part_anchor_index(i, s_parents, s_part_set)
        Q = np.matmul(_frame_world4(s_rot, s_pos, i),
                      np.linalg.inv(_frame_world4(s_rot, s_pos, sa)))
        # §M6.4：C 必须作用到**完整** Q（旋转**和**平移）。只改旋转 ⇒ 握把偏移仍在
        # **源**锚点坐标系里被目标锚点旋转乘 ⇒ 方向差一个 E ⇒ 弓"距离对、方向错"（飘）。
        # `Q_src @ C` 是刚体变换，故部件仍刚性（无剪切）。
        C = anchor_fix[a]
        if not np.array_equal(C, np.eye(3)):
            Q[:, :3, :3] = np.einsum("fij,jk->fik", Q[:, :3, :3], C)
            Q[:, 3, :3] = np.einsum("fi,ij->fj", Q[:, 3, :3], C)
        part_world[j] = np.array(np.matmul(Q, anchor_world[a]), dtype=np.float64)

    # 写回局部: L = W_part @ inv(W_parent) (父=锚点或同链上一部件骨)。
    for j in part_t:
        p = int(t_parents[j])
        Wp = part_world.get(p)
        if Wp is None:
            Wp = anchor_world.get(p)
        if Wp is None:
            Wp = _bone_world_chain(L_rot, L_pos, t_parents, p)
        loc = np.matmul(part_world[j], np.linalg.inv(Wp))
        L_rot[:, j] = loc[:, :3, :3]
        L_pos[:, j] = loc[:, 3, :3]
    return L_rot, L_pos


def _load_native_target(args):
    """原生 .bma 目标适配器 + D1 尺寸策略 (2026-09-19 M1)。

    - preserve(默认): 精确保持目标 BMA 的 rest(inv(bind)),不改写任何文件;
      `tgt["output_prefix"]=0` 因为原生 BMA 已自带引擎占位槽 0..n-1(E4: BSA bc
      必须 == BMA bc,不能又加 3 个)。
    - match-source: 需显式 `--rest-scale` + `--out-bma`; 生成**新的配对 BMA**
      (原 `--target` 永不改写),再从该文件回读作为权威 rest → BSA 与它共享同一
      变换。任何缺失/覆盖/静默回退都 fail-loud。

    契约: 「原生 BMA 目标适配器」+「尺寸策略(D1)」节。
    """
    from npz_pipeline.native_target import NativeTargetError
    from npz_pipeline.paired_rig import (
        SIZE_POLICY_MATCH_SOURCE, PairedRigError, emit_paired_bma,
        plan_paired_rig)
    from npz_pipeline.native_target import load_native_bma_target

    if args.ground_y is not None:
        raise SystemExit(
            "[error] --ground-y 会改变原生目标 rest 却没有配对的 BMA(bind/顶点)"
            "同步改写; 原生目标下不支持。请先生成对应 BMA。")
    if args.graft_json:
        raise SystemExit(
            "[error] graft 要求部件骨已存在于目标 BMA; 原生 .bma 目标无法在此嫁接。")
    _out_abs = os.path.abspath(args.out)
    if _out_abs == os.path.abspath(args.target):
        raise SystemExit(
            "[error] --out 不能等于 --target: 那会用 BSA 覆盖目标 BMA。")
    if args.out_bma is not None and _out_abs == os.path.abspath(args.out_bma):
        raise SystemExit("[error] --out 不能等于 --out-bma。")

    policy = str(args.size_policy).replace("-", "_")
    try:
        rig = load_native_bma_target(args.target)
        if policy == SIZE_POLICY_MATCH_SOURCE:
            plan = plan_paired_rig(
                rig, policy, rest_scale=args.rest_scale,
                new_bma_path=args.out_bma)
            emit_paired_bma(plan)
            print(f"[info] match-source: 生成配对 BMA {plan.new_bma_path} "
                  f"(rest scale {plan.rest_scale:.6f}); 原 {args.target} 未改写")
            rig = load_native_bma_target(plan.new_bma_path)  # 回读权威 rest
        else:
            if args.rest_scale is not None or args.out_bma is not None:
                raise SystemExit(
                    "[error] preserve 策略不接受 --rest-scale/--out-bma"
                    "(要保持目标 BMA 原尺寸/精确 rest)。")
        print(f"[info] 原生 BMA 目标: {len(rig.names)} 骨, 槽位 {rig.engine_slots[0]}..."
              f"{rig.engine_slots[-1]}, BSA 前缀={rig.output_prefix} (bc=BMA bc)")
        tgt_dict = rig.to_retarget_target()
        # 配对校验用的权威 rig(输出后回读 BSA 与之对账)。
        tgt_dict["_native_rig"] = rig
        # 权重区域证据必须与权威 rest **同一个文件**: preserve
        # 下权威=原始 --target; match-source 下权威=刚生成并回读的配对 BMA(rest 已按
        # rest_scale 缩放, 实测槽 3/5/7 的 centroid/pivot/bbox 精确 ×1.5)。若仍读
        # args.target, 区域停留在旧尺度而 tgt rest 已缩放 ⇒ foreign 枢轴包含检验全部
        # 落空, 角色冲突被静默漏检(match-source rest_scale=1.5 实测槽 5 冲突消失)。
        _regions = _load_target_regions(rig.path or args.target)
        if not _regions:
            raise SystemExit(
                "[error] 原生目标无法读取非空权重区域证据; 拒绝在无几何/角色证据时"
                "静默判定移植成功(/M2.10)。")
        tgt_dict["_regions"] = _regions
        return tgt_dict
    except (NativeTargetError, PairedRigError) as e:
        raise SystemExit(f"[error] 原生目标不支持: {e}")


def main():
    ap = argparse.ArgumentParser(
        description="把 NPZ 自有格式动画重定向到新模型骨架并输出 BSA",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("npz", help="输入 NPZ(bma_bsa_to_npz.py 导出,需含 BSA 动画块)")
    ap.add_argument("--target", required=True, help="目标模型 Mixamo FBX / GLB")
    ap.add_argument("--out", required=True, help="输出 BSA 路径")
    ap.add_argument("--up-axis", choices=("auto", "x", "y", "z"), default="auto",
                    help="FBX 目标 up 轴归一（2026-09-19）: auto=几何检测; y=不旋转; "
                         "z/x=旋转到 Y-up 再走 Ry180。两管线须与 fbx_to_bma 同值。"
                         "GLB 目标忽略本项。见  'FBX up-axis 归一'。")
    ap.add_argument("--mapping", default=None, help="可选骨映射 json(支持 {\"bones\": {}} 或扁平 {})")
    ap.add_argument("--game-scale", type=float, default=75.0,
                    help="目标模型 cm→游戏单位比例 (FBX 的 Mixamo cm 用 75; "
                         "全部用米的 GLB 用 0.75, 同 glb_to_bsa 的 variant-D 约定. "
                         "--auto-scale 给定时忽略)")
    ap.add_argument("--auto-scale", action="store_true",
                    help="自动计算 --game-scale = 目标mesh Yspan / 源head骨v_end世界Y "
                         "(源高取自本 NPZ 的 bone_v_end = 世界坐标, 不受 adaptive 影响; "
                         "与 glb_to_bma --auto-scale 同式, 二者必同值)")
    ap.add_argument("--fix-head-height", action="store_true",
                    help="可选端效器位置补偿: 目标骨架脊柱比源短(丢中间骨)时, "
                         "头端位置会下沉; 本选项把目标头端的世界高度钉到源头端高度 "
                         "(绕颈/上脊柱最小旋转). 默认关闭.")
    ap.add_argument("--use-aim", action="store_true",
                    help="【默认关闭】启用四肢 aim 策略。"
                         "实测(2026-09-24)：aim 能把骨→子骨**方向**误差压到 0.39°，但代价是"
                         "**丢失源滚转**（D_b 跨帧漂移达 76.8–179.4°）。默认关闭时四肢走"
                         "普通 rest 相对式（D_b ≤0.76°，仅余一个 25–28° 的**常量** rest 方向差，"
                         "属 bind/rest 基座问题，见 §M6.9）。swing-twist 变体在镜像对(R 侧)上"
                         "仍有未解缺陷，已记录，不在默认路径。")
    ap.add_argument("--legacy-world-transport", action="store_true",
                    help="【已取代，仅供 A/B 与回滚】恢复「对每个已映射骨运输世界位置」的"
                         "旧平移通道策略(/「M2 后续修正」)。"
                         "默认使用 §M6.3 的行业标准策略(same_rig=Animation / "
                         "cross_rig=Skeleton)。")
    # ── 原生 BMA 目标 + D1 尺寸策略 (2026-09-19 M1) ──────────────────
    # --target 以 .bma 结尾时走原生路径: 无 GLB 中转、无隐式 3-slot 前缀,
    # BSA bc = BMA bc(the engine attach-count gate)。尺寸/配对契约见 。
    ap.add_argument("--size-policy", choices=("preserve", "match-source"),
                    default="preserve",
                    help="原生 .bma 目标的尺寸策略: preserve=保持目标 BMA 原尺寸/精确 rest; "
                         "match-source=按 --rest-scale 生成**新的配对 BMA+BSA**(原 BMA 不改写, "
                         "需 --out-bma)。FBX/GLB 目标忽略本项。")
    ap.add_argument("--rest-scale", type=float, default=None,
                    help="match-source 的显式 rest 缩放 (均匀放缩 rest 枢轴/绑定平移/顶点); "
                         "缺失即报错, 绝不从根高启发式静默推导。")
    ap.add_argument("--out-bma", default=None,
                    help="match-source 生成的新 BMA 路径 (必须 != --target; 原文件永不覆盖)。")

    # ── 部件嫁接（graft）选项 ───────────────────────────────────────
    ap.add_argument("--graft-json", default=None,
                    help="bma-viewer 导出的 graft JSON：把其中部件（box* 骨 + 网格）"
                         "追加进目标骨架引擎表示,使源 BSA 逐帧驱动这些部件骨。"
                         "需配合 --target 已是同一目标(与 fbx_to_bma 同 --graft-json)。")
    ap.add_argument("--attach-bone", default=None,
                    help="覆盖挂载父骨：目标骨名（默认按 graft 挂载父骨名自动 "
                         "canonical 匹配 + L/R 镜像换边）。")
    ap.add_argument("--part-offset", nargs=3, type=float, default=None,
                    metavar=("TX", "TY", "TZ"),
                    help="挂载微调平移（游戏单位，默认 0 0 0）。")
    ap.add_argument("--part-rotate", nargs=3, type=float, default=None,
                    metavar=("RX", "RY", "RZ"),
                    help="挂载微调欧拉角（度，XYZ，默认 0 0 0）。")
    ap.add_argument("--allow-no-part", action="store_true",
                    help="graft JSON 无 box* 部件骨、或挂载父骨全不可解析时，允许产出"
                         "不带部件的 BSA（默认 fail-loud 报错退出；非 box 部件本轮不支持）。")
    ap.add_argument("--base-pose-align", action="store_true",
                    help="【§M6.10，默认关闭；**已知不可交付**】基座姿态对齐的实验开关（式 a）："
                         "参考姿态取源 rest ⇒ T_W = S_W，并把映射骨局部偏移换成源方向×目标长度。"
                         "数值全部达标（方向 0.39°、D_b 0.72°、弓 0.3942°），但**未重烘网格时"
                         "渲染会破坏网格**（实测身体扭曲，见 spec §M6.10 与 "
                         "_m6/SRC_vs_TGT_idle_f00.png 第三列）。仅供变体 d（重烘网格）"
                         "开发用；与 --use-aim 互斥。")
    ap.add_argument("--legacy-part-weld", action="store_true",
                    help="【已取代】恢复 M6.4 之前的部件相对焊：`W_tgt[part] = Q_src @ W_anchor`，"
                         "不施加常量基座修正 C_a。默认启用 C_a（`base_pose_fix=True`）："
                         "实测弓世界朝向误差 138.1848° → 0.3942°、弓↔手 = 源 0.112887、"
                         "部件仍刚性（p95 边长比 ≈1，见 test_base_pose_fix_keeps_contact_and_rigidity）。")
    ap.add_argument("--ground-y", type=float, default=None,
                    help="网格地面对齐：把目标 rest 世界 + 部件骨平移 y += GY"
                         "（游戏单位），与 fbx_to_bma 同 --ground-y 保持一致。")
    args = ap.parse_args()
    reject_part_adjust_args(args.part_offset, args.part_rotate)   # §M6.7 fail-loud

    if args.auto_scale:
        if os.path.splitext(args.target)[1].lower() == ".bma":
            raise SystemExit(
                "[error] --auto-scale 不适用于原生 .bma 目标(rest 已烘焙进 BMA)。"
                "源尺寸匹配请用 --size-policy match-source --rest-scale F --out-bma NEW.bma "
                "(生成新的配对 BMA+BSA)。")
        from auto_game_scale import compute_game_scale, source_head_y_from_npz
        h = source_head_y_from_npz(args.npz)
        args.game_scale = compute_game_scale(args.target, h)
        print(f"[info] --auto-scale: source head Y={h:.4f}, "
              f"--game-scale={args.game_scale:.4f} (glb_to_bma must use the same)")

    # --mapping: 旧 JSON 格式经**校验适配器**接入(M2.4); 缺失/歧义/冲突目标 fail-loud,
    # 不再静默丢弃(旧实现会把找不到的目标名悄悄跳过, 例如 sandgolem_map.json 的 4 条)。
    extra = None
    if args.mapping:
        from npz_pipeline.correspondence import (
            CorrespondenceError, parse_legacy_name_map)
        with open(args.mapping, encoding="utf-8") as f:
            data = json.load(f)
        try:
            extra = parse_legacy_name_map(data)
        except CorrespondenceError as e:
            raise SystemExit(f"[error] --mapping 非法: {e}")

    # M1 预检(2026-09-19): 在任何 FK 之前校验源动画块的 shape/索引/有限性/四元数,
    # 并给出可复用的内存 SourceClip(set-level 作业复用同一份源)。契约:
    # 「Schema」+ npz_pipeline/source_clip.py。
    from npz_pipeline.source_clip import SourceClipError, load_source_clip
    try:
        _clip = load_source_clip(args.npz)
    except SourceClipError as e:
        raise SystemExit(f"[error] 源动画块非法: {e}")
    print(f"[info] 源动画块: {_clip.frame_count} 帧 x {_clip.bone_count} 骨 "
          f"(RAW 校验通过)")

    src = _load_source(args.npz)
    d = np.load(args.npz, allow_pickle=True)
    src_weapon = _source_weapon(src, d)

    ext = os.path.splitext(args.target)[1].lower()
    _tgt_up_axis = "y"
    _native_target = False
    if ext == ".fbx":
        t_names, t_parents, W_col, _tgt_up_axis = _load_target_fbx(
            args.target, args.up_axis)
        if _tgt_up_axis != "y":
            print(f"[info] Target FBX up-axis -> {_tgt_up_axis} (旋转到 Y-up)")
    elif ext == ".glb":
        t_names, t_parents, W_col = _load_target_glb(args.target)
    elif ext == ".bma":
        # 原生 BMA 目标 (2026-09-19 M1): 无 GLB 中转, 无隐式 3-slot 前缀。
        # 契约: 「原生 BMA 目标适配器」节。
        tgt = _load_native_target(args)
        _native_target = True
    else:
        raise SystemExit(f"不支持的目标格式: {ext} (仅 .bma / .fbx / .glb)")

    if _native_target:
        tgt_weapon = None
    else:
        tgt_weapon = _target_weapon_blade(args.target, args.game_scale,
                                          up_axis=_tgt_up_axis)
        tgt = _target_engine(t_names, t_parents, W_col, args.game_scale)

    # ── 网格地面对齐（--ground-y）─────────────────────────────────
    # 平移所有目标 rest 世界 y += gy,再按父链重算 local,使 rig 整体抬高 gy
    # (与 fbx_to_bma --ground-y 一致,保证 skinning 不脱节)。部件骨随后
    # 以已对齐的挂载父骨世界为基准,自动继承该平移。
    if args.ground_y is not None:
        _gy = float(args.ground_y)
        _n = len(tgt["names"])
        _w = np.zeros((_n, 4, 4), dtype=np.float64)
        for _r in range(_n):
            _wp = np.array(tgt["rest_wpos"][_r], dtype=np.float64)
            _wp[1] = _wp[1] + _gy
            tgt["rest_wpos"][_r] = _wp
            _w[_r, :3, :3] = tgt["rest_wrot"][_r]
            _w[_r, 3, :3] = tgt["rest_wpos"][_r]
            _w[_r, 3, 3] = 1.0   # 齐次行必须置1，否则世界矩阵奇异→inv失败→except 误加 gy 到局部位置
        for _r in range(_n):
            _p = int(tgt["parents"][_r])
            if _p >= 0:
                try:
                    _loc = _w[_r] @ np.linalg.inv(_w[_p])
                    tgt["rest_lpos"][_r] = _loc[3, :3].copy()
                    tgt["rest_lrot"][_r] = _loc[:3, :3].copy()
                except np.linalg.LinAlgError:
                    # 退化父骨（世界矩阵奇异）：仅平移 local，保持骨骼稳定
                    _lp = np.array(tgt["rest_lpos"][_r], dtype=np.float64)
                    _lp[1] = _lp[1] + _gy
                    tgt["rest_lpos"][_r] = _lp
            else:
                tgt["rest_lpos"][_r] = tgt["rest_wpos"][_r].copy()
        print(f"[info] Ground-align: shifted target rest y by +{_gy:.4f}")

    # ── 部件嫁接（graft）────────────────────────────────────────────
    _graft_src_idxs, _graft_tgt_idxs = None, None
    if args.graft_json:
        _graft = load_graft(args.graft_json)
        try:
            _nb = graft_target_engine(
                tgt, _graft, args.game_scale,
                attach_bone=args.attach_bone,
                part_offset=args.part_offset, part_rotate=args.part_rotate,
                allow_no_part=args.allow_no_part,
            )
        except ValueError as _e:
            raise SystemExit(f"[error] {_e}")
        print(f"[info] Grafted {len(_nb)} part bone(s) into BSA target: {_nb}")
        # 记录被赋能部件骨(仅 graft_target_engine 实际追加的 _nb)的 源/目标索引, 按名配对。
        # 【2026-09-20】两列表必须**同步追加**(只在两者都存在时), 否则 zip 会错位把 A 源的
        # 部件关系焊到 B 目标骨上; 缺失一侧的部件骨只报告、不驱动(fail-loud 由 spec graft
        # 节覆盖 "无任何部件链" 的情形)。
        _tnames = list(tgt["names"])
        _src_names = list(src["names"])
        _graft_tgt_idxs, _graft_src_idxs = [], []
        _unmatched_part = []
        for nm in _nb:
            if nm in _tnames and nm in _src_names:
                _graft_tgt_idxs.append(_tnames.index(nm))
                _graft_src_idxs.append(_src_names.index(nm))
            else:
                _unmatched_part.append(nm)
        if _unmatched_part:
            print(f"[warn] Graft drive: 源/目标缺一侧的部件骨不驱动: {_unmatched_part}")
        print(f"[info] Graft drive: src box idx={_graft_src_idxs} tgt box idx={_graft_tgt_idxs}")

    # ── 对应决策模型(M2.4) ─────────────────────────────────────────
    # 骨身份 = 原始索引; 决策按 index 记录, 名字只作显示/搜索证据。原生 BMA 目标额外
    # 提供**实测权重区域**作为几何证据(可检出"槽名与权重角色不一致", 见 )。
    from npz_pipeline.correspondence import (
        CorrespondenceError, refresh_region_evidence, resolve_mapping)
    # 区域证据由 _load_native_target 按**权威** BMA(配对路径)读入并挂在 tgt 上,
    # 见 (不得在此用 args.target 猜路径)。
    _regions = tgt.get("_regions") if _native_target else None
    try:
        _map = resolve_mapping(src, tgt, overrides=extra, regions=_regions)
    except CorrespondenceError as e:
        raise SystemExit(f"[error] 骨映射失败: {e}")
    pairs = dict(_map.pairs)
    # L/R 换边改为 chirality 自动检测门控(2026-08-26): 目标 rig 与源镜像时才换边。
    # 旧无条件 _swap_left_right 对同约定目标(游戏 rig→游戏 rig)会错误换边。
    _lr_swapped = False
    if _pairs_mirrored(src, tgt, pairs):
        pairs = _swap_left_right(pairs, src["names"], tgt["names"])
        _lr_swapped = True
        # 换边改变了"哪些目标槽被映射", 角色证据必须对**最终**映射重算。
        refresh_region_evidence(_map, _regions, tgt, pairs)

    _root_pair, _motion = _select_root_pair(src, tgt, pairs, _clip.positions)
    root_pair = _root_pair

    src_h = _skeleton_height(src["rest_pos"], src["names"])
    tgt_h = _skeleton_height(tgt["rest_wpos"], tgt["names"])
    scale = tgt_h / src_h if abs(src_h) > 1e-6 else 1.0

    L_rot, L_pos, _report = _retarget(src, tgt, pairs, root_pair, scale,
                                      src_weapon=src_weapon, tgt_weapon=tgt_weapon,
                                      fix_head_height=args.fix_head_height,
                                      use_aim=args.use_aim,
                                      legacy_world_transport=args.legacy_world_transport,
                                      base_pose_align=args.base_pose_align)
    _report.add(_tf.POLICY_LR_SWAP, _lr_swapped,
                "chirality detection found the target rig mirrored relative to the "
                "source (rest world x sign majority vote)",
                ("left/right target bones exchanged for the mapped pairs"
                 if _lr_swapped else "not mirrored; pairs kept as resolved"))
    _report.add(_tf.POLICY_ROOT_PROXY + "_motion_contract", True,
                "motion contract resolved from RAW local translation activity",
                _motion.detail, (() if _motion.root_source_index is None
                                 else (_motion.root_source_index,)))

    # 部件骨驱动(2026-09-20 目标锚点相对刚性焊): 把 graft 部件骨逐帧世界=源的
    # 「部件相对其锚点」关系 @ 目标锚点世界 ⇒ 部件随目标手/脊柱动且保持源握持关系。
    # (旧 2026-08-28/08-29 策略把部件钉在**源**绝对世界, 跨 rig 时离开目标手, 已取代;
    #  见 「目标锚点相对刚性焊」。)
    if _graft_src_idxs and _graft_tgt_idxs:
        L_rot, L_pos = _graft_drive_part_bones(
            L_rot, L_pos, src, tgt, pairs, _graft_src_idxs, _graft_tgt_idxs,
            base_pose_fix=not args.legacy_part_weld and not args.base_pose_align)
        print(f"[info] Graft drive: 已把 {len(_graft_tgt_idxs)} 部件骨焊到目标锚点")
        _report.add(_tf.POLICY_GRAFT, True,
                    "graft part bones exist in both source and target",
                    f"{len(_graft_tgt_idxs)} part bone(s) welded to the target "
                    "anchor with the source part-vs-anchor relation preserved",
                    _graft_tgt_idxs)
    else:
        _report.add(_tf.POLICY_GRAFT, False,
                    "graft part bones exist in both source and target",
                    "no graft part pair in this run")


    # 输出 BSA: prefix 恒等占位槽 + 目标骨序。
    # FBX/GLB 目标: prefix=3(scene root/rootdummy/dummy01)。原生 BMA 目标:
    # prefix=0 —— 原生 BMA 已自带这些引擎槽(E4 要求 BSA bc == BMA bc, 不能重复加 3)。
    fc = L_rot.shape[0]
    n = len(tgt["names"])
    _prefix = int(tgt.get("output_prefix", 3))
    bc = _prefix + n
    frames = []
    for f in range(fc):
        fr = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))] * _prefix
        for j in range(n):
            # 引擎 child-first 行向量: 局部旋转 = q2m(q).T = L_rot => q = mat_to_quat(L_rot.T)
            q = _mat_to_quat(L_rot[f, j].T)
            p = (float(L_pos[f, j, 0]), float(L_pos[f, j, 1]), float(L_pos[f, j, 2]))
            fr.append((p, q))
        frames.append(fr)
    header = {
        "version_lo": 0,
        "version_hi": 2,
        "label_anim_header": 0x00146521,
        "reserved": 0,
        "bone_count": bc,
    }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    write_bsa(args.out, header, frames)

    # 原生目标: 写完回读, 与权威 BMA rest 对账(AC8: 未改动的 BMA 不得配不同尺寸的
    # rest; preserve/match-source 两条路径都必须 median ratio == 1.0)。
    if _native_target and tgt.get("_native_rig") is not None:
        try:
            from bsa_io import read_bsa as _read_bsa_rb
            from npz_pipeline.paired_rig import validate_rest_pair as _vpair
            _rig_used = tgt["_native_rig"]
            _hdr_rb, _frames_rb = _read_bsa_rb(args.out)
            if int(_hdr_rb["bone_count"]) != _rig_used.n_bones:
                raise SystemExit(
                    f"[error] 配对校验: BSA bc {_hdr_rb['bone_count']} != "
                    f"目标 BMA bc {_rig_used.n_bones} (E4 the engine attach-count gate)")
            _med = _vpair(_rig_used, _frames_rb)
            print(f"[info] 配对校验: BSA rest == 目标 BMA rest "
                  f"(median ratio {_med:.6f})")
        except SystemExit:
            raise
        except Exception as e:
            raise SystemExit(f"[error] 配对校验失败: {e}")

    print(f"[info] 源骨架: {len(src['names'])} 骨, 目标骨架: {n} 骨, 映射 {len(pairs)} 对")
    if args.fix_head_height:
        print("[info] --fix-head-height: 已启用头部端效器位置补偿(目标头端高度钉到源头端高度)")
    dropped = sorted(src["names"][i] for i in range(len(src["names"])) if i not in pairs)
    print(f"[info] 丢弃(源有目标无): {len(dropped)} 骨: {', '.join(dropped)}")
    static = sorted(tgt["names"][j] for j in range(n) if j not in pairs.values())
    print(f"[info] 保持 rest(目标未映射): {len(static)} 骨: {', '.join(static)}")
    if root_pair is not None:
        i_root, j_root = root_pair
        print(f"[info] 根位置 proxy: 源[{src['names'][i_root]}] -> 目标[{tgt['names'][j_root]}]")
    else:
        print("[warn] 未找到根对,根位置保持 rest")
    print(f"[info] 高度比 scale = {tgt_h:.4f} / {src_h:.4f} = {scale:.4f}")
    if src_weapon is not None:
        swb, sbl, sbr = src_weapon
        sw_hand = _nearest_hand_ancestor(src, swb)
        weld = (np.round(src['rest_rot'][sw_hand].T @ sbr, 3)
                if sw_hand is not None else None)
        print(f"[info] 源武器检测: 骨={src['names'][swb]}(#{swb}) "
              f"blade_world_rest={np.round(sbr,3)} "
              f"(hand-frame weld={weld})")
    else:
        print("[warn] 源武器检测: 未发现武器簇(裸手/武器太小)")
    if tgt_weapon is not None:
        print(f"[info] 目标武器检测: 骨={tgt['names'][tgt_weapon[0]]}(#{tgt_weapon[0]}) "
              f"rest_blade_world={np.round(tgt_weapon[1],3)}")
    else:
        print("[warn] 目标武器检测: 未发现(blade-align 不启用, 回退 rest 相对式)")
    # ── 决策/策略诊断(M2.3/M2.4): 每个决策与每个策略都可检视 ─────────
    for _line in _map.diagnostic_lines():
        print(f"[map] {_line}")
    for _line in _report.lines():
        print(f"[policy] {_line}")

    # 真值状态: 有角色冲突 / 未解析权重区域 / 未解析源骨 时**不得**报成功
    # (机器检查通过 != 移植成功)。
    if _map.status == "passed":
        print(f"[ok] Wrote {args.out}: {fc} frames, {bc} bones "
              f"({os.path.getsize(args.out)} bytes)")
    else:
        print(f"[needs_review] Wrote {args.out}: {fc} frames, {bc} bones "
              f"({os.path.getsize(args.out)} bytes) -- STATUS={_map.status}, "
              "NOT a validated port")
        for _rc in _map.role_conflicts:
            print(f"[needs_review] role conflict slot {_rc.target_index} "
                  f"'{_rc.target_name}': {_rc.message}")
        if _map.role_conflicts or _map.required_regions:
            print("[needs_review] 可见区域绑定的骨与区域几何不一致; 正确行为需要**重绑目标 "
                  "BMA 的顶点权重**(把头区顶点移到枢轴落在该区域的槽), 属重新蒙皮/"
                  "重新绑定, 超出动画移植范围。本轮不重绑、不冻结调色板、不按名字宣告成功 "
                  "。")
        if _map.unresolved_source:
            print(f"[info] 丢弃(源有目标无/无候选) {len(_map.unresolved_source)} 骨 "
                  "(源独有骨按设计丢弃, 不影响状态): "
                  + ", ".join(d.source_name for d in _map.unresolved_source[:12]))


if __name__ == "__main__":
    main()
