#!/usr/bin/env python3
"""Headless attach-point PTB preview rendering (offscreen D3D9 + PNG).

Used by the ``--atom`` / ``--slot-ptb`` CLI path and by
``tools/bma_viewer2/selfcheck_ptb.py``.  The GUI uses the exact same
``PtbPreview`` + ``PtbRenderer`` objects through ``bench.StaticRenderer``'s
``particle_pass`` hook, so headless and interactive paths share one code path.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys

import numpy as np

_HERE = Path(__file__).resolve().parent
_TOOLS_DIR = _HERE.parent
_REPO_ROOT = _TOOLS_DIR.parent
_OLD_VIEWER_LIB = _TOOLS_DIR / "bma_viewer" / "lib"
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
for _path in (_HERE, _OLD_VIEWER_LIB, _SCRIPTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bma_attach  # noqa: E402

import atom_attach  # noqa: E402
from animation import BsaAnimation  # noqa: E402
from bench import BACKGROUND_MID, StaticRenderer, atomic_write_png, fit_camera  # noqa: E402
from d3d9_scene import D3D9Scene  # noqa: E402
import ptb_preview  # noqa: E402
from ptb_render import PtbRenderer  # noqa: E402
from scene import Model2  # noqa: E402


@dataclass
class PtbFrame:
    """One rendered offscreen frame plus everything the acceptance checks need."""

    width: int
    height: int
    rgb: bytes
    status: tuple
    centroid: tuple | None
    vertices: int

    def diff_ratio(self, other: "PtbFrame") -> float:
        """Fraction of pixels that differ at all (>0 tolerance) between frames."""
        if (self.width, self.height) != (other.width, other.height):
            raise ValueError("frame sizes differ")
        first = np.frombuffer(self.rgb, dtype=np.uint8)
        second = np.frombuffer(other.rgb, dtype=np.uint8)
        if first.size != second.size:
            raise ValueError("frame buffers differ in length")
        return float(np.count_nonzero(first != second)) / float(first.size // 3)


def default_dirs(model_path=None, atom_path=None) -> list[str]:
    dirs: list[str] = []
    for candidate in (atom_path, model_path):
        if candidate:
            folder = str(Path(os.path.abspath(os.fspath(candidate))).parent)
            if folder not in dirs:
                dirs.append(folder)
    for folder in (_REPO_ROOT / "textures", _REPO_ROOT):
        text = str(folder)
        if text not in dirs:
            dirs.append(text)
    return dirs


def build_rows(model, atom):
    """Read the model's 9 attach records and join them with the atom's ptb list."""
    try:
        records = list(bma_attach.read_attach_points_full(str(model.path)))
    except Exception:
        records = []
    return rows_with_atom(records, atom)


def rows_with_atom(records, atom):
    return atom_attach.slot_rows(records, atom)


class PtbSession:
    """Model + attach rows + preview + resolvers, without a D3D9 device."""

    def __init__(self, model, *, atom=None, ptb_dirs=(), ptb_kfs=(),
                 max_particles: int = ptb_preview.DEFAULT_MAX_PARTICLES):
        self.model = model
        self.atom = atom
        try:
            records = list(bma_attach.read_attach_points_full(str(model.path)))
        except Exception:
            records = []
        self.rows = atom_attach.slot_rows(records, atom)
        dirs = list(ptb_dirs)
        self.ptb_resolver = ptb_preview.PtbResolver(dirs=dirs, kfs_paths=ptb_kfs)
        self.texture_resolver = ptb_preview.TextureResolver(
            dirs=list(dirs) + default_dirs(model.path, atom.path if atom else None),
            kfs_paths=ptb_kfs)
        self.preview = ptb_preview.PtbPreview(
            model, self.rows, atom=atom,
            ptb_resolver=self.ptb_resolver,
            texture_resolver=self.texture_resolver,
            mesh_dirs=dirs, max_particles=max_particles)

    # -- selection helpers ---------------------------------------------------
    def candidates(self, key) -> list[str]:
        if str(key) == atom_attach.ROOT_SLOT_KEY:
            if self.atom is None:
                return []
            out: list[str] = []
            for entry in self.atom.root_entries():
                for name in entry.ptb_names:
                    if name not in out:
                        out.append(name)
            return out
        names = self.atom.unique_ptb_names_for_slot(int(key)) if self.atom else ()
        return list(names)

    def select(self, key, name: str | None = None, data: bytes | None = None) -> bool:
        key = str(key)
        if name is None:
            options = self.candidates(key)
            name = options[0] if options else ""
        return self.preview.set_slot(key, name, data=data)


def _resolve_selection(session: PtbSession, slot_ptb: dict | None,
                       key, name):
    if name:
        return key, name
    if slot_ptb:
        mapped = slot_ptb.get(str(key))
        if mapped:
            return key, mapped
    options = session.candidates(key)
    if options:
        return key, options[0]
    # A --slot-ptb override for a slot the atom does not mention still selects it.
    if slot_ptb:
        for candidate_key in sorted(slot_ptb):
            if str(candidate_key) == str(key):
                return key, slot_ptb[candidate_key]
    return key, ""


def parse_slot_ptb(values) -> dict:
    """``--slot-ptb N=FILE.ptb`` (repeatable) -> ``{"N": "FILE.ptb"}``."""
    out: dict[str, str] = {}
    for raw in values or ():
        text = str(raw)
        if "=" not in text:
            raise ValueError("--slot-ptb expects N=FILE.ptb, got %r" % (text,))
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValueError("--slot-ptb expects N=FILE.ptb, got %r" % (text,))
        if key.lower() not in ("root", atom_attach.ROOT_SLOT_KEY):
            try:
                index = int(key)
            except ValueError:
                raise ValueError("--slot-ptb slot must be 0..8 or 'root': %r" % (key,))
            if not atom_attach.SLOT_MIN <= index <= atom_attach.SLOT_MAX:
                raise ValueError("--slot-ptb slot out of range 0..8: %r" % (key,))
            key = str(index)
        else:
            key = atom_attach.ROOT_SLOT_KEY
        if not value.lower().endswith(atom_attach.PTB_SUFFIX):
            value = os.path.basename(value)
        out[key] = value
    return out


def render_frame(model_path, *, atom_path=None, slot_ptb=None, preview_slot=None,
                 ptb_name=None, bsa_path=None, frame: int = 0, ticks: int = 0,
                 view: str = "iso", zoom_pct: float = 100.0, cell: int = 512,
                 dll_path: str | None = None,
                 background=BACKGROUND_MID, ptb_dirs=(), ptb_kfs=(),
                 max_particles: int = ptb_preview.DEFAULT_MAX_PARTICLES,
                 advance_ticks: bool = True, atom=None,
                 texture_resolver=None) -> PtbFrame:
    """Render one offscreen frame with the selected attach-point ptb.

    ``atom`` accepts an already parsed :class:`atom_attach.AtomAttachments`
    (selfcheck fixtures built in memory); ``atom_path`` is then ignored.
    """
    cell = int(cell)
    if cell <= 0:
        raise ValueError("cell must be positive")
    model = Model2(model_path, texture_resolver=texture_resolver)
    animation = BsaAnimation(model, bsa_path) if bsa_path is not None else None
    if animation is not None:
        animation.frame_index(int(frame))
    elif int(frame) != 0:
        raise ValueError("a nonzero frame requires a BSA")

    atom = atom
    atom_status: list[str] = []
    if atom is not None:
        atom_status.append("atom=%s" % atom.label)
        atom_status.extend(atom.status().split())
    elif atom_path:
        try:
            atom = atom_attach.AtomAttachments.parse_file(atom_path)
            atom_status.append("atom=%s" % atom.label)
            atom_status.extend(atom.status().split())
        except Exception as exc:
            atom_status.append("atom-parse-error:%s:%s" % (type(exc).__name__, exc))

    dirs = default_dirs(model.path, atom_path)
    if ptb_dirs:
        dirs = list(ptb_dirs) + dirs
    session = PtbSession(model, atom=atom, ptb_dirs=dirs, ptb_kfs=ptb_kfs,
                         max_particles=max_particles)
    overrides = slot_ptb or {}
    key = preview_slot
    if key is None:
        if overrides:
            key = sorted(overrides)[0]
        elif atom is not None and atom.entries:
            key = atom.entries[0].key
        else:
            key = "0"
    key, chosen = _resolve_selection(session, overrides, key, ptb_name)
    selected = session.select(key, chosen)
    palette = animation.palette(int(frame)) if animation is not None else None
    session.preview.set_bone_matrices(palette)
    if advance_ticks:
        session.preview.run_ticks(int(ticks))

    scene = D3D9Scene(cell, cell, mode="offscreen", dll_path=dll_path)
    renderer = None
    ptb_renderer = None
    cleanup: list[str] = []
    vertices = 0
    try:
        renderer = StaticRenderer(scene, model, animation=animation, frame=frame)
        ptb_renderer = PtbRenderer(scene, session.preview)
        camera = fit_camera(model, view, cell, cell, zoom_pct)
        session.preview.set_bone_matrices(palette)

        def particle_pass(_renderer, cam):
            return ptb_renderer.render(cam)

        status = list(renderer.status)
        status.extend(atom_status)
        status.append("ptb-selected=%s" % ("yes" if selected else "no"))
        status.extend(session.preview.status())
        status.append("cell=%d view=%s zoom=%.4g frame=%d ticks=%d"
                      % (cell, view, float(zoom_pct), int(frame), int(ticks)))
        renderer.render(camera, background, particle_pass=particle_pass)
        # The particle pass resolves textures while drawing, so its status
        # (including MISSING-TEX for type-5 spec/env) is only final now.
        status.extend(ptb_renderer.status())
        vertices = sum(batch.vertex_count for batch in session.preview.collect(camera))
        rgb = scene.read_rgb()
        centroid = session.preview.centroid()
        return PtbFrame(width=cell, height=cell, rgb=rgb,
                        status=tuple(status), centroid=centroid, vertices=vertices)
    finally:
        if ptb_renderer is not None:
            try:
                ptb_renderer.release()
            except Exception as exc:
                cleanup.append("ptb-renderer: %r" % (exc,))
        if renderer is not None:
            try:
                renderer.release()
            except Exception as exc:
                cleanup.append("renderer: %r" % (exc,))
        try:
            scene.release()
        except Exception as exc:
            cleanup.append("scene: %r" % (exc,))
        if cleanup and sys.exc_info()[0] is None:
            raise OSError("ptb render cleanup failed: " + "; ".join(cleanup))


def render_png(model_path, output_path, **kwargs) -> tuple[Path, PtbFrame]:
    """Render one frame and write it atomically as PNG."""
    frame = render_frame(model_path, **kwargs)
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Pillow is required for --render-png") from exc
    image = Image.frombytes("RGB", (frame.width, frame.height), frame.rgb)
    output = atomic_write_png(image, output_path)
    return output, frame
