"""Assemble the deliverable and check it as an installed player would see it.

Deliverable layout (nothing else is created):

    homm5/delivery/haven/
        models/    <Name>.bma   (skinned)   <Name>.bms   (static)
        anim/      <Name>_<set>_<clip>.bsa
        texture/   <Name>.dds
        manifest.json

`manifest.json` is the single source of truth for the deployment step: it lists,
per model, the bone count, the clip files with their frame counts, and the texture
files — and the material block inside each written file is re-read here to prove
the names it stores exist in `texture/`. A name mismatch is a black model in game,
so it is checked rather than assumed.

Usage:
    python -B tools/build_delivery.py [-o delivery/all]
    python -B tools/build_delivery.py -o delivery/all \
        --cms out/full/cms --bsa-v22 out/full/bsa_v22

`--cms` / `--bsa-v22` are opt-in: without them the legacy v2.0 delivery is
produced byte-for-byte as before (spec homm5-playback.md §14/§15).
With `--bsa-v22`, anim/ is copied from that directory by BASENAME (the old code
copied clip["file"]'s absolute path, which made any override ineffective).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import bms_reader             # noqa: E402
import bsa_io                 # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('-o', '--out', default=os.path.join(ROOT, 'delivery', 'haven'))
    ap.add_argument('--bma', default=os.path.join(ROOT, 'out', 'bma'))
    ap.add_argument('--bms', default=os.path.join(ROOT, 'out', 'bms'))
    ap.add_argument('--bsa', default=os.path.join(ROOT, 'out', 'bsa'))
    ap.add_argument('--texture', default=os.path.join(ROOT, 'delivery', 'all', 'texture'))
    ap.add_argument('--cms', default=None, metavar='DIR',
                    help='directory of collision_<stem>.cms files (default: none, '
                         'legacy delivery without CMS)')
    ap.add_argument('--bsa-v22', default=None, metavar='DIR',
                    help='directory of v2.2 .bsa files; anim/ is copied from here '
                         'by basename (default: none, copy clip["file"] verbatim)')
    a = ap.parse_args()

    dirs = {k: os.path.join(a.out, k) for k in ('models', 'anim', 'texture')}
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)

    tex = {}
    for p in sorted(glob.glob(os.path.join(a.texture, '*.dds'))):
        dst = os.path.join(dirs['texture'], os.path.basename(p))
        if os.path.abspath(p) != os.path.abspath(dst):
            shutil.copy2(p, dst)
        tex[os.path.basename(p)] = os.path.getsize(p)
    # Case-folded index: the pack is resolved by a Windows game, and the texture
    # pool can end up holding `horse.dds` while a manifest names `Horse.dds`
    # (measured 2026-11-23: 20 hero models, 38 materials).  An exact-name check
    # reported those as "not in texture/", i.e. a false black-model alarm.
    tex_lower = {}
    for name in tex:
        tex_lower.setdefault(name.lower(), name)
    case_only = set()

    # Optional new inputs.  Both indexes are case-folded: the delivery tree
    # lives on a case-insensitive filesystem (spec §13.4.2 item 2/5).
    cms_index = {}
    if a.cms:
        for p in glob.glob(os.path.join(a.cms, '*.cms')):
            cms_index.setdefault(os.path.basename(p).lower(), p)
    v22_index = {}
    if a.bsa_v22:
        for p in glob.glob(os.path.join(a.bsa_v22, '*.bsa')):
            v22_index.setdefault(os.path.basename(p).lower(), p)

    models = []
    missing_tex = []
    expected_missing = []
    missing_cms = []
    missing_v22 = []
    for src_dir, ext in ((a.bma, '.bma'), (a.bms, '.bms')):
        for p in sorted(glob.glob(os.path.join(src_dir, '*' + ext))):
            name = os.path.basename(p)[:-len(ext)]
            dst = os.path.join(dirs['models'], os.path.basename(p))
            shutil.copy2(p, dst)
            collision = None
            if a.cms:
                cms_name = 'collision_' + name + '.cms'
                src_cms = cms_index.get(cms_name.lower())
                if src_cms:
                    dst_cms = os.path.join(dirs['models'], cms_name)
                    shutil.copy2(src_cms, dst_cms)
                    collision = {'file': 'models/' + cms_name,
                                 'bytes': os.path.getsize(dst_cms)}
                else:
                    missing_cms.append(name)
            rb = bms_reader.read_bms(dst)
            meta_path = os.path.join(src_dir, name + '.kbmap.json')
            meta = {}
            if os.path.exists(meta_path):
                with open(meta_path, encoding='utf-8') as fh:
                    meta = json.load(fh)
            # A source material can point at a texture the paks never shipped
            # (measured: `T-river`, `Twigs_Global` use inline dev materials naming
            # T-river.dds / Tree1.dds / Tree2.dds, none of which exists in any pak).
            # The converter already recorded that as the `no_texture` loss, so a
            # name that appears there is expected, not a mapping mistake.
            declared = {(m.get('diffuse') or '').lower()
                        for m in meta.get('materials', [])
                        if 'no_texture' in (m.get('losses') or [])}
            names = [n for n in (rb.get('tex_names') or []) if n]
            for n in names:
                if n in tex:
                    continue
                if n.lower() in tex_lower:
                    case_only.add((n, tex_lower[n.lower()]))
                    continue
                (expected_missing if n.lower() in declared else
                 missing_tex).append((name, n))
            entry = {
                'name': name, 'format': ext[1:],
                'file': 'models/' + os.path.basename(p),
                'bytes': os.path.getsize(dst),
                'vertices': len(rb['verts']),
                'triangles': len(rb['indices']) // 3,
                'fragments': len(rb['groups']),
                'bones': len(rb['skeleton']) if rb['is_bma'] else 0,
                'textures': names,
                'materials': meta.get('materials', []),
                'version': rb['version'],
                'flags': rb['flags'],
                'source_geometry': meta.get('geometry'),
                'source_skeleton': meta.get('skeleton'),
            }
            if collision:
                entry['collision'] = collision['file']
                entry['collision_bytes'] = collision['bytes']
            if rb['is_bma']:
                clips_path = os.path.join(a.bsa, name + '.clips.json')
                clips = []
                if os.path.exists(clips_path):
                    with open(clips_path, encoding='utf-8') as fh:
                        clips = json.load(fh).get('clips', [])
                anim = []
                for c in clips:
                    src = c['file']
                    if a.bsa_v22:
                        # with an explicit v2.2 source, never fall back to the
                        # original clip["file"] (v2.0) -- that would silently
                        # ship a mixed-version anim/ directory.
                        mapped = v22_index.get(os.path.basename(src).lower())
                        if not mapped:
                            missing_v22.append((name, os.path.basename(src)))
                            continue
                        src = mapped
                    if not os.path.exists(src):
                        continue
                    dst_bsa = os.path.join(dirs['anim'], os.path.basename(src))
                    shutil.copy2(src, dst_bsa)
                    clip_entry = {'kind': c['clip'], 'set': c['set'],
                                  'source_uid': c['uid'],
                                  'file': 'anim/' + os.path.basename(src),
                                  'bytes': os.path.getsize(dst_bsa),
                                  'frames': c['frames'], 'bones': c['bones'],
                                  'seconds': round(c['duration'], 3),
                                  'tracked_bones': c['tracked_bones']}
                    if a.bsa_v22:
                        clip_entry['version'] = '2.2'
                        clip_entry['anim_boxes'] = 3
                    anim.append(clip_entry)
                entry['clips'] = anim
            models.append(entry)

    manifest = {
        'pipeline': 'homm5/tools (pure python)',
        'source': 'Heroes of Might and Magic V: Tribes of the East, data/data.pak',
        'notes': ['notes/01-formats.md', 'notes/02-kb-mapping.md'],
        'axis_map': 'KB(x,y,z) = (x, z, y) * scale; det = -1, triangle winding '
                    'measured and normalised in output space',
        'scale': 1.0,
        'formats': {'skinned': 'bma + bsa per clip', 'static': 'bms'},
        'collision': ('models/collision_<stem>.cms' if a.cms else None),
        'anim_version': ('2.2' if a.bsa_v22 else '2.0'),
        'anim_boxes': (3 if a.bsa_v22 else 0),
        'models': models,
        'texture_count': len(tex),
        'texture_bytes': sum(tex.values()),
    }
    with open(os.path.join(a.out, 'manifest.json'), 'w', encoding='utf-8') as fh:
        json.dump(manifest, fh, indent=1, ensure_ascii=False)

    # `fr-porting-contract.md` §9: the package root carries FR_TIMING.md,
    # generated/updated in the same build from the written frame counts.
    import emit_fr_timing
    emit_fr_timing.write(a.out, manifest,
                         command='homm5/tools/build_delivery.py')

    # Delivery must equal the manifest: a file left over from an earlier bake is a
    # file nothing references.  2026-10-30: after the §12 clip fix, 102 stale
    # `.bsa` (e.g. `Angel_LOD_arena_*.bsa`, from the run where that LOD borrowed
    # the whole base set) survived here because this tool only ever copied in.
    # `texture/` is not pruned: with the default arguments the source pool IS this
    # directory, so a prune there would delete the fetch cache.
    # Case-folded, because the delivery directory lives on a case-insensitive
    # filesystem and `glob` returns the name the entry was CREATED with.  An
    # earlier bake created `Archangel_LOD.bma`; the new manifest says
    # `ArchAngel_LOD.bma`, so an exact comparison deleted the freshly copied file
    # (measured 2026-11-23: manifest listed 1606, delivery held 1605).
    keep = {'models': {os.path.basename(m['file']).lower() for m in models},
            'anim': {os.path.basename(c['file']).lower()
                     for m in models for c in m.get('clips') or []}}
    # CMS files are copied into models/ but are not referenced by `file`, so
    # without this they would be pruned as stale on the very next delivery run.
    for m in models:
        if m.get('collision'):
            keep['models'].add(os.path.basename(m['collision']).lower())
    pruned = 0
    for key in ('models', 'anim'):
        for p in glob.glob(os.path.join(dirs[key], '*')):
            if os.path.basename(p).lower() not in keep[key]:
                os.remove(p)
                pruned += 1
    if pruned:
        print('pruned %d stale file(s) from models/ and anim/' % pruned)

    n_bma = sum(1 for m in models if m['format'] == 'bma')
    n_bms = len(models) - n_bma
    n_clips = sum(len(m.get('clips', [])) for m in models)
    total = sum(os.path.getsize(os.path.join(dp, f))
                for dp, _dn, fn in os.walk(a.out) for f in fn)
    print('%s: %d model(s) (%d bma / %d bms), %d clip(s), %d texture(s), %.1f MB'
          % (a.out, len(models), n_bma, n_bms, n_clips, len(tex), total / 1048576.0))
    if expected_missing:
        print('[warn] %d material texture name(s) are not shipped by HoMM5 '
              '(recorded as the `no_texture` loss in the manifests):'
              % len(expected_missing))
        for name, n in expected_missing:
            print('   %-24s %s' % (name, n))
    if case_only:
        print('[warn] %d texture name(s) match only after case folding '
              '(Windows lookup is case-insensitive):' % len(case_only))
        for n, real in sorted(case_only):
            print('   %-24s -> %s' % (n, real))
    if missing_tex:
        print('%d material texture name(s) NOT in texture/ and NOT declared as '
              'missing:' % len(missing_tex))
        for name, n in missing_tex:
            print('   %-24s %s' % (name, n))
        return 1
    print('every material texture name resolves to a file in texture/ (or is a '
          'declared source gap)')
    if missing_cms:
        print('[error] %d model(s) have no collision_<stem>.cms in --cms %s:'
              % (len(missing_cms), a.cms))
        for name in missing_cms[:20]:
            print('   %s' % name)
        if len(missing_cms) > 20:
            print('   ... and %d more' % (len(missing_cms) - 20))
    if missing_v22:
        print('[error] %d clip(s) have no v2.2 BSA in --bsa-v22 %s:'
              % (len(missing_v22), a.bsa_v22))
        for name, bsa in missing_v22[:20]:
            print('   %-32s %s' % (name, bsa))
        if len(missing_v22) > 20:
            print('   ... and %d more' % (len(missing_v22) - 20))
    return 1 if (missing_cms or missing_v22) else 0


if __name__ == '__main__':
    sys.exit(main())
