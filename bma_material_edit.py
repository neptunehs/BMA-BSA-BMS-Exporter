#!/usr/bin/env python3
"""
BMA 材质块 patcher — 读 BMA → 解析材质段 → 修改 → 重写材质段写新 BMA。

材质段区间：
    MeshMaterials 标签 (0x0005535B) + mat_count + 条目块...
    ... 到 MeshFragmentsSkinned 标签 (0x02238ECB) 结束。

条目格式（spec backend/bma-material-format.md）：
    [key_len:4] [key:N] [NUL:1] [vt:4] [data]
    vt=0: 57B shader blob（带 vt=0 字段，整块 61B）
    vt=2: 4B float32（fShadowTransp）
    vt=4: 16B 4×float32（cLuminosity / cDiffuse / cSpecular / cEnv）
    vt=5: 80B blob（tgDiffuse / tgSpecular）
    vt=6: [data_len:4] [path:N] [NUL:1]（texDiffuse / texSpecular / texEnv）

本模块只替换材质段字节，其余（骨架/顶点/索引/tail）原样保留。
"""
from __future__ import annotations

import struct
from typing import List, Optional, Tuple

from bma_writer import (
    _DEFAULT_KDiffuse_PARAMS,
    _DEFAULT_SHADER_PARAMS,
    _DEFAULT_TG_BLOB,
    _write_mat_floats4,
    _write_mat_half,
    _write_mat_key,
    _write_mat_str,
    label_hash,
)

LABEL_MESH_HEADER = label_hash("MeshHeader")          # 0x0000A34B
LABEL_SKELETON2 = label_hash("Skeleton2")             # 0x00001441
LABEL_MESH_MATERIALS = label_hash("MeshMaterials")    # 0x0005535B
LABEL_MESH_FRAGMENTS_SKINNED = label_hash("MeshFragmentsSkinned")  # 0x02238ECB

SHADER_SPEC = "k_specularenvspecmask"
SHADER_DIFFUSE = "k_diffuse"
# 原版文件里还存在同结构的别名 shader（引擎 shader 名表均收录）：
#   diffuse（无前缀，6 条结构同 k_diffuse）——168 个原版文件用此 key。
# 读取时按别名识别为同一族，写入时保留原 key 名（不强制改成 k_diffuse）。
SHADER_SPEC_KEYS = {SHADER_SPEC}
SHADER_DIFFUSE_KEYS = {SHADER_DIFFUSE, "diffuse"}

# 默认值（与 bma_writer._build_material_block / _build_k_diffuse_block 一致）
_DEF_LUMINOSITY_SPEC = (0.306, 0.306, 0.306, 1.0)
_DEF_LUMINOSITY_DIFF = (1.0, 1.0, 1.0, 1.0)
_DEF_DIFFUSE = (1.0, 1.0, 1.0, 1.0)
_DEF_SPECULAR = (0.6, 0.6, 0.6, 0.6)
_DEF_ENV = (0.988, 0.988, 0.988, 1.0)
_DEF_TEX_ENV = "cubenv_glass.dds"


