#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PTB Viewer -- edit .pt particle code and preview the resulting .ptb effect.

The window is split into two panes: the left pane holds editable .pt code and
the right pane renders the compiled .ptb particle effect.  Opening a .ptb
renders it to .pt text; Preview compiles the left pane back to .ptb and plays
it; Save writes the compiled binary.  Compilation errors are reported in the
status bar and on the preview canvas.

Data sources (all shipped in this folder):
  * lib/ptb_io.py            -- .ptb parser (byte-exact round trip)
  * lib/ptb_to_pt.py         -- .ptb -> .pt text renderer
  * lib/pt_to_ptb.py         -- .pt text -> .ptb compiler
  * lib/ptb_sim.py           -- fixed-step particle simulation
  * lib/ptb_render.py        -- software rasterizer and camera
  * lib/dds_decoder.py       -- optional texture decoder for .dds files
  * lib/updaters.json        -- updater table: id, command name, argument kinds
  * lib/updater_semantics.json -- parameter roles and one-line mechanisms

Usage:
    python gui_ptb_viewer.py [file.ptb] [--lang zh|en|ru]
    python gui_ptb_viewer.py <file.ptb> --dump json
    python gui_ptb_viewer.py <file.ptb> --dump text
"""
from __future__ import annotations

import argparse
import json
import locale
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)
import ptb_io  # noqa: E402
import ptb_to_pt  # noqa: E402
import pt_to_ptb  # noqa: E402
import ptb_sim  # noqa: E402
import ptb_render  # noqa: E402

UPDATERS_JSON = os.path.join(LIB, "updaters.json")
# Parameter role table (roles, written fields, one-line mechanism per id).
SEMANTICS_JSON = os.path.join(LIB, "updater_semantics.json")

# Ids that exist in the updater table but were never observed in the shipped
# corpus (a full scan of the reachable .ptb files).  Their shape is accepted
# from the format definition, and the UI marks them as "no sample".
UNSEEN_IDS = frozenset({0x09, 0x10, 0x1B, 0x1F, 0x20, 0x23, 0x26,
                        0x27, 0x28, 0x29, 0x2A, 0x30, 0x31})

# Argument kind -> the console reader that consumes it.
KIND_READER = {"i": "int", "f": "float", "s": "string"}
KIND_LABEL = {"i": "int", "f": "float", "s": "string", "?": "?"}

# Known samples that fail the label check; only used for a status hint.
KNOWN_BAD = {"dragon_ice_breath.ptb"}


# --------------------------------------------------------------------- i18n
LANG_NAMES = {"zh": "中文", "en": "English", "ru": "Русский"}

STRINGS = {
    "zh": {
        "title": "PTB 粒子效果查看器",
        "btn_open": "打开ptb",
        "btn_new": "新建ptb",
        "btn_preview": "预览",
        "btn_save": "保存ptb",
        "lang_label": "语言:",
        "ft_ptb": "PTB 粒子文件",
        "dlg_open": "选择 .ptb 文件",
        "dlg_save": "保存 .ptb 文件",
        "status_ready": "就绪 — 打开或新建一个 ptb",
        "status_new": "新建 ptb — 编辑左侧 pt 代码后点“预览”",
        "status_loaded": "{name}    版本 ver={ver} minor={minor}    {ne} 个效果    {nb} 字节",
        "status_preview_ok": "预览已更新 — {ne} 个效果，{nb} 字节",
        "status_saved": "已保存: {name} ({nb} 字节)",
        "status_compile_failed": "pt → ptb 编译失败: {e}",
        "status_open_failed": "打开失败: {e}",
        "status_save_failed": "保存失败: {e}",
        "status_render_failed": "渲染失败: {e}",
        "status_failed": "解析失败: {e}",
        "canvas_empty": "打开或新建 ptb 开始",
        "canvas_error_title": "预览失败 (pt → ptb)",
        "hint_preview_live": "t={t:.2f}s  tick={tick}  live={live}{diag}",
        "hint_preview_warn": "警告 ({n}): {first}",
        "n_version": "版本 ver={ver}  minor={minor}  (version_word=0x{w:08X})",
        "n_bounds": "边界 min={a}  max={b}",
        "n_decls": "声明 ({n})",
        "n_main": "主效果: {name}",
        "n_effects": "效果 ({n})",
        "n_props": "属性 ({n})",
        "n_spawn": "spawn 更新 ({n})",
        "n_exec": "exec 更新 ({n})",
        "n_texture": "贴图: {name}",
        "n_mesh": "网格: {name}",
        "n_anim": "动画: {name}",
        "c_item": "项", "c_value": "值", "c_index": "序号", "c_type": "类型",
        "c_field": "对象字段", "c_note": "说明",
        "c_prop": "属性", "c_cmd": ".pt 命令", "c_slot": "槽位",
        "tag_ok": "已核",
        "tag_decomp": "已核(格式定义)·无样本",
        "tag_unknown": "无权威解读",
        "note_semantics": "参数语义未定：只给编号/类型/对象字段，不解释含义",
        "note_noargs": "无参数",
        "note_reader": "{kind}",
        "hint_update": "{tag}   id 0x{tid:02X}   {help}",
        "hint_unknown": "id 0x{tid:02X} 不在已知 updater 表里",
        "hint_file": "解析器 lib/ptb_io.py；updater 表 lib/updaters.json",
        "hint_semantics": "注：{n} 个参数的语义未定",
        "c_role": "参数角色",
        "role_unknown": "未定",
        "hint_sem": "参数语义：{text}",
        "hint_sem_ev": "",
        "hint_sem_src": "参数角色与机制来自格式说明；数值逐字节取自 .ptb。"
                        "选中单条 update 可看该命令的参数含义。",
    },
    "en": {
        "title": "PTB Particle Viewer",
        "btn_open": "Open ptb",
        "btn_new": "New ptb",
        "btn_preview": "Preview",
        "btn_save": "Save ptb",
        "lang_label": "Language:",
        "ft_ptb": "PTB particle files",
        "dlg_open": "Select a .ptb file",
        "dlg_save": "Save .ptb file",
        "status_ready": "Ready -- open or create a ptb",
        "status_new": "New ptb -- edit the pt code on the left, then click Preview",
        "status_loaded": "{name}    ver={ver} minor={minor}    {ne} effects    {nb} bytes",
        "status_preview_ok": "preview updated -- {ne} effect(s), {nb} bytes",
        "status_saved": "saved: {name} ({nb} bytes)",
        "status_compile_failed": "pt to ptb compile failed: {e}",
        "status_open_failed": "open failed: {e}",
        "status_save_failed": "save failed: {e}",
        "status_render_failed": "render failed: {e}",
        "status_failed": "parse failed: {e}",
        "canvas_empty": "Open or create a ptb to begin",
        "canvas_error_title": "Preview failed (pt to ptb)",
        "hint_preview_live": "t={t:.2f}s  tick={tick}  live={live}{diag}",
        "hint_preview_warn": "warning ({n}): {first}",
        "n_version": "version ver={ver}  minor={minor}  (version_word=0x{w:08X})",
        "n_bounds": "bounds min={a}  max={b}",
        "n_decls": "declarations ({n})",
        "n_main": "main effect: {name}",
        "n_effects": "effects ({n})",
        "n_props": "properties ({n})",
        "n_spawn": "spawn updates ({n})",
        "n_exec": "exec updates ({n})",
        "n_texture": "texture: {name}",
        "n_mesh": "mesh: {name}",
        "n_anim": "anim: {name}",
        "c_item": "item", "c_value": "value", "c_index": "#", "c_type": "type",
        "c_field": "obj field", "c_note": "note",
        "c_prop": "property", "c_cmd": ".pt command", "c_slot": "slot",
        "tag_ok": "verified",
        "tag_decomp": "verified (format definition) - no sample",
        "tag_unknown": "no authoritative reading",
        "note_semantics": "argument semantics unknown: only index/type/obj field are shown",
        "note_noargs": "no arguments",
        "note_reader": "{kind}",
        "hint_update": "{tag}   id 0x{tid:02X}   {help}",
        "hint_unknown": "id 0x{tid:02X} is not in the known updater table",
        "hint_file": "parser lib/ptb_io.py; updater table lib/updaters.json",
        "hint_semantics": "note: {n} argument(s) have unknown semantics",
        "c_role": "arg role",
        "role_unknown": "unknown",
        "hint_sem": "semantics: {text}",
        "hint_sem_ev": "",
        "hint_sem_src": "argument roles and mechanism come from the format notes; "
                        "values are byte-exact from the .ptb. Select a single update "
                        "to see that command's argument meanings.",
    },
    "ru": {
        "title": "PTB Particle Viewer",
        "btn_open": "Открыть ptb",
        "btn_new": "Новый ptb",
        "btn_preview": "Предпросмотр",
        "btn_save": "Сохранить ptb",
        "lang_label": "Язык:",
        "ft_ptb": "Файлы частиц PTB",
        "dlg_open": "Выберите файл .ptb",
        "dlg_save": "Сохранить файл .ptb",
        "status_ready": "Готово — откройте или создайте ptb",
        "status_new": "Новый ptb — отредактируйте pt-код слева и нажмите «Предпросмотр»",
        "status_loaded": "{name}    ver={ver} minor={minor}    эффектов {ne}    {nb} байт",
        "status_preview_ok": "предпросмотр обновлён — эффектов {ne}, {nb} байт",
        "status_saved": "сохранено: {name} ({nb} байт)",
        "status_compile_failed": "ошибка компиляции pt → ptb: {e}",
        "status_open_failed": "ошибка открытия: {e}",
        "status_save_failed": "ошибка сохранения: {e}",
        "status_render_failed": "ошибка рендера: {e}",
        "status_failed": "ошибка разбора: {e}",
        "canvas_empty": "Откройте или создайте ptb",
        "canvas_error_title": "Ошибка предпросмотра (pt → ptb)",
        "hint_preview_live": "t={t:.2f}s  tick={tick}  live={live}{diag}",
        "hint_preview_warn": "предупреждение ({n}): {first}",
        "n_version": "версия ver={ver}  minor={minor}  (version_word=0x{w:08X})",
        "n_bounds": "границы min={a}  max={b}",
        "n_decls": "объявления ({n})",
        "n_main": "главный эффект: {name}",
        "n_effects": "эффекты ({n})",
        "n_props": "свойства ({n})",
        "n_spawn": "spawn-обновления ({n})",
        "n_exec": "exec-обновления ({n})",
        "n_texture": "текстура: {name}",
        "n_mesh": "меш: {name}",
        "n_anim": "анимация: {name}",
        "c_item": "пункт", "c_value": "значение", "c_index": "№", "c_type": "тип",
        "c_field": "поле", "c_note": "прим.",
        "c_prop": "свойство", "c_cmd": "команда .pt", "c_slot": "слот",
        "tag_ok": "проверено",
        "tag_decomp": "проверено (описание формата) — нет примеров",
        "tag_unknown": "нет авторитетного чтения",
        "note_semantics": "семантика аргументов неизвестна",
        "note_noargs": "без аргументов",
        "note_reader": "{kind}",
        "hint_update": "{tag}   id 0x{tid:02X}   {help}",
        "hint_unknown": "id 0x{tid:02X} отсутствует в таблице updater",
        "hint_file": "парсер lib/ptb_io.py; таблица lib/updaters.json",
        "hint_semantics": "примечание: семантика {n} аргумент(ов) неизвестна",
        "c_role": "роль арг.",
        "role_unknown": "не опред.",
        "hint_sem": "семантика: {text}",
        "hint_sem_ev": "",
        "hint_sem_src": "роли аргументов и механизм — из описания формата; "
                        "значения берутся из .ptb побайтово.",
    },
}


def detect_language() -> str:
    try:
        raw = locale.getdefaultlocale()[0] or ""
    except Exception:
        raw = ""
    if not raw:
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    return code if code in STRINGS else "en"


class L:
    """Small local i18n helper (zh / en / ru string tables)."""

    def __init__(self, lang: str | None = None):
        self.current = lang if lang in STRINGS else detect_language()

    def __call__(self, key: str, **kw) -> str:
        s = STRINGS[self.current].get(key, key)
        if kw:
            try:
                return s.format(**kw)
            except Exception:
                return s
        return s


# ------------------------------------------------------------- data layer
def load_updaters(path: str = UPDATERS_JSON) -> dict:
    """type_id -> row of the authoritative updater table."""
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    return {r["type_id"]: r for r in doc["rows"] if r["type_id"]}


_SEM = None


def load_semantics(path: str = SEMANTICS_JSON) -> dict:
    """'0xNN' -> {roles, writes, zh, en, ru}.

    A missing or corrupt table returns an empty mapping: the UI then shows
    "semantics unknown" instead of crashing or guessing.
    """
    global _SEM
    if _SEM is None:
        try:
            with open(path, encoding="utf-8") as fh:
                _SEM = json.load(fh)["updaters"]
        except Exception:
            _SEM = {}
    return _SEM


def sem_text(entry: dict | None, lang: str) -> tuple:
    """-> (text, is_fallback).

    zh/en are used directly; a missing ru text falls back to en and is marked
    (no invented translations).
    """
    if not entry:
        return "", False
    if lang == "ru":
        if entry.get("ru"):
            return entry["ru"], False
        return entry.get("en", ""), True
    if lang == "zh":
        if entry.get("zh"):
            return entry["zh"], False
        return entry.get("en", ""), True
    return entry.get("en", ""), False


def arg_kinds(row: dict | None, tid: int, n: int) -> tuple[list, str]:
    """per-argument kind for `n` stored slots.

    Preferred source = the parser's recorded kinds (row["parser_offsets"]).
    When the parser does not cover every stored slot (0x22 stores 7 but its
    parser reads 6) fall back to the reader's binary layout so nothing is
    silently dropped.
    """
    if row:
        ks = [p[2] for p in row["parser_offsets"]]
        if len(ks) == n:
            return ks, "parser"
    ks = []
    for k in ptb_io.upd_arg_kinds(tid):
        ks.append("f" if k in ("v3", "v4") else "s" if k in ("r", "s") else k)
    ks = ks[:n] + ["?"] * max(0, n - len(ks))
    return ks, "layout"


def arg_offsets(row: dict | None, n: int) -> list:
    offs = [None] * n
    if row:
        for idx, off, _kind, _line in row["parser_offsets"]:
            if 0 <= idx < n:
                offs[idx] = off
    return offs


def describe_update(u, table: dict, sem: dict | None = None) -> dict:
    row = table.get(u.type_id)
    data = list(u.data)
    n = len(data)
    kinds, kind_src = arg_kinds(row, u.type_id, n)
    offs = arg_offsets(row, n)
    entry = (load_semantics() if sem is None else sem).get("0x%02X" % u.type_id)
    args = []
    for i, val in enumerate(data):
        k = kinds[i] if i < len(kinds) else "?"
        # 角色记号来自 §11 语义表；取不到就是 None（界面显示"未定"，不猜）
        role = entry["roles"][i] if entry and i < len(entry["roles"]) else None
        args.append({"i": i, "kind": k, "offset": offs[i], "role": role,
                     "reader": KIND_READER.get(k), "value": val})
    d = {"type_id": u.type_id,
         "cmd": row["pt_name"] if row else None,
         "cls": row["cls"] if row else None,
         "help": row["help"] if row else "",
         "verified": row is not None,
         "corpus_seen": u.type_id not in UNSEEN_IDS,
         "kind_source": kind_src,
         "n_args": n, "args": args,
         "semantics_known": entry is not None}
    if entry:
        d["sem"] = {"zh": entry.get("zh", ""), "en": entry.get("en", ""),
                    "ru": entry.get("ru")}
        d["sem_evidence"] = list(entry.get("evidence") or [])
        d["sem_writes"] = list(entry.get("writes") or [])
    if row:
        vt = row.get("vt_entries") or []
        d["evidence"] = {
            "obj": row["vt"],
            "class_line": row["fixup_line"],
            "console_spec": row["console_spec"],
            "help": row["help"],
            "parser": row["parser"], "parser_line": row["parser_line"],
            "writer": row["writer"], "writer_line": row["writer_line"],
            # 虚表入口：其中一条就是 parser（地址相同），另一条语义未读
            "vtable": [{"addr": a, "c_line": ln,
                        "is_parser": bool(row["parser"]) and a.lower().endswith(
                            "%08x" % row["parser"])}
                       for a, ln in vt],
        }
    return d


def describe_effect(ef, table: dict) -> dict:
    props = []
    for name in ef.FIELDS:
        try:
            val = ef.get_field(name)
        except Exception:
            continue
        kind = "f" if name in ptb_io.FLOAT_FIELDS else "i"
        accessor = ef.FIELDS[name][0]
        slot = accessor[0] + ("" if accessor[0] in ("S", "g", "P")
                              else "[%d][%d]" % (accessor[1], accessor[2]))
        if accessor[0] == "S":
            slot = "S[%d]" % accessor[1]
        elif accessor[0] == "g":
            slot = accessor[1]
        elif accessor[0] == "V":
            slot = "V%d[%d]" % (accessor[1], accessor[2])
        elif accessor[0] == "P":
            slot = "P[%d]" % accessor[1]
        props.append({"field": name, "cmd": ef.FIELDS[name][1],
                      "kind": kind, "slot": slot, "value": val})
    return {"name": ef.name, "tex": ef.tex, "mesh": ef.mesh, "anim": ef.anim,
            "n_scalars": len(ef.scalars),
            "properties": props,
            "upd_a": [describe_update(u, table) for u in ef.upd_a],
            "upd_b": [describe_update(u, table) for u in ef.upd_b]}


def build_tree(ptb, table: dict, path: str = "", size: int = 0) -> dict:
    return {"file": os.path.basename(path) if path else "",
            "path": path, "bytes": size,
            "ver": ptb.ver, "minor": ptb.minor,
            "version_word": ptb.version_word,
            "bounds": {"min": list(ptb.bmin), "max": list(ptb.bmax)},
            "decls": list(ptb.decls), "main": ptb.main,
            "effects": [describe_effect(e, table) for e in ptb.effects]}


def load_file(path: str) -> tuple:
    """-> (tree|None, error|None, size)"""
    with open(path, "rb") as fh:
        data = fh.read()
    ptb = ptb_io.Ptb.loads(data)
    return build_tree(ptb, load_updaters(), path, len(data)), None, len(data)


# ------------------------------------------------------------- text dump
def dump_text(tree: dict, l: L) -> str:
    out = []
    w = out.append
    w("%s  (%d bytes)" % (tree["file"], tree["bytes"]))
    w("  " + l("n_version", ver=tree["ver"], minor=tree["minor"],
               w=tree["version_word"]))
    w("  " + l("n_bounds", a=tree["bounds"]["min"], b=tree["bounds"]["max"]))
    w("  " + l("n_main", name=tree["main"]))
    w("  " + l("n_decls", n=len(tree["decls"])) + ": " + ", ".join(tree["decls"]))
    for e in tree["effects"]:
        w("")
        w("== effect %s" % e["name"])
        for key, lbl in (("tex", "n_texture"), ("mesh", "n_mesh"), ("anim", "n_anim")):
            if e[key]:
                w("   " + l(lbl, name=e[key]))
        w("   " + l("n_props", n=len(e["properties"])) + ":")
        for p in e["properties"]:
            w("     %-24s %-38s %-6s %s" % (p["field"], p["cmd"], p["kind"],
                                            _fmt(p["value"])))
        for tag, key in (("n_spawn", "upd_a"), ("n_exec", "upd_b")):
            ups = e[key]
            w("   %s:" % l(tag, n=len(ups)))
            for u in ups:
                tk = l("tag_ok") if u["verified"] else l("tag_unknown")
                if u["verified"] and not u["corpus_seen"]:
                    tk = l("tag_decomp")
                w("     0x%02X %-42s [%s]" % (u["type_id"], u["cmd"] or "?",
                                              tk))
                if u["verified"]:
                    w("          id 0x%02X  %s" % (u["type_id"], u["help"] or "-"))
                if not u["args"]:
                    w("          " + l("note_noargs"))
                for a in u["args"]:
                    off = ("+%d" % a["offset"]) if a["offset"] is not None else "?"
                    rd = a["reader"] or "-"
                    w("          arg%-3d %-6s @%-5s %-22s %-16s %s"
                      % (a["i"], KIND_LABEL.get(a["kind"], a["kind"]), off,
                         _fmt(a["value"]), a["role"] or "?", rd))
                if u["semantics_known"]:
                    txt, fb = sem_text(u["sem"], l.current)
                    w("          " + _ascii_math(l(
                        "hint_sem", text=txt + ("   (en)" if fb else ""))))
    w("")
    w("  " + l("hint_file"))
    return "\n".join(out)


def _hex(v):
    return "%08X" % v if isinstance(v, int) else "-"


# 控制台（GBK）友好的数学符号折叠，只用于 --dump text；GUI 仍显示原符号
_MATH = {"±": "+/-", "−": "-", "×": "*", "≤": "<=", "≥": ">=",
         "·": ".", "π": "pi", "→": "->"}


def _ascii_math(s: str) -> str:
    for k, v in _MATH.items():
        s = s.replace(k, v)
    return s


def _fmt(v):
    if isinstance(v, float):
        return "%.6g" % v
    if isinstance(v, str):
        return '"%s"' % v
    return str(v)


# ------------------------------------------------------------------- GUI
DEFAULT_PT = """# declarations
particle_effect_declare "new_effect"

