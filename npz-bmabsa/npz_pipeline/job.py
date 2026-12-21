#!/usr/bin/env python3
"""Set-level ``PortJob`` service for the NPZ animation port (M3 items 1-3).

One immutable **model-level** analysis (source rig, target rig, correspondence
decisions, region evidence, size plan, weapon detection — and, when requested,
the graft mount) is prepared **once**; every clip is then processed
deterministically with bounded memory.  The per-clip conversion still calls the
single authoritative production retargeter ``npz_to_bsa._retarget`` (via
:func:`_retarget_clip`); this module never re-implements the transfer operator.

Clip discovery and validation are deliberately separate: a filename is only a
label, never proof that a clip is comparable.  Every clip is validated against
the immutable reference rig (shape/index/finite/quaternion plus bone count and
bone-name identity) **before** any FK.
"""

from __future__ import annotations

import argparse
import dataclasses
import glob as _glob
import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from npz_pipeline import report as R
from npz_pipeline import transfer as _tf
from npz_pipeline.source_clip import SourceClip, SourceClipError, load_source_clip
from npz_pipeline.validate import (
    CheckResult, check_body_equality, readback_validate,
    CHECK_NOT_RUN, CHECK_NEEDS_REVIEW, CHECK_PASSED,
)

__all__ = [
    "PORT_JOB_VERSION",
    "JobError", "ClipSpec", "PrepareRequest", "PreparedJob",
    "discover_clips", "prepare_port_job",
]

PORT_JOB_VERSION = "npz_pipeline.port_job/1"


class JobError(RuntimeError):
    """The set job cannot be prepared or a clip cannot be processed."""


# --- discovery ---------------------------------------------------------------

@dataclass(frozen=True)
class ClipSpec:
    key: str
    path: str

    def to_dict(self) -> dict:
        return {"key": self.key, "path": self.path}


def discover_clips(clip_paths: Optional[Sequence[str]] = None,
                   clips_dir: Optional[str] = None,
                   pattern: str = "*.npz",
                   manifest_path: Optional[str] = None) -> List[ClipSpec]:
    """Resolve a candidate clip list from explicit paths, a folder, or a manifest.

    Deterministic: explicit order is preserved; a folder is sorted by key.  A
    duplicate key is an error (two clips must not collapse silently).  The key is
    a label only; :meth:`PreparedJob.process_clip` validates comparability.
    """
    specs: List[ClipSpec] = []
    if manifest_path:
        with open(manifest_path, encoding="utf-8") as fh:
            data = json.load(fh)
        items = data.get("clips", data) if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise JobError(f"clip manifest {manifest_path} must be a list or "
                           "an object with a 'clips' list")
        for it in items:
            if isinstance(it, str):
                specs.append(_spec_from_path(it))
            elif isinstance(it, dict) and it.get("path"):
                specs.append(ClipSpec(str(it.get("key") or _stem(it["path"])),
                                      os.path.abspath(str(it["path"]))))
            else:
                raise JobError(f"clip manifest entry is neither a path nor "
                               f"{{key,path}}: {it!r}")
    for p in clip_paths or ():
        specs.append(_spec_from_path(p))
    if clips_dir:
        found = sorted(_glob.glob(os.path.join(clips_dir, pattern)),
                       key=lambda p: os.path.basename(p).lower())
        if not found:
            raise JobError(f"no files matching '{pattern}' under {clips_dir}")
        for p in found:
            specs.append(_spec_from_path(p))
    seen: Dict[str, str] = {}
    for s in specs:
        if s.key in seen and seen[s.key] != s.path:
            raise JobError(f"duplicate clip key '{s.key}' "
                           f"({seen[s.key]} and {s.path})")
        seen[s.key] = s.path
    if not specs:
        raise JobError("no clips selected")
    return specs


def _stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _spec_from_path(path: str) -> ClipSpec:
    ap = os.path.abspath(path)
    if not os.path.isfile(ap):
        raise JobError(f"clip not found: {path}")
    return ClipSpec(_stem(ap), ap)


# --- prepare -----------------------------------------------------------------

