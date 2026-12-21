#!/usr/bin/env python3
"""BMA Viewer 2 M4 — three-language strings (zh / en / ru).

Mirrors `tools/bma_viewer/lib/i18n.py` semantics for Viewer 2's own Tk App.
Key sets across zh/en/ru are asserted equal at import.  Switching language must
never crash; unknown keys fall back to English then to the key itself.
"""
from __future__ import annotations

import locale
import os

LANGUAGES = ("zh", "en", "ru")
LANGUAGE_NAMES = {"zh": "中文", "en": "English", "ru": "Русский"}


def detect_language() -> str:
    try:
        raw = locale.getdefaultlocale()[0] or ""  # type: ignore[deprecated]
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
        "title": "BMA Viewer 2 (D3D9)",
        "lang_label": "语言",
        "btn_open": "打开 BMA/BMS",
        "btn_open_bsa": "打开 BSA",
        "dlg_bma_title": "选择模型 (BMA/BMS)",
        "dlg_bsa_title": "选择 BSA",
        "ft_bma": "BMA 文件", "ft_bms": "BMS 文件", "ft_bsa": "BSA 文件",
        "ft_model": "模型文件", "ft_all": "所有文件",
        "lbl_bg": "背景", "bg_dark": "深灰", "bg_mid": "中灰", "bg_light": "浅灰",
        "lbl_tex": "贴图源", "tex_local": "本地", "tex_game": "游戏",
        "chk_grid": "地面网格", "chk_checker": "棋盘格(viewer自造,非editor)",
        "chk_skeleton": "骨架",
        "chk_wire": "线框", "chk_alpha_test": "alpha 裁切", "lbl_shading": "着色",
        "mode_texture": "贴图色", "mode_gray": "灰底明暗", "mode_group": "按组", "mode_material": "按材质",
        "mode_bone": "骨高亮",
        "mode_stored_normal": "存储法线",
        "lbl_view": "视图", "view_front": "前", "view_side": "侧",
        "view_top": "顶", "view_iso": "透",
        "lbl_zoom": "缩放 %", "zoom_fit": "最佳适配",
        "lbl_search": "搜索", "grp_by_group": "按组", "grp_by_mat": "按材质",
        "btn_png_view": "导出当前视图 PNG", "btn_png_montage": "导出四视图拼图",
        "btn_export_json": "导出分组 JSON", "btn_export_bone": "导出骨骼 JSON",
        "tab_bones": "骨树", "tab_groups": "组", "tab_materials": "材质", "tab_attach": "挂点",
        "anim_play": "播放", "anim_pause": "暂停", "anim_stop": "停止",
        "anim_loop": "循环", "anim_fps": "fps", "anim_frame": "帧 {f}/{n}",
        "bsa_header": "BSA 头诊断", "bsa_none": "(无 BSA)",
        "btn_bone_clear": "清除选择", "hint_bone": "点选骨骼高亮;Ctrl多选",
        "col_idx": "索引", "col_name": "骨名", "col_parent": "父", "col_inf": "影响顶点",
        "col_grp": "组", "col_mat": "材质", "col_tri": "三角", "col_tex": "贴图", "col_shader": "材质族",
        "lbl_mat_block": "材质块", "lbl_mat_shader": "着色族",
        "mat_apply": "应用并预览", "mat_saveas": "另存 BMA", "chk_mat_all": "全部块",
        "chk_opacity_anim": "Opacity 动画", "chk_texgen_anim": "TexGen 动画",
        "lbl_opacity_curve": "Opacity 曲线 (7):",
        "mat_tex_missing": "这些贴图找不到，已回退为纯色；换图不会改变输出：{n}",
        "mat_overlay": "一键覆盖层(几何+材质)",
        "mat_readonly": "材质只读预览", "mat_family": "族", "mat_native_family": "原生族",
        "mat_shader": "Shader", "mat_57b": "57B 头(原始 hex)", "mat_alpharef": "AlphaRef",
        "mat_blend": "Blend", "mat_opacity": "Opacity", "mat_flags": "Flags",
        "mat_two_sided": "双面", "mat_writes_depth": "写深度", "mat_family_params": "族参数",
        "attach_hint": "AttachPoints 9 条；pos = 绑定姿态模型坐标（引擎按 B×W 带动画）",
        "attach_save": "保存挂点(需确认+备份)", "attach_saveas": "另存为...",
        "attach_readonly": "写 API 未验证;只读", "attach_saved": "已写入(已备份)",
        "attach_no_section": "无 AttachPoints section;不写", "attach_cancel": "已取消",
        "attach_backup": "备份", "attach_slot": "槽", "attach_bone": "bone_index",
        "attach_pos": "pos", "attach_rot": "rot", "attach_scale": "scale",
        "attach_write_status": "写入状态",
        "attach_import": "导入挂点 JSON…", "attach_points": "挂点",
        "attach_assign": "装入槽", "ft_json": "JSON",
        "attach_imported": "已读入 {n} 个挂点（不自动分配）",
        "attach_assigned": "{name} → 槽 {slot}",
        "attach_point_unbound": "挂点 {name} 没有可写骨骼：{why}",
        "attach_pick_point": "先选一个挂点",
        "attach_slot_range": "目标槽必须在 0..8",
        "attach_json_invalid": "挂点 JSON 不合法：{e}",
        "ptb_col": "atom ptb", "ptb_preview": "预览 ptb", "ptb_stop": "停止 ptb",
        "ptb_none": "ptb=none", "ptb_slot_empty": "该槽无 ptb(空槽)",
        "status_ready": "就绪", "status_loaded": "{name}: {bones}骨/{verts}顶点/{tris}三角/{groups}组",
        "status_bms": "BMS(非蒙皮);骨骼与BSA已禁用", "status_no_model": "未加载模型",
        "status_d3d9_fail": "D3D9 失败(未重试): {e}", "status_device_lost": "DeviceLost: {e}",
        "status_backend": "backend={b}", "backend_unknown": "unknown",
        "err_title": "错误", "err_read": "读取失败:\n{e}", "err_not_model": "不是 BMA/BMS",
        "err_bsa_bms": "BMS 不支持 BSA", "approx": "approx/unknown", "grid": "grid",
    },
    "en": {
        "title": "BMA Viewer 2 (D3D9)",
        "lang_label": "Language", "btn_open": "Open BMA/BMS", "btn_open_bsa": "Open BSA",
        "dlg_bma_title": "Select model (BMA/BMS)", "dlg_bsa_title": "Select BSA",
        "ft_bma": "BMA files", "ft_bms": "BMS files", "ft_bsa": "BSA files",
        "ft_model": "Model files", "ft_all": "All files",
        "lbl_bg": "Background", "bg_dark": "Dark", "bg_mid": "Mid", "bg_light": "Light",
        "lbl_tex": "Tex", "tex_local": "Local", "tex_game": "Game",
        "chk_grid": "Ground grid", "chk_checker": "Checkerboard (viewer-invented, not editor)",
        "chk_skeleton": "Skeleton",
        "chk_wire": "Wireframe", "chk_alpha_test": "Alpha test", "lbl_shading": "Shading",
        "mode_texture": "Texture", "mode_gray": "Grey shading", "mode_group": "By group", "mode_material": "By material",
        "mode_bone": "Bone highlight",
        "mode_stored_normal": "Stored normals",
        "lbl_view": "View", "view_front": "Front", "view_side": "Side",
        "view_top": "Top", "view_iso": "ISO",
        "lbl_zoom": "Zoom %", "zoom_fit": "Best fit",
        "lbl_search": "Search", "grp_by_group": "By group", "grp_by_mat": "By material",
        "btn_png_view": "PNG current view", "btn_png_montage": "PNG montage",
        "btn_export_json": "Export groups JSON", "btn_export_bone": "Export bones JSON",
        "tab_bones": "Bones", "tab_groups": "Groups", "tab_materials": "Materials", "tab_attach": "AttachPoints",
        "anim_play": "Play", "anim_pause": "Pause", "anim_stop": "Stop",
        "anim_loop": "Loop", "anim_fps": "fps", "anim_frame": "frame {f}/{n}",
        "bsa_header": "BSA header diagnostics", "bsa_none": "(no BSA)",
        "btn_bone_clear": "Clear selection", "hint_bone": "Pick a bone to highlight; Ctrl multi-select",
        "col_idx": "Idx", "col_name": "Bone", "col_parent": "Parent", "col_inf": "Influenced",
        "col_grp": "Grp", "col_mat": "Mat", "col_tri": "Tris", "col_tex": "Tex", "col_shader": "Family",
        "lbl_mat_block": "Material block", "lbl_mat_shader": "Shader family",
        "mat_apply": "Apply & preview", "mat_saveas": "Save BMA as", "chk_mat_all": "All blocks",
        "chk_opacity_anim": "Opacity anim", "chk_texgen_anim": "TexGen anim",
        "lbl_opacity_curve": "Opacity curve (7):",
        "mat_tex_missing": "Texture(s) not found; solid fallback, so swapping the image cannot change the frame: {n}",
        "mat_overlay": "Add overlay (geometry+material)",
        "mat_readonly": "Material read-only preview", "mat_family": "Family", "mat_native_family": "Native family",
        "mat_shader": "Shader", "mat_57b": "57B header (raw hex)", "mat_alpharef": "AlphaRef",
        "mat_blend": "Blend", "mat_opacity": "Opacity", "mat_flags": "Flags",
        "mat_two_sided": "Two-sided", "mat_writes_depth": "Writes depth", "mat_family_params": "Family params",
        "attach_hint": "AttachPoints 9 records; pos = bind-pose model-space point (B x W carries the bone animation)",
        "attach_save": "Save attach points (confirm + backup)", "attach_saveas": "Save As...",
        "attach_readonly": "Write API unverified; read-only", "attach_saved": "Written (backed up)",
        "attach_no_section": "No AttachPoints section; not writing", "attach_cancel": "Cancelled",
        "attach_backup": "backup", "attach_slot": "slot", "attach_bone": "bone_index",
        "attach_pos": "pos", "attach_rot": "rot", "attach_scale": "scale",
        "attach_write_status": "write status",
        "attach_import": "Import points JSON...", "attach_points": "points",
        "attach_assign": "Assign to slot", "ft_json": "JSON",
        "attach_imported": "Loaded {n} point(s); nothing is auto-assigned",
        "attach_assigned": "{name} -> slot {slot}",
        "attach_point_unbound": "Point {name} has no writable bone: {why}",
        "attach_pick_point": "Pick a point first",
        "attach_slot_range": "Target slot must be 0..8",
        "attach_json_invalid": "Invalid points JSON: {e}",
        "ptb_col": "atom ptb", "ptb_preview": "Preview ptb", "ptb_stop": "Stop ptb",
        "ptb_none": "ptb=none", "ptb_slot_empty": "no ptb for this slot (empty)",
        "status_ready": "Ready", "status_loaded": "{name}: {bones} bones / {verts} verts / {tris} tris / {groups} groups",
        "status_bms": "BMS (non-skinned); bones & BSA disabled", "status_no_model": "no model",
        "status_d3d9_fail": "D3D9 failed (not retried): {e}", "status_device_lost": "DeviceLost: {e}",
        "status_backend": "backend={b}", "backend_unknown": "unknown",
        "err_title": "Error", "err_read": "Read failed:\n{e}", "err_not_model": "Not a BMA/BMS",
        "err_bsa_bms": "BMS does not support BSA", "approx": "approx/unknown", "grid": "grid",
    },
    "ru": {
        "title": "BMA Viewer 2 (D3D9)",
        "lang_label": "Язык", "btn_open": "Открыть BMA/BMS", "btn_open_bsa": "Открыть BSA",
        "dlg_bma_title": "Выбор модели (BMA/BMS)", "dlg_bsa_title": "Выбор BSA",
        "ft_bma": "Файлы BMA", "ft_bms": "Файлы BMS", "ft_bsa": "Файлы BSA",
        "ft_model": "Файлы моделей", "ft_all": "Все файлы",
        "lbl_bg": "Фон", "bg_dark": "Тёмный", "bg_mid": "Средний", "bg_light": "Светлый",
        "lbl_tex": "Текстуры", "tex_local": "Локально", "tex_game": "Игра",
        "chk_grid": "Сетка пола", "chk_checker": "Шахматка (не editor, вид viewer)",
        "chk_skeleton": "Скелет",
        "chk_wire": "Каркас", "chk_alpha_test": "Alpha-тест", "lbl_shading": "Затенение",
        "mode_texture": "Текстура", "mode_gray": "Серое затенение", "mode_group": "По группам", "mode_material": "По материалам",
        "mode_bone": "Подсветка кости",
        "mode_stored_normal": "Сохранённые нормали",
        "lbl_view": "Вид", "view_front": "Спереди", "view_side": "Сбоку",
        "view_top": "Сверху", "view_iso": "ISO",
        "lbl_zoom": "Масштаб %", "zoom_fit": "По размеру",
        "lbl_search": "Поиск", "grp_by_group": "По группам", "grp_by_mat": "По материалам",
        "btn_png_view": "PNG текущего вида", "btn_png_montage": "PNG монтаж",
        "btn_export_json": "Экспорт групп JSON", "btn_export_bone": "Экспорт костей JSON",
        "tab_bones": "Кости", "tab_groups": "Группы", "tab_materials": "Материалы", "tab_attach": "Точки крепления",
        "anim_play": "Играть", "anim_pause": "Пауза", "anim_stop": "Стоп",
        "anim_loop": "Цикл", "anim_fps": "к/с", "anim_frame": "кадр {f}/{n}",
        "bsa_header": "Диагностика заголовка BSA", "bsa_none": "(нет BSA)",
        "btn_bone_clear": "Сбросить выбор", "hint_bone": "Выбор кости; Ctrl — несколько",
        "col_idx": "Инд.", "col_name": "Кость", "col_parent": "Род.", "col_inf": "Влияние",
        "col_grp": "Гр", "col_mat": "Мат", "col_tri": "Тр", "col_tex": "Текс", "col_shader": "Сем.",
        "lbl_mat_block": "Блок материала", "lbl_mat_shader": "Семейство шейдера",
        "mat_apply": "Применить и просмотр", "mat_saveas": "Сохранить BMA как", "chk_mat_all": "Все блоки",
        "chk_opacity_anim": "Анимация opacity", "chk_texgen_anim": "Анимация TexGen",
        "lbl_opacity_curve": "Кривая opacity (7):",
        "mat_tex_missing": "Текстуры не найдены; заливка цветом, смена картинки ничего не изменит: {n}",
        "mat_overlay": "Оверлей (геометрия+материал)",
        "mat_readonly": "Материал только для чтения", "mat_family": "Семейство", "mat_native_family": "Нативное семейство",
        "mat_shader": "Shader", "mat_57b": "57B заголовок (hex)", "mat_alpharef": "AlphaRef",
        "mat_blend": "Blend", "mat_opacity": "Opacity", "mat_flags": "Flags",
        "mat_two_sided": "Двусторонний", "mat_writes_depth": "Пишет глубину", "mat_family_params": "Параметры семейства",
        "attach_hint": "AttachPoints 9 записей; pos — модельная точка в позе привязки (B x W переносит анимацию кости)",
        "attach_save": "Сохранить точки (подтверждение + резервная копия)", "attach_saveas": "Сохранить как...",
        "attach_readonly": "API записи не проверен; только чтение", "attach_saved": "Записано (копия сохранена)",
        "attach_no_section": "Нет секции AttachPoints; запись не выполняется", "attach_cancel": "Отменено",
        "attach_backup": "копия", "attach_slot": "слот", "attach_bone": "bone_index",
        "attach_pos": "pos", "attach_rot": "rot", "attach_scale": "scale",
        "attach_write_status": "статус записи",
        "attach_import": "Импорт точек JSON...", "attach_points": "точки",
        "attach_assign": "В слот", "ft_json": "JSON",
        "attach_imported": "Загружено точек: {n}; автораспределения нет",
        "attach_assigned": "{name} -> слот {slot}",
        "attach_point_unbound": "У точки {name} нет записываемой кости: {why}",
        "attach_pick_point": "Сначала выберите точку",
        "attach_slot_range": "Слот должен быть 0..8",
        "attach_json_invalid": "Некорректный JSON точек: {e}",
        "ptb_col": "atom ptb", "ptb_preview": "Просмотр ptb", "ptb_stop": "Стоп ptb",
        "ptb_none": "ptb=none", "ptb_slot_empty": "слот пуст: нет ptb",
        "status_ready": "Готово", "status_loaded": "{name}: {bones} кост. / {verts} верш. / {tris} трианг. / {groups} гр.",
        "status_bms": "BMS (без скелета); кости и BSA отключены", "status_no_model": "модель не загружена",
        "status_d3d9_fail": "Ошибка D3D9 (без повтора): {e}", "status_device_lost": "DeviceLost: {e}",
        "status_backend": "backend={b}", "backend_unknown": "unknown",
        "err_title": "Ошибка", "err_read": "Не удалось прочитать:\n{e}", "err_not_model": "Не BMA/BMS",
        "err_bsa_bms": "BMS не поддерживает BSA", "approx": "approx/unknown", "grid": "grid",
    },
}

_assert_keys = set(STRINGS["en"].keys())
assert set(STRINGS["zh"].keys()) == _assert_keys, "zh keys mismatch"
assert set(STRINGS["ru"].keys()) == _assert_keys, "ru keys mismatch"


class Lang:
    def __init__(self) -> None:
        self._lang = detect_language()
        self._callbacks: list = []

    @property
    def current(self) -> str:
        return self._lang

    def t(self, key: str, **kwargs) -> str:
        table = STRINGS.get(self._lang, STRINGS["en"])
        text = table.get(key)
        if text is None:
            text = STRINGS["en"].get(key, key)
        if kwargs:
            for k, v in kwargs.items():
                text = text.replace("{" + k + "}", str(v))
        return text

    def set(self, lang_code: str) -> None:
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
        self._callbacks.append(callback)


lang = Lang()


def L(key: str, **kwargs) -> str:
    return lang.t(key, **kwargs)


def apply_font(root, lang_code: str | None = None) -> None:
    code = lang_code or lang.current
    try:
        if code == "ru":
            root.option_add("*Font", "{Segoe UI} 10")
    except Exception:
        pass
