"""Pure material render-state tables for BMA Viewer 2 M3b2a.

The numeric D3D9 values live in :mod:`d3d9_scene`; this module only turns file
fields into immutable descriptions.  It performs no device calls and never
infers a state from the shader family.
"""
from __future__ import annotations

from dataclasses import dataclass
import operator

from d3d9_scene import (
    D3DBLEND_INVSRCALPHA,
    D3DBLEND_ONE,
    D3DBLEND_SRCALPHA,
    D3DBLENDOP_ADD,
    D3DBLENDOP_REVSUBTRACT,
    D3DCMP_LESS,
    D3DCULL_CW,
    D3DCULL_NONE,
    D3DTEXF_ANISOTROPIC,
    D3DTEXF_LINEAR,
    D3DTEXF_NONE,
)


FLAG_TWO_SIDED = 0x01
FLAG_ZWITE_OFF = 0x04
#: The editor never opens the alpha-test gate for BMA materials: the material
#: object's ``+0x150`` starts at ``-1`` (constructor), the apply function
#: branches to ``ALPHAFUNC=ALWAYS`` on ``+0x150 < 0``, and BMA only populates
#: ``+0x14..+0x14B``.  Hence the effective engine state is "ALPHAFUNC always
#: passes", not "alpha test disabled".
ALPHA_TEST_ENGINE_ALWAYS = "engine-always"
ALPHA_TEST_FORCED = "viewer-forced"


@dataclass(frozen=True)
class BlendState:
    """One exact ``+0x18`` blend-mode row."""

    mode: int
    enabled: bool
    op: int | None
    src: int | None
    dst: int | None
    label: str


@dataclass(frozen=True)
class SamplerFilterState:
    """One exact global sampler-filter row."""

    mode: int
    mag: int
    min: int
    mip: int
    max_anisotropy: int | None
    label: str


@dataclass(frozen=True)
class MaterialRenderState:
    """Complete per-material state applied immediately before a group draw."""

    blend: BlendState
    source_blend_mode: int
    cull: int
    zwrite: bool
    zfunc: int
    alpharef: int
    source_alpharef: int
    opacity: int
    alpha_test: str

    @property
    def opacity_factor(self) -> float:
        return self.opacity / 255.0

    @property
    def alpha_test_enabled(self) -> bool:
        return self.alpha_test == ALPHA_TEST_FORCED

    @property
    def cull_label(self) -> str:
        return "none" if self.cull == D3DCULL_NONE else "cw"

    @property
    def zwrite_label(self) -> str:
        return "on" if self.zwrite else "off"

    @property
    def status_text(self) -> str:
        fields = ["blend=%d:%s" % (self.blend.mode, self.blend.label)]
        if self.source_blend_mode != self.blend.mode:
            fields.append("blend-source=%d" % self.source_blend_mode)
        fields.extend((
            "cull=%s" % self.cull_label,
            "zwrite=%s" % self.zwrite_label,
            "zfunc=less",
            "alpharef=%d" % self.alpharef,
            "alpharef-file=%d" % self.source_alpharef,
            "alpha-test=%s" % self.alpha_test,
            "opacity=%d/255" % self.opacity,
        ))
        return ";".join(fields)


_BLEND_TABLE = {
    0: BlendState(0, False, None, None, None, "off"),
    1: BlendState(1, True, D3DBLENDOP_ADD, D3DBLEND_ONE, D3DBLEND_ONE,
                   "add-one-one"),
    2: BlendState(2, True, D3DBLENDOP_ADD, D3DBLEND_SRCALPHA, D3DBLEND_ONE,
                   "add-srcalpha-one"),
    3: BlendState(3, True, D3DBLENDOP_ADD, D3DBLEND_SRCALPHA,
                   D3DBLEND_INVSRCALPHA, "alpha"),
    4: BlendState(4, True, D3DBLENDOP_REVSUBTRACT, D3DBLEND_ONE, D3DBLEND_ONE,
                   "revsubtract-one-one"),
    5: BlendState(5, True, D3DBLENDOP_REVSUBTRACT, D3DBLEND_SRCALPHA,
                   D3DBLEND_ONE, "revsubtract-srcalpha-one"),
    6: BlendState(6, True, D3DBLENDOP_ADD, D3DBLEND_SRCALPHA,
                   D3DBLEND_INVSRCALPHA, "alpha"),
}

