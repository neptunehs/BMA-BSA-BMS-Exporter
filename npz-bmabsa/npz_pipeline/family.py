#!/usr/bin/env python3
"""Read-only locomotion-family continuity check (M3 item 4).

The M3 checklist: *"Separate read-only locomotion checks from selected
normalization. Validate actual native root slots before adapting any fixed-slot
normalizer."*  This module therefore:

* never writes a file and never calls
  ``locomotion_normalize.normalize_family`` (that function rewrites inputs and
  assumes generator slots ``WALK_BONE=3`` / ``STRIDE_BONE=2`` / ``BONE1=1``);
* identifies the **actual** motion-carrying root slot of the supplied family by
  measuring local-translation activity and composing the engine child-first FK,
  then reports whether the generator's fixed slots apply to this native layout;
* returns measurements (boundary world displacement), never a normalizer result.

Normalization stays a separate, explicitly selected step operating on staged
outputs with a known slot contract ( §5 "Root/family contract").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "FAMILY_VERSION", "FAMILY_ORDER", "DEFAULT_STRIDE",
    "FamilyBoundary", "FamilyReport", "check_locomotion_family",
]

FAMILY_VERSION = "npz_pipeline.family/1"

FAMILY_ORDER = ("start", "move", "stop", "lturn", "rturn")

# Engine stride constant ( §4: straight boundaries
# compensate exactly +1.8).
DEFAULT_STRIDE = 1.8

# The generator contract assumes these fixed slots in the BSA layout.
GENERATOR_SLOTS = {"bone1_yaw": 1, "stride": 2, "walk": 3}


@dataclass(frozen=True)
class FamilyBoundary:
    """Measured world root displacement across one family boundary."""

    name: str
    prev_key: str
    next_key: str
    delta: Tuple[float, float, float]
    norm: float
    note: str

    def to_dict(self) -> dict:
        return {"name": self.name, "prev": self.prev_key, "next": self.next_key,
                "delta": [float(x) for x in self.delta], "norm": float(self.norm),
                "note": self.note}


@dataclass(frozen=True)
class FamilyReport:
    """Read-only family continuity result (measurements + explicit limits)."""

    version: str
    status: str
    detail: str
    files: Dict[str, dict] = field(default_factory=dict)
    boundaries: Tuple[FamilyBoundary, ...] = ()
    root_slot: Optional[int] = None
    root_slot_source: str = ""
    generator_slots_apply: Optional[bool] = None
    stride: float = DEFAULT_STRIDE
    limits: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "version": self.version, "status": self.status, "detail": self.detail,
            "files": self.files,
            "boundaries": [b.to_dict() for b in self.boundaries],
            "root_slot": self.root_slot, "root_slot_source": self.root_slot_source,
            "generator_slots_apply": self.generator_slots_apply,
            "stride": self.stride, "limits": list(self.limits),
        }


def _load(path: str):
    from bsa_io import read_bsa
    return read_bsa(path)


def _carrier_slots(frames: Sequence, bc: int) -> Tuple[int, ...]:
    """Slots whose own local translation changes across frames."""
    if not frames:
        return ()
    p = np.array([[fr[i][0] for i in range(bc)] for fr in frames], dtype=np.float64)
    local = np.abs(p - p[0]).max(axis=(0, 2))
    return tuple(int(i) for i in np.nonzero(local > 1e-6)[0])


def _world_root(binds, parents, frames):
    """World position of every slot per frame (independent engine child-first FK)."""
    from npz_pipeline.validate import compose_worlds, row_local_from_slot
    out = []
    for fr in frames:
        W = compose_worlds(parents, [row_local_from_slot(p, q) for (p, q) in fr])
        out.append(np.array([w[3, :3] for w in W]))
    return np.array(out)


def check_locomotion_family(paths_by_key: Dict[str, str], *,
                            rig=None,
                            root_slot: Optional[int] = None,
                            stride: float = DEFAULT_STRIDE,
                            tol: float = 1e-3) -> FamilyReport:
    """Read-only family continuity check over ``{key: bsa_path}``.

    ``rig`` (a ``NativeTargetRig`` or any object with ``binds``/``raw_parents``/
    ``n_bones``) is required before any root-slot claim is made; without it the
    report is ``not_run`` with that explicit reason.  ``root_slot`` may pin the
    slot explicitly; otherwise it is detected from the measured carriers and the
    engine FK.  Nothing is written and ``normalize_family`` is never called.
    """
    limits: List[str] = [
        "read-only: no file is written and locomotion_normalize.normalize_family "
        "is never called here",
        "turn-boundary continuity is REPORT-ONLY (it leaves the "
        "turn rule open); only straight boundaries are compared to +1.8",
    ]
    files: Dict[str, dict] = {}
    present: Dict[str, List] = {}
    for key in FAMILY_ORDER:
        path = paths_by_key.get(key)
        if not path:
            continue
        try:
            hdr, frames = _load(path)
        except Exception as exc:
            files[key] = {"path": path, "error": str(exc)}
            continue
        bc = int(hdr["bone_count"])
        files[key] = {"path": path, "frame_count": int(hdr["frame_count"]),
                      "bone_count": bc}
        present[key] = frames

    if "move" not in present:
        return FamilyReport(FAMILY_VERSION, "not_run",
                            "family has no 'move' member; nothing to anchor on",
                            files, (), root_slot, "absent", None, float(stride),
                            tuple(limits))

    bcs = {int(files[k]["bone_count"]) for k in present}
    if len(bcs) != 1:
        return FamilyReport(FAMILY_VERSION, "needs_review",
                            f"family members disagree on bone count: {sorted(bcs)}",
                            files, (), root_slot, "n/a", None, float(stride),
                            tuple(limits))
    bc = bcs.pop()

    if rig is not None and int(getattr(rig, "n_bones", bc)) != bc:
        return FamilyReport(FAMILY_VERSION, "needs_review",
                            f"family bc={bc} != target rig bone count "
                            f"{int(getattr(rig, 'n_bones', bc))}", files, (),
                            root_slot, "n/a", None, float(stride), tuple(limits))

    if root_slot is None and rig is None:
        return FamilyReport(
            FAMILY_VERSION, "not_run",
            "no rig and no explicit root_slot: cannot validate actual native root "
            "slots; refusing to guess", files, (), None, "absent", None,
            float(stride), tuple(limits))

    carriers = _carrier_slots(present["move"], bc)
    files["move"]["carrier_slots"] = list(carriers)

    binds = ([np.asarray(b, dtype=np.float64).reshape(4, 4) for b in rig.binds]
             if rig is not None else [np.eye(4)] * bc)
    parents = ([int(p) for p in rig.raw_parents] if rig is not None
               else [-1] + [0] * (bc - 1))

    if root_slot is None:
        # Detect: the carrier with the largest world-position range.
        best, best_range = None, -1.0
        for c in carriers:
            w = _world_root(binds, parents, present["move"])
            rng = float(np.linalg.norm(w[:, c].max(0) - w[:, c].min(0)))
            if rng > best_range:
                best, best_range = c, rng
        root_slot = best
        source = "detected (largest world range among local-translation carriers)"
    else:
        source = "explicit"
        if not 0 <= int(root_slot) < bc:
            return FamilyReport(FAMILY_VERSION, "needs_review",
                                f"explicit root_slot {root_slot} out of range [0,{bc})",
                                files, (), int(root_slot), source, None, float(stride),
                                tuple(limits))
    if root_slot is None:
        return FamilyReport(FAMILY_VERSION, "not_run",
                            "no local-translation carrier found; no root slot to "
                            "validate", files, (), None, source, None,
                            float(stride), tuple(limits))

    gen_apply = int(root_slot) in set(GENERATOR_SLOTS.values())
    if not gen_apply:
        limits.append(
            f"detected root slot {root_slot} is NOT one of the generator's fixed "
            f"slots {GENERATOR_SLOTS}; the fixed-slot normalizer must not be applied "
            "to this native layout")

    # Boundary world displacement using the actual root slot.
    boundaries: List[FamilyBoundary] = []
    pairs = [("start->move", "start", "move"), ("move->stop", "move", "stop")]
    for name, a, b in pairs:
        if a not in present or b not in present:
            continue
        wa = _world_root(binds, parents, present[a])
        wb = _world_root(binds, parents, present[b])
        delta = wb[0, int(root_slot)] - wa[-1, int(root_slot)]
        norm = float(np.linalg.norm(delta))
        ok = abs(norm - float(stride)) <= float(tol)
        boundaries.append(FamilyBoundary(
            name, a, b, tuple(float(x) for x in delta), norm,
            ("matches +%.4g stride" % stride) if ok else
            ("does not match +%.4g stride; needs review" % stride)))
    for name, key in (("move->lturn", "lturn"), ("move->rturn", "rturn")):
        if "move" not in present or key not in present:
            continue
        wm = _world_root(binds, parents, present["move"])
        wt = _world_root(binds, parents, present[key])
        delta = wt[0, int(root_slot)] - wm[-1, int(root_slot)]
        boundaries.append(FamilyBoundary(
            name, "move", key, tuple(float(x) for x in delta),
            float(np.linalg.norm(delta)),
            "turn boundary: reported only (rule open)"))

    straight = [b for b in boundaries if b.name in ("start->move", "move->stop")]
    if not straight:
        status, detail = "not_run", ("no straight boundary pair present (need "
                                     "start/move/stop); report-only")
    elif all(abs(b.norm - float(stride)) <= float(tol) for b in straight):
        status = "passed"
        detail = "straight boundaries match +%.4g stride" % stride
    else:
        status = "needs_review"
        bad = ", ".join(f"{b.name}={b.norm:.4f}" for b in straight
                        if abs(b.norm - float(stride)) > float(tol))
        detail = f"straight boundary discontinuity: {bad}"

    return FamilyReport(FAMILY_VERSION, status, detail, files,
                        tuple(boundaries), int(root_slot), source, gen_apply,
                        float(stride), tuple(limits))
