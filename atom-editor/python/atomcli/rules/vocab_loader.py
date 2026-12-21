"""Lua-function / localisation-key vocabularies for D009 and D010
(port of ``Rules/VocabLoader.cs``).

Two sources, in order:

1. The baked snapshot in :mod:`atomcli.generated.vocab_data` (from
   ``tools/gen_atom_vocab_py.py``), so the tool works offline with no
   configuration.
2. Any extra folders the user points at, so a mod's own ``.lua``/``.lng`` files
   widen the vocabulary instead of producing false positives.

The .lng files are UTF-16LE with BOM -- decoding them as UTF-8 yields zero keys,
which silently turns D010 into "every warning key is unknown". That was measured,
not assumed: it is why :meth:`decode` sniffs the BOM.
"""

import base64
import os
import re
import zlib

from ..core.document import decode_legacy

_FN_DEF = re.compile(r"(?m)^[ \t]*function[ \t]+([A-Za-z_]\w*)[ \t]*\(")
_FN_ASSIGN = re.compile(r"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*function[ \t]*\(")
_LNG_KEY = re.compile(r"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=")


class VocabLoader:
    """Loads and widens the two vocabularies on an :class:`AnalysisContext`."""

    @staticmethod
    def seed_baked(ctx):
        """Seeds both sets from the baked data. Cheap and needs no disk access."""
        from ..generated import vocab_data

        _split_into(ctx.lua_functions, inflate(vocab_data.LUA_PACKED))
        _split_into(ctx.lng_keys, inflate(vocab_data.LNG_PACKED))
        ctx.has_vocabularies = (len(ctx.lua_functions) > 0 and len(ctx.lng_keys) > 0)
        ctx.vocabulary_source = (f"{vocab_data.LUA_FILE_COUNT} .lua + "
                                 f"{vocab_data.LNG_FILE_COUNT} .lng (bundled)")

    @staticmethod
    def add_folder(ctx, root):
        """Adds every ``.lua`` and ``.lng`` under ``root`` to the context.

        Returns how many files were read, so the caller can report "nothing found
        there".
        """
        if not os.path.isdir(root):
            return 0
        read = 0

        for path in _enumerate(root, ".lua"):
            text = _read_text(path)
            if text is None:
                continue
            read += 1
            for m in _FN_DEF.finditer(text):
                ctx.lua_functions.add(m.group(1))
            for m in _FN_ASSIGN.finditer(text):
                ctx.lua_functions.add(m.group(1))

        for path in _enumerate(root, ".lng"):
            text = _read_text(path)
            if text is None:
                continue
            read += 1
            for m in _LNG_KEY.finditer(text):
                ctx.lng_keys.add(m.group(1))

        if read > 0:
            ctx.has_vocabularies = (len(ctx.lua_functions) > 0 and len(ctx.lng_keys) > 0)
            ctx.vocabulary_source += f", +{read} from {root}"
        return read


def inflate(packed):
    """base64 -> raw deflate -> UTF-8.

    The payload is 67k identifiers; stored as string literals it cost 7.6 MB in
    the exe, deflated it is a fraction of that. A corrupt payload returns "" so it
    disables the two rules instead of crashing the tool.
    """
    try:
        raw = base64.b64decode(packed, validate=False)
    except Exception:                                    # pragma: no cover
        return ""
    try:
        # wbits=-15 selects the raw deflate stream (.NET's DeflateStream), with no
        # zlib header/trailer.
        return zlib.decompress(raw, -15).decode("utf-8")
    except zlib.error:                                   # pragma: no cover
        return ""


def _enumerate(root, ext):
    """Every ``*<ext>`` under root, sorted so a rebuild is deterministic.

    A permission-denied subtree must not abort the load, so the walk is
    error-tolerant.
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda _e: None):
        for name in filenames:
            if name.lower().endswith(ext):
                found.append(os.path.join(dirpath, name))
    found.sort()
    return found


def _read_text(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    return decode(raw)


def decode(raw):
    """Decodes a game text file, sniffing the BOM (see the module docstring)."""
    if len(raw) >= 2 and ((raw[0] == 0xFF and raw[1] == 0xFE) or
                          (raw[0] == 0xFE and raw[1] == 0xFF)):
        # Both BOMs decode as UTF-16LE in the C# build; the mismatch only shows on
        # big-endian content, and reproducing it keeps the two readers identical.
        return raw[2:].decode("utf-16-le", "replace")

    if len(raw) >= 3 and raw[0] == 0xEF and raw[1] == 0xBB and raw[2] == 0xBF:
        return raw[3:].decode("utf-8", "replace")

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return decode_legacy(raw)


def _split_into(target, joined):
    if not joined:
        return
    for s in joined.split("\n"):
        if len(s) > 0:
            target.add(s)
