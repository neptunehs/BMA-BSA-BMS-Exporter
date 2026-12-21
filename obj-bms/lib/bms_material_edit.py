#!/usr/bin/env python3
"""
BMS 材质块 patcher（**主 pipeline / scripts 主线**）— 读 BMS → 解析材质段 →
修改 → 重写材质段写新 BMS。

> 2026-10-23：主线在本文件。`gui/obj-bms/lib/` 是对外副本，
> 下的同名文件是旧的 2 族 GUI 副本，尚未同步；GUI 接入 22 族时再从本文件同步，
> 不要反向把 GUI 当主线。

材质段区间：
 MeshMaterials 标签 (0x0005535B) + mat_count + 条目块...
 ... 到 MeshFragmentsStatic / MeshFragmentsTiled 标签结束。

v6+ 条目格式（key-value + 可选的第二个 name）：
 [key_len:4] [key:N] [NUL:1] [name_len:4] [name:N] [NUL:1] [56B fixed body]
 [v21:4，仅 version ≥ 0x00040007] [参数...]

- `name_len` 是引擎的 `this+36` 第二个字符串（材质名，通常为空）。
  非空 name 是合法材质（例如 `bushdead01.bms` 的 `bushdead01`），**不是**
  旧注释里所说的“模板格式”。空 name 时 `[NUL][56B]` = 旧视角的 57B params。
- 57B 固定头按 `params = b"\\x00" + body` 归一化保存，便于复用 BMA 的
  偏移访问器；写回时再按 name 是否存在决定是否插入 name 字符串。

参数类型：
 vt=2: 4B float32（fShadowTransp / fHeightScale / …）
 vt=3: 16B 向量/常量（cColor / vCameraPos / vTex0 / vClipBounds / fogInfo …）
 vt=4: 16B 4×float32（cLuminosity / cDiffuse / cSpecular / cEnv）
 vt=5: tgDiffuse / tgSpecular / tgLumiMap / tgMixed blob —— 尺寸按版本：
       v6=80B、v7=20B、v8=32B
 vt=6: [data_len:4] [path:N] [NUL:1]（texDiffuse / texSpecular / texEnv /
       texLumiMap / texMixed / texBump / texNormal）

原生材质族（2026-10-23，`the material-family contract`）：
 引擎共 **22 个**材质模板（type id 22..43），各自声明了固定顺序、固定类型的
 参数表，见 `_FAMILY_PARAMS`。引擎按**模板下标**绑定值，所以读写都必须按
 模板顺序/类型。`diffuse` 是 `k_diffuse` 的别名（保留原 key 名）；
 `specular`（语料 1 个块）按 `k_specular` 的别名处理。
 `k_diffusemasklumi` 与 `k_diffuselumi` 参数同形而 PS 语义不同，作为独立族
 读写，不会被面板单选项静默改名。
 BMS 原版还残留 `specularenv`（= `k_specularenv` 别名）与 `diffuseenv`
 （7 条旧 BMS 表，见 `_LEGACY_FAMILY_PARAMS`）；它们不算 22 原生模板，
 但为原版文件 round-trip 保留。

版本差异（v6 / v7+）：
 - v7/v8（version ≥ 0x00040007）在 shader fixed body 之后紧跟 u32 `v21`
   = 后续参数条数（= 该族参数表长度）。v6 无此字段。
 - type-5 值尺寸版本门控：v6=80B、v7=20B、v8=32B。
 - v5（version ≤ 0x00040005）使用旧固定结构材质——本模块明确拒绝，
   与未知 shader / 截断 / 非法条目同路径。

本模块只替换材质段字节，其余（顶点/索引/tail）原样保留；
**不改变文件 version**（写回仍按原文件的版本号）。
"""
from __future__ import annotations

import struct
import os
from typing import List, Optional, Tuple

from bms_writer import (
    _DEFAULT_SHADER_PARAMS,
    _SPEC_SHADER_PARAMS,
    _DEFAULT_TG_BLOB,
    _TG_BLOB_V7,
    _TG_BLOB_V8,
    _write_mat_floats4,
    _write_mat_half,
    _write_mat_key,
    label_hash,
)

# ── 版本门控 ───────────────────────────────────────────────────────────
BMS_VERSION_V6 = 0x00040006
BMS_VERSION_V7 = 0x00040007
BMS_VERSION_V8 = 0x00040008

_TG_SIZE_BY_VERSION = {
    BMS_VERSION_V6: 80,
    BMS_VERSION_V7: 20,
    BMS_VERSION_V8: 32,
}
# 旧模块公开过的版本→blob 映射；保留给外部诊断脚本。
_TG_BY_VERSION = {
    BMS_VERSION_V6: _DEFAULT_TG_BLOB,
    BMS_VERSION_V7: _TG_BLOB_V7,
    BMS_VERSION_V8: _TG_BLOB_V8,
}

LABEL_MESH_HEADER = label_hash("MeshHeader")          # 0x0000A34B
LABEL_MESH_MATERIALS = label_hash("MeshMaterials")    # 0x0005535B
LABEL_MESH_FRAGMENTS_STATIC = label_hash("MeshFragmentsStatic")  # 0x010C4ECB
LABEL_MESH_FRAGMENTS_TILED = label_hash("MeshFragmentsTiled")    # 0x008A6ECB

SHADER_SPEC = "k_specularenvspecmask"
SHADER_DIFFUSE = "k_diffuse"
SHADER_LUMI = "k_diffuselumi"
SHADER_MASK_LUMI = "k_diffusemasklumi"

# 原版文件里还存在同结构的别名 shader（引擎 shader 名表均收录）：
#   diffuse（无前缀，625 个原版 BMS 块用此 key）——结构同 k_diffuse。
#   specular（1 个原版块）——结构同 k_specular。
# 读取时按别名识别为同一族，写入时保留原 key 名（不强制改成 k_*）。
SHADER_SPEC_KEYS = {SHADER_SPEC}
SHADER_DIFFUSE_KEYS = {SHADER_DIFFUSE, "diffuse"}
SHADER_LUMI_KEYS = {SHADER_LUMI}
SHADER_MASK_LUMI_KEYS = {SHADER_MASK_LUMI}

