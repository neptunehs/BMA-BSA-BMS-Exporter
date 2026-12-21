#!/usr/bin/env python3
"""BMA/BMS 模型查看器（tkinter + matplotlib 3D；BMA 骨树点击高亮）。

打开任意 .bma → 3D 显示模型（贴图色/灰底明暗/按组分色）+ 全部骨明细树；
点击某骨 → 模型上该骨影响的顶点高亮 + 该骨骨架节点标亮 + 骨架线叠加。
用于检查模型骨骼与蒙皮归属（如 fairy 翅膀 box 骨识别）。

数据约定（详见项目设计文档"BMA 查看器"一节）：
- 顶点骨字节为 group 内 16-slot 调色板索引；先按"首个引用该顶点的 idx 区间"
  确定顶点所属 group，再经该 group 的 bone_remap 换成全局骨索引。
- 主导骨 = 权重最大（>0）的有效 slot 映射出的全局骨；影响骨 = 任一权重>0 slot 的全局骨。
- 网格顶点 pos 即 bind 位姿网格空间坐标，直接绘制；骨点 = inv(bind)[3,:3]。
- 显示坐标系：base = (gx, gz, gy)（游戏 Y-up → matplotlib Z-up）。正投影视图
  camera 固定 elev0/azim-90（mplot3d 该视角屏幕右=d0、上=d2），各视图用数据置换：
  front=(gx,gz,gy)、side=(gz,gx,gy)、top=(gx,gy,gz)；iso 用 elev30/azim-60。

双份部署（本文件逐字节相同，仅 sys.path 自适应）：
- 目录格式统一：支持模块一律放在 lib/（house convention）。
- 内部版 tools/bma_viewer/：lib/ 优先，再回退 ../../scripts（bms_reader/dds_decoder/
  bsa_io 这三个不进发布包）。
- 对外版 gui/bma-viewer/：lib/ 全量自包含；发布布局里 ../../scripts 不存在，
  回退分支不生效 ⇒ 无外部依赖（统一后两份字节一致）。
"""
from __future__ import annotations

import math
import os
import sys

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(SRC_DIR, "lib")
if not os.path.isdir(LIB_DIR):
    raise SystemExit(
        "lib/ must sit next to bma_viewer.py (self-contained release layout)")
sys.path.insert(0, LIB_DIR)          # 支持模块：lib/ 里的副本永远优先

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.image import AxesImage
from mpl_toolkits.mplot3d import proj3d
from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection

from bma_model import Model, export_groups_json, export_bones_json, groups_json_to_obj
from bma_attach import (read_attach_points, read_attach_points_full,
                        write_attach_points)
from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang
from material_family_docs import family_doc, header_doc, param_doc


# ── 查看器 GUI ────────────────────────────────────────────────────────

def load_attach_points_json(path) -> dict:
    """Read ``kb.attach-points/1`` (homm6/spec/slot-json.md).

    Positions only: ``points`` are the available attach points; the user picks
    which one goes into which KB slot.  No role/priority/mapping is read or
    produced.
    """
    import json
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or data.get("schema") != "kb.attach-points/1":
        raise ValueError("schema is not kb.attach-points/1")
    # 2026-12-11: a record pos is a bind-pose MODEL-space point, never a
    # bone-local offset (homm6/spec/slot-json.md).  Reject explicit other spaces;
    # old documents without the field are treated as model-bind.
    space = data.get("space", "model-bind")
    if space != "model-bind":
        raise ValueError("space is %r, expected 'model-bind'" % (space,))
    points = data.get("points")
    if not isinstance(points, list):
        raise ValueError("points[] is missing")
    for i, point in enumerate(points):
        if not isinstance(point, dict):
            raise ValueError("points[%d] is not an object" % i)
        for key in ("name", "pos", "rot", "scale", "bound", "bone"):
            if key not in point:
                raise ValueError("points[%d].%s is missing" % (i, key))
        for key in ("pos", "rot"):
            vals = point[key]
            if not isinstance(vals, list) or len(vals) != 3:
                raise ValueError("points[%d].%s must have 3 numbers" % (i, key))
        if point["bound"] and (point["bone"] is None or int(point["bone"]) < 1):
            raise ValueError("points[%d] is bound but has no usable bone" % i)
        if not point["bound"] and not point.get("warning"):
            raise ValueError("points[%d] is unbound but carries no warning" % i)
    return data


GROUP_COLORS = [
    (0.85, 0.20, 0.20), (0.20, 0.70, 0.25), (0.20, 0.35, 0.85),
    (0.95, 0.85, 0.15), (0.85, 0.20, 0.75), (0.10, 0.80, 0.85),
    (0.95, 0.55, 0.15), (0.60, 0.30, 0.90), (1.00, 0.40, 0.60),
    (0.00, 0.70, 0.45), (0.50, 0.35, 0.15), (0.70, 0.70, 0.70),
]

HIGHLIGHT_COLOR = (1.0, 0.22, 0.10)
DIM_COLOR = (0.22, 0.22, 0.26)
SKELETON_COLOR = (0.25, 0.85, 1.0)
BG_DARK = (0.07, 0.08, 0.10)
BG_MID = (0.33, 0.35, 0.39)
BG_LIGHT = (0.93, 0.94, 0.96)
BG_LEVELS = ("dark", "mid", "light")
BG_RGB = {"dark": BG_DARK, "mid": BG_MID, "light": BG_LIGHT}
# 地面网格：编辑器可见网格 = 16 世界单位
# 蓝色格 + 白色外框。viewer 面向 1–3 单位模型，按 GRID_STEPS 缩格，
# 步长上限仍是 editor 的 16，格数上限 10。
GRID_STEPS = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
GRID_TARGET_CELLS = 10
GRID_MAX_CELLS = 2000
EDITOR_GRID_CELL = 16.0
# editor 原值：主网格 0xFF0000FF（不透明纯蓝），外框 0xFFFFFFFF（白）。
GRID_RGBA = (0.0, 0.0, 1.0, 1.0)
GRID_BORDER_RGBA = (1.0, 1.0, 1.0, 1.0)
# 棋盘格是 viewer 的深度提示（editor 的 ShowChessCell 是绿/青六点轮廓，不是这个）：
# 一格近黑、一格灰，按 i+j 交替；先于网格线/模型绘制，不写 z-buffer。
CHECKER_DARK = (0.12, 0.12, 0.14, 1.0)
CHECKER_LIGHT = (0.48, 0.50, 0.54, 1.0)
GRID_MAX_FILL_CELLS = 2500
# viewer 无地形面：网格贴 y=0；外框略抬 0.001 只为避免与网格线 z-fighting。
GRID_BORDER_LIFT = 0.001
RASTER_MAX_DIM = 720
# 贴图 alpha 裁切阈值。
# 引擎：ALPHAFUNC=GREATER(5)，ALPHAREF = alpharef*arg_4/128（材质 apply 路径，
# 证据见设计文档 alpha 裁切一节）；arg_4 未追，viewer 取 arg_4=128 ⇒ ref=alpharef/255，
# 语料默认 alpharef=128 ⇒ 0.502。ARGB 比较用 > 阈值。
ALPHA_REF_DEFAULT = 0.5


def _hex(c):
    return "#%02x%02x%02x" % (int(c[0] * 255), int(c[1] * 255), int(c[2] * 255))


class _HoverTip:
    """参数旁的 ⓘ：鼠标移上去显示说明，不占用布局空间。"""

    def __init__(self, widget, text_fn):
        self.widget = widget
        self.text_fn = text_fn
        self.tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        text = self.text_fn()
        if not text or self.tip is not None:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        try:
            self.tip.attributes("-topmost", True)
        except Exception:                                    # noqa: BLE001
            pass
        tk.Label(
            self.tip, text=text, justify="left", background="#ffffe0",
            relief="solid", borderwidth=1, wraplength=320,
            padx=5, pady=3).pack()
        x = self.widget.winfo_rootx() + self.widget.winfo_width() + 4
        y = self.widget.winfo_rooty() + 2
        self.tip.wm_geometry(f"+{x}+{y}")

    def _hide(self, _event=None):
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


# ── 缩放百分比 / 多视角截图 契约（the viewer contract）─────

ZOOM_PRESETS = (25, 50, 75, 100, 150, 200, 300, 400, 800)
PNG_CELL_DEFAULT = 1024
_VIEW_CAMERA = {
    "front": ((0, 1, 2), 0, -90),
    "side": ((1, 0, 2), 0, -90),
    "top": ((0, 2, 1), 0, -90),
    "iso": ((0, 1, 2), 30, -60),
}


def zoom_from_percent(pct):
    """显示比例百分比 → matplotlib 半径因子（200% → 0.5，模型放大 2×）。"""
    return 100.0 / float(pct)


def percent_from_zoom(zoom):
    """matplotlib 半径因子 → 显示比例百分比（0.5 → 200%，1.0 → 100%）。"""
    return 100.0 / float(zoom)


def disp_coords(arr, perm):
    """游戏坐标 → 显示坐标：先 base=(gx,gz,gy)，再按 perm 选 base 轴序。"""
    return arr[..., [0, 2, 1]][..., perm]


def inv_disp_coords(d, perm):
    """:func:`disp_coords` 的逆：显示坐标 → 模型（游戏）坐标。

    ``disp_coords`` 是"固定轴置换 base=(x,z,y)"再"按 perm 选序"，两步都是置换，
    所以逆就是先后退 perm、再退回 base 轴序。
    """
    perm = list(perm)
    back_perm = [0] * 3
    for i, p in enumerate(perm):
        back_perm[p] = i
    base = np.asarray(d, dtype=float)[..., back_perm]      # 退 perm
    out = np.empty_like(base)
    out[..., 0] = base[..., 0]
    out[..., 1] = base[..., 2]
    out[..., 2] = base[..., 1]
    return out


# ── 地面网格（the viewer contract）────────────────────


def _grid_layout(V):
    """网格布局：返回 ``(x0, x1, z0, z1, step)``；无效/异常坐标返回 ``None``。"""
    V = np.asarray(V, dtype=np.float64)
    if V.ndim != 2 or V.shape[0] == 0 or V.shape[1] < 3:
        return None
    x, z = V[:, 0], V[:, 2]
    ok = np.isfinite(x) & np.isfinite(z)
    if not ok.any():
        return None
    x, z = x[ok], z[ok]
    lo = np.array([x.min(), z.min()], dtype=np.float64)
    hi = np.array([x.max(), z.max()], dtype=np.float64)
    span_h = float(max(hi[0] - lo[0], hi[1] - lo[1], 1e-3))
    y = V[:, 1]
    span_v = float(np.ptp(y[np.isfinite(y)])) if np.isfinite(y).any() else 0.0
    # 网格铺满取景范围（不是只垫在脚下）：取模型水平/竖直跨度的 2.8 倍。
    target = max(span_h, span_v, 1e-3) * 2.8
    target = max(target, 1.0)
    cx = (lo[0] + hi[0]) * 0.5
    cz = (lo[1] + hi[1]) * 0.5
    lo = np.array([cx - target * 0.5, cz - target * 0.5])
    hi = np.array([cx + target * 0.5, cz + target * 0.5])
    span = float(max(hi[0] - lo[0], hi[1] - lo[1], 1e-3))
    # editor 固定 16；viewer 取“跨度内格数 ≤ 10”的最小档，最大仍为 16。
    step = GRID_STEPS[-1]
    for cand in GRID_STEPS:
        if span / cand <= GRID_TARGET_CELLS:
            step = cand
            break
    # 防御异常坐标（损坏 BMA / 非单位级数据）：步长用尽仍过密 ⇒ 不画网格，
    # 绝不生成百万条线把查看器卡死。
    if span / step > GRID_MAX_CELLS:
        return None
    x0 = math.floor(lo[0] / step) * step
    x1 = math.ceil(hi[0] / step) * step
    z0 = math.floor(lo[1] / step) * step
    z1 = math.ceil(hi[1] / step) * step
    if x1 - x0 < 2.0 * step:
        x0 -= step
        x1 += step
    if z1 - z0 < 2.0 * step:
        z0 -= step
        z1 += step
    return x0, x1, z0, z1, step


def ground_grid_segments(V, perm):
    """游戏地面上的世界对齐网格线段（显示坐标）。

    返回 ``(segs, kinds)``：``segs`` 形状 (n,2,3)（显示坐标，已按 ``perm``
    置换）；``kinds`` 形状 (n,)，0=网格线、1=外框。网格线在游戏 ``y=0``，
    外框在 ``y=0.001``；先网格后外框。网格原点固定在游戏原点，不跟随模型平移。

    实现依据：editor.exe 的可见格是 16 世界单位蓝色格 + 白色
    外框；viewer 对小模型把格缩到 0.25–16，步长上限仍为 16。
    """
    layout = _grid_layout(V)
    if layout is None:
        return np.zeros((0, 2, 3)), np.zeros(0, dtype=np.intp)
    x0, x1, z0, z1, step = layout
    # 内部线不含外边界：外框白线单独画，避免蓝线从白框下透出。
    xs = np.arange(x0, x1 + step * 0.5, step)
    zs = np.arange(z0, z1 + step * 0.5, step)
    eps = step * 1e-6
    xs = xs[(xs > x0 + eps) & (xs < x1 - eps)]
    zs = zs[(zs > z0 + eps) & (zs < z1 - eps)]
    lines = []
    for xv in xs:
        lines.append(((float(xv), 0.0, float(z0)), (float(xv), 0.0, float(z1))))
    for zv in zs:
        lines.append(((float(x0), 0.0, float(zv)), (float(x1), 0.0, float(zv))))
    kinds = [0] * len(lines)
    yb = GRID_BORDER_LIFT
    lines.extend([
        ((float(x0), yb, float(z0)), (float(x1), yb, float(z0))),
        ((float(x1), yb, float(z0)), (float(x1), yb, float(z1))),
        ((float(x1), yb, float(z1)), (float(x0), yb, float(z1))),
        ((float(x0), yb, float(z1)), (float(x0), yb, float(z0))),
    ])
    kinds.extend([1] * 4)
    return (disp_coords(np.asarray(lines, dtype=np.float64), perm),
            np.asarray(kinds, dtype=np.intp))


def ground_grid_cells(V, perm):
    """棋盘格填色方格（显示坐标）：返回 ``(cells, colors)``。

    ``cells`` 形状 (n,4,3)，每个方格四个角都在游戏 ``y=0``；``colors`` 形状
    (n,4)，按 ``i+j`` 奇偶交替深/浅色。方格数 > ``GRID_MAX_FILL_CELLS`` 时
    返回空，只保留网格线（大坐标/损坏数据的安全阀）。
    """
    layout = _grid_layout(V)
    if layout is None:
        return np.zeros((0, 4, 3)), np.zeros((0, 4), dtype=np.float64)
    x0, x1, z0, z1, step = layout
    nx = max(1, int(round((x1 - x0) / step)))
    nz = max(1, int(round((z1 - z0) / step)))
    if nx * nz > GRID_MAX_FILL_CELLS:
        return np.zeros((0, 4, 3)), np.zeros((0, 4), dtype=np.float64)
    cells, colors = [], []
    for j in range(nz):
        za = z0 + j * step
        zb = za + step
        for i in range(nx):
            xa = x0 + i * step
            xb = xa + step
            cells.append(((xa, 0.0, za), (xb, 0.0, za),
                          (xb, 0.0, zb), (xa, 0.0, zb)))
            colors.append(CHECKER_DARK if (i + j) % 2 == 0 else CHECKER_LIGHT)
    if not cells:
        return np.zeros((0, 4, 3)), np.zeros((0, 4), dtype=np.float64)
    return (disp_coords(np.asarray(cells, dtype=np.float64), perm),
            np.asarray(colors, dtype=np.float64))


def ground_grid_colors(kinds, bg=None):
    """editor 原值配色：网格线蓝色、外框白色。

    ``bg`` 只保留为旧调用兼容参数，已不参与配色。
    """
    kinds = np.asarray(kinds, dtype=np.intp).ravel()
    out = np.empty((len(kinds), 4), dtype=np.float64)
    out[:] = GRID_RGBA
    out[kinds == 1] = GRID_BORDER_RGBA
    return out


def project_screen(ax, pts, scale=1.0):
    """3D 显示坐标 → axes 像素坐标（origin 在 axes 左下角）。

    返回 ``(screen, depth, bbox)``；``screen`` 形状 = ``pts`` 去掉末轴 + (2,)，
    ``depth`` 形状 = ``pts`` 去掉末轴。正交投影下 depth 沿屏幕线性，可直接
    用于线段深度插值。
    """
    pts = np.asarray(pts, dtype=np.float64)
    flat = pts.reshape(-1, 3)
    x, y, z = proj3d.proj_transform(flat[:, 0], flat[:, 1], flat[:, 2],
                                    ax.get_proj())
    display = ax.transData.transform(np.column_stack([x, y]))
    bbox = ax.bbox
    screen = (display - np.array([bbox.x0, bbox.y0])) * float(scale)
    return (screen.reshape(pts.shape[:-1] + (2,)),
            z.reshape(pts.shape[:-1]), bbox)


def draw_ground_cells(rgba, cells, colors):
    """把棋盘格四边形填进 RGBA（屏幕坐标，不写 z-buffer）。

    填色先于网格线和模型，模型随后绘制 ⇒ 模型始终在填色之上。只做凸四边形
    （正交投影下的方格）两个三角形的像素中心覆盖，不做纹理/透视插值。
    """
    quads = np.asarray(cells, dtype=np.float64)
    cols = np.asarray(colors, dtype=np.float64)
    if quads.size == 0 or cols.size == 0:
        return rgba
    h, w = rgba.shape[:2]
    for qi in range(quads.shape[0]):
        quad = quads[qi]
        if not np.isfinite(quad).all():
            continue
        c = np.clip(cols[qi] if qi < len(cols) else cols[-1], 0.0, 1.0)
        pix = np.rint(c * 255.0).astype(np.uint8)
        for ia, ib, ic in ((0, 1, 2), (0, 2, 3)):
            p0, p1, p2 = quad[ia], quad[ib], quad[ic]
            xs = np.array([p0[0], p1[0], p2[0]])
            ys = np.array([p0[1], p1[1], p2[1]])
            minx = max(int(np.floor(xs.min())), 0)
            maxx = min(int(np.ceil(xs.max())), w - 1)
            miny = max(int(np.floor(ys.min())), 0)
            maxy = min(int(np.ceil(ys.max())), h - 1)
            if minx > maxx or miny > maxy:
                continue
            gx, gy = np.meshgrid(np.arange(minx, maxx + 1) + 0.5,
                                 np.arange(miny, maxy + 1) + 0.5)
            e0 = ((p1[0] - p0[0]) * (gy - p0[1])
                  - (p1[1] - p0[1]) * (gx - p0[0]))
            e1 = ((p2[0] - p1[0]) * (gy - p1[1])
                  - (p2[1] - p1[1]) * (gx - p1[0]))
            e2 = ((p0[0] - p2[0]) * (gy - p2[1])
                  - (p0[1] - p2[1]) * (gx - p2[0]))
            inside = (((e0 >= 0) & (e1 >= 0) & (e2 >= 0))
                      | ((e0 <= 0) & (e1 <= 0) & (e2 <= 0)))
            if inside.any():
                rgba[miny:maxy + 1, minx:maxx + 1][inside] = pix
    return rgba


