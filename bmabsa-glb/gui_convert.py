#!/usr/bin/env python3
"""
BMA + BSA → GLB 导出 GUI（bmabsa-glb 子工具集）。

选一个 BMA + BSA 文件夹（自动按 <bma基名>*.bsa 前缀过滤，可手动调整）+
输出文件夹。加载 BMA 后回显模型信息（骨数/顶点数/贴图名）供用户确认。

对每个匹配的 BSA 调 bma_to_glb.py（--bsa），输出 <bsa基名>.glb；
无任何匹配 BSA 时输出 T-pose <bma基名>.glb（不带 --bsa）。
勾选"一并导出无动画（T-pose）"时，除逐 BSA 带动画的 GLB 外，额外输出
一个 <bma基名>.glb（T-pose，不带 --bsa）。
勾选"导出材质参数（extras.gameMaterial）"（默认开）时把材质块亮度/颜色
参数写入 GLB 的 material extras；取消勾选则传 --no-extras（读回时亮度用默认）。
参数载体可二选一：extras（写入 GLB material extras，默认）或单独 JSON 文件
（每个 GLB 旁生成 <glb基名>.gameMaterial.json 并传 --game-material-json——
Blender 导入/导出会丢 GLB extras，但不会碰 sidecar 文件，适合 Blender 往返）。
导出参数：game-scale（默认 0.75，游戏单位→米）与 anim-game-scale（默认
0.75，BSA 平移同样按米制输出）与 fps（默认 30），全部传给 bma_to_glb.py。
贴图只引用名字（images.uri = <tex>.dds），不打包字节。

subprocess 调 lib/ 内 bma_to_glb.py，捕获 stdout/stderr；转换在后台线程执行，
完成后回主线程更新状态。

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

from bms_reader import read_bms
from i18n import L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang

GUI_DIR = LIB_DIR


class ConvertApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("720x640")
        apply_font(root)

        self.bma_path = tk.StringVar()
        self.bsa_dir = tk.StringVar()
        self.out_dir = tk.StringVar()
        self.game_scale = tk.StringVar(value="0.75")
        self.anim_game_scale = tk.StringVar(value="0.75")
        self.fps = tk.StringVar(value="30")
        self.no_bsa = tk.BooleanVar(value=False)
        self.exp_params = tk.BooleanVar(value=True)
        self.exp_mode = tk.StringVar(value="extras")
        self._loaded_path = ""
        self._mesh = None
        self._bsa_paths: list[str] = []
        self._busy = False

        self._status_key = "status_ready"
        self._status_args: dict = {}
        self._info_key = ""
        self._info_args: dict = {}
        self._bsa_count_key = ""
        self._bsa_count_args: dict = {}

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

        # BMA 文件
        row = 1
        self.lbl_bma_file = ttk.Label(main, text=L("lbl_bma_file"))
        self.lbl_bma_file.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.bma_path).grid(
            row=row, column=1, columnspan=3, sticky="we", padx=2)
        self.btn_bma_pick = ttk.Button(main, text=L("btn_browse"), command=self._browse_bma)
        self.btn_bma_pick.grid(row=row, column=4, padx=2)
        self.btn_load = ttk.Button(main, text=L("btn_load"), command=self._load)
        self.btn_load.grid(row=row, column=5, padx=2)

        # BMA 信息（加载后回显）
        row += 1
        self.info_var = tk.StringVar(value="")
        ttk.Label(main, textvariable=self.info_var, foreground="blue").grid(
            row=row, column=1, columnspan=5, sticky="w", padx=4)

        # BSA 文件夹
        row += 1
        self.lbl_bsa_dir = ttk.Label(main, text=L("lbl_bsa_dir"))
        self.lbl_bsa_dir.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.bsa_dir).grid(
            row=row, column=1, columnspan=3, sticky="we", padx=2)
        self.btn_bsa_pick = ttk.Button(main, text=L("btn_browse"), command=self._browse_bsa_dir)
        self.btn_bsa_pick.grid(row=row, column=4, padx=2)
        self.btn_rescan = ttk.Button(main, text=L("btn_rescan"), command=self._scan_bsas)
        self.btn_rescan.grid(row=row, column=5, padx=2)

        # BSA 匹配列表
        row += 1
        self.bsa_frame = ttk.LabelFrame(main, text=L("lbl_bsa_list"), padding=4)
        self.bsa_frame.grid(row=row, column=0, columnspan=6, sticky="nsew", padx=4, pady=4)
        main.rowconfigure(row, weight=1)
        self.bsa_frame.columnconfigure(0, weight=1)
        self.bsa_list = tk.Listbox(self.bsa_frame, height=5)
        self.bsa_list.grid(row=0, column=0, sticky="nsew")
        self.bsa_count_var = tk.StringVar(value="")
        ttk.Label(self.bsa_frame, textvariable=self.bsa_count_var,
                  foreground="gray").grid(row=1, column=0, sticky="w", pady=(2, 0))

        # 说明 hint
        row += 1
        self.hint_info = ttk.Label(main, text=L("hint_info"), foreground="gray")
        self.hint_info.grid(row=row, column=0, columnspan=6, sticky="w", padx=4, pady=(0, 2))

        # 仅导出无动画（T-pose）复选框
        row += 1
        self.chk_no_bsa = ttk.Checkbutton(main, text=L("chk_no_bsa"),
                                          variable=self.no_bsa)
        self.chk_no_bsa.grid(row=row, column=0, columnspan=6, sticky="w",
                             padx=4, pady=2)

        # 导出材质参数（extras.gameMaterial）复选框
        row += 1
        self.chk_exp_params = ttk.Checkbutton(main, text=L("chk_exp_params"),
                                              variable=self.exp_params,
                                              command=self._on_exp_params_change)
        self.chk_exp_params.grid(row=row, column=0, columnspan=6, sticky="w",
                                 padx=4, pady=2)
        self.hint_exp_params = ttk.Label(main, text=L("hint_exp_params"),
                                         foreground="gray")
        self.hint_exp_params.grid(row=row, column=0, columnspan=6, sticky="w",
                                  padx=24, pady=(0, 2))

        # 参数载体选择（仅勾选"导出材质参数"时启用）
        row += 1
        self.exp_mode_frame = ttk.Frame(main)
        self.exp_mode_frame.grid(row=row, column=0, columnspan=6, sticky="w",
                                 padx=24, pady=(0, 2))
        self.opt_exp_extras = ttk.Radiobutton(
            self.exp_mode_frame, text=L("opt_exp_extras"),
            variable=self.exp_mode, value="extras")
        self.opt_exp_extras.pack(side="left", padx=(0, 8))
        self.opt_exp_json = ttk.Radiobutton(
            self.exp_mode_frame, text=L("opt_exp_json"),
            variable=self.exp_mode, value="json")
        self.opt_exp_json.pack(side="left")

        # 参数自行修改提示（gui_bma_edit.py）
        row += 1
        self.hint_params_edit = ttk.Label(main, text=L("hint_params_edit"),
                                          foreground="gray")
        self.hint_params_edit.grid(row=row, column=0, columnspan=6, sticky="w",
                                   padx=24, pady=(0, 2))

        # 输出文件夹
        row += 1
        self.lbl_out_dir = ttk.Label(main, text=L("lbl_out_dir"))
        self.lbl_out_dir.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.out_dir).grid(
            row=row, column=1, columnspan=3, sticky="we", padx=2)
        self.btn_outdir_pick = ttk.Button(main, text=L("btn_browse"), command=self._pick_outdir)
        self.btn_outdir_pick.grid(row=row, column=4, padx=2)

        # 导出参数（game-scale / anim-game-scale / fps）
        row += 1
        self.lbl_game_scale = ttk.Label(main, text=L("lbl_game_scale"))
        self.lbl_game_scale.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.game_scale, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_game_scale = ttk.Label(main, text=L("hint_game_scale"),
                                         foreground="gray")
        self.hint_game_scale.grid(row=row, column=2, sticky="w", padx=2)

        row += 1
        self.lbl_anim_game_scale = ttk.Label(main, text=L("lbl_anim_game_scale"))
        self.lbl_anim_game_scale.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.anim_game_scale, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_anim_game_scale = ttk.Label(main, text=L("hint_anim_game_scale"),
                                              foreground="gray")
        self.hint_anim_game_scale.grid(row=row, column=2, sticky="w", padx=2)

        # fps
        row += 1
        self.lbl_fps = ttk.Label(main, text=L("lbl_fps"))
        self.lbl_fps.grid(row=row, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(main, textvariable=self.fps, width=10).grid(
            row=row, column=1, sticky="w", padx=2)
        self.hint_fps = ttk.Label(main, text=L("hint_fps"), foreground="gray")
        self.hint_fps.grid(row=row, column=2, sticky="w", padx=2)

        # 导出按钮 + 状态
        row += 1
        btn_row = ttk.Frame(main)
        btn_row.grid(row=row, column=0, columnspan=6, sticky="we", pady=6)
        self.convert_btn = ttk.Button(btn_row, text=L("btn_convert"), command=self._start_convert)
        self.convert_btn.pack(side="left", padx=2)
        self.status_var = tk.StringVar(value=L("status_ready"))
        ttk.Label(btn_row, textvariable=self.status_var, foreground="blue").pack(
            side="left", padx=8)

        # 日志区
        row += 1
        self.lbl_log = ttk.Label(main, text=L("lbl_log"))
        self.lbl_log.grid(row=row, column=0, sticky="w", padx=4, pady=(4, 0))
        self.log = scrolledtext.ScrolledText(main, height=10, state="disabled",
                                             font=("Consolas", 9))
        self.log.grid(row=row + 1, column=0, columnspan=6, sticky="nsew", padx=4, pady=2)
        main.rowconfigure(row + 1, weight=1)

    def _apply_language(self):
        """语言切换：刷新所有可译文本（日志历史不重译）。"""
        self.root.title(L("title_export"))
        self.lang_label.configure(text=L("lang_label"))
        self.lbl_bma_file.configure(text=L("lbl_bma_file"))
        self.btn_bma_pick.configure(text=L("btn_browse"))
        self.btn_load.configure(text=L("btn_load"))
        self.lbl_bsa_dir.configure(text=L("lbl_bsa_dir"))
        self.btn_bsa_pick.configure(text=L("btn_browse"))
        self.btn_rescan.configure(text=L("btn_rescan"))
        self.bsa_frame.configure(text=L("lbl_bsa_list"))
        self.hint_info.configure(text=L("hint_info"))
        self.chk_no_bsa.configure(text=L("chk_no_bsa"))
        self.chk_exp_params.configure(text=L("chk_exp_params"))
        self.hint_exp_params.configure(text=L("hint_exp_params"))
        self.hint_params_edit.configure(text=L("hint_params_edit"))
        self.opt_exp_extras.configure(text=L("opt_exp_extras"))
        self.opt_exp_json.configure(text=L("opt_exp_json"))
        self.lbl_out_dir.configure(text=L("lbl_out_dir"))
        self.btn_outdir_pick.configure(text=L("btn_browse"))
        self.lbl_game_scale.configure(text=L("lbl_game_scale"))
        self.hint_game_scale.configure(text=L("hint_game_scale"))
        self.lbl_anim_game_scale.configure(text=L("lbl_anim_game_scale"))
        self.hint_anim_game_scale.configure(text=L("hint_anim_game_scale"))
        self.lbl_fps.configure(text=L("lbl_fps"))
        self.hint_fps.configure(text=L("hint_fps"))
        self.convert_btn.configure(text=L("btn_convert"))
        self.lbl_log.configure(text=L("lbl_log"))
        # 状态文本按当前语言重渲染（仅当前状态，历史日志不重译）
        self.status_var.set(L(self._status_key, **self._status_args))
        if self._info_key:
            self.info_var.set(L(self._info_key, **self._info_args))
        if self._bsa_count_key:
            self.bsa_count_var.set(L(self._bsa_count_key, **self._bsa_count_args))

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    def _on_exp_params_change(self):
        """勾选"导出材质参数"→ 启用参数载体单选；不勾 → 禁用（--no-extras）。"""
        state = "normal" if self.exp_params.get() else "disabled"
        self.opt_exp_extras.configure(state=state)
        self.opt_exp_json.configure(state=state)

    # ── 文件选择 / 加载 ─────────────────────────────────────────────

    def _browse_bma(self):
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_bma"), "*.bma"), (L("all_files"), "*.*")])
        if path:
            self.bma_path.set(path)
            self._load()

    def _load(self):
        path = self.bma_path.get().strip()
        if not path:
            messagebox.showwarning(L("notice"), L("warn_no_bma"))
            return
        try:
            mesh = read_bms(path)
        except Exception as e:
            messagebox.showerror(L("err_read_title"), L("err_read_body", e=e))
            return
        if not mesh.get("is_bma"):
            messagebox.showerror(L("err_not_bma_title"), L("err_not_bma_body"))
            return
        self._mesh = mesh
        self._loaded_path = path
        bones = len(mesh.get("skeleton") or [])
        verts = len(mesh.get("verts") or [])
        groups = len(mesh.get("groups") or [])
        tex = ", ".join(mesh.get("tex_names") or []) or L("status_no_tex")
        self._set_status("status_loaded", name=os.path.basename(path),
                         bones=bones, verts=verts, groups=groups, tex=tex)
        self._info_key = "status_loaded"
        self._info_args = {"name": os.path.basename(path), "bones": bones,
                           "verts": verts, "groups": groups, "tex": tex}
        self.info_var.set(self.status_var.get())
        if not self.bsa_dir.get().strip():
            self.bsa_dir.set(os.path.dirname(path) or ".")
        self._scan_bsas()

    def _browse_bsa_dir(self):
        path = filedialog.askdirectory(title=L("dlg_bsa_dir_title"))
        if path:
            self.bsa_dir.set(path)
            self._scan_bsas()

    def _scan_bsas(self):
        """按 <bma基名>*.bsa 前缀过滤 BSA 文件夹（大小写不敏感）。"""
        self._bsa_paths = []
        self.bsa_list.delete(0, "end")
        self._bsa_count_key = ""
        self._bsa_count_args = {}
        bsa_dir = self.bsa_dir.get().strip()
        prefix = os.path.splitext(os.path.basename(self._loaded_path or ""))[0]
        if not (bsa_dir and prefix):
            self.bsa_count_var.set("")
            return
        try:
            entries = os.listdir(bsa_dir)
        except OSError:
            entries = []
        prefix_l = prefix.lower()
        for fn in sorted(entries):
            if fn.lower().startswith(prefix_l) and fn.lower().endswith(".bsa"):
                self._bsa_paths.append(os.path.join(bsa_dir, fn))
                self.bsa_list.insert("end", fn)
        if self._bsa_paths:
            self._bsa_count_key = "status_bsa_matched"
            self._bsa_count_args = {"n": len(self._bsa_paths)}
        else:
            self._bsa_count_key = "status_bsa_none"
            self._bsa_count_args = {"name": prefix}
        self.bsa_count_var.set(L(self._bsa_count_key, **self._bsa_count_args))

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

    # ── 导出 ────────────────────────────────────────────────────────

    def _start_convert(self):
        if self._busy:
            return
        bma = self.bma_path.get().strip()
        out_dir = self.out_dir.get().strip()
        if not self._loaded_path or not bma:
            messagebox.showwarning(L("notice"), L("warn_not_loaded"))
            return
        if not out_dir:
            messagebox.showwarning(L("notice"), L("warn_no_outdir"))
            return
        try:
            fps = float(self.fps.get().strip())
        except ValueError:
            fps = 30.0
        if fps <= 0:
            fps = 30.0
        try:
            gs = float(self.game_scale.get().strip())
        except ValueError:
            gs = 0.75
        try:
            ags = float(self.anim_game_scale.get().strip())
        except ValueError:
            ags = 0.75

        bsa_paths = list(self._bsa_paths)
        no_bsa = bool(self.no_bsa.get())
        exp_params = bool(self.exp_params.get())
        exp_mode = self.exp_mode.get()
        self._busy = True
        self.convert_btn.configure(state="disabled")
        self._log("=" * 60)
        self._log(L("log_start_export", bma=bma, bsa_dir=self.bsa_dir.get().strip() or "-"))
        self._log(L("log_outdir", out_dir=out_dir, fps=fps, gs=gs, ags=ags))
        if no_bsa:
            self._log(L("log_no_bsa_forced"))
        if not exp_params:
            self._log(L("log_no_extras"))
        elif exp_mode == "json":
            self._log(L("log_exp_mode_json"))

        threading.Thread(target=self._worker,
                         args=(bma, bsa_paths, out_dir, fps, gs, ags, no_bsa,
                               exp_params, exp_mode),
                         daemon=True).start()

    def _worker(self, bma, bsa_paths, out_dir, fps, gs, ags, no_bsa=False,
                exp_params=True, exp_mode="extras"):
        """后台线程：逐对（BSA → GLB）导出；勾选"一并导出无动画"时再额外导出 T-pose。

 无任何匹配 BSA 时始终导出一次 T-pose（原行为不变）；有 BSA 且勾选
 "一并导出无动画（T-pose）"时，除逐 BSA 带动画的 GLB 外额外输出
 <bma基名>.glb（不带 --bsa）。

 材质参数载体（R8.6）：exp_params 不勾 → 传 --no-extras（现逻辑）；
 勾选 + extras → 写 GLB extras（不加参数）；勾选 + json → 每个 GLB
 旁生成 <glb基名>.gameMaterial.json 并传 --game-material-json。
 """
        try:
            base_args = ["--fps", str(fps),
                         "--game-scale", str(gs),
                         "--anim-game-scale", str(ags)]
            use_json_carrier = bool(exp_params) and exp_mode == "json"
            if not exp_params:
                base_args.append("--no-extras")

            total = len(bsa_paths)
            for i, bsa in enumerate(bsa_paths):
                name = os.path.splitext(os.path.basename(bsa))[0]
                glb_out = os.path.join(out_dir, name + ".glb")
                extra_args = list(base_args)
                if use_json_carrier:
                    extra_args += ["--game-material-json",
                                   os.path.join(out_dir, name + ".gameMaterial.json")]
                self._ui(lambda i=i, total=total, name=name: self._set_status(
                    "status_convert_pair", i=i + 1, total=total, name=name))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "bma_to_glb.py"),
                     bma, glb_out, "--bsa", bsa] + extra_args)
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda name=name, log=log, code=code: self._fail(
                        L("err_glb_fail", name=name, code=code, log=log)))
                    return

            # 一并导出无动画（T-pose）：无 BSA 时生成一次；有 BSA 且勾选时额外一次。
            if no_bsa or not bsa_paths:
                name = os.path.splitext(os.path.basename(bma))[0]
                glb_out = os.path.join(out_dir, name + ".glb")
                extra_args = list(base_args)
                if use_json_carrier:
                    extra_args += ["--game-material-json",
                                   os.path.join(out_dir, name + ".gameMaterial.json")]
                status_key = ("status_convert_tpose" if not bsa_paths
                              else "status_convert_tpose_extra")
                self._ui(lambda name=name, status_key=status_key: self._set_status(
                    status_key, name=name))
                code, log = self._run_pipeline(
                    [os.path.join(GUI_DIR, "bma_to_glb.py"), bma, glb_out]
                    + extra_args)
                self._ui(lambda log=log: self._log(log))
                if code != 0:
                    self._ui(lambda name=name, log=log, code=code: self._fail(
                        L("err_glb_fail", name=name, code=code, log=log)))
                    return

            n_out = total + (1 if (no_bsa or not bsa_paths) else 0)
            self._ui(lambda out_dir=out_dir, n_out=n_out: self._set_status(
                "status_done", n=n_out, out_dir=out_dir))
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


def main():
    root = tk.Tk()
    ConvertApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
