"""Emit `FR_TIMING.md` for the homm5 delivery package (fr-porting-contract.md §9).

One row per delivered clip: unit | role | clip | fc | fr | duration (s) |
origin | note.  `fc` comes from the manifest's `frames` (the written `.bsa`),
`fr` is derived as `frames / seconds` (the source duration) so the atom's
`/fr:` preserves that duration, and `duration = fc / BASE`.

Usage:
  python -B homm5/tools/emit_fr_timing.py [--manifest PATH] [--out PATH]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                 # homm5/


def fmt_num(x):
    """Integer when exact, else up to 3 decimals (no rounding to an integer)."""
    if x is None:
        return ''
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    return ('%.3f' % x).rstrip('0').rstrip('.')


def write(out_dir, manifest, command='homm5/tools/build_delivery.py', date=None):
    date = date or datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')
    rows = []
    tbd = []
    for m in manifest.get('models') or []:
        unit = m.get('name') or ''
        for c in m.get('clips') or []:
            frames = c.get('frames')
            seconds = c.get('seconds')
            clip = os.path.basename(c.get('file') or '')
            role = c.get('kind') or ''
            note = 'set=%s' % c.get('set', '') if c.get('set') else ''
            if not frames or not seconds:
                rows.append((unit, role, clip, frames or '', 'TBD', 'TBD',
                             'source(H5)', (note + ' TBD: fc/seconds').strip()))
                tbd.append('%s %s: missing fc/seconds' % (unit, role))
                continue
            # round BASE to the written precision first, then make SCALED
            # exactly 2 x the written BASE (contract: SCALED = 2 x BASE).
            base = float(fmt_num(frames / float(seconds)))
            fr = '%s:%s' % (fmt_num(base), fmt_num(base * 2.0))
            dur = frames / base
            rows.append((unit, role, clip, str(frames), fr,
                         ('%.3f' % dur), 'source(H5)', note))

    lines = [
        '# FR_TIMING — homm5 delivery/all',
        '',
        '- generated: %s by `%s`' % (date, command),
        '- source: Heroes of Might and Magic V: Tribes of the East, data/data.pak',
        '- scope: fr:BASE:SCALED and the duration it implies; nothing else',
        '',
        '## Timing',
        '',
        '| unit | role | clip | fc | fr | duration (s) | origin | note |',
        '|---|---|---|---|---|---|---|---|',
    ]
    for r in rows:
        lines.append('| %s | %s | %s | %s | %s | %s | %s | %s |' % r)
    lines += [
        '',
        '## Source duration',
        '',
        '- this package: `homm5/delivery/all/manifest.json` (`clips[].frames`, '
        '`clips[].seconds` = source duration); spec `fr-porting-contract.md` §2/§9.',
        '- formula: `T = fc / BASE`; `SCALED = 2 × BASE`.',
        '',
        '## TBD',
        '',
    ]
    if tbd:
        lines += ['- %s — owner: homm5 pipeline' % x for x in tbd]
    else:
        lines.append('- none')
    lines.append('')
    path = os.path.join(out_dir, 'FR_TIMING.md')
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write('\n'.join(lines))
    return path, len(rows), len(tbd)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', default=os.path.join(ROOT, 'delivery', 'all', 'manifest.json'))
    ap.add_argument('--out', default=os.path.join(ROOT, 'delivery', 'all'))
    a = ap.parse_args(argv)
    with open(a.manifest, encoding='utf-8') as fh:
        manifest = json.load(fh)
    path, n, tbd = write(a.out, manifest,
                         command='homm5/tools/emit_fr_timing.py')
    print('wrote %s: %d clip row(s), %d TBD' % (path, n, tbd))
    return 0


if __name__ == '__main__':
    sys.exit(main())
