#!/usr/bin/env python3
"""port_bsa_set.py — set-level NPZ animation port (M3 CLI wrapper).

One CLI job from original selected inputs produces the complete native set plus
a truthful, versioned report.  The heavy model-level analysis (source rig,
target rig, correspondence, region evidence, size plan, graft mount) is prepared
**once**; each clip is converted through the single production retargeter and
read back independently.

Exit codes (a zero exit is not the semantic success signal):

======  ===================================================================
0       full three-axis ``passed`` (machine + visual + game)
1       failed (or cancelled)
2       needs_review
3       machine-validated publication, visual/game still ``not_run``
4       usage / preparation error
======  ===================================================================

Contract: `` (M3 section).
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from npz_pipeline import report as R  # noqa: E402
from npz_pipeline.family import check_locomotion_family  # noqa: E402
from npz_pipeline.job import (  # noqa: E402
    JobError, PrepareRequest, discover_clips, prepare_port_job,
)
from npz_pipeline.validate import (  # noqa: E402
    VALIDATE_VERSION, check_body_equality_files,
)

# The transfer kernel changed the translation channel (
# "M2 后续修正（2026-09-20）"), so a previous run's bytes are not reproducible
# with this kernel; the resume key must therefore change too.
PIPELINE_VERSION = "npz_pipeline/4"


def _parse_kv(pairs):
    out = {}
    for item in pairs or ():
        if "=" not in item:
            raise SystemExit(f"[error] expected KEY=PATH, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = os.path.abspath(v.strip())
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Set-level NPZ animation port (native target) with truthful "
                    "validation and reports.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--source", required=True,
                    help="reference source NPZ (model-level rig + mesh)")
    ap.add_argument("--target", required=True, help="target model (.bma/.fbx/.glb)")
    ap.add_argument("--out-dir", required=True, help="run output directory")
    ap.add_argument("--run-id", default=None,
                    help="run directory name (default: timestamp)")
    ap.add_argument("--clip", action="append", default=None,
                    help="explicit clip NPZ (repeatable)")
    ap.add_argument("--clips-dir", default=None, help="folder of clip NPZ files")
    ap.add_argument("--clip-glob", default="*.npz", help="glob for --clips-dir")
    ap.add_argument("--clip-manifest", default=None,
                    help="optional JSON list or {clips:[{key,path}]}")
    ap.add_argument("--size-policy", choices=("preserve", "match-source"),
                    default="preserve")
    ap.add_argument("--rest-scale", type=float, default=None)
    ap.add_argument("--out-bma", default=None)
    ap.add_argument("--mapping", default=None, help="validating legacy name map JSON")
    ap.add_argument("--up-axis", choices=("auto", "x", "y", "z"), default="auto")
    ap.add_argument("--game-scale", type=float, default=75.0)
    ap.add_argument("--auto-scale", action="store_true")
    ap.add_argument("--fix-head-height", action="store_true")
    ap.add_argument("--graft-json", default=None)
    ap.add_argument("--attach-bone", default=None)
    ap.add_argument("--part-offset", nargs=3, type=float, default=None)
    ap.add_argument("--part-rotate", nargs=3, type=float, default=None)
    ap.add_argument("--allow-no-part", action="store_true")
    ap.add_argument("--ground-y", type=float, default=None)
    ap.add_argument("--edge-budget", type=float, default=None,
                    help="declared deformation edge-ratio budget (else advisory)")
    ap.add_argument("--no-graft-bma", default=None,
                    help="M0-gap (a): matched no-graft BMA for the body-equality "
                         "control")
    ap.add_argument("--no-graft-bsa", default=None,
                    help="M0-gap (a): matched no-graft BSA for the body-equality "
                         "control")
    ap.add_argument("--family", action="append", default=None,
                    metavar="KEY=PATH",
                    help="read-only locomotion family member (repeatable)")
    ap.add_argument("--family-root-slot", type=int, default=None)
    ap.add_argument("--resume", action="store_true",
                    help="reuse a prior run only when all hashes/settings match")
    ap.add_argument("--visual-state", default=R.STATE_NOT_RUN,
                    choices=(R.STATE_PASSED, R.STATE_FAILED, R.STATE_NEEDS_REVIEW,
                             R.STATE_NOT_RUN))
    ap.add_argument("--game-state", default=R.STATE_NOT_RUN,
                    choices=(R.STATE_PASSED, R.STATE_FAILED, R.STATE_NEEDS_REVIEW,
                             R.STATE_NOT_RUN))
    args = ap.parse_args()
    from graft_part import reject_part_adjust_args
    reject_part_adjust_args(args.part_offset, args.part_rotate)   # §M6.7 fail-loud

    import json as _json
    mapping_overrides = None
    if args.mapping:
        from npz_pipeline.correspondence import (
            CorrespondenceError, parse_legacy_name_map)
        with open(args.mapping, encoding="utf-8") as fh:
            try:
                mapping_overrides = parse_legacy_name_map(_json.load(fh))
            except CorrespondenceError as exc:
                print(f"[error] --mapping invalid: {exc}")
                return R.EXIT_USAGE

    req = PrepareRequest(
        source_reference=args.source, target=args.target,
        size_policy=args.size_policy, rest_scale=args.rest_scale,
        out_bma=args.out_bma, mapping_overrides=mapping_overrides,
        up_axis=args.up_axis, game_scale=args.game_scale,
        auto_scale=args.auto_scale, fix_head_height=args.fix_head_height,
        graft_json=args.graft_json, attach_bone=args.attach_bone,
        part_offset=args.part_offset, part_rotate=args.part_rotate,
        allow_no_part=args.allow_no_part, ground_y=args.ground_y)

    t_job = time.perf_counter()
    try:
        job = prepare_port_job(req)
    except JobError as exc:
        print(f"[error] {exc}")
        return R.EXIT_USAGE
    try:
        specs = discover_clips(clip_paths=args.clip, clips_dir=args.clips_dir,
                               pattern=args.clip_glob,
                               manifest_path=args.clip_manifest)
    except JobError as exc:
        print(f"[error] {exc}")
        return R.EXIT_USAGE

    run_id = args.run_id or time.strftime("%Y%m%d_%H%M%S", time.localtime())
    run_dir = os.path.abspath(os.path.join(args.out_dir, run_id))
    staging = os.path.join(run_dir, "staging")
    published_dir = os.path.join(run_dir, "out")
    manifest_path = os.path.join(run_dir, "manifest.json")
    report_path = os.path.join(run_dir, "")

    rkey = R.resume_key(
        {**job.inputs,
         "validation": {
             "edge_budget": args.edge_budget,
             "no_graft_bma": (os.path.abspath(args.no_graft_bma)
                              if args.no_graft_bma else None),
             "no_graft_bsa": (os.path.abspath(args.no_graft_bsa)
                              if args.no_graft_bsa else None),
             "family": {k: os.path.abspath(v)
                        for k, v in _parse_kv(args.family).items()},
             "family_root_slot": args.family_root_slot,
         }},
        job.settings, PIPELINE_VERSION, VALIDATE_VERSION)
    prior = None
    if args.resume and os.path.isfile(manifest_path):
        prior = R.load_manifest(manifest_path)
        if prior.resume_key != rkey:
            print("[error] resume refused: inputs/settings/kernel/validation "
                  "hashes do not match the prior run")
            return R.EXIT_USAGE
        if not os.path.isdir(staging):
            prior = None

    os.makedirs(staging, exist_ok=True)
    prior_by_key = {c.key: c for c in (prior.clips if prior else [])}

    manifest = R.RunManifest(
        version=R.REPORT_VERSION, run_id=run_id, created_utc=R.utc_now(),
        pipeline_version=PIPELINE_VERSION, validation_version=VALIDATE_VERSION,
        resume_key=rkey, inputs=dict(job.inputs), settings=dict(job.settings),
        decisions=dict(job.decisions),
        timings=[R.StageTiming("prepare", time.perf_counter() - t_job)])
    manifest.limits.append(
        "machine validation is independent; visual review and in-game validation "
        "are separate axes and remain not_run until a human records them")
    manifest.limits.append(
        "M3 emits no preview images; the viewer/preview surface is M4 (GUI). "
        "Worst frame/region are recorded numerically instead")

    print(f"[info] job prepared: {len(specs)} clip(s), target "
          f"{job.settings.get('target_bones')} bones, pairs "
          f"{job.settings.get('pairs')}, correspondence="
          f"{job.decisions.get('correspondence_status')}")

    for spec in specs:
        out_path = os.path.join(staging, f"{spec.key}.bsa")
        prev = prior_by_key.get(spec.key)
        if (prev is not None and prev.machine_state == R.STATE_PASSED
                and prev.out_path and os.path.isfile(out_path)
                and prev.out_sha256 == R.sha256_file(out_path)):
            reused = R.ClipResult.from_dict(prev.to_dict())
            reused.reused = True
            reused.out_path = out_path
            manifest.clips.append(reused)
            print(f"[resume] {spec.key}: reused (hash match)")
            continue
        result = job.process_clip(spec, out_path, edge_budget=args.edge_budget)
        result.reused = False
        manifest.clips.append(result)
        rb = result.readback or {}
        print(f"[{result.machine_state}] {spec.key}: {result.source_frames} frames, "
              f"out {result.out_frames or '?'} frames / {result.out_bones or '?'} "
              f"bones{(' -- ' + result.error) if result.error else ''}")
        if result.error:
            continue
        for check in rb.get("checks", []):
            if check.get("status") != "passed":
                print(f"    [{check.get('status')}] {check.get('name')}: "
                      f"{check.get('detail')}")
        if rb.get("worst_frame") is not None:
            print(f"    worst deformation: frame {rb.get('worst_frame')}, "
                  f"region {rb.get('worst_region')} (#{rb.get('worst_bone')})")
        for key in ("role_conflicts", "required_regions"):
            val = job.decisions.get(key)
            if val:
                print(f"    {key}: {val}")

    # --- run-level read-only detectors (M0 gaps) -----------------------------
    if args.no_graft_bma or args.no_graft_bsa:
        if not (args.no_graft_bma and args.no_graft_bsa):
            print("[warn] both --no-graft-bma and --no-graft-bsa are required; "
                  "body-equality control skipped")
        elif job.native_rig is None:
            manifest.decisions["graft_body_equality"] = {
                "status": "not_run",
                "detail": "the body-equality control needs a native BMA rig/mesh; "
                          "this run has a non-native target"}
            print("[not_run] graft_body_equality: non-native target")
        else:
            g_bma = job.native_rig.path if job.native_rig else args.target
            g_bsa = next((c.out_path for c in manifest.clips if c.out_path), None)
            if g_bsa is None:
                manifest.decisions["graft_body_equality"] = {
                    "status": "not_run", "detail": "no output BSA for the control"}
            else:
                be = check_body_equality_files(
                    g_bma, g_bsa, args.no_graft_bma, args.no_graft_bsa)
                manifest.decisions["graft_body_equality"] = be.to_check().to_dict()
                print(f"[{be.status}] graft_body_equality: {be.detail}")

    fam_paths = _parse_kv(args.family)
    if fam_paths:
        fam = check_locomotion_family(fam_paths, rig=job.native_rig,
                                      root_slot=args.family_root_slot)
        manifest.decisions["locomotion_family"] = fam.to_dict()
        print(f"[{fam.status}] locomotion_family: {fam.detail} "
              f"(root slot {fam.root_slot}, source={fam.root_slot_source}, "
              f"generator_slots_apply={fam.generator_slots_apply})")
        for limit in fam.limits:
            if limit not in manifest.limits:
                manifest.limits.append(limit)

    # --- aggregate + publish -------------------------------------------------
    manifest.axes = R.aggregate_axes(
        manifest.clips, visual_state=args.visual_state,
        game_state=args.game_state)
    for key in ("graft_body_equality", "locomotion_family"):
        det = manifest.decisions.get(key)
        if not isinstance(det, dict):
            continue
        st = det.get("status")
        if st == "failed":
            manifest.axes["machine"] = R.STATE_FAILED
        elif st == "needs_review" and manifest.axes["machine"] != R.STATE_FAILED:
            manifest.axes["machine"] = R.STATE_NEEDS_REVIEW
    manifest.overall_state = R.overall_state(manifest.axes)

    if manifest.axes["machine"] == R.STATE_PASSED:
        os.makedirs(published_dir, exist_ok=True)
        for c in manifest.clips:
            if c.out_path and os.path.isfile(c.out_path):
                dst = os.path.join(published_dir, os.path.basename(c.out_path))
                shutil.copyfile(c.out_path, dst)
                c.out_path = dst
        manifest.published = True
        manifest.notes.append("published validated set to out/")
    else:
        manifest.published = False
        manifest.notes.append(
            "not published: machine axis is "
            f"'{manifest.axes['machine']}'; partial diagnostics kept in staging/")

    R.write_json(manifest_path, manifest.to_dict())
    R.write_markdown(report_path, manifest)
    print(f"[info] manifest: {manifest_path}")
    print(f"[info] report:   {report_path}")
    print(f"[state] overall={manifest.overall_state} "
          f"machine={manifest.axes['machine']} visual={manifest.axes['visual']} "
          f"game={manifest.axes['game']} published={manifest.published}")
    return R.exit_code_for(manifest.overall_state)


if __name__ == "__main__":
    sys.exit(main())