# ── 原生材质族参数表（the material-family contract，2026-10-21）──────────
#
# 来源：测试 exe `the game executable` SHA256 `3fb0d1c4…b1815f` 的模板机械枚举
# （`tools/material_matrix/scan_templates.py`，原始产物
# `the format notes`）。
# 每项 = (参数名, 模板 tag)。tag 就是盘上的 `vt`：2=float32、3=float4 向量、
# 4=float4、5=texgen blob、6=纹理路径；**读写长度一律按这张表**（引擎按模板
# 类型定长）。BMS 语料 2026-10-23 扫描：所有可解析块的 (key, vt) 序列与下表
# 逐项相同。
#
# 证据等级：file-declared（模板声明 + loader 读取路径）；除 k_diffuselumi
# 有 BMA 实机观测（the material-family contract）外，其余族的 VS/PS/绑定/
# 常量上传为 not_checked。
_FAMILY_PARAMS = {
    # id 22 / 23：decal 族；type 3 = float4 向量/常量（cColor/vCameraPos/fog*）
    "k_alphadecal": (
        ("texDiffuse", 6), ("cColor", 3), ("fHeightScale", 2),
        ("fShadowTransp", 2), ("vCameraPos", 3), ("fogCW", 3),
        ("fogCW2", 3), ("fogColor", 3), ("vTex0", 3),
    ),
    "k_alphadecalhf": (
        ("texDiffuse", 6), ("cColor", 3), ("fHeightScale", 2),
        ("fShadowTransp", 2), ("vCameraPos", 3), ("fogCW", 3),
        ("fogCW2", 3), ("fogColor", 3), ("vTex0", 3),
    ),
    # id 24 / 25：texMixed/texBump 族（BMS 语料见到 k_bumpspecular）
    "k_bumpomni": (
        ("texDiffuse", 6), ("texMixed", 6), ("texBump", 6), ("texSpecular", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgMixed", 5),
    ),
    "k_bumpspecular": (
        ("texDiffuse", 6), ("texMixed", 6), ("texBump", 6), ("texSpecular", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgMixed", 5),
    ),
    # id 26 / 32 / 43：5 参数 diffuse 结构
    "k_diffuse": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5),
    ),
    # id 27：diffuse + 矩形裁切 + landscape 混色
    "k_diffuseclip": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("vClipBounds", 3),
        ("vTex0", 3), ("texLandscape", 6),
    ),
    # id 28 / 29：lumi 同形、PS 语义不同；保持两个独立族
    "k_diffuselumi": (
        ("texDiffuse", 6), ("texLumiMap", 6), ("cLuminosity", 4),
        ("cDiffuse", 4), ("fShadowTransp", 2), ("tgDiffuse", 5),
        ("tgLumiMap", 5),
    ),
    "k_diffusemasklumi": (
        ("texDiffuse", 6), ("texLumiMap", 6), ("cLuminosity", 4),
        ("cDiffuse", 4), ("fShadowTransp", 2), ("tgDiffuse", 5),
        ("tgLumiMap", 5),
    ),
    # id 30：fShadowTransp 在最后（与其余 5 参数族不同）
    "k_diffuseomnibump": (
        ("texDiffuse", 6), ("texNormal", 6), ("cLuminosity", 4),
        ("cDiffuse", 4), ("cSpecular", 4), ("tgDiffuse", 5),
        ("tgMixed", 5), ("fShadowTransp", 2),
    ),
    # id 31：地形 28 参数
    "k_landscape": (
        ("texLayer0", 6), ("texLayer1", 6), ("texLayer2", 6),
        ("texLayer3", 6), ("texLayer4", 6), ("texLayer5", 6),
        ("texClouds", 6), ("texBump0", 6), ("texBump1", 6), ("texBump2", 6),
        ("texBump3", 6), ("texBump4", 6), ("texBump5", 6),
        ("fHeightScale", 2), ("fShadowTransp", 2), ("fCloudsIntensity", 2),
        ("vTex0", 3), ("vTex1", 3), ("vTex2", 3), ("vTex3", 3),
        ("vTex4", 3), ("vTex5", 3), ("vTexClouds", 3),
        ("vGeo1", 3), ("vGeo2", 3), ("vGeo3", 3), ("cSpecular", 3),
        ("fSpecularPower", 2),
    ),
    "k_levelsdiffuse": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5),
    ),
    # id 33：diffuse + vTex0 + texLandscape（编辑器仍按模板顺序读写）
    "k_levelsspecial": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("vTex0", 3),
        ("texLandscape", 6),
    ),
    # id 34 / 42：3 参数，无 cLuminosity / fShadowTransp
    "k_skyarena": (
        ("texDiffuse", 6), ("tgDiffuse", 5), ("cDiffuse", 4),
    ),
    "k_texture": (
        ("texDiffuse", 6), ("tgDiffuse", 5), ("cDiffuse", 4),
    ),
    # id 35：sky + fogInfo 向量
    "k_skydiffuse": (
        ("texDiffuse", 6), ("tgDiffuse", 5), ("cDiffuse", 4), ("fogInfo", 3),
    ),
    # id 36：solid 族（texLand 不是 texLandscape）
    "k_solid": (
        ("texDiffuse", 6), ("texLand", 6), ("cColor", 4),
        ("fHeightScale", 2), ("fShadowTransp", 2), ("vTex0", 3),
    ),
    # id 37：spec 但无 env
    "k_specular": (
        ("texDiffuse", 6), ("texSpecular", 6), ("cLuminosity", 4),
        ("cDiffuse", 4), ("cSpecular", 4), ("fShadowTransp", 2),
        ("tgDiffuse", 5), ("tgSpecular", 5),
    ),
    # id 38 / 40 / 41：10 参数 env+spec 结构
    "k_specularenv": (
        ("texDiffuse", 6), ("texSpecular", 6), ("texEnv", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4), ("cEnv", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgSpecular", 5),
    ),
    # id 39：唯一 4 纹理角色族（多 texEnvmask）
    "k_specularenvmask": (
        ("texDiffuse", 6), ("texSpecular", 6), ("texEnv", 6), ("texEnvmask", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4), ("cEnv", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgSpecular", 5),
    ),
    "k_specularenvspecmask": (
        ("texDiffuse", 6), ("texSpecular", 6), ("texEnv", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4), ("cEnv", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgSpecular", 5),
    ),
    "k_specularenvspecmask_uvanim": (
        ("texDiffuse", 6), ("texSpecular", 6), ("texEnv", 6),
        ("cLuminosity", 4), ("cDiffuse", 4), ("cSpecular", 4), ("cEnv", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("tgSpecular", 5),
    ),
    "k_treeleaf": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5),
    ),
}

# BMS 语料里还残留少量**旧 shader 名**（不在 BMA 的 22 个原生模板里）。
# `models/mana_fountain01.bms` 的 `diffuseenv` 块实测参数表为：
#   texDiffuse, texEnv, cLuminosity, cDiffuse, cEnv, fShadowTransp, tgDiffuse
# 这不是猜出来的 23 号原生族，而是 BMS 旧名的独立表；`specularenv` 则与
# `k_specularenv` 的 10 条参数逐项相同，按别名处理。
_LEGACY_FAMILY_PARAMS = {
    "diffuseenv": (
        ("texDiffuse", 6), ("texEnv", 6), ("cLuminosity", 4),
        ("cDiffuse", 4), ("cEnv", 4), ("fShadowTransp", 2),
        ("tgDiffuse", 5),
    ),
}

# shader key -> 参数表所属的规范族名。
_SHADER_ALIASES = {
    "diffuse": "k_diffuse",
    "specular": "k_specular",
    "specularenv": "k_specularenv",
}

SHADER_KNOWN_KEYS = (set(_FAMILY_PARAMS) | set(_LEGACY_FAMILY_PARAMS)
                     | set(_SHADER_ALIASES))

# 面板分组目标（不改 22 族能力；BMS GUI 当前只暴露 spec/diffuse，lumi 供库/后续 GUI）
_PANEL_TARGET_KEYS = {
    "spec": SHADER_SPEC,
    "diffuse": SHADER_DIFFUSE,
    "lumi": SHADER_LUMI,
}

# 默认值（与 bms_writer._build_material_block / _build_spec_material_block 一致）
_DEF_LUMINOSITY_SPEC = (0.0, 0.0, 0.0, 1.0)
_DEF_LUMINOSITY_DIFF = (1.0, 1.0, 1.0, 1.0)
_DEF_DIFFUSE = (1.0, 1.0, 1.0, 1.0)
_DEF_SPECULAR = (0.6, 0.6, 0.6, 0.6)
_DEF_ENV = (0.988, 0.988, 0.988, 1.0)
_DEF_TEX_ENV = "cubenv_glass.dds"


def _tg_size(version: int) -> int:
    """type-5 值尺寸（按版本门控）。"""
    if version >= BMS_VERSION_V8:
        return 32
    if version >= BMS_VERSION_V7:
        return 20
    return 80


def _mat_needs_v21(version: int) -> bool:
    """version ≥ 0x00040007 时 shader fixed body 后带 u32 v21。"""
    return version >= BMS_VERSION_V7


def _tg_default(version: int) -> bytes:
    """按版本返回默认 type-5 blob。"""
    if version >= BMS_VERSION_V8:
        return _TG_BLOB_V8
    if version >= BMS_VERSION_V7:
        return _TG_BLOB_V7
    return _DEFAULT_TG_BLOB


def family_of(shader: str) -> Optional[str]:
    """shader key → 规范族名（别名归一）；未知 key 返回 None。"""
    fam = _SHADER_ALIASES.get(shader, shader)
    if fam in _FAMILY_PARAMS or fam in _LEGACY_FAMILY_PARAMS:
        return fam
    return None


def family_params(shader: str):
    """该 shader 的有序参数表 ``((key, vt), ...)``；未知 shader 返回 None。"""
    fam = family_of(shader)
    if fam is None:
        return None
    return _FAMILY_PARAMS.get(fam) or _LEGACY_FAMILY_PARAMS.get(fam)


def family_keys(shader: str):
    """该 shader 参数表里的 key 集合（用于判断条目是否真的会落盘）。"""
    params = family_params(shader)
    return {k for k, _ in params} if params else set()


def _panel_family(shader: str) -> str:
    """粗粒度编辑组（库分组）：'spec' / 'diffuse' / 'lumi'。

    只看结构能力，不看 key 名：
    - 有 texLumiMap → lumi（含 k_diffusemasklumi，但它不会被改名）
    - 有 texSpecular + cSpecular → spec（k_specular / k_bump* / env 系）
    - 其余 → diffuse（k_diffuse / levels / treeleaf / skyarena / texture /
      k_diffuseomnibump）
    """
    keys = family_keys(shader)
    if "texLumiMap" in keys:
        return "lumi"
    if "texSpecular" in keys and "cSpecular" in keys:
        return "spec"
    return "diffuse"


def _is_env_spec_family(shader: str) -> bool:
    keys = family_keys(shader)
    return "texEnv" in keys and "cEnv" in keys


def _param_vt(shader: str, key: str):
    """该 shader 参数表里 key 的模板 tag；不属于该族返回 None。"""
    for k, vt in family_params(shader) or ():
        if k == key:
            return vt
    return None


def _coerce_value(key: str, vt: int, value, shader: str, version: int):
    """把跨族复制来的值规整成目标模板 tag 的表示，避免类型串族。"""
    if vt == 5:
        if isinstance(value, (bytes, bytearray)) and len(value) == _tg_size(version):
            return bytes(value)
        return _tg_default(version)
    if vt == 3:
        if isinstance(value, (bytes, bytearray)) and len(value) == 16:
            return bytes(value)
        if isinstance(value, (tuple, list)) and len(value) == 4:
            return struct.pack("<4f", *(float(x) for x in value))
        return _default_entry(key, shader, version)
    if vt == 4:
        if isinstance(value, (tuple, list)) and len(value) == 4:
            return tuple(float(x) for x in value)
        if isinstance(value, (bytes, bytearray)) and len(value) == 16:
            return struct.unpack("<4f", bytes(value))
        return _default_entry(key, shader, version)
    if vt == 2:
        try:
            return float(value)
        except (TypeError, ValueError):
            return _default_entry(key, shader, version)
    if vt == 6:
        if isinstance(value, str):
            return value
        return _default_entry(key, shader, version)
    return value


def _default_entry(key: str, shader: str, version: int):
    """单条参数的默认值（只在新建块 / 跨族补条目时使用）。

    按**模板 tag**（而非 key 名）决定默认值的类型：`cColor`/`cSpecular` 在
    decal/landscape 族是 type 3、在 solid/其它族是 type 4，不能按名字猜。
    """
    vt = _param_vt(shader, key)
    if vt == 3:
        # type 3 = 16B 向量/常量；语料里这些参数全为 0，逐字节保留安全。
        return b"\x00" * 16
    if vt == 5:
        return _tg_default(version)
    if vt == 2:
        # fShadowTransp 是 writer 既有默认 1.0；其余无已证默认，按 0.0。
        return 1.0 if key == "fShadowTransp" else 0.0
    if vt == 4:
        if key == "cLuminosity":
            return (_DEF_LUMINOSITY_SPEC
                    if _panel_family(shader) == "spec"
                    else _DEF_LUMINOSITY_DIFF)
        if key == "cDiffuse":
            return _DEF_DIFFUSE
        if key == "cSpecular":
            return _DEF_SPECULAR
        if key == "cEnv":
            return _DEF_ENV
        return (0.0, 0.0, 0.0, 0.0)
    if key == "texEnv":
        return _DEF_TEX_ENV
    return ""       # 其余 tex* 参数：不编造路径，由调用方填


class UnsupportedBmsError(Exception):
    """BMS 没有可编辑的材质块 / shader 未知 / v5 旧格式。"""


class MaterialBlock:
    """单个材质块（对应原版一个原生材质族条目流）。"""

    def __init__(self, shader: str, shader_params: bytes,
                 entries: Optional[dict] = None, name: str = ""):
        self.shader = shader
        self.shader_params = shader_params  # 57B（首字节 = 第二 name 的 NUL）
        self.entries: dict = entries if entries is not None else {}
        # 引擎 this+36 的第二个字符串；BMS 原版有 325 个文件/340 个块非空。
        self.name = name

    # ── 便捷访问器 ─────────────────────────────────────────────────────
    @property
    def native_family(self) -> Optional[str]:
        """规范族名（`k_diffuse` / `k_bumpspecular` / …）；未知 key 返回 None。"""
        return family_of(self.shader)

    @property
    def shader_family(self) -> str:
        """粗粒度编辑组：'spec' / 'diffuse' / 'lumi'（按结构能力判定）。

        注意它**不是**族名：`k_specular`/`k_bumpspecular` 归 'spec'，
        `k_diffusemasklumi` 归 'lumi'，但两者都不会被面板单选项改名。
        """
        return _panel_family(self.shader)

    def has_entry(self, key) -> bool:
        """该 key 是否属于本块的模板参数表（不属于 ⇒ build_block 不会写它）。"""
        return key in family_keys(self.shader)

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
        if isinstance(v, (bytes, bytearray)) and len(v) == 16:
            return struct.unpack("<4f", bytes(v))
        return tuple(float(x) for x in default)

    def get_float(self, key, default: float) -> float:
        v = self.entries.get(key)
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    def get_vec4(self, key, default=(0.0, 0.0, 0.0, 0.0)):
        """type-3 向量参数（存原始 16B；编辑后可存 4 元组）。"""
        v = self.entries.get(key)
        if isinstance(v, (bytes, bytearray)) and len(v) == 16:
            return struct.unpack("<4f", bytes(v))
        if isinstance(v, (tuple, list)) and len(v) == 4:
            return tuple(float(x) for x in v)
        return tuple(float(x) for x in default)

    def get_tg(self, key, version: int) -> bytes:
        """取 type-5 blob。尺寸必须与 version 匹配，否则回退该版本默认值。

        解析路径保证尺寸一致；这里防御的是“跨版本复用 entries”（例如把 v7 的
        block 字典传给 v8 的 build_block）——尺寸不符会让材质段位移 → 挂死。
        """
        v = self.entries.get(key)
        if isinstance(v, (bytes, bytearray)):
            blob = bytes(v)
            if len(blob) == _tg_size(version):
                return blob
        return _tg_default(version)

    def _infer_version(self) -> int:
        """从现有 type-5 blob 推断版本（旧 GUI 调 with_shader 不传 version）。"""
        for key in ("tgDiffuse", "tgSpecular", "tgLumiMap", "tgMixed"):
            v = self.entries.get(key)
            if isinstance(v, (bytes, bytearray)):
                n = len(v)
                if n == 32:
                    return BMS_VERSION_V8
                if n == 20:
                    return BMS_VERSION_V7
                if n == 80:
                    return BMS_VERSION_V6
        return BMS_VERSION_V6

    # ── shader 切换 ────────────────────────────────────────────────────
    def with_shader(self, shader: str, version: Optional[int] = None) -> "MaterialBlock":
        """返回切换到 shader（目标 key）的新块。

        结构完全由目标族的参数表决定（顺序 + vt），不再硬编码三族：

        - 同族（含别名改名）：条目原样保留，shader_params **原样保留**
          （避免用默认模板重建导致固定头字段被改）。
        - 跨族：只保留目标族参数表里存在的条目；缺的键用 `_default_entry`
          补（`texLumiMap` 缺省时复制本块 `tgDiffuse`）。不属于目标族
          的旧条目被丢弃（否则会留下 build_block 永不序列化的幽灵条目）。
        - 跨族时 shader_params 走 `_params_for_shader`（见其 docstring）。
        - type-5 blob 尺寸按 version 校验；尺寸不符回退该版本默认值。
        """
        target_params = family_params(shader)
        if target_params is None:
            raise UnsupportedBmsError(
                f"不支持的 BMS：未知材质族 {shader!r}"
                f"（现有 {len(_FAMILY_PARAMS)} 个原生族）")
        if version is None:
            version = self._infer_version()
        new_entries = {}
        for key, vt in target_params:
            if key in self.entries:
                new_entries[key] = _coerce_value(
                    key, vt, self.entries[key], shader, version)
            elif key == "tgLumiMap":
                tg_diff = self.entries.get("tgDiffuse")
                if (isinstance(tg_diff, (bytes, bytearray))
                        and len(tg_diff) == _tg_size(version)):
                    new_entries[key] = bytes(tg_diff)
                else:
                    new_entries[key] = _tg_default(version)
            else:
                new_entries[key] = _default_entry(key, shader, version)
        target_family = _panel_family(shader)
        if target_family == self.shader_family:
            params = self.shader_params      # 同组：原样保留
        else:
            params = _params_for_shader(shader, self.shader_params)
        return MaterialBlock(shader, params, new_entries, self.name)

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
        self.version = version          # 文件头 version（决定 v21 / tg 尺寸）
        self.mat_count_off = mat_count_off  # mat_count 字段偏移（MeshMaterials 标签之后）
        self.mat_end_off = mat_end_off      # MeshFragmentsStatic/Tiled 标签偏移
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
    """读参数条目头，不消费。返回 (key, vt, payload_off) 或 None。"""
    if pos + 8 > end:
        return None
    key_len = struct.unpack_from("<I", data, pos)[0]
    if key_len == 0 or key_len > 256 or pos + 4 + key_len + 1 + 4 > end:
        return None
    key = data[pos + 4: pos + 4 + key_len].decode("utf-8", errors="replace")
    vt = struct.unpack_from("<I", data, pos + 4 + key_len + 1)[0]
    return key, vt, pos + 4 + key_len + 1 + 4


def _read_shader_header(data: bytes, pos: int, end: int):
    """读 shader type-0 条目。

    BMS 的该条目在 key 之后是第二个 len-prefixed name（通常为空），然后是
    56B fixed body；返回 (key, name, params57, next_pos)。params57 =
    ``b"\\x00" + body``，与旧的 57B 视图兼容。
    """
    header = _read_entry_header(data, pos, end)
    if header is None:
        raise UnsupportedBmsError("材质块开头不是有效条目")
    key, name_len, name_off = header
    if name_len > 4096:
        raise UnsupportedBmsError(
            f"不支持的 BMS：shader 键 {key!r} 的第二个 name 长度异常"
            f"（{name_len}）")
    if name_off + name_len + 1 > end:
        raise UnsupportedBmsError(
            f"不支持的 BMS：shader 键 {key!r} 的第二个 name 被截断")
    name = data[name_off:name_off + name_len].decode("latin-1", errors="replace")
    body_off = name_off + name_len + 1
    if body_off + 56 > end:
        raise UnsupportedBmsError(
            f"不支持的 BMS：shader 键 {key!r} 的 56B fixed body 被截断")
    body = data[body_off:body_off + 56]
    return key, name, b"\x00" + body, body_off + 56


def _read_payload(data: bytes, off: int, vt: int, end: int, version: int):
    """读参数数据，返回 (value, next_pos)。"""
    def need(n):
        if off + n > end:
            raise UnsupportedBmsError(
                f"不支持的 BMS：材质条目载荷被截断（offset {off}, 需要 {n} B,"
                f" 材质段止于 {end}）")

    if vt == 2:
        need(4)
        return struct.unpack_from("<f", data, off)[0], off + 4
    if vt == 3:
        # type 3 = 16B 向量/常量；存原始字节，未编辑时逐字节回写。
        need(16)
        return data[off:off + 16], off + 16
    if vt == 4:
        need(16)
        return tuple(struct.unpack_from("<4f", data, off)), off + 16
    if vt == 5:
        size = _tg_size(version)
        need(size)
        return data[off:off + size], off + size
    if vt == 6:
        need(4)
        data_len = struct.unpack_from("<I", data, off)[0]
        # latin-1 是字节↔字符双射：任意原始字节解码/再编码后字节不变。
        need(4 + data_len + 1)
        path = data[off + 4: off + 4 + data_len].decode("latin-1", errors="replace")
        return path, off + 4 + data_len + 1
    raise UnsupportedBmsError(
        f"不支持的 BMS：材质条目类型 vt={vt}（0x{vt:08X}）——"
        f"可能使用了旧版（v5 及更早）材质格式、非法 payload 或未知 shader")


def _parse_block(data: bytes, pos: int, end: int,
                 version: int) -> Tuple[MaterialBlock, int]:
    """解析一个材质块（模板驱动）。块必须以 shader type-0 条目开头。

    引擎按材质模板的参数表下标绑定值，所以这里严格按
    `_FAMILY_PARAMS[族]` 的顺序和 vt 读满该族参数条数：
      - 键名/类型/顺序与模板不符 → 拒绝（写回会把整个材质流写错位）；
      - v7/v8 的 v21 必须等于该族参数条数（纯计数，写错=位移）；
      - v6 无 v21，条数直接由模板决定。
    """
    key, name, params, pos = _read_shader_header(data, pos, end)
    params_table = family_params(key)
    if params_table is None:
        raise UnsupportedBmsError(
            f"不支持的 BMS：材质块 shader 未知（key={key!r}）——"
            f"仅支持 {len(_FAMILY_PARAMS)} 个原生族"
            f"（含别名 diffuse/specular）及 BMS 旧名 diffuseenv/specularenv；"
            f"v5 自动拒绝")
    shader = key

    if _mat_needs_v21(version):
        if pos + 4 > end:
            raise UnsupportedBmsError(
                f"不支持的 BMS：version 0x{version:08X} 需要 v21 字段，"
                f"但材质段在 offset {pos} 处已结束")
        v21 = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if v21 != len(params_table):
            raise UnsupportedBmsError(
                f"不支持的 BMS：v21={v21} 与 {shader} 的模板参数条数"
                f"({len(params_table)}) 不符——写回会位移整条材质流")

    entries = {}
    for expected_key, expected_vt in params_table:
        header = _read_entry_header(data, pos, end)
        if header is None:
            raise UnsupportedBmsError(
                f"不支持的 BMS：{shader} 的参数表未读满（offset {pos} 处无有效条目）")
        nkey, nvt, npayload = header
        if nkey != expected_key or nvt != expected_vt:
            raise UnsupportedBmsError(
                f"不支持的 BMS：{shader} 的第 {len(entries) + 1} 条参数应为"
                f" {expected_key}(vt={expected_vt})，实际 {nkey!r}(vt={nvt})"
                f"——条目顺序/类型与模板不一致")
        value, pos = _read_payload(data, npayload, expected_vt, end, version)
        entries[expected_key] = value
    return MaterialBlock(shader, params, entries, name), pos


def _parse_blocks(data: bytes, mat_data_off: int, mat_end_off: int,
                  mat_count: int, version: int) -> List[MaterialBlock]:
    blocks = []
    pos = mat_data_off
    for _ in range(mat_count):
        if pos >= mat_end_off:
            raise UnsupportedBmsError(
                f"不支持的 BMS：材质块数量与 mat_count({mat_count}) 不符"
                f"（块内存在未知 shader 变体或旧版格式）")
        block, pos = _parse_block(data, pos, mat_end_off, version)
        blocks.append(block)
    if pos != mat_end_off:
        # 材质段必须被精确吃满。残留字节 = 有条目没被识别（未知 shader 变体 /
        # v21 与实际条数不符 / type-5 尺寸取错）；写回会把残留字节吞掉或挤掉，
        # 造成材质段与 MeshFragments 标签失同步 → 游戏挂死。
        raise UnsupportedBmsError(
            f"不支持的 BMS：材质块解析后残留 {mat_end_off - pos} 字节"
            f"（可能含未知 shader 变体、v21 与实际条数不符或版本不匹配）")
    return blocks


def _locate_material_section(data: bytes) -> Tuple[int, int]:
    """定位材质段。返回 (mat_count_off, mat_end_off)。

    BMS 无骨架：MeshHeader(flags, 可能 +mainscale) 后直接到 MeshMaterials 标签。
    mat_count_off = MeshMaterials 标签后的 mat_count 字段偏移。
    mat_end_off = 最早出现的 MeshFragmentsStatic / MeshFragmentsTiled 标签偏移。
    """
    if len(data) < 12:
        raise UnsupportedBmsError("文件过短，不是有效 BMS")
    version = struct.unpack_from("<I", data, 0)[0]
    if version < BMS_VERSION_V6:
        raise UnsupportedBmsError(
            f"不支持的 BMS：文件版本 0x{version:08X}（v5 及更早使用旧固定结构材质，"
            f"本模块只支持 v6/v7/v8 的原生材质族；v6 无 v21、v7/v8 带 v21，"
            f"type-5 尺寸分别为 80/20/32 B）")
    hdr = struct.unpack_from("<I", data, 4)[0]
    if hdr != LABEL_MESH_HEADER:
        raise UnsupportedBmsError("不是 BMS 文件（缺少 MeshHeader 标签）")
    flags = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    if flags & 0x20000000:
        pos += 4  # mainscale
    if pos + 4 > len(data):
        raise UnsupportedBmsError("文件过短，MeshMaterials 标签被截断")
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

    # 单块最坏情况是 k_landscape 的 28 参数（13 纹理 + 12 type-3 + 3 标量 +
    # 2 tg ≈ 1.6 KB），按每块 8 KB 留余量。
    window = mat_data_off + mat_count * 8192 + 512
    window = min(window, len(data))
    candidates = []
    for label in (LABEL_MESH_FRAGMENTS_STATIC, LABEL_MESH_FRAGMENTS_TILED):
        off = data.find(struct.pack("<I", label), mat_data_off, window)
        if off >= 0:
            candidates.append(off)
    if not candidates:
        raise UnsupportedBmsError("材质段后未找到 MeshFragmentsStatic/Tiled 标签")
    mat_end_off = min(candidates)
    return mat_count_off, mat_end_off


# ── 公共 API ─────────────────────────────────────────────────────────


def load_bms(path: str) -> BmsMaterials:
    """读 BMS，解析材质块。无材质块 / 未知 shader / v5 → 抛 UnsupportedBmsError。"""
    with open(path, "rb") as fh:
        data = fh.read()
    mat_count_off, mat_end_off = _locate_material_section(data)
    mat_data_off = mat_count_off + 4
    mat_count = struct.unpack_from("<I", data, mat_count_off)[0]
    version = struct.unpack_from("<I", data, 0)[0]
    blocks = _parse_blocks(data, mat_data_off, mat_end_off, mat_count, version)
    return BmsMaterials(path, data, version, mat_count_off, mat_end_off, blocks)


def _params_for_shader(shader: str, base_params: Optional[bytes]) -> bytes:
    """目标 shader key 的 57B 固定头。

    - lumi 组（k_diffuselumi / k_diffusemasklumi）：**原样保留 base_params**
      （与 BMA 的 lumi 诊断路径一致：7 条 lumi 条目沿用源块的固定头，
      blend/depth/cull/alpharef 不变）。缺失/过短时退回 k_diffuse 模板。
    - spec 组（含 texSpecular + cSpecular）：BMS 的 `_SPEC_SHADER_PARAMS`
      （DWORD[0]=0x00008000），params[36:52] 从 base_params 保留。
    - 其余族：BMS 的 `_DEFAULT_SHADER_PARAMS`（k_diffuse 模板，
      DWORD[0]=0x00008600），同样保留 params[36:52]。

    注意：原版 `k_specularenv`（alchemist block 2）有一个 DWORD[0]=0x00007100
    的旧变体；本模块对“同组改名”原样保留其固定头，只有新建/跨组时才用
    `_SPEC_SHADER_PARAMS`，该变体的默认头未做游戏内验证。
    """
    if _panel_family(shader) == "lumi":
        if base_params is not None and len(base_params) >= 57:
            return bytes(base_params[:57])
        return bytes(_DEFAULT_SHADER_PARAMS)
    if family_of(shader) == "diffuseenv":
        # 旧名 diffuseenv 的原版头 DWORD[0]=0x00008000（spec 模板），不是
        # k_diffuse 的 0x00008600；仅此一个语料证据。
        out = bytearray(_SPEC_SHADER_PARAMS)
    elif _panel_family(shader) == "spec":
        out = bytearray(_SPEC_SHADER_PARAMS)
    else:
        out = bytearray(_DEFAULT_SHADER_PARAMS)
    if base_params is not None and len(base_params) >= 52:
        out[36:52] = base_params[36:52]
    return bytes(out)


def default_block(shader: str, version: int = BMS_VERSION_V6,
                  tex_diffuse: str = "") -> MaterialBlock:
    """用默认参数构造一个 shader 块（跨 shader 转换时的模板）。

    结构完全由参数表决定。tg blob 按 version 取默认尺寸（v6=80 / v7=20 /
    v8=32）。lumi 族 cLuminosity=(1,1,1,1) 是 texLumiMap 的单位增益；
    bump/normal 族的纹理槽留空——格式层不编造路径。
    """
    params_table = family_params(shader)
    if params_table is None:
        raise UnsupportedBmsError(
            f"不支持的 BMS：未知材质族 {shader!r}"
            f"（现有 {len(_FAMILY_PARAMS)} 个原生族）")
    entries = {key: _default_entry(key, shader, version)
               for key, _vt in params_table}
    if "texDiffuse" in entries:
        entries["texDiffuse"] = tex_diffuse
    return MaterialBlock(shader, _params_for_shader(shader, None), entries)


# overlay：加色覆盖层材质（与 BMA 同规则；BMS 几何半未实现）
OVERLAY_BLEND_ADDITIVE = 1
OVERLAY_ZWRITE_BIT = 0x4     # only bit2 (不写深度); 其余位必须沿用 base
# 整值写 0x7 会覆掉 base 的双面位：正确值 = base.flags | bit2（base=3 时才等于 7）。
# 仅为旧调用者保留的兼容常量，不再用于写值与判定。
OVERLAY_FLAGS = 0x7


def make_overlay_block(base: MaterialBlock, tex_lumi: str, version: int,
                       tex_diffuse: Optional[str] = None) -> MaterialBlock:
    """由 base 块生成一个 `k_diffuselumi` 加色覆盖层材质（**材质半**）。

    契约（`the capability notes`）：
      - 族 = `k_diffuselumi`（7 条），不是给 base 追加 `texLumiMap`；
      - `texDiffuse` 默认沿用 base，`texLumiMap` = 源 `_emis`（必填）；
      - `cDiffuse=(0,0,0,1)` 消掉场景光耦合；`cLuminosity=(1,1,1,1)` 是单位增益；
      - 57B 固定头沿用 base，然后 `blend=1`（加色）、`flags = base | bit2`（只翻不写深度位，双面位沿用 base）；
      - `tgLumiMap` 缺省复制 base 的 `tgDiffuse`（与 `with_shader` 同规则）。

    BMS 的几何复制/第二份 group 不在本模块；`tools/bma_overlay_edit.py` 目前
    只处理 BMA（v6）。只生成材质块但没有第二份几何 = 覆盖层不会被画。
    """
    if not tex_lumi:
        raise ValueError("overlay 必须给 texLumiMap（源 _emis）")
    base_diff = base.get_tex("texDiffuse")
    diff = tex_diffuse if tex_diffuse is not None else base_diff
    if not diff:
        raise ValueError("overlay 的 base 材质没有 texDiffuse；请显式给 tex_diffuse")
    if family_of(SHADER_LUMI) is None:
        raise AssertionError("k_diffuselumi 不在族表里")
    params = base.shader_params
    if not isinstance(params, (bytes, bytearray)) or len(params) < 57:
        params = _DEFAULT_SHADER_PARAMS
    params = set_blend_mode(bytes(params[:57]), OVERLAY_BLEND_ADDITIVE)
    params = set_material_flags(params,
                              get_material_flags(params) | OVERLAY_ZWRITE_BIT)
    new = base.with_shader(SHADER_LUMI, version)
    new.shader_params = params
    new.set("texDiffuse", diff)
    new.set("texLumiMap", tex_lumi)
    new.set("cDiffuse", (0.0, 0.0, 0.0, 1.0))
    new.set("cLuminosity", (1.0, 1.0, 1.0, 1.0))
    return new


def build_block(block: MaterialBlock, version: int) -> bytes:
    """序列化单个材质块（按族模板顺序，保留第二个 name）。

    version ≥ 0x00040007 时在 shader fixed body 之后写
    ``u32 v21 = 该族参数表长度``；type-5 按版本写 80/20/32 B。
    条目顺序/类型必须与 `_FAMILY_PARAMS` 逐项一致——引擎按模板下标绑定值，
    顺序错位不会报错，只会把值写进别的参数槽。
    """
    params_table = family_params(block.shader)
    if params_table is None:
        raise UnsupportedBmsError(
            f"不支持的 BMS：未知材质族 {block.shader!r}"
            f"（现有 {len(_FAMILY_PARAMS)} 个原生族）")
    params = bytes(block.shader_params)
    if len(params) != 57:
        raise UnsupportedBmsError(
            f"不支持的 BMS：{block.shader} 的 shader 固定头必须是 57 字节"
            f"（实际 {len(params)}）")
    name_bytes = block.name.encode("latin-1", errors="replace")
    buf = bytearray()
    if name_bytes:
        # [key][NUL][name_len][name][NUL][56B fixed body]
        _write_mat_key(buf, block.shader.encode("ascii"), len(name_bytes),
                       name_bytes + b"\x00" + params[1:])
    else:
        # [key][NUL][0][NUL][56B fixed body]（旧视角的 57B params）
        # params[0] 必须就是第二个 name 的 NUL；不信任调用方改坏它。
        _write_mat_key(buf, block.shader.encode("ascii"), 0,
                       b"\x00" + params[1:])
    if _mat_needs_v21(version):
        buf.extend(struct.pack("<I", len(params_table)))

    for key, vt in params_table:
        wkey = key.encode("ascii")
        if vt == 6:
            value = block.get_tex(key)
            if key == "texEnv" and not value:
                value = _DEF_TEX_ENV
            _write_mat_str_l1(buf, wkey, value)
        elif vt == 3:
            value = block.entries.get(key, _default_entry(key, block.shader, version))
            if isinstance(value, (bytes, bytearray)):
                payload = bytes(value)
                if len(payload) != 16:
                    raise UnsupportedBmsError(
                        f"不支持的 BMS：{block.shader} 的 type-3 参数 {key!r}"
                        f" 必须是 16 字节（实际 {len(payload)}）")
            elif isinstance(value, (tuple, list)) and len(value) == 4:
                payload = struct.pack("<4f", *(float(x) for x in value))
            else:
                raise UnsupportedBmsError(
                    f"不支持的 BMS：{block.shader} 的 type-3 参数 {key!r}"
                    f" 值类型非法（{type(value).__name__}）")
            _write_mat_key(buf, wkey, 3, payload)
        elif vt == 4:
            _write_mat_floats4(buf, wkey,
                               *block.get_floats4(
                                   key, _default_entry(key, block.shader, version)))
        elif vt == 2:
            _write_mat_half(buf, wkey,
                            block.get_float(key, _default_entry(key, block.shader, version)))
        elif vt == 5:
            _write_mat_key(buf, wkey, 5, block.get_tg(key, version))
        else:  # 参数表里出现未知 tag：绝不静默写出
            raise UnsupportedBmsError(
                f"不支持的 BMS：{block.shader} 的参数 {key!r} 有未知模板类型 {vt}")
    return bytes(buf)


def shader_dwords(params: bytes) -> List[str]:
    """shader blob 的 14 个 DWORD hex + trailing byte，仅供展示。"""
    if len(params) < 57:
        raise ValueError("shader 固定头必须是 57 字节（实际 %r）" % (len(params),))
    out = []
    for i in range(14):
        out.append(f"{struct.unpack_from('<I', params, i * 4)[0]:08X}")
    out.append(f"{params[56]:02X}")
    return out


def get_shader_dword_floats(params: bytes) -> Tuple[float, float, float, float]:
    """DWORD 9-12 作为 float（材质块格式约定 = **big-endian f32**）。

    shader blob 的 DWORD 9-12 按 big-endian f32 解读（文件字节按 LE u32 写出，
    读数时需字节交换）。证据见 the material-family contract 的 2026-08-01 实证。
    """
    if len(params) < 52:
        raise ValueError("shader 固定头过短（需要至少 52 字节）")
    return tuple(struct.unpack_from(">f", params, 36 + i * 4)[0]
                 for i in range(4))


def set_shader_dword_floats(params: bytes,
                            floats: Tuple[float, float, float, float]) -> bytes:
    """把 DWORD 9-12 写为 big-endian f32，其余字节不变。"""
    out = bytearray(params)
    for i, v in enumerate(floats):
        struct.pack_into(">f", out, 36 + i * 4, float(v))
    return bytes(out)


# ── 57B 固定头：已证字段（alpharef / blend / flags / opacity）────
#
# 字节偏移由 payload[0] = name#2 的 NUL 推出：
#   [1:5]   +0x14  alpharef
#   [5:9]   +0x18  blend 模式 0..6
#   [9:13]  +0x1C  未解（语料恒 0）
#   [13:17] +0x20  bit0=双面；bit2=不写深度；bit5=texgen 动画；bit10=opacity 动画
#   [17:25] +0x124/+0x128 未解（语料恒 0）
#   [25:29] +0x12C opacity 0..255
#   [29:57] +0x130.. opacity 闪烁曲线（7 float）
_HEADER_ALPHA_REF_OFF = 1
_HEADER_BLEND_OFF = 5
_HEADER_FLAGS_OFF = 13
_HEADER_OPACITY_OFF = 25
_HEADER_OPACITY_CURVE_OFF = 29
_BLEND_MODE_MIN = 0
_BLEND_MODE_MAX = 6
_FLAG_TWO_SIDED = 1 << 0
_FLAG_NO_Z_WRITE = 1 << 2
_FLAG_TEXGEN_ANIM = 1 << 5
_FLAG_OPACITY_ANIM = 1 << 10


def _require_header(params: bytes) -> None:
    if not isinstance(params, (bytes, bytearray)) or len(params) < 57:
        raise ValueError("shader 固定头必须是 57 字节（实际 %r）" % (len(params),))


def get_alpha_ref(params: bytes) -> int:
    """+0x14 alpharef（u32 LE）。只在 textures.sub 打开材质 alpha test 时生效。"""
    _require_header(params)
    return struct.unpack_from("<I", params, _HEADER_ALPHA_REF_OFF)[0]


def set_alpha_ref(params: bytes, value: int) -> bytes:
    """写 alpharef；引擎按 ``alpharef * Q / 255`` 使用，故限制 0..255。"""
    _require_header(params)
    value = int(value)
    if not 0 <= value <= 255:
        raise ValueError("alpharef 必须在 0..255（实际 %r）" % (value,))
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_ALPHA_REF_OFF, value)
    return bytes(out)


