#!/usr/bin/env python3
"""宿主网格：`0x0F` / `0x10` / `0x2B` 的发射面。

## 引擎到底怎么拿到这个网格（证据链）

1. 发射面是 **挂载这个 .ptb 的模型实例**，不是 `.ptb` 自己的 `particle_effect_mesh` 槽：

   * atom 附件 `engine-routine`（`the analysis notes` L2274833–2274846）：
     `v7 = engine-routine(a2)`（分配 Emitter_t）→ `engine-routine(v6, v5)`（按 .ptb 初始化）
     → **`engine-routine(v7, a3, 1)`**，`a3` 就是挂载者的模型。
   * `engine-routine`（`04_update.c` L2768311–2768396）把它存进 **`emitter+588`**
     （`a1[147]`），带引用计数（`engine-routine` / `engine-routine`）。
   * `0x0F` / `0x10` / `0x2B` 读的都是 `engine-routine(particle) + 588`；
     `engine-routine`（`02_runtime_objects.c` L2763294）返回池块 **+28** = Emitter_t
     （同一对象 `+16` 是存活粒子数、`+28` 是 effect 指针、`+604` 是 layer 位）。

2. `.ptb` 里那个 `particle_effect_mesh` 槽（`effect+0x1918` = 6424，
   `01_serialization.c:712` `*(_DWORD *)(a2 + 6424) = engine-routine(ArgList, 0);`）
   是**另一条路**：把每个粒子画成网格实例。它和发射面无关，**不要混**。

3. 顶点/法线取的是 **当前蒙皮姿态**：
   `engine-routine`（`the engine` 006D19F0）先按 `weights × Σ bone_matrix[slot]`
   （`this+5` = 骨骼矩阵数组）合成 4×4，再乘顶点；
   `engine-routine` 同一路径取法线并归一化；`engine-routine` 取"骨骼 × attach 偏移"的矩阵，
   `engine-routine` 返回它的第 4 行（平移）——所以 `0x2B`/`0x31` 的"顶点下标"
   其实是 **attach 槽下标**（表在 `mesh+176`，9 × 32 字节，见 `bma_attach.py`）。
   静止（bind pose）时，蒙皮结果 == 文件里的顶点。

## 为什么只借解析器，不整套搬 bma-viewer

`gui/bma-viewer/lib/bma_model.py` 的 `Model` 是**显示层**：`to_disp = (x, z, y)` 轴交换
（matplotlib Z-up）、DDS 贴图 / 材质颜色 / 调色板 / 自发光。粒子发射只要**几何**
（顶点、三角形、法线），颜色一概不参与。所以这里只用
`bms_reader.read_bms`（纯 Python 解析器，无 numpy）直接拿文件里的顶点坐标，
**不做任何显示变换、不碰材质**。

> "ptb 硬套 unicorn.bma 颜色不对"那次教训就在显示/材质层，而几何层是干净的；
> 把这两层分开，颜色问题就不会污染发射面。

## 与引擎的已知差异

* bind pose vs 动画姿态：引擎用**当前**骨骼矩阵，这里是 rest（静止）。宿主模型若在
  播动画（例如 `il_attack.bsa`），发射点会随骨骼动，这里不会。
* 三角形条带（`mesh+464 & 4`）：引擎走"取相邻不同三点"的分支；这里按普通三角列表
  处理（该位在 KB 资产里未见于本路径）。
"""

import math
import os
import sys

_LIB = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "gui", "bma-viewer", "lib"))
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

import bms_reader  # noqa: E402
import bma_attach  # noqa: E402


