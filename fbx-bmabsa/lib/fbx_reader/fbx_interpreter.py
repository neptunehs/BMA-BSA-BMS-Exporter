"""
FBX Interpreter — converts parsed FBXElem tree into typed Python data classes.

Coordinates: FBX native Y-up throughout. No axis conversion.
Bind matrix: inv(world_bind) stored in D3D column-major format.

> **2026-08-03（08-03-restore-legacy-fbx-reader）读取端重写留痕**：
> 本模块对齐 ufbx 语义（ufbx-main/ufbx.c 算法），使纯 py 读取数据与
> ``ufbx_adapter``（fbx_to_json.exe）数值一致（力争字节一致）：
> - ``extract_skeleton``：世界 bind = Model 层级 **node_to_world 合成**
> （``T · Roff · Rp · Rpre · R · Rpost · Rp⁻¹ · Soff · Sp · S · Sp⁻¹``，
> 对齐 ``ufbx.c:22836-22905`` ``ufbxi_get_transform``）；BindPose 仅作 fallback
> 。
> - ``extract_mesh``：**per-face-corner 展开**（对齐 ``fbx_to_json.c:98-155``），
> UV V-flip ``1.0-v`` 保留。
> - ``extract_skin``：per-face-corner + cluster→bone 解析 + 权重归一 255
> （对齐 ``fbx_to_json.c:184-217``）。权重按 **float32 + %.9g** 圆整后归一，
> 以复刻 ufbx JSON 输出（``print_matrix`` 的 %.9g）经 ``ufbx_adapter``
# 归一产生的字节。
>
> **【2026-08-04 check 修正】``extract_animation``（legacy 线性兜底，fbx_tool.py 仍消费）
> 的 Euler→quat 公式 ``qz`` 项曾被重写误改为 ``sx * cy * cz``（08-03 重写时笔误），
> 已恢复为正确形式 ``sx * sy * cz``（与模块内 ``_euler_to_quat_xyz`` 及 git HEAD
> 原版一致）。BSA 管线不受影响（走 fbx_evaluate.py 的 ``_euler_to_quat_xyz``）。"""

from __future__ import annotations
import math
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from .fbx_parse import FBXElem, parse as fbx_parse
from . import data_types as dt
from .mathutils_lite import Matrix4, Vector3


# ── FBX element helper functions ─────────────────────────────────

def elem_find_first(elem: FBXElem, elem_id: bytes) -> Optional[FBXElem]:
    """Find first child element with given id."""
    for child in elem.elems:
        if child.id == elem_id:
            return child
    return None


def elem_find_all(elem: FBXElem, elem_id: bytes) -> List[FBXElem]:
    """Find all child elements with given id."""
    return [child for child in elem.elems if child.id == elem_id]


def elem_prop_first(elem: FBXElem) -> Any:
    """Return first property of element, or None."""
    return elem.props[0] if elem.props else None


def elem_uuid(elem: Optional[FBXElem]) -> Optional[int]:
    """Extract int64 UID from a node element (first property)."""
    if elem is not None and elem.props:
        return int(elem.props[0])
    return None


def elem_name_class(elem: Optional[FBXElem]) -> Tuple[str, str]:
    """Extract (name, class) from a node element (props 1 and 2).

 FBX stores name and class combined: props[1] = "name\\0\\x01class".
 After parsing, props[1] may be the tag (e.g. b'Model') and
 props[2] the subtype, or props[1] name + props[2] class separately.
 """
    if elem is None or len(elem.props) < 2:
        return ("", "")
    p1 = elem.props[1]
    p2 = elem.props[2] if len(elem.props) >= 3 else b''
    # Try splitting combined format first
    if isinstance(p1, bytes):
        raw = p1
        sep = b'\x00\x01'
        if sep in raw:
            parts = raw.split(sep, 1)
            return (parts[0].decode("utf-8", errors="replace"), parts[1].decode("utf-8", errors="replace"))
        # Try null byte separator
        if b'\x00' in raw:
            parts = raw.split(b'\x00', 1)
            name = parts[0].decode("utf-8", errors="replace").strip('\x00').strip()
            cls = parts[1].decode("utf-8", errors="replace").strip('\x00').strip() if parts[1:] else ""
            if cls:
                return (name, cls)
        # Single bytes string - decode as name
        name = raw.decode("utf-8", errors="replace").strip('\x00').strip()
        cls_raw = p2 if isinstance(p2, bytes) else str(p2).encode()
        cls = cls_raw.decode("utf-8", errors="replace").strip('\x00').strip() if cls_raw else ""
        return (name, cls)
    return (str(p1), str(p2))


# ── Data Classes ──────────────────────────────────────────────────

# §World Bind Source Selection（2026-09-25）：True = bind 取 Pose/BindPose（蒙皮时姿态，
# 与网格一致）；False = 旧行为（node_to_world 节点静态姿态）。供探针做**非循环**对照。
# ⚠ 2026-09-26：Pose 路线已被 `BIND_SOURCE`（TransformLink）取代，见下方常量与
# spec「2026-09-26 续」。本常量保留以免破坏既有探针脚本（置 False 时 BIND_SOURCE
# 强制回退 "node"）。
USE_BINDPOSE_FOR_BIND = False

# §World Bind Source Selection（2026-09-26 定准，
# 「2026-09-26 续」）：
# "node" → 旧行为：bind_matrix_world = node_to_world（默认）。
# "transformlink" → 一律用 Cluster.TransformLink（布局 = M^T，轴向数据驱动）。
# "auto" → 两种源一致（偏差在容差内）时保留 node（既有交付逐字节不变），
# 显著不一致（节点姿态 ≠ 蒙皮姿态，如 bowman）时整体切 TransformLink。
BIND_SOURCE = "auto"

# "auto" 判据：TransformLink（换向后）与 node_to_world 的整文件最大偏差低于此值即视为
# "同一套数据"（Maria dpos 1e-4 / drot 0.059°、Mutant 0/0 ⇒ 保留 node；bowman 26.8 / 47°）。
_TL_SAME_DPOS = 1e-2      # 世界单位（FBX 原始，非游戏单位）
_TL_SAME_DROT_DEG = 5.0   # 度


@dataclass
class FBXBone:
    name: str
    parent_idx: int
    bind_matrix: List[float]          # LOCAL (parent-relative) bind, 16 floats row-major, T at [12,13,14]
    bind_matrix_world: List[float]    # WORLD bind, 16 floats row-major, T at [3,7,11]
    head: Tuple[float, float, float]
    tail: Tuple[float, float, float]


@dataclass
class FBXSkeleton:
    bones: List[FBXBone] = field(default_factory=list)


@dataclass
class FBXMeshData:
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    normals: List[Tuple[float, float, float]] = field(default_factory=list)
    uvs: List[Tuple[float, float]] = field(default_factory=list)
    faces: List[Tuple[int, int, int]] = field(default_factory=list)  # triangle faces


@dataclass
class FBXSkinData:
    bone_indices: List[List[int]] = field(default_factory=list)   # per-vertex bone indices
    weights_dword: List[int] = field(default_factory=list)        # per-vertex packed DWORD
    # 2026-08-27 fragment/mat_id 分块保留: per-vertex mat_id (glb_to_bma
    # reads primitive→material index; fbx path leaves it empty).
    mat_ids: List[int] = field(default_factory=list)              # per-vertex mat_id


@dataclass
class FBXAnimFrame:
    data: Dict[str, Tuple[float, float, float, float, float, float, float]] = field(default_factory=dict)
    # bone_name → (qx, qy, qz, qw, tx, ty, tz)


@dataclass
class FBXAnimation:
    frames: List[FBXAnimFrame] = field(default_factory=list)
    bone_names: List[str] = field(default_factory=list)


# ── Transform composition helpers (ufbx.c:22695-22905 port) ───────

def _euler_to_quat_xyz(v: Tuple[float, float, float]) -> Tuple[float, float, float, float]:
    """Euler XYZ (degrees) → quaternion (x,y,z,w), matching ufbx_euler_to_quat.

 Evidence anchor: ufbx.c:31566-31583 (UFBX_ROTATION_ORDER_XYZ branch of
 ``ufbx_euler_to_quat``).
 """
    hx = math.radians(v[0]) * 0.5
    hy = math.radians(v[1]) * 0.5
    hz = math.radians(v[2]) * 0.5
    cx, sx = math.cos(hx), math.sin(hx)
    cy, sy = math.cos(hy), math.sin(hy)
    cz, sz = math.cos(hz), math.sin(hz)
    qx = -cx * sy * sz + cy * cz * sx
    qy = cx * cz * sy + cy * sx * sz
    qz = cx * cy * sz - cz * sx * sy
    qw = cx * cy * cz + sx * sy * sz
    return (qx, qy, qz, qw)


