#!/usr/bin/env python3
"""BMA/BMS 数据层（无 matplotlib 依赖，可 headless 测试）。

从 bms_reader.read_bms 读出的原始数据准备成绘图用数组；BMS 为静态网格
（无 Skeleton2 / bone weights），此时 nbone=0、binds/joints 为空：

- 顶点→group 归属：第一个其索引区间 [idx_off, idx_off+idx_sz) 引用了该顶点的 group；
  顶点骨字节是 group 内 16-slot 调色板索引，须经该 group 的 bone_remap 换全局骨索引。
- 主导骨 = 权重最大（>0）的有效 slot 映射出的全局骨；影响骨 = 任一权重>0 slot 的全局骨。
- 网格顶点 pos 即 bind 位姿网格空间坐标，直接绘制；骨点（rest 位姿）= inv(bind)[3,:3]。
- 显示坐标 = (gx, gz, gy)（游戏 Y-up → matplotlib Z-up）。
"""
from __future__ import annotations

import os
import struct

import numpy as np

from bms_reader import read_bms
from dds_decoder import decode_dds, decode_dds_cubemap

try:
    from bsa_io import read_bsa as _read_bsa, bsa_validate as _bsa_validate
except Exception:  # pragma: no cover - fallback if bsa_io not on path
    _read_bsa = None
    _bsa_validate = None


def to_disp(p):
    """游戏坐标 (gx, gy, gz) → 显示坐标 (gx, gz, gy)。p 可为 (...,3)。"""
    return p[..., [0, 2, 1]]


def build_vert_to_group(indices, groups, vert_count):
    """顶点 → 首个引用它的 group（该 group 的 idx 区间 [idx_off, idx_off+idx_sz)）。"""
    if not groups:
        return [0] * vert_count
    sets = []
    for g in groups:
        start, count = g[2], g[3]
        end = min(start + count, len(indices))
        s = set()
        for j in range(start, end):
            vi = indices[j]
            if 0 <= vi < vert_count:
                s.add(vi)
        sets.append(s)
    vtog = [0] * vert_count
    for vi in range(vert_count):
        for gi, s in enumerate(sets):
            if vi in s:
                vtog[vi] = gi
                break
    return vtog


def load_texture(path):
    """解码 DDS → (h, w, 3) RGB float（0-1，matplotlib 契约）。失败返回 None。

    2026-08-29: 原返回 0-255，viewer 贴图模式经 `np.clip(...,0,1)` 后全白
    （matplotlib set_facecolors 期望 0-1，0-255 全被截断成 1.0）。
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        dec = decode_dds(data)
        w, h, bgra = dec["levels"][0]
        arr = np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4)
        return arr[:, :, [2, 1, 0]].astype(np.float64) / 255.0
    except Exception:
        return None


def _parse_mat_strs(raw: bytes, key: bytes):
    """All type-6 (string) entries named `key` -> [path, ...] in block order."""
    out, p, n = [], 0, len(raw)
    while p + 8 <= n:
        klen = struct.unpack_from("<I", raw, p)[0]
        if not (0 < klen <= 64) or p + 4 + klen + 5 > n:
            break
        name = raw[p + 4:p + 4 + klen]
        p += 4 + klen
        if raw[p] != 0:
            break
        p += 1
        vt = struct.unpack_from("<I", raw, p)[0]
        p += 4
        if vt == 6:
            sl = struct.unpack_from("<I", raw, p)[0]
            if name == key:
                out.append(raw[p + 4:p + 4 + sl].decode("utf-8", "replace"))
            p += 4 + sl + 1
        elif vt == 4:
            p += 16
        elif vt == 0:
            p += 57
        elif vt == 2:
            p += 4
        elif vt == 5:
            p += 80
        else:
            break
    return out


def load_texture_bgra(path):
    """解码 DDS → (h, w, 4) BGRA→RGBA uint8 转 float 0-1。失败返回 None。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        dec = decode_dds(data)
        w, h, bgra = dec["levels"][0]
        arr = np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4)
        return arr[:, :, [2, 1, 0, 3]].astype(np.float64) / 255.0
    except Exception:
        return None


