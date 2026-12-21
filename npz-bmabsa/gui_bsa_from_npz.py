#!/usr/bin/env python3
"""NPZ → BSA 重定向 GUI（fbxnpz-bmabsa）。

两个模式（顶部标签页）：
  1. **单剪辑**：选目标模型 FBX/GLB + NPZ 文件 + 输出基础路径，运行本工具集内的
     npz_to_bsa.py（NPZ + 目标 FBX/GLB → BSA）。
  2. **集合级移植（一键，M4）**：选源模型（原生 BMA + 一个参考 BSA，或参考 NPZ）、
     剪辑集合（文件夹或文件列表）、目标模型（BMA/FBX/GLB）、输出文件夹、尺寸策略、
     可选映射/嫁接参数，按一次 Start 即跑完整个集合。集合只用一个 worker 子进程
     （不是每剪辑一个进程），主线程用 ``root.after`` 更新；可取消、可重试、可看报告／预览。

结果语义：**退出码 0 不代表成功**。集合结果按服务返回的 manifest 解析为
machine / visual / game 三个轴（passed / failed / needs_review / cancelled / not_run），
只有三轴全 passed 才是完成的移植；needs_review／not_run 绝不显示为成功。
映射的 needs_review 原因（例如沙魔像 slot 5/7 角色冲突）会在日志与报告窗口里列出。

子进程 UTF-8：子进程以 ``-X utf8`` + ``PYTHONIOENCODING=utf-8`` 启动并按 UTF-8 解码，
中文日志在 GUI 里可读（此前"子进程 GBK 输出按 UTF-8 errors=replace 解码"的乱码已修）。

三语（中文 / English / Русский）：顶部语言下拉框切换即时生效；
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

from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang  # noqa: E402

import gui_set_worker as W  # noqa: E402  (self-contained set worker/protocol)

GUI_DIR = os.path.dirname(os.path.abspath(__file__))

_STATE_I18N = {
    W.STATE_NOT_RUN: "state_not_run",
    W.STATE_PASSED: "state_passed",
    W.STATE_FAILED: "state_failed",
    W.STATE_NEEDS_REVIEW: "state_needs_review",
    W.STATE_CANCELLED: "state_needs_review",
}


def _state_label(state: str) -> str:
    return L(_STATE_I18N.get(state, "state_not_run"))


def _ensure_ext(name: str, ext: str) -> str:
    """确保输出名带指定扩展名（用户可输入带扩展名或不带）。"""
    base = name.strip()
    if base.lower().endswith(ext):
        return base
    return base + ext


class BsaRetargetApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("820x760")
        apply_font(root)

        # ── 单剪辑状态 ──────────────────────────────────────────────
        self.target_path = tk.StringVar()
        self.npz_path = tk.StringVar()
        self.out_base = tk.StringVar()
        self.game_scale = tk.StringVar(value="75")
        self.mapping_path = tk.StringVar()
        self.gen_bma = tk.BooleanVar(value=False)
        self._busy = False

        # ── 集合状态 ────────────────────────────────────────────────
        self.set_target = tk.StringVar()
        self.set_out_dir = tk.StringVar()
        self.set_run_id = tk.StringVar()
        self.set_src_bma = tk.StringVar()
        self.set_src_bsa = tk.StringVar()
        self.set_src_npz = tk.StringVar()
        self.set_clips_dir = tk.StringVar()
        self.set_clips_files_disp = tk.StringVar()
        self._set_clip_files = []
        self.set_size_policy = tk.StringVar(value="preserve")
        self.set_rest_scale = tk.StringVar()
        self.set_game_scale = tk.StringVar(value="75")
        self.set_up_axis = tk.StringVar(value="auto")
        self.set_mapping = tk.StringVar()
        self.set_graft = tk.StringVar()
        self.set_attach = tk.StringVar()
        self.set_part_off = [tk.StringVar() for _ in range(3)]
        self.set_part_rot = [tk.StringVar() for _ in range(3)]
        self.set_allow_no_part = tk.BooleanVar(value=False)
        self.set_visual = tk.StringVar(value="not_run")
        self.set_game = tk.StringVar(value="not_run")
        self.set_resume = tk.BooleanVar(value=False)
        self._set_busy = False
        self._set_cancel = None
        self._set_result = None
        self._set_clip_done = 0
        self._set_clip_total = 0

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda _code: self._apply_language())
        self._apply_language()

    # ── UI 构建 ─────────────────────────────────────────────────────

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)

        # 语言选择行（顶部）
        lang_row = ttk.Frame(outer)
        lang_row.grid(row=0, column=0, sticky="w", padx=4, pady=(0, 4))
        self.lang_label = ttk.Label(lang_row, text=L("lang_label"))
        self.lang_label.pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self.tab_single = ttk.Frame(self.notebook, padding=6)
        self.tab_set = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_single, text=L("tab_single"))
        self.notebook.add(self.tab_set, text=L("tab_set"))

        self._build_single_tab(self.tab_single)
        self._build_set_tab(self.tab_set)

        # 共享状态 + 日志
        bottom = ttk.Frame(outer)
        bottom.grid(row=2, column=0, sticky="nsew", pady=(6, 0))
        bottom.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(bottom, textvariable=self.status_var, foreground="blue").grid(
            row=0, column=0, sticky="w", padx=4)
        self.lbl_log = ttk.Label(bottom, text=L("lbl_log"))
        self.lbl_log.grid(row=1, column=0, sticky="w", padx=4, pady=(4, 0))
        self.log = scrolledtext.ScrolledText(bottom, height=14, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=2, column=0, sticky="nsew", padx=4, pady=2)
        bottom.rowconfigure(2, weight=1)
        outer.rowconfigure(2, weight=1)

    def _file_row(self, parent, row, label_attr, key, var, command):
        lbl = ttk.Label(parent, text=L(key))
        lbl.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(parent, textvariable=var).grid(row=row, column=1, sticky="we",
                                                 padx=2)
        btn = ttk.Button(parent, text=L("btn_pick"), command=command)
        btn.grid(row=row, column=2, padx=2)
        setattr(self, label_attr, lbl)
        setattr(self, label_attr + "_btn", btn)

    def _build_single_tab(self, main):
        main.columnconfigure(1, weight=1, minsize=200)

        self._file_row(main, 0, "lbl_target", "lbl_target", self.target_path,
                       self._pick_target)
        self._file_row(main, 1, "lbl_npz_file", "lbl_npz_file", self.npz_path,
                       self._pick_npz)
        self._file_row(main, 2, "lbl_out_base", "lbl_out_base", self.out_base,
                       self._pick_out)
        self.hint_out_base = ttk.Label(main, text=L("hint_out_base"),
                                       foreground="gray")
        self.hint_out_base.grid(row=3, column=0, columnspan=3, sticky="w",
                                padx=24, pady=(0, 2))

        self.lbl_game_scale = ttk.Label(main, text=L("lbl_game_scale"))
        self.lbl_game_scale.grid(row=4, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.game_scale, width=10).grid(
            row=4, column=1, sticky="w", padx=2)
        self.hint_game_scale = ttk.Label(main, text=L("hint_game_scale"),
                                         foreground="gray")
        self.hint_game_scale.grid(row=4, column=2, sticky="w", padx=2)

        self._file_row(main, 5, "lbl_mapping", "lbl_mapping", self.mapping_path,
                       self._pick_mapping)
        self.hint_mapping = ttk.Label(main, text=L("hint_mapping"),
                                      foreground="gray")
        self.hint_mapping.grid(row=6, column=0, columnspan=3, sticky="w",
                               padx=24, pady=(0, 2))

        opt_row = ttk.Frame(main)
        opt_row.grid(row=7, column=0, columnspan=3, sticky="w", padx=4, pady=2)
        self.chk_gen_bma = ttk.Checkbutton(opt_row, text=L("chk_gen_bma"),
                                           variable=self.gen_bma)
        self.chk_gen_bma.pack(side="left")
        self.hint_gen_bma = ttk.Label(main, text=L("hint_gen_bma"),
                                      foreground="gray")
        self.hint_gen_bma.grid(row=8, column=0, columnspan=3, sticky="w",
                               padx=24, pady=(0, 2))

        btn_row = ttk.Frame(main)
        btn_row.grid(row=9, column=0, columnspan=3, sticky="we", pady=6)
        self.convert_btn = ttk.Button(btn_row, text=L("btn_convert"),
                                      command=self._start_convert)
        self.convert_btn.pack(side="left", padx=2)

    def _build_set_tab(self, main):
        main.columnconfigure(1, weight=1, minsize=180)

        self._file_row(main, 0, "lbl_src_bma", "lbl_src_bma", self.set_src_bma,
                       self._pick_set_src_bma)
        self._file_row(main, 1, "lbl_src_bsa", "lbl_src_bsa", self.set_src_bsa,
                       self._pick_set_src_bsa)
        self._file_row(main, 2, "lbl_src_npz", "lbl_src_npz", self.set_src_npz,
                       self._pick_set_src_npz)
        self.hint_src_set = ttk.Label(main, text=L("hint_src_set"),
                                      foreground="gray")
        self.hint_src_set.grid(row=3, column=0, columnspan=3, sticky="w",
                               padx=24, pady=(0, 2))

        self._file_row(main, 4, "lbl_clips_dir", "lbl_clips_dir",
                       self.set_clips_dir, self._pick_set_clips_dir)
        self._file_row(main, 5, "lbl_clips_files", "lbl_clips_files",
                       self.set_clips_files_disp, self._pick_set_clips_files)
        self.set_clips_files_disp.set("")

        self._file_row(main, 6, "lbl_target_set", "lbl_target_set",
                       self.set_target, self._pick_set_target)
        self._file_row(main, 7, "lbl_out_dir", "lbl_out_dir", self.set_out_dir,
                       self._pick_set_out_dir)

        # 尺寸策略 + rest 缩放
        self.lbl_size_policy = ttk.Label(main, text=L("lbl_size_policy"))
        self.lbl_size_policy.grid(row=8, column=0, sticky="w", padx=4, pady=2)
        self.size_policy_combo = ttk.Combobox(
            main, state="readonly", width=24, textvariable=self.set_size_policy)
        self.size_policy_combo.grid(row=8, column=1, sticky="w", padx=2)
        self.size_policy_combo.bind("<<ComboboxSelected>>",
                                    lambda _e: self._sync_set_policy())
        self.lbl_rest_scale = ttk.Label(main, text=L("lbl_rest_scale"))
        self.lbl_rest_scale.grid(row=9, column=0, sticky="w", padx=4, pady=2)
        self.rest_scale_entry = ttk.Entry(main, textvariable=self.set_rest_scale,
                                          width=12)
        self.rest_scale_entry.grid(row=9, column=1, sticky="w", padx=2)
        self.hint_rest_scale = ttk.Label(main, text=L("hint_rest_scale"),
                                         foreground="gray")
        self.hint_rest_scale.grid(row=10, column=0, columnspan=3, sticky="w",
                                  padx=24, pady=(0, 2))

        # game-scale + up-axis
        self.lbl_set_game_scale = ttk.Label(main, text=L("lbl_game_scale"))
        self.lbl_set_game_scale.grid(row=11, column=0, sticky="w", padx=4, pady=2)
        gs_row = ttk.Frame(main)
        gs_row.grid(row=11, column=1, sticky="w", padx=2)
        ttk.Entry(gs_row, textvariable=self.set_game_scale, width=10).pack(
            side="left")
        self.lbl_up_axis = ttk.Label(gs_row, text=L("lbl_up_axis"))
        self.lbl_up_axis.pack(side="left", padx=(10, 2))
        self.up_axis_combo = ttk.Combobox(gs_row, state="readonly", width=7,
                                          textvariable=self.set_up_axis,
                                          values=list(W.UP_AXES))
        self.up_axis_combo.pack(side="left")

        self._file_row(main, 12, "lbl_mapping_set", "lbl_mapping_set",
                       self.set_mapping, self._pick_set_mapping)
        self._file_row(main, 13, "lbl_graft_json", "lbl_graft_json",
                       self.set_graft, self._pick_set_graft)
        self.lbl_attach_bone = ttk.Label(main, text=L("lbl_attach_bone"))
        self.lbl_attach_bone.grid(row=14, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.set_attach).grid(
            row=14, column=1, sticky="we", padx=2)

        # 部件偏移 / 旋转
        off_row = ttk.Frame(main)
        off_row.grid(row=15, column=0, columnspan=3, sticky="w", padx=4, pady=2)
        self.lbl_part_offset = ttk.Label(off_row, text=L("lbl_part_offset"))
        self.lbl_part_offset.pack(side="left")
        for v in self.set_part_off:
            ttk.Entry(off_row, textvariable=v, width=6).pack(side="left", padx=1)
        self.lbl_part_rotate = ttk.Label(off_row, text=L("lbl_part_rotate"))
        self.lbl_part_rotate.pack(side="left", padx=(10, 0))
        for v in self.set_part_rot:
            ttk.Entry(off_row, textvariable=v, width=6).pack(side="left", padx=1)
        self.chk_allow_no_part = ttk.Checkbutton(
            off_row, text=L("chk_allow_no_part"),
            variable=self.set_allow_no_part)
        self.chk_allow_no_part.pack(side="left", padx=(10, 0))

        # 视觉 / 游戏声明
        decl_row = ttk.Frame(main)
        decl_row.grid(row=16, column=0, columnspan=3, sticky="w", padx=4, pady=2)
        self.lbl_visual_state = ttk.Label(decl_row, text=L("lbl_visual_state"))
        self.lbl_visual_state.pack(side="left")
        self.visual_combo = ttk.Combobox(
            decl_row, state="readonly", width=14, textvariable=self.set_visual,
            values=list(W.DECLARABLE_STATES))
        self.visual_combo.pack(side="left", padx=(2, 10))
        self.lbl_game_state = ttk.Label(decl_row, text=L("lbl_game_state"))
        self.lbl_game_state.pack(side="left")
        self.game_combo = ttk.Combobox(
            decl_row, state="readonly", width=14, textvariable=self.set_game,
            values=list(W.DECLARABLE_STATES))
        self.game_combo.pack(side="left", padx=2)

        # run id + resume
        run_row = ttk.Frame(main)
        run_row.grid(row=17, column=0, columnspan=3, sticky="w", padx=4, pady=2)
        self.lbl_run_id = ttk.Label(run_row, text=L("lbl_run_id"))
        self.lbl_run_id.pack(side="left")
        ttk.Entry(run_row, textvariable=self.set_run_id, width=24).pack(
            side="left", padx=(2, 10))
        self.chk_resume = ttk.Checkbutton(run_row, text=L("chk_resume"),
                                          variable=self.set_resume)
        self.chk_resume.pack(side="left")

        # 动作按钮
        act_row = ttk.Frame(main)
        act_row.grid(row=18, column=0, columnspan=3, sticky="we", pady=6)
        self.btn_start_set = ttk.Button(act_row, text=L("btn_start_set"),
                                        command=self._start_set)
        self.btn_start_set.pack(side="left", padx=2)
        self.btn_cancel = ttk.Button(act_row, text=L("btn_cancel"),
                                     command=self._cancel_set, state="disabled")
        self.btn_cancel.pack(side="left", padx=2)
        self.btn_report = ttk.Button(act_row, text=L("btn_report"),
                                     command=self._open_report, state="disabled")
        self.btn_report.pack(side="left", padx=2)
        self.btn_preview = ttk.Button(act_row, text=L("btn_preview"),
                                      command=self._open_preview, state="disabled")
        self.btn_preview.pack(side="left", padx=2)
        self.set_progress = ttk.Progressbar(act_row, mode="determinate",
                                            length=180)
        self.set_progress.pack(side="left", padx=8)

        self.set_result_var = tk.StringVar(value="")
        self.set_result_label = ttk.Label(main, textvariable=self.set_result_var,
                                          foreground="darkgreen", justify="left")
        self.set_result_label.grid(row=19, column=0, columnspan=3, sticky="w",
                                   padx=4, pady=(0, 2))

        self._sync_set_policy()

    # ── 语言切换 ────────────────────────────────────────────────────

    def _apply_language(self):
        self.root.title(L("title_bsa"))
        self.notebook.tab(0, text=L("tab_single"))
        self.notebook.tab(1, text=L("tab_set"))
        self.lang_label.configure(text=L("lang_label"))
        for name in ("lbl_target", "lbl_npz_file", "lbl_out_base", "lbl_mapping",
                     "lbl_src_bma", "lbl_src_bsa", "lbl_src_npz", "lbl_clips_dir",
                     "lbl_clips_files", "lbl_target_set", "lbl_out_dir",
                     "lbl_graft_json"):
            getattr(self, name).configure(text=L(name))
        for name in ("lbl_target_btn", "lbl_npz_file_btn", "lbl_out_base_btn",
                     "lbl_mapping_btn", "lbl_src_bma_btn", "lbl_src_bsa_btn",
                     "lbl_src_npz_btn", "lbl_clips_dir_btn",
                     "lbl_clips_files_btn", "lbl_target_set_btn",
                     "lbl_out_dir_btn", "lbl_mapping_set_btn",
                     "lbl_graft_json_btn"):
            getattr(self, name).configure(text=L("btn_pick"))
        self.hint_out_base.configure(text=L("hint_out_base"))
        self.lbl_game_scale.configure(text=L("lbl_game_scale"))
        self.hint_game_scale.configure(text=L("hint_game_scale"))
        self.hint_mapping.configure(text=L("hint_mapping"))
        self.chk_gen_bma.configure(text=L("chk_gen_bma"))
        self.hint_gen_bma.configure(text=L("hint_gen_bma"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.hint_src_set.configure(text=L("hint_src_set"))
        self.lbl_size_policy.configure(text=L("lbl_size_policy"))
        self.lbl_rest_scale.configure(text=L("lbl_rest_scale"))
        self.rest_scale_entry.configure(state="normal")
        self.hint_rest_scale.configure(text=L("hint_rest_scale"))
        self.lbl_set_game_scale.configure(text=L("lbl_game_scale"))
        self.lbl_up_axis.configure(text=L("lbl_up_axis"))
        self.lbl_attach_bone.configure(text=L("lbl_attach_bone"))
        self.lbl_part_offset.configure(text=L("lbl_part_offset"))
        self.lbl_part_rotate.configure(text=L("lbl_part_rotate"))
        self.chk_allow_no_part.configure(text=L("chk_allow_no_part"))
        self.lbl_visual_state.configure(text=L("lbl_visual_state"))
        self.lbl_game_state.configure(text=L("lbl_game_state"))
        self.lbl_run_id.configure(text=L("lbl_run_id"))
        self.chk_resume.configure(text=L("chk_resume"))
        self.btn_start_set.configure(text=L("btn_start_set"))
        self.btn_cancel.configure(text=L("btn_cancel"))
        self.btn_report.configure(text=L("btn_report"))
        self.btn_preview.configure(text=L("btn_preview"))
        self.lbl_log.configure(text=L("lbl_log"))
        # 尺寸策略下拉框内容随语言刷新（保留当前选择）
        cur = self.set_size_policy.get()
        self.size_policy_combo["values"] = [L("size_preserve"),
                                            L("size_match_source")]
        self.set_size_policy.set(cur if cur in ("preserve", "match-source")
                                 else "preserve")
        self._refresh_policy_combo_text()
        self.status_var.set(L(self._status_key, **self._status_args))

    def _refresh_policy_combo_text(self):
        idx = 0 if self.set_size_policy.get() == "preserve" else 1
        self.size_policy_combo.current(idx)

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    def _sync_set_policy(self):
        # 下拉框索引 ↔ 内部值（不同语言下文本不同，值始终是 preserve/match-source）
        idx = self.size_policy_combo.current()
        self.set_size_policy.set("preserve" if idx == 0 else "match-source")
        match = self.set_size_policy.get() == "match-source"
        self.rest_scale_entry.configure(state="normal" if match else "disabled")

    # ── 文件选择（单剪辑） ──────────────────────────────────────────

    def _pick_target(self):
        path = filedialog.askopenfilename(
            title=L("dlg_target_title"),
            filetypes=[(L("ft_fbxglb"), "*.fbx *.glb"), (L("all_files"), "*.*")])
        if path:
            self.target_path.set(path)
            base = os.path.splitext(os.path.basename(path))[0]
            self.out_base.set(os.path.join(os.path.dirname(path), base))

    def _pick_npz(self):
        path = filedialog.askopenfilename(
            title=L("dlg_npz_title"),
            filetypes=[(L("ft_npz"), "*.npz"), (L("all_files"), "*.*")])
        if path:
            self.npz_path.set(path)

    def _pick_mapping(self):
        path = filedialog.askopenfilename(
            title=L("dlg_map_title"),
            filetypes=[(L("ft_json"), "*.json"), (L("all_files"), "*.*")])
        if path:
            self.mapping_path.set(path)

    def _pick_out(self):
        path = filedialog.asksaveasfilename(
            title=L("dlg_out_npz_title"),
            defaultextension=".bsa",
            filetypes=[(L("ft_bsa"), "*.bsa"), (L("all_files"), "*.*")])
        if path:
            self.out_base.set(os.path.splitext(path)[0])

    # ── 文件选择（集合） ────────────────────────────────────────────

    def _pick_set_src_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_src_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.set_src_bma.set(path)

    def _pick_set_src_bsa(self):
        path = filedialog.askopenfilename(
            title=L("dlg_src_bsa_title"),
            filetypes=[(L("ft_bsa"), "*.bsa"), (L("all_files"), "*.*")])
        if path:
            self.set_src_bsa.set(path)

    def _pick_set_src_npz(self):
        path = filedialog.askopenfilename(
            title=L("dlg_src_npz_title"),
            filetypes=[(L("ft_npz"), "*.npz"), (L("all_files"), "*.*")])
        if path:
            self.set_src_npz.set(path)

    def _pick_set_clips_dir(self):
        path = filedialog.askdirectory(title=L("dlg_clips_dir_title"))
        if path:
            self.set_clips_dir.set(path)

    def _pick_set_clips_files(self):
        paths = filedialog.askopenfilenames(
            title=L("dlg_clips_files_title"),
            filetypes=[(L("ft_npz"), "*.npz"), (L("all_files"), "*.*")])
        if paths:
            self._set_clip_files = [str(p) for p in paths]
            self.set_clips_files_disp.set(
                f"{len(self._set_clip_files)} file(s): "
                + ", ".join(os.path.basename(p) for p in self._set_clip_files[:3])
                + (" ..." if len(self._set_clip_files) > 3 else ""))

    def _pick_set_target(self):
        path = filedialog.askopenfilename(
            title=L("dlg_set_target_title"),
            filetypes=[(L("ft_bma_fbx_glb"), "*.bma *.fbx *.glb"),
                       (L("all_files"), "*.*")])
        if path:
            self.set_target.set(path)

    def _pick_set_out_dir(self):
        path = filedialog.askdirectory(title=L("dlg_outdir_title"))
        if path:
            self.set_out_dir.set(path)

    def _pick_set_mapping(self):
        path = filedialog.askopenfilename(
            title=L("dlg_map_title"),
            filetypes=[(L("ft_json"), "*.json"), (L("all_files"), "*.*")])
        if path:
            self.set_mapping.set(path)

    def _pick_set_graft(self):
        path = filedialog.askopenfilename(
            title=L("dlg_graft_title"),
            filetypes=[(L("ft_json"), "*.json"), (L("all_files"), "*.*")])
        if path:
            self.set_graft.set(path)

    # ── 日志 / 状态（共享） ─────────────────────────────────────────

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, key: str, **kwargs):
        self._status_key = key
        self._status_args = kwargs
        self.status_var.set(L(key, **kwargs))

    def _ui(self, fn):
        self.root.after(0, fn)

    # ── 单剪辑转换 ──────────────────────────────────────────────────

    def _start_convert(self):
        if self._busy:
            return
        target = self.target_path.get().strip()
        npz = self.npz_path.get().strip()
        out_base = self.out_base.get().strip()
        mapping = self.mapping_path.get().strip()
        try:
            gs = float(self.game_scale.get().strip())
        except ValueError:
            messagebox.showerror(L("input_error"), L("err_gs_nan"))
            return

        if not target:
            messagebox.showwarning(L("notice"), L("warn_no_target"))
            return
        if not npz:
            messagebox.showwarning(L("notice"), L("warn_no_npz"))
            return
        if not out_base:
            messagebox.showwarning(L("notice"), L("warn_no_out"))
            return

        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_convert", npz=npz, target=target))
        self._log(L("log_gs", gs=gs))
        if self.gen_bma.get():
            self._log(L("log_bma_checked"))

        threading.Thread(target=self._worker,
                         args=(npz, target, out_base, mapping, gs,
                               bool(self.gen_bma.get())),
                         daemon=True).start()

    def _worker(self, npz, target, out_base, mapping, gs, gen_bma):
        """后台线程：先重定向 BSA，再（可选）生成 BMA，回主线程更新状态。"""
        try:
            self._ui(lambda: self._set_status("status_convert_bsa"))
            bsa_out = os.path.join(
                os.path.dirname(os.path.abspath(out_base)),
                os.path.basename(_ensure_ext(out_base, ".bsa")))
            cmd = [os.path.join(GUI_DIR, "npz_to_bsa.py"), npz,
                   "--target", target, "--out", bsa_out,
                   "--game-scale", str(gs)]
            if mapping:
                cmd += ["--mapping", mapping]
            code, log = self._run_pipeline(cmd)
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_bsa_fail", code=code, log=log)))
                return
            # 单剪辑 CLI 打印 [ok] / [needs_review]（退出码恒 0）：不得把
            # needs_review 显示为成功。
            needs_review = "[needs_review]" in log

            if gen_bma:
                ext = os.path.splitext(target)[1].lower()
                if ext == ".fbx":
                    bma_script = "fbx_to_bma.py"
                elif ext == ".glb":
                    bma_script = "glb_to_bma.py"
                else:
                    self._ui(lambda ext=ext: self._fail(
                        L("err_bma_fail", code=-1, log=(
                            "Unsupported target for BMA: " + ext))))
                    return
                self._ui(lambda: self._set_status("status_convert_bma"))
                bma_out = os.path.join(
                    os.path.dirname(os.path.abspath(out_base)),
                    os.path.basename(_ensure_ext(out_base, ".bma")))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, bma_script), target, bma_out,
                     "--game-scale", str(gs)])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_bma_fail", code=code, log=log)))
                    return
                if needs_review:
                    self._ui(lambda bsa=bsa_out, bma=bma_out: self._set_status(
                        "status_set_needs_review"))
                else:
                    self._ui(lambda bsa=bsa_out, bma=bma_out: self._set_status(
                        "status_done_both", bsa=os.path.basename(bsa),
                        bma=os.path.basename(bma)))
            elif needs_review:
                self._ui(lambda: self._set_status("status_set_needs_review"))
            else:
                self._ui(lambda bsa=bsa_out: self._set_status(
                    "status_done_bsa", bsa=os.path.basename(bsa)))
            self._ui(lambda: self._log(L("log_all_done_convert")))
        except Exception as e:
            self._ui(lambda e=e: self._fail(L("err_exception", e=e)))
        finally:
            self._ui(lambda: self.convert_btn.configure(state="normal"))
            self._busy = False

    def _run_pipeline(self, cmd) -> tuple:
        """运行 gui/ 内 pipeline 脚本，返回 (exit_code, 输出文本)。

        子进程强制 UTF-8（``-X utf8`` + ``PYTHONIOENCODING=utf-8``）并按 UTF-8
        解码：此前子进程按 GBK 输出、GUI 按 UTF-8 errors=replace 解码导致中文乱码。
        """
        try:
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(
                [sys.executable, "-X", "utf8"] + cmd,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", cwd=GUI_DIR, timeout=3600, env=env)
        except subprocess.TimeoutExpired:
            return -1, L("err_timeout")
        except FileNotFoundError as e:
            return -1, L("err_no_python", e=e)
        text = result.stdout
        if result.stderr:
            text += "\n[stderr]\n" + result.stderr
        return result.returncode, text.strip()

    def _fail(self, msg: str):
        self._log(msg)
        self._set_status("status_fail")
        messagebox.showerror(L("err_convert_fail_title"), msg)

    # ── 集合运行 ────────────────────────────────────────────────────

    def _parse_float(self, var):
        text = var.get().strip()
        if not text:
            return None
        return float(text)

    def _build_set_request(self) -> W.SetRequest:
        part_off = [v.get().strip() for v in self.set_part_off]
        part_rot = [v.get().strip() for v in self.set_part_rot]
        req = W.SetRequest(
            target=self.set_target.get().strip(),
            out_dir=self.set_out_dir.get().strip(),
            run_id=self.set_run_id.get().strip(),
            source_reference=self.set_src_npz.get().strip(),
            source_bma=self.set_src_bma.get().strip(),
            source_bsa=self.set_src_bsa.get().strip(),
            clips_dir=self.set_clips_dir.get().strip(),
            clip_files=list(self._set_clip_files),
            size_policy=self.set_size_policy.get().strip() or "preserve",
            rest_scale=self._parse_float(self.set_rest_scale),
            game_scale=self._parse_float(self.set_game_scale) or 75.0,
            up_axis=self.set_up_axis.get().strip() or "auto",
            mapping=self.set_mapping.get().strip(),
            graft_json=self.set_graft.get().strip(),
            attach_bone=self.set_attach.get().strip(),
            part_offset=([float(x) for x in part_off] if all(part_off) and part_off else None),
            part_rotate=([float(x) for x in part_rot] if all(part_rot) and part_rot else None),
            allow_no_part=bool(self.set_allow_no_part.get()),
            visual_state=self.set_visual.get().strip() or "not_run",
            game_state=self.set_game.get().strip() or "not_run",
            resume=bool(self.set_resume.get()),
        )
        return req

    def _count_clips(self) -> int:
        if self._set_clip_files:
            return len(self._set_clip_files)
        d = self.set_clips_dir.get().strip()
        if d and os.path.isdir(d):
            try:
                return len([n for n in os.listdir(d)
                            if n.lower().endswith(".npz")])
            except OSError:
                return 0
        return 0

    def _start_set(self):
        if self._set_busy:
            return
        try:
            req = self._build_set_request()
        except ValueError as e:
            messagebox.showerror(L("input_error"), L("err_set_request", e=e))
            return
        # 友好预检（权威校验仍在 worker 的 SetRequest.validate）
        if not req.target:
            messagebox.showwarning(L("notice"), L("warn_no_target_any"))
            return
        if not req.out_dir or not os.path.isdir(req.out_dir):
            messagebox.showwarning(L("notice"),
                                   L("warn_no_outdir") if not req.out_dir
                                   else L("warn_outdir_missing"))
            return
        if not (req.source_reference or (req.source_bma and req.source_bsa)):
            messagebox.showwarning(L("notice"), L("warn_no_source"))
            return
        if not (req.clips_dir or req.clip_files):
            messagebox.showwarning(L("notice"), L("warn_no_clips"))
            return
        if req.size_policy == "match-source" and not (req.rest_scale and
                                                      req.rest_scale > 0):
            messagebox.showwarning(L("notice"), L("warn_bad_rest_scale"))
            return
        try:
            req.validate()
        except W.SetRequestError as e:
            messagebox.showerror(L("input_error"), L("err_set_request", e=e))
            return

        self._set_busy = True
        self._set_result = None
        self._set_clip_done = 0
        self._set_clip_total = self._count_clips()
        self.set_progress.configure(maximum=max(1, self._set_clip_total),
                                    value=0)
        self._set_cancel = threading.Event()
        self.btn_start_set.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.btn_report.configure(state="disabled")
        self.btn_preview.configure(state="disabled")
        self.set_result_var.set("")
        self._log("=" * 60)
        self._log(L("log_set_start", target=req.target, out=req.out_dir))
        self._set_status("status_set_running")
        threading.Thread(target=self._set_worker, args=(req,), daemon=True).start()

    def _set_worker(self, req: W.SetRequest):
        try:
            result = W.run_set(req, on_event=self._on_set_event,
                               cancel=self._set_cancel)
        except W.SetRequestError as e:
            self._ui(lambda e=e: self._set_request_failed(L("err_set_request", e=e)))
            return
        except Exception as e:  # noqa: BLE001 - the UI must report, not crash
            self._ui(lambda e=e: self._set_request_failed(
                L("err_set_exception", e=e)))
            return
        self._ui(lambda r=result: self._on_set_done(r))

    def _on_set_event(self, event):
        # 事件来自 worker 线程 → 主线程
        self._ui(lambda ev=event: self._handle_set_event(ev))

    def _handle_set_event(self, ev):
        typ = ev.get("type")
        if typ == "log":
            self._log(str(ev.get("text", "")))
        elif typ == "stage":
            self._log(f"[stage] {ev.get('stage')}: {ev.get('detail')}")
            if ev.get("stage") == "export_reference":
                self._set_status("status_set_export_ref")
                self._log(L("log_set_source_ref",
                            npz=os.path.basename(str(ev.get("detail", "")))))
        elif typ == "clip":
            self._set_clip_done += 1
            self.set_progress.configure(value=min(self._set_clip_done,
                                                  self._set_clip_total))
            self._log(L("log_set_clip", key=ev.get("key"),
                        state=_state_label(str(ev.get("state")))))
        elif typ == "error":
            self._log(f"[error] {ev.get('detail')}")
        # "request"/"state"/"done" 由 _on_set_done 统一呈现

    def _set_request_failed(self, msg):
        self._log(msg)
        self._set_status("status_set_failed")
        self._finish_set_controls()
        messagebox.showerror(L("err_convert_fail_title"), msg)

    def _finish_set_controls(self):
        self._set_busy = False
        self._set_cancel = None
        self.btn_start_set.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.btn_preview.configure(
            state="normal" if (self._set_result and self._set_result.manifest_found)
            else "disabled")
        self.btn_report.configure(
            state="normal" if (self._set_result
                               and os.path.isfile(self._set_result.report_path))
            else "disabled")

    def _on_set_done(self, result: W.SetRunResult):
        self._set_result = result
        self.set_progress.configure(value=self._set_clip_total)
        self._log(L("log_set_result", line=result.summary_line()))

        # 假成功防护：退出码 0 但 manifest 未通过 → 明确报错，绝不显示成功。
        if result.exit_code == 0 and not result.is_completed_success():
            reason = result.error or (result.consistency_notes[0]
                                      if result.consistency_notes
                                      else result.overall_state)
            self._log(L("log_set_false_success", reason=reason))

        if result.cancelled:
            self._set_status("status_set_cancelled")
            self._log(L("log_set_cancelled"))
        elif result.is_completed_success():
            self._set_status("status_set_done_ok")
        elif result.is_machine_validated():
            self._set_status("status_set_done_machine")
        elif result.overall_state == W.STATE_FAILED:
            self._set_status("status_set_failed")
        elif result.overall_state == W.STATE_NEEDS_REVIEW:
            self._set_status("status_set_needs_review")
        elif result.manifest_found:
            self._set_status("status_set_needs_review")
        else:
            self._set_status("status_set_not_run")

        if result.needs_review_reasons:
            self._log(L("log_set_reasons"))
            for reason in result.needs_review_reasons:
                self._log(L("log_set_reason_item", reason=reason))

        self.set_result_var.set(self._result_panel_text(result))
        self._finish_set_controls()
        if result.run_dir:
            self._log(f"[info] run dir: {result.run_dir}")

    def _result_panel_text(self, result: W.SetRunResult) -> str:
        a = result.axes
        lines = [
            L("preview_axes", machine=_state_label(a.get("machine", "not_run")),
              visual=_state_label(a.get("visual", "not_run")),
              game=_state_label(a.get("game", "not_run"))),
            L("preview_overall", overall=_state_label(result.overall_state),
              success=L("preview_ok") if result.is_completed_success()
              else L("preview_no")),
            L("preview_published", published=L("preview_ok") if result.published
              else L("preview_no")),
            L("preview_visual_not_run"),
        ]
        if result.needs_review_reasons:
            lines.append(L("preview_reasons"))
            lines.extend("  - " + r for r in result.needs_review_reasons[:8])
        return "\n".join(lines)

    def _cancel_set(self):
        if not self._set_busy or self._set_cancel is None:
            return
        self._set_status("status_set_cancelling")
        self._set_cancel.set()

    # ── 报告 / 预览 ─────────────────────────────────────────────────

    def _open_report(self):
        if not (self._set_result and os.path.isfile(self._set_result.report_path)):
            return
        self._open_path(self._set_result.report_path)

    def _open_path(self, path: str):
        try:
            os.startfile(path)  # noqa: S606 - Windows shell open
        except AttributeError:
            subprocess.Popen(["xdg-open", path])
        except OSError as e:
            messagebox.showerror(L("err_convert_fail_title"), str(e))

    def _open_preview(self):
        if self._set_result is None:
            return
        result = self._set_result
        target_bma = (result.decisions.get("target_bma")
                      or self.set_target.get().strip())
        preview = W.build_preview(result, target_bma=target_bma)

        win = tk.Toplevel(self.root)
        win.title(L("preview_title", run=os.path.basename(result.run_dir) or "-"))
        win.geometry("760x560")
        frame = ttk.Frame(win, padding=8)
        frame.pack(fill="both", expand=True)
        text = scrolledtext.ScrolledText(frame, wrap="none",
                                         font=("Consolas", 9))
        text.pack(fill="both", expand=True)

        lines = []
        if not preview.available:
            lines.append(L("preview_unavailable"))
        else:
            lines.append(L("preview_overall",
                           overall=_state_label(result.overall_state),
                           success=L("preview_ok")
                           if result.is_completed_success() else L("preview_no")))
            lines.append(L("preview_axes",
                           machine=_state_label(result.axes.get("machine")),
                           visual=_state_label(result.axes.get("visual")),
                           game=_state_label(result.axes.get("game"))))
            lines.append(L("preview_published",
                           published=L("preview_ok") if result.published
                           else L("preview_no")))
            lines.append("")
            lines.append(L("preview_visual_not_run"))
            lines.append(L("preview_worst", clip=preview.worst_clip or "-",
                           frame=preview.worst_frame if preview.worst_frame is not None
                           else "-",
                           region=preview.worst_region or "-",
                           bone=preview.worst_bone if preview.worst_bone is not None
                           else "-"))
            if preview.numeric_probe:
                lines.append(L("preview_probe",
                               text=json_compact(preview.numeric_probe)))
            else:
                lines.append(L("preview_probe_none",
                               detail="no published/staged output + native BMA"))
            lines.append("")
            lines.append(f"{L('preview_clip_col'):<16}{L('preview_state_col'):<16}"
                         f"{L('preview_detail_col')}")
            for key, state, detail in preview.rows:
                lines.append(f"{key:<16}{_state_label(state):<16}{detail}")
            lines.append("")
            if result.needs_review_reasons:
                lines.append(L("preview_reasons"))
                lines.extend("  - " + r for r in result.needs_review_reasons)
                lines.append("")
            lines.append(L("preview_report", path=result.report_path))
            lines.append(L("preview_manifest", path=result.manifest_path))
            lines.append(L("preview_note", note=preview.note))
        text.insert("end", "\n".join(lines) + "\n")
        text.configure(state="disabled")

        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x", pady=4)
        ttk.Button(btn_row, text=L("btn_report"),
                   command=self._open_report).pack(side="left", padx=2)
        ttk.Button(btn_row, text=L("btn_open_folder"),
                   command=lambda: self._open_path(result.out_dir)
                   if os.path.isdir(result.out_dir) else None).pack(
                       side="left", padx=2)
        ttk.Button(btn_row, text=L("btn_close"),
                   command=win.destroy).pack(side="right", padx=2)


def json_compact(obj) -> str:
    import json
    try:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(obj)


def main():
    root = tk.Tk()
    BsaRetargetApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
