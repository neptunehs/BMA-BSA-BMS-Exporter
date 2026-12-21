#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HoMM6 -> BMA/BSA 全流程转换 GUI。

选一个 HoMM6 安装目录 → 选输出目录 → 点「开始转换」，自动完成：

    扫描全部 .orc 归档（含 mod 归档）→ 按优先级去重并解出 .gobj
    → 材质普查 → 抽取被引用的贴图 → 烘焙 envmap_homm6.dds
    → 贴图统计 → 材质决策 → 合成幽灵贴图
    → 逐单位 gobj_to_bma + gobj_to_bsa → 回读校验 → 写 manifest.json

输出结构与 ``homm6/delivery`` 同构::

    <输出目录>/object/high/new/<Unit>.bma, <Unit>_<Clip>.bsa
    <输出目录>/texture/New/<Tex>.dds
    <输出目录>/manifest.json, convert_report.json

转换由 ``lib/vendor/`` 里的项目自有工具完成（与 ``homm6/delivery`` 的 v4
交付同一套命令）。依赖：Python >= 3.10 + numpy（见 requirements.txt）。

界面三语（中文 / English / Русский）：顶部语言下拉框即时切换。
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# ---- lib/ bootstrap (gui toolset layout convention) ------------------
TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(TOOL_DIR, "lib")
if not os.path.isdir(LIB_DIR):
    raise SystemExit(
        "lib/ must sit next to %s (self-contained release layout)"
        % os.path.basename(os.path.abspath(__file__)))
sys.path.insert(0, LIB_DIR)

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang   # noqa: E402
import h6_common as K                                             # noqa: E402
import h6_pipeline as PIPE                                        # noqa: E402

DEFAULT_SCALE = "2.0"
DEFAULT_ENV = "envmap_homm6.dds"
TICK_MS = 120


