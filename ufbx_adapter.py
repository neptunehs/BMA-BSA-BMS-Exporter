#!/usr/bin/env python3
"""
UFBX-based FBX reader adapter.

Calls ``fbx_to_json.exe`` (bundled in this directory) as a
subprocess to parse FBX files, reads the JSON from stdout, and converts to
the same data structures that ``fbx_reader.fbx_interpreter.FBXInterpreter``
produces (``FBXSkeleton``, ``FBXMeshData``, ``FBXSkinData``).

Usage::

    from ufbx_adapter import UFBXInterpreter

    interp = UFBXInterpreter("model.fbx")
    skeleton = interp.extract_skeleton()   # → FBXSkeleton
    mesh     = interp.extract_mesh()       # → FBXMeshData
    skin     = interp.extract_skin()       # → FBXSkinData

For animation curve extraction (BSA pipeline), see ``extract_curves()``.

ufbx matrix format
------------------
ufbx stores 3×4 matrices in **column-major** order as 12 floats
(ufbx.h:365-376, fbx_to_json.c:26)::

    [m00, m10, m20,  m01, m11, m21,  m02, m12, m22,  m03, m13, m23]

    col 0 = (m00, m10, m20)  X basis
    col 1 = (m01, m11, m21)  Y basis
    col 2 = (m02, m12, m22)  Z basis
    col 3 = (m03, m13, m23)  translation

The mathematical matrix C (column-vector convention v' = C·v) is::

    C = [ m00  m01  m02  m03 ]
        [ m10  m11  m12  m13 ]
        [ m20  m21  m22  m23 ]
        [  0    0    0    1  ]

This is expanded to 4×4 row-major with T at [3,7,11] by taking C's **rows**::

    [m00, m01, m02, m03,
     m10, m11, m12, m13,
     m20, m21, m22, m23,
     0,   0,   0,   1  ]

which matches ``fbx_reader.mathutils_lite.Matrix4._m`` storage convention.

> **【2026-07-31 修正】**旧实现误把 ufbx_matrix 当作 "4×3 row-major"
> （`[m00,m01,m02, m10,m11,m12, m20,m21,m22, m30,m31,m32]`）解析，输出等价于 C 的
> **转置**（旋转块逐元素 = C^T 的行），导致 bind 旋转块整体转置错位 90°（游戏内
> tpose 双手朝上、taunt 手臂弯折）。修复见 ``_ufbx_to_16`` docstring。

Note: ufbx ``bone_to_world`` is the forward world bind (node-to-world),
NOT the inverse bind. No inversion is needed.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


# ── Path to fbx_to_json.exe ──────────────────────────────────────────────
# 【2026-08-01 gui 副本修改】gui/ 自包含：exe 与脚本同目录查找，
# 不依赖外部目录即可独立运行。

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_FBX_TO_JSON_EXE = os.path.join(_SCRIPT_DIR, "fbx_to_json.exe")


# ── Data classes (mirroring fbx_reader.fbx_interpreter) ─────────────────

@dataclass
class FBXBone:
    """Single bone with world + local bind matrices.

    Attributes:
        name: Bone name.
        parent_idx: Index into skeleton.bones (or -1 for root).
        bind_matrix: LOCAL (parent-relative) bind, 16 floats row-major
            with T at [12,13,14] (matching bma_writer convention).
        bind_matrix_world: WORLD bind, 16 floats row-major
            with T at [3,7,11] (matching Matrix4._m convention).
        head: World-space translation of the bone (Tx, Ty, Tz).
        tail: Estimated tail position (head + bone_axis × bone_len).
    """
    name: str
    parent_idx: int
    bind_matrix: List[float]          # LOCAL bind (parent-relative)
    bind_matrix_world: List[float]    # WORLD bind
    head: Tuple[float, float, float]
    tail: Tuple[float, float, float]


@dataclass
class FBXSkeleton:
    """Ordered list of bones (parents before children)."""
    bones: List[FBXBone] = field(default_factory=list)


@dataclass
class FBXMeshData:
    """Merged mesh geometry from all FBX meshes."""
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    normals: List[Tuple[float, float, float]] = field(default_factory=list)
    uvs: List[Tuple[float, float]] = field(default_factory=list)
    faces: List[Tuple[int, int, int]] = field(default_factory=list)


@dataclass
class FBXSkinData:
    """Per-vertex skinning data with global bone indices."""
    bone_indices: List[List[int]] = field(default_factory=list)
    weights_dword: List[int] = field(default_factory=list)


# ── Constants ────────────────────────────────────────────────────────────

FBX_KTIME_PER_SEC = 46186158000.0  # FBX 2010+ ktime ticks per second

# ── Matrix conversion helpers ──────────────────────────────────────────


def _ufbx_to_16(m12: List[float]) -> List[float]:
    """Convert ufbx 3×4 column-major (12 floats) to 4×4 row-major (16 floats).

    ufbx_matrix is **3×4 column-major** (ufbx.h:365-376, fbx_to_json.c:26)::

        cols[0] = (m00, m10, m20)  X basis
        cols[1] = (m01, m11, m21)  Y basis
        cols[2] = (m02, m12, m22)  Z basis
        cols[3] = (m03, m13, m23)  translation

    The JSON array from fbx_to_json.c print_matrix is exactly this order::

        [m00, m10, m20,  m01, m11, m21,  m02, m12, m22,  m03, m13, m23]
         idx: 0    1    2    3    4    5    6    7    8    9    10   11

    Mathematically this is the column-vector convention matrix C (v' = C·v)::

        C = [ m00  m01  m02  m03 ]
            [ m10  m11  m12  m13 ]
            [ m20  m21  m22  m23 ]
            [  0    0    0    1  ]

    The pipeline convention (``Matrix4._m`` / ``bind_matrix_world``) is the
    **same mathematical matrix** stored row-major with T at [3,7,11]::

        out = [m00, m01, m02, m03,  m10, m11, m12, m13,  m20, m21, m22, m23,  0, 0, 0, 1]
               └──── Row 0 ────┘   └──── Row 1 ────┘   └──── Row 2 ────┘

    (i.e. take C's rows, not C's transpose).

    >>> _ufbx_to_16([1.0,2.0,3.0, 4.0,5.0,6.0, 7.0,8.0,9.0, 10.0,11.0,12.0])
    [1.0, 4.0, 7.0, 10.0, 2.0, 5.0, 8.0, 11.0, 3.0, 6.0, 9.0, 12.0, 0.0, 0.0, 0.0, 1.0]

    Returns:
        16 floats row-major, T at [3,7,11] (matching ``Matrix4._m``).
    """
    return [
        m12[0], m12[3], m12[6], m12[9],     # Row 0: m00, m01, m02, m03 (Tx)
        m12[1], m12[4], m12[7], m12[10],    # Row 1: m10, m11, m12, m13 (Ty)
        m12[2], m12[5], m12[8], m12[11],    # Row 2: m20, m21, m22, m23 (Tz)
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat4_mul(a: List[float], b: List[float]) -> List[float]:
    """Multiply two 4×4 row-major matrices (16 floats each)."""
    return [
        a[0]*b[0] + a[1]*b[4] + a[2]*b[8] + a[3]*b[12],
        a[0]*b[1] + a[1]*b[5] + a[2]*b[9] + a[3]*b[13],
        a[0]*b[2] + a[1]*b[6] + a[2]*b[10] + a[3]*b[14],
        a[0]*b[3] + a[1]*b[7] + a[2]*b[11] + a[3]*b[15],
        a[4]*b[0] + a[5]*b[4] + a[6]*b[8] + a[7]*b[12],
        a[4]*b[1] + a[5]*b[5] + a[6]*b[9] + a[7]*b[13],
        a[4]*b[2] + a[5]*b[6] + a[6]*b[10] + a[7]*b[14],
        a[4]*b[3] + a[5]*b[7] + a[6]*b[11] + a[7]*b[15],
        a[8]*b[0] + a[9]*b[4] + a[10]*b[8] + a[11]*b[12],
        a[8]*b[1] + a[9]*b[5] + a[10]*b[9] + a[11]*b[13],
        a[8]*b[2] + a[9]*b[6] + a[10]*b[10] + a[11]*b[14],
        a[8]*b[3] + a[9]*b[7] + a[10]*b[11] + a[11]*b[15],
        a[12]*b[0] + a[13]*b[4] + a[14]*b[8] + a[15]*b[12],
        a[12]*b[1] + a[13]*b[5] + a[14]*b[9] + a[15]*b[13],
        a[12]*b[2] + a[13]*b[6] + a[14]*b[10] + a[15]*b[14],
        a[12]*b[3] + a[13]*b[7] + a[14]*b[11] + a[15]*b[15],
    ]


def _mat4_inv(m: List[float]) -> List[float]:
    """Invert a 4×4 row-major matrix (assumes affine: last row [0,0,0,1]).

    The input matrix uses the ``bind_matrix_world`` convention (T at [3,7,11])::

        Row 0: [R_00, R_01, R_02, T_x]
        Row 1: [R_10, R_11, R_12, T_y]
        Row 2: [R_20, R_21, R_22, T_z]
        Row 3: [0,    0,    0,    1   ]

    The inverse of [R|T; 0|1] is [R^T | -R^T·T; 0|1].
    """
    # Extract 3×3 rotation (upper-left, R in row-major storage)
    a00, a01, a02 = m[0], m[1], m[2]
    a10, a11, a12 = m[4], m[5], m[6]
    a20, a21, a22 = m[8], m[9], m[10]
    # Translation (column 3 in row-major = indices [3,7,11])
    tx, ty, tz = m[3], m[7], m[11]

    det = (a00*a11*a22 + a01*a12*a20 + a02*a10*a21
           - a02*a11*a20 - a01*a10*a22 - a00*a12*a21)
    if abs(det) < 1e-12:
        return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    inv_det = 1.0 / det

    # Cofactors → R^T (3×3 inverse since rotation is orthogonal)
    inv = [0.0] * 16
    inv[0] = (a11*a22 - a12*a21) * inv_det
    inv[1] = (a02*a21 - a01*a22) * inv_det
    inv[2] = (a01*a12 - a02*a11) * inv_det
    inv[4] = (a12*a20 - a10*a22) * inv_det
    inv[5] = (a00*a22 - a02*a20) * inv_det
    inv[6] = (a02*a10 - a00*a12) * inv_det
    inv[8] = (a10*a21 - a11*a20) * inv_det
    inv[9] = (a01*a20 - a00*a21) * inv_det
    inv[10] = (a00*a11 - a01*a10) * inv_det

    # Inverse translation = -R_inv · T
    # The inverse rotation is stored row-major:
    #   Row 0: [inv[0], inv[1], inv[2]]
    #   Row 1: [inv[4], inv[5], inv[6]]
    #   Row 2: [inv[8], inv[9], inv[10]]
    # So -R_inv · T = -(R_inv_Row0·T, R_inv_Row1·T, R_inv_Row2·T)
    inv[3] = -(inv[0]*tx + inv[1]*ty + inv[2]*tz)
    inv[7] = -(inv[4]*tx + inv[5]*ty + inv[6]*tz)
    inv[11] = -(inv[8]*tx + inv[9]*ty + inv[10]*tz)

    # Last row = [0, 0, 0, 1]
    inv[12] = 0.0
    inv[13] = 0.0
    inv[14] = 0.0
    inv[15] = 1.0
    return inv


def _world_to_local(world: List[float], parent_world: Optional[List[float]]) -> List[float]:
    """Compute local (parent-relative) bind matrix from world bind.

    local = inv(parent_world) × child_world
    If no parent, returns a copy of the world matrix.
    """
    if parent_world is None:
        return world[:]
    parent_inv = _mat4_inv(parent_world)
    return _mat4_mul(parent_inv, world)


# ── JSON Parsing ────────────────────────────────────────────────────────


def _clean_json_text(text: str) -> str:
    """Strip non-JSON prefix lines (e.g. Visual Studio vcvars header)."""
    start = text.find('{')
    if start >= 0:
        return text[start:]
    return text


def parse_ufbx_json(fbx_path: str, fps: Optional[float] = None) -> dict:
    """Call ``fbx_to_json.exe`` as subprocess and parse JSON output.

    Args:
        fbx_path: Path to the FBX file.
        fps: Optional sample rate for ``node_evaluated`` (passed as
            ``--fps N`` to fbx_to_json.exe).  When ``None`` the exe samples
            at the scene's ``frames_per_second`` (Taunt.fbx = 24 fps).
            Pass the BSA pipeline fps (e.g. 30.0) so ``node_evaluated``
            frames align 1:1 with BSA frames.

    Returns:
        Parsed JSON dict with keys ``nodes``, ``meshes``, ``metadata``.

    Raises:
        FileNotFoundError: If ``fbx_to_json.exe`` or ``fbx_path`` not found.
        subprocess.CalledProcessError: If the exe returns non-zero.
        json.JSONDecodeError: If output is not valid JSON.
    """
    if not os.path.isfile(_FBX_TO_JSON_EXE):
        raise FileNotFoundError(
            f"fbx_to_json.exe not found at {_FBX_TO_JSON_EXE}. "
            f"gui/ 目录需自带 fbx_to_json.exe（与脚本同目录）。"
        )
    if not os.path.isfile(fbx_path):
        raise FileNotFoundError(f"FBX file not found: {fbx_path}")

    cmd = [_FBX_TO_JSON_EXE, fbx_path]
    if fps is not None:
        cmd += ["--fps", str(fps)]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
    )
    text = _clean_json_text(result.stdout)
    return json.loads(text)


# ── Skeleton Extraction ─────────────────────────────────────────────────


def _compute_head_tail(world_mat: List[float]) -> Tuple[
        Tuple[float, float, float], Tuple[float, float, float]]:
    """Compute head (translation) and tail (head + Z-axis * length).

    ``world_mat`` is 4×4 row-major with T at [3,7,11].
    Bone Z-axis = column 2 = (m[2], m[6], m[10]).
    """
    tx, ty, tz = world_mat[3], world_mat[7], world_mat[11]
    az_x, az_y, az_z = world_mat[2], world_mat[6], world_mat[10]
    bone_len = math.sqrt(az_x * az_x + az_y * az_y + az_z * az_z)
    if bone_len < 0.001:
        bone_len = 5.0
    head = (float(tx), float(ty), float(tz))
    tail = (
        float(tx + az_x * bone_len),
        float(ty + az_y * bone_len),
        float(tz + az_z * bone_len),
    )
    return head, tail


def _build_bone_name_to_world_from_bind_poses(json_data: dict) -> Dict[str, List[float]]:
    """Build ``node_name → world_bind_16`` map from bind_poses (FALLBACK ONLY).

    Scans all bind pose entries where ``name`` contains ``"BindPose"`` or
    ``"skinCluster"``, and for each ``bone_pose`` extracts the
    ``bone_to_world`` matrix (3×4 column-major → 16-float row-major).

    ⚠️ **2026-07-31**: 本函数仅作 ``node_to_world`` 缺失时的 fallback。
    多皮肤簇 FBX（Maria.fbx: body ``skinCluster1`` + sword ``skinCluster2``）
    各簇的 ``bone_to_world`` 可能互相不一致（实测 skinCluster2 在 21/65 骨上
    偏差达 0.73 单位 / 1°），last-wins 会选中错误（武器）簇。蒙皮权威来源是
    ``node_to_world``（ufbx.h:2031-2037 ``geometry_to_world =
    bone->node_to_world × geometry_to_bone``）。

    Returns a dict keyed by node name.
    """
    bind_poses = json_data.get("bind_poses", [])
    name_to_world: Dict[str, List[float]] = {}
    for bp in bind_poses:
        name = bp.get("name", "")
        if "BindPose" not in name and "skinCluster" not in name and "bindpose" not in name.lower():
            continue
        for bone_pose in bp.get("bone_poses", []):
            node_name = bone_pose.get("node_name", "")
            b2w = bone_pose.get("bone_to_world")
            if node_name and b2w and len(b2w) >= 12:
                # First-wins instead of last-wins: prefer the first (body) cluster
                # when multiple skin clusters disagree. Avoids picking the sword's
                # bind pose for the whole skeleton (see spec: World Bind Source Selection).
                if node_name not in name_to_world:
                    name_to_world[node_name] = _ufbx_to_16(b2w[:12])
    return name_to_world


def extract_skeleton(json_data: dict) -> FBXSkeleton:
    """Extract skeleton from ufbx JSON.

    Returns bones ordered parents-before-children, matching
    ``fbx_interpreter.FBXSkeleton`` convention.

    Each bone gets:
      - ``bind_matrix_world``: world bind (T at [3,7,11], Matrix4._m convention)
      - ``bind_matrix``: LOCAL parent-relative bind (T at [12,13,14], BMA convention)

    The world bind matrix is taken from **``node_to_world``** — the ufbx node
    hierarchy's static world transform.  This is the authoritative skinning
    source (ufbx.h:2031-2037: ``geometry_to_world = bone->node_to_world ×
    geometry_to_bone``; ``bind_to_world`` is "not generally needed for
    skinning").  It is also the same hierarchy the BSA animation
    (``node_evaluated``) is evaluated from, so bind and animation stay
    consistent.

    ⚠️ **2026-07-31**: 不再用 BindPose 的 ``bone_to_world`` 覆盖
    ``node_to_world``。Maria.fbx 有两个皮肤簇（body skinCluster1 == node_to_world
    65/65 骨一致；sword skinCluster2 在 21/65 骨上偏差 0.73 单位 / 1°），旧
    last-wins 逻辑选中武器簇导致 bind 整体偏差。bind_poses 仅作 fallback。
    """
    nodes = json_data.get("nodes", [])

    # Step 1: collect bone node indices (is_bone == true)
    bone_node_indices: List[int] = []
    for ni, node in enumerate(nodes):
        if node.get("is_bone", False):
            bone_node_indices.append(ni)

    if not bone_node_indices:
        return FBXSkeleton()

    # Step 2: Build parent-child relationships
    bone_set = set(bone_node_indices)
    children_of: Dict[int, List[int]] = {}
    root_nodes: List[int] = []
    for ni in bone_node_indices:
        p = nodes[ni].get("parent", -1)
        if p is not None and p >= 0 and p in bone_set:
            children_of.setdefault(p, []).append(ni)
        else:
            root_nodes.append(ni)

    # Step 3: Depth-first ordering — matches fbx_reader's ordered output
    # (parents before children, tree-order traversal, not simple array order).
    ordered_node_indices: List[int] = []
    visited: set = set()

    def _dfs(ni: int) -> None:
        if ni in visited:
            return
        visited.add(ni)
        ordered_node_indices.append(ni)
        for child in children_of.get(ni, []):
            _dfs(child)

    # Process root nodes in their original order
    for root in root_nodes:
        _dfs(root)
    # Append any remaining bone nodes not reachable from roots (shouldn't happen)
    for ni in bone_node_indices:
        if ni not in visited:
            ordered_node_indices.append(ni)

    # Step 3a: Pre-build bind pose name → world matrix map (fallback only;
    # node_to_world is the authoritative skinning source, see spec
    # "World Bind Source Selection" — bind_poses may disagree per skin cluster).
    bind_pose_worlds = _build_bone_name_to_world_from_bind_poses(json_data)

    # Step 3b: build bone list with world + local bind matrices.
    #
    # Architecture:
    #   bind_matrix_world = world bind from **node_to_world** (authoritative:
    #                       ufbx.h:2031-2037 skinning uses bone->node_to_world;
    #                       bind_to_world "not generally needed for skinning"),
    #                       T at [3,7,11] (Matrix4._m convention).
    #                       bind_poses only as fallback when node_to_world missing.
    #   bind_matrix       = LOCAL parent-relative bind, T at [12,13,14] (BMA convention).
    #
    # The local bind is computed as:
    #   local = inv(parent_world) × world
    # with translation moved to [12,13,14] for bma_writer compatibility.
    bones: List[FBXBone] = []
    node_to_bone_idx: Dict[int, int] = {}

    # First pass: build all bones with world bind from node_to_world
    for bone_node_idx in ordered_node_indices:
        node = nodes[bone_node_idx]
        name = node.get("name", f"bone_{bone_node_idx}")

        # Convert ufbx 3×4 → 4×4 row-major world bind
        world_12 = node.get("node_to_world", [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0])
        world_16 = _ufbx_to_16(world_12)

        # Compute parent bone index
        parent_node = node.get("parent", -1)
        parent_bone_idx = -1
        if parent_node >= 0 and parent_node in node_to_bone_idx:
            parent_bone_idx = node_to_bone_idx[parent_node]

        # --- World bind matrix — node_to_world is the authoritative source ---
        # (ufbx.h:2031-2037: skinning = bone->node_to_world × geometry_to_bone;
        # bind_to_world is "not generally needed for skinning").  Maria.fbx has
        # two skin clusters (body skinCluster1 == node_to_world, sword
        # skinCluster2 diverges by up to 0.73 units / 1°); old last-wins
        # bind-pose override picked the WRONG (weapon) pose for the whole
        # skeleton.  bind_poses used only when node_to_world is missing.
        world_mat = world_16[:]
        if name in bind_pose_worlds and not node.get("node_to_world"):
            world_mat = bind_pose_worlds[name][:]

        # --- Local bind matrix (parent-relative, T at [12,13,14]) ---
        # local = inv(parent_world) × child_world
        # NOTE: local bind is computed lazily below in a second pass, because
        # the parent's world bind may come from bind_pose fallback too.
        # For now we store the world matrix.

        # head/tail from world bind (T at [3,7,11])
        head, tail = _compute_head_tail(world_mat)

        bone = FBXBone(
            name=name,
            parent_idx=parent_bone_idx,
            bind_matrix=[],                   # filled in second pass
            bind_matrix_world=world_mat,
            head=head,
            tail=tail,
        )
        node_to_bone_idx[bone_node_idx] = len(bones)
        bones.append(bone)

    # Second pass: compute local bind matrices from (possibly overridden) world binds
    for i, bone in enumerate(bones):
        if bone.parent_idx >= 0:
            parent_world = bones[bone.parent_idx].bind_matrix_world
            local_mat = _world_to_local(bones[i].bind_matrix_world, parent_world)
        else:
            local_mat = bones[i].bind_matrix_world[:]
        local_bind = [
            local_mat[0], local_mat[1], local_mat[2], 0.0,
            local_mat[4], local_mat[5], local_mat[6], 0.0,
            local_mat[8], local_mat[9], local_mat[10], 0.0,
            local_mat[3], local_mat[7], local_mat[11], 1.0,
        ]
        bones[i].bind_matrix = local_bind

    return FBXSkeleton(bones=bones)


# ── Mesh Extraction ─────────────────────────────────────────────────────


def extract_mesh(json_data: dict) -> FBXMeshData:
    """Extract mesh data from ufbx JSON, merging all geometries.

    Returns:
        ``FBXMeshData`` with concatenated positions/normals/UVs across all
        meshes. Face indices are offset per mesh (matching ``fbx_interpreter``
        behaviour).

    Note:
        UV V-coordinate is flipped (``v = 1.0 - v``) to match the
        ``fbx_interpreter._extract_layer_element`` convention: FBX stores
        V-coordinates with 0 at bottom (standard UV mapping), while the
        game-convention UV (used by the pipeline and the engine) has V=0
        at the top. This reader-level flip is the ONLY flip — downstream
        ``build_obj_data`` must NOT flip V again (its ``--flip-v`` is OFF
        by default since 2026-07-31; flipping twice produced the maria
        "face unclear" double-flip bug).
    """
    mesh_data = FBXMeshData()
    meshes = json_data.get("meshes", [])

    for mesh in meshes:
        vert_offset = len(mesh_data.positions)

        # -- Positions --
        verts = mesh.get("vertices", [])
        for v in verts:
            mesh_data.positions.append((float(v[0]), float(v[1]), float(v[2])))

        # -- Normals --
        norms = mesh.get("normals", [])
        for n in norms:
            mesh_data.normals.append((float(n[0]), float(n[1]), float(n[2])))

        # -- UVs (first UV set) --
        # Apply V-flip (1.0 - v) to match fbx_interpreter behavior.
        # fbx_interpreter._extract_layer_element applies V-flip during
        # extraction for all mapping modes (ByPolygonVertex, ByVertex, AllSame).
        uvs = mesh.get("uvs", [])
        for uv in uvs:
            mesh_data.uvs.append((float(uv[0]), 1.0 - float(uv[1])))

        # -- Triangulated indices --
        indices = mesh.get("indices", [])
        for i in range(0, len(indices), 3):
            if i + 2 < len(indices):
                mesh_data.faces.append((
                    int(indices[i]) + vert_offset,
                    int(indices[i + 1]) + vert_offset,
                    int(indices[i + 2]) + vert_offset,
                ))

    return mesh_data


# ── Skin Extraction ─────────────────────────────────────────────────────


def extract_skin(json_data: dict, skeleton: FBXSkeleton) -> FBXSkinData:
    """Extract skinning data from ufbx JSON.

    Iterates over ALL meshes with skin data (body + weapon etc.), resolving
    ufbx cluster indices to global bone indices via each cluster's
    ``bone_node`` field and the skeleton bone ordering.

    Returns:
        ``FBXSkinData`` with per-vertex ``bone_indices`` (global, 255=unused)
        and ``weights_dword`` (packed 4×8-bit, sum=255).
    """
    skin_data = FBXSkinData()
    meshes = json_data.get("meshes", [])
    nodes = json_data.get("nodes", [])
    if not meshes or not skeleton.bones:
        return skin_data

    # Build bone_node (node index) → skeleton bone index mapping once
    # Skeleton is ordered by extract_skeleton() which uses DFS.
    # Map each bone node index (from the nodes array) to its skeleton position.
    bone_node_to_skel_idx: Dict[int, int] = {}
    for ni, node in enumerate(nodes):
        if node.get("is_bone", False):
            name = node.get("name", "")
            for bi, bone in enumerate(skeleton.bones):
                if bone.name == name:
                    bone_node_to_skel_idx[ni] = bi
                    break

    # Track vertex offset across meshes (to align skin entries with
    # the concatenated vertex buffer from extract_mesh())
    vertex_offset = 0

    for mesh in meshes:
        skin = mesh.get("skin")
        if skin is None:
            # Advance vertex offset even for non-skinned meshes
            vertex_offset += len(mesh.get("vertices", []))
            continue

        clusters = skin.get("clusters", [])
        vertex_bones = skin.get("vertex_bones", [])
        mesh_vert_count = len(mesh.get("vertices", []))

        if not clusters or not vertex_bones:
            vertex_offset += mesh_vert_count
            continue

        # Build cluster_index → bone_index mapping for this mesh's clusters
        cluster_to_bone: Dict[int, int] = {}
        for ci, cluster in enumerate(clusters):
            bone_node = cluster.get("bone_node", -1)
            if bone_node in bone_node_to_skel_idx:
                cluster_to_bone[ci] = bone_node_to_skel_idx[bone_node]

        # Process per-vertex skin data for this mesh
        for vi, vb in enumerate(vertex_bones):
            if vi >= mesh_vert_count:
                break  # safety: vertex_bones shouldn't exceed mesh vertices

            indices = vb.get("indices", [-1, -1, -1, -1])
            weights = vb.get("weights", [0.0, 0.0, 0.0, 0.0])

            bones_list = [255, 255, 255, 255]
            weight_vals = [0.0, 0.0, 0.0, 0.0]

            total_weight = 0.0
            for k in range(4):
                ci = indices[k] if k < len(indices) else -1
                w = float(weights[k]) if k < len(weights) else 0.0
                if ci >= 0 and w > 0 and ci in cluster_to_bone:
                    bones_list[k] = cluster_to_bone[ci]
                    weight_vals[k] = w
                    total_weight += w

            # Normalise to 8-bit sum = 255
            if total_weight > 0:
                int_weights = [
                    max(0, min(255, int(round(w / total_weight * 255))))
                    for w in weight_vals
                ]
                # Fix rounding error so sum == 255
                diff = 255 - sum(int_weights)
                int_weights[0] = max(0, min(255, int_weights[0] + diff))
            else:
                int_weights = [0, 0, 0, 0]

            packed = (
                int_weights[0]
                | (int_weights[1] << 8)
                | (int_weights[2] << 16)
                | (int_weights[3] << 24)
            )
            skin_data.bone_indices.append(bones_list)
            skin_data.weights_dword.append(packed)

        vertex_offset += mesh_vert_count

    return skin_data


# ── Animation Curve Extraction ────────────────────────────────────────────


def _extract_prerotations(fbx_path: str) -> Dict[str, Tuple[float, float, float]]:
    """Extract PreRotation (Euler XYZ degrees) for each bone from FBX binary.

    Uses ``fbx_reader.fbx_parse`` to parse the FBX binary and traverse the
    ``Objects`` section for ``Model`` nodes with ``PreRotation`` in their
    ``Properties70``.

    Returns:
        ``Dict[binary_bone_name, (rx, ry, rz)]`` — PreRotation in degrees.

    Evidence anchor: ufbx.c:22789 reads ``ufbxi_PreRotation`` from props,
    ufbx.c:22876 applies it as ``ufbxi_mul_rotate(&t, pre_rotation, ...)``.
    """
    from fbx_reader.fbx_parse import parse as fbx_parse
    from fbx_reader.fbx_interpreter import elem_find_first, elem_find_all

    root_elem, fbx_version = fbx_parse(fbx_path)
    objects_elem = elem_find_first(root_elem, b'Objects')
    if objects_elem is None:
        return {}

    prerotations: Dict[str, Tuple[float, float, float]] = {}

    # Iterate all child elements of Objects
    for obj_elem in (objects_elem.elems if hasattr(objects_elem, 'elems') else []):
        if obj_elem.id != b'Model' and obj_elem.id != b'NodeAttribute':
            continue

        # Get the bone name (second property or from Properties70)
        name = ""
        # Model: uid: int64, name: bytes, class: bytes
        # NOTE: props[1] is the raw Model property name which carries a
        # trailing NUL + class suffix (e.g. b'mixamorig:Hips\x00\x01Model').
        # Truncate at the first NUL to recover the pure bone name so the
        # PreRotation keys match the skeleton bone names.
        props = obj_elem.props if hasattr(obj_elem, 'props') else []
        if len(props) >= 2 and isinstance(props[1], bytes):
            name = props[1].split(b'\x00')[0].decode('utf-8', errors='replace')
        if not name:
            continue

        # Find Properties70 → Property "PreRotation"
        props70 = elem_find_first(obj_elem, b'Properties70')
        if props70 is None:
            continue
        for prop in (props70.elems if hasattr(props70, 'elems') else []):
            if prop.id != b'P' or not prop.props:
                continue
            pname = prop.props[0]
            if isinstance(pname, bytes) and pname == b'PreRotation':
                # P element directly stores: [name, type, label, flags, rx, ry, rz, ...]
                # Example: [b'PreRotation', b'Vector3D', b'Vector', b'', 100.68, 90.29, -1.22e-12]
                pprops = prop.props
                rx = float(pprops[4]) if len(pprops) > 4 else 0.0
                ry = float(pprops[5]) if len(pprops) > 5 else 0.0
                rz = float(pprops[6]) if len(pprops) > 6 else 0.0
                prerotations[name] = (rx, ry, rz)
                break

    return prerotations


def extract_node_evaluated(json_data: dict) -> Dict[str, List[Tuple[Tuple, Tuple]]]:
    """Extract per-frame evaluated local TRS from ufbx ``node_evaluated``.

    ``node_evaluated`` is emitted by ``fbx_to_json.exe`` (``fbx_to_json.c:349-373``)
    via ``ufbx_evaluate_transform(stack->anim, node, time)`` per frame — the
    C-side native evaluation that includes PreRotation, PostRotation,
    RotationOrder and pivots (ufbx.c:22876 ``ufbxi_mul_rotate(&t, pre_rotation, ...)``).

    Format::

        node_evaluated[].node          = bone name
        node_evaluated[].frames[].t    = [tx, ty, tz]
        node_evaluated[].frames[].r    = [qx, qy, qz, qw]
        node_evaluated[].frames[].s    = [sx, sy, sz]

    Returns:
        ``Dict[bone_name, List[((tx,ty,tz), (qx,qy,qz,qw))]]`` — one entry
        per frame, in FBX native space (no conjugation, no game scale).

    Note:
        This is the **independent truth** for BSA validation.  The python
        ``extract_evaluated_frames`` path and ``fbx_to_bsa.py`` share the same
        PreRot⊗Euler evaluation code (circular self-proof); ``node_evaluated``
        comes from the ufbx C library itself and breaks that cycle.
    """
    animations = json_data.get("animations", [])
    if not animations:
        return {}
    anim = animations[0]
    result: Dict[str, List[Tuple[Tuple, Tuple]]] = {}
    for ne in anim.get("node_evaluated", []):
        node = ne.get("node", "")
        frames = []
        for fr in ne.get("frames", []):
            t = fr.get("t", [0.0, 0.0, 0.0])
            r = fr.get("r", [0.0, 0.0, 0.0, 1.0])
            frames.append(((float(t[0]), float(t[1]), float(t[2])),
                           (float(r[0]), float(r[1]), float(r[2]), float(r[3]))))
        result[node] = frames
    return result


def extract_evaluated_frames(fbx_path: str, fps: float = 30.0) -> Tuple:
    """Extract per-frame evaluated local TRS from FBX via ufbx + PreRotation.

    Primary source: **C-side ``node_evaluated``** (``fbx_to_json.c:349-373``),
    computed by ``ufbx_evaluate_transform()`` inside the ufbx C library.  This
    includes PreRotation, PostRotation, RotationOrder, pivots AND the curve's
    declared interpolation mode (Mixamo = CUBIC + AUTO tangent,
    ``KeyAttrFlags=0x2108``; ufbx evaluates cubic Bézier, ufbx.c:30888).

    Fallback (only if the exe predates ``node_evaluated``): per-frame python
    sampling of the raw Euler curves: ``local(t) = T(t) * PreRot * Euler(t)``
    (linear interpolation).  This fallback is KNOWN to diverge from the C-side
    truth by up to 3.7° between keyframes and must not be used for production
    BSA output.

    Returns a 5-tuple:
        ``(skeleton, frame_data, duration_sec, fps, prerotations)``

    where:
        - ``skeleton``: ``FBXSkeleton`` (for bone names/indices/parents)
        - ``frame_data``: ``List[Dict[bone_name, ((tx,ty,tz), (qx,qy,qz,qw))]]``
          per-frame bone locals (FBX native space, no conjugation, no scale)
        - ``duration_sec``: total animation duration
        - ``fps``: frame rate used
        - ``prerotations``: ``Dict[bone_name, (rx,ry,rz)]`` in degrees
    """
    json_data = parse_ufbx_json(fbx_path, fps=fps)
    skeleton = extract_skeleton(json_data)

    # Build bone name → index map
    bone_name_to_idx: Dict[str, int] = {}
    for bi, bone in enumerate(skeleton.bones):
        bone_name_to_idx[bone.name] = bi

    animations = json_data.get("animations", [])
    if not animations:
        return skeleton, [], 0.0, fps, {}

    anim = animations[0]
    time_begin = float(anim.get("time_begin", 0.0))
    time_end = float(anim.get("time_end", 0.0))
    duration_sec = time_end - time_begin

    # Extract PreRotation from FBX binary (report-only; the C-side node_evaluated
    # already includes PreRotation natively)
    prerotations = _extract_prerotations(fbx_path)

    # ── Primary: C-side node_evaluated (ufbx_evaluate_transform per frame) ──
    node_eval = extract_node_evaluated(json_data)
    if node_eval:
        # All nodes are sampled in node_evaluated (fbx_to_json.c:351 loops over
        # scene nodes); keep only bones that belong to the skeleton.
        num_frames = len(next(iter(node_eval.values())))
        frame_data: List[Dict[str, Tuple]] = []
        for f_idx in range(num_frames):
            frame_bones: Dict[str, Tuple] = {}
            for bone in skeleton.bones:
                bname = bone.name
                frames = node_eval.get(bname)
                if frames is not None and f_idx < len(frames):
                    frame_bones[bname] = frames[f_idx]
                else:
                    # Bone missing from node_evaluated (shouldn't happen):
                    # fall back to rest-pose identity local.
                    wm = bone.bind_matrix_world
                    pm = skeleton.bones[bone.parent_idx].bind_matrix_world if bone.parent_idx >= 0 else None
                    if pm:
                        dx = wm[3] - pm[3]; dy = wm[7] - pm[7]; dz = wm[11] - pm[11]
                        lx = pm[0]*dx + pm[4]*dy + pm[8]*dz
                        ly = pm[1]*dx + pm[5]*dy + pm[9]*dz
                        lz = pm[2]*dx + pm[6]*dy + pm[10]*dz
                    else:
                        lx, ly, lz = wm[3], wm[7], wm[11]
                    frame_bones[bname] = ((lx, ly, lz), (0.0, 0.0, 0.0, 1.0))
            frame_data.append(frame_bones)
        print(f"[info] Evaluated {len(frame_data)} frames for {len(skeleton.bones)} bones "
              f"({len(prerotations)} with PreRotation) [C-side node_evaluated]")
        return skeleton, frame_data, duration_sec, fps, prerotations

    # ── Fallback: python linear sampling (stale exe without node_evaluated) ──
    print("[warn] node_evaluated missing (stale fbx_to_json.exe?) — "
          "using python linear sampling fallback (not C-side truth!)")

    # Convert to quaternions for later use
    prerot_quats: Dict[str, Tuple[float, float, float, float]] = {}
    for bname, (rx, ry, rz) in prerotations.items():
        prerot_quats[bname] = _euler_to_quaternion(rx, ry, rz)

    # Process node curves
    node_curves = anim.get("node_curves", [])
    bone_curves: Dict[str, Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]]] = {}
    for nc in node_curves:
        node_name = nc.get("node", "")
        if node_name not in bone_name_to_idx:
            continue
        curves: Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]] = {
            "translate": [None, None, None],
            "rotate": [None, None, None],
        }
        trans = nc.get("translate", {})
        if trans:
            for ai, axis in enumerate(["x", "y", "z"]):
                ad = trans.get(axis)
                if ad is not None and "times" in ad and "values" in ad:
                    times_s = ad["times"]
                    values = ad["values"]
                    if len(times_s) == len(values) and len(times_s) > 0:
                        ktimes = np.array(
                            [int(t * FBX_KTIME_PER_SEC) for t in times_s],
                            dtype=np.int64,
                        )
                        curves["translate"][ai] = (ktimes, np.array(values, dtype=np.float32))
        rot = nc.get("rotate", {})
        if rot:
            for ai, axis in enumerate(["x", "y", "z"]):
                ad = rot.get(axis)
                if ad is not None and "times" in ad and "values" in ad:
                    times_s = ad["times"]
                    values = ad["values"]
                    if len(times_s) == len(values) and len(times_s) > 0:
                        ktimes = np.array(
                            [int(t * FBX_KTIME_PER_SEC) for t in times_s],
                            dtype=np.int64,
                        )
                        curves["rotate"][ai] = (ktimes, np.array(values, dtype=np.float32))
        bone_curves[node_name] = curves

    # Determine frame count
    num_frames = max(1, int(round(duration_sec * fps)) + 1)
    min_ktime = int(time_begin * FBX_KTIME_PER_SEC)

    # Per-frame sampling from fbx_reader curves
    frame_data: List[Dict[str, Tuple]] = []
    for f_idx in range(num_frames):
        ktime = int((time_begin + f_idx / fps) * FBX_KTIME_PER_SEC)
        frame_bones: Dict[str, Tuple] = {}
        for bone in skeleton.bones:
            bname = bone.name
            if bname not in bone_curves:
                # No animation → use node_to_parent (static) for translation
                # Extract from skeleton's bind_matrix (local matrix)
                wm = bone.bind_matrix_world
                pm = skeleton.bones[bone.parent_idx].bind_matrix_world if bone.parent_idx >= 0 else None
                if pm:
                    dx = wm[3] - pm[3]; dy = wm[7] - pm[7]; dz = wm[11] - pm[11]
                    lx = pm[0]*dx + pm[4]*dy + pm[8]*dz
                    ly = pm[1]*dx + pm[5]*dy + pm[9]*dz
                    lz = pm[2]*dx + pm[6]*dy + pm[10]*dz
                else:
                    lx, ly, lz = wm[3], wm[7], wm[11]
                frame_bones[bname] = ((lx, ly, lz), (0.0, 0.0, 0.0, 1.0))
                continue

            curves = bone_curves[bname]

            # Sample translation
            t_curves = curves.get("translate", [None, None, None])
            if all(c is not None for c in t_curves):
                # Use sample function from fbx_to_bsa style
                tx = _sample_curve(t_curves[0][0], t_curves[0][1], ktime)
                ty = _sample_curve(t_curves[1][0], t_curves[1][1], ktime)
                tz = _sample_curve(t_curves[2][0], t_curves[2][1], ktime)
            else:
                # Fall back to rest pose position
                m = bone.bind_matrix_world
                wx, wy, wz = m[3], m[7], m[11]
                p = bone.parent_idx
                if p >= 0 and p < len(skeleton.bones):
                    pm = skeleton.bones[p].bind_matrix_world
                    dx = wx - pm[3]; dy = wy - pm[7]; dz = wz - pm[11]
                    tx = pm[0]*dx + pm[4]*dy + pm[8]*dz
                    ty = pm[1]*dx + pm[5]*dy + pm[9]*dz
                    tz = pm[2]*dx + pm[6]*dy + pm[10]*dz
                else:
                    tx, ty, tz = wx, wy, wz

            # Sample rotation
            r_curves = curves.get("rotate", [None, None, None])
            if all(c is not None for c in r_curves):
                rx = _sample_curve(r_curves[0][0], r_curves[0][1], ktime)
                ry = _sample_curve(r_curves[1][0], r_curves[1][1], ktime)
                rz = _sample_curve(r_curves[2][0], r_curves[2][1], ktime)
                # Compose: local_rot = PreRotation × Euler(t)
                euler_q = _euler_to_quaternion(rx, ry, rz)
                if bname in prerot_quats:
                    final_q = _quat_mul(prerot_quats[bname], euler_q)
                else:
                    final_q = euler_q
            else:
                final_q = (0.0, 0.0, 0.0, 1.0)

            frame_bones[bname] = ((tx, ty, tz), final_q)
        frame_data.append(frame_bones)

    print(f"[info] Evaluated {len(frame_data)} frames for {len(skeleton.bones)} bones "
          f"({len(prerotations)} with PreRotation)")
    return skeleton, frame_data, duration_sec, fps, prerotations


def _sample_curve(times: np.ndarray, values: np.ndarray, ktime: int) -> float:
    """Linear interpolation at *ktime* (FBX ktime units)."""
    if len(times) == 0:
        return 0.0
    if ktime <= times[0]:
        return float(values[0])
    if ktime >= times[-1]:
        return float(values[-1])
    idx = int(np.searchsorted(times, ktime, side="right") - 1)
    idx = max(0, min(idx, len(times) - 2))
    t0 = float(times[idx])
    t1 = float(times[idx + 1])
    v0 = float(values[idx])
    v1 = float(values[idx + 1])
    if t1 == t0:
        return v0
    t = (ktime - t0) / (t1 - t0)
    return v0 * (1.0 - t) + v1 * t


def _quat_mul(a, b):
    """Multiply two quaternions (x,y,z,w)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _euler_to_quaternion(x_deg: float, y_deg: float, z_deg: float) -> Tuple[float, float, float, float]:
    """Convert Euler XYZ (degrees) to quaternion (x,y,z,w)."""
    cx = math.cos(math.radians(x_deg) * 0.5)
    sx = math.sin(math.radians(x_deg) * 0.5)
    cy = math.cos(math.radians(y_deg) * 0.5)
    sy = math.sin(math.radians(y_deg) * 0.5)
    cz = math.cos(math.radians(z_deg) * 0.5)
    sz = math.sin(math.radians(z_deg) * 0.5)
    qx = sx * cy * cz - cx * sy * sz
    qy = cx * sy * cz + sx * cy * sz
    qz = cx * cy * sz - sx * sy * cz
    qw = cx * cy * cz + sx * sy * sz
    return (qx, qy, qz, qw)


def _compute_rest_pose_positions(skeleton: FBXSkeleton) -> Dict[str, Tuple[float, float, float]]:
    """Compute rest-pose LOCAL (parent-relative) positions from world bind matrices.

    For each bone, computes the parent-relative position:
        local_pos = R_parent · (T_child − T_parent)

    where ``R_parent`` is the rotation part of the parent's ``bind_matrix_world``
    and ``T`` is the translation at [3,7,11] in the row-major world bind matrix.

    Returns:
        ``Dict[bone_name, (lx, ly, lz)]`` — LOCAL position in parent space.
    """
    rest: Dict[str, Tuple[float, float, float]] = {}
    for bi, bone in enumerate(skeleton.bones):
        m = bone.bind_matrix_world
        wx, wy, wz = m[3], m[7], m[11]
        p = bone.parent_idx
        if p >= 0 and p < len(skeleton.bones):
            pm = skeleton.bones[p].bind_matrix_world
            dx, dy, dz = wx - pm[3], wy - pm[7], wz - pm[11]
            lx = pm[0] * dx + pm[4] * dy + pm[8] * dz
            ly = pm[1] * dx + pm[5] * dy + pm[9] * dz
            lz = pm[2] * dx + pm[6] * dy + pm[10] * dz
        else:
            lx, ly, lz = wx, wy, wz
        rest[bone.name] = (float(lx), float(ly), float(lz))
    return rest


def _build_interp_stub(
    fbx_path: str,
    json_data: dict,
    skeleton: FBXSkeleton,
    bone_name_to_idx: Dict[str, int],
) -> "UFBXInterpreter":
    """Construct a ``UFBXInterpreter`` without re-parsing the JSON.

    Used by ``extract_curves()`` to return an interpreter with the skeleton
    already extracted (matching the ``fbx_reader.extract_curves()`` pattern).
    """
    interp = UFBXInterpreter.__new__(UFBXInterpreter)
    interp._fbx_path = fbx_path
    interp._json_data = json_data
    interp._skeleton = skeleton
    interp._mesh_data = None
    interp._bone_name_to_idx = {}
    interp._bone_name_to_idx_by_name = bone_name_to_idx
    interp._objects_by_uuid = {}
    interp._connections = []
    return interp


def extract_curves(fbx_path: str) -> Tuple:
    """Extract animation curves from FBX via ufbx.

    Reads ``animations[0]`` from the ufbx JSON and converts to the same
    format as ``fbx_reader``-based ``fbx_to_bsa.extract_curves()``.

    Returns a 5-tuple:

        ``(interp, bone_curves, duration_sec, min_ktime, rest_pose_positions)``

    where:
        - ``interp`` is a ``UFBXInterpreter`` with skeleton pre-extracted
        - ``bone_curves[bone_name]`` = ``{ "translate": [X, Y, Z], "rotate": [X, Y, Z] }``
          where each axis is ``Optional[Tuple[ktimes_ndarray, values_ndarray]]``
        - ``duration_sec`` = total animation duration in seconds
        - ``min_ktime`` = start time in FBX ktime units
        - ``rest_pose_positions[bone_name]`` = LOCAL (parent-relative) position
    """
    json_data = parse_ufbx_json(fbx_path)
    skeleton = extract_skeleton(json_data)

    # Build bone name → index map
    bone_name_to_idx: Dict[str, int] = {}
    for bi, bone in enumerate(skeleton.bones):
        bone_name_to_idx[bone.name] = bi

    # Check for animation data
    animations = json_data.get("animations", [])
    if not animations:
        interp = _build_interp_stub(fbx_path, json_data, skeleton, bone_name_to_idx)
        return interp, {}, 0.0, 0, {}

    anim = animations[0]
    time_begin = float(anim.get("time_begin", 0.0))
    time_end = float(anim.get("time_end", 0.0))
    duration_sec = time_end - time_begin
    min_ktime = int(time_begin * FBX_KTIME_PER_SEC)

    # Process node curves
    bone_curves: Dict[str, Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]]] = {}
    node_curves = anim.get("node_curves", [])

    for nc in node_curves:
        node_name = nc.get("node", "")
        if node_name not in bone_name_to_idx:
            continue

        curves: Dict[str, List[Optional[Tuple[np.ndarray, np.ndarray]]]] = {
            "translate": [None, None, None],
            "rotate": [None, None, None],
        }

        # --- Translation curves ---
        trans = nc.get("translate", {})
        if trans:
            for ai, axis in enumerate(["x", "y", "z"]):
                ad = trans.get(axis)
                if ad is not None and "times" in ad and "values" in ad:
                    times_s = ad["times"]
                    values = ad["values"]
                    if len(times_s) == len(values) and len(times_s) > 0:
                        ktimes = np.array(
                            [int(t * FBX_KTIME_PER_SEC) for t in times_s],
                            dtype=np.int64,
                        )
                        curves["translate"][ai] = (ktimes, np.array(values, dtype=np.float32))

        # --- Rotation curves (values in DEGREES, matching FBX convention) ---
        rot = nc.get("rotate", {})
        if rot:
            for ai, axis in enumerate(["x", "y", "z"]):
                ad = rot.get(axis)
                if ad is not None and "times" in ad and "values" in ad:
                    times_s = ad["times"]
                    values = ad["values"]
                    if len(times_s) == len(values) and len(times_s) > 0:
                        ktimes = np.array(
                            [int(t * FBX_KTIME_PER_SEC) for t in times_s],
                            dtype=np.int64,
                        )
                        curves["rotate"][ai] = (ktimes, np.array(values, dtype=np.float32))

        bone_curves[node_name] = curves

    # Compute rest-pose LOCAL positions from bind matrices
    rest_pose_positions = _compute_rest_pose_positions(skeleton)

    # Build interpreter stub for caller access (e.g. _bone_name_to_idx_by_name)
    interp = _build_interp_stub(fbx_path, json_data, skeleton, bone_name_to_idx)

    return interp, bone_curves, duration_sec, min_ktime, rest_pose_positions


