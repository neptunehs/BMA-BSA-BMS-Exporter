#!/usr/bin/env python3
"""
BMS 材质参数编辑 GUI（对应 GUI 2，BMS 版）。

选择 BMS → 选择 有 spec / 无 spec → 编辑材质块参数 → 另存为新文件。
保存时重写整个材质段（含 shader 切换），原文件不动。

材质块格式（BMS v6+）：
 - 有 spec：k_specularenvspecmask，11 条固定条目（v21=10）
 - 无 spec：k_diffuse / diffuse，6 条固定条目（v21=5）
 - shader blob（57B）：只编辑 DWORD 9-12（big-endian f32），其余只读 hex
 - v7/v8（version ≥ 0x00040007）：shader params 后带 u32 v21 = 参数条数

支持范围：v6+ 的三族 shader（k_diffuse / diffuse / k_specularenvspecmask）。
v5 旧格式、模板格式（2nd name 非空）、未知 shader → 明确报"不支持的 BMS"。

界面三语（中文 / English / Русский）：顶部语言下拉框切换即时生效。
"""
from __future__ import annotations

import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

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

from bms_material_edit import (
    SHADER_DIFFUSE,
    SHADER_SPEC,
    UnsupportedBmsError,
    default_block,
    get_shader_dword_floats,
    load_bms,
    set_shader_dword_floats,
    shader_dwords,
)

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang

# 有 spec / 无 spec 的默认值（与 bms_material_edit 默认一致）
_DEF_LUM_SPEC = (0.0, 0.0, 0.0, 1.0)
_DEF_LUM_DIFF = (1.0, 1.0, 1.0, 1.0)
_DEF_DIFFUSE = (1.0, 1.0, 1.0, 1.0)
_DEF_SPECULAR = (0.6, 0.6, 0.6, 0.6)
_DEF_ENV = (0.988, 0.988, 0.988, 1.0)
_DEF_TEX_ENV = "cubenv_glass.dds"
_DEF_SHADOW = 1.0

# float4 行的标签注解（三语化，见 i18n.py f4_* 键）
_FLOAT4_LABEL_KEYS = {
    "cLuminosity": "f4_luminosity",
    "cDiffuse": "f4_diffuse",
    "cSpecular": "f4_specular",
    "cEnv": "f4_env",
}


class Float4Row:
    """一行 4 个 float 输入框。"""

    def __init__(self, parent, label: str, key: str, row: int):
        self.key = key
        self.vars = [tk.StringVar(value="0") for _ in range(4)]
        self.label = tk.Label(parent, text=label, anchor="w")
        self.label.grid(row=row, column=0, sticky="w", padx=4, pady=1)
        for i, var in enumerate(self.vars):
            ent = tk.Entry(parent, textvariable=var, width=9)
            ent.grid(row=row, column=1 + i, sticky="we", padx=2, pady=1)
            ent.bind("<FocusOut>", lambda e: self._validate())
        tk.Label(parent, text="(RGBA)", fg="gray").grid(
            row=row, column=5, sticky="w", padx=2)

    def refresh_texts(self):
        self.label.configure(text=L(_FLOAT4_LABEL_KEYS[self.key]))

    def _validate(self):
        for var in self.vars:
            try:
                float(var.get())
            except ValueError:
                var.set("0")

    def set(self, values):
        for var, v in zip(self.vars, values):
            var.set(f"{float(v):.9g}")

    def get(self) -> tuple:
        return tuple(float(var.get()) for var in self.vars)


class BmsEditApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("640x680")
        apply_font(root)
        self.mats = None
        self.loaded_path = ""

        self._status_key = "status_please_load"
        self._status_args: dict = {}
        self._float_rows_all: list[Float4Row] = []
        # (widget, i18n_key) 对：spec/diff 两个框架都会建同名标签，属性会被
        # 第二次覆盖，因此语言刷新必须遍历此表才能覆盖全部标签。
        self._label_refs: list = []

        self._build_ui()
        lang.on_change(lambda code: self._apply_language())
        self._apply_language()

    # ── UI 构建 ─────────────────────────────────────────────────────

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        # 语言选择行（顶部）
        lang_row = ttk.Frame(main)
        lang_row.grid(row=0, column=0, columnspan=6, sticky="w", padx=4, pady=(0, 4))
        self.lang_label = ttk.Label(lang_row, text=L("lang_label"))
        self.lang_label.pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        # 文件选择行
        row = 1
        self.lbl_bms_file = ttk.Label(main, text=L("lbl_bms_file"))
        self.lbl_bms_file.grid(row=row, column=0, sticky="w")
        self.file_var = tk.StringVar()
        ttk.Entry(main, textvariable=self.file_var).grid(
            row=row, column=1, columnspan=3, sticky="we", padx=4)
        self.btn_browse = ttk.Button(main, text=L("btn_browse2"), command=self._browse)
        self.btn_browse.grid(row=row, column=4, padx=2)
        self.btn_load = ttk.Button(main, text=L("btn_load"), command=self._load)
        self.btn_load.grid(row=row, column=5, padx=2)

        # shader 选择
        self.shader_var = tk.StringVar(value=SHADER_SPEC)
        row += 1
        self.lbl_shader_mode = ttk.Label(main, text=L("lbl_shader_mode"))
        self.lbl_shader_mode.grid(row=row, column=0, sticky="w", pady=(8, 0))
        self.spec_radio = ttk.Radiobutton(
            main, text=L("radio_spec"),
            variable=self.shader_var, value=SHADER_SPEC,
            command=self._on_shader_change)
        self.spec_radio.grid(row=row, column=1, columnspan=2, sticky="w", padx=4)
        self.diff_radio = ttk.Radiobutton(
            main, text=L("radio_diff"),
            variable=self.shader_var, value=SHADER_DIFFUSE,
            command=self._on_shader_change)
        self.diff_radio.grid(row=row + 1, column=1, columnspan=2, sticky="w", padx=4)

        # 状态行
        row += 2
        self.status_var = tk.StringVar(value=L("status_please_load"))
        ttk.Label(main, textvariable=self.status_var, foreground="blue").grid(
            row=row, column=0, columnspan=6, sticky="w", pady=4)

        # 两个参数框架（有 spec / 无 spec），切换显示
        row += 1
        self.spec_frame = ttk.LabelFrame(main, text=L("frame_spec_params"), padding=6)
        self.diff_frame = ttk.LabelFrame(main, text=L("frame_diff_params"), padding=6)
        self.spec_frame.grid(row=row, column=0, columnspan=6, sticky="nsew", pady=4)
        self.diff_frame.grid(row=row, column=0, columnspan=6, sticky="nsew", pady=4)
        main.rowconfigure(row, weight=1)

        # 通用行（两个框架共用行号）
        self.tex_diffuse_var = tk.StringVar()
        self.tex_specular_var = tk.StringVar()
        self.tex_env_var = tk.StringVar()
        self.shadow_var = tk.StringVar(value="1.0")
        self.shader_d9 = [tk.StringVar(value="0") for _ in range(4)]
        self.shader_dwords_var = tk.StringVar(value="")

        self._build_texture_row(self.spec_frame, 0)      # rows 0-2: texDiffuse/Specular/Env
        self._build_texture_row(self.diff_frame, 0)      # row 0: texDiffuse
        self._build_common_rows(self.spec_frame, 3)      # rows 3-5
        self._build_common_rows(self.diff_frame, 1)      # rows 1-3

        # 有 spec 专属 float4 行
        self.spec_float_rows = {}
        self._build_float4_row(self.spec_frame, self.spec_float_rows, "cLuminosity", 6)
        self._build_float4_row(self.spec_frame, self.spec_float_rows, "cDiffuse", 7)
        self._build_float4_row(self.spec_frame, self.spec_float_rows, "cSpecular", 8)
        self._build_float4_row(self.spec_frame, self.spec_float_rows, "cEnv", 9)

        # 无 spec 专属 float4 行（diff_frame 行号从 4 起）
        self.diff_float_rows = {}
        self._build_float4_row(self.diff_frame, self.diff_float_rows, "cLuminosity", 4)
        self._build_float4_row(self.diff_frame, self.diff_float_rows, "cDiffuse", 5)

        # 保存按钮
        self.btn_save = ttk.Button(main, text=L("btn_save_as"), command=self._save)
        self.btn_save.grid(row=row + 1, column=4, columnspan=2, sticky="e", pady=8)

        self._on_shader_change()

    def _build_texture_row(self, frame: ttk.Frame, row: int):
        lbl = ttk.Label(frame, text=L("lbl_tex_diffuse"))
        lbl.grid(row=row, column=0, sticky="w", padx=4, pady=1)
        self._label_refs.append((lbl, "lbl_tex_diffuse"))
        ttk.Entry(frame, textvariable=self.tex_diffuse_var).grid(
            row=row, column=1, columnspan=4, sticky="we", padx=2)
        if frame is self.spec_frame:
            lbl = ttk.Label(frame, text=L("lbl_tex_specular"))
            lbl.grid(row=row + 1, column=0, sticky="w", padx=4, pady=1)
            self._label_refs.append((lbl, "lbl_tex_specular"))
            ttk.Entry(frame, textvariable=self.tex_specular_var).grid(
                row=row + 1, column=1, columnspan=4, sticky="we", padx=2)
            lbl = ttk.Label(frame, text=L("lbl_tex_env"))
            lbl.grid(row=row + 2, column=0, sticky="w", padx=4, pady=1)
            self._label_refs.append((lbl, "lbl_tex_env"))
            ttk.Entry(frame, textvariable=self.tex_env_var).grid(
                row=row + 2, column=1, columnspan=4, sticky="we", padx=2)

    def _build_common_rows(self, frame: ttk.Frame, start_row: int):
        # fShadowTransp
        r = start_row
        lbl = ttk.Label(frame, text=L("lbl_shadow"))
        lbl.grid(row=r, column=0, sticky="w", padx=4, pady=1)
        self._label_refs.append((lbl, "lbl_shadow"))
        ttk.Entry(frame, textvariable=self.shadow_var, width=9).grid(
            row=r, column=1, sticky="w", padx=2)
        r += 1
        # shader blob DWORD 9-12
        lbl = ttk.Label(frame, text=L("lbl_dword9"))
        lbl.grid(row=r, column=0, sticky="w", padx=4, pady=1)
        self._label_refs.append((lbl, "lbl_dword9"))
        for i, var in enumerate(self.shader_d9):
            ent = ttk.Entry(frame, textvariable=var, width=9)
            ent.grid(row=r, column=1 + i, sticky="we", padx=2)
        r += 1
        lbl = ttk.Label(frame, text=L("lbl_dwords_ro"))
        lbl.grid(row=r, column=0, sticky="w", padx=4, pady=1)
        self._label_refs.append((lbl, "lbl_dwords_ro"))
        ttk.Label(frame, textvariable=self.shader_dwords_var, foreground="gray").grid(
            row=r, column=1, columnspan=4, sticky="w", padx=2)
        self._common_start = r

    def _build_float4_row(self, frame: ttk.Frame, store: dict, key: str, row: int):
        fr = Float4Row(frame, L(_FLOAT4_LABEL_KEYS[key]), key, row)
        store[key] = fr
        self._float_rows_all.append(fr)

    def _float_rows(self):
        """返回当前显示框架的 float4 行字典。"""
        return (self.spec_float_rows if self.shader_var.get() == SHADER_SPEC
                else self.diff_float_rows)

    def _apply_language(self):
        """语言切换：刷新所有可译文本（已加载数据不重译）。"""
        self.root.title(L("title_bms_edit"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_bms_file.configure(text=L("lbl_bms_file"))
        self.btn_browse.configure(text=L("btn_browse2"))
        self.btn_load.configure(text=L("btn_load"))
        self.lbl_shader_mode.configure(text=L("lbl_shader_mode"))
        self.spec_radio.configure(text=L("radio_spec"))
        self.diff_radio.configure(text=L("radio_diff"))
        self.spec_frame.configure(text=L("frame_spec_params"))
        self.diff_frame.configure(text=L("frame_diff_params"))
        for widget, key in self._label_refs:
            widget.configure(text=L(key))
        self.btn_save.configure(text=L("btn_save_as"))
        for fr in self._float_rows_all:
            fr.refresh_texts()
        self.status_var.set(L(self._status_key, **self._status_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    def _set_status(self, key: str, **kwargs):
        self._status_key = key
        self._status_args = kwargs
        self.status_var.set(L(key, **kwargs))

    # ── 交互 ────────────────────────────────────────────────────────

    def _browse(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bms_open_title"),
            filetypes=[(L("ft_bms"), "*.bms"), (L("all_files"), "*.*")])
        if path:
            self.file_var.set(path)

    def _on_shader_change(self):
        if self.shader_var.get() == SHADER_SPEC:
            self.spec_frame.tkraise()
            self.diff_frame.grid_remove()
            self.spec_frame.grid()
        else:
            self.diff_frame.tkraise()
            self.spec_frame.grid_remove()
            self.diff_frame.grid()

    def _load(self):
        path = self.file_var.get().strip()
        if not path:
            messagebox.showwarning(L("notice"), L("warn_no_file"))
            return
        try:
            self.mats = load_bms(path)
        except UnsupportedBmsError as e:
            messagebox.showerror(L("err_unsupported_title"), str(e))
            self.mats = None
            self._set_status("err_unsupported_title")
            return
        except Exception as e:
            messagebox.showerror(L("err_read_title"), L("err_read_body", e=e))
            self.mats = None
            self._set_status("err_read_title")
            return

        self.loaded_path = path
        b = self.mats.blocks[0]
        family = b.shader_family
        self.shader_var.set(SHADER_SPEC if family == "spec" else SHADER_DIFFUSE)
        self._on_shader_change()
        self._populate_from_block(b)

        count = self.mats.mat_count
        name = os.path.basename(path)
        self._set_status("status_loaded", name=name, count=count, shader=b.shader)

    def _populate_from_block(self, b):
        self.tex_diffuse_var.set(b.get_tex("texDiffuse"))
        self.tex_specular_var.set(b.get_tex("texSpecular"))
        self.tex_env_var.set(b.get_tex("texEnv"))
        self.shadow_var.set(f"{b.get_float('fShadowTransp', 1.0):.9g}")

        # 填充当前 shader 族的行（从文件读值）
        fr = self._float_rows()
        fr_lum = _DEF_LUM_SPEC if fr is self.spec_float_rows else _DEF_LUM_DIFF
        fr["cLuminosity"].set(b.get_floats4("cLuminosity", fr_lum))
        fr["cDiffuse"].set(b.get_floats4("cDiffuse", _DEF_DIFFUSE))
        if "cSpecular" in fr:
            fr["cSpecular"].set(b.get_floats4("cSpecular", _DEF_SPECULAR))
        if "cEnv" in fr:
            fr["cEnv"].set(b.get_floats4("cEnv", _DEF_ENV))

        # 另一族也填默认值，避免切换后显示 0 / 存出 0。
        other = (self.spec_float_rows if b.shader_family != "spec"
                 else self.diff_float_rows)
        other_lum = _DEF_LUM_SPEC if other is self.spec_float_rows else _DEF_LUM_DIFF
        other["cLuminosity"].set(other_lum)
        other["cDiffuse"].set(_DEF_DIFFUSE)
        if "cSpecular" in other:
            other["cSpecular"].set(_DEF_SPECULAR)
        if "cEnv" in other:
            other["cEnv"].set(_DEF_ENV)

        fl = get_shader_dword_floats(b.shader_params)
        for var, v in zip(self.shader_d9, fl):
            var.set(f"{v:.9g}")
        self.shader_dwords_var.set(" ".join(shader_dwords(b.shader_params)))

    def _save(self):
        if self.mats is None:
            messagebox.showwarning(L("notice"), L("warn_no_file"))
            return
        target_shader = self.shader_var.get()

        # 构建新的材质块（应用到所有材质块）
        try:
            tex_diffuse = self.tex_diffuse_var.get().strip()
            tex_specular = self.tex_specular_var.get().strip()
            tex_env = self.tex_env_var.get().strip() or _DEF_TEX_ENV
            shadow = float(self.shadow_var.get())
            d9 = tuple(float(var.get()) for var in self.shader_d9)

            fr = self._float_rows()
            c_lum = fr["cLuminosity"].get()
            c_diff = fr["cDiffuse"].get()
            c_spec = fr["cSpecular"].get() if "cSpecular" in fr else None
            c_env = fr["cEnv"].get() if "cEnv" in fr else None
        except ValueError:
            messagebox.showerror(L("input_error"), L("err_invalid_float"))
            return

        blocks = []
        target_family = "spec" if target_shader == SHADER_SPEC else "diffuse"
        for b in self.mats.blocks:
            # 同族（含别名 diffuse）保存时保留原 key，避免强改成 k_diffuse；
            # 仅跨族转换时用目标 shader key。
            if b.shader_family == target_family:
                key = b.shader
            else:
                key = target_shader
            nb = b.with_shader(key)
            nb.set("texDiffuse", tex_diffuse)
            # spec 模式 texSpecular 被清空时回退原文件值，避免写出空 type-6 路径。
            if target_shader == SHADER_SPEC and not tex_specular:
                tex_specular_eff = b.get_tex("texSpecular")
            else:
                tex_specular_eff = tex_specular
            nb.set("fShadowTransp", shadow)
            if target_shader == SHADER_SPEC:
                nb.set("texSpecular", tex_specular_eff)
                nb.set("texEnv", tex_env)
                nb.set("cLuminosity", c_lum)
                nb.set("cDiffuse", c_diff)
                nb.set("cSpecular", c_spec)
                nb.set("cEnv", c_env)
            else:
                nb.set("cLuminosity", c_lum)
                nb.set("cDiffuse", c_diff)
            nb.shader_params = set_shader_dword_floats(nb.shader_params, d9)
            blocks.append(nb)

        out_path = filedialog.asksaveasfilename(
            title=L("dlg_bms_save_title"), defaultextension=".bms",
            filetypes=[(L("ft_bms"), "*.bms"), (L("all_files"), "*.*")],
            initialfile=os.path.splitext(os.path.basename(self.loaded_path))[0] + "_edit.bms")
        if not out_path:
            return

        try:
            self.mats.save(out_path, blocks)
        except Exception as e:
            messagebox.showerror(L("err_save_title"), L("err_save_body", e=e))
            return

        self._set_status("status_saved", name=os.path.basename(out_path))
        messagebox.showinfo(L("info_done"), L("info_saved_body", path=out_path))


def main():
    root = tk.Tk()
    BmsEditApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
