#!/usr/bin/env python3
"""
BMS 材质块 patcher — 读 BMS → 解析材质段 → 修改 → 重写材质段写新 BMS。

材质段区间：
    MeshMaterials 标签 (0x0005535B) + mat_count + 条目块...
    ... 到 MeshFragmentsStatic 标签 (0x010C4ECB) 结束。

条目格式（BMS 材质块，v6+ key-value 结构）：
    [key_len:4] [key:N] [NUL:1] [vt:4] [data]
    vt=0: 57B shader blob（带 vt=0 字段，整块 61B）
    vt=2: 4B float32（fShadowTransp）
    vt=4: 16B 4×float32（cLuminosity / cDiffuse / cSpecular / cEnv）
    vt=5: tgDiffuse / tgSpecular blob —— 尺寸按版本：v6=80B、v7=20B、v8=32B
    vt=6: [data_len:4] [path:N] [NUL:1]（texDiffuse / texSpecular / texEnv）

版本差异（v6 / v7+）：
    - v7/v8（version ≥ 0x00040007）在 shader type-0 块的 57B params 之后紧跟
      u32 ``v21`` = 后续 key-value 参数条数（如 altar_hollow.bms v7 实测
      v21=5：texDiffuse/cLuminosity/cDiffuse/fShadowTransp/tgDiffuse）。
      v6 无此字段。
    - v5（version ≤ 0x00040005）使用旧固定结构材质（30 个原版文件）——本模块
      明确拒绝，与模板格式/未知 shader 同路径。

本模块只替换材质段字节，其余（顶点/索引/tail）原样保留。
"""
from __future__ import annotations

import struct
import os
from typing import List, Optional, Tuple

from bms_writer import (
    _DEFAULT_SHADER_PARAMS,
    _DEFAULT_TG_BLOB,
    _TG_BLOB_V7,
    _TG_BLOB_V8,
    _write_mat_floats4,
    _write_mat_half,
    _write_mat_key,
    label_hash,
)

LABEL_MESH_HEADER = label_hash("MeshHeader")          # 0x0000A34B
LABEL_MESH_MATERIALS = label_hash("MeshMaterials")    # 0x0005535B
LABEL_MESH_FRAGMENTS_STATIC = label_hash("MeshFragmentsStatic")  # 0x010C4ECB
LABEL_MESH_FRAGMENTS_TILED = label_hash("MeshFragmentsTiled")    # 0x008A6ECB

SHADER_SPEC = "k_specularenvspecmask"
SHADER_DIFFUSE = "k_diffuse"
# 原版 BMS 里还存在同结构的别名 shader（引擎 shader 名表均收录）：
#   diffuse（无前缀，6 条结构同 k_diffuse）——720 个原版文件用此 key。
# 读取时按别名识别为同一族，写入时保留原 key 名（不强制改成 k_diffuse）。
SHADER_SPEC_KEYS = {SHADER_SPEC}
SHADER_DIFFUSE_KEYS = {SHADER_DIFFUSE, "diffuse"}

# 默认值（与 bms_writer._build_material_block 一致）
_DEF_LUMINOSITY_SPEC = (0.0, 0.0, 0.0, 1.0)
_DEF_LUMINOSITY_DIFF = (1.0, 1.0, 1.0, 1.0)
_DEF_DIFFUSE = (1.0, 1.0, 1.0, 1.0)
_DEF_SPECULAR = (0.6, 0.6, 0.6, 0.6)
_DEF_ENV = (0.988, 0.988, 0.988, 1.0)
_DEF_TEX_ENV = "cubenv_glass.dds"

# 各版本 type-5 blob（tgDiffuse/tgSpecular）
_TG_BY_VERSION = {
    0x00040006: _DEFAULT_TG_BLOB,   # v6 → 80B
    0x00040007: _TG_BLOB_V7,        # v7 → 20B
    0x00040008: _TG_BLOB_V8,        # v8 → 32B
}
_TG_SIZE_BY_VERSION = {
    0x00040006: 80,
    0x00040007: 20,
    0x00040008: 32,
}


