#!/usr/bin/env python3
"""
GLB/glTF → BMA Converter — pure stdlib Python, no Blender, no FBX.

Reads skinned GLB/glTF files and produces King's Bounty: Crossworlds
``.bma`` files, mirroring ``fbx_to_bma.py`` production conventions EXACTLY.

Usage:
    python glb_to_bma.py input.glb output.bma [options]

Options:
    --flip-v               Flip V texture coordinate (debug only; glTF V=0
                           is already at the top = game convention, so the
                           default False is correct).
    --no-partition         Disable multi-group body-region partitioning.
    --vfmt {3,7}           Vertex format.  Default: auto — 7 (32 B/vert with
                           UV tangents) when the selected family samples a
                           normal map, else 3.
    --game-scale N         Game scale divisor (default 0.75 — glTF is
                           METRES; FBX path uses cm with game_scale=75, and
                           1 m = 100 cm, so 75/100 = 0.75 gives identical
                           game units; see the research notes).
    --tex-specular NAME    Override specular texture name.
    --tex-env NAME         Override env cubemap texture name (default
                           cubenv_glass.dds).
    --pbr-policy {normal,spec,none}
                           PBR four-map trade-off: normal (default) = k_diffuseomnibump (D+N),
                           M roles reported as dropped; spec = synthesized
                           spec mask, D+S+V, normal dropped; none = never
                           synthesize a mask.
    --two-sided {auto,on,off}
                           Cull mode.  auto (default) follows glTF
                           ``material.doubleSided``, defaulting to
                           single-sided when absent.  Written to the 57 B
                           header (+0x20 bit0) — never by switching family.
    --env-top N            Generated env cubemap top brightness 0-255
                           (default: 166 ~0.65).
    --env-bottom N         Generated env cubemap bottom brightness 0-255
                           (default: 89 ~0.35).
    --reorder-to BMA       Original .bma whose bone order the output BMA
                           must match.  After writing, compare normalized
                           bone-name sequences; on mismatch reorder the
                           output skeleton + group bone_remap in place
                           (bma_reorder_bones) so the output pairs with the
                           ORIGINAL BSA (engine composes bind[i] ×
                           world_anim[i] BY INDEX).

Conventions mirrored from the FBX path:
  - Vertex/normal S + game_scale: ``(x/gs, y/gs, -z/gs)`` / ``(nx, ny, -nz)``
    (same as fbx_to_bma.build_obj_data).
  - Bind = S-conjugated inverse bind (S = diag(1,1,-1), RH→LH mirror):
    glTF IBM IS inv(worldBindMatrix), so ``bind' = S·IBM·S`` — conjugate the
    IBM directly, NO second inversion.
    glTF MAT4 is column-major; converted to the pipeline's row-major layout
    with T at [3,7,11].
  - 3 dummy bones prepended (Scene Root / rootdummy / bone01), vertex bone
    indices shifted +3 (fbx_to_bma.add_dummy_bones).
  - weld_mesh dedup by exact attribute tuple (fbx_to_bma.weld_mesh).
  - Bone names normalized (Mixamo + mesh2motion-style) so
    bma_writer._patch_bone_flags can assign left/right flags
.
  - JOINTS_0 = global bone indices (direct use); WEIGHTS_0 floats ×255.
  - Textures: source role → native family: D→k_diffuse, D+N→k_diffuseomnibump (vfmt 7), D+E→
    k_diffuselumi, D+S(+V)→k_specular/k_specularenvspecmask.  glTF real
    bindings (baseColorTexture/normalTexture/metallicRoughnessTexture/
    occlusionTexture/emissiveTexture) are authoritative; the packed
    metallicRoughness map is read as G=roughness, B=metallic.  Images export
    as <model>_diff.dds (DXT1) / _norm.dds (DXT5) / _mask_spec.dds (DXT1 or
    DXT5 when synthesized) / _emis.dds (DXT1).
  - Single/double-sided follows `material.doubleSided` and is written to the
    57 B header `payload[13:17]` bit0 — never by switching family.
  - UV V: glTF V=0 at top (D3D convention) → NO flip (flip_v=False).

Implementation strategy: REUSE the verified FBX-path functions
(skeleton_to_bone_list, add_dummy_bones, weld_mesh, build_obj_data,
build_alpha_json, compute_mainscale) by constructing the same
FBXMeshData / FBXSkinData / FBXSkeleton data structures from glTF data.
"""

from __future__ import annotations

import argparse
import math
import os
import struct
import sys
from typing import Any, Dict, List, Optional, Tuple

# Add the pipeline directory to path so we can import bma_writer, fbx_to_bma, glb_reader
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bma_writer import (
    write_bma,
    _patch_bone_flags,
    _DEFAULT_SHADER_PARAMS,
)
from glb_reader import (
    GlbError,
    read_glb,
    read_acc,
    read_image_bytes,
    image_name,
    mesh_instance_worlds,
    transform_point_colmajor,
    transform_normal_colmajor,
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
    _synthesize_spec_mask_rgba,
    _build_tex_set,
    _mark_pbr_roles,
    _plan_block,
    _spec_mask_name,
    _prune_unkept_textures,
    weld_mesh,
    normalize_winding,
    build_obj_data,
    build_alpha_json,
    compute_mainscale,
    verify_data_consistency,
    export_embedded_textures,
)
import material_plan as mp

