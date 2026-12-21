"""Build one KB `.cms` collision box per converted HoMM5 model.

Inputs (all read-only):
    <project>/out/full/batch_report.json   models[] -> stem / source / format
    <project>/extract/toe/**/*.xdb         Geometry <Center>/<Size> and
                                           AIGeometry <AABBCenter>/<AABBHalfSize>
    <project>/out/full/bma/*.bma           only stems with a written BMA
    <project>/out/full/bms/*.bms           only stems with a written BMS

Outputs:
    <project>/out/full/cms/collision_<stem>.cms
    <project>/out/full/cms_report.json

Box source (spec cms-format.md「碰撞盒取值权威：AIGeometry」, 2026-12-06):
    1. AIGeometry  AABBCenter ± AABBHalfSize  (the original game's own proxy)
    2. same-directory `<Stem>-geom-AI.xdb`     (when the Geometry xdb's ref is
       empty / unresolved / zero half-size -- 26 models in the current corpus)
    3. no box -> skip and report `no_aigeometry` (KB degrades to "no collision";
       the render AABB is NOT a unit collision box -- it measures ~2x the
       original body box, see the spec's evidence 3)
    4. render `Geometry Center ± Size/2` only with --allow-aabb-fallback
       (explicit opt-in, off by default)
    axis swap (x,y,z) -> (x,z,y), no sign flip.  A missing field is REPORTED
    and the model is skipped; no box is ever guessed.

Usage:
    python -B build_cms.py                       # write out/full/cms/ + report
    python -B build_cms.py --limit 5 --filter Imp --filter ArchAngel_LOD
    python -B build_cms.py --dry-run             # inspect only, write nothing
    python -B build_cms.py --report X --out DIR --extract-root DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
REPO = os.path.dirname(PROJECT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import cms_reader  # noqa: E402
import cms_writer  # noqa: E402
import xdb  # noqa: E402


DEFAULT_REPORT = os.path.join(PROJECT, 'out', 'full', 'batch_report.json')
DEFAULT_EXTRACT = os.path.join(PROJECT, 'extract', 'toe')
DEFAULT_OUT = os.path.join(PROJECT, 'out', 'full', 'cms')
DEFAULT_BMA = os.path.join(PROJECT, 'out', 'full', 'bma')
DEFAULT_BMS = os.path.join(PROJECT, 'out', 'full', 'bms')


def _doc_of_model(path, root):
    doc = xdb.load(path)
    model = doc if xdb.localname(doc) == 'Model' else None
    if model is None:
        for elem in doc.iter():
            if xdb.localname(elem) == 'Model':
                model = elem
                break
    return doc, model


def _aabb_from(center, half):
    """center ± half, componentwise, with min<=max regardless of sign."""
    lo, hi = [], []
    for c, h in zip(center, half):
        a, b = c - h, c + h
        lo.append(min(a, b))
        hi.append(max(a, b))
    return tuple(lo), tuple(hi)


def _ai_with_aabb(root_elem):
    """The AIGeometry element that actually carries AABBCenter.

    The inline form nests a real ``<AIGeometry ObjectRecordID=…>`` inside an
    ``<AIGeometry id="item_…">`` wrapper (measured on KeyMasterTent), so a
    direct-child-only check on the id wrapper would wrongly report "no box".
    """
    for elem in root_elem.iter():
        if (xdb.localname(elem) == 'AIGeometry'
                and xdb.first_child(elem, 'AABBCenter') is not None):
            return elem
    return None


def _ai_element(ai_ref, docs, root, base_dir):
    """Resolve the AIGeometry element holding real AABB fields.

    Three measured spellings (research/homm5-collision-fields.md):
      * ``href="X-geom-AI.xdb#xpointer(/AIGeometry)"`` -> separate document
      * ``href="#n:inline(AIGeometry)" id="item_…"`` -> another element in the
        SAME document (the href wrapper itself has no AABB fields; the target
        element is a CHILD of an id-bearing wrapper)
      * bare ``<AIGeometry/>`` -> no box at all
    Returns (element, source_tag) or (None, reason).
    """
    href = (ai_ref.get('href') or '').strip()
    pathpart = href.split('#', 1)[0]
    if pathpart and not pathpart.startswith('#'):
        target = xdb.resolve_href(href, root, base=base_dir)
        if os.path.isfile(target):
            doc = xdb.load(target)
            elem = _ai_with_aabb(doc)
            if elem is not None:
                return elem, 'ai_file:' + os.path.relpath(target, root).replace('\\', '/')
        return None, 'ai_href_unresolved:' + href

    ref_id = ai_ref.get('id')
    if ref_id:
        for doc in docs:
            for elem in doc.iter():
                if elem.get('id') == ref_id:
                    hit = _ai_with_aabb(elem)
                    if hit is not None:
                        return hit, 'ai_inline'
        return None, 'ai_inline_unresolved:' + ref_id

    # No href/id: accept a single unambiguous inline AIGeometry with real fields.
    cands = []
    for doc in docs:
        for elem in doc.iter():
            if (xdb.localname(elem) == 'AIGeometry'
                    and xdb.first_child(elem, 'AABBCenter') is not None):
                cands.append(elem)
    if len(cands) == 1:
        return cands[0], 'ai_inline_unique'
    if len(cands) > 1:
        return None, 'ai_inline_ambiguous:%d' % len(cands)
    return None, 'ai_empty'


def _sibling_ai_box(src_dir, stem, ai_index=None):
    """`<Stem>-geom-AI.xdb` -> ((center, half), tag).

    The `<Geometry>` xdb's `<AIGeometry>` ref is empty/unresolved for 895 of
    1606 delivered models even when the AI file exists next to the model
    (spec cms-format.md「碰撞盒取值权威：AIGeometry」evidence 2/rule 2).
    Lookup order: the model xdb's own directory first, then a **unique**
    same-stem file anywhere in the extract tree (24 measured); more than one
    match is reported as ambiguous, never guessed.
    Returns (None, reason|None); never guesses a box.
    """
    try:
        names = os.listdir(src_dir)
    except OSError:
        names = []
    want = (stem + '-geom-AI.xdb').lower()
    for n in names:
        if n.lower() == want:
            return _box_from_ai_file(os.path.join(src_dir, n), 'ai_sibling')
    if ai_index:
        hits = ai_index.get(stem.lower()) or []
        if len(hits) == 1:
            return _box_from_ai_file(hits[0], 'ai_sibling_tree')
        if len(hits) > 1:
            return None, 'ai_ambiguous:%d' % len(hits)
    return None, None


def _box_from_ai_file(path, tag):
    try:
        doc = xdb.load(path)
    except Exception:
        return None, 'ai_sibling_unreadable'
    el = _ai_with_aabb(doc)
    if el is None:
        return None, 'ai_sibling_no_aabb'
    c = xdb.point(xdb.first_child(el, 'AABBCenter'))
    h = xdb.point(xdb.first_child(el, 'AABBHalfSize'))
    if not any(abs(v) > 1e-12 for v in h):
        return None, 'ai_sibling_zero_halfsize'
    return (c, h), tag


def box_for_model(rec, root, bma_dir, bms_dir, allow_aabb=False, ai_index=None):
    """Return (kb_box, source_tag, h5_box, diag) or (None, tag, None, diag)."""
    ext = '.bma' if rec.get('format') == 'bma' else '.bms'
    src_dir = bma_dir if ext == '.bma' else bms_dir
    stem = rec['stem']
    product = os.path.join(src_dir, stem + ext)
    if not os.path.isfile(product):
        return None, 'missing', None, 'no product %s' % product

    source = rec.get('source') or ''
    if not source:
        return None, 'missing', None, 'no source xdb in batch_report'
    src = source if os.path.isabs(source) else os.path.join(root, *source.replace('\\', '/').split('/'))
    if not os.path.isfile(src):
        return None, 'missing', None, 'source xdb not found: %s' % src

    try:
        info = xdb.model_info(src, root)
        doc, model = _doc_of_model(src, root)
    except Exception as exc:  # malformed source -> report, never guess
        return None, 'missing', None, 'model_info failed: %s' % exc

    geo_el = xdb.first_child(model, 'Geometry') if model is not None else None
    geo_sec = xdb._resolve_section(geo_el, root, 'Geometry',
                                   base=os.path.dirname(src)) if geo_el is not None else None
    geo_docs = [doc]
    if geo_sec is not None and geo_sec is not doc:
        geo_docs.append(geo_sec)
    geo = xdb.unwrap(xdb.first_child(geo_sec, 'Geometry'), 'Geometry') if geo_sec is not None else None
    if geo is None:
        geo = geo_sec

    # --- priority 1: AIGeometry -------------------------------------------
    ai_ref = xdb.first_child(geo, 'AIGeometry') if geo is not None else None
    ai_tag = ''
    ai_box = None
    if ai_ref is not None:
        ai_el, ai_tag = _ai_element(ai_ref, geo_docs, root, os.path.dirname(src))
        if ai_el is not None:
            c = xdb.point(xdb.first_child(ai_el, 'AABBCenter'))
            h = xdb.point(xdb.first_child(ai_el, 'AABBHalfSize'))
            if any(abs(v) > 1e-12 for v in h):
                ai_box = _aabb_from(c, h)
            else:
                ai_tag = 'ai_zero_halfsize'
    if ai_box is not None:
        kb_box = ((ai_box[0][0], ai_box[0][2], ai_box[0][1]),
                  (ai_box[1][0], ai_box[1][2], ai_box[1][1]))
        return kb_box, ai_tag, ai_box, ''

    # --- priority 2: same-directory <Stem>-geom-AI.xdb ---------------------
    sib, sib_tag = _sibling_ai_box(os.path.dirname(src), stem, ai_index)
    if sib is not None:
        h5_box = _aabb_from(sib[0], sib[1])
        kb_box = ((h5_box[0][0], h5_box[0][2], h5_box[0][1]),
                  (h5_box[1][0], h5_box[1][2], h5_box[1][1]))
        return kb_box, sib_tag, h5_box, ''

    # --- no AI parameter: do NOT invent a box (spec rule 3) ----------------
    if not allow_aabb:
        reason = ai_tag or sib_tag or 'ai_missing'
        return None, 'no_aigeometry', None, 'no_aigeometry (%s)' % reason

    # --- priority 3 (opt-in only): Geometry Center ± Size/2 ----------------
    center, size = info.get('center'), info.get('size')
    if not center or not size:
        return None, 'missing', None, ('no usable AABB (%s) and %s' % (ai_tag, 'Geometry missing'))
    half = tuple(s / 2.0 for s in size)
    if not any(abs(v) > 1e-12 for v in half):
        return None, 'missing', None, 'no usable AABB (%s) and Geometry Size is zero' % ai_tag
    h5_box = _aabb_from(center, half)
    kb_box = ((h5_box[0][0], h5_box[0][2], h5_box[0][1]),
              (h5_box[1][0], h5_box[1][2], h5_box[1][1]))
    diag = 'geometry_fallback_after_%s' % ai_tag if ai_tag else 'geometry'
    return kb_box, diag, h5_box, ''


def _verify_cms(path, kb_box):
    """Read back and prove the written bytes carry the requested AABB."""
    data = cms_reader.read_cms(path)
    issues = []
    if data['version'] != 0x00020002:
        issues.append('version=%r' % data['version'])
    if data['label'] != cms_writer.label_hash('ColMesh_t'):
        issues.append('label=%r' % data['label'])
    if data['num_parts'] != 1:
        issues.append('num_parts=%r' % data['num_parts'])
    else:
        part = data['parts'][0]
        if part['index'] != 2:
            issues.append('part_index=%r' % part['index'])
        if part['num_verts'] != 12 or part['num_faces'] != 1 or part['num_extra'] != 8:
            issues.append('part counts=%r/%r/%r' % (part['num_verts'], part['num_faces'], part['num_extra']))
        face = part['faces'][0]
        if tuple(face['idx_fields']) != (0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0):
            issues.append('face idx_fields=%r' % face['idx_fields'])
        # 2026-11-28 更正（homm5-playback.md §16 / cms-format.md §1.2）：第 4 个 u16
        # 是 sub_81A420 的组数与循环上界；写 0 会让碰撞形状退化，表现等同缺 CMS。
        ws = [r[3] for r in part['records']]
        if ws != list(range(part['num_verts'] - 1, -1, -1)):
            issues.append('record_w=%r want=%r' % (
                ws, list(range(part['num_verts'] - 1, -1, -1))))
    for key, want in (('bounds_min', kb_box[0]), ('bounds_max', kb_box[1])):
        got = tuple(float(v) for v in data[key][:3])
        # 位置池是 f32；竞技场物坐标 ~300 时量化误差约 1e-5，固定 1e-5 会误判
        # （homm5-playback.md §16.5）。相对 + 绝对混合容差。
        if any(abs(a - b) > max(1e-4, 1e-6 * max(abs(a), abs(b)))
               for a, b in zip(got, want)):
            issues.append('%s=%r want=%r' % (key, got, want))
    return {
        'ok': not issues,
        'issues': issues,
        'version': data['version'],
        'label': data['label'],
        'num_parts': data['num_parts'],
        'part_index': data['parts'][0]['index'] if data['parts'] else None,
        'bounds_min': [float(v) for v in data['bounds_min'][:3]],
        'bounds_max': [float(v) for v in data['bounds_max'][:3]],
    }


def _index_ai_files(root):
    """stem -> [paths] for every `*-geom-AI.xdb` under the extract root."""
    idx = {}
    for dirpath, _dirs, files in os.walk(root):
        for n in files:
            if n.lower().endswith('-geom-ai.xdb'):
                stem = n[:-len('-geom-AI.xdb')].lower()
                idx.setdefault(stem, []).append(os.path.join(dirpath, n))
    return idx


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Build collision_<stem>.cms from HoMM5 Geometry/AIGeometry fields.')
    ap.add_argument('--report', default=DEFAULT_REPORT,
                    help='input batch_report.json (default: %(default)s)')
    ap.add_argument('--extract-root', default=DEFAULT_EXTRACT,
                    help='read-only HoMM5 unpack root holding the .xdb files (default: %(default)s)')
    ap.add_argument('--bma-dir', default=DEFAULT_BMA, help='written BMA files (default: %(default)s)')
    ap.add_argument('--bms-dir', default=DEFAULT_BMS, help='written BMS files (default: %(default)s)')
    ap.add_argument('--out', default=DEFAULT_OUT,
                    help='output directory for collision_<stem>.cms (default: %(default)s)')
    ap.add_argument('--out-report', default=None,
                    help='output JSON report (default: <out>/../cms_report.json)')
    ap.add_argument('--filter', action='append', default=[], metavar='SUBSTR',
                    help='only stems containing SUBSTR (case-insensitive, repeatable)')
    ap.add_argument('--limit', type=int, default=0, metavar='N',
                    help='process at most N models (0 = all)')
    ap.add_argument('--dry-run', action='store_true',
                    help='compute + verify in memory; write no .cms and no report')
    ap.add_argument('--allow-aabb-fallback', action='store_true',
                    help='OFF by default: also emit a box from the render '
                         'Geometry Center ± Size/2 for models with no AIGeometry '
                         '(~2x the original body box; spec rule 4)')
    ap.add_argument('-v', '--verbose', action='store_true', help='print every model')
    a = ap.parse_args(argv)

    out_report = a.out_report or os.path.join(os.path.dirname(a.out), 'cms_report.json')
    with open(a.report, encoding='utf-8') as fh:
        report = json.load(fh)
    models = [m for m in report.get('models', []) if m.get('format') in ('bma', 'bms')]
    if a.filter:
        needles = [s.lower() for s in a.filter]
        models = [m for m in models if any(n in m['stem'].lower() for n in needles)]
    if a.limit > 0:
        models = models[:a.limit]

    if not a.dry_run:
        os.makedirs(a.out, exist_ok=True)

    entries, skipped = [], []
    seen_lower = {}
    ai_index = _index_ai_files(a.extract_root)
    for rec in models:
        stem = rec['stem']
        kb_box, tag, h5_box, diag = box_for_model(rec, a.extract_root, a.bma_dir,
                                                  a.bms_dir,
                                                  allow_aabb=a.allow_aabb_fallback,
                                                  ai_index=ai_index)
        entry = {
            'stem': stem, 'format': rec.get('format'), 'source': rec.get('source'),
            'source_box': tag, 'h5_box': None, 'kb_box': None,
            'status': 'ok', 'detail': diag,
        }
        if kb_box is None:
            entry['status'] = 'skipped'
            skipped.append(entry)
            print('[skip] %-48s %s' % (stem, diag))
            entries.append(entry)
            continue
        entry['h5_box'] = {'min': list(h5_box[0]), 'max': list(h5_box[1])}
        entry['kb_box'] = {'min': list(kb_box[0]), 'max': list(kb_box[1])}

        lower = stem.lower()
        if lower in seen_lower:
            # Windows filesystem is case-insensitive: two stems differing only
            # in case would silently overwrite (spec §13.4.2 item 2).
            entry['status'] = 'skipped'
            entry['detail'] = 'case-insensitive collision with %s' % seen_lower[lower]
            skipped.append(entry)
            print('[skip] %-48s %s' % (stem, entry['detail']))
            entries.append(entry)
            continue
        seen_lower[lower] = stem

        cms_path = os.path.join(a.out, 'collision_' + stem + '.cms')
        if a.dry_run:
            entry['readback'] = {'ok': None, 'issues': [], 'dry_run': True}
            entry['cms_file'] = cms_path
            entries.append(entry)
            if a.verbose:
                print('[dry ] %-48s %s' % (stem, tag))
            continue
        try:
            cms_writer.write_cms(cms_path, [kb_box])
            rb = _verify_cms(cms_path, kb_box)
        except Exception as exc:
            entry['status'] = 'failed'
            entry['detail'] = 'write/readback failed: %s' % exc
            print('[FAIL] %-48s %s' % (stem, entry['detail']))
            entries.append(entry)
            # §16.5：单个坏文件不再截断全量；末尾统一汇总并返回非零码。
            continue
        entry['readback'] = rb
        entry['cms_file'] = cms_path
        entry['bytes'] = os.path.getsize(cms_path)
        if not rb['ok']:
            entry['status'] = 'failed'
            entry['detail'] = 'readback %s' % rb['issues']
            print('[FAIL] %-48s readback %s' % (stem, rb['issues']))
            entries.append(entry)
            continue
        if a.verbose:
            print('[ ok] %-48s %-28s %d B' % (stem, tag, entry['bytes']))
        entries.append(entry)

    written = sum(1 for e in entries if e['status'] == 'ok' and not a.dry_run)
    failed = [e for e in entries if e['status'] == 'failed']
    summary = {
        'tool': 'homm5/tools/build_cms.py',
        'report_input': a.report,
        'extract_root': a.extract_root,
        'out_dir': a.out,
        'dry_run': a.dry_run,
        'selected': len(models),
        'written': written,
        'skipped': len(skipped),
        'failed': len(failed),
        'ai_sourced': sum(1 for e in entries if e['status'] == 'ok'
                          and str(e['source_box']).startswith('ai_')),
        'geometry_sourced': sum(1 for e in entries if e['status'] == 'ok'
                                and not str(e['source_box']).startswith('ai_')),
        'no_aigeometry': sum(1 for e in entries if e['status'] == 'skipped'
                             and str(e['detail']).startswith('no_aigeometry')),
        'entries': entries,
    }
    if not a.dry_run:
        os.makedirs(os.path.dirname(out_report) or '.', exist_ok=True)
        with open(out_report, 'w', encoding='utf-8') as fh:
            json.dump(summary, fh, indent=1, ensure_ascii=False)
        print('report: %s' % out_report)
    print('selected %d / written %d / skipped %d / failed %d'
          % (summary['selected'], summary['written'], summary['skipped'], summary['failed']))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
