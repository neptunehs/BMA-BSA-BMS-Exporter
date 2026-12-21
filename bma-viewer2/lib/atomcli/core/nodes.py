"""Tree nodes (port of ``Core/BlockNode.cs``, ``Core/ScalarEntry.cs``,
``Core/OpaqueNode.cs``).

A node's text lives in the document's line list, so a node is an index into that
list plus its parsed fields. Mutation always goes through the document, which is
what keeps the line indices of every other node valid (``AtomDocument`` shifts
them in :meth:`insert_line` / :meth:`remove_line_at`).
"""


class OpaqueNode:
    """Text the tokenizer did not recognise, preserved verbatim.

    Keeps structure-preserving round-trip (R5) true even on the 8 brace-damaged
    official files (```` ).
    """

    def __init__(self, text=""):
        self.text = text

    def clone(self):
        return OpaqueNode(self.text)

    def __str__(self):
        t = self.text
        if len(t) > 40:
            return t[:40].replace("\n", "\\n") + "..."
        return t.replace("\n", "\\n")


class ScalarEntry:
    """A parsed ``key=value`` statement, bound to one line of the document."""

    def __init__(self, key="", value="", line_index=0, parent=None):
        self.key = key
        self.value = value
        self.line_index = line_index
        self.parent = parent
        self._doc = None

    def bind(self, doc):
        """Bind to a document and register for line-index bookkeeping.

        Idempotent: parsing binds root scalars twice, and a duplicate
        registration would make the index shift apply twice.
        """
        if self._doc is doc:
            return
        self._doc = doc
        doc.register_tracked(self)

    @property
    def document(self):
        return self._doc

    @property
    def indent(self):
        """Leading whitespace of the original line (requirement R3)."""
        raw = self._doc.line_at(self.line_index) if self._doc is not None else ""
        i = 0
        while i < len(raw) and raw[i] in " \t":
            i += 1
        return raw[:i]

    @property
    def value_contains_equals(self):
        return "=" in self.value

    def commit(self):
        """Write key/value back to the owning line.

        Indentation and any trailing comment are preserved, which is what keeps an
        edit local: nothing else on the line is touched.

        So is anything that precedes the statement on that line. A line may end a
        block *and* carry a statement (``  }]]`` in
        ``atoms/neutral/phoenix2/phoenix2.atom``); the parser consumes the leading
        closers before reading the statement, so rebuilding the line from
        ``indent + key + value`` would drop them and take the file from 102/102 to
        102/101 braces -- an edit the save guard then refuses forever
        ( hazard 5).
        """
        if self._doc is None:
            return
        raw = self._doc.line_at(self.line_index)

        comment = ""
        cut = self.comment_start(raw)
        if cut >= 0:
            comment = raw[cut:]

        prefix = raw[:self.statement_offset(raw)]
        eq = "" if len(self.key) == 0 else "="
        self._doc.replace_line(self.line_index, prefix + self.key + eq + self.value + comment)

    @staticmethod
    def statement_offset(line):
        """Index in a raw line where the statement itself begins.

        That is: after the indentation, and after any leading ``}`` closers (with
        the whitespace that follows each of them) -- exactly the prefix the parser
        skips before it reads the key.
        """
        cut = ScalarEntry.comment_start(line)
        limit = cut if cut >= 0 else len(line)

        i = 0
        while i < limit and line[i].isspace():
            i += 1
        while i < limit and line[i] == "}":
            i += 1
            while i < limit and line[i].isspace():
                i += 1
        return i

    @staticmethod
    def comment_start(line):
        """Index of the comment start within a raw line, or -1 when none."""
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
                return i
            if c == "#":
                return i
            i += 1
        return -1

    def __str__(self):
        return self.key + "=" + self.value


