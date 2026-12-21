#!/usr/bin/env python3
"""
BMA 材质块 patcher — 读 BMA → 解析材质段 → 修改 → 重写材质段写新 BMA。

材质段区间：
    MeshMaterials 标签 (0x0005535B) + mat_count + 条目块...
    ... 到 MeshFragmentsSkinned 标签 (0x02238ECB) 结束。

条目格式（BMA 材质块，v6+ key-value 结构）：
    [key_len:4] [key:N] [NUL:1] [vt:4] [data]
    vt=0: 57B shader blob（带 vt=0 字段，整块 61B）
    vt=2: 4B float32（fShadowTransp / fHeightScale / …）
    vt=3: 16B 向量/常量（cColor / vCameraPos / vTex0 / vClipBounds / fogInfo …）
    vt=4: 16B 4×float32（cLuminosity / cDiffuse / cSpecular / cEnv）
    vt=5: tgDiffuse / tgSpecular / tgLumiMap / tgMixed blob —— 尺寸按版本：
          v6=80B、v7=20B、v8=32B
    vt=6: [data_len:4] [path:N] [NUL:1]（texDiffuse / texSpecular / texEnv /
          texLumiMap / texMixed / texBump / texNormal）

原生材质族（2026-10-21/22，`bma-material-format.md` §1.9 / §1.9.1）：
    引擎共 **22 个**材质模板（type id 22..43），各自声明了**固定顺序、固定类型**的
    参数表，见 ``_FAMILY_PARAMS``。引擎按**模板下标**绑定值（`engine-routine` 的循环
    上界是 `[this+83]+0x14`，不是文件里的 v21），所以读写都必须按模板顺序/类型。
    模板 tag（= 盘上 vt）：2=float32、3=float4 向量、4=float4、5=texgen blob、
    6=纹理路径。`diffuse` 是 `k_diffuse` 的别名（保留原 key 名）；
    `specular`（1 个原版块）按语料实例视为 `k_specular` 的别名。
    `k_diffusemasklumi` 与 `k_diffuselumi` 参数同形而 PS 语义不同，作为**独立族**
    读写（不会被面板的 lumi 单选项静默改名）。
    **overlay**：`make_overlay_block()` 生成 §16 的加色覆盖层材质（`k_diffuselumi`
    + blend=1 + (base.flags | 0x4) + cDiffuse=0）；几何复制不在本模块，见
    `tools/bma_overlay_edit.py`（决定与理由见该文件 docstring）。

57B 固定头的已知字段（§1.4.1 / §1.5 / §1.7）：
    [0]      name#2 的 NUL（语料恒 0；非 0 = 模板格式，拒绝）
    [1:5]    alpharef（alpha test 参考值，引擎按 /255 使用）
    [5:9]    blend 模式 0..6
    [9:13]   未解（语料恒 0）
    [13:17]  bit0=双面；bit2=不写深度；bit5=texgen 动画；bit10=opacity 动画
    [17:25]  未解（语料恒 0）
    [25:29]  opacity 0..255（默认 255）
    [29:57]  opacity 闪烁曲线（7 float，§1.4.1）

版本差异（v6 / v7+，2026-10-10 实现）：
    - v7/v8（version ≥ 0x00040007）在 shader type-0 块的 57B params 之后紧跟
      u32 ``v21`` = 后续 key-value 参数条数（见各族参数表长度）。
      v6 无此字段。
    - type-5 值尺寸版本门控：v6=80B（legacy raw blob）、v7=20B（5 u32）、
      v8=32B（8 u32）。
    - v21 是纯计数薄记：引擎读盘时的参数循环上界来自材质类自己注册的参数表，
      不是文件里这个值；写错只会造成字节流位移 → 材质段失同步 → 游戏挂死。
      故本模块按版本写 v21 = 该族参数表长度，**不向用户暴露**。
    - v5（version ≤ 0x00040005）使用旧固定结构材质——本模块明确拒绝，
      与模板格式 / 未知 shader 同路径。

本模块只替换材质段字节，其余（骨架/顶点/索引/tail）原样保留；
**不改变文件 version**（写回仍按原文件的版本号）。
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

# ── 版本门控（2026-10-10） ──────────────────────────────────────────────
# 版本号 = 文件头偏移 0 的 u32。材质条目布局分四代：
#   ≤ 0x00040005 (v5)  固定结构（本模块拒绝）
#   = 0x00040006 (v6)  无 v21；type-5 = 80 B legacy raw blob
#   = 0x00040007 (v7)  有 v21；type-5 = 20 B（5 u32）
#   ≥ 0x00040008 (v8)  有 v21；type-5 = 32 B（8 u32）
BMA_VERSION_V6 = 0x00040006
BMA_VERSION_V7 = 0x00040007
BMA_VERSION_V8 = 0x00040008

# 各版本 type-5 blob（tgDiffuse / tgSpecular）。
# v7/v8 默认值取自原版 BMA 语料（models/*.bma 全量普查：v7 的 119 个、v8 的
# 38 个 type-5 条目各只有一种取值，零变化）：
#   v7 (20 B) = 00000000 00000000 00000000 0000803f 0000803f
#   v8 (32 B) = 00000000 00000000 00000000 0000803f 0000803f 00000000×4
_TG_BLOB_V7 = bytes.fromhex(
    "0000000000000000000000000000803f0000803f"
)
_TG_BLOB_V8 = bytes.fromhex(
    "0000000000000000000000000000803f0000803f"
    "000000000000000000000000"
)

# 各版本 type-5 blob 尺寸
_TG_SIZE_BY_VERSION = {
    BMA_VERSION_V6: 80,
    BMA_VERSION_V7: 20,
    BMA_VERSION_V8: 32,
}


def _tg_size(version: int) -> int:
    """type-5 值尺寸（按版本门控）。"""
    if version >= BMA_VERSION_V8:
        return 32
    if version >= BMA_VERSION_V7:
        return 20
    return 80


def _mat_needs_v21(version: int) -> bool:
    """version ≥ 0x00040007 时 shader type-0 块后带 u32 v21。"""
    return version >= BMA_VERSION_V7


def _tg_default(version: int) -> bytes:
    """按版本返回默认 type-5 blob。"""
    if version >= BMA_VERSION_V8:
        return _TG_BLOB_V8
    if version >= BMA_VERSION_V7:
        return _TG_BLOB_V7
    return _DEFAULT_TG_BLOB


LABEL_MESH_HEADER = label_hash("MeshHeader")          # 0x0000A34B
LABEL_SKELETON2 = label_hash("Skeleton2")             # 0x00001441
LABEL_MESH_MATERIALS = label_hash("MeshMaterials")    # 0x0005535B
LABEL_MESH_FRAGMENTS_SKINNED = label_hash("MeshFragmentsSkinned")  # 0x02238ECB

SHADER_SPEC = "k_specularenvspecmask"
SHADER_DIFFUSE = "k_diffuse"
# 自发光族（id 28，模板 0xFFB7B0 / records 0xFFED48）：7 条参数
#   texDiffuse(6), texLumiMap(6), cLuminosity(4), cDiffuse(4), fShadowTransp(2),
#   tgDiffuse(5), tgLumiMap(5)
# `k_diffusemasklumi`（id 29）参数表同形但 PS 语义不同（lumi 乘进受光色再乘 D），
# 作为独立族读写，不并入本族、也不作为面板的转换目标。
SHADER_LUMI = "k_diffuselumi"
SHADER_MASK_LUMI = "k_diffusemasklumi"

# 原版文件里还存在同结构的别名 shader（引擎 shader 名表均收录）：
#   diffuse（无前缀，6 条结构同 k_diffuse）——原版 BMA 语料有 191 个块用此 key。
# 读取时按别名识别为同一族，写入时保留原 key 名（不强制改成 k_diffuse）。
SHADER_SPEC_KEYS = {SHADER_SPEC}
SHADER_DIFFUSE_KEYS = {SHADER_DIFFUSE, "diffuse"}
SHADER_LUMI_KEYS = {SHADER_LUMI}

# ── 原生材质族参数表（bma-material-format.md §1.9，2026-10-21）──────────
#
# 来源：测试 exe `the game executable` SHA256 `3fb0d1c4…b1815f` 的模板机械枚举
# （`tools/material_matrix/scan_templates.py`，原始产物
# `the specification,md}`）。
# 每项 = (参数名, 模板 tag)。tag 就是盘上的 `vt`：2=float32、4=float4、
# 5=texgen blob、6=纹理路径；**读写长度一律按这张表**（引擎按模板类型定长）。
# 语料 803 块普查：所有可解析块的 (key, vt) 序列与下表逐项相同。
#
# 证据等级：模板声明 22/22 已核对（tools/material_matrix/scan_all_families.py；
# 803 块语料普查逐项相同）。VS/PS/绑定/常量上传属于渲染侧，本工具不消费；
# 兵种视图用到的族已在 bma-viewer2/evidence.py 逐条确认，其余族不在本工具的
# 声明范围内。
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
    # id 24 / 25：texMixed/texBump 族（原版 BMA 语料只见到 k_bumpspecular；
    # §1.9.1：ps_2_0 实际把 texMixed 当法线，texBump/texSpecular 被构造器禁用）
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
    # id 27：diffuse + 矩形裁切 + landscape 混色（§9.4：不是通用 mask 替代）
    "k_diffuseclip": (
        ("texDiffuse", 6), ("cLuminosity", 4), ("cDiffuse", 4),
        ("fShadowTransp", 2), ("tgDiffuse", 5), ("vClipBounds", 3),
        ("vTex0", 3), ("texLandscape", 6),
    ),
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
    # id 31：地形 28 参数（header (3,3,1,1,1)，被严格扫描器漏掉）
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
    # id 39：唯一 4 纹理角色族（多 texEnvmask，header (2,2,1,1,1)）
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

# shader key -> 参数表所属的规范族名。
# `diffuse`（191 个原版块）与 `specular`（1 个原版块）是语料里出现的无前缀
# 别名；两者测得的 (key, vt) 序列分别与 k_diffuse / k_specular 逐项相同。
_SHADER_ALIASES = {"diffuse": "k_diffuse", "specular": "k_specular"}

SHADER_KNOWN_KEYS = set(_FAMILY_PARAMS) | set(_SHADER_ALIASES)

# 面板的三个转换目标（§8.36a）对应的“族内规范 key”。
# 只用于 `apply_panel` / GUI 的单选项，不代表支持范围只有这三族。
_PANEL_TARGET_KEYS = {
    "spec": SHADER_SPEC,
    "diffuse": SHADER_DIFFUSE,
    "lumi": SHADER_LUMI,
}

# 各族独有的 key-value 条目（跨族转换时按此 pop / 补；仅面板三族使用）。
_SPEC_ONLY_ENTRIES = ("texSpecular", "texEnv", "cSpecular", "cEnv", "tgSpecular")
_LUMI_ONLY_ENTRIES = ("texLumiMap", "tgLumiMap")

# 默认值（与 bma_writer._build_material_block / _build_k_diffuse_block 一致）
_DEF_LUMINOSITY_SPEC = (0.306, 0.306, 0.306, 1.0)
_DEF_LUMINOSITY_DIFF = (1.0, 1.0, 1.0, 1.0)
_DEF_DIFFUSE = (1.0, 1.0, 1.0, 1.0)
_DEF_SPECULAR = (0.6, 0.6, 0.6, 0.6)
_DEF_ENV = (0.988, 0.988, 0.988, 1.0)
_DEF_TEX_ENV = "cubenv_glass.dds"


def family_of(shader: str) -> Optional[str]:
    """shader key → 规范族名（别名归一）；未知 key 返回 None。"""
    fam = _SHADER_ALIASES.get(shader, shader)
    return fam if fam in _FAMILY_PARAMS else None


def family_params(shader: str):
    """该 shader 的**有序**参数表 ``((key, vt), ...)``；未知 shader 返回 None。"""
    fam = family_of(shader)
    return _FAMILY_PARAMS[fam] if fam else None


def family_keys(shader: str):
    """该 shader 参数表里的 key 集合（用于判断条目是否真的会落盘）。"""
    params = family_params(shader)
    return {k for k, _ in params} if params else set()


def _panel_family(shader: str) -> str:
    """粗粒度编辑组（GUI 三选一）：'spec' / 'diffuse' / 'lumi'。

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


