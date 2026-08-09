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

This is the INVERSE of the forward GLB production conventions
(production GLB conventions, 2026-08-03) — NOT the
verbatim roundtrip tools (``bma_to_gltf.py`` / ``gltf_to_bma.py``), which
stay in game space and must not be fed into the forward production path
(double-transform).

Usage:
    python bma_to_glb.py models/imp.bma out/imp.glb \
        [--bsa animation/imp_idle.bsa] [--game-scale 0.75] \
        [--anim-game-scale 0.75] [--fps 30]
    # material params sidecar (survives a Blender round-trip):
    python bma_to_glb.py models/imp.bma out/imp.glb \
        --game-material-json out/imp.gameMaterial.json

Conventions (inverse of the forward GLB production conventions):
  - Vertices/normals: **render space** (non-adaptive ``(v+1)/2`` — the
    engine renders ``raw/mainscale`` while bms_reader decodes
    ``sx*2/512−1``) then art-space ``(-px*gs, py*gs, -pz*gs)`` / normals
    ``(-nx, ny, -nz)`` (gs=0.75, normals unscaled).  **Ry180 on every
    field** (POSITION, IBM, node rest, animation) so bind/anim/verts stay
    mutually consistent (P·R·v ≠ R·P·v only if Ry180 is applied to one
    field alone).
  - Skeleton: **dummies stripped** — only real bones 3..N-1 become glTF
    nodes (bip01 = node0, the scene root — there is no Armature container
    node).  Node rest = conjugate of the verbatim jointWorld
    (``jw_rot`` sign-flipped ``-m[1],-m[4],-m[6],-m[9]``, ``jw_pos``
    ``(-x, y, -z)``), local = inv(parent_jw)×child_jw (mat3:
    ``local_R = R_p^T·R_c``, ``local_t = R_p^T·(t_c−t_p)``).  The root real
    bone (BMA parent < 3) has no parent — it is the glTF scene root and
    skin.skeleton points at it.
  - IBM = ``R·B·R`` (Ry180 conjugate of the BMA bind, translation ×gs
    metres) column-major ``[m0,-m1,m2,0, -m4,m5,-m6,0, m8,-m9,m10,0,
    -m12*gs,m13*gs,-m14*gs,1]``.  **Unit rotation — never bake the
    Armature scale into IBM** (Blender pick_bind_pose misplaces non-root
    bones 100×).
  - JOINTS_0: slot→global via per-group bone_remap, then −3 (dummy
    offset; real bones only).  gj<3/255 → joint 0 fallback (weight is 0
    there in valid data).
  - WEIGHTS_0: BMA weights DWORD → 4 bytes → float /255.
  - Animation: BSA **de-conjugated** quat ``(-qx,qy,-qz,qw)``, pos
    ``(-tx*gs, ty*gs, -tz*gs)`` (gs=0.75 → metres), LINEAR channels,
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

_GLB_MAGIC = 0x46546C67      # b'glTF'
_CHUNK_JSON = 0x4E4F534A     # b'JSON'
_CHUNK_BIN = 0x004E4942      # b'BIN\0'
_DUMMY_COUNT = 3
# No Armature container node: the root real bone (BMA parent < 3) is the
# glTF scene root and skin.skeleton points at it.  The forward reader's
# root-bone ×100 recovery is ADAPTIVE (only Blender-exported roots with a
# baked 0.01 scale get ×100), so this all-metre output reads back without
# any scale cancellation.
_TARGET_ARRAY = 34962        # glTF ARRAY_BUFFER
_TARGET_INDEX = 34963        # glTF ELEMENT_ARRAY_BUFFER


# ── Matrix / quaternion helpers ────────────────────────────────────


