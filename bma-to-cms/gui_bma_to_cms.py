#!/usr/bin/env python3
"""
BMA → 碰撞网格 (.cms) GUI。

选一个已有 .bma → 预览整模型 AABB → 生成 v2.2 盒体 .cms。
默认输出到 BMA 同目录的 collision_<模型名>.cms，命中引擎命名约定；
也可手动改路径（配合 atom 的 colmesh= 使用）。

核心用 lib/bma_to_cms.py（Tk-free），转换在后台线程执行，日志显示
cms_writer 写入 + cms_reader 回读校验结果。界面三语（zh/en/ru）。

自包含发布布局：顶层唯一入口 + 扁平 lib/（无 __init__.py），
缺失 lib/ 直接报错，不静默从别处 import 同名模块。
"""
from __future__ import annotations

import os
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# ---- lib/ bootstrap (gui toolset layout convention) ------------------
TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(TOOL_DIR, "lib")
if os.path.isdir(LIB_DIR):
    sys.path.insert(0, LIB_DIR)
else:
    raise SystemExit(
        "lib/ must sit next to %s (self-contained release layout)"
        % os.path.basename(os.path.abspath(__file__)))

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang  # noqa: E402
from bma_to_cms import aabb_from_bma, default_output, generate_cms  # noqa: E402


class BmaCmsApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(L("title"))
        root.geometry("760x620")
        apply_font(root)

        self.bma_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.verify_var = tk.BooleanVar(value=True)
        self._busy = False
        self._text_widgets: list[tuple[object, str]] = []

        self._build_ui()
        lang.on_change(lambda _code: self._apply_language())
        self._apply_language()

    # ── UI ────────────────────────────────────────────────────────────

    def _tr(self, widget, key: str):
        """登记可译控件，语言切换时统一刷新。"""
        self._text_widgets.append((widget, key))
        return widget

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        # 语言行
        lang_row = ttk.Frame(main)
        lang_row.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        self._tr(ttk.Label(lang_row), "lang_label").grid(row=0, column=0, padx=(0, 4))
        self.lang_combo = ttk.Combobox(
            lang_row, values=[LANGUAGE_NAMES[c] for c in LANGUAGES],
            state="readonly", width=10)
        self.lang_combo.grid(row=0, column=1)
        self.lang_combo.set(LANGUAGE_NAMES.get(lang.current, "English"))
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_language)

        # 输入 BMA
        self._tr(ttk.Label(main), "lbl_bma").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(main, textvariable=self.bma_var).grid(
            row=1, column=1, sticky="we", padx=4)
        self._tr(ttk.Button(main, command=self._choose_bma), "btn_browse").grid(
            row=1, column=2, padx=2)

        # 输出 cms
        self._tr(ttk.Label(main), "lbl_out").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(main, textvariable=self.out_var).grid(
            row=2, column=1, sticky="we", padx=4)
        self._tr(ttk.Button(main, command=self._choose_out), "btn_browse_out").grid(
            row=2, column=2, padx=2)

        self._tr(ttk.Label(main, foreground="#666"), "hint_out").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(0, 4))
        self._tr(ttk.Label(main, foreground="#666"), "hint_scope").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(0, 2))
        self._tr(ttk.Label(main, foreground="#666"), "hint_spawnscale").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(0, 6))

        self.verify_chk = self._tr(
            ttk.Checkbutton(main, variable=self.verify_var), "chk_verify")
        self.verify_chk.grid(row=6, column=0, columnspan=3, sticky="w", pady=2)

        # 操作按钮
        btn_row = ttk.Frame(main)
        btn_row.grid(row=7, column=0, columnspan=3, sticky="w", pady=6)
        self.preview_btn = self._tr(
            ttk.Button(btn_row, command=self._preview), "btn_preview")
        self.preview_btn.grid(row=0, column=0, padx=(0, 6))
        self.gen_btn = self._tr(
            ttk.Button(btn_row, command=self._generate), "btn_generate")
        self.gen_btn.grid(row=0, column=1, padx=(0, 6))
        self.clear_btn = self._tr(
            ttk.Button(btn_row, command=self._clear_log), "btn_clear")
        self.clear_btn.grid(row=0, column=2)

        # 信息区
        info = ttk.LabelFrame(main, padding=6)
        info.grid(row=8, column=0, columnspan=3, sticky="we", pady=4)
        info.columnconfigure(1, weight=1)
        self._tr(ttk.Label(info), "lbl_aabb").grid(row=0, column=0, sticky="w")
        self.aabb_val = ttk.Label(info, foreground="#005a9e")
        self.aabb_val.grid(row=0, column=1, sticky="w")
        self._tr(ttk.Label(info), "lbl_size").grid(row=1, column=0, sticky="w")
        self.size_val = ttk.Label(info, foreground="#005a9e")
        self.size_val.grid(row=1, column=1, sticky="w")
        self._tr(ttk.Label(info), "lbl_verts").grid(row=2, column=0, sticky="w")
        self.verts_val = ttk.Label(info, foreground="#005a9e")
        self.verts_val.grid(row=2, column=1, sticky="w")
        self._tr(ttk.Label(info), "lbl_output").grid(row=3, column=0, sticky="w")
        self.output_val = ttk.Label(info, foreground="#005a9e")
        self.output_val.grid(row=3, column=1, sticky="w")

        # 状态 + 日志
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(main, textvariable=self.status_var,
                  foreground="#444").grid(row=9, column=0, columnspan=3, sticky="w")
        self._tr(ttk.Label(main), "lbl_log").grid(
            row=10, column=0, columnspan=3, sticky="w", pady=(4, 2))
        self.log = scrolledtext.ScrolledText(main, height=12, wrap="word")
        self.log.grid(row=11, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(11, weight=1)

    # ── 语言 ──────────────────────────────────────────────────────────

    def _on_language(self, _event=None):
        name = self.lang_combo.get()
        for code, label in LANGUAGE_NAMES.items():
            if label == name:
                lang.set(code)
                break

    def _apply_language(self):
        self.root.title(L("title"))
        self.lang_combo.set(LANGUAGE_NAMES.get(lang.current, "English"))
        for widget, key in self._text_widgets:
            try:
                widget.configure(text=L(key))
            except Exception:
                pass
        self.status_var.set(L("status_ready"))

    # ── 线程辅助 ──────────────────────────────────────────────────────

    def _ui(self, fn):
        self.root.after(0, fn)

    def _log(self, text: str):
        self.log.insert("end", text + "\n")
        self.log.see("end")

    def _clear_log(self):
        self.log.delete("1.0", "end")

    def _set_status(self, key: str, **kwargs):
        self.status_var.set(L(key, **kwargs))

    def _set_busy(self, busy: bool):
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.preview_btn.configure(state=state)
        self.gen_btn.configure(state=state)

    # ── 文件选择 ──────────────────────────────────────────────────────

    def _choose_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), ("*", "*")])
        if not path:
            return
        self.bma_var.set(path)
        self.out_var.set(default_output(path))
        self._preview()

    def _choose_out(self):
        path = filedialog.asksaveasfilename(
            title=L("dlg_out_title"), defaultextension=".cms",
            filetypes=[(L("ft_cms"), "*.cms"), ("*", "*")])
        if path:
            self.out_var.set(path)

    def _validate(self) -> bool:
        bma, out = self.bma_var.get().strip(), self.out_var.get().strip()
        if not bma:
            messagebox.showwarning(L("notice"), L("warn_no_bma"))
            return False
        if not out:
            messagebox.showwarning(L("notice"), L("warn_no_out"))
            return False
        if os.path.abspath(bma) == os.path.abspath(out):
            messagebox.showerror(L("input_error"), L("err_same_path"))
            return False
        return True

    # ── 预览 / 生成 ───────────────────────────────────────────────────

    def _preview(self):
        if self._busy or not self.bma_var.get().strip():
            return
        bma = self.bma_var.get().strip()
        self._set_busy(True)
        self._set_status("status_preview")
        self._log(L("log_bma", path=bma))

        def work():
            try:
                lo, hi, count = aabb_from_bma(bma)
                self._ui(lambda: self._show_preview(lo, hi, count))
            except Exception as e:
                self._ui(lambda e=e: self._fail("err_preview", e))

        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, lo, hi, count):
        self.aabb_val.configure(text=f"{lo}  →  {hi}")
        self.size_val.configure(text=tuple(round(hi[i] - lo[i], 4) for i in range(3)))
        self.verts_val.configure(text=str(count))
        self.output_val.configure(text=self.out_var.get())
        self._log(L("log_aabb", lo=lo, hi=hi))
        self._log(L("log_verts", n=count))
        self._set_status("status_ready")
        self._set_busy(False)

    def _generate(self):
        if self._busy or not self._validate():
            return
        bma, out = self.bma_var.get().strip(), self.out_var.get().strip()
        verify = bool(self.verify_var.get())
        self._set_busy(True)
        self._set_status("status_generating")
        self._log(L("log_bma", path=bma))

        def work():
            try:
                result = generate_cms(bma, out, verify=verify)
                self._ui(lambda: self._done(result, verify))
            except Exception as e:
                self._ui(lambda e=e: self._fail("err_generate", e))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, result, verify):
        self._show_preview(result["lo"], result["hi"], result["verts"])
        self.output_val.configure(text=result["output"])
        self._log(L("log_written", path=result["output"], size=result["bytes"]))
        if verify and result["verified"]:
            self._log(L("log_verified", ver=result["version"],
                        label=result["label"], parts=result["parts"]))
        else:
            self._log(L("log_no_verify"))
        self._set_status("status_ready")
        self._set_busy(False)
        messagebox.showinfo(L("done_title"), result["output"])

    def _fail(self, key, exc):
        self._log(L(key, e=exc))
        self._set_status("status_ready")
        self._set_busy(False)
        messagebox.showerror(L("notice"), L(key, e=exc))


def main() -> int:
    root = tk.Tk()
    BmaCmsApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
