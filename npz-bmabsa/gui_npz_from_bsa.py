#!/usr/bin/env python3
"""
BMA(+BSA) → NPZ 导出 GUI（bmabsa-npz）。

选源 BMA 文件 + 可选源 BSA 文件（动画）+ 输出 NPZ 路径，运行本工具集内的
bma_bsa_to_npz.py（BMA + 可选 BSA → NPZ）。BSA 是动画；若不选 BSA，NPZ 只含
网格/骨架（无动画）。可选勾选追加 SMPL-H 52 关节兼容块（需 BSA）。

用 subprocess 调 gui/ 内的 bma_bsa_to_npz.py（独立进程），捕获 stdout/stderr；
转换在后台线程执行（避免卡 UI），完成后回主线程更新状态。输出重名直接覆盖不提示。

界面三语（中文 / English / Русский）：顶部语言下拉框切换即时生效；
日志区历史文本不重译，只影响切换后的新输出。
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# 允许从 gui/ 目录直接运行
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang

GUI_DIR = os.path.dirname(os.path.abspath(__file__))


class NpzExportApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("640x540")
        apply_font(root)

        self.bma_path = tk.StringVar()
        self.bsa_path = tk.StringVar()
        self.out_npz = tk.StringVar()
        self.smpl_h = tk.BooleanVar(value=False)
        self._busy = False

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda _code: self._apply_language())
        self._apply_language()

    # ── UI 构建 ─────────────────────────────────────────────────────

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1, minsize=200)

        # 语言选择行（顶部）
        lang_row = ttk.Frame(main)
        lang_row.grid(row=0, column=0, columnspan=3, sticky="w", padx=4, pady=(0, 4))
        self.lang_label = ttk.Label(lang_row, text=L("lang_label"))
        self.lang_label.pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        # BMA 文件
        row = 1
        self.lbl_bma_file = ttk.Label(main, text=L("lbl_bma_file"))
        self.lbl_bma_file.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.bma_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_bma_pick = ttk.Button(main, text=L("btn_pick"), command=self._pick_bma)
        self.btn_bma_pick.grid(row=row, column=2, padx=2)

        # BSA 文件（可选）
        row += 1
        self.lbl_bsa_file = ttk.Label(main, text=L("lbl_bsa_file"))
        self.lbl_bsa_file.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.bsa_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_bsa_pick = ttk.Button(main, text=L("btn_pick"), command=self._pick_bsa)
        self.btn_bsa_pick.grid(row=row, column=2, padx=2)
        self.hint_bsa = ttk.Label(main, text=L("hint_bsa"), foreground="gray")
        self.hint_bsa.grid(row=row + 1, column=0, columnspan=3, sticky="w",
                           padx=24, pady=(0, 2))

        # 输出 NPZ 路径
        row += 2
        self.lbl_out_npz = ttk.Label(main, text=L("lbl_out_npz"))
        self.lbl_out_npz.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_npz).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_out_pick = ttk.Button(main, text=L("btn_pick"), command=self._pick_out)
        self.btn_out_pick.grid(row=row, column=2, padx=2)

        # 是否追加 SMPL-H 块
        row += 1
        self.chk_smpl_h = ttk.Checkbutton(main, text=L("chk_smpl_h"),
                                          variable=self.smpl_h)
        self.chk_smpl_h.grid(row=row, column=0, columnspan=3, sticky="w",
                             padx=4, pady=2)
        self.hint_smpl_h = ttk.Label(main, text=L("hint_smpl_h"), foreground="gray")
        self.hint_smpl_h.grid(row=row + 1, column=0, columnspan=3, sticky="w",
                              padx=24, pady=(0, 2))

        # 导出按钮 + 状态
        row += 2
        btn_row = ttk.Frame(main)
        btn_row.grid(row=row, column=0, columnspan=3, sticky="we", pady=6)
        self.convert_btn = ttk.Button(btn_row, text=L("btn_convert"),
                                      command=self._start_export)
        self.convert_btn.pack(side="left", padx=2)
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(btn_row, textvariable=self.status_var, foreground="blue").pack(
            side="left", padx=8)

        # 日志区
        row += 1
        self.lbl_log = ttk.Label(main, text=L("lbl_log"))
        self.lbl_log.grid(row=row, column=0, sticky="w", padx=4, pady=(4, 0))
        self.log = scrolledtext.ScrolledText(main, height=14, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row + 1, column=0, columnspan=3, sticky="nsew",
                      padx=4, pady=2)
        main.rowconfigure(row + 1, weight=1)

    def _apply_language(self):
        """语言切换：刷新所有可译文本（日志历史不重译）。"""
        self.root.title(L("title_npz"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_bma_file.configure(text=L("lbl_bma_file"))
        self.btn_bma_pick.configure(text=L("btn_pick"))
        self.lbl_bsa_file.configure(text=L("lbl_bsa_file"))
        self.btn_bsa_pick.configure(text=L("btn_pick"))
        self.hint_bsa.configure(text=L("hint_bsa"))
        self.lbl_out_npz.configure(text=L("lbl_out_npz"))
        self.btn_out_pick.configure(text=L("btn_pick"))
        self.chk_smpl_h.configure(text=L("chk_smpl_h"))
        self.hint_smpl_h.configure(text=L("hint_smpl_h"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.lbl_log.configure(text=L("lbl_log"))
        self.status_var.set(L(self._status_key, **self._status_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    # ── 文件选择 ────────────────────────────────────────────────────

    def _pick_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.bma_path.set(path)
            # 默认输出名 = BMA 基名 + .npz
            base = os.path.splitext(os.path.basename(path))[0]
            self.out_npz.set(os.path.join(
                os.path.dirname(path), base + ".npz"))

    def _pick_bsa(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bsa_title"),
            filetypes=[(L("ft_bsa"), "*.bsa"), (L("all_files"), "*.*")])
        if path:
            self.bsa_path.set(path)

    def _pick_out(self):
        path = filedialog.asksaveasfilename(
            title=L("dlg_out_npz_title"),
            defaultextension=".npz",
            filetypes=[(L("ft_npz"), "*.npz"), (L("all_files"), "*.*")])
        if path:
            self.out_npz.set(path)

    # ── 日志 ────────────────────────────────────────────────────────

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, key: str, **kwargs):
        self._status_key = key
        self._status_args = kwargs
        self.status_var.set(L(key, **kwargs))

    # ── 导出 ────────────────────────────────────────────────────────

    def _start_export(self):
        if self._busy:
            return
        bma = self.bma_path.get().strip()
        bsa = self.bsa_path.get().strip()
        out_npz = self.out_npz.get().strip()
        if not bma:
            messagebox.showwarning(L("notice"), L("warn_no_bma"))
            return
        if not out_npz:
            messagebox.showwarning(L("notice"), L("warn_no_out_npz"))
            return

        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_npz", bma=bma))
        if bsa:
            self._log(L("log_bsa_used", bsa=bsa))
        else:
            self._log(L("log_bsa_none"))
        if self.smpl_h.get():
            self._log(L("log_smpl_h"))

        threading.Thread(target=self._worker,
                         args=(bma, bsa, out_npz, bool(self.smpl_h.get())),
                         daemon=True).start()

    def _worker(self, bma, bsa, out_npz, smpl_h):
        """后台线程：运行 bma_bsa_to_npz.py，回主线程更新状态。"""
        try:
            self._ui(lambda: self._set_status("status_export"))
            cmd = [os.path.join(GUI_DIR, "bma_bsa_to_npz.py"), bma, out_npz]
            if bsa:
                cmd += ["--bsa", bsa]
            if smpl_h:
                cmd += ["--smpl-h"]
            code, log = self._run_pipeline(cmd)
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_export_fail", code=code, log=log)))
                return
            self._ui(lambda out_npz=out_npz: self._set_status(
                "status_done_npz", npz=os.path.basename(out_npz)))
            self._ui(lambda: self._log(L("log_all_done_npz")))
        except Exception as e:
            self._ui(lambda e=e: self._fail(L("err_exception", e=e)))
        finally:
            self._ui(lambda: self.convert_btn.configure(state="normal"))
            self._busy = False

    def _run_pipeline(self, cmd) -> tuple:
        """运行 gui/ 内 pipeline 脚本，返回 (exit_code, 输出文本)。"""
        try:
            result = subprocess.run(
                [sys.executable] + cmd,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", cwd=GUI_DIR, timeout=3600)
        except subprocess.TimeoutExpired:
            return -1, L("err_timeout")
        except FileNotFoundError as e:
            return -1, L("err_no_python", e=e)
        text = result.stdout
        if result.stderr:
            text += "\n[stderr]\n" + result.stderr
        return result.returncode, text.strip()

    # ── UI 回调（回主线程） ─────────────────────────────────────────

    def _ui(self, fn):
        self.root.after(0, fn)

    def _fail(self, msg: str):
        self._log(msg)
        self._set_status("status_fail")
        messagebox.showerror(L("err_convert_fail_title"), msg)


def main():
    root = tk.Tk()
    NpzExportApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