# ── UFBXInterpreter class (drop-in for FBXInterpreter) ──────────────────


class UFBXInterpreter:
    """Drop-in replacement for ``fbx_reader.fbx_interpreter.FBXInterpreter``.

    Usage::

        interp = UFBXInterpreter("model.fbx")
        skeleton = interp.extract_skeleton()
        mesh     = interp.extract_mesh()
        skin     = interp.extract_skin()

    Attributes set for backward compatibility (used by pipeline scripts):
        ``_skeleton`` — ``FBXSkeleton`` (set by ``extract_skeleton()``)
        ``_mesh_data`` — ``FBXMeshData`` (set by ``extract_mesh()``)
        ``_bone_name_to_idx_by_name`` — ``Dict[str, int]`` (bone name → index)
        ``_objects_by_uuid`` — ``Dict[int, Any]`` (always empty; ufbx JSON
        has no raw FBX object tree)
    """

    def __init__(self, fbx_path: str):
        self._fbx_path = fbx_path
        self._json_data = parse_ufbx_json(fbx_path)

        # Internal state (set by extraction methods)
        self._skeleton: Optional[FBXSkeleton] = None
        self._mesh_data: Optional[FBXMeshData] = None

        # Backward-compatible attributes
        self._bone_name_to_idx: Dict[int, int] = {}          # uuid → idx (empty, no UUIDs)
        self._bone_name_to_idx_by_name: Dict[str, int] = {}  # name → idx
        self._objects_by_uuid: Dict[int, Any] = {}            # empty (no raw FBX tree)
        self._connections: List[tuple] = []                    # empty (no raw connections)

    def extract_skeleton(self) -> FBXSkeleton:
        """Extract skeleton from the parsed ufbx JSON."""
        if self._skeleton is None:
            self._skeleton = extract_skeleton(self._json_data)
            for bi, bone in enumerate(self._skeleton.bones):
                self._bone_name_to_idx_by_name[bone.name] = bi
        return self._skeleton

    def extract_mesh(self) -> FBXMeshData:
        """Extract mesh data from the parsed ufbx JSON."""
        if self._mesh_data is None:
            self._mesh_data = extract_mesh(self._json_data)
        return self._mesh_data

    def extract_skin(self) -> FBXSkinData:
        """Extract skinning data from the parsed ufbx JSON.

        Requires ``extract_skeleton()`` to be called first (will call it
        automatically if not already done).
        """
        if self._skeleton is None:
            self.extract_skeleton()
        return extract_skin(self._json_data, self._skeleton)

    def extract_animation(self):
        """Extract animation data from the FBX via ufbx.

        Calls ``extract_curves()`` internally.  Returns a 5-tuple matching the
        ``fbx_reader.FBXInterpreter.extract_animation()`` convention.
        """
        # Lazy: call extract_curves which re-parses JSON (cached internally)
        return extract_curves(self._fbx_path)

    # Backward-compatible stubs for fbx_to_bsa.py connection-based traversal

    def get_by_uuid(self, uid: int):
        """Stub — always returns ``None`` (no raw FBX object tree)."""
        return None

    def get_parents(self, uid: int) -> List[int]:
        """Stub — always returns empty list."""
        return []

    def get_children(self, uid: int) -> List[int]:
        """Stub — always returns empty list."""
        return []


# ── Convenience entry point ─────────────────────────────────────────────


def load_fbx(fbx_path: str) -> Tuple[FBXSkeleton, FBXMeshData, FBXSkinData]:
    """Load an FBX file and return all three data structures.

    One-shot convenience wrapper around ``UFBXInterpreter``::

        skeleton, mesh, skin = load_fbx("model.fbx")
    """
    interp = UFBXInterpreter(fbx_path)
    skeleton = interp.extract_skeleton()
    mesh = interp.extract_mesh()
    skin = interp.extract_skin()
    return skeleton, mesh, skin
