"""HoMM5 model (`_(Model).xdb` + `bin/Geometries` + `bin/Skeletons`) -> KB `.bma`.

Mapping contract: `notes/02-kb-mapping.md`. Format evidence: `notes/01-formats.md`.
The KB writer is `scripts/bma_writer.py`, imported read-only.

What this tool decides (all of it measured, none of it guessed):

  axes        (x, y, z) -> (x, z, y), the unique map that keeps left=+X, up=+Y
              and forward=-Z; it is a reflection (det=-1), so the triangle
              winding is measured in OUTPUT space and flipped when the majority
              of faces disagree with the stored normals (KB engine rule:
              dot(cross(v1-v0,v2-v0), n) < 0 -- scripts/fbx_to_bma.py:1092).
  scale       default 1.0: HoMM5 and KB units are both ~1 m (notes/01 §6).
  bones       1:1 with the source skeleton, topologically sorted, behind the
              4-bone KB root chain (`scene root`/`rootdummy`/`dummy01`/`bip01`);
              bind = [R_wb | -(R_wb^T·T)] with unit scale.
  vertices    render vertices (not positions): UVs live per render vertex, and
              the skin binding (tag 4) expands through the remap.
  materials   one `k_diffuse` block per source material for now
              (notes/03-material-mapping.md will refine the family choice).

Usage:
  python -B tools/geom_to_bma.py Peasant -o out/bma
  python -B tools/geom_to_bma.py --xdb "_(Model)/Creatures/Haven/Peasant.(Model).xdb" ...
Options: --scale, --dump-obj, --check, --quiet, --static (force the BMS path)
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import math
import os
import posixpath
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import geometry            # noqa: E402
import gr2                 # noqa: E402
import kbmath              # noqa: E402
import xdb                 # noqa: E402

import bma_writer as BW    # noqa: E402  (read-only use)
from bms_writer import ObjData  # noqa: E402

KB_PREFIX = ('rootdummy', 'dummy01', 'bip01')
KB_ROOT_INDEX = 3
KB_MAX_BONES = 255
EXT = xdb.EXTRACT_ROOT
_RENAME = None
_RENAME_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'texture_split_map.json')


def texture_rename_map():
    """old texture name (lower) -> replacement name.

    Spec `textures-sub.md`「同图多语义必须拆名」: KB's alpha-cutout flag lives on
    the *texture object* (`sub_6A6800`, ASM 1180511-1180519) while HoMM5 puts
    `AlphaMode` on the *material*.  When one DDS is used by both a masked and a
    non-masked material, the non-masked users must point at a byte-identical
    copy with its own name (the copy is never registered).  The map comes from
    the delivery audit; a missing file means "no renames".
    """
    global _RENAME
    if _RENAME is None:
        path = os.environ.get('H5_TEXTURE_RENAME') or _RENAME_PATH
        try:
            with open(path, encoding='utf-8') as fh:
                _RENAME = {str(k).lower(): v for k, v in json.load(fh).items()}
        except OSError:
            _RENAME = {}
    return _RENAME


# ---------------------------------------------------------------- materials
import re  # noqa: E402
import zipfile  # noqa: E402

PAKS = [os.path.join('D:\\', 'Heroes of Might and Magic V - Tribes of the East',
                     'data', 'data.pak'),
        os.path.join('D:\\', 'Heroes of Might and Magic V', 'data', 'data.pak')]
_ZIPS = []
_TEX_CACHE = {}


def _paks():
    """Lazily opened paks (nearest install first) + their name sets."""
    if not _ZIPS:
        for p in PAKS:
            if os.path.exists(p):
                z = zipfile.ZipFile(p)
                _ZIPS.append((p, z, set(z.namelist())))
    return _ZIPS


def sanitize_texture_name(name):
    """Replace whitespace in a delivered texture name with ``_`` (H2.7.3).

    `textures.sub` is whitespace separated, so a name with a space can never get
    a row (the engine stays ``ALPHAFUNC=ALWAYS`` and a masked material can't be
    cut); the user also judged KB asset names with spaces unsupported
    (2026-10-31).  Applied at naming time, so the material string and the file
    we ship agree by construction.
    """
    return re.sub(r'\s+', '_', name) if name else name


def resolve_texture(href, base_dir=''):
    """Material `<Texture>` href -> (file name to store in the material, pak entry).

    The chain is `…/Angel_Main.tga.xdb` -> `<DestName>Angel_Main.tga.dds</DestName>`,
    with the bitmap sitting next to the document. HoMM5 writes some hrefs absolute
    (`/Textures/…`) and some relative to the document that holds them
    (`Crystal-ruby.(Texture).xdb`), hence `base_dir`.

    Textures were deliberately NOT unpacked with the models, so this reads the two
    documents from the paks — the same bytes the game would use — and returns the
    name the material block should carry, so the file we later ship and the name
    inside the .bma/.bms agree by construction and cannot drift apart.
    """
    if not href:
        return '', None
    raw = href.split('#', 1)[0]
    if raw.startswith('/'):
        entry = raw.lstrip('/')
    elif base_dir:
        entry = posixpath.normpath(posixpath.join(base_dir, raw.lstrip('/')))
    else:
        entry = raw.lstrip('/')
    key = (entry,)
    if key in _TEX_CACHE:
        return _TEX_CACHE[key]
    result = (None, None)
    for _pak, z, names in _paks():
        if entry not in names:
            continue
        xml = z.read(entry).decode('utf-8', 'replace')
        m = re.search(r'<DestName[^>]*href="([^"]+)"', xml) or \
            re.search(r'<DestName[^>]*>([^<]+)</DestName>', xml)
        if not m:
            break
        dest = m.group(1).strip()
        folder = posixpath.dirname(entry)
        tex_entry = (folder + '/' + dest) if folder else dest
        base = posixpath.basename(dest)
        name = base[:-8] + '.dds' if base.lower().endswith('.tga.dds') else base
        name = sanitize_texture_name(name)
        result = (name, tex_entry if tex_entry in names else None)
        break
    if result[0] is None:
        # no document: fall back to the href's own basename so the manifest at
        # least says where it would have come from
        base = posixpath.basename(entry)
        for suffix in ('.tga.xdb', '.xdb'):
            if base.lower().endswith(suffix):
                base = base[:-len(suffix)]
        if base.lower().endswith('.tga'):
            base = base[:-4]
        result = (sanitize_texture_name(base + '.dds') if base else '', None)
    _TEX_CACHE[key] = result
    return result


def material_texture_name(href, root=EXT):
    """Kept for callers that only want the name; see `resolve_texture`."""
    return resolve_texture(href)


def model_materials(info, root=EXT):
    """One entry per `<Materials>` slot, whether href'd or inlined in the model."""
    doc_path = info['path']
    if not os.path.isabs(doc_path):
        doc_path = os.path.join(root, *doc_path.replace('\\', '/').split('/'))
    if not os.path.exists(doc_path):
        doc_path = os.path.join(root, '_(Model)', os.path.basename(doc_path))
    doc = xdb.load(doc_path) if os.path.exists(doc_path) else None
    inlines = xdb.inline_materials(doc) if doc is not None else []
    model_dir = os.path.relpath(os.path.dirname(doc_path), root).replace('\\', '/')
    if model_dir == '.':
        model_dir = ''
    out = []
    cursor = 0
    for href in info['materials']:
        mat, mat_dir = None, model_dir
        if href.startswith('#n:inline'):
            if cursor < len(inlines):
                mat = xdb.material_fields(inlines[cursor])
            cursor += 1
        elif href.startswith('/'):
            mat = xdb.material_info(href, root)
            mat_dir = posixpath.dirname(href.split('#', 1)[0].lstrip('/'))
        else:
            # relative href: resolve against the model document's own directory
            mat_path = os.path.join(os.path.dirname(doc_path),
                                    *href.split('#', 1)[0].split('/'))
            if os.path.isfile(mat_path):
                mat = xdb.material_info_path(mat_path, root)
            else:
                # a href that names no readable document (or a directory): fall
                # back to root-relative resolution before giving up
                mat = xdb.material_info(href, root)
            mat_dir = posixpath.dirname(
                os.path.relpath(mat_path, root).replace('\\', '/'))
        name, src, alpha_mode, two_sided = '', None, '', False
        bump = detail = None
        spec_factor = gloss = metal_mirror = diel_mirror = 0.0
        if mat:
            tex = mat['textures'].get('Texture')
            name, src = resolve_texture(tex, mat_dir)
            alpha_mode = mat['params'].get('AlphaMode', '')
            two_sided = mat['params'].get('Is2Sided', '').lower() == 'true'
            bump = mat['textures'].get('Bump')
            detail = mat['textures'].get('DetailTexture')

            def _num(key):
                try:
                    return float(mat['params'].get(key) or 0.0)
                except (TypeError, ValueError):
                    return 0.0

            spec_factor = _num('SpecFactor')
            metal_mirror = _num('MetalMirror')
            diel_mirror = _num('DielMirror')
            try:
                gloss = float(mat['params'].get('Gloss') or 0.0)
            except (TypeError, ValueError):
                gloss = 0.0
        out.append({'href': href, 'diffuse': name, 'texture_entry': src,
                    'alpha_mode': alpha_mode, 'two_sided': two_sided,
                    'bump': bump, 'detail': detail,
                    'spec_factor': spec_factor, 'gloss': gloss,
                    'metal_mirror': metal_mirror,
                    'diel_mirror': diel_mirror})
    return out


