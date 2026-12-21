#!/usr/bin/env python3
"""Independent read-back validation and the M0-gap detectors (M3).

This module owns the **read-back** half of the set-level port
(M3 items 3 and 7):

* structural gates on a written BSA (label/size/count, finite channels,
  unit quaternions, frame count vs the source clip, pairing vs the actual
  paired BMA);
* an **independent** FK/palette/skinning path (no import of the production
  retargeter) used for the geometric results and the detectors;
* the two M0-gap controls:
  ``check_body_equality`` (all-frame no-graft vs graft body geometry) and
  ``check_wrist_contact`` (all-frame hand/forearm palette disagreement plus
  the hand-to-part surface gap).

Independence
------------
The engine contracts encoded here are the same ones the M0 oracle already
validates (``tests/npz_pipeline/engine_oracle.py``) and the same palette/edge
path the M2 audit used (``check_skin_sim.eng_local_mat`` / ``compose_engine`` /
``sim_bma``): row-vector local with translation on row 3, ``W_i = L_i @
W_parent`` composed only for a signed raw parent ``> 0`` (E1, ASM
1158045-1158056), and ``P_i = B_i @ W_i`` (E1/E2).  This module never imports
``npz_to_bsa.py`` so it can gate it.

Budgets are **fixture/action-qualified**, not universal anatomical thresholds
(``tests/npz_pipeline/budgets.py`` says the same): each constant below carries
its measured evidence and the report always states the measured value next to
the budget.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "VALIDATE_VERSION",
    "CHECK_PASSED", "CHECK_FAILED", "CHECK_NEEDS_REVIEW", "CHECK_NOT_RUN",
    "SAME_RIG_PALETTE_TOL",
    "WRIST_PALETTE_DISAGREEMENT_MAX_DEG",
    "HAND_PART_MAX_GAP",
    "CheckResult", "ReadbackResult",
    "quat_to_col_mat", "row_local_from_slot", "compose_worlds",
    "palette_from_binds", "unpack_weights", "mesh_group_remaps",
    "skin_vertices", "palette_relative_angle_deg", "edge_ratio_stats",
    "readback_validate", "check_body_equality", "check_body_equality_files",
    "check_wrist_contact", "hand_forearm_slots", "body_vertex_ids",
    "part_vertex_ids", "palette_frames",
]

VALIDATE_VERSION = "npz_pipeline.validate/2"

CHECK_PASSED = "passed"
CHECK_FAILED = "failed"
CHECK_NEEDS_REVIEW = "needs_review"
CHECK_NOT_RUN = "not_run"

# Float64 constructed palette comparison on a same-rig replay.  The BSA channel
# is float32 ( "BSA float32 channel entry <= 1e-5"), and a palette
# is a 4x4 product of two of those, so the entry budget is set one decade above
# the single-channel budget.  The report prints the measured maximum.
SAME_RIG_PALETTE_TOL = 1e-3

# Fixture/action-qualified wrist budgets ( §"Measured
# deformation").  Stored bowman_grafted idle hand-vs-forearm palette disagreement
# is 134.590-135.237 deg (left) / 117.002-123.690 deg (right); the corrected
# row-ordinary+aim counterfactual is 36.019-36.739 / 27.816-29.586 deg.  60 deg
# separates the known-bad stored output from the counterfactual and is declared
# here as the *fixture* budget, not a universal anatomical threshold.
WRIST_PALETTE_DISAGREEMENT_MAX_DEG = 60.0

# The same audit measured the stored hand-vertex to bow-vertex gap at
# 0.101-0.115 game units (frames 0/33/65) and stated that this does not support
# a grasp/contact pass.  A contact-correct output should be near zero; 0.05 is
# the declared fixture budget.
HAND_PART_MAX_GAP = 0.05


@dataclass(frozen=True)
class CheckResult:
    """One named validation outcome (always carries its measured value)."""

    name: str
    kind: str                    # "structural" | "pairing" | "geometric"
    status: str
    detail: str
    required: bool
    measured: Dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "kind": self.kind, "status": self.status,
            "detail": self.detail, "required": bool(self.required),
            "measured": {k: _jsonable(v) for k, v in self.measured.items()},
        }


@dataclass(frozen=True)
class ReadbackResult:
    """Aggregated read-back outcome for one written BSA."""

    version: str
    path: str
    checks: Tuple[CheckResult, ...]
    frame_count: int
    bone_count: int
    worst_frame: Optional[int] = None
    worst_bone: Optional[int] = None
    worst_region: Optional[str] = None
    error: Optional[str] = None

    def status(self) -> str:
        """Overall machine status over the **required** checks only.

        ``failed`` > ``needs_review`` > ``not_run`` > ``passed``.  Advisory
        (``required=False``) checks are measured and reported but never gate.
        """
        if self.error:
            return CHECK_FAILED
        req = [c for c in self.checks if c.required]
        if any(c.status == CHECK_FAILED for c in req):
            return CHECK_FAILED
        if any(c.status == CHECK_NEEDS_REVIEW for c in req):
            return CHECK_NEEDS_REVIEW
        if any(c.status == CHECK_NOT_RUN for c in req):
            return CHECK_NOT_RUN
        return CHECK_PASSED

    def structural(self) -> List[CheckResult]:
        return [c for c in self.checks if c.kind in ("structural", "pairing")]

    def geometric(self) -> List[CheckResult]:
        return [c for c in self.checks if c.kind == "geometric"]

    def to_dict(self) -> dict:
        return {
            "version": self.version, "path": self.path, "status": self.status(),
            "frame_count": self.frame_count, "bone_count": self.bone_count,
            "worst_frame": self.worst_frame, "worst_bone": self.worst_bone,
            "worst_region": self.worst_region, "error": self.error,
            "checks": [c.to_dict() for c in self.checks],
        }


def _jsonable(v):
    if isinstance(v, (np.floating, float)):
        return float(v)
    if isinstance(v, (np.integer, int)):
        return int(v)
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return v


# --- independent engine kinematics ------------------------------------------

def quat_to_col_mat(q) -> np.ndarray:
    """Quaternion ``(x, y, z, w)`` -> column-vector 3x3 (matches ``_quat_to_mat``)."""
    x, y, z, w = (float(v) for v in q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)


def row_local_from_slot(pos, quat) -> np.ndarray:
    """Engine row local from a BSA ``(pos, quat)`` slot (T on row 3, R = q2m.T)."""
    L = np.eye(4, dtype=np.float64)
    L[:3, :3] = quat_to_col_mat(quat).T
    L[3, :3] = np.asarray(pos, dtype=np.float64).reshape(3)
    return L


def compose_worlds(parents: Sequence[int],
                   locals_: Sequence[np.ndarray]) -> List[np.ndarray]:
    """Engine row child-first worlds; compose only for a signed raw parent ``> 0``.

    E1 (``the engine palette-composition routine`` ASM:1158045-1158056) gates composition on ``parent > 0``;
    a raw parent ``<= 0`` is a non-composed root, so its world is its local.
    """
    n = len(parents)
    worlds: List[np.ndarray] = [np.eye(4, dtype=np.float64)] * n
    for i in range(n):
        p = int(parents[i])
        L = np.asarray(locals_[i], dtype=np.float64).reshape(4, 4)
        worlds[i] = (L @ worlds[p]) if p > 0 else L.copy()
    return worlds


def palette_from_binds(binds: Sequence[np.ndarray],
                       worlds: Sequence[np.ndarray]) -> List[np.ndarray]:
    """``P_i = B_i @ W_i`` for every slot (E1/E2, stored bind on the left)."""
    out: List[np.ndarray] = []
    for i in range(len(binds)):
        B = np.asarray(binds[i], dtype=np.float64).reshape(4, 4)
        out.append(B @ np.asarray(worlds[i], dtype=np.float64).reshape(4, 4))
    return out


def palette_frames(binds: Sequence[np.ndarray], parents: Sequence[int],
                   frames: Sequence) -> List[List[np.ndarray]]:
    """Palette per frame for a whole BSA frame list."""
    out = []
    for fr in frames:
        locs = [row_local_from_slot(p, q) for (p, q) in fr]
        out.append(palette_from_binds(binds, compose_worlds(parents, locs)))
    return out


def _world_poses(parents: Sequence[int],
                 frames: Sequence) -> List[List[np.ndarray]]:
    """World matrices per frame (independent child-first FK on the frame locals)."""
    out = []
    for fr in frames:
        locs = [row_local_from_slot(p, q) for (p, q) in fr]
        out.append(compose_worlds(parents, locs))
    return out


def _local_translation_gap(frames: Sequence, source_frames: Sequence,
                           bc: int, tol: float = 1e-4) -> Tuple[float, int]:
    """Max per-slot local-translation difference and the slot count over ``tol``."""
    n = min(len(frames), len(source_frames))
    worst = 0.0
    slots: set = set()
    for fi in range(n):
        for i in range(min(bc, len(frames[fi]), len(source_frames[fi]))):
            d = float(np.max(np.abs(
                np.asarray(frames[fi][i][0], dtype=np.float64)
                - np.asarray(source_frames[fi][i][0], dtype=np.float64))))
            if d > worst:
                worst = d
            if d > tol:
                slots.add(i)
    return worst, len(slots)


def unpack_weights(dword: int) -> List[int]:
    """Packed skinning-weight DWORD -> 4 bytes (low byte first)."""
    w = int(dword)
    return [(w >> (8 * k)) & 0xFF for k in range(4)]


def mesh_group_remaps(mesh) -> Tuple[List[int], List[Optional[Tuple[int, ...]]]]:
    """Return ``(vert_group_index, vert_remap)`` arrays for every mesh vertex.

    A vertex belongs to the group whose index range contains it (``indices``
    slice, matching the reader/exporter convention), and inherits that group's
    ``bone_remap`` (slot -> global).  Vertices outside every range get ``None``.
    """
    n = len(mesh["verts"])
    vert_group: List[int] = [-1] * n
    indices = mesh["indices"]
    groups = sorted(mesh["groups"], key=lambda g: int(g[4]))
    remaps: List[Optional[Tuple[int, ...]]] = [None] * n
    for gi, g in enumerate(groups):
        start, count = int(g[2]), int(g[3])
        rm = tuple(int(x) for x in g[6])
        for j in range(start, min(start + count, len(indices))):
            vi = int(indices[j])
            if 0 <= vi < n and vert_group[vi] < 0:
                vert_group[vi] = gi
                remaps[vi] = rm
    return vert_group, remaps


class _SkinPlan:
    """Static per-vertex skinning data, computed once and reused per frame.

    ``skin_vertices`` used to rebuild this data **and** run a Python per-vertex
    loop on every call; ``readback_validate`` calls it once per frame, so it
    dominated the set-level runtime.  The plan precomputes the homogeneous rest
    positions and the four ``(global slot, weight)`` channels per vertex; each
    frame is then four vectorised ``einsum`` accumulations.  The accumulation
    order (channel ``k = 0..3``) is unchanged, so the result matches the scalar
    loop.
    """

    def __init__(self, mesh, remaps: Sequence[Optional[Tuple[int, ...]]]):
        verts = mesh["verts"]
        n = len(verts)
        pos = (np.array([v["pos"] for v in verts], dtype=np.float64)
               if n else np.zeros((0, 3), dtype=np.float64))
        ph = np.ones((n, 4), dtype=np.float64)
        if n:
            ph[:, :3] = pos
        gidx = np.full((n, 4), -1, dtype=np.int64)
        wgt = np.zeros((n, 4), dtype=np.float64)
        for vi in range(n):
            rm = remaps[vi]
            if rm is None:
                continue
            v = verts[vi]
            wd = int(v["weights"])
            for k in range(4):
                w = (wd >> (8 * k)) & 0xFF
                if w == 0:
                    continue
                slot = int(v["bones"][k])
                if slot == 255 or slot >= len(rm):
                    continue
                g = int(rm[slot])
                if g == 255:
                    continue
                gidx[vi, k] = g
                wgt[vi, k] = w / 255.0
        self.ph = ph
        self.gidx = gidx
        self.wgt = wgt
        self.n = n

    def skin(self, palette: Sequence[np.ndarray],
             ids: Optional[Sequence[int]] = None) -> np.ndarray:
        n = self.n
        out = np.zeros((n, 3), dtype=np.float64)
        if n == 0:
            return out
        K = len(palette)
        if K == 0:
            return out
        P = np.zeros((K, 4, 4), dtype=np.float64)
        for i in range(K):
            Pi = palette[i]
            if Pi is not None:
                P[i] = Pi
        use = (np.arange(n, dtype=np.int64) if ids is None
               else np.asarray(ids, dtype=np.int64))
        if use.size == 0:
            return out
        g = self.gidx[use]
        w = self.wgt[use]
        ph = self.ph[use]
        acc = np.zeros((use.size, 3), dtype=np.float64)
        for k in range(4):
            gk = g[:, k]
            valid = (gk >= 0) & (gk < K)
            if not bool(valid.any()):
                continue
            contrib = np.einsum("mi,mij->mj", ph, P[np.where(valid, gk, 0)])
            acc += w[:, k:k + 1] * contrib[:, :3]
        out[use] = acc
        return out


def skin_vertices(mesh, remaps: Sequence[Optional[Tuple[int, ...]]],
                  palette: Sequence[np.ndarray],
                  ids: Optional[Sequence[int]] = None) -> np.ndarray:
    """Engine skinning ``v' = sum_k w_k * (v | 1) @ P[global_k]`` (row-vector)."""
    return _SkinPlan(mesh, remaps).skin(palette, ids)


