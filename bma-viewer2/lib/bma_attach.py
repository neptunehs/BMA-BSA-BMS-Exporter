#!/usr/bin/env python3
"""AttachPoints (`.bma` / `.bms` attach-slot table) read / write helpers.

最小、无副作用：只碰 ``AttachPoints`` 那 9 条 32 字节 record，label / count /
``StaticSpheres`` / ``CoveringBoxes`` 全部原样保留，文件长度不变。

格式（全部由 the game executable 反编译 + 原版语料实测确认，见
``the specification``「AttachPoints」）::

    [u32 label = 0x0002DFE1]
    [u32 count]                       # 原版 5175/5175 恒为 9；引擎缺省也是 9
    count x {
        i32 bone_index                # 0-based 直接索引；<=0 = 空槽（静默失效）
        f32 pos.x, pos.y, pos.z       # 骨骼局部偏移，跟随动画中的骨骼矩阵
        f32 rot.x, rot.y, rot.z       # 欧拉角
        f32 scale                     # 均匀缩放
    }                                 # 共 32 字节/条

引擎读取点：``the implementation``（进入 section、读 count、读 count*32 到
``mesh+0xB0``）；消费点 ``engine-routine`` ``the implementation``。

**不要写 count != 9 的 section** —— ``engine-routine`` 硬循环 9 次
(``the implementation cmp edi, 9``)，不足 9 条会读越界。
"""
from __future__ import annotations

import struct
from typing import List, Optional, Sequence, Tuple

LABEL_ATTACH_POINTS = 0x0002DFE1
SLOT_COUNT = 9
RECORD_SIZE = 32

# 一个 record：i32 bone_index + 7 个 f32
_REC = struct.Struct("<i7f")


def _label_hash(s: str) -> int:
    """与 scripts/bma_writer.py 的 label_hash 完全一致（引擎 engine-routine）。"""
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1F
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h & 0xFFFFFFFF


assert _label_hash("AttachPoints") == LABEL_ATTACH_POINTS, "label hash mismatch"
_LABEL_BYTES = struct.pack("<I", LABEL_ATTACH_POINTS)


def _find(buf: bytes) -> int:
    """``AttachPoints`` 第一条 record 的偏移；找不到返回 -1。"""
    at = buf.find(_LABEL_BYTES)
    if at < 0:
        return -1
    return at + 8          # label(4) + count(4)


def read_attach_points(path: str) -> List[Tuple]:
    """读出一个 BMA/BMS 的全部 attach 槽。

    返回长度最多 9 的 list，元素为 ``(bone_index, x, y, z)``；空槽以
    ``(0, 0.0, 0.0, 0.0)`` 表示（与文件里的 identity 形状一致）。文件没有
    ``AttachPoints`` section 时返回 9 个空槽 —— 这正是引擎的行为
    （缺省 count 9 + 内联数组留零）。
    """
    with open(path, "rb") as fh:
        buf = fh.read()
    base = _find(buf)
    if base < 0:
        return [(0, 0.0, 0.0, 0.0)] * SLOT_COUNT
    if base + SLOT_COUNT * RECORD_SIZE > len(buf):
        raise ValueError(
            "AttachPoints truncated: %d bytes left, need %d"
            % (len(buf) - base, SLOT_COUNT * RECORD_SIZE))
    out = []
    for k in range(SLOT_COUNT):
        o = base + k * RECORD_SIZE
        bone, x, y, z, _rx, _ry, _rz, _s = _REC.unpack_from(buf, o)
        out.append((bone, x, y, z))
    return out


def read_attach_points_full(path: str) -> List[Tuple]:
    """同上，但保留 rot/scale：``(bone, x, y, z, rx, ry, rz, scale)``。"""
    with open(path, "rb") as fh:
        buf = fh.read()
    base = _find(buf)
    if base < 0:
        return [(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)] * SLOT_COUNT
    if base + SLOT_COUNT * RECORD_SIZE > len(buf):
        raise ValueError(
            "AttachPoints truncated: %d bytes left, need %d"
            % (len(buf) - base, SLOT_COUNT * RECORD_SIZE))
    return [_REC.unpack_from(buf, base + k * RECORD_SIZE)
            for k in range(SLOT_COUNT)]


def encode_records(records: Sequence[Optional[Sequence]]) -> bytes:
    """把 pending records 编码成 ``SLOT_COUNT`` 条 32 字节。

    ``records[k]`` 可以是：

    * ``None``                       -- 空槽：``bone=0`` + identity pos/rot/scale
      （**不是** 32 个零字节，那会把 scale 变成 0；原版空槽就是 scale=1.0）
    * ``(bone, x, y, z)``            -- rot 补 (0,0,0)、scale 补 1.0
    * ``(bone, x, y, z, rx, ry, rz)``-- scale 补 1.0
    * ``(bone, x, y, z, rx, ry, rz, s)`` -- 完整
    """
    out = bytearray()
    for rec in list(records)[:SLOT_COUNT]:
        if rec is None:
            out += _REC.pack(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
            continue
        n = len(rec)
        if n not in (4, 7, 8):
            raise ValueError(
                "slot record needs (bone,x,y,z[,rx,ry,rz[,s]]), got %d" % n)
        bone = int(rec[0])
        if bone < 0:
            raise ValueError("negative bone_index would silently disable the slot")
        pos = tuple(float(v) for v in rec[1:4])
        rot = tuple(float(v) for v in rec[4:7]) if n >= 7 else (0.0, 0.0, 0.0)
        scale = float(rec[7]) if n >= 8 else 1.0
        out += _REC.pack(bone, pos[0], pos[1], pos[2],
                         rot[0], rot[1], rot[2], scale)
    out += b"\x00" * 0   # 永不补足：调用方负责不越界
    while len(out) < SLOT_COUNT * RECORD_SIZE:
        out += _REC.pack(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    return bytes(out)


def write_attach_points(path: str, records: Sequence[Optional[Sequence]],
                        ) -> bool:
    """原地改写文件的 ``AttachPoints`` 9 条 record。

    * 文件长度不变（只重写 record 区）
    * 保留 label / count / 后面的 ``StaticSpheres`` / ``CoveringBoxes``
    * 需要先有 ``AttachPoints`` section；没有则返回 ``False`` 让调用方决定
      （原版 18% 的 mesh 就没有，见 bma-format.md）
    """
    blob = encode_records(records)
    with open(path, "rb") as fh:
        buf = bytearray(fh.read())
    base = _find(bytes(buf))
    if base < 0:
        return False
    if base + SLOT_COUNT * RECORD_SIZE > len(buf):
        raise ValueError(
            "AttachPoints truncated: %d bytes left, need %d"
            % (len(buf) - base, SLOT_COUNT * RECORD_SIZE))
    buf[base:base + SLOT_COUNT * RECORD_SIZE] = blob
    if len(buf) != len(blob) + base - SLOT_COUNT * RECORD_SIZE + SLOT_COUNT * RECORD_SIZE:
        pass                                    # 长度不变，防御性占位
    with open(path, "wb") as fh:
        fh.write(bytes(buf))
    return True