class UnsupportedBmaError(Exception):
    """BMA 没有可编辑的材质块 / shader 未知。"""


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

    def get_tg(self, key) -> bytes:
        v = self.entries.get(key)
        return v if isinstance(v, bytes) and len(v) == 80 else _DEFAULT_TG_BLOB

    # ── shader 切换 ────────────────────────────────────────────────────
    def with_shader(self, shader: str) -> "MaterialBlock":
        """返回切换到 *shader*（目标 key）的新块。

        - 目标 key 与当前同族时只替换 key 名（结构不变），shader_params **原样保留**
          （避免用默认模板重建导致 DWORD[0]=0x8000→0xfb00 等关键值被改）。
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
                    new_entries["tgSpecular"] = self.get_tg("tgDiffuse")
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
    def to_bytes(self) -> bytes:
        return build_block(self)


class BmaMaterials:
    """整个 BMA 的材质段视图（只读定位 + 保存时重写）。"""

    def __init__(self, path: str, data: bytes, mat_count_off: int,
                 mat_end_off: int, blocks: List[MaterialBlock]):
        self.path = path
        self.data = data
        self.mat_count_off = mat_count_off  # mat_count 字段偏移（MeshMaterials 标签之后）
        self.mat_end_off = mat_end_off      # MeshFragmentsSkinned 标签偏移
        self.blocks = blocks

    @property
    def mat_count(self) -> int:
        return len(self.blocks)

    @property
    def shader_types(self) -> List[str]:
        return [b.shader for b in self.blocks]

    def save(self, out_path: str, blocks: Optional[List[MaterialBlock]] = None) -> bytes:
        """写新 BMA：只替换材质段字节，其余原样保留。"""
        blocks = self.blocks if blocks is None else blocks
        out = (self.data[:self.mat_count_off]
               + struct.pack("<I", len(blocks))
               + b"".join(build_block(b) for b in blocks)
               + self.data[self.mat_end_off:])
        with open(out_path, "wb") as fh:
            fh.write(out)
        return out


# ── 条目读写 ─────────────────────────────────────────────────────────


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


def _read_payload(data: bytes, off: int, vt: int, end: int):
    """读条目数据，返回 (value, next_pos)。"""
    if vt == 0:
        return data[off:off + 57], off + 57
    if vt == 2:
        return struct.unpack_from("<f", data, off)[0], off + 4
    if vt == 4:
        return tuple(struct.unpack_from("<4f", data, off)), off + 16
    if vt == 5:
        return data[off:off + 80], off + 80
    if vt == 6:
        data_len = struct.unpack_from("<I", data, off)[0]
        path = data[off + 4: off + 4 + data_len].decode("utf-8", errors="replace")
        return path, off + 4 + data_len + 1
    raise UnsupportedBmaError(
        f"不支持的 BMA：材质条目类型 vt={vt}（0x{vt:08X}）——"
        f"可能使用了旧版（v5 及更早）材质格式或未知 shader")


def _parse_block(data: bytes, pos: int, end: int) -> Tuple[MaterialBlock, int]:
    """解析一个材质块。块必须以 shader type-0 条目开头。

    返回 (block, next_pos)。next_pos 指向下一块的 shader 条目（或段尾）。
    """
    header = _read_entry_header(data, pos, end)
    if header is None:
        raise UnsupportedBmaError("材质块开头不是有效条目")
    key, vt, payload_off = header
    if key not in (SHADER_SPEC_KEYS | SHADER_DIFFUSE_KEYS) or vt != 0:
        raise UnsupportedBmaError(
            f"不支持的 BMA：材质块 shader 未知（key={key!r}, vt={vt}）")
    shader = key
    params = data[payload_off:payload_off + 57]
    pos = payload_off + 57

    entries = {}
    while pos < end:
        header = _read_entry_header(data, pos, end)
        if header is None:
            break
        nkey, nvt, npayload = header
        if nkey in (SHADER_SPEC_KEYS | SHADER_DIFFUSE_KEYS) and nvt == 0:
            break  # 下一块开始
        value, pos = _read_payload(data, npayload, nvt, end)
        entries[nkey] = value
    return MaterialBlock(shader, params, entries), pos


def _parse_blocks(data: bytes, mat_data_off: int, mat_end_off: int,
                  mat_count: int) -> List[MaterialBlock]:
    blocks = []
    pos = mat_data_off
    for _ in range(mat_count):
        if pos >= mat_end_off:
            raise UnsupportedBmaError(
                f"不支持的 BMA：材质块数量与 mat_count({mat_count}) 不符"
                f"（块内存在未知 shader 变体或旧版格式）")
        block, pos = _parse_block(data, pos, mat_end_off)
        blocks.append(block)
    return blocks


def _locate_material_section(data: bytes) -> Tuple[int, int]:
    """定位材质段。返回 (mat_count_off, mat_end_off)。

    mat_count_off = MeshMaterials 标签后的 mat_count 字段偏移。
    mat_end_off   = MeshFragmentsSkinned 标签偏移（材质段结束）。
    """
    if len(data) < 12:
        raise UnsupportedBmaError("文件过短，不是有效 BMA")
    version = struct.unpack_from("<I", data, 0)[0]
    if version < 0x00040006:
        raise UnsupportedBmaError(
            f"不支持的 BMA：文件版本 0x{version:08X}（v5 及更早使用旧材质格式，"
            f"GUI 仅支持 v6+ 的 k_specularenvspecmask / k_diffuse）")
    hdr = struct.unpack_from("<I", data, 4)[0]
    if hdr != LABEL_MESH_HEADER:
        raise UnsupportedBmaError("不是 BMA 文件（缺少 MeshHeader 标签）")
    flags = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    if flags & 0x20000000:
        pos += 4  # mainscale
    section_label = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if section_label == LABEL_SKELETON2:
        # BMA：解析骨架，直到 MeshMaterials
        skel_count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        for _ in range(skel_count):
            name_len = struct.unpack_from("<I", data, pos)[0]
            pos += 4 + name_len + 1 + 4 + 12 + 12 + 12 + 4 + 4 + 64
        mat_label = struct.unpack_from("<I", data, pos)[0]
        if mat_label != LABEL_MESH_MATERIALS:
            raise UnsupportedBmaError("骨架后未找到 MeshMaterials 标签")
        pos += 4
    elif section_label == LABEL_MESH_MATERIALS:
        pass  # BMS（无骨架）——材质段直接开始
    else:
        raise UnsupportedBmaError(f"未知段标签 0x{section_label:08X}")

    mat_count = struct.unpack_from("<I", data, pos)[0]
    if mat_count == 0:
        raise UnsupportedBmaError("不支持的 BMA：材质数量为 0")
    mat_count_off = pos
    mat_data_off = pos + 4

    # 在材质段内找 MeshFragmentsSkinned 标签（每块最大约 566B，留余量）
    window = mat_data_off + mat_count * 1536 + 512
    window = min(window, len(data))
    mat_end_off = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_SKINNED),
                            mat_data_off, window)
    if mat_end_off < 0:
        raise UnsupportedBmaError("材质段后未找到 MeshFragmentsSkinned 标签")
    return mat_count_off, mat_end_off


# ── 公共 API ─────────────────────────────────────────────────────────


def load_bma(path: str) -> BmaMaterials:
    """读 BMA，解析材质块。无材质块 / 未知 shader → 抛 UnsupportedBmaError。"""
    with open(path, "rb") as fh:
        data = fh.read()
    mat_count_off, mat_end_off = _locate_material_section(data)
    mat_data_off = mat_count_off + 4
    mat_count = struct.unpack_from("<I", data, mat_count_off)[0]
    blocks = _parse_blocks(data, mat_data_off, mat_end_off, mat_count)
    return BmaMaterials(path, data, mat_count_off, mat_end_off, blocks)


def _params_for_shader(shader: str, base_params: Optional[bytes]) -> bytes:
    """目标 shader key 的默认 shader blob，DWORD 9-12（4 个 float）从 base_params 保留。"""
    if shader in SHADER_SPEC_KEYS:
        out = bytearray(_DEFAULT_SHADER_PARAMS)
    else:
        out = bytearray(_DEFAULT_KDiffuse_PARAMS)
    if base_params is not None and len(base_params) >= 52:
        out[36:52] = base_params[36:52]
    return bytes(out)


def default_block(shader: str, tex_diffuse: str = "") -> MaterialBlock:
    """用默认参数构造一个 shader 块（跨 shader 转换时的模板）。"""
    is_spec = shader in SHADER_SPEC_KEYS
    entries = {
        "texDiffuse": tex_diffuse,
        "cLuminosity": _DEF_LUMINOSITY_SPEC if is_spec else _DEF_LUMINOSITY_DIFF,
        "cDiffuse": _DEF_DIFFUSE,
        "fShadowTransp": 1.0,
        "tgDiffuse": _DEFAULT_TG_BLOB,
    }
    if is_spec:
        entries.update({
            "texSpecular": "",
            "texEnv": _DEF_TEX_ENV,
            "cSpecular": _DEF_SPECULAR,
            "cEnv": _DEF_ENV,
            "tgSpecular": _DEFAULT_TG_BLOB,
        })
    return MaterialBlock(shader, _params_for_shader(shader, None), entries)


def build_block(block: MaterialBlock) -> bytes:
    """序列化单个材质块（固定条目顺序）。"""
    buf = bytearray()
    params = block.shader_params
    if block.shader in SHADER_SPEC_KEYS:
        _write_mat_key(buf, block.shader.encode(), 0, params)
        _write_mat_str(buf, b"texDiffuse", block.get_tex("texDiffuse"))
        _write_mat_str(buf, b"texSpecular", block.get_tex("texSpecular"))
        _write_mat_str(buf, b"texEnv", block.get_tex("texEnv") or _DEF_TEX_ENV)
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
        _write_mat_key(buf, b"tgDiffuse", 5, block.get_tg("tgDiffuse"))
        _write_mat_key(buf, b"tgSpecular", 5, block.get_tg("tgSpecular"))
    else:
        _write_mat_key(buf, block.shader.encode(), 0, params)
        _write_mat_str(buf, b"texDiffuse", block.get_tex("texDiffuse"))
        _write_mat_floats4(buf, b"cLuminosity",
                           *block.get_floats4("cLuminosity", _DEF_LUMINOSITY_DIFF))
        _write_mat_floats4(buf, b"cDiffuse",
                           *block.get_floats4("cDiffuse", _DEF_DIFFUSE))
        _write_mat_half(buf, b"fShadowTransp",
                        block.get_float("fShadowTransp", 1.0))
        _write_mat_key(buf, b"tgDiffuse", 5, block.get_tg("tgDiffuse"))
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

    【2026-08-01 实证更正】shader blob 的 DWORD 9-12 是引擎按 big-endian f32
    读取的（x86 引擎内部先读 LE u32 再字节交换）。证据：
    - demon/archdemon/archer/imp 及 pipeline 生成文件的 D10 字节 `3e000080`
      按 BE 读 = 0.125（spec 注解值 ✓）；LE 读 = -8.7e-44（无意义）。
    - D11 `3f000000` BE = 0.5 ✓；D12 `40000000` BE = 2.0 ✓。
    - D9 `3fcdcc4c` BE = 1.6078（spec 表格注解 "0.025" 有误，实际值 1.6078）。
    spec bma-material-format.md 的 DWORD 值列（0x4ccccd3f 等）是文件字节的
    LE u32 读数，float 注解列按 BE 读才自洽。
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


def rewrite_bma(path: str, blocks: List[MaterialBlock],
                out_path: Optional[str] = None) -> str:
    """加载 BMA，重写材质块，写回。

    - out_path 为 None 时原文件覆盖（GUI 2 用另存，不走此路径）。
    - 返回输出路径。
    """
    mats = load_bma(path)
    if out_path is None:
        out_path = path
    mats.save(out_path, blocks)
    return out_path
