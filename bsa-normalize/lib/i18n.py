#!/usr/bin/env python3
"""
i18n — 三语（中文 / English / Русский）字符串表 + 运行时切换。

纯标准库（locale），无外部依赖。

    from i18n import L, lang, LANGUAGES, LANGUAGE_NAMES, apply_font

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
        raw = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
    code = raw.split("_")[0].lower()
    if code == "zh":
        return "zh"
    if code == "ru":
        return "ru"
    return "en"


STRINGS: dict = {
    "zh": {
        # ── 通用 ──────────────────────────────────────────────────────
        "lang_label": "语言:",
        "notice": "提示",
        "input_error": "输入错误",
        "lbl_log": "日志:",
        "btn_close": "关闭",
        "btn_open_folder": "打开文件夹",
        "btn_save_report": "保存报告 JSON…",
        "btn_check": "检查 (只读)",
        "status_ready": "就绪 — 选一个 .atom 后点「检查」",
        "status_running": "正在检查…",
        "status_done": "检查完成: {gates} 条门控, {fail} 条 FAIL",
        "status_error": "检查失败: {err}",

        # ── 标题 ──────────────────────────────────────────────────────
        "title": "BSA 移动根 Normalizer / 契约检查",

        # ── 输入区 ────────────────────────────────────────────────────
        "lbl_atom": "Atom 文件:",
        "btn_browse": "选择...",
        "dlg_atom_title": "选择 .atom 文件",
        "ft_atom": "Atom 文件",
        "lbl_army_atom": "大地图 atom（army/hero，可留空）:",
        "lbl_uni": "move_uni 片段（可留空，与上一项二选一）:",
        "dlg_army_atom_title": "选择大地图部队 atom（army_*.atom / hero_*.atom）",
        "dlg_uni_title": "选择零漂移的 move_uni 片段",
        "ft_bsa": "BSA 动画",
        "hint_uni_inputs":
            "两行只填一个（自动互斥）；都留空则自动在同目录找 army_*.atom —— 英雄是 hero_*.atom，自动找不到，需手选。",
        "uni_hint_title": "疑似 uni 的 move（提醒）",
        "uni_hint_body":
            "检查发现：这个 atom 的 move= 指向的剪辑世界行程为零 —— 它很可能其实是"
            "大地图用的 move_uni 零漂移变体，而不是战斗 move。本工具不会替你改名，"
            "也不会改 atom。",
        "uni_hint_row": "· {move} -> 建议改名为 {to}",
        "uni_hint_row_generic":
            "· {move} -> 建议按 _move_uni 的约定改名（工具不替你取名）",
        "uni_hint_how":
            "自己改好文件名后再跑一次：只要那条剪辑还占着 move= 的地址，选了 "
            "move_uni 也不会被采纳；改名腾空地址后，工具才能在 move= 地址上生成"
            "真正的战斗 move。不改名直接重跑 = 白跑。",
        "uni_hint_dont": "不再提醒（记住，写进本工具自己的偏好文件）",
        "uni_hint_ok": "知道了",
        # the turn-slot rule: turn-slot evidence (msgbox, warn-only)
        "turn_slot_title": "转身剪辑与槽位不一致（提醒）",
        "turn_slot_head":
            "下面这些剪辑自己走不走，和它所在的转身槽要求的契约不一致。"
            "工具只提示，不拦截，也不会替你换槽。",
        "turn_slot_added":
            "· {clip}: 源里没有步幅（travel {travel}），KB 的转身契约会新增一个。"
            "代价是可能滑步。",
        "turn_slot_removed":
            "· {clip}: 源里自带步幅（travel {travel}），原地族会把它 staticize 掉。",
        "turn_slot_tail":
            "想保留哪个表演由你决定：换槽、换源，或者就这么用。",
        "hint_same_folder": "⚠ 本窗口要求 atom、bma、bsa 在同一个文件夹（model= 与各 role 的 .bsa 都按 atom 目录解析）。分开放时请用 CLI 的 --bsa-root / --model。缺 bma 时，需要新建 v2.2 文件的步骤会直接报错（不会写 0 包围盒）。",
        "hint_atom": "角色按 atom 里的键识别（不按文件名）；检查模式只读，事件帧写入只在 Fix 模式且需自行勾选。",
        "lbl_input_group": "输入与选项",
        "hint_input_more_down": "▼ 下面还有选项：滚轮，或拖右侧滚动条（也能点它的上下箭头）",
        "hint_input_more_up": "▲ 上面还有选项 —— 已在输入区底部",
        "lbl_model": "模型:",
        "lbl_roles": "识别到的角色:",
        "lbl_model_override": "模型 BMA（可选，仅 death/respawn 门控用）:",
        "btn_pick_model": "选择...",
        "dlg_bma_title": "选择模型 BMA",
        "ft_bma": "BMA 文件",
        "hint_model_override":
            "↑ 上面这一格（模型 BMA）：用于 death/respawn 的量测，也是这一对改写时计算动画包围盒的模型；但它不能替代 atom 声明的模型 —— 其它写回（生成 v2.2 新文件）只认 atom 同目录里的那个 .bma。",
        "model_from_atom": "（来自 atom 的 model=）",
        "model_none": "（atom 未声明 model=）",
        "model_override_active": "（手动覆盖）",
        "lbl_spawnscale": "步幅:",
        "spawnscale_line": "spawnscale {s} → 步幅 {stride}（格 {cell} ÷ spawnscale）",
        "spawnscale_unit": "spawnscale {s} → 步幅 {stride}（未设该键，默认 1.0）",
        "spawnscale_residual":
            "spawnscale={s} ≠ 1：数据侧每个直行边界应带 {stride}，"
            "未补偿则残留 {res}",

        # ── 模式 ──────────────────────────────────────────────────────
        "lbl_mode": "模式:",
        "mode_check": "Check 只读",
        "mode_fix": "Fix 写盘",
        "hint_fix_disabled": "Fix 写盘：勾选后先生成写入计划，确认无误再执行",
        "tab_write": "写入计划 Write",

        # ── write tab ────────────────────────────────────────────────────
        "wr_col_action": "动作",
        "wr_col_file": "文件",
        "wr_col_why": "原因",
        "wr_act_rewrite": "重写",
        "wr_act_create": "新建",
        "wr_summary": "{n} 项 · 备份 {b} 个 · 未写盘",
        "wr_empty": "未选择任何写操作。",
        "wr_plan_failed": "无法生成计划: {note}",
        "btn_plan": "生成计划…",
        "wr_opt_anchor": "锚定 death+respawn 对（先做）",
        "wr_opt_reverse": "再由 death 倒放生成 respawn",
        "wr_note_reverse":
            "倒放产物写到 atom 的 respawn= 声明的那个地址（引擎按键名取剪辑，"
            "写到别处没有东西会加载）。那个地址上已经有文件时**跳过不写**"
            "（不覆盖手工做的 respawn），并在计划表里列成一行灰色「已拒绝」；"
            "只有 atom 没声明 respawn= 时才落一个 <death>_respawn.bsa "
            "旁路文件，并在日志里报出没有任何 atom 引用它。",
        "wr_opt_drop_hold": "丢静卧帧:",
        "btn_execute": "执行写入",
    "btn_gen_fr": "生成 fr",
        "wr_backup_note": "执行前会把每个已存在目标复制为 <name>.lnm（不可跳过）；事件帧写回 .atom 走 atom_cli，只有勾选按钮旁的「写回 atom 时生成 .bak 备份」才保留 <name>.atom.bak。",
        "wr_opt_all":
            "全选（所有 Fix 选项）",
        "wr_opt_fix_family": "重写已存在的家族剪辑（修 spawnscale 根契约）",
        "wr_opt_fill_missing": "补齐 atom 声明但磁盘缺失的剪辑",
        "wr_opt_atom_bak": "写回 atom 时生成 .bak 备份",
        "atom_cli_missing": "找不到 atom_cli.py：事件写回必须经它；请设置 ATOM_CLI 环境变量或选择 atom_cli.py",
        "wr_opt_fix_events": "把事件帧建议写回 atom（会改 atom 文本）",
        "wr_opt_gen_events": "补齐缺失的事件块（声明了角色却没有 ?x 块）",
        "wr_opt_sync_army_uni":
            "写入 uni 通道",

        "wr_opt_sync_army_uni_note":
            "同步大地图位移片段（缺失就生成、漂移就重写），或重建战斗 move（写哪一侧由内核判定 —— 你填 army atom 还是 move_uni只决定取材，不决定方向）；两者指向同一个文件时报错不改",
        "wr_opt_rebuild_seams":
            "重建起停",

        "wr_opt_rebuild_seams_note":
            "start/stop 若其实不是步态（比如是待机拷贝），用 move 步态 + idle 端点的接缝重新合成（帧数由 move 派生 — 与「缺文件」同一条配方）",
        "wr_opt_conform_anchor":
            "对齐 idle 基准姿态",

        "wr_opt_conform_anchor_note":
            "（rare/attack/cast/damage…）：给这些剪辑补上「基准姿态 → 首帧」和「末帧 → 基准姿态」的过渡段。引擎换 clip 是硬切、没有 crossfade，过渡只能烘进资产。**按原文件名就地改写**，原件备份为 <clip>.bsa.lnm（已存在的 .lnm 不会被覆盖），所以 atom 的 role= 不用改。仍需手工 +N（N 见日志）：attachments 的 frame=A/B、该角色的 /r:START:END，以及 @damage/@death —— 事件 pass 用的是常数 2.0，不会自动跟着走",
        "wr_opt_loop_close":
            "闭合 move 循环接缝（loop-close）",
        "wr_opt_align_flight_y":
            "对齐飞行族高度基线（bone3.y）",
        "wr_opt_align_flight_y_note":
            "仅对声明了 flight= 的单位、且与“生成飞行族”一起用：把飞行循环（以及 waft / divert）的 bone3.y 整体平移到 takeoff / descent 落点的高度，形状不变。默认关（只报告不一致），因为这是源资产的基线问题（H7 的 Fly_Loop = -1.193，其余为 0）。",
        "wr_opt_gen_boxes":
            "生成动画包围盒（v2.2 的 3 个盒）",
        "wr_opt_gen_boxes_note":
            "默认关：覆盖时把旧盒的 76 字节原样搬过去（不解释、不重算、不写零）；新建件没有旧盒可搬就不带盒（v2.0，引擎用模型静态盒）。勾选后才按模型重算/继承，算不出就拒绝（不写 0 盒）。",
        "wr_opt_gen_flight":
            "生成飞行族（flight / takeoff / descent / ld·rdivert / waft）",
        "wr_opt_gen_flight_note":
            "只在 atom 声明了 flight= 时可选：缺失的飞行剪辑以本单位的 flight 循环为基准生成（waft = 3 份，引擎的退化路径）；已存在的只重锚根链 z，高度曲线不动。",
        "hint_flight_disabled": "切到 Fix 模式才能生成飞行族。",
        "hint_flight_unavailable": "这个 atom 没有声明 flight=：没有飞行族可生成（选项已灰掉）。",
        "hint_flight_off": "勾选后生成缺失的飞行剪辑；已存在的只重锚根链。",
        "hint_flight_ready": "将生成缺失的飞行剪辑，并重锚已声明的那些（bone3.z、b2 车道；深根载体的水平位移归位，高度曲线保留）。",
        "wr_opt_loop_close_note":
            "（move / move_uni）：末帧 body 混向自身首帧，根链与帧数不动（-STRIDE 与 fr 不变）。包括非生成（源）clip。",
        "uni_opt_short": "写入 uni 通道",
        "plan_refuse_no_move_src":
            "声明的剪辑缺失，且没有 move 剪辑可作合成源",
        "plan_refuse_no_attack_src":
            "声明的 rush 缺失，且 atom 没声明 attack 剪辑可作合成源 —— "
            "rush 的源是 attack 表演（；move 明确禁止作源）",
        "plan_refuse_uni_available":
            "声明的 move 缺失 —— 已找到可用的 move_uni：{uni}；勾上 Fix 组里的"
            "「{opt}」后重新生成计划，就会从它重建战斗 move",
        "plan_refuse_uni_bad":
            "声明的 move 缺失 —— 找到的 {uni} 不能承载根链（{err}）",
        "plan_refuse_seam_no_move":
            "勾了「重建起停」，但盘上没有 move 剪辑可作素材 —— 不重建"
            "（先把 move 补上）",
        "hint_fix_on": "Fix 通道改写 BSA —— 这正是本工具的职责（补齐缺失 + 修 spawnscale）。Fix 通道不改 atom 文本（唯一例外是事件帧开关：经 atom_cli 写回，可选生成 .atom.bak）；每个已存在目标都会先备份为 .lnm，失败自动回滚。",
        "wr_hdr_fix": "根契约修复（Fix 通道）",
        "wr_hdr_p2": "death/respawn 通道（P2）",
        "wr_hdr_rig": "其他选项",
        "wr_opt_rush_no_stop": "不在 rush 前面加 stop",
        "wr_opt_rush_no_stop_note":
            "KB 默认在 rush 前面接 stop；仅在确定使用的 rush 本身是「停下再攻击」，或者是「一直没停过」的连续冲锋攻击（如 rush=move 的情况）时才无需勾选，否则不要勾选。",
        "wr_opt_rig_repair":
            "插入 rootdummy → dummy01 → bip01 三虚拟骨，并把场景根下的每条顶层分支改挂到 bip01 下",
        "wr_opt_allow_idle_move":
            "允许从 idle 合成 move / 重建 start·stop（危险 opt-in）",
        "wr_opt_allow_idle_move_warn":
            "⚠ 危险：没有可用 move 时，用 idle 当作 move，并把 start/stop 一起重建去接它（对应 H6 缺 Move 时引擎循环 Idle）。除非你明确知道自己在做什么，否则不要选！需同时勾选 Fix 通道（或补齐缺失）。",
        "hint_rig_disabled":
            "Fix 模式专用：先在检查模式跑一次；检查判定骨架无法表达根契约后，这里才可选",
        "hint_rig_unneeded": "最近一次检查没有判定需要修骨架，这里无需勾选",
        "hint_rig_needed":
            "检查判定需要修骨架（{n} 骨 / 场景根 {kids} 条分支 / 声明车道覆盖 {cov}）。计划只包含骨架修复（模型 + 全部剪辑）；执行完请重新检查，再修 family。",
        "hint_rig_ticked":
            "计划里只有骨架修复（模型 + 全部剪辑）。执行完请重新检查，再修 family",
        "hint_rig_done": "骨架已修复：请重新检查一次，然后再修 family",
        "plan_refuse_rig_unneeded":
            "修骨架：不需要（骨架已带 1/2/3 链，且场景根只有一条分支）",
        "plan_refuse_rig_alone":
            "骨架修复必须单独执行（family 的车道测量基于修复前的骨号），本次已跳过其它写入选项",
        "plan_refuse_shared_file":
            "两个角色共用同一个文件（{roles}）—— 必须人工改接线；本工具从不编辑 "
            "atom，也不会替你挑一个赢家",
        "plan_refuse_unreadable": "文件读不出来（已损坏，或者根本不是 BSA）",
        "plan_refuse_recipe": "这条剪辑的配方被拒绝：{detail}",
        "plan_refuse_error": "计划期异常：{type}: {detail}",
        "plan_refuse_no_recipe_idle":
            "原子声明了但文件不存在，而 idle 没有合成配方（idle 由重定向管线产出，"
            "不从 move 合成）",
        "plan_rush_missing_no_synth":
            "声明了 rush 但文件缺失 —— 不合成（引擎原生回退 stop → attack）",
        "plan_refuse_neither_idle_nor_move":
            "原子声明了但文件不存在，而且盘上既没有 idle 也没有 move 可作合成源",
        "plan_refuse_respawn_exists":
            "atom 的 respawn= 已经指向一个存在的文件（{name}）；反向写入被跳过，"
            "以免覆盖手工做的 respawn —— 删掉那个文件、或清空 respawn=，才会写",
        "wr_act_rig": "修骨架",
        "wr_act_refused": "拒绝",
        "wr_refused": "拒绝 {n} 项（不改接线，需人工处理）",
        "wr_refused_row": "拒绝: {path} — {reason}",
        "confirm_write_title": "确认写入",
        "confirm_write_body":
            "即将修改 {n} 个文件:\n\n{files}\n\n"
            "这些是游戏数据目录下的文件。\n"
            "备份: {b} 个 .lnm 副本\n\n"
            "确定要继续吗?",
        "confirm_write_body_title": "确认写入（会修改原版数据）",
        "write_running": "正在写入…",
        "write_done": "写入完成: {n} 个文件, 校验 {v} 个",
        "write_done_title": "写入完成",
        "write_done_body": "已写入 {n} 个文件，读回校验 {v} 个。\n\n"
                           "atom 文本未被修改。已存在目标均留有 .lnm 备份。",
        "write_failed": "写入失败: {err}",
        "write_failed_title": "写入失败",
        "write_failed_body": "写入未完成：\n\n{err}\n\n"
                             "已从 .lnm 回滚，不留半应用状态。",
        "write_restored": "已从 .lnm 回滚 {n} 个文件",
        "wr_verified": "读回校验",
        "wr_backup_made": "备份",

        # ── UTF-16 atom 警告 ──────────────────────────────────────────
        "utf16_title": "Atom 编码警告",
        "utf16_msg":
            "该 atom 是 UTF-16LE（带 BOM）。\n\n"
            "本工具按 UTF-8 解析 atom，会得到空角色集并报出误导性的\n"
            "「move present」失败。\n\n"
            "引擎是否支持 UTF-16 atom 目前尚未取得确凿证据，\n"
            "因此本工具不会自动猜测转换。\n\n"
            "请改用 UTF-8 编码的 atom 文件。",

        # ── 标签页 ────────────────────────────────────────────────────
        "tab_gates": "门控 Gates",
        "tab_family": "家族 Family",
        "tab_boundaries": "边界 Boundaries",
        "tab_events": "事件帧 Events",
        "tab_reverse": "倒放 Reverse",

        # ── Reverse tab ─────────────────────────────────────────────────
        "rev_section_src": "源 death 剪辑",
        "rev_section_sim": "模拟倒放（只读，不写盘）",
        "rev_section_wired": "已接线的 respawn",
        "rev_item": "项",
        "rev_value": "值",
        "rev_fc": "帧数",
        "rev_bc": "骨数",
        "rev_version": "版本",
        "rev_trail": "trail 字节",
        "rev_path": "路径",
        "rev_seam": "接缝恒等",
        "rev_qnorm": "四元数模长 1±1e-3",
        "rev_nan": "无 NaN/inf",
        "rev_negdot": "相邻 dot<0 对数",
        "rev_negdot_ok": "倒序后保持不变",
        "rev_norm_range": "模长区间",
        "rev_worst_deg": "最大相邻夹角",
        "rev_seam_detail": "接缝说明",
        "rev_warnings": "警告",
        "rev_wired": "已接线",
        "rev_kind": "与模拟倒放的关系",
        "rev_rt0": "respawn.f0 == death.fN",
        "rev_rtn": "respawn.fN == death.f0",
        "rev_hint_synth":
            "「合成」是合法的 respawn 来源（death_pair_anchor，世界空间 ≤0.30 "
            "容差），因此「是否倒放」只如实标注、不作为门控。",
        "rev_hint_write":
            "写盘生成 respawn 属 P2：需先按顺序做 death_pair_anchor 修正，"
            "再倒放。",
        "rev_col_summary": "只读预览",
        "rev_unavailable": "（无 death 剪辑，无法预览）",
        "rev_val_yes": "是",
        "rev_val_no": "否",

        # ── Gates 表 ──────────────────────────────────────────────────
        "col_gate": "门控项",
        "col_result": "结果",
        "col_detail": "详情",
        "res_ok": "OK",
        "res_fail": "FAIL",
        "gate_col_summary": "共 {gates} 条, {ok} 通过, {fail} 失败",

        # ── Family 表 ─────────────────────────────────────────────────
        "col_role": "角色",
        "col_file": "文件",
        "col_fc": "帧数",
        "col_b2z": "bone2 z",
        "col_b3z": "bone3 z  f0→fN",
        "col_static": "静态根",
        "val_yes": "是",
        "val_no": "否",
        "family_col_summary": "{n} 个角色",

        # ── Boundaries 表 ─────────────────────────────────────────────
        "col_boundary": "边界",
        "col_value": "实测跳变",
        "col_expect": "期望",
        "boundaries_col_summary": "全部期望 +{stride}（格 {cell} ÷ spawnscale）",

        # ── Events 表 ─────────────────────────────────────────────────
        "col_block": "事件块",
        "col_old": "原值",
        "col_new": "建议值",
        "events_col_summary": "{n} 条事件帧建议（check 模式不写盘）",
        "events_col_skipped": "{n} 个角色被守卫跳过",
        "events_row_skipped": "跳过: {reason}",
        "events_none": "无事件帧变更。",

        # ── 状态栏 ────────────────────────────────────────────────────
        "status_writes": "写入 {n} 个文件",
        "status_writes_zero": "写入 0 个文件（只读）",

        # ── 报告 ──────────────────────────────────────────────────────
        "report_saved": "报告已保存: {path}",
        "report_failed": "报告保存失败: {err}",

        # ── 内容警告 ──────────────────────────────────────────────────
        "lbl_content_warn": "内容警告（源数据问题, 非门控失败）:",
        "warn_none": "（无）",
    },

    "en": {
        # ── common ────────────────────────────────────────────────────
        "lang_label": "Language:",
        "notice": "Notice",
        "input_error": "Input error",
        "lbl_log": "Log:",
        "btn_close": "Close",
        "btn_open_folder": "Open folder",
        "btn_save_report": "Save report JSON…",
        "btn_check": "Check (read-only)",
        "status_ready": "Ready — pick a .atom and press Check",
        "status_running": "Checking…",
        "status_done": "Done: {gates} gates, {fail} FAIL",
        "status_error": "Check failed: {err}",

        # ── title ─────────────────────────────────────────────────────
        "title": "BSA Locomotion Root Normalizer / Contract Check",

        # ── input ─────────────────────────────────────────────────────
        "lbl_atom": "Atom file:",
        "btn_browse": "Browse…",
        "dlg_atom_title": "Select an .atom file",
        "ft_atom": "Atom file",
        "lbl_army_atom": "Adventure-map atom (army/hero, optional):",
        "lbl_uni": "move_uni clip (optional, alternative to the row above):",
        "dlg_army_atom_title":
            "Select the adventure-map atom (army_*.atom / hero_*.atom)",
        "dlg_uni_title": "Select the drift-free move_uni clip",
        "ft_bsa": "BSA animation",
        "hint_uni_inputs":
            "Fill at most one of the two rows (the other clears); both empty = look for army_*.atom beside the atom -- heroes use hero_*.atom and must be picked by hand.",
        "uni_hint_title": "A move that looks like a move_uni",
        "uni_hint_body":
            "The clip this atom wires as move= nets zero world travel -- it is "
            "most likely the drift-free move_uni variant rather than a combat "
            "move. This tool will not rename anything or edit the atom.",
        "uni_hint_row": "- {move} -> suggested new name: {to}",
        "uni_hint_row_generic":
            "- {move} -> rename it following the _move_uni convention (this "
            "tool picks no name)",
        "uni_hint_how":
            "Rename it yourself, then re-run: while that clip still occupies "
            "the move= address a move_uni selection is ignored, and only a "
            "freed address lets the tool rebuild a real combat move there. "
            "Re-running without renaming changes nothing.",
        "uni_hint_dont":
            "Do not remind me again (remembered in this tool's own preferences)",
        "uni_hint_ok": "Got it",
        # the turn-slot rule: turn-slot evidence (msgbox, warn-only)
        "turn_slot_title": "Turn clip and slot disagree (notice)",
        "turn_slot_head":
            "These clips do/don't travel, which disagrees with what their turn "
            "slot asks for. This tool only warns: it refuses nothing and "
            "re-channels nothing.",
        "turn_slot_added":
            "- {clip}: the source carries no stride (travel {travel}); the KB "
            "turn contract adds one. Cost: foot slide.",
        "turn_slot_removed":
            "- {clip}: the source carries a stride (travel {travel}); the "
            "in-place family staticizes it away.",
        "turn_slot_tail":
            "Which performance to keep is your call: change the slot, change "
            "the source, or use it as is.",
        "hint_same_folder": "! this window needs atom, bma and bsa in the same folder (model= and every role .bsa resolve relative to the atom). When they are split, use the CLI's --bsa-root / --model. With no bma, any step that has to create a new v2.2 clip fails outright (no zero box is written).",
        "hint_atom": "Roles come from the atom's own keys, not from filenames. Check mode writes nothing; the event-frame write is Fix-mode only and needs its own tick.",
        "lbl_input_group": "Inputs & options",
        "hint_input_more_down": "▼ more options below: mouse wheel, or drag the scrollbar at right (its arrows work too)",
        "hint_input_more_up": "▲ more options above -- you are at the bottom of the input area",
        "lbl_model": "Model:",
        "lbl_roles": "Roles detected:",
        "lbl_model_override": "Model BMA (optional, death/respawn gates only):",
        "btn_pick_model": "Browse…",
        "dlg_bma_title": "Select a model BMA",
        "ft_bma": "BMA file",
        "hint_model_override":
            "^ the entry above (Model BMA): used for the death/respawn measurement and as the box source when that pair is rewritten; it does NOT stand in for the model the atom declares -- other writes (a new v2.2 clip) use only the .bma next to the atom.",
        "model_from_atom": "(from the atom's model=)",
        "model_none": "(atom declares no model=)",
        "model_override_active": "(manual override)",
        "lbl_spawnscale": "Stride:",
        "spawnscale_line": "spawnscale {s} -> stride {stride} "
                           "(cell {cell} / spawnscale)",
        "spawnscale_unit": "spawnscale {s} -> stride {stride} "
                           "(key absent, default 1.0)",
        "spawnscale_residual":
            "spawnscale={s} != 1: the data must carry {stride} per "
            "straight boundary; uncompensated residual {res}",

        # ── mode ──────────────────────────────────────────────────────
        "lbl_mode": "Mode:",
        "mode_check": "Check (read-only)",
        "mode_fix": "Fix (writes)",
        "hint_fix_disabled": "Fix (writes): tick the options, review the plan, then execute",
        "tab_write": "Write plan",

        # ── write tab ────────────────────────────────────────────────────
        "wr_col_action": "Action",
        "wr_col_file": "File",
        "wr_col_why": "Why",
        "wr_act_rewrite": "rewrite",
        "wr_act_create": "create",
        "wr_summary": "{n} item(s) · {b} to back up · nothing written yet",
        "wr_empty": "No write operation selected.",
        "wr_plan_failed": "Could not build a plan: {note}",
        "btn_plan": "Build plan…",
        "wr_opt_anchor": "anchor the death+respawn pair (first)",
        "wr_opt_reverse": "then generate respawn by reversing death",
        "wr_note_reverse":
            "The reversal is written to the path the atom's respawn= declares "
            "(the engine fetches the clip by key name; a clip written anywhere "
            "else is loaded by nothing). If a file is already there it is "
            "SKIPPED, never overwritten -- that would destroy a hand-made "
            "respawn -- and the plan shows a grey 'refused' row instead. Only "
            "when the atom declares no respawn= does the output land in a "
            "<death>_respawn.bsa side file, and the log reports that nothing "
            "references it.",
        "wr_opt_drop_hold": "drop hold:",
        "btn_execute": "Execute write",
    "btn_gen_fr": "Generate fr",
        "wr_backup_note": "Before writing, every existing target is copied to <name>.lnm. This cannot be skipped. Event-frame writes go through atom_cli; a <name>.atom.bak is kept only when the .bak checkbox beside the Check button is ticked.",
        "wr_opt_all":
            "Select all (every Fix option)",
        "wr_opt_fix_family": "rewrite family clips that exist (fix the spawnscale root contract)",
        "wr_opt_fill_missing": "create clips the atom declares but that are missing",
        "wr_opt_atom_bak": "create a .bak backup when writing the atom",
        "atom_cli_missing": "atom_cli.py not found: atom event writes must go through it; set ATOM_CLI or pick atom_cli.py",
        "wr_opt_fix_events": "write the event-frame proposals back into the atom (edits the atom text)",
        "wr_opt_gen_events": "create event blocks that are missing (role declared, no ?x block)",
        "wr_opt_sync_army_uni":
            "write the uni channel",

        "wr_opt_sync_army_uni_note":
            "sync the adventure-map clip (create when missing, rewrite when it drifts) or rebuild the combat move. Which side is written is the kernel's call -- filling the army-atom or the move_uni box only picks the source, not the direction. Refuses when the two share one file",
        "wr_opt_rebuild_seams":
            "rebuild start/stop",

        "wr_opt_rebuild_seams_note":
            "when they are not really the gait (e.g. idle copies), re-synthesise them from the move's gait with the idle endpoints baked in (frame count derived from move -- the same recipe a missing clip gets)",
        "wr_opt_conform_anchor":
            "align the idle base pose",

        "wr_opt_conform_anchor_note":
            " (rare/attack/cast/damage...): pad those clips with a 'base pose -> first frame' and 'last frame -> base pose' transition. The engine hard-cuts clips with no crossfade , so the transition can only be baked into the asset. The clips are rewritten **in place under their own names**, the original kept as <clip>.bsa.lnm (an existing .lnm is never clobbered), so the atom's role= needs no change. Still shift by +N by hand (N is in the log): the attachments frame=A/B, the role's /r:START:END, and @damage/@death -- the event pass uses the constant 2.0 and does not follow the ramp ",
        "wr_opt_loop_close":
            "close the move loop seam (loop-close)",
        "wr_opt_align_flight_y":
            "Align the flight family's height baseline (bone3.y)",
        "wr_opt_align_flight_y_note":
            "For units that declare flight= and used together with 'Generate the flight family': shifts the flight loop (and its waft/divert copies) in bone3.y so it meets the height the takeoff/descent transitions land on, shape unchanged. Default OFF (mismatch is only reported) because this is a source-asset baseline problem (H7's Fly_Loop = -1.193, the rest 0).",
        "wr_opt_gen_boxes":
            "Author the animation boxes (the 3 AABBs of a v2.2 clip)",
        "wr_opt_gen_boxes_note":
            "Default OFF: an overwrite carries the old box's 76 bytes verbatim (not interpreted, not recomputed, never zeroed); a NEW clip has no old box to carry, so it is written without one (v2.0, the engine uses the model's static box). Tick to compute/inherit by policy; if it cannot, the write is refused (never 72 zeros).",
        "wr_opt_gen_flight":
            "Generate the flight family (flight / takeoff / descent / ld-rdivert / waft)",
        "wr_opt_gen_flight_note":
            "Only selectable when the atom declares flight=: a missing flight clip is generated from the unit's own flight loop (waft = 3 copies, the engine's fallback); an existing one is only re-anchored on bone3.z, its height curve is untouched.",
        "hint_flight_disabled": "Switch to Fix mode to generate the flight family.",
        "hint_flight_unavailable": "This atom declares no flight=: there is no flight family to generate (option disabled).",
        "hint_flight_off": "Tick to generate the missing flight clips; existing ones are only re-anchored.",
        "hint_flight_ready": "Will generate the missing flight clips and re-anchor the declared ones (bone3.z, b2 lane; deep-root carrier horizontal reset, height curve kept).",
        "wr_opt_loop_close_note":
            " (move / move_uni): the tail blends to the clip's own frame 0; root chain and frame count are untouched (-STRIDE and fr unchanged). Includes source (non-generated) clips.",
        "uni_opt_short": "write the uni channel",
        "plan_refuse_no_move_src":
            "declared but absent, and there is no move clip to synthesise from",
        "plan_refuse_no_attack_src":
            "declared rush is absent, and the atom declares no attack clip to "
            "synthesise it from -- the rush's source is the attack performance "
            "(a move clip is explicitly not a valid source)",
        "plan_refuse_uni_available":
            "declared move is missing -- a usable move_uni was found: {uni}; "
            "tick \"{opt}\" in the Fix group and build the plan again to "
            "rebuild the combat move from it",
        "plan_refuse_uni_bad":
            "declared move is missing -- the {uni} found cannot carry a root "
            "chain ({err})",
        "plan_refuse_seam_no_move":
            "\"rebuild start/stop\" is ticked, but there is no move clip on "
            "disk to rebuild from -- not rebuilt (create the move first)",
        "hint_fix_on": "The Fix channel rewrites BSAs -- that is this tool's job (fill the gaps + fix spawnscale). It never edits the atom text (the one exception is the opt-in event-frame checkbox, which writes through atom_cli and optionally keeps .atom.bak); every existing target is backed up to .lnm first and rolled back on failure.",
        "wr_hdr_fix": "root contract fix (Fix channel)",
        "wr_hdr_p2": "death/respawn channel (P2)",
        "wr_hdr_rig": "Other options",
        "wr_opt_rush_no_stop": "Do not prepend stop to rush",
        "wr_opt_rush_no_stop_note":
            "KB prepends stop to rush by default; tick only when the rush you use is itself a stop-then-attack or a continuous uninterrupted charge attack (e.g. rush=move); otherwise leave it unticked.",
        "wr_opt_rig_repair":
            "insert rootdummy -> dummy01 -> bip01 and attach every top-level "
            "branch under bip01",
        "wr_opt_allow_idle_move":
            "Allow synthesizing move from idle / rebuilding start·stop (dangerous opt-in)",
        "wr_opt_allow_idle_move_warn":
            "⚠ DANGER: when no usable move exists, use idle as the move and rebuild start/stop to connect to it (matches H6 looping Idle when Move is missing). Do NOT select this unless you know exactly what you are doing! Requires the Fix channel (or fill missing).",
        "hint_rig_disabled":
            "Fix mode only: run a check first; this becomes selectable once "
            "the check says the rig cannot express the root contract",
        "hint_rig_unneeded":
            "The last check did not ask for a rig repair - nothing to tick here",
        "hint_rig_needed":
            "The check says the rig needs repair ({n} bones / {kids} top-level branch(es) / declared lane coverage {cov}). The plan holds the rig repair alone (model + all clips); run the check again afterwards, then fix the family.",
        "hint_rig_ticked":
            "The plan will hold the rig repair alone (model + all clips). Run "
            "the check again afterwards, then fix the family",
        "hint_rig_done": "Rig repaired: run the check again, then fix the family",
        "plan_refuse_rig_unneeded":
            "rig repair: not needed (the chain is at 1/2/3 with a single "
            "top-level branch)",
        "plan_refuse_rig_alone":
            "the rig repair must run alone (the family's lane measurements "
            "belong to the bone numbering from before the repair); the other "
            "write options were skipped",
        "plan_refuse_shared_file":
            "two roles share one file ({roles}) -- a human must rewire the "
            "atom; this tool never edits it and will not pick a winner",
        "plan_refuse_unreadable":
            "the file cannot be read (damaged, or not a BSA at all)",
        "plan_refuse_recipe": "the recipe refused this clip: {detail}",
        "plan_refuse_error":
            "unexpected error while planning: {type}: {detail}",
        "plan_refuse_no_recipe_idle":
            "declared but absent, and idle has no synthesis recipe (idle is "
            "produced by the retarget pipeline, not from move)",
        "plan_rush_missing_no_synth":
            "declared rush is absent -- not synthesised (the engine falls back to stop -> attack)",
        "plan_refuse_neither_idle_nor_move":
            "declared but absent, and there is neither an idle nor a move "
            "clip to synthesise from",
        "plan_refuse_respawn_exists":
            "the atom's respawn= already points at an existing file ({name}); "
            "the reversal is skipped so a hand-made respawn is not "
            "overwritten -- delete that file, or clear the atom's respawn=, "
            "to let the reversal fill it",
        "wr_act_rig": "rig fix",
        "wr_act_refused": "refused",
        "wr_refused": "{n} refused (no rewiring; needs a human)",
        "wr_refused_row": "refused: {path} - {reason}",
        "confirm_write_title": "Confirm write",
        "confirm_write_body":
            "About to modify {n} file(s):\n\n{files}\n\n"
            "These live in the game data directory.\n"
            "Backups: {b} .lnm copies\n\n"
            "Continue?",
        "confirm_write_body_title": "Confirm write (modifies original data)",
        "write_running": "Writing…",
        "write_done": "Write finished: {n} file(s), {v} verified",
        "write_done_title": "Write finished",
        "write_done_body": "Wrote {n} file(s), verified {v} by read-back.\n\n"
                           "The .atom text was not modified. Every "
                           "pre-existing target has a .lnm backup.",
        "write_failed": "Write failed: {err}",
        "write_failed_title": "Write failed",
        "write_failed_body": "The write did not complete:\n\n{err}\n\n"
                             "Rolled back from .lnm -- no half-applied state "
                             "was left behind.",
        "write_restored": "rolled back {n} file(s) from .lnm",
        "wr_verified": "read-back",
        "wr_backup_made": "backup",

        # ── UTF-16 atom warning ───────────────────────────────────────
        "utf16_title": "Atom encoding warning",
        "utf16_msg":
            "This atom is UTF-16LE (with BOM).\n\n"
            "This tool parses atoms as UTF-8, so it would end up with an "
            "empty role set and report a misleading\n"
            "'move present' failure.\n\n"
            "Whether the engine accepts UTF-16 atoms is not yet established "
            "by hard evidence,\nso this tool will not guess a conversion.\n\n"
            "Please use a UTF-8 encoded atom.",

        # ── tabs ──────────────────────────────────────────────────────
        "tab_gates": "Gates",
        "tab_family": "Family",
        "tab_boundaries": "Boundaries",
        "tab_events": "Event frames",
        "tab_reverse": "Reversal",

        # ── Reverse tab ─────────────────────────────────────────────────
        "rev_section_src": "source death clip",
        "rev_section_sim": "simulated reversal (read-only, writes nothing)",
        "rev_section_wired": "wired respawn clip",
        "rev_item": "Item",
        "rev_value": "Value",
        "rev_fc": "frames",
        "rev_bc": "bones",
        "rev_version": "version",
        "rev_trail": "trail bytes",
        "rev_path": "path",
        "rev_seam": "seam identity",
        "rev_qnorm": "quaternion norm 1+-1e-3",
        "rev_nan": "no NaN/inf",
        "rev_negdot": "adjacent dot<0 pairs",
        "rev_negdot_ok": "preserved by reversal",
        "rev_norm_range": "norm range",
        "rev_worst_deg": "worst adjacent angle",
        "rev_seam_detail": "seam detail",
        "rev_warnings": "warnings",
        "rev_wired": "wired",
        "rev_kind": "relation to the simulation",
        "rev_rt0": "respawn.f0 == death.fN",
        "rev_rtn": "respawn.fN == death.f0",
        "rev_hint_synth":
            "\"synthesized\" is a legitimate respawn source (death_pair_anchor, "
            "world-space tolerance 0.30), so whether the pair is a reversal is "
            "reported but never gated.",
        "rev_hint_write":
            "Writing a respawn is a P2 action and must follow the death pair "
            "correction first, then the reversal.",
        "rev_col_summary": "read-only preview",
        "rev_unavailable": "(no death clip wired, cannot preview)",
        "rev_val_yes": "yes",
        "rev_val_no": "no",

        # ── gates table ───────────────────────────────────────────────
        "col_gate": "Gate",
        "col_result": "Result",
        "col_detail": "Detail",
        "res_ok": "OK",
        "res_fail": "FAIL",
        "gate_col_summary": "{gates} total, {ok} passed, {fail} failed",

        # ── family table ──────────────────────────────────────────────
        "col_role": "Role",
        "col_file": "File",
        "col_fc": "Frames",
        "col_b2z": "bone2 z",
        "col_b3z": "bone3 z  f0→fN",
        "col_static": "Static root",
        "val_yes": "yes",
        "val_no": "no",
        "family_col_summary": "{n} roles",

        # ── boundaries table ──────────────────────────────────────────
        "col_boundary": "Boundary",
        "col_value": "Measured jump",
        "col_expect": "Expected",
        "boundaries_col_summary": "All expect +{stride} (cell {cell} / spawnscale)",

        # ── events table ──────────────────────────────────────────────
        "col_block": "Event block",
        "col_old": "Current",
        "col_new": "Proposed",
        "events_col_summary": "{n} event-frame proposals (check writes nothing)",
        "events_col_skipped": "{n} role(s) skipped by the guards",
        "events_row_skipped": "skipped: {reason}",
        "events_none": "No event-frame changes.",

        # ── status bar ────────────────────────────────────────────────
        "status_writes": "wrote {n} file(s)",
        "status_writes_zero": "wrote 0 file(s) (read-only)",

        # ── report ────────────────────────────────────────────────────
        "report_saved": "Report saved: {path}",
        "report_failed": "Could not save report: {err}",

        # ── content warnings ──────────────────────────────────────────
        "lbl_content_warn": "Content warnings (source-data issues, not gate failures):",
        "warn_none": "(none)",
    },

    "ru": {
        # ── общее ─────────────────────────────────────────────────────
        "lang_label": "Язык:",
        "notice": "Уведомление",
        "input_error": "Ошибка ввода",
        "lbl_log": "Журнал:",
        "btn_close": "Закрыть",
        "btn_open_folder": "Открыть папку",
        "btn_save_report": "Сохранить отчёт JSON…",
        "btn_check": "Проверить (только чтение)",
        "status_ready": "Готово — выберите .atom и нажмите «Проверить»",
        "status_running": "Проверка…",
        "status_done": "Готово: проверок {gates}, ошибок {fail}",
        "status_error": "Проверка не удалась: {err}",

        # ── заголовок ─────────────────────────────────────────────────
        "title": "BSA Нормализатор корня походки / проверка контракта",

        # ── ввод ──────────────────────────────────────────────────────
        "lbl_atom": "Файл atom:",
        "btn_browse": "Обзор…",
        "dlg_atom_title": "Выберите файл .atom",
        "ft_atom": "Файл atom",
        "lbl_army_atom": "Atom карты приключений (army/hero, необязательно):",
        "lbl_uni": "Клип move_uni (необязательно, вместо строки выше):",
        "dlg_army_atom_title":
            "Выберите atom карты приключений (army_*.atom / hero_*.atom)",
        "dlg_uni_title": "Выберите клип move_uni без дрейфа",
        "ft_bsa": "Анимация BSA",
        "hint_uni_inputs":
            "Заполните не более одной из двух строк (вторая очистится); обе пусты = поиск army_*.atom рядом с atom — у героев файл называется hero_*.atom, его выбирают вручную.",
        "uni_hint_title": "move, похожий на move_uni",
        "uni_hint_body":
            "Клип, назначенный в move=, имеет нулевой ход по миру — скорее всего "
            "это вариант move_uni без дрейфа, а не боевой move. Инструмент сам "
            "ничего не переименовывает и не правит atom.",
        "uni_hint_row": "- {move} -> предлагаемое имя: {to}",
        "uni_hint_row_generic":
            "- {move} -> переименуйте по соглашению _move_uni (имя инструмент "
            "не придумывает)",
        "uni_hint_how":
            "Переименуйте сами и запустите снова: пока клип занимает адрес move=, "
            "выбор move_uni игнорируется, и только освобождённый адрес позволит "
            "инструменту собрать настоящий боевой move. Запуск без "
            "переименования ничего не изменит.",
        "uni_hint_dont":
            "Больше не напоминать (запоминается в настройках инструмента)",
        "uni_hint_ok": "Понятно",
        # the turn-slot rule: turn-slot evidence (msgbox, warn-only)
        "turn_slot_title": "Клип поворота не совпадает со слотом (замечание)",
        "turn_slot_head":
            "Эти клипы сами сдвигают (или не сдвигают) тело, а слот поворота "
            "требует другого. Инструмент только предупреждает: ничего не "
            "блокирует и не переключает.",
        "turn_slot_added":
            "- {clip}: в исходнике нет шага (travel {travel}); контракт "
            "поворота KB добавит его. Цена: скольжение стоп.",
        "turn_slot_removed":
            "- {clip}: в исходнике есть шаг (travel {travel}); семейство "
            "поворота на месте уберёт его через staticize.",
        "turn_slot_tail":
            "Какой спектакль оставить — решаете вы: сменить слот, сменить "
            "источник или использовать как есть.",
        "hint_same_folder": "! это окно требует, чтобы atom, bma и bsa лежали в одной папке (model= и все .bsa ролей ищутся рядом с atom). Если они разложены иначе, используйте в CLI --bsa-root / --model. Без bma шаг, создающий новый клип v2.2, завершается ошибкой (нулевой бокс не пишется).",
        "hint_atom": "Роли берутся из ключей самого atom, а не из имён файлов. Проверка ничего не пишет; запись кадров событий — только в режиме Fix и по явной отметке.",
        "lbl_input_group": "Ввод и параметры",
        "hint_input_more_down": "▼ ниже есть ещё параметры: колесо мыши или полоса прокрутки справа (и её стрелки)",
        "hint_input_more_up": "▲ выше есть ещё параметры — вы внизу области ввода",
        "lbl_model": "Модель:",
        "lbl_roles": "Найденные роли:",
        "lbl_model_override": "BMA модели (необязательно, только для проверок death/respawn):",
        "btn_pick_model": "Обзор…",
        "dlg_bma_title": "Выберите BMA модели",
        "ft_bma": "Файл BMA",
        "hint_model_override":
            "↑ поле выше (BMA модели): используется для измерения death/respawn и как источник боксов при перезаписи этой пары; оно НЕ заменяет модель из atom -- остальные записи (новый клип v2.2) берут только .bma рядом с atom.",
        "model_from_atom": "(из model= в atom)",
        "model_none": "(в atom нет model=)",
        "model_override_active": "(ручное переопределение)",
        "lbl_spawnscale": "Шаг:",
        "spawnscale_line": "spawnscale {s} -> шаг {stride} "
                           "(клетка {cell} / spawnscale)",
        "spawnscale_unit": "spawnscale {s} -> шаг {stride} "
                           "(ключ отсутствует, по умолчанию 1.0)",
        "spawnscale_residual":
            "spawnscale={s} != 1: данные должны нести {stride} на каждой "
            "прямой границе; нескомпенсированный остаток {res}",

        # ── режим ─────────────────────────────────────────────────────
        "lbl_mode": "Режим:",
        "mode_check": "Проверка (только чтение)",
        "mode_fix": "Исправить (запись)",
        "hint_fix_disabled": "Исправить (запись): отметьте параметры, проверьте план, затем выполните",
        "tab_write": "План записи",

        # ── write tab ────────────────────────────────────────────────────
        "wr_col_action": "Действие",
        "wr_col_file": "Файл",
        "wr_col_why": "Зачем",
        "wr_act_rewrite": "перезапись",
        "wr_act_create": "создание",
        "wr_summary": "пунктов: {n} · к резервированию: {b} · пока ничего не записано",
        "wr_empty": "Операция записи не выбрана.",
        "wr_plan_failed": "Не удалось построить план: {note}",
        "btn_plan": "Построить план…",
        "wr_opt_anchor": "привязать пару death+respawn (сначала)",
        "wr_opt_reverse": "затем получить respawn разворотом death",
        "wr_note_reverse":
            "Результат разворота записывается по адресу, объявленному в respawn= "
            "(движок берёт клип по имени ключа; клип по другому адресу не "
            "загружается ничем). Если файл там уже есть, запись ПРОПУСКАЕТСЯ -- "
            "готовый respawn не перезаписывается, -- и в плане появляется серая "
            "строка «отказано». Только если respawn= не объявлен, создаётся "
            "побочный файл <death>_respawn.bsa, и в журнале указывается, что "
            "на него никто не ссылается.",
        "wr_opt_drop_hold": "отбросить кадры:",
        "btn_execute": "Выполнить запись",
    "btn_gen_fr": "Сгенерировать fr",
        "wr_backup_note": "Перед записью каждый существующий файл копируется в <name>.lnm. Отключить это нельзя. Запись событий в atom идёт через atom_cli; копия <name>.atom.bak остаётся только при включённом флажке .bak рядом с кнопкой проверки.",
        "wr_opt_all":
            "Выбрать все (все опции Fix)",
        "wr_opt_fix_family": "перезаписать существующие клипы семейства (починить корневой контракт spawnscale)",
        "wr_opt_fill_missing": "создать клипы, объявленные в atom, но отсутствующие на диске",
        "wr_opt_atom_bak": "создавать .bak при записи atom",
        "atom_cli_missing": "atom_cli.py не найден: запись событий в atom должна идти через него; задайте ATOM_CLI или выберите atom_cli.py",
        "wr_opt_fix_events": "записать предложения по кадрам событий обратно в atom (atom будет изменён)",
        "wr_opt_gen_events": "создать отсутствующие блоки событий (роль объявлена, блока ?x нет)",
        "wr_opt_sync_army_uni":
            "писать канал uni",

        "wr_opt_sync_army_uni_note":
            "синхронизировать клип карты приключений (создать при отсутствии, перезаписать при дрейфе) или восстановить боевой move. Какую сторону писать — решает ядро: заполненное поле army atom или move_uni задаёт только источник, а не направление. Отказ, если это один файл",
        "wr_opt_rebuild_seams":
            "пересоздать start/stop",

        "wr_opt_rebuild_seams_note":
            "если это не походка (например, копия idle), синтезировать заново по походке move с запечёнными концами idle (число кадров выводится из move — та же формула, что для отсутствующего клипа)",
        "wr_opt_conform_anchor":
            "выровнять по базовой позе idle",

        "wr_opt_conform_anchor_note":
            " (rare/attack/cast/damage...): дополнить клипы переходом «базовая поза -> первый кадр» и «последний кадр -> базовая поза». Движок переключает клипы жёстко, без crossfade (/), поэтому переход можно только запечь в ассет. Клипы перезаписываются **на месте, под своими именами**, оригинал сохраняется как <clip>.bsa.lnm (существующий .lnm не перезаписывается), поэтому role= в atom менять не нужно. Сдвиг на +N всё равно делается вручную (N — в журнале): attachments frame=A/B, /r:START:END этой роли, и @damage/@death — проход событий использует константу 2.0 и за разгоном не следует ",
        "wr_opt_loop_close":
            "замкнуть шов цикла move (loop-close)",
        "wr_opt_align_flight_y":
            "Выровнять базовую высоту семейства полёта (bone3.y)",
        "wr_opt_align_flight_y_note":
            "Только для атомов с flight= и вместе с «Создать семейство полёта»: сдвигает цикл полёта (и его копии waft/divert) по bone3.y к высоте, на которой заканчиваются takeoff/descent; форма не меняется. По умолчанию выкл. (несовпадение только сообщается), так как это проблема базовой линии исходного ассета (у H7 Fly_Loop = -1.193, остальные 0).",
        "wr_opt_gen_boxes":
            "Создавать боксы анимации (3 AABB клипа v2.2)",
        "wr_opt_gen_boxes_note":
            "По умолчанию выкл.: при перезаписи 76 байт старого бокса переносятся как есть (без разбора и пересчёта, нулями не забиваются); у нового клипа старого бокса нет, поэтому он пишется без него (v2.0, движок берёт статический бокс модели). Включите, чтобы считать/наследовать по правилам; если нельзя — запись отклоняется (никаких 72 нулей).",
        "wr_opt_gen_flight":
            "Создать семейство полёта (flight / takeoff / descent / ld-rdivert / waft)",
        "wr_opt_gen_flight_note":
            "Доступно только если atom объявляет flight=: отсутствующий клип создаётся из собственного цикла полёта (waft = 3 копии, резервный путь движка); существующий только перезакрепляется по bone3.z, кривая высоты не меняется.",
        "hint_flight_disabled": "Переключитесь в режим Fix, чтобы создать семейство полёта.",
        "hint_flight_unavailable": "В этом atom нет flight=: семейства полёта нет (опция отключена).",
        "hint_flight_off": "Отметьте, чтобы создать отсутствующие клипы полёта; существующие только перезакрепляются.",
        "hint_flight_ready": "Будут созданы отсутствующие клипы и перезакреплены объявленные (bone3.z, полоса b2; горизонтальная часть глубокого корня сбрасывается, кривая высоты сохраняется).",
        "wr_opt_loop_close_note":
            " (move / move_uni): хвост смешивается с собственным кадром 0; корневая цепь и число кадров не меняются. Включая исходные (не сгенерированные) клипы.",
        "uni_opt_short": "писать канал uni",
        "plan_refuse_no_move_src":
            "объявленный клип отсутствует, и клипа move как источника для "
            "синтеза нет",
        "plan_refuse_no_attack_src":
            "объявленный rush отсутствует, и в atom не объявлен клип attack как "
            "источник синтеза — источник rush это анимация attack "
            "(клип move как источник запрещён)",
        "plan_refuse_uni_available":
            "объявленный move отсутствует — найден пригодный move_uni: {uni}; "
            "отметьте «{opt}» в группе Fix и постройте план заново, чтобы "
            "восстановить боевой move из него",
        "plan_refuse_uni_bad":
            "объявленный move отсутствует — найденный {uni} не может нести "
            "корневую цепочку ({err})",
        "plan_refuse_seam_no_move":
            "отмечено «пересоздать start/stop», но на диске нет клипа move как "
            "источника — пересоздание не выполнено (сначала создайте move)",
        "hint_fix_on": "Канал Fix перезаписывает BSA — это и есть работа инструмента (дописать недостающие + починить spawnscale). Он не трогает текст atom (единственное исключение — отметка кадров событий: запись идёт через atom_cli, копия .atom.bak создаётся по желанию); каждый существующий файл сначала резервируется в .lnm, при сбое выполняется откат.",
        "wr_hdr_fix": "починка корневого контракта (канал Fix)",
        "wr_hdr_p2": "канал death/respawn (P2)",
        "wr_hdr_rig": "Другие опции",
        "wr_opt_rush_no_stop": "Не добавлять stop перед rush",
        "wr_opt_rush_no_stop_note":
            "KB по умолчанию добавляет stop перед rush; отмечайте только если используемый rush сам является «stop, затем атака» или непрерывной атакой рывка без остановки (например, rush=move); иначе не отмечайте.",
        "wr_opt_rig_repair":
            "вставить rootdummy -> dummy01 -> bip01 и подвесить все ветви "
            "верхнего уровня под bip01",
        "wr_opt_allow_idle_move":
            "Разрешить синтез move из idle / пересборку start·stop (опасно, opt-in)",
        "wr_opt_allow_idle_move_warn":
            "⚠ ОПАСНО: если нет пригодного move, использовать idle как move и перестроить start/stop под него (как в H6 при отсутствии Move). Не выбирайте, если точно не знаете, что делаете! Требуется канал Fix (или заполнение пропусков).",
        "hint_rig_disabled":
            "Только режим Fix: сначала выполните проверку; станет доступно, "
            "когда проверка скажет, что скелет не выражает корневой контракт",
        "hint_rig_unneeded":
            "Последняя проверка не требует починки скелета — отмечать нечего",
        "hint_rig_needed":
            "Проверка говорит, что скелет нужно починить (костей: {n} / ветвей верхнего уровня: {kids} / покрытие объявленной полосы: {cov}). В плане будет только починка скелета (модель + все клипы); затем повторите проверку и почините семейство.",
        "hint_rig_ticked":
            "В плане будет только починка скелета (модель + все клипы). "
            "Затем повторите проверку и почините семейство",
        "hint_rig_done":
            "Скелет починен: выполните проверку снова, затем почините семейство",
        "plan_refuse_rig_unneeded":
            "починка скелета: не требуется (цепь на 1/2/3 и одна ветвь "
            "верхнего уровня)",
        "plan_refuse_rig_alone":
            "починку скелета нужно выполнять отдельно (измерения полосы "
            "семейства относятся к нумерации костей до починки); прочие "
            "параметры записи пропущены",
        "plan_refuse_shared_file":
            "две роли указывают на один файл ({roles}) — перепроводку атома "
            "делает человек; инструмент атом не правит и не выбирает, какая "
            "роль главная",
        "plan_refuse_unreadable":
            "файл не читается (повреждён или это вообще не BSA)",
        "plan_refuse_recipe": "рецепт отказался обрабатывать клип: {detail}",
        "plan_refuse_error":
            "неожиданная ошибка при планировании: {type}: {detail}",
        "plan_refuse_no_recipe_idle":
            "объявлено, но файла нет; у idle нет рецепта синтеза (idle делает "
            "конвейер ретаргета, а не move)",
        "plan_rush_missing_no_synth":
            "объявленный rush отсутствует — не синтезируется (движок сам откатывается на stop -> attack)",
        "plan_refuse_neither_idle_nor_move":
            "объявлено, но файла нет; на диске нет ни idle, ни move для синтеза",
        "plan_refuse_respawn_exists":
            "respawn= атома уже указывает на существующий файл ({name}); "
            "реверс пропущен, чтобы не затереть ручной respawn — удалите файл "
            "или очистите respawn=, и реверс его заполнит",
        "wr_act_rig": "скелет",
        "wr_act_refused": "отказ",
        "wr_refused": "отклонено: {n} (перепроводку не делаем, нужен человек)",
        "wr_refused_row": "отклонено: {path} — {reason}",
        "confirm_write_title": "Подтвердите запись",
        "confirm_write_body":
            "Будет изменено файлов: {n}\n\n{files}\n\n"
            "Они находятся в каталоге данных игры.\n"
            "Резервные копии: {b} файлов .lnm\n\n"
            "Продолжить?",
        "confirm_write_body_title": "Подтвердите запись (изменяет исходные данные)",
        "write_running": "Запись…",
        "write_done": "Запись завершена: файлов {n}, проверено {v}",
        "write_done_title": "Запись завершена",
        "write_done_body": "Записано файлов: {n}, проверено чтением: {v}.\n\n"
                           "Текст .atom не изменён. Для каждого существовавшего "
                           "файла есть резервная копия .lnm.",
        "write_failed": "Запись не удалась: {err}",
        "write_failed_title": "Запись не удалась",
        "write_failed_body": "Запись не завершена:\n\n{err}\n\n"
                             "Выполнен откат из .lnm — частично применённого "
                             "состояния не осталось.",
        "write_restored": "откачено файлов из .lnm: {n}",
        "wr_verified": "проверка чтением",
        "wr_backup_made": "резервная копия",

        # ── предупреждение UTF-16 ─────────────────────────────────────
        "utf16_title": "Предупреждение о кодировке atom",
        "utf16_msg":
            "Этот atom в кодировке UTF-16LE (с BOM).\n\n"
            "Инструмент читает atom как UTF-8, поэтому набор ролей "
            "окажется пустым,\nа проверка выдаст вводящее в заблуждение "
            "сообщение «move present».\n\n"
            "Подтверждённых доказательств, что движок принимает UTF-16 atom, "
            "пока нет,\nпоэтому инструмент не пытается угадать "
            "преобразование.\n\n"
            "Используйте atom в кодировке UTF-8.",

        # ── вкладки ───────────────────────────────────────────────────
        "tab_gates": "Проверки",
        "tab_family": "Семейство",
        "tab_boundaries": "Границы",
        "tab_events": "Кадры событий",
        "tab_reverse": "Разворот",

        # ── Reverse tab ─────────────────────────────────────────────────
        "rev_section_src": "исходный клип death",
        "rev_section_sim": "моделируемый разворот (только чтение, ничего не пишет)",
        "rev_section_wired": "подключённый клип respawn",
        "rev_item": "Пункт",
        "rev_value": "Значение",
        "rev_fc": "кадры",
        "rev_bc": "кости",
        "rev_version": "версия",
        "rev_trail": "байты trail",
        "rev_path": "путь",
        "rev_seam": "тождество шва",
        "rev_qnorm": "модуль кватерниона 1+-1e-3",
        "rev_nan": "без NaN/inf",
        "rev_negdot": "пары соседних dot<0",
        "rev_negdot_ok": "сохраняется при развороте",
        "rev_norm_range": "диапазон модулей",
        "rev_worst_deg": "максимальный угол между соседями",
        "rev_seam_detail": "детали шва",
        "rev_warnings": "предупреждения",
        "rev_wired": "подключён",
        "rev_kind": "отношение к моделированию",
        "rev_rt0": "respawn.f0 == death.fN",
        "rev_rtn": "respawn.fN == death.f0",
        "rev_hint_synth":
            "«синтезированная» пара — законный источник respawn "
            "(death_pair_anchor, допуск 0.30 в мировых координатах), поэтому "
            "является ли пара разворотом — только сообщается, но не проверяется.",
        "rev_hint_write":
            "Запись respawn — действие P2 и должно идти после исправления "
            "пары death, и лишь затем разворота.",
        "rev_col_summary": "предпросмотр только для чтения",
        "rev_unavailable": "(клип death не подключён, предпросмотр невозможен)",
        "rev_val_yes": "да",
        "rev_val_no": "нет",

        # ── таблица проверок ──────────────────────────────────────────
        "col_gate": "Проверка",
        "col_result": "Результат",
        "col_detail": "Подробности",
        "res_ok": "OK",
        "res_fail": "ОШИБКА",
        "gate_col_summary": "всего {gates}, успешно {ok}, с ошибкой {fail}",

        # ── таблица семейства ─────────────────────────────────────────
        "col_role": "Роль",
        "col_file": "Файл",
        "col_fc": "Кадры",
        "col_b2z": "bone2 z",
        "col_b3z": "bone3 z  f0→fN",
        "col_static": "Статичный корень",
        "val_yes": "да",
        "val_no": "нет",
        "family_col_summary": "ролей: {n}",

        # ── таблица границ ────────────────────────────────────────────
        "col_boundary": "Граница",
        "col_value": "Измеренный скачок",
        "col_expect": "Ожидается",
        "boundaries_col_summary": "Все ожидают +{stride} (клетка {cell} / spawnscale)",

        # ── таблица событий ───────────────────────────────────────────
        "col_block": "Блок события",
        "col_old": "Текущее",
        "col_new": "Предлагаемое",
        "events_col_summary": "предложений по кадрам: {n} (проверка ничего не пишет)",
        "events_col_skipped": "роль(ей) пропущено защитами: {n}",
        "events_row_skipped": "пропущено: {reason}",
        "events_none": "Изменений кадров событий нет.",

        # ── строка состояния ──────────────────────────────────────────
        "status_writes": "записано файлов: {n}",
        "status_writes_zero": "записано файлов: 0 (только чтение)",

        # ── отчёт ─────────────────────────────────────────────────────
        "report_saved": "Отчёт сохранён: {path}",
        "report_failed": "Не удалось сохранить отчёт: {err}",

        # ── предупреждения о содержимом ───────────────────────────────
        "lbl_content_warn": "Предупреждения о содержимом (проблемы исходных данных, не сбой проверки):",
        "warn_none": "(нет)",
    },
}


class Lang:
    """运行时语言单例。`t()` 取词，`set()` 切换并触发回调。"""

    def __init__(self):
        self._current = detect_language()
        self._callbacks = []

    @property
    def current(self) -> str:
        return self._current

    def t(self, key: str, **kwargs) -> str:
        table = STRINGS.get(self._current) or STRINGS["en"]
        s = table.get(key)
        if s is None:
            s = STRINGS["en"].get(key, key)
        if kwargs:
            # 用 replace 而非 format：日志/路径里可能含花括号
            for k, v in kwargs.items():
                s = s.replace("{" + k + "}", str(v))
        return s

    def set(self, lang_code: str) -> None:
        if lang_code not in STRINGS or lang_code == self._current:
            return
        self._current = lang_code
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
