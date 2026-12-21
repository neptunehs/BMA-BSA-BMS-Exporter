"""Which physical game file does the engine actually select?

The engine does not have a single "priority order".  It builds one global
File registry keyed by **lowercased basename (with extension, 63-byte
truncation)** and fills it in several phases whose conflict rules differ
(``the specification`` sections 3-5).  This module
replays those phases for a single requested key:

    A  data loose recursive scan        first encountered wins
    B  data .kfs mount + enumeration    keeps a data-origin incumbent
    C  (informational) early RenderInit read of textures.sub/texquality.sub
    D  root16 loose scan               keeps any existing (data) key
    E  archive pass 2 (data + root16)  data-origin incumbent loses to a
                                       non-data archive; otherwise incumbent kept
    F  root17 sessionadd collector     loose replaces; archive needs strictly
                                       greater priority (or a root16/18 loose
                                       incumbent); resolved backwards
    G  archive pass 3                  cannot change an already-set key

Everything here is read-only.  Key evidence (``the game executable / the engine``):

    engine-routine  1873352-1873383  root16/root17 = "sessions\\" + session/sessionadd
    engine-routine  2052274-2052275  defaults session="base", sessionadd=""
    engine-routine  1874217-1874362  based: missing -> "addon"; present-empty stays empty
    engine-routine  2524594-2524653  interleaved recursion, ignore lists
    engine-routine  2523922-2523942  first existing key wins
    engine-routine  2369818-2369836  snapshot -> walk candidates -> validate ->
                                 enumerate (5FCD60) -> sweep
    engine-routine  2369548-2369696  keep incumbent unless (old under data and new
                                 archive path outside data)
    engine-routine  2369459          data-root eight-name admission
    engine-routine  2440041-2440176  mount insert: priority desc, mtime desc, stable
    engine-routine  2371819-2371906  candidate walk = ascending registry slot
    engine-routine  1871985          root17 scan + engine-routine resolve
    engine-routine  1871346-1871420  backwards replacement rules
    engine-routine  1871299-1871315  sessionadd priorities 2 / mod_ 3
    engine-routine / engine-routine      ZIP / RAR member enumeration order
"""

from __future__ import annotations

import os
import struct
import zipfile

# ---------------------------------------------------------------- constants

IGNORE_DIRS = frozenset(("cvs", ".svn", "$$$tbmautosave", "$$$tbmbackup"))
IGNORE_FILES = frozenset((".cvsignore", "message.log"))

#: ``engine-routine`` — under the data root only these names reach mounting.
DATA_ARCHIVES = frozenset((
    "data.kfs", "animation.kfs", "interface_textures.kfs", "loc_data.kfs",
    "models.kfs", "sky.kfs", "sounds.kfs", "textures.kfs",
))

#: Read by ``engine-routine -> engine-routine`` before the sessions are scanned.
EARLY_FILES = frozenset(("textures.sub", "texquality.sub"))

REGISTRY_MASK = 0x1FFFF          # the field[0], used by engine-routine
MISSING = object()


# ---------------------------------------------------------------- helpers

def key_of(name: str) -> str:
    """Registry key: basename (both separators), 63 bytes, lowercase."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return base[:63].lower()


def file_hash(name: str) -> int:
    """``engine-routine``: result ^= ROL4(byte, index)."""
    h = 0
    for i, ch in enumerate(name.encode("utf-8", "replace")):
        rol = i & 31
        v = ch
        if rol:
            v = ((v << rol) | (v >> (32 - rol))) & 0xFFFFFFFF
        h ^= v
    return h & 0xFFFFFFFF


def slot_of(name: str) -> int:
    return file_hash(name) & REGISTRY_MASK


def is_under(path: str, root: str) -> bool:
    """Literal stored-path prefix test (``engine-routine``/``engine-routine``)."""
    if not root:
        return False
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root))
    return p == r or p.startswith(r + os.sep)


def container_kind(path: str):
    """Magic sniff, never the extension (``engine-routine`` / ``engine-routine``)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return None
    if head[:2] == b"PK":
        return "zip"
    if head[:4] == b"Rar!":
        return "rar5" if head[:8] == b"Rar!\x1a\x07\x01\x00" else "rar4"
    return None


