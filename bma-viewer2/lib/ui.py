#!/usr/bin/env python3
"""BMA Viewer 2 — M4 Tk App (Present D3D9 + debugging tabs).

Renders a BMA/BMS/BSA model into a WS_CHILD D3D9 window under Tk, reusing the
same ``Model2`` + ``D3D9Scene`` + ``StaticRenderer`` pipeline as the headless
CLI.  On ``<Configure>`` the Present child is resized; ``D3D9Scene.resize``
performs the D3D9 ``Reset`` rebuild (frontend/bma-viewer2.md §4.4).  UV
animation and the ``+0x20`` bit10 opacity flicker run off one shared clock
(§7.6/§7.7); external lightmap is ``unavailable`` and never faked.

AttachPoints writing reuses ``tools/bma_viewer/lib/bma_attach.py`` unchanged.
Writing is **explicit user-triggered only**, requires confirmation, creates a
``.bak_attach`` backup first, and never silently overwrites.  The write API has
been verified from source; writes are only attempted when an AttachPoints
section exists.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from bench import BACKGROUND_MID, StaticRenderer, VIEWS, VIEW_PRESETS, fit_camera  # noqa: E402
from d3d9_scene import (  # noqa: E402
    D3D9Scene,
    D3DFILL_SOLID,
    D3DRS_FILLMODE,
    D3DRS_ZWRITEENABLE,
)
import d3d9_ff as ff  # noqa: E402
from animation import BsaAnimation, BsaError  # noqa: E402
from scene import Model2  # noqa: E402
from material_state import alpha_test_label  # noqa: E402
from i18n2 import LANGUAGE_NAMES, LANGUAGES, L, apply_font, lang  # noqa: E402
import bma_attach  # noqa: E402
import atom_attach  # noqa: E402
import evidence  # noqa: E402
import ptb_preview  # noqa: E402
from ptb_render import PtbRenderer  # noqa: E402

try:
    import bma_material_edit  # noqa: E402
except Exception:  # pragma: no cover - read-only preview is best-effort
    bma_material_edit = None

# --- M4 constants -----------------------------------------------------------
BACKGROUNDS = {"bg_dark": (0.16, 0.16, 0.18),
               "bg_mid": BACKGROUND_MID,
               "bg_light": (0.86, 0.87, 0.89)}
SHADING_MODES = ("texture", "group", "material", "stored-normal")
DEFAULT_VIEW = "iso"

# Combobox item keys (2026-12-05).  ttk.Combobox can only display strings, so
# the localized label list is rebuilt on language change while the selected
# item is read by index.  Index -> key is language-independent; comparing the
# visible label to L(...) is not, and used to clear the texture resolver.
BG_KEYS = ("bg_dark", "bg_mid", "bg_light")
TEX_KEYS = ("tex_local", "tex_game")
SHADING_KEYS = ("mode_texture", "mode_gray", "mode_group",
                "mode_material", "mode_stored_normal", "mode_bone")
VIEW_KEYS = ("view_front", "view_side", "view_top", "view_iso")
SHADING_KEY_BY_VALUE = {"texture": "mode_texture", "gray": "mode_gray",
                        "group": "mode_group", "material": "mode_material",
                        "stored-normal": "mode_stored_normal", "bone": "mode_bone"}
VIEW_KEY_BY_VALUE = {"front": "view_front", "side": "view_side",
                     "top": "view_top", "iso": "view_iso"}
SHADING_VALUE_BY_KEY = {v: k for k, v in SHADING_KEY_BY_VALUE.items()}
VIEW_VALUE_BY_KEY = {v: k for k, v in VIEW_KEY_BY_VALUE.items()}

# Editor ground-grid exact values (frontend/bma-viewer2.md §9.2).
GRID_CELL_SIZE = 16.0
GRID_LINE_COLOR = 0xFF0000FF
GRID_FRAME_COLOR = 0xFFFFFFFF
GRID_LINE_LIFT = 0.01
GRID_FRAME_LIFT = 0.02
GRID_CHECKERBOARD_DEFAULT = False


class GridSpec:
    """Immutable editor-style ground-grid description (testable without GPU)."""

    def __init__(self, cell_count: int = 16, cell_size: float = GRID_CELL_SIZE,
                 line_color: int = GRID_LINE_COLOR,
                 frame_color: int = GRID_FRAME_COLOR,
                 line_lift: float = GRID_LINE_LIFT,
                 frame_lift: float = GRID_FRAME_LIFT,
                 checkerboard: bool = GRID_CHECKERBOARD_DEFAULT,
                 origin: tuple[float, float, float] = (0.0, 0.0, 0.0)):
        self.cell_count = int(cell_count)
        self.cell_size = float(cell_size)
        self.line_color = int(line_color)
        self.frame_color = int(frame_color)
        self.line_lift = float(line_lift)
        self.frame_lift = float(frame_lift)
        self.checkerboard = bool(checkerboard)
        self.origin = tuple(float(v) for v in origin)

    @property
    def extent(self) -> float:
        return self.cell_size * max(self.cell_count, 1)

    @property
    def frame_extent(self) -> float:
        """Outer-frame span: editor shape ``cell_size*(N-1) + (cell_size-1)``.

        (frontend/bma-viewer.md §8.37b: editor outer frame sits 1 unit past the
        last cell; viewer2 preserves this shape at cell_size=16.)
        """
        n = max(self.cell_count, 1)
        return self.cell_size * (n - 1) + (self.cell_size - 1.0)

    def inner_line_count(self) -> int:
        # lines along +X/-X edges for each interior boundary
        n = max(self.cell_count, 1)
        return 2 * (n + 1)

    def outer_frame_edges(self) -> int:
        return 4

    def inner_segments(self) -> list:
        """Blue inner grid segments (lift +line_lift)."""
        n = max(self.cell_count, 1)
        cs = self.cell_size
        e = self.extent
        ox, oy, oz = self.origin
        y = oy + self.line_lift
        segs = []
        for i in range(n + 1):
            t = i * cs
            segs.append(((ox + t, y, oz + 0.0), (ox + t, y, oz + e)))   # lines parallel Z
            segs.append(((ox + 0.0, y, oz + t), (ox + e, y, oz + t)))   # lines parallel X
        return segs

    def outer_frame(self) -> list:
        """Four white outer-frame segments (lift +frame_lift)."""
        e = self.frame_extent
        ox, oy, oz = self.origin
        y = oy + self.frame_lift
        a = (ox, y, oz)
        b = (ox + e, y, oz)
        c = (ox + e, y, oz + e)
        d = (ox, y, oz + e)
        return [(a, b), (b, c), (c, d), (d, a)]


def build_ground_grid(cell_count: int = 16, cell_size: float = GRID_CELL_SIZE,
                      checkerboard: bool = GRID_CHECKERBOARD_DEFAULT) -> GridSpec:
    return GridSpec(cell_count=cell_count, cell_size=cell_size,
                    checkerboard=checkerboard)


# --- bone subset index ------------------------------------------------------
class BoneSubsetIndex:
    """Prebuilt per-bone influenced-triangle index subsets (no per-frame filtering).

    Triangles come from ``model.T`` (rendered triangles only); each subset
    triangle keeps its original triangle id and group so highlight draws can
    reuse the same per-group palettes as the model pass.  No per-frame Python
    filtering.
    """

    def __init__(self, model: Model2):
        self.model = model
        nbone = max(int(model.nbone), 0)
        triangles = model.T.astype("int64").reshape(-1, 3)
        tri_group = model.Tg.astype("int64").reshape(-1)
        gb = model.gb
        gw = model.gw
        self.subsets: list = [[] for _ in range(nbone)]
        for tri_index in range(triangles.shape[0]):
            tri = triangles[tri_index]
            involved: set[int] = set()
            for v in tri:
                v = int(v)
                for lane in range(gb.shape[1]):
                    if int(gw[v, lane]) <= 0:
                        continue
                    bone = int(gb[v, lane])
                    if 0 <= bone < nbone:
                        involved.add(bone)
            for bone in involved:
                self.subsets[bone].append(tri_index)
        self._subset_tri_count = [len(s) for s in self.subsets]
        self._triangles = triangles
        self._tri_group = tri_group

    def subset_for(self, bone: int) -> list:
        if 0 <= int(bone) < len(self.subsets):
            return self.subsets[int(bone)]
        return []

    def triangle_indices(self, bone: int) -> list:
        """Flat triangle-corner indices (3 per triangle) for a bone subset."""
        out: list[int] = []
        for tri_index in self.subset_for(bone):
            out.extend(int(x) for x in self._triangles[tri_index])
        return out

    def triangles_by_group(self, bone: int) -> dict:
        """Per-group flat corner lists for a bone subset (group-palette draws)."""
        by_group: dict[int, list[int]] = {}
        for tri_index in self.subset_for(bone):
            group = int(self._tri_group[tri_index]) if tri_index < len(self._tri_group) else 0
            by_group.setdefault(group, []).extend(
                int(x) for x in self._triangles[tri_index])
        return by_group

    def influenced_count(self, bone: int) -> int:
        if 0 <= int(bone) < len(self._subset_tri_count):
            return self._subset_tri_count[int(bone)]
        return 0


# --- AttachPoints safe write ------------------------------------------------
ATTACH_SLOT_COUNT = 9


def attach_points_read(path) -> list:
    """Read 9 AttachPoints full records (bone,x,y,z,rx,ry,rz,scale)."""
    return list(bma_attach.read_attach_points_full(str(path)))


def load_attach_points_json(path) -> dict:
    """Read ``kb.attach-points/1`` (homm6/spec/slot-json.md).

    Positions only: ``points`` are the available attach points; the user picks
    which one goes into which KB slot.  No role/priority/mapping is read or
    produced.  Kept dependency-free so the public mirror does not need the
    homm6 toolset.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "kb.attach-points/1":
        raise ValueError("schema is not kb.attach-points/1")
    # 2026-12-11: points[].pos is bind-pose MODEL space, not a bone-local offset.
    space = data.get("space", "model-bind")
    if space != "model-bind":
        raise ValueError("space is %r, expected 'model-bind'" % (space,))
    points = data.get("points")
    if not isinstance(points, list):
        raise ValueError("points[] is missing")
    for i, point in enumerate(points):
        if not isinstance(point, dict):
            raise ValueError("points[%d] is not an object" % i)
        for key in ("name", "pos", "rot", "scale", "bound", "bone"):
            if key not in point:
                raise ValueError("points[%d].%s is missing" % (i, key))
        for key in ("pos", "rot"):
            values = point[key]
            if not isinstance(values, list) or len(values) != 3:
                raise ValueError("points[%d].%s must have 3 numbers" % (i, key))
        if point["bound"] and (point["bone"] is None or int(point["bone"]) < 1):
            raise ValueError("points[%d] is bound but has no usable bone" % i)
        if not point["bound"] and not point.get("warning"):
            raise ValueError("points[%d] is unbound but carries no warning" % i)
    return data


def attach_points_has_section(path) -> bool:
    """Whether the file has an AttachPoints section (write would not return False)."""
    try:
        buf = Path(path).read_bytes()
    except OSError:
        return False
    return buf.find(bma_attach._LABEL_BYTES) >= 0


def attach_points_write(path, records, *, backup: bool = True) -> dict:
    """Explicitly-triggered, backed-up AttachPoints write.

    Never silently overwrites: caller must have confirmed.  Creates
    ``<file>.bak_attach`` backup first.  Returns a status dict.  Does nothing
    (``ok=False``) if there is no AttachPoints section.
    """
    path = Path(path)
    if not attach_points_has_section(path):
        return {"ok": False, "reason": "no-attachpoints-section", "path": str(path)}
    records = list(records)[:ATTACH_SLOT_COUNT]
    # validate arity + non-negative bone before touching disk
    encoded = bma_attach.encode_records(records)
    backup_path = None
    if backup:
        backup_path = path.with_suffix(path.suffix + ".bak_attach")
        shutil.copy2(path, backup_path)
    written = bma_attach.write_attach_points(str(path), records)
    if not written:
        # restore from backup; never claim success
        if backup_path is not None and backup_path.is_file():
            shutil.copy2(backup_path, path)
        return {"ok": False, "reason": "write-returned-false", "path": str(path),
                "backup": str(backup_path) if backup_path else None}
    # verify roundtrip
    reread = attach_points_read(path)
    return {"ok": True, "path": str(path), "backup": str(backup_path) if backup_path else None,
            "records": len(encoded) // bma_attach.RECORD_SIZE,
            "verified": len(reread) == ATTACH_SLOT_COUNT}