def get_blend_mode(params: bytes) -> int:
    """+0x18 blend 模式（0=不透明 … 6=alpha 混合+不写深度）。"""
    _require_header(params)
    return struct.unpack_from("<I", params, _HEADER_BLEND_OFF)[0]


def set_blend_mode(params: bytes, mode: int) -> bytes:
    _require_header(params)
    mode = int(mode)
    if not _BLEND_MODE_MIN <= mode <= _BLEND_MODE_MAX:
        raise ValueError("blend 模式必须在 0..6（实际 %r）" % (mode,))
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_BLEND_OFF, mode)
    return bytes(out)


def get_material_flags(params: bytes) -> int:
    """+0x20 的原始 u32（bit0 双面、bit2 不写深度、bit5/bit10 动画开关）。"""
    _require_header(params)
    return struct.unpack_from("<I", params, _HEADER_FLAGS_OFF)[0]


def is_two_sided(params: bytes) -> bool:
    """bit0 = 双面（D3DCULL_NONE）。"""
    return bool(get_material_flags(params) & _FLAG_TWO_SIDED)


def set_two_sided(params: bytes, enabled: bool) -> bytes:
    """只切 bit0，保留 +0x20 的其余未解位。"""
    _require_header(params)
    flags = get_material_flags(params)
    flags = flags | _FLAG_TWO_SIDED if enabled else flags & ~_FLAG_TWO_SIDED
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_FLAGS_OFF, flags)
    return bytes(out)


