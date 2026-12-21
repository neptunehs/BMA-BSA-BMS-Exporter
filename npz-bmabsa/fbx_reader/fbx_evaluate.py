"""
FBX animation evaluation (pure Python) — port of ``ufbx_evaluate_transform``.

> **2026-08-03（08-03-restore-legacy-fbx-reader）新增**：以纯 py 复刻 ufbx C 侧
> 的动画求值语义（``ufbx-main/ufbx.c``），取代 ``ufbx_adapter`` 的
> ``extract_evaluated_frames``（不再需要 ``fbx_to_json.exe``）。

覆盖的 ufbx 算法（证据锚点均为 ufbx.c 行号）：
- 曲线读取 + RLE 解码 + 插值模式判定：``ufbxi_read_animation_curve``（ufbx.c:14257-14532）
- AUTO tangent 求解：``ufbxi_solve_auto_tangent``（ufbx.c:14106-14167）、
 ``ufbxi_solve_auto_tangent_left``（ufbx.c:14169-14190）、
 ``ufbxi_solve_auto_tangent_right``（ufbx.c:14192-14213）
- cubic Bézier 采样：``ufbx_evaluate_curve_flags``（ufbx.c:30832-30914）
 ``UFBX_INTERPOLATION_CUBIC`` 分支（ufbx.c:30888-30903）+ ``ufbxi_find_cubic_bezier_t``
 （ufbx.c:25014-25053）
- 局部变换合成：``ufbxi_get_transform``（ufbx.c:22836-22905），
  ``T · Roff · Rp · Rpre · R · Rpost · Rp⁻¹ · Soff · Sp · S · Sp⁻¹``
- 逐帧求值入口：``ufbx_evaluate_transform``（ufbx.c:31025-31159），
  Mixamo 场景 = 完整属性求值（含 PreRotation）+ use_rotation_space。

输出契约（与 ``ufbx_adapter.extract_evaluated_frames`` 一致）::

    extract_evaluated_frames(fbx_path, fps=30.0) -> 5-tuple
      (skeleton, frame_data, duration_sec, fps, prerotations)

 frame_data[f][bone_name] = ((tx, ty, tz), (qx, qy, qz, qw)) # FBX 原生空间，无共轭无缩放
"""

from __future__ import annotations
import math
import struct
from typing import Any, Dict, List, Optional, Tuple

from .fbx_parse import FBXElem, parse as fbx_parse
from .fbx_interpreter import (
    FBXInterpreter,
    FBXSkeleton,
    elem_find_first,
    elem_find_all,
    _quat_mul,
    _euler_to_quat_xyz,
    _mat4_mul_16,
    _read_node_local_props,
    _get_transform_from_props,
    _transform_to_16,
    _f32_round9,
)

FBX_KTIME_PER_SEC = 46186158000.0  # FBX 2010+ ktime ticks per second


# ── Interpolation flags (ufbx.c:14088-14104) ───────────────────────

KEY_INTERP_CONSTANT = 0x2
KEY_INTERP_LINEAR = 0x4
KEY_INTERP_CUBIC = 0x8
KEY_TANGENT_AUTO = 0x100
KEY_TANGENT_TCB = 0x200
KEY_TANGENT_USER = 0x400
KEY_TANGENT_BROKEN = 0x800
KEY_CONSTANT_NEXT = 0x100   # shares bit with TANGENT_AUTO (context-dependent)
KEY_CLAMP = 0x1000
KEY_TIME_INDEPENDENT = 0x2000
KEY_CLAMP_PROGRESSIVE = 0x4000
KEY_WEIGHTED_RIGHT = 0x1000000
KEY_WEIGHTED_NEXT_LEFT = 0x2000000
KEY_VELOCITY_RIGHT = 0x10000000
KEY_VELOCITY_NEXT_LEFT = 0x20000000

# Interpolation modes (ufbx.h:3154-3161)
INTERP_CONSTANT_PREV = 0
INTERP_CONSTANT_NEXT = 1
INTERP_LINEAR = 2
INTERP_CUBIC = 3


