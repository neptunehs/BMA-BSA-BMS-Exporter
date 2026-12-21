#!/usr/bin/env python3
"""
GLB → BMA/BSA 转换 GUI（glb-bmabsa 子工具集）。

选一个 GLB + 输出名（默认 GLB 文件名）+ 输出文件夹。两个独立 game-scale：
mesh（默认 0.75）传给 glb_to_bma，anim（默认 75）传给 glb_to_bsa。
勾选"若 GLB 含动画则同时生成 BSA"（默认开）：先用 glb_reader.read_glb 探测
animations 数组，空则跳过 BSA 步（glb_to_bsa 对无动画 GLB 会硬报 duration=0）。
勾选"生成碰撞网格（.cms）"（默认不勾选）：用生成的 BMA 同目录输出
collision_<name>.cms（glb_to_cms.py，--game-scale 与 mesh 一致）。
勾选"恢复原版骨序（reorder）"（默认不勾选）+ 选择原版 BMA 基准文件：
glb_to_bma 追加 --reorder-to <基准>（写 BMA 后按原版骨序重排骨架 + group
bone_remap，使读回 BMA 可配原版 BSA；Blender 导出会重排 joints，不恢复则
骨序 ≠ 原版 → 按索引组合 bind×world 会动画扭曲）。BSA 步自动用重排后 BMA
作 skeleton。
勾选"导入材质参数（extras.gameMaterial）"（默认开）：材质亮度/颜色参数从
GLB 的 material extras 恢复，tex-env 手输字段置灰（环境贴图用 extras env）。
参数来源可二选一：extras（从 GLB material extras 读，默认）或单独 JSON 文件
（bma_to_glb 导出的 <glb基名>.gameMaterial.json，传 --game-material-json——
Blender 往返后 GLB extras 会丢失，sidecar 文件不会）。
不勾时可手输 tex-env（传给 glb_to_bma --tex-env）；留空时自动用 make_cubemap
生成中性 cubemap <out_name>_env.dds 并引用之（不再默认 cubenv_glass.dds）。

高级选项：自动缩放（参考 BMA 的头高代替手填 game-scale）、无高光贴图时的
简化材质、关闭身体分区、贴图名前缀、保留 GLB 内贴图名，以及自动生成
cubemap 的上下亮度（默认 166 / 89）。

链式 subprocess：先 glb_to_bma.py，再（若勾选且有动画）glb_to_bsa.py
（skeleton 参数用刚写出的.bma），再（若勾选）glb_to_cms.py。捕获
stdout/stderr；转换在后台线程执行，完成后回主线程更新状态。输出重名直接
覆盖不提示。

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

from glb_reader import GlbError, read_glb
from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang

GUI_DIR = LIB_DIR


class ConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("820x940")
        apply_font(root)

        self.glb_path = tk.StringVar()
        self.out_name = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.gs_mesh = tk.StringVar(value="0.75")
        self.gs_anim = tk.StringVar(value="75")
        self.gen_bsa = tk.BooleanVar(value=True)
        self.gen_cms = tk.BooleanVar(value=False)
        self.imp_params = tk.BooleanVar(value=True)
        self.imp_mode = tk.StringVar(value="extras")
        self.imp_json_path = tk.StringVar(value="")
        self.tex_env = tk.StringVar(value="")
        self.reorder_bones = tk.BooleanVar(value=False)
        self.reorder_bma_path = tk.StringVar(value="")
        self.auto_scale = tk.StringVar(value="")
        self.auto_scale_factor = tk.StringVar(value="1.0")
        self.no_partition = tk.BooleanVar(value=False)
        self.pbr_policy = tk.StringVar(value="auto")
        self.two_sided = tk.StringVar(value="auto")
        self.tex_stem = tk.StringVar(value="")
        self.preserve_tex = tk.BooleanVar(value=False)
        self.env_top = tk.StringVar(value="166")
        self.env_bottom = tk.StringVar(value="89")
        self._busy = False

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda code: self._apply_language())
        self._apply_language()
        # 初始化 tex-env Entry 状态（默认勾选"导入材质参数" → 置灰）
        self._on_imp_params_change()
        # 初始化 reorder 状态（默认不勾选 → 基准文件行置灰）
        self._on_reorder_change()

    # ── UI 构建 ─────────────────────────────────────────────────────

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)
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

        # GLB 文件
        row = 1
        self.lbl_glb_file = ttk.Label(main, text=L("lbl_glb_file"))
        self.lbl_glb_file.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.glb_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_glb_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_glb)
        self.btn_glb_pick.grid(row=row, column=2, padx=2)

        # 输出名
        row += 1
        self.lbl_out_name = ttk.Label(main, text=L("lbl_out_name"))
        self.lbl_out_name.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_name, width=24).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_out_name = ttk.Label(main, text=L("hint_out_name"), foreground="gray")
        self.hint_out_name.grid(row=row, column=2, sticky="w", padx=2)

        # 输出文件夹
        row += 1
        self.lbl_out_dir = ttk.Label(main, text=L("lbl_out_dir"))
        self.lbl_out_dir.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_dir).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_outdir_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_outdir)
        self.btn_outdir_pick.grid(row=row, column=2, padx=2)

        # game-scale（两个独立字段）
        row += 1
        self.lbl_gs_mesh = ttk.Label(main, text=L("lbl_gs_mesh"))
        self.lbl_gs_mesh.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.gs_mesh, width=10).grid(
            row=row, column=1, sticky="w", padx=2)

        row += 1
        self.lbl_gs_anim = ttk.Label(main, text=L("lbl_gs_anim"))
        self.lbl_gs_anim.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.gs_anim, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_game_scale = ttk.Label(main, text=L("hint_game_scale"),
                                         foreground="gray")
        self.hint_game_scale.grid(row=row, column=2, sticky="w", padx=2)

        # 是否生成 BSA
        row += 1
        self.chk_gen_bsa = ttk.Checkbutton(main, text=L("chk_gen_bsa"),
                                           variable=self.gen_bsa)
        self.chk_gen_bsa.grid(row=row, column=0, columnspan=3, sticky="w",
                              padx=4, pady=2)

        # 是否生成碰撞网格（可选，默认不勾选）
        row += 1
        self.chk_gen_cms = ttk.Checkbutton(main, text=L("chk_gen_cms"),
                                           variable=self.gen_cms)
        self.chk_gen_cms.grid(row=row, column=0, columnspan=3, sticky="w",
                              padx=4, pady=2)

        # 是否恢复原版骨序（可选，默认不勾选）——勾选时选择原版 BMA 基准文件
        row += 1
        self.chk_reorder = ttk.Checkbutton(main, text=L("chk_reorder"),
                                           variable=self.reorder_bones,
                                           command=self._on_reorder_change)
        self.chk_reorder.grid(row=row, column=0, columnspan=3, sticky="w",
                              padx=4, pady=2)
        self.hint_reorder = ttk.Label(main, text=L("hint_reorder"),
                                      foreground="gray")
        self.hint_reorder.grid(row=row, column=0, columnspan=3, sticky="w",
                               padx=24, pady=(0, 2))

        # 原版 BMA 基准文件行（仅勾选"恢复原版骨序"时启用）
        row += 1
        self.reorder_frame = ttk.Frame(main)
        self.reorder_frame.grid(row=row, column=0, columnspan=3, sticky="we",
                                padx=24, pady=(0, 2))
        self.reorder_frame.columnconfigure(1, weight=1)
        self.lbl_reorder_bma = ttk.Label(self.reorder_frame,
                                         text=L("lbl_reorder_bma"))
        self.lbl_reorder_bma.grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.reorder_bma_entry = ttk.Entry(self.reorder_frame,
                                           textvariable=self.reorder_bma_path)
        self.reorder_bma_entry.grid(row=0, column=1, sticky="we", padx=2)
        self.btn_reorder_bma = ttk.Button(self.reorder_frame,
                                          text=L("btn_browse"),
                                          command=self._pick_reorder_bma)
        self.btn_reorder_bma.grid(row=0, column=2, padx=2)

        # 导入材质参数（extras.gameMaterial）复选框 —— 勾选时 env 用 GLB extras，
        # tex-env 手输字段置灰；不勾时手输 tex-env 生效（留空则自动生成中性 cubemap）
        row += 1
        self.chk_imp_params = ttk.Checkbutton(main, text=L("chk_imp_params"),
                                              variable=self.imp_params,
                                              command=self._on_imp_params_change)
        self.chk_imp_params.grid(row=row, column=0, columnspan=3, sticky="w",
                                 padx=4, pady=2)
        self.hint_imp_params = ttk.Label(main, text=L("hint_imp_params"),
                                         foreground="gray")
        self.hint_imp_params.grid(row=row, column=0, columnspan=3, sticky="w",
                                  padx=24, pady=(0, 2))

        # 参数来源选择（仅勾选"导入材质参数"时启用）
        row += 1
        self.imp_mode_frame = ttk.Frame(main)
        self.imp_mode_frame.grid(row=row, column=0, columnspan=3, sticky="w",
                                 padx=24, pady=(0, 2))
        self.opt_imp_extras = ttk.Radiobutton(
            self.imp_mode_frame, text=L("opt_imp_extras"),
            variable=self.imp_mode, value="extras",
            command=self._on_imp_mode_change)
        self.opt_imp_extras.pack(side="left", padx=(0, 8))
        self.opt_imp_json = ttk.Radiobutton(
            self.imp_mode_frame, text=L("opt_imp_json"),
            variable=self.imp_mode, value="json",
            command=self._on_imp_mode_change)
        self.opt_imp_json.pack(side="left")

        # 参数 JSON 文件行（仅勾选导入参数 + 选"JSON 文件"时显示）
        row += 1
        self.imp_json_frame = ttk.Frame(main)
        self.imp_json_frame.grid(row=row, column=0, columnspan=3, sticky="we",
                                 padx=24, pady=(0, 2))
        self.imp_json_frame.columnconfigure(1, weight=1)
        self.lbl_imp_json = ttk.Label(self.imp_json_frame, text=L("lbl_imp_json"))
        self.lbl_imp_json.grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(self.imp_json_frame, textvariable=self.imp_json_path).grid(
            row=0, column=1, sticky="we", padx=2)
        self.btn_imp_json = ttk.Button(self.imp_json_frame, text=L("btn_browse"),
                                       command=self._pick_imp_json)
        self.btn_imp_json.grid(row=0, column=2, padx=2)

        # 参数自行修改提示（gui_bma_edit.py）
        row += 1
        self.hint_params_edit = ttk.Label(main, text=L("hint_params_edit"),
                                          foreground="gray")
        self.hint_params_edit.grid(row=row, column=0, columnspan=3, sticky="w",
                                   padx=24, pady=(0, 2))

        # tex-env 导入参数（勾选导入参数时置灰；留空且不勾时自动生成中性 cubemap）
        row += 1
        self.lbl_tex_env = ttk.Label(main, text=L("lbl_tex_env"))
        self.lbl_tex_env.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.tex_env_entry = ttk.Entry(main, textvariable=self.tex_env, width=24)
        self.tex_env_entry.grid(row=row, column=1, sticky="w", padx=2)
        self.hint_tex_env = ttk.Label(main, text=L("hint_tex_env"),
                                      foreground="gray")
        self.hint_tex_env.grid(row=row, column=2, sticky="w", padx=2)

        # ── 高级选项 ───────────────────────────────────────────────
        row += 1
        self.adv_frame = ttk.LabelFrame(main, text=L("frame_advanced"), padding=4)
        self.adv_frame.grid(row=row, column=0, columnspan=3, sticky="we",
                            padx=4, pady=4)
        self.adv_frame.columnconfigure(1, weight=1)

        r = 0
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
        self.chk_no_partition = ttk.Checkbutton(
            self.adv_frame, text=L("chk_no_partition"),
            variable=self.no_partition)
        self.chk_no_partition.grid(row=r, column=1, sticky="w", padx=2)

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
        self.lbl_tex_stem = ttk.Label(self.adv_frame, text=L("lbl_tex_stem"))
        self.lbl_tex_stem.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.adv_frame, textvariable=self.tex_stem, width=24).grid(
            row=r, column=1, sticky="w", padx=2)
        self.hint_tex_stem = ttk.Label(self.adv_frame,
                                       text=L("hint_tex_stem"),
                                       foreground="gray")
        self.hint_tex_stem.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.chk_preserve_tex = ttk.Checkbutton(
            self.adv_frame, text=L("chk_preserve_tex"),
            variable=self.preserve_tex)
        self.chk_preserve_tex.grid(row=r, column=1, sticky="w", padx=2)
        self.hint_preserve_tex = ttk.Label(self.adv_frame,
                                           text=L("hint_preserve_tex"),
                                           foreground="gray")
        self.hint_preserve_tex.grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        self.lbl_env_brightness = ttk.Label(
            self.adv_frame, text=L("lbl_env_brightness"))
        self.lbl_env_brightness.grid(row=r, column=0, sticky="w", padx=4, pady=2)
        env_row = ttk.Frame(self.adv_frame)
        env_row.grid(row=r, column=1, sticky="w", padx=2)
        ttk.Entry(env_row, textvariable=self.env_top, width=6).pack(
            side="left", padx=2)
        ttk.Entry(env_row, textvariable=self.env_bottom, width=6).pack(
            side="left", padx=2)
        self.hint_env_brightness = ttk.Label(
            self.adv_frame, text=L("hint_env_brightness"), foreground="gray")
        self.hint_env_brightness.grid(row=r, column=2, sticky="w", padx=2)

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
        self.lbl_glb_file.configure(text=L("lbl_glb_file"))
        self.btn_glb_pick.configure(text=L("btn_browse"))
        self.lbl_out_name.configure(text=L("lbl_out_name"))
        self.hint_out_name.configure(text=L("hint_out_name"))
        self.lbl_out_dir.configure(text=L("lbl_out_dir"))
        self.btn_outdir_pick.configure(text=L("btn_browse"))
        self.lbl_gs_mesh.configure(text=L("lbl_gs_mesh"))
        self.lbl_gs_anim.configure(text=L("lbl_gs_anim"))
        self.hint_game_scale.configure(text=L("hint_game_scale"))
        self.chk_gen_bsa.configure(text=L("chk_gen_bsa"))
        self.chk_gen_cms.configure(text=L("chk_gen_cms"))
        self.chk_reorder.configure(text=L("chk_reorder"))
        self.hint_reorder.configure(text=L("hint_reorder"))
        self.lbl_reorder_bma.configure(text=L("lbl_reorder_bma"))
        self.btn_reorder_bma.configure(text=L("btn_browse"))
        self.chk_imp_params.configure(text=L("chk_imp_params"))
        self.hint_imp_params.configure(text=L("hint_imp_params"))
        self.hint_params_edit.configure(text=L("hint_params_edit"))
        self.opt_imp_extras.configure(text=L("opt_imp_extras"))
        self.opt_imp_json.configure(text=L("opt_imp_json"))
        self.lbl_imp_json.configure(text=L("lbl_imp_json"))
        self.btn_imp_json.configure(text=L("btn_browse"))
        self.lbl_tex_env.configure(text=L("lbl_tex_env"))
        self.hint_tex_env.configure(text=L("hint_tex_env"))
        self.adv_frame.configure(text=L("frame_advanced"))
        self.lbl_auto_scale.configure(text=L("lbl_auto_scale"))
        self.btn_auto_scale.configure(text=L("btn_browse"))
        self.lbl_auto_scale_factor.configure(text=L("lbl_auto_scale_factor"))
        self.hint_auto_scale.configure(text=L("hint_auto_scale"))
        self.chk_no_partition.configure(text=L("chk_no_partition"))
        self.lbl_pbr_policy.configure(text=L("lbl_pbr_policy"))
        self.hint_pbr_policy.configure(text=L("hint_pbr_policy"))
        self.lbl_two_sided.configure(text=L("lbl_two_sided"))
        self.hint_two_sided.configure(text=L("hint_two_sided"))
        self.lbl_tex_stem.configure(text=L("lbl_tex_stem"))
        self.hint_tex_stem.configure(text=L("hint_tex_stem"))
        self.chk_preserve_tex.configure(text=L("chk_preserve_tex"))
        self.hint_preserve_tex.configure(text=L("hint_preserve_tex"))
        self.lbl_env_brightness.configure(text=L("lbl_env_brightness"))
        self.hint_env_brightness.configure(text=L("hint_env_brightness"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.lbl_log.configure(text=L("lbl_log"))
        # 状态文本按当前语言重渲染（仅当前状态，历史日志不重译）
        self.status_var.set(L(self._status_key, **self._status_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    def _on_imp_params_change(self):
        """勾选"导入材质参数"→ tex-env 手输字段置灰（env 用 GLB extras/JSON，脚本自动）；
 不勾 → 恢复可编辑（手输 tex-env 生效，留空则自动生成中性 cubemap）。
 参数来源单选仅在勾选时启用；JSON 文件行仅勾选 + 选"JSON 文件"时显示。"""
        checked = self.imp_params.get()
        state = "disabled" if checked else "normal"
        self.tex_env_entry.configure(state=state)
        radio_state = "normal" if checked else "disabled"
        self.opt_imp_extras.configure(state=radio_state)
        self.opt_imp_json.configure(state=radio_state)
        self._on_imp_mode_change()

    def _on_imp_mode_change(self):
        """参数来源切换：选"JSON 文件"（且勾选导入参数）时显示 JSON 路径行。"""
        show = self.imp_params.get() and self.imp_mode.get() == "json"
        if show:
            self.imp_json_frame.grid()
        else:
            self.imp_json_frame.grid_remove()

    def _pick_imp_json(self):
        path = filedialog.askopenfilename(
            title=L("dlg_imp_json_title"),
            filetypes=[(L("ft_json"), "*.json"), (L("all_files"), "*.*")])
        if path:
            self.imp_json_path.set(path)

    def _on_reorder_change(self):
        """勾选"恢复原版骨序"→ 基准 BMA 文件行可编辑；不勾 → 置灰。"""
        state = "normal" if self.reorder_bones.get() else "disabled"
        self.reorder_bma_entry.configure(state=state)
        self.btn_reorder_bma.configure(state=state)

    def _pick_reorder_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_reorder_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.reorder_bma_path.set(path)

    def _pick_auto_scale(self):
        path = filedialog.askopenfilename(
            title=L("dlg_auto_ref_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.auto_scale.set(path)

    # ── 文件选择 ────────────────────────────────────────────────────

    def _pick_glb(self):
        path = filedialog.askopenfilename(
            title=L("dlg_glb_title"),
            filetypes=[(L("ft_glb"), "*.glb"), (L("all_files"), "*.*")])
        if path:
            self.glb_path.set(path)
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
        glb = self.glb_path.get().strip()
        out_dir = self.out_dir.get().strip()
        auto_scale = self.auto_scale.get().strip()
        gs_mesh, gs_anim = 0.75, 75.0
        if not auto_scale:
            try:
                gs_mesh = float(self.gs_mesh.get().strip())
                gs_anim = float(self.gs_anim.get().strip())
            except ValueError:
                messagebox.showerror(L("input_error"), L("err_gs_nan"))
                return

        if not glb:
            messagebox.showwarning(L("notice"), L("warn_no_glb"))
            return
        if not out_dir:
            messagebox.showwarning(L("notice"), L("warn_no_outdir"))
            return
        out_name = self.out_name.get().strip() or \
            os.path.splitext(os.path.basename(glb))[0]
        if not out_name:
            messagebox.showwarning(L("notice"), L("warn_no_name"))
            return

        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_convert", glb=glb))
        self._log(L("log_gs", out_dir=out_dir, mesh_gs=gs_mesh, anim_gs=gs_anim))

        reorder_bones = bool(self.reorder_bones.get())
        reorder_bma = self.reorder_bma_path.get().strip()
        if reorder_bones and not reorder_bma:
            self._busy = False
            self.convert_btn.configure(state="normal")
            messagebox.showwarning(L("notice"), L("warn_no_reorder_bma"))
            return
        if reorder_bones and not os.path.isfile(reorder_bma):
            self._busy = False
            self.convert_btn.configure(state="normal")
            messagebox.showwarning(L("notice"), L("warn_reorder_not_found",
                                                 path=reorder_bma))
            return

        if auto_scale and not os.path.isfile(auto_scale):
            self._busy = False
            self.convert_btn.configure(state="normal")
            messagebox.showwarning(L("notice"),
                                   L("warn_auto_ref_not_found", path=auto_scale))
            return
        try:
            auto_factor = float(self.auto_scale_factor.get().strip() or "1.0")
            if auto_factor <= 0:
                raise ValueError
            env_top = int(self.env_top.get().strip() or "166")
            env_bottom = int(self.env_bottom.get().strip() or "89")
        except ValueError:
            self._busy = False
            self.convert_btn.configure(state="normal")
            messagebox.showerror(L("input_error"), L("err_invalid_float"))
            return
        opts = {
            "auto_scale": auto_scale,
            "auto_factor": auto_factor,
            "no_partition": bool(self.no_partition.get()),
            "pbr_policy": self.pbr_policy.get() or "normal",
            "two_sided": self.two_sided.get() or "auto",
            "tex_stem": self.tex_stem.get().strip(),
            "preserve_tex": bool(self.preserve_tex.get()),
            "env_top": env_top,
            "env_bottom": env_bottom,
        }

        threading.Thread(target=self._worker,
                         args=(glb, out_name, out_dir, gs_mesh, gs_anim,
                               bool(self.gen_bsa.get()),
                               bool(self.gen_cms.get()),
                               ("" if self.imp_params.get()
                                else self.tex_env.get().strip()),
                               bool(self.imp_params.get()),
                               self.imp_mode.get(),
                               self.imp_json_path.get().strip(),
                               reorder_bones, reorder_bma, opts),
                         daemon=True).start()

    def _worker(self, glb, out_name, out_dir, gs_mesh, gs_anim, gen_bsa,
                gen_cms, tex_env, imp_params, imp_mode="extras",
                imp_json="", reorder_bones=False, reorder_bma="", opts=None):
        """后台线程：探测动画 → 转换 BMA → 可选 BSA → 可选 CMS，回主线程更新状态。"""
        opts = opts or {}

        try:
            # 1. 探测 GLB 是否含动画（glb_to_bsa 对无动画 GLB 硬报 duration=0）
            self._ui(lambda: self._set_status("status_probe"))
            has_anim = False
            try:
                gltf, _buf = read_glb(glb)
                has_anim = bool(gltf.get("animations"))
            except GlbError as e:
                self._ui(lambda e=e: self._log(L("log_probe_warn", e=e)))
            except Exception as e:
                self._ui(lambda e=e: self._log(L("log_probe_warn", e=e)))
            if gen_bsa and not has_anim:
                self._ui(lambda: self._log(L("log_no_anim")))

            # 2. BMA
            bma_out = os.path.join(out_dir, _ensure_ext(out_name, ".bma"))
            self._ui(lambda: self._set_status("status_convert_bma"))
            if opts.get("auto_scale"):
                scale_args = ["--auto-scale", opts["auto_scale"]]
            else:
                scale_args = ["--game-scale", str(gs_mesh)]
            bma_cmd = ([os.path.join(GUI_DIR, "glb_to_bma.py"),
                        glb, bma_out] + scale_args)
            if opts.get("no_partition"):
                bma_cmd.append("--no-partition")
            if opts.get("pbr_policy"):
                bma_cmd += ["--pbr-policy", opts["pbr_policy"]]
            if opts.get("two_sided"):
                bma_cmd += ["--two-sided", opts["two_sided"]]
            if opts.get("tex_stem"):
                bma_cmd += ["--tex-stem", opts["tex_stem"]]
            if opts.get("preserve_tex"):
                bma_cmd.append("--preserve-tex-names")
            if opts.get("env_top") is not None:
                bma_cmd += ["--env-top", str(opts["env_top"])]
            if opts.get("env_bottom") is not None:
                bma_cmd += ["--env-bottom", str(opts["env_bottom"])]
            if reorder_bones and reorder_bma:
                bma_cmd += ["--reorder-to", reorder_bma]
            if imp_params and imp_mode == "json" and imp_json:
                bma_cmd += ["--game-material-json", imp_json]
            if tex_env:
                bma_cmd += ["--tex-env", tex_env]
            elif not imp_params:
                # 未勾选"导入材质参数"且未手输 tex-env：自动生成中性 cubemap
                # （make_cubemap.py，替代默认 cubenv_glass.dds）。
                env_dds = os.path.join(out_dir, _ensure_ext(out_name, "_env.dds"))
                self._ui(lambda env_dds=env_dds: self._log(
                    L("log_tex_env_gen", env=os.path.basename(env_dds))))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "make_cubemap.py"), env_dds,
                     "--top", str(opts.get("env_top", 166)),
                     "--bottom", str(opts.get("env_bottom", 89))])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_env_gen_fail", code=code, log=log)))
                    return
                bma_cmd += ["--tex-env", os.path.basename(env_dds)]
            code, log = self._run_pipeline(bma_cmd)
            self._ui(lambda log=log: self._log(log))
            if code != 0:
                self._ui(lambda log=log, code=code: self._fail(
                    L("err_bma_fail", code=code, log=log)))
                return

            # 3. BSA（可选；skeleton 用刚写出的 BMA）
            bsa_ok = False
            if gen_bsa and has_anim:
                self._ui(lambda: self._set_status("status_convert_bsa"))
                bsa_out = os.path.join(out_dir, _ensure_ext(out_name, ".bsa"))
                if opts.get("auto_scale"):
                    bsa_args = ["--auto-scale", opts["auto_scale"]]
                    if opts.get("auto_factor") not in (None, 1.0):
                        bsa_args += ["--auto-scale-factor",
                                     str(opts["auto_factor"])]
                else:
                    bsa_args = ["--game-scale", str(gs_anim)]
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "glb_to_bsa.py"),
                     glb, bma_out, bsa_out] + bsa_args)
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_bsa_fail", code=code, log=log)))
                    return
                bsa_ok = True

            # 4. CMS 碰撞网格（可选，默认不生成；源 = 生成的 BMA 同名 GLB）
            cms_ok = False
            if gen_cms:
                # Keep the collision scale identical to the BMA's scale.
                cms_gs = gs_mesh
                if opts.get("auto_scale"):
                    try:
                        from auto_game_scale import (
                            compute_game_scale, source_head_y_from_bma)
                        cms_gs = compute_game_scale(
                            glb,
                            source_head_y_from_bma(opts["auto_scale"]))
                        self._ui(lambda cms_gs=cms_gs: self._log(
                            L("log_cms_scale", gs=cms_gs)))
                    except Exception as e:
                        self._ui(lambda e=e: self._log(
                            L("warn_cms_scale", err=e)))
                bma_base = os.path.splitext(os.path.basename(bma_out))[0]
                cms_out = os.path.join(out_dir, f"collision_{bma_base}.cms")
                self._ui(lambda: self._set_status("status_convert_cms"))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "glb_to_cms.py"),
                     glb, "--output", cms_out, "--game-scale", str(cms_gs)])
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda log=log, code=code: self._fail(
                        L("err_cms_fail", code=code, log=log)))
                    return
                cms_ok = True

            if bsa_ok and cms_ok:
                self._ui(lambda bma=bma_out, out_dir=out_dir: self._set_status(
                    "status_done_bma_bsa_cms", bma=os.path.basename(bma),
                    out_dir=out_dir))
            elif bsa_ok:
                self._ui(lambda bma=bma_out, out_dir=out_dir: self._set_status(
                    "status_done_both", bma=os.path.basename(bma), n=1,
                    out_dir=out_dir))
            elif cms_ok:
                self._ui(lambda bma=bma_out, out_dir=out_dir: self._set_status(
                    "status_done_bma_cms", bma=os.path.basename(bma),
                    out_dir=out_dir))
            else:
                self._ui(lambda bma=bma_out, out_dir=out_dir: self._set_status(
                    "status_done_bma", bma=os.path.basename(bma),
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
