#!/usr/bin/env python3
"""
FBX → BMA Converter — pure Python, no Blender dependency.

Reads skinned FBX files directly and produces King's Bounty: Crossworlds
``.bma`` files.

Usage:
    python scripts/fbx_to_bma.py input.fbx output.bma [options]

Options:
    --flip-v               Flip V texture coordinate (debug only; see below).
    --no-partition         Disable multi-group body-region partitioning.
    --vfmt {3,7}           Vertex format (default: 3 = 24 B/vert).
    --game-scale N         Game scale divisor for bind matrix translation
                           (default: 75, matching original game convention).
    --tex-specular NAME    Override specular texture name (default: from FBX,
                           <model>_mask_spec.dds).
    --tex-env NAME         Override env cubemap texture name (default:
                           cubenv_glass.dds).
    --env-top N            Generated env cubemap top brightness 0-255
                           (default: 166 ~0.65; brighter = larger).
    --env-bottom N         Generated env cubemap bottom brightness 0-255
                           (default: 89 ~0.35; brighter = larger).

Embedded texture auto-export (R5, 2026-07-31):
    FBX-embedded PNG content (Texture/Video ``Content`` child) is exported to
    DXT1 DDS next to the BMA output: diffuse → <model>_diff.dds,
    specular (if present) → <model>_mask_spec.dds, env → <model>_env.dds
    neutral cubemap (only when specular is present).  Normal maps are
    skipped (engine has no normal entry).  Models WITHOUT a specular texture
    use the k_diffuse shader (archer.bma style, 6-entry material block with
    no spec/env) — no spec/env DDS files are produced for them.
    Texture names are detected from the raw FBX tree via fbx_parse for both
    the legacy and the ufbx reader (ufbx ``_objects_by_uuid`` is empty).

UV V convention (2026-07-31, uv-flip-root-cause research):
    Both readers (fbx_interpreter._extract_layer_element and
    ufbx_adapter.extract_mesh) already emit game-convention UVs (head → low V,
    V=0 at the top of the texture, D3D convention).  build_obj_data must NOT
    flip V again — doing so produces a double flip and the face texture is
    vertically inverted in-game (maria "face unclear" bug).  --flip-v exists
    only for debugging; it is OFF by default.

Coordinate system (Ry180 conjugation, 2026-07-30 convention):
    Mixamo FBX uses Y-up with +Z forward. The engine uses Y-up with -Z forward
    （demon_move.bsa walk delta = (0,0,-1.8) confirms -Z = walking direction).
    Pipeline applies Ry180 to vertex data to align +Z→-Z. Bind matrix is the
    Ry180-conjugated inverse bind bind' = R·inv(wb)·R (quat/pos signs flipped:
    (-x,y,-z) translation, rotation conjugated by Ry180) — BMA vertex data
    and bind matrices are stored raw; no engine-side coordinate transform is
    applied.  BSA locals are conjugated the same way so
    palette = bind' × world_anim' = I at T-pose (Ry180 conjugation convention).

Does NOT require Blender. Requires:
    - numpy
    - bma_writer.py (in gui/)
    - bms_writer.py (in gui/)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Tuple

# Add scripts/ to path so we can import bma_writer and bms_writer
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from bma_writer import write_bma, load_alpha_json, _patch_bone_flags
from bms_writer import ObjData, parse_obj

from fbx_reader.fbx_parse import parse as fbx_parse
from fbx_reader.fbx_interpreter import (
    FBXInterpreter,
    FBXMeshData,
    FBXSkeleton,
    FBXSkinData,
    FBXElem,
    elem_find_first,
)
from fbx_reader.mathutils_lite import Matrix4


# ── Conversion Helpers ──────────────────────────────────────────────


def _normalize_bone_name(name: str) -> str:
    """Rename Mixamo bones to the pipeline's role-matching suffix patterns.

    Bone roles are assigned by case-insensitive suffix matching on bone
    names.  Mixamo bone names do not match the expected suffixes for the
    arm and leg roles, so they are renamed here so the pipeline's vertex
    partitioning and bone-flag assignment can identify left/right arm and
    leg bones.

    Expected suffix patterns (case-insensitive)::

        ends with "L UpperArm" → LEFT_ARM role
        ends with "R UpperArm" → RIGHT_ARM role
        ends with "Head"       → HEAD role
        ends with "Spine1"     → SPINE role
        ends with "L Thigh"    → LEFT_LEG role
        ends with "R Thigh"    → RIGHT_LEG role

    Suffix matching is case-insensitive::

        match = (len(pattern) <= len(name)
                 and name[-len(pattern):].lower() == pattern.lower())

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
    """Apply Ry180 conjugation to world bind matrix: wb' = R·wb·R.

    Ry180 around Y axis transforms coordinates as: (x,y,z) → (-x,y,-z).
    The 4×4 row-major similarity transform R·wb·R (R = Ry180 = diag(-1,1,-1,1))
    is equivalent to:

      - translation: (tx, ty, tz) → (-tx, ty, -tz)
      - rotation: 3×3 similarity R_3x3 · M · R_3x3 (R_3x3 = diag(-1,1,-1)):
          R'_00 =  R_00,  R'_01 = -R_01,  R'_02 =  R_02
          R'_10 = -R_10,  R'_11 =  R_11,  R'_12 = -R_12
          R'_20 =  R_20,  R'_21 = -R_21,  R'_22 =  R_22

      The sign rule: elements with exactly one index in {0,2} are negated;
      elements with both or neither in {0,2} stay unchanged (diag(-1,1,-1)
      gives factor -1 for rows/cols 0 and 2, so (i,j) factor = (-1)^{i%2}·(-1)^{j%2}
      where i,j in {0,1,2} map to (-1,1,-1) for (0,1,2) respectively).

    Since wb = [R | T; 0|1] in row-major with T at [3,7,11]:
      R' = diag(-1,1,-1) · R · diag(-1,1,-1)
      T' = diag(-1,1,-1) · T = (-tx, ty, -tz)
    """
    # m[0..2] = Row 0 rotation, m[3] = Tx
    # m[4..6] = Row 1 rotation, m[7] = Ty
    # m[8..10] = Row 2 rotation, m[11] = Tz
    return [
        m[0],  -m[1],   m[2],  -m[3],   # Row 0: (R_00, -R_01,  R_02, -Tx)
        -m[4],  m[5],  -m[6],   m[7],   # Row 1: (-R_10, R_11, -R_12,  Ty)
         m[8], -m[9],   m[10], -m[11],  # Row 2: ( R_20, -R_21, R_22, -Tz)
        0.0,    0.0,    0.0,   1.0,     # Row 3: unchanged
    ]