_FILTER_TABLE = {
    0: SamplerFilterState(0, D3DTEXF_LINEAR, D3DTEXF_LINEAR, D3DTEXF_NONE,
                           None, "linear-linear-none"),
    1: SamplerFilterState(1, D3DTEXF_LINEAR, D3DTEXF_LINEAR, D3DTEXF_LINEAR,
                           None, "linear-linear-linear"),
    2: SamplerFilterState(2, D3DTEXF_LINEAR, D3DTEXF_ANISOTROPIC,
                           D3DTEXF_LINEAR, 2, "linear-aniso2-linear"),
    3: SamplerFilterState(3, D3DTEXF_LINEAR, D3DTEXF_ANISOTROPIC,
                           D3DTEXF_LINEAR, 4, "linear-aniso4-linear"),
    4: SamplerFilterState(4, D3DTEXF_LINEAR, D3DTEXF_ANISOTROPIC,
                           D3DTEXF_LINEAR, 8, "linear-aniso8-linear"),
    5: SamplerFilterState(5, D3DTEXF_LINEAR, D3DTEXF_ANISOTROPIC,
                           D3DTEXF_LINEAR, 16, "linear-aniso16-linear"),
}


def _integer(value, name: str) -> int:
    try:
        return operator.index(value)
    except TypeError as exc:
        raise ValueError("%s must be an integer" % name) from exc


def blend_state(blend: int) -> BlendState:
    """Return the exact blend row for material mode 0..6."""
    mode = _integer(blend, "blend")
    try:
        return _BLEND_TABLE[mode]
    except KeyError as exc:
        raise ValueError("unsupported blend mode: %d" % mode) from exc


def sampler_filter_state(mode: int) -> SamplerFilterState:
    """Return the exact global filter row for mode 0..5."""
    mode = _integer(mode, "filter mode")
    try:
        return _FILTER_TABLE[mode]
    except KeyError as exc:
        raise ValueError("unsupported sampler filter mode: %d" % mode) from exc


def alpha_test_label(override: bool) -> str:
    """Return the alpha-test provenance label.

    ``override`` is the explicit viewer debug switch that mirrors the game path
    (``ALPHAFUNC=GREATER`` + ``ALPHAREF=alpharef*opacity/255``).  The editor's
    default is ``ALPHAFUNC=ALWAYS`` because ``material+0x150`` stays ``-1``.
    """
    if not isinstance(override, bool):
        raise ValueError("alpha_test_override must be a bool")
    return ALPHA_TEST_FORCED if override else ALPHA_TEST_ENGINE_ALWAYS


def material_render_state(flags: int, blend: int, alpharef: int,
                          opacity: int = 255,
                          alpha_test_override: bool = False) -> MaterialRenderState:
    """Resolve cull/zwrite/blend/alpha/opacity from the 57-byte payload.

    ``flags`` is the unmodified ``+0x20`` DWORD.  Bit0 selects two-sided
    rendering (``CULL_NONE``); clear uses the engine default ``CULL_CW``
    (``the field`` = 2, spec ``bma-material-format.md`` §1.5.1).  Viewer 2
    draws one pass per group, so the pass-0 branches of ``engine-routine`` apply:
    ``ZFUNC=LESS``, depth writes from bit2 except blend 6 (pass 0 keeps them
    on), and blend 0 promoted to mode 3 below opacity 255.  ``alpharef`` is
    scaled by the same opacity, matching ``alpharef * a3 / 255``.

    Alpha testing always passes by default.  The material render-state apply
    only writes the scaled ``ALPHAREF=alpharef*opacity/255`` +
    ``ALPHAFUNC=GREATER`` when ``material+0x150 >= 0`` and the shader object's
    ``+0x34`` byte is non-zero.  The material constructor writes
    ``+0x150 = -1`` and BMA fills only ``+0x14..+0x14B``, so the always-path
    branch runs instead and sets ``ALPHAFUNC=ALWAYS``.  Only the explicit viewer
    override reproduces the game-side GREATER path with the scaled ``alpharef``.
    """
    flags = _integer(flags, "flags")
    alpha = _integer(alpharef, "alpharef")
    opacity = _integer(opacity, "opacity")
    if not 0 <= flags <= 0xFFFFFFFF:
        raise ValueError("flags must be in 0..0xFFFFFFFF: %d" % flags)
    if not 0 <= alpha <= 255:
        raise ValueError("alpharef must be in 0..255: %d" % alpha)
    if not 0 <= opacity <= 255:
        raise ValueError("opacity must be in 0..255: %d" % opacity)
    source_blend = blend_state(blend)
    effective_blend = (blend_state(3)
                       if source_blend.mode == 0 and opacity < 255
                       else source_blend)
    cull = D3DCULL_NONE if flags & FLAG_TWO_SIDED else D3DCULL_CW
    # engine-routine sets bit2-derived ZWRITEENABLE first, then blend 6 overwrites
    # it with 1 on pass 0 (ASM 1347323-1347334).
    zwrite = (True if source_blend.mode == 6
              else not bool(flags & FLAG_ZWITE_OFF))
    return MaterialRenderState(
        blend=effective_blend,
        source_blend_mode=source_blend.mode,
        cull=cull,
        zwrite=zwrite,
        zfunc=D3DCMP_LESS,
        alpharef=((alpha * opacity) // 255 if alpha_test_override else 128),
        source_alpharef=alpha,
        opacity=opacity,
        alpha_test=alpha_test_label(alpha_test_override),
    )
