#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_ghost_tex.py -- 生成"幽灵合成贴图"（RGB=emis，A=diff 的 alpha）。

规则与产物名来自 `out/material_plan.json` 的 `ghost_jobs`，配方见
`.trellis/spec/backend/kb-unsupported-features.md` §19.4（AirElemental 游戏内验证）：
  * 颜色取自 `_emis`（肌肉/卷须/亮核都在这里）
  * 透明度取自 `_diff` 的 alpha（§19.3 第 3 版的坑：换 texDiffuse 会连带换 alpha）
  * 可见度下限：diff alpha 太淡时按 `GHOST_ALPHA_TARGET` 提亮（不超过 2.2x）
  * 半透明族封顶 200，避免变成实心
  * 输出 DXT5 + 完整 mip 链（`scripts/dds_dxt1_compress.py`）

用法:
    python -B tools/make_ghost_tex.py [--plan out/material_plan.json]
                                      [--dry-run] [--jobs 4]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
H6 = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(H6, ".."))
sys.path.insert(0, os.path.join(ROOT, "gui", "bma-viewer", "lib"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import dds_decoder as DD          # noqa: E402
import dds_dxt1_compress as EC    # noqa: E402

ALPHA_TARGET = 140.0
ALPHA_MAX = 200.0
ALPHA_GAIN_CAP = 2.2


def load_bgra(path):
    d = DD.decode_dds(open(path, "rb").read())
    w, h, bgra = d["levels"][0]
    return w, h, np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4).copy()


def resize(a, w, h):
    """最近邻 + 2x2 box 的混合：缩小用均值池化，放大用双线性。"""
    ih, iw = a.shape[:2]
    a = a.astype(np.float32)
    if (iw, ih) == (w, h):
        return a
    if iw >= w and ih >= h and iw % w == 0 and ih % h == 0:
        fx, fy = iw // w, ih // h
        return a.reshape(h, fy, w, fx, -1).mean(axis=(1, 3)) if a.ndim == 3 \
            else a.reshape(h, fy, w, fx).mean(axis=(1, 3))
    ys = (np.arange(h) + 0.5) * ih / h - 0.5
    xs = (np.arange(w) + 0.5) * iw / w - 0.5
    y0 = np.clip(np.floor(ys).astype(int), 0, ih - 1)
    y1 = np.clip(y0 + 1, 0, ih - 1)
    x0 = np.clip(np.floor(xs).astype(int), 0, iw - 1)
    x1 = np.clip(x0 + 1, 0, iw - 1)
    wy = np.clip(ys - y0, 0, 1)[:, None]
    wx = np.clip(xs - x0, 0, 1)[None, :]
    if a.ndim == 3:
        wy = wy[..., None]
        wx = wx[..., None]
    top = a[y0][:, x0] * (1 - wx) + a[y0][:, x1] * wx
    bot = a[y1][:, x0] * (1 - wx) + a[y1][:, x1] * wx
    return top * (1 - wy) + bot * wy


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", default=os.path.join(H6, "out", "material_plan.json"))
    ap.add_argument("--delivery", default=os.path.join(H6, "delivery", "texture", "New"))
    ap.add_argument("--extra", default=os.path.join(H6, "out", "tex_extra"))
    ap.add_argument("--out", default=None, help="默认写进交付贴图目录")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    plan = json.load(open(a.plan, encoding="utf-8"))
    jobs = plan.get("ghost_jobs") or []
    outdir = a.out or a.delivery
    print("[info] %d 张合成贴图 -> %s%s"
          % (len(jobs), outdir, "  (dry-run)" if a.dry_run else ""), flush=True)

    def find(name):
        for d in (a.delivery, a.extra):
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
        return None

    ok = skip = fail = 0
    for n, j in enumerate(jobs, 1):
        dst = os.path.join(outdir, j["out"])
        if os.path.exists(dst) and not a.force:
            print("[%2d/%2d] 已存在 %s" % (n, len(jobs), j["out"]), flush=True)
            skip += 1
            continue
        pd, pe = find(j["diff"]), find(j["emis"])
        if not pd or not pe:
            print("[%2d/%2d] 缺源 %s (diff=%s emis=%s)"
                  % (n, len(jobs), j["out"], bool(pd), bool(pe)), flush=True)
            fail += 1
            continue
        try:
            dw, dh, dimg = load_bgra(pd)
            ew, eh, eimg = load_bgra(pe)
            w, h = ew, eh                      # 以 emis 为基准（颜色细节在那里）
            alpha = resize(dimg[..., 3], w, h)
            amean = float(alpha.mean())
            gain = min(max(ALPHA_TARGET / max(amean, 1.0), 1.0), ALPHA_GAIN_CAP)
            alpha = np.clip(alpha * gain, 0, ALPHA_MAX)
            rgb = resize(eimg[..., :3], w, h)  # BGRA -> BGR
            rgba = np.dstack([np.clip(rgb[..., 2], 0, 255),   # R
                              np.clip(rgb[..., 1], 0, 255),   # G
                              np.clip(rgb[..., 0], 0, 255),   # B
                              alpha]).round().astype(np.uint8)
            levels = EC.build_mipmaps_rgba_bytes(w, h, rgba.tobytes())
            data = EC.write_dxt5_dds(levels, None)
            if isinstance(data, bytearray):
                data = bytes(data)
            print("[%2d/%2d] %-34s %dx%d gain=%.2f a:%.0f->%.0f  %d B"
                  % (n, len(jobs), j["out"], w, h, gain, amean, alpha.mean(),
                     len(data)), flush=True)
            if not a.dry_run:
                os.makedirs(outdir, exist_ok=True)
                with open(dst, "wb") as fh:
                    fh.write(data)
            ok += 1
        except Exception as e:                                   # noqa: BLE001
            print("[%2d/%2d] 失败 %s: %s: %s"
                  % (n, len(jobs), j["out"], type(e).__name__, e), flush=True)
            fail += 1
    print("[done] 生成=%d 跳过=%d 失败=%d" % (ok, skip, fail))
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
