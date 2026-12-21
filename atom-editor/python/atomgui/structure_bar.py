"""The add/delete affordances shown at the top of every block pane -- port of
``App/StructureBar.cs``.

Every action here routes through ``StructureOps`` for validation, because the grammar
is unforgiving in ways the user cannot see: a value containing ``#`` or ``//`` is
silently truncated on the next read, and a missing ``arena_bonuses`` number silently
truncates the whole list. The bar therefore refuses illegal input up front
instead of writing it and hoping a diagnostic catches it.
"""

import tkinter as tk
from tkinter import messagebox, ttk

from atomcli.core import structure_ops
from atomcli.core.nodes import BlockNode

from . import i18n


class PromptDialog(tk.Toplevel):
    """Minimal two-field input dialog, built in code so it can host a combo box of
    suggestions for the key without a second class per case."""

    def __init__(self, parent, title, key_label, value_label, suggestions=None):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.result = None

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=key_label).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self._key = ttk.Combobox(frame, width=34)
        if suggestions:
            self._key.configure(values=list(suggestions))
        self._key.grid(row=0, column=1, sticky="ew")

        self._value = None
        if value_label:
            ttk.Label(frame, text=value_label).grid(row=1, column=0, sticky="w",
                                                    pady=(6, 0), padx=(0, 8))
            self._value = ttk.Entry(frame, width=34, font=("Consolas", 9))
            self._value.grid(row=1, column=1, sticky="ew", pady=(6, 0))

        buttons = ttk.Frame(self, padding=(10, 0, 10, 10))
        buttons.pack(fill="x")
        ttk.Button(buttons, text=i18n.t("btn.cancel"),
                   command=self._cancel).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="OK", command=self._ok).pack(side="right")

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._cancel())
        self._key.focus_set()
        self.grab_set()

    @property
    def key(self):
        return self._key.get()

    @property
    def value(self):
        return self._value.get() if self._value is not None else ""

    def _ok(self):
        self.result = (self.key, self.value)
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()

    def show(self):
        self.wait_window(self)
        return self.result


class StructureBar(ttk.Frame):
    """The bar itself. ``on_structure`` is called after the children changed, so the
    pane (and the tree) can be rebuilt. ``on_delete_block`` removes the *current* block;
    the panel owns that flow (confirmation, ``main`` refusal, re-selecting the parent)."""

    def __init__(self, parent, block, on_structure, commit_pending,
                 on_delete_block=None):
        super().__init__(parent)
        self._block = block
        self._on_structure = on_structure
        self._commit_pending = commit_pending
        self._on_delete_block = on_delete_block
        self.build()

    def build(self):
        for child in self.winfo_children():
            child.destroy()

        # Some blocks can only hold numeric children (arena_bonuses/N). Offering a free
        # name box there would invite an illegal one.
        numeric = self._block.name == "arena_bonuses"

        ttk.Button(self, text=i18n.t("btn.addKey"),
                   command=self.add_scalar).pack(side="left", padx=(0, 6))
        if not numeric:
            ttk.Button(self, text=i18n.t("btn.addBlock"),
                       command=self.add_block).pack(side="left", padx=(0, 6))
        if self._on_delete_block is not None:
            # The counterpart of "+ Block": without it a block added by mistake could
            # not be removed at all ( "Deleting a block").
            ttk.Button(self, text=i18n.t("btn.delBlock"),
                       command=self._on_delete_block).pack(side="left", padx=(6, 6))
        ttk.Label(self, foreground="#666666",
                  text=i18n.t("hint.arenaBonus" if numeric
                              else "misc.structureHint")).pack(side="left", padx=(10, 0))

    # -------------------------------------------------------------- add scalar

    def add_scalar(self):
        # Offer the keys this block already uses as suggestions -- the corpus
        # vocabulary for the block -- so the common case needs no typing at all.
        suggestions = sorted(set([s.key for s in self._block.scalars]
                                 + list(_suggested_keys_for(self._block))))

        dlg = PromptDialog(self.winfo_toplevel(), i18n.t("dlg.addKeyTitle"),
                           i18n.t("col.key"), i18n.t("col.value"), suggestions)
        got = dlg.show()
        if got is None:
            return

        key = got[0].strip()
        value = got[1].strip()

        err = (structure_ops.reject_name(key, i18n.t("col.key"))
               or structure_ops.reject_value(value))
        if err is not None:
            self._warn(err)
            return

        if structure_ops.has_key(self._block, key):
            if not messagebox.askyesno(i18n.t("app.title"), i18n.t("ask.dupKey"),
                                       parent=self.winfo_toplevel()):
                return

        self._commit_pending()
        added = self._block.add_scalar(key, value)
        if added is None:
            self._warn(i18n.t("err.noCloseBrace"))
            return
        self._on_structure()

    # --------------------------------------------------------------- add block

    def add_block(self):
        dlg = PromptDialog(self.winfo_toplevel(), i18n.t("dlg.addBlockTitle"),
                           i18n.t("col.key"), "", None)
        got = dlg.show()
        if got is None:
            return

        name = got[0].strip()
        err = add_block_refusal(self._block, name)
        if err is not None:
            self._warn(err)
            return

        self._commit_pending()
        try:
            self._block.add_block(name)
        except RuntimeError:
            self._warn(i18n.t("err.noCloseBrace"))
            return
        self._on_structure()

    # ------------------------------------------------------------------ shared

    def _warn(self, message):
        messagebox.showwarning(i18n.t("err.title"), message,
                               parent=self.winfo_toplevel())