@dataclass
class PrepareRequest:
    """Everything that is resolved once per run (model level)."""

    source_reference: str
    target: str
    size_policy: str = "preserve"
    rest_scale: Optional[float] = None
    out_bma: Optional[str] = None
    mapping_overrides: Optional[Dict] = None
    up_axis: str = "auto"
    game_scale: float = 75.0
    auto_scale: bool = False
    fix_head_height: bool = False
    graft_json: Optional[str] = None
    attach_bone: Optional[str] = None
    part_offset: Optional[Sequence[float]] = None
    part_rotate: Optional[Sequence[float]] = None
    allow_no_part: bool = False
    ground_y: Optional[float] = None


@dataclass
class PreparedJob:
    """Immutable model-level analysis + a deterministic per-clip processor."""

    version: str
    request: PrepareRequest
    source_reference: str
    source_reference_sha256: str
    source_names: Tuple[str, ...]
    source_parents: np.ndarray
    source_binds: np.ndarray
    source_weapon: Optional[tuple]
    target: dict
    target_weapon: Optional[tuple]
    pairs: Dict[int, int]
    mapping_result: object
    lr_swapped: bool
    scale: float
    native_rig: object
    mesh: Optional[dict]
    output_prefix: int
    settings: Dict[str, object] = field(default_factory=dict)
    inputs: Dict[str, object] = field(default_factory=dict)
    decisions: Dict[str, object] = field(default_factory=dict)
    timings: List[R.StageTiming] = field(default_factory=list)
    graft_src_idxs: Optional[List[int]] = None
    graft_tgt_idxs: Optional[List[int]] = None

    @property
    def source_bone_count(self) -> int:
        return len(self.source_names)

    def clip_preflight(self, spec: ClipSpec) -> SourceClip:
        """Load + validate a clip against the immutable reference rig.

        Returns the validated :class:`SourceClip`; raises :class:`JobError` with a
        specific reason when the clip is not comparable (do not convert it).
        """
        try:
            clip = load_source_clip(spec.path)
        except SourceClipError as exc:
            raise JobError(f"clip '{spec.key}' invalid: {exc}")
        if clip.bone_count != self.source_bone_count:
            raise JobError(
                f"clip '{spec.key}' has {clip.bone_count} bones but the reference "
                f"source has {self.source_bone_count}; not comparable")
        if tuple(clip.bone_names) != tuple(self.source_names):
            raise JobError(
                f"clip '{spec.key}' skeleton differs from the reference source "
                "(bone names/order); not comparable")
        return clip

    def process_clip(self, spec: ClipSpec, out_path: str, *,
                     edge_budget: Optional[float] = None,
                     body_groups: int = 3) -> R.ClipResult:
        """Convert one validated clip, write the BSA, and read it back."""
        import npz_to_bsa as N

        source_sha = R.sha256_file(spec.path)
        try:
            clip = self.clip_preflight(spec)
        except JobError as exc:
            return R.ClipResult(
                key=spec.key, source_path=spec.path, source_sha256=source_sha,
                out_path=None, out_sha256=None, source_frames=None,
                source_bones=None, out_frames=None, out_bones=None,
                machine_state=R.STATE_FAILED, error=str(exc))

        t_clip = time.perf_counter()
        timings: List[R.StageTiming] = []
        try:
            t0 = time.perf_counter()
            src = N._load_source(spec.path)
            timings.append(R.StageTiming("source_fk", time.perf_counter() - t0))

            root_pair, motion = N._select_root_pair(
                src, self.target, self.pairs, clip.positions)
            t0 = time.perf_counter()
            L_rot, L_pos, policy = _retarget_clip(
                self, src, root_pair, self.pairs)
            timings.append(R.StageTiming("retarget", time.perf_counter() - t0))

            graft_check: Optional[CheckResult] = None
            if self.graft_src_idxs and self.graft_tgt_idxs:
                L_rot, L_pos = N._graft_drive_part_bones(
                    L_rot, L_pos, src, self.target, self.pairs,
                    self.graft_src_idxs, self.graft_tgt_idxs)
                policy.add(
                    _tf.POLICY_GRAFT, True,
                    "graft part bones exist in both source and target",
                    f"{len(self.graft_tgt_idxs)} part bone(s) welded to the target "
                    "anchor with the source part-vs-anchor relation preserved",
                    tuple(self.graft_tgt_idxs))

            t0 = time.perf_counter()
            frames, bc = self._encode(L_rot, L_pos)
            os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".",
                        exist_ok=True)
            from bsa_io import write_bsa
            write_bsa(out_path, {"version_lo": 0, "version_hi": 2,
                                 "label_anim_header": 0x00146521,
                                 "reserved": 0, "bone_count": bc}, frames)
            timings.append(R.StageTiming("write_bsa", time.perf_counter() - t0))

            t0 = time.perf_counter()
            source_frames = [[(tuple(float(x) for x in clip.positions[f][b]),
                               tuple(float(x) for x in clip.quats[f][b]))
                              for b in range(clip.bone_count)]
                             for f in range(clip.frame_count)]
            rb = readback_validate(
                out_path, rig=self.native_rig, mesh=self.mesh,
                expected_fc=clip.frame_count,
                expected_bc=(bc if self.native_rig is not None else None),
                part_slots=self.graft_tgt_idxs,
                source_frames=source_frames,
                source_labels=clip.bone_names,
                source_binds=[np.asarray(b, dtype=np.float64).reshape(4, 4)
                              for b in clip.bind_matrices],
                source_parents=[int(p) for p in clip.parents],
                edge_budget=edge_budget)
            checks = list(rb.checks)
            # Model-level correspondence gate (AC2/AC3): a needs_review mapping
            # (role conflict / provisional decision / unresolved weighted region)
            # can never be reported as a validated clip.
            map_status = str(getattr(self.mapping_result, "status", "passed"))
            map_detail = (f"model-level correspondence status '{map_status}'"
                          + (f"; role conflicts at slots "
                             f"{[rc.target_index for rc in getattr(self.mapping_result, 'role_conflicts', [])]}"
                             if getattr(self.mapping_result, "role_conflicts", None)
                             else "")
                          + (f"; unresolved weighted regions "
                             f"{list(getattr(self.mapping_result, 'required_regions', []))}"
                             if getattr(self.mapping_result, "required_regions", None)
                             else ""))
            checks.append(CheckResult(
                "correspondence_status", "pairing",
                CHECK_PASSED if map_status == "passed" else CHECK_NEEDS_REVIEW,
                map_detail, True,
                {"status": map_status,
                 "role_conflicts": [rc.target_index
                                    for rc in getattr(self.mapping_result,
                                                      "role_conflicts", [])],
                 "required_regions": list(getattr(self.mapping_result,
                                                  "required_regions", []))}))
            if graft_check is not None:
                checks.append(graft_check)
            rb = dataclasses.replace(rb, checks=tuple(checks))
            timings.append(R.StageTiming("readback_validate",
                                         time.perf_counter() - t0))
        except Exception as exc:  # noqa: BLE001 - one clip must not abort the set
            timings.append(R.StageTiming("clip_total",
                                         time.perf_counter() - t_clip))
            return R.ClipResult(
                key=spec.key, source_path=spec.path, source_sha256=source_sha,
                out_path=out_path, out_sha256=None,
                source_frames=clip.frame_count, source_bones=clip.bone_count,
                out_frames=None, out_bones=None, machine_state=R.STATE_FAILED,
                error=f"{type(exc).__name__}: {exc}", timings=timings)

        machine_state = rb.status()
        timings.append(R.StageTiming("clip_total", time.perf_counter() - t_clip))
        return R.ClipResult(
            key=spec.key, source_path=spec.path, source_sha256=source_sha,
            out_path=out_path, out_sha256=R.sha256_file(out_path),
            source_frames=clip.frame_count, source_bones=clip.bone_count,
            out_frames=rb.frame_count, out_bones=rb.bone_count,
            machine_state=machine_state,
            readback={**rb.to_dict(),
                      "checks": [c.to_dict() for c in list(rb.checks)]},
            decisions={"motion_contract": motion.detail,
                       "mapping_status": getattr(self.mapping_result, "status", ""),
                       "policies": policy.lines()},
            timings=timings)

    def _encode(self, L_rot: np.ndarray, L_pos: np.ndarray):
        """Encode retargeted locals to ``write_bsa`` frame tuples."""
        import npz_to_bsa as N

        fc = L_rot.shape[0]
        n = L_rot.shape[1]
        prefix = int(self.output_prefix)
        frames = []
        for f in range(fc):
            fr = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))] * prefix
            for j in range(n):
                q = N._mat_to_quat(L_rot[f, j].T)
                p = (float(L_pos[f, j, 0]), float(L_pos[f, j, 1]),
                     float(L_pos[f, j, 2]))
                fr.append((p, q))
            frames.append(fr)
        return frames, prefix + n