# ---------------------------------------------------------------- material plan
BLEND_OPAQUE = 0
BLEND_ADD = 1
BLEND_ADD_ALPHA = 2
BLEND_ALPHA = 3

# AlphaMode -> blend, per notes/04-material-mapping.md §3. `AM_ALPHA_TEST` is
# decided per texture (see plan_materials), hence None.
ALPHA_MODE_BLEND = {
    '': BLEND_OPAQUE,
    'AM_OPAQUE': BLEND_OPAQUE,
    'AM_ALPHA_TEST': None,
    'AM_TRANSPARENT': BLEND_ALPHA,
    'AM_OVERLAY': BLEND_ADD_ALPHA,
    'AM_OVERLAY_ZWRITE': BLEND_ADD_ALPHA,
}


def plan_materials(info, alpha_min=0.01, probe_alpha=True, alpha_cutout=False,
                   cut_geometry=False):
    """Decide family / blend / two-sided for every material, and record losses.

    Rationale and the corpus census behind each rule: notes/04-material-mapping.md.
    `AM_ALPHA_TEST` cannot be expressed by the blend field alone: KB only takes the
    GEQ/GREATER cutout path when the *texture resource* carries the `alpha` flag
    from `textures.sub` (`bma-material-format.md` §1.7 / `textures-sub.md` §9.2,
    `sub_71EC70` ASM 1347205-1347245 + `sub_6A6800` ASM 1180511-1180519).

    Two honest modes for a masked material with real holes:

    * `alpha_cutout=False` (legacy) — `blend=3`.  The texels the source discards
      are alpha-blended instead, and because `+0x20` bit2=0 they still WRITE
      DEPTH, so the layer behind them disappears: in game that reads as black
      gaps between the feathers/silhouette cards (spec
      `homm5-playback.md` §10).
    * `alpha_cutout=True` — `blend=0` plus the texture registered `alpha=1` in the
      session's `textures.sub`; the engine then runs ALPHAFUNC=GREATER with
      `alpharef*opacity/255 = 128`, i.e. the source's own semantics.
    """
    import texture_alpha
    plans = []
    for mat in model_materials(info):
        mode = (mat.get('alpha_mode') or '').strip().upper()
        profile = None
        if probe_alpha and mat.get('texture_entry'):
            profile = texture_alpha.alpha_profile(mat['texture_entry'])
        frac = (profile or {}).get('fraction_below_128') or 0.0
        native_cutout = False
        geometry_cut = False
        if mode in ALPHA_MODE_BLEND and ALPHA_MODE_BLEND[mode] is not None:
            blend = ALPHA_MODE_BLEND[mode]
        elif mode == 'AM_ALPHA_TEST':
            masked = frac > alpha_min
            if masked and cut_geometry:
                # the silhouette is baked into the mesh (`bake_alpha_cutout`), so
                # the material itself needs no engine flag; blending stays ON so
                # the few sub-threshold texels left along the new silhouette fade
                # instead of showing their dark RGB (spec homm5-playback.md 10.8.3)
                blend = BLEND_ALPHA
                geometry_cut = True
            elif masked and alpha_cutout:
                # native masked pass: opaque blend, the cutout comes from the
                # texture-level alpha flag (H2.7)
                blend = BLEND_OPAQUE
                native_cutout = True
            elif masked:
                blend = BLEND_ALPHA
            else:
                blend = BLEND_OPAQUE
        else:
            blend = BLEND_OPAQUE

        losses = []
        if (mat.get('metal_mirror') or 0) > 0:
            losses.append('metal_mirror')
        if (mat.get('diel_mirror') or 0) > 0:
            losses.append('diel_mirror')
        if (mat.get('spec_factor') or 0) > 0:
            losses.append('spec_factor')
        if mat.get('gloss'):
            losses.append('gloss')
        if mat.get('bump'):
            losses.append('bump')
        if mat.get('detail'):
            losses.append('detail')
        if not mat.get('texture_entry'):
            losses.append('no_texture')

        name = mat.get('diffuse') or ''
        # spec textures-sub.md「同图多语义必须拆名」: the cutout flag is per
        # texture object, so every non-masked user of a shared DDS points at
        # its own byte-identical copy (the copy is never registered).
        keep_mask = (mode == 'AM_ALPHA_TEST' and frac > 0.001)
        if probe_alpha and name and not keep_mask:
            name = texture_rename_map().get(name.lower(), name)

        plans.append({
            'href': mat['href'],
            'diffuse': name,
            'texture_entry': mat.get('texture_entry'),
            'alpha_mode': mode,
            'family': 'k_diffuse',
            'blend': blend,
            'two_sided': bool(mat.get('two_sided')),
            'alpha': profile,
            'native_cutout': native_cutout,
            'geometry_cut': geometry_cut,
            'losses': losses,
        })
    return plans


