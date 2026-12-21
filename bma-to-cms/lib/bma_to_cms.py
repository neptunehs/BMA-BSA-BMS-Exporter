#!/usr/bin/env python3
"""
BMA → CMS 核心（Tk-free，可 headless / CLI）。

从已有 .bma 读回顶点（scripts/bms_reader.py 同源副本，已解码为游戏空间），
取整模型 AABB，交给 cms_writer 写 v2.2 盒体碰撞网格，可选 cms_reader 回读校验。

空间约定（重要）：read_bms 对 BMA 分支是 dx = sx / scale（bms_reader.py:290-293），
verts[i]["pos"] 已是游戏空间，不要再套 Ry180 / ÷game_scale —— 那是 FBX/GLB
路径 build_obj_data 才做的事。BMA 里没有 collision_* 对象信息，所以只出单盒。

证据锚点：cms-format.md（sub_81A890 / sub_819B40 / sub_819890 / sub_827770 /
sub_81A420 §1.2 2026-11-28 更正），bms_reader.py:290-293,323-324，
cms_writer.py:145-167（顶点记录第 4 u16 = nv-1-i，不可写 0）。

CLI:
    python -B lib/bma_to_cms.py model.bma [-o collision_model.cms] [--no-verify]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bms_reader import read_bms
from cms_reader import read_cms
from cms_writer import write_cms

CMS_VERSION = 0x00020002
CMS_LABEL = 0x4BD5


def default_output(bma_path: str) -> str:
    """默认输出 = BMA 同目录的 collision_<stem>.cms（命中引擎命名约定）。"""
    p = Path(bma_path)
    return str(p.with_name("collision_" + p.stem + ".cms"))


def aabb_from_bma(path: str):
    """读 BMA → (lo, hi, 顶点数)。lo/hi 为 3 元组，游戏空间。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"BMA 文件不存在：{path}")
    mesh = read_bms(path)
    verts = mesh.get("verts") or []
    if not verts:
        raise ValueError("BMA 没有顶点，无法生成碰撞盒")
    xs = [float(v["pos"][0]) for v in verts]
    ys = [float(v["pos"][1]) for v in verts]
    zs = [float(v["pos"][2]) for v in verts]
    lo = (min(xs), min(ys), min(zs))
    hi = (max(xs), max(ys), max(zs))
    return lo, hi, len(verts)


def generate_cms(bma_path: str, out_path: str | None = None,
                 verify: bool = True) -> dict:
    """生成一个整模型碰撞盒；返回路径 / AABB / 顶点数 / 字节数 / 校验结果。"""
    lo, hi, count = aabb_from_bma(bma_path)
    out = str(out_path) if out_path else default_output(bma_path)
    if os.path.abspath(out) == os.path.abspath(str(bma_path)):
        raise ValueError("输出路径不能与 BMA 文件相同")

    write_cms(out, [(lo, hi)])
    result = {
        "bma": str(bma_path),
        "output": out,
        "lo": lo,
        "hi": hi,
        "verts": count,
        "bytes": os.path.getsize(out),
        "verified": False,
        "version": CMS_VERSION,
        "label": CMS_LABEL,
        "parts": 1,
    }

    if verify:
        # read_cms 自身校验 label 与 EOF==len；这里再核对版本/part 数/bounds，
        # 确认写端产物就是 spec 里的 v2.2 单盒布局。
        d = read_cms(out)
        if d["version"] != CMS_VERSION:
            raise ValueError(f"版本不符：0x{d['version']:08X}")
        if d["num_parts"] != 1:
            raise ValueError(f"part 数不符：{d['num_parts']} != 1")
        # 顶点记录第 4 个 u16 是 sub_81A420 的组数/循环上界，必须倒序计数；
        # cms-format.md §1.2（2026-11-28 更正），IDA C 2776770/2776801-2776822。
        for part in d["parts"]:
            nv = part["num_verts"]
            want_w = list(range(nv - 1, -1, -1))
            got_w = [r[3] for r in part["records"]]
            if got_w != want_w:
                raise ValueError(f"顶点记录第 4 字段非倒序计数：{got_w} != {want_w}")
        for got, want in zip(d["bounds_min"][:3], lo):
            if abs(got - want) > 1e-4:
                raise ValueError(f"bounds_min 不符：{got} != {want}")
        for got, want in zip(d["bounds_max"][:3], hi):
            if abs(got - want) > 1e-4:
                raise ValueError(f"bounds_max 不符：{got} != {want}")
        result["verified"] = True
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a KB:CW .cms collision box from an existing .bma")
    parser.add_argument("bma", help="Input .bma file")
    parser.add_argument("-o", "--output",
                        help="Output .cms (default: collision_<bma_stem>.cms next to the BMA)")
    parser.add_argument("--no-verify", action="store_true",
                        help="Skip cms_reader read-back verification")
    args = parser.parse_args(argv)
    try:
        r = generate_cms(args.bma, args.output, verify=not args.no_verify)
    except Exception as e:
        print(f"[error] {e}", file=sys.stderr)
        return 1
    print(f"[ok] {r['output']} ({r['bytes']} bytes, {r['verts']} verts, "
          f"verified={r['verified']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
