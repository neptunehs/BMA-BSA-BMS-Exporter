#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h5_pipeline.py -- HoMM5 install -> KB delivery, in one call.

Steps (reported to the caller for progress):

    prepare      validate install / output / work; mirror vendored tools to
                 <work>/run using the repository layout
    extract      extract data.pak then a2p1-data.pak (game folder read-only)
    prune        prune the unpack, restore kept untyped .xdb documents
    inventory    build model_inventory.json
    models       batch_convert --only-models
    clips        batch_convert --only-clips
    textures     batch_convert --only-textures (into <out>/texture)
    cms          build_cms.py -> collision_<stem>.cms + cms_report.json
    anim_boxes   rebuild_bsa_boxes.py -> bsa_v22/ + anim_boxes_report.json
    delivery     build_delivery.py --cms --bsa-v22 -> <out>
    audit        read back CMS / v2.2 BSA / manifest, record problems
    manifest     write <out>/convert_report.json

Only <out> and <work> are written.  The original game directory is always
opened read-only.  ``batch_convert``'s original v2.0 `bsa/` tree inside <work>
is never rewritten by the anim_boxes post-processor.
"""
from __future__ import annotations

import os
import struct
import threading
import time
import traceback

import h5_common as K
import h5_env
import h5_inventory

STEPS = ("prepare", "extract", "prune", "inventory", "models", "clips",
         "textures", "cms", "anim_boxes", "delivery", "audit", "manifest")


class PipelineCancelled(Exception):
    pass


class PipelineError(RuntimeError):
    pass


def _inside(child, parent):
    try:
        return os.path.commonpath([os.path.abspath(child),
                                   os.path.abspath(parent)]) == os.path.abspath(parent)
    except ValueError:
        return False


def _probe_bsa_tail(path):
    """Cheap v2.2 check: header + tail only, no full frame read."""
    with open(path, "rb") as fh:
        head = fh.read(20)
        ver = struct.unpack_from("<I", head, 0)[0]
        fc, bc = struct.unpack_from("<II", head, 8)
        stride = bc * 28 + 4
        base = 20 + fc * stride
        fh.seek(base)
        tail = fh.read(76)
    if len(tail) < 76:
        return {"ok": False, "error": "short v2.2 tail"}
    count = struct.unpack_from("<I", tail, 0)[0]
    boxes = []
    for i in range(min(count, 8)):
        mn = struct.unpack_from("<3f", tail, 4 + i * 24)
        mx = struct.unpack_from("<3f", tail, 16 + i * 24)
        boxes.append((mn, mx))
    problems = []
    if (ver >> 16, ver & 0xFFFF) != (2, 2):
        problems.append("version=%08X" % ver)
    if count != 3 or len(boxes) != 3:
        problems.append("box_count=%r" % count)
    for i, (mn, mx) in enumerate(boxes):
        if any(a > b for a, b in zip(mn, mx)):
            problems.append("box%d min>max" % i)
    return {"ok": not problems, "problems": problems, "version": "%08X" % ver,
            "box_count": count}


class Pipeline:
    def __init__(self, cfg, log=None, progress=None, cancel=None):
        self.cfg = cfg
        self._log = log or (lambda text: None)
        self._progress = progress or (lambda *a: None)
        self._cancel_event = cancel or threading.Event()
        self.paths = None
        self.env = None
        self.report = {}
        self.log_dir = None
        self._t0 = None
        self.results = []

    # ------------------------------------------------------------ helpers
    def log(self, text):
        self._log(text)

    def cancelled(self):
        return self._cancel_event.is_set()

    def _check_cancel(self):
        if self.cancelled():
            raise PipelineCancelled()

    def _step_progress(self, key, frac, msg=""):
        idx = STEPS.index(key) + 1
        self._progress(idx, len(STEPS), key, max(0.0, min(1.0, frac)), msg)

    def _begin(self, key, msg=""):
        self._check_cancel()
        self._step_progress(key, 0.0, msg)
        self.log("[step] %s" % key)

    def _run_tool(self, tool, args, log_name, timeout=None):
        self._check_cancel()
        result = K.run_tool(self.paths, tool, args,
                            os.path.join(self.log_dir, log_name),
                            cwd=self.paths["h5"], timeout=timeout,
                            cancel=self.cancelled)
        if result["cancelled"]:
            raise PipelineCancelled()
        if result["returncode"] != 0:
            raise PipelineError("%s failed (exit %d); see %s\n%s"
                                % (tool, result["returncode"], result["log"],
                                   result["tail"][-1200:]))
        return result

    def _batch_args(self, stage):
        a = ["--all", "--only-" + stage,
             "--inventory", os.path.join(self.paths["out"], "model_inventory.json"),
             "--out", self.paths["out"]]
        if self.cfg.get("filter"):
            a += ["--filter", self.cfg["filter"]]
        if self.cfg.get("limit"):
            a += ["--limit", str(self.cfg["limit"])]
        return a

    # ------------------------------------------------------------ run
    def run(self):
        self._t0 = time.time()
        try:
            for key in STEPS:
                self._begin(key)
                getattr(self, "_" + key)()
        except PipelineCancelled:
            self.log("[cancel] stopped by user")
            self.report["status"] = "CANCELLED"
        except (PipelineError, RuntimeError, OSError) as exc:
            self.log("[FAIL] %s: %s" % (type(exc).__name__, exc))
            self.report["status"] = "FAIL"
            self.report["error"] = "%s: %s" % (type(exc).__name__, exc)
            self.report["trace"] = traceback.format_exc()[-3000:]
            self.report["seconds"] = round(time.time() - self._t0, 1)
            raise
        self.report.setdefault("status", "PASS")
        self.report["seconds"] = round(time.time() - self._t0, 1)
        self._step_progress("manifest", 1.0)
        self.log("[done] %.1f s" % self.report["seconds"])
        return self.report

    # ------------------------------------------------------------ prepare
    def _prepare(self):
        cfg = self.cfg
        game, out, work = (os.path.abspath(cfg[k]) for k in ("game", "out", "work"))
        # Downstream steps launch subprocesses with cwd=<work>/run/homm5, so a
        # relative --out would silently resolve to a different tree.  Normalise
        # once here and let every later step use absolute paths.
        cfg["game"], cfg["out"], cfg["work"] = game, out, work
        self.env = h5_env.discover(game)
        if not self.env["ok"]:
            raise PipelineError(self.env["error"])
        for label, path in (("output", out), ("work", work)):
            if _inside(path, game):
                raise PipelineError("the %s folder must not be inside the read-only "
                                    "game folder: %s" % (label, path))
        if _inside(work, out):
            raise PipelineError("the work folder must not be inside the output folder")
        os.makedirs(out, exist_ok=True)
        if not cfg.get("overwrite") and os.listdir(out):
            raise PipelineError("output folder is not empty (%d item(s)) -- enable "
                                "overwrite or pick another folder" % len(os.listdir(out)))
        os.makedirs(work, exist_ok=True)
        self.paths = K.prepare_run_root(work, log=self.log)
        K.add_run_paths(self.paths)
        # One GUI run = one fresh report.  batch_convert merges earlier
        # `--only-*` records, so an old batch_report would double every model
        # when a work tree is reused (measured on the smoke run: 10 records
        # for 5 models).  The products themselves are rewritten in place.
        stale_report = os.path.join(self.paths["out"], "batch_report.json")
        if os.path.isfile(stale_report):
            os.remove(stale_report)
        self.log_dir = os.path.join(work, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.report["settings"] = {
            "game": game, "out": out, "work": work,
            "paks": self.env["paks"], "filter": cfg.get("filter") or "",
            "limit": cfg.get("limit") or 0, "fps": cfg.get("fps", 60.0),
        }
        self.report["tool_versions"] = K.vendor_versions()
        self.log("[env] %s" % h5_env.describe(self.env))
        self.log("[out] %s" % out)
        self._step_progress("prepare", 1.0)

    # ------------------------------------------------------------ extract
    def _extract(self):
        if self.cfg.get("skip_extract") and os.path.isdir(self.paths["extract"]) \
                and os.listdir(self.paths["extract"]):
            self.log("[extract] reusing existing tree %s (--skip-extract)"
                     % self.paths["extract"])
            self.report["extract"] = {"reused": True, "path": self.paths["extract"]}
            self._step_progress("extract", 1.0)
            return

        def progress(done, total, name):
            self._step_progress("extract", done / max(total, 1),
                                "%d/%d %s" % (done, total, name))
            if done % 5000 == 0:
                self.log("[extract] %d/%d %s" % (done, total, name))

        result = h5_inventory.extract_paks(self.env["paks"], self.paths["extract"],
                                           on_progress=progress,
                                           cancel=self.cancelled)
        self.report["extract"] = result
        self.log("[extract] %d entries, %s -> %s"
                 % (result["entries"], K.human_bytes(result["bytes"]),
                    self.paths["extract"]))
        self._step_progress("extract", 1.0)

    # ------------------------------------------------------------ prune
    def _prune(self):
        self._run_tool("prune_extract.py", ["--root", self.paths["extract"]],
                       "prune.log", timeout=3600)
        restored = h5_inventory.restore(self.env["paks"], self.paths["extract"],
                                        on_log=self.log)
        self.report["restore"] = restored
        self._step_progress("prune", 1.0)

    # ------------------------------------------------------------ inventory
    def _inventory(self):
        path = os.path.join(self.paths["out"], "model_inventory.json")
        self._run_tool("inventory.py", ["--out", path], "inventory.log",
                       timeout=3600)
        doc = K.read_json(path, {}) or {}
        rows = doc.get("rows", []) if isinstance(doc, dict) else doc
        if not rows:
            raise PipelineError("inventory produced no models: %s" % path)
        self.report["inventory"] = {"rows": len(rows), "path": path}
        self.log("[inventory] %d model document(s)" % len(rows))
        self._step_progress("inventory", 1.0)

    # ------------------------------------------------------------ stages
    def _models(self):
        self._run_tool("batch_convert.py", self._batch_args("models"),
                       "models.log", timeout=21600)
        rep = K.read_json(os.path.join(self.paths["out"], "batch_report.json"), {}) or {}
        n = len(rep.get("models") or [])
        self.log("[models] %d record(s), %d error(s)" % (n, len(rep.get("errors") or [])))
        self.report["models"] = {"records": n, "errors": len(rep.get("errors") or [])}
        self._step_progress("models", 1.0)

    def _clips(self):
        self._run_tool("batch_convert.py", self._batch_args("clips"),
                       "clips.log", timeout=21600)
        rep = K.read_json(os.path.join(self.paths["out"], "batch_report.json"), {}) or {}
        clips = sum(1 for _f in os.listdir(os.path.join(self.paths["out"], "bsa"))
                    if _f.lower().endswith(".bsa"))
        self.log("[clips] %d BSA file(s)" % clips)
        self.report["clips"] = {"bsa": clips}
        self._step_progress("clips", 1.0)

    def _textures(self):
        tex_dir = os.path.join(self.cfg["out"], "texture")
        args = self._batch_args("textures") + ["--tex-dir", tex_dir]
        self._run_tool("batch_convert.py", args, "textures.log", timeout=14400)
        dds = sum(1 for f in os.listdir(tex_dir) if f.lower().endswith(".dds"))
        self.log("[textures] %d DDS file(s) in %s" % (dds, tex_dir))
        self.report["textures"] = {"dds": dds}
        self._step_progress("textures", 1.0)

    def _cms(self):
        out = os.path.join(self.paths["out"], "cms")
        rpt = os.path.join(self.paths["out"], "cms_report.json")
        self._run_tool("build_cms.py",
                       ["--report", os.path.join(self.paths["out"], "batch_report.json"),
                        "--extract-root", self.paths["extract"],
                        "--out", out, "--out-report", rpt],
                       "cms.log", timeout=14400)
        rep = K.read_json(rpt, {}) or {}
        self.log("[cms] written=%d skipped=%d failed=%d (ai=%d / geometry=%d)"
                 % (rep.get("written", 0), rep.get("skipped", 0),
                    rep.get("failed", 0), rep.get("ai_sourced", 0),
                    rep.get("geometry_sourced", 0)))
        self.report["cms"] = {k: rep.get(k) for k in
                              ("written", "skipped", "failed", "ai_sourced",
                               "geometry_sourced")}
        self._step_progress("cms", 1.0)

    def _anim_boxes(self):
        out = os.path.join(self.paths["out"], "bsa_v22")
        rpt = os.path.join(self.paths["out"], "anim_boxes_report.json")
        self._run_tool("rebuild_bsa_boxes.py",
                       ["--bsa-dir", os.path.join(self.paths["out"], "bsa"),
                        "--bma-dir", os.path.join(self.paths["out"], "bma"),
                        "--out", out, "--out-report", rpt],
                       "anim_boxes.log", timeout=21600)
        rep = K.read_json(rpt, {}) or {}
        self.log("[anim_boxes] written=%d skipped=%d failed=%d warnings=%d"
                 % (rep.get("written", 0), rep.get("skipped", 0),
                    rep.get("failed", 0), rep.get("warnings", 0)))
        self.report["anim_boxes"] = {k: rep.get(k) for k in
                                     ("written", "skipped", "failed", "warnings")}
        self._step_progress("anim_boxes", 1.0)

    def _delivery(self):
        out = self.cfg["out"]
        self._run_tool("build_delivery.py",
                       ["--out", out,
                        "--bma", os.path.join(self.paths["out"], "bma"),
                        "--bms", os.path.join(self.paths["out"], "bms"),
                        "--bsa", os.path.join(self.paths["out"], "bsa"),
                        "--texture", os.path.join(out, "texture"),
                        "--cms", os.path.join(self.paths["out"], "cms"),
                        "--bsa-v22", os.path.join(self.paths["out"], "bsa_v22")],
                       "delivery.log", timeout=14400)
        self._step_progress("delivery", 1.0)

    # ------------------------------------------------------------ audit
    def _audit(self):
        out = self.cfg["out"]
        manifest_path = os.path.join(out, "manifest.json")
        manifest = K.read_json(manifest_path, None)
        if not manifest:
            raise PipelineError("delivery wrote no manifest.json")
        problems = []
        counts = {"models": 0, "bma": 0, "bms": 0, "collision": 0,
                  "clips": 0, "dds": 0}
        for m in manifest.get("models") or []:
            counts["models"] += 1
            counts["bma" if m.get("format") == "bma" else "bms"] += 1
            col = m.get("collision")
            if not col:
                problems.append("model %s has no collision field" % m.get("name"))
                continue
            p = os.path.join(out, *col.split("/"))
            if not os.path.isfile(p):
                problems.append("missing CMS %s" % col)
            elif os.path.getsize(p) != m.get("collision_bytes"):
                problems.append("CMS byte count mismatch %s" % col)
            else:
                counts["collision"] += 1
            for c in m.get("clips") or []:
                counts["clips"] += 1
                if c.get("version") != "2.2" or c.get("anim_boxes") != 3:
                    problems.append("clip %s is not marked v2.2/3 boxes" % c.get("file"))
                p = os.path.join(out, *c.get("file", "").split("/"))
                if not os.path.isfile(p):
                    problems.append("missing BSA %s" % c.get("file"))
                    continue
                probe = _probe_bsa_tail(p)
                if not probe["ok"]:
                    problems.append("BSA %s: %s" % (c.get("file"), probe["problems"]))
        counts["dds"] = sum(1 for f in os.listdir(os.path.join(out, "texture"))
                            if f.lower().endswith(".dds"))
        if (self.report.get("cms") or {}).get("failed"):
            problems.append("cms_report.json recorded failures")
        if (self.report.get("anim_boxes") or {}).get("failed"):
            problems.append("anim_boxes_report.json recorded failures")
        self.report["audit"] = {"counts": counts, "problems": problems,
                                "problem_count": len(problems)}
        self.log("[audit] %s; %d problem(s)"
                 % (counts, len(problems)))
        for p in problems[:20]:
            self.log("   [problem] %s" % p)
        self._step_progress("audit", 1.0)
        if problems:
            raise PipelineError("audit found %d problem(s); see convert_report.json"
                                % len(problems))

    # ------------------------------------------------------------ manifest
    def _manifest(self):
        out = self.cfg["out"]
        manifest_path = os.path.join(out, "manifest.json")
        detailed = dict(self.report)
        detailed.update({
            "generator": "gui/convert/homm5",
            "status": self.report.get("status", "PASS"),
            "steps": list(STEPS),
            "manifest_sha256": K.sha256_file(manifest_path),
            "results": self.results,
        })
        K.atomic_json(os.path.join(out, "convert_report.json"), detailed)
        self.log("[manifest] %s" % os.path.join(out, "convert_report.json"))
        self._step_progress("manifest", 1.0)
