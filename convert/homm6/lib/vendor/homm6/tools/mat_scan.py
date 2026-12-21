#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mat_scan.py -- 全库材质清单（分类用的原始事实，不做判断）。

对交付包里的每个单位（与 `out/_export_package_kspec.py` 同一套 gobj 索引规则）
导出 §3 的每个材质：序号 / 名字 / 参数块 5 个值 / 贴图角色。

输出 `homm6/out/mat_scan.json`:
    {"units": {"<Unit>": [{"i":0,"name":"...","p":[1,2,3,4,5],
                            "tex":{"diff":"x_diff.dds","spec":...}, "all":[...]}...]},
     "combos": [[p1,p2,p3,p4,count,[examples]], ...]}

用法:
    python -B tools/mat_scan.py [-o out/mat_scan.json] [--limit N]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
H6 = os.path.abspath(os.path.join(HERE, ".."))
ROOT = os.path.abspath(os.path.join(H6, ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "gui", "bma-viewer", "lib"))

import gobj_to_bma as C       # noqa: E402
import gobj_extract as X      # noqa: E402

# Consolidated six-archive selection is authoritative.  Legacy extraction roots
# remain fallbacks only; putting orc1 first would silently shadow newly selected
# Data8/12/15/16/18 payloads with old Data1 files (gobj-format.md §9.5).
GOBJ_ROOTS = ["out/orc", "out/orc1", "out/orc2", "out/orc3", "out/orc18"]

ROLE = (("_diff", "diff"), ("_norm", "norm"), ("_spec", "spec"),
        ("_emis", "emis"), ("_env", "env"), ("_mask", "mask"))


def index_gobjs():
    idx = {}
    for root in GOBJ_ROOTS:
        base = os.path.join(H6, root)
        if not os.path.isdir(base):
            continue
        for dp, _dn, fs in os.walk(base):
            for f in fs:
                if f.lower().endswith(".gobj"):
                    raw_stem = f[:-5]
                    safe_stem = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_stem)
                    idx.setdefault(safe_stem, os.path.join(dp, f))  # out/orc first
    return idx


def mat_blocks(rec):
    out = []

    def walk(recs):
        for r in recs or []:
            subs = getattr(r, "sub", None) or []
            if r.kind == 0x35 and any(X.is_prop(s) and s.pid == 4 for s in subs):
                out.append(r)
            walk(subs)

    walk(getattr(rec, "sub", None))
    return out


def params(d, blk):
    for s in getattr(blk, "sub", None) or []:
        if s.kind == 0x31:
            vals = {}
            for p in getattr(s, "sub", None) or []:
                if X.is_prop(p) and p.size in (1, 4):
                    raw = X.value(d, p)
                    vals[p.pid] = (struct.unpack("<I", raw)[0] if p.size == 4
                                   else raw[0])
            return [vals.get(k) for k in (1, 2, 3, 4, 5)]
    return [None] * 5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default=os.path.join(H6, "out", "mat_scan.json"))
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    idx = index_gobjs()
    units = sorted(idx)
    if a.limit:
        units = units[:a.limit]
    print("[info] %d 个单位" % len(units), flush=True)

    res, combos = {}, collections.Counter()
    who = collections.defaultdict(list)
    fails = []
    for n, u in enumerate(units, 1):
        try:
            d, st, secs = C.load(idx[u])
            rec = secs.get(48)
            mats = []
            if rec is not None:
                mats = C.parse_materials(d, secs[48])
                blocks = mat_blocks(rec)
                if len(blocks) != len(mats):
                    # 参数块与解析出的材质数不一致：以 blocks 为准补齐
                    blocks = blocks[:len(mats)] + [None] * max(0, len(mats) - len(blocks))
            else:
                blocks = []
            rows = []
            for i, m in enumerate(mats):
                p = params(d, blocks[i]) if blocks[i] is not None else [None] * 5
                tex = {}
                for t in m.get("textures") or []:
                    low = t.lower()
                    for suf, role in ROLE:
                        if suf in low:
                            tex.setdefault(role, C.kb_texture_name(t))
                            break
                rows.append({"i": i, "name": m.get("name"),
                             "p": p, "tex": tex,
                             "all": [C.kb_texture_name(t) for t in (m.get("textures") or [])],
                             "synth": bool(m.get("name_synthesized"))})
                key = (p[0], p[1], p[2], p[3])
                combos[key] += 1
                if len(who[key]) < 4:
                    who[key].append(u)
            res[u] = rows
        except Exception as e:                                   # noqa: BLE001
            fails.append("%s: %s: %s" % (u, type(e).__name__, e))
        if n % 250 == 0:
            print("[%4d/%4d] %s" % (n, len(units), u), flush=True)

    out = {
        "units": res,
        "combos": [[k[0], k[1], ("0x%08x" % k[2]) if isinstance(k[2], int) else k[2],
                    k[3], c, who[k]] for k, c in combos.most_common()],
        "fails": fails,
    }
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    print("[done] units=%d materials=%d combos=%d fail=%d -> %s"
          % (len(res), sum(len(v) for v in res.values()), len(combos), len(fails), a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
