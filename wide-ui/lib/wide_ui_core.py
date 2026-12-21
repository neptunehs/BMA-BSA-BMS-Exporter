#!/usr/bin/env python3
"""Wide UI migration kernel (Tk-free).

Takes a mod session folder and the game tree it is installed in, and produces the
mod's UI schemes for every resolution the game update added:

    * the mod's ``config.txt`` -> its ``forms`` table are resolved through the
      engine's basename rules (loose files in any folder, or ``.kfs`` members);
    * each mod ``*.ui`` basename is resolved the same way;
    * the game's own ``forms`` table and the vanilla old/new ``.ui`` baselines come
      from the game tree (``sessions/<session>/…`` and ``data/data.kfs``);
    * objects shared with the vanilla baseline are migrated with the vanilla
      old -> new rect transform (the mod's own layout tweaks are preserved),
      property changes made by the update are carried over when the mod did not
      replace that property itself, mod-only objects are placed from nearby
      vanilla transform samples, objects the update removed are dropped, objects
      the mod removed stay removed, and objects the update added are appended.

Output policy (this is the GUI contract, not a staging overlay):

    * a generated file whose basename already exists as a loose file under the
      mod folder overwrites that file in place (a second same-name copy in another
      folder would be an order-dependent tie for the engine);
    * otherwise it is written to ``<mod>/wideui/<name>``;
    * every overwritten file keeps a one-shot ``.bak_wide_ui`` copy;
    * the report is always ``<mod>/wideui/wide_ui_report.json``.

Everything is read-only until the final write step, and the game tree outside the
mod folder is never written.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import kb_vfs
from kb_vfs import (
    Resolver,
    container_kind,
    iter_loose,
    key_of,
    read_members,
)

EPS = 0.1
NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")
RES_NAME_RE = re.compile(r"^(.+)_(\d+x\d+)\.ui$", re.I)

#: Folder (inside the mod) that receives files which have no same-name original.
WIDEUI_DIR = "wideui"
REPORT_NAME = "wide_ui_report.json"
BACKUP_SUFFIX = ".bak_wide_ui"

#: The one user-facing failure text.  Every lookup failure in the chain below
#: means the same thing: the chosen mod folder does not resolve its own resources
#: inside the chosen game tree, so ask the user to put the mod folder into the
#: game directory and pick that game's directory.
REQUIRED_ERROR_TEXT = "请将mod文件夹放入游戏目录后再选择游戏目录下的对应文件。"


class LookupMissingError(RuntimeError):
    """A resource in the lookup chain could not be found / is not the mod's own."""

    def __init__(self, detail: str = ""):
        self.detail = detail
        super().__init__(REQUIRED_ERROR_TEXT)


# ---------------------------------------------------------------------------
# .ui parsing / serialization
# ---------------------------------------------------------------------------


@dataclass
class UIObject:
    type: str
    name: str
    rect: Optional[Tuple[float, float, float, float]]
    lines: List[str]
    pos_idx: Optional[int] = None
    start_idx: int = 0
    end_idx: int = 0

    def prop_map(self) -> Dict[Tuple[str, int], Tuple[int, str]]:
        out: Dict[Tuple[str, int], Tuple[int, str]] = {}
        counts: Dict[str, int] = {}
        for idx, line in enumerate(self.lines):
            s = line.strip()
            if not s:
                continue
            if s.startswith(
                ("gui_object_begin", "gui_object_end", "gui_object_name", "gui_object_position")
            ):
                continue
            tok = s.split()[0]
            n = counts.get(tok, 0)
            counts[tok] = n + 1
            out[(tok, n)] = (idx, line)
        return out


@dataclass
class UIFile:
    width: int
    height: int
    header_line: str
    header_idx: int
    lines: List[str]
    objects: List[UIObject]
    newline: str = "\r\n"
    bom: bool = False
    trailing_newline: bool = True

    @property
    def object_map(self) -> Dict[Tuple[str, str, int], UIObject]:
        return keyed_objects(self.objects)


def decode_ui(data: bytes) -> Tuple[str, bool]:
    bom = data.startswith(b"\xef\xbb\xbf")
    if bom:
        return data.decode("utf-8-sig"), True
    try:
        return data.decode("utf-8"), False
    except UnicodeDecodeError:
        return data.decode("cp1251"), False


def parse_ui_bytes(data: bytes) -> UIFile:
    text, bom = decode_ui(data)
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith(("\n", "\r"))
    lines = text.splitlines()
    header_idx = -1
    width = height = 0
    header_line = ""
    for idx, line in enumerate(lines):
        m = re.match(r"^\s*gui_begin\s+(\d+)\s+(\d+)\s*$", line)
        if m:
            header_idx = idx
            width, height = int(m.group(1)), int(m.group(2))
            header_line = line
            break

    objects: List[UIObject] = []
    i = 0
    while i < len(lines):
        m = re.match(r"^\s*gui_object_begin\s+(\S+)", lines[i])
        if not m:
            i += 1
            continue
        start = i
        typ = m.group(1)
        j = i + 1
        while j < len(lines) and not re.match(r"^\s*gui_object_end\s*$", lines[j]):
            j += 1
        if j >= len(lines):
            raise ValueError(f"unterminated gui_object_begin {typ} at line {i + 1}")
        block = lines[start : j + 1]
        name = ""
        pos_idx: Optional[int] = None
        rect: Optional[Tuple[float, float, float, float]] = None
        for k, line in enumerate(block):
            s = line.strip()
            nm = re.search(r'gui_object_name\s+"([^"]*)"', s)
            if nm and not name:
                name = nm.group(1)
            if s.startswith("gui_object_position"):
                nums = NUM_RE.findall(s)
                if len(nums) >= 4:
                    pos_idx = k
                    rect = tuple(float(x) for x in nums[:4])  # type: ignore
        objects.append(
            UIObject(
                type=typ,
                name=name,
                rect=rect,
                lines=block,
                pos_idx=pos_idx,
                start_idx=start,
                end_idx=j,
            )
        )
        i = j + 1

    if header_idx < 0:
        raise ValueError("no gui_begin header")
    return UIFile(
        width=width,
        height=height,
        header_line=header_line,
        header_idx=header_idx,
        lines=lines,
        objects=objects,
        newline=newline,
        bom=bom,
        trailing_newline=trailing,
    )


def keyed_objects(objects: Sequence[UIObject]) -> Dict[Tuple[str, str, int], UIObject]:
    counts: Dict[Tuple[str, str], int] = {}
    out: Dict[Tuple[str, str, int], UIObject] = {}
    for obj in objects:
        base = (obj.name, obj.type)
        n = counts.get(base, 0)
        counts[base] = n + 1
        out[(obj.name, obj.type, n)] = obj
    return out


def format_number(value: float, original_token: str = "") -> str:
    # Shipped .ui positions are integer pixel coordinates, so generated
    # coordinates stay integers too (rounded to the nearest pixel).
    return str(int(round(value)))


def replace_position_line(line: str, rect: Tuple[float, float, float, float]) -> str:
    matches = list(NUM_RE.finditer(line))
    if len(matches) < 4:
        return line
    out = []
    last = 0
    for idx, m in enumerate(matches):
        out.append(line[last : m.start()])
        if idx < 4:
            out.append(format_number(rect[idx], m.group(0)))
        else:
            out.append(m.group(0))
        last = m.end()
    out.append(line[last:])
    return "".join(out)


def serialize_ui(ui: UIFile, width: int, height: int, objects: Sequence[UIObject]) -> bytes:
    lines = [f"gui_begin {width} {height}"]
    for obj in objects:
        lines.extend(obj.lines)
    text = ui.newline.join(lines)
    if ui.trailing_newline:
        text += ui.newline
    raw = text.encode("utf-8")
    if ui.bom:
        raw = b"\xef\xbb\xbf" + raw
    return raw


