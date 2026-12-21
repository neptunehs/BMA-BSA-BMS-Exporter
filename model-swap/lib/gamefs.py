"""Session / game data virtual file index for the model-swap tool.

Why this exists
---------------
The engine registers game files by **lowercased basename including extension**
and searches several physical roots:
``data``, the primary session (``properties.txt`` ``based=``) and the
session-add folder itself.  A unit's atom may therefore live in any of:

    data/<name>.kfs        (ZIP)          e.g. data.kfs holds 3070 flat atoms
    data/**                (loose)
    sessions/<base>/*.kfs  (ZIP)          root16 (``based=`` / app.ini session)
    sessions/<base>/**     (loose)
    sessions/<session>/*.kfs (ZIP)        root17 (the selected session, sessionadd)
    sessions/<session>/**   (loose)

This module builds one basename -> candidates index over those roots so the
GUI can (a) list units, (b) show where each file really comes from, and
(c) extract a source file into the temporary work folder.

Selection order used here (authoring / inspection order)
-------------------------------------------------------
The engine's own rules are phase-specific (see the conflict matrix
and the phase table in the format notes).  They are **not** reducible to one universal
"newest wins" rule, and one of them is counter-intuitive: a **root16 loose**
file does *not* beat ``data`` (phase D keeps the incumbent), while a root16
**archive** does (phase E).  The order below reproduces that, ascending:

    base-loose < data-kfs < data-loose < base-kfs < session-kfs < session-loose

* phase A (data loose) beats phase B (data archives, which only fill empty keys);
* phase D (root16 loose) keeps the data incumbent => root16 loose is the weakest;
* phase E (archives of data + root16) replaces data-origin incumbents => base-kfs > data;
* phase F (root17 = sessionadd) always replaces loose and replaces archives whose
  stored priority is strictly greater => session-* is the strongest, loose over kfs.

Every row the GUI shows carries its origin, so the choice is never hidden.

RAR packs (249 per-atom ``<atom>.kfs``) are *not* read: Python's stdlib has no
RAR reader and the per-atom archives are not needed for atom/BMA/BSA lookup in
the sessions this tool targets.  They are counted and reported instead.  The
scan is **recursive** (nested ``.kfs`` exist: 87 RAR + 51 ZIP inside
``red_sands`` alone), so the count and the enumeration cover the same files the
engine's recursive scan does.
"""

from __future__ import annotations

import os
import zipfile

ARCHIVE_EXT = (".kfs", ".zip")

# Higher wins.  See the module docstring for the phase each rank comes from.
RANK = {
    "base-loose": 15,        # phase D: a root16 loose file never beats data
    "data-kfs": 20,          # phase B
    "data-loose": 30,        # phase A
    "base-kfs": 40,          # phase E: replaces data-origin incumbents
    "session-kfs": 50,       # phase F (priority 2 > data 0/1)
    "session-loose": 60,     # phase F: loose always replaces
}


class FileEntry:
    __slots__ = ("name", "lname", "origin", "rank", "path", "member", "size")

    def __init__(self, name, origin, path, member=None, size=-1):
        self.name = name
        self.lname = name.lower()
        self.origin = origin
        self.rank = RANK[origin]
        self.path = path
        self.member = member
        self.size = size

    @property
    def is_archive(self):
        return self.member is not None

    def describe(self):
        if self.is_archive:
            return "%s [%s]" % (os.path.basename(self.path), self.member)
        return self.path

    def __repr__(self):  # pragma: no cover - debug only
        return "<FileEntry %s %s %s>" % (self.lname, self.origin, self.describe())


def read_app_ini(game_root):
    """``data/app.ini`` -> {'session': .., 'sessionadd': ..} (only what is present).

    The live configuration wins over ``properties.txt``.  This installation ships ``sets ~session "addon"`` +
    ``sets ~sessionadd "red_sands"``, i.e. the pair for ``red_sands`` is
    root16 = ``sessions/addon``, root17 = ``sessions/red_sands``.
    """
    path = os.path.join(game_root, "data", "app.ini")
    out = {}
    if not os.path.isfile(path):
        return out
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return out
    text = raw.decode("cp1251", "replace")
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or parts[0].lower() != "sets":
            continue
        key = parts[1].lstrip("~").lower()
        if key in ("session", "sessionadd"):
            out[key] = parts[2].strip().strip('"')
    return out