def draw_grid_lines(rgba, zbuf, segments, colors):
    """把网格线画进 RGBA + z-buffer（供软件光栅路径与 painter 底图共用）。

    每条线按屏幕主方向逐像素采样；同一像素取最近深度。网格线先写入 zbuf，
    随后模型三角形做正常 ``zp < zbuf`` 测试 ⇒ 模型自然遮挡网格。
    """
    segs = np.asarray(segments, dtype=np.float64)
    cols = np.asarray(colors, dtype=np.float64)
    if segs.size == 0 or cols.size == 0:
        return rgba
    h, w = zbuf.shape
    depth = np.full((h, w), np.inf, dtype=np.float64)
    pix_col = np.zeros((h, w, 4), dtype=np.uint8)
    for i in range(segs.shape[0]):
        p0, p1 = segs[i, 0], segs[i, 1]
        if not (np.isfinite(p0).all() and np.isfinite(p1).all()):
            continue
        dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        n = int(np.ceil(max(abs(dx), abs(dy)))) + 1
        if n > 4 * (w + h):
            continue
        t = np.linspace(0.0, 1.0, max(n, 2))
        xs, ys, zs = p0[0] + dx * t, p0[1] + dy * t, p0[2] + dz * t
        xi = np.floor(xs).astype(np.intp)
        yi = np.floor(ys).astype(np.intp)
        ok = ((xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
              & np.isfinite(zs))
        if not ok.any():
            continue
        xi, yi, zs = xi[ok], yi[ok], zs[ok]
        pix = yi * w + xi
        order = np.lexsort((zs, pix))
        pix, zs = pix[order], zs[order]
        first = np.empty(pix.shape[0], dtype=bool)
        first[0] = True
        first[1:] = pix[1:] != pix[:-1]
        pix, zs = pix[first], zs[first]
        yu, xu = np.divmod(pix, w)
        upd = zs <= depth[yu, xu] + 1e-9
        if not upd.any():
            continue
        yu, xu, zs = yu[upd], xu[upd], zs[upd]
        depth[yu, xu] = zs
        c = np.clip(cols[i] if i < len(cols) else cols[-1], 0.0, 1.0)
        pix_col[yu, xu, :3] = np.rint(c[:3] * 255.0).astype(np.uint8)
        pix_col[yu, xu, 3] = int(round(float(c[3]) * 255.0))
    mask = np.isfinite(depth)
    if mask.any():
        zbuf[mask] = depth[mask]
        rgba[mask] = pix_col[mask]
    return rgba


# ── 材质预览：spec/env（the viewer contract）──

# D3D9 标准 cube 约定的选面表：(主轴, 号, u轴, u号, v轴, v号)
_CUBE_SEL = (
    (0, 1, 2, -1, 1, -1),   # +X: u=-z, v=-y,  denom |x|
    (0, -1, 2, 1, 1, -1),   # -X: u=+z, v=-y,  denom |x|
    (1, 1, 0, 1, 2, 1),     # +Y: u=+x, v=+z,  denom |y|
    (1, -1, 0, 1, 2, -1),   # -Y: u=+x, v=-z,  denom |y|
    (2, 1, 0, 1, 1, -1),    # +Z: u=+x, v=-y,  denom |z|
    (2, -1, 0, -1, 1, -1),  # -Z: u=-x, v=-y,  denom |z|
)


def cube_sample(env, dirs):
    """对方向数组采样 cubemap（nearest mip0，D3D9 标准选面/uv 约定）。

    env: load_cubemap 产物 {'faces':[(h,w,3) x6]}；dirs: (...,3)（不用单位化）。
    返回 (...,3) float。无命中（退化方向）→ (0,0,0)。
    """
    dirs = np.asarray(dirs, dtype=np.float64)
    out = np.zeros(dirs.shape[:-1] + (3,), dtype=np.float64)
    adir = dirs.reshape(-1, 3)
    a = np.abs(adir)
    ma = a.argmax(axis=1)
    outf = out.reshape(-1, 3)
    for fi, (ax, sign, ua, us, va, vs) in enumerate(_CUBE_SEL):
        mask = (ma == ax) & (np.sign(adir[:, ax]) == sign)
        if not mask.any():
            continue
        d = adir[mask]
        denom = np.maximum(np.abs(d[:, ax]), 1e-12)
        u = np.clip((d[:, ua] * us) / denom * 0.5 + 0.5, 0.0, 1.0)
        v = np.clip((d[:, va] * vs) / denom * 0.5 + 0.5, 0.0, 1.0)
        face = env["faces"][fi]
        h, w = face.shape[0], face.shape[1]
        tx = np.minimum((u * w).astype(np.intp), w - 1)
        ty = np.minimum((v * h).astype(np.intp), h - 1)
        outf[mask] = face[ty, tx, :3]
    return out


def _view_dir_from_proj(proj, center):
    """正交投影下指向相机（单位化）的恒定向量（显示坐标系）。

    由 proj 矩阵数值方向导数得到 view-z 递增方向，再取反——避免对
    elev/azim 常量做解析假设。
    """
    p = np.asarray(center, dtype=np.float64)
    out = proj3d.proj_transform(p[0], p[1], p[2], proj)
    z0 = float(out[2])
    d = np.zeros(3)
    for i in range(3):
        e = np.zeros(3)
        e[i] = 1.0
        dz = proj3d.proj_transform(p[0] + e[0], p[1] + e[1], p[2] + e[2], proj)[2]
        d[i] = float(dz) - z0
    n = np.linalg.norm(d)
    if n < 1e-12:
        return np.array([0.0, 0.0, 1.0])
    return -d / n


def _face_normals_from_D(model, D):
    v0, v1, v2 = D[model.T[:, 0]], D[model.T[:, 1]], D[model.T[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(fn, axis=1)
    return fn / (ln[:, None] + 1e-12)


def _light_bright(face_norm):
    light = np.array([0.45, 0.55, 0.85])
    light /= np.linalg.norm(light)
    return np.clip(face_norm @ light, 0.18, 1.0)


def stored_normals(model, perm, NRM):
    """BMA 顶点法线按三角平均并转到当前显示轴序（含手性补偿）。"""
    nrm = NRM[model.T].mean(axis=1)
    lengths = np.linalg.norm(nrm, axis=1)
    nrm /= np.maximum(lengths[:, None], 1e-12)
    axes = np.array([0, 2, 1])[perm]
    inversions = sum(axes[i] > axes[j] for i in range(3) for j in range(i + 1, 3))
    handedness = -1.0 if inversions % 2 else 1.0
    return nrm[:, axes] * handedness


def texture_colors(model, tex_rgbs, flip_v, face_norm=None, view_dir=None,
                   return_lum=False, approx_material=False):
    """按三角材质 mat_id 采样各自 DDS（质心 UV）；未命中回退灰。

    2026-10-07：shader c3 的 cLum 应在光照后、贴图乘法前相加；return_lum=True
    额外返回贴图×cLum 项，让 face_colors 在已有 shade 后叠加。spec/env
    仍是视图的近似项，不能将 cLum 乘到 spec。
    """
    cu = np.clip(model.UV[model.T].mean(axis=1)[:, 0] % 1.0, 0, 0.999999)
    cv = np.clip(model.UV[model.T].mean(axis=1)[:, 1] % 1.0, 0, 0.999999)
    if tex_rgbs is None:
        tex_rgbs = [model.tex_rgb]
    base = np.zeros((model.ntris, 3), dtype=np.float64)
    lum_add = np.zeros_like(base) if return_lum else None
    sampled = np.zeros(model.ntris, dtype=bool)
    c_diffs = (getattr(model, "c_diffs", None) or []) if approx_material else []
    c_lums = (getattr(model, "c_lums", None) or []) if approx_material else []
    c_tints = (getattr(model, "c_tints", None) or []) if approx_material else []
    c_specs = (getattr(model, "c_specs", None) or []) if approx_material else []
    c_envs = (getattr(model, "c_envs", None) or []) if approx_material else []
    specs = getattr(model, "tex_spec_rgbs", None) if approx_material else None
    envs = getattr(model, "tex_envs", None) if approx_material else None
    lumis = getattr(model, "tex_lumi_rgbs", None) if approx_material else None
    lumi_mats = getattr(model, "lumi_mats", None)
    mask_lumi_mats = getattr(model, "mask_lumi_mats", None)
    bright = _light_bright(face_norm) if face_norm is not None else None
    for mat_id in np.unique(model.Tm):
        tex = tex_rgbs[mat_id] if 0 <= mat_id < len(tex_rgbs) else None
        if tex is None:
            continue
        mask = model.Tm == mat_id
        cu_m, cv_m = cu[mask], cv[mask]
        h, w = tex.shape[0], tex.shape[1]
        col = (cu_m * (w - 1)).astype(int)
        if flip_v:
            row = ((1.0 - cv_m) * (h - 1)).astype(int)
        else:
            row = (cv_m * (h - 1)).astype(int)
        base[mask] = tex[row, col]
        # decal/solid 的 cColor 是 tint（type 3/4），不是 cDiffuse。
        if 0 <= mat_id < len(c_tints):
            base[mask] *= np.asarray(c_tints[mat_id], dtype=np.float64)
        # lumi 族：shader 是 `sat(D*L) + E*c1`，c1≈cLum（T=1；cDiffuse*G 未知省略）。
        # cLum 在这族是 **texLumiMap 的线性系数**，不再加到 D 上；cDiffuse 不乘 D。
        is_lumi = (lumi_mats is not None and 0 <= mat_id < len(lumi_mats)
                   and bool(lumi_mats[mat_id]))
        if is_lumi:
            if (return_lum and lumis is not None and 0 <= mat_id < len(lumis)
                    and lumis[mat_id] is not None and 0 <= mat_id < len(c_lums)):
                ltex = lumis[mat_id]
                lh, lw = ltex.shape[0], ltex.shape[1]
                lcol = (cu_m * (lw - 1)).astype(int)
                if flip_v:
                    lrow = ((1.0 - cv_m) * (lh - 1)).astype(int)
                else:
                    lrow = (cv_m * (lh - 1)).astype(int)
                lum_add[mask] = (ltex[lrow, lcol, :3]
                                 * np.asarray(c_lums[mat_id], dtype=np.float64))
            sampled |= mask
            continue
        # k_diffusemasklumi（29）：与 28 同参数表但 shader 语义不同。这里只做
        # “D*shade + D*E*cLum” 的降级近似（D=0 仍黑），不宣称等于引擎。
        is_mask_lumi = (mask_lumi_mats is not None
                        and 0 <= mat_id < len(mask_lumi_mats)
                        and bool(mask_lumi_mats[mat_id]))
        if is_mask_lumi:
            if 0 <= mat_id < len(c_diffs):
                base[mask] *= np.asarray(c_diffs[mat_id], dtype=np.float64)
            if (return_lum and lumis is not None and 0 <= mat_id < len(lumis)
                    and lumis[mat_id] is not None and 0 <= mat_id < len(c_lums)):
                ltex = lumis[mat_id]
                lh, lw = ltex.shape[0], ltex.shape[1]
                lcol = (cu_m * (lw - 1)).astype(int)
                if flip_v:
                    lrow = ((1.0 - cv_m) * (lh - 1)).astype(int)
                else:
                    lrow = (cv_m * (lh - 1)).astype(int)
                lum_add[mask] = (base[mask] * ltex[lrow, lcol, :3]
                                 * np.asarray(c_lums[mat_id], dtype=np.float64))
            sampled |= mask
            continue
        # 2026-10-04 回退全局 cLum 乘贴图仍然有效；2026-10-07 的标签
        # 捕获进一步定位 cLum→shader c3，E45CD8 在贴图乘法前将 c3 加到光照项。
        # 作为可见预览，单独保存 diffuse×cLum，不让它进入 spec/env。
        if return_lum and 0 <= mat_id < len(c_lums):
            lum_add[mask] = base[mask] * np.asarray(c_lums[mat_id], dtype=np.float64)
        if 0 <= mat_id < len(c_diffs):
            base[mask] *= np.asarray(c_diffs[mat_id], dtype=np.float64)
        # ── spec / env 叠加项 ──────────────────────────────────────────
        # 【2026-10-12 修正】10-11 版注释引用的 shader 指令序有误（该序列不在实际实现里：
        # `mad r0,r2,r4,r0` 是 env 行不是 spec 行；`(c4·r3+c1)×env` 实为雾尾
        # `add r3,-r0,c1`，负号也丢了）。k_spec ps_2_0 出货变体 E45CD8 真实序列：
        #   add_pp r0.xyz, r0, c3        ; cLum 加性（2026-10-07 已验证）
        #   mul_pp r4.xyz, c0, r1        ; r4 = c0 × specRGB
        #   mul_pp r1.xyz, c4, r1        ; r1 = c4 × specRGB
        #   mul_pp r0.w, r1.w, v1.w      ; 强度 = specA × v1.w
        #   mul_sat_pp r1.xyz, r1, r0.w  ; spec 高光 ×sat(强度)
        #   mad_sat_pp r0.xyz, r0, r3, r1 ; sat(lit·lightmap + spec)  ← 真 spec 项
        #   mad_pp r0.xyz, r2, r4, r0    ; env×(c0·specRGB) + acc     ← 真 env 项
        #   add_pp r3, -r0, c1 ; mad_pp r0, r3, r1.x, r0 ; 雾尾（不是 env）
        # 本实现与 shader 的差异：
        #   [已验证]  cLuminosity 加性 → lum_add 单独返回。
        #   [近似]  spec 项 = 掩膜 × cSpecular × Lambert：形状与 shader 的
        #               sat(c4·specRGB·(specA×v1.w)) 同为「掩膜×常量×量」，但 shader
        #               强度源是 specA×v1.w（viewer 无 v1.w）且 shader 另有 lightmap 乘项
        #               （viewer 无该图）；已删旧实现无出处魔数 clip(0.55+0.45·b)²。
        #   [近似]  env 项 = cEnv × cubeSample：shader 实为 env×(c0·specRGB)（乘
        #               spec 贴图 RGB）。未恢复该因子：c0↔cEnv 映射未经 tier 数据表
        #               证实（ps_1_1 变体只用 c0/c2/c4 且为固定/雾常量，见 96c773c
        #               结论与 2be46d2 撤回记录），两种读法未定案前不加因子。
        #   [近似]  R 用标准反射向量；shader 用 nrm+dp3，方向一致未逐位核对。
        if (face_norm is not None and view_dir is not None
                and (specs is not None or envs is not None)):
            spec_tex = (specs[mat_id] if specs is not None
                        and 0 <= mat_id < len(specs) else None)
            env = (envs[mat_id] if envs is not None
                   and 0 <= mat_id < len(envs) else None)
            if spec_tex is not None or env is not None:
                fn = face_norm[mask]
                V = np.asarray(view_dir, dtype=np.float64)
                R = 2.0 * (fn @ V)[:, None] * fn - V
                add = np.zeros((mask.sum(), 3), dtype=np.float64)
                sp = None
                if spec_tex is not None:
                    sh, sw = spec_tex.shape[0], spec_tex.shape[1]
                    scol = (cu_m * (sw - 1)).astype(int)
                    if flip_v:
                        srow = ((1.0 - cv_m) * (sh - 1)).astype(int)
                    else:
                        srow = (cv_m * (sh - 1)).astype(int)
                    sp = spec_tex[srow, scol, :3]
                # env 反射：cEnv × 立方体采样（不乘 spec 掩膜）
                if env is not None and 0 <= mat_id < len(c_envs):
                    add += np.asarray(c_envs[mat_id], dtype=np.float64) * cube_sample(env, R)
                # spec 高光：掩膜 × cSpecular × Lambert 强度
                if sp is not None and 0 <= mat_id < len(c_specs) and bright is not None:
                    lambert = np.clip(bright[mask], 0.0, 1.0)
                    add += (np.asarray(c_specs[mat_id], dtype=np.float64) * sp
                            * lambert[:, None])
                base[mask] += add
        sampled |= mask
    base[~sampled] = (0.72, 0.72, 0.75)
    return (base, lum_add) if return_lum else base


def face_colors(model, *, mode, face_norm, tex_rgbs, flip_v,
                sel_bones=(), grp_by_mat=False, sel_groups=(), sel_mats=(),
                view_dir=None, approx_material=False):
    """逐三角面色计算（提取自 BmaViewer._base_colors，行为不变）。"""
    m = model
    bright = _light_bright(face_norm)

    if mode == "bone":
        if sel_bones:
            if len(sel_bones) == 1:
                b = next(iter(sel_bones))
                base = np.where(m.tri_inf[:, b][:, None],
                                np.array(HIGHLIGHT_COLOR), np.array(DIM_COLOR))
            else:
                # 多选：按「组/材质」统一着色；未选中的骨压暗。
                selmask = np.zeros(m.ntris, dtype=bool)
                for b in sel_bones:
                    selmask |= m.tri_inf[:, b]
                cidx = m.Tm if grp_by_mat else m.Tg
                pal = np.array(
                    [GROUP_COLORS[int(c) % len(GROUP_COLORS)] for c in cidx],
                    dtype=np.float64)
                base = np.tile(np.array(DIM_COLOR, dtype=np.float64), (m.ntris, 1))
                base[selmask] = pal[selmask]
            return np.clip(base * bright[:, None] + 0.10, 0, 1)
        base = np.tile(np.array(DIM_COLOR), (m.ntris, 1))
        return np.clip(base * bright[:, None] + 0.10, 0, 1)

    if mode == "group":
        if grp_by_mat and sel_mats:
            selmask = np.isin(m.Tm, np.array(sorted(sel_mats)))
            base_full = np.array(
                [GROUP_COLORS[int(i) % len(GROUP_COLORS)] for i in m.Tm],
                dtype=np.float64)
        elif sel_groups:
            selmask = np.isin(m.Tg, np.array(sorted(sel_groups)))
            base_full = np.array(
                [GROUP_COLORS[int(g) % len(GROUP_COLORS)] for g in m.Tg],
                dtype=np.float64)
        else:
            selmask = None
        if selmask is not None:
            base = np.where(selmask[:, None], base_full, np.array(DIM_COLOR))
            return np.clip(base * (0.8 + 0.2 * bright[:, None]) + 0.04, 0, 1)
        base = np.array([GROUP_COLORS[int(g) % len(GROUP_COLORS)]
                         for g in m.Tg], dtype=np.float64)
        return np.clip(base * (0.8 + 0.2 * bright[:, None]), 0, 1)

    if mode == "texture":
        texes = tex_rgbs if tex_rgbs is not None else [m.tex_rgb]
        if any(t is not None for t in texes):
            base, lum_add = texture_colors(m, tex_rgbs, flip_v,
                                           face_norm=face_norm, view_dir=view_dir,
                                           return_lum=True, approx_material=approx_material)
            direct = 0.55 + 0.45 * bright[:, None]
            return np.clip(base * np.clip(direct, 0.0, 1.0) + lum_add, 0, 1)

    base = np.tile(np.array((0.72, 0.72, 0.75)), (m.ntris, 1))
    return np.clip(base * (0.45 + 0.55 * bright[:, None]), 0, 1)


def tri_texture_alpha(model, flip_v=False, alpha_ref=ALPHA_REF_DEFAULT, alphas=None):
    """逐三角贴图 alpha 近似（matplotlib painter 路径用）。

    ``Poly3DCollection`` 只能逐面着色，没有逐像素裁切能力：这里在三角
    centroid + 3 个顶点共 4 个 UV 点采样 ``Model.tex_rgbas``，返回 (ntris,) 的
    alpha（0-1）。**4 点全部 <= alpha_ref 的三角返回 0.0**（整体消失，等价于
    全透明卡片），其余取 4 点均值（半透明叶卡会显示成半透明面，不是逐像素裁切）。
    无 RGBA 贴图（缺图 / 纯不透明贴图）时返回全 1.0 = 旧行为。
    """
    m = model
    alphas = getattr(m, "tex_rgbas", None) if alphas is None else alphas
    out = np.ones(m.ntris, dtype=np.float64)
    if not alphas or not any(a is not None for a in alphas):
        return out
    tri_uv = np.asarray(m.UV, dtype=np.float64)[np.asarray(m.T, dtype=np.intp)]
    b = np.array([[1 / 3.0, 1 / 3.0, 1 / 3.0],
                  [1.0, 0.0, 0.0],
                  [0.0, 1.0, 0.0],
                  [0.0, 0.0, 1.0]], dtype=np.float64)             # (4,3)
    u = np.clip(tri_uv[:, :, 0] @ b.T % 1.0, 0.0, 0.999999)        # (ntris,4)
    v = np.clip(tri_uv[:, :, 1] @ b.T % 1.0, 0.0, 0.999999)
    if flip_v:
        v = np.mod(1.0 - v, 1.0)
    ids = np.asarray(m.Tm, dtype=np.intp)
    for mat_id in np.unique(ids):
        if not (0 <= mat_id < len(alphas)):
            continue
        tex = alphas[mat_id]
        if tex is None:
            continue
        mask = ids == mat_id
        h, w = tex.shape[0], tex.shape[1]
        col = np.minimum((u[mask] * w).astype(np.intp), w - 1)
        row = np.minimum((v[mask] * h).astype(np.intp), h - 1)
        a = np.asarray(tex)[row, col, 3]
        out[mask] = np.where(a.max(axis=1) <= alpha_ref, 0.0, a.mean(axis=1))
    return out


def _software_rasterize(screen_xy, depth, triangles, facecolors, width, height,
                        uv=None, material_ids=None, textures=None,
                        texture_shade=None, flip_v=False, cull=True,
                        two_sided=None, nrm=None, view_dir=None,
                        spec_texes=None, env_faces=None,
                        mat_cdiff=None, mat_cspec=None, mat_cenv=None,
                        mat_clum=None, texture_alphas=None, alpha_test=True,
                        alpha_ref=ALPHA_REF_DEFAULT,
                        lumi_texes=None, mat_is_lumi=None,
                        mat_is_mask_lumi=None, mat_tint=None,
                        grid_segments=None, grid_colors=None,
                        ground_cells=None, ground_cell_colors=None):
    """Rasterize front faces with a per-pixel z-buffer (origin at bottom-left).

    ``screen_xy`` is already in raster pixels.  ``two_sided`` (optional, one bool
    per triangle) selects per-material culling: ``True`` faces are double-sided
    (shader ``k_specularenvspecmask``, D3DCULL_NONE) and kept either way, ``False``
    (``k_diffuse`` / ``k_diffuselumi``) keep the engine front ``dets > 0``.  Without
    it the legacy global ``cull`` is used.  The helper is deliberately independent
    of Tk/Matplotlib artists so its culling, depth and UV contracts are testable.

    ``texture_alphas`` + ``alpha_test``：逐像素取贴图 alpha，
    ``alpha > alpha_ref`` 才写 z-buffer 与颜色（引擎 ALPHAFUNC=GREATER +
    ALPHAREF）；``alpha_test=False`` 回到 2026-10-20 之前的"忽略 alpha"行为。

    ``lumi_texes`` + ``mat_is_lumi``：`k_diffuselumi` 族按
    ``C = sat(D*shade) + E*cLum.rgb`` 逐像素叠加；对这族 **不** 乘 cDiffuse、
    也 **不** 把 cLum 加到 D 上（cLum 在本族是 E 的线性系数）。
    ``mat_is_mask_lumi`` 是 `k_diffusemasklumi` 的降级近似：
    ``D*cDiff*shade + D*cDiff*E*cLum``。``mat_tint`` 是 decal/solid 的 cColor。

    ``grid_segments`` + ``grid_colors``：地面网格线先写入
    RGBA + z-buffer，模型三角形随后按正常深度测试覆盖；``grid_segments`` 为
    屏幕坐标 (n,2,3)（含深度），``grid_colors`` 为 (n,4) RGBA float。
    ``ground_cells`` + ``ground_cell_colors`` 是棋盘格填色（屏幕四边形，不写
    z-buffer），先于网格线和模型绘制，保证模型始终在填色之上。
    """
    width, height = int(width), int(height)
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    zbuf = np.full((height, width), np.inf, dtype=np.float64)
    face_id = np.full((height, width), -1, dtype=np.int64)
    if ground_cells is not None and len(ground_cells):
        draw_ground_cells(rgba, ground_cells, ground_cell_colors)
    if grid_segments is not None and len(grid_segments):
        draw_grid_lines(rgba, zbuf, grid_segments, grid_colors)
    tri = np.asarray(triangles, dtype=np.intp)
    xy = np.asarray(screen_xy, dtype=np.float64)[tri]
    z = np.asarray(depth, dtype=np.float64)[tri]
    e1, e2 = xy[:, 1] - xy[:, 0], xy[:, 2] - xy[:, 0]
    dets = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    valid = np.isfinite(xy).all(axis=(1, 2)) & np.isfinite(z).all(axis=1)
    # 剔除退化（零面积）三角形。正面判定：
    #  - cull=False（双面）→ 两个绕向都保留；
    #  - 有 per-tri two_sided → 双面材质两边都画，单面材质保留引擎正面 dets>0；
    #  - 否则沿用全局 cull 的旧约定 dets<0。
    nondeg = valid & (np.abs(dets) > 1e-12)
    if not cull:
        front = nondeg
    elif two_sided is not None:
        ts = np.asarray(two_sided, dtype=bool)
        front = nondeg & (ts | (dets > 0))
    else:
        front = nondeg & (dets < -1e-12)

    texes = textures or []
    mids = (np.asarray(material_ids, dtype=np.intp) if material_ids is not None
            else np.zeros(len(tri), dtype=np.intp))
    shades = (np.asarray(texture_shade, dtype=np.float64) if texture_shade is not None
              else np.ones(len(tri), dtype=np.float64))
    tri_uv = np.asarray(uv, dtype=np.float64)[tri] if uv is not None else None
    flat = np.clip(np.asarray(facecolors, dtype=np.float64), 0.0, 1.0)

    for ti in np.flatnonzero(front):
        xs, ys = xy[ti, :, 0], xy[ti, :, 1]
        minx = max(int(np.floor(xs.min())), 0)
        maxx = min(int(np.ceil(xs.max())), width - 1)
        miny = max(int(np.floor(ys.min())), 0)
        maxy = min(int(np.ceil(ys.max())), height - 1)
        if minx > maxx or miny > maxy:
            continue
        gx, gy = np.meshgrid(np.arange(minx, maxx + 1) + 0.5,
                             np.arange(miny, maxy + 1) + 0.5)
        x0, y0 = xs[0], ys[0]
        inv_det = 1.0 / dets[ti]
        w1 = ((gx - x0) * (ys[2] - y0) - (gy - y0) * (xs[2] - x0)) * inv_det
        w2 = ((xs[1] - x0) * (gy - y0) - (ys[1] - y0) * (gx - x0)) * inv_det
        w0 = 1.0 - w1 - w2
        inside = (w0 >= -1e-9) & (w1 >= -1e-9) & (w2 >= -1e-9)
        zp = w0 * z[ti, 0] + w1 * z[ti, 1] + w2 * z[ti, 2]
        sub_z = zbuf[miny:maxy + 1, minx:maxx + 1]
        update = inside & (zp < sub_z)
        if not update.any():
            continue

        rgb = np.empty((*gx.shape, 3), dtype=np.float64)
        mid = int(mids[ti])
        tex = texes[mid] if 0 <= mid < len(texes) else None
        if tex is not None and tri_uv is not None:
            uvp = (w0[..., None] * tri_uv[ti, 0]
                   + w1[..., None] * tri_uv[ti, 1]
                   + w2[..., None] * tri_uv[ti, 2])
            uu = np.mod(uvp[..., 0], 1.0)
            vv = np.mod(uvp[..., 1], 1.0)
            if flip_v:
                vv = np.mod(1.0 - vv, 1.0)
            th, tw = tex.shape[:2]
            tx = np.minimum((uu * tw).astype(np.intp), tw - 1)
            ty = np.minimum((vv * th).astype(np.intp), th - 1)
            tex_rgb = np.asarray(tex)[ty, tx, :3]
            # 贴图 alpha 裁切：整像素丢弃，先于 z-buffer 写入。
            if alpha_test and texture_alphas:
                at = texture_alphas[mid] if 0 <= mid < len(texture_alphas) else None
                if at is not None:
                    ath, atw = at.shape[0], at.shape[1]
                    ax = np.minimum((uu * atw).astype(np.intp), atw - 1)
                    ay = np.minimum((vv * ath).astype(np.intp), ath - 1)
                    keep = np.asarray(at)[ay, ax, 3] > alpha_ref
                    update = update & keep
                    if not update.any():
                        continue
            diff_rgb = tex_rgb
            if mat_tint is not None and 0 <= mid < len(mat_tint):
                diff_rgb = diff_rgb * np.asarray(mat_tint[mid])
            shade = shades[ti]
            is_lumi = (mat_is_lumi is not None and 0 <= mid < len(mat_is_lumi)
                       and bool(mat_is_lumi[mid]))
            is_mask_lumi = (mat_is_mask_lumi is not None
                            and 0 <= mid < len(mat_is_mask_lumi)
                            and bool(mat_is_mask_lumi[mid]))
            lum_t = (lumi_texes[mid] if lumi_texes is not None
                     and 0 <= mid < len(lumi_texes) else None)
            if is_lumi:
                # lumi 族 C = sat(D*shade) + E*cLum；cDiffuse 只进 c1（G 未知，省略），
                # cLum 不是 D 的加项。
                rgb[:] = tex_rgb * shade
                if (lum_t is not None and mat_clum is not None
                        and 0 <= mid < len(mat_clum)):
                    lh, lw = lum_t.shape[0], lum_t.shape[1]
                    lx = np.minimum((uu * lw).astype(np.intp), lw - 1)
                    ly = np.minimum((vv * lh).astype(np.intp), lh - 1)
                    rgb[:] += (np.asarray(lum_t)[ly, lx, :3]
                               * np.asarray(mat_clum[mid]))
            elif is_mask_lumi:
                # 降级近似：D*cDiff*shade + D*cDiff*E*cLum
                if mat_cdiff is not None and 0 <= mid < len(mat_cdiff):
                    diff_rgb = diff_rgb * np.asarray(mat_cdiff[mid])
                rgb[:] = diff_rgb * shade
                if (lum_t is not None and mat_clum is not None
                        and 0 <= mid < len(mat_clum)):
                    lh, lw = lum_t.shape[0], lum_t.shape[1]
                    lx = np.minimum((uu * lw).astype(np.intp), lw - 1)
                    ly = np.minimum((vv * lh).astype(np.intp), lh - 1)
                    rgb[:] += (diff_rgb * np.asarray(lum_t)[ly, lx, :3]
                               * np.asarray(mat_clum[mid]))
            else:
                if mat_cdiff is not None and 0 <= mid < len(mat_cdiff):
                    diff_rgb = diff_rgb * np.asarray(mat_cdiff[mid])
                rgb[:] = diff_rgb * shade
                # shader c3 = cLum：先加到光照项，再被采样颜色调制；不是 spec 系数。
                if mat_clum is not None and 0 <= mid < len(mat_clum):
                    rgb[:] += tex_rgb * np.asarray(mat_clum[mid])
            # Phase B：spec/env（shader 近似；反射公式 oT2=2(N·V)N−V）
            if (view_dir is not None and nrm is not None
                    and (spec_texes is not None or env_faces is not None)):
                tri_nrm = np.asarray(nrm)[tri[ti]]          # (3,3) 显示空间
                wn = (w0[..., None] * tri_nrm[0]
                      + w1[..., None] * tri_nrm[1]
                      + w2[..., None] * tri_nrm[2])
                nl = np.linalg.norm(wn, axis=-1, keepdims=True)
                wn = wn / np.maximum(nl, 1e-12)
                V = np.asarray(view_dir, dtype=np.float64)
                R = 2.0 * (wn @ V)[..., None] * wn - V
                spec_t = (spec_texes[mid] if spec_texes is not None
                          and 0 <= mid < len(spec_texes) else None)
                env_f = (env_faces[mid] if env_faces is not None
                         and 0 <= mid < len(env_faces) else None)
                # spec/env 与 texture_colors 同公式（2026-10-12 统一两条渲染
                # 路径：此前 raster 停留在旧公式 env×sp、spec×sp×sa×clip(shade)²、
                # 无 spec 贴图时伪造 sp=1/sa=1——切“游戏光栅”开关会得到两种结果）
                sp = None
                if spec_t is not None:
                    sth, stw = spec_t.shape[0], spec_t.shape[1]
                    tpx = np.minimum((uu * stw).astype(np.intp), stw - 1)
                    tpy = np.minimum((vv * sth).astype(np.intp), sth - 1)
                    sp = spec_t[tpy, tpx, :3]
                if env_f is not None and mat_cenv is not None and 0 <= mid < len(mat_cenv):
                    rgb[:] += np.asarray(mat_cenv[mid]) * cube_sample(env_f, R)
                if sp is not None and mat_cspec is not None and 0 <= mid < len(mat_cspec):
                    rgb[:] += (np.asarray(mat_cspec[mid]) * sp
                               * min(max(float(shade), 0.0), 1.0))
        else:
            rgb[:] = flat[ti]
        sub_z[update] = zp[update]
        sub_rgba = rgba[miny:maxy + 1, minx:maxx + 1]
        sub_rgba[update, :3] = np.clip(rgb[update] * 255.0, 0, 255).astype(np.uint8)
        sub_rgba[update, 3] = 255
        face_id[miny:maxy + 1, minx:maxx + 1][update] = ti
    return rgba, face_id, front


def _two_sided_tri(model):
    """Per-triangle two-sidedness from the material shaders (or None).

    ``Model.two_sided`` is indexed by ``mat_id``; faces use ``Model.Tm``.
    Returns ``None`` when the BMA exposes no shader info (legacy behaviour).
    """
    ts = getattr(model, "two_sided", None)
    if ts is None or len(ts) == 0:
        return None
    tm = np.asarray(model.Tm, dtype=np.intp)
    ts = np.asarray(ts, dtype=bool)
    return ts[np.clip(tm, 0, len(ts) - 1)]


def render_view_rgba(model, view, *, size=PNG_CELL_DEFAULT, zoom=1.0,
                     mode="texture", flip_v=False, cull=True, show_skel=False,
                     sel_bones=(), bg=BG_DARK, V=None, NRM=None, joints=None,
                     dpi=100.0, approx_material=False, alpha_test=True,
                     show_grid=False):
    """渲染单视角为 (size,size,4) uint8 图像（软件游戏光栅，无 Tk 依赖）。

    与 BmaViewer 屏幕路径同语义：``zoom`` 为 的半径因子（1.0 = 适配；
    外部若持有百分比请先 ``zoom_from_percent``）。返回图像行序为上=图像顶（
    ``buffer_rgba`` 约定），与常规 PNG 一致。``alpha_test`` 见贴图 alpha 裁切一节。
    ``show_grid`` 见上文（默认 False：不改变既有调用者的输出）。
    """
    perm, elev, azim = _VIEW_CAMERA[view]
    if V is None:
        V = model.V
    if joints is None:
        joints = model.joints
    if NRM is None:
        NRM = model.NRM
    D = disp_coords(V, perm)
    jd = disp_coords(joints, perm)
    face_norm = _face_normals_from_D(model, D)
    fn = stored_normals(model, perm, NRM) if mode == "normal" else face_norm
    texes = getattr(model, "tex_rgbs", None)
    if texes is None:
        texes = [model.tex_rgb]
    use_texture = mode == "texture" and any(t is not None for t in texes)
    shade = None
    if use_texture:
        light = np.array([0.45, 0.55, 0.85], dtype=np.float64)
        light /= np.linalg.norm(light)
        bright = np.clip(face_norm @ light, 0.18, 1.0)
        direct_shade = 0.55 + 0.45 * bright
        shade = direct_shade

    size = int(size)
    fig = Figure(figsize=(size / dpi, size / dpi), dpi=dpi)
    fig.patch.set_facecolor(bg)
    ax = fig.add_subplot(111, projection="3d")
    ax.set_proj_type("ortho")
    ax.axis("off")
    ax.set_facecolor(bg)
    ax.set_position([0, 0, 1, 1])
    ax.view_init(elev=elev, azim=azim)
    c = (D.min(axis=0) + D.max(axis=0)) / 2.0
    ext = float(np.ptp(D, axis=0).max()) or 1.0
    r = ext * 0.55 * zoom
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    try:
        ax.set_box_aspect((1, 1, 1))
    except Exception:
        pass

    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    screen, z, bbox = project_screen(ax, D)
    width = max(1, int(round(bbox.width)))
    height = max(1, int(round(bbox.height)))

    grid_segments = grid_colors = None
    ground_cells = ground_cell_colors = None
    if show_grid:
        gcells, gcolors = ground_grid_cells(model.V, perm)
        if len(gcells):
            ground_cells = project_screen(ax, gcells)[0]
            ground_cell_colors = gcolors
        gsegs, kinds = ground_grid_segments(model.V, perm)
        if len(gsegs):
            gscreen, gdepth, _ = project_screen(ax, gsegs)
            grid_segments = np.concatenate([gscreen, gdepth[..., None]], axis=2)
            grid_colors = ground_grid_colors(kinds)

    # 相机视线（显示坐标，指向相机）与逐顶点法线（显示坐标）——Phase B spec/env
    vdir = _view_dir_from_proj(ax.get_proj(), c)
    _ax_idx = np.array([0, 2, 1])[np.asarray(perm)]
    _inv = sum(_ax_idx[i] > _ax_idx[j] for i in range(3) for j in range(i + 1, 3))
    _hd = -1.0 if _inv % 2 else 1.0
    nrm_disp = NRM[:, _ax_idx] * _hd
    colors = face_colors(model, mode=mode, face_norm=fn,
                         tex_rgbs=getattr(model, "tex_rgbs", None),
                         flip_v=flip_v, sel_bones=sel_bones,
                         view_dir=vdir, approx_material=approx_material)
    rgba, _, _ = _software_rasterize(
        screen, z, model.T, colors, width, height,
        uv=model.UV if use_texture else None,
        material_ids=model.Tm, textures=texes if use_texture else None,
        texture_shade=shade, flip_v=flip_v, cull=cull,
        two_sided=_two_sided_tri(model),
        nrm=nrm_disp if use_texture else None, view_dir=vdir,
        spec_texes=getattr(model, "tex_spec_rgbs", None) if use_texture and approx_material else None,
        env_faces=getattr(model, "tex_envs", None) if use_texture and approx_material else None,
        mat_cdiff=getattr(model, "c_diffs", None) if approx_material else None,
        mat_cspec=getattr(model, "c_specs", None) if approx_material else None,
        mat_cenv=getattr(model, "c_envs", None) if approx_material else None,
        mat_clum=getattr(model, "c_lums", None) if approx_material else None,
        texture_alphas=getattr(model, "tex_rgbas", None),
        alpha_test=alpha_test,
        lumi_texes=getattr(model, "tex_lumi_rgbs", None) if use_texture and approx_material else None,
        mat_is_lumi=getattr(model, "lumi_mats", None) if use_texture and approx_material else None,
        mat_is_mask_lumi=getattr(model, "mask_lumi_mats", None) if use_texture and approx_material else None,
        mat_tint=getattr(model, "c_tints", None) if use_texture and approx_material else None,
        grid_segments=grid_segments, grid_colors=grid_colors,
        ground_cells=ground_cells, ground_cell_colors=ground_cell_colors)

    img = AxesImage(ax, extent=(0, 1, 0, 1), origin="lower",
                    transform=ax.transAxes, interpolation="nearest", zorder=-10)
    img.set_data(rgba)
    ax.add_artist(img)
    if show_skel:
        valid = (model.parents >= 0) & (model.parents < model.nbone)
        idx = np.arange(model.nbone)
        pairs = np.stack([model.parents[valid], idx[valid]], axis=1).astype(np.intp)
        ax.add_collection3d(
            Line3DCollection(jd[pairs], colors=SKELETON_COLOR, linewidths=1.0))
    canvas.draw()
    buf = np.asarray(canvas.buffer_rgba())
    if buf.shape[0] != size or buf.shape[1] != size:
        out = np.zeros((size, size, 4), dtype=np.uint8)
        out[:buf.shape[0], :buf.shape[1]] = buf
        return out
    return np.array(buf)


def render_montage(model, out_png, *, views=("front", "side", "top", "iso"),
                   cell=PNG_CELL_DEFAULT, zoom=1.0, mode="texture",
                   flip_v=False, cull=True, show_skel=False, sel_bones=(),
                   bg=BG_DARK, labels=True, V=None, NRM=None, joints=None,
                   approx_material=False, alpha_test=True, show_grid=False):
    """渲染 2×2 多视角拼图 PNG（每格 cell²），返回 (width, height)。

    ``V``/``NRM``/``joints`` 为可选位姿（BSA 当前帧）；默认用 model 的 bind 位姿。
    ``show_grid`` 见上文（默认 False）。
    """
    views = tuple(views)
    n = len(views)
    cols = 2 if n > 1 else 1
    rows = (n + cols - 1) // cols
    cell = int(cell)
    tiles = [render_view_rgba(model, v, size=cell, zoom=zoom, mode=mode,
                              flip_v=flip_v, cull=cull, show_skel=show_skel,
                              sel_bones=sel_bones, bg=bg,
                              V=V, NRM=NRM, joints=joints,
                              approx_material=approx_material,
                              alpha_test=alpha_test, show_grid=show_grid)
             for v in views]
    height, width = rows * cell, cols * cell
    canvas_arr = np.zeros((height, width, 4), dtype=np.uint8)
    canvas_arr[:] = np.array(
        [int(bg[0] * 255), int(bg[1] * 255), int(bg[2] * 255), 255],
        dtype=np.uint8)
    for i, tile in enumerate(tiles):
        rr, cc = divmod(i, cols)
        canvas_arr[rr * cell:(rr + 1) * cell, cc * cell:(cc + 1) * cell] = tile

    out = Figure(figsize=(width / 100.0, height / 100.0), dpi=100)
    out.patch.set_facecolor(bg)
    oax = out.add_subplot(111)
    oax.axis("off")
    oax.set_position([0, 0, 1, 1])
    oax.imshow(canvas_arr, origin="upper", interpolation="nearest", aspect="auto")
    if labels:
        lum = (bg[0] + bg[1] + bg[2]) / 3.0
        tcol = "#202020" if lum > 0.5 else "#ffffff"
        for i, v in enumerate(views):
            rr, cc = divmod(i, cols)
            oax.text(cc * cell + 8, rr * cell + 8, v,
                     color=tcol, fontsize=11, va="top", ha="left")
    FigureCanvasAgg(out)
    out.savefig(out_png, dpi=100)
    return width, height


class BmaViewer:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(L("title"))
        apply_font(root)

        self.model: Model | None = None
        self._sel_bone = -1
        self._sel_groups = set()
        self._sel_mats = set()
        self._grp_by_mat = tk.BooleanVar(value=False)
        self._zoom = 1.0
        self._perm = np.array([0, 1, 2])
        self._mode = tk.StringVar(value="texture")
        self._show_skel = tk.BooleanVar(value=True)
        self._flip_v = tk.BooleanVar(value=False)
        self._wire = tk.BooleanVar(value=False)
        self._game_cull = tk.BooleanVar(value=True)
        self._no_cull = tk.BooleanVar(value=False)
        # 贴图 alpha 裁切（引擎 ALPHATESTENABLE 恒开 + ALPHAREF=alpharef），
        # 默认开；关闭 = 2026-10-20 之前"忽略 alpha"的显示。
        self._alpha_test = tk.BooleanVar(value=True)
        self._bg_mode = tk.StringVar(value="mid")   # 深/中/浅三档，默认中灰
        self._show_grid = tk.BooleanVar(value=True)  # 地面网格，GUI 默认开
        self._approx_mat = tk.BooleanVar(value=False)
        self._slot_mode = tk.BooleanVar(value=False)
        self._slot_sel = -1                       # currently edited slot index
        self._slot_records = [None] * 9           # pending edits, flushed on save
        self._slot_dirty = False
        self._search = tk.StringVar()

        # 二期：BSA 动画播放状态
        self._anim_fi = 0
        self._playing = False
        self._anim_timer = None
        self._anim_bounds_game = None      # 全帧并集盒 (lo,hi)，播放时镜头不动
        self._cur_V = None
        self._cur_joints = None
        self._cur_NRM = None
        self._suppress_slider = False
        self._sel_bones = set()
        self._tri_idx = None
        self._skel_pairs = None
        self._cached_facecolors = None
        self._cached_edgecolors = None
        self._mats = None
        self._mat_path = None
        # 面板状态行本地化重放表：(StringVar, 零参 text 工厂)。
        # 语言切换时按工厂重放，避免面板状态行残留旧语言文案。
        self._status_texts = []

        self._build_ui()
        lang.on_change(lambda code: self._apply_language())
        self._apply_language()

        self._init_plot()

    # ── UI ─────────────────────────────────────────────────────────

    def _build_ui(self):
        # ── 两行工具栏────────────────────────────────────
        # en/ru 文案比 zh 长 30-60%，单行工具栏在 ru 下 1475px 超出 1420 窗口，
        # 右端语言下拉被裁。拆两行：行1 = 打开 + 两个互斥开关（左对齐，右端留空，
        # 任何语言都碰不到窗口右缘）；行2 = 状态行（fill=x/expand）+ 右端语言
        # （行2 有 ~700px 余量，语言下拉永不被裁）。
        top = ttk.Frame(self.root, padding=(4, 4, 4, 0))
        top.pack(fill="x")
        self.btn_open = ttk.Button(top, text=L("btn_open"), command=self._open)
        self.btn_open.pack(side="left", padx=(0, 6))
        self.btn_open_bsa = ttk.Button(top, text=L("btn_open_bsa"), command=self._open_bsa)
        self.btn_open_bsa.pack(side="left", padx=(0, 6))
        self.chk_approx_material = ttk.Checkbutton(
            top, text=L("chk_approx_material"), variable=self._approx_mat,
            command=self._on_approx_material_toggle)
        self.chk_approx_material.pack(side="left", padx=(4, 8))
        # Slot editor uses the SAME panel slot as the material editor and is mutually
        # exclusive with it, so the window never grows a second stacked panel.
        self.chk_slot = ttk.Checkbutton(
            top, text=L("chk_slot_mode"), variable=self._slot_mode,
            command=self._on_slot_mode_toggle)
        self.chk_slot.pack(side="left", padx=(4, 8))
        # 地面网格 + 三档背景。放顶层工具栏（行1 左对齐、余量充足），
        # 不占右侧面板行高——右面板在 900px 窗口里已接近满载。
        self.chk_grid = ttk.Checkbutton(top, text=L("chk_grid"),
                                        variable=self._show_grid,
                                        command=self._on_grid_toggle)
        self.chk_grid.pack(side="left", padx=(4, 8))
        self.lbl_bg = ttk.Label(top, text=L("lbl_bg"))
        self.lbl_bg.pack(side="left", padx=(4, 2))
        self.bg_combo = ttk.Combobox(top, state="readonly", width=7,
                                     values=self._bg_values())
        self.bg_combo.current(BG_LEVELS.index(self._bg_mode.get()))
        self.bg_combo.bind("<<ComboboxSelected>>", self._on_bg_selected)
        self.bg_combo.pack(side="left")
        top2 = ttk.Frame(self.root, padding=(4, 0, 4, 4))
        top2.pack(fill="x")
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(top2, textvariable=self.status_var, foreground="steel blue").pack(
            side="left", padx=4, fill="x", expand=True)
        self.lang_combo = ttk.Combobox(top2, state="readonly", width=9)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)
        self.lang_combo.pack(side="right", padx=(4, 0))
        self.lbl_lang = ttk.Label(top2, text=L("lang_label"))
        self.lbl_lang.pack(side="right", padx=(4, 0))

        self._build_playback_bar()
        main = ttk.Panedwindow(self.root, orient="horizontal")
        main.pack(fill="both", expand=True)

        # 左：3D 视图
        self.view_frame = ttk.Frame(main)
        main.add(self.view_frame, weight=3)

        # 右：控制 + 骨树
        side = ttk.Frame(main, padding=(6, 4))
        main.add(side, weight=1)

        row = 0
        self.lbl_mode = ttk.Label(side, text=L("lbl_mode"))
        self.lbl_mode.grid(row=row, column=0, sticky="w", pady=(0, 2))
        row += 1
        # 着色单选拆 3+2 两行（ru 五个一行 629px，撑宽右侧面板）
        self._mode_radios = []
        for keys in (("texture", "gray", "group"), ("bone", "normal")):
            mode_frame = ttk.Frame(side)
            mode_frame.grid(row=row, column=0, sticky="w")
            for key in keys:
                rb = ttk.Radiobutton(mode_frame, text=L("mode_" + key), value=key,
                                     variable=self._mode, command=self._redraw)
                rb.pack(side="left", padx=(0, 8))
                self._mode_radios.append((key, rb))
            row += 1
        # 六个复选框拆 3+3 两行（ru 一行 683px）
        ctrl1 = ttk.Frame(side)
        ctrl1.grid(row=row, column=0, sticky="w", pady=(4, 2))
        self.chk_skel = ttk.Checkbutton(ctrl1, text=L("chk_skeleton"),
                                        variable=self._show_skel, command=self._redraw)
        self.chk_skel.pack(side="left", padx=(0, 12))
        self.chk_flip = ttk.Checkbutton(ctrl1, text=L("chk_flipv"),
                                        variable=self._flip_v, command=self._redraw)
        self.chk_flip.pack(side="left", padx=(0, 12))
        self.chk_wire = ttk.Checkbutton(ctrl1, text=L("chk_wire"),
                                        variable=self._wire, command=self._redraw)
        self.chk_wire.pack(side="left", padx=(0, 12))
        row += 1
        ctrl1b = ttk.Frame(side)
        ctrl1b.grid(row=row, column=0, sticky="w", pady=(0, 2))
        self.chk_cull = ttk.Checkbutton(ctrl1b, text=L("chk_game_cull"),
                                        variable=self._game_cull,
                                        command=self._redraw)
        self.chk_cull.pack(side="left", padx=(0, 12))
        self.chk_no_cull = ttk.Checkbutton(ctrl1b, text=L("chk_no_cull"),
                                           variable=self._no_cull,
                                           command=self._redraw)
        self.chk_no_cull.pack(side="left", padx=(0, 12))
        self.chk_alpha_test = ttk.Checkbutton(ctrl1b, text=L("chk_alpha_test"),
                                              variable=self._alpha_test,
                                              command=self._redraw)
        self.chk_alpha_test.pack(side="left", padx=(0, 12))
        row += 1
        view_row = ttk.Frame(side)
        view_row.grid(row=row, column=0, sticky="w", pady=(2, 4))
        self.lbl_view = ttk.Label(view_row, text=L("lbl_view"))
        self.lbl_view.pack(side="left", padx=(0, 4))
        self._view_buttons = []
        for key in ("front", "side", "top", "iso"):
            btn = ttk.Button(view_row, text=L("view_" + key), width=3,
                             command=lambda k=key: self._set_view(k))
            btn.pack(side="left", padx=2)
            self._view_buttons.append((key, btn))
        row += 1
        zoom_row = ttk.Frame(side)
        zoom_row.grid(row=row, column=0, sticky="w", pady=(0, 4))
        self.lbl_zoom = ttk.Label(zoom_row, text=L("lbl_zoom"))
        self.lbl_zoom.pack(side="left", padx=(0, 4))
        self._zoom_combo = ttk.Combobox(
            zoom_row, state="readonly", width=6,
            values=[f"{p}%" for p in ZOOM_PRESETS])
        self._zoom_combo.set("100%")
        self._zoom_combo.bind("<<ComboboxSelected>>", self._on_zoom_selected)
        self._zoom_combo.pack(side="left", padx=(0, 4))
        self.btn_fit = ttk.Button(zoom_row, text=L("zoom_fit"), width=6,
                                  command=self._fit_view)
        self.btn_fit.pack(side="left", padx=(0, 10))
        self.btn_png_view = ttk.Button(zoom_row, text=L("btn_png_view"),
                                       command=self._save_current_png)
        self.btn_png_view.pack(side="left", padx=(0, 4))
        self.btn_png_montage = ttk.Button(zoom_row, text=L("btn_png_montage"),
                                          command=self._export_montage_png)
        self.btn_png_montage.pack(side="left")
        row += 1
        filt_row = ttk.Frame(side)
        filt_row.grid(row=row, column=0, sticky="we", pady=(2, 4))
        self.lbl_search = ttk.Label(filt_row, text=L("lbl_search"))
        self.lbl_search.pack(side="left")
        self.entry = ttk.Entry(filt_row, textvariable=self._search)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<KeyRelease>", lambda e: self._populate_tree())
        row += 1
        grp_head = ttk.Frame(side)
        grp_head.grid(row=row, column=0, sticky="we", pady=(2, 2))
        self.lbl_groups = ttk.Label(grp_head, text=L("lbl_groups"))
        self.lbl_groups.pack(side="left")
        self.rb_grp = ttk.Radiobutton(grp_head, text=L("grp_by_group"), value=False,
                                      variable=self._grp_by_mat,
                                      command=self._on_grp_by_mat)
        self.rb_grp.pack(side="left", padx=(6, 2))
        self.rb_mat = ttk.Radiobutton(grp_head, text=L("grp_by_mat"), value=True,
                                      variable=self._grp_by_mat,
                                      command=self._on_grp_by_mat)
        self.rb_mat.pack(side="left", padx=(2, 8))
        self.btn_export_grp = ttk.Button(grp_head, text=L("btn_export_json"),
                                         command=self._export_group, width=12)
        self.btn_export_grp.pack(side="right")
        row += 1
        grp_frame = ttk.Frame(side)
        grp_frame.grid(row=row, column=0, sticky="nsew")
        self._grp_head = grp_head                 # slot 模式下整块屏蔽
        self._grp_frame = grp_frame
        grp_frame.columnconfigure(0, weight=1)
        self.grp_tree = ttk.Treeview(
            grp_frame, columns=("g", "tri", "tex", "shader"),
            show="headings", height=6, selectmode="extended")
        self.grp_tree.heading("g", text=L("col_grp"))
        self.grp_tree.heading("tri", text=L("col_tri"))
        self.grp_tree.heading("tex", text=L("col_tex"))
        self.grp_tree.heading("shader", text=L("col_shader"))
        self.grp_tree.column("g", width=58, anchor="w")
        self.grp_tree.column("tri", width=46, anchor="e")
        self.grp_tree.column("tex", width=155, anchor="w")
        self.grp_tree.column("shader", width=155, anchor="w")
        self.grp_tree.grid(row=0, column=0, sticky="nsew")
        sb2 = ttk.Scrollbar(grp_frame, orient="vertical", command=self.grp_tree.yview)
        sb2.grid(row=0, column=1, sticky="ns")
        self.grp_tree.configure(yscrollcommand=sb2.set)
        self.grp_tree.bind("<<TreeviewSelect>>", self._on_grp_select)
        row += 1

        tree_frame = ttk.Frame(side)
        tree_frame.grid(row=row, column=0, sticky="nsew")
        self._tree_frame = tree_frame          # material 模式屏蔽
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)
        _tree_row = row
        self.tree = ttk.Treeview(
            tree_frame, columns=("idx", "name", "parent", "inf"),
            show="tree headings", height=20)
        self.tree.heading("#0", text=L("col_name"))
        self.tree.column("#0", width=0, stretch=False)
        self.tree.heading("idx", text=L("col_idx"))
        self.tree.heading("name", text=L("col_name"))
        self.tree.heading("parent", text=L("col_parent"))
        self.tree.heading("inf", text=L("col_inf"))
        self.tree.column("idx", width=46, anchor="e")
        self.tree.column("name", width=150, anchor="w")
        self.tree.column("parent", width=60, anchor="e")
        self.tree.column("inf", width=70, anchor="e")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        row += 1

        self.bone_detail_var = tk.StringVar(value="")
        self._bone_detail_lbl = ttk.Label(
            side, textvariable=self.bone_detail_var, foreground="dark orange",
            wraplength=360)
        self._bone_detail_lbl.grid(row=row, column=0, sticky="w", pady=(4, 0))
        row += 1
        self.btn_export_bone = ttk.Button(side, text=L("btn_export_bone"),
                                          command=self._export_bone)
        self.btn_export_bone.grid(row=row, column=0, sticky="w", pady=(4, 0))
        row += 1

        # 开关在顶部始终可见；面板与警告只有显式开启时才出现。
        self.lbl_approx_warning = ttk.Label(
            side, text=L("mat_approx_warning"), foreground="dark orange",
            wraplength=360)
        self.lbl_approx_warning.grid(row=row, column=0, sticky="w", pady=(8, 0))
        self.lbl_approx_warning.grid_remove()
        row += 1
        self._mat_panel = ttk.LabelFrame(side, text=L("frame_mat_params"), padding=4)
        self._mat_panel.grid(row=row, column=0, sticky="new")
        self._mat_panel.grid_remove()
        # 整个材质面板可滚动：头部参数 + 22 族参数 + 族说明会超过 900px。
        self._mat_canvas = tk.Canvas(
            self._mat_panel, height=520, borderwidth=0, highlightthickness=0)
        _mat_vsb = ttk.Scrollbar(self._mat_panel, orient="vertical",
                                 command=self._mat_canvas.yview)
        self._mat_canvas.configure(yscrollcommand=_mat_vsb.set)
        _mat_vsb.pack(side="right", fill="y")
        self._mat_canvas.pack(side="left", fill="both", expand=True)
        self._mat_inner = ttk.Frame(self._mat_canvas)
        self._mat_inner_id = self._mat_canvas.create_window(
            (0, 0), window=self._mat_inner, anchor="nw")
        self._mat_inner.bind(
            "<Configure>",
            lambda _e: self._mat_canvas.configure(
                scrollregion=self._mat_canvas.bbox("all")))
        self._mat_canvas.bind(
            "<Configure>",
            lambda e: self._mat_canvas.itemconfigure(
                self._mat_inner_id, width=e.width))
        mp = self._mat_inner
        self._mat_i18n = []

        # ── AttachPoints (slot) 编辑器 ────────────────────────────────
        # 与材质面板共用同一个 grid 槽位 + 互斥显示：一次只开一个，窗口不涨。
        self._slot_panel = ttk.LabelFrame(side, text=L("frame_slot_params"), padding=4)
        self._slot_panel.grid(row=row, column=0, sticky="new")
        self._slot_panel.grid_remove()
        self._build_slot_panel(self._slot_panel)

        def mat_text(widget, key):
            if key in self.TIP_KEYS:
                widget.configure(text=L(key) + " ⓘ")
            self._mat_i18n.append((widget, key))
            return widget

        # ── 材质块选择器 + scope───────────────────────────────
        # mat 数量文件说了算（无引擎常数），Combobox 天然 count-agnostic；
        # 点组/材质表行 m<N> 会同步到这里（_on_grp_select）。
        mat_text(ttk.Label(mp, text=L("lbl_mat_block")), "lbl_mat_block").grid(
            row=0, column=0, sticky="w", pady=(0, 2))
        self._mat_sel = tk.IntVar(value=0)
        self._mat_block_combo = ttk.Combobox(mp, state="readonly", width=22,
                                             height=10)
        self._mat_block_combo.grid(row=0, column=1, columnspan=4, sticky="w",
                                   padx=2)
        self._mat_block_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self._set_mat_block(self._mat_block_combo.current()))
        self._mat_all = tk.BooleanVar(value=True)

        # 22 族 shader 下拉：选族后下方参数区换成该族模板。
        # 三个旧单选项保留为隐藏的兼容对象（_m_shader 仍被快捷三族路径使用）。
        try:
            from bma_material_edit import _FAMILY_PARAMS as _FP
            self._mat_families = sorted(_FP)
        except Exception:                                    # pragma: no cover
            self._mat_families = ["k_diffuse"]
        self._m_shader = tk.StringVar(value="spec")
        self._m_shader_guard = False
        self._m_family_key = tk.StringVar(value="k_specularenvspecmask")
        mat_text(ttk.Label(mp, text=L("lbl_mat_shader")), "lbl_mat_shader").grid(
            row=1, column=0, sticky="w")
        self._m_family_combo = ttk.Combobox(
            mp, textvariable=self._m_family_key, values=self._mat_families,
            state="readonly", width=36)
        self._m_family_combo.grid(row=1, column=1, columnspan=4,
                                  sticky="we", padx=2)
        self._m_family_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_family_selected())
        self._m_rb_spec = mat_text(
            ttk.Radiobutton(mp, text=L("radio_spec"), variable=self._m_shader,
                            value="spec"), "radio_spec")
        self._m_rb_diffuse = mat_text(
            ttk.Radiobutton(mp, text=L("radio_diffuse"),
                            variable=self._m_shader, value="diffuse"),
            "radio_diffuse")
        self._m_rb_lumi = mat_text(
            ttk.Radiobutton(mp, text=L("radio_lumi"), variable=self._m_shader,
                            value="lumi"), "radio_lumi")
        for _rb in (self._m_rb_spec, self._m_rb_diffuse, self._m_rb_lumi):
            _rb.grid(row=2, column=4)
            _rb.grid_remove()
        # 常用族快捷入口：和 22 族下拉并存；PBR 不再需要去 22 族里找。
        quick = ttk.Frame(mp)
        quick.grid(row=2, column=0, columnspan=5, sticky="w", pady=(2, 0))
        self._m_quick = tk.StringVar(value="")
        mat_text(ttk.Label(quick, text=L("lbl_quick_family")),
                 "lbl_quick_family").pack(side="left", padx=(0, 4))
        for key, text_key in (("diffuse", "quick_diffuse"),
                              ("spec", "quick_spec"),
                              ("lumi", "quick_lumi"),
                              ("pbr", "quick_pbr")):
            mat_text(ttk.Radiobutton(
                quick, text=L(text_key), variable=self._m_quick,
                value=key, command=self._on_quick_family),
                text_key).pack(side="left", padx=(0, 8))
        self._m_texd = tk.StringVar()
        self._m_texs = tk.StringVar()
        self._m_texe = tk.StringVar()
        self._m_texl = tk.StringVar()
        self._m_tex_entries = {}
        self._m_tex_widgets = {}
        for i, (key, var) in enumerate([("lbl_tex_diffuse", self._m_texd),
                                        ("lbl_tex_specular", self._m_texs),
                                        ("lbl_tex_env", self._m_texe),
                                        ("lbl_tex_lumi", self._m_texl)]):
            lbl = mat_text(ttk.Label(mp, text=L(key)), key)
            self._param_tip(lbl, {
                "lbl_tex_diffuse": "texDiffuse",
                "lbl_tex_specular": "texSpecular",
                "lbl_tex_env": "texEnv",
                "lbl_tex_lumi": "texLumiMap",
            }[key])
            lbl.grid(row=3 + i, column=0, sticky="w")
            ent = ttk.Entry(mp, textvariable=var, width=26)
            ent.grid(row=3 + i, column=1, columnspan=4, sticky="we", padx=2)
            self._m_tex_entries[key] = ent
            self._m_tex_widgets[key] = (lbl, ent)
        self._m_texs_entry = self._m_tex_entries["lbl_tex_specular"]
        self._m_texe_entry = self._m_tex_entries["lbl_tex_env"]
        self._m_texl_entry = self._m_tex_entries["lbl_tex_lumi"]
        # scope 控件从"贴图路径上方"挪到**参数区上方**，文案同步改成
        # "下列参数应用到所有块"——纹理路径是逐块身份，勾选框压在贴图
        # 上方会让人以为它也管纹理。（shader 单选仍按 scope 生效，见规则表）
        mat_text(ttk.Checkbutton(mp, text=L("chk_mat_all"),
                                 variable=self._mat_all),
                 "chk_mat_all").grid(row=7, column=0, columnspan=4, sticky="w")
        self._m_lum = [tk.StringVar(value="1") for _ in range(4)]
        self._m_diff = [tk.StringVar(value="1") for _ in range(4)]
        self._m_spec = [tk.StringVar(value="0.6") for _ in range(4)]
        self._m_envv = [tk.StringVar(value="1") for _ in range(4)]
        self._m_spec_entries, self._m_env_entries = [], []
        # R/G/B/A 列头 + 等距输入：四个 float4 放进**独立子框**的等宽列。旧实现
        # 直接 grid 在 mp 的 1..4 列，被 texDiffuse 路径 entry（width=26 +
        # columnspan）把列宽带偏 → 4 个值间距不均（2026-10-10 用户实测反馈）。
        # 标签与输入框必须放进**同一个**网格。旧实现把 4 个标签 grid 在
        # mp 的 row6..9/column0、16 个输入框放进子框 rgba（rowspan=4），而 rgba
        # 内部有 **5 行**（RGBA 表头 row0 + 4 行值 row1..row4）——跨 4 行的子框
        # 分不到足够的自然行高，grid 拉伸后子框内部行边界与 mp 行边界逐行漂移，
        # 实测标签相对输入框依次偏 -19/-14/-9/-3px（前三行肉眼可见"偏高"，只有
        # cEnv 看着正常）。合到同一网格后按构造对齐。
        rgba = ttk.Frame(mp)
        rgba.grid(row=8, column=0, columnspan=5, sticky="we")
        for j, cap in enumerate("RGBA"):
            ttk.Label(rgba, text=cap, width=2, anchor="center").grid(
                row=0, column=1 + j, padx=1)
        self._m_c_widgets = {}
        for i, (key, vs) in enumerate([("lbl_c_lum", self._m_lum),
                                        ("lbl_c_diff", self._m_diff),
                                        ("lbl_c_spec", self._m_spec),
                                        ("lbl_c_env", self._m_envv)]):
            lbl = mat_text(ttk.Label(rgba, text=L(key)), key)
            self._param_tip(lbl, {
                "lbl_c_lum": "cLuminosity",
                "lbl_c_diff": "cDiffuse",
                "lbl_c_spec": "cSpecular",
                "lbl_c_env": "cEnv",
            }[key])
            lbl.grid(row=1 + i, column=0, sticky="w")
            ents = []
            for j, v in enumerate(vs):
                ent = ttk.Entry(rgba, textvariable=v, width=7)
                ent.grid(row=1 + i, column=1 + j, padx=1)
                ents.append(ent)
                if key == "lbl_c_spec":
                    self._m_spec_entries.append(ent)
                elif key == "lbl_c_env":
                    self._m_env_entries.append(ent)
            self._m_c_widgets[key] = (lbl, ents)
        self._m_shadow = tk.StringVar(value="1")
        _shadow_lbl = mat_text(ttk.Label(mp, text=L("lbl_fshadow")),
                               "lbl_fshadow")
        self._param_tip(_shadow_lbl, "fShadowTransp")
        _shadow_lbl.grid(row=12, column=0, sticky="w")
        ttk.Entry(mp, textvariable=self._m_shadow, width=7).grid(row=12, column=1, sticky="w")
        self._m_d9 = [tk.StringVar(value="0") for _ in range(4)]
        mat_text(ttk.Label(mp, text=L("lbl_dword9")), "lbl_dword9").grid(
            row=13, column=0, sticky="w")
        # 定案只读：type-0 blob 的这 4 个字段渲染期无消费者、且根本不是
        # cLuminosity/cDiffuse/cSpecular/cEnv（那些是 kv 条目，走参数表）。
        # BE/LE 字节序未定案 + v7/v8 布局不同 ⇒ 不给编辑入口（保留展示作诊断）。
        for j, v in enumerate(self._m_d9):
            ttk.Entry(mp, textvariable=v, width=7,
                      state="readonly").grid(row=13, column=1 + j, padx=1)
        # PBR 常用族 k_diffuseomnibump 的 texNormal（仅该族显示）
        self._m_texn = tk.StringVar()
        self._m_texn_label = mat_text(
            ttk.Label(mp, text=L("lbl_tex_normal")), "lbl_tex_normal")
        self._param_tip(self._m_texn_label, "texNormal")
        self._m_texn_label.grid(row=14, column=0, sticky="w")
        self._m_texn_entry = ttk.Entry(mp, textvariable=self._m_texn, width=26)
        self._m_texn_entry.grid(row=14, column=1, columnspan=4,
                                sticky="we", padx=2)
        self._m_texn_label.grid_remove()
        self._m_texn_entry.grid_remove()

        # 57B 固定头（每个材质块各自一份；不属于 22 族模板）
        self._mat_header = ttk.LabelFrame(
            mp, text=L("lbl_mat_header"), padding=4)
        self._mat_header.grid(row=15, column=0, columnspan=5,
                              sticky="we", pady=(4, 0))
        hdr = self._mat_header
        self._m_hdr_alpha = tk.StringVar(value="128")
        self._m_hdr_blend = tk.StringVar(value="0")
        self._m_hdr_opacity = tk.StringVar(value="255")
        self._m_hdr_flags = tk.StringVar(value="0x00000000")
        self._m_hdr_two = tk.BooleanVar(value=False)
        self._m_hdr_depth = tk.BooleanVar(value=True)
        self._m_hdr_oanim = tk.BooleanVar(value=False)
        self._m_hdr_tanim = tk.BooleanVar(value=False)
        self._m_hdr_curve = tk.StringVar(
            value="0.3,1,0,0,0,0,0")
        self._header_tip(
            mat_text(ttk.Label(hdr, text=L("lbl_alpha_ref")),
                     "lbl_alpha_ref"), "alpharef").grid(
            row=0, column=0, sticky="w")
        ttk.Entry(hdr, textvariable=self._m_hdr_alpha, width=7).grid(
            row=0, column=1, sticky="w", padx=2)
        self._header_tip(
            mat_text(ttk.Label(hdr, text=L("lbl_blend")),
                     "lbl_blend"), "blend").grid(
            row=0, column=2, sticky="w", padx=(8, 0))
        self._m_hdr_blend_combo = ttk.Combobox(
            hdr, textvariable=self._m_hdr_blend,
            values=tuple(str(i) for i in range(7)),
            state="readonly", width=4)
        self._m_hdr_blend_combo.grid(row=0, column=3, sticky="w", padx=2)
        self._header_tip(
            mat_text(ttk.Label(hdr, text=L("lbl_opacity")),
                     "lbl_opacity"), "opacity").grid(
            row=1, column=0, sticky="w")
        ttk.Entry(hdr, textvariable=self._m_hdr_opacity, width=7).grid(
            row=1, column=1, sticky="w", padx=2)
        self._header_tip(
            mat_text(ttk.Label(hdr, text=L("lbl_flags")),
                     "lbl_flags"), "flags").grid(
            row=1, column=2, sticky="w", padx=(8, 0))
        ttk.Entry(hdr, textvariable=self._m_hdr_flags, width=12,
                  state="readonly").grid(row=1, column=3, sticky="w", padx=2)
        _chk = ttk.Frame(hdr)
        _chk.grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))
        for key, var in (("chk_two_sided", self._m_hdr_two),
                         ("chk_write_depth", self._m_hdr_depth),
                         ("chk_opacity_anim", self._m_hdr_oanim),
                         ("chk_texgen_anim", self._m_hdr_tanim)):
            hdr_key = {"chk_two_sided": "two_sided",
                       "chk_write_depth": "write_depth",
                       "chk_opacity_anim": "opacity_anim",
                       "chk_texgen_anim": "texgen_anim"}[key]
            self._header_tip(
                mat_text(ttk.Checkbutton(_chk, text=L(key), variable=var),
                         key), hdr_key).pack(side="left", padx=(0, 8))
        self._header_tip(
            mat_text(ttk.Label(hdr, text=L("lbl_opacity_curve")),
                     "lbl_opacity_curve"), "opacity_curve").grid(
            row=3, column=0, sticky="w", pady=(2, 0))
        ttk.Entry(hdr, textvariable=self._m_hdr_curve, width=36).grid(
            row=3, column=1, columnspan=3, sticky="we", padx=2,
            pady=(2, 0))
        hdr.columnconfigure(3, weight=1)

        # 22 族动态参数区：高度受限 + 纵向滚动，避免 k_landscape 28 行撑爆右栏。
        self._m_dyn = ttk.Frame(mp)
        self._m_dyn.grid(row=3, column=0, columnspan=5, sticky="we", pady=2)
        self._m_dyn_canvas = tk.Canvas(
            self._m_dyn, borderwidth=0, highlightthickness=0, height=260)
        _dyn_vsb = ttk.Scrollbar(self._m_dyn, orient="vertical",
                                 command=self._m_dyn_canvas.yview)
        self._m_dyn_canvas.configure(yscrollcommand=_dyn_vsb.set)
        _dyn_vsb.pack(side="right", fill="y")
        self._m_dyn_canvas.pack(side="left", fill="both", expand=True)
        self._m_dyn_inner = ttk.Frame(self._m_dyn_canvas)
        self._m_dyn_inner_id = self._m_dyn_canvas.create_window(
            (0, 0), window=self._m_dyn_inner, anchor="nw")
        self._m_dyn_inner.bind(
            "<Configure>",
            lambda _e: self._m_dyn_canvas.configure(
                scrollregion=self._m_dyn_canvas.bbox("all")))
        self._m_dyn_canvas.bind(
            "<Configure>",
            lambda e: self._m_dyn_canvas.itemconfigure(
                self._m_dyn_inner_id, width=e.width))
        self._m_dyn_rows = []
        self._m_partial_mode = False
        self._mat_mp = mp
        self._m_dyn.grid_remove()
        # grid_remove 后 grid_slaves(row=…) 不再返回该控件，必须显式记住。
        self._m_legacy_widgets = []
        for w in mp.grid_slaves():
            try:
                row = int(w.grid_info().get("row", -1))
            except Exception:                                # noqa: BLE001
                continue
            if row in (3, 4, 5, 6, 8, 12, 13):
                self._m_legacy_widgets.append(w)
        self._m_legacy_widgets.extend(
            (self._m_texn_label, self._m_texn_entry))
        # 【无 spec】时 spec-only 控件**置灰但不清理**（用户定案）——# 切回【有 spec】立即恢复可编辑、路径还在，不用重打一遍；实质清理仍在
        # 写回时做（with_shader 跨族 pop 条目 + build_block 不写 spec-only 条目）。
        # texLumiMap 同理，只在【自发光 lumi】可编辑。
        self._m_shader.trace_add("write", lambda *_: self._on_shader_compat())
        self._mat_family_widgets()
        self._m_family_desc = tk.StringVar(value="")
        self._m_family_desc_lbl = ttk.Label(
            mp, textvariable=self._m_family_desc, foreground="gray",
            wraplength=340, justify="left")
        self._m_family_desc_lbl.grid(
            row=16, column=0, columnspan=5, sticky="we", pady=(4, 0))
        bf = ttk.Frame(mp)
        bf.grid(row=17, column=0, columnspan=5, sticky="w", pady=(4, 0))
        for key, callback in (("btn_mat_apply", self._mat_apply),
                              ("btn_mat_reset", self._mat_reset),
                              ("btn_mat_saveas", self._mat_saveas)):
            mat_text(ttk.Button(bf, text=L(key), command=callback), key).pack(
                side="left", padx=2)
        self._mat_status = tk.StringVar(value="")
        # wraplength 必须给：mat_status 文案长（mat_loaded + mat_empty_keeps_orig
        # 组合 ~700px en），不给会撑宽整侧面板、挤压 3D 视图（实测抓到）。
        ttk.Label(mp, textvariable=self._mat_status, foreground="gray",
                  wraplength=340).grid(row=18, column=0, columnspan=5, sticky="w")
        row += 1
        side.rowconfigure(_tree_row, weight=1)

    def _confirm_discard_material_preview(self):
        """Keep unsaved in-memory material edits unless discard is confirmed."""
        return (self.model is None
                or self.model._material_raw == self.model._orig_material_raw
                or messagebox.askyesno(L("mat_discard_title"), L("mat_discard_body")))

    def _on_approx_material_toggle(self):
        """Opt-in gate for the experimental material editor and its preview.

        与 slot 编辑模式互斥（用户要求不两个同时开，免得把窗口挤爆）。
        """
        if self._approx_mat.get():
            if self._slot_mode.get():
                if self._slot_dirty and not messagebox.askyesno(
                        L("slot_discard_title"), L("slot_discard_body")):
                    self._approx_mat.set(False)
                    return
                self._slot_mode.set(False)
                self._slot_panel.grid_remove()
                self._set_slot_aux_visible(True)   # 骨树/组表回归
                self._slot_records = [None] * 9
                self._slot_dirty = False
                self._slot_marker = None
            self._mat_panel.grid()
            self.lbl_approx_warning.grid()
            self._set_side_aux(grp=True, bone=False,   # 屏蔽骨树+导出骨
                               export_bone=False)
            if self.model is not None:
                self._mat_load(self.model._src)
        else:
            if not self._confirm_discard_material_preview():
                self._approx_mat.set(True)
                return
            if (self.model is not None
                    and self.model._material_raw != self.model._orig_material_raw):
                self.model._material_raw = self.model._orig_material_raw
                self.model._parse_materials(self.model._orig_material_raw, self.model._src)
            self._mat_panel.grid_remove()
            self.lbl_approx_warning.grid_remove()
            self._set_side_aux(grp=True, bone=True,    # 骨树回归
                               export_bone=True)
            self._mats = None
            self._set_status(self._mat_status)
        if self.model is not None:
            self._redraw()

    # ── AttachPoints / slot 编辑 ─────────────────────────────────────
    #
    # 布局：左侧 slot 0..8 列表，右侧 bone_index + xyz。
    # 语义（the atom format notes，全部游戏内实测确认）：
    #   * bone_index 是 0-based 直接索引，指向 BMA 骨架数组
    #   * pos 是【骨骼局部偏移】，跟随动画中的骨骼矩阵
    #   * rot 是欧拉角，scale 是均匀缩放
    #   * bone_index <= 0 = 空槽（静默失效）

    def _build_slot_panel(self, mp):
        """构建 slot 编辑面板：左 slot 列表，右 bone_index / xyz。"""
        self._slot_i18n = []

        def st(widget, key):
            self._slot_i18n.append((widget, key))
            return widget

        src_row = ttk.Frame(mp)
        src_row.pack(fill="x", pady=(0, 4))
        st(ttk.Button(src_row, text=L("slot_import"),
                      command=self._slot_import_points),
           "slot_import").pack(side="left")
        self._slot_point_choice = tk.StringVar(value="")
        self._slot_point_combo = ttk.Combobox(
            src_row, textvariable=self._slot_point_choice, state="readonly",
            width=16, values=[])
        self._slot_point_combo.pack(side="left", fill="x", expand=True, padx=4)
        st(ttk.Label(src_row, text=L("slot_target")),
           "slot_target").pack(side="left")
        self._slot_target = tk.StringVar(value="0")
        ttk.Spinbox(src_row, from_=0, to=8, width=3,
                    textvariable=self._slot_target).pack(side="left")
        st(ttk.Button(src_row, text=L("slot_assign"),
                      command=self._slot_assign_point),
           "slot_assign").pack(side="left", padx=(4, 0))
        self._slot_points = []

        body = ttk.Frame(mp)
        body.pack(fill="both", expand=True)

        # 左：slot 列表
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", padx=(0, 6))
        st(ttk.Label(left, text=L("lbl_slot_list")), "lbl_slot_list").pack(anchor="w")
        self.slot_lb = tk.Listbox(left, height=9, width=10, exportselection=False)
        for i in range(9):
            self.slot_lb.insert(tk.END, "slot %d" % i)
        self.slot_lb.pack(side="left", fill="y")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.slot_lb.yview)
        sb.pack(side="left", fill="y")
        self.slot_lb.configure(yscrollcommand=sb.set)
        self.slot_lb.bind("<<ListboxSelect>>", self._on_slot_select)

        # 右：bone_index + xyz
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)

        r = 0
        st(ttk.Label(right, text=L("lbl_slot_bone")), "lbl_slot_bone").grid(
            row=r, column=0, sticky="w", pady=1)
        self._s_bone = tk.StringVar()
        self._s_bone.trace_add("write", lambda *_: self._slot_mark_dirty())
        bone_cell = ttk.Frame(right)
        bone_cell.grid(row=r, column=1, sticky="we", padx=2)
        self.entry_slot_bone = ttk.Entry(bone_cell, textvariable=self._s_bone, width=6)
        self.entry_slot_bone.pack(side="left")
        # 方式 1：按骨骼名导入 bone_index
        self.btn_slot_bone_pick = st(ttk.Button(
            bone_cell, text=L("btn_slot_pick_bone"), width=3,
            command=self._slot_pick_bone_from_tree), "btn_slot_pick_bone")
        self.btn_slot_bone_pick.pack(side="left", padx=(3, 0))
        r += 1

        self._s_bone_name = tk.StringVar(value="")
        ttk.Label(right, textvariable=self._s_bone_name, foreground="dim gray",
                  wraplength=250).grid(row=r, column=0, columnspan=2, sticky="w")
        r += 1
        # 选骨提示：骨树 + 骨骼按钮这条路径没有任何可见 affordance，
        # 用户第一次进 slot 模式找不到北（2026-10-10 用户实测）。
        st(ttk.Label(right, text=L("slot_bone_pick_hint"), foreground="dim gray",
                     wraplength=250), "slot_bone_pick_hint").grid(
            row=r, column=0, columnspan=2, sticky="w")
        r += 1

        # pos（左列）/ rot（右列）并排 ——2026-10-10 用户建议（原竖排 9 行把
        # 骨树压到 5 行；并排后字段区从 ~235px 降到 ~140px，骨树多拿 ~95px）。
        # 记录是 32 字节 {i32 bone; f32 pos[3]; f32 rot[3]; f32 scale}，少这两组
        # 会把原版的朝向/缩放静默清零（如 footman slot5 rot=(0,4.712,0)）。
        cols = ttk.Frame(right)
        cols.grid(row=r, column=0, columnspan=2, sticky="we", pady=(4, 1))
        pos_col = ttk.Frame(cols)
        pos_col.pack(side="left", fill="both", expand=True, padx=(0, 6))
        rot_col = ttk.Frame(cols)
        rot_col.pack(side="left", fill="both", expand=True)
        r += 1

        st(ttk.Label(pos_col, text=L("lbl_slot_pos")), "lbl_slot_pos").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self._s_xyz = [tk.StringVar(value="0") for _ in range(3)]
        for i, axis in enumerate("xyz"):
            st(ttk.Label(pos_col, text=axis), "lbl_slot_axis_" + axis).grid(
                row=1 + i, column=0, sticky="e", padx=(8, 1))
            ttk.Entry(pos_col, textvariable=self._s_xyz[i], width=9).grid(
                row=1 + i, column=1, sticky="w", padx=2)
            self._s_xyz[i].trace_add("write", lambda *_: self._slot_mark_dirty())
        # scale 挂 pos 列末行（两列都是 5 行，高度齐平）
        st(ttk.Label(pos_col, text=L("lbl_slot_scale")), "lbl_slot_scale").grid(
            row=4, column=0, sticky="e", padx=(8, 1))
        self._s_scale = tk.StringVar(value="1")
        ttk.Entry(pos_col, textvariable=self._s_scale, width=9).grid(
            row=4, column=1, sticky="w", padx=2)
        self._s_scale.trace_add("write", lambda *_: self._slot_mark_dirty())

        st(ttk.Label(rot_col, text=L("lbl_slot_rot")), "lbl_slot_rot").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self._rot_deg = tk.BooleanVar(value=True)      # 默认角度制（记录里是弧度）
        self._rot_deg.trace_add("write", lambda *_: self._slot_refresh_rot_boxes())
        st(ttk.Checkbutton(rot_col, text=L("chk_slot_deg"),
                           variable=self._rot_deg),
           "chk_slot_deg").grid(row=1, column=0, columnspan=2, sticky="w")
        self._s_rot = [tk.StringVar(value="0") for _ in range(3)]
        # rot 轴向标签 = pitch/yaw/roll（the atom format notes §AttachPoints
        # 结构注释 (pitch, yaw, roll)，与 atom trans 的 7/4-float 布局同序）。
        # 注意该轴向序**未经游戏内验证**（行留痕；唯一佐证：
        # footman slot5 (0, 4.712, 0)≈270° 落在中间位=yaw）。不要按 x/y/z 呈现。
        for i, key in enumerate(("lbl_rot_axis_pitch", "lbl_rot_axis_yaw",
                                 "lbl_rot_axis_roll")):
            st(ttk.Label(rot_col, text=L(key)), key).grid(
                row=2 + i, column=0, sticky="e", padx=(8, 1))
            ttk.Entry(rot_col, textvariable=self._s_rot[i], width=9).grid(
                row=2 + i, column=1, sticky="w", padx=2)
            self._s_rot[i].trace_add("write", lambda *_: self._slot_mark_dirty())

        # 方式 2 / 3：定位与点击取点
        btns = ttk.Frame(right)
        btns.grid(row=r, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.btn_slot_locate = st(ttk.Button(
            btns, text=L("btn_slot_locate"),
            command=self._slot_locate), "btn_slot_locate")
        self.btn_slot_locate.pack(side="left", padx=(0, 4))
        self.btn_slot_pick_point = st(ttk.Button(
            btns, text=L("btn_slot_pick_point"),
            command=self._slot_pick_point_mode), "btn_slot_pick_point")
        self.btn_slot_pick_point.pack(side="left")
        r += 1

        # 保存 / 另存为 ——**只写 AttachPoints 的 9 条 record**，与材质面板
        # 完全独立（材质那边另存为写 .mat，两边永不同时落盘）。
        srow = ttk.Frame(right)
        srow.grid(row=r, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.btn_slot_save = st(ttk.Button(
            srow, text=L("btn_slot_save"),
            command=self._slot_save_inplace), "btn_slot_save")
        self.btn_slot_save.pack(side="left", padx=(0, 4))
        self.btn_slot_saveas = st(ttk.Button(
            srow, text=L("btn_slot_saveas"),
            command=self._slot_save_as), "btn_slot_saveas")
        self.btn_slot_saveas.pack(side="left")
        r += 1

        self._slot_status = tk.StringVar(value="")
        ttk.Label(right, textvariable=self._slot_status, foreground="steel blue",
                  wraplength=250).grid(row=r, column=0, columnspan=2, sticky="w")

    # -- 开关 --

    def _set_side_aux(self, *, grp: bool, bone: bool, export_bone: bool = True):
        """面板模式（slot / material）下右栏辅助块的可见性。

        - slot 模式：``grp=False, bone=True, export_bone=False``——组/mat 表 +
          导出选中骨屏蔽（选骨不需要），骨树保留（选骨主战场）。
        - material 模式：``grp=True, bone=False, export_bone=False``——骨树 +
          导出选中骨屏蔽（改材质不需要），组/mat 表保留（"哪个 mat 是哪个部件"
          入口 + 与块选择器联动）。
        - 都不开：全可见（常规浏览）。
        `grid_remove` 记住原位，恢复用 `grid()`。
        """
        for w in (self._grp_head, self._grp_frame):
            (w.grid if grp else w.grid_remove)()
        for w in (self._tree_frame, self._bone_detail_lbl):
            (w.grid if bone else w.grid_remove)()
            if not bone and w is self._bone_detail_lbl:
                self.bone_detail_var.set("")
        (self.btn_export_bone.grid if export_bone
         else self.btn_export_bone.grid_remove)()

    def _set_slot_aux_visible(self, visible: bool):
        """slot 模式下屏蔽组/mat 表 + 导出选中骨，给骨树让出全部高度。"""
        self._set_side_aux(grp=visible, bone=True, export_bone=visible)

    def _on_slot_mode_toggle(self):
        """slot 模式与材质模式互斥：开 slot 就必须关材质，反之亦然。"""
        if self._slot_mode.get():
            if self._approx_mat.get():
                if not self._confirm_discard_material_preview():
                    self._slot_mode.set(False)
                    return
                self._approx_mat.set(False)
                self._mat_panel.grid_remove()
                self.lbl_approx_warning.grid_remove()
                self._mats = None
            self._slot_panel.grid()
            self._set_slot_aux_visible(False)
            self._slot_load(self.model._src if self.model is not None else None)
        else:
            if self._slot_dirty and not messagebox.askyesno(
                    L("slot_discard_title"), L("slot_discard_body")):
                self._slot_mode.set(True)
                return
            self._slot_panel.grid_remove()
            self._set_slot_aux_visible(True)
            self._slot_records = [None] * 9
            self._slot_dirty = False
            self._slot_marker = None
            self._redraw()

    # -- 读写 --

    def _slot_import_points(self):
        path = filedialog.askopenfilename(
            title=L("slot_import"),
            filetypes=[(L("ft_json"), "*.json"), (L("ft_all"), "*.*")])
        if path:
            self._slot_load_points(path)

    def _slot_load_points(self, path):
        """Read a points JSON; fill the candidate list.  Never assigns a slot."""
        try:
            doc = load_attach_points_json(path)
        except Exception as exc:
            messagebox.showerror(L("slot_import"), L("slot_json_invalid", e=exc))
            return {}
        self._slot_points = list(doc.get("points") or [])
        labels = []
        for index, point in enumerate(self._slot_points):
            if point.get("bound"):
                labels.append("%d: %s (b%d)"
                              % (index, point.get("name") or "?",
                                 int(point["bone"])))
            else:
                labels.append("%d: %s (unbound)"
                              % (index, point.get("name") or "?"))
        self._slot_point_combo.configure(values=labels)
        if labels:
            self._slot_point_combo.current(0)
        self._set_status(self._slot_status,
                         lambda n=len(labels): L("slot_imported", n=n))
        return doc

    def _slot_assign_point(self):
        index = self._slot_point_combo.current()
        if not 0 <= index < len(self._slot_points):
            self._set_status(self._slot_status, lambda: L("slot_pick_point_json"))
            return
        point = self._slot_points[index]
        try:
            slot = int(self._slot_target.get())
        except (TypeError, ValueError):
            slot = -1
        if not 0 <= slot < 9:
            return
        if not point.get("bound") or point.get("bone") is None \
                or int(point["bone"]) < 1:
            messagebox.showwarning(
                L("slot_import"),
                L("slot_point_unbound", name=point.get("name") or "?",
                  why=point.get("warning") or "-"))
            return
        try:
            record = (int(point["bone"]),
                      float(point["pos"][0]), float(point["pos"][1]),
                      float(point["pos"][2]),
                      float(point["rot"][0]), float(point["rot"][1]),
                      float(point["rot"][2]), float(point["scale"]))
        except (TypeError, ValueError, IndexError) as exc:
            messagebox.showerror(L("slot_import"), L("slot_json_invalid", e=exc))
            return
        self._slot_records[slot] = record
        self._slot_dirty = True
        self._slot_sel = slot
        self._slot_refresh_list()
        self.slot_lb.selection_set(slot)
        self._slot_show(slot)
        self._set_status(self._slot_status,
                         lambda name=point.get("name") or "?", slot=slot:
                         L("slot_assigned", name=name, slot=slot))

    def _slot_load(self, src):
        self._slot_points = []
        if hasattr(self, "_slot_point_combo"):
            self._slot_point_combo.configure(values=[])
        if not src:
            return
        try:
            # 读全 8 元组：rot/scale 也必须带回来，否则重新保存会把它们清零
            recs = read_attach_points_full(src)
        except Exception as e:                                   # noqa: BLE001
            self._set_status(self._slot_status,
                             lambda e=e: L("slot_err_read") + ": %s" % e)
            return
        self._slot_records = [r if r[0] > 0 else None for r in recs]
        self._slot_dirty = False
        # 载入后自动选中第一个非空 slot，让右侧编辑框立刻有内容可见
        first = next((i for i, r in enumerate(self._slot_records)
                      if r is not None), -1)
        self._slot_sel = first
        self._slot_refresh_list()

    def _slot_refresh_list(self):
        self.slot_lb.selection_clear(0, tk.END)
        for i in range(9):
            rec = self._slot_records[i]
            if rec is None or rec[0] <= 0:
                label, colour = "slot %d" % i, "gray"
            else:
                label = "slot %d  b%d" % (i, rec[0])
                colour = "black"
            self.slot_lb.delete(i)
            self.slot_lb.insert(i, label)
            self.slot_lb.itemconfig(i, foreground=colour)
        if 0 <= self._slot_sel < 9:
            self.slot_lb.selection_set(self._slot_sel)
        self._slot_show(self._slot_sel)

    def _slot_show(self, idx):
        """把第 idx 个 slot 的当前值填到右侧编辑框（含 rot / scale）。"""
        self._slot_sel = idx
        if not 0 <= idx < 9:
            return
        rec = self._slot_records[idx]
        if rec is None or rec[0] <= 0:
            self._s_bone.set("")
            self._s_bone_name.set("")
            for v in self._s_xyz:
                v.set("0")
            for v in self._s_rot:
                v.set("0")
            self._s_scale.set("1")
        else:
            self._s_bone.set(str(rec[0]))
            self._slot_bone_name(rec[0])
            for i in range(3):
                self._s_xyz[i].set(repr(round(rec[1 + i], 6)))
            rot_disp = ([math.degrees(v) for v in rec[4:7]]
                        if self._rot_deg.get() else list(rec[4:7]))
            for i in range(3):
                self._s_rot[i].set(repr(round(rot_disp[i], 6)))
            self._s_scale.set(repr(round(rec[7], 6)))
        self._slot_marker = None

    def _slot_bone_name(self, bone_index):
        """bone_index 旁显示「骨名   (parent N)」——选骨的确认反馈。

        2026-10-10 修：原来读 `self.model.skeleton`，但 `Model` 只有
        `bone_names`(list) / `parents`(np.array)，attribute 不存在 →
        except 一律吞掉 → 每个骨都显示"（索引越界）"（用户截图实测）。
        """
        m = self.model
        if m is not None and 0 <= bone_index < m.nbone:
            self._s_bone_name.set("%s   (parent %d)" % (
                m.bone_names[bone_index], int(m.parents[bone_index])))
            return
        self._s_bone_name.set(L("slot_bone_unknown"))

    def _on_slot_select(self, _evt=None):
        sel = self.slot_lb.curselection()
        if sel:
            self._slot_show(sel[0])

    def _slot_mark_dirty(self):
        if self._slot_sel < 0:
            return
        self._slot_dirty = True

    def _slot_commit_entry(self):
        """把右侧编辑框的值写回 pending records（不落盘）。

        保护：编辑框还是初始的 "0"/空、而该 slot 已有数据时，**不覆盖** ——否则"读取后未点列表就按定位"会把有效记录清成 (0,0,0)。
        """
        idx = self._slot_sel
        if not 0 <= idx < 9:
            return None
        boxes_empty = (not self._s_bone.get().strip()
                       and all(not v.get().strip() or v.get().strip() == "0"
                               for v in self._s_xyz))
        existing = self._slot_records[idx]
        if boxes_empty and existing is not None and existing[0] > 0:
            self._slot_show(idx)                 # 用记录回填编辑框
            return existing
        try:
            bone = int(self._s_bone.get().strip() or "0")
            xyz = [float(v.get().strip() or "0") for v in self._s_xyz]
            # rot：界面上按角度制（记录里是弧度，rad = deg*pi/180）
            raw = [float(v.get().strip() or "0") for v in self._s_rot]
            if self._rot_deg.get():
                rot = [math.radians(a) for a in raw]
            else:
                rot = raw
            scale = float(self._s_scale.get().strip() or "1")
        except ValueError:
            self._set_status(self._slot_status, lambda: L("slot_err_number"))
            return None
        if bone < 0:
            self._set_status(self._slot_status, lambda: L("slot_err_bone"))
            return None
        if scale <= 0:
            scale = 1.0
        self._slot_records[idx] = (bone, xyz[0], xyz[1], xyz[2],
                                   rot[0], rot[1], rot[2], scale)
        self._slot_dirty = True
        self._slot_refresh_list()
        self.slot_lb.selection_set(idx)
        self._slot_show(idx)
        return self._slot_records[idx]

    def _slot_refresh_rot_boxes(self):
        """切换角度/弧度制时，把当前记录的 rot 重新按新进位显示。"""
        if not 0 <= self._slot_sel < 9:
            return
        rec = self._slot_records[self._slot_sel]
        if rec is None or rec[0] <= 0:
            vals = [0.0, 0.0, 0.0]
        else:
            vals = list(rec[4:7])
        disp = [math.degrees(v) for v in vals] if self._rot_deg.get() else vals
        for i in range(3):
            self._s_rot[i].set(repr(round(disp[i], 4)))

    # -- 方式 1：按骨骼名导入 bone_index --

    def _slot_pick_bone_from_tree(self):
        """方式 1：从左侧骨骼树取所选骨骼，填 bone_index 并把 pos 初值设为该骨位置。

        pos 是模型空间绝对坐标，而挂点通常就该落在某根骨上 ——所以选骨即填坐标
        是最常用的起点，用户再微调。rot 不动（保留当前朝向），scale 不动。
        """
        sel = self.tree.selection()
        if not sel:
            self._set_status(self._slot_status, lambda: L("slot_err_no_tree_sel"))
            return
        iid = sel[0]
        if not iid.startswith("b"):
            self._set_status(self._slot_status, lambda: L("slot_err_not_bone"))
            return
        bone = int(iid[1:])
        J = self._cur_joints if self._cur_joints is not None else (
            self.model.joints if self.model is not None else [])
        if not 0 <= bone < len(J):
            self._set_status(self._slot_status, lambda: L("slot_err_bone"))
            return
        self._s_bone.set(str(bone))
        # 该骨当前位置作为 pos 初值（模型空间）
        for i in range(3):
            self._s_xyz[i].set(repr(round(float(J[bone][i]), 6)))
        self._slot_bone_name(bone)
        rec = self._slot_commit_entry()
        if rec is not None:
            name = self._s_bone_name.get()
            self._set_status(
                self._slot_status,
                lambda bone=bone, name=name: L(
                    "slot_picked2",
                    detail=L("slot_picked2_bone", bone=bone, name=name)))

    # -- 方式 3：双视角取点（不预设视图，任意两个朝向即可） --

    def _model_to_event_xy(self, model_pos):
        """模型坐标 -> ``event.xdata/ydata`` 所在空间。

        与 `_refresh_raster_image` 走**同一条** `proj3d.proj_transform` 路径，
        所以渲染器画出的点，用这里反算出的 (x, y) 喂给 `_on_canvas_click` 是自洽的。
        定位按钮也用它来自检。
        """
        D = self._cur_disp(np.asarray(model_pos, dtype=float))
        xs, ys, _ = proj3d.proj_transform(D[0], D[1], D[2], self.ax.get_proj())
        return float(xs), float(ys)

    def _proj_matrix(self):
        """当前相机下 model(3) -> 屏幕数据坐标(2) 的 2x3 矩阵 A 与偏移 t。

        不假设任何预设视角：直接用 mplot3d 自己的投影对基向量采样，反推出这个
        线性映射。所以用户自由旋转到的任意朝向都能用，而且**不必**是前/侧/顶。
        一次点击给 2 个方程；两次点击 4 个方程解 3 个未知数，超定部分的残差
        就是"共性量"校验。

        返回 ``(A, t)``，满足 ``proj2d = A @ model + t``。
        ``event.xdata/ydata`` 与 ``proj3d.proj_transform`` 输出同空间。
        """
        ax = self.ax
        proj = ax.get_proj()
        perm = np.asarray(self._perm, dtype=int)
        s = float(getattr(self, "_lim_ext", 0.0)) or 1.0
        pts = np.vstack([np.eye(3) * s, np.zeros(3)])      # 3 基向量 + 原点
        base = pts[:, [0, 2, 1]][:, perm]                  # model -> display
        xs, ys, _ = proj3d.proj_transform(base[:, 0], base[:, 1],
                                          base[:, 2], proj)
        p2 = np.column_stack([xs, ys])                     # (4,2)
        A4 = np.linalg.lstsq(np.column_stack([base, np.ones(4)]),
                             p2, rcond=None)[0]            # (4,2)
        Mdisp = A4[:3].T.copy()                            # (2,3) display -> proj2d
        P = np.zeros((3, 3))
        P[np.arange(3), perm] = 1.0                        # display = P @ base
        Swap = np.zeros((3, 3))
        Swap[[0, 2, 1], [0, 1, 2]] = 1.0                    # base = Swap @ model
        return Mdisp @ P @ Swap, A4[3]

    def _consensus_from_picks(self):
        """把若干次点击合成 3D 模型坐标（最小二乘 + 残差校验）。

        返回 ``(pos_model, detail, ok)``；``ok`` False 表示各次点击互相矛盾
        （视角被转动过 / 点的不是同一处）。视角朝向不足（共线）时 pos 为 None。
        """
        picks = getattr(self, "_slot_picks", [])
        if len(picks) < 2:
            return None
        A_all, b_all = [], []
        for A, t, xd, yd in picks:
            A_all.append(A)
            b_all.append(np.array([xd, yd], dtype=float) - np.asarray(t, dtype=float))
        A_all = np.vstack(A_all)
        b_all = np.concatenate(b_all)
        sol, *_ = np.linalg.lstsq(A_all, b_all, rcond=None)
        resid = float(np.linalg.norm(A_all @ sol - b_all))
        # 阈值按【模型尺度】定，不按方程右端模长：投影反推本身有 1e-3 量级的
        # 数值误差，而"点错位置"的残差是 0.1+ 游戏单位的量级，两者差两个数量级。
        scale = float(np.linalg.norm(sol)) + float(getattr(self, "_lim_ext", 0.0))
        if np.linalg.matrix_rank(A_all) < 3:
            return None
        ok = resid <= 1e-2 * (scale or 1.0)
        return sol, resid, ok

    @staticmethod
    def _slot_detail_text(sol, resid, ok):
        """取点结果的本地化明细文本（模型坐标 + 可选残差）。

        语言切换时由 _set_status 的工厂重放，故必须经 L() 现算
        （2026-10-10：原硬编码中文"模型 (…)/残差 …"在 en/ru 下残留）。
        """
        text = L("slot_detail_model", x="%.4f" % sol[0], y="%.4f" % sol[1],
                 z="%.4f" % sol[2])
        if not ok:
            text += L("slot_detail_resid", r="%.4f" % resid)
        return text

    def _slot_pick_point_mode(self):
        """进入/退出"双视角取点"：同一处点两次，任意两个不同朝向皆可。"""
        self._slot_picking = not getattr(self, "_slot_picking", False)
        if self._slot_picking:
            self._slot_picks = []
            self.btn_slot_pick_point.state(["pressed"])
            self._set_status(self._slot_status, lambda: L("slot_pick_hint2"))
        else:
            self.btn_slot_pick_point.state(["!pressed"])
            self._slot_picks = []
            self._set_status(self._slot_status)

    def _on_canvas_press(self, event):
        """记录按下位置，供"点击 vs 拖拽"判定（拖拽旋转不能误取点）。"""
        self._press_xy = (event.x, event.y) if event.x is not None else None

    def _on_canvas_click(self, event):
        """双视角取点：同一点在两个朝向下各点一次，解出 3D 后转成骨骼局部 pos。

        只认左键、且按下到释放位移 < 4 px（否则是拖拽旋转视角）。
        完成后自动退出取点模式。
        """
        if not getattr(self, "_slot_picking", False):
            return
        if event.name != "button_release_event" or event.button != 1:
            return
        press = getattr(self, "_press_xy", None)
        if press and event.x is not None and event.y is not None:
            if abs(event.x - press[0]) > 4 or abs(event.y - press[1]) > 4:
                return                              # 拖拽，不是点击
        if event.inaxes is not self.ax or self.model is None:
            return
        if not 0 <= self._slot_sel < 9:
            self._set_status(self._slot_status, lambda: L("slot_err_empty"))
            return
        if event.xdata is None or event.ydata is None:
            return
        A, t = self._proj_matrix()
        for prev in getattr(self, "_slot_picks", []):
            if (abs(prev[2] - event.xdata) < 1e-9
                    and abs(prev[3] - event.ydata) < 1e-9
                    and np.allclose(prev[0], A)):
                self._set_status(self._slot_status,
                                 lambda: L("slot_pick_same"))
                return
        self._slot_picks.append((A, t, float(event.xdata), float(event.ydata)))
        if len(self._slot_picks) < 2:
            n_pick = len(self._slot_picks)
            self._set_status(self._slot_status, lambda n=n_pick: L(
                "slot_pick_first", n=n, left=2 - n))
            return
        res = self._consensus_from_picks()
        if res is None:
            self._set_status(self._slot_status, lambda: L("slot_pick_need_view"))
            self._slot_picks = self._slot_picks[-1:]
            return
        model_pos, resid, ok = res
        if not ok:
            # 共性量不一致：视角被转过 / 两点不是同一处。报错而不是写入错值。
            self._set_status(self._slot_status, lambda: L(
                "slot_pick_conflict",
                detail=self._slot_detail_text(model_pos, resid, ok)))
            self._slot_picks = self._slot_picks[-1:]
            return
        # pos 就是模型空间坐标（见 _draw_slot_mark 的论证），直接写入
        for i in range(3):
            self._s_xyz[i].set(repr(round(float(model_pos[i]), 6)))
        self._slot_commit_entry()
        self._slot_mark_dirty()
        self._set_status(self._slot_status, lambda: L(
            "slot_picked2",
            detail=self._slot_detail_text(model_pos, resid, ok)))
        self._slot_picking = False
        self.btn_slot_pick_point.state(["!pressed"])
        self._slot_picks = []
        """在 3D 视图里标出当前 slot 的大致位置。

        自给自足：没选 slot 就自动跳到第一个有数据的 slot（全空则 slot 0）。
        **总是先提交编辑框**，否则手输的 xyz 不会被读进去（旧代码只在 record 为空时
        才 commit，结果"手输没反应"）。
        """
        if self._slot_sel < 0:
            for i, r in enumerate(self._slot_records):
                if r is not None and r[0] > 0:
                    self._slot_sel = i
                    self.slot_lb.selection_clear(0, tk.END)
                    self.slot_lb.selection_set(i)
                    break
            else:
                self._slot_sel = 0
        rec = self._slot_commit_entry()          # ← 无条件提交手输值
        if rec is None or rec[0] <= 0:
            self._set_status(self._slot_status, lambda: L("slot_err_empty"))
            return
        self._slot_marker = rec
        self._redraw()
        self._set_status(self._slot_status, lambda: L("slot_located"))

    def _slot_locate(self):
        """Mark the current slot's approximate position in the 3D view.

        Self-sufficient: if no slot is selected, jump to the first one that has
        data (slot 0 if all are empty). Always commits the entry boxes first --
        otherwise hand-typed xyz is never read in.
        """
        if self._slot_sel < 0:
            for i, r in enumerate(self._slot_records):
                if r is not None and r[0] > 0:
                    self._slot_sel = i
                    self.slot_lb.selection_clear(0, tk.END)
                    self.slot_lb.selection_set(i)
                    break
            else:
                self._slot_sel = 0
        rec = self._slot_commit_entry()
        if rec is None or rec[0] <= 0:
            self._set_status(self._slot_status, lambda: L("slot_err_empty"))
            return
        self._slot_marker = rec
        self._redraw()
        self._set_status(self._slot_status, lambda: L("slot_located"))

    def _slot_save(self, path=None):
        """把 pending records 写回 BMA 文件（只写 AttachPoints 的 9 条 record）。"""
        if self._slot_sel >= 0:
            self._slot_commit_entry()
        src = path or (self.model._src if self.model is not None else None)
        if not src:
            return
        try:
            write_attach_points(src, self._slot_records)
        except Exception as e:                                   # noqa: BLE001
            self._set_status(self._slot_status,
                             lambda e=e: L("slot_err_write") + ": %s" % e)
            return
        self._slot_dirty = False
        self._set_status(self._slot_status, lambda: L("slot_saved"))

    def _slot_save_inplace(self):
        """原地保存。**只写 AttachPoints 9 条 record**，材质改不动（见下）。"""
        if not self._slot_confirm_scope():
            return
        if self._slot_sel >= 0:
            self._slot_commit_entry()
        src = self.model._src if self.model is not None else None
        if not src:
            return
        if not messagebox.askyesno(L("slot_save_title"),
                                   L("slot_save_inplace_body") % {"path": src}):
            return
        # 覆写前留一份备份（与 patch_bma_attach.py 同约定）
        backup = src + ".bak_attach"
        if not os.path.exists(backup):
            try:
                import shutil
                shutil.copyfile(src, backup)
            except OSError:
                pass
        self._slot_save(src)

    def _slot_save_as(self):
        """另存为。同样**只写 AttachPoints**，其余字节原样复制。"""
        if not self._slot_confirm_scope():
            return
        if self._slot_sel >= 0:
            self._slot_commit_entry()
        src = self.model._src if self.model is not None else None
        if not src:
            return
        path = filedialog.asksaveasfilename(
            title=L("slot_saveas_title"), defaultextension=".bma",
            initialfile=os.path.basename(src))
        if not path:
            return
        if os.path.abspath(path) != os.path.abspath(src):
            import shutil
            shutil.copyfile(src, path)
        self._slot_save(path)

    def _slot_confirm_scope(self):
        """明确告知：这里只保存挂点，材质另存为是另一个按钮、另一条路径。"""
        return messagebox.askyesno(L("slot_save_title"), L("slot_save_scope_body"))

    # ── matplotlib ──────────────────────────────────────────────────

    def _bg_values(self):
        """三档背景的本地化下拉文案。"""
        return [L("bg_" + key) for key in BG_LEVELS]

    def _bg_rgb(self):
        return BG_RGB.get(self._bg_mode.get(), BG_MID)

    def _bg_is_light(self):
        c = self._bg_rgb()
        return (c[0] + c[1] + c[2]) / 3.0 >= 0.5

    def _on_bg_selected(self, _evt=None):
        idx = int(self.bg_combo.current())
        if 0 <= idx < len(BG_LEVELS):
            self._bg_mode.set(BG_LEVELS[idx])
        self._apply_background()

    def _on_grid_toggle(self):
        if self.model is None:
            self.canvas.draw_idle()
            return
        self._redraw()

    def _apply_background(self):
        if self.ax is None:
            return
        if hasattr(self, "bg_combo"):
            self.bg_combo.current(BG_LEVELS.index(self._bg_mode.get()))
        c = self._bg_rgb()
        self.fig.patch.set_facecolor(c)
        self.ax.set_facecolor(c)
        if self.model is not None:
            self._redraw()
        else:
            self.canvas.draw_idle()

    def _init_plot(self):
        self.fig = Figure(figsize=(7, 7), dpi=100)
        self.fig.patch.set_facecolor(self._bg_rgb())
        self.ax = self.fig.add_subplot(111, projection="3d")
        self.ax.set_proj_type("ortho")
        self.ax.axis("off")
        self.ax.set_facecolor(self._bg_rgb())
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.view_frame)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self._zoom = 1.0
        self.canvas.mpl_connect("scroll_event", self._on_scroll)
        self.canvas.mpl_connect("button_release_event", self._on_view_changed)
        self.canvas.mpl_connect("resize_event", self._on_canvas_resize)
        self.canvas.mpl_connect("button_press_event", self._on_canvas_press)
        self.canvas.mpl_connect("button_release_event", self._on_canvas_click)
        self.ax.view_init(elev=30, azim=-60)

    def _on_view_changed(self, event):
        if self.model is not None and event.inaxes is self.ax:
            self._redraw()

    def _on_canvas_resize(self, _event):
        """resize 可能在 _init_plot 之前就触发（Tk 启动序列），此时 _skel_lc 还不存在。"""
        if self.model is None or not getattr(self, "_plots_ready", False):
            return
        if self._game_cull.get():
            self._redraw()

    def _on_scroll(self, event):
        if self.model is None or event.inaxes is not self.ax:
            return
        self._zoom *= 1.12 if event.step > 0 else 1 / 1.12
        self._sync_zoom_combo()
        self._apply_limits()
        self._redraw()

    # ── 加载 ────────────────────────────────────────────────────────

    def _open(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("ft_bms"), "*.bms")])
        if not path:
            return
        self.load(path)

    def _export_group(self):
        if self.model is None:
            messagebox.showwarning(L("title"), L("export_no_model"))
            return
        m = self.model
        if self._grp_by_mat.get():
            groups = ([g for g in range(m.ngroups) if m.groups[g][1] in self._sel_mats]
                      if self._sel_mats else None)
            tag = "+".join(f"mat{x}" for x in sorted(self._sel_mats)) or "all"
        else:
            groups = sorted(self._sel_groups) if self._sel_groups else None
            tag = "+".join(f"grp{x}" for x in sorted(self._sel_groups)) or "all"
        if groups is None and not messagebox.askyesno(
                L("title"), L("export_nosel_confirm", n=m.ngroups)):
            return
        base = os.path.splitext(m._src)[0]
        default = f"{base}.{tag}.json"
        path = filedialog.asksaveasfilename(
            title=L("dlg_export_title"), defaultextension=".json",
            initialfile=os.path.basename(default),
            filetypes=[(L("ft_json"), "*.json")])
        if not path:
            return
        try:
            export_groups_json(m, path, groups=groups)
            obj_path = os.path.splitext(path)[0] + ".obj"
            groups_json_to_obj(path, obj_path)
        except Exception as e:
            messagebox.showerror(L("export_fail_title"), L("export_fail_body", e=e))
            return
        n = len(groups) if groups is not None else m.ngroups
        messagebox.showinfo(L("title"), L("export_done", n=n, path=path))

    def _export_bone(self):
        if self.model is None:
            messagebox.showwarning(L("title"), L("export_no_model"))
            return
        if not self._sel_bones:
            messagebox.showwarning(L("title"), L("export_bone_empty"))
            return
        m = self.model
        bones = sorted(self._sel_bones)
        tag = "+".join(m.bone_names[b] for b in bones)
        base = os.path.splitext(m._src)[0]
        default = f"{base}.{tag}.json"
        path = filedialog.asksaveasfilename(
            title=L("dlg_bone_title"), defaultextension=".json",
            initialfile=os.path.basename(default),
            filetypes=[(L("ft_json"), "*.json")])
        if not path:
            return
        try:
            export_bones_json(m, path, bones=bones)
            obj_path = os.path.splitext(path)[0] + ".obj"
            groups_json_to_obj(path, obj_path)
        except Exception as e:
            messagebox.showerror(L("export_fail_title"), L("export_fail_body", e=e))
            return
        messagebox.showinfo(L("title"), L("export_done", n=1, path=path))

    def _on_grp_by_mat(self, _evt=None):
        self._populate_grp_tree()
        self._redraw()

    def _populate_grp_tree(self):
        self.grp_tree.delete(*self.grp_tree.get_children())
        if self.model is None:
            return
        m = self.model
        self._grp_iid = {}
        # 行全部重建 ⇒ 上次同步写入的 iid 已失效，必须重新同步
        self._mat_synced_iid = None
        by_mat = self._grp_by_mat.get()
        self.grp_tree.heading("g", text=L("col_mat") if by_mat else L("col_grp"))

        def tex_label(mid):
            tex = m.tex_names[mid] if 0 <= mid < len(m.tex_names) else ""
            lumi_mats = getattr(m, "lumi_mats", None)
            if (lumi_mats is not None and 0 <= mid < len(lumi_mats)
                    and bool(lumi_mats[mid])):
                lumi = (m.tex_lumi_names[mid]
                        if 0 <= mid < len(getattr(m, "tex_lumi_names", ()))
                        else "")
                return "[lumi] " + (lumi or tex)
            mask = getattr(m, "mask_lumi_mats", None)
            if (mask is not None and 0 <= mid < len(mask)
                    and bool(mask[mid])):
                lumi = (m.tex_lumi_names[mid]
                        if 0 <= mid < len(getattr(m, "tex_lumi_names", ()))
                        else "")
                return "[mask-lumi] " + (lumi or tex)
            return tex

        if not by_mat:
            for g in range(m.ngroups):
                grp = m.groups[g]
                ntri = int((m.Tg == g).sum())
                mid = grp[1]
                tex = tex_label(mid)
                shader = (m.shaders[mid] if 0 <= mid < len(m.shaders)
                          else (m.shader_families[mid]
                                if 0 <= mid < len(getattr(m, "shader_families", ()))
                                else ""))
                iid = f"g{g}"
                self._grp_iid[g] = iid
                c = GROUP_COLORS[g % len(GROUP_COLORS)]
                self.grp_tree.tag_configure(iid, background=_hex(c), foreground="white")
                self.grp_tree.insert("", "end", iid=iid,
                                     values=(f"grp{g}", ntri, tex, shader),
                                     tags=(iid,))
        else:
            mat_ids = sorted({m.groups[g][1] for g in range(m.ngroups)})
            for mid in mat_ids:
                gs = [g for g in range(m.ngroups) if m.groups[g][1] == mid]
                ntri = sum(int((m.Tg == g).sum()) for g in gs)
                tex = tex_label(mid)
                shader = (m.shaders[mid] if 0 <= mid < len(m.shaders)
                          else (m.shader_families[mid]
                                if 0 <= mid < len(getattr(m, "shader_families", ()))
                                else ""))
                iid = f"m{mid}"
                self._grp_iid[mid] = iid
                c = GROUP_COLORS[mid % len(GROUP_COLORS)]
                self.grp_tree.tag_configure(iid, background=_hex(c), foreground="white")
                self.grp_tree.insert("", "end", iid=iid,
                                     values=(f"mat{mid}", ntri, tex, shader),
                                     tags=(iid,))

    def _on_grp_select(self, _evt=None):
        sel = self.grp_tree.selection()
        if not sel:
            return
        if self._grp_by_mat.get():
            self._sel_mats = {int(i[1:]) for i in sel if i.startswith("m")}
        else:
            self._sel_groups = {int(i[1:]) for i in sel if i.startswith("g")}
        self._mode.set("group")
        self._redraw()
        # 组表 → 材质块选择器联动：按材质视图点行 m<N> 直接跳到第 N 块；
        # 程序反向联动时 _mat_sync_guard 防递归。
        if (self._grp_by_mat.get() and self._mat_panel.winfo_manager()
                and self._mats is not None and self._sel_mats
                and not getattr(self, "_mat_sync_guard", False)):
            self._set_mat_block(max(self._sel_mats))

    # ── 二期：BSA 动画播放 ──────────────────────────────────────────

    def _build_playback_bar(self):
        bar = ttk.Frame(self.root, padding=(6, 3))
        bar.pack(side="bottom", fill="x")
        self.btn_play = ttk.Button(bar, text=L("anim_play"), width=9,
                                   command=self._toggle_play)
        self.btn_play.pack(side="left", padx=(0, 4))
        self.btn_stop = ttk.Button(bar, text=L("anim_stop"), width=6,
                                   command=self._stop_play)
        self.btn_stop.pack(side="left", padx=(0, 8))
        self.frame_slider = ttk.Scale(bar, from_=0, to=0, orient="horizontal",
                                      command=self._on_slider)
        self.frame_slider.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.frame_label = ttk.Label(bar, text=L("anim_frame", f=0, n=0),
                                     width=14)
        self.frame_label.pack(side="left", padx=(0, 6))
        self.lbl_fps = ttk.Label(bar, text=L("anim_fps"))
        self.lbl_fps.pack(side="left")
        self.fps_var = tk.IntVar(value=30)
        self.fps_spin = ttk.Spinbox(bar, from_=1, to=60, width=4,
                                    textvariable=self.fps_var,
                                    command=self._on_fps)
        self.fps_spin.pack(side="left", padx=(2, 6))
        self.loop_var = tk.BooleanVar(value=True)
        self.chk_loop = ttk.Checkbutton(bar, text=L("anim_loop"),
                                        variable=self.loop_var)
        self.chk_loop.pack(side="left")

    def _enable_playbar(self, fc):
        self.btn_play.state(["!disabled"])
        self.btn_stop.state(["!disabled"])
        self.frame_slider.configure(to=max(0, fc - 1), state="normal")
        self.fps_spin.state(["!disabled"])
        self.chk_loop.state(["!disabled"])

    def _disable_playbar(self):
        self.btn_play.state(["disabled"])
        self.btn_stop.state(["disabled"])
        self.frame_slider.configure(to=0, state="disabled")
        self.fps_spin.state(["disabled"])
        self.chk_loop.state(["disabled"])
        self.frame_label.configure(text=L("anim_frame", f=0, n=0))

    def _open_bsa(self):
        if self.model is None:
            messagebox.showwarning(L("title"), L("bsa_no_model"))
            return
        if not getattr(self.model, "is_bma", True):
            messagebox.showwarning(L("title"), L("bsa_no_model"))
            return
        path = filedialog.askopenfilename(
            title=L("dlg_bsa_title"), filetypes=[(L("ft_bsa"), "*.bsa")])
        if not path:
            return
        self._load_bsa(path)

    def _load_bsa(self, path):
        if not getattr(self.model, "is_bma", True):
            messagebox.showwarning(L("title"), L("bsa_no_model"))
            return
        try:
            info = self.model.load_animation(path)
        except Exception as e:
            messagebox.showerror(L("bsa_err_title"), L("bsa_err_body", e=e))
            return
        self._anim_bounds_game = None
        try:
            self._compute_anim_bounds()
        except Exception:                                    # noqa: BLE001
            # 并集盒只是镜头稳定优化；算不出来就退回逐帧包围盒，不能阻止 BSA 加载。
            self._anim_bounds_game = None
        self._anim_fi = 0
        try:
            self._suppress_slider = True
            self.frame_slider.set(0)
        finally:
            self._suppress_slider = False
        self._enable_playbar(info["frame_count"])
        try:
            self._apply_anim_frame()
        except Exception as e:
            messagebox.showerror(L("bsa_err_title"),
                                 L("bsa_err_body", e=e))
        warn = info["warn"]
        bsa_info = L("bsa_status", vhi=info["version_hi"], vlo=info["version_lo"],
                     fc=info["frame_count"], bc=info["bone_count"])
        if warn:
            self.status_var.set(bsa_info + "  ⚠ " + warn)
        else:
            self.status_var.set(bsa_info)

    def _compute_anim_bounds(self):
        """一次性遍历全部动画帧，缓存“顶点 ∪ 关节”的并集盒（游戏坐标）。"""
        m = self.model
        if m is None or m.anim_quats is None or m.anim_fc <= 0:
            self._anim_bounds_game = None
            return None
        lo = np.full(3, np.inf, dtype=np.float64)
        hi = np.full(3, -np.inf, dtype=np.float64)
        for fi in range(m.anim_fc):
            res = m.skin_frame(fi)
            if res is None:
                continue
            V, J = res
            U = np.concatenate([V, J], axis=0)
            U = U[np.isfinite(U).all(axis=1)]
            if len(U):
                lo = np.minimum(lo, U.min(axis=0))
                hi = np.maximum(hi, U.max(axis=0))
        if not (np.isfinite(lo).all() and np.isfinite(hi).all()):
            self._anim_bounds_game = None
            return None
        self._anim_bounds_game = (lo, hi)
        return self._anim_bounds_game

    def _stable_anim_bounds(self):
        """动画并集盒的显示坐标中心 + 最大跨度；没有动画时返回 None。"""
        if (self._anim_bounds_game is None or self.model is None
                or self.model.anim_quats is None):
            return None
        lo, hi = self._anim_bounds_game
        center = (lo + hi) * 0.5
        ext = float(np.max(hi - lo)) or 1.0
        return self._cur_disp(center), ext

    def _anim_bounds_corners(self):
        """并集盒 8 个角（显示坐标），供 `_fit_view` 适配全动画。"""
        if self._anim_bounds_game is None:
            return None
        lo, hi = self._anim_bounds_game
        corners = np.array([[x, y, z]
                            for x in (lo[0], hi[0])
                            for y in (lo[1], hi[1])
                            for z in (lo[2], hi[2])], dtype=np.float64)
        return self._cur_disp(corners)

    def _update_view_bounds(self, D, J):
        """优先用全帧并集盒；没有动画时才用当前帧 D∪J。"""
        sb = self._stable_anim_bounds()
        if sb is not None:
            self._lim_center, self._lim_ext = sb
            return
        U = np.concatenate([D, J], axis=0)
        self._lim_center = (U.min(axis=0) + U.max(axis=0)) / 2.0
        self._lim_ext = float(np.ptp(U, axis=0).max()) or 1.0

    def _apply_anim_frame(self):
        """按当前帧重算蒙皮顶点 + 骨架关节，刷新网格几何。"""
        if self.model is None or self.model.anim_quats is None:
            return
        res = self.model.skin_frame(self._anim_fi)
        if res is None:
            return
        V_skin, J_anim = res
        self._cur_V = V_skin
        self._cur_joints = J_anim
        self._cur_NRM = self.model._anim_normals
        # 重建几何 + 每帧视野适配（重算 limits；滚轮缩放仍生效）——向量化，避免逐三角 python 循环
        m = self.model
        D = self._cur_disp(self._cur_V)
        self._tris_disp = D[self._tri_idx]
        self._mesh_pc.set_verts(self._tris_disp)
        self._face_norm = self._compute_face_normals()
        # 骨架线：向量化
        jd = self._cur_disp(self._cur_joints)
        self._skel_lc.set_segments(jd[self._skel_pairs])
        # 动画视野适配：有全帧并集盒时用它，播放/拖帧都不再动镜头；
        # 只有没有并集盒（无动画/异常）才退回当前帧 D∪jd。
        self._update_view_bounds(D, jd)
        self._apply_limits()
        self.frame_label.configure(
            text=L("anim_frame", f=self._anim_fi, n=self.model.anim_fc))
        # 设滑块值会触发其 command(_on_slider) → 再进入本函数造成递归，
        # 用 _suppress_slider 阻止重入（修复：选择 BSA 即闪退）。
        try:
            self._suppress_slider = True
            self.frame_slider.set(self._anim_fi)
        finally:
            self._suppress_slider = False
        # 动画会改变几何面法线和存储法线方向，逐帧同步更新明暗与剔除。
        self._redraw()

    def _on_slider(self, _evt=None):
        if getattr(self, "_suppress_slider", False):
            return
        if self.model is None or self.model.anim_quats is None:
            return
        if self._playing:
            self._stop_play()
        val = int(round(float(self.frame_slider.get())))
        self._anim_fi = max(0, min(val, self.model.anim_fc - 1))
        self._apply_anim_frame()

    def _on_fps(self):
        # fps 仅影响播放速率；已播帧不重置
        if self._playing:
            self._stop_play()
            self._toggle_play()

    def _toggle_play(self):
        if self.model is None or self.model.anim_quats is None:
            return
        if self._playing:
            self._stop_play()
            return
        self._playing = True
        self.btn_play.configure(text=L("anim_pause"))
        self._play_step()

    def _play_step(self):
        if not self._playing or self.model is None:
            return
        fc = self.model.anim_fc
        if self._anim_fi >= fc - 1:
            if self.loop_var.get():
                self._anim_fi = 0
            else:
                self._stop_play()
                return
        else:
            self._anim_fi += 1
        self._apply_anim_frame()
        try:
            fps = max(1, int(self.fps_var.get()))
        except Exception:
            fps = 30
        interval = int(1000.0 / fps)
        self._anim_timer = self.root.after(interval, self._play_step)

    def _stop_play(self):
        self._playing = False
        if self._anim_timer is not None:
            try:
                self.root.after_cancel(self._anim_timer)
            except Exception:
                pass
            self._anim_timer = None
        if hasattr(self, "btn_play"):
            self.btn_play.configure(text=L("anim_play"))

    def load(self, path):
        try:
            model = Model(path)
        except ValueError as e:
            messagebox.showerror(L("err_not_bma_title"), str(e))
            return
        except Exception as e:
            messagebox.showerror(L("err_read_title"), L("err_read_body", e=e))
            return
        if not self._confirm_discard_material_preview():
            return
        self.model = model
        self._is_bma = bool(getattr(model, "is_bma", True))
        # BMS：静态网格没有骨架/BSA/材质编辑器；只保留组/材质表与渲染。
        if not self._is_bma:
            self._approx_mat.set(False)
            self._mat_panel.grid_remove()
            self.lbl_approx_warning.grid_remove()
            self._mats = None
            self._slot_mode.set(False)
            self._slot_panel.grid_remove()
            self._show_skel.set(False)
            if self._mode.get() == "bone":
                self._mode.set("texture")
            self._set_side_aux(grp=True, bone=False, export_bone=False)
        elif not self._approx_mat.get() and not self._slot_mode.get():
            self._set_side_aux(grp=True, bone=True, export_bone=True)
        for key, rb in self._mode_radios:
            rb.state(["disabled"] if (not self._is_bma and key == "bone")
                     else ["!disabled"])
        self.chk_approx_material.state(
            ["!disabled"] if self._is_bma else ["disabled"])
        self.btn_open_bsa.state(
            ["!disabled"] if self._is_bma else ["disabled"])
        self.chk_skel.state(
            ["!disabled"] if self._is_bma else ["disabled"])
        self.chk_slot.state(
            ["!disabled"] if self._is_bma else ["disabled"])
        self.btn_export_bone.state(
            ["!disabled"] if self._is_bma else ["disabled"])
        self._sel_bone = -1
        self._sel_bones = set()
        self._sel_groups = set()
        self._sel_mats = set()
        self._zoom = 1.0
        self._sync_zoom_combo()
        self._perm = np.array([0, 1, 2])
        # 重置动画状态
        self._stop_play()
        self._anim_bounds_game = None
        self._cur_V = model.V
        self._cur_joints = model.joints
        self._cur_NRM = model.NRM
        self._anim_fi = 0
        self._disable_playbar()
        self._build_mesh_collection()
        self._populate_grp_tree()
        self._populate_tree()
        self._set_view("iso")
        self._apply_limits()
        self._redraw()
        tex = model.tex_name or L("tex_none")
        self.status_var.set(L("status_loaded", name=os.path.basename(path),
                              bones=model.nbone, verts=model.nvert,
                              tris=model.ntris, groups=model.ngroups, tex=tex))
        self._mat_path = path
        if self._approx_mat.get():
            self._mat_load(path)
        else:
            self._mats = None
            self._set_status(self._mat_status)

    def _mat_family_widgets(self):
        """按快捷三族启用/置灰旧字段（22 族走动态区）。

        - spec-only（texSpecular / texEnv / cSpecular / cEnv）：仅【有 spec】可编辑；
        - lumi-only（texLumiMap）：仅【自发光 lumi】可编辑。

        置灰 **不清空值**：切族再切回来时路径仍在，用户实测这是期望行为
        （清空会导致回切被 mat_need_texspec / mat_need_texlumi 拦下、还得重打一遍）。
        `StringVar.set()` 在 disabled 状态下依然生效，所以程序填值不受影响。
        """
        if getattr(self, "_m_partial_mode", False):
            return
        fam = self._m_shader.get()
        pbr = self._legacy_group(self._m_family_key.get()) == "pbr"
        for w in (self._m_texs_entry, self._m_texe_entry):
            w.configure(state="normal" if fam == "spec" else "disabled")
        spec_state = "normal" if (fam == "spec" or pbr) else "disabled"
        for w in self._m_spec_entries:
            w.configure(state=spec_state)
        for w in self._m_env_entries:
            w.configure(state="normal" if fam == "spec" else "disabled")
        self._m_texl_entry.configure(state="normal" if fam == "lumi" else "disabled")

    LEGACY_KEYS = {"k_specularenvspecmask", "k_diffuse", "k_diffuselumi",
                   "k_diffuseomnibump"}
    TIP_KEYS = {
        "lbl_tex_diffuse", "lbl_tex_specular", "lbl_tex_env",
        "lbl_tex_lumi", "lbl_tex_normal", "lbl_c_lum", "lbl_c_diff",
        "lbl_c_spec", "lbl_c_env", "lbl_fshadow",
        "lbl_alpha_ref", "lbl_blend", "lbl_opacity", "lbl_flags",
        "chk_two_sided", "chk_write_depth", "chk_opacity_anim",
        "chk_texgen_anim", "lbl_opacity_curve",
    }

    @staticmethod
    def _legacy_group(key):
        return {"k_specularenvspecmask": "spec",
                "k_diffuse": "diffuse",
                "k_diffuselumi": "lumi",
                "k_diffuseomnibump": "pbr"}.get(key)

    def _legacy_block(self):
        if self._mats is None:
            return False
        i = self._mat_sel.get()
        if not 0 <= i < len(self._mats.blocks):
            return False
        b = self._mats.blocks[i]
        return (b.native_family or b.shader) in self.LEGACY_KEYS

    def _apply_family_visibility(self):
        """三常用族显示旧快捷字段；其余族显示 22 族动态参数区。"""
        legacy = not getattr(self, "_m_partial_mode", False)
        for w in getattr(self, "_m_legacy_widgets", ()):
            (w.grid if legacy else w.grid_remove)()
        if legacy:
            self._m_dyn.grid_remove()
            pbr = self._legacy_group(self._m_family_key.get()) == "pbr"
            for key in ("lbl_tex_specular", "lbl_tex_env", "lbl_tex_lumi"):
                for w in self._m_tex_widgets[key]:
                    (w.grid_remove if pbr else w.grid)()
            for w in (self._m_texn_label, self._m_texn_entry):
                (w.grid if pbr else w.grid_remove)()
            cenv_lbl, cenv_ents = self._m_c_widgets["lbl_c_env"]
            for w in (cenv_lbl, *cenv_ents):
                (w.grid_remove if pbr else w.grid)()
        else:
            self._m_dyn.grid()

    def _on_shader_compat(self):
        """隐藏的三族单选项仍可被旧测试/脚本驱动，映射回 22 族下拉。"""
        if getattr(self, "_m_shader_guard", False):
            return
        key = {"spec": "k_specularenvspecmask",
               "diffuse": "k_diffuse",
               "lumi": "k_diffuselumi"}.get(self._m_shader.get())
        if key is None or key == self._m_family_key.get():
            return
        self._m_family_key.set(key)
        # 旧脚本/旧单选项只切换族，不覆盖用户已填的路径。
        self._on_family_selected(populate=False)

    def _param_tip(self, widget, key):
        _HoverTip(widget, lambda: param_doc(key, lang.current))
        return widget

    def _header_tip(self, widget, key):
        _HoverTip(widget, lambda: header_doc(key, lang.current))
        return widget

    def _update_family_desc(self):
        if hasattr(self, "_m_family_desc"):
            self._m_family_desc.set(
                family_doc(self._m_family_key.get(), lang.current))

    def _on_quick_family(self):
        key = {"diffuse": "k_diffuse",
               "spec": "k_specularenvspecmask",
               "lumi": "k_diffuselumi",
               "pbr": "k_diffuseomnibump"}.get(self._m_quick.get())
        if key:
            self._m_family_key.set(key)
            self._on_family_selected()

    def _on_family_selected(self, populate=True):
        key = self._m_family_key.get()
        if key not in getattr(self, "_mat_families", ()):
            key = "k_diffuse"
            self._m_family_key.set(key)
        self._m_quick.set({"k_diffuse": "diffuse",
                           "k_specularenvspecmask": "spec",
                           "k_diffuselumi": "lumi",
                           "k_diffuseomnibump": "pbr"}.get(key, ""))
        self._update_family_desc()
        legacy = self._legacy_group(key)
        native = ""
        if self._mats is not None and 0 <= self._mat_sel.get() < self._mats.mat_count:
            b0 = self._mats.blocks[self._mat_sel.get()]
            native = b0.native_family or b0.shader
        three = {"k_specularenvspecmask", "k_diffuse", "k_diffuselumi"}
        quick_cross = (key == "k_diffuseomnibump"
                       or (key in three and native in three))
        # 当前块不是同一快捷族时，即使下拉选到快捷族也用动态表单：跨族转换
        # 绝不能走 apply_panel 的粗粒度同名判断（会把旧 shader 当目标族）。
        use_legacy = legacy is not None and quick_cross
        if not use_legacy:
            self._m_partial_mode = True
            self._apply_family_visibility()
            if self._mats is not None and 0 <= self._mat_sel.get() < self._mats.mat_count:
                b = self._mats.blocks[self._mat_sel.get()]
                base = b.with_shader(key, self._mats.version)
                self._mat_header_show(base.shader_params)
                self._mat_rebuild_dynamic(base)
            return
        self._m_partial_mode = False
        self._m_shader_guard = True
        self._m_shader.set(legacy)
        self._m_shader_guard = False
        self._apply_family_visibility()
        if populate and self._mats is not None and 0 <= self._mat_sel.get() < self._mats.mat_count:
            b = self._mats.blocks[self._mat_sel.get()]
            base = b.with_shader(key, self._mats.version)
            self._mat_header_show(base.shader_params)
            self._mat_legacy_fields(base)
            # 旧三族面板的“置灰不清值”契约：切走再切回时保留
            # texSpecular/texEnv/texLumiMap 的按块记忆。
            memo = self._mat_family_memo.get(
                self._mat_sel.get(),
                (self._m_texs.get(), self._m_texe.get(), self._m_texl.get()))
            if legacy == "spec":
                ts = base.get_tex("texSpecular") or memo[0]
                te = base.get_tex("texEnv") or memo[1]
                tl = memo[2]
            else:
                ts, te = memo[0], memo[1]
                tl = ((base.get_tex("texLumiMap") or memo[2])
                      if legacy == "lumi" else memo[2])
            self._m_texs.set(ts)
            self._m_texe.set(te)
            self._m_texl.set(tl)
            self._mat_family_memo[self._mat_sel.get()] = (ts, te, tl)
        self._mat_family_widgets()

    def _mat_legacy_fields(self, base):
        """把目标族块填进三常用族的旧快捷字段。"""
        self._m_texd.set(base.get_tex("texDiffuse"))
        self._m_texs.set(base.get_tex("texSpecular"))
        self._m_texe.set(base.get_tex("texEnv"))
        self._m_texl.set(base.get_tex("texLumiMap"))
        self._m_texn.set(base.get_tex("texNormal"))
        for var, v in zip(self._m_lum, base.get_floats4("cLuminosity", (1, 1, 1, 1))):
            var.set(f"{float(v):.9g}")
        for var, v in zip(self._m_diff, base.get_floats4("cDiffuse", (1, 1, 1, 1))):
            var.set(f"{float(v):.9g}")
        for var, v in zip(self._m_spec, base.get_floats4("cSpecular", (0.6, 0.6, 0.6, 0.6))):
            var.set(f"{float(v):.9g}")
        for var, v in zip(self._m_envv, base.get_floats4("cEnv", (1, 1, 1, 1))):
            var.set(f"{float(v):.9g}")
        try:
            self._m_shadow.set(f"{base.get_float('fShadowTransp', 1.0):.9g}")
        except Exception:                                    # noqa: BLE001
            self._m_shadow.set("1.0")
        try:
            from bma_material_edit import get_shader_dword_floats
            for var, v in zip(self._m_d9,
                              get_shader_dword_floats(base.shader_params)):
                var.set(f"{float(v):.9g}")
        except Exception:                                    # noqa: BLE001
            pass

    def _mat_header_show(self, params):
        """把当前材质块的 57B 固定头填进头部参数区。"""
        from bma_material_edit import (
            get_alpha_ref, get_blend_mode, get_material_flags,
            get_opacity, get_opacity_curve, is_two_sided,
            opacity_anim_enabled, texgen_anim_enabled, writes_depth)
        try:
            flags = get_material_flags(params)
            self._m_hdr_alpha.set(str(get_alpha_ref(params)))
            self._m_hdr_blend.set(str(get_blend_mode(params)))
            self._m_hdr_opacity.set(str(get_opacity(params)))
            self._m_hdr_flags.set(f"0x{flags:08X}")
            self._m_hdr_two.set(is_two_sided(params))
            self._m_hdr_depth.set(writes_depth(params))
            self._m_hdr_oanim.set(opacity_anim_enabled(params))
            self._m_hdr_tanim.set(texgen_anim_enabled(params))
            self._m_hdr_curve.set(",".join(
                f"{float(v):.9g}" for v in get_opacity_curve(params)))
        except Exception:                                    # noqa: BLE001
            pass

    def _collect_header_params(self, base_params):
        """把头部参数区的值写回 57B 头；失败返回 None。"""
        from bma_material_edit import (
            get_material_flags, set_alpha_ref, set_blend_mode,
            set_material_flags, set_opacity, set_opacity_curve)
        try:
            p = set_alpha_ref(base_params, int(self._m_hdr_alpha.get()))
            p = set_blend_mode(p, int(self._m_hdr_blend.get()))
            p = set_opacity(p, int(self._m_hdr_opacity.get()))
            flags = get_material_flags(p)
            if self._m_hdr_two.get():
                flags |= 1
            else:
                flags &= ~1
            if self._m_hdr_depth.get():
                flags &= ~4
            else:
                flags |= 4
            if self._m_hdr_oanim.get():
                flags |= 1 << 10
            else:
                flags &= ~(1 << 10)
            if self._m_hdr_tanim.get():
                flags |= 1 << 5
            else:
                flags &= ~(1 << 5)
            p = set_material_flags(p, flags)
            curve = tuple(float(x.strip()) for x in
                          self._m_hdr_curve.get().split(","))
            p = set_opacity_curve(p, curve)
        except (TypeError, ValueError):
            messagebox.showerror(L("mat_family_title"),
                                 L("mat_family_invalid"))
            return None
        return p

    def _mat_rebuild_dynamic(self, base):
        """按 22 族模板重建当前族的内联参数控件。"""
        from bma_material_edit import family_params
        for w in self._m_dyn_inner.winfo_children():
            w.destroy()
        self._m_dyn_rows = []
        self._m_dyn_inner.columnconfigure(1, weight=1)
        for r, (key, vt) in enumerate(family_params(base.shader) or ()):
            lbl = self._param_tip(
                ttk.Label(self._m_dyn_inner, text=key + ": ⓘ"), key)
            lbl.grid(row=r, column=0, sticky="w", padx=(2, 6), pady=1)
            if vt == 6:
                var = tk.StringVar(value=base.get_tex(key))
                ttk.Entry(self._m_dyn_inner, textvariable=var, width=46).grid(
                    row=r, column=1, sticky="we", pady=1)
                self._m_dyn_rows.append((key, vt, var))
            elif vt == 2:
                var = tk.StringVar(value=f"{base.get_float(key, 0.0):.9g}")
                ttk.Entry(self._m_dyn_inner, textvariable=var, width=14).grid(
                    row=r, column=1, sticky="w", pady=1)
                self._m_dyn_rows.append((key, vt, var))
            elif vt in (3, 4):
                vals = (base.get_vec4(key) if vt == 3
                        else base.get_floats4(key, (0.0, 0.0, 0.0, 0.0)))
                sub = ttk.Frame(self._m_dyn_inner)
                sub.grid(row=r, column=1, sticky="w", pady=1)
                vars4 = []
                for j, v in enumerate(vals):
                    vv = tk.StringVar(value=f"{float(v):.9g}")
                    ttk.Entry(sub, textvariable=vv, width=9).grid(
                        row=0, column=j, padx=1)
                    vars4.append(vv)
                self._m_dyn_rows.append((key, vt, vars4))
            elif vt == 5:
                blob = base.get_tg(key, self._mats.version)
                self._param_tip(
                    ttk.Label(self._m_dyn_inner,
                              text=f"{L('mat_family_blob')} {len(blob)}B ⓘ"),
                    key).grid(row=r, column=1, sticky="w")
                self._m_dyn_rows.append((key, vt, None))
        self._m_dyn_canvas.configure(
            scrollregion=self._m_dyn_canvas.bbox("all"))

    def _collect_dynamic_block(self):
        """把内联动态字段收成当前块的目标族 MaterialBlock。"""
        import struct
        from bma_material_edit import MaterialBlock
        target = self._m_family_key.get()
        b = self._mats.blocks[self._mat_sel.get()]
        native = b.native_family or b.shader
        target_shader = b.shader if target == native else target
        try:
            base = b.with_shader(target_shader, self._mats.version)
            entries = dict(base.entries)
            for key, vt, payload in self._m_dyn_rows:
                if vt == 6:
                    entries[key] = payload.get().strip()
                elif vt == 2:
                    entries[key] = float(payload.get())
                elif vt == 3:
                    entries[key] = struct.pack(
                        "<4f", *(float(v.get()) for v in payload))
                elif vt == 4:
                    entries[key] = tuple(float(v.get()) for v in payload)
                # vt == 5 只读，保留 base 的值
        except (TypeError, ValueError, struct.error):
            messagebox.showerror(L("mat_family_title"),
                                 L("mat_family_invalid"))
            return None
        params = self._collect_header_params(base.shader_params)
        if params is None:
            return None
        return MaterialBlock(target_shader, params, entries)

    def _dynamic_values(self):
        out = []
        for key, vt, payload in self._m_dyn_rows:
            if vt == 2:
                out.append((key, vt, float(payload.get())))
            elif vt == 3:
                import struct
                out.append((key, vt, struct.pack(
                    "<4f", *(float(v.get()) for v in payload))))
            elif vt == 4:
                out.append((key, vt, tuple(float(v.get()) for v in payload)))
        return out

    def _commit_dynamic(self, blocks):
        from bma_material_edit import build_block
        raw = b"".join(build_block(b, self._mats.version) for b in blocks)
        self._mats.blocks = blocks
        self.model._material_raw = raw
        self.model._parse_materials(raw, self._mat_path)
        self._redraw()
        self._mat_show(self._mat_sel.get())

    def _mat_apply_dynamic(self):
        new_block = self._collect_dynamic_block()
        if new_block is None:
            return
        blocks = list(self._mats.blocks)
        sel = self._mat_sel.get()
        blocks[sel] = new_block
        if self._mat_all.get():
            vals = self._dynamic_values()
            for i, b in enumerate(blocks):
                if i == sel:
                    continue
                nb = b.with_shader(b.shader, self._mats.version)
                for key, vt, value in vals:
                    if nb.has_entry(key):
                        nb.set(key, value)
                blocks[i] = nb
        self._commit_dynamic(blocks)
        self._set_status(
            self._mat_status,
            lambda s=new_block.shader: (
                L("mat_loaded_block", i=sel + 1, n=len(blocks), shader=s)
                + " | " + L("mat_family_scope")))

    def _collect_pbr_block(self):
        """PBR 常用族 k_diffuseomnibump 的快捷字段 → 材质块。"""
        from bma_material_edit import MaterialBlock, set_shader_dword_floats
        try:
            lum = tuple(float(v.get()) for v in self._m_lum)
            diff = tuple(float(v.get()) for v in self._m_diff)
            spec = tuple(float(v.get()) for v in self._m_spec)
            shadow = float(self._m_shadow.get())
            d9 = tuple(float(v.get()) for v in self._m_d9)
            b = self._mats.blocks[self._mat_sel.get()]
            base = b.with_shader("k_diffuseomnibump", self._mats.version)
            entries = dict(base.entries)
            entries["texDiffuse"] = self._m_texd.get().strip()
            entries["texNormal"] = self._m_texn.get().strip()
            entries["cLuminosity"] = lum
            entries["cDiffuse"] = diff
            entries["cSpecular"] = spec
            entries["fShadowTransp"] = shadow
            params = set_shader_dword_floats(base.shader_params, d9)
        except (TypeError, ValueError):
            messagebox.showerror(L("mat_family_title"),
                                 L("mat_family_invalid"))
            return None
        params = self._collect_header_params(params)
        if params is None:
            return None
        return MaterialBlock("k_diffuseomnibump", params, entries)

    def _pbr_scope(self, blocks, sel, new_block):
        if not self._mat_all.get():
            return
        vals = [("cLuminosity", new_block.get("cLuminosity")),
                ("cDiffuse", new_block.get("cDiffuse")),
                ("cSpecular", new_block.get("cSpecular")),
                ("fShadowTransp", new_block.get("fShadowTransp"))]
        for i, b in enumerate(blocks):
            if i == sel:
                continue
            nb = b.with_shader(b.shader, self._mats.version)
            for key, value in vals:
                if value is not None and nb.has_entry(key):
                    nb.set(key, value)
            blocks[i] = nb

    def _mat_apply_pbr(self):
        new_block = self._collect_pbr_block()
        if new_block is None:
            return
        blocks = list(self._mats.blocks)
        sel = self._mat_sel.get()
        blocks[sel] = new_block
        self._pbr_scope(blocks, sel, new_block)
        self._commit_dynamic(blocks)
        self._set_status(
            self._mat_status,
            lambda s=new_block.shader: (
                L("mat_loaded_block", i=sel + 1, n=len(blocks), shader=s)
                + " | " + L("mat_family_scope")))

    def _mat_saveas_pbr(self):
        new_block = self._collect_pbr_block()
        if new_block is None:
            return
        blocks = list(self._mats.blocks)
        sel = self._mat_sel.get()
        blocks[sel] = new_block
        self._pbr_scope(blocks, sel, new_block)
        out = filedialog.asksaveasfilename(
            defaultextension=".bma", filetypes=[(L("ft_bma"), "*.bma")])
        if not out:
            return
        self._mats.save(out, blocks)
        self._commit_dynamic(blocks)
        self._set_status(
            self._mat_status,
            lambda out=out, s=new_block.shader: (
                os.path.basename(out) + " | "
                + L("mat_loaded_block", i=sel + 1, n=len(blocks), shader=s)
                + " | " + L("mat_family_scope")))

    def _mat_saveas_dynamic(self):
        new_block = self._collect_dynamic_block()
        if new_block is None:
            return
        blocks = list(self._mats.blocks)
        sel = self._mat_sel.get()
        blocks[sel] = new_block
        if self._mat_all.get():
            vals = self._dynamic_values()
            for i, b in enumerate(blocks):
                if i == sel:
                    continue
                nb = b.with_shader(b.shader, self._mats.version)
                for key, vt, value in vals:
                    if nb.has_entry(key):
                        nb.set(key, value)
                blocks[i] = nb
        out = filedialog.asksaveasfilename(
            defaultextension=".bma", filetypes=[(L("ft_bma"), "*.bma")])
        if not out:
            return
        self._mats.save(out, blocks)
        self._commit_dynamic(blocks)
        self._set_status(
            self._mat_status,
            lambda out=out, n=len(blocks), s=new_block.shader: (
                os.path.basename(out) + " | "
                + L("mat_loaded_block", i=sel + 1, n=n, shader=s)
                + " | " + L("mat_family_scope")))

    def _mat_reset_fields(self):
        """材质面板字段复位到中性默认值。

        2026-10-10 修：`_mat_load` 失败早退（UnsupportedBmaError / 无材质块）
        时不清字段 → 面板留着上一个 BMA 的 tex/cLum/shader 值，用户实测
        "开下一个 BMA 材质数据不更新"。原版语料 271/827 个 BMA 解析失败
        （旧版 vt=0x66694478 / 未知 k_* shader），这条路径极易踩。
        每次 `_mat_load` 先复位再填，早退路径留下的就是中性值而不是旧数据。
        """
        self._m_shader_guard = True
        self._m_shader.set("spec")
        self._m_shader_guard = False
        self._m_family_key.set("k_specularenvspecmask")
        self._m_partial_mode = False
        if hasattr(self, "_m_dyn"):
            self._apply_family_visibility()
        for v in (self._m_texd, self._m_texs, self._m_texe, self._m_texl):
            v.set("")
        for vs in (self._m_lum, self._m_diff, self._m_envv):
            for v in vs:
                v.set("1")
        for v in self._m_spec:
            v.set("0.6")
        self._m_shadow.set("1")
        for v in self._m_d9:
            v.set("0")
        self._m_hdr_alpha.set("128")
        self._m_hdr_blend.set("0")
        self._m_hdr_opacity.set("255")
        self._m_hdr_flags.set("0x00000000")
        self._m_hdr_two.set(False)
        self._m_hdr_depth.set(True)
        self._m_hdr_oanim.set(False)
        self._m_hdr_tanim.set(False)
        self._m_hdr_curve.set("0.3,1,0,0,0,0,0")
        # 族专属路径的"保留值"必须**按块**记忆，见 _mat_show。
        # 值 = (texSpecular, texEnv, texLumiMap)。
        self._mat_family_memo = {}

    def _mat_load(self, path):
        """加载该 BMA 的材质参数到面板（不可编辑的 shader 变体 → 只读提示）。"""
        self._mats = None
        self._mat_path = path
        self._set_status(self._mat_status)
        self._mat_reset_fields()          # 先复位：早退不留上一个 BMA 的值
        try:
            from bma_material_edit import load_bma
            mats = load_bma(path)
        except Exception:
            self._set_status(self._mat_status, lambda path=path: (
                L("mat_noedit_title") + "：" + os.path.basename(path)))
            return
        self._mats = mats
        if not mats.blocks:
            self._set_status(self._mat_status, lambda path=path: (
                L("mat_noedit_title") + "：" + os.path.basename(path)))
            return
        # 材质块选择器：count-agnostic 下拉，默认第 0 块
        labels = ["mat %d — %s" % (i, b.shader)
                  for i, b in enumerate(mats.blocks)]
        self._mat_block_combo.configure(values=labels)
        self._mat_block_combo.current(0)
        self._mat_sel.set(0)
        self._mat_show(0)

    def _set_mat_block(self, idx: int):
        """选第 idx 个材质块：同步下拉框 + 字段 + 状态行。"""
        if self._mats is None or not 0 <= idx < self._mats.mat_count:
            return
        self._mat_sel.set(idx)
        self._mat_block_combo.current(idx)
        self._mat_show(idx)
        # 反向联动：按材质视图下把组表选中行指到同一块（3D 同步高亮）。
        #
        # 【2026-10-12 修 freeze】原来用 `_mat_sync_guard` 布尔量 + try/finally
        # 防递归，**假设 selection_set 会同步派发 <<TreeviewSelect>>**。Tk 实际是
        # **异步投递**：handler 返回、guard 已被 finally 清掉之后才派发 ⇒
        #   _on_grp_select → _set_mat_block → selection_set → （事件）→ _on_grp_select …
        # 而 `selection set` 即使目标行**已经是当前选中行**也会再投递一次事件，所以
        # 循环不会自行收敛。每次循环都跑一遍完整光栅化（knight.bma 0.21s/次），
        # 表现就是"切到 mat 表点 mat0 就 freeze"（用户实测；faulthandler 栈：
        # _on_grp_select → _redraw → _push_draw → _refresh_raster_image）。
        #
        # 修法：**幂等写入**——目标行已经是上次同步写入的那一行就不再写，断掉回环。
        # （不是"再查一次 selection()"：那样仍会和用户手动改选中打架。）
        if (self._grp_by_mat.get() and self._mat_panel.winfo_manager()
                and idx in getattr(self, "_grp_iid", {})):
            iid = self._grp_iid[idx]
            if getattr(self, "_mat_synced_iid", None) == iid:
                return
            self._mat_synced_iid = iid
            self.grp_tree.selection_set(iid)

    def _mat_show(self, idx: int):
        """把第 idx 个材质块填进下拉 + 对应族的参数区。"""
        if self._mats is None or not 0 <= idx < self._mats.mat_count:
            return
        mats = self._mats
        b = mats.blocks[idx]
        native = b.native_family or b.shader
        key = native if native in getattr(self, "_mat_families", ()) else "k_diffuse"
        group = self._legacy_group(key)
        use_legacy = group is not None and native in self.LEGACY_KEYS
        self._m_family_key.set(key)
        self._m_quick.set({"k_diffuse": "diffuse",
                           "k_specularenvspecmask": "spec",
                           "k_diffuselumi": "lumi",
                           "k_diffuseomnibump": "pbr"}.get(key, ""))
        self._update_family_desc()
        self._m_partial_mode = not use_legacy
        self._m_shader_guard = True
        self._m_shader.set(group or b.shader_family)
        self._m_shader_guard = False
        base = b if key == native else b.with_shader(key, mats.version)
        self._mat_header_show(base.shader_params)
        if not use_legacy:
            self._mat_rebuild_dynamic(base)
        else:
            self._mat_legacy_fields(base)
            # 保留旧三族面板的“置灰但不清值”记忆
            memo = self._mat_family_memo.get(idx, ("", "", ""))
            if group == "spec":
                ts, te = base.get_tex("texSpecular"), base.get_tex("texEnv")
                tl = memo[2]
            else:
                ts, te = memo[0], memo[1]
                tl = base.get_tex("texLumiMap") if group == "lumi" else memo[2]
            self._m_texs.set(ts)
            self._m_texe.set(te)
            self._m_texl.set(tl)
            self._mat_family_memo[idx] = (ts, te, tl)
        self._apply_family_visibility()
        self._mat_family_widgets()
        self._set_status(self._mat_status, lambda i=idx, n=mats.mat_count, s=b.shader: (
            L("mat_loaded_block", i=i + 1, n=n, shader=s)
            + " | " + L("mat_empty_keeps_orig")))

    def _open_mat_family(self):
        """打开 22 族原生参数对话框（仅当前块）。"""
        if (not self._approx_mat.get() or self._mats is None
                or self.model is None
                or not getattr(self.model, "is_bma", True)):
            return
        MaterialFamilyDialog(self, self._mat_sel.get())

    def _mat_apply(self):
        if not self._approx_mat.get() or self._mats is None or self.model is None:
            return
        if getattr(self, "_m_partial_mode", False):
            self._mat_apply_dynamic()
            return
        if self._legacy_group(self._m_family_key.get()) == "pbr":
            self._mat_apply_pbr()
            return
        from bma_material_edit import (SHADER_DIFFUSE, SHADER_LUMI, SHADER_SPEC,
                                       MaterialBlock, apply_panel, build_block,
                                       missing_texlumi, missing_texspec)
        family = self._m_shader.get()
        target = {"spec": SHADER_SPEC, "lumi": SHADER_LUMI}.get(
            family, SHADER_DIFFUSE)
        try:
            td = self._m_texd.get().strip()
            ts = self._m_texs.get().strip()
            te = self._m_texe.get().strip()   # 空 → 库里的 _DEF_TEX_ENV 兜底
            tl = self._m_texl.get().strip()   # lumi 族的 texLumiMap（转族时必填）
            lum = tuple(float(v.get()) for v in self._m_lum)
            diff = tuple(float(v.get()) for v in self._m_diff)
            spec = tuple(float(v.get()) for v in self._m_spec)
            env = tuple(float(v.get()) for v in self._m_envv)
            shadow = float(self._m_shadow.get())
            d9 = tuple(float(v.get()) for v in self._m_d9)
        except ValueError:
            self._set_status(self._mat_status, lambda: L("mat_invalid_float"))
            return
        mat_ver = self._mats.version      # 按文件版本写 v21 / tg 尺寸
        scope_all = self._mat_all.get()
        sel = self._mat_sel.get()
        # 其余 19 族必须走“族参数…”对话框，避免快捷面板把它们静默改成
        # spec/diffuse/lumi 三族之一。
        if self._mats.blocks[sel].native_family not in (
                SHADER_SPEC, SHADER_DIFFUSE, SHADER_LUMI):
            self._set_status(self._mat_status,
                             lambda: L("mat_family_use_dialog"))
            return
        # 跨族转成 spec/lumi 而没填对应图 ⇒ 拒绝（会写出坏块）
        if missing_texspec(self._mats.blocks, family, sel, ts):
            self._set_status(self._mat_status, lambda: L("mat_need_texspec"))
            return
        if missing_texlumi(self._mats.blocks, family, sel, tl):
            self._set_status(self._mat_status, lambda: L("mat_need_texlumi"))
            return
        blocks = apply_panel(self._mats.blocks, mat_ver, family=family,
                             target=target, scope_all=scope_all, sel_idx=sel,
                             tex_diffuse=td, tex_specular=ts, tex_env=te,
                             c_lum=lum, c_diff=diff, c_spec=spec, c_env=env,
                             shadow=shadow, d9=d9, tex_lumimap=tl)
        hdr = self._collect_header_params(blocks[sel].shader_params)
        if hdr is None:
            return
        blocks[sel] = MaterialBlock(blocks[sel].shader, hdr,
                                    blocks[sel].entries)
        self._mat_family_memo[sel] = (ts, te, tl)   # 写回前登记本块的路径
        raw = b"".join(build_block(b, mat_ver) for b in blocks)
        # 回写 self._mats：不回写的话 _mat_show 读的还是旧 blocks，点完"应用"
        # 面板显示的是应用前的值，连点两次看似无反应（顺带修掉的缺陷）。
        self._mats.blocks = blocks
        self.model._material_raw = raw
        self.model._parse_materials(raw, self._mat_path)
        self._redraw()
        self._mat_show(sel)               # 刷新面板字段（当前块）
        n = len(blocks) if scope_all else 1
        self._set_status(self._mat_status, lambda i=sel, nn=len(blocks),
                         s=blocks[sel].shader, n=n: (
            L("mat_loaded_block", i=i + 1, n=nn, shader=s)
            + " | " + L("mat_applied_scope", n=n)))

    def _mat_reset(self):
        if not self._approx_mat.get() or self.model is None:
            return
        self.model._material_raw = self.model._orig_material_raw
        self.model._parse_materials(self.model._orig_material_raw, self._mat_path)
        self._redraw()
        # 面板完整刷回：直接复用 _mat_load（重读磁盘原始材质段并回填 shader 单选、
        # 3 贴图路径、cLuminosity/cDiffuse/cSpecular/cEnv、fShadowTransp、DWORD9-12、
        # 状态行），避免只刷 texDiffuse 导致其余控件停留在编辑前的值。
        if self._mat_path:
            keep = self._mat_sel.get()
            self._mat_load(self._mat_path)
            self._set_mat_block(keep)      # 保持当前选中的块

    def _mat_saveas(self):
        if not self._approx_mat.get() or self._mats is None:
            return
        if getattr(self, "_m_partial_mode", False):
            self._mat_saveas_dynamic()
            return
        if self._legacy_group(self._m_family_key.get()) == "pbr":
            self._mat_saveas_pbr()
            return
        from bma_material_edit import (SHADER_DIFFUSE, SHADER_LUMI, SHADER_SPEC,
                                       MaterialBlock, apply_panel,
                                       missing_texlumi, missing_texspec)
        family = self._m_shader.get()
        target = {"spec": SHADER_SPEC, "lumi": SHADER_LUMI}.get(
            family, SHADER_DIFFUSE)
        # self._mats.data 是开启材质模式时的文件快照。若此后用挂点编辑器存过
        # slot，快照就是旧的，直接拼回去会【冲掉挂点改动】。落盘前重读一次磁盘。
        # 注：类名是 BmaMaterials，入口是 load_bma(path)（旧代码写 Materials(src)
        # 每次都 ImportError 被下面 except 吞掉，这段保护从未生效过）。
        # 重读必须在**算目标块之前**——旧代码先算 blocks 再重读，
        # 重读换掉的 self._mats 就和 blocks 对不上了。
        try:
            src = self.model._src if self.model is not None else None
            if src and os.path.exists(src):
                from bma_material_edit import load_bma
                fresh = load_bma(src)
                if fresh.data != self._mats.data:
                    self._mats = fresh
                    self._mat_load(src)
        except Exception:                                       # noqa: BLE001
            pass                                                # 读失败就用旧快照
        try:
            td = self._m_texd.get().strip()
            ts = self._m_texs.get().strip()
            te = self._m_texe.get().strip()
            tl = self._m_texl.get().strip()
            lum = tuple(float(v.get()) for v in self._m_lum)
            diff = tuple(float(v.get()) for v in self._m_diff)
            spec = tuple(float(v.get()) for v in self._m_spec)
            env = tuple(float(v.get()) for v in self._m_envv)
            shadow = float(self._m_shadow.get())
            d9 = tuple(float(v.get()) for v in self._m_d9)
        except ValueError:
            self._set_status(self._mat_status, lambda: L("mat_invalid_float"))
            return
        mat_ver = self._mats.version      # 按文件版本写 v21 / tg 尺寸
        scope_all = self._mat_all.get()
        sel = self._mat_sel.get()
        if self._mats.blocks[sel].native_family not in (
                SHADER_SPEC, SHADER_DIFFUSE, SHADER_LUMI):
            self._set_status(self._mat_status,
                             lambda: L("mat_family_use_dialog"))
            return
        if missing_texspec(self._mats.blocks, family, sel, ts):
            self._set_status(self._mat_status, lambda: L("mat_need_texspec"))
            return
        if missing_texlumi(self._mats.blocks, family, sel, tl):
            self._set_status(self._mat_status, lambda: L("mat_need_texlumi"))
            return
        # saveas 原本完全不读 scope 复选框（恒定全块重写），现在与
        # _mat_apply 走同一个 apply_panel ⇒ 两条路径语义必然一致。
        blocks = apply_panel(self._mats.blocks, mat_ver, family=family,
                             target=target, scope_all=scope_all, sel_idx=sel,
                             tex_diffuse=td, tex_specular=ts, tex_env=te,
                             c_lum=lum, c_diff=diff, c_spec=spec, c_env=env,
                             shadow=shadow, d9=d9, tex_lumimap=tl)
        hdr = self._collect_header_params(blocks[sel].shader_params)
        if hdr is None:
            return
        blocks[sel] = MaterialBlock(blocks[sel].shader, hdr,
                                    blocks[sel].entries)
        out = filedialog.asksaveasfilename(
            defaultextension=".bma", filetypes=[("BMA", "*.bma")])
        if out:
            self._mat_family_memo[sel] = (ts, te, tl)   # 同上
            self._mats.save(out, blocks)
            self._mats.blocks = blocks
            self._mat_show(sel)
            n = len(blocks) if scope_all else 1
            # 文件名与语言无关，但仍走 _set_status（注销旧的本地化工厂）
            self._set_status(self._mat_status,
                             lambda out=out, n=n: os.path.basename(out)
                             + " | " + L("mat_applied_scope", n=n))

    def _build_mesh_collection(self):
        self.ax.clear()
        self.ax.set_proj_type("ortho")
        self.ax.axis("off")
        self.ax.set_facecolor(self._bg_rgb())
        self.ax.view_init(elev=0, azim=-90)
        m = self.model
        V = self._cur_V if self._cur_V is not None else m.V
        J = self._cur_joints if self._cur_joints is not None else m.joints
        D = self._cur_disp(V)
        # 预存三角索引，动画帧用一次 fancy-index 重建几何（避免逐三角 python 循环）
        self._tri_idx = np.asarray(m.T, dtype=np.intp)
        self._tris_disp = D[self._tri_idx]
        self._face_norm = self._compute_face_normals()
        self._mesh_pc = Poly3DCollection(
            self._tris_disp, linewidths=0.0, antialiased=False)
        self.ax.add_collection3d(self._mesh_pc)
        self._raster_image = AxesImage(
            self.ax, extent=(0, 1, 0, 1), origin="lower",
            transform=self.ax.transAxes, interpolation="nearest", zorder=-10)
        self._raster_image.set_visible(False)
        self.ax.add_artist(self._raster_image)
        # painter 路径的地面网格底图（raster 路径把网格画进 z-buffer，
        # 不用这张）；zorder=-11 保证在 3D 网格面之下。
        self._grid_image = AxesImage(
            self.ax, extent=(0, 1, 0, 1), origin="lower",
            transform=self.ax.transAxes, interpolation="nearest", zorder=-11)
        self._grid_image.set_visible(False)
        self.ax.add_artist(self._grid_image)
        # 骨架线：预存有效 (父,子) 对索引，动画帧向量化重建
        valid = (m.parents >= 0) & (m.parents < m.nbone)
        idx = np.arange(m.nbone)
        self._skel_pairs = np.stack([m.parents[valid], idx[valid]], axis=1).astype(np.intp)
        jd = self._cur_disp(J)
        segs = jd[self._skel_pairs]
        self._skel_lc = Line3DCollection(segs, colors=SKELETON_COLOR, linewidths=1.0)
        self.ax.add_collection3d(self._skel_lc)
        # 选中骨标记
        self._bone_mark, = self.ax.plot([], [], [], "o", ms=9,
                                        color=HIGHLIGHT_COLOR, zorder=50)
        # 挂点(slot)标记：slot 编辑模式下显示当前 slot 的大致位置
        self._slot_mark, = self.ax.plot([], [], [], "X", ms=13,
                                        color="crimson", zorder=60)
        self._update_view_bounds(D, jd)
        self._plots_ready = True          # _redraw 之后才安全（resize 事件早于本调用）

    def _cur_disp(self, arr):
        """按当前视图置换显示坐标（见模块级 disp_coords）。arr 形状 (...,3)。"""
        return disp_coords(arr, self._perm)

    def _compute_face_normals(self):
        m = self.model
        V = self._cur_V if self._cur_V is not None else m.V
        return _face_normals_from_D(m, self._cur_disp(V))

    def _compute_stored_normals(self):
        """Return BMA vertex normals averaged per triangle in display axes."""
        nrm = self._cur_NRM if self._cur_NRM is not None else self.model.NRM
        return stored_normals(self.model, self._perm, nrm)

    def _apply_limits(self):
        c = self._lim_center
        r = self._lim_ext * 0.55 * self._zoom
        self.ax.set_xlim(c[0] - r, c[0] + r)
        self.ax.set_ylim(c[1] - r, c[1] + r)
        self.ax.set_zlim(c[2] - r, c[2] + r)
        try:
            self.ax.set_box_aspect((1, 1, 1))
        except Exception:
            pass

    # ── 着色 ────────────────────────────────────────────────────────

    def _base_colors(self):
        m = self.model
        mode = self._mode.get()
        fn = self._face_norm
        if mode == "normal":
            fn = self._compute_stored_normals()
        D = self._cur_disp(self._cur_V if self._cur_V is not None else m.V)
        c = (D.min(axis=0) + D.max(axis=0)) / 2.0
        vdir = _view_dir_from_proj(self.ax.get_proj(), c)
        return face_colors(
            m, mode=mode, face_norm=fn, tex_rgbs=getattr(m, "tex_rgbs", None),
            flip_v=self._flip_v.get(), sel_bones=self._sel_bones,
            grp_by_mat=self._grp_by_mat.get(), sel_groups=self._sel_groups,
            sel_mats=self._sel_mats, view_dir=vdir,
            approx_material=self._approx_mat.get())

    def _texture_colors(self, m):
        D = self._cur_disp(self._cur_V if self._cur_V is not None else m.V)
        c = (D.min(axis=0) + D.max(axis=0)) / 2.0
        fn = self._face_norm
        return texture_colors(m, getattr(m, "tex_rgbs", None),
                              self._flip_v.get(), face_norm=fn,
                              view_dir=_view_dir_from_proj(self.ax.get_proj(), c),
                              approx_material=self._approx_mat.get())

    # ── 重绘 ────────────────────────────────────────────────────────

    def _redraw(self):
        if self.model is None:
            return
        colors = self._base_colors()
        alpha = np.ones(self.model.ntris, dtype=np.float64)
        # painter 路径只能逐三角近似 alpha 裁切（光栅路径是逐像素）
        if self._alpha_test.get() and self._mode.get() == "texture":
            alpha = tri_texture_alpha(self.model, flip_v=self._flip_v.get())
        self._cached_facecolors = np.column_stack([colors, alpha])
        if self._wire.get():
            edge = ((0.30, 0.30, 0.30) if self._bg_is_light()
                    else (0.0, 0.0, 0.0))
            self._cached_edgecolors = np.column_stack([
                np.tile(edge, (self.model.ntris, 1)), alpha])
        else:
            self._cached_edgecolors = self._cached_facecolors
        self._push_draw()

    def _front_face_mask(self):
        """Approximate the game's front-face test in current screen space."""
        pts = self._tris_disp.reshape(-1, 3)
        x, y, _ = proj3d.proj_transform(pts[:, 0], pts[:, 1], pts[:, 2],
                                        self.ax.get_proj())
        p = np.column_stack([x, y]).reshape(-1, 3, 2)
        e1 = p[:, 1] - p[:, 0]
        e2 = p[:, 2] - p[:, 0]
        # _cur_disp swaps Y/Z before projection; compensate for that odd
        # permutation so this diagnostic agrees with _software_rasterize.
        return e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0] < 0.0

    def _push_draw(self):
        """仅把几何 + 缓存着色推到画布（动画帧走这条，避免重算 _base_colors）。"""
        if self.model is None or self._cached_facecolors is None:
            return
        raster = self._game_cull.get()
        show_grid = self._show_grid.get()
        self._mesh_pc.set_visible(not raster)
        self._raster_image.set_visible(raster)
        if raster:
            self._refresh_raster_image()
        # painter 路径用屏幕底图；raster 路径网格已在 z-buffer 里。
        self._grid_image.set_visible((not raster) and show_grid)
        if (not raster) and show_grid:
            self._refresh_grid_image()
        self._mesh_pc.set_facecolors(self._cached_facecolors)
        self._mesh_pc.set_edgecolors(self._cached_edgecolors)
        if self._wire.get():
            self._mesh_pc.set_linewidths(0.3)
        else:
            self._mesh_pc.set_linewidths(0.0)
        if self._sel_bone >= 0:
            J = self._cur_joints if self._cur_joints is not None else self.model.joints
            jd = self._cur_disp(J[self._sel_bone])
            self._bone_mark.set_data([jd[0]], [jd[1]])
            self._bone_mark.set_3d_properties([jd[2]])
            # 【2026-09-25 修复】原为 `... and self._sel_bone < 0`：该分支内恒为假 ⇒
            # 一选中骨骨架线就整条消失（用户实测）。the viewer contract 第 4 行
            # 要求"点骨 → 顶点高亮 + 骨架线叠加"。现在：线保持可见，并把**选中骨那一段**
            # 染成高亮色，便于判断骨是否贴在网格关节上。
            self._skel_lc.set_visible(self._show_skel.get())
            _colors = [SKELETON_COLOR] * len(self._skel_pairs)
            for _k in np.where(self._skel_pairs[:, 1] == self._sel_bone)[0]:
                _colors[int(_k)] = HIGHLIGHT_COLOR
            self._skel_lc.set_color(_colors)
        else:
            self._bone_mark.set_data([], [])
            self._bone_mark.set_3d_properties([])
            self._skel_lc.set_visible(self._show_skel.get())
            self._skel_lc.set_color(SKELETON_COLOR)
        self._draw_slot_mark()
        self.canvas.draw_idle()

    def _draw_slot_mark(self):
        """在 3D 视图里标出当前 slot 的位置（方式 2：定位按钮）。

        ``pos`` 是**模型空间的绝对坐标**，不是骨骼局部偏移。2026-10-10 游戏内
        实测定论：`ghost_b01.bma` slot5 取 `bone_index=9`(`Bip01 Head`，离模型原点
        1.660 单位) + `pos=(0,0,0)`，特效渲染在**单位脚下**（= 模型原点）而不是头顶
        ——若为骨骼局部偏移就该在头顶。截图 `screen_261010_003.bmp`。

        原版语料独立佐证：
          * `|pos|` 中位数 1.170（485 条）——身体尺度坐标，不是亚米级偏移
          * 镜像骨的 pos X **符号翻转**（`udalan` slot0/1 = +0.300/-0.300）
          * `models/footman.bma` slot5 pos 距 bone39(box10 剑柄) **0.294** = 剑心

        ``bone_index`` 不参与位置计算（位置完全由 pos 给出）；它只决定该挂点
        跟随哪根骨骼的动画，所以摆放挂点无需顾及其值与哪根骨绑定。
        """
        mark = getattr(self, "_slot_mark", None)
        if mark is None:
            return
        rec = getattr(self, "_slot_marker", None)
        if not rec or rec[0] <= 0 or self.model is None:
            mark.set_data([], [])
            mark.set_3d_properties([])
            return
        try:
            model_pos = np.asarray(rec[1:4], dtype=float)
            d = self._cur_disp(model_pos)
            mark.set_data([d[0]], [d[1]])
            mark.set_3d_properties([d[2]])
        except Exception:                                        # noqa: BLE001
            mark.set_data([], [])
            mark.set_3d_properties([])

    def _refresh_raster_image(self):
        """Project the current camera and render the mesh into an RGBA image."""
        m = self.model
        V_src = self._cur_V if self._cur_V is not None else m.V
        D = self._cur_disp(V_src)
        screen, z, bbox = project_screen(self.ax, D)
        full_w, full_h = max(1.0, bbox.width), max(1.0, bbox.height)
        scale = min(1.0, RASTER_MAX_DIM / max(full_w, full_h))
        width, height = max(1, int(round(full_w * scale))), max(1, int(round(full_h * scale)))
        screen = screen * scale

        grid_segments = grid_colors = None
        ground_cells = ground_cell_colors = None
        if self._show_grid.get():
            gcells, gcolors = ground_grid_cells(m.V, self._perm)
            if len(gcells):
                ground_cells = project_screen(self.ax, gcells)[0] * scale
                ground_cell_colors = gcolors
            gsegs, kinds = ground_grid_segments(m.V, self._perm)
            if len(gsegs):
                gscreen, gdepth, _ = project_screen(self.ax, gsegs)
                grid_segments = np.concatenate(
                    [gscreen * scale, gdepth[..., None]], axis=2)
                grid_colors = ground_grid_colors(kinds)

        mode = self._mode.get()
        texes = getattr(m, "tex_rgbs", None) or [m.tex_rgb]
        use_texture = mode == "texture" and any(tex is not None for tex in texes)
        shade = None
        if use_texture:
            light = np.array([0.45, 0.55, 0.85], dtype=np.float64)
            light /= np.linalg.norm(light)
            bright = np.clip(self._face_norm @ light, 0.18, 1.0)
            direct_shade = 0.55 + 0.45 * bright
            shade = direct_shade
        # Phase A：two_sided 漏同步修复（原沿 legacy cull 分支）+ Phase B：spec/env
        c = (D.min(axis=0) + D.max(axis=0)) / 2.0
        vdir = _view_dir_from_proj(self.ax.get_proj(), c)
        nrm_src = self._cur_NRM if self._cur_NRM is not None else m.NRM
        _ax_idx = np.array([0, 2, 1])[np.asarray(self._perm)]
        _inv = sum(_ax_idx[i] > _ax_idx[j] for i in range(3) for j in range(i + 1, 3))
        _hd = -1.0 if _inv % 2 else 1.0
        nrm_disp = nrm_src[:, _ax_idx] * _hd
        rgba, self._raster_face_ids, self._raster_front = _software_rasterize(
            screen, z, self._tri_idx, self._cached_facecolors[:, :3], width, height,
            uv=m.UV if use_texture else None,
            material_ids=m.Tm, textures=texes if use_texture else None,
            texture_shade=shade, flip_v=self._flip_v.get(),
            cull=not self._no_cull.get(),
            two_sided=_two_sided_tri(m),
            nrm=nrm_disp if use_texture else None, view_dir=vdir,
            spec_texes=getattr(m, "tex_spec_rgbs", None) if use_texture and self._approx_mat.get() else None,
            env_faces=getattr(m, "tex_envs", None) if use_texture and self._approx_mat.get() else None,
            mat_cdiff=getattr(m, "c_diffs", None) if self._approx_mat.get() else None,
            mat_cspec=getattr(m, "c_specs", None) if self._approx_mat.get() else None,
            mat_cenv=getattr(m, "c_envs", None) if self._approx_mat.get() else None,
            mat_clum=getattr(m, "c_lums", None) if self._approx_mat.get() else None,
            texture_alphas=getattr(m, "tex_rgbas", None),
            alpha_test=self._alpha_test.get(),
            lumi_texes=(getattr(m, "tex_lumi_rgbs", None)
                        if use_texture and self._approx_mat.get() else None),
            mat_is_lumi=(getattr(m, "lumi_mats", None)
                         if use_texture and self._approx_mat.get() else None),
            mat_is_mask_lumi=(getattr(m, "mask_lumi_mats", None)
                              if use_texture and self._approx_mat.get() else None),
            mat_tint=(getattr(m, "c_tints", None)
                      if use_texture and self._approx_mat.get() else None),
            grid_segments=grid_segments, grid_colors=grid_colors,
            ground_cells=ground_cells, ground_cell_colors=ground_cell_colors)
        self._raster_image.set_data(rgba)

    def _refresh_grid_image(self):
        """painter 路径的地面网格底图（透明背景，模型面绘制在其上）。"""
        m = self.model
        gsegs, kinds = ground_grid_segments(m.V, self._perm)
        if not len(gsegs):
            self._grid_image.set_data(np.zeros((1, 1, 4), dtype=np.uint8))
            return
        gscreen, gdepth, bbox = project_screen(self.ax, gsegs)
        width = max(1, int(round(bbox.width)))
        height = max(1, int(round(bbox.height)))
        rgba = np.zeros((height, width, 4), dtype=np.uint8)
        zbuf = np.full((height, width), np.inf, dtype=np.float64)
        gcells, gcolors = ground_grid_cells(m.V, self._perm)
        if len(gcells):
            gcscreen = project_screen(self.ax, gcells)[0]
            draw_ground_cells(rgba, gcscreen, gcolors)
        grid3 = np.concatenate([gscreen, gdepth[..., None]], axis=2)
        draw_grid_lines(rgba, zbuf, grid3, ground_grid_colors(kinds))
        self._grid_image.set_data(rgba)

    def _set_view(self, key):
        """视图预设。正投影：camera 固定 elev0/azim-90（屏幕右=d0、上=d2），
        各视图用数据置换实现；iso 用默认透视角度。"""
        # base = to_disp(V) = (gx, gz, gy)。perm 选择 base 的轴序。
        if key == "front":
            perm, elev, azim = (0, 1, 2), 0, -90
        elif key == "side":
            perm, elev, azim = (1, 0, 2), 0, -90
        elif key == "top":
            perm, elev, azim = (0, 2, 1), 0, -90
        else:
            perm, elev, azim = (0, 1, 2), 30, -60
        changed = not np.array_equal(perm, self._perm)
        self._perm = np.array(perm, dtype=np.intp)
        if changed and self.model is not None:
            self._build_mesh_collection()
            self._apply_limits()
        self.ax.view_init(elev=elev, azim=azim)
        if self.model is not None:
            self._redraw()
        else:
            self.canvas.draw_idle()

    # ── 缩放百分比 / 适配 / 截图 ─────────────────────────────────────

    def _sync_zoom_combo(self):
        if hasattr(self, "_zoom_combo"):
            self._zoom_combo.set(f"{percent_from_zoom(self._zoom):.0f}%")

    def _on_zoom_selected(self, _evt=None):
        txt = self._zoom_combo.get().strip().rstrip("%").strip()
        try:
            pct = float(txt)
        except ValueError:
            return
        if pct <= 0:
            return
        self._zoom = zoom_from_percent(pct)
        if self.model is not None:
            self._apply_limits()
            self._redraw()

    def _fit_view(self):
        """适配当前窗口：动画在场时用全帧并集盒，否则用当前位姿。

        这样适配一次后播放/拖帧镜头都不再变，且 death 类大位移也不会被裁。
        """
        if self.model is None:
            return
        corners = self._anim_bounds_corners()
        if corners is not None:
            U = corners
            sb = self._stable_anim_bounds()
            self._lim_center, self._lim_ext = sb
        else:
            V = self._cur_V if self._cur_V is not None else self.model.V
            J = self._cur_joints if self._cur_joints is not None else self.model.joints
            D = self._cur_disp(V)
            U = D if J is None else np.vstack([D, self._cur_disp(J)])
            self._lim_center = (U.min(axis=0) + U.max(axis=0)) / 2.0
            self._lim_ext = float(np.ptp(U, axis=0).max()) or 1.0
        self._zoom = 1.0
        self._apply_limits()
        # 迭代求窗口最佳 _zoom（投影→屏幕包围盒→缩放；通常 1–2 次收敛）
        for _ in range(3):
            self.canvas.draw()
            z = self._window_fit_zoom(U)
            if z is None:
                break
            # 只有全帧并集盒才需要这个下限：`_apply_limits` 用 ext*0.55*zoom
            # 做半宽，zoom 低于 0.5/0.55 时数据盒本身会超出 limits。静态模型
            # 保持原来的窗口适配，不改变既有手感。
            if corners is not None:
                z = max(z, 0.5 * 1.02 / 0.55)
            if abs(z - self._zoom) <= 1e-3 * max(1.0, self._zoom):
                break
            self._zoom = z
            self._apply_limits()
        self._sync_zoom_combo()
        self._redraw()

    def _window_fit_zoom(self, U):
        """返回使 U（显示坐标点集）屏幕包围盒适配当前 axes 的 _zoom（约 2% 边距）。"""
        try:
            x, y, _ = proj3d.proj_transform(U[:, 0], U[:, 1], U[:, 2],
                                            self.ax.get_proj())
            disp = self.ax.transData.transform(np.column_stack([x, y]))
            bb = self.ax.bbox
        except Exception:
            return None
        if bb.width <= 1.0 or bb.height <= 1.0:
            return None
        sw = float(disp[:, 0].max() - disp[:, 0].min())
        sh = float(disp[:, 1].max() - disp[:, 1].min())
        if sw <= 1e-6 or sh <= 1e-6:
            return None
        margin = 0.98
        factor = max(sw / (bb.width * margin), sh / (bb.height * margin))
        if factor <= 1e-6:
            return None
        return float(self._zoom * factor)

    def _save_current_png(self):
        if self.model is None:
            messagebox.showwarning(L("title"), L("export_no_model"))
            return
        base = os.path.splitext(self.model._src)[0]
        path = filedialog.asksaveasfilename(
            title=L("dlg_png_title"), defaultextension=".png",
            initialfile=os.path.basename(base) + ".png",
            filetypes=[(L("ft_png"), "*.png")])
        if not path:
            return
        try:
            self.fig.savefig(path, dpi=self.fig.dpi)
        except Exception as e:
            messagebox.showerror(L("export_fail_title"), L("export_fail_body", e=e))
            return
        messagebox.showinfo(L("title"), L("png_saved", path=path))

    def _export_montage_png(self):
        if self.model is None:
            messagebox.showwarning(L("title"), L("export_no_model"))
            return
        base = os.path.splitext(self.model._src)[0]
        path = filedialog.asksaveasfilename(
            title=L("dlg_png_title"), defaultextension=".png",
            initialfile=os.path.basename(base) + "_montage.png",
            filetypes=[(L("ft_png"), "*.png")])
        if not path:
            return
        try:
            render_montage(
                self.model, path, cell=PNG_CELL_DEFAULT, zoom=self._zoom,
                mode=self._mode.get(), flip_v=self._flip_v.get(),
                cull=not self._no_cull.get(), show_skel=self._show_skel.get(),
                sel_bones=self._sel_bones, bg=self._bg_rgb(),
                V=self._cur_V, NRM=self._cur_NRM, joints=self._cur_joints,
                approx_material=self._approx_mat.get(),
                alpha_test=self._alpha_test.get(),
                show_grid=self._show_grid.get())
        except Exception as e:
            messagebox.showerror(L("export_fail_title"), L("export_fail_body", e=e))
            return
        messagebox.showinfo(L("title"), L("png_saved", path=path))

    # ── 骨树 ────────────────────────────────────────────────────────

    def _populate_tree(self):
        self.tree.delete(*self.tree.get_children())
        if self.model is None:
            return
        m = self.model
        filt = self._search.get().strip().lower()
        self._bone_iid = {}
        for i in range(m.nbone):
            nm = m.bone_names[i]
            if filt and filt not in nm.lower():
                continue
            parent = int(m.parents[i])
            par_iid = ""
            if parent >= 0 and not filt:
                par_iid = self._bone_iid.get(parent, "")
            pname = m.bone_names[parent] if 0 <= parent < m.nbone else ""
            iid = f"b{i}"
            self._bone_iid[i] = iid
            self.tree.insert(par_iid, "end", iid=iid, text=nm,
                             values=(i, nm, pname, int(m.influenced[i])),
                             open=True)

    def _on_tree_select(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            self._sel_bones = set()
            self._sel_bone = -1
            self._mode.set("bone")
            self.bone_detail_var.set("")
            self._redraw()
            return
        self._sel_bones = set()
        for iid in sel:
            if iid.startswith("b"):
                self._sel_bones.add(int(iid[1:]))
        idx = sorted(self._sel_bones)[0] if self._sel_bones else -1
        self._sel_bone = idx
        self._mode.set("bone")
        m = self.model
        if idx >= 0:
            parent = int(m.parents[idx])
            pname = m.bone_names[parent] if 0 <= parent < m.nbone else ""
            if len(self._sel_bones) > 1:
                self.bone_detail_var.set(
                    L("bone_info_multi", n=len(self._sel_bones)))
            else:
                self.bone_detail_var.set(L("bone_info", i=idx, name=m.bone_names[idx],
                                           parent=pname, inf=int(m.influenced[idx]),
                                           dom=int(m.dominant[idx])))
        self._redraw()

    # ── 语言 ────────────────────────────────────────────────────────

    def _on_lang_selected(self, _evt=None):
        lang.set(LANGUAGES[self.lang_combo.current()])

    def _set_status(self, var, factory=None):
        """写面板状态行 StringVar，并登记 text 工厂供语言切换重放。

        ``factory`` 为零参 callable → str（通常 ``lambda: L(key, **kw)``）；
        传 None = 清空并注销。所有本地化状态行 set 都必须走这里，
        ``_apply_language`` 只会重放这里登记过的工厂。
        """
        var.set(factory() if factory else "")
        self._status_texts = [e for e in self._status_texts if e[0] is not var]
        if factory:
            self._status_texts.append((var, factory))

    def _apply_language(self):
        self.root.title(L("title"))
        self.btn_open.configure(text=L("btn_open"))
        if hasattr(self, "btn_open_bsa"):
            self.btn_open_bsa.configure(text=L("btn_open_bsa"))
        self.rb_grp.configure(text=L("grp_by_group"))
        self.rb_mat.configure(text=L("grp_by_mat"))
        self.btn_export_grp.configure(text=L("btn_export_json"))
        self.chk_skel.configure(text=L("chk_skeleton"))
        self.chk_flip.configure(text=L("chk_flipv"))
        self.chk_wire.configure(text=L("chk_wire"))
        self.chk_cull.configure(text=L("chk_game_cull"))
        self.chk_no_cull.configure(text=L("chk_no_cull"))
        self.chk_alpha_test.configure(text=L("chk_alpha_test"))
        self.chk_grid.configure(text=L("chk_grid"))
        self.lbl_bg.configure(text=L("lbl_bg"))
        self.bg_combo.configure(values=self._bg_values())
        self.bg_combo.current(BG_LEVELS.index(self._bg_mode.get()))
        self.chk_approx_material.configure(text=L("chk_approx_material"))
        self.chk_slot.configure(text=L("chk_slot_mode"))
        self.lbl_approx_warning.configure(text=L("mat_approx_warning"))
        self._mat_panel.configure(text=L("frame_mat_params"))
        if hasattr(self, "_mat_header"):
            self._mat_header.configure(text=L("lbl_mat_header"))
        for widget, key in self._mat_i18n:
            suffix = " ⓘ" if key in self.TIP_KEYS else ""
            widget.configure(text=L(key) + suffix)
        # AttachPoints(slot) 面板（与材质面板互斥共用同一 grid 槽位）：
        # LabelFrame 标题 + _slot_i18n 注册表（_build_slot_panel 的 st()）都要刷。
        if hasattr(self, "_slot_panel"):
            self._slot_panel.configure(text=L("frame_slot_params"))
            for widget, key in getattr(self, "_slot_i18n", []):
                widget.configure(text=L(key))
            # 骨名行：按当前 bone_index 重算（"（索引越界）"等本地化文案）
            try:
                idx = int(str(self._s_bone.get()).strip())
            except (ValueError, AttributeError):
                idx = -1
            if idx >= 0:
                self._slot_bone_name(idx)
            else:
                self._s_bone_name.set("")
        if hasattr(self, "btn_play"):
            self.btn_play.configure(
                text=L("anim_pause") if self._playing else L("anim_play"))
        if hasattr(self, "btn_stop"):
            self.btn_stop.configure(text=L("anim_stop"))
        if hasattr(self, "chk_loop"):
            self.chk_loop.configure(text=L("anim_loop"))
        # 帧标签：BSA 已加载时显示当前帧/总帧（预条件只刷 0/0 会留旧语言）
        if hasattr(self, "frame_label"):
            if self.model is not None and self.model.anim_quats is not None:
                self.frame_label.configure(text=L("anim_frame", f=self._anim_fi,
                                                  n=self.model.anim_fc))
            else:
                self.frame_label.configure(text=L("anim_frame", f=0, n=0))
        for key, rb in self._mode_radios:
            rb.configure(text=L("mode_" + key))
        for key in ("idx", "name", "parent", "inf"):
            self.tree.heading(key, text=L("col_" + key))
        self.tree.heading("#0", text=L("col_name"))
        # grp 树表头
        self.grp_tree.heading("g", text=L("col_mat") if self._grp_by_mat.get() else L("col_grp"))
        self.grp_tree.heading("tri", text=L("col_tri"))
        self.grp_tree.heading("tex", text=L("col_tex"))
        self.grp_tree.heading("shader", text=L("col_shader"))
        # 视图按钮 / 静态标签
        for key, btn in self._view_buttons:
            btn.configure(text=L("view_" + key))
        self.lbl_lang.configure(text=L("lang_label"))
        self.lbl_mode.configure(text=L("lbl_mode"))
        self.lbl_view.configure(text=L("lbl_view"))
        if hasattr(self, "lbl_zoom"):
            self.lbl_zoom.configure(text=L("lbl_zoom"))
            self.btn_fit.configure(text=L("zoom_fit"))
            self.btn_png_view.configure(text=L("btn_png_view"))
            self.btn_png_montage.configure(text=L("btn_png_montage"))
        self.lbl_search.configure(text=L("lbl_search"))
        self.lbl_groups.configure(text=L("lbl_groups"))
        self.lbl_fps.configure(text=L("anim_fps"))
        if hasattr(self, "btn_export_bone"):
            self.btn_export_bone.configure(text=L("btn_export_bone"))
        if (hasattr(self, "bone_detail_var") and self._sel_bone >= 0
                and self.model is not None):
            m = self.model
            idx = self._sel_bone
            parent = int(m.parents[idx])
            pname = m.bone_names[parent] if 0 <= parent < m.nbone else ""
            self.bone_detail_var.set(L("bone_info", i=idx, name=m.bone_names[idx],
                                       parent=pname, inf=int(m.influenced[idx]),
                                       dom=int(m.dominant[idx])))
        # 状态行：按当前模型/动画状态重建（切换语言后不能留旧语言文本）。
        # 与 load()/_load_bsa() 里 set 的文案保持同一口径。
        if self.model is None:
            self.status_var.set(L("status_ready"))
        elif getattr(self.model, "anim_quats", None) is not None:
            bsa_info = L("bsa_status", vhi=self.model.anim_ver_hi,
                         vlo=self.model.anim_ver_lo,
                         fc=self.model.anim_fc, bc=self.model.anim_bc)
            warn = getattr(self.model, "anim_bc_warn", "")
            self.status_var.set(bsa_info + "  ⚠ " + warn if warn else bsa_info)
        else:
            tex = self.model.tex_name or L("tex_none")
            name = os.path.basename(
                self._mat_path or getattr(self.model, "_src", "") or "")
            self.status_var.set(L("status_loaded", name=name,
                                  bones=self.model.nbone, verts=self.model.nvert,
                                  tris=self.model.ntris,
                                  groups=self.model.ngroups, tex=tex))
        # 面板状态行（_mat_status/_slot_status）：重放登记的 text 工厂
        for var, factory in self._status_texts:
            var.set(factory())
        self._update_family_desc()
        if self.model is not None:
            self._populate_grp_tree()
            self._redraw()


class MaterialFamilyDialog(tk.Toplevel):
    """22 族原生参数编辑器（只改当前块）。"""

    def __init__(self, app, idx):
        super().__init__(app.root)
        from bma_material_edit import (_FAMILY_PARAMS, family_of,
                                       family_params)
        self.app = app
        self.idx = idx
        self.mats = app._mats
        self.block = self.mats.blocks[idx]
        self.version = int(self.mats.version)
        self._family_of = family_of
        self._family_params = family_params
        self.rows = []
        cur = family_of(self.block.shader) or self.block.shader
        families = sorted(_FAMILY_PARAMS)
        if cur not in families:
            cur = "k_diffuse"
        self.title(L("mat_family_title"))
        self.geometry("780x640")
        self.minsize(620, 420)
        self.transient(app.root)
        self.grab_set()

        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text=L("lbl_mat_family")).pack(side="left")
        self.family_var = tk.StringVar(value=cur)
        self.family_combo = ttk.Combobox(
            top, textvariable=self.family_var, values=families,
            state="readonly", width=34)
        self.family_combo.pack(side="left", padx=(4, 8))
        self.family_combo.bind("<<ComboboxSelected>>",
                               lambda _e: self._rebuild())
        ttk.Label(self, text=L("mat_family_note"), foreground="gray",
                  wraplength=740, justify="left").pack(fill="x", padx=8)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=6, pady=4)
        self.canvas = tk.Canvas(body, borderwidth=0, highlightthickness=0)
        vsb = ttk.Scrollbar(body, orient="vertical",
                            command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas)
        self._inner_id = self.canvas.create_window(
            (0, 0), window=self.inner, anchor="nw")
        self.inner.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all")))
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self._inner_id, width=e.width))

        bf = ttk.Frame(self, padding=6)
        bf.pack(fill="x")
        ttk.Label(bf, text=L("mat_family_scope"), foreground="gray").pack(
            side="left")
        ttk.Button(bf, text=L("btn_mat_family_close"),
                   command=self.destroy).pack(side="right")
        ttk.Button(bf, text=L("btn_mat_family_apply"),
                   command=self._apply).pack(side="right", padx=(0, 4))
        ttk.Button(bf, text=L("btn_mat_saveas"),
                   command=self._saveas).pack(side="right", padx=(0, 4))
        self._rebuild()

    def _rebuild(self):
        for w in self.inner.winfo_children():
            w.destroy()
        self.rows = []
        target = self.family_var.get()
        params = self._family_params(target) or ()
        try:
            base = self.block.with_shader(target, self.version)
        except Exception:                                    # noqa: BLE001
            base = self.block
        self.inner.columnconfigure(1, weight=1)
        for r, (key, vt) in enumerate(params):
            ttk.Label(self.inner, text=key + ":").grid(
                row=r, column=0, sticky="w", padx=(2, 6), pady=1)
            if vt == 6:
                var = tk.StringVar(value=base.get_tex(key))
                ttk.Entry(self.inner, textvariable=var, width=58).grid(
                    row=r, column=1, sticky="we", pady=1)
                self.rows.append((key, vt, var))
            elif vt == 2:
                var = tk.StringVar(value=f"{base.get_float(key, 0.0):.9g}")
                ttk.Entry(self.inner, textvariable=var, width=16).grid(
                    row=r, column=1, sticky="w", pady=1)
                self.rows.append((key, vt, var))
            elif vt in (3, 4):
                vals = (base.get_vec4(key) if vt == 3
                        else base.get_floats4(key, (0.0, 0.0, 0.0, 0.0)))
                sub = ttk.Frame(self.inner)
                sub.grid(row=r, column=1, sticky="w", pady=1)
                vars4 = []
                for j, v in enumerate(vals):
                    vv = tk.StringVar(value=f"{float(v):.9g}")
                    ttk.Entry(sub, textvariable=vv, width=11).grid(
                        row=0, column=j, padx=1)
                    vars4.append(vv)
                self.rows.append((key, vt, vars4))
            elif vt == 5:
                blob = base.get_tg(key, self.version)
                ttk.Label(self.inner, text=f"{L('mat_family_blob')} "
                          f"{len(blob)}B").grid(row=r, column=1, sticky="w")
                self.rows.append((key, vt, None))

    def _collect_block(self):
        """把当前对话框字段收成一个目标族 MaterialBlock；失败返回 None。"""
        import struct
        from bma_material_edit import MaterialBlock
        target = self.family_var.get()
        cur_family = self._family_of(self.block.shader) or self.block.shader
        # 同族保留原 shader key（别名 diffuse/specular 不被静默改名）。
        target_shader = (self.block.shader if target == cur_family
                         else target)
        try:
            base = self.block.with_shader(target_shader, self.version)
            entries = dict(base.entries)
            for key, vt, payload in self.rows:
                if vt == 6:
                    entries[key] = payload.get().strip()
                elif vt == 2:
                    entries[key] = float(payload.get())
                elif vt == 3:
                    entries[key] = struct.pack(
                        "<4f", *(float(v.get()) for v in payload))
                elif vt == 4:
                    entries[key] = tuple(float(v.get()) for v in payload)
                # vt == 5：texgen blob 只读，保留 base 的值
        except (TypeError, ValueError, struct.error):
            messagebox.showerror(L("mat_family_title"),
                                 L("mat_family_invalid"))
            return None
        return MaterialBlock(target_shader, base.shader_params, entries), target_shader

    def _commit(self, new_block):
        from bma_material_edit import build_block
        blocks = list(self.mats.blocks)
        blocks[self.idx] = new_block
        raw = b"".join(build_block(b, self.version) for b in blocks)
        self.mats.blocks = blocks
        self.app.model._material_raw = raw
        self.app.model._parse_materials(raw, self.app._mat_path)
        self.app._redraw()
        self.app._mat_show(self.idx)
        return blocks, raw

    def _apply(self):
        got = self._collect_block()
        if got is None:
            return
        new_block, target_shader = got
        blocks, _raw = self._commit(new_block)
        self.app._set_status(
            self.app._mat_status,
            lambda i=self.idx, n=len(blocks), s=target_shader: (
                L("mat_loaded_block", i=i + 1, n=n, shader=s)
                + " | " + L("mat_family_scope")))
        self.destroy()

    def _saveas(self):
        got = self._collect_block()
        if got is None:
            return
        new_block, target_shader = got
        blocks, _raw = self._commit(new_block)
        out = filedialog.asksaveasfilename(
            parent=self, defaultextension=".bma",
            filetypes=[(L("ft_bma"), "*.bma")])
        if not out:
            return
        self.mats.save(out, blocks)
        self.app._set_status(
            self.app._mat_status,
            lambda out=out, n=len(blocks), s=target_shader: (
                os.path.basename(out) + " | "
                + L("mat_loaded_block", i=self.idx + 1, n=n, shader=s)
                + " | " + L("mat_family_scope")))
        self.destroy()


