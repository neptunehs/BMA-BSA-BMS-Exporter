#!/usr/bin/env python3
"""Model swap tool (block UI) for King's Bounty: Crossworlds.

Three buttons, in order:

    [检测]  read the selected unit + extract every source file into a temp dir,
            then list everything that WOULD be produced.  No game files touched.
    [生成]  normalize / synthesize the animations in the temp dir and build the
            new atom text in memory.  Still nothing written to the game tree.
    [保存]  copy the prepared files and the atom(s) into
            ``sessions/<session>/mods/<mod>/``.

The UI is intentionally NOT a tree: each concern is a block (unit, models,
animations, scale/motion, events/fr, attachments, prefetch, output plan), which
is what newcomers asked for.

Run:  python gui_model_swap.py
"""

from __future__ import annotations

import collections
import configparser
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import gamefs                      # noqa: E402
import swap as swapmod             # noqa: E402
import unit as unitmod             # noqa: E402
from atomcore.document import AtomDocument   # noqa: E402

APP_TITLE = "KB 模型替换工具 (Model Swap)"
# No hardcoded install path: the game directory is empty on first
# run and persisted ONLY after the user picks one.
CONFIG_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "KB Model Swap", "config.ini")

MODES = ("保持", "选文件", "生成")
MODE_TO_CODE = {"保持": "keep", "选文件": "file", "生成": "generate"}
CODE_TO_MODE = {v: k for k, v in MODE_TO_CODE.items()}

CARD_BG = "#f4f6f8"
CARD_HEAD = "#dfe7ee"


def _load_game_dir():
    """Last directory the user picked, or '' on a fresh install."""
    try:
        cp = configparser.ConfigParser()
        cp.read(CONFIG_PATH, encoding="utf-8")
        path = cp.get("paths", "game", fallback="").strip()
        return path if path and os.path.isdir(path) else ""
    except Exception:                                      # noqa: BLE001
        return ""


def _save_game_dir(path):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        cp = configparser.ConfigParser()
        cp.read(CONFIG_PATH, encoding="utf-8")
        if not cp.has_section("paths"):
            cp.add_section("paths")
        cp.set("paths", "game", path.strip())
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            cp.write(fh, space_around_delimiters=False)
    except Exception:                                      # noqa: BLE001
        pass                                               # persistence is optional



class Card(tk.Frame):
    """A titled block (the '分块' unit of the UI)."""

    def __init__(self, parent, title, subtitle=""):
        super().__init__(parent, bg=CARD_BG, bd=1, relief="solid",
                         highlightthickness=0)
        head = tk.Frame(self, bg=CARD_HEAD)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=CARD_HEAD, fg="#203040",
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left", padx=8, pady=5)
        if subtitle:
            tk.Label(head, text=subtitle, bg=CARD_HEAD, fg="#5a6b7c",
                     font=("Microsoft YaHei UI", 8)).pack(side="left", padx=4)
        self.body = tk.Frame(self, bg=CARD_BG)
        self.body.pack(fill="both", expand=True, padx=8, pady=6)


