#!/usr/bin/env python3
"""Matrix helpers for the KB autorig core.

Two conventions are kept explicitly apart:

* **row-vector engine space** -- mathematical row-major matrices with the
  translation in row 3, composed as ``W_child = L_child @ W_parent``.  This is
  the layout of a raw BMA bind matrix (see the format notes).
* **column-vector glTF space** -- matrices with the translation in the last
  column, composed as ``World = Parent @ Local``.

Mixing the two silently transposes every transform, so callers must name the
convention they use.  No function here guesses.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import numpy as np

# Engine/art axis convention for the ordinary verified branch (design §3).
C_MATRIX = np.array([[-1.0, 0.0, 0.0],
                     [0.0, 1.0, 0.0],
                     [0.0, 0.0, -1.0]], dtype=np.float64)

IDENTITY4 = np.eye(4, dtype=np.float64)


# ── row-vector (engine) helpers ─────────────────────────────────────


def bind_from_flat(flat: Sequence[float]) -> np.ndarray:
    """Reshape a 16-float raw BMA bind (consecutive rows) into a 4×4 matrix."""
    arr = np.asarray(flat, dtype=np.float64)
    if arr.size != 16:
        raise ValueError(f"bind matrix needs 16 floats, got {arr.size}")
    return arr.reshape(4, 4)


def row_mat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Row-vector composition ``a @ b`` (standard matrix product)."""
    return np.asarray(a, dtype=np.float64) @ np.asarray(b, dtype=np.float64)


def row_apply_point(m: np.ndarray, p: Sequence[float]) -> Tuple[float, float, float]:
    """Apply a row-vector matrix to a point: ``p' = p @ M`` (affine)."""
    m = np.asarray(m, dtype=np.float64)
    v = np.array([p[0], p[1], p[2], 1.0], dtype=np.float64)
    out = v @ m
    return (float(out[0]), float(out[1]), float(out[2]))


def row_invert_affine(m: np.ndarray) -> Optional[np.ndarray]:
    """Invert a 4×4 row-vector matrix, or ``None`` when singular/non-finite."""
    m = np.asarray(m, dtype=np.float64)
    if m.shape != (4, 4) or not np.all(np.isfinite(m)):
        return None
    try:
        inv = np.linalg.inv(m)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(inv)):
        return None
    return inv


def row_pivot(m: np.ndarray) -> Optional[Tuple[float, float, float]]:
    """Translation of a row-vector matrix (last row), or ``None`` if unusable."""
    m = np.asarray(m, dtype=np.float64)
    if m.shape != (4, 4) or not np.all(np.isfinite(m)):
        return None
    return (float(m[3, 0]), float(m[3, 1]), float(m[3, 2]))


def bind_pivot(bind: np.ndarray) -> Optional[Tuple[float, float, float]]:
    """Actual bind pivot = ``inv(bind)[3, :3]`` (last ROW).

    ``inv(bind)[:3, 3]`` is the wrong (last-column) extraction for a raw engine
    bind and must not be used here.
    """
    world = row_invert_affine(bind)
    if world is None:
        return None
    return row_pivot(world)


def bind_condition(bind: np.ndarray) -> float:
    """Condition number of a bind matrix (``inf`` when unusable)."""
    m = np.asarray(bind, dtype=np.float64)
    if m.shape != (4, 4) or not np.all(np.isfinite(m)):
        return float("inf")
    try:
        return float(np.linalg.cond(m))
    except np.linalg.LinAlgError:
        return float("inf")


def is_valid_bind(bind: np.ndarray, det_eps: float = 1e-12) -> bool:
    """A bind is usable only if finite, non-singular and invertible."""
    m = np.asarray(bind, dtype=np.float64)
    if m.shape != (4, 4) or not np.all(np.isfinite(m)):
        return False
    if abs(float(np.linalg.det(m))) < det_eps:
        return False
    return row_invert_affine(m) is not None


# ── column-vector (glTF) helpers ────────────────────────────────────


def col_local_from_worlds(world: np.ndarray,
                          parent: int) -> np.ndarray:
    """Local child transform from a column-vector world pair.

    ``Local = inverse(World_parent) @ World_child`` for ``parent >= 0``;
    a root returns its own world unchanged.
    """
    world = np.asarray(world, dtype=np.float64)
    if parent < 0:
        return world.copy()
    return np.linalg.inv(world[parent]) @ world


def col_world_from_locals(locals_: Sequence[np.ndarray],
                          parents: Sequence[int]) -> List[np.ndarray]:
    """Compose column-vector worlds from locals in any parent order.

    ``world[i] = world[parent] @ local[i]`` (root: ``world[i] = local[i]``).
    Uses memoized recursion so arbitrary bone ordering is accepted; a parent
    cycle raises ``ValueError``.
    """
    n = len(locals_)
    if len(parents) != n:
        raise ValueError(f"parents length {len(parents)} != locals {n}")
    worlds: List[Optional[np.ndarray]] = [None] * n

    def build(i: int, stack: Tuple[int, ...]) -> np.ndarray:
        if worlds[i] is not None:
            return worlds[i]
        if i in stack:
            raise ValueError(f"parent cycle through bone {i}")
        p = int(parents[i])
        local = np.asarray(locals_[i], dtype=np.float64)
        if p < 0:
            w = local.copy()
        elif p >= n:
            raise ValueError(f"parent {p} of bone {i} out of range")
        else:
            w = build(p, stack + (i,)) @ local
        worlds[i] = w
        return w

    return [build(i, ()) for i in range(n)]


def col_translation(m: np.ndarray) -> Tuple[float, float, float]:
    m = np.asarray(m, dtype=np.float64)
    return (float(m[0, 3]), float(m[1, 3]), float(m[2, 3]))


def col_upper3_det(world_col_major_flat: Sequence[float]) -> float:
    """Determinant of the upper 3×3 of a glTF column-major 16-float matrix."""
    m = world_col_major_flat
    a, b, c = m[0], m[4], m[8]
    d, e, f = m[1], m[5], m[9]
    g, h, i = m[2], m[6], m[10]
    return float(a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g))


# ── engine <-> art conversions (ordinary branch) ────────────────────


def engine_row_rot_from_art_col(rot_col: np.ndarray) -> np.ndarray:
    """``R_engine_row = C @ R_art_column.T @ C``."""
    r = np.asarray(rot_col, dtype=np.float64)
    return C_MATRIX @ r.T @ C_MATRIX


def art_col_rot_from_engine_row(rot_row: np.ndarray) -> np.ndarray:
    """``R_art_column = C @ R_engine_row.T @ C``."""
    r = np.asarray(rot_row, dtype=np.float64)
    return C_MATRIX @ r.T @ C_MATRIX


def engine_point_from_art(p_art: Sequence[float], game_scale: float) -> Tuple[float, float, float]:
    """``p_engine = (C @ p_art) / g``."""
    p = C_MATRIX @ np.asarray(p_art, dtype=np.float64)
    return (float(p[0] / game_scale), float(p[1] / game_scale),
            float(p[2] / game_scale))


def art_point_from_engine(p_engine: Sequence[float], game_scale: float) -> Tuple[float, float, float]:
    """``p_art = g * C @ p_engine`` (``C`` is its own inverse)."""
    p = C_MATRIX @ np.asarray(p_engine, dtype=np.float64)
    return (float(game_scale * p[0]), float(game_scale * p[1]),
            float(game_scale * p[2]))
