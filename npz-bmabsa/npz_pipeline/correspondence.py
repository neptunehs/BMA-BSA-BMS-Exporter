#!/usr/bin/env python3
"""Indexed correspondence and motion-contract model for the NPZ port (M2).

Replaces the silent name-only fallback of ``npz_to_bsa._build_pairs``.  Bone
identity is **input fingerprint + original index**; a name is only a display and
search attribute (``the engine Skeleton2 reader`` lowercases names and the writer truncates them
to 31 bytes, so distinct slots can share one label -- E5).

Contract
--------

* Explicit user overrides resolve to **indices** and **fail loudly** on missing,
  ambiguous or conflicting targets; they never fall through to automatic
  matching.
* Automatic resolution records a :class:`MappingDecision` for every attempt, in
  this order: ``exact`` -> ``canonical`` -> ``family_side_topology`` ->
  ``weighted_region_geometry`` -> ``joint_assignment`` -> ``unresolved``.
* Target slots that carry positive vertex influence but are not resolved
  (including role-conflicted ones) are reported as ``required_regions``; their
  unresolved ancestors are reported as ``required_ancestors``.
* A target slot whose **measured weighted region** contradicts its own skeleton
  (its pivot does not lie in the region it drives, while another bone's pivot
  does) is a :class:`RoleConflict`.  This is geometry/weight evidence, not a
  name judgment; it is exactly the ``sandgolem`` case
  (the format notes).  A role conflict marks the run
  ``needs_review`` and is never reported as a validated success.

Motion contract
---------------

``detect_motion_carriers`` separates the **dynamic** translation carriers (a
bone whose own local translation changes across frames) from the **semantic
pelvis**; ``select_motion_contract`` picks which source bone's world trajectory
drives the single target root slot, so inherited movement is applied once.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from bone_name_convert import to_canonical_name

__all__ = [
    "CORRESPONDENCE_VERSION",
    "STAGE_OVERRIDE",
    "STAGE_EXACT",
    "STAGE_CANONICAL",
    "STAGE_FAMILY",
    "STAGE_GEOMETRY",
    "STAGE_JOINT",
    "STAGE_UNRESOLVED",
    "DISPOSITION_RESOLVED",
    "DISPOSITION_PROVISIONAL",
    "DISPOSITION_CONFLICT",
    "DISPOSITION_UNRESOLVED",
    "CorrespondenceError",
    "BoneRole",
    "WeightedRegion",
    "MappingDecision",
    "RoleConflict",
    "MappingResult",
    "MotionContract",
    "classify_name",
    "measure_weighted_regions",
    "parse_legacy_name_map",
    "resolve_overrides",
    "resolve_mapping",
    "refresh_region_evidence",
    "detect_motion_carriers",
    "select_motion_contract",
    "is_ancestor_or_self",
]

CORRESPONDENCE_VERSION = "npz_pipeline.correspondence/2"

STAGE_OVERRIDE = "explicit_override"
STAGE_EXACT = "exact"
STAGE_CANONICAL = "canonical"
STAGE_FAMILY = "family_side_topology"
STAGE_GEOMETRY = "weighted_region_geometry"
STAGE_JOINT = "joint_assignment"
STAGE_UNRESOLVED = "unresolved"

STAGE_ORDER = (STAGE_OVERRIDE, STAGE_EXACT, STAGE_CANONICAL, STAGE_FAMILY,
               STAGE_GEOMETRY, STAGE_JOINT, STAGE_UNRESOLVED)

DISPOSITION_RESOLVED = "resolved"
DISPOSITION_PROVISIONAL = "provisional"
DISPOSITION_CONFLICT = "conflict"
DISPOSITION_UNRESOLVED = "unresolved"

_INDEX_PREFIX = "#"

# A geometry candidate must beat the runner-up by this relative margin before it
# is accepted; otherwise the decision stays unresolved instead of guessing.
_GEOMETRY_MARGIN = 0.25


class CorrespondenceError(ValueError):
    """The mapping request cannot be satisfied as stated (never silently relaxed)."""


# --- name classification ----------------------------------------------------

@dataclass(frozen=True)
class BoneRole:
    """Side / family classification of a name (display/search evidence only)."""

    side: str          # "l" | "r" | "c"
    family: str        # see _FAMILY_TOKENS
    core: str


# Order matters: the first matching token wins, so "forearm" precedes "arm",
# "finger/thumb/digit" precedes "hand", "toe" precedes "foot".
_FAMILY_TOKENS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("forearm", ("forearm", "lowerarm", "lower arm", "lower_arm")),
    ("upperarm", ("upperarm", "upper arm", "upper_arm", "arm")),
    ("finger", ("finger", "thumb", "digit")),
    ("hand", ("hand", "palm", "wrist")),
    ("clavicle", ("clavicle", "shoulder", "collarbone")),
    ("neck", ("neck",)),
    ("head", ("head",)),
    ("thigh", ("thigh", "upleg", "upperleg")),
    ("calf", ("calf", "shin", "lowerleg", "lower_leg")),
    ("toe", ("toe",)),
    ("foot", ("foot", "ankle")),
    ("tail", ("tail",)),
    ("ear", ("ear",)),
    ("spine", ("spine",)),
    ("ribcage", ("ribcage", "rib cage", "torso", "chest")),
    ("hips", ("pelvis", "hips", "hip")),
    ("prop", ("box", "bow", "arrow", "quiver", "sword", "shield", "prop")),
    ("root", ("rootdummy", "root", "scene", "dummy", "bone01")),
)

_NAME_PREFIXES = ("mixamorig:", "bipman01 ", "bipfront ", "bip001 ", "bip01 ",
                  "bip02 ", "sandgolemcat", "sandgolem", "b-")

_ROOT_ONLY_RE = re.compile(r"^bip\w*\d{2,3}$", re.IGNORECASE)
_SIDE_TOKEN_RE = re.compile(r"(?:^|[\s_-])(left|l|right|r)(?=[\s_-]|$)")

# Automatic family/side matching is only meaningful for anatomical families with
# a left/right or chain identity.  Props (`box04`...), roots (`scene root` /
# `rootdummy` / `dummy01`) and unclassified names must match by name/canonical
# form or an explicit override: lumping every `box*` into one family would make
# unrelated slots look ambiguous.
_ANATOMICAL_FAMILIES = frozenset((
    "hips", "spine", "neck", "head", "clavicle", "upperarm", "forearm", "hand",
    "finger", "thigh", "calf", "foot", "toe", "tail", "ear", "ribcage",
))


def _family_match(core: str) -> Tuple[str, int]:
    for family, tokens in _FAMILY_TOKENS:
        for tok in tokens:
            k = core.find(tok)
            if k >= 0:
                return family, k
    return "other", -1


def classify_name(name: str) -> BoneRole:
    """Classify a bone name into (side, family, core) using names/aliases only.

    Side is taken from an explicit ``left``/``right``/``l``/``r`` marker, and
    otherwise from a single-character marker immediately preceding the family
    token (needed for concatenated names such as ``sandgolemcatrupperarm``).
    """
    raw = str(name)
    if _ROOT_ONLY_RE.match(raw.strip()):
        return BoneRole(side="c", family="root", core=raw.strip().lower())
    canon = to_canonical_name(raw)
    core = canon.lower()
    for pre in _NAME_PREFIXES:
        if core.startswith(pre):
            core = core[len(pre):]
            break

    side = "c"
    if "left" in core:
        side = "l"
    elif "right" in core:
        side = "r"
    m = _SIDE_TOKEN_RE.search(core)
    if m is not None:
        side = "l" if m.group(1)[0] == "l" else "r"

    if _ROOT_ONLY_RE.match(raw.strip()):
        return BoneRole(side="c", family="root", core=raw.strip().lower())
    family, k = _family_match(core)
    if side == "c" and k > 0 and core[k - 1] in ("l", "r"):
        prev = core[k - 2] if k >= 2 else ""
        if prev == "" or not prev.isalpha():
            side = core[k - 1]
    return BoneRole(side=side, family=family, core=core)


# --- weighted regions ------------------------------------------------------

@dataclass(frozen=True)
class WeightedRegion:
    """Measured vertex region bound to one global bone slot (engine space)."""

    bone_index: int
    verts_total: int
    verts_dominant: int
    centroid: Tuple[float, float, float]
    bbox_min: Tuple[float, float, float]
    bbox_max: Tuple[float, float, float]
    pivot: Tuple[float, float, float]

    def contains(self, point, eps: float = 0.0) -> bool:
        p = np.asarray(point, dtype=np.float64).reshape(3)
        lo = np.asarray(self.bbox_min, dtype=np.float64) - eps
        hi = np.asarray(self.bbox_max, dtype=np.float64) + eps
        return bool(np.all(p >= lo) and np.all(p <= hi))

    @property
    def diagonal(self) -> float:
        lo = np.asarray(self.bbox_min, dtype=np.float64)
        hi = np.asarray(self.bbox_max, dtype=np.float64)
        return float(np.linalg.norm(hi - lo))


def _weights_of(packed) -> List[int]:
    w = int(packed)
    return [(w >> (8 * k)) & 0xFF for k in range(4)]


def measure_weighted_regions(mesh: Mapping) -> Dict[int, WeightedRegion]:
    """Per-global-slot weighted region from a reader mesh (``bms_reader`` shape).

    Uses each group's ``bone_remap`` (slot -> global) and the packed 4 x u8
    weights; the pivot is the inferred engine rest pivot ``inv(bind)[3, :3]``
    (E3).  Vertices are attributed to every slot with positive weight and
    "dominant" tracks the largest weight, so overlaps stay visible.
    """
    verts = mesh["verts"]
    n = len(verts)
    groups = mesh["groups"]
    skeleton = mesh["skeleton"]
    indices = mesh["indices"]
    infl: Dict[int, set] = {}
    dominant_of_vert: Dict[int, int] = {}
    for g in groups:
        remap = g[6]
        start, count = int(g[2]), int(g[3])
        for j in range(start, min(start + count, len(indices))):
            vi = int(indices[j])
            if not 0 <= vi < n:
                continue
            v = verts[vi]
            ws = _weights_of(v["weights"])
            best, bw = -1, -1
            for k in range(4):
                if ws[k] <= 0:
                    continue
                slot = int(v["bones"][k])
                gidx = int(remap[slot]) if 0 <= slot < len(remap) else slot
                infl.setdefault(gidx, set()).add(vi)
                if ws[k] > bw:
                    bw, best = ws[k], gidx
            if best >= 0:
                dominant_of_vert[vi] = best

    pos = np.array([v["pos"] for v in verts], dtype=np.float64) if n else np.zeros((0, 3))
    dom_count: Dict[int, int] = {}
    for gidx in dominant_of_vert.values():
        dom_count[gidx] = dom_count.get(gidx, 0) + 1

    out: Dict[int, WeightedRegion] = {}
    for gidx, vset in infl.items():
        if not vset:
            continue
        vi = np.array(sorted(vset), dtype=np.int64)
        pts = pos[vi]
        bind = np.array(skeleton[gidx][7], dtype=np.float64).reshape(4, 4)
        pivot = np.linalg.inv(bind)[3, :3]
        out[gidx] = WeightedRegion(
            bone_index=int(gidx), verts_total=int(len(vi)),
            verts_dominant=int(dom_count.get(gidx, 0)),
            centroid=tuple(float(x) for x in pts.mean(axis=0)),
            bbox_min=tuple(float(x) for x in pts.min(axis=0)),
            bbox_max=tuple(float(x) for x in pts.max(axis=0)),
            pivot=tuple(float(x) for x in pivot))
    return out


# --- decisions --------------------------------------------------------------

@dataclass(frozen=True)
class MappingDecision:
    """One recorded correspondence decision (resolved or not)."""

    source_index: int
    source_name: str
    target_index: Optional[int]
    target_name: Optional[str]
    stage: str
    evidence: str
    confidence: float
    disposition: str
    conflict: Optional[str] = None


@dataclass(frozen=True)
class RoleConflict:
    """A target slot's measured region contradicts its own skeleton position."""

    target_index: int
    target_name: str
    message: str
    foreign_pivots: Tuple[int, ...]
    measured: str