class Homm6ConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("900x680")
        root.minsize(780, 560)
        apply_font(root)

        cpu = os.cpu_count() or 2
        self.game = tk.StringVar()
        self.out = tk.StringVar()
        self.work = tk.StringVar()
        self.workers = tk.IntVar(value=max(1, min(8, cpu - 1)))
        self.scale = tk.StringVar(value=DEFAULT_SCALE)
        self.env = tk.StringVar(value=DEFAULT_ENV)
        self.overwrite = tk.BooleanVar(value=False)
        self.keep_work = tk.BooleanVar(value=True)

        self._busy = False
        self._cancel = threading.Event()
        self._logs = queue.Queue()
        self._prog = {"idx": 0, "total": len(PIPE.STEPS), "key": "prepare",
                      "frac": 0.0, "msg": ""}
        self._result = None
        self._error = None
        self._work_auto = True

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda code: self._apply_language())
        self._apply_language()
        self._startup_checks()
        self._tick()

    # ── UI 构建 ─────────────────────────────────────────────────────
    def _build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        row = 0
        lang_row = ttk.Frame(main)
        lang_row.grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 6))
        self.lang_label = ttk.Label(lang_row, text=L("lang_label"))
        self.lang_label.pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        row += 1
        self.lbl_game = ttk.Label(main, text=L("lbl_game"))
        self.lbl_game.grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(main, textvariable=self.game).grid(
            row=row, column=1, sticky="we", pady=2)
        self.btn_game = ttk.Button(main, text=L("btn_browse"),
                                   command=self._pick_game)
        self.btn_game.grid(row=row, column=2, padx=(6, 0), pady=2)

        row += 1
        self.hint_game = ttk.Label(main, text=L("hint_game"), foreground="gray")
        self.hint_game.grid(row=row, column=1, columnspan=2, sticky="w")

        row += 1
        self.lbl_out = ttk.Label(main, text=L("lbl_out"))
        self.lbl_out.grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(main, textvariable=self.out).grid(
            row=row, column=1, sticky="we", pady=2)
        self.btn_out = ttk.Button(main, text=L("btn_browse"),
                                  command=self._pick_out)
        self.btn_out.grid(row=row, column=2, padx=(6, 0), pady=2)

        row += 1
        self.hint_out = ttk.Label(main, text=L("hint_out"), foreground="gray")
        self.hint_out.grid(row=row, column=1, columnspan=2, sticky="w")

        row += 1
        self.lbl_work = ttk.Label(main, text=L("lbl_work"))
        self.lbl_work.grid(row=row, column=0, sticky="w", padx=(0, 6), pady=2)
        ttk.Entry(main, textvariable=self.work).grid(
            row=row, column=1, sticky="we", pady=2)
        self.btn_work = ttk.Button(main, text=L("btn_browse"),
                                   command=self._pick_work)
        self.btn_work.grid(row=row, column=2, padx=(6, 0), pady=2)

        row += 1
        self.hint_work = ttk.Label(main, text=L("hint_work"), foreground="gray")
        self.hint_work.grid(row=row, column=1, columnspan=2, sticky="w")

        row += 1
        opt = ttk.Frame(main)
        opt.grid(row=row, column=0, columnspan=3, sticky="we", pady=(8, 0))
        self.lbl_workers = ttk.Label(opt, text=L("lbl_workers"))
        self.lbl_workers.pack(side="left")
        self.spin_workers = ttk.Spinbox(opt, from_=1, to=max(1, os.cpu_count() or 4),
                                        width=4, textvariable=self.workers)
        self.spin_workers.pack(side="left", padx=(4, 12))
        self.lbl_scale = ttk.Label(opt, text=L("lbl_scale"))
        self.lbl_scale.pack(side="left")
        ttk.Entry(opt, textvariable=self.scale, width=6).pack(side="left",
                                                             padx=(4, 12))
        self.lbl_env = ttk.Label(opt, text=L("lbl_env"))
        self.lbl_env.pack(side="left")
        ttk.Entry(opt, textvariable=self.env, width=20).pack(side="left", padx=4)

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
        bar_row = ttk.Frame(main)
        bar_row.grid(row=row, column=0, columnspan=3, sticky="we", pady=(10, 0))
        self.lbl_progress = ttk.Label(bar_row, text=L("lbl_progress"))
        self.lbl_progress.pack(side="left")
        self.progress = ttk.Progressbar(bar_row, mode="determinate",
                                        maximum=100.0)
        self.progress.pack(side="left", fill="x", expand=True, padx=8)
        self.pct = ttk.Label(bar_row, text="0%", width=5)
        self.pct.pack(side="left")

        row += 1
        btn_row = ttk.Frame(main)
        btn_row.grid(row=row, column=0, columnspan=3, sticky="we", pady=(6, 0))
        self.btn_start = ttk.Button(btn_row, text=L("btn_start"),
                                    command=self._start)
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(btn_row, text=L("btn_cancel"),
                                     command=self._cancel_run, state="disabled")
        self.btn_cancel.pack(side="left", padx=(6, 0))
        self.btn_open = ttk.Button(btn_row, text=L("btn_open"),
                                   command=self._open_out, state="disabled")
        self.btn_open.pack(side="left", padx=(6, 0))
        self.status_var = tk.StringVar(value=L("status_ready"))
        self.status_label = ttk.Label(btn_row, textvariable=self.status_var,
                                      foreground="blue")
        self.status_label.pack(side="left", padx=12)

        row += 1
        self.lbl_step = ttk.Label(main, text="", foreground="#444")
        self.lbl_step.grid(row=row, column=0, columnspan=3, sticky="w",
                           pady=(2, 0))

        row += 1
        self.lbl_log = ttk.Label(main, text=L("lbl_log"))
        self.lbl_log.grid(row=row, column=0, columnspan=3, sticky="w",
                          pady=(6, 0))
        row += 1
        self.log = scrolledtext.ScrolledText(main, height=16, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(row, weight=1)

    def _apply_language(self):
        self.root.title(L("title"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_game.configure(text=L("lbl_game"))
        self.hint_game.configure(text=L("hint_game"))
        self.lbl_out.configure(text=L("lbl_out"))
        self.hint_out.configure(text=L("hint_out"))
        self.lbl_work.configure(text=L("lbl_work"))
        self.hint_work.configure(text=L("hint_work"))
        self.btn_game.configure(text=L("btn_browse"))
        self.btn_out.configure(text=L("btn_browse"))
        self.btn_work.configure(text=L("btn_browse"))
        self.lbl_workers.configure(text=L("lbl_workers"))
        self.lbl_scale.configure(text=L("lbl_scale"))
        self.lbl_env.configure(text=L("lbl_env"))
        self.chk_overwrite.configure(text=L("chk_overwrite"))
        self.chk_keep.configure(text=L("chk_keep_work"))
        self.btn_start.configure(text=L("btn_start"))
        self.btn_cancel.configure(text=L("btn_cancel"))
        self.btn_open.configure(text=L("btn_open"))
        self.lbl_progress.configure(text=L("lbl_progress"))
        self.lbl_log.configure(text=L("lbl_log"))
        self.status_var.set(L(self._status_key, **self._status_args))
        self._render_step()

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    # ── 启动自检 ────────────────────────────────────────────────────
    def _startup_checks(self):
        if not os.path.isdir(os.path.join(LIB_DIR, "vendor")):
            self._log("[FATAL] " + L("warn_no_vendor"))
        else:
            problems = []
            manifest = K.vendor_manifest()
            for row in manifest.get("files", []):
                path = os.path.join(LIB_DIR, "vendor", row["source"])
                if not os.path.isfile(path):
                    problems.append("missing " + row["source"])
                elif K.sha256_file(path) != row["sha256"]:
                    problems.append("modified " + row["source"])
            if problems:
                self._log("[warn] lib/vendor drift: " + ", ".join(problems[:6]))
            else:
                self._log("[info] lib/vendor: %d module(s) verified"
                          % manifest.get("count", 0))
        try:
            import numpy  # noqa: F401
        except Exception:                              # noqa: BLE001
            self._log("[FATAL] " + L("warn_no_numpy").replace("\n", " "))

    # ── 路径选择 ────────────────────────────────────────────────────
    def _pick_game(self):
        path = filedialog.askdirectory(title=L("dlg_game_title"))
        if path:
            self.game.set(os.path.normpath(path))

    def _pick_out(self):
        path = filedialog.askdirectory(title=L("dlg_out_title"))
        if path:
            self.out.set(os.path.normpath(path))
            if self._work_auto:
                self.work.set(self.out.get().rstrip("\\/") + "_work")

    def _pick_work(self):
        path = filedialog.askdirectory(title=L("dlg_work_title"))
        if path:
            self.work.set(os.path.normpath(path))
            self._work_auto = False

    def _open_out(self):
        path = self.out.get().strip()
        if path and os.path.isdir(path) and hasattr(os, "startfile"):
            try:
                os.startfile(path)                     # noqa: S606 (Windows)
            except Exception:                          # noqa: BLE001
                pass

    # ── 日志 / 状态 ─────────────────────────────────────────────────
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, key, **kwargs):
        self._status_key = key
        self._status_args = kwargs
        self.status_var.set(L(key, **kwargs))

    def _render_step(self):
        p = self._prog
        step = L("step_" + p["key"])
        done = p["idx"] - 1 + p["frac"]
        total = p["total"]
        pct = max(0.0, 100.0 * done / max(total, 1))
        self.progress["value"] = pct
        self.pct.configure(text="%.0f%%" % pct)
        self.lbl_step.configure(
            text=L("progress_fmt", step=step, done=p["idx"], total=total,
                   pct=pct) + ("   " + p["msg"] if p["msg"] else ""))

    # ── 主循环（主线程）────────────────────────────────────────────
    def _tick(self):
        drained = 0
        while drained < 400:
            try:
                text = self._logs.get_nowait()
            except queue.Empty:
                break
            self._log(text)
            drained += 1
        self._render_step()
        if self._result is not None:
            result, self._result = self._result, None
            self._finish(result)
        if self._error is not None:
            err, self._error = self._error, None
            self._fail(err)
        self.root.after(TICK_MS, self._tick)

    # ── 开始 / 停止 ─────────────────────────────────────────────────
    def _start(self):
        if self._busy:
            return
        game = self.game.get().strip()
        out = self.out.get().strip()
        if not game:
            messagebox.showwarning(L("notice"), L("warn_no_game"))
            return
        if not out:
            messagebox.showwarning(L("notice"), L("warn_no_out"))
            return
        if not os.path.isdir(os.path.join(LIB_DIR, "vendor")):
            messagebox.showerror(L("err_start"), L("warn_no_vendor"))
            return
        try:
            scale = float(self.scale.get().strip() or DEFAULT_SCALE)
        except ValueError:
            messagebox.showerror(L("input_error"), L("lbl_scale"))
            return
        workers = max(1, int(self.workers.get()))
        work = self.work.get().strip() or (out.rstrip("\\/") + "_work")
        self.work.set(work)
        env = self.env.get().strip() or DEFAULT_ENV

        if os.path.isdir(out) and os.listdir(out) and not self.overwrite.get():
            if not messagebox.askyesno(L("notice"),
                                       L("confirm_overwrite", dir=out)):
                return
            self.overwrite.set(True)

        cfg = {"game": game, "out": out, "work": work, "workers": workers,
               "scale": scale, "env": env,
               "overwrite": bool(self.overwrite.get())}
        self._busy = True
        self._cancel.clear()
        self._prog = {"idx": 0, "total": len(PIPE.STEPS), "key": "prepare",
                      "frac": 0.0, "msg": ""}
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.btn_open.configure(state="disabled")
        self._set_status("status_running")
        self._log("=" * 70)
        self._log(L("log_started", game=game))
        self._log(L("log_out", out=out))
        self._log(L("log_work", work=work))
        threading.Thread(target=self._worker, args=(cfg,), daemon=True).start()

    def _cancel_run(self):
        if self._busy:
            self._cancel.set()
            self._set_status("status_running")
            self._log(L("log_cancel"))

    def _worker(self, cfg):
        def log(text):
            self._logs.put(text)

        def progress(idx, total, key, frac, msg=""):
            self._prog = {"idx": idx, "total": total, "key": key,
                          "frac": frac, "msg": msg}

        pipe = PIPE.Pipeline(cfg, log=log, progress=progress,
                             cancel=self._cancel)
        try:
            self._result = pipe.run()
        except Exception as exc:                       # noqa: BLE001
            self._error = "%s: %s" % (type(exc).__name__, exc)

    # ── 结束处理 ────────────────────────────────────────────────────
    def _finish(self, report):
        self._busy = False
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.btn_open.configure(state="normal")
        status = report.get("status")
        counts = report.get("counts") or {}
        if status == "CANCELLED":
            self._set_status("status_cancelled")
            messagebox.showinfo(L("notice"), L("cancelled_body"))
            return
        self._set_status("status_done")
        args = dict(units=counts.get("bma", 0), bma=counts.get("bma", 0),
                    bsa=counts.get("bsa", 0), dds=counts.get("dds", 0),
                    size=K.human_bytes(report.get("bytes", 0)),
                    secs="%.0f s" % (report.get("seconds") or 0),
                    dir=self.out.get(),
                    failed=(report.get("convert") or {}).get("failed", 0))
        failed = args["failed"]
        body = L("done_failed_body" if failed else "done_body", **args)
        messagebox.showinfo(L("done_title"), body)

    def _fail(self, message):
        self._busy = False
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self._set_status("status_failed")
        self._log("[FAIL] " + message)
        messagebox.showerror(L("err_failed"), message)


def main():
    root = tk.Tk()
    Homm6ConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
