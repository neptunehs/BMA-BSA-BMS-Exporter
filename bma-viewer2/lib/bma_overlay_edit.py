#!/usr/bin/env python3
"""BMA 自发光覆盖层（overlay）——几何复制 + 原生 `k_diffuselumi` 加色层。

由来（**游戏内已验证**，2026-10-22 Celestial）：
`kb-unsupported-features.md` §16 / `homm7/spec/psk-to-kb.md` §15。
源材质 diffuse RGB 全 0、颜色只在 `_emis` 里时，直接拿 emis 顶替 diffuse 会被
场景光照再乘一次（变暗）。做法是给同一块几何多画一遍：

    1. 复制整块顶点（顶点数 +N），位置沿法线外扩 `--offset`
       （默认 auto = 0.002×模型对角线，下限 2 个 s16 步，见
       `homm-olden-era/spec/material-policy.md` §17）；
    2. 复制目标材质的三角形索引，顶点索引统一 +N；
    3. 每个源 group 复制一份，`mat_id` 指向新的 overlay 材质；
    4. overlay 材质 = `k_diffuselumi`：texDiffuse=base `_diff`、
       texLumiMap=源 `_emis`、`cDiffuse=(0,0,0,1)`、`cLuminosity=(1,1,1,1)`、
       blend=1（加色）、flags=0x7（双面 + 不写深度），57B 固定头沿用 base。

为什么要外扩：pass0 的 `ZFUNC=LESS` 会让与 base
同深度的覆盖层整块被深度测试拒绝（首版全黑的根因，§16.1）。

架构决定（2026-10-22，用户授权"你决定"）
--------------------------------------------
* **材质半**在 `tools/bma_viewer/lib/bma_material_edit.py::make_overlay_block()`
  —— 材质块语义只应该有一个实现。
* **几何/文件半在本文件** —— 它要改 `MeshFragmentsSkinned` / `MeshVerticesSkinned`
  / `MeshIndices` 三段并重排偏移，不属于"只替换材质段"的材质编辑器。
* 本工具**只支持 v6 BMA（`bma_writer` 的输出代）**：v7/v8 的 group `vert_off`
  与索引基准语义尚未在覆盖层路径验证；v6 是 Celestial 游戏内验证所用的代。
* 不做 `.atom` / 游戏目录写入；输入输出都显式给路径。

格式依据：
* group 条目（v6, skinned，36 B）：vfmt / mat_id / idx_off / idx_sz /
  bones_per_vert / bone_remap[16]（`bma-format.md`「Groups」+ `bms_reader.py`）。
* 顶点 stride：VFMT 1/3/5/7 = 16/24/24/32；pos = 3×s16 + 2B scale，
  normal = u32 @+8（`bms_reader.unpack_normal`）。
* 索引是 16 位**全局**顶点索引；v6 的 group 没有 `vert_off`，所以追加的
  索引只要写成 `old_index + N` 就能指向第二份顶点（`bma_writer.py:1258-1264`
  同样是 v6 + 绝对索引）。

用法：
    python -B tools/bma_overlay_edit.py INPUT.bma --out OUT.bma \\
        --overlay 1=Celestial_wing_emis.dds [--overlay 0=...] \\
        [--offset 0.001] [--offset-frac 0.002] [--manifest M.json] \\
        [--dry-run] [--force]

注意：输出只完成**离线结构校验**（解析 + 计数 + 增量几何），没有游戏内验证；
manifest 固定写 `game_validation=not_run`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE / "bma_viewer", _HERE / "bma_viewer" / "lib",
           _HERE.parent / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bma_material_edit as me  # noqa: E402

LABEL_FRAGMENTS = me.LABEL_MESH_FRAGMENTS_SKINNED
LABEL_VERTICES = me.label_hash("MeshVerticesSkinned")
LABEL_INDICES = me.label_hash("MeshIndices")
VFMT_STRIDE = {1: 16, 3: 24, 5: 24, 7: 32}

#: 覆盖层外扩量 = 该比例 × 模型 s16 bbox 对角线（模型单位）。
#: 绝对常数在小模型上等于形态学膨胀（medusa_upg diag 0.443 → 0.01 是 2.26%，
#: 触须半径才 0.002–0.003，整束细管被膨胀成粘连宽面）；在大模型上又小于 1 个
#: s16 步长。取值与实测见 homm-olden-era/spec/material-policy.md §17。
OFFSET_FRAC = 0.002
#: 下限：至少 2 个 s16 量化步，否则 `ZFUNC=LESS` 会把整块覆盖层拒掉。
OFFSET_MIN_STEPS = 2
# 索引段之后可能出现的 section label（按文件顺序取最近的一个作为 tail 起点）。
_TAIL_LABELS = tuple(
    (me.label_hash(n), n)
    for n in ("MeshBoneBoxes", "AttachPoints", "StaticSpheres", "CoveringBoxes",
              "ShadowGeometry", "ShadowIndexBuffer", "ShadowVertexBuffer",
              "ShadowFragments")
)
V6 = 0x00040006


class OverlayError(Exception):
    """输入不支持 / 结构校验失败。"""


# ── 基础解析 ─────────────────────────────────────────────────────────

def _label_bytes(label: int) -> bytes:
    return struct.pack("<I", label)


def _find_label(data: bytes, label: int, start: int = 0, what: str = "") -> int:
    off = data.find(_label_bytes(label), start)
    if off < 0:
        raise OverlayError(f"找不到 {what or hex(label)} 标签")
    return off


def _find_tail(data: bytes, start: int) -> int:
    best = None
    for label, _name in _TAIL_LABELS:
        off = data.find(_label_bytes(label), start)
        if off >= 0 and (best is None or off < best):
            best = off
    if best is None:
        raise OverlayError("索引段之后找不到已知的 tail 标签")
    return best


def unpack_normal(dw: int):
    return (((dw >> 16) & 0xFF) / 127.5 - 1.0,
            ((dw >> 8) & 0xFF) / 127.5 - 1.0,
            (dw & 0xFF) / 127.5 - 1.0)


def _to_s16(v: int) -> int:
    return v - 0x10000 if v >= 0x8000 else v


def _clamp_s16(v: int) -> int:
    return max(-0x8000, min(0x7FFF, int(v)))


def model_extent(data: bytes, geom: dict) -> dict:
    """顶点位置换算成模型单位后的 bbox 对角线 / 每顶点缩放中位数。

    位置是 s16、按每顶点 `ps`（0 用 `mainscale`）缩放，所以模型单位 = s16 / ps。
    外扩量必须用这个尺度，不能拿 s16 或绝对单位当尺度（§17）。
    """
    stride = geom["stride"]
    n = geom["vertex_count"]
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    scales = []
    for i in range(n):
        off = geom["vert_data"] + i * stride
        px, py, pz, ps = struct.unpack_from("<HHHH", data, off)
        scale = ps if ps else geom["mainscale"]
        scales.append(scale)
        for axis, value in enumerate((_to_s16(px), _to_s16(py), _to_s16(pz))):
            unit = value / scale
            lo[axis] = min(lo[axis], unit)
            hi[axis] = max(hi[axis], unit)
    diag = math.dist([0.0, 0.0, 0.0], [hi[k] - lo[k] for k in range(3)])
    scales.sort()
    median = scales[len(scales) // 2] if scales else geom["mainscale"]
    return {"diag": diag, "median_scale": median}


def auto_offset(data: bytes, geom: dict, frac: float = OFFSET_FRAC) -> tuple:
    """按模型尺度算外扩量；返回 (offset, model_diag, source)。"""
    extent = model_extent(data, geom)
    diag = extent["diag"]
    floor = OFFSET_MIN_STEPS / (extent["median_scale"] or geom["mainscale"])
    offset = max(frac * diag, floor)
    return offset, diag, ("auto" if frac * diag >= floor else "auto-floor")


def parse_geometry(data: bytes) -> dict:
    """定位材质/group/顶点/索引/tail 段。只接受 v6 BMA。"""
    if len(data) < 32:
        raise OverlayError("文件过短")
    version = struct.unpack_from("<I", data, 0)[0]
    if version != V6:
        raise OverlayError(
            f"overlay 只支持 v6 BMA（0x{V6:08X}）；该文件是 0x{version:08X}。"
            f"v7/v8 的 group vert_off / 索引基准未在 overlay 路径验证")
    flags = struct.unpack_from("<I", data, 8)[0]
    mainscale = 512.0
    pos = 12
    if flags & 0x20000000:
        mainscale = struct.unpack_from("<f", data, pos)[0]
        pos += 4
    if struct.unpack_from("<I", data, pos)[0] != me.LABEL_SKELETON2:
        raise OverlayError("不是 BMA（MeshHeader 后不是 Skeleton2）")

    mc_off, mat_end = me._locate_material_section(data)
    mat_count = struct.unpack_from("<I", data, mc_off)[0]
    blocks = me._parse_blocks(data, mc_off + 4, mat_end, mat_count, version)

    frag = _find_label(data, LABEL_FRAGMENTS, 0, "MeshFragmentsSkinned")
    if frag != mat_end:
        raise OverlayError("MeshFragmentsSkinned 与材质段结束位置不一致")
    gc = struct.unpack_from("<I", data, frag + 4)[0]
    group_start = frag + 8
    group_end = group_start + gc * 36
    vert = _find_label(data, LABEL_VERTICES, group_end, "MeshVerticesSkinned")
    if group_end != vert:
        raise OverlayError(
            f"group 表结束 {group_end} 与顶点段 {vert} 不连续（v6 条目应为 36B）")
    vc = struct.unpack_from("<I", data, vert + 4)[0]
    groups = []
    p = group_start
    for _ in range(gc):
        vfmt, mat_id, idx_off, idx_sz, bpv = struct.unpack_from("<5I", data, p)
        remap = list(data[p + 20:p + 36])
        p += 36
        groups.append({"vfmt": vfmt, "mat_id": mat_id, "idx_off": idx_off,
                       "idx_sz": idx_sz, "bones_per_vert": bpv, "bone_remap": remap})
    if not groups:
        raise OverlayError("BMA 没有 group")
    vfmt = groups[0]["vfmt"]
    if any(g["vfmt"] != vfmt for g in groups):
        raise OverlayError("混合 VFMT 的 BMA：overlay 无法确定统一 stride")
    stride = VFMT_STRIDE.get(vfmt)
    if stride is None:
        raise OverlayError(f"未知 VFMT {vfmt}")
    vert_data = vert + 8
    idx = _find_label(data, LABEL_INDICES, vert_data + vc * stride,
                      "MeshIndices")
    if idx != vert_data + vc * stride:
        raise OverlayError("顶点段长度与 vertex_count×stride 不符")
    ic = struct.unpack_from("<I", data, idx + 4)[0]
    idx_data = idx + 8
    tail = _find_tail(data, idx_data)
    if idx_data + ic * 2 != tail:
        raise OverlayError(
            f"索引段长度与 index_count 不符（期望 {idx_data + ic * 2}，tail {tail}）")
    return {
        "version": version, "flags": flags, "mainscale": mainscale,
        "mat_count_off": mc_off, "mat_end": mat_end, "blocks": blocks,
        "frag": frag, "group_count": gc, "group_start": group_start,
        "group_end": group_end, "groups": groups, "vfmt": vfmt, "stride": stride,
        "vert": vert, "vertex_count": vc, "vert_data": vert_data,
        "idx": idx, "index_count": ic, "idx_data": idx_data, "tail": tail,
    }


def _read_indices(data: bytes, geom: dict):
    ic = geom["index_count"]
    return list(struct.unpack_from("<%dH" % ic, data, geom["idx_data"]))


# ── 覆盖层生成 ───────────────────────────────────────────────────────

def duplicate_vertices(data: bytes, geom: dict, offset: float) -> bytes:
    """整块复制顶点；副本位置沿法线外扩 *offset*（模型单位），其余字节不变。"""
    stride = geom["stride"]
    n = geom["vertex_count"]
    src = data[geom["vert_data"]:geom["vert_data"] + n * stride]
    dup = bytearray(src)
    for i in range(n):
        off = i * stride
        px, py, pz, ps = struct.unpack_from("<HHHH", dup, off)
        nx, ny, nz = unpack_normal(struct.unpack_from("<I", dup, off + 8)[0])
        scale = ps if ps else geom["mainscale"]
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        k = offset / ln
        sx = _to_s16(px) + round(nx * k * scale)
        sy = _to_s16(py) + round(ny * k * scale)
        sz = _to_s16(pz) + round(nz * k * scale)
        struct.pack_into("<hhh", dup, off, _clamp_s16(sx), _clamp_s16(sy),
                         _clamp_s16(sz))
    return bytes(dup)


def build_overlay(data: bytes, selections, offset=None,
                  lumi_gain: float = 1.0, overlay_diffuse=None,
                  offset_frac: float = OFFSET_FRAC):
    """返回 (新文件字节, manifest)。*selections* = [(材质下标, texLumiMap), ...]。

    *offset* 是覆盖层顶点沿法线外扩的距离（模型单位）。`None`（默认）= auto：
    `OFFSET_FRAC × 模型对角线`，下限 `OFFSET_MIN_STEPS` 个 s16 步（§17）。
    显式传值时按原样使用，只做 >0 校验。

    *lumi_gain* 写进覆盖层块 `cLuminosity` 的三个 RGB 分量（A 恒 1.0）。默认 1.0 是
    工具原有契约；KB 无 HDR/tonemap，源 emissive 0.8–1.0 在与受光 albedo 相加后容易
    整片裁到白色，需要按批次给一个统一的 pre-clip 增益（见 material-policy §11）。

    *overlay_diffuse* 覆盖层块的 `texDiffuse`（None = 沿用 base，即既有行为）。
    传一个全黑贴图时覆盖层只剩 `texLumiMap*c1` 一项——`k_diffuselumi` 的 PS 是
    `sat(texDiffuse*light) + texLumiMap*c1`，`cDiffuse=0` **不会**消掉 albedo 项，
    所以整身覆盖时沿用 base 会把受光 albedo 再叠加一遍（material-policy §12）。
    """
    if lumi_gain <= 0:
        raise OverlayError("--lumi-gain 必须 > 0")
    geom = parse_geometry(data)
    if offset is None:
        offset, model_diag, offset_source = auto_offset(data, geom, offset_frac)
    else:
        offset = float(offset)
        if offset <= 0:
            raise OverlayError("--offset 必须 > 0（ZFUNC=LESS 下同深度会被全部拒绝）")
        model_diag, offset_source = None, "explicit"
    blocks = geom["blocks"]
    n = geom["vertex_count"]
    if n * 2 > 0x10000:
        raise OverlayError(
            f"复制后顶点数 {n * 2} > 65535，16 位索引放不下")
    indices = _read_indices(data, geom)
    if indices and max(indices) >= n:
        raise OverlayError("源索引越界（>= vertex_count）")

    seen = set()
    overlay_blocks = []
    plan = []
    for mat_idx, tex_lumi in selections:
        if mat_idx in seen:
            raise OverlayError(f"材质 {mat_idx} 重复指定")
        seen.add(mat_idx)
        if not 0 <= mat_idx < len(blocks):
            raise OverlayError(f"材质下标 {mat_idx} 越界（共 {len(blocks)} 块）")
        base = blocks[mat_idx]
        try:
            ov = me.make_overlay_block(base, tex_lumi, geom["version"],
                                       tex_diffuse=overlay_diffuse)
        except ValueError as exc:
            raise OverlayError(f"材质 {mat_idx}: {exc}")
        if lumi_gain != 1.0:
            ov.set("cLuminosity", (float(lumi_gain), float(lumi_gain),
                                   float(lumi_gain), 1.0))
        src_groups = [gi for gi, g in enumerate(geom["groups"])
                      if g["mat_id"] == mat_idx and g["idx_sz"]]
        if not src_groups:
            raise OverlayError(f"材质 {mat_idx} 没有任何非空 group，无法生成覆盖层")
        new_idx = len(blocks) + len(overlay_blocks)
        overlay_blocks.append(ov)
        plan.append({"base_index": mat_idx, "new_index": new_idx,
                     "texDiffuse": ov.get_tex("texDiffuse"),
                     "texLumiMap": tex_lumi, "groups": src_groups,
                     "lumi_gain": lumi_gain,
                     "neutral_albedo": overlay_diffuse})

    new_blocks = list(blocks) + overlay_blocks
    mat_payload = (struct.pack("<I", len(new_blocks))
                   + b"".join(me.build_block(b, geom["version"]) for b in new_blocks))
    out = bytearray(data[:geom["mat_count_off"]] + mat_payload
                    + data[geom["mat_end"]:])
    delta = len(mat_payload) - (geom["mat_end"] - geom["mat_count_off"])
    frag = geom["frag"] + delta
    vert = geom["vert"] + delta
    idx = geom["idx"] + delta
    tail = geom["tail"] + delta

    # 新 group：按源 group 复制 palette / bones_per_vert，只换 mat_id 与索引区间。
    new_group_bytes = bytearray()
    extra_indices = []
    idx_cursor = geom["index_count"]
    for item in plan:
        for gi in item["groups"]:
            g = geom["groups"][gi]
            ids = indices[g["idx_off"]:g["idx_off"] + g["idx_sz"]]
            extra_indices.extend(v + n for v in ids)
            new_group_bytes += struct.pack(
                "<5I", g["vfmt"], item["new_index"], idx_cursor, g["idx_sz"],
                g["bones_per_vert"])
            new_group_bytes += bytes(g["bone_remap"])
            idx_cursor += g["idx_sz"]

    dup_vertices = duplicate_vertices(data, geom, offset)
    vert_sec = (out[vert:vert + 4]
                + struct.pack("<I", n * 2)
                + out[vert + 8:idx]          # 原顶点数据
                + dup_vertices)
    idx_sec = (out[idx:idx + 4]
               + struct.pack("<I", geom["index_count"] + len(extra_indices))
               + out[idx + 8:tail]           # 原索引数据
               + struct.pack("<%dH" % len(extra_indices), *extra_indices))
    head = (out[:frag + 4]
            + struct.pack("<I", geom["group_count"] + len(new_group_bytes) // 36)
            + out[frag + 8:vert]             # 原 group 表
            + bytes(new_group_bytes))
    result = bytes(head + vert_sec + idx_sec + out[tail:])

    manifest = {
        "schema": "kb-bma-overlay/1",
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "output_sha256": hashlib.sha256(result).hexdigest(),
        "version": "0x%08X" % geom["version"],
        "offset": offset,
        "offset_source": offset_source,
        "model_diag": model_diag,
        "offset_frac": offset_frac,
        "vfmt": geom["vfmt"],
        "materials": plan,
        "counts": {
            "materials": [len(blocks), len(new_blocks)],
            "groups": [geom["group_count"],
                       geom["group_count"] + len(new_group_bytes) // 36],
            "vertices": [n, n * 2],
            "indices": [geom["index_count"],
                        geom["index_count"] + len(extra_indices)],
        },
        "checks": {},
        "notes": [
            "overlay vertices are a whole-block copy offset along the vertex normal",
            "base groups/vertices/indices are byte-identical",
            "v6 only; v7/v8 vert_off/index-base semantics are not verified",
            "shadow sections (if any) are copied unchanged and still describe the base mesh",
        ],
        "game_validation": "not_run",
    }
    manifest["checks"] = validate_overlay(data, result, manifest, geom)
    return result, manifest


def validate_overlay(source: bytes, result: bytes, manifest: dict, geom_src=None) -> dict:
    """离线结构校验（不是游戏内验证）。"""
    checks = {}
    geom_src = geom_src or parse_geometry(source)
    geom_out = parse_geometry(result)
    n = geom_src["vertex_count"]
    new_groups = sum(len(item["groups"]) for item in manifest["materials"])
    checks["vertex_count_doubled"] = geom_out["vertex_count"] == n * 2
    checks["index_count"] = (geom_out["index_count"]
                             > geom_src["index_count"])
    checks["group_count"] = (geom_out["group_count"]
                             == geom_src["group_count"] + new_groups)
    # 原 group / 原索引 / 原顶点在前段必须逐字节不变。
    checks["base_groups_unchanged"] = (
        result[geom_out["group_start"]:
               geom_out["group_start"] + geom_src["group_count"] * 36]
        == source[geom_src["group_start"]:geom_src["group_end"]])
    src_idx_bytes = source[geom_src["idx_data"]:
                           geom_src["idx_data"] + geom_src["index_count"] * 2]
    checks["base_indices_unchanged"] = (
        result[geom_out["idx_data"]:
               geom_out["idx_data"] + len(src_idx_bytes)] == src_idx_bytes)
    stride = geom_src["stride"]
    src_vbytes = source[geom_src["vert_data"]:
                        geom_src["vert_data"] + n * stride]
    checks["base_vertices_unchanged"] = (
        result[geom_out["vert_data"]:
               geom_out["vert_data"] + len(src_vbytes)] == src_vbytes)
    # 覆盖层索引 = 源索引 + N。
    out_idx = list(struct.unpack_from("<%dH" % geom_out["index_count"],
                                      result, geom_out["idx_data"]))
    pos = geom_src["index_count"]
    idx_ok = True
    for item in manifest["materials"]:
        for gi in item["groups"]:
            g = geom_src["groups"][gi]
            want = [v + n for v in struct.unpack_from(
                "<%dH" % g["idx_sz"], source, geom_src["idx_data"] + g["idx_off"] * 2)]
            if out_idx[pos:pos + g["idx_sz"]] != want:
                idx_ok = False
            pos += g["idx_sz"]
    checks["overlay_indices_rebased"] = idx_ok and pos == len(out_idx)
    # 覆盖层材质：族/贴图/blend/flags。
    blocks_out = geom_out["blocks"]
    mat_ok = True
    for item in manifest["materials"]:
        b = blocks_out[item["new_index"]]
        mat_ok &= (b.shader == me.SHADER_LUMI
                   and b.get_tex("texLumiMap") == item["texLumiMap"]
                   and b.get_tex("texDiffuse") == item["texDiffuse"]
                   and me.get_blend_mode(b.shader_params) == me.OVERLAY_BLEND_ADDITIVE
                   # 2026-11-19: flags = base.flags | 0x4，不能要求整值等于 7
                    and bool(me.get_material_flags(b.shader_params)
                             & me.OVERLAY_ZWRITE_BIT))
    checks["overlay_materials"] = mat_ok
    # 覆盖层顶点位置确有外扩（至少一个顶点不同）。
    dup = result[geom_out["vert_data"] + n * stride:
                 geom_out["vert_data"] + 2 * n * stride]
    src = source[geom_src["vert_data"]:geom_src["vert_data"] + n * stride]
    checks["vertices_offset"] = dup != src
    checks["tail_unchanged"] = (
        result[geom_out["tail"]:] == source[geom_src["tail"]:])
    failed = [k for k, v in checks.items() if not v]
    if failed:
        raise OverlayError("overlay 输出校验失败: " + ", ".join(failed))
    return checks


# ── CLI ─────────────────────────────────────────────────────────────

def _parse_selection(text: str):
    if "=" not in text:
        raise argparse.ArgumentTypeError("--overlay 需要 INDEX=TEXTURE，例如 1=wing_emis.dds")
    left, right = text.split("=", 1)
    try:
        idx = int(left, 0)
    except ValueError:
        raise argparse.ArgumentTypeError(f"材质下标不是整数: {left!r}")
    tex = right.strip()
    if not tex:
        raise argparse.ArgumentTypeError("texLumiMap 不能为空")
    return idx, tex


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--overlay", action="append", type=_parse_selection,
                    required=True, metavar="INDEX=LUMI.DDS")
    ap.add_argument("--offset", type=float, default=None,
                    help="沿法线外扩的模型单位；默认 auto = %.3f×模型对角线"
                         "（下限 2 个 s16 步，§17）" % OFFSET_FRAC)
    ap.add_argument("--offset-frac", type=float, default=OFFSET_FRAC,
                    help="auto 外扩比例（默认 %.3f×对角线，§17）" % OFFSET_FRAC)
    ap.add_argument("--lumi-gain", type=float, default=1.0,
                    help="覆盖层 cLuminosity 的 RGB 增益（默认 1.0；KB 无 HDR，"
                         "按批次用统一 pre-clip 增益，见 material-policy §11）")
    ap.add_argument("--overlay-diffuse", default=None, metavar="DDS",
                    help="覆盖层块 texDiffuse 改用它（整身覆盖时传全黑贴图，"
                         "避免把受光 albedo 再叠加一遍，见 material-policy §12）")
    ap.add_argument("--manifest", type=Path)
    ap.add_argument("--dry-run", action="store_true",
                    help="只校验并打印 manifest，不写文件")
    ap.add_argument("--force", action="store_true", help="允许覆盖已存在的 --out")
    args = ap.parse_args(argv)

    if not args.source.is_file():
        raise SystemExit(f"输入不存在: {args.source}")
    if args.out.resolve() == args.source.resolve():
        raise SystemExit("--out 不能与输入相同（本工具不做原地改写）")
    if args.out.exists() and not (args.dry_run or args.force):
        raise SystemExit(f"输出已存在: {args.out}（加 --force 覆盖）")
    data = args.source.read_bytes()
    result, manifest = build_overlay(data, args.overlay, args.offset,
                                     lumi_gain=args.lumi_gain,
                                     overlay_diffuse=args.overlay_diffuse,
                                     offset_frac=args.offset_frac)
    manifest["source_path"] = str(args.source)
    manifest["output_path"] = str(args.out)
    manifest["source_size"] = len(data)
    manifest["output_size"] = len(result)

    if not args.dry_run:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(result)
    if args.manifest:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
    state = "validated (dry-run)" if args.dry_run else f"wrote {args.out}"
    print(f"{state}; sha256={manifest['output_sha256']}")
    print("offset: %.6f model units (%s, model_diag=%s, frac=%.4f)" % (
        manifest["offset"], manifest["offset_source"],
        "n/a" if manifest["model_diag"] is None
        else "%.4f" % manifest["model_diag"], manifest["offset_frac"]))
    print("counts:", manifest["counts"])
    for item in manifest["materials"]:
        print(f"  material {item['base_index']} -> {item['new_index']} "
              f"lumi={item['texLumiMap']} groups={item['groups']}")
    print("checks:", manifest["checks"])
    print("game_validation=not_run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
