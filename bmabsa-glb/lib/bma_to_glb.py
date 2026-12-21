#!/usr/bin/env python3
"""
BMA+BSA → GLB converter — production REVERSE, art-space output (pure stdlib).

Reads a King's Bounty: Crossworlds ``.bma`` (skinned mesh) and optional
``.bsa`` (animation) and writes an **art-space** ``.glb`` (metres, Y-up,
native bone names, single mesh primitive, JOINTS_0 = global joint indices
minus the 3 dummy bones) that the forward production pipeline
(``glb_to_bma.py`` / ``glb_to_bsa.py``) can read back into a file
comparable with the original — the production loop
(game BMA/BSA → glb → Blender edit → glb_to_bma/glb_to_bsa → game),
compatible with mesh2motion (same glb_to_bma/glb_to_bsa contract).

**2026-08-07 variant D art-space contract**:
the whole GLB is the **S=diag(1,1,-1)** conjugate of the verbatim structure
(since 2026-09-28; was Ry180 before — RH→LH mirror fix, the pipeline contract
"RH→LH handedness 修正").  ``S`` keeps X/Y and negates Z (det=-1), matching
the corrected forward convention (l=+x).  The structure stays scaled to metres —
dummies stripped, JOINTS_0 = gj−3, animation de-conjugated, and **no
Armature node**: the root real bone (BMA parent < 3) IS the scene root
(skin.skeleton points at it).  glb_to_bsa's root-bone ×100 is now ADAPTIVE
(detects the 0.01 scale baked into the root world rotation block of
Blender-exported files), so this all-metre output (rs≈1.0) reads back
without any scale cancellation.

This is the INVERSE of the forward GLB production conventions
 — NOT the
verbatim roundtrip tools (``bma_to_gltf.py`` / ``gltf_to_bma.py``), which
stay in game space and must not be fed into the forward production path
(double-transform).

Usage:
    python bma_to_glb.py models/imp.bma out/imp.glb \
        [--bsa animation/imp_idle.bsa] [--game-scale 0.75] \
        [--anim-game-scale 0.75] [--fps 30]

Conventions (inverse table, the pipeline contract 反向生产管线, 2026-08-06 S 版):
  - Vertices/normals: **render space** (non-adaptive ``(v+1)/2`` — the
    engine renders ``raw/mainscale`` while bms_reader decodes
    ``sx*2/512−1``; 2026-08-05 engine-skinning-formula research) then
    art-space ``(px*gs, py*gs, -pz*gs)`` / normals ``(nx, ny, -nz)``
    (gs=0.75, normals unscaled).  **S on every field** (POSITION,
    IBM, node rest, animation) so bind/anim/verts stay mutually consistent
    (P·S·v ≠ S·P·v only if S is applied to one field alone).
  - Skeleton: **dummies stripped** — only real bones 3..N-1 become glTF
    nodes (bip01 = node0, the scene root — 2026-08-07 variant D removed the
    Armature(scale 0.01) parent node because it crushed Blender's bone
    display 100× into a millimetre "star" and spawned a placeholder
    Icosphere for skin.skeleton).  Node rest = conjugate of the verbatim
    jointWorld (``jw_rot`` S-conjugated: negate ``-m[2],-m[6],-m[8],-m[9]``,
    ``jw_pos`` ``(x, y, -z)``), local = inv(parent_jw)×child_jw (mat3:
    ``local_R = R_p^T·R_c``, ``local_t = R_p^T·(t_c−t_p)``).  The root real
    bone (BMA parent < 3) has no parent — it is the glTF scene root and
    skin.skeleton points at it.
  - IBM = ``S·B·S`` (S conjugate of the BMA bind, translation ×gs
    metres) column-major ``[m0,m1,-m2,0, m4,m5,-m6,0, -m8,-m9,m10,0,
    m12*gs,m13*gs,-m14*gs,1]``.  **Unit rotation — never bake the
    Armature scale into IBM** (Blender pick_bind_pose misplaces non-root
    bones 100×).
  - JOINTS_0: slot→global via per-group bone_remap, then −3 (dummy
    offset; real bones only).  gj<3/255 → joint 0 fallback (weight is 0
    there in valid data).
  - WEIGHTS_0: BMA weights DWORD → 4 bytes → float /255.
  - Animation: BSA **de-conjugated** quat ``(-qx,-qy,qz,qw)``, pos
    ``(tx*gs, ty*gs, -tz*gs)`` (gs=0.75 → metres), LINEAR channels,
    t = fi/fps.  One trailing guard key keeps glb_to_bsa's
    floor(duration*fps)+1 frame count from dropping the last frame
    (float32 times make duration*fps just under an integer otherwise).
  - UV: verbatim (no flip; V=0 top = game = glTF convention).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
from typing import Any, Dict, List, Optional, Tuple

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bms_reader import read_bms
from bsa_io import read_bsa
from bma_to_gltf import _build_vert_to_group_map
from bma_writer import iter_material_entries, family_of

_GLB_MAGIC = 0x46546C67      # b'glTF'
_CHUNK_JSON = 0x4E4F534A     # b'JSON'
_CHUNK_BIN = 0x004E4942      # b'BIN\0'
_DUMMY_COUNT = 3
# 2026-08-07 variant D: NO Armature node (the variant C value 0.01 as a
# glTF node scale is gone).  glb_to_bsa now adaptively detects the 0.01
# scale baked into a Blender-exported root bone world (rs≈0.01) and only
# then multiplies by 100; variant D output (rs≈1.0, all-metre) needs no
# cancellation.  The 2026-08-04 "cm-frame channels under an Armature
# scale" convention remains dead — channels are all-metre.
_TARGET_ARRAY = 34962        # glTF ARRAY_BUFFER
_TARGET_INDEX = 34963        # glTF ELEMENT_ARRAY_BUFFER


# ── Matrix / quaternion helpers ────────────────────────────────────


def _conjugate_world_bind(m: List[float]) -> List[float]:
    """S conjugation S·m·S, S = diag(1,1,-1) (standard row-major, T at [12,13,14]).

    [2026-09-28] RH→LH mirror (det=-1): keep X/Y, negate Z.  Translation
    (tx,ty,tz) → (tx,ty,-tz); rotation elements with exactly one index equal
    to 2 are negated.  Involution: applying twice recovers m.
    Uses standard row-major (T at [12,13,14]) to stay consistent with
    `_mat4_mul` / `_mat4_inv` (2026-08-05 fix: previously T at [3,7,11],
    which desynced bone rest TRS from the mesh → 皮骨分离 + 手错位).
    """
    return [
         m[0],   m[1],  -m[2],   0.0,
         m[4],   m[5],  -m[6],   0.0,
        -m[8],  -m[9],   m[10],  0.0,
         m[12],  m[13], -m[14],  1.0,
    ]


def _mat4_mul(a: List[float], b: List[float]) -> List[float]:
    """4×4 row-major matrix multiply: a × b (16 floats each)."""
    out = [0.0] * 16
    for r in range(4):
        for c in range(4):
            s = 0.0
            for k in range(4):
                s += a[r * 4 + k] * b[k * 4 + c]
            out[r * 4 + c] = s
    return out


def _mat4_inv(m: List[float]) -> List[float]:
    """Invert a 4×4 matrix (row-major 16 floats).  Pure stdlib adjugate."""
    a = m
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
    return [
        b00*inv_det, b01*inv_det, b02*inv_det, b03*inv_det,
        b10*inv_det, b11*inv_det, b12*inv_det, b13*inv_det,
        b20*inv_det, b21*inv_det, b22*inv_det, b23*inv_det,
        b30*inv_det, b31*inv_det, b32*inv_det, b33*inv_det,
    ]


def _mat3_to_quat(m: List[float]) -> Tuple[float, float, float, float]:
    """Stable mat3→quat (Shepperd's 4-branch), returns (x, y, z, w).

    Input: 9 floats, row-major 3×3 (near-orthonormal).  glTF rotation
    order is (x, y, z, w).
    """
    m00, m01, m02 = m[0], m[1], m[2]
    m10, m11, m12 = m[3], m[4], m[5]
    m20, m21, m22 = m[6], m[7], m[8]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    return (x / n, y / n, z / n, w / n)


def _mat3_transpose(m: List[float]) -> List[float]:
    """3×3 transpose (9 floats, row-major)."""
    return [m[0], m[3], m[6],
            m[1], m[4], m[7],
            m[2], m[5], m[8]]


def _mat3_mul(a: List[float], b: List[float]) -> List[float]:
    """3×3 multiply (row-major): r = a × b."""
    r = [0.0] * 9
    for i in range(3):
        for j in range(3):
            r[i * 3 + j] = (a[i * 3 + 0] * b[0 * 3 + j]
                            + a[i * 3 + 1] * b[1 * 3 + j]
                            + a[i * 3 + 2] * b[2 * 3 + j])
    return r


def _mat3_mul_vec(m: List[float], v: List[float]) -> List[float]:
    """3×3 (row-major) × column vec."""
    return [m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
            m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
            m[6] * v[0] + m[7] * v[1] + m[8] * v[2]]


def _bind_to_wb(bind: List[float], game_scale: float) -> List[float]:
    """Reverse of the production bind formula: BMA bind → forward world bind.

    Forward (fbx_to_bma.skeleton_to_bone_list / glb_to_bma._ibm_to_bind):
      bind = [R_cm | -(R_cm^T·T_cm)/gs; 0|1]   (T at [12,13,14], game units)
      cm = S·wb·S                               (S=diag(1,1,-1) conjugation)
    Inverting (exact — the column-dot forward is undone by a row-dot):
      1. it  = bind[12..14] × game_scale            (metres)
      2. T_cm = -R_cm·it        (since it = -(R_cm^T·T_cm) and R_cm orthonormal
                                 ⇒ T_cm = -R_cm·it)
      3. wb  = conjugate(cm)    (S conjugation is an involution)

    Returns 16 floats standard row-major, T at [12,13,14], in METRES,
    unit rotation.  (2026-08-05: T at [12,13,14] to match _mat4_mul/_mat4_inv.
    NOT changed to conj(inv(bind)) — that produced a star explosion in Blender;
    this construction is paired with glb_to_bma readback.)
    """
    gs = game_scale
    itx = bind[12] * gs
    ity = bind[13] * gs
    itz = bind[14] * gs
    r00, r01, r02 = bind[0], bind[1], bind[2]
    r10, r11, r12 = bind[4], bind[5], bind[6]
    r20, r21, r22 = bind[8], bind[9], bind[10]
    cm = [
        r00, r01, r02, 0.0,
        r10, r11, r12, 0.0,
        r20, r21, r22, 0.0,
        -(r00 * itx + r01 * ity + r02 * itz),
        -(r10 * itx + r11 * ity + r12 * itz),
        -(r20 * itx + r21 * ity + r22 * itz),
        1.0,
    ]
    return _conjugate_world_bind(cm)


def _wb_to_ibm_flat(wb: List[float], arm_scale: float = 1.0) -> List[float]:
    """Forward world bind (row-major, T at [3,7,11]) → glTF column-major
    inverse-bind MAT4 flat (16 floats).

    IBM = inv(wb) in METRES (glTF convention: 1 unit = 1 metre).

    **2026-08-05 (Blender 星形/超大/无骨架 bug 最终定论)**: bma_to_glb 输出
    **全米制 + 无 armature scale 节点**。Blender glTF 导入器
    （``blender_gltf.py set_convert_functions``）用 ``u = 1.0/scale_length``
    统一缩放 mesh 顶点与骨骼矩阵；mesh 米制 + 骨骼米制时任何 scale_length
    下比例/尺寸/骨架/动画都正确。此前的 cm 帧 + arm scale 0.01 约定在
    GUI scale_length≠1 时 mesh 超大/骨架被缩/动画看似不动，已废弃。
    对照 ``out/Taunt.glb`` 仅为 Blender 自身导出约定，不作手工构造标准。

    glTF stores column-major (flat[c*4+r] = M[r][c]), so
    flat = transpose(inv(wb)).
    """
    inv = _mat4_inv(wb)
    flat = [0.0] * 16
    for r in range(4):
        for c in range(4):
            flat[c * 4 + r] = inv[r * 4 + c]
    return flat


# ── BMA data extraction ────────────────────────────────────────────


def _extract_skeleton(mesh: dict, game_scale: float):
    """ALL bones (0..N-1, incl. the 3 dummies) → jointWorld rot/pos + parents.

    **2026-08-06 variant C art-space (S=diag(1,1,-1) since 2026-09-28)**:
    art jointWorld = S conjugate of the verbatim jointWorld:
      - verbatim jw: ``jw_rot = bind 3x3 rows`` (m[0,1,2,4,5,6,8,9,10]),
        ``jw_pos = -(R·t)`` with t = bind[12,13,14] × game_scale (metres)
      - art: jw_rot S-conjugated (``-m[2],-m[6],-m[8],-m[9]`` in row-major flat;
        the other rotation elements unchanged), jw_pos = ``(x, y, -z)`` of the
        verbatim jw_pos.
    Dummies (0-2) are still computed here so parent chains resolve; the
    caller strips them when emitting nodes (JOINTS_0 = gj−3, joints =
    [3..N-1]).  parents = BMA parent indices (unmodified; scene root = -1).
    Returns ``(names, jw_rot, jw_pos, parents)`` — all length N.
    """
    skel = mesh["skeleton"]
    names: List[str] = []
    jw_rot: List[List[float]] = []
    jw_pos: List[List[float]] = []
    parents: List[int] = []
    for bi in range(len(skel)):
        name, parent, *_ = skel[bi]
        m = skel[bi][7]
        itx, ity, itz = m[12] * game_scale, m[13] * game_scale, m[14] * game_scale
        rot = [m[0], m[1], m[2],
               m[4], m[5], m[6],
               m[8], m[9], m[10]]
        t = [-(rot[0] * itx + rot[1] * ity + rot[2] * itz),
             -(rot[3] * itx + rot[4] * ity + rot[5] * itz),
             -(rot[6] * itx + rot[7] * ity + rot[8] * itz)]
        # art-space: conjugate the verbatim jointWorld (S = diag(1,1,-1) mirror)
        names.append(name)
        jw_rot.append([rot[0], rot[1], -rot[2],
                       rot[3], rot[4], -rot[5],
                       -rot[6], -rot[7], rot[8]])
        jw_pos.append([t[0], t[1], -t[2]])
        parents.append(parent)
    return names, jw_rot, jw_pos, parents


def _rest_trs(jw_rot: List[List[float]], jw_pos: List[List[float]],
              parents: List[int]):
    """Bind-pose local TRS per joint, in METRES — art-space mat3 composition.

    Column-vector composition ``world = parent @ local`` ⇒
      local_R = R_parent^T × R_child
      local_t = R_parent^T · (t_child − t_parent)
    Roots (parent < 0) use their own jointWorld.  Formula unchanged from the
    verbatim structure (art-space contract conjugates the jointWorld inputs,
    not the local composition — the art-space contract, item 2).
    """
    n = len(jw_rot)
    out = []
    for i in range(n):
        p = parents[i]
        if p >= 0 and p < n:
            rp_t = _mat3_transpose(jw_rot[p])
            lr = _mat3_mul(rp_t, jw_rot[i])
            lt = _mat3_mul_vec(rp_t, [jw_pos[i][0] - jw_pos[p][0],
                                      jw_pos[i][1] - jw_pos[p][1],
                                      jw_pos[i][2] - jw_pos[p][2]])
        else:
            lr = jw_rot[i]
            lt = list(jw_pos[i])
        lt = [0.0 if abs(v) < 1e-8 else v for v in lt]
        q = _mat3_to_quat(lr)
        out.append(((lt[0], lt[1], lt[2]), q))
    return out


def _extract_mesh(mesh: dict, game_scale: float, n_joints: int,
                  joint_offset: int = _DUMMY_COUNT):
    """Vertex arrays → (pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat).

    **2026-08-06 variant C art-space**:
      - POSITION = ``(px*gs, py*gs, -pz*gs)`` (S = diag(1,1,-1) mirror) with px,py,pz in
        **render space** — for NON-adaptive files the reader decode space
        ``v["pos"]`` (``sx*2/512−1``) differs from the engine render space
        (``raw/mainscale``); the engine renders ``(decode+1)/2``, so this
        applies that so the mesh wraps the skeleton (2026-08-05
        engine-skinning-formula research).  Adaptive files decode == render.
      - NORMAL = ``(nx, ny, -nz)`` (unit vectors — no scale).
      - JOINTS_0 = slot→global (bone_remap) then **−3** (dummy offset —
        joints list = [3..N-1], real bones only).  gj<3/255 → joint 0
        fallback (weight is 0 there in valid data).
      - UV verbatim, WEIGHTS_0 /255.

    **2026-08-08 空 joints 修复（08-08-batch-models-bma-face-dds-upscale）**：
    ``joint_offset`` 参数 = 正常模型 3（dummy 剥离，gj≥3 → ji=gj−3，gj<3 是 dummy
    非关节 → fallback 0）；骨骼数 ≤3 的 BMA（30 个：a_diablo_*platform / sea_* /
    windmill01 / codelock-* 等）不剥离 dummy，全部骨骼都是真实 joints（boxl12 /
    bone01 等），``joint_offset=0`` → ``ji=gj`` 直接映射（gj<3 不再是"dummy"，而是
    真实关节）。gj==255（NO_BONE）恒 fallback 0。
    """
    verts = mesh["verts"]
    indices = mesh["indices"]
    groups = mesh["groups"]
    vert_to_group = _build_vert_to_group_map(indices, groups, len(verts))

    def _group_remap(gi: int) -> list:
        if 0 <= gi < len(groups):
            g = groups[gi]
            remap = g.get("bone_remap", []) if isinstance(g, dict) else g[6]
            if remap:
                return remap
        return list(range(16))

    pos_flat: List[float] = []
    nrm_flat: List[float] = []
    uv_flat: List[float] = []
    joints_flat: List[int] = []
    weights_flat: List[float] = []
    gs = game_scale  # game units → metres (default 0.75)
    # 2026-08-05 (engine-skinning-formula research): bms_reader decodes
    # NON-adaptive vertices as ``sx*2/512−1`` (OBJ-export math inverse), but
    # the engine renders ``raw/mainscale`` — a different affine space.
    # v_render = (v_decode+1)/2. Using decode-space verts shifts the mesh
    # away from the skeleton (皮骨分离 + 手部错位) for original non-adaptive
    # files (imp/demon/archer …). Adaptive files decode == render space.
    #
    # 2026-09-12 M1 correction (D13): the ``(p+1)/2`` compensation belongs to
    # non-adaptive **BMS** only. bms_reader.py:241-258 decodes non-adaptive
    # **BMA** as ``sx/scale`` (same as adaptive), so applying ``(p+1)/2`` to a
    # non-adaptive BMA is a stale producer/consumer mismatch. Gate on
    # ``not is_bma``, not on ``not adaptive`` alone.
    non_adaptive = not bool(mesh.get("adaptive", True))
    is_bma = bool(mesh.get("is_bma", True))
    for vi, v in enumerate(verts):
        px, py, pz = v["pos"]
        if non_adaptive and not is_bma:
            px, py, pz = (px + 1.0) / 2.0, (py + 1.0) / 2.0, (pz + 1.0) / 2.0
        pos_flat.extend([px * gs, py * gs, -pz * gs])
        nx, ny, nz = v["normal"]
        nrm_flat.extend([nx, ny, -nz])
        u, vt = v["uv"]
        uv_flat.extend([u, vt])
        bones = v.get("bones", [0, 0, 0, 0])
        w_raw = v.get("weights", 0)
        w = [(w_raw >> (i * 8)) & 0xFF for i in range(4)]
        remap = _group_remap(vert_to_group[vi])
        for b_i in range(4):
            slot = bones[b_i] if b_i < len(bones) else 0
            gj = remap[slot] if (slot != 255 and slot < len(remap)) else 255
            # joints list (see convert): [3..N-1] when dummies are stripped
            # (joint_offset=3), ALL bones 0..N-1 for ≤3-bone files
            # (joint_offset=0).  gj==255/NO_BONE → joint 0 fallback (weight
            # is 0 there in valid data).
            if gj != 255 and gj >= joint_offset:
                ji = gj - joint_offset
                joints_flat.append(min(ji, n_joints - 1) if n_joints else 0)
            else:
                joints_flat.append(0)
            weights_flat.append(w[b_i] / 255.0)
    return pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat


def _extract_mesh_per_mat(mesh: dict, game_scale: float, n_joints: int,
                          joint_offset: int = _DUMMY_COUNT):
    """Per-mat vertex arrays → ``{mat_id: (pos, nrm, uv, joints, weights,
    indices)}`` with each mat an independent vertex sub-stream.

    **2026-08-27 fragment/mat_id 分块保留**: multi-material BMA (amelie2/3 rider/horse/wings) must export
    one glTF primitive per mat_id so Blender can select/replace each part.
    Per-mat extraction:
      1. The mat's vertex set = every vertex referenced by ANY of its
         groups' index ranges (NOT ``_build_vert_to_group_map`` — a vertex
         shared across groups would otherwise be claimed by the first mat).
      2. Per-mat ``vert→group`` map = first group **within this mat** that
         references the vertex → per-mat bone_remap (a cross-mat shared
         vertex is duplicated into both streams, each using its own mat's
         remap; spec notes cross-mat sharing is 0 in real files).
      3. Per-mat JOINTS_0/WEIGHTS_0 derived with that mat's remap; indices
         re-mapped to the mat's local vertex sub-range.

    All other formulas (render space + S + ×gs POSITION, −3 JOINTS_0,
    joint_offset semantics) are identical to ``_extract_mesh``.
    """
    verts = mesh["verts"]
    indices = mesh["indices"]
    groups = mesh["groups"]
    gs = game_scale
    non_adaptive = not bool(mesh.get("adaptive", True))
    is_bma = bool(mesh.get("is_bma", True))

    def _group_remap(gi: int) -> list:
        if 0 <= gi < len(groups):
            g = groups[gi]
            remap = g.get("bone_remap", []) if isinstance(g, dict) else g[6]
            if remap:
                return remap
        return list(range(16))

    mat_ids: List[int] = []
    seen_mats = set()
    for g in groups:
        mid = g[1] if isinstance(g, dict) else g[1]
        if mid not in seen_mats:
            seen_mats.add(mid)
            mat_ids.append(mid)
    mat_ids.sort()

    out = {}
    for mid in mat_ids:
        mat_groups = [gi for gi, g in enumerate(groups)
                      if (g.get("mat_id") if isinstance(g, dict) else g[1]) == mid]
        # 1) per-mat vert→group (first group within this mat)
        mat_vert_to_group: Dict[int, int] = {}
        for gi in mat_groups:
            g = groups[gi]
            start = g.get("idx_off", 0) if isinstance(g, dict) else g[2]
            count = g.get("idx_sz", 0) if isinstance(g, dict) else g[3]
            end = min(start + count, len(indices))
            for j in range(start, end):
                vi = indices[j]
                if 0 <= vi < len(verts) and vi not in mat_vert_to_group:
                    mat_vert_to_group[vi] = gi
        # 2) mat vertex list in first-occurrence order
        mat_verts: List[int] = []
        mat_vset = set()
        for gi in mat_groups:
            g = groups[gi]
            start = g.get("idx_off", 0) if isinstance(g, dict) else g[2]
            count = g.get("idx_sz", 0) if isinstance(g, dict) else g[3]
            end = min(start + count, len(indices))
            for j in range(start, end):
                vi = indices[j]
                if 0 <= vi < len(verts) and vi not in mat_vset:
                    mat_vset.add(vi)
                    mat_verts.append(vi)
        local_of = {gv: li for li, gv in enumerate(mat_verts)}

        pos_flat: List[float] = []
        nrm_flat: List[float] = []
        uv_flat: List[float] = []
        joints_flat: List[int] = []
        weights_flat: List[float] = []
        for gv in mat_verts:
            v = verts[gv]
            px, py, pz = v["pos"]
            if non_adaptive and not is_bma:
                px, py, pz = (px + 1.0) / 2.0, (py + 1.0) / 2.0, (pz + 1.0) / 2.0
            pos_flat.extend([px * gs, py * gs, -pz * gs])
            nx, ny, nz = v["normal"]
            nrm_flat.extend([nx, ny, -nz])
            u, vt = v["uv"]
            uv_flat.extend([u, vt])
            bones = v.get("bones", [0, 0, 0, 0])
            w_raw = v.get("weights", 0)
            w = [(w_raw >> (i * 8)) & 0xFF for i in range(4)]
            remap = _group_remap(mat_vert_to_group[gv])
            for b_i in range(4):
                slot = bones[b_i] if b_i < len(bones) else 0
                gj = remap[slot] if (slot != 255 and slot < len(remap)) else 255
                if gj != 255 and gj >= joint_offset:
                    ji = gj - joint_offset
                    joints_flat.append(min(ji, n_joints - 1) if n_joints else 0)
                else:
                    joints_flat.append(0)
                weights_flat.append(w[b_i] / 255.0)
        # 3) re-map indices to the mat's local vertex range
        mat_indices: List[int] = []
        for gi in mat_groups:
            g = groups[gi]
            start = g.get("idx_off", 0) if isinstance(g, dict) else g[2]
            count = g.get("idx_sz", 0) if isinstance(g, dict) else g[3]
            end = min(start + count, len(indices))
            for j in range(start, end):
                vi = indices[j]
                mat_indices.append(local_of[vi])
        out[mid] = (pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat,
                    mat_indices)
    return out


def _extract_animation(frames: list, n_joints: int, anim_gs: float, fps: float,
                       joint_offset: int = _DUMMY_COUNT):
    """BSA frames → (times, trans, rots) channel arrays in METRES.

    **2026-08-06 variant C art-space (de-conjugated; S since 2026-09-28)**:
    BSA locals are S=diag(1,1,-1)-conjugated (quat ``(-qx,-qy,qz,qw)``, pos
    ``(tx*gs, ty*gs, -tz*gs)`` with gs=game_scale default 0.75 → metres) — the
    inverse of the forward pipeline's conjugation, so glb_to_bsa's
    ``_conjugate_quat`` / ``_conjugate_pos`` read the original BSA values back.
    Bone index = ``ji
    + DUMMY_COUNT`` (BSA frame slots 3..N-1 are the real bones; the 3 dummy
    identities are skipped).  One trailing guard key (duplicated output)
    keeps glb_to_bsa's frame count from dropping the last frame.

    **2026-08-08 空 joints 修复**: ``joint_offset`` = 3（正常，跳过 dummy 槽）或
    0（骨骼数 ≤3 的 BMA 不剥离 dummy，BSA 槽 0..bc-1 全是真实骨骼）。
    """
    n_frames = len(frames)
    times = [fi / fps for fi in range(n_frames)]
    times.append(times[-1] + 0.5 / fps)
    trans: List[List[float]] = [[] for _ in range(n_joints)]
    rots: List[List[float]] = [[] for _ in range(n_joints)]
    for fi in range(n_frames):
        fr = frames[fi]
        for ji in range(n_joints):
            pos_g, quat_g = fr[ji + joint_offset]  # real bones (see docstring)
            qx, qy, qz, qw = quat_g
            tx, ty, tz = pos_g
            trans[ji].extend([tx * anim_gs, ty * anim_gs, -tz * anim_gs])
            rots[ji].extend([-qx, -qy, qz, qw])
    for ji in range(n_joints):
        trans[ji].extend(trans[ji][-3:])
        rots[ji].extend(rots[ji][-4:])
    return times, trans, rots


def _split_material_blocks(raw: bytes) -> List[bytes]:
    """Split ``material_data_raw`` into per-mat blocks (one per mat_id).

    **2026-08-27 fragment/mat_id 分块保留**: block start = a **vt=0 shader-params entry** (k_specularenvspecmask
    / k_diffuse / bare ``diffuse``).  Parse the entry stream with key_len
    boundaries — NOT key-name search.  Verified against
    models/amelie2.bma: 1142B → 2 blocks (11 entries each), 0 leftover.

    Returns blocks in stream order == mat_id order (BMA mat_id indexes into
    this array).  Falls back to [raw] when no vt=0 entry found (defensive).
    """
    if not raw:
        return []
    starts: List[int] = []
    pos = 0
    n = len(raw)
    while pos + 4 <= n:
        key_len = struct.unpack("<I", raw[pos:pos + 4])[0]
        if key_len == 0 or key_len > 256:
            break
        key_start = pos + 4
        key_end = key_start + key_len
        if key_end + 1 + 4 > n or raw[key_end] != 0:
            break
        vt = struct.unpack("<I", raw[key_end + 1:key_end + 5])[0]
        data_start = key_end + 5
        if vt == 0:
            starts.append(pos)
            size = 57
        elif vt == 2:
            size = 4
        elif vt == 4:
            size = 16
        elif vt == 5:
            size = 80
        elif vt == 6:
            if data_start + 4 > n:
                break
            dlen = struct.unpack("<I", raw[data_start:data_start + 4])[0]
            size = 4 + dlen + 1
        else:
            break
        pos = data_start + size
    if not starts:
        return [raw]
    blocks = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else n
        blocks.append(raw[s:e])
    return blocks


def _extract_material_textures(raw: bytes) -> Dict[str, str]:
    """Parse texDiffuse/texSpecular/texEnv paths from ONE material block.

    ``bms_reader`` only extracts texDiffuse into ``mesh["tex_names"]``; the
    specular/env entries use the same key→path pattern inside
    ``mesh["material_data_raw"]``.  This replicates the texDiffuse scan
    (bms_reader.py:171-181) generically: for a NUL-terminated ASCII key K at
    index idx, the following type-6 string entry is
    ``... K \\0 u32 type(6) u32 path_len path \\0 ...``, so
    ``path_len = u32 @ idx+len(K)+5`` and ``path @ idx+len(K)+9``
    (bms_reader's ``idx+15`` is the special case len(b"texDiffuse")=10 →
    10+1+4 = 15).  Verified against imp.bma bytes (2026-08-06):
    texDiffuse=imp_diff.dds / texSpecular=imp_mask_spec.dds /
    texEnv=cubenv_gold.dds.

    **2026-08-27**: parameter changed from ``mesh`` to the raw block bytes so
    multi-material files parse each mat's block independently.

    Returns a dict {``texDiffuse``: path, ``texSpecular``: path,
    ``texEnv``: path} for the keys found (missing keys are absent).

    **2026-10-23**: rewritten on ``iter_material_entries`` so ANY type-6
    parameter of the 22 families (texNormal / texMixed / texLumiMap /
    texEnvmask …) is returned, not just the three legacy keys.
    """
    return dict(_extract_texture_params(raw))


def _extract_material_params(raw: bytes) -> Dict[str, Any]:
    """Parse the numeric material-block params from ONE material block.

    glTF (pbrMetallicRoughness) has no cLuminosity/cDiffuse/cSpecular/cEnv/
    fShadowTransp concept, so bma_to_glb carries them in the glTF material
    ``extras.gameMaterial`` and glb_to_bma restores them on read-back —
    otherwise a round-tripped original BMA (imp.bma cLuminosity=0,
    cEnv=0.804) comes back with the bma_writer template defaults
    (0.306/0.988) → over-bright in-game (2026-08-06 偏亮 fix, spec
    the pipeline contract "材质亮度参数透传").

    Entry layout (bma_writer._write_mat_key)::
        u32 len(key) | key | \0 | u32 type | value
    - type-4 (``_write_mat_floats4``): 4 floats = 16 B
    - type-2 (``_write_mat_half``): 1 float32 = 4 B (name is a historical
      misnomer — not a real half-float).

    Verified against imp.bma bytes (2026-08-06): cLuminosity type4
    [0,0,0,0], cDiffuse type4 [1,1,1,1], cSpecular type4 [0.6,0.6,0.6,0.6],
    cEnv type4 [0.804,0.804,0.804,1.0], fShadowTransp type2 [1.0].

    **2026-08-27**: parameter changed from ``mesh`` to the raw block bytes so
    multi-material files parse each mat's block independently.

    Returns a dict {key: list[float]} for the entries found (missing keys
    absent — e.g. k_diffuse-only files have no cSpecular/cEnv).

    **2026-10-23**: rewritten on top of ``bma_writer.iter_material_entries``
    (key-length boundaries) instead of byte-searching for a fixed key list, so
    any of the 22 families and any numeric parameter round-trips (the old
    version silently ignored every family it did not know).
    """
    out: Dict[str, Any] = {}
    for key, vt, value, _off in iter_material_entries(raw):
        if vt == 4 and len(value) == 16:
            out[key] = list(struct.unpack("<4f", value))
        elif vt == 2 and len(value) == 4:
            out[key] = [struct.unpack("<f", value)[0]]
    return out


def _extract_texture_params(raw: bytes) -> List[Tuple[str, str]]:
    """All non-empty type-6 ``(param, texture)`` entries of ONE block."""
    out: List[Tuple[str, str]] = []
    for key, vt, value, _off in iter_material_entries(raw):
        if vt != 6 or len(value) < 4:
            continue
        slen = struct.unpack("<I", value[:4])[0]
        name = value[4:4 + slen].decode("utf-8", errors="replace")
        if name:
            out.append((key, name))
    return out


def _extract_material_flags(raw: bytes) -> int:
    """`+0x20` DWORD (payload[13:17]) of the block's type-0 entry."""
    for _key, vt, value, _off in iter_material_entries(raw):
        if vt == 0 and len(value) >= 17:
            return struct.unpack_from("<I", value, 13)[0]
    return 0


