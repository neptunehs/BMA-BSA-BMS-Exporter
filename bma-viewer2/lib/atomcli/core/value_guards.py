"""Value-shape rules for the write path (port of ``Core/ValueGuards.cs``).

Every check states the spec section it comes from and produces a message written
for the author, because the failure it prevents is silent in the engine: a
wrong-shape value is accepted by the file grammar and then discarded, clamped or
ignored by the game.

This is the single place the key grammars are stated. It reuses the same tables
the diagnostics use (D019 arities, the ten boolean literals), so a write refusal
and a lint diagnostic can never disagree about a shape.
"""

from .animation_syntax import AnimationValue
from .numeric import try_parse_int
from .value_syntax import (EVENT_ALPHA, EVENT_CAM, EVENT_COLOR, EVENT_NONE,
                           EVENT_SCALE, EVENT_SCRIPT, EventValue, SlashVector,
                           is_boolean_literal, required_key_count)


def in_attachments(block):
    """True when the block sits under an ``attachments/0|1/...`` subtree."""
    path = block.path
    return path.startswith("attachments/") or "/attachments/" in path


def _is_integer(s):
    return try_parse_int(s) is not None


def _vector_reject(key, value, allowed, numeric):
    vec = SlashVector.parse(value)
    count = vec.count
    want = " or ".join(str(a) for a in allowed)

    if count not in allowed:
        return (f"{key} must have {want} components, got {count} "
                "(any other count is discarded by the engine with no error and no log)")

    if numeric and not vec.all_numeric:
        return f"{key} components must all be numbers, got '{value}'"
    return None


def reject(parent, key, value):
    """Why this value must not be written at this location, or None when fine.

    ``parent`` is the block the value lives in (None = document root).
    """
    if parent is None:
        return None

    # ---- animations role values 
    if parent.parent is None and parent.name == "animations":
        _, anim_reject = AnimationValue.try_parse(value)
        return anim_reject               # None when the value parses

    # ---- @-event values: CLASS/arg[/arg...] 
    if parent.is_at_block:
        ev = EventValue.parse(value)
        if ev.action in (EVENT_NONE, EVENT_CAM):
            return None                  # empty and payload-less cam are legal
        if ev.action == EVENT_ALPHA:
            return None if len(ev.args) in (2, 3) else \
                f"alpha/A/B[/C] takes 2 or 3 arguments, got {len(ev.args)}"
        if ev.action == EVENT_SCALE:
            return None if len(ev.args) == 2 else \
                f"scale/A/B takes 2 arguments, got {len(ev.args)}"
        if ev.action == EVENT_COLOR:
            return None if len(ev.args) == 2 else \
                f"color/COLOUR/B takes 2 arguments, got {len(ev.args)}"
        if ev.action == EVENT_SCRIPT:
            return None if len(ev.args) == 1 else \
                f"script/NAME takes 1 argument, got {len(ev.args)}"
        return (f"unknown @-event class '{ev.klass}' -- the documented classes "
                "are cam / alpha / scale / color / script (an unknown class is "
                "silently ignored)")

    # ---- typed attachment keys 
    # trans/coord/time are checked wherever they appear (the D-rules are global
    # too). slot/surface/boolean flags only exist under attachments/0|1/<kind>, so
    # they are scoped to that subtree: a same-named key anywhere else is not one of
    # these and must not be refused.
    v = value.strip()
    in_att = in_attachments(parent)

    if key in ("trans", "coord"):
        # Exactly 4 or 7 numeric components; every other count is discarded by the
        # engine with no error and no log (D019, 
        return _vector_reject(key, v, (4, 7), True)

    if key == "key":
        # The count its attachment kind's parser demands; a wrong count is ignored
        # and the default is used (D020, 
        want = required_key_count(parent.name)
        if want is None:
            return None                  # that kind does not constrain key
        return _vector_reject(key, v, (want,), False)

    if key == "time":
        # Strict: exactly two components, else the record silently becomes
        # (0.0, 24.0) (D021, 
        return _vector_reject(key, v, (2,), True)

    if key == "slot":
        if not in_att:
            return None
        if not _is_integer(v):
            return f"slot must be an integer, got '{v}'"
        slot = try_parse_int(v)
        if slot is None or slot < 0 or slot > 8:
            return (f"slot must be 0..8 (the engine clamps, silently discarding "
                    f"your intent) -- got '{v}'")
        return None

    if key == "surface":
        if not in_att:
            return None
        if not _is_integer(v):
            return f"surface must be an integer, got '{v}'"
        surface = try_parse_int(v)
        if surface is None or surface < 0 or surface > 255:
            return f"surface is clamped to 0..255 (absent means 255) -- got '{v}'"
        return None

    if key in ("compass", "bboxtop", "nopscale", "restart", "iina"):
        if not in_att:
            return None
        # Byte-exact, case-sensitive literals; anything else is silently FALSE
        # (D022, 
        if is_boolean_literal(v):
            return None
        return (f"'{key}' takes one of the engine's ten literals "
                "(1/true/on/enable/yes or 0/false/off/disable/no, "
                f"CASE-SENSITIVE) -- '{v}' would be silently FALSE")

    return None
