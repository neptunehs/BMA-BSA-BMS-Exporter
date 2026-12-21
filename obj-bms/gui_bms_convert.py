#!/usr/bin/env python3
"""
OBJ → BMS 转换 GUI（对应 GUI 1，BMS 版）。

选一个 OBJ 文件 → 录入 diffuse 贴图名（texDiffuse，OBJ 不内嵌贴图数据，
必须手动录入 DDS 名）→ 选输出文件夹 → 生成 BMS。

转换用 subprocess 调 lib/ 内的 bms_writer.py（独立进程），
捕获 stdout/stderr 显示错误。输出重名直接覆盖不提示。
转换在后台线程执行，完成后回主线程更新状态。

顶点格式可选 1（16 B，带压缩法线）或 5（24 B）；UV 的 V 方向另有调试开关
（正常不需要勾选）。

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

# ---- lib/ bootstrap (gui toolset layout convention) ------------------
# Self-contained by construction: every support module ships inside lib/
# next to this file. A missing lib/ is a broken release, so it fails loudly
# instead of silently importing a same-named module from somewhere else.
TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(TOOL_DIR, "lib")
if os.path.isdir(LIB_DIR):
    sys.path.insert(0, LIB_DIR)
else:
    raise SystemExit(
        "lib/ must sit next to %s (self-contained release layout)"
        % os.path.basename(os.path.abspath(__file__)))

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang

GUI_DIR = LIB_DIR

# 版本下拉（十六进制字符串 → 数值）
_VERSION_CHOICES = [
    ("v5 (0x40005)", "0x40005"),
    ("v6 (0x40006)", "0x40006"),
    ("v7 (0x40007)", "0x40007"),
    ("v8 (0x40008)", "0x40008"),
]
_DEFAULT_VERSION_IDX = 3  # v8 (0x40008)


class BmsConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("720x640")
        apply_font(root)

        self.obj_file = tk.StringVar()
        self.out_name = tk.StringVar()
        self.tex_diffuse = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.game_scale = tk.StringVar(value="75")
        self.version = tk.StringVar(value=_VERSION_CHOICES[_DEFAULT_VERSION_IDX][1])
        self.vfmt = tk.StringVar(value="1")
        self.flip_v = tk.BooleanVar(value=True)
        self._busy = False

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda code: self._apply_language())
        self._apply_language()

    # ── UI 构建 ─────────────────────────────────────────────────────

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)
        main.columnconfigure(0, weight=1, minsize=180)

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

        # OBJ 文件
        row = 1
        self.lbl_obj_file = ttk.Label(main, text=L("lbl_obj_file"))
        self.lbl_obj_file.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.obj_file).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_obj_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_obj)
        self.btn_obj_pick.grid(row=row, column=2, padx=2)

        # BMS 输出名
        row += 1
        self.lbl_bms_name = ttk.Label(main, text=L("lbl_bms_name"))
        self.lbl_bms_name.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_name, width=24).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_bms_name = ttk.Label(main, text=L("hint_bms_name"), foreground="gray")
        self.hint_bms_name.grid(row=row, column=2, sticky="w", padx=2)

        # diffuse 贴图名
        row += 1
        self.lbl_tex_diffuse = ttk.Label(main, text=L("lbl_tex_diffuse"))
        self.lbl_tex_diffuse.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.tex_diffuse, width=24).grid(
            row=row, column=1, sticky="w", padx=2)

        # 输出文件夹
        row += 1
        self.lbl_out_dir = ttk.Label(main, text=L("lbl_out_dir"))
        self.lbl_out_dir.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_dir).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_outdir_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_outdir)
        self.btn_outdir_pick.grid(row=row, column=2, padx=2)

        # game-scale + version
        row += 1
        self.lbl_game_scale = ttk.Label(main, text=L("lbl_game_scale"))
        self.lbl_game_scale.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.game_scale, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_game_scale = ttk.Label(main, text=L("hint_game_scale"), foreground="gray")
        self.hint_game_scale.grid(row=row, column=2, sticky="w", padx=2)

        row += 1
        self.lbl_version = ttk.Label(main, text=L("lbl_version"))
        self.lbl_version.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.version_combo = ttk.Combobox(
            main, state="readonly", width=14,
            values=[v[0] for v in _VERSION_CHOICES])
        self.version_combo.current(_DEFAULT_VERSION_IDX)
        self.version_combo.grid(row=row, column=1, sticky="w", padx=2)
        self.version_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self.version.set(_VERSION_CHOICES[self.version_combo.current()][1]))
        self.version.set(_VERSION_CHOICES[_DEFAULT_VERSION_IDX][1])
        self.hint_version = ttk.Label(main, text=L("hint_version"), foreground="gray")
        self.hint_version.grid(row=row, column=2, sticky="w", padx=2)

        # 顶点格式（1 = 16 B，5 = 24 B）
        row += 1
        self.lbl_vfmt = ttk.Label(main, text=L("lbl_vfmt"))
        self.lbl_vfmt.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.vfmt_combo = ttk.Combobox(
            main, state="readonly", width=14,
            values=["1 (16 B)", "5 (24 B)"])
        self.vfmt_combo.current(0)
        self.vfmt_combo.grid(row=row, column=1, sticky="w", padx=2)
        self.vfmt_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self.vfmt.set(self.vfmt_combo.get().split()[0]))
        self.hint_vfmt = ttk.Label(main, text=L("hint_vfmt"), foreground="gray")
        self.hint_vfmt.grid(row=row, column=2, sticky="w", padx=2)

        # UV V 翻转（调试用）
        row += 1
        self.chk_flip_v = ttk.Checkbutton(
            main, text=L("chk_flip_v"), variable=self.flip_v)
        self.chk_flip_v.grid(row=row, column=1, sticky="w", padx=2)

        # 转换按钮 + 状态
        row += 1
        btn_row = ttk.Frame(main)
        btn_row.grid(row=row, column=0, columnspan=3, sticky="we", pady=6)
        self.convert_btn = ttk.Button(btn_row, text=L("btn_convert"), command=self._start_convert)
        self.convert_btn.pack(side="left", padx=2)
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(btn_row, textvariable=self.status_var, foreground="blue").pack(
            side="left", padx=8)

        # 日志区
        row += 1
        self.lbl_log = ttk.Label(main, text=L("lbl_log"))
        self.lbl_log.grid(row=row, column=0, sticky="w", padx=4, pady=(4, 0))
        self.log = scrolledtext.ScrolledText(main, height=12, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row + 1, column=0, columnspan=3, sticky="nsew", padx=4, pady=2)
        main.rowconfigure(row + 1, weight=1)

    def _apply_language(self):
        """语言切换：刷新所有可译文本（日志历史不重译）。"""
        self.root.title(L("title_bms_convert"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_obj_file.configure(text=L("lbl_obj_file"))
        self.btn_obj_pick.configure(text=L("btn_browse"))
        self.lbl_bms_name.configure(text=L("lbl_bms_name"))
        self.hint_bms_name.configure(text=L("hint_bms_name"))
        self.lbl_tex_diffuse.configure(text=L("lbl_tex_diffuse"))
        self.lbl_out_dir.configure(text=L("lbl_out_dir"))
        self.btn_outdir_pick.configure(text=L("btn_browse"))
        self.lbl_game_scale.configure(text=L("lbl_game_scale"))
        self.hint_game_scale.configure(text=L("hint_game_scale"))
        self.lbl_version.configure(text=L("lbl_version"))
        self.hint_version.configure(text=L("hint_version"))
        self.lbl_vfmt.configure(text=L("lbl_vfmt"))
        self.hint_vfmt.configure(text=L("hint_vfmt"))
        self.chk_flip_v.configure(text=L("chk_flip_v"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.lbl_log.configure(text=L("lbl_log"))
        # 状态文本按当前语言重渲染（仅当前状态，历史日志不重译）
        self.status_var.set(L(self._status_key, **self._status_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    # ── 文件选择 ────────────────────────────────────────────────────

    def _pick_obj(self):
        path = filedialog.askopenfilename(
            title=L("dlg_obj_title"),
            filetypes=[(L("ft_obj"), "*.obj"), (L("all_files"), "*.*")])
        if path:
            self.obj_file.set(path)
            self.out_name.set(os.path.splitext(os.path.basename(path))[0])

    def _pick_outdir(self):
        path = filedialog.askdirectory(title=L("dlg_outdir_title"))
        if path:
            self.out_dir.set(path)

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

    # ── 转换 ────────────────────────────────────────────────────────

    def _start_convert(self):
        if self._busy:
            return
        obj = self.obj_file.get().strip()
        out_dir = self.out_dir.get().strip()
        tex = self.tex_diffuse.get().strip()
        try:
            gs = float(self.game_scale.get().strip())
        except ValueError:
            messagebox.showerror(L("input_error"), L("err_gs_nan"))
            return

        if not obj:
            messagebox.showwarning(L("notice"), L("warn_no_obj"))
            return
        if not out_dir:
            messagebox.showwarning(L("notice"), L("warn_no_outdir"))
            return
        name = self.out_name.get().strip() or \
            os.path.splitext(os.path.basename(obj))[0]
        if not name:
            messagebox.showwarning(L("notice"), L("warn_no_bms_name"))
            return
        if not tex:
            messagebox.showwarning(L("notice"), L("warn_no_tex"))
            return

        version = self.version.get().strip() or "0x40008"
        vfmt = self.vfmt.get().strip() or "1"
        flip_v = bool(self.flip_v.get())

        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_convert", obj=obj))
        self._log(L("log_outdir", out_dir=out_dir, gs=gs))

        threading.Thread(target=self._worker,
                         args=(obj, name, tex, out_dir, gs, version, vfmt, flip_v),
                         daemon=True).start()

    def _worker(self, obj, name, tex, out_dir, gs, version, vfmt="1",
                flip_v=False):
        """后台线程：转换 BMS，回主线程更新状态。"""
        try:
            out_path = os.path.join(out_dir, _ensure_ext(name, ".bms"))
            self._ui(lambda: self._set_status("status_convert_bms"))
            cmd = [os.path.join(GUI_DIR, "bms_writer.py"),
                   obj, out_path,
                   "--tex", tex,
                   "--version", version,
                   "--vfmt", vfmt,
                   "--game-scale", str(gs)]
            cmd.append("--flip-v" if flip_v else "--no-flip-v")
            code, log = self._run_pipeline(cmd)
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_bms_fail", code=code, log=log)))
                return
            self._ui(lambda: self._set_status(
                "status_done", name=os.path.basename(out_path), out_dir=out_dir))
            self._ui(lambda: self._log(L("log_all_done")))
        except Exception as e:
            self._ui(lambda e=e: self._fail(L("err_exception", e=e)))
        finally:
            self._ui(lambda: self.convert_btn.configure(state="normal"))
            self._busy = False

    def _run_pipeline(self, cmd) -> tuple:
        """运行 lib/ 内 pipeline 脚本，返回 (exit_code, 输出文本)。"""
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


def _ensure_ext(name: str, ext: str) -> str:
    """确保输出名带指定扩展名（用户可输入带扩展名或不带）。"""
    base = name.strip()
    if base.lower().endswith(ext):
        return base
    return base + ext


def main():
    root = tk.Tk()
    BmsConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
