#!/usr/bin/env python3
"""Driver for the tkinter GUI port -- not a test framework, a self-check.

Creates the real window, loads real corpus files, drives the panes exactly the way the
widget callbacks do (select a block, edit a value, add/remove a key, add/remove a bonus,
revalidate, switch language), calls ``update()`` between steps instead of ``mainloop()``,
and destroys the window at the end. It asserts the behaviours 4, 6, 7 and 8
make non-negotiable:

* the three panes fill with real content and **no** diagnostic row shows a spec citation
  (§6, changed 2026-10-21);
* a structural edit writes through Core and keeps the file legal;
* the save guard refuses an edit that *adds* brace damage but never blocks a file that
  was already damaged on disk (8 official files are);
* a no-op load then save rewrites the file byte-for-byte (R1 through the UI), keeping
  the ``.bak`` copy;
* the language switch re-labels the UI and never translates a rule id.

Run::

    python -B tools/atom_editor/atomgui/selfcheck.py [--files N] [--atoms DIR]

Exit code 0 when every check passes.
"""

import argparse
import os
import shutil
import sys
import tempfile
import tkinter as tk
from tkinter import ttk

_HERE = os.path.dirname(os.path.abspath(__file__))
_ATOM_EDITOR = os.path.dirname(_HERE)
_REPO = os.path.dirname(os.path.dirname(_ATOM_EDITOR))
for p in (_ATOM_EDITOR, _REPO):
    if p not in sys.path:
        sys.path.insert(0, p)

from atomcli.core.document import AtomDocument          # noqa: E402
from atomgui import i18n, structure_bar                 # noqa: E402
from atomgui.main_window import MainWindow              # noqa: E402

CHECKS = []
FAILURES = []


def ok(name, condition, extra=""):
    CHECKS.append(name)
    if condition:
        print("PASS  " + name)
    else:
        FAILURES.append(name)
        print("FAIL  " + name + (("  | " + str(extra)) if extra else ""))


def default_atoms():
    """Find the corpus by walking up from this file.

    The driver runs from two places -- ``tools/atom_editor/atomgui/`` (source) and
    ``gui/atom-editor/python/atomgui/`` (the public mirror) -- so a fixed
    ``../../atoms`` would only work for one of them.
    """
    here = _HERE
    for _ in range(8):
        candidate = os.path.join(here, "atoms")
        if os.path.isdir(candidate):
            return candidate
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return os.path.join(_REPO, "atoms")


def corpus_files(root, limit):
    found = []
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            if n.lower().endswith(".atom"):
                found.append(os.path.join(dirpath, n))
    found.sort()
    return found[:limit]


class _StubDialog:
    """Stands in for ``PromptDialog`` so a script can answer it."""

    answer = ("zz_probe", "1")

    def __init__(self, parent, title, key_label, value_label, suggestions=None):
        self.suggestions = suggestions
        self.parent = parent

    def show(self):
        return _StubDialog.answer


def _entries(widget):
    """All plain ``ttk.Entry`` descendants, left to right -- how a script finds the
    boxes inside a typed row without the row having to expose them.

    ``ttk.Combobox`` subclasses ``Entry``, so it is excluded explicitly; otherwise a
    dropdown would be picked up as an argument box.
    """
    found = []
    for child in widget.winfo_children():
        if isinstance(child, ttk.Entry) and not isinstance(child, ttk.Combobox):
            found.append(child)
        found.extend(_entries(child))
    return found