# ── Keyed curve reading (ufbx.c:14257-14532 port) ──────────────────


class KeyCurve:
    """Parsed animation curve with per-key interpolation state."""

    __slots__ = ("keys",)

    def __init__(self, keys: List[Dict[str, Any]]):
        self.keys = keys


def _read_curve(curve_elem: FBXElem) -> Optional[KeyCurve]:
    """Read an ``AnimationCurve`` element into a ``KeyCurve``.

    Reads ``KeyTime`` (int64 ktime), ``KeyValueFloat`` (float32; falls back to
    ``KeyValue``), ``KeyAttrFlags`` (int32), ``KeyAttrDataFloat`` (float32, 4 per
    RLE entry) and ``KeyAttrRefCount`` (int32). Mixamo Taunt.fbx uses
    ``KeyAttrFlags=[8456]=0x2108`` (CUBIC + AUTO tangent + TIME_INDEPENDENT).
    """
    time_elem = elem_find_first(curve_elem, b'KeyTime')
    if time_elem is None or not time_elem.props:
        return None
    value_elem = elem_find_first(curve_elem, b'KeyValueFloat')
    if value_elem is None or not value_elem.props:
        value_elem = elem_find_first(curve_elem, b'KeyValue')
    if value_elem is None or not value_elem.props:
        return None

    times = list(time_elem.props[0])
    values = [float(v) for v in value_elem.props[0]]
    if not times or len(times) != len(values):
        return None

    flags_elem = elem_find_first(curve_elem, b'KeyAttrFlags')
    attrs_elem = elem_find_first(curve_elem, b'KeyAttrDataFloat')
    refs_elem = elem_find_first(curve_elem, b'KeyAttrRefCount')
    flags_arr = list(flags_elem.props[0]) if flags_elem is not None and flags_elem.props else []
    attrs_arr = list(attrs_elem.props[0]) if attrs_elem is not None and attrs_elem.props else []
    refs_arr = list(refs_elem.props[0]) if refs_elem is not None and refs_elem.props else []

    num_keys = len(times)
    times_sec = [t / FBX_KTIME_PER_SEC for t in times]

    keys = []
    slope_left = 0.0
    weight_left = 0.333333
    prev_time = 0.0
    next_time = times_sec[0] if num_keys > 0 else 0.0

    p_flag = 0
    p_attr = 0
    p_ref = 0
    refs_left = int(refs_arr[0]) if refs_arr else 0

    for i in range(num_keys):
        if refs_left <= 0:
            refs_left = 1  # malformed RLE guard (valid files never hit this)
        value = values[i]
        key_time = times_sec[i]
        if i + 1 < num_keys:
            next_time = times_sec[i + 1]

        flags = int(flags_arr[p_flag]) if p_flag < len(flags_arr) else 0

        slope_right = float(attrs_arr[p_attr]) if p_attr < len(attrs_arr) else 0.0
        weight_right = 0.333333
        next_slope_left = float(attrs_arr[p_attr + 1]) if p_attr + 1 < len(attrs_arr) else 0.0
        next_weight_left = 0.333333

        if flags & (KEY_WEIGHTED_RIGHT | KEY_WEIGHTED_NEXT_LEFT):
            # Weights are two 0.4 _decimal_ fixed point values packed into a
            # 32-bit float (ufbx.c:14339-14355)
            packed = 0
            if p_attr + 2 < len(attrs_arr):
                packed = struct.unpack('<I', struct.pack('<f', attrs_arr[p_attr + 2]))[0]
            if flags & KEY_WEIGHTED_RIGHT:
                weight_right = (packed & 0xffff) * 0.0001
            if flags & KEY_WEIGHTED_NEXT_LEFT:
                next_weight_left = (packed >> 16) * 0.0001

        if flags & KEY_INTERP_CONSTANT:
            interpolation = INTERP_CONSTANT_NEXT if (flags & KEY_CONSTANT_NEXT) else INTERP_CONSTANT_PREV
            weight_right = next_weight_left = 0.333333
            slope_right = next_slope_left = 0.0
        elif flags & KEY_INTERP_CUBIC:
            interpolation = INTERP_CUBIC
            if flags & KEY_TANGENT_TCB:
                # TCB tangents (ufbx.c:14393-14412)
                tcb_slope_left = 0.0
                tcb_slope_right = 0.0
                tcb_edge = False
                if i > 0 and key_time > prev_time:
                    tcb_slope_left = (value - values[i - 1]) / (key_time - prev_time)
                else:
                    tcb_edge = True
                if i + 1 < num_keys and next_time > key_time:
                    tcb_slope_right = (values[i + 1] - value) / (next_time - key_time)
                else:
                    tcb_edge = True
                slope_left, slope_right = _solve_tcb(
                    tcb_slope_left, tcb_slope_right, tcb_edge,
                    attrs_arr[p_attr] if p_attr < len(attrs_arr) else 0.0,
                    attrs_arr[p_attr + 1] if p_attr + 1 < len(attrs_arr) else 0.0,
                    attrs_arr[p_attr + 2] if p_attr + 2 < len(attrs_arr) else 0.0,
                )
                next_slope_left = 0.0
                next_weight_left = 0.333333
            elif flags & KEY_TANGENT_USER:
                # User tangents (ufbx.c:14414-14423): slopes stored in attrs;
                # ufbx keeps them as-is (broken tangents → separate slopes).
                pass
            else:
                # AUTO tangent (ufbx.c:14427-14456)
                if i > 0 and i + 1 < num_keys and key_time > prev_time and next_time > key_time:
                    if abs(slope_left + slope_right) <= 0.0001:
                        slope_left = slope_right = _solve_auto_tangent(
                            prev_time, key_time, next_time,
                            values[i - 1], value, values[i + 1],
                            weight_left, weight_right, slope_right, flags)
                    else:
                        slope_left = _solve_auto_tangent(
                            prev_time, key_time, next_time,
                            values[i - 1], value, values[i + 1],
                            weight_left, weight_right, -slope_left, flags)
                        slope_right = _solve_auto_tangent(
                            prev_time, key_time, next_time,
                            values[i - 1], value, values[i + 1],
                            weight_left, weight_right, slope_right, flags)
                elif i > 0 and key_time > prev_time:
                    slope_left = slope_right = _solve_auto_tangent_left(
                        prev_time, key_time,
                        values[i - 1], value,
                        weight_left, -slope_left, flags)
                elif i + 1 < num_keys and next_time > key_time:
                    slope_left = slope_right = _solve_auto_tangent_right(
                        key_time, next_time,
                        value, values[i + 1],
                        weight_right, slope_right, flags)
                else:
                    slope_left = slope_right = 0.0
        else:
            # Linear or unknown (ufbx.c:14474-14493)
            interpolation = INTERP_LINEAR
            weight_right = 0.333333
            next_weight_left = 0.333333
            if next_time > key_time:
                delta_time = next_time - key_time
                if delta_time > 0.0:
                    slope = (values[i + 1] - value) / delta_time
                    slope_right = next_slope_left = float(slope)
                else:
                    slope_right = next_slope_left = 0.0
            else:
                slope_right = next_slope_left = 0.0

        # Set tangents (ufbx.c:14497-14513)
        if key_time > prev_time:
            delta = key_time - prev_time
            left_dx = weight_left * delta
            left_dy = left_dx * slope_left
        else:
            left_dx = 0.0
            left_dy = 0.0
        if next_time > key_time:
            delta = next_time - key_time
            right_dx = weight_right * delta
            right_dy = right_dx * slope_right
        else:
            right_dx = 0.0
            right_dy = 0.0

        keys.append({
            'time': key_time,
            'value': value,
            'interpolation': interpolation,
            'left': (left_dx, left_dy),
            'right': (right_dx, right_dy),
        })

        slope_left = next_slope_left
        weight_left = next_weight_left
        prev_time = key_time

        refs_left -= 1
        if refs_left == 0:
            p_flag += 1
            p_attr += 4
            p_ref += 1
            if p_ref < len(refs_arr):
                refs_left = int(refs_arr[p_ref])

    return KeyCurve(keys)


