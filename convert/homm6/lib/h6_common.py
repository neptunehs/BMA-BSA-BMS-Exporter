#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h6_common.py -- shared plumbing for the HoMM6 conversion GUI.

Pure standard library.  Responsibilities:

  * hashing / atomic JSON / size formatting;
  * building the *scratch run root*: the vendored tool-chain is copied into
    ``<work>/run/`` using the **original repository layout**
    (``homm6/tools``, ``scripts``, ``gui/bma-viewer/lib``), so every vendored
    module resolves its imports exactly like it does inside the repo
    (``gobj_to_bma`` inserts ``<root>/scripts``, ``gobj_to_bsa`` inserts
    ``<root>/gui/bma-viewer/lib``, ``mat_scan`` looks at ``<root>/homm6/out``);
  * launching a tool as a subprocess with its stdout/stderr captured to a log.

Why the mirror layout instead of editing the vendored tools: the copy stays
byte-identical to the repository (``sync_lib.py --check`` can then prove it),
and nothing in ``gui/`` can silently drift away from the verified pipeline.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(HERE, "vendor")
MANIFEST = os.path.join(VENDOR, "MANIFEST.json")

# relative sub-trees of the vendored mirror (must match sync_lib.LAYOUT)
MIRROR_DIRS = (
    ("homm6/tools", os.path.join("homm6", "tools")),
    ("scripts", "scripts"),
    ("gui/bma-viewer/lib", os.path.join("gui", "bma-viewer", "lib")),
)


# ---------------------------------------------------------------- basics
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def human_bytes(n):
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < step or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= step


def atomic_json(path, obj, indent=1):
    """Write JSON through a temp file + os.replace (never a half-written file)."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp-%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=indent)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def vendor_manifest():
    return read_json(MANIFEST, {}) or {}


def vendor_versions():
    """module -> sha256 (for the output manifest / provenance)."""
    return {r["module"]: r["sha256"] for r in vendor_manifest().get("files", [])}


# ---------------------------------------------------------------- run root
def prepare_run_root(work_dir, log=None):
    """Mirror the vendored tool-chain into ``<work>/run`` and return paths.

    Returns a dict:
        root        <work>/run
        h6          <work>/run/homm6          (tools' ``H6``)
        out         <work>/run/homm6/out      (mat_scan / plan scratch)
        tools       <work>/run/homm6/tools
        scripts     <work>/run/scripts
        viewer_lib  <work>/run/gui/bma-viewer/lib
    """
    if not os.path.isdir(VENDOR):
        raise RuntimeError(
            "lib/vendor/ is missing -- run 'python -B sync_lib.py' once "
            "(self-contained release layout)")
    root = os.path.join(work_dir, "run")
    copied = 0
    for rel, _mirror in MIRROR_DIRS:
        src = os.path.join(VENDOR, rel)
        dst = os.path.join(root, rel)
        if not os.path.isdir(src):
            continue
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(src)):
            if not name.endswith(".py"):
                continue
            s, d = os.path.join(src, name), os.path.join(dst, name)
            if os.path.isfile(d) and sha256_file(d) == sha256_file(s):
                continue
            shutil.copyfile(s, d)
            copied += 1
    out = os.path.join(root, "homm6", "out")
    os.makedirs(out, exist_ok=True)
    if log is not None and copied:
        log("[run] %d tool file(s) refreshed -> %s" % (copied, root))
    return {
        "root": root,
        "h6": os.path.join(root, "homm6"),
        "out": out,
        "tools": os.path.join(root, "homm6", "tools"),
        "scripts": os.path.join(root, "scripts"),
        "viewer_lib": os.path.join(root, "gui", "bma-viewer", "lib"),
    }


def add_run_paths(paths):
    """Make the mirrored tools importable in this process (for in-proc steps)."""
    for key in ("viewer_lib", "scripts", "tools"):
        p = paths[key]
        if p in sys.path:
            sys.path.remove(p)
        sys.path.insert(0, p)


# ---------------------------------------------------------------- subprocess
def tool_cmd(paths, tool, args):
    """Command line for a vendored tool (``tool`` = file name in homm6/tools)."""
    return [sys.executable, "-B", os.path.join(paths["tools"], tool)] + list(args)


def run_tool(paths, tool, args, log_path, cwd=None, timeout=None,
             env_extra=None, on_line=None, cancel=None, append=False):
    """Run a vendored tool; stdout+stderr go to *log_path*.

    Returns ``{"returncode", "log", "seconds", "tail", "cancelled"}`` where
    ``tail`` is the last ~2000 characters of the output (for the GUI log).
    """
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    cmd = tool_cmd(paths, tool, args)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    import time
    t0 = time.time()
    killed = False
    mode = "a" if append else "w"
    with open(log_path, mode, encoding="utf-8", errors="replace",
              newline="\n") as fh:
        fh.write("$ " + subprocess.list2cmdline(cmd) + "\n")
        fh.flush()
        proc = subprocess.Popen(cmd, cwd=cwd or paths["h6"], stdout=fh,
                                stderr=subprocess.STDOUT, env=env)
        while True:
            try:
                proc.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancel is not None and cancel():
                proc.kill()
                proc.wait()
                fh.write("\n[killed] cancelled by user\n")
                killed = True
                break
            if timeout is not None and time.time() - t0 > timeout:
                proc.kill()
                proc.wait()
                fh.write("\n[killed] timeout after %s s\n" % timeout)
                killed = True
                break
    tail = ""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        tail = text[-2000:]
        if on_line:
            for line in text.splitlines()[-40:]:
                on_line(line)
    except OSError:
        pass
    return {"returncode": proc.returncode, "log": log_path,
            "seconds": round(time.time() - t0, 3), "tail": tail,
            "cancelled": killed}