def palette_relative_angle_deg(a: np.ndarray, b: np.ndarray) -> float:
    """Rotation angle (degrees) between two matrices' linear blocks."""
    R = np.asarray(a, dtype=np.float64)[:3, :3].T @ np.asarray(b, dtype=np.float64)[:3, :3]
    tr = (float(np.trace(R)) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, tr))))


def edge_ratio_stats(rest_pos: np.ndarray, anim_pos: np.ndarray,
                     faces: np.ndarray) -> Dict[str, float]:
    """Edge-length ratio stats ``|anim| / |rest|`` over all unique face edges."""
    e = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    rl = np.sqrt(((rest_pos[e[:, 0]] - rest_pos[e[:, 1]]) ** 2).sum(1))
    sl = np.sqrt(((anim_pos[e[:, 0]] - anim_pos[e[:, 1]]) ** 2).sum(1))
    keep = rl > 1e-10
    if not np.any(keep):
        return {"count": 0, "median": 0.0, "p95": 0.0, "max": 0.0}
    r = sl[keep] / rl[keep]
    return {"count": int(r.size), "median": float(np.median(r)),
            "p95": float(np.percentile(r, 95)), "max": float(r.max())}


# --- read-back validation ----------------------------------------------------

def _vertex_rest_pos(mesh) -> np.ndarray:
    verts = mesh["verts"]
    return (np.array([v["pos"] for v in verts], dtype=np.float64)
            if verts else np.zeros((0, 3)))


