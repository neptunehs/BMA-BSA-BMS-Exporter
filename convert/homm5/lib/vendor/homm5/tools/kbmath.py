"""Math shared by the HoMM5 → KB converters.

Conventions, all of them decided by measurement (notes/01-formats.md §5) and
verified numerically by `verify_palette.py`:

  * Granny stores rows-vector transforms: `world = local . parentWorld`, the
    translation in the LAST row, quaternion components (x, y, z, w).
  * The axis map into KB is the reflection `M = (x, y, z) -> (x, z, y)`
    (det = -1). A transform changes basis by conjugation, `L' = M·L·M`, and a
    point by `v' = M·v`.
  * KB stores `bind = inv(world_bind)` as 16 floats, row-vector layout, the
    translation in [12..14], and its rotation block is the COLUMN-vector world
    rotation (bma-format.md "绑定矩阵格式"; verified because `bind · world = I`).
  * The engine builds each frame's local from the stored quaternion as
    `q2m(q)^T` (bma-format.md, sub_69A410 Pass 1), so the value to store is the
    source's column-vector local quaternion.
"""

from __future__ import annotations

import math

# The axis map, as a function and as a 3x3.
M3 = ((1.0, 0.0, 0.0),
      (0.0, 0.0, 1.0),
      (0.0, 1.0, 0.0))


def map_vec(v):
    """(x, y, z) -> (x, z, y).  No scaling: KB manages model size itself
    (spec move-root-continuity.md 3.2.2.4)."""
    return (v[0], v[2], v[1])


def mat_mul(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3))
                 for i in range(3))


def mat_vec(a, v):
    return tuple(sum(a[i][k] * v[k] for k in range(3)) for i in range(3))


def mat_transpose(a):
    return tuple(tuple(a[j][i] for j in range(3)) for i in range(3))


def conjugate(a):
    """M · a · M -- the basis change of a 3x3 under the axis map."""
    return mat_mul(mat_mul(M3, a), M3)


def quat_to_mat(q):
    """Quaternion (x, y, z, w) -> COLUMN-vector rotation matrix (v' = R v)."""
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    x, y, z, w = x / n, y / n, z / n, w / n
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


def mat_to_quat(m):
    """Column-vector rotation matrix -> quaternion (x, y, z, w)."""
    tr = m[0][0] + m[1][1] + m[2][2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2][1] - m[1][2]) / s
        y = (m[0][2] - m[2][0]) / s
        z = (m[1][0] - m[0][1]) / s
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = math.sqrt(1.0 + m[0][0] - m[1][1] - m[2][2]) * 2.0
        w = (m[2][1] - m[1][2]) / s
        x = 0.25 * s
        y = (m[0][1] + m[1][0]) / s
        z = (m[0][2] + m[2][0]) / s
    elif m[1][1] > m[2][2]:
        s = math.sqrt(1.0 + m[1][1] - m[0][0] - m[2][2]) * 2.0
        w = (m[0][2] - m[2][0]) / s
        x = (m[0][1] + m[1][0]) / s
        y = 0.25 * s
        z = (m[1][2] + m[2][1]) / s
    else:
        s = math.sqrt(1.0 + m[2][2] - m[0][0] - m[1][1]) * 2.0
        w = (m[1][0] - m[0][1]) / s
        x = (m[0][2] + m[2][0]) / s
        y = (m[1][2] + m[2][1]) / s
        z = 0.25 * s
    return normalize_quat((x, y, z, w))


def normalize_quat(q):
    n = math.sqrt(sum(c * c for c in q))
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return tuple(c / n for c in q)