def _param_vt(shader: str, key: str):
    """该 shader 参数表里 *key* 的模板 tag；不属于该族返回 None。"""
    for k, vt in family_params(shader) or ():
        if k == key:
            return vt
    return None


def _default_entry(key: str, shader: str, version: int):
    """单条参数的默认值（只在新建块 / 跨族补条目时使用）。

    按**模板 tag**（而非 key 名）决定默认值的类型：`cColor`/`cSpecular` 在
    decal/landscape 族是 type 3、在 solid/其它族是 type 4，不能按名字猜。
    """
    vt = _param_vt(shader, key)
    if vt == 3:
        # type 3 = 16B 向量/常量（cColor/vCameraPos/vTex0/vClipBounds/fogInfo…）。
        # 模板记录的 8 个 float 默认值在语料里全为 0（§1.9.1 审计产物），
        # 故用全零字节；逐字节保留是 round-trip 安全的选择。
        return b"\x00" * 16
    if vt == 5:
        return _tg_default(version)
    if vt == 2:
        # fShadowTransp 是 writer 既有默认 1.0；fHeightScale/fSpecularPower/
        # fCloudsIntensity 没有已证默认，按模板记录的 0.0。
        return 1.0 if key == "fShadowTransp" else 0.0
    if vt == 4:
        if key == "cLuminosity":
            return _DEF_LUMINOSITY_SPEC if _is_env_spec_family(shader) else _DEF_LUMINOSITY_DIFF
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