def readback_validate(bsa_path: str, *,
                      rig=None,
                      mesh=None,
                      expected_fc: Optional[int] = None,
                      expected_bc: Optional[int] = None,
                      source_frames: Optional[Sequence] = None,
                      source_labels: Optional[Sequence[str]] = None,
                      source_binds: Optional[Sequence[np.ndarray]] = None,
                      source_parents: Optional[Sequence[int]] = None,
                      part_slots: Optional[Sequence[int]] = None,
                      rot_tol: float = SAME_RIG_PALETTE_TOL,
                      pos_tol: float = 5e-3,
                      edge_budget: Optional[float] = None) -> ReadbackResult:
    """Read a written BSA back and validate it structurally and geometrically.

    ``rig`` is a :class:`~npz_pipeline.native_target.NativeTargetRig` (optional):
    its presence enables the pairing check, the paired-BMA geometric results and
    the worst-region attribution.  Without it the structural gates still run and
    the BMA-dependent checks are reported ``not_run`` (never silently passed).

    ``source_frames``/``source_binds``/``source_parents`` (optional) enable the
    **same-rig replay** geometric gate: the read-back palette is compared against
    an independently composed source palette.
    """
    from bsa_io import bsa_validate, read_bsa

    checks: List[CheckResult] = []
    info = bsa_validate(bsa_path)
    hdr = info.get("header") or {}
    fc = int(hdr.get("frame_count", 0))
    bc = int(hdr.get("bone_count", 0))

    checks.append(CheckResult(
        "bsa_structure", "structural",
        CHECK_PASSED if info["ok"] else CHECK_FAILED,
        ("AnimationHeader label, file size and AnimationFrame label match"
         if info["ok"] else "; ".join(info["issues"])),
        True, {"ok": bool(info["ok"]), "issues": list(info["issues"]),
               "actual_size": hdr.get("actual_size"),
               "expected_size": hdr.get("expected_size")}))

    if expected_bc is not None:
        ok = bc == int(expected_bc)
        checks.append(CheckResult(
            "bone_count_matches_paired_bma", "pairing",
            CHECK_PASSED if ok else CHECK_FAILED,
            f"BSA bc={bc}, paired BMA bc={int(expected_bc)} (E4 the engine attach-count gate accepts "
            "only equal counts)" if not ok else
            f"BSA bc={bc} == paired BMA bc={int(expected_bc)}",
            True, {"bsa_bc": bc, "paired_bc": int(expected_bc)}))
    else:
        checks.append(CheckResult(
            "bone_count_matches_paired_bma", "pairing", CHECK_NOT_RUN,
            "no paired BMA supplied; cannot apply the E4 count gate", True,
            {"bsa_bc": bc}))

    if expected_fc is not None:
        ok = fc == int(expected_fc)
        checks.append(CheckResult(
            "frame_count_matches_source", "structural",
            CHECK_PASSED if ok else CHECK_FAILED,
            f"BSA fc={fc}, source clip fc={int(expected_fc)}",
            True, {"bsa_fc": fc, "source_fc": int(expected_fc)}))
    else:
        checks.append(CheckResult(
            "frame_count_matches_source", "structural", CHECK_NOT_RUN,
            "no source clip frame count supplied", True, {"bsa_fc": fc}))

    try:
        _h, frames = read_bsa(bsa_path)
    except Exception as exc:  # pragma: no cover - bsa_validate already reported
        return ReadbackResult(VALIDATE_VERSION, bsa_path, tuple(checks), fc, bc,
                              error=f"read_bsa failed: {exc}")

    pos = np.array([[fr[i][0] for i in range(bc)] for fr in frames], dtype=np.float64)
    quat = np.array([[fr[i][1] for i in range(bc)] for fr in frames], dtype=np.float64)
    finite = bool(np.all(np.isfinite(pos)) and np.all(np.isfinite(quat)))
    checks.append(CheckResult(
        "channels_finite", "structural",
        CHECK_PASSED if finite else CHECK_FAILED,
        "all position/quaternion channels finite" if finite else
        "non-finite entry in the read-back channels", True,
        {"positions": int(pos.size), "quaternions": int(quat.size)}))

    norms = np.linalg.norm(quat, axis=2)
    worst_norm_err = float(np.max(np.abs(norms - 1.0))) if norms.size else 0.0
    unit = worst_norm_err <= 2e-3
    checks.append(CheckResult(
        "quaternion_unit_norm", "structural",
        CHECK_PASSED if unit else CHECK_FAILED,
        f"max |‖q‖-1| = {worst_norm_err:.3e} (float32 storage budget 2e-3)",
        True, {"max_norm_error": worst_norm_err}))

    if rig is not None:
        from npz_pipeline.paired_rig import PairedRigError, validate_rest_pair
        try:
            median = validate_rest_pair(
                rig, frames, exclude_slots=part_slots or ())
            checks.append(CheckResult(
                "paired_rest", "pairing", CHECK_PASSED,
                f"BSA rest matches the paired BMA rest (median ratio {median:.6f})",
                True, {"median_ratio": median}))
        except PairedRigError as exc:
            checks.append(CheckResult(
                "paired_rest", "pairing", CHECK_FAILED, str(exc), True, {}))
    else:
        checks.append(CheckResult(
            "paired_rest", "pairing", CHECK_NOT_RUN,
            "no paired BMA rig supplied; rest pairing cannot be checked", True, {}))

    binds = None
    parents = None
    if rig is not None:
        binds = [np.asarray(b, dtype=np.float64).reshape(4, 4) for b in rig.binds]
        parents = [int(p) for p in rig.raw_parents]
    elif source_binds is not None and source_parents is not None:
        binds = [np.asarray(b, dtype=np.float64).reshape(4, 4) for b in source_binds]
        parents = [int(p) for p in source_parents]

    worst_frame = worst_bone = None
    worst_region = None
    if binds is not None and len(binds) == bc:
        P_all = palette_frames(binds, parents, frames)
        pal_finite = bool(P_all) and all(
            np.all(np.isfinite(P)) for Pf in P_all for P in Pf)
        checks.append(CheckResult(
            "independent_fk", "geometric",
            CHECK_PASSED if pal_finite else CHECK_FAILED,
            "independent child-first FK composes a finite palette per frame"
            if pal_finite else "independent FK produced a non-finite palette",
            True, {"frames": len(P_all), "bones": bc}))

        if mesh is not None:
            rest = _vertex_rest_pos(mesh)
            faces = np.array(mesh["indices"], dtype=np.int64).reshape(-1, 3)
            _, remaps = mesh_group_remaps(mesh)
            skinner = _SkinPlan(mesh, remaps)
            worst = 0.0
            worst_stats: Dict[str, float] = {}
            wor = None
            worst_edge: Optional[Tuple[int, int]] = None
            for fi, P in enumerate(P_all):
                anim = skinner.skin(P)
                st, edge = _edge_ratio_worst(rest, anim, faces)
                if st["max"] > worst:
                    worst, worst_stats, wor, worst_edge = st["max"], st, fi, edge
            if wor is not None:
                worst_frame = int(wor)
                worst_region, worst_bone = _region_of_vertices(
                    mesh, remaps, () if worst_edge is None else worst_edge)
            budget_ok = (edge_budget is None) or (worst <= float(edge_budget))
            status = CHECK_NOT_RUN if edge_budget is None else (
                CHECK_PASSED if budget_ok else CHECK_NEEDS_REVIEW)
            detail = (f"worst frame {worst_frame} max edge ratio {worst:.5f}"
                      + ("" if edge_budget is None else
                         f" (declared budget {float(edge_budget):g})"))
            checks.append(CheckResult(
                "deformation_profile", "geometric", status, detail,
                edge_budget is not None,
                {"worst_frame": worst_frame, "worst_max": worst,
                 "worst_region": worst_region, "worst_bone": worst_bone,
                 "stats": worst_stats,
                 "budget": (None if edge_budget is None else float(edge_budget))}))
        else:
            checks.append(CheckResult(
                "deformation_profile", "geometric", CHECK_NOT_RUN,
                "no paired mesh supplied; skinned geometry not measured",
                edge_budget is not None,
                {"budget": (None if edge_budget is None else float(edge_budget))}))

        if rig is not None and source_frames is not None:
            # Same-rig ground truth requires a *paired BMA*: without one there is
            # nothing to establish that the target skeleton equals the source
            # skeleton (check correction 2026-09-20 — the old code took the
            # source's own binds/parents as the "paired rig", so the equality test
            # was trivially true and the report claimed a *passed* same-rig replay
            # for a rig that was never verified).
            same_rig = _rigs_match(binds, parents, source_binds, source_parents,
                                   source_labels, rig)
            if same_rig:
                s_binds = [np.asarray(b, dtype=np.float64).reshape(4, 4)
                           for b in source_binds]
                s_parents = [int(p) for p in source_parents]
                src_P = palette_frames(s_binds, s_parents, source_frames)
                # Palette (bind @ world) deviation: advisory measurement.
                pal_max, pal_frame = 0.0, None
                for fi in range(min(len(src_P), len(P_all))):
                    d = 0.0
                    for i in range(bc):
                        d = max(d, float(np.max(np.abs(P_all[fi][i] - src_P[fi][i]))))
                    if d > pal_max:
                        pal_max, pal_frame = d, fi
                checks.append(CheckResult(
                    "same_rig_palette", "geometric", CHECK_NOT_RUN,
                    f"read-back palette vs independent source palette: max entry "
                    f"difference {pal_max:.3e} at frame {pal_frame} (advisory; the "
                    "same-rig rotation/position checks below are the underlying "
                    "measurements and are also advisory)",
                    False, {"max_entry_diff": pal_max, "worst_frame": pal_frame}))

                # Required same-rig gates: world rotation and world position.
                s_worlds = _world_poses(s_parents, source_frames)
                r_worlds = _world_poses(parents, frames)
                rot_max, rot_where = 0.0, None
                pos_max, pos_where = 0.0, None
                pos_all: List[float] = []
                n_frames = min(len(s_worlds), len(r_worlds))
                for fi in range(n_frames):
                    for i in range(bc):
                        dr = float(np.max(np.abs(
                            s_worlds[fi][i][:3, :3] - r_worlds[fi][i][:3, :3])))
                        if dr > rot_max:
                            rot_max, rot_where = dr, (fi, i)
                        dp = float(np.max(np.abs(
                            s_worlds[fi][i][3, :3] - r_worlds[fi][i][3, :3])))
                        pos_all.append(dp)
                        if dp > pos_max:
                            pos_max, pos_where = dp, (fi, i)
                rot_ok = rot_max <= float(rot_tol)
                checks.append(CheckResult(
                    "same_rig_replay_rotation", "geometric",
                    CHECK_PASSED if rot_ok else CHECK_FAILED,
                    f"same-rig world rotation vs the source clip: max |Δ| "
                    f"{rot_max:.3e} at frame {rot_where[0] if rot_where else None} "
                    f"slot {rot_where[1] if rot_where else None} "
                    f"(budget {rot_tol:g}; advisory — the default policy set "
                    "(finger neutral / aim / head look-at) intentionally deviates "
                    "from a literal replay)",
                    False, {"max_rotation_diff": rot_max,
                            "worst": list(rot_where) if rot_where else None,
                            "budget": float(rot_tol)}))
                pos_ok = pos_max <= float(pos_tol)
                pos_mean = float(np.mean(pos_all)) if pos_all else 0.0
                pos_p95 = float(np.percentile(pos_all, 95)) if pos_all else 0.0
                local_tmax, local_slots = _local_translation_gap(
                    frames, source_frames, bc)
                checks.append(CheckResult(
                    "same_rig_replay_position", "geometric",
                    CHECK_PASSED if pos_ok else CHECK_FAILED,
                    f"same-rig world position vs the source clip: max |Δ| "
                    f"{pos_max:.6f} at frame {pos_where[0] if pos_where else None} "
                    f"slot {pos_where[1] if pos_where else None} "
                    f"({source_labels[pos_where[1]] if (pos_where and source_labels) else ''})"
                    f"; mean |Δ| {pos_mean:.6f} / p95 {pos_p95:.6f} over "
                    f"{len(pos_all)} frame-slot samples "
                    f"(budget {pos_tol:g}; advisory). A mean of the same order as "
                    "the max means a whole-body offset rather than a local artifact. "
                    + (f"Non-root local translation differs from the source by up to "
                       f"{local_tmax:.6f} on {local_slots} slot(s); the remaining "
                       "difference is expected only on aim-covered children, whose "
                       "rest local is kept to preserve the aim direction "
                       "(-09-20)"
                       if local_slots else
                       f"Local translation channel matches the source "
                       f"(max |Δ| {local_tmax:.3e})"),
                    False, {"max_position_diff": pos_max,
                            "mean_position_diff": pos_mean,
                            "p95_position_diff": pos_p95,
                            "worst": list(pos_where) if pos_where else None,
                            "budget": float(pos_tol),
                            "max_local_translation_diff": local_tmax,
                            "translation_slots": local_slots}))
            else:
                checks.append(CheckResult(
                    "same_rig_replay_rotation", "geometric", CHECK_NOT_RUN,
                    "source rig differs from the paired BMA rig; there is no "
                    "same-rig ground truth for this target", False, {}))
                checks.append(CheckResult(
                    "same_rig_replay_position", "geometric", CHECK_NOT_RUN,
                    "source rig differs from the paired BMA rig; there is no "
                    "same-rig ground truth for this target", False, {}))
        else:
            reason = ("no paired BMA was supplied; same-rig ground truth cannot be "
                      "established without one" if rig is None else
                      "no source clip frames supplied")
            for name in ("same_rig_replay_rotation", "same_rig_replay_position"):
                checks.append(CheckResult(name, "geometric", CHECK_NOT_RUN,
                                          reason, False, {}))
    else:
        checks.append(CheckResult(
            "independent_fk", "geometric", CHECK_NOT_RUN,
            "no usable bind/parent set (no paired BMA and no source rig)", True, {}))
        # State the absence explicitly rather than omitting the checks: an absent
        # entry must never read as a satisfied one (check correction 2026-09-20).
        for name in ("same_rig_replay_rotation", "same_rig_replay_position"):
            checks.append(CheckResult(
                name, "geometric", CHECK_NOT_RUN,
                "no usable bind/parent set (no paired BMA and no source rig); "
                "same-rig ground truth cannot be established", False, {}))
        # A declared edge budget must always yield a check: silently omitting it
        # (the pre-correction behaviour, 2026-09-20) let an operator's explicit
        # geometric budget disappear without a trace in the report.
        checks.append(CheckResult(
            "deformation_profile", "geometric", CHECK_NOT_RUN,
            "no usable bind/parent set (no paired BMA and no source rig); skinned "
            "geometry cannot be measured",
            edge_budget is not None,
            {"budget": (None if edge_budget is None else float(edge_budget))}))

    return ReadbackResult(VALIDATE_VERSION, bsa_path, tuple(checks), fc, bc,
                          worst_frame=worst_frame, worst_bone=worst_bone,
                          worst_region=worst_region)


