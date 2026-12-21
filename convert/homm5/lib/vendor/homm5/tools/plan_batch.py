"""Size the full-corpus job before running it: models, clips, duplicates, disk.

Answers the questions that decide how to batch:
  * how many models are skinned vs static;
  * how many clips in total, and how many DISTINCT (skeleton, animation) pairs —
    a `.bsa` depends only on those two plus fps, so identical pairs can be written
    once and copied, which is the difference between a long job and a short one;
  * how many distinct textures and their total size (the delivery's disk cost).

Usage: python -B tools/plan_batch.py [--filter Haven]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import gr2                     # noqa: E402
import gr2_to_bsa as G2S       # noqa: E402
import xdb                     # noqa: E402

EXT = xdb.EXTRACT_ROOT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--filter', default=None)
    ap.add_argument('--inventory', default=os.path.join(ROOT, 'out',
                                                        'model_inventory.json'))
    a = ap.parse_args()
    with open(a.inventory, encoding='utf-8') as fh:
        rows = json.load(fh)['rows']
    if a.filter:
        rows = [r for r in rows if a.filter in r['path']]

    skinned = [r for r in rows if r['skeleton_uid'] and r['geometry_exists']]
    static = [r for r in rows if not r['skeleton_uid'] and r['geometry_exists']]
    print('models: %d skinned + %d static = %d'
          % (len(skinned), len(static), len(rows)))

    pairs = {}
    clips_total = 0
    no_clips = []
    frames_total = 0
    for r in skinned:
        clips = G2S.clips_of(r['name'])
        if not clips:
            no_clips.append(r['name'])
            continue
        for c in clips:
            key = (r['skeleton_uid'], c['uid'])
            clips_total += 1
            if key in pairs:
                pairs[key]['models'] += 1
                continue
            pairs[key] = {'models': 1, 'name': r['name'], 'kind': c['kind'],
                          'uid': c['uid']}
    print('clips referenced: %d, distinct (skeleton,animation): %d  (%.1fx reuse)'
          % (clips_total, len(pairs),
             clips_total / float(len(pairs)) if pairs else 0))
    print('skinned models with no AnimSet: %d %s'
          % (len(no_clips), no_clips[:6]))

    tex = {}
    for r in rows:
        try:
            info = xdb.model_info(os.path.join(EXT, r['path']))
        except Exception:
            continue
        import geom_to_bma as G2B
        for mat in G2B.model_materials(info):
            e = mat.get('texture_entry')
            if e:
                tex[e] = mat.get('diffuse')
    print('distinct textures: %d' % len(tex))

    # frame estimate for the distinct clips (decode is the real cost)
    total_frames = 0
    durations = []
    for key, v in pairs.items():
        p = os.path.join(EXT, 'bin', 'animations', v['uid'])
        if not os.path.exists(p):
            continue
        try:
            anim = gr2.read_animations(gr2.load(p))[0]
        except Exception:
            continue
        d = anim['duration'] or 0.0
        durations.append(d)
        total_frames += max(2, int(round(d * 30)) + 1)
    print('distinct clips readable: %d, total frames to sample: %d, '
          'est. bytes %.1f MB (28 B/bone/frame, bone counts differ)'
          % (len(durations), total_frames, total_frames * 100 * 28 / 1048576.0))


if __name__ == '__main__':
    main()
