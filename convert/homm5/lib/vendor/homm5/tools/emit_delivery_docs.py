#!/usr/bin/env python3
"""Emit the two hand-off artefacts a modder needs, from the build itself.

1. `delivery/textures.sub.add` — the `textures.sub` rows every delivered texture
   needs so the engine's alpha test (`ALPHAFUNC=5 GREATER`) arms for it
   (`.trellis/spec/backend/textures-sub.md` §9-§11).
2. `out/full/alpha_rows.json` — the same data with per-texture numbers, used to
   write `delivery/MANUAL_STEPS_v*.md` without hand-counting.

Both `.bma` (skinned) and `.bms` (static) manifests are scanned: a masked static
prop needs the same row as a masked creature (2026-10-31, `homm5-playback.md`
H2.7.2).

Where the decision comes from (not guessed):

* the source material says `AM_ALPHA_TEST` (`homm5/out/full/bma/*.kbmap.json`,
  written by `geom_to_bma.plan_materials` from the `.xdb`), and
* the delivered `.dds` actually carries an alpha channel with texels below the
  cut threshold (`alpha.has_alpha`, `alpha.fraction_below_128 > 0`).
  A row for a fully opaque texture is a no-op, so it is not emitted; it is
  listed separately (`no_alpha` / `no_transparent_texels`).

A texture already present in the base game table needs no row and is skipped
(`--base-table`, extracted read-only from `data/data.kfs`).

Usage:
    python -B homm5/tools/emit_delivery_docs.py
    python -B homm5/tools/emit_delivery_docs.py --bma-dir homm5/out/bma
"""
from __future__ import annotations

import argparse
import collections
import glob
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # homm5/
REPO = os.path.dirname(ROOT)


def read_base_table(path):
    """`name.dds<ws>0|1` rows -> {stem_lower: alpha}. '//' and '@' lines are skipped."""
    out = {}
    if not path or not os.path.exists(path):
        return out
    with io.open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith('//') or s.startswith('@'):
                continue
            m = re.match(r'^(\S+?)(?:\.dds)?\s+([01])\s*$', s, re.I)
            if m:
                out[m.group(1).lower()] = m.group(2)
    return out