class UnsupportedBmaError(Exception):
    """BMA 没有可编辑的材质块 / shader 未知。"""


class MaterialBlock:
    """单个材质块（对应原版一个 spec / diffuse / lumi 条目流）。"""

    def __init__(self, shader: str, shader_params: bytes,
                 entries: Optional[dict] = None):
        self.shader = shader
        self.shader_params = shader_params  # 57B
        self.entries: dict = entries if entries is not None else {}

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
            return struct.unpack("<4f", v)
        if isinstance(v, (tuple, list)) and len(v) == 4:
            return tuple(float(x) for x in v)
        return tuple(float(x) for x in default)

    def get_tg(self, key, version: int) -> bytes:
        """取 type-5 blob。尺寸必须与 *version* 匹配，否则回退该版本默认值。

        解析路径保证尺寸一致；这里防御的是"跨版本复用 entries"（例如把 v7 的
        block 字典传给 v8 的 build_block）——尺寸不符会让材质段位移 → 挂死。
        """
        v = self.entries.get(key)
        if isinstance(v, (bytes, bytearray)):
            blob = bytes(v)
            if len(blob) == _tg_size(version):
                return blob
        return _tg_default(version)

    # ── shader 切换 ────────────────────────────────────────────────────
    def with_shader(self, shader: str, version: int) -> "MaterialBlock":
        """返回切换到 *shader*（目标 key）的新块。

        结构完全由目标族的参数表决定（顺序 + vt），不再硬编码三族：

        - 同族（含别名改名）：条目原样保留，shader_params **原样保留**
          （避免用默认模板重建导致 alpharef 128→251 等固定头字段被改）。
        - 跨族：只保留目标族参数表里存在的条目；缺的键用 `_default_entry`
          补（`texLumiMap` 缺省时复制本块 `tgDiffuse`，§8.36c）。不属于目标族
          的旧条目被丢弃（否则会留下 build_block 永不序列化的幽灵条目）。
        - 跨族时 shader_params 走 `_params_for_shader`（见其 docstring）。
        - type-5 blob 尺寸按 *version* 校验；尺寸不符回退该版本默认值。
        """
        target_params = family_params(shader)
        if target_params is None:
            raise UnsupportedBmaError(
                f"不支持的 BMA：未知材质族 {shader!r}"
                f"（现有 {len(_FAMILY_PARAMS)} 个原生族，见 bma-material-format.md §1.9.1）")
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
        return MaterialBlock(shader, params, new_entries)

    # ── 序列化 ─────────────────────────────────────────────────────────
    def to_bytes(self, version: int) -> bytes:
        return build_block(self, version)


class BmaMaterials:
    """整个 BMA 的材质段视图（只读定位 + 保存时重写）。"""

    def __init__(self, path: str, data: bytes, version: int,
                 mat_count_off: int, mat_end_off: int,
                 blocks: List[MaterialBlock]):
        self.path = path
        self.data = data
        self.version = version          # 文件头 version（决定 v21 / tg 尺寸）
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
        """写新 BMA：只替换材质段字节，其余原样保留。

        材质段按 ``self.version``（= 原文件版本）重写，**不改文件 version**。
        """
        blocks = self.blocks if blocks is None else blocks
        out = (self.data[:self.mat_count_off]
               + struct.pack("<I", len(blocks))
               + b"".join(build_block(b, self.version) for b in blocks)
               + self.data[self.mat_end_off:])
        with open(out_path, "wb") as fh:
            fh.write(out)
        return out