def _retarget_clip(job: PreparedJob, src: dict, root_pair, pairs: Dict[int, int]):
    """Call the single production retargeter (never a second implementation)."""
    import npz_to_bsa as N

    return N._retarget(src, job.target, pairs, root_pair, job.scale,
                       src_weapon=job.source_weapon, tgt_weapon=job.target_weapon,
                       fix_head_height=job.request.fix_head_height)


# --- prepare -----------------------------------------------------------------

def prepare_port_job(req: PrepareRequest) -> PreparedJob:
    """Build the immutable model-level analysis once (M3 item 1)."""
    import npz_to_bsa as N

    timings: List[R.StageTiming] = []
    src_ref_path = os.path.abspath(req.source_reference)
    if not os.path.isfile(src_ref_path):
        raise JobError(f"source reference NPZ not found: {req.source_reference}")

    t0 = time.perf_counter()
    try:
        ref_clip = load_source_clip(src_ref_path)
    except SourceClipError as exc:
        raise JobError(f"source reference invalid: {exc}")
    src_ref = N._load_source(src_ref_path)
    d_ref = np.load(src_ref_path, allow_pickle=True)
    src_weapon = N._source_weapon(src_ref, d_ref)
    timings.append(R.StageTiming("source_reference", time.perf_counter() - t0))

    ext = os.path.splitext(req.target)[1].lower()
    native_rig = None
    mesh = None
    tgt_weapon = None
    game_scale = float(req.game_scale)
    if req.auto_scale:
        if ext == ".bma":
            raise JobError("--auto-scale is not applicable to a native .bma target")
        if ext != ".fbx":
            raise JobError("--auto-scale is only supported for FBX targets in the "
                           "set service; pass the resolved --game-scale explicitly")
        from auto_game_scale import compute_game_scale, source_head_y_from_npz
        game_scale = compute_game_scale(
            req.target, source_head_y_from_npz(src_ref_path))
    t0 = time.perf_counter()
    try:
        if ext == ".bma":
            ns = argparse.Namespace(
                ground_y=req.ground_y, graft_json=None, out=_placeholder_bsa(req),
                target=req.target, size_policy=req.size_policy,
                rest_scale=req.rest_scale, out_bma=req.out_bma)
            try:
                tgt = N._load_native_target(ns)
            except SystemExit as exc:
                raise JobError(str(exc))
            native_rig = tgt.get("_native_rig")
            if native_rig is None:
                raise JobError("native target did not expose an authoritative rig")
            from bms_reader import read_bms
            mesh = read_bms(native_rig.path)
        elif ext == ".fbx":
            names, parents, W_col, axis = N._load_target_fbx(req.target, req.up_axis)
            tgt = N._target_engine(names, parents, W_col, game_scale)
            tgt_weapon = N._target_weapon_blade(req.target, game_scale,
                                                up_axis=axis)
            tgt["_up_axis"] = axis
        elif ext == ".glb":
            names, parents, W_col = N._load_target_glb(req.target)
            tgt = N._target_engine(names, parents, W_col, game_scale)
            tgt_weapon = N._target_weapon_blade(req.target, game_scale)
        else:
            raise JobError(f"unsupported target format: {ext} (only .bma/.fbx/.glb)")

        # Optional ground alignment for FBX/GLB (same as the single-clip CLI).
        if req.ground_y is not None:
            if ext == ".bma":
                raise JobError("--ground-y is not supported for a native .bma target")
            _ground_align(tgt, float(req.ground_y))
    except JobError:
        raise
    except Exception as exc:  # noqa: BLE001 - an unloadable target is a usage error
        # A target that cannot be loaded is a *preparation* problem, not a machine
        # validation failure: it must reach the CLI as exit 4, never as a bare
        # traceback with exit 1.  Reproduction (2026-09-20): a skeleton-less FBX
        # raised ValueError('need at least one array to stack') out of
        # _load_target_fbx and escaped as exit 1.
        raise JobError(f"target load failed: {type(exc).__name__}: {exc}")
    timings.append(R.StageTiming("target_load", time.perf_counter() - t0))

    # Graft (FBX/GLB only; the native adapter rejects it, matching single-clip).
    graft_src_idxs = graft_tgt_idxs = None
    if req.graft_json:
        if ext == ".bma":
            raise JobError("graft requires the part bones to be present in the "
                           "target BMA; a native .bma target cannot be grafted here")
        from graft_part import graft_target_engine, load_graft
        try:
            graft = load_graft(req.graft_json)
            nb = graft_target_engine(
                tgt, graft, game_scale, attach_bone=req.attach_bone,
                part_offset=req.part_offset, part_rotate=req.part_rotate,
                allow_no_part=req.allow_no_part)
        except JobError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad graft request is a usage error
            # Same rule as the target load above: an unusable --graft-json is a
            # preparation error (exit 4), not a bare traceback with exit 1.
            raise JobError(f"graft preparation failed: {type(exc).__name__}: {exc}")
        tnames = list(tgt["names"])
        snames = list(src_ref["names"])
        # 【2026-09-20】两列表同步追加(只在两者都存在时) —— 否则 zip 错位会把 A 源的
        # 部件关系焊到 B 目标骨上; 缺一侧的部件骨只报告、不驱动。
        graft_tgt_idxs, graft_src_idxs = [], []
        unmatched_part = [nm for nm in nb
                          if nm not in tnames or nm not in snames]
        for nm in nb:
            if nm in tnames and nm in snames:
                graft_tgt_idxs.append(tnames.index(nm))
                graft_src_idxs.append(snames.index(nm))
        if unmatched_part:
            print(f"[warn] Graft drive: 源/目标缺一侧的部件骨不驱动: {unmatched_part}")

    # Correspondence decisions (+ region evidence for a native target).
    from npz_pipeline.correspondence import (
        CorrespondenceError, refresh_region_evidence, resolve_mapping)
    regions = tgt.get("_regions") if ext == ".bma" else None
    if ext == ".bma" and not regions:
        raise JobError("native target exposes no weighted-region evidence; refusing "
                       "to declare success without geometry/role evidence")
    t0 = time.perf_counter()
    try:
        mapping = resolve_mapping(src_ref, tgt, overrides=req.mapping_overrides,
                                  regions=regions)
        pairs = dict(mapping.pairs)
        lr_swapped = False
        if N._pairs_mirrored(src_ref, tgt, pairs):
            pairs = N._swap_left_right(pairs, src_ref["names"], tgt["names"])
            lr_swapped = True
            refresh_region_evidence(mapping, regions, tgt, pairs)
    except CorrespondenceError as exc:
        # The mirror swap re-derives the region evidence, so a mapping failure
        # there is still a mapping failure (exit 4), not a bare traceback.
        raise JobError(f"bone mapping failed: {exc}")
    timings.append(R.StageTiming("correspondence", time.perf_counter() - t0))

    src_h = N._skeleton_height(src_ref["rest_pos"], src_ref["names"])
    tgt_h = N._skeleton_height(tgt["rest_wpos"], tgt["names"])
    scale = tgt_h / src_h if abs(src_h) > 1e-6 else 1.0
    output_prefix = int(tgt.get("output_prefix", 3))

    settings = {
        "size_policy": req.size_policy, "rest_scale": req.rest_scale,
        "motion_scale": 1.0, "up_axis": req.up_axis, "game_scale": game_scale,
        "fix_head_height": bool(req.fix_head_height),
        "graft": bool(req.graft_json), "ground_y": req.ground_y,
        "output_prefix": output_prefix, "target_bones": len(tgt["names"]),
        "pairs": len(pairs), "lr_swapped": bool(lr_swapped),
        "scale": float(scale),
        # A changed mapping identity or graft mount changes the output bytes even
        # when the pair count and the rest scale are unchanged, so the *identity*
        # of the resolved pairing and every graft parameter must be part of the
        # resume key (check correction 2026-09-20; see  M3.5).
        "pairs_sha256": R.sha256_json([[int(k), int(v)]
                                       for k, v in sorted(pairs.items())]),
        "attach_bone": req.attach_bone,
        "part_offset": (list(req.part_offset) if req.part_offset else None),
        "part_rotate": (list(req.part_rotate) if req.part_rotate else None),
        "allow_no_part": bool(req.allow_no_part),
    }
    inputs = {
        "source_reference": src_ref_path,
        "source_reference_sha256": R.sha256_file(src_ref_path),
        "target": os.path.abspath(req.target),
        "target_sha256": R.sha256_file(req.target),
        "out_bma": (os.path.abspath(req.out_bma) if req.out_bma else None),
        "out_bma_sha256": (R.sha256_file(req.out_bma)
                           if req.out_bma and os.path.isfile(req.out_bma) else None),
        "graft_json": (os.path.abspath(req.graft_json) if req.graft_json else None),
        "graft_json_sha256": (R.sha256_file(req.graft_json)
                              if req.graft_json and os.path.isfile(req.graft_json)
                              else None),
        # Content hash, not the string "explicit": two different mapping files
        # produced different outputs but an identical resume key before this
        # (check correction 2026-09-20).
        "mapping_sha256": (R.sha256_json(req.mapping_overrides)
                           if req.mapping_overrides else None),
        "mapping": ("explicit" if req.mapping_overrides else None),
    }
    decisions = {
        "correspondence_status": getattr(mapping, "status", ""),
        "role_conflicts": [rc.target_name + ":" + rc.message
                           for rc in getattr(mapping, "role_conflicts", [])],
        "required_regions": list(getattr(mapping, "required_regions", [])),
        "policies": [],
    }
    return PreparedJob(
        version=PORT_JOB_VERSION, request=req, source_reference=src_ref_path,
        source_reference_sha256=inputs["source_reference_sha256"],
        source_names=tuple(str(x) for x in ref_clip.bone_names),
        source_parents=np.asarray(ref_clip.parents, dtype=np.int32),
        source_binds=np.asarray(ref_clip.bind_matrices, dtype=np.float64),
        source_weapon=src_weapon, target=tgt, target_weapon=tgt_weapon,
        pairs=pairs, mapping_result=mapping, lr_swapped=lr_swapped,
        scale=float(scale), native_rig=native_rig, mesh=mesh,
        output_prefix=output_prefix, settings=settings, inputs=inputs,
        decisions=decisions, timings=timings,
        graft_src_idxs=graft_src_idxs, graft_tgt_idxs=graft_tgt_idxs)


