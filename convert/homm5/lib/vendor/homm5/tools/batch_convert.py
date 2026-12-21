"""Convert the whole HoMM5 model corpus to KB assets, in one pass, with a report.

What it drives (all in-process, so the paks are opened once):

    models    skinned -> .bma   static -> .bms      out/full/{bma,bms}
    clips     one .bsa per clip                     out/full/bsa
    textures  the .dds each material names          delivery/all/texture
    delivery  models/anim/texture + manifest.json   delivery/all
    report    out/full/batch_report.json            (per model: stem, counts,
                                                     materials, clips, errors)

Decisions worth knowing:

* `_(Model)/TESTS/**` is skipped: developer leftovers that reference animations no
  pak ships (notes/03-batch-haven.md §3.2). `--include-tests` overrides.
* Output stems come from `geom_to_bma.build_stem_map`: 81 documents share a name,
  so a duplicate gets its path as the stem (`Buildings_Mines_AlchemistLab`), and
  names with spaces are sanitised because an `.atom` must name the file.
* A `.bsa` depends only on (skeleton, animation uid), so the 20 duplicated
  references are written once and copied.
* A skinned model with no skin weights is written rigid-bound to the KB body root
  (reported as `rigid_bound`), not as a BMS.

Usage:
  python -B tools/batch_convert.py --all
  python -B tools/batch_convert.py --all --only-clips      # resume a stage
  python -B tools/batch_convert.py --filter Creatures/Haven
"""
from __future__ import annotations

import argparse
import contextlib
import glob
import io as _io
import json
import os
import shutil
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import geom_to_bma as G2B      # noqa: E402
import geom_to_bms as G2M      # noqa: E402
import gr2                     # noqa: E402
import gr2_to_bsa as G2S      # noqa: E402
import verify_output as V      # noqa: E402
import xdb                     # noqa: E402

EXT = xdb.EXTRACT_ROOT


