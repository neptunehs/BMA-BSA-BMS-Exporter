#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。供 gui_convert.py 使用：

 from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES

 label = ttk.Label(main, text=L("lbl_glb_file"))
...
 lang.set("en") # 运行时切换（触发已注册的回调刷新界面文本）

默认语言跟随系统 locale：zh → 中文；ru → 俄文；其他 → 英文。
locale 按 "_" 前段匹配（zh_CN.UTF-8 / ru_RU.cp1251 等带编码后缀的情况）。
"""

from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")

# 下拉框里显示的语言名（各语言下保持自身写法，不需要翻译）
LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
    "ru": "Русский",
}


def detect_language() -> str:
    """按系统 locale 检测默认语言：zh → 中文，ru → 俄文，其他 → 英文。"""
    try:
        raw = locale.getdefaultlocale()[0] or ""
    except Exception:
        raw = ""
    if not raw:
        # 极少数环境 getdefaultlocale 不可用时的兜底
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    if code == "zh":
        return "zh"
    if code == "ru":
        return "ru"
    return "en"


STRINGS: dict = {
    "zh": {
        # ── 通用 ────────────────────────────────────────────────
        "lang_label": "语言:",
        "all_files": "所有文件",
        "notice": "提示",
        "input_error": "输入错误",

        # ── GUI：GLB → BMA/BSA 转换 ─────────────────────────────
        "title_convert": "GLB → BMA / BSA 转换",
        "lbl_glb_file": "GLB 文件（单选）:",
        "btn_browse": "选择...",
        "lbl_out_name": "输出名:",
        "hint_out_name": "（默认 = GLB 文件名；自动补 .bma / .bsa）",
        "lbl_out_dir": "输出文件夹:",
        "lbl_gs_mesh": "game-scale（mesh）:",
        "lbl_gs_anim": "game-scale（anim）:",
        "hint_game_scale": "Blender 导出已标定（0.75 / 75）；mesh2motion 等非 "
                           "Blender GLB 的 game-scale 未标定，待后续处理",
        "chk_gen_bsa": "若 GLB 含动画则同时生成 BSA",
        "chk_gen_cms": "生成碰撞网格（.cms）",
        "chk_reorder": "恢复原版骨序（reorder）",
        "hint_reorder": "勾选后按原版 BMA 骨序重排读回 BMA（Blender 导出会重排 "
                        "joints，不恢复则配原版 BSA 会动画扭曲）",
        "lbl_reorder_bma": "原版 BMA 基准文件:",
        "dlg_reorder_title": "选择原版 BMA 基准文件",
        "warn_no_reorder_bma": "请选择原版 BMA 基准文件（勾选恢复原版骨序时）",
        "warn_reorder_not_found": "原版 BMA 基准文件不存在：\n{path}",
        "chk_imp_params": "导入材质参数（extras.gameMaterial）",
        "hint_imp_params": "材质块亮度/颜色参数经 GLB 的 material extras 携带，读回 "
                           "时恢复原版值；勾选时环境贴图用 GLB extras（tex-env 置灰），"
                           "不勾时可手输 tex-env",
        "hint_params_edit": "如需自行修改材质参数，请使用 gui_bma_edit.py",
        "opt_imp_extras": "从 GLB extras",
        "opt_imp_json": "从 JSON 文件",
        "lbl_imp_json": "参数 JSON 文件:",
        "dlg_imp_json_title": "选择材质参数 JSON 文件",
        "ft_json": "JSON 文件",
        "hint_tex_env": "（勾选导入参数时置灰；留空且未勾选时自动生成中性 cubemap）",
        "log_tex_env_gen": "[info] 生成中性环境贴图 {env}（make_cubemap）...",
        "err_env_gen_fail": "环境贴图生成失败（退出码 {code}）：\n{log}",
        "status_convert_cms": "正在生成碰撞网格 ...",
        "err_cms_fail": "碰撞网格生成失败（退出码 {code}）：\n{log}",
        "btn_convert": "开始转换",
        "status_ready": "就绪",
        "lbl_log": "转换日志:",
        "dlg_glb_title": "选择 GLB 文件",
        "dlg_outdir_title": "选择输出文件夹",
        "ft_glb": "GLB 文件",
        "err_gs_nan": "game-scale 必须是数字",
        "warn_no_glb": "请选择 GLB 文件",
        "warn_no_outdir": "请选择输出文件夹",
        "warn_no_name": "输出名不能为空",
        "status_probe": "正在探测 GLB 动画 ...",
        "log_no_anim": "[info] GLB 无动画，跳过 BSA 生成",
        "log_probe_warn": "[warning] GLB 解析失败（{e}），无法探测动画，跳过 BSA 生成",
        "status_convert_bma": "正在转换 BMA ...",
        "log_start_convert": "开始转换：GLB={glb}",
        "log_gs": "输出目录：{out_dir}  mesh game-scale={mesh_gs}  "
                  "anim game-scale={anim_gs}",
        "err_bma_fail": "BMA 转换失败（退出码 {code}）：\n{log}",
        "status_convert_bsa": "正在转换 BSA ...",
        "err_bsa_fail": "BSA 转换失败（退出码 {code}）：\n{log}",
        "status_done_bma": "完成：{bma} 已写入 {out_dir}",
        "status_done_both": "完成：{bma} + {n} 个 BSA 已写入 {out_dir}",
        "status_done_bma_bsa_cms": "完成：{bma} + BSA + CMS 已写入 {out_dir}",
        "status_done_bma_cms": "完成：{bma} + CMS 已写入 {out_dir}",
        "log_all_done": "[完成] 全部转换成功",
        "err_exception": "转换异常：\n{e}",
        "err_timeout": "[error] 转换超时（>1 小时）",
        "err_no_python": "[error] 找不到 python/脚本：{e}",
        "err_convert_fail_title": "转换失败",
        "status_fail": "转换失败",

        # ── GUI 2：BMA 材质参数（bma_material_edit / gui_bma_edit） ────
        "title_bma_edit": "BMA 材质参数调整",
        "lbl_bma_file": "BMA 文件:",
        "btn_browse2": "浏览...",
        "btn_load": "加载",
        "lbl_shader_mode": "材质模式:",
        "radio_spec": "有 spec（k_specularenvspecmask，11 条）",
        "radio_diff": "无 spec（k_diffuse，6 条）",
        "status_please_load": "请选择 BMA 文件",
        "frame_spec_params": "k_specularenvspecmask 参数",
        "frame_diff_params": "k_diffuse 参数",
        "lbl_tex_diffuse": "texDiffuse（漫反射贴图）:",
        "lbl_tex_specular": "texSpecular（高光贴图）:",
        "lbl_tex_env": "texEnv（环境贴图）:",
        "lbl_shadow": "fShadowTransp（阴影透明）:",
        "lbl_dword9": "shader DWORD 9-12（float）:",
        "lbl_dwords_ro": "shader 其余 DWORD（只读）:",
        "btn_save_as": "另存为新文件...",
        "dlg_bma_open_title": "选择 BMA 文件",
        "dlg_bma_save_title": "另存为 BMA",
        "ft_bma": "BMA 文件",
        "warn_no_file": "请先选择 BMA 文件",
        "err_unsupported_title": "不支持的 BMA",
        "err_read_title": "读取失败",
        "err_read_body": "读取 BMA 失败：\n{e}",
        "status_loaded": "已加载 {name}（{count} 个材质块，{shader}）——修改将应用到所有材质块",
        "err_invalid_float": "请输入有效的数值（float）",
        "err_save_title": "保存失败",
        "err_save_body": "写入 BMA 失败：\n{e}",
        "status_saved": "已保存到 {name}（原文件未改动）",
        "info_done": "完成",
        "info_saved_body": "已保存到：\n{path}",
        "f4_luminosity": "cLuminosity（亮度）",
        "f4_diffuse": "cDiffuse（漫反射颜色）",
        "f4_specular": "cSpecular（高光颜色）",
        "f4_env": "cEnv（环境颜色）",
    },

    "en": {
        # ── Common ──────────────────────────────────────────────
        "lang_label": "Language:",
        "all_files": "All files",
        "notice": "Notice",
        "input_error": "Input error",

        # ── GUI: GLB → BMA/BSA convert ──────────────────────────
        "title_convert": "GLB → BMA / BSA Converter",
        "lbl_glb_file": "GLB file (single):",
        "btn_browse": "Browse...",
        "lbl_out_name": "Output name:",
        "hint_out_name": "(default = GLB file name; .bma / .bsa added automatically)",
        "lbl_out_dir": "Output folder:",
        "lbl_gs_mesh": "game-scale (mesh):",
        "lbl_gs_anim": "game-scale (anim):",
        "hint_game_scale": "Blender exports are calibrated (0.75 / 75); "
                           "non-Blender GLB (mesh2motion etc.) game-scale is "
                           "NOT calibrated — to be handled later",
        "chk_gen_bsa": "Also generate BSA if the GLB contains animations",
        "chk_gen_cms": "Generate collision mesh (.cms)",
        "chk_reorder": "Restore original bone order (reorder)",
        "hint_reorder": "When checked, the read-back BMA is reordered to the "
                        "original BMA's bone order (Blender re-exports joints "
                        "in a different order; without this, pairing with the "
                        "ORIGINAL BSA distorts animation)",
        "lbl_reorder_bma": "Original BMA reference:",
        "dlg_reorder_title": "Select the original BMA reference file",
        "warn_no_reorder_bma": "Please select the original BMA reference file "
                               "(when restoring bone order)",
        "warn_reorder_not_found": "Original BMA reference file not found:\n{path}",
        "chk_imp_params": "Import material params (extras.gameMaterial)",
        "hint_imp_params": "Material-block brightness/color params are carried in "
                           "the GLB material extras and restored on read-back; "
                           "when checked the env cubemap comes from the GLB "
                           "extras (tex-env disabled), when unchecked you can "
                           "type a tex-env name",
        "hint_params_edit": "To edit material params yourself, use gui_bma_edit.py",
        "opt_imp_extras": "From GLB extras",
        "opt_imp_json": "From JSON file",
        "lbl_imp_json": "Params JSON file:",
        "dlg_imp_json_title": "Select material-params JSON file",
        "ft_json": "JSON files",
        "hint_tex_env": "(disabled when importing params; when unchecked and "
                        "empty, a neutral cubemap is auto-generated)",
        "log_tex_env_gen": "[info] Generating neutral env cubemap {env} "
                           "(make_cubemap) ...",
        "err_env_gen_fail": "Env cubemap generation failed (exit code {code}):\n{log}",
        "status_convert_cms": "Generating collision mesh ...",
        "err_cms_fail": "Collision mesh generation failed (exit code {code}):\n{log}",
        "btn_convert": "Convert",
        "status_ready": "Ready",
        "lbl_log": "Conversion log:",
        "dlg_glb_title": "Select GLB file",
        "dlg_outdir_title": "Select output folder",
        "ft_glb": "GLB files",
        "err_gs_nan": "game-scale must be a number",
        "warn_no_glb": "Please select the GLB file",
        "warn_no_outdir": "Please select the output folder",
        "warn_no_name": "Output name must not be empty",
        "status_probe": "Probing GLB animations ...",
        "log_no_anim": "[info] GLB has no animation, skipping BSA generation",
        "log_probe_warn": "[warning] Failed to parse GLB ({e}); cannot probe "
                          "animations, skipping BSA generation",
        "status_convert_bma": "Converting BMA ...",
        "log_start_convert": "Start conversion: GLB={glb}",
        "log_gs": "Output dir: {out_dir}  mesh game-scale={mesh_gs}  "
                  "anim game-scale={anim_gs}",
        "err_bma_fail": "BMA conversion failed (exit code {code}):\n{log}",
        "status_convert_bsa": "Converting BSA ...",
        "err_bsa_fail": "BSA conversion failed (exit code {code}):\n{log}",
        "status_done_bma": "Done: {bma} written to {out_dir}",
        "status_done_both": "Done: {bma} + {n} BSA written to {out_dir}",
        "status_done_bma_bsa_cms": "Done: {bma} + BSA + CMS written to {out_dir}",
        "status_done_bma_cms": "Done: {bma} + CMS written to {out_dir}",
        "log_all_done": "[done] All conversions succeeded",
        "err_exception": "Conversion error:\n{e}",
        "err_timeout": "[error] conversion timed out (>1 hour)",
        "err_no_python": "[error] python/script not found: {e}",
        "err_convert_fail_title": "Conversion failed",
        "status_fail": "Conversion failed",

        # ── GUI 2: BMA material parameters (bma_material_edit / gui_bma_edit)
        "title_bma_edit": "BMA Material Parameters",
        "lbl_bma_file": "BMA file:",
        "btn_browse2": "Browse...",
        "btn_load": "Load",
        "lbl_shader_mode": "Material mode:",
        "radio_spec": "With spec (k_specularenvspecmask, 11 entries)",
        "radio_diff": "Without spec (k_diffuse, 6 entries)",
        "status_please_load": "Please select a BMA file",
        "frame_spec_params": "k_specularenvspecmask parameters",
        "frame_diff_params": "k_diffuse parameters",
        "lbl_tex_diffuse": "texDiffuse (diffuse texture):",
        "lbl_tex_specular": "texSpecular (specular texture):",
        "lbl_tex_env": "texEnv (environment texture):",
        "lbl_shadow": "fShadowTransp (shadow transparency):",
        "lbl_dword9": "shader DWORD 9-12 (float):",
        "lbl_dwords_ro": "other shader DWORDs (read-only):",
        "btn_save_as": "Save as new file...",
        "dlg_bma_open_title": "Select BMA file",
        "dlg_bma_save_title": "Save BMA as",
        "ft_bma": "BMA files",
        "warn_no_file": "Please select a BMA file first",
        "err_unsupported_title": "Unsupported BMA",
        "err_read_title": "Read failed",
        "err_read_body": "Failed to read BMA:\n{e}",
        "status_loaded": "Loaded {name} ({count} material block(s), {shader}) — "
                         "changes apply to all blocks",
        "err_invalid_float": "Please enter valid numbers (float)",
        "err_save_title": "Save failed",
        "err_save_body": "Failed to write BMA:\n{e}",
        "status_saved": "Saved to {name} (original file unchanged)",
        "info_done": "Done",
        "info_saved_body": "Saved to:\n{path}",
        "f4_luminosity": "cLuminosity (brightness)",
        "f4_diffuse": "cDiffuse (diffuse color)",
        "f4_specular": "cSpecular (specular color)",
        "f4_env": "cEnv (environment color)",
    },

    "ru": {
        # ── Общее ───────────────────────────────────────────────
        "lang_label": "Язык:",
        "all_files": "Все файлы",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",

        # ── GUI: Конвертация GLB → BMA/BSA ──────────────────────
        "title_convert": "Конвертер GLB → BMA / BSA",
        "lbl_glb_file": "Файл GLB (один):",
        "btn_browse": "Обзор...",
        "lbl_out_name": "Имя выходного файла:",
        "hint_out_name": "(по умолчанию = имя GLB-файла; .bma / .bsa "
                         "добавляются автоматически)",
        "lbl_out_dir": "Выходная папка:",
        "lbl_gs_mesh": "game-scale (mesh):",
        "lbl_gs_anim": "game-scale (anim):",
        "hint_game_scale": "Экспорт из Blender откалиброван (0.75 / 75); "
                           "для не-Blender GLB (mesh2motion и т.п.) game-scale "
                           "НЕ откалиброван — будет обработан позже",
        "chk_gen_bsa": "Также создавать BSA, если в GLB есть анимации",
        "chk_gen_cms": "Создавать collision mesh (.cms)",
        "chk_reorder": "Восстановить исходный порядок костей (reorder)",
        "hint_reorder": "При включении прочитанный BMA переупорядочивается по "
                        "порядку костей исходного BMA (Blender переэкспортирует "
                        "joints в другом порядке; без этого сочетание с "
                        "ИСХОДНЫМ BSA искажает анимацию)",
        "lbl_reorder_bma": "Исходный файл BMA (эталон):",
        "dlg_reorder_title": "Выберите исходный файл BMA (эталон)",
        "warn_no_reorder_bma": "Выберите исходный файл BMA (эталон) — при "
                               "восстановлении порядка костей",
        "warn_reorder_not_found": "Исходный файл BMA не найден:\n{path}",
        "chk_imp_params": "Импортировать параметры материала "
                          "(extras.gameMaterial)",
        "hint_imp_params": "Параметры яркости/цвета блока материала переносятся "
                           "в extras материала GLB и восстанавливаются при "
                           "обратном чтении; при включённой галочке cubemap "
                           "окружения берётся из extras GLB (поле tex-env "
                           "отключено), без галочки можно ввести tex-env",
        "hint_params_edit": "Чтобы изменить параметры материала вручную, "
                            "используйте gui_bma_edit.py",
        "opt_imp_extras": "Из extras GLB",
        "opt_imp_json": "Из JSON-файла",
        "lbl_imp_json": "JSON-файл параметров:",
        "dlg_imp_json_title": "Выберите JSON-файл параметров материала",
        "ft_json": "JSON-файлы",
        "hint_tex_env": "(отключено при импорте параметров; без галочки и при "
                        "пустом значении автоматически генерируется нейтральный "
                        "cubemap)",
        "log_tex_env_gen": "[инфо] Генерация нейтрального cubemap {env} "
                           "(make_cubemap) ...",
        "err_env_gen_fail": "Ошибка генерации cubemap (код {code}):\n{log}",
        "status_convert_cms": "Создание collision mesh ...",
        "err_cms_fail": "Ошибка создания collision mesh (код {code}):\n{log}",
        "btn_convert": "Конвертировать",
        "status_ready": "Готово",
        "lbl_log": "Журнал конвертации:",
        "dlg_glb_title": "Выберите файл GLB",
        "dlg_outdir_title": "Выберите выходную папку",
        "ft_glb": "Файлы GLB",
        "err_gs_nan": "game-scale должно быть числом",
        "warn_no_glb": "Выберите файл GLB",
        "warn_no_outdir": "Выберите выходную папку",
        "warn_no_name": "Имя выходного файла не может быть пустым",
        "status_probe": "Проверка анимаций GLB ...",
        "log_no_anim": "[инфо] В GLB нет анимаций, пропуск создания BSA",
        "log_probe_warn": "[предупреждение] Не удалось разобрать GLB ({e}); "
                          "проверка анимаций невозможна, пропуск создания BSA",
        "status_convert_bma": "Конвертация BMA ...",
        "log_start_convert": "Начало конвертации: GLB={glb}",
        "log_gs": "Выходная папка: {out_dir}  mesh game-scale={mesh_gs}  "
                  "anim game-scale={anim_gs}",
        "err_bma_fail": "Ошибка конвертации BMA (код {code}):\n{log}",
        "status_convert_bsa": "Конвертация BSA ...",
        "err_bsa_fail": "Ошибка конвертации BSA (код {code}):\n{log}",
        "status_done_bma": "Готово: {bma} записан в {out_dir}",
        "status_done_both": "Готово: {bma} + {n} BSA записаны в {out_dir}",
        "status_done_bma_bsa_cms": "Готово: {bma} + BSA + CMS записаны в {out_dir}",
        "status_done_bma_cms": "Готово: {bma} + CMS записан в {out_dir}",
        "log_all_done": "[готово] Все конвертации прошли успешно",
        "err_exception": "Ошибка конвертации:\n{e}",
        "err_timeout": "[ошибка] превышено время ожидания (>1 часа)",
        "err_no_python": "[ошибка] python/скрипт не найден: {e}",
        "err_convert_fail_title": "Ошибка конвертации",
        "status_fail": "Ошибка конвертации",

        # ── GUI 2: Параметры материала BMA (bma_material_edit / gui_bma_edit)
        "title_bma_edit": "Параметры материала BMA",
        "lbl_bma_file": "Файл BMA:",
        "btn_browse2": "Обзор...",
        "btn_load": "Загрузить",
        "lbl_shader_mode": "Режим материала:",
        "radio_spec": "Со spec (k_specularenvspecmask, 11 записей)",
        "radio_diff": "Без spec (k_diffuse, 6 записей)",
        "status_please_load": "Выберите файл BMA",
        "frame_spec_params": "Параметры k_specularenvspecmask",
        "frame_diff_params": "Параметры k_diffuse",
        "lbl_tex_diffuse": "texDiffuse (диффузная текстура):",
        "lbl_tex_specular": "texSpecular (текстура бликов):",
        "lbl_tex_env": "texEnv (текстура окружения):",
        "lbl_shadow": "fShadowTransp (прозрачность тени):",
        "lbl_dword9": "shader DWORD 9-12 (float):",
        "lbl_dwords_ro": "остальные DWORD shader (только чтение):",
        "btn_save_as": "Сохранить как новый файл...",
        "dlg_bma_open_title": "Выберите файл BMA",
        "dlg_bma_save_title": "Сохранить BMA как",
        "ft_bma": "Файлы BMA",
        "warn_no_file": "Сначала выберите файл BMA",
        "err_unsupported_title": "Неподдерживаемый BMA",
        "err_read_title": "Ошибка чтения",
        "err_read_body": "Не удалось прочитать BMA:\n{e}",
        "status_loaded": "Загружен {name} ({count} блок(ов) материала, {shader}) — "
                         "изменения применяются ко всем блокам",
        "err_invalid_float": "Введите корректные числа (float)",
        "err_save_title": "Ошибка сохранения",
        "err_save_body": "Не удалось записать BMA:\n{e}",
        "status_saved": "Сохранено в {name} (исходный файл не изменён)",
        "info_done": "Готово",
        "info_saved_body": "Сохранено в:\n{path}",
        "f4_luminosity": "cLuminosity (яркость)",
        "f4_diffuse": "cDiffuse (цвет рассеивания)",
        "f4_specular": "cSpecular (цвет бликов)",
        "f4_env": "cEnv (цвет окружения)",
    },
}


STRINGS["zh"].update({
    "lbl_pbr_policy": "材质族怎么选:",
    "hint_pbr_policy": "auto=按源贴图自动选族（推荐）/ normal=保留法线 / spec=合成高光掩膜 / diffuse=只写 diffuse",
    "lbl_two_sided": "双面渲染:",
    "hint_two_sided": "auto=跟随 glTF doubleSided / on / off（写 57B 头 +0x20 bit0）",
    "frame_advanced": "高级选项",
    "lbl_auto_scale": "自动缩放参考 BMA:",
    "hint_auto_scale": "按参考模型的头高计算缩放；留空则用两个 game-scale",
    "lbl_auto_scale_factor": "动画缩放倍数:",
    "chk_diffuse_mat": "无高光贴图时使用简化材质",
    "chk_no_partition": "关闭身体分区",
    "lbl_tex_stem": "贴图名前缀:",
    "hint_tex_stem": "留空 = 与输出 BMA 同名",
    "chk_preserve_tex": "保留 GLB 内的贴图名",
    "hint_preserve_tex": "适合从原版导出的 GLB",
    "lbl_env_brightness": "环境贴图亮度（上/下）:",
    "hint_env_brightness": "0-255，默认 166 / 89",
    "dlg_auto_ref_title": "选择参考 BMA",
    "warn_auto_ref_not_found": "找不到参考 BMA：{path}",
    "log_cms_scale": "碰撞网格使用自动缩放 game-scale：{gs:.4f}",
    "warn_cms_scale": "无法计算碰撞网格缩放（{err}），改用 mesh game-scale 字段。",
})
STRINGS["en"].update({
    "lbl_pbr_policy": "Material family:",
    "hint_pbr_policy": "auto = derive from the source maps (recommended) / normal = keep the normal map / spec = synthesize a spec mask / diffuse = write k_diffuse only",
    "lbl_two_sided": "Double-sided:",
    "hint_two_sided": "auto = follow glTF doubleSided / on / off (57 B header +0x20 bit0)",
    "frame_advanced": "Advanced options",
    "lbl_auto_scale": "Auto-scale reference BMA:",
    "hint_auto_scale": "Matches the reference model's head height; blank = use the two game-scale fields",
    "lbl_auto_scale_factor": "Animation scale factor:",
    "chk_diffuse_mat": "Use the simple material when there is no specular map",
    "chk_no_partition": "Disable body-region splitting",
    "lbl_tex_stem": "Texture name stem:",
    "hint_tex_stem": "blank = same as the output BMA",
    "chk_preserve_tex": "Keep the texture names embedded in the GLB",
    "hint_preserve_tex": "useful for GLBs exported from the original game",
    "lbl_env_brightness": "Env map brightness (top/bottom):",
    "hint_env_brightness": "0-255, default 166 / 89",
    "dlg_auto_ref_title": "Choose reference BMA",
    "warn_auto_ref_not_found": "Reference BMA not found: {path}",
    "log_cms_scale": "Collision mesh uses the auto-scale game-scale: {gs:.4f}",
    "warn_cms_scale": "Could not compute the collision scale ({err}); using the mesh game-scale field.",
})
STRINGS["ru"].update({
    "lbl_pbr_policy": "Семейство материала:",
    "hint_pbr_policy": "auto — по картам источника (рекомендуется) / normal — сохранить нормаль / spec — синтезировать маску бликов / diffuse — только k_diffuse",
    "lbl_two_sided": "Двусторонний рендер:",
    "hint_two_sided": "auto = как в glTF doubleSided / on / off (заголовок 57 B, +0x20 bit0)",
    "frame_advanced": "Дополнительные параметры",
    "lbl_auto_scale": "Опорный BMA для авто-масштаба:",
    "hint_auto_scale": "Подгоняет высоту головы по опорной модели; пусто = поля game-scale",
    "lbl_auto_scale_factor": "Коэффициент масштаба анимации:",
    "chk_diffuse_mat": "Упрощённый материал при отсутствии карты бликов",
    "chk_no_partition": "Отключить разбиение по частям тела",
    "lbl_tex_stem": "Префикс имён текстур:",
    "hint_tex_stem": "пусто = как у выходного BMA",
    "chk_preserve_tex": "Сохранить имена текстур из GLB",
    "hint_preserve_tex": "полезно для GLB, экспортированных из игры",
    "lbl_env_brightness": "Яркость env-карты (верх/низ):",
    "hint_env_brightness": "0-255, по умолчанию 166 / 89",
    "dlg_auto_ref_title": "Выберите опорный BMA",
    "warn_auto_ref_not_found": "Опорный BMA не найден: {path}",
    "log_cms_scale": "Для сетки столкновений используется авто-масштаб game-scale: {gs:.4f}",
    "warn_cms_scale": "Не удалось вычислить масштаб сетки столкновений ({err}); используется поле mesh game-scale.",
})


class Lang:
    """持有当前语言，提供 t 取词与 set 切换（通知回调）。"""

    def __init__(self) -> None:
        self._lang = detect_language()
        self._callbacks = []

    @property
    def current(self) -> str:
        return self._lang

    def t(self, key: str, **kwargs) -> str:
        """取词。当前语言缺失时回退英文，再回退键名。支持 {name} 占位符。"""
        text = STRINGS.get(self._lang, STRINGS["en"]).get(key)
        if text is None:
            text = STRINGS["en"].get(key, key)
        if kwargs:
            for k, v in kwargs.items():
                text = text.replace("{" + k + "}", str(v))
        return text

    def set(self, lang_code: str) -> None:
        """切换语言并通知已注册的回调（GUI 用它刷新界面文本）。"""
        if lang_code not in LANGUAGES:
            lang_code = "en"
        if lang_code == self._lang:
            return
        self._lang = lang_code
        for cb in list(self._callbacks):
            try:
                cb(lang_code)
            except Exception:
                pass

    def on_change(self, callback) -> None:
        """注册语言切换回调。回调签名：def cb(lang_code: str) -> None。"""
        self._callbacks.append(callback)


# 模块级单例
lang = Lang()


def L(key: str, **kwargs) -> str:
    """便捷取词函数：按当前语言返回 *key* 对应的文本。"""
    return lang.t(key, **kwargs)


def apply_font(root, lang_code: str | None = None) -> None:
    """俄语字体兜底：指定含西里尔字母的字体族。

 tkinter 默认字体对西里尔字母支持一般，切换/启动为俄语时显式指定
 Segoe UI（Windows 自带、含 Cyrillic）。其余语言保持系统默认。
 仅影响后续创建的控件（option_add），启动前调用一次即可。
 """
    code = lang_code or lang.current
    try:
        if code == "ru":
            root.option_add("*Font", "{Segoe UI} 10")
    except Exception:
        pass


# 三语键集一致性断言（模块启动时校验，防漏译）
_assert_keys = set(STRINGS["en"].keys())
assert set(STRINGS["zh"].keys()) == _assert_keys, "zh keys mismatch"
assert set(STRINGS["ru"].keys()) == _assert_keys, "ru keys mismatch"