@dataclass
class MappingResult:
    """Outcome of :func:`resolve_mapping` (all decisions preserved)."""

    version: str = CORRESPONDENCE_VERSION
    pairs: Dict[int, int] = field(default_factory=dict)
    decisions: List[MappingDecision] = field(default_factory=list)
    unresolved_source: List[MappingDecision] = field(default_factory=list)
    unclaimed_targets: List[int] = field(default_factory=list)
    required_regions: List[int] = field(default_factory=list)
    required_ancestors: List[int] = field(default_factory=list)
    role_conflicts: List[RoleConflict] = field(default_factory=list)
    stage_counts: Dict[str, int] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """``passed`` only when nothing needs review.

        ``needs_review`` when a decision is provisional (ambiguous candidate) or
        conflicted (weighted-region role conflict), or when a weighted target
        region has no resolved decision.  A source bone with **no candidate at
        all** is informational: dropping source-only bones (tails, extra
        fingers) is the documented behaviour, not a failure.
        """
        if self.role_conflicts or self.required_regions:
            return "needs_review"
        for d in self.decisions:
            if d.disposition in (DISPOSITION_PROVISIONAL, DISPOSITION_CONFLICT):
                return "needs_review"
        return "passed"

    def provisional_decisions(self) -> List[MappingDecision]:
        return [d for d in self.decisions
                if d.disposition == DISPOSITION_PROVISIONAL]

    def decisions_at(self, stage: str) -> List[MappingDecision]:
        return [d for d in self.decisions if d.stage == stage]

    def diagnostic_lines(self) -> List[str]:
        out = [f"correspondence {self.version}: status={self.status}"]
        for stage in STAGE_ORDER:
            got = self.decisions_at(stage)
            if got:
                out.append(f"  {stage}: {len(got)} decision(s)")
        prov = self.provisional_decisions()
        if prov:
            out.append(f"  ambiguous (provisional, not claimed): {len(prov)}")
            for d in prov[:4]:
                out.append(f"    [source {d.source_index} '{d.source_name}'] {d.evidence}")
        if self.role_conflicts:
            out.append(f"  role conflicts: {len(self.role_conflicts)}")
            for rc in self.role_conflicts:
                out.append(f"    [slot {rc.target_index} '{rc.target_name}'] {rc.message}")
        if self.required_regions:
            out.append(f"  required (unresolved) weighted regions: {self.required_regions}")
        if self.required_ancestors:
            out.append(f"  required unresolved ancestors: {self.required_ancestors}")
        if self.unresolved_source:
            names = ", ".join(d.source_name for d in self.unresolved_source[:8])
            out.append(f"  source bones with no candidate (dropped by design): "
                       f"{len(self.unresolved_source)} ({names})")
        return out


