"""Number parsing with .NET semantics.

The C# editor validates values with ``int.TryParse`` and ``double.TryParse``
(the D-rules), and Python's ``int()``/``float()`` do **not**
accept the same language: Python takes ``1_000`` and full-width digits, .NET does
not. A port that used ``int()`` would accept values the C# build rejects, so the
guard would stop agreeing with the reference implementation.

So both parsers are re-stated here against the .NET styles actually used:

``int.TryParse(s)``                 -> NumberStyles.Integer
    AllowLeadingWhite | AllowTrailingWhite | AllowLeadingSign, decimal digits
    only, within Int32 range.

``double.TryParse(s, Float, inv)``  -> NumberStyles.Float
    AllowLeadingWhite | AllowTrailingWhite | AllowLeadingSign |
    AllowDecimalPoint | AllowExponent. .NET Core 3.0+ also accepts the invariant
    Infinity/NaN symbols (ordinal, so ``infinity`` is not one of them) and
    returns infinity on overflow instead of failing.
"""

import re

_INT32_MIN = -2147483648
_INT32_MAX = 2147483647

# Char.IsWhiteSpace covers more than the ASCII set; the extra characters that can
# actually reach a value in this format are the Unicode spaces, so they are listed
# rather than using str.strip() (which would also strip e.g. U+2028).
_WS = " \t\n\v\f\r\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006" \
      "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")

_SPECIAL = {
    "Infinity": float("inf"),
    "+Infinity": float("inf"),
    "-Infinity": float("-inf"),
    "NaN": float("nan"),
}


def _strip_ws(s):
    return s.strip(_WS)


def try_parse_int(s):
    """int or None, mirroring ``int.TryParse(s, NumberStyles.Integer)``."""
    if s is None:
        return None
    body = _strip_ws(s)
    if not body or not _INT_RE.match(body):
        return None
    try:
        v = int(body, 10)
    except ValueError:                                   # pragma: no cover
        return None
    if v < _INT32_MIN or v > _INT32_MAX:
        return None
    return v


def try_parse_double(s):
    """float or None, mirroring ``double.TryParse(s, NumberStyles.Float, inv)``."""
    if s is None:
        return None
    body = _strip_ws(s)
    if not body:
        return None
    if body in _SPECIAL:
        return _SPECIAL[body]
    if not _FLOAT_RE.match(body):
        return None
    try:
        return float(body)
    except ValueError:                                   # pragma: no cover
        return None


def is_integer_literal(s):
    """True for a plain decimal integer with no sign and no leading zero.

    This is ``StructureOps.IsInteger``: the arena_bonuses child numbering test.
    It is deliberately stricter than :func:`try_parse_int` -- ``01`` and ``+1``
    are not bonus numbers.
    """
    if not s:
        return False
    return all("0" <= c <= "9" for c in s) and (len(s) == 1 or s[0] != "0")