def iter_loose(root: str, seen=None):
    """Recursive, interleaved, OS-order loose scan (``engine-routine``).

    Directories are recursed **at the moment they are encountered**, and the
    already-interned directory table (``the field``) is honoured — it is
    global for the process, so ``seen`` may be shared between phase calls
    (a directory is scanned at most once per run).
    """
    seen = set() if seen is None else seen

    def rec(d):
        norm = os.path.normcase(os.path.abspath(d))
        if norm in seen:
            return
        seen.add(norm)
        try:
            it = os.scandir(d)
        except OSError:
            return
        with it:
            for entry in it:
                name = entry.name
                if name in (".", ".."):
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    if name.lower() in IGNORE_DIRS:
                        continue
                    yield from rec(entry.path)
                else:
                    if name.lower() in IGNORE_FILES:
                        continue
                    yield entry.path

    if os.path.isdir(root):
        yield from rec(root)


def enumeration_order(paths):
    """Files-before-child-folders, depth first, first-seen sibling order.

    Mirrors ``engine-routine`` / ``engine-routine`` (ZIP/RAR recursive enumerators).
    """
    root = {"files": [], "dirs": {}}

    def node_for(parts):
        node = root
        for comp in parts:
            node = node["dirs"].setdefault(comp, {"files": [], "dirs": {}})
        return node

    for p in paths:
        parts = [x for x in p.replace("/", "\\").split("\\") if x]
        if not parts:
            continue
        node_for(parts[:-1])["files"].append((parts[-1], p))

    out = []

    def rec(node):
        for _, p in node["files"]:
            out.append(p)
        for child in node["dirs"].values():
            rec(child)

    rec(root)
    return out


# ------------------------------------------------------------ archive readers

class Member:
    __slots__ = ("path", "size")

    def __init__(self, path, size):
        self.path = path
        self.size = size


def read_zip_members(path):
    with zipfile.ZipFile(path) as zf:
        return [Member(info.filename, info.file_size)
                for info in zf.infolist()
                if not info.filename.endswith(("/", "\\"))]


def read_rar4_members(path):
    """List a RAR4 archive (file headers only; no decompression needed)."""
    members = []
    with open(path, "rb") as fh:
        if fh.read(7) != b"Rar!\x1a\x07\x00":
            raise ValueError("not RAR4")
        while True:
            base = fh.read(7)
            if len(base) < 7:
                break
            _crc, typ, flags, head_size = struct.unpack("<HBHH", base)
            if head_size < 7:
                raise ValueError("bad RAR block size")
            rest = fh.read(head_size - 7)
            if len(rest) < head_size - 7:
                break
            # RAR4 file headers carry PACK_SIZE, never ADD_SIZE (ADD_SIZE is a
            # non-file "long block" field).  Field layout after the 7-byte base:
            #   0 pack(4) 4 unp(4) 8 host(1) 9 crc(4) 13 ftime(4) 17 ver(1)
            #   18 method(1) 19 name_size(2) 21 attr(4) [25 high sizes if 0x100]
            #   then the name
            pack_size = 0
            if typ == 0x74:                              # HEAD3_FILE
                if len(rest) < 25:
                    raise ValueError("short RAR file header")
                pack_size = struct.unpack_from("<I", rest, 0)[0]
                name_size = struct.unpack_from("<H", rest, 19)[0]
                name_off = 25
                if flags & 0x0100:                       # LHD_LARGE: high sizes
                    if len(rest) >= 33:
                        pack_size |= struct.unpack_from("<I", rest, 25)[0] << 32
                    name_off += 8
                if name_size and len(rest) >= name_off + name_size:
                    name = rest[name_off:name_off + name_size].decode("cp1251", "replace")
                    if name:
                        members.append(Member(name.replace("/", "\\"), -1))
            if typ == 0x74:
                fh.seek(pack_size, os.SEEK_CUR)
            elif flags & 0x8000:                         # sub-block: ADD_SIZE
                fh.seek(struct.unpack_from("<I", rest, 0)[0], os.SEEK_CUR)
    return members


