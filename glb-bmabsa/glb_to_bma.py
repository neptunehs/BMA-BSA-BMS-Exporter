#!/usr/bin/env python3
"""
GLB/glTF → BMA Converter — pure stdlib Python, no Blender, no FBX.

Reads skinned GLB/glTF files and produces King's Bounty: Crossworlds
``.bma`` files, mirroring ``fbx_to_bma.py`` production conventions EXACTLY.

Usage:
    python scripts/glb_to_bma.py input.glb output.bma [options]

Options:
    --flip-v               Flip V texture coordinate (debug only; glTF V=0
                           is already at the top = game convention, so the
                           default False is correct).
    --no-partition         Disable multi-group body-region partitioning.
    --vfmt {3,7}           Vertex format (default: 3 = 24 B/vert).
    --game-scale N         Game scale divisor (default 0.75 — glTF is
                           METRES; FBX path uses cm with game_scale=75, and
                           1 m = 100 cm, so 75/100 = 0.75 gives identical
                           game units).
    --tex-specular NAME    Override specular texture name.
    --tex-env NAME         Override env cubemap texture name (default
                           cubenv_glass.dds).
    --env-top N            Generated env cubemap top brightness 0-255
                           (default: 166 ~0.65).
    --env-bottom N         Generated env cubemap bottom brightness 0-255
                           (default: 89 ~0.35).
    --game-material-json PATH
                           Read material params from PATH (sidecar JSON written
                           by bma_to_glb --game-material-json) instead of the
                           GLB material extras.  Survives a Blender round-trip
                           (Blender drops GLB extras on import/export).
    --reorder-to BMA       Original .bma whose bone order the output BMA
                           must match.  After writing, compare normalized
                           bone-name sequences; on mismatch reorder the
                           output skeleton + group bone_remap in place
                           (bma_reorder_bones) so the output pairs with the
                           ORIGINAL BSA (the runtime pairs bind and world
                           matrices by bone index).

Conventions mirrored from the FBX path (forward GLB production conventions):
  - Vertex/normal Ry180 + game_scale: ``(-x/gs, y/gs, -z/gs)``
    (same as fbx_to_bma.build_obj_data).
  - Bind = Ry180-conjugated inverse bind: glTF IBM IS inv(worldBindMatrix),
    so ``bind' = R·IBM·R`` — conjugate the IBM directly, NO second inversion.
    glTF MAT4 is column-major; converted to the pipeline's row-major layout
    with T at [3,7,11] (the 4x4 transpose, see _gltf_mat4_to_row_major).
  - 3 dummy bones prepended (Scene Root / rootdummy / bone01), vertex bone
    indices shifted +3 (fbx_to_bma.add_dummy_bones).
  - weld_mesh dedup by exact attribute tuple (fbx_to_bma.weld_mesh).
  - Bone names normalized (Mixamo + mesh2motion-style) so
    bma_writer._patch_bone_flags can assign left/right flags
    (see ``_normalize_mesh2motion_name`` below for the mapping rules).
  - JOINTS_0 = global bone indices (direct use); WEIGHTS_0 floats ×255.
  - Textures: glTF image → PNG bytes → DXT1 (<model>_diff.dds /
    <model>_mask_spec.dds); k_diffuse (6 entries) when no specular,
    k_specularenvspecmask (11 entries) when specular present.
  - UV V: glTF V=0 at top (D3D convention) → NO flip (flip_v=False).

Implementation strategy: REUSE the verified FBX-path functions
(skeleton_to_bone_list, add_dummy_bones, weld_mesh, build_obj_data,
build_alpha_json, compute_mainscale) by constructing the same
FBXMeshData / FBXSkinData / FBXSkeleton data structures from glTF data.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
from typing import Any, Dict, List, Optional, Tuple

# Add scripts/ to path so we can import bma_writer, fbx_to_bma, glb_reader
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bma_writer import write_bma, _patch_bone_flags
from glb_reader import (
    GlbError,
    read_glb,
    read_acc,
    read_image_bytes,
    image_name,
)
from fbx_reader.fbx_interpreter import (
    FBXBone,
    FBXSkeleton,
    FBXMeshData,
    FBXSkinData,
)

# Reuse the FBX path's production helpers verbatim (convention parity).
from fbx_to_bma import (
    _conjugate_world_bind,
    _normalize_bone_name,
    weld_mesh,
    build_obj_data,
    build_alpha_json,
    compute_mainscale,
    verify_data_consistency,
    export_embedded_textures,
)

# Bone-order restore: reorder the written BMA to an original BMA's bone
# order when --reorder-to is given (Blender re-exports joints in a
# different order; the runtime pairs bind and world matrices by index).
from bma_reorder_bones import bone_order_matches, reorder_bma


# ── Bone name mapping (mesh2motion-style) ───────────────────────────


def _normalize_mesh2motion_name(name: str) -> str:
    """Normalize mesh2motion / Mixamo-style bone names to pipeline patterns.

    The pipeline's ``_patch_bone_flags`` recognises exact ``L UpperArm`` /
    ``L Thigh`` / ``R UpperArm`` / ``R Thigh`` suffixes plus ``Left*`` /
    ``Right*`` prefixes for left/right affinity flags.  mesh2motion exports
    ``upperarm_l`` / ``thigh_l`` / ``spine_01`` etc., which match neither.

    Bone-name mapping rules:
      - ``upperarm_l`` / ``upperarm_r`` → ``L UpperArm`` / ``R UpperArm``
        (exact pipeline names → correct 0x07/0x13 flags)
      - ``thigh_l`` / ``thigh_r`` → ``L Thigh`` / ``R Thigh``
      - generic ``<base>_l`` / ``<base>_r`` → ``L <Base>`` / ``R <Base>``
        (hand_l → L Hand, lowerarm_l → L LowerArm, calf_l → L Calf, ...)
      - Mixamo ``LeftArm`` / ``RightArm`` etc. are handled by the existing
        ``_normalize_bone_name`` in fbx_to_bma.
    """
    # First apply the Mixamo renames (fbx_to_bma) — harmless for others.
    name = _normalize_bone_name(name)

    lower = name.lower()
    # mesh2motion uses trailing _l / _r (lowercase)
    if lower.endswith("_l") or lower.endswith("_r"):
        base = name[:-2]
        side = name[-1].upper()  # 'L' or 'R'
        if not base:
            return name
        # Special exact pipeline names (for _patch_bone_flags 0x07/0x13)
        if base.lower() == "upperarm":
            return f"{side} UpperArm"
        if base.lower() == "thigh":
            return f"{side} Thigh"
        # Generic: capitalize base → "L LowerArm" style
        cap = base[0].upper() + base[1:] if base else base
        return f"{side} {cap}"
    return name


# ── Matrix helpers ─────────────────────────────────────────────────


def _mat4_inv(m: List[float]) -> List[float]:
    """Invert a 4x4 matrix (row-major 16 floats). Pure stdlib.

    General affine inverse via adjugate; falls back to identity on
    singular input.  Used to recover the forward world bind from the
    glTF inverse bind matrix: ``wb = inv(IBM)``.
    """
    a = m
    # Cofactors (standard adjugate method, verified against numpy)
    b00 = a[5]*a[10]*a[15] + a[6]*a[11]*a[13] + a[7]*a[9]*a[14] - a[5]*a[11]*a[14] - a[6]*a[9]*a[15] - a[7]*a[10]*a[13]
    b01 = a[1]*a[11]*a[14] + a[2]*a[9]*a[15] + a[3]*a[10]*a[13] - a[1]*a[10]*a[15] - a[2]*a[11]*a[13] - a[3]*a[9]*a[14]
    b02 = a[1]*a[6]*a[15] + a[2]*a[7]*a[13] + a[3]*a[5]*a[14] - a[1]*a[7]*a[14] - a[2]*a[5]*a[15] - a[3]*a[6]*a[13]
    b03 = a[1]*a[7]*a[10] + a[2]*a[5]*a[11] + a[3]*a[6]*a[9] - a[1]*a[6]*a[11] - a[2]*a[7]*a[9] - a[3]*a[5]*a[10]
    b10 = a[4]*a[11]*a[14] + a[6]*a[8]*a[15] + a[7]*a[10]*a[12] - a[4]*a[10]*a[15] - a[6]*a[11]*a[12] - a[7]*a[8]*a[14]
    b11 = a[0]*a[10]*a[15] + a[2]*a[11]*a[12] + a[3]*a[8]*a[14] - a[0]*a[11]*a[14] - a[2]*a[8]*a[15] - a[3]*a[10]*a[12]
    b12 = a[0]*a[7]*a[14] + a[2]*a[4]*a[15] + a[3]*a[6]*a[12] - a[0]*a[6]*a[15] - a[2]*a[7]*a[12] - a[3]*a[4]*a[14]
    b13 = a[0]*a[6]*a[11] + a[2]*a[7]*a[8] + a[3]*a[4]*a[10] - a[0]*a[7]*a[10] - a[2]*a[4]*a[11] - a[3]*a[6]*a[8]
    b20 = a[4]*a[9]*a[15] + a[5]*a[11]*a[12] + a[7]*a[8]*a[13] - a[4]*a[11]*a[13] - a[5]*a[8]*a[15] - a[7]*a[9]*a[12]
    b21 = a[0]*a[11]*a[13] + a[1]*a[8]*a[15] + a[3]*a[9]*a[12] - a[0]*a[9]*a[15] - a[1]*a[11]*a[12] - a[3]*a[8]*a[13]
    b22 = a[0]*a[5]*a[15] + a[1]*a[7]*a[12] + a[3]*a[4]*a[13] - a[0]*a[7]*a[13] - a[1]*a[4]*a[15] - a[3]*a[5]*a[12]
    b23 = a[0]*a[7]*a[9] + a[1]*a[4]*a[11] + a[3]*a[5]*a[8] - a[0]*a[5]*a[11] - a[1]*a[7]*a[8] - a[3]*a[4]*a[9]
    b30 = a[4]*a[10]*a[13] + a[5]*a[8]*a[14] + a[6]*a[9]*a[12] - a[4]*a[9]*a[14] - a[5]*a[10]*a[12] - a[6]*a[8]*a[13]
    b31 = a[0]*a[9]*a[14] + a[1]*a[10]*a[12] + a[2]*a[8]*a[13] - a[0]*a[10]*a[13] - a[1]*a[8]*a[14] - a[2]*a[9]*a[12]
    b32 = a[0]*a[6]*a[13] + a[1]*a[4]*a[14] + a[2]*a[5]*a[12] - a[0]*a[5]*a[14] - a[1]*a[6]*a[12] - a[2]*a[4]*a[13]
    b33 = a[0]*a[5]*a[10] + a[1]*a[6]*a[8] + a[2]*a[4]*a[9] - a[0]*a[6]*a[9] - a[1]*a[4]*a[10] - a[2]*a[5]*a[8]

    det = a[0]*b00 + a[1]*b10 + a[2]*b20 + a[3]*b30
    if abs(det) < 1e-12:
        return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    inv_det = 1.0 / det
    # Transpose of the cofactor matrix (adjugate)
    return [
        b00 * inv_det, b01 * inv_det, b02 * inv_det, b03 * inv_det,
        b10 * inv_det, b11 * inv_det, b12 * inv_det, b13 * inv_det,
        b20 * inv_det, b21 * inv_det, b22 * inv_det, b23 * inv_det,
        b30 * inv_det, b31 * inv_det, b32 * inv_det, b33 * inv_det,
    ]


def _gltf_mat4_to_row_major(flat: Tuple[float, ...]) -> List[float]:
    """Convert a glTF MAT4 (column-major 16 floats) to the pipeline's
    row-major layout with translation at [3,7,11].

    glTF stores column-major: ``flat[c*4+r] = M[r][c]``.  The pipeline's
    ``Matrix4._m`` layout is row-major rows with T at the 4th column:
    ``m = [R_00,R_01,R_02,Tx, R_10,R_11,R_12,Ty, R_20,R_21,R_22,Tz, 0,0,0,1]``.
    So ``m[r*4+c] = M[r][c] = flat[c*4+r]``, i.e. the 4x4 transpose
    (rotation block transposed, translation moved from [12,13,14] to
    [3,7,11]).
    """
    m = [0.0] * 16
    for r in range(4):
        for c in range(4):
            m[r * 4 + c] = float(flat[c * 4 + r])
    m[12] = 0.0
    m[13] = 0.0
    m[14] = 0.0
    m[15] = 1.0
    return m


def _ibm_to_wb(ibm_flat: Tuple[float, ...]) -> List[float]:
    """Recover the forward world bind (row-major, T at [3,7,11]) from the
    glTF inverse-bind MAT4, in METRES with unit rotation.

    Blender's glTF export bakes the ARMature node's scale (0.01 for an FBX
    cm→m conversion) into the IBM's rotation block, so ``inv(IBM)`` has a
    non-unit rotation scale (e.g. 0.01·I for Maria).  Renormalising the
    rotation block recovers the true world bind.  Translation is already in
    metres (the mesh buffer's unit).

    glTF MAT4 is column-major (``flat[c*4+r] = M[r][c]``); the row-major
    conversion (rotation block transposed, translation to [3,7,11]) is
    applied by ``_gltf_mat4_to_row_major``.
    """
    m = _gltf_mat4_to_row_major(ibm_flat)
    wb = _mat4_inv(m)
    c0 = math.sqrt(wb[0]*wb[0] + wb[4]*wb[4] + wb[8]*wb[8])
    c1 = math.sqrt(wb[1]*wb[1] + wb[5]*wb[5] + wb[9]*wb[9])
    c2 = math.sqrt(wb[2]*wb[2] + wb[6]*wb[6] + wb[10]*wb[10])
    rs = (c0 + c1 + c2) / 3.0
    if rs > 1e-9:
        for i in (0, 1, 2, 4, 5, 6, 8, 9, 10):
            wb[i] /= rs
    return wb


def _ibm_to_bind(ibm_flat: Tuple[float, ...], game_scale: float) -> List[float]:
    """Compute the BMA bind matrix from a glTF inverse-bind MAT4.

    bind' = R·inv(wb)·R where wb = forward world bind in metres (recovered
    from the IBM).  This mirrors the FBX path's
    ``bind = inv(R·wb·R) = R·inv(wb)·R`` and, since glTF IBM = inv(wb),
    equals ``R·IBM·R`` after the rotation renormalisation above.

    Returns 16 floats in BMA storage layout (rotation rows at [0,1,2],
    [4,5,6], [8,9,10], translation at [12,13,14]).

    NOTE: this is the standalone equivalent of
    ``fbx_to_bma.skeleton_to_bone_list`` (bind = inv(conjugated wb),
    column-dot row-vector inverse translation).  The production path
    stores the forward wb in ``FBXBone.bind_matrix_world`` and lets
    ``skeleton_to_bone_list`` compute the bind — this helper is kept as
    a verified reference implementation of that same bind formula.
    """
    wb = _ibm_to_wb(ibm_flat)
    cm = _conjugate_world_bind(wb)                 # R·wb·R (T at [3,7,11])
    # bind = inv(cm) — row-vector inverse, translation via column-dots
    # (mirrors fbx_to_bma.skeleton_to_bone_list).
    itx = -(cm[0]*cm[3] + cm[4]*cm[7] + cm[8]*cm[11])
    ity = -(cm[1]*cm[3] + cm[5]*cm[7] + cm[9]*cm[11])
    itz = -(cm[2]*cm[3] + cm[6]*cm[7] + cm[10]*cm[11])
    return [
        cm[0], cm[1], cm[2], 0.0,
        cm[4], cm[5], cm[6], 0.0,
        cm[8], cm[9], cm[10], 0.0,
        itx / game_scale, ity / game_scale, itz / game_scale, 1.0,
    ]


def _bind_to_head_tail(wb: List[float]) -> Tuple[List[float], List[float]]:
    """Derive bone head/tail from the FORWARD world bind (raw, unconjugated).

    Mirrors ufbx_adapter._compute_head_tail (ufbx_adapter.py:319-337):
    head = wb translation, tail = head + (wb bone Z-axis = COLUMN 2) × len.
    Column 2 is ``(m[2], m[6], m[10])`` — the FBX/ufbx convention.  Row 2
    (``m[8], m[9], m[10]``) is the legacy fbx_reader convention and would
    give transposed tail directions (Gate A: LeftForeArm tail dir
    (0,-1,0) vs (-1,0,0)).

    IMPORTANT: this must take the RAW wb (unit rotation, translation in
    the mesh's metres) — NOT the conjugated/÷gs bind matrix.
    ``skeleton_to_bone_list`` (fbx_to_bma.py:226-232) later applies the
    Ry180 conjugation + ``/game_scale`` itself; feeding it an already
    conjugated+scaled head would double-conjugate and double-divide
    (Gate A regression: Head v_start [0.0014, 2.096, 0.0024] became
    [0.0019, -2.7946, 0.0032] — sign flip + 1/gs scale factor).

    Tail length convention: the FBX path's bone_len = |bone Z-axis of the
    raw FBX world bind| = 1 in the FBX's native centimetre unit (Mixamo
    FBX has a unit rotation block, so every bone's tail is 1 cm from its
    head).  In the GLB's metre space the equivalent 1 cm offset is 0.01 m
    — the rotation block was renormalised to unit length by ``_ibm_to_wb``,
    so using bone_len = 0.01 reproduces the FBX path's v_end/bs_range
    exactly (bs_range 2.0067 both paths, Gate A).
    """
    tx, ty, tz = wb[3], wb[7], wb[11]
    az_x, az_y, az_z = wb[2], wb[6], wb[10]  # bone Z-axis = column 2 (ufbx)
    bone_len = 0.01  # 1 cm in metre space (FBX native-unit convention)
    head = [tx, ty, tz]
    tail = [tx + az_x * bone_len, ty + az_y * bone_len, tz + az_z * bone_len]
    return head, tail


# ── glTF data extraction ────────────────────────────────────────────


def _extract_skeleton(gltf: dict, buf: bytes) -> FBXSkeleton:
    """Build an FBXSkeleton from the first skin (joints + IBM).

    Joint order = ``skins[0].joints`` array order (parents-before-children
    per glTF convention).  Parent indices are resolved via the node
    hierarchy; a joint whose parent is NOT itself a joint gets -1 (root).

    ``bind_matrix_world`` = forward world bind = inv(IBM) — the same
    quantity the FBX path reads from node_to_world.  ``bind_matrix``
    (local) is unused by skeleton_to_bone_list; identity placeholder.
    """
    skins = gltf.get("skins", [])
    if not skins:
        raise GlbError("No skins found in GLB (skinned mesh required)")
    skin = skins[0]
    joints = skin.get("joints", [])
    if not joints:
        raise GlbError("Skin has no joints")

    nodes = gltf.get("nodes", [])
    ibm_data = None
    if "inverseBindMatrices" in skin:
        ibm_data = read_acc(gltf, skin["inverseBindMatrices"], buf)

    # Joint set + node→joint index map
    joint_set = set(joints)
    node_to_joint = {nidx: ji for ji, nidx in enumerate(joints)}

    # Resolve each joint's parent within the joint list
    parent_of: List[int] = []
    for ji, nidx in enumerate(joints):
        parent = -1
        node = nodes[nidx] if nidx < len(nodes) else {}
        # Find the parent node via any node whose children include nidx
        for pi, pnode in enumerate(nodes):
            if nidx in pnode.get("children", []):
                if pi in joint_set:
                    parent = node_to_joint[pi]
                break
        parent_of.append(parent)

    bones: List[FBXBone] = []
    for ji, nidx in enumerate(joints):
        node = nodes[nidx] if nidx < len(nodes) else {}
        name = node.get("name", f"bone_{ji}")
        has_ibm = ibm_data is not None and ji < len(ibm_data)

        # Forward world bind (metres, unit rotation) for skeleton_to_bone_list
        # + head/tail — inv(IBM) with rotation renormalised (Blender bakes
        # the armature scale into the IBM rotation block; the renormalisation
        # restores a pure unit rotation).
        # skeleton_to_bone_list computes the BMA bind (Ry180-conjugated
        # inverse, ÷game_scale) from this wb — the same quantity the FBX
        # path reads from node_to_world.
        if has_ibm:
            ibm_flat = tuple(ibm_data[ji])
            wb = _ibm_to_wb(ibm_flat)
        else:
            wb = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

        # head/tail come from the RAW wb (unconjugated, metres);
        # skeleton_to_bone_list applies Ry180 conjugation + /game_scale.
        head, tail = _bind_to_head_tail(wb)

        bones.append(FBXBone(
            name=name,
            parent_idx=parent_of[ji],
            bind_matrix=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
            bind_matrix_world=wb,
            head=tuple(head),
            tail=tuple(tail),
        ))

    return FBXSkeleton(bones=bones)


def _pack_gltf_weights(weights: Tuple[float, ...]) -> Tuple[List[int], int]:
    """Quantize glTF WEIGHTS_0 floats (sum ≈ 1.0) → 4 bytes + packed DWORD.

    Mirrors fbx_interpreter.py:551-564: round(w*255), then adjust the
    first byte so the total is exactly 255, pack little-endian DWORD.
    """
    arr = [0, 0, 0, 0]
    for i in range(4):
        w = weights[i] if i < len(weights) else 0.0
        arr[i] = max(0, min(255, int(round(w * 255))))
    total = sum(arr)
    if total != 255 and arr[0] >= 0:
        arr[0] = max(0, min(255, arr[0] + (255 - total)))
    packed = arr[0] | (arr[1] << 8) | (arr[2] << 16) | (arr[3] << 24)
    return arr, packed


def _extract_mesh(gltf: dict, buf: bytes) -> Tuple[FBXMeshData, FBXSkinData]:
    """Merge all mesh primitives into one FBXMeshData + FBXSkinData.

    Concatenates every ``meshes[].primitives[]`` (skinned meshes have
    POSITION/NORMAL/TEXCOORD_0/JOINTS_0/WEIGHTS_0 + indices).  Faces are
    converted from the flat glTF index buffer to triangle triples, offset
    by the cumulative vertex count.  JOINTS_0 are used directly as global
    bone indices.
    """
    mesh = FBXMeshData()
    skin = FBXSkinData()

    vert_offset = 0
    meshes = gltf.get("meshes", [])
    if not meshes:
        raise GlbError("No meshes found in GLB")

    for mesh_obj in meshes:
        for prim in mesh_obj.get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            # glTF mode default 4 = TRIANGLES; any other mode (strip/fan/points)
            # cannot be read as a flat triangle list — skip with a warning
            # rather than silently misreading the index buffer.
            mode = prim.get("mode", 4)
            if mode != 4:
                print(f"[warn] Skipping primitive with mode {mode} "
                      f"(only TRIANGLES/mode=4 supported)")
                continue

            pos = read_acc(gltf, attrs["POSITION"], buf)
            nrm = read_acc(gltf, attrs.get("NORMAL"), buf) if "NORMAL" in attrs else None
            uv = read_acc(gltf, attrs.get("TEXCOORD_0"), buf) if "TEXCOORD_0" in attrs else None
            joints = read_acc(gltf, attrs.get("JOINTS_0"), buf) if "JOINTS_0" in attrs else None
            weights = read_acc(gltf, attrs.get("WEIGHTS_0"), buf) if "WEIGHTS_0" in attrs else None
            idx = read_acc(gltf, prim["indices"], buf) if "indices" in prim else []

            nv = len(pos)
            for i in range(nv):
                mesh.positions.append((float(pos[i][0]), float(pos[i][1]), float(pos[i][2])))
                if nrm and i < len(nrm):
                    mesh.normals.append((float(nrm[i][0]), float(nrm[i][1]), float(nrm[i][2])))
                else:
                    mesh.normals.append((0.0, 1.0, 0.0))
                if uv and i < len(uv):
                    mesh.uvs.append((float(uv[i][0]), float(uv[i][1])))
                else:
                    mesh.uvs.append((0.0, 0.0))

                # Bones + weights
                if joints and i < len(joints):
                    jvals = [int(j) for j in joints[i][:4]]
                    # glTF allows fewer than 4 joints; pad with NO_BONE
                    jvals += [255] * (4 - len(jvals))
                else:
                    jvals = [255, 255, 255, 255]
                if weights and i < len(weights):
                    _, packed = _pack_gltf_weights(weights[i][:4])
                else:
                    packed = 0
                skin.bone_indices.append(jvals)
                skin.weights_dword.append(packed)

            # Faces: flat triangle list → triples (offset by vert_offset)
            for k in range(0, len(idx) - 2, 3):
                i0 = int(idx[k][0]) + vert_offset
                i1 = int(idx[k + 1][0]) + vert_offset
                i2 = int(idx[k + 2][0]) + vert_offset
                mesh.faces.append((i0, i1, i2))

            vert_offset += nv

    if not mesh.positions:
        raise GlbError("No POSITION data found in any primitive")
    return mesh, skin


# ── Texture extraction ──────────────────────────────────────────────


def _classify_gltf_texture_kind(name: str) -> str:
    """Classify a glTF image NAME/URI → 'diffuse' | 'specular' | 'normal' | 'env' | ''.

    glTF image ``name``/URI basenames usually carry NO file extension
    (Blender exports ``maria_specular``, ``maria_diffuse``, ``maria_normal``),
    so the FBX-path classifier ``_classify_texture_kind`` (which requires a
    real image extension) would return ''.  Same keyword rules otherwise:
      - ``_diffuse`` / ``_diff`` / ``diffuse`` → diffuse
      - ``_specular`` / ``_spec`` / ``_mask_spec`` → specular
      - ``_normal`` → normal (skipped; engine has no normal entry)
      - ``cubenv_*`` / ``cube_*`` / ``*cubemap*`` → env (the reverse
        converter writes the ORIGINAL game cubemap name — e.g.
        ``cubenv_gold.dds`` — as the env image URI; without this
        recognition read-back always produced cubenv_glass.dds, changing
        the env-reflection colour temperature)
    """
    base = os.path.splitext(os.path.basename(name))[0]
    lower = base.lower()
    if any(m in lower for m in ('_normal', 'normal')):
        return 'normal'
    if any(m in lower for m in ('_diffuse', '_diff', 'diffuse')):
        return 'diffuse'
    if any(m in lower for m in ('_specular', '_spec', '_mask_spec')):
        return 'specular'
    # After diffuse/specular checks (cubenv_* contains no _diff/_spec, so no
    # conflict) but BEFORE the first-unrecognized→diffuse fallback in the
    # caller, so an env image is never misread as the diffuse texture.
    if lower.startswith(('cubenv_', 'cube_')) or 'cubemap' in lower:
        return 'env'
    return ''


def _extract_gltf_textures(gltf: dict, buf: bytes, model_base: str,
                           base_dir: str) -> dict:
    """Extract texture names + PNG bytes from glTF images.

    Returns the same dict shape as fbx_to_bma._extract_fbx_textures:
    diffuse/specular/env game names + src names + content bytes.

    Classification uses the image NAME / URI basename with the same
    keyword rules as the FBX path (_classify_gltf_texture_kind).  First
    unrecognized image defaults to diffuse.

    ``cubenv_*`` / ``cube_*`` / ``*cubemap*`` image names are recognised
    as ``env``; ``tex_env`` keeps the ORIGINAL game cubemap name from the
    glb (e.g. ``cubenv_gold.dds``, written by bma_to_glb) instead of the
    hardcoded ``cubenv_glass.dds``.  Without this, a round-tripped
    original BMA came back with the wrong cubemap → env-reflection colour
    temperature changed.  Falls back to ``cubenv_glass.dds`` when the glb
    has no env image (mesh2motion / third-party GLB without an env URI).
    """
    images = gltf.get("images", [])
    src_diffuse = ""
    src_specular = ""
    src_env = ""
    content_diffuse = None
    content_specular = None
    content_env = None

    for i, img in enumerate(images):
        nm = image_name(gltf, i) or f"image_{i}"
        kind = _classify_gltf_texture_kind(nm)
        if kind == 'normal':
            continue
        dds_name = os.path.splitext(os.path.basename(nm))[0] + '.dds'
        try:
            content = read_image_bytes(gltf, i, buf, base_dir)
        except GlbError:
            content = None
        if kind == 'diffuse':
            if not src_diffuse:
                src_diffuse = dds_name
                content_diffuse = content
        elif kind == 'specular':
            if not src_specular:
                src_specular = dds_name
                content_specular = content
        elif kind == 'env':
            if not src_env:
                src_env = dds_name
                content_env = content
        elif not src_diffuse:
            src_diffuse = dds_name
            content_diffuse = content

    tex_diffuse = src_diffuse
    if not tex_diffuse and model_base:
        tex_diffuse = model_base + '_diff.dds'
    elif tex_diffuse:
        name_base = os.path.splitext(tex_diffuse)[0]
        for suffix in ('_diffuse', '_diff'):
            if name_base.lower().endswith(suffix):
                name_base = name_base[:-len(suffix)]
                break
        tex_diffuse = name_base + '_diff.dds'

    diff_base = os.path.splitext(tex_diffuse)[0]
    for suffix in ('_diff',):
        if diff_base.lower().endswith(suffix):
            diff_base = diff_base[:-len(suffix)]
            break
    tex_specular = ""
    if src_specular:
        tex_specular = diff_base + '_mask_spec.dds'
    # Restore the ORIGINAL cubemap name from the glb env image
    # (bma_to_glb writes e.g. cubenv_gold.dds); fallback keeps the
    # historical default for glb files that carry no env image.
    tex_env = src_env or "cubenv_glass.dds"

    return {
        "diffuse": tex_diffuse,
        "specular": tex_specular,
        "env": tex_env,
        "src_diffuse": src_diffuse,
        "src_specular": src_specular,
        "src_env": src_env,
        "content_diffuse": content_diffuse,
        "content_specular": content_specular,
        "content_env": content_env,
    }


# ── Main ────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert GLB/glTF directly to KB:CW BMA format "
                    "(pure stdlib Python, no Blender)",
    )
    parser.add_argument("input", help="Source GLB/glTF file")
    parser.add_argument("output", help="Output BMA file path")

    parser.add_argument("--flip-v", action="store_true", default=False,
                        help="Flip V texture coordinate (debug only; glTF "
                             "V=0 is already at the top = game convention, "
                             "so default False is correct)")
    parser.add_argument("--no-partition", action="store_true", default=False,
                        help="Disable multi-group body-region partitioning.")
    parser.add_argument("--vfmt", type=int, default=3, choices=(3, 7),
                        help="Vertex format (default: 3 = 24 B/vert)")
    parser.add_argument("--game-scale", type=float, default=0.75,
                        help="Game scale divisor (default 0.75: glTF metres; "
                             "FBX cm path uses 75, so 75/100=0.75)")
    parser.add_argument("--tex-specular", default=None,
                        help="Override specular texture name (default: from "
                             "glTF image, normalized to <model>_mask_spec.dds)")
    parser.add_argument("--tex-env", default=None,
                        help="Override env cubemap texture name (default: "
                             "cubenv_glass.dds)")
    parser.add_argument("--env-top", type=int, default=166,
                        help="Generated env cubemap top brightness 0-255 "
                             "(default: 166 ~0.65)")
    parser.add_argument("--env-bottom", type=int, default=89,
                        help="Generated env cubemap bottom brightness 0-255 "
                             "(default: 89 ~0.35)")
    parser.add_argument("--reorder-to", default=None, metavar="BMA",
                        help="Original .bma whose bone order the output BMA "
                             "must match.  After writing, compare the "
                             "normalized bone-name sequences (bma_reorder_"
                             "bones.bone_order_matches); when they differ "
                             "reorder the output's skeleton + group "
                             "bone_remap in place so it pairs with the "
                             "ORIGINAL BSA (the runtime pairs bind and "
                             "world matrices by bone index).  No-op (skip) "
                             "when the sequences already match.")
    parser.add_argument("--game-material-json", default=None, metavar="PATH",
                        help="Read the material params (gameMaterial dict: "
                             "cLuminosity/cDiffuse/cSpecular/cEnv/"
                             "fShadowTransp numbers + shaderType/shaderParams "
                             "hex) from PATH instead of the GLB material "
                             "extras.  This is the sidecar written by "
                             "bma_to_glb --game-material-json (survives a "
                             "Blender round-trip).  Overrides extras when "
                             "present; on read failure falls back to extras "
                             "(or template defaults).")

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input GLB not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    # ── Parse GLB ────────────────────────────────────────────────
    print(f"[info] Parsing GLB: {args.input} ...")
    try:
        gltf, buf = read_glb(args.input)
    except GlbError as e:
        print(f"[error] Failed to parse GLB: {e}", file=sys.stderr)
        sys.exit(1)
    base_dir = os.path.dirname(os.path.abspath(args.input))

    # ── Skeleton ─────────────────────────────────────────────────
    print("[info] Extracting skeleton ...")
    skeleton = _extract_skeleton(gltf, buf)
    bone_count = len(skeleton.bones)
    if bone_count == 0:
        print("[error] No skeleton found in GLB", file=sys.stderr)
        sys.exit(1)
    print(f"       Bones: {bone_count}")
    for bi, bone in enumerate(skeleton.bones):
        print(f"         {bi:3d}: {bone.name} (parent: {bone.parent_idx})")

    # ── Mesh + skin ──────────────────────────────────────────────
    print("[info] Extracting mesh + skin ...")
    mesh_data, skin_data = _extract_mesh(gltf, buf)
    print(f"       Positions: {len(mesh_data.positions)}")
    print(f"       Triangles: {len(mesh_data.faces)}")
    print(f"       Skin entries: {len(skin_data.bone_indices)}")

    # ── Weld duplicate vertices ──────────────────────────────────
    weld_mesh(mesh_data, skin_data)

    # ── Normalise bone names (before alpha build so flags/partition
    #    see the final names) ─────────────────────────────────────
    renames = 0
    for bone in skeleton.bones:
        new_name = _normalize_mesh2motion_name(bone.name)
        if new_name != bone.name:
            print(f"         rename: {bone.name} -> {new_name}")
            bone.name = new_name
            renames += 1
    if renames:
        print(f"       Renamed {renames} bone(s) for engine role matching")

    # ── Build BMA intermediates ──────────────────────────────────
    print("[info] Building BMA intermediate data ...")
    mainscale = compute_mainscale(mesh_data.positions)
    print(f"       Mainscale: {mainscale:.4f}")

    model_base = os.path.splitext(os.path.basename(args.input))[0]
    textures = _extract_gltf_textures(gltf, buf, model_base, base_dir)
    tex_name = textures["diffuse"]
    tex_specular = textures["specular"]
    tex_env = textures["env"]
    if args.tex_specular is not None:
        tex_specular = args.tex_specular
    if args.tex_env is not None:
        tex_env = args.tex_env
    if tex_name:
        print(f"[info] Diffuse:  {tex_name}")
    else:
        print("[info] No diffuse texture, using untextured shader")
    print(f"[info] Specular: {tex_specular}")
    print(f"[info] Env:      {tex_env}")

    # ── Export embedded textures (DXT1 next to the BMA) ──────────
    out_dir = os.path.dirname(args.output) or "."
    if textures.get("content_diffuse") or textures.get("content_specular"):
        export_embedded_textures(textures, out_dir, model_base,
                                 env_top=args.env_top, env_bottom=args.env_bottom)
    else:
        print("[info] No embedded texture content in GLB — skipping DDS export")

    alpha = build_alpha_json(
        None, mainscale,
        tex_name, tex_specular, tex_env,
        args.vfmt,
        skeleton, skin_data, mesh_data,
        add_dummy_bones_flag=True,
        game_scale=args.game_scale,
    )

    obj = build_obj_data(mesh_data, flip_v=args.flip_v, game_scale=args.game_scale)

    # Recompute mainscale from game-unit positions (same as FBX path)
    mainscale = compute_mainscale(obj.positions)
    alpha["mainscale"] = mainscale
    print(f"       Mainscale (game-unit): {mainscale:.4f}")

    verify_data_consistency(obj, alpha)

    _patch_bone_flags(alpha["bones"])
    print(f"       Bone flags patched")

    # ── Material brightness params (production-loop extras) ─────────
    # The reverse converter writes the ORIGINAL numeric material params
    # (cLuminosity/cDiffuse/cSpecular/cEnv/fShadowTransp) into the glTF
    # material extras.gameMaterial (glTF pbrMetallicRoughness has no such
    # concept).  Restore them here so read-back BMA matches the original —
    # without this an original file comes back with the bma_writer template
    # defaults → wrong brightness in-game.  No-extras GLB (mesh2motion /
    # third-party) keeps the template defaults.
    game_mat: Dict[str, Any] = {}
    for _m in gltf.get("materials") or []:
        _ex = (_m.get("extras") or {}).get("gameMaterial") or {}
        if _ex:
            game_mat = _ex
            break
    if game_mat:
        print(f"[info] Material extras (gameMaterial): {game_mat}")

    # --game-material-json sidecar (R8.6): a standalone JSON file written by
    # bma_to_glb --game-material-json is a Blender-proof carrier (Blender
    # drops GLB extras on import/export but never touches a sidecar file).
    # When present it REPLACES the extras-derived dict.  On read failure /
    # wrong format: warn and fall back to the extras value (or empty dict —
    # bma_writer template defaults).
    if args.game_material_json:
        try:
            with open(args.game_material_json, "r", encoding="utf-8") as _f:
                _j = json.load(_f)
            if isinstance(_j, dict):
                game_mat = _j
                print(f"[info] Material params from JSON: {args.game_material_json}")
                print(f"       {game_mat}")
            else:
                print(f"[warn] --game-material-json {args.game_material_json} "
                      "is not a JSON object — falling back to extras")
        except Exception as e:
            print(f"[warn] Failed to read --game-material-json "
                  f"{args.game_material_json}: {e} — falling back to extras")

    # ── type0 shader params passthrough ─────────────────────────────
    # The reverse converter carries the original 57B type0 shader feature
    # flags (file-specific DWORDs) in extras.gameMaterial.shaderParams
    # (hex) + shaderType.  Restore them so the read-back material block is
    # byte-identical to the original.  Only the params matching the shader
    # type that will be written are applied: k_specularenvspecmask params
    # only when tex_specular is non-empty, k_diffuse params when it is
    # empty.  No extras (mesh2motion / third-party) → template defaults,
    # unaffected.
    _shader_type = game_mat.get("shaderType")
    _shader_params = None
    _shader_hex = game_mat.get("shaderParams")
    if _shader_hex:
        try:
            _shader_params = bytes.fromhex(_shader_hex)
        except (ValueError, TypeError):
            print(f"[warn] Bad shaderParams hex: {_shader_hex!r}")
            _shader_params = None
    shader_params = (_shader_params if (_shader_type == "k_specularenvspecmask"
                                        and tex_specular) else None)
    k_diffuse_params = (_shader_params if (_shader_type == "k_diffuse"
                                           and not tex_specular) else None)

    # ── Write BMA ────────────────────────────────────────────────
    print(f"[info] Writing BMA: {args.output} ...")
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    try:
        write_bma(
            obj=obj,
            alpha=alpha,
            dst=args.output,
            tex_name=tex_name,
            tex_specular=tex_specular,
            tex_env=tex_env,
            flip_v=args.flip_v,
            no_partition=args.no_partition,
            c_luminosity=game_mat.get("cLuminosity"),
            c_diffuse=game_mat.get("cDiffuse"),
            c_specular=game_mat.get("cSpecular"),
            c_env=game_mat.get("cEnv"),
            f_shadow_transp=game_mat.get("fShadowTransp"),
            shader_params=shader_params,
            k_diffuse_params=k_diffuse_params,
        )
        print(f"[ok] Successfully wrote {args.output}")
    except Exception as e:
        print(f"[error] BMA write failed: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)

    # ── Reorder bone order to an original BMA reference (optional) ──
    # Blender re-exports joints in a different order than the original
    # BMA; the runtime pairs bind and world matrices by bone index, so a
    # read-back BMA with a different bone order distorts animation when
    # paired with the ORIGINAL BSA.  Compare normalized bone-name
    # sequences; reorder in place (via bma_reorder_bones) on mismatch.
    if args.reorder_to:
        if not os.path.isfile(args.reorder_to):
            print(f"[error] --reorder-to reference BMA not found: "
                  f"{args.reorder_to}", file=sys.stderr)
            sys.exit(1)
        if bone_order_matches(args.output, args.reorder_to):
            print("[info] Bone order already matches original, skip reorder")
        else:
            print("[info] Bone order differs from original, "
                  "reordering skeleton in place ...")
            reorder_bma(args.output, args.reorder_to, args.output)
            print("[ok] Reordered bone order to original")


if __name__ == "__main__":
    main()
