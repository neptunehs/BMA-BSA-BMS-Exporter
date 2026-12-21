"""``animations`` role values (port of ``Core/AnimationSyntax.cs``).

The grammar and arities come from the format notes --
the same derivation the clip-path helper encodes: the clip path ends at the .bsa
extension, so ``models/a.bsa/fr:25:50`` has a path of ``models/a.bsa``.

This exists because a written value can be syntactically fine (no braces, no
comment markers) and still be garbage: ``move.bsafr:18:36`` -- a lost '/'.
gluing the modifier onto the clip name -- is a "plain" value whose clip path the
engine cannot resolve. :meth:`AnimationValue.try_parse` refuses it and names the
corrected spelling.
"""

from enum import Enum, auto

from .numeric import try_parse_double, try_parse_int
from .value_syntax import is_numeric  # noqa: F401  (kept for callers)


class AnimShape(Enum):
    PLAIN = auto()        # no '/' at all: token[0] is the whole value
    SINGLE = auto()       # clip.bsa[/fr:A:B][/r:A:B][/m:N][/clip:NAME][/twofold]
    MODEL_ONLY = auto()   # /mo[/fr:A:B]...  (no clip path)
    MULTI = auto()        # /fwd:W1:ANIM1:W2:ANIM2...
    MULTI2 = auto()       # /t:F1:C1:ANIM1:F2:C2:ANIM2...


class AnimationValue:
    """A parsed ``animations`` role value."""

    #: The ``/clip:`` buffer is a fixed 32 bytes and truncates silently.
    CLIP_NAME_MAX_BYTES = 31

    def __init__(self):
        self.shape = AnimShape.PLAIN
        self.raw = ""
        self.tokens = []
        self.clip_path = ""
        self.fr = None                 # (base, scaled), both floats
        self.r = None                  # (start, end), both ints
        self.model_index = None
        self.clip_name = None
        self.twofold = False
        self.fwd = []                  # (weight, anim)
        self.chain = []                # (frames, count, anim)

    @staticmethod
    def try_parse(value):
        """Parses and validates. Returns ``(parsed, None)`` or ``(None, reason)``.

        The reason is written to be shown to the author directly, and names the
        corrected spelling where there is one.
        """
        v = AnimationValue()
        v.raw = value if value is not None else ""
        t = v.raw.strip()
        if len(t) == 0:
            return None, "the animation value is empty"

        v.tokens = t.split("/")

        # ---- plain case: no '/' anywhere
        if len(v.tokens) < 2:
            v.shape = AnimShape.PLAIN
            v.clip_path = t
            reject = v._reject_glued(t)
            if reject:
                return None, reject
            return v, None

        # ---- dispatch on tokens[1]
        t1 = v.tokens[1]

        if _is_dispatch(t1, "fwd"):
            return _parse_multi(v, t1)
        if _is_dispatch(t1, "t"):
            return _parse_multi2(v, t1)
        if t1 == "mo":
            return _parse_model_only(v)
        return _parse_single(v)

    @staticmethod
    def _reject_glued(path):
        """Text after the .bsa extension in a single-token value.

        That is a modifier whose '/' was lost. The clip path ends at the
        extension (the derivation the clip-path helper makes for
        ``models/a.bsa/fr:25:50``), so anything glued on after it was meant to be a
        separate '/' token.
        """
        low = path.lower()
        dot = low.find(".bsa")
        if dot < 0 or dot + 4 >= len(path):
            return None

        clip = path[:dot + 4]
        glued = path[dot + 4:]
        return (f"the modifier is glued to the clip name: '{glued}' follows '{clip}' "
                f"without a '/'. Animation values are clip.bsa/modifier:... "
                f"(e.g. '{clip}/{glued}')")

    def _try_modifier(self, token):
        """Validates one suffix token of the single/mo shapes -> reason or None."""
        if len(token) == 0:
            return ("an animation value must not end with (or contain) an empty "
                    "'/' segment")

        # bare flag
        if token == "twofold":
            self.twofold = True
            return None

        colon = token.find(":")
        if colon < 0:
            return _unknown_modifier(token)

        name = token[:colon]
        args = token[colon + 1:].split(":")

        if name == "fr":
            if len(args) != 2 or try_parse_double(args[0]) is None \
                    or try_parse_double(args[1]) is None:
                return (f"/fr:BASE:SCALED takes two numbers (play SPEED; negatives "
                        f"play backwards) -- got '{token}'")
            self.fr = (try_parse_double(args[0]), try_parse_double(args[1]))
            return None

        if name == "r":
            if len(args) != 2 or try_parse_int(args[0]) is None \
                    or try_parse_int(args[1]) is None:
                return (f"/r:START:END takes two integers (the FRAME range; "
                        f"END -1 means the whole file) -- got '{token}'")
            self.r = (try_parse_int(args[0]), try_parse_int(args[1]))
            return None

        if name == "m":
            if len(args) != 1 or try_parse_int(args[0]) is None:
                return f"/m:N takes one integer (the model index) -- got '{token}'"
            self.model_index = try_parse_int(args[0])
            return None

        if name == "clip":
            if len(args) != 1 or len(args[0]) == 0:
                return f"/clip:NAME takes one non-empty name -- got '{token}'"
            nbytes = len(args[0].encode("utf-8"))
            if nbytes > AnimationValue.CLIP_NAME_MAX_BYTES:
                return (f"/clip:NAME is limited to {AnimationValue.CLIP_NAME_MAX_BYTES} "
                        f"bytes -- '{args[0]}' is {nbytes} and the engine's fixed "
                        "32-byte buffer truncates it silently")
            self.clip_name = args[0]
            return None

        return _unknown_modifier(token)

    def __str__(self):
        return self.raw