def _solve_tcb(slope_left: float, slope_right: float, edge: bool,
               tension: float, continuity: float, bias: float) -> Tuple[float, float]:
    """Port of ufbxi_solve_tcb (ufbx.c:14215-14225)."""
    factor = 1.0 if edge else 0.5
    d00 = factor * (1.0 - tension) * (1.0 + bias) * (1.0 - continuity)
    d01 = factor * (1.0 - tension) * (1.0 - bias) * (1.0 + continuity)
    d10 = factor * (1.0 - tension) * (1.0 + bias) * (1.0 + continuity)
    d11 = factor * (1.0 - tension) * (1.0 - bias) * (1.0 - continuity)
    return (d00 * slope_left + d01 * slope_right,
            d10 * slope_left + d11 * slope_right)


def _solve_auto_tangent(prev_time, time, next_time,
                        prev_value, value, next_value,
                        weight_left, weight_right, auto_bias, flags) -> float:
    """Port of ufbxi_solve_auto_tangent (ufbx.c:14106-14167)."""
    if flags & KEY_CLAMP:
        if min(abs(prev_value - value), abs(next_value - value)) <= 0.0:
            return 0.0

    # Time-independent: initial slope = total difference (ufbx.c:14116)
    slope = (next_value - prev_value) / (next_time - prev_time)

    if not (flags & KEY_TIME_INDEPENDENT):
        slope_left = (value - prev_value) / (time - prev_time)
        slope_right = (next_value - value) / (next_time - time)
        delta = (time - prev_time) / (next_time - prev_time)
        slope = slope * 0.5 + (slope_left * (1.0 - delta) + slope_right * delta) * 0.5

        bias_weight = abs(auto_bias) / 100.0
        if bias_weight > 0.0001:
            bias_target = slope_right if auto_bias > 0.0 else slope_left
            bias_delta = bias_target - slope
            slope = slope * (1.0 - bias_weight) + bias_target * bias_weight
            abs_bias_weight = bias_weight - 5.0
            if abs_bias_weight > 0.0:
                bias_sign = bias_delta if abs(bias_delta) > 0.00001 else auto_bias
                bias_sign = 1.0 if bias_sign > 0.0 else -1.0
                slope += abs_bias_weight * abs_bias_weight * bias_sign * 40.0

    if flags & KEY_CLAMP_PROGRESSIVE:
        slope_sign = 1.0 if slope >= 0.0 else -1.0
        abs_slope = slope_sign * slope
        range_left = weight_left * (time - prev_time)
        range_right = weight_right * (next_time - time)
        max_left = slope_sign * (value - prev_value) / range_left if range_left > 0.0 else 0.0
        max_right = slope_sign * (next_value - value) / range_right if range_right > 0.0 else 0.0
        if not (max_left > 0.0):
            max_left = 0.0
        if not (max_right > 0.0):
            max_right = 0.0
        if abs_slope > max_left:
            abs_slope = max_left
        if abs_slope > max_right:
            abs_slope = max_right
        slope = slope_sign * abs_slope

    return float(slope)