class SessionInfo:
    """One session folder plus the (root16, root17) pair the engine derives.

    Order of derivation follows the format notes: the live pair from
    ``data/app.ini`` first, then ``properties.txt`` ``based=``, and only when the
    key is missing does the engine default to ``"addon"``.  A **present-empty**
    ``based=`` would make root16 the literal ``sessions\\`` tree; the engine does
    not use that pair while app.ini points elsewhere, so the tool skips root16
    and records a note instead of scanning every session.
    """

    def __init__(self, name, directory, props, app_ini=None):
        self.name = name
        self.dir = directory
        self.props = props or {}
        self.based = self.props.get("based")          # None when the key is absent
        ini = app_ini or {}
        if ini.get("sessionadd") and ini["sessionadd"].lower() == name.lower():
            self.base, self.addon = ini.get("session", ""), ini["sessionadd"]
            self.pair_source = "app.ini"
        elif "based" not in self.props:
            self.base, self.addon = "addon", name
            self.pair_source = "default(addon)"
        elif not self.based:
            self.base, self.addon = "", name
            self.pair_source = "properties(based=, empty)"
        else:
            self.base, self.addon = self.based, name
            self.pair_source = "properties(based)"
        if self.addon and self.base and self.addon.lower() == self.base.lower():
            self.addon = ""                            # the engine routine suppresses self-pair

    def roots(self):
        """(role, absolute dir) for the loose/archive scan, low->high priority.

        ``base`` = root16 (``based=`` / app.ini ``session``), ``session`` = root17
        (the selected session itself, app.ini ``sessionadd``).  A present-empty
        ``based=`` yields no root16: the engine would use the whole ``sessions\\``
        tree, which is never the live configuration.
        """
        out = []
        parent = os.path.dirname(self.dir)
        if self.base:
            out.append(("base", os.path.join(parent, self.base)))
        if self.addon:
            out.append(("session", os.path.join(parent, self.addon)))
        return out


def read_properties(session_dir):
    """Minimal ``properties.txt`` reader: only the top-level ``key=value`` lines.

    Block bodies (``exclude { ... }``) are irrelevant to path resolution and are
    skipped.  Values are kept verbatim (the engine does not unquote these).
    """
    path = os.path.join(session_dir, "properties.txt")
    props = {}
    if not os.path.isfile(path):
        return props
    depth = 0
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("//") or s.startswith("#"):
            continue
        if depth > 0:
            depth += s.count("{") - s.count("}")
            continue
        if "{" in s:
            depth += s.count("{") - s.count("}")
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            props[k.strip().lower()] = v.strip()
    return props


def sniff_archive(path):
    """'zip' / 'rar' / None by magic.  The extension never decides."""
    try:
        with open(path, "rb") as fh:
            magic = fh.read(4)
    except OSError:
        return None
    if magic[:4] == b"PK\x03\x04":
        return "zip"
    if magic == b"Rar!":
        return "rar"
    return None


