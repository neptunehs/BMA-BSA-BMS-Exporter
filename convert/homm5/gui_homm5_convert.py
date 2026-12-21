#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HoMM5 → KB 全流程转换 GUI（选游戏目录 → 选输出目录 → 一键出包）。

流程：解包 data.pak(+a2p1-data.pak) → prune/restore → inventory → 模型 →
剪辑 → 贴图 → CMS → anim_boxes(v2.2) → 交付 → 校验 → manifest。
游戏目录只读；输出只写用户选择的目录；中间层写入工作目录。

输出结构（与 homm5/delivery/all 同构）::

    <输出目录>/models/*.bma|*.bms|collision_<stem>.cms
    <输出目录>/anim/*.bsa        (v2.2, 3 anim boxes)
    <输出目录>/texture/*.dds
    <输出目录>/manifest.json, convert_report.json

无人值守验证::

    python -B gui_homm5_convert.py --headless \
        --game "D:\\Heroes of Might and Magic V - Tribes of the East" \
        --out homm5/out/gui_run/delivery --work homm5/out/gui_run/work

小样: 追加 ``--filter Imp --limit 5``。转换由 ``lib/vendor/`` 中逐字节
vendored 的项目工具完成（见 sync_lib.py --check）。依赖：Python >= 3.10。
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(TOOL_DIR, "lib")
if not os.path.isdir(LIB_DIR):
    raise SystemExit("lib/ must sit next to %s (self-contained release layout)"
                     % os.path.basename(os.path.abspath(__file__)))
sys.path.insert(0, LIB_DIR)

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang  # noqa: E402
import h5_common as K                                            # noqa: E402
import h5_env                                                    # noqa: E402
import h5_pipeline as PIPE                                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(TOOL_DIR))
DEFAULT_OUT = os.path.join(REPO, "homm5", "out", "gui_run", "delivery")
DEFAULT_WORK = os.path.join(REPO, "homm5", "out", "gui_run", "work")
TICK_MS = 120


class Homm5ConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("900x680")
        root.minsize(780, 560)
        apply_font(root)
        root.title(L("title"))

        self.game = tk.StringVar()
        self.out = tk.StringVar(value=DEFAULT_OUT)
        self.work = tk.StringVar(value=DEFAULT_WORK)
        self.filter = tk.StringVar()
        self.limit = tk.IntVar(value=0)
        self.overwrite = tk.BooleanVar(value=False)
        self.keep_work = tk.BooleanVar(value=True)

        self._busy = False
        self._cancel = threading.Event()
        self._logs = queue.Queue()
        self._prog = {"idx": 0, "total": len(PIPE.STEPS),
                      "key": "prepare", "frac": 0.0, "msg": ""}
        self._result = None
        self._error = None
        self._status_key = "status_ready"

        self._build_ui()
        lang.on_change(lambda: self._apply_language())
        self._apply_language()
        self._tick()

    # ── UI ─────────────────────────────────────────────────────────────
    def _build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)
        row = 0

        lang_row = ttk.Frame(main)
        lang_row.grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Label(lang_row, text=L("lang_label")).pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        fields = (
            ("lbl_game", "game", "hint_game", self._pick_game),
            ("lbl_out", "out", "hint_out", self._pick_out),
            ("lbl_work", "work", "hint_work", self._pick_work),
        )
        for label_key, var_name, hint_key, picker in fields:
            row += 1
            lbl = ttk.Label(main, text=L(label_key))
            lbl.grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
            setattr(self, "lbl_" + var_name, lbl)
            ttk.Entry(main, textvariable=getattr(self, var_name)).grid(
                row=row, column=1, sticky="we", pady=2)
            btn = ttk.Button(main, text=L("btn_browse"), command=picker)
            btn.grid(row=row, column=2, padx=(6, 0), pady=2)
            setattr(self, "btn_" + var_name, btn)
            row += 1
            hint = ttk.Label(main, text=L(hint_key), foreground="gray")
            hint.grid(row=row, column=1, columnspan=2, sticky="w")
            setattr(self, "hint_" + var_name, hint)

        row += 1
        opt = ttk.Frame(main)
        opt.grid(row=row, column=0, columnspan=3, sticky="we", pady=(8, 0))
        self.lbl_filter = ttk.Label(opt, text=L("lbl_filter"))
        self.lbl_filter.pack(side="left")
        ttk.Entry(opt, textvariable=self.filter, width=22).pack(side="left", padx=(4, 12))
        self.lbl_limit = ttk.Label(opt, text=L("lbl_limit"))
        self.lbl_limit.pack(side="left")
        ttk.Spinbox(opt, from_=0, to=100000, width=7,
                    textvariable=self.limit).pack(side="left", padx=4)

        row += 1
        chk = ttk.Frame(main)
        chk.grid(row=row, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.chk_overwrite = ttk.Checkbutton(chk, text=L("chk_overwrite"),
                                             variable=self.overwrite)
        self.chk_overwrite.pack(side="left")
        self.chk_keep = ttk.Checkbutton(chk, text=L("chk_keep_work"),
                                        variable=self.keep_work)
        self.chk_keep.pack(side="left", padx=(16, 0))

        row += 1
        bar = ttk.Frame(main)
        bar.grid(row=row, column=0, columnspan=3, sticky="we", pady=(10, 0))
        self.lbl_progress = ttk.Label(bar, text=L("lbl_progress"))
        self.lbl_progress.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=100.0)
        self.progress.pack(side="left", fill="x", expand=True, padx=8)
        self.pct = ttk.Label(bar, text="0%", width=5)
        self.pct.pack(side="left")

        row += 1
        btns = ttk.Frame(main)
        btns.grid(row=row, column=0, columnspan=3, sticky="we", pady=(6, 0))
        self.btn_start = ttk.Button(btns, text=L("btn_start"), command=self._start)
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(btns, text=L("btn_cancel"),
                                     command=self._cancel_run, state="disabled")
        self.btn_cancel.pack(side="left", padx=(6, 0))
        self.btn_open = ttk.Button(btns, text=L("btn_open"),
                                   command=self._open_out, state="disabled")
        self.btn_open.pack(side="left", padx=(6, 0))
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(btns, textvariable=self.status_var,
                  foreground="blue").pack(side="left", padx=12)

        row += 1
        self.lbl_step = ttk.Label(main, text="", foreground="#444")
        self.lbl_step.grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))

        row += 1
        self.lbl_log = ttk.Label(main, text=L("lbl_log"))
        self.lbl_log.grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
        row += 1
        self.log = scrolledtext.ScrolledText(main, height=16, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(row, weight=1)

    def _apply_language(self):
        self.root.title(L("title"))
        for key, widget in (
            ("lbl_game", getattr(self, "lbl_game", None)),
            ("hint_game", getattr(self, "hint_game", None)),
            ("lbl_out", getattr(self, "lbl_out", None)),
            ("hint_out", getattr(self, "hint_out", None)),
            ("lbl_work", getattr(self, "lbl_work", None)),
            ("hint_work", getattr(self, "hint_work", None)),
            ("lbl_filter", getattr(self, "lbl_filter", None)),
            ("lbl_limit", getattr(self, "lbl_limit", None)),
            ("chk_overwrite", getattr(self, "chk_overwrite", None)),
            ("chk_keep_work", getattr(self, "chk_keep", None)),
            ("btn_browse", getattr(self, "btn_game", None)),
            ("btn_start", getattr(self, "btn_start", None)),
            ("btn_cancel", getattr(self, "btn_cancel", None)),
            ("btn_open", getattr(self, "btn_open", None)),
            ("lbl_progress", getattr(self, "lbl_progress", None)),
            ("lbl_log", getattr(self, "lbl_log", None)),
        ):
            if widget is not None:
                widget.configure(text=L(key))
        self._set_status(self._status_key)

    def _on_lang_selected(self, _event):
        code = LANGUAGES[self.lang_combo.current()]
        lang.current = code

    def _set_status(self, key):
        self._status_key = key
        self.status_var.set(L(key))

    def _pick(self, var, is_dir=True):
        path = filedialog.askdirectory() if is_dir else filedialog.askopenfilename()
        if path:
            var.set(path)

    def _pick_game(self):
        self._pick(self.game)

    def _pick_out(self):
        self._pick(self.out)

    def _pick_work(self):
        self._pick(self.work)

    def _open_out(self):
        out = self.out.get()
        if out and os.path.isdir(out) and os.name == "nt":
            os.startfile(out)

    def _log(self, text):
        self._logs.put(str(text))

    def _tick(self):
        while True:
            try:
                text = self._logs.get_nowait()
            except queue.Empty:
                break
            self.log.configure(state="normal")
            self.log.insert("end", text + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        p = self._prog
        frac = p["frac"] if p["idx"] == p["total"] else (
            (p["idx"] - 1 + p["frac"]) / p["total"])
        self.progress["value"] = max(0.0, min(100.0, frac * 100.0))
        self.pct["text"] = "%d%%" % int(frac * 100.0)
        self.lbl_step["text"] = "%d/%d %s %s" % (
            p["idx"], p["total"], p["key"], p["msg"])
        if not self._busy:
            if self._error:
                self._fail(self._error)
            elif self._result is not None:
                self._finish(self._result)
        self.root.after(TICK_MS, self._tick)

    def _start(self):
        if self._busy:
            return
        game = self.game.get().strip()
        out = self.out.get().strip()
        work = self.work.get().strip()
        if not h5_env.discover(game)["ok"]:
            messagebox.showerror(L("err_failed"), L("err_game"))
            return
        if not out:
            messagebox.showerror(L("err_failed"), L("err_out"))
            return
        if os.path.commonpath([os.path.abspath(work), os.path.abspath(game)]) == \
                os.path.abspath(game):
            messagebox.showerror(L("err_failed"), L("err_work_inside_game"))
            return
        self._cancel.clear()
        cfg = {"game": game, "out": out, "work": work,
               "filter": self.filter.get().strip(), "limit": int(self.limit.get()),
               "overwrite": bool(self.overwrite.get()),
               "keep_work": bool(self.keep_work.get())}
        self._result = self._error = None
        self._busy = True
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.btn_open.configure(state="disabled")
        self._set_status("status_running")
        self._log(L("log_start", game=game, out=out, work=work))
        threading.Thread(target=self._worker, args=(cfg,), daemon=True).start()

    def _cancel_run(self):
        if self._busy:
            self._cancel.set()
            self._log(L("log_cancel"))

    def _worker(self, cfg):
        def log(text):
            self._logs.put(str(text))

        def progress(idx, total, key, frac, msg=""):
            self._prog = {"idx": idx, "total": total, "key": key,
                          "frac": frac, "msg": msg}

        pipe = PIPE.Pipeline(cfg, log=log, progress=progress, cancel=self._cancel)
        try:
            self._result = pipe.run()
        except Exception as exc:  # noqa: BLE001
            self._error = "%s: %s" % (type(exc).__name__, exc)

    def _finish(self, report):
        self._busy = False
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.btn_open.configure(state="normal")
        if report.get("status") == "CANCELLED":
            self._set_status("status_cancelled")
            messagebox.showinfo(L("notice"), L("cancelled_body"))
            return
        self._set_status("status_done")
        counts = (report.get("audit") or {}).get("counts") or {}
        args = dict(units=counts.get("models", 0), bsa=counts.get("clips", 0),
                    cms=counts.get("collision", 0), dds=counts.get("dds", 0),
                    secs="%.0f s" % (report.get("seconds") or 0),
                    dir=self.out.get(), failed=0)
        messagebox.showinfo(L("done_title"), L("done_body", **args))

    def _fail(self, message):
        self._busy = False
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self._set_status("status_failed")
        self._log("[FAIL] " + message)
        messagebox.showerror(L("err_failed"), message)


def headless(argv):
    """Unattended run for verification: no Tk, direct Pipeline.run()."""
    ap = argparse.ArgumentParser(description="HoMM5 -> KB headless conversion")
    ap.add_argument("--headless", action="store_true", help="run without a GUI")
    ap.add_argument("--game", required=True, help="read-only HoMM5 install (data/data.pak)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="delivery output directory")
    ap.add_argument("--work", default=DEFAULT_WORK, help="scratch/extract directory")
    ap.add_argument("--filter", default="", help="only models whose path contains this")
    ap.add_argument("--limit", type=int, default=0, help="sample limit (0 = all)")
    ap.add_argument("--overwrite", action="store_true", help="allow non-empty output")
    ap.add_argument("--skip-extract", action="store_true",
                    help="reuse an already extracted work tree (debug/smoke only)")
    a = ap.parse_args(argv)
    if not a.headless:
        raise SystemExit("--game/--out/... require --headless")
    env = h5_env.discover(a.game)
    if not env["ok"]:
        print("[FAIL] " + env["error"])
        return 2
    cfg = {"game": a.game, "out": a.out, "work": a.work, "filter": a.filter,
           "limit": a.limit, "overwrite": a.overwrite, "keep_work": True,
           "skip_extract": a.skip_extract}
    print("[env] " + h5_env.describe(env), flush=True)

    def log(text):
        print(text, flush=True)

    last = {"key": "", "decile": -1}

    def progress(idx, total, key, frac, msg=""):
        decile = int(frac * 10)
        if key != last["key"] or decile != last["decile"]:
            print("[progress] %d/%d %s %d%%" % (idx, total, key, decile * 10),
                  flush=True)
            last["key"], last["decile"] = key, decile

    pipeline = PIPE.Pipeline(cfg, log=log, progress=progress)
    try:
        report = pipeline.run()
    except Exception as exc:  # noqa: BLE001
        print("[FAIL] %s: %s" % (type(exc).__name__, exc), flush=True)
        return 1
    print("[status] %s" % report.get("status"), flush=True)
    return 0 if report.get("status") == "PASS" else 1


def main():
    if "--headless" in sys.argv:
        sys.exit(headless(sys.argv[1:]))
    root = tk.Tk()
    Homm5ConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