def _conjugate_world_bind(m: List[float]) -> List[float]:
    """Ry180 conjugation R·m·R (standard row-major, T at [12,13,14]).

    Translation (tx,ty,tz) → (-tx,ty,-tz); rotation elements with exactly
    one index in {0,2} are negated.  Involution: applying twice recovers m.
    Uses standard row-major (T at [12,13,14]) to stay consistent with
    `_mat4_mul` / `_mat4_inv` (keeping the bone rest TRS and the mesh in
    the same convention).
    """
    return [
        m[0],  -m[1],   m[2],   0.0,
        -m[4],  m[5],  -m[6],   0.0,
         m[8], -m[9],   m[10],  0.0,
        -m[12], m[13], -m[14],  1.0,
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
      cm = R·wb·R                               (Ry180 conjugation)
    Inverting (exact — the column-dot forward is undone by a row-dot):
      1. it  = bind[12..14] × game_scale            (metres)
      2. T_cm = -R_cm·it        (since it = -(R_cm^T·T_cm) and R_cm orthonormal
                                 ⇒ T_cm = -R_cm·it)
      3. wb  = conjugate(cm)    (Ry180 conjugation is an involution)

    Returns 16 floats standard row-major, T at [12,13,14], in METRES,
    unit rotation.  (Kept for read-back symmetry reference; the GLB
    skeleton is generated from the verbatim jointWorld construction
    in `_extract_skeleton`, NOT from this helper.)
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
    """Forward world bind (row-major, T at [12,13,14]) → glTF column-major
    inverse-bind MAT4 flat (16 floats).

    IBM = inv(wb) in METRES (glTF convention: 1 unit = 1 metre).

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

    Art jointWorld = Ry180 conjugate of the verbatim jointWorld:
      - verbatim jw: ``jw_rot = bind 3x3 rows`` (m[0,1,2,4,5,6,8,9,10]),
        ``jw_pos = -(R·t)`` with t = bind[12,13,14] × game_scale (metres)
      - art: jw_rot sign-flipped (``-m[1],-m[4],-m[6],-m[9]``; the other
        rotation elements unchanged), jw_pos = ``(-x, y, -z)`` of the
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
        # art-space: conjugate the verbatim jointWorld (Ry180 similarity)
        names.append(name)
        jw_rot.append([rot[0], -rot[1], rot[2],
                       -rot[3], rot[4], -rot[5],
                       rot[6], -rot[7], rot[8]])
        jw_pos.append([-t[0], t[1], -t[2]])
        parents.append(parent)
    return names, jw_rot, jw_pos, parents


def _rest_trs(jw_rot: List[List[float]], jw_pos: List[List[float]],
              parents: List[int]):
    """Bind-pose local TRS per joint, in METRES — art-space mat3 composition.

    Column-vector composition ``world = parent @ local`` ⇒
      local_R = R_parent^T × R_child
      local_t = R_parent^T · (t_child − t_parent)
    Roots (parent < 0) use their own jointWorld.  Formula unchanged from the
    verbatim structure (the art-space contract conjugates the jointWorld
    inputs, not the local composition).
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

    Art-space:
      - POSITION = ``(-px*gs, py*gs, -pz*gs)`` (Ry180) with px,py,pz in
        **render space** — for NON-adaptive files the reader decode space
        ``v["pos"]`` (``sx*2/512−1``) differs from the engine render space
        (``raw/mainscale``); the engine renders ``(decode+1)/2``, so this
        applies that so the mesh wraps the skeleton.  Adaptive files
        decode == render.
      - NORMAL = ``(-nx, ny, -nz)`` (unit vectors — no scale).
      - JOINTS_0 = slot→global (bone_remap) then **−joint_offset** (dummy
        offset — joints list = [3..N-1] for normal files, real bones only).
        gj<offset/255 → joint 0 fallback (weight is 0 there in valid data).
      - UV verbatim, WEIGHTS_0 /255.

    ``joint_offset`` = 3 for normal models (dummies stripped, gj≥3 →
    ji=gj−3, gj<3 is a dummy non-joint → fallback 0); = 0 for BMA with ≤3
    bones (a_diablo_*platform / sea_* / windmill01 / codelock-* …) where
    no dummies are stripped and every bone is a real joint (boxl12 /
    bone01 …) → ji=gj direct mapping (gj<3 is a real joint, not a dummy).
    gj==255 (NO_BONE) always falls back to 0.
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
    # The reader decodes NON-adaptive vertices as ``sx*2/512−1`` (OBJ-export
    # math inverse), but the engine renders ``raw/mainscale`` — a different
    # affine space.  v_render = (v_decode+1)/2. Using decode-space verts
    # shifts the mesh away from the skeleton for original non-adaptive
    # files (imp/demon/archer …). Adaptive files decode == render space.
    non_adaptive = not bool(mesh.get("adaptive", True))
    for vi, v in enumerate(verts):
        px, py, pz = v["pos"]
        if non_adaptive:
            px, py, pz = (px + 1.0) / 2.0, (py + 1.0) / 2.0, (pz + 1.0) / 2.0
        pos_flat.extend([-px * gs, py * gs, -pz * gs])
        nx, ny, nz = v["normal"]
        nrm_flat.extend([-nx, ny, -nz])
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


def _extract_animation(frames: list, n_joints: int, anim_gs: float, fps: float,
                       joint_offset: int = _DUMMY_COUNT):
    """BSA frames → (times, trans, rots) channel arrays in METRES.

    De-conjugated (the inverse of the forward pipeline's conjugation, so
    glb_to_bsa's ``_conjugate_quat`` / ``_conjugate_pos`` read the original
    BSA values back): quat ``(-qx,qy,-qz,qw)``, pos ``(-tx*gs, ty*gs,
    -tz*gs)`` with gs=game_scale default 0.75 → metres.  Bone index = ``ji
    + joint_offset`` (BSA frame slots 3..N-1 are the real bones for normal
    models; the 3 dummy identities are skipped).  One trailing guard key
    (duplicated output) keeps glb_to_bsa's frame count from dropping the
    last frame.

    ``joint_offset`` = 3 (normal, skip the dummy slots) or 0 (BMA with ≤3
    bones — no dummies stripped, BSA slots 0..bc-1 are all real bones).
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
            trans[ji].extend([-tx * anim_gs, ty * anim_gs, -tz * anim_gs])
            rots[ji].extend([-qx, qy, -qz, qw])
    for ji in range(n_joints):
        trans[ji].extend(trans[ji][-3:])
        rots[ji].extend(rots[ji][-4:])
    return times, trans, rots


def _extract_material_textures(mesh: dict) -> Dict[str, str]:
    """Parse texDiffuse/texSpecular/texEnv paths from the BMA material block.

    ``bms_reader`` only extracts texDiffuse into ``mesh["tex_names"]``; the
    specular/env entries use the same key→path pattern inside
    ``mesh["material_data_raw"]``.  This replicates the texDiffuse scan
    generically: for a NUL-terminated ASCII key K at index idx, the
    following type-6 string entry is
    ``... K \\0 u32 type(6) u32 path_len path \\0``, so
    ``path_len = u32 @ idx+len(K)+5`` and ``path @ idx+len(K)+9``
    (the texDiffuse scan's ``idx+15`` is the special case len(b"texDiffuse")
    =10 → 10+1+4 = 15).

    Returns a dict {``texDiffuse``: path, ``texSpecular``: path,
    ``texEnv``: path} for the keys found (missing keys are absent).
    """
    raw = mesh.get("material_data_raw") or b""
    out: Dict[str, str] = {}
    for key in (b"texDiffuse", b"texSpecular", b"texEnv"):
        idx = raw.find(key)
        if idx < 0:
            continue
        off = idx + len(key) + 5
        if off + 4 > len(raw):
            continue
        path_len = struct.unpack("<I", raw[off:off + 4])[0]
        path_start = off + 4
        if path_start + path_len > len(raw):
            continue
        path = raw[path_start:path_start + path_len].decode("utf-8",
                                                           errors="replace")
        out[key.decode("ascii")] = path
    return out


def _extract_material_params(mesh: dict) -> Dict[str, Any]:
    """Parse the numeric material-block params from the BMA material data.

    glTF (pbrMetallicRoughness) has no cLuminosity/cDiffuse/cSpecular/cEnv/
    fShadowTransp concept, so bma_to_glb carries them in the glTF material
    ``extras.gameMaterial`` and glb_to_bma restores them on read-back —
    otherwise a round-tripped original BMA comes back with the bma_writer
    template defaults, changing the in-game brightness.

    Entry layout::
        u32 len(key) | key | \0 | u32 type | value
    - type-4: 4 floats = 16 B
    - type-2: 1 float32 = 4 B (the name is historical — not a real
      half-float).

    Returns a dict {key: list[float]} for the entries found (missing keys
    absent — e.g. k_diffuse-only files have no cSpecular/cEnv).  A key is
    only accepted when NUL-terminated right after its bytes, so a random
    byte coincidence inside the shader-param / tg blobs is skipped.
    """
    raw = mesh.get("material_data_raw") or b""
    out: Dict[str, Any] = {}
    for key in (b"cLuminosity", b"cDiffuse", b"cSpecular", b"cEnv",
                b"fShadowTransp"):
        idx = raw.find(key)
        while idx >= 0:
            if (idx + len(key) < len(raw)
                    and raw[idx + len(key)] == 0):  # NUL-terminated key
                off = idx + len(key) + 1
                if off + 4 <= len(raw):
                    typ = struct.unpack("<I", raw[off:off + 4])[0]
                    off += 4
                    if typ == 4 and off + 16 <= len(raw):
                        out[key.decode("ascii")] = list(
                            struct.unpack("<4f", raw[off:off + 16]))
                        break
                    if typ == 2 and off + 4 <= len(raw):
                        out[key.decode("ascii")] = [
                            struct.unpack("<f", raw[off:off + 4])[0]]
                        break
            idx = raw.find(key, idx + 1)
    return out


def _extract_shader_params(mesh: dict) -> Tuple[Optional[str], Optional[bytes]]:
    """Extract the first type0 shader-params entry from the BMA material data.

    The type0 entry (``k_specularenvspecmask`` or ``k_diffuse``) carries
    57 bytes of raw shader feature flags that are FILE-SPECIFIC (original
    game files differ from the writer template in a few DWORDs).  glTF has
    no such concept, so bma_to_glb carries the raw bytes in
    extras.gameMaterial and glb_to_bma restores them.

    Entry layout::
        u32 len(key) | key | \0 | u32 type(0) | params(57B)

    Returns ``(shader_type, params)`` or ``(None, None)`` when no valid
    type0 entry (neither known shader key) is present.  ``shader_type`` is
    ``"k_specularenvspecmask"`` or ``"k_diffuse"``.
    """
    raw = mesh.get("material_data_raw") or b""
    for key in (b"k_specularenvspecmask", b"k_diffuse"):
        idx = raw.find(key)
        if idx < 0:
            continue
        # Validate the surrounding entry structure so a random byte
        # coincidence inside the tg blobs is not misread as a type0 entry.
        if (idx < 4
                or idx + len(key) + 5 > len(raw)
                or raw[idx + len(key)] != 0):          # NUL after key
            continue
        if struct.unpack("<I", raw[idx - 4:idx])[0] != len(key):  # len prefix
            continue
        if struct.unpack("<I", raw[idx + len(key) + 1:idx + len(key) + 5])[0] != 0:  # type 0
            continue
        params_start = idx + len(key) + 5
        if params_start + 57 > len(raw):
            continue
        return key.decode("ascii"), raw[params_start:params_start + 57]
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
            game_material_json: Optional[str] = None) -> Tuple[dict, bytes]:
    """Build the glTF dict + BIN bytes from BMA (+BSA) data.

    Art-space contract:
    - No ``Armature`` node: the root real bone (BMA parent < 3) is the
      glTF scene root and skin.skeleton points at it.  The forward reader
      scales the root-bone world adaptively on read-back (only
      Blender-exported roots with a baked 0.01 scale are ×100), so this
      all-metre output needs no scale cancellation.
    - Dummies stripped: only real bones 3..N-1 become glTF nodes
      (joints = [3..N-1]).  **Empty-joints fix**: BMA with ≤3 bones
      (a_diablo_*platform / sea_* / windmill01 / codelock-* …) skip the
      strip — every bone is a real joint (strip_dummies = n_all > 3).
    - Node rest TRS = Ry180-conjugated verbatim `[R^T|−R^T·t]` local
      composition (`_rest_trs` on conjugated jointWorld).
    - IBM = ``R·B·R`` (Ry180 conjugate of the BMA bind, translation
      ×game_scale → metres) column-major — unit rotation.
    - JOINTS_0 = slot→global−joint_offset (3 = stripped normal models,
      0 = ≤3-bone models; see `_extract_mesh`).
    - Animation = BSA de-conjugated (quat ``(-qx,qy,-qz,qw)``, pos
      ``(-tx·gs, ty·gs, -tz·gs)``), translation ×game_scale.
    """
    w = _GlbWriter()

    names, jw_rot, jw_pos, parents = _extract_skeleton(mesh, game_scale)
    n_all = len(names)              # all BMA bones incl. the 3 dummies
    # Empty-joints fix: "strip the 3 dummies" assumes bones 0-2 are scene
    # root/rootdummy/bone01.  For BMA with ≤3 bones (a_diablo_*platform /
    # sea_* / windmill01 / codelock-* …) that assumption fails — these are
    # REAL bones (boxl12 / bone01 / rootdummy+box01 …), just few of them.
    # The old n_joints = n_all−3 ≤ 0 produced skins[0].joints=[] → Blender
    # import IndexError.  Fix: strip dummies only when real bones remain;
    # otherwise every bone is a real joint (joint_offset=0, JOINTS_0 maps
    # gj→ji directly).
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

    # ── Nodes: real bones + mesh (no Armature container) ────────────────
    # The root real bone (BMA parent < 3) is the glTF scene root and
    # skin.skeleton points at it; the forward reader's root-bone ×100 is
    # adaptive, so this all-metre output reads back without cancellation.
    # Dummies (bones 0-2) are NOT emitted for normal models.
    bone_nodes: Dict[int, int] = {}   # BMA bone index → glTF node index
    # real bones = [3..N-1] when dummies are stripped (normal models);
    # ALL bones 0..N-1 for ≤3-bone BMA (empty-joints fix).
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
        # Parent-link fix: the old ``p >= _DUMMY_COUNT`` assumed dummies are
        # stripped (normal-model parents are ≥3).  For ≤3-bone BMA (no
        # stripping, real_bones = 0..N-1) parent indices are 0/1/2 — the old
        # condition treated them all as roots, children links were lost, and
        # the forward reader's skeleton rebuild (parents derived from
        # children) got all −1 (broken hierarchy).  Correct test = is the
        # parent inside real_bones (normal models ⟺ p>=3; ≤3-bone models
        # ⟺ p>=0).
        if p in real_bones:
            w._nodes[bone_nodes[p]].setdefault("children", []).append(bone_nodes[bi])
        # else: root real bone (parent outside real_bones, e.g. dummy 0-2
        # for normal models / -1) — no parent node; it is a glTF scene root
        # (parent = -1).

    # ── Mesh primitive (single, all groups collapsed) ──────────────
    pos_flat, nrm_flat, uv_flat, joints_flat, weights_flat = \
        _extract_mesh(mesh, game_scale, n_joints, joint_offset)
    indices = mesh["indices"]
    vert_count = len(mesh["verts"])

    pos_bv = w.add_buffer_view(_pack_float(pos_flat), _TARGET_ARRAY)
    pos_acc = w.add_accessor(pos_bv, vert_count, 5126, "VEC3", _min_max(pos_flat, 3))
    nrm_bv = w.add_buffer_view(_pack_float(nrm_flat), _TARGET_ARRAY)
    nrm_acc = w.add_accessor(nrm_bv, vert_count, 5126, "VEC3", _min_max(nrm_flat, 3))
    uv_bv = w.add_buffer_view(_pack_float(uv_flat), _TARGET_ARRAY)
    uv_acc = w.add_accessor(uv_bv, vert_count, 5126, "VEC2", _min_max(uv_flat, 2))

    use_ushort = (not indices) or max(indices) < 65536
    idx_comp = 5123 if use_ushort else 5125
    idx_bv = w.add_buffer_view(
        _pack_ushort(indices) if use_ushort else _pack_uint(indices), _TARGET_INDEX)
    idx_acc = w.add_accessor(idx_bv, len(indices), idx_comp, "SCALAR")

    # Empty-joints fix: JOINTS_0/WEIGHTS_0 + IBM are written only when
    # joints exist.  n_joints <= 0 (n_all==0 abnormal file, or the defensive
    # path where BSA bone count < joint_offset) → no skin; these attributes
    # are meaningless without one.
    has_joints = n_joints > 0
    if has_joints:
        joint_bv = w.add_buffer_view(_pack_ubyte(joints_flat), _TARGET_ARRAY)
        joint_acc = w.add_accessor(joint_bv, vert_count, 5121, "VEC4")
        weight_bv = w.add_buffer_view(_pack_float(weights_flat), _TARGET_ARRAY)
        weight_acc = w.add_accessor(weight_bv, vert_count, 5126, "VEC4", _min_max(weights_flat, 4))

        # IBM accessor (column-major MAT4 per joint).  IBM = R·B·R (Ry180
        # conjugate of the BMA bind, translation × game_scale → metres) — unit
        # rotation.  NOT inv(wb), NOT plain bind: the forward reader's read-back
        # needs IBM = R·B·R so bind' = R·IBM·R = B, and Blender's pick_bind_pose
        # (rest from IBM) needs unit rotation to place non-root bones correctly.
        skel = mesh["skeleton"]
        ibm_flat: List[float] = []
        # real bones 3..N-1 (stripped) or ALL bones (≤3-bone BMA) — same set
        # as real_bones[:n_joints].
        for bi in real_bones[:n_joints]:
            m = skel[bi][7]
            ibm_flat.extend([
                m[0], -m[1], m[2], 0.0,
                -m[4], m[5], -m[6], 0.0,
                m[8], -m[9], m[10], 0.0,
                -m[12] * game_scale, m[13] * game_scale, -m[14] * game_scale, 1.0,
            ])
        ibm_bv = w.add_buffer_view(_pack_float(ibm_flat))
        ibm_acc = w.add_accessor(ibm_bv, n_joints, 5126, "MAT4")

    prim: Dict[str, Any] = {
        "attributes": {
            "POSITION": pos_acc,
            "NORMAL": nrm_acc,
            "TEXCOORD_0": uv_acc,
        },
        "indices": idx_acc,
        "mode": 4,
    }
    if has_joints:
        prim["attributes"]["JOINTS_0"] = joint_acc
        prim["attributes"]["WEIGHTS_0"] = weight_acc

    # Material/texture: carry the FULL BMA texture set (diffuse + specular +
    # env) as glTF image URIs so glb_to_bma can round-trip a
    # k_specularenvspecmask material instead of falling back to k_diffuse.
    # (Without the spec/env URIs, glb_to_bma finds no specular → writes
    # k_diffuse — no spec-map modulation of the env reflection → wrong
    # brightness in-game.)  No image bytes are embedded; glb_to_bma
    # classifies by image-name keywords (`_mask_spec` → specular, `cubenv_*`
    # → env).
    materials: List[dict] = []
    textures: List[dict] = []
    images: List[dict] = []
    samplers: List[dict] = []
    tex_names = mesh.get("tex_names") or []
    mat_paths = _extract_material_textures(mesh)
    diffuse = mat_paths.get("texDiffuse") or (tex_names[0] if tex_names else "")
    specular = mat_paths.get("texSpecular", "")
    env = mat_paths.get("texEnv", "")
    if diffuse:
        images.append({"uri": diffuse})
    if specular:
        images.append({"uri": specular})
    if env:
        images.append({"uri": env})

    # Material params carrier (R8.6): the ORIGINAL numeric material params
    # (cLuminosity/cDiffuse/cSpecular/cEnv/fShadowTransp) plus the 57B type0
    # shader feature flags are carried in one of two ways so glb_to_bma can
    # restore them (glTF pbrMetallicRoughness has no such concept):
    #   1. --game-material-json PATH → dump the same dict to PATH as a
    #      standalone JSON sidecar and write NO extras.  Blender drops GLB
    #      extras on import/export but never touches a sidecar file, so this
    #      survives a Blender round-trip.  Highest priority: the JSON is
    #      written even together with --no-extras.
    #   2. otherwise, unless --no-extras → mat["extras"]["gameMaterial"].
    #   3. otherwise → neither (read-back uses the bma_writer template
    #      defaults).
    game_params = _extract_material_params(mesh)
    shader_type, shader_params = _extract_shader_params(mesh)
    if shader_type is not None and shader_params is not None:
        game_params = dict(game_params)
        game_params["shaderType"] = shader_type
        game_params["shaderParams"] = shader_params.hex()
    if game_material_json:
        if game_params:
            gm_path = game_material_json
            os.makedirs(os.path.dirname(gm_path) or ".", exist_ok=True)
            with open(gm_path, "w", encoding="utf-8") as f:
                json.dump(game_params, f, indent=2)
            print(f"[info] Wrote material params JSON: {gm_path}")
        else:
            print("[warn] No material params found — --game-material-json "
                  "not written")

    if images:
        for i in range(len(images)):
            textures.append({"source": i, "sampler": 0})
            samplers.append({})
        mat: Dict[str, Any] = {
            "pbrMetallicRoughness": {
                "metallicFactor": 0.0,
                "roughnessFactor": 0.8,
            },
        }
        if diffuse:
            mat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
        # Write the extras carrier (unless the sidecar JSON is used or
        # --no-extras is set).  Without this a round-tripped original file
        # comes back with the bma_writer template defaults → wrong brightness
        # in-game.  glb_to_bma passes the values back through write_bma's
        # optional overrides; no-extras GLB (mesh2motion etc.) is unaffected.
        # ``--no-extras`` (GUI "导出参数" checkbox unchecked) skips the whole
        # extras.gameMaterial block; texture URIs/images are NOT affected.
        if not no_extras and not game_material_json:
            if game_params:
                mat["extras"] = {"gameMaterial": game_params}
        materials.append(mat)
        prim["material"] = 0

    meshes = [{"primitives": [prim]}]
    # Empty-joints fix: with n_joints>0 the joints list is non-empty
    # (normal models [3..N-1] = real_bones[:n_joints]; ≤3-bone models =
    # all bones).  n_joints<=0 (n_all==0 abnormal file / defensive BSA
    # path) → no skin, mesh node does not reference a skin, and
    # JOINTS_0/WEIGHTS_0 attributes are absent (has_joints=False above) —
    # the output imports cleanly in Blender.
    if has_joints:
        joint_nodes = [bone_nodes[bi] for bi in real_bones[:n_joints]]
        # skin.skeleton = the root real bone node (first joint = bip01) —
        # there is no Armature node to point at.
        root_real_idx = joint_nodes[0]
        skins = [{
            "inverseBindMatrices": ibm_acc,
            "joints": joint_nodes,
            "skeleton": root_real_idx,
        }]

        mesh_node_idx = len(w._nodes)
        mesh_node: Dict[str, Any] = {"name": "Mesh", "mesh": 0, "skin": 0}
        w._nodes.append(mesh_node)

        scene_nodes = [root_real_idx, mesh_node_idx]
    else:
        # defensive: no joints at all → static mesh (no skin, no
        # JOINTS/WEIGHTS attributes).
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
        # same chain as mesh/bind.  (anim_gs param kept for API compat;
        # callers should pass game_scale.)  BSA de-conjugated — no verbatim.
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
                             "Art-space contract: IBM=R·B·R×gs, no Armature "
                             "node (root real bone is the scene root).")
    parser.add_argument("--anim-game-scale", type=float, default=0.75,
                        help="Animation position multiplier (default 0.75: BSA "
                             "game units → metres, same as --game-scale). "
                             "Kept for API compat; convert() uses game_scale.")
    parser.add_argument("--fps", type=float, default=30.0,
                        help="Frame rate for animation key times (default 30)")
    parser.add_argument("--no-extras", action="store_true",
                        help="Skip writing material extras.gameMaterial "
                             "(cLuminosity/cDiffuse/cSpecular/cEnv/"
                             "fShadowTransp + type0 shader params) to the GLB. "
                             "Texture images/URIs (diffuse/spec/env) are still "
                             "written.  A GLB without extras round-trips with "
                             "bma_writer template defaults (brightness may "
                             "change).")
    parser.add_argument("--game-material-json", default=None, metavar="PATH",
                        help="Write the material params (gameMaterial dict: "
                             "cLuminosity/cDiffuse/cSpecular/cEnv/"
                             "fShadowTransp numbers + shaderType/shaderParams "
                             "hex) to PATH as a standalone JSON sidecar "
                             "instead of the glTF material extras.  Blender "
                             "drops GLB extras on import/export but never "
                             "touches a sidecar file, so this survives a "
                             "Blender round-trip.  Takes priority over extras "
                             "(no extras are written); with --no-extras the "
                             "JSON is still written.")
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
