"""The ``@``-event value editor and the alpha-ramp preview -- port of
``App/EventValueEditor.cs`` ( 4.4).

Two things here are deliberately the way they are:

* ``color`` gets **no** dropdown. The colour name -> id registry was never located, so a
  list would be invented format knowledge. It stays free text and says so.
* the ramp is a *preview*. The engine computes
  ``value = TARGET + (START - TARGET) * k`` with ``k`` running 1 -> 0, so the curve
  starts at the model's **current** alpha, which does not exist at edit time. It is
  drawn from a stated assumption and **nothing here is ever written to the file**.
"""

import tkinter as tk
from tkinter import ttk

from atomcli.core.value_syntax import (EVENT_ALPHA, EVENT_CAM, EVENT_COLOR,
                                       EVENT_SCALE, EVENT_SCRIPT, AlphaRamp,
                                       EventValue)

#: The classes the engine's event handler actually implements; "" is "(none)".
CLASSES = ("", "alpha", "scale", "color", "script", "cam")
_CLASS_LABELS = ["(无 / none)", "alpha", "scale", "color", "script", "cam"]


def _fmt(value, places):
    """.NET ``0.#`` / ``0.###`` number formatting (no trailing zeros)."""
    text = ("%." + "0" * places + "f") % value
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _clamp01(v):
    return 0.0 if v < 0 else (1.0 if v > 1 else v)


class AlphaRampView(tk.Canvas):
    """Draws the ramp the way the engine computes it (ASM 485-500)."""

    HEIGHT = 54
    WIDTH = 300

    def __init__(self, parent):
        super().__init__(parent, width=self.WIDTH, height=self.HEIGHT, bg="white",
                         highlightthickness=1, highlightbackground="#c0c0c0")
        self._ramp = None

    def set_ramp(self, ramp):
        """The ramp to draw, or ``None`` to show the "not an alpha value" note."""
        self._ramp = ramp
        self.redraw()

    def redraw(self):
        self.delete("all")
        if self._ramp is None:
            self.create_text(4, 4, anchor="nw", fill="gray",
                             text="(不是 alpha 渐变 / not an alpha ramp)")
            return

        r = self._ramp
        pad_l, pad_t, pad_b = 4, 4, 16
        w = max(1, self.WIDTH - pad_l - 4)
        h = max(1, self.HEIGHT - pad_t - pad_b)

        # Plot value(k) for k running 1 -> 0, so the LEFT edge is START and the RIGHT
        # edge is TARGET. That direction is the whole point: it is what makes alpha/1/B
        # read as "fades in" rather than "rises".
        points = []
        for i in range(w):
            k = 1.0 - float(i) / (1 if w - 1 == 0 else w - 1)
            v = _clamp01(r.value_at(k))
            points.extend((pad_l + i, pad_t + (1.0 - v) * h))
        if len(points) >= 4:
            self.create_line(*points, fill="#1565C0", width=2)

        # Mark the start endpoint so the direction is unambiguous.
        y = pad_t + (1.0 - _clamp01(r.start)) * h
        self.create_oval(pad_l - 4, y - 2, pad_l, y + 2, fill="#C62828", outline="")

        direction = "淡入 FADE IN ▶" if r.fades_in else "◀ 淡出 FADE OUT"
        d = r.duration_seconds
        dur = ("  %s s" % _fmt(d, 3)) if d is not None else \
            "  (速率 ≤ 0：引擎不推进 / rate <= 0: engine does not advance)"
        self.create_text(pad_l, self.HEIGHT - pad_b + 2, anchor="nw", fill="black",
                         text=direction + dur)
        self.create_text(pad_l + 132, self.HEIGHT - pad_b + 2, anchor="nw", fill="gray",
                         font=("TkDefaultFont", 7),
                         text=("start=运行时的当前值(预览假设 %s)  target=%s"
                               % (_fmt(r.start, 1), _fmt(r.target, 3))))


