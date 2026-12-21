"""``/``-separated value syntax (port of ``Core/ValueSyntax.cs``).

A "/"-separated value such as ``trans=0/0.3/0/0/-0/0/0.3`` or ``frame=17/22``.

**The component count is data, not a constant.** Measured over the official
corpus (```` ): ``trans`` is 7 floats in 7988 lines and
**4 floats in 7177**; ``coord`` is 7 in 1156 and 4 in 42; ``key`` is 4 in 1795 and
13 in 210; ``frame`` is 1 in 4333 and 2 in 8033. A widget that assumed a fixed
arity would rewrite thousands of legal lines into a different -- and illegal --
shape. So the count is round-tripped, and only each component is validated.
"""

from .numeric import try_parse_double

# Literals the engine's boolean parser accepts, and nothing else.
#
# The comparison is byte-exact and CASE-SENSITIVE (````
# ): "1"/"0"/"true" are compared inline, on/false/off through a
# byte-compare helper, and enable/yes/disable/no through a plain memcmp helper --
# none of which fold case. So ``compass=TRUE`` and ``compass=2`` are both FALSE
# with no error, which is what D022 reports.
BOOLEAN_TRUE_LITERALS = ("1", "true", "on", "enable", "yes")
BOOLEAN_FALSE_LITERALS = ("0", "false", "off", "disable", "no")

# The five attachment keys that are boolean flags rather than values. All five
# read through the same engine path and share the literal set above.
BOOLEAN_FLAG_KEYS = ("compass", "bboxtop", "nopscale", "restart", "iina")

_FLAG_BITS = {
    "compass": "0x20  (bit 5)",
    "bboxtop": "0x200 (bit 9)",
    "nopscale": "0x400 (bit 10)",
    "restart": "0x10  (bit 4)",
    "iina": "0x800 (bit 11)",
}


def is_numeric(s):
    """True for a float literal, using invariant culture."""
    return try_parse_double(s) is not None


def layout_for(count):
    """Component names for a value the engine actually accepts.

    ``trans``/``coord`` have exactly TWO legal arities, verified against the
    engine: 7 and 4 floats, every other count discarded. The 7-float form is
    ``posX/posY/posZ/pitch/yaw/roll/scale``; the 4-float form is
    ``pitch/yaw/roll/scale`` with **no position**. See ````
    .

    Returns None for any other count -- and that is the point: the engine discards
    those silently, so the editor must both label them None and flag them.
    """
    if count == 7:
        return ["posX", "posY", "posZ", "pitch", "yaw", "roll", "scale"]
    if count == 4:
        return ["pitch", "yaw", "roll", "scale"]
    return None


def flag_bit_for(key):
    return _FLAG_BITS.get(key)


def is_boolean_literal(value):
    """Whether the engine's boolean parser recognises this literal.

    Case-sensitive on purpose: ``True`` genuinely does not work in the game, and
    reporting it is correct rather than a false positive.
    """
    return value in BOOLEAN_TRUE_LITERALS or value in BOOLEAN_FALSE_LITERALS


def boolean_value_of(value):
    """What the engine will actually do with this value (for diagnostic text)."""
    return value in BOOLEAN_TRUE_LITERALS


class SlashVector:
    """A "/"-separated value; components are kept verbatim (never reformatted)."""

    __slots__ = ("parts",)

    def __init__(self):
        self.parts = []

    @property
    def all_numeric(self):
        for p in self.parts:
            if not is_numeric(p):
                return False
        return True

    @staticmethod
    def parse(value):
        """Split on '/'. An empty input yields an empty vector, which is the
        correct representation of ``key=``."""
        v = SlashVector()
        if not value:
            return v
        for p in value.split("/"):
            v.parts.append(p.strip())
        return v

    @property
    def count(self):
        return len(self.parts)

    @property
    def is_engine_accepted(self):
        """False means the whole trans/coord is thrown away with no error, no log."""
        return layout_for(self.count) is not None

    @property
    def is_time_accepted(self):
        """``time`` is strict: exactly two components, else the record silently
        becomes (0.0, 24.0)."""
        return self.count == 2

    def is_key_count_valid(self, attachment_kind):
        """Whether this ``key``'s component count is valid for the kind.

        A kind with no ``key`` parser constrains nothing, and that is reported as
        valid rather than invalid: a wrong count where the kind *does* constrain
        is silently ignored by the engine.
        """
        want = required_key_count(attachment_kind)
        return want is None or self.count == want

    def try_set_component(self, index, value):
        """Rewrites one component, refusing to change the arity.

        The arity guard is the whole point: editing one float of a 7-float
        ``trans`` must never silently produce a 4-float one.
        """
        if index < 0 or index >= len(self.parts):
            return False
        self.parts[index] = value.strip()
        return True

    def add_component(self, value="0"):
        self.parts.append(value)

    def remove_component(self, index):
        if 0 <= index < len(self.parts):
            del self.parts[index]

    def __str__(self):
        return "/".join(self.parts)


