#!/usr/bin/env python3
"""In-memory source-clip adapter for the NPZ port (M1).

The RAW NPZ schema is preserved exactly (the "Schema" section); this
module adds the *validation* and *in-memory reuse* the M1 checklist asks for:

* validate the animation block's count/index space **before** any FK:
  ``anim_quats`` ``(F, B, 4)``, ``anim_positions`` ``(F, B, 3)``, ``F > 0``,
  ``B == len(bone_names) == len(parents) == len(bind_matrices)``, all channels
  finite, and quaternions non-degenerate;
* expose a lightweight immutable :class:`SourceClip` so a set-level job loads
  the source animation once and reuses it per clip instead of re-exporting a
  compressed mesh for every stage.

No coordinate/scale conversion happens here: the RAW contract in
The "空间约定(RAW,禁止转换)" rule forbids it, and the existing FK in
``npz_to_bsa._load_source`` stays the single place that composes worlds.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "SourceClipError",
    "SourceClip",
    "load_source_clip",
    "validate_animation_arrays",
]

SOURCE_CLIP_VERSION = "npz_pipeline.source_clip/1"

# Below this quaternion norm a stored channel carries no rotation; refusing is
# safer than normalizing a degenerate value into an arbitrary orientation.
_QUAT_NORM_EPS = 1e-9


class SourceClipError(ValueError):
    """The source NPZ animation block cannot be used; names the exact condition."""


@dataclass(frozen=True)
class SourceClip:
    """One validated source clip, still in RAW engine space."""

    version: str
    path: Optional[str]
    bone_names: Tuple[str, ...]
    parents: np.ndarray            # (B,) i32, RAW
    bind_matrices: np.ndarray      # (B, 16) f32, RAW (row-major, T at [12,13,14])
    quats: np.ndarray              # (F, B, 4) f64 (x, y, z, w)
    positions: np.ndarray          # (F, B, 3) f64
    frame_count: int
    bone_count: int

    def frame(self, index: int) -> Tuple[np.ndarray, np.ndarray]:
        if not 0 <= int(index) < self.frame_count:
            raise SourceClipError(
                f"frame {index} out of range [0, {self.frame_count})")
        i = int(index)
        return self.quats[i], self.positions[i]

    def slice_frames(self, start: int, stop: int) -> "SourceClip":
        """Return a sub-clip sharing the arrays' layout (copy of the slice)."""
        return SourceClip(
            version=self.version, path=self.path, bone_names=self.bone_names,
            parents=self.parents, bind_matrices=self.bind_matrices,
            quats=self.quats[int(start):int(stop)],
            positions=self.positions[int(start):int(stop)],
            frame_count=int(stop) - int(start), bone_count=self.bone_count)


def validate_animation_arrays(quats, positions, *,
                              bone_count: Optional[int] = None,
                              names: Optional[Sequence[str]] = None
                              ) -> Tuple[np.ndarray, np.ndarray]:
    """Validate the RAW animation block; return float64 copies of the channels."""
    q = np.asarray(quats, dtype=np.float64)
    p = np.asarray(positions, dtype=np.float64)
    if q.ndim != 3 or q.shape[2] != 4:
        raise SourceClipError(
            f"anim_quats must be (F, B, 4), got shape {q.shape}")
    if p.ndim != 3 or p.shape[2] != 3:
        raise SourceClipError(
            f"anim_positions must be (F, B, 3), got shape {p.shape}")
    if q.shape[0] == 0:
        raise SourceClipError(
            "anim_quats has zero frames; use bma_bsa_to_npz.py --bsa to export "
            "a clip with an animation block")
    if p.shape[:2] != q.shape[:2]:
        raise SourceClipError(
            f"anim_positions {p.shape[:2]} != anim_quats {q.shape[:2]}")
    b = int(q.shape[1])
    if bone_count is not None and b != int(bone_count):
        raise SourceClipError(
            f"anim_quats bone count {b} != source bone count {int(bone_count)}")
    if names is not None and b != len(names):
        raise SourceClipError(
            f"anim_quats bone count {b} != len(bone_names) {len(names)}")
    if not np.all(np.isfinite(q)):
        bad = np.argwhere(~np.isfinite(q))[0]
        raise SourceClipError(
            f"anim_quats has a non-finite entry at frame {int(bad[0])} "
            f"bone {int(bad[1])} channel {int(bad[2])}")
    if not np.all(np.isfinite(p)):
        bad = np.argwhere(~np.isfinite(p))[0]
        raise SourceClipError(
            f"anim_positions has a non-finite entry at frame {int(bad[0])} "
            f"bone {int(bad[1])} channel {int(bad[2])}")
    norms = np.linalg.norm(q, axis=2)
    if float(np.min(norms)) < _QUAT_NORM_EPS:
        bad = np.argwhere(norms < _QUAT_NORM_EPS)[0]
        raise SourceClipError(
            f"anim_quats has a degenerate quaternion (norm "
            f"{float(norms[bad[0], bad[1]]):.3g}) at frame {int(bad[0])} "
            f"bone {int(bad[1])}")
    return q, p


def load_source_clip(path: str) -> SourceClip:
    """Load and validate the RAW animation block of an exported NPZ.

    Reads only the RAW keys; it does not re-export, recompress or transform
    anything.  Raises :class:`SourceClipError` on any shape/index/finite
    violation so a malformed clip fails before FK instead of producing a
    plausible-looking output.
    """
    if not os.path.isfile(path):
        raise SourceClipError(f"source NPZ not found: {path}")
    d = np.load(path, allow_pickle=True)
    for key in ("bone_names", "parents", "bind_matrices",
                "anim_quats", "anim_positions"):
        if key not in d:
            raise SourceClipError(f"source NPZ is missing RAW key '{key}'")

    names = tuple(str(x) for x in d["bone_names"])
    parents = np.asarray(d["parents"], dtype=np.int32)
    binds = np.asarray(d["bind_matrices"], dtype=np.float64)
    if parents.ndim != 1:
        raise SourceClipError(f"parents must be 1-D, got shape {parents.shape}")
    if binds.shape != (len(names), 16):
        raise SourceClipError(
            f"bind_matrices shape {binds.shape} != ({len(names)}, 16)")
    if len(parents) != len(names):
        raise SourceClipError(
            f"parents length {len(parents)} != len(bone_names) {len(names)}")

    quats, positions = validate_animation_arrays(
        d["anim_quats"], d["anim_positions"], bone_count=len(names), names=names)
    return SourceClip(
        version=SOURCE_CLIP_VERSION,
        path=os.path.abspath(path),
        bone_names=names,
        parents=parents,
        bind_matrices=binds,
        quats=quats,
        positions=positions,
        frame_count=int(quats.shape[0]),
        bone_count=len(names),
    )