NAME_LOOKUP_PARENTS = frozenset({
    # Parents whose children the engine resolves by NAME, so one lookup sees only the
    # first child with a given name. Readers: main->model (`726322`), animations roles
    # (`726943`), `"@"+key` (`726904`), arena_bonuses `"1"` through `"N"` (`106884`),
    # arena_params keys/attacks, resistances/damage (name-driven).
    "main", "model", "animations", "arena_params", "arena_bonuses",
    "resistances", "damage",
})


def add_block_refusal(block, name):
    """Why ``name`` cannot be added under ``block``, or ``None``.

    Pure (no widgets) so it can be tested without a window. Two rules ("Where a new block lands"):

    * the grammar rules (``StructureOps.reject_name``) -- a name that cannot round-trip;
    * **no duplicate sibling name, but only under a parent whose reader takes a name.**
      Duplicates are *legal* and *meaningful* where the loader iterates every child --
      ``attachments`` is the proven case: ``the engine routine`` appends all of them, and the
      corpus ships 447 files with two ``1{}``. Refusing there would block a normal edit.
      Under a name-lookup parent the second copy is unreachable, which is a silent dead
      edit. A parent whose reader is UNKNOWN is allowed: refusing there would be a guess.
    """
    err = structure_ops.reject_name(name, i18n.t("col.key"))
    if err is not None:
        return err
    if getattr(block, "name", "") not in NAME_LOOKUP_PARENTS:
        return None
    # `the engine routine` searches children regardless of kind and the caller then checks the
    # kind, so a *scalar* with the same name shadows a new block just as another block
    # does (e.g. a block named `idle` under `animations`, where `idle=` is a clip row).
    for child in getattr(block, "blocks", ()) or ():
        if child.name == name:
            return i18n.t("err.dupBlockName")
    for scalar in getattr(block, "scalars", ()) or ():
        if scalar.key == name:
            return i18n.t("err.dupBlockName")
    return None


def delete_refusal(block):
    """Why this block cannot be deleted, or ``None``.

    Pure (no widgets) so the rule can be tested without opening a window. ``main`` is
    refused because ``D003`` only inspects an *existing* ``main``: removing it leaves an
    atom the engine cannot construct and **no rule would say anything** ("Deleting a block").
    """
    if getattr(block, "name", "") == "main":
        return i18n.t("err.cannotDeleteMain")
    return None


def _suggested_keys_for(block):
    """Extra keys to suggest beyond the ones already in the file.

    Kept short and only where the spec actually enumerates a small closed set; guessing
    a large vocabulary would be inventing format knowledge the spec does not record.
    """
    name = block.name if isinstance(block, BlockNode) else ""
    if name == "arena_bonuses":
        return ("logbits", "defense", "attack")
    if name == "animations":
        return ("attack", "move", "hit", "death", "idle")
    return ()