def read_members(path):
    """``(members, error)``; ``members is None`` means 'cannot enumerate'."""
    kind = container_kind(path)
    try:
        if kind == "zip":
            return read_zip_members(path), None
        if kind == "rar4":
            return read_rar4_members(path), None
        if kind == "rar5":
            return None, "RAR5 archive: no reader available"
        return None, "container not enumerable (not ZIP/RAR4: %s)" % (kind or "unknown")
    except (OSError, zipfile.BadZipFile, ValueError, struct.error) as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


# ------------------------------------------------------------- properties.txt

def _decode(raw):
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def read_properties(path):
    """Top-level ``based`` (MISSING when absent) and ``exclude`` node names."""
    try:
        with open(path, "rb") as fh:
            text = _decode(fh.read())
    except OSError:
        return {"based": MISSING, "exclude": []}
    based = MISSING
    exclude = []
    stack = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("//") or s.startswith("#"):
            continue
        if "{" in s:
            head = s.split("{", 1)[0].strip()
            if "=" in head:
                head = head.split("=", 1)[1].strip()
            if head:
                stack.append(head.lower())
            continue
        if "}" in s:
            for _ in range(s.count("}")):
                if stack:
                    stack.pop()
            continue
        if "=" not in s:
            continue
        lhs, rhs = s.split("=", 1)
        lhs = lhs.strip()
        if not lhs:
            continue
        if not stack:
            if lhs.lower() == "based":
                based = rhs.strip()
        elif stack[-1] == "exclude":
            exclude.append(lhs)
    return {"based": based, "exclude": exclude}


def read_app_ini(path):
    """``sets ~session "x"`` / ``sets ~sessionadd "y"`` from ``data/app.ini``."""
    out = {}
    try:
        with open(path, "rb") as fh:
            text = _decode(fh.read())
    except OSError:
        return out
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s[0] in "#;":
            continue
        parts = s.split(None, 2)
        if len(parts) < 3 or parts[0].lower() != "sets":
            continue
        val = parts[2].strip()
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1]
        out[parts[1].lstrip("~").lower()] = val
    return out


# ------------------------------------------------------------------- report

class Candidate:
    __slots__ = ("role", "kind", "path", "member", "priority", "phase", "size")

    def __init__(self, role, kind, path, member=None, priority=0, phase="", size=-1):
        self.role = role
        self.kind = kind
        self.path = path
        self.member = member
        self.priority = priority
        self.phase = phase
        self.size = size

    @property
    def slot(self):
        return slot_of(os.path.basename(self.path))

    def as_dict(self):
        return {
            "role": self.role, "kind": self.kind, "path": self.path,
            "member": self.member, "priority": self.priority,
            "phase": self.phase, "size": self.size,
        }

    def describe(self):
        if self.kind == "archive":
            return "%s :: %s" % (self.path, self.member)
        return self.path