# effects

# effect 'new_effect'
particle_effect "new_effect"
particle_texture ""
particle_type 0
particle_layer 0
particle_blend 1 5 2
particle_emissionrate 10.000000
particle_lifetime 0 0
particle_spawn_boxposition 0.000000 0.000000 0.000000 0.100000 0.100000 0.100000
particle_spawn_randomsize 0.500000 0.500000
particle_spawn_boxcolor 1.000000 1.000000 1.000000 1.000000 0.000000 0.000000 0.000000 0.000000
particle_spawn_randomtime 5.000000 3.000000
particle_spawn_randomrotation 0.000000 0.000000
particle_exec_rotationspeed 0.000000 0.000000 60.000000
particle_exec_colorspeed 0.000000 0.000000 0.000000 0.000000 0.000000 0.000000

# extra information for particle tool
particle_tool_bounds -1.000000 -1.000000 -1.000000 1.000000 1.000000 1.000000
particle_tool_cmd_0 "new_effect"
"""


class PtbViewer:
    def __init__(self, root, path: str | None = None, lang: str | None = None):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.root = root
        self.l = L(lang)
        self.table = load_updaters()

        self.current_path: str | None = None
        self.src_dir: str | None = None
        self.ver = 0x0011
        self.minor = 0x0002
        self.ptb = None
        self.sim = None
        self.seed = 1
        self.live_tick = 0
        self.playing = True
        self.blend = "auto"
        self.speed = 1.0
        self.effect_scale = 1.0
        self.cam = ptb_render.Cam()
        self._fit_pending = False
        self._drag = None
        self._img = None
        self._ppm_path = None
        self._auto_scale = 1
        self._last_ms = 0.0
        self.render_scale = 1
        self._preview_warnings = []
        self._canvas_message = None
        self._canvas_error = None
        self._status_key = None
        self._status_kw = {}
        self._status_error = False
        self._hint_t = 0.0
        self._closing = False
        self._loop_id = None
        self._last_data = None
        self._last_ptb = None

        self._build()
        self._retranslate()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        if path:
            self.load_ptb(path)
        else:
            self._draw_canvas_message(self.l("canvas_empty"))
        self._loop_id = self.root.after(20, self._loop)

    # ---------------------------------------------------------- widgets
    def _build(self):
        tk, ttk = self.tk, self.ttk
        root = self.root
        root.geometry("1400x820")
        root.minsize(1000, 600)

        bar = ttk.Frame(root)
        bar.pack(side="top", fill="x", padx=6, pady=4)
        self.btn_open = ttk.Button(bar, command=self.on_open)
        self.btn_open.pack(side="left", padx=(0, 4))
        self.btn_new = ttk.Button(bar, command=self.on_new)
        self.btn_new.pack(side="left", padx=(0, 4))
        self.btn_preview = ttk.Button(bar, command=self.on_preview)
        self.btn_preview.pack(side="left", padx=(0, 4))
        self.btn_save = ttk.Button(bar, command=self.on_save)
        self.btn_save.pack(side="left")

        self.lbl_lang = ttk.Label(bar)
        self.lbl_lang.pack(side="right", padx=(4, 0))
        self.lang_combo = ttk.Combobox(bar, state="readonly", width=9,
                                       values=[LANG_NAMES[c] for c in STRINGS])
        self.lang_combo.current(list(STRINGS).index(self.l.current))
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang)
        self.lang_combo.pack(side="right")

        self.lbl_status = ttk.Label(root, anchor="w", wraplength=1340,
                                    justify="left")
        self.lbl_status.pack(side="top", fill="x", padx=8)

        self.lbl_hint = ttk.Label(root, anchor="w", wraplength=1340,
                                  justify="left")
        self.lbl_hint.pack(side="bottom", fill="x", padx=8, pady=(0, 6))

        pane = ttk.PanedWindow(root, orient="horizontal")
        pane.pack(side="top", fill="both", expand=True, padx=6, pady=4)

        left = ttk.Frame(pane)
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)
        self.editor = tk.Text(left, wrap="none", undo=True, maxundo=-1,
                              font=("Consolas", 10), tabs=("4c",))
        evs = ttk.Scrollbar(left, orient="vertical", command=self.editor.yview)
        ehs = ttk.Scrollbar(left, orient="horizontal", command=self.editor.xview)
        self.editor.configure(yscrollcommand=evs.set, xscrollcommand=ehs.set)
        self.editor.grid(row=0, column=0, sticky="nsew")
        evs.grid(row=0, column=1, sticky="ns")
        ehs.grid(row=1, column=0, sticky="ew")
        pane.add(left, weight=1)

        right = ttk.Frame(pane)
        self.canvas = tk.Canvas(right, bg=ptb_render.BG, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<ButtonPress-3>", self.on_press)
        self.canvas.bind("<B3-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-3>", self.on_release)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Configure>", self.on_configure)
        pane.add(right, weight=1)

    def _retranslate(self):
        l = self.l
        self.btn_open.configure(text=l("btn_open"))
        self.btn_new.configure(text=l("btn_new"))
        self.btn_preview.configure(text=l("btn_preview"))
        self.btn_save.configure(text=l("btn_save"))
        self.lbl_lang.configure(text=l("lang_label"))
        self._update_title()
        if not self.current_path and not self.editor.get("1.0", "end-1c").strip():
            self._set_status_key("status_ready")

    def _update_title(self):
        base = self.l("title")
        if self.current_path:
            base += " - " + os.path.basename(self.current_path)
        self.root.title(base)

    def _on_lang(self, _evt=None):
        code = list(STRINGS)[self.lang_combo.current()]
        self.l = L(code)
        self._retranslate()
        if self.sim is None:
            if self._canvas_error is not None:
                self._draw_canvas_message(
                    self.l("canvas_error_title") + "\n" + self._canvas_error,
                    error=True)
            elif not self.current_path and self._canvas_message:
                self._draw_canvas_message(self.l("canvas_empty"))
        self._refresh_status()

    def _set_status(self, text: str, error: bool = False):
        self.lbl_status.configure(
            text=text, foreground="#c62828" if error else "#222222")

    def _set_status_key(self, key: str, error: bool = False, **kw):
        self._status_key = key
        self._status_kw = kw
        self._status_error = error
        self._set_status(self.l(key, **kw), error)

    def _refresh_status(self):
        if self._status_key is not None:
            self._set_status(
                self.l(self._status_key, **self._status_kw),
                error=self._status_error)

    # ------------------------------------------------------------ actions
    def on_open(self):
        from tkinter import filedialog
        p = filedialog.askopenfilename(
            title=self.l("dlg_open"),
            filetypes=[(self.l("ft_ptb"), "*.ptb"), ("*", "*.*")])
        if p:
            self.load_ptb(p)

    def load_ptb(self, path: str):
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            ptb = ptb_io.Ptb.loads(data)
            text = ptb_to_pt.to_pt(ptb)
        except Exception as exc:
            msg = "%s: %s" % (type(exc).__name__, exc)
            self._set_status_key("status_open_failed", error=True, e=msg)
            return
        self.current_path = path
        self.src_dir = os.path.dirname(os.path.abspath(path))
        self.ver = ptb.ver
        self.minor = ptb.minor
        self._last_data = data
        self._last_ptb = ptb
        self._preview_warnings = []
        self._set_editor(text)
        if self._try_start_preview(ptb):
            self._set_status_key(
                "status_loaded", name=os.path.basename(path), ver=ptb.ver,
                minor=ptb.minor, ne=len(ptb.effects), nb=len(data))
        self._update_title()

    def on_new(self):
        self.current_path = None
        self.src_dir = os.getcwd()
        self.ver = 0x0011
        self.minor = 0x0002
        self._last_data = None
        self._last_ptb = None
        self._preview_warnings = []
        self._set_editor(DEFAULT_PT)
        self._update_title()
        self._set_status_key("status_new")
        self._preview(quiet=True)

    def on_preview(self):
        self._preview(quiet=False)

    def _compile_editor(self):
        text = self.editor.get("1.0", "end-1c")
        warn = []
        ptb = pt_to_ptb.compile_text(text, version=self.ver,
                                     minor=self.minor, warn=warn)
        data = ptb.dumps()
        ptb = ptb_io.Ptb.loads(data)
        return ptb, data, warn

    def _error_message(self, exc: Exception) -> str:
        if exc.__class__.__name__ == "PtError":
            return str(exc)
        return "%s: %s" % (type(exc).__name__, exc)

    def _preview(self, quiet: bool = False) -> bool:
        try:
            ptb, data, warn = self._compile_editor()
        except Exception as exc:
            self._show_compile_error(exc)
            return False
        self._last_data = data
        self._last_ptb = ptb
        self._preview_warnings = list(warn)
        if not self._try_start_preview(ptb):
            return False
        if not quiet:
            self._set_status_key(
                "status_preview_ok", ne=len(ptb.effects), nb=len(data))
        return True

    def _show_compile_error(self, exc: Exception):
        msg = self._error_message(exc)
        self.sim = None
        self.ptb = None
        self._img = None
        self._preview_warnings = []
        self._draw_error_message(msg)
        self._set_status_key("status_compile_failed", error=True, e=msg)
        self.lbl_hint.configure(text="")

    def on_save(self):
        try:
            ptb, data, warn = self._compile_editor()
        except Exception as exc:
            self._show_compile_error(exc)
            return
        from tkinter import filedialog
        if self.current_path:
            initialdir = os.path.dirname(os.path.abspath(self.current_path))
            initialfile = os.path.basename(self.current_path)
        else:
            initialdir = self.src_dir or os.getcwd()
            initialfile = "new_effect.ptb"
        p = filedialog.asksaveasfilename(
            title=self.l("dlg_save"), defaultextension=".ptb",
            initialdir=initialdir, initialfile=initialfile,
            filetypes=[(self.l("ft_ptb"), "*.ptb"), ("*", "*.*")])
        if not p:
            return
        try:
            with open(p, "wb") as fh:
                fh.write(data)
        except Exception as exc:
            msg = "%s: %s" % (type(exc).__name__, exc)
            self._set_status_key("status_save_failed", error=True, e=msg)
            return
        self.current_path = p
        self.src_dir = os.path.dirname(os.path.abspath(p))
        self._last_data = data
        self._last_ptb = ptb
        self._preview_warnings = list(warn)
        self._update_title()
        if self._try_start_preview(ptb):
            self._set_status_key(
                "status_saved", name=os.path.basename(p), nb=len(data))

    def _set_editor(self, text: str):
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", text)
        self.editor.edit_reset()
        self.editor.edit_modified(False)

    # ----------------------------------------------------------- preview
    def _try_start_preview(self, ptb) -> bool:
        try:
            self._start_preview(ptb)
            return True
        except Exception as exc:
            self._show_render_error(exc)
            return False

    def _show_render_error(self, exc: Exception):
        msg = "%s: %s" % (type(exc).__name__, exc)
        self._clear_preview()
        self._preview_warnings = []
        self.lbl_hint.configure(text="")
        self._draw_error_message(msg)
        self._set_status_key("status_render_failed", error=True, e=msg)

    def _draw_error_message(self, msg: str):
        self._canvas_error = msg
        self._draw_canvas_message(
            self.l("canvas_error_title") + "\n" + msg, error=True)

    def _start_preview(self, ptb):
        self.ptb = ptb
        self.sim = ptb_sim.Sim(ptb, seed=self.seed, host_mesh=None)
        extras = []
        if self.src_dir:
            extras.append(self.src_dir)
            extras.append(os.path.join(self.src_dir, "textures"))
        extras += [os.getcwd(), os.path.join(os.getcwd(), "textures"),
                   HERE, os.path.dirname(HERE)]
        self.sim.mesh_dirs = ptb_render._mesh_dirs_for(
            self.current_path, tuple(extras))
        self.sim.tex_dirs = ptb_render._tex_dirs_for(
            self.current_path, tuple(extras))
        self.sim.effect_scale = self.effect_scale
        self.live_tick = 0
        self.playing = True
        self._fit_pending = True
        self._auto_scale = 1
        self._canvas_message = None
        self._canvas_error = None
        self._hint_t = 0.0
        self.cam = ptb_render.Cam()
        self._fit_if_needed()
        if self.sim is not None and self.canvas.winfo_width() > 2:
            self._redraw()
            self._update_preview_hint()

    def _clear_preview(self):
        self.sim = None
        self.ptb = None
        self._img = None

    def _draw_canvas_message(self, text: str, error: bool = False):
        self._canvas_message = (text, error)
        c = self.canvas
        c.delete("all")
        self._img = None
        w, h = self._canvas_size()
        c.create_text(w // 2, h // 2, text=text,
                      fill="#ff6b6b" if error else "#8a8a95",
                      width=max(w - 40, 100), justify="center",
                      font=("Consolas", 11))

    def _canvas_size(self):
        w = int(self.canvas.winfo_width())
        h = int(self.canvas.winfo_height())
        if w <= 2:
            w = 640
        if h <= 2:
            h = 420
        return w, h

    def _fit_if_needed(self):
        if not self._fit_pending or self.sim is None:
            return
        if self.canvas.winfo_width() <= 2 or self.canvas.winfo_height() <= 2:
            return
        if self.sim.live == 0 and self.live_tick < 40:
            while self.live_tick < 40:
                self.sim.step()
                self.live_tick += 1
        self._fit_pending = False
        w, h = self._canvas_size()
        self.cam = ptb_render.fit_cam(
            self.sim, w, h, None, persp=False,
            yaw=getattr(self.cam, "yaw", None),
            pitch=getattr(self.cam, "pitch", None))

    def _blit_ppm(self, rgb, rw, rh):
        path = self._ppm_path
        if path is None:
            import tempfile
            fd, path = tempfile.mkstemp(suffix=".ppm",
                                        prefix="ptb_viewer_frame_")
            os.close(fd)
            self._ppm_path = path
        with open(path, "wb") as f:
            f.write(b"P6\n%d %d\n255\n" % (rw, rh))
            f.write(rgb if isinstance(rgb, (bytes, bytearray))
                    else bytes(rgb))
        return self.tk.PhotoImage(file=path)

    def _redraw(self):
        if self.sim is None:
            return
        c = self.canvas
        w, h = self._canvas_size()
        self.sim.render_frame = getattr(self.sim, "render_frame", 0) + 1
        live = self.sim.live
        base = 1 if live <= 1200 else (2 if live <= 4800 else 3)
        s = max(base, self._auto_scale)
        rw, rh = max(w // s, 2), max(h // s, 2)
        t0 = time.perf_counter()
        rgb = ptb_render.render_rgb(
            self.sim, self.cam, rw, rh, self.blend, wire=True)
        self._last_ms = (time.perf_counter() - t0) * 1000.0
        if self._last_ms > 45.0 and s < 4:
            self._auto_scale = s + 1
        elif self._last_ms < 20.0 and s > 1:
            self._auto_scale = s - 1
        self.render_scale = s
        img = self._blit_ppm(rgb, rw, rh)
        self._img = img.zoom(s) if s > 1 else img
        c.delete("all")
        c.create_image(0, 0, image=self._img, anchor="nw")

    def _update_preview_hint(self):
        if self.sim is None:
            return
        now = time.perf_counter()
        if now - self._hint_t < 0.1:
            return
        self._hint_t = now
        diag = ptb_render.format_diagnostics(self.sim)
        txt = self.l("hint_preview_live",
                     t=self.live_tick * ptb_sim.TICK,
                     tick=self.live_tick, live=self.sim.live, diag=diag)
        if self._preview_warnings:
            txt += "   " + self.l(
                "hint_preview_warn", n=len(self._preview_warnings),
                first=self._preview_warnings[0])
        self.lbl_hint.configure(text=txt)

    # ------------------------------------------------------------ 鼠标
    def on_press(self, ev):
        self._drag = (ev.x, ev.y, getattr(ev, "num", 1))

    def on_drag(self, ev):
        if not self._drag or self.sim is None:
            return
        x0, y0, btn = self._drag
        dx, dy = ev.x - x0, ev.y - y0
        if btn == 1:
            self.cam.yaw += dx * 0.01
            self.cam.pitch = max(-1.5, min(1.5, self.cam.pitch + dy * 0.01))
        else:
            h = self._canvas_size()[1]
            k = ptb_render._focus_scale(self.cam, h)
            self.cam.pan_x += dx / k
            self.cam.pan_y -= dy / k
        self._drag = (ev.x, ev.y, btn)

    def on_release(self, _ev):
        self._drag = None

    def on_wheel(self, ev):
        if self.sim is None:
            return
        f = 1.1 if ev.delta > 0 else 1 / 1.1
        if ptb_render._is_persp(self.cam):
            self.cam.dist = max(0.02, min(2000.0, self.cam.dist / f))
        else:
            self.cam.zoom = max(4.0, min(4000.0, self.cam.zoom * f))

    def on_configure(self, _ev=None):
        try:
            if self._fit_pending and self.sim is not None:
                self._fit_if_needed()
                self._redraw()
                self._update_preview_hint()
            elif self.sim is None and self._canvas_message:
                self._draw_canvas_message(self._canvas_message[0],
                                          error=self._canvas_message[1])
        except Exception as exc:
            self._show_render_error(exc)

    # ------------------------------------------------------------ 主循环
    def _loop(self):
        try:
            if not self._closing and self.sim is not None:
                if self.playing:
                    n = max(0, int(round(0.02 * ptb_sim.TICK_HZ
                                         * self.speed)))
                    for _ in range(n):
                        self.sim.step()
                        self.live_tick += 1
                self._fit_if_needed()
                self._redraw()
                self._update_preview_hint()
        except Exception as exc:
            self._show_render_error(exc)
        if not self._closing:
            self._loop_id = self.root.after(20, self._loop)

    def on_close(self):
        self._closing = True
        try:
            if self._loop_id is not None:
                self.root.after_cancel(self._loop_id)
        except Exception:
            pass
        self._clear_preview()
        if self._ppm_path:
            try:
                os.unlink(self._ppm_path)
            except OSError:
                pass
            self._ppm_path = None
        try:
            self.root.destroy()
        except Exception:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="PTB Viewer")
    ap.add_argument("ptb", nargs="?", help=".ptb file to open")
    ap.add_argument("--dump", choices=("json", "text"),
                    help="no GUI: print the same tree as JSON/text")
    ap.add_argument("--lang", choices=tuple(STRINGS), help="UI language")
    args = ap.parse_args(argv)

    if args.dump:
        if not args.ptb:
            ap.error("--dump needs a .ptb path")
        try:                     # GBK 控制台：宁可用 '?' 也不要崩（±/× 之类）
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass
        tree, _e, _s = load_file(args.ptb)
        l = L(args.lang)
        if args.dump == "json":
            # ASCII-escaped JSON keeps the dump valid under any console
            # encoding (Windows GBK included).
            json.dump(tree, sys.stdout, ensure_ascii=True, indent=1)
            sys.stdout.write("\n")
        else:
            print(dump_text(tree, l))
        return 0

    import tkinter as tk
    root = tk.Tk()
    PtbViewer(root, args.ptb, args.lang)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