def _rigs_match(binds, parents, source_binds, source_parents, source_labels,
                rig) -> bool:
    if source_binds is None or source_parents is None:
        return False
    if len(source_binds) != len(binds):
        return False
    if rig is not None and source_labels is not None:
        if [str(x) for x in rig.names] != [str(x) for x in source_labels]:
            return False
    if [int(p) for p in source_parents] != [int(p) for p in parents]:
        return False
    a = np.array([np.asarray(b, dtype=np.float64).reshape(4, 4) for b in binds])
    b = np.array([np.asarray(x, dtype=np.float64).reshape(4, 4) for x in source_binds])
    return bool(np.max(np.abs(a - b)) <= 1e-4)


def _edge_ratio_worst(rest_pos: np.ndarray, anim_pos: np.ndarray,
                      faces: np.ndarray) -> Tuple[Dict[str, float], Optional[Tuple[int, int]]]:
    """Edge-ratio stats plus the face edge that produced the maximum ratio."""
    e = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    rl = np.sqrt(((rest_pos[e[:, 0]] - rest_pos[e[:, 1]]) ** 2).sum(1))
    sl = np.sqrt(((anim_pos[e[:, 0]] - anim_pos[e[:, 1]]) ** 2).sum(1))
    keep = rl > 1e-10
    if not np.any(keep):
        return {"count": 0, "median": 0.0, "p95": 0.0, "max": 0.0}, None
    ek = e[keep]
    r = sl[keep] / rl[keep]
    k = int(np.argmax(r))
    return ({"count": int(r.size), "median": float(np.median(r)),
             "p95": float(np.percentile(r, 95)), "max": float(r.max())},
            (int(ek[k, 0]), int(ek[k, 1])))


