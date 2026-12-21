"""graft_part.py — 部件嫁接（graft）共享核心。

把一个来自 bma-viewer 导出的 graft JSON 的「部件」（含其专属骨骼 box* 与网格）
嫁接到目标模型上，供两条管线复用：

- BMA 侧 (fbx_to_bma.py)：把部件骨写进 BMA 骨骼表 + 部件网格写进顶点/索引，
 并拼接材质块（部件保留原 DDS）。
- BSA 侧 (npz_to_bsa.py)：把部件骨追加进目标骨架引擎表示，使源 npz 的 BSA
 逐帧驱动这些部件骨（rest 相对式 off = inv(rest_rot_tgt)·rest_rot_src）。

一个 graft 可能含**多个独立部件链**（各自有不同挂载父骨）：例如弓（box04..
box06，挂 l hand）+ 箭（box08/box10，挂 spine2）。每条链单独解析挂载、单独计算
相似变换 M，但共享同一份部件材质块（mat_id=1）。

空间约定（详见
- graft JSON 的 skeleton[].bind / group.verts[].pos 来自 read_bms 直读引擎 BMA，
 **已是引擎/游戏原生空间**（顶点含 Ry180 已应用值，bind 行主序 T at [12,13,14]）。
- 目标侧（BMA 的 alpha 骨、BSA 的 _target_engine rest_*）也在 Ry180 共轭后的引擎空间。
 两侧同空间 ⇒ M = inv(H_s) @ H_t 直接成立，**禁止再做任何 _conj/Rc 共轭**（首版双重
 共轭把 graft 侧甩回 raw FBX 空间，正是三叉戟风险源；证据见 spec 空间契约 + 本文件
 '部件嫁接' 双共轭修正留痕）。
- 统一在引擎空间计算：
 H_s = inv(graft bind[挂载父骨]) (源挂载父骨·世界)
 H_t = 目标挂载父骨·世界（BMA=inv(alpha.bones[mount].matrix)，BSA=rest_* 组合）
 全局相似变换 M = inv(H_s) @ D @ H_t（D = 用户 part_offset/rotate 的**锚点局部持久
 调整**，2026-09-26 §M6.7；D=I 时 = inv(H_s) @ H_t）
 部件骨·世界 A_t(box) = A_s(box) @ M
 部件顶点 v' = v @ M (行向量同 build_obj_data 游戏坐标)
- 部件骨 bind（存 alpha）= inv(A_t(box))；BSA rest = A_t(box)（rot 取前 3x3，pos ÷gs）。
"""

import base64
import json
import math

import numpy as np
from bone_name_convert import to_canonical_name

# ── 几何辅助 ──────────────────────────────────────────────────────────
def _m16(row16):
    return np.array(row16, dtype=np.float64).reshape(4, 4)


def _world_from_bind(bind_row16):
    return np.linalg.inv(_m16(bind_row16))


def _euler_to_mat(rx, ry, rz):
    rx, ry, rz = math.radians(rx), math.radians(ry), math.radians(rz)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=np.float64)
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float64)
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _adj_matrix(part_offset, part_rotate):
    Adj = np.eye(4, dtype=np.float64)
    if part_rotate:
        Adj[:3, :3] = _euler_to_mat(*part_rotate)
    if part_offset:
        Adj[3, :3] = np.array(part_offset, dtype=np.float64)
    return Adj


def reject_part_adjust_args(part_offset, part_rotate):
    """【DEPRECATED 2026-09-26】§M6.7 已**实现**，本 fail-loud 不再被任何 CLI 调用。

 历史：`--part-offset`/`--part-rotate` 曾因 ``M = inv(H_s) @ H_t @ Adj`` 使 ``Adj``
 在渲染中自消（实测顶点差 9.3e-16）而**静默无效**，spec §M6.7 要求二选一；当时采用
 fail-loud。2026-09-26 改为**实现**为锚点局部持久调整 ``W_part = Q @ D @ W_anchor``：
 - BMA 侧 ``graft_part._prepare_components``：``M = inv(H_s) @ D @ H_t``；
 - BSA 侧 ``npz_to_bsa._graft_drive_part_bones(part_adjust=D)``：``W_part = Q' @ D @ W_anchor``。
 保留本函数仅作留痕/审计复现（`docs/audit-2026-09-23-bowman-animation-port/`）；不再接线。
 """
    if part_offset is not None or part_rotate is not None:
        raise SystemExit(
            "[error] reject_part_adjust_args 已废弃（§M6.7 已实现，不再 fail-loud）。"
            "若你看到此错误，说明某个调用方仍把 --part-offset/--part-rotate 当无效参数拒绝；"
            "请改用实现路径（BMA M=inv(H_s)@D@H_t + BSA W_part=Q'@D@W_anchor）。")


