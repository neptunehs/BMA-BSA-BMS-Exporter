"""The parsed .atom document (port of ``Core/AtomDocument.cs``).

Round-trip strategy (spec requirement R1): the file is split into PHYSICAL LINES
once and every line keeps its exact original text. The tree is built from that
line list plus a brace-depth scan, and serialisation just concatenates the list
again -- which makes byte-identical round-trip structural rather than best-effort.

Grammar (```` )::

    atom_file       := { top_level_block }
    top_level_block := NAME '{' { entry } '}'
    entry           := KEY '=' VALUE | NAME '{' { entry } '}'

A statement ends at a newline, '{' or '}'.
"""

from enum import Enum, auto

from .numeric import try_parse_int  # noqa: F401  (re-exported for callers)


class AtomEncodingKind(Enum):
    UTF8 = auto()
    UTF8_BOM = auto()
    UTF16_LE = auto()
    UTF16_BE = auto()
    LEGACY = auto()


_CP1251 = "cp1251"


def decode_legacy(raw):
    """cp1251 with .NET's tolerance.

    .NET's cp1251 maps the two undefined bytes to C1 controls; Python's codec
    raises on them. Decode byte by byte and map an undefined byte to chr(byte)
    so it round-trips instead of becoming U+FFFD / '?'.
    """
    out = []
    for b in raw:
        try:
            out.append(bytes([b]).decode(_CP1251))
        except UnicodeDecodeError:
            out.append(chr(b))          # C1 control, the .NET mapping
    return "".join(out)


_decode_cp1251 = decode_legacy


def _encode_cp1251(text):
    out = bytearray()
    for ch in text:
        try:
            out.extend(ch.encode(_CP1251))
        except UnicodeEncodeError:
            o = ord(ch)
            out.append(o if o < 0x100 else 0x3F)
    return bytes(out)