def _solve_auto_tangent_left(prev_time, time, prev_value, value,
                             weight_left, auto_bias, flags) -> float:
    """Port of ufbxi_solve_auto_tangent_left (ufbx.c:14169-14190)."""
    if flags & KEY_CLAMP_PROGRESSIVE:
        return 0.0
    if flags & KEY_CLAMP:
        if abs(prev_value - value) <= 0.0:
            return 0.0
    slope = (value - prev_value) / (time - prev_time)
    if not (flags & KEY_TIME_INDEPENDENT):
        abs_bias_weight = abs(auto_bias) / 100.0 - 5.0
        if abs_bias_weight > 0.0:
            bias_sign = 1.0 if auto_bias > 0.0 else -1.0
            slope += abs_bias_weight * abs_bias_weight * bias_sign * 40.0
    return float(slope)


def _solve_auto_tangent_right(time, next_time, value, next_value,
                              weight_right, auto_bias, flags) -> float:
    """Port of ufbxi_solve_auto_tangent_right (ufbx.c:14192-14213)."""
    if flags & KEY_CLAMP_PROGRESSIVE:
        return 0.0
    if flags & KEY_CLAMP:
        if abs(next_value - value) <= 0.0:
            return 0.0
    slope = (next_value - value) / (next_time - time)
    if not (flags & KEY_TIME_INDEPENDENT):
        abs_bias_weight = abs(auto_bias) / 100.0 - 5.0
        if abs_bias_weight > 0.0:
            bias_sign = 1.0 if auto_bias > 0.0 else -1.0
            slope += abs_bias_weight * abs_bias_weight * bias_sign * 40.0
    return float(slope)


