#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。供 gui_bms_edit.py / gui_bms_convert.py 使用：

 from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES

 label = ttk.Label(main, text=L("lbl_bma_fbx"))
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

        # ── GUI 2（BMS）：材质参数编辑 ──────────────────────────
        "title_bms_edit": "BMS 材质参数调整",
        "lbl_bms_file": "BMS 文件:",
        "btn_browse2": "浏览...",
        "btn_load": "加载",
        "lbl_shader_mode": "材质模式:",
        "radio_spec": "有 spec（k_specularenvspecmask，11 条）",
        "radio_diff": "无 spec（k_diffuse，6 条）",
        "status_please_load": "请选择 BMS 文件",
        "frame_spec_params": "k_specularenvspecmask 参数",
        "frame_diff_params": "k_diffuse 参数",
        "lbl_tex_diffuse": "texDiffuse（漫反射贴图）:",
        "lbl_tex_specular": "texSpecular（高光贴图）:",
        "lbl_tex_env": "texEnv（环境贴图）:",
        "lbl_shadow": "fShadowTransp（阴影透明）:",
        "lbl_dword9": "shader DWORD 9-12（float）:",
        "lbl_dwords_ro": "shader 其余 DWORD（只读）:",
        "btn_save_as": "另存为新文件...",
        "dlg_bms_open_title": "选择 BMS 文件",
        "dlg_bms_save_title": "另存为 BMS",
        "ft_bms": "BMS 文件",
        "warn_no_file": "请先选择 BMS 文件",
        "err_unsupported_title": "不支持的 BMS",
        "err_read_title": "读取失败",
        "err_read_body": "读取 BMS 失败：\n{e}",
        "status_loaded": "已加载 {name}（{count} 个材质块，{shader}）——修改将应用到所有材质块",
        "err_invalid_float": "请输入有效的数值（float）",
        "err_save_title": "保存失败",
        "err_save_body": "写入 BMS 失败：\n{e}",
        "status_saved": "已保存到 {name}（原文件未改动）",
        "info_done": "完成",
        "info_saved_body": "已保存到：\n{path}",

        # ── float4 行注解 ───────────────────────────────────────
        "f4_luminosity": "cLuminosity（亮度）",
        "f4_diffuse": "cDiffuse（漫反射颜色）",
        "f4_specular": "cSpecular（高光颜色）",
        "f4_env": "cEnv（环境颜色）",

        # ── GUI 1（BMS）：OBJ → BMS 转换 ────────────────────────
        "title_bms_convert": "OBJ → BMS 转换",
        "lbl_obj_file": "OBJ 文件:",
        "btn_browse": "选择...",
        "lbl_bms_name": "BMS 输出名:",
        "hint_bms_name": "（默认 = OBJ 文件名）",
        "lbl_out_dir": "输出文件夹:",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "（默认 75 = 源单位÷75 转游戏单位；游戏空间 OBJ 往返用 1.0）",
        "lbl_version": "版本:",
        "hint_version": "（v5 使用旧固定材质格式；v7/v8 含 v21 字段）",
        "btn_convert": "开始转换",
        "status_ready": "就绪",
        "lbl_log": "转换日志:",
        "dlg_obj_title": "选择 OBJ 文件",
        "dlg_outdir_title": "选择输出文件夹",
        "ft_obj": "OBJ 文件",
        "err_gs_nan": "game-scale 必须是数字",
        "warn_no_obj": "请选择 OBJ 文件",
        "warn_no_outdir": "请选择输出文件夹",
        "warn_no_bms_name": "BMS 输出名不能为空",
        "warn_no_tex": "请填写 diffuse 贴图名（texDiffuse，建议非空）",
        "status_convert_bms": "正在转换 BMS ...",
        "log_start_convert": "开始转换：OBJ={obj}",
        "log_outdir": "输出目录：{out_dir}  game-scale={gs}",
        "err_bms_fail": "BMS 转换失败（退出码 {code}）：\n{log}",
        "status_done": "完成：{name} 已写入 {out_dir}",
        "log_all_done": "[完成] 全部转换成功",
        "err_exception": "转换异常：\n{e}",
        "err_timeout": "[error] 转换超时（>1 小时）",
        "err_no_python": "[error] 找不到 python/脚本：{e}",
        "err_convert_fail_title": "转换失败",
        "status_fail": "转换失败",
    },

    "en": {
        # ── Common ──────────────────────────────────────────────
        "lang_label": "Language:",
        "all_files": "All files",
        "notice": "Notice",
        "input_error": "Input error",

        # ── GUI 2 (BMS): material parameters ────────────────────
        "title_bms_edit": "BMS Material Parameters",
        "lbl_bms_file": "BMS file:",
        "btn_browse2": "Browse...",
        "btn_load": "Load",
        "lbl_shader_mode": "Material mode:",
        "radio_spec": "With spec (k_specularenvspecmask, 11 entries)",
        "radio_diff": "Without spec (k_diffuse, 6 entries)",
        "status_please_load": "Please select a BMS file",
        "frame_spec_params": "k_specularenvspecmask parameters",
        "frame_diff_params": "k_diffuse parameters",
        "lbl_tex_diffuse": "texDiffuse (diffuse texture):",
        "lbl_tex_specular": "texSpecular (specular texture):",
        "lbl_tex_env": "texEnv (environment texture):",
        "lbl_shadow": "fShadowTransp (shadow transparency):",
        "lbl_dword9": "shader DWORD 9-12 (float):",
        "lbl_dwords_ro": "other shader DWORDs (read-only):",
        "btn_save_as": "Save as new file...",
        "dlg_bms_open_title": "Select BMS file",
        "dlg_bms_save_title": "Save BMS as",
        "ft_bms": "BMS files",
        "warn_no_file": "Please select a BMS file first",
        "err_unsupported_title": "Unsupported BMS",
        "err_read_title": "Read failed",
        "err_read_body": "Failed to read BMS:\n{e}",
        "status_loaded": "Loaded {name} ({count} material block(s), {shader}) — "
                         "changes apply to all blocks",
        "err_invalid_float": "Please enter valid numbers (float)",
        "err_save_title": "Save failed",
        "err_save_body": "Failed to write BMS:\n{e}",
        "status_saved": "Saved to {name} (original file unchanged)",
        "info_done": "Done",
        "info_saved_body": "Saved to:\n{path}",

        # ── float4 row annotations ──────────────────────────────
        "f4_luminosity": "cLuminosity (brightness)",
        "f4_diffuse": "cDiffuse (diffuse color)",
        "f4_specular": "cSpecular (specular color)",
        "f4_env": "cEnv (environment color)",

        # ── GUI 1 (BMS): OBJ → BMS converter ────────────────────
        "title_bms_convert": "OBJ → BMS Converter",
        "lbl_obj_file": "OBJ file:",
        "btn_browse": "Browse...",
        "lbl_bms_name": "BMS output name:",
        "hint_bms_name": "(default = OBJ file name)",
        "lbl_out_dir": "Output folder:",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "(default 75 = source units ÷75 to game units; "
                           "use 1.0 for game-space OBJ round-trips)",
        "lbl_version": "Version:",
        "hint_version": "(v5 uses legacy fixed material format; v7/v8 carry v21 field)",
        "btn_convert": "Convert",
        "status_ready": "Ready",
        "lbl_log": "Conversion log:",
        "dlg_obj_title": "Select OBJ file",
        "dlg_outdir_title": "Select output folder",
        "ft_obj": "OBJ files",
        "err_gs_nan": "game-scale must be a number",
        "warn_no_obj": "Please select the OBJ file",
        "warn_no_outdir": "Please select the output folder",
        "warn_no_bms_name": "BMS output name must not be empty",
        "warn_no_tex": "Please enter a diffuse texture name (texDiffuse, recommended non-empty)",
        "status_convert_bms": "Converting BMS ...",
        "log_start_convert": "Start conversion: OBJ={obj}",
        "log_outdir": "Output dir: {out_dir}  game-scale={gs}",
        "err_bms_fail": "BMS conversion failed (exit code {code}):\n{log}",
        "status_done": "Done: {name} written to {out_dir}",
        "log_all_done": "[done] All conversions succeeded",
        "err_exception": "Conversion error:\n{e}",
        "err_timeout": "[error] conversion timed out (>1 hour)",
        "err_no_python": "[error] python/script not found: {e}",
        "err_convert_fail_title": "Conversion failed",
        "status_fail": "Conversion failed",
    },

    "ru": {
        # ── Общее ───────────────────────────────────────────────
        "lang_label": "Язык:",
        "all_files": "Все файлы",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",

        # ── GUI 2 (BMS): параметры материала ────────────────────
        "title_bms_edit": "Параметры материала BMS",
        "lbl_bms_file": "Файл BMS:",
        "btn_browse2": "Обзор...",
        "btn_load": "Загрузить",
        "lbl_shader_mode": "Режим материала:",
        "radio_spec": "Со spec (k_specularenvspecmask, 11 записей)",
        "radio_diff": "Без spec (k_diffuse, 6 записей)",
        "status_please_load": "Выберите файл BMS",
        "frame_spec_params": "Параметры k_specularenvspecmask",
        "frame_diff_params": "Параметры k_diffuse",
        "lbl_tex_diffuse": "texDiffuse (диффузная текстура):",
        "lbl_tex_specular": "texSpecular (текстура бликов):",
        "lbl_tex_env": "texEnv (текстура окружения):",
        "lbl_shadow": "fShadowTransp (прозрачность тени):",
        "lbl_dword9": "shader DWORD 9-12 (float):",
        "lbl_dwords_ro": "остальные DWORD shader (только чтение):",
        "btn_save_as": "Сохранить как новый файл...",
        "dlg_bms_open_title": "Выберите файл BMS",
        "dlg_bms_save_title": "Сохранить BMS как",
        "ft_bms": "Файлы BMS",
        "warn_no_file": "Сначала выберите файл BMS",
        "err_unsupported_title": "Неподдерживаемый BMS",
        "err_read_title": "Ошибка чтения",
        "err_read_body": "Не удалось прочитать BMS:\n{e}",
        "status_loaded": "Загружен {name} ({count} блок(ов) материала, {shader}) — "
                         "изменения применяются ко всем блокам",
        "err_invalid_float": "Введите корректные числа (float)",
        "err_save_title": "Ошибка сохранения",
        "err_save_body": "Не удалось записать BMS:\n{e}",
        "status_saved": "Сохранено в {name} (исходный файл не изменён)",
        "info_done": "Готово",
        "info_saved_body": "Сохранено в:\n{path}",

        # ── Пояснения к строкам float4 ──────────────────────────
        "f4_luminosity": "cLuminosity (яркость)",
        "f4_diffuse": "cDiffuse (цвет рассеивания)",
        "f4_specular": "cSpecular (цвет бликов)",
        "f4_env": "cEnv (цвет окружения)",

        # ── GUI 1 (BMS): конвертер OBJ → BMS ────────────────────
        "title_bms_convert": "Конвертер OBJ → BMS",
        "lbl_obj_file": "Файл OBJ:",
        "btn_browse": "Обзор...",
        "lbl_bms_name": "Имя выходного BMS:",
        "hint_bms_name": "(по умолчанию = имя OBJ-файла)",
        "lbl_out_dir": "Выходная папка:",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "(по умолчанию 75 = ед. источника ÷75 в игровые ед.; "
                           "для OBJ из игрового пространства ставьте 1.0)",
        "lbl_version": "Версия:",
        "hint_version": "(v5 — старый фиксированный формат материала; v7/v8 — с полем v21)",
        "btn_convert": "Конвертировать",
        "status_ready": "Готово",
        "lbl_log": "Журнал конвертации:",
        "dlg_obj_title": "Выберите файл OBJ",
        "dlg_outdir_title": "Выберите выходную папку",
        "ft_obj": "Файлы OBJ",
        "err_gs_nan": "game-scale должно быть числом",
        "warn_no_obj": "Выберите файл OBJ",
        "warn_no_outdir": "Выберите выходную папку",
        "warn_no_bms_name": "Имя выходного BMS не может быть пустым",
        "warn_no_tex": "Введите имя диффузной текстуры (texDiffuse, рекомендуется не пустое)",
        "status_convert_bms": "Конвертация BMS ...",
        "log_start_convert": "Начало конвертации: OBJ={obj}",
        "log_outdir": "Выходная папка: {out_dir}  game-scale={gs}",
        "err_bms_fail": "Ошибка конвертации BMS (код {code}):\n{log}",
        "status_done": "Готово: {name} записан в {out_dir}",
        "log_all_done": "[готово] Все конвертации прошли успешно",
        "err_exception": "Ошибка конвертации:\n{e}",
        "err_timeout": "[ошибка] превышено время ожидания (>1 часа)",
        "err_no_python": "[ошибка] python/скрипт не найден: {e}",
        "err_convert_fail_title": "Ошибка конвертации",
        "status_fail": "Ошибка конвертации",
    },
}


