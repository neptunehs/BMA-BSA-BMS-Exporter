"""Turn `out/full/batch_report.json` into something a human reads.

Groups the corpus the way the game's data does — creature factions first, then the
world-prop families — and prints counts, bone-count range, material losses and any
error, so a bad group is visible as a group and not as one line in 1100.

Usage: python -B tools/report.py [--report out/full/batch_report.json]
                                 [--manifest delivery/all/manifest.json]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def group_of(source):
    parts = source.replace('\\', '/').split('/')
    if len(parts) >= 3 and parts[1] == 'Creatures':
        return 'Creatures/' + parts[2]
    if len(parts) >= 2:
        return parts[1]
    return '(root)'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--report', default=os.path.join(ROOT, 'out', 'full',
                                                     'batch_report.json'))
    ap.add_argument('--manifest', default=os.path.join(ROOT, 'delivery', 'all',
                                                       'manifest.json'))
    a = ap.parse_args()
    with open(a.report, encoding='utf-8') as fh:
        rep = json.load(fh)

    groups = collections.defaultdict(lambda: {
        'models': 0, 'bma': 0, 'bms': 0, 'bones': [], 'verts': 0, 'tris': 0,
        'materials': 0, 'clips': 0, 'losses': collections.Counter(),
        'errors': 0})
    for rec in rep.get('models', []):
        g = groups[group_of(rec.get('source', ''))]
        g['models'] += 1
        if rec.get('format') == 'bma':
            g['bma'] += 1
        elif rec.get('format') == 'bms':
            g['bms'] += 1
        if rec.get('bones'):
            g['bones'].append(rec['bones'])
        g['verts'] += rec.get('vertices') or 0
        g['tris'] += rec.get('triangles') or 0
        g['materials'] += rec.get('materials') or 0
        for l in rec.get('losses') or []:
            g['losses'][l] += 1
        if rec.get('error'):
            g['errors'] += 1

    clip_count = collections.Counter()
    if os.path.exists(a.manifest):
        with open(a.manifest, encoding='utf-8') as fh:
            man = json.load(fh)
        by_stem = {m['name']: m for m in man.get('models', [])}
        for rec in rep.get('models', []):
            m = by_stem.get(rec.get('stem'))
            if m:
                clip_count[group_of(rec.get('source', ''))] += len(
                    m.get('clips') or [])

    print('%-28s %5s %5s %5s %6s %9s %9s %6s %5s %4s'
          % ('group', 'model', 'bma', 'bms', 'bones', 'verts', 'tris', 'mat',
             'clip', 'err'))
    tot = collections.Counter()
    for name in sorted(groups):
        g = groups[name]
        bones = ('%d-%d' % (min(g['bones']), max(g['bones']))) if g['bones'] else '-'
        print('%-28s %5d %5d %5d %6s %9d %9d %6d %5d %4d'
              % (name, g['models'], g['bma'], g['bms'], bones, g['verts'],
                 g['tris'], g['materials'], clip_count.get(name, 0),
                 g['errors']))
        for k in ('models', 'bma', 'bms', 'verts', 'tris', 'materials',
                  'errors'):
            tot[k] += g[k]
        tot['clips'] += clip_count.get(name, 0)

    print('%-28s %5d %5d %5d %6s %9d %9d %6d %5d %4d'
          % ('TOTAL', tot['models'], tot['bma'], tot['bms'], '',
             tot['verts'], tot['tris'], tot['materials'], tot['clips'],
             tot['errors']))

    losses = collections.Counter()
    for g in groups.values():
        losses.update(g['losses'])
    if losses:
        print('\nmaterial losses (no KB equivalent; reported, not dropped):')
        for k, v in losses.most_common():
            print('   %-22s %4d material(s)' % (k, v))

    errs = rep.get('errors') or []
    if errs:
        by_stage = collections.Counter(e['stage'] for e in errs)
        print('\nerrors by stage: %s' % dict(by_stage))
        for e in errs[:25]:
            print('   [%s] %-28s %s' % (e['stage'], e.get('stem'),
                                        e.get('error', '')[:110]))
        if len(errs) > 25:
            print('   ... %d more (see the json)' % (len(errs) - 25))

    v = rep.get('verify') or {}
    if v:
        print('\nverify: %d ok, %d with problems'
              % (v.get('ok', 0), v.get('bad_count', 0)))
        for s in v.get('bad') or []:
            print('   bad: %s' % s)
    t = rep.get('textures') or {}
    if t:
        print('textures: %d wanted, %d written, %d missing'
              % (t.get('wanted', 0), t.get('written', 0),
                 t.get('missing_count', 0)))
        for name, entry in (t.get('missing') or [])[:10]:
            print('   missing: %s  (%s)' % (name, entry))
    print('\nelapsed: %ss' % rep.get('elapsed_seconds'))


if __name__ == '__main__':
    main()
