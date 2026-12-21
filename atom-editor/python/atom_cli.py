#!/usr/bin/env python3
"""AtomEditor CLI (Python) -- the sanctioned write path for .atom files.

Usage
-----
    python -B tools/atom_editor/atom_cli.py <verb> <file> ... [--apply]

Verbs: get, set, add, rm, add-block, rm-block, dump, lint, batch. Run with no
arguments to print the usage text. Exit codes: 0 ok, 1 usage, 2 edit rejected,
3 lint Error, 4 IO/parse failure.

Why a second implementation
---------------------------
The net48 ``AtomEditor.Cli.exe`` is the reference build of this tool (its sources
are in ``gui/atom-editor/``), but endpoint protection on some machines blocks a
freshly-built unsigned console that writes files. A blocked binary is a blocked
sanctioned path, which pushes .atom edits back onto text tools -- exactly the
hazard the CLI exists to remove. This port keeps the contract (/12.2) and changes only the runtime; see ``
.

This file is only a launcher so the command line stays short. The implementation
is the ``atomcli`` package next to it.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from atomcli.cli.program import main  # noqa: E402  (path set up above)

if __name__ == "__main__":
    sys.exit(main())
