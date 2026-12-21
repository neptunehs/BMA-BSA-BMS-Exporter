#!/usr/bin/env python3
"""
FBX → BMA Converter — pure Python, no Blender dependency.

Reads skinned FBX files directly and produces King's Bounty: Crossworlds
``.bma`` files.

> **2026-08-03（08-03-restore-legacy-fbx-reader）**: 默认读取端为纯 Python
> ``fbx_reader``（数值对齐 ufbx C 语义）。``--ufbx`` 为 dev-only 对照 flag
> （调用 ``fbx_to_json.exe`` + ``ufbx_adapter``），gui/ 副本已移除该 flag。

Usage:
    python fbx_to_bma.py input.fbx output.bma [options]

Options:
    --ufbx                 DEV-ONLY: use ufbx reader for cross-checking.
    --flip-v               Flip V texture coordinate (debug only; see below).
    --no-partition         Disable multi-group body-region partitioning.
    --vfmt {3,7}           Vertex format.  Default: auto — 7 (32 B/vert with
                           UV tangents) when the selected family samples a
                           normal map, else 3.
    --game-scale N         Game scale divisor for bind matrix translation
                           (default: 75, matching original game convention).
    --tex-specular NAME    Override specular texture name (default: from FBX,
                           <model>_mask_spec.dds).
    --tex-env NAME         Override env cubemap texture name (default:
                           cubenv_glass.dds).
    --pbr-policy {normal,spec,none}
                           PBR four-map trade-off: normal (default) = k_diffuseomnibump (D+N),
                           roughness/metallic/AO reported as dropped; spec =
                           synthesized spec mask, D+S+V, normal dropped;
                           none = never synthesize a mask.
    --two-sided {auto,on,off}
                           Cull mode.  auto (default) follows the source
                           (FBX Properties70 DoubleSided/TwoSided), defaulting
                           to single-sided when absent.  Written to the 57 B
                           header (+0x20 bit0) — never by switching family.
    --env-top N            Generated env cubemap top brightness 0-255
                           (default: 166 ~0.65; brighter = larger).
    --env-bottom N         Generated env cubemap bottom brightness 0-255
                           (default: 89 ~0.35; brighter = larger).

Embedded texture auto-export (R5 2026-07-31; roles reworked 2026-10-23):
    FBX-embedded PNG content (Texture/Video ``Content`` child) is exported to
    a DDS next to the BMA output by SOURCE ROLE (role resolution + family
    choice: ``material_plan`` / the material-family contract):
      albedo   → <model>_diff.dds      (DXT1)
      normal   → <model>_norm.dds      (DXT5)  [k_diffuseomnibump, vfmt 7]
      specular → <model>_mask_spec.dds (DXT1/DXT5)
      emissive → <model>_emis.dds      (DXT1)  [k_diffuselumi]
      env      → <model>_env.dds neutral cubemap (only for families that
                 actually bind texEnv)
    Roles the chosen family cannot carry are reported on stdout
    (``[material] ... loss=...``) and their DDS is not written.

UV V convention (2026-07-31, uv-flip-root-cause research):
    Both readers (fbx_interpreter._extract_layer_element and
    ufbx_adapter.extract_mesh) already emit game-convention UVs (head → low V,
    V=0 at the top of the texture, D3D convention).  build_obj_data must NOT
    flip V again — doing so produces a double flip and the face texture is
    vertically inverted in-game (maria "face unclear" bug).  --flip-v exists
    only for debugging; it is OFF by default.

Coordinate system (S = diag(1,1,-1) conjugation, 2026-09-28 RH→LH fix):
    Mixamo FBX uses Y-up with +Z forward, right-handed. The engine (D3D9) is
    Y-up/-Z forward, left-handed （demon_move.bsa walk delta = (0,0,-1.8)
    confirms -Z = walking direction).  Converting RH→LH is a reflection
    (det=-1): S keeps X/Y and negates Z.  Pipeline applies S to vertex data
    ((x,y,-z)) so +Z→-Z forward WHILE keeping l=+x like the KB originals.
    Bind matrix is the S-conjugated inverse bind bind' = S·inv(wb)·S
    ((tx,ty,-tz) translation) — the engine reads both vertex data and bind
    matrices RAW with zero coordinate transformation.  BSA locals are conjugated the same way so
    palette = bind' × world_anim' = I at T-pose.

Does NOT require Blender. Requires:
    - numpy
    - bma_writer.py (in the pipeline directory)
    - bms_writer.py (in the pipeline directory)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

# Add the pipeline directory to path so we can import bma_writer and bms_writer
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bma_writer import (write_bma, load_alpha_json, _patch_bone_flags,
                      build_family_block, set_two_sided,
                      _DEFAULT_KDiffuse_PARAMS, _DEFAULT_SHADER_PARAMS)
from bms_writer import ObjData, parse_obj
from graft_part import graft_bma, load_graft
import material_plan as mp

from fbx_reader.fbx_parse import parse as fbx_parse
from fbx_reader.fbx_interpreter import (
    FBXInterpreter,
    FBXMeshData,
    FBXSkeleton,
    FBXSkinData,
    FBXElem,
    elem_find_first,
    elem_prop_first,
)
from fbx_reader.mathutils_lite import Matrix4


# ── Conversion Helpers ──────────────────────────────────────────────


def _normalize_bone_name(name: str) -> str:
    """Rename Mixamo bones to match engine's role-matching suffix patterns.

    The game engine assigns bone roles by case-insensitive suffix
    matching in ``the engine routine`` (skeleton reader) and ``the engine routine``
    (palette composition).  Mixamo bone names do not match the expected
    suffixes for arm and leg roles, causing bones to inherit the wrong
    palette matrix from their parent (TORSO → spine distortion).

    Engine expected suffix patterns (case-insensitive)::

        ends with "L UpperArm" → LEFT_ARM role (this[4])
        ends with "R UpperArm" → RIGHT_ARM role (this[3])
        ends with "Head"       → HEAD role (this[5])
        ends with "Spine1"     → SPINE role (this[6])  (via the engine routine)
        ends with "L Thigh"    → LEFT_LEG role (this[8])  (via the engine routine)
        ends with "R Thigh"    → RIGHT_LEG role (this[7])  (via the engine routine)

    ``the engine routine`` (the game executable.c:2522961) is a case-insensitive suffix
    match::

        bool the engine routine(const char *this, char *String2) {
            return String2
                && strlen(String2) <= strlen(this)
                && _strnicmp(this + len - len2, String2, len2) == 0;
        }

    Source: ``the game executable``

    Only the four Mixamo arm/leg bones need renaming — Head/Spine1 already
    match.  ``dummy01`` → ``bone01`` is handled separately in
    ``add_dummy_bones()``.
    """
    _BONE_RENAME_MAP = {
        "LeftArm": "L UpperArm",
        "RightArm": "R UpperArm",
        "LeftUpLeg": "L Thigh",
        "RightUpLeg": "R Thigh",
    }
    for old_suffix, new_suffix in _BONE_RENAME_MAP.items():
        if name.endswith(old_suffix):
            return name[: -len(old_suffix)] + new_suffix
    return name


def _conjugate_world_bind(m: List[float]) -> List[float]:
    """Apply S conjugation to world bind matrix: wb' = S·wb·S, S = diag(1,1,-1).

    **[2026-09-28] RH(source)→LH(engine) is a reflection (det = -1): S keeps
    X/Y and negates Z.**  The old Ry180 ``R = diag(-1,1,-1)`` also negated X
    (a 180° rotation), which mirrored every generated rig left/right relative
    to the KB originals (``l=+x``). See the pipeline contract "RH→LH handedness 修正".

    4x4 row-major, translation at [3,7,11]:
      - translation: (tx, ty, tz) → (tx, ty, -tz)
      - rotation: 3x3 similarity S_3x3 · M · S_3x3 (S_3x3 = diag(1,1,-1)):
          elements with exactly one index equal to 2 are negated:
          R'_02=-R_02, R'_12=-R_12, R'_20=-R_20, R'_21=-R_21;
          R_00,R_01,R_10,R_11,R_22 unchanged.
    """
    # m[0..2] = Row 0 rotation, m[3] = Tx
    # m[4..6] = Row 1 rotation, m[7] = Ty
    # m[8..10] = Row 2 rotation, m[11] = Tz
    return [
         m[0],   m[1],  -m[2],   m[3],   # Row 0: ( R_00,  R_01, -R_02,  Tx)
         m[4],   m[5],  -m[6],   m[7],   # Row 1: ( R_10,  R_11, -R_12,  Ty)
        -m[8],  -m[9],   m[10], -m[11],  # Row 2: (-R_20, -R_21,  R_22, -Tz)
         0.0,    0.0,    0.0,    1.0,    # Row 3: unchanged
    ]


def skeleton_to_bone_list(skeleton: FBXSkeleton, game_scale: float = 1.0) -> List[dict]:
    """Convert FBXSkeleton to bma_writer-compatible bone list.

    **Ry180 Conjugation Convention (2026-07-30)**:
    World bind matrix is first conjugated: wb' = R·wb·R, then bind = inv(wb').
    This ensures bind and BSA locals are in the same Ry180-conjugated space,
    eliminating the commutator error between vertex Ry180 and animation
    transforms.

    See ``the research notes`` for numerical evidence
    (synthetic: 1.162 units error; deployed: 0.365 units foot collapse).

    Engine reads both vertex data and bind matrices
 RAW — it does NOT perform any coordinate
    axis conversion.
    """
    bones = []
    for bi, bone in enumerate(skeleton.bones):
        mat = Matrix4(bone.bind_matrix_world)

        # mat._m stores the FBX world bind matrix in standard row-major (T at col 3):
        #   Row 0: m[0]=R_00, m[1]=R_01, m[2]=R_02, m[3]=Tx
        #   Row 1: m[4]=R_10, m[5]=R_11, m[6]=R_12, m[7]=Ty
        #   Row 2: m[8]=R_20, m[9]=R_21, m[10]=R_22, m[11]=Tz
        #   (m[12..15] = 0,0,0,1)
        m = mat._m

        # Step 1: Conjugate wb by S: wb' = S·wb·S, S = diag(1,1,-1) (RH→LH mirror)
        # This puts the world bind matrix in the same space as the
        # S-conjugated BSA data. See the pipeline contract "RH→LH handedness 修正".
        cm = _conjugate_world_bind(m)

        # Step 2: bind = inv(wb') using row-vector convention
        # bind translation = -(R_wb' · T_wb') = row-vector convention
        #   -(R_wb'_col_i dot T_wb')  where R_wb'_col_i = (cm[i], cm[4+i], cm[8+i])
        #   (column-dots of the rotation block — NOT row-dots. Row-dots was the
        #    07-29 bug: it computed -(A·T) instead of -(A^T·T). Rotation block
        #    stays as rows (untransposed) — correct for orthonormal rotation.)
        itx = -(cm[0]*cm[3] + cm[4]*cm[7] + cm[8]*cm[11])
        ity = -(cm[1]*cm[3] + cm[5]*cm[7] + cm[9]*cm[11])
        itz = -(cm[2]*cm[3] + cm[6]*cm[7] + cm[10]*cm[11])

        # bind' = [R_wb' | -(R_wb'·T_wb'); 0|1]
        # T-pose: palette = bind' × world_anim' = R·I·R = I ✓
        bind_mat = [
            cm[0],  cm[1],  cm[2],   0.0,               # R_wb' Row 0
            cm[4],  cm[5],  cm[6],   0.0,               # R_wb' Row 1
            cm[8],  cm[9],  cm[10],  0.0,               # R_wb' Row 2
            itx / game_scale, ity / game_scale, itz / game_scale, 1.0,
        ]

        # Bone bounding data — S conjugation (x,y,-z) + convert to game units
        # bone.head/tail are translations; after S conjugation they become
        # (tx, ty, -tz) just like the translation part of the conjugated bind.
        head = [bone.head[0] / game_scale, bone.head[1] / game_scale,
                -bone.head[2] / game_scale]
        tail = [bone.tail[0] / game_scale, bone.tail[1] / game_scale,
                -bone.tail[2] / game_scale]
        axis_len = math.sqrt(sum((a - b) ** 2 for a, b in zip(head, tail)))
        bs_center = [(a + b) * 0.5 for a, b in zip(head, tail)]
        bs_range = axis_len * 0.5 + 2.0

        bones.append({
            "name": bone.name,
            "parent": bone.parent_idx,
            "v_start": head,
            "v_end": tail,
            "bs_center": bs_center,
            "bs_range": bs_range,
            "flags": 0,  # _patch_bone_flags will set these
            "matrix": bind_mat,
        })

    return bones


def _classify_texture_kind(name: str) -> str:
    """Classify a texture basename → one legacy kind string.

    Kept for callers that only need the historical single-kind answer
    (``diffuse`` / ``specular`` / ``normal`` / ``roughness`` / ``metallic`` /
    ``emissive`` / ``occlusion`` / ``env`` / ``''``).  New code should use
    :func:`material_plan.classify_filename`, which returns **all** roles a
    packed map carries (e.g. ``_ORM`` → roughness+metallic+occlusion).

    Keyword rules:
      - ``_diffuse`` / ``_diff`` / ``diffuse`` / ``basecolor`` → diffuse
      - ``_specular`` / ``_spec`` / ``_mask_spec`` → specular
      - ``_normal`` / ``_norm`` / ``_nrm`` / ``_bump`` → normal
      - ``_roughness`` / ``_metallic`` → those channels
      - ``_emissive`` / ``_emis`` / ``_glow`` / ``_lumi`` → emissive
      - ``_ao`` / ``occlusion`` → occlusion
      - ``cubenv_*`` / ``cube_*`` / ``*cubemap*`` → env
      - anything else → ``''`` (unrecognized; caller may fall back to diffuse)
    """
    roles = mp.classify_filename(name)
    for kind in ("env", "emissive", "normal", "specular", "diffuse",
                 "roughness", "metallic", "occlusion"):
        if kind in roles:
            return kind
    return ''


def _classify_texture_roles(name: str) -> Tuple[str, ...]:
    """All roles a texture basename carries (packed maps → several)."""
    return mp.classify_filename(name)


def _collect_texture_nodes(root_elem: FBXElem) -> List[dict]:
    """Walk the raw FBX ``Objects`` section and collect texture metadata.

    Returns a list of dicts ``{"name": basename, "kind": str, "content": bytes|None}``.

    Mixamo FBX stores the embedded PNG binary on the **Video** node (whose
    ``RelativeFilename`` basename matches the Texture ``FileName`` basename),
    NOT directly on the Texture node.  Some exporters put ``Content`` directly
    on the Texture node.  Both forms are collected and matched by basename.
    Normal maps are kept with ``kind='normal'`` so the caller can skip them.
    """
    entries: Dict[str, dict] = {}
    if root_elem is None:
        return []
    objs_elem = elem_find_first(root_elem, b'Objects')
    if objs_elem is None:
        return []

    def _basename_of(raw: bytes) -> str:
        return os.path.basename(raw.decode('utf-8', errors='replace'))

    # Pass 1: Texture nodes → FileName basename (+ optional direct Content)
    for obj in objs_elem.elems:
        if obj.id != b'Texture':
            continue
        filename_elem = elem_find_first(obj, b'FileName')
        if not (filename_elem and filename_elem.props
                and isinstance(filename_elem.props[0], bytes)):
            continue
        name = _basename_of(filename_elem.props[0])
        entry = entries.setdefault(name, {
            "name": name, "kind": _classify_texture_kind(name), "content": None,
        })
        content_elem = elem_find_first(obj, b'Content')
        if content_elem and content_elem.props and isinstance(content_elem.props[0], bytes):
            entry["content"] = content_elem.props[0]

    # Pass 2: Video nodes → RelativeFilename basename + Content (PNG bytes)
    for obj in objs_elem.elems:
        if obj.id != b'Video':
            continue
        content_elem = elem_find_first(obj, b'Content')
        if not (content_elem and content_elem.props
                and isinstance(content_elem.props[0], bytes)):
            continue
        name = ""
        rel_elem = elem_find_first(obj, b'RelativeFilename')
        if rel_elem and rel_elem.props and isinstance(rel_elem.props[0], bytes):
            name = _basename_of(rel_elem.props[0])
        if not name:
            fn_elem = elem_find_first(obj, b'FileName')
            if fn_elem and fn_elem.props and isinstance(fn_elem.props[0], bytes):
                name = _basename_of(fn_elem.props[0])
        if not name:
            continue
        entry = entries.setdefault(name, {
            "name": name, "kind": _classify_texture_kind(name), "content": None,
        })
        if entry["content"] is None:
            entry["content"] = content_elem.props[0]

    return list(entries.values())


def _synthesize_spec_mask_rgba(base_bytes, rough_bytes, metal_bytes,
                               max_dim: int = 1024,
                               rough_channel: int = 0, metal_channel: int = 0):
    """Synthesize a `texSpecular` mask RGBA from PBR maps (or neutral constant).

    Evidence/mapping: the design notes —
    ``spec.rgb = lerp(0.04, base_color, metallic)``, ``spec.a = 1 - roughness``.
    No PBR maps -> neutral constant (rgb=0.04, a=0.3).  Returns
    ``(w, h, rgba_bytes)`` (top-down RGBA) or ``None`` if nothing to build.
    """
    import io
    try:
        import numpy as _np
        from PIL import Image
    except Exception:
        return None

    def _open(content):
        if not content:
            return None
        try:
            return Image.open(io.BytesIO(content))
        except Exception:
            return None

    base = _open(base_bytes)
    rough = _open(rough_bytes)
    metal = _open(metal_bytes)
    src = base or rough or metal
    if src is None:
        return None
    size = min(int(max_dim), max(src.width, src.height))
    if size < 1:
        return None

    def _rgba(img):
        if img is None:
            return None
        img = img.convert("RGBA")
        if img.size != (size, size):
            img = img.resize((size, size), Image.LANCZOS)
        return _np.asarray(img, dtype=_np.float64) / 255.0

    b = _rgba(base)
    r = _rgba(rough)
    m = _rgba(metal)
    if b is None:
        b = _np.zeros((size, size, 4), dtype=_np.float64)
    rr = ((r[..., rough_channel:rough_channel + 1] if r is not None
           else _np.full((size, size, 1), 0.5)))
    mm = ((m[..., metal_channel:metal_channel + 1] if m is not None
           else _np.zeros((size, size, 1))))
    if r is None and rough_channel:
        rr = _np.full((size, size, 1), 0.5)
    if m is None and metal_channel:
        mm = _np.zeros((size, size, 1))
    f0 = 0.04 * (1.0 - mm) + b[..., :3] * mm
    gloss = 1.0 - rr
    if r is None:
        gloss = _np.full((size, size, 1), 0.3)   # neutral fallback
    rgba = _np.clip(_np.concatenate([f0, gloss], axis=-1), 0.0, 1.0)
    return size, size, (rgba * 255.0 + 0.5).astype(_np.uint8).tobytes()


def _conn_int(v) -> int:
    """Connection endpoint as int. FBX ids arrive as int/np.integer; never None."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _extract_fbx_textures_per_mat(root_elem: FBXElem, mat_uid: int,
                                  stem: str) -> dict:
    """Texture set for ONE FBX material, keyed by its object uid.

    Runs alongside ``_extract_fbx_textures`` (the global, first-match-wins
    collector). That one loses the material association — with several
    materials in the file every one of them got the same diffuse — so this
    walk follows the real links instead:

        OP  Texture:T  -> Material:M   prop = DiffuseColor | SpecularFactor
        OO  Video:V    -> Texture:T                      (embedded PNG bytes)

    ``stem`` is the output basename for this material's DDS files, so each
    material gets its own file instead of all of them overwriting one.
    Returns the same dict shape as ``_extract_fbx_textures``.
    """
    objs_elem = elem_find_first(root_elem, b'Objects')
    conns_elem = elem_find_first(root_elem, b'Connections')
    if objs_elem is None or conns_elem is None:
        return _empty_tex_set(stem)

    objs: Dict[int, FBXElem] = {}
    for obj in objs_elem.elems:
        if obj.props:
            uid = _conn_int(obj.props[0])
            if uid:
                objs[uid] = obj

    def _name(e: FBXElem) -> str:
        n = elem_find_first(e, b'Name')
        return n.props[0].decode('utf-8', errors='replace') if (n and n.props) else ''

    def _texture_of(tex_uid: int) -> Optional[bytes]:
        """Embedded image bytes for a Texture, via its Video child.

        FBX OO connections are src=child, dst=parent, and the export writes
        `Video -> Texture`, so the Video is the SOURCE and the Texture the
        destination. Testing `src == tex_uid` finds nothing and silently yields
        "no embedded texture content" for every material.
        """
        for c in conns_elem.elems:
            if len(c.props) < 3:
                continue
            if _conn_int(c.props[2]) != tex_uid:
                continue
            src = _conn_int(c.props[1])
            if src in objs and objs[src].id == b'Video':
                ce = elem_find_first(objs[src], b'Content')
                if ce and ce.props and isinstance(ce.props[0], bytes):
                    return ce.props[0]
        return None

    def _basename_of(t: FBXElem) -> str:
        fe = elem_find_first(t, b'FileName')
        if fe and fe.props and isinstance(fe.props[0], bytes):
            return os.path.basename(fe.props[0].decode('utf-8', errors='replace'))
        return ''

    found: Dict[str, Tuple[str, Optional[bytes]]] = {}
    found_prio: Dict[str, int] = {}
    pbr_content: Dict[str, Optional[bytes]] = {}
    for c in conns_elem.elems:
        if len(c.props) < 3:
            continue
        p0 = elem_prop_first(c)
        ctype = "OO" if (isinstance(p0, str) and p0 == "OO") or \
                        (isinstance(p0, bytes) and p0 == b"OO") else "OP"
        if ctype != "OP":
            continue
        src = _conn_int(c.props[1])
        dst = _conn_int(c.props[2])
        prop = c.props[3] if len(c.props) >= 4 else b''
        if dst != mat_uid or src not in objs:
            continue
        if objs[src].id != b'Texture':
            continue
        prop_s = prop.decode('utf-8', errors='replace') if isinstance(prop, bytes) else str(prop)
        base = _basename_of(objs[src])
        if not base:
            continue
        content = _texture_of(src)
        # 1) Source-format binding wins (DiffuseColor / NormalMap / Bump …).
        role = mp.classify_fbx_property(prop_s)
        roles: Tuple[str, ...]
        if role is not None:
            roles = (role,)
        else:
            # 2) Filename keywords; a packed map (_ORM …) yields several roles.
            roles = _classify_texture_roles(base)
        if not roles:
            roles = ('diffuse',)   # first unrecognized texture = albedo
        for r in roles:
            if r in mp.UNEXPRESSIBLE_ROLES:
                pbr_content.setdefault(r, content)
                continue
            if r == 'env':
                continue
            # NormalMap beats Bump when a material binds both (Bump is a height
            # map in most exporters; NormalMap is the tangent-space normal).
            _prio = 0
            if r == mp.ROLE_NORMAL:
                _prio = 2 if prop_s.strip().lower() == 'normalmap' else 1
            if r in found and _prio <= found_prio.get(r, 0):
                continue
            found[r] = (base, content)
            found_prio[r] = _prio

    tset = _build_tex_set(stem, found)
    tset["content_rough"] = pbr_content.get(mp.ROLE_ROUGHNESS)
    tset["content_metal"] = pbr_content.get(mp.ROLE_METALLIC)
    tset["content_ao"] = pbr_content.get(mp.ROLE_AO)
    return _mark_pbr_roles(tset)