# --- explicit overrides (indexed, fail-loud) --------------------------------

def _as_index(key, by_name: Dict[str, List[int]], limit: int, what: str) -> int:
    if isinstance(key, bool):
        raise CorrespondenceError(f"{what} key must be a name or index, got bool")
    if isinstance(key, int):
        if not 0 <= key < limit:
            raise CorrespondenceError(f"{what} index {key} out of range [0, {limit})")
        return int(key)
    text = str(key).strip()
    if text.startswith(_INDEX_PREFIX):
        digits = text[len(_INDEX_PREFIX):]
        if not digits.isdigit():
            raise CorrespondenceError(
                f"{what} key '{key}': '{_INDEX_PREFIX}' must be followed by an index")
        idx = int(digits)
        if not 0 <= idx < limit:
            raise CorrespondenceError(
                f"{what} index {idx} out of range [0, {limit})")
        return idx
    hits = by_name.get(text.lower())
    if not hits:
        raise CorrespondenceError(f"{what} name '{key}' not found")
    if len(hits) > 1:
        raise CorrespondenceError(
            f"{what} name '{key}' is ambiguous ({len(hits)} slots: {hits}); "
            f"use '{_INDEX_PREFIX}<index>'")
    return int(hits[0])


def parse_legacy_name_map(data) -> Dict[str, str]:
    """Accept the historical ``--mapping`` JSON (``{"bones": {...}}`` or flat).

    This is a *validating adapter*: the format is unchanged, but every entry must
    now resolve (see :func:`resolve_overrides`).  Previously a name that did not
    exist on the target was silently dropped.
    """
    if not isinstance(data, Mapping):
        raise CorrespondenceError(
            f"mapping JSON must be an object, got {type(data).__name__}")
    bones = data.get("bones", data)
    if bones is None:
        raise CorrespondenceError("mapping JSON has 'bones': null")
    if not isinstance(bones, Mapping):
        raise CorrespondenceError(
            f"mapping 'bones' must be an object, got {type(bones).__name__}")
    out: Dict[str, str] = {}
    for k, v in bones.items():
        if isinstance(v, (dict, list)):
            raise CorrespondenceError(
                f"mapping entry '{k}' must map to a name or index, got "
                f"{type(v).__name__}")
        out[str(k)] = v
    return out