class BlockNode:
    """A parsed ``NAME { ... }`` block; children keep original file order (R4)."""

    def __init__(self, name="", inline_value=None, line_index=0, parent=None):
        self.line_index = line_index
        self.inline_value = inline_value
        self.parent = parent
        self.name = name
        self.children = []
        self._doc = None

    def bind(self, doc):
        if self._doc is doc:
            return
        self._doc = doc
        doc.register_tracked(self)

    @property
    def document(self):
        return self._doc

    @property
    def is_at_block(self):
        return self.name.startswith("@")

    @property
    def scalars(self):
        return [c for c in self.children if isinstance(c, ScalarEntry)]

    @property
    def blocks(self):
        return [c for c in self.children if isinstance(c, BlockNode)]

    def scalar(self, key):
        for s in self.scalars:
            if s.key == key:
                return s
        return None

    def scalars_of(self, key):
        return [s for s in self.scalars if s.key == key]

    def block(self, name):
        for b in self.blocks:
            if b.name == name:
                return b
        return None

    def blocks_of(self, name):
        return [b for b in self.blocks if b.name == name]

    def all_scalars(self):
        for c in self.children:
            if isinstance(c, ScalarEntry):
                yield c
            elif isinstance(c, BlockNode):
                for s in c.all_scalars():
                    yield s

    @property
    def path(self):
        """Path used in diagnostics, e.g. ``arena_params/longattack``."""
        if self.parent is None:
            return self.name
        p = self.parent.path
        return self.name if len(p) == 0 else p + "/" + self.name

    # -------------------------------------------------------------- mutation

    def child_indent(self):
        """Indentation for a NEW direct child of this block.

        Taken from the block's existing children when it has any, so an append
        always matches its neighbours; otherwise derived from the header using the
        document's own measured indent step. Never a hardcoded two spaces -- the
        corpus contains 2-, 4-, 6- and 8-space files.
        """
        for c in self.children:
            raw = self._doc.line_at(c.line_index) if self._doc is not None else None
            if not raw:
                continue
            return _indent_of(raw)
        return self._indent_of_header() + " " * (self._doc.indent_step if self._doc is not None else 2)

    def add_scalar(self, key, value):
        """Append ``key=value`` as the last child, before the closing brace.

        Returns the new entry, or None when the block has no locatable close brace
        -- in which case nothing is written, so an unbalanced file is never made
        worse.
        """
        if self._doc is None:
            return None
        close = self.find_close_line()
        if close < 0:
            return None

        indent = self.child_indent()
        self._doc.insert_line(close, f"{indent}{key}={value}")
        e = ScalarEntry(key=key, value=value, line_index=close, parent=self)
        e.bind(self._doc)
        self.children.append(e)
        return e

    def remove_scalar(self, s):
        """Remove a scalar and its line.

        A line that *also* closes one or more blocks keeps those closers: only the
        statement is removed (`  }]]` becomes `  }`), because deleting the whole
        line would delete a `}` that belongs to a block ( hazard 5).
        """
        if self._doc is None:
            return False
        try:
            self.children.remove(s)
        except ValueError:
            return False

        raw = self._doc.line_at(s.line_index)
        offset = ScalarEntry.statement_offset(raw)
        if offset <= len(_indent_of(raw)):
            self._doc.remove_line_at(s.line_index)
        else:
            self._doc.replace_line(s.line_index, raw[:offset].rstrip())
        return True

    def add_block(self, name, entries=()):
        """Append a child block ``name { k=v ... }`` and return it.

        The indent follows the document's own step, so the result nests correctly
        in both 2-space and 4-space files.
        """
        if self._doc is None:
            raise RuntimeError("block is not bound to a document")
        close = self.find_close_line()
        if close < 0:
            close = self._doc.line_count

        indent = self.child_indent()
        inner = indent + " " * self._doc.indent_step
        self._doc.insert_line(close, f"{indent}{name} {{")
        b = BlockNode(name=name, line_index=close, parent=self)
        b.bind(self._doc)

        cursor = close + 1
        for (k, v) in entries:
            self._doc.insert_line(cursor, f"{inner}{k}={v}")
            se = ScalarEntry(key=k, value=v, line_index=cursor, parent=b)
            se.bind(self._doc)
            b.children.append(se)
            cursor += 1
        self._doc.insert_line(cursor, f"{indent}}}")
        self.children.append(b)
        return b

    def remove_block(self, b):
        if self._doc is None:
            return False
        open_ = b.line_index
        close = b.find_close_line(self._doc)
        if open_ < 0 or close < 0:
            return False

        for i in range(close, open_ - 1, -1):
            self._doc.remove_line_at(i)

        # Unlink from the tree. This must use b.parent, not `self`: the receiver is
        # the containing block, whose own parent is one level higher, so removing
        # from `self.parent` silently failed to detach the child.
        if b.parent is not None:
            try:
                b.parent.children.remove(b)
            except ValueError:                           # pragma: no cover
                pass
        else:
            self._doc.top.remove(b)
        return True

    def find_close_line(self, doc=None):
        """Line index of the '}' closing this block, or -1 when unbalanced."""
        if doc is None:
            doc = self._doc
        if doc is None:
            return -1

        depth = 0
        for i in range(self.line_index, doc.line_count):
            code = _strip_comment(doc.line_at(i))
            for c in code:
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        return i
        return -1

    def rename(self, new_name):
        """Rewrite only the block's header line, in place.

        The replacement is surgical: the old name is located immediately after the
        indentation and exactly that span is swapped. Reconstructing the line from
        indent/name/value/comment parts would silently drop the spacing between '{'
        and a trailing '// comment', reformatting a line the user never touched.

        Used by the arena_bonuses renumbering, which must keep the 1..N sequence
        contiguous after a delete.
        """
        if self._doc is None or len(self.name) == 0:
            return False
        raw = self._doc.line_at(self.line_index)
        start = len(_indent_of(raw))

        if start + len(self.name) > len(raw) or raw[start:start + len(self.name)] != self.name:
            return False                    # the header no longer looks the way we remember it

        self._doc.replace_line(self.line_index,
                               raw[:start] + new_name + raw[start + len(self.name):])
        self.name = new_name
        return True

    def _indent_of_header(self):
        return "" if self._doc is None else _indent_of(self._doc.line_at(self.line_index))

    def __str__(self):
        return f"{self.name} {{ ... }}"


def _indent_of(raw):
    i = 0
    while i < len(raw) and raw[i] in " \t":
        i += 1
    return raw[:i]


def _strip_comment(line):
    from .document import AtomDocument
    return AtomDocument.strip_comment(line)