def _find_cubic_bezier_t(p1: float, p2: float, x0: float) -> float:
    """Port of ufbxi_find_cubic_bezier_t (ufbx.c:25014-25053).

    Inverts the x(t) cubic to find t for the target time fraction x0 using
    Newton-Raphson (3 unrolled iterations + up to 8 more).
    """
    p1_3 = p1 * 3.0
    p2_3 = p2 * 3.0
    a = p1_3 - p2_3 + 1.0
    b = p2_3 - p1_3 - p1_3
    c = p1_3
    a_3 = 3.0 * a
    b_2 = 2.0 * b
    t = x0
    x1 = 0.0

    for _ in range(3):
        t2 = t * t
        t3 = t2 * t
        x1 = a * t3 + b * t2 + c * t - x0
        t -= x1 / (a_3 * t2 + b_2 * t + c)

    eps = 8.881784197001252e-16
    if abs(x1) <= eps:
        return t

    for _ in range(4):
        t2 = t * t
        t3 = t2 * t
        x1 = a * t3 + b * t2 + c * t - x0
        t -= x1 / (a_3 * t2 + b_2 * t + c)
        t2 = t * t
        t3 = t2 * t
        x1 = a * t3 + b * t2 + c * t - x0
        t -= x1 / (a_3 * t2 + b_2 * t + c)
        if abs(x1) <= eps:
            return t

    return t


def evaluate_curve(curve: Optional[KeyCurve], time: float, default_value: float) -> float:
    """Port of ufbx_evaluate_curve_flags (ufbx.c:30832-30914).

    Extrapolation is CONSTANT (Mixamo curves declare Pre/Post extrapolation
    Constant; ufbx returns first/last key value outside the range).
    """
    if curve is None:
        return default_value
    keys = curve.keys
    num_keys = len(keys)
    if num_keys <= 1:
        return keys[0]['value'] if num_keys == 1 else default_value

    min_time = keys[0]['time']
    max_time = keys[-1]['time']
    if time < min_time or time > max_time:
        return keys[0]['value'] if time < min_time else keys[-1]['value']

    # Find first key with time > requested time (ufbx binary search + linear scan)
    idx = 0
    while idx < num_keys and keys[idx]['time'] <= time:
        idx += 1

    if idx == num_keys:
        return keys[-1]['value']
    if idx == 0:
        return keys[0]['value']

    prev_key = keys[idx - 1]
    next_key = keys[idx]
    if prev_key['time'] == time:
        return prev_key['value']

    rcp_delta = 1.0 / (next_key['time'] - prev_key['time'])
    t = (time - prev_key['time']) * rcp_delta

    interp = prev_key['interpolation']
    if interp == INTERP_CONSTANT_PREV:
        return prev_key['value']
    if interp == INTERP_CONSTANT_NEXT:
        return next_key['value']
    if interp == INTERP_LINEAR:
        return float(prev_key['value'] * (1.0 - t) + next_key['value'] * t)
    if interp == INTERP_CUBIC:
        x1 = prev_key['right'][0] * rcp_delta
        x2 = 1.0 - next_key['left'][0] * rcp_delta
        t = _find_cubic_bezier_t(x1, x2, t)

        t2 = t * t
        t3 = t2 * t
        u = 1.0 - t
        u2 = u * u
        u3 = u2 * u

        y0 = prev_key['value']
        y3 = next_key['value']
        y1 = y0 + prev_key['right'][1]
        y2 = y3 - next_key['left'][1]

        return float(u3 * y0 + 3.0 * (u2 * t * y1 + u * t2 * y2) + t3 * y3)

    return prev_key['value']