def _extract_shader_params(raw: bytes) -> Tuple[Optional[str], Optional[bytes]]:
    """Extract the first type0 shader-params entry from ONE material block.

    The type0 entry (``k_specularenvspecmask`` or ``k_diffuse``) carries
    57 bytes of raw shader feature flags that are FILE-SPECIFIC — e.g.
    original ``models/imp.bma`` k_specularenvspecmask DWORD[3]=0x00000200
    while the bma_writer ``_DEFAULT_SHADER_PARAMS`` template
    (demon/archdemon) has DWORD[3]=0x00000300 (and DWORD[0]=0x00008000 vs
    0x0000fb00).  glTF has no such concept, so bma_to_glb carries the raw
    bytes in extras.gameMaterial and glb_to_bma restores them — this was
    the last byte-level difference in the round-tripped material block
    (2026-08-07, the pipeline contract "type0 shader params 透传").

    Entry layout (bma_writer._write_mat_key, type-0)::
        u32 len(key) | key | \0 | u32 type(0) | params(57B)

    Verified against imp.bma bytes (2026-08-07): the type0 value is exactly
    57 bytes (the apparent leading 0x8000 DWORD is params[0], NOT a separate
    vt field).  The first occurrence of the shader key is the type0 entry —
    the material block starts with it.

    **2026-08-27**: parameter changed from ``mesh`` to the raw block bytes so
    multi-material files parse each mat's block independently.

    Returns ``(shader_type, params)`` or ``(None, None)`` when no valid
    type0 entry (neither known shader key) is present.  ``shader_type`` is
    the family name (any of the 22; ``k_specularenvspecmask`` or
    ``k_diffuse`` for the historical two).
    """
    for key, vt, value, off in iter_material_entries(raw):
        if vt != 0:
            continue
        if family_of(key) is None:
            return None, None
        if len(value) != 57:
            return None, None
        return key, bytes(value)
    return None, None