def _unknown_modifier(token):
    return (f"unknown animation modifier '/{token}' -- the grammar is "
            "clip.bsa[/fr:A:B][/r:A:B][/m:N][/clip:NAME][/twofold] "
            "(fr: is play SPEED, r: is the FRAME RANGE)")


def _is_dispatch(token, keyword):
    return token == keyword or token.startswith(keyword + ":")


def _parse_single(v):
    v.shape = AnimShape.SINGLE

    clip = v.tokens[0]
    if len(clip) == 0:
        return None, ("the single-clip shape needs a path before the first '/' "
                      "(the /mo, /fwd and /t shapes start with '/')")
    v.clip_path = clip
    reject = v._reject_glued(clip)
    if reject:
        return None, reject

    for i in range(1, len(v.tokens)):
        reject = v._try_modifier(v.tokens[i])
        if reject:
            return None, reject
    return v, None


def _parse_model_only(v):
    v.shape = AnimShape.MODEL_ONLY

    if len(v.tokens[0]) != 0:
        return None, ("the /mo shape has no clip path -- the value starts with '/' "
                      "(e.g. '/mo/r:0:24')")
    for i in range(2, len(v.tokens)):
        reject = v._try_modifier(v.tokens[i])
        if reject:
            return None, reject
    return v, None


def _parse_multi(v, t1):
    v.shape = AnimShape.MULTI

    if len(v.tokens[0]) != 0:
        return None, ("the /fwd shape has no clip path -- the value starts with '/' "
                      "(e.g. '/fwd:1:rare')")
    argstr = t1[4:] if len(t1) > 4 else ""          # strip "fwd:"
    args = argstr.split(":") if len(argstr) > 0 else []
    if len(args) == 0 or len(args) % 2 != 0:
        return None, (f"/fwd takes weight:anim PAIRS -- '{t1}' has {len(args)} "
                      "argument(s), expected an even count (e.g. '/fwd:2:rare:1:spare')")
    for i in range(0, len(args), 2):
        w = try_parse_double(args[i])
        if w is None:
            return None, f"/fwd weight '{args[i]}' is not a number"
        if len(args[i + 1]) == 0:
            return None, "/fwd animation name must not be empty"
        v.fwd.append((w, args[i + 1]))
    return v, None


def _parse_multi2(v, t1):
    v.shape = AnimShape.MULTI2

    if len(v.tokens[0]) != 0:
        return None, ("the /t shape has no clip path -- the value starts with '/' "
                      "(e.g. '/t:1:4:idlemain:1:1:rarelist')")
    argstr = t1[2:] if len(t1) > 2 else ""          # strip "t:"
    args = argstr.split(":") if len(argstr) > 0 else []
    if len(args) == 0 or len(args) % 3 != 0:
        return None, (f"/t takes frames:count:anim TRIPLES -- '{t1}' has {len(args)} "
                      "argument(s), expected a multiple of 3 "
                      "(e.g. '/t:1:4:idlemain:1:1:rarelist')")
    for i in range(0, len(args), 3):
        frames = try_parse_int(args[i])
        count = try_parse_int(args[i + 1])
        if frames is None or count is None:
            return None, f"/t frames/count '{args[i]}:{args[i + 1]}' are not integers"
        if len(args[i + 2]) == 0:
            return None, "/t animation name must not be empty"
        v.chain.append((frames, count, args[i + 2]))
    return v, None