class EventValueEditor(ttk.Frame):
    """The typed value control for one ``@``-event row: a class dropdown plus the
    arguments that class actually takes ( 4.4)."""

    def __init__(self, parent, entry, on_changed, script_names):
        super().__init__(parent)
        self._entry = entry
        self._on_changed = on_changed
        self._script_names = script_names        # callable -> list[str]
        self._arg_widgets = []                   # (kind, widget), in argument order

        self._class = ttk.Combobox(self, values=_CLASS_LABELS, width=12,
                                   state="readonly")
        self._class.pack(side="left")
        self._class.bind("<<ComboboxSelected>>", lambda _e: self.class_changed())

        self._args = ttk.Frame(self)
        self._args.pack(side="left", padx=(4, 0))

        self._ramp = AlphaRampView(self)
        self._ramp.pack(side="left", padx=(8, 0))

        self.rebuild()

    # ------------------------------------------------------------------ rebuild

    def class_changed(self):
        """The user picked a different class: put it into the value, then re-lay the
        arguments for it.

        This is a deliberate fix over the C# original, which re-parsed the *value* in
        ``Rebuild`` and assigned the dropdown from it -- so picking ``alpha`` snapped
        straight back to the value's old class and the class could never be changed from
        the GUI (``App/EventValueEditor.cs``: the ``SelectedIndexChanged`` handler calls
        ``Rebuild``, which sets ``_class.SelectedIndex`` from ``EventValue.Parse``).
        Choosing a class is the whole purpose of the control, so here the pick wins and
        the existing argument list is kept.
        """
        index = self._class.current()
        cls = CLASSES[index] if index >= 0 else ""
        old = EventValue.parse(self._entry.value)

        if len(cls) == 0:
            new_text = ""
        else:
            new_text = "/".join([cls] + list(old.args))

        if self._entry.value != new_text:
            self._entry.value = new_text
            self._entry.commit()
            self._on_changed()
        self.rebuild()

    def rebuild(self):
        cur = EventValue.parse(self._entry.value)
        for child in self._args.winfo_children():
            child.destroy()
        self._arg_widgets = []

        # Keep the written class if we do not model it, so an unknown action is not lost.
        idx = CLASSES.index(cur.klass) if cur.klass in CLASSES else 0
        self._class.current(idx)

        if cur.action in (EVENT_ALPHA, EVENT_SCALE):
            self._add_arg("A", 0)
            self._add_arg("B", 1)
        elif cur.action == EVENT_COLOR:
            self._add_arg("颜色名 / colour name", 0)
            self._add_arg("B", 1)
            ttk.Label(self._args, foreground="#CC7A00",
                      text="(词表未知，表未定位 / vocabulary UNKNOWN, table not "
                           "located)").pack(side="left", padx=(8, 0))
        elif cur.action == EVENT_SCRIPT:
            cb = ttk.Combobox(self._args, width=28, values=list(self._script_names()))
            cb.set(cur.args[0] if cur.args else "")
            cb.bind("<FocusOut>", lambda _e: self.commit())
            cb.bind("<Return>", lambda _e: self.commit())
            ttk.Label(self._args, text="NAME").pack(side="left", padx=(0, 4))
            cb.pack(side="left")
            self._arg_widgets.append(("combo", cb))
        elif cur.action == EVENT_CAM:
            ttk.Label(self._args, foreground="#666666",
                      text="(cam 无负载 / cam carries no payload)").pack(
                side="left", padx=(4, 0))

        self._update_ramp(cur)

    def _add_arg(self, label, index):
        cur = EventValue.parse(self._entry.value)
        text = cur.args[index] if index < len(cur.args) else ""
        tb = ttk.Entry(self._args, width=11, font=("Consolas", 9))
        tb.insert(0, text)
        tb.bind("<FocusOut>", lambda _e: self.commit())
        tb.bind("<Return>", lambda _e: self.commit())
        ttk.Label(self._args, text=label).pack(side="left", padx=(0, 4))
        tb.pack(side="left")
        self._arg_widgets.append(("entry", tb))

    # ------------------------------------------------------------------- commit

    def commit(self, override_first=None):
        """Reassemble the value from the controls, preserving any unknown tail."""
        old = EventValue.parse(self._entry.value)
        cls = CLASSES[self._class.current()] if self._class.current() >= 0 else ""
        if len(cls) == 0:
            # "(none)" clears the value.
            if len(self._entry.value) == 0:
                return
            self._entry.value = ""
            self._entry.commit()
            self._on_changed()
            self._update_ramp(EventValue.parse(""))
            return

        parts = [cls]
        for kind, widget in self._arg_widgets:
            if kind == "combo":
                parts.append(override_first if override_first is not None
                             else widget.get())
            else:
                parts.append(widget.get())

        # An argument the editor does not model must survive untouched.
        for i in range(len(parts), len(old.args)):
            parts.append(old.args[i])

        text = "/".join(parts)
        if self._entry.value == text:
            return
        self._entry.value = text
        self._entry.commit()
        self._on_changed()
        self._update_ramp(EventValue.parse(text))

    def _update_ramp(self, cur):
        if cur.action != EVENT_ALPHA:
            self._ramp.set_ramp(None)
            return
        target = cur.arg(0)
        if target is None:
            self._ramp.set_ramp(None)
            return
        # Preview-only assumption: a fade in starts transparent, a fade out starts
        # opaque. Never written to the file.
        assumed_start = 0.0 if target >= 1.0 else 1.0
        rate = cur.arg(1)
        self._ramp.set_ramp(AlphaRamp(assumed_start, target, 0.0 if rate is None else rate))
