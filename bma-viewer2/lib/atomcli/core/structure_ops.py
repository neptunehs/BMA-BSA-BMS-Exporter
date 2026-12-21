"""Legality rules for structural edits + arena_bonuses numbering
(port of ``Core/StructureOps.cs``).

Grammar recap (```` ): a statement is terminated by a
newline, '{' or '}'. Comments ('//' and '#') are stripped BEFORE the key/value
split, and the split is on the FIRST '=' only. Those four facts are why the checks
below exist: anything they let through is silently truncated on the next read.
"""

from .numeric import is_integer_literal, try_parse_int


def reject_name(name, what):
    """Why a key or block name cannot be used, or None when it is fine.

    The message is written to be shown to the user directly.
    """
    if name is None:
        return what + " must not be empty."
    if len(name) == 0:
        return what + " must not be empty."
    if name.strip() != name:
        return what + " must not start or end with a space."

    for c in name:
        if c == "{" or c == "}":
            return what + " must not contain '{' or '}' -- they end the statement."
        if c == "=":
            return what + " must not contain '=' -- the line is split on the first one."
        if c == "\n" or c == "\r":
            return what + " must not contain a line break."
        if c == '"':
            return what + " must not contain a quote."
        if c == "#":
            return what + " must not contain '#' -- it starts a comment."

    if "//" in name:
        return what + " must not contain '//' -- it starts a comment."
    if name[-1].isspace():
        return what + " must not end with whitespace."

    return None


def reject_value(value):
    """Why a value cannot be written, or None when it is fine.

    A value may legitimately contain '=' (the split is on the first one only), but
    it must not contain a brace or a comment marker: both would be silently
    truncated on re-read, which is data loss rather than a visible error.
    """
    if value is None:
        return None
    for c in value:
        if c == "{" or c == "}":
            return "Value must not contain '{' or '}'."
        if c == "\n" or c == "\r":
            return "Value must not contain a line break."
        if c == "#":
            return ("Value must not contain '#' -- everything after it is a comment "
                    "and would be lost when the file is read back.")
    if "//" in value:
        return ("Value must not contain '//' -- everything after it is a comment "
                "and would be lost when the file is read back.")
    return None


def is_integer(s):
    """True when ``s`` is a plain decimal integer (no sign, no leading zero)."""
    return is_integer_literal(s)


# ------------------------------------------------------------ arena_bonuses

def add_arena_bonus(arena_bonuses, entries=()):
    """Add a new ``arena_bonuses/N{}`` with the next free number and return it.

    Numbering must be 1-based and contiguous: a gap silently truncates the list
    (```` ). So the number is never chosen by the
    caller -- it is always max(existing)+1, which keeps the sequence contiguous
    even if the file already had a gap.
    """
    best = 0
    for c in arena_bonuses.blocks:
        if is_integer_literal(c.name):
            n = try_parse_int(c.name)
            if n is not None and n > best:
                best = n
    return arena_bonuses.add_block(str(best + 1), entries)


def remove_arena_bonus(arena_bonuses, bonus):
    """Remove an ``arena_bonuses/N{}`` and renumber survivors to 1..N."""
    if bonus.parent is None or bonus.parent is not arena_bonuses:
        return False
    if not arena_bonuses.remove_block(bonus):
        return False
    renumber_arena_bonuses(arena_bonuses)
    return True


def renumber_arena_bonuses(arena_bonuses):
    """Rewrite child block names to 1..N in file order.

    This is what a plain delete would otherwise leave invalid.
    """
    n = 1
    for c in arena_bonuses.blocks:
        if c.name != str(n):
            c.rename(str(n))
        n += 1


def first_key_of(block):
    """The first key a block already has, or None (default-offering helper)."""
    for s in block.scalars:
        return s.key
    return None


def has_key(block, key):
    """Whether a key is already present in the block."""
    return any(s.key == key for s in block.scalars)
