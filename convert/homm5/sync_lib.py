#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_lib.py -- vendor the HoMM5 conversion tool-chain into ``lib/vendor/``.

The GUI is pure standard library, but the conversion is done by the project's
own verified tools (``homm5/tools/*`` + ``scripts/*``).  They are copied
**verbatim** so ``gui/convert/homm5`` is self-contained and ``--check`` can
prove no local edit drifted from the repository.

Usage
-----
    python -B sync_lib.py            # copy / refresh lib/vendor/
    python -B sync_lib.py --check    # report drift, write nothing (exit 1 on drift)
    python -B sync_lib.py --list     # print the resolved file list

``--check`` compares SHA-256 against MANIFEST.json and also detects gained /
lost dependencies, so a stale release is visible instead of silently wrong.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(HERE, "lib", "vendor")
MANIFEST = os.path.join(VENDOR, "MANIFEST.json")

# Repository layout mirrored at runtime under <work>/run (import search order).
LAYOUT = (
    ("homm5/tools", "homm5", "tools"),
    ("scripts", "scripts", ""),
)

# Entry points invoked by h5_pipeline / h5_inventory.  Everything else is a
# transitive dependency pulled in by the closure walk.
SEEDS = (
    "xdb", "inventory", "prune_extract", "restore_pruned_docs", "pak_io",
    "geom_to_bma", "geom_to_bms", "gr2_to_bsa", "gr2", "geometry", "kbmath",
    "fetch_textures", "batch_convert", "build_delivery", "verify_output",
    "build_cms", "rebuild_bsa_boxes",
    "cms_writer", "cms_reader", "bsa_anim_boxes", "bsa_io",
    "bms_reader", "bms_writer", "dds_decoder", "png2dds", "dds_dxt1_compress",
    "emit_delivery_docs", "emit_manual_steps", "alpha_blend_align",
    "rename_space_textures", "texture_alpha", "plan_batch", "report",
)


def repo_root(start=HERE):
    cur = os.path.abspath(start)
    for _ in range(8):
        if os.path.isfile(os.path.join(cur, "homm5", "tools", "batch_convert.py")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    raise SystemExit(
        "cannot locate the repository root above %s\n"
        "  (expected homm5/tools/batch_convert.py)" % start)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def module_index(root):
    index = {}
    for rel, _a, _b in LAYOUT:
        d = os.path.join(root, rel)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith(".py"):
                index.setdefault(f[:-3], []).append(os.path.join(d, f))
    return index


def imports_of(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    mods = set()
    for m in re.finditer(r"^\s*import\s+([A-Za-z_][\w.]*)", text, re.M):
        mods.add(m.group(1).split(".")[0])
    for m in re.finditer(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import", text, re.M):
        mods.add(m.group(1).split(".")[0])
    return mods


def closure(root):
    index = module_index(root)
    missing = [s for s in SEEDS if s not in index]
    if missing:
        raise SystemExit("seed module(s) not found: %s" % ", ".join(missing))
    seen = {}
    stack = list(SEEDS)
    while stack:
        mod = stack.pop()
        if mod in seen or mod not in index:
            continue
        seen[mod] = list(index[mod])
        for path in index[mod]:
            for dep in imports_of(path):
                if dep not in seen:
                    stack.append(dep)
    return seen


def flat_files(files):
    return [(mod, path) for mod in sorted(files) for path in files[mod]]


def rel_target(root, path):
    return os.path.relpath(path, root)


def build_manifest(root, files):
    rows = []
    for mod, src in flat_files(files):
        rows.append({"module": mod,
                     "source": rel_target(root, src).replace("\\", "/"),
                     "sha256": sha256_file(src),
                     "bytes": os.path.getsize(src)})
    return {
        "schema_version": 1,
        "generator": "gui/convert/homm5/sync_lib.py",
        "repo_root": root,
        "layout": ["homm5/tools", "scripts"],
        "seeds": list(SEEDS),
        "modules": len(files),
        "count": len(rows),
        "files": rows,
    }


def do_copy(root, files):
    copied = 0
    for mod, src in flat_files(files):
        dst = os.path.join(VENDOR, rel_target(root, src))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isfile(dst) and sha256_file(dst) == sha256_file(src):
            continue
        shutil.copyfile(src, dst)
        copied += 1
    manifest = build_manifest(root, files)
    os.makedirs(VENDOR, exist_ok=True)
    with open(MANIFEST, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    return copied, manifest


def do_check(root, files):
    problems = []
    if not os.path.isfile(MANIFEST):
        return ["lib/vendor/MANIFEST.json is missing -- run sync_lib.py"]
    with open(MANIFEST, encoding="utf-8") as fh:
        old = json.load(fh)
    old_rows = {(r["module"], r["source"]): r for r in old.get("files", [])}
    new_rows = {(r["module"], r["source"]): r
                for r in build_manifest(root, files)["files"]}
    for key in sorted(set(old_rows) - set(new_rows)):
        problems.append("stale vendor entry: %s" % (key[1],))
    for key in sorted(set(new_rows) - set(old_rows)):
        problems.append("missing vendor entry: %s" % (key[1],))
    for key in sorted(set(old_rows) & set(new_rows)):
        if old_rows[key]["sha256"] != new_rows[key]["sha256"]:
            problems.append("drift: %s (repo %s != manifest %s)"
                            % (key[1], new_rows[key]["sha256"][:12],
                               old_rows[key]["sha256"][:12]))
    for key, row in sorted(old_rows.items()):
        path = os.path.join(VENDOR, row["source"])
        if not os.path.isfile(path):
            problems.append("vendored file missing: %s" % row["source"])
        elif sha256_file(path) != row["sha256"]:
            problems.append("vendored file was edited locally: %s" % row["source"])
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="report drift, write nothing")
    ap.add_argument("--list", action="store_true", help="print resolved files and exit")
    ap.add_argument("--root", default=None, help="repository root (default: auto-detect)")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root) if args.root else repo_root()
    files = closure(root)
    if args.list:
        for mod, path in flat_files(files):
            print("%-24s %s" % (mod, rel_target(root, path)))
        print("-- %d module(s), %d file(s)" % (len(files), len(flat_files(files))))
        return 0
    if args.check:
        problems = do_check(root, files)
        if problems:
            print("[FAIL] %d problem(s):" % len(problems))
            for p in problems:
                print("   " + p)
            return 1
        print("[OK] lib/vendor matches the repository (%d modules)" % len(files))
        return 0
    copied, manifest = do_copy(root, files)
    print("[done] %d file(s) copied, %d module(s) / %d file(s) vendored -> %s"
          % (copied, manifest["modules"], manifest["count"], VENDOR))
    return 0


if __name__ == "__main__":
    sys.exit(main())