def resolve_overrides(src_names: Sequence[str], tgt_names: Sequence[str],
                      overrides: Optional[Mapping] = None
                      ) -> List[Tuple[int, int, str]]:
    """Resolve explicit overrides to index pairs, failing loudly.

    Returns ``[(source_index, target_index, source_key)]``.  Raises
    :class:`CorrespondenceError` for a missing name, an ambiguous name, an
    out-of-range index, a duplicate source, or two overrides claiming the same
    target.  There is deliberately **no** fall-through to automatic matching.
    """
    if not overrides:
        return []
    src_by_name: Dict[str, List[int]] = {}
    for i, nm in enumerate(src_names):
        src_by_name.setdefault(str(nm).lower(), []).append(i)
    tgt_by_name: Dict[str, List[int]] = {}
    for j, nm in enumerate(tgt_names):
        tgt_by_name.setdefault(str(nm).lower(), []).append(j)

    out: List[Tuple[int, int, str]] = []
    seen_src: Dict[int, str] = {}
    seen_tgt: Dict[int, str] = {}
    for k, v in overrides.items():
        si = _as_index(k, src_by_name, len(src_names), "source")
        tj = _as_index(v, tgt_by_name, len(tgt_names), "target")
        if si in seen_src:
            raise CorrespondenceError(
                f"source '{src_names[si]}' (#{si}) is claimed twice in the mapping "
                f"('{seen_src[si]}' and '{k}')")
        if tj in seen_tgt:
            raise CorrespondenceError(
                f"target '{tgt_names[tj]}' (#{tj}) is claimed twice in the mapping "
                f"('{seen_tgt[tj]}' -> '{tgt_names[tj]}', and '{k}' -> '{v}')")
        seen_src[si] = str(k)
        seen_tgt[tj] = str(k)
        out.append((si, tj, str(k)))
    return out


