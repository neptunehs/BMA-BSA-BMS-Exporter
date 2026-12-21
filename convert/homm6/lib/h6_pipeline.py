#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h6_pipeline.py -- HoMM6 install -> BMA/BSA package, in one call.

Steps (each one is reported to the caller so the GUI can show progress):

    prepare    validate the install / output / work directories, mirror the
               vendored tool-chain into ``<work>/run`` (repository layout)
    inventory  enumerate every ``*.orc``, hash every ``.gobj`` payload, resolve
               duplicates by archive priority (mod-aware, see h6_inventory)
    extract    write the selected models to ``<run>/homm6/out/orc/...``
    mat_scan   section-3 material census (``tools/mat_scan.py``)
    textures   resolve every referenced texture from every archive and write it
               into ``<out>/texture/New`` (byte-faithful, see h6_textures)
    env        bake ``envmap_homm6.dds`` from the install's own lat-long map
    tex_stats  pixel statistics of those textures (``tools/tex_stats.py``)
    plan       per-material decision table (``tools/mat_plan.py``)
    ghost      ghost-composite textures (``tools/make_ghost_tex.py``)
    convert    per unit: ``gobj_to_bma`` then ``gobj_to_bsa`` (parallel)
    audit      read the ``.bma`` files back, report missing texture references
    manifest   write ``manifest.json`` + ``convert_report.json``

The conversion commands are byte-for-byte the ones the verified v4 pipeline
used (``--bones nodes --scale 2.0 --env envmap_homm6.dds --plan ...
--overlay-offset 0.01`` and ``--hide-scale-zero --hide-bma``), so the output is
the same kind of package that was validated in game for the v4 delivery.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import os
import threading
import time
import traceback

import h6_common as K
import h6_env
import h6_inventory
import h6_textures

STEPS = ("prepare", "inventory", "extract", "mat_scan", "textures", "env",
         "tex_stats", "plan", "ghost", "convert", "audit", "manifest")


class PipelineCancelled(Exception):
    """Raised when the caller asked to stop."""


class PipelineError(RuntimeError):
    """A step failed; the message is user-facing."""


