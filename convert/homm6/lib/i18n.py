#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""i18n -- 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库。用法与 ``gui/obj-bms`` / ``gui/bsa-normalize`` 一致::

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES, apply_font

    ttk.Label(main, text=L("lbl_game"))
    lang.set("en")          # 运行时切换，已注册的回调会刷新界面

默认语言跟随系统 locale：zh → 中文，ru → 俄文，其它 → 英文。
"""
from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")
LANGUAGE_NAMES = {"zh": "中文", "en": "English", "ru": "Русский"}


def detect_language() -> str:
    try:
        raw = locale.getdefaultlocale()[0] or ""
    except Exception:                                  # noqa: BLE001
        raw = ""
    if not raw:
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    return code if code in LANGUAGES else "en"


STRINGS = {
    "zh": {
        "lang_label": "语言:",
        "title": "HoMM6 → BMA/BSA 全流程转换",
        "notice": "提示",
        "input_error": "输入错误",
        "btn_browse": "浏览...",

        "lbl_game": "游戏目录:",
        "hint_game": "包含 Data1.orc 的安装目录（只读）",
        "lbl_out": "输出目录:",
        "hint_out": "生成的 object/high/new 与 texture/New 放这里",
        "lbl_work": "工作目录:",
        "hint_work": "解包与中间文件（可删除；默认在输出目录旁边）",
        "lbl_workers": "并行数:",
        "hint_workers": "同时转换的单位数，默认 CPU-1",
        "lbl_scale": "缩放:",
        "hint_scale": "HoMM6 → KB 世界尺度，交付用 2.0",
        "lbl_env": "环境图名:",
        "hint_env": "写进材质的 texEnv（由游戏自带 envmap.dds 现场烘焙）",
        "chk_overwrite": "允许写入非空目录",
        "chk_keep_work": "保留工作目录（失败时便于排查）",

        "btn_open": "打开输出目录",
        "btn_start": "开始转换",
        "btn_cancel": "停止",
        "lbl_log": "日志:",
        "lbl_progress": "进度:",

        "status_ready": "就绪",
        "status_running": "运行中…",
        "status_cancelled": "已停止",
        "status_failed": "失败",
        "status_done": "完成",

        "step_prepare": "准备",
        "step_inventory": "扫描归档",
        "step_extract": "解出模型",
        "step_mat_scan": "材质清单",
        "step_textures": "抽取贴图",
        "step_env": "烘焙环境图",
        "step_tex_stats": "贴图统计",
        "step_plan": "材质决策",
        "step_ghost": "合成贴图",
        "step_convert": "转换 BMA/BSA",
        "step_audit": "校验",
        "step_manifest": "写出清单",
        "progress_fmt": "{step}  {done}/{total}  ({pct:.0f}%)",
        "progress_detail": "{msg}",

        "dlg_game_title": "选择 HoMM6 安装目录",
        "dlg_out_title": "选择输出目录",
        "dlg_work_title": "选择工作目录",

        "warn_no_game": "请先选择游戏目录（含 Data1.orc 的文件夹）",
        "warn_no_out": "请先选择输出目录",
        "warn_no_numpy": "缺少 numpy，转换工具无法运行。\n\n请执行：pip install numpy",
        "warn_no_vendor": "缺少 lib/vendor/，请先运行：\n\npython -B sync_lib.py",
        "confirm_overwrite": "输出目录不是空的：\n{dir}\n\n继续会覆盖同名文件，确定吗？",
        "err_start": "无法开始转换",
        "err_failed": "转换失败",
        "done_title": "转换完成",
        "done_body": ("完成：{units} 个单位 / {bma} BMA / {bsa} BSA / {dds} DDS\n"
                      "{size}，用时 {secs}\n\n输出目录：{dir}"),
        "done_failed_body": ("完成（有失败）：{units} 个单位 / {bma} BMA / "
                             "{bsa} BSA / {dds} DDS\n{size}，用时 {secs}\n"
                             "失败单位 {failed} 个，详见 convert_report.json\n\n"
                             "输出目录：{dir}"),
        "cancelled_body": "已停止。已生成的文件保留，可再次运行（会跳过已完成的部分）。",
        "log_started": "开始：game={game}",
        "log_out": "输出：{out}",
        "log_work": "工作：{work}",
        "log_cancel": "正在停止…",
    },
    "en": {
        "lang_label": "Language:",
        "title": "HoMM6 → BMA/BSA full conversion",
        "notice": "Notice",
        "input_error": "Invalid input",
        "btn_browse": "Browse...",

        "lbl_game": "Game folder:",
        "hint_game": "the install that contains Data1.orc (read-only)",
        "lbl_out": "Output folder:",
        "hint_out": "object/high/new and texture/New are written here",
        "lbl_work": "Work folder:",
        "hint_work": "unpacked models and scratch files (safe to delete)",
        "lbl_workers": "Workers:",
        "hint_workers": "units converted in parallel (default CPU-1)",
        "lbl_scale": "Scale:",
        "hint_scale": "HoMM6 -> KB world scale; 2.0 for the delivery",
        "lbl_env": "Env map name:",
        "hint_env": "texEnv written into the materials (baked from the game's own envmap.dds)",
        "chk_overwrite": "Allow a non-empty output folder",
        "chk_keep_work": "Keep the work folder (useful after a failure)",

        "btn_open": "Open output",
        "btn_start": "Start",
        "btn_cancel": "Stop",
        "lbl_log": "Log:",
        "lbl_progress": "Progress:",

        "status_ready": "Ready",
        "status_running": "Running...",
        "status_cancelled": "Stopped",
        "status_failed": "Failed",
        "status_done": "Done",

        "step_prepare": "Prepare",
        "step_inventory": "Scan archives",
        "step_extract": "Extract models",
        "step_mat_scan": "Material census",
        "step_textures": "Extract textures",
        "step_env": "Bake env map",
        "step_tex_stats": "Texture stats",
        "step_plan": "Material plan",
        "step_ghost": "Ghost textures",
        "step_convert": "Convert BMA/BSA",
        "step_audit": "Audit",
        "step_manifest": "Write manifest",
        "progress_fmt": "{step}  {done}/{total}  ({pct:.0f}%)",
        "progress_detail": "{msg}",

        "dlg_game_title": "Select the HoMM6 install folder",
        "dlg_out_title": "Select the output folder",
        "dlg_work_title": "Select the work folder",

        "warn_no_game": "Pick the game folder first (the one with Data1.orc)",
        "warn_no_out": "Pick an output folder first",
        "warn_no_numpy": "numpy is missing, the conversion tools cannot run.\n\npip install numpy",
        "warn_no_vendor": "lib/vendor/ is missing. Run:\n\npython -B sync_lib.py",
        "confirm_overwrite": "The output folder is not empty:\n{dir}\n\n"
                             "Continuing overwrites files with the same name. Proceed?",
        "err_start": "Cannot start",
        "err_failed": "Conversion failed",
        "done_title": "Conversion finished",
        "done_body": ("Done: {units} units / {bma} BMA / {bsa} BSA / {dds} DDS\n"
                      "{size} in {secs}\n\nOutput: {dir}"),
        "done_failed_body": ("Done with failures: {units} units / {bma} BMA / "
                             "{bsa} BSA / {dds} DDS\n{size} in {secs}\n"
                             "{failed} unit(s) failed, see convert_report.json\n\n"
                             "Output: {dir}"),
        "cancelled_body": "Stopped. Files already written are kept; running again "
                          "skips the finished units.",
        "log_started": "Start: game={game}",
        "log_out": "Output: {out}",
        "log_work": "Work: {work}",
        "log_cancel": "Stopping...",
    },
    "ru": {
        "lang_label": "Язык:",
        "title": "HoMM6 → BMA/BSA: полная конвертация",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",
        "btn_browse": "Обзор...",

        "lbl_game": "Папка игры:",
        "hint_game": "каталог с Data1.orc (только чтение)",
        "lbl_out": "Папка вывода:",
        "hint_out": "сюда пишутся object/high/new и texture/New",
        "lbl_work": "Рабочая папка:",
        "hint_work": "распакованные модели и временные файлы (можно удалить)",
        "lbl_workers": "Потоки:",
        "hint_workers": "сколько единиц конвертировать параллельно (CPU-1)",
        "lbl_scale": "Масштаб:",
        "hint_scale": "масштаб HoMM6 -> KB; для поставки 2.0",
        "lbl_env": "Имя env-карты:",
        "hint_env": "texEnv в материалах (запекается из envmap.dds игры)",
        "chk_overwrite": "Разрешить запись в непустую папку",
        "chk_keep_work": "Сохранить рабочую папку (нужна при ошибках)",

        "btn_open": "Открыть вывод",
        "btn_start": "Начать",
        "btn_cancel": "Остановить",
        "lbl_log": "Журнал:",
        "lbl_progress": "Прогресс:",

        "status_ready": "Готово к запуску",
        "status_running": "Работает...",
        "status_cancelled": "Остановлено",
        "status_failed": "Ошибка",
        "status_done": "Завершено",

        "step_prepare": "Подготовка",
        "step_inventory": "Сканирование архивов",
        "step_extract": "Извлечение моделей",
        "step_mat_scan": "Опись материалов",
        "step_textures": "Извлечение текстур",
        "step_env": "Запекание env-карты",
        "step_tex_stats": "Статистика текстур",
        "step_plan": "План материалов",
        "step_ghost": "Призрачные текстуры",
        "step_convert": "Конвертация BMA/BSA",
        "step_audit": "Проверка",
        "step_manifest": "Запись манифеста",
        "progress_fmt": "{step}  {done}/{total}  ({pct:.0f}%)",
        "progress_detail": "{msg}",

        "dlg_game_title": "Выберите папку установки HoMM6",
        "dlg_out_title": "Выберите папку вывода",
        "dlg_work_title": "Выберите рабочую папку",

        "warn_no_game": "Сначала выберите папку игры (где лежит Data1.orc)",
        "warn_no_out": "Сначала выберите папку вывода",
        "warn_no_numpy": "Нет numpy, инструменты конвертации не запустятся.\n\npip install numpy",
        "warn_no_vendor": "Нет lib/vendor/. Выполните:\n\npython -B sync_lib.py",
        "confirm_overwrite": "Папка вывода не пуста:\n{dir}\n\n"
                             "Продолжение перезапишет одноимённые файлы. Продолжить?",
        "err_start": "Не удалось начать",
        "err_failed": "Ошибка конвертации",
        "done_title": "Конвертация завершена",
        "done_body": ("Готово: {units} единиц / {bma} BMA / {bsa} BSA / {dds} DDS\n"
                      "{size} за {secs}\n\nВывод: {dir}"),
        "done_failed_body": ("Готово с ошибками: {units} единиц / {bma} BMA / "
                             "{bsa} BSA / {dds} DDS\n{size} за {secs}\n"
                             "Ошибок: {failed} (см. convert_report.json)\n\n"
                             "Вывод: {dir}"),
        "cancelled_body": "Остановлено. Уже записанные файлы сохранены; повторный "
                          "запуск пропустит готовые единицы.",
        "log_started": "Старт: game={game}",
        "log_out": "Вывод: {out}",
        "log_work": "Рабочая папка: {work}",
        "log_cancel": "Остановка...",
    },
}


class Lang:
    """持有当前语言，提供 t 取词与 set 切换（通知回调）。"""

    def __init__(self) -> None:
        self._lang = detect_language()
        self._callbacks = []

    @property
    def current(self) -> str:
        return self._lang

    def t(self, key: str, **kwargs) -> str:
        text = STRINGS.get(self._lang, STRINGS["en"]).get(key)
        if text is None:
            text = STRINGS["en"].get(key, key)
        if kwargs:
            for k, v in kwargs.items():
                text = text.replace("{" + k + "}", str(v))
        return text

    def set(self, lang_code: str) -> None:
        if lang_code not in LANGUAGES:
            lang_code = "en"
        if lang_code == self._lang:
            return
        self._lang = lang_code
        for cb in list(self._callbacks):
            try:
                cb(lang_code)
            except Exception:                          # noqa: BLE001
                pass

    def on_change(self, callback) -> None:
        self._callbacks.append(callback)


lang = Lang()


def L(key: str, **kwargs) -> str:
    return lang.t(key, **kwargs)


def apply_font(root, lang_code: str | None = None) -> None:
    """俄语字体兜底（Segoe UI 含西里尔字母）。"""
    code = lang_code or lang.current
    try:
        if code == "ru":
            root.option_add("*Font", "{Segoe UI} 10")
    except Exception:                                  # noqa: BLE001
        pass


_zh, _en, _ru = (set(STRINGS[k]) for k in ("zh", "en", "ru"))
if not (_zh == _en == _ru):
    raise AssertionError(
        "i18n key mismatch: zh-only=%s en-only=%s ru-only=%s"
        % (_zh - _en - _ru, _en - _zh - _ru, _ru - _zh - _en))
