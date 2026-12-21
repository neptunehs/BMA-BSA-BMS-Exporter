"""Game-install texture lookup for Viewer 2 (spec `frontend/bma-viewer2.md` §5.1.4).

The viewer's default texture mode only looks next to the model and in the repo
`textures/` folder.  A model deployed into the game keeps its textures inside
`data/textures.kfs` (or a session `.kfs`), so the same-directory lookup reports
them as missing even though the engine finds them.

This module is the optional second mode:

* detect a game root without hardcoding any install path
  (a supported game executable + `data/` or `sessions/*`);
* resolve a texture basename with the engine's own read order through
  the bundled lookup module (the contract in `backend/asset-lookup-tool.md`);
* read a loose winner directly, a ZIP `.kfs` member through `zipfile`, and
  report RAR members as unavailable instead of inventing pixels.

Nothing here writes to the game tree.
"""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

# Shipped executable names of the supported games.  The extension is appended
# at run time so the list stays a plain product requirement, not a reference
# to any reverse-engineering artifact.
GAME_EXES = tuple("%s.exe" % stem for stem in ("kb", "kbwotn", "kbdarkside"))

_LOOKUP_DIR = Path(__file__).resolve().parent


def _sessions_have_child(root: Path) -> bool:
    sessions = root / "sessions"
    if not sessions.is_dir():
        return False
    try:
        return any(entry.is_dir() for entry in sessions.iterdir())
    except OSError:
        return False


def looks_like_game_dir(path) -> bool:
    """`kb*.exe` plus (`data/` or a non-empty `sessions/`); never a fixed path."""
    root = Path(path)
    if not root.is_dir():
        return False
    if not any((root / exe).is_file() for exe in GAME_EXES):
        return False
    return (root / "data").is_dir() or _sessions_have_child(root)


def detect_game_root(start=None):
    """First directory that looks like a game root, walking up from `start`.

    Search order: `start` (the model file or its directory), then the current
    working directory.  Returns `None` when neither contains one.
    """
    seeds = []
    if start is not None:
        seeds.append(Path(start))
    seeds.append(Path.cwd())
    seen = set()
    for seed in seeds:
        try:
            current = seed.resolve()
        except OSError:
            continue
        if current.is_file():
            current = current.parent
        for candidate in (current, *current.parents):
            key = os.path.normcase(str(candidate))
            if key in seen:
                continue
            seen.add(key)
            if looks_like_game_dir(candidate):
                return candidate
    return None


class TextureSource:
    """One resolved texture: a loose file, a ZIP member, or an unreadable one."""

    __slots__ = ("kind", "path", "member", "label", "name", "reason", "_resolver")

    def __init__(self, kind, path, member=None, label=None, reason=None,
                 resolver=None):
        self.kind = kind
        self.path = Path(path)
        self.member = member
        self.label = label or str(self.path)
        self.name = Path(member).name if member else self.path.name
        self.reason = reason
        self._resolver = resolver

    def read_bytes(self) -> bytes:
        if self.kind == "file":
            return self.path.read_bytes()
        if self.kind == "zip":
            return self._resolver._read_zip_member(self.path, self.member)
        raise OSError(self.reason or "texture source is not readable")

    def __str__(self) -> str:
        return self.label


class GameTextureResolver:
    """Basename -> engine-selected texture, using `tools/asset_lookup`."""

    def __init__(self, game_root, session=None):
        root = Path(game_root).resolve()
        if not looks_like_game_dir(root):
            raise ValueError(
                "not a game directory (need one of %s and data/ or sessions/*): %s"
                % ("/".join(GAME_EXES), root))
        if str(_LOOKUP_DIR) not in sys.path:
            sys.path.insert(0, str(_LOOKUP_DIR))
        try:
            import kb_vfs  # noqa: WPS433 - local import keeps local mode dependency-free
        except ImportError as exc:  # pragma: no cover - repo layout guard
            raise RuntimeError("tools/asset_lookup is not importable: %s" % exc)
        self.game_root = root
        self.session = session or None
        self._kb_vfs = kb_vfs
        self._resolver = kb_vfs.Resolver(str(root), self.session)
        self._cache: dict[str, TextureSource | None] = {}
        self._zip_cache: dict[str, zipfile.ZipFile] = {}

    # -- archive access ---------------------------------------------------
    def _zip(self, path: Path) -> zipfile.ZipFile:
        key = os.path.normcase(os.path.abspath(os.fspath(path)))
        handle = self._zip_cache.get(key)
        if handle is None:
            handle = zipfile.ZipFile(path)
            self._zip_cache[key] = handle
        return handle

    def _read_zip_member(self, path: Path, member: str) -> bytes:
        handle = self._zip(path)
        try:
            return handle.read(member)
        except KeyError:
            # The engine compares lowercased keys; Windows archives can store
            # any case.  Match the member name case-insensitively once.
            wanted = member.lower()
            for info in handle.infolist():
                if info.filename.lower() == wanted:
                    return handle.read(info.filename)
            raise OSError("archive member not found: %s :: %s" % (path, member))

    # -- resolution -------------------------------------------------------
    def resolve(self, name: str) -> TextureSource | None:
        cleaned = (name or "").strip("\x00 ").strip()
        if not cleaned:
            return None
        key = cleaned.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if key in self._cache:
            return self._cache[key]
        source = self._resolve_basename(cleaned)
        if source is None and cleaned.lower().endswith(".tga"):
            # Same legacy-TGA alias as the local resolver (v5 records).
            source = self._resolve_basename(cleaned[:-4] + ".dds")
        self._cache[key] = source
        return source

    def _resolve_basename(self, name: str) -> TextureSource | None:
        report = self._resolver.resolve(name)
        winner = report.winner
        if winner is None:
            return None
        if winner.kind == "loose":
            return TextureSource("file", winner.path, label=winner.describe())
        member = winner.member or ""
        container = self._kb_vfs.container_kind(winner.path)
        label = winner.describe()
        if container is None:
            return TextureSource(
                "unknown", winner.path, member, label=label, resolver=self,
                reason="archive container is neither ZIP nor RAR: %s" % label)
        kind = "zip" if container == "zip" else "rar"
        if kind == "rar":
            return TextureSource(
                "rar", winner.path, member, label=label, resolver=self,
                reason="RAR archive member cannot be decompressed (stdlib): %s"
                       % label)
        return TextureSource("zip", winner.path, member, label=label,
                             resolver=self)

    def close(self) -> None:
        for handle in self._zip_cache.values():
            try:
                handle.close()
            except OSError:
                pass
        self._zip_cache.clear()


def build_resolver(texture_source: str, model_path=None, game_dir=None,
                   session=None):
    """`local` -> None; `game` -> validated `GameTextureResolver`.

    Raises `ValueError` when game mode cannot find a game root, so the CLI can
    exit 2 instead of silently falling back to the same-directory lookup.
    """
    if texture_source != "game":
        return None
    if game_dir:
        root = Path(game_dir)
        if not looks_like_game_dir(root):
            raise ValueError(
                "--game-dir does not look like a game install (need one of %s "
                "and data/ or sessions/*): %s" % ("/".join(GAME_EXES), root))
    else:
        root = detect_game_root(model_path)
        if root is None:
            raise ValueError(
                "--texture-source game: no game directory found above the model "
                "or the current directory (pass --game-dir)")
    return GameTextureResolver(root, session)
