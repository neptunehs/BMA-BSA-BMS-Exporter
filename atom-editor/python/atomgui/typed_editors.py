"""Typed editors for keys whose values have real structure -- port of
``App/TypedEditors.cs``.

Every vector editor here is **N-generic**: it preserves whatever component count the
file already has. That is not a stylistic choice. Measured over the corpus, ``trans`` is
7 floats in 7988 lines and **4 floats in 7177**, and ``frame`` is a bare value in 4333
of its 12369 lines. An editor that normalised arity would silently rewrite legal
content into a different shape -- which is exactly what the arity guard in
``SlashVector.try_set_component`` exists to prevent.
"""

import tkinter as tk
from tkinter import ttk

from atomcli.core.numeric import try_parse_int
from atomcli.core.value_syntax import (BOOLEAN_FALSE_LITERALS,
                                       BOOLEAN_TRUE_LITERALS, SlashVector,
                                       flag_bit_for, is_boolean_literal,
                                       layout_for)

#: The keys that get a typed editor; everything else stays a plain text box.
VECTOR_KEYS = ("coord", "trans", "key")
PAIR_KEYS = ("frame", "time")
INT_RANGES = {"logic_state": (0, 6), "surface": (0, 255)}
FLAG_KEYS = ("compass", "bboxtop", "nopscale", "restart", "iina")

_ABSENT = "(未设置 / absent)"


def build_editor(parent, entry, on_changed):
    """The right editor for ``entry``, or ``None`` for a key with no special shape."""
    key = entry.key
    if key in VECTOR_KEYS:
        return _vector_row(parent, entry, on_changed)
    if key in PAIR_KEYS:
        return _pair_row(parent, entry, on_changed)
    if key in INT_RANGES:
        lo, hi = INT_RANGES[key]
        return _int_row(parent, entry, lo, hi, on_changed)
    if key in FLAG_KEYS:
        return _boolean_row(parent, entry, on_changed)
    return None


def is_typed(entry):
    """True when :func:`build_editor` would return an editor for this key.

    Callers need this *before* building the row, because the editor has to be created
    inside the row it will live in.
    """
    key = entry.key
    return (key in VECTOR_KEYS or key in PAIR_KEYS or key in INT_RANGES
            or key in FLAG_KEYS)


def _commit(entry, text, on_changed):
    """Write only on a real change, then let the window re-validate."""
    if entry.value == text:
        return
    entry.value = text
    entry.commit()
    on_changed()


# ------------------------------------------------------------------ boolean row

def _boolean_row(parent, entry, on_changed):
    """Dropdown over the engine's boolean literals, annotated with the flag bit.

    The bit annotation is what makes the value traceable to ``+0x28``; without it the
    literal set looks arbitrary. The current value is kept even when unrecognised --
    the editor never rewrites the file to fix a value behind the user's back -- and the
    fact that the engine will read it as FALSE is stated instead.
    """
    row = ttk.Frame(parent)

    values = [_ABSENT]
    values += [t + "  → true" for t in BOOLEAN_TRUE_LITERALS]
    values += [f + "  → false" for f in BOOLEAN_FALSE_LITERALS]

    box = ttk.Combobox(row, values=values, width=20)
    box.set(entry.value.strip())
    box.pack(side="left")

    def on_pick(_event=None):
        v = _clean(box.get())
        if v == _ABSENT:
            v = ""
        _commit(entry, v, on_changed)
        box.set(v)
        _refresh_warning()

    box.bind("<<ComboboxSelected>>", on_pick)
    box.bind("<Return>", on_pick)
    box.bind("<FocusOut>", on_pick)

    bit = flag_bit_for(entry.key)
    if bit is not None:
        ttk.Label(row, text="+0x28 " + bit, foreground="#666666").pack(
            side="left", padx=(8, 0))

    warn = ttk.Label(row, foreground="#B22222",
                     text="引擎会当作 FALSE / engine treats this as FALSE")

    def _refresh_warning():
        text = entry.value.strip()
        shown = len(text) > 0 and not is_boolean_literal(text)
        if shown and not warn.winfo_ismapped():
            warn.pack(side="left", padx=(8, 0))
        elif not shown and warn.winfo_ismapped():
            warn.pack_forget()

    _refresh_warning()
    return row


def _clean(item):
    """Strip the ``→ true`` / ``→ false`` annotation a dropdown row carries."""
    if item is None:
        return ""
    i = item.find("  →")
    return (item if i < 0 else item[:i]).strip()