# ── GLB writer ─────────────────────────────────────────────────────


def _pack_float(values) -> bytes:
    return struct.pack(f"<{len(values)}f", *values)


def _pack_ushort(values) -> bytes:
    return struct.pack(f"<{len(values)}H", *values)


def _pack_uint(values) -> bytes:
    return struct.pack(f"<{len(values)}I", *values)


def _pack_ubyte(values) -> bytes:
    return struct.pack(f"<{len(values)}B", *values)


def _min_max(flat: List[float], stride: int):
    n = len(flat) // stride
    if n == 0:
        return ([0.0] * stride, [0.0] * stride)
    mins = [float("inf")] * stride
    maxs = [float("-inf")] * stride
    for i in range(n):
        for j in range(stride):
            v = flat[i * stride + j]
            if v < mins[j]:
                mins[j] = v
            if v > maxs[j]:
                maxs[j] = v
    return (mins, maxs)


def _write_glb(path: str, gltf: dict, bin_bytes: bytes) -> None:
    js = json.dumps(gltf, indent=2, ensure_ascii=False).encode("utf-8")
    js_pad = js + b" " * ((4 - len(js) % 4) % 4)
    bin_pad = bin_bytes + b"\x00" * ((4 - len(bin_bytes) % 4) % 4)
    length = 12 + 8 + len(js_pad) + 8 + len(bin_pad)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", _GLB_MAGIC, 2, length))
        f.write(struct.pack("<II", len(js_pad), _CHUNK_JSON))
        f.write(js_pad)
        f.write(struct.pack("<II", len(bin_pad), _CHUNK_BIN))
        f.write(bin_pad)


