#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h6_inventory.py -- enumerate *every* model in a HoMM6 install.

This is the GUI's own source-discovery step.  It is deliberately **not**
``homm6/tools/restart_inventory.py``: that tool encodes the fixed six-archive
population of one specific retail install (2562 raw identities, 2561 selected,
one deferred conflict) because the v4 delivery had to be byte-comparable.

The GUI must instead work on *any* install, including one with mods:

  * every ``*.orc`` under the game directory is scanned (root level, plus
    ``mods/``-style sub-folders, depth <= 2);
  * every ``.gobj`` entry below an ``object/`` path counts, not only
    ``object/high/new/`` (a mod may add its own subtree);
  * duplicates are resolved deterministically by archive priority and every
    conflict is reported instead of being silently dropped;
  * a mod that adds a brand-new unit is simply part of the population -- there
    is no hard-coded count anywhere.

Policy carried over from the verified pipeline
(``homm6/spec/gobj-format.md`` §9.2/§9.3):

  * raw identity = entry basename without extension, exact Unicode string;
  * safe name = ``re.sub(r"[^A-Za-z0-9_.-]", "_", raw_stem)`` -- the same rule
    as ``gobj_to_bsa.safe()``, so the ``.bma`` and its ``.bsa`` pair by name;
  * archive priority ``Data1 > Data18 > Data12 > Data8 > Data15 > Data16``,
    then any other ``Data*.orc`` by number, then extra archives alphabetically;
  * ``Pet_Alma`` stays deferred (Data15/Data16 payload conflict, explicitly
    deferred by the approved v4 task) -- it is reported, not converted.
