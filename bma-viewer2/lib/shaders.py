"""M3b2c HLSL sources and editor-compatible VS constant packing.

The matrices are row-vector matrices in Python.  ``D3D9Scene`` uploads their
transpose, so HLSL uses ``mul(position, matrix)``.  Bone matrices are packed as
the first three columns of a row-major affine matrix (translation in row 3),
exactly matching the editor's ``c48 + 3*slot`` layout.

All eight editor dynamic-light slots use the recovered two-register layout and
``saturate(1 - distance^2 * coefficient)`` attenuation.  They are empty by
default: the unit-browsing tool lights its preview with one default directional
light whose direction ``(1,-1,1)`` and ambient ``(0.4,0.35,0.3)`` are exact
(``backend/editor-model-display.md`` section 4.6.2).  The diffuse body and the
specular lobe follow the shipped K_Diffuse / K_Specular bytecode (c9.w = 0.5,
lobe factor 1.5).  Fog is off on the default unit-preview path; ``--fog`` adds
an explicitly labelled height-fog debug path through c12..c14.  No external
lightmap is synthesized.  Pixel shaders are
generated per material family and retain their native sampler numbers, UV roles,
normal mapping and static alpha.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import Mapping, Sequence

VS_PROFILE = "vs_2_0"
PS_PROFILE = "ps_2_0"
VS_ENTRY = "viewer2_vs"
PS_ENTRY = "viewer2_ps"

C10_W_BITS = 0x437F0042
C10_W = struct.unpack("<f", struct.pack("<I", C10_W_BITS))[0]

PALETTE_BASE_REGISTER = 48
PALETTE_SLOTS = 16
PALETTE_REGISTERS_PER_SLOT = 3
PALETTE_REGISTER_COUNT = PALETTE_SLOTS * PALETTE_REGISTERS_PER_SLOT
IDENTITY_MATRIX = (
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
)

STATUS_LIGHT = "editor-logicunits-default"
STATUS_SAMPLER = "per-family-native"
LIGHT_SLOT_COUNT = 8
LIGHT_REGISTER_START = 30
LIGHT_ATTENUATION_REGISTER = 46
FOG_REGISTER_START = 12
FOG_REGISTER_COUNT = 3
NORMAL_DEBUG_REGISTER = 96
UV_TRANSFORM_REGISTER = 23
UV_TRANSFORM_REGISTER_COUNT = 7
UV_RESERVED_REGISTER = 29
# Engine register assignment read from shipped vs_1_1 + ps_2_0 pairs:
#   oT3 = dp3 v2,c25 / dp3 v2,c24  -> PS t3 = diffuse stage (s3)
#   oT1 = dp3 v2,c26 / dp3 v2,c24  -> PS t1 = specular stage (s1)
#   oT2 = dp3 v2,c26 / dp3 v2,c23  -> PS t2 = lumi stage (s2)
# (g_fxBumpSpecular_vs_default_p0_c0_0_0_0_0.vso + BumpSpecular_ps_2_0_00AE6BB8.txt;
#  g_fxK_DiffuseLumi_vs_default_p0_c0_0_0_0_0.vso + DiffuseLumi_ps_2_0_c3.txt).
# So tgDiffuse = c25/c24 and the secondary stage = c26/c23.
# c27/c28 are the viewer's tertiary extension; the engine uses those slots for
# other constants, so this block is engine-compatible only for c23..c26.
UV_IDENTITY_UPLOAD = (
    0.0, 1.0, 0.0, 0.0,  # c23 secondary B (c, d)
    0.0, 1.0, 0.0, 0.0,  # c24 base B (c, d)
    1.0, 0.0, 0.0, 0.0,  # c25 base A (a, b, tx, ty)
    1.0, 0.0, 0.0, 0.0,  # c26 secondary A (a, b, tx, ty)
    0.0, 1.0, 0.0, 0.0,  # c27 tertiary B (c, d)
    1.0, 0.0, 0.0, 0.0,  # c28 tertiary A (a, b, tx, ty)
    0.0, 0.0, 0.0, 0.0,  # c29 reserved/zero
)


@dataclass(frozen=True)
class DynamicLight:
    """One controlled point-light slot in viewer world coordinates."""

    position: tuple[float, float, float] = (0.0, 0.0, 0.0)
    color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    intensity: float = 0.0
    inner: float = 0.0
    outer: float = 0.0


@dataclass(frozen=True)
class FogSettings:
    """Viewer-chosen values for the labelled c12..c14 height-fog path.

    ``start``/``end`` are uploaded in the recovered c12 slots but the selected
    debug model is height fog, so they do not drive the factor.  ``density`` and
    ``height`` are world-space viewer values, not recovered editor defaults.
    """

    start: float = 0.0
    end: float = 1000.0
    density: float = 0.02
    height: float = 0.0
    color: tuple[float, float, float] = (0.55, 0.65, 0.85)


def _finite_vec3(value, label: str) -> tuple[float, float, float]:
    try:
        result = tuple(float(component) for component in value)
    except (TypeError, ValueError) as exc:
        raise ValueError("%s must contain three numbers" % label) from exc
    if len(result) != 3 or not all(math.isfinite(component) for component in result):
        raise ValueError("%s must contain three finite numbers" % label)
    return result


def _coerce_dynamic_light(value) -> DynamicLight | None:
    """Return a valid light or the editor's neutral empty-slot representation.

    Missing/unknown light records are deliberately non-fatal: BMA has no
    external scene-light table, so an unavailable record is an empty slot, not
    a guessed light at the origin.
    """
    if value is None:
        return None
    if isinstance(value, DynamicLight):
        light = value
    elif isinstance(value, Mapping):
        recognized = {"position", "color", "intensity", "inner", "outer",
                      "inner_radius", "outer_radius"}
        if not recognized.intersection(value.keys()):
            return None
        try:
            light = DynamicLight(
                position=tuple(value.get("position", (0.0, 0.0, 0.0))),
                color=tuple(value.get("color", (0.0, 0.0, 0.0))),
                intensity=value.get("intensity", 0.0),
                inner=value.get("inner", value.get("inner_radius", 0.0)),
                outer=value.get("outer", value.get("outer_radius", 0.0)),
            )
        except (TypeError, ValueError):
            return None
    else:
        return None
    try:
        position = _finite_vec3(light.position, "light position")
        color = _finite_vec3(light.color, "light color")
        intensity = float(light.intensity)
        inner = float(light.inner)
        outer = float(light.outer)
    except (TypeError, ValueError):
        return None
    if (not all(math.isfinite(v) for v in (intensity, inner, outer))
            or intensity < 0.0 or inner < 0.0 or outer <= inner
            or any(component < 0.0 or component > 1.0 for component in color)):
        return None
    return DynamicLight(position, color, intensity, inner, outer)


def pack_dynamic_lights(lights: Sequence | None = None) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Pack eight editor slots as ``(c30..c45, c46..c47)``.

    Slot ``i`` is ``(position.xyz, BT.601 luma)`` followed by
    ``(intensity*R, intensity*G, intensity*B, 0)``.  Its coefficient is
    ``1/(outer-inner)^2``.  Missing, malformed or unknown records become a
    neutral slot: zero position/color and coefficient 1.0.
    """
    source = lights if isinstance(lights, Sequence) and not isinstance(lights, (str, bytes)) else ()
    values: list[float] = []
    attenuation: list[float] = []
    for slot in range(LIGHT_SLOT_COUNT):
        light = _coerce_dynamic_light(source[slot] if slot < len(source) else None)
        if light is None:
            values.extend((0.0,) * 8)
            attenuation.append(1.0)
            continue
        position = _finite_vec3(light.position, "light position")
        color = _finite_vec3(light.color, "light color")
        intensity = float(light.intensity)
        delta = float(light.outer) - float(light.inner)
        try:
            coefficient = 1.0 / (delta * delta)
            scaled_color = tuple(intensity * component for component in color)
        except (OverflowError, ZeroDivisionError):
            values.extend((0.0,) * 8)
            attenuation.append(1.0)
            continue
        if not math.isfinite(coefficient) or not all(math.isfinite(v) for v in scaled_color):
            values.extend((0.0,) * 8)
            attenuation.append(1.0)
            continue
        luma = float(sum(color[index] * (0.30, 0.59, 0.11)[index]
                         for index in range(3)))
        values.extend((*position, luma, *scaled_color, 0.0))
        attenuation.append(coefficient)
    return tuple(values), tuple(attenuation)