# ── 条目读写 ─────────────────────────────────────────────────────────


def _read_entry_header(data: bytes, pos: int, end: int):
    """读条目头，不消费。返回 (key, vt, payload_off) 或 None（无有效条目）。

    注意：type-0 条目里被称作 ``vt`` 的那个 u32，引擎侧其实是**第 2 个字符串（材质
    对象 name）的长度**；非 0 即"模板格式"，会被当成不认识的 vt 而拒绝。
    """
    if pos + 8 > end:
        return None
    key_len = struct.unpack_from("<I", data, pos)[0]
    if key_len == 0 or key_len > 256 or pos + 4 + key_len + 1 + 4 > end:
        return None
    key = data[pos + 4: pos + 4 + key_len].decode("utf-8", errors="replace")
    vt = struct.unpack_from("<I", data, pos + 4 + key_len + 1)[0]
    return key, vt, pos + 4 + key_len + 1 + 4


def _read_payload(data: bytes, off: int, vt: int, end: int, version: int):
    """读条目数据，返回 (value, next_pos)。

    *vt* 必须是该参数在族模板里的 tag（`_FAMILY_PARAMS`），不是从文件里
    随便取的值：引擎按模板类型定长（the implementation），文件 vt 只做校验。
    """
    def need(n):
        if off + n > end:
            raise UnsupportedBmaError(
                f"不支持的 BMA：材质条目载荷被截断（offset {off}, 需要 {n} B,"
                f" 材质段止于 {end}）")

    if vt == 0:
        need(57)
        return data[off:off + 57], off + 57
    if vt == 2:
        need(4)
        return struct.unpack_from("<f", data, off)[0], off + 4
    if vt == 3:
        # type 3 = 16B 向量/常量（模板读取长度与 type 4 相同）。存原始字节，
        # 保证未编辑时逐字节回写（这些键没有已证语义，不做浮点重编码）。
        need(16)
        return data[off:off + 16], off + 16
    if vt == 4:
        need(16)
        return tuple(struct.unpack_from("<4f", data, off)), off + 16
    if vt == 5:
        # type-5 尺寸按版本门控：v6=80B、v7=20B、v8=32B
        size = _tg_size(version)
        need(size)
        return data[off:off + size], off + size
    if vt == 6:
        need(4)
        data_len = struct.unpack_from("<I", data, off)[0]
        need(4 + data_len + 1)
        path = data[off + 4: off + 4 + data_len].decode("utf-8", errors="replace")
        return path, off + 4 + data_len + 1
    raise UnsupportedBmaError(
        f"不支持的 BMA：材质条目类型 vt={vt}（0x{vt:08X}）——"
        f"可能使用了旧版（v5 及更早）材质格式、模板格式（shader 键后第 2 个"
        f" name 长度非 0）或未知 shader")


def _parse_block(data: bytes, pos: int, end: int,
                 version: int) -> Tuple[MaterialBlock, int]:
    """解析一个材质块（模板驱动）。块必须以 shader type-0 条目开头。

    引擎按**材质模板的参数表下标**绑定值（`engine-routine` 的循环上界 =
    `[this+83]+0x14`），所以这里不是"读到下一个 type-0 为止"，而是严格按
    `_FAMILY_PARAMS[族]` 的顺序和 vt 读满该族参数条数：
      - 键名/类型/顺序与模板不符 → 拒绝（写回会把整个材质流写错位）；
      - v7/v8 的 v21 必须等于该族参数条数（纯计数，写错=位移）；
      - v6 无 v21，条数直接由模板决定。

    返回 (block, next_pos)。next_pos 指向下一块的 shader 条目（或段尾）。
    """
    header = _read_entry_header(data, pos, end)
    if header is None:
        raise UnsupportedBmaError("材质块开头不是有效条目")
    key, vt, payload_off = header
    params_table = family_params(key)
    if params_table is None or vt != 0:
        raise UnsupportedBmaError(
            f"不支持的 BMA：材质块 shader 未知（key={key!r}, vt={vt}）——"
            f"仅支持 bma-material-format.md §1.9 的 {len(_FAMILY_PARAMS)} 个原生族"
            f"（含别名 diffuse）；v5 / 模板格式（第 2 个 name 长度非 0）自动拒绝")
    shader = key
    if payload_off + 57 > end:
        raise UnsupportedBmaError(
            f"不支持的 BMA：shader 57B 固定头被截断（offset {payload_off},"
            f" 材质段止于 {end}）")
    params = data[payload_off:payload_off + 57]
    pos = payload_off + 57

    # v7/v8：shader params 后紧跟 v21 = 后续 key-value 参数条数。
    if _mat_needs_v21(version):
        if pos + 4 > end:
            raise UnsupportedBmaError(
                f"不支持的 BMA：version 0x{version:08X} 需要 v21 字段，"
                f"但材质段在 offset {pos} 处已结束")
        v21 = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if v21 != len(params_table):
            raise UnsupportedBmaError(
                f"不支持的 BMA：v21={v21} 与 {shader} 的模板参数条数"
                f"({len(params_table)}) 不符——写回会位移整条材质流")

    entries = {}
    for expected_key, expected_vt in params_table:
        header = _read_entry_header(data, pos, end)
        if header is None:
            raise UnsupportedBmaError(
                f"不支持的 BMA：{shader} 的参数表未读满（offset {pos} 处无有效条目）")
        nkey, nvt, npayload = header
        if nkey != expected_key or nvt != expected_vt:
            raise UnsupportedBmaError(
                f"不支持的 BMA：{shader} 的第 {len(entries) + 1} 条参数应为"
                f" {expected_key}(vt={expected_vt})，实际 {nkey!r}(vt={nvt})"
                f"——条目顺序/类型与模板不一致")
        value, pos = _read_payload(data, npayload, expected_vt, end, version)
        entries[expected_key] = value
    return MaterialBlock(shader, params, entries), pos