def load_rows(path, include_tests=False, filt=None):
    with open(path, encoding='utf-8') as fh:
        rows = json.load(fh)['rows']
    out = []
    for r in rows:
        if not r.get('geometry_exists'):
            continue
        if not include_tests and '/TESTS/' in r['path']:
            continue
        if filt and filt not in r['path']:
            continue
        out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--all', action='store_true', help='the whole corpus')
    ap.add_argument('--filter', default=None)
    ap.add_argument('--include-tests', action='store_true')
    ap.add_argument('--inventory', default=os.path.join(ROOT, 'out',
                                                        'model_inventory.json'))
    ap.add_argument('--out', default=os.path.join(ROOT, 'out', 'full'))
    ap.add_argument('--delivery', default=os.path.join(ROOT, 'delivery', 'all'))
    ap.add_argument('--tex-dir', default=os.path.join(ROOT, 'delivery', 'all', 'texture'))
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--only-models', action='store_true')
    ap.add_argument('--only-clips', action='store_true')
    ap.add_argument('--only-textures', action='store_true')
    ap.add_argument('--only-verify', action='store_true')
    ap.add_argument('--only-delivery', action='store_true')
    ap.add_argument('--no-verify', action='store_true')
    ap.add_argument('--resume', action='store_true',
                    help='skip a model whose output file already exists')
    ap.add_argument('--fps', type=float, default=60.0,
                    help='bake rate (spec: .trellis/spec/backend/'
                         'homm5-playback.md H2). 60 = the source TimeStep. '
                         'The atom that plays these bsa must carry '
                         'fr:<fps>:<2*fps> (H1).')
    a = ap.parse_args()

    # Stems must be computed over the WHOLE inventory, then projected onto the
    # filtered selection.  `build_stem_map` disambiguates duplicates by their
    # own path and keeps delivered names stable (spec homm5-playback.md §13.3),
    # so computing it on a `--filter`ed subset renames the survivors: a filtered
    # rebuild of `Renegades/Archangel_LOD` produced `Archangel_LOD.bma` and
    # overwrote Haven's `ArchAngel_LOD.bma` (measured 2026-11-23).
    all_rows = load_rows(a.inventory, a.include_tests, None)
    stem_all = G2B.build_stem_map(all_rows)
    rows = load_rows(a.inventory, a.include_tests, a.filter)
    if a.limit:
        rows = rows[:a.limit]
    stem_of = {r['path']: stem_all[r['path']] for r in rows}
    bma_dir = os.path.join(a.out, 'bma')
    bms_dir = os.path.join(a.out, 'bms')
    bsa_dir = os.path.join(a.out, 'bsa')
    for d in (bma_dir, bms_dir, bsa_dir):
        os.makedirs(d, exist_ok=True)

    stages = ['models', 'clips', 'textures', 'verify', 'delivery']
    only = [s for s in stages if getattr(a, 'only_' + s)]
    if only:
        stages = only
    print('== %d model(s) -> %s   stages: %s' % (len(rows), a.out,
                                                 ', '.join(stages)))

    report = {'models': [], 'errors': [], 'stages': stages}
    # A `--only-*` run must not erase what a previous stage recorded: merge into
    # the existing report instead of clobbering it (a 2026-10-25 `--only-clips`
    # run rewrote batch_report.json with an empty model list).
    prev_path = os.path.join(a.out, 'batch_report.json')
    if len(stages) < 5 and os.path.exists(prev_path):
        try:
            with open(prev_path, encoding='utf-8') as fh:
                prev = json.load(fh)
            report['models'] = prev.get('models') or []
            report['errors'] = prev.get('errors') or []
            for k, v in prev.items():
                if k not in report:
                    report[k] = v
        except Exception:
            pass
    t0 = time.time()

    def dedupe_errors(errors):
        """One entry per (stage, stem, kind, message).

        A `--only-*` run merges the previous list, so a clip whose animation
        binary the game never shipped reappears once per stage run (measured
        2026-10-30: 6 real errors had grown to 16 identical lines).
        """
        seen, out = set(), []
        for e in errors:
            key = (e.get('stage'), e.get('stem'), e.get('kind'), e.get('error'))
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out

    report['errors'] = dedupe_errors(report['errors'])

    # ---------------------------------------------------------------- models
    if 'models' in stages:
        for i, r in enumerate(rows, 1):
            stem = stem_of[r['path']]
            path = os.path.join(EXT, r['path'])
            rec = {'model': r['name'], 'stem': stem, 'source': r['path'],
                   'skinned': bool(r['skeleton_uid'])}
            wanted = os.path.join(bma_dir if r['skeleton_uid'] else bms_dir,
                                  stem + ('.bma' if r['skeleton_uid'] else '.bms'))
            if a.resume and os.path.exists(wanted):
                rec['skipped'] = 'exists'
                report['models'].append(rec)
                continue
            try:
                with contextlib.redirect_stdout(_io.StringIO()):
                    if r['skeleton_uid']:
                        got = G2B.convert(path, bma_dir, stem=stem, quiet=True)
                    else:
                        got = G2M.convert(path, bms_dir, stem=stem, quiet=True)
                rec.update({'format': got['format'], 'file': got['file'],
                            'vertices': got.get('vertices'),
                            'triangles': got.get('triangles'),
                            'bones': got.get('bones'),
                            'materials': len(got.get('materials') or []),
                            'rigid_bound': got.get('rigid_bound', False),
                            'losses': sorted({l for m in (got.get('materials') or [])
                                              for l in (m.get('losses') or [])})})
            except BaseException as exc:
                rec['error'] = '%s: %s' % (type(exc).__name__, exc)
                report['errors'].append({'stage': 'model', 'stem': stem,
                                         'error': rec['error']})
                print('[fail] %-28s %s' % (stem, rec['error']))
            report['models'].append(rec)
            if i % 50 == 0 or i == len(rows):
                print('   models %d/%d  (%.0fs)' % (i, len(rows),
                                                    time.time() - t0))

    # ----------------------------------------------------------------- clips
    if 'clips' in stages:
        # Which model owns the full arena AnimSet for each RIG? Upgrade units have
        # none of their own (notes/03-batch-haven.md §3.1), so a model with no
        # arena clips borrows the set of a model with the same rig.
        #
        # The rig is identified by bone names + parent indices, NOT by skeleton
        # uid: Paladin and Cavalier ship byte-different skeleton files
        # (487A43A8-... vs BAB8213D-...) for the same 120-bone rig, so keying on
        # the uid silently left Paladin with its single cutscene idle.
        def rig_key(skeleton):
            return tuple((b['name'], b['parent_index'])
                         for b in skeleton['bones'])

        def skeleton_of(row):
            info = xdb.model_info(os.path.join(EXT, row['path']))
            return gr2.read_skeletons(gr2.load(os.path.join(
                EXT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]

        def arena_kinds(by_set, name):
            """{kind: clip} of a model's ARENA AnimSet(s), from the UN-deduped sets.

            The arena set is `<Name>-arena.(AnimSet).xdb` **or** the bare
            `<Name>.(AnimSet).xdb` — the bare form is what the engine points
            `(Character).ArenaAnimSet` at: `Characters/Creatures/Dungeon/
            BlackDragon.(Character).xdb` has
            `<ArenaAnimSet href="/_(AnimSet)/Creatures/Dungeon/
            BlackDragon.(AnimSet).xdb">`, and that file lists the 9 arena clips
            (spec homm5-playback.md §12.4).
            """
            out = {}
            low = name.lower()
            for tag, group in by_set:
                t = str(tag).lower()
                if t.endswith('-arena') or t == low:
                    for c in group:
                        out.setdefault(c['kind'], c)
            return out

        rig_models = {}
        for r in rows:
            if not r['skeleton_uid']:
                continue
            by_set = G2S.clips_by_set(r['name'], os.path.join(EXT, r['path']))
            if not arena_kinds(by_set, r['name']):
                continue
            try:
                key = rig_key(skeleton_of(r))
            except BaseException:
                continue
            rig_models.setdefault(key, []).append((r, by_set))

        def pick_donor(rig, r):
            """Best same-rig donor for a model that has no arena set in the engine.

            A `_LOD` prefers the model it is a proxy OF (`BoneDragon_LOD` ->
            `BoneDragon`), because that is the unit whose motion the LOD stands in
            for; only when that model is absent does the richest same-rig donor
            win (the inventory order is alphabetical, so "first" would cap a twin
            at whatever the alphabet put first).
            """
            cands = [t for t in rig_models.get(rig, []) if t[0]['name'] != r['name']]
            if not cands:
                return None
            low = r['name'].lower()
            if '_lod' in low:
                base = low.split('_lod')[0]
                for t in cands:
                    if t[0]['name'].lower() == base:
                        return t
            return max(cands, key=lambda t: len(arena_kinds(t[1], t[0]['name'])))
        done = {}
        for i, r in enumerate(rows, 1):
            stem = stem_of[r['path']]
            if not r['skeleton_uid']:
                continue
            try:
                info = xdb.model_info(os.path.join(EXT, r['path']))
                sk = gr2.read_skeletons(gr2.load(os.path.join(
                    EXT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]
            except BaseException as exc:
                report['errors'].append({'stage': 'clip-rig', 'stem': stem,
                                         'error': '%s: %s' % (type(exc).__name__, exc)})
                continue
            notes = []
            rig = rig_key(sk)
            # A model whose geometry is a stub has no .bma: converting its clips
            # would leave .bsa files nothing can reference (measured: 2 such files
            # for `TerrainObjects/Water/Junk`).
            if not os.path.exists(os.path.join(
                    bma_dir, stem + '.bma')) and not os.path.exists(
                    os.path.join(bms_dir, stem + '.bms')):
                continue
            by_set = G2S.clips_by_set(r['name'], os.path.join(EXT, r['path']), notes)
            clips = G2S.dedupe_clips(by_set)
            # Fill in only the arena KINDS the model's own clips do not cover.
            #
            # Two donors, in order of evidence strength:
            #  a) the ENGINE's own wiring — `<Character>.ArenaAnimSet`. Measured:
            #     `Militiaman` -> Peasant-arena, `Paladin` -> Cavalier-arena,
            #     `DendroidSoldier` -> Dendroid-arena, `BlackDragon` -> its own bare
            #     `BlackDragon.(AnimSet).xdb`. That is what the game actually feeds
            #     the model, so it needs no "identical rig" guess at all.
            #     NOT `<CharacterView>.AnimSet`: for an LOD that one is the adv set,
            #     and treating it as the arena set made `Angel_LOD` ship 1 clip.
            #  b) fallback for models with NO arena set in the engine (LODs carry
            #     only `AdvMapAnimSet`: measured `BlackDragon_LOD`), and for models
            #     the character documents do not mention: the same-rig donor, keyed
            #     on bone names + parent indices (a `_LOD` prefers the model it is a
            #     proxy of). This is the only remaining heuristic, it is limited to
            #     LOD/set-less models, and it restores what the pre-§12 bake
            #     produced (measured: DendroidSoldier_LOD 4 -> 1 without it).
            # The model's own clip of a kind always wins over the donor's: switching
            # the bytes of clips that already ship would change what the 2026-10-29
            # delivery plays, and that needs a game test, not a file diff.
            eng = xdb.character_animsets(os.path.join(EXT, r['path']))
            covered = {c['kind'] for c in clips}
            own_uids = {c['uid'] for c in clips}
            donor_clips, donor_name = [], None
            if eng.get('arena'):
                cand = G2S.clips_from_set(eng['arena'], notes)
                if cand and not {c['uid'] for c in cand} <= own_uids:
                    donor_clips = cand
                    donor_name = os.path.basename(eng['arena']).split('.')[0]
            if not donor_clips:
                rigd = pick_donor(rig, r)
                if rigd and ('_lod' in stem.lower()
                             or not arena_kinds(by_set, r['name'])):
                    donor_clips = list(arena_kinds(rigd[1], rigd[0]['name']).values())
                    donor_name = '%s [rig]' % rigd[0]['name']
            if donor_clips:
                extra = [c for c in donor_clips
                         if c['kind'] not in covered and c['uid'] not in own_uids]
                if extra:
                    clips = clips + extra
                    print('[note] %-28s borrowing %s from %s'
                          % (stem, ','.join(sorted({c['kind'] for c in extra})),
                             donor_name))
            for n in notes:
                print('[note] %-28s %s' % (stem, n))
            made = []
            taken = {}
            for clip in clips:
                # The COPY cache may only be keyed on the skeleton file itself:
                # two models can share bone names and parents yet have different
                # rest poses (measured: `Succubus_LOD` vs `InfernalSuccubus`, 63
                # bones differ, Hip orientation by 0.31), and a clip's constant
                # channels fall back to the rest pose -- so the donor's bytes are
                # wrong for the twin by up to 0.33 in world space. Borrowing the
                # clip LIST across a rig is fine (each model is re-converted with
                # its own skeleton); reusing the FILE is not.
                key = (r['skeleton_uid'], clip['uid'])
                if key in done:
                    # identical skeleton + identical animation => identical bytes
                    dst_name = G2S.clip_stem(stem, clip, taken)
                    rec = dict(done[key])
                    src = rec['file']
                    dst = os.path.join(bsa_dir, dst_name + '.bsa')
                    # Copy unconditionally: a STALE file from an earlier bake of a
                    # different rate must not survive.  2026-10-29: 48 `*_LOD` files
                    # kept their 30 fps bytes (mtime 10-25) because this branch only
                    # copied when `dst` was absent, while the manifest was rewritten
                    # with 60 fps frame counts -- file and manifest disagreed and the
                    # LOD clips would have played at half speed in game.
                    if os.path.exists(src):
                        shutil.copy2(src, dst)
                    rec['file'] = dst
                    rec['stem'] = dst_name
                    made.append(rec)
                    continue
                try:
                    with contextlib.redirect_stdout(_io.StringIO()):
                        got = G2S.convert_clip(info, sk, clip, bsa_dir, a.fps,
                                               quiet=True, stem=stem,
                                               taken=taken)
                    if not got:
                        continue
                    done[key] = got
                    made.append(got)
                except BaseException as exc:
                    report['errors'].append(
                        {'stage': 'clip', 'stem': stem, 'kind': clip['kind'],
                         'error': '%s: %s' % (type(exc).__name__, exc)})
            # Always write the manifest for models that got clips: the verify and
            # delivery stages read it back, and `--only-clips` runs have an empty
            # `report['models']` (so gating on that silently produced zero
            # manifests -- the 2026-10-25 clips re-run caught it).
            if made:
                with open(os.path.join(bsa_dir, stem + '.clips.json'), 'w',
                          encoding='utf-8') as fh:
                    json.dump({'model': r['name'], 'skeleton': r['skeleton_uid'],
                               'clips': made}, fh, indent=1)
            if i % 100 == 0:
                print('   clips %d/%d  (%.0fs)' % (i, len(rows), time.time() - t0))

    # -------------------------------------------------------------- textures
    if 'textures' in stages:
        import fetch_textures as FT
        import zipfile
        os.makedirs(a.tex_dir, exist_ok=True)
        wanted = {}
        for d in (bma_dir, bms_dir):
            for p in sorted(os.listdir(d)):
                if not p.endswith('.kbmap.json'):
                    continue
                with open(os.path.join(d, p), encoding='utf-8') as fh:
                    data = json.load(fh)
                for mat in data.get('materials') or []:
                    e, n = mat.get('texture_entry'), mat.get('diffuse')
                    if e and n:
                        wanted.setdefault(n, e)
        missing = []
        written = 0
        for pak in (FT.TOE_PAK, FT.VANILLA_PAK):
            if not os.path.exists(pak):
                continue
            with zipfile.ZipFile(pak) as z:
                names = set(z.namelist())
                for name, entry in sorted(wanted.items()):
                    dst = os.path.join(a.tex_dir, name)
                    if os.path.exists(dst):
                        continue
                    if entry not in names:
                        continue
                    with open(dst, 'wb') as fh:
                        fh.write(z.read(entry))
                    written += 1
        for name, entry in sorted(wanted.items()):
            if not os.path.exists(os.path.join(a.tex_dir, name)):
                missing.append((name, entry))
        print('   textures: %d written, %d missing (of %d wanted)'
              % (written, len(missing), len(wanted)))
        report['textures'] = {'wanted': len(wanted), 'written': written,
                              'missing': missing[:50],
                              'missing_count': len(missing)}

    # ---------------------------------------------------------------- verify
    if 'verify' in stages and not a.no_verify:
        ok = 0
        bad = []
        no_output = []
        for i, r in enumerate(rows, 1):
            stem = stem_of[r['path']]
            # Models whose geometry is a stub never produced a file; the model
            # stage already recorded why, so counting them as verify failures
            # would double-report the same fact.
            target = os.path.join(bma_dir if r['skeleton_uid'] else bms_dir,
                                  stem + ('.bma' if r['skeleton_uid'] else '.bms'))
            if not os.path.exists(target):
                no_output.append(stem)
                continue
            try:
                buf = _io.StringIO()
                with contextlib.redirect_stdout(buf):
                    if r['skeleton_uid']:
                        good = V.check_model_by_path(r['path'], stem, bma_dir, bsa_dir)
                    else:
                        good = V.check_static_by_path(r['path'], stem, bms_dir)
                if not good:
                    print('[verify-fail] %s' % stem)
            except BaseException as exc:
                good = False
                report['errors'].append({'stage': 'verify', 'stem': stem,
                                         'error': '%s: %s' % (type(exc).__name__, exc)})
            if good:
                ok += 1
            else:
                bad.append(stem)
            if i % 50 == 0:
                print('   verify %d/%d ok=%d bad=%d (%.0fs)'
                      % (i, len(rows), ok, len(bad), time.time() - t0))
        print('   verify: %d ok, %d with problems, %d with no output'
              % (ok, len(bad), len(no_output)))

        # Every .bsa on disk must be referenced by exactly one model's clips.json.
        # Stale files from an earlier run (and the old duplicate-name bug, where two
        # clips wrote the same file) are invisible to the per-model check.
        referenced = {}
        for p in glob.glob(os.path.join(bsa_dir, '*.clips.json')):
            try:
                with open(p, encoding='utf-8') as fh:
                    meta = json.load(fh)
            except Exception:
                continue
            for c in meta.get('clips') or []:
                referenced.setdefault(os.path.basename(c.get('file') or ''),
                                      []).append(meta.get('model'))
        orphans = sorted(os.path.basename(p) for p in
                         glob.glob(os.path.join(bsa_dir, '*.bsa'))
                         if os.path.basename(p) not in referenced)
        dupes = sorted(f for f, owners in referenced.items() if len(owners) > 1)
        if orphans:
            print('   [warn] %d .bsa file(s) on disk are referenced by no '
                  'clips.json: %s' % (len(orphans), ', '.join(orphans[:8])))
        if dupes:
            print('   [warn] %d .bsa file(s) are referenced by more than one '
                  'model: %s' % (len(dupes), ', '.join(dupes[:8])))
        report['verify'] = {'ok': ok, 'bad': bad[:50], 'bad_count': len(bad),
                            'no_output': no_output[:50],
                            'orphan_bsa': orphans[:50],
                            'shared_bsa': dupes[:50]}

    # -------------------------------------------------------------- delivery
    if 'delivery' in stages:
        # 2026-10-31 (spec homm5-playback.md H2.7.2): the alpha-cutout registry
        # must drive `blend`.  Order matters — rows first, then the flip, then
        # the copy/manifest, or the delivery ships `blend=3` (gauze + black
        # seams) for masked materials that DO have a table row.
        import emit_delivery_docs
        import alpha_blend_align
        add_path = os.path.join(ROOT, 'delivery', 'textures.sub.add')
        emit_delivery_docs.main([
            '--bma-dir', bma_dir, '--bms-dir', bms_dir,
            '--out-add', add_path,
            '--out-json', os.path.join(a.out, 'alpha_rows.json')])
        rc = alpha_blend_align.main([
            '--registry', add_path,
            '--roots', bma_dir, bms_dir,
            '--apply',
            '--report', os.path.join(a.out, 'alpha_blend_align.json')])
        if rc != 0:
            print('[error] alpha_blend_align failed (rc=%d); delivery not built' % rc)
            return rc
        import build_delivery
        argv = ['build_delivery.py', '-o', a.delivery, '--bma', bma_dir,
                '--bms', bms_dir, '--bsa', bsa_dir, '--texture', a.tex_dir]
        old = sys.argv
        sys.argv = argv
        try:
            rc = build_delivery.main()
        finally:
            sys.argv = old
        if rc:
            # Delivery used to be fire-and-forget: a non-zero exit (measured
            # 2026-11-23: 38 materials whose texture name differed only in case)
            # still wrote manifest.json and the batch summary said "done".
            msg = 'build_delivery.py reported a problem (rc=%s)' % rc
            print('[error] ' + msg)
            report['errors'].append({'stage': 'delivery', 'error': msg})

    report['elapsed_seconds'] = round(time.time() - t0, 1)
    os.makedirs(a.out, exist_ok=True)
    out_json = os.path.join(a.out, 'batch_report.json')
    with open(out_json, 'w', encoding='utf-8') as fh:
        json.dump(report, fh, indent=1, ensure_ascii=False)
    print('== done in %.0fs, %d model record(s), %d error(s) -> %s'
          % (time.time() - t0, len(report['models']), len(report['errors']),
             out_json))


if __name__ == '__main__':
    main()