class UnsupportedBmsError(Exception):
    """BMS 没有可编辑的材质块 / shader 未知 / 模板格式 / v5 旧格式。"""


def _tg_size(version: int) -> int:
    """type-5 值尺寸（按版本门控）。"""
    if version >= 0x00040008:
        return 32
    if version >= 0x00040007:
        return 20
    return 80


class MaterialBlock:
    """单个材质块（对应原版一个 k_specularenvspecmask / k_diffuse 条目流）。"""

    def __init__(self, shader: str, shader_params: bytes,
                 entries: Optional[dict] = None):
        self.shader = shader
        self.shader_params = shader_params  # 57B
        self.entries: dict = entries if entries is not None else {}

    # ── 便捷访问器 ─────────────────────────────────────────────────────
    @property
    def shader_family(self) -> str:
        """'spec' 或 'diffuse'（按结构族判定，别名归一）。"""
        if self.shader in SHADER_SPEC_KEYS:
            return "spec"
        return "diffuse"

    def get(self, key, default=None):
        return self.entries.get(key, default)

    def set(self, key, value):
        self.entries[key] = value

    def get_tex(self, key) -> str:
        return self.entries.get(key, "") or ""

    def get_floats4(self, key, default) -> Tuple[float, float, float, float]:
        v = self.entries.get(key)
        if isinstance(v, (tuple, list)) and len(v) == 4:
            return tuple(float(x) for x in v)
        return tuple(float(x) for x in default)

    def get_float(self, key, default: float) -> float:
        v = self.entries.get(key)
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    def get_tg(self, key, version: int) -> bytes:
        v = self.entries.get(key)
        if isinstance(v, (bytes, bytearray)):
            return bytes(v)
        return _tg_default(version)

    # ── shader 切换 ────────────────────────────────────────────────────
    def with_shader(self, shader: str) -> "MaterialBlock":
        """返回切换到 *shader*（目标 key）的新块。

        - 目标 key 与当前同族时只替换 key 名（结构不变），shader_params **原样保留**
          （避免用默认模板重建导致 DWORD[0] 等关键值被改）。
        - 跨族转换时只保留目标族结构上存在的条目，shader_params 用目标 key 的
          默认模板，DWORD 9-12 从当前 params 保留（GUI 只编辑这 4 个 float）。
        - spec→diffuse：丢弃 texSpecular/texEnv/cSpecular/cEnv/tgSpecular。
        - diffuse→spec：用默认值补齐 texEnv/cSpecular/cEnv/tgSpecular。
        """
        target_family = ("spec" if shader in SHADER_SPEC_KEYS else "diffuse")
        new_entries = dict(self.entries)
        if target_family == "spec":
            if self.shader_family != "spec":
                # 跨族 diffuse→spec：补齐 spec 专属条目
                new_entries["texSpecular"] = new_entries.get("texSpecular", "")
                new_entries["texEnv"] = self.get_tex("texEnv") or _DEF_TEX_ENV
                if "cSpecular" not in new_entries:
                    new_entries["cSpecular"] = _DEF_SPECULAR
                if "cEnv" not in new_entries:
                    new_entries["cEnv"] = _DEF_ENV
                if "tgSpecular" not in new_entries:
                    new_entries["tgSpecular"] = self.get_tg("tgDiffuse", 0x00040006)
        else:  # target diffuse
            if self.shader_family != "diffuse":
                for k in ("texSpecular", "texEnv", "cSpecular", "cEnv", "tgSpecular"):
                    new_entries.pop(k, None)
        if target_family == self.shader_family:
            params = self.shader_params      # 同族：原样保留
        else:
            params = _params_for_shader(shader, self.shader_params)
        return MaterialBlock(shader, params, new_entries)

    # ── 序列化 ─────────────────────────────────────────────────────────
    def to_bytes(self, version: int) -> bytes:
        return build_block(self, version)