def _region_of_vertices(mesh, remaps, vertices) -> Tuple[Optional[str], Optional[int]]:
    """Name/global slot of the dominant bone of the given vertices.

    Region attribution uses the actual group ``bone_remap`` and packed weights,
    never a name-only guess about what the bone *does*.
    """
    skeleton = mesh.get("skeleton") or []
    names = [s[0] for s in skeleton]
    counts: Dict[int, int] = {}
    for vi in vertices:
        rm = remaps[vi]
        if rm is None:
            continue
        v = mesh["verts"][vi]
        ws = unpack_weights(v["weights"])
        best, bw = -1, -1
        for k in range(4):
            if ws[k] > bw:
                bw, best = ws[k], int(v["bones"][k])
        if best < 0 or best >= len(rm):
            continue
        g = int(rm[best])
        counts[g] = counts.get(g, 0) + 1
    if not counts:
        return None, None
    g = max(counts, key=lambda k: (counts[k], -k))
    name = names[g] if 0 <= g < len(names) else f"slot{g}"
    return str(name), int(g)


# --- M0-gap detectors --------------------------------------------------------

def body_vertex_ids(mesh, body_groups: int = 3) -> np.ndarray:
    """Vertices belonging to the first ``body_groups`` draw groups (sorted)."""
    vert_group, _ = mesh_group_remaps(mesh)
    ids = [vi for vi, g in enumerate(vert_group) if 0 <= g < int(body_groups)]
    return np.array(sorted(ids), dtype=np.int64)


