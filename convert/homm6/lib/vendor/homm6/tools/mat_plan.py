#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mat_plan.py -- 逐材质决策表（KB 输出配方）。**只写计划，不改交付**。

输入（都已落在 out/）:
  out/mat_scan.json   每个单位的 §3 材质：参数块 5 值 + 贴图角色
  out/tex_stats.json  贴图像素统计（luma / alpha 直方）
  out/emis_stats.json 自发光贴图的亮斑统计（p8 / p32 / hot；缺文件时降级为"不发光"）

输出 `out/material_plan.json`：每个单位每个材质的最终写法
  family  k_diffuse | k_specularenvspecmask
  tex     texDiffuse 名
  lumi    k_diffuselumi 单遍时用的 emis（rules_version 4；albedo 全黑走这条，§12.10）
  lumi_base  true 表示该 k_diffuselumi 就是 base 块（构建时 c_diffuse=(1,1,1,1)）
  blend   0 不透明 / 1 加色 / 3 SRCALPHA+INVSRCALPHA
  flags   +0x20 位：bit0 双面、bit2 关 z-write
  overlay 追加的加色 pass 用的 emis 名
  overlay_diffuse  overlay 的 texDiffuse：基材质 RGB≈0 时用基材质自己（带 alpha 裁切），
                   否则留空 = 构建时用 black.dds。见 §12.9
  tag     分类标签（写报告用）
  loss    本块被丢弃的源信息（KB 无落点 / 贴图缺失 / 未解析 variant）

规则来源：
  * 幽灵族（p4=4）配方：kb-unsupported-features.md §19.4（AirElemental 游戏内验证）
  * alpha 裁切：同文 §9.4（`textures.sub` alpha + alpharef，**不改 bma 也能生效**）
  * 自发光 overlay：homm6/spec/material-families.md §12（2026-12-08 改口径：
    源侧无条件加项 ⇒ 判定只看"有没有非黑的 _emis"，不看平均亮度）
  * blend 语义：bma-material-format.md §1.5

用法:
    python -B tools/mat_plan.py [--scan ...] [--stats ...] [--emis ...] [-o out/material_plan.json]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
H6 = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

# ---- 阈值（每个都对应 §19 / §9.4 里验证过的观测） ----------------------------
A0_OPAQUE = 12.0        # 全透明像素 < 12%：当作不透明（Centaur 11% 仍不透明）
A0_CUT = 25.0           # 全透明像素 >= 25% 且 不透明像素 >= 25%：alpha 裁切
A255_SOLID = 25.0
# 自发光**没有**亮度阈值（material-families.md §12.3）：源侧 FWPhong.hlsl:244 是
# 无条件加项，判定只看"有没有非黑的 _emis"；旧 EMIS_LUMA/EMIS_RATIO 已删除。
GHOST_ALPHA_TARGET = 140.0   # 幽灵合成贴图的可见度下限（AirElemental 实测 145 可接受）
GHOST_ALPHA_MAX = 200.0      # 半透明族封顶，避免变成实心

# 双面：+0x20 bit0（bma-material-format.md §1.9）。写端按族模板的原始 flags 再 OR 这一位。


def tex(stats, name):
    if not name:
        return None
    s = stats.get(name.lower())
    if not s or "error" in s:
        return None
    return s


ROLE_SUFFIX = ("_diff", "_norm", "_spec", "_emis", "_env", "_mask")


def plain_texture(m):
    """材质里不带角色后缀的贴图（当作 diffuse 用）。

    角色贴图（`_norm`/`_mask`/`_spec`…）**不能**顶替 albedo：以前
    `material_texture()` 会取"第一个贴图"，把法线图当漫反射（`st_hazak_norm.dds`）。
    这里只认没有后缀的那张，剩下的交给模型级 default_tex。
    """
    for t in m.get("all") or []:
        low = t.lower()
        if not any(s in low for s in ROLE_SUFFIX):
            return t
    return ""


