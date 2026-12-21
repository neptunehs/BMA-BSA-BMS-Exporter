#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h5_env.py -- locate a read-only HoMM5 install for the GUI.

Accepted game directory = one containing ``data/data.pak`` (verified on the
local ToE install).  ``a2p1-data.pak`` is the patch and is applied second when
present.  This module never writes to the game directory.
"""
from __future__ import annotations

import os

PAK_NAMES = ("data.pak", "a2p1-data.pak")


def discover(game_dir):
    """Return {"game", "data_dir", "paks", "ok", "error"}."""
    game = os.path.abspath(game_dir)
    data = os.path.join(game, "data")
    out = {"game": game, "data_dir": data, "paks": [], "ok": False, "error": ""}
    if not os.path.isdir(game):
        out["error"] = "game directory not found: %s" % game
        return out
    if not os.path.isdir(data):
        out["error"] = "no data/ folder under %s" % game
        return out
    base = os.path.join(data, PAK_NAMES[0])
    if not os.path.isfile(base):
        out["error"] = "no data/data.pak in %s -- pick a HoMM5 install" % data
        return out
    for name in PAK_NAMES:
        p = os.path.join(data, name)
        if os.path.isfile(p):
            out["paks"].append(p)
    out["ok"] = True
    return out


def describe(env):
    return "%s (%d pak(s), %.0f MB)" % (
        env["game"], len(env["paks"]),
        sum(os.path.getsize(p) for p in env["paks"]) / 1048576.0)