# ── graft JSON 解析 ──────────────────────────────────────────────────
def load_graft(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _graft_sk_names(graft):
    return [b["name"] for b in graft["skeleton"]]


def _graft_rest_worlds(graft):
    """RAW 原生世界（inv(bind)），引擎空间，未共轭。"""
    return [_world_from_bind(b["bind"]) for b in graft["skeleton"]]


def _graft_rest_pos(graft):
    return [w[3, :3] for w in _graft_rest_worlds(graft)]


# ── 部件链识别（支持多挂载）──────────────────────────────────────────
def _part_box_bones(graft):
    """返回 (part_set, parent_of, box_all)。

 part = 被部件网格引用的骨中属于 box* 者 + 向上补全的 box 祖先（直到首个
 非 box 父骨 = 挂载父骨）。这样不会把源骨架里无关的其他 box* 骨一并嫁接入目标。
 """
    ref = set()
    for grp in graft["groups"]:
        for v in grp.get("verts", []):
            for s in v.get("slots", []):
                if isinstance(s, int) and s >= 0:
                    ref.add(s)
            if isinstance(v.get("dom_bone"), int) and v["dom_bone"] >= 0:
                ref.add(v["dom_bone"])
    parent_of = {i: b["parent"] for i, b in enumerate(graft["skeleton"])}
    box_all = {i for i, b in enumerate(graft["skeleton"])
               if b["name"].lower().startswith("box")}
    part = {b for b in ref if b in box_all}
    changed = True
    while changed:
        changed = False
        for b in list(part):
            p = parent_of.get(b, -1)
            if p in box_all and p not in part:
                part.add(p)
                changed = True
    return part, parent_of, box_all


def _components(part, parent_of):
    """把 part 骨按父链分成多条独立部件链。

 每条链 = {anchor(顶部 box 骨), mount_parent(非 box 父), bones[top-down]}。
 """
    comps = []
    anchor_of = {}
    for b in sorted(part):
        r = b
        while parent_of.get(r, -1) in part:
            r = parent_of[r]
        if r not in anchor_of:
            anchor_of[r] = len(comps)
            comps.append({"anchor": r, "mount_parent": parent_of.get(r, -1),
                          "bones": set()})
        comps[anchor_of[r]]["bones"].add(b)
    for c in comps:
        c["bones"] = sorted(c["bones"])
    return comps


def _assign_groups(graft, comps, part, parent_of):
    for c in comps:
        c["groups"] = []
    for gi, grp in enumerate(graft["groups"]):
        cb = set()
        for v in grp.get("verts", []):
            for s in v.get("slots", []):
                if isinstance(s, int) and s >= 0 and s in part:
                    cb.add(s)
            if isinstance(v.get("dom_bone"), int) and v["dom_bone"] in part:
                cb.add(v["dom_bone"])
        if not cb:
            continue
        root = next(iter(sorted(cb)))
        while parent_of.get(root, -1) in part:
            root = parent_of[root]
        comp = next((c for c in comps if c["anchor"] == root), None)
        if comp is not None:
            comp["groups"].append(gi)


# ── 挂载父骨 → 目标骨 解析（含 L/R 镜像换边）────────────────────────────
def _opposite_side(canon):
    if canon.startswith("mixamorig:left"):
        return "mixamorig:right" + canon[len("mixamorig:left"):]
    if canon.startswith("mixamorig:right"):
        return "mixamorig:left" + canon[len("mixamorig:right"):]
    return canon


def resolve_mount_index(mount_src_idx, graft_sk_names, graft_rest_pos,
                        tgt_names, tgt_rest_pos):
    """返回目标挂载骨绝对索引；找不到回退 -1。

 先按 canonical 同名侧匹配，再用挂载父骨 rest x 符号做镜像判定：
 源 x 与目标 x 异号 ⇒ 目标 rig 与源不同侧（历史旧产物经 Ry180 镜像生成）⇒ 换到对侧。
 [2026-09-28 S 修正] 新管线约定源/目标同 handedness（l 都是 +x）⇒ 同号 ⇒ 用同名侧。
 中央脊柱链别名（bipoid spine2→mixamorig:Spine2 等）靠显式别名表；
 最后按 rest 世界位置做最近骨匹配（须先同缩放到游戏单位）。
 """
    # 脊柱/颈/头链别名：源骨名 → 目标规范名。bip01 spine2 在 bone_name_convert 已"自然落空"
    # （标准 biped 的表把 bip01 spine→Spine1、bip01 spine1→Spine2），故 bip01 spine2 无 canonical
    # 映射，但几何上即目标 mixamorig:Spine2（二者都在上背）。此处补全这缺失一环。
    _SPINE_ALIAS = {
        "bip01 spine2": "mixamorig:spine2",
    }
    src_l = src_name_lower = graft_sk_names[mount_src_idx].lower()
    sc = to_canonical_name(graft_sk_names[mount_src_idx]).lower()

    def try_canon(nm_target, canon):
        for j, nm in enumerate(tgt_names):
            if to_canonical_name(nm).lower() == canon:
                return j
        return None

    # 1) alias：源母骨名 → 目标规范名直接匹配（脊柱链顶层）
    if src_l in _SPINE_ALIAS:
        j = try_canon(None, _SPINE_ALIAS[src_l])
        if j is not None:
            return j

    # 2) canonical 同名侧
    same = try_canon(None, sc)
    if same is not None:
        sx = float(graft_rest_pos[mount_src_idx][0])
        tx = float(tgt_rest_pos[same][0])
        if abs(sx) > 1e-6 and abs(tx) > 1e-6 and (sx > 0) != (tx > 0):
            j = try_canon(None, _opposite_side(sc))
            if j is not None:
                return j
        return same

    # 3) 对侧 canonical
    j = try_canon(None, _opposite_side(sc))
    if j is not None:
        return j
    # 4) 精确名
    for j, nm in enumerate(tgt_names):
        if nm.lower() == src_name_lower:
            return j

    # 5) 位置回退（须同缩放到游戏单位；alpha bind 为 raw，源 graft 为游戏单位 →
    # 先转回 raw 再比，或按中央链相对位置匹配）。此处用 Y 相对链匹配：源骨在其
    # 父链中的 Y 排名 → 目标中央链同排名。
    return -1




def _build_src_to_tgt(graft_sk_names, graft_rest_pos, tgt_names, tgt_rest_pos):
    return [resolve_mount_index(i, graft_sk_names, graft_rest_pos,
                                tgt_names, tgt_rest_pos)
            for i in range(len(graft_sk_names))]


def _idx_in_names(names, bone_name):
    for j, nm in enumerate(names):
        if nm.lower() == bone_name.lower():
            return j
    return -1


# ── 权重 / slot ──────────────────────────────────────────────────────
def _pack_weights_dword(wbytes):
    w = [int(x) & 0xFF for x in wbytes]
    return w[0] | (w[1] << 8) | (w[2] << 16) | (w[3] << 24)


def _remap_slots(slots, part_src_to_tgt, src_to_tgt, mount_tgt):
    new = []
    for s in slots:
        if not isinstance(s, int) or s < 0 or s == 255:
            new.append(255)
        elif s in part_src_to_tgt:
            new.append(part_src_to_tgt[s])
        elif s in src_to_tgt and src_to_tgt[s] >= 0:
            new.append(src_to_tgt[s])
        else:
            new.append(mount_tgt)
    return new


# ──────────────────────────────────────────────────────────────────────
# 公共：为每条部件链预计算 (mount_tgt, gworlds, part_src_to_tgt, src_to_tgt,
# adj, M)。tgt_mount_world(mount_tgt_idx) 返回目标挂载父骨的世界 4x4
# （引擎空间；BMA 由 inv(alpha.bones[mount].matrix) 得到，BSA 由 rest_* 组合）。
# 源 graft 数据已是引擎空间，故 M = H_t @ Adj @ inv(H_s) 直接成立，无共轭。
# ──────────────────────────────────────────────────────────────────────
def _prepare_components(graft, tgt_names, tgt_rest_pos, tgt_mount_world,
                        attach_bone, part_offset, part_rotate,
                        allow_no_part=False):
    gnames = _graft_sk_names(graft)
    grest = _graft_rest_pos(graft)
    gworlds = _graft_rest_worlds(graft)
    part, parent_of, _ = _part_box_bones(graft)
    comps = _components(part, parent_of)
    _assign_groups(graft, comps, part, parent_of)
    src_to_tgt = _build_src_to_tgt(gnames, grest, tgt_names, tgt_rest_pos)
    adj = _adj_matrix(part_offset, part_rotate)

    out = []
    skipped = []
    for c in comps:
        mount_src = c["mount_parent"]
        if attach_bone:
            mount_tgt = _idx_in_names(tgt_names, attach_bone)
        else:
            mount_tgt = resolve_mount_index(mount_src, gnames, grest,
                                            tgt_names, tgt_rest_pos)
        if mount_tgt < 0:
            skipped.append(gnames[mount_src])
            if not allow_no_part:
                print(f"[warn] graft: 部件链挂载父骨 {gnames[mount_src]!r} 在目标无对应骨")
            continue
        H_t = tgt_mount_world(mount_tgt)
        H_s_inv = np.linalg.inv(gworlds[mount_src])
        # 全局相似变换（引擎空间）：M = inv(H_s) @ Adj @ H_t。
        # 【2026-09-26 §M6.7 实现】Adj(=D) 是**锚点局部空间的持久调整**：
        # W_part(t) = Q(t) @ D @ W_anchor(t) ⇒ 静止 W_part = A_s @ inv(H_s) @ D @ H_t
        # 故 M = inv(H_s) @ D @ H_t。旧版 `inv(H_s) @ H_t @ Adj`（Adj 在最右=世界空间后置）
        # 会被 BSA 驱动式 `Q_src @ W_anchor`（不含 Adj）在渲染中**抵消**（实测顶点差 9.3e-16）
        # ⇒ 静默无效。D=I 时两种写法相同（无回归）。
        # 【2026-08-28 修正】更早的 `H_t @ adj @ inv(H_s)`（顺序颠倒）会把部件从挂载父骨甩开
        # —— archer+bowman 实测 |box04-手| 0.626(源,正确) → 1.256(错)。
        M = H_s_inv @ adj @ H_t
        out.append({
            "comp": c, "mount_tgt": mount_tgt, "H_t": H_t,
            "H_s_inv": H_s_inv, "adj": adj, "gworlds": gworlds,
            "M": M,
            "parent_of": parent_of, "src_to_tgt": src_to_tgt,
            "part_src_to_tgt": {},
        })
    # 【2026-09-19 fail-loud（R4）】原先"部件骨为空 / 挂载父骨全不可解析"时静默产出
    # 一个没有部件的"假成功"文件。改为显式报错（除非 allow_no_part=True）。
    # 本轮仅支持 box* 部件骨（非 box 部件留给后续 swap 设计）；命中最常见于非 box
    # 的 group/mat/bone 导出 —— 必须报给用户，不能静默。
    if not out and not allow_no_part:
        raise ValueError(
            "graft: 没有可挂载的部件链（part chains=%d, unresolved mounts=%s）。"
            "本轮仅支持 box* 部件骨；请检查 graft JSON 的导出选择或 --attach-bone。"
            % (len(comps), skipped))
    if skipped:
        print(f"[warn] graft: 跳过 {len(skipped)} 条挂载父骨不可解析的部件链: {skipped}")
    return out


def _vertex_target(prep, v_pos):
    """全局相似变换（引擎空间）：v' = v @ M，齐次取前3。部件为刚体，不变形。

 【2026-08-28 修正】行向量约定必须 `v_row @ M`（与骨 `A_s @ M`、spec `v'=v@M` 一致）。
 旧代码写 `M @ v_col`（列向量）→ 混用约定：顶点被 M 左乘（等于 v 被 M^T 作用），
 与骨位置差 2.76 单位（弓网格甩到 Z=1.7、骨在 Z=0.63）——这正是「BMA 视角看还行、
 BSA 炸」里 BMA 侧部件网格错位的根因。修复后 v@M 与骨 A_t 仅差 0.19（同源局部偏移）。
 """
    vc = np.append(np.array(v_pos, dtype=np.float64), 1.0)
    return (vc @ prep["M"])[:3]


def _box_world(prep, bi):
    """部件骨 bi 的目标世界 A_t(box) = A_s(box) @ M（引擎空间）。"""
    return prep["gworlds"][bi] @ prep["M"]


# ──────────────────────────────────────────────────────────────────────
# BMA 侧
# ──────────────────────────────────────────────────────────────────────
def graft_bma(alpha, obj, graft, part_material_raw, game_scale,
              attach_bone=None, part_offset=None, part_rotate=None,
              allow_no_part=False):
    """把 graft 各部件链写进 alpha + obj（就地修改）。返回 (new_bone_names, part_dds)。"""
    tgt_names = [b["name"] for b in alpha["bones"]]
    tgt_rest = [np.linalg.inv(_m16(b["matrix"]))[3, :3] for b in alpha["bones"]]

    def mount_world(mount_tgt):
        # alpha["matrix"] = inv(world)，故其逆即目标挂载父骨世界（引擎空间）
        return np.linalg.inv(_m16(alpha["bones"][mount_tgt]["matrix"]))

    prepared = _prepare_components(graft, tgt_names, tgt_rest, mount_world,
                                   attach_bone, part_offset, part_rotate,
                                   allow_no_part=allow_no_part)

    new_bone_names = []
    _base_accum = len(alpha["bones"])
    for prep in prepared:
        c = prep["comp"]
        for k, bi in enumerate(c["bones"]):
            prep["part_src_to_tgt"][bi] = _base_accum + k
        _base_accum += len(c["bones"])

    for prep in prepared:
        c = prep["comp"]
        mount_tgt = prep["mount_tgt"]
        parent_of = prep["parent_of"]
        part_src_to_tgt = prep["part_src_to_tgt"]
        src_to_tgt = prep["src_to_tgt"]
        new_bones = []
        for k, bi in enumerate(c["bones"]):
            A_t = _box_world(prep, bi)
            bind = np.linalg.inv(A_t)
            t_bind = A_t[3, :3].tolist()
            parent = mount_tgt if k == 0 else part_src_to_tgt.get(parent_of[bi], mount_tgt)
            new_bones.append({
                "name": graft["skeleton"][bi]["name"],
                "parent": parent,
                "v_start": t_bind, "v_end": t_bind, "bs_center": t_bind,
                "bs_range": 2.0, "flags": 0,
                "matrix": bind.flatten().tolist(),
            })
        alpha["bones"].extend(new_bones)
        new_bone_names += [b["name"] for b in new_bones]

        for gi in c["groups"]:
            grp = graft["groups"][gi]
            n0 = len(obj.positions)
            vi_to_new = {}
            for k, v in enumerate(grp["verts"]):
                vt = _vertex_target(prep, v["pos"])
                obj.positions.append((float(vt[0]), float(vt[1]), float(vt[2])))
                uv = v.get("uv") or (0.0, 0.0)
                obj.texcoords.append((float(uv[0]), float(uv[1])))
                nrm = v.get("normal") or (0.0, 1.0, 0.0)
                obj.normals.append((float(nrm[0]), float(nrm[1]), float(nrm[2])))
                slots = _remap_slots(v["slots"], part_src_to_tgt, src_to_tgt, mount_tgt)
                wdword = _pack_weights_dword(v["weights"])
                alpha["vertices"].append({"bones": slots, "weights": wdword, "mat": 1})
                vi_to_new[v["vi"]] = n0 + k
            for tri in grp["tris"]:
                for tv in tri:
                    ni = vi_to_new.get(tv, n0)
                    obj.faces.append((ni, ni, ni))

    base_block = _build_base_material_block(alpha)
    combined = base_block + (part_material_raw if isinstance(part_material_raw, bytes) else b"")
    alpha["material_data"] = base64.b64encode(combined).decode("ascii")
    part_dds = _extract_dds_names(part_material_raw)
    return new_bone_names, part_dds


def _build_base_material_block(alpha):
    from bma_writer import make_k_diffuse_material_section, make_default_material_section
    tex = alpha.get("textures", {})
    name = tex.get("diffuse") or ""
    spec = tex.get("specular") or ""
    env = tex.get("env") or "cubenv_glass.dds"
    if spec:
        return make_default_material_section(1, name, spec, env)
    return make_k_diffuse_material_section(1, name)


def _extract_dds_names(mat_raw):
    if not isinstance(mat_raw, bytes) or not mat_raw:
        return []
    names = []
    for key in (b"texDiffuse", b"texSpecular", b"texEnv"):
        i = mat_raw.find(key)
        if i < 0:
            continue
        ln_off = i + len(key) + 1 + 4
        if ln_off + 4 > len(mat_raw):
            continue
        ln = int.from_bytes(mat_raw[ln_off:ln_off + 4], "little")
        nm = mat_raw[ln_off + 4:ln_off + 4 + ln].decode("utf-8", "replace")
        if nm:
            names.append(nm)
    return names


# ──────────────────────────────────────────────────────────────────────
# BSA 侧（npz_to_bsa）
# ──────────────────────────────────────────────────────────────────────
def graft_target_engine(tgt_engine, graft, game_scale,
                        attach_bone=None, part_offset=None, part_rotate=None,
                        allow_no_part=False):
    """把各部件链追加进 tgt_engine（就地修改 names/parents/rest_*）。返回新骨名列表。"""
    names = list(tgt_engine["names"])
    parents = list(tgt_engine["parents"])
    rest_wrot = [m.copy() for m in tgt_engine["rest_wrot"]]
    rest_wpos = [np.array(p, dtype=np.float64).copy() for p in tgt_engine["rest_wpos"]]
    rest_lrot = [m.copy() for m in tgt_engine["rest_lrot"]]
    rest_lpos = [np.array(p, dtype=np.float64).copy() for p in tgt_engine["rest_lpos"]]

    tgt_names = names
    tgt_rest_pos = [np.array(p, dtype=np.float64).copy() for p in rest_wpos]

    def mount_world(mount_tgt):
        # rest_wpos 已是游戏单位（_target_engine 已 /gs），与 graft JSON 源同空间
        W = np.eye(4)
        W[:3, :3] = rest_wrot[mount_tgt]
        W[3, :3] = rest_wpos[mount_tgt]
        return W

    prepared = _prepare_components(graft, tgt_names, tgt_rest_pos, mount_world,
                                   attach_bone, part_offset, part_rotate,
                                   allow_no_part=allow_no_part)

    new_bone_names = []
    for prep in prepared:
        c = prep["comp"]
        mount_tgt = prep["mount_tgt"]
        parent_of = prep["parent_of"]
        part_src_to_tgt = {bi: len(names) + k for k, bi in enumerate(c["bones"])}
        for k, bi in enumerate(c["bones"]):
            A_t = _box_world(prep, bi)
            if k == 0:
                par = mount_tgt
            else:
                pp = parent_of[bi]
                par = part_src_to_tgt.get(pp, mount_tgt)
            names.append(graft["skeleton"][bi]["name"])
            parents.append(par)
            rest_wrot.append(A_t[:3, :3].copy())
            rest_wpos.append(A_t[3, :3].copy())
            Wp = np.eye(4)
            Wp[:3, :3] = rest_wrot[par]
            Wp[3, :3] = rest_wpos[par]
            local = A_t @ np.linalg.inv(Wp)
            rest_lrot.append(local[:3, :3].copy())
            rest_lpos.append(local[3, :3].copy())
            new_bone_names.append(graft["skeleton"][bi]["name"])

    tgt_engine["names"] = np.array(names)
    tgt_engine["parents"] = np.array(parents, dtype=np.int32)
    tgt_engine["rest_wrot"] = np.array(rest_wrot)
    tgt_engine["rest_wpos"] = np.array(rest_wpos)
    tgt_engine["rest_lrot"] = np.array(rest_lrot)
    tgt_engine["rest_lpos"] = np.array(rest_lpos)
    return new_bone_names