def _build_tex_set(stem: str,
                   found: Dict[str, Tuple[str, Optional[bytes]]]) -> dict:
    """Turn ``{role: (src_basename, content)}`` into the converter's tex-set dict.

    Output naming is the project convention:
    ``<stem>_diff.dds`` / ``<stem>_norm.dds`` / ``<stem>_mask_spec.dds`` /
    ``<stem>_emis.dds``.  ``roles`` is the authoritative role→filename map used
    by ``material_plan.resolve_plan``; the legacy flat keys are kept for the
    existing export/read-back code paths.
    """
    suffixes = {
        mp.ROLE_ALBEDO: "_diff.dds",
        mp.ROLE_NORMAL: "_norm.dds",
        mp.ROLE_SPECULAR: "_mask_spec.dds",
        mp.ROLE_EMISSIVE: "_emis.dds",
        mp.ROLE_ENVMASK: "_envmask.dds",
    }
    roles: Dict[str, str] = {}
    out: Dict[str, Any] = {}
    for role, suffix in suffixes.items():
        src, content = found.get(role, ("", None))
        key = {mp.ROLE_ALBEDO: "diffuse", mp.ROLE_NORMAL: "normal",
               mp.ROLE_SPECULAR: "specular",
               mp.ROLE_EMISSIVE: "emissive",
               mp.ROLE_ENVMASK: "envmask"}[role]
        out["src_" + key] = src or ""
        out["content_" + key] = content
        if src:
            roles[role] = (f"{stem}{suffix}" if stem
                           else os.path.splitext(src)[0] + ".dds")
    # Albedo keeps its historical unconditional <stem>_diff.dds name even when
    # the FBX embeds no diffuse content (the engine then samples the default).
    if stem:
        roles[mp.ROLE_ALBEDO] = f"{stem}_diff.dds"
    out.update({
        "name": roles.get(mp.ROLE_ALBEDO, ""),
        "diffuse": roles.get(mp.ROLE_ALBEDO, ""),
        "normal": roles.get(mp.ROLE_NORMAL, ""),
        "specular": roles.get(mp.ROLE_SPECULAR, ""),
        "emissive": roles.get(mp.ROLE_EMISSIVE, ""),
        "envmask": roles.get(mp.ROLE_ENVMASK, ""),
        "env": "cubenv_glass.dds",
        "roles": roles,
        "content_rough": None,
        "content_metal": None,
        "content_ao": None,
    })
    return out


