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

    z: (x,y,z)->(x,z,-y) (Rx-90).  x: (x,y,z)->(-y,x,z) (Rz+90, +X->+Y).
    y/other: identity.  Imported lazily-free (numpy only).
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

    Limb-descent sum: for every bone, ``head[parent] - head[child]`` accumulates
    along the axis the limbs descend; the largest positive axis is "up" (legs
    and arms point down for every creature). Y-up (Mixamo) -> "y",
    Z-up (Hunyuan / Blender Z-up export) -> "z".

    ``mesh`` is accepted for signature parity (mesh fallback when no skeleton is
    not currently needed) and is unused.

    **2026-09-19 correction**: the connection from the skeleton ROOT bone
    (parent's own ``parent_idx == -1``) is SKIPPED. The root sits at the floor/
    origin, so its edge is not a limb and biases the sum. For
    ``20260908215843_ba08abec.fbx`` it contributed -99.95 to Z and cancelled the
    leg descent (D=(-0.89,+22.18,+5.48) -> wrongly "y"); skipping it gives
    D=(-0.61,+22.75,+105.44) -> "z". Maria.fbx (true Y-up) is "y" either way.
    """
    import numpy as _np
    if skeleton is None or len(skeleton.bones) < 2:
        return "y"
    heads = _np.array([b.head for b in skeleton.bones], dtype=float)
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