# ── Curve graph discovery (connections) ─────────────────────────────

_TRANSFORM_VEC3_PROPS = (
    b'Lcl Translation', b'Lcl Rotation', b'Lcl Scaling',
    b'PreRotation', b'PostRotation',
    b'RotationPivot', b'ScalingPivot', b'RotationOffset', b'ScalingOffset',
)

_SHORT_KEY_MAP = {
    'Lcl Translation': 'trans',
    'Lcl Rotation': 'rot',
    'Lcl Scaling': 'scale',
    'PreRotation': 'pre',
    'PostRotation': 'post',
    'RotationPivot': 'rot_pivot',
    'ScalingPivot': 'scale_pivot',
    'RotationOffset': 'rot_offset',
    'ScalingOffset': 'scale_offset',
}


def _bone_name_for_curve_node(interp: FBXInterpreter, cn_uid: int) -> Optional[str]:
    """Find the bone name driven by an AnimationCurveNode.

    The curve node connects to a Model via ``OP cn_uid, model_uid, prop``
    where prop is e.g. ``Lcl Translation`` / ``Lcl Rotation``.
    """
    for ctype, src, dst, prop in interp._connections:
        if ctype == "OP" and src == cn_uid:
            obj = interp._objects.get(dst)
            if obj is not None and obj.id == b'Model':
                return interp._bone_name_to_idx_by_name.get(
                    _model_name(obj)) or _model_name(obj)
    return None


def _model_name(obj: FBXElem) -> str:
    name_raw = obj.props[1] if len(obj.props) >= 2 else b''
    name = name_raw.decode('utf-8', errors='replace').strip('\x00').strip() if isinstance(name_raw, bytes) else str(name_raw)
    sep_idx = name.find('\x00\x01')
    if sep_idx >= 0:
        name = name[:sep_idx]
    elif '\x00' in name:
        name = name.split('\x00')[0]
    return name


