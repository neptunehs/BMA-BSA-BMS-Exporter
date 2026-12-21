#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_lib.py -- vendor the HoMM6 conversion tool-chain into ``lib/vendor/``.

The GUI itself is pure standard library, but the conversion is done by the
project's own verified tools (``homm6/tools/*``, ``scripts/*``,
``gui/bma-viewer/lib/*``).  Those are copied **verbatim** here so that
``gui/convert/homm6`` stays a self-contained release, exactly like every other
tool-set under ``gui/``.

Nothing is edited on the way through: the copy is byte-identical, and the
runtime recreates the *original repository layout* under a scratch run root, so
each vendored module keeps resolving its imports the way it does in the repo
(``homm6/tools`` -> ``scripts`` -> ``gui/bma-viewer/lib``).

Usage
-----
    python -B sync_lib.py            # copy / refresh lib/vendor/
    python -B sync_lib.py --check    # report drift, write nothing
    python -B sync_lib.py --list     # print the resolved file list

``--check`` exits 1 when a vendored file differs from the repository copy or
when the dependency closure gained / lost a module, so a stale release is
detectable instead of silently wrong.  When the release is copied out of the
repository (no ``homm6/tools/gobj_to_bma.py`` above it), ``--check`` falls back
to verifying ``lib/vendor/`` against its own ``MANIFEST.json``.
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

# Repository layout that the vendored tree mirrors.  The order is the import
# search order used by the tools themselves.
LAYOUT = (
    ("homm6/tools", "homm6", "tools"),
    ("scripts", "scripts", ""),
    ("gui/bma-viewer/lib", "gui", os.path.join("bma-viewer", "lib")),
)

# Entry points actually invoked by the GUI (h6_pipeline / h6_textures /
# h6_env).  Everything else is pulled in as a transitive dependency.
SEEDS = (
    "orc_io",              # .orc reader (vendored from orkdec, see its docstring)
    "mat_scan",            # section-3 material census
    "mat_plan",            # per-material decision table
    "tex_stats",           # DDS pixel statistics (needs numpy)
    "tex_to_kb",           # DDS/TGA normalisation helpers (stem resolution)
    "make_ghost_tex",      # ghost composite textures (needs numpy)
    "gobj_to_bma",         # .gobj -> .bma
    "gobj_to_bsa",         # .gobj -> .bsa (needs numpy)
    "gobj_bind_validate",  # bind-pose gate used by both writers
    "gobj_extract",        # animation / skeleton extraction
    "gobj_parse",          # section tree reader
    "bma_model",           # read-back for the texture audit / hide gate
    "bsa_io",              # .bsa writer / reader
    "dds_decoder",         # DDS decode (env bake, texture stats)
    "dds_dxt1_compress",   # DXT writers (TGA transcode, ghost textures)
    "make_cubemap",        # KB cubemap container (env bake)
)


def find_repo_root(start=HERE):
    """Return the repository root above *start*, or None when absent."""
    cur = os.path.abspath(start)
    for _ in range(8):
        if os.path.isfile(os.path.join(cur, "homm6", "tools",
                                      "gobj_to_bma.py")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def repo_root(start=HERE):
    """Walk up until ``homm6/tools/gobj_to_bma.py`` is found."""
    root = find_repo_root(start)
    if root is not None:
        return root
    raise SystemExit(
        "cannot locate the repository root above %s\n"
        "  (expected homm6/tools/gobj_to_bma.py)\n"
        "  run this script from inside the bmabms2obj checkout" % start)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def module_index(root):
    """module name -> list of paths, in the tools' import search order.

    A name may exist in more than one of the three directories (``bsa_io``,
    ``dds_decoder``, ``bma_writer``, ``bms_reader``/``bms_writer`` all do) and
    the copies are **not** identical.  Which one wins depends on the ``sys.path``
    order a given tool installs, so all of them are vendored at their original
    repository path and the runtime resolution stays exactly the same.
    """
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
    """Top-level module names imported by *path* (regex, good enough here)."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    mods = set()
    for m in re.finditer(r"^\s*import\s+([A-Za-z_][\w.]*)", text, re.M):
        mods.add(m.group(1).split(".")[0])
    for m in re.finditer(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import", text, re.M):
        mods.add(m.group(1).split(".")[0])
    return mods


def closure(root):
    """Transitive closure of SEEDS -> {module: [repo path, ...]}."""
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
    """[(module, repo path)] -- one row per physical vendored file."""
    rows = []
    for mod in sorted(files):
        for path in files[mod]:
            rows.append((mod, path))
    return rows


def rel_target(root, path):
    """Where a repository file goes inside lib/vendor/ (same relative path)."""
    return os.path.relpath(path, root)


def build_manifest(root, files):
    rows = []
    for mod, src in flat_files(files):
        rows.append({
            "module": mod,
            "source": rel_target(root, src).replace("\\", "/"),
            "sha256": sha256_file(src),
            "bytes": os.path.getsize(src),
        })
    return {
        "schema_version": 1,
        "generator": "gui/convert/homm6/sync_lib.py",
        "repo_root": root,
        "layout": ["homm6/tools", "scripts", "gui/bma-viewer/lib"],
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
        problems.append("lib/vendor/MANIFEST.json is missing -- run sync_lib.py")
        return problems
    with open(MANIFEST, encoding="utf-8") as fh:
        old = json.load(fh)
    old_rows = {(r["module"], r["source"]): r for r in old.get("files", [])}
    new_rows = {(r["module"], r["source"]): r
                for r in build_manifest(root, files)["files"]}
    for key in sorted(set(old_rows) - set(new_rows)):
        problems.append("stale vendor entry (no longer needed): %s" % (key[1],))
    for key in sorted(set(new_rows) - set(old_rows)):
        problems.append("missing vendor entry (new dependency): %s" % (key[1],))
    for key in sorted(set(old_rows) & set(new_rows)):
        if old_rows[key]["sha256"] != new_rows[key]["sha256"]:
            problems.append("drift: %s (repo %s != vendored %s)"
                            % (key[1], new_rows[key]["sha256"][:12],
                               old_rows[key]["sha256"][:12]))
    for key, row in sorted(old_rows.items()):
        path = os.path.join(VENDOR, row["source"])
        if not os.path.isfile(path):
            problems.append("vendored file missing: %s" % row["source"])
        elif sha256_file(path) != row["sha256"]:
            problems.append("vendored file was edited locally: %s" % row["source"])
    return problems


def check_vendored_only():
    """Verify lib/vendor/ against its own MANIFEST (no source tree needed)."""
    problems = []
    if not os.path.isfile(MANIFEST):
        return ["lib/vendor/MANIFEST.json is missing -- run sync_lib.py"]
    with open(MANIFEST, encoding="utf-8") as fh:
        man = json.load(fh)
    for row in man.get("files", []):
        path = os.path.join(VENDOR, row["source"])
        if not os.path.isfile(path):
            problems.append("vendored file missing: %s" % row["source"])
        elif sha256_file(path) != row["sha256"]:
            problems.append("vendored file was edited locally: %s" % row["source"])
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="report drift instead of copying")
    ap.add_argument("--list", action="store_true",
                    help="print the resolved module list and exit")
    ap.add_argument("--root", default=None,
                    help="repository root (default: auto-detect)")
    args = ap.parse_args(argv)

    if args.root:
        root = os.path.abspath(args.root)
        if find_repo_root(root) != root:
            raise SystemExit("--root does not look like the bmabms2obj "
                             "checkout: %s" % root)
    else:
        root = find_repo_root()
    if root is None:
        if args.check:
            print("[info] no source tree above %s; checking lib/vendor/ only"
                  % HERE)
            problems = check_vendored_only()
            if problems:
                print("[FAIL] %d problem(s):" % len(problems))
                for p in problems:
                    print("   " + p)
                return 1
            print("[OK] lib/vendor/ matches its MANIFEST")
            return 0
        root = repo_root()
    files = closure(root)
    if args.list:
        for mod, path in flat_files(files):
            print("%-24s %s" % (mod, rel_target(root, path)))
        print("-- %d module(s), %d file(s), %d bytes"
              % (len(files), len(flat_files(files)),
                 sum(os.path.getsize(p) for _m, p in flat_files(files))))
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