def _empty_tex_set(stem: str) -> dict:
    out = _build_tex_set(stem, {})
    return out


def _mark_pbr_roles(tset: dict) -> dict:
    """Mark roughness/metallic/AO **presence** on the role map.

    ``_build_tex_set`` only names roles that have an output texture; the "M"
    class never does (no family has a slot), yet ``material_plan`` must still
    see that the source provided them so it can report them as dropped.  An
    empty-string value means \"present in the source, no output name\".
    """
    roles = tset.setdefault("roles", {})
    for _role, _key in ((mp.ROLE_ROUGHNESS, "content_rough"),
                        (mp.ROLE_METALLIC, "content_metal"),
                        (mp.ROLE_AO, "content_ao")):
        if tset.get(_key) is not None:
            roles.setdefault(_role, "")
    return tset


def _spec_mask_name(tset: dict, model_base: str, index: int) -> str:
    """``<stem>_mask_spec.dds`` for a synthesized mask (same convention as export)."""
    diff = tset.get("diffuse") or ""
    base = os.path.splitext(os.path.basename(diff))[0] if diff else ""
    if base.lower().endswith("_diff"):
        base = base[:-5]
    if not base:
        base = f"{model_base}_m{index}" if index else model_base
    return (base + "_mask_spec.dds") if base else "mask_spec.dds"


def _prune_unkept_textures(tset: dict, plan: "mp.MaterialPlan") -> dict:
    """Drop output names for roles the chosen family cannot bind.

    Without this the converter writes DDS files that no material references
    (e.g. ``<model>_mask_spec.dds`` when a normal map won the D+N slot).  The
    loss is already reported by ``plan.report()``; this only avoids dead files.
    """
    if not plan.kept:
        return tset            # exact round-trip: keep whatever the glb had
    _key = {mp.ROLE_ALBEDO: "diffuse", mp.ROLE_NORMAL: "normal",
            mp.ROLE_SPECULAR: "specular", mp.ROLE_EMISSIVE: "emissive",
            mp.ROLE_ENVMASK: "envmask"}
    for role, key in _key.items():
        if role not in plan.kept:
            tset[key] = ""
            tset.get("roles", {}).pop(role, None)
    return tset


def _plan_block(plan: "mp.MaterialPlan") -> bytes:
    """One material block for a resolved plan (family + 57B header + flags)."""
    if plan.shader_params_hex:
        try:
            base = bytes.fromhex(plan.shader_params_hex)
        except (TypeError, ValueError):
            base = b""
        if len(base) == 57:
            # Exact round-trip: keep the original cull/blend/alpharef DWORDs
            # verbatim (they already encode single/double-sided).
            return build_family_block(plan.family, plan.tex, plan.values, base)
    base = (_DEFAULT_SHADER_PARAMS if plan.family.startswith("k_specularenv")
            else _DEFAULT_KDiffuse_PARAMS)
    return build_family_block(plan.family, plan.tex, plan.values,
                              set_two_sided(base, plan.two_sided))


def _fbx_two_sided(root_elem: FBXElem, uid: Optional[int] = None) -> Optional[bool]:
    """Read ``Properties70`` ``DoubleSided``/``TwoSided`` from Material/Model.

    Returns ``None`` when the source says nothing (the corpus of 13 FBX files
    has no such property — glTF-origin assets carry it instead).  FBX 7.x
    exporters write it as an int property (``P: "DoubleSided", "bool", ...``),
    so ``props[4]`` is the value. Evidence/contract: the material-family contract
    .
    """
    objs = elem_find_first(root_elem, b'Objects')
    if not objs:
        return None
    for o in objs.elems:
        if o.id not in (b'Material', b'Model'):
            continue
        if uid is not None and elem_prop_first(o) != uid:
            continue
        p70 = elem_find_first(o, b'Properties70')
        if not p70:
            continue
        for p in p70.elems:
            if len(p.props) < 5:
                continue
            name = p.props[0]
            name_s = (name.decode('utf-8', errors='replace')
                      if isinstance(name, bytes) else str(name))
            if name_s.strip().lower() not in ('doublesided', 'twosided', 'two_sided'):
                continue
            val = p.props[4]
            try:
                return bool(int(val))
            except (TypeError, ValueError):
                return bool(val)
    return None


def _extract_fbx_textures(root_elem: FBXElem, model_base: str = "",
                          spec_by_default: bool = True) -> dict:
    """Extract texture roles + embedded image content from the raw FBX tree.

    Walks the raw FBX ``Objects`` section (from ``fbx_parse``), NOT the
    reader's ``_objects_by_uuid`` — ufbx mode has an EMPTY object map, which
    used to make the default path fall back to ``model_base`` instead of the
    real texture names (R5 fix, 2026-07-31).

    Returns the same shape as :func:`_build_tex_set`:
      ``roles`` (role → output .dds), the legacy flat keys
      (``diffuse``/``normal``/``specular``/``emissive``/``env``), ``src_*``
      provenance names and ``content_*`` embedded bytes.

    Game convention (``model_base`` = BMA output stem, NOT the FBX stem):
      - diffuse:  <model_base>_diff.dds
      - normal:   <model_base>_norm.dds   (only when the FBX provides one)
      - specular: <model_base>_mask_spec.dds (only when the FBX provides one)
      - emissive: <model_base>_emis.dds
      - env:      cubenv_glass.dds (used only by the env families)

    ``spec_by_default`` is **deprecated and ignored**: the old behaviour
    (synthesize a neutral spec mask so the material could ride the double-sided
    k_spec template) is superseded — culling is `+0x20` bit0, not the family
.  Kept for call-site compatibility.
    Never emits "white.dds".
    """
    nodes = _collect_texture_nodes(root_elem)
    found: Dict[str, Tuple[str, Optional[bytes]]] = {}
    for n in nodes:
        name = n["name"]
        content = n.get("content")
        roles = _classify_texture_roles(name)
        if not roles:
            roles = ('diffuse',)   # first unrecognized texture = albedo
        for r in roles:
            if r in mp.UNEXPRESSIBLE_ROLES:
                found.setdefault(r, (name, content))
                continue
            if r == 'env':
                continue
            found.setdefault(r, (name, content))

    tset = _build_tex_set(model_base, found)
    tset["content_rough"] = found.get(mp.ROLE_ROUGHNESS, ("", None))[1]
    tset["content_metal"] = found.get(mp.ROLE_METALLIC, ("", None))[1]
    tset["content_ao"] = found.get(mp.ROLE_AO, ("", None))[1]
    return _mark_pbr_roles(tset)


