"""tkinter GUI for the .atom editor (port of ``gui/atom-editor/App``).

This is the *app* half of the Python port described in  It mirrors
the C# WinForms tree one-to-one, but reimplements only the UI layer: everything below
it is the already-verified :mod:`atomcli` package (Core + Rules), which
``tools/atom_cli_parity.py`` proved byte-equivalent to the C# reference over the real
corpus.

| C# (``App/``) | Python (``atomgui/``) |
|---|---|
| ``MainForm.cs`` | :mod:`atomgui.main_window` |
| ``BlockEditorPanel.cs`` | :mod:`atomgui.block_editor` |
| ``TypedEditors.cs`` | :mod:`atomgui.typed_editors` |
| ``EventValueEditor.cs`` | :mod:`atomgui.event_value_editor` |
| ``StructureBar.cs`` | :mod:`atomgui.structure_bar` |
| ``Loc.cs`` | :mod:`atomgui.i18n` |
| ``BsaHeaderReader.cs`` | :mod:`atomgui.bsa_header` |
| ``Program.cs`` | ``tools/atom_editor/atom_gui.py`` |

``Polyfills.cs`` has no counterpart: it exists only for C# 8 syntax on net48.

Why a port at all: the unsigned net48 build is blocked by this machine's endpoint
protection from writing under ``%TEMP%``, and a flagged binary is not a usable editor.
The behaviour contract is unchanged --  (all 19 blocks, typed editors,
the ``@``-event editor, the arena_bonuses numbering, the save guard), 5 (diagnostics
with their spec citations), 6 (three panes), 7 (i18n: zh/en/ru, citations never
translated) and 8 (failure modes).

Run with::

    python -B tools/atom_editor/atom_gui.py [file.atom]
"""

__all__ = [
    "i18n", "bsa_header", "typed_editors", "event_value_editor",
    "structure_bar", "block_editor", "main_window",
]
