#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。供 gui_convert.py 使用：

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES

    label = ttk.Label(main, text=L("lbl_bma_file"))
    ...
    lang.set("en")            # 运行时切换（触发已注册的回调刷新界面文本）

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

        # ── GUI：BMA + BSA → GLB 导出 ───────────────────────────
        "title_export": "BMA + BSA → GLB 导出",
        "lbl_bma_file": "BMA 文件:",
        "btn_browse": "选择...",
        "btn_load": "加载",
        "lbl_bsa_dir": "BSA 文件夹:",
        "btn_rescan": "刷新",
        "lbl_bsa_list": "匹配的 BSA（<bma基名>*.bsa）:",
        "hint_info": "BMA + 多个 BSA → 每个 BSA 一个 <bsa>.glb；无 BSA → "
                     "T-pose <bma>.glb；贴图只引用名字（<tex>.dds），不打包字节",
        "chk_no_bsa": "一并导出无动画（T-pose）",
        "log_no_bsa_forced": "[info] 已勾选\"一并导出无动画（T-pose）\"，除逐 BSA "
                             "带动画的 GLB 外，将额外导出 T-pose",
        "chk_exp_params": "导出材质参数（extras.gameMaterial）",
        "hint_exp_params": "材质块亮度/颜色参数（cLuminosity/cEnv 等 + type0 shader "
                           "flags）经 glTF material extras 携带，glb_to_bma 读回可恢复 "
                           "原版参数；取消勾选则 GLB 不含 extras，读回时使用默认亮度",
        "hint_params_edit": "如需自行修改材质参数，请使用 gui_bma_edit.py",
        "log_no_extras": "[info] 已取消\"导出材质参数\"，GLB 不含 extras.gameMaterial",
        "opt_exp_extras": "写入 GLB extras",
        "opt_exp_json": "单独 JSON 文件",
        "log_exp_mode_json": "[info] 参数载体：单独 JSON 文件（<glb基名>.gameMaterial.json）"
                             "——Blender 导入/导出会丢 GLB extras，但不会碰 sidecar 文件，"
                             "适合 Blender 往返",
        "status_convert_tpose_extra": "一并导出 T-pose：{name} ...",
        "lbl_out_dir": "输出文件夹:",
        "lbl_game_scale": "game-scale（mesh）:",
        "hint_game_scale": "游戏单位→米系数，默认 0.75",
        "lbl_anim_game_scale": "game-scale（anim）:",
        "hint_anim_game_scale": "动画平移系数，默认 0.75",
        "lbl_fps": "fps:",
        "hint_fps": "（动画关键帧速率，默认 30）",
        "btn_convert": "开始导出",
        "status_ready": "就绪",
        "lbl_log": "导出日志:",
        "dlg_bma_title": "选择 BMA 文件",
        "dlg_bsa_dir_title": "选择 BSA 文件夹",
        "dlg_outdir_title": "选择输出文件夹",
        "ft_bma": "BMA 文件",
        "warn_no_bma": "请选择 BMA 文件",
        "warn_no_outdir": "请选择输出文件夹",
        "warn_not_loaded": "请先加载 BMA",
        "err_read_title": "读取失败",
        "err_read_body": "读取 BMA 失败：\n{e}",
        "err_not_bma_title": "不是 BMA 文件",
        "err_not_bma_body": "该文件不是 BMA（无骨架/蒙皮数据），请选择 BMA 文件",
        "status_loaded": "已加载 {name}：{bones} 骨 / {verts} 顶点 / "
                         "{groups} 组 / 贴图 {tex}",
        "status_no_tex": "（无）",
        "status_bsa_matched": "匹配 {n} 个 BSA",
        "status_bsa_none": "未匹配到 BSA（将导出 T-pose {name}.glb）",
        "status_convert_pair": "正在导出 {i}/{total}：{name} ...",
        "status_convert_tpose": "无 BSA，导出 T-pose：{name} ...",
        "log_start_export": "开始导出：BMA={bma}  BSA 文件夹={bsa_dir}",
        "log_outdir": "输出目录：{out_dir}  fps={fps}  gs={gs}  ags={ags}",
        "err_glb_fail": "GLB 导出失败（{name}，退出码 {code}）：\n{log}",
        "status_done": "完成：{n} 个 GLB 已写入 {out_dir}",
        "log_all_done": "[完成] 全部导出成功",
        "err_exception": "导出异常：\n{e}",
        "err_timeout": "[error] 导出超时（>1 小时）",
        "err_no_python": "[error] 找不到 python/脚本：{e}",
        "err_convert_fail_title": "导出失败",
        "status_fail": "导出失败",
    },

    "en": {
        # ── Common ──────────────────────────────────────────────
        "lang_label": "Language:",
        "all_files": "All files",
        "notice": "Notice",
        "input_error": "Input error",

        # ── GUI: BMA + BSA → GLB export ─────────────────────────
        "title_export": "BMA + BSA → GLB Export",
        "lbl_bma_file": "BMA file:",
        "btn_browse": "Browse...",
        "btn_load": "Load",
        "lbl_bsa_dir": "BSA folder:",
        "btn_rescan": "Rescan",
        "lbl_bsa_list": "Matching BSA (<bma-base>*.bsa):",
        "hint_info": "BMA + multiple BSAs → one <bsa>.glb per BSA; no BSA → "
                     "T-pose <bma>.glb; textures are referenced by name "
                     "(<tex>.dds), bytes are not embedded",
        "chk_no_bsa": "Also export without animation (T-pose)",
        "log_no_bsa_forced": "[info] \"Also export without animation (T-pose)\" "
                             "is checked — an extra T-pose GLB is exported in "
                             "addition to the per-BSA animated GLBs",
        "chk_exp_params": "Export material params (extras.gameMaterial)",
        "hint_exp_params": "Material-block brightness/color params "
                           "(cLuminosity/cEnv etc. + type0 shader flags) are "
                           "carried in the glTF material extras so glb_to_bma "
                           "restores the original values; unchecking writes a "
                           "GLB without extras (read-back uses template "
                           "brightness)",
        "hint_params_edit": "To edit material params yourself, use gui_bma_edit.py",
        "log_no_extras": "[info] \"Export material params\" unchecked — GLB has "
                         "no extras.gameMaterial",
        "opt_exp_extras": "Write into GLB extras",
        "opt_exp_json": "Separate JSON file",
        "log_exp_mode_json": "[info] Carrier: separate JSON file "
                             "(<glb-base>.gameMaterial.json) — Blender drops "
                             "GLB extras on import/export but never touches a "
                             "sidecar file, so it survives a Blender round-trip",
        "status_convert_tpose_extra": "Also exporting T-pose: {name} ...",
        "lbl_out_dir": "Output folder:",
        "lbl_game_scale": "game-scale (mesh):",
        "hint_game_scale": "game units → metres multiplier, default 0.75",
        "lbl_anim_game_scale": "game-scale (anim):",
        "hint_anim_game_scale": "animation translation multiplier, default 0.75",
        "lbl_fps": "fps:",
        "hint_fps": "(animation keyframe rate, default 30)",
        "btn_convert": "Export",
        "status_ready": "Ready",
        "lbl_log": "Export log:",
        "dlg_bma_title": "Select BMA file",
        "dlg_bsa_dir_title": "Select BSA folder",
        "dlg_outdir_title": "Select output folder",
        "ft_bma": "BMA files",
        "warn_no_bma": "Please select the BMA file",
        "warn_no_outdir": "Please select the output folder",
        "warn_not_loaded": "Please load the BMA first",
        "err_read_title": "Read failed",
        "err_read_body": "Failed to read BMA:\n{e}",
        "err_not_bma_title": "Not a BMA file",
        "err_not_bma_body": "This file is not a BMA (no skeleton/skin data), "
                            "please select a BMA file",
        "status_loaded": "Loaded {name}: {bones} bones / {verts} verts / "
                         "{groups} groups / tex {tex}",
        "status_no_tex": "(none)",
        "status_bsa_matched": "Matched {n} BSA",
        "status_bsa_none": "No BSA matched (will export T-pose {name}.glb)",
        "status_convert_pair": "Exporting {i}/{total}: {name} ...",
        "status_convert_tpose": "No BSA, exporting T-pose: {name} ...",
        "log_start_export": "Start export: BMA={bma}  BSA folder={bsa_dir}",
        "log_outdir": "Output dir: {out_dir}  fps={fps}  gs={gs}  ags={ags}",
        "err_glb_fail": "GLB export failed ({name}, exit code {code}):\n{log}",
        "status_done": "Done: {n} GLB written to {out_dir}",
        "log_all_done": "[done] All exports succeeded",
        "err_exception": "Export error:\n{e}",
        "err_timeout": "[error] export timed out (>1 hour)",
        "err_no_python": "[error] python/script not found: {e}",
        "err_convert_fail_title": "Export failed",
        "status_fail": "Export failed",
    },

    "ru": {
        # ── Общее ───────────────────────────────────────────────
        "lang_label": "Язык:",
        "all_files": "Все файлы",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",

        # ── GUI: Экспорт BMA + BSA → GLB ────────────────────────
        "title_export": "Экспорт BMA + BSA → GLB",
        "lbl_bma_file": "Файл BMA:",
        "btn_browse": "Обзор...",
        "btn_load": "Загрузить",
        "lbl_bsa_dir": "Папка BSA:",
        "btn_rescan": "Обновить",
        "lbl_bsa_list": "Совпавшие BSA (<база-bma>*.bsa):",
        "hint_info": "BMA + несколько BSA → по одному <bsa>.glb на каждый "
                     "BSA; без BSA → T-pose <bma>.glb; текстуры упоминаются "
                     "по имени (<tex>.dds), байты не встраиваются",
        "chk_no_bsa": "Также экспортировать без анимации (T-pose)",
        "log_no_bsa_forced": "[инфо] Отмечено \"Также экспортировать без "
                             "анимации (T-pose)\" — дополнительно будет "
                             "экспортирован T-pose GLB помимо анимированных "
                             "GLB для каждого BSA",
        "chk_exp_params": "Экспортировать параметры материала "
                          "(extras.gameMaterial)",
        "hint_exp_params": "Параметры яркости/цвета блока материала "
                           "(cLuminosity/cEnv и т.д. + флаги shader type0) "
                           "переносятся в extras материала glTF, чтобы "
                           "glb_to_bma восстановил исходные значения; без "
                           "галочки GLB не содержит extras (при обратном "
                           "чтении используется яркость по умолчанию)",
        "hint_params_edit": "Чтобы изменить параметры материала вручную, "
                            "используйте gui_bma_edit.py",
        "log_no_extras": "[инфо] \"Экспорт параметров материала\" снят — в GLB "
                         "нет extras.gameMaterial",
        "opt_exp_extras": "В extras GLB",
        "opt_exp_json": "Отдельный JSON-файл",
        "log_exp_mode_json": "[инфо] Носитель: отдельный JSON-файл "
                             "(<основа-glb>.gameMaterial.json) — Blender "
                             "теряет extras GLB при импорте/экспорте, но не "
                             "трогает sidecar-файл, поэтому он переживает "
                             "обход через Blender",
        "status_convert_tpose_extra": "Дополнительно экспорт T-pose: {name} ...",
        "lbl_out_dir": "Выходная папка:",
        "lbl_game_scale": "game-scale (mesh):",
        "hint_game_scale": "коэффициент игровые ед.→метры, по умолчанию 0.75",
        "lbl_anim_game_scale": "game-scale (anim):",
        "hint_anim_game_scale": "коэффициент анимации, по умолчанию 0.75",
        "lbl_fps": "fps:",
        "hint_fps": "(частота кадров анимации, по умолчанию 30)",
        "btn_convert": "Экспортировать",
        "status_ready": "Готово",
        "lbl_log": "Журнал экспорта:",
        "dlg_bma_title": "Выберите файл BMA",
        "dlg_bsa_dir_title": "Выберите папку BSA",
        "dlg_outdir_title": "Выберите выходную папку",
        "ft_bma": "Файлы BMA",
        "warn_no_bma": "Выберите файл BMA",
        "warn_no_outdir": "Выберите выходную папку",
        "warn_not_loaded": "Сначала загрузите BMA",
        "err_read_title": "Ошибка чтения",
        "err_read_body": "Не удалось прочитать BMA:\n{e}",
        "err_not_bma_title": "Не BMA-файл",
        "err_not_bma_body": "Этот файл не является BMA (нет скелета/данных "
                            "скиннинга), выберите файл BMA",
        "status_loaded": "Загружен {name}: {bones} кост(ей) / {verts} вершин / "
                         "{groups} групп / текстуры {tex}",
        "status_no_tex": "(нет)",
        "status_bsa_matched": "Совпало BSA: {n}",
        "status_bsa_none": "Не найдено BSA (будет экспортирован T-pose "
                           "{name}.glb)",
        "status_convert_pair": "Экспорт {i}/{total}: {name} ...",
        "status_convert_tpose": "Нет BSA, экспорт T-pose: {name} ...",
        "log_start_export": "Начало экспорта: BMA={bma}  папка BSA={bsa_dir}",
        "log_outdir": "Выходная папка: {out_dir}  fps={fps}  gs={gs}  ags={ags}",
        "err_glb_fail": "Ошибка экспорта GLB ({name}, код {code}):\n{log}",
        "status_done": "Готово: {n} GLB записаны в {out_dir}",
        "log_all_done": "[готово] Все экспорты прошли успешно",
        "err_exception": "Ошибка экспорта:\n{e}",
        "err_timeout": "[ошибка] превышено время ожидания (>1 часа)",
        "err_no_python": "[ошибка] python/скрипт не найден: {e}",
        "err_convert_fail_title": "Ошибка экспорта",
        "status_fail": "Ошибка экспорта",
    },
}


class Lang:
    """持有当前语言，提供 t() 取词与 set() 切换（通知回调）。"""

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