# 游戏纹理规格上限（DDS 降采样到该尺寸；DXT1 为纯 Python 块编码，过大源会爆慢）。
_TEX_MAX_DIM = 1024


def _bgra_bytes_to_pixels(w: int, h: int, bgra: bytes) -> List[Tuple[int, int, int]]:
    """Convert BGRA bytes (png2dds) → list of (r,g,b) tuples (dds_dxt1_compress)."""
    pixels: List[Tuple[int, int, int]] = []
    for y in range(h):
        row = y * w
        for x in range(w):
            off = (row + x) * 4
            pixels.append((bgra[off + 2], bgra[off + 1], bgra[off]))
    return pixels


def _write_dxt1_dds_from_png(png_bytes: bytes, dst_path: str) -> Tuple[int, int]:
    """Embedded PNG/JPEG bytes → DXT1 DDS with mip chain, written to ``dst_path``.

    Chain: PNG → png2dds.read_png_bytes (BGRA) →
    dds_dxt1_compress build_mipmaps + write_dxt1_dds (DXT1 + mips).
    Returns ``(w, h)``.

    JPEG (from FBX embedded Video Content) 不支持 png2dds 的纯 stdlib PNG 解码，
    回退 Pillow 解码为 BGRA（不改变 PNG 纯 stdlib 主路径，见 2026-08-27 留痕）。
    """
    from dds_dxt1_compress import build_mipmaps, write_dxt1_dds
    try:
        from png2dds import read_png_bytes   # PNG 纯 stdlib 主路径
        w, h, bgra = read_png_bytes(png_bytes)
    except (ValueError, ModuleNotFoundError):
        # JPEG / 其它格式 → Pillow 兜底（BGRA, 8-bit, numpy 向量化），并降采样
        # 到游戏合理尺寸（DXT1 纯 Python 块编码，8K 源会爆慢且远超游戏纹理规格）。
        try:
            from PIL import Image
            import io as _io
            import numpy as _np
            img = Image.open(_io.BytesIO(png_bytes)).convert("RGBA")
            if max(img.size) > _TEX_MAX_DIM:
                img.thumbnail((_TEX_MAX_DIM, _TEX_MAX_DIM), Image.LANCZOS)
            w, h = img.size
            rgba = _np.asarray(img, dtype=_np.uint8)   # (h,w,4) RGBA
            bgra = rgba[:, :, [2, 1, 0, 3]].ravel().tobytes()   # BGRA
        except Exception as e:
            raise ValueError(f"Unsupported embedded texture format: {e}")
    pixels = _bgra_bytes_to_pixels(w, h, bgra)
    levels = build_mipmaps(w, h, pixels)
    data = write_dxt1_dds(levels, dst_path)
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(data)
    return w, h


def _write_dxt5_dds_from_image(img_bytes: bytes, dst_path: str) -> Tuple[int, int]:
    """Embedded PNG/JPEG bytes → DXT5 DDS with mip chain (normal maps).

    Normal maps keep their RGB; DXT5 also preserves any alpha (some sources
    pack height/gloss there).  Same decoder path as ``_write_dxt1_dds_from_png``
    (pure-stdlib PNG first, Pillow fallback) but written as BC3.
    """
    from dds_dxt1_compress import build_mipmaps_rgba_bytes, write_dxt5_dds
    try:
        from png2dds import read_png_bytes
        w, h, bgra = read_png_bytes(img_bytes)
        rgba = bytearray(len(bgra))
        rgba[0::4] = bgra[2::4]
        rgba[1::4] = bgra[1::4]
        rgba[2::4] = bgra[0::4]
        rgba[3::4] = bgra[3::4]
        rgba = bytes(rgba)
    except (ValueError, ModuleNotFoundError):
        try:
            from PIL import Image
            import io as _io
            import numpy as _np
            img = Image.open(_io.BytesIO(img_bytes)).convert("RGBA")
            if max(img.size) > _TEX_MAX_DIM:
                img.thumbnail((_TEX_MAX_DIM, _TEX_MAX_DIM), Image.LANCZOS)
            w, h = img.size
            rgba = _np.asarray(img, dtype=_np.uint8).tobytes()
        except Exception as e:
            raise ValueError(f"Unsupported embedded texture format: {e}")
    data = write_dxt5_dds(build_mipmaps_rgba_bytes(w, h, rgba))
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(data)
    return w, h


def export_embedded_textures(textures: dict, out_dir: str, model_base: str,
                             env_top: int = 166, env_bottom: int = 89,
                             want_env: Optional[bool] = None) -> List[str]:
    """Export embedded source images to DDS in *out_dir* (the BMA directory).

    Roles:
      - albedo   → ``<model>_diff.dds``      (DXT1 + mip chain)
      - normal   → ``<model>_norm.dds``      (DXT5, RGB preserved)
      - specular → ``<model>_mask_spec.dds`` (DXT1; or DXT5 when synthesized,
                    because the gloss lives in alpha)
      - emissive → ``<model>_emis.dds``      (DXT1)
      - env      → neutral cubemap ``<model>_env.dds`` — only when the selected
                   family actually has a ``texEnv`` slot (``want_env``).
    Returns the list of written paths.
    """
    from make_cubemap import build_cubemap

    content_diffuse = textures.get("content_diffuse")
    content_normal = textures.get("content_normal")
    content_specular = textures.get("content_specular")
    content_emissive = textures.get("content_emissive")
    content_envmask = textures.get("content_envmask")
    specular_rgba = textures.get("specular_rgba")
    if not (content_diffuse or content_normal or content_specular
            or content_emissive or content_envmask or specular_rgba):
        print("[info] No embedded texture content in FBX — skipping DDS export")
        return []

    os.makedirs(out_dir, exist_ok=True)
    written: List[str] = []

    if content_diffuse and textures.get("diffuse"):
        dst = os.path.join(out_dir, textures["diffuse"])
        w, h = _write_dxt1_dds_from_png(content_diffuse, dst)
        print(f"[info] Exported diffuse: {dst} ({w}x{h})")
        written.append(dst)

    if content_normal and textures.get("normal"):
        dst = os.path.join(out_dir, textures["normal"])
        try:
            w, h = _write_dxt5_dds_from_image(content_normal, dst)
            print(f"[info] Exported normal: {dst} ({w}x{h}, DXT5)")
            written.append(dst)
        except ValueError as e:
            print(f"[warn] normal map not exported ({e}) — the material will "
                  f"reference a missing texture; use --pbr-policy spec to drop "
                  f"the normal role instead")

    if content_emissive and textures.get("emissive"):
        dst = os.path.join(out_dir, textures["emissive"])
        w, h = _write_dxt1_dds_from_png(content_emissive, dst)
        print(f"[info] Exported emissive: {dst} ({w}x{h})")
        written.append(dst)

    if content_envmask and textures.get("envmask"):
        dst = os.path.join(out_dir, textures["envmask"])
        w, h = _write_dxt1_dds_from_png(content_envmask, dst)
        print(f"[info] Exported env mask: {dst} ({w}x{h})")
        written.append(dst)

    if content_specular and textures.get("specular"):
        dst = os.path.join(out_dir, textures["specular"])
        w, h = _write_dxt1_dds_from_png(content_specular, dst)
        print(f"[info] Exported specular: {dst} ({w}x{h})")
        written.append(dst)
    elif specular_rgba and textures.get("specular"):
        # Synthesized mask (PBR/neutral) -> DXT5 (alpha = gloss).
        from dds_dxt1_compress import build_mipmaps_rgba_bytes, write_dxt5_dds
        w, h, rgba = specular_rgba
        dst = os.path.join(out_dir, textures["specular"])
        data = write_dxt5_dds(build_mipmaps_rgba_bytes(w, h, rgba))
        with open(dst, "wb") as f:
            f.write(data)
        print(f"[info] Exported specular (synthesized, DXT5): {dst} ({w}x{h})")
        written.append(dst)

    # Neutral env cubemap — only for materials that actually bind texEnv.
    if want_env is None:
        want_env = bool(textures.get("specular"))
    if want_env:
        diff = textures.get("diffuse", "") or ""
        env_base = os.path.splitext(diff)[0]
        for suffix in ('_diff',):
            if env_base.lower().endswith(suffix):
                env_base = env_base[:-len(suffix)]
                break
        if not env_base:
            env_base = model_base
        env_name = env_base + "_env.dds"
        env_dst = os.path.join(out_dir, env_name)
        env_data = build_cubemap(64, env_top, env_bottom)
        with open(env_dst, "wb") as f:
            f.write(env_data)
        print(f"[info] Exported env cubemap: {env_dst} ({len(env_data)} bytes)")
        written.append(env_dst)
    else:
        print("[info] env: using the material's cubemap reference as-is "
              "(no generated <model>_env.dds; pass --tex-env to generate one)")
    return written


def compute_mainscale(positions: List[Tuple[float, float, float]]) -> float:
    """Auto-compute mainscale from vertex bounds."""
    max_coord = 0.0
    for p in positions:
        for c in p:
            if abs(c) > max_coord:
                max_coord = abs(c)
    if max_coord == 0.0:
        return 15000.0
    scale = max_coord * 2.0 if max_coord > 0 else 15000.0
    if scale < 10.0 or scale > 50000.0:
        scale = 15000.0
    return scale


