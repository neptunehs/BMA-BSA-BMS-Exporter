#!/usr/bin/env python3
"""Evidence levels for every display parameter Viewer 2 uses (AC4).

Single source of truth is ``the specification`` §8.2; this
module mirrors that table so the status line and the UI can show which level the
current frame actually uses.  Do not add a parameter here without a spec row.

Levels:

* ``exact``      — engine anchor in ``backend/editor-model-display.md`` §10 or a
  ``bma-material-format.md`` table, and the viewer uses that value;
* ``approximate``— a documented stand-in is used (the status token says which);
* ``unknown``    — the value exists but its meaning is unresolved; the viewer
  does not invent it;
* ``unavailable``— the data does not exist in BMA (e.g. a value that only
  exists in a map); distinct from ``unknown``.
"""
from __future__ import annotations

#: (parameter, level, anchor).  Order follows bma-viewer2.md §8.2.
EVIDENCE = (
    ("view-proj c0-c3", "exact", "editor-model-display 4.1/10.1"),
    ("world c15-c18", "exact", "editor-model-display 4.4/10.1"),
    ("normal-matrix c19-c22", "exact", "editor-model-display 4.4/10.1"),
    ("bone-palette 16x3 c48-c95", "exact", "editor-model-display 4.3/4.3.1/10.1"),
    ("light-layout 8x2 c30-c45", "exact", "editor-model-display 4.6/10.1"),
    ("light-attenuation c46-c47", "exact", "editor-model-display 4.6/10.1"),
    ("light-values ambient+direction", "exact", "editor-model-display 4.6.2"),
    ("light-values combination weights", "exact",
     "the logic-units preview calls the light setup with direction (1,-1,1), "
     "colorA (1,1,1), colorB (0.4,0.35,0.3) and a null dynamic-light argument, "
     "so the eight slots are never populated by this view"),
    ("c8 frame (0,1,1/512,2)", "exact", "editor-model-display 4.5"),
    ("c8 object denominator mesh+540", "exact",
     "mesh constructor copies the read-only 512.0 constant into the mesh "
     "scale field; the per-object c8.z is 1.0/that field = 1/512"),
    ("c4-c7 value (zero matrix)", "exact", "editor-model-display 4.8"),
    ("c4-c7 shader use", "exact",
     "editor-model-display 4.8/9 U1: c4..c7 = transpose(a2), a2 = &DAT_013990F0, "
     "a 64-byte all-zero global with zero writes; viewer uploads the same zero matrix"),
    ("c14 register position", "exact", "editor-model-display 10.1"),
    ("c14 value source", "exact",
     "editor uploads c14 from the scene fog colour (object field copied into "
     "four globals); no shipped vertex or pixel shader references c14, so the "
     "value cannot affect BMA shading"),
    ("render states (z/cull/blend/alpha)", "exact", "editor-model-display 6.1/10.2"),
    ("material cull/zwrite/zfunc/blend/opacity/alpharef-scale", "exact",
     "bma-material-format 1.5/1.5.1"),
    ("opacity flicker formula (+0x20 bit10)", "exact",
     "bma-material-format 1.4.1; engine-routine C 2643450-2643464"),
    ("opacity flicker multi-material rng order", "exact",
     "the engine walks a global update list in ascending index order and passes dt; "
     "the material loader appends animated materials at the end of that list, so a "
     "single-model preview consumes the shared rand() stream in file order"),
    ("alpha-test enable gate", "exact",
     "material render-state apply: [material+0x150],0 -> ALPHAFUNC=ALWAYS; "
     "constructor writes +0x150=-1; BMA fills only +0x14..+0x14B, so "
     "ALPHAFUNC=ALWAYS and alpharef never reaches D3D"),
    ("texture stage per family", "exact", "bma-material-format 1.9.1"),
    ("per-family DDS slot role/UV/combine (D/S/env/envmask/L)",
     "exact",
     "arm2 PS: Specular_00D8E708 s1@t1, SpecularEnv_00DC6718 s1@t1 s2@t2, "
     "SpecularEnvmask_00E0CAD0 s1@t1 s4@t1, SpecularEnvSpecmask_00E45CD8 s1@t3, "
     "DiffuseLumi_00C0BFC0 s2@t2 additive, DiffuseMaskLumi_00C55370 s2@t2 folded"),
    ("specular lobe equation", "exact",
     "shipped K_Specular vertex shader: H=normalize(V)-c9, lobe=(N.H)^4*(1+c9.w); "
     "the constant upload sets c9.w=0.5, so the factor is 1.5"),
    ("env / envmask combine", "exact",
     "shipped SpecularEnv / SpecularEnvmask / SpecularEnvSpecmask pixel shaders "
     "combine the cube tint and mask exactly as implemented"),
    ("env family upload/lighting/alpha/fade", "exact",
     "shipped ps20 env vertex shaders and arm-2 pixel shaders: lit term uses "
     "cDiff*(v1.x+min(1-v1.x,v1.y))+cDiffB*v0.w+cLum, spec=sat(cSpec*specTex*v1.w), "
     "alpha=sat(cSpec.w*diffuse.a); EnvSpecmask lerps RGBA to c1 by t3.z (default "
     "fade=0); s0 shadow mask=1 because BMA has no s0 slot"),
    ("lumi c1 upload (colorB term)", "exact",
     "the material updater case 0 (shared by the Lumi and MaskLumi +0xB4 "
     "slots) uploads PS c1 = T*(cLum+cDiffuse*colorB) via the c1 upload; "
     "colorB=(0.4,0.35,0.3) from the default light setup.  The matching "
     "uploader case 0 writes VS c27=cDiffuse; shipped VS does "
     "`dp3 r8,r1,-c9; mul oD1.xyz,r8,c27`.  PS adds `r4*c1`."),
    ("per-family diffuse body (c1..c7 mix)", "exact",
     "K_Diffuse PS 0x00BC1B98: r1=c6*v1.x + c6*min(c2.w-v1.x,v1.y) + c7*v0.w; "
     "luma=clamp(sum(r1),c2.w,c5.x); out=tex*(r1*luma+c4).  The material upload "
     "maps c4=cLuminosity (offset 0x16C), c5=(1.2,0,0,opacity), c6=cDiffuse "
     "(0x17C), c7=colorB*cDiffuse and c28=cDiffuse; c2=(1,1,1,1).  The height "
     "fade is off because the preview supplies no dynamic lights"),
    ("v5 fixed fields (family/flags/alpharef/opacity/blend)", "exact",
     "bms-format v5 semantics; engine-routine ASM 1552090-1552340; "
     "engine-routine C 2757876-2758323"),
    ("v5 legacy technique vs k_* variant", "exact",
     "at the ps20 tier the legacy vertex and pixel shader bytecode is identical "
     "(same SHA-256) to the K_Diffuse ones, so legacy equals k_diffuse for v5"),
    ("v5 colour groups (fields F5-F10)", "exact",
     "the factory reads the v5 colour floats only for the env-colour branch, "
     "which requires an env texture; every shipped v5 material has no env slot, "
     "so the values cannot affect rendering"),
    ("sampler filter mode 2-5", "exact", "editor-model-display 6.2"),
    ("sampler fallback (no material mode)", "exact",
     "engine-routine mode table; engine default 0x0107088C=1 -> "
     "MAG LINEAR, MIN LINEAR, MIP LINEAR (trilinear)"),
    ("uv transform mode 0", "exact", "bma-material-format type-5"),
    ("uv transform mode 1 (pivot rotation)", "exact",
     "bma-material-format 1.4.1 / the game executable engine-routine"),
    ("normal source", "exact",
     "bma-format.md vertex stream: offset 0x08 D3DCOLOR NORMAL0, decoded to signed "
     "components; no runtime status is used"),
    ("external lightmap", "exact",
     "stage matrix: every BMA family samples only s0..s4 "
     "(diffuse/specular/env/envmask/lumi); no lightmap sampler or parameter exists"),
    ("technique variant bits / psmodel tiers", "exact",
     "tier from r_path=ps20; the material apply selects index 0x1F for its "
     "default option byte, i.e. tier-2 slot 0 = the minimal "
     "..._ps20_p0_c0_0_0_0_0 shader (world/normal matrices c15/c19, no oT0/oD0)"),
    ("attach-slot composition", "exact",
     "engine slot getter: record = mesh+0xB0+slot*32, bone_index = record[0] "
     "(<=0 -> NULL); build S*R*T from the record; multiply by bone[bone_index] "
     "when the mesh skinning bit is set, then always by bone[0]"),
    ("ptb particle geometry/blend", "exact",
     "types 0/1/3/4 billboards + blend engine-equivalent; type 2 uses "
     "S=PSIZE*coeff/|r0| clamped [1,64] converted to world through the viewer "
     "projection; type 5 uses W=S*R_anim*R_axis*T with S=diag(size,size2,size), "
     "mesh UV (wrap), and the mesh material K_Diffuse base + "
     "K_SpecularEnvSpecmask spec/env terms times particle RGBA; module scale is "
     "1.0.  Corpus type-5 meshes are single-material; multi-material uses "
     "material 0"),
    ("cEnv absence", "exact",
     "rows 38/39/40 of the family table declare cEnv together with texEnv "
     "(bma-material-format 1.9.1) and the block parser rejects a parameter "
     "table that does not match, so a parsed env family always carries cEnv; "
     "families without texEnv never read the constant; the v5 corpus (9 models) "
     "is all k_diffuse; the BMA fallback value is a parity choice with the "
     "legacy parser that accept_m2 compares, the type-5 host mesh has no entry "
     "at all and uses zero, and neither is observable, so neither is claimed "
     "as an engine default"),
)


def counts() -> dict[str, int]:
    """Count entries per level (missing levels count as 0)."""
    total: dict[str, int] = {}
    for _name, level, _anchor in EVIDENCE:
        total[level] = total.get(level, 0) + 1
    return total


def summary() -> str:
    """Compact token for the one-line model status (AC4)."""
    total = counts()
    return "evidence=exact:%d,approx:%d,unknown:%d,unavailable:%d" % (
        total.get("exact", 0), total.get("approximate", 0),
        total.get("unknown", 0), total.get("unavailable", 0))


def table_lines() -> list[str]:
    """Full table for the UI material/diagnostic panel."""
    lines = ["evidence-table (bma-viewer2.md 8.2): parameter | level | anchor"]
    for name, level, anchor in EVIDENCE:
        lines.append("  %-38s %-12s %s" % (name, level, anchor))
    lines.append("  " + summary())
    return lines
