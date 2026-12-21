"""BSA validation and palette-only skeletal animation for BMA Viewer 2.

The renderer never skins vertices on the CPU.  This module validates a BSA,
builds one row-vector local matrix per global bone, composes ``W`` and caches
``P = bind @ W`` per requested frame.  Group-local palette remapping lives in
``shaders.remap_palette`` and the vertex shader applies the uploaded matrices.
"""
from __future__ import annotations

import operator
import os
from pathlib import Path
import struct
import sys
from typing import Sequence

import numpy as np

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from bsa_io import (  # noqa: E402
    LABEL_ANIMATION_FRAME,
    bsa_validate,
    read_bsa,
)


class BsaError(ValueError):
    """A BSA failed structural validation or palette evaluation."""


SUPPORTED_VERSION_HI = 2
SUPPORTED_VERSION_LO_MAX = 2


def _q2m_batch(quaternions: np.ndarray) -> np.ndarray:
    """Return the standard column-formula matrices for ``(N,4)`` quaternions."""
    q = np.asarray(quaternions, dtype=np.float64)
    if q.ndim != 2 or q.shape[1] != 4:
        raise ValueError("quaternions must have shape (N,4)")
    x, y, z, w = q.T
    result = np.empty((len(q), 3, 3), dtype=np.float64)
    result[:, 0, 0] = 1.0 - 2.0 * (y * y + z * z)
    result[:, 0, 1] = 2.0 * (x * y - z * w)
    result[:, 0, 2] = 2.0 * (x * z + y * w)
    result[:, 1, 0] = 2.0 * (x * y + z * w)
    result[:, 1, 1] = 1.0 - 2.0 * (x * x + z * z)
    result[:, 1, 2] = 2.0 * (y * z - x * w)
    result[:, 2, 0] = 2.0 * (x * z - y * w)
    result[:, 2, 1] = 2.0 * (y * z + x * w)
    result[:, 2, 2] = 1.0 - 2.0 * (x * x + y * y)
    return result


def q2m(quaternion: Sequence[float]) -> np.ndarray:
    """Quaternion ``(x,y,z,w)`` to the standard 3x3 matrix used by the viewer.

    ``BsaAnimation`` transposes this matrix for the engine's row-vector local
    convention.  Kept as a small public helper so the math is directly testable.
    """
    return _q2m_batch(np.asarray(quaternion, dtype=np.float64).reshape(1, 4))[0]