def add_dummy_bones(bones: list, vertices: list, dummy_count: int = 3) -> list:
    """Prepend dummy identity bones and shift all indices.

    The engine's palette computation inherits slot assignments
    from parent bones.  A root bone with parent=-1 reads local_410[-1] = stack
    garbage (commonly 0x3F800000 = float 1.0f), which crashes Pass 3.
    Therefore dummy bones MUST form a complete parent chain and the original
    skeleton root becomes a child of the last dummy.
    """
    dummy_bones = [
        {"name": "Scene Root", "parent": -1,
         "v_start": [0,0,0], "v_end": [0,0,0],
         "bs_center": [0,0,0], "bs_range": 0.0,
         "flags": 0,
         "matrix": [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]},
        {"name": "rootdummy", "parent": 0,
         "v_start": [0,0,0], "v_end": [0,0,0],
         "bs_center": [0,0,0], "bs_range": 0.0,
         "flags": 0,
         "matrix": [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]},
        # bone01: engine checks for exact name "bone01" (the engine routine,
        # the game executable.c:2521215) and sets this[2] = bone index (root pelvis).
        # Our old name "dummy01" was causing the engine to miss this match.
        {"name": "bone01", "parent": 1,
         "v_start": [0,0,0], "v_end": [0,0,0],
         "bs_center": [0,0,0], "bs_range": 0.0,
         "flags": 0,
         "matrix": [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]},
    ][:dummy_count]

    # Shift existing bone parent indices, then fix root to be child of last dummy
    for b in bones:
        if b["parent"] >= 0:
            b["parent"] += dummy_count
        else:
            # Original skeleton root → becomes child of the last dummy bone
            b["parent"] = dummy_count - 1

    # Shift vertex bone indices
    for v in vertices:
        v["bones"] = [b + dummy_count if b != 255 else 255 for b in v["bones"]]

    return dummy_bones + bones


def weld_mesh(mesh: FBXMeshData, skin: FBXSkinData) -> None:
    """Merge duplicate vertices with identical attributes.

    Merge key: ``(position, uv, normal, bones[4], weights_dword)`` exact tuple
    equality. UV seams (different UVs) keep vertices split automatically.
    All-identical vertices are merged — rendering result is pixel-identical.

    The operation is applied in-place to both ``mesh`` and ``skin`` data:
    - ``mesh.positions``, ``mesh.normals``, ``mesh.uvs``, ``mesh.faces``
    - ``skin.bone_indices``, ``skin.weights_dword``

    Order: first occurrence order (dict insertion order, deterministic,
    PYTHONHASHSEED independent).

    **2026-08-27 fragment/mat_id 分块保留**: ``skin.mat_ids`` (when non-empty
    and length-matching) is welded alongside.  The merge key stays
    ``(pos, uv, nrm, bones, wgt)`` and does NOT include mat_id — different
    mats are separate vertex streams in the exported GLB, so two identical
    vertices from different mats merge into the first mat (zero-weight /
    zero-render impact; the pipeline contract "fragment/mat_id 分块保留").

    Expected: Maria.fbx 43938 → ~8-10k vertices.
    """
    old_count = len(mesh.positions)
    if old_count == 0:
        return

    has_mat = bool(skin.mat_ids) and len(skin.mat_ids) == old_count

    # Build dedup map: old_index → new_index
    vert_map: Dict[int, int] = {}
    new_positions: List[Tuple[float, float, float]] = []
    new_normals: List[Tuple[float, float, float]] = []
    new_uvs: List[Tuple[float, float]] = []
    new_bone_indices: List[List[int]] = []
    new_weights_dword: List[int] = []
    new_mat_ids: List[int] = []

    # Use dict as ordered set: (pos, uv, normal, bones_tuple, weights_dword) → new_index
    dedup: Dict[Tuple, int] = {}

    for vi in range(old_count):
        pos = mesh.positions[vi]
        uv = mesh.uvs[vi] if vi < len(mesh.uvs) else (0.0, 0.0)
        nrm = mesh.normals[vi] if vi < len(mesh.normals) else (0.0, 1.0, 0.0)
        bones_tup = tuple(skin.bone_indices[vi]) if vi < len(skin.bone_indices) else (255, 255, 255, 255)
        wgt = skin.weights_dword[vi] if vi < len(skin.weights_dword) else 0

        key = (pos, uv, nrm, bones_tup, wgt)
        if key in dedup:
            vert_map[vi] = dedup[key]
        else:
            new_idx = len(new_positions)
            dedup[key] = new_idx
            vert_map[vi] = new_idx
            new_positions.append(pos)
            new_normals.append(nrm)
            new_uvs.append(uv)
            new_bone_indices.append(list(bones_tup))
            new_weights_dword.append(wgt)
            if has_mat:
                new_mat_ids.append(skin.mat_ids[vi])

    # Remap faces
    new_faces = []
    for tri in mesh.faces:
        new_faces.append(tuple(vert_map[vi] for vi in tri))

    # Update in-place
    mesh.positions = new_positions
    mesh.normals = new_normals
    mesh.uvs = new_uvs
    mesh.faces = new_faces
    skin.bone_indices = new_bone_indices
    skin.weights_dword = new_weights_dword
    if has_mat:
        skin.mat_ids = new_mat_ids

    new_count = len(new_positions)
    saved = old_count - new_count
    pct = saved / old_count * 100 if old_count > 0 else 0
    print(f"[info] Welded vertices: {old_count} → {new_count} ({saved} saved, {pct:.1f}%)")


def normalize_winding(mesh) -> None:
    """Normalize triangle winding to the engine front-face convention (in place).

    Engine convention (empirical: 187/187 pristine original game BMAs):
        dot(cross(v1-v0, v2-v0), mean(vertex_normals)) < 0
    i.e. the geometric normal points inward relative to the outward stored normal.

    **[2026-09-28] This runs in SOURCE (art) space, and the source→engine map is
    now the mirror S=diag(1,1,-1) (det=-1), so the dot sign is INVERTED on the way
    out: dot_engine = -dot_source.**  The engine needs dot_engine < 0, so the
    source-space requirement is dot_source > 0.  We flip when the majority of
    source triangles have dot_source < 0.  (Before the 2026-09-28 mirror fix the
    map was the rotation Ry180 (det=+1, sign-preserving) and the criterion was the
    opposite: flip when dot_source > 0.) See the pipeline contract "RH→LH handedness 修正"
    and the winding section.

    **[2026-09-29 retracted attempt]** A render-based "fix" temporarily flipped
    this criterion for fbx_to_bma/glb_to_bma (argument ``flip_when_dot_positive``);
    it made the viewer show the front but made the **game render the face invisible
    (see-through)**.  In-game is authoritative; the attempt was reverted.  The
    viewer's ``front`` camera is the one that disagrees with the engine here — fix
    the viewer convention, not the model. See the design notes.

    AI-generated sources (Trellis/Hunyuan) wind the opposite way; with the
    k_diffuse shader (backface culling) a wrong winding culls the outward surface
    -> the model shows through ("back of head shows face").

    If the majority of source triangles are dot < 0, reverse every triangle's
    winding (a,b,c) -> (a,c,b).  Stored normals / UVs / skin / material are NOT
    touched (lighting stays correct; only the cull-facing orientation changes).
    """
    import numpy as _np
    faces = getattr(mesh, "faces", None)
    if not faces:
        return
    P = _np.asarray(mesh.positions, dtype=_np.float64)
    N = _np.asarray(mesh.normals, dtype=_np.float64)
    F = _np.asarray(faces, dtype=_np.int64).reshape(-1, 3)
    if len(N) != len(P) or len(F) == 0:
        print("[warn] normalize_winding: normals missing/mismatched; winding left as-is")
        return
    # Guard: glb_to_bma fills (0,1,0) per vertex when the GLB has no NORMAL
    # accessor; that placeholder carries no orientation info -> skip.
    if len(N) and _np.allclose(N, (0.0, 1.0, 0.0), atol=1e-6):
        print("[warn] normalize_winding: normals are the (0,1,0) placeholder "
              "(GLB without NORMAL); winding left as-is")
        return
    v0, v1, v2 = P[F[:, 0]], P[F[:, 1]], P[F[:, 2]]
    g = _np.cross(v1 - v0, v2 - v0)
    n = N[F[:, 0]] + N[F[:, 1]] + N[F[:, 2]]
    d = (g * n).sum(1)
    wrong = float((d < 0).mean())
    if wrong > 0.5:
        mesh.faces = [(int(a), int(c), int(b)) for a, b, c in F]
        print(f"[info] Winding normalized to engine convention: flipped {len(F)} "
              f"triangles (dot<0 was {wrong * 100:.1f}%)")
    else:
        print(f"[info] Winding OK (engine convention): dot<0 only {wrong * 100:.1f}%")


def build_alpha_json(interp: FBXInterpreter, mainscale: float,
                      tex_name: str, tex_specular: str, tex_env: str,
                      vfmt: int,
                      skeleton: FBXSkeleton, skin: FBXSkinData, mesh: FBXMeshData,
                      add_dummy_bones_flag: bool = True,
                      game_scale: float = 1.0,
                      vert_mat: Optional[List[int]] = None) -> dict:
    """Build alpha JSON dict from FBX interpreter data.

    Returns a dict matching the format expected by bma_writer.write_bma().

    **2026-08-27 fragment/mat_id 分块保留**: ``vert_mat`` (per-vertex mat_id)
    is written into each vertex's ``"mat"`` field so ``write_bma``/``_greedy_grouping``
    restore per-group mat_id on read-back.  None/absent → vertices carry no
    ``"mat"`` (single-material behaviour, unchanged).
    """
    vert_count = len(mesh.positions)

    # Auto-detect adaptive vs non-adaptive based on game-unit coordinate range.
    # All original game BMAs store vertices at ~1-5 game units, well within the
    # non-adaptive ±127 limit (ps=512 → max_coord ≈ 127).  Only models that stay
    # larger than ±127 after ÷game_scale need adaptive mode.
    max_abs_raw = max(abs(c) for p in mesh.positions for c in p) if mesh.positions else 0.0
    max_abs_game = max_abs_raw / game_scale if game_scale else max_abs_raw
    use_adaptive = True
    unit_label = "game units" if game_scale else "raw cm"
    mode_label = "adaptive" if use_adaptive else "non-adaptive"
    print(f"[info] Model coord range {max_abs_game:.2f} ({unit_label}), {mode_label} mode")

    bones = skeleton_to_bone_list(skeleton, game_scale)

    # Per-vertex data
    vertices = []
    for vi in range(vert_count):
        bones_list = skin.bone_indices[vi] if vi < len(skin.bone_indices) else [255, 255, 255, 255]
        weights = skin.weights_dword[vi] if vi < len(skin.weights_dword) else 0
        v_entry = {
            "bones": bones_list,
            "weights": weights,
        }
        if vert_mat is not None and vi < len(vert_mat):
            v_entry["mat"] = int(vert_mat[vi])
        vertices.append(v_entry)

    # Add dummy bones if requested (for BSA index alignment)
    if add_dummy_bones_flag:
        bones = add_dummy_bones(bones, vertices, dummy_count=3)
        print(f"[info] Added 3 dummy bones (total: {len(bones)})")

    # Default single group (bma_writer's partitioning logic will split if needed)
    groups = [
        {
            "vfmt": vfmt,
            "mat_id": 0,
            "idx_off": 0,
            "idx_sz": len(mesh.faces) * 3,  # 3 indices per triangle
            "vert_off": 0,
            "bones_per_vert": 4,
            "bone_remap": list(range(min(16, len(bones)))) + [255] * (16 - min(16, len(bones))),
        }
    ]

    alpha = {
        "version": 0x40006,
        "flags": (0x20000000 if use_adaptive else 0) | 1,  # skinned; adaptive if coord range >127
        "mainscale": mainscale,
        "bones": bones,
        "vertices": vertices,
        "groups": groups,
        "textures": {
            "diffuse": tex_name,
            "specular": tex_specular,
            "env": tex_env,
        },
        "material_data": "",
        "tail_data": "",
    }
    return alpha