def _parse_blocks(data: bytes, mat_data_off: int, mat_end_off: int,
                  mat_count: int, version: int) -> List[MaterialBlock]:
    blocks = []
    pos = mat_data_off
    for _ in range(mat_count):
        if pos >= mat_end_off:
            raise UnsupportedBmaError(
                f"不支持的 BMA：材质块数量与 mat_count({mat_count}) 不符"
                f"（块内存在未知 shader 变体或旧版格式）")
        block, pos = _parse_block(data, pos, mat_end_off, version)
        blocks.append(block)
    if pos != mat_end_off:
        # 材质段必须被精确吃满。残留字节 = 有条目没被识别（未知 shader 变体 /
        # v21 与实际条数不符 / type-5 尺寸取错）；此时若仍然写回，会把残留字节
        # 一起吞掉或挤掉，造成材质段与 MeshFragments 标签失同步 → 游戏挂死。
        raise UnsupportedBmaError(
            f"不支持的 BMA：材质块解析后残留 {mat_end_off - pos} 字节"
            f"（可能含未知 shader 变体、v21 与实际条数不符或版本不匹配）")
    return blocks


def _locate_material_section(data: bytes) -> Tuple[int, int]:
    """定位材质段。返回 (mat_count_off, mat_end_off)。

    mat_count_off = MeshMaterials 标签后的 mat_count 字段偏移。
    mat_end_off   = MeshFragmentsSkinned 标签偏移（材质段结束）。

    版本门：v5（≤0x00040005）使用旧固定结构材质（无 key-value 条目）→ 拒绝；
    v6/v7/v8 走同一套 key-value 条目，差异只在 v21 与 type-5 尺寸
    （由 ``_parse_block`` / ``build_block`` 按版本处理）。
    """
    if len(data) < 12:
        raise UnsupportedBmaError("文件过短，不是有效 BMA")
    version = struct.unpack_from("<I", data, 0)[0]
    if version < 0x00040006:
        raise UnsupportedBmaError(
            f"不支持的 BMA：文件版本 0x{version:08X}（v5 及更早使用旧固定结构材质，"
            f"本模块只支持 v6/v7/v8 的原生材质族；v6 无 v21、v7/v8 带 v21，"
            f"type-5 尺寸分别为 80/20/32 B）")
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

    # 在材质段内找 MeshFragmentsSkinned 标签。单块最坏情况是
    # k_landscape 的 28 参数（13 纹理 + 12 个 type-3 + 3 标量 + 2 tg ≈ 1.6 KB），
    # 故按每块 4 KB 留余量（2026-10-22，22 族全支持后调整）。
    window = mat_data_off + mat_count * 4096 + 512
    window = min(window, len(data))
    mat_end_off = data.find(struct.pack("<I", LABEL_MESH_FRAGMENTS_SKINNED),
                            mat_data_off, window)
    if mat_end_off < 0:
        raise UnsupportedBmaError("材质段后未找到 MeshFragmentsSkinned 标签")
    return mat_count_off, mat_end_off


# ── 公共 API ─────────────────────────────────────────────────────────


def load_bma(path: str) -> BmaMaterials:
    """读 BMA，解析材质块。无材质块 / 未知 shader / v5 → 抛 UnsupportedBmaError。"""
    with open(path, "rb") as fh:
        data = fh.read()
    version = struct.unpack_from("<I", data, 0)[0]
    mat_count_off, mat_end_off = _locate_material_section(data)
    mat_data_off = mat_count_off + 4
    mat_count = struct.unpack_from("<I", data, mat_count_off)[0]
    blocks = _parse_blocks(data, mat_data_off, mat_end_off, mat_count, version)
    return BmaMaterials(path, data, version, mat_count_off, mat_end_off, blocks)


def _params_for_shader(shader: str, base_params: Optional[bytes]) -> bytes:
    """目标 shader key 的 57B 固定头。

    - lumi 组（k_diffuselumi / k_diffusemasklumi）：**原样保留 base_params**
      （Celestial 诊断夹具在游戏内验证过：7 条 lumi 条目沿用源 spec 块的 57B
      固定头，blend/depth/cull/alpharef 不变）。缺失/过短时退回 k_diffuse 模板。
    - env-spec 族：`_DEFAULT_SHADER_PARAMS`（该族的 alpharef 常量来自 writer），
      `params[36:52]` 从 base_params 保留。
    - 其余族：`_DEFAULT_KDiffuse_PARAMS` + 同样的 `[36:52]` 保留。spec §1.9 只给出
      各族参数表，没有给出其余族的 57B 模板默认值，故沿用 writer 现有两份模板。
    """
    if _panel_family(shader) == "lumi":
        if base_params is not None and len(base_params) >= 57:
            return bytes(base_params[:57])
        return bytes(_DEFAULT_KDiffuse_PARAMS)
    if _is_env_spec_family(shader):
        out = bytearray(_DEFAULT_SHADER_PARAMS)
    else:
        out = bytearray(_DEFAULT_KDiffuse_PARAMS)
    if base_params is not None and len(base_params) >= 52:
        out[36:52] = base_params[36:52]
    return bytes(out)