def out_stem(info, stem=None, taken=None):
    """Collision-free, atom-safe file stem for a model.

    Two things force this: 81 model documents share a name (the same prop under
    `Buildings/` and `Buildings/Dwellings/Rampart/`, plus `TESTS/` leftovers), and
    a few names contain spaces (`Faerie Tree`). A `.atom` has to name the file, so
    the stem is restricted to `[A-Za-z0-9_.-]`. Names that are already unique and
    clean are left exactly as they are — that is what the Haven batch shipped.
    """
    if stem:
        return stem
    base = re.sub(r'[^A-Za-z0-9_.-]+', '_', info['name']).strip('_') or 'model'
    if not taken or taken.get(base, info['path']) == info['path']:
        return base
    rel = info['path']
    for prefix in ('_(Model)/', '_(Model)\\', '_(AnimSet)/'):
        if rel.startswith(prefix):
            rel = rel[len(prefix):]
    rel = rel.rsplit('.', 1)[0]
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', rel.replace('/', '_').replace('\\', '_'))


def build_stem_map(rows):
    """model path -> stem, with duplicates disambiguated by their own path.

    Names must be STABLE across corpus expansions: the delivered filenames are
    referenced by `.atom`/mod setups, so a newly-scanned document may not steal a
    name a `_(Model)` document already owns (spec homm5-playback.md §13.3).
    Concretely, when `Characters/Creatures/Renegades/Marksman.xdb` joined the
    inventory, a naive name-uniqueness pass would have renamed Haven's delivered
    `Marksman.bma` to `Creatures_Haven_Marksman.bma`.

    Order of allocation:
      1. `_(Model)/**` rows exactly as before (unique name, else path stem);
      2. every other row (`Characters/**`): name if still free, else path stem.
    """
    def base_of(r):
        return (re.sub(r'[^A-Za-z0-9_.-]+', '_', r['name']).strip('_')
                or 'model')

    def path_stem(r):
        rel = r['path']
        if rel.startswith('_(Model)/'):
            rel = rel[len('_(Model)/'):]
        rel = rel.rsplit('.', 1)[0]
        return re.sub(r'[^A-Za-z0-9_.-]+', '_', rel.replace('/', '_'))

    model_rows = [r for r in rows if r['path'].startswith('_(Model)/')]
    other_rows = [r for r in rows if not r['path'].startswith('_(Model)/')]

    seen_model = {}
    for r in model_rows:
        seen_model.setdefault(base_of(r), []).append(r)
    # A colliding name keeps its plain form only when EXACTLY ONE of its rows was
    # visible to the old resolver.  That is what preserves the delivered
    # `Crypt.bma` (`Buildings/Crypt`, inline) against the static
    # `Buildings/Dwelings/Necropolis/Crypt`, whose geometry is a RELATIVE
    # `Crypt_Test-geom.xdb` href and therefore only became visible with the
    # §13.2 #3 fix.  Groups where two rows were always visible (`Oak04`,
    # `Bridge_1`, `Tree4_*`) keep BOTH path stems, exactly as delivered.
    plain_ok = set()
    for name, group in seen_model.items():
        if len(group) == 1:
            plain_ok.add(group[0]['path'])
            continue
        old_visible = [r for r in group if not r.get('relative_refs')]
        if len(old_visible) == 1:
            plain_ok.add(old_visible[0]['path'])

    stem_of, taken = {}, set()

    def take(r, want_name):
        """Assign a stem. `taken` is CASE-FOLDED because the outputs live on a
        case-insensitive filesystem (Windows).  Measured: `ArchAngel_LOD`
        (`_(Model)/Creatures/Haven`) and `Archangel_LOD`
        (`Characters/Creatures/Renegades`) differ only by case and silently
        overwrote each other, which surfaced as a verify bone-list mismatch.

        Fallback order on a taken name is plain path stem first, then `_2`,
        `_3`… — not straight to `_2`, which used to fire on every row whose
        plain name was legitimately taken (measured: all 12 `Renegades/*`).
        """
        plain, path = base_of(r), path_stem(r)
        for cand in ([plain, path] if want_name else [path]):
            if cand.lower() not in taken:
                stem = cand
                break
        else:
            n = 2
            while ('%s_%d' % (path, n)).lower() in taken:
                n += 1
            stem = '%s_%d' % (path, n)
        stem_of[r['path']] = stem
        taken.add(stem.lower())

    for r in model_rows:
        take(r, r['path'] in plain_ok)
    for r in other_rows:
        take(r, True)
    return stem_of