def decide(unit, m, stats, emis, have_norm=None, bump_enabled=False):
    """返回该材质的写法 dict。

    `emis` = emis_stats.json（自发光贴图的 p8/p32/hot）；缺条目即视为"不可用"。
    `have_norm(name)` 判断重建后的 RGB 法线是否已在交付贴图目录里（§13.6）；
    为 None 时一律当作没有（不要凭空把 `texNormal` 写进 BMA）。
    `bump_enabled` 默认 **False**：§13.22/§13.23 已证 KB 的单位渲染路径不喂
    `k_diffuseomnibump`/`k_bumpspecular` 的受光常量，写进去只会静默产出一个不生效的
    base（多一块、多 349 KB、多两条无用切线流）。要实验请显式传 `mat_plan.py --bump`。
    """
    p = m["p"]
    p4 = p[3]
    d = m["tex"].get("diff")
    e = m["tex"].get("emis")
    # §12.7 / FUN_00a2cb50 0xA2CE5B: `param_3 & 0x80` = NO_EMISSIVE_MAP -- the source
    # material disables its emissive map even though the texture name is still bound
    # (material-families.md「交付审计修复：NO_EMISSIVE_MAP 现在真正生效」).
    emis_disabled = bool(p[2] & 0x80)
    if emis_disabled:
        e = None
    spec = m["tex"].get("spec")
    nsrc = m["tex"].get("norm")
    sd, se = tex(stats, d), tex(stats, e)
    dl = sd["luma"] if sd else 0.0
    el = se["luma"] if se else 0.0

    rec = {"i": m["i"], "tag": "opaque", "family": "k_diffuse",
           "tex": d or plain_texture(m), "lumi": "", "overlay": "",
           "lumi_base": False,
           "overlay_diffuse": "",
           "norm": "", "bump": False, "bump_specenv": False,
           "blend": 0, "two_sided": False, "loss": []}
    if emis_disabled:
        rec["src_no_emis_map"] = True

    # ── 1. 幽灵 / 特效族（p4=4）：颜色与透明度拆开 ------------------------
    if p4 == 4:
        if e and (not d or el >= max(15.0, dl)):
            if d and sd and sd["a255"] < 60 and 15 < sd["a_mean"] < 245:
                # AirElemental / Wraith：RGB=emis，A=diff alpha（§19.4 已验证）
                rec.update(tag="ghost-composite", tex=ghost_name(d, e),
                           blend=3, two_sided=True)
                return rec
            if (not d) and se and se["a255"] < 60 and se["a_mean"] > 20:
                # Ghost_Celestial：只有 emis，alpha 自带柔边
                rec.update(tag="ghost-emis", tex=e, blend=3, two_sided=True)
                return rec
            # LightElemental：发光图几乎全透明（alpha 只用于加色）
            rec.update(tag="ghost-additive", tex=e or d or "", blend=1,
                       two_sided=True)
            return rec
        if d:
            rec.update(tag="ghost-diff", tex=d, blend=3, two_sided=True)
            return rec
        return rec

    # ── 2. 水 / 流体族（p4=3）---------------------------------------------
    if p4 == 3:
        if d:
            rec.update(tag="water", tex=d, blend=3, two_sided=True)
        return rec

    # ── 3. 普通族（p4=0/1）：先判 alpha，再判发光 -------------------------
    if d and sd:
        a0, a255 = sd["a0"], sd["a255"]
        # 2026-12-11：阈值下移到 A0_OPAQUE，补掉 12..25 且 a255>=25 的死区
        # （material-families.md「alpha 分类死区」；源标志位经交叉验证不可用）
        if a0 >= A0_OPAQUE and a255 >= A255_SOLID:
            # 镂空卡片（树叶/贴花/藤蔓）：bma 不变，靠 textures.sub alpha 生效
            rec.update(tag="alpha-test", two_sided=True)
        elif a0 >= A0_OPAQUE and a255 < A255_SOLID:
            rec.update(tag="alpha-blend", blend=3, two_sided=True)

    # 自发光（material-families.md §12.3 / §12.10）：源侧是无条件加项（FWPhong.hlsl:244），
    # 所以不做亮度门槛；只看"这张 emis 在交付里能不能用、是不是全黑"。
    # 基材质 albedo 不是全黑 -> base 不动，追加加色 overlay（§12.9）；
    # albedo 全黑 -> 直接发单遍 k_diffuselumi（§12.10：base 只是黑图 + 深度，
    # 加色层必须沿法线外扩，那一圈会把发光叠到背景上，饱和成白边）。
    if e:
        em = emis.get(e.lower())
        if not em or "error" in em:
            rec["loss"].append("emissive texture not in delivery: %s" % e)
        elif em["p8"] <= 0.0:
            rec["loss"].append("emissive map is black: %s" % e)
        elif d and sd and max(sd.get("rgb") or (255, 255, 255)) <= 8:
            rec.update(family="k_diffuselumi", lumi=e, lumi_base=True,
                       tag=rec["tag"] + "+emis-base")
        else:
            rec["overlay"] = e
            rec["tag"] = rec["tag"] + "+overlay"
            # §12.9：基材质 diffuse 本身带 alpha 掩膜时复用它当 overlay 的 texDiffuse。
            if d and sd and max(sd.get("rgb") or (255, 255, 255)) <= 8:
                rec["overlay_diffuse"] = d

    if spec and not rec.get("lumi_base"):
        rec["family"] = "k_specularenvspecmask"

    # ── 4. 法线（material-families.md §13）────────────────────────────────
    # 默认**不写**：§13.22/§13.23 已证 KB 的单位渲染路径不喂这两个族的受光常量
    # （type30 的 `oD0` 恒 0、bs 的 `c9` 从未被写），写进去只会多一块不生效的 base。
    # 只有 `mat_plan.py --bump` 才回到 rules_version 5 的行为（实验用）。
    if nsrc:
        if rec.get("lumi_base"):
            rec["loss"].append("normal: no consumer in k_diffuselumi")
        elif not bump_enabled:
            rec["loss"].append("normal: bump path disabled (material-families.md §13.22)")
        elif have_norm and have_norm(nsrc):
            rec["norm"] = nsrc
            rec["bump"] = True
            # spec → 另发一层 k_specularenvspecmask（§13.3）；没法线覆盖层这回事。
            rec["bump_specenv"] = bool(spec)
        else:
            rec["loss"].append("normal not in delivery: %s" % nsrc)
    return rec