def part_vertex_ids(mesh, from_group: int = 3) -> np.ndarray:
    """Vertices belonging to the appended-part groups (``>= from_group``)."""
    vert_group, _ = mesh_group_remaps(mesh)
    ids = [vi for vi, g in enumerate(vert_group) if g >= int(from_group)]
    return np.array(sorted(ids), dtype=np.int64)


def hand_forearm_slots(names: Sequence[str]) -> Dict[str, Optional[int]]:
    """Find left/right hand and forearm global slots by stored name (display search)."""
    low = [str(n).lower() for n in names]

    def find(*pats):
        for i, n in enumerate(low):
            if all(p in n for p in pats):
                return i
        return None

    return {
        "left_hand": find("lefthand"),
        "left_forearm": find("leftforearm"),
        "right_hand": find("righthand"),
        "right_forearm": find("rightforearm"),
    }


def _pad_frames(frames: Sequence, bone_count: int) -> List[list]:
    """Pad a frame list to ``bone_count`` slots with identity (rest) slots."""
    out = []
    ident = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    for fr in frames:
        row = list(fr)
        while len(row) < bone_count:
            row.append(ident)
        out.append(row[:bone_count])
    return out


@dataclass(frozen=True)
class BodyEqualityResult:
    """All-frame no-graft vs graft body geometry comparison."""

    status: str
    detail: str
    frames_compared: int
    body_vertices: int
    max_body_diff: float
    budget: float

    def to_check(self) -> CheckResult:
        return CheckResult(
            "graft_body_equality", "geometric", self.status, self.detail,
            self.status != CHECK_NOT_RUN,
            {"frames": self.frames_compared, "body_vertices": self.body_vertices,
             "max_body_diff": self.max_body_diff, "budget": self.budget})