class BsaAnimation:
    """One BSA bound to one BMA skeleton, with a lazy per-frame palette cache."""

    def __init__(self, model, path):
        if not getattr(model, "is_bma", False):
            raise BsaError("BSA requires a skinned BMA; BMS is a static mesh")
        self.model = model
        self.path = Path(os.path.abspath(os.fspath(path)))
        self.nbone = int(model.nbone)
        self.parents = np.asarray(model.parents, dtype=np.int32)
        self.binds = np.asarray(model.binds, dtype=np.float64)
        if self.parents.shape != (self.nbone,):
            raise BsaError("BMA parent array shape mismatch: %r" % (self.parents.shape,))
        if self.binds.shape != (self.nbone, 4, 4):
            raise BsaError("BMA bind array shape mismatch: %r" % (self.binds.shape,))
        if not np.isfinite(self.binds).all():
            raise BsaError("BMA bind matrices contain NaN/Inf")

        validation = bsa_validate(self.path)
        if not validation.get("ok"):
            issues = validation.get("issues") or ["unknown validation failure"]
            raise BsaError("BSA validation failed: %s: %s"
                           % (self.path, "; ".join(issues)))
        validated_header = validation.get("header")
        if not validated_header:
            raise BsaError("BSA validation returned no header: %s" % self.path)
        if int(validated_header["frame_count"]) <= 0:
            raise BsaError("BSA contains no frames: %s" % self.path)
        version_hi = int(validated_header["version_hi"])
        version_lo = int(validated_header["version_lo"])
        if version_hi != SUPPORTED_VERSION_HI or version_lo > SUPPORTED_VERSION_LO_MAX:
            raise BsaError(
                "unsupported BSA version v%d.%d (packed 0x%08X): %s; "
                "expected hi=%d, lo<=%d"
                % (version_hi, version_lo,
                   int(validated_header["version_packed"]), self.path,
                   SUPPORTED_VERSION_HI, SUPPORTED_VERSION_LO_MAX))

        try:
            header, frames = read_bsa(self.path)
        except Exception as exc:
            raise BsaError("BSA read failed after validation: %s: %s"
                           % (self.path, exc)) from exc

        for key in ("version_packed", "frame_count", "bone_count", "label_anim_header"):
            if int(header[key]) != int(validated_header[key]):
                raise BsaError("BSA header changed during load at %s: %s"
                               % (key, self.path))
        self.header = dict(header)
        self.frame_count = int(header["frame_count"])
        self.bone_count = int(header["bone_count"])
        self.version_hi = int(header["version_hi"])
        self.version_lo = int(header["version_lo"])
        if self.frame_count != len(frames):
            raise BsaError("BSA frame count mismatch: header=%d parsed=%d"
                           % (self.frame_count, len(frames)))

        # bsa_validate checks the first frame label.  Check every frame before
        # accepting the payload so a later corrupt label cannot pass silently.
        try:
            raw = self.path.read_bytes()
            stride = int(header["stride"])
            for frame_index in range(self.frame_count):
                offset = 20 + frame_index * stride
                label = struct.unpack_from("<I", raw, offset)[0]
                if label != LABEL_ANIMATION_FRAME:
                    raise BsaError(
                        "bad AnimationFrame label at frame %d: 0x%08X "
                        "(expected 0x%08X)"
                        % (frame_index, label, LABEL_ANIMATION_FRAME))
        except BsaError:
            raise
        except Exception as exc:
            raise BsaError("BSA frame-label validation failed: %s: %s"
                           % (self.path, exc)) from exc

        self.quaternions = np.empty((self.frame_count, self.bone_count, 4),
                                    dtype=np.float64)
        self.positions = np.empty((self.frame_count, self.bone_count, 3),
                                  dtype=np.float64)
        for frame_index, frame in enumerate(frames):
            if len(frame) != self.bone_count:
                raise BsaError("BSA frame %d bone count mismatch: %d != %d"
                               % (frame_index, len(frame), self.bone_count))
            for bone_index, (position, quaternion) in enumerate(frame):
                self.positions[frame_index, bone_index] = position
                self.quaternions[frame_index, bone_index] = quaternion
        bad_positions = np.argwhere(~np.isfinite(self.positions))
        if len(bad_positions):
            frame_index, bone_index = (int(v) for v in bad_positions[0][:2])
            raise BsaError(
                "BSA frame %d bone %d position contains NaN/Inf: %s"
                % (frame_index, bone_index, self.path))
        bad_quaternions = np.argwhere(~np.isfinite(self.quaternions))
        if len(bad_quaternions):
            frame_index, bone_index = (int(v) for v in bad_quaternions[0][:2])
            raise BsaError(
                "BSA frame %d bone %d quaternion contains NaN/Inf: %s"
                % (frame_index, bone_index, self.path))

        warnings: list[str] = []
        if self.bone_count < self.nbone:
            warnings.append(
                "BSA bone_count %d < skeleton %d; missing bones use identity local matrices"
                % (self.bone_count, self.nbone))
        elif self.bone_count > self.nbone:
            warnings.append(
                "BSA bone_count %d > skeleton %d; extra slots ignored"
                % (self.bone_count, self.nbone))
        for bone_index, parent in enumerate(self.parents):
            parent = int(parent)
            if parent >= self.nbone or parent >= bone_index:
                warnings.append(
                    "bone %d has invalid parent %d; treated as a root"
                    % (bone_index, parent))
        self.warnings = tuple(warnings)
        self.warning = " | ".join(self.warnings) if self.warnings else "none"

        self._palette_cache: dict[int, np.ndarray] = {}
        self.cache_hits = 0
        self.cache_misses = 0

    @property
    def version_label(self) -> str:
        return "v%d.%d" % (self.version_hi, self.version_lo)

    @property
    def cached_frames(self) -> tuple[int, ...]:
        return tuple(sorted(self._palette_cache))

    def frame_index(self, frame) -> int:
        """Validate an integer frame index without silently truncating floats."""
        try:
            index = operator.index(frame)
        except TypeError as exc:
            raise BsaError("BSA frame must be an integer: %r" % (frame,)) from exc
        if index < 0 or index >= self.frame_count:
            raise BsaError("BSA frame %d out of range: 0..%d"
                           % (index, self.frame_count - 1))
        return int(index)

    def palette(self, frame) -> np.ndarray:
        """Return cached ``P[i] = bind[i] @ W[i]`` for one frame.

        Missing BSA bones retain identity local matrices; extra BSA slots are
        never read.  No vertex positions, normals, slots or weights are touched.
        """
        index = self.frame_index(frame)
        cached = self._palette_cache.get(index)
        if cached is not None:
            self.cache_hits += 1
            return cached

        local = np.broadcast_to(np.eye(4, dtype=np.float64),
                                (self.nbone, 4, 4)).copy()
        slot_count = min(self.bone_count, self.nbone)
        if slot_count:
            # L.rotation = q2m(quat).T; translation is the last row.
            local[:slot_count, :3, :3] = _q2m_batch(
                self.quaternions[index, :slot_count]).transpose(0, 2, 1)
            local[:slot_count, 3, :3] = self.positions[index, :slot_count]

        world = np.empty_like(local)
        for bone_index in range(self.nbone):
            parent = int(self.parents[bone_index])
            if 0 <= parent < bone_index:
                world[bone_index] = local[bone_index] @ world[parent]
            else:
                world[bone_index] = local[bone_index]

        palette = np.matmul(self.binds, world)
        if not np.isfinite(palette).all():
            raise BsaError("BSA frame %d produced NaN/Inf palette matrices" % index)
        palette.setflags(write=False)
        self._palette_cache[index] = palette
        self.cache_misses += 1
        return palette
