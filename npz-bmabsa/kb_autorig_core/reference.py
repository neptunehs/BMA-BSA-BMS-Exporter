#!/usr/bin/env python3
"""ReferenceRig: decode an original BMA into a validated, slot-aware reference.

Consumes the dict returned by ``bms_reader.read_bms`` (read-only) and exposes:

* immutable original slot identity, raw **and** effective parents, endpoints and
  bind matrices;
* the actual bind pivot ``inv(bind)[3, :3]`` (engine row-vector convention);
* per-corner influences resolved through each draw group's ``bone_remap``;
* explicit diagnostics for palette conflicts, invalid binds and unsupported FK.

Evidence: E1–E5 and the corrections in
the format notes (2026-09-12 M1 section).  Nothing here
guesses engine behaviour for layouts the evidence does not cover.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .matrices import bind_condition, bind_from_flat, bind_pivot, is_valid_bind

# Vertex lane sentinel for an unused bone slot (reader normalizes 84 -> 255).
NO_BONE = 0xFF

# Per-group remap byte meaning "unused slot" (engine replaces it with 0).
UNUSED_SLOT = 0xFF

DECODE_VERSION = "kb_autorig_core.reference/1"


@dataclass(frozen=True)
class ReferenceBone:
    index: int
    name: str
    raw_parent: int
    effective_parent: int
    v_start: Tuple[float, float, float]
    v_end: Tuple[float, float, float]
    bs_center: Tuple[float, float, float]
    bs_range: float
    flags: int
    bind: np.ndarray
    bind_valid: bool
    bind_condition: float
    rest_world: Optional[np.ndarray]
    rest_pivot: Optional[Tuple[float, float, float]]


@dataclass(frozen=True)
class ReferenceGroup:
    index: int
    vfmt: int
    mat_id: int
    idx_off: int
    idx_sz: int
    vert_off: int
    bones_per_vert: int
    bone_remap: Tuple[int, ...]


@dataclass(frozen=True)
class CornerInfluence:
    """Resolved influence of one mesh corner (group, index position)."""

    group_index: int
    index_position: int
    vertex_index: int
    slots: Tuple[int, int, int, int]
    global_bones: Tuple[int, int, int, int]
    weights: Tuple[float, float, float, float]


@dataclass
class ReferenceRig:
    source_path: Optional[str]
    source_hash: Optional[str]
    decode_version: str
    version: int
    flags: int
    adaptive: bool
    mainscale: float
    is_bma: bool
    bones: List[ReferenceBone]
    groups: List[ReferenceGroup]
    corners: List[CornerInfluence]
    fk_supported: bool
    palette_conflicts: List[int]
    diagnostics: List[str] = field(default_factory=list)

    @property
    def n_bones(self) -> int:
        return len(self.bones)

    @property
    def n_corners(self) -> int:
        return len(self.corners)

    def corners_for_vertex(self, vertex_index: int) -> List[CornerInfluence]:
        return [c for c in self.corners if c.vertex_index == vertex_index]

    def global_influence_sets(self) -> List[Tuple[int, ...]]:
        """Distinct resolved global-bone sets (for weightedness checks)."""
        seen = []
        for c in self.corners:
            s = tuple(sorted(set(
                g for g, w in zip(c.global_bones, c.weights)
                if g != NO_BONE and w > 0.0)))
            if s and s not in seen:
                seen.append(s)
        return seen


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_lane(slot: int, remap: Sequence[int]) -> int:
    """Resolve one vertex lane byte -> global original bone index or NO_BONE.

    Sentinel detection happens **before** the remap lookup so that a real global
    bone id of 84 is never confused with the unused-lane sentinel.
    """
    if slot > 15 or slot < 0:   # NO_BONE (255) and 0x54 (84)
        return NO_BONE
    if remap:
        if slot < 0 or slot >= len(remap):
            return NO_BONE
        g = int(remap[slot])
        if g == UNUSED_SLOT:
            return NO_BONE
        return g
    return slot  # identity fallback when a group carries no remap table


def _classify_fk(raw_parents: Sequence[int], n: int) -> Tuple[bool, List[str], List[int]]:
    """Return (supported, diagnostics, effective_parents) for the ordinary branch.

    E2: parent composition is skipped for ``parent <= 0``; the special
    group/root reference branch is not modelled, so any layout that is not a
    simple forest rooted at parent<=0 is reported unsupported.
    """
    diags: List[str] = []
    effective: List[int] = []
    supported = True
    for i, p in enumerate(raw_parents):
        if p < -1 or p >= n:
            diags.append(f"bone {i}: raw parent {p} out of range [-1,{n})")
            supported = False
            effective.append(-1)
            continue
        effective.append(p if p > 0 else -1)
    # cycle / self-parent detection over the effective forest
    for i in range(n):
        seen = set()
        cur = i
        while cur >= 0:
            if cur in seen:
                diags.append(f"bone {i}: parent cycle through bone {cur}")
                supported = False
                break
            seen.add(cur)
            cur = effective[cur]
    return supported, diags, effective


def resolve_corner_influences(
    mesh: dict,
) -> Tuple[List[CornerInfluence], List[int], List[str]]:
    """Resolve every mesh corner through its draw group's ``bone_remap``.

    Returns ``(corners, palette_conflict_vertices, diagnostics)``.  A conflict is
    recorded when the same vertex is referenced by groups whose resolved
    influence signatures differ; both corner resolutions are retained.
    """
    verts = mesh.get("verts", [])
    indices = mesh.get("indices", [])
    groups = mesh.get("groups", [])
    corners: List[CornerInfluence] = []
    diags: List[str] = []

    # vertex -> set of resolved signatures
    per_vertex: Dict[int, List[Tuple]] = {}

    for gi, g in enumerate(groups):
        if isinstance(g, dict):
            idx_off = int(g.get("idx_off", 0))
            idx_sz = int(g.get("idx_sz", 0))
            remap = tuple(int(x) for x in (g.get("bone_remap") or ()))
        else:
            # Only the index range and remap are consumed here; the other tuple
            # fields stay available on ``ReferenceGroup``.
            _, _, idx_off, idx_sz, _, _, remap = (
                int(g[0]), int(g[1]), int(g[2]), int(g[3]), int(g[4]), int(g[5]),
                tuple(int(x) for x in (g[6] or ())))
        end = min(idx_off + idx_sz, len(indices))
        for j in range(max(idx_off, 0), end):
            vi = int(indices[j])
            if vi < 0 or vi >= len(verts):
                diags.append(f"group {gi}: index position {j} references vertex "
                             f"{vi} out of range")
                continue
            v = verts[vi]
            raw_slots = list(v.get("bones", []))
            slots = tuple((int(raw_slots[k]) if k < len(raw_slots) else NO_BONE)
                          for k in range(4))
            dword = int(v.get("weights", 0))
            w = tuple(((dword >> (8 * k)) & 0xFF) / 255.0 for k in range(4))
            glob = tuple(_resolve_lane(s, remap) for s in slots)
            corner = CornerInfluence(gi, j, vi, slots, glob, w)
            corners.append(corner)
            sig = tuple(sorted(set(
                (g, round(wt, 6)) for g, wt in zip(glob, w)
                if g != NO_BONE and wt > 0.0)))
            per_vertex.setdefault(vi, []).append(sig)

    conflicts = sorted(
        vi for vi, sigs in per_vertex.items()
        if len(set(sigs)) > 1)
    if conflicts:
        diags.append(
            f"{len(conflicts)} vertex(es) referenced by groups with differing "
            f"resolved influences (palette conflict); first: {conflicts[:5]}")
    return corners, conflicts, diags


def decode_reference(mesh: dict, source_path: Optional[str] = None,
                     source_hash: Optional[str] = None) -> ReferenceRig:
    """Build a :class:`ReferenceRig` from a ``bms_reader.read_bms`` result."""
    diagnostics: List[str] = []
    skel = mesh.get("skeleton", []) or []
    is_bma = bool(mesh.get("is_bma", bool(skel)))

    if source_hash is None and source_path and os.path.isfile(source_path):
        source_hash = _sha256_file(source_path)

    raw_parents = [int(b[1]) for b in skel]
    fk_supported, fk_diags, effective = _classify_fk(raw_parents, len(skel))
    diagnostics.extend(fk_diags)

    bones: List[ReferenceBone] = []
    for i, b in enumerate(skel):
        name, parent, v_start, v_end, bs_center, bs_range, flags, matrix = b
        bind = bind_from_flat(matrix)
        valid = is_valid_bind(bind)
        cond = bind_condition(bind)
        world = None
        pivot = None
        if valid:
            from .matrices import row_invert_affine
            world = row_invert_affine(bind)
            pivot = bind_pivot(bind)
        else:
            diagnostics.append(
                f"bone {i} ('{name}'): invalid bind matrix "
                f"(condition={cond:.3g}); treated as non-invertible, NOT identity")
        bones.append(ReferenceBone(
            index=i,
            name=str(name),
            raw_parent=int(parent),
            effective_parent=effective[i],
            v_start=(float(v_start[0]), float(v_start[1]), float(v_start[2])),
            v_end=(float(v_end[0]), float(v_end[1]), float(v_end[2])),
            bs_center=(float(bs_center[0]), float(bs_center[1]), float(bs_center[2])),
            bs_range=float(bs_range),
            flags=int(flags),
            bind=bind,
            bind_valid=valid,
            bind_condition=cond,
            rest_world=world,
            rest_pivot=pivot,
        ))

    groups: List[ReferenceGroup] = []
    for gi, g in enumerate(mesh.get("groups", []) or []):
        if isinstance(g, dict):
            groups.append(ReferenceGroup(
                gi, int(g.get("vfmt", 0)), int(g.get("mat_id", 0)),
                int(g.get("idx_off", 0)), int(g.get("idx_sz", 0)),
                int(g.get("vert_off", 0)), int(g.get("bones_per_vert", 0)),
                tuple(int(x) for x in (g.get("bone_remap") or ()))))
        else:
            groups.append(ReferenceGroup(
                gi, int(g[0]), int(g[1]), int(g[2]), int(g[3]), int(g[4]),
                int(g[5]), tuple(int(x) for x in (g[6] or ()))))

    corners, conflicts, corner_diags = resolve_corner_influences(mesh)
    diagnostics.extend(corner_diags)

    if not is_bma:
        diagnostics.append(
            "input is a static BMS (no skeleton); ReferenceRig carries no bones")

    return ReferenceRig(
        source_path=source_path,
        source_hash=source_hash,
        decode_version=DECODE_VERSION,
        version=int(mesh.get("version", 0)),
        flags=int(mesh.get("flags", 0)),
        adaptive=bool(mesh.get("adaptive", False)),
        mainscale=float(mesh.get("mainscale", 512.0)),
        is_bma=is_bma,
        bones=bones,
        groups=groups,
        corners=corners,
        fk_supported=fk_supported and bool(bones),
        palette_conflicts=conflicts,
        diagnostics=diagnostics,
    )