def extract_animation_curves(interp: FBXInterpreter) -> Tuple[Dict[str, Dict[str, List[Optional[KeyCurve]]]], float, float]:
    """Collect per-bone animated curves from the first AnimationStack/Layer.

    Returns ``(bone_curves, time_begin, time_end)`` where
    ``bone_curves[bone_name][prop]`` = ``[X_curve, Y_curve, Z_curve]``
    (each None if the axis is not animated) and prop is an FBX transform
 property name (``Lcl Translation``, ``Lcl Rotation``,...).
    """
    bone_curves: Dict[str, Dict[str, List[Optional[KeyCurve]]]] = {}

    # Find first AnimationStack
    stack_uid = None
    stack_obj = None
    for uid, obj in interp._objects.items():
        if obj.id == b'AnimationStack':
            stack_uid = uid
            stack_obj = obj
            break
    if stack_uid is None:
        return bone_curves, 0.0, 0.0

    # time span from LocalStart / LocalStop (KTime ticks)
    time_begin = 0.0
    time_end = 0.0
    for p in elem_find_all(stack_obj, b'P'):
        pname = p.props[0] if p.props else None
        if isinstance(pname, bytes) and pname == b'LocalStart' and len(p.props) > 4:
            time_begin = float(int(p.props[4])) / FBX_KTIME_PER_SEC
        elif isinstance(pname, bytes) and pname == b'LocalStop' and len(p.props) > 4:
            time_end = float(int(p.props[4])) / FBX_KTIME_PER_SEC

    # Find AnimationLayer children of the stack
    layer_uids = []
    for ctype, src, dst, prop in interp._connections:
        if ctype == "OO" and dst == stack_uid:
            obj = interp._objects.get(src)
            if obj is not None and obj.id == b'AnimationLayer':
                layer_uids.append(src)

    if not layer_uids:
        return bone_curves, time_begin, time_end

    layer_uid = layer_uids[0]

    # Collect curve nodes connected to the layer
    curve_node_uids = []
    for ctype, src, dst, prop in interp._connections:
        if ctype == "OO" and dst == layer_uid:
            obj = interp._objects.get(src)
            if obj is not None and obj.id == b'AnimationCurveNode':
                curve_node_uids.append(src)

    # Map curve node → (bone name, prop name) via OP connections
    node_info: Dict[int, Tuple[str, str]] = {}
    for cn_uid in curve_node_uids:
        for ctype, src, dst, prop in interp._connections:
            if ctype == "OP" and src == cn_uid:
                obj = interp._objects.get(dst)
                if obj is not None and obj.id == b'Model':
                    bname = _model_name(obj)
                    if isinstance(prop, bytes):
                        prop_name = prop.decode('utf-8', errors='replace')
                        node_info[cn_uid] = (bname, prop_name)
                    break

    # Map curves to (bone, prop, axis)
    for cn_uid, (bname, prop_name) in node_info.items():
        for ctype, src, dst, prop in interp._connections:
            if ctype == "OP" and dst == cn_uid:
                obj = interp._objects.get(src)
                if obj is None or obj.id != b'AnimationCurve':
                    continue
                axis = None
                if isinstance(prop, bytes):
                    p = prop.decode('utf-8', errors='replace')
                    if p in ('d|X', 'X'):
                        axis = 0
                    elif p in ('d|Y', 'Y'):
                        axis = 1
                    elif p in ('d|Z', 'Z'):
                        axis = 2
                if axis is None:
                    continue
                curve = _read_curve(obj)
                if curve is None:
                    continue
                bone_curves.setdefault(bname, {})
                bone_curves[bname].setdefault(prop_name, [None, None, None])
                bone_curves[bname][prop_name][axis] = curve

    # If the stack did not declare a time span, fall back to curve min/max
    if time_end <= time_begin:
        mn = None
        mx = None
        for bname, props in bone_curves.items():
            for pname, axes in props.items():
                for c in axes:
                    if c is None or not c.keys:
                        continue
                    k0 = c.keys[0]['time']
                    k1 = c.keys[-1]['time']
                    mn = k0 if mn is None else min(mn, k0)
                    mx = k1 if mx is None else max(mx, k1)
        if mx is not None:
            time_begin = mn if mn is not None else 0.0
            time_end = mx

    return bone_curves, time_begin, time_end


def _evaluate_transform_at_time(static: Dict[str, Any],
                                animated: Dict[str, List[Optional[KeyCurve]]],
                                time: float) -> Dict[str, Any]:
    """Evaluate a bone's transform props at *time* (ufbx_evaluate_transform port).

    ``static``: from ``_read_node_local_props`` (short keys).
    ``animated``: FBX prop name → [X, Y, Z] curves (or None per axis).
    """
    props = dict(static)
    for fbx_name, short in _SHORT_KEY_MAP.items():
        curves = animated.get(fbx_name)
        if not curves:
            continue
        vals = []
        for axis in range(3):
            c = curves[axis]
            if c is not None:
                vals.append(evaluate_curve(c, time, props[short][axis]))
            else:
                vals.append(props[short][axis])
        props[short] = tuple(vals)

    ro_curves = animated.get('RotationOrder')
    if ro_curves and ro_curves[0] is not None:
        props['order'] = int(round(evaluate_curve(ro_curves[0], time, float(props['order']))))

    return props


