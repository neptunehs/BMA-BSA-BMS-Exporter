#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。供本子工具集的两个 GUI 使用：

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES

    label = ttk.Label(main, text=L("lbl_bma_file"))
    ...
    lang.set("en")            # 运行时切换（触发已注册的回调刷新界面文本）

默认语言跟随系统 locale：zh → 中文；ru → 俄文；其他 → 英文。
locale 按 "_" 前段匹配（zh_CN.UTF-8 / ru_RU.cp1251 等带编码后缀的情况）。
"""

from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")

# 下拉框里显示的语言名（各语言下保持自身写法，不需要翻译）
LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
    "ru": "Русский",
}


def detect_language() -> str:
    """按系统 locale 检测默认语言：zh → 中文，ru → 俄文，其他 → 英文。"""
    try:
        raw = locale.getdefaultlocale()[0] or ""
    except Exception:
        raw = ""
    if not raw:
        # 极少数环境 getdefaultlocale 不可用时的兜底
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    if code == "zh":
        return "zh"
    if code == "ru":
        return "ru"
    return "en"


STRINGS: dict = {
    "zh": {
        # ── 通用（两个 GUI 共用）───────────────────────────────────
        "lang_label": "语言:",
        "all_files": "所有文件",
        "notice": "提示",
        "input_error": "输入错误",
        "status_ready": "就绪",
        "lbl_log": "日志:",
        "btn_convert": "开始",
        "err_exception": "异常：\n{e}",
        "err_timeout": "[error] 超时（>1 小时）",
        "err_no_python": "[error] 找不到 python/脚本：{e}",
        "status_fail": "失败",
        "err_convert_fail_title": "失败",

        # ── GUI 1：BMA(+BSA) → NPZ（bmabsa-npz）────────────────
        "title_npz": "BMA(+BSA) → NPZ 导出",
        "lbl_bma_file": "源 BMA 文件（模型+骨架）:",
        "lbl_bsa_file": "源 BSA 文件（动画，可选）:",
        "lbl_out_npz": "输出 NPZ:",
        "btn_pick": "选择...",
        "chk_smpl_h": "追加 SMPL-H 52 关节兼容块（需选中 BSA）",
        "hint_bsa": "BSA 是动画。若不选 BSA，NPZ 只含网格/骨架（无动画）。",
        "hint_smpl_h": "SMPL-H 块供下游 retarget 消费；需同时提供 BSA。",
        "status_export": "正在导出 NPZ ...",
        "dlg_bma_title": "选择源 BMA 文件",
        "dlg_bsa_title": "选择源 BSA 文件（动画，可选）",
        "dlg_out_npz_title": "选择输出 NPZ 路径",
        "ft_bma": "BMA 文件",
        "ft_bsa": "BSA 文件",
        "ft_npz": "NPZ 文件",
        "warn_no_bma": "请选择源 BMA 文件",
        "warn_no_out_npz": "请填写输出 NPZ 路径",
        "log_start_npz": "开始导出：BMA={bma}",
        "log_bsa_used": "BSA 动画：{bsa}",
        "log_bsa_none": "[info] 未提供 BSA，NPZ 只含网格/骨架（无动画）",
        "log_smpl_h": "[info] 追加 SMPL-H 52 关节兼容块",
        "err_export_fail": "NPZ 导出失败（退出码 {code}）：\n{log}",
        "status_done_npz": "完成：{npz}",
        "log_all_done_npz": "[完成] 导出成功",

        # ── GUI 2：NPZ → BSA（fbxnpz-bmabsa）────────────────────
        "title_bsa": "NPZ → BSA 重定向",
        "lbl_target": "目标模型（FBX / GLB）:",
        "lbl_npz_file": "NPZ 文件:",
        "lbl_out_base": "输出基础路径:",
        "hint_out_base": "（基础名；自动补 .bsa；勾选 BMA 时再补 .bma）",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "FBX（Mixamo cm）用 75；全部用米的 GLB 用 0.75。BMA 与 BSA 必须一致。",
        "lbl_mapping": "骨映射 JSON（可选）:",
        "hint_mapping": "留空则按骨名自动匹配；提供 JSON 可覆盖。",
        "chk_gen_bma": "同时生成目标 BMA",
        "hint_gen_bma": "勾选后额外运行 fbx_to_bma / glb_to_bma，使用同一 game-scale。",
        "status_convert_bsa": "正在重定向 BSA ...",
        "status_convert_bma": "正在生成 BMA ...",
        "dlg_target_title": "选择目标模型（FBX / GLB）",
        "dlg_npz_title": "选择 NPZ 文件",
        "dlg_map_title": "选择骨映射 JSON",
        "ft_fbxglb": "FBX / GLB 文件",
        "ft_json": "JSON 文件",
        "warn_no_target": "请选择目标模型（FBX / GLB）",
        "warn_no_npz": "请选择 NPZ 文件",
        "warn_no_out": "请填写输出基础路径",
        "err_gs_nan": "game-scale 必须是数字",
        "log_start_convert": "开始转换：NPZ={npz}  target={target}",
        "log_gs": "game-scale={gs}",
        "log_bma_checked": "[info] 勾选生成 BMA（同一 game-scale）",
        "err_bsa_fail": "BSA 重定向失败（退出码 {code}）：\n{log}",
        "err_bma_fail": "BMA 生成失败（退出码 {code}）：\n{log}",
        "status_done_bsa": "完成：{bsa}",
        "status_done_both": "完成：{bsa} + {bma}",
        "log_all_done_convert": "[完成] 转换成功",

        # ── GUI 2 集合模式（M4：一键集合移植）────────────────────
        "tab_single": "单剪辑重定向",
        "tab_set": "集合级移植（一键）",
        "lbl_target_set": "目标模型（BMA / FBX / GLB）:",
        "lbl_mapping_set": "骨映射 JSON（可选）:",
        "dlg_set_target_title": "选择目标模型（BMA / FBX / GLB）",
        "lbl_src_bma": "源模型 BMA（可选，配合参考 BSA）:",
        "lbl_src_bsa": "源参考 BSA（配合源 BMA）:",
        "lbl_src_npz": "源参考 NPZ（或上面两项）:",
        "hint_src_set": "二选一：直接给参考 NPZ；或给源 BMA + 一个参考 BSA，开始时会先导出参考 NPZ。",
        "lbl_clips_dir": "剪辑文件夹:",
        "lbl_clips_files": "或剪辑文件列表:",
        "lbl_out_dir": "输出文件夹:",
        "lbl_size_policy": "尺寸策略:",
        "size_preserve": "保持目标（preserve）",
        "size_match_source": "匹配源（match-source）",
        "lbl_rest_scale": "rest 缩放（仅 match-source）:",
        "hint_rest_scale": "match-source 必须显式给出正数，会生成配对 BMA+BSA（原 BMA 永不改写）。",
        "lbl_up_axis": "FBX up 轴:",
        "lbl_graft_json": "嫁接 JSON（可选，仅 FBX/GLB）:",
        "lbl_attach_bone": "挂载骨（可选）:",
        "lbl_part_offset": "部件偏移:",
        "lbl_part_rotate": "部件旋转:",
        "chk_allow_no_part": "允许无部件（--allow-no-part）",
        "lbl_visual_state": "视觉复核:",
        "lbl_game_state": "游戏内验证:",
        "lbl_run_id": "运行 ID:",
        "chk_resume": "复用同一运行（--resume）",
        "state_not_run": "未运行／未验证",
        "state_passed": "通过",
        "state_failed": "失败",
        "state_needs_review": "需要复核",
        "btn_start_set": "开始（集合）",
        "btn_cancel": "取消",
        "btn_report": "打开报告",
        "btn_preview": "报告／预览",
        "btn_open_folder": "打开输出文件夹",
        "btn_close": "关闭",
        "dlg_outdir_title": "选择输出文件夹",
        "dlg_src_bma_title": "选择源模型 BMA",
        "dlg_src_bsa_title": "选择源参考 BSA",
        "dlg_src_npz_title": "选择源参考 NPZ",
        "dlg_clips_dir_title": "选择剪辑文件夹",
        "dlg_clips_files_title": "选择剪辑 NPZ（可多选）",
        "dlg_graft_title": "选择嫁接 JSON",
        "ft_bma_fbx_glb": "BMA / FBX / GLB 文件",
        "warn_no_outdir": "请选择输出文件夹",
        "warn_outdir_missing": "输出文件夹不存在",
        "warn_no_source": "请提供源参考 NPZ，或源 BMA + 参考 BSA",
        "warn_no_clips": "请选择剪辑文件夹或剪辑文件",
        "warn_bad_rest_scale": "rest 缩放必须是正数",
        "warn_no_target_any": "请选择目标模型（BMA / FBX / GLB）",
        "err_set_request": "请求无效：{e}",
        "err_set_exception": "异常：{e}",
        "status_set_ready": "就绪",
        "status_set_export_ref": "正在导出源参考 NPZ ...",
        "status_set_running": "正在运行集合 ...",
        "status_set_cancelling": "正在取消 ...",
        "status_set_cancelled": "已取消（不是成功）",
        "status_set_done_ok": "完成：三轴全部通过",
        "status_set_done_machine": "机器校验通过；视觉／游戏未验证（未完成）",
        "status_set_needs_review": "需要人工复核（未完成）",
        "status_set_failed": "失败",
        "status_set_not_run": "未运行",
        "log_set_start": "开始集合移植：target={target} out={out}",
        "log_set_source_ref": "[info] 源参考 NPZ：{npz}",
        "log_set_result": "[结果] {line}",
        "log_set_false_success": "[错误] 退出码为 0，但运行未通过，绝不显示为成功：{reason}",
        "log_set_clip": "  {key}: {state}",
        "log_set_reasons": "  需要复核的原因：",
        "log_set_reason_item": "    - {reason}",
        "log_set_cancelled": "[取消] 运行已取消；无成功标记",
        "preview_title": "运行报告／预览（{run}）",
        "preview_overall": "总状态：{overall}（完成成功：{success}）",
        "preview_axes": "机器={machine}　视觉={visual}　游戏={game}",
        "preview_published": "已发布：{published}",
        "preview_visual_not_run": "视觉复核＝未运行：由用户自行完成；本工具不伪造视觉通过。",
        "preview_worst": "最差：剪辑 {clip}／帧 {frame}／区域 {region}／骨 {bone}",
        "preview_report": "报告：{path}",
        "preview_manifest": "清单：{path}",
        "preview_probe": "数值探测：{text}",
        "preview_probe_none": "数值探测：未运行（{detail}）",
        "preview_note": "{note}",
        "preview_reasons": "需要复核：",
        "preview_unavailable": "无可用清单：没有经过验证的输出。",
        "preview_ok": "是",
        "preview_no": "否",
        "preview_clip_col": "剪辑",
        "preview_state_col": "机器状态",
        "preview_detail_col": "明细",
    },

    "en": {
        # ── Common (shared by both GUIs) ─────────────────────────
        "lang_label": "Language:",
        "all_files": "All files",
        "notice": "Notice",
        "input_error": "Input error",
        "status_ready": "Ready",
        "lbl_log": "Log:",
        "btn_convert": "Run",
        "err_exception": "Error:\n{e}",
        "err_timeout": "[error] timed out (>1 hour)",
        "err_no_python": "[error] python/script not found: {e}",
        "status_fail": "Failed",
        "err_convert_fail_title": "Failed",

        # ── GUI 1: BMA(+BSA) → NPZ (bmabsa-npz)──────────────────
        "title_npz": "BMA(+BSA) → NPZ Export",
        "lbl_bma_file": "Source BMA (mesh+skeleton):",
        "lbl_bsa_file": "Source BSA (animation, optional):",
        "lbl_out_npz": "Output NPZ:",
        "btn_pick": "Browse...",
        "chk_smpl_h": "Append SMPL-H 52-joint block (requires BSA)",
        "hint_bsa": "The BSA is the animation. Without a BSA the NPZ holds only "
                    "the mesh/skeleton (no animation).",
        "hint_smpl_h": "The SMPL-H block is consumed by downstream retarget; "
                       "requires an BSA as well.",
        "status_export": "Exporting NPZ ...",
        "dlg_bma_title": "Select source BMA",
        "dlg_bsa_title": "Select source BSA (animation, optional)",
        "dlg_out_npz_title": "Select output NPZ path",
        "ft_bma": "BMA files",
        "ft_bsa": "BSA files",
        "ft_npz": "NPZ files",
        "warn_no_bma": "Please select a source BMA file",
        "warn_no_out_npz": "Please set an output NPZ path",
        "log_start_npz": "Start export: BMA={bma}",
        "log_bsa_used": "BSA animation: {bsa}",
        "log_bsa_none": "[info] No BSA provided; NPZ holds only the mesh/skeleton "
                        "(no animation)",
        "log_smpl_h": "[info] Appending SMPL-H 52-joint block",
        "err_export_fail": "NPZ export failed (exit code {code}):\n{log}",
        "status_done_npz": "Done: {npz}",
        "log_all_done_npz": "[done] Export succeeded",

        # ── GUI 2: NPZ → BSA (fbxnpz-bmabsa)──────────────────────
        "title_bsa": "NPZ → BSA Retarget",
        "lbl_target": "Target model (FBX / GLB):",
        "lbl_npz_file": "NPZ file:",
        "lbl_out_base": "Output base path:",
        "hint_out_base": "(base name; adds .bsa, and .bma when BMA is checked)",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "FBX (Mixamo cm) uses 75; all-metre GLB uses 0.75. "
                           "BMA and BSA must agree.",
        "lbl_mapping": "Bone mapping JSON (optional):",
        "hint_mapping": "Leave empty for automatic name matching; a JSON overrides it.",
        "chk_gen_bma": "Also generate target BMA",
        "hint_gen_bma": "When checked, also run fbx_to_bma / glb_to_bma with the "
                        "same game-scale.",
        "status_convert_bsa": "Retargeting BSA ...",
        "status_convert_bma": "Generating BMA ...",
        "dlg_target_title": "Select target model (FBX / GLB)",
        "dlg_npz_title": "Select NPZ file",
        "dlg_map_title": "Select bone mapping JSON",
        "ft_fbxglb": "FBX / GLB files",
        "ft_npz": "NPZ files",
        "ft_json": "JSON files",
        "warn_no_target": "Please select a target model (FBX / GLB)",
        "warn_no_npz": "Please select an NPZ file",
        "warn_no_out": "Please set an output base path",
        "err_gs_nan": "game-scale must be a number",
        "log_start_convert": "Start conversion: NPZ={npz}  target={target}",
        "log_gs": "game-scale={gs}",
        "log_bma_checked": "[info] BMA generation checked (same game-scale)",
        "err_bsa_fail": "BSA retarget failed (exit code {code}):\n{log}",
        "err_bma_fail": "BMA generation failed (exit code {code}):\n{log}",
        "status_done_bsa": "Done: {bsa}",
        "status_done_both": "Done: {bsa} + {bma}",
        "log_all_done_convert": "[done] Conversion succeeded",

        # ── GUI 2 set mode (M4: one-click clip-set port) ─────────
        "tab_single": "Single clip",
        "tab_set": "Clip set (one click)",
        "lbl_target_set": "Target model (BMA / FBX / GLB):",
        "lbl_mapping_set": "Bone mapping JSON (optional):",
        "dlg_set_target_title": "Select target model (BMA / FBX / GLB)",
        "lbl_src_bma": "Source model BMA (optional, with a reference BSA):",
        "lbl_src_bsa": "Source reference BSA (with the source BMA):",
        "lbl_src_npz": "Source reference NPZ (or the two rows above):",
        "hint_src_set": "Either: a reference NPZ; or a source BMA plus one reference "
                        "BSA -- the reference NPZ is exported first.",
        "lbl_clips_dir": "Clip folder:",
        "lbl_clips_files": "or clip file list:",
        "lbl_out_dir": "Output folder:",
        "lbl_size_policy": "Size policy:",
        "size_preserve": "Preserve target (preserve)",
        "size_match_source": "Match source (match-source)",
        "lbl_rest_scale": "rest scale (match-source only):",
        "hint_rest_scale": "match-source requires an explicit positive value; a paired "
                           "BMA+BSA is generated (the original BMA is never overwritten).",
        "lbl_up_axis": "FBX up axis:",
        "lbl_graft_json": "Graft JSON (optional, FBX/GLB only):",
        "lbl_attach_bone": "Attach bone (optional):",
        "lbl_part_offset": "Part offset:",
        "lbl_part_rotate": "Part rotate:",
        "chk_allow_no_part": "Allow no part (--allow-no-part)",
        "lbl_visual_state": "Visual review:",
        "lbl_game_state": "In-game validation:",
        "lbl_run_id": "Run id:",
        "chk_resume": "Reuse the same run (--resume)",
        "state_not_run": "not_run / unverified",
        "state_passed": "passed",
        "state_failed": "failed",
        "state_needs_review": "needs_review",
        "btn_start_set": "Start (set)",
        "btn_cancel": "Cancel",
        "btn_report": "Open report",
        "btn_preview": "Report / preview",
        "btn_open_folder": "Open output folder",
        "btn_close": "Close",
        "dlg_outdir_title": "Select output folder",
        "dlg_src_bma_title": "Select source model BMA",
        "dlg_src_bsa_title": "Select source reference BSA",
        "dlg_src_npz_title": "Select source reference NPZ",
        "dlg_clips_dir_title": "Select clip folder",
        "dlg_clips_files_title": "Select clip NPZ files",
        "dlg_graft_title": "Select graft JSON",
        "ft_bma_fbx_glb": "BMA / FBX / GLB files",
        "warn_no_outdir": "Please select an output folder",
        "warn_outdir_missing": "The output folder does not exist",
        "warn_no_source": "Provide a source reference NPZ, or a source BMA + reference BSA",
        "warn_no_clips": "Select a clip folder or clip files",
        "warn_bad_rest_scale": "The rest scale must be a positive number",
        "warn_no_target_any": "Please select a target model (BMA / FBX / GLB)",
        "err_set_request": "Invalid request: {e}",
        "err_set_exception": "Error: {e}",
        "status_set_ready": "Ready",
        "status_set_export_ref": "Exporting the source reference NPZ ...",
        "status_set_running": "Running the clip set ...",
        "status_set_cancelling": "Cancelling ...",
        "status_set_cancelled": "Cancelled (not a success)",
        "status_set_done_ok": "Done: all three axes passed",
        "status_set_done_machine": "Machine validated; visual/game not_run (not complete)",
        "status_set_needs_review": "Needs human review (not complete)",
        "status_set_failed": "Failed",
        "status_set_not_run": "not_run",
        "log_set_start": "Start set port: target={target} out={out}",
        "log_set_source_ref": "[info] source reference NPZ: {npz}",
        "log_set_result": "[result] {line}",
        "log_set_false_success": "[error] exit was 0 but the run did not pass; never "
                                 "shown as success: {reason}",
        "log_set_clip": "  {key}: {state}",
        "log_set_reasons": "  needs-review reasons:",
        "log_set_reason_item": "    - {reason}",
        "log_set_cancelled": "[cancelled] the run was cancelled; no success marker",
        "preview_title": "Run report / preview ({run})",
        "preview_overall": "Overall: {overall} (completed success: {success})",
        "preview_axes": "machine={machine}  visual={visual}  game={game}",
        "preview_published": "Published: {published}",
        "preview_visual_not_run": "Visual review = not_run: it is a human step; this "
                                  "tool never fakes a passing visual state.",
        "preview_worst": "Worst: clip {clip} / frame {frame} / region {region} / bone {bone}",
        "preview_report": "Report: {path}",
        "preview_manifest": "Manifest: {path}",
        "preview_probe": "Numeric probe: {text}",
        "preview_probe_none": "Numeric probe: not_run ({detail})",
        "preview_note": "{note}",
        "preview_reasons": "Needs review:",
        "preview_unavailable": "No manifest: nothing was validated.",
        "preview_ok": "yes",
        "preview_no": "no",
        "preview_clip_col": "clip",
        "preview_state_col": "machine",
        "preview_detail_col": "detail",
    },

    "ru": {
        # ── Общее (общее для обоих GUI) ──────────────────────────
        "lang_label": "Язык:",
        "all_files": "Все файлы",
        "notice": "Внимание",
        "input_error": "Ошибка ввода",
        "status_ready": "Готово",
        "lbl_log": "Журнал:",
        "btn_convert": "Запустить",
        "err_exception": "Ошибка:\n{e}",
        "err_timeout": "[ошибка] превышено время ожидания (>1 часа)",
        "err_no_python": "[ошибка] python/скрипт не найден: {e}",
        "status_fail": "Ошибка",
        "err_convert_fail_title": "Ошибка",

        # ── GUI 1: BMA(+BSA) → NPZ (bmabsa-npz)──────────────────
        "title_npz": "Экспорт BMA(+BSA) → NPZ",
        "lbl_bma_file": "Исходный BMA (сетка+скелет):",
        "lbl_bsa_file": "Исходный BSA (анимация, необязательно):",
        "lbl_out_npz": "Выходной NPZ:",
        "btn_pick": "Обзор...",
        "chk_smpl_h": "Добавить блок SMPL-H (52 сустава) (нужен BSA)",
        "hint_bsa": "BSA — это анимация. Без BSA NPZ содержит только "
                    "сетку/скелет (без анимации).",
        "hint_smpl_h": "Блок SMPL-H потребляется нижним retarget; также нужен BSA.",
        "status_export": "Экспорт NPZ ...",
        "dlg_bma_title": "Выберите исходный BMA",
        "dlg_bsa_title": "Выберите исходный BSA (анимация, необязательно)",
        "dlg_out_npz_title": "Выберите путь выходного NPZ",
        "ft_bma": "Файлы BMA",
        "ft_bsa": "Файлы BSA",
        "ft_npz": "Файлы NPZ",
        "warn_no_bma": "Выберите исходный файл BMA",
        "warn_no_out_npz": "Укажите путь выходного NPZ",
        "log_start_npz": "Начало экспорта: BMA={bma}",
        "log_bsa_used": "Анимация BSA: {bsa}",
        "log_bsa_none": "[инфо] BSA не указан; NPZ содержит только сетку/скелет "
                        "(без анимации)",
        "log_smpl_h": "[инфо] Добавление блока SMPL-H (52 сустава)",
        "err_export_fail": "Ошибка экспорта NPZ (код {code}):\n{log}",
        "status_done_npz": "Готово: {npz}",
        "log_all_done_npz": "[готово] Экспорт успешен",

        # ── GUI 2: NPZ → BSA (fbxnpz-bmabsa)──────────────────────
        "title_bsa": "Ретаргетинг NPZ → BSA",
        "lbl_target": "Целевая модель (FBX / GLB):",
        "lbl_npz_file": "Файл NPZ:",
        "lbl_out_base": "Базовый путь вывода:",
        "hint_out_base": "(базовое имя; добавляется .bsa, а при галочке BMA — и .bma)",
        "lbl_game_scale": "game-scale:",
        "hint_game_scale": "FBX (см Mixamo) — 75; GLB в метрах — 0.75. BMA и BSA "
                           "должны совпадать.",
        "lbl_mapping": "JSON-маппинг костей (необязательно):",
        "hint_mapping": "Пусто — автоматическое сопоставление по имени; JSON "
                        "переопределяет.",
        "chk_gen_bma": "Также создать целевой BMA",
        "hint_gen_bma": "При галочке также запускается fbx_to_bma / glb_to_bma с "
                        "тем же game-scale.",
        "status_convert_bsa": "Ретаргетинг BSA ...",
        "status_convert_bma": "Создание BMA ...",
        "dlg_target_title": "Выберите целевую модель (FBX / GLB)",
        "dlg_npz_title": "Выберите файл NPZ",
        "dlg_map_title": "Выберите JSON-маппинг костей",
        "ft_fbxglb": "Файлы FBX / GLB",
        "ft_npz": "Файлы NPZ",
        "ft_json": "JSON-файлы",
        "warn_no_target": "Выберите целевую модель (FBX / GLB)",
        "warn_no_npz": "Выберите файл NPZ",
        "warn_no_out": "Укажите базовый путь вывода",
        "err_gs_nan": "game-scale должно быть числом",
        "log_start_convert": "Начало конвертации: NPZ={npz}  target={target}",
        "log_gs": "game-scale={gs}",
        "log_bma_checked": "[инфо] Создание BMA включено (тот же game-scale)",
        "err_bsa_fail": "Ошибка ретаргетинга BSA (код {code}):\n{log}",
        "err_bma_fail": "Ошибка создания BMA (код {code}):\n{log}",
        "status_done_bsa": "Готово: {bsa}",
        "status_done_both": "Готово: {bsa} + {bma}",
        "log_all_done_convert": "[готово] Конвертация успешна",

        # ── GUI 2 набор клипов (M4: перенос в один клик) ─────────
        "tab_single": "Один клип",
        "tab_set": "Набор клипов (в один клик)",
        "lbl_target_set": "Целевая модель (BMA / FBX / GLB):",
        "lbl_mapping_set": "JSON-маппинг костей (необязательно):",
        "dlg_set_target_title": "Выберите целевую модель (BMA / FBX / GLB)",
        "lbl_src_bma": "Исходный BMA (необязательно, с опорным BSA):",
        "lbl_src_bsa": "Опорный BSA (вместе с исходным BMA):",
        "lbl_src_npz": "Опорный NPZ (или две строки выше):",
        "hint_src_set": "Либо опорный NPZ, либо исходный BMA + один опорный BSA — "
                        "опорный NPZ экспортируется первым.",
        "lbl_clips_dir": "Папка клипов:",
        "lbl_clips_files": "или список файлов клипов:",
        "lbl_out_dir": "Папка вывода:",
        "lbl_size_policy": "Политика размера:",
        "size_preserve": "Сохранить цель (preserve)",
        "size_match_source": "Подогнать под источник (match-source)",
        "lbl_rest_scale": "масштаб rest (только match-source):",
        "hint_rest_scale": "match-source требует явного положительного значения; "
                           "создаётся пара BMA+BSA (исходный BMA не перезаписывается).",
        "lbl_up_axis": "Ось up для FBX:",
        "lbl_graft_json": "JSON прививки (необязательно, только FBX/GLB):",
        "lbl_attach_bone": "Кость крепления (необязательно):",
        "lbl_part_offset": "Смещение части:",
        "lbl_part_rotate": "Поворот части:",
        "chk_allow_no_part": "Разрешить без части (--allow-no-part)",
        "lbl_visual_state": "Визуальная проверка:",
        "lbl_game_state": "Проверка в игре:",
        "lbl_run_id": "ID запуска:",
        "chk_resume": "Повторно использовать запуск (--resume)",
        "state_not_run": "не запускалось",
        "state_passed": "пройдено",
        "state_failed": "ошибка",
        "state_needs_review": "нужна проверка",
        "btn_start_set": "Запустить (набор)",
        "btn_cancel": "Отмена",
        "btn_report": "Открыть отчёт",
        "btn_preview": "Отчёт / предпросмотр",
        "btn_open_folder": "Открыть папку вывода",
        "btn_close": "Закрыть",
        "dlg_outdir_title": "Выберите папку вывода",
        "dlg_src_bma_title": "Выберите исходный BMA",
        "dlg_src_bsa_title": "Выберите опорный BSA",
        "dlg_src_npz_title": "Выберите опорный NPZ",
        "dlg_clips_dir_title": "Выберите папку клипов",
        "dlg_clips_files_title": "Выберите файлы клипов NPZ",
        "dlg_graft_title": "Выберите JSON прививки",
        "ft_bma_fbx_glb": "Файлы BMA / FBX / GLB",
        "warn_no_outdir": "Выберите папку вывода",
        "warn_outdir_missing": "Папка вывода не существует",
        "warn_no_source": "Укажите опорный NPZ, либо исходный BMA + опорный BSA",
        "warn_no_clips": "Выберите папку клипов или файлы клипов",
        "warn_bad_rest_scale": "Масштаб rest должен быть положительным числом",
        "warn_no_target_any": "Выберите целевую модель (BMA / FBX / GLB)",
        "err_set_request": "Некорректный запрос: {e}",
        "err_set_exception": "Ошибка: {e}",
        "status_set_ready": "Готово",
        "status_set_export_ref": "Экспорт опорного NPZ ...",
        "status_set_running": "Выполняется набор ...",
        "status_set_cancelling": "Отмена ...",
        "status_set_cancelled": "Отменено (не успех)",
        "status_set_done_ok": "Готово: все три оси пройдены",
        "status_set_done_machine": "Машинная проверка пройдена; визуально/в игре — нет",
        "status_set_needs_review": "Требуется проверка человеком (не завершено)",
        "status_set_failed": "Ошибка",
        "status_set_not_run": "не запускалось",
        "log_set_start": "Запуск переноса набора: target={target} out={out}",
        "log_set_source_ref": "[инфо] опорный NPZ: {npz}",
        "log_set_result": "[результат] {line}",
        "log_set_false_success": "[ошибка] код 0, но запуск не пройден; успех не "
                                 "показывается: {reason}",
        "log_set_clip": "  {key}: {state}",
        "log_set_reasons": "  причины для проверки:",
        "log_set_reason_item": "    - {reason}",
        "log_set_cancelled": "[отмена] запуск отменён; метки успеха нет",
        "preview_title": "Отчёт / предпросмотр ({run})",
        "preview_overall": "Итог: {overall} (завершённый успех: {success})",
        "preview_axes": "машина={machine}  визуально={visual}  игра={game}",
        "preview_published": "Опубликовано: {published}",
        "preview_visual_not_run": "Визуальная проверка = не запускалась: это шаг "
                                  "человека; инструмент не подделывает успех.",
        "preview_worst": "Худшее: клип {clip} / кадр {frame} / область {region} / "
                         "кость {bone}",
        "preview_report": "Отчёт: {path}",
        "preview_manifest": "Манифест: {path}",
        "preview_probe": "Числовой зонд: {text}",
        "preview_probe_none": "Числовой зонд: не запускался ({detail})",
        "preview_note": "{note}",
        "preview_reasons": "Требует проверки:",
        "preview_unavailable": "Нет манифеста: ничего не проверено.",
        "preview_ok": "да",
        "preview_no": "нет",
        "preview_clip_col": "клип",
        "preview_state_col": "машина",
        "preview_detail_col": "детали",
    },
}


class Lang:
    """持有当前语言，提供 t() 取词与 set() 切换（通知回调）。"""

    def __init__(self) -> None:
        self._lang = detect_language()
        self._callbacks = []

    @property
    def current(self) -> str:
        return self._lang

    def t(self, key: str, **kwargs) -> str:
        """取词。当前语言缺失时回退英文，再回退键名。支持 {name} 占位符。"""
        text = STRINGS.get(self._lang, STRINGS["en"]).get(key)
        if text is None:
            text = STRINGS["en"].get(key, key)
        if kwargs:
            for k, v in kwargs.items():
                text = text.replace("{" + k + "}", str(v))
        return text

    def set(self, lang_code: str) -> None:
        """切换语言并通知已注册的回调（GUI 用它刷新界面文本）。"""
        if lang_code not in LANGUAGES:
            lang_code = "en"
        if lang_code == self._lang:
            return
        self._lang = lang_code
        for cb in list(self._callbacks):
            try:
                cb(lang_code)
            except Exception:
                pass

    def on_change(self, callback) -> None:
        """注册语言切换回调。回调签名：def cb(lang_code: str) -> None。"""
        self._callbacks.append(callback)


# 模块级单例
lang = Lang()


def L(key: str, **kwargs) -> str:
    """便捷取词函数：按当前语言返回 *key* 对应的文本。"""
    return lang.t(key, **kwargs)


def apply_font(root, lang_code: str | None = None) -> None:
    """俄语字体兜底：指定含西里尔字母的字体族。

    tkinter 默认字体对西里尔字母支持一般，切换/启动为俄语时显式指定
    Segoe UI（Windows 自带、含 Cyrillic）。其余语言保持系统默认。
    仅影响后续创建的控件（option_add），启动前调用一次即可。
    """
    code = lang_code or lang.current
    try:
        if code == "ru":
            root.option_add("*Font", "{Segoe UI} 10")
    except Exception:
        pass


# 三语键集一致性断言（模块启动时校验，防漏译）
_assert_keys = set(STRINGS["en"].keys())
assert set(STRINGS["zh"].keys()) == _assert_keys, "zh keys mismatch"
assert set(STRINGS["ru"].keys()) == _assert_keys, "ru keys mismatch"