class _GlbWriter:
    """Accumulate buffer views + accessors, emit a GLB container."""

    def __init__(self) -> None:
        self._bin = bytearray()
        self._buffer_views: List[dict] = []
        self._accessors: List[dict] = []
        self._nodes: List[dict] = []

    def add_buffer_view(self, data: bytes, target: Optional[int] = None) -> int:
        # 4-byte alignment (strict glTF accessor alignment for FLOAT/UINT)
        while len(self._bin) % 4:
            self._bin.append(0)
        idx = len(self._buffer_views)
        info: Dict[str, Any] = {"buffer": 0, "byteOffset": len(self._bin),
                                "byteLength": len(data)}
        if target is not None:
            info["target"] = target
        self._buffer_views.append(info)
        self._bin.extend(data)
        return idx

    def add_accessor(self, bv: int, count: int, comp_type: int, data_type: str,
                     min_max=None) -> int:
        idx = len(self._accessors)
        info: Dict[str, Any] = {
            "bufferView": bv, "byteOffset": 0, "componentType": comp_type,
            "count": count, "type": data_type,
        }
        if min_max:
            info["min"] = min_max[0]
            info["max"] = min_max[1]
        self._accessors.append(info)
        return idx

    def write(self, path: str, gltf: dict, bin_bytes: bytes) -> None:
        _write_glb(path, gltf, bin_bytes)


