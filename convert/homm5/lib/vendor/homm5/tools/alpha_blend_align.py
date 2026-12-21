#!/usr/bin/env python3
"""Align `blend` with the alpha-cutout registry (2026-10-31).

Why this exists
===============
`.trellis/spec/backend/textures-sub.md` §12.3 fixes the recipe for a *masked*
source material:

    blend = 0  +  alpharef = round(clip*255)  +  a `<name>.dds 1` row in an
    effective `textures.sub`

`blend=3` is **not** a cutout: `ALPHAREF` only discards texels at or below the
threshold, and everything above it is then alpha-blended — the surviving
silhouette reads as a translucent sheet ("gauze") and, because the material
still writes depth, hides the layer behind it (black seams).  HoMM5's
`AM_ALPHA_TEST` therefore has to be written as `BLEND_OPAQUE`.

`geom_to_bma.plan_materials` cannot decide this on its own: whether a texture
can actually be cut depends on `emit_delivery_docs.py`'s registry (a row is
only emitted when the delivered `.dds` really has alpha texels below the
threshold, and never for a name containing whitespace).  So the flip is a
post-pass over the finished build, driven by that registry.

What it touches
===============
* `<stem>.bma` / `<stem>.bms`: `payload[5:9]` (`+0x18` blend) of the matching
  material blocks -> 0.  Nothing else in the file changes (verified by a
  byte-diff assertion); geometry, animation and texture names are untouched.
* `<stem>.kbmap.json`: `materials[i].blend = 0`, `materials[i].native_cutout =
  true`, and the model-level `alpha_textures` list (the textures that must be
  registered) so `build_delivery`'s manifest and `emit_manual_steps` stay
  truthful.

A masked material whose texture got **no** row (no alpha channel, fully
opaque, or a name with a space) is left at `blend=3`: with no row the engine
stays on `ALPHAFUNC=ALWAYS`, so nothing can be cut, and `blend=3` is the
documented fallback (`textures-sub.md` §12.3 last row) — writing 0 there would
paint the cards solid.

Usage
=====
    python -B homm5/tools/alpha_blend_align.py               # dry-run
    python -B homm5/tools/alpha_blend_align.py --apply
    python -B homm5/tools/alpha_blend_align.py --apply --report out/full/alpha_blend_align.json
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                      # homm5/
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import bma_writer as bw          # noqa: E402
import bms_reader                # noqa: E402

BLEND_OFF_IN_PAYLOAD = 5        # payload[5:9] == material +0x18
MASKED_MODE = "AM_ALPHA_TEST"


def read_registry(path):
    """`textures.sub.add` -> {basename_lower: alpha_flag}. `//`/`@` skipped."""
    out = {}
    if not os.path.exists(path):
        return out
    with io.open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("//") or s.startswith("@"):
                continue
            f = s.split()
            if len(f) >= 2:
                out[f[0].lower()] = f[1]
    return out


def material_blocks(raw):
    """Raw material section -> [{payload_off, tex}] in file order.

    A type-0 entry starts a block (its 57 B payload is the header this tool
    rewrites); the block's `texDiffuse` is the first type-6 diff entry before
    the next type-0 entry.
    """
    blocks, cur = [], None
    for key, vt, val, off in bw.iter_material_entries(raw):
        if vt == 0:
            cur = {"payload_off": off, "key": key, "tex": ""}
            blocks.append(cur)
        elif vt == 6 and key == "texDiffuse" and cur is not None and not cur["tex"]:
            cur["tex"] = bytes(val[4:]).split(b"\x00")[0].decode("utf-8", "replace")
    return blocks


def basename(name):
    return os.path.basename((name or "").replace("\\", "/")).strip().lower()


def plan_one(path, registry):
    """Decide the patches for one bma/bms. Returns (data, patched, changes, info)."""
    with open(path, "rb") as fh:
        data = fh.read()
    info = bms_reader.read_bms(path)
    raw = info["material_data_raw"]
    if not raw:
        return data, None, [], {"reason": "no material section"}
    start = data.find(raw)
    if start < 0 or data.find(raw, start + 1) >= 0:
        return data, None, [], {"reason": "material section not locatable/uniqu"}
    kbmap_path = os.path.splitext(path)[0] + ".kbmap.json"
    mats = []
    if os.path.exists(kbmap_path):
        with io.open(kbmap_path, encoding="utf-8") as fh:
            mats = json.load(fh).get("materials") or []

    per_block = []
    for i, blk in enumerate(material_blocks(raw)):
        payload = raw[blk["payload_off"]:blk["payload_off"] + 57]
        blend = bw.get_blend_mode(payload)
        mode = (mats[i].get("alpha_mode") if i < len(mats) else "") or ""
        tex = basename(blk["tex"])
        per_block.append({
            "index": i, "family": blk["key"], "tex": blk["tex"], "tex_key": tex,
            "alpha_mode": mode, "blend": blend,
            "registered": tex in registry, "abs_off": start + blk["payload_off"],
        })

    changes = []
    patched = bytearray(data)
    for b in per_block:
        if b["alpha_mode"] != MASKED_MODE or not b["registered"] or b["blend"] == 0:
            continue
        struct.pack_into("<I", patched, b["abs_off"] + BLEND_OFF_IN_PAYLOAD, 0)
        changes.append(b)
    return data, bytes(patched), changes, {
        "blocks": len(per_block), "materials_in_kbmap": len(mats),
        "per_block": per_block,
    }


def diff_offsets(a, b):
    return [i for i in range(len(a)) if a[i] != b[i]]


def check_diff(data, patched, changes):
    """Every changed byte must be one of the four blend bytes we intended."""
    allowed = set()
    for c in changes:
        for k in range(BLEND_OFF_IN_PAYLOAD, BLEND_OFF_IN_PAYLOAD + 4):
            allowed.add(c["abs_off"] + k)
    bad = [i for i in diff_offsets(data, patched) if i not in allowed]
    return bad


def update_kbmap(path, changes):
    kbmap_path = os.path.splitext(path)[0] + ".kbmap.json"
    if not os.path.exists(kbmap_path):
        return 0
    with io.open(kbmap_path, encoding="utf-8") as fh:
        rep = json.load(fh)
    mats = rep.get("materials") or []
    for c in changes:
        if c["index"] < len(mats):
            mats[c["index"]]["blend"] = 0
            mats[c["index"]]["native_cutout"] = True
    cut = [m.get("diffuse") for m in mats if m.get("native_cutout") and m.get("diffuse")]
    uniq = []
    for name in cut:
        if name not in uniq:
            uniq.append(name)
    if uniq:
        rep["alpha_textures"] = uniq
    with io.open(kbmap_path, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1)
    return len(changes)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--registry", default=os.path.join(ROOT, "delivery", "textures.sub.add"))
    ap.add_argument("--roots", nargs="*",
                    default=[os.path.join(ROOT, "out", "full", "bma"),
                             os.path.join(ROOT, "out", "full", "bms")])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)

    registry = read_registry(args.registry)
    if not registry:
        print("[error] registry is empty/missing: %s" % args.registry, file=sys.stderr)
        return 2
    print("registry: %d row(s) from %s" % (len(registry), os.path.relpath(args.registry, REPO)))

    files = []
    for root in args.roots:
        for ext in ("*.bma", "*.bms"):
            files.extend(sorted(glob.glob(os.path.join(root, ext))))

    total_blocks = total_changed = 0
    files_changed = 0
    skipped_masked = {}
    in_cutout_state = []
    report = {"registry_rows": len(registry), "files": []}
    for path in files:
        data, patched, changes, info = plan_one(path, registry)
        total_blocks += info.get("blocks") or 0
        rel = os.path.relpath(path, REPO).replace("\\", "/")
        for b in info.get("per_block") or []:
            if b["alpha_mode"] == MASKED_MODE and b["registered"] and b["blend"] == 0:
                in_cutout_state.append({"file": rel, "index": b["index"],
                                        "tex": b["tex"], "family": b["family"]})
            elif (b["alpha_mode"] == MASKED_MODE and not b["registered"]
                    and b["blend"] != 0):
                skipped_masked[b["tex_key"]] = skipped_masked.get(b["tex_key"], 0) + 1
        if not changes:
            continue
        bad = check_diff(data, patched, changes)
        if bad:
            print("[error] %s: %d byte(s) changed outside the blend DWORD; aborting"
                  % (rel, len(bad)), file=sys.stderr)
            return 3
        files_changed += 1
        total_changed += len(changes)
        report["files"].append({
            "file": rel,
            "blocks": [{"index": c["index"], "tex": c["tex"],
                        "family": c["family"], "blend_before": c["blend"]}
                       for c in changes],
        })
        if args.apply:
            with open(path, "wb") as fh:
                fh.write(patched)
            update_kbmap(path, changes)

    report["blocks_scanned"] = total_blocks
    report["blocks_changed"] = total_changed
    report["files_changed"] = files_changed
    report["blocks_in_cutout_state"] = len(in_cutout_state)
    report["cutout_blocks"] = in_cutout_state
    report["masked_without_row"] = dict(sorted(skipped_masked.items(), key=lambda kv: -kv[1]))
    if args.report:
        os.makedirs(os.path.dirname(args.report) or ".", exist_ok=True)
        with io.open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1)
        print("report: %s" % os.path.relpath(args.report, REPO))

    print("scanned %d file(s), %d material block(s)" % (len(files), total_blocks))
    print("%s: %d block(s) in %d file(s): blend -> 0 (masked + registered)"
          % ("APPLIED" if args.apply else "DRY-RUN", total_changed, files_changed))
    if skipped_masked:
        n = sum(skipped_masked.values())
        print("%d masked block(s) on %d texture(s) keep their blend: no registry row "
              "(see report.masked_without_row)" % (n, len(skipped_masked)))
        for tex, cnt in sorted(skipped_masked.items(), key=lambda kv: -kv[1])[:6]:
            print("   %-46s %d" % (tex, cnt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