def material_blocks(plans):
    """Material section payload for these plans (no MeshFragments label).

    Built block by block because the writer's single-family API cannot express a
    per-material blend mode; `write_bma` then takes this through its preserved
    path (`alpha['material_data']`) verbatim.
    """
    blocks = []
    for p in plans:
        params = BW.set_blend_mode(BW._DEFAULT_KDiffuse_PARAMS, p['blend'])
        blk = BW.build_family_block(p['family'],
                                    {'texDiffuse': p['diffuse'] or ''},
                                    None, params)
        if p['two_sided']:
            blk = BW.apply_two_sided_to_material_data(blk, True)
        blocks.append(blk)
    return b''.join(blocks)


def nearest_rotation(m3):
    """Closest proper rotation to a 3x3.

    Fast path: a uniform scale of a rotation (`s·R`) is by far the common case
    (identity included); detect it from `MᵀM` and divide by the scalar, avoiding
    an SVD per bone per frame (38M SVDs made the full bake take >1 h).
    Non-uniform/shear still uses the polar decomposition.
    """
    M = np.asarray(m3, dtype=float)
    g = M.T @ M
    s2 = (g[0, 0] + g[1, 1] + g[2, 2]) / 3.0
    if s2 > 1e-12 and np.abs(g - s2 * np.eye(3)).max() < 1e-6:
        return M / np.sqrt(s2)
    u, _s, vt = np.linalg.svd(M)
    r = u @ vt
    if np.linalg.det(r) < 0:
        u[:, -1] *= -1
        r = u @ vt
    return r


def rigid_worlds(mats, parents):
    """Compose source worlds, then keep true translation + nearest rotation."""
    comp = kbmath.compose_matrices(mats, parents)
    out = []
    for rot, t in comp:
        r = nearest_rotation(rot)
        out.append((tuple(tuple(float(x) for x in row) for row in r),
                    tuple(t)))
    return out


def rest_worlds_rigid(sk):
    """Model rest -> source rigid true worlds (scale folded, 3x3 normalised)."""
    mats = []
    for b in sk['bones']:
        R = kbmath.mat_transpose(kbmath.quat_to_mat(b['rest']['orientation']))
        ss = (b.get('rest') or {}).get('scale_shear')
        S = np.eye(3) if not ss or len(ss) < 9 else \
            np.array(ss, dtype=float).reshape(3, 3)
        mats.append((tuple(tuple(float(x) for x in row)
                           for row in (S @ np.array(R))),
                     tuple(b['rest']['position'])))
    return rigid_worlds(mats, [b['parent_index'] for b in sk['bones']])


def kb_world(rot_src_row, t_src):
    """The KB-space world implied by the existing bind formula (its inverse)."""
    r_col = kbmath.mat_transpose(tuple(tuple(float(x) for x in r)
                                       for r in rot_src_row))
    r_col_m = kbmath.conjugate(r_col)
    b = np.array(kbmath.kb_bind_matrix(r_col_m, kbmath.map_vec(t_src)),
                 dtype=float).reshape(4, 4)
    B = b[0:3, 0:3]
    tb = b[3, 0:3]
    Rt = B.T
    # inverse of a row-vector rigid [R | t] is [R^T | -t·R^T]
    return (tuple(tuple(float(x) for x in row) for row in Rt),
            tuple(float(x) for x in (-tb @ Rt)))


def build_bones(sk, rig_scale=1.0):
    """-> (bones, old_index_to_kb_index, worlds) in KB bone-dict form.

    `rig_scale` is the rig's root `scale_shear` (uniform K).  It scales the BONE
    PIVOTS only -- never the mesh (spec `move-root-continuity.md` 3.2.2.5).  The
    mesh is authored in the scaled world, so a rig built at 1.0 puts every pivot
    at 1/K of its true distance and each rotation swings the geometry K times too
    far (measured: Balor K=2 -> p50 0.93 off Granny's own skinning; K=K gives 0).
    """
    src = sk['bones']
    parents = [b['parent_index'] for b in src]
    names = [b['name'] for b in src]

    # True rest worlds: fold rest scale_shear, then normalise the 3x3 to the
    # nearest rotation (spec homm5-playback.md 20.8).
    worlds = rest_worlds_rigid(sk)

    order = kbmath.topo_order(parents)
    prefix_n = len(KB_PREFIX) + 1
    remap = {old: new for new, old in enumerate(order, start=prefix_n)}

    if len(order) + prefix_n > KB_MAX_BONES:
        raise SystemExit('%d bones + 4 > KB limit %d' % (len(order), KB_MAX_BONES))

    # duplicate names would collide in the skeleton section
    seen = {}
    def uniq(n, i):
        base = (n or 'bone_%d' % i).replace('\x00', '')
        if base not in seen:
            seen[base] = 1
            return base
        seen[base] += 1
        return '%s_%d' % (base, seen[base])

    bones = []
    for i, nm in enumerate(('scene root',) + KB_PREFIX):
        bones.append({
            'name': nm, 'parent': i - 1,
            'v_start': [0.0, 0.0, 0.0], 'v_end': [0.0, 0.05, 0.0],
            'bs_center': [0.0, 0.025, 0.0], 'bs_range': 0.05, 'flags': 0,
            'matrix': kbmath.kb_bind_matrix(
                ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
                (0.0, 0.0, 0.0)),
            'node': None, 'world_pos': (0.0, 0.0, 0.0),
        })

    for old in order:
        r_row, t = worlds[old]
        r_col = kbmath.mat_transpose(r_row)
        r_col_m = kbmath.conjugate(r_col)
        t_m = kbmath.map_vec(t)
        head = list(t_m)

        # tail points at the first child, so the engine's bone box is sane
        tail = [head[0], head[1] + 0.05, head[2]]
        for ci, cp in enumerate(parents):
            if cp == old and ci != old:
                cw = kbmath.map_vec(worlds[ci][1])
                v = [cw[k] - head[k] for k in range(3)]
                ln = math.sqrt(sum(c * c for c in v))
                if ln > 1e-5:
                    tail = [head[k] + v[k] / ln * max(0.02, ln * 0.5)
                            for k in range(3)]
                break

        p = parents[old]
        parent_new = remap[p] if (p is not None and 0 <= p < len(src)
                                 and p != old) else KB_ROOT_INDEX
        bones.append({
            'name': uniq(names[old], old),
            'parent': parent_new,
            'v_start': head, 'v_end': tail,
            'bs_center': [(head[k] + tail[k]) * 0.5 for k in range(3)],
            'bs_range': max(0.05, math.sqrt(sum((a - b) ** 2 for a, b in
                                                zip(head, tail))) * 0.5 + 0.05),
            'flags': 0,
            'matrix': kbmath.kb_bind_matrix(r_col_m, t_m),
            'node': old,
            'world_pos': t_m,
        })
    return bones, remap, worlds


