#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库，供 gui_bma_to_cms.py 使用：

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES, apply_font

默认语言跟随系统 locale：zh → 中文；ru → 俄文；其他 → 英文。
"""

from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")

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
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    if code == "zh":
        return "zh"
    if code == "ru":
        return "ru"
    return "en"


STRINGS: dict = {
    "zh": {
        "lang_label": "语言:",
        "notice": "提示",
        "input_error": "输入错误",
        "title": "BMA → 碰撞网格 (.cms)",
        "lbl_bma": "BMA 模型（单选）:",
        "btn_browse": "选择...",
        "dlg_bma_title": "选择 BMA 模型文件",
        "ft_bma": "BMA 文件",
        "lbl_out": "输出 .cms:",
        "btn_browse_out": "选择...",
        "dlg_out_title": "选择 .cms 输出路径",
        "ft_cms": "CMS 文件",
        "hint_out": "默认与 BMA 同目录：collision_<模型名>.cms（游戏按命名约定自动加载）",
        "hint_scope": "仅生成整模型单盒碰撞体（bind 姿态 AABB）；BMA 中不含 collision_* 对象信息。",
        "hint_spawnscale": "盒为模型局部空间；运行时 main.spawnscale 会缩放碰撞体，不要再手动乘一次缩放。",
        "chk_verify": "生成后回读校验（cms_reader）",
        "btn_preview": "预览 AABB",
        "btn_generate": "生成 .cms",
        "btn_clear": "清空日志",
        "status_ready": "就绪",
        "status_preview": "正在读取 BMA ...",
        "status_generating": "正在生成碰撞网格 ...",
        "lbl_aabb": "AABB (游戏空间):",
        "lbl_verts": "顶点数:",
        "lbl_size": "尺寸 (X × Y × Z):",
        "lbl_output": "输出:",
        "lbl_log": "日志:",
        "warn_no_bma": "请选择 BMA 文件",
        "warn_no_out": "请选择输出 .cms 路径",
        "err_same_path": "输出路径不能与 BMA 文件相同",
        "err_preview": "读取 BMA 失败：\n{e}",
        "err_generate": "生成失败：\n{e}",
        "err_exception": "异常：\n{e}",
        "log_bma": "输入 BMA：{path}",
        "log_aabb": "AABB min={lo} max={hi}",
        "log_verts": "顶点数：{n}",
        "log_written": "已写入：{path}（{size} 字节）",
        "log_verified": "回读校验通过：version=0x{ver:08X} label=0x{label:08X} parts={parts}",
        "log_no_verify": "回读校验已关闭",
        "done_title": "完成",
    },
    "en": {
        "lang_label": "Language:",
        "notice": "Notice",
        "input_error": "Input error",
        "title": "BMA → Collision Mesh (.cms)",
        "lbl_bma": "BMA model (single):",
        "btn_browse": "Browse...",
        "dlg_bma_title": "Select BMA model file",
        "ft_bma": "BMA files",
        "lbl_out": "Output .cms:",
        "btn_browse_out": "Browse...",
        "dlg_out_title": "Select .cms output path",
        "ft_cms": "CMS files",
        "hint_out": "Default = next to the BMA: collision_<model>.cms (auto-loaded by naming convention)",
        "hint_scope": "Emits one whole-model box (bind-pose AABB) only; BMA carries no collision_* objects.",
        "hint_spawnscale": "Box is in model-local space; runtime main.spawnscale scales the collision shape — do not pre-scale it.",
        "chk_verify": "Read back and verify (cms_reader)",
        "btn_preview": "Preview AABB",
        "btn_generate": "Generate .cms",
        "btn_clear": "Clear log",
        "status_ready": "Ready",
        "status_preview": "Reading BMA ...",
        "status_generating": "Generating collision mesh ...",
        "lbl_aabb": "AABB (game space):",
        "lbl_verts": "Vertices:",
        "lbl_size": "Size (X × Y × Z):",
        "lbl_output": "Output:",
        "lbl_log": "Log:",
        "warn_no_bma": "Select a BMA file",
        "warn_no_out": "Select an output .cms path",
        "err_same_path": "Output path must differ from the BMA file",
        "err_preview": "Failed to read BMA:\n{e}",
        "err_generate": "Generation failed:\n{e}",
        "err_exception": "Exception:\n{e}",
        "log_bma": "Input BMA: {path}",
        "log_aabb": "AABB min={lo} max={hi}",
        "log_verts": "Vertices: {n}",
        "log_written": "Written: {path} ({size} bytes)",
        "log_verified": "Read-back OK: version=0x{ver:08X} label=0x{label:08X} parts={parts}",
        "log_no_verify": "Read-back verification disabled",
        "done_title": "Done",
    },
    "ru": {
        "lang_label": "Язык:",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",
        "title": "BMA → Коллизия (.cms)",
        "lbl_bma": "Модель BMA (один файл):",
        "btn_browse": "Выбрать...",
        "dlg_bma_title": "Выберите файл BMA",
        "ft_bma": "Файлы BMA",
        "lbl_out": "Выходной .cms:",
        "btn_browse_out": "Выбрать...",
        "dlg_out_title": "Выберите путь для .cms",
        "ft_cms": "Файлы CMS",
        "hint_out": "По умолчанию рядом с BMA: collision_<имя>.cms (загружается по имени)",
        "hint_scope": "Создаётся только один box по всей модели (AABB в bind-позе); в BMA нет объектов collision_*.",
        "hint_spawnscale": "Box в локальном пространстве модели; main.spawnscale масштабирует коллизию во время исполнения — не масштабируйте заранее.",
        "chk_verify": "Проверить чтением (cms_reader)",
        "btn_preview": "Показать AABB",
        "btn_generate": "Создать .cms",
        "btn_clear": "Очистить журнал",
        "status_ready": "Готово",
        "status_preview": "Чтение BMA ...",
        "status_generating": "Создание коллизии ...",
        "lbl_aabb": "AABB (игровое пространство):",
        "lbl_verts": "Вершины:",
        "lbl_size": "Размер (X × Y × Z):",
        "lbl_output": "Выход:",
        "lbl_log": "Журнал:",
        "warn_no_bma": "Выберите файл BMA",
        "warn_no_out": "Выберите путь для .cms",
        "err_same_path": "Путь выхода не должен совпадать с BMA",
        "err_preview": "Не удалось прочитать BMA:\n{e}",
        "err_generate": "Ошибка создания:\n{e}",
        "err_exception": "Исключение:\n{e}",
        "log_bma": "Входной BMA: {path}",
        "log_aabb": "AABB min={lo} max={hi}",
        "log_verts": "Вершин: {n}",
        "log_written": "Записано: {path} ({size} байт)",
        "log_verified": "Проверка чтением OK: version=0x{ver:08X} label=0x{label:08X} parts={parts}",
        "log_no_verify": "Проверка чтением отключена",
        "done_title": "Готово",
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
            except Exception:
                pass

    def on_change(self, callback) -> None:
        self._callbacks.append(callback)


lang = Lang()


def L(key: str, **kwargs) -> str:
    return lang.t(key, **kwargs)


def apply_font(root, lang_code: str | None = None) -> None:
    """俄语字体兜底（Windows Segoe UI 含西里尔字母）。"""
    code = lang_code or lang.current
    try:
        if code == "ru":
            root.option_add("*Font", "{Segoe UI} 10")
    except Exception:
        pass