class Report:
    def __init__(self):
        self.game_root = ""
        self.session_name = ""
        self.session = ""
        self.sessionadd = ""
        self.pair_source = ""
        self.key = ""
        self.roots = {}
        self.winner = None
        self.chain = []          # (Candidate, action, reason)
        self.warnings = []
        self.notes = []
        self.scanned = {}
        self.order_dependent = False
        self.lng_pair = None
        self.early_winner = None

    def add(self, cand, action, reason):
        self.chain.append((cand, action, reason))

    def as_dict(self):
        return {
            "game_root": self.game_root,
            "session": self.session,
            "sessionadd": self.sessionadd,
            "pair_source": self.pair_source,
            "key": self.key,
            "roots": dict(self.roots),
            "early_winner": (self.early_winner.as_dict() if self.early_winner else None),
            "early_winner_text": (self.early_winner.describe()
                                  if self.early_winner else None),
            "winner": self.winner.as_dict() if self.winner else None,
            "winner_text": self.winner.describe() if self.winner else None,
            "order_dependent": self.order_dependent,
            "lng_pair": [c.as_dict() for c in self.lng_pair] if self.lng_pair else None,
            "chain": [{"candidate": c.as_dict() if c else None,
                       "action": a, "reason": r} for c, a, r in self.chain],
            "warnings": list(self.warnings),
            "notes": list(self.notes),
            "scanned": dict(self.scanned),
        }


# --------------------------------------------------------------- resolution