def semantic_object_signature(obj: UIObject) -> Tuple:
    props = sorted(line.strip() for line in obj.lines if line.strip())
    props = [
        p
        for p in props
        if not p.startswith(
            ("gui_object_begin", "gui_object_end", "gui_object_name", "gui_object_position")
        )
    ]
    return (
        obj.type,
        obj.name,
        tuple(round(v, 3) for v in obj.rect) if obj.rect else None,
        tuple(props),
    )


def semantically_equal(a: UIFile, b: UIFile) -> bool:
    if (a.width, a.height) != (b.width, b.height):
        return False
    sa = sorted(semantic_object_signature(o) for o in a.objects)
    sb = sorted(semantic_object_signature(o) for o in b.objects)
    return sa == sb


# ---------------------------------------------------------------------------
# Geometry migration
# ---------------------------------------------------------------------------


def close(a: float, b: float, eps: float = EPS) -> bool:
    return abs(a - b) <= eps


def is_full_canvas(rect: Tuple[float, float, float, float], w: int, h: int) -> bool:
    x1, y1, x2, y2 = rect
    tol_x = max(2.0, 0.03 * w)
    tol_y = max(2.0, 0.05 * h)
    return (
        x1 <= tol_x
        and x2 >= w - tol_x
        and y1 <= tol_y
        and y2 >= h - tol_y
        and (x2 - x1) >= 0.9 * w
        and (y2 - y1) >= 0.9 * h
    )


def transform_axis(
    ma: float, mb: float, oa: float, ob: float, na: float, nb: float
) -> Tuple[float, float]:
    """Map one axis (left/right or top/bottom) from vanilla-old to vanilla-new.

    The mod object's edges are kept as offsets relative to the vanilla object.
    Special case: when the mod already resized an object to the new vanilla size,
    the same resize is not applied twice (that would double-shrink it).
    """
    msize = mb - ma
    osize = ob - oa
    nsize = nb - na

    if close(ma, oa) and close(mb, ob):
        return na, nb

    if close(msize, osize):
        return ma + (na - oa), mb + (nb - ob)

    if close(msize, nsize):
        if close(ma, oa):
            a = na
        elif close(mb, ob):
            a = nb - msize
        else:
            a = na + (ma - oa)
        return a, a + nsize

    return ma + (na - oa), mb + (nb - ob)


@dataclass
class MatchedSample:
    old_rect: Tuple[float, float, float, float]
    new_rect: Tuple[float, float, float, float]


def map_rect(
    m: Tuple[float, float, float, float],
    o: Tuple[float, float, float, float],
    n: Tuple[float, float, float, float],
    w_old: int,
    h_old: int,
    w_new: int,
    h_new: int,
) -> Tuple[Tuple[float, float, float, float], str]:
    if is_full_canvas(o, w_old, h_old) and is_full_canvas(n, w_new, h_new):
        if is_full_canvas(m, w_old, h_old):
            return n, "full_canvas_stretch"
    x1, x2 = transform_axis(m[0], m[2], o[0], o[2], n[0], n[2])
    y1, y2 = transform_axis(m[1], m[3], o[1], o[3], n[1], n[3])
    if close(m[0], o[0]) and close(m[1], o[1]) and close(m[2], o[2]) and close(m[3], o[3]):
        mode = "vanilla"
    elif close(m[2] - m[0], o[2] - o[0]) and close(m[3] - m[1], o[3] - o[1]):
        mode = "translated"
    else:
        mode = "mod_size_preserved"
    return (x1, y1, x2, y2), mode


def map_mod_only_rect(
    m: Tuple[float, float, float, float],
    samples: Sequence[MatchedSample],
    w_old: int,
    h_old: int,
    w_new: int,
    h_new: int,
) -> Tuple[Tuple[float, float, float, float], str]:
    if is_full_canvas(m, w_old, h_old):
        return (0.0, 0.0, float(w_new), float(h_new)), "mod_only_full_canvas"
    if not samples:
        dx = (w_new - w_old) / 2.0
        dy = (h_new - h_old) / 2.0
        return (m[0] + dx, m[1] + dy, m[2] + dx, m[3] + dy), "global_center_shift"

    mcx, mcy = (m[0] + m[2]) / 2.0, (m[1] + m[3]) / 2.0
    scored = []
    for s in samples:
        ocx = (s.old_rect[0] + s.old_rect[2]) / 2.0
        ocy = (s.old_rect[1] + s.old_rect[3]) / 2.0
        # Prefer nearby objects of similar size as well.
        osz = max(1.0, (s.old_rect[2] - s.old_rect[0]) + (s.old_rect[3] - s.old_rect[1]))
        msz = max(1.0, (m[2] - m[0]) + (m[3] - m[1]))
        dist = ((mcx - ocx) ** 2 + (mcy - ocy) ** 2) ** 0.5
        size_penalty = abs(osz - msz) * 0.25
        scored.append((dist + size_penalty, s))
    scored.sort(key=lambda x: x[0])
    top = scored[:4]
    weights = [1.0 / (max(1.0, d) ** 2) for d, _ in top]
    wsum = sum(weights)
    deltas = []
    for s in top:
        _, smp = s
        o, n = smp.old_rect, smp.new_rect
        deltas.append((n[0] - o[0], n[1] - o[1], n[2] - o[2], n[3] - o[3]))
    avg = [sum(w * d[i] for w, d in zip(weights, deltas)) / wsum for i in range(4)]
    # Blend with the nearest sample slightly so isolated rows snap consistently.
    nearest = deltas[0]
    frac = 0.65
    d = [(avg[i] * (1.0 - frac) + nearest[i] * frac) for i in range(4)]
    rect = tuple(float(round(v)) for v in (m[0] + d[0], m[1] + d[1], m[2] + d[2], m[3] + d[3]))
    return rect, "mod_only_knn"  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Object migration
# ---------------------------------------------------------------------------


@dataclass
class MigrationStats:
    target: str
    seed: str
    old_baseline: str
    old_canvas: Tuple[int, int]
    new_canvas: Tuple[int, int]
    matched_vanilla: int = 0
    matched_mod_tweaks: int = 0
    mod_only: List[dict] = field(default_factory=list)
    dropped_removed_by_vanilla: List[str] = field(default_factory=list)
    kept_mod_removed_by_mod: List[str] = field(default_factory=list)
    added_by_vanilla: List[str] = field(default_factory=list)
    prop_replacements: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    object_count_in: int = 0
    object_count_out: int = 0


def migrate_object_lines(
    m_obj: UIObject,
    o_obj: Optional[UIObject],
    n_obj: Optional[UIObject],
    rect: Tuple[float, float, float, float],
    stats: MigrationStats,
) -> List[str]:
    lines = list(m_obj.lines)
    if m_obj.pos_idx is not None:
        lines[m_obj.pos_idx] = replace_position_line(lines[m_obj.pos_idx], rect)

    if o_obj is not None and n_obj is not None:
        om = o_obj.prop_map()
        nm = n_obj.prop_map()
        mm = m_obj.prop_map()
        for key, (midx, mline) in mm.items():
            if key not in om or key not in nm:
                continue
            _, oline = om[key]
            _, nline = nm[key]
            if oline.strip() == nline.strip():
                continue
            if mline.strip() == oline.strip():
                lines[midx] = nline
                stats.prop_replacements.append(
                    {"object": m_obj.name, "key": key[0], "from": oline.strip(), "to": nline.strip()}
                )
    return lines