def _drive_widgets(win, atoms_root):
    """Drive the ported editor widgets themselves.

    Rendering a pane proves it constructs; these checks prove the widgets *write* what
    the spec says they write (typed rows, 4.2 event values, 4.3 bonus
    renumbering). Each one is driven through the widget's own binding, not by calling
    Core directly.
    """
    import tkinter.messagebox as mb
    from atomgui import typed_editors
    from atomgui.event_value_editor import EventValueEditor

    host = tk.Toplevel(win)
    # Mapped (Tk only delivers synthetic key events to a focused, mapped widget) but
    # parked outside the visible desktop so the sweep is not a light show.
    host.geometry("420x300+4000+4000")
    win.update()
    try:
        # ---- typed vector row: editing a component must not change the arity
        files = corpus_files(atoms_root, 60)
        doc = None
        entry = None
        for path in files:
            try:
                candidate = AtomDocument.parse_file(path)
            except Exception:                                  # noqa: BLE001
                continue
            for block in candidate.top:
                for s in block.all_scalars():
                    if s.key == "trans" and s.value.count("/") >= 3:
                        doc, entry = candidate, s
                        break
                if entry is not None:
                    break
            if entry is not None:
                break

        ok("corpus has a multi-component trans to drive", entry is not None)
        if entry is not None:
            before_count = entry.value.count("/") + 1
            row = typed_editors.build_editor(host, entry, lambda: None)
            row.pack()
            host.update()
            boxes = _entries(row)
            ok("trans row builds one box per component", len(boxes) == before_count,
               (len(boxes), before_count))
            if boxes:
                boxes[0].delete(0, "end")
                boxes[0].insert(0, "5")
                boxes[0].focus_force()
                win.update()
                boxes[0].event_generate("<Return>")
                win.update()
                after = entry.value.split("/")
                ok("editing a component writes it through the widget",
                   after[0] == "5", entry.value)
                ok("the arity is untouched by a component edit",
                   entry.value.count("/") + 1 == before_count, entry.value)

        # ---- @-event value editor: class + args reassemble into the value
        anims = None
        for path in files:
            try:
                candidate = AtomDocument.parse_file(path)
            except Exception:                                  # noqa: BLE001
                continue
            for block in candidate.top_blocks_of("animations"):
                ats = [b for b in block.blocks if b.is_at_block]
                if ats:
                    anims = ats[0]
                    break
            if anims is not None:
                break

        ok("corpus has an @-event block to drive", anims is not None)
        if anims is not None:
            probe = anims.add_scalar("1?check", "")
            if probe is None:
                ok("@-event probe insert works", False)
            else:
                editor = EventValueEditor(host, probe, lambda: None, lambda: [])
                editor.pack()
                host.update()
                editor._class.current(1)                 # "alpha"
                editor.class_changed()                   # what the binding calls
                host.update()
                boxes = _entries(editor)
                if len(boxes) >= 2:
                    boxes[0].delete(0, "end")
                    boxes[0].insert(0, "1")
                    boxes[1].delete(0, "end")
                    boxes[1].insert(0, "0.5")
                    boxes[0].focus_force()
                    host.update()
                    boxes[0].event_generate("<Return>")
                    host.update()
                editor.commit()
                ok("choosing alpha and its args writes alpha/A/B",
                   probe.value == "alpha/1/0.5", probe.value)
                ok("the ramp preview is shown for a target of 1",
                   editor._ramp._ramp is not None)
                editor._class.current(0)                 # "(none)"
                editor.class_changed()
                ok("(none) clears the value", probe.value == "", probe.value)
                anims.remove_scalar(probe)

        # ---- arena_bonuses: deleting one renumbers the survivors to 1..N
        bonuses = None
        for path in files:
            try:
                candidate = AtomDocument.parse_file(path)
            except Exception:                                  # noqa: BLE001
                continue
            for ap in candidate.top_blocks_of("arena_params"):
                for ab in ap.blocks_of("arena_bonuses"):
                    if len(ab.blocks) >= 3:
                        bonuses = ab
                        break
                if bonuses is not None:
                    break
            if bonuses is not None:
                break

        ok("corpus has an arena_bonuses list with >= 3 entries", bonuses is not None)
        if bonuses is not None:
            from atomgui.block_editor import BlockEditorPanel
            win.show_editor_for(bonuses)
            win.update()
            panel = win._panel
            names_before = [b.name for b in bonuses.blocks]
            victim = bonuses.blocks[1]
            original_yes = mb.askyesno
            mb.askyesno = lambda *a, **kw: True
            try:
                panel._delete_bonus(bonuses, victim)
            finally:
                mb.askyesno = original_yes
            win.update()
            names_after = [b.name for b in bonuses.blocks]
            expected = [str(i) for i in range(1, len(names_before))]
            ok("deleting a bonus renumbers the survivors 1..N",
               names_after == expected, (names_before, names_after))
    finally:
        host.destroy()


