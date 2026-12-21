#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tex_stats.py -- 交付贴图的像素统计（材质分类的输入，一次算好缓存）。

只解第 0 级 mip，记录：
  w/h/fourcc、RGB 均值（R,G,B）、luma、alpha 均值/标准差、
  alpha<8 与 alpha>247 的占比、8 档 alpha 直方图（%）

用法:
    python -B tools/tex_stats.py [-o out/tex_stats.json] [--jobs 8]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
H6 = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(H6, ".."))
sys.path.insert(0, os.path.join(ROOT, "gui", "bma-viewer", "lib"))

import dds_decoder as DD        # noqa: E402


def one(path):
    name = os.path.basename(path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        cubemap = None
        try:
            d = DD.decode_dds(raw)
            w, h, bgra = d["levels"][0]
        except ValueError as exc:
            if "Cubemap DDS" not in str(exc):
                raise
            cubemap = DD.decode_dds_cubemap(raw)
            w, h, bgra = cubemap["faces"][0][0]
            d = cubemap
        a = np.frombuffer(bgra, dtype=np.uint8).reshape(h, w, 4)
        alpha = a[..., 3]
        # BGRA -> RGB 均值
        rgb = a[..., [2, 1, 0]].reshape(-1, 3).astype(np.float32)
        luma = float((rgb[:, 0] * 0.299 + rgb[:, 1] * 0.587 + rgb[:, 2] * 0.114).mean())
        hist = np.histogram(alpha, bins=[0, 32, 64, 96, 128, 160, 192, 224, 256])[0]
        hist = (hist * 100.0 / alpha.size).round(1).tolist()
        st = {
            "w": w, "h": h, "fourcc": d.get("fourcc"),
            "rgb": [round(float(x), 1) for x in rgb.mean(axis=0)],
            "luma": round(luma, 1),
            "a_mean": round(float(alpha.mean()), 1),
            "a_std": round(float(alpha.std()), 1),
            "a0": round(float((alpha < 8).mean() * 100), 1),
            "a255": round(float((alpha > 247).mean() * 100), 1),
            "ahist": hist,
        }
        if cubemap is not None:
            # Classification only needs a representative level-0 face; retain
            # container facts so the entry is not misreported as a decode error.
            st.update(cubemap=True, faces=len(cubemap["faces"]),
                      stats_face=0)
        return name, st
    except Exception as e:                                       # noqa: BLE001
        return name, {"error": "%s: %s" % (type(e).__name__, e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default=os.path.join(H6, "out", "tex_stats.json"))
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("dirs", nargs="*", default=None)
    a = ap.parse_args()
    dirs = a.dirs or [os.path.join(H6, "delivery", "texture", "New"),
                      os.path.join(H6, "out", "tex_extra")]
    files = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        files += [os.path.join(d, f) for f in sorted(os.listdir(d))
                  if f.lower().endswith(".dds")]
    print("[info] %d 个贴图，jobs=%d" % (len(files), a.jobs), flush=True)
    res = {}
    t0 = os.times()
    with cf.ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for n, (name, st) in enumerate(ex.map(one, files, chunksize=4), 1):
            res[name.lower()] = st
            if n % 100 == 0:
                print("[%3d/%3d] %s" % (n, len(files), name), flush=True)
    err = sum(1 for v in res.values() if "error" in v)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=0)
    print("[done] %d 条（错误 %d）-> %s" % (len(res), err, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