def migrate_ui(
    mod_bytes: bytes,
    old_bytes: bytes,
    new_bytes: bytes,
    target: str,
    seed: str,
    old_baseline: str,
) -> Tuple[bytes, MigrationStats]:
    M = parse_ui_bytes(mod_bytes)
    O = parse_ui_bytes(old_bytes)
    N = parse_ui_bytes(new_bytes)
    stats = MigrationStats(
        target=target,
        seed=seed,
        old_baseline=old_baseline,
        old_canvas=(O.width, O.height),
        new_canvas=(N.width, N.height),
    )
    stats.object_count_in = len(M.objects)

    ok = O.object_map
    nk = N.object_map

    # Vanilla transform samples for mod-only nearest-neighbour placement.
    samples: List[MatchedSample] = []
    for k, o_obj in ok.items():
        if k in nk and o_obj.rect and nk[k].rect:
            samples.append(MatchedSample(o_obj.rect, nk[k].rect))

    entries: List[dict] = []
    output_keys: set = set()
    for m_obj in M.objects:
        entries.append({"obj": m_obj, "key": None})
    counts: Dict[Tuple[str, str], int] = {}
    for entry in entries:
        o: UIObject = entry["obj"]
        base = (o.name, o.type)
        n = counts.get(base, 0)
        counts[base] = n + 1
        entry["key"] = (o.name, o.type, n)

    out_entries: List[dict] = []
    for entry in entries:
        m_obj: UIObject = entry["obj"]
        k = entry["key"]
        if k in nk and k in ok and m_obj.rect is not None:
            new_rect, mode = map_rect(
                m_obj.rect,
                ok[k].rect,  # type: ignore[arg-type]
                nk[k].rect,  # type: ignore[arg-type]
                O.width,
                O.height,
                N.width,
                N.height,
            )
            new_lines = migrate_object_lines(m_obj, ok[k], nk[k], new_rect, stats)
            new_obj = UIObject(
                type=m_obj.type,
                name=m_obj.name,
                rect=new_rect,
                lines=new_lines,
                pos_idx=m_obj.pos_idx,
            )
            out_entries.append({"key": k, "obj": new_obj})
            output_keys.add(k)
            if mode == "vanilla":
                stats.matched_vanilla += 1
            else:
                stats.matched_mod_tweaks += 1
        elif k in ok and k not in nk:
            # Removed by the update -> drop it (the mod copy is based on old UI).
            stats.dropped_removed_by_vanilla.append(m_obj.name)
        elif k in nk and k not in ok:
            # Rare: the mod has an object with the same key as a newly added one.
            if m_obj.rect and nk[k].rect:
                new_rect = nk[k].rect
            else:
                new_rect = m_obj.rect  # type: ignore[assignment]
            new_lines = migrate_object_lines(m_obj, None, nk[k], new_rect, stats)  # type: ignore[arg-type]
            new_obj = UIObject(
                type=m_obj.type,
                name=m_obj.name,
                rect=new_rect,
                lines=new_lines,
                pos_idx=m_obj.pos_idx,
            )
            out_entries.append({"key": k, "obj": new_obj})
            output_keys.add(k)
            stats.matched_mod_tweaks += 1
        else:
            # Mod-only object (or an object with no position).
            if m_obj.rect is not None:
                new_rect, mode = map_mod_only_rect(
                    m_obj.rect, samples, O.width, O.height, N.width, N.height
                )
            else:
                new_rect = None  # type: ignore[assignment]
                mode = "no_position"
            new_lines = (
                migrate_object_lines(m_obj, None, None, new_rect, stats)
                if new_rect
                else list(m_obj.lines)
            )
            new_obj = UIObject(
                type=m_obj.type,
                name=m_obj.name,
                rect=new_rect,
                lines=new_lines,
                pos_idx=m_obj.pos_idx,
            )
            out_entries.append({"key": k, "obj": new_obj})
            output_keys.add(k)
            stats.mod_only.append(
                {
                    "name": m_obj.name,
                    "type": m_obj.type,
                    "mode": mode,
                    "from": list(m_obj.rect) if m_obj.rect else None,
                    "to": list(new_rect) if new_rect else None,
                }
            )

    # Objects the mod deleted from the old vanilla UI stay deleted if they existed
    # in the old vanilla UI.  Objects newly introduced by the update are added,
    # each inserted after its nearest preceding surviving sibling.
    n_counts: Dict[Tuple[str, str], int] = {}
    for n_obj in N.objects:
        base = (n_obj.name, n_obj.type)
        idx = n_counts.get(base, 0)
        n_counts[base] = idx + 1
        k = (n_obj.name, n_obj.type, idx)
        if k in ok:
            if k not in output_keys:
                stats.kept_mod_removed_by_mod.append(n_obj.name)
            continue
        if k in output_keys:
            continue
        new_obj = UIObject(
            type=n_obj.type,
            name=n_obj.name,
            rect=n_obj.rect,
            lines=list(n_obj.lines),
            pos_idx=n_obj.pos_idx,
        )
        insert_at = 0
        try:
            n_keys_order = list(nk.keys())
            n_pos = n_keys_order.index(k)
        except ValueError:
            n_pos = len(nk)
        prev_found = False
        for j in range(n_pos - 1, -1, -1):
            prev_k = list(nk.keys())[j]
            for out_i, e in enumerate(out_entries):
                if e["key"] == prev_k:
                    insert_at = out_i + 1
                    prev_found = True
                    break
            if prev_found:
                break
        if not prev_found:
            for j in range(n_pos + 1, len(nk)):
                next_k = list(nk.keys())[j]
                found = False
                for out_i, e in enumerate(out_entries):
                    if e["key"] == next_k:
                        insert_at = out_i
                        found = True
                        break
                if found:
                    break
        out_entries.insert(insert_at, {"key": k, "obj": new_obj})
        output_keys.add(k)
        stats.added_by_vanilla.append(n_obj.name)

    out_objects = [e["obj"] for e in out_entries]
    stats.object_count_out = len(out_objects)
    out_bytes = serialize_ui(M, N.width, N.height, out_objects)
    return out_bytes, stats


# ---------------------------------------------------------------------------
# Baseline repair (known official wide-UI anchor typos)
# ---------------------------------------------------------------------------


def repair_baseline_defects_bytes(data: bytes) -> Tuple[bytes, List[dict]]:
    """Repair known structural defects in a UI scheme.

    The 2026 wide-screen vanilla arena UI schemes position ``b_spec_e_2``
    (the frame the engine attaches skill-2 cooldown icons to) 100 logical
    pixels left of ``b_spec_r_2``.  The invariant is that every
    ``b_spec_e_N`` anchor is a zero-sized picture at the top-left of its
    matching ``b_spec_r_N`` backing picture.  Repair violations while
    preserving every other line byte-for-byte.
    """
    ui = parse_ui_bytes(data)
    by_lower = {
        (key[0].lower(), key[1].lower(), key[2]): obj
        for key, obj in keyed_objects(ui.objects).items()
    }
    repaired_objects: List[UIObject] = []
    repairs: List[dict] = []

    for obj in ui.objects:
        m = re.fullmatch(r"b_spec_e_(\d+)", obj.name, re.I)
        if m and obj.type.lower() == "picture" and obj.rect is not None:
            r_name = f"b_spec_r_{m.group(1)}".lower()
            backing = by_lower.get((r_name, "picture", 0))

            if backing is not None and backing.rect is not None:
                expected = (
                    backing.rect[0],
                    backing.rect[1],
                    backing.rect[0],
                    backing.rect[1],
                )
                if any(abs(obj.rect[i] - expected[i]) > EPS for i in range(4)):
                    lines = list(obj.lines)
                    if obj.pos_idx is not None:
                        lines[obj.pos_idx] = replace_position_line(lines[obj.pos_idx], expected)
                    new_obj = UIObject(
                        type=obj.type,
                        name=obj.name,
                        rect=expected,
                        lines=lines,
                        pos_idx=obj.pos_idx,
                        start_idx=obj.start_idx,
                        end_idx=obj.end_idx,
                    )
                    repairs.append(
                        {
                            "object": obj.name,
                            "type": obj.type,
                            "kind": "cooldown_anchor",
                            "before": list(obj.rect),
                            "after": list(expected),
                            "reason": "align b_spec_e_N anchor with b_spec_r_N top-left",
                        }
                    )
                    repaired_objects.append(new_obj)
                    continue
        repaired_objects.append(obj)

    if not repairs:
        return data, []
    out = serialize_ui(ui, ui.width, ui.height, repaired_objects)
    return out, repairs