# --- region/pivot evidence --------------------------------------------------

def _region_conflicts(regions: Mapping[int, WeightedRegion],
                      rest_wpos: np.ndarray, names: Sequence[str],
                      mapped_targets: Iterable[int]) -> List[RoleConflict]:
    n = len(names)
    out: List[RoleConflict] = []
    for t in sorted(set(int(x) for x in mapped_targets)):
        reg = regions.get(t)
        if reg is None or reg.verts_total <= 0:
            continue
        eps = max(reg.diagonal, 1e-6) * 1e-6
        if reg.contains(reg.pivot, eps):
            continue
        foreign = tuple(j for j in range(n)
                        if j != t and reg.contains(rest_wpos[j], eps))
        if not foreign:
            continue
        fnames = ", ".join(f"{j} '{names[j]}'" for j in foreign[:4])
        out.append(RoleConflict(
            target_index=int(t), target_name=str(names[t]),
            message=(f"slot {t} ('{names[t]}') drives a weighted region that does "
                     f"not contain its own pivot {np.round(reg.pivot, 3).tolist()} "
                     f"(region centroid {np.round(reg.centroid, 3).tolist()}), while "
                     f"the pivot(s) of {fnames} do lie inside it; the visible "
                     "region is bound to a bone whose pivot is elsewhere"),
            foreign_pivots=tuple(int(j) for j in foreign),
            measured=(f"region verts={reg.verts_total} centroid="
                      f"{np.round(reg.centroid, 4).tolist()} bbox="
                      f"{np.round(reg.bbox_min, 3).tolist()}.."
                      f"{np.round(reg.bbox_max, 3).tolist()} pivot="
                      f"{np.round(reg.pivot, 4).tolist()}")))
    return out


def _normalized(points: np.ndarray, origin: np.ndarray, span: float) -> np.ndarray:
    return (np.asarray(points, dtype=np.float64) - origin) / (span if span > 1e-9 else 1.0)


def _span_y(rest_wpos: np.ndarray) -> float:
    if len(rest_wpos) == 0:
        return 1.0
    y = np.asarray(rest_wpos, dtype=np.float64)[:, 1]
    return float(y.max() - y.min())


def _geometry_distance(src_pivot: np.ndarray, tgt_centroid: np.ndarray,
                       src_origin: np.ndarray, tgt_origin: np.ndarray,
                       src_span: float, tgt_span: float) -> float:
    a = _normalized(src_pivot, src_origin, src_span)
    b = _normalized(tgt_centroid, tgt_origin, tgt_span)
    return float(np.linalg.norm(a - b))


# --- the resolver -----------------------------------------------------------

