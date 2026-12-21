"""22 个材质族的简短使用说明（viewer 面板用）。

只写面向使用的用途/关键贴图/显示限制；不展示内部实现细节。
"""
from __future__ import annotations

FAMILY_DOCS = {
    "k_alphadecal": {
        "zh": "透明贴花：适合把图案、痕迹贴到其他表面上。主要用漫反射贴图和 cColor 染色。",
        "en": "Transparent decal: for patterns or marks placed over other surfaces. Uses the diffuse map and cColor tint.",
        "ru": "Прозрачная декаль: узоры и следы поверх других поверхностей. Использует diffuse-текстуру и оттенок cColor.",
    },
    "k_alphadecalhf": {
        "zh": "透明贴花的另一种版本，用法与 k_alphadecal 相同。",
        "en": "Another transparent-decal variant; use it the same way as k_alphadecal.",
        "ru": "Другой вариант прозрачной декали; используется так же, как k_alphadecal.",
    },
    "k_bumpomni": {
        "zh": "带法线贴图的漫反射材质。法线图放在 texMixed；texBump/texSpecular 不使用。查看器暂不显示法线效果。",
        "en": "Diffuse with a normal map. Put the normal map in texMixed; texBump/texSpecular are unused. The viewer does not show normal mapping yet.",
        "ru": "Diffuse с картой нормалей. Нормаль кладётся в texMixed; texBump/texSpecular не используются. Viewer пока не показывает нормали.",
    },
    "k_bumpspecular": {
        "zh": "带法线贴图和固定高光的漫反射材质。法线图放在 texMixed。查看器暂不显示法线和高光细节。",
        "en": "Diffuse with a normal map and constant specular. Put the normal map in texMixed. The viewer does not show normal or specular detail yet.",
        "ru": "Diffuse с картой нормалей и постоянным бликом. Нормаль кладётся в texMixed. Viewer пока не показывает нормали и блики.",
    },
    "k_diffuse": {
        "zh": "最常用的基础材质：漫反射贴图 + 颜色/亮度。不知道选什么时先用它。",
        "en": "The usual base material: diffuse map plus color/brightness. Start here if unsure.",
        "ru": "Обычный базовый материал: diffuse-текстура + цвет/яркость. Если не знаете, что выбрать — начните с него.",
    },
    "k_diffuseclip": {
        "zh": "可裁切的漫反射材质，额外使用地形混色贴图。查看器只显示主漫反射贴图。",
        "en": "Clippable diffuse with an extra terrain-blend map. The viewer shows only the main diffuse map.",
        "ru": "Diffuse с обрезкой и дополнительной картой смешивания. Viewer показывает только основную diffuse-текстуру.",
    },
    "k_diffuselumi": {
        "zh": "自发光材质：在漫反射上叠加 texLumiMap，适合发光图案、灯带、眼睛等。",
        "en": "Emissive material: adds texLumiMap over the diffuse. Good for glowing patterns, strips and eyes.",
        "ru": "Эмиссивный материал: texLumiMap добавляется поверх diffuse. Подходит для свечения, полос и глаз.",
    },
    "k_diffusemasklumi": {
        "zh": "自发光变体：发光会被表面颜色压暗，暗处仍然发黑。不要和 k_diffuselumi 当同一种用。",
        "en": "Emissive variant: the glow is darkened by the surface color, so dark areas stay dark. Do not treat it as k_diffuselumi.",
        "ru": "Вариант эмиссии: свечение затемняется цветом поверхности, тёмные места остаются тёмными. Не заменяйте им k_diffuselumi.",
    },
    "k_diffuseomnibump": {
        "zh": "PBR 默认材质：漫反射 + 法线（texNormal），适合带法线的角色和道具。查看器暂不显示法线效果。",
        "en": "Default PBR material: diffuse + normal (texNormal), for characters and props that have a normal map. The viewer does not show normal mapping yet.",
        "ru": "PBR по умолчанию: diffuse + нормаль (texNormal) для персонажей и предметов с картой нормалей. Viewer пока не показывает нормали.",
    },
    "k_landscape": {
        "zh": "地形材质：6 层地表贴图 + 云层 + 各层凹凸。查看器只显示第 0 层地表，其他层要进游戏看。",
        "en": "Terrain: six surface layers + clouds + per-layer bumps. The viewer shows only layer 0; check the game for the rest.",
        "ru": "Ландшафт: 6 слоёв поверхности + облака + рельеф по слоям. Viewer показывает только слой 0; остальное смотрите в игре.",
    },
    "k_levelsdiffuse": {
        "zh": "关卡几何的基础漫反射材质，用法同 k_diffuse。",
        "en": "Base diffuse for level geometry; use it like k_diffuse.",
        "ru": "Базовый diffuse для геометрии уровня; используется как k_diffuse.",
    },
    "k_levelsspecial": {
        "zh": "关卡特殊材质：漫反射 + 地形混色。查看器只显示主漫反射贴图。",
        "en": "Special level material: diffuse plus terrain blending. The viewer shows only the main diffuse map.",
        "ru": "Специальный материал уровня: diffuse + смешивание ландшафта. Viewer показывает только основную diffuse-текстуру.",
    },
    "k_skyarena": {
        "zh": "天空/竞技场背景材质，主要用漫反射贴图和颜色。",
        "en": "Sky/arena background material; mainly the diffuse map and color.",
        "ru": "Материал неба/арены: в основном diffuse-текстура и цвет.",
    },
    "k_skydiffuse": {
        "zh": "天空材质，带雾参数。查看器暂不显示天空雾。",
        "en": "Sky material with fog parameters. The viewer does not show sky fog yet.",
        "ru": "Материал неба с параметрами тумана. Viewer пока не показывает туман.",
    },
    "k_solid": {
        "zh": "纯色/实体道具材质：漫反射贴图乘 cColor 着色。",
        "en": "Solid/prop material: diffuse map tinted by cColor.",
        "ru": "Материал сплошного предмета: diffuse-текстура, окрашенная cColor.",
    },
    "k_specular": {
        "zh": "漫反射 + 高光贴图，没有环境反射。适合干涩、非金属表面。",
        "en": "Diffuse plus specular map, no environment reflection. Good for dry, non-metal surfaces.",
        "ru": "Diffuse + карта бликов, без отражения окружения. Подходит для сухих неметаллических поверхностей.",
    },
    "k_specularenv": {
        "zh": "漫反射 + 高光 + 环境反射。适合金属、玻璃、湿润表面。",
        "en": "Diffuse + specular + environment reflection. Good for metal, glass and wet surfaces.",
        "ru": "Diffuse + блики + отражение окружения. Подходит для металла, стекла и влажных поверхностей.",
    },
    "k_specularenvmask": {
        "zh": "漫反射 + 高光 + 环境反射，并用 texEnvmask 控制哪些区域反射。查看器暂不显示遮罩。",
        "en": "Diffuse + specular + environment reflection, with texEnvmask controlling where reflection appears. The viewer does not show the mask yet.",
        "ru": "Diffuse + блики + отражение, а texEnvmask задаёт области отражения. Viewer пока не показывает маску.",
    },
    "k_specularenvspecmask": {
        "zh": "常用高光材质：高光贴图同时作为遮罩，并带环境反射。角色盔甲、金属件常用。",
        "en": "Common specular material: the specular map also acts as a mask, with environment reflection. Often used for armor and metal parts.",
        "ru": "Обычный материал с бликами: карта бликов также служит маской, есть отражение окружения. Часто для брони и металла.",
    },
    "k_specularenvspecmask_uvanim": {
        "zh": "与 k_specularenvspecmask 相同，额外支持 UV 动画。查看器暂不播放 UV 动画。",
        "en": "Same as k_specularenvspecmask, with UV animation. The viewer does not play UV animation yet.",
        "ru": "То же, что k_specularenvspecmask, плюс UV-анимация. Viewer пока не проигрывает UV-анимацию.",
    },
    "k_texture": {
        "zh": "最简单的纹理材质：只有漫反射贴图和颜色，没有亮度/法线/高光参数。",
        "en": "Simplest textured material: only a diffuse map and color; no brightness, normal or specular parameters.",
        "ru": "Простейший материал: только diffuse-текстура и цвет; без яркости, нормалей и бликов.",
    },
    "k_treeleaf": {
        "zh": "树叶/植被材质：用漫反射贴图的 alpha 做镂空裁切。",
        "en": "Tree/foliage material: uses the diffuse map's alpha for cutout.",
        "ru": "Материал листвы: alpha diffuse-текстуры используется для вырезания.",
    },
}