# ------------------------------------------------------------------- vector row

def _vector_row(parent, entry, on_changed):
    """One box per '/' component, plus +/- to change the count *explicitly*."""
    row = ttk.Frame(parent)
    vec = SlashVector.parse(entry.value)

    # trans/coord have exactly two legal layouts; anything else the engine discards
    # so say so rather than showing blank headers.
    layout = layout_for(vec.count)
    engine_accepts = layout is not None

    for i in range(vec.count):
        if layout is not None:
            ttk.Label(row, text=layout[i], foreground="#666666").pack(
                side="left", padx=(0, 2))
        tb = ttk.Entry(row, width=10, font=("Consolas", 9))
        tb.insert(0, vec.parts[i])
        tb.pack(side="left")

        def flush(_event=None, idx=i, widget=tb, vector=vec):
            # A non-numeric component is legal in the file (key's AARRGGBB), so it is
            # accepted; only the arity is protected.
            vector.try_set_component(idx, widget.get())
            _commit(entry, str(vector), on_changed)

        tb.bind("<FocusOut>", flush)
        tb.bind("<Return>", flush)

    # +/- change the count in the *value* only; like the C# original the row keeps its
    # boxes until the pane is rebuilt, so the user never loses the cursor mid-edit.
    def add():
        vec.add_component("0")
        _commit(entry, str(vec), on_changed)

    def remove():
        if vec.count <= 1:
            return                      # never reduce to an empty value
        vec.remove_component(vec.count - 1)
        _commit(entry, str(vec), on_changed)

    ttk.Button(row, text="+", width=3, command=add).pack(side="left", padx=(4, 0))
    ttk.Button(row, text="−", width=3, command=remove).pack(side="left", padx=(2, 0))

    if not engine_accepts:
        ttk.Label(
            row, foreground="#B22222",
            text=f"{vec.count} 分量不是 4 或 7 —— 引擎会静默丢弃 / engine discards this",
        ).pack(side="left", padx=(8, 0))
    return row


# --------------------------------------------------------------------- pair row

def _pair_row(parent, entry, on_changed):
    """A/B with B optional -- ``frame``'s ``+0x0C`` defaults to 10000.0 ("to the end"),
    which is why a bare ``frame=0.01`` is the idiomatic form."""
    row = ttk.Frame(parent)
    vec = SlashVector.parse(entry.value)
    had_two = vec.count > 1

    a = ttk.Entry(row, width=12, font=("Consolas", 9))
    a.insert(0, vec.parts[0] if vec.count > 0 else "")
    b = ttk.Entry(row, width=12, font=("Consolas", 9))
    b.insert(0, vec.parts[1] if vec.count > 1 else "")

    def flush(_event=None):
        rebuilt = SlashVector()
        rebuilt.parts.append(a.get().strip())
        if had_two or b.get().strip():
            rebuilt.parts.append(b.get().strip())
        _commit(entry, str(rebuilt), on_changed)

    for widget in (a, b):
        widget.bind("<FocusOut>", flush)
        widget.bind("<Return>", flush)

    a.pack(side="left")
    ttk.Label(row, text="/").pack(side="left", padx=4)
    b.pack(side="left")
    if entry.key == "frame":
        ttk.Label(row, foreground="#666666",
                  text="(B 省略 = 播到结尾 10000 / B omitted = play to end)").pack(
            side="left", padx=(8, 0))
    return row


# ---------------------------------------------------------------------- int row

def _int_row(parent, entry, lo, hi, on_changed):
    """Engine-clamped integer. Out-of-range input is rejected here rather than silently
    clamped, because clamping would discard the intent ("""
    row = ttk.Frame(parent)
    n = try_parse_int(entry.value)
    if n is None:
        n = lo
    n = max(lo, min(hi, n))

    var = tk.StringVar(value=str(n))
    spin = ttk.Spinbox(row, from_=lo, to=hi, width=7, textvariable=var)
    spin.pack(side="left")

    def flush(_event=None):
        got = try_parse_int(var.get())
        if got is None or got < lo or got > hi:
            var.set(str(n))
            return
        _commit(entry, str(got), on_changed)

    spin.bind("<FocusOut>", flush)
    spin.bind("<Return>", flush)
    ttk.Label(row, text=f"{lo}..{hi}", foreground="#666666").pack(
        side="left", padx=(8, 0))
    return row