def resolve_mapping(src: Mapping, tgt: Mapping,
                    overrides: Optional[Mapping] = None,
                    regions: Optional[Mapping[int, WeightedRegion]] = None,
                    ) -> MappingResult:
    """Resolve source -> target bone correspondence into an indexed decision set.

    ``src``/``tgt`` need ``names``; ``rest_pos`` / ``rest_wpos`` and ``parents``
    enable the geometry and ancestor passes.  ``regions`` (from
    :func:`measure_weighted_regions`) enables the weighted-region evidence and
    role-conflict detection; without it the function degrades to the name/family
    path and records that limitation in ``stage_counts``.
    """
    src_names = [str(x) for x in src["names"]]
    tgt_names = [str(x) for x in tgt["names"]]
    n_s, n_t = len(src_names), len(tgt_names)
    src_roles = [classify_name(n) for n in src_names]
    tgt_roles = [classify_name(n) for n in tgt_names]
    src_canon = [to_canonical_name(n).lower() for n in src_names]
    tgt_canon = [to_canonical_name(n).lower() for n in tgt_names]

    tgt_by_name: Dict[str, List[int]] = {}
    for j, nm in enumerate(tgt_names):
        tgt_by_name.setdefault(nm.lower(), []).append(j)
    tgt_by_canon: Dict[str, List[int]] = {}
    for j, c in enumerate(tgt_canon):
        tgt_by_canon.setdefault(c, []).append(j)

    res = MappingResult()
    used: Dict[int, int] = {}          # target -> source
    decided: Dict[int, MappingDecision] = {}

    def claim(i: int, j: int, stage: str, evidence: str, confidence: float,
              disposition: str = DISPOSITION_RESOLVED,
              conflict: Optional[str] = None) -> None:
        if j in used:
            raise CorrespondenceError(
                f"internal: target {j} already claimed by source {used[j]}")
        used[j] = i
        d = MappingDecision(source_index=i, source_name=src_names[i], target_index=j,
                            target_name=tgt_names[j], stage=stage, evidence=evidence,
                            confidence=float(confidence), disposition=disposition,
                            conflict=conflict)
        decided[i] = d
        res.decisions.append(d)
        res.pairs[i] = j
        res.stage_counts[stage] = res.stage_counts.get(stage, 0) + 1

    # 1. explicit overrides (indexed; already validated as index pairs)
    for si, tj, key in resolve_overrides(src_names, tgt_names, overrides):
        claim(si, tj, STAGE_OVERRIDE,
              f"explicit mapping entry '{key}' resolved to source #{si} -> target #{tj}",
              1.0)

    # 2. unambiguous exact name (case-insensitive)
    for i in range(n_s):
        if i in decided:
            continue
        cand = [j for j in tgt_by_name.get(src_names[i].lower(), []) if j not in used]
        if len(cand) == 1:
            claim(i, cand[0], STAGE_EXACT,
                  f"exact name match '{src_names[i]}' (case-insensitive)", 0.95)
        elif len(cand) > 1:
            res.decisions.append(MappingDecision(
                source_index=i, source_name=src_names[i], target_index=None,
                target_name=None, stage=STAGE_EXACT,
                evidence=(f"exact name '{src_names[i]}' is ambiguous: "
                          f"{[tgt_names[j] for j in cand]}"),
                confidence=0.0, disposition=DISPOSITION_PROVISIONAL))

    # 3. unambiguous canonical form
    for i in range(n_s):
        if i in decided:
            continue
        cand = [j for j in tgt_by_canon.get(src_canon[i], []) if j not in used]
        if len(cand) == 1:
            claim(i, cand[0], STAGE_CANONICAL,
                  f"canonical form '{to_canonical_name(src_names[i])}' matches "
                  f"'{tgt_names[cand[0]]}'", 0.9)
        elif len(cand) > 1:
            res.decisions.append(MappingDecision(
                source_index=i, source_name=src_names[i], target_index=None,
                target_name=None, stage=STAGE_CANONICAL,
                evidence=(f"canonical form '{to_canonical_name(src_names[i])}' is "
                          f"ambiguous: {[tgt_names[j] for j in cand]}"),
                confidence=0.0, disposition=DISPOSITION_PROVISIONAL))

    # 4. family + side (unique candidate; anatomical families only)
    for i in range(n_s):
        if i in decided:
            continue
        role = src_roles[i]
        if role.family not in _ANATOMICAL_FAMILIES:
            continue
        cand = [j for j in range(n_t) if j not in used
                and tgt_roles[j].family == role.family
                and tgt_roles[j].side == role.side]
        if len(cand) == 1:
            claim(i, cand[0], STAGE_FAMILY,
                  f"unique family/side candidate: ({role.family}, {role.side}) -> "
                  f"'{tgt_names[cand[0]]}'", 0.7)
        elif len(cand) > 1:
            res.decisions.append(MappingDecision(
                source_index=i, source_name=src_names[i], target_index=None,
                target_name=None, stage=STAGE_FAMILY,
                evidence=(f"family/side ({role.family}, {role.side}) is ambiguous: "
                          f"{[tgt_names[j] for j in cand]}"),
                confidence=0.0, disposition=DISPOSITION_PROVISIONAL))

    # 5. weighted-region geometry (requires measured target regions)
    if regions and n_s and n_t:
        src_rest = np.asarray(src.get("rest_pos"), dtype=np.float64) if src.get(
            "rest_pos") is not None else None
        tgt_rest = np.asarray(tgt.get("rest_wpos"), dtype=np.float64) if tgt.get(
            "rest_wpos") is not None else None
        if src_rest is not None and tgt_rest is not None:
            src_span, tgt_span = _span_y(src_rest), _span_y(tgt_rest)
            src_origin = src_rest[0] if len(src_rest) else np.zeros(3)
            tgt_origin = tgt_rest[0] if len(tgt_rest) else np.zeros(3)
            for i in range(n_s):
                if i in decided:
                    continue
                role = src_roles[i]
                if role.family not in _ANATOMICAL_FAMILIES:
                    continue
                cand = [j for j in range(n_t)
                        if j not in used and j in regions
                        and regions[j].verts_total > 0
                        and tgt_roles[j].family == role.family]
                if not cand:
                    continue
                scored = sorted(
                    ((_geometry_distance(src_rest[i], np.asarray(regions[j].centroid),
                                         src_origin, tgt_origin, src_span, tgt_span), j)
                     for j in cand), key=lambda t: (t[0], t[1]))
                if len(scored) > 1:
                    best, second = scored[0][0], scored[1][0]
                    if second <= 1e-9 or (best / second) > (1.0 - _GEOMETRY_MARGIN):
                        continue
                claim(i, scored[0][1], STAGE_GEOMETRY,
                      f"weighted-region geometry: source '{src_names[i]}' pivot is "
                      f"closest (normalized) to the region centroid of "
                      f"'{tgt_names[scored[0][1]]}'", 0.6)

    # 6. joint assignment (greedy, family-compatible, geometry-scored)
    remaining_src = [i for i in range(n_s) if i not in decided
                     and src_roles[i].family in _ANATOMICAL_FAMILIES]
    if remaining_src and regions:
        rest_s = np.asarray(src.get("rest_pos"), dtype=np.float64) if src.get(
            "rest_pos") is not None else None
        rest_t = np.asarray(tgt.get("rest_wpos"), dtype=np.float64) if tgt.get(
            "rest_wpos") is not None else None
        if rest_s is not None and rest_t is not None:
            s_span, t_span = _span_y(rest_s), _span_y(rest_t)
            s_org = rest_s[0] if len(rest_s) else np.zeros(3)
            t_org = rest_t[0] if len(rest_t) else np.zeros(3)
            order = sorted(remaining_src)
            for i in order:
                if i in decided:
                    continue
                role = src_roles[i]
                cand = [j for j in range(n_t) if j not in used
                        and tgt_roles[j].family == role.family
                        and tgt_roles[j].side == role.side]
                if len(cand) != 1:
                    continue
                j = cand[0]
                reg = regions.get(j)
                ev = (f"joint assignment by family/side after collisions "
                      f"({role.family}, {role.side}) -> '{tgt_names[j]}'")
                if reg is not None:
                    d = _geometry_distance(rest_s[i], np.asarray(reg.centroid),
                                           s_org, t_org, s_span, t_span)
                    ev += f"; normalized geometry distance {d:.4f}"
                claim(i, j, STAGE_JOINT, ev, 0.5)

    # 7. unresolved
    for i in range(n_s):
        if i in decided:
            continue
        d = MappingDecision(source_index=i, source_name=src_names[i], target_index=None,
                            target_name=None, stage=STAGE_UNRESOLVED,
                            evidence="no unambiguous candidate at any stage",
                            confidence=0.0, disposition=DISPOSITION_UNRESOLVED)
        decided[i] = d
        res.decisions.append(d)
        res.unresolved_source.append(d)
        res.stage_counts[STAGE_UNRESOLVED] = res.stage_counts.get(STAGE_UNRESOLVED, 0) + 1

    res.unclaimed_targets = [j for j in range(n_t) if j not in used]
    refresh_region_evidence(res, regions, tgt, res.pairs)
    return res