def build_obj_data(mesh: FBXMeshData, flip_v: bool = False,
                   game_scale: float = 1.0) -> ObjData:
    """Build ObjData from FBX mesh data.

    Face indices are 0-based (vi, ti, ni) triplets matching
    the format produced by bms_writer.parse_obj().

    Args:
        mesh: Pre-extracted FBX mesh data.
        flip_v: If True, apply ``v = 1.0 - v`` to all UVs. Debug only —
            both readers (fbx_interpreter._extract_layer_element and
            ufbx_adapter.extract_mesh) already emit game-convention UVs
            (V=0 at the top of the texture), so flipping again would
            double-flip and invert the texture in-game (2026-07-31,
            see the research notes). Default: False.
        game_scale: Divisor applied to vertex positions (default 1.0 = raw FBX cm;
            set to 75 for legacy game-unit scaling; see the design notes).
    """
    obj = ObjData()
    # S = diag(1,1,-1) mirrors the RH source (Mixamo +Z forward) into the LH
    # engine (-Z forward) keeping l=+x.  Positions and normals are transformed;
    # UVs are not affected. See the pipeline contract "RH→LH handedness 修正".
    obj.positions = [
        (x / game_scale, y / game_scale, -z / game_scale)
        for x, y, z in mesh.positions
    ]
    obj.texcoords = mesh.uvs
    obj.normals = [(nx, ny, -nz) for nx, ny, nz in mesh.normals]
    # Apply V-flip if requested (matches bms_writer.parse_obj behavior)
    if flip_v:
        obj.texcoords = [(u, 1.0 - v) for u, v in obj.texcoords]
    # Ensure all arrays match expected lengths
    vert_count = len(obj.positions)
    while len(obj.texcoords) < vert_count:
        obj.texcoords.append((0.0, 0.0))
    while len(obj.normals) < vert_count:
        obj.normals.append((0.0, 1.0, 0.0))
    # Expand FBX (vi1, vi2, vi3) per triangle → 3 (vi, vi, vi) entries,
    # matching the OBJ convention of 1 entry per corner (3 per triangle).
    # write_bma's v[0] index extraction then works correctly for both formats.
    obj.faces = [
        (vi, vi, vi)
        for tri in mesh.faces
        for vi in tri
    ]
    return obj


def verify_data_consistency(obj: ObjData, alpha: dict) -> None:
    """Check that OBJ data and JSON data are consistent."""
    vert_count = len(obj.positions)
    json_vert_count = len(alpha["vertices"])

    if vert_count != json_vert_count:
        print(f"[warning] Position count ({vert_count}) != JSON vertex count ({json_vert_count})")
        if vert_count > json_vert_count:
            # Pad JSON vertices
            for _ in range(vert_count - json_vert_count):
                alpha["vertices"].append({"bones": [255, 255, 255, 255], "weights": 0})
        else:
            # Truncate OBJ arrays
            obj.positions = obj.positions[:json_vert_count]
            obj.texcoords = obj.texcoords[:json_vert_count]
            obj.normals = obj.normals[:json_vert_count]

    # Check that face indices reference valid vertices
    max_vi = max((f[0] for f in obj.faces), default=0)
    if max_vi >= len(obj.positions):
        print(f"[error] Face index {max_vi} >= vertex count {len(obj.positions)}")
        print("       FBX mesh and skin data may be misaligned.")
        sys.exit(1)


# ── Main ────────────────────────────────────────────────────────────