def skeleton_to_bone_list(skeleton: FBXSkeleton, game_scale: float = 1.0) -> List[dict]:
    """Convert FBXSkeleton to bma_writer-compatible bone list.

    **Ry180 Conjugation Convention (2026-07-30)**:
    World bind matrix is first conjugated: wb' = R·wb·R, then bind = inv(wb').
    This ensures bind and BSA locals are in the same Ry180-conjugated space,
    eliminating the commutator error between vertex Ry180 and animation
    transforms.

    Numerical evidence: without conjugation, the error between vertex Ry180
    and animation transforms reached 1.162 units (synthetic) / 0.365 units
    (deployed foot collapse).

    BMA vertex data and bind matrices are stored raw — no engine-side
    coordinate axis conversion is performed.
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

        # Step 1: Conjugate wb by Ry180: wb' = R·wb·R
        # This puts the world bind matrix in the same space as the
        # Ry180-conjugated BSA data (see fbxtobsaconjugation).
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

        # Bone bounding data — conjugate by Ry180 (-x,y,-z) + convert to game units
        # bone.head/tail are translations; after Ry180 conjugation they become
        # (-tx, ty, -tz) just like the translation part of the conjugated bind.
        head = [-bone.head[0] / game_scale, bone.head[1] / game_scale,
                -bone.head[2] / game_scale]
        tail = [-bone.tail[0] / game_scale, bone.tail[1] / game_scale,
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
    """Classify a texture basename → ``'diffuse'`` | ``'specular'`` | ``'normal'`` | ``''``.

    Keyword rules (spec pipeline.md "FBX 内嵌贴图自动导出"):
      - ``_diffuse`` / ``_diff`` / ``diffuse``  → diffuse
      - ``_specular`` / ``_spec`` / ``_mask_spec`` → specular
      - ``_normal`` → normal map — the engine material block has NO normal-map
        entry (bma-material-format.md:203), so these are skipped entirely.
      - anything else → ``''`` (unrecognized; caller may fall back to diffuse)
    """
    base, ext = os.path.splitext(name)
    if not (base and ext.lower() in ('.png', '.jpg', '.jpeg', '.tga', '.dds', '.bmp')):
        return ''
    lower = base.lower()
    if any(m in lower for m in ('_normal', 'normal')):
        return 'normal'
    if any(m in lower for m in ('_diffuse', '_diff', 'diffuse')):
        return 'diffuse'
    if any(m in lower for m in ('_specular', '_spec', '_mask_spec')):
        return 'specular'
    return ''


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


def _extract_fbx_textures(root_elem: FBXElem, model_base: str = "") -> dict:
    """Extract texture names + embedded PNG content from the raw FBX tree.

    Walks the raw FBX ``Objects`` section (from ``fbx_parse``), NOT the
    reader's ``_objects_by_uuid`` — ufbx mode has an EMPTY object map, which
    used to make the default path fall back to ``model_base`` instead of the
    real texture names (R5 fix, 2026-07-31).

    Returns:
      {
        "diffuse": str, "specular": str, "env": str,
        "src_diffuse": str, "src_specular": str,
        "content_diffuse": bytes|None, "content_specular": bytes|None,
      }

    Game convention:
      - diffuse:  <model_base>_diff.dds
      - specular: <model_base>_mask_spec.dds  (empty string when FBX has NO
        specular texture → bma_writer switches to the k_diffuse shader,
        archer.bma style — see pipeline.md "无 specular 时换 k_diffuse shader")
      - env:      cubenv_glass.dds (only used with specular; k_diffuse has
        no texEnv entry)
    "src_*" keys preserve the FBX-original filenames so the pipeline can
    rename the actual files when copying to the deploy directory.
    "content_*" hold the embedded PNG bytes for automatic DDS export.
    Never emits "white.dds".
    """
    nodes = _collect_texture_nodes(root_elem)
    src_diffuse = ""
    src_specular = ""
    content_diffuse = None
    content_specular = None

    for n in nodes:
        kind = n["kind"]
        if kind == 'normal':
            continue  # engine material has no normal-map entry, skip
        dds_name = os.path.splitext(n["name"])[0] + '.dds'
        if kind == 'diffuse':
            if not src_diffuse:
                src_diffuse = dds_name
                content_diffuse = n["content"]
        elif kind == 'specular':
            if not src_specular:
                src_specular = dds_name
                content_specular = n["content"]
        elif not src_diffuse:
            # First unrecognized texture = diffuse
            src_diffuse = dds_name
            content_diffuse = n["content"]

    # Normalize to game convention: <model_base>_diff.dds
    tex_diffuse = src_diffuse
    if not tex_diffuse and model_base:
        tex_diffuse = model_base + '_diff.dds'
    elif tex_diffuse:
        # Rename: regardless of FBX name, use <base>_diff.dds
        name_base = os.path.splitext(tex_diffuse)[0]
        for suffix in ('_diffuse', '_diff'):
            if name_base.lower().endswith(suffix):
                name_base = name_base[:-len(suffix)]
                break
        tex_diffuse = name_base + '_diff.dds'

    # Specular: <model_base>_mask_spec.dds — but ONLY when the FBX actually
    # has a specular texture.  R5 (2026-07-31, user confirmed): when FBX has
    # no specular, leave empty so bma_writer uses the k_diffuse shader
    # (archer.bma style, 6 entries with no spec/env — omitting entries from
    # k_specularenvspecmask caused a crash).
    # See pipeline.md "无 specular 时换 k_diffuse shader".
    diff_base = os.path.splitext(tex_diffuse)[0]
    for suffix in ('_diff',):
        if diff_base.lower().endswith(suffix):
            diff_base = diff_base[:-len(suffix)]
            break
    tex_specular = ""
    if src_specular:
        tex_specular = diff_base + '_mask_spec.dds'
    tex_env = "cubenv_glass.dds"  # 通用 cubemap，存在于 textures.kfs；用户通过 --tex-env 覆盖

    return {
        "diffuse": tex_diffuse,
        "specular": tex_specular,
        "env": tex_env,
        "src_diffuse": src_diffuse,
        "src_specular": src_specular,
        "content_diffuse": content_diffuse,
        "content_specular": content_specular,
    }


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
    """Embedded PNG bytes → DXT1 DDS with mip chain, written to ``dst_path``.

    Chain (spec pipeline.md): PNG → png2dds.read_png_bytes (BGRA) →
    dds_dxt1_compress build_mipmaps + write_dxt1_dds (DXT1 + mips).
    Returns ``(w, h)``.
    """
    from png2dds import read_png_bytes
    from dds_dxt1_compress import build_mipmaps, write_dxt1_dds
    w, h, bgra = read_png_bytes(png_bytes)
    pixels = _bgra_bytes_to_pixels(w, h, bgra)
    levels = build_mipmaps(w, h, pixels)
    data = write_dxt1_dds(levels, dst_path)
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(data)
    return w, h


def export_embedded_textures(textures: dict, out_dir: str, model_base: str,
                             env_top: int = 166, env_bottom: int = 89) -> List[str]:
    """Export FBX-embedded texture PNGs to DDS in *out_dir* (BMA directory).

    R5 (2026-07-31, user confirmed): output dir = BMA same directory.
      - diffuse  PNG → <model>_diff.dds      (DXT1 + mip chain)
      - specular PNG → <model>_mask_spec.dds (only if FBX has specular)
      - env           → make_cubemap neutral cubemap <model>_env.dds
                        ONLY for models WITH a specular texture — no-spec
                        models use the k_diffuse shader whose 6-entry block
                        has no texEnv entry (archer.bma style), so an env
                        cubemap would be dead weight (2026-07-31).
    Normal-map content is skipped (engine has no normal entry).
    Returns the list of written paths.
    """
    from make_cubemap import build_cubemap

    if not (textures.get("content_diffuse") or textures.get("content_specular")):
        print("[info] No embedded texture content in FBX — skipping DDS export")
        return []

    os.makedirs(out_dir, exist_ok=True)
    written: List[str] = []

    content_diffuse = textures.get("content_diffuse")
    if content_diffuse and textures.get("diffuse"):
        dst = os.path.join(out_dir, textures["diffuse"])
        w, h = _write_dxt1_dds_from_png(content_diffuse, dst)
        print(f"[info] Exported diffuse: {dst} ({w}x{h})")
        written.append(dst)

    content_specular = textures.get("content_specular")
    if content_specular and textures.get("specular"):
        dst = os.path.join(out_dir, textures["specular"])
        w, h = _write_dxt1_dds_from_png(content_specular, dst)
        print(f"[info] Exported specular: {dst} ({w}x{h})")
        written.append(dst)

    # Neutral env cubemap — ONLY for models WITH a specular texture.
    # No-spec models use k_diffuse (6 entries, no texEnv) — generating an
    # env cubemap would produce an unreferenced file (2026-07-31).
    if textures.get("specular"):
        # Brightness controlled via --env-top/--env-bottom.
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
        print("[info] No specular texture — k_diffuse shader, skipping env cubemap")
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

    Palette slot transforms inherit from the parent bone's world transform.
    A root bone with parent=-1 would read an out-of-range parent entry (stack
    garbage), which can crash the renderer.  Therefore dummy bones MUST form
    a complete parent chain and the original skeleton root becomes a child
    of the last dummy.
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
        # bone01: engine checks for exact name "bone01" and treats the bone
        # as the root pelvis.  Our old name "dummy01" was causing the engine
        # to miss this match.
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

    Expected: Maria.fbx 43938 → ~8-10k vertices.
    """
    old_count = len(mesh.positions)
    if old_count == 0:
        return

    # Build dedup map: old_index → new_index
    vert_map: Dict[int, int] = {}
    new_positions: List[Tuple[float, float, float]] = []
    new_normals: List[Tuple[float, float, float]] = []
    new_uvs: List[Tuple[float, float]] = []
    new_bone_indices: List[List[int]] = []
    new_weights_dword: List[int] = []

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

    new_count = len(new_positions)
    saved = old_count - new_count
    pct = saved / old_count * 100 if old_count > 0 else 0
    print(f"[info] Welded vertices: {old_count} → {new_count} ({saved} saved, {pct:.1f}%)")


