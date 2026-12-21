#!/usr/bin/env python3
"""Source texture roles → native BMA material family.

Contract: ``the material-family contract``
(selection), (22 families / per-family bindings) and
(culling is ``+0x20`` bit0, never the family).

Why this module exists
======================
The engine has **22** material families, not the two this pipeline used to
emit.  A converter that keeps "spec texture → k_spec, else k_diffuse" silently
drops every source role it does not know about (normal, emissive, env mask,
roughness/metallic).  This module turns the source's actual texture roles into

* one native family,
* the exact ``{template_param: texture}`` map that family declares,
* an explicit **loss report** for every role the chosen family cannot carry.

Two hard engine constraints (not choices of this module)
-------------------------------------------------------
* ``texLumiMap`` (emissive) never coexists with ``texSpecular`` / ``texEnv`` /
  ``texNormal`` / ``texMixed`` in any family.
* ``texNormal`` never coexists with ``texEnv``.

So "PBR four maps" (base + normal + roughness + metallic) cannot be carried by
one material block.  Default policy is ``normal`` (user decision 2026-10-23):
keep D+N via ``k_diffuseomnibump`` and report roughness/metallic/AO as lost.
``--pbr-policy spec`` switches to D+S+V via ``k_specularenvspecmask`` and
reports the normal as lost.

Culling
-------
Never express single/double-sided by picking a family.  ``resolve_two_sided``
resolves the source semantics (glTF ``doubleSided`` / FBX ``Properties70``) and
the writer flips ``payload[13:17]`` bit0 (``bma_writer.set_two_sided``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

# ── Roles ──────────────────────────────────────────────────────────────

ROLE_ALBEDO = "albedo"
ROLE_NORMAL = "normal"
ROLE_SPECULAR = "specular"
ROLE_ENV = "env"
ROLE_ENVMASK = "envmask"
ROLE_EMISSIVE = "emissive"
ROLE_ROUGHNESS = "roughness"
ROLE_METALLIC = "metallic"
ROLE_AO = "occlusion"

#: Roles a native material family can carry (bma-material-format).
EXPRESSIBLE_ROLES = (ROLE_ALBEDO, ROLE_NORMAL, ROLE_SPECULAR, ROLE_ENV,
                     ROLE_ENVMASK, ROLE_EMISSIVE)
#: Roles with no slot in any of the 22 families ("M" class).
UNEXPRESSIBLE_ROLES = (ROLE_ROUGHNESS, ROLE_METALLIC, ROLE_AO)

#: Families probed in-game (Frida passive capture). ``k_diffuselumi``:;
#: ``k_diffuseomnibump``: (133 draws, PS = DiffuseOmniBump_ps2).
RUNTIME_VERIFIED_FAMILIES = frozenset({"k_diffuselumi", "k_diffuseomnibump"})

#: Families the ORIGINAL corpus actually ships (2026-10-28 census over 2643
#: parseable models/*.bma|*.bms; block counts are in the §"7.2"). "The engine
#: rendered these assets" is weaker than a probe but far stronger than "declared".
CORPUS_SHIPPED_FAMILIES = frozenset({
    "k_diffuse", "diffuse",
    "k_specularenvspecmask", "k_specularenvspecmask_uvanim",
    "k_specular", "specular",
    "k_specularenv", "specularenv", "diffuseenv",
    "k_specularenvmask",
    "k_diffuselumi", "k_diffusemasklumi",
    "k_diffuseomnibump",
    "k_bumpspecular",
    "k_treeleaf", "k_diffuseclip", "k_texture",
})

#: Evidence levels used by ``auto``: a candidate must be in one of these.
TRUSTED_FAMILIES = RUNTIME_VERIFIED_FAMILIES | CORPUS_SHIPPED_FAMILIES

#: ``auto`` fallbacks for families that carry no evidence.
DOWNGRADE = {
    "k_specularenvmask": "k_specularenvspecmask",
    "k_specular": "k_specularenvspecmask",
    "k_bumpomni": "k_diffuseomnibump",
    "k_bumpspecular": "k_diffuseomnibump",
}

PBR_POLICIES = ("auto", "normal", "spec", "none", "diffuse")
TWO_SIDED_MODES = ("auto", "on", "off")


# ── Filename classification ────────────────────────────────────────────
# Ordered most-specific → least-specific.  A name may hit several roles
# (packed maps such as ``_ORM`` / ``_MetallicRoughness``).
_NAME_ROLE_PATTERNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (ROLE_ENV, ("cubenv_", "cube_", "cubemap")),
    (ROLE_ENVMASK, ("_envmask", "envmask", "_env_mask")),
    (ROLE_EMISSIVE, ("_emissive", "_emis", "_emiss", "emissive", "_glow",
                     "_illum", "_lumi", "_lightmap")),
    (ROLE_NORMAL, ("_normal", "_norm", "_nrm", "normalmap", "normal",
                   "_bump", "bump")),
    (ROLE_ROUGHNESS, ("_roughness", "_rough", "roughness", "rough")),
    (ROLE_METALLIC, ("_metallic", "_metalness", "metalness", "metallic")),
    (ROLE_AO, ("_occlusion", "_occ", "occlusion", "_ao")),
    (ROLE_SPECULAR, ("_specular", "_spec", "_mask_spec", "specular")),
    (ROLE_ALBEDO, ("_diffuse", "_diff", "diffuse", "basecolor", "base_color",
                   "_albedo", "albedo")),
)

#: Packed channel maps → the roles they carry (glTF ORM: R=AO, G=rough, B=metal).
_PACKED_ROLE_PATTERNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("orm", (ROLE_AO, ROLE_ROUGHNESS, ROLE_METALLIC)),
    ("rma", (ROLE_ROUGHNESS, ROLE_METALLIC, ROLE_AO)),
    ("mra", (ROLE_METALLIC, ROLE_ROUGHNESS, ROLE_AO)),
    ("metallicroughness", (ROLE_ROUGHNESS, ROLE_METALLIC)),
    ("metalrough", (ROLE_ROUGHNESS, ROLE_METALLIC)),
)

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tga", ".dds", ".bmp", ".webp")


def _stem(name: str) -> str:
    base, ext = os.path.splitext(os.path.basename(name or ""))
    return base if (ext.lower() in _IMAGE_EXTS or not ext) else base


def _has_token(lower: str, token: str) -> bool:
    """Substring match for long tokens, token-boundary match for tiny ones.

    ``orm`` (the glTF ORM packing suffix) must not match inside ``n-orm-al``;
    ``metallicroughness`` is long enough to be a plain substring.
    """
    if len(token) > 5:
        return token in lower
    start = 0
    while True:
        idx = lower.find(token, start)
        if idx < 0:
            return False
        before = lower[idx - 1] if idx else ""
        after = lower[idx + len(token)] if idx + len(token) < len(lower) else ""
        if (not before or not before.isalnum()) and (not after or not after.isalnum()):
            return True
        start = idx + 1


def classify_filename(name: str) -> Tuple[str, ...]:
    """Classify a texture filename/basename → tuple of roles (may be empty).

    Keyword rules only — they are a *fallback*; source-format bindings
    (glTF ``material.*Texture``, FBX ``Connections`` property names) are
    authoritative and must be preferred by the caller.
    """
    lower = _stem(name).lower()
    if not lower:
        return ()
    roles: List[str] = []
    for token, packed_roles in _PACKED_ROLE_PATTERNS:
        if _has_token(lower, token):
            roles.extend(r for r in packed_roles if r not in roles)
    for role, tokens in _NAME_ROLE_PATTERNS:
        if any(t in lower for t in tokens):
            if role not in roles:
                roles.append(role)
    return tuple(roles)


#: glTF material texture slots → role.
GLTF_SLOT_ROLES = {
    "baseColorTexture": ROLE_ALBEDO,
    "metallicRoughnessTexture": None,   # packed: handled explicitly
    "normalTexture": ROLE_NORMAL,
    "occlusionTexture": ROLE_AO,
    "emissiveTexture": ROLE_EMISSIVE,
}

#: FBX OP connection property names → role.
FBX_PROPERTY_ROLES = {
    "diffusecolor": ROLE_ALBEDO,
    "diffusefactor": ROLE_ALBEDO,
    "normalmap": ROLE_NORMAL,
    "bump": ROLE_NORMAL,
    "bumpmap": ROLE_NORMAL,
    "specularfactor": ROLE_SPECULAR,
    "specularcolor": ROLE_SPECULAR,
    "reflectionfactor": ROLE_SPECULAR,
    "reflectioncolor": ROLE_SPECULAR,
    "emissivecolor": ROLE_EMISSIVE,
    "emissivefactor": ROLE_EMISSIVE,
    "roughness": ROLE_ROUGHNESS,
    "metallic": ROLE_METALLIC,
    "metalness": ROLE_METALLIC,
    "occlusion": ROLE_AO,
    "ambientocclusion": ROLE_AO,
}


def classify_fbx_property(prop: str) -> Optional[str]:
    """Map an FBX OP property name (``NormalMap`` …) to a role, if known."""
    return FBX_PROPERTY_ROLES.get((prop or "").strip().lower())


# ── Plan ───────────────────────────────────────────────────────────────

@dataclass
class MaterialPlan:
    """One resolved material: family + texture map + explicit losses."""

    family: str
    tex: Dict[str, str] = field(default_factory=dict)
    values: Dict[str, Any] = field(default_factory=dict)
    kept: List[str] = field(default_factory=list)
    lost: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    two_sided: bool = False
    source_roles: Tuple[str, ...] = ()
    #: Original 57-byte type-0 payload (hex) on an exact round-trip; when set the
    #: writer uses it verbatim so cull/blend/alpharef bits stay byte-identical.
    shader_params_hex: str = ""

    @property
    def runtime_verified(self) -> bool:
        return self.family in RUNTIME_VERIFIED_FAMILIES

    @property
    def corpus_shipped(self) -> bool:
        return self.family in CORPUS_SHIPPED_FAMILIES

    @property
    def evidence(self) -> str:
        """``runtime`` > ``corpus`` > ``unverified``."""
        if self.runtime_verified:
            return "runtime"
        if self.corpus_shipped:
            return "corpus"
        return "unverified"

    @property
    def needs_tangents(self) -> bool:
        """True when the family samples a normal map (requires VFMT7 s/t)."""
        return self.family in ("k_diffuseomnibump", "k_bumpomni", "k_bumpspecular")

    def summary(self) -> str:
        keep = ",".join(self.kept) or "-"
        loss = ",".join(self.lost) or "-"
        rt = "verified" if self.runtime_verified else "not_verified"
        return (f"family={self.family} keep={keep} loss={loss} "
                f"two_sided={int(self.two_sided)} runtime={rt} "
                f"shipped={int(self.corpus_shipped)} evidence={self.evidence}")

    def report(self) -> str:
        lines = [f"[material] {self.summary()}"]
        for param, name in sorted(self.tex.items()):
            if name:
                lines.append(f"[material]   {param} = {name}")
        for note in self.notes:
            lines.append(f"[material]   note: {note}")
        return "\n".join(lines)


def resolve_family(*, has_normal: bool, has_spec: bool, has_env: bool,
                   has_emissive: bool, has_envmask: bool = False,
                   pbr_policy: str = "auto") -> str:
    """Pick the native family for a role set.

    ``has_spec`` means "a usable ``texSpecular`` will exist" — either the source
    provided one or the caller already synthesized a mask.  ``pbr_policy``
    decides *whether* to synthesize; it is not re-evaluated here.
    """
    if pbr_policy not in PBR_POLICIES:
        raise ValueError(f"pbr_policy must be one of {PBR_POLICIES}, got {pbr_policy!r}")
    if pbr_policy == "diffuse":
        # Forced minimal material (replacement for the retired --diffuse-material).
        return "k_diffuse"
    if has_normal and pbr_policy in ("normal", "auto"):
        return "k_diffuseomnibump"
    if has_emissive:
        return "k_diffuselumi"
    if has_envmask and has_spec and has_env:
        # Combination #? (D+S+V+mask): the only family that declares the
        # 4th texture slot texEnvmask.
        return "k_specularenvmask"
    if has_spec and has_env:
        return "k_specularenvspecmask"
    if has_spec:
        return "k_specular"
    return "k_diffuse"


def resolve_plan(
    roles: Dict[str, str],
    *,
    pbr_policy: str = "auto",
    tex_env: str = "",
    default_env: str = "",
    tex_spec_mask: str = "",
    two_sided: bool = False,
    colors: Optional[Dict[str, Any]] = None,
    extra_notes: Optional[Iterable[str]] = None,
) -> MaterialPlan:
    """Build the material plan for one source material.

    ``roles`` maps role → *output* texture name (``<stem>_norm.dds`` …).  A
    missing key means the source does not provide that role.  ``tex_spec_mask``
    is the synthesized spec mask (roughness/metallic derived); it is ignored
    when ``pbr_policy`` is ``none`` or ``diffuse``.  ``default_env`` is the
    project's neutral cubemap: specular families bind it even when the source
    has no env role (historical behaviour — k_specularenvspecmask +
    cubenv_glass.dds).

    ``pbr_policy`` values: ``auto`` (default) / ``normal`` /
    ``spec`` / ``none`` / ``diffuse``.
    """
    has_normal = ROLE_NORMAL in roles
    explicit_spec = bool(roles.get(ROLE_SPECULAR))
    synth_spec = bool(tex_spec_mask) and pbr_policy not in ("none", "diffuse")
    has_spec = explicit_spec or synth_spec
    has_env_source = ROLE_ENV in roles
    env_name = roles.get(ROLE_ENV) or default_env or tex_env
    # An env slot exists when the source declares one or the caller offers the
    # neutral cubemap; otherwise D+S must fall back to k_specular (D+S).
    has_env = bool(env_name) and (has_env_source or bool(default_env))
    has_emissive = ROLE_EMISSIVE in roles
    has_pbr = ROLE_ROUGHNESS in roles or ROLE_METALLIC in roles
    has_envmask = ROLE_ENVMASK in roles

    candidate = resolve_family(has_normal=has_normal, has_spec=has_spec,
                               has_env=has_env, has_emissive=has_emissive,
                               has_envmask=has_envmask, pbr_policy=pbr_policy)
    # ``auto`` applies the evidence gate on top of the role-driven pick; the
    # selection itself stays pure so a caller can ask for the same pick twice.
    family = candidate
    downgraded_from = ""
    if pbr_policy == "auto" and candidate not in TRUSTED_FAMILIES:
        family = DOWNGRADE.get(candidate, "k_diffuse")
        downgraded_from = candidate

    spec_name = roles.get(ROLE_SPECULAR) or (tex_spec_mask if synth_spec else "")
    tex: Dict[str, str] = {"texDiffuse": roles.get(ROLE_ALBEDO, "")}
    if family == "k_diffuseomnibump":
        tex["texNormal"] = roles.get(ROLE_NORMAL, "")
    elif family == "k_diffuselumi":
        tex["texLumiMap"] = roles.get(ROLE_EMISSIVE, "")
    elif family in ("k_specular", "k_specularenvspecmask", "k_specularenv"):
        if has_spec:
            tex["texSpecular"] = spec_name
        if family in ("k_specularenvspecmask", "k_specularenv") and has_env:
            tex["texEnv"] = env_name
    elif family == "k_specularenvmask":
        tex["texSpecular"] = spec_name
        tex["texEnv"] = env_name
        tex["texEnvmask"] = roles.get(ROLE_ENVMASK, "")

    kept: List[str] = [ROLE_ALBEDO]
    lost: List[str] = []
    if has_normal:
        (kept if family in ("k_diffuseomnibump", "k_bumpomni",
                            "k_bumpspecular") else lost).append(ROLE_NORMAL)
    if has_emissive:
        (kept if family == "k_diffuselumi" else lost).append(ROLE_EMISSIVE)
    if has_spec:
        (kept if family in ("k_specular", "k_specularenvspecmask",
                            "k_specularenv", "k_specularenvmask") else lost
         ).append(ROLE_SPECULAR)
    if has_env_source:
        (kept if family in ("k_specularenv", "k_specularenvspecmask",
                            "k_specularenvmask") else lost).append(ROLE_ENV)
    if has_envmask:
        (kept if family == "k_specularenvmask" else lost).append(ROLE_ENVMASK)
    # "M" class has no slot in any family — always reported.
    for role in (ROLE_ROUGHNESS, ROLE_METALLIC, ROLE_AO):
        if role in roles:
            lost.append(role)

    notes: List[str] = []
    if downgraded_from:
        notes.append(f"family {downgraded_from} has no runtime/corpus evidence; "
                     f"--pbr-policy auto fell back to {family}")
    if pbr_policy == "diffuse":
        notes.append("--pbr-policy diffuse: only k_diffuse is written; every "
                     "other source role is reported as lost")
    if has_normal and family != "k_diffuseomnibump" and pbr_policy != "normal":
        notes.append(f"normal dropped by --pbr-policy {pbr_policy}")
    if has_pbr and family == "k_diffuseomnibump":
        notes.append("roughness/metallic/AO have no slot in any of the 22 "
                     "families (M class); use --pbr-policy spec to keep a "
                     "synthesized spec mask instead of the normal")
    if has_normal and pbr_policy in ("normal", "auto") and has_pbr:
        notes.append("PBR four-map set: D+N kept, M dropped (engine has no "
                     "single family with normal + spec map)")
    if family == "k_diffuseomnibump":
        notes.append("requires vfmt 7 (UV tangents); normal path is game-verified "
                     "(Frida probe,)")
    if family == "k_specular" and not has_env:
        notes.append("no env cube: k_specular (D+S) instead of D+S+V")
    if extra_notes:
        notes.extend(extra_notes)

    return MaterialPlan(
        family=family, tex=tex, values=dict(colors or {}),
        kept=kept, lost=lost, notes=notes, two_sided=bool(two_sided),
        source_roles=tuple(sorted(roles)),
    )


def plan_from_shader(family: str, tex: Dict[str, str], *,
                     two_sided: bool = False,
                     values: Optional[Dict[str, Any]] = None,
                     shader_params_hex: str = "") -> MaterialPlan:
    """Exact round-trip plan: the source glTF already states the family.

    ``bma_to_glb`` writes ``extras.gameMaterial.shaderType`` + ``paramImages``,
    so read-back must NOT re-derive the family from roles (that would turn e.g.
    ``k_bumpspecular`` into ``k_diffuseomnibump`` and lose the packed-map
    semantics).  ``kept``/``lost`` are not re-derived either — the original
    block already encoded the trade-offs.
    """
    return MaterialPlan(
        family=family,
        tex={k: v for k, v in tex.items() if v},
        values=dict(values or {}),
        kept=[], lost=[], notes=["exact round-trip (shaderType from extras)"],
        two_sided=bool(two_sided),
        shader_params_hex=shader_params_hex or "",
    )


def resolve_two_sided(mode: str, source_value: Optional[bool]) -> bool:
    """Resolve ``--two-sided {auto,on,off}`` against the source's own flag.

    ``auto`` follows the source; when the source says nothing the material is
    **single-sided** (engine default,).
    """
    if mode not in TWO_SIDED_MODES:
        raise ValueError(f"two_sided must be one of {TWO_SIDED_MODES}, got {mode!r}")
    if mode == "on":
        return True
    if mode == "off":
        return False
    return bool(source_value)


def normalize_role_names(roles: Iterable[str]) -> Tuple[str, ...]:
    """Return a stable, de-duplicated role tuple (for logging/tests)."""
    seen: List[str] = []
    for r in roles:
        if r and r not in seen:
            seen.append(r)
    return tuple(seen)