# --- material read-only preview ---------------------------------------------
def material_blocks_readonly(model_path) -> dict:
    """Read-only material preview via bma_material_edit reading side."""
    if bma_material_edit is None:
        return {"ok": False, "reason": "bma_material_edit-unavailable", "blocks": []}
    path = Path(model_path)
    if path.suffix.lower() != ".bma":
        return {"ok": False, "reason": "bms-no-material-section", "blocks": []}
    try:
        mats = bma_material_edit.load_bma(str(path))
    except Exception as exc:
        return {"ok": False, "reason": "read-failed", "detail": str(exc), "blocks": []}
    blocks = []
    for i, b in enumerate(mats.blocks):
        params = bytes(b.shader_params or b"")
        entry = {"index": i, "shader": b.shader, "native_family": b.native_family,
                 "shader_family": b.shader_family, "params_len": len(params),
                 "params_hex": params.hex(), "entries": {}}
        try:
            entry["alpharef"] = bma_material_edit.get_alpha_ref(params)
        except Exception:
            entry["alpharef"] = None
        try:
            entry["blend"] = bma_material_edit.get_blend_mode(params)
        except Exception:
            entry["blend"] = None
        try:
            entry["flags"] = bma_material_edit.get_material_flags(params)
        except Exception:
            entry["flags"] = None
        try:
            entry["opacity"] = bma_material_edit.get_opacity(params)
        except Exception:
            entry["opacity"] = None
        try:
            entry["two_sided"] = bma_material_edit.is_two_sided(params)
        except Exception:
            entry["two_sided"] = None
        try:
            entry["writes_depth"] = bma_material_edit.writes_depth(params)
        except Exception:
            entry["writes_depth"] = None
        try:
            entry["shader_dwords"] = bma_material_edit.shader_dwords(params)
        except Exception:
            entry["shader_dwords"] = []
        for key, value in (b.entries or {}).items():
            entry["entries"][key] = _jsonable(value)
        blocks.append(entry)
    return {"ok": True, "version": mats.version, "mat_count": mats.mat_count, "blocks": blocks}


def _argb_to_rgba(argb: int) -> tuple[float, float, float, float]:
    argb &= 0xFFFFFFFF
    a = (argb >> 24) & 0xFF
    r = (argb >> 16) & 0xFF
    g = (argb >> 8) & 0xFF
    b = argb & 0xFF
    return (r / 255.0, g / 255.0, b / 255.0, a / 255.0)


