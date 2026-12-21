"""Build the HoMM5 model inventory from the extracted `<Model>` documents.

The corpus is TWO parallel trees, not one (spec homm5-playback.md §13):

    _(Model)/Creatures/<family>/X.(Model).xdb   new-style, mirrored by _(AnimSet)/
    Characters/Creatures/<family>/X.xdb         old-style, AnimSet beside the model

Only the first was scanned until 2026-11-22, which silently dropped 161 documents
— every ToE faction added after the base game (Stronghold, Fortress), the second
upgrade tier, campaign Renegades, the H5A1 neutrals, and the Dungeon roster that
still ships old-style (`Hydra`, `Priestess`, `Rider`, …).  Filename suffixes are
not a usable filter either: `EarthElemental_death.xdb` and `PanzerKlein_Model.xdb`
are real `<Model>` documents.  So the rule is now "root element is `<Model>`".

Usage:
  python -B tools/inventory.py                 # whole library -> out/model_inventory.json
  python -B tools/inventory.py --filter Haven  # console summary only

Output rows are `xdb.model_info` dicts plus resolved paths to the geometry and
skeleton binaries, so later stages never re-parse the XML chain.
"""
from __future__ import annotations

import argparse, glob, json, os, re, sys

import xdb

ROOT = xdb.EXTRACT_ROOT
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'out')

# `<Model>` documents live in these two trees; both are walked (see module doc).
MODEL_TREES = ('_(Model)', 'Characters')

_ROOT_TAG = re.compile(r'<\s*([A-Za-z_][\w.:-]*)')


def _root_tag(path):
    """Local name of the document's root element, from its first 8 KiB.

    A full `ElementTree` parse of every `.xdb` under `Characters/` costs seconds
    per thousand files for a single tag name; the prolog is tiny and fixed, so a
    header read is enough.  Falls back to `None` when the head is ambiguous.
    """
    with open(path, 'rb') as fh:
        head = fh.read(8192)
    if head.startswith(b'\xef\xbb\xbf'):                 # UTF-8 BOM
        head = head[3:]
    s = head.decode('utf-8', 'replace')
    while True:
        s = s.lstrip()
        if s.startswith('<!--'):                         # comment
            end = s.find('-->')
            if end < 0:
                return None
            s = s[end + 3:]
        elif s.startswith('<?') or s.startswith('<!'):    # declaration / doctype
            end = s.find('>')
            if end < 0:
                return None
            s = s[end + 1:]
        else:
            break
    m = _ROOT_TAG.match(s)
    return m.group(1).split('}')[-1] if m else None


def iter_model_docs(root=ROOT):
    """Every `<Model>` document, `_(Model)` first (naming stability, §13.3)."""
    for tree in MODEL_TREES:
        base = os.path.join(root, tree)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, files in os.walk(base):
            dirnames.sort()
            for f in sorted(files):
                if not f.lower().endswith('.xdb'):
                    continue
                p = os.path.join(dirpath, f)
                try:
                    if _root_tag(p) != 'Model':
                        continue
                except OSError:
                    continue
                yield p


def bin_path(kind, uid):
    if not uid:
        return None
    return 'bin/%s/%s' % (kind, uid)



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--filter', default=None, help='substring of the model path')
    ap.add_argument('--out', default=os.path.join(OUT, 'model_inventory.json'))
    a = ap.parse_args()

    rows, errors = [], []
    for path in iter_model_docs():
        try:
            info = xdb.model_info(path)
        except Exception as exc:
            errors.append({'path': path, 'error': str(exc)})
            continue
        if not info['geometry_uid']:
            continue                      # material/texture docs that slipped in
        info['geometry_path'] = bin_path('Geometries', info['geometry_uid'])
        info['skeleton_path'] = bin_path('Skeletons', info['skeleton_uid'])
        info['geometry_exists'] = bool(info['geometry_path']) and os.path.exists(
            os.path.join(ROOT, info['geometry_path']))
        info['skeleton_exists'] = bool(info['skeleton_path']) and os.path.exists(
            os.path.join(ROOT, info['skeleton_path']))
        rows.append(info)

    rows.sort(key=lambda r: r['path'])
    print('models with geometry: %d   parse errors: %d' % (len(rows), len(errors)))
    print('  geometry binary present : %d' % sum(1 for r in rows if r['geometry_exists']))
    print('  skeleton binary present : %d' % sum(1 for r in rows if r['skeleton_exists']))
    print('  skinned (has <Skeleton>): %d' % sum(1 for r in rows if r['skeleton_uid']))
    print('  static (no skeleton)    : %d' % sum(1 for r in rows if not r['skeleton_uid']))

    if a.filter:
        rx = a.filter.lower()
        sel = [r for r in rows if rx in r['path'].lower()]
        print('\n[filter %r] %d models' % (a.filter, len(sel)))
        for r in sel[:60]:
            size = r['size'] or (0, 0, 0)
            print('  %-58s h=%5.2f meshes=%d skel=%s'
                  % (r['path'][:58], size[2], r['num_meshes'],
                     'yes' if r['skeleton_uid'] else 'no '))
        return

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump({'root': ROOT, 'rows': rows, 'errors': errors}, f, indent=1)
    print('wrote', a.out)


if __name__ == '__main__':
    main()