# ── Main entry point ────────────────────────────────────────────────


def extract_evaluated_frames(fbx_path: str, fps: float = 30.0) -> Tuple:
    """Extract per-frame evaluated local TRS from FBX (pure Python).

    Pure-py replacement for ``ufbx_adapter.extract_evaluated_frames``: parses
    the FBX with ``fbx_reader``, evaluates every skeleton bone's local
    transform at ``time = time_begin + f/fps`` using ufbx-equivalent curve
    evaluation (cubic + AUTO tangent + PreRotation), and returns the same
    5-tuple contract consumed by ``fbx_to_bsa.py``.

    Returns:
        ``(skeleton, frame_data, duration_sec, fps, prerotations)``

        - ``skeleton``: ``FBXSkeleton``
        - ``frame_data``: ``List[Dict[bone_name, ((tx,ty,tz), (qx,qy,qz,qw))]]``
          per-frame bone locals (FBX native space, no conjugation, no scale)
        - ``duration_sec``: total animation duration
        - ``fps``: frame rate used
        - ``prerotations``: ``Dict[bone_name, (rx,ry,rz)]`` in degrees
    """
    root_elem, fbx_version = fbx_parse(fbx_path)
    interp = FBXInterpreter(root_elem, fbx_version)
    skeleton = interp.extract_skeleton()

    bone_curves, time_begin, time_end = extract_animation_curves(interp)
    duration_sec = time_end - time_begin

    # PreRotation report (degrees) — evaluated transforms already include it
    prerotations: Dict[str, Tuple[float, float, float]] = {}
    static_props: Dict[str, Dict[str, Any]] = {}
    model_uid_by_name: Dict[str, int] = {}
    for uid, o in interp._objects.items():
        if o.id == b'Model':
            model_uid_by_name.setdefault(_model_name(o), uid)
    for bone in skeleton.bones:
        uid = model_uid_by_name.get(bone.name)
        if uid is None:
            continue
        sp = _read_node_local_props(interp._objects[uid])
        static_props[bone.name] = sp
        prerotations[bone.name] = sp['pre']

    if not bone_curves:
        print(f"[info] No animation curves found — returning 0 frames")
        return skeleton, [], duration_sec, fps, prerotations

    num_frames = int(duration_sec * fps) + 1
    if num_frames < 1:
        num_frames = 1

    frame_data: List[Dict[str, Tuple]] = []
    for f_idx in range(num_frames):
        time = time_begin + f_idx / fps
        frame_bones: Dict[str, Tuple] = {}
        for bone in skeleton.bones:
            bname = bone.name
            curves = bone_curves.get(bname, {})
            sp = static_props.get(bname)
            if sp is None:
                sp = {'pre': (0.0, 0.0, 0.0), 'post': (0.0, 0.0, 0.0), 'rot': (0.0, 0.0, 0.0),
                      'scale': (1.0, 1.0, 1.0), 'trans': (0.0, 0.0, 0.0),
                      'rot_pivot': (0.0, 0.0, 0.0), 'scale_pivot': (0.0, 0.0, 0.0),
                      'rot_offset': (0.0, 0.0, 0.0), 'scale_offset': (0.0, 0.0, 0.0),
                      'order': 0, 'use_rotation_space': True}
            ev = _evaluate_transform_at_time(sp, curves, time)
            t = _get_transform_from_props(ev)
            frame_bones[bname] = (t['translation'], t['rotation'])
        frame_data.append(frame_bones)

    print(f"[info] Evaluated {len(frame_data)} frames for {len(skeleton.bones)} bones "
          f"({len(prerotations)} with PreRotation) [pure-python fbx_evaluate]")
    return skeleton, frame_data, duration_sec, fps, prerotations