class BmsMaterials:
    """整个 BMS 的材质段视图（只读定位 + 保存时重写）。"""

    def __init__(self, path: str, data: bytes, version: int,
                 mat_count_off: int, mat_end_off: int,
                 blocks: List[MaterialBlock]):
        self.path = path
        self.data = data
        self.version = version
        self.mat_count_off = mat_count_off  # mat_count 字段偏移（MeshMaterials 标签之后）
        self.mat_end_off = mat_end_off      # MeshFragmentsStatic 标签偏移
        self.blocks = blocks

    @property
    def mat_count(self) -> int:
        return len(self.blocks)

    @property
    def shader_types(self) -> List[str]:
        return [b.shader for b in self.blocks]

    def save(self, out_path: str, blocks: Optional[List[MaterialBlock]] = None) -> bytes:
        """写新 BMS：只替换材质段字节，其余原样保留。"""
        blocks = self.blocks if blocks is None else blocks
        out = (self.data[:self.mat_count_off]
               + struct.pack("<I", len(blocks))
               + b"".join(build_block(b, self.version) for b in blocks)
               + self.data[self.mat_end_off:])
        # 2026-08-03 check 修复：目标目录不存在时自动创建（与 bms_writer.write_bms
        # 的 os.makedirs 行为一致），避免 verify_roundtrip --tmp 指向未创建目录时报
        # "[Errno 2] No such file or directory"。
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "wb") as fh:
            fh.write(out)
        return out


# ── 条目读写 ─────────────────────────────────────────────────────────


def _write_mat_str_l1(buf: bytearray, key: bytes, value: str) -> None:
    """写 type-6 字符串条目（路径字节用 latin-1 编码，保证字节级 round-trip）。"""
    encoded = value.encode("latin-1", errors="replace")
    _write_mat_key(buf, key, 6,
        struct.pack("<I", len(encoded)) + encoded + b"\x00")


def _read_entry_header(data: bytes, pos: int, end: int):
    """读条目头，不消费。返回 (key, vt, payload_off) 或 None（无有效条目）。"""
    if pos + 8 > end:
        return None
    key_len = struct.unpack_from("<I", data, pos)[0]
    if key_len == 0 or key_len > 256 or pos + 4 + key_len + 1 + 4 > end:
        return None
    key = data[pos + 4: pos + 4 + key_len].decode("utf-8", errors="replace")
    vt = struct.unpack_from("<I", data, pos + 4 + key_len + 1)[0]
    return key, vt, pos + 4 + key_len + 1 + 4


def _read_payload(data: bytes, off: int, vt: int, end: int, version: int):
    """读条目数据，返回 (value, next_pos)。"""
    if vt == 0:
        return data[off:off + 57], off + 57
    if vt == 2:
        return struct.unpack_from("<f", data, off)[0], off + 4
    if vt == 4:
        return tuple(struct.unpack_from("<4f", data, off)), off + 16
    if vt == 5:
        size = _tg_size(version)
        return data[off:off + size], off + size
    if vt == 6:
        data_len = struct.unpack_from("<I", data, off)[0]
        # latin-1 是字节↔字符双射：任意原始字节（含非 UTF-8，如原版
        # magic_altar_chaos.bms 的 0xF1）解码/再编码后字节不变，
        # 保证材质段 round-trip 字节一致。
        path = data[off + 4: off + 4 + data_len].decode("latin-1", errors="replace")
        return path, off + 4 + data_len + 1
    raise UnsupportedBmsError(
        f"不支持的 BMS：材质条目类型 vt={vt}（0x{vt:08X}）——"
        f"可能使用了旧版（v5 及更早）材质格式或模板格式")