class ModelSwapApp:
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("1280x860")
        root.minsize(1060, 700)

        self.env = None
        self.session = None
        self.units = []           # [(FileEntry, facts)]
        self.army_atoms = []      # [(FileEntry, facts)]
        self.unit_map = {}
        self.job = None
        self.row_widgets = []
        self._row_sync = {}
        self.attachment_vars = {}
        self._jobs = queue.Queue()
        self._busy = False
        self._scan_cache = {}
        self._scan_env = {}       # cache_key -> GameEnv used for that scan

        self.game_var = tk.StringVar(value=_load_game_dir())
        self.session_var = tk.StringVar()
        self.mod_var = tk.StringVar(value="model_swap")
        self.mod_hint_var = tk.StringVar(value="")
        self.filter_var = tk.StringVar()
        self.class_vars = {}          # class -> BooleanVar (pawn off by default)
        self._class_traced = set()    # classes whose var already has a trace
        self.spawn_var = tk.StringVar(value="")
        self.normalize_var = tk.BooleanVar(value=False)
        self.events_var = tk.StringVar(value="keep")
        self.fr_var = tk.StringVar(value="keep")
        self.clear_att_var = tk.BooleanVar(value=False)
        self.prefetch_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="就绪")

        self._build_top()
        self._build_body()
        self._build_log()
        self._reload_sessions()
        self.root.after(80, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ top
    def _build_top(self):
        bar = tk.Frame(self.root, bg="#e8edf2")
        bar.pack(fill="x")
        tk.Label(bar, text="游戏目录", bg="#e8edf2").pack(side="left", padx=(8, 2), pady=6)
        tk.Entry(bar, textvariable=self.game_var, width=46).pack(side="left")
        tk.Button(bar, text="浏览", command=self._pick_game).pack(side="left", padx=4)
        tk.Label(bar, text="剧本/会话", bg="#e8edf2").pack(side="left", padx=(12, 2))
        self.session_box = ttk.Combobox(bar, textvariable=self.session_var,
                                        state="readonly", width=24)
        self.session_box.pack(side="left")
        self.session_box.bind("<<ComboboxSelected>>", self._on_session)
        # NOT the session name: this is the output mod FOLDER under
        # sessions/<session>/mods/.  The grey hint shows the full
        # target so the two fields cannot be confused.
        tk.Label(bar, text="装入文件夹", bg="#e8edf2").pack(side="left", padx=(12, 2))
        tk.Entry(bar, textvariable=self.mod_var, width=18).pack(side="left")
        tk.Label(bar, textvariable=self.mod_hint_var, bg="#e8edf2",
                 fg="#5a6b7c").pack(side="left", padx=(6, 0))
        self.scan_btn = tk.Button(bar, text="扫描兵种", command=self._scan_units)
        self.scan_btn.pack(side="left", padx=10)
        self.mod_var.trace_add("write", self._sync_mod_hint)
        self.session_var.trace_add("write", self._sync_mod_hint)
        self._sync_mod_hint()

    def _sync_mod_hint(self, *_a):
        """``→ sessions\\<session>\\mods\\<folder>``."""
        name = self.mod_var.get().strip() or "(未填)"
        session = self.session_var.get().strip() or "(未选会话)"
        self.mod_hint_var.set("→ sessions\\%s\\mods\\%s" % (session, name))

    def _pick_game(self):
        d = filedialog.askdirectory(initialdir=self.game_var.get() or None)
        if d:
            self.game_var.set(d)
            _save_game_dir(d)
            self._reload_sessions()

    def _reload_sessions(self):
        game = self.game_var.get().strip()
        if not game or not os.path.isdir(game):
            self.session_box["values"] = []
            self.session_var.set("")
            self.units, self.army_atoms = [], []
            self._scan_cache, self._scan_env = {}, {}
            self._fill_unit_tree()
            self._set_status("先在顶栏点「浏览」选游戏目录")
            return
        try:
            self.env = gamefs.GameEnv(game)
            sessions = self.env.sessions()
        except Exception as ex:                            # noqa: BLE001
            self._log("读取游戏目录失败: %s" % ex)
            return
        names = [s.name for s in sessions]
        self.session_box["values"] = names
        preferred = "red_sands" if "red_sands" in names else (names[0] if names else "")
        self.session_var.set(preferred)
        self._scan_cache = {}
        self._scan_env = {}
        self._names_cache = {}
        self.units = []
        self.army_atoms = []
        self._fill_unit_tree()
        self._clear_blocks()
        if self.job is not None:
            self.job.cleanup()          # temp dir + kernel globals
        self.job = None
        self._log("游戏目录: %s（%d 个会话）" % (self.game_var.get(), len(names)))
        if names:
            # a newcomer should not have to guess that the list needs a click
            self.root.after(150, self._scan_units)

    def _on_session(self, _evt=None):
        if self._busy:
            # a worker is reading the current env: switching now would delete its
            # temp dir mid-run (spec §3)
            self._log("正在工作，等完成后再切换会话")
            return
        self.units = []
        self.army_atoms = []
        self._fill_unit_tree()
        self._clear_blocks()
        if self.job is not None:
            self.job.cleanup()
        self.job = None
        self._sync_buttons()
        self._set_status("已切换会话: %s" % self.session_var.get())

    # ----------------------------------------------------------------- body
    def _build_body(self):
        paned = tk.PanedWindow(self.root, orient="horizontal", sashwidth=6,
                               bg="#c8d0d8")
        paned.pack(fill="both", expand=True)

        left = tk.Frame(paned, bg="#ffffff")
        paned.add(left, minsize=300, width=360)
        tk.Label(left, text="兵种列表（有 arena_params 的战斗单位）",
                 bg="#ffffff", anchor="w").pack(fill="x", padx=6, pady=(6, 2))
        f = tk.Frame(left, bg="#ffffff")
        f.pack(fill="x", padx=6)
        tk.Label(f, text="筛选", bg="#ffffff").pack(side="left")
        tk.Entry(f, textvariable=self.filter_var).pack(side="left", fill="x",
                                                      expand=True, padx=4)
        self.filter_var.trace_add("write", lambda *_: self._fill_unit_tree())
        # class checkboxes: pawn is MANY units and usually not what
        # a newcomer wants to swap, so it starts unchecked
        self.class_frame = tk.Frame(left, bg="#ffffff")
        self.class_frame.pack(fill="x", padx=6)

        cols = ("name", "class", "model", "origin")
        self.unit_tree = ttk.Treeview(left, columns=cols, show="headings",
                                      selectmode="browse")
        for c, t, w in (("name", "atom", 150), ("class", "class", 80),
                        ("model", "model", 170), ("origin", "来源", 90)):
            self.unit_tree.heading(c, text=t)
            self.unit_tree.column(c, width=w, anchor="w")
        self.unit_tree.pack(fill="both", expand=True, padx=6, pady=4)
        self.unit_tree.bind("<<TreeviewSelect>>", self._on_unit_selected)

        right = tk.Frame(paned, bg="#ffffff")
        paned.add(right, minsize=640)
        self.canvas = tk.Canvas(right, bg="#ffffff", highlightthickness=0)
        vbar = ttk.Scrollbar(right, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg="#ffffff")
        self._inner_id = self.canvas.create_window((0, 0), window=self.inner,
                                                   anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _on_inner_configure(self, _evt=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, evt):
        self.canvas.itemconfigure(self._inner_id, width=evt.width)

    def _on_wheel(self, evt):
        # bind_all sees the wheel AFTER the widget's own handler, so only act
        # when the pointer is really over the card pane -- otherwise scrolling
        # the unit list or the log would also scroll the right pane.
        try:
            w = self.root.winfo_containing(evt.x_root, evt.y_root)
        except (KeyError, tk.TclError):
            return
        while w is not None:
            if w is self.canvas:
                try:
                    self.canvas.yview_scroll(int(-evt.delta / 120), "units")
                except tk.TclError:
                    pass
                return
            w = getattr(w, "master", None)

    def _build_log(self):
        wrap = tk.Frame(self.root, bg="#ffffff")
        wrap.pack(fill="x")
        tk.Label(wrap, textvariable=self.status_var, bg="#eef2f6",
                 anchor="w").pack(fill="x")
        self.log_text = tk.Text(self.root, height=9, wrap="word",
                                font=("Consolas", 9))
        self.log_text.pack(fill="x")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------ log
    def _log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_status(self, text):
        self.status_var.set(text)

    # ----------------------------------------------------------------- units
    def _fill_unit_tree(self):
        if not hasattr(self, "unit_tree"):
            return
        keep = getattr(self, "_active_unit_iid", None)
        keep_name = None
        if keep and getattr(self, "unit_map", None) and keep in self.unit_map:
            keep_name = self.unit_map[keep][0].name
        self.unit_tree.delete(*self.unit_tree.get_children())
        self.unit_map = {}
        needle = self.filter_var.get().strip().lower()
        hidden = collections.Counter()
        for entry, facts in self.units:
            name = entry.name
            cls = (facts.get("class") or "").strip() or "(无 class)"
            var = self.class_vars.get(cls)
            if var is not None and not var.get():
                hidden[cls] += 1
                continue
            if needle and needle not in name.lower() and needle not in (facts.get("model") or "").lower():
                continue
            iid = self.unit_tree.insert("", "end", values=(
                name, facts.get("class", ""), facts.get("model", ""),
                _origin_label(entry.origin)))
            self.unit_map[iid] = (entry, facts)
            if keep_name and name == keep_name:
                self.unit_tree.selection_set(iid)     # filter must not drop it
                self._active_unit_iid = iid
        note = "" if self.units else "  — 先点「扫描兵种」"
        if hidden:
            note += "  — class 隐藏: " + ", ".join(
                "%s %d" % (k, v) for k, v in sorted(hidden.items()))
        self._set_status("兵种: %d 个（列表 %d 行）%s"
                         % (len(self.units), len(self.unit_map), note))

    def _build_class_filter(self):
        """Rebuild the class checkbox row from the current scan."""
        frame = getattr(self, "class_frame", None)
        if frame is None:
            return
        for w in frame.winfo_children():
            w.destroy()
        counts = collections.Counter(
            (facts.get("class") or "").strip() or "(无 class)"
            for _entry, facts in self.units)
        if not counts:
            return
        tk.Label(frame, text="class", bg="#ffffff").pack(side="left")
        for cls in sorted(counts):
            if cls not in self.class_vars:
                self.class_vars[cls] = tk.BooleanVar(value=cls.lower() != "pawn")
            var = self.class_vars[cls]
            if cls not in self._class_traced:
                var.trace_add("write", lambda *_: self._fill_unit_tree())
                self._class_traced.add(cls)
            tk.Checkbutton(frame, text="%s(%d)" % (cls, counts[cls]),
                           variable=var, bg="#ffffff", anchor="w").pack(side="left")
        tk.Button(frame, text="全部", command=self._show_all_classes).pack(side="left")

    def _show_all_classes(self):
        for var in self.class_vars.values():
            var.set(True)
        self._fill_unit_tree()

    def _scan_units(self):
        if self._busy:
            return
        game = self.game_var.get().strip()
        if not game or not os.path.isdir(game):
            messagebox.showinfo(APP_TITLE, "先点「浏览」选择游戏目录")
            return
        session = self.session_var.get()
        if not session:
            messagebox.showinfo(APP_TITLE, "先选择一个会话")
            return
        _save_game_dir(game)                 # also persists a hand-typed path
        cache_key = (game, session)
        if cache_key in self._scan_cache:
            self.units, self.army_atoms = self._scan_cache[cache_key]
            self._build_class_filter()
            self._fill_unit_tree()
            self._log("使用缓存: %d 个兵种" % len(self.units))
            return

        self._busy = True
        self.scan_btn.configure(state="disabled")
        self._sync_buttons()
        self._set_status("扫描中…")
        game, sess = self.game_var.get(), session

        def work():
            try:
                env = gamefs.GameEnv(game, sess)
                env.index()
                units, armies = [], []
                entries = env.atoms()
                for i, entry in enumerate(entries):
                    try:
                        raw = env.read_entry(entry)
                        text, _kind = AtomDocument.decode(raw)
                    except Exception:                      # noqa: BLE001
                        continue
                    facts = unitmod.probe(text)
                    if not facts:
                        continue
                    if (facts.get("class") or "").lower() == "army":
                        armies.append((entry, facts))
                    elif facts.get("has_arena"):
                        # 需求 4 / 规范 §3：army atom 不进兵种列表（哪怕它同时带
                        # arena_params），否则界面会把大地图侧内容暴露出来
                        units.append((entry, facts))
                units.sort(key=lambda t: t[0].name.lower())
                armies.sort(key=lambda t: t[0].name.lower())
                self._jobs.put(("scan_done", (cache_key, units, armies, env)))
            except Exception as ex:                        # noqa: BLE001
                self._jobs.put(("scan_error", str(ex)))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- selection
    def _on_unit_selected(self, _evt=None):
        sel = self.unit_tree.selection()
        if not sel:
            return
        if self._busy:
            # the running worker owns self.job; cleanup() would delete its temp
            # dir from under it, and the panel would show the wrong atom
            self._set_status("正在工作，完成后再切换兵种")
            self._restore_unit_selection()
            return
        picked = self.unit_map.get(sel[0])
        if picked is None:
            return
        entry, facts = picked
        if self.job is not None and self.job.unit.entry is entry:
            # re-selecting the unit that is already open (filter rebuilds the
            # tree and re-selects it) must not reload and rebuild everything
            self._active_unit_iid = sel[0]
            return
        self._set_status("读取 %s …" % entry.name)
        try:
            env = self._env_for(self.session_var.get())
            text = AtomDocument.decode(env.read_entry(entry))[0]
            u = unitmod.Unit(entry, text, env)
            army_entry, reason = unitmod.find_army(env, u, self.army_atoms)
            army = None
            if army_entry is not None:
                atext = AtomDocument.decode(env.read_entry(army_entry))[0]
                army = unitmod.Unit(army_entry, atext, env)
            mod_root = os.path.join(env.session.dir, "mods",
                                    self.mod_var.get().strip() or "model_swap")
            if self.job is not None:
                self.job.cleanup()
            self.job = swapmod.SwapJob(env, u, army, mod_root)
            self.job.say("army atom: %s (%s)" % (
                army_entry.name if army_entry else "无", reason))
            self._log("选中 %s；army atom: %s" % (entry.name,
                                                  army_entry.name if army_entry else "无"))
            self._build_blocks()
            self._sync_buttons()
            self._active_unit_iid = sel[0]
            self._set_status("已选中 %s" % entry.name)
        except Exception as ex:                            # noqa: BLE001
            messagebox.showerror(APP_TITLE, "读取失败: %s" % ex)

    def _restore_unit_selection(self):
        """Put the tree selection back on the unit the panel actually shows."""
        iid = getattr(self, "_active_unit_iid", None)
        if not iid:
            return
        try:
            if self.unit_tree.exists(iid):
                self.unit_tree.selection_set(iid)
        except tk.TclError:
            pass

    def _env_for(self, session):
        """The indexed GameEnv from the last scan of this session (or a new one)."""
        key = (self.game_var.get(), session)
        env = self._scan_env.get(key)
        if env is not None:
            return env
        env = gamefs.GameEnv(self.game_var.get(), session)
        env.index()
        self._scan_env[key] = env
        return env

    # ----------------------------------------------------------------- cards
    def _clear_blocks(self):
        for w in self.inner.winfo_children():
            w.destroy()
        self.row_widgets = []
        self.attachment_vars = {}
        self.anim_container = None
        self._row_sync = {}
        self._logged = 0
        self._warned = set()
        self._errored = set()
        self._gen_sig = None
        self._edit_seq = 0
        self.plan = None

    def _build_blocks(self):
        self._clear_blocks()
        job = self.job
        u = job.unit

        # 1) identity
        c = Card(self.inner, "① 单位", "atom 与来源（army atom 只随动，不在这里改）")
        c.pack(fill="x", padx=8, pady=6)
        self._kv(c.body, "战斗 atom", u.entry.name)
        self._kv(c.body, "来源", "%s  %s" % (_origin_label(u.entry.origin),
                                             u.entry.describe()))
        self._kv(c.body, "class", u.facts.get("class", ""))
        if job.army is not None:
            self._kv(c.body, "army atom", "%s  (%s)" % (
                job.army.entry.name, _origin_label(job.army.entry.origin)))
        else:
            self._kv(c.body, "army atom", "无（大地图侧不改动）")

        # 2) models
        c = Card(self.inner, "② 模型 models",
                 "0/1 槽；「生成」= 保留原模型，只登记其余改动")
        c.pack(fill="x", padx=8, pady=6)
        self._model_rows(c.body)

        # 3) animations
        c = Card(self.inner, "③ 动画 animations",
                 "选新文件 / 生成（由 normalize 合成）/ 增删槽")
        c.pack(fill="x", padx=8, pady=6)
        self._anim_rows(c.body)
        tk.Button(c.body, text="+ 新增动画槽", command=self._add_anim_row).pack(
            anchor="w", pady=4)

        # 4) scale & motion
        c = Card(self.inner, "④ 缩放与运动", "spawnscale 与 normalize")
        c.pack(fill="x", padx=8, pady=6)
        row = tk.Frame(c.body, bg=CARD_BG)
        row.pack(fill="x", pady=2)
        tk.Label(row, text="spawnscale", bg=CARD_BG, width=12, anchor="w").pack(side="left")
        self.spawn_var.set(job.spawnscale or "")
        tk.Entry(row, textvariable=self.spawn_var, width=10).pack(side="left")
        tk.Label(row, text="（留空=不改；normalize 的步幅 = 1.8/spawnscale）",
                 bg=CARD_BG, fg="#607080").pack(side="left", padx=6)
        tk.Checkbutton(c.body, text="normalize（勾选后才会真正「生成」标记的槽，"
                                    "并归一化其余移动动画）",
                       variable=self.normalize_var, bg=CARD_BG, anchor="w").pack(fill="x")

        # 5) events + fr
        c = Card(self.inner, "⑤ 事件帧与 fr", "都是可选项")
        c.pack(fill="x", padx=8, pady=6)
        f = tk.Frame(c.body, bg=CARD_BG)
        f.pack(fill="x", pady=2)
        tk.Label(f, text="事件帧", bg=CARD_BG, width=12, anchor="w").pack(side="left")
        tk.Radiobutton(f, text="保留原样", value="keep", variable=self.events_var,
                       bg=CARD_BG).pack(side="left")
        tk.Radiobutton(f, text="由 normalize 生成/修正", value="generate",
                       variable=self.events_var, bg=CARD_BG).pack(side="left", padx=8)
        f = tk.Frame(c.body, bg=CARD_BG)
        f.pack(fill="x", pady=2)
        tk.Label(f, text="fr", bg=CARD_BG, width=12, anchor="w").pack(side="left")
        tk.Radiobutton(f, text="保留原值", value="keep", variable=self.fr_var,
                       bg=CARD_BG).pack(side="left")
        tk.Radiobutton(f, text="按新旧 BSA 帧数反推（保持播放时长）", value="fit",
                       variable=self.fr_var, bg=CARD_BG).pack(side="left", padx=8)

        # 6) attachments
        c = Card(self.inner, "⑥ 挂接 attachments", "sound 永远保留")
        c.pack(fill="x", padx=8, pady=6)
        tk.Checkbutton(c.body, text="一键清除挂接（保留 sound）",
                       variable=self.clear_att_var, bg=CARD_BG,
                       anchor="w").pack(fill="x")
        self._attachment_rows(c.body)

        # 7) prefetch
        c = Card(self.inner, "⑦ prefetch", "自动按新的模型/动画重写")
        c.pack(fill="x", padx=8, pady=6)
        tk.Checkbutton(c.body, text="自动修改 prefetch（保留原有的非 bma/bsa 条目）",
                       variable=self.prefetch_var, bg=CARD_BG, anchor="w").pack(fill="x")

        # 8) output
        c = Card(self.inner, "⑧ 检测 / 生成 / 保存",
                 "检测与生成只在临时目录工作；保存才写 mod 文件夹")
        c.pack(fill="x", padx=8, pady=6)
        bar = tk.Frame(c.body, bg=CARD_BG)
        bar.pack(fill="x")
        self.detect_btn = tk.Button(bar, text="检测", width=10, command=self._detect)
        self.detect_btn.pack(side="left")
        self.gen_btn = tk.Button(bar, text="生成", width=10, command=self._generate,
                                 state="disabled")
        self.gen_btn.pack(side="left", padx=6)
        self.save_btn = tk.Button(bar, text="保存到 mod", width=14,
                                  command=self._save, state="disabled")
        self.save_btn.pack(side="left")
        tk.Button(bar, text="兵种实力/技能…", command=self._open_arena).pack(
            side="left", padx=12)
        tk.Label(bar, text="mod: " + job.mod_root, bg=CARD_BG, fg="#607080").pack(
            side="left", padx=6)

        self.plan = ttk.Treeview(c.body, columns=("kind", "label", "action", "dest", "status"),
                                 show="headings", height=8)
        for col, text, w in (("kind", "类型", 70), ("label", "项目", 180),
                             ("action", "动作", 80), ("dest", "目标", 520),
                             ("status", "状态", 80)):
            self.plan.heading(col, text=text)
            self.plan.column(col, width=w, anchor="w")
        self.plan.pack(fill="x", pady=(6, 0))

    def _kv(self, parent, key, value):
        row = tk.Frame(parent, bg=CARD_BG)
        row.pack(fill="x", pady=1)
        tk.Label(row, text=key, bg=CARD_BG, width=12, anchor="w").pack(side="left")
        tk.Label(row, text=value, bg=CARD_BG, anchor="w", fg="#304050").pack(
            side="left", fill="x", expand=True)

    # ------------------------------------------------------------- model rows
    def _model_rows(self, parent):
        job = self.job
        for row_obj in job.model_rows():
            self._edit_row(parent, row_obj, kind="model")

    def _anim_rows(self, parent):
        job = self.job
        self.anim_container = tk.Frame(parent, bg=CARD_BG)
        self.anim_container.pack(fill="x")
        for row_obj in job.anim_rows():
            self._edit_row(self.anim_container, row_obj, kind="anim")

    def _edit_row(self, parent, row_obj, kind, new=False):
        frame = tk.Frame(parent, bg=CARD_BG)
        frame.pack(fill="x", pady=1)
        role_var = tk.StringVar(value=row_obj.key)
        if kind == "anim":
            # only a slot the user just added may be named; renaming an existing
            # role silently does nothing in 「保持」 mode, so it is read-only
            # (user ruling 2026-11-15)
            tk.Entry(frame, textvariable=role_var, width=14,
                     state="normal" if new else "readonly").pack(side="left")
        else:
            tk.Label(frame, text=row_obj.label, bg=CARD_BG, width=15,
                     anchor="w").pack(side="left")

        cur = tk.Label(frame, text=_short(row_obj.current, 38), bg=CARD_BG,
                       anchor="w", width=32, fg="#506070")
        cur.pack(side="left")

        mode_var = tk.StringVar(value=CODE_TO_MODE[row_obj.mode])
        file_var = tk.StringVar(value=row_obj.new_file)

        combo = ttk.Combobox(frame, textvariable=file_var, width=28)
        combo["values"] = self._names_for(kind)
        combo.pack(side="left", padx=4)
        browse = tk.Button(frame, text="…", width=2,
                           command=lambda: self._browse(file_var, kind, row_obj))
        browse.pack(side="left")

        mode_box = ttk.Combobox(frame, textvariable=mode_var, values=MODES,
                                state="readonly", width=8)
        mode_box.pack(side="left", padx=4)

        # frame window inside the clip: ``START:END`` (empty = the whole clip).
        # Only animation slots have one.
        r_var = None
        r_state = None
        if kind == "anim":
            tk.Label(frame, text="r:", bg=CARD_BG).pack(side="left")
            orig_r = swapmod.r_range(row_obj.current)
            r_state = {"orig": orig_r, "cleared": False}
            r_var = tk.StringVar(value=orig_r)
            tk.Entry(frame, textvariable=r_var, width=10).pack(side="left")

        def sync_mode(*_a):
            m = MODE_TO_CODE.get(mode_var.get(), "keep")
            st = "normal" if m == "file" else "disabled"
            combo.configure(state=st)
            browse.configure(state=st)
            if r_var is None:
                return
            if m != "keep" and r_var.get() == r_state["orig"]:
                # the window belonged to the OLD clip; a swapped/generated clip
                # must not inherit it.  Clearing it is only visual --
                # flipping back to 保持 restores the original value below.
                r_var.set("")
                r_state["cleared"] = True
            elif m == "keep" and r_state["cleared"] and not r_var.get().strip():
                r_var.set(r_state["orig"])
                r_state["cleared"] = False
        mode_box.bind("<<ComboboxSelected>>", sync_mode)
        sync_mode()
        # a file picked with `…` must actually take effect: _browse() flips this
        # row to 选文件 through the same sync path
        self._row_sync[id(row_obj)] = (mode_var, sync_mode)

        if kind == "anim":
            rm = tk.Button(frame, text="删除", width=5,
                           command=lambda: self._toggle_removed(entry_ref, frame))
            rm.pack(side="left", padx=2)
            entry_ref = {"row": row_obj, "button": rm, "frame": frame}
        else:
            entry_ref = None

        self.row_widgets.append((row_obj, mode_var, file_var, role_var, entry_ref,
                                 r_var))

    def _toggle_removed(self, ref, frame):
        if ref is None:
            return
        r = ref["row"]
        r.removed = not r.removed
        ref["button"].configure(text="恢复" if r.removed else "删除")
        frame.configure(bg="#f0d0d0" if r.removed else CARD_BG)

    def _add_anim_row(self):
        row_obj = swapmod.Row("anim", "", "", "scalar")
        row_obj.mode = "file"
        self.job.rows.append(row_obj)
        self._edit_row(self.anim_container, row_obj, kind="anim", new=True)

    def _names_for(self, kind):
        """Cached pick list (5982 BSAs / 1811 BMAs -- rebuilt once per env)."""
        ext = ".bma" if kind == "model" else ".bsa"
        key = (id(self.job.env if self.job else None), ext)
        cache = getattr(self, "_names_cache", None)
        if cache is None:
            cache = self._names_cache = {}
        if key not in cache:
            cache[key] = self.job.env.names_with_ext(ext)
        return cache[key]

    def _browse(self, var, kind, row_obj=None):
        ext = ".bma" if kind == "model" else ".bsa"
        path = filedialog.askopenfilename(
            title="选择 %s 文件" % ext,
            filetypes=[("%s files" % ext, "*" + ext), ("All", "*.*")])
        if not path:
            return
        base = os.path.basename(path)
        var.set(base)
        # remember the real path: the picked file is what gets shipped, even when
        # the game ships a file with the same basename (spec §2)
        if row_obj is not None:
            row_obj.new_path = path
            self._set_row_mode(row_obj, "file")
        if self.job is not None:
            if self.job.env.find(base) is None:
                self._log("外部文件（不在游戏里）: %s" % path)
            else:
                self._log("用你选的文件替换游戏里的同名 %s: %s" % (base, path))

    def _set_row_mode(self, row_obj, mode):
        """Switch one row's mode box and run its sync.

        The ``…`` button is disabled outside 选文件, so this is a safety net: it
        guarantees that a picked file can never sit in a row whose mode is still
        保持 (that combination would produce no change at all, silently).
        """
        entry = self._row_sync.get(id(row_obj))
        if entry is None:
            return
        mode_var, sync = entry
        mode_var.set(CODE_TO_MODE[mode])
        sync()

    # ------------------------------------------------------------ attachments
    def _attachment_rows(self, parent):
        att = self.job.unit.attachments() if self.job.unit.doc is not None else None
        if att is None:
            tk.Label(parent, text="（该 atom 没有 attachments 块）", bg=CARD_BG,
                     fg="#708090").pack(anchor="w")
            return
        entries = swapmod.attachment_entries(att)
        if not entries:
            tk.Label(parent, text="（只有 sound 挂接）", bg=CARD_BG,
                     fg="#708090").pack(anchor="w")
            return
        for ident, label, child in entries:
            row = tk.Frame(parent, bg=CARD_BG)
            row.pack(fill="x")
            var = tk.BooleanVar(value=False)
            self.attachment_vars[ident] = var
            tk.Checkbutton(row, text="删除  " + label, variable=var,
                           bg=CARD_BG, anchor="w").pack(side="left", fill="x",
                                                        expand=True)
            tk.Button(row, text="编辑…", width=6,
                      command=lambda i=ident, c=child: self._edit_attachment(i, c)).pack(
                side="left", padx=4)

    def _edit_attachment(self, ident, child):
        """Edit one attachment entry's own scalars (``file=``, ``trans=`` …)."""
        win = tk.Toplevel(self.root)
        win.title("挂接 %s — %s" % (ident, child.name))
        win.transient(self.root)
        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=10, pady=10)
        vars_ = []
        for i, s in enumerate(child.scalars):
            tk.Label(body, text=s.key, width=14, anchor="w").grid(
                row=i, column=0, sticky="w", pady=1)
            v = tk.StringVar(value=s.value)
            tk.Entry(body, textvariable=v, width=58).grid(
                row=i, column=1, sticky="we", pady=1)
            vars_.append((s, v))
        if child.blocks:
            tk.Label(body, text="（含 %d 个子块，未在此编辑）" % len(child.blocks),
                     fg="#708090").grid(row=len(vars_), column=0, columnspan=2,
                                        sticky="w", pady=(6, 0))
        body.columnconfigure(1, weight=1)

        def apply():
            changed = 0
            for s, v in vars_:
                new = v.get()
                if new != s.value:
                    s.value = new
                    s.commit()
                    changed += 1
            self._edit_seq = getattr(self, "_edit_seq", 0) + 1
            win.destroy()
            self._log("挂接 %s: 改了 %d 个值（重新「生成」后生效）" % (ident, changed))

        bar = tk.Frame(win)
        bar.pack(fill="x", pady=6)
        tk.Button(bar, text="应用", command=apply).pack(side="right", padx=6)
        tk.Button(bar, text="取消", command=win.destroy).pack(side="right")

    # ---------------------------------------------------------------- arena
    def _open_arena(self):
        if self.job is None:
            return
        job = self.job
        if job.unit.doc is None:
            job.unit.load()
        arena = job.unit.arena()
        if arena is None:
            messagebox.showinfo(APP_TITLE, "该 atom 没有 arena_params")
            return
        win = tk.Toplevel(self.root)
        win.title("兵种实力 / 技能 — %s" % job.unit.entry.name)
        win.geometry("560x620")
        win.transient(self.root)
        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=10, pady=10)
        vars_ = {}
        existing = {s.key: s for s in arena.scalars}
        keys = []
        for k in unitmod.Unit.ARENA_SCALARS:
            if k in existing and k not in keys:
                keys.append(k)
        for k in existing:
            if k not in keys:
                keys.append(k)
        canvas = tk.Canvas(body)
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        for i, k in enumerate(keys):
            tk.Label(inner, text=k, width=16, anchor="w").grid(row=i, column=0, sticky="w")
            v = tk.StringVar(value=existing[k].value if k in existing else "")
            vars_[k] = v
            tk.Entry(inner, textvariable=v, width=64).grid(row=i, column=1, sticky="we", pady=1)
        inner.columnconfigure(1, weight=1)

        def apply():
            for k, v in vars_.items():
                val = v.get()
                s = existing.get(k)
                if s is not None:
                    if val == "":
                        arena.remove_scalar(s)
                    else:
                        s.value = val
                        s.commit()
                elif val != "":
                    arena.add_scalar(k, val)
            win.destroy()
            self._edit_seq = getattr(self, "_edit_seq", 0) + 1
            self._log("已更新 arena_params（重新「生成」后生效）")

        bar = tk.Frame(win)
        bar.pack(fill="x", pady=6)
        tk.Button(bar, text="应用", command=apply).pack(side="right", padx=6)
        tk.Button(bar, text="取消", command=win.destroy).pack(side="right")

    # --------------------------------------------------------------- actions
    def _collect_rows(self):
        job = self.job
        by_id = {id(r): r for r in job.rows}
        for row_obj, mode_var, file_var, role_var, ref, r_var in self.row_widgets:
            r = by_id.get(id(row_obj), row_obj)
            if r.kind == "anim" and role_var.get().strip():
                r.key = role_var.get().strip()
            if r_var is not None:
                # an untouched field means "inherit whatever the atom has"; only a
                # value the user actually changed is an explicit window 
                txt = r_var.get().strip()
                r.frame_range = None if txt == swapmod.r_range(r.current) else txt
            m = MODE_TO_CODE.get(mode_var.get(), "keep")
            r.mode = m
            if m == "file":
                r.new_file = file_var.get().strip()
                p = getattr(r, "new_path", "")
                if p and os.path.basename(p.replace("\\", "/")).lower() != os.path.basename(
                        r.new_file.replace("\\", "/")).lower():
                    r.new_path = ""      # typed a different name -> no longer that file
            else:
                r.new_file = ""
                r.new_path = ""
        # a brand-new animation slot with no role name yet is ignored until it is
        # filled in (it stays in the widget list so it can still be filled)
        keep = []
        for row_obj, _m, _f, _role, _r, _rr in self.row_widgets:
            r = by_id.get(id(row_obj), row_obj)
            if r.kind == "anim" and not r.key:
                continue
            keep.append(r)
        for r in job.rows:
            if r not in keep and not (r.kind == "anim" and not r.key):
                keep.append(r)
        job.rows = keep
        job.spawnscale = self.spawn_var.get().strip() or None
        job.normalize = bool(self.normalize_var.get())
        job.events = self.events_var.get()
        job.fr_mode = self.fr_var.get()
        job.clear_attachments = bool(self.clear_att_var.get())
        job.update_prefetch = bool(self.prefetch_var.get())
        job.kept_attachment_removals = {k for k, v in self.attachment_vars.items()
                                        if v.get()}
        if self.mod_var.get().strip():
            job.mod_root = os.path.join(job.env.session.dir, "mods",
                                        self.mod_var.get().strip())

    def _sync_mod_root(self):
        """Follow the mod-name field, rebasing the already-planned targets."""
        job = self.job
        if job is None:
            return
        name = self.mod_var.get().strip()
        if not name:
            return
        new_root = os.path.join(job.env.session.dir, "mods", name)
        old = job.mod_root
        if os.path.normcase(os.path.abspath(new_root)) == os.path.normcase(os.path.abspath(old)):
            return
        for it in job.items:
            try:
                rel = os.path.relpath(it.dest, old)
            except ValueError:
                continue
            it.dest = os.path.normpath(os.path.join(new_root, rel))
        job.mod_root = new_root

    def _ui_signature(self):
        """Everything that changes the generated result, as plain values."""
        parts = []
        for row_obj, mode_var, file_var, role_var, ref, r_var in self.row_widgets:
            parts.append((row_obj.kind, row_obj.key, role_var.get().strip(),
                          mode_var.get(), file_var.get().strip(),
                          r_var.get().strip() if r_var is not None else None,
                          getattr(row_obj, "new_path", ""),
                          bool(getattr(row_obj, "removed", False))))
        parts.append(("spawnscale", self.spawn_var.get().strip()))
        parts.append(("normalize", bool(self.normalize_var.get())))
        parts.append(("events", self.events_var.get()))
        parts.append(("fr", self.fr_var.get()))
        parts.append(("clear_att", bool(self.clear_att_var.get())))
        parts.append(("prefetch", bool(self.prefetch_var.get())))
        parts.append(("att", tuple(sorted(k for k, v in self.attachment_vars.items()
                                          if v.get()))))
        parts.append(("edit_seq", getattr(self, "_edit_seq", 0)))
        return tuple(parts)

    def _start_worker(self, fn):
        if self._busy:
            return
        self._busy = True
        self._sync_buttons()
        self._set_status("工作中…")

        def work():
            try:
                fn()
                self._jobs.put(("done", None))
            except Exception as ex:                        # noqa: BLE001
                self._jobs.put(("error", str(ex)))

        threading.Thread(target=work, daemon=True).start()

    def _check_mod_name(self):
        """The mod name is one path segment (spec §8) -- never a path."""
        name = self.mod_var.get().strip() or "model_swap"
        if _valid_mod_name(name):
            return True
        messagebox.showerror(
            APP_TITLE,
            "mod 名字只能是一层文件夹名：\n不能含 \\ / : * ? \" < > |，不能是句点或双句点名称\n\n"
            "当前值: %s" % name)
        return False

    def _detect(self):
        if self.job is None:
            return
        if not self._check_mod_name():
            return
        self._collect_rows()
        self._gen_sig = None
        job = self.job

        def work():
            job.detect()
            self._jobs.put(("detect_done", None))

        self._start_worker(work)

    def _generate(self):
        if self.job is None:
            return
        if not self._check_mod_name():
            return
        self._collect_rows()
        job = self.job

        def work():
            job.generate()
            self._jobs.put(("generate_done", None))

        self._start_worker(work)

    def _save(self):
        if self.job is None:
            return
        if not self._check_mod_name():
            return
        if not getattr(self.job, "generated", False):
            messagebox.showinfo(APP_TITLE, "先点「生成」，再保存。")
            return
        if getattr(self, "_gen_sig", None) != self._ui_signature():
            messagebox.showinfo(APP_TITLE,
                                "界面上的设置改过了，但还没重新生成。\n"
                                "请先点「生成」，再保存。")
            return
        self._sync_mod_root()
        if messagebox.askyesno(APP_TITLE,
                               "把结果写入 mod 目录？\n%s\n\n"
                               "原始 kfs / loose 文件不会被覆盖。" % self.job.mod_root):

            def ask(path):
                return messagebox.askyesno(
                    APP_TITLE, "mod 中已存在同名文件，覆盖？\n%s" % path)

            ok = self.job.save(ask)
            self._fill_plan()
            written = [it for it in self.job.items if it.status == "ok"]
            skipped = [it for it in self.job.items if it.status == "skipped"]
            failed = [it for it in self.job.items if it.status == "failed"]
            if ok:
                msg = ["已写入 %d 个文件到:\n%s" % (len(written), self.job.mod_root)]
                if skipped:
                    msg.append("\n跳过 %d 个（同名未覆盖）" % len(skipped))
                if failed:
                    msg.append("\n失败 %d 个:" % len(failed))
                    msg.extend("  %s — %s" % (it.label, it.error) for it in failed[:8])
                self._log("保存完成: %d 写入 / %d 跳过 / %d 失败"
                          % (len(written), len(skipped), len(failed)))
                messagebox.showinfo(APP_TITLE, "".join(msg))
            else:
                messagebox.showerror(APP_TITLE, "保存被拒绝:\n" + "\n".join(self.job.errors))

    # ------------------------------------------------------------- queue pump
    def _pump(self):
        try:
            while True:
                kind, payload = self._jobs.get_nowait()
                try:
                    self._handle(kind, payload)
                except Exception as ex:                    # noqa: BLE001
                    # a broken handler must not kill the pump: without this the
                    # buttons stay disabled forever and the user sees nothing
                    self._log("内部错误（%s）: %s" % (kind, ex))
                    messagebox.showerror(APP_TITLE, "内部错误: %s" % ex)
                    self._busy = False
                    try:
                        self._sync_buttons()
                    except Exception:                      # noqa: BLE001
                        pass
        except queue.Empty:
            pass
        try:
            self.root.after(80, self._pump)
        except tk.TclError:
            pass                                       # window already destroyed

    def _handle(self, kind, payload):
        if kind == "scan_done":
            cache_key, units, armies, env = payload
            self._scan_cache[cache_key] = (units, armies)
            self._scan_env[cache_key] = env
            if cache_key == (self.game_var.get().strip(), self.session_var.get()):
                self.units, self.army_atoms = units, armies
                self._build_class_filter()
                self._fill_unit_tree()
                self._log("扫描完成: %d 个兵种, %d 个 army atom"
                          % (len(units), len(armies)))
            else:
                # the user switched session/game while this ran: the list
                # would show atoms the current env cannot read
                self._log("忽略过期扫描结果（%s）" % cache_key[1])
                self._set_status("已忽略过期扫描结果")
        elif kind == "scan_error":
            messagebox.showerror(APP_TITLE, "扫描失败: %s" % payload)
        elif kind == "detect_done":
            self._fill_plan()
            self._log("检测完成。")
        elif kind == "generate_done":
            self._gen_sig = self._ui_signature()
            self._fill_plan()
            # row-level notes (backfilled move, fr re-fit) are the only place
            # those decisions are explained to the user
            for row in (self.job.rows if self.job is not None else []):
                if getattr(row, "note", ""):
                    self._log("%s: %s" % (row.label, row.note))
        elif kind == "error":
            messagebox.showerror(APP_TITLE, payload)
        elif kind == "done":
            pass
        if kind in ("done", "error", "detect_done", "generate_done",
                    "scan_done", "scan_error"):
            self._busy = False
            self.scan_btn.configure(state="normal")
            self._sync_buttons()
            # scan_done's own status carries the unit count AND which classes
            # are hidden; a blanket "就绪" would erase it
            if kind != "scan_done":
                self._set_status("就绪")
        self._log_lines()

    def _sync_buttons(self):
        """Keep the three action buttons consistent with the job state."""
        job = self.job
        states = (
            ("detect_btn", job is not None),
            ("gen_btn", job is not None and bool(job.items)),
            ("save_btn", job is not None and getattr(job, "generated", False)),
        )
        for attr, ok in states:
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            try:
                if not btn.winfo_exists():
                    continue
                btn.configure(state="normal" if (ok and not self._busy) else "disabled")
            except tk.TclError:
                pass
        # switching session mid-run would delete the worker's temp dir
        box = getattr(self, "session_box", None)
        if box is not None:
            try:
                box.configure(state="disabled" if self._busy else "readonly")
            except tk.TclError:
                pass

    def _log_lines(self):
        job = self.job
        if job is None:
            return
        # only flush new lines
        seen = getattr(self, "_logged", 0)
        if seen > len(job.log):
            seen = 0
        for line in job.log[seen:]:
            self._log(line)
        self._logged = len(job.log)
        for w in job.warnings:
            if w not in getattr(self, "_warned", set()):
                self._log("警告: " + w)
                self.__dict__.setdefault("_warned", set()).add(w)
        for e in job.errors:
            if e not in getattr(self, "_errored", set()):
                self._log("错误: " + e)
                self.__dict__.setdefault("_errored", set()).add(e)

    def _fill_plan(self):
        if self.job is None or getattr(self, "plan", None) is None:
            return
        try:
            if not self.plan.winfo_exists():
                return
        except tk.TclError:
            return
        self.plan.delete(*self.plan.get_children())
        for it in self.job.items:
            status = it.status
            if it.note:
                status += " / " + it.note
            if it.error:
                status += " / " + it.error
            self.plan.insert("", "end", values=(
                it.kind, it.label, it.action, it.dest, status))
        self._sync_buttons()

    # ------------------------------------------------------------- lifecycle
    def _on_close(self):
        if self.job is not None:
            self.job.cleanup()
        # zip handles stay open for the process otherwise
        for env in getattr(self, "_scan_env", {}).values():
            try:
                env.close()
            except Exception:                              # noqa: BLE001
                pass
        self.root.destroy()


def _valid_mod_name(name):
    """True when ``name`` is one path segment (spec §8).

    A free-text mod name is joined onto ``sessions/<s>/mods/``; ``..`` or a
    separator would make the write root escape that folder, so the GUI refuses
    such names outright (the engine keeps the ability for the temp-root harness).
    """
    if not name or name in (".", ".."):
        return False
    if any(c in name for c in "\\/:*?\"<>|"):
        return False
    if any(ord(c) < 32 for c in name):
        return False
    return not (name.endswith(".") or name.endswith(" "))


def _origin_label(origin):
    return {
        "data-kfs": "data kfs",
        "data-loose": "data loose",
        "base-kfs": "base kfs",
        "base-loose": "base loose",
        "session-kfs": "session kfs",
        "session-loose": "session loose",
    }.get(origin, origin)


def _short(text, n):
    return text if len(text) <= n else text[: n - 1] + "…"


def main():
    root = tk.Tk()
    try:
        root.call("tk", "scaling", 1.15)
    except tk.TclError:
        pass
    ModelSwapApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
