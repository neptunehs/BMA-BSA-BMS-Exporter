#!/usr/bin/env python3
"""BSA locomotion-root normalize / contract check GUI.

One entry point: an ``.atom`` file.  Role semantics come from the atom's own
keys (never from filenames), so a mis-wired role -- e.g. ``lturn`` pointing at
a yaw-less ``move`` -- shows up as a failed gate instead of an invisible pop.

**P1 is read-only.**  The ``Fix`` radio is present but disabled: the upstream
normalizer has no dry-run on its write path -- its family channel rewrites
in place unconditionally, which has already destroyed version-controlled
originals once -- so the fix path ships in P2 together with a mandatory
backup pass.  The family channel (``normalize_family``) is likewise disabled here.

Everything slow runs on a worker thread; the GUI refreshes via ``root.after``.

Directory layout follows the house convention for gui toolsets: top level =
this entry script + ``requirements.txt`` + ``lib/``.  ``lib/`` is
flat -- no ``__init__.py``, no nesting -- and is put on ``sys.path`` so every
existing ``import i18n`` / ``import bsa_io`` line is untouched.

Runtime dependencies: Python 3.10 + NumPy.
"""

from __future__ import annotations

import json
import math
import os
import re
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk


def _animations_block(txt):
    """Text inside ``animations { ... }`` by a BRACE COUNTER, not a lazy regex.

    The @-event blocks live inside ``animations`` and close with an indented
    ``  }``; a non-greedy ``\\{(.*?)^\\s*\\}`` stops at the first of those and
    silently hides every role declared after it (measured: 1 of 497 official
    animations blocks, army_ork_scout.atom's death=).
    """
    m = re.search(r"(?m)^[ \t]*animations[ \t]*\{", txt)
    if not m:
        return None
    i = m.end()
    depth = 1
    n = len(txt)
    while i < n and depth:
        ch = txt[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return txt[m.end():i - 1] if depth == 0 else None

# ---- lib/ bootstrap (gui toolset layout convention) ------------------
# Self-contained by construction: every support module ships inside lib/
# next to this file.  A missing lib/ is a broken release, so it fails loudly
# instead of silently importing a same-named module from somewhere else.
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")
if os.path.isdir(_LIB_DIR):
    sys.path.insert(0, _LIB_DIR)
else:
    raise SystemExit(
        "lib/ must sit next to gui_bsa_normalize.py "
        "(self-contained release layout)")

from i18n import (  # noqa: E402
    L, LANGUAGE_NAMES, LANGUAGES, apply_font, lang,
)

import gui_normalize_worker as W  # noqa: E402

GUI_DIR = os.path.dirname(os.path.abspath(__file__))

MONO = ("Consolas", 9)
_OK_FG = "#1a7f37"
_FAIL_FG = "#b42318"
_WARN_FG = "#8a6d00"


# 2026-12-14 user ruling: "generate fr" writes the tool's generated clips and
# source clips of the move family (their timing is coupled to movement and
# turning); source clips of every other role keep their authored fr, because
# the tool has no trustworthy duration source for them (the BSA has no fps,
# the atom's fr may be another model's, and the original game corpus is not a
# runtime input -- other games and hand-built BSAs must work too).
LOCOMOTION_ROLES = frozenset(
    set(W.LN.FAMILY) | set(W.LN.INPLACE) | set(W.LN.FLIGHT)
    | {"run", "move_uni"}
)


def fr_plan_for_role(role, fc, is_generated, ref=None):
    """(base, scaled, kind) for the "generate fr" button, or None to skip.

    The policy lives here so the button and its tests cannot drift
    (2026-12-14 scope ruling: generated clips + the move family only).
    ``ref`` is ``(fc_src, fr_src)`` for a generated clip copied from another
    role (today: rush <- attack); its duration must match the source.
    """
    if not is_generated and role not in LOCOMOTION_ROLES:
        return None
    if role == "rush" and is_generated and not ref:
        return None
    try:
        base, scaled = W.LN.generate_fr(
            fc, role, generated=bool(is_generated), ref=ref)
    except ValueError:
        return None
    return base, scaled, ("gen/base" if is_generated else "src/clip")


def _quat_angle(a, b):
    """Angle in degrees between two quaternions (double cover handled)."""
    d = abs(sum(x * y for x, y in zip(a, b)))
    return math.degrees(2.0 * math.acos(max(-1.0, min(1.0, d))))


def _body_pose_diff(a, b, skip=4):
    """Max per-bone angle between two clips on bones >= skip (root excluded)."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    mx = 0.0
    for i in range(n):
        A, B = a[i], b[i]
        for bi in range(skip, min(len(A), len(B))):
            mx = max(mx, _quat_angle(A[bi][1], B[bi][1]))
    return mx


def rush_is_attack_copy(rush_frames, attack_frames):
    """True when a rush is the tool's copy of the unit's attack clip.

    The generated rush copies attack frame-for-frame and only re-pins the
    root chain (bones 1-3), so the BODY (>=4) is identical and the frame
    count is unchanged.  An authored rush has its own body/fc.
    """
    if len(rush_frames) != len(attack_frames):
        return False
    return _body_pose_diff(rush_frames, attack_frames) <= 1.0


def _refusal_text(row) -> str:
    """The text a refused row shows.

    ``row["reason"]`` is the wire text (English, byte-stable -- the CLI, the
    logs and read it).  A ``reason_i18n`` entry is what the GUI
    renders instead, so a Chinese or Russian window no longer shows a bare
    English sentence.  A ``params`` value of the form ``@<i18n key>`` is
    resolved here, which keeps the worker free of UI wording.
    """
    rk = (row or {}).get("reason_i18n") or {}
    key = rk.get("key")
    if not key:
        return (row or {}).get("reason", "")
    params = {}
    for k, v in (rk.get("params") or {}).items():
        params[k] = L(v[1:]) if isinstance(v, str) and v.startswith("@") else v
    return L(key, **params)

# ---- the GUI's own preferences (outside the pipeline) ----------------
# The only thing this tool ever writes outside the corpus: a small JSON in the
# user's profile holding the "do not remind me again" flags of one-off dialogs
# .  Nothing is written while the tick is off, and an unreadable
# file degrades to "no preferences" instead of killing a check.
PREF_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "bsa-normalize", "gui_prefs.json")


def load_prefs() -> dict:
    """The GUI's preference dict; {} when absent, unreadable or not a dict."""
    try:
        with open(PREF_PATH, encoding="utf-8") as fh:
            got = json.load(fh)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(prefs: dict) -> None:
    """Best-effort write of that dict; never raises (a mute must not crash)."""
    try:
        os.makedirs(os.path.dirname(PREF_PATH), exist_ok=True)
        with open(PREF_PATH, "w", encoding="utf-8") as fh:
            json.dump(prefs, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass


class UniRenameHint(tk.Toplevel):
    """One-off, dismissible reminder: a `move` that is really a `move_uni`.

    Hand-built rather than a messagebox because the user asked for a "do not
    remind me again" tick and messagebox cannot host a checkbox.
    Nothing here touches a file: the caller reads `choice` back and decides.
    """

    def __init__(self, master, items):
        super().__init__(master)
        self.choice = None                     # "ok" | "never"
        self.dont_remind = tk.BooleanVar(value=False)
        self.title(L("uni_hint_title"))
        self.resizable(False, False)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=L("uni_hint_body"), wraplength=640,
                  justify="left").pack(anchor="w")
        for it in items:
            mv = os.path.basename(it.get("move") or "?")
            ttk.Label(body,
                      text=(L("uni_hint_row", move=mv, to=it["suggested"])
                            if it.get("suggested")
                            else L("uni_hint_row_generic", move=mv)),
                      foreground=_WARN_FG, wraplength=640,
                      justify="left").pack(anchor="w", pady=(6, 0))
        ttk.Label(body, text=L("uni_hint_how"), wraplength=640,
                  justify="left").pack(anchor="w", pady=(10, 0))
        ttk.Checkbutton(body, text=L("uni_hint_dont"),
                        variable=self.dont_remind).pack(anchor="w", pady=(10, 0))
        ttk.Button(body, text=L("uni_hint_ok"),
                   command=self._ok).pack(anchor="e", pady=(10, 0))
        # Closing the window = plain "ok": only the tick silences it.
        self.protocol("WM_DELETE_WINDOW", self._ok)
        self.update_idletasks()
        try:                       # keep it over the app, not off-screen
            x = master.winfo_rootx() + (master.winfo_width()
                                        - self.winfo_width()) // 2
            y = master.winfo_rooty() + (master.winfo_height()
                                        - self.winfo_height()) // 3
            self.geometry("+%d+%d" % (max(0, x), max(0, y)))
        except tk.TclError:
            pass

    def _ok(self):
        self.choice = "never" if self.dont_remind.get() else "ok"
        self.destroy()


class BsaNormalizeApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("1120x900")
        apply_font(root)

        self.atom_path = tk.StringVar()
        self.model_path = tk.StringVar()
        self.model_override = tk.StringVar()
        # uni channel inputs (user ruling 2026-10-15): the map-side
        # atom and a move_uni are ALTERNATIVES -- either one, or neither
        # (neither = the same-directory lookup, a default and not a contract).
        # Filling one clears the other, whatever filled it, because the user's
        # complaint was exactly "不能全部都选上 乱套".
        self.army_atom_path = tk.StringVar()
        self.uni_path = tk.StringVar()
        self.army_atom_path.trace_add(
            "write", lambda *_a: self._exclusive("army"))
        self.uni_path.trace_add("write", lambda *_a: self._exclusive("uni"))
        self.roles_text = tk.StringVar()
        self.stride_text = tk.StringVar()
        self.stride_warn = tk.StringVar()
        self.mode = tk.StringVar(value="check")
        self.want_anchor = tk.BooleanVar(value=True)
        self.want_reverse = tk.BooleanVar(value=False)
        self.drop_hold = tk.StringVar(value="0")
        # Fix channel: the two jobs of this tool.  Rewriting BSAs IS the point;
        # the .atom text is never a write target.
        self.want_fix_family = tk.BooleanVar(value=True)
        self.want_fill_missing = tk.BooleanVar(value=False)
        self.want_fix_events = tk.BooleanVar(value=False)
        self.want_gen_events = tk.BooleanVar(value=False)
        # 2026-12-15: event writes go through atom_cli; keep <atom>.bak optional
        self.want_atom_bak = tk.BooleanVar(value=False)
        self.want_sync_army_uni = tk.BooleanVar(value=False)
        # the opt-in case: an EXISTING start/stop is trusted
        # and only z-pinned.  Tick this to re-synthesise it from the move's
        # gait instead (an idle copy arrives as "idle body + z translation").
        self.want_rebuild_seams = tk.BooleanVar(value=False)
        # (2026-10-18): the engine hard-cuts clips
        # (no crossfade), so a clip whose entry/exit pose differs from the
        # idle base pose jumps.  Tick this to pad the idle-anchored clips
        # (rare/attack/cast/damage/...) with a base<->clip ramp.  It rewrites
        # those clips IN PLACE (user ruling 2026-10-18) behind a
        # .lnm backup, so the atom's role= needs no edit; the atom's own
        # absolute frames (@, attachments frame=, /r:) are still NOT touched.
        self.want_conform = tk.BooleanVar(value=False)
        # 2026-12-09: the move/uni LOOP seam (separate from the
        # idle-anchored conform beside it; includes source clips).
        self.want_loop_close = tk.BooleanVar(value=False)
        # master switch for the Fix options (user: 'I always
        # tick them all'); toggling it sets every writer var.
        self.want_all = tk.BooleanVar(value=False)
        # (user's 2026-10-19 correction: there is no
        # left/right split to put it in).  The rig repair is its own writer
        # pass with its own labelled group below the Fix options: default OFF,
        # selectable only when the last Check set `needs_rig_repair`, and it
        # never shares a plan with the family pass (that pass measures the lane
        # in the current bone numbering, and the repair shifts every index by
        # three).
        self.want_rig_repair = tk.BooleanVar(value=False)
        # DANGEROUS opt-in (2026-12-15): idle->move.  Lives in the generic
        # "Other options" group (beside rig repair), NOT the Fix group, and
        # never included in select-all.
        self.want_allow_idle_move = tk.BooleanVar(value=False)
        # opt-out for the rush fix: keep an existing rush untouched instead of
        # prepending a stop clip.  Only armed when the atom declares rush.
        self.want_rush_no_stop = tk.BooleanVar(value=False)
        # flight family generation (Fix only; armed only when flight= exists)
        self.want_gen_flight = tk.BooleanVar(value=False)
        # separate opt-in: shift the flight loop's y to the transitions' height
        self.want_align_flight_y = tk.BooleanVar(value=False)
        # author the v2.2 anim boxes for NEW clips (default OFF: leave the box
        # part untouched -- an existing clip still keeps its own box)
        self.want_gen_boxes = tk.BooleanVar(value=False)
        self._flight_ok = False
        self._rig_ok = False
        self._rush_ok = False
        self._rig_facts: dict = {}
        self._plan = None
        self._write_busy = False
        self._write_rep = None

        self._busy = False
        self._result: W.CheckResult | None = None
        # Worker -> UI hand-off.  Tkinter's after()/insert() may only be called
        # from the main thread, so the worker thread only ever puts() here and
        # _pump() (scheduled from the main thread) drains it.
        self._q: queue.Queue = queue.Queue()
        self._pump_scheduled = False

        # every widget whose text is translatable, refreshed on language change
        self._label_refs: list[tuple[tk.Widget, str]] = []
        self._tree_headings: list[tuple[ttk.Treeview, list[tuple[str, str, int, int]]]] = []

        self._status_key = "status_ready"
        self._status_args: dict = {}

        self._build_ui()
        lang.on_change(lambda _code: self._apply_language())
        self._apply_language()

    # ── UI ────────────────────────────────────────────────────────────

    def _labelled(self, widget, key):
        widget.configure(text=L(key))
        self._label_refs.append((widget, key))
        return widget

    def _opt_check(self, parent, var, key, note_key=None, command=None,
                   wraplength=840):
        """A writer option: the CHOICE on the first line, the REASON under it.

        User request 2026-10-19 ("一行选择 一行解释").  It is also a real
        readability fix: a ttk.Checkbutton does not wrap, so the old one-line
        labels requested more width than the window has and were clipped --
        measured in a 1120px window, `wr_opt_conform_anchor` asked for 2709px
        (most of it invisible), `wr_opt_sync_army_uni` for 1135px.

        The checkbox text still STARTS WITH the short name the write-plan
        refusal rows use, which is what makes those rows findable on screen
        (asserted by the acceptance suite).
        """
        frame = ttk.Frame(parent)
        chk = self._labelled(ttk.Checkbutton(frame, text="", variable=var,
                                            command=command), key)
        chk.pack(side="top", anchor="w")
        if note_key:
            note = self._labelled(
                ttk.Label(frame, foreground="gray", wraplength=wraplength,
                          justify="left"), note_key)
            note.pack(side="top", anchor="w", padx=(18, 0))
        frame.pack(side="top", anchor="w", fill="x")
        return chk

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=8)
        outer.pack(fill="both", expand=True)

        # ---- inputs, inside a capped scrollable region ----------------
        # The input block alone outgrew a 900px window once every option group
        # (P2, Fix, rig repair) lived in it: each added option pushed the write
        # plan and the log off the bottom of the window (measured after the rig
        # group was added, 2026-10-19).  A canvas with a height cap keeps the
        # inputs reachable by scrolling and guarantees the results below always
        # have room, in any language and at any window size.
        #
        # The first version of this was invisible, and the user said so:
        # "你这选项可滚动也太不明显了".  Three things make it plain now: a bold
        # header naming the region, a CLASSIC scrollbar (ttk's flat one on
        # Windows is a hairline with no visible arrows), and a live line in the
        # header that appears only while something really is out of sight and
        # points the right way ("more below" / "more above").
        in_top = ttk.Frame(outer)
        in_top.pack(fill="x", pady=(0, 4))
        self._in_head = ttk.Frame(in_top)
        self._in_head.pack(fill="x")
        self.lbl_input_group = self._labelled(
            ttk.Label(self._in_head, font=("", 9, "bold")), "lbl_input_group")
        self.lbl_input_group.pack(side="left")
        # Not via _labelled: the text is direction-dependent, so it is written
        # by _render_scroll_hint() and re-written on a language switch.
        self.lbl_scroll = ttk.Label(self._in_head, foreground="#0a58ca")
        in_body = ttk.Frame(in_top)
        in_body.pack(fill="x")
        self._in_canvas = tk.Canvas(in_body, height=340, highlightthickness=1,
                                    highlightbackground="#a8a8a8", bd=0)
        self._in_vsb = tk.Scrollbar(in_body, orient="vertical", width=16,
                                    command=self._in_canvas.yview)
        self._in_canvas.configure(yscrollcommand=self._on_input_yview)
        self._in_canvas.pack(side="left", fill="x", expand=True)
        self._in_vsb.pack(side="right", fill="y")
        holder = ttk.Frame(self._in_canvas)
        self._in_win = self._in_canvas.create_window((0, 0), window=holder,
                                                     anchor="nw")
        self._in_holder = holder
        holder.bind("<Configure>", lambda _e: self._sync_input_area())
        self._in_canvas.bind(
            "<Configure>",
            lambda e: self._in_canvas.itemconfigure(self._in_win, width=e.width))
        # The wheel scrolls the INPUTS only while the pointer is over them, so
        # the plan tree and the log keep their own wheel behaviour.
        self._in_canvas.bind(
            "<Enter>",
            lambda _e: self._in_canvas.bind_all(
                "<MouseWheel>",
                lambda ev: self._in_canvas.yview_scroll(
                    int(-ev.delta / 120), "units")))
        self._in_canvas.bind(
            "<Leave>", lambda _e: self._in_canvas.unbind_all("<MouseWheel>"))
        self.root.bind("<Configure>", lambda _e: self._sync_input_area())

        # ---- language row -------------------------------------------
        lang_row = ttk.Frame(holder)
        lang_row.pack(fill="x", pady=(0, 4))
        self.lang_label = self._labelled(ttk.Label(lang_row), "lang_label")
        self.lang_label.pack(side="left", padx=(0, 4))
        self.lang_combo = ttk.Combobox(lang_row, state="readonly", width=12)
        self.lang_combo["values"] = [LANGUAGE_NAMES[c] for c in LANGUAGES]
        self.lang_combo.current(LANGUAGES.index(lang.current))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_lang_selected)

        # ---- input block --------------------------------------------
        inp = ttk.LabelFrame(holder, padding=6)
        inp.pack(fill="x", pady=(0, 4))
        inp.columnconfigure(1, weight=1)

        row = 0
        self.lbl_atom = self._labelled(ttk.Label(inp), "lbl_atom")
        self.lbl_atom.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Entry(inp, textvariable=self.atom_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_browse = self._labelled(
            ttk.Button(inp, command=self._pick_atom), "btn_browse")
        self.btn_browse.grid(row=row, column=2, padx=2)

        # Atom / bma / bsa must be co-located: model= and every role .bsa are
        # resolved against the atom's own folder, and a NEW v2.2 clip needs the
        # bma to compute its anim boxes (no bma -> the run refuses).  Placed
        # directly under the atom picker, which is where the precondition is
        # decided, rather than in a hint block further down.
        row += 1
        self.hint_same_folder = self._labelled(
            ttk.Label(inp, foreground="#b35c00", wraplength=900,
                      justify="left"),
            "hint_same_folder")
        self.hint_same_folder.grid(row=row, column=0, columnspan=3,
                                   sticky="we", padx=2, pady=(0, 4))

        row += 1
        self.lbl_army_atom = self._labelled(ttk.Label(inp), "lbl_army_atom")
        self.lbl_army_atom.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Entry(inp, textvariable=self.army_atom_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_pick_army = self._labelled(
            ttk.Button(inp, command=self._pick_army_atom), "btn_browse")
        self.btn_pick_army.grid(row=row, column=2, padx=2)

        row += 1
        self.lbl_uni = self._labelled(ttk.Label(inp), "lbl_uni")
        self.lbl_uni.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Entry(inp, textvariable=self.uni_path).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_pick_uni = self._labelled(
            ttk.Button(inp, command=self._pick_uni), "btn_browse")
        self.btn_pick_uni.grid(row=row, column=2, padx=2)

        row += 1
        self.hint_uni = self._labelled(
            ttk.Label(inp, foreground="gray", wraplength=900, justify="left"),
            "hint_uni_inputs")
        self.hint_uni.grid(row=row, column=0, columnspan=3, sticky="we",
                           padx=2)

        row += 1
        self.lbl_model = self._labelled(ttk.Label(inp), "lbl_model")
        self.lbl_model.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Label(inp, textvariable=self.model_path, foreground="#555").grid(
            row=row, column=1, sticky="we", padx=2)

        row += 1
        self.lbl_roles = self._labelled(ttk.Label(inp), "lbl_roles")
        self.lbl_roles.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Label(inp, textvariable=self.roles_text, foreground="#555",
                  wraplength=760, justify="left").grid(
            row=row, column=1, columnspan=2, sticky="we", padx=2)

        row += 1
        self.lbl_model_ovr = self._labelled(
            ttk.Label(inp), "lbl_model_override")
        self.lbl_model_ovr.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        ttk.Entry(inp, textvariable=self.model_override).grid(
            row=row, column=1, sticky="we", padx=2)
        self.btn_pick_model = self._labelled(
            ttk.Button(inp, command=self._pick_model), "btn_pick_model")
        self.btn_pick_model.grid(row=row, column=2, padx=2)
        # 2026-10-19: the hint about WHEN to fill this entry now sits directly
        # under it.  It used to be the last line of the whole input block, which
        # made the user ask "填哪?" (fill where?).  The label alone ("模型 BMA
        # (可选, 仅 death/respawn 门控用)") does not say when it is needed.
        row += 1
        self.hint_model_ovr = self._labelled(
            ttk.Label(inp, foreground="gray", wraplength=900, justify="left"),
            "hint_model_override")
        self.hint_model_ovr.grid(row=row, column=0, columnspan=3, sticky="we",
                                 padx=2)

        row += 1
        self.lbl_stride = self._labelled(ttk.Label(inp), "lbl_spawnscale")
        self.lbl_stride.grid(row=row, column=0, sticky="nw", padx=2, pady=2)
        stride_box = ttk.Frame(inp)
        stride_box.grid(row=row, column=1, columnspan=2, sticky="we", padx=2)
        ttk.Label(stride_box, textvariable=self.stride_text,
                  foreground="#333").pack(anchor="w")
        self.stride_warn_label = ttk.Label(
            stride_box, textvariable=self.stride_warn, foreground=_WARN_FG,
            wraplength=820, justify="left")
        self.stride_warn_label.pack(anchor="w")

        row += 1
        self.lbl_mode = self._labelled(ttk.Label(inp), "lbl_mode")
        self.lbl_mode.grid(row=row, column=0, sticky="w", padx=2, pady=2)
        mode_box = ttk.Frame(inp)
        mode_box.grid(row=row, column=1, columnspan=2, sticky="w", padx=2)
        self.rb_check = self._labelled(
            ttk.Radiobutton(mode_box, text="", variable=self.mode,
                            value="check", command=self._sync_mode),
            "mode_check")
        self.rb_check.pack(side="left", padx=(0, 8))
        self.rb_fix = self._labelled(
            ttk.Radiobutton(mode_box, text="", variable=self.mode,
                            value="fix", command=self._sync_mode), "mode_fix")
        self.rb_fix.pack(side="left")

        # ---- P2 channel: its own labelled stack --------------------------
        # It used to be crammed into mode_box together with the suffix and
        # drop-hold entries, which asked for 1288px in Russian.  mode_box now
        # carries only the two radios; the P2 switches get the same vertical
        # stack the Fix switches use, so neither language can push the layout
        # wider than the window.
        row += 1
        self.p2_box = ttk.LabelFrame(inp, text=L("wr_hdr_p2"), padding=4)
        self.p2_box.grid(row=row, column=0, columnspan=3, sticky="we",
                         padx=2, pady=(2, 0))
        self.chk_anchor = self._labelled(
            ttk.Checkbutton(self.p2_box, text="", variable=self.want_anchor),
            "wr_opt_anchor")
        self.chk_anchor.pack(side="top", anchor="w")
        self.chk_reverse = self._labelled(
            ttk.Checkbutton(self.p2_box, text="",
                            variable=self.want_reverse),
            "wr_opt_reverse")
        self.chk_reverse.pack(side="top", anchor="w")
        # Say WHERE the reversal lands.  The suffix box that used to sit here
        # is gone (Q): the target is the path the atom's respawn=
        # declares, which no suffix value could ever reach.
        self.lbl_rev_out = self._labelled(
            ttk.Label(self.p2_box, foreground="gray", wraplength=920,
                      justify="left"), "wr_note_reverse")
        self.lbl_rev_out.pack(side="top", anchor="w")
        tail = ttk.Frame(self.p2_box)
        tail.pack(side="top", anchor="w")
        self.lbl_drop_hold = self._labelled(ttk.Label(tail),
                                            "wr_opt_drop_hold")
        self.lbl_drop_hold.pack(side="left", padx=(12, 2))
        ttk.Entry(tail, textvariable=self.drop_hold, width=5).pack(
            side="left")

        # ---- Fix-channel hint: its OWN full-width row, wrapped ----------
        # It used to sit inside mode_box with no wraplength, so the Russian
        # text (~230 chars) made the whole window request ~3200px wide and
        # squeezed the button row out of sight.  A wrapped full-width row
        # caps the width and reads better in every language.
        row += 1
        self.hint_fix = ttk.Label(inp, foreground="gray", wraplength=940,
                                  justify="left")
        self.hint_fix.grid(row=row, column=0, columnspan=3, sticky="we",
                           padx=2)

        # ---- Fix-channel options: its own row, no overlap ----------------
        # It used to be gridded at row+1 while hint_atom also landed on
        # row+1, so the two overlapped in one cell and the row took its
        # height from whichever text was taller.
        row += 1
        # LabelFrame + vertical stack: three labels this long cannot share one
        # row.  Measured -- the Russian strings alone ask for 1499px, so the
        # third switch fell outside a 1120px window and was unclickable.
        # Stacking is width-immune in any language and reads as one group.
        self.fix_box = ttk.LabelFrame(inp, text=L("wr_hdr_fix"), padding=4)
        self.fix_box.grid(row=row, column=0, columnspan=3, sticky="we",
                          padx=2, pady=(2, 0))
        self.chk_all = self._labelled(
            ttk.Checkbutton(self.fix_box, text="", variable=self.want_all,
                            command=self._toggle_all), "wr_opt_all")
        self.chk_all.pack(side="top", anchor="w")
        self.chk_fix_family = self._labelled(
            ttk.Checkbutton(self.fix_box, text="",
                            variable=self.want_fix_family,
                            command=self._sync_all_var),
            "wr_opt_fix_family")
        self.chk_fix_family.pack(side="top", anchor="w")
        self.chk_fill_missing = self._labelled(
            ttk.Checkbutton(self.fix_box, text="",
                            variable=self.want_fill_missing,
                            command=self._sync_all_var),
            "wr_opt_fill_missing")
        self.chk_fill_missing.pack(side="top", anchor="w")
        self.chk_fix_events = self._labelled(
            ttk.Checkbutton(self.fix_box, text="",
                            variable=self.want_fix_events,
                            command=self._sync_all_var),
            "wr_opt_fix_events")
        self.chk_fix_events.pack(side="top", anchor="w")
        # 2026-10-15: a SEPARATE opt-in for creating the @-blocks an atom is
        # missing entirely.  Kept off `wr_opt_fix_events` on purpose: that one
        # only recomputes values that already exist, this one adds text.
        self.chk_gen_events = self._labelled(
            ttk.Checkbutton(self.fix_box, text="",
                            variable=self.want_gen_events,
                            command=self._sync_all_var),
            "wr_opt_gen_events")
        self.chk_gen_events.pack(side="top", anchor="w")
        # 2026-10-19: the three long writer options are two lines each (choice /
        # reason).  They were single lines long enough to be CLIPPED -- measured
        # in a 1120px window: sync_army_uni asked for 1135px, conform 2709px.
        self.chk_sync_army_uni = self._opt_check(
            self.fix_box, self.want_sync_army_uni,
            "wr_opt_sync_army_uni", "wr_opt_sync_army_uni_note",
            command=self._sync_all_var)
        self.chk_rebuild_seams = self._opt_check(
            self.fix_box, self.want_rebuild_seams,
            "wr_opt_rebuild_seams", "wr_opt_rebuild_seams_note",
            command=self._sync_all_var)
        self.chk_conform = self._opt_check(
            self.fix_box, self.want_conform,
            "wr_opt_conform_anchor", "wr_opt_conform_anchor_note",
            command=self._sync_all_var)
        self.chk_loop_close = self._opt_check(
            self.fix_box, self.want_loop_close,
            "wr_opt_loop_close", "wr_opt_loop_close_note",
            command=self._sync_all_var)
        self.chk_gen_boxes = self._opt_check(
            self.fix_box, self.want_gen_boxes,
            "wr_opt_gen_boxes", "wr_opt_gen_boxes_note",
            command=self._sync_all_var)
        # 2026-12-13: flight family generation.  Its own option because the
        # engine only uses these clips when a PATH needs flying; the checkbox
        # is armed only when the checked atom declares flight=.
        self.chk_gen_flight = self._opt_check(
            self.fix_box, self.want_gen_flight,
            "wr_opt_gen_flight", "wr_opt_gen_flight_note",
            command=self._sync_flight_ui)
        self.chk_align_flight_y = self._opt_check(
            self.fix_box, self.want_align_flight_y,
            "wr_opt_align_flight_y", "wr_opt_align_flight_y_note",
            command=self._sync_all_var)
        self.lbl_flight_note = ttk.Label(self.fix_box, foreground="gray",
                                         wraplength=920, justify="left")
        self.lbl_flight_note.pack(side="top", anchor="w", padx=(18, 0))

        # ---- Rig repair: its OWN group  ----------------
        # The ruling is "an independent option, not one of the Fix switches".
        # The window is a single vertical stack with no side panes (measured:
        # p2_box and fix_box are each already their own LabelFrame), so the
        # independent place for a writer is its own labelled group right below
        # the Fix group -- and it must sit inside `inp`, because that is where
        # the enable/disable machinery for every writer lives.
        row += 1
        self.rig_box = ttk.LabelFrame(inp, text=L("wr_hdr_rig"), padding=4)
        self.rig_box.grid(row=row, column=0, columnspan=3, sticky="we",
                          padx=2, pady=(2, 0))
        self.chk_rig = self._labelled(
            ttk.Checkbutton(self.rig_box, text="",
                            variable=self.want_rig_repair,
                            command=self._sync_rig_ui),
            "wr_opt_rig_repair")
        self.chk_rig.pack(side="top", anchor="w")
        self.lbl_rig_note = ttk.Label(self.rig_box, foreground="gray",
                                      wraplength=920, justify="left")
        self.lbl_rig_note.pack(side="top", anchor="w")
        # 2026-12-15 (H6 runtime evidence): idle->move opt-in lives in the
        # Other-options group, away from the Fix switches, with a red warning.
        self.chk_allow_idle_move = self._labelled(
            ttk.Checkbutton(self.rig_box, text="",
                            variable=self.want_allow_idle_move),
            "wr_opt_allow_idle_move")
        self.chk_allow_idle_move.pack(side="top", anchor="w", pady=(8, 0))
        self.lbl_allow_idle_move = self._labelled(
            ttk.Label(self.rig_box, foreground=_FAIL_FG, wraplength=920,
                      justify="left"),
            "wr_opt_allow_idle_move_warn")
        self.lbl_allow_idle_move.pack(side="top", anchor="w")
        # Independent extra option (not part of the Fix select-all): rush fix
        # can prepend stop for a rush that has no self-contained stop.
        self.chk_rush_no_stop = self._opt_check(
            self.rig_box, self.want_rush_no_stop,
            "wr_opt_rush_no_stop", "wr_opt_rush_no_stop_note")

        row += 1
        self.hint_atom = self._labelled(
            ttk.Label(inp, foreground="gray", wraplength=900, justify="left"),
            "hint_atom")
        self.hint_atom.grid(row=row, column=0, columnspan=3, sticky="we",
                            padx=2, pady=(4, 0))
        # 2026-10-19: the "family channel is disabled" line was removed here.  The
        # GUI offers no family channel at all, so it only raised the question
        # "where is that option?" -- and it cost a row of the vertical budget the
        # write plan needs.
        #
        # The model-override hint used to live here too, four rows below the
        # entry it describes; the user read it and asked "填哪?".  It now sits
        # directly under that entry (see lbl_model_ovr above).

        # ---- action row ---------------------------------------------
        act = self._act_row = ttk.Frame(outer)
        act.pack(fill="x", pady=4)
        self.btn_check = self._labelled(
            ttk.Button(act, command=self._start_check), "btn_check")
        self.btn_check.pack(side="left", padx=2)
        self.chk_atom_bak = self._labelled(
            ttk.Checkbutton(act, text="", variable=self.want_atom_bak),
            "wr_opt_atom_bak")
        self.chk_atom_bak.pack(side="left", padx=(2, 8))
        self.btn_save = self._labelled(
            ttk.Button(act, command=self._save_report, state="disabled"),
            "btn_save_report")
        self.btn_save.pack(side="left", padx=2)
        self.btn_folder = self._labelled(
            ttk.Button(act, command=self._open_folder, state="disabled"),
            "btn_open_folder")
        self.btn_folder.pack(side="left", padx=2)
        ttk.Separator(act, orient="vertical").pack(side="left", fill="y",
                                                    padx=6)
        self.btn_plan = self._labelled(
            ttk.Button(act, command=self._build_plan), "btn_plan")
        self.btn_plan.pack(side="left", padx=2)
        self.btn_exec = self._labelled(
            ttk.Button(act, command=self._execute_write, state="disabled"),
            "btn_execute")
        self.btn_exec.pack(side="left", padx=2)
        self.btn_gen_fr = self._labelled(
            ttk.Button(act, command=self._generate_fr), "btn_gen_fr")
        self.btn_gen_fr.pack(side="left", padx=2)

        # ---- notebook -----------------------------------------------
        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill="both", expand=True)

        self.tab_gates, self.tree_gates = self._make_tree(
            "tab_gates",
            [("col_gate", "tree_gate", 260, "w"),
             ("col_result", "tree_result", 70, "center"),
             ("col_detail", "tree_detail", 520, "w")])
        self.tab_family, self.tree_family = self._make_tree(
            "tab_family",
            [("col_role", "tree_role", 90, "w"),
             ("col_file", "tree_file", 300, "w"),
             ("col_fc", "tree_fc", 60, "e"),
             ("col_b2z", "tree_b2z", 80, "e"),
             ("col_b3z", "tree_b3z", 170, "e"),
             ("col_static", "tree_static", 80, "center")])
        self.tab_bound, self.tree_bound = self._make_tree(
            "tab_boundaries",
            [("col_boundary", "tree_bound", 220, "w"),
             ("col_value", "tree_value", 140, "e"),
             ("col_expect", "tree_expect", 120, "e")])
        self.tab_events, self.tree_events = self._make_tree(
            "tab_events",
            [("col_block", "tree_block", 140, "w"),
             ("col_old", "tree_old", 120, "e"),
             ("col_new", "tree_new", 120, "e")])
        self.tab_rev, self.tree_rev = self._make_tree(
            "tab_reverse",
            [("rev_item", "tree_rev_item", 300, "w"),
             ("rev_value", "tree_rev_value", 560, "w")])
        self.tab_write, self.tree_write = self._make_tree(
            "tab_write",
            [("wr_col_action", "tree_wr_act", 90, "center"),
             ("wr_col_file", "tree_wr_file", 420, "w"),
             ("wr_col_why", "tree_wr_why", 360, "w")])

        self.lbl_content = self._labelled(
            ttk.Label(outer, foreground=_WARN_FG, wraplength=960,
                      justify="left"), "lbl_content_warn")
        rev_hint_box = self._rev_box = ttk.Frame(outer)
        rev_hint_box.pack(fill="x")
        self.lbl_rev_hint = self._labelled(
            ttk.Label(rev_hint_box, foreground="gray", wraplength=940,
                      justify="left"), "rev_hint_synth")
        self.lbl_rev_hint.pack(anchor="w")
        self.lbl_rev_hint2 = self._labelled(
            ttk.Label(rev_hint_box, foreground="gray", wraplength=940,
                      justify="left"), "rev_hint_write")
        self.lbl_rev_hint2.pack(anchor="w")

        # ---- log + status -------------------------------------------
        self.lbl_log = self._labelled(ttk.Label(outer), "lbl_log")
        self.lbl_log.pack(anchor="w", pady=(4, 0))
        self.log = scrolledtext.ScrolledText(outer, height=5, wrap="none",
                                             font=MONO)
        self.log.pack(fill="both", expand=False)

        self.status = ttk.Label(outer, foreground="#333")
        self.status.pack(anchor="w", pady=(4, 0))

        self._sync_mode()

    #: The plan tab gets at least this much height before the inputs start
    #: scrolling instead of growing (a table with a handful of rows).
    PLAN_MIN_H = 210
    #: Hard floor for the input region.  Deliberately low: on a short window the
    #: INPUTS give way first (they scroll), so the log and the status line keep
    #: their height -- measured at 1024x640 the previous 150px floor stole 16px
    #: from the status line.
    INPUT_MIN_H = 90
    #: Margins/paddings the packer itself consumes.
    BUDGET_SLACK = 46

    def _below_need(self) -> int:
        """Height the blocks BELOW the inputs insist on (2026-10-19).

        A hardcoded reserve was wrong: measured at 1120x900 with the Russian
        labels, 430px still left the log squeezed to 46 of its 74 and the
        status line unmapped.  Summing the actual requirements is
        self-correcting in every language and window size.

        ``getattr`` throughout: this runs from a ``<Configure>`` binding that
        fires while ``_build_ui`` is still creating the widgets, so almost any
        of them can legitimately be missing yet.
        """
        need = self.BUDGET_SLACK
        for name in ("log", "status", "lbl_content", "_rev_box", "_act_row",
                     "_in_head"):
            w = getattr(self, name, None)
            if w is None:
                continue
            try:
                need += w.winfo_reqheight()
            except tk.TclError:
                pass
        # the plan tab is the one block that may be squeezed, never below this
        nb = getattr(self, "nb", None)
        try:
            nb_h = nb.winfo_reqheight() if nb is not None else 0
        except tk.TclError:
            nb_h = 0
        return need + max(self.PLAN_MIN_H, nb_h)

    def _sync_input_area(self):
        """Cap the input region to the room left over, and scroll the rest."""
        canvas = getattr(self, "_in_canvas", None)
        holder = getattr(self, "_in_holder", None)
        if canvas is None or holder is None:
            return
        try:
            canvas.configure(scrollregion=canvas.bbox("all"))
            avail = self.root.winfo_height() - self._below_need()
            want = min(holder.winfo_reqheight(), max(self.INPUT_MIN_H, avail))
            cur = canvas.winfo_height()
        except tk.TclError:
            return
        if abs(cur - want) > 2:
            canvas.configure(height=want)
        # keep the "more below / more above" line honest even when nothing
        # scrolled (the cap changing is what creates or removes the overflow)
        self._on_input_yview(*canvas.yview())

    def _on_input_yview(self, first, last):
        """Drive the scrollbar AND the header line that says what is hidden.

        Wired as the canvas' ``yscrollcommand``, so it runs on every view or
        scrollregion change, including the ones caused by the height cap.
        """
        vsb = getattr(self, "_in_vsb", None)
        if vsb is not None:
            vsb.set(first, last)
        try:
            top, bottom = float(first), float(last)
        except (TypeError, ValueError):
            return
        if top <= 0.0005 and bottom >= 0.9995:
            self._scroll_hint_key = ""          # everything fits: say nothing
        elif bottom >= 0.9995:
            self._scroll_hint_key = "hint_input_more_up"
        else:
            self._scroll_hint_key = "hint_input_more_down"
        self._render_scroll_hint()

    def _render_scroll_hint(self):
        """Show or hide the header line, in the current language."""
        lbl = getattr(self, "lbl_scroll", None)
        if lbl is None:
            return
        key = getattr(self, "_scroll_hint_key", "") or ""
        try:
            if not key:
                if lbl.winfo_ismapped():
                    lbl.pack_forget()
                return
            lbl.configure(text=L(key))
            if not lbl.winfo_ismapped():
                lbl.pack(side="right")
        except tk.TclError:
            pass

    def _make_tree(self, tab_key, columns):
        frame = ttk.Frame(self.nb, padding=4)
        tree = ttk.Treeview(frame, columns=[c[1] for c in columns],
                            show="headings", selectmode="browse")
        for key, iid, width, anchor in columns:
            tree.heading(iid, text=L(key))
            tree.column(iid, width=width, anchor=anchor, stretch=(anchor == "w"))
        vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.nb.add(frame, text=L(tab_key))
        self._tree_headings.append(
            (tree, [(key, iid, width, anchor) for key, iid, width, anchor
                    in columns]))
        return frame, tree

    # ── language ──────────────────────────────────────────────────────

    def _on_lang_selected(self, _event=None):
        idx = self.lang_combo.current()
        if 0 <= idx < len(LANGUAGES):
            lang.set(LANGUAGES[idx])

    def _apply_language(self):
        for widget, key in self._label_refs:
            try:
                widget.configure(text=L(key))
            except tk.TclError:
                pass
        for tree, cols in self._tree_headings:
            for key, iid, _w, _a in cols:
                try:
                    tree.heading(iid, text=L(key))
                except tk.TclError:
                    pass
        self.root.title(L("title"))
        # hint_fix is mode-dependent, so _label_refs must not own it; the
        # per-language text comes from _sync_mode instead.
        self.hint_fix.configure(text=L(
            "hint_fix_on" if self.mode.get() == "fix"
            else "hint_fix_disabled"))
        # the scroll line is direction-dependent, so _label_refs must not own it
        # either (2026-10-19)
        self._render_scroll_hint()
        self._sync_mode(reset=False)
        self._set_status(self._status_key, self._status_args)
        self._render_tabs_summary()
        self._rerender_plan()

    def _rerender_plan(self):
        """Re-draw the write-plan table in the CURRENT language.

        The rows are plain data rendered once at plan time; without this, a
        plan built before the language switch keeps its old-language cells
        (e.g. "重写" staying Chinese after switching to Russian) even though
        the headings and labels have already been retranslated.
        """
        plan = self._plan
        if not plan or not plan.get("ok"):
            return
        t = self.tree_write
        t.delete(*t.get_children())
        for it in plan["items"]:
            key = ("wr_act_rig" if it.get("rig")
                   else ("wr_act_create" if it["action"] == "create"
                         else "wr_act_rewrite"))
            t.insert("", "end", values=(L(key), it["path"], it["why"]),
                     tags=("create" if it["action"] == "create"
                           else "rewrite",))
        for r in plan.get("refused") or []:
            # same three cells as _build_plan (a refusal is not an action), and
            # the LOCALISED reason: this used to draw r["reason"], so switching
            # the language turned every refusal back into bare English even
            # though the items above it were retranslated.
            t.insert("", "end",
                     values=(L("wr_act_refused"), r["path"],
                             _refusal_text(r)),
                     tags=("refused",))
        t.tag_configure("create", foreground="#0b5cad")
        t.tag_configure("rewrite", foreground=_WARN_FG)
        t.tag_configure("refused", foreground="#777")

    # ── actions ───────────────────────────────────────────────────────

    def _exclusive(self, which):
        """The army atom and the move_uni are alternatives.

        Whichever box got filled -- typed or browsed -- clears the other one.
        Both empty is legal: it means "look the map half up in the atom's own
        directory" (a default, not a contract).  Both filled is what the UI
        must never let through.
        """
        if which == "army":
            if self.army_atom_path.get().strip() and self.uni_path.get():
                self.uni_path.set("")
        elif self.uni_path.get().strip() and self.army_atom_path.get():
            self.army_atom_path.set("")

    def _pick_atom(self):
        path = filedialog.askopenfilename(
            parent=self.root,
            title=L("dlg_atom_title"),
            filetypes=[(L("ft_atom"), "*.atom"), ("All files", "*.*")])
        if path:
            self.atom_path.set(os.path.abspath(path))
            # A map-side atom / move_uni belongs to the unit that was selected
            # when it was picked, so carrying it over to another atom would
            # silently sync the WRONG unit's map half -- clear both on switch.
            self.army_atom_path.set("")
            self.uni_path.set("")
            self._result = None
            self.btn_save.configure(state="disabled")
            self.btn_folder.configure(state="disabled")
            for t in (self.tree_gates, self.tree_family,
                      self.tree_bound, self.tree_events):
                t.delete(*t.get_children())
            self.log.delete("1.0", "end")

    def _pick_model(self):
        start = os.path.dirname(self.atom_path.get().strip()) or None
        path = filedialog.askopenfilename(
            parent=self.root,
            title=L("dlg_bma_title"),
            initialdir=start,
            filetypes=[(L("ft_bma"), "*.bma"), ("All files", "*.*")])
        if path:
            self.model_override.set(os.path.abspath(path))

    def _pick_army_atom(self):
        """Pick the map-side atom by hand (2026-10-15).

        The default is the same-directory `army_*.atom` lookup, which misses
        heroes: their map half is hero_<name>.atom.  Setting this clears the
        move_uni box (they are alternatives).
        """
        start = os.path.dirname(self.atom_path.get().strip()) or None
        path = filedialog.askopenfilename(
            parent=self.root,
            title=L("dlg_army_atom_title"),
            initialdir=start,
            filetypes=[(L("ft_atom"), "*.atom"), ("All files", "*.*")])
        if path:
            self.army_atom_path.set(os.path.abspath(path))

    def _pick_uni(self):
        """Pick a move_uni to rebuild the combat `move` from.

        This is for units whose map half is missing altogether -- no army atom
        to name the uni.  Setting this clears the army-atom box.
        """
        start = os.path.dirname(self.atom_path.get().strip()) or None
        path = filedialog.askopenfilename(
            parent=self.root,
            title=L("dlg_uni_title"),
            initialdir=start,
            filetypes=[(L("ft_bsa"), "*.bsa"), ("All files", "*.*")])
        if path:
            self.uni_path.set(os.path.abspath(path))

    def _start_check(self):
        if self._busy:
            return
        raw = self.atom_path.get().strip()
        if not raw:
            messagebox.showwarning(L("input_error"), L("lbl_atom"))
            return
        # Hard gate, deliberately NOT derived from the widget's enabled state:
        # Check mode is documented read-only, so the flag may only be honoured
        # while the mode radio actually says "fix".  Read-only review 2026-10-14
        # reproduced an atom rewrite from Check mode via the disabled-but-set
        # BooleanVar; this is the belt to _sync_mode's braces.
        fix_events = (self.mode.get() == "fix"
                      and bool(self.want_fix_events.get()))
        if bool(self.want_fix_events.get()) and not fix_events:
            self.want_fix_events.set(False)
        # Same belt for the "create the missing event blocks" opt-in
        # (2026-10-15): it reaches the same atom write, so it gets the same
        # two locks -- _sync_mode's clear plus this re-check.
        gen_events = (self.mode.get() == "fix"
                      and bool(self.want_gen_events.get()))
        if bool(self.want_gen_events.get()) and not gen_events:
            self.want_gen_events.set(False)
        # Same belt-and-braces for the army-uni write: that pass
        # rewrites the adventure-map half of the unit, and a disabled-but-set
        # Checkbutton would otherwise reach it from Check mode.
        sync_army = (self.mode.get() == "fix"
                     and bool(self.want_sync_army_uni.get()))
        if bool(self.want_sync_army_uni.get()) and not sync_army:
            self.want_sync_army_uni.set(False)
        # And for the seam conform: it rewrites the wired CLIPS
        # in place, so it is a writer too and gets the same two locks.
        conform = (self.mode.get() == "fix"
                   and bool(self.want_conform.get()))
        if bool(self.want_conform.get()) and not conform:
            self.want_conform.set(False)
        # 2026-12-09: the move/uni loop seam is a writer too (source clips
        # included), so it gets the same two locks as the conform.
        loop_close = (self.mode.get() == "fix"
                      and bool(self.want_loop_close.get()))
        if bool(self.want_loop_close.get()) and not loop_close:
            self.want_loop_close.set(False)
        atom_cli = ""
        if fix_events or gen_events:
            try:
                atom_cli = W.LN._find_atom_cli() or self._atom_cli_path() or ""
            except Exception:
                atom_cli = self._atom_cli_path() or ""
            if not atom_cli:
                messagebox.showwarning(L("input_error"),
                                       L("atom_cli_missing"),
                                       parent=self.root)
                return
        try:
            req = W.CheckRequest(atom_path=os.path.abspath(raw),
                                 model_bma=self.model_override.get().strip(),
                                 army_atom=self.army_atom_path.get().strip(),
                                 uni_path=self.uni_path.get().strip(),
                                 fix_events=fix_events,
                                 gen_events=gen_events,
                                 sync_army_uni=sync_army,
                                 conform=conform,
                                 loop_close=loop_close,
                                 atom_backup=bool(self.want_atom_bak.get()),
                                 atom_cli=atom_cli)
        except ValueError as exc:
            messagebox.showwarning(L("input_error"), str(exc))
            return

        # UTF-16 atoms get a dedicated dialog, not a fake gate failure
        # Refusing beats degrading into a fake gate FAIL.
        enc = W.detect_atom_encoding(req.atom_path)
        if enc in W.UNPARSEABLE_ENCODINGS:
            messagebox.showwarning(L("utf16_title"), L("utf16_msg"),
                                   parent=self.root)
            return

        self._busy = True
        self.btn_check.configure(state="disabled")
        self.btn_browse.configure(state="disabled")
        self._set_status("status_running")
        self.log.delete("1.0", "end")

        def worker():
            try:
                result = W.run_check(req, on_log=self._on_worker_log)
            except Exception as exc:  # never let a worker exception kill Tk
                self._q.put(("error", f"{type(exc).__name__}: {exc}"))
            else:
                self._q.put(("done", result))

        threading.Thread(target=worker, daemon=True).start()
        self._schedule_pump()

    def _on_worker_log(self, msg: str) -> None:
        """Called on the worker thread; must not touch Tk."""
        self._q.put(("log", msg))

    def _schedule_pump(self) -> None:
        """Arm the queue drain.  Must be called from the main thread."""
        if not self._pump_scheduled:
            self._pump_scheduled = True
            self.root.after(50, self._pump)

    def _pump(self) -> None:
        """Drain the worker queue on the main thread.  Re-arms while busy."""
        self._pump_scheduled = False
        done = False
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "log":
                    self.log.insert("end", payload + "\n")
                elif kind == "error":
                    self._on_check_done(None, payload)
                    done = True
                elif kind == "done":
                    self._on_check_done(payload, None)
                    done = True
        except queue.Empty:
            pass
        if self._busy and not done:
            self._schedule_pump()

    def _on_check_done(self, result, error):
        self._busy = False
        self.btn_check.configure(state="normal")
        self.btn_browse.configure(state="normal")
        if error is not None or result is None:
            self._set_status("status_error", {"err": error or "?"})
            return
        # Keep the authoritative generated-clip record across a re-Check of
        # the same atom: a read-only Check has no way to tell a declared-path
        # generated clip from a source clip (2026-12-15 audit).  Drop entries
        # whose file no longer exists.
        _prev = self._result
        _prev_gen = []
        try:
            if (_prev is not None and
                    os.path.abspath(_prev.request.atom_path) ==
                    os.path.abspath(result.request.atom_path)):
                _prev_gen = list(getattr(_prev, "generated", None) or [])
        except Exception:
            _prev_gen = []
        if _prev_gen:
            _dir = os.path.dirname(result.request.atom_path)
            _merged = list(getattr(result, "generated", None) or [])
            _seen = set(os.path.basename(str(v)).lower() for v in _merged)
            for _g in _prev_gen:
                _gb = os.path.basename(str(_g))
                if _gb.lower() in _seen:
                    continue
                if os.path.isfile(os.path.join(_dir, _gb)):
                    _merged.append(_g)
                    _seen.add(_gb.lower())
            result.generated = _merged
        self._result = result
        if result.model_source == "override":
            self.model_path.set(f"{self.model_override.get().strip()}  "
                                + L("model_override_active"))
        elif result.model:
            self.model_path.set(f"{result.model}  "
                                + L("model_from_atom"))
        else:
            self.model_path.set(L("model_none"))
        # rig repair option gate: offered only when THIS
        # check said the rig cannot express the root contract.  The facts for
        # the note come from the check's own lane report, so opening the option
        # never re-measures the model.
        self._rig_ok = bool(getattr(result, "needs_rig_repair", False))
        self._flight_ok = bool("flight" in ((getattr(result, "roles", None)
                                             or {})))
        self._rush_ok = bool("rush" in ((getattr(result, "roles", None)
                                         or {})))
        self._sync_flight_ui()
        _rc = dict(getattr(result, "root_chain", None) or {})
        self._rig_facts = {"n": _rc.get("n"),
                           "declared_cov": _rc.get("declared_cov"),
                           "kids": _rc.get("bones_below_scene_root")}
        if self._rig_ok and any(self._rig_facts[k] is None for k in self._rig_facts):
            try:
                self._rig_facts = W.rig_repair_facts(
                    self.model_override.get().strip() or result.model or "")
            except Exception:
                self._rig_facts = {}
        self._sync_rig_ui()
        self.roles_text.set(
            ", ".join(f"{k}={len(v) if isinstance(v, list) else 1}"
                      for k, v in sorted(result.roles.items())) or "-")
        self._fill_stride(result)
        self._fill_gates(result)
        self._fill_family(result)
        self._fill_boundaries(result)
        self._fill_events(result)
        self._fill_content_warnings(result)
        self._fill_reverse(result)
        self.btn_save.configure(state="normal")
        self.btn_folder.configure(state="normal")
        self._set_status("status_done",
                         {"gates": result.n_gates, "fail": result.n_fail})
        self._render_tabs_summary()
        self._maybe_uni_rename_hint(result)
        self._maybe_turn_slot_note(result)

    # ---- 2026-12-09: generate fr for SYNTHESIZED clips (official bake fps) ----
    def _atom_cli_path(self):
        """Locate the sanctioned .atom CLI WITHOUT escaping this toolset.

        The public tree is self-contained (``decomp_audit`` flags literal
        ``../``), so the path is CONFIGURED once, not guessed: ``ATOM_CLI``
        env var, else the prefs key ``atom_cli``, else a file picker.
        """
        p = os.environ.get("ATOM_CLI", "").strip()
        if p and os.path.exists(p):
            return p
        try:
            p = str(load_prefs().get("atom_cli", "")).strip()
        except Exception:
            p = ""
        if p and os.path.exists(p):
            return p
        from tkinter import filedialog
        p = filedialog.askopenfilename(
            title="atom_cli.py", filetypes=[("Python", "*.py")])
        if not p:
            return None
        try:
            prefs = load_prefs()
            prefs["atom_cli"] = p
            save_prefs(prefs)
        except Exception:
            pass
        return p

    @staticmethod
    def _fmt_fr(x):
        x = float(x)
        return ("%d" % int(round(x))) if abs(x - round(x)) < 1e-4 else ("%.3f" % x).rstrip("0").rstrip(".")

    def _set_fr_value(self, value, base, scaled):
        m = re.match(r"(.*?\.bsa)(/.*)?$", value, re.I)
        if not m:
            return value
        path = m.group(1)
        rest = (m.group(2) or "")[1:] if m.group(2) else ""
        params = [q for q in rest.split("/") if q and not q.lower().startswith("fr:")]
        toks = ["fr:%s:%s" % (self._fmt_fr(base), self._fmt_fr(scaled))] + params
        return path + "/" + "/".join(toks)

    def _generate_fr(self):
        """Write fr for the generated clips and the move family's source clips.

        Policy (2026-12-14 user ruling): only clips the tool generated and
        source clips of the move family (FAMILY + INPLACE + FLIGHT + move
        variants, see ``fr_plan_for_role``) get a computed fr; source clips of
        every other role keep their authored value, because the tool has no
        trustworthy duration source for them (the BSA has no fps, the atom's
        fr may be another model's, and the original game corpus is not a
        runtime input).

        One ``atom_cli batch`` call for the whole plan: core stages every edit
        and ``finalize`` writes once (all-or-nothing, ONE ``.bak``).  A no-op
        batch never touches the file, so a second press cannot consume the
        backup.  The atom's own ``fr`` is never read as an input (a swapped
        unit usually carries the previous model's leftover).
        """
        import subprocess
        import tempfile
        if self.mode.get() != "fix":
            messagebox.showinfo("fr", "Switch to Fix mode: this writes the .atom.")
            return
        if self._busy or getattr(self, "_write_busy", False):
            messagebox.showinfo("fr", "A check/write is still running: wait for it.")
            return
        if self._result is None:
            messagebox.showinfo("fr", "Run Check first: it validates this atom "
                                "and its role wiring.")
            return
        atom = self.atom_path.get().strip()
        if not atom or not os.path.exists(atom):
            messagebox.showwarning("fr", "Pick the .atom first.")
            return
        res_atom = getattr(self._result.request, "atom_path", "")
        if res_atom and os.path.abspath(res_atom) != os.path.abspath(atom):
            messagebox.showinfo("fr", "The last Check was for another atom: "
                                "run Check on this one first.")
            return
        enc = W.detect_atom_encoding(atom)
        if enc in W.UNPARSEABLE_ENCODINGS:
            messagebox.showwarning(L("utf16_title"), L("utf16_msg"),
                                   parent=self.root)
            return
        cli = self._atom_cli_path()
        if not cli:
            messagebox.showerror("fr", "atom_cli not found (configure ATOM_CLI, "
                                 "or pick atom_cli.py).")
            return
        try:
            txt = open(atom, encoding=enc, errors="replace").read()
        except OSError as ex:
            messagebox.showerror("fr", str(ex)); return
        block = _animations_block(txt)
        if block is None:
            messagebox.showinfo("fr", "No animations block."); return
        base_dir = os.path.dirname(atom)
        # Authoritative record written by Fix (execute_fix / execute_write):
        # declared-path generated clips have no `_synth_` name, and an
        # authored clip may happen to be named `*_synth_*` (2026-12-15 audit).
        gen = set(os.path.basename(str(v)).lower()
                  for v in (getattr(self._result, "generated", None) or []))
        # Generated rush = a copy of the unit's attack clip (only the root
        # chain is re-pinned).  If Fix did not create it, identify the copy
        # by content (the generated rush body is identical to attack's).
        attack_ref = None
        for _line in block.splitlines():
            _mm = re.match(r"\s*attack\s*=\s*(\S.*?)\s*$", _line)
            if not _mm:
                continue
            _pm = re.search(r"([^/\s]+?\.bsa)", _mm.group(1), re.I)
            if not _pm:
                break
            _p = os.path.join(base_dir, _pm.group(1))
            if not os.path.isfile(_p):
                break
            try:
                _h, _fr = W.LN.read_bsa(_p)
            except Exception:
                break
            _fm = re.search(r"/fr:\s*(-?[0-9.]+)\s*:\s*(-?[0-9.]+)",
                            _mm.group(1))
            _base = float(_fm.group(1)) if _fm else 25.0
            attack_ref = (int(_h.get("frame_count") or len(_fr)), _base, _fr)
            break
        counts = {}
        for line in block.splitlines():
            cm = re.match(r"\s*([A-Za-z_0-9]\w*)\s*=", line)
            if cm:
                counts[cm.group(1)] = counts.get(cm.group(1), 0) + 1
        plan = []
        skipped = []
        seen = {}
        for line in block.splitlines():
            mm = re.match(r"\s*([A-Za-z_0-9]\w*)\s*=\s*(\S.*?)\s*$", line)
            if not mm:
                continue
            role, value = mm.group(1), mm.group(2)
            # Occurrence index over EVERY key line (the /t: chains and skipped
            # ones included): the CLI's --index counts all scalars with that
            # key, not just the ones this button plans to write.
            idx = seen.get(role, 0)
            seen[role] = idx + 1
            pm = re.search(r"([^/\s]+?\.bsa)", value, re.I)
            if not pm:
                if "/t:" in value:
                    skipped.append("%s: /t: chain (not a clip value)" % role)
                else:
                    skipped.append("%s: no .bsa in the value" % role)
                continue
            if role not in W.LN.ROLE_BAKE_FPS:
                skipped.append("%s: no measured role base (left as-is)" % role)
                continue
            bname = os.path.basename(pm.group(1)).lower()
            bsa = os.path.join(base_dir, pm.group(1))
            if not os.path.exists(bsa):
                if bname in gen:
                    skipped.append("%s: generated clip is not written yet "
                                   "(run Fix, then generate fr)" % role)
                else:
                    skipped.append("%s: %s is not beside this atom"
                                   % (role, pm.group(1)))
                continue
            try:
                hdr, frames = W.LN.read_bsa(bsa)
            except Exception as exc:
                skipped.append("%s: read failed (%s)" % (role, exc))
                continue
            fc = hdr.get("frame_count") or len(frames)
            if not fc:
                skipped.append("%s: no frame count" % role)
                continue
            cur = re.search(r"/fr:\s*(-?[0-9.]+)\s*:\s*(-?[0-9.]+)", value, re.I)
            cur_pair = (float(cur.group(1)), float(cur.group(2))) if cur else None
            is_gen = bname in gen
            ref = None
            if role == "rush":
                if attack_ref is None:
                    skipped.append("rush: no readable attack clip to inherit "
                                   "fr from -- left as-is")
                    continue
                a_fc, a_fr, a_frames = attack_ref
                if is_gen or (fc == a_fc
                              and rush_is_attack_copy(frames, a_frames)):
                    # A Fix-created rush is authoritative; otherwise only an
                    # exact copy of the attack body counts as generated.
                    is_gen = True
                    ref = (a_fc, a_fr)
                else:
                    skipped.append("rush: authored clip (not the attack copy) "
                                   "-- left as-is")
                    continue
            planned = fr_plan_for_role(role, fc, is_gen, ref=ref)
            if planned is None:
                skipped.append(
                    "%s: source clip of a non-move role -- left as-is "
                    "(only generated clips and the move family get fr)"
                    % role)
                continue
            base, scaled, kind = planned
            if cur_pair and self._fmt_fr(cur_pair[0]) == self._fmt_fr(base) \
                    and self._fmt_fr(cur_pair[1]) == self._fmt_fr(scaled):
                continue
            plan.append((role, idx, kind, cur_pair, (base, scaled),
                         self._set_fr_value(value, base, scaled), value))
        if not plan:
            msg = ("Every generated/move-family role already matches "
                   "(generated=role base, move-family source=clip x stock).\n"
                   "Source clips of other roles are never rewritten.")
            if skipped:
                msg += "\n\nSkipped:\n" + "\n".join(skipped)
            messagebox.showinfo("fr", msg)
            return
        lines = ["%s [%s]: %s -> %s" % (r, kind,
                 ("%g:%g" % cp) if cp else "(default)", "%g:%g" % np)
                 for r, _i, kind, cp, np, _v, _raw in plan]
        msg = "Write fr for %d role(s)?\n\n%s" % (len(plan), "\n".join(lines))
        if skipped:
            msg += "\n\nSkipped (left as-is):\n" + "\n".join(skipped)
        msg += "\n\nVia one atom_cli batch --apply?"
        if not messagebox.askyesno("fr", msg):
            return
        ops = []
        for role, idx, _kind, _cp, _np, newval, raw in plan:
            # A duplicated key needs BOTH proofs: --index N and the value the
            # occurrence had when the plan was made (--expect).
            flag = (" --index %d --expect %s" % (idx, raw)
                    if counts.get(role, 0) > 1 else "")
            ops.append("set animations%s %s=%s" % (flag, role, newval))
        fd, script = tempfile.mkstemp(prefix="atom_fr_", suffix=".batch",
                                      dir=tempfile.gettempdir())
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(ops) + "\n")
            r = subprocess.run(
                [sys.executable, "-B", cli, "batch", atom, script, "--apply"],
                capture_output=True)
        finally:
            try:
                os.unlink(script)
            except OSError:
                pass
        if r.returncode != 0:
            messagebox.showerror(
                "fr", "Batch failed (nothing written):\n" +
                (r.stderr or r.stdout).decode("utf-8", "replace")[:1500])
        else:
            messagebox.showinfo("fr", "fr written for %d role(s)%s." % (
                len(plan), ("; %d skipped" % len(skipped)) if skipped else ""))

    def _show_uni_hint(self, hints) -> str:
        """Build the dialog, block until it is dismissed, return the choice.

        Split out so the doctrine (when to remind, what to remember) is
        testable without entering a modal loop.
        """
        dlg = UniRenameHint(self.root, hints)
        dlg.transient(self.root)
        dlg.grab_set()
        self.root.wait_window(dlg)
        return dlg.choice or "ok"

    def _maybe_uni_rename_hint(self, res) -> None:
        """Remind once that a zero-travel `move` should be renamed by hand.

        The user's ruling is explicit: remind, never do it --
        this touches no corpus file, edits no atom and builds no plan.  The
        dialog's own tick is what silences it from then on.
        """
        hints = list(getattr(res, "uni_rename_hints", None) or [])
        if not hints:
            return
        if load_prefs().get("dont_remind_uni_rename"):
            return
        if self._show_uni_hint(hints) == "never":
            prefs = load_prefs()
            prefs["dont_remind_uni_rename"] = True
            save_prefs(prefs)
            self.log.insert("end", "uni rename reminder muted "
                                   "(gui_prefs.json)\n")

    def _maybe_turn_slot_note(self, res) -> None:
        """Message box for a performance/slot mismatch (the turn-slot rule).

        The ruling is explicit: this must be a message box, not a line at the
        bottom of the window -- the cost (foot slide, or a removed stride) only
        shows up in game, so it has to interrupt.  No "do not remind" tick:
        a wrong slot changes the delivered animation, so it re-fires every run
        that still sees the mismatch.
        """
        rows = list(getattr(res, "turn_slot", None) or [])
        if not rows:
            return
        lines = [L("turn_slot_head"), ""]
        for r in rows:
            key = r.get("key", "?")
            act = r.get("action", "")
            travel = r.get("travel")
            travel = "-" if travel is None else f"{float(travel):.3f}"
            if act == "stride-added":
                lines.append(L("turn_slot_added", clip=key, travel=travel))
            elif act == "stride-removed":
                lines.append(L("turn_slot_removed", clip=key, travel=travel))
        lines += ["", L("turn_slot_tail")]
        self.log.insert("end", "turn-slot mismatch: %d clip(s) (the turn-slot rule)\n"
                                % len(rows))
        for ln in lines[2:]:
            if ln:
                self.log.insert("end", "  " + ln + "\n")
        messagebox.showwarning(L("turn_slot_title"), "\n".join(lines),
                               parent=self.root)

    def _fill_stride(self, res: W.CheckResult):
        """Show the effective data-side stride (never a hardcoded 1.8).

        Read from the atom only -- there is deliberately no override field, so
        the GUI and the CLI's --atom channel cannot drift apart.
        """
        cell = W.LN.HEX_CELL
        s, stride = res.spawnscale, res.stride
        if stride <= 0.0:
            self.stride_text.set("-")
            self.stride_warn.set("")
            return
        if abs(s - 1.0) > 1e-9:
            self.stride_text.set(
                L("spawnscale_line", s=f"{s:g}", stride=f"{stride:.4f}",
                  cell=f"{cell:g}"))
            self.stride_warn.set(
                L("spawnscale_residual", s=f"{s:g}", stride=f"{stride:.4f}",
                  res=f"{cell * (s - 1.0):+.4f}"))
        else:
            self.stride_text.set(
                L("spawnscale_unit", s=f"{s:g}", stride=f"{stride:.4f}"))
            self.stride_warn.set("")

    def _fill_gates(self, res: W.CheckResult):
        t = self.tree_gates
        t.delete(*t.get_children())
        for name, ok, detail in res.gates:
            t.insert("", "end", values=(name, L("res_ok") if ok else L("res_fail"),
                                        detail),
                     tags=("ok",) if ok else ("fail",))
        t.tag_configure("ok", foreground=_OK_FG)
        t.tag_configure("fail", foreground=_FAIL_FG)
        if res.error:
            t.insert("", "end", values=(L("input_error"), L("res_fail"),
                                        res.error), tags=("fail",))

    def _fill_family(self, res: W.CheckResult):
        t = self.tree_family
        t.delete(*t.get_children())
        for row in res.family:
            role = row.get("role", "-")
            name = os.path.basename(row.get("path", ""))
            if row.get("missing"):
                t.insert("", "end", values=(role, name, "-", "-", "-", "-"),
                         tags=("warn",))
                continue
            if row.get("duplicate_of"):
                t.insert("", "end", values=(role, name, "-", "-", "-", "-"),
                         tags=("warn",))
                continue
            if row.get("unreadable"):
                t.insert("", "end", values=(role, name, "-", "-", "-", "-"),
                         tags=("warn",))
                continue
            t.insert("", "end", values=(
                role, name, row.get("fc", "-"),
                f"{float(row.get('b2z', 0.0)):+.2f}",
                f"{float(row.get('b3z0', 0.0)):+.3f} → "
                f"{float(row.get('b3zN', 0.0)):+.3f}",
                L("val_yes") if row.get("static") else L("val_no")))
        t.tag_configure("warn", foreground=_WARN_FG)

    def _fill_boundaries(self, res: W.CheckResult):
        t = self.tree_bound
        t.delete(*t.get_children())
        for b in res.boundaries:
            jump = float(b["jump"])
            expect = float(b["expect"])
            near = abs(jump - expect) < 1e-2
            t.insert("", "end", values=(b["name"], f"{jump:+.4f}",
                                        f"+{expect:.4f}"),
                     tags=("ok",) if near else ("fail",))
        t.tag_configure("ok", foreground=_OK_FG)
        t.tag_configure("fail", foreground=_FAIL_FG)

    def _fill_events(self, res: W.CheckResult):
        t = self.tree_events
        t.delete(*t.get_children())
        ev = res.event_frames or {}
        for blk, old, new in ev.get("rewritten", []):
            t.insert("", "end", values=(f"@{blk}", f"{float(old):.1f}",
                                        f"{float(new):.1f}"))
        # 2026-10-15: blocks that are missing altogether (blue) and the roles
        # the three guards refused (grey).  The refused ones must be VISIBLE --
        # a silent skip would read as "the tool had nothing to do".
        for blk, frame in ev.get("created", []):
            t.insert("", "end", values=(f"@{blk}", "", f"{float(frame):.1f}"),
                     tags=("create",))
        for blk, reason in ev.get("skipped", []):
            t.insert("", "end",
                     values=(f"@{blk}", "",
                             L("events_row_skipped", reason=reason)),
                     tags=("refused",))
        t.tag_configure("create", foreground="#0b5cad")
        t.tag_configure("refused", foreground="#777")

    def _fill_content_warnings(self, res: W.CheckResult):
        if res.content_warnings:
            self.lbl_content.configure(
                text=L("lbl_content_warn") + "  " + "  |  ".join(
                    res.content_warnings[:6]))
        else:
            self.lbl_content.configure(text="")

    def _render_tabs_summary(self):
        if self._result is None:
            return
        r = self._result
        self.nb.tab(self.tab_gates, text=L("tab_gates") + "  "
                    + L("gate_col_summary", gates=r.n_gates, ok=r.n_ok,
                        fail=r.n_fail))
        self.nb.tab(self.tab_family, text=L("tab_family") + "  "
                    + L("family_col_summary", n=len(r.family)))
        self.nb.tab(self.tab_bound, text=L("tab_boundaries") + "  "
                    + L("boundaries_col_summary",
                        stride=f"{r.stride:.4f}", cell=f"{W.LN.HEX_CELL:g}"))
        ev = r.event_frames or {}
        n_ev = len(ev.get("rewritten", [])) + len(ev.get("created", []))
        ev_txt = L("events_col_summary", n=n_ev)
        if ev.get("skipped"):
            ev_txt += "  |  " + L("events_col_skipped",
                                  n=len(ev["skipped"]))
        self.nb.tab(self.tab_events, text=L("tab_events") + "  " + ev_txt)
        self.nb.tab(self.tab_rev, text=L("tab_reverse") + "  "
                    + (L("rev_col_summary")
                       if (r.reverse or {}).get("available")
                       else L("rev_unavailable")))

    def _fill_reverse(self, res: W.CheckResult):
        """Death-reversal verification table -- read-only, writes nothing."""
        t = self.tree_rev
        t.delete(*t.get_children())
        rv = res.reverse or {}
        if not rv.get("available"):
            t.insert("", "end", values=(L("rev_item"),
                                        L("rev_unavailable")))
            return

        yn = lambda v: L("rev_val_yes") if v else L("rev_val_no")  # noqa: E731
        d = rv.get("death", {}) or {}
        s = rv.get("sim", {}) or {}
        ex = rv.get("existing", {}) or {}

        def section(title):
            t.insert("", "end", values=(title, ""), tags=("section",))

        def row(item, value, ok=None):
            tag = () if ok is None else (("ok",) if ok else ("bad",))
            t.insert("", "end", values=(item, value), tags=tag)

        section(L("rev_section_src"))
        row(L("rev_path"), os.path.basename(str(d.get("path", "-"))))
        row(L("rev_fc"), d.get("fc", "-"))
        row(L("rev_bc"), d.get("bc", "-"))
        row(L("rev_version"), d.get("version", "-"))
        row(L("rev_trail"), yn(d.get("trail")))

        section(L("rev_section_sim"))
        row(L("rev_fc"), f'{d.get("fc")} -> {s.get("fc")}'
                         + (f'   ({rv.get("drop_hold")} dropped)'
                            if rv.get("drop_hold") else ""))
        row(L("rev_seam"), yn(rv.get("seam_ok")), rv.get("seam_ok"))
        row(L("rev_qnorm"), f'[{s.get("norm_min")}, {s.get("norm_max")}]',
            rv.get("quat_norm_ok"))
        row(L("rev_nan"), yn(rv.get("nan_free")), rv.get("nan_free"))
        row(L("rev_negdot"),
            f'{s.get("neg_pairs_src")} -> {s.get("neg_pairs_out")}',
            rv.get("neg_pairs_preserved"))
        row(L("rev_worst_deg"), f'{s.get("worst_adjacent_deg")} deg')
        row(L("rev_seam_detail"), s.get("seam_detail", ""))
        warns = s.get("warnings") or []
        if warns:
            row(L("rev_warnings"), "  |  ".join(warns[:3]))

        section(L("rev_section_wired"))
        if not ex.get("wired"):
            row(L("rev_wired"), L("rev_val_no"))
        else:
            row(L("rev_wired"), f'{ex.get("kind")}   '
                                f'fc={ex.get("fc")} bc={ex.get("bc")}')
            row(L("rev_fc"), f'{ex.get("fc")} vs {s.get("fc")} '
                             f'({"=" if ex.get("fc_match") else "!="})',
                ex.get("fc_match"))
            row(L("rev_bc"), f'{ex.get("bc")} vs {d.get("bc")} '
                             f'({"=" if ex.get("bc_match") else "!="})',
                ex.get("bc_match"))
            row(L("rev_rt0"), yn(ex.get("rt_f0_eq_deathN")))
            row(L("rev_rtn"), yn(ex.get("rt_fN_eq_death0")))

        t.tag_configure("section", foreground="#0b5cad")
        t.tag_configure("ok", foreground=_OK_FG)
        t.tag_configure("bad", foreground=_WARN_FG)

    def _fix_vars(self):
        """Every Fix-group writer switch, in display order."""
        return (self.want_fix_family, self.want_fill_missing,
                self.want_fix_events, self.want_gen_events,
                self.want_sync_army_uni, self.want_rebuild_seams,
                self.want_conform, self.want_loop_close,
                self.want_gen_flight, self.want_align_flight_y,
                self.want_gen_boxes)

    def _toggle_all(self):
        """Master select-all: set every Fix writer var to the same value."""
        v = bool(self.want_all.get())
        for var in self._fix_vars():
            var.set(v)
        # an unarmed flight option (ground unit / Check mode) must not be
        # switched on by the master box either (2026-12-13 audit)
        self._sync_flight_ui()

    def _sync_all_var(self):
        """Keep the master box honest when a child is toggled by hand."""
        self.want_all.set(all(bool(var.get()) for var in self._fix_vars()))

    def _sync_mode(self, reset=True):
        """Enable exactly the option groups the selected mode can act on.

        ``reset=False`` is used on a language switch, where the option set
        has not actually changed and a built plan must survive.
        """
        fix = self.mode.get() == "fix"
        if not fix:
            # Disabling a ttk.Checkbutton does NOT clear its BooleanVar.  Left
            # set, the flag would survive into a Check-mode run -- and Check
            # mode is documented read-only -- so the value is cleared here, not
            # just greyed out.  2026-10-14: found by the read-only review,
            # which reproduced an atom being rewritten from Check mode.
            self.want_fix_events.set(False)
            self.want_gen_events.set(False)
            self.want_sync_army_uni.set(False)
            self.want_rebuild_seams.set(False)
            self.want_conform.set(False)
            self.want_loop_close.set(False)
            self.want_all.set(False)
            self.want_rig_repair.set(False)
            self.want_allow_idle_move.set(False)
            self.want_rush_no_stop.set(False)
        for wdg in (self.chk_fix_family, self.chk_fill_missing,
                    self.chk_fix_events, self.chk_gen_events,
                    self.chk_sync_army_uni, self.chk_rebuild_seams,
                    self.chk_conform, self.chk_loop_close, self.chk_all,
                    self.chk_allow_idle_move, self.chk_rush_no_stop):
            wdg.configure(state="normal" if fix else "disabled")
        for wdg in (self.chk_anchor, self.chk_reverse):
            wdg.configure(state="normal" if fix else "disabled")
        self.lbl_rev_out.configure(
            foreground="gray" if fix else "#bbb")
        self.lbl_drop_hold.configure(
            foreground="#333" if fix else "gray")
        # the hint text differs per mode
        self.hint_fix.configure(text=L("hint_fix_on" if fix
                                       else "hint_fix_disabled"))
        self.hint_fix.configure(foreground="#555" if fix else "gray")
        # ttk frames have no -foreground, so tint the children directly
        for wdg in (self.chk_fix_family, self.chk_fill_missing,
                    self.chk_fix_events, self.chk_gen_events,
                    self.chk_rebuild_seams, self.chk_conform):
            try:
                wdg.configure(foreground="#333" if fix else "gray")
            except tk.TclError:
                pass
        if reset:
            self._plan = None
            self.btn_exec.configure(state="disabled")
        # the plan button is meaningless without a mode that can write
        self.btn_plan.configure(state="normal" if fix else "disabled")
        # "生成 fr" calls the .atom CLI, so it is a Fix-mode writer too
        self.btn_gen_fr.configure(state="normal" if fix else "disabled")
        # the rig option has its own gate on top of the mode (2026-10-19)
        self._sync_rig_ui()

    def _sync_flight_ui(self):
        """Arm the flight option only in Fix mode after a check found flight=.

        Same double lock as the rig repair: a disabled ttk.Checkbutton keeps
        its BooleanVar and this one reaches N clip writes, so the value is
        cleared as well when it is not armed.
        """
        fix = self.mode.get() == "fix"
        armed = bool(fix and self._flight_ok)
        if not armed:
            self.want_gen_flight.set(False)
            self.want_align_flight_y.set(False)
        try:
            self.chk_gen_flight.configure(state="normal" if armed
                                          else "disabled")
            self.chk_gen_flight.configure(foreground="#333" if armed
                                          else "gray")
            self.chk_align_flight_y.configure(state="normal" if armed
                                              else "disabled")
            self.chk_align_flight_y.configure(foreground="#333" if armed
                                              else "gray")
        except tk.TclError:
            pass
        if not fix:
            key = "hint_flight_disabled"
        elif not self._flight_ok:
            key = "hint_flight_unavailable"
        elif bool(self.want_gen_flight.get()):
            key = "hint_flight_ready"
        else:
            key = "hint_flight_off"
        try:
            self.lbl_flight_note.configure(text=L(key))
        except tk.TclError:
            pass
        # the master box must reflect a value this function just cleared
        self._sync_all_var()

    def _sync_rig_ui(self):
        """Arm the rig repair only in Fix mode AND after a check said so.

        ``needs_rig_repair`` is the check's verdict: the rig
        cannot express the root contract, so the remedy is the repair rather
        than a best-effort lane.  Until that verdict exists the box stays
        disabled -- and disabled is not enough on its own: a disabled
        ttk.Checkbutton keeps its BooleanVar, and this one reaches a model plus
        N clip writes, so the value is cleared too (the 2026-10-14 lesson that
        produced the same double lock on every other writer here).
        """
        fix = self.mode.get() == "fix"
        armed = bool(fix and self._rig_ok)
        if not armed:
            self.want_rig_repair.set(False)
        try:
            self.chk_rig.configure(state="normal" if armed else "disabled")
            self.chk_rig.configure(foreground="#333" if armed else "gray")
        except tk.TclError:
            pass
        self._sync_flight_ui()
        if not fix:
            key, args = "hint_rig_disabled", {}
        elif not self._rig_ok:
            key, args = "hint_rig_unneeded", {}
        elif bool(self.want_rig_repair.get()):
            key, args = "hint_rig_ticked", {}
        else:
            key, args = "hint_rig_needed", self._rig_note_args()
        self.lbl_rig_note.configure(text=L(key, **args))
        self._sync_rush_ui()

    def _sync_rush_ui(self):
        """Arm the rush opt-out only in Fix mode AND when the atom declares rush."""
        fix = self.mode.get() == "fix"
        armed = bool(fix and self._rush_ok)
        if not armed:
            self.want_rush_no_stop.set(False)
        try:
            self.chk_rush_no_stop.configure(state="normal" if armed else "disabled")
            self.chk_rush_no_stop.configure(foreground="#333" if armed else "gray")
        except tk.TclError:
            pass

    def _rig_note_args(self) -> dict:
        """The measured facts behind ``needs_rig_repair``, for the note."""
        f = self._rig_facts or {}
        cov = f.get("declared_cov")
        kids = f.get("kids")
        if kids is None:
            kids = len(f.get("scene_kids") or [])
        return {"n": f.get("n", "?"), "kids": kids,
                "cov": ("%.1f%%" % (100.0 * cov)) if cov is not None else "-"}

    def _build_plan(self):
        """Render the write plan.  This writes nothing."""
        raw = self.atom_path.get().strip()
        if not raw:
            messagebox.showwarning(L("input_error"), L("lbl_atom"))
            return
        if self.mode.get() != "fix":
            # The mode radio is the master gate: in check mode every write
            # option is disabled, so there is nothing legal to plan.  Without
            # this the stale BooleanVar values would still drive a write plan.
            # A refused plan must also drop any previously built one, or
            # Execute would still be holding an executable plan.
            self._plan = None
            self.btn_exec.configure(state="disabled")
            messagebox.showwarning(L("input_error"), L("mode_check"))
            return
        try:
            dh = int(self.drop_hold.get().strip() or 0)
        except ValueError:
            messagebox.showwarning(L("input_error"), L("wr_opt_drop_hold"))
            return
        atom = os.path.abspath(raw)
        want_p2 = (bool(self.want_anchor.get())
                   or bool(self.want_reverse.get()))
        want_fix = (bool(self.want_fix_family.get())
                    or bool(self.want_fill_missing.get()))
        want_rig = bool(self.want_rig_repair.get())
        if not want_p2 and not want_fix and not want_rig:
            t = self.tree_write
            t.delete(*t.get_children())
            t.insert("", "end", values=("", L("wr_empty"), ""))
            self._plan = None
            self.btn_exec.configure(state="disabled")
            self.nb.select(self.tab_write)
            return

        # The rig repair runs ALONE: the family pass measures
        # the lane in the CURRENT bone numbering, and the repair shifts every
        # index >= 1 by three, so a family plan built before it describes a
        # different rig.  The other writers are skipped WITH a visible reason
        # row rather than silently dropped or dangerously merged.
        rig = W.plan_rig_repair(atom) if want_rig else None
        p2 = None
        fx = None
        if rig is None:
            # Both planners are pure: no disk writes, only data back.
            p2 = W.plan_write(
                atom, model_bma=self.model_override.get().strip(),
                do_anchor=bool(self.want_anchor.get()),
                do_reverse=bool(self.want_reverse.get()),
                drop_hold=dh) if want_p2 else None
            # The uni channel is resolved for the PLAN as well (2026-10-16): without it
            # the plan refused a
            # `move=` the tool is perfectly able to rebuild, while still planning
            # the family as if the missing move did not matter.  The lookup is
            # pure; whether the channel is ENGAGED is the option, exactly like the
            # check run -- an unengaged channel still says where a source exists,
            # so the refusal is not a dead end.
            uni_plan = None
            if want_fix:
                try:
                    uni_plan = W.resolve_uni_channel(
                        atom, self.army_atom_path.get().strip(),
                        self.uni_path.get().strip())
                except Exception as exc:
                    self.log.insert("end", "uni channel lookup skipped: %s: %s\n"
                                    % (type(exc).__name__, exc))
            fx = W.plan_fix(
                atom, fix_existing=bool(self.want_fix_family.get()),
                fill_missing=bool(self.want_fill_missing.get()),
                uni_plan=uni_plan,
                uni_engage=bool(self.want_sync_army_uni.get()),
                rebuild_seams=bool(self.want_rebuild_seams.get()),
                gen_flight=bool(self.want_gen_flight.get()),
                align_flight_y=bool(self.want_align_flight_y.get()),
                gen_boxes=bool(self.want_gen_boxes.get()),
                allow_idle_move=bool(self.want_allow_idle_move.get()),
                rush_no_stop=bool(self.want_rush_no_stop.get()),
            ) if want_fix else None

        plan = {"ok": bool((rig and rig.get("ok"))
                           or (p2 and p2.get("ok"))
                           or (fx and fx.get("ok"))),
                "p2": p2, "fix": fx, "rig": rig, "items": [], "refused": [],
                "note": ""}
        if fx is not None:
            plan["items"].extend(fx.get("items") or [])
            plan["refused"].extend(fx.get("refused") or [])
        if p2 is not None and p2.get("ok"):
            plan["items"].extend(p2.get("items") or [])
        if p2 is not None:
            # refused rows are shown even when the P2 plan itself has nothing
            # left to do: a reversal skipped because the respawn already exists
            # must be visible, not silently missing from the table.
            plan["refused"].extend(p2.get("refused") or [])
        if rig is not None:
            if rig.get("ok"):
                plan["items"].extend(rig.get("items") or [])
            if want_p2 or want_fix:
                plan["refused"].append(
                    {"path": L("wr_hdr_rig"),
                     "reason": "the rig repair must run alone",
                     "reason_i18n": {"key": "plan_refuse_rig_alone"}})
            for _w in (rig.get("warnings") or []):
                self.log.insert("end", "rig repair: %s\n" % _w)
        self._plan = plan

        t = self.tree_write
        t.delete(*t.get_children())
        if not plan["ok"]:
            notes = []
            if p2 is not None and not p2.get("ok"):
                notes.append(str(p2.get("note", "")))
            if fx is not None and not fx.get("ok"):
                notes.append(str(fx.get("note", "")))
            if rig is not None and not rig.get("ok"):
                notes.append(str(rig.get("note", "")))
            t.insert("", "end",
                     values=("", L("wr_plan_failed", note="; ".join(notes)),
                             ""))
            self.btn_exec.configure(state="disabled")
            self.nb.select(self.tab_write)
            return
        for it in plan["items"]:
            key = ("wr_act_rig" if it.get("rig")
                   else ("wr_act_create" if it["action"] == "create"
                         else "wr_act_rewrite"))
            t.insert("", "end",
                     values=(L(key), it["path"], it["why"]),
                     tags=("create" if it["action"] == "create" else "rewrite",))
        for r in plan["refused"]:
            # 2026-10-20 (user report): the whole sentence used to be stacked
            # into the ACTION cell, which is 90 px wide, so every refusal the
            # user saw was cut to `拒绝: D:\Kings` -- and the cut happened to
            # land on the space in the path, which looked like the space was
            # the cause.  Measured: the cell text is 1255 px against a 90 px
            # column; an unspaced path of the same row is 1143 px, i.e. just
            # as cut.  The columns already say what they hold (action / file /
            # why), so a refusal fills all three instead of the narrowest one.
            t.insert("", "end",
                     values=(L("wr_act_refused"), r["path"],
                             _refusal_text(r)),
                     tags=("refused",))
            # The cells still clip when a path or a reason is longer than its
            # column, so the COMPLETE line also goes to the log: it is
            # scrollable and selectable, which the table is not.
            self.log.insert("end", L("wr_refused_row", path=r["path"],
                                     reason=_refusal_text(r)) + "\n")
        t.tag_configure("create", foreground="#0b5cad")
        t.tag_configure("rewrite", foreground=_WARN_FG)
        t.tag_configure("refused", foreground="#777")
        n_backup = sum(1 for it in plan["items"] if it.get("exists"))
        summary = L("wr_summary", n=len(plan["items"]), b=n_backup)
        if plan["refused"]:
            summary += "  |  " + L("wr_refused", n=len(plan["refused"]))
        self.nb.tab(self.tab_write, text=L("tab_write") + "  " + summary)
        self.btn_exec.configure(state="normal")
        self.nb.select(self.tab_write)
        self.log.insert("end", summary + "\n")

    def _execute_write(self):
        plan = self._plan
        if not plan or not plan.get("ok") or self._write_busy:
            return
        files = "\n".join("  " + it["path"] for it in plan["items"])
        n_backup = sum(1 for it in plan["items"] if it.get("exists"))
        if not messagebox.askyesno(
                L("confirm_write_body_title"),
                L("confirm_write_body", n=len(plan["items"]), files=files,
                  b=n_backup), parent=self.root):
            return                      # nothing written at all
        self._write_busy = True
        self.btn_exec.configure(state="disabled")
        self.btn_plan.configure(state="disabled")
        self._set_status("write_running")
        p2, fx, rig = plan.get("p2"), plan.get("fix"), plan.get("rig")

        def worker():
            rep = {"ok": False, "written": [], "verified": [], "backups": [],
                   "restored": [], "generated": [], "note": ""}
            log = lambda m: self.root.after(0, self.log.insert, "end",
                                            m + "\n")

            def rollback_all(why):
                """Undo BOTH channels.  A P2 failure must not leave the
                locomotion family rewritten, so the Fix pass' .lnm set and any
                file it created are restored too -- not just r1's own list."""
                log("FAILED: %s -- restoring every backup" % why)
                restored = W.restore_backups(rep["backups"])
                rep["restored"] = restored
                log("restored %d file(s)" % len(restored))
                self.root.after(0, self._on_write_done, rep, None)

            try:
                # The rig repair runs alone and runs FIRST: it changes the
                # model's bone numbering, and every later pass would be
                # measuring a rig that no longer exists.
                if rig and rig.get("ok"):
                    r0 = W.execute_rig_repair(rig, on_log=log)
                    rep["written"] += r0.get("written", [])
                    rep["verified"] += [{"path": v["path"]}
                                        for v in r0.get("verified", [])]
                    rep["backups"] += r0.get("backups", [])
                    rep["rig"] = True
                    if not r0.get("ok"):
                        rep["note"] = r0.get("note", "")
                        rollback_all(rep["note"])
                        return
                # Fix first: it rewrites the locomotion family that the
                # death/respawn pair is measured against, so the anchor pass
                # must see the corrected stride.
                if fx and fx.get("ok"):
                    # per-run state (like the box model): the option decides
                    # whether NEW clips get boxes; existing ones always
                    # inherit theirs, whatever this says.
                    W.LN.set_gen_boxes(bool(self.want_gen_boxes.get()))
                    try:
                        r1 = W.execute_fix(fx, on_log=log)
                    finally:
                        W.LN.set_gen_boxes(False)
                    rep["written"] += r1.get("written", [])
                    rep["verified"] += [{"path": v["path"]}
                                        for v in r1.get("verified", [])]
                    rep["backups"] += r1.get("backups", [])
                    rep["generated"] += list(r1.get("generated") or [])
                    if not r1.get("ok"):
                        rep["note"] = r1.get("note", "")
                        rollback_all(rep["note"])
                        return
                    # Rush prepend changed the rush frame count: @rush must move
                    # with it even when the general event-write options are
                    # off (the CLI atom channel always syncs it).  With
                    # fix_events on, the same call rewrites all existing event
                    # frames as before; gen_events keeps its create role.
                    _rp = r1.get("rush_prepend") or {}
                    _fx_ev = bool(self.want_fix_events.get())
                    _gen_ev = bool(self.want_gen_events.get())
                    _shift_ev = bool(_rp and _rp.get("event_shift"))
                    if _shift_ev or (_rp and (_fx_ev or _gen_ev)):
                        try:
                            _atom_cli = ""
                            try:
                                _atom_cli = (W.LN._find_atom_cli()
                                             or self._atom_cli_path() or "")
                            except Exception:
                                _atom_cli = self._atom_cli_path() or ""
                            _ev = W.LN.apply_unit_events(
                                fx.get("atom"),
                                fix=True, fix_events=_fx_ev,
                                gen_events=_gen_ev,
                                rush_prepend=_rp if _shift_ev else None,
                                model_bma=r1.get("model_bma") or None,
                                backup=bool(self.want_atom_bak.get()),
                                atom_cli_path=_atom_cli or None)
                            if _ev.get("error"):
                                raise RuntimeError(_ev["error"])
                            rep["event_frames"] = _ev
                            for _blk, _old, _new in _ev.get("rewritten", []):
                                log("event @%s  %s -> %s"
                                    % (_blk, _old, _new))
                            for _blk, _fr in (_ev.get("created", []) or []):
                                log("event @%s  create %.1f"
                                    % (_blk, float(_fr)))
                        except Exception as _exc:
                            rep.setdefault("warnings", []).append(
                                "rush @ event sync: %s" % _exc)
                            log("rush @ event sync failed: %s" % _exc)
                if p2 and p2.get("ok"):
                    r2 = W.execute_write(
                        p2, do_anchor=bool(p2.get("do_anchor")),
                        do_reverse=bool(p2.get("do_reverse")),
                        drop_hold=int(p2.get("drop_hold", 0)),
                        on_log=log)
                    rep["written"] += r2.get("written", [])
                    rep["verified"] += [{"path": v["path"]}
                                        for v in r2.get("verified", [])]
                    rep["backups"] += r2.get("backups", [])
                    rep["generated"] += list(r2.get("generated") or [])
                    if not r2.get("ok"):
                        rep["note"] = r2.get("note", "")
                        rollback_all(rep["note"])
                        return
            except BaseException as exc:
                # BaseException: a SystemExit would otherwise kill the thread
                # and leave _write_busy True with the Execute button dead
                rep["note"] = "%s: %s" % (type(exc).__name__, exc)
                rollback_all(rep["note"])
                return
            rep["ok"] = True
            self.root.after(0, self._on_write_done, rep, None)

        threading.Thread(target=worker, daemon=True).start()

    def _on_write_done(self, rep, error):
        self._write_busy = False
        self.btn_plan.configure(state="normal")
        if error or rep is None:
            self._set_status("write_failed", {"err": error or "?"})
            return
        self._write_rep = rep
        if not rep.get("ok"):
            self._set_status("write_failed",
                             {"err": rep.get("note", "")})
            if rep.get("restored"):
                self.log.insert("end", L("write_restored",
                                          n=len(rep["restored"])) + "\n")
            messagebox.showerror(
                L("write_failed_title"),
                L("write_failed_body", err=rep.get("note", "") or "?"),
                parent=self.root)
            return
        self._set_status("write_done", {"n": len(rep.get("written", [])),
                                        "v": len(rep.get("verified", []))})
        # Record what this write generated so "generate fr" uses the
        # generated-clip formula for declared-path clips too (2026-12-15).
        if self._result is not None and rep.get("generated"):
            _gen = list(getattr(self._result, "generated", None) or [])
            _seen = set(os.path.basename(str(v)).lower() for v in _gen)
            for _g in rep.get("generated"):
                _gb = os.path.basename(str(_g))
                if _gb and _gb.lower() not in _seen:
                    _gen.append(_gb)
                    _seen.add(_gb.lower())
            self._result.generated = _gen
        # An explicit success prompt: the status line alone scrolled out of
        # view once the log grew, so users could not tell whether the write
        # had actually landed.
        messagebox.showinfo(
            L("write_done_title"),
            L("write_done_body", n=len(rep.get("written", [])),
              v=len(rep.get("verified", []))),
            parent=self.root)
        self.btn_exec.configure(state="normal")
        # refresh the read-only view so the user sees the new numbers
        self._plan = None
        if rep.get("rig"):
            # The rig is repaired: the option's verdict is spent, and the
            # family still has to be measured against the new numbering.
            self._rig_ok = False
            self._sync_rig_ui()
            self.log.insert("end", L("hint_rig_done") + "\n")

    def _save_report(self):
        if self._result is None:
            return
        base = os.path.splitext(os.path.basename(
            self._result.request.atom_path))[0] + "_normalize_check.json"
        path = filedialog.asksaveasfilename(
            parent=self.root, title=L("btn_save_report"),
            initialfile=base, defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self._result.to_dict(), f, ensure_ascii=False,
                          indent=1)
        except OSError as exc:
            messagebox.showerror(L("report_failed"),
                                 L("report_failed", err=str(exc)))
            return
        self._set_status("status_writes_zero")
        self.log.insert("end", L("report_saved", path=path) + "\n")

    def _open_folder(self):
        if self._result is None:
            return
        d = os.path.dirname(self._result.request.atom_path)
        try:
            os.startfile(d)  # noqa: S606 - Windows shell open
        except (AttributeError, OSError):
            messagebox.showerror(L("input_error"), d)

    def _set_status(self, key, args=None):
        self._status_key = key
        self._status_args = args or {}
        self.status.configure(text=L(key, **self._status_args))


def main():
    root = tk.Tk()
    BsaNormalizeApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()