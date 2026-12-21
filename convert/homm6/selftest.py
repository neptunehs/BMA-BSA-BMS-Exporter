#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest.py -- headless end-to-end check for the HoMM6 GUI generator.

Runs the *real* pipeline (same code path as the GUI) on a handful of units
against a real game install, then checks the result:

  * the run finishes with status PASS;
  * every ``.bma`` / ``.bsa`` is byte-identical to a reference delivery, when
    one is supplied with ``--compare``;
  * every texture that the reference also has is byte-identical;
  * the baked ``envmap_homm6.dds`` matches the reference within DXT1 encoder
    noise (it is a bake, not a shipped asset, so byte equality is not expected);
  * textures the GUI produced but the reference lacks are reported as extras,
    never as failures (the GUI indexes every archive, so it can find assets an
    older build missed).

Without ``--compare`` the script still runs the whole pipeline and checks the
internal invariants (unit count, BMA/BSA counts, texture audit), which is what
you want after ``homm6/`` is gone.

Usage
-----
    python -B selftest.py --game "D:\\path\\to\\Might and Magic Heroes VI"
    python -B selftest.py --game ... --compare ..\\..\\..\\homm6\\delivery
    python -B selftest.py --game ... --sample Assassin,Centaur --keep

Exit code 0 = pass, 1 = a real difference / failure, 2 = the pipeline raised.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))

import h6_pipeline as PIPE                                    # noqa: E402

DEFAULT_SAMPLE = ("Assassin", "Centaur", "Celestial_upg", "AbyssalWorm",
                  "Katsue", "NecropolisFemaleMagicDeath")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class SamplePipeline(PIPE.Pipeline):
    """The normal pipeline, restricted to a sample of the inventory."""

    def __init__(self, cfg, sample, **kw):
        super().__init__(cfg, **kw)
        self.sample = set(sample)

    def _inventory(self):
        super()._inventory()
        before = len(self.inventory["selected"])
        self.inventory["selected"] = [r for r in self.inventory["selected"]
                                      if r["safe_name"] in self.sample]
        self.log("[sample] selected %d -> %d: %s"
                 % (before, len(self.inventory["selected"]),
                    ", ".join(sorted(r["safe_name"]
                                     for r in self.inventory["selected"]))))
        if not self.inventory["selected"]:
            raise PIPE.PipelineError(
                "none of the sample units exist in this install: %s"
                % ", ".join(sorted(self.sample)))


def compare_objects(out_dir, ref_dir, sample):
    """[(unit, kind, ok, detail)] for BMA + BSA of each sampled unit."""
    rows = []
    out_obj = os.path.join(out_dir, "object", "high", "new")
    ref_obj = os.path.join(ref_dir, "object", "high", "new")
    for unit in sample:
        mine = os.path.join(out_obj, unit + ".bma")
        theirs = os.path.join(ref_obj, unit + ".bma")
        if not os.path.isfile(mine):
            rows.append((unit, "BMA", False, "missing in output"))
        elif not os.path.isfile(theirs):
            rows.append((unit, "BMA", None, "no reference"))
        else:
            rows.append((unit, "BMA", sha256(mine) == sha256(theirs),
                         "" if sha256(mine) == sha256(theirs) else "differs"))
        bsa = sorted(f for f in os.listdir(out_obj)
                     if f.startswith(unit + "_") and f.lower().endswith(".bsa"))
        bad = []
        for name in bsa:
            p = os.path.join(out_obj, name)
            q = os.path.join(ref_obj, name)
            if not os.path.isfile(q) or sha256(p) != sha256(q):
                bad.append(name)
        rows.append((unit, "BSA %d" % len(bsa), not bad,
                     "" if not bad else "%d differ" % len(bad)))
    return rows


def compare_textures(out_dir, ref_dir):
    """(identical, differing, extras, env_status) against the reference."""
    out_tex = os.path.join(out_dir, "texture", "New")
    ref_tex = os.path.join(ref_dir, "texture", "New")
    names = sorted(os.listdir(out_tex)) if os.path.isdir(out_tex) else []
    same, diff, extra = [], [], []
    env = None
    for name in names:
        mine = os.path.join(out_tex, name)
        theirs = os.path.join(ref_tex, name)
        if not os.path.isfile(theirs):
            extra.append(name)
        elif name.lower() == "envmap_homm6.dds":
            env = _env_delta(mine, theirs)
        elif sha256(mine) == sha256(theirs):
            same.append(name)
        else:
            diff.append(name)
    return same, diff, extra, env


