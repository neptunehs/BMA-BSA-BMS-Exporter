"""Editable view for one block -- port of ``App/BlockEditorPanel.cs``.

Built in code (not a designer) so a new block kind needs one branch rather than a new
form. All 19 blocks, three panes.

Two behaviours here are contract, not cosmetics:

* a structural edit (``+``/``✕``/delete bonus) routes through Core and then rebuilds
  this pane *and* the tree, because the controls it was triggered from are about to
  change underneath it;
* deleting an ``arena_bonuses`` entry renumbers the survivors through
  ``StructureOps.remove_arena_bonus``, because a numbering gap silently truncates the
  whole list in the engine ( 5.6).
"""

import tkinter as tk
from tkinter import messagebox, ttk

from atomcli.core import structure_ops
from atomcli.core.animation_syntax import AnimationValue
from atomcli.core.numeric import try_parse_int
from atomcli.generated import corpus_data

from . import animation_value_edit, i18n, typed_editors


def spec_section_for(block):
    """Which spec section a block's editor implements (shown in the header)."""
    return {
        "main": "5.9-5.11",
        "animations": "3-4",
        "arena_params": "5",
        "attachments": "9",
        "scripts": "6",
        "prefetch": "8",
        "editor": "7",
    }.get(block, "2")


class BlockEditorPanel(ttk.Frame):
    """Scrollable editor for one block. ``ctx`` supplies the D009 vocabulary so the
    ``script/NAME`` dropdown offers exactly the functions the analyzer will accept."""

    def __init__(self, parent, block, doc, ctx=None, on_changed=None,
                 on_structure_changed=None, on_block_deleted=None, atom_stem=""):
        super().__init__(parent)
        self._block = block
        self._doc = doc
        self._ctx = ctx
        self._on_changed = on_changed or (lambda: None)
        self._on_structure_changed = on_structure_changed or (lambda: None)
        self._on_block_deleted = on_block_deleted or (lambda b: None)
        #: ``demon`` for ``demon.atom`` -- used only to *propose* a missing clip name.
        self._atom_stem = atom_stem or ""
        self._rebuilding = False
        self._pending = []              # commit callbacks, for CommitPending()
        self._script_names = None

        # AutoScroll, the tkinter way: a canvas whose one child is the real body.
        self._canvas = tk.Canvas(self, highlightthickness=0)
        vbar = ttk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        self.body = ttk.Frame(self._canvas, padding=10)
        self._window = self._canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self._canvas.bind("<MouseWheel>", self._on_wheel)

        self.build()

    # ------------------------------------------------------------------ plumbing

    @property
    def block(self):
        """The block this pane is showing (the window uses identity to avoid rebuilds)."""
        return self._block

    def _on_body_configure(self, _event):
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_wheel(self, event):
        self._canvas.yview_scroll(int(-event.delta / 120), "units")

    def commit_pending(self):
        """Flush any in-progress edit back into the document.

        The C# equivalent ends the grid's cell edit; here every editor registers a
        flush callback, so a save or a structural edit sees the typed text even when
        the widget never lost focus.
        """
        for flush in list(self._pending):
            try:
                flush()
            except tk.TclError:      # the widget was rebuilt underneath us
                pass

    def _raise_changed(self):
        self._on_changed()

    def _structure_changed(self):
        """A structural edit invalidated the controls; rebuild the pane, then tell the
        window (which also has to rebuild the tree)."""
        if self._rebuilding:
            return
        self._rebuilding = True
        try:
            # Deferred: the click handler that triggered this is still on the stack and
            # its row is about to be destroyed.
            self.after_idle(self._rebuild_now)
        finally:
            self._rebuilding = False

    def _rebuild_now(self):
        if not self.winfo_exists():
            return
        self.build()
        self._on_structure_changed()

    def apply_language(self):
        """Rebuilding is simpler and safer than tracking every caption: the panel is
        cheap to construct and the document is untouched by a rebuild."""
        self.build()

    # --------------------------------------------------------------------- build

    def build(self):
        for child in self.body.winfo_children():
            child.destroy()
        self._pending = []

        header = ttk.Label(self.body,
                           text="%s   §%s" % (self._block.name,
                                              spec_section_for(self._block.name)),
                           font=("TkDefaultFont", 12, "bold"))
        header.pack(anchor="w", pady=(0, 8))

        if self._block.name in corpus_data.UNREAD_BY_ENGINE:
            ttk.Label(self.body, text=i18n.t("misc.notRead"), foreground="#CC7A00",
                      wraplength=600).pack(anchor="w", pady=(0, 8))

        name = self._block.name
        if name == "main":
            self._build_main()
        elif name == "animations":
            self._build_animations()
        elif name == "arena_params":
            self._build_arena_params()
        elif name == "attachments":
            self._build_attachments()
        else:
            self._build_generic()

        from .structure_bar import StructureBar
        bar = StructureBar(self.body, self._block,
                           on_structure=self._structure_changed,
                           commit_pending=self.commit_pending,
                           on_delete_block=self.delete_current_block)
        bar.pack(anchor="w", pady=(10, 0))

        # Deep panes (arena_params) are mostly rows, so the wheel has to work while the
        # pointer is over a child widget, not only over the bare canvas.
        self._bind_wheel(self.body)

    def _bind_wheel(self, widget):
        widget.bind("<MouseWheel>", self._on_wheel)
        for child in widget.winfo_children():
            self._bind_wheel(child)

    # ---------------------------------------------------------------------- main

    def _build_main(self):
        cls = self._block.scalar("class")
        if cls is not None:
            self._labeled_row("class  ",
                              lambda row: self._registry_combo(cls, parent=row))

        for s in self._block.scalars:
            if s.key != "class":
                self._scalar_row(s)

        model = self._block.block("model")
        if model is not None:
            self._section("model {}  ")
            for s in model.scalars:
                self._scalar_row(s)

    def _registry_combo(self, entry, parent=None):
        """``class=`` over the 17 registry values, annotated with corpus frequency so
        the user can see that e.g. ``hero`` exists in only a few of the files."""
        values = [entry.value]                       # keep an unknown value visible
        for c in corpus_data.CLASS_REGISTRY:
            n = corpus_data.CLASS_COUNTS.get(c, 0)
            values.append("%s    (%s / %s)" % (c, n, corpus_data.FILES))

        box = ttk.Combobox(parent if parent is not None else self.body,
                           values=values, width=34)
        box.set(entry.value)

        def flush(_event=None):
            text = _clean_combo(box.get())
            if entry.value == text:
                return
            entry.value = text
            entry.commit()
            box.set(text)
            self._raise_changed()

        box.bind("<<ComboboxSelected>>", flush)
        box.bind("<Return>", flush)
        box.bind("<FocusOut>", flush)
        self._pending.append(lambda: flush())
        return box

    # ---------------------------------------------------------------- animations

    def _build_animations(self):
        self._section("roles  §3  (%d)" % len(self._block.scalars))
        self._animation_rows(self._block)

        at_blocks = [b for b in self._block.blocks if b.is_at_block]
        if not at_blocks:
            return

        self._section("@-event blocks  §4  (%d)" % len(at_blocks))
        ttk.Label(self.body,
                  text="Trigger frame must be < the clip's frame count, otherwise the "
                       "event provably never fires .",
                  foreground="#666666", wraplength=620).pack(anchor="w", pady=(2, 8))

        for at in at_blocks:
            self._section("%s   (%d)" % (at.name, len(at.scalars)))
            self._event_grid(at)

            # The typed value editor lives under the grid because a ramp preview and a
            # class dropdown do not fit a table cell without a lot of ceremony.
            self._section("值编辑器 / value editor — " + at.name)
            self._typed_value_rows(at)

    def _animation_rows(self, block):
        """Role rows as **two boxes**: clip name + parameters.

        Measured over the 598-file snapshot: 7543 rows carry a ``*.bsa`` clip, 1281 are
        parameter-only chains (``/t:`` 624, ``/fwd:`` 615, ``/mo`` 42) and no row has
        any other shape — so the split is exhaustive, and splitting a row must never
        rewrite it (:func:`atomgui.animation_value_edit.join_value` is the exact
        inverse).
        """
        frame = ttk.Frame(self.body)
        frame.pack(anchor="w", fill="x")

        head = ttk.Frame(frame)
        head.pack(fill="x")
        ttk.Label(head, text=i18n.t("col.key"), width=16).pack(side="left")
        ttk.Label(head, text=i18n.t("col.clip"), width=30).pack(side="left")
        ttk.Label(head, text=i18n.t("col.params"), width=36).pack(side="left")
        ttk.Label(self.body, text=i18n.t("misc.animHint"), foreground="#666666",
                  wraplength=620).pack(anchor="w", pady=(2, 4))

        for s in block.scalars:
            self._animation_row(frame, block, s)

        bar = ttk.Frame(self.body)
        bar.pack(anchor="w", pady=(6, 0))
        ttk.Button(bar, text=i18n.t("btn.fillNames"),
                   command=lambda: self._fill_animation_names(block)).pack(side="left")

    def _animation_row(self, parent, owner, entry):
        clip, params = animation_value_edit.split_value(entry.value)
        row = ttk.Frame(parent)
        row.pack(fill="x")

        key_box = ttk.Entry(row, width=16, font=("Consolas", 9))
        key_box.insert(0, entry.key)
        key_box.pack(side="left")

        clip_box = ttk.Entry(row, width=30, font=("Consolas", 9))
        clip_box.insert(0, clip)
        clip_box.pack(side="left")

        params_box = ttk.Entry(row, width=36, font=("Consolas", 9))
        params_box.insert(0, params)
        params_box.pack(side="left")

        warn = ttk.Label(row, foreground="#B22222")

        def flush(_event=None):
            entry.key = key_box.get().strip()
            entry.value = animation_value_edit.join_value(clip_box.get(),
                                                          params_box.get())
            entry.commit()
            self._raise_changed()
            self._show_animation_warning(entry, warn)

        for widget in (key_box, clip_box, params_box):
            widget.bind("<FocusOut>", flush)
            widget.bind("<Return>", flush)
        self._pending.append(flush)

        ttk.Button(row, text="✕", width=3,
                   command=lambda e=entry, o=owner: self._delete_scalar(o, e)
                   ).pack(side="left", padx=(4, 0))

        self._show_animation_warning(entry, warn)

    @staticmethod
    def _show_animation_warning(entry, label):
        """Inline guideline for a value the engine would misread.

        The historical incident was a *missing slash* (`move.bsafr:18:36`), which passes
        every character check and only the grammar notices.
        """
        text = entry.value.strip()
        if not text:
            label.pack_forget()
            return
        parsed, guideline = AnimationValue.try_parse(text)
        if parsed is not None:
            label.pack_forget()
            return
        label.configure(text=guideline or "")
        label.pack(side="left", padx=(6, 0))

    def _fill_animation_names(self, block):
        """Derive `<atom stem>_<role>.bsa` for rows whose clip name is empty.

        A naming *default*, not a format law (the corpus follows it for 1185/7543
        clip-bearing rows), so every proposal is listed for confirmation, and rows whose
        parameters already reference another clip (`/t:` / `/fwd:` chains, any `.bsa`
        token, `/mo`) are skipped -- adding a name there would change the meaning.
        """
        proposals = []
        for s in block.scalars:
            clip, params = animation_value_edit.split_value(s.value)
            if clip or animation_value_edit.references_other_clip(params):
                continue
            name = animation_value_edit.suggest_clip(self._atom_stem, s.key)
            if name:
                proposals.append((s, name))

        if not proposals:
            messagebox.showinfo(i18n.t("app.title"), i18n.t("misc.fillNamesNone"),
                                parent=self.winfo_toplevel())
            return

        shown = "\n".join("%s → %s" % (s.key, name) for s, name in proposals[:20])
        if len(proposals) > 20:
            shown += "\n… (%d more)" % (len(proposals) - 20)
        if not messagebox.askyesno(i18n.t("app.title"),
                                   i18n.t("ask.fillNames", len(proposals), shown),
                                   parent=self.winfo_toplevel()):
            return

        self.commit_pending()
        for s, name in proposals:
            _clip, params = animation_value_edit.split_value(s.value)
            s.value = animation_value_edit.join_value(name, params)
            s.commit()
        self.build()
        self._raise_changed()

    def _typed_value_rows(self, at):
        """One :class:`EventValueEditor` per event row, bound to the same ScalarEntry
        the grid edits, so both views stay in sync through the entry itself."""
        panel = ttk.Frame(self.body)
        panel.pack(anchor="w")

        from .event_value_editor import EventValueEditor
        for e in at.scalars:
            label = e.key
            row = ttk.Frame(panel)
            row.pack(anchor="w", pady=1)
            ttk.Label(row, text=label.ljust(12, " "), width=16, anchor="e",
                      font=("Consolas", 9), foreground="#666666").pack(side="left")
            editor = EventValueEditor(row, e, self._raise_changed, self._script_function_names)
            editor.pack(side="left")

    def _script_function_names(self):
        """Lua function names for the ``script/NAME`` dropdown, reusing the D009
        vocabulary so the two features agree on what exists."""
        if self._script_names is None:
            fns = getattr(self._ctx, "lua_functions", None) or set()
            self._script_names = sorted(fns)
        return self._script_names

    def _event_grid(self, at):
        """Rows are ``(frame ?label)`` keys. The ``?`` split is the spec grammar
        (4.2): the key is ``FLOAT [ '?' ACTION ]``, never a bare float."""
        frame = ttk.Frame(self.body)
        frame.pack(anchor="w", fill="x")

        head = ttk.Frame(frame)
        head.pack(fill="x")
        for text, width in ((i18n.t("col.key"), 16), (i18n.t("col.frame"), 8),
                            (i18n.t("col.label"), 14), (i18n.t("col.value"), 26)):
            ttk.Label(head, text=text, width=width).pack(side="left")

        for e in at.scalars:
            row = ttk.Frame(frame)
            row.pack(fill="x")
            state = _key_parts(e.key)

            ttk.Label(row, text=e.key, width=16, font=("Consolas", 9)).pack(side="left")

            frame_box = ttk.Entry(row, width=8, font=("Consolas", 9))
            frame_box.insert(0, state[0])
            frame_box.pack(side="left")

            label_box = ttk.Combobox(row, width=14, values=list(corpus_data.ACTION_LABELS))
            label_box.set(state[1])
            label_box.pack(side="left")

            value_box = ttk.Entry(row, width=26, font=("Consolas", 9))
            value_box.insert(0, e.value)
            value_box.pack(side="left")

            def apply(_event=None, entry=e, fb=frame_box, lb=label_box, vb=value_box):
                self._apply_event_row(entry, fb.get(), lb.get(), vb.get())

            for widget in (frame_box, label_box, value_box):
                widget.bind("<FocusOut>", apply)
                widget.bind("<Return>", apply)
            label_box.bind("<<ComboboxSelected>>", apply)
            self._pending.append(lambda a=apply: a())

            ttk.Button(row, text="✕", width=3,
                       command=lambda entry=e, owner=at: self._delete_scalar(owner, entry)
                       ).pack(side="left", padx=(4, 0))

    @staticmethod
    def _apply_event_row(entry, frame_text, label_text, value_text):
        """Recombine Frame + Label into ``Key`` and commit ("""
        frame_text = frame_text.strip()
        label_text = label_text.strip()
        entry.key = frame_text + "?" + label_text if label_text else frame_text
        entry.value = value_text
        entry.commit()

    # -------------------------------------------------------------- arena_params

    def _build_arena_params(self):
        attacks = self._block.scalar("attacks")
        if attacks is not None:
            self._labeled_row("attacks    (comma list of sibling block names)",
                              lambda row: self._scalar_editor(attacks, parent=row))

        self._section("attacks  (%d)" % len(self._block.blocks))

        for atk in self._block.blocks:
            group = ttk.LabelFrame(self.body, text=atk.name, padding=6)
            group.pack(anchor="w", fill="x", pady=(4, 4))

            cls = atk.scalar("class")
            if cls is not None:
                self._labeled_row(
                    "class  ",
                    lambda row, e=cls: self._fixed_combo(
                        e, corpus_data.ATTACK_CLASS_REGISTRY, parent=row),
                    parent=group)

            for s in atk.scalars:
                if s.key != "class":
                    self._scalar_row(s, parent=group)

            for sub in atk.blocks:
                self._small_header("%s {}  (%d)" % (sub.name, len(sub.scalars)), parent=group)
                if sub.name in ("damage", "resistances"):
                    # Types come from a global engine table, not the file; only the five
                    # that ship are offered.
                    self._scalar_grid(sub.scalars, parent=group,
                                      allowed=corpus_data.DAMAGE_TYPES)
                elif sub.name == "arena_bonuses":
                    self._bonus_grid(sub, parent=group)
                else:
                    for s in sub.scalars:
                        self._scalar_row(s, parent=group)

    def _bonus_grid(self, arena_bonuses, parent):
        """``arena_bonuses/N``: numbering must stay contiguous from 1, so
        deleting one renumbers the survivors instead of leaving a gap that silently
        truncates the list."""
        panel = ttk.Frame(parent)
        panel.pack(anchor="w", fill="x")

        for n in arena_bonuses.blocks:
            gb = ttk.LabelFrame(panel, text="#" + n.name, padding=4)
            gb.pack(side="left", anchor="n", padx=(0, 6), pady=2)

            for s in n.scalars:
                if s.key == "logbits":
                    self._labeled_row(
                        "logbits ",
                        lambda row, e=s: self._fixed_combo(
                            e, corpus_data.LOGBITS_VALUES, parent=row),
                        parent=gb, label_width=14)
                else:
                    self._scalar_row(s, parent=gb)

            ttk.Button(gb, text=i18n.t("btn.delBlock"),
                       command=lambda b=n: self._delete_bonus(arena_bonuses, b)
                       ).pack(anchor="w", pady=(6, 0))

    def _delete_bonus(self, arena_bonuses, bonus):
        """The confirmation states the renumbering, because "delete #2" silently
        turning #3 into #2 is not what a user expects without being told."""
        self.commit_pending()
        if not messagebox.askyesno(i18n.t("app.title"),
                                   i18n.t("ask.delBonus", bonus.name),
                                   icon="warning", parent=self.winfo_toplevel()):
            return
        if not structure_ops.remove_arena_bonus(arena_bonuses, bonus):
            return
        self._raise_changed()
        self._structure_changed()

    # -------------------------------------------------------------- attachments

    def _build_attachments(self):
        zeros = self._block.blocks_of("0")
        ones = self._block.blocks_of("1")

        self._section("0 groups — attach_point_bone_c    (%d, corpus %d)"
                      % (len(zeros), corpus_data.ATTACH_ZERO_BLOCKS))
        for z in zeros:
            self._attach_group(z)

        self._section("1 groups — attach_point_atom_c    (%d, corpus %d)"
                      % (len(ones), corpus_data.ATTACH_ONE_BLOCKS))
        for o in ones:
            self._attach_group(o)

        ttk.Label(self.body,
                  text="Order does not matter: 0 and 1 blocks are additive containers, "
                       "and %d official files interleave them ."
                       % corpus_data.ATTACH_ORDER_VIOLATIONS,
                  foreground="#666666", wraplength=620).pack(anchor="w", pady=(8, 0))

    def _attach_group(self, g):
        group = ttk.LabelFrame(self.body, text=g.name + " {}", padding=6)
        group.pack(anchor="w", fill="x", pady=(4, 4))

        for s in g.scalars:
            if s.key == "slot":
                self._slot_editor(s, parent=group)
            else:
                # Typed editor when the key has real structure; plain text
                # otherwise. Unknown keys are always preserved as text.
                row = ttk.Frame(group)
                row.pack(anchor="w", fill="x", pady=1)
                self._key_label(s, parent=row)
                if typed_editors.is_typed(s):
                    editor = typed_editors.build_editor(row, s, self._raise_changed)
                else:
                    editor = self._scalar_editor(s, parent=row)
                editor.pack(side="left")

        for child in g.blocks:
            self._small_header(child.name + " {}", parent=group)
            self._scalar_grid(child.scalars, parent=group)

    def _slot_editor(self, s, parent):
        """``slot=`` is an int clamped 0..8 by the engine. Out-of-range input is
        rejected here rather than silently clamped, because clamping would discard the
        intent ("""
        n = try_parse_int(s.value)
        if n is None:
            n = 0
        n = max(0, min(8, n))

        def make(row):
            var = tk.StringVar(value=str(n))
            spin = ttk.Spinbox(row, from_=0, to=8, width=7, textvariable=var)

            def flush(_event=None):
                got = try_parse_int(var.get())
                if got is None or got < 0 or got > 8:
                    var.set(str(n))
                    return
                text = str(got)
                if s.value == text:
                    return
                s.value = text
                s.commit()
                self._raise_changed()

            spin.bind("<FocusOut>", flush)
            spin.bind("<Return>", flush)
            self._pending.append(lambda: flush())
            return spin

        self._labeled_row("slot", make, parent=parent, label_width=14,
                          trailing="0..8")

    # ------------------------------------------------------------------- generic

    def _build_generic(self):
        scalars = list(self._block.scalars)
        if not scalars and not self._block.blocks:
            ttk.Label(self.body, text=i18n.t("misc.empty"),
                      foreground="gray").pack(anchor="w")
            return

        if scalars:
            self._section("keys (%d)" % len(scalars))
            self._scalar_grid(scalars, owner=self._block)

        for sub in self._block.blocks:
            group = ttk.LabelFrame(self.body, text=sub.name + " {}", padding=6)
            group.pack(anchor="w", fill="x", pady=(4, 4))
            for s in sub.scalars:
                self._scalar_row(s, parent=group)
            for deep in sub.blocks:
                self._small_header(deep.name + " {}", parent=group)
                for s in deep.scalars:
                    self._scalar_row(s, parent=group)

    # --------------------------------------------------------------- kv controls

    def _scalar_grid(self, scalars, parent=None, owner=None, allowed=None):
        """Two-column editable list bound straight to the ScalarEntry objects. Edits
        write back to the owning line, preserving indentation and any trailing comment.
        A per-row delete button appears when an owner block is supplied."""
        parent = parent if parent is not None else self.body
        frame = ttk.Frame(parent)
        frame.pack(anchor="w", fill="x")

        head = ttk.Frame(frame)
        head.pack(fill="x")
        ttk.Label(head, text=i18n.t("col.key"), width=26).pack(side="left")
        ttk.Label(head, text=i18n.t("col.value"), width=40).pack(side="left")

        for s in list(scalars):
            row = ttk.Frame(frame)
            row.pack(fill="x")

            key_box = ttk.Entry(row, width=26, font=("Consolas", 9))
            key_box.insert(0, s.key)
            key_box.pack(side="left")

            def flush_key(_event=None, entry=s, widget=key_box):
                text = widget.get()
                if entry.key == text:
                    return
                entry.key = text
                entry.commit()
                self._raise_changed()

            key_box.bind("<FocusOut>", flush_key)
            key_box.bind("<Return>", flush_key)
            self._pending.append(lambda f=flush_key: f())

            value_box = ttk.Entry(row, width=40, font=("Consolas", 9))
            value_box.insert(0, s.value)
            value_box.pack(side="left")

            def flush_value(_event=None, entry=s, widget=value_box):
                text = widget.get()
                if entry.value == text:
                    return
                entry.value = text
                entry.commit()
                self._raise_changed()

            value_box.bind("<FocusOut>", flush_value)
            value_box.bind("<Return>", flush_value)
            self._pending.append(lambda f=flush_value: f())

            if allowed is not None and s.key not in allowed:
                # A key outside the five shipping damage types is called out rather
                # than silently accepted.
                ttk.Label(row, text="⚠", foreground="#CC7A00").pack(side="left", padx=4)

            if owner is not None:
                ttk.Button(row, text="✕", width=3,
                           command=lambda entry=s, o=owner: self._delete_scalar(o, entry)
                           ).pack(side="left", padx=(4, 0))
        return frame

    def delete_current_block(self):
        """Delete the block this pane is showing ( "Deleting a block").

        Refuses ``main``: ``D003`` only inspects an *existing* ``main``, so removing it
        would leave an atom the engine cannot construct with **no diagnostic at all**.
        """
        from .structure_bar import delete_refusal

        block = self._block
        refusal = delete_refusal(block)
        if refusal is not None:
            messagebox.showwarning(i18n.t("err.title"), refusal,
                                   parent=self.winfo_toplevel())
            return

        self.commit_pending()
        if not messagebox.askyesno(i18n.t("app.title"), i18n.t("ask.delBlock", block.name),
                                   icon="warning", parent=self.winfo_toplevel()):
            return

        holder = block.parent
        removed = (holder.remove_block(block) if holder is not None
                   else block.remove_block(block))
        if not removed:
            # No locatable closing brace: refuse, do not half-remove.
            messagebox.showwarning(i18n.t("err.title"), i18n.t("err.noCloseBrace"),
                                   parent=self.winfo_toplevel())
            return

        self._on_block_deleted(block)

    def _delete_scalar(self, owner, entry):
        """Delete a ``key=value`` row after confirmation."""
        self.commit_pending()
        if not messagebox.askyesno(i18n.t("app.title"),
                                   i18n.t("ask.delKey", entry.key + "=" + entry.value),
                                   icon="warning", parent=self.winfo_toplevel()):
            return
        if not owner.remove_scalar(entry):
            return
        self._raise_changed()
        self._structure_changed()

    def _key_label(self, s, parent=None):
        """The key label, dimmed when the key ships but has no identified reader
        ("""
        parent = parent if parent is not None else self.body
        text = s.key if len(s.key) <= 22 else s.key[:22]
        foreground = "#666666" if s.key in corpus_data.KEYS_WITH_NO_READER else "black"
        label = ttk.Label(parent, text=text, width=24, anchor="w",
                          font=("Consolas", 9), foreground=foreground)
        label.pack(side="left")
        return label

    def _scalar_row(self, s, parent=None):
        parent = parent if parent is not None else self.body
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", pady=1)
        self._key_label(s, parent=row)
        self._scalar_editor(s, parent=row).pack(side="left")
        return row

    def _scalar_editor(self, s, parent=None):
        parent = parent if parent is not None else self.body
        box = ttk.Entry(parent, width=40, font=("Consolas", 9))
        box.insert(0, s.value)

        def flush(_event=None):
            text = box.get()
            if s.value == text:
                return
            s.value = text
            s.commit()
            self._raise_changed()

        box.bind("<FocusOut>", flush)
        box.bind("<Return>", flush)
        self._pending.append(flush)
        return box

    def _fixed_combo(self, s, allowed, parent=None):
        """Dropdown restricted to a closed set the spec enumerates. The file's own
        value is kept as a choice so an unrecognised value stays visible instead of
        being silently rewritten."""
        parent = parent if parent is not None else self.body
        values = [s.value] + [a for a in allowed if a != s.value]
        box = ttk.Combobox(parent, values=values, width=24)
        box.set(s.value)

        def flush(_event=None):
            text = _clean_combo(box.get())
            if s.value == text:
                return
            s.value = text
            s.commit()
            self._raise_changed()

        box.bind("<<ComboboxSelected>>", flush)
        box.bind("<Return>", flush)
        box.bind("<FocusOut>", flush)
        self._pending.append(lambda: flush())
        return box

    # ---------------------------------------------------------------- factories

    def _section(self, text):
        ttk.Label(self.body, text=text,
                  font=("TkDefaultFont", 10, "bold")).pack(anchor="w", pady=(10, 4))

    @staticmethod
    def _small_header(text, parent):
        ttk.Label(parent, text=text, font=("TkDefaultFont", 9, "bold")).pack(
            anchor="w", pady=(4, 2))

    def _labeled_row(self, label, make, parent=None, label_width=34, trailing=None):
        """Label + editor row. ``make`` receives the row, so the editor is created
        inside the container it will actually live in."""
        row = ttk.Frame(parent if parent is not None else self.body)
        row.pack(anchor="w", fill="x", pady=1)
        ttk.Label(row, text=label, width=label_width, anchor="w").pack(side="left")
        editor = make(row)
        if editor is not None:
            editor.pack(side="left")
        if trailing:
            ttk.Label(row, text=trailing, foreground="#666666").pack(
                side="left", padx=(8, 0))
        return row


def _key_parts(key):
    """``FLOAT [ '?' ACTION ]`` -> ``(frame, label)`` ("""
    q = key.find("?")
    if q >= 0:
        return key[:q], key[q + 1:]
    return key, ""


def _clean_combo(text):
    """Drop the ``    (n / 3196)`` frequency annotation a dropdown row carries."""
    if not text:
        return ""
    i = text.find("    (")
    return (text[:i] if i > 0 else text).strip()