def _mat_inv4(m):
    """4×4 行主序求逆（Gauss-Jordan）。奇异 -> None。"""
    a = [list(m[i * 4:(i + 1) * 4]) + [1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]
    for col in range(4):
        piv = max(range(col, 4), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            return None
        a[col], a[piv] = a[piv], a[col]
        d = a[col][col]
        a[col] = [v / d for v in a[col]]
        for r in range(4):
            if r != col and a[r][col] != 0.0:
                f = a[r][col]
                a[r] = [v - f * w for v, w in zip(a[r], a[col])]
    return [a[i][4 + j] for i in range(4) for j in range(4)]


def _bone_rest(mesh):
    """骨骼 rest 世界矩阵（文件里存的是 bind，rest = inv(bind)）。"""
    out = []
    sk = mesh.get("skeleton") or []
    for ent in sk:
        mat = None
        if isinstance(ent, (tuple, list)) and len(ent) >= 8:
            raw = ent[7]
            if isinstance(raw, (tuple, list)) and len(raw) == 16:
                mat = _mat_inv4([float(x) for x in raw])
        out.append(mat)
    return out


class HostMesh:
    """静态宿主网格（bind pose）。"""

    __slots__ = ("path", "pos", "nrm", "uv", "subs", "bbox_min", "bbox_max",
                 "attach", "_rest", "_edges",
                 "c_diff", "c_lum", "c_spec", "c_env", "spec_tex", "env_tex")

    def __init__(self, path):
        self.path = path
        mesh = bms_reader.read_bms(path)
        self.pos = [tuple(float(c) for c in v["pos"]) for v in mesh["verts"]]
        self.nrm = [tuple(float(c) for c in v["normal"]) for v in mesh["verts"]]
        # type 5 需要 UV：引擎 engine-routine 用 effect+80 的贴图给网格着色
        self.uv = [tuple(float(c) for c in v.get("uv", (0.0, 0.0))) for v in mesh["verts"]]
        # Mesh material (the engine draws type 5 through the mesh material):
        # cDiffuse/cLuminosity/cSpecular/cEnv + spec/env textures.
        self.c_diff = (1.0, 1.0, 1.0)
        self.c_lum = (0.0, 0.0, 0.0)
        self.c_spec = (0.0, 0.0, 0.0)
        self.c_env = (0.0, 0.0, 0.0)
        self.spec_tex = ""
        self.env_tex = ""
        try:
            from bma_model import _parse_mat_strs, _parse_mat_vec3
            raw = mesh.get("material_data_raw") or b""
            found = _parse_mat_vec3(raw, b"cDiffuse")
            if found:
                self.c_diff = tuple(found[0][:3])
            found = _parse_mat_vec3(raw, b"cLuminosity")
            if found:
                self.c_lum = tuple(found[0][:3])
            found = _parse_mat_vec3(raw, b"cSpecular")
            if found:
                self.c_spec = tuple(found[0][:3])
            found = _parse_mat_vec3(raw, b"cEnv")
            if found:
                self.c_env = tuple(found[0][:3])
            found = _parse_mat_strs(raw, b"texSpecular")
            if found:
                self.spec_tex = found[0]
            found = _parse_mat_strs(raw, b"texEnv")
            if found:
                self.env_tex = found[0]
        except Exception:
            pass
        idx = mesh["indices"]

        # 子网格（引擎：rand()%子网格数 -> rand()%该子网格三角形数）
        subs = []
        for g in mesh["groups"]:
            off, cnt = int(g[2]), int(g[3])
            tris = []
            for j in range(off, min(off + cnt, len(idx)) - 2, 3):
                a, b, c = int(idx[j]), int(idx[j + 1]), int(idx[j + 2])
                if a != b and b != c and a != c:
                    tris.append((a, b, c))
            if tris:
                subs.append(tris)
        if not subs:
            raise ValueError("%s: 网格里没有三角形" % path)
        self.subs = subs

        xs = self.pos
        self.bbox_min = (min(p[0] for p in xs), min(p[1] for p in xs), min(p[2] for p in xs))
        self.bbox_max = (max(p[0] for p in xs), max(p[1] for p in xs), max(p[2] for p in xs))

        try:
            self.attach = list(bma_attach.read_attach_points_full(path))
        except Exception:
            self.attach = []
        self._rest = _bone_rest(mesh)
        self._edges = None

    # ---------------------------------------------------------------- 采样

    @property
    def ntri(self):
        return sum(len(s) for s in self.subs)

    def pick_triangle(self, rng):
        """引擎顺序：`rand() % 子网格数`，再 `rand() % 三角形数`。"""
        si = rng.next() % len(self.subs) if len(self.subs) > 1 else 0
        sub = self.subs[si]
        ti = (rng.next() % len(sub)) if len(sub) else 0
        return sub[ti]

    def center(self):
        lo, hi = self.bbox_min, self.bbox_max
        return ((lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5, (lo[2] + hi[2]) * 0.5)

    def attach_pos(self, slot):
        """attach 槽 -> 世界位置（引擎 `engine-routine` + `engine-routine` 的平移行）。

        引擎在 `bone_index <= 0`（空槽）时回退**包围盒中心**，这里也返回 `None`
        由调用方走同一个回退。
        """
        if not self.attach:
            return None
        slot = int(slot)
        if slot < 0 or slot >= len(self.attach):
            return None
        rec = self.attach[slot]
        bone = int(rec[0])
        if bone <= 0 or bone >= len(self._rest):
            return None
        m = self._rest[bone]
        if m is None:
            return None
        ox, oy, oz = float(rec[1]), float(rec[2]), float(rec[3])
        return (m[0] * ox + m[1] * oy + m[2] * oz + m[3],
                m[4] * ox + m[5] * oy + m[6] * oz + m[7],
                m[8] * ox + m[9] * oy + m[10] * oz + m[11])

    # ---------------------------------------------------------------- 线框（调试用）

    def edges(self):
        """去重后的三角形边（画宿主模型轮廓用；粒子发射本身不需要）。"""
        if self._edges is None:
            seen = set()
            out = []
            for sub in self.subs:
                for a, b, c in sub:
                    for u, v in ((a, b), (b, c), (a, c)):
                        k = (u, v) if u < v else (v, u)
                        if k not in seen:
                            seen.add(k)
                            out.append(k)
            self._edges = out
        return self._edges


def from_arrays(pos, nrm, subs, path="<synthetic>", attach=(), rest=()):
    """不读文件，直接用数组建 HostMesh（给测试/嵌入用）。

    `subs` = [[(i0,i1,i2), ...], ...]（每个子网格一组三角形）；`nrm` 缺省用 (0,1,0)。
    """
    obj = HostMesh.__new__(HostMesh)
    obj.path = path
    obj.pos = [tuple(float(c) for c in v) for v in pos]
    obj.nrm = [tuple(float(c) for c in n) for n in (nrm or [(0.0, 1.0, 0.0)] * len(pos))]
    obj.subs = [[tuple(int(i) for i in t) for t in sub] for sub in subs if sub]
    if not obj.subs:
        raise ValueError("from_arrays: subs 为空")
    xs = obj.pos
    obj.bbox_min = (min(p[0] for p in xs), min(p[1] for p in xs), min(p[2] for p in xs))
    obj.bbox_max = (max(p[0] for p in xs), max(p[1] for p in xs), max(p[2] for p in xs))
    obj.attach = list(attach)
    obj._rest = list(rest)
    obj._edges = None
    return obj


def load(path):
    return HostMesh(path)


# ---------------------------------------------------------------- 自检

def _selftest():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("bma")
    a = ap.parse_args()
    hm = load(a.bma)
    print("file      :", hm.path)
    print("verts     : %d   triangles: %d   submeshes: %d" % (len(hm.pos), hm.ntri, len(hm.subs)))
    print("bbox      : %s .. %s" % (hm.bbox_min, hm.bbox_max))
    print("center    : %s" % (hm.center(),))
    print("attach    : %d 槽" % len(hm.attach))
    for i in range(len(hm.attach)):
        print("   slot %d -> %s" % (i, hm.attach_pos(i)))
    print("edges     : %d" % len(hm.edges()))


if __name__ == "__main__":
    _selftest()