STRINGS["zh"].update({
    "lbl_vfmt": "顶点格式:",
    "hint_vfmt": "1 = 16 B（带压缩法线），5 = 24 B",
    "chk_flip_v": "翻转 UV 的 V 方向（通常保持勾选）",
})
STRINGS["en"].update({
    "lbl_vfmt": "Vertex format:",
    "hint_vfmt": "1 = 16 B (packed normal), 5 = 24 B",
    "chk_flip_v": "Flip the UV V direction (normally on)",
})
STRINGS["ru"].update({
    "lbl_vfmt": "Формат вершин:",
    "hint_vfmt": "1 = 16 Б (упакованная нормаль), 5 = 24 Б",
    "chk_flip_v": "Инвертировать V в UV (обычно включено)",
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


# 模块启动断言：三语键集必须一致（新增用户可见文本必须三语都加 key）。
_zh_keys = set(STRINGS["zh"].keys())
_en_keys = set(STRINGS["en"].keys())
_ru_keys = set(STRINGS["ru"].keys())
if not (_zh_keys == _en_keys == _ru_keys):
    raise AssertionError(
        "i18n key mismatch: zh-only=%s en-only=%s ru-only=%s"
        % (_zh_keys - _en_keys - _ru_keys,
           _en_keys - _zh_keys - _ru_keys,
           _ru_keys - _zh_keys - _en_keys)
    )
