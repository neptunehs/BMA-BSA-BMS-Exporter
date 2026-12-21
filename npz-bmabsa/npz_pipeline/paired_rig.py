#!/usr/bin/env python3
"""D1 size policy and the paired BMA+BSA rest contract (M1).

Implements the reviewed decision D1 ( "Resolved planning decision",
 §5): the target rest/size and the **motion displacement scale** are
distinct decisions, and source-size matching is satisfied by a **newly emitted
paired BMA + BSA that share one transform**, never by changing only the BSA
target-rest positions and never by overwriting the original target BMA.

Why a paired BMA is required
----------------------------
The BSA channel set is one unit quaternion + one position per slot
("每帧骨骼槽"); it cannot express a rest **scale**.  The rest
lives in the BMA's stored bind (``inv(bind)``, E3) and in the mesh/bone pivots.
A rest scale therefore exists only if the BMA carries it too.  That is exactly
the audited sandgolem failure: an unchanged BMA paired with a rest at
``0.75 / 1.5695976426443095 ~= 0.47783`` (the format notes).

Shared transform
----------------
The paired transform is a **uniform scale of the rest pivots** (bone world
positions, bind translation and vertices), rotations unchanged.  This is the
same operation already implemented and documented by the internal tool
``tools/bma_scale/bma_scale_model.py`` (``scale_skeleton`` + ``scale_vertices``
+ BSA translation channels x factor); this module reuses that implementation by
path rather than duplicating or re-deriving it.  The paired BSA is *not*
produced by scaling an existing BSA in the retarget flow -- it is generated
against the scaled rest, so the retarget output naturally shares the transform.

Motion scale stays separate
---------------------------
``motion_scale`` is an independent root-displacement factor.  It never changes
``rest_world``.  ``plan_paired_rig`` refuses source-size matching without an
explicit ``rest_scale`` (so a root-height heuristic fallback can never silently
rescale the rest).

Evidence: the engine-contract research notes
(E1/E3/E4), the sandgolem head audit and the
current-state freeze notes; owning format notes.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .native_target import (
    NativeTargetRig,
    engine_rest_matrices,
    load_native_bma_target,
)

__all__ = [
    "SIZE_POLICY_PRESERVE",
    "SIZE_POLICY_MATCH_SOURCE",
    "SIZE_POLICIES",
    "PairedRigError",
    "PairedRigPlan",
    "plan_paired_rig",
    "scaled_rest_world",
    "emit_paired_bma",
    "estimate_rest_scale",
    "validate_rest_pair",
]

SIZE_POLICY_PRESERVE = "preserve"
SIZE_POLICY_MATCH_SOURCE = "match_source"
SIZE_POLICIES = (SIZE_POLICY_PRESERVE, SIZE_POLICY_MATCH_SOURCE)

PAIRED_RIG_VERSION = "npz_pipeline.paired_rig/1"

# A consistently scaled but differently-scaled pair is rejected when the median
# constant non-root ratio drifts more than this from the declared rest scale
# (budgets.SCALE_CONSISTENT_REL_TOL is the same order).
SCALE_REL_TOL = 0.05

# A "globally consistent" rest ratio: the spread of per-bone ratios must be tiny,
# otherwise the mismatch is not a uniform rest scale and needs its own diagnosis.
SCALE_SPREAD_TOL = 1e-3

# The corrected translation operator ( "M2 后续修正（2026-09-20）")
# writes the SOURCE clip's local translation, and an original BSA's rest
# convention may place a bone's rest height on a different slot than the BMA bind
# (hercules idle: slot 3 local 0.80786 / slot 4 local 0 vs the BMA bind opposite).
# Those slots are not a size mismatch, so a bounded minority of constant-slot
# ratios may deviate from the median before the uniformity check fails.  The
# median gate still rejects a uniform size mismatch.
REST_RATIO_OUTLIER_REL = 0.25
REST_RATIO_MAX_OUTLIER_FRAC = 0.10

_MIN_RATIO_SAMPLES = 5

def _resolve_bma_scale_tool() -> str:
    """Locate the internal uniform BMA scaler (self-contained public variant).

    Standalone public toolset: the scaler is shipped next to this package as
    ``<toolset>/bma_scale_model.py``.  Development tree: it lives at
    ``<repo>/tools/bma_scale/bma_scale_model.py``.  This path resolution is the
    only difference between the public copy of this module and the development
    source (recorded in ``PUBLIC_RUNTIME_MANIFEST.json``).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    local = os.path.join(os.path.dirname(here), "bma_scale_model.py")
    if os.path.isfile(local):
        return local
    return os.path.join(os.path.dirname(os.path.dirname(here)),
                        "tools", "bma_scale", "bma_scale_model.py")


