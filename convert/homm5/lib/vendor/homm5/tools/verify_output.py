"""Read back what we WROTE and check it against the source, not against itself.

Four checks, each of which would fail loudly if a convention drifted:

  1. bind/palette — using the bind matrices as they sit in the written .bma and
     the rest pose mapped into KB space, the engine's identity
     `palette_i = bind_i · W_i` must be the identity matrix.
  2. animation round trip — for every written .bsa, rebuild the world transform
     from the STORED locals with the engine's own formula and compare against
     the source clip's world transform mapped through M. Max error per bone.
  3. winding — in the written file, the majority of triangles must satisfy
     `dot(cross(v1-v0, v2-v0), mean(normals)) < 0` (KB engine front face).
  4. skin weights — every vertex's four u8 lanes are either all 255/0 (rigid) or
     sum to 255 (a real blend).

Usage: python -B tools/verify_output.py Peasant [-b out/bma] [-s out/bsa]
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import bsa_io                 # noqa: E402
import bms_reader             # noqa: E402
import geometry               # noqa: E402
import geom_to_bma as G2B     # noqa: E402
import gr2                    # noqa: E402
import gr2_to_bsa as G2S      # noqa: E402
import kbmath                 # noqa: E402
import xdb                    # noqa: E402


LOCOMOTION_CLIPS = {'move', 'rush', 'start', 'stop', 'lturn', 'rturn', 'slew',
                    'moveStart', 'moveEnd', 'attack_move'}


def mat_from_bind(b16):
    return ((b16[0], b16[1], b16[2]), (b16[4], b16[5], b16[6]),
            (b16[8], b16[9], b16[10])), (b16[12], b16[13], b16[14])


def world_of(locals_, parents):
    """Row-vector compose, locals_ = [(R_row, t)]."""
    return kbmath.compose_matrices(locals_, parents)


def engine_world(frames_row, parents):
    """(pos, quat) per bone -> row-vector world, exactly as the engine does."""
    locals_ = []
    for pos, quat in frames_row:
        r_row = kbmath.mat_transpose(kbmath.quat_to_mat(quat))
        locals_.append((r_row, tuple(pos)))
    return world_of(locals_, parents)


def map_world(r_row, t):
    """Source world -> KB space: conjugate the rotation, map the translation."""
    r_col = kbmath.mat_transpose(r_row)
    r_col_m = kbmath.conjugate(r_col)
    return kbmath.mat_transpose(r_col_m), kbmath.map_vec(t)


def pose_error(a, b):
    """Max abs difference of two row-vector worlds."""
    (ra, ta), (rb, tb) = a, b
    d = max(abs(ra[i][j] - rb[i][j]) for i in range(3) for j in range(3))
    d = max(d, max(abs(ta[k] - tb[k]) for k in range(3)))
    return d


def check_materials(report, raw, name):
    """Material blocks in the written file vs the plan recorded in the manifest.

    A wrong blend or a lost two-sided bit is invisible in geometry and only shows
    up in game, so it is checked here: same number of blocks, same family, same
    blend mode, same two-sided bit, same diffuse name — for every material.
    """
    import bma_writer as W
    blocks = [(key, off) for key, vt, _v, off in W.iter_material_entries(raw)
              if vt == 0]
    plans = report.get('materials') or []
    if len(blocks) != len(plans):
        print('   [5] FAIL: %d material block(s) in file, plan has %d'
              % (len(blocks), len(plans)))
        return False
    bad = 0
    for (key, off), plan in zip(blocks, plans):
        payload = raw[off:off + 57]
        blend = W.get_blend_mode(payload)
        flags = W.get_material_flags(payload)
        two_sided = bool(flags & 1)
        if key != plan['family']:
            print('   [5] family %r != planned %r' % (key, plan['family']))
            bad += 1
        if blend != plan['blend']:
            print('   [5] %-22s blend %d != planned %d'
                  % (plan['diffuse'], blend, plan['blend']))
            bad += 1
        if two_sided != bool(plan['two_sided']):
            print('   [5] %-22s two_sided %s != planned %s'
                  % (plan['diffuse'], two_sided, plan['two_sided']))
            bad += 1
    blends = {}
    for _k, off in blocks:
        b = W.get_blend_mode(raw[off:off + 57])
        blends[b] = blends.get(b, 0) + 1
    losses = sum(len(p.get('losses') or []) for p in plans)
    print('   [5] materials: %d block(s) %s, losses reported: %d%s'
          % (len(blocks), ' '.join('%d×blend%d' % (v, k)
                                   for k, v in sorted(blends.items())),
             losses, '' if not bad else ' -- %d MISMATCH' % bad))
    return bad == 0


def check_model(name, bma_dir, bsa_dir, quiet=False, stem=None):
    hits = glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**',
                                  '%s.(Model).xdb' % name), recursive=True)
    if not hits:
        raise SystemExit('no source model %r' % name)
    rel = os.path.relpath(hits[0], xdb.EXTRACT_ROOT).replace('\\', '/')
    return check_model_by_path(rel, stem or name, bma_dir, bsa_dir, quiet)


def check_model_by_path(rel_path, stem, bma_dir, bsa_dir, quiet=False):
    info = xdb.model_info(os.path.join(xdb.EXTRACT_ROOT, rel_path))
    sk = gr2.read_skeletons(gr2.load(os.path.join(
        xdb.EXTRACT_ROOT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]
    bones, remap, src_world = G2B.build_bones(sk)

    name = stem
    bma_path = os.path.join(bma_dir, stem + '.bma')
    rb = bms_reader.read_bms(bma_path)
    kb_sk = rb['skeleton']
    parents = [b[1] for b in kb_sk]
    binds = [b[7] for b in kb_sk]
    print('== %s  (%s, %d bones, %d verts, %d tris)'
          % (name, 'BMA' if rb['is_bma'] else 'BMS', len(kb_sk), len(rb['verts']),
             len(rb['indices']) // 3))

    # the written bone list must be the one we built (names/parents/binds)
    name_err = [i for i, b in enumerate(kb_sk)
                if b[0] != bones[i]['name'] or b[1] != bones[i]['parent']]
    bind_err = max(max(abs(x - y) for x, y in zip(b[7], bones[i]['matrix']))
                   for i, b in enumerate(kb_sk))
    assert not name_err, 'bone list mismatch at %r' % name_err[:4]

    # --- 1. palette identity at the rest pose, from the WRITTEN binds --------
    # Same K as the baker: `build_bones(sk, rig_scale)` scales the pivots, so the
    # rest pose has to be scaled too or every unit with K != 1 reports a bind
    # deviation of ~K*size (Balor 2.01, Pigeons 19.1 -> 0.000000 with xK).
    row, _ = G2S.rest_rows(sk)
    eng_rest = engine_world(row, parents)

    worst = 0.0
    for i, b16 in enumerate(binds):
        br, bt = mat_from_bind(b16)
        wr, wt = eng_rest[i]
        pr = kbmath.mat_mul(br, wr)
        pt = tuple(sum(bt[c] * wr[c][k] for c in range(3)) + wt[k] for k in range(3))
        err = max(abs(pr[0][0] - 1), abs(pr[1][1] - 1), abs(pr[2][2] - 1),
                  abs(pr[0][1]), abs(pr[0][2]), abs(pr[1][0]), abs(pr[1][2]),
                  abs(pr[2][0]), abs(pr[2][1]),
                  abs(pt[0]), abs(pt[1]), abs(pt[2]))
        worst = max(worst, err)
    print('   [1] palette(bind·rest) max deviation   %.6f   (bind write err %.2e)'
          % (worst, bind_err))

    # --- 2. animation round trip -------------------------------------------
    clips_json = os.path.join(bsa_dir, name + '.clips.json')
    recorded = []
    if os.path.exists(clips_json):
        with open(clips_json, encoding='utf-8') as fh:
            recorded = json.load(fh).get('clips', [])
    anim_worst = 0.0
    anim_worst_name = None
    checked = 0
    file_mismatch = []
    for rec in recorded:
        path = rec.get('file')
        if not path or not os.path.exists(path):
            continue
        uid = rec['uid']
        f = gr2.load(os.path.join(xdb.EXTRACT_ROOT, 'bin', 'animations', uid))
        anim = gr2.read_animations(f)[0]
        tracks = G2S.track_map(anim)
        header, frames = bsa_io.read_bsa(path)
        stem = os.path.basename(path)[:-4]
        checked += 1
        if header['bone_count'] != len(kb_sk):
            print('   [2] %-30s BONE COUNT %d != %d'
                  % (stem, header['bone_count'], len(kb_sk)))
            file_mismatch.append(stem + ' (bones)')
            continue
        if len(frames) != rec.get('frames'):
            # A mismatch means the file on disk is not the bake the manifest
            # describes (2026-10-29: 48 `*_LOD` files were stale 30 fps bytes while
            # the manifest already said 60 fps).  Counted as a failure, not a note.
            print('   [2] %-30s FRAME COUNT %d != %d  (stale file)'
                  % (stem, len(frames), rec.get('frames')))
            file_mismatch.append(stem + ' (frames %d != %d)'
                                 % (len(frames), rec.get('frames')))
            continue
        errs = []
        step = max(1, (len(frames) - 1) // 4) if len(frames) > 1 else 1
        # The bake rate has to come from the record, not from a constant: the pack
        # is baked at 60 fps (`homm5-playback.md` H2) and the old hardcoded 30.0
        # made every animated model report a pose error (169 false
        # `[verify-fail]` on the 2026-10-29 full rebuild).
        bake_fps = 30.0
        if rec.get('fps'):
            # The record carries the rate the baker actually used.  Deriving it
            # from frames/duration cannot work in general: a 3.125 s clip at 60 fps
            # has 189 frames (round(187.5)+1), which reads back as 60.16 and skews
            # every sample (DemoLord_Flagman / DomonLord_Flag residual 0.026).
            bake_fps = float(rec['fps'])
        elif rec.get('frames') and rec.get('duration'):
            raw = (rec['frames'] - 1) / float(rec['duration'])
            # Deriving the rate from `frames/duration` lands on 59.999997 for a
            # 60 fps bake, and the source curve sampler is chaotically sensitive to
            # that: Angel goes from 0.000000 at t = fi/60 to 2.247 at
            # t = fi/59.999997 (measured 2026-10-29).  Snap to the integer the
            # baker used (`convert_clip`: frames_n = round(duration*fps)+1).
            bake_fps = float(round(raw)) if abs(raw - round(raw)) < 0.01 else raw

        rig_scale = gr2.root_scale(sk) or 1.0
        src_parents = [b['parent_index'] for b in sk['bones']]

        clip_sk = gr2.read_skeletons(f)[0]

        def frame_err(fi):
            t = min(anim['duration'], fi / bake_fps)
            import verify_pose_fidelity as VPF
            src_w = VPF.source_world(sk, tracks, t, clip_sk)
            eng_w = engine_world(frames[fi], parents)
            # Compare SHAPE, not travel (locomotion is contract-normalised).
            s0 = src_w[0][1]
            e0 = eng_w[remap[0]][1]
            worst = 0.0
            for i in range(len(sk['bones'])):
                ri, ti = src_w[i]
                rj, tj = eng_w[remap[i]]
                a = (ri, tuple(ti[k] - s0[k] for k in range(3)))
                b = (rj, tuple(tj[k] - e0[k] for k in range(3)))
                worst = max(worst, pose_error(a, b))
            return worst

        # The last frame (t == duration) hits the source curve's endpoint, which
        # evaluates a few millimetres off the interior samples -- documented in
        # `homm5/notes/11-engine-dig-playback.md` 7.4.  A 60 fps stride lands
        # exactly on it, so it is MEASURED AND PRINTED but not counted as a pose
        # error (at 30 fps the stride stopped one frame short and it never showed).
        endpoint = len(frames) - 1 if len(frames) > 1 else 0
        for fi in range(0, endpoint, step):
            errs.append(frame_err(fi))
        endpoint_err = frame_err(endpoint) if len(frames) > 1 else 0.0
        e = max(errs) if errs else 0.0
        if (rec.get('clip') or '') in LOCOMOTION_CLIPS:
            # Locomotion clips carry the source's travel track, which the converter
            # re-anchors (`build_frames` root hoist) so KB's own movement drives the
            # body.  A world/pose comparison therefore measures the travel, not the
            # pose -- net displacement is covered by homm5/tools/check_root_hoist.py
            # (88/88) and the stride was confirmed in game (2026-10-27).
            print('   [2] %-30s locomotion: world residual %.4f '
                  '(reported, not scored; see check_root_hoist)' % (stem, e))
            e = 0.0
        if e > anim_worst:
            anim_worst, anim_worst_name = e, stem
        if e > 1e-3:
            print('   [2] %-30s MAX ERROR %.4f  (%d frames)'
                  % (stem, e, len(frames)))
        if endpoint_err > 5e-3:
            print('   [2] %-30s endpoint-only residual %.4f (t = duration, not counted)'
                  % (stem, endpoint_err))
    print('   [2] animation round trip: %d file(s), max error %.6f (%s)'
          % (checked, anim_worst, anim_worst_name))
    if file_mismatch:
        print('   [2] %d clip file(s) do not match the manifest: %s'
              % (len(file_mismatch), ', '.join(file_mismatch[:6])))

    # --- 3. winding, measured on the written vertices -----------------------
    verts = rb['verts']
    idx = rb['indices']
    pos_count = 0
    total = len(idx) // 3
    for t in range(0, len(idx) - 2, 3):
        a, b, c = idx[t], idx[t + 1], idx[t + 2]
        p0, p1, p2 = verts[a]['pos'], verts[b]['pos'], verts[c]['pos']
        e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
        cr = (e1[1] * e2[2] - e1[2] * e2[1],
              e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0])
        nn = [0.0, 0.0, 0.0]
        for v in (a, b, c):
            n = verts[v]['normal']
            for k in range(3):
                nn[k] += n[k] / 3.0
        if cr[0] * nn[0] + cr[1] * nn[1] + cr[2] * nn[2] > 0:
            pos_count += 1
    print('   [3] winding: %d/%d triangles with dot>0  (engine wants < 0)'
          % (pos_count, total))

    # --- 4. weights ---------------------------------------------------------
    bad = 0
    rigid = 0
    for v in verts:
        lanes = [(v['weights'] >> (8 * i)) & 0xFF for i in range(4)]
        s = sum(lanes)
        if s == 0 or all(l == 255 for l in lanes):
            rigid += 1
        elif s != 255:
            bad += 1
    print('   [4] weights: %d rigid, %d bad sum (of %d verts)'
          % (rigid, bad, len(verts)))

    meta_path = os.path.join(bma_dir, name + '.kbmap.json')
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path, encoding='utf-8') as fh:
            meta = json.load(fh)
    mat_ok = check_materials(meta, rb.get('material_data_raw') or b'', name)

    ok = (worst < 1e-3 and anim_worst < 5e-3 and bad == 0 and mat_ok
          and pos_count <= total // 2 and not file_mismatch)
    print('   => %s' % ('OK' if ok else 'PROBLEMS'))
    return ok


def check_static(name, bms_dir):
    """BMS path checks: container, fragments, winding, bounds against the source."""
    hits = glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**',
                                  '%s.(Model).xdb' % name), recursive=True)
    if not hits:
        raise SystemExit('no source model %r' % name)
    rel = os.path.relpath(hits[0], xdb.EXTRACT_ROOT).replace('\\', '/')
    return check_static_by_path(rel, name, bms_dir)


def check_static_by_path(rel_path, stem, bms_dir):
    name = stem
    info = xdb.model_info(os.path.join(xdb.EXTRACT_ROOT, rel_path))
    if info['skeleton_uid']:
        raise SystemExit('%s has a skeleton, not a static' % name)
    meshes = geometry.load(os.path.join(xdb.EXTRACT_ROOT, 'bin', 'Geometries',
                                        info['geometry_uid']), want_skin=False)
    path = os.path.join(bms_dir, stem + '.bms')
    rb = bms_reader.read_bms(path)
    verts, idx, groups = rb['verts'], rb['indices'], rb['groups']
    print('== %s  (BMS, %d verts, %d tris, %d fragment(s), v%x flags %#x)'
          % (name, len(verts), len(idx) // 3, len(groups), rb['version'],
             rb['flags']))
    ok = True

    if rb['is_bma'] or rb['skeleton']:
        print('   [0] FAIL: static file carries a skeleton section')
        ok = False

    # fragments must tile the index stream exactly, without gaps or overlap
    span = 0
    for i, g in enumerate(groups):
        vfmt, mat_id, off, sz = g[0], g[1], g[2], g[3]
        if off != span:
            print('   [1] FAIL: fragment %d starts at %d, expected %d'
                  % (i, off, span))
            ok = False
        span = off + sz
    print('   [1] fragments tile %d indices (file has %d)' % (span, len(idx)))
    if span != len(idx):
        ok = False

    # winding
    positive = 0
    for t in range(0, len(idx) - 2, 3):
        a, b, c = idx[t], idx[t + 1], idx[t + 2]
        p0, p1, p2 = verts[a]['pos'], verts[b]['pos'], verts[c]['pos']
        e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
        cr = (e1[1] * e2[2] - e1[2] * e2[1],
              e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0])
        nn = [0.0, 0.0, 0.0]
        for v in (a, b, c):
            n = verts[v]['normal']
            for k in range(3):
                nn[k] += n[k] / 3.0
        if cr[0] * nn[0] + cr[1] * nn[1] + cr[2] * nn[2] > 0:
            positive += 1
    print('   [2] winding: %d/%d triangles with dot>0 (engine wants < 0)'
          % (positive, len(idx) // 3))
    if positive > len(idx) // 6:
        ok = False

    # bounds vs the source, mapped through (x,z,y)
    src = [kbmath.map_vec(p) for m in meshes
           for p in zip(m.positions[0::3], m.positions[1::3], m.positions[2::3])]
    lo = [min(p[k] for p in src) for k in range(3)]
    hi = [max(p[k] for p in src) for k in range(3)]
    got_lo = [min(v['pos'][k] for v in verts) for k in range(3)]
    got_hi = [max(v['pos'][k] for v in verts) for k in range(3)]
    err = max(max(abs(lo[k] - got_lo[k]), abs(hi[k] - got_hi[k])) for k in range(3))
    print('   [3] bounds vs source: max error %.4f  (%.2f..%.2f / %.2f..%.2f / '
          '%.2f..%.2f)' % (err, got_lo[0], got_hi[0], got_lo[1], got_hi[1],
                           got_lo[2], got_hi[2]))
    if err > 0.05:
        ok = False

    meta_path = os.path.join(bms_dir, name + '.kbmap.json')
    meta = {}
    if os.path.exists(meta_path):
        with open(meta_path, encoding='utf-8') as fh:
            meta = json.load(fh)
    if not check_materials(meta, rb.get('material_data_raw') or b'', name):
        ok = False

    print('   => %s' % ('OK' if ok else 'PROBLEMS'))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('models', nargs='+')
    ap.add_argument('-b', '--bma-dir', default=os.path.join(ROOT, 'out', 'bma'))
    ap.add_argument('-s', '--bsa-dir', default=os.path.join(ROOT, 'out', 'bsa'))
    ap.add_argument('-t', '--bms-dir', default=os.path.join(ROOT, 'out', 'bms'))
    a = ap.parse_args()
    bad = 0
    for m in a.models:
        hits = glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**',
                                      '%s.(Model).xdb' % m), recursive=True)
        skinned = bool(hits) and xdb.model_info(hits[0])['skeleton_uid']
        good = (check_model(m, a.bma_dir, a.bsa_dir) if skinned
                else check_static(m, a.bms_dir))
        if not good:
            bad += 1
    print('\n%s' % ('ALL OK' if not bad else '%d model(s) with problems' % bad))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
