"""Splitting an ``animations`` value into clip name + parameters.

The grammar is ``animation_name=path.bsa/fr:BASE:SCALED[/r:][/m:][/clip:][/twofold]``
(the "Animation Entry Format" notes), and two shapes ship. Measured
over the 598-file snapshot, **8824** rows, exhaustive (0 rows of any other shape):

| Shape | Rows | Example |
|---|---:|---|
| clip + parameters | 7543 (1 with no parameters) | ``rare=driller_rare.bsa/fr:25:50`` |
| parameters only, empty clip name | 1281 | ``idle=/t:1:4:idlemain:1:1:rare`` (``/t:`` 624, ``/fwd:`` 615, ``/mo`` 42) |

Kept as pure functions (no tkinter) so the split/join round-trip can be tested headlessly
— the property that matters is that opening a row and saving it without typing must not
rewrite the value.
"""

import re

#: A clip token: no whitespace or '/', ending in ``.bsa``, then either '/' or end.
CLIP_RE = re.compile(r"^([^\s/]+\.bsa)(?:/(.*))?$", re.I | re.S)

#: First token of a parameter chain that means "this row does not carry a clip":
#: ``/t:`` and ``/fwd:`` name *other* roles, ``/mo`` is model-only by definition.
_NO_CLIP_TOKENS = ("mo", "t", "fwd")


def split_value(value):
    """``"a.bsa/fr:25:50"`` -> ``("a.bsa", "fr:25:50")``; chains -> ``("", "/t:…")``."""
    v = (value or "").strip()
    if not v:
        return "", ""
    m = CLIP_RE.match(v)
    if not m:
        return "", v
    return m.group(1), (m.group(2) or "")


def join_value(clip, params):
    """Inverse of :func:`split_value`, byte-preserving.

    Parameters that already start with ``/`` do not get a second one, and an empty clip
    name keeps the value exactly as the author wrote it (the chain forms).
    """
    clip = (clip or "").strip()
    params = (params or "").strip()
    if not clip:
        return params
    if not params:
        return clip
    return clip + params if params.startswith("/") else clip + "/" + params


def references_other_clip(params):
    """True when the parameters already name something other than this row's clip.

    That covers a ``.bsa`` token anywhere, and the chain/model-only openers
    (``/t:``, ``/fwd:``, ``/mo``) — for those, adding a clip name would change what the
    row means, so the "fill missing names" helper must leave them alone.
    """
    p = (params or "").strip()
    if not p:
        return False
    if ".bsa" in p.lower():
        return True
    first = p.lstrip("/").split("/")[0].split(":")[0].strip().lower()
    return first in _NO_CLIP_TOKENS


def suggest_clip(atom_stem, role):
    """The naming default for a row with no clip: ``<atom stem>_<role>.bsa``.

    A *default*, not a format law: the corpus follows it for only 1185/7543 clip-bearing
    rows, so the caller always shows it for confirmation and the author
    can still edit it.
    """
    stem = (atom_stem or "").strip()
    role = (role or "").strip()
    if not stem or not role:
        return ""
    return "%s_%s.bsa" % (stem, role)
