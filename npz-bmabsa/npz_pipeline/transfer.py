#!/usr/bin/env python3
"""Reviewed ordinary row-space transfer operator and the named target policies.

M2 of task ``09-19-npz-oneclick-animation-port``.  This module owns **one**
declared transfer policy and the explicit, inspectable target policies that may
override it.  It contains no asset IO; ``npz_to_bsa.py::_retarget``
consumes it.

The verified policy (row-vector, one common frame)
--------------------------------------------------

The M1 derivation uses two independent routes
(full-product transposition of the cited column reference, and equality of the
engine's ``bind @ world`` skinning delta)::

    source_delta = inv(S_rest) @ S_anim          # source bind-relative world deformation
    T_anim       = T_rest @ source_delta          # apply it to the target rest
    T_local      = T_anim @ inv(T_parent_anim)    # row child-first assembly

The previous production expression ``S_anim @ S_rest.T @ T_rest`` is the
``column``-vector form of the external reference applied to row matrices; it is
a *different* operator for general frames (probe residual 0.31207, and 0.24314
after an independent source-local-axis reframe).

Why a true inverse
------------------

E3 (``the engine Skeleton2 reader``, C:2521122-2521135 / ASM:1160956-1160966) shows the engine
reads the Skeleton2 bind verbatim for every bone and performs **no orthogonality
validation**; a source rest rotation block is therefore not guaranteed to be
SO(3) (M3).  ``inv`` is the algebraically correct general form and equals the
transpose only for orthogonal blocks; for the verified real assets the measured
singular-value deviation from one is <= 1.24e-6, so the two agree numerically
there.  ``_mat_to_quat`` normalizes its output, so a non-rigid result is the
documented M3 representability boundary, not a silently "fixed" input.

Rejected alternative (kept explicit)
------------------------------------

``np.linalg.inv`` is used instead of ``.T`` on purpose; the row point transform
is ``p @ R`` (not ``R @ p``), which the root proxy already had.  See
``root_proxy_displacement``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

__all__ = [
    "TRANSFER_VERSION",
    "SWING_TWIST_SINGULARITY_DEG",
    "quat_mul",
    "quat_conj",
    "quat_to_mat",
    "mat_to_quat",
    "swing_twist",
    "swing_angle_deg",
    "HEAD_LOOKAT_FACE_AXIS_MIN",
    "POLICY_ROOT_PROXY",
    "POLICY_TRANSLATION",
    "POLICY_ORDINARY",
    "POLICY_UNMAPPED_CHILD",
    "POLICY_AIM",
    "POLICY_HEAD_LOOKAT",
    "POLICY_FINGER",
    "POLICY_WEAPON_BLADE",
    "POLICY_WEAPON_HANDS",
    "POLICY_ARM_HEIGHT",
    "POLICY_SPINE_HEIGHT",
    "POLICY_FOOT_IK",
    "POLICY_LR_SWAP",
    "POLICY_GRAFT",
    "TransferError",
    "PolicyRecord",
    "PolicyReport",
    "ordinary_delta",
    "ordinary_operator",
    "ordinary_world_rotations",
    "row_point",
    "row_point_inv",
    "row_mul",
    "root_proxy_displacement",
]

TRANSFER_VERSION = "npz_pipeline.transfer/4"

# The head look-at gate (2026-08-22): the target's assumed face axis must really
# point at the engine forward axis before the override is allowed.
HEAD_LOOKAT_FACE_AXIS_MIN = 0.85

POLICY_ROOT_PROXY = "root_proxy"
POLICY_TRANSLATION = "mapped_world_translation"
POLICY_ORDINARY = "ordinary_row_rest_relative"
POLICY_UNMAPPED_CHILD = "unmapped_child_follow"
POLICY_AIM = "aim_limb"
POLICY_HEAD_LOOKAT = "head_look_at"
POLICY_FINGER = "finger_neutral"
POLICY_WEAPON_BLADE = "weapon_blade_align"
POLICY_WEAPON_HANDS = "weapon_hand_transfer"
POLICY_ARM_HEIGHT = "arm_height_compensation"
POLICY_SPINE_HEIGHT = "spine_head_height_compensation"
POLICY_FOOT_IK = "rider_foot_ik"
POLICY_LR_SWAP = "lr_mirror_swap"
POLICY_GRAFT = "graft_part_drive"


class TransferError(ValueError):
    """A transfer input violates a declared precondition."""


# --- matrix helpers (row-vector: a point transforms as ``p @ R``) ------------

def row_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Elementwise row-matrix product ``a @ b`` for ``(..., 3, 3)`` arrays."""
    return np.einsum("...ij,...jk->...ik", np.asarray(a, dtype=np.float64),
                     np.asarray(b, dtype=np.float64))