def check_body_equality(rig, mesh, grafted_frames: Sequence,
                        base_frames: Sequence, base_bone_count: int,
                        *, body_groups: int = 3, tol: float = 1e-5
                        ) -> BodyEqualityResult:
    """All-frame no-graft vs graft **body** geometry equality (M0 gap (a)).

    ``base_frames`` are the no-graft retarget channels (fewer or equal slots);
    they are padded to the grafted slot count with identity and the **same**
    grafted BMA/binds are used, so the only difference under test is which
    channels the body vertices are skinned through.  Any body vertex that picks
    up an appended-slot weight, or any appended bone that shifts the base slot
    range, changes the body geometry and fails here.

    Evidence: "Graft/no-graft and neutral
    controls" (base-material skinned vertices pre vs post = max difference 0.0
    over all 66 frames).
    """
    if not len(base_frames) or not len(grafted_frames):
        return BodyEqualityResult(CHECK_NOT_RUN,
                                  "no frames supplied for one of the two runs",
                                  0, 0, 0.0, float(tol))
    if len(base_frames) != len(grafted_frames):
        return BodyEqualityResult(CHECK_FAILED,
                                  f"frame count differs: no-graft "
                                  f"{len(base_frames)} vs graft "
                                  f"{len(grafted_frames)}",
                                  0, 0, 0.0, float(tol))
    binds = [np.asarray(b, dtype=np.float64).reshape(4, 4) for b in rig.binds]
    parents = [int(p) for p in rig.raw_parents]
    ids = body_vertex_ids(mesh, body_groups)
    if not len(ids):
        return BodyEqualityResult(CHECK_NOT_RUN,
                                  "no body vertices found for the declared groups",
                                  0, 0, 0.0, float(tol))
    _, remaps = mesh_group_remaps(mesh)
    skinner = _SkinPlan(mesh, remaps)
    padded = _pad_frames(base_frames, len(binds))
    maxd = 0.0
    for fi in range(len(grafted_frames)):
        Pg = palette_from_binds(binds, compose_worlds(
            parents, [row_local_from_slot(p, q) for (p, q) in grafted_frames[fi]]))
        Pb = palette_from_binds(binds, compose_worlds(
            parents, [row_local_from_slot(p, q) for (p, q) in padded[fi]]))
        Sg = skinner.skin(Pg, ids)
        Sb = skinner.skin(Pb, ids)
        maxd = max(maxd, float(np.max(np.abs(Sg[ids] - Sb[ids]))))
    ok = maxd <= float(tol)
    return BodyEqualityResult(
        CHECK_PASSED if ok else CHECK_FAILED,
        (f"body geometry identical with/without the graft channels over "
         f"{len(grafted_frames)} frames (max diff {maxd:.3e} <= {tol:g})" if ok else
         f"graft changed body geometry: max diff {maxd:.6f} > {tol:g} over "
         f"{len(grafted_frames)} frames"),
        len(grafted_frames), int(len(ids)), maxd, float(tol))


def check_body_equality_files(grafted_bma: str, grafted_bsa: str,
                              base_bma: str, base_bsa: str,
                              *, body_groups: int = 3,
                              generation_factor: float = 2.0,
                              tol: float = 1e-5) -> BodyEqualityResult:
    """File-level wrapper for :func:`check_body_equality`.

    Guards against a fixture-generation mismatch: the base BMA must have the
    same base-range names/parents and a rest span within ``generation_factor`` of
    the grafted base range, otherwise the comparison is ``not_run`` (a Z-up or
    differently scaled base file is a different generation, not a body defect).
    """
    from bms_reader import read_bms
    from bsa_io import read_bsa

    g_mesh = read_bms(grafted_bma)
    b_mesh = read_bms(base_bma)
    n_base = len(b_mesh["skeleton"])
    if n_base > len(g_mesh["skeleton"]):
        return BodyEqualityResult(CHECK_NOT_RUN, "base BMA has more bones than the "
                                  "grafted BMA", 0, 0, 0.0, float(tol))
    g_names = [s[0] for s in g_mesh["skeleton"]][:n_base]
    b_names = [s[0] for s in b_mesh["skeleton"]]
    g_par = [int(s[1]) for s in g_mesh["skeleton"]][:n_base]
    b_par = [int(s[1]) for s in b_mesh["skeleton"]]
    if g_names != b_names or g_par != b_par:
        return BodyEqualityResult(CHECK_NOT_RUN,
                                  "base BMA is not the grafted BMA's base range "
                                  "(names/parents differ); not a matched no-graft pair",
                                  0, 0, 0.0, float(tol))
    g_span = _rest_span(g_mesh, n_base)
    b_span = _rest_span(b_mesh, n_base)
    if b_span <= 1e-12 or g_span <= 1e-12:
        return BodyEqualityResult(CHECK_NOT_RUN, "degenerate rest span", 0, 0, 0.0, tol)
    factor = max(b_span / g_span, g_span / b_span)
    if factor > float(generation_factor):
        return BodyEqualityResult(
            CHECK_NOT_RUN,
            f"base BMA rest span is {factor:.2f}x the grafted base range "
            "(different generation/units); not a matched no-graft pair",
            0, 0, 0.0, float(tol))
    _hg, g_frames = read_bsa(grafted_bsa)
    _hb, b_frames = read_bsa(base_bsa)
    rig = _FrameRig(g_mesh)
    return check_body_equality(rig, g_mesh, g_frames, b_frames, n_base,
                               body_groups=body_groups, tol=tol)


class _FrameRig:
    """Minimal ``rig`` shim (binds/raw_parents) for the pure detector helpers."""

    def __init__(self, mesh):
        self.binds = [np.asarray(s[7], dtype=np.float64).reshape(4, 4)
                      for s in mesh["skeleton"]]
        self.raw_parents = [int(s[1]) for s in mesh["skeleton"]]


def _rest_span(mesh, n_bones: int) -> float:
    rest = []
    for i in range(min(n_bones, len(mesh["skeleton"]))):
        b = np.asarray(mesh["skeleton"][i][7], dtype=np.float64).reshape(4, 4)
        rest.append(np.linalg.inv(b)[3, :3])
    if not rest:
        return 0.0
    rest = np.array(rest)
    return float(np.linalg.norm(rest.max(0) - rest.min(0)))