def refresh_region_evidence(result: MappingResult,
                            regions: Optional[Mapping[int, WeightedRegion]],
                            tgt: Mapping,
                            pairs: Mapping[int, int]) -> MappingResult:
    """Recompute role conflicts / required regions / ancestors for ``pairs``.

    Separated from :func:`resolve_mapping` so a caller that mutates the pair set
    afterwards (e.g. the chirality L/R swap) can re-derive the same evidence
    against the *final* mapping instead of reporting pre-swap conclusions.
    """
    result.pairs = dict(pairs)
    result.role_conflicts = []
    result.required_regions = []
    result.required_ancestors = []
    if not regions:
        return result
    tgt_names = [str(x) for x in tgt["names"]]
    rest_t = tgt.get("rest_wpos")
    if rest_t is None:
        return result

    src_of_target = {int(j): int(i) for i, j in result.pairs.items()}
    conflicts = _region_conflicts(regions, np.asarray(rest_t), tgt_names,
                                  result.pairs.values())
    conflicted = {rc.target_index for rc in conflicts}
    by_target = {d.target_index: k for k, d in enumerate(result.decisions)}

    for rc in conflicts:
        src_i = src_of_target.get(rc.target_index)
        if src_i is None:
            continue
        k = by_target.get(rc.target_index)
        if k is None:
            continue
        d = result.decisions[k]
        result.decisions[k] = MappingDecision(
            source_index=d.source_index, source_name=d.source_name,
            target_index=d.target_index, target_name=d.target_name, stage=d.stage,
            evidence=d.evidence + "; " + rc.measured, confidence=d.confidence,
            disposition=DISPOSITION_CONFLICT, conflict=rc.message)
    result.role_conflicts = conflicts

    # Required weighted regions: mapped-but-conflicted, and any weighted target
    # slot that no decision resolved at all.
    for j, reg in regions.items():
        if reg.verts_total <= 0:
            continue
        if j in conflicted:
            result.required_regions.append(int(j))
            continue
        src_i = src_of_target.get(int(j))
        if src_i is None:
            result.required_regions.append(int(j))
            continue
        k = by_target.get(int(j))
        if k is None or result.decisions[k].disposition != DISPOSITION_RESOLVED:
            result.required_regions.append(int(j))
    result.required_regions = sorted(set(result.required_regions))

    parents = tgt.get("parents")
    if parents is not None and result.required_regions:
        par = [int(x) for x in parents]
        need: set = set()
        for j in result.required_regions:
            cur = par[j] if 0 <= j < len(par) else -1
            guard = set()
            while cur >= 0 and cur not in guard:
                guard.add(cur)
                if cur not in src_of_target:
                    need.add(cur)
                cur = par[cur] if cur < len(par) else -1
        result.required_ancestors = sorted(need)
    return result


