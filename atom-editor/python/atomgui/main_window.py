"""Three-pane main window -- port of ``App/MainForm.cs``.

Layout: structure tree | block editor | problems, with a toolbar and a status bar.

Three behaviours are the whole point of the tool and are preserved exactly:

* **the save guard** compares the brace balance against the balance *at load*, not
  against zero, because 8 official files are brace-damaged on disk and must stay
  editable and saveable. What must never happen is the editor making the damage worse;
* **diagnostics are shown without their spec citation** -- level, rule id, location and
  message only (changed 2026-10-21). The citation is still carried on the
  `Diagnostic` object and still printed by the CLI; it is simply not RE material the GUI
  user needs;
* **D002 stays inert until a clip root is chosen.** Resolving frame counts by
  filesystem proximity finds ~3 of 33 references and a wrong frame count would produce
  a false "provably never fires".
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from atomcli.core.bsa_index import BsaIndex
from atomcli.core.document import AtomDocument
from atomcli.generated import corpus_data
from atomcli.rules.analyzer import Analyzer, animation_clip_path
from atomcli.rules.diagnostic import AnalysisContext, Severity
from atomcli.rules.vocab_loader import VocabLoader

from . import bsa_header, i18n
from .block_editor import BlockEditorPanel

_SEVERITY_COLOR = {
    Severity.ERROR: "#C62828",
    Severity.WARNING: "#EF6C00",
    Severity.INFO: "#1565C0",
}
_SEVERITY_TAG = {Severity.ERROR: "error", Severity.WARNING: "warning",
                 Severity.INFO: "info"}


class MainWindow(tk.Tk):
    """The window itself. Every write path goes through the guards above."""

    def __init__(self):
        super().__init__()

        self._ctx = AnalysisContext()
        #: Finds .bsa clips by name for D002. Empty until the user picks a root, which
        #: is exactly why D002 was effectively dead.
        self._bsa = BsaIndex()
        # Seed D009/D010 from the baked snapshot so they work with no configuration.
        VocabLoader.seed_baked(self._ctx)

        self._doc = None
        self._path = None
        self._dirty = False
        self._balanced_at_load = True
        self._rows = []
        self._panel = None
        self._suppress_select = False

        self.geometry("1500x880")
        self.build_ui()
        self.apply_language()
        self.show_placeholder()

    # ------------------------------------------------------------------ layout

    def build_ui(self):
        toolbar = ttk.Frame(self, padding=(6, 4))
        toolbar.pack(fill="x")

        self._buttons = {}
        for key, command in (("btn.open", self.do_open),
                             ("btn.save", self.do_save),
                             ("btn.saveas", self.do_save_as),
                             ("btn.reload", self.do_reload),
                             ("btn.validate", self.revalidate),
                             ("btn.vocab", self.do_add_vocabulary),
                             ("btn.bsa", self.do_pick_bsa_root)):
            button = ttk.Button(toolbar, text=key, command=command)
            button.pack(side="left", padx=(0, 6))
            self._buttons[key] = button

        self._lang_box = ttk.Combobox(toolbar, values=list(i18n.LANGUAGE_NAMES),
                                      state="readonly", width=10)
        self._lang_box.current(list(i18n.LANGUAGES).index(i18n.current_language()))
        self._lang_box.pack(side="left", padx=(12, 0))
        self._lang_box.bind("<<ComboboxSelected>>", self._on_language_pick)

        outer = ttk.PanedWindow(self, orient="horizontal")
        outer.pack(fill="both", expand=True)

        tree_host = ttk.Frame(outer)
        self._tree = ttk.Treeview(tree_host, show="tree", selectmode="browse")
        tree_bar = ttk.Scrollbar(tree_host, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=tree_bar.set)
        tree_bar.pack(side="right", fill="y")
        self._tree.pack(side="left", fill="both", expand=True)
        self._tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self._tree_nodes = {}
        outer.add(tree_host, weight=1)

        inner = ttk.PanedWindow(outer, orient="horizontal")
        outer.add(inner, weight=4)

        self._editor_host = ttk.Frame(inner)
        inner.add(self._editor_host, weight=3)

        problems_host = ttk.Frame(inner)
        self._problems = ttk.Treeview(
            problems_host, show="headings", selectmode="browse",
            columns=("level", "rule", "where", "message"))
        for column, width in (("level", 80), ("rule", 60), ("where", 130),
                              ("message", 380)):
            self._problems.column(column, width=width, stretch=(column == "message"))
        for severity, tag in _SEVERITY_TAG.items():
            self._problems.tag_configure(tag, foreground=_SEVERITY_COLOR[severity])
        pbar = ttk.Scrollbar(problems_host, orient="vertical",
                             command=self._problems.yview)
        self._problems.configure(yscrollcommand=pbar.set)
        pbar.pack(side="right", fill="y")
        self._problems.pack(side="left", fill="both", expand=True)
        inner.add(problems_host, weight=2)

        status = ttk.Frame(self, padding=(6, 2))
        status.pack(fill="x")
        self._st_file = ttk.Label(status, anchor="w")
        self._st_file.pack(side="left")
        self._st_encoding = ttk.Label(status)
        self._st_encoding.pack(side="left", padx=(12, 0))
        self._st_problems = ttk.Label(status)
        self._st_problems.pack(side="left", padx=(12, 0))
        self._st_vocab = ttk.Label(status)
        self._st_vocab.pack(side="left", padx=(12, 0))
        self._st_bsa = ttk.Label(status)
        self._st_bsa.pack(side="left", padx=(12, 0))

    def _on_language_pick(self, _event=None):
        index = self._lang_box.current()
        if 0 <= index < len(i18n.LANGUAGES):
            self.do_set_language(i18n.LANGUAGES[index])

    # ---------------------------------------------------------------- language

    def do_set_language(self, lang):
        if i18n.current_language() == lang:
            return
        i18n.set_language(lang)
        self.apply_language()

    def apply_language(self):
        for key, button in self._buttons.items():
            button.configure(text=i18n.t(key))

        self._problems.heading("level", text=i18n.t("col.level"))
        self._problems.heading("rule", text=i18n.t("col.rule"))
        self._problems.heading("where", text=i18n.t("col.where"))
        self._problems.heading("message", text=i18n.t("col.message"))

        self.title(i18n.t("app.title")
                   + (" — " + os.path.basename(self._path) if self._path else ""))

        # The open pane is rebuilt rather than walked: it is cheap to construct and the
        # document is untouched by a rebuild.
        if self._panel is not None and self._panel.winfo_exists():
            self._panel.apply_language()

        self.revalidate()       # severity labels are localized
        self.update_status()

    # ------------------------------------------------------------------- files

    def do_open(self):
        path = filedialog.askopenfilename(
            title=i18n.t("open.title"),
            filetypes=[("Atom files (*.atom)", "*.atom"), ("All files (*.*)", "*.*")])
        if path:
            self.load_file(path)

    def load_file(self, path):
        try:
            doc = AtomDocument.parse_file(path)
        except Exception as ex:                                  # noqa: BLE001
            messagebox.showerror(i18n.t("err.open"), str(ex), parent=self)
            return

        self._doc = doc
        self._path = path
        self._dirty = False
        opened, closed = AtomDocument.brace_counts(doc.raw_text)
        self._balanced_at_load = opened == closed
        self.build_tree()
        self.resolve_frame_counts()
        self.revalidate()
        self.show_editor_for(doc.top_block("main"))
        self.select_block(doc.top_block("main"))

    def do_reload(self):
        if self._path is None:
            return
        if self._dirty and not messagebox.askyesno(
                self.title(), i18n.t("misc.discard"), parent=self):
            return
        self.load_file(self._path)

    def do_save(self):
        if self._doc is None or self._path is None:
            self.do_save_as()
            return
        if not self.commit_pending_edits():
            return
        try:
            self._doc.save(self._path)      # keeps a .bak copy
        except OSError as ex:
            messagebox.showerror(i18n.t("err.save"), str(ex), parent=self)
            return
        self._dirty = False
        self._balanced_at_load = True      # what we just wrote is now the baseline
        self.update_status()

    def do_save_as(self):
        if self._doc is None:
            return
        path = filedialog.asksaveasfilename(
            title=i18n.t("save.title"), defaultextension=".atom",
            initialfile=os.path.basename(self._path) if self._path else "new.atom",
            filetypes=[("Atom files (*.atom)", "*.atom")])
        if not path:
            return
        if not self.commit_pending_edits():
            return
        try:
            self._doc.save_as(path)
        except OSError as ex:
            messagebox.showerror(i18n.t("err.save"), str(ex), parent=self)
            return
        self._path = path
        self._dirty = False
        self._balanced_at_load = True
        self.update_status()

    def commit_pending_edits(self):
        """Push in-progress edits into the document, then refuse to continue if the
        edits unbalanced the braces.

        The comparison is against the balance at LOAD time, not against zero: 8 of the
        official files are brace-damaged in the first place and must stay saveable.
        What must never happen is the editor making the damage worse.
        """
        if self._panel is not None and self._panel.winfo_exists():
            self._panel.commit_pending()
        self._dirty = True

        if self._doc is None or not self._balanced_at_load:
            return True

        opened, closed = AtomDocument.brace_counts(self._doc.serialize())
        if opened == closed:
            return True

        messagebox.showerror(i18n.t("err.title"),
                             i18n.t("err.unbalanced", opened, closed), parent=self)
        return False

    # -------------------------------------------------------------------- tree

    def build_tree(self):
        self._tree.delete(*self._tree.get_children())
        self._tree_nodes = {}
        if self._doc is None:
            return

        for block in self._doc.top:
            label = block.name
            if block.name in corpus_data.UNREAD_BY_ENGINE:
                label += "   (not read by engine)"
            item = self._tree.insert("", "end", text=label)
            self._tree_nodes[item] = block
            self._add_children(item, block)

        # expand the interesting blocks by default
        for item, block in self._tree_nodes.items():
            if block.name in ("main", "arena_params", "animations"):
                self._tree.item(item, open=True)
                for child in self._tree.get_children(item):
                    self._tree.item(child, open=True)

    def _add_children(self, item, block):
        for child in block.blocks:
            sub = self._tree.insert(item, "end", text=child.name)
            self._tree_nodes[sub] = child
            self._add_children(sub, child)

    def _on_tree_select(self, _event=None):
        if self._suppress_select:
            return
        selection = self._tree.selection()
        if not selection:
            # A rebuild just cleared the tree; keep showing the current pane instead of
            # blanking it (the selection is restored by the caller).
            return
        block = self._tree_nodes.get(selection[0])
        if block is None:
            return
        # Re-selecting the block that is already open must not rebuild the pane: the
        # rebuild re-selects the row, which raises <<TreeviewSelect>> again, and that
        # feedback loop is a frozen window (found the hard way).
        if (self._panel is not None and self._panel.winfo_exists()
                and self._panel.block is block):
            return
        self.show_editor_for(block)

    # ---------------------------------------------------------------- analyzer

    def do_add_vocabulary(self):
        """Widen the D009/D010 vocabulary with a folder of the user's own .lua/.lng.

        The bundled vocabulary is a snapshot of one install; a mod that ships its own
        Lua functions or localisation keys would otherwise be reported as broken, and a
        warning that cries wolf on correct content is worse than no warning.
        """
        root = filedialog.askdirectory(title=i18n.t("vocab.pick"))
        if not root:
            return
        read = VocabLoader.add_folder(self._ctx, root)
        if read == 0:
            messagebox.showinfo(i18n.t("app.title"), i18n.t("vocab.none"), parent=self)
            return
        self._st_vocab.configure(text=i18n.t("vocab.status",
                                             len(self._ctx.lua_functions),
                                             len(self._ctx.lng_keys)))
        self.revalidate()

    def do_pick_bsa_root(self):
        """Let the user point at the session/game tree so clips can be found by name."""
        root = filedialog.askdirectory(title=i18n.t("bsa.pick"))
        if not root:
            return
        self._bsa.add_root(root)
        self._bsa.add_root(os.path.join(root, "sessions"))     # a common shape
        self.resolve_frame_counts()
        self.revalidate()
        self.update_bsa_status()

    def resolve_frame_counts(self):
        """Read BSA frame counts for roles whose clip can be found, so D002 can fire.

        Resolution is by NAME through :class:`BsaIndex`, not filesystem proximity: the
        engine uses a VFS hash and the corpus keeps .atom and .bsa in separate trees
        A clip that cannot be found leaves the rule inactive -- a
        never-guess path, because a wrong frame count produces a false "never fires".
        """
        self._ctx.role_frame_counts.clear()
        self._ctx.role_bsa_files.clear()
        self._ctx.bsa = self._bsa
        if self._doc is None:
            return

        directory = os.path.dirname(self._path) if self._path else None
        for anims in self._doc.top_blocks_of("animations"):
            for s in anims.scalars:
                first = animation_clip_path(s.value)
                if not first.lower().endswith(".bsa"):
                    continue
                found, path = self._bsa.try_resolve(first, directory)
                if not found:
                    continue
                n = bsa_header.frame_count(path)
                if n > 0:
                    self._ctx.role_frame_counts[s.key] = n
                    self._ctx.role_bsa_files[s.key] = first

    def revalidate(self):
        self._rows = []
        if self._doc is not None:
            for d in Analyzer(self._ctx).run(self._doc):
                self._rows.append(d)

        self._problems.delete(*self._problems.get_children())
        for d in self._rows:
            severity = d.severity
            self._problems.insert(
                "", "end",
                values=(self._severity_text(severity), d.id, d.where or "", d.message),
                tags=(_SEVERITY_TAG[severity],))

        self.update_status()

    @staticmethod
    def _severity_text(severity):
        if severity is Severity.ERROR:
            return i18n.t("sev.error")
        if severity is Severity.WARNING:
            return i18n.t("sev.warning")
        return i18n.t("sev.info")

    def update_status(self):
        if self._doc is None or self._path is None:
            self._st_file.configure(text=i18n.t("status.noFile"))
            self._st_encoding.configure(text="")
            self._st_problems.configure(text="")
            self._st_vocab.configure(text="")
            self.update_bsa_status()
            return

        self._st_file.configure(text=("* " if self._dirty else "") + self._path)
        self._st_encoding.configure(text=self._doc.source_encoding.name)
        if self._ctx.has_vocabularies and not self._st_vocab.cget("text"):
            self._st_vocab.configure(text=i18n.t("vocab.status",
                                                 len(self._ctx.lua_functions),
                                                 len(self._ctx.lng_keys)))

        errors = sum(1 for d in self._rows if d.severity is Severity.ERROR)
        warnings = sum(1 for d in self._rows if d.severity is Severity.WARNING)
        if not self._rows:
            text, color = i18n.t("status.clean"), "#2E8B57"
        else:
            text = "%d %s, %d %s" % (errors, i18n.t("sev.error"), warnings,
                                     i18n.t("sev.warning"))
            color = "#B22222" if errors else ("#CC7A00" if warnings else "#2E8B57")
        self._st_problems.configure(text=text, foreground=color)

        self.title(i18n.t("app.title") + " — " + os.path.basename(self._path))

    def update_bsa_status(self):
        self._st_bsa.configure(
            text=i18n.t("bsa.status", self._bsa.count)
            if (self._bsa.is_built and self._bsa.count > 0) else i18n.t("bsa.none"))

    # ------------------------------------------------------------------ editor

    def show_placeholder(self):
        for child in self._editor_host.winfo_children():
            child.destroy()
        self._panel = None
        ttk.Label(self._editor_host, text=i18n.t("misc.select"),
                  foreground="gray").pack(anchor="w", padx=16, pady=16)

    def show_editor_for(self, block):
        if block is None or self._doc is None:
            self.show_placeholder()
            return

        for child in self._editor_host.winfo_children():
            child.destroy()
        stem = ""
        if self._path:
            stem = os.path.splitext(os.path.basename(self._path))[0]
        self._panel = BlockEditorPanel(
            self._editor_host, block, self._doc, self._ctx,
            on_changed=self._on_value_changed,
            on_structure_changed=self._on_structure_changed,
            on_block_deleted=self._on_block_deleted,
            atom_stem=stem)
        self._panel.pack(fill="both", expand=True)

    def select_block(self, block):
        """Select the tree row for ``block`` (identity, not name), if it is still there."""
        for item, node in self._tree_nodes.items():
            if node is block:
                self._suppress_select = True
                try:
                    self._tree.selection_set(item)
                    self._tree.see(item)
                finally:
                    self._suppress_select = False
                return True
        return False

    def _on_value_changed(self):
        self._dirty = True
        self.revalidate()

    def _on_structure_changed(self):
        self._dirty = True
        # A structural edit can add a top-level block, so the tree must be rebuilt too.
        self.build_tree()
        self.revalidate()
        if self._panel is not None and self._panel.winfo_exists():
            self.select_block(self._panel.block)

    def _on_block_deleted(self, block):
        """After a block is removed: rebuild, then land on its parent (or ``main``)."""
        self._dirty = True
        parent = block.parent
        self.build_tree()
        self.revalidate()

        target = parent
        if target is None and self._doc is not None:
            target = self._doc.top_block("main")
        self.show_editor_for(target)
        if target is not None:
            self.select_block(target)
        else:
            self.show_placeholder()