def _jsonable(value):
    if isinstance(value, (bytes, bytearray)):
        return {"_bytes_len": len(value), "hex": bytes(value).hex()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


# --- App --------------------------------------------------------------------
class Viewer2App:
    def __init__(self, root, model_path=None, bsa_path=None, *,
                 gpu_dll=None, offscreen=False, cell=16, view=DEFAULT_VIEW,
                 zoom_pct=100.0, background="bg_mid", atom_path=None,
                 slot_ptb=None, ptb_dirs=(), ptb_kfs=(),
                 texture_resolver=None):
        self.root = root
        self.gpu_dll = gpu_dll
        self.texture_resolver = texture_resolver
        self.offscreen = bool(offscreen)
        self.atom_path = str(atom_path) if atom_path else None
        self.slot_ptb = dict(slot_ptb or {})
        self.ptb_dirs = list(ptb_dirs or ())
        self.ptb_kfs = list(ptb_kfs or ())
        self.atom_attachments = None
        self._atom_parse_error = ""
        self.ptb_rows = []
        self.preview = None
        self.ptb_renderer = None
        self._ptb_render_failed = False
        self._ptb_render_error = ""
        self._ptb_last_time = time.monotonic()
        self._ptb_selected_key = None
        self.model: Model2 | None = None
        self.model_path: Path | None = None
        self.animation: BsaAnimation | None = None
        self.renderer: StaticRenderer | None = None
        self.scene: D3D9Scene | None = None
        self.bone_subsets: BoneSubsetIndex | None = None
        self.selected_bones: set[int] = set()
        self._sel_groups: set[int] = set()
        self._sel_mats: set[int] = set()
        self.frame = 0
        self.playing = False
        self.loop = tk.BooleanVar(value=True)
        self.fps = tk.DoubleVar(value=12.0)
        self.view = tk.StringVar(value=view if view in VIEWS else DEFAULT_VIEW)
        self._orbit_yaw, self._orbit_pitch = VIEW_PRESETS[self.view.get()]
        self._orbit_drag = None
        self.zoom_pct = tk.DoubleVar(value=float(zoom_pct))
        self.shading = tk.StringVar(value="texture")
        self.wireframe = tk.BooleanVar(value=False)
        self.alpha_test = tk.BooleanVar(value=False)
        self.grid_enabled = tk.BooleanVar(value=True)
        self.checkerboard = tk.BooleanVar(value=GRID_CHECKERBOARD_DEFAULT)
        self.skeleton = tk.BooleanVar(value=False)
        self.mats = None
        self._mat_edit_index = 0
        self._mat_edit_widgets = {}
        self._mat_header_vars = {}
        self._overlay_source = None
        self._mat_scope_all = tk.BooleanVar(value=False)
        self.background_key = tk.StringVar(value=background if background in BACKGROUNDS else "bg_mid")
        self.bone_filter = tk.StringVar(value="")
        self.group_filter = tk.StringVar(value="")
        self.group_by_material = tk.BooleanVar(value=False)
        self.grid_cell_count = int(cell) if int(cell) > 0 else 16
        self.bsa_header = None
        self._resizing = False
        self._render_pending = False
        self._defer_first_present = False
        self._render_after_id = None
        self._after_id = None
        self._last_size = (0, 0)
        self._d3d9_failed = False
        self._render_stage = ""
        self.backend = "unknown"

        self.root.title(L("title"))
        apply_font(self.root, lang.current)
        self._build_ui()
        lang.on_change(self._on_language_change)

        if model_path:
            self.load_model(model_path)
        else:
            self._set_status(L("status_no_model"))
        if bsa_path and self.model is not None and self.model.is_bma:
            self.load_bsa(bsa_path)

        self._schedule_render()
        self._tick()

    # -- UI construction -----------------------------------------------------
    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=4)
        top.pack(side="top", fill="x")
        ttk.Button(top, text=L("btn_open"), command=self.on_open_model).pack(side="left")
        ttk.Button(top, text=L("btn_open_bsa"), command=self.on_open_bsa).pack(side="left")
        ttk.Label(top, text=L("lbl_bg")).pack(side="left", padx=(8, 2))
        self._bg_menu = ttk.Combobox(top, state="readonly", width=9,
                                     values=[L(k) for k in BG_KEYS])
        self._bg_menu.current(BG_KEYS.index(self.background_key.get()))
        self._bg_menu.pack(side="left")
        self._bg_menu.bind("<<ComboboxSelected>>", self._on_bg_menu)
        ttk.Label(top, text=L("lbl_tex")).pack(side="left", padx=(8, 2))
        self._tex_menu = ttk.Combobox(top, state="readonly", width=7,
                                      values=[L(k) for k in TEX_KEYS])
        self._tex_menu.current(TEX_KEYS.index(
            "tex_game" if self.texture_resolver is not None else "tex_local"))
        self._tex_menu.pack(side="left")
        self._tex_menu.bind("<<ComboboxSelected>>", self._on_texture_menu)
        ttk.Checkbutton(top, text=L("chk_grid"), variable=self.grid_enabled,
                        command=self._schedule_render).pack(side="left", padx=4)
        ttk.Checkbutton(top, text=L("chk_checker"), variable=self.checkerboard,
                        command=self._schedule_render).pack(side="left")
        ttk.Checkbutton(top, text=L("chk_wire"), variable=self.wireframe,
                        command=self._schedule_render).pack(side="left", padx=4)
        ttk.Checkbutton(top, text=L("chk_alpha_test"),
                        variable=self.alpha_test,
                        command=self._schedule_render).pack(side="left", padx=4)
        ttk.Checkbutton(top, text=L("chk_skeleton"), variable=self.skeleton,
                        command=self._schedule_render).pack(side="left", padx=4)
        ttk.Label(top, text=L("lbl_shading")).pack(side="left", padx=(8, 2))
        self._shading_menu = ttk.Combobox(top, state="readonly", width=14,
                                          values=[L(k) for k in SHADING_KEYS])
        self._shading_menu.current(SHADING_KEYS.index(
            SHADING_KEY_BY_VALUE.get(self.shading.get(), "mode_texture")))
        self._shading_menu.pack(side="left")
        self._shading_menu.bind("<<ComboboxSelected>>", self._on_shading_menu)
        ttk.Label(top, text=L("lbl_view")).pack(side="left", padx=(8, 2))
        self._view_menu = ttk.Combobox(top, state="readonly", width=8,
                                       values=[L(k) for k in VIEW_KEYS])
        self._view_menu.current(VIEW_KEYS.index(
            VIEW_KEY_BY_VALUE.get(self.view.get(), "view_iso")))
        self._view_menu.pack(side="left")
        self._view_menu.bind("<<ComboboxSelected>>", self._on_view_menu)
        ttk.Label(top, text=L("lbl_zoom")).pack(side="left", padx=(8, 2))
        zoom = ttk.Entry(top, textvariable=self.zoom_pct, width=6)
        zoom.pack(side="left")
        zoom.bind("<Return>", lambda _e: self._schedule_render())
        ttk.Button(top, text=L("zoom_fit"), command=self.best_fit).pack(side="left", padx=2)
        ttk.Label(top, text=L("lang_label")).pack(side="left", padx=(8, 2))
        self._lang_menu = ttk.Combobox(top, state="readonly", width=8,
                                       values=[LANGUAGE_NAMES[c] for c in LANGUAGES])
        self._lang_menu.set(LANGUAGE_NAMES.get(lang.current, "English"))
        self._lang_menu.pack(side="left")
        self._lang_menu.bind("<<ComboboxSelected>>", self._on_language_menu)
        tools = ttk.Frame(self.root, padding=(4, 0, 4, 2))
        tools.pack(side="top", fill="x")
        ttk.Button(tools, text=L("btn_png_view"),
                   command=self.export_png_view).pack(side="left")
        ttk.Button(tools, text=L("btn_png_montage"),
                   command=self.export_montage).pack(side="left", padx=4)
        ttk.Button(tools, text=L("btn_export_json"),
                   command=self.export_groups_json_file).pack(side="left", padx=4)
        ttk.Button(tools, text=L("btn_export_bone"),
                   command=self.export_bones_json_file).pack(side="left")

        body = ttk.Frame(self.root)
        body.pack(side="top", fill="both", expand=True)
        self.present_host = tk.Frame(body, background="black", width=640, height=480)
        self.present_host.pack(side="left", fill="both", expand=True)
        self.present_host.pack_propagate(False)
        self.present_host.bind("<Configure>", self._on_configure)
        self.present_host.bind("<ButtonPress-1>", self._on_orbit_press)
        self.present_host.bind("<B1-Motion>", self._on_orbit_drag)
        self.present_host.bind("<ButtonRelease-1>", self._on_orbit_release)

        # viewer1-style single right column (no Notebook tabs).  A canvas keeps
        # the four sections stackable at any window height.
        side = ttk.Frame(body, width=380)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)
        side_canvas = tk.Canvas(side, width=360, highlightthickness=0)
        side_vsb = ttk.Scrollbar(side, orient="vertical", command=side_canvas.yview)
        side_canvas.configure(yscrollcommand=side_vsb.set)
        side_vsb.pack(side="right", fill="y")
        side_canvas.pack(side="left", fill="both", expand=True)
        column = ttk.Frame(side_canvas)
        side_win = side_canvas.create_window((0, 0), window=column, anchor="nw")
        # Keep the column at the canvas width: wide children (text entries,
        # treeview columns) must not push the panel under the window edge.
        side_canvas.bind("<Configure>", lambda e: side_canvas.itemconfigure(
            side_win, width=max(int(e.width), 120)))
        column.bind("<Configure>", lambda _e: side_canvas.configure(
            scrollregion=side_canvas.bbox("all")))
        self.group_tab = ttk.LabelFrame(column, text=L("tab_groups"), padding=2)
        self.group_tab.pack(side="top", fill="x", pady=(0, 4))
        self.bone_tab = ttk.LabelFrame(column, text=L("tab_bones"), padding=2)
        self.bone_tab.pack(side="top", fill="x", pady=(0, 4))
        self.material_tab = ttk.LabelFrame(column, text=L("tab_materials"), padding=2)
        self.material_tab.pack(side="top", fill="x", pady=(0, 4))
        self.attach_tab = ttk.LabelFrame(column, text=L("tab_attach"), padding=2)
        self.attach_tab.pack(side="top", fill="x")
        self._build_bone_tab()
        self._build_group_tab()
        self._build_material_tab()
        self._build_attach_tab()

        bottom = ttk.Frame(self.root, padding=4)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text=L("anim_play"), command=self.play).pack(side="left")
        ttk.Button(bottom, text=L("anim_pause"), command=self.pause).pack(side="left")
        ttk.Button(bottom, text=L("anim_stop"), command=self.stop).pack(side="left")
        ttk.Checkbutton(bottom, text=L("anim_loop"), variable=self.loop).pack(side="left", padx=4)
        ttk.Label(bottom, text=L("anim_fps")).pack(side="left")
        ttk.Entry(bottom, textvariable=self.fps, width=5).pack(side="left")
        self.frame_slider = ttk.Scale(bottom, from_=0, to=0, orient="horizontal",
                                      command=self._on_frame_slider)
        self.frame_slider.pack(side="left", fill="x", expand=True, padx=4)
        self.frame_label = ttk.Label(bottom, text=L("anim_frame", f=0, n=0))
        self.frame_label.pack(side="left")
        self.status = tk.StringVar(value=L("status_ready"))
        ttk.Label(self.root, textvariable=self.status, anchor="w", relief="sunken",
                  padding=3).pack(side="bottom", fill="x")

    def _build_bone_tab(self) -> None:
        bar = ttk.Frame(self.bone_tab, padding=4)
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text=L("hint_bone")).pack(side="left")
        ttk.Button(bar, text=L("btn_bone_clear"), command=self.clear_bone_selection).pack(side="right")
        filt = ttk.Frame(self.bone_tab, padding=(4, 0, 4, 2))
        filt.pack(side="top", fill="x")
        ttk.Label(filt, text=L("lbl_search")).pack(side="left")
        ttk.Entry(filt, textvariable=self.bone_filter).pack(side="left", fill="x", expand=True)
        self.bone_filter.trace_add("write", lambda *_a: self._populate_model_tabs())
        self.bone_tree = ttk.Treeview(self.bone_tab, columns=("idx", "name", "parent", "inf"),
                                      show="headings", selectmode="extended")
        self.bone_tree.heading("idx", text=L("col_idx"))
        self.bone_tree.heading("name", text=L("col_name"))
        self.bone_tree.heading("parent", text=L("col_parent"))
        self.bone_tree.heading("inf", text=L("col_inf"))
        for col, width in (("idx", 36), ("name", 130), ("parent", 52), ("inf", 52)):
            self.bone_tree.column(col, width=width, minwidth=width,
                                  stretch=(col == "name"))
        self.bone_tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(self.bone_tab, orient="vertical", command=self.bone_tree.yview)
        sb.pack(side="right", fill="y")
        self.bone_tree.configure(yscrollcommand=sb.set)
        self.bone_tree.bind("<<TreeviewSelect>>", self._on_bone_select)
        self.bone_info = tk.StringVar(value="")
        ttk.Label(self.bone_tab, textvariable=self.bone_info, anchor="w", padding=3).pack(side="bottom", fill="x")

    def _build_group_tab(self) -> None:
        bar = ttk.Frame(self.group_tab, padding=(4, 0, 4, 2))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text=L("lbl_search")).pack(side="left")
        ttk.Entry(bar, textvariable=self.group_filter).pack(side="left", fill="x", expand=True)
        self.group_filter.trace_add("write", lambda *_a: self._populate_model_tabs())
        bar2 = ttk.Frame(self.group_tab, padding=(4, 0, 4, 2))
        bar2.pack(side="top", fill="x")
        ttk.Radiobutton(bar2, text=L("grp_by_group"), value=False,
                        variable=self.group_by_material,
                        command=self._populate_model_tabs).pack(side="left")
        ttk.Radiobutton(bar2, text=L("grp_by_mat"), value=True,
                        variable=self.group_by_material,
                        command=self._populate_model_tabs).pack(side="left", padx=8)
        self.group_tree = ttk.Treeview(self.group_tab, columns=("grp", "mat", "tri", "tex", "shader"),
                                       show="headings", selectmode="extended")
        for col, key in (("grp", "col_grp"), ("mat", "col_mat"), ("tri", "col_tri"),
                         ("tex", "col_tex"), ("shader", "col_shader")):
            self.group_tree.heading(col, text=L(key))
        # The side column is a fixed 380 px; default Treeview widths (~200 px
        # each) hid 三角/贴图/着色 completely, which read as "all zeros".
        for col, width in (("grp", 34), ("mat", 34), ("tri", 52),
                           ("tex", 126), ("shader", 108)):
            self.group_tree.column(col, width=width, minwidth=width,
                                   stretch=False)
        self.group_tree.bind("<<TreeviewSelect>>", self._on_group_select)
        self.group_tree.pack(side="left", fill="both", expand=True)

    def _build_material_tab(self) -> None:
        bar = ttk.Frame(self.material_tab, padding=(4, 0, 4, 2))
        bar.pack(side="top", fill="x")
        ttk.Label(bar, text=L("lbl_mat_block")).pack(side="left")
        self._mat_block_combo = ttk.Combobox(bar, state="readonly", width=18, values=[])
        self._mat_block_combo.pack(side="left", fill="x", expand=True)
        self._mat_block_combo.bind("<<ComboboxSelected>>", self._on_mat_block_select)
        bar2 = ttk.Frame(self.material_tab, padding=(4, 0, 4, 2))
        bar2.pack(side="top", fill="x")
        ttk.Label(bar2, text=L("lbl_mat_shader")).pack(side="left")
        self._mat_family_combo = ttk.Combobox(bar2, state="readonly", width=22, values=[])
        self._mat_family_combo.pack(side="left", fill="x", expand=True)
        self._mat_family_combo.bind("<<ComboboxSelected>>", self._on_mat_family_select)
        hdr = ttk.Frame(self.material_tab, padding=(4, 0, 4, 2))
        hdr.pack(side="top", fill="x")
        self._mat_header_vars = {}
        for key, label in (("alpharef", "mat_alpharef"), ("blend", "mat_blend"),
                           ("flags", "mat_flags"), ("opacity", "mat_opacity")):
            ttk.Label(hdr, text=L(label), width=9).pack(side="left")
            var = tk.StringVar(value="")
            ttk.Entry(hdr, textvariable=var, width=5).pack(side="left")
            self._mat_header_vars[key] = var
        anim = ttk.Frame(self.material_tab, padding=(4, 0, 4, 2))
        anim.pack(side="top", fill="x")
        self._mat_anim_flags = {
            "opacity_anim": tk.BooleanVar(value=False),   # flags bit10
            "texgen_anim": tk.BooleanVar(value=False),    # flags bit5
        }
        for key, label in (("opacity_anim", "chk_opacity_anim"),
                           ("texgen_anim", "chk_texgen_anim")):
            ttk.Checkbutton(anim, text=L(label),
                            variable=self._mat_anim_flags[key]).pack(
                                side="left", padx=(0, 10))
        curve = ttk.Frame(self.material_tab, padding=(4, 0, 4, 2))
        curve.pack(side="top", fill="x")
        ttk.Label(curve, text=L("lbl_opacity_curve")).pack(side="left")
        self._mat_curve_var = tk.StringVar(value="")
        ttk.Entry(curve, textvariable=self._mat_curve_var).pack(
            side="left", fill="x", expand=True)
        self._mat_params_frame = ttk.Frame(self.material_tab, padding=4)
        self._mat_params_frame.pack(side="top", fill="x")
        btns = ttk.Frame(self.material_tab, padding=4)
        btns.pack(side="top", fill="x")
        ttk.Button(btns, text=L("mat_apply"), command=self._apply_material).pack(side="left")
        ttk.Button(btns, text=L("mat_saveas"), command=self._save_material_as).pack(side="left", padx=4)
        ttk.Checkbutton(btns, text=L("chk_mat_all"),
                        variable=self._mat_scope_all).pack(side="left", padx=4)
        ttk.Button(btns, text=L("mat_overlay"),
                   command=self._add_overlay_material).pack(side="left", padx=4)
        self.material_text = tk.Text(self.material_tab, width=44, height=8, wrap="none")
        self.material_text.pack(side="top", fill="both", expand=True)
        self.material_text.insert("1.0", L("mat_readonly"))
        self.material_text.configure(state="disabled")

    def _build_attach_tab(self) -> None:
        hint = ttk.Label(self.attach_tab, text=L("attach_hint"), padding=4, wraplength=340)
        hint.pack(side="top", fill="x")
        src = ttk.Frame(self.attach_tab, padding=4)
        src.pack(side="top", fill="x")
        ttk.Button(src, text=L("attach_import"),
                   command=self._import_attach_points).pack(side="left")
        self._attach_point_choice = tk.StringVar(value="")
        self._attach_point_combo = ttk.Combobox(
            src, textvariable=self._attach_point_choice, state="readonly",
            width=18, values=[])
        self._attach_point_combo.pack(side="left", fill="x", expand=True, padx=4)
        ttk.Label(src, text=L("attach_slot")).pack(side="left")
        self._attach_target_slot = tk.StringVar(value="0")
        ttk.Spinbox(src, from_=0, to=ATTACH_SLOT_COUNT - 1, width=3,
                    textvariable=self._attach_target_slot).pack(side="left")
        ttk.Button(src, text=L("attach_assign"),
                   command=self._assign_attach_point).pack(side="left", padx=4)
        self._attach_points = []
        cols = ("slot", "bone", "x", "y", "z", "rx", "ry", "rz", "scale", "ptb")
        self.attach_tree = ttk.Treeview(self.attach_tab, columns=cols, show="headings", height=7)
        labels = {"slot": "attach_slot", "bone": "attach_bone", "scale": "attach_scale",
                  "ptb": "ptb_col"}
        for col in cols:
            key = labels.get(col)
            self.attach_tree.heading(col, text=(L(key) if key else col))
            self.attach_tree.column(col, width=52 if col != "ptb" else 150,
                                    stretch=False)
        self.attach_tree.pack(side="top", fill="x", padx=4)
        self.attach_tree.bind("<<TreeviewSelect>>", self._on_attach_select)
        form = ttk.Frame(self.attach_tab, padding=4)
        form.pack(side="top", fill="x")
        self.attach_vars = {k: tk.StringVar() for k in cols if k != "ptb"}
        for k in self.attach_vars:
            row = ttk.Frame(form)
            row.pack(side="top", fill="x")
            ttk.Label(row, text=k, width=8).pack(side="left")
            ttk.Entry(row, textvariable=self.attach_vars[k]).pack(side="left", fill="x", expand=True)
        btns = ttk.Frame(self.attach_tab, padding=4)
        btns.pack(side="top", fill="x")
        ttk.Button(btns, text=L("attach_save"), command=self.save_attach_points).pack(side="left")
        ttk.Button(btns, text=L("attach_saveas"), command=self.save_attach_points_as).pack(side="left", padx=4)
        self.attach_status = tk.StringVar(value="")
        ttk.Label(self.attach_tab, textvariable=self.attach_status, anchor="w", padding=3,
                  wraplength=340).pack(side="top", fill="x")
        self._attach_records = [(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)] * ATTACH_SLOT_COUNT

        # Attach-point PTB preview (spec frontend/bma-viewer2.md §13.3).  The
        # list is read-only: no .atom write exists on this path.
        ptb_box = ttk.Frame(self.attach_tab, padding=4)
        ptb_box.pack(side="top", fill="x")
        ttk.Label(ptb_box, text=L("ptb_col"), width=8).pack(side="left")
        self.ptb_choice = tk.StringVar(value="")
        self._ptb_combo = ttk.Combobox(ptb_box, textvariable=self.ptb_choice,
                                       state="readonly", width=22, values=[])
        self._ptb_combo.pack(side="left", fill="x", expand=True)
        self._ptb_combo.bind("<<ComboboxSelected>>", self._on_ptb_choice)
        ptb_btns = ttk.Frame(self.attach_tab, padding=4)
        ptb_btns.pack(side="top", fill="x")
        ttk.Button(ptb_btns, text=L("ptb_preview"),
                   command=self._start_ptb_preview).pack(side="left")
        ttk.Button(ptb_btns, text=L("ptb_stop"),
                   command=self._stop_ptb_preview).pack(side="left", padx=4)
        self.ptb_status = tk.StringVar(value=L("ptb_none"))
        ttk.Label(self.attach_tab, textvariable=self.ptb_status, anchor="w", padding=3,
                  wraplength=340, justify="left").pack(side="top", fill="x")

    # -- model / BSA loading -------------------------------------------------
    def on_open_model(self) -> None:
        path = filedialog.askopenfilename(
            title=L("dlg_bma_title"),
            filetypes=[(L("ft_model"), "*.bma *.bms"),
                       (L("ft_bma"), "*.bma"), (L("ft_bms"), "*.bms"),
                       (L("ft_all"), "*.*")])
        if path:
            self.load_model(path)

    def export_png_view(self) -> None:
        if not self.model_path:
            return
        out = filedialog.asksaveasfilename(
            title=L("btn_png_view"), defaultextension=".png",
            filetypes=[("PNG", "*.png")])
        if not out:
            return
        try:
            from bench import render_png
            bsa = str(getattr(self.animation, "path", "") or "") or None
            mode = self.shading.get()
            if mode == "bone":
                mode = "group"   # headless has no bone overlay; use group colours
            render_png(str(self.model_path), out, view=self.view.get(),
                       zoom_pct=float(self.zoom_pct.get()), cell=1024,
                       offscreen=True, bsa_path=bsa,
                       shading_mode=mode,
                       texture_resolver=self.texture_resolver)
            self._set_status("PNG: %s" % out)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))

    def export_montage(self) -> None:
        if not self.model_path:
            return
        out = filedialog.asksaveasfilename(
            title=L("btn_png_montage"), defaultextension=".png",
            filetypes=[("PNG", "*.png")])
        if not out:
            return
        try:
            from bench import render_montage
            bsa = str(getattr(self.animation, "path", "") or "") or None
            render_montage(str(self.model_path), out, cell=512,
                           offscreen=True, bsa_path=bsa,
                           texture_resolver=self.texture_resolver)
            self._set_status("PNG: %s" % out)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))

    def export_groups_json_file(self) -> None:
        if not self.model_path:
            return
        out = filedialog.asksaveasfilename(
            title=L("btn_export_json"), defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not out:
            return
        try:
            from bma_model import Model as LegacyModel, export_groups_json
            legacy = LegacyModel(str(self.model_path))
            export_groups_json(legacy, out)
            self._set_status("JSON: %s" % out)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))

    def export_bones_json_file(self) -> None:
        if not self.model_path:
            return
        out = filedialog.asksaveasfilename(
            title=L("btn_export_bone"), defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not out:
            return
        try:
            from bma_model import Model as LegacyModel, export_bones_json
            legacy = LegacyModel(str(self.model_path))
            export_bones_json(legacy, out)
            self._set_status("JSON: %s" % out)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))

    def on_open_bsa(self) -> None:
        if self.model is None or not self.model.is_bma:
            messagebox.showwarning(L("err_title"), L("err_bsa_bms"))
            return
        path = filedialog.askopenfilename(title=L("dlg_bsa_title"),
                                          filetypes=[(L("ft_bsa"), "*.bsa"), (L("ft_all"), "*.*")])
        if path:
            self.load_bsa(path)

    def load_model(self, path) -> bool:
        try:
            model = Model2(path, texture_resolver=self.texture_resolver)
        except Exception as exc:
            messagebox.showerror(L("err_title"), L("err_read", e=exc))
            self._set_status(L("err_read", e=exc))
            return False
        if "viewer2_" not in Path(path).name:
            self._overlay_source = None
        self._teardown_renderer()
        self._d3d9_release_ptb_renderer()
        self._ptb_render_failed = False
        self._ptb_render_error = ""
        if self.preview is not None:
            self.preview.clear()
            self.preview = None
        self.ptb_rows = []
        self._ptb_selected_key = None
        self.model = model
        self.model_path = Path(path)
        self.animation = None
        self.bsa_header = None
        self.frame = 0
        self.selected_bones.clear()
        self._sel_groups.clear()
        self._sel_mats.clear()
        self.bone_subsets = BoneSubsetIndex(model)
        self.backend = self.scene.backend if self.scene else self.backend
        try:
            self._ensure_scene()
            self.renderer = StaticRenderer(self.scene, model)
        except Exception as exc:
            self.renderer = None
            self._d3d9_failed = True
            self._set_status(L("status_d3d9_fail", e=exc) + " [scene]")
            # still populate model tabs; rendering can't proceed
        self._populate_model_tabs()
        self._populate_attach()
        self._populate_materials()
        self._update_frame_slider()
        self._set_status_loaded()
        self._schedule_render()
        return True

    def load_bsa(self, path) -> bool:
        if self.model is None or not self.model.is_bma:
            messagebox.showwarning(L("err_title"), L("err_bsa_bms"))
            return False
        try:
            animation = BsaAnimation(self.model, path)
        except (BsaError, Exception) as exc:
            messagebox.showerror(L("err_title"), L("err_read", e=exc))
            self._set_status(L("err_read", e=exc))
            return False
        self.animation = animation
        self.bsa_header = dict(animation.header)
        self.frame = 0
        if self.renderer is not None:
            self.renderer.set_animation(animation, 0)
        self._update_frame_slider()
        self._update_bsa_header_text()
        self._schedule_render()
        return True

    def _teardown_renderer(self) -> None:
        self._d3d9_release_ptb_renderer()
        if self.renderer is not None:
            try:
                self.renderer.release()
            except Exception:
                pass
            self.renderer = None

    # -- scene / present -----------------------------------------------------
    def _ensure_scene(self) -> None:
        if self.scene is not None or self._d3d9_failed:
            if self.scene is None and self._d3d9_failed:
                raise RuntimeError("D3D9 previously failed; not retrying")
            return
        host = self.present_host
        host.update_idletasks()
        w = max(host.winfo_width(), 16)
        h = max(host.winfo_height(), 16)
        hwnd = host.winfo_id()
        try:
            self.scene = D3D9Scene(w, h, mode="offscreen" if self.offscreen else "present",
                                   parent_hwnd=None if self.offscreen else hwnd,
                                   dll_path=self.gpu_dll)
            self.backend = self.scene.backend
            if not self.offscreen:
                # A Present issued before the Tk host frame is actually mapped
                # is lost (window DC stays black; back buffer is fine).
                # _render_once waits for real mapping, not a fixed delay.
                self._defer_first_present = True
        except Exception as exc:
            # D3D9 failure is explicit; do not retry.  No fake success.
            self._d3d9_failed = True
            self.backend = "offscreen" if self.offscreen else "unknown"
            raise

    def _on_configure(self, event) -> None:
        if self._resizing:
            return
        # D3D9 failure is explicit and not retried (no render on a broken device).
        if self._d3d9_failed:
            return
        w = max(int(event.width), 16)
        h = max(int(event.height), 16)
        if (w, h) == self._last_size:
            return
        self._last_size = (w, h)
        self._resizing = True
        try:
            ok = True
            if self.scene is not None and self.scene.width and self.scene.height:
                if (w, h) != (self.scene.width, self.scene.height):
                    try:
                        self.scene.resize(w, h)
                    except ff.DeviceLost as exc:
                        # Device lost during Reset rebuild: explicit, no retry,
                        # no render against released/rebuilt-partial resources.
                        self._set_status(L("status_device_lost", e=exc))
                        self._d3d9_failed = True
                        ok = False
                    except Exception as exc:
                        self._set_status(L("status_d3d9_fail", e=exc) + " [resize]")
                        self._d3d9_failed = True
                        ok = False
            # Never present a stale frame after a failed resize/rebuild.
            if ok:
                self._schedule_render()
        finally:
            self._resizing = False

    def _schedule_render(self) -> None:
        if self._render_pending:
            return
        self._render_pending = True
        try:
            self._render_after_id = self.root.after_idle(self._render_once)
        except Exception:
            self._render_pending = False

    def _first_present_ready(self) -> bool:
        """True only once the Tk host actually owns a mapped child window."""
        try:
            return bool(self.root.winfo_ismapped()
                        and self.root.winfo_viewable()
                        and self.present_host.winfo_ismapped())
        except Exception:
            return False

    def _render_once(self) -> None:
        self._render_pending = False
        self._render_after_id = None
        if self.scene is not None and self._defer_first_present:
            # Wait for actual host mapping (a fixed sleep still raced on
            # slower layouts); then give one extra timer turn before Present.
            self._render_pending = True
            delay = 16
            if self._first_present_ready():
                self._defer_first_present = False
            try:
                self._render_after_id = self.root.after(delay, self._render_once)
            except Exception:
                self._render_pending = False
            return
        self.render()

    # -- rendering -----------------------------------------------------------
    def render(self) -> None:
        if self.scene is None or self.renderer is None or self.model is None:
            return
        if self._d3d9_failed:
            return
        try:
            w = max(self.scene.width, 16)
            h = max(self.scene.height, 16)
            camera = fit_camera(self.model, self._view_value(), w, h,
                                self.zoom_pct.get(),
                                yaw_pitch=(self._orbit_yaw, self._orbit_pitch))
            self.renderer.shading_mode = self._shading_value()
            if self.renderer.shading_mode == "group":
                self.renderer.highlight_indices = set(self._sel_groups)
            elif self.renderer.shading_mode == "material":
                self.renderer.highlight_indices = set(self._sel_mats)
            else:
                self.renderer.highlight_indices = set()
            self.renderer.wireframe = bool(self.wireframe.get())
            self.renderer.alpha_test_override = bool(self.alpha_test.get())
            self.renderer.alpha_test_status = alpha_test_label(
                self.renderer.alpha_test_override)
            background = BACKGROUNDS[self.background_key.get()]
            palette = None
            if self.animation is not None:
                try:
                    palette = self.animation.palette(self.frame)
                except Exception:
                    palette = None
            if self.preview is not None:
                self.preview.set_bone_matrices(palette)
            particle_pass = self._ptb_particle_pass if self.preview is not None else None
            self._render_stage = "draw"
            self.renderer.render(camera, background=background,
                                 particle_pass=particle_pass)
            self._render_stage = "overlay"
            self._render_overlays(camera, background)
            if self.preview is not None:
                self._update_ptb_status()
                records, alive = self.preview.particle_counts()
                if self.preview.active:
                    base = self.status.get()
                    marker = " | ptb=%s particles=%d live=%d" % (
                        self.preview.ptb_name, records, alive)
                    if " | ptb=" in base:
                        base = base.split(" | ptb=")[0]
                    self._set_status(base + marker)
            self._render_stage = "present"
            if self.scene.mode == "present":
                self.scene.present()
        except ff.DeviceLost as exc:
            self._set_status(L("status_device_lost", e=exc))
        except Exception as exc:
            # No silent black screen; report the layer.  Do not retry D3D9.
            stage = getattr(self, "_render_stage", "?")
            self._render_stage = ""
            self._set_status(L("status_d3d9_fail", e=exc) + " [%s]" % stage)

    def _render_overlays(self, camera, background) -> None:
        # Editor-style ground grid + bone highlight overlays.  Never clears the
        # model frame (flags=0), never fabricates a checkerboard, never re-raises.
        # Bone highlight is independent of the ground-grid toggle.
        try:
            if self.grid_enabled.get():
                grid = self.current_grid()
                if grid is not None:
                    self._draw_ground_grid(grid, camera, background)
        except Exception:
            pass
        try:
            if self.skeleton.get():
                self._draw_skeleton(camera, background)
        except Exception:
            pass
        try:
            self._render_bone_highlights(camera, background)
        except Exception:
            return

    def _draw_ground_grid(self, grid: "GridSpec", camera, background) -> None:
        scene = self.scene
        renderer = self.renderer
        if scene is None or renderer is None or renderer.vertex_shader is None:
            return
        if renderer.resources is None or renderer.resources.declaration is None:
            return
        import numpy as _np
        from shaders import identity_palette_upload, PALETTE_BASE_REGISTER, PALETTE_REGISTER_COUNT
        STRIDE = 44
        def line_verts(segments):
            out = _np.zeros((len(segments) * 2, 11), dtype=_np.float32)
            for i, (a, b) in enumerate(segments):
                for j, p in enumerate((a, b)):
                    out[i * 2 + j, 0:3] = p
                    out[i * 2 + j, 3] = 1.0
                    out[i * 2 + j, 4:7] = (0.0, 1.0, 0.0)  # no bones/weights -> non-skinned
            return out.tobytes()
        scene.set_base_render_states()
        scene.set_render_state(D3DRS_FILLMODE, D3DFILL_SOLID)
        scene.set_render_state(ff.D3DRS_ALPHABLENDENABLE, 0)
        scene.set_render_state(D3DRS_ZWRITEENABLE, 1)
        scene.set_vertex_shader(renderer.vertex_shader)
        scene.set_pixel_shader(renderer._shading_ps["flat"])
        scene.set_vertex_declaration(renderer.resources.declaration)
        scene.set_stream_source(0, None, 0, STRIDE)
        scene.set_stream_source(1, None, 0, 8)
        scene.set_indices(None)
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        scene.set_vertex_shader_constants(4, (0.0,) * 16, 4)
        scene.set_vertex_shader_constants(8, (0.0, 1.0, 1.0 / 512.0, 2.0), 1)
        scene.set_vertex_shader_constants(10, (1.0, 1.0, 1.0, 255.001007), 1)
        scene.set_vertex_shader_constants(11, (*camera.eye, 1.0 / 2048.0), 1)
        scene.set_vertex_shader_constants(12, (0.0,) * 12, 3)
        ident = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        scene.set_vertex_shader_constants(15, ident, 4)
        scene.set_vertex_shader_constants(19, ident, 4)
        scene.set_vertex_shader_constants(PALETTE_BASE_REGISTER, identity_palette_upload(), PALETTE_REGISTER_COUNT)
        scene.begin(*background, 1.0, flags=0)  # no clear; don't wipe model
        try:
            inner = grid.inner_segments()
            frame = grid.outer_frame()
            scene.set_pixel_shader_constants(0, _argb_to_rgba(grid.line_color), 1)
            scene.draw_lines_up(line_verts(inner), STRIDE)
            scene.set_pixel_shader_constants(0, _argb_to_rgba(grid.frame_color), 1)
            scene.draw_lines_up(line_verts(frame), STRIDE)
        finally:
            scene.end()
        renderer.resources.bind(scene)  # restore model stream/indices

    def _draw_skeleton(self, camera, background) -> None:
        """Overlay the bind/current-pose bone lines (viewer1 skeleton parity)."""
        scene = self.scene
        renderer = self.renderer
        model = self.model
        if scene is None or renderer is None or model is None:
            return
        if renderer.resources is None or renderer.resources.declaration is None:
            return
        import numpy as _np
        from shaders import identity_palette_upload, PALETTE_BASE_REGISTER, PALETTE_REGISTER_COUNT
        joints = getattr(model, "joints", None)
        if joints is None or len(joints) == 0:
            return
        if self.animation is not None:
            try:
                posed = _np.asarray(self.animation.palette(self.frame), dtype=_np.float64)
                if posed.ndim == 3 and posed.shape[0] == len(joints):
                    joints = posed[:, 3, 0:3]
            except Exception:
                pass
        parents = getattr(model, "parents", None)
        if parents is None:
            return
        segments = []
        for i in range(min(len(joints), len(parents))):
            par = int(parents[i])
            if 0 <= par < len(joints) and par != i:
                segments.append((joints[par], joints[i]))
        if not segments:
            return
        STRIDE = 44
        out = _np.zeros((len(segments) * 2, 11), dtype=_np.float32)
        for i, (a, b) in enumerate(segments):
            for j, p in enumerate((a, b)):
                out[i * 2 + j, 0:3] = p
                out[i * 2 + j, 3] = 1.0
                out[i * 2 + j, 4:7] = (0.0, 1.0, 0.0)
        scene.set_base_render_states()
        scene.set_render_state(D3DRS_FILLMODE, D3DFILL_SOLID)
        scene.set_render_state(ff.D3DRS_ALPHABLENDENABLE, 0)
        scene.set_render_state(D3DRS_ZWRITEENABLE, 0)
        scene.set_vertex_shader(renderer.vertex_shader)
        scene.set_pixel_shader(renderer._shading_ps["flat"])
        scene.set_vertex_declaration(renderer.resources.declaration)
        scene.set_stream_source(0, None, 0, STRIDE)
        scene.set_stream_source(1, None, 0, 8)
        scene.set_indices(None)
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        scene.set_vertex_shader_constants(4, (0.0,) * 16, 4)
        scene.set_vertex_shader_constants(8, (0.0, 1.0, 1.0 / 512.0, 2.0), 1)
        scene.set_vertex_shader_constants(10, (1.0, 1.0, 1.0, 255.001007), 1)
        scene.set_vertex_shader_constants(11, (*camera.eye, 1.0 / 2048.0), 1)
        scene.set_vertex_shader_constants(12, (0.0,) * 12, 3)
        ident = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        scene.set_vertex_shader_constants(15, ident, 4)
        scene.set_vertex_shader_constants(19, ident, 4)
        scene.set_vertex_shader_constants(PALETTE_BASE_REGISTER, identity_palette_upload(),
                                          PALETTE_REGISTER_COUNT)
        scene.begin(*background, 1.0, flags=0)
        try:
            scene.set_pixel_shader_constants(0, (0.45, 0.85, 1.0, 1.0), 1)
            scene.draw_lines_up(out.tobytes(), STRIDE)
        finally:
            scene.end()
        renderer.resources.bind(scene)

    def _render_bone_highlights(self, camera, background) -> None:
        """Overlay prebuilt per-bone triangle subsets in a distinct color.

        Uses BoneSubsetIndex (prebuilt; no per-frame Python filtering), draws
        each selected bone's subset with a flat color, never clears, never
        re-raises.  Multi-select supported.
        """
        bone_mode = self.shading.get() == "bone"
        if not bone_mode and not self.selected_bones:
            return
        if self.bone_subsets is None or self.model is None:
            return
        scene = self.scene
        renderer = self.renderer
        if scene is None or renderer is None or renderer.resources is None:
            return
        if renderer.vertex_shader is None or renderer.resources.declaration is None:
            return
        import numpy as _np
        from shaders import identity_palette_upload, PALETTE_BASE_REGISTER, PALETTE_REGISTER_COUNT
        scene.set_base_render_states()
        scene.set_render_state(D3DRS_FILLMODE, D3DFILL_SOLID)
        scene.set_render_state(ff.D3DRS_ALPHABLENDENABLE, 0)
        scene.set_vertex_shader(renderer.vertex_shader)
        scene.set_pixel_shader(renderer._shading_ps["flat"])
        scene.set_vertex_declaration(renderer.resources.declaration)
        scene.set_stream_source(0, renderer.resources.vertex_buffer, 0, 44)
        scene.set_stream_source(1, renderer.resources.tangent_buffer, 0, 8)
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        scene.set_vertex_shader_constants(4, (0.0,) * 16, 4)
        scene.set_vertex_shader_constants(8, (0.0, 1.0, 1.0 / 512.0, 2.0), 1)
        scene.set_vertex_shader_constants(10, (1.0, 1.0, 1.0, 255.001007), 1)
        scene.set_vertex_shader_constants(11, (*camera.eye, 1.0 / 2048.0), 1)
        scene.set_vertex_shader_constants(12, (0.0,) * 12, 3)
        ident = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        scene.set_vertex_shader_constants(15, ident, 4)
        scene.set_vertex_shader_constants(19, ident, 4)
        group_palettes = renderer._prepare_group_palettes()
        ngroups = len(group_palettes)
        scene.begin(*background, 1.0, flags=0)
        try:
            bone_list = (list(range(int(self.model.nbone))) if bone_mode
                         else sorted(self.selected_bones))
            for bone in bone_list:
                # Bucket the prebuilt subset by group so each draw uses the
                # same per-group 16-slot palette as the model pass (current
                # animation frame); highlight stays a pure-color overlay.
                by_group = self.bone_subsets.triangles_by_group(bone)
                for group in sorted(by_group):
                    tris = by_group[group]
                    if not tris or len(tris) % 3:
                        continue
                    arr = _np.array(tris, dtype="<u2")
                    palette = (group_palettes[group] if 0 <= group < ngroups
                               else identity_palette_upload())
                    ib = scene.create_index_buffer(arr.tobytes())
                    try:
                        scene.set_indices(ib)
                        if bone_mode:
                            from bench import _distinct_color
                            color = _distinct_color(bone)
                        else:
                            color = (1.0, 0.55, 0.10, 1.0)
                        scene.set_pixel_shader_constants(0, color, 1)
                        scene.set_vertex_shader_constants(PALETTE_BASE_REGISTER, palette, PALETTE_REGISTER_COUNT)
                        scene.draw_indexed_primitive(ff.D3DPT_TRIANGLELIST, 0, 0, self.model.nvert, 0, arr.size // 3)
                    finally:
                        scene.release_resource(ib)
        finally:
            scene.end()
        renderer.resources.bind(scene)

    # -- grid (testable structure; GPU overlay best-effort) ------------------
    def current_grid(self) -> GridSpec:
        return build_ground_grid(cell_count=self.grid_cell_count,
                                 checkerboard=bool(self.checkerboard.get()))

    # -- bones ---------------------------------------------------------------
    def _populate_model_tabs(self) -> None:
        self.bone_tree.delete(*self.bone_tree.get_children())
        self.group_tree.delete(*self.group_tree.get_children())
        self._sel_groups.clear()
        self._sel_mats.clear()
        model = self.model
        if model is None:
            return
        influence = [0] * max(int(model.nbone), 0)
        if model.nbone:
            for v in range(model.nvert):
                for lane in range(model.gb.shape[1]):
                    if int(model.gw[v, lane]) <= 0:
                        continue
                    b = int(model.gb[v, lane])
                    if 0 <= b < len(influence):
                        influence[b] += 1
        bf = self.bone_filter.get().strip().lower()
        for i in range(int(model.nbone)):
            parent = int(model.parents[i]) if i < len(model.parents) else -1
            name = model.bone_names[i] if i < len(model.bone_names) else ("bone%d" % i)
            inf = self.bone_subsets.influenced_count(i) if self.bone_subsets else influence[i]
            if bf and bf not in ("%d %s %d %d" % (i, name, parent, inf)).lower():
                continue
            self.bone_tree.insert("", "end", iid="b%d" % i,
                                  values=(i, name, parent, inf))
        gf = self.group_filter.get().strip().lower()
        if self.group_by_material.get():
            agg: dict[int, list] = {}
            for group in model.groups:
                mat = int(group[1])
                slot = agg.setdefault(mat, [0, 0])
                slot[0] += int(group[3]) // 3
                slot[1] += 1
            for mat in sorted(agg):
                tri, count = agg[mat]
                tex = ""
                if model.is_bma and mat < len(model.tex_names):
                    roles = model.texture_roles[mat] if mat < len(model.texture_roles) else {}
                    tex = str(roles.get("diffuse") or model.tex_names[mat] or "")
                shader = model.materials[mat]["family"] if mat < len(model.materials) else ""
                if gf and gf not in ("%d %d %s %s" % (mat, tri, tex, shader)).lower():
                    continue
                self.group_tree.insert("", "end", iid="m%d" % mat,
                                       values=("x%d" % count, mat, tri, tex, shader))
        else:
            for gi, group in enumerate(model.groups):
                mat = int(group[1])
                tri = int(group[3]) // 3
                tex = ""
                if model.is_bma and mat < len(model.tex_names):
                    roles = model.texture_roles[mat] if mat < len(model.texture_roles) else {}
                    tex = str(roles.get("diffuse") or model.tex_names[mat] or "")
                shader = model.materials[mat]["family"] if mat < len(model.materials) else ""
                if gf and gf not in ("%d %d %d %s %s" % (gi, mat, tri, tex, shader)).lower():
                    continue
                self.group_tree.insert("", "end", iid="g%d" % gi,
                                       values=(gi, mat, tri, tex, shader))
        if not model.is_bma:
            self._set_status(L("status_bms"))

    def _on_bone_select(self, _event=None) -> None:
        sel = self.bone_tree.selection()
        bones: set[int] = set()
        for iid in sel:
            if iid.startswith("b"):
                try:
                    bones.add(int(iid[1:]))
                except ValueError:
                    pass
        self.selected_bones = bones
        n = len(bones)
        if n == 0:
            self.bone_info.set("")
        elif n == 1:
            b = next(iter(bones))
            name = self.model.bone_names[b] if self.model and b < len(self.model.bone_names) else ""
            inf = self.bone_subsets.influenced_count(b) if self.bone_subsets else 0
            parent = int(self.model.parents[b]) if self.model and b < len(self.model.parents) else -1
            self.bone_info.set("bone %d %s | parent=%d | influenced-tris=%d" % (b, name, parent, inf))
        else:
            self.bone_info.set("%d bones selected (overlaid)" % n)
        self._schedule_render()

    def _on_group_select(self, _event=None) -> None:
        """Colour the selected groups/materials, dim the rest (viewer 1 rule).

        Group rows carry ``g<index>`` and material rows ``m<index>``; the
        shading mode follows the current grouping so the selection is visible.
        """
        sel = self.group_tree.selection()
        if self.group_by_material.get():
            groups, mats = set(), {int(iid[1:]) for iid in sel
                                   if iid.startswith("m")}
            mode = "material"
        else:
            groups, mats = {int(iid[1:]) for iid in sel
                            if iid.startswith("g")}, set()
            mode = "group"
        if groups == self._sel_groups and mats == self._sel_mats:
            return
        self._sel_groups, self._sel_mats = groups, mats
        if sel and self.shading.get() != mode:
            self.shading.set(mode)
            try:
                key = SHADING_KEY_BY_VALUE.get(mode, "mode_texture")
                self._shading_menu.current(SHADING_KEYS.index(key))
            except Exception:
                pass
        self._schedule_render()

    def clear_bone_selection(self) -> None:
        self.bone_tree.selection_remove(*self.bone_tree.get_children())
        self.selected_bones.clear()
        self.bone_info.set("")
        self._schedule_render()

    # -- shading / view ------------------------------------------------------
    def _menu_key(self, menu, keys: tuple[str, ...],
                  fallback: str) -> str:
        """Read the selected key by index (labels are localized)."""
        index = int(menu.current())
        return keys[index] if 0 <= index < len(keys) else fallback

    def _shading_value(self) -> str:
        key = self._menu_key(self._shading_menu, SHADING_KEYS,
                             SHADING_KEY_BY_VALUE.get(
                                 self.shading.get(), "mode_texture"))
        return SHADING_VALUE_BY_KEY.get(key, "texture")

    def _view_value(self) -> str:
        key = self._menu_key(self._view_menu, VIEW_KEYS,
                             VIEW_KEY_BY_VALUE.get(self.view.get(),
                                                   "view_iso"))
        return VIEW_VALUE_BY_KEY.get(key, DEFAULT_VIEW)

    def _on_shading_menu(self, _e=None) -> None:
        self.shading.set(self._shading_value())
        self._schedule_render()

    def _reset_orbit(self) -> None:
        yaw, pitch = VIEW_PRESETS.get(self._view_value(),
                                      VIEW_PRESETS[DEFAULT_VIEW])
        self._orbit_yaw, self._orbit_pitch = float(yaw), float(pitch)
        self._orbit_drag = None

    def _on_orbit_press(self, event) -> None:
        self._orbit_drag = (int(event.x), int(event.y))
        try:
            self.present_host.focus_set()
        except Exception:
            pass

    def _on_orbit_drag(self, event) -> None:
        if self._orbit_drag is None:
            return
        px, py = self._orbit_drag
        x, y = int(event.x), int(event.y)
        dx, dy = x - px, y - py
        self._orbit_drag = (x, y)
        if not dx and not dy:
            return
        self._orbit_yaw += dx * 0.01
        pitch = self._orbit_pitch - dy * 0.01
        limit = math.pi * 0.5 - 0.01
        self._orbit_pitch = max(-limit, min(limit, pitch))
        self._schedule_render()

    def _on_orbit_release(self, _event=None) -> None:
        self._orbit_drag = None

    def _on_view_menu(self, _e=None) -> None:
        self.view.set(self._view_value())
        self._reset_orbit()
        self._schedule_render()

    def _on_bg_menu(self, _e=None) -> None:
        self.background_key.set(self._menu_key(
            self._bg_menu, BG_KEYS, "bg_mid"))
        self._schedule_render()

    def _on_texture_menu(self, _e=None) -> None:
        want_game = self._menu_key(self._tex_menu, TEX_KEYS,
                                   "tex_local") == "tex_game"
        if want_game:
            resolver = self.texture_resolver
            if resolver is None:
                try:
                    from game_lookup import build_resolver
                    resolver = build_resolver("game", self.model_path)
                except Exception as exc:
                    self._tex_menu.current(TEX_KEYS.index("tex_local"))
                    self._set_status("texture-source=game:no-game-dir:%s" % exc)
                    return
                self.texture_resolver = resolver
        else:
            self.texture_resolver = None
        if self.model_path is not None:
            self.load_model(self.model_path)
        else:
            self._schedule_render()

    def best_fit(self) -> None:
        self.zoom_pct.set(100.0)
        self._reset_orbit()
        self._schedule_render()

    # -- playback ------------------------------------------------------------
    def _update_frame_slider(self) -> None:
        n = self.animation.frame_count if self.animation else 0
        self.frame_slider.configure(to=max(n - 1, 0))
        self.frame_slider.set(self.frame)
        self.frame_label.configure(text=L("anim_frame", f=self.frame, n=n))

    def _on_frame_slider(self, value) -> None:
        n = self.animation.frame_count if self.animation else 0
        if n <= 0:
            return
        f = int(float(value))
        if f != self.frame:
            self.set_frame(f)

    def set_frame(self, frame: int) -> None:
        n = self.animation.frame_count if self.animation else 0
        if n <= 0:
            self.frame = 0
        else:
            self.frame = int(frame) % n if self.loop.get() else max(0, min(int(frame), n - 1))
        if self.renderer is not None:
            self.renderer.set_frame(self.frame)
        self.frame_slider.set(self.frame)
        self.frame_label.configure(text=L("anim_frame", f=self.frame, n=n))
        self._schedule_render()

    def play(self) -> None:
        self.playing = True

    def pause(self) -> None:
        self.playing = False

    def stop(self) -> None:
        self.playing = False
        self.set_frame(0)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = now - self._ptb_last_time
        self._ptb_last_time = now
        preview_active = (self.preview is not None and self.preview.active
                          and not self._d3d9_failed)
        if preview_active:
            # 100 Hz fixed tick; one render frame advances floor(dt*100) ticks,
            # capped at 5 (spec §13.2).  No catch-up spiral.
            self.preview.advance(dt)
            self._schedule_render()
        if (self.renderer is not None and self.model is not None
                and self.model.has_time_varying_materials):
            # Both engine time gates (+0x20 bit5 UV, bit10 opacity) share one dt;
            # the viewer mirrors that so scrolling/rotating UVs and the opacity
            # flicker actually move.
            self.renderer.advance(dt)
            self.renderer.anim_time %= 1000.0
            self._schedule_render()
        if self.playing and self.animation is not None and self.animation.frame_count > 0:
            self.set_frame(self.frame + 1)
            try:
                fps = float(self.fps.get())
            except (ValueError, tk.TclError):
                fps = 12.0
            delay = int(max(1000.0 / max(fps, 0.1), 1))
        else:
            delay = 16 if preview_active else 33
        try:
            self._after_id = self.root.after(delay, self._tick)
        except tk.TclError:
            self._after_id = None

    def _update_bsa_header_text(self) -> None:
        if not self.bsa_header:
            return
        h = self.bsa_header
        self.status.set("%s | %s v%s.%s frames=%s bones=%s stride=%s label=0x%X %s=%s" % (
            L("status_backend", b=self.backend), L("bsa_header"),
            h.get("version_hi"), h.get("version_lo"), h.get("frame_count"),
            h.get("bone_count"), h.get("stride"), int(h.get("label_anim_header", 0)),
            self.backend, self.scene.backend if self.scene else self.backend))

    # -- AttachPoints --------------------------------------------------------
    def _load_atom_attachments(self) -> None:
        """Parse the optional ``--atom`` file once per model load (read-only)."""
        self.atom_attachments = None
        self._atom_parse_error = ""
        if not self.atom_path:
            return
        try:
            self.atom_attachments = atom_attach.AtomAttachments.parse_file(self.atom_path)
        except Exception as exc:
            self.atom_attachments = None
            self._atom_parse_error = ("atom-parse-error:%s:%s"
                                      % (type(exc).__name__, exc))

    def _import_attach_points(self) -> None:
        path = filedialog.askopenfilename(
            title=L("attach_import"),
            filetypes=[(L("ft_json"), "*.json"), (L("ft_all"), "*.*")])
        if path:
            self._load_attach_points(path)

    def _load_attach_points(self, path) -> dict:
        """Read a points JSON and fill the candidate list; never assigns a slot."""
        try:
            doc = load_attach_points_json(path)
        except Exception as exc:
            messagebox.showerror(L("err_title"), L("attach_json_invalid", e=exc))
            return {}
        self._attach_points = list(doc.get("points") or [])
        labels = []
        for index, point in enumerate(self._attach_points):
            if point.get("bound"):
                labels.append("%d: %s (bone %d)"
                              % (index, point.get("name") or "?",
                                 int(point["bone"])))
            else:
                labels.append("%d: %s (unbound)"
                              % (index, point.get("name") or "?"))
        self._attach_point_combo.configure(values=labels)
        if labels:
            self._attach_point_combo.current(0)
        self.attach_status.set(L("attach_imported", n=len(labels)))
        return doc

    def _assign_attach_point(self) -> None:
        index = self._attach_point_combo.current()
        if not 0 <= index < len(self._attach_points):
            self.attach_status.set(L("attach_pick_point"))
            return
        point = self._attach_points[index]
        try:
            slot = int(self._attach_target_slot.get())
        except (TypeError, ValueError):
            slot = -1
        if not 0 <= slot < ATTACH_SLOT_COUNT:
            self.attach_status.set(L("attach_slot_range"))
            return
        if not point.get("bound") or point.get("bone") is None \
                or int(point["bone"]) < 1:
            messagebox.showwarning(
                L("err_title"),
                L("attach_point_unbound", name=point.get("name") or "?",
                  why=point.get("warning") or "-"))
            return
        try:
            record = (int(point["bone"]),
                      float(point["pos"][0]), float(point["pos"][1]),
                      float(point["pos"][2]),
                      float(point["rot"][0]), float(point["rot"][1]),
                      float(point["rot"][2]), float(point["scale"]))
        except (TypeError, ValueError, IndexError) as exc:
            messagebox.showerror(L("err_title"), L("attach_json_invalid", e=exc))
            return
        self._attach_records[slot] = record
        self._refresh_attach_row(slot)
        self.attach_status.set(L("attach_assigned",
                                 name=point.get("name") or "?", slot=slot))

    def _refresh_attach_row(self, slot: int) -> None:
        iid = "s%d" % slot
        record = self._attach_records[slot]
        ptb = "-"
        if self.attach_tree.exists(iid):
            old = self.attach_tree.item(iid, "values")
            if len(old) >= 10:
                ptb = old[9]
        values = (str(slot), str(int(record[0])),
                  "%.6g" % record[1], "%.6g" % record[2], "%.6g" % record[3],
                  "%.6g" % record[4], "%.6g" % record[5], "%.6g" % record[6],
                  "%.6g" % record[7], ptb)
        if self.attach_tree.exists(iid):
            self.attach_tree.item(iid, values=values)
        else:
            self.attach_tree.insert("", "end", iid=iid, values=values)
        self.attach_tree.selection_set(iid)
        self.attach_tree.see(iid)
        self._on_attach_select()

    def _populate_attach(self) -> None:
        self.attach_tree.delete(*self.attach_tree.get_children())
        self._attach_points = []
        if hasattr(self, "_attach_point_combo"):
            self._attach_point_combo.configure(values=[])
        self._attach_records = [(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)] * ATTACH_SLOT_COUNT
        self._load_atom_attachments()
        if self.model_path is None:
            return
        try:
            self._attach_records = attach_points_read(self.model_path)
        except Exception as exc:
            self.attach_status.set(L("err_read", e=exc))
            return
        self.ptb_rows = atom_attach.slot_rows(self._attach_records, self.atom_attachments)
        for row in self.ptb_rows:
            names = row.ptb_names
            over = self.slot_ptb.get(str(row.slot))
            if over and over not in names:
                names = names + (over,)
            vals = ("%d" % row.slot, "%d" % int(row.bone),
                    "%.6g" % row.pos[0], "%.6g" % row.pos[1], "%.6g" % row.pos[2],
                    "%.6g" % row.rot[0], "%.6g" % row.rot[1], "%.6g" % row.rot[2],
                    "%.6g" % row.scale,
                    ", ".join(names) if names else "-")
            self.attach_tree.insert("", "end", iid="s%d" % row.slot, values=vals)
        if self.atom_attachments is not None and self.atom_attachments.root_entries():
            roots = []
            for entry in self.atom_attachments.root_entries():
                for name in entry.ptb_names:
                    if name not in roots:
                        roots.append(name)
            over = self.slot_ptb.get(atom_attach.ROOT_SLOT_KEY)
            if over and over not in roots:
                roots.append(over)
            coord = (self.atom_attachments.root_entries()[0].coord
                     or (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0))
            self.attach_tree.insert(
                "", "end", iid="sr",
                values=("root", "0",
                        "%.6g" % coord[0], "%.6g" % coord[1], "%.6g" % coord[2],
                        "%.6g" % coord[3], "%.6g" % coord[4], "%.6g" % coord[5],
                        "%.6g" % coord[6], ", ".join(roots) if roots else "-"))
        has = attach_points_has_section(self.model_path)
        lines = []
        if not has:
            lines.append(L("attach_no_section"))
        if self._atom_parse_error:
            lines.append(self._atom_parse_error)
        if self.atom_attachments is not None:
            lines.append(self.atom_attachments.status())
        self.attach_status.set(" | ".join(lines))

    def _on_attach_select(self, _e=None) -> None:
        sel = self.attach_tree.selection()
        if not sel:
            self._stop_ptb_preview()
            return
        iid = sel[0]
        keys = ("slot", "bone", "x", "y", "z", "rx", "ry", "rz", "scale")
        if iid == "sr":
            for k in keys:
                self.attach_vars[k].set("")
            record = self.attach_tree.item(iid, "values")
            self.attach_vars["slot"].set("root")
            for index, key in enumerate(("x", "y", "z", "rx", "ry", "rz", "scale"),
                                        start=2):
                self.attach_vars[key].set(str(record[index]))
            self._select_ptb_key(atom_attach.ROOT_SLOT_KEY)
            return
        try:
            slot = int(iid[1:])
        except ValueError:
            return
        rec = self._attach_records[slot]
        vals = {"slot": str(slot), "bone": str(int(rec[0])),
                "x": "%.6g" % rec[1], "y": "%.6g" % rec[2], "z": "%.6g" % rec[3],
                "rx": "%.6g" % rec[4], "ry": "%.6g" % rec[5], "rz": "%.6g" % rec[6],
                "scale": "%.6g" % rec[7]}
        for k in keys:
            self.attach_vars[k].set(vals[k])
        self._select_ptb_key(str(slot))

    # -- attach-point PTB preview -------------------------------------------
    def _ptb_candidates(self, key) -> list[str]:
        if key == atom_attach.ROOT_SLOT_KEY:
            names: list[str] = []
            if self.atom_attachments is not None:
                for entry in self.atom_attachments.root_entries():
                    for name in entry.ptb_names:
                        if name not in names:
                            names.append(name)
            over = self.slot_ptb.get(atom_attach.ROOT_SLOT_KEY)
            if over and over not in names:
                names.append(over)
            return names
        names = []
        try:
            slot = int(key)
        except (TypeError, ValueError):
            return names
        if self.atom_attachments is not None:
            names = list(self.atom_attachments.unique_ptb_names_for_slot(slot))
        over = self.slot_ptb.get(str(slot))
        if over and over not in names:
            names.append(over)
        return names

    def _select_ptb_key(self, key) -> None:
        self._ptb_selected_key = key
        candidates = self._ptb_candidates(key)
        self._ptb_combo.configure(values=candidates)
        if candidates:
            self.ptb_choice.set(candidates[0])
            self._start_ptb_preview()
        else:
            self.ptb_choice.set("")
            self._stop_ptb_preview()
            self.ptb_status.set("ptb=none %s" % L("ptb_slot_empty")
                                if key != atom_attach.ROOT_SLOT_KEY
                                else "ptb=none %s" % L("ptb_slot_empty"))

    def _on_ptb_choice(self, _e=None) -> None:
        self._start_ptb_preview()

    def _ensure_preview(self) -> bool:
        if self.model is None:
            return False
        if self.preview is not None:
            return True
        if not self.ptb_rows:
            try:
                self.ptb_rows = atom_attach.slot_rows(
                    self._attach_records, self.atom_attachments)
            except Exception:
                self.ptb_rows = []
        dirs = list(self.ptb_dirs)
        for candidate in (self.atom_path,
                          str(self.model_path) if self.model_path else None):
            if not candidate:
                continue
            folder = str(Path(candidate).parent)
            if folder not in dirs:
                dirs.append(folder)
        for folder in (_REPO_ROOT / "textures", _REPO_ROOT):
            if str(folder) not in dirs:
                dirs.append(str(folder))
        ptb_resolver = ptb_preview.PtbResolver(dirs=dirs, kfs_paths=self.ptb_kfs)
        tex_resolver = ptb_preview.TextureResolver(dirs=dirs, kfs_paths=self.ptb_kfs)
        try:
            self.preview = ptb_preview.PtbPreview(
                self.model, self.ptb_rows, atom=self.atom_attachments,
                ptb_resolver=ptb_resolver, texture_resolver=tex_resolver,
                mesh_dirs=dirs)
        except Exception as exc:
            self.preview = None
            self.ptb_status.set("ptb-error:%s:%s" % (type(exc).__name__, exc))
            return False
        return True

    def _start_ptb_preview(self) -> None:
        key = self._ptb_selected_key
        if key is None:
            sel = self.attach_tree.selection()
            if sel:
                key = (atom_attach.ROOT_SLOT_KEY if sel[0] == "sr" else sel[0][1:])
        if key is None:
            return
        name = self.ptb_choice.get()
        if not self._ptb_candidates(key) and not name:
            self._stop_ptb_preview()
            self.ptb_status.set("ptb=none %s" % L("ptb_slot_empty"))
            return
        if not self._ensure_preview():
            return
        if self.preview.set_slot(key, name):
            self._d3d9_release_ptb_renderer()
            self._ptb_render_failed = False
            self._ptb_render_error = ""
            self._ptb_last_time = time.monotonic()
            self._update_ptb_status()
            self._schedule_render()
        else:
            self._update_ptb_status()

    def _stop_ptb_preview(self) -> None:
        if self.preview is not None:
            self.preview.clear()
        self._ptb_selected_key = None
        if hasattr(self, "ptb_choice"):
            self.ptb_choice.set("")
        if hasattr(self, "ptb_status"):
            self.ptb_status.set(L("ptb_none"))
        self._schedule_render()

    def select_ptb_slot(self, key, name=None) -> None:
        """Select a slot programmatically (``--ptb-slot`` CLI / headless smoke)."""
        if key is None:
            return
        key_text = str(key).strip()
        key = (atom_attach.ROOT_SLOT_KEY
               if key_text.lower() == atom_attach.ROOT_SLOT_KEY else key_text)
        self._ptb_selected_key = key
        if not hasattr(self, "ptb_choice"):
            return
        candidates = self._ptb_candidates(key)
        if name and name not in candidates:
            candidates.append(name)
        self._ptb_combo.configure(values=candidates)
        if name:
            self.ptb_choice.set(name)
        elif candidates:
            self.ptb_choice.set(candidates[0])
        self._start_ptb_preview()

    def _update_ptb_status(self) -> None:
        if self.preview is None:
            self.ptb_status.set(L("ptb_none"))
            return
        lines = self.preview.status()
        if self._ptb_render_failed:
            lines.append("ptb-render=BLOCKED:%s" % self._ptb_render_error)
        if self.ptb_renderer is not None:
            lines.extend(self.ptb_renderer.status())
            cpu_ms = getattr(self.ptb_renderer, "last_cpu_ms", None)
            if cpu_ms is not None and self.preview.active:
                lines.append("ptb-cpu=%.3fms vertices=%d"
                             % (cpu_ms, int(getattr(self.ptb_renderer,
                                                     "last_vertices", 0) or 0)))
        self.ptb_status.set("\n".join(lines) if lines else L("ptb_none"))

    def _d3d9_release_ptb_renderer(self) -> None:
        if self.ptb_renderer is not None:
            try:
                self.ptb_renderer.release()
            except Exception:
                pass
            self.ptb_renderer = None

    def _ptb_particle_pass(self, _renderer, camera) -> int:
        if self.preview is None or not self.preview.active:
            return 0
        if self._ptb_render_failed:
            return 0
        if self.ptb_renderer is None:
            if self.scene is None:
                return 0
            try:
                self.ptb_renderer = PtbRenderer(self.scene, self.preview)
            except Exception as exc:
                # D3D9/shader failure is explicit and never retried (§13.3).
                self._ptb_render_failed = True
                self._ptb_render_error = "%s:%s" % (type(exc).__name__, exc)
                return 0
        try:
            return self.ptb_renderer.render(camera)
        except Exception as exc:
            self._ptb_render_failed = True
            self._ptb_render_error = "%s:%s" % (type(exc).__name__, exc)
            self._d3d9_release_ptb_renderer()
            return 0

    def _collect_attach_records(self) -> list:
        records = [list(r) for r in self._attach_records]
        sel = self.attach_tree.selection()
        slot = None
        if sel:
            try:
                slot = int(sel[0][1:])
            except ValueError:
                slot = None
        if slot is not None and 0 <= slot < len(records):
            bone_raw = float(self.attach_vars["bone"].get())
            if not math.isfinite(bone_raw):
                raise ValueError("bone_index must be a finite number")
            bone = int(bone_raw)
            if bone < 0:
                raise ValueError("negative bone_index would silently disable the slot")
            vals = [float(self.attach_vars[k].get()) for k in ("x", "y", "z", "rx", "ry", "rz", "scale")]
            if not all(math.isfinite(v) for v in vals):
                raise ValueError("attach fields must be finite numbers")
            records[slot] = [bone, *vals]
        return records

    def save_attach_points(self) -> dict:
        return self._do_attach_save(None)

    def save_attach_points_as(self) -> dict:
        if self.model_path is None:
            return {"ok": False}
        dest = filedialog.asksaveasfilename(title=L("attach_saveas"),
                                            defaultextension=".bma",
                                            filetypes=[(L("ft_bma"), "*.bma"), (L("ft_bms"), "*.bms")])
        if not dest:
            self.attach_status.set(L("attach_cancel"))
            return {"ok": False, "reason": "cancelled"}
        dest_path = Path(dest)
        try:
            records = self._collect_attach_records()
        except (ValueError, tk.TclError) as exc:
            self.attach_status.set(L("err_read", e=exc))
            return {"ok": False, "reason": "invalid-input", "detail": str(exc)}
        # Never silently overwrite / never edit the original in place here.
        if dest_path.resolve() == self.model_path.resolve():
            self.attach_status.set(L("attach_no_section"))
            return {"ok": False, "reason": "same-as-source"}
        # Explicit user-triggered + confirmation BEFORE creating any copy.
        ok = messagebox.askyesno(L("attach_save"), L("attach_hint"))
        if not ok:
            self.attach_status.set(L("attach_cancel"))
            return {"ok": False, "reason": "cancelled"}
        # Save As writes a COPY first, then edits the copy; never the original.
        shutil.copy2(self.model_path, dest_path)
        return self._write_attach(dest_path, records)

    def _do_attach_save(self, target) -> dict:
        if self.model_path is None:
            return {"ok": False}
        target = Path(target) if target is not None else self.model_path
        try:
            records = self._collect_attach_records()
        except (ValueError, tk.TclError) as exc:
            self.attach_status.set(L("err_read", e=exc))
            return {"ok": False, "reason": "invalid-input", "detail": str(exc)}
        # Explicit user-triggered + confirmation; never silent overwrite.
        ok = messagebox.askyesno(L("attach_save"), L("attach_hint"))
        if not ok:
            self.attach_status.set(L("attach_cancel"))
            return {"ok": False, "reason": "cancelled"}
        return self._write_attach(target, records)

    def _write_attach(self, target, records) -> dict:
        try:
            result = attach_points_write(target, records, backup=True)
        except Exception as exc:
            self.attach_status.set(L("err_read", e=exc))
            return {"ok": False, "reason": "write-error", "detail": str(exc)}
        if result.get("ok"):
            self.attach_status.set("%s; %s=%s" % (L("attach_saved"), L("attach_backup"),
                                                  result.get("backup")))
            self._populate_attach()
        else:
            self.attach_status.set(L("attach_no_section"))
        return result

    # -- materials -----------------------------------------------------------
    def _populate_materials(self) -> None:
        if self.model_path is None:
            return
        data = material_blocks_readonly(self.model_path)
        lines = [L("mat_readonly"), ""]
        lines.extend(evidence.table_lines())
        lines.append("")
        if not data.get("ok"):
            lines.append("read-only; reason=%s" % data.get("reason"))
        else:
            lines.append("version=%s mat_count=%s" % (data.get("version"), data.get("mat_count")))
            for b in data["blocks"]:
                lines.append("---- material[%d] ----" % b["index"])
                lines.append("shader=%s" % b["shader"])
                lines.append("native_family=%s shader_family=%s" % (b["native_family"], b["shader_family"]))
                lines.append("%s: %s" % (L("mat_alpharef"), b.get("alpharef")))
                lines.append("%s: %s" % (L("mat_blend"), b.get("blend")))
                lines.append("%s: %s" % (L("mat_flags"), b.get("flags")))
                lines.append("%s: %s" % (L("mat_opacity"), b.get("opacity")))
                lines.append("%s: %s" % (L("mat_writes_depth"), b.get("writes_depth")))
                lines.append("%s: len=%s" % (L("mat_57b"), b.get("params_len")))
                lines.append("57B hex: %s" % b.get("params_hex"))
                lines.append("shader_dwords: %s" % (b.get("shader_dwords"),))
                lines.append("%s:" % L("mat_family_params"))
                for k, v in (b.get("entries") or {}).items():
                    lines.append("  %s = %s" % (k, v))
        self.material_text.configure(state="normal")
        self.material_text.delete("1.0", "end")
        self.material_text.insert("1.0", "\n".join(lines))
        self.material_text.configure(state="disabled")
        self._load_material_editor()



    def _load_material_editor(self) -> None:
        self.mats = None
        if self.model_path is None or self.model is None or not self.model.is_bma:
            self._mat_block_combo.configure(values=[])
            return
        try:
            from bma_material_edit import load_bma
            self.mats = load_bma(str(self.model_path))
        except Exception as exc:
            self._set_status("material edit unavailable: %s" % exc)
            self._mat_block_combo.configure(values=[])
            return
        labels = ["#%d %s" % (i, b.shader) for i, b in enumerate(self.mats.blocks)]
        self._mat_block_combo.configure(values=labels)
        if labels:
            self._mat_block_combo.current(0)
            self._on_mat_block_select()
        else:
            self._mat_block_combo.set("")
            for w in self._mat_params_frame.winfo_children():
                w.destroy()
            self._mat_edit_widgets = {}

    def _on_mat_block_select(self, _event=None) -> None:
        if not self.mats or not self.mats.blocks:
            return
        idx = self._mat_block_combo.current()
        if idx < 0:
            return
        self._mat_edit_index = idx
        base = self.mats.blocks[idx]
        try:
            from bma_material_edit import _FAMILY_PARAMS
            families = sorted(_FAMILY_PARAMS)
        except Exception:
            families = [base.shader]
        self._mat_family_combo.configure(values=families)
        self._mat_family_combo.set(base.shader)
        if _event is not None:
            # Only a user pick moves the material highlight; loading the model
            # selects block 0 for editing, which must not dim every other block.
            self._sel_mats = {idx}
            if self.shading.get() == "material":
                self._schedule_render()
        try:
            from bma_material_edit import (get_alpha_ref, get_blend_mode,
                                           get_material_flags, get_opacity,
                                           get_opacity_curve,
                                           opacity_anim_enabled,
                                           texgen_anim_enabled)
            p = base.shader_params
            self._mat_header_vars["alpharef"].set(str(get_alpha_ref(p)))
            self._mat_header_vars["blend"].set(str(get_blend_mode(p)))
            self._mat_header_vars["flags"].set(str(get_material_flags(p)))
            self._mat_header_vars["opacity"].set(str(get_opacity(p)))
            self._mat_anim_flags["opacity_anim"].set(opacity_anim_enabled(p))
            self._mat_anim_flags["texgen_anim"].set(texgen_anim_enabled(p))
            self._mat_curve_var.set(",".join(
                "%.9g" % float(v) for v in get_opacity_curve(p)))
        except Exception:
            pass
        self._fill_mat_params(base)

    def _on_mat_family_select(self, _event=None) -> None:
        if not self.mats or not self.mats.blocks:
            return
        idx = self._mat_edit_index
        if not 0 <= idx < len(self.mats.blocks):
            return
        base = self.mats.blocks[idx]
        target = self._mat_family_combo.get()
        try:
            nb = base.with_shader(target, self.mats.version)
        except Exception as exc:
            self._set_status("family switch failed: %s" % exc)
            return
        self._fill_mat_params(nb)

    def _fill_mat_params(self, block) -> None:
        for w in self._mat_params_frame.winfo_children():
            w.destroy()
        self._mat_edit_widgets = {}
        try:
            from bma_material_edit import family_params
        except Exception:
            return
        params = family_params(block.shader) or []
        for row, (key, vt) in enumerate(params):
            if vt == 5:
                continue
            ttk.Label(self._mat_params_frame, text=key, width=13).grid(
                row=row, column=0, sticky="w")
            if vt == 6:
                var = tk.StringVar(value=str(block.get(key, "") or ""))
                ttk.Entry(self._mat_params_frame, textvariable=var, width=24).grid(
                    row=row, column=1, sticky="we")
                self._mat_edit_widgets[key] = ("text", [var], vt)
            elif vt == 2:
                var = tk.DoubleVar(value=block.get_float(key, 0.0))
                ttk.Entry(self._mat_params_frame, textvariable=var, width=10).grid(
                    row=row, column=1, sticky="w")
                self._mat_edit_widgets[key] = ("float", [var], vt)
            else:
                vals = block.get_floats4(key, (0.0, 0.0, 0.0, 1.0))
                vars_ = [tk.DoubleVar(value=float(v)) for v in vals]
                for c, var in enumerate(vars_):
                    ttk.Entry(self._mat_params_frame, textvariable=var, width=7).grid(
                        row=row, column=1 + c, sticky="w")
                self._mat_edit_widgets[key] = ("vec4", vars_, vt)

    def _collect_mat_block(self):
        base = self.mats.blocks[self._mat_edit_index]
        target = self._mat_family_combo.get()
        try:
            nb = (base.with_shader(target, self.mats.version)
                  if target != base.shader else base)
        except Exception:
            nb = base
        for key, (kind, vars_, _vt) in self._mat_edit_widgets.items():
            try:
                if kind == "text":
                    value = vars_[0].get()
                elif kind == "float":
                    value = float(vars_[0].get())
                else:
                    value = tuple(float(v.get()) for v in vars_)
            except (TypeError, ValueError):
                continue
            nb.set(key, value)
        return nb

    def _unresolved_role_textures(self, index: int) -> list[str]:
        """Bound texture roles of material *index* that the lookup cannot find.

        A missing name silently falls back to a solid colour, so changing such a
        ``texDiffuse`` produces a pixel-identical frame.  Report it instead of
        letting the edit look broken.
        """
        model = self.model
        if model is None or not 0 <= index < len(model.materials):
            return []
        try:
            bound = tuple(model.material_stage_map(index).role_stages)
        except Exception:
            bound = ()
        roles = model.texture_roles[index] if index < len(model.texture_roles) else {}
        out = []
        for role in bound:
            name = (roles.get(role) or "").strip()
            if not name:
                continue
            try:
                found = model.resolve_texture_source(name) is not None
            except Exception:
                found = False
            if not found:
                out.append("%s=%s" % (role, name))
        return out

    def _warn_missing_textures(self, index: int) -> str:
        """Warning text + status suffix for a material with unresolvable textures."""
        missing = self._unresolved_role_textures(index)
        if not missing:
            return ""
        names = ", ".join(missing)
        try:
            messagebox.showwarning(L("err_title"), L("mat_tex_missing", n=names))
        except Exception:
            pass
        return " | MISSING-TEX:%s;fallback=solid" % names

    def _apply_material(self) -> None:
        if not self.mats:
            return
        try:
            from bma_material_edit import (missing_texlumi, missing_texspec,
                                           _panel_family, set_alpha_ref,
                                           set_blend_mode, set_material_flags,
                                           set_opacity, set_opacity_curve)
            target = self._mat_family_combo.get()
            fam = _panel_family(target)
            spec = self._mat_edit_widgets.get("texSpecular")
            lumi = self._mat_edit_widgets.get("texLumiMap")
            spec = spec[1][0].get() if spec else ""
            lumi = lumi[1][0].get() if lumi else ""
            if (missing_texspec(self.mats.blocks, fam, self._mat_edit_index, spec)
                    or missing_texlumi(self.mats.blocks, fam, self._mat_edit_index, lumi)):
                messagebox.showerror(
                    L("err_title"),
                    "switching family needs texSpecular / texLumiMap")
                return
            nb = self._collect_mat_block()
            p = nb.shader_params
            p = set_alpha_ref(p, int(self._mat_header_vars["alpharef"].get()))
            p = set_blend_mode(p, int(self._mat_header_vars["blend"].get()))
            flags = int(self._mat_header_vars["flags"].get(), 0)
            if self._mat_anim_flags["opacity_anim"].get():
                flags |= 1 << 10
            else:
                flags &= ~(1 << 10)
            if self._mat_anim_flags["texgen_anim"].get():
                flags |= 1 << 5
            else:
                flags &= ~(1 << 5)
            p = set_material_flags(p, flags)
            p = set_opacity(p, int(self._mat_header_vars["opacity"].get()))
            p = set_opacity_curve(
                p, tuple(float(x) for x in self._mat_curve_var.get().split(",")))
            nb.shader_params = p
            if self._mat_scope_all.get():
                keys = ("cLuminosity", "cDiffuse", "cSpecular", "cEnv",
                        "fShadowTransp")
                edited = {k: nb.get(k) for k in keys
                          if k in self._mat_edit_widgets and nb.has_entry(k)}
                for i, b in enumerate(self.mats.blocks):
                    if i == self._mat_edit_index:
                        continue
                    for k, v in edited.items():
                        if b.has_entry(k):
                            b.set(k, v)
            self.mats.blocks[self._mat_edit_index] = nb
            import tempfile
            out = Path(tempfile.gettempdir()) / "viewer2_mat_preview.bma"
            self.mats.save(str(out), self.mats.blocks)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))
            return
        edited = self._mat_edit_index
        self.load_model(out)
        note = self._warn_missing_textures(edited)
        self._set_status("material applied (preview): %s%s" % (out, note))

    def _add_overlay_material(self) -> None:
        if not self.mats:
            return
        idx = self._mat_edit_index
        if not 0 <= idx < len(self.mats.blocks):
            return
        tex = filedialog.askopenfilename(
            title=L("mat_overlay"),
            filetypes=[("DDS", "*.dds"), ("All files", "*.*")])
        if not tex:
            return
        src = Path(getattr(self, "_overlay_source", None) or self.model_path)
        try:
            from bma_overlay_edit import build_overlay
            data = src.read_bytes()
            result, manifest = build_overlay(
                data, [(idx, Path(tex).name)], offset=0.01)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))
            return
        import tempfile
        out = Path(tempfile.gettempdir()) / "viewer2_overlay_preview.bma"
        try:
            out.write_bytes(result)
        except OSError as exc:
            messagebox.showerror(L("err_title"), str(exc))
            return
        self._overlay_source = src
        self.load_model(out)
        note = self._warn_missing_textures(len(self.mats.blocks) - 1) if self.mats else ""
        counts = manifest["counts"]
        self._set_status(
            "overlay: materials %d->%d, groups %d->%d, vertices %d->%d, "
            "indices %d->%d (game_validation=not_run)"
            % (counts["materials"][0], counts["materials"][1],
               counts["groups"][0], counts["groups"][1],
               counts["vertices"][0], counts["vertices"][1],
               counts["indices"][0], counts["indices"][1]) + note)

    def _save_material_as(self) -> None:
        if not self.mats:
            return
        out = filedialog.asksaveasfilename(
            title=L("mat_saveas"), defaultextension=".bma",
            filetypes=[(L("ft_bma"), "*.bma"), (L("ft_all"), "*.*")])
        if not out:
            return
        try:
            self.mats.save(out, self.mats.blocks)
            self._set_status("material saved: %s" % out)
        except Exception as exc:
            messagebox.showerror(L("err_title"), str(exc))

    # -- i18n ----------------------------------------------------------------
    def _on_language_menu(self, _e=None) -> None:
        names = {LANGUAGE_NAMES[c]: c for c in LANGUAGES}
        code = names.get(self._lang_menu.get(), "en")
        lang.set(code)

    def _on_language_change(self, code: str) -> None:
        # Re-localize without crashing; D3D9 child + scene are preserved.
        self.root.title(L("title"))
        apply_font(self.root, code)
        try:
            self._lang_menu.set(LANGUAGE_NAMES.get(code, code))
        except Exception:
            pass
        # Re-populate tab headings/labels safely; never tear down the D3D9 child.
        self._relocalize_tabs()
        self._relocalize_menus()
        self._schedule_render()

    def _relocalize_menus(self) -> None:
        """Rebuild combobox labels in the new language, keep the selection.

        Values are localized strings, so they must be regenerated with the new
        language; selection is restored by index so no label is ever compared.
        """
        for menu, keys, key in (
                (self._bg_menu, BG_KEYS, self.background_key.get()),
                (self._tex_menu, TEX_KEYS,
                 "tex_game" if self.texture_resolver is not None
                 else "tex_local"),
                (self._shading_menu, SHADING_KEYS,
                 SHADING_KEY_BY_VALUE.get(self._shading_value(), "mode_texture")),
                (self._view_menu, VIEW_KEYS,
                 VIEW_KEY_BY_VALUE.get(self._view_value(), "view_iso")),
        ):
            try:
                menu.configure(values=[L(k) for k in keys])
                menu.current(keys.index(key) if key in keys else 0)
            except Exception:
                pass

    def _relocalize_tabs(self) -> None:
        for widget, key in ((self.bone_tab, "tab_bones"),
                            (self.group_tab, "tab_groups"),
                            (self.material_tab, "tab_materials"),
                            (self.attach_tab, "tab_attach")):
            try:
                widget.configure(text=L(key))
            except Exception:
                pass
        try:
            self.bone_tree.heading("idx", text=L("col_idx"))
            self.bone_tree.heading("name", text=L("col_name"))
            self.bone_tree.heading("parent", text=L("col_parent"))
            self.bone_tree.heading("inf", text=L("col_inf"))
        except Exception:
            pass
        self._populate_materials()
        self._update_frame_slider()

    # -- status --------------------------------------------------------------
    def _set_status_loaded(self) -> None:
        if self.model is None:
            self._set_status(L("status_no_model"))
            return
        m = self.model
        backend = self.scene.backend if self.scene else L("backend_unknown")
        # Unresolvable textures render as a solid colour; say so on load instead
        # of letting the model look untextured with no explanation.
        resources = getattr(self.renderer, "resources", None)
        tex_status = list(getattr(resources, "texture_status", ()) or ())
        missing = [line for line in tex_status if "missing:" in line]
        suffix = ""
        if missing:
            names = sorted({line.split("missing:", 1)[1].split(";", 1)[0]
                            for line in missing})
            suffix = " | MISSING-TEX:%d:%s" % (len(missing), ",".join(names[:6]))
        self._set_status("%s | %s | %s | %s%s" % (
            L("status_loaded", name=self.model_path.name if self.model_path else "",
              bones=m.nbone, verts=m.nvert, tris=m.ntris, groups=m.ngroups),
            L("status_backend", b=backend),
            "normal=file-decoded light=editor-logicunits-default approx/unknown-labelled",
            evidence.summary(), suffix))

    def _set_status(self, text: str) -> None:
        self.status.set(text)

    # -- shutdown ------------------------------------------------------------
    def shutdown(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._render_after_id is not None:
            try:
                self.root.after_cancel(self._render_after_id)
            except Exception:
                pass
            self._render_after_id = None
        self._teardown_renderer()
        if self.scene is not None:
            try:
                self.scene.release()
            except Exception:
                pass
            self.scene = None