def row_point(point, rots: np.ndarray) -> np.ndarray:
    """Row point transform ``point @ R`` for a single point and ``(F, 3, 3)`` rots.

    ``point`` is a single 3-vector (row-space coordinates).  ``R.T @ point`` is
    the *column*-vector spelling of the same number; this helper states the row
    orientation once so the two are never interchanged.
    """
    p = np.asarray(point, dtype=np.float64).reshape(3)
    return np.einsum("i,fij->fj", p, np.asarray(rots, dtype=np.float64))


def row_point_inv(point, rots: np.ndarray) -> np.ndarray:
    """``point @ inv(R)`` — the row transform into the rest/parent frame."""
    return row_point(point, np.linalg.inv(np.asarray(rots, dtype=np.float64)))


# --- quaternion / swing-twist helpers  ------------
# Quaternions are ``(x, y, z, w)`` -- the repository convention
# (``npz_to_bsa.py:43-44``).  ``swing_twist`` is the canonical decomposition
# ``rotation = swing * twist`` with the documented 180-degree singularity:
#   https://stackoverflow.com/questions/3684269/component-of-a-quaternion-rotation-around-an-axis
#   https://github.com/bitshifter/glam-rs/issues/536
#   https://www.euclideanspace.com/maths/geometry/rotations/for/decomposition
#   https://arxiv.org/abs/1506.05481

#: A swing at/over this angle is the decomposition's singularity; the aim policy
#: degrades to the ordinary operator there and says so in the report.
SWING_TWIST_SINGULARITY_DEG = 175.0


def quat_mul(a, b) -> np.ndarray:
    """Hamilton product of two ``(x, y, z, w)`` quaternions."""
    ax, ay, az, aw = (float(v) for v in a)
    bx, by, bz, bw = (float(v) for v in b)
    return np.array([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ])


def quat_conj(q) -> np.ndarray:
    """Conjugate of ``(x, y, z, w)`` (inverse for unit quaternions)."""
    x, y, z, w = (float(v) for v in q)
    return np.array([-x, -y, -z, w])


def quat_to_mat(q) -> np.ndarray:
    """``(x, y, z, w)`` -> column-vector ``3x3`` rotation."""
    x, y, z, w = (float(v) for v in q)
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        return np.eye(3)
    s = 2.0 / n
    return np.array([
        [1.0 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
        [s * (x * y + z * w), 1.0 - s * (x * x + z * z), s * (y * z - x * w)],
        [s * (x * z - y * w), s * (y * z + x * w), 1.0 - s * (x * x + y * y)],
    ])


def mat_to_quat(m) -> np.ndarray:
    """Column-vector ``3x3`` -> ``(x, y, z, w)``; inverse of :func:`quat_to_mat`."""
    m = np.asarray(m, dtype=np.float64)
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0])
    return np.array([x / n, y / n, z / n, w / n])


def swing_twist(q, axis) -> Tuple[np.ndarray, np.ndarray]:
    """Decompose ``q`` about unit ``axis`` into ``(twist, swing)``.

    ``q == swing * twist`` (order matters).  A swing at/over
    ``SWING_TWIST_SINGULARITY_DEG`` is the documented singularity; the caller
    decides how to degrade.
    """
    x, y, z, w = (float(v) for v in q)
    a = np.asarray(axis, dtype=np.float64)
    a = a / (np.linalg.norm(a) + 1e-12)
    ra = np.array([x, y, z])
    dot = float(np.dot(ra, a))
    p = dot * a
    twist = np.array([p[0], p[1], p[2], w])
    n = float(np.linalg.norm(twist))
    if n < 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0]), np.asarray(q, dtype=np.float64)
    twist = twist / n
    if dot < 0.0:
        twist = -twist
    return twist, quat_mul(q, quat_conj(twist))


def swing_angle_deg(q) -> float:
    """Rotation angle (degrees) of the swing part of ``q`` about its own axis."""
    _t, sw = swing_twist(q, (1.0, 0.0, 0.0))  # axis only shapes the split
    w = float(np.clip(abs(sw[3]), -1.0, 1.0))
    return math.degrees(2.0 * math.acos(w))


# --- the ordinary transfer operator ----------------------------------------

def ordinary_delta(s_rest_rot: np.ndarray, s_anim_rot: np.ndarray) -> np.ndarray:
    """Source bind-relative world deformation ``inv(S_rest) @ S_anim`` (row).

    ``s_rest_rot`` is a single ``(3, 3)`` row rotation; ``s_anim_rot`` is
    ``(F, 3, 3)`` (or ``(3, 3)``).
    """
    inv_rest = np.linalg.inv(np.asarray(s_rest_rot, dtype=np.float64))
    return row_mul(np.broadcast_to(inv_rest[None], np.shape(s_anim_rot)[:-2] + (3, 3)),
                   s_anim_rot)