# ---------------------------------------------------------------------------
# forms table parsing / patching
# ---------------------------------------------------------------------------


@dataclass
class FormBlock:
    name: str
    start: int  # line index of "name {"
    end: int  # line index of "}"
    ui: Optional[str]
    resolutions: Dict[str, str]
    res_order: List[str]


def parse_forms_text(text: str) -> Tuple[List[str], Dict[str, FormBlock]]:
    lines = text.splitlines()
    blocks: Dict[str, FormBlock] = {}
    i = 0
    while i < len(lines):
        m = re.match(r"^\s*([A-Za-z0-9_]+)\s*\{\s*$", lines[i])
        if not m:
            i += 1
            continue
        name = m.group(1)
        start = i
        j = i + 1
        while j < len(lines) and not re.match(r"^\s*\}\s*$", lines[j]):
            j += 1
        ui: Optional[str] = None
        resolutions: Dict[str, str] = {}
        res_order: List[str] = []
        for line in lines[start + 1 : j]:
            s = line.strip()
            if not s or s.startswith("//"):
                continue
            um = re.match(r"^ui\s*=\s*(\S+)", s)
            if um:
                ui = um.group(1)
                continue
            rm = re.match(r"^(\d+x\d+)\s*=\s*(\S+)", s)
            if rm:
                res, fn = rm.group(1), rm.group(2)
                if res not in resolutions:
                    res_order.append(res)
                resolutions[res] = fn
        blocks[name] = FormBlock(
            name=name,
            start=start,
            end=j,
            ui=ui,
            resolutions=resolutions,
            res_order=res_order,
        )
        i = j + 1
    return lines, blocks