class Resolver:
    def __init__(self, game_root, session_name=None, session_override=None,
                 sessionadd_override=None):
        self.game_root = os.path.abspath(game_root)
        self.data_dir = os.path.join(self.game_root, "data")
        self.sessions_dir = os.path.join(self.game_root, "sessions")
        self.session_name = session_name
        self.session_override = session_override
        self.sessionadd_override = sessionadd_override
        self._members_cache = {}

    def _members(self, path):
        """Cached member list; the same archive is enumerated in several phases."""
        try:
            st = os.stat(path)
            stamp = (path, st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (path, 0, 0)
        hit = self._members_cache.get(stamp)
        if hit is None:
            hit = read_members(path)
            self._members_cache[stamp] = hit
        return hit

    # -- session pair ------------------------------------------------------
    def resolve_pair(self, rep):
        name = self.session_name
        if name and not os.path.isdir(os.path.join(self.sessions_dir, name)):
            raise FileNotFoundError("session folder not found: %s"
                                    % os.path.join(self.sessions_dir, name))

        live = read_app_ini(os.path.join(self.data_dir, "app.ini"))
        live_add = live.get("sessionadd", "")
        if name and live_add and live_add.lower() == name.lower():
            derived_session, derived_add = live.get("session", "base"), live_add
            source = "data/app.ini (%s)" % os.path.join(self.data_dir, "app.ini")
        elif name:
            props = read_properties(os.path.join(self.sessions_dir, name,
                                                 "properties.txt"))
            based = props["based"]
            if based is MISSING:
                derived_session = "addon"
                source = "properties.txt: based key missing -> 'addon'"
            elif based == "":
                derived_session = ""
                source = "properties.txt: based= (present, empty) -> ''"
            else:
                derived_session = based
                source = "properties.txt: based=%s" % based
            derived_add = name
        else:
            derived_session, derived_add = live.get("session", "base"), live_add
            source = "data/app.ini"

        overrides = []
        if self.session_override is not None:
            session = self.session_override
            overrides.append("session")
        else:
            session = derived_session
        if self.sessionadd_override is not None:
            sessionadd = self.sessionadd_override
            overrides.append("sessionadd")
        else:
            sessionadd = derived_add
        rep.pair_source = source + ((" + --%s override" % "+--".join(overrides))
                                    if overrides else "")

        if sessionadd and session and sessionadd.lower() == session.lower():
            rep.notes.append("sessionadd == session -> suppressed "
                             "(engine-routine 1873259-1873273 / engine-routine)")
            sessionadd = ""
        if not session:
            rep.warnings.append(
                "session is empty -> root16 is the literal 'sessions\\\\': the engine "
                "would scan every session folder as the primary session")
        return session, sessionadd

    # -- main --------------------------------------------------------------
    def resolve(self, filename):
        rep = Report()
        rep.game_root = self.game_root
        rep.session_name = self.session_name or ""
        rep.key = key_of(filename)
        if not rep.key:
            raise ValueError("empty file name")
        session, sessionadd = self.resolve_pair(rep)
        rep.session = session
        rep.sessionadd = sessionadd
        root16 = os.path.join(self.sessions_dir, session) if session else self.sessions_dir
        root17 = os.path.join(self.sessions_dir, sessionadd) if sessionadd else ""
        rep.roots = {"data": self.data_dir, "root16": root16, "root17": root17}

        key = rep.key
        exclude = []
        state = {"incumbent": None}
        interned = set()          # the field, process-wide

        # ---- A: data loose -------------------------------------------------
        data_kfs = {}
        data_loose = []
        data_files = 0
        for path in iter_loose(self.data_dir, interned):
            data_files += 1
            k = key_of(os.path.basename(path))
            if k.endswith(".kfs"):
                data_kfs.setdefault(k, path)
            if k == key:
                data_loose.append(path)
        rep.scanned["data_loose_files"] = data_files

        for path in data_loose:
            cand = Candidate("data", "loose", path, phase="A data-loose",
                             size=_size(path))
            if state["incumbent"] is None:
                state["incumbent"] = cand
                rep.add(cand, "insert", "first encountered basename wins (engine-routine)")
            else:
                rep.add(cand, "keep-incumbent",
                        "a same-key loose file already holds the slot; OS order only "
                        "decides which physical file")
        if len(data_loose) > 1:
            rep.order_dependent = True
            rep.warnings.append(
                "%d same-name loose files under data: engine-routine keeps whichever "
                "FindFirstFileA returned first (not alphabetical)" % len(data_loose))

        # ---- B: data archives ---------------------------------------------
        data_mounts = []
        for k, path in data_kfs.items():
            base = os.path.basename(path)
            if base.lower() not in DATA_ARCHIVES:
                rep.add(Candidate("data", "archive", path, phase="B data-archive"),
                        "skip-archive",
                        "under the data root and not one of the eight admitted names "
                        "(engine-routine)")
                continue
            data_mounts.append(self._mount_record(path, "data"))
        rep.scanned["data_archives"] = len(data_mounts)

        for rec in sorted(data_mounts, key=_mount_sort_key):
            self._try_archive(rep, rec, key, state, exclude,
                              phase="B data-archive", allow_replace=False)

        # ---- C: early consumption -----------------------------------------
        if key in EARLY_FILES:
            rep.early_winner = state["incumbent"]
            rep.notes.append(
                "%s is read by RenderInit (engine-routine -> engine-routine) BEFORE the "
                "session scans: whatever won above is what the two tables parsed"
                % key)

        # ---- D: root16 loose ----------------------------------------------
        session_kfs = {}
        session_loose = []
        session_files = 0
        if os.path.isdir(root16):
            for path in iter_loose(root16, interned):
                session_files += 1
                k = key_of(os.path.basename(path))
                if k.endswith(".kfs") and k not in data_kfs:
                    session_kfs.setdefault(k, path)
                if k == key:
                    session_loose.append(path)
        rep.scanned["root16_loose_files"] = session_files

        for path in session_loose:
            cand = Candidate("session", "loose", path, phase="D root16-loose",
                             size=_size(path))
            if state["incumbent"] is None:
                state["incumbent"] = cand
                rep.add(cand, "insert", "key was empty")
            else:
                rep.add(cand, "keep-incumbent",
                        "primary-session loose scan is first-wins: an existing data "
                        "key is retained (4BFC43 PUSH 69ED50)")
        if len(session_loose) > 1:
            rep.order_dependent = True
            rep.warnings.append(
                "%d same-name loose files under the primary session: OS encounter "
                "order decides" % len(session_loose))

        # ---- E: archive pass 2 --------------------------------------------
        mounts = [self._mount_record(p, "data")
                  for k, p in data_kfs.items()
                  if os.path.basename(p).lower() in DATA_ARCHIVES]
        mounts += [self._mount_record(p, "session") for p in session_kfs.values()]

        for rec in sorted(mounts, key=_mount_sort_key):
            self._try_archive(rep, rec, key, state, exclude,
                              phase="E archive-pass2", allow_replace=True)

        # ---- F: sessionadd ------------------------------------------------
        if root17 and os.path.isdir(root17):
            collection = []
            add_files = 0
            add_archives = 0
            props_read = False
            if os.path.normcase(os.path.abspath(root17)) in interned:
                rep.warnings.append(
                    "root17 %s was already interned during the root16 recursion "
                    "(engine-routine C2524785-2524789 returns 0 for a known directory): "
                    "the sessionadd scan yields nothing in this configuration"
                    % root17)
                collection = []
            for path in iter_loose(root17, interned):
                add_files += 1
                name = os.path.basename(path)
                k = key_of(name)
                if name.lower() == "properties.txt" and not props_read:
                    props = read_properties(path)
                    if props["based"] is not MISSING:
                        rep.notes.append("sessionadd properties.txt based=%r "
                                         "(not followed recursively)" % props["based"])
                    exclude = [t for t in props["exclude"] if t]
                    props_read = True
                    rep.notes.append("exclude list from %s (%d token(s))"
                                     % (path, len(exclude)))
                    continue
                if k.endswith(".kfs"):
                    rec = self._mount_record(path, "sessionadd")
                    add_archives += 1
                    members, err = self._matching_members(rec, path, key, exclude)
                    if members is None:
                        rep.scanned.setdefault("unenumerable", []).append(path)
                        rep.warnings.append("%s: %s" % (os.path.basename(path), err))
                        members = []
                    for member in members:
                        collection.append(Candidate("sessionadd", "archive", path,
                                                    member.path, rec["priority"],
                                                    "F sessionadd-archive",
                                                    member.size))
                    if k == key:
                        collection.append(Candidate("sessionadd", "loose", path,
                                                    phase="F sessionadd-archive-file",
                                                    size=_size(path)))
                elif k == key:
                    collection.append(Candidate("sessionadd", "loose", path,
                                                phase="F sessionadd-loose",
                                                size=_size(path)))
            rep.scanned["root17_loose_files"] = add_files
            rep.scanned["root17_archives"] = add_archives

            # exclude tokens remove a root16/root18 incumbent (engine-routine)
            if exclude and state["incumbent"] is not None:
                hit = [t for t in exclude if t == key]
                if hit:
                    rep.add(state["incumbent"], "remove",
                            "exclude token %r matches the key exactly and the "
                            "incumbent is root16/root18 origin (engine-routine)" % hit[0])
                    state["incumbent"] = None
                else:
                    near = [t for t in exclude if t.lower() == key]
                    if near:
                        rep.notes.append(
                            "exclude token %r differs only by case from %r; the "
                            "engine compares bytes, so it does NOT match"
                            % (near[0], key))

            # backwards resolve (engine-routine)
            for cand in reversed(collection):
                inc = state["incumbent"]
                if inc is None:
                    state["incumbent"] = cand
                    rep.add(cand, "insert", "no incumbent")
                elif cand.kind == "archive" and inc.kind == "archive":
                    if cand.priority > inc.priority:
                        if key.endswith(".lng") and rep.lng_pair is None:
                            rep.lng_pair = (cand, inc)
                            rep.notes.append(
                                ".lng: engine-routine wraps new+incumbent in a FileLNG "
                                "instead of replacing")
                        state["incumbent"] = cand
                        rep.add(inc, "replace",
                                "archive priority %d > %d (strictly greater only)"
                                % (cand.priority, inc.priority))
                        rep.add(cand, "now-incumbent", "inserted by reverse resolve")
                    else:
                        rep.add(cand, "keep-incumbent",
                                "archive priority %d <= %d (strict-greater rule)"
                                % (cand.priority, inc.priority))
                elif cand.kind == "archive":
                    if inc.role in ("session", "data"):
                        state["incumbent"] = cand
                        rep.add(inc, "replace",
                                "incoming archive replaces a root16/root18 loose "
                                "incumbent")
                        rep.add(cand, "now-incumbent", "inserted by reverse resolve")
                    else:
                        rep.add(cand, "keep-incumbent",
                                "incoming archive; incumbent loose is neither root16 "
                                "nor root18 origin")
                else:
                    state["incumbent"] = cand
                    rep.add(inc, "replace", "incoming sessionadd loose always replaces")
                    rep.add(cand, "now-incumbent", "inserted by reverse resolve")

            loose = [c for c in collection if c.kind == "loose"]
            if len(loose) > 1:
                rep.order_dependent = True
                rep.warnings.append(
                    "%d same-name loose files in one sessionadd collection: "
                    "collection (OS) order decides" % len(loose))

        rep.winner = state["incumbent"]
        return rep

    # -- archive helpers ----------------------------------------------------
    def _mount_record(self, path, role):
        base = os.path.basename(path)
        if role == "sessionadd":
            priority = 3 if base.lower().startswith("mod_") else 2
        else:
            priority = 1 if base.lower().startswith("mod_") else 0
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            mtime = 0
        return {"path": path, "role": role, "priority": priority,
                "mtime": mtime, "slot": slot_of(base), "kind": container_kind(path)}

    def _matching_members(self, rec, path, key, exclude):
        """Members matching the key, in engine enumeration order.

        Root16/root18 archives pass through the full-inner-path exclude gate
        (``engine-routine``, called at C2369610 before basename extraction).
        """
        members, err = self._members(path)
        if members is None:
            return None, err
        gated = rec["role"] in ("session", "data")
        by_path = {m.path: m for m in members}
        out = []
        for p in enumeration_order([m.path for m in members]):
            if key_of(p) != key:
                continue
            if gated and exclude and p.lower() in exclude:
                continue
            out.append(by_path[p])
        return out, None

    def _try_archive(self, rep, rec, key, state, exclude, phase, allow_replace):
        path = rec["path"]
        if rec["kind"] is None:
            rep.scanned.setdefault("unenumerable", []).append(path)
            rep.warnings.append("%s: no readable container header (mounted by the "
                                "engine, so its members are unknown)"
                                % os.path.basename(path))
            return
        matches, err = self._matching_members(rec, path, key, exclude)
        if matches is None:
            rep.scanned.setdefault("unenumerable", []).append(path)
            rep.warnings.append("%s: %s" % (os.path.basename(path), err))
            return
        if not matches:
            return
        first = matches[0]
        cand = Candidate(rec["role"], "archive", path, first.path,
                         rec["priority"], phase, first.size)
        for extra in matches[1:]:
            rep.add(Candidate(rec["role"], "archive", path, extra.path,
                              rec["priority"], phase, extra.size),
                    "skip-member",
                    "this archive already registered the basename from %r "
                    "(first enumeration order wins)" % first.path)
        inc = state["incumbent"]
        if inc is None:
            state["incumbent"] = cand
            rep.add(cand, "insert", "no incumbent when this archive was enumerated")
            return
        if allow_replace and inc.role == "data" and not is_under(path, self.data_dir):
            state["incumbent"] = cand
            rep.add(inc, "replace",
                    "data-origin incumbent vs archive outside data "
                    "(engine-routine 2369627-2369672)")
            rep.add(cand, "now-incumbent", "inserted during archive enumeration")
            return
        reason = ("incoming archive is under data: incumbent kept (engine-routine)"
                  if is_under(path, self.data_dir) else
                  "incumbent is already non-data: kept (engine-routine)")
        if not allow_replace:
            reason = "phase B: a data archive can only fill an empty key"
        rep.add(cand, "keep-incumbent", reason)


def _mount_sort_key(rec):
    # priority DESC, filesystem last-write DESC, then registry slot ascending
    return (-rec["priority"], -rec["mtime"], rec["slot"], rec["path"].lower())


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def resolve(game_root, session_name=None, filename="", **kw):
    return Resolver(game_root, session_name, **kw).resolve(filename)