def writes_depth(params: bytes) -> bool:
    """bit2=1 表示关 z-write，故写深度 = (bit2 == 0)。"""
    return not (get_material_flags(params) & _FLAG_NO_Z_WRITE)


def set_writes_depth(params: bytes, enabled: bool) -> bytes:
    """只切 bit2（enabled=False 即置“不写深度”），保留其余未解位。"""
    _require_header(params)
    flags = get_material_flags(params)
    flags = flags & ~_FLAG_NO_Z_WRITE if enabled else flags | _FLAG_NO_Z_WRITE
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_FLAGS_OFF, flags)
    return bytes(out)


def set_material_flags(params: bytes, flags: int) -> bytes:
    """原样写 +0x20 的 u32（建议只用于已证组合 base.flags | 0x4）。"""
    _require_header(params)
    flags = int(flags) & 0xFFFFFFFF
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_FLAGS_OFF, flags)
    return bytes(out)


def get_opacity(params: bytes) -> int:
    """+0x12C 的 opacity（0..255；构造器默认 255）。"""
    _require_header(params)
    return struct.unpack_from("<I", params, _HEADER_OPACITY_OFF)[0]


def set_opacity(params: bytes, value: int) -> bytes:
    """写 opacity（0..255）。"""
    _require_header(params)
    value = int(value)
    if not 0 <= value <= 255:
        raise ValueError("opacity 必须在 0..255（实际 %r）" % (value,))
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_OPACITY_OFF, value)
    return bytes(out)


