#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h6_textures.py -- resolve and extract the textures the models reference.

Resolution rule (``homm6/notes/06-texture-mapping.md`` §3.2, unchanged from
``tools/tex_to_kb.py``): a ``.gobj`` stores the *pre-shipment* ``.tga`` name,
while the shipped asset is the compressed ``.dds`` with the same **stem**, so
the lookup key is the lowercase basename without extension.

Differences from ``tools/tex_extra.py`` (which this replaces for the GUI):

  * it indexes **every** ``.orc`` in the install, so a mod's texture archive is
    part of the search space (``tex_to_kb.ArchiveSet`` only opens the seven
    retail texture archives);
  * it extracts exactly the roles the pipeline consumes -- ``diff``, ``spec``
    and ``emis`` plus the role-suffix-free albedo fallback -- not every role a
    ``.gobj`` mentions.  ``norm`` / ``mask`` / ``env`` are never written into a
    ``.bma`` (normals are deliberately not shipped, see
    ``homm6/spec/material-families.md`` §11), so extracting them would only
    bloat the output with files no ``.bma`` references;
  * it keeps the reference's own spelling for the output file name, so the name
    in ``texture/New`` is exactly the name the ``.bma`` carries.

Payloads are byte-faithful: a ``.dds`` is copied verbatim (no re-encode), a
``.tga`` goes through ``tex_to_kb.tga_to_dds(..., "keep")`` -- the same call the
verified pipeline used.
"""
from __future__ import annotations

import collections
import os

from h6_inventory import archive_rank

TEX_EXT = (".dds", ".tga", ".bmp")
EXT_PREF = {".dds": 0, ".tga": 1, ".bmp": 2}


def _entry_ext(name):
    return os.path.splitext(name)[1].lower()


def build_index(archive_paths, on_progress=None):
    """stem(lower) -> (archive_path, archive_name, header), best candidate."""
    import orc_io

    index = {}
    total = len(archive_paths)
    for n, path in enumerate(archive_paths, 1):
        name = os.path.basename(path)
        if on_progress:
            on_progress(n, total, name)
        try:
            with orc_io.OrcArchive(path) as arc:
                for hdr in arc.iter_entries():
                    entry = hdr["name"].replace("\\", "/")
                    ext = _entry_ext(entry)
                    if ext not in EXT_PREF:
                        continue
                    stem = os.path.splitext(entry.rsplit("/", 1)[-1])[0].lower()
                    cand = (EXT_PREF[ext], archive_rank(name),
                            entry.lower(), path, name, hdr)
                    old = index.get(stem)
                    if old is None or cand[:3] < old[:3]:
                        index[stem] = cand
        except Exception:                              # noqa: BLE001
            continue                                   # broken mod archive
    return {k: v[3:] for k, v in index.items()}


# Roles ``tools/mat_plan.py`` actually reads: ``diff``/``emis`` pixel
# statistics drive the decision, ``spec`` is the family switch.  Keep this in
# sync with ``mat_plan.decide()`` if the rule ever changes.
CONSUMED_ROLES = ("diff", "spec", "emis")


def _plain_texture(row):
    """First role-suffix-free name in ``all`` (mirrors mat_plan.plain_texture).

    A material without a ``diff`` role uses that name as its albedo, so it has
    to be extracted even though it is not under a named role.
    """
    for t in row.get("all") or []:
        low = t.lower()
        if not any(s in low for s in ("_diff", "_norm", "_spec", "_emis",
                                      "_env", "_mask")):
            return t
    return ""


def needed_from_scan(mat_scan):
    """The texture names the pipeline will actually consume.

    Only the ``diff`` / ``spec`` / ``emis`` roles plus the albedo fallback are
    needed; extracting every name in ``all`` (notably ``norm``) would ship
    textures no ``.bma`` references and inflate the output by ~1.5 GB.
    """
    names = set()
    for rows in (mat_scan.get("units") or {}).values():
        for row in rows:
            tex = row.get("tex") or {}
            for role in CONSUMED_ROLES:
                t = tex.get(role)
                if t:
                    names.add(t)
            plain = _plain_texture(row)
            if plain:
                names.add(plain)
    return sorted(names)


def extract(names, index, out_dir, on_progress=None, cancel=None):
    """Write the resolvable textures into *out_dir*; report the rest."""
    import orc_io
    import tex_to_kb as T

    os.makedirs(out_dir, exist_ok=True)
    have = {f.casefold() for f in os.listdir(out_dir)}
    written = reused = 0
    missing, failed, conflicts = [], [], []
    used_by_lower = {}
    open_arcs = {}
    total = len(names)
    try:
        for n, name in enumerate(names, 1):
            if cancel and cancel():
                break
            key = name.casefold()
            if key in have:
                reused += 1
                continue
            if key in used_by_lower:
                conflicts.append({"name": name,
                                  "same_file_as": used_by_lower[key]})
                continue
            stem = os.path.splitext(os.path.basename(name))[0].lower()
            hit = index.get(stem)
            if not hit:
                missing.append(name)
                continue
            arc_path, arc_name, hdr = hit
            try:
                arc = open_arcs.get(arc_path)
                if arc is None:
                    arc = orc_io.OrcArchive(arc_path)
                    open_arcs[arc_path] = arc
                raw = arc.payload(hdr)
                ext = _entry_ext(hdr["name"])
                if ext == ".dds":
                    data = raw                       # byte-faithful, no re-encode
                else:
                    data, _fmt = T.tga_to_dds(raw, "keep")
                dst = os.path.join(out_dir, name)
                tmp = dst + ".tmp"
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, dst)
                have.add(key)
                used_by_lower[key] = name
                written += 1
            except Exception as exc:                 # noqa: BLE001
                failed.append({"name": name,
                               "error": "%s: %s" % (type(exc).__name__, exc)})
            if on_progress and (n % 25 == 0 or n == total):
                on_progress(n, total, name)
    finally:
        for arc in open_arcs.values():
            try:
                arc.close()
            except Exception:                        # noqa: BLE001
                pass
    return {"written": written, "reused": reused, "missing": missing,
            "failed": failed, "case_conflicts": conflicts,
            "out_dir": out_dir, "requested": len(names)}


def audit(bma_dir, tex_dir):
    """Which names do the built ``.bma`` files reference but not ship?"""
    import bma_model

    have = {f.casefold() for f in os.listdir(tex_dir)} if os.path.isdir(tex_dir) else set()
    need = collections.Counter()
    unreadable = []
    for f in sorted(os.listdir(bma_dir)) if os.path.isdir(bma_dir) else []:
        if not f.lower().endswith(".bma"):
            continue
        try:
            model = bma_model.Model(os.path.join(bma_dir, f))
        except Exception as exc:                     # noqa: BLE001
            unreadable.append({"bma": f, "error": "%s: %s"
                               % (type(exc).__name__, exc)})
            continue
        for attr in ("tex_names", "tex_spec_names", "tex_env_names",
                     "tex_lumi_names"):
            for t in (getattr(model, attr, None) or []):
                if t:
                    need[t.casefold()] += 1
    missing = sorted({k: v for k, v in need.items() if k not in have}.items(),
                     key=lambda kv: (-kv[1], kv[0]))
    return {"referenced": len(need),
            "present": len(need) - len(missing),
            "missing": [{"name": k, "references": v} for k, v in missing],
            "unreadable_bma": unreadable}