# 参数说明：同名的参数在不同族里通常语义相同；族专属差异由族简介兜底。
PARAM_DOCS = {
    "texDiffuse": ("基础颜色/漫反射贴图", "Base color / diffuse map"),
    "texMixed": ("法线或混合贴图；在 bump 族里当法线用", "Normal/mixed map; used as a normal map in bump families"),
    "texNormal": ("法线贴图", "Normal map"),
    "texBump": ("旧法线贴图槽；多数族不使用", "Legacy normal slot; unused by most families"),
    "texSpecular": ("高光/遮罩贴图", "Specular / mask map"),
    "texEnv": ("环境反射贴图（cubemap）", "Environment reflection map (cubemap)"),
    "texEnvmask": ("环境反射遮罩", "Environment reflection mask"),
    "texLumiMap": ("自发光贴图", "Emissive map"),
    "texLandscape": ("地形混色贴图", "Terrain blend map"),
    "texLand": ("附加地表贴图", "Extra terrain map"),
    "texClouds": ("云层贴图", "Cloud map"),
    "cColor": ("颜色 tint", "Color tint"),
    "cLuminosity": ("亮度/自发光系数", "Brightness / emissive factor"),
    "cDiffuse": ("漫反射颜色", "Diffuse color"),
    "cSpecular": ("高光颜色/强度", "Specular color / strength"),
    "cEnv": ("环境反射强度/颜色", "Environment reflection strength / color"),
    "fHeightScale": ("高度/压平参数", "Height / flattening scale"),
    "fShadowTransp": ("阴影透明度", "Shadow transparency"),
    "fCloudsIntensity": ("云层强度", "Cloud intensity"),
    "fSpecularPower": ("高光锐度", "Specular sharpness"),
    "vCameraPos": ("相机位置向量", "Camera position vector"),
    "vClipBounds": ("裁切范围", "Clip bounds"),
    "vTexClouds": ("云层纹理坐标/变换", "Cloud UV / transform"),
    "vGeo1": ("地形几何参数 1", "Terrain geometry parameter 1"),
    "vGeo2": ("地形几何参数 2", "Terrain geometry parameter 2"),
    "vGeo3": ("地形几何参数 3", "Terrain geometry parameter 3"),
    "fogCW": ("雾参数 1", "Fog parameter 1"),
    "fogCW2": ("雾参数 2", "Fog parameter 2"),
    "fogColor": ("雾颜色", "Fog color"),
    "fogInfo": ("雾信息", "Fog info"),
    "tgDiffuse": ("漫反射 UV 变换（只读）", "Diffuse UV transform (read-only)"),
    "tgSpecular": ("高光 UV 变换（只读）", "Specular UV transform (read-only)"),
    "tgLumiMap": ("自发光 UV 变换（只读）", "Emissive UV transform (read-only)"),
    "tgMixed": ("混合/法线 UV 变换（只读）", "Mixed/normal UV transform (read-only)"),
}
for _i in range(6):
    PARAM_DOCS[f"texLayer{_i}"] = (
        f"地形第 {_i} 层贴图", f"Terrain layer {_i} texture")
    PARAM_DOCS[f"texBump{_i}"] = (
        f"地形第 {_i} 层凹凸贴图", f"Terrain layer {_i} bump map")
    PARAM_DOCS[f"vTex{_i}"] = (
        f"第 {_i} 层纹理坐标/变换", f"Layer {_i} UV / transform")