def compose_matrices(mats, parents):
    """Row-vector world composition: world[i] = local[i] . world[parent[i]].

    `mats[i]` is (R3x3_row, t3) with the translation in the last ROW, which is
    Granny's convention. Returns a list of (R_row, t) world transforms.
    """
    n = len(mats)
    world = [None] * n
    # parents are expected to be acyclic; guard anyway
    for i in range(n):
        if world[i] is not None:
            continue
        chain = []
        j = i
        guard = 0
        while j != -1 and world[j] is None and guard < n + 8:
            chain.append(j)
            j = parents[j] if parents[j] is not None else -1
            guard += 1
        for k in reversed(chain):
            r, t = mats[k]
            p = parents[k] if parents[k] is not None else -1
            if p == -1 or world[p] is None:
                world[k] = (r, t)
            else:
                pr, pt = world[p]
                # row-vector: R = R_local . R_parent ; t = t_local . R_parent + t_parent
                world[k] = (mat_mul(r, pr), tuple(
                    sum(t[c] * pr[c][j] for c in range(3)) + pt[j]
                    for j in range(3)))
    return world


def invert_world(r_row, t):
    """Row-vector inverse: (R, t)^-1 = (R^T, -t . R^T)."""
    rt = mat_transpose(r_row)
    return rt, tuple(-sum(t[c] * rt[c][j] for c in range(3)) for j in range(3))


def kb_bind_matrix(r_col_world, t_world):
    """KB bind (16 floats) from the world bind in COLUMN-vector rotation form.

    bind = [R_wb | tb] with the translation in the last row, where the rotation
    block is the world's COLUMN-vector rotation and

        tb_i = -Σ_j R_wb[j][i] · T[j]           (column dots)

    — verified two ways: bma-format.md "绑定矩阵格式" (2026-07-31 correction,
    column-dots not row-dots) and the in-game-verified FBX pipeline, which reads
    the translation as `-(cm[0]*cm[3] + cm[4]*cm[7] + cm[8]*cm[11])`
    (scripts/fbx_to_bma.py:230-232), i.e. column 0 of the column-vector world
    matrix. That also makes `bind · world = I` hold, which is what
    tools/verify_conventions.py measures.
    """
    r = r_col_world
    tx, ty, tz = (t_world[0], t_world[1], t_world[2])
    ix = -(r[0][0] * tx + r[1][0] * ty + r[2][0] * tz)
    iy = -(r[0][1] * tx + r[1][1] * ty + r[2][1] * tz)
    iz = -(r[0][2] * tx + r[1][2] * ty + r[2][2] * tz)
    return [r[0][0], r[0][1], r[0][2], 0.0,
            r[1][0], r[1][1], r[1][2], 0.0,
            r[2][0], r[2][1], r[2][2], 0.0,
            ix, iy, iz, 1.0]


def engine_local_matrix(quat, pos):
    """The engine's per-frame local (bma-format.md): 3x3 = q2m(q)^T, row 3 = pos."""
    r_row = mat_transpose(quat_to_mat(quat))
    return r_row, tuple(pos)


def pack_weights_u8(w4):
    """4 floats -> packed DWORD of 4 x u8 lanes summing to 255 (0 stays 0)."""
    total = sum(w4)
    if total <= 1e-6:
        return 0
    lanes = [int(round(w / total * 255.0)) for w in w4]
    diff = 255 - sum(lanes)
    if diff:
        # give the remainder to the heaviest lane so the sum is exactly 255
        heaviest = max(range(4), key=lambda i: (lanes[i], -i))
        lanes[heaviest] += diff
    lanes = [min(255, max(0, v)) for v in lanes]
    out = 0
    for i, v in enumerate(lanes):
        out |= (v & 0xFF) << (8 * i)
    return out


def topo_order(parents):
    """Parent-before-child order, stable. KB reads local_410[parent] unguarded."""
    n = len(parents)
    order = []
    state = [0] * n

    def visit(i, depth=0):
        if i < 0 or i >= n or state[i] or depth > 4096:
            return
        state[i] = 1
        p = parents[i]
        if p is not None and 0 <= p < n and p != i:
            visit(p, depth + 1)
        state[i] = 2
        order.append(i)

    for i in range(n):
        visit(i)
    return order