def get_opacity_curve(params: bytes):
    """7-float 闪烁曲线；返回 tuple，长度恒 7。"""
    _require_header(params)
    return struct.unpack_from("<7f", params, _HEADER_OPACITY_CURVE_OFF)


def set_opacity_curve(params: bytes, values) -> bytes:
    """写 7-float 闪烁曲线；校验长度 / min-max / 周期非负。"""
    _require_header(params)
    values = tuple(float(v) for v in values)
    if len(values) != 7:
        raise ValueError("opacity 曲线必须是 7 个 float（实际 %d）" % len(values))
    fmin, fmax, jitter, pmin, pmax, elapsed, period = values
    if not (0.0 <= fmin <= 1.0 and 0.0 <= fmax <= 1.0):
        raise ValueError("fade_min/fade_max 必须在 0..1")
    if jitter < 0.0:
        raise ValueError("fade_jitter 不能为负")
    if pmin < 0.0 or pmax < 0.0 or elapsed < 0.0 or period < 0.0:
        raise ValueError("周期/elapsed 不能为负")
    if pmin > pmax:
        raise ValueError("period_min 不能大于 period_max")
    out = bytearray(params)
    struct.pack_into("<7f", out, _HEADER_OPACITY_CURVE_OFF, *values)
    return bytes(out)


def opacity_anim_enabled(params: bytes) -> bool:
    """bit10：每帧更新 opacity 曲线。"""
    return bool(get_material_flags(params) & _FLAG_OPACITY_ANIM)


def texgen_anim_enabled(params: bytes) -> bool:
    """bit5：每帧更新 type-5 texgen 参数。"""
    return bool(get_material_flags(params) & _FLAG_TEXGEN_ANIM)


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
