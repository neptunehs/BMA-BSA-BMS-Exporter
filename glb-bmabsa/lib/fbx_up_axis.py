"""FBX up-axis normalization (shared by fbx_to_bma and npz_to_bsa).

Extracted 2026-09-19 from ``fbx_to_bma.py`` so the FBX->BMA side and the
FBX-target side of npz_to_bsa use ONE implementation. Contract + evidence:
`` "FBX up-axis 归一".

Background: some auto-rig exporters (Hunyuan3D / SkinTokens) declare
``GlobalSettings UpAxis=1 (Y)`` while the actual geometry/bind data is Z-up.
``fbx_reader`` is "native, no axis conversion", so the pipeline must detect and
rotate up->Y before the existing Ry180 conjugation.
"""
from __future__ import annotations


def up_to_y_matrix(axis: str):
    """3x3 rotation taking ``axis``-up geometry to Y-up.

 z: (x,y,z)->(x,z,-y) (Rx-90). x: (x,y,z)->(-y,x,z) (Rz+90, +X->+Y).
 y/other: identity. Imported lazily-free (numpy only).
 """
    import numpy as _np
    if axis == "z":
        return _np.array([[1.0, 0.0, 0.0],
                          [0.0, 0.0, 1.0],
                          [0.0, -1.0, 0.0]])
    if axis == "x":
        return _np.array([[0.0, -1.0, 0.0],
                          [1.0, 0.0, 0.0],
                          [0.0, 0.0, 1.0]])
    return _np.eye(3)


def detect_up_axis(mesh, skeleton) -> str:
    """Deterministic FBX up-axis detection (no tuning).

 **2026-09-26 rewrite **.
 Primary signal (name-free): the axis where the SKELETON bbox best matches the
 MESH bbox — ``argmin_a ( |skel.min_a - mesh.min_a| + |skel.max_a - mesh.max_a| )
 / mesh_span_a``. On the up axis the skeleton (feet→head) touches the mesh at
 both ends; on a lateral axis (arm span) the skeleton falls short of the mesh
 tips (hands/fingers/weapon). This fixes posed/asymmetric models where the old
 limb-descent sum is polluted by arms (Mutant.fbx: old "x" → new "y"; Maria
 "y" and bowman "z" unchanged — 12/12 real FBX).

 Fallbacks:
 * no mesh (skeleton-only callers/tests): the old limb-descent sum, with the
 skeleton-root connection skipped (2026-09-19 fix).
 * no skeleton (mesh-only, e.g. OBJ): the largest mesh span — **ambiguous by
 nature** (a mesh has no up); prefer an explicit ``--up-axis``.
 """
    import numpy as _np

    _has_mesh = mesh is not None and getattr(mesh, "positions", None) is not None
    _P = _np.asarray(mesh.positions, dtype=float) if _has_mesh else None
    if _P is not None and _P.size == 0:
        _P = None

    if skeleton is None or len(skeleton.bones) < 2:
        if _P is not None:
            return "xyz"[int(_np.argmax(_P.max(0) - _P.min(0)))]
        return "y"

    heads = _np.array([b.head for b in skeleton.bones], dtype=float)

    # Primary: skeleton-vs-mesh bbox alignment (relative, span-normalized).
    if _P is not None:
        span = _P.max(0) - _P.min(0)
        gap = (_np.abs(heads.min(0) - _P.min(0))
               + _np.abs(heads.max(0) - _P.max(0)))
        rel = _np.where(span > 1e-9, gap / _np.maximum(span, 1e-9), _np.inf)
        return "xyz"[int(_np.argmin(rel))]

    # Fallback (skeleton only): limb-descent sum, skipping the root edge.
    D = _np.zeros(3)
    for b, bone in enumerate(skeleton.bones):
        p = int(bone.parent_idx)
        if not (0 <= p < len(skeleton.bones)):
            continue
        # Skip the skeleton-root connection (root bone = parent_idx == -1).
        if int(skeleton.bones[p].parent_idx) == -1:
            continue
        D += heads[p] - heads[b]
    a = int(_np.argmax(D))
    return "xyz"[a] if D[a] > 1e-6 else "y"


def apply_up_axis(mesh, skeleton, axis: str) -> None:
    """Rotate mesh positions/normals + skeleton world binds/heads to Y-up."""
    import numpy as _np
    if axis == "y":
        return
    R = up_to_y_matrix(axis)
    mesh.positions = [tuple(R @ _np.array(p, dtype=float)) for p in mesh.positions]
    mesh.normals = [tuple(R @ _np.array(n, dtype=float)) for n in mesh.normals]
    for bone in skeleton.bones:
        m = list(bone.bind_matrix_world)
        rot = R @ _np.array([[m[0], m[1], m[2]],
                             [m[4], m[5], m[6]],
                             [m[8], m[9], m[10]]])
        t = R @ _np.array([m[3], m[7], m[11]])
        bone.bind_matrix_world = [
            rot[0, 0], rot[0, 1], rot[0, 2], t[0],
            rot[1, 0], rot[1, 1], rot[1, 2], t[1],
            rot[2, 0], rot[2, 1], rot[2, 2], t[2],
            m[12], m[13], m[14], m[15],
        ]
        bone.head = tuple(R @ _np.array(bone.head, dtype=float))
        bone.tail = tuple(R @ _np.array(bone.tail, dtype=float))