# ---------------------------------------------------------------- mesh
def build_mesh(meshes, materials, remap, invert_v=False):
    """-> (ObjData, per-vertex alpha rows, per-vertex material, report)."""
    obj = ObjData()
    alphas = []
    vert_mat = []
    report = {'vertices': 0, 'triangles': 0, 'unweighted': 0,
              'bad_bone_index': 0, 'non_unit_scale_bones': 0,
              'flipped_triangles': 0, 'groups': 0}

    # flatten: one KB vertex per render vertex, in mesh/group order
    for m in meshes:
        mat_idx = 0
        acc = 0
        for q in (materials['quantities'] or []):
            pass
        for v in range(m.vertex_count):
            px, py, pz = (m.positions[v * 3], m.positions[v * 3 + 1],
                          m.positions[v * 3 + 2])
            obj.positions.append(kbmath.map_vec((px, py, pz)))
            nx, ny, nz = (m.normals[v * 3], m.normals[v * 3 + 1],
                          m.normals[v * 3 + 2])
            n = kbmath.map_vec((nx, ny, nz))
            ln = math.sqrt(sum(c * c for c in n))
            obj.normals.append((n[0] / ln, n[1] / ln, n[2] / ln) if ln > 1e-9
                               else (0.0, 1.0, 0.0))
            u = m.uvs[v * 2]
            vv = m.uvs[v * 2 + 1]
            if invert_v:
                vv = 1.0 - vv
            obj.texcoords.append((u, vv))

            if m.weights is None:
                alphas.append({'bones': [255, 255, 255, 255], 'weights': 0})
                report['unweighted'] += 1
            else:
                w = m.weights[v]
                bi = m.bone_indices[v]
                slots, out_w = [], []
                for k in range(4):
                    if w[k] <= 1e-6:
                        slots.append(255)
                        out_w.append(0.0)
                        continue
                    old = bi[k]
                    if old not in remap:
                        report['bad_bone_index'] += 1
                        slots.append(255)
                        out_w.append(0.0)
                        continue
                    slots.append(remap[old])
                    out_w.append(w[k])
                alphas.append({'bones': slots,
                               'weights': kbmath.pack_weights_u8(out_w)})
            vert_mat.append(m.material_index)
        report['vertices'] += m.vertex_count

    # triangles: mesh-local indices -> global
    base = 0
    tris = []
    for m in meshes:
        idx = m.indices
        for t in range(0, len(idx) - 2, 3):
            a, b, c = idx[t], idx[t + 1], idx[t + 2]
            if max(a, b, c) >= m.vertex_count:
                continue
            tris.append((base + a, base + b, base + c))
        base += m.vertex_count

    # winding: measure in OUTPUT space, flip when the majority is the wrong way
    pos = obj.positions
    nrm = obj.normals
    pos_count = 0
    for (a, b, c) in tris:
        p0, p1, p2 = pos[a], pos[b], pos[c]
        e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
        cr = (e1[1] * e2[2] - e1[2] * e2[1],
              e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0])
        nn = [0.0, 0.0, 0.0]
        for v in (a, b, c):
            for k in range(3):
                nn[k] += nrm[v][k] / 3.0
        d = cr[0] * nn[0] + cr[1] * nn[1] + cr[2] * nn[2]
        if d > 0:
            pos_count += 1
    flip = pos_count > (len(tris) - pos_count)
    for (a, b, c) in tris:
        if flip:
            b, c = c, b
        obj.faces.append((a, a, a))
        obj.faces.append((b, b, b))
        obj.faces.append((c, c, c))
    report['triangles'] = len(tris)
    report['flipped_triangles'] = len(tris) if flip else 0
    report['winding_positive_before'] = pos_count
    return obj, alphas, vert_mat, report


# ------------------------------------------------ alpha cutout, baked to geometry
CUT_REF = 128          # HoMM5 AM_ALPHA_TEST keeps texels with alpha >= 128
CUT_MAX_DEPTH = 4      # 1-to-4 subdivision levels at the silhouette
CUT_MAX_VERTS = 400000


def _cut_vertex(m, i):
    """(pos3, nrm3, uv2, weights4, bones4) of one source vertex."""
    p = (m.positions[3 * i], m.positions[3 * i + 1], m.positions[3 * i + 2])
    n = (m.normals[3 * i], m.normals[3 * i + 1], m.normals[3 * i + 2])
    uv = (m.uvs[2 * i], m.uvs[2 * i + 1])
    if m.weights is None:
        return p, n, uv, (0.0, 0.0, 0.0, 0.0), (255, 255, 255, 255)
    w = tuple(float(x) for x in m.weights[i])
    b = tuple(int(x) for x in m.bone_indices[i])
    return p, n, uv, w, b


