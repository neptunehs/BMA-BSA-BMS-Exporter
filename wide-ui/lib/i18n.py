#!/usr/bin/env python3
"""i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES, apply_font

默认语言跟随系统 locale：zh → 中文；ru → 俄文；其他 → 英文。
locale 按 "_" 前段匹配（zh_CN.UTF-8 / ru_RU.cp1251 等带编码后缀的情况）。
下拉框里显示的是 LANGUAGE_NAMES（中文 / English / Русский），不是语言代码。
"""

from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")

#: 下拉框里显示的语言名（各语言下保持自身写法，不需要翻译）
LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
    "ru": "Русский",
}

#: The lookup-failure text is a contract, not a translation: every language
#: shows the same sentence so the message cannot drift between locales.
LOOKUP_MISSING_TEXT = "请将mod文件夹放入游戏目录后再选择游戏目录下的对应文件。"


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
        "lookup_error": "找不到文件",
        "run_error": "迁移失败",
        "lbl_log": "日志:",
        "title": "KB 宽屏 UI 迁移 (Wide UI)",

        "lbl_mod_dir": "mod 文件夹:",
        "btn_browse": "浏览…",
        "dlg_mod_title": "选择 mod 文件夹（放在游戏目录的 sessions 下）",
        "hint_mod_none": "未选择（点「浏览…」选游戏目录 sessions 下的 mod 文件夹）",
        "hint_mod_ok": "→ 游戏目录: {game}（sessions\\{name}）",
        "hint_mod_outside": "→ 不在游戏目录的 sessions 下",
        "hint_output":
            "输出：同名文件就地覆盖（留 .bak_wide_ui 备份），没有同名文件时写入该 mod 的 wideui 文件夹。",
        "btn_run": "开始迁移",
        "btn_open_output": "打开输出文件夹",

        "status_ready": "就绪 — 选 mod 文件夹，然后点「开始迁移」",
        "status_need_dir": "请先选择 mod 文件夹",
        "status_running": "正在迁移…",
        "status_done": "完成: 写入 {w} 个文件, 未变 {u} 个, 跳过 {m} 个",
        "status_noop": "空过：该 mod 的 UI 全部继承 addon，无需迁移",
        "status_error": "失败: {err}",

        "log_start": "== 开始迁移 ==",
        "log_game": "游戏目录: {path}",
        "log_mod": "mod 目录: {path}",
        "log_forms_added": "forms 新增条目: {n}",
        "log_skipped": "跳过 {file}（{reason}）",
        "log_warn": "警告: {text}",
        "log_detail": "原因: {text}",
        "confirm_quit_title": "仍在迁移",
        "confirm_quit_body": "迁移正在写文件，确定现在就退出吗？",
        "log_report": "报告: {path}",
        "log_none": "没有需要迁移的窗体（forms 表已是最新，或该 mod 没有覆盖宽屏窗体）。",
        "log_noop": "空过：该 mod 没有自己的 forms 表，也没有改过任何 UI（UI 全部继承 addon），不写任何文件。",

        "summary_title": "迁移完成",
        "summary_body":
            "写入 {w} 个文件（新建 {c} 个，覆盖 {o} 个），未变跳过 {u} 个。\n\n报告: {report}",
        "open_failed": "打不开文件夹: {err}",
    },

    "en": {
        "lang_label": "Language:",
        "notice": "Notice",
        "input_error": "Input error",
        "lookup_error": "File not found",
        "run_error": "Migration failed",
        "lbl_log": "Log:",
        "title": "KB Wide UI migration",

        "lbl_mod_dir": "Mod folder:",
        "btn_browse": "Browse…",
        "dlg_mod_title": "Select the mod folder (under the game directory's sessions)",
        "hint_mod_none": "Nothing selected (pick the mod folder under the game's sessions)",
        "hint_mod_ok": "-> game directory: {game} (sessions\\{name})",
        "hint_mod_outside": "-> not under a game directory's sessions folder",
        "hint_output":
            "Output: a same-name file is overwritten in place (a .bak_wide_ui copy is kept); "
            "otherwise the file goes into that mod's wideui folder.",
        "btn_run": "Start migration",
        "btn_open_output": "Open output folder",

        "status_ready": "Ready - pick the mod folder, then start",
        "status_need_dir": "Pick the mod folder first",
        "status_running": "Migrating…",
        "status_done": "Done: {w} file(s) written, {u} unchanged, {m} skipped",
        "status_noop": "No-op: all UI inherited from addon, nothing to migrate",
        "status_error": "Failed: {err}",

        "log_start": "== migration start ==",
        "log_game": "game directory: {path}",
        "log_mod": "mod directory: {path}",
        "log_forms_added": "forms entries added: {n}",
        "log_skipped": "skipped {file} ({reason})",
        "log_warn": "warning: {text}",
        "log_detail": "detail: {text}",
        "confirm_quit_title": "Migration in progress",
        "confirm_quit_body": "The migration is still writing files. Quit now anyway?",
        "log_report": "report: {path}",
        "log_none": "Nothing to migrate (the forms table is already up to date, or this mod overrides no wide form).",
        "log_noop": "No-op: the mod ships no own forms table and overrides no UI (all UI inherited from addon); nothing written.",

        "summary_title": "Migration finished",
        "summary_body":
            "{w} file(s) written ({c} new, {o} overwritten), {u} unchanged/skipped.\n\nReport: {report}",
        "open_failed": "Cannot open the folder: {err}",
    },

    "ru": {
        "lang_label": "Язык:",
        "notice": "Уведомление",
        "input_error": "Ошибка ввода",
        "lookup_error": "Файл не найден",
        "run_error": "Миграция не удалась",
        "lbl_log": "Журнал:",
        "title": "KB Широкий интерфейс (Wide UI)",

        "lbl_mod_dir": "Папка мода:",
        "btn_browse": "Обзор…",
        "dlg_mod_title": "Выберите папку мода (в sessions каталога игры)",
        "hint_mod_none": "Не выбрано (выберите папку мода в sessions каталога игры)",
        "hint_mod_ok": "-> каталог игры: {game} (sessions\\{name})",
        "hint_mod_outside": "-> не внутри sessions каталога игры",
        "hint_output":
            "Вывод: файл с тем же именем перезаписывается на месте (сохраняется копия .bak_wide_ui); "
            "иначе файл пишется в папку wideui этого мода.",
        "btn_run": "Начать миграцию",
        "btn_open_output": "Открыть папку вывода",

        "status_ready": "Готово — выберите папку мода и запустите",
        "status_need_dir": "Сначала выберите папку мода",
        "status_running": "Идёт миграция…",
        "status_done": "Готово: записано {w} файл(ов), без изменений {u}, пропущено {m}",
        "status_noop": "Пропуск: весь UI унаследован от addon, мигрировать нечего",
        "status_error": "Ошибка: {err}",

        "log_start": "== начало миграции ==",
        "log_game": "каталог игры: {path}",
        "log_mod": "каталог мода: {path}",
        "log_forms_added": "добавлено записей forms: {n}",
        "log_skipped": "пропущено {file} ({reason})",
        "log_warn": "предупреждение: {text}",
        "log_detail": "причина: {text}",
        "confirm_quit_title": "Миграция ещё идёт",
        "confirm_quit_body": "Миграция всё ещё пишет файлы. Всё равно выйти?",
        "log_report": "отчёт: {path}",
        "log_none": "Нечего мигрировать (таблица forms уже актуальна или мод не переопределяет широкие формы).",
        "log_noop": "Пропуск: у мода нет своей таблицы forms и нет переопределённого UI (весь UI унаследован от addon); ничего не записано.",

        "summary_title": "Миграция завершена",
        "summary_body":
            "Записано {w} файл(ов): новых {c}, перезаписано {o}, без изменений {u}.\n\nОтчёт: {report}",
        "open_failed": "Не удаётся открыть папку: {err}",
    },
}