_BMA_SCALE_TOOL = _resolve_bma_scale_tool()


class PairedRigError(ValueError):
    """The requested size/pairing policy is invalid or unverifiable."""


@dataclass(frozen=True)
class PairedRigPlan:
    """One reviewed pairing decision: a native rest + (optional) new BMA."""

    version: str
    policy: str
    rest_scale: float
    motion_scale: float
    native_path: Optional[str]
    new_bma_path: Optional[str]
    requires_new_bma: bool
    n_bones: int
    output_prefix: int
    rest_world: np.ndarray
    rest_local_rot: np.ndarray
    rest_local_pos: np.ndarray

    def to_retarget_target(self) -> dict:
        return {
            "names": None,  # filled by the caller from the native rig
            "rest_world": self.rest_world,
            "rest_local_rot": self.rest_local_rot,
            "rest_local_pos": self.rest_local_pos,
            "output_prefix": self.output_prefix,
        }


def scaled_rest_world(rig: NativeTargetRig, factor: float) -> np.ndarray:
    """Uniformly scale the rest pivots; rotations are untouched (see module doc)."""
    f = float(factor)
    if not np.isfinite(f) or f <= 0.0:
        raise PairedRigError(
            f"rest scale must be positive and finite, got {factor!r}")
    rest = rig.rest_world.copy()
    rest[:, 3, :3] *= f
    return rest


def plan_paired_rig(rig: NativeTargetRig, policy: str, *,
                    rest_scale: Optional[float] = None,
                    motion_scale: float = 1.0,
                    new_bma_path: Optional[str] = None) -> PairedRigPlan:
    """Resolve a size policy into an explicit, non-silent paired contract.

    ``preserve`` keeps the native rest byte-exact and never emits a BMA.
    ``match_source`` requires an explicit positive ``rest_scale`` and a distinct
    ``new_bma_path``; the original target BMA is never overwritten.
    """
    if policy not in SIZE_POLICIES:
        raise PairedRigError(
            f"unknown size policy {policy!r}; expected one of {SIZE_POLICIES}")

    ms = float(motion_scale)
    if not np.isfinite(ms) or ms <= 0.0:
        raise PairedRigError(
            f"motion_scale must be positive and finite, got {motion_scale!r}")

    if policy == SIZE_POLICY_PRESERVE:
        if rest_scale is not None and abs(float(rest_scale) - 1.0) > 1e-9:
            raise PairedRigError(
                "preserve policy must keep the exact native rest; "
                f"got rest_scale={rest_scale!r}")
        if new_bma_path is not None:
            raise PairedRigError(
                "preserve policy keeps the original BMA; a new BMA path was given")
        rs = 1.0
        requires_new = False
        resolved_new = None
        rest_world = rig.rest_world.copy()
    else:  # SIZE_POLICY_MATCH_SOURCE
        if rest_scale is None:
            raise PairedRigError(
                "source-size matching requires an explicit rest_scale; refusing "
                "to derive it from a root-height heuristic or a silent fallback")
        rs = float(rest_scale)
        if not np.isfinite(rs) or rs <= 0.0:
            raise PairedRigError(
                f"rest_scale must be positive and finite, got {rest_scale!r}")
        if new_bma_path is None:
            raise PairedRigError(
                "source-size matching must name a new BMA output path so the "
                "paired BMA and BSA share one transform")
        resolved_new = os.path.abspath(new_bma_path)
        if rig.path is not None and os.path.abspath(rig.path) == resolved_new:
            raise PairedRigError(
                "refusing to overwrite the original target BMA; choose a new path")
        requires_new = True
        rest_world = scaled_rest_world(rig, rs)

    lrot, lpos = engine_rest_matrices(rest_world, rig.raw_parents)
    return PairedRigPlan(
        version=PAIRED_RIG_VERSION,
        policy=policy,
        rest_scale=rs,
        motion_scale=ms,
        native_path=rig.path,
        new_bma_path=resolved_new,
        requires_new_bma=requires_new,
        n_bones=rig.n_bones,
        output_prefix=rig.output_prefix,
        rest_world=rest_world,
        rest_local_rot=lrot,
        rest_local_pos=lpos,
    )