class Pipeline:
    """Runs the whole conversion.  One instance per GUI run."""

    def __init__(self, cfg, log=None, progress=None, cancel=None):
        self.cfg = cfg
        self._log = log or (lambda text: None)
        self._progress = progress or (lambda *a: None)
        self._cancel_event = cancel or threading.Event()
        self.paths = None
        self.report = {}
        self.state_dir = None
        self.log_dir = None
        self._t0 = None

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

    # ------------------------------------------------------------ run
    def run(self):
        t0 = time.time()
        self._t0 = t0
        cfg = self.cfg
        try:
            self._begin("prepare")
            self._prepare()
            self._begin("inventory")
            self._inventory()
            self._begin("extract")
            self._extract()
            self._begin("mat_scan")
            self._mat_scan()
            self._begin("textures")
            self._textures()
            self._begin("env")
            self._env()
            self._begin("tex_stats")
            self._tex_stats()
            self._begin("plan")
            self._plan()
            self._begin("ghost")
            self._ghost()
            self._begin("convert")
            self._convert()
            self._begin("audit")
            self._audit()
            self._begin("manifest")
            self._manifest()
        except PipelineCancelled:
            self.log("[cancel] stopped by user")
            self.report["status"] = "CANCELLED"
            self.report["seconds"] = round(time.time() - t0, 1)
            return self.report
        except (PipelineError, RuntimeError, OSError) as exc:
            self.log("[FAIL] %s: %s" % (type(exc).__name__, exc))
            self.report["status"] = "FAIL"
            self.report["error"] = "%s: %s" % (type(exc).__name__, exc)
            self.report["trace"] = traceback.format_exc()[-3000:]
            self.report["seconds"] = round(time.time() - t0, 1)
            raise
        self.report.setdefault("status", "PASS")
        self.report["seconds"] = round(time.time() - t0, 1)
        self._step_progress("manifest", 1.0)
        self.log("[done] %.1f s" % (time.time() - t0))
        return self.report

    # ------------------------------------------------------------ prepare
    def _prepare(self):
        cfg = self.cfg
        game = os.path.abspath(cfg["game"])
        out = os.path.abspath(cfg["out"])
        work = os.path.abspath(cfg["work"])
        if not os.path.isdir(game):
            raise PipelineError("game directory not found: %s" % game)
        if not h6_inventory.discover_archives(game):
            raise PipelineError("no .orc archive in %s -- pick the folder that "
                                "contains Data1.orc" % game)
        try:
            inside = os.path.commonpath([out, work]) == out
        except ValueError:                             # different drives
            inside = False
        if inside:
            raise PipelineError("the work directory must not be inside the "
                                "output directory")
        os.makedirs(out, exist_ok=True)
        if not cfg.get("overwrite"):
            existing = os.listdir(out)
            if existing:
                raise PipelineError(
                    "output directory is not empty (%d item(s)) -- enable "
                    "overwrite or pick an empty folder" % len(existing))
        os.makedirs(work, exist_ok=True)
        self.paths = K.prepare_run_root(work, log=self.log)
        self.state_dir = os.path.join(work, "state")
        self.log_dir = os.path.join(work, "logs")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.log_dir, exist_ok=True)
        os.makedirs(os.path.join(out, "object", "high", "new"), exist_ok=True)
        os.makedirs(os.path.join(out, "texture", "New"), exist_ok=True)
        K.add_run_paths(self.paths)
        self.log("[run] tools: %s" % self.paths["tools"])
        self.log("[out] %s" % out)
        self.report["settings"] = {
            "game": game, "out": out, "work": work,
            "workers": cfg.get("workers", 1),
            "scale": cfg.get("scale", 2.0),
            "env": cfg.get("env", h6_env.ENV_NAME),
            "bones": "nodes",
            "overlay_offset": 0.01,
            "hide_scale_zero": True,
        }
        self.report["tool_versions"] = K.vendor_versions()
        self._step_progress("prepare", 1.0)

    # ------------------------------------------------------------ inventory
    def _inventory(self):
        game = self.cfg["game"]
        out = self.cfg["out"]

        def scan_progress(n, total, name):
            self._step_progress("inventory", n / max(total, 1) * 0.9,
                                "%d/%d %s" % (n, total, name))
            self.log("[scan] %d/%d %s" % (n, total, name))

        report = h6_inventory.build(game, out, on_progress=scan_progress)
        path = os.path.join(self.paths["out"], "source_inventory.json")
        h6_inventory.write(report, path)
        counts = report["counts"]
        self.inventory = report
        self.log("[inventory] archives=%d occurrences=%d identities=%d "
                 "selected=%d conflicts=%d excluded=%d collisions=%d"
                 % (counts["archives"], counts["occurrences"],
                    counts["raw_identities"], counts["selected"],
                    counts["conflicts_resolved"], counts["excluded"],
                    counts["safe_name_collisions"]))
        for row in report["archives"]:
            self.log("   %-16s %8s  entries=%-5d gobj=%-5d%s"
                     % (row["name"], K.human_bytes(row.get("bytes", 0)),
                        row["entries"], row["gobj_entries"],
                        "  [ERROR] " + row["error"] if row["error"] else ""))
        for c in report["conflicts"]:
            self.log("[conflict] %s: kept %s, ignored %s"
                     % (c["raw_stem"], c["chosen"]["archive"],
                        ", ".join(o["archive"] for o in c["others"])))
        for c in report["collisions"]:
            self.log("[collision] %s: kept %s, dropped %s"
                     % (c["safe_name"], c["kept_raw_stem"],
                        ", ".join(c["dropped_raw_stems"])))
        for row in report["excluded"]:
            self.log("[deferred] %s (%s)" % (row["raw_stem"], row["reason"]))
        self.report["inventory"] = {
            "counts": counts,
            "archives": [{"name": r["name"], "entries": r["entries"],
                          "gobj_entries": r["gobj_entries"],
                          "error": r["error"]} for r in report["archives"]],
            "conflicts": len(report["conflicts"]),
            "excluded": [r["raw_stem"] for r in report["excluded"]],
            "collisions": report["collisions"],
        }
        self._step_progress("inventory", 1.0)

    # ------------------------------------------------------------ extract
    def _extract(self):
        dest = os.path.join(self.paths["out"], "orc", "object", "high", "new")

        def on_progress(done, total, archive):
            self._step_progress("extract", done / max(total, 1),
                                "%d/%d %s" % (done, total, archive))

        result = h6_inventory.extract(self.inventory["selected"], dest,
                                      on_progress=on_progress)
        # A work directory reused for a different install (or after a mod was
        # removed) must not keep models that are no longer selected: mat_scan
        # indexes everything under out/orc, so a stale .gobj would be converted
        # and shipped.  The directory belongs to this run, so removing the
        # leftovers is safe.
        keep = {row["safe_name"] + ".gobj" for row in self.inventory["selected"]}
        stale = [f for f in os.listdir(dest)
                 if f.lower().endswith(".gobj") and f not in keep]
        for name in stale:
            os.unlink(os.path.join(dest, name))
        if stale:
            self.log("[extract] removed %d stale model(s) from the work tree"
                     % len(stale))
        self.log("[extract] %d model(s) -> %s  (%s)"
                 % (result["files"], dest, result["modes"]))
        self.report["extract"] = {"files": result["files"],
                                  "modes": result["modes"]}
        self._step_progress("extract", 1.0)

    # ------------------------------------------------------------ tool steps
    def _run_tool(self, tool, args, log_name, timeout=None):
        log_path = os.path.join(self.log_dir, log_name)
        result = K.run_tool(self.paths, tool, args, log_path,
                            cwd=self.paths["h6"], timeout=timeout,
                            cancel=self.cancelled)
        if result["returncode"] != 0:
            raise PipelineError("%s failed (exit %d); see %s\n%s"
                                % (tool, result["returncode"], log_path,
                                   result["tail"][-1200:]))
        return result

    def _mat_scan(self):
        self._run_tool("mat_scan.py", ["-o", "out/mat_scan.json"],
                       "mat_scan.log", timeout=7200)
        path = os.path.join(self.paths["out"], "mat_scan.json")
        scan = K.read_json(path, {}) or {}
        fails = scan.get("fails") or []
        units = scan.get("units") or {}
        self.log("[mat_scan] units=%d materials=%d fail=%d"
                 % (len(units), sum(len(v) for v in units.values()), len(fails)))
        for row in fails[:20]:
            self.log("   [fail] %s" % row)
        if not units:
            raise PipelineError("mat_scan produced no units")
        self.mat_scan = scan
        self.report["materials"] = {
            "units": len(units),
            "materials": sum(len(v) for v in units.values()),
            "failures": len(fails),
        }
        self._step_progress("mat_scan", 1.0)

    def _textures(self):
        tex_dir = os.path.join(self.cfg["out"], "texture", "New")
        names = h6_textures.needed_from_scan(self.mat_scan)
        archives = [a.get("path") for a in self.inventory["archives"]
                    if not a.get("error") and a.get("path")]
        self.log("[tex] %d referenced name(s), indexing %d archive(s)"
                 % (len(names), len(archives)))

        def idx_progress(n, total, name):
            self._step_progress("textures", n / max(total, 1) * 0.3,
                                "%d/%d %s" % (n, total, name))

        index = h6_textures.build_index(archives, on_progress=idx_progress)
        self.log("[tex] archive index: %d stem(s)" % len(index))

        def ex_progress(n, total, name):
            self._step_progress("textures", 0.3 + n / max(total, 1) * 0.7,
                                "%d/%d %s" % (n, total, name))

        result = h6_textures.extract(names, index, tex_dir,
                                     on_progress=ex_progress,
                                     cancel=self.cancelled)
        self._check_cancel()
        self.log("[tex] written=%d reused=%d missing=%d failed=%d"
                 % (result["written"], result["reused"],
                    len(result["missing"]), len(result["failed"])))
        for row in result["failed"][:20]:
            self.log("   [fail] %s: %s" % (row["name"], row["error"]))
        if result["missing"]:
            self.log("[tex] not in any archive (%d): %s"
                     % (len(result["missing"]),
                        ", ".join(result["missing"][:12])))
        self.textures = result
        self.report["textures"] = {
            "requested": result["requested"],
            "written": result["written"],
            "reused": result["reused"],
            "missing": result["missing"],
            "failed": result["failed"],
            "case_conflicts": result["case_conflicts"],
        }
        self._step_progress("textures", 1.0)

    def _env(self):
        tex_dir = os.path.join(self.cfg["out"], "texture", "New")
        archives = [a.get("path") for a in self.inventory["archives"]
                    if not a.get("error") and a.get("path")]

        def on_progress(n, total, name):
            self._step_progress("env", n / max(total, 1),
                                "%d/%d %s" % (n, total, name))

        result = h6_env.ensure(archives, tex_dir, on_log=self.log,
                               on_progress=on_progress)
        if result["status"] == "missing_source":
            self.log("[env] WARNING: %s -- materials keep the env name but the "
                     "file will be missing" % result["error"])
        self.report["env"] = result
        self._step_progress("env", 1.0)

    def _tex_stats(self):
        tex_dir = os.path.join(self.cfg["out"], "texture", "New")
        self._run_tool("tex_stats.py",
                       ["-o", "out/tex_stats.json",
                        "--jobs", str(max(1, self.cfg.get("workers", 1))),
                        tex_dir],
                       "tex_stats.log", timeout=7200)
        stats = K.read_json(os.path.join(self.paths["out"], "tex_stats.json"),
                            {}) or {}
        err = [k for k, v in stats.items() if isinstance(v, dict) and "error" in v]
        self.log("[tex_stats] %d texture(s), %d decode error(s)"
                 % (len(stats), len(err)))
        self.report["tex_stats"] = {"textures": len(stats), "errors": len(err)}
        self._step_progress("tex_stats", 1.0)

    def _plan(self):
        self._run_tool("mat_plan.py",
                       ["--scan", "out/mat_scan.json",
                        "--stats", "out/tex_stats.json",
                        "-o", "out/material_plan.json"],
                       "mat_plan.log", timeout=3600)
        plan = K.read_json(os.path.join(self.paths["out"], "material_plan.json"),
                           {}) or {}
        summary = plan.get("summary") or {}
        self.log("[plan] units=%s materials=%s ghosts=%s textures_sub=%s"
                 % (summary.get("units"), summary.get("materials"),
                    summary.get("ghost_textures"), summary.get("textures_sub")))
        self.report["material_plan"] = summary
        self._step_progress("plan", 1.0)

    def _ghost(self):
        tex_dir = os.path.join(self.cfg["out"], "texture", "New")
        self._run_tool("make_ghost_tex.py",
                       ["--plan", "out/material_plan.json",
                        "--delivery", tex_dir, "--extra", tex_dir,
                        "--out", tex_dir],
                       "make_ghost_tex.log", timeout=3600)
        self._step_progress("ghost", 1.0)

    # ------------------------------------------------------------ convert
    def _unit_paths(self, unit):
        obj_dir = os.path.join(self.cfg["out"], "object", "high", "new")
        return (os.path.join(self.paths["out"], "orc", "object", "high", "new",
                             unit + ".gobj"),
                os.path.join(obj_dir, unit + ".bma"))

    def _state_path(self, unit):
        return os.path.join(self.state_dir, unit + ".json")

    def _state_ok(self, unit, source_sha, bma, expected):
        state = K.read_json(self._state_path(unit), None)
        if not state or state.get("status") != "PASS":
            return None
        if state.get("source_sha256") != source_sha:
            return None
        if not os.path.isfile(bma) or K.sha256_file(bma) != state.get("bma_sha256"):
            return None
        for name, info in (state.get("bsa") or {}).items():
            digest = info.get("sha256") if isinstance(info, dict) else info
            p = os.path.join(os.path.dirname(bma), name)
            if not os.path.isfile(p) or K.sha256_file(p) != digest:
                return None
        produced = set(state.get("bsa") or {})
        produced |= set(state.get("clips_without_frames") or [])
        if set(expected) - produced:
            return None
        return state

    def _convert_one(self, row):
        import gobj_to_bma as C
        import gobj_extract as X
        import gobj_to_bsa as B
        import bsa_io as BI
        import bma_model

        unit = row["safe_name"]
        source_sha = row["selected_source"]["sha256"]
        gobj, bma = self._unit_paths(unit)
        log_path = os.path.join(self.log_dir, unit + ".log")
        if self.cancelled():
            raise PipelineCancelled()
        try:
            d, _st, secs = C.load(gobj)
            anims = X.extract_animations(d, secs[32])
            bad = X.undecodable_channels(anims)
            expected = [unit + "_" + B.safe(a["name"]) + ".bsa" for a in anims]
            if bad:
                return {"unit": unit, "status": "UNDECODABLE",
                        "error": "%d clip(s) without a usable key scale: %s"
                                 % (len(bad), ", ".join("%s:%d" % b for b in bad[:8]))}
            state = self._state_ok(unit, source_sha, bma, expected)
            if state:
                return {"unit": unit, "status": "skipped",
                        "bma": bma, "bsa_count": len(expected),
                        "clips": len(expected)}

            scale = str(self.cfg.get("scale", 2.0))
            env = self.cfg.get("env", h6_env.ENV_NAME)
            bma_args = [gobj, "--bones", "nodes", "--scale", scale,
                        "--env", env, "--plan", "out/material_plan.json",
                        "--overlay-offset", "0.01", "--quiet", "--check",
                        "-o", bma]
            r = K.run_tool(self.paths, "gobj_to_bma.py", bma_args, log_path,
                           cwd=self.paths["h6"], cancel=self.cancelled)
            if r["returncode"] != 0 or not os.path.isfile(bma):
                return {"unit": unit, "status": "BMA_FAIL",
                        "returncode": r["returncode"], "tail": r["tail"][-1500:],
                        "log": log_path}
            bsa_args = [gobj, "--bones", "nodes", "--scale", scale,
                        "--hide-scale-zero", "--hide-bma", bma,
                        "-o", os.path.dirname(bma)]
            r = K.run_tool(self.paths, "gobj_to_bsa.py", bsa_args, log_path,
                           cwd=self.paths["h6"], cancel=self.cancelled,
                           append=True)
            if r["returncode"] != 0:
                return {"unit": unit, "status": "BSA_FAIL",
                        "returncode": r["returncode"], "tail": r["tail"][-1500:],
                        "log": log_path}

            model = bma_model.Model(bma)
            bone_count = len(model.bone_names)
            bsa_rows, empty = {}, []
            for name in expected:
                path = os.path.join(os.path.dirname(bma), name)
                if not os.path.isfile(path):
                    empty.append(name)
                    continue
                hdr, _frames = BI.read_bsa(path)
                if hdr["bone_count"] != bone_count:
                    raise RuntimeError("bone mismatch %s: BMA=%d BSA=%d"
                                       % (name, bone_count, hdr["bone_count"]))
                bsa_rows[name] = {"sha256": K.sha256_file(path),
                                  "bytes": os.path.getsize(path),
                                  "frames": hdr["frame_count"]}
            state = {"status": "PASS", "unit": unit,
                     "source": gobj, "source_sha256": source_sha,
                     "bma": bma, "bma_sha256": K.sha256_file(bma),
                     "bma_bytes": os.path.getsize(bma),
                     "bone_count": bone_count,
                     "animations": [a["name"] for a in anims],
                     "bsa": bsa_rows, "clips_without_frames": empty}
            K.atomic_json(self._state_path(unit), state)
            return {"unit": unit, "status": "built", "bma": bma,
                    "bone_count": bone_count, "bsa_count": len(bsa_rows),
                    "clips_without_frames": empty, "log": log_path}
        except PipelineCancelled:
            raise
        except SystemExit as exc:                       # a tool called sys.exit
            return {"unit": unit, "status": "EXCEPTION",
                    "error": "SystemExit: %s" % exc, "log": log_path}
        except Exception as exc:                        # noqa: BLE001
            return {"unit": unit, "status": "EXCEPTION",
                    "error": "%s: %s" % (type(exc).__name__, exc),
                    "trace": traceback.format_exc()[-1500:],
                    "log": log_path}

    def _convert(self):
        selected = self.inventory["selected"]
        total = len(selected)
        workers = max(1, int(self.cfg.get("workers", 1)))
        results = []
        t0 = time.time()
        done = 0
        self.log("[convert] %d unit(s), %d worker(s)" % (total, workers))
        pool = cf.ThreadPoolExecutor(max_workers=workers)
        try:
            futures = {pool.submit(self._convert_one, row): row
                       for row in selected}
            for future in cf.as_completed(futures):
                if self.cancelled():
                    raise PipelineCancelled()
                try:
                    row = future.result()
                except PipelineCancelled:
                    raise
                except Exception as exc:                # noqa: BLE001
                    row = {"unit": futures[future]["safe_name"],
                           "status": "EXCEPTION",
                           "error": "%s: %s" % (type(exc).__name__, exc)}
                results.append(row)
                done += 1
                if row["status"] not in ("built", "skipped"):
                    self.log("[FAIL] %-34s %-12s %s"
                             % (row["unit"], row["status"],
                                (row.get("error") or "")[:200]))
                if done % 10 == 0 or done == total:
                    self._step_progress("convert", done / max(total, 1),
                                        "%d/%d  %.0f s"
                                        % (done, total, time.time() - t0))
                    self.log("[convert] %d/%d  ok=%d fail=%d  %.0f s"
                             % (done, total,
                                sum(1 for r in results
                                    if r["status"] in ("built", "skipped")),
                                sum(1 for r in results
                                    if r["status"] not in ("built", "skipped")),
                                time.time() - t0))
        finally:
            # cancel_futures: a queued-but-not-started unit must NOT run after
            # the user pressed Stop (Python >= 3.9).
            pool.shutdown(wait=True, cancel_futures=True)
        results.sort(key=lambda r: r["unit"])
        failures = [r for r in results
                    if r["status"] not in ("built", "skipped")]
        self.results = results
        self.log("[convert] built=%d skipped=%d failed=%d"
                 % (sum(r["status"] == "built" for r in results),
                    sum(r["status"] == "skipped" for r in results),
                    len(failures)))
        self.report["convert"] = {
            "units": total,
            "built": sum(r["status"] == "built" for r in results),
            "skipped": sum(r["status"] == "skipped" for r in results),
            "failed": len(failures),
            "failures": failures[:200],
            "clips_without_frames": sum(len(r.get("clips_without_frames") or [])
                                        for r in results),
        }
        if failures:
            self.log("[convert] WARNING: %d unit(s) failed -- they are listed in "
                     "convert_report.json" % len(failures))
            self.report["status"] = "PASS_WITH_FAILURES"
        self._step_progress("convert", 1.0)

    # ------------------------------------------------------------ audit
    def _audit(self):
        obj_dir = os.path.join(self.cfg["out"], "object", "high", "new")
        tex_dir = os.path.join(self.cfg["out"], "texture", "New")
        audit = h6_textures.audit(obj_dir, tex_dir)
        self.log("[audit] textures referenced=%d present=%d missing=%d"
                 % (audit["referenced"], audit["present"], len(audit["missing"])))
        for row in audit["missing"][:25]:
            self.log("   [missing] %-42s %d bma(s)"
                     % (row["name"], row["references"]))
        for row in audit["unreadable_bma"][:10]:
            self.log("   [unreadable] %s: %s" % (row["bma"], row["error"]))
        self.report["audit"] = audit
        self._step_progress("audit", 1.0)

    # ------------------------------------------------------------ manifest
    def _manifest(self):
        out = self.cfg["out"]
        obj_dir = os.path.join(out, "object", "high", "new")
        tex_dir = os.path.join(out, "texture", "New")
        bma = sorted(f for f in os.listdir(obj_dir) if f.lower().endswith(".bma"))
        bsa = sorted(f for f in os.listdir(obj_dir) if f.lower().endswith(".bsa"))
        dds = sorted(f for f in os.listdir(tex_dir) if f.lower().endswith(".dds"))
        total_bytes = sum(os.path.getsize(os.path.join(obj_dir, f))
                          for f in bma + bsa)
        total_bytes += sum(os.path.getsize(os.path.join(tex_dir, f)) for f in dds)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        manifest = {
            "schema_version": 1,
            "generator": "gui/convert/homm6",
            "version": "v4-equivalent",
            "generated_utc": now,
            "game": self.cfg["game"],
            "counts": {"bma": len(bma), "bsa": len(bsa), "dds": len(dds)},
            "bytes": total_bytes,
            "units": len(bma),
            "settings": self.report.get("settings", {}),
            "inventory": self.report.get("inventory", {}),
            "textures": {
                "referenced": self.report.get("audit", {}).get("referenced", 0),
                "present": self.report.get("audit", {}).get("present", 0),
                "missing": [r["name"] for r in
                            (self.report.get("audit", {}).get("missing") or [])],
            },
            "material_plan": self.report.get("material_plan", {}),
            "conversion": {k: v for k, v in
                           (self.report.get("convert") or {}).items()
                           if k != "failures"},
            "tool_versions": self.report.get("tool_versions", {}),
            "status": self.report.get("status", "PASS"),
            "seconds": round(time.time() - self._t0, 1) if self._t0 else None,
        }
        K.atomic_json(os.path.join(out, "manifest.json"), manifest)
        detailed = dict(self.report)
        detailed["units"] = getattr(self, "results", [])
        K.atomic_json(os.path.join(out, "convert_report.json"), detailed)
        self.report["counts"] = manifest["counts"]
        self.report["bytes"] = total_bytes
        self.log("[manifest] bma=%d bsa=%d dds=%d  %s"
                 % (len(bma), len(bsa), len(dds), K.human_bytes(total_bytes)))
        self._step_progress("manifest", 1.0)