# Bone-order restore: reorder the written BMA to an original BMA's bone
# order when --reorder-to is given (Blender re-exports joints in a
# different order; the engine pairs bind[i] × world_anim[i] BY INDEX).
from bma_reorder_bones import bone_order_matches, reorder_bma


# ── Bone name mapping (mesh2motion-style) ───────────────────────────


def _normalize_mesh2motion_name(name: str) -> str:
    """Normalize mesh2motion / Mixamo-style bone names to pipeline patterns.

    The pipeline's ``_patch_bone_flags`` recognises exact ``L UpperArm`` /
    ``L Thigh`` / ``R UpperArm`` / ``R Thigh`` suffixes plus ``Left*`` /
    ``Right*`` prefixes for left/right affinity flags.  mesh2motion exports
    ``upperarm_l`` / ``thigh_l`` / ``spine_01`` etc., which match neither.

    Rules:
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

    See the research notes.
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
    the verified reference implementation used in research
.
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
        # the armature scale into the IBM rotation; see the design notes).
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


def _is_identity_world(world: List[float]) -> bool:
    """Column-major 16-float identity test (tolerance 1e-9)."""
    ident = (1.0, 0.0, 0.0, 0.0,
             0.0, 1.0, 0.0, 0.0,
             0.0, 0.0, 1.0, 0.0,
             0.0, 0.0, 0.0, 1.0)
    return all(abs(a - b) < 1e-9 for a, b in zip(world, ident))


def _extract_mesh(gltf: dict, buf: bytes) -> Tuple[FBXMeshData, FBXSkinData]:
    """Merge all mesh instances into one FBXMeshData + FBXSkinData.

    Concatenates every instanced ``meshes[].primitives[]`` (skinned meshes
    have POSITION/NORMAL/TEXCOORD_0/JOINTS_0/WEIGHTS_0 + indices).  Faces
    are converted from the flat glTF index buffer to triangle triples,
    offset by the cumulative vertex count.  JOINTS_0 are used directly as
    global bone indices.

    2026-09-06 node-world 烘焙（the pipeline contract「GLB extract 生效 node world
    transform」）：每个 mesh 实例节点的 world 矩阵烘焙进 POSITION（全矩阵）
    + NORMAL（逆转置后归一化）；UV / 索引 / JOINTS / WEIGHTS 不动（joint
    索引不受 mesh 节点变换影响）。mesh 被 N 个节点引用则展开 N 份；无节点
    引用的 mesh 回退 identity（旧行为）。identity 输入逐字节行为不变。

    Skinned 网格遇非 identity mesh world 时打 loud ``[warn]``：bind 帧精确，
    动画帧带 M-共轭残差（见上 spec 节；外来资产如需精确动画须先在源头烘焙）。

    **2026-08-27 fragment/mat_id 分块保留**: ``skin.mat_ids`` records each vertex's primitive's material
    index (``prim.get("material")``, default 0), so read-back can restore
    per-mat material blocks + per-group mat_id (multi-material GLB exported
    by bma_to_glb: rider mat0 / horse mat1 / wings mat2).
    """
    mesh = FBXMeshData()
    skin = FBXSkinData()

    vert_offset = 0
    meshes = gltf.get("meshes", [])
    if not meshes:
        raise GlbError("No meshes found in GLB")

    worlds_by_mesh: Dict[int, List[List[float]]] = {}
    for mi, w in mesh_instance_worlds(gltf):
        worlds_by_mesh.setdefault(mi, []).append(w)
    node_names = [n.get("name", f"node_{i}")
                  for i, n in enumerate(gltf.get("nodes", []))]
    mesh_users: Dict[int, List[str]] = {}
    for ni, n in enumerate(gltf.get("nodes", [])):
        if isinstance(n.get("mesh"), int):
            mesh_users.setdefault(n["mesh"], []).append(node_names[ni])
    skinned_nonident_warned = False

    for mi, mesh_obj in enumerate(meshes):
        for wi, world in enumerate(worlds_by_mesh.get(mi, [])):
            ident = _is_identity_world(world)
            if not ident:
                users = mesh_users.get(mi, ["?"])
                print(f"[info] Baking node world into mesh{mi} instance {wi} "
                      f"(node '{users[wi] if wi < len(users) else '?'}'): "
                      f"T=({world[12]:+.4f},{world[13]:+.4f},{world[14]:+.4f})")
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
                mat_id = prim.get("material", 0)

                if not ident and joints is not None and not skinned_nonident_warned:
                    print(f"[warn] Skinned mesh{mi} has non-identity node world "
                          f"(node '{mesh_users.get(mi, ['?'])[0]}'): bind pose is "
                          f"exact after baking, animated frames carry an "
                          f"M-conjugation residual (2026-09-06)")
                    skinned_nonident_warned = True

                nv = len(pos)
                for i in range(nv):
                    px, py, pz = (float(pos[i][0]), float(pos[i][1]), float(pos[i][2]))
                    if not ident:
                        px, py, pz = transform_point_colmajor(world, (px, py, pz))
                    mesh.positions.append((px, py, pz))
                    if nrm and i < len(nrm):
                        nx, ny, nz = (float(nrm[i][0]), float(nrm[i][1]), float(nrm[i][2]))
                        if not ident:
                            nx, ny, nz = transform_normal_colmajor(world, (nx, ny, nz))
                        mesh.normals.append((nx, ny, nz))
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
                    skin.mat_ids.append(mat_id)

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
    """Classify a glTF image NAME/URI -> one legacy role string.

    glTF image ``name``/URI basenames often carry NO file extension (Blender
    exports ``maria_specular``), so this delegates to
    :func:`material_plan.classify_filename`, which tolerates that.  New code
    should call that function directly (a packed ORM map returns several
    roles); this wrapper only keeps the historical single-kind shape.
    """
    roles = mp.classify_filename(name)
    for kind in ('env', 'emissive', 'normal', 'specular', 'diffuse',
                 'roughness', 'metallic', 'occlusion'):
        if kind in roles:
            return kind
    return ''


def _tex_source_index(gltf: dict, tex_info) -> Optional[int]:
    """glTF ``textureInfo`` -> image index (``textures[i].source``) or None."""
    if not isinstance(tex_info, dict):
        return None
    ti = tex_info.get('index')
    textures = gltf.get('textures') or []
    if not isinstance(ti, int) or not (0 <= ti < len(textures)):
        return None
    src = (textures[ti] or {}).get('source')
    return src if isinstance(src, int) else None


def _mat_texture_slots(gltf: dict, mat_idx: int) -> Dict[str, int]:
    """Real glTF material bindings -> ``{role: image_index}``.

    This is the authoritative source (glTF 2.0): the PBR four-map
    set is ``baseColorTexture`` / ``normalTexture`` /
    ``metallicRoughnessTexture`` / ``occlusionTexture`` (+ ``emissiveTexture``).
    Filename keywords are only a fallback for assets that declare no bindings.
    ``metallicRoughnessTexture`` is PACKED (G=roughness, B=metallic) and yields
    both roles pointing at the same image.
    """
    materials = gltf.get('materials') or []
    if not (0 <= mat_idx < len(materials)):
        return {}
    m = materials[mat_idx] or {}
    pbr = m.get('pbrMetallicRoughness') or {}
    out: Dict[str, int] = {}
    base = _tex_source_index(gltf, pbr.get('baseColorTexture'))
    if base is not None:
        out[mp.ROLE_ALBEDO] = base
    nrm = _tex_source_index(gltf, m.get('normalTexture'))
    if nrm is not None:
        out[mp.ROLE_NORMAL] = nrm
    mr = _tex_source_index(gltf, pbr.get('metallicRoughnessTexture'))
    if mr is not None:
        out[mp.ROLE_ROUGHNESS] = mr
        out[mp.ROLE_METALLIC] = mr
    occ = _tex_source_index(gltf, m.get('occlusionTexture'))
    if occ is not None:
        out[mp.ROLE_AO] = occ
    emi = _tex_source_index(gltf, m.get('emissiveTexture'))
    if emi is not None:
        out[mp.ROLE_EMISSIVE] = emi
    return out


#: bma_to_glb extras ``paramImages`` key -> role (round-trip).
_PARAM_ROLES = {
    'texDiffuse': mp.ROLE_ALBEDO,
    'texNormal': mp.ROLE_NORMAL,
    'texMixed': mp.ROLE_NORMAL,     # k_bumpomni / k_bumpspecular normal slot
    'texSpecular': mp.ROLE_SPECULAR,
    'texEnv': mp.ROLE_ENV,
    'texEnvmask': mp.ROLE_ENVMASK,
    'texLumiMap': mp.ROLE_EMISSIVE,
}


def _mat_extras(gltf: dict, mat_idx: int) -> dict:
    materials = gltf.get('materials') or []
    if not (0 <= mat_idx < len(materials)):
        return {}
    return ((materials[mat_idx] or {}).get('extras') or {}).get('gameMaterial') or {}


def _found_from_material(gltf: dict, buf: bytes, base_dir: str,
                         mat_idx: int) -> Dict[str, Tuple[str, Optional[bytes]]]:
    """Collect ``{role: (src_basename, content)}`` for ONE glTF material.

    Priority: bma_to_glb ``extras.gameMaterial.paramImages`` (exact round-trip)
    > real glTF texture bindings > image-name keywords.
    """
    images = gltf.get('images') or []

    def _take(i: int):
        nm = image_name(gltf, i) or f'image_{i}'
        try:
            content = read_image_bytes(gltf, i, buf, base_dir)
        except GlbError:
            content = None
        return nm, content

    found: Dict[str, Tuple[str, Optional[bytes]]] = {}
    ex = _mat_extras(gltf, mat_idx)
    param_images = ex.get('paramImages') if isinstance(ex, dict) else None
    if isinstance(param_images, dict):
        for param, i in param_images.items():
            role = _PARAM_ROLES.get(param)
            if role is None or not isinstance(i, int) or not (0 <= i < len(images)):
                continue
            found.setdefault(role, _take(i))
        if found:
            return found
    # Legacy extras from pre-2026-10-23 bma_to_glb: [diffuse, specular, env].
    legacy_idx = ex.get('imageIndices') if isinstance(ex, dict) else None
    if isinstance(legacy_idx, list) and len(legacy_idx) == 3:
        for role, i in zip((mp.ROLE_ALBEDO, mp.ROLE_SPECULAR, mp.ROLE_ENV),
                           legacy_idx):
            if isinstance(i, int) and 0 <= i < len(images):
                found.setdefault(role, _take(i))
        if found:
            return found

    for role, i in _mat_texture_slots(gltf, mat_idx).items():
        if 0 <= i < len(images):
            found.setdefault(role, _take(i))
    if found:
        return found

    # Fallback: keyword scan over every image (third-party GLB, no bindings).
    for i in range(len(images)):
        nm = image_name(gltf, i) or f'image_{i}'
        roles = mp.classify_filename(nm)
        if not roles:
            continue
        for role in roles:
            found.setdefault(role, _take(i))
    return found


def _gltf_texset(found: Dict[str, Tuple[str, Optional[bytes]]],
                 mat_idx: int, stem_override: Optional[str],
                 is_roundtrip: bool = False) -> dict:
    """``_build_tex_set`` + glTF specifics (env name / naming override)."""
    stem = stem_override or ''
    if not stem and mp.ROLE_ALBEDO in found:
        base = os.path.splitext(os.path.basename(found[mp.ROLE_ALBEDO][0]))[0]
        for suffix in ('_diffuse', '_diff', '_basecolor', '_albedo'):
            if base.lower().endswith(suffix):
                base = base[:-len(suffix)]
                break
        stem = base
    tset = _build_tex_set(stem, found)
    if mat_idx and not stem_override and not tset.get('diffuse'):
        tset = _build_tex_set(f'mat{mat_idx}', found)
    # Preserve the ORIGINAL cubemap name on round-trip (2026-08-07): bma_to_glb
    # writes e.g. cubenv_gold.dds; renaming it changes the env colour.
    if mp.ROLE_ENV in found:
        env_src = found[mp.ROLE_ENV][0]
        tset['env'] = os.path.splitext(os.path.basename(env_src))[0] + '.dds'
        tset['roles'][mp.ROLE_ENV] = tset['env']
        tset['content_env'] = found[mp.ROLE_ENV][1]
        tset['src_env'] = tset['env']
    else:
        tset.setdefault('roles', {})
        tset['content_env'] = None
        tset['src_env'] = ''
    tset['roles'].setdefault(mp.ROLE_ALBEDO, tset.get('diffuse', ''))
    if is_roundtrip and not stem_override:
        # Keep the glb's own names verbatim; only rename when an override is set.
        for role, (src, _content) in found.items():
            if role in mp.UNEXPRESSIBLE_ROLES:
                continue
            tset['roles'][role] = os.path.splitext(os.path.basename(src))[0] + '.dds'
        if found.get(mp.ROLE_ALBEDO):
            tset['diffuse'] = tset['roles'][mp.ROLE_ALBEDO]
            tset['name'] = tset['diffuse']
        if found.get(mp.ROLE_SPECULAR):
            tset['specular'] = tset['roles'][mp.ROLE_SPECULAR]
    # Mark packed metallicRoughness so the synthesizer reads G/B, not R.
    if (mp.ROLE_ROUGHNESS in found and mp.ROLE_METALLIC in found
            and found[mp.ROLE_ROUGHNESS][0] == found[mp.ROLE_METALLIC][0]):
        tset['pbr_packed'] = True
    if mp.ROLE_ROUGHNESS in found:
        tset['content_rough'] = found[mp.ROLE_ROUGHNESS][1]
    if mp.ROLE_METALLIC in found:
        tset['content_metal'] = found[mp.ROLE_METALLIC][1]
    if mp.ROLE_AO in found:
        tset['content_ao'] = found[mp.ROLE_AO][1]
    return _mark_pbr_roles(tset)


def _apply_stem_names(tset: dict, found: Dict[str, Tuple[str, Optional[bytes]]],
                      stem: str) -> dict:
    """``<stem>_diff/_norm/_mask_spec/_emis`` naming for a positive conversion."""
    tset['diffuse'] = f'{stem}_diff.dds'
    tset['roles'][mp.ROLE_ALBEDO] = tset['diffuse']
    if mp.ROLE_SPECULAR in found:
        tset['specular'] = f'{stem}_mask_spec.dds'
        tset['roles'][mp.ROLE_SPECULAR] = tset['specular']
    for role, suffix in ((mp.ROLE_NORMAL, '_norm.dds'),
                         (mp.ROLE_EMISSIVE, '_emis.dds')):
        if role in found:
            tset['roles'][role] = f'{stem}{suffix}'
    tset['normal'] = tset['roles'].get(mp.ROLE_NORMAL, '')
    tset['emissive'] = tset['roles'].get(mp.ROLE_EMISSIVE, '')
    return tset


def _extract_gltf_textures(gltf: dict, buf: bytes, model_base: str,
                           base_dir: str, stem_override: Optional[str] = None,
                           is_roundtrip: bool = False) -> dict:
    """Global (first-match) texture set — used when per-material is unavailable.

    ``stem_override`` forces ``<stem>_diff.dds`` / ``<stem>_mask_spec.dds``
    naming ("texture name = BMA output name", the pipeline contract); ``is_roundtrip``
    keeps the glb's embedded names verbatim (bma_to_glb read-back).
    """
    materials = gltf.get('materials') or []
    found: Dict[str, Tuple[str, Optional[bytes]]] = {}
    if materials:
        for mi in range(len(materials)):
            for role, val in _found_from_material(gltf, buf, base_dir, mi).items():
                found.setdefault(role, val)
    else:
        found = _found_from_material(gltf, buf, base_dir, 0)
    tset = _gltf_texset(found, 0, stem_override, is_roundtrip)
    if stem_override:
        _apply_stem_names(tset, found, stem_override)
    return tset


def _extract_gltf_textures_per_mat(gltf: dict, buf: bytes, base_dir: str,
                                   mat_idx: int,
                                   stem_override: Optional[str] = None,
                                   is_roundtrip: bool = False) -> dict:
    """Texture set for ONE glTF material (bindings > extras > keywords)."""
    found = _found_from_material(gltf, buf, base_dir, mat_idx)
    tset = _gltf_texset(found, mat_idx, stem_override, is_roundtrip)
    if stem_override:
        _apply_stem_names(tset, found, stem_override)
    return tset


def _resolve_tex_naming(output_path: str, materials,
                        tex_stem_override: Optional[str] = None,
                        preserve: bool = False):
    """Decide material-texture naming for a conversion → ``(stem, is_roundtrip)``.

    ``stem`` = BMA-output-derived texture stem, or ``None`` to keep the GLB's
    embedded names verbatim.  A ``bma_to_glb`` round-trip is detected by any
    material carrying ``extras.gameMaterial`` (written by ``bma_to_glb.py``)
    and must preserve the original game texture names on read-back.

    2026-09-27 (09-27-glb-pipeline-audit-fixes); the pipeline contract
    "贴图命名 = BMA 输出名". Evidence: the design notes.
    """
    is_roundtrip = any(
        isinstance(m, dict) and "gameMaterial" in (m.get("extras") or {})
        for m in (materials or []))
    if preserve or is_roundtrip:
        return None, is_roundtrip
    stem = tex_stem_override or os.path.splitext(os.path.basename(output_path))[0]
    return stem, is_roundtrip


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
    parser.add_argument("--vfmt", type=int, default=None, choices=(3, 7),
                        help="Vertex format: 3 = 24 B/vert, 7 = 32 B/vert with "
                             "UV tangents. Default: auto — 7 when the selected "
                             "family samples a normal map, else 3 "
                             ".")
    parser.add_argument("--game-scale", type=float, default=0.75,
                        help="Game scale divisor (default 0.75: glTF metres; "
                             "FBX cm path uses 75, so 75/100=0.75).  Ignored when "
                             "--auto-scale is given.")
    parser.add_argument("--auto-scale", default=None, metavar="REF_BMA",
                        help="Auto-compute --game-scale so the target matches the "
                             "reference BMA's head height: gs = targetMeshYspan / "
                             "refHeadVEnd-Y (skeleton v_end = world coords, immune "
                             "to adaptive/non-adaptive).  Must equal npz_to_bsa's "
                             "value (both use --game-scale).")
    parser.add_argument("--tex-specular", default=None,
                        help="Override specular texture name (default: from "
                             "glTF image, normalized to <model>_mask_spec.dds)")
    parser.add_argument("--tex-env", default=None,
                        help="Override env cubemap texture name (default: "
                             "cubenv_glass.dds)")
    parser.add_argument("--tex-stem", default=None, metavar="STEM",
                        help="Override the texture name stem used for a "
                             "positive conversion (default: the BMA output "
                             "stem).  Ignored on a bma_to_glb round-trip.")
    parser.add_argument("--preserve-tex-names", action="store_true",
                        default=False,
                        help="Keep the GLB's embedded texture names verbatim "
                             "(as on a bma_to_glb round-trip) instead of "
                             "renaming them to the BMA output stem.")
    parser.add_argument("--diffuse-material", action="store_true", default=False,
                        help="【已弃用，仅兼容旧命令行/旧 GUI】等价于 "
                             "--pbr-policy diffuse（只写 k_diffuse）。单/双面与选族"
                             "无关，用 --two-sided。")
    parser.add_argument("--pbr-policy", choices=mp.PBR_POLICIES, default="auto",
                        help="材质族怎么选（intent，不是族名）："
                             "auto（默认）= 按源贴图角色选族，选中族若没有 "
                             "runtime/语料证据则降级并记账；"
                             "normal = 有法线就强制 k_diffuseomnibump（保法线、丢 "
                             "rough/metal）；"
                             "spec = 用 rough/metal 合成 spec mask 走 D+S+V（丢法线）；"
                             "none = 不合成任何贴图，只写源显式角色（旧语义）；"
                             "diffuse = 强制 k_diffuse，其余角色全部计入 loss。"
                             "引擎 22 族里没有任何族能同时装法线和 spec 掩膜。")
    parser.add_argument("--two-sided", choices=mp.TWO_SIDED_MODES, default="auto",
                        help="单/双面：auto（默认）= 按源语义（glTF "
                             "material.doubleSided），源未声明则单面；on/off 强制。"
                             "写入 57B 头 +0x20 bit0，不换族。")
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
                             "ORIGINAL BSA (the engine composes "
                             "bind[i] × world_anim[i] BY INDEX).  No-op "
                             "(skip) when the sequences already match.")

    parser.add_argument("--game-material-json", default=None, metavar="PATH",
                        help="Read the material numeric parameters from a JSON "
                             "sidecar written by bma_to_glb --game-material-json "
                             "instead of the GLB material extras.  Blender drops "
                             "GLB extras on import/export but never touches a "
                             "sidecar file, so this survives a Blender "
                             "round-trip.  Falls back to extras on read failure.")

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input GLB not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    # ── Auto game_scale（mesh 端权威）─────────────────────────────
    if args.auto_scale:
        from auto_game_scale import compute_game_scale, source_head_y_from_bma
        if not os.path.isfile(args.auto_scale):
            print(f"[error] --auto-scale ref BMA not found: {args.auto_scale}",
                  file=sys.stderr)
            sys.exit(1)
        h = source_head_y_from_bma(args.auto_scale)
        gs = compute_game_scale(args.input, h)
        args.game_scale = gs
        print(f"[info] --auto-scale: source head Y={h:.4f}, "
              f"--game-scale={gs:.4f} (npz_to_bsa must use the same value)")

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

    # ── Winding normalization (engine front-face convention) ─────
    # AI sources (Trellis/Hunyuan) wind opposite to the engine convention;
    # with k_diffuse backface culling the outward surface is culled -> see-through.
    # See the pipeline contract "绕序（winding）全局约定不变量".
    normalize_winding(mesh_data)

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

    # ── Texture naming (2026-09-27, 09-27-glb-pipeline-audit-fixes) ────
    # Positive conversion names the material textures after the BMA OUTPUT
    # stem ("贴图名 = BMA 输出名", the pipeline contract); a bma_to_glb round-trip
    # (any material carries extras.gameMaterial, written by bma_to_glb) must
    # PRESERVE the embedded original names.  Overridable via --tex-stem /
    # --preserve-tex-names. Evidence: the design notes.
    rename_stem, is_roundtrip_gltf = _resolve_tex_naming(
        args.output, gltf.get("materials"),
        tex_stem_override=args.tex_stem,
        preserve=args.preserve_tex_names)
    _why = (" (bma_to_glb round-trip detected)" if is_roundtrip_gltf
            else " (--preserve-tex-names)" if args.preserve_tex_names else "")
    print(f"[info] Texture naming: "
          f"{'preserve embedded names' if rename_stem is None else f'BMA output stem {rename_stem!r}'}"
          f"{_why}")

    # ── 2026-08-27 fragment/mat_id 分块保留: detect multi-material ─────
    # bma_to_glb exports one glTF primitive + material per BMA mat_id.  On
    # read-back the distinct primitive material indices ARE the mat_ids
    # (skin.mat_ids records per-vertex material index, default 0).  When >1
    # distinct mat exists, restore per-mat material blocks (mat_count>1) and
    # thread vert_mat so _greedy_grouping keeps mat boundaries clean (spec
    # the pipeline contract "fragment/mat_id 分块保留"). Single-material GLB
    # (mesh2motion / third-party) keeps the historical single-block path.
    distinct_mats = sorted({m for m in (skin_data.mat_ids or [])})
    multi_mat = len(distinct_mats) > 1

    # ── Per-material texture sets + material blocks ────────────────────
    # textures[i] = _extract_gltf_textures (first-set, historical) for i == 0;
    # for multi-material each distinct mat gets its own set via
    # _extract_gltf_textures_per_mat (exact imageIndices from extras).
    textures_list: List[dict] = []
    if not multi_mat:
        textures_list.append(_extract_gltf_textures(
            gltf, buf, model_base, base_dir, stem_override=rename_stem,
            is_roundtrip=is_roundtrip_gltf))
    else:
        for mid in distinct_mats:
            _mat_stem = f"{rename_stem}_m{mid}" if rename_stem else None
            textures_list.append(
                _extract_gltf_textures_per_mat(
                    gltf, buf, base_dir, mid, stem_override=_mat_stem,
                    is_roundtrip=is_roundtrip_gltf))

    if args.diffuse_material:
        # Alias for the retired flag; see fbx_to_bma for why.
        print("[warn] --diffuse-material is deprecated; treated as "
              "--pbr-policy diffuse (writes k_diffuse only).  For culling use "
              "--two-sided, the family is never chosen for it.")
        args.pbr_policy = "diffuse"

    _mats_arr = gltf.get("materials") or []

    def _gm_for(mid: int) -> dict:
        if not (0 <= mid < len(_mats_arr)):
            return {}
        return ((_mats_arr[mid] or {}).get("extras") or {}).get("gameMaterial") or {}

    # ── Two-sided: glTF material.doubleSided ─────────
    if multi_mat:
        _src_two_sided: Optional[bool] = False
        for _mid in distinct_mats:
            if _mid < len(_mats_arr) and bool((_mats_arr[_mid] or {}).get("doubleSided")):
                _src_two_sided = True
                break
    else:
        _src_two_sided = None
        for _m in _mats_arr:
            if isinstance(_m, dict) and bool(_m.get("doubleSided")):
                _src_two_sided = True
                break
    two_sided = mp.resolve_two_sided(args.two_sided, _src_two_sided)
    print(f"[info] Two-sided: {int(two_sided)} "
          f"(source={'unset' if _src_two_sided is None else int(_src_two_sided)}, "
          f"mode={args.two_sided})")

    # ── Family selection ────────
    plans: List[mp.MaterialPlan] = []
    for _k, _t in enumerate(textures_list):
        _mid = distinct_mats[_k] if multi_mat else 0
        _gm = _gm_for(_mid)
        _default_env = args.tex_env or "cubenv_glass.dds"
        _roles = dict(_t.get("roles") or {})
        if args.tex_specular:
            _roles[mp.ROLE_SPECULAR] = args.tex_specular
        _colors = {k: _gm[k] for k in
                   ("cLuminosity", "cDiffuse", "cSpecular", "cEnv",
                    "fShadowTransp") if _gm.get(k) is not None}

        # Exact round-trip: the glb carries the original family + param→image
        # map (written by bma_to_glb).  Re-deriving the family from roles
        # would change e.g. k_bumpspecular into k_diffuseomnibump.
        _ex_family = _gm.get("shaderType")
        _ex_params = _gm.get("paramImages")
        if is_roundtrip_gltf and isinstance(_ex_family, str) and isinstance(_ex_params, dict):
            _images = gltf.get("images") or []
            _tex: Dict[str, str] = {}
            for _param, _i in _ex_params.items():
                if not isinstance(_i, int) or not (0 <= _i < len(_images)):
                    continue
                _nm = image_name(gltf, _i) or f"image_{_i}"
                _tex[_param] = os.path.splitext(os.path.basename(_nm))[0] + ".dds"
            _plan = mp.plan_from_shader(
                _ex_family, _tex, two_sided=two_sided, values=_colors,
                shader_params_hex=_gm.get("shaderParams") or "")
            plans.append(_plan)
            print(_plan.report())
            continue

        _has_pbr = (mp.ROLE_ROUGHNESS in _roles or mp.ROLE_METALLIC in _roles)
        _spec_mask = ""
        if (not _roles.get(mp.ROLE_SPECULAR) and _has_pbr
                and args.pbr_policy != "none" and not args.preserve_tex_names
                and (args.pbr_policy == "spec"
                     or mp.ROLE_NORMAL not in _roles)):
            # Genuine D+S path only — NOT the old "mask to get a
            # double-sided template" hack.
            _mask_name = _spec_mask_name(_t, model_base, _k)
            _rc = 1 if _t.get("pbr_packed") else 0   # glTF ORM: G = roughness
            _mc = 2 if _t.get("pbr_packed") else 0   # glTF ORM: B = metallic
            _rgba = _synthesize_spec_mask_rgba(
                _t.get("content_diffuse"), _t.get("content_rough"),
                _t.get("content_metal"), 1024,
                rough_channel=_rc, metal_channel=_mc)
            if _rgba is not None:
                _t["specular_rgba"] = _rgba
                _t["specular"] = _mask_name
                _spec_mask = _mask_name
                print(f"[info] material {_k}: synthesized spec mask from "
                      f"roughness/metallic -> {_mask_name}")
        _plan = mp.resolve_plan(
            _roles, pbr_policy=args.pbr_policy, default_env=_default_env,
            tex_spec_mask=_spec_mask, two_sided=two_sided, colors=_colors)
        plans.append(_plan)
        print(_plan.report())

    textures = textures_list[0]
    tex_name = textures["diffuse"]
    tex_specular = textures["specular"]
    tex_env = plans[0].tex.get("texEnv") or args.tex_env or textures["env"]
    if tex_name:
        print(f"[info] Diffuse:  {tex_name}")
    else:
        print("[info] No diffuse texture, using untextured shader")
    print(f"[info] Specular: {tex_specular}")
    print(f"[info] Env:      {tex_env}")

    # ── Vertex format: normal families need VFMT7 s/t ──
    needs_tangents = any(p.needs_tangents for p in plans)
    if args.vfmt is None:
        args.vfmt = 7 if needs_tangents else 3
        if needs_tangents:
            print("[info] Normal map selected -> vfmt 7 (32 B/vert, UV tangents)")
    elif needs_tangents and args.vfmt != 7:
        print("[error] the selected family samples a normal map, but --vfmt 3 "
              "has no s/t vectors. Use "
              "--vfmt 7, or --pbr-policy spec to drop the normal.",
              file=sys.stderr)
        sys.exit(1)

    # ── Export embedded textures (DXT1/DXT5 next to the BMA) ─────
    out_dir = os.path.dirname(args.output) or "."
    for _k, _t in enumerate(textures_list):
        if not (_t.get("content_diffuse") or _t.get("content_specular")
                or _t.get("content_normal") or _t.get("content_emissive")
                or _t.get("specular_rgba")):
            print(f"[info] material {_k}: no embedded texture content; "
                  f"skipping DDS export")
            continue
        _stem = (os.path.splitext(os.path.basename(_t["diffuse"]))[0]
                 if _t.get("diffuse") else f"{model_base}_m{_k}")
        _prune_unkept_textures(_t, plans[_k])
        export_embedded_textures(
            _t, out_dir, _stem,
            env_top=args.env_top, env_bottom=args.env_bottom,
            want_env=("texEnv" in plans[_k].tex and args.tex_env is not None))

    alpha = build_alpha_json(
        None, mainscale,
        tex_name, tex_specular, tex_env,
        args.vfmt,
        skeleton, skin_data, mesh_data,
        add_dummy_bones_flag=True,
        game_scale=args.game_scale,
        vert_mat=skin_data.mat_ids if multi_mat else None,
    )

    obj = build_obj_data(mesh_data, flip_v=args.flip_v, game_scale=args.game_scale)

    # Recompute mainscale from game-unit positions (same as FBX path)
    mainscale = compute_mainscale(obj.positions)
    alpha["mainscale"] = mainscale
    print(f"       Mainscale (game-unit): {mainscale:.4f}")

    verify_data_consistency(obj, alpha)

    _patch_bone_flags(alpha["bones"])
    print("       Bone flags patched")

    # ── Material brightness params (production-loop extras) ─────────
    # bma_to_glb writes the ORIGINAL numeric material params
    # (cLuminosity/cDiffuse/cSpecular/cEnv/fShadowTransp) into the glTF
    # material extras.gameMaterial (glTF pbrMetallicRoughness has no such
    # concept).  Restore them here so read-back BMA matches the original —
    # without this imp.bma (cLuminosity=0, cEnv=0.804) comes back with the
    # bma_writer template defaults (0.306/0.988) → over-bright in-game
    # (2026-08-06 偏亮 fix, the pipeline contract "材质亮度参数透传").
    # No-extras GLB (mesh2motion / third-party) keeps the template defaults.
    # 2026-08-27 multi-material: game_mat[mat_id] carries EACH mat's extras.
    game_mat: Dict[str, Any] = {}
    _mats_arr = gltf.get("materials") or []
    if not multi_mat:
        for _m in _mats_arr:
            _ex = (_m.get("extras") or {}).get("gameMaterial") or {}
            if _ex:
                game_mat = _ex
                break
    else:
        for mid in distinct_mats:
            if mid < len(_mats_arr):
                _ex = (_mats_arr[mid].get("extras") or {}).get("gameMaterial") or {}
                if _ex:
                    game_mat[mid] = _ex
    if args.game_material_json:
        try:
            with open(args.game_material_json, "r", encoding="utf-8") as _f:
                _j = json.load(_f)
            if isinstance(_j, dict) and isinstance(_j.get("materials"), dict):
                game_mat = {int(k): v for k, v in _j["materials"].items()
                            if isinstance(v, dict)}
            elif isinstance(_j, dict):
                game_mat = ({mid: _j for mid in distinct_mats}
                            if multi_mat else _j)
            else:
                print(f"[warn] --game-material-json {args.game_material_json} "
                      f"is not a JSON object -- falling back to extras")
            print(f"[info] Material params from JSON: "
                  f"{args.game_material_json}")
        except Exception as e:
            print(f"[warn] Failed to read --game-material-json "
                  f"{args.game_material_json}: {e} -- falling back to extras")

    if game_mat:
        print(f"[info] Material extras (gameMaterial): {game_mat}")

    # ── Multi-material block assembly (2026-08-27, 2026-10-23) ──
    # write_bma's preserved-material path (alpha["material_data"]) emits
    # mat_count = count(texDiffuse); concatenating one rebuilt block per
    # distinct mat yields the correct mat_count>1.  Each block comes from that
    # material's resolved plan (family + 57B header flags), not the legacy
    # "spec vs diffuse" switch.
    if multi_mat:
        mat_blocks: List[bytes] = [_plan_block(_p) for _p in plans]
        import base64
        alpha["material_data"] = base64.b64encode(b"".join(mat_blocks)).decode()
        print(f"[info] Multi-material: {len(distinct_mats)} block(s), "
              f"mat_ids={distinct_mats}, families={[p.family for p in plans]}")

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
            c_luminosity=plans[0].values.get("cLuminosity"),
            c_diffuse=plans[0].values.get("cDiffuse"),
            c_specular=plans[0].values.get("cSpecular"),
            c_env=plans[0].values.get("cEnv"),
            f_shadow_transp=plans[0].values.get("fShadowTransp"),
            family=plans[0].family,
            tex_params=plans[0].tex,
            material_values=plans[0].values,
            two_sided=two_sided,
            shader_params=(bytes.fromhex(plans[0].shader_params_hex)
                           if len(plans[0].shader_params_hex) == 114
                           else (_DEFAULT_SHADER_PARAMS
                                 if plans[0].family.startswith("k_specularenv")
                                 else None)),
        )
        print(f"[ok] Successfully wrote {args.output}")
    except Exception as e:
        print(f"[error] BMA write failed: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)

    # ── Reorder bone order to an original BMA reference (optional) ──
    # Blender re-exports joints in a different order than the original
    # BMA; the engine pairs bind[i] × world_anim[i] BY INDEX, so a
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