def key_layout(attachment_kind):
    """Component names for a ``key``, read by a per-kind parser.

    ``omni`` -- exactly 4 components; ``light_alterator`` -- exactly 13
    (```` ). The corpus agrees exactly: 4-component
    keys are all under ``omni{}`` (1795) and 13-component ones all under
    ``light_alterator{}`` (210), with no crossover.
    """
    if attachment_kind == "omni":
        return ["SIZE", "COLOUR", "BLEND", "extra"]
    if attachment_kind == "light_alterator":
        return [f"f{i}" for i in range(13)]
    return None


def required_key_count(attachment_kind):
    """The exact component count a kind's parser demands, or None if unconstrained."""
    if attachment_kind == "omni":
        return 4
    if attachment_kind == "light_alterator":
        return 13
    return None


# What an ``@``-event value is asking the engine to do.
EVENT_NONE = "none"
EVENT_CAM = "cam"
EVENT_ALPHA = "alpha"
EVENT_SCALE = "scale"
EVENT_COLOR = "color"
EVENT_SCRIPT = "script"
EVENT_UNKNOWN = "unknown"

_EVENT_ACTIONS = {
    "cam": EVENT_CAM,
    "alpha": EVENT_ALPHA,
    "scale": EVENT_SCALE,
    "color": EVENT_COLOR,
    "script": EVENT_SCRIPT,
    "": EVENT_NONE,
}


class EventValue:
    """A parsed ``@``-event value: ``CLASS/arg[/arg...]``.

    The classes and their arity come from ```` ,
    where each was traced to the engine's constructors. Nothing here is inferred
    from the corpus.
    """

    def __init__(self):
        self.action = EVENT_NONE
        self.klass = ""
        self.args = []
        self.raw = ""

    @staticmethod
    def parse(value):
        ev = EventValue()
        ev.raw = value if value is not None else ""
        v = ev.raw.strip()
        if len(v) == 0:
            ev.action = EVENT_NONE
            return ev

        parts = v.split("/")
        ev.klass = parts[0].strip()
        for i in range(1, len(parts)):
            ev.args.append(parts[i].strip())

        ev.action = _EVENT_ACTIONS.get(ev.klass, EVENT_UNKNOWN)
        return ev

    def arg(self, index):
        """Argument as a float, or None when absent / not numeric."""
        if index < 0 or index >= len(self.args):
            return None
        s = self.args[index]
        if len(s) == 0:
            return None
        return try_parse_double(s)

    def __str__(self):
        return self.raw


class AlphaRamp:
    """An ``alpha`` ramp, described exactly as the engine computes it.

    From the engine's alpha-event handler (```` )::

        value = TARGET + (START - TARGET) * k      with k = t/duration running 1 -> 0

    so ``k=1`` is START and ``k=0`` is TARGET; ``[0x18] = A``. Therefore
    ``alpha/1/B`` fades **in** (to opaque) and ``alpha/0/B`` fades **out**.

    The START value is the model's alpha at the moment the event fires, which does
    not exist at edit time, so it is a parameter here and is used for drawing only.
    """

    #: Rate fallback when the animation desc supplies none: 1e-6, i.e. "essentially
    #: immediately" (
    RATE_FALLBACK = 1e-6

    def __init__(self, start, target, rate):
        self.start = start
        self.target = target
        self.rate = rate

    @property
    def duration_seconds(self):
        if self.rate <= 0:
            return None
        return self.rate / self.RATE_FALLBACK

    @property
    def fades_in(self):
        """True when the target is opaque -- the spec's "fade IN"."""
        return self.target >= 1.0

    def value_at(self, k):
        """The engine's formula, so preview and tests share one implementation."""
        return self.target + (self.start - self.target) * k

    @staticmethod
    def try_parse(value, assumed_start):
        """Parses ``alpha/A/B``; None when either component is missing/unusable."""
        ev = EventValue.parse(value)
        if ev.action != EVENT_ALPHA:
            return None
        target = ev.arg(0)
        rate = ev.arg(1)
        if target is None or rate is None:
            return None
        return AlphaRamp(assumed_start, target, rate)
