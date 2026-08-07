#!/usr/bin/env python3
"""
obj-bms 材质段 round-trip 验证（开发期脚本，任务 08-03-gui-bms-edit）。

对 models/*.bms 逐个尝试 load_bms：
  - 能解析的（三族 + v6+ + 非模板格式）→ save 到内存/临时文件 → 对比
    材质段字节（[mat_count 字段之后 .. MeshFragmentsStatic 标签)）与
    非材质段字节是否与原件完全一致。
  - 不能解析的 → 记录拒绝原因分类。

用法：python verify_roundtrip.py [--tmp DIR]
"""
import argparse
import glob
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bms_material_edit import (
    LABEL_MESH_FRAGMENTS_STATIC,
    LABEL_MESH_FRAGMENTS_TILED,
    UnsupportedBmsError,
    load_bms,
)
from bms_writer import label_hash

LABEL_MESH_MATERIALS = label_hash("MeshMaterials")


def classify(path: str) -> tuple:
    """返回 (kind, detail) 或 (kind, blocks)。"""
    data = open(path, "rb").read()
    if len(data) < 12:
        return ("too_short", "")
    version = struct.unpack_from("<I", data, 0)[0]
    hdr = struct.unpack_from("<I", data, 4)[0]
    if hdr != label_hash("MeshHeader"):
        return ("no_header", "")
    if version < 0x00040006:
        return ("v5", f"0x{version:08X}")
    flags = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    if flags & 0x20000000:
        pos += 4
    sec = struct.unpack_from("<I", data, pos)[0]
    if sec != LABEL_MESH_MATERIALS:
        return ("no_materials_label", f"0x{sec:08X}")
    mat_count = struct.unpack_from("<I", data, pos + 4)[0]
    mat_data_off = pos + 8
    window = mat_data_off + mat_count * 1536 + 512
    window = min(window, len(data))
    end = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_STATIC), mat_data_off, window)
    if end < 0:
        end = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_TILED), mat_data_off, window)
    if end < 0:
        return ("no_frag_label", "")
    try:
        mats = load_bms(path)
    except UnsupportedBmsError as e:
        return ("unsupported", str(e))
    except Exception as e:
        return ("error", f"{type(e).__name__}: {e}")
    return ("ok", mats)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="models")
    ap.add_argument("--tmp", default=None)
    args = ap.parse_args()

    stats = {}
    ok_files = []
    for path in sorted(glob.glob(os.path.join(args.models, "*.bms"))):
        kind, detail = classify(path)
        stats.setdefault(kind, 0)
        stats[kind] += 1
        if kind == "ok":
            ok_files.append((os.path.basename(path), detail))

    print("=== 分类统计 ===")
    for k, v in sorted(stats.items()):
        print(f"  {k}: {v}")

    print(f"\n=== 解析成功 {len(ok_files)} 个：round-trip 字节对比 ===")
    tmpdir = args.tmp or tempfile.mkdtemp(prefix="bms_rt_")
    identical = 0
    differ = []
    for name, mats in ok_files:
        src = os.path.join(args.models, name)
        dst = os.path.join(tmpdir, name)
        try:
            mats.save(dst)
        except Exception as e:
            differ.append((name, f"save error: {e}"))
            continue
        orig = open(src, "rb").read()
        new = open(dst, "rb").read()
        if orig == new:
            identical += 1
        else:
            # 比较材质段区间
            mo = mats.mat_count_off
            me = mats.mat_end_off
            seg_ok = orig[mo:me] == new[mo:me]
            head_ok = orig[:mo] == new[:mo]
            tail_ok = orig[me:] == new[me:]
            differ.append((name, f"segment_same={seg_ok} head_same={head_ok} tail_same={tail_ok} "
                                 f"len {len(orig)} vs {len(new)}"))
    print(f"  完全一致（整文件字节相同）: {identical}/{len(ok_files)}")
    if differ:
        print("  不一致文件:")
        for name, d in differ[:30]:
            print(f"    {name}: {d}")
    print(f"  临时目录: {tmpdir}")


if __name__ == "__main__":
    main()