def decode_text_file(data: bytes) -> Tuple[str, str, bool]:
    """Return (text, encoding, bom)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8", True
    try:
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        return data.decode("cp1251"), "cp1251", False


@dataclass
class FormsPatchResult:
    bytes: bytes
    added: List[dict]
    warnings: List[str]


def patch_forms(
    mod_bytes: bytes,
    game_text: str,
) -> FormsPatchResult:
    text, encoding, bom = decode_text_file(mod_bytes)
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith(("\n", "\r"))
    lines, mod_blocks = parse_forms_text(text)
    _, game_blocks = parse_forms_text(game_text)

    warnings: List[str] = []
    added: List[dict] = []

    out_lines: List[str] = []
    i = 0
    while i < len(lines):
        block = next((b for b in mod_blocks.values() if b.start == i), None)
        if block is None:
            out_lines.append(lines[i])
            i += 1
            continue
        out_lines.append(lines[i])  # opening line
        body = lines[block.start + 1 : block.end]
        game_block = game_blocks.get(block.name)
        insert_pairs: List[Tuple[str, str]] = []
        if game_block is not None:
            for res in game_block.res_order:
                if res not in block.resolutions:
                    fn = game_block.resolutions[res]
                    insert_pairs.append((res, fn))
        # Indentation and insertion point (before form=... if present).
        indent = "    "
        for line in body:
            if line.strip().startswith(("ui=", "form=")) or re.match(r"^\s*\d+x\d+\s*=", line):
                leading = line[: len(line) - len(line.lstrip())]
                if leading:
                    indent = leading
                break
        insert_at = -1
        for bi, line in enumerate(body):
            if re.match(r"^\s*\d+x\d+\s*=", line) or re.match(r"^\s*ui\s*=", line):
                insert_at = bi + 1
        if insert_at < 0:
            insert_at = len(body)
            for bi, line in enumerate(body):
                if re.match(r"^\s*form\s*=", line):
                    insert_at = bi
                    break
        for res, fn in insert_pairs:
            body.insert(insert_at, f"{indent}{res}={fn}")
            insert_at += 1
            added.append({"form": block.name, "resolution": res, "file": fn})
        out_lines.extend(body)
        out_lines.append(lines[block.end])
        i = block.end + 1

    if len(mod_blocks) < len(game_blocks):
        missing_forms = sorted(set(game_blocks) - set(mod_blocks))
        if missing_forms:
            warnings.append(
                "new game forms.txt has forms not present in mod forms.txt: "
                + ", ".join(missing_forms)
            )

    out_text = newline.join(out_lines)
    if trailing:
        out_text += newline
    out_bytes = out_text.encode(encoding)
    if bom:
        out_bytes = b"\xef\xbb\xbf" + out_bytes
    return FormsPatchResult(bytes=out_bytes, added=added, warnings=warnings)


# ---------------------------------------------------------------------------
# Game archive / session discovery
# ---------------------------------------------------------------------------


def _path_under(path: str, root: Path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(str(root)))
    except (OSError, ValueError):
        return False
    return p == r or p.startswith(r + os.sep)


def _winner_in_mod(mod_dir: Path, winner_detail: Optional[dict]) -> bool:
    """True when a resolved winner is a file/archive of this mod folder."""
    if not winner_detail or not winner_detail.get("path"):
        return False
    return _path_under(str(winner_detail["path"]), mod_dir)


class GameUIData:
    def __init__(self, data_kfs: Path):
        self.data_kfs = data_kfs
        self.ui_files: Dict[str, bytes] = {}
        try:
            with zipfile.ZipFile(data_kfs) as zf:
                for name in zf.namelist():
                    if name.lower().endswith(".ui"):
                        self.ui_files[name] = zf.read(name)
        except (OSError, zipfile.BadZipFile, KeyError, RuntimeError, ValueError, EOFError,
                zlib.error) as exc:
            raise LookupMissingError("data.kfs unreadable: %s (%s)" % (data_kfs, exc)) from exc

    def get_ui(self, name: str) -> Optional[bytes]:
        for k, v in self.ui_files.items():
            if k.lower() == name.lower():
                return v
        return None


def decode_any_text(data: bytes) -> str:
    """Decode config/forms text (UTF-16 BOM, UTF-8 or cp1251)."""
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", "replace")
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", "replace")
    return decode_text_file(data)[0]


def winner_basename(winner) -> str:
    if winner.kind == "archive":
        return os.path.basename(winner.member.replace("\\", "/"))
    return os.path.basename(winner.path)


def read_winner_bytes(winner) -> Tuple[Optional[bytes], Optional[str]]:
    """Read the winning loose file or ZIP archive member (read-only)."""
    try:
        if winner.kind == "loose":
            return Path(winner.path).read_bytes(), None
        kind = container_kind(winner.path)
        if kind != "zip":
            return None, (
                f"winner archive {winner.path} is {kind or 'unknown'} "
                "(only ZIP members can be read)"
            )
        with zipfile.ZipFile(winner.path) as zf:
            names = set(zf.namelist())
            member = winner.member
            if member in names:
                return zf.read(member), None
            alt = member.replace("\\", "/")
            if alt in names:
                return zf.read(alt), None
            return None, f"member {member!r} not found in {winner.path}"
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def resource_info(rep) -> dict:
    w = rep.winner
    return {
        "requested": rep.key,
        "pair": {"session": rep.session, "sessionadd": rep.sessionadd},
        "pair_source": rep.pair_source,
        "roots": dict(rep.roots),
        "winner": w.describe() if w else None,
        "winner_detail": w.as_dict() if w else None,
        "warnings": list(rep.warnings),
    }


def resolve_resource(resolver: Resolver, filename: str):
    """Resolve a basename through the resolver and read the winner bytes."""
    rep = resolver.resolve(filename)
    info = resource_info(rep)
    if rep.winner is None:
        return rep, None, "no winner (the engine would also miss this key)", info
    raw, err = read_winner_bytes(rep.winner)
    return rep, raw, err, info


FORM_LINE_RE = re.compile(r'^forms\s*=\s*(?:"([^"]+)"|([^\s{}]+))', re.I)


def discover_forms(resolver: Resolver):
    """Resolve config.txt -> its ``forms=...`` target -> winning bytes.

    This mirrors the engine's basename registry: config.txt and the forms table
    may be loose in any folder or inside a session/data .kfs archive.
    """
    _cfg_rep, cfg_raw, cfg_err, cfg_info = resolve_resource(resolver, "config.txt")
    warnings: List[str] = []
    forms_key = "forms.txt"
    if cfg_info.get("winner") is not None:
        if cfg_raw is None:
            warnings.append(f"config.txt winner unreadable: {cfg_err}")
        else:
            cfg_text = decode_any_text(cfg_raw)
            found = None
            for line in cfg_text.splitlines():
                s = line.strip()
                if not s or s.startswith(("//", "#", ";")):
                    continue
                m = FORM_LINE_RE.match(s)
                if m:
                    found = (m.group(1) or m.group(2)).strip()
                    break
            if found:
                forms_key = found
            else:
                warnings.append("config.txt winner has no parseable forms= line; using forms.txt")
    rep, raw, err, info = resolve_resource(resolver, forms_key)
    info["config_txt"] = cfg_info
    info["config_readable"] = cfg_raw is not None
    info["configured_forms_key"] = forms_key
    return rep, raw, err, info, warnings


def load_game_forms(game_root: Path, exclude: str = "") -> Tuple[str, dict]:
    """Locate the game's own forms table using the same lookup rules.

    ``exclude`` is the mod folder's own name: it sits under ``sessions/`` too, so
    it must not be mistaken for the game's session (its config would otherwise
    answer for the game table).
    """
    sessions_dir = game_root / "sessions"
    skip = (exclude or "").strip().lower()
    candidates: List[str] = []
    for name in ("addon", "base"):
        if (sessions_dir / name).is_dir() and name.lower() != skip:
            candidates.append(name)
    if sessions_dir.is_dir():
        for p in sorted(sessions_dir.iterdir()):
            if p.is_dir() and p.name not in candidates and p.name.lower() != skip:
                candidates.append(p.name)

    for name in candidates:
        try:
            resolver = Resolver(str(game_root), name)
            rep, raw, err, info, warnings = discover_forms(resolver)
        except Exception:
            continue
        if raw is not None:
            info = dict(info)
            info["source"] = "asset_lookup"
            info["session"] = name
            info["warnings"] = list(info.get("warnings", [])) + warnings
            return decode_any_text(raw), info
    raise LookupMissingError(
        "game forms table not resolvable (tried sessions: %s)"
        % (", ".join(candidates) or "none")
    )


# ---------------------------------------------------------------------------
# Target planning and seed selection
# ---------------------------------------------------------------------------


@dataclass
class ModSchemeInfo:
    name: str
    path: Path
    data: bytes
    ui: UIFile
    customized: bool
    aspect: float
    source: str = ""
    source_kind: str = ""
    role: str = ""
    phase: str = ""


def previous_output_paths(mod_dir: Path) -> set:
    """Absolute paths of files a previous run wrote (from the report in wideui/).

    They are the tool's own outputs, not mod-authored schemes, even when an
    overwrite put them in place next to the mod's files.
    """
    paths = set()
    report_path = mod_dir / WIDEUI_DIR / REPORT_NAME
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception:
        return paths
    candidates = []
    for out in data.get("outputs") or []:
        if isinstance(out, dict):
            candidates.append(out.get("path"))
    candidates.append(data.get("forms_output_path"))
    for item in candidates:
        if item:
            try:
                paths.add(os.path.normcase(os.path.abspath(str(item))))
            except (OSError, ValueError):
                continue
    return paths


def discover_mod_ui_keys(
    mod_dir: Path,
    warnings: List[str],
    ignore_paths: Optional[set] = None,
) -> Tuple[Dict[str, str], dict]:
    """Enumerate every .ui basename reachable under the mod folder.

    Loose files are scanned recursively (the engine ignores folder names and
    indexes by basename).  ``.kfs`` containers found anywhere inside the mod
    folder are also enumerated, because sessionadd mounts them as archives.
    Files under ``wideui/`` and files listed as a previous run's outputs are the
    tool's own work, not mod-authored schemes.
    """
    ui_keys: Dict[str, str] = {}
    scan = {
        "loose_files": 0,
        "archives": 0,
        "unreadable_archives": [],
    }
    mod_abs = mod_dir.resolve()
    ignore = ignore_paths or set()
    for path_str in iter_loose(str(mod_dir)):
        path = Path(path_str)
        base = path.name
        k = key_of(base)
        scan["loose_files"] += 1
        if k.endswith(".ui"):
            # <mod>/wideui is this tool's output folder, and a previous report's
            # outputs may sit in place; neither counts as "the mod provides this
            # target" when re-running.
            try:
                rel = path.resolve().relative_to(mod_abs)
                if rel.parts and rel.parts[0].lower() == WIDEUI_DIR:
                    continue
            except ValueError:
                pass
            if os.path.normcase(os.path.abspath(str(path))) in ignore:
                continue
            ui_keys.setdefault(k, base)
        if k.endswith(".kfs"):
            scan["archives"] += 1
            members, err = read_members(str(path))
            if members is None:
                scan["unreadable_archives"].append(str(path))
                try:
                    rel = path.resolve().relative_to(mod_dir.resolve()).as_posix()
                except ValueError:
                    rel = str(path)
                warnings.append(f"mod archive not enumerable ({rel}): {err}")
                continue
            for member in members:
                mk = key_of(member.path)
                if mk.endswith(".ui"):
                    display = os.path.basename(member.path.replace("\\", "/"))
                    ui_keys.setdefault(mk, display)
    return ui_keys, scan


def collect_mod_schemes(
    mod_dir: Path,
    game: GameUIData,
    resolver: Resolver,
    ui_keys: Dict[str, str],
    warnings: List[str],
) -> Dict[str, ModSchemeInfo]:
    """Resolve each mod .ui key through the lookup rules and read its winner."""
    out: Dict[str, ModSchemeInfo] = {}
    for key, display in sorted(ui_keys.items()):
        rep, data, err, _info = resolve_resource(resolver, key)
        w = rep.winner
        if w is None:
            continue
        if not _path_under(str(w.path), mod_dir):
            warnings.append(
                f"mod contains {display} but the winner is {w.describe()} "
                f"(role={w.role}, phase={w.phase}); not treated as a mod override"
            )
            continue
        if data is None:
            warnings.append(f"cannot read mod UI {display}: {err}")
            continue
        try:
            ui = parse_ui_bytes(data)
        except Exception as exc:
            warnings.append(f"cannot parse mod UI {display}: {exc}")
            continue
        actual_name = winner_basename(w)
        old = game.get_ui(actual_name)
        if old is None:
            customized = True
        else:
            try:
                customized = not semantically_equal(ui, parse_ui_bytes(old))
            except Exception:
                customized = True
        aspect = (ui.width / ui.height) if ui.height else 0.0
        out[actual_name.lower()] = ModSchemeInfo(
            name=actual_name,
            path=Path(w.path),
            data=data,
            ui=ui,
            customized=customized,
            aspect=aspect,
            source=w.describe(),
            source_kind=w.kind,
            role=w.role,
            phase=w.phase,
        )
    return out


def choose_mod_ui_output_rel(mod_dir: Path, mod_schemes: Dict[str, ModSchemeInfo]) -> Path:
    """Pick the mod's session-relative loose directory that holds its schemes."""
    mod_abs = mod_dir.resolve()
    dirs: List[Path] = []
    for info in mod_schemes.values():
        if info.source_kind != "loose":
            continue
        try:
            rel = Path(info.path).resolve().relative_to(mod_abs)
        except ValueError:
            continue
        if rel.parent.parts:
            dirs.append(rel.parent)
    for preferred in (Path("schemes"), Path("schemes_ui")):
        if any(d == preferred or preferred in d.parts for d in dirs):
            return preferred
    if dirs:
        counts = Counter(d.as_posix() for d in dirs)
        best = sorted(counts, key=lambda s: (-counts[s], len(Path(s).parts), s))[0]
        return Path(best)
    return Path("schemes")


