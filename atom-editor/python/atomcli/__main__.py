"""``python -B tools/atom_cli [verb ...]`` -- the module form of the entry point."""

import sys

from .cli.program import main

if __name__ == "__main__":
    sys.exit(main())