def _placeholder_bsa(req: PrepareRequest) -> str:
    """A BSA path that cannot collide with the target BMA (native arg validation)."""
    target = os.path.abspath(req.target)
    return target + ".port_bsa_set.placeholder.bsa"


def _ground_align(tgt: dict, gy: float) -> None:
    """Shift target rest world y by ``gy`` and rebuild locals (same as single-clip)."""
    n = len(tgt["names"])
    w = np.zeros((n, 4, 4), dtype=np.float64)
    for r in range(n):
        wp = np.array(tgt["rest_wpos"][r], dtype=np.float64)
        wp[1] = wp[1] + gy
        tgt["rest_wpos"][r] = wp
        w[r, :3, :3] = tgt["rest_wrot"][r]
        w[r, 3, :3] = tgt["rest_wpos"][r]
        w[r, 3, 3] = 1.0
    for r in range(n):
        p = int(tgt["parents"][r])
        if p >= 0:
            try:
                loc = w[r] @ np.linalg.inv(w[p])
                tgt["rest_lpos"][r] = loc[3, :3].copy()
                tgt["rest_lrot"][r] = loc[:3, :3].copy()
            except np.linalg.LinAlgError:
                lp = np.array(tgt["rest_lpos"][r], dtype=np.float64)
                lp[1] = lp[1] + gy
                tgt["rest_lpos"][r] = lp
        else:
            tgt["rest_lpos"][r] = tgt["rest_wpos"][r].copy()


def body_equality_check(prepared: PreparedJob, grafted_frames: Sequence,
                        base_frames: Sequence, base_bone_count: int, *,
                        body_groups: int = 3) -> CheckResult:
    """Wire the M0-gap (a) detector to a prepared graft run (native targets only)."""
    if prepared.native_rig is None or prepared.mesh is None:
        return CheckResult(
            "graft_body_equality", "geometric", CHECK_NOT_RUN,
            "no native paired mesh/rig available in this run; the all-frame "
            "no-graft equality control needs the paired BMA mesh", False, {})
    return check_body_equality(prepared.native_rig, prepared.mesh,
                               grafted_frames, base_frames, base_bone_count,
                               body_groups=body_groups).to_check()