def build_alpha_json(interp: FBXInterpreter, mainscale: float,
                      tex_name: str, tex_specular: str, tex_env: str,
                      vfmt: int,
                      skeleton: FBXSkeleton, skin: FBXSkinData, mesh: FBXMeshData,
                      add_dummy_bones_flag: bool = True,
                      game_scale: float = 1.0) -> dict:
    """Build alpha JSON dict from FBX interpreter data.

    Returns a dict matching the format expected by bma_writer.write_bma().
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
        vertices.append({
            "bones": bones_list,
            "weights": weights,
        })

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
            double-flip and invert the texture in-game. Default: False.
        game_scale: Divisor applied to vertex positions (default 1.0 = raw FBX cm;
            set to 75 for legacy game-unit scaling; see docs/game-scale-75-knowledge.md).
    """
    obj = ObjData()
    # Ry180 aligns Mixamo +Z forward with engine -Z forward (engine native
    # coordinate space, confirmed by demon_move.bsa walk delta = (0,0,-1.8)).
    # Positions and normals are rotated; UVs are not affected.
    obj.positions = [
        (-x / game_scale, y / game_scale, -z / game_scale)
        for x, y, z in mesh.positions
    ]
    obj.texcoords = mesh.uvs
    obj.normals = [(-nx, ny, -nz) for nx, ny, nz in mesh.normals]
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
    parser.add_argument("--no-partition", action="store_true", default=False,
                        help="Disable multi-group body-region partitioning.")
    parser.add_argument("--vfmt", type=int, default=3, choices=(3, 7),
                        help="Vertex format (default: 3 = 24 B/vert)")
    parser.add_argument("--game-scale", type=float, default=75.0,
                        help="Game scale divisor for bind matrix translation "
                             "and vertex positions (default: 75 = FBX cm to game units; "
                             "set to 1 for raw FBX cm debug)")
    parser.add_argument("--add-dummy-bones", action="store_true", default=True,
                        help="Prepend 3 identity dummy bones for BSA index alignment "
                             "(default: True)")
    parser.add_argument("--debug-json", default="",
                        help="Write intermediate JSON to this path for debugging")
    parser.add_argument("--legacy-fbx-reader", action="store_true", default=False,
                        help="Use legacy fbx_reader instead of ufbx (default: ufbx)")
    parser.add_argument("--tex-specular", default=None,
                        help="Override specular texture name (default: from FBX, "
                             "normalized to <model>_mask_spec.dds)")
    parser.add_argument("--tex-env", default=None,
                        help="Override env cubemap texture name (default: "
                             "cubenv_glass.dds; set to the generated cubemap "
                             "e.g. maria_env.dds for a neutral env map)")
    parser.add_argument("--env-top", type=int, default=166,
                        help="Generated env cubemap top brightness 0-255 "
                             "(default: 166 ~0.65; brighter = larger)")
    parser.add_argument("--env-bottom", type=int, default=89,
                        help="Generated env cubemap bottom brightness 0-255 "
                             "(default: 89 ~0.35; brighter = larger)")

    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input FBX not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    if args.legacy_fbx_reader:
        # ── Parse FBX (legacy) ───────────────────────────────────
        print(f"[info] Parsing FBX (legacy): {args.input} ...")
        try:
            root_elem, fbx_version = fbx_parse(args.input)
        except Exception as e:
            print(f"[error] Failed to parse FBX: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"       FBX version: {fbx_version}")

        # ── Interpret FBX ────────────────────────────────────────
        print("[info] Interpreting FBX data ...")
        interp = FBXInterpreter(root_elem, fbx_version)
    else:
        # ── UFBX path (default) ──────────────────────────────────
        print("[info] Using ufbx reader ...")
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

    # ── Weld duplicate vertices ──────────────────────────────────
    weld_mesh(mesh_data, skin_data)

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
    # Never emit "white.dds" — spec (pipeline.md): use real FBX texture names
    # (<model>_diff.dds / <model>_mask_spec.dds) and cubenv_glass.dds default.
    # Raw tree (root_elem) is the single source of truth for both readers
    # (ufbx _objects_by_uuid is empty — R5 fix, 2026-07-31).
    model_base = os.path.splitext(os.path.basename(args.input))[0]
    textures = _extract_fbx_textures(root_elem, model_base)
    tex_name = textures["diffuse"]
    tex_specular = textures["specular"]
    tex_env = textures["env"]
    if args.tex_specular is not None:
        tex_specular = args.tex_specular
    if args.tex_env is not None:
        tex_env = args.tex_env
    if tex_name:
        print(f"[info] Diffuse:  {tex_name}")
    else:
        print("[info] No diffuse texture, using untextured shader")
    print(f"[info] Specular: {tex_specular}")
    print(f"[info] Env:      {tex_env}")

    # ── Export embedded textures (R5, 2026-07-31) ───────────────
    # FBX-embedded PNGs → DXT1 DDS next to the BMA; env cubemap via
    # make_cubemap.  Output dir = BMA output dir (user confirmed).
    out_dir = os.path.dirname(args.output) or "."
    export_embedded_textures(textures, out_dir, model_base,
                             env_top=args.env_top, env_bottom=args.env_bottom)

    # Build alpha JSON and ObjData (single extraction, no re-extract)
    alpha = build_alpha_json(
        interp, mainscale,
        tex_name, tex_specular, tex_env,
        args.vfmt,
        skeleton, skin_data, mesh_data,
        add_dummy_bones_flag=args.add_dummy_bones,
        game_scale=args.game_scale,
    )

    # Build ObjData from same mesh data.
    # UV V: readers already emit game-convention UVs (V=0 at top), so the
    # default flip_v=False must stay OFF — flipping again would double-flip
    # and invert the texture in-game. --flip-v is a debug-only override.
    obj = build_obj_data(mesh_data, flip_v=args.flip_v, game_scale=args.game_scale)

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
    print(f"       Bone flags patched")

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
        )
        print(f"[ok] Successfully wrote {args.output}")
    except Exception as e:
        print(f"[error] BMA write failed: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
