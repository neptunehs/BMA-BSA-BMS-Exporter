"""Rebuild HoMM5 BSA clips as KB v2.2 with 3 skinned anim boxes.

Inputs (read-only):
    <project>/out/full/bsa/*.clips.json     clip records (model/stem/file/bones)
    <project>/out/full/bsa/*.bsa            original v2.0 clips -- NEVER rewritten
    <project>/out/full/bma/<model>.bma      paired skinned mesh for box generation

Outputs:
    <project>/out/full/bsa_v22/<stem>.bsa   v2.2 copies, original bytes unchanged
    <project>/out/full/anim_boxes_report.json

The boxes come from `scripts/bsa_anim_boxes.py::write_anim_boxes(source="skinned")`
(spec .trellis/spec/backend/bsa-format.md "生成契约" and homm5-playback.md §15).
The original v2.0 `bsa/` directory is only ever read, so it remains a rollback point.

Usage:
    python -B rebuild_bsa_boxes.py                        # all clips -> bsa_v22/
    python -B rebuild_bsa_boxes.py --filter ArchAngel_LOD --limit 3 -v
    python -B rebuild_bsa_boxes.py --dry-run              # read/compute, write nothing
    python -B rebuild_bsa_boxes.py --clips-dir DIR --out DIR --bsa-dir DIR
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
REPO = os.path.dirname(PROJECT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import bsa_anim_boxes as ab  # noqa: E402
import bsa_io  # noqa: E402

DEFAULT_FULL = os.path.join(PROJECT, 'out', 'full')
DEFAULT_BSA = os.path.join(DEFAULT_FULL, 'bsa')
DEFAULT_BMA = os.path.join(DEFAULT_FULL, 'bma')
DEFAULT_OUT = os.path.join(DEFAULT_FULL, 'bsa_v22')
DEFAULT_OUT_REPORT = os.path.join(DEFAULT_FULL, 'anim_boxes_report.json')


def readback_boxes(path):
    """Parse the v2.2 tail: (version_lo, count, boxes) from raw bytes."""
    with open(path, 'rb') as fh:
        data = fh.read()
    ver = struct.unpack_from('<I', data, 0)[0]
    fc, bc = struct.unpack_from('<II', data, 8)
    stride = bc * 28 + 4
    base = 20 + fc * stride
    if base + 76 > len(data):
        return ver >> 16, None, [], 'truncated v2.2 tail'
    count = struct.unpack_from('<I', data, base)[0]
    boxes = []
    for i in range(min(count, 8)):
        off = base + 4 + i * 24
        mn = struct.unpack_from('<3f', data, off)
        mx = struct.unpack_from('<3f', data, off + 12)
        boxes.append((mn, mx))
    return ver >> 16, count, boxes, ''


def verify_v22(path, expect_fc, expect_bc):
    hdr, frames = bsa_io.read_bsa(path)
    issues = []
    if hdr['version_lo'] != 2 or hdr['version_hi'] != 2:
        issues.append('version=%d.%d' % (hdr['version_hi'], hdr['version_lo']))
    if hdr['frame_count'] != expect_fc or hdr['bone_count'] != expect_bc:
        issues.append('frames/bones=%d/%d want %d/%d'
                      % (hdr['frame_count'], hdr['bone_count'], expect_fc, expect_bc))
    if len(frames) != expect_fc:
        issues.append('readback frames=%d want %d' % (len(frames), expect_fc))
    ver_lo, count, boxes, err = readback_boxes(path)
    if err:
        issues.append(err)
    if count != 3:
        issues.append('box_count=%r' % count)
    if len(boxes) != 3:
        issues.append('parsed boxes=%d' % len(boxes))
    for i, (mn, mx) in enumerate(boxes):
        if any(a > b for a, b in zip(mn, mx)):
            issues.append('box%d min>max: %r / %r' % (i, mn, mx))
    return {
        'ok': not issues,
        'issues': issues,
        'version_lo': hdr['version_lo'],
        'version_hi': hdr['version_hi'],
        'version_packed': hdr['version_packed'],
        'box_count': count,
        'boxes': [{'min': list(mn), 'max': list(mx)} for mn, mx in boxes],
        'frames': hdr['frame_count'], 'bones': hdr['bone_count'],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Rewrite HoMM5 v2.0 BSA clips into v2.2 with 3 skinned anim boxes.')
    ap.add_argument('--clips-dir', action='append', default=None, metavar='DIR',
                    help='directory holding *.clips.json (repeatable; default: '
                         '<full>/bsa and <full>)')
    ap.add_argument('--bsa-dir', default=DEFAULT_BSA,
                    help='original v2.0 BSA directory, read-only (default: %(default)s)')
    ap.add_argument('--bma-dir', default=DEFAULT_BMA,
                    help='paired BMA directory (default: %(default)s)')
    ap.add_argument('--out', default=DEFAULT_OUT,
                    help='output directory for v2.2 BSA (default: %(default)s)')
    ap.add_argument('--out-report', default=DEFAULT_OUT_REPORT,
                    help='output JSON report (default: %(default)s)')
    ap.add_argument('--filter', action='append', default=[], metavar='SUBSTR',
                    help='only clips whose stem/model contains SUBSTR (case-insensitive, repeatable)')
    ap.add_argument('--limit', type=int, default=0, metavar='N',
                    help='process at most N clips (0 = all)')
    ap.add_argument('--dry-run', action='store_true',
                    help='read + compute boxes; write no BSA and no report')
    ap.add_argument('-v', '--verbose', action='store_true', help='print every clip')
    a = ap.parse_args(argv)

    clip_dirs = a.clips_dir or [DEFAULT_BSA, DEFAULT_FULL]
    clip_files = []
    for d in clip_dirs:
        clip_files.extend(sorted(glob.glob(os.path.join(d, '*.clips.json'))))
    clip_files = sorted(set(os.path.abspath(p) for p in clip_files))

    # Windows is case-insensitive; the clips.json model name may differ in case
    # from the written BMA (spec homm5-playback.md §13.4.2 item 2).
    bma_index = {}
    for p in glob.glob(os.path.join(a.bma_dir, '*.bma')):
        bma_index.setdefault(os.path.basename(p).lower(), p)

    jobs = []
    for cp in clip_files:
        with open(cp, encoding='utf-8') as fh:
            doc = json.load(fh)
        model = doc.get('model') or ''
        for c in doc.get('clips', []):
            stem = c.get('stem') or ''
            if a.filter:
                needles = [n.lower() for n in a.filter]
                if not any(n in stem.lower() or n in model.lower() for n in needles):
                    continue
            jobs.append((cp, model, c))
    jobs.sort(key=lambda t: (t[2].get('stem') or '', t[0]))
    if a.limit > 0:
        jobs = jobs[:a.limit]

    if not a.dry_run:
        os.makedirs(a.out, exist_ok=True)

    entries = []
    seen = set()
    for cp, model, c in jobs:
        stem = c.get('stem') or ''
        entry = {
            'clip': stem, 'model': model, 'kind': c.get('clip'),
            'set': c.get('set'), 'clips_json': cp,
            'status': 'ok', 'detail': '',
        }
        if stem.lower() in seen:
            entry['status'] = 'skipped'
            entry['detail'] = 'duplicate clip stem (case-insensitive)'
            entries.append(entry)
            continue
        seen.add(stem.lower())

        src = c.get('file') or ''
        if not os.path.isfile(src):
            alt = os.path.join(a.bsa_dir, os.path.basename(src))
            if os.path.isfile(alt):
                entry['detail'] = 'clip file path remapped to --bsa-dir'
                src = alt
            else:
                entry['status'] = 'skipped'
                entry['detail'] = 'source BSA not found: %s' % (c.get('file') or '<none>')
                entries.append(entry)
                print('[skip] %-46s %s' % (stem, entry['detail']))
                continue
        bma = bma_index.get((model + '.bma').lower())
        if not bma:
            entry['status'] = 'skipped'
            entry['detail'] = 'no paired BMA for model %r' % model
            entries.append(entry)
            print('[skip] %-46s %s' % (stem, entry['detail']))
            continue

        entry.update({'source_bsa': src, 'bma': bma,
                      'frames': c.get('frames'), 'bones': c.get('bones'),
                      'source_bones': c.get('bones'), 'bma_bones': None,
                      'source': 'skinned'})
        try:
            hdr, frames = bsa_io.read_bsa(src)
            if not frames:
                raise ValueError('BSA has no frames')
            # make_boxes is called explicitly so the report records the boxes
            # actually used; write_anim_boxes recomputes them identically.
            boxes = ab.make_boxes(src, bma, hdr, frames, source='skinned')
            state = ab.load_bma(bma)
            entry['bma_bones'] = state.get('nbone')
            if hdr['bone_count'] < state['nbone']:
                entry['detail'] = ('BSA bone_count %d < BMA %d; missing bones kept '
                                   'at identity local by bsa_anim_boxes'
                                   % (hdr['bone_count'], state['nbone']))
                print('[warn] %-46s %s' % (stem, entry['detail']))
            elif hdr['bone_count'] > state['nbone']:
                entry['detail'] = ('BSA bone_count %d > BMA %d; extra slots ignored'
                                   % (hdr['bone_count'], state['nbone']))
                print('[warn] %-46s %s' % (stem, entry['detail']))
            entry['computed_boxes'] = [
                {'min': [float(v) for v in mn], 'max': [float(v) for v in mx]}
                for mn, mx in boxes]
            entry['frames_actual'] = len(frames)
            entry['bones_actual'] = hdr['bone_count']
            dst = os.path.join(a.out, os.path.basename(src))
            if not a.dry_run:
                ab.write_anim_boxes(dst, src, bma, hdr, frames, source='skinned')
                rb = verify_v22(dst, hdr['frame_count'], hdr['bone_count'])
                entry['readback'] = rb
                entry['out_bsa'] = dst
                entry['bytes'] = os.path.getsize(dst)
                if not rb['ok']:
                    entry['status'] = 'failed'
                    entry['detail'] = 'readback failed: %s' % rb['issues']
                    print('[FAIL] %-46s %s' % (stem, entry['detail']))
                    entries.append(entry)
                    break
        except Exception as exc:
            entry['status'] = 'failed'
            entry['detail'] = 'box generation failed: %s' % exc
            print('[FAIL] %-46s %s' % (stem, entry['detail']))
            entries.append(entry)
            break
        if a.verbose:
            print('[ ok] %-46s %3d frames / %3d bones' % (stem, len(frames), hdr['bone_count']))
        entries.append(entry)

    written = sum(1 for e in entries if e['status'] == 'ok' and not a.dry_run)
    summary = {
        'tool': 'homm5/tools/rebuild_bsa_boxes.py',
        'source': 'skinned',
        'clips_dirs': clip_dirs,
        'bsa_dir': a.bsa_dir,
        'bma_dir': a.bma_dir,
        'out_dir': a.out,
        'dry_run': a.dry_run,
        'selected': len(jobs),
        'written': written,
        'skipped': sum(1 for e in entries if e['status'] == 'skipped'),
        'failed': sum(1 for e in entries if e['status'] == 'failed'),
        'warnings': sum(1 for e in entries if e['detail'] and e['status'] == 'ok'),
        'entries': entries,
    }
    if not a.dry_run:
        os.makedirs(os.path.dirname(os.path.abspath(a.out_report)), exist_ok=True)
        with open(a.out_report, 'w', encoding='utf-8') as fh:
            json.dump(summary, fh, indent=1, ensure_ascii=False)
        print('report: %s' % a.out_report)
    print('selected %d / written %d / skipped %d / failed %d / warnings %d'
          % (summary['selected'], summary['written'], summary['skipped'],
             summary['failed'], summary['warnings']))
    return 1 if summary['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