def _parse_block(data: bytes, pos: int, end: int, version: int,
                 expect_v21: bool) -> Tuple[MaterialBlock, int]:
    """解析一个材质块。块必须以 shader type-0 条目开头。

    返回 (block, next_pos)。next_pos 指向下一块的 shader 条目（或段尾）。
    """
    header = _read_entry_header(data, pos, end)
    if header is None:
        raise UnsupportedBmsError("材质块开头不是有效条目")
    key, vt, payload_off = header
    if key not in (SHADER_SPEC_KEYS | SHADER_DIFFUSE_KEYS):
        raise UnsupportedBmsError(
            f"不支持的 BMS：材质块 shader 未知（key={key!r}, vt={vt}）")
    if vt != 0:
        # shader 键后第一字段不是 vt=0 → 模板格式（2nd name 非空）或旧版格式
        raise UnsupportedBmsError(
            f"不支持的 BMS：shader 键 {key!r} 后第一字段 vt={vt} 非 0 ——"
            f"模板格式（2nd name 非空）或旧版材质格式，不支持")
    shader = key
    params = data[payload_off:payload_off + 57]
    pos = payload_off + 57

    # v7/v8：shader params 后紧跟 v21 = 后续 key-value 参数条数
    v21 = None
    if expect_v21:
        v21 = struct.unpack_from("<I", data, pos)[0]
        pos += 4

    entries = {}
    if v21 is not None:
        # 按 v21 精确读取参数条数（防止跨条目流错位）
        for _ in range(v21):
            header = _read_entry_header(data, pos, end)
            if header is None:
                raise UnsupportedBmsError(
                    f"不支持的 BMS：v21={v21} 声明的参数条数与实际不符")
            nkey, nvt, npayload = header
            if nkey in (SHADER_SPEC_KEYS | SHADER_DIFFUSE_KEYS) and nvt == 0:
                raise UnsupportedBmsError(
                    f"不支持的 BMS：v21={v21} 声明的参数条数提前遇到新 shader 块")
            value, pos = _read_payload(data, npayload, nvt, end, version)
            entries[nkey] = value
    else:
        # v6：无 v21，读到下一 shader 块（type-0）或段尾为止
        while pos < end:
            header = _read_entry_header(data, pos, end)
            if header is None:
                break
            nkey, nvt, npayload = header
            if nvt == 0:
                break  # 下一块开始（无论 key 是否支持，交由 _parse_block 判定）
            value, pos = _read_payload(data, npayload, nvt, end, version)
            entries[nkey] = value
    return MaterialBlock(shader, params, entries), pos


def _parse_blocks(data: bytes, mat_data_off: int, mat_end_off: int,
                  mat_count: int, version: int) -> List[MaterialBlock]:
    blocks = []
    pos = mat_data_off
    expect_v21 = version >= 0x00040007
    for _ in range(mat_count):
        if pos >= mat_end_off:
            raise UnsupportedBmsError(
                f"不支持的 BMS：材质块数量与 mat_count({mat_count}) 不符"
                f"（块内存在未知 shader 变体或旧版格式）")
        block, pos = _parse_block(data, pos, mat_end_off, version, expect_v21)
        blocks.append(block)
    if pos != mat_end_off:
        raise UnsupportedBmsError(
            f"不支持的 BMS：材质块解析后残留 {mat_end_off - pos} 字节"
            f"（可能含未知 shader 变体或旧版格式）")
    return blocks


