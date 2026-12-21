#!/usr/bin/env python3
"""tkinter entry point for the .atom editor (port of ``App/Program.cs``).

Run::

    python -B tools/atom_editor/atom_gui.py [file.atom]
    pythonw tools/atom_editor/atom_gui.py        # no console window

The Core + Rules below this are :mod:`atomcli`, the verified port of the C# library
; only the UI is reimplemented. See :mod:`atomgui` for the file map.
"""

import os
import sys


def _bootstrap():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def main(argv):
    _bootstrap()
    from atomgui.main_window import MainWindow

    window = MainWindow()
    if len(argv) > 1 and os.path.isfile(argv[1]):
        window.load_file(os.path.abspath(argv[1]))
    window.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