def load_cubemap(path):
    """解码 cubemap DDS → {'faces': [(h,w,3) float 0-1 ×6]}（face 顺序
    +X,-X,+Y,-Y,+Z,-Z）。失败返回 None。cube 方向约定见
    spec frontend/bma-viewer.md §8.15（VS `oT2 = 2(N·V)N − V`）。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        dec = decode_dds_cubemap(data)
        faces = []
        for levels in dec["faces"]:
            w, h, bgra = levels[0]
            arr = np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4)
            faces.append(arr[:, :, [2, 1, 0]].astype(np.float64) / 255.0)
        return {"faces": faces, "size": dec["w"]}
    except Exception:
        return None


def _parse_mat_vec3(raw: bytes, key: bytes):
    """All type-4 (4 float) entries named `key` -> [(r,g,b), ...] in order.

    Walks the material entry stream (u32 len, key, NUL, u32 type, value) and
    collects the first three floats of every match.  Returns [] when the block
    has none, so callers can fall back to "no tint".
    """
    out, p, n = [], 0, len(raw)
    while p + 8 <= n:
        klen = struct.unpack_from("<I", raw, p)[0]
        if not (0 < klen <= 64) or p + 4 + klen + 5 > n:
            break
        name = raw[p + 4:p + 4 + klen]
        p += 4 + klen
        if raw[p] != 0:
            break
        p += 1
        vt = struct.unpack_from("<I", raw, p)[0]
        p += 4
        if vt == 6:
            sl = struct.unpack_from("<I", raw, p)[0]
            p += 4 + sl + 1
        elif vt == 4:
            if name == key:
                out.append(tuple(struct.unpack_from("<4f", raw, p)[:3]))
            p += 16
        elif vt == 0:
            p += 57
        elif vt == 2:
            p += 4
        elif vt == 5:
            p += 80
        else:
            break
    return out


def _read_mat_entry(raw: bytes, pos: int):
    """读一个材质条目头 → (key, vt, payload_off) 或 (None, None, None)。"""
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
    vt = struct.unpack_from("<I", raw, p + 1)[0]
    return key, vt, p + 5


def _read_mat_value(raw: bytes, off: int, vt: int, tg_size: int):
    """读条目载荷 → (value, next_pos)；未知类型/越界 → (None, None)。"""
    n = len(raw)
    if vt == 6:
        if off + 4 > n:
            return None, None
        sl = struct.unpack_from("<I", raw, off)[0]
        if off + 4 + sl + 1 > n:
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
    if vt == 4:
        if off + 16 > n:
            return None, None
        return tuple(struct.unpack_from("<4f", raw, off)), off + 16
    if vt == 5:
        if off + tg_size > n:
            return None, None
        return raw[off:off + tg_size], off + tg_size
    return None, None


def _walk_mat_blocks(raw: bytes, version: int):
    """把 material_data_raw 切成**按块**的 [{shader, params, entries}, ...]。

    viewer 的材质字段必须按块下标（= mat_id）对齐：旧实现分别扫 texDiffuse /
    texSpecular / cLuminosity，再拿列表下标当 mat_id —— 混族文件（原版 63 个多块
    文件家族混合，如 knight.bma=[diffuse, spec]）会把 spec 路径错配到 mat0。
    lumi 族同理（Celestial 夹具 [spec, lumi, spec]，texLumiMap 只有 1 项）。

    版本感知：v6 读到下一 type-0 条目（无 v21）；v7/v8 按 v21 精确读条数，
    type-5 尺寸 20/32B。返回 None 表示这段字节走不通（v5 固定结构 / 未知条目
    类型 / 越界）——调用方退回旧的启发式扫描，保持旧行为不崩。
    """
    if not raw:
        return None
    has_v21 = version >= 0x00040007
    tg_size = 32 if version >= 0x00040008 else (20 if has_v21 else 80)
    blocks = []
    p, n = 0, len(raw)
    while p < n:
        key, vt, payload = _read_mat_entry(raw, p)
        if key is None or vt != 0:
            return None
        if payload + 57 > n:
            return None
        params = raw[payload:payload + 57]
        p = payload + 57
        entries = {}
        if has_v21:
            if p + 4 > n:
                return None
            count = struct.unpack_from("<I", raw, p)[0]
            p += 4
            if count > 4096:
                return None
            for _ in range(count):
                k2, t2, off2 = _read_mat_entry(raw, p)
                if k2 is None:
                    return None
                v2, p = _read_mat_value(raw, off2, t2, tg_size)
                if p is None:
                    return None
                entries[k2] = v2
        else:
            while p < n:
                k2, t2, off2 = _read_mat_entry(raw, p)
                if k2 is None:
                    return None
                if t2 == 0:
                    break
                v2, p = _read_mat_value(raw, off2, t2, tg_size)
                if p is None:
                    return None
                entries[k2] = v2
        blocks.append({"shader": key, "params": params, "entries": entries})
    return blocks or None


def _vec3(entry):
    """type-4 / type-3 条目 → (r, g, b)；缺失/形状不符 → None。

    ``cColor`` 在 decal/landscape 族是 type-3（16B 原始 float4），在
    solid/其它族是 type-4（tuple）；两种都要能作为 tint 读取。
    """
    if isinstance(entry, (bytes, bytearray)) and len(entry) == 16:
        return tuple(float(x) for x in struct.unpack("<4f", bytes(entry))[:3])
    if isinstance(entry, (tuple, list)) and len(entry) == 4:
        return tuple(float(x) for x in entry[:3])
    return None


class Model:
    """一次 BMA 加载的全部绘图数据。"""

    def __init__(self, path):
        self._src = path
        mesh = read_bms(path)
        self.is_bma = bool(mesh["is_bma"])

        skel = mesh["skeleton"] if self.is_bma else []
        self.nbone = len(skel)
        self.bone_names = [b[0] for b in skel]
        self.parents = np.array([b[1] for b in skel], dtype=np.int32)
        if self.nbone:
            binds = np.array([b[7] for b in skel],
                             dtype=np.float64).reshape(self.nbone, 4, 4)
            self.binds = binds
            self.joints = np.linalg.inv(binds)[:, 3, :3].astype(np.float64)
        else:
            # BMS：静态网格没有 Skeleton2 / bone weights
            self.binds = np.zeros((0, 4, 4), dtype=np.float64)
            self.joints = np.zeros((0, 3), dtype=np.float64)

        verts = mesh["verts"]
        self.nvert = len(verts)
        V = np.array([v["pos"] for v in verts], dtype=np.float64)
        self.UV = np.array([v["uv"] for v in verts], dtype=np.float64)
        self.NRM = np.array([v["normal"] for v in verts], dtype=np.float64)
        bones_arr = np.array([v["bones"] for v in verts], dtype=np.int32)
        w_u32 = np.array([v["weights"] for v in verts], dtype=np.uint32)

        groups = mesh["groups"]
        self.groups = groups
        self.ngroups = len(groups)
        indices = mesh["indices"]

        vtog = build_vert_to_group(indices, groups, self.nvert)
        remap_list = [g[6] for g in groups]

        # slot → 全局骨 + 权重（BMS 没有骨骼/权重）
        gb = np.full((self.nvert, 4), -1, dtype=np.int32)
        gw = np.zeros((self.nvert, 4), dtype=np.int32)
        if self.is_bma and self.nbone:
            for vi in range(self.nvert):
                remap = remap_list[vtog[vi]]
                nr = len(remap)
                for k in range(4):
                    slot = int(bones_arr[vi, k])
                    if slot < 0 or slot >= nr:
                        continue
                    gidx = int(remap[slot])
                    if gidx == 255 or gidx >= self.nbone:
                        continue
                    w = int((w_u32[vi] >> (8 * k)) & 0xFF)
                    if w <= 0:
                        continue
                    gb[vi, k] = gidx
                    gw[vi, k] = w

        # 主导骨 = 权重最大的有效 slot
        maxw = gw.max(axis=1)
        self.dom = np.full(self.nvert, -1, dtype=np.int32)
        m = maxw > 0
        kbest = gw.argmax(axis=1)
        self.dom[m] = gb[m, kbest[m]]
        self.gb = gb
        self.gw = gw

        # 三角面 + 每顶点所在的三角行索引
        tri_by_vert = [[] for _ in range(self.nvert)]
        tri_list = []
        tri_group = []
        for gi, g in enumerate(groups):
            start, count = g[2], g[3]
            actual = count - (count % 3)
            for j in range(start, start + actual, 3):
                a, b, c = int(indices[j]), int(indices[j + 1]), int(indices[j + 2])
                tri_list.append((a, b, c))
                tri_group.append(gi)
                r = len(tri_list) - 1
                tri_by_vert[a].append(r)
                tri_by_vert[b].append(r)
                tri_by_vert[c].append(r)
        self.T = np.array(tri_list, dtype=np.int32)
        self.Tg = np.array(tri_group, dtype=np.int32)
        self.ntris = self.T.shape[0]
        self.V = V
        self.Tm = np.array([groups[int(g)][1] for g in self.Tg], dtype=np.int32)

        # 每骨：影响顶点数（权重>0，逐顶点去重）+ 主导顶点数；每三角：含某骨？
        influenced = np.zeros(self.nbone, dtype=np.int64)
        dominant = np.zeros(self.nbone, dtype=np.int64)
        tri_inf = np.zeros((self.ntris, self.nbone), dtype=bool)
        for vi in range(self.nvert):
            bs = set()
            for k in range(4):
                g0 = int(gb[vi, k])
                if g0 >= 0:
                    bs.add(g0)
            if not bs:
                continue
            blist = list(bs)
            for r in tri_by_vert[vi]:
                tri_inf[r, blist] = True
            for b in blist:
                influenced[b] += 1
            d0 = int(self.dom[vi])
            if d0 >= 0:
                dominant[d0] += 1
        self.influenced = influenced
        self.dominant = dominant
        self.tri_inf = tri_inf

        # Phase C：材质参数解析抽成 _parse_materials，供模型加载与编辑预览共用。
        self._material_raw = mesh.get("material_data_raw") or b""
        self._orig_material_raw = self._material_raw
        self._mesh_tex_names = mesh["tex_names"]
        # 材质段的版本门控（v21 / type-5 尺寸）——§8.36e 按块解析需要它。
        self.version = int(mesh["version"])
        self._parse_materials(self._material_raw, path)

    def _parse_materials(self, raw: bytes, path: str, version=None):
        """按材质原始字节流（material_data_raw）重建全部材质相关字段。

        Phase C（2026-10-03）：bma_edit 改参后无盘重建 material_data_raw
        （`BmaMaterials.blocks` → `build_block` 串联），再调用本方法重载
        tex_rgbs/tex_spec_rgbs/tex_envs/tex_lumi_rgbs/c_* 等，即实现"编辑即预览"。

        2026-10-21（§8.36e）：优先用版本感知的 `_walk_mat_blocks` **按块**取值，
        修复混族文件的 texSpecular/texLumiMap/c* 错位；walker 走不通时退回旧扫描器。
        """
        import re as _re

        version = int(getattr(self, "version", 0x00040006)
                      if version is None else version)
        dirname = os.path.dirname(path)
        blocks = _walk_mat_blocks(raw, version)

        def _load_rgba(name):
            name = (name or "").strip("\x00 ").strip()
            if not name:
                return None
            rgba = load_texture_bgra(os.path.join(dirname, name))
            if rgba is None:
                rgba = load_texture_bgra(
                    os.path.join(dirname, os.path.basename(name)))
            return rgba

        def _load_env(name):
            name = (name or "").strip("\x00 ").strip()
            if not name:
                return None
            env = load_cubemap(os.path.join(dirname, name))
            if env is None:
                env = load_cubemap(os.path.join(dirname, os.path.basename(name)))
            return env

        try:
            from bma_material_edit import family_of
        except Exception:                                    # pragma: no cover
            def family_of(_s):
                return None

        if blocks:
            self.shaders = [b["shader"] for b in blocks]
            self.shader_families = [family_of(s) or s for s in self.shaders]
            spec_fams = {"k_specular", "k_specularenv",
                         "k_specularenvmask", "k_specularenvspecmask",
                         "k_specularenvspecmask_uvanim"}
            env_fams = {"k_specularenv", "k_specularenvmask",
                        "k_specularenvspecmask", "k_specularenvspecmask_uvanim"}
            lumi_fams = {"k_diffuselumi", "k_diffusemasklumi"}

            def _diffuse_name(i, block):
                e = block["entries"]
                # k_landscape 没有 texDiffuse；用 terrain 第 0 层作可见底色。
                for key in ("texDiffuse", "texLayer0"):
                    v = e.get(key)
                    if isinstance(v, str) and v.strip():
                        return v
                # 其余族：取该块第一个字符串参数，避免整块回退成灰色。
                for v in e.values():
                    if isinstance(v, str) and v.strip():
                        return v
                return (self._mesh_tex_names[i]
                        if i < len(self._mesh_tex_names) else "")

            self.tex_names = [_diffuse_name(i, b) for i, b in enumerate(blocks)]
            self.tex_spec_names = [
                b["entries"].get("texSpecular", "")
                if self.shader_families[i] in spec_fams else ""
                for i, b in enumerate(blocks)]
            self.tex_env_names = [
                b["entries"].get("texEnv", "")
                if self.shader_families[i] in env_fams else ""
                for i, b in enumerate(blocks)]
            self.tex_lumi_names = [
                b["entries"].get("texLumiMap", "")
                if self.shader_families[i] in lumi_fams else ""
                for i, b in enumerate(blocks)]
            self.c_lums = [(_vec3(b["entries"].get("cLuminosity")) or (0.0, 0.0, 0.0))
                           for b in blocks]
            self.c_diffs = [(_vec3(b["entries"].get("cDiffuse")) or (1.0, 1.0, 1.0))
                            for b in blocks]
            self.c_specs = [(_vec3(b["entries"].get("cSpecular")) or (0.0, 0.0, 0.0))
                            for b in blocks]
            self.c_envs = [(_vec3(b["entries"].get("cEnv")) or (1.0, 1.0, 1.0))
                           for b in blocks]
            # cColor 是 decal/solid 的 tint；没有该参数时为白色（不影响 D）。
            self.c_tints = [(_vec3(b["entries"].get("cColor")) or (1.0, 1.0, 1.0))
                            for b in blocks]
        else:
            self.tex_names = _parse_mat_strs(raw, b"texDiffuse") or self._mesh_tex_names
            self.shaders = [t.decode("ascii", "ignore")
                            for t in _re.findall(rb"k_[A-Za-z0-9_]+", raw)]
            self.shader_families = [family_of(s) or s for s in self.shaders]
            self.c_lums = _parse_mat_vec3(raw, b"cLuminosity")
            self.c_diffs = _parse_mat_vec3(raw, b"cDiffuse")
            self.c_specs = _parse_mat_vec3(raw, b"cSpecular")
            self.c_envs = _parse_mat_vec3(raw, b"cEnv")
            self.c_tints = _parse_mat_vec3(raw, b"cColor") or [(1.0, 1.0, 1.0)]
            self.tex_spec_names = _parse_mat_strs(raw, b"texSpecular")
            self.tex_env_names = _parse_mat_strs(raw, b"texEnv")
            self.tex_lumi_names = _parse_mat_strs(raw, b"texLumiMap")

        self.tex_name = self.tex_names[0] if self.tex_names else ""
        # tex_rgbas（2026-10-20，spec frontend/bma-viewer.md §8.35）：逐材质 RGBA，
        # 供 alpha 裁切（叶卡等 binary cutout）使用；tex_rgbs 仍只给 RGB（旧契约）。
        # 只解码一次：load_texture_bgra 的 [2,1,0]/255 与旧 load_texture 逐元素相同。
        self.tex_rgbs = None
        self.tex_rgbas = None
        self.tex_rgb = None
        if self.tex_names:
            self.tex_rgbs = [None] * len(self.tex_names)
            self.tex_rgbas = [None] * len(self.tex_names)
            for i, tname in enumerate(self.tex_names):
                rgba = _load_rgba(tname)
                self.tex_rgbas[i] = rgba
                self.tex_rgbs[i] = None if rgba is None else rgba[:, :, :3]
            self.tex_rgb = self.tex_rgbs[0]

        # shader 旗标（§8.14 / §8.36）：按块（walker）或按出现顺序（regex 回退）。
        self.two_sided = np.array(
            [("spec" in s) for s in self.shaders], dtype=bool)
        # k_diffuselumi = E 独立加色；k_diffusemasklumi 是另一种 PS 语义，
        # 不能混为同一支（§8.36d/§8.36g），单列 mask_lumi_mats 做降级近似。
        self.lumi_mats = np.array(
            [s == "k_diffuselumi" for s in self.shaders], dtype=bool)
        self.mask_lumi_mats = np.array(
            [s == "k_diffusemasklumi" for s in self.shaders], dtype=bool)

        ntex = len(self.tex_names)
        self.tex_spec_rgbs = ([_load_rgba(self.tex_spec_names[i] if i < len(self.tex_spec_names) else "")
                               for i in range(ntex)]
                              if any(self.tex_spec_names) else None)
        self.tex_envs = ([_load_env(self.tex_env_names[i] if i < len(self.tex_env_names) else "")
                          for i in range(ntex)]
                         if any(self.tex_env_names) else None)
        self.tex_lumi_rgbs = ([_load_rgba(self.tex_lumi_names[i] if i < len(self.tex_lumi_names) else "")
                               for i in range(ntex)]
                              if any(self.tex_lumi_names) else None)

        # 动画状态（二期）
        self.anim_path = None
        self.anim_quats = None
        self.anim_poss = None
        self.anim_fc = 0
        self.anim_bc = 0
        self.anim_ver_hi = 0
        self.anim_ver_lo = 0
        self.anim_bc_warn = ""
        self._anim_cache_fi = -1
        self._anim_cache = None
        self._anim_normals = None


    # ── BSA 动画（二期） ─────────────────────────────────────────────

    def load_animation(self, path):
        """加载 BSA，缓存逐帧 quat/pos 与头信息。

        引擎语义（见 spec frontend/bma-viewer.md §7.1）：BSA slot i = 全局骨 i。
        返回诊断 dict（供 status 显示），失败抛异常（由 GUI 捕获）。
        """
        if not getattr(self, "is_bma", True):
            raise RuntimeError("BSA requires a skinned BMA (this is a BMS static mesh)")
        if _read_bsa is None:
            raise RuntimeError("bsa_io not available")
        try:
            hdr, frames = _read_bsa(path)
        except Exception as e:
            # 炸坏的 BSA 给出尺寸/标签诊断（spec §7.3）
            diag = str(e)
            if _bsa_validate is not None:
                v = _bsa_validate(path)
                extra = v.get("issues") or []
                if extra:
                    diag = diag + "\n" + "\n".join(extra)
            raise RuntimeError("BSA 读取失败：" + diag)
        # 结构校验（尺寸/标签）并入 warn（debug 核心）
        issues = []
        if _bsa_validate is not None:
            v = _bsa_validate(path)
            issues = v.get("issues", [])
        bc = int(hdr["bone_count"])
        fc = int(hdr["frame_count"])
        # 缓存为 numpy：(fc, bc, 4) quat / (fc, bc, 3) pos
        quats = np.zeros((fc, bc, 4), dtype=np.float64)
        poss = np.zeros((fc, bc, 3), dtype=np.float64)
        for fi in range(fc):
            for bi in range(bc):
                pos, quat = frames[fi][bi]
                poss[fi, bi] = pos
                quats[fi, bi] = quat
        self.anim_path = path
        self.anim_quats = quats
        self.anim_poss = poss
        self.anim_fc = fc
        self.anim_bc = bc
        self.anim_ver_hi = int(hdr["version_hi"])
        self.anim_ver_lo = int(hdr["version_lo"])
        # bc 不匹配诊断
        if bc < self.nbone:
            self.anim_bc_warn = (
                f"BSA bone_count {bc} < skeleton {self.nbone}; "
                "missing bones held at rest (identity)")
        elif bc > self.nbone:
            self.anim_bc_warn = (
                f"BSA bone_count {bc} > skeleton {self.nbone}; "
                "extra slots ignored")
        else:
            self.anim_bc_warn = ""
        # 结构校验问题（尺寸/标签）并入 warn
        if issues:
            self.anim_bc_warn = (
                (self.anim_bc_warn + " | ") if self.anim_bc_warn else "") \
                + " ".join(issues)
        # 重建 skin 缓存索引：每顶点 4 个 (global_bone, weight/255) 槽。
        # 故意不按 Σw 归一化：引擎 shader 直接用 /255 权重（D3DCOLOR 归一化），
        # 与 check_skin_sim 的 raw 累加一致——调试器须精确复现引擎观感。
        self._skin_valid = self.gb >= 0
        self._skin_w = self.gw.astype(np.float64) / 255.0
        self._anim_cache_fi = -1
        self._anim_cache = None
        self._anim_normals = None
        return {
            "version_hi": self.anim_ver_hi, "version_lo": self.anim_ver_lo,
            "frame_count": fc, "bone_count": bc, "warn": self.anim_bc_warn,
        }

    def clear_animation(self):
        self.anim_path = None
        self.anim_quats = None
        self.anim_poss = None
        self.anim_fc = 0
        self.anim_bc = 0
        self.anim_bc_warn = ""
        self._anim_cache_fi = -1
        self._anim_cache = None

    @staticmethod
    def _q2m(q):
        """quaternion (x,y,z,w) → 3x3 (standard column formula)，随后 .T 给 D3D row-vector。"""
        x, y, z, w = q
        m = np.array([
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ], dtype=np.float64)
        return m.T

    def skin_frame(self, fi):
        """引擎蒙皮（spec §7.1）：返回 (V_skinned (nvert,3), joints_anim (nbone,3))。

        单帧缓存：fi 不变不重算。bc<nbone 时缺骨取恒等局部矩阵。
        """
        if self.anim_quats is None:
            return None
        if self._anim_cache_fi == fi and self._anim_cache is not None:
            return self._anim_cache
        nbone = self.nbone
        nslots = min(self.anim_bc, nbone)
        # 局部矩阵 (nbone,4,4)
        L = np.zeros((nbone, 4, 4), dtype=np.float64)
        eye = np.eye(4)
        L[:] = eye
        q = self.anim_quats[fi]
        p = self.anim_poss[fi]
        for bi in range(nslots):
            R = self._q2m(q[bi])
            L[bi, 0:3, 0:3] = R
            L[bi, 3, 0:3] = p[bi]
        # 世界动画 child-first: W[i] = L[i] @ W[parent]
        W = np.zeros((nbone, 4, 4), dtype=np.float64)
        parents = self.parents
        for bi in range(nbone):
            par = int(parents[bi])
            if par < 0 or par >= nbone:
                W[bi] = L[bi]
            else:
                W[bi] = L[bi] @ W[par]
        # palette = bind @ world
        P = np.einsum("nij,njk->nik", self.binds, W)  # (nbone,4,4)
        # 顶点蒙皮: v' = Σ_k w_k · (ph @ P[gb_k])[0:3]
        Vh = np.concatenate([self.V, np.ones((self.nvert, 1))], axis=1)  # (nvert,4)
        gb = self.gb
        w = self._skin_w
        out = np.zeros((self.nvert, 3), dtype=np.float64)
        for k in range(4):
            valid = self._skin_valid[:, k]
            if not valid.any():
                continue
            gi = gb[valid, k]
            Ph = P[gi]  # (nv,4,4)
            # ph @ P -> (nv,4) 取前3
            tv = np.einsum("nj,njk->nk", Vh[valid], Ph)[:, :3]
            out[valid] += w[valid, k][:, None] * tv
        # The game lights with the stored vertex normals.  Transform their
        # directions through the same palette rotations as skinned vertices.
        normals = np.zeros((self.nvert, 3), dtype=np.float64)
        for k in range(4):
            valid = self._skin_valid[:, k]
            if not valid.any():
                continue
            gi = gb[valid, k]
            transformed = np.einsum(
                "nj,njk->nk", self.NRM[valid], P[gi, :3, :3])
            normals[valid] += w[valid, k][:, None] * transformed
        lengths = np.linalg.norm(normals, axis=1)
        normals /= np.maximum(lengths[:, None], 1e-12)
        joints = W[:, 3, 0:3].copy()
        self._anim_cache_fi = fi
        self._anim_cache = (out, joints)
        self._anim_normals = normals
        return self._anim_cache

def export_groups_json(model, dst, groups=None):
    """导出按 group 分组的嫁接用 JSON（供外部嫁接工具 / 后续脚本使用）。

    每个 group 记录其三角面引用的顶点：位置/UV/法线/slot 骨与权重/解析出的全局骨，
    连同骨架（名字/父/bind 矩阵）与 group 的 bone_remap。坐标与 read_bms 解码一致
    （bind 位姿网格空间）。``groups`` 为要导出的组索引列表（None = 全部）。
    """
    import json

    if groups is None:
        groups = list(range(model.ngroups))
    gset = set(int(g) for g in groups)

    def w_norm(a):
        return a.tolist() if a is not None else None

    root = {
        "model": os.path.basename(model._src) if model._src else "",
        "info": {
            "nbone": model.nbone, "nvert": model.nvert,
            "ntris": model.ntris, "ngroups": model.ngroups,
            "tex_names": list(model.tex_names),
            "export_groups": sorted(gset),
        },
        "skeleton": [
            {"name": model.bone_names[i],
             "parent": int(model.parents[i]),
             "bind": model.binds[i].tolist()}
            for i in range(model.nbone)
        ],
        "groups": [],
    }
    for g in range(model.ngroups):
        if g not in gset:
            continue
        tris_g = model.T[model.Tg == g]
        vset = sorted({int(v) for t in tris_g for v in t})
        grp = model.groups[g]
        remap = list(grp[6])
        verts_j = []
        for vi in vset:
            verts_j.append({
                "vi": vi,
                "pos": w_norm(model.V[vi]),
                "uv": w_norm(model.UV[vi]),
                "normal": w_norm(model.NRM[vi]),
                "slots": w_norm(model.gb[vi]),
                "weights": w_norm(model.gw[vi]),
                "dom_bone": int(model.dom[vi]),
            })
        root["groups"].append({
            "index": g,
            "mat_id": int(grp[1]),
            "tex": (model.tex_names[grp[1]]
                    if 0 <= grp[1] < len(model.tex_names) else ""),
            "vfmt": int(grp[0]),
            "remap": remap,
            "tri_count": int(len(tris_g)),
            "vert_count": len(vset),
            "verts": verts_j,
            "tris": [[int(a), int(b), int(c)] for a, b, c in tris_g],
        })
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(root, fh, ensure_ascii=False, indent=1)
    return root


def export_bones_json(model, dst, bones=None):
    """按骨导出：把给定骨（索引或名字）权重>0 命中的全部三角面取出，写成与组导出同构的
    嫁接 JSON（每组即一根骨），供 `groups_json_to_obj` 转 OBJ。

    ``bones`` 为骨索引/名字列表（None = 全部骨）。tri 选取用 ``model.tri_inf``（权重>0），
    保证 rigid 部件网格完整（含次权重三角，不会漏边）。用于导出没有独立 group 的 rigid 部件
    （如 bowman 的弓挂在持弓骨上）。
    """
    import json

    def w_norm(a):
        return a.tolist() if a is not None else None

    if bones is None:
        bones = list(range(model.nbone))
    bidx = []
    for b in bones:
        if isinstance(b, str):
            try:
                bidx.append(model.bone_names.index(b))
            except ValueError:
                continue
        else:
            bidx.append(int(b))
    bset = sorted(set(bidx))

    root = {
        "model": os.path.basename(model._src) if model._src else "",
        "info": {
            "nbone": model.nbone, "nvert": model.nvert,
            "ntris": model.ntris, "ngroups": model.ngroups,
            "tex_names": list(model.tex_names),
            "export_bones": bset,
        },
        "skeleton": [
            {"name": model.bone_names[i],
             "parent": int(model.parents[i]),
             "bind": model.binds[i].tolist()}
            for i in range(model.nbone)
        ],
        "groups": [],
    }
    for b in bset:
        mask = model.tri_inf[:, b]
        tris_b = model.T[mask]
        if tris_b.shape[0] == 0:
            continue
        vset = sorted({int(v) for t in tris_b for v in t})
        # slots 沿用全局骨（与组导出一致，consumer 直接按全局骨绑定）；
        # 同时给出长度 16 的 bone_remap（slot→全局骨），供需要局部 slot 方案的工具。
        used = sorted({int(model.gb[vi, k]) for vi in vset for k in range(4)
                       if 0 <= int(model.gb[vi, k]) < model.nbone})
        remap = [255] * 16
        for i, g in enumerate(used[:16]):
            remap[i] = g
        verts_j = []
        for vi in vset:
            verts_j.append({
                "vi": vi,
                "pos": w_norm(model.V[vi]),
                "uv": w_norm(model.UV[vi]),
                "normal": w_norm(model.NRM[vi]),
                "slots": w_norm(model.gb[vi]),
                "weights": w_norm(model.gw[vi]),
                "dom_bone": int(model.dom[vi]),
            })
        root["groups"].append({
            "index": b,
            "bone_name": model.bone_names[b],
            "mat_id": -1,
            "tex": (model.tex_names[model.Tm[tris_b[0][0]]]
                    if 0 <= model.Tm[tris_b[0][0]] < len(model.tex_names) else ""),
            "vfmt": 0,
            "remap": remap,
            "tri_count": int(tris_b.shape[0]),
            "vert_count": len(vset),
            "verts": verts_j,
            "tris": [[int(a), int(b_), int(c)] for a, b_, c in tris_b],
        })
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(root, fh, ensure_ascii=False, indent=1)
    return root


def groups_json_to_obj(json_path, dst):
    """把 export_groups_json 产出的组 JSON 转成 OBJ（每组合并顶点，v/vt/vn + f）。

    便于把选中的部分（如翅膀 grp8）直接拖进 Blender / 其他查看器核对或继续加工。
    """
    import json
    with open(json_path, encoding="utf-8") as fh:
        d = json.load(fh)

    v_lines = []
    vt_lines = []
    vn_lines = []
    f_blocks = []
    lines = ["# groups from %s" % d.get("model", json_path)]
    vert_map = {}
    v_idx = 0
    for g in d.get("groups", []):
        remap = {}
        for v in g["verts"]:
            vi = int(v["vi"])
            if vi in vert_map:
                remap[vi] = vert_map[vi]
                continue
            p, uv, n = v["pos"], v["uv"], v["normal"]
            v_idx += 1
            v_lines.append(f"v {p[0]:.6f} {p[1]:.6f} {p[2]:.6f}")
            if uv:
                vt_lines.append(f"vt {uv[0]:.6f} {uv[1]:.6f}")
            if n:
                vn_lines.append(f"vn {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
            vert_map[vi] = v_idx
            remap[vi] = v_idx
        f_blocks.append(f"g grp{g['index']}")
        if g.get("tex"):
            f_blocks.append(f"usemtl {g['tex']}")
        for a, b, c in g["tris"]:
            ia, ib, ic = remap[a], remap[b], remap[c]
            has_uv = bool(g["verts"] and g["verts"][0].get("uv"))
            has_n = bool(g["verts"] and g["verts"][0].get("normal"))
            if has_n:
                f = f"f {ia}/{ia}/{ia} {ib}/{ib}/{ib} {ic}/{ic}/{ic}"
            elif has_uv:
                f = f"f {ia}/{ia} {ib}/{ib} {ic}/{ic}"
            else:
                f = f"f {ia} {ib} {ic}"
            f_blocks.append(f)
    with open(dst, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines + v_lines + vt_lines + vn_lines + f_blocks) + "\n")
    return dst