"""
from __future__ import annotations

import collections
import datetime as dt
import os
import re

from h6_common import atomic_json, sha256_bytes, sha256_file

BASE_ARCHIVES = ("Data1.orc", "Data18.orc", "Data12.orc", "Data8.orc",
                 "Data15.orc", "Data16.orc")
BASE_RANK = {name.lower(): i for i, name in enumerate(BASE_ARCHIVES)}
DEFERRED_RAW_STEMS = {"Pet_Alma"}
GOBJ_EXT = ".gobj"
MAX_SCAN_DEPTH = 3          # root + up to three sub-levels (Mods/x/Data/y.orc)


# ---------------------------------------------------------------- discovery
def safe_name(raw_stem):
    """Same filename rule as ``gobj_to_bsa.safe`` (documented in spec §9.2)."""
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw_stem)


def archive_rank(name):
    """Sort key for archive priority (lower wins)."""
    low = name.lower()
    if low in BASE_RANK:
        return (0, BASE_RANK[low], low)
    m = re.fullmatch(r"data(\d*)\.orc", low)
    if m:
        return (1, int(m.group(1) or 0), low)
    return (2, 0, low)


def discover_archives(game_dir):
    """All ``*.orc`` under the install (root first, then mods-style subdirs)."""
    game_dir = os.path.abspath(game_dir)
    found = []
    for dirpath, dirnames, filenames in os.walk(game_dir):
        depth = os.path.relpath(dirpath, game_dir).count(os.sep)
        if dirpath != game_dir:
            depth += 1
        if depth > MAX_SCAN_DEPTH:
            dirnames[:] = []
            continue
        # never descend into the huge asset folders that cannot hold .orc
        dirnames[:] = [d for d in dirnames
                       if d.lower() not in ("sound", "localization",
                                            "cutscene", "sourceassets")]
        for f in filenames:
            if f.lower().endswith(".orc"):
                found.append(os.path.join(dirpath, f))
    found.sort(key=lambda p: (archive_rank(os.path.basename(p)),
                              os.path.relpath(p, game_dir).lower()))
    return found


# ---------------------------------------------------------------- scanning
def scan(game_dir, on_progress=None):
    """Hash every candidate ``.gobj`` payload in every archive.

    Returns ``{"archives": [...], "occurrences": [...], "skipped": [...]}``.
    A broken archive is recorded and skipped; it never aborts the scan (a mod
    file that the game itself cannot read must not stop the conversion).
    """
    import orc_io                                  # vendored, injected on sys.path

    game_dir = os.path.abspath(game_dir)
    paths = discover_archives(game_dir)
    if not paths:
        raise RuntimeError("no .orc archive found under %s" % game_dir)

    archives, occurrences, skipped = [], [], []
    total = len(paths)
    for n, path in enumerate(paths, 1):
        name = os.path.basename(path)
        if on_progress:
            on_progress(n, total, name)
        row = {"name": name, "path": path,
               "bytes": os.path.getsize(path),
               "entries": 0, "gobj_entries": 0, "prefixes": {},
               "error": None}
        prefixes = collections.Counter()
        try:
            with orc_io.OrcArchive(path) as arc:
                for hdr in arc.iter_entries():
                    row["entries"] += 1
                    entry = hdr["name"].replace("\\", "/").lstrip("/")
                    low = entry.lower()
                    if not low.endswith(GOBJ_EXT):
                        continue
                    if not (low.startswith("object/") or "/object/" in low):
                        if len(skipped) < 40:
                            skipped.append({"archive": name, "entry": entry,
                                            "reason": "outside object/"})
                        continue
                    payload = arc.payload(hdr)     # validates size + CRC32
                    digest = sha256_bytes(payload)
                    raw_name = entry.rsplit("/", 1)[-1]
                    raw_stem = raw_name[: -len(GOBJ_EXT)]
                    prefixes["/".join(entry.split("/")[:3])] += 1
                    row["gobj_entries"] += 1
                    occurrences.append({
                        "archive": name,
                        "archive_path": path,
                        "entry_name": entry,
                        "header_offset": hdr["offset"],
                        "data_offset": hdr.get("data_offset"),
                        "method": hdr.get("method"),
                        "comp_size": hdr.get("comp_size"),
                        "uncomp_size": hdr.get("uncomp_size"),
                        "crc32": "0x%08x" % (hdr.get("crc") or 0),
                        "sha256": digest,
                        "raw_name": raw_name,
                        "raw_stem": raw_stem,
                        "safe_name": safe_name(raw_stem),
                    })
        except Exception as exc:                        # noqa: BLE001
            row["error"] = "%s: %s" % (type(exc).__name__, exc)
        row["prefixes"] = dict(prefixes.most_common(8))
        archives.append(row)
    return {"archives": archives, "occurrences": occurrences,
            "skipped": skipped}


# ---------------------------------------------------------------- selection
def _occ_key(occ):
    return (archive_rank(occ["archive"]), occ["header_offset"])


def select(occurrences):
    """Group by raw identity and pick one payload per identity."""
    groups = collections.defaultdict(list)
    for occ in occurrences:
        groups[occ["raw_stem"]].append(occ)

    selected, excluded, conflicts = [], [], []
    for raw_stem in sorted(groups):
        occs = sorted(groups[raw_stem], key=_occ_key)
        hashes = {o["sha256"] for o in occs}
        if len(occs) == 1:
            classification = "unique"
        elif len(hashes) == 1:
            classification = "identical"
        else:
            classification = "conflicting"
        chosen = occs[0]
        if raw_stem in DEFERRED_RAW_STEMS:
            excluded.append({
                "raw_stem": raw_stem,
                "safe_name": safe_name(raw_stem),
                "classification": classification,
                "reason": "deferred_by_policy (gobj-format.md 9.3)",
                "occurrences": occs,
            })
            continue
        row = {
            "raw_stem": raw_stem,
            "safe_name": safe_name(raw_stem),
            "classification": classification,
            "selection_basis": ("archive_priority" if classification != "conflicting"
                                else "archive_priority_over_conflict"),
            "occurrences": occs,
            "selected_source": chosen,
        }
        selected.append(row)
        if classification == "conflicting":
            conflicts.append({
                "raw_stem": raw_stem,
                "safe_name": row["safe_name"],
                "chosen": {"archive": chosen["archive"],
                           "entry_name": chosen["entry_name"],
                           "sha256": chosen["sha256"],
                           "uncomp_size": chosen["uncomp_size"]},
                "others": [{"archive": o["archive"],
                            "entry_name": o["entry_name"],
                            "sha256": o["sha256"],
                            "uncomp_size": o["uncomp_size"]}
                           for o in occs[1:]],
            })

    # safe-name collisions (two different raw stems -> one Windows filename)
    by_safe = collections.defaultdict(list)
    for row in selected:
        by_safe[row["safe_name"].casefold()].append(row)
    collisions, keep = [], []
    for key, rows in sorted(by_safe.items()):
        if len(rows) == 1:
            keep.append(rows[0])
            continue
        rows.sort(key=lambda r: (_occ_key(r["selected_source"]),
                                 r["raw_stem"]))
        keep.append(rows[0])
        collisions.append({
            "safe_name": rows[0]["safe_name"],
            "kept_raw_stem": rows[0]["raw_stem"],
            "dropped_raw_stems": [r["raw_stem"] for r in rows[1:]],
        })
    keep.sort(key=lambda r: r["safe_name"])
    return {"selected": keep, "excluded": excluded, "conflicts": conflicts,
            "collisions": collisions}


# ---------------------------------------------------------------- extraction
def extract(selected, dest_dir, on_progress=None):
    """Write every selected payload to ``<dest>/<safe_name>.gobj`` (verified)."""
    import orc_io

    os.makedirs(dest_dir, exist_ok=True)
    by_archive = collections.defaultdict(list)
    statuses = {}
    for row in selected:
        src = row["selected_source"]
        dst = os.path.join(dest_dir, row["safe_name"] + GOBJ_EXT)
        if os.path.isfile(dst) and sha256_file(dst) == src["sha256"]:
            statuses[row["safe_name"]] = {"path": dst, "sha256": src["sha256"],
                                          "mode": "reused_existing"}
            continue
        by_archive[src["archive"]].append((row, src, dst))

    done = 0
    total = sum(len(v) for v in by_archive.values())
    for archive_name in sorted(by_archive, key=archive_rank):
        items = by_archive[archive_name]
        by_offset = {src["header_offset"]: (row, src, dst)
                     for row, src, dst in items}
        archive_path = items[0][1]["archive_path"]
        with orc_io.OrcArchive(archive_path) as arc:
            for hdr in arc.iter_entries():
                item = by_offset.get(hdr["offset"])
                if item is None:
                    continue
                row, src, dst = item
                data = arc.payload(hdr)
                digest = sha256_bytes(data)
                if digest != src["sha256"]:
                    raise RuntimeError(
                        "payload hash changed while extracting %s from %s"
                        % (row["raw_stem"], archive_name))
                tmp = dst + ".tmp-%d" % os.getpid()
                try:
                    with open(tmp, "wb") as fh:
                        fh.write(data)
                    os.replace(tmp, dst)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                statuses[row["safe_name"]] = {"path": dst, "sha256": digest,
                                              "mode": "archive_payload"}
                done += 1
                if on_progress and done % 25 == 0:
                    on_progress(done, total, archive_name)
    missing = [r["safe_name"] for r in selected
               if r["safe_name"] not in statuses]
    if missing:
        raise RuntimeError("selected file(s) not extracted: %s"
                           % ", ".join(missing[:10]))
    modes = collections.Counter(v["mode"] for v in statuses.values())
    return {"files": len(statuses), "modes": dict(modes),
            "root": dest_dir, "status": "PASS"}


# ---------------------------------------------------------------- report
def build(game_dir, out_dir, on_progress=None):
    """Scan + select, returning the report dict that also goes to JSON."""
    scanned = scan(game_dir, on_progress=on_progress)
    picked = select(scanned["occurrences"])
    counts = collections.Counter(
        row["classification"] for row in picked["selected"])
    report = {
        "schema_version": 2,
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "game": os.path.abspath(game_dir),
        "out": os.path.abspath(out_dir),
        "policy": {
            "base_archives": list(BASE_ARCHIVES),
            "archive_priority": "base order, then other Data*.orc by number, "
                                "then extra (mod) archives alphabetically",
            "deferred": sorted(DEFERRED_RAW_STEMS),
            "gobj_scope": "any *.gobj below an object/ path",
        },
        "archives": scanned["archives"],
        "skipped_entries": scanned["skipped"],
        "counts": {
            "archives": len(scanned["archives"]),
            "occurrences": len(scanned["occurrences"]),
            "raw_identities": len({o["raw_stem"]
                                   for o in scanned["occurrences"]}),
            "selected": len(picked["selected"]),
            "unique": counts["unique"],
            "identical": counts["identical"],
            "conflicting": counts["conflicting"],
            "excluded": len(picked["excluded"]),
            "conflicts_resolved": len(picked["conflicts"]),
            "safe_name_collisions": len(picked["collisions"]),
        },
        "conflicts": picked["conflicts"],
        "collisions": picked["collisions"],
        "excluded": picked["excluded"],
        "selected": picked["selected"],
    }
    if not report["selected"]:
        raise RuntimeError("no .gobj model found under %s" % game_dir)
    return report


def write(report, path):
    atomic_json(path, report)
    return path