def key_overlap(a: UIFile, b: UIFile) -> int:
    ca = Counter((o.name, o.type) for o in a.objects)
    cb = Counter((o.name, o.type) for o in b.objects)
    return sum((ca & cb).values())


def select_seed(
    refs: Sequence[str],
    mod_schemes: Dict[str, ModSchemeInfo],
    game: GameUIData,
    target_name: str,
    target_ui: UIFile,
) -> Optional[ModSchemeInfo]:
    target_aspect = target_ui.width / target_ui.height if target_ui.height else 0.0
    candidates = []
    seen = set()
    for fn in refs:
        if fn.lower() == target_name.lower() or fn.lower() in seen:
            continue
        seen.add(fn.lower())
        info = mod_schemes.get(fn.lower())
        if info is None:
            continue
        if game.get_ui(fn) is None:
            # No vanilla old baseline under the same name -> no object mapping.
            continue
        overlap = key_overlap(info.ui, target_ui)
        total = max(1, len(target_ui.objects))
        aspect_diff = abs(info.aspect - target_aspect) if info.aspect and target_aspect else 99.0
        candidates.append((info, overlap / total, aspect_diff))
    if not candidates:
        return None
    # Score: customized mod file > object-set coverage > closest aspect ratio.
    candidates.sort(key=lambda c: (c[0].customized, round(c[1], 6), -c[2]), reverse=True)
    return candidates[0][0]


def form_ui_refs(block: FormBlock) -> List[str]:
    refs: List[str] = []
    if block.ui:
        refs.append(block.ui)
    for res in block.res_order:
        refs.append(block.resolutions[res])
    return refs


# ---------------------------------------------------------------------------
# Output placement (the GUI contract)
# ---------------------------------------------------------------------------


def scan_loose_by_key(mod_dir: Path) -> Dict[str, Path]:
    """First loose file per basename key, in the engine's OS walk order."""
    found: Dict[str, Path] = {}
    for path_str in iter_loose(str(mod_dir)):
        path = Path(path_str)
        found.setdefault(key_of(path.name), path)
    return found


def plan_output_path(mod_dir: Path, loose_by_key: Dict[str, Path], name: str) -> Tuple[Path, str]:
    """Same-name loose file -> overwrite it; otherwise -> ``<mod>/wideui/<name>``."""
    hit = loose_by_key.get(key_of(name))
    if hit is not None:
        return hit, "overwrite"
    return mod_dir / WIDEUI_DIR / name, "new"


