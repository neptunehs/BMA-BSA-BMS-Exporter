#!/usr/bin/env python3
"""Read-only ``.atom`` attachment resolver for Viewer 2 attach-point PTB preview.

Contract: ``the specification`` §13.1 / §13.3 and
``the specification`` §9.1.

The engine reads **only the top-level** ``attachments`` node and calls
``engine-routine`` on each child, which compares the child name against the exact
literals ``"0"`` and ``"1"`` (ASM ``820878``/``820900``):

* ``0 = attach_point_bone_c`` — the child carries ``slot=N`` (clamped 0..8 by
  ``engine-routine``, ASM ``821465-821479``).  The slot is an ordinal into the
  loaded mesh's ``AttachPoints`` table, so an ``.atom`` can only say "slot N".
* ``1 = attach_point_atom_c`` — the child attaches to the atom root and may
  carry ``coord=`` (7 floats: pos/rot/scale), ASM ``821005``/``410152``.

This module never writes: ``AtomDocument`` is used for parsing only, and the
returned records are plain immutable tuples.  Writing an ``.atom`` must go
through ``tools/atom_editor/atom_cli.py`` with a diff and ``--apply``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent
_ATOM_EDITOR = _HERE
if str(_ATOM_EDITOR) not in sys.path:
    sys.path.insert(0, str(_ATOM_EDITOR))

SLOT_MIN = 0
SLOT_MAX = 8            # engine-routine clamp / engine-routine hard-coded 9 entries
ROOT_SLOT_KEY = "root"  # viewer label for a 1{} (atom-root) attachment
PTB_SUFFIX = ".ptb"


def _clean_name(value) -> str:
    text = (value or "").strip()
    # .atom values are plain (unquoted) tokens; the parser can hand back quotes.
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return text.strip()


def _is_ptb(name: str) -> bool:
    return _clean_name(name).lower().endswith(PTB_SUFFIX)


def _parse_coord(value) -> tuple[float, ...] | None:
    """``coord=px/py/pz/rx/ry/rz/scale`` -> 7 floats (same layout as ``trans``)."""
    if value is None:
        return None
    parts = [p for p in str(value).split("/") if p.strip() != ""]
    try:
        numbers = tuple(float(p) for p in parts)
    except ValueError:
        return None
    return numbers if len(numbers) == 7 else None


def _parse_slot(value) -> tuple[int | None, list[str]]:
    """``slot=N`` -> clamped index, matching the engine's 0..8 clamp."""
    warnings: list[str] = []
    if value is None:
        # engine-routine: the key is optional and defaults to 0.
        return 0, warnings
    try:
        raw = int(str(value).strip())
    except ValueError:
        warnings.append("atom-slot-not-integer:%s" % (value,))
        return 0, warnings
    if raw < SLOT_MIN or raw > SLOT_MAX:
        warnings.append("atom-slot-clamped:%d" % raw)
        return max(SLOT_MIN, min(SLOT_MAX, raw)), warnings
    return raw, warnings


@dataclass(frozen=True)
class AttachEntry:
    """One ``attachments`` child that references at least one ``.ptb``."""

    kind: str                       # "slot" | "root"
    slot: int | None                # 0..8 for kind == "slot"
    ptb_names: tuple[str, ...]      # file= values under particle children
    animations: tuple[str, ...]     # animation= values, informational only
    block_index: int                # child order inside attachments{}
    coord: tuple[float, ...] | None = None
    warnings: tuple[str, ...] = ()

    @property
    def key(self):
        """Stable selection key used by the UI / preview."""
        return ROOT_SLOT_KEY if self.kind == "root" else str(self.slot)

    @property
    def unique_ptb_names(self) -> tuple[str, ...]:
        seen: set[str] = set()
        out: list[str] = []
        for name in self.ptb_names:
            low = name.lower()
            if low in seen:
                continue
            seen.add(low)
            out.append(name)
        return tuple(out)

    def label(self) -> str:
        if self.kind == "root":
            return "atomic-root"
        return "slot %d" % self.slot