# Shared with npz_to_bsa (single implementation; contract in the pipeline contract
# "FBX up-axis 归一"). 2026-09-19: extracted to fbx_up_axis.py + root-edge fix.
from fbx_up_axis import (
    up_to_y_matrix as _up_to_y_matrix,
    detect_up_axis as _detect_up_axis,
    apply_up_axis as _apply_up_axis,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert FBX directly to KB:CW BMA format (no Blender required)",
    )
    parser.add_argument("input", help="Source FBX file")
    parser.add_argument("output", help="Output BMA file path")

    parser.add_argument("--flip-v", action="store_true", default=False,
                        help="Flip V texture coordinate (debug only; readers "
                             "already emit game-convention UVs with V=0 at top, "
                             "so flipping again would invert the texture. "
                             "Default: False)")
    parser.add_argument("--up-axis", default="auto",
                        choices=("auto", "x", "y", "z"),
                        help="FBX up axis normalization (2026-09-10, Hunyuan "
                             "trigger). auto = geometric detection from the "
                             "skeleton's limb descent (falls back to y for "
                             "static/ambiguous); y = no rotation (Mixamo); "
                             "x/z = rotate that axis to Y before the S "
                             "conjugation. See the pipeline contract 'FBX up-axis 归一'.")
    parser.add_argument("--no-multi-material", action="store_true", default=False,
                        help="Collapse all FBX materials onto one shared diffuse "
                             "(the pre-2026-10-11 behaviour). Default: one material "
                             "block per distinct FBX material, with its own DDS.")
    parser.add_argument("--no-partition", action="store_true", default=False,
                        help="Disable multi-group body-region partitioning.")
    parser.add_argument("--vfmt", type=int, default=None, choices=(3, 7),
                        help="Vertex format: 3 = 24 B/vert, 7 = 32 B/vert with "
                             "UV tangents. Default: auto — 7 when the selected "
                             "material family samples a normal map, else 3 "
                             ".")
    parser.add_argument("--game-scale", type=float, default=75.0,
                        help="Game scale divisor for bind matrix translation "
                             "and vertex positions (default: 75 = FBX cm to game units; "
                             "set to 1 for raw FBX cm debug)")
    parser.add_argument("--add-dummy-bones", action="store_true", default=True,
                        help="Prepend 3 identity dummy bones for BSA index alignment "
                             "(default: True)")
    parser.add_argument("--debug-json", default="",
                        help="Write intermediate JSON to this path for debugging")
    parser.add_argument("--ufbx", action="store_true", default=False,
                        help="DEV-ONLY: use the ufbx reader (fbx_to_json.exe + "
                             "ufbx_adapter) as a cross-check against the pure-python "
                             "fbx_reader (default). gui/ copies drop this flag.")
    parser.add_argument("--tex-specular", default=None,
                        help="Override specular texture name (default: from FBX, "
                             "normalized to <model>_mask_spec.dds)")
    parser.add_argument("--tex-env", default=None,
                        help="Override env cubemap texture name (default: "
                             "cubenv_glass.dds; set to the generated cubemap "
                             "e.g. maria_env.dds for a neutral env map)")
    parser.add_argument("--diffuse-material", action="store_true", default=False,
                        help="【已弃用，仅兼容旧命令行/旧 GUI】等价于 "
                             "--pbr-policy diffuse（只写 k_diffuse）。单/双面与选族"
                             "无关，用 --two-sided。")
    parser.add_argument("--pbr-policy", choices=mp.PBR_POLICIES, default="auto",
                        help="材质族怎么选（intent，不是族名）："
                             "auto（默认）= 按源贴图角色选族，选中族若没有 "
                             "runtime/语料证据则降级并记账；"
                             "normal = 有法线就强制 k_diffuseomnibump（保法线、丢 "
                             "rough/metal）；"
                             "spec = 用 rough/metal 合成 spec mask 走 D+S+V（丢法线）；"
                             "none = 不合成任何贴图，只写源显式角色（旧语义）；"
                             "diffuse = 强制 k_diffuse，其余角色全部计入 loss。"
                             "引擎 22 族里没有任何族能同时装法线和 spec 掩膜。")
    parser.add_argument("--two-sided", choices=mp.TWO_SIDED_MODES, default="auto",
                        help="单/双面：auto（默认）= 按源语义（FBX "
                             "Properties70 DoubleSided/TwoSided），源未声明则单面；"
                             "on/off 强制。写入 57B 头 +0x20 bit0，不换族。")
    parser.add_argument("--env-top", type=int, default=166,
                        help="Generated env cubemap top brightness 0-255 "
                             "(default: 166 ~0.65; brighter = larger)")
    parser.add_argument("--env-bottom", type=int, default=89,
                        help="Generated env cubemap bottom brightness 0-255 "
                             "(default: 89 ~0.35; brighter = larger)")

    # ── 部件嫁接（graft）选项 ───────────────────────────────────────
    parser.add_argument("--graft-json", default=None,
                        help="bma-viewer 导出的 graft JSON：把其中部件（box* 骨 + 网格）"
                             "嫁接到本模型，部件骨写入 BMA 并由源 BSA 驱动。"
                             "部件保留原 DDS（需配合 --part-bma 提供材质块）。")
    parser.add_argument("--part-bma", default=None,
                        help="源 BMA 路径（如 models/bowman.bma），用于复用其材质块"
                             "作为部件材质（k_specularenvspecmask）。与 --graft-json 配合。")
    parser.add_argument("--attach-bone", default=None,
                        help="覆盖挂载父骨：目标骨名（默认按 graft 挂载父骨名自动 "
                             "canonical 匹配 + L/R 镜像换边）。")
    parser.add_argument("--part-offset", nargs=3, type=float, default=None,
                        metavar=("TX", "TY", "TZ"),
                        help="挂载微调平移（游戏单位，默认 0 0 0）。")
    parser.add_argument("--part-rotate", nargs=3, type=float, default=None,
                        metavar=("RX", "RY", "RZ"),
                        help="挂载微调欧拉角（度，XYZ，默认 0 0 0）。")
    parser.add_argument("--allow-no-part", action="store_true",
                        help="graft JSON 无 box* 部件骨、或挂载父骨全不可解析时，允许"
                             "产出不带部件的模型（默认 fail-loud 报错退出；非 box 部件"
                             "本轮不支持）。")

    # ── 自动 game-scale / 地面对齐 ─────────────────────────────────
    parser.add_argument("--auto-scale", default=None,
                        help="自动 game-scale：参考 BMA 路径（读其头骨 v_end Y）与"
                             "目标网格 Y 跨度比对，输出 game_scale = ref_head_y / mesh_yspan。"
                             "覆盖 --game-scale。")
    parser.add_argument("--ground-y", type=float, default=None,
                        help="网格地面对齐：把所有顶点 + 骨骼 bind 平移 y += GY"
                             "（游戏单位），使模型脚底落在 y=0 网格。")

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input FBX not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    if args.ufbx:
        # ── UFBX path (dev-only cross-check, 2026-08-03) ─────────
        # ufbx_adapter + fbx_to_json.exe remain in the pipeline directory ONLY for dev
        # cross-validation (spec: no independent C-side truth → reading bugs
        # silently pass). The default pure-python fbx_reader is the production
        # path (prd 08-03-restore-legacy-fbx-reader).
        print("[info] Using ufbx reader (dev-only) ...")
        from ufbx_adapter import UFBXInterpreter
        interp = UFBXInterpreter(args.input)
        # ufbx JSON has no raw object tree, so texture name detection needs
        # a separate raw-tree parse (R5, 2026-07-31; _objects_by_uuid empty
        # in ufbx mode).  fbx_parse is the single source of truth.
        # If the raw parse fails (e.g. ASCII FBX that ufbx accepts but
        # fbx_parse cannot read), fall back to model_base naming instead of
        # crashing — identical to the pre-R5 ufbx behavior.
        print("[info] Parsing raw FBX tree for texture detection ...")
        try:
            root_elem, _ = fbx_parse(args.input)
        except Exception as e:
            print(f"[warning] Raw FBX tree parse failed ({e}); "
                  f"falling back to model_base texture names")
            root_elem = None
    else:
        # ── Pure-python FBX reader (default, 2026-08-03) ─────────
        print(f"[info] Parsing FBX (pure-python fbx_reader): {args.input} ...")
        try:
            root_elem, fbx_version = fbx_parse(args.input)
        except Exception as e:
            print(f"[error] Failed to parse FBX: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"       FBX version: {fbx_version}")

        # ── Interpret FBX ────────────────────────────────────────
        print("[info] Interpreting FBX data ...")
        interp = FBXInterpreter(root_elem, fbx_version)

    skeleton = interp.extract_skeleton()
    bone_count = len(skeleton.bones)
    if bone_count == 0:
        print("[error] No skeleton found in FBX. Ensure the FBX has an armature.",
              file=sys.stderr)
        sys.exit(1)

    print(f"       Bones: {bone_count}")
    for bi, bone in enumerate(skeleton.bones):
        print(f"         {bi:3d}: {bone.name} (parent: {bone.parent_idx})")

    mesh_data = interp.extract_mesh()
    print(f"       Positions: {len(mesh_data.positions)}")
    print(f"       Triangles: {len(mesh_data.faces)}")

    skin_data = interp.extract_skin()
    skin_count = len(skin_data.bone_indices)
    print(f"       Skin entries: {skin_count}")

    # ── FBX up-axis 归一（--up-axis，2026-09-10，Hunyuan 触发）────────
    # 见 the pipeline contract "FBX up-axis 归一": 几何 up 轴 -> Y，再走下方 S 共轭。
    up_axis = args.up_axis
    if up_axis == "auto":
        up_axis = _detect_up_axis(mesh_data, skeleton)
        print(f"[info] up-axis: auto -> {up_axis}")
    _apply_up_axis(mesh_data, skeleton, up_axis)
    if up_axis != "y":
        print(f"[info] Rotated FBX geometry+skeleton from {up_axis}-up to Y-up")

    # ── Weld duplicate vertices ──────────────────────────────────
    weld_mesh(mesh_data, skin_data)

    # Winding normalization: AI sources wind opposite to the engine front-face
    # convention -> k_diffuse backface-culls the outward surface -> see-through.
    # See the pipeline contract "绕序（winding）全局约定不变量".
    normalize_winding(mesh_data)

    # Normalise bone names AFTER skin extraction so extract_skin()
    # can resolve bone node names using the original FBX names.
    # Must happen BEFORE build_alpha_json so _patch_bone_flags()
    # and the partitioner see the final names.
    renames = 0
    for bone in skeleton.bones:
        new_name = _normalize_bone_name(bone.name)
        if new_name != bone.name:
            print(f"         rename: {bone.name} -> {new_name}")
            bone.name = new_name
            renames += 1
    if renames:
        print(f"       Renamed {renames} bone(s) for engine role matching")

    # ── Build BMA intermediates ──────────────────────────────────
    print("[info] Building BMA intermediate data ...")

    # Auto-compute mainscale
    mainscale = compute_mainscale(mesh_data.positions)
    print(f"       Mainscale: {mainscale:.4f}")

    # Auto-detect texture names from FBX, normalized to game convention.
    # Never emit "white.dds" — spec: use real FBX texture names
    # (<model>_diff.dds / <model>_mask_spec.dds) and cubenv_glass.dds default.
    # Raw tree (root_elem) is the single source of truth for both readers
    # (ufbx _objects_by_uuid is empty — R5 fix, 2026-07-31).
    # 贴图命名基 = BMA 输出 stem（不是 FBX stem）。2026-09-19：Hunyuan 系每个模型
    # 内嵌同名贴图，用 FBX stem 会导致不同模型输出同名 DDS 互相覆盖。见 the pipeline contract
    # 「贴图命名 = BMA 输出名」。
    model_base = os.path.splitext(os.path.basename(args.output))[0]

    # ── 2026-10-11 multi-material ────────────────────────────────
    # skin_data.mat_ids (per-face-corner) is only filled by the FBX reader now;
    # the old path left it empty so every material in the file got the SAME
    # diffuse (4 materials -> 1 texture, all groups mat_id=0).
    # _extract_fbx_textures() is first-match-wins over the whole file and loses
    # the material association, so each distinct material gets its own set via
    # _extract_fbx_textures_per_mat() and its own <base>_m<n>_*.dds files.
    distinct_mats = sorted({m for m in (skin_data.mat_ids or [])})
    multi_mat = len(distinct_mats) > 1 and not args.no_multi_material
    if len(distinct_mats) > 1 and args.no_multi_material:
        print(f"[info] --no-multi-material: collapsing {len(distinct_mats)} FBX "
              f"materials onto one shared diffuse (pre-2026-10-11 behaviour)")
    mat_uids = list(getattr(interp, "_mat_uids_by_dense", []) or [])
    textures_list: List[dict] = []
    if multi_mat:
        print(f"[info] Multi-material: {len(distinct_mats)} material(s), "
              f"mat_ids={distinct_mats}, fb_material_uids={mat_uids}")
        for mid in distinct_mats:
            stem = f"{model_base}_m{mid}"
            uid = mat_uids[mid] if 0 <= mid < len(mat_uids) else None
            if uid is None:
                print(f"[warn] mat_id {mid}: no FBX material uid; empty texture set")
                textures_list.append(_empty_tex_set(stem))
            else:
                textures_list.append(_extract_fbx_textures_per_mat(root_elem, uid, stem))
        textures = textures_list[0]
    else:
        textures = _extract_fbx_textures(root_elem, model_base)
        textures_list = [textures]

    if args.diffuse_material:
        # Kept as an alias for the retired flag: the public GUI
        # shipped this checkbox for a long time, so silently ignoring it is worse
        # than honouring it.  Two-sidedness is NOT part of this decision any more:
        # culling lives in the 57B header `+0x20` bit0.
        print("[warn] --diffuse-material is deprecated; treated as "
              "--pbr-policy diffuse (writes k_diffuse only).  For culling use "
              "--two-sided, the family is never chosen for it.")
        args.pbr_policy = "diffuse"

    # ── Two-sided: source semantics, never the family ──
    _src_two_sided = None
    if multi_mat and mat_uids:
        _src_two_sided = False
        for _mid in distinct_mats:
            _uid = mat_uids[_mid] if 0 <= _mid < len(mat_uids) else None
            if _uid is not None and _fbx_two_sided(root_elem, _uid):
                _src_two_sided = True
                break
    else:
        _src_two_sided = _fbx_two_sided(root_elem, None)
    two_sided = mp.resolve_two_sided(args.two_sided, _src_two_sided)
    print(f"[info] Two-sided: {int(two_sided)} "
          f"(source={'unset' if _src_two_sided is None else int(_src_two_sided)}, "
          f"mode={args.two_sided})")

    # ── Family selection ────────
    plans: List[mp.MaterialPlan] = []
    for _k, _tset in enumerate(textures_list):
        _default_env = args.tex_env or "cubenv_glass.dds"
        _roles = dict(_tset.get("roles") or {})
        if args.tex_specular:
            _roles[mp.ROLE_SPECULAR] = args.tex_specular
        _has_pbr = (mp.ROLE_ROUGHNESS in _roles or mp.ROLE_METALLIC in _roles)
        _spec_mask = ""
        if (not _roles.get(mp.ROLE_SPECULAR) and _has_pbr
                and args.pbr_policy != "none"
                and (args.pbr_policy == "spec"
                     or mp.ROLE_NORMAL not in _roles)):
            # Synthesize a spec mask ONLY as a genuine D+S path.  This is not
            # the old "mask to get a double-sided template" hack: two-sidedness
            # is written to +0x20 bit0 below.
            _mask_name = _spec_mask_name(_tset, model_base, _k)
            _rgba = _synthesize_spec_mask_rgba(
                _tset.get("content_diffuse"), _tset.get("content_rough"),
                _tset.get("content_metal"), _TEX_MAX_DIM)
            if _rgba is not None:
                _tset["specular_rgba"] = _rgba
                _tset["specular"] = _mask_name
                _spec_mask = _mask_name
                print(f"[info] material {_k}: synthesized spec mask from "
                      f"roughness/metallic -> {_mask_name}")
        _plan = mp.resolve_plan(
            _roles, pbr_policy=args.pbr_policy, tex_env=_default_env,
            default_env=_default_env, tex_spec_mask=_spec_mask,
            two_sided=two_sided)
        plans.append(_plan)
        print(_plan.report())

    textures = textures_list[0]
    tex_name = textures["diffuse"]
    tex_specular = textures["specular"]
    tex_env = plans[0].tex.get("texEnv") or args.tex_env or textures["env"]
    if tex_name:
        print(f"[info] Diffuse:  {tex_name}")
    else:
        print("[info] No diffuse texture, using untextured shader")
    print(f"[info] Specular: {tex_specular}")
    print(f"[info] Env:      {tex_env}")

    # ── Vertex format: normal families need VFMT7 s/t ──
    needs_tangents = any(p.needs_tangents for p in plans)
    if args.vfmt is None:
        vfmt = 7 if needs_tangents else 3
        if needs_tangents:
            print("[info] Normal map selected -> vfmt 7 (32 B/vert, UV tangents)")
    else:
        vfmt = args.vfmt
        if needs_tangents and vfmt != 7:
            print("[error] the selected family samples a normal map, but "
                  "--vfmt 3 has no s/t vectors. "
                  "Use --vfmt 7, or --pbr-policy spec to drop the normal.",
                  file=sys.stderr)
            sys.exit(1)
    args.vfmt = vfmt

    # ── Export embedded textures (R5, 2026-07-31) ───────────────
    # FBX-embedded PNGs → DDS next to the BMA; env cubemap via make_cubemap.
    # Output dir = BMA output dir (user confirmed).
    out_dir = os.path.dirname(args.output) or "."
    for _k, _tset in enumerate(textures_list):
        _prune_unkept_textures(_tset, plans[_k])
        if not (_tset.get("content_diffuse") or _tset.get("content_specular")
                or _tset.get("content_normal") or _tset.get("content_emissive")):
            print(f"[info] material {_k}: no embedded texture content; skipping DDS export")
            continue
        _stem = (os.path.splitext(os.path.basename(_tset["diffuse"]))[0]
                 if _tset.get("diffuse") else f"{model_base}_m{_k}")
        export_embedded_textures(_tset, out_dir, _stem,
                                 env_top=args.env_top, env_bottom=args.env_bottom,
                                 want_env=("texEnv" in plans[_k].tex
                                           and args.tex_env is not None))

    # ── 自动 game-scale（--auto-scale）─────────────────────────────
    # gs = 目标网格 Yspam / 参考头骨 v_end 世界 Y（同 auto_game_scale 公式：
    #   gs = target_mesh_Yspan / source_head_y）。参考头骨 y 取自参考 BMA 骨架
    #   v_end（世界坐标，adaptive-immune）。两个消费端（本脚本与 npz_to_bsa/
    #   glb_to_bma）必须用同一 gs，否则 BMA bind 与 BSA rest 空间不一致 ⇒ P≠I。
    #   【2026-08-28 修正】旧内联版公式倒置(ref_head_y/yspan) + 把 skeleton 当
    #   dict 读 _b["head"](元组无此键恒空) → gs 错/默认 → 已改用 source_head_y_from_bma。
    effective_game_scale = args.game_scale
    if args.auto_scale:
        from auto_game_scale import source_head_y_from_bma, mesh_yspan_y
        _ref_head_y = source_head_y_from_bma(args.auto_scale)
        # 2026-09-26: 与 auto_game_scale.target_mesh_yspan_fbx 共用同一量法
        # (mesh_data 已按上面解析出的 up_axis 归一)。契约: the pipeline contract 2026-09-26 修正。
        _yspan = mesh_yspan_y(mesh_data)
        if _yspan > 1e-6 and _ref_head_y > 1e-6:
            effective_game_scale = _yspan / _ref_head_y
            print(f"[info] Auto game-scale: {effective_game_scale:.4f} "
                  f"(mesh_yspan={_yspan:.4f}, ref_head_y={_ref_head_y:.4f}, "
                  f"up_axis={up_axis})")
        else:
            print(f"[warning] --auto-scale skipped (mesh_yspan={_yspan:.4f}, "
                  f"ref_head_y={_ref_head_y:.4f}); keeping --game-scale "
                  f"{args.game_scale}")

    # Build alpha JSON and ObjData (single extraction, no re-extract)
    alpha = build_alpha_json(
        interp, mainscale,
        tex_name, tex_specular, tex_env,
        args.vfmt,
        skeleton, skin_data, mesh_data,
        add_dummy_bones_flag=args.add_dummy_bones,
        game_scale=effective_game_scale,
        vert_mat=skin_data.mat_ids if multi_mat else None,
    )

    # ── Multi-material block assembly (2026-10-11, 2026-10-23) ──
    # write_bma's preserved-material path emits
    #     mat_count = mat_raw.count(b"texDiffuse")
    #     <mat_raw>
    # so concatenating ONE block per distinct material (built from that
    # material's own plan/family) yields exactly the right mat_count. Groups
    # then keep their own mat_id thanks to vert_mat above + _greedy_grouping.
    if multi_mat:
        import base64
        mat_blocks: List[bytes] = []
        for _k, _mid in enumerate(distinct_mats):
            _plan = plans[_k]
            mat_blocks.append(_plan_block(_plan))
        alpha["material_data"] = base64.b64encode(b"".join(mat_blocks)).decode()
        print(f"[info] Multi-material: wrote {len(mat_blocks)} material block(s), "
              f"mat_ids={distinct_mats}, families="
              f"{[p.family for p in plans]}")

    # Build ObjData from same mesh data.
    # UV V: readers already emit game-convention UVs (V=0 at top), so the
    # default flip_v=False must stay OFF — flipping again would double-flip
    # and invert the texture in-game. --flip-v is
    # a debug-only override.
    obj = build_obj_data(mesh_data, flip_v=args.flip_v, game_scale=effective_game_scale)

    # ── 部件嫁接（graft）────────────────────────────────────────────
    if args.graft_json:
        if not args.part_bma:
            print("[error] --graft-json 需要配合 --part-bma（复用源材质块）",
                  file=sys.stderr)
            sys.exit(1)
        import bms_reader
        _part_raw = bms_reader.read_bms(args.part_bma).get("material_data_raw") or b""
        try:
            _new_bones, _part_dds = graft_bma(
                alpha, obj, load_graft(args.graft_json), _part_raw,
                effective_game_scale,
                attach_bone=args.attach_bone,
                part_offset=args.part_offset, part_rotate=args.part_rotate,
                allow_no_part=args.allow_no_part,
            )
        except ValueError as _e:
            print(f"[error] {_e}", file=sys.stderr)
            sys.exit(1)
        # 复制部件 DDS 到输出目录
        _out_dir = os.path.dirname(args.output) or "."
        for _dds in _part_dds:
            for _src in (os.path.join("textures", _dds),
                         os.path.join("out", "texturesupspecenv", _dds),
                         os.path.join("out", "texturesup", _dds)):
                if os.path.isfile(_src):
                    import shutil
                    shutil.copy(_src, os.path.join(_out_dir, _dds))
                    break
        print(f"[info] Grafted {len(_new_bones)} part bone(s): {_new_bones}")
        print(f"[info] Part DDS: {_part_dds}")

    # ── 网格地面对齐（--ground-y）─────────────────────────────────
    # 整体把世界平移 +gy 在 Y。bind=inv(world)，行向量约定(平移 T 在 row3)，故
    # world' = world @ Tt (Tt 平移 +gy)，bind' = inv(Tt) @ bind。不能 bind 平移分量
    # 直接 +gy（flat16 idx13）——那是逆平移复合量，混入旋转，导致 P=bind×world≠I
    # （三叉戟类）。同时 v_start/v_end/bs_center 是世界坐标，其 y 直接 +gy 即可。
    # 【2026-08-28 修正】旧代码 `_m[13] += gy` 错误（见上），改为按 bind 定义重求逆。
    if args.ground_y is not None:
        import numpy as _np
        _gy = float(args.ground_y)
        _Tt = _np.eye(4, dtype=_np.float64)
        _Tt[3, 1] = _gy
        _invTt = _np.linalg.inv(_Tt)
        obj.positions = [(x, y + _gy, z) for x, y, z in obj.positions]
        for _b in alpha["bones"]:
            if "matrix" in _b:
                _bind = _np.array(_b["matrix"], dtype=_np.float64).reshape(4, 4)
                _bind_new = _invTt @ _bind
                _b["matrix"] = _bind_new.reshape(16).tolist()
            for _k in ("v_start", "v_end", "bs_center"):
                if _k in _b:
                    _v = list(_b[_k]); _v[1] = _v[1] + _gy; _b[_k] = _v
        print(f"[info] Ground-align: shifted all y by +{_gy:.4f}")

    # Recompute mainscale from game-unit positions.
    # The alpha JSON mainscale determines the safe_pack_scale clamp in write_bma;
    # using raw FBX coords would produce a value too small for game-unit data,
    # causing the pack scale to be clamped to ~350 instead of ~14000, which makes
    # the s16 encoded values 39× too small and the model invisible at render time.
    mainscale = compute_mainscale(obj.positions)
    alpha["mainscale"] = mainscale
    print(f"       Mainscale (game-unit): {mainscale:.4f}")

    # Verify consistency
    verify_data_consistency(obj, alpha)

    # Patch bone flags (required to prevent NULL-deref crash)
    _patch_bone_flags(alpha["bones"])
    print("       Bone flags patched")

    # ── Debug: write intermediate JSON if requested ──────────────
    if args.debug_json:
        dbg_path = args.debug_json
        os.makedirs(os.path.dirname(dbg_path) or ".", exist_ok=True)
        with open(dbg_path, "w", encoding="utf-8") as f:
            json.dump(alpha, f, indent=2, ensure_ascii=False)
        print(f"[debug] Wrote intermediate JSON: {dbg_path}")

    # ── Option: zero out bind matrices for delta-mode BSA ────────
    # If using --subtract-frame0 BSA output, the bind matrices must
    # be identity. For now, we keep the FBX bind matrices and let
    # the user decide.
    # To zero out: uncomment below:
    # for b in alpha["bones"]:
    #     b["matrix"] = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]

    # ── Write BMA ────────────────────────────────────────────────
    print(f"[info] Writing BMA: {args.output} ...")
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    try:
        write_bma(
            obj=obj,
            alpha=alpha,
            dst=args.output,
            tex_name=tex_name,
            tex_specular=tex_specular,
            tex_env=tex_env,
            flip_v=args.flip_v,
            no_partition=args.no_partition,
            family=plans[0].family,
            tex_params=plans[0].tex,
            material_values=plans[0].values,
            two_sided=two_sided,
            shader_params=(_DEFAULT_SHADER_PARAMS
                           if plans[0].family.startswith("k_specularenv")
                           else None),
        )
        print(f"[ok] Successfully wrote {args.output}")
    except Exception as e:
        print(f"[error] BMA write failed: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