def default_block(shader: str, version: int = BMA_VERSION_V6,
                  tex_diffuse: str = "") -> MaterialBlock:
    """用默认参数构造一个 shader 块（跨 shader 转换时的模板）。

    结构完全由参数表决定（不再按三族硬编码）。tg blob 按 *version* 取默认尺寸
    （v6=80 / v7=20 / v8=32）。lumi 族：cLuminosity=(1,1,1,1) 是 texLumiMap 的
    单位增益（诊断值，不是源美术强度）；texLumiMap 留空由调用方填；tgLumiMap
    与 tgDiffuse 同为 identity。bump/normal 族的纹理槽同样留空——格式层不编造路径。
    """
    params_table = family_params(shader)
    if params_table is None:
        raise UnsupportedBmaError(
            f"不支持的 BMA：未知材质族 {shader!r}"
            f"（现有 {len(_FAMILY_PARAMS)} 个原生族，见 bma-material-format.md §1.9.1）")
    entries = {key: _default_entry(key, shader, version)
               for key, _vt in params_table}
    if "texDiffuse" in entries:
        entries["texDiffuse"] = tex_diffuse
    return MaterialBlock(shader, _params_for_shader(shader, None), entries)


# overlay：加色覆盖层材质（游戏内已验证的 Celestial 做法）
OVERLAY_BLEND_ADDITIVE = 1
OVERLAY_ZWRITE_BIT = 0x4     # +0x20 bit2 = 不写深度；其余位必须沿用 base
# 整值写 0x7 会覆掉 base 的双面位：正确值 = base.flags | 0x4（base.flags=3 时才等于 7）。
# 正确值 = get_material_flags(base) | OVERLAY_ZWRITE_BIT；只有 base.flags=3 时结果才是 7。
# 仅为旧调用者保留的兼容常量，不再用于写入/判定；新代码请用上面的位运算。
OVERLAY_FLAGS = 0x7