# ── Main ───────────────────────────────────────────────────────────


def convert(mesh: dict, frames: Optional[list],
            game_scale: float, anim_gs: float, fps: float,
            no_extras: bool = False,
            game_material_json: Optional[str] = None,
            ) -> Tuple[dict, bytes]:
    """Build the glTF dict + BIN bytes from BMA (+BSA) data.

    **2026-08-07 variant D art-space contract** (the design notes §八;
    supersedes variant C's Armature(scale 0.01) node — that node crushed
    Blender's bone display 100× into a millimetre "star" and spawned a
    placeholder Icosphere, the pipeline contract 2026-08-07 定论):
    - No ``Armature`` node: the root real bone (BMA parent < 3) is the
      scene root; skin.skeleton points at it.  glb_to_bsa's root ×100 is
      adaptive (rs≈0.01 → ×100 only), so no scale cancellation is needed.
    - Dummies stripped: only real bones 3..N-1 become glTF nodes
      (joints = [3..N-1]).  **2026-08-08 empty-joints fix**: for ≤3-bone
      BMA the strip is skipped — every bone is a real joint
      (strip_dummies = n_all > 3; see the 留痕 in convert body).
    - Node rest TRS = S-conjugated verbatim `[R^T|−R^T·t]` local
      composition (`_rest_trs` on conjugated jointWorld).
    - IBM = ``S·B·S`` (S conjugate of the BMA bind, translation
      ×game_scale → metres) column-major — unit rotation.
    - JOINTS_0 = slot→global−3 (see `_extract_mesh`).
    - Animation = BSA de-conjugated (quat ``(-qx,-qy,qz,qw)``, pos
      ``(tx·gs, ty·gs, -tz·gs)``), translation ×game_scale.
    """
    w = _GlbWriter()

    names, jw_rot, jw_pos, parents = _extract_skeleton(mesh, game_scale)
    n_all = len(names)              # all BMA bones incl. the 3 dummies
    # 2026-08-08 空 joints 修复（08-08-batch-models-bma-face-dds-upscale）:
    # "剥离 3 个 dummy" 假设骨骼 0-2 是 scene root/rootdummy/bone01。对 ≤3 骨
    # BMA（30 个：a_diablo_*platform / sea_* / windmill01 / codelock-* …）该
    # 假设不成立 —— research 记录这些是真实骨骼（boxl12 / bone01 /
    # rootdummy+box01 等，"这些是真骨骼（非 dummy），只是数量少"）。旧代码
    # n_joints = n_all - 3 ≤ 0 → skins[0].joints=[] → Blender 导入 IndexError。
    # 修复：仅当剥离后仍有真实骨骼时才剥离；否则全部骨骼都是真实 joints
    # （joint_offset=0，JOINTS_0 直接映射 gj→ji）。
    strip_dummies = n_all > _DUMMY_COUNT
    n_joints = (n_all - _DUMMY_COUNT) if strip_dummies else n_all
    joint_offset = _DUMMY_COUNT if strip_dummies else 0
    if frames:
        bsa_bc = len(frames[0]) if frames else 0
        if bsa_bc != len(mesh["skeleton"]):
            print(f"[warn] BSA bone count {bsa_bc} != BMA {len(mesh['skeleton'])}; "
                  f"truncating animation to available bones")
        n_anim = min(n_joints, max(0, bsa_bc - joint_offset))
        if n_anim < n_joints:
            print(f"[warn] BSA provides {n_anim} joints < BMA {n_joints}; "
                  f"clamping skeleton/animation to {n_anim}")
            n_joints = n_anim

    rests = _rest_trs(jw_rot, jw_pos, parents)

    # ── Nodes: real bones 3..N-1 + mesh (no Armature — variant D) ──────
    # 2026-08-07 variant D: NO Armature node.  variant C's
    # Armature(scale 0.01) crushed Blender's bone display 100× (bip01
    # WORLD=(0,0.0007,0.0052) — millimetre "star") and made Blender spawn a
    # placeholder Icosphere for skin.skeleton=Armature.  The root real bone
    # (BMA parent < 3) is now the glTF scene root; glb_to_bsa's root ×100
    # is adaptive (rs≈0.01 → ×100 only for Blender-exported files), so this
    # all-metre variant D output reads back without cancellation.
    # (the research notes §五 variant D; the pipeline contract
    # 2026-08-07 定论).  Dummies (bones 0-2) are NOT emitted.
    bone_nodes: Dict[int, int] = {}   # BMA bone index → glTF node index
    # real bones = [3..N-1] when dummies are stripped (normal models,
    # variant D contract unchanged); ALL bones 0..N-1 for ≤3-bone BMA
    # (2026-08-08 empty-joints fix — see convert() docstring/留痕).
    real_bones = (list(range(_DUMMY_COUNT, n_all)) if strip_dummies
                  else list(range(n_all)))
    for bi in real_bones:
        node: Dict[str, Any] = {"name": names[bi]}
        t, q = rests[bi]
        node["translation"] = list(t)
        node["rotation"] = list(q)
        w._nodes.append(node)
        bone_nodes[bi] = len(w._nodes) - 1
    for bi in real_bones:
        p = parents[bi]
        # 2026-08-08 (check-agent) 修复: 原条件 ``p >= _DUMMY_COUNT`` 假定剥离
        # dummy（正常模型父骨索引必 ≥3）。对 ≤3 骨 BMA（不剥离 dummy，real_bones
        # = 0..N-1）父骨索引是 0/1/2 —— 旧条件把它们全部当"根"，children 链接
        # 全丢 → glTF 节点层级散架 → glb_to_bma._extract_skeleton 经 children
        # 反推 parent 得到全 -1，读回 BMA 层级错误。正确判据 = 父骨是否在
        # real_bones 内（正常模型等价于 p>=3；≤3 骨模型等价于 p>=0）。
        if p in real_bones:
            w._nodes[bone_nodes[p]].setdefault("children", []).append(bone_nodes[bi])
        # else: root real bone (parent outside real_bones, e.g. dummy 0-2 for
        # normal models / -1) — NO parent node; it is a glTF scene root
        # (parent = -1).  variant D (was: hang under the Armature node).

    # ── Mesh primitives ──────────────────────────────────────────────
    # 2026-08-27 fragment/mat_id 分块保留 (the pipeline contract "fragment/mat_id
    # 分块保留"): multi-material BMA (mat_id varies across groups) exports
    # ONE glTF primitive per mat_id + its own material so Blender can
    # select/replace each part (rider/horse/wings).  Single-material files
    # keep the historical single-primitive output (refine_bma_glb contract).
    groups_all = mesh.get("groups") or []
    mat_ids: List[int] = sorted({g[1] if isinstance(g, dict) else g[1]
                                 for g in groups_all})
    multi_mat = len(mat_ids) > 1

    # IBM accessor (column-major MAT4 per joint) — skeleton-level, shared by
    # ALL primitives.  **2026-08-06 variant C; S=diag(1,1,-1) since 2026-09-28**:
    # IBM = S·B·S (S conjugate of the BMA bind, translation ×game_scale →
    # metres) — unit rotation.  glb_to_bma's read-back needs IBM = S·B·S so
    # bind' = S·IBM·S = B, and Blender's pick_bind_pose (rest from IBM) needs
    # unit rotation to place non-root bones correctly (the design notes
    # §三/§六).  Written once below has_joints.
    ibm_acc = None
    if n_joints > 0:
        skel = mesh["skeleton"]
        ibm_flat: List[float] = []
        # real bones 3..N-1 (stripped) or ALL bones (≤3-bone BMA) — same set
        # as real_bones[:n_joints].
        for bi in real_bones[:n_joints]:
            m = skel[bi][7]
            ibm_flat.extend([
                 m[0],  m[1], -m[2], 0.0,
                 m[4],  m[5], -m[6], 0.0,
                -m[8], -m[9],  m[10], 0.0,
                 m[12] * game_scale, m[13] * game_scale, -m[14] * game_scale, 1.0,
            ])
        ibm_bv = w.add_buffer_view(_pack_float(ibm_flat))
        ibm_acc = w.add_accessor(ibm_bv, n_joints, 5126, "MAT4")

    primitives: List[dict] = []
    materials: List[dict] = []
    textures: List[dict] = []
    images: List[dict] = []
    samplers: List[dict] = []
    tex_names = mesh.get("tex_names") or []

    def _build_prim(pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat,
                    indices) -> dict:
        vert_count = len(pos_flat) // 3
        pos_bv = w.add_buffer_view(_pack_float(pos_flat), _TARGET_ARRAY)
        pos_acc = w.add_accessor(pos_bv, vert_count, 5126, "VEC3",
                                 _min_max(pos_flat, 3))
        nrm_bv = w.add_buffer_view(_pack_float(nrm_flat), _TARGET_ARRAY)
        nrm_acc = w.add_accessor(nrm_bv, vert_count, 5126, "VEC3",
                                 _min_max(nrm_flat, 3))
        uv_bv = w.add_buffer_view(_pack_float(uv_flat), _TARGET_ARRAY)
        uv_acc = w.add_accessor(uv_bv, vert_count, 5126, "VEC2",
                                _min_max(uv_flat, 2))
        use_ushort = (not indices) or max(indices) < 65536
        idx_comp = 5123 if use_ushort else 5125
        idx_bv = w.add_buffer_view(
            _pack_ushort(indices) if use_ushort else _pack_uint(indices),
            _TARGET_INDEX)
        idx_acc = w.add_accessor(idx_bv, len(indices), idx_comp, "SCALAR")
        prim: Dict[str, Any] = {
            "attributes": {
                "POSITION": pos_acc,
                "NORMAL": nrm_acc,
                "TEXCOORD_0": uv_acc,
            },
            "indices": idx_acc,
            "mode": 4,
        }
        if n_joints > 0 and joints_flat:
            joint_bv = w.add_buffer_view(_pack_ubyte(joints_flat), _TARGET_ARRAY)
            joint_acc = w.add_accessor(joint_bv, vert_count, 5121, "VEC4")
            weight_bv = w.add_buffer_view(_pack_float(weights_flat), _TARGET_ARRAY)
            weight_acc = w.add_accessor(weight_bv, vert_count, 5126, "VEC4",
                                        _min_max(weights_flat, 4))
            prim["attributes"]["JOINTS_0"] = joint_acc
            prim["attributes"]["WEIGHTS_0"] = weight_acc
        return prim

    def _build_material(mat_block: bytes, fallback_diffuse: str = "") -> int:
        """Append one glTF material (+images/textures/samplers) for a mat.

        **2026-10-23 (22 families, the material-family contract)**: the block is
        parsed generically — every type-6 parameter becomes an image, and
        ``extras.gameMaterial.paramImages`` records ``{param: imageIndex}`` so
        ``glb_to_bma`` restores the exact family/role mapping.  Previously only
        ``texDiffuse``/``texSpecular``/``texEnv`` of the two legacy families
        were carried; a k_diffuseomnibump or k_diffuselumi block lost its
        normal/emissive map on read-back.

        ``doubleSided`` is written from the 57B header ``+0x20`` bit0 so the cull decision survives the round trip.

        Legacy ``imageIndices`` = [diffuse, specular, env] is still written for
        old readers; ``paramImages`` is authoritative.
        """
        tex_params = _extract_texture_params(mat_block)
        shader_type, shader_params = _extract_shader_params(mat_block)
        flags = _extract_material_flags(mat_block)

        param_images: Dict[str, int] = {}
        img_start = len(images)
        for param, name in tex_params:
            param_images[param] = len(images)
            images.append({"uri": name})
        for i in range(img_start, len(images)):
            textures.append({"source": i, "sampler": 0})
            samplers.append({})

        mat: Dict[str, Any] = {
            "pbrMetallicRoughness": {
                "metallicFactor": 0.0,
                "roughnessFactor": 0.8,
            },
        }
        if "texDiffuse" in param_images:
            mat["pbrMetallicRoughness"]["baseColorTexture"] = {
                "index": param_images["texDiffuse"]}
        elif fallback_diffuse:
            param_images["texDiffuse"] = len(images)
            images.append({"uri": fallback_diffuse})
            textures.append({"source": len(images) - 1, "sampler": 0})
            samplers.append({})
            mat["pbrMetallicRoughness"]["baseColorTexture"] = {
                "index": param_images["texDiffuse"]}
        # glTF's only normal-ish slot: k_diffuseomnibump.texNormal or the
        # packed families' texMixed.
        _nrm = param_images.get("texNormal", param_images.get("texMixed"))
        if _nrm is not None:
            mat["normalTexture"] = {"index": _nrm}
        if "texLumiMap" in param_images:
            mat["emissiveTexture"] = {"index": param_images["texLumiMap"]}
            mat["emissiveFactor"] = [1.0, 1.0, 1.0]
        if flags & 0x1:
            mat["doubleSided"] = True

        gp = _extract_material_params(mat_block)
        if shader_type is not None and shader_params is not None:
            gp["shaderType"] = shader_type
            gp["shaderParams"] = shader_params.hex()
        gp["paramImages"] = param_images
        gp["imageIndices"] = [
            param_images.get("texDiffuse", -1),
            param_images.get("texSpecular", -1),
            param_images.get("texEnv", -1),
        ]
        param_carrier.append(gp)
        if not no_extras and not game_material_json:
            mat["extras"] = {"gameMaterial": gp}
        materials.append(mat)
        return len(materials) - 1

    param_carrier: List[dict] = []

    # 2026-08-08 空 joints 修复: JOINTS_0/WEIGHTS_0 + IBM 只在存在 joints 时写。
    # n_joints <= 0（n_all == 0 异常文件，或 BSA 骨数 < joint_offset 的防御
    # 路径）→ 不写 skin（PRD A1 原文方案），这些属性无 skin 无意义。
    has_joints = n_joints > 0

    if not multi_mat:
        # ── Single-material path (historical, refine_bma_glb contract) ──
        pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat = \
            _extract_mesh(mesh, game_scale, n_joints, joint_offset)
        indices = mesh["indices"]
        prim = _build_prim(pos_flat, nrm_flat, uv_flat, joints_flat,
                           weights_flat, indices)
        # Material/texture: carry EVERY BMA texture parameter as a glTF image
        # URI plus extras.gameMaterial.paramImages (2026-10-23), so glb_to_bma
        # can restore the exact family — not just the two legacy ones.
        # 2026-08-06 偏亮 root cause (historical): bma_to_glb used to drop
        # spec/env → glb_to_bma found no specular → wrote k_diffuse (no
        # spec-map modulation of the env reflection) → over-bright in-game.
        # No image bytes are embedded; the URIs are the original game texture
        # names and are resolved relative to the glb on read-back.
        mat_block = mesh.get("material_data_raw") or b""
        mat_paths = _extract_material_textures(mat_block)
        fallback_diffuse = (mat_paths.get("texDiffuse")
                            or (tex_names[0] if tex_names else ""))
        mat_idx = _build_material(mat_block, fallback_diffuse)
        if mat_idx >= 0 and materials:
            prim["material"] = mat_idx
        primitives.append(prim)
    else:
        # ── Multi-material path (2026-08-27): one primitive per mat_id ──
        per_mat = _extract_mesh_per_mat(mesh, game_scale, n_joints, joint_offset)
        mat_blocks = _split_material_blocks(mesh.get("material_data_raw") or b"")
        for mid in mat_ids:
            pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat, sub_idx = \
                per_mat[mid]
            prim = _build_prim(pos_flat, nrm_flat, uv_flat, joints_flat,
                               weights_flat, sub_idx)
            # This mat's material block = blocks[mat_id] (mat_id indexes the
            # BMA material stream); fall back to the first block defensively.
            mat_block = (mat_blocks[mid] if mid < len(mat_blocks)
                         else (mat_blocks[0] if mat_blocks else b""))
            mat_paths = _extract_material_textures(mat_block)
            fallback_diffuse = mat_paths.get("texDiffuse") or ""
            if not fallback_diffuse and mid == mat_ids[0] and tex_names:
                fallback_diffuse = tex_names[0]
            mat_idx = _build_material(mat_block, fallback_diffuse or "")
            if mat_idx >= 0 and materials:
                prim["material"] = mat_idx
            primitives.append(prim)

    if game_material_json:
        if param_carrier:
            payload = (param_carrier[0] if len(param_carrier) == 1
                       else {"materials": {str(i): gp for i, gp
                             in enumerate(param_carrier)}})
            gm_path = game_material_json
            os.makedirs(os.path.dirname(gm_path) or ".", exist_ok=True)
            with open(gm_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            print(f"[info] Wrote material params JSON: {gm_path}")
        else:
            print("[warn] No material params found -- --game-material-json "
                  "not written")

    meshes = [{"primitives": primitives}]
    # 2026-08-08 空 joints 修复: n_joints>0 时 joints 列表非空（normal 模型
    # [3..N-1] = real_bones[:n_joints]，≤3 骨模型 = 全部骨骼）。n_joints<=0
    # （n_all==0 异常文件 / BSA 骨数 < joint_offset 的防御路径）时按 PRD A1
    # 原文方案：**不写 skin**、mesh node 不引用 skin、JOINTS_0/WEIGHTS_0
    # 属性不写（上面 has_joints=False 分支）——产出可被 Blender 正常导入。
    if has_joints:
        joint_nodes = [bone_nodes[bi] for bi in real_bones[:n_joints]]
        # 2026-08-07 variant D: skin.skeleton = the root real bone node
        # (first joint = bip01) — there is no Armature node to point at.
        # Blender pick_bind_pose reads rest from IBM, not the skeleton node
        # TRS.
        root_real_idx = joint_nodes[0]
        skins = [{
            "inverseBindMatrices": ibm_acc,
            "joints": joint_nodes,
            "skeleton": root_real_idx,
        }]

        mesh_node_idx = len(w._nodes)
        mesh_node: Dict[str, Any] = {"name": "Mesh", "mesh": 0, "skin": 0}
        w._nodes.append(mesh_node)

        # 2026-08-07 variant D: scene = [root real bone, mesh] — no Armature.
        scene_nodes = [root_real_idx, mesh_node_idx]
    else:
        # defensive: no joints at all → static mesh (no skin, no
        # JOINTS/WEIGHTS attributes).  PRD A1 原文方案（2026-08-08）。
        skins = []
        mesh_node_idx = len(w._nodes)
        mesh_node: Dict[str, Any] = {"name": "Mesh", "mesh": 0}
        w._nodes.append(mesh_node)
        scene_nodes = [mesh_node_idx]
    scene = {"nodes": scene_nodes}

    # ── Animation channels (BSA) ───────────────────────────────────
    animations: List[dict] = []
    if frames and n_joints > 0:
        # All-metre: animation translation = game_units × game_scale (metres),
        # same chain as mesh/bind.  (anim_gs param kept for API compat; callers
        # should pass game_scale.)  BSA de-conjugated — no verbatim.
        times, trans, rots = _extract_animation(frames, n_joints, game_scale,
                                                fps, joint_offset)
        time_bv = w.add_buffer_view(_pack_float(times))
        time_acc = w.add_accessor(time_bv, len(times), 5126, "SCALAR")
        n_keys = len(times)
        channels: List[dict] = []
        samplers_a: List[dict] = []
        for ji in range(n_joints):
            t_bv = w.add_buffer_view(_pack_float(trans[ji]))
            t_acc = w.add_accessor(t_bv, n_keys, 5126, "VEC3", _min_max(trans[ji], 3))
            r_bv = w.add_buffer_view(_pack_float(rots[ji]))
            r_acc = w.add_accessor(r_bv, n_keys, 5126, "VEC4", _min_max(rots[ji], 4))
            s_t = len(samplers_a)
            samplers_a.append({"input": time_acc, "output": t_acc,
                               "interpolation": "LINEAR"})
            channels.append({"sampler": s_t,
                             "target": {"node": joint_nodes[ji], "path": "translation"}})
            s_r = len(samplers_a)
            samplers_a.append({"input": time_acc, "output": r_acc,
                               "interpolation": "LINEAR"})
            channels.append({"sampler": s_r,
                             "target": {"node": joint_nodes[ji], "path": "rotation"}})
        animations.append({"name": "animation", "channels": channels,
                           "samplers": samplers_a})

    gltf: Dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "bma_to_glb.py"},
        "scene": 0,
        "scenes": [scene],
        "nodes": w._nodes,
        "meshes": meshes,
        "skins": skins,
        "accessors": w._accessors,
        "bufferViews": w._buffer_views,
        "buffers": [{"byteLength": len(w._bin)}],
    }
    if materials:
        gltf["materials"] = materials
        gltf["textures"] = textures
        gltf["images"] = images
        gltf["samplers"] = samplers
    if animations:
        gltf["animations"] = animations

    return gltf, bytes(w._bin)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert BMA(+BSA) to art-space GLB (production reverse, "
                    "pure stdlib Python)",
    )
    parser.add_argument("bma", help="Input .bma file")
    parser.add_argument("output", help="Output .glb file")
    parser.add_argument("--bsa", default=None, help="Optional .bsa animation file")
    parser.add_argument("--game-scale", type=float, default=0.75,
                        help="BMA game units → metres multiplier (default "
                             "0.75). All-metre glTF output (mesh POSITION, "
                             "IBM, node TRS, animation translation all use "
                             "game_scale), robust to Blender scale_length. "
                             "2026-08-07 variant D art-space contract "
                             "(IBM=R·B·R×gs, no Armature node).")
    parser.add_argument("--anim-game-scale", type=float, default=0.75,
                        help="Animation position multiplier (default 0.75: BSA "
                             "game units → metres, same as --game-scale). "
                             "Kept for API compat; convert() uses game_scale.")
    parser.add_argument("--fps", type=float, default=30.0,
                        help="Frame rate for animation key times (default 30)")
    parser.add_argument("--no-extras", action="store_true",
                        help="Do not write material extras.gameMaterial into "
                             "the GLB.  Texture images/URIs are unaffected; a "
                             "read-back then uses the default material "
                             "template (brightness may change).")
    parser.add_argument("--game-material-json", default=None, metavar="PATH",
                        help="Write the material numeric parameters to PATH as "
                             "a standalone JSON sidecar instead of the glTF "
                             "material extras.  Blender drops GLB extras on "
                             "import/export but never touches a sidecar file, "
                             "so this survives a Blender round-trip.")
    args = parser.parse_args()

    if not os.path.isfile(args.bma):
        print(f"[error] Input BMA not found: {args.bma}", file=sys.stderr)
        sys.exit(1)

    print(f"[info] Reading BMA: {args.bma} ...")
    mesh = read_bms(args.bma)
    if not mesh["is_bma"]:
        print("[error] Not a BMA file (BMS has no skeleton)", file=sys.stderr)
        sys.exit(1)
    print(f"       {len(mesh['skeleton'])} bones, {len(mesh['verts'])} verts, "
          f"{len(mesh['groups'])} groups")

    frames = None
    if args.bsa:
        print(f"[info] Reading BSA: {args.bsa} ...")
        hdr, frames = read_bsa(args.bsa)
        print(f"       {hdr['frame_count']} frames, {hdr['bone_count']} bones")

    print("[info] Building GLB ...")
    gltf, bin_bytes = convert(mesh, frames, args.game_scale, args.anim_game_scale,
                              args.fps, no_extras=args.no_extras,
                              game_material_json=args.game_material_json)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    _GlbWriter().write(args.output, gltf, bin_bytes)
    print(f"[ok] Wrote {args.output} ({len(bin_bytes)} B buffer, "
          f"{len(gltf['nodes'])} nodes)")


if __name__ == "__main__":
    main()