def _load_bma_scale_tool():
    """Import the internal uniform-BMA scaler by path (no duplication)."""
    if not os.path.isfile(_BMA_SCALE_TOOL):
        raise PairedRigError(
            "paired BMA emission requires the internal tool "
            f"'{_BMA_SCALE_TOOL}', which is missing")
    spec = importlib.util.spec_from_file_location(
        "_npz_pipeline_bma_scale_tool", _BMA_SCALE_TOOL)
    if spec is None or spec.loader is None:
        raise PairedRigError(f"cannot load BMA scale tool: {_BMA_SCALE_TOOL}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def emit_paired_bma(plan: PairedRigPlan, out_path: Optional[str] = None
                    ) -> NativeTargetRig:
    """Emit the new BMA for a ``match_source`` plan and read it back.

    The original target BMA is never opened for writing.  The returned rig is
    loaded from the emitted file, so callers consume the exact generated BMA
    (M1: "verify readback against that exact generated BMA").
    """
    if not plan.requires_new_bma:
        raise PairedRigError(
            f"policy '{plan.policy}' does not emit a new BMA")
    if plan.native_path is None:
        raise PairedRigError(
            "match-source plan has no source BMA path to scale; "
            "build the rig from an on-disk BMA before emitting")
    target = os.path.abspath(out_path or plan.new_bma_path or "")
    if not target:
        raise PairedRigError("no new BMA output path resolved")
    if plan.native_path is not None and os.path.abspath(plan.native_path) == target:
        raise PairedRigError("refusing to overwrite the original target BMA")
    if os.path.isdir(target):
        raise PairedRigError(f"new BMA path is a directory: {target}")

    tool = _load_bma_scale_tool()
    with open(plan.native_path, "rb") as fh:
        data = bytearray(fh.read())
    try:
        info = tool.parse_bma(bytes(data))
    except AssertionError as exc:
        raise PairedRigError(
            f"unsupported native BMA layout for uniform scaling: {exc}") from exc
    try:
        tool.scale_skeleton(data, info, plan.rest_scale)
        tool.scale_vertices(data, info, plan.rest_scale)
    except AssertionError as exc:
        raise PairedRigError(
            f"native BMA scale failed on an unsupported section: {exc}") from exc

    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "wb") as fh:
        fh.write(data)
    return load_native_bma_target(target)