def make_overlay_block(base: MaterialBlock, tex_lumi: str, version: int,
                       tex_diffuse: Optional[str] = None) -> MaterialBlock:
    """由 base 块生成一个 `k_diffuselumi` 加色覆盖层材质（**材质半**）。

    契约（`kb-unsupported-features.md` §16.1 / `homm7/spec/psk-to-kb.md` §15.2）：
      - 族 = `k_diffuselumi`（7 条），不是给 base 追加 `texLumiMap`（§1.9 后果 1）；
      - `texDiffuse` 默认沿用 base（源 `_diff`），`texLumiMap` = 源 `_emis`（必填）；
      - `cDiffuse=(0,0,0,1)` 消掉场景光耦合；`cLuminosity=(1,1,1,1)` 是单位增益
        （诊断值，不是源美术强度）；
      - 57B 固定头沿用 base，然后 `blend=1`（加色）、`flags = base.flags | 0x4`（不写深度）；
      - `tgLumiMap` 缺省复制 base 的 `tgDiffuse`（与 `with_shader` 同规则）。

    几何复制（顶点整块复制 + 沿法线外扩 + 新 group/mat_id）**不在本模块**，
    见 `tools/bma_overlay_edit.py`。只生成材质块但没有第二份几何 = 覆盖层不会被画。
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
        params = _DEFAULT_KDiffuse_PARAMS
    params = set_blend_mode(bytes(params[:57]), OVERLAY_BLEND_ADDITIVE)
    # 只翻 bit2；双面位与其它已证位沿用 base（homm7/spec/psk-to-kb.md §15.2 规则 4）
    params = set_material_flags(params, get_material_flags(params) | OVERLAY_ZWRITE_BIT)
    new = base.with_shader(SHADER_LUMI, version)
    new.shader_params = params
    new.set("texDiffuse", diff)
    new.set("texLumiMap", tex_lumi)
    new.set("cDiffuse", (0.0, 0.0, 0.0, 1.0))
    new.set("cLuminosity", (1.0, 1.0, 1.0, 1.0))
    return new


def build_block(block: MaterialBlock, version: int) -> bytes:
    """序列化单个材质块（**按族模板顺序**，不再按三族硬编码）。

    *version* ≥ 0x00040007 时在 shader type-0 的 57B params 之后写
    ``u32 v21 = 该族参数表长度``；type-5 按版本写 80/20/32 B。
    条目顺序/类型必须与 `_FAMILY_PARAMS` 逐项一致——引擎按模板下标绑定值，
    顺序错位不会报错，只会把值写进别的参数槽。
    v6 三族路径与原实现逐字节一致（回归测试 `tests/test_bma_material_version.py`）。
    """
    params_table = family_params(block.shader)
    if params_table is None:
        raise UnsupportedBmaError(
            f"不支持的 BMA：未知材质族 {block.shader!r}"
            f"（现有 {len(_FAMILY_PARAMS)} 个原生族，见 bma-material-format.md §1.9.1）")
    buf = bytearray()
    _write_mat_key(buf, block.shader.encode(), 0, block.shader_params)
    if _mat_needs_v21(version):
        buf.extend(struct.pack("<I", len(params_table)))
    for key, vt in params_table:
        wkey = key.encode("ascii")
        if vt == 6:
            value = block.get_tex(key)
            if key == "texEnv" and not value:
                value = _DEF_TEX_ENV
            _write_mat_str(buf, wkey, value)
        elif vt == 3:
            value = block.entries.get(key, _default_entry(key, block.shader, version))
            if isinstance(value, (bytes, bytearray)):
                payload = bytes(value)
                if len(payload) != 16:
                    raise UnsupportedBmaError(
                        f"不支持的 BMA：{block.shader} 的 type-3 参数 {key!r}"
                        f" 必须是 16 字节（实际 {len(payload)}）")
            elif isinstance(value, (tuple, list)) and len(value) == 4:
                payload = struct.pack("<4f", *(float(x) for x in value))
            else:
                raise UnsupportedBmaError(
                    f"不支持的 BMA：{block.shader} 的 type-3 参数 {key!r}"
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
            raise UnsupportedBmaError(
                f"不支持的 BMA：{block.shader} 的参数 {key!r} 有未知模板类型 {vt}")
    return bytes(buf)



def shader_dwords(params: bytes) -> List[str]:
    """shader blob 的 14 个 DWORD hex + trailing byte，仅供展示。"""
    out = []
    for i in range(14):
        out.append(f"{struct.unpack_from('<I', params, i * 4)[0]:08X}")
    out.append(f"{params[56]:02X}")
    return out


def get_shader_dword_floats(params: bytes) -> Tuple[float, float, float, float]:
    """DWORD 9-12 作为 float（材质块格式约定 = **big-endian f32**）。

    【2026-08-01 实证更正】shader blob 的 DWORD 9-12 按 big-endian f32 解读
    （文件字节按 LE u32 写出，读数时需字节交换）。证据（原版 demon/
    archdemon/archer/imp 及管线生成文件）：
    - D10 字节 `3e000080` 按 BE 读 = 0.125（格式注解值 ✓）；LE 读 = -8.7e-44
      （无意义）。
    - D11 `3f000000` BE = 0.5 ✓；D12 `40000000` BE = 2.0 ✓。
    - D9 `3fcdcc4c` BE = 1.6078（格式表格注解 "0.025" 有误，实际值 1.6078）。
    材质块格式文档的 DWORD 值列（0x4ccccd3f 等）是文件字节的 LE u32 读数，
    float 注解列按 BE 读才自洽。
    """
    return tuple(struct.unpack_from(">f", params, 36 + i * 4)[0]
                 for i in range(4))


def set_shader_dword_floats(params: bytes,
                            floats: Tuple[float, float, float, float]) -> bytes:
    """把 DWORD 9-12 写为 big-endian f32，其余字节不变。

    仅作诊断/透传：§8.24 已定案这四个 DWORD 没有找到已证的逐材质消费者，
    面板按只读处理。
    """
    out = bytearray(params)
    for i, v in enumerate(floats):
        struct.pack_into(">f", out, 36 + i * 4, float(v))
    return bytes(out)


# ── 57B 固定头：已证字段（§1.4.1 / §1.5 / §1.7）────────────────────────────
#
# 字节偏移由 §1.1 的读序推出（payload[0] = name#2 的 NUL）：
#   [1:5]   +0x14  alpharef —— alpha test 参考值；引擎侧 `alpharef*Q/255`
#   [5:9]   +0x18  blend 模式 0..6（engine-routine 的跳表）
#   [9:13]  +0x1C  未解（语料恒 0）
#   [13:17] +0x20  bit0=双面；bit2=不写深度；bit5=texgen 动画；bit10=opacity 动画
#   [17:25] +0x124/+0x128 未解（语料恒 0）
#   [25:29] +0x12C opacity 0..255（§1.4.1）
#   [29:57] +0x130.. opacity 闪烁曲线（7 float，§1.4.1）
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
    """+0x18 blend 模式（0=不透明 … 6=alpha 混合+不写深度，见 §1.5 表）。"""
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
    """+0x20 的原始 u32。

    已证位：bit0=双面、bit2=不写深度、bit5=texgen 动画、bit10=opacity 动画；
    其余位未解（§1.4.1 / §1.5.1）。
    """
    _require_header(params)
    return struct.unpack_from("<I", params, _HEADER_FLAGS_OFF)[0]


def is_two_sided(params: bytes) -> bool:
    """bit0 = 双面（D3DCULL_NONE，§1.5 行 1347176-1347185）。"""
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
    """原样写 +0x20 的 u32。

    只建议用于已证组合：base.flags | 0x4（不写深度；base.flags=3 时才是 0x7）。
    其它位未解，改它们没有任何证据支持。
    """
    _require_header(params)
    flags = int(flags) & 0xFFFFFFFF
    out = bytearray(params)
    struct.pack_into("<I", out, _HEADER_FLAGS_OFF, flags)
    return bytes(out)


# ── opacity 与闪烁曲线（bma-material-format.md §1.4.1，2026-10-23）────────
#
# +0x12C = 0..255 当前 opacity；+0x130..+0x148 是 7-float 闪烁曲线：
#   (fade_min, fade_max, fade_jitter, period_min, period_max, elapsed, period)
# 更新器 = FXMaterial_c vtable slot 12 `engine-routine`；bit10 才启用。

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
    """7-float 闪烁曲线（§1.4.1）；返回 tuple，长度恒 7。"""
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
    """bit10：`engine-routine` 是否每帧更新 opacity 曲线。"""
    return bool(get_material_flags(params) & _FLAG_OPACITY_ANIM)


def texgen_anim_enabled(params: bytes) -> bool:
    """bit5：`engine-routine` 是否每帧更新 type-5 texgen 参数。"""
    return bool(get_material_flags(params) & _FLAG_TEXGEN_ANIM)


# ── 面板写回：字段作用域规则（§8.26）────────────────────────────────────
#
# 用户实测 bug 链：
#   1) "有 spec / 无 spec 选好后还是会影响所有 mat"；
#   2) "改为无 spec 应用再改回有 spec 应用，除了第一 mat 其他的 mat 的 spec
#       跟 env 还是被同步为第一 mat 的数据"。
# 成因：shader 家族被放进 scope 集合 ⇒ 单选按钮把所有块跨族转换 ⇒ 所有块的
# texSpecular/texEnv 被 with_shader pop 掉（数据真的丢了）⇒ 改回有 spec 时
# 只能拿当前块的掩膜去补，于是全被同步。
#
# 定案（§8.26f）：**shader 家族与纹理路径一样，只作用于当前块**；
# scope 复选框只管 cLuminosity/cDiffuse/cSpecular/cEnv/fShadowTransp。
# 混用 diffuse/spec 是正常的——面板本来就是逐块显示 shader 的。


def _panel_targets(blocks, scope_all: bool, sel_idx: int):
    """scope → 颜色参数的目标块下标序列（§8.26f：仅颜色/标量参数吃 scope）。"""
    if scope_all:
        return list(range(len(blocks)))
    return [sel_idx] if 0 <= sel_idx < len(blocks) else []


def missing_texspec(blocks, family: str, sel_idx: int,
                    tex_specular: str = "") -> bool:
    """当前块会跨族转成 spec **而面板没给 texSpecular**。

    True ⇒ 拒绝整个写回操作（`with_shader` 会补一个空 texSpecular 条目，
    `build_block` 原样写出 = 没有 spec 掩膜的坏块）。引擎没有"默认 spec 掩膜"
    这回事——`_DEF_TEX_ENV` 是我们 writer 的默认值、不是引擎事实，同理不能编。

    §8.26e：填了路径就不判 missing（用户实测"路径明明还在却被拦"）。
    §8.26f：转换只发生在当前块，所以只需看 sel_idx（不再看 scope）。
    """
    if family != "spec" or tex_specular:
        return False
    return 0 <= sel_idx < len(blocks) and blocks[sel_idx].shader_family != "spec"


def missing_texlumi(blocks, family: str, sel_idx: int,
                    tex_lumi: str = "") -> bool:
    """当前块会跨族转成 lumi **而面板没给 texLumiMap**。

    True ⇒ 拒绝整个写回操作（`with_shader` 会补一个空 texLumiMap 条目，
    `build_block` 原样写出 = 没有自发光图的坏块）。引擎没有"默认 lumi 图"，
    也不能拿 diffuse 顶替（§8.36b）。
    """
    if family != "lumi" or tex_lumi:
        return False
    return (0 <= sel_idx < len(blocks)
            and blocks[sel_idx].shader_family != "lumi")


def apply_panel(blocks, version: int, *, family: str, target: str,
                scope_all: bool, sel_idx: int,
                tex_diffuse: str, tex_specular: str, tex_env: str,
                c_lum, c_diff, c_spec, c_env, shadow: float, d9,
                tex_lumimap: str = ""):
    """按 §8.26f 作用域规则重算材质块列表（纯函数，不碰磁盘）。

    - 颜色/标量参数（cLuminosity/cDiffuse/cSpecular/cEnv/fShadowTransp）：
      按 scope（当前块 或 全部块）。
    - shader 家族（spec / diffuse / lumi 三选一）与四条纹理路径
      （texDiffuse/texSpecular/texEnv/texLumiMap）：**只当前块**。
    - 调用前先用 `missing_texspec()` / `missing_texlumi()` 把"转族但没给图"挡掉。
    """
    out = list(blocks)
    # ── 第 1 遍：颜色/标量参数（吃 scope），不碰 shader 结构 ──────────────
    for i in _panel_targets(out, scope_all, sel_idx):
        nb = out[i].with_shader(out[i].shader, version)   # 同族：结构不变
        if family == "spec" and out[i].shader_family == "spec":
            # 只写进确实是 spec 族的块，且只写该族模板里存在的参数：写进
            # diffuse/lumi 块（或写到 k_specular 没有的 cEnv）只会留下
            # build_block 永不序列化的幽灵条目（同 §8.26b 对纹理路径的处理）。
            if nb.has_entry("cSpecular"):
                nb.set("cSpecular", c_spec)
            if nb.has_entry("cEnv"):
                nb.set("cEnv", c_env)
        if nb.has_entry("cLuminosity"):
            nb.set("cLuminosity", c_lum)
        if nb.has_entry("cDiffuse"):
            nb.set("cDiffuse", c_diff)
        if nb.has_entry("fShadowTransp"):
            nb.set("fShadowTransp", shadow)
        if i == sel_idx:
            # DWORD 9-12 是**只读透传**（§8.24 定案无渲染消费者、面板已改
            # readonly）：面板显示的就是当前块自己的值，写回是恒等；跟着 scope
            # 写到别的块 = 把只读字段抹上去（回归测试第 7 项曾抓到）。
            nb.shader_params = set_shader_dword_floats(nb.shader_params, d9)
        out[i] = nb
    # ── 第 2 遍：shader 转换 + 纹理路径（只当前块）───────────────────────
    i = sel_idx
    if 0 <= i < len(out):
        b = out[i]
        converting = b.shader_family != family
        nb = b.with_shader(b.shader if not converting else target, version)
        if nb.has_entry("texDiffuse"):
            nb.set("texDiffuse", tex_diffuse)
        if family == "spec":
            # spec-only 条目：转成 spec 时是转换的必需输入（守卫已确保非空）；
            # k_specular / bump 族没有 texEnv，不塞幽灵条目。
            if tex_specular and nb.has_entry("texSpecular"):
                nb.set("texSpecular", tex_specular)
            if tex_env and nb.has_entry("texEnv"):
                nb.set("texEnv", tex_env)
        elif family == "lumi":
            # texLumiMap 是 lumi 族唯一的图（守卫已确保转换时非空）；已是 lumi
            # 的块清空输入框 ⇒ 保留原值（与 spec 掩膜同规则，§8.26）。
            if tex_lumimap and nb.has_entry("texLumiMap"):
                nb.set("texLumiMap", tex_lumimap)
        out[i] = nb
    return out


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