class AtomDocument:
    """A parsed .atom document, preserving everything R1 needs."""

    def __init__(self):
        self._lines = []
        self._endings = []          # per-line line terminator, parallel to _lines
        self.top = []
        self.root_scalars = []
        self.source_encoding = AtomEncodingKind.UTF8
        self.newline = "\n"         # the dominant style, used for INSERTED lines
        self.raw_text = ""
        self.unclosed_depth = 0
        self.indent_step = 2
        self._tracked = []

    # ---------------------------------------------------------------- queries

    @property
    def line_count(self):
        return len(self._lines)

    @property
    def top_blocks(self):
        return self.top

    def top_block(self, name):
        for b in self.top:
            if b.name == name:
                return b
        return None

    def top_blocks_of(self, name):
        return [b for b in self.top if b.name == name]

    # ------------------------------------------------------------------ lines

    @staticmethod
    def split_lines(text):
        """Split into ``(lines, endings)``; a trailing newline yields a final EMPTY line.

        Without the empty final element the last newline is silently lost: on the
        first C# run this cost 3141 of 3196 files.

        The ending of every physical line is kept **per line**, not as one style for
        the whole document. The shipped corpus is not uniformly terminated
        (measured: ``atoms/Boss/loki.atom`` has 456 CRLF and 4 bare LF;
        ``atoms/human/archmage.atom`` 430 CRLF and 1 bare LF), so a single
        document-wide newline rewrites lines the user never touched -- and then R1
        ("byte-identical round-trip") is false for exactly those files. Keeping the
        endings costs nothing and makes R1 hold for all 598 corpus files.
        """
        lines = []
        endings = []
        start = 0
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "\r":
                lines.append(text[start:i])
                if i + 1 < n and text[i + 1] == "\n":
                    endings.append("\r\n")
                    i += 1
                else:
                    endings.append("\r")
                start = i + 1
            elif ch == "\n":
                lines.append(text[start:i])
                endings.append("\n")
                start = i + 1
            i += 1
        if start < n:
            lines.append(text[start:])
            endings.append("")
        elif lines:
            lines.append("")                     # trailing newline
            endings.append("")
        return lines, endings

    def line_at(self, i):
        return self._lines[i] if 0 <= i < len(self._lines) else ""

    def replace_line(self, i, s):
        """Replace a line's text, keeping the ending that line already had."""
        if 0 <= i < len(self._lines):
            self._lines[i] = s

    # ------------------------------------------------- line-index bookkeeping

    def register_tracked(self, node):
        """Register a node whose position is an absolute line index.

        Inserting or deleting a line moves every node after it; without the
        shifting below those indices go stale and a later ``ScalarEntry.commit``
        writes to the WRONG LINE -- producing a file that still parses but has
        lost a block header. That failure is silent, so the shifting lives at the
        one place lines are inserted or removed.
        """
        self._tracked.append(node)

    @property
    def tracked_nodes(self):
        return self._tracked

    def insert_line(self, index, s):
        at = index
        if at < 0:
            at = 0
        elif at > len(self._lines):
            at = len(self._lines)
        self._lines.insert(at, s)
        # A NEW line takes the document's dominant ending; every existing line keeps
        # the one it had (see split_lines).
        self._endings.insert(at, self.newline)
        for node in self._tracked:
            if node.line_index >= at:
                node.line_index += 1

    def remove_line_at(self, index):
        if index < 0 or index >= len(self._lines):
            return
        del self._lines[index]
        del self._endings[index]
        for i in range(len(self._tracked) - 1, -1, -1):
            node = self._tracked[i]
            idx = node.line_index
            if idx == index:
                del self._tracked[i]            # this line is gone
            elif idx > index:
                node.line_index = idx - 1

    # -------------------------------------------------------------- serialize

    def serialize(self):
        """Every line with the ending it was read with (see :meth:`split_lines`)."""
        return "".join(l + e for l, e in zip(self._lines, self._endings))

    def to_bytes(self):
        """Serialize in the source encoding, preamble included.

        ``GetBytes`` never emits the BOM -- the C# build shipped that bug and
        silently stripped the mark from every UTF-8-BOM / UTF-16 file, so the
        saved file came back as mojibake (R6 broken). Fixed there to
        ``GetPreamble + GetBytes``; the same rule is applied here.
        """
        text = self.serialize()
        if self.source_encoding is AtomEncodingKind.UTF16_LE:
            return b"\xff\xfe" + text.encode("utf-16-le")
        if self.source_encoding is AtomEncodingKind.UTF16_BE:
            return b"\xfe\xff" + text.encode("utf-16-be")
        if self.source_encoding is AtomEncodingKind.UTF8_BOM:
            return b"\xef\xbb\xbf" + text.encode("utf-8")
        if self.source_encoding is AtomEncodingKind.LEGACY:
            return _encode_cp1251(text)
        return text.encode("utf-8")

    def save_as(self, path):
        with open(path, "wb") as fh:
            fh.write(self.to_bytes())

    def save(self, path):
        """Write over the original, keeping a ``.bak`` copy ("""
        import os
        import shutil
        if os.path.exists(path):
            shutil.copyfile(path, path + ".bak")
        self.save_as(path)

    # ------------------------------------------------------------------ parse

    @classmethod
    def parse_file(cls, path):
        with open(path, "rb") as fh:
            raw = fh.read()
        text, kind = cls.decode(raw)
        doc = cls.parse(text)
        doc.source_encoding = kind
        return doc

    @classmethod
    def parse(cls, text):
        from .nodes import BlockNode, ScalarEntry

        doc = cls()
        doc.raw_text = text
        doc.newline = "\r\n" if "\r\n" in text else "\n"
        doc._lines, doc._endings = cls.split_lines(text)

        stack = []
        for i, raw in enumerate(doc._lines):
            code = cls.strip_comment(raw).strip()
            if not code:
                continue

            while code and code[0] == "}":
                if stack:
                    stack.pop()
                code = code[1:].lstrip()
            if not code:
                continue

            opens = code.endswith("{")
            head = code[:-1].rstrip() if opens else code
            if not head:
                continue

            if opens:
                name, inline = head, None
                eq = head.find("=")
                if eq >= 0:
                    name = head[:eq].strip()
                    inline = head[eq + 1:].strip()

                b = BlockNode(name=name, inline_value=inline, line_index=i)
                b.bind(doc)
                if stack:
                    stack[-1].children.append(b)
                else:
                    doc.top.append(b)
                stack.append(b)
            else:
                key, val = head, ""
                eq = head.find("=")
                if eq >= 0:
                    key = head[:eq].strip()
                    val = head[eq + 1:].strip()

                s = ScalarEntry(key=key, value=val, line_index=i)
                s.bind(doc)
                if stack:
                    stack[-1].children.append(s)
                else:
                    doc.root_scalars.append(s)

        doc.unclosed_depth = len(stack)
        for b in doc.top:
            cls._fixup_parents(b, None)
        for s in doc.root_scalars:
            s.parent = None
            s.bind(doc)
        doc.indent_step = cls._measure_indent_step(doc._lines)
        return doc

    @staticmethod
    def _measure_indent_step(lines):
        """Smallest positive indent width -- the nesting step the author used.

        2-space and 4-space files are both common in the corpus (6 and 8 occur
        too), so a hardcoded '  ' would misalign new lines in half of them.
        """
        best = None
        for raw in lines:
            if not raw:
                continue
            i = 0
            while i < len(raw) and raw[i] in " \t":
                i += 1
            if i == 0 or i == len(raw):
                continue
            if best is None or i < best:
                best = i
            if best == 1:
                break
        return 2 if best is None else best

    @staticmethod
    def _fixup_parents(b, parent):
        b.parent = parent
        for c in b.children:
            if hasattr(c, "children"):
                AtomDocument._fixup_parents(c, b)
            else:
                c.parent = b

    @staticmethod
    def strip_comment(line):
        """Remove a ``//`` or ``#`` comment, leaving code + leading indent."""
        in_str = False
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if in_str:
                if c == "\\":
                    i += 1
                elif c == '"':
                    in_str = False
                i += 1
                continue
            if c == '"':
                in_str = True
                i += 1
                continue
            if c == "/" and i + 1 < n and line[i + 1] == "/":
                return line[:i]
            if c == "#":
                return line[:i]
            i += 1
        return line

    # ----------------------------------------------------------------- decode

    @staticmethod
    def decode(raw):
        """bytes -> (text, AtomEncodingKind)."""
        if len(raw) >= 2 and raw[0] == 0xFF and raw[1] == 0xFE:
            return raw[2:].decode("utf-16-le"), AtomEncodingKind.UTF16_LE
        if len(raw) >= 2 and raw[0] == 0xFE and raw[1] == 0xFF:
            return raw[2:].decode("utf-16-be"), AtomEncodingKind.UTF16_BE
        if len(raw) >= 3 and raw[0] == 0xEF and raw[1] == 0xBB and raw[2] == 0xBF:
            return raw[3:].decode("utf-8"), AtomEncodingKind.UTF8_BOM

        try:
            return raw.decode("utf-8"), AtomEncodingKind.UTF8
        except UnicodeDecodeError:
            # Legacy codepage: the shipped Russian content (9 of the 3196 official
            # files take this path). A strict UTF-8 read is what distinguishes the
            # two, so the fallback must not be widened to "replace".
            return decode_legacy(raw), AtomEncodingKind.LEGACY

    # ------------------------------------------------------- structural facts

    @staticmethod
    def brace_counts(text):
        """Raw '{' vs '}' counts with ``//`` and ``#`` comments removed.

        The only reliable imbalance test: the tolerant parse hides surplus '}'.
        (```` )
        """
        o = c = 0
        in_str = False
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if in_str:
                if ch == "\\":
                    i += 1
                elif ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
                i += 1
                continue
            if ch == "/" and i + 1 < n and text[i + 1] == "/":
                while i < n and text[i] != "\n":
                    i += 1
                continue
            if ch == "#":
                while i < n and text[i] != "\n":
                    i += 1
                continue
            if ch == "{":
                o += 1
            elif ch == "}":
                c += 1
            i += 1
        return (o, c)

    def is_brace_balanced(self):
        o, c = self.brace_counts(self.serialize())
        return o == c

    def introduced_imbalance(self, was_balanced_at_load):
        return was_balanced_at_load and not self.is_brace_balanced()