class GameEnv:
    """The installed game tree plus one selected session."""

    def __init__(self, game_root, session_name=None):
        self.game_root = os.path.abspath(game_root)
        self.data_dir = os.path.join(self.game_root, "data")
        self.sessions_dir = os.path.join(self.game_root, "sessions")
        self.session = None
        self._index = None
        self._zips = {}
        self.rar_archives = 0
        self.notes = []
        self.app_ini = read_app_ini(self.game_root)
        if session_name:
            self.select_session(session_name)

    # ------------------------------------------------------------ sessions
    def sessions(self):
        out = []
        if not os.path.isdir(self.sessions_dir):
            return out
        for name in sorted(os.listdir(self.sessions_dir), key=str.lower):
            d = os.path.join(self.sessions_dir, name)
            if not os.path.isdir(d):
                continue
            if name.endswith(".bak") or ".bak_" in name:
                continue
            out.append(SessionInfo(name, d, read_properties(d), self.app_ini))
        return out

    def select_session(self, name):
        d = os.path.join(self.sessions_dir, name)
        if not os.path.isdir(d):
            raise FileNotFoundError("session not found: %s" % d)
        self.session = SessionInfo(name, d, read_properties(d), self.app_ini)
        self._index = None
        return self.session

    # --------------------------------------------------------------- index
    def index(self):
        if self._index is None:
            self._index = self._build_index()
        return self._index

    def _build_index(self):
        idx = {}
        self.rar_archives = 0
        self.notes = []

        def add(entry):
            cur = idx.get(entry.lname)
            if cur is None or entry.rank > cur.rank:
                idx[entry.lname] = entry

        # 1) base data: archives first, then loose (higher rank)
        self._scan_archives(self.data_dir, "data-kfs", add)
        self._scan_loose(self.data_dir, "data-loose", add)

        # 2) selected session pair
        if self.session is not None:
            for role, root in self.session.roots():
                if not os.path.isdir(root):
                    continue
                self._scan_archives(root, role + "-kfs", add)
                self._scan_loose(root, role + "-loose", add)

        return idx

    def _scan_archives(self, root, origin, add):
        """Enumerate every archive under ``root`` (recursive: nested ``.kfs`` exist).

        RAR packs are counted, never read (stdlib has no RAR reader); the count is
        reported so "some files are invisible" is never silent.
        """
        if not os.path.isdir(root):
            return
        paths = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d.lower() not in (".svn", "cvs", "$$$tbmautosave", "$$$tbmbackup")]
            for fn in filenames:
                if fn.lower().endswith(ARCHIVE_EXT):
                    paths.append(os.path.join(dirpath, fn))
        for path in sorted(paths, key=str.lower):
            kind = sniff_archive(path)
            if kind == "rar":
                self.rar_archives += 1
                continue
            if kind != "zip":
                continue
            try:
                with zipfile.ZipFile(path) as z:
                    for info in z.infolist():
                        if info.is_dir():
                            continue
                        base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
                        if not base:
                            continue
                        add(FileEntry(base, origin, path, info.filename, info.file_size))
            except (zipfile.BadZipFile, OSError) as ex:
                self.notes.append("skipped archive %s: %s" % (path, ex))

    def _scan_loose(self, root, origin, add):
        if not os.path.isdir(root):
            return
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d.lower() not in (".svn", "cvs", "$$$tbmautosave", "$$$tbmbackup")]
            for fn in filenames:
                if fn.lower().endswith(ARCHIVE_EXT):
                    continue          # archives are enumerated by _scan_archives
                if fn.lower() in (".cvsignore", "message.log"):
                    continue
                try:
                    size = os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    size = -1
                add(FileEntry(fn, origin, os.path.join(dirpath, fn), None, size))

    # --------------------------------------------------------------- lookup
    def find(self, name):
        if not name:
            return None
        base = os.path.basename(name.replace("\\", "/"))
        return self.index().get(base.lower())

    def read_entry(self, entry):
        if entry is None:
            return None
        if entry.is_archive:
            z = self._zips.get(entry.path)
            if z is None:
                z = zipfile.ZipFile(entry.path)
                self._zips[entry.path] = z
            return z.read(entry.member)
        with open(entry.path, "rb") as fh:
            return fh.read()

    def close(self):
        for z in self._zips.values():
            try:
                z.close()
            except Exception:                              # noqa: BLE001
                pass
        self._zips.clear()

    def names_with_ext(self, ext):
        ext = ext.lower()
        return sorted(e.name for e in self.index().values() if e.lname.endswith(ext))

    def entries_with_ext(self, ext):
        ext = ext.lower()
        return sorted((e for e in self.index().values() if e.lname.endswith(ext)),
                      key=lambda e: e.lname)

    def atoms(self):
        return self.entries_with_ext(".atom")