def _write_bytes(path: Path, data: bytes, action: str) -> None:
    """Write one file atomically (temp file in the same folder + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if action == "overwrite" and path.exists():
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if not backup.exists():
            shutil.copy2(path, backup)
    tmp = path.with_name(path.name + ".tmp_wide_ui")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Main generation
# ---------------------------------------------------------------------------


def locate_mod_dir(mod_path: os.PathLike | str) -> Tuple[Path, str]:
    """Derive (game_root, mod_name) from a selected mod folder path.

    The mod folder must sit directly under the game's ``sessions`` folder:
    ``<game>\\sessions\\<name>`` -> (``<game>``, ``<name>``).  Anything else means
    the folder was not put into the game directory (or the game folder was
    picked instead of the mod folder).
    """
    try:
        p = Path(mod_path).resolve()
    except (OSError, ValueError) as exc:
        raise LookupMissingError("bad mod folder path: %s (%s)" % (mod_path, exc)) from exc
    if not str(mod_path).strip():
        raise LookupMissingError("no mod folder selected")
    if p.parent.name.lower() != "sessions":
        raise LookupMissingError(
            "mod folder %s is not directly under a game's sessions folder" % p
        )
    return p.parent.parent, p.name


def generate(
    game_root: os.PathLike | str,
    mod_name: str,
    log=None,
    dry_run: bool = False,
) -> dict:
    """Migrate one mod folder's UI to every resolution the game update added.

    ``mod_name`` is a plain folder name under ``<game>/sessions``.
    ``dry_run`` computes the full plan and the report without writing anything
    (used by the headless smoke check).
    Raises :class:`LookupMissingError` (carrying the required user text) when the
    lookup chain cannot find the mod's ``config.txt`` / forms table / the game's
    forms table / a wide target the mod actually needs.
    """
    game_root = Path(game_root)
    say = log or (lambda _m: None)

    name = (mod_name or "").strip().strip("\\/")
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise LookupMissingError(f"mod folder name must be a plain folder name: {mod_name!r}")
    mod_dir = game_root / "sessions" / name
    if not mod_dir.is_dir():
        raise LookupMissingError(f"mod folder not found: {mod_dir}")
    data_dir = game_root / "data"
    data_kfs = data_dir / "data.kfs"
    if not data_kfs.is_file():
        raise LookupMissingError(f"data.kfs not found: {data_kfs}")

    game = GameUIData(data_kfs)
    game_forms_text, game_forms_info = load_game_forms(game_root, name)
    say("game forms: %s (%s)" % (game_forms_info.get("winner"), game_forms_info.get("session")))

    mod_resolver = Resolver(str(game_root), name)
    discovery_warnings: List[str] = []
    (
        mod_forms_rep,
        mod_forms_bytes,
        mod_forms_err,
        mod_forms_info,
        mod_cfg_warnings,
    ) = discover_forms(mod_resolver)
    discovery_warnings.extend(mod_cfg_warnings)
    # Every resource has to be found by the lookup chain; a lookup miss is the
    # one failure contract.  A winner that is not a file of this mod folder is
    # still a valid find: an older mod that ships no own config.txt / forms table
    # inherits the game's forms table (same branch as the upstream CLI).
    cfg_info = mod_forms_info.get("config_txt") or {}
    if cfg_info.get("winner") is None:
        raise LookupMissingError("config.txt: no winner")
    if not mod_forms_info.get("config_readable"):
        raise LookupMissingError("config.txt: winner unreadable")
    if mod_forms_info.get("winner") is None:
        raise LookupMissingError("forms table: no winner")
    if mod_forms_bytes is None:
        raise LookupMissingError("forms table: winner unreadable (%s)" % mod_forms_err)
    mod_forms_winner = mod_forms_rep.winner
    has_mod_forms = (
        _winner_in_mod(mod_dir, cfg_info.get("winner_detail"))
        and mod_forms_winner is not None
        and _path_under(str(mod_forms_winner.path), mod_dir)
    )
    say("mod config.txt: %s" % cfg_info.get("winner"))
    say("mod forms (%s): %s" % (mod_forms_info.get("configured_forms_key"), mod_forms_winner.describe()))

    forms_key = mod_forms_info.get("configured_forms_key") or "forms.txt"
    mod_forms_rel: Optional[Path] = None
    if has_mod_forms:
        if mod_forms_winner.kind == "loose":
            mod_forms_rel = Path(mod_forms_winner.path)
        else:
            # A loose forms file always replaces the archive member, so the
            # patched copy becomes a loose override named after the member.
            mod_forms_rel = Path(WIDEUI_DIR) / os.path.basename(forms_key.replace("\\", "/"))

    ui_keys, ui_scan = discover_mod_ui_keys(
        mod_dir, discovery_warnings, previous_output_paths(mod_dir)
    )
    mod_schemes = collect_mod_schemes(mod_dir, game, mod_resolver, ui_keys, discovery_warnings)
    ui_rel = choose_mod_ui_output_rel(mod_dir, mod_schemes)

    any_customized = any(info.customized for info in mod_schemes.values())
    loose_by_key = scan_loose_by_key(mod_dir)
    plan: List[Tuple[str, str, str, List[str]]] = []
    if has_mod_forms:
        patch_res = patch_forms(mod_forms_bytes, game_forms_text)
        # Plan from the post-patch table: every resolution the patch just added,
        # plus any target whose file already exists under the mod folder (a
        # previous run's output) so that re-running refreshes it.
        added_keys = {(a["form"], a["resolution"]) for a in patch_res.added}
        patched_text, _, _ = decode_text_file(patch_res.bytes)
        _, patched_blocks = parse_forms_text(patched_text)
        effective_blocks = patched_blocks
        for form_name, block in patched_blocks.items():
            refs = form_ui_refs(block)
            for res in block.res_order:
                target_name = block.resolutions[res]
                if (form_name, res) not in added_keys and key_of(target_name) not in loose_by_key:
                    continue
                plan.append((form_name, res, target_name, refs))
        if mod_forms_winner.kind == "archive":
            forms_source = "mod_archive_forms"
        elif mod_forms_rel is not None and mod_forms_rel.as_posix().lower() == "config/forms.txt":
            forms_source = "mod_config_forms"
        else:
            forms_source = "mod_loose_forms"
    else:
        # Older mod: it ships no own forms table and inherits the game's global
        # table, which already carries the new wide mappings.  Only the missing
        # resolution files for forms whose UI the mod overrides are generated.
        patch_res = FormsPatchResult(bytes=b"", added=[], warnings=[])
        _, game_blocks = parse_forms_text(game_forms_text)
        effective_blocks = game_blocks
        for form_name, game_block in game_blocks.items():
            refs = form_ui_refs(game_block)
            for res in game_block.res_order:
                target_name = game_block.resolutions[res]
                if target_name.lower() in mod_schemes:
                    continue
                plan.append((form_name, res, target_name, refs))
        forms_source = "inherited_game_forms"

    report: dict = {
        "game_root": str(game_root),
        "mod_dir": str(mod_dir),
        "mod_name": name,
        "mod_ui_dir_name": ui_rel.as_posix(),
        "mod_forms_source": forms_source,
        "mod_forms_key": forms_key,
        "mod_forms_output": mod_forms_rel.as_posix() if mod_forms_rel else None,
        "mod_forms_winner": mod_forms_info.get("winner"),
        "mod_forms_lookup": mod_forms_info,
        "game_forms_lookup": game_forms_info,
        "asset_lookup": {
            "engine": "asset_lookup",
            "mod_pair": mod_forms_info.get("pair"),
            "mod_config_txt": cfg_info,
            "mod_resource_scan": ui_scan,
        },
        "mod_ui_sources": {
            info.name.lower(): {
                "name": info.name,
                "source": info.source,
                "kind": info.source_kind,
                "role": info.role,
                "phase": info.phase,
                "customized": info.customized,
            }
            for info in sorted(mod_schemes.values(), key=lambda i: i.name.lower())
        },
        "game_data": str(data_kfs),
        "forms_added": patch_res.added,
        "forms_warnings": patch_res.warnings,
        "generated": [],
        "skipped": [],
        "outputs": [],
        "repairs": [],
        "warnings": list(discovery_warnings),
        "noop": False,
        "noop_reason": None,
    }

    planned_files: Dict[str, dict] = {}
    planned_seen: set = set()
    for form_name, res, target_name, refs in plan:
        if target_name in planned_files or target_name.lower() in planned_seen:
            continue
        planned_seen.add(target_name.lower())
        if target_name.lower() in mod_schemes:
            report["skipped"].append(
                {
                    "form": form_name,
                    "resolution": res,
                    "file": target_name,
                    "reason": "mod_already_provides_file",
                }
            )
            continue
        # Does the mod actually override any existing UI referenced by this form?
        override_refs = []
        for r in refs:
            info = mod_schemes.get(r.lower())
            if info is not None and info.customized:
                override_refs.append(r)
        if not override_refs:
            report["skipped"].append(
                {
                    "form": form_name,
                    "resolution": res,
                    "file": target_name,
                    "reason": "mod_does_not_override_ui",
                }
            )
            continue
        target_bytes = game.get_ui(target_name)
        if target_bytes is None:
            # A resolution file the mod needs is missing from the game data.
            raise LookupMissingError(
                "wide UI %s (form %s) missing from %s" % (target_name, form_name, data_kfs)
            )
        target_ui = parse_ui_bytes(target_bytes)
        seed = select_seed(refs, mod_schemes, game, target_name, target_ui)
        if seed is None:
            report["skipped"].append(
                {
                    "form": form_name,
                    "resolution": res,
                    "file": target_name,
                    "reason": "no_usable_mod_seed",
                }
            )
            report["warnings"].append(
                f"cannot find usable mod seed for {target_name} (form {form_name})"
            )
            continue
        old_bytes = game.get_ui(seed.name)
        assert old_bytes is not None
        try:
            out_bytes, stats = migrate_ui(
                seed.data, old_bytes, target_bytes, target_name, seed.name, seed.name
            )
        except Exception as exc:
            report["skipped"].append(
                {
                    "form": form_name,
                    "resolution": res,
                    "file": target_name,
                    "reason": f"migration_error: {exc}",
                }
            )
            report["warnings"].append(f"migration failed for {target_name}: {exc}")
            continue
        planned_files[target_name] = {
            "form": form_name,
            "resolution": res,
            "data": out_bytes,
            "stats": stats,
        }

    # Baseline repair pass: inspect ALL targets in the effective forms table,
    # including files the mod already provides and vanilla targets it inherits.
    planned_by_lower = {k.lower(): k for k in planned_files}
    checked_targets: set = set()
    for form_name, block in effective_blocks.items():
        for res_label in block.res_order:
            target_name = block.resolutions[res_label]
            lower = target_name.lower()
            if lower in checked_targets:
                continue
            checked_targets.add(lower)
            try:
                if lower in planned_by_lower:
                    planned_key = planned_by_lower[lower]
                    item = planned_files[planned_key]
                    repaired, repairs = repair_baseline_defects_bytes(item["data"])
                    if repairs:
                        item["data"] = repaired
                        item["repairs"] = repairs
                        for repair in repairs:
                            logged = dict(repair)
                            logged["file"] = planned_key
                            report["repairs"].append(logged)
                    continue

                mod_info = mod_schemes.get(lower)
                source_bytes: Optional[bytes] = None
                origin = ""
                source_desc = ""
                seed_name = target_name
                if mod_info is not None:
                    source_bytes = mod_info.data
                    origin = "mod_existing"
                    source_desc = mod_info.source
                    seed_name = mod_info.name
                else:
                    source_bytes = game.get_ui(target_name)
                    origin = "game_baseline"
                    source_desc = f"{data_kfs} :: {target_name}"
                if source_bytes is None:
                    continue
                repaired, repairs = repair_baseline_defects_bytes(source_bytes)
                if not repairs:
                    continue
                src_ui = parse_ui_bytes(source_bytes)
                repaired_ui = parse_ui_bytes(repaired)
                for repair in repairs:
                    logged = dict(repair)
                    logged["file"] = target_name
                    report["repairs"].append(logged)
                planned_files[target_name] = {
                    "form": form_name,
                    "resolution": res_label,
                    "data": repaired,
                    "stats": None,
                    "repair_only": True,
                    "origin": origin,
                    "source": source_desc,
                    "seed": seed_name,
                    "repairs": repairs,
                    "old_canvas": [src_ui.width, src_ui.height],
                    "new_canvas": [repaired_ui.width, repaired_ui.height],
                    "object_count_in": len(src_ui.objects),
                    "object_count_out": len(repaired_ui.objects),
                }
                planned_by_lower[lower] = target_name
            except Exception as exc:
                report["warnings"].append(
                    f"baseline repair check failed for {target_name}: {exc}"
                )

    # No-op determination: nothing planned, no forms patch, no repair.
    if not planned_files and not patch_res.added and not report["repairs"]:
        report["noop"] = True
        report["noop_reason"] = (
            "all_ui_inherited_from_addon"
            if (not has_mod_forms and not any_customized)
            else "nothing_to_do"
        )
        report["skipped"] = []
        say("no-op: nothing to migrate (%s)" % report["noop_reason"])

    # Validate all planned outputs before writing anything.
    for target_name, item in planned_files.items():
        stats: Optional[MigrationStats] = item["stats"]
        out_ui = parse_ui_bytes(item["data"])
        if stats is None:
            if item.get("object_count_out") is not None and len(out_ui.objects) != item["object_count_out"]:
                raise AssertionError(f"{target_name}: object count mismatch after baseline repair")
            continue
        target_ui = parse_ui_bytes(game.get_ui(target_name) or b"")
        if (out_ui.width, out_ui.height) != (target_ui.width, target_ui.height):
            raise AssertionError(f"{target_name}: canvas mismatch after migration")
        if len(out_ui.objects) != stats.object_count_out:
            raise AssertionError(f"{target_name}: object count mismatch after migration")
        for mo in stats.mod_only:
            if not any(o.name == mo["name"] and o.type == mo["type"] for o in out_ui.objects):
                raise AssertionError(f"{target_name}: mod-only object {mo['name']} lost")
        for o in out_ui.objects:
            if o.rect is None:
                continue
            x1, y1, x2, y2 = o.rect
            if x2 < x1 or y2 < y1:
                stats.warnings.append(f"inverted rect on {o.name}: {o.rect}")
            if x1 < -0.25 * out_ui.width or x2 > 1.25 * out_ui.width:
                stats.warnings.append(f"far out-of-bounds x on {o.name}: {o.rect}")
            if y1 < -0.25 * out_ui.height or y2 > 1.5 * out_ui.height:
                stats.warnings.append(f"far out-of-bounds y on {o.name}: {o.rect}")

    # Write: generated schemes first, then the forms table (so the table never
    # references a file that does not exist yet).  Each file is replaced
    # atomically (temp file + os.replace) after its one-shot backup.  When the
    # target already holds exactly the generated bytes the file is left untouched
    # (action "unchanged", no backup, no mtime bump) -- a re-run with no source
    # change is a true no-op.  A dry run only fills the report.
    for target_name, item in planned_files.items():
        out_path, action = plan_output_path(mod_dir, loose_by_key, target_name)
        if action == "overwrite" and out_path.exists():
            try:
                same = out_path.read_bytes() == item["data"]
            except OSError:
                same = False
            if same:
                action = "unchanged"
        if not dry_run and action != "unchanged":
            _write_bytes(out_path, item["data"], action)
        stats: Optional[MigrationStats] = item["stats"]
        report["outputs"].append({"file": target_name, "path": str(out_path), "action": action})
        if stats is None:
            entry = {
                "form": item["form"],
                "resolution": item["resolution"],
                "file": target_name,
                "kind": "baseline_repair",
                "origin": item.get("origin"),
                "source": item.get("source"),
                "seed": item.get("seed", target_name),
                "old_baseline": item.get("seed", target_name),
                "old_canvas": list(item.get("old_canvas", [0, 0])),
                "new_canvas": list(item.get("new_canvas", [0, 0])),
                "object_count_in": item.get("object_count_in", 0),
                "object_count_out": item.get("object_count_out", 0),
                "matched_vanilla": 0,
                "matched_mod_tweaks": 0,
                "mod_only": [],
                "dropped_removed_by_vanilla": [],
                "kept_mod_removed_by_mod_count": 0,
                "added_by_vanilla": [],
                "prop_replacements": [],
                "repairs": item.get("repairs", []),
                "output_path": str(out_path),
                "action": action,
                "warnings": [],
            }
            report["generated"].append(entry)
            say("repaired %s (%s) [%s]" % (target_name, item.get("origin"), action))
            continue
        entry = {
            "form": item["form"],
            "resolution": item["resolution"],
            "file": target_name,
            "kind": "migrated",
            "output_path": str(out_path),
            "action": action,
            "seed": stats.seed,
            "old_baseline": stats.old_baseline,
            "old_canvas": list(stats.old_canvas),
            "new_canvas": list(stats.new_canvas),
            "object_count_in": stats.object_count_in,
            "object_count_out": stats.object_count_out,
            "matched_vanilla": stats.matched_vanilla,
            "matched_mod_tweaks": stats.matched_mod_tweaks,
            "mod_only": stats.mod_only,
            "dropped_removed_by_vanilla": stats.dropped_removed_by_vanilla,
            "kept_mod_removed_by_mod_count": len(stats.kept_mod_removed_by_mod),
            "added_by_vanilla": stats.added_by_vanilla,
            "prop_replacements": stats.prop_replacements,
            "repairs": item.get("repairs", []),
            "warnings": stats.warnings,
        }
        report["generated"].append(entry)
        if stats.warnings:
            report["warnings"].extend(f"{target_name}: {w}" for w in stats.warnings)
        say(
            "generated %s <- %s (%dx%d -> %dx%d), objs %d->%d [%s]"
            % (
                target_name,
                stats.seed,
                stats.old_canvas[0],
                stats.old_canvas[1],
                stats.new_canvas[0],
                stats.new_canvas[1],
                stats.object_count_in,
                stats.object_count_out,
                action,
            )
        )

    if has_mod_forms and patch_res.added:
        forms_path, forms_action = plan_output_path(
            mod_dir, loose_by_key, os.path.basename(str(mod_forms_rel))
        )
        if mod_forms_winner.kind == "loose":
            forms_path = Path(mod_forms_winner.path)
            forms_action = "overwrite"
        if not dry_run:
            _write_bytes(forms_path, patch_res.bytes, forms_action)
        report["forms_changed"] = True
        report["forms_output_path"] = str(forms_path)
        report["forms_action"] = forms_action
        say("forms: %s (%s)" % (forms_path, forms_action))
    else:
        report["forms_changed"] = False

    report_dir = mod_dir / WIDEUI_DIR
    report_path = report_dir / REPORT_NAME
    report["report_path"] = str(report_path)
    report["dry_run"] = bool(dry_run)
    wrote_any = bool(report.get("forms_changed")) or any(
        g.get("action") in ("new", "overwrite") for g in report["generated"]
    )
    report["report_written"] = bool(not dry_run and wrote_any)
    if report["report_written"]:
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
