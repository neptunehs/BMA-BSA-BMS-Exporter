"""Pose fidelity: do the written .bma/.bsa reproduce HoMM5's own pose?

This answers "is it the same motion as HoMM5?" with numbers instead of an
opinion about how a walk *should* look.

  [A] BIND   the bind matrices written into the .bma must be the exact inverse
             of the rest pose the animation is composed from.
  [B] POSE   for every clip, at every frame, every source bone's world matrix
             (mapped into KB space the way the converter maps the mesh) must
             equal the world matrix recomposed from the frames in the .bsa.

Same weights + same binds + same bone worlds => same skinned vertices, so [A]+[B]
is a complete statement about the rendered motion: no per-vertex pass needed.

The four KB prefix bones the converter inserts (`scene root`, `rootdummy`,
`dummy01`, `bip01`) have no source counterpart; `bip01` is where spec
`move-root-continuity.md` 3.1 puts the walk travel on purpose, so it is
reported separately instead of being counted as a deviation.  Its children
(the real creature bones) are still compared, and they are what deforms the
mesh.
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, 'scripts'))

import bms_reader           # noqa: E402
import bsa_io               # noqa: E402
import geom_to_bma as G2B   # noqa: E402
import gr2                  # noqa: E402
import gr2_to_bsa as G2S    # noqa: E402
import kbmath               # noqa: E402
import xdb                  # noqa: E402
import numpy as np          # noqa: E402
import geometry             # noqa: E402

# role file suffix -> source clip kinds, mirroring swap_model.ROLES
ROLES = {
    'idle': ('idle00', 'idle0', 'idle'),
    'attack': ('attack00', 'attack0', 'attack'),
    'attack2': ('attack01', 'attack1', 'attack02'),
    'cast': ('cast', 'specability1', 'specability'),
    'special': ('specability1', 'specability', 'cast', 'attack00'),
    'special2': ('attack01', 'attack1', 'attack02'),
    'hit': ('hit', 'damage'),
    'death': ('death', 'die'),
    'happy': ('happy', 'victory', 'stir00'),
    'move': ('move', 'walk'),
}
PREFIX = ('scene root', 'rootdummy', 'dummy01', 'bip01')


def resolve_model_path(name):
    """Find a <Model> document by name across both HoMM5 layouts (spec §17 V1).

    `_(Model)` mirrors the new-style documents; the old-style ones are bare
    `Characters/**/<name>.xdb` documents whose root element itself is <Model>.
    """
    patterns = (
        os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**', '%s.(Model).xdb' % name),
        os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**', '%s.xdb' % name),
        os.path.join(xdb.EXTRACT_ROOT, 'Characters', '**', '%s.(Model).xdb' % name),
        os.path.join(xdb.EXTRACT_ROOT, 'Characters', '**', '%s.xdb' % name),
    )
    for pattern in patterns:
        for path in sorted(glob.glob(pattern, recursive=True)):
            try:
                if xdb.localname(xdb.load(path)) == 'Model':
                    return path
            except Exception:
                continue
    raise SystemExit('no <Model> document named %r' % name)


def map_world(r_row, t, rig_scale=1.0):
    """Source world -> KB space: conjugate the rotation, map the translation.

    `rig_scale` is the root `scale_shear` the written rig carries on its BONE
    PIVOTS (spec `move-root-continuity.md` 3.2.2.5); the mesh is not scaled.
    """
    r_col = kbmath.mat_transpose(r_row)
    return (kbmath.mat_transpose(kbmath.conjugate(r_col)),
            tuple(c * rig_scale for c in kbmath.map_vec(t)))


def source_world(sk, tracks, t, clip_sk=None):
    """Source animation world mapped to KB (rigid true, clip rest fallback)."""
    rest_sk = clip_sk or sk
    parents = [b['parent_index'] for b in rest_sk['bones']]
    mats = []
    for i, (q, p) in enumerate(G2S.source_locals(rest_sk, tracks, t)):
        R = np.array(kbmath.mat_transpose(kbmath.quat_to_mat(q)), dtype=float)
        ss = (rest_sk['bones'][i].get('rest') or {}).get('scale_shear')
        S = np.eye(3) if not ss or len(ss) < 9 else \
            np.array(ss, dtype=float).reshape(3, 3)
        mats.append((tuple(tuple(float(x) for x in r) for r in (S @ R)),
                     tuple(p)))
    Wsrc = G2B.rigid_worlds(mats, parents)
    return [G2B.kb_world(w[0], w[1]) for w in Wsrc]


def source_rest_world(sk):
    Wsrc = G2B.rest_worlds_rigid(sk)
    return [G2B.kb_world(w[0], w[1]) for w in Wsrc]


def engine_world(frames_row, parents):
    rows = [kbmath.engine_local_matrix(q, p) for (p, q) in frames_row]
    return kbmath.compose_matrices(rows, parents)


def err(a, b):
    (ra, ta), (rb, tb) = a, b
    d = max(abs(ra[i][j] - rb[i][j]) for i in range(3) for j in range(3))
    return max(d, max(abs(ta[k] - tb[k]) for k in range(3)))


def inv_world(m):
    r, t = m
    rt = [[r[c][i] for c in range(3)] for i in range(3)]      # transpose
    tt = tuple(-sum(t[c] * rt[c][k] for c in range(3)) for k in range(3))
    return rt, tt


def deforming_bones(rb):
    """Global bone indexes that actually carry vertex weight (what deforms)."""
    verts = rb['verts']
    groups = rb['groups']
    idx = rb['indices']
    vtog = [-1] * len(verts)
    for gi, g in enumerate(groups):
        start, count = g[2], g[3]
        for j in range(start, start + (count - count % 3), 3):
            for k in (0, 1, 2):
                vi = idx[j + k]
                if vtog[vi] < 0:
                    vtog[vi] = gi
    used = set()
    for vi, v in enumerate(verts):
        gi = vtog[vi]
        if gi < 0:
            continue
        remap = groups[gi][6]
        w = v['weights']
        for k in range(4):
            if ((w >> (8 * k)) & 0xFF) == 0:
                continue
            slot = v['bones'][k]
            if 0 <= slot < len(remap):
                gb = int(remap[slot])
                if 0 <= gb < len(rb['skeleton']):
                    used.add(gb)
    return used


def skinned_source(meshes, sk, tracks, t, rig_scale=1.0, clip_sk=None):
    bind = source_rest_world(sk)
    anim = source_world(sk, tracks, t, clip_sk)
    P = [np.linalg.inv(_m4(bind[i])) @ _m4(anim[i]) for i in range(len(bind))]
    out = []
    for m in meshes:
        pos = np.array([kbmath.map_vec(p) for p in
                        np.array(m.positions, dtype=float).reshape(-1, 3)])
        if m.weights is None:
            out.append(np.array([kbmath.map_vec(p) for p in pos]))
            continue
        v4 = np.hstack([pos, np.ones((len(pos), 1))])
        acc = np.zeros((len(pos), 4))
        w = np.array(m.weights, dtype=float)
        bi = np.array(m.bone_indices, dtype=int)
        for k in range(4):
            for b in range(len(bind)):
                sel = (w[:, k] > 1e-6) & (bi[:, k] == b)
                if sel.any():
                    acc[sel] += w[sel, k][:, None] * (v4[sel] @ P[b])
        # the skinning above is in SOURCE space; the written .bma is in KB
        # space, so the same axis map the rest of the converter applies has to
        # be applied here too -- without it the mesh comparison is meaningless
        # (found 2026-10-26: ArchDevil showed a bogus ~2.0 median offset).
        out.append(acc[:, 0:3])
    return np.vstack(out)


def skinned_written(rb, frames_row, parents):
    skel = rb['skeleton']
    P = []
    anim = engine_world(frames_row, parents)
    for i in range(len(skel)):
        bm = skel[i][7]
        bind = _m4((((bm[0], bm[1], bm[2]), (bm[4], bm[5], bm[6]),
                     (bm[8], bm[9], bm[10])), (bm[12], bm[13], bm[14])))
        P.append(bind @ _m4(anim[i]))
    verts = rb['verts']
    pos = np.array([v['pos'] for v in verts], dtype=float)
    v4 = np.hstack([pos, np.ones((len(pos), 1))])
    groups = rb['groups']
    idx = rb['indices']
    vtog = [-1] * len(verts)
    for gi, g in enumerate(groups):
        start, count = g[2], g[3]
        for j in range(start, start + (count - count % 3), 3):
            for k in (0, 1, 2):
                vi = idx[j + k]
                if vtog[vi] < 0:
                    vtog[vi] = gi
    acc = np.zeros((len(pos), 4))
    for vi, v in enumerate(verts):
        gi = vtog[vi]
        if gi < 0:
            continue
        remap = groups[gi][6]
        w = v['weights']
        for k in range(4):
            q = ((w >> (8 * k)) & 0xFF) / 255.0
            if q <= 0.0:
                continue
            slot = v['bones'][k]
            if not (0 <= slot < len(remap)):
                continue
            gb = int(remap[slot])
            if 0 <= gb < len(skel):
                acc[vi] += q * (v4[vi] @ P[gb])
    return acc[:, 0:3]


def hausdorff(a, b, chunk=256):
    """max over a of the distance to the nearest point of b (and the reverse)."""
    def one_way(p, q):
        worst = 0.0
        for i in range(0, len(p), chunk):
            d = p[i:i + chunk, None, :] - q[None, :, :]
            worst = max(worst, float(np.sqrt((d * d).sum(axis=2)).min(axis=1).max()))
        return worst
    return max(one_way(a, b), one_way(b, a))


def _m4(m):
    a = np.eye(4)
    a[0:3, 0:3] = np.array(m[0], dtype=float)
    a[3, 0:3] = np.array(m[1], dtype=float)
    return a


def hoist_context(sk, anim, bones, rig_scale, nframes, fps, clip_sk=None):
    """(carrier-subtree bone indexes, T(t) curve) for the clip (spec §17 V6).

    Recomputed from the PRE-hoist frames with the same helpers `to_walk_bone`
    uses, so a bone outside the carrier subtree that merely gains the body's
    world travel is classified as a legal relocation, not a pose error.
    """
    try:
        pre, _b, _t = G2S.build_frames(sk, anim, fps=fps, rig_scale=rig_scale,
                                       clip_sk=clip_sk)
        W = G2S.world_mats(pre, bones)
        carriers = G2S.root_carriers(pre, bones, mats=W)
    except Exception:
        return set(), None
    if not carriers:
        return set(), None
    sizes = G2S.subtree_sizes(bones)
    trunk = set(G2S.trunk_chain(bones))
    pool = [i for i in carriers if i in trunk] or carriers
    body = max(pool, key=lambda i: sizes[i])
    T = [W[t][body][1][2] - W[0][body][1][2]
         for t in range(min(nframes, len(pre)))]
    kids = {}
    for i, b in enumerate(bones):
        kids.setdefault(b['parent'], []).append(i)
    covered = set(carriers)
    stack = list(carriers)
    while stack:
        i = stack.pop()
        for child in kids.get(i, []):
            if child not in covered:
                covered.add(child)
                stack.append(child)
    return covered, T


def clips_for(model, out_dir, stem):
    """Resolve one clip per KB role (spec §17 V2).

    The original `<stem>_<role>.bsa` lookup is kept.  The batch pipeline writes
    `<stem>_<set>_<kind>.bsa` and records them in `*.clips.json`; those are
    read as a second source so old-style hero models can be audited too.
    """
    by_kind = {}
    try:
        for c in G2S.clips_of(model):
            by_kind.setdefault(c['kind'], []).append(c['uid'])
    except Exception:
        pass
    found = {}
    for role, kinds in ROLES.items():
        path = os.path.join(out_dir, '%s_%s.bsa' % (stem, role))
        if not os.path.exists(path):
            continue
        uid = None
        for k in kinds:
            if by_kind.get(k):
                uid = by_kind[k].pop(0)
                break
        if uid is None:
            print('   [skip] %s (no source clip among %s)'
                  % (os.path.basename(path), ', '.join(kinds)))
            continue
        found[role] = (role, path, uid)

    manifests = (glob.glob(os.path.join(out_dir, 'bsa', '*.clips.json')) +
                 glob.glob(os.path.join(out_dir, '*.clips.json')))
    for manifest in manifests:
        try:
            with open(manifest, encoding='utf-8') as fh:
                doc = json.load(fh)
        except Exception:
            continue
        mdl = str(doc.get('model') or '')
        if mdl != model and mdl.lower() != str(stem).lower():
            continue
        for clip in doc.get('clips') or []:
            path, uid, kind = clip.get('file'), clip.get('uid'), clip.get('clip')
            # The manifest's `model` is the SOURCE name; two different output
            # stems can share it (Haven ArchAngel_LOD vs Renegades).  The clip
            # stem carries the output stem as a prefix -- use that.
            cstem = str(clip.get('stem') or '').lower()
            if not cstem.startswith(str(stem).lower() + '_'):
                continue
            if not path or not uid or not os.path.exists(path):
                continue
            for role, kinds in ROLES.items():
                if role in found or kind not in kinds:
                    continue
                found[role] = (role, path, uid)
                break
    return [found[r] for r in ROLES if r in found]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('model')
    ap.add_argument('--dir', required=True)
    ap.add_argument('--stem', required=True)
    ap.add_argument('--fps', type=float, default=30.0)
    ap.add_argument('--mesh', action='store_true',
                    help='also compare the posed MESHES (Hausdorff distance)')
    ap.add_argument('--chain', nargs=2, action='append', default=[],
                    metavar=('PROP', 'HAND'),
                    help='also audit this prop/hand bone chain (repeatable); '
                         'these bones are compared even without vertex weight')
    args = ap.parse_args()

    info = xdb.model_info(resolve_model_path(args.model))
    sk = gr2.read_skeletons(gr2.load(os.path.join(
        xdb.EXTRACT_ROOT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]
    meshes = geometry.load(os.path.join(xdb.EXTRACT_ROOT, 'bin', 'Geometries',
                                        info['geometry_uid']), want_skin=True)
    bma_path = os.path.join(args.dir, args.stem + '.bma')
    if not os.path.exists(bma_path):                  # spec §17 V2b
        bma_path = os.path.join(args.dir, 'bma', args.stem + '.bma')
    rb = bms_reader.read_bms(bma_path)
    kb_sk = rb['skeleton']
    kb_names = [b[0] for b in kb_sk]
    parents = [b[1] for b in kb_sk]
    deform = deforming_bones(rb)
    rig_scale = gr2.root_scale(sk)
    print('== %s -> %s   source %d bones, written %d bones, %d deform vertices, '
          'rig root scale_shear %.4f (bone pivots only)'
          % (args.model, args.stem, len(sk['bones']), len(kb_sk), len(deform),
             rig_scale))

    # ---- [A] bind == inverse(rest pose we write) --------------------------
    # The oracle for "is the rig right" is NOT this check but `probe_granny_truth`
    # (the file's own InverseWorldTransform).  Here we only assert that our bind
    # is the exact inverse of the rest pose our .bsa frames are relative to, so
    # that frame-0 palette == identity; with a root scale K the .bma bind is a
    # *different matrix* than Granny's InvWT (it drops the 1/K, the pose carries
    # the K), so comparing against a derived source rest would be misleading
    # (spec move-root-continuity.md 3.2.2.5).
    rest_rows_kb, kb_bones = G2S.rest_rows(sk, rig_scale)
    kb_parents = [b['parent'] for b in kb_bones]
    rest_world_kb = kbmath.compose_matrices(
        [kbmath.engine_local_matrix(rest_rows_kb[i][1], rest_rows_kb[i][0])
         for i in range(len(kb_bones))], kb_parents)
    worst_bind, where = 0.0, ''
    for kbi, name in enumerate(kb_names):
        if kbi not in deform or kbi >= len(rest_world_kb):
            continue
        want = inv_world(rest_world_kb[kbi])
        bm = kb_sk[kbi][7]
        have = (((bm[0], bm[1], bm[2]), (bm[4], bm[5], bm[6]),
                 (bm[8], bm[9], bm[10])), (bm[12], bm[13], bm[14]))
        e = err(want, have)
        if e > worst_bind:
            worst_bind, where = e, name
    print('   [A] bind vs inverse(rest pose we write)  max %.6f   (%s)'
          % (worst_bind, where))

    # ---- [B] per clip pose ------------------------------------------------
    worst_all, worst_name = 0.0, None
    built_bones = G2B.build_bones(sk, rig_scale)[0]
    for role, path, uid in clips_for(args.model, args.dir, args.stem):
        anim_file = gr2.load(os.path.join(
            xdb.EXTRACT_ROOT, 'bin', 'animations', uid))
        anim = gr2.read_animations(anim_file)[0]
        clip_sk = gr2.read_skeletons(anim_file)[0]
        tracks = G2S.track_map(anim)
        _h, frames = bsa_io.read_bsa(path)
        e_body, at, walk_shift = 0.0, '', 0.0
        covered, Tcurve = hoist_context(sk, anim, built_bones, rig_scale,
                                        len(frames), args.fps, clip_sk=clip_sk)
        relocated = 0
        # §17 V3: prop/hand chains are audited even when neither bone carries
        # vertex weight (the original [B] loop skips those).
        src_names = [b['name'] for b in sk['bones']]
        chains = []
        for prop, hand in args.chain:
            chains.append({
                'prop': prop, 'hand': hand,
                'pi': next((i for i, n in enumerate(kb_names) if n == prop), None),
                'hi': next((i for i, n in enumerate(kb_names) if n == hand), None),
                'spi': next((i for i, n in enumerate(src_names) if n == prop), None),
                'shi': next((i for i, n in enumerate(src_names) if n == hand), None),
                'ep': 0.0, 'eh': 0.0, 'ds': [], 'dg': [],
            })
        for fi in range(len(frames)):
            t = min(anim['duration'], fi / args.fps)
            src = source_world(sk, tracks, t, clip_sk)
            kb = engine_world(frames[fi], parents)
            for kbi, name in enumerate(kb_names):
                src_i = next((i for i, b in enumerate(sk['bones'])
                              if b['name'] == name), None)
                if src_i is None or kbi not in deform:
                    continue                             # prefix bone / no weight
                sm = src[src_i]
                e = err(sm, kb[kbi])
                if e > 2e-3 and Tcurve is not None and fi < len(Tcurve) \
                        and kbi >= 4 and kbi not in covered:
                    # §17 V6: legal root-hoist relocation of a non-carrier chain.
                    expect = (sm[0], (sm[1][0], sm[1][1],
                                      sm[1][2] + Tcurve[fi]))
                    if err(expect, kb[kbi]) <= 2e-3:
                        relocated += 1
                        continue
                if e > e_body:
                    e_body, at = e, 'frame %d bone %s' % (fi, name)
            for ch in chains:
                if None in (ch['pi'], ch['hi'], ch['spi'], ch['shi']):
                    continue
                sp = src[ch['spi']]
                sh = src[ch['shi']]
                ch['ep'] = max(ch['ep'], err(sp, kb[ch['pi']]))
                ch['eh'] = max(ch['eh'], err(sh, kb[ch['hi']]))
                ch['ds'].append(math.dist(sp[1], sh[1]))
                ch['dg'].append(math.dist(kb[ch['pi']][1], kb[ch['hi']][1]))
        # how far the walk bone travels (informational: it is the relocated
        # root motion, not a pose error)
        wbi = next((i for i, n in enumerate(kb_names) if n == 'bip01'), None)
        if wbi is not None:
            w0 = engine_world(frames[0], parents)[wbi]
            wN = engine_world(frames[-1], parents)[wbi]
            walk_shift = wN[1][2] - w0[1][2]
        flag = 'ok' if e_body < 2e-3 else 'DEVIATES'
        mesh = ''
        if args.mesh:
            worst_h = 0.0
            for fi in (0, len(frames) // 3, (2 * len(frames)) // 3,
                       len(frames) - 1):
                t = min(anim['duration'], fi / args.fps)
                a = skinned_source(meshes, sk, tracks, t, rig_scale, clip_sk)
                b = skinned_written(rb, frames[fi], parents)
                worst_h = max(worst_h, hausdorff(a, b))
            mesh = '  mesh %.4f' % worst_h
        print('   %-9s %-26s frames %3d  pose max %.6f  walk-bone dz %+.4f  '
              '%s%s  relocated=%d'
              % (role, os.path.basename(path), len(frames), e_body,
                 walk_shift, flag, mesh, relocated))
        for ch in chains:
            if None in (ch['pi'], ch['hi'], ch['spi'], ch['shi']):
                print('   chain %s -> %s  bone not found in source/written skeleton'
                      % (ch['prop'], ch['hand']))
                continue
            ds, dg = ch['ds'], ch['dg']
            print('   chain %-26s -> %-12s  src %.4f..%.4f spread %.4f | '
                  'gen %.4f..%.4f spread %.4f  err prop %.6f hand %.6f'
                  % (ch['prop'][:26], ch['hand'][:12],
                     min(ds), max(ds), max(ds) - min(ds),
                     min(dg), max(dg), max(dg) - min(dg),
                     ch['ep'], ch['eh']))
        if e_body > worst_all:
            worst_all, worst_name = e_body, '%s (%s)' % (role, at)
    print('   [B] worst pose deviation: %.6f   %s' % (worst_all, worst_name))


if __name__ == '__main__':
    main()