# --- motion contract --------------------------------------------------------

@dataclass(frozen=True)
class MotionContract:
    """Which source trajectory drives the single target root slot."""

    semantic_pelvis: Optional[int]
    carriers: Tuple[int, ...]
    inherited_only: Tuple[int, ...]
    root_source_index: Optional[int]
    target_root_index: Optional[int]
    applied_once: bool
    detail: str


def detect_motion_carriers(positions: Optional[np.ndarray],
                           tol: float = 1e-6) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    """Split dynamic translation carriers from purely inherited motion.

    ``positions`` is the RAW ``(F, B, 3)`` local translation block.  A bone is a
    **carrier** when its own local translation changes across frames (its
    movement is authored, not inherited); bones whose world motion comes only
    from an ancestor are **inherited**.  This is deliberately separate from the
    semantic pelvis, which is a name/role notion.
    """
    if positions is None:
        return (), ()
    p = np.asarray(positions, dtype=np.float64)
    if p.ndim != 3 or p.shape[0] == 0:
        return (), ()
    local = np.abs(p - p[0]).max(axis=(0, 2))
    carriers = tuple(int(i) for i in np.nonzero(local > tol)[0])
    inherited = tuple(int(i) for i in np.nonzero(local <= tol)[0])
    return carriers, inherited


def is_ancestor_or_self(parents: Sequence[int], anc: int, node: int) -> bool:
    cur = int(node)
    guard = set()
    while cur >= 0 and cur not in guard:
        if cur == int(anc):
            return True
        guard.add(cur)
        cur = int(parents[cur]) if cur < len(parents) else -1
    return False


def select_motion_contract(src: Mapping, tgt: Mapping, pairs: Mapping[int, int],
                           positions: Optional[np.ndarray] = None) -> MotionContract:
    """Choose the source bone whose world trajectory drives the target root.

    The semantic pelvis (canonical hips / a ``pelvis|hips`` name) is resolved
    separately from the dynamic carriers.  The chosen root is the **topmost
    carrier on or above the semantic pelvis** when that bone is mapped, else the
    pelvis itself.  Only one target slot then receives per-frame translation
    (``applied_once``); descendants inherit it through the child-first FK and
    must not apply it again.
    """
    src_names = [str(x) for x in src["names"]]
    src_parents = [int(x) for x in src.get("parents", range(len(src_names)))]
    tgt_names = [str(x) for x in tgt["names"]]

    semantic = None
    for i, nm in enumerate(src_names):
        role = classify_name(nm)
        if to_canonical_name(nm).lower() == "mixamorig:hips" or role.family == "hips":
            semantic = i
            break

    carriers, inherited = detect_motion_carriers(positions)
    top: Optional[int] = None
    for i in carriers:
        if semantic is None or is_ancestor_or_self(src_parents, i, semantic):
            top = i if top is None else min(top, i)

    chosen = None
    if top is not None and top in pairs:
        chosen = top
        why = "topmost dynamic carrier on/above the semantic pelvis"
    elif semantic is not None and semantic in pairs:
        chosen = semantic
        why = "semantic pelvis (no mapped motion carrier above it)"
    else:
        why = "no mapped semantic pelvis or carrier; root translation stays rest"

    target_root = pairs.get(chosen) if chosen is not None else None
    detail = (f"semantic pelvis={None if semantic is None else src_names[semantic]}"
              f"#{semantic}; carriers={list(carriers)}; "
              f"chosen={None if chosen is None else src_names[chosen]}#{chosen} "
              f"({why}); target root="
              f"{None if target_root is None else tgt_names[target_root]}#{target_root}; "
              "displacement applied once at that slot only")
    return MotionContract(
        semantic_pelvis=semantic,
        carriers=carriers,
        inherited_only=inherited,
        root_source_index=chosen,
        target_root_index=target_root,
        applied_once=True,
        detail=detail)