def ghost_name(diff, emis):
    """合成贴图名：<diff stem>_ghostkb.dds（同一对贴图只生成一次）。"""
    stem = os.path.splitext(os.path.basename(diff or emis))[0]
    return stem + "_ghostkb.dds"


def ghost_jobs(units):
    jobs = {}
    for u, mats in units.items():
        for m in mats:
            if m["tag"] != "ghost-composite":
                continue
            src = m.get("_src") or {}
            jobs.setdefault(m["tex"], {"out": m["tex"], "diff": src.get("diff"),
                                       "emis": src.get("emis")})
    return [v for v in jobs.values() if v["diff"] and v["emis"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", default=os.path.join(H6, "out", "mat_scan.json"))
    ap.add_argument("--stats", default=os.path.join(H6, "out", "tex_stats.json"))
    ap.add_argument("--emis", default=os.path.join(H6, "out", "emis_stats.json"),
                    help="自发光贴图统计（emis_stats.py）；缺文件时所有发光块"
                         "都会进 loss，不猜")
    ap.add_argument("-o", "--out", default=os.path.join(H6, "out", "material_plan.json"))
    ap.add_argument("--norm-dir", default=os.path.join(H6, "delivery", "texture", "New"),
                    help="重建后的 RGB 法线目录（tools/norm_to_kb.py 的输出）")
    ap.add_argument("--norm-manifest",
                    default=os.path.join(H6, "out", "norm_rgb_manifest.json"),
                    help="重建记录（norm_to_kb.py 写）；**只有这里登记过的** "
                         "`_norm.dds` 才会被写进 texNormal（§13.6）")
    ap.add_argument("--bump", action="store_true",
                    help="显式打开法线 base（实验用）。默认关：§13.22/§13.23 已证 "
                         "KB 的单位渲染路径不喂这两族的受光常量，写进去只会产出"
                         "一个不生效的 base（多一块、多 349 KB、多两条无用切线流）")
    a = ap.parse_args()

    scan = json.load(open(a.scan, encoding="utf-8"))
    stats = json.load(open(a.stats, encoding="utf-8"))
    emis = {}
    if os.path.isfile(a.emis):
        emis = json.load(open(a.emis, encoding="utf-8"))
    else:
        print("[warn] %s 缺失：所有 emissive 块记 loss（先跑 tools/emis_stats.py）" % a.emis)

    # 可用法线 = manifest 里登记过 **且** 交付目录里还在的文件。
    # 只看"目录里存在"不够：交付目录本来就躺着未转换的 DXT5nm 文件
    # （`see_norm.dds` / `Celestial_upg_norm.dds` …），按 RGB 读会解错编码。
    man = {}
    if os.path.isfile(a.norm_manifest):
        man = {k.lower(): v for k, v in
               json.load(open(a.norm_manifest, encoding="utf-8")).items()}
    else:
        print("[warn] %s 缺失：本轮没有任何材质会写 texNormal（先跑 norm_to_kb.py）"
              % a.norm_manifest)
    norm_dir_set = set()
    if os.path.isdir(a.norm_dir):
        norm_dir_set = {n.lower() for n in os.listdir(a.norm_dir)}

    def have_norm(name):
        base = os.path.basename(name).lower() if name else ""
        if not base or base not in man:
            return False
        return base in norm_dir_set

    units = {}
    tags = collections.Counter()
    losses = collections.Counter()
    sub_entries = {}
    for u, rows in scan["units"].items():
        out = []
        for m in rows:
            r = decide(u, m, stats, emis, have_norm, bump_enabled=a.bump)
            nsrc = (m.get("tex") or {}).get("norm")
            if nsrc and not r.get("norm") and not any(
                    str(x).startswith("normal") for x in (r.get("loss") or [])):
                # ghost/water 分支在 §4 之前就 return 了：这里补一条显式丢弃记录，
                # 满足 bma-material-format.md §1.9.4 §5「禁止静默丢弃 normal」（§11.5）
                r["loss"].append("normal dropped (%s): %s" % (r.get("tag"), nsrc))
            if r["tag"] == "ghost-composite":
                r["_src"] = {"diff": m["tex"].get("diff"), "emis": m["tex"].get("emis")}
            for item in r.get("loss") or []:
                losses[item.split(":")[0]] += 1
            out.append(r)
            tags[r["tag"]] += 1
            if r["tag"].startswith("alpha-test"):
                name = m["tex"].get("diff")
                if name:
                    sub_entries[name] = u
        units[u] = out

    jobs = ghost_jobs(units)
    plan = {
        "rules_version": 6,
        "thresholds": {"a0_opaque": A0_OPAQUE, "a0_cut": A0_CUT,
                       "a255_solid": A255_SOLID,
                       "ghost_alpha_target": GHOST_ALPHA_TARGET,
                       "ghost_alpha_max": GHOST_ALPHA_MAX},
        "units": units,
        "ghost_jobs": jobs,
        "textures_sub": sorted(sub_entries.items()),
        "summary": {"tags": dict(tags),
                    "losses": dict(losses),
                    "units": len(units),
                    "materials": sum(len(v) for v in units.values()),
                    "overlay_materials": sum(1 for v in units.values()
                                             for r in v if r.get("overlay")),
                    "overlay_reuse_base": sum(1 for v in units.values()
                                              for r in v if r.get("overlay_diffuse")),
                    "emis_single_pass": sum(1 for v in units.values()
                                            for r in v if r.get("lumi_base")),
                    "bump": sum(1 for v in units.values()
                                for r in v if r.get("bump")),
                    "bump_specenv": sum(1 for v in units.values()
                                        for r in v if r.get("bump_specenv")),
                    "ghost_textures": len(jobs),
                    "textures_sub": len(sub_entries)},
    }
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, ensure_ascii=False, indent=0)
    print("[done] -> %s" % a.out)
    print("  材质 %d（%d 个单位）" % (plan["summary"]["materials"], len(units)))
    for k, v in sorted(tags.items(), key=lambda kv: -kv[1]):
        print("  %-20s %5d" % (k, v))
    for k, v in sorted(losses.items(), key=lambda kv: -kv[1]):
        print("  loss: %-24s %5d" % (k, v))
    print("  bump 材质 %d（其中带 spec/env 覆盖层 %d）；单遍 emis %d"
          % (plan["summary"]["bump"], plan["summary"]["bump_specenv"],
             plan["summary"]["emis_single_pass"]))
    print("  合成贴图 %d 张；textures.sub 条目 %d 个"
          % (len(jobs), len(sub_entries)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