def _locate_material_section(data: bytes) -> Tuple[int, int]:
    """定位材质段。返回 (mat_count_off, mat_end_off)。

    BMS 无骨架：MeshHeader(flags, 可能 +mainscale) 后直接到 MeshMaterials 标签。
    mat_count_off = MeshMaterials 标签后的 mat_count 字段偏移。
    mat_end_off   = MeshFragmentsStatic 标签偏移（材质段结束；兼容 Tiled 探测）。
    """
    if len(data) < 12:
        raise UnsupportedBmsError("文件过短，不是有效 BMS")
    version = struct.unpack_from("<I", data, 0)[0]
    if version < 0x00040006:
        raise UnsupportedBmsError(
            f"不支持的 BMS：文件版本 0x{version:08X}（v5 及更早使用旧固定结构材质，"
            f"GUI 仅支持 v6+ 的 k_specularenvspecmask / k_diffuse / diffuse）")
    hdr = struct.unpack_from("<I", data, 4)[0]
    if hdr != LABEL_MESH_HEADER:
        raise UnsupportedBmsError("不是 BMS 文件（缺少 MeshHeader 标签）")
    flags = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    if flags & 0x20000000:
        pos += 4  # mainscale
    section_label = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if section_label != LABEL_MESH_MATERIALS:
        raise UnsupportedBmsError(
            f"不是 BMS 文件（MeshHeader 后未找到 MeshMaterials 标签，"
            f"section=0x{section_label:08X}）")

    mat_count = struct.unpack_from("<I", data, pos)[0]
    if mat_count == 0:
        raise UnsupportedBmsError("不支持的 BMS：材质数量为 0")
    mat_count_off = pos
    mat_data_off = pos + 4

    # 在材质段内找 MeshFragmentsStatic 标签（每块最大约 600B，留余量）
    window = mat_data_off + mat_count * 1536 + 512
    window = min(window, len(data))
    mat_end_off = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_STATIC),
                            mat_data_off, window)
    if mat_end_off < 0:
        mat_end_off = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_TILED),
                                mat_data_off, window)
    if mat_end_off < 0:
        raise UnsupportedBmsError("材质段后未找到 MeshFragmentsStatic 标签")
    return mat_count_off, mat_end_off


# ── 公共 API ─────────────────────────────────────────────────────────


def load_bms(path: str) -> BmsMaterials:
    """读 BMS，解析材质块。无材质块 / 未知 shader / 模板格式 / v5 → 抛 UnsupportedBmsError。"""
    with open(path, "rb") as fh:
        data = fh.read()
    mat_count_off, mat_end_off = _locate_material_section(data)
    mat_data_off = mat_count_off + 4
    mat_count = struct.unpack_from("<I", data, mat_count_off)[0]
    version = struct.unpack_from("<I", data, 0)[0]
    blocks = _parse_blocks(data, mat_data_off, mat_end_off, mat_count, version)
    return BmsMaterials(path, data, version, mat_count_off, mat_end_off, blocks)


def _params_for_shader(shader: str, base_params: Optional[bytes]) -> bytes:
    """目标 shader key 的默认 shader blob，DWORD 9-12（4 个 float）从 base_params 保留。

    BMS 的 k_diffuse 默认 shader 参数即 _DEFAULT_SHADER_PARAMS（57B，与
    bms_writer 的 k_diffuse 模板一致）；k_specularenvspecmask 同尺寸模板。
    DWORD 9-12 在 GUI 中按 big-endian f32 读写（见 get/set_shader_dword_floats）。
    """
    out = bytearray(_DEFAULT_SHADER_PARAMS)
    if base_params is not None and len(base_params) >= 52:
        out[36:52] = base_params[36:52]
    return bytes(out)


def _tg_default(version: int) -> bytes:
    """按版本返回默认 type-5 blob。"""
    if version >= 0x00040008:
        return _TG_BLOB_V8
    if version >= 0x00040007:
        return _TG_BLOB_V7
    return _DEFAULT_TG_BLOB


def default_block(shader: str, version: int = 0x00040006,
                  tex_diffuse: str = "") -> MaterialBlock:
    """用默认参数构造一个 shader 块（跨 shader 转换时的模板）。"""
    is_spec = shader in SHADER_SPEC_KEYS
    tg = _tg_default(version)
    entries = {
        "texDiffuse": tex_diffuse,
        "cLuminosity": _DEF_LUMINOSITY_SPEC if is_spec else _DEF_LUMINOSITY_DIFF,
        "cDiffuse": _DEF_DIFFUSE,
        "fShadowTransp": 1.0,
        "tgDiffuse": tg,
    }
    if is_spec:
        entries.update({
            "texSpecular": "",
            "texEnv": _DEF_TEX_ENV,
            "cSpecular": _DEF_SPECULAR,
            "cEnv": _DEF_ENV,
            "tgSpecular": tg,
        })
    return MaterialBlock(shader, _params_for_shader(shader, None), entries)