@dataclass
class AtomAttachments:
    """Read-only view of one ``.atom`` file's top-level particle attachments."""

    label: str
    path: str | None = None
    entries: tuple[AttachEntry, ...] = ()
    warnings: tuple[str, ...] = ()
    has_attachments_block: bool = False
    nested_attachments: tuple[str, ...] = field(default_factory=tuple)

    # -- construction --------------------------------------------------------
    @classmethod
    def parse_file(cls, path) -> "AtomAttachments":
        from atomcli.core.document import AtomDocument  # noqa: E402

        source = Path(os.path.abspath(os.fspath(path)))
        doc = AtomDocument.parse_file(source)
        return cls._from_document(doc, label=str(source), path=str(source))

    @classmethod
    def parse_text(cls, text: str, label: str = "<memory>") -> "AtomAttachments":
        from atomcli.core.document import AtomDocument  # noqa: E402

        doc = AtomDocument.parse(text)
        return cls._from_document(doc, label=label, path=None)

    @classmethod
    def _from_document(cls, doc, *, label: str, path: str | None) -> "AtomAttachments":
        warnings: list[str] = []
        block = doc.top_block("attachments")
        entries: list[AttachEntry] = []
        if block is None:
            warnings.append("atom-no-attachments-block")
        else:
            for index, child in enumerate(block.blocks):
                name = (child.name or "").strip()
                if name not in ("0", "1"):
                    # ASM 821037/821051: anything else takes the silent error
                    # path; the preview reports it instead of dropping it.
                    warnings.append("atom-attach-class:%s" % (name or "?",))
                    continue
                ptb_names: list[str] = []
                animations: list[str] = []
                for item in child.blocks:
                    if (item.name or "").strip() != "particle":
                        continue
                    file_scalar = item.scalar("file")
                    value = _clean_name(file_scalar.value) if file_scalar else ""
                    if not _is_ptb(value):
                        continue
                    ptb_names.append(value)
                    anim_scalar = item.scalar("animation")
                    animations.append(
                        _clean_name(anim_scalar.value) if anim_scalar else "")
                if not ptb_names:
                    continue
                if name == "0":
                    slot_scalar = child.scalar("slot")
                    slot, slot_warnings = _parse_slot(
                        slot_scalar.value if slot_scalar else None)
                    warnings.extend(slot_warnings)
                    entries.append(AttachEntry(
                        kind="slot", slot=slot,
                        ptb_names=tuple(ptb_names),
                        animations=tuple(animations),
                        block_index=index,
                        warnings=tuple(slot_warnings)))
                else:
                    coord_scalar = child.scalar("coord")
                    coord = _parse_coord(coord_scalar.value if coord_scalar else None)
                    if coord_scalar is not None and coord is None:
                        warnings.append("atom-root-coord-invalid:%s"
                                        % (coord_scalar.value,))
                    entries.append(AttachEntry(
                        kind="root", slot=None,
                        ptb_names=tuple(ptb_names),
                        animations=tuple(animations),
                        block_index=index, coord=coord))

        # The engine never resolves a nested attachments node (verified corpus
        # cases in atom-file-format.md §9.1); record it so the preview does not
        # silently show nothing for such files.
        nested: list[str] = []
        for parent in doc.top:
            for sub in parent.blocks:
                if (sub.name or "").strip() == "attachments":
                    nested.append(parent.name)
        if nested:
            warnings.append("atom-nested-attachments-ignored:%s" % ",".join(nested))

        return cls(label=label, path=path, entries=tuple(entries),
                   warnings=tuple(warnings), has_attachments_block=block is not None,
                   nested_attachments=tuple(nested))

    # -- queries -------------------------------------------------------------
    def ptb_names_for_slot(self, slot: int) -> tuple[str, ...]:
        """All ``.ptb`` names attached to model slot ``slot`` (document order)."""
        out: list[str] = []
        try:
            wanted = int(slot)
        except (TypeError, ValueError):
            return ()
        for entry in self.entries:
            if entry.kind == "slot" and entry.slot == wanted:
                out.extend(entry.ptb_names)
        return tuple(out)

    def unique_ptb_names_for_slot(self, slot: int) -> tuple[str, ...]:
        seen: set[str] = set()
        out: list[str] = []
        for name in self.ptb_names_for_slot(slot):
            low = name.lower()
            if low in seen:
                continue
            seen.add(low)
            out.append(name)
        return tuple(out)

    def root_entries(self) -> tuple[AttachEntry, ...]:
        return tuple(e for e in self.entries if e.kind == "root")

    def slot_entries(self) -> tuple[AttachEntry, ...]:
        return tuple(e for e in self.entries if e.kind == "slot")

    def ptb_candidates(self) -> tuple[tuple[str, str], ...]:
        """``(slot key, ptb name)`` pairs for the whole file, in document order."""
        out: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            for name in entry.ptb_names:
                key = (entry.key, name.lower())
                if key in seen:
                    continue
                seen.add(key)
                out.append((entry.key, name))
        return tuple(out)

    def status(self) -> str:
        if not self.has_attachments_block:
            return "atom=no-attachments"
        parts = ["atom-entries=%d" % len(self.entries),
                 "atom-slot=%d" % len(self.slot_entries()),
                 "atom-root=%d" % len(self.root_entries())]
        if self.warnings:
            parts.append("atom-warning=%s" % ";".join(self.warnings))
        return " ".join(parts)


@dataclass(frozen=True)
class SlotRow:
    """One model attach slot joined with the atom's ptb list."""

    slot: int
    bone: int
    pos: tuple[float, float, float]
    rot: tuple[float, float, float]
    scale: float
    ptb_names: tuple[str, ...]
    atom_slot: int | None = None      # slot= value when the atom names it
    warnings: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        """``bone_index <= 0`` = empty slot (atom-file-format.md §9.1)."""
        return int(self.bone) <= 0

    def label(self) -> str:
        return "slot %d  b%d" % (self.slot, int(self.bone))


def slot_rows(slot_records, atom: AtomAttachments | None = None) -> list[SlotRow]:
    """Join ``bma_attach.read_attach_points_full`` records with atom ptb names.

    ``slot_records`` is the 8-tuple list from ``read_attach_points_full``:
    ``(bone, x, y, z, rx, ry, rz, scale)``.  A record with ``bone <= 0`` is an
    empty slot and never receives a ptb: the engine returns NULL and silently
    falls back to the atom root (atom-file-format.md §9.1).
    """
    rows: list[SlotRow] = []
    for index, record in enumerate(slot_records or ()):
        values = list(record) + [0.0] * (8 - len(record))
        bone = int(values[0])
        names = atom.ptb_names_for_slot(index) if atom is not None else ()
        warnings: list[str] = []
        if names and bone <= 0:
            warnings.append("atom-slot-empty-in-mesh")
        rows.append(SlotRow(
            slot=index, bone=bone,
            pos=(float(values[1]), float(values[2]), float(values[3])),
            rot=(float(values[4]), float(values[5]), float(values[6])),
            scale=float(values[7]),
            ptb_names=tuple(names),
            atom_slot=index if names else None,
            warnings=tuple(warnings)))
    return rows
