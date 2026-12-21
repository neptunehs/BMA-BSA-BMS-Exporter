#!/usr/bin/env python3
"""One-shot repair: remove whitespace from delivered texture names (H2.7.3).

Why
===
`textures.sub` is whitespace separated, so a texture whose file name contains a
space can never get a row; the engine then stays on `ALPHAFUNC=ALWAYS` and a
masked material cannot be cut at all.  The user also judged KB asset names with
spaces unsupported (2026-10-31).  `geom_to_bma.resolve_texture` now sanitises at
naming time, but builds made before that fix carry the old names — this tool
rewrites them **without changing any length**: every whitespace byte inside the
name becomes `_`.

That constraint is deliberate: the material string is length-prefixed and the
sections after it have no padding, so a longer/shorter name would shift every
following byte.  `\s` -> `_` is byte-for-byte, which lets the tool assert that
the only changed bytes are exactly those spaces.

What it touches
===============
* `<stem>.bma` / `<stem>.bms`: the `texDiffuse` string inside the material
  section (verified: changes ⊆ the space positions).
* `<stem>.kbmap.json`: `materials[i].diffuse` (the source `texture_entry` is
  left alone — it still points at the original pak document).
* `<texture-dir>/*.dds`: the DDS file is renamed.

Usage
=====
    python -B homm5/tools/rename_space_textures.py            # dry-run
    python -B homm5/tools/rename_space_textures.py --apply
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                       # homm5/
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import bma_writer as bw          # noqa: E402
import bms_reader                # noqa: E402


def new_name(old):
    return re.sub(r"\s+", "_", old)


def diff_ok(old_bytes, new_bytes, replacements):
    """Every changed byte is a whitespace -> '_' inside one of *replacements*."""
    if len(old_bytes) != len(new_bytes):
        return False
    for i, (a, b) in enumerate(zip(old_bytes, new_bytes)):
        if a != b:
            if a not in b" \t" or b != ord("_"):
                return False
            # must sit inside a name we meant to rewrite
            if not any(s <= i < s + len(n) for s, n in replacements):
                return False
    return True


def collect_names(paths):
    """{old_name: set(files)} over every `texDiffuse` that contains whitespace."""
    found = {}
    for path in paths:
        info = bms_reader.read_bms(path)
        raw = info["material_data_raw"] or b""
        for key, vt, val, _off in bw.iter_material_entries(raw):
            if vt != 6 or key != "texDiffuse":
                continue
            name = bytes(val[4:]).split(b"\x00")[0].decode("utf-8", "replace")
            if name and re.search(r"\s", name):
                found.setdefault(name, set()).add(path)
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--roots", nargs="*",
                    default=[os.path.join(ROOT, "out", "full", "bma"),
                             os.path.join(ROOT, "out", "full", "bms")])
    ap.add_argument("--texture-dir",
                    default=os.path.join(ROOT, "delivery", "all", "texture"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)

    files = []
    for root in args.roots:
        for ext in ("*.bma", "*.bms"):
            files.extend(sorted(glob.glob(os.path.join(root, ext))))

    names = collect_names(files)
    if not names:
        print("no texture name contains whitespace; nothing to do")
        return 0

    print("%d distinct name(s) with whitespace, %d file(s) reference them:"
          % (len(names), len(set().union(*names.values()))))
    for old in sorted(names):
        print("  %-52s -> %s  (%d file(s))"
              % (old, new_name(old), len(names[old])))
        if len(old) != len(new_name(old)):
            print("[error] length changes for %r; refusing (the name is "
                  "length-prefixed)" % old, file=sys.stderr)
            return 4

    changed_files = 0
    changed_names = 0
    report = {"names": {old: sorted(os.path.relpath(p, REPO).replace("\\", "/")
                                    for p in fs)
                        for old, fs in names.items()},
              "files": []}
    for path in files:
        rel = os.path.relpath(path, REPO).replace("\\", "/")
        with open(path, "rb") as fh:
            data = fh.read()
        info = bms_reader.read_bms(path)
        raw = info["material_data_raw"] or b""
        if not raw:
            continue
        start = data.find(raw)
        if start < 0 or data.find(raw, start + 1) >= 0:
            print("[error] %s: material section not uniquely locatable" % rel,
                  file=sys.stderr)
            return 5
        new_raw = raw
        applied = []
        applied_names = set()
        for old in names:
            ob, nb = old.encode("utf-8"), new_name(old).encode("utf-8")
            n = new_raw.count(ob)
            if not n:
                continue
            positions = [m.start() for m in re.finditer(re.escape(ob), new_raw)]
            new_raw = new_raw.replace(ob, nb)
            applied.extend((p, ob) for p in positions)
            applied_names.add(old)
            changed_names += 1
        if not applied:
            continue
        if len(new_raw) != len(raw) or not diff_ok(raw, new_raw, applied):
            print("[error] %s: unexpected byte changes; aborting" % rel,
                  file=sys.stderr)
            return 6
        # any copy of the name OUTSIDE the material section would stay stale
        outside = 0
        for old in names:
            ob = old.encode("utf-8")
            outside += data.count(ob) - raw.count(ob)
        if outside:
            print("[warn] %s: %d name occurrence(s) outside the material section"
                  % (rel, outside))
        changed_files += 1
        report["files"].append({"file": rel,
                                "names": sorted(applied_names)})
        if args.apply:
            out = data[:start] + new_raw + data[start + len(raw):]
            with open(path, "wb") as fh:
                fh.write(out)
            kb = os.path.splitext(path)[0] + ".kbmap.json"
            if os.path.exists(kb):
                with io.open(kb, encoding="utf-8") as fh:
                    rep = json.load(fh)
                for m in rep.get("materials") or []:
                    if m.get("diffuse") and re.search(r"\s", m["diffuse"]):
                        m["diffuse"] = new_name(m["diffuse"])
                with io.open(kb, "w", encoding="utf-8") as fh:
                    json.dump(rep, fh, ensure_ascii=False, indent=1)

    renamed = 0
    for old in sorted(names):
        src = os.path.join(args.texture_dir, old)
        dst = os.path.join(args.texture_dir, new_name(old))
        if os.path.exists(src):
            print("%s %s -> %s"
                  % ("RENAME" if args.apply else "WOULD RENAME",
                     old, new_name(old)))
            if args.apply:
                os.replace(src, dst)
            renamed += 1
        elif os.path.exists(dst):
            print("already renamed: %s" % new_name(old))
        else:
            print("[warn] no DDS on disk for %r" % old)

    report["files_changed"] = changed_files
    report["dds_renamed"] = renamed
    if args.report:
        os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)
        with io.open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1)
        print("report: %s" % os.path.relpath(args.report, REPO))

    print("%s: %d material-section file(s), %d DDS renamed"
          % ("APPLIED" if args.apply else "DRY-RUN", changed_files, renamed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