def pack_fog_upload(settings: FogSettings | None = None, *, enabled: bool = False) -> tuple[float, ...]:
    """Pack c12=(start,end,density,height), c13 and c14=(color,enabled)."""
    if settings is None:
        settings = FogSettings()
    if not isinstance(settings, FogSettings):
        raise ValueError("fog settings must be FogSettings")
    try:
        start, end, density, height = (float(settings.start), float(settings.end),
                                       float(settings.density), float(settings.height))
        color = _finite_vec3(settings.color, "fog color")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid fog settings: %s" % exc) from exc
    if (not all(math.isfinite(v) for v in (start, end, density, height))
            or density <= 0.0 or end < start
            or any(component < 0.0 or component > 1.0 for component in color)):
        raise ValueError("fog settings require finite start<=end, density>0 and RGB in [0,1]")
    derived = -1.0 / (density * density)
    if not math.isfinite(derived):
        raise ValueError("fog density produces a non-finite c13.x")
    return (start, end, density, height,
            derived, 0.0, 1.0, 0.0,
            *color, 1.0 if enabled else 0.0)


def pack_uv_transform_upload(base, secondary, tertiary=None,
                             *, elapsed: float = 0.0) -> tuple[float, ...]:
    """Pack base/specular/tertiary TexGen2 matrices into c23..c29.

    ``tertiary`` is the independent normal/lumi role.  It must never inherit
    the base transform.  c29 is reserved and always uploaded as zero.

    Each role uploads the engine's two vectors (the game executable C 2621661-2670):
    ``A = (a, b, tx, ty)`` and ``B = (c, 0, d, 0)`` with
    ``u' = u*a + v*b + tx``, ``v' = u*c + v*d + ty``.  Register order matches
    the shipped vs_1_1 + ps_2_0 pairs (tgDiffuse A=c25/B=c24, secondary
    A=c26/B=c23); Viewer 2's VS reads ``B.x``/``B.y``, so ``d`` is packed in
    ``B.y`` (the engine packs it in ``B.z``); the visual result is identical.
    """
    def values(transform):
        if transform is None:
            return (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        result = tuple(float(value) for value in transform.matrix_at(elapsed))
        if not all(math.isfinite(value) for value in result):
            raise ValueError("UV transform upload contains NaN/Inf")
        return result

    ba, bb, btx, bc, bd, bty = values(base)
    sa, sb, stx, sc, sd, sty = values(secondary)
    ta, tb, ttx, tc, td, tty = values(tertiary)
    return (
        sc, sd, 0.0, 0.0,
        bc, bd, 0.0, 0.0,
        ba, bb, btx, bty,
        sa, sb, stx, sty,
        tc, td, 0.0, 0.0,
        ta, tb, ttx, tty,
        0.0, 0.0, 0.0, 0.0,
    )


VERTEX_SHADER_SOURCE = r"""
// Viewer 2 M3b2c: decoded native vertices + four-lane GPU skinning.
// Constant registers follow backend/editor-model-display.md section 10.
float4x4 ViewProj       : register(c0);
float4   View2[4]       : register(c4);   // editor normal path: zero matrix
float4   Globals         : register(c8);   // (0, 1, 1/mainscale, 2)
float4   Ambient         : register(c9);   // editor default ambient (0.4,0.35,0.3)
float4   Diffuse         : register(c10);  // material RGB, exact 0x437F0042
float4   Eye             : register(c11);
float4   FogParams       : register(c12);  // (start, end, density, height)
float4   FogDerived      : register(c13);  // (-1/density^2, 0, 1, 0)
float4   FogMisc         : register(c14);  // (fog.r, fog.g, fog.b, enabled)
float4x4 World           : register(c15);
float4x4 WorldNormal     : register(c19);
// Engine TexGen2 register assignment (vs_1_1 + ps_2_0 pairs):
// tgDiffuse = c25/c24, secondary stage = c26/c23 (specular or lumi).
// A = (a, b, tx, ty), B = (c, d, 0, 0) — the engine packs d in B.z, but our
// VS reads B.xy directly, so d lives in .y here.  Same visual result.
// Tertiary (viewer extension) c28/c27; c29 reserved/zero.
float4   UvSecondaryB      : register(c23);  // (c, d, 0, 0)
float4   UvBaseB           : register(c24);  // (c, d, 0, 0)
float4   UvBaseA           : register(c25);  // (a, b, tx, ty)
float4   UvSecondaryA      : register(c26);  // (a, b, tx, ty)
float4   UvTertiaryB       : register(c27);  // (c, d, 0, 0)
float4   UvTertiaryA       : register(c28);  // (a, b, tx, ty)
float4   UvReserved        : register(c29);  // always zero
float4   Lights[16]      : register(c30);  // 8 x 2 registers
float4   Attenuation[2]  : register(c46);  // 8 x 1/(outer-inner)^2
float4   Palette[48]     : register(c48);  // 16 x 3 registers
float4   ViewerDebug     : register(c96);  // viewer-only: z=lumi VS mode, w=normal aggregate mode
float3   DirLight        : register(c97);  // viewer-only: dir *toward* the light

// Every slot uses the editor's exact pair:
// Lights[2i] = (position.xyz, BT.601 luma), Lights[2i+1] = (I*R,I*G,I*B,0).
// Attenuation[i/4][i%4] = 1/(outer-inner)^2; empty slots use coefficient 1.

struct VSInput
{
    float4 position : POSITION0;
    float3 normal   : NORMAL0;
    float2 uv       : TEXCOORD0;
    float4 bones    : TEXCOORD2;
    float4 weights  : TEXCOORD1;
    float4 normal1  : NORMAL1;  // stream1 offset0: file s = dP/dv
    float4 normal2  : NORMAL2;  // stream1 offset4: file t = dP/du
};

struct VSOutput
{
    float4 position    : POSITION0;
    float2 uv_base     : TEXCOORD0;
    float4 light       : TEXCOORD1;
    // xyz retain their original meanings.  The three otherwise-unused w
    // components carry binormal.xyz, preserving per-component interpolation
    // without a dedicated interpolator; TEXCOORD6 is free for tertiary UV.
    float4 normal_world : TEXCOORD2;
    float4 view_dir     : TEXCOORD3;
    float4 position_world: TEXCOORD4;
    float3 tangent_world: TEXCOORD5;
    // UV pairs retain their original xy roles.  Spare components carry the
    // constant fog RGB so every PS variant can apply the same debug path
    // without spending extra PS constant registers.
    float4 uv_tertiary : TEXCOORD6;   // xy=tertiary UV, z=fog.b
    float4 uv_secondary: TEXCOORD7;   // xy=secondary UV, zw=fog.rg
};

float3 decode_packed_normal(float4 value)
{
    // D3DCOLOR has already normalised each byte to [0,1].
    return value.xyz * 2.0 - 1.0;
}

void skin_lane(float4 p, float4 n, float4 b, float4 t,
               float bone_component, float weight_component,
               inout float3 skinned_p, inout float3 skinned_n,
               inout float3 skinned_b, inout float3 skinned_t)
{
    // D3DCOLOR normalizes each byte by 255.  Reconstruct the exact weight byte,
    // then divide by 255 as the engine does.  Zero-weight lanes never address
    // the palette, even when their padding byte is 84/255.
    float raw_weight = floor(weight_component * 255.0 + 0.5);
    float w = raw_weight / 255.0;
    int slot = (int)(bone_component * Diffuse.w);  // c10.w cancels /255
    if (w > 0.0 && slot >= 0 && slot < 16)
    {
        int base = slot * 3;
        float4 m0 = Palette[base + 0];
        float4 m1 = Palette[base + 1];
        float4 m2 = Palette[base + 2];
        // Tangent/binormal use the same weighted palette transform as NORMAL0.
        skinned_p += w * float3(dot(p, m0), dot(p, m1), dot(p, m2));
        skinned_n += w * float3(dot(n, m0), dot(n, m1), dot(n, m2));
        skinned_b += w * float3(dot(b, m0), dot(b, m1), dot(b, m2));
        skinned_t += w * float3(dot(t, m0), dot(t, m1), dot(t, m2));
    }
}

void orthonormalize_frame(inout float3 n, inout float3 t, inout float3 b)
{
    float nlen = length(n);
    n = (nlen > 1e-8) ? n / nlen : float3(0.0, 1.0, 0.0);

    float3 t_projected = t - n * dot(n, t);
    float tlen = length(t_projected);
    if (tlen > 1e-8)
    {
        t = t_projected / tlen;
    }
    else
    {
        // Deterministic degenerate-frame fallback; valid VFMT7 data does not
        // normally take this branch, but zero-area UV vertices must stay finite.
        float3 axis = (abs(n.y) < 0.9) ? float3(0.0, 1.0, 0.0)
                                      : float3(1.0, 0.0, 0.0);
        t = normalize(axis - n * dot(n, axis));
    }

    float3 b_projected = b - n * dot(n, b) - t * dot(t, b);
    float blen = length(b_projected);
    b = (blen > 1e-8) ? b_projected / blen : cross(n, t);
}

float3 evaluate_dynamic_light(float3 world_pos, float3 normal_world,
                              float4 position_luma, float4 intensity_color,
                              float coefficient,
                              out float3 aggregate_color,
                              out float3 aggregate_direction)
{
    float3 to_light = position_luma.xyz - world_pos;
    float distance_squared = dot(to_light, to_light);
    float attenuation = saturate(1.0 - distance_squared * coefficient);
    float inverse_distance = rsqrt(max(distance_squared, 1e-10));
    float ndl = max(dot(normal_world, to_light * inverse_distance), 0.0);
    aggregate_color = intensity_color.rgb * attenuation;
    aggregate_direction = intensity_color.rgb * (to_light * inverse_distance) * attenuation;
    return intensity_color.rgb * ndl * attenuation;
}

VSOutput viewer2_vs(VSInput input)
{
    VSOutput output;
    float4 p = float4(input.position.xyz, 1.0);
    float4 n = float4(input.normal, 0.0);
    float3 s = decode_packed_normal(input.normal1);
    float3 t = decode_packed_normal(input.normal2);
    // bma-format.md measured KB's file convention: s=dP/dv, t=dP/du, and
    // normal-map Y follows -s because D3D texture V points downward.
    float4 b = float4(-s, 0.0);
    float4 tangent = float4(t, 0.0);
    float3 skinned_p = 0.0;
    float3 skinned_n = 0.0;
    float3 skinned_b = 0.0;
    float3 skinned_t = 0.0;

    // File lane order [0,1,2,3] appears in D3DCOLOR as .z/.y/.x/.w because
    // D3DCOLOR is numeric A8R8G8B8 in little-endian vertex memory.
    skin_lane(p, n, b, tangent, input.bones.z, input.weights.z,
              skinned_p, skinned_n, skinned_b, skinned_t);
    skin_lane(p, n, b, tangent, input.bones.y, input.weights.y,
              skinned_p, skinned_n, skinned_b, skinned_t);
    skin_lane(p, n, b, tangent, input.bones.x, input.weights.x,
              skinned_p, skinned_n, skinned_b, skinned_t);
    skin_lane(p, n, b, tangent, input.bones.w, input.weights.w,
              skinned_p, skinned_n, skinned_b, skinned_t);

    // BMS has no bone weights.  A zero-sum vertex takes the non-skinned path
    // instead of collapsing to the origin; bind-pose BMA uses identity palette.
    float weight_sum = input.weights.x + input.weights.y
                     + input.weights.z + input.weights.w;
    if (weight_sum <= 0.0)
    {
        skinned_p = input.position.xyz;
        skinned_n = input.normal;
        skinned_b = b.xyz;
        skinned_t = tangent.xyz;
    }

    float3 normal_world = mul(float4(skinned_n, 0.0), WorldNormal).xyz;
    float3 tangent_world = mul(float4(skinned_t, 0.0), WorldNormal).xyz;
    float3 binormal_world = mul(float4(skinned_b, 0.0), WorldNormal).xyz;
    orthonormalize_frame(normal_world, tangent_world, binormal_world);

    // Native FLOAT4 positions are already decoded by read_bms; applying c8.z
    // again would double-apply mainscale.  Globals.y supplies homogeneous w.
    float4 world_pos = mul(float4(skinned_p, Globals.y), World);
    output.position = mul(world_pos, ViewProj);
    // dp3-equivalent editor UV flow.  The unused third UV component is zero,
    // so the .zw offsets below are explicit.  Base/specular/tertiary are three
    // independent interpolators and constant pairs; none may reuse another.
    float3 uv3 = float3(input.uv, 0.0);
    output.uv_base = float2(
        dot(uv3, UvBaseA.xyz) + UvBaseA.z,
        dot(uv3, UvBaseB.xyz) + UvBaseA.w);
    float2 secondary_uv = float2(
        dot(uv3, UvSecondaryA.xyz) + UvSecondaryA.z,
        dot(uv3, UvSecondaryB.xyz) + UvSecondaryA.w);
    float2 tertiary_uv = float2(
        dot(uv3, UvTertiaryA.xyz) + UvTertiaryA.z,
        dot(uv3, UvTertiaryB.xyz) + UvTertiaryA.w);
    output.uv_secondary = float4(secondary_uv, FogMisc.r, FogMisc.g);
    output.uv_tertiary = float4(tertiary_uv, FogMisc.b, 0.0);
    output.normal_world = float4(normal_world, binormal_world.x);
    output.tangent_world = tangent_world;
    output.position_world = float4(world_pos.xyz, binormal_world.z);
    // Guarded normalize: the max() keeps a vertex sitting exactly at the eye
    // from producing NaN (rsqrt of 1e-8 caps the reciprocal instead).
    float3 view_delta = Eye.xyz - world_pos.xyz;
    float3 view_dir = view_delta * rsqrt(max(dot(view_delta, view_delta), 1e-8));
    output.view_dir = float4(view_dir, binormal_world.y);

    // M3b2c evaluates every editor slot.  The register layout and structural
    // attenuation are evidence-backed; the slot combination weights remain
    // approximate (the slots themselves are empty by default).
    float3 lit = Ambient.rgb;
    float3 aggregate_color = 0.0;
    float3 aggregate_direction = 0.0;
    // A bounded constant-register loop keeps all eight slots within vs_2_0's
    // 256-instruction budget; acceptance toggles every slot independently.
    [loop] for (int light_index = 0; light_index < 8; ++light_index)
    {
        int light_register = light_index * 2;
        float3 slot_color = 0.0;
        float3 slot_direction = 0.0;
        lit += evaluate_dynamic_light(
            world_pos.xyz, normal_world, Lights[light_register],
            Lights[light_register + 1],
            Attenuation[light_index / 4][light_index % 4],
            slot_color, slot_direction);
        aggregate_color += slot_color;
        aggregate_direction += slot_direction;
    }

    // Editor logic-units default light (editor-model-display.md 4.6.2):
    // colour (1,1,1) and intensity 1.0 are exact, so they fold into the literal
    // 1.0 here; only the normalised direction is a constant (c97, already
    // negated in Python because (1,-1,1) is the light's travel direction).
    // Ambient (0.4,0.35,0.3) is c9 and was folded into ``lit`` above.
    lit += saturate(dot(normal_world, DirLight.xyz));

    // Selected debug model: viewer-chosen height fog (not pixel-exact
    // editor/the game executable).  start/end remain uploaded in c12 but are not used;
    // c13.x carries the recovered -1/density^2 value, applied here as
    // saturate(1 - exp2(FogDerived.x * fog_height^2)); c12.w=height, c12.z=
    // density.  fog=editor-constants-debug; fog-exactness=not-claimed.
    float fog_height = max(world_pos.y - FogParams.w, 0.0);
    float fog_factor = (FogMisc.w > 0.5)
        ? saturate(1.0 - exp2(FogDerived.x * fog_height * fog_height)) : 0.0;
    if (ViewerDebug.z > 0.5)
    {
        // The shipped K_DiffuseLumi VS (shared by K_DiffuseMaskLumi) does
        // dp3 r8,r1,-c9; mul oD1.xyz,r8,c27, where c27 = cDiffuse*colorA
        // = cDiffuse.  No ambient term and no VS pre-saturation; the PS
        // applies the luma clamp and final saturate.
        output.light = float4(dot(normal_world, DirLight.xyz) * Diffuse.rgb,
                              fog_factor);
    }
    else if (ViewerDebug.w > 0.5)
    {
        // PS2 cannot fit eight independent per-pixel point-light evaluations
        // alongside normal mapping.  All eight structural results are
        // aggregated in VS; the normal-map PS applies one directional N.L term.
        // The aggregate saturation lives in the normal-map PS (input.light is
        // saturated before the N.L scale) to stay within vs_2_0's 256 slots.
        output.light = float4(aggregate_color * Diffuse.rgb, fog_factor);
        output.uv_secondary.xy = aggregate_direction.xy;
        output.uv_tertiary.w = aggregate_direction.z;
    }
    else
    {
        output.light = float4(saturate(lit * Diffuse.rgb), fog_factor);
    }
    return output;
}
"""


def specular_vertex_shader_source() -> str:
    """Return the K_Specular VS variant.

    Output convention for the plain specular PS:
      light = (v1.x, v1.y, v1.w, fog_factor)
      uv_tertiary.w = v0.w (wrap factor)
    """
    start = VERTEX_SHADER_SOURCE.index("    // M3b2c evaluates every editor slot.")
    end = VERTEX_SHADER_SOURCE.index("    return output;", start)
    return VERTEX_SHADER_SOURCE[:start] + r'''
    // K_Specular VS: N.L for sun and horizontal sun, (N.H)^4*(1+c9.w) with
    // c9.w=0.5 -> 1.5, and wrap from min(sum,1)*c29.
    float3 ldir = DirLight.xyz;
    float3 lhoriz = normalize(float3(ldir.x, 0.0, ldir.z));
    float ndl = max(dot(normal_world, ldir), 0.0);
    float ndlh = max(dot(normal_world, lhoriz), 0.0);
    float3 half_dir = normalize(view_dir + ldir);
    float lobe = pow(max(dot(normal_world, half_dir), 0.0), 4.0) * 1.5;
    float wrap_sum = min(ndl + ndlh, 1.0);
    float wrap_src = max(max(Diffuse.r, max(Diffuse.g, Diffuse.b)) * wrap_sum,
                         0.0);
    float wrap = max(1.0 - 2.0 * wrap_src, 0.0);
    float fog_height = max(world_pos.y - FogParams.w, 0.0);
    float fog_factor = (FogMisc.w > 0.5)
        ? saturate(1.0 - exp2(FogDerived.x * fog_height * fog_height)) : 0.0;
    output.light = float4(ndl, ndlh, lobe, fog_factor);
    output.uv_tertiary.w = wrap;
''' + VERTEX_SHADER_SOURCE[end:]


def environment_vertex_shader_source() -> str:
    """Return the K_SpecularEnv/Envmask/EnvSpecmask VS variant.

    Outputs light=(v1.x, v1.y, v1.w, fog), uv_tertiary.w=wrap, reflection
    xyz in the spare w lanes of TEXCOORD2/3/4, and height fade (0 under the
    default height-fade disable) in tangent_world.x.
    """
    start = VERTEX_SHADER_SOURCE.index("    // M3b2c evaluates every editor slot.")
    end = VERTEX_SHADER_SOURCE.index("    return output;", start)
    return VERTEX_SHADER_SOURCE[:start] + r'''
    // K_SpecularEnv / K_SpecularEnvmask / K_SpecularEnvSpecmask VS:
    // same v1/v0 lighting as K_Specular plus per-vertex reflection.
    float3 ldir = DirLight.xyz;
    float3 lhoriz = normalize(float3(ldir.x, 0.0, ldir.z));
    float ndl = max(dot(normal_world, ldir), 0.0);
    float ndlh = max(dot(normal_world, lhoriz), 0.0);
    float3 half_dir = normalize(view_dir + ldir);
    float lobe = pow(max(dot(normal_world, half_dir), 0.0), 4.0) * 1.5;
    float wrap_sum = min(ndl + ndlh, 1.0);
    float wrap_src = max(max(Diffuse.r, max(Diffuse.g, Diffuse.b)) * wrap_sum,
                         0.0);
    float wrap = max(1.0 - 2.0 * wrap_src, 0.0);
    float3 reflection_world = reflect(-view_dir, normal_world);
    output.normal_world.w = reflection_world.x;
    output.view_dir.w = reflection_world.y;
    output.position_world.w = reflection_world.z;
    output.tangent_world = float3(0.0, 0.0, 0.0);
    float fog_height = max(world_pos.y - FogParams.w, 0.0);
    float fog_factor = (FogMisc.w > 0.5)
        ? saturate(1.0 - exp2(FogDerived.x * fog_height * fog_height)) : 0.0;
    output.light = float4(ndl, ndlh, lobe, fog_factor);
    output.uv_tertiary.w = wrap;
''' + VERTEX_SHADER_SOURCE[end:]


def pixel_shader_source(stage_map) -> str:
    """Build one PS2 variant with sampler registers taken from a family map."""
    variant = stage_map.ps_variant
    stages = stage_map.role_stages
    required = {
        "diffuse": ("diffuse",),
        "specular": ("diffuse", "specular"),
        "specular-env": ("diffuse", "specular", "env"),
        "specular-env-mask": ("diffuse", "specular", "env", "envmask"),
        "lumi": ("diffuse", "lumi"),
        "lumi-mask": ("diffuse", "lumi"),
        "normal-map": ("diffuse", "normal"),
    }
    if variant not in required:
        raise ValueError("unsupported pixel shader variant: %s" % variant)
    missing = [role for role in required[variant] if role not in stages]
    if missing:
        raise ValueError("%s shader lacks stages for %s" % (variant, missing))

    # k_bumpspecular's PS also samples the stage-2 directional cube.
    allow_env = variant == "normal-map" and stage_map.family == "k_bumpspecular"
    forbidden = ("specular", "envmask", "lumi") if allow_env else (
        "specular", "env", "envmask", "lumi")
    if variant == "normal-map" and any(role in stages for role in forbidden):
        raise ValueError("normal-map PS supports diffuse+normal only in M3b2c")
    declaration_roles = list(required[variant])
    if allow_env and "env" in stages:
        declaration_roles.append("env")
    declarations = []
    for role in declaration_roles:
        stage = stages[role]
        if role == "env":
            declarations.append("samplerCUBE env_sampler : register(s%d);" % stage)
        else:
            declarations.append("sampler2D %s_sampler : register(s%d);"
                                % (role, stage))

    # k_specularenvspecmask samples the specular DDS at t3 (base UV) while
    # k_specularenvspecmask_uvanim uses the t1 pair, matching their two
    # shipped shader groups.
    spec_base_uv = stage_map.family == "k_specularenvspecmask"

    body = r'''
    float4 texel = tex2D(diffuse_sampler, input.uv_base);
'''
    if variant == "normal-map":
        body += r'''
    float4 normal_texel = tex2D(normal_sampler, input.uv_tertiary.xy);
    float3 map_normal = normal_texel.xyz * 2.0 - 1.0;
    float3 tangent_world = normalize(input.tangent_world);
    float3 normal_world = normalize(input.normal_world.xyz);
    // The VS preserves binormal.xyz in the spare w lanes of TEXCOORD2/3/4.
    // This retains the original per-component interpolation and normalization.
    float3 binormal_world = normalize(float3(input.normal_world.w,
                                             input.view_dir.w,
                                             input.position_world.w));
    float3 n = normalize(map_normal.x * tangent_world
                       + map_normal.y * binormal_world
                       + map_normal.z * normal_world);
    // All eight structural lights are aggregated in VS to stay within PS2's
    // arithmetic budget.  The mapped normal still drives diffuse N.L and the
    // specular lobe; the lobe follows K_Specular (c9.w = 0.5 -> x1.5).
    float3 aggregate_direction = float3(input.uv_secondary.xy, input.uv_tertiary.w);
    float aggregate_length = length(aggregate_direction);
    float3 light_direction = (aggregate_length > 1e-8)
        ? aggregate_direction / aggregate_length : float3(0.0, 1.0, 0.0);
    float normal_ndl = max(dot(DIFFUSE_NDL_VECTOR, light_direction), 0.0);
    float3 normal_lit = saturate(NormalAmbient.rgb + saturate(input.light.rgb) * normal_ndl);
    float3 rgb = saturate(texel.rgb * normal_lit);
'''
        if stage_map.family == "k_bumpspecular":
            body += r'''
    // BumpSpecular preview constants: c0=(-2,2,1,1), c1=(1,1,1,1.2),
    // c2=(0,1,0.5,0.5), c3=(0.5,0.5,0.5,2), c4=(1,1,1,1), c5=material spec.
    // v0 is VS c28 from the material luminosity/light colour; the viewer's
    // scene ambient is the equivalent uniform.
    // .xyz matters: view_dir.w carries binormal.y in this PSInput.
    float3 reflection_world = reflect(-input.view_dir.xyz, normal_world);
    float3 reflection_tangent = float3(dot(reflection_world, tangent_world),
                                       dot(reflection_world, binormal_world),
                                       dot(reflection_world, normal_world));
    float3 env_normal = texCUBE(env_sampler, reflection_tangent).rgb * 2.0 - 1.0;
    float env_a = saturate(dot(env_normal, n));
    float3 r0 = saturate(normal_ndl + env_a);
    float w1 = max(max(r0.r, max(r0.g, r0.b)) * (-2.0) + 1.0, 0.0);
    r0 = float3(0.5, 0.5, 0.5) * w1 + r0;
    // v0 = editor ambient (0.4,0.35,0.3); weight0 = min(0.4*(-2)+2, 1) = 1.
    r0 += NormalAmbient.rgb;
    float luma = clamp(r0.r + r0.g + r0.b, 1.0, 1.2);
    r0 *= luma;
    float spec_weight = env_a * env_a;
    spec_weight *= spec_weight;
    spec_weight *= normal_texel.a;
    rgb = saturate(r0 * texel.rgb) + NormalSpecColor.rgb * spec_weight;
'''
        body += r'''
    return apply_viewer2_fog(rgb, texel.a * NormalOpacity.w, input);
'''
    elif variant == "diffuse":
        body += r'''
    // K_Diffuse PS 0x00BC1B98 with the material constant upload (case tier 2 +
    // technique 0): c4=cLuminosity (+0x16C), c5=(1.2,0,0,opacity),
    // c6=cDiffuse (+0x17C), c7=colorB*cDiffuse, c28=cDiffuse, c2=(1,1,1,1).
    // The height-fade (c1/v1.w) is disabled because the preview supplies no
    // dynamic lights, so c23.y=0.  c9=normalize(1,-1,1) is the travel direction;
    // the shipped VS uses -c9, so N.L points toward the light.
    float3 n = normalize(input.normal_world.xyz);
    float3 light_toward = normalize(float3(-1.0, 1.0, -1.0));
    float3 light_horizontal = normalize(float3(light_toward.x, 0.0, light_toward.z));
    float ndl = max(dot(n, light_toward), 0.0);
    float ndl_horizontal = max(dot(n, light_horizontal), 0.0);
    float v1y = min(ndl_horizontal, 1.0 - ndl);
    float dark = min(ndl + v1y, 1.0);
    float3 c28 = dark * DiffuseColor.rgb;
    float v0w = max(1.0 - 2.0 * max(max(c28.r, c28.g), c28.b), 0.0);
    float3 color_b = float3(0.4, 0.35, 0.3);
    float3 rgb = DiffuseColor.rgb * (ndl + v1y)
               + color_b * DiffuseColor.rgb * v0w;
    float luma = clamp(rgb.r + rgb.g + rgb.b, 1.0, 1.2);
    rgb = rgb * luma + LumColor.rgb;
    return apply_viewer2_fog(saturate(texel.rgb * rgb),
                             texel.a * MaterialOpacity.w, input);
'''
    elif variant == "specular":
        body += r'''
    float4 spec_texel = tex2D(specular_sampler, input.uv_secondary.xy);
    // Specular PS with the K_Specular material upload: c1=T*cLum,
    // c2=(cSpecular*colorA, opacity/255), c3=cDiffuse*colorA, c4=cDiffuse*colorB.
    // VS supplies v1.x/v1.y/v1.w and v0.w; the shadow mask stays 1.
    float v1x = input.light.x;
    float v1y = input.light.y;
    float v1w = input.light.z;
    float v0w = input.uv_tertiary.w;
    float3 lit_spec = DiffuseColor.rgb * (v1x + min(1.0 - v1x, v1y))
               + DiffuseB.rgb * v0w + LumColor.rgb;
    float3 spec = saturate(SpecColor.rgb * spec_texel.rgb * v1w);
    float3 rgb = saturate(lit_spec * texel.rgb + spec);
    return apply_viewer2_fog(rgb, saturate(SpecColor.w * texel.a), input);
'''
    elif variant in ("specular-env", "specular-env-mask"):
        body += r'''
    float4 spec_texel = tex2D(specular_sampler, SPEC_UV);
    // SpecularEnv / Envmask / EnvSpecmask PS: VS supplies v1.x/v1.y/v1.w,
    // v0.w and the per-vertex reflection vector; shadow mask stays 1.
    float v1x = input.light.x;
    float v1y = input.light.y;
    float v1w = input.light.z;
    float v0w = input.uv_tertiary.w;
    float3 reflection_world = float3(input.normal_world.w,
                                     input.view_dir.w,
                                     input.position_world.w);
    float3 env = texCUBE(env_sampler, reflection_world).rgb;
    float3 lit_spec = DiffuseColor.rgb * (v1x + min(1.0 - v1x, v1y))
               + DiffuseB.rgb * v0w + LumColor.rgb;
    float3 spec = saturate(SpecColor.rgb * spec_texel.rgb * v1w);
    float3 rgb = saturate(lit_spec * texel.rgb + spec);
    float alpha = saturate(SpecColor.w * texel.a);
'''
        if stage_map.family == "k_specularenvspecmask":
            body += r'''
    // SpecularEnvSpecmask PS (type 40, c0..c6 layout): env*c0*specTex.
    rgb += env * (EnvColor.rgb * spec_texel.rgb);
    float fade = saturate(input.tangent_world.x);
    rgb = lerp(rgb, FadeColor.rgb, fade);
    alpha = lerp(alpha, FadeColor.w, fade);
'''
        elif stage_map.family == "k_specularenvspecmask_uvanim":
            body += r'''
    // uvanim type 41 uses the Env c0..c5 layout and spec DDS at secondary UV.
    rgb += env * (EnvColor.rgb * spec_texel.rgb);
'''
        elif variant == "specular-env-mask":
            body += r'''
    // Envmask PS: envmask sampled at t1 (secondary UV) and
    // env * (c0 * envmask) added after the lit+spec saturate.
    float3 env_mask = tex2D(envmask_sampler, input.uv_secondary.xy).rgb;
    rgb += env * (EnvColor.rgb * env_mask);
'''
        else:
            body += r'''
    // SpecularEnv PS: the cube is tinted by c0 alone.
    rgb += env * EnvColor.rgb;
'''
        body += r'''
    return apply_viewer2_fog(rgb, alpha, input);
'''
    elif variant == "lumi":
        body += r'''
    float4 lumi_texel = tex2D(lumi_sampler, input.uv_tertiary.xy);
    // DiffuseLumi PS: light = v1 (shadow = 1); oD0 = 0 so the wrap term drops
    // out; luma = max(r+g+b, 1); light *= luma.  E*c1 is added after diffuse;
    // CPU c1 = T*(cLum+cDiffuse*colorB) comes from the material updater case 0.
    float3 light = input.light.rgb;
    float luma = max(light.r + light.g + light.b, 1.0);
    light *= luma;
    float3 rgb = saturate(texel.rgb * light)
               + lumi_texel.rgb * LumColor.rgb;
    return apply_viewer2_fog(rgb, texel.a * MaterialOpacity.w, input);
'''
    elif variant == "lumi-mask":
        body += r'''
    // DiffuseMaskLumi PS: E*c1 folds into light before the same luma clamp,
    // so D=0 stays black; c1 shares the case-0 uploader.
    float4 lumi_texel = tex2D(lumi_sampler, input.uv_tertiary.xy);
    float3 emission = lumi_texel.rgb * LumColor.rgb;
    float3 light = input.light.rgb + emission;
    float luma = max(light.r + light.g + light.b, 1.0);
    light *= luma;
    float3 rgb = saturate(texel.rgb * light);
    return apply_viewer2_fog(rgb, texel.a * MaterialOpacity.w, input);
'''
    else:  # guarded above
        raise AssertionError(variant)

    body = body.replace(
        "SPEC_UV",
        "input.uv_base.xy" if spec_base_uv else "input.uv_secondary.xy")
    body = body.replace(
        "DIFFUSE_NDL_VECTOR",
        "normal_world" if stage_map.family == "k_bumpspecular" else "n")

    if variant == "normal-map":
        ps_input_fields = r'''    float2 uv_base      : TEXCOORD0;
    float4 light        : TEXCOORD1;  // rgb=VS8 aggregate colour, w=fog factor
    float4 normal_world : TEXCOORD2;
    float4 view_dir     : TEXCOORD3;
    float4 position_world: TEXCOORD4;
    float3 tangent_world: TEXCOORD5;
    float4 uv_tertiary : TEXCOORD6;
    float4 uv_secondary: TEXCOORD7;'''
        debug_constants = r'''float4 NormalAmbient    : register(c0);
    float4 NormalSpecColor : register(c1);
    float4 NormalOpacity   : register(c2);'''
        material_constants = ""
    elif variant in ("specular-env", "specular-env-mask"):
        ps_input_fields = r'''    float2 uv_base      : TEXCOORD0;
    float4 light        : TEXCOORD1;
    float4 normal_world : TEXCOORD2;  // w=reflection.x
    float4 view_dir     : TEXCOORD3;  // w=reflection.y
    float4 position_world: TEXCOORD4; // w=reflection.z
    float3 tangent_world: TEXCOORD5;  // x=height fade (default 0)
    float4 uv_tertiary : TEXCOORD6;
    float4 uv_secondary: TEXCOORD7;'''
        debug_constants = ""
        if stage_map.family == "k_specularenvspecmask":
            material_constants = r'''float4 EnvColor  : register(c0);
float4 FadeColor : register(c1);
float4 ShadowParams : register(c2);
float4 LumColor  : register(c3);
float4 SpecColor : register(c4);
float4 DiffuseColor : register(c5);
float4 DiffuseB  : register(c6);'''
        else:
            material_constants = r'''float4 EnvColor  : register(c0);
float4 ShadowParams : register(c1);
float4 LumColor  : register(c2);
float4 SpecColor : register(c3);
float4 DiffuseColor : register(c4);
float4 DiffuseB  : register(c5);'''
    elif variant == "specular":
        ps_input_fields = r'''    float2 uv_base      : TEXCOORD0;
    float4 light        : TEXCOORD1;
    float3 normal_world : TEXCOORD2;
    float3 view_dir     : TEXCOORD3;
    float4 uv_tertiary : TEXCOORD6;
    float4 uv_secondary: TEXCOORD7;'''
        debug_constants = ""
        material_constants = r'''float4 SpecShadow : register(c0);
float4 LumColor   : register(c1);
float4 SpecColor  : register(c2);
float4 DiffuseColor : register(c3);
float4 DiffuseB   : register(c4);'''
    else:
        ps_input_fields = r'''    float2 uv_base      : TEXCOORD0;
    float4 light        : TEXCOORD1;
    float3 normal_world : TEXCOORD2;
    float3 view_dir     : TEXCOORD3;
    float4 uv_tertiary : TEXCOORD6;
    float4 uv_secondary: TEXCOORD7;'''
        debug_constants = ""
        material_constants = r'''float4 EnvColor  : register(c0);
float4 LumColor  : register(c1);
float4 SpecColor : register(c2);
float4 MaterialOpacity : register(c3);  // static payload opacity / 255
float4 DiffuseColor : register(c4);     // BMA cDiffuse (K_Diffuse PS c6/c7/c28)'''

    return r'''// M3b2c %s; native per-family sampler stages.
// Colour composition follows the shipped per-family PS equations.
%s
%s

struct PSInput
{
%s
};

%s

float4 apply_viewer2_fog(float3 rgb, float alpha, PSInput input)
{
    // Height-fog factor is evaluated in VS; colour travels in spare UV
    // components.  This is editor-constants-debug, not pixel-exact editor.
    float3 fog_color = float3(input.uv_secondary.z, input.uv_secondary.w,
                              input.uv_tertiary.z);
    rgb = lerp(rgb, fog_color, saturate(input.light.w));
    return float4(rgb, alpha);
}

float4 viewer2_ps(PSInput input) : COLOR0
{%s}
''' % (stage_map.family, material_constants, debug_constants, ps_input_fields,
           "\n".join(declarations), body)


# Canonical stage-0 example retained for M2's source-contract check.  Production
# rendering calls pixel_shader_source() for each used family instead.
from scene import material_stage_map as _material_stage_map  # noqa: E402
PIXEL_SHADER_SOURCE = pixel_shader_source(_material_stage_map("k_texture"))


def _flat_row_major_matrix(matrix) -> tuple[float, ...]:
    """Accept either 16 row-major floats or a 4x4 row-major matrix."""
    shape = getattr(matrix, "shape", None)
    if shape is not None and tuple(shape) == (4, 4):
        values = matrix.reshape(-1)
    elif len(matrix) == 16:
        values = matrix
    elif len(matrix) == 4 and all(len(row) == 4 for row in matrix):
        values = [value for row in matrix for value in row]
    else:
        raise ValueError("palette matrix must be 4x4 or contain 16 row-major floats")
    try:
        flat = tuple(float(value) for value in values)
    except (TypeError, ValueError) as exc:
        raise ValueError("palette matrix contains a non-numeric value") from exc
    if len(flat) != 16:
        raise ValueError("palette matrix must contain 16 row-major floats")
    if not all(math.isfinite(value) for value in flat):
        raise ValueError("palette matrix contains NaN/Inf")
    return flat


def pack_palette_upload(
        matrices: Sequence[Sequence[float]] = ()) -> tuple[float, ...]:
    """Pack row-major affine matrices as the editor's three-register slots.

    Slot ``i`` occupies ``c[48 + 3*i .. 50 + 3*i]`` and stores matrix columns
    0/1/2.  The fourth column ``(0,0,0,1)`` is implicit, so ``dp4`` with a
    row-vector ``(x,y,z,1)`` reproduces ``position @ matrix``.  Slots not
    supplied by ``matrices`` are identity.
    """
    if len(matrices) > PALETTE_SLOTS:
        raise ValueError("palette upload supports at most 16 slots")
    values: list[float] = []
    for _ in range(PALETTE_SLOTS):
        values.extend((1.0, 0.0, 0.0, 0.0))
        values.extend((0.0, 1.0, 0.0, 0.0))
        values.extend((0.0, 0.0, 1.0, 0.0))
    for slot, matrix in enumerate(matrices[:PALETTE_SLOTS]):
        m = _flat_row_major_matrix(matrix)
        base = slot * PALETTE_REGISTERS_PER_SLOT * 4
        values[base:base + 12] = (
            m[0], m[4], m[8], m[12],
            m[1], m[5], m[9], m[13],
            m[2], m[6], m[10], m[14],
        )
    return tuple(values)


def remap_palette(matrices, bone_remap: Sequence[int]) -> tuple[tuple[float, ...], ...]:
    """Select one group's 16 global palette matrices.

    ``bone_remap[slot]`` is a global bone index.  Editor semantics reserve
    remap value 0 for an empty slot; 255, negative and out-of-range values are
    empty too.  Every empty slot receives identity, never ``P[0]``.
    """
    if len(bone_remap) > PALETTE_SLOTS:
        raise ValueError("group bone_remap supports at most 16 slots")
    selected: list[tuple[float, ...]] = []
    for slot in range(PALETTE_SLOTS):
        bone_index = int(bone_remap[slot]) if slot < len(bone_remap) else 0
        if bone_index <= 0 or bone_index >= len(matrices):
            selected.append(IDENTITY_MATRIX)
        else:
            selected.append(_flat_row_major_matrix(matrices[bone_index]))
    return tuple(selected)


def identity_palette_upload() -> tuple[float, ...]:
    """Return c48..c95 for sixteen identity affine slots (three regs each)."""
    return pack_palette_upload()
