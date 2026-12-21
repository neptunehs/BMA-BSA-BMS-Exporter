#!/usr/bin/env python3
"""
FBX → BMA/BSA 转换 GUI（GUI 1）。

选择一个作为 BMA 的 FBX + 多选作为 BSA 的 FBX，各自可改名（默认 FBX 文件名），
选一次输出文件夹，BMA 与全部 BSA 一起存进去。

转换用 subprocess 调 lib/ 内的 fbx_to_bma.py / fbx_to_bsa.py（独立进程），
捕获 stdout/stderr 显示错误。输出重名直接覆盖不提示。
转换在后台线程执行，完成后回主线程更新状态。

高级选项：模型朝上轴、材质回退/合并、身体分区开关、自动缩放（用参考 BMA
的头高代替手填 game-scale）、地面对齐，以及 bma-viewer 导出的 graft JSON
部件嫁接（可指定部件来源 BMA、挂载骨骼和 XYZ 微调）。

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
        root.geometry("820x900")
        apply_font(root)

        self.bma_fbx = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.game_scale = tk.StringVar(value="75")
        self.gen_cms = tk.BooleanVar(value=False)
        self.up_axis = tk.StringVar(value="auto")
        self.merge_materials = tk.BooleanVar(value=False)
        self.no_partition = tk.BooleanVar(value=False)
        self.pbr_policy = tk.StringVar(value="auto")
        self.two_sided = tk.StringVar(value="auto")
        self.auto_scale = tk.StringVar(value="")
        self.auto_scale_factor = tk.StringVar(value="1.0")
        self.ground_y = tk.StringVar(value="")
        self.graft_json = tk.StringVar(value="")
        self.part_bma = tk.StringVar(value="")
        self.attach_bone = tk.StringVar(value="")
        self.part_offset = [tk.StringVar(value="0") for _ in range(3)]
        self.part_rotate = [tk.StringVar(value="0") for _ in range(3)]
        self.allow_no_part = tk.BooleanVar(value=False)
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

        # ── 高级选项 ───────────────────────────────────────────────
        row += 1
        self.adv_frame = ttk.LabelFrame(main, text=L("frame_advanced"), padding=4)
        self.adv_frame.grid(row=row, column=0, columnspan=3, sticky="we",
                            padx=4, pady=4)
        self.adv_frame.columnconfigure(1, weight=1)

        r = 0
        self.lbl_up_axis = ttk.Label(self.adv_frame, text=L("lbl_up_axis"))
        self.lbl_up_axis.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        self.up_axis_combo = ttk.Combobox(
            self.adv_frame, state="readonly", width=10,
            values=["auto", "x", "y", "z"])
        self.up_axis_combo.current(0)
        self.up_axis_combo.grid(row=r, column=1, sticky="w", padx=2)
        self.up_axis_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self.up_axis.set(self.up_axis_combo.get()))
        self.hint_up_axis = ttk.Label(self.adv_frame, text=L("hint_up_axis"),
                                      foreground="gray")
        self.hint_up_axis.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.chk_merge_materials = ttk.Checkbutton(
            self.adv_frame, text=L("chk_merge_materials"),
            variable=self.merge_materials)
        self.chk_merge_materials.grid(row=r, column=1, sticky="w", padx=2)

        r += 1
        self.chk_no_partition = ttk.Checkbutton(
            self.adv_frame, text=L("chk_no_partition"),
            variable=self.no_partition)
        self.chk_no_partition.grid(row=r, column=1, sticky="w", padx=2)
        self.hint_no_partition = ttk.Label(self.adv_frame,
                                           text=L("hint_no_partition"),
                                           foreground="gray")
        self.hint_no_partition.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_pbr_policy = ttk.Label(self.adv_frame, text=L("lbl_pbr_policy"))
        self.lbl_pbr_policy.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        self.pbr_policy_combo = ttk.Combobox(
            self.adv_frame, state="readonly", width=10,
            values=["auto", "normal", "spec", "diffuse"])
        self.pbr_policy_combo.current(0)
        self.pbr_policy_combo.grid(row=r, column=1, sticky="w", padx=2)
        self.pbr_policy_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self.pbr_policy.set(self.pbr_policy_combo.get()))
        self.hint_pbr_policy = ttk.Label(self.adv_frame,
                                         text=L("hint_pbr_policy"),
                                         foreground="gray")
        self.hint_pbr_policy.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_two_sided = ttk.Label(self.adv_frame, text=L("lbl_two_sided"))
        self.lbl_two_sided.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        self.two_sided_combo = ttk.Combobox(
            self.adv_frame, state="readonly", width=10,
            values=["auto", "on", "off"])
        self.two_sided_combo.current(0)
        self.two_sided_combo.grid(row=r, column=1, sticky="w", padx=2)
        self.two_sided_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self.two_sided.set(self.two_sided_combo.get()))
        self.hint_two_sided = ttk.Label(self.adv_frame,
                                        text=L("hint_two_sided"),
                                        foreground="gray")
        self.hint_two_sided.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_auto_scale = ttk.Label(self.adv_frame, text=L("lbl_auto_scale"))
        self.lbl_auto_scale.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.adv_frame, textvariable=self.auto_scale).grid(
            row=r, column=1, sticky="we", padx=2)
        self.btn_auto_scale = ttk.Button(
            self.adv_frame, text=L("btn_browse"), width=8,
            command=self._pick_auto_scale)
        self.btn_auto_scale.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_auto_scale_factor = ttk.Label(
            self.adv_frame, text=L("lbl_auto_scale_factor"))
        self.lbl_auto_scale_factor.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.adv_frame, textvariable=self.auto_scale_factor,
                  width=10).grid(row=r, column=1, sticky="w", padx=2)
        self.hint_auto_scale = ttk.Label(self.adv_frame,
                                         text=L("hint_auto_scale"),
                                         foreground="gray")
        self.hint_auto_scale.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_ground_y = ttk.Label(self.adv_frame, text=L("lbl_ground_y"))
        self.lbl_ground_y.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.adv_frame, textvariable=self.ground_y, width=10).grid(
            row=r, column=1, sticky="w", padx=2)
        self.hint_ground_y = ttk.Label(self.adv_frame, text=L("hint_ground_y"),
                                       foreground="gray")
        self.hint_ground_y.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.graft_frame = ttk.LabelFrame(self.adv_frame, text=L("frame_graft"),
                                          padding=4)
        self.graft_frame.grid(row=r, column=0, columnspan=3, sticky="we",
                              padx=2, pady=4)
        self.graft_frame.columnconfigure(1, weight=1)

        g = 0
        self.lbl_graft_json = ttk.Label(self.graft_frame,
                                        text=L("lbl_graft_json"))
        self.lbl_graft_json.grid(row=g, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.graft_frame, textvariable=self.graft_json).grid(
            row=g, column=1, sticky="we", padx=2)
        self.btn_graft_json = ttk.Button(
            self.graft_frame, text=L("btn_browse"), width=8,
            command=self._pick_graft_json)
        self.btn_graft_json.grid(row=g, column=2, sticky="w", padx=2)

        g += 1
        self.lbl_part_bma = ttk.Label(self.graft_frame, text=L("lbl_part_bma"))
        self.lbl_part_bma.grid(row=g, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.graft_frame, textvariable=self.part_bma).grid(
            row=g, column=1, sticky="we", padx=2)
        self.btn_part_bma = ttk.Button(
            self.graft_frame, text=L("btn_browse"), width=8,
            command=self._pick_part_bma)
        self.btn_part_bma.grid(row=g, column=2, sticky="w", padx=2)

        g += 1
        self.lbl_attach_bone = ttk.Label(self.graft_frame,
                                         text=L("lbl_attach_bone"))
        self.lbl_attach_bone.grid(row=g, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.graft_frame, textvariable=self.attach_bone, width=24).grid(
            row=g, column=1, sticky="w", padx=2)
        self.hint_attach_bone = ttk.Label(self.graft_frame,
                                          text=L("hint_attach_bone"),
                                          foreground="gray")
        self.hint_attach_bone.grid(row=g, column=2, sticky="w", padx=2)

        g += 1
        self.lbl_part_offset = ttk.Label(self.graft_frame,
                                         text=L("lbl_part_offset"))
        self.lbl_part_offset.grid(row=g, column=0, sticky="w", padx=4, pady=2)
        off_row = ttk.Frame(self.graft_frame)
        off_row.grid(row=g, column=1, sticky="w", padx=2)
        for i, var in enumerate(self.part_offset):
            ttk.Entry(off_row, textvariable=var, width=8).pack(side="left", padx=2)
        self.hint_part_transform = ttk.Label(
            self.graft_frame, text=L("hint_part_transform"), foreground="gray")
        self.hint_part_transform.grid(row=g, column=2, sticky="w", padx=2)

        g += 1
        self.lbl_part_rotate = ttk.Label(self.graft_frame,
                                         text=L("lbl_part_rotate"))
        self.lbl_part_rotate.grid(row=g, column=0, sticky="w", padx=4, pady=2)
        rot_row = ttk.Frame(self.graft_frame)
        rot_row.grid(row=g, column=1, sticky="w", padx=2)
        for var in self.part_rotate:
            ttk.Entry(rot_row, textvariable=var, width=8).pack(side="left", padx=2)

        g += 1
        self.chk_allow_no_part = ttk.Checkbutton(
            self.graft_frame, text=L("chk_allow_no_part"),
            variable=self.allow_no_part)
        self.chk_allow_no_part.grid(row=g, column=1, sticky="w", padx=2)
        self.hint_allow_no_part = ttk.Label(
            self.graft_frame, text=L("hint_allow_no_part"), foreground="gray")
        self.hint_allow_no_part.grid(row=g, column=2, sticky="w", padx=2)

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
        self.adv_frame.configure(text=L("frame_advanced"))
        self.lbl_up_axis.configure(text=L("lbl_up_axis"))
        self.hint_up_axis.configure(text=L("hint_up_axis"))
        self.chk_merge_materials.configure(text=L("chk_merge_materials"))
        self.chk_no_partition.configure(text=L("chk_no_partition"))
        self.hint_no_partition.configure(text=L("hint_no_partition"))
        self.lbl_pbr_policy.configure(text=L("lbl_pbr_policy"))
        self.hint_pbr_policy.configure(text=L("hint_pbr_policy"))
        self.lbl_two_sided.configure(text=L("lbl_two_sided"))
        self.hint_two_sided.configure(text=L("hint_two_sided"))
        self.lbl_auto_scale.configure(text=L("lbl_auto_scale"))
        self.btn_auto_scale.configure(text=L("btn_browse"))
        self.lbl_auto_scale_factor.configure(text=L("lbl_auto_scale_factor"))
        self.hint_auto_scale.configure(text=L("hint_auto_scale"))
        self.lbl_ground_y.configure(text=L("lbl_ground_y"))
        self.hint_ground_y.configure(text=L("hint_ground_y"))
        self.graft_frame.configure(text=L("frame_graft"))
        self.lbl_graft_json.configure(text=L("lbl_graft_json"))
        self.btn_graft_json.configure(text=L("btn_browse"))
        self.lbl_part_bma.configure(text=L("lbl_part_bma"))
        self.btn_part_bma.configure(text=L("btn_browse"))
        self.lbl_attach_bone.configure(text=L("lbl_attach_bone"))
        self.hint_attach_bone.configure(text=L("hint_attach_bone"))
        self.lbl_part_offset.configure(text=L("lbl_part_offset"))
        self.lbl_part_rotate.configure(text=L("lbl_part_rotate"))
        self.hint_part_transform.configure(text=L("hint_part_transform"))
        self.chk_allow_no_part.configure(text=L("chk_allow_no_part"))
        self.hint_allow_no_part.configure(text=L("hint_allow_no_part"))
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

    def _pick_auto_scale(self):
        path = filedialog.askopenfilename(
            title=L("dlg_auto_ref_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.auto_scale.set(path)

    def _pick_graft_json(self):
        path = filedialog.askopenfilename(
            title=L("dlg_graft_title"),
            filetypes=[(L("ft_json"), "*.json"), (L("all_files"), "*.*")])
        if path:
            self.graft_json.set(path)

    def _pick_part_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_part_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.part_bma.set(path)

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

        auto_scale = self.auto_scale.get().strip()
        gs = 75.0
        if not auto_scale:
            try:
                gs = float(self.game_scale.get().strip())
            except ValueError:
                messagebox.showerror(L("input_error"), L("err_gs_nan"))
                return
        if auto_scale and not os.path.isfile(auto_scale):
            messagebox.showwarning(L("notice"),
                                   L("warn_auto_ref_not_found", path=auto_scale))
            return
        try:
            auto_factor = float(self.auto_scale_factor.get().strip() or "1.0")
            if auto_factor <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(L("input_error"), L("err_invalid_float"))
            return
        ground_y = None
        if self.ground_y.get().strip():
            try:
                ground_y = float(self.ground_y.get().strip())
            except ValueError:
                messagebox.showerror(L("input_error"), L("err_invalid_float"))
                return
        part_offset = None
        part_rotate = None
        if self.graft_json.get().strip():
            try:
                part_offset = [float(v.get().strip() or "0")
                               for v in self.part_offset]
                part_rotate = [float(v.get().strip() or "0")
                               for v in self.part_rotate]
            except ValueError:
                messagebox.showerror(L("input_error"), L("err_invalid_float"))
                return
        if self.graft_json.get().strip() and \
                not os.path.isfile(self.graft_json.get().strip()):
            messagebox.showwarning(
                L("notice"), L("warn_graft_not_found",
                               path=self.graft_json.get().strip()))
            return

        opts = {
            "up_axis": self.up_axis.get() or "auto",
            "merge_materials": bool(self.merge_materials.get()),
            "no_partition": bool(self.no_partition.get()),
            "pbr_policy": self.pbr_policy.get() or "normal",
            "two_sided": self.two_sided.get() or "auto",
            "auto_scale": auto_scale,
            "auto_factor": auto_factor,
            "ground_y": ground_y,
            "graft_json": self.graft_json.get().strip(),
            "part_bma": self.part_bma.get().strip(),
            "attach_bone": self.attach_bone.get().strip(),
            "part_offset": part_offset,
            "part_rotate": part_rotate,
            "allow_no_part": bool(self.allow_no_part.get()),
        }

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
                               bool(self.gen_cms.get()), opts),
                         daemon=True).start()

    def _worker(self, bma_fbx, bma_name, anims, out_dir, gs, gen_cms, opts):
        """后台线程：逐项转换，回主线程更新状态。"""
        try:
            # Shared options. --auto-scale replaces --game-scale: the value is
            # derived from the reference BMA's head height instead.
            common = ["--up-axis", opts["up_axis"]]
            if opts["auto_scale"]:
                common += ["--auto-scale", opts["auto_scale"]]
            else:
                common += ["--game-scale", str(gs)]

            bma_args = list(common)
            if opts["merge_materials"]:
                bma_args.append("--no-multi-material")
            if opts["no_partition"]:
                bma_args.append("--no-partition")
            bma_args += ["--pbr-policy", opts["pbr_policy"]]
            bma_args += ["--two-sided", opts["two_sided"]]
            if opts["ground_y"] is not None:
                bma_args += ["--ground-y", str(opts["ground_y"])]
            if opts["graft_json"]:
                bma_args += ["--graft-json", opts["graft_json"]]
                if opts["part_bma"]:
                    bma_args += ["--part-bma", opts["part_bma"]]
                if opts["attach_bone"]:
                    bma_args += ["--attach-bone", opts["attach_bone"]]
                bma_args += ["--part-offset"] + [str(v) for v in
                                                 opts["part_offset"]]
                bma_args += ["--part-rotate"] + [str(v) for v in
                                                 opts["part_rotate"]]
                if opts["allow_no_part"]:
                    bma_args.append("--allow-no-part")

            # 1. BMA
            bma_out = os.path.join(out_dir, _ensure_ext(bma_name, ".bma"))
            self._ui(lambda: self._set_status("status_convert_bma"))
            code, log = self._run_pipeline(
                [os.path.join(GUI_DIR, "fbx_to_bma.py"),
                 bma_fbx, bma_out] + bma_args)
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_bma_fail", code=code, log=log)))
                return

            # 2. CMS 碰撞网格（可选，默认不生成）
            if gen_cms:
                # Collision geometry must use the same scale as the BMA.
                # With auto-scale that value is computed, not the manual field.
                cms_gs = gs
                if opts.get("auto_scale"):
                    try:
                        from auto_game_scale import (
                            compute_game_scale, source_head_y_from_bma)
                        cms_gs = compute_game_scale(
                            bma_fbx,
                            source_head_y_from_bma(opts["auto_scale"]),
                            opts.get("up_axis", "auto"))
                        self._ui(lambda cms_gs=cms_gs: self._log(
                            L("log_cms_scale", gs=cms_gs)))
                    except Exception as e:  # keep the CMS step usable
                        self._ui(lambda e=e: self._log(
                            L("warn_cms_scale", err=e)))
                if opts.get("ground_y") is not None:
                    self._ui(lambda: self._log(L("warn_cms_ground")))
                bma_base = os.path.splitext(os.path.basename(bma_out))[0]
                cms_out = os.path.join(out_dir, f"collision_{bma_base}.cms")
                self._ui(lambda: self._set_status("status_convert_cms"))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "fbx_to_cms.py"),
                     bma_fbx, "--output", cms_out, "--game-scale", str(cms_gs)])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_cms_fail", code=code, log=log)))
                    return

            # 3. BSA（每个动画用同一个 BMA 作 skeleton）
            bsa_args = list(common)
            if opts["auto_factor"] != 1.0:
                bsa_args += ["--auto-scale-factor", str(opts["auto_factor"])]
            for i, (fbx, name) in enumerate(anims):
                self._ui(lambda i=i, name=name, total=len(anims): self._set_status(
                    "status_convert_bsa", i=i + 1, total=total, name=name))
                bsa_out = os.path.join(out_dir, _ensure_ext(name, ".bsa"))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "fbx_to_bsa.py"),
                     fbx, bma_out, bsa_out] + bsa_args)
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
    ConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
