#!/usr/bin/env python3
"""Direct native-BMA target adapter (M1: paired rig and size contract).

Consumes a native ``.bma`` through ``bms_reader.read_bms`` (read-only) and
exposes an immutable, validated engine-slot contract for the retarget entry
``npz_to_bsa.py``:

* exact original slot IDs/order (identity ``engine_slots`` -- the native BMA
  **already carries the engine placeholder slots 0..n-1**, so no implicit
  three-slot prefix may be added);
* raw parents and engine-compatible effective parents;
* full stored bind matrices and the inferred row-vector rest
  ``inv(bind)`` (E3);
* original draw-group palettes (``bone_remap`` per group) and palette-conflict
  diagnostics from the shared reference decoder;
* explicit diagnostics for unsupported / singular / non-finite / non-child-first
  conditions.

Engine evidence (C -> ASM) is in
``:

* E1 ``the engine palette-composition routine`` row locals ``L_i`` (translation on row 3), composition
  ``W_i = L_i @ W_parent`` **only for raw parent > 0** (ASM:1158045-1158056
  ``cmp dword ptr [ebx+eax+20h], 0 / jle``); slot 0 is not an ordinary animated
  bone.  Therefore the inferred rest local uses the same gate: a raw parent
  ``<= 0`` inherits nothing, so its local is its world.
* E3 ``the engine Skeleton2 reader`` reads the 64 B Skeleton2 bind verbatim for **every** bone
  (C:2521122-2521135, ASM:1160956-1160966) and performs no validation; the only
  matrix that makes a bone's palette identity is ``W_bind = inv(bind)``.
* E4 ``the engine attach-count gate`` accepts an animation solely on ``BSA_bc == BMA_bc``
  (C:2769803-2769818, ASM:1572660-1572687), which is why a native target's BSA
  must reuse the BMA's own ``n`` slots instead of ``3 + n``.

Parent legality is the hard BMA contract ("骨骼 parent 链
硬约束"): lane 0 may be ``-1``; every ``i > 0`` must satisfy
``0 <= parent[i] < i`` (child-first).  A secondary ``-1`` is an unchecked
out-of-bounds stack read in ``the engine palette-composition routine`` Pass 1 (ASM:1157971-1157973), not a
harmless root.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

# Reused read-only helpers from the autorig data core (no fitting/IO).  The
# decoder keeps original slot identity, group palettes and bind diagnostics;
# this module adds the stricter child-first and finiteness gates M1 requires.
from kb_autorig_core.reference import ReferenceRig, decode_reference

__all__ = [
    "NO_BONE",
    "NativeTargetError",
    "NativeGroup",
    "NativeTargetRig",
    "validate_native_skeleton",
    "engine_rest_matrices",
    "load_native_bma_target",
]

NO_BONE = 0xFF
UNUSED_SLOT = 0xFF

NATIVE_ADAPTER_VERSION = "npz_pipeline.native_target/1"

# A bind whose determinant is below this is rejected as singular (kb_autorig_core
# matrices.is_valid_bind uses the same floor); this is an invertibility gate, not
# an orthogonality gate -- non-orthogonal but invertible binds are allowed (M3).
_DET_EPS = 1e-12


class NativeTargetError(ValueError):
    """A native target cannot be used; the message names the exact condition."""


@dataclass(frozen=True)
class NativeGroup:
    """One original draw group palette (``bone_remap`` retained verbatim)."""

    index: int
    vfmt: int
    mat_id: int
    idx_off: int
    idx_sz: int
    vert_off: int
    bones_per_vert: int
    bone_remap: Tuple[int, ...]


@dataclass
class NativeTargetRig:
    """Validated engine-slot target derived directly from a native BMA."""

    path: Optional[str]
    sha256: Optional[str]
    decode_version: str
    version: int
    flags: int
    adaptive: bool
    mainscale: float
    names: List[str]
    raw_parents: List[int]
    effective_parents: List[int]
    binds: np.ndarray                 # (B, 4, 4) stored bind, row-vector, T at row 3
    rest_world: np.ndarray            # (B, 4, 4) = inv(bind)
    rest_wrot: np.ndarray             # (B, 3, 3)
    rest_wpos: np.ndarray             # (B, 3)
    rest_lrot: np.ndarray             # (B, 3, 3) engine row-vector local rest
    rest_lpos: np.ndarray             # (B, 3)
    groups: List[NativeGroup]
    palette_conflicts: List[int]
    diagnostics: List[str] = field(default_factory=list)

    @property
    def n_bones(self) -> int:
        return len(self.names)

    @property
    def output_prefix(self) -> int:
        """BSA output prefix: the native BMA already owns the engine slots."""
        return 0

    @property
    def engine_slots(self) -> Tuple[int, ...]:
        return tuple(range(self.n_bones))

    def to_retarget_target(self) -> dict:
        """Return the ``_target_engine``-shaped dict consumed by ``_retarget``."""
        return {
            "names": list(self.names),
            "parents": np.asarray(self.raw_parents, dtype=np.int32),
            "rest_wrot": self.rest_wrot,
            "rest_wpos": self.rest_wpos,
            "rest_lrot": self.rest_lrot,
            "rest_lpos": self.rest_lpos,
            "output_prefix": self.output_prefix,
            "native_path": self.path,
            "native_sha256": self.sha256,
        }

    def with_scaled_rest(self, factor: float) -> "NativeTargetRig":
        """Return a copy whose rest pivots are multiplied by ``factor``.

        Rotations are untouched.  The same transform must be applied to the
        paired BMA (``paired_rig.emit_paired_bma``); this method alone does not
        write anything and never modifies the source file.
        """
        f = float(factor)
        if not np.isfinite(f) or f <= 0.0:
            raise NativeTargetError(
                f"rest scale must be positive and finite, got {factor!r}")
        rest_world = self.rest_world.copy()
        rest_world[:, 3, :3] *= f
        rest_lrot, rest_lpos = engine_rest_matrices(rest_world, self.raw_parents)
        clone = NativeTargetRig(
            path=self.path, sha256=self.sha256, decode_version=self.decode_version,
            version=self.version, flags=self.flags, adaptive=self.adaptive,
            mainscale=self.mainscale, names=list(self.names),
            raw_parents=list(self.raw_parents),
            effective_parents=list(self.effective_parents),
            binds=self.binds.copy(), rest_world=rest_world,
            rest_wrot=rest_world[:, :3, :3].copy(),
            rest_wpos=rest_world[:, 3, :3].copy(),
            rest_lrot=rest_lrot, rest_lpos=rest_lpos,
            groups=list(self.groups), palette_conflicts=list(self.palette_conflicts),
            diagnostics=list(self.diagnostics) + [f"rest pivots scaled by {f:g}"],
        )
        return clone


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_native_skeleton(names: Sequence[str], parents: Sequence[int],
                             binds: np.ndarray) -> List[str]:
    """Strictly validate a native engine skeleton; return diagnostic strings.

    Raises :class:`NativeTargetError` for conditions that make the rig
    unusable as a target (never a silent substitution):

    * empty skeleton, or a names/parents/binds length mismatch;
    * ``parent[0] != -1`` (lane 0 must be ``-1``);
    * ``i > 0`` with ``parent[i] < 0`` or ``parent[i] >= i`` (child-first);
    * any non-finite bind entry;
    * any singular (non-invertible) bind.

    Returns non-fatal diagnostics (e.g. non-orthogonal but invertible bind
    rotation blocks, unusual palette tables) so callers can surface them.
    """
    diags: List[str] = []
    n = len(names)
    if n == 0:
        raise NativeTargetError("native skeleton has zero bones")
    if len(parents) != n:
        raise NativeTargetError(
            f"parents length {len(parents)} != bone count {n}")
    arr = np.asarray(binds, dtype=np.float64)
    if arr.shape != (n, 4, 4):
        raise NativeTargetError(
            f"binds shape {arr.shape} != ({n}, 4, 4) for {n} bones")

    for i, p in enumerate(parents):
        p = int(p)
        if i == 0:
            if p != -1:
                raise NativeTargetError(
                    f"bone 0 ('{names[0]}'): lane 0 parent must be -1, got {p}")
        else:
            if p < 0:
                raise NativeTargetError(
                    f"bone {i} ('{names[i]}'): secondary negative parent {p} is "
                    "an out-of-bounds group read in the engine palette-composition routine Pass 1 "
                    "(ASM:1157971-1157973), not a harmless root")
            if p >= i:
                raise NativeTargetError(
                    f"bone {i} ('{names[i]}'): parent {p} violates child-first "
                    f"ordering (0 <= parent[{i}] < {i})")

    for i in range(n):
        b = arr[i]
        if not np.all(np.isfinite(b)):
            raise NativeTargetError(
                f"bone {i} ('{names[i]}'): bind contains non-finite entries")
        det = float(np.linalg.det(b))
        if abs(det) < _DET_EPS:
            raise NativeTargetError(
                f"bone {i} ('{names[i]}'): singular bind (det={det:.3g}); "
                "inv(bind) does not exist, refusing to substitute an identity")
        cond = float(np.linalg.cond(b))
        if not np.isfinite(cond):
            raise NativeTargetError(
                f"bone {i} ('{names[i]}'): bind condition is not finite")
        rot = b[:3, :3]
        if rot.size and float(np.max(np.abs(rot.T @ rot - np.eye(3)))) > 1e-4:
            diags.append(
                f"bone {i} ('{names[i]}'): bind rotation is not orthonormal "
                f"(condition={cond:.3g}); kept verbatim (M3 allows non-orthogonal "
                "invertible binds), rest rotation is not assumed to be SO(3)")
    return diags


def engine_rest_matrices(rest_world: np.ndarray,
                       parents: Sequence[int]) -> Tuple[np.ndarray, np.ndarray]:
    """Engine row-vector parent-relative local rest (E1 gate: compose only ``p > 0``).

    A raw parent ``<= 0`` is not composed, so its local IS its world; this is
    the engine-exact inverse of ``W_i = L_i @ W_parent``.
    """
    n = len(rest_world)
    local = np.zeros((n, 4, 4), dtype=np.float64)
    for j in range(n):
        p = int(parents[j])
        if p <= 0:
            local[j] = rest_world[j]
        else:
            local[j] = rest_world[j] @ np.linalg.inv(rest_world[p])
    return local[:, :3, :3].copy(), local[:, 3, :3].copy()


def _groups_from_reference(ref: ReferenceRig) -> List[NativeGroup]:
    out: List[NativeGroup] = []
    for g in ref.groups:
        out.append(NativeGroup(
            index=int(g.index), vfmt=int(g.vfmt), mat_id=int(g.mat_id),
            idx_off=int(g.idx_off), idx_sz=int(g.idx_sz),
            vert_off=int(g.vert_off), bones_per_vert=int(g.bones_per_vert),
            bone_remap=tuple(int(x) for x in g.bone_remap)))
    return out


def build_native_target(
        names: Sequence[str], parents: Sequence[int], binds: np.ndarray,
        *, groups: Optional[Sequence[NativeGroup]] = None,
        palette_conflicts: Optional[Sequence[int]] = None,
        path: Optional[str] = None, sha256: Optional[str] = None,
        version: int = 0, flags: int = 0, adaptive: bool = False,
        mainscale: float = 512.0,
        decode_version: str = NATIVE_ADAPTER_VERSION) -> NativeTargetRig:
    """Build a validated :class:`NativeTargetRig` from raw arrays.

    Public so synthetic rigs (duplicate labels, slot permutation, parent
    legality, singular binds) can be validated without fabricating a binary
    BMA.  ``load_native_bma_target`` is the file-backed entry point.
    """
    names = [str(x) for x in names]
    parents = [int(x) for x in parents]
    diags = validate_native_skeleton(names, parents, binds)
    arr = np.asarray(binds, dtype=np.float64).reshape(len(names), 4, 4)
    rest_world = np.stack([np.linalg.inv(b) for b in arr])
    rest_lrot, rest_lpos = engine_rest_matrices(rest_world, parents)
    effective = [p if p > 0 else -1 for p in parents]
    if groups is None:
        groups = []
    return NativeTargetRig(
        path=path, sha256=sha256, decode_version=decode_version,
        version=int(version), flags=int(flags), adaptive=bool(adaptive),
        mainscale=float(mainscale), names=names, raw_parents=parents,
        effective_parents=effective, binds=arr, rest_world=rest_world,
        rest_wrot=rest_world[:, :3, :3].copy(),
        rest_wpos=rest_world[:, 3, :3].copy(),
        rest_lrot=rest_lrot, rest_lpos=rest_lpos, groups=list(groups),
        palette_conflicts=list(palette_conflicts or []), diagnostics=diags,
    )


def load_native_bma_target(path: str) -> NativeTargetRig:
    """Load a native ``.bma`` as a validated engine-slot target.

    No GLB/FBX intermediary, no name-based reconstruction of duplicate slots,
    no three-slot prefix.  Raises :class:`NativeTargetError` (with the exact
    condition) on unsupported/singular/non-finite/non-child-first input.
    """
    from bms_reader import read_bms

    if not os.path.isfile(path):
        raise NativeTargetError(f"native target not found: {path}")
    mesh = read_bms(path)
    if not mesh.get("is_bma") or not mesh.get("skeleton"):
        raise NativeTargetError(
            f"{path} is not a skinned BMA (no Skeleton2 section)")

    ref = decode_reference(mesh, source_path=path)
    names = [b.name for b in ref.bones]
    parents = [int(b.raw_parent) for b in ref.bones]
    binds = np.stack([b.bind for b in ref.bones])

    # decode_reference records an invalid bind as a diagnostic and leaves
    # rest_world None; raise here instead of silently substituting identity.
    for b in ref.bones:
        if not b.bind_valid:
            raise NativeTargetError(
                f"bone {b.index} ('{b.name}'): invalid bind "
                f"(condition={b.bind_condition:.3g})")
    diags = validate_native_skeleton(names, parents, binds)

    rig = build_native_target(
        names, parents, binds,
        groups=_groups_from_reference(ref),
        palette_conflicts=ref.palette_conflicts,
        path=os.path.abspath(path), sha256=_sha256_file(path),
        version=ref.version, flags=ref.flags, adaptive=ref.adaptive,
        mainscale=ref.mainscale,
    )
    # Preserve the shared decoder's diagnostics (palette conflicts, unsupported
    # FK) plus the strict M1 diagnostics.
    rig.diagnostics = list(ref.diagnostics) + list(diags)
    return rig
