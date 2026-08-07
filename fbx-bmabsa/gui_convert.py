#!/usr/bin/env python3
"""
FBX → BMA/BSA 转换 GUI（GUI 1）。

选择一个作为 BMA 的 FBX + 多选作为 BSA 的 FBX，各自可改名（默认 FBX 文件名），
选一次输出文件夹，BMA 与全部 BSA 一起存进去。

转换用 subprocess 调 gui/ 内的 fbx_to_bma.py / fbx_to_bsa.py（独立进程），
捕获 stdout/stderr 显示错误。输出重名直接覆盖不提示。
转换在后台线程执行，完成后回主线程更新状态。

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


class AnimRow:
    """一行：BSA 动画 FBX 文件 + 可编辑输出名。"""

    def __init__(self, app, parent, fbx_path: str, row: int):
        self.app = app
        self.fbx_path = fbx_path
        self.row = row
        default_name = os.path.splitext(os.path.basename(fbx_path))[0]
        self.name_var = tk.StringVar(value=default_name)
        self.remove_btn = None

        self.label = tk.Label(parent, text=os.path.basename(fbx_path), anchor="w",
                              foreground="#444")
        self.label.grid(row=row, column=0, sticky="we", padx=4, pady=1)
        self.entry = ttk.Entry(parent, textvariable=self.name_var, width=24)
        self.entry.grid(row=row, column=1, sticky="we", padx=2)
        self.remove_btn = ttk.Button(parent, text=L("btn_remove"), width=6,
                                     command=lambda: self.app._remove_anim(self))
        self.remove_btn.grid(row=row, column=2, padx=2)
        self.app.anim_rows.append(self)

    def refresh_texts(self):
        """语言切换后更新本行的可译文本（输出名是文件名，不译）。"""
        self.remove_btn.configure(text=L("btn_remove"))


class ConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("760x620")
        apply_font(root)

        self.bma_fbx = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.game_scale = tk.StringVar(value="75")
        self.gen_cms = tk.BooleanVar(value=False)
        self.anim_rows: list[AnimRow] = []
        self._anim_row_idx = 0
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
        # column 0 是标签列（黑色文本）。加 minsize 防止俄语等长文本把
        # 总请求宽度撑超窗口时，weight 列被压缩到 2px 导致标签塌缩消失
        # （灰色 hint 在 column 2 无 weight，故保留宽度，用户只见灰字）。
        main.columnconfigure(0, weight=1, minsize=200)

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

        # BMA FBX
        row = 1
        self.lbl_bma_fbx = ttk.Label(main, text=L("lbl_bma_fbx"))
        self.lbl_bma_fbx.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.bma_entry = ttk.Entry(main, textvariable=self.bma_fbx)
        self.bma_entry.grid(row=row, column=1, sticky="we", padx=2)
        self.btn_bma_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_bma)
        self.btn_bma_pick.grid(row=row, column=2, padx=2)

        # BMA 输出名
        row += 1
        self.lbl_bma_name = ttk.Label(main, text=L("lbl_bma_name"))
        self.lbl_bma_name.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.bma_name_var = tk.StringVar()
        ttk.Entry(main, textvariable=self.bma_name_var, width=24).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_bma_name = ttk.Label(main, text=L("hint_bma_name"), foreground="gray")
        self.hint_bma_name.grid(row=row, column=2, sticky="w", padx=2)

        # BSA 动画列表
        row += 1
        self.anim_labelframe = ttk.LabelFrame(main, text=L("lbl_anim_fbx"), padding=4)
        self.anim_labelframe.grid(row=row, column=0, columnspan=3, sticky="nsew", padx=4, pady=4)
        main.rowconfigure(row, weight=1)
        self.anim_labelframe.columnconfigure(0, weight=1)
        self.anim_box = ttk.Frame(self.anim_labelframe)
        self.anim_box.pack(fill="both", expand=True)
        btn_frame = ttk.Frame(self.anim_labelframe)
        btn_frame.pack(fill="x", pady=2)
        self.btn_add_anim = ttk.Button(btn_frame, text=L("btn_add_anim"), command=self._add_anims)
        self.btn_add_anim.pack(side="left", padx=2)
        self.hint_anim_name = ttk.Label(btn_frame, text=L("hint_anim_name"),
                                        foreground="gray")
        self.hint_anim_name.pack(side="left", padx=6)

        # 输出文件夹
        row += 1
        self.lbl_out_dir = ttk.Label(main, text=L("lbl_out_dir"))
        self.lbl_out_dir.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_dir).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_outdir_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_outdir)
        self.btn_outdir_pick.grid(row=row, column=2, padx=2)

        # game-scale
        row += 1
        self.lbl_game_scale = ttk.Label(main, text=L("lbl_game_scale"))
        self.lbl_game_scale.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.game_scale, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_game_scale = ttk.Label(main, text=L("hint_game_scale"), foreground="gray")
        self.hint_game_scale.grid(row=row, column=2, sticky="w", padx=2)

        # 生成碰撞网格（可选，默认不勾选）
        row += 1
        self.chk_gen_cms = ttk.Checkbutton(main, text=L("chk_gen_cms"),
                                           variable=self.gen_cms)
        self.chk_gen_cms.grid(row=row, column=1, sticky="w", padx=2, pady=2)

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
        self.log = scrolledtext.ScrolledText(main, height=14, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row + 1, column=0, columnspan=3, sticky="nsew", padx=4, pady=2)
        main.rowconfigure(row + 1, weight=1)

    def _apply_language(self):
        """语言切换：刷新所有可译文本（日志历史不重译）。"""
        self.root.title(L("title_convert"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_bma_fbx.configure(text=L("lbl_bma_fbx"))
        self.btn_bma_pick.configure(text=L("btn_browse"))
        self.lbl_bma_name.configure(text=L("lbl_bma_name"))
        self.hint_bma_name.configure(text=L("hint_bma_name"))
        self.anim_labelframe.configure(text=L("lbl_anim_fbx"))
        self.btn_add_anim.configure(text=L("btn_add_anim"))
        self.hint_anim_name.configure(text=L("hint_anim_name"))
        self.lbl_out_dir.configure(text=L("lbl_out_dir"))
        self.btn_outdir_pick.configure(text=L("btn_browse"))
        self.lbl_game_scale.configure(text=L("lbl_game_scale"))
        self.hint_game_scale.configure(text=L("hint_game_scale"))
        self.chk_gen_cms.configure(text=L("chk_gen_cms"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.lbl_log.configure(text=L("lbl_log"))
        for r in self.anim_rows:
            r.refresh_texts()
        # 状态文本按当前语言重渲染（仅当前状态，历史日志不重译）
        self.status_var.set(L(self._status_key, **self._status_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    # ── 文件选择 ────────────────────────────────────────────────────

    def _pick_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_fbx"), "*.fbx"), (L("all_files"), "*.*")])
        if path:
            self.bma_fbx.set(path)
            self.bma_name_var.set(os.path.splitext(os.path.basename(path))[0])

    def _add_anims(self):
        paths = filedialog.askopenfilenames(
            title=L("dlg_anim_title"),
            filetypes=[(L("ft_fbx"), "*.fbx"), (L("all_files"), "*.*")])
        for p in paths:
            AnimRow(self, self.anim_box, p, self._anim_row_idx)
            self._anim_row_idx += 1

    def _remove_anim(self, row: AnimRow):
        if row in self.anim_rows:
            self.anim_rows.remove(row)
        self._relayout_anims()

    def _relayout_anims(self):
        """重建动画行网格（行号连续，按钮文本随当前语言）。"""
        for child in self.anim_box.winfo_children():
            child.destroy()
        for i, r in enumerate(self.anim_rows):
            r.row = i
            r.label = tk.Label(self.anim_box, text=os.path.basename(r.fbx_path),
                               anchor="w", foreground="#444")
            r.label.grid(row=i, column=0, sticky="we", padx=4, pady=1)
            r.entry = ttk.Entry(self.anim_box, textvariable=r.name_var, width=24)
            r.entry.grid(row=i, column=1, sticky="we", padx=2)
            r.remove_btn = ttk.Button(self.anim_box, text=L("btn_remove"), width=6,
                                      command=lambda r=r: self._remove_anim(r))
            r.remove_btn.grid(row=i, column=2, padx=2)
        self._anim_row_idx = len(self.anim_rows)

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
        bma_fbx = self.bma_fbx.get().strip()
        out_dir = self.out_dir.get().strip()
        try:
            gs = float(self.game_scale.get().strip())
        except ValueError:
            messagebox.showerror(L("input_error"), L("err_gs_nan"))
            return

        if not bma_fbx:
            messagebox.showwarning(L("notice"), L("warn_no_bma"))
            return
        if not out_dir:
            messagebox.showwarning(L("notice"), L("warn_no_outdir"))
            return
        bma_name = self.bma_name_var.get().strip() or \
            os.path.splitext(os.path.basename(bma_fbx))[0]
        if not bma_name:
            messagebox.showwarning(L("notice"), L("warn_no_bma_name"))
            return

        anims = [(r.fbx_path, r.name_var.get().strip() or
                  os.path.splitext(os.path.basename(r.fbx_path))[0])
                 for r in self.anim_rows]
        anims = [(f, n) for f, n in anims if n]

        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_convert", bma=bma_fbx))
        self._log(L("log_outdir", out_dir=out_dir, gs=gs))

        threading.Thread(target=self._worker,
                         args=(bma_fbx, bma_name, anims, out_dir, gs,
                               bool(self.gen_cms.get())),
                         daemon=True).start()

    def _worker(self, bma_fbx, bma_name, anims, out_dir, gs, gen_cms):
        """后台线程：逐项转换，回主线程更新状态。"""
        try:
            # 1. BMA
            bma_out = os.path.join(out_dir, _ensure_ext(bma_name, ".bma"))
            self._ui(lambda: self._set_status("status_convert_bma"))
            code, log = self._run_pipeline(
                [os.path.join(GUI_DIR, "fbx_to_bma.py"),
                 bma_fbx, bma_out, "--game-scale", str(gs)])
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_bma_fail", code=code, log=log)))
                return

            # 2. CMS 碰撞网格（可选，默认不生成）
            if gen_cms:
                bma_base = os.path.splitext(os.path.basename(bma_out))[0]
                cms_out = os.path.join(out_dir, f"collision_{bma_base}.cms")
                self._ui(lambda: self._set_status("status_convert_cms"))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "fbx_to_cms.py"),
                     bma_fbx, "--output", cms_out, "--game-scale", str(gs)])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_cms_fail", code=code, log=log)))
                    return

            # 3. BSA（每个动画用同一个 BMA 作 skeleton）
            for i, (fbx, name) in enumerate(anims):
                self._ui(lambda i=i, name=name, total=len(anims): self._set_status(
                    "status_convert_bsa", i=i + 1, total=total, name=name))
                bsa_out = os.path.join(out_dir, _ensure_ext(name, ".bsa"))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "fbx_to_bsa.py"),
                     fbx, bma_out, bsa_out, "--game-scale", str(gs)])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda name=name, log=log, code=code: self._fail(
                        L("err_bsa_fail", name=name, code=code, log=log)))
                    return

            self._ui(lambda: self._set_status(
                "status_done", bma=os.path.basename(bma_out), n=len(anims),
                out_dir=out_dir))
            self._ui(lambda: self._log(L("log_all_done")))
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


def _ensure_ext(name: str, ext: str) -> str:
    """确保输出名带指定扩展名（用户可输入带扩展名或不带）。"""
    base = name.strip()
    if base.lower().endswith(ext):
        return base
    return base + ext


def main():
    root = tk.Tk()
    ConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