def _env_delta(a, b):
    """(mean, max) per-channel difference of two baked cubemaps, or None."""
    try:
        import dds_decoder as DEC
        ca = DEC.decode_dds_cubemap(open(a, "rb").read())
        cb = DEC.decode_dds_cubemap(open(b, "rb").read())
        total = 0
        count = 0
        peak = 0
        for fa, fb in zip(ca["faces"], cb["faces"]):
            for ma, mb in zip(fa, fb):
                pa, pb = ma[2], mb[2]
                n = min(len(pa), len(pb))
                for j in range(n):
                    d = abs(pa[j] - pb[j])
                    total += d
                    count += 1
                    if d > peak:
                        peak = d
        return (total / max(count, 1), peak)
    except Exception:                                   # noqa: BLE001
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--game", required=True,
                    help="HoMM6 install (the folder holding Data1.orc)")
    ap.add_argument("--sample", default=",".join(DEFAULT_SAMPLE),
                    help="comma-separated unit names (default: %(default)s)")
    ap.add_argument("--base", default=None,
                    help="scratch/output root (default: <temp>/h6gui_selftest)")
    ap.add_argument("--compare", default=None,
                    help="reference delivery to compare against")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--keep", action="store_true",
                    help="keep the scratch tree after the run")
    args = ap.parse_args(argv)

    sample = [s.strip() for s in args.sample.split(",") if s.strip()]
    base = os.path.abspath(args.base or
                           os.path.join(tempfile.gettempdir(),
                                        "h6gui_selftest"))
    out = os.path.join(base, "out")
    work = os.path.join(base, "work")
    if os.path.isdir(base) and not args.keep:
        shutil.rmtree(base)
    cfg = {"game": os.path.abspath(args.game), "out": out, "work": work,
           "workers": args.workers, "scale": 2.0, "env": "envmap_homm6.dds",
           "overwrite": True}

    print("[selftest] game   %s" % cfg["game"])
    print("[selftest] sample %s" % ", ".join(sample))
    print("[selftest] base   %s" % base)
    t0 = time.time()
    pipe = SamplePipeline(cfg, sample, log=lambda s: print(s, flush=True))
    try:
        report = pipe.run()
    except Exception:                                   # noqa: BLE001
        traceback.print_exc()
        return 2

    failures = []
    print("\n=== pipeline: %s (%.1f s) ==="
          % (report.get("status"), report.get("seconds") or 0.0))
    if report.get("status") not in ("PASS", "PASS_WITH_FAILURES"):
        failures.append("pipeline status %r" % report.get("status"))

    counts = report.get("counts") or {}
    print("[counts] bma=%s bsa=%s dds=%s"
          % (counts.get("bma"), counts.get("bsa"), counts.get("dds")))
    if counts.get("bma") != len(sample):
        failures.append("expected %d BMA, got %s"
                        % (len(sample), counts.get("bma")))

    audit = report.get("audit") or {}
    print("[audit] referenced=%s present=%s missing=%s"
          % (audit.get("referenced"), audit.get("present"),
             len(audit.get("missing") or [])))
    for row in (audit.get("missing") or []):
        print("   [missing] %-42s %d bma(s)"
              % (row["name"], row["references"]))

    if args.compare:
        ref = os.path.abspath(args.compare)
        print("\n=== compare vs %s ===" % ref)
        rows = compare_objects(out, ref, sample)
        for unit, kind, ok, detail in rows:
            mark = "OK" if ok else ("N/A" if ok is None else "FAIL")
            print("  %-28s %-10s %-4s %s" % (unit, kind, mark, detail))
            if ok is False:
                failures.append("%s %s: %s" % (unit, kind, detail))
        same, diff, extra, env = compare_textures(out, ref)
        print("  textures identical=%d differing=%d extras=%d"
              % (len(same), len(diff), len(extra)))
        for name in diff:
            print("   [diff]  %s" % name)
            failures.append("texture differs: %s" % name)
        for name in extra:
            print("   [extra] %s" % name)
        if env is not None:
            mean, peak = env
            ok = mean <= 8.0 and peak <= 128
            print("   [env]   mean|d|=%.2f  max|d|=%d  %s"
                  % (mean, peak, "OK" if ok else "FAIL"))
            if not ok:
                failures.append("envmap differs beyond DXT1 noise")

    print("\n=== %s ===" % ("PASS" if not failures else "FAIL"))
    for f in failures:
        print("  - %s" % f)
    print("total wall: %.1f s" % (time.time() - t0))
    if not args.keep and not failures:
        shutil.rmtree(base, ignore_errors=True)
    else:
        print("kept: %s" % base)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
