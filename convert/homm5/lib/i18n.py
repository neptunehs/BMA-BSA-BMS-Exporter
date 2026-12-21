#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal trilingual label table for the HoMM5 conversion GUI."""
from __future__ import annotations

LANGUAGES = ("zh", "en", "ru")
LANGUAGE_NAMES = {"zh": "中文", "en": "English", "ru": "Русский"}

TABLE = {
    "title": ("HoMM5 → KB 全流程转换", "HoMM5 -> KB full conversion",
              "HoMM5 -> KB: полное преобразование"),
    "lang_label": ("语言", "Language", "Язык"),
    "lbl_game": ("游戏目录（只读）", "Game folder (read-only)", "Игра (только чтение)"),
    "hint_game": ("含 data/data.pak 的 HoMM5 ToE 安装目录",
                  "HoMM5 ToE install containing data/data.pak",
                  "Папка HoMM5 ToE с data/data.pak"),
    "lbl_out": ("输出目录", "Output folder", "Папка результата"),
    "hint_out": ("交付包写入此处（models/anim/texture/manifest.json）",
                 "Delivery package is written here", "Сюда пишется пакет ey"),
    "lbl_work": ("工作目录", "Work folder", "Рабочая папка"),
    "hint_work": ("解包与中间产物（默认 homm5/out/gui_run/work）",
                  "Extraction and scratch files", "Распаковка и временные файлы"),
    "lbl_filter": ("模型过滤（可空）", "Model filter (optional)", "Фильтр моделей"),
    "lbl_limit": ("小样数量 (0=全部)", "Sample limit (0=all)", "Проба (0=все)"),
    "chk_overwrite": ("允许写入非空输出目录", "Allow non-empty output folder",
                      "Разрешить непустую папку"),
    "chk_keep_work": ("保留工作目录", "Keep work folder", "Сохранить рабочую папку"),
    "btn_browse": ("浏览…", "Browse…", "Выбрать…"),
    "btn_start": ("开始转换", "Start conversion", "Начать"),
    "btn_cancel": ("取消", "Cancel", "Отмена"),
    "btn_open": ("打开输出目录", "Open output", "Открыть результат"),
    "lbl_progress": ("进度", "Progress", "Прогресс"),
    "lbl_log": ("日志", "Log", "Журнал"),
    "status_ready": ("就绪", "Ready", "Готово"),
    "status_running": ("运行中…", "Running…", "Работает…"),
    "status_done": ("完成", "Done", "Готово"),
    "status_failed": ("失败", "Failed", "Ошибка"),
    "status_cancelled": ("已取消", "Cancelled", "Отменено"),
    "notice": ("提示", "Notice", "Уведомление"),
    "err_failed": ("转换失败", "Conversion failed", "Ошибка преобразования"),
    "done_title": ("转换完成", "Conversion complete", "Преобразование завершено"),
    "done_body": ("{units} 模型 / {bsa} 剪辑 / {cms} CMS / {dds} 贴图\n"
                  "耗时 {secs}，输出：{dir}",
                  "{units} models / {bsa} clips / {cms} CMS / {dds} textures\n"
                  "{secs}, output: {dir}",
                  "{units} моделей / {bsa} клипов / {cms} CMS / {dds} текстур\n"
                  "{secs}, результат: {dir}"),
    "done_failed_body": ("完成，但有 {failed} 项失败。详见日志。",
                         "Done with {failed} failure(s). See the log.",
                         "Готово с {failed} ошибками. См. журнал."),
    "cancelled_body": ("转换已取消。", "Conversion cancelled.", "Преобразование отменено."),
    "log_cancel": ("[cancel] 用户取消", "[cancel] cancelled by user",
                   "[cancel] отменено пользователем"),
    "log_start": ("[start] 游戏={game} 输出={out} 工作={work}",
                  "[start] game={game} out={out} work={work}",
                  "[start] игра={game} результат={out} работа={work}"),
    "err_game": ("请先选择有效的游戏目录（data/data.pak）。",
                 "Pick a valid game folder (data/data.pak) first.",
                 "Сначала выберите папку игры с data/data.pak."),
    "err_out": ("请选择输出目录。", "Pick an output folder.", "Выберите папку результата."),
    "err_work_inside_game": ("工作目录不能位于游戏目录内。",
                             "The work folder must not be inside the game folder.",
                             "Рабочая папка не может быть внутри папки игры."),
}

_current = "zh"
_callbacks = []


def L(key, **kwargs):
    row = TABLE.get(key, (key, key, key))
    idx = LANGUAGES.index(_current) if _current in LANGUAGES else 0
    text = row[idx] if idx < len(row) else row[0]
    try:
        return text.format(**kwargs) if kwargs else text
    except (KeyError, ValueError):
        return text


def apply_font(_root):
    """No-op: the OS default UI font already covers zh/en/ru."""
    return None


class _Lang:
    @property
    def current(self):
        return _current

    @current.setter
    def current(self, code):
        global _current
        if code in LANGUAGES:
            _current = code
            for cb in list(_callbacks):
                cb()

    def on_change(self, cb):
        _callbacks.append(cb)


lang = _Lang()