def _drive_struct_edits(win, files, work):
    """Drive the two 2026-10-21 affordances: delete-block, and the animations rows.

    Both are pane-level flows (confirmation dialogs included), so they are exercised
    through the panel methods the buttons call, with the dialogs answered by stubs.
    """
    import tkinter.messagebox as mb

    if not files:
        return

    copy = os.path.join(work, "struct.atom")
    shutil.copyfile(files[0], copy)
    win.load_file(copy)
    win.update()
    main = win._doc.top_block("main")
    if main is None:
        ok("fixture has a main block", False)
        return

    win.show_editor_for(main)
    win.update()
    panel = win._panel
    warnings = []
    original_warning = mb.showwarning
    original_yesno = mb.askyesno
    mb.showwarning = lambda *a, **k: warnings.append(a)
    mb.askyesno = lambda *a, **k: True
    try:
        # ---- main must be refused, not silently removed
        panel.delete_current_block()
        win.update()
        ok("delete-block refuses main", win._doc.top_block("main") is not None
           and bool(warnings), warnings)

        # ---- add a block, then delete it again through the pane
        structure_bar.PromptDialog = _StubDialog
        _StubDialog.answer = ("zz_gui_probe", "")
        bar = structure_bar.StructureBar(win, main, on_structure=lambda: None,
                                         commit_pending=lambda: None)
        try:
            bar.add_block()
        finally:
            bar.destroy()
        probe = main.block("zz_gui_probe")
        ok("+ Block adds a block", probe is not None)

        if probe is not None:
            win.build_tree()
            win.revalidate()
            win.show_editor_for(probe)
            win.update()
            win._panel.delete_current_block()
            win.update()
            ok("delete-block removes the block", main.block("zz_gui_probe") is None)
            ok("the pane falls back to the parent",
               win._panel is not None and win._panel.block is main)

        # ---- a repeated attachments child is legal: the engine routine iterates them all
        att_copy = os.path.join(work, "attach.atom")
        attached = None
        for path in files:
            try:
                candidate = AtomDocument.parse_file(path)
            except Exception:                                  # noqa: BLE001
                continue
            found = candidate.top_block("attachments")
            if found is not None and found.block("1") is not None:
                shutil.copyfile(path, att_copy)
                attached = found
                break
        ok("corpus has an attachments/1 block", attached is not None)
        if attached is not None:
            win.load_file(att_copy)
            win.update()
            att = win._doc.top_block("attachments")
            before = len(att.blocks_of("1"))
            win.show_editor_for(att)
            win.update()
            _StubDialog.answer = ("1", "")
            bar = structure_bar.StructureBar(win, att, on_structure=lambda: None,
                                             commit_pending=lambda: None)
            try:
                bar.add_block()
            finally:
                bar.destroy()
            win.update()
            ok("a second attachments 1{} is allowed and stays",
               len(att.blocks_of("1")) == before + 1
               and win._doc.serialize().count("1 {") >= before + 1,
               "%d -> %d" % (before, len(att.blocks_of("1"))))

        # ---- but a name the engine looks up may not be duplicated
        win.load_file(copy)
        win.update()
        main_again = win._doc.top_block("main")
        ok("a name already used by a scalar is refused",
           structure_bar.add_block_refusal(main_again, "class") is not None)

        # ---- animations rows: two boxes must not rewrite the file just by opening
        anims_file = None
        for path in files:
            try:
                probe = AtomDocument.parse_file(path)
            except Exception:                                  # noqa: BLE001
                continue
            if probe.top_block("animations") is not None:
                anims_file = path
                break
        ok("corpus has an animations block", anims_file is not None)

        if anims_file is not None:
            # Load the *window's own* document; taking the block from a separately
            # parsed file made the "does not rewrite" assertion compare two different
            # documents (i.e. it could not fail).
            anim_copy = os.path.join(work, "anim.atom")
            shutil.copyfile(anims_file, anim_copy)
            win.load_file(anim_copy)
            win.update()
            anims = win._doc.top_block("animations")
            text_before = win._doc.serialize()
            win.show_editor_for(anims)
            win.update()
            ok("opening the animations pane does not rewrite the file",
               win._doc.serialize() == text_before)

            empty = anims.add_scalar("zz_probe_role", "")
            chain = anims.add_scalar("zz_probe_chain", "/t:1:4:idlemain:1:1:rare")
            ok("probe rows added", empty is not None and chain is not None)
            if empty is not None and chain is not None:
                win.show_editor_for(anims)
                win.update()
                win._panel._fill_animation_names(anims)
                win.update()
                stem = os.path.splitext(os.path.basename(win._path))[0]
                ok("fill names derives <atom>_<role>.bsa",
                   empty.value == "%s_zz_probe_role.bsa" % stem, empty.value)
                ok("fill names leaves the /t: chain alone",
                   chain.value == "/t:1:4:idlemain:1:1:rare", chain.value)
    finally:
        mb.showwarning = original_warning
        mb.askyesno = original_yesno


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--atoms", default=default_atoms())
    ap.add_argument("--files", type=int, default=6)
    ap.add_argument("--show", action="store_true",
                    help="show the window (default: keep it withdrawn so a sweep never "
                         "sits on the desktop looking frozen)")
    args = ap.parse_args()

    if not os.path.isdir(args.atoms):
        print("SKIP  corpus not present: %s" % args.atoms)
        return 0

    work = tempfile.mkdtemp(prefix="atom_gui_selfcheck_")
    try:
        _run(args, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("\n%d checks, %d failure(s)" % (len(CHECKS), len(FAILURES)))
    for name in FAILURES:
        print("  - " + name)
    return 1 if FAILURES else 0


def _run(args, work):
    try:
        win = MainWindow()
        if not args.show:
            # Withdrawn immediately: the sweep drives the widgets with update() and has
            # no event loop, so a visible window would look hung to anyone using the
            # machine (a real complaint, and the reason this defaults to hidden).
            win.withdraw()
        win.update()
    except tk.TclError as ex:
        print("SKIP  Tk cannot initialise in this environment: %s" % ex)
        ok("window builds", False, ex)
        return

    try:
        win.update()
        ok("window builds without opening a file",
           win._doc is None and win._problems.get_children() == ())

        # ---- panes on an untouched window
        ok("empty state says so", i18n.t("status.noFile") in win._st_file.cget("text"))
        ok("clip index starts inactive (D002 silent)",
           win._st_bsa.cget("text") == i18n.t("bsa.none"))
        ok("vocabulary is seeded offline (D009/D010 work unconfigured)",
           win._ctx.has_vocabularies
           and len(win._ctx.lua_functions) > 0 and len(win._ctx.lng_keys) > 0,
           (len(win._ctx.lua_functions), len(win._ctx.lng_keys)))

        # ---- load real corpus files
        files = corpus_files(args.atoms, args.files)
        ok("corpus files found", len(files) > 0, args.atoms)

        for path in files:
            name = os.path.basename(path)
            win.load_file(path)
            win.update()
            ok("load %s: tree filled" % name,
               len(win._tree.get_children()) > 0)
            ok("load %s: status shows the file" % name,
               name in win._st_file.cget("text"))

            # every top-level block must render a pane without raising
            rendered = 0
            for item, block in list(win._tree_nodes.items()):
                try:
                    win.show_editor_for(block)
                    win.update()
                    rendered += 1
                except Exception as ex:                        # noqa: BLE001
                    ok("pane %s/%s renders" % (name, block.name), False, ex)
            ok("load %s: all %d blocks render a pane" % (name, rendered),
               rendered == len(win._tree_nodes))

            # problems pane: no § citation any more ( 2026-10-21)
            rows = [win._problems.item(i, "values")
                    for i in win._problems.get_children()]
            ok("load %s: no diagnostic row shows a spec citation" % name,
               all(len(r) == 4 for r in rows)
               and not any("§" in str(cell) for r in rows for cell in r), rows[:2])

        # ---- R1 through the UI: load, save, compare bytes, keep a .bak.
        # Three files, so the UTF-8, UTF-8-BOM and legacy-codepage paths are all
        # exercised by the same assertion.
        for src in files[:3]:
            copy = os.path.join(work, os.path.basename(src))
            shutil.copyfile(src, copy)
            with open(src, "rb") as fh:
                original = fh.read()

            win.load_file(copy)
            win.update()
            win.do_save()
            win.update()
            with open(copy, "rb") as fh:
                saved = fh.read()
            ok("save %s: unchanged file stays byte-for-byte identical (R1 through the UI)"
               % os.path.basename(src), saved == original,
               (len(original), len(saved)))
            ok("save %s: keeps a .bak of what was on disk" % os.path.basename(src),
               os.path.exists(copy + ".bak")
               and open(copy + ".bak", "rb").read() == original)

        if files:
            block = win._doc.top_block("main")
            win.show_editor_for(block)
            win.update()

            # ---- a structural edit through the real StructureBar path
            structure_bar.PromptDialog = _StubDialog
            _StubDialog.answer = ("zz_selfcheck_key", "1")
            before_add = win._doc.serialize()
            bar = structure_bar.StructureBar(win, block, on_structure=lambda: None,
                                             commit_pending=lambda: None)
            try:
                bar.add_scalar()
                added = block.scalar("zz_selfcheck_key")
                ok("+ Key adds the key through Core", added is not None)
                if added is not None:
                    ok("the added key is on its own line",
                       "zz_selfcheck_key=1" in win._doc.serialize())
                    # deleting it again must restore the text exactly
                    block.remove_scalar(added)
                    win.update()
                    ok("add then delete restores the file",
                       win._doc.serialize() == before_add)
            finally:
                bar.destroy()

            cls = block.scalar("class")
            if cls is not None:
                before = cls.value
                cls.value = "hero"
                cls.commit()
                win.update()
                ok("editing a key writes it to the document text",
                   "class=hero" in win._doc.serialize(), before)
                ok("the edit left the braces alone",
                   win._doc.is_brace_balanced() == win._balanced_at_load)

            # an illegal key is refused before anything is written
            _StubDialog.answer = ("bad{name", "1")
            bar = structure_bar.StructureBar(win, block, on_structure=lambda: None,
                                             commit_pending=lambda: None)
            try:
                import tkinter.messagebox as mb
                seen = {}
                original_showwarning = mb.showwarning
                mb.showwarning = lambda title, message, **kw: seen.setdefault(
                    "title", title)
                try:
                    bar.add_scalar()
                finally:
                    mb.showwarning = original_showwarning
                ok("an illegal key is refused up front", "title" in seen, seen)
                ok("the refusal wrote nothing",
                   "bad{name" not in win._doc.serialize())
            finally:
                bar.destroy()

        # ---- the save guard: never make existing damage worse
        damaged = os.path.join(work, "damaged.atom")
        with open(damaged, "w", encoding="utf-8", newline="") as fh:
            fh.write("main {\n  class=static\n")          # missing closing brace
        win.load_file(damaged)
        win.update()
        ok("a brace-damaged file still loads and stays editable",
           win._doc is not None and not win._balanced_at_load)
        block = win._doc.top_block("main")
        if block is not None:
            # Editing an EXISTING line must work on a damaged file -- that is what
            # "the 8 shipped damaged files stay editable" means.
            entry = block.scalar("class")
            if entry is not None:
                entry.value = "hero"
                entry.commit()
            ok("a damaged file can still be edited on an existing line",
               entry is not None and "class=hero" in win._doc.serialize())
            # Inserting into an unterminated block is refused instead: there is no
            # safe place to put the line, and guessing one is how damage gets worse.
            ok("inserting into an unterminated block is refused, not guessed",
               block.add_scalar("probe", "1") is None)
            ok("the refusal changed nothing",
               "probe=1" not in win._doc.serialize())
            ok("the guard allows saving pre-existing damage",
               win.commit_pending_edits() is True)

        balanced = os.path.join(work, "balanced.atom")
        with open(balanced, "w", encoding="utf-8", newline="") as fh:
            fh.write("main {\n  class=static\n}\n")
        win.load_file(balanced)
        win.update()
        shown = {}
        import tkinter.messagebox as mb
        original_showerror = mb.showerror
        mb.showerror = lambda title, message, **kw: shown.setdefault("message", message)
        try:
            # an edit that removes a brace is refused before it can be written
            win._doc.remove_line_at(2)
            win._dirty = False
            allowed = win.commit_pending_edits()
        finally:
            mb.showerror = original_showerror
        ok("the guard refuses an edit that unbalances the braces", allowed is False)
        ok("the refusal explains the counts", "1" in str(shown.get("message", "")),
           shown)

        # ---- widget-level drives: the ported editor logic, not just rendering
        _drive_widgets(win, args.atoms)

        # ---- the 2026-10-21 affordances: delete-block, animations rows
        _drive_struct_edits(win, files, work)

        # ---- language switching         win.load_file(files[0]) if files else None
        win.update()
        for lang in i18n.LANGUAGES:
            win.do_set_language(lang)
            win.update()
            label = win._buttons["btn.open"].cget("text")
            ok("language %s re-labels the toolbar" % lang,
               label == i18n.TABLE["btn.open"][i18n.LANGUAGES.index(lang)], label)
            headings = [win._problems.heading(c, "text")
                        for c in ("level", "rule", "where", "message")]
            ok("language %s localizes column headings" % lang,
               headings == [i18n.t(c) for c in
                            ("col.level", "col.rule", "col.where", "col.message")],
               headings)
            rows = [win._problems.item(i, "values")
                    for i in win._problems.get_children()]
            ok("language %s shows no spec citation" % lang,
               not any("§" in str(cell) for r in rows for cell in r), rows[:2])
            ids = [win._problems.item(i, "values")[1]
                   for i in win._problems.get_children()]
            ok("language %s never translates a rule id" % lang,
               all(i.startswith(("D", "V")) for i in ids), ids[:3])
        win.do_set_language("en")
        win.update()
    finally:
        win.destroy()


if __name__ == "__main__":
    sys.exit(main())