def _quat_mul(a: Tuple[float, float, float, float],
              b: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Hamilton product a·b. Evidence anchor: ufbx.c:22662-22670 (ufbxi_mul_quat)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _quat_rotate_vec3(q: Tuple[float, float, float, float],
                      v: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Rotate vector by quaternion. Evidence anchor: ufbx.c:31554-31564 (ufbx_quat_rotate_vec3)."""
    x, y, z = v
    qx, qy, qz, qw = q
    xy = qx * y - qy * x
    xz = qx * z - qz * x
    yz = qy * z - qz * y
    rx = 2.0 * (+qw * yz + qy * xy + qz * xz) + x
    ry = 2.0 * (-qx * xy - qw * xz + qz * yz) + y
    rz = 2.0 * (-qx * xz - qy * yz + qw * xy) + z
    return (rx, ry, rz)


def _is_zero_vec3(v: Tuple[float, float, float]) -> bool:
    return abs(v[0]) < 1e-12 and abs(v[1]) < 1e-12 and abs(v[2]) < 1e-12


def _mul_rotate(t: Dict[str, Any], v: Tuple[float, float, float]) -> None:
    """ufbxi_mul_rotate (ufbx.c:22695-22709): q = euler_to_quat(v, order);
 t.rotation = q·t.rotation; t.translation = q.rotate(t.translation) if non-zero."""
    if _is_zero_vec3(v):
        return
    q = _euler_to_quat_xyz(v)
    t['rotation'] = _quat_mul(q, t['rotation'])
    if not _is_zero_vec3(t['translation']):
        t['translation'] = _quat_rotate_vec3(q, t['translation'])


def _mul_inv_rotate(t: Dict[str, Any], v: Tuple[float, float, float]) -> None:
    """ufbxi_mul_inv_rotate (ufbx.c:22726-22741): q = euler_to_quat(v); q = -q;
 t.rotation = q·t.rotation; t.translation = q.rotate(t.translation) if non-zero."""
    if _is_zero_vec3(v):
        return
    q = _euler_to_quat_xyz(v)
    q = (-q[0], -q[1], -q[2], q[3])
    t['rotation'] = _quat_mul(q, t['rotation'])
    if not _is_zero_vec3(t['translation']):
        t['translation'] = _quat_rotate_vec3(q, t['translation'])


def _mul_scale(t: Dict[str, Any], v: Tuple[float, float, float]) -> None:
    """ufbxi_mul_scale (ufbx.c:22642-22650): component-wise scale of
 translation and scale."""
    t['translation'] = (t['translation'][0] * v[0], t['translation'][1] * v[1], t['translation'][2] * v[2])
    t['scale'] = (t['scale'][0] * v[0], t['scale'][1] * v[1], t['scale'][2] * v[2])


def _transform_to_16(t: Dict[str, Any]) -> List[float]:
    """Convert (translation, quat, scale) → 4×4 row-major 16 floats (T at [3,7,11]).

 Evidence anchor: ufbx.c:31828-31852 (ufbx_transform_to_matrix, 3×4 column-major);
 expanded to row-major with T at [3,7,11] per spec (ufbx_adapter._ufbx_to_16).
 """
    q = t['rotation']
    sx = 2.0 * t['scale'][0]
    sy = 2.0 * t['scale'][1]
    sz = 2.0 * t['scale'][2]
    xx, xy, xz, xw = q[0] * q[0], q[0] * q[1], q[0] * q[2], q[0] * q[3]
    yy, yz, yw = q[1] * q[1], q[1] * q[2], q[1] * q[3]
    zz, zw = q[2] * q[2], q[2] * q[3]
    m00 = sx * (-yy - zz + 0.5)
    m10 = sx * (+xy + zw)
    m20 = sx * (-yw + xz)
    m01 = sy * (-zw + xy)
    m11 = sy * (-xx - zz + 0.5)
    m21 = sy * (+xw + yz)
    m02 = sz * (+xz + yw)
    m12 = sz * (-xw + yz)
    m22 = sz * (-xx - yy + 0.5)
    return [
        m00, m01, m02, t['translation'][0],
        m10, m11, m12, t['translation'][1],
        m20, m21, m22, t['translation'][2],
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat4_mul_16(a: List[float], b: List[float]) -> List[float]:
    """Multiply two 4×4 row-major matrices (16 floats each, T at [3,7,11]).

 Double-precision — used for the LOCAL bind (parent-relative) computation,
 matching ``ufbx_adapter`` which computes local binds in Python double from
 the float32 world matrices (see extract_skeleton).
 """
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


def _mat4_inv_16(m: List[float]) -> List[float]:
    """Invert an affine 4×4 row-major matrix (T at [3,7,11]).

 Inverse of [R|T; 0|1] is [R^T | -R^T·T; 0|1] (matches ufbx_adapter._mat4_inv).
 """
    a00, a01, a02 = m[0], m[1], m[2]
    a10, a11, a12 = m[4], m[5], m[6]
    a20, a21, a22 = m[8], m[9], m[10]
    tx, ty, tz = m[3], m[7], m[11]
    det = (a00*a11*a22 + a01*a12*a20 + a02*a10*a21
           - a02*a11*a20 - a01*a10*a22 - a00*a12*a21)
    if abs(det) < 1e-12:
        return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    inv_det = 1.0 / det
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
    inv[3] = -(inv[0]*tx + inv[1]*ty + inv[2]*tz)
    inv[7] = -(inv[4]*tx + inv[5]*ty + inv[6]*tz)
    inv[11] = -(inv[8]*tx + inv[9]*ty + inv[10]*tz)
    inv[12] = inv[13] = inv[14] = 0.0
    inv[15] = 1.0
    return inv


def _uniform_scale_16(m16: List[float]) -> float:
    """Uniform scale factor of a 4×4 (row-major): mean column norm of the 3×3 block.

 Used by the 2026-09-26 node-scale normalization (Hunyuan/SkinTokens FBX carry
 a global ×100 in the Model/Armature nodes). 1.0 for unit-scale (Mixamo) files.
 """
    c0 = math.sqrt(m16[0] * m16[0] + m16[4] * m16[4] + m16[8] * m16[8])
    c1 = math.sqrt(m16[1] * m16[1] + m16[5] * m16[5] + m16[9] * m16[9])
    c2 = math.sqrt(m16[2] * m16[2] + m16[6] * m16[6] + m16[10] * m16[10])
    return (c0 + c1 + c2) / 3.0


def _scale_16(m16: List[float], s: float) -> List[float]:
    """Divide a 4×4 (row-major) rotation+translation by ``s`` (projective row kept)."""
    if s <= 1e-12:
        return list(m16)
    return [m16[i] / s for i in range(15)] + [1.0]


def _f32_round9(x: float) -> float:
    """Round a float to the value ufbx JSON round-trips to (float32 + %.9g).

 fbx_to_json.c prints ufbx_real values with ``%.9g`` (e.g. 0.7f → 0.699999988).
 ``ufbx_adapter`` then normalises skin weights from those 9-significant-digit
 values. Reproducing the float32→%.9g→float64 round-trip is required for
 byte-identical skin weight DWORDs (verified 2026-08-03: 4-weight vertices
 like (0.464300007, 0.392100006, 0.100000001, 0.0436000004) flip round
 boundaries otherwise).
 """
    return float(f'{struct.unpack("f", struct.pack("f", x))[0]:.9g}')


def _read_node_local_props(obj: FBXElem) -> Dict[str, Any]:
    """Read static transform properties from a Model node's Properties70.

 Returns a dict consumed by ``_get_transform_from_props``. Defaults follow
 ufbx: translation/rotation/pivots/offsets = 0, scaling = 1,
 RotationOrder = XYZ (0), RotationActive = 1,
 RotationSpaceForLimitOnly = 0.
 """
    def _find(name: bytes):
        p70 = elem_find_first(obj, b'Properties70')
        if p70 is None:
            return None
        for p in p70.elems:
            if p.id != b'P' or not p.props:
                continue
            pname = p.props[0]
            if isinstance(pname, bytes) and pname == name:
                return p.props
        return None

    def _vec(name: bytes, default):
        props = _find(name)
        if props is None or len(props) <= 6:
            return default
        return (float(props[4]), float(props[5]), float(props[6]))

    def _int(name: bytes, default):
        props = _find(name)
        if props is None or len(props) <= 4:
            return default
        return int(props[4])

    pre = _vec(b'PreRotation', (0.0, 0.0, 0.0))
    post = _vec(b'PostRotation', (0.0, 0.0, 0.0))
    rot = _vec(b'Lcl Rotation', (0.0, 0.0, 0.0))
    scale = _vec(b'Lcl Scaling', (1.0, 1.0, 1.0))
    trans = _vec(b'Lcl Translation', (0.0, 0.0, 0.0))
    rot_pivot = _vec(b'RotationPivot', (0.0, 0.0, 0.0))
    scale_pivot = _vec(b'ScalingPivot', (0.0, 0.0, 0.0))
    rot_offset = _vec(b'RotationOffset', (0.0, 0.0, 0.0))
    scale_offset = _vec(b'ScalingOffset', (0.0, 0.0, 0.0))
    order = _int(b'RotationOrder', 0)
    rot_active = _int(b'RotationActive', 1) != 0
    rot_limit_only = _int(b'RotationSpaceForLimitOnly', 0) != 0
    return {
        'pre': pre, 'post': post, 'rot': rot, 'scale': scale, 'trans': trans,
        'rot_pivot': rot_pivot, 'scale_pivot': scale_pivot,
        'rot_offset': rot_offset, 'scale_offset': scale_offset,
        'order': order, 'use_rotation_space': rot_active and not rot_limit_only,
    }


def _get_transform_from_props(p: Dict[str, Any]) -> Dict[str, Any]:
    """Port of ufbxi_get_transform (ufbx.c:22836-22905).

 Composition order (row-vector):
 T · Roff · Rp · Rpre · R · Rpost · Rp⁻¹ · Soff · Sp · S · Sp⁻¹
 where use_rotation_space gates Rpre/R/Rpost (ufbx.c:22873-22879).
 Mixamo sets RotationActive=1 and no RotationSpaceForLimitOnly, so
 use_rotation_space is true and PreRotation is applied after Lcl Rotation.
 """
    t = {'translation': (0.0, 0.0, 0.0), 'rotation': (0.0, 0.0, 0.0, 1.0), 'scale': (1.0, 1.0, 1.0)}
    scale_pivot = p['scale_pivot']
    rot_pivot = p['rot_pivot']
    scale_offset = p['scale_offset']
    rot_offset = p['rot_offset']
    trans = p['trans']
    scale = p['scale']
    pre = p['pre']
    post = p['post']
    rot = p['rot']

    def _sub(v):
        t['translation'] = (t['translation'][0] - v[0], t['translation'][1] - v[1], t['translation'][2] - v[2])

    def _add(v):
        t['translation'] = (t['translation'][0] + v[0], t['translation'][1] + v[1], t['translation'][2] + v[2])

    _sub(scale_pivot)
    _mul_scale(t, scale)
    _add(scale_pivot)
    _add(scale_offset)
    _sub(rot_pivot)
    if p['use_rotation_space']:
        _mul_inv_rotate(t, post)
        _mul_rotate(t, rot)
        _mul_rotate(t, pre)
    else:
        _mul_rotate(t, rot)
    _add(rot_pivot)
    _add(rot_offset)
    _add(trans)
    return t


def _bone_name_of(obj: FBXElem) -> str:
    """Extract the pure bone name from a Model node's props[1]."""
    name_raw = obj.props[1] if len(obj.props) >= 2 else b''
    name = name_raw.decode('utf-8', errors='replace').strip('\x00').strip() if isinstance(name_raw, bytes) else str(name_raw)
    sep_idx = name.find('\x00\x01')
    if sep_idx >= 0:
        name = name[:sep_idx]
    elif '\x00' in name:
        name = name.split('\x00')[0]
    return name


# ── FBXInterpreter ────────────────────────────────────────────────

class FBXInterpreter:
    """Interprets a parsed FBXElem tree into typed data classes."""

    def __init__(self, root: FBXElem, fbx_version: int):
        self._root = root
        self._fbx_version = fbx_version
        self._objects: Dict[int, FBXElem] = {}       # uid → FBXElem
        self._objects_by_uuid = self._objects        # alias for external code
        self._connections: List[Tuple[str, int, int, str]] = []  # (type, src, dst, prop)

        # Populate objects and connections
        objects_elem = elem_find_first(root, b'Objects')
        if objects_elem:
            for obj in objects_elem.elems:
                if obj.props and isinstance(obj.props[0], (int, np.integer)):
                    uid = int(obj.props[0])
                    self._objects[uid] = obj

        conns_elem = elem_find_first(root, b'Connections')
        if conns_elem:
            for c in conns_elem.elems:
                if len(c.props) >= 3:
                    p0 = elem_prop_first(c)
                    ctype = "OO" if (isinstance(p0, str) and p0 == "OO") or (isinstance(p0, bytes) and p0 == b"OO") else "OP"
                    src = int(c.props[1]) if isinstance(c.props[1], (int, np.integer)) else 0
                    dst = int(c.props[2]) if isinstance(c.props[2], (int, np.integer)) else 0
                    prop = c.props[3] if len(c.props) >= 4 else ""
                    self._connections.append((ctype, src, dst, prop))

    # ── Skeleton Extraction ──────────────────────────────────────

    def _collect_bone_models(self) -> Tuple[List[int], Dict[int, str], Dict[int, int]]:
        """Find bone Model uids, names, and parent relationships.

 Bones = Model nodes whose subtype is ``LimbNode`` (Mixamo FBX has both
 Model and NodeAttribute with LimbNode class; only Model nodes are bones).
 Parent = the OO-connected Model parent (FBX OO: src=child, dst=parent).
 """
        bone_uuids: List[int] = []
        bone_names: Dict[int, str] = {}
        for uid, obj in self._objects.items():
            if obj.id != b'Model':
                continue
            if len(obj.props) >= 3:
                p2 = obj.props[2]
                if isinstance(p2, bytes):
                    cls = p2.decode("utf-8", errors="replace").strip('\x00').strip()
                    if cls == "LimbNode":
                        bone_uuids.append(uid)
                        bone_names[uid] = _bone_name_of(obj)
        bone_parents: Dict[int, int] = {}
        for ctype, src, dst, prop in self._connections:
            if ctype == "OO" and src in bone_names and dst in bone_names:
                bone_parents[src] = dst  # src is child of dst
        return bone_uuids, bone_names, bone_parents

    @staticmethod
    def _order_bones_dfs(bone_uuids: List[int], bone_parents: Dict[int, int]) -> List[int]:
        """Depth-first ordering matching ufbx_adapter.extract_skeleton.

 Roots (no bone parent) in object order; children in object order.
 This matches the DFS used by ufbx_adapter (which reads the ufbx
 breadth-first node array) for Mixamo files.
 """
        bone_set = set(bone_uuids)
        children_of: Dict[int, List[int]] = {}
        root_nodes: List[int] = []
        for uid in bone_uuids:
            p = bone_parents.get(uid)
            if p is not None and p in bone_set:
                children_of.setdefault(p, []).append(uid)
            else:
                root_nodes.append(uid)
        ordered: List[int] = []
        visited: set = set()

        def _dfs(uid: int) -> None:
            if uid in visited:
                return
            visited.add(uid)
            ordered.append(uid)
            for ch in children_of.get(uid, []):
                _dfs(ch)

        for r in root_nodes:
            _dfs(r)
        for uid in bone_uuids:
            if uid not in visited:
                ordered.append(uid)
        return ordered

    def _bindpose_world_fallback(self) -> Dict[int, List[float]]:
        """Parse BindPose world matrices (FALLBACK ONLY for node_to_world).

 spec "World Bind Source Selection" : node_to_world
 is the authoritative skinning source; bind_poses may disagree per skin
 cluster (Maria.fbx body skinCluster1 == node_to_world, sword skinCluster2
 diverges on 21/65 bones). Used only when a Model node has no usable
 transform properties.
 """
        world_bind: Dict[int, Matrix4] = {}
        for uid, obj in self._objects.items():
            if obj.id != b'Pose':
                continue
            p2 = obj.props[2] if len(obj.props) >= 3 and isinstance(obj.props[2], bytes) else b''
            if p2 != b'BindPose':
                continue
            for pose_node in obj.elems:
                node_id = elem_uuid(elem_find_first(pose_node, b'Node'))
                matrix_elem = elem_find_first(pose_node, b'Matrix')
                if node_id is not None and matrix_elem and matrix_elem.props:
                    flat = list(matrix_elem.props[0])
                    world_bind[node_id] = Matrix4.from_list(flat)
        out: Dict[int, List[float]] = {}
        for uid, m in world_bind.items():
            out[uid] = m.to_list()
        return out

    def _cluster_bind_worlds(self) -> Dict[int, List[float]]:
        """§World Bind Source Selection（2026-09-25）：`Cluster.TransformLink`。

 FBX SDK 定义 ``globalBindposeInverseMatrix = inv(TransformLink) * Transform``，
 其中 ``TransformLink`` = **蒙皮时** link 节点的全局矩阵、``Transform`` = geometry
 节点的全局矩阵。二者都在 **FBX 场景坐标系**（与 Model 节点、网格顶点同一套），
 故天然与网格一致 —— **绕开 `Pose` 的 UpAxis/主序问题**（2026-09-25 实测：Pose 按
 声明的 y-up 存而网格是 z-up，换算后位置对、旋转差 ~179°）。

 多簇文件（Maria body+sword）：**先到先得 + 只补缺**（`setdefault`），不做 last-wins；
 来源与簇数写进调用方日志。
 """
        out: Dict[int, List[float]] = {}
        for uid, obj in self._objects.items():
            if not (len(obj.props) >= 3 and obj.props[2] == b'Cluster'):
                continue
            tl = elem_find_first(obj, b'TransformLink')
            if tl is None or not tl.props:
                continue
            flat = list(tl.props[0])
            if len(flat) < 16:
                continue
            for ctype, src, dst, prop in self._connections:
                if ctype != "OO":
                    continue
                for cand, other in ((dst, src), (src, dst)):
                    if cand != uid:
                        continue
                    o = self._objects.get(other)
                    if o is not None and o.id == b'Model':
                        out.setdefault(other, flat)
        return out

    @staticmethod
    def _tl_flat_to_world(flat, conv: bool) -> List[float]:
        """`Cluster.TransformLink` 16 float → 世界矩阵（node_to_world 约定）。

 spec「2026-09-26 续」：原始 16 float 是**行向量**约定（basis 在行、平移在末行）
 且按文件**实际轴**存。读法：``N0 = reshape(4,4).T``（列向量、同一轴）；
 需 y-up→z-up 归一（``conv=True``）时**左乘** ``Pc``（行向量等价写法
 ``M @ inv(Pc)`` 后再转置）。旧写法 ``Pc @ M^T @ inv(Pc)``（共轭）多乘一次
 ``inv(Pc)``，恰产生 90° 误差（已留痕）。
 """
        M = np.array(flat, dtype=np.float64).reshape(4, 4).T
        if conv:
            PC = np.array([[1.0, 0.0, 0.0, 0.0],
                           [0.0, 0.0, -1.0, 0.0],
                           [0.0, 1.0, 0.0, 0.0],
                           [0.0, 0.0, 0.0, 1.0]], dtype=np.float64)
            M = PC @ M
        return M.ravel().tolist()

    @staticmethod
    def _world_pos_dist(a: List[float], b: List[float]) -> float:
        return math.sqrt((a[3] - b[3]) ** 2 + (a[7] - b[7]) ** 2 + (a[11] - b[11]) ** 2)

    @staticmethod
    def _world_rot_deg(a: List[float], b: List[float]) -> float:
        ra = np.array(a, dtype=np.float64).reshape(4, 4)[:3, :3]
        rb = np.array(b, dtype=np.float64).reshape(4, 4)[:3, :3]
        c = (np.trace(ra.T @ rb) - 1.0) / 2.0
        return math.degrees(math.acos(max(-1.0, min(1.0, float(c)))))

    def _resolve_transformlink_worlds(self, world_mats: Dict[int, List[float]],
                                      ordered_uuids: List[int],
                                      bone_parents: Dict[int, int]) -> None:
        """按 ``BIND_SOURCE`` 用 Cluster.TransformLink 覆写世界 bind（原地）。

 契约见 spec「2026-09-26 续」(1)-(5)。仅覆盖**取到 TransformLink 的骨**；
 轴向归一（恒等 vs y-up→z-up）用"与 node_to_world 骨位置总距离最小"数据驱动选择。

 **2026-09-26 续 2（`*_end` 一致性）**：没有 Cluster 的叶标记骨（bowman 的
 `Head_end`/`LeftHand_end`/`RightHand_end`/`LeftToeBase_end`/`RightToeBase_end`）
 不保留 node（T-pose）世界，而是**由已覆写的父骨 TL 世界 @ 该骨 node 局部**派生
 （`world = TL_parent_world @ node_local`）⇒ 标记骨落在父骨 A-pose 的尖端，与父骨
 同帧自洽（局部偏移在 A/T 两姿态下骨长一致，故 tip 正确）。父骨未覆写的骨保持 node。
 """
        src = BIND_SOURCE
        if src == "node":
            return
        tl = self._cluster_bind_worlds()
        if not tl:
            print("[info] BIND_SOURCE=transformlink: no Cluster.TransformLink found")
            return

        def _cand(flat, conv):
            return self._tl_flat_to_world(flat, conv)

        def _total(conv):
            tot = 0.0
            for uid, flat in tl.items():
                if uid in world_mats:
                    tot += self._world_pos_dist(_cand(flat, conv), world_mats[uid])
            return tot

        d_id, d_cv = _total(False), _total(True)
        use_conv = d_cv < d_id
        maxd = maxr = 0.0
        for uid, flat in tl.items():
            if uid not in world_mats:
                continue
            N = _cand(flat, use_conv)
            maxd = max(maxd, self._world_pos_dist(N, world_mats[uid]))
            maxr = max(maxr, self._world_rot_deg(N, world_mats[uid]))

        axis = "y-up->z-up" if use_conv else "identity"
        if src == "auto" and maxd < _TL_SAME_DPOS and maxr < _TL_SAME_DROT_DEG:
            print(f"[info] BIND_SOURCE=auto: TransformLink == node_to_world "
                  f"(maxdpos={maxd:.4f}, maxdrot={maxr:.3f}deg, axis={axis}); keep node")
            return

        # Snapshot node worlds + node locals (before overriding) for the derive pass.
        node_worlds = {uid: list(world_mats[uid]) for uid in ordered_uuids}
        node_local: Dict[int, List[float]] = {}
        for uid in ordered_uuids:
            p = bone_parents.get(uid)
            if p is not None and p in node_worlds:
                node_local[uid] = _mat4_mul_16(_mat4_inv_16(node_worlds[p]), node_worlds[uid])
            else:
                node_local[uid] = list(node_worlds[uid])

        overridden: set = set()
        n = 0
        for uid in ordered_uuids:
            if uid in tl:
                world_mats[uid] = _cand(tl[uid], use_conv)
                overridden.add(uid)
                n += 1
        # Derive non-TransformLink descendants of overridden bones from the parent
        # TL world @ node local, so marker/`*_end` bones stay in the parent's frame.
        derived = 0
        for uid in ordered_uuids:
            if uid in overridden:
                continue
            p = bone_parents.get(uid)
            if p is not None and p in overridden:
                world_mats[uid] = _mat4_mul_16(world_mats[p], node_local[uid])
                overridden.add(uid)
                derived += 1
        print(f"[info] bind_matrix_world <- TransformLink: {n}/{len(ordered_uuids)} bone(s)"
              f"{f' + {derived} derived' if derived else ''}; "
              f"axis conversion={axis} (dist id={d_id:.3f} conv={d_cv:.3f}; "
              f"dev vs node maxdpos={maxd:.4f} maxdrot={maxr:.3f}deg)")

    def extract_skeleton(self) -> FBXSkeleton:
        """Build skeleton from FBX objects + connections.

 World bind (``bind_matrix_world``) = **node_to_world** — the Model
 hierarchy's static world transform computed from Properties70
 (``T · Roff · Rp · Rpre · R · Rpost · Rp⁻¹ · Soff · Sp · S · Sp⁻¹``,
 port of ufbxi_get_transform ufbx.c:22836-22905). This is the
 authoritative skinning source (ufbx.h:2031-2037) and matches the
 hierarchy BSA animation is evaluated from. BindPose is fallback only.

 Bones are ordered parents-before-children via DFS (matching
 ``ufbx_adapter.extract_skeleton``).

 ``bind_matrix_world``: 16 floats row-major, T at [3,7,11] (Matrix4._m).
 ``bind_matrix``: local parent-relative, 16 floats row-major,
 T at [12,13,14] (bma_writer convention).
 """
        bone_uuids, bone_names, bone_parents = self._collect_bone_models()
        if not bone_uuids:
            return FBXSkeleton()

        ordered_uuids = self._order_bones_dfs(bone_uuids, bone_parents)

        bindpose_fallback = self._bindpose_world_fallback()

        # node_to_world: world = parent_world × local (row-major, T at [3,7,11])
        local_props: Dict[int, Dict[str, Any]] = {}
        for uid in ordered_uuids:
            local_props[uid] = _read_node_local_props(self._objects[uid])

        world_mats: Dict[int, List[float]] = {}
        for uid in ordered_uuids:
            p = local_props[uid]
            t = _get_transform_from_props(p)
            local_16 = _transform_to_16(t)
            parent_uid = bone_parents.get(uid)
            if parent_uid is not None and parent_uid in world_mats:
                world_16 = _mat4_mul_16(world_mats[parent_uid], local_16)
            else:
                world_16 = local_16
            # Fallback: some exporters store bone world matrices only in the
            # BindPose (no usable Model transform). BindPose is NOT authoritative
            # (multi-cluster files may disagree) — used only when the Model node
            # has no Properties70.
            has_props = elem_find_first(self._objects[uid], b'Properties70') is not None
            if not has_props and uid in bindpose_fallback:
                world_16 = bindpose_fallback[uid][:]
            world_mats[uid] = world_16

        # ── §World Bind Source Selection（2026-09-25 修正）──────────────── # 网格是按 **BindPose**（蒙皮时姿态）蒙皮的；`node_to_world` 只是节点的静态/当前
        # 姿态。两者在"节点 T-pose + 网格 A-pose"的文件里不同（bowman 实测：节点臂 88.9°
        # =水平，网格臂 51.7°=下垂 ⇒ bind 取节点会让手骨离网格 0.35）。故 bind 优先取
        # BindPose。但 Pose 矩阵按文件**声明的 UpAxis** 存（本例 y-up），而 Model/网格
        # 实际是 z-up ⇒ 需一次轴向换算；用"使 BindPose 与 node_to_world 的骨位置总距离
        # 最小"数据驱动地选（两姿态本就接近，故判据可靠），并把选择写进日志。
        if bindpose_fallback and USE_BINDPOSE_FOR_BIND:
            _PC = [1.0, 0.0, 0.0, 0.0,
                   0.0, 0.0, -1.0, 0.0,      # p_zup = PC @ p_yup (x, -z, y)
                   0.0, 1.0, 0.0, 0.0,
                   0.0, 0.0, 0.0, 1.0]
            _PC_INV = _mat4_inv_16(_PC)

            def _conv(m16, use_conv):
                if not use_conv:
                    return list(m16)
                return _mat4_mul_16(_mat4_mul_16(_PC, list(m16)), _PC_INV)

            def _total_dist(use_conv):
                tot = 0.0
                for _u, _m in bindpose_fallback.items():
                    if _u not in world_mats:
                        continue
                    _a = _conv(_m, use_conv)
                    _b = world_mats[_u]
                    tot += ((_a[3] - _b[3]) ** 2 + (_a[7] - _b[7]) ** 2
                            + (_a[11] - _b[11]) ** 2) ** 0.5
                return tot

            _d_id, _d_cv = _total_dist(False), _total_dist(True)
            _use = _d_cv < _d_id
            _n = 0
            for uid in ordered_uuids:
                if uid in bindpose_fallback:
                    world_mats[uid] = _conv(bindpose_fallback[uid], _use)
                    _n += 1
            print(f"[info] bind_matrix_world <- BindPose: {_n}/{len(ordered_uuids)} bone(s); "
                  f"axis conversion={'y-up->z-up' if _use else 'identity'} "
                  f"(dist id={_d_id:.3f} conv={_d_cv:.3f})")

        # §2026-09-26：TransformLink 作为世界 bind（修正"节点姿态≠蒙皮姿态"）。
        # 默认 BIND_SOURCE="node" 时本调用直接返回（旧行为不变）。
        self._resolve_transformlink_worlds(world_mats, ordered_uuids, bone_parents)

        # §2026-09-26 节点缩放归一（Hunyuan/SkinTokens 触发）：骨世界矩阵的旋转块带全局
        # 均匀缩放（绿马 ×100，Mixamo ×1）⇒ 除以全局尺度，使骨帧**单位化**（引擎
        # bind=inv(world) 才成立）。尺度 = 各骨世界旋转块平均列范数的中位数；≈1 时不动。
        _scales = sorted(_uniform_scale_16(world_mats[u]) for u in ordered_uuids)
        _gscale = _scales[len(_scales) // 2] if _scales else 1.0
        if _gscale > 1e-9 and abs(_gscale - 1.0) > 1e-3:
            for uid in ordered_uuids:
                world_mats[uid] = _scale_16(world_mats[uid], _gscale)
            print(f"[info] node global scale normalized: /{_gscale:.6f} "
                  f"({len(ordered_uuids)} bone(s))")

        # Build bone list
        name_to_idx: Dict[int, int] = {}
        bones_list: List[FBXBone] = []
        for uid in ordered_uuids:
            bname = bone_names.get(uid, f"bone_{uid}")
            parent_idx = -1
            parent_uid = bone_parents.get(uid)
            if parent_uid is not None and parent_uid in name_to_idx:
                parent_idx = name_to_idx[parent_uid]

            world_16 = world_mats[uid]

            # Local bind (parent-relative): local = inv(parent_world) × child_world
            if parent_idx >= 0 and ordered_uuids[parent_idx] in world_mats:
                local_bind = _mat4_mul_16(_mat4_inv_16(world_mats[ordered_uuids[parent_idx]]), world_16)
            else:
                local_bind = world_16[:]
            # Move T from [3,7,11] to [12,13,14] (bma_writer convention)
            local_bind = [
                local_bind[0], local_bind[1], local_bind[2], 0.0,
                local_bind[4], local_bind[5], local_bind[6], 0.0,
                local_bind[8], local_bind[9], local_bind[10], 0.0,
                local_bind[3], local_bind[7], local_bind[11], 1.0,
            ]

            # head/tail from world bind (T at [3,7,11], bone Z-axis = column 2)
            tx, ty, tz = world_16[3], world_16[7], world_16[11]
            az_x, az_y, az_z = world_16[2], world_16[6], world_16[10]
            bone_len = math.sqrt(az_x * az_x + az_y * az_y + az_z * az_z)
            if bone_len < 0.001:
                bone_len = 5.0
            head = (float(tx), float(ty), float(tz))
            tail = (float(tx + az_x * bone_len), float(ty + az_y * bone_len), float(tz + az_z * bone_len))

            bone = FBXBone(
                name=bname,
                parent_idx=parent_idx,
                bind_matrix=local_bind,
                bind_matrix_world=world_16,
                head=head,
                tail=tail,
            )
            name_to_idx[uid] = len(bones_list)
            bones_list.append(bone)

        # Build uuid→index map. Some FBX files use NodeAttribute UUIDs in
        # cluster→bone connections instead of Model UUIDs.
        self._bone_name_to_idx: Dict[int, int] = dict(name_to_idx)  # Model uid→idx
        for uid, obj in self._objects.items():
            if obj.id == b'NodeAttribute':
                p2 = obj.props[2] if len(obj.props) >= 3 and isinstance(obj.props[2], bytes) else b''
                if p2 == b'LimbNode':
                    for ctype2, src2, dst2, prop2 in self._connections:
                        if ctype2 == "OO" and src2 == uid and dst2 in name_to_idx:
                            self._bone_name_to_idx[uid] = name_to_idx[dst2]
                            break
                        elif ctype2 == "OO" and dst2 == uid and src2 in name_to_idx:
                            self._bone_name_to_idx[uid] = name_to_idx[src2]
                            break

        self._bone_name_to_idx_by_name: Dict[str, int] = {}   # name→idx
        for bi, b in enumerate(bones_list):
            self._bone_name_to_idx_by_name[b.name] = bi
        self._objects_by_uuid = self._objects  # alias for external code
        self._skeleton = FBXSkeleton(bones=bones_list)
        return self._skeleton

    # ── Mesh Extraction ──────────────────────────────────────────

    def _geometry_material_map(self) -> Dict[int, int]:
        """Map each Geometry uid to a *dense* material index (0..N-1).

 The FBX keeps the chain in ``Connections``, not on the geometry:

 OO Geometry:X -> Model:Y (which mesh object)
 OO Material:M -> Model:Y (which material the object uses)
 OP Texture:T -> Material:M prop = DiffuseColor / SpecularFactor

 and the geometry itself carries a ``LayerElementMaterial`` telling which
 slot of the Model's material list each polygon uses. For Blender's
 one-material-per-object export every geometry is
 ``MappingInformationType=AllSame`` with ``Materials=[0]``, i.e. the
 single material of its own Model.

 Dense indices are handed out in first-encounter order over
 ``self._objects`` (the same iteration ``extract_mesh`` uses), so the ids
 are stable and match the vertex order that ``extract_mesh`` emits.

 Cached in ``self._geom_mat_map`` — the connection scan is O(connections).
 """
        cached = getattr(self, '_geom_mat_map', None)
        if cached is not None:
            return cached

        # Model -> its connected Material uids, in connection order.
        model_materials: Dict[int, List[int]] = {}
        for ctype, src, dst, _prop in self._connections:
            if ctype == "OO" and dst in self._objects:
                if self._objects[dst].id == b'Model' and self._objects.get(src) is not None \
                        and self._objects[src].id == b'Material':
                    model_materials.setdefault(dst, []).append(src)

        # Geometry -> owning Model uid.
        geom_to_model: Dict[int, int] = {}
        for ctype, src, dst, _prop in self._connections:
            if ctype == "OO" and dst in self._objects:
                if self._objects[dst].id == b'Model' and self._objects.get(src) is not None \
                        and self._objects[src].id == b'Geometry':
                    geom_to_model[src] = dst

        # Material uid -> dense index, assigned in Model/Geometry encounter order.
        dense: Dict[int, int] = {}
        result: Dict[int, int] = {}
        for uid, geom_elem in self._objects.items():
            if geom_elem.id != b'Geometry':
                continue
            model_uid = geom_to_model.get(uid)
            if model_uid is None:
                mat_uid = None
            else:
                mats = model_materials.get(model_uid, [])
                # Which slot of that list this geometry uses.
                lay = elem_find_first(geom_elem, b'LayerElementMaterial')
                slot = 0
                if lay is not None:
                    direct = elem_find_first(lay, b'Materials')
                    if direct is not None and direct.props and len(direct.props[0]):
                        slot = int(direct.props[0][0])
                mat_uid = mats[slot] if 0 <= slot < len(mats) else (mats[0] if mats else None)
            if mat_uid is None:
                # No material at all → keep it out of the map; the caller uses 0.
                continue
            if mat_uid not in dense:
                dense[mat_uid] = len(dense)
            result[uid] = dense[mat_uid]

        # Dense index -> material uid, so callers that walk the raw FBX tree
        # (texture extraction lives there, not in the reader) see the SAME
        # ordering the reader assigned. Without this the two sides could disagree
        # about which texture belongs to which mat_id.
        self._mat_uids_by_dense = [u for u, _ in sorted(dense.items(), key=lambda kv: kv[1])]
        self._geom_mat_map = result
        return result

    def extract_mesh(self) -> FBXMeshData:
        """Extract geometry from ALL FBX meshes (merged, per-face-corner).

 **per-face-corner expansion** (port of fbx_to_json.c:98-155):
 - positions/normals/uvs are expanded to one entry per face corner
 (``num_indices`` total), matching ufbx's flat face-corner buffers.
 - faces are sequential triangle indices (0,1,2,...) via fan
 triangulation ``(base, base+k, base+k+1)``, offset per merged mesh.
 - UV V is flipped (``v = 1.0 - v``) — reader-level flip ONLY; downstream
 ``build_obj_data`` must NOT flip again.

 Stores ``_mesh_geom_info`` (per-geometry uid/vert_count/corners) for
 ``extract_skin`` per-face-corner alignment.
 """
        mesh_data = FBXMeshData()
        geom_info: List[Dict[str, Any]] = []
        # 2026-10-11 per-face-corner mat_id. Populated here (not in extract_skin)
        # so the alignment with positions/normals/uvs is guaranteed by
        # construction — every geometry appends exactly len(corner_vertices)
        # entries, in the same order extract_skin iterates _mesh_geom_info.
        mesh_mat_ids: List[int] = []
        mat_map = self._geometry_material_map()

        for uid, geom_elem in self._objects.items():
            if geom_elem.id != b'Geometry':
                continue

            verts_elem = elem_find_first(geom_elem, b'Vertices')
            verts: List[Tuple[float, float, float]] = []
            if verts_elem and verts_elem.props:
                flat = verts_elem.props[0]
                # _f32_round9: ufbx stores vertex positions as ufbx_real (float32)
                # and prints them with %.9g (fbx_to_json.c:113); replicating the
                # round-trip keeps weld_mesh dedup identical to the ufbx path.
                verts = [(_f32_round9(float(flat[i])), _f32_round9(float(flat[i + 1])),
                          _f32_round9(float(flat[i + 2])))
                         for i in range(0, len(flat), 3)]

            # Face corners: PolygonVertexIndex with negative sentinel
            corner_vertices: List[int] = []
            face_ranges: List[Tuple[int, int]] = []
            poly_elem = elem_find_first(geom_elem, b'PolygonVertexIndex')
            if poly_elem and poly_elem.props:
                raw = [int(x) for x in poly_elem.props[0]]
                poly_start = 0
                for idx in raw:
                    if idx < 0:
                        corner_vertices.append((-idx) - 1)
                        face_ranges.append((poly_start, len(corner_vertices) - poly_start))
                        poly_start = len(corner_vertices)
                    else:
                        corner_vertices.append(idx)

            corner_offset = len(mesh_data.positions)
            for vi in corner_vertices:
                if vi < len(verts):
                    mesh_data.positions.append(verts[vi])
                else:
                    mesh_data.positions.append((0.0, 0.0, 0.0))

            # Material per corner. MappingInformationType selects how the
            # LayerElementMaterial direct array is indexed:
            # AllSame -> slot = Materials[0] (our Blender export)
            # ByPolygon -> slot = Materials[MaterialsIndex[polygon]]
            # ByVertex -> slot = Materials[MaterialsIndex[vertex]]
            mid = mat_map.get(uid)
            if mid is not None:
                lay = elem_find_first(geom_elem, b'LayerElementMaterial')
                mapping = elem_prop_first(elem_find_first(lay, b'MappingInformationType')) \
                    if lay is not None else None
                slots: List[int] = []
                if mapping in (b'ByPolygon', b'ByPolygonVertex'):
                    direct = elem_find_first(lay, b'Materials')
                    idx = elem_find_first(lay, b'MaterialsIndex')
                    dvals = [int(x) for x in direct.props[0]] if (direct and direct.props) else []
                    ivals = [int(x) for x in idx.props[0]] if (idx and idx.props) else []
                    n_poly = len(face_ranges)
                    per_poly = [(dvals[ivals[p]] if (p < len(ivals) and ivals[p] < len(dvals))
                                else (dvals[p] if p < len(dvals) else 0))
                               for p in range(n_poly)]
                    for (start, num) in face_ranges:
                        slots.extend([per_poly[len(slots) and 0 or 0] if False else 0]
                                     * 0)  # placeholder, filled below
                    # expand polygon -> corners
                    slots = []
                    pi = 0
                    for (start, num) in face_ranges:
                        s = per_poly[pi] if pi < len(per_poly) else 0
                        slots.extend([s] * num)
                        pi += 1
                    if len(slots) < len(corner_vertices):
                        slots.extend([slots[-1] if slots else 0]
                                     * (len(corner_vertices) - len(slots)))
                elif mapping in (b'ByVertex', b'ByVertice'):
                    direct = elem_find_first(lay, b'Materials')
                    idx = elem_find_first(lay, b'MaterialsIndex')
                    dvals = [int(x) for x in direct.props[0]] if (direct and direct.props) else []
                    ivals = [int(x) for x in idx.props[0]] if (idx and idx.props) else []
                    for vi in corner_vertices:
                        k = ivals[vi] if (vi < len(ivals) and ivals[vi] < len(dvals)) \
                            else (vi if vi < len(dvals) else 0)
                        slots.append(dvals[k] if 0 <= k < len(dvals) else 0)
                else:
                    direct = elem_find_first(lay, b'Materials')
                    slot = int(direct.props[0][0]) if (direct and direct.props and len(direct.props[0])) else 0
                    slots = [slot] * len(corner_vertices)
                # slots is a *material slot* number, but mat_map already returned
                # the dense id for this geometry; only the slot decides whether a
                # geometry is multi-material, which our export never is. Keep the
                # dense id, and only use slots to detect a genuinely mixed geometry.
                if any(s != slots[0] for s in slots):
                    # Mixed within one geometry is not produced by the pipeline;
                    # record it loudly rather than silently collapsing.
                    print(f"[fbx] WARNING: geometry uid={uid} mixes material slots "
                          f"{sorted(set(slots))}; collapsing to dense id {mid}")
                mesh_mat_ids.extend([mid] * len(corner_vertices))

            self._extract_layer_per_corner(geom_elem, b'LayerElementNormal', mesh_data, 'normals', corner_vertices)
            self._extract_layer_per_corner(geom_elem, b'LayerElementUV', mesh_data, 'uvs', corner_vertices)

            for (start, num) in face_ranges:
                for k in range(1, num - 1):
                    mesh_data.faces.append((corner_offset + start, corner_offset + start + k, corner_offset + start + k + 1))

            geom_info.append({'uid': uid, 'vert_count': len(verts), 'corners': corner_vertices})

        self._mesh_geom_info = geom_info
        self._mesh_mat_ids = mesh_mat_ids
        self._mesh_data = mesh_data
        return mesh_data

    def _extract_layer_per_corner(self, geom_elem, elem_id, mesh_data, attr, corners):
        """Extract one attribute layer expanded per-face-corner.

 Handles MappingInformationType (ByPolygonVertex / ByVertex / AllSame)
 and ReferenceInformationType (IndexToDirect / Direct), producing one
 value per face corner (matching ufbx ``vertex_normal.indices[fi]`` /
 ``vertex_uv.indices[fi]`` expansion). UV V-flip ``1.0 - v`` applied.
 """
        layer = elem_find_first(geom_elem, elem_id)
        if layer is None:
            return

        mapping = elem_prop_first(elem_find_first(layer, b'MappingInformationType'))
        ref = elem_prop_first(elem_find_first(layer, b'ReferenceInformationType'))
        direct_names = [b'Normals', b'Direct'] if attr == 'normals' else [b'UV', b'Direct']
        index_names = [b'NormalsIndex', b'Indexes'] if attr == 'normals' else [b'UVIndex', b'Indexes']
        direct_elem = None
        for dn in direct_names:
            direct_elem = elem_find_first(layer, dn)
            if direct_elem is not None:
                break
        index_elem = None
        if ref == b'IndexToDirect':
            for inn in index_names:
                index_elem = elem_find_first(layer, inn)
                if index_elem is not None:
                    break

        if direct_elem is None or not direct_elem.props:
            return

        data_array = direct_elem.props[0]
        stride = 3 if attr == 'normals' else 2
        target_list = mesh_data.normals if attr == 'normals' else mesh_data.uvs
        append = target_list.append
        n_vals = len(data_array) // stride

        def _get(idx: int):
            if 0 <= idx < n_vals:
                off = idx * stride
                if attr == 'normals':
                    return (_f32_round9(float(data_array[off])),
                            _f32_round9(float(data_array[off + 1])),
                            _f32_round9(float(data_array[off + 2])))
                return (_f32_round9(float(data_array[off])),
                        1.0 - _f32_round9(float(data_array[off + 1])))
            return (0.0, 0.0, 0.0) if attr == 'normals' else (0.0, 0.0)

        if mapping == b'ByPolygonVertex':
            if index_elem is not None:
                idxs = [int(x) for x in index_elem.props[0]]
                for ci in range(len(corners)):
                    append(_get(idxs[ci] if ci < len(idxs) else 0))
            else:
                # Direct: data is already per-face-corner
                for ci in range(len(corners)):
                    append(_get(ci))
        elif mapping in (b'ByVertex', b'ByVertice'):
            if index_elem is not None:
                idxs = [int(x) for x in index_elem.props[0]]
                for vi in corners:
                    append(_get(idxs[vi] if vi < len(idxs) else 0))
            else:
                for vi in corners:
                    append(_get(vi))
        elif mapping == b'AllSame':
            val = _get(0)
            for _ in range(len(corners)):
                append(val)

    # ── Skin Extraction ──────────────────────────────────────────

    def extract_skin(self) -> FBXSkinData:
        """Extract skinning data from ALL mesh geometries (merged).

 Per-face-corner expansion (port of fbx_to_json.c:184-217):
 - Clusters are resolved to skeleton bones via their linked Model
 (``bone_node``), NOT cluster list position (spec: cluster order is
 not guaranteed to match bone order).
 - Per-VERTEX weights are accumulated from clusters (weight → float32
 + %.9g to match ufbx JSON), sorted descending (ufbx.c:19349-19351
 stable sort), capped at 4, then expanded per-face-corner via the
 mesh's corner→vertex mapping.
 - Weights normalized to 8-bit sum 255 (round, first element absorbs
 the rounding diff) — identical to ufbx_adapter.extract_skin.
 """
        skin_data = FBXSkinData()

        if not hasattr(self, '_mesh_geom_info'):
            self._mesh_data = self.extract_mesh()
        if not hasattr(self, '_skeleton') or not hasattr(self, '_bone_name_to_idx'):
            self.extract_skeleton()
        bone_uid_to_idx: Dict[int, int] = getattr(self, '_bone_name_to_idx', {})

        # 2026-10-11 per-face-corner mat_id. extract_mesh appends exactly
        # len(corner_vertices) entries per geometry in _mesh_geom_info order, and
        # extract_mesh's positions are the reference length, so a length match is
        # the whole correctness condition. Mismatch → drop silently back to the
        # single-material path rather than mis-bind vertices to the wrong material.
        _mids = getattr(self, '_mesh_mat_ids', None)
        if _mids and len(_mids) == len(self._mesh_data.positions):
            skin_data.mat_ids = list(_mids)
        elif _mids:
            print(f"[fbx] WARNING: mat_ids length {len(_mids)} != corner count "
                  f"{len(self._mesh_data.positions)}; falling back to single material")

        for info in self._mesh_geom_info:
            geom_uid = info['uid']
            vert_count = info['vert_count']
            corners = info['corners']
            if vert_count == 0:
                continue

            # Find Skin deformer connected to this geometry
            skin_uid = None
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == geom_uid:
                    if src in self._objects:
                        obj = self._objects[src]
                        if obj.id == b'Deformer' and len(obj.props) >= 3 and obj.props[2] == b'Skin':
                            skin_uid = src
                            break
            if skin_uid is None:
                continue

            # Find clusters (bone weights) connected to skin (connection order)
            local_clusters = []
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == skin_uid and src in self._objects:
                    obj = self._objects[src]
                    if len(obj.props) >= 3 and obj.props[2] == b'Cluster':
                        local_clusters.append(src)

            # Resolve every Cluster to the actual linked skeleton Model
            local_cluster_set = set(local_clusters)
            cluster_to_bone: Dict[int, int] = {}
            for ctype, src, dst, prop in self._connections:
                if dst in local_cluster_set and src in bone_uid_to_idx:
                    cluster_to_bone[dst] = bone_uid_to_idx[src]
                elif src in local_cluster_set and dst in bone_uid_to_idx:
                    cluster_to_bone[src] = bone_uid_to_idx[dst]
            # Fallback: OP connections with "Model" property (Mixamo variant)
            if len(cluster_to_bone) < len(local_clusters):
                for ctype, src, dst, prop in self._connections:
                    if ctype == "OP" and prop == "Model":
                        if dst in local_cluster_set and src in bone_uid_to_idx:
                            cluster_to_bone[dst] = bone_uid_to_idx[src]
                        elif src in local_cluster_set and dst in bone_uid_to_idx:
                            cluster_to_bone[src] = bone_uid_to_idx[dst]

            # Per-vertex weights in cluster order (ufbx.c:21936-21948)
            per_vertex: List[List[Tuple[int, float]]] = [[] for _ in range(vert_count)]
            for ci, cluster_uid in enumerate(local_clusters):
                bone_idx = cluster_to_bone.get(cluster_uid)
                if bone_idx is None:
                    # Unlinked cluster → fall back to local cluster order
                    bone_idx = ci

                cluster = self._objects[cluster_uid]
                indexes_elem = elem_find_first(cluster, b'Indexes')
                weights_elem = elem_find_first(cluster, b'Weights')
                if indexes_elem is None or weights_elem is None:
                    continue
                idxs = [int(x) for x in indexes_elem.props[0]]
                wts = [_f32_round9(float(x)) for x in weights_elem.props[0]]
                for vi, w in zip(idxs, wts):
                    if vi < vert_count and w > 0:
                        per_vertex[vi].append((bone_idx, w))

            # Sort descending (stable, ufbx.c:19349-19351) then expand per-corner
            for vi in range(vert_count):
                per_vertex[vi].sort(key=lambda x: -x[1])

            for corner in corners:
                wlist = per_vertex[corner] if corner < vert_count else []
                top4 = wlist[:4]

                bones = [255, 255, 255, 255]
                weights = [0.0, 0.0, 0.0, 0.0]
                total = sum(w for _, w in top4)
                for k, (ci, w) in enumerate(top4):
                    bones[k] = ci
                    weights[k] = w

                if total > 0:
                    int_weights = [
                        max(0, min(255, int(round(w / total * 255)))) for w in weights
                    ]
                    diff = 255 - sum(int_weights)
                    int_weights[0] = max(0, min(255, int_weights[0] + diff))
                else:
                    int_weights = [0, 0, 0, 0]

                packed = (int_weights[0]
                          | (int_weights[1] << 8)
                          | (int_weights[2] << 16)
                          | (int_weights[3] << 24))
                skin_data.bone_indices.append(bones)
                skin_data.weights_dword.append(packed)

        return skin_data

    # ── Animation Extraction (legacy linear fallback) ─────────────

    def extract_animation(self) -> FBXAnimation:
        """Extract animation curves from FBX (legacy linear sampling).

 Kept for backward compatibility. The BSA pipeline uses
 ``fbx_reader.fbx_evaluate.extract_evaluated_frames`` instead (cubic +
 AUTO tangent + PreRotation evaluation, see fbx-evaluate module).
 """
        anim = FBXAnimation()

        # Find AnimationStack
        stack_elem = None
        for uid, obj in self._objects.items():
            if len(obj.props) >= 3:
                if obj.props[2] == b'AnimationStack' if isinstance(obj.props[2], bytes) else False:
                    stack_elem = obj
                    break

        if stack_elem is None:
            return anim

        # Find layer
        layer = elem_find_first(stack_elem, b'Members')
        if layer is None:
            for child in stack_elem.elems:
                if child.id == b'AnimationLayer' or (len(child.props) >= 3 and child.props[2] == b'AnimationLayer'):
                    layer = child
                    break

        # Find curve nodes connected to this layer
        layer_uid = None
        for uid, obj in self._objects.items():
            if obj is layer:
                layer_uid = uid
                break

        curve_node_uuids = []
        if layer_uid is not None:
            for ctype, src, dst, prop in self._connections:
                if ctype == "OO" and dst == layer_uid:
                    if src in self._objects:
                        obj = self._objects[src]
                        if len(obj.props) >= 3 and obj.props[2] == b'AnimationCurveNode':
                            curve_node_uuids.append(src)

        # For each curve node, find 3 curves (X, Y, Z) for rotation and translation
        per_bone_curves: Dict[str, Dict[str, Tuple[List[int], List[float]]]] = {}

        for cn_uid in curve_node_uuids:
            cn = self._objects[cn_uid]
            # Find which bone this curve node connects to
            bone_name = ""
            for ctype, src, dst, prop in self._connections:
                if ctype == "OP" and src == cn_uid:
                    bone_name = str(prop) if prop else ""
                    break

            if not bone_name:
                continue

            # Find curves
            for ctype, src, dst, prop in self._connections:
                if ctype == "OP" and dst == cn_uid and src in self._objects:
                    curve = self._objects[src]
                    if len(curve.props) >= 3 and curve.props[2] == b'AnimationCurve':
                        channel = str(prop) if prop else ""
                        key_time = elem_find_first(curve, b'KeyTime')
                        key_value = elem_find_first(curve, b'KeyValue')
                        if key_time and key_value and key_time.props and key_value.props:
                            times = [int(t) for t in key_time.props[0]]
                            values = [float(v) for v in key_value.props[0]]
                            if bone_name not in per_bone_curves:
                                per_bone_curves[bone_name] = {}
                            per_bone_curves[bone_name][channel] = (times, values)

        if not per_bone_curves:
            return anim

        # Determine frame count from first curve found
        frame_count = 0
        fbxtime_per_sec = 46186158000.0
        fps = 30.0
        for bname, channels in per_bone_curves.items():
            for channel, (times, values) in channels.items():
                if times:
                    max_time = max(times)
                    frame_count = max(frame_count, int(max_time * fps / fbxtime_per_sec) + 1)
                    break

        if frame_count == 0:
            frame_count = 30

        # Sample curves at each frame
        bone_names = list(per_bone_curves.keys())
        anim.bone_names = bone_names

        for fi in range(frame_count):
            frame = FBXAnimFrame()
            ktime = fi * fbxtime_per_sec / fps
            for bname in bone_names:
                channels = per_bone_curves[bname]
                # Sample rotation (d|X, d|Y, d|Z) and translation
                rx, ry, rz = 0.0, 0.0, 0.0
                tx, ty, tz = 0.0, 0.0, 0.0
                for ch, (times, values) in channels.items():
                    val = self._sample_curve(times, values, ktime)
                    if ch == 'd|X':
                        rx = val
                    elif ch == 'd|Y':
                        ry = val
                    elif ch == 'd|Z':
                        rz = val
                    elif ch == 'X':
                        tx = val
                    elif ch == 'Y':
                        ty = val
                    elif ch == 'Z':
                        tz = val
                # Convert Euler XYZ (degrees) to quaternion
                rx_rad, ry_rad, rz_rad = math.radians(rx), math.radians(ry), math.radians(rz)
                cx, cy, cz = math.cos(rx_rad * 0.5), math.cos(ry_rad * 0.5), math.cos(rz_rad * 0.5)
                sx, sy, sz = math.sin(rx_rad * 0.5), math.sin(ry_rad * 0.5), math.sin(rz_rad * 0.5)
                qw = cx * cy * cz + sx * sy * sz
                qx = sx * cy * cz - cx * sy * sz
                qy = cx * sy * cz + sx * cy * sz
                qz = cx * cy * sz - sx * sy * cz
                frame.data[bname] = (qx, qy, qz, qw, tx, ty, tz)
            anim.frames.append(frame)

        return anim

    # ── Backward-compatible lookup methods ─────────────────────────

    def get_by_uuid(self, uid: int) -> Optional[FBXElem]:
        """Backward-compat: get FBXElem by UUID."""
        return self._objects.get(uid)


    def get_parents(self, uid: int) -> List[int]:
        """Get parent UUIDs of a node via OO connections.

 In FBX OO connections: (OO, child, parent). src=child, dst=parent.
 """
        parents = []
        for ctype, src, dst, prop in self._connections:
            if ctype == "OO" and src == uid:
                parents.append(dst)
            # AnimationCurveNode→Model uses OP connections
            if ctype == "OP" and src == uid:
                parents.append(dst)
        return parents


    def get_children(self, uid: int) -> List[int]:
        """Get child UUIDs of a node via OO and OP connections.

 In FBX connections: (OO/OP, child, parent). src=child, dst=parent.
 AnimationCurve → AnimationCurveNode is OP, else OO.
 """
        children = []
        for ctype, src, dst, prop in self._connections:
            if dst == uid:
                children.append(src)
        return children


    @staticmethod
    def _sample_curve(times: List[int], values: List[float], ktime: float) -> float:
        """Sample a curve at a given ktime using linear interpolation."""
        if not times:
            return 0.0
        if ktime <= times[0]:
            return values[0]
        if ktime >= times[-1]:
            return values[-1]
        for i in range(len(times) - 1):
            if times[i] <= ktime < times[i + 1]:
                t = (ktime - times[i]) / (times[i + 1] - times[i])
                return values[i] * (1.0 - t) + values[i + 1] * t
        return values[-1]


# ── Backward-compatible exports ────────────────────────────────────

def elem_name(elem):
    """Backward-compat: return the name string of an FBXElem."""
    return elem_name_class(elem)[0]


def _model_class(elem):
    """Backward-compat: return the model class string (e.g. b'LimbNode').

 Uses props[2] directly (e.g. b'LimbNode', b'Mesh', b'Null'),
 NOT the embedded class in props[1] (which is 'Model' for all Model nodes).
 """
    if elem is not None and elem.props and len(elem.props) >= 3:
        cls = elem.props[2]
        if isinstance(cls, bytes):
            return cls
        if isinstance(cls, str):
            return cls.encode("utf-8", errors="replace")
    name, cls = elem_name_class(elem)
    if isinstance(cls, str):
        return cls.encode("utf-8", errors="replace")
    return cls if isinstance(cls, bytes) else str(cls).encode()


from .mathutils_lite import Matrix4 as _Matrix4  # re-export
Matrix4 = _Matrix4
from . import data_types as data_types  # re-export
