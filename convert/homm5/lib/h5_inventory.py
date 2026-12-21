#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h5_inventory.py -- pak extraction / prune / restore / inventory for the GUI.

HoMM5 ``.pak`` files are ordinary ZIPs (``homm5/tools/pak_io.py`` docstring,
verified against index.bin).  Extraction writes ONLY into the work tree; the
game directory is opened read-only.  ``data.pak`` is applied first and the
``a2p1-data.pak`` patch second, with unconditional overwrite of same-named
entries so a patch can never be skipped on a size coincidence.
"""
from __future__ import annotations

import os
import zipfile


def extract_paks(paks, dest, on_progress=None, cancel=None):
    """Extract the selected paks into *dest*; return {"entries", "bytes"}."""
    os.makedirs(dest, exist_ok=True)
    total = 0
    for pak in paks:
        with zipfile.ZipFile(pak) as z:
            total += len(z.infolist())
    done = nbytes = 0
    for pak in paks:
        with zipfile.ZipFile(pak) as z:
            for info in z.infolist():
                if cancel is not None and cancel():
                    raise RuntimeError("cancelled during extraction")
                rel = info.filename.replace("\\", "/").lstrip("/")
                dst = os.path.join(dest, *rel.split("/"))
                data = z.read(info)
                os.makedirs(os.path.dirname(dst) or dest, exist_ok=True)
                with open(dst, "wb") as fh:
                    fh.write(data)
                done += 1
                nbytes += len(data)
                if on_progress:
                    on_progress(done, total, os.path.basename(pak) + ":" + rel)
    return {"entries": done, "bytes": nbytes}


def restore(paks, extract_root, on_log=None):
    """Re-add documents covered by prune_extract.keep(), from the ToE pak only.

    Same rule as ``homm5/tools/restore_pruned_docs.py``, but the pak paths come
    from the user-selected install instead of that tool's hard-coded path.
    Nothing is ever written back to the game directory.
    """
    import prune_extract  # mirrored on sys.path by the pipeline
    seen = set()
    written = 0
    for pak in paks:
        with zipfile.ZipFile(pak) as z:
            for info in z.infolist():
                rel = info.filename.replace("\\", "/").lstrip("/")
                if rel in seen or not prune_extract.keep(rel):
                    continue
                seen.add(rel)
                dst = os.path.join(extract_root, *rel.split("/"))
                if os.path.isfile(dst):
                    continue
                os.makedirs(os.path.dirname(dst) or extract_root, exist_ok=True)
                with z.open(info) as src, open(dst, "wb") as fh:
                    fh.write(src.read())
                written += 1
    if on_log:
        on_log("[prune] restored %d kept document(s) from the paks" % written)
    return {"restored": written}