def main():
    import argparse
    parser = argparse.ArgumentParser(description="BMA/BMS 模型查看器")
    parser.add_argument("bma", nargs="?", help="要打开的 .bma/.bms")
    parser.add_argument("--bsa", metavar="FILE.bsa",
                        help="同时加载的 BSA 动画文件（仅 BMA）")
    parser.add_argument("--export-json", metavar="OUT.json",
                        help="加载后导出分组 JSON + 同名 .obj 并退出")
    parser.add_argument("--group", type=int, action="append",
                        help="仅导出指定组索引（可多次；缺省导出全部）")
    parser.add_argument("--mat", type=int,
                        help="仅导出指定材质 mat_id 对应的组")
    parser.add_argument("--render-png", metavar="OUT.png",
                        help="直接输出多视角拼图 PNG（front/side/top/iso），不弹窗")
    parser.add_argument("--approx-material-preview", action="store_true",
                        help="显式启用材质编辑/近似预览（不是游戏实际效果；默认关闭）")
    parser.add_argument("--zoom", type=float, default=100.0,
                        help="截图缩放百分比（默认 100 = 适配）")
    parser.add_argument("--cell", type=int, default=PNG_CELL_DEFAULT,
                        help=f"拼图单格边长像素（默认 {PNG_CELL_DEFAULT}）")
    parser.add_argument("--show-skeleton", action="store_true",
                        help="拼图叠加骨架线（默认关）")
    parser.add_argument("--frame", type=int, default=0,
                        help="BSA 帧索引（配 --bsa；默认 0）")
    args = parser.parse_args()

    if args.render_png:
        if not args.bma or not os.path.isfile(args.bma):
            print("no model loaded")
            return 1
        if not (args.zoom > 0) or args.cell <= 0:
            print("--zoom/--cell must be positive")
            return 1
        try:
            model = Model(os.path.abspath(args.bma))
        except Exception as e:
            print(f"read failed: {e}")
            return 1
        V = NRM = joints = None
        if args.bsa:
            if not os.path.isfile(args.bsa):
                print(f"bsa not found: {args.bsa}")
                return 1
            try:
                info = model.load_animation(os.path.abspath(args.bsa))
            except Exception as e:
                print(f"bsa read failed: {e}")
                return 1
            fc = int(info["frame_count"])
            if not 0 <= args.frame < fc:
                print(f"--frame {args.frame} out of range [0,{max(0, fc - 1)}]")
                return 1
            res = model.skin_frame(args.frame)
            if res is not None:
                V, joints = res
                NRM = model._anim_normals
        try:
            w, h = render_montage(
                model, args.render_png, cell=args.cell,
                zoom=zoom_from_percent(args.zoom), mode="texture", cull=True,
                show_skel=args.show_skeleton, V=V, NRM=NRM, joints=joints,
                approx_material=args.approx_material_preview)
        except Exception as e:
            print(f"render failed: {e}")
            return 1
        print(f"[ok] montage {w}x{h} -> {args.render_png}")
        return 0

    root = tk.Tk()
    root.geometry("1420x900")
    root.minsize(1240, 760)
    app = BmaViewer(root)
    if args.approx_material_preview:
        app._approx_mat.set(True)
        app._on_approx_material_toggle()
    if args.bma and os.path.isfile(args.bma):
        app.load(os.path.abspath(args.bma))
        if args.bsa and os.path.isfile(args.bsa):
            app._load_bsa(os.path.abspath(args.bsa))
    if args.export_json:
        root.withdraw()
        if app.model is None:
            print("no model loaded")
            return 1
        m = app.model
        if args.mat is not None:
            groups = [g for g in range(m.ngroups) if m.groups[g][1] == args.mat]
        elif args.group is not None:
            groups = args.group
        else:
            groups = None
        export_groups_json(m, args.export_json, groups=groups)
        groups_json_to_obj(args.export_json,
                           os.path.splitext(args.export_json)[0] + ".obj")
        n = len(groups) if groups is not None else m.ngroups
        print(f"[ok] exported {n} group(s) JSON+OBJ -> {args.export_json}")
        return 0
    root.mainloop()


if __name__ == "__main__":
    sys.exit(main())