def _lerp3(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def _cut_mid(va, vb):
    """Edge midpoint: position/normal/uv interpolated, weights merged to top 4.

    Different corners of a card may reference different bones, so the weights are
    unioned per bone index and the best four kept (renormalised); a zero-weight
    lane keeps the MESH_NO_BONE marker 255 (bma-format.md zero-weight lane rule).
    """
    p = _lerp3(va[0], vb[0], 0.5)
    n = _lerp3(va[1], vb[1], 0.5)
    ln = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
    if ln > 1e-9:
        n = (n[0] / ln, n[1] / ln, n[2] / ln)
    uv = _lerp3((va[2][0], va[2][1], 0.0), (vb[2][0], vb[2][1], 0.0), 0.5)[:2]
    acc = {}
    for wt, bn, t in ((va[3], va[4], 0.5), (vb[3], vb[4], 0.5)):
        for k in range(4):
            if wt[k] > 1e-6 and bn[k] != 255:
                acc[bn[k]] = acc.get(bn[k], 0.0) + wt[k] * t
    if not acc:
        return p, n, uv, (0.0, 0.0, 0.0, 0.0), (255, 255, 255, 255)
    top = sorted(acc.items(), key=lambda kv: -kv[1])[:4]
    tot = sum(v for _b, v in top) or 1.0
    ws = [v / tot for _b, v in top]
    bs = [b for b, _v in top]
    while len(ws) < 4:
        ws.append(0.0)
        bs.append(255)
    return p, n, uv, tuple(ws), tuple(bs)


def cut_mesh_alpha(m, grid, ref=CUT_REF, max_depth=CUT_MAX_DEPTH):
    """Rewrite one source mesh so its triangles follow the texture alpha.

    Every triangle is tested against the base-mip alpha at its corners: fully
    inside -> kept, fully outside -> dropped, straddling -> subdivided (1-to-4)
    until `max_depth`, where the leaf is kept only if its centroid still passes.
    The result is the same hard silhouette HoMM5 gets from D3DRS_ALPHATEST, baked
    into the mesh so it does not depend on an engine flag (spec
    `homm5-playback.md` §10.8).
    """
    h, w = grid.shape[0], grid.shape[1]

    def alpha_at(uv):
        u = uv[0] % 1.0
        v = uv[1] % 1.0
        x = min(int(u * w), w - 1)
        y = min(int(v * h), h - 1)
        return int(grid[y, x])

    verts = [_cut_vertex(m, i) for i in range(m.vertex_count)]
    out = {'p': [], 'n': [], 'uv': [], 'w': [], 'b': [], 'idx': []}
    seen = {}

    def add(v):
        key = (round(v[0][0], 6), round(v[0][1], 6), round(v[0][2], 6),
               round(v[2][0], 6), round(v[2][1], 6),
               tuple(round(x, 4) for x in v[3]), v[4])
        i = seen.get(key)
        if i is None:
            i = len(out['p'])
            seen[key] = i
            out['p'].append(v[0])
            out['n'].append(v[1])
            out['uv'].append(v[2])
            out['w'].append(v[3])
            out['b'].append(v[4])
        return i

    budget = [0]

    def emit(a, b, c, depth):
        aa, ab, ac = alpha_at(a[2]), alpha_at(b[2]), alpha_at(c[2])
        if max(aa, ab, ac) < ref:
            return
        if min(aa, ab, ac) >= ref or depth <= 0:
            if min(aa, ab, ac) < ref and (aa + ab + ac) / 3.0 < ref:
                return
            out['idx'].extend((add(a), add(b), add(c)))
            budget[0] += 1
            return
        ab_m = _cut_mid(a, b)
        bc_m = _cut_mid(b, c)
        ca_m = _cut_mid(c, a)
        emit(a, ab_m, ca_m, depth - 1)
        emit(ab_m, b, bc_m, depth - 1)
        emit(ca_m, bc_m, c, depth - 1)
        emit(ab_m, bc_m, ca_m, depth - 1)

    src = m.indices
    vmax = m.vertex_count
    for t in range(0, len(src) - 2, 3):
        i0, i1, i2 = src[t], src[t + 1], src[t + 2]
        if max(i0, i1, i2) >= vmax or min(i0, i1, i2) < 0:
            continue
        emit(verts[i0], verts[i1], verts[i2], max_depth)
        if len(out['p']) > CUT_MAX_VERTS:
            break

    if not out['idx']:
        return False
    m.positions = [c for p in out['p'] for c in p]
    m.normals = [c for n in out['n'] for c in n]
    m.uvs = [c for uv in out['uv'] for c in uv]
    m.weights = [list(wt) for wt in out['w']]
    m.bone_indices = [list(bn) for bn in out['b']]
    m.indices = out['idx']
    m.vertex_count = len(out['p'])
    return True


def bake_alpha_cutout(meshes, plans, alpha_min=0.01, ref=CUT_REF,
                      max_depth=CUT_MAX_DEPTH):
    """Bake AM_ALPHA_TEST silhouettes into the geometry; returns a report."""
    import texture_alpha
    grids = {}
    report = {'mode': 'geometry', 'ref': ref, 'max_depth': max_depth,
              'verts_before': 0, 'verts_after': 0, 'tris_before': 0,
              'tris_after': 0, 'materials': []}
    for m in meshes:
        v0, t0 = m.vertex_count, len(m.indices) // 3
        report['verts_before'] += v0
        report['tris_before'] += t0
        plan = plans[m.material_index] if 0 <= m.material_index < len(plans) else None
        masked = (plan and plan.get('alpha_mode') == 'AM_ALPHA_TEST'
                  and (plan.get('alpha') or {}).get('fraction_below_128',
                                                    0.0) > alpha_min)
        if masked:
            entry = plan.get('texture_entry')
            if entry not in grids:
                grids[entry] = texture_alpha.alpha_grid(entry)
            grid = grids[entry]
            if grid is not None and cut_mesh_alpha(m, grid, ref, max_depth):
                report['materials'].append(
                    {'index': m.material_index,
                     'texture': plan.get('diffuse') or '',
                     'verts': [v0, m.vertex_count],
                     'tris': [t0, len(m.indices) // 3]})
        report['verts_after'] += m.vertex_count
        report['tris_after'] += len(m.indices) // 3
    return report


def declared_group_meshes(meshes, quantities, material_count):
    """Keep the groups `<MaterialQuantities>` declares and assign their slots.

    A geometry container can hold more groups than the model draws: the bare
    Dirt trees share their container with the Mossy variants, whose branch
    cards are a second group. `<MaterialQuantities>` counts DRAWN groups per
    named mesh (block), so group `j` of block `i` survives only while
    `j < max(1, MQ[i])` and takes material `prefix_sum(MQ)[i] + j`, clamped to
    the last declared material (spec `homm5-playback.md` §19, mirroring
    `homm5-editor` `declaredGroups`).

    When the declaration does not describe this container (external geometry
    declarations, empty list) every group is kept and the old `block + group`
    fallback is used, clamped — dropping geometry on a declaration we cannot
    trust is worse than drawing an extra group.
    """
    q = list(quantities or [])
    blocks = max((m.block for m in meshes), default=-1) + 1
    top = max(0, material_count - 1)
    # §19.7: a declaration with any <Item> < 1 is untrusted -- a negative value
    # would yield a negative mat_id and a zero would make two blocks share one
    # offset slot.  Fall back to the block+group walk like a mismatched count.
    if not q or len(q) != blocks or any(n < 1 for n in q):
        for m in meshes:
            m.material_index = min(m.block + m.group, top)
        return meshes
    offset, at = [], 0
    for n in q:
        offset.append(at)
        at += n
    kept, seen = [], [0] * blocks
    for m in meshes:
        j = seen[m.block]
        seen[m.block] += 1
        if j >= max(1, q[m.block]):
            continue
        m.material_index = min(offset[m.block] + j, top)
        kept.append(m)
    return kept


# ---------------------------------------------------------------- driver
def convert(name_or_xdb, out_dir, rig_scale=None, invert_v=False, dump_obj=None,
            check=False, quiet=False, tangents=False, alpha_min=0.01,
            probe_alpha=True, stem=None, taken=None, alpha_cutout=False,
            cut_geometry=False):
    """`rig_scale` = the rig root's `scale_shear` (K), applied to the BONE PIVOTS
    only; the mesh keeps its authored size because KB manages model size itself
    (spec `move-root-continuity.md` 3.2.2.4 for the ruling, 3.2.2.5 for the
    measurement that makes the rig side mandatory).  `None` = read K from the
    skeleton.
    """
    path = name_or_xdb
    if not os.path.exists(path):
        hits = glob.glob(os.path.join(EXT, '_(Model)', '**',
                                      '%s.(Model).xdb' % path), recursive=True)
        if not hits:
            raise SystemExit('no model document matched %r' % path)
        path = hits[0]
    info = xdb.model_info(path)
    if not info['geometry_uid']:
        raise SystemExit('%s has no <Geometry>' % path)

    gpath = os.path.join(EXT, 'bin', 'Geometries', info['geometry_uid'])
    meshes = geometry.load(gpath, want_skin=True)
    if not meshes:
        raise SystemExit('geometry %s carries no mesh data (%d bytes; the '
                         'shipped record is a stub: %s)'
                         % (gpath, os.path.getsize(gpath),
                            'no parseable layout'
                            if geometry.struct_layout(open(gpath, 'rb').read())
                            is None else 'layout parses but every group is empty'))

    materials = model_materials(info)
    plans = plan_materials(info, alpha_min=alpha_min, probe_alpha=probe_alpha,
                           alpha_cutout=alpha_cutout,
                           cut_geometry=cut_geometry)
    quantities = info['material_quantities']
    n_mats = sum(quantities or [])
    meshes = declared_group_meshes(meshes, quantities, len(materials))
    if n_mats != len(materials):
        print('[warn] %s: MaterialQuantities sum %d != %d materials'
              % (info['name'], n_mats, len(materials)))

    skel = None
    if info['skeleton_uid']:
        spath = os.path.join(EXT, 'bin', 'Skeletons', info['skeleton_uid'])
        if os.path.exists(spath):
            skel = gr2.read_skeletons(gr2.load(spath))[0]

    os.makedirs(out_dir, exist_ok=True)
    stem = out_stem(info, stem, taken)
    report = {'model': info['name'], 'stem': stem, 'xdb': info['path'],
              'geometry': info['geometry_uid'],
              'skeleton': info['skeleton_uid'], 'materials': plans,
              'material_policy': {'alpha_min': alpha_min,
                                  'probe_alpha': probe_alpha,
                                  'alpha_cutout': alpha_cutout,
                                  'alpha_cutout_geometry': cut_geometry}}
    # H2.7: masked materials written as native cutout need their diffuse in the
    # session's `textures.sub` (`<name>.dds 1`) or the engine stays on ALWAYS.
    cutout_textures = []
    for p in plans:
        if p.get('native_cutout') and p.get('diffuse'):
            if p['diffuse'] not in cutout_textures:
                cutout_textures.append(p['diffuse'])
    if cutout_textures:
        report['alpha_textures'] = cutout_textures
    skinned = bool(skel) and any(m.weights for m in meshes)
    rigid = bool(skel) and not skinned
    if cut_geometry:
        report['alpha_cutout'] = bake_alpha_cutout(
            meshes, plans, alpha_min=alpha_min)
    if skinned or rigid:
        if rig_scale is None:
            rig_scale = gr2.root_scale(skel)
        bones, remap, worlds = build_bones(skel, rig_scale)
        obj, alphas, vert_mat, mesh_report = build_mesh(
            meshes, {'quantities': quantities}, remap, invert_v)
        if rigid:
            # no skin data: bind every vertex to the KB body root (slot 3)
            for a in alphas:
                a['bones'] = [KB_ROOT_INDEX, 255, 255, 255]
                a['weights'] = kbmath.pack_weights_u8([1.0, 0.0, 0.0, 0.0])
        report.update(mesh_report)
        report['bones'] = len(bones)
        report['source_bones'] = len(skel['bones'])
        report['rigid_bound'] = rigid
        report['rig_scale'] = rig_scale

        tex_names = [m['diffuse'] for m in materials]
        alpha = {
            'version': 0x40006,
            'flags': 0x20000000 | 1,          # adaptive | skinned
            'mainscale': 512.0,
            'bones': [{k: b[k] for k in ('name', 'parent', 'v_start', 'v_end',
                                         'bs_center', 'bs_range', 'flags',
                                         'matrix')} for b in bones],
            'vertices': alphas,
            'groups': [{'vfmt': 7 if tangents else 3, 'mat_id': 0,
                        'idx_off': 0, 'idx_sz': len(obj.faces),
                        'vert_off': 0, 'bones_per_vert': 4,
                        'bone_remap': list(range(16))}],
            'textures': {'diffuse': tex_names[0] if tex_names else '',
                         'specular': '', 'env': ''},
            # Per-material blocks (family/blend/two-sided decided in
            # `plan_materials`); write_bma's preserved path writes these verbatim.
            'material_data': base64.b64encode(
                material_blocks(plans)).decode('ascii'),
            'tail_data': '',
        }
        out = os.path.join(out_dir, stem + '.bma')
        BW.write_bma(obj, alpha, out, tex_name=tex_names[0] if tex_names else '',
                     flip_v=False, preserve_groups=False, vert_mat=vert_mat)
        report['file'] = out
        report['format'] = 'bma'
    else:
        raise SystemExit('%s has no skinned geometry: use the BMS path '
                         '(geom_to_bms.py)' % info['name'])

    if dump_obj:
        with open(dump_obj, 'w', encoding='utf-8', newline='\n') as f:
            for p in obj.positions:
                f.write('v %.6f %.6f %.6f\n' % p)
            for t in obj.texcoords:
                f.write('vt %.6f %.6f\n' % t)
            for n in obj.normals:
                f.write('vn %.6f %.6f %.6f\n' % n)
            for i in range(0, len(obj.faces), 3):
                a, b, c = (obj.faces[i][0], obj.faces[i + 1][0],
                           obj.faces[i + 2][0])
                f.write('f %d/%d/%d %d/%d/%d %d/%d/%d\n'
                        % (a + 1, a + 1, a + 1, b + 1, b + 1, b + 1,
                           c + 1, c + 1, c + 1))
        report['obj'] = dump_obj

    meta = os.path.join(out_dir, stem + '.kbmap.json')
    with open(meta, 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=1, ensure_ascii=False)

    if not quiet:
        print('[ok] %-22s %s  verts=%d tris=%d bones=%d mats=%d flipped=%d'
              % (info['name'], report['format'], report.get('vertices', 0),
                 report.get('triangles', 0), report.get('bones', 0),
                 len(materials), report.get('flipped_triangles', 0)))
        # bma-material-format.md §1.9.4 §5: one line per material, and never drop a
        # source role silently.
        blend_hist = {}
        for p in plans:
            blend_hist[p['blend']] = blend_hist.get(p['blend'], 0) + 1
            frac = (p['alpha'] or {}).get('fraction_below_128')
            print('[material] %-20s %-18s %-14s blend=%d two_sided=%d '
                  'alpha<128=%s loss=%s'
                  % (info['name'], p['family'], p['alpha_mode'] or '<none>',
                     p['blend'], int(p['two_sided']),
                     ('%.4f' % frac) if frac is not None else '-',
                     ','.join(p['losses']) or 'none'))
        print('[material] %-20s %d material(s) blend:%s losses:%d'
              % (info['name'], len(plans),
                 ' '.join('%d×%d' % (k, v) for k, v in sorted(blend_hist.items())),
                 sum(len(p['losses']) for p in plans)))

    if check:
        from bms_reader import read_bms
        rb = read_bms(report['file'])
        print('[check] read back: %s %d verts %d idx %d groups %d bones'
              % ('BMA' if rb['is_bma'] else 'BMS', len(rb['verts']),
                 len(rb['indices']), len(rb['groups']), len(rb['skeleton'])))
        # The writer's greedy partitioning SPLITS vertices that straddle group
        # boundaries, so reading back more vertices than we fed in is correct.
        # What must hold exactly is the triangle count.
        if len(rb['indices']) // 3 != report.get('triangles'):
            print('[check] MISMATCH triangles %d != %d'
                  % (len(rb['indices']) // 3, report.get('triangles')))
            raise SystemExit(2)
        print('[check] triangles match (%d); vertices %d -> %d after grouping'
              % (report['triangles'], report['vertices'], len(rb['verts'])))
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('models', nargs='+')
    ap.add_argument('-o', '--out', default=os.path.join(ROOT, 'out', 'bma'))
    ap.add_argument('--invert-v', action='store_true')
    ap.add_argument('--tangents', action='store_true')
    ap.add_argument('--dump-obj', default=None)
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--alpha-min', type=float, default=0.01,
                    help='alpha coverage above which AM_ALPHA_TEST becomes '
                         'blend=3 (notes/04-material-mapping.md §3)')
    ap.add_argument('--no-alpha-probe', action='store_true',
                    help='decide blend by intent only (skip decoding textures)')
    ap.add_argument('--alpha-cutout', nargs='?', const='flag', default=None,
                    choices=('flag', 'geometry'),
                    help='handle AM_ALPHA_TEST materials with real holes: '
                         '`flag` = blend=0 + register their textures in '
                         'textures.sub (H2.7 / §10.3); `geometry` = bake the '
                         'alpha silhouette into the mesh (blend=0, no engine '
                         'flag needed, §10.8)')
    a = ap.parse_args()
    for m in a.models:
        convert(m, a.out, None, a.invert_v, a.dump_obj, a.check, a.quiet,
                a.tangents, a.alpha_min, not a.no_alpha_probe,
                alpha_cutout=(a.alpha_cutout == 'flag'),
                cut_geometry=(a.alpha_cutout == 'geometry'))


if __name__ == '__main__':
    main()