def build_block(block: MaterialBlock, version: int) -> bytes:
    """序列化单个材质块（固定条目顺序，v7/v8 写 v21=参数条数）。"""
    buf = bytearray()
    params = block.shader_params
    if block.shader in SHADER_SPEC_KEYS:
        _write_mat_key(buf, block.shader.encode(), 0, params)
        if version >= 0x00040007:
            buf.extend(struct.pack("<I", 10))  # v21 = 10 条参数
        _write_mat_str_l1(buf, b"texDiffuse", block.get_tex("texDiffuse"))
        _write_mat_str_l1(buf, b"texSpecular", block.get_tex("texSpecular"))
        _write_mat_str_l1(buf, b"texEnv", block.get_tex("texEnv") or _DEF_TEX_ENV)
        _write_mat_floats4(buf, b"cLuminosity",
                           *block.get_floats4("cLuminosity", _DEF_LUMINOSITY_SPEC))
        _write_mat_floats4(buf, b"cDiffuse",
                           *block.get_floats4("cDiffuse", _DEF_DIFFUSE))
        _write_mat_floats4(buf, b"cSpecular",
                           *block.get_floats4("cSpecular", _DEF_SPECULAR))
        _write_mat_floats4(buf, b"cEnv",
                           *block.get_floats4("cEnv", _DEF_ENV))
        _write_mat_half(buf, b"fShadowTransp",
                        block.get_float("fShadowTransp", 1.0))
        _write_mat_key(buf, b"tgDiffuse", 5, block.get_tg("tgDiffuse", version))
        _write_mat_key(buf, b"tgSpecular", 5, block.get_tg("tgSpecular", version))
    else:
        _write_mat_key(buf, block.shader.encode(), 0, params)
        if version >= 0x00040007:
            buf.extend(struct.pack("<I", 5))  # v21 = 5 条参数
        _write_mat_str_l1(buf, b"texDiffuse", block.get_tex("texDiffuse"))
        _write_mat_floats4(buf, b"cLuminosity",
                           *block.get_floats4("cLuminosity", _DEF_LUMINOSITY_DIFF))
        _write_mat_floats4(buf, b"cDiffuse",
                           *block.get_floats4("cDiffuse", _DEF_DIFFUSE))
        _write_mat_half(buf, b"fShadowTransp",
                        block.get_float("fShadowTransp", 1.0))
        _write_mat_key(buf, b"tgDiffuse", 5, block.get_tg("tgDiffuse", version))
    return bytes(buf)


def shader_dwords(params: bytes) -> List[str]:
    """shader blob 的 14 个 DWORD hex + trailing byte，仅供展示。"""
    out = []
    for i in range(14):
        out.append(f"{struct.unpack_from('<I', params, i * 4)[0]:08X}")
    out.append(f"{params[56]:02X}")
    return out


def get_shader_dword_floats(params: bytes) -> Tuple[float, float, float, float]:
    """DWORD 9-12 作为 float（按引擎读取约定 = **big-endian f32**）。

    shader blob 的 DWORD 9-12 按 big-endian f32 读取（与 BMA 同一约定，
    2026-08-01 实证更正）。
    """
    return tuple(struct.unpack_from(">f", params, 36 + i * 4)[0]
                 for i in range(4))


def set_shader_dword_floats(params: bytes,
                            floats: Tuple[float, float, float, float]) -> bytes:
    """把 DWORD 9-12 写为 big-endian f32，其余字节不变。"""
    out = bytearray(params)
    for i, v in enumerate(floats):
        struct.pack_into(">f", out, 36 + i * 4, float(v))
    return bytes(out)


def rewrite_bms(path: str, blocks: List[MaterialBlock],
                out_path: Optional[str] = None) -> str:
    """加载 BMS，重写材质块，写回。

    - out_path 为 None 时原文件覆盖（GUI 2 用另存，不走此路径）。
    - 返回输出路径。
    """
    mats = load_bms(path)
    if out_path is None:
        out_path = path
    mats.save(out_path, blocks)
    return out_path