def ordinary_operator(t_rest_rot: np.ndarray, s_rest_rot: np.ndarray) -> np.ndarray:
    """Per-bone constant ``T_rest @ inv(S_rest)`` of the reviewed policy.

    Frame-independent, so callers compute it once per mapped bone and apply it
    to every frame (``apply_operator``).
    """
    return row_mul(t_rest_rot, np.linalg.inv(np.asarray(s_rest_rot, dtype=np.float64)))


def ordinary_world_rotations(t_rest_rot: np.ndarray, s_rest_rot: np.ndarray,
                             s_anim_rot: np.ndarray) -> np.ndarray:
    """``T_f = T_rest @ inv(S_rest) @ S_f`` for a whole clip (row).

    This is the authoritative ordinary policy (see module docstring).  The
    result for a frame where ``S_f == S_rest`` is exactly ``T_rest``; for a
    same-rig frame it is exactly ``S_f``.  Neither of those identifies the
    operator — use the noncommuting/reframe fixtures.
    """
    op = ordinary_operator(t_rest_rot, s_rest_rot)
    return row_mul(np.broadcast_to(op[None], np.shape(s_anim_rot)[:-2] + (3, 3)),
                   np.asarray(s_anim_rot, dtype=np.float64))


# --- root point proxy (M2: orientation already ``p @ R``; the inverse is added)

def root_proxy_displacement(s_rest_rot: np.ndarray, s_rest_pos: np.ndarray,
                            s_wrot: np.ndarray, s_wpos: np.ndarray,
                            target_rest_root: np.ndarray,
                            scale: float) -> Tuple[np.ndarray, np.ndarray]:
    """Row point-proxy world displacement for the target root (row, M2).

    Returns ``(disp, x_local)`` where ``disp`` is ``(F, 3)`` in source/world
    units scaled by ``scale`` and ``x_local`` is the target rest root expressed
    in the source rest root frame.

    Construction::

        a          = target_rest_root / scale
        x_local    = (a - p_s0) @ inv(R_s0)
        x_world(f) = x_local @ R_sf + p_sf
        disp(f)    = (x_world(f) - a) * scale

    The point transform is ``p @ R`` (row).  ``research/... M2`` notes that the
    previous production code already had that orientation (``R.T @ x`` equals
    ``x @ R`` identically) but applied ``R`` where the derivation requires
    ``inv(R)``; only the inverse is corrected here.
    """
    f_count = np.shape(s_wrot)[0]
    a = np.asarray(target_rest_root, dtype=np.float64).reshape(3) / float(scale)
    x_local = row_point_inv(a - np.asarray(s_rest_pos, dtype=np.float64).reshape(3),
                            np.asarray(s_rest_rot, dtype=np.float64)[None])[0]
    x_world = row_point(x_local, s_wrot) + np.asarray(s_wpos, dtype=np.float64)
    if x_world.shape != (f_count, 3):
        raise TransferError(
            f"root proxy produced shape {x_world.shape}, expected {(f_count, 3)}")
    disp = (x_world - a[None, :]) * float(scale)
    return disp, x_local


# --- policy reporting -------------------------------------------------------

@dataclass(frozen=True)
class PolicyRecord:
    """One declared policy's outcome for one run (M2: no silent axis assumptions)."""

    name: str
    fired: bool
    precondition: str
    detail: str
    bones: Tuple[int, ...] = ()


@dataclass
class PolicyReport:
    """Collects every :class:`PolicyRecord` emitted by one ``_retarget`` run."""

    version: str = TRANSFER_VERSION
    records: List[PolicyRecord] = field(default_factory=list)

    def add(self, name: str, fired: bool, precondition: str, detail: str,
            bones: Iterable[int] = ()) -> PolicyRecord:
        rec = PolicyRecord(name=name, fired=bool(fired), precondition=precondition,
                           detail=detail, bones=tuple(int(b) for b in bones))
        self.records.append(rec)
        return rec

    def get(self, name: str) -> Optional[PolicyRecord]:
        for rec in self.records:
            if rec.name == name:
                return rec
        return None

    def fired_names(self) -> List[str]:
        return [r.name for r in self.records if r.fired]

    def lines(self) -> List[str]:
        out = []
        for rec in self.records:
            mark = "fired" if rec.fired else "not-fired"
            out.append(f"{rec.name}: {mark} [{rec.precondition}] {rec.detail}")
        return out

    def by_name(self) -> Dict[str, PolicyRecord]:
        return {r.name: r for r in self.records}
