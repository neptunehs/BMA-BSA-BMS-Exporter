#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h5_common.py -- shared plumbing for the HoMM5 conversion GUI (stdlib only).

Mirrors the vendored tool-chain into ``<work>/run`` with the REPOSITORY layout
(``homm5/tools``, ``scripts``) so each tool keeps resolving its own imports:
``homm5/tools/xdb.py`` derives EXTRACT_ROOT from its own path, therefore the
extracted game data must live in ``<work>/run/homm5/extract/toe``.
No vendored file is edited -- sync_lib.py --check can prove byte identity.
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

MIRROR_DIRS = (
    ("homm5/tools", os.path.join("homm5", "tools")),
    ("scripts", "scripts"),
)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def human_bytes(n):
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < step or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= step


def atomic_json(path, obj, indent=1):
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


def vendor_versions():
    try:
        with open(MANIFEST, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {r["module"]: r["sha256"] for r in manifest.get("files", [])}


def prepare_run_root(work_dir, log=None):
    """Copy the vendored tools to ``<work>/run`` and return the layout dict."""
    if not os.path.isdir(VENDOR):
        raise RuntimeError("lib/vendor/ is missing -- run 'python -B sync_lib.py'")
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
    h5 = os.path.join(root, "homm5")
    out = os.path.join(h5, "out", "full")
    os.makedirs(out, exist_ok=True)
    if log is not None and copied:
        log("[run] %d tool file(s) refreshed -> %s" % (copied, root))
    return {"root": root, "h5": h5, "out": out,
            "tools": os.path.join(h5, "tools"),
            "scripts": os.path.join(root, "scripts"),
            "extract": os.path.join(h5, "extract", "toe")}


def add_run_paths(paths):
    """Make mirrored tools importable in this process (scripts then tools win)."""
    for key in ("scripts", "tools"):
        p = paths[key]
        if p in sys.path:
            sys.path.remove(p)
        sys.path.insert(0, p)


def tool_cmd(paths, tool, args):
    return [sys.executable, "-B", os.path.join(paths["tools"], tool)] + list(args)


def run_tool(paths, tool, args, log_path, cwd=None, timeout=None,
             env_extra=None, cancel=None, append=False):
    """Run a vendored tool; stdout+stderr go to *log_path*.

    Returns {"returncode", "log", "seconds", "tail", "cancelled"}.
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
    with open(log_path, "a" if append else "w", encoding="utf-8",
              errors="replace", newline="\n") as fh:
        fh.write("$ " + subprocess.list2cmdline(cmd) + "\n")
        fh.flush()
        proc = subprocess.Popen(cmd, cwd=cwd or paths["h5"], stdout=fh,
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
            tail = fh.read()[-2000:]
    except OSError:
        pass
    return {"returncode": proc.returncode, "log": log_path,
            "seconds": round(time.time() - t0, 3), "tail": tail,
            "cancelled": killed}