def collect(dirs):
    need = collections.OrderedDict()     # stem -> info
    no_transparent = []
    no_channel = []
    other = collections.Counter()
    files = []
    for bma_dir in dirs:
        files.extend(sorted(glob.glob(os.path.join(bma_dir, '*.kbmap.json'))))
    for p in files:
        with io.open(p, encoding='utf-8') as fh:
            d = json.load(fh)
        unit = d.get('model') or os.path.basename(p).replace('.kbmap.json', '')
        for m in d.get('materials') or []:
            mode = m.get('alpha_mode') or ''
            other[mode] += 1
            if mode != 'AM_ALPHA_TEST':
                continue
            name = (m.get('diffuse') or '').strip()
            if not name:
                continue
            stem = re.sub(r'\.dds$', '', name, flags=re.I).lower()
            a = m.get('alpha') or {}
            if not a.get('has_alpha'):
                no_channel.append({'texture': name, 'unit': unit})
                continue
            frac = a.get('fraction_below_128')
            if not frac:
                no_transparent.append({'texture': name, 'unit': unit, 'max_alpha': a.get('max_alpha')})
                continue
            rec = need.setdefault(stem, {
                'texture': name, 'units': [], 'fraction_below_128': frac,
                'min_alpha': a.get('min_alpha'), 'max_alpha': a.get('max_alpha'),
            })
            if unit not in rec['units']:
                rec['units'].append(unit)
    return files, need, no_transparent, no_channel, other


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--bma-dir', default=os.path.join(ROOT, 'out', 'full', 'bma'))
    ap.add_argument('--bms-dir', default=os.path.join(ROOT, 'out', 'full', 'bms'),
                    help='static meshes too: their AM_ALPHA_TEST materials need the '
                         'same rows (2026-10-31; before this they were never scanned '
                         'and could never be cut)')
    ap.add_argument('--base-table', default=os.path.join(ROOT, 'out', 'full',
                                                         'base_textures_sub.txt'))
    ap.add_argument('--out-add', default=os.path.join(ROOT, 'delivery',
                                                      'textures.sub.add'))
    ap.add_argument('--out-json', default=os.path.join(ROOT, 'out', 'full',
                                                       'alpha_rows.json'))
    a = ap.parse_args(argv)

    base = read_base_table(a.base_table)
    dirs = [a.bma_dir] + ([a.bms_dir] if a.bms_dir and os.path.isdir(a.bms_dir) else [])
    files, need, no_transparent, no_channel, modes = collect(dirs)

    rows, already, lowprio = [], [], []
    spaced = []
    for stem, rec in need.items():
        if stem in base:
            already.append(stem)
            continue
        if rec['fraction_below_128'] < 0.001:
            lowprio.append(stem)
        if re.search(r'\s', rec['texture']):
            # `textures.sub` is whitespace separated: a name with a space cannot be
            # written as a row without guessing at quoting rules.  Reported, not
            # emitted.
            spaced.append(rec['texture'])
            continue
        rows.append((rec['texture'], stem, rec))

    rows.sort(key=lambda r: r[1])

    width = max([len(t) for t, _, _ in rows] + [30]) + 2
    os.makedirs(os.path.dirname(a.out_add), exist_ok=True)
    with io.open(a.out_add, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('// ============================================================\n')
        fh.write('// HoMM5 -> KB v1  alpha cutout registry (textures.sub)\n')
        fh.write('// HOW TO USE: APPEND these entries to the END of the table you\n')
        fh.write('//   are already using.  Keep the existing rows and the\n')
        fh.write("//   '@HEAD ... alpha' line intact; do NOT overwrite the file\n")
        fh.write('//   with this fragment.  If you build a NEW file, put this line\n')
        fh.write('//   first:  @HEAD                                   alpha\n')
        fh.write('// ------------------------------------------------------------\n')
        fh.write('// %d rows.  Key = texture basename (lower case, with .dds).\n' % len(rows))
        fh.write('// alpha=1 arms the engine alpha test: ALPHAFUNC=5 GREATER at\n')
        fh.write('//   ALPHAREF 128 (textures-sub.md 9-10).  alpha=0 means ALWAYS\n')
        fh.write('//   (no cutout) for that texture.\n')
        fh.write('// Lower case on purpose: the engine lower-cases the name before\n')
        fh.write('//   the lookup (textures-sub.md 10.10).\n')
        fh.write('// ------------------------------------------------------------\n')
        for tex, stem, _ in rows:
            fh.write('%-*s1\n' % (width, tex.lower()))

    data = {
        'bma_dir': os.path.relpath(a.bma_dir, REPO).replace('\\', '/'),
        'bms_dir': os.path.relpath(a.bms_dir, REPO).replace('\\', '/'),
        'kbmap_count': len(files),
        'material_alpha_modes': dict(modes),
        'rows': [{'texture': t, 'stem': s,
                  'fraction_below_128': r['fraction_below_128'],
                  'min_alpha': r['min_alpha'], 'max_alpha': r['max_alpha'],
                  'units': r['units']} for t, s, r in rows],
        'row_count': len(rows),
        'already_in_base_table': already,
        'name_with_space': sorted(spaced),
        'nearly_opaque': lowprio,
        'alpha_test_without_alpha_channel': no_channel,
        'alpha_test_without_transparent_texels': no_transparent,
    }
    os.makedirs(os.path.dirname(a.out_json), exist_ok=True)
    with io.open(a.out_json, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)

    print('kbmaps           : %d' % len(files))
    print('alpha modes      : %s' % dict(modes))
    print('rows written     : %d  -> %s' % (len(rows), os.path.relpath(a.out_add, REPO)))
    print('already in base  : %d' % len(already))
    print('nearly opaque    : %d' % len(lowprio))
    print('no alpha channel : %d' % len(no_channel))
    print('no transparent px: %d' % len(no_transparent))
    print('name has a space : %d  (not emitted; textures.sub is whitespace separated)'
          % len(spaced))
    print('json             : %s' % os.path.relpath(a.out_json, REPO))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