@dataclass(frozen=True)
class WristContactResult:
    """Wrist/contact anomaly detector outcome (M0 gap (b))."""

    status: str
    detail: str
    disagreement_deg_max: float
    disagreement_deg_min: float
    gap_min: float
    gap_frames: Tuple[int, ...]
    hand_vertices: int
    part_vertices: int
    budget_deg: float
    budget_gap: float
    slots: Dict[str, Optional[int]] = field(default_factory=dict)

    def to_checks(self) -> List[CheckResult]:
        # A ``not_run`` detector must never derive ``passed`` required checks from
        # its zero-valued measurements (check correction 2026-09-20: with no
        # hand/forearm slot pair the old code emitted two required *passed* checks).
        not_run = self.status == CHECK_NOT_RUN
        return [
            CheckResult(
                "wrist_palette_disagreement", "geometric",
                CHECK_NOT_RUN if not_run else (
                    CHECK_PASSED if (self.disagreement_deg_max <= self.budget_deg)
                    else CHECK_FAILED),
                (f"not measured: {self.detail}" if not_run else
                 f"hand-vs-forearm palette disagreement "
                 f"{self.disagreement_deg_min:.3f}-{self.disagreement_deg_max:.3f} deg "
                 f"(budget {self.budget_deg:g})"),
                True, {"min": self.disagreement_deg_min,
                       "max": self.disagreement_deg_max,
                       "budget_deg": self.budget_deg, "slots": self.slots}),
            CheckResult(
                "hand_part_gap", "geometric",
                CHECK_NOT_RUN if not_run else (
                    CHECK_PASSED if (self.gap_min <= self.budget_gap)
                    else CHECK_FAILED),
                (f"not measured: {self.detail}" if not_run else
                 f"min hand-to-part vertex gap {self.gap_min:.6f} over frames "
                 f"{list(self.gap_frames)} (declared contact budget "
                 f"{self.budget_gap:g}; a gap larger than the budget means contact "
                 "is not demonstrated)"),
                True, {"min_gap": self.gap_min, "frames": list(self.gap_frames),
                       "budget_gap": self.budget_gap,
                       "hand_vertices": self.hand_vertices,
                       "part_vertices": self.part_vertices}),
        ]


def check_wrist_contact(rig, mesh, frames: Sequence,
                        *, part_from_group: int = 3,
                        sample_frames: Optional[Sequence[int]] = None,
                        budget_deg: float = WRIST_PALETTE_DISAGREEMENT_MAX_DEG,
                        budget_gap: float = HAND_PART_MAX_GAP
                        ) -> WristContactResult:
    """All-frame wrist palette disagreement + hand-to-part surface gap (M0 gap (b)).

    Fails on the stored known-bad ``out/bowman_grafted.bma`` +
    ``out/bowman_grafted_idle.bsa``: measured 134.590-135.237 deg left /
    117.002-123.690 deg right disagreement and a 0.102-0.115 min gap (audit
    notes).  It is a *fixture-qualified* budget: the corrected
    row-ordinary+aim counterfactual measures 36.0-36.7 / 27.8-29.6 deg.
    """
    slots = hand_forearm_slots(rig.names)
    lh, lf = slots["left_hand"], slots["left_forearm"]
    rh, rf = slots["right_hand"], slots["right_forearm"]
    if lh is None or lf is None:
        return WristContactResult(
            CHECK_NOT_RUN, "no left hand/forearm slot pair found by stored name",
            0.0, 0.0, 0.0, (), 0, 0, float(budget_deg), float(budget_gap), slots)
    binds = [np.asarray(b, dtype=np.float64).reshape(4, 4) for b in rig.binds]
    parents = [int(p) for p in rig.raw_parents]
    _, remaps = mesh_group_remaps(mesh)
    part_ids = part_vertex_ids(mesh, part_from_group)
    hand_ids = _hand_vertex_ids(mesh, remaps, {lh, rh})
    P_all = palette_frames(binds, parents, frames)
    left = [palette_relative_angle_deg(P[lh], P[lf]) for P in P_all]
    right = ([palette_relative_angle_deg(P[rh], P[rf]) for P in P_all]
             if (rh is not None and rf is not None) else [0.0])
    dmin = min(min(left), min(right))
    dmax = max(max(left), max(right))
    if not len(part_ids) or not len(hand_ids):
        gap = float("inf")
        gap_frames: Tuple[int, ...] = ()
    else:
        if sample_frames is None:
            sample_frames = tuple(sorted({0, len(P_all) // 2, len(P_all) - 1}))
        gap_frames = tuple(int(x) for x in sample_frames)
        gap = float("inf")
        skinner = _SkinPlan(mesh, remaps)
        for fi in gap_frames:
            anim = skinner.skin(P_all[fi])
            d = np.sqrt(((anim[hand_ids][:, None, :]
                          - anim[part_ids][None, :, :]) ** 2).sum(-1)).min()
            gap = min(gap, float(d))
    status = CHECK_PASSED if (dmax <= budget_deg and gap <= budget_gap) else CHECK_FAILED
    detail = (f"hand/forearm palette disagreement {dmin:.3f}-{dmax:.3f} deg "
              f"(budget {budget_deg:g}); min hand-to-part gap {gap:.6f} over "
              f"{list(gap_frames)} (contact budget {budget_gap:g})")
    return WristContactResult(status, detail, dmax, dmin, gap, gap_frames,
                              int(len(hand_ids)), int(len(part_ids)),
                              float(budget_deg), float(budget_gap), slots)


def _hand_vertex_ids(mesh, remaps, hand_slots) -> np.ndarray:
    """Vertices whose dominant global slot is one of the hand slots."""
    out = []
    for vi in range(len(mesh["verts"])):
        rm = remaps[vi]
        if rm is None:
            continue
        v = mesh["verts"][vi]
        ws = unpack_weights(v["weights"])
        best, bw = -1, -1
        for k in range(4):
            if ws[k] > bw:
                bw, best = ws[k], int(v["bones"][k])
        if best < 0 or best >= len(rm):
            continue
        if int(rm[best]) in hand_slots:
            out.append(vi)
    return np.array(sorted(out), dtype=np.int64)