#: The lookup failure text is shared verbatim by all three tables.
for _table in STRINGS.values():
    _table["lookup_missing"] = LOOKUP_MISSING_TEXT


def _check_keys() -> None:
    base = set(STRINGS["zh"])
    for code, table in STRINGS.items():
        missing = base - set(table)
        extra = set(table) - base
        if missing or extra:
            raise AssertionError(
                "i18n key mismatch for %r: missing=%s extra=%s"
                % (code, sorted(missing), sorted(extra))
            )


_check_keys()


class Lang:
    """Tiny runtime language switcher with change callbacks."""

    def __init__(self, code: str | None = None):
        self._code = code if code in LANGUAGES else detect_language()
        self._listeners = []

    @property
    def code(self) -> str:
        return self._code

    def set(self, code: str) -> None:
        if code not in LANGUAGES or code == self._code:
            return
        self._code = code
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                pass

    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    def t(self, key: str, **kwargs) -> str:
        table = STRINGS.get(self._code) or STRINGS["en"]
        text = table.get(key, STRINGS["en"].get(key, key))
        for k, v in kwargs.items():
            text = text.replace("{" + k + "}", str(v))
        return text


lang = Lang()


def L(key: str, **kwargs) -> str:
    return lang.t(key, **kwargs)


def apply_font(root) -> None:
    """Russian (and CJK) text needs a font that carries the glyphs."""
    try:
        from tkinter import font as tkfont

        family = "Segoe UI" if lang.code == "ru" else "Microsoft YaHei UI"
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=family)
            except Exception:
                continue
    except Exception:
        pass