def estimate_rest_scale(rig: NativeTargetRig, frames: Sequence,
                        exclude_slots: Sequence[int] = ()
                        ) -> Tuple[float, float, int]:
    """Median / spread of BSA-rest-local to BMA-rest-local ratio.

    ``frames`` is the ``read_bsa`` frame list (per frame, per slot
    ``(pos, quat)``).  Only **constant non-root** slots are used: the root is
    proxy-driven per frame, and slots with a zero rest local carry no ratio.
    Returns ``(median, spread, n_samples)``.

    A **minority** of constant slots may legitimately carry the source clip's
    local translation instead of the target rest (see
    "M2 后续修正（2026-09-20）"): the corrected operator transfers the source's
    translation channel, and an original BSA's rest convention can place a
    bone's rest height on a child slot (hercules idle: slot 3 local 0.80786 /
    slot 4 local 0, the BMA bind being the opposite).  Such slots are not a
    size mismatch, so the uniformity test is applied to the ratios within
    ``REST_RATIO_OUTLIER_REL`` of the median and fails only when more than
    ``REST_RATIO_MAX_OUTLIER_FRAC`` of the samples deviate.  The **median**
    still gates a uniform scale mismatch, so a differently-sized rest cannot
    pass.
    """
    if not frames:
        raise PairedRigError("no animation frames supplied for pairing validation")
    fc = len(frames)
    f_mid = frames[fc // 2]
    f0 = frames[0]
    bpos = rig.rest_lpos
    ratios: List[float] = []
    excl = {int(s) for s in exclude_slots}
    for i in range(rig.n_bones):
        if i in excl:
            continue
        bmag = float(np.linalg.norm(bpos[i]))
        if bmag <= 1e-3:
            continue
        p0 = np.asarray(f0[i][0], dtype=np.float64)
        pm = np.asarray(f_mid[i][0], dtype=np.float64)
        if float(np.linalg.norm(p0 - pm)) > 1e-6:
            continue
        ratios.append(float(np.linalg.norm(p0)) / bmag)
    if len(ratios) < _MIN_RATIO_SAMPLES:
        raise PairedRigError(
            f"only {len(ratios)} constant non-root rest locals; need >= "
            f"{_MIN_RATIO_SAMPLES} to validate a pairing")
    arr = np.asarray(ratios)
    median = float(np.median(arr))
    if not np.isfinite(median) or median <= 0.0:
        raise PairedRigError(
            f"degenerate rest ratio median {median!r}; not a usable pairing")
    dev = np.abs(arr / median - 1.0)
    inliers = arr[dev <= REST_RATIO_OUTLIER_REL]
    outlier_frac = 1.0 - (len(inliers) / len(arr))
    if outlier_frac > REST_RATIO_MAX_OUTLIER_FRAC:
        raise PairedRigError(
            f"rest ratio is not globally consistent ({outlier_frac:.0%} of "
            f"{len(arr)} constant slots deviate by more than "
            f"{REST_RATIO_OUTLIER_REL:g} from the median {median:.5f}); this is "
            "not a uniform rest scale")
    return median, float(inliers.max() - inliers.min()), len(arr)


def validate_rest_pair(rig: NativeTargetRig, frames: Sequence,
                       rest_scale: float = 1.0, *,
                       rel_tol: float = SCALE_REL_TOL,
                       spread_tol: float = SCALE_SPREAD_TOL,
                       exclude_slots: Sequence[int] = ()) -> float:
    """Reject a BSA rest that is not the supplied BMA's own rest.

    ``rest_scale`` is the **expected ratio of the BSA rest to the supplied
    rig's rest** (default 1.0: a correctly paired output was generated against
    the very rig it is paired with).  Passing an unchanged native rig together
    with a BSA built for a differently scaled rest therefore fails at the
    default; supplying the measured mismatch ratio explicitly is an allowed
    *diagnostic*, never a silent acceptance.

    Returns the measured median ratio on success; raises
    :class:`PairedRigError` when the ratio disagrees or is not globally
    consistent.
    """
    rs = float(rest_scale)
    if not np.isfinite(rs) or rs <= 0.0:
        raise PairedRigError(f"rest_scale must be positive and finite, got {rest_scale!r}")
    median, spread, n = estimate_rest_scale(rig, frames, exclude_slots)
    if spread > spread_tol:
        raise PairedRigError(
            f"rest ratio is not globally consistent (spread={spread:.3g} > "
            f"{spread_tol:g}, n={n}); this is not a uniform rest scale")
    if abs(median / rs - 1.0) > rel_tol:
        raise PairedRigError(
            f"BSA rest scale {median:.5f} does not match the declared rest scale "
            f"{rs:.5f} (n={n}); an unchanged BMA must not be paired with a "
            "differently scaled rest")
    return median