HEADER_DOCS = {
    "alpharef": ("Alpha 裁切阈值：0–255，越大越容易裁掉透明像素",
                 "Alpha cutoff: 0–255; higher values discard more transparent pixels"),
    "blend": ("混合模式：0=不透明，1–6 为不同透明/叠加方式",
              "Blend mode: 0=opaque, 1–6 are transparency/additive modes"),
    "opacity": ("整体不透明度：0–255", "Overall opacity: 0–255"),
    "flags": ("原始标志位；双面、写深度和动画开关都在这里",
              "Raw flags; two-sided, depth writes and animation switches live here"),
    "two_sided": ("双面显示；关闭后只画正面", "Two-sided; turn off to draw front faces only"),
    "write_depth": ("是否写入深度；透明叠加通常关闭", "Write depth; usually off for transparent overlays"),
    "opacity_anim": ("启用 opacity 闪烁曲线", "Enable the opacity blinking curve"),
    "texgen_anim": ("启用 UV 变换动画", "Enable UV transform animation"),
    "opacity_curve": ("7 个值：fade_min, fade_max, jitter, period_min, period_max, elapsed, period",
                      "Seven values: fade_min, fade_max, jitter, period_min, period_max, elapsed, period"),
}


def header_doc(key: str, lang: str = "zh") -> str:
    pair = HEADER_DOCS.get(key)
    if not pair:
        return ""
    return pair[0] if lang == "zh" else pair[1]


def param_doc(key: str, lang: str = "zh") -> str:
    pair = PARAM_DOCS.get(key)
    if not pair:
        return ""
    return pair[0] if lang == "zh" else pair[1]


def family_doc(key: str, lang: str = "zh") -> str:
    d = FAMILY_DOCS.get(key, {})
    return d.get(lang) or d.get("en") or d.get("zh") or ""
