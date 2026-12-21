"""HoMM5 GR2 clips -> King's Bounty `.bsa` (one file per clip).

Mapping contract: `notes/02-kb-mapping.md §5`. A KB `.bsa` stores, per frame, one
28-byte slot per bone — `quat(x,y,z,w)` + `pos(x,y,z)` — and the slot index IS
the bone index of the matching `.bma` (`bsa-format.md`). So the bone order here
must come from the same builder the `.bma` used: `geom_to_bma.build_bones`.

Values written are the source LOCAL transforms after the axis map (§2):

    q_stored = m2q( M · q2m(q_source) · M )      (M is the (x,z,y) reflection)
    pos      = M · pos_source                    (no scaling: spec 3.2.2.4)

and the engine rebuilds the local as `q2m(q)^T`, so at rest the palette
`bind · world` is the identity — `tools/verify_conventions.py` measures 0.0.

Frames: `round(duration * fps) + 1`, fps default 30; the atom's `/fr:` decides
playback speed, so the clip length in seconds is what we preserve.

Usage:
  python -B tools/gr2_to_bsa.py Peasant -o out/bsa
  python -B tools/gr2_to_bsa.py Peasant --list
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import bsa_io              # noqa: E402
import geom_to_bma as G2B  # noqa: E402  (bone builder shared with the bma path)
import gr2                 # noqa: E402
import kbmath              # noqa: E402
import xdb                 # noqa: E402


# --------------------------------------------------------------- curve eval
def sample_curve(curve, t, dim_hint=0):
    """Port of the community `sampleCurve` (src/scene/animation.ts:174)."""
    knots = curve['knots']
    controls = curve['controls']
    dim = curve['dim']
    if not dim or not knots:
        return None
    n = len(knots)
    if n == 1 or curve['degree'] == 0:
        return controls[0:dim]
    if t <= knots[0]:
        return controls[0:dim]
    if t >= knots[n - 1]:
        return controls[(n - 1) * dim:(n - 1) * dim + dim]
    i = 1
    while i < n - 1 and knots[i] <= t:
        i += 1
    t0, t1 = knots[i - 1], knots[i]
    u = (t - t0) / (t1 - t0) if t1 > t0 else 0.0

    if curve['degree'] <= 1:
        out = []
        for c in range(dim):
            a = controls[(i - 1) * dim + c]
            b = controls[i * dim + c]
            out.append(a + (b - a) * u)
        return out

    def at(k, c):
        k = min(max(k, 0), n - 1)
        return controls[k * dim + c]

    out = []
    for c in range(dim):
        p0, p1, p2 = at(i - 2, c), at(i - 1, c), at(i, c)
        a = (p0 + p1) * 0.5
        d = (p1 + p2) * 0.5
        inv = 1.0 - u
        out.append(inv * inv * a + 2 * inv * u * p1 + u * u * d)
    return out


def sample_quat(curve, t, fallback):
    v = sample_curve(curve, t)
    if not v or len(v) < 4:
        return fallback
    l = math.sqrt(sum(c * c for c in v[:4]))
    if l < 1e-8:
        return (0.0, 0.0, 0.0, 1.0)
    return tuple(c / l for c in v[:4])


# ------------------------------------------------------------------- clips
def _drop_tests(paths):
    return [p for p in paths
            if '\\TESTS\\' not in p and '/TESTS/' not in p]


def _model_subdir(model_path):
    """`_(Model)/A/B/x.(Model).xdb` -> `A/B` (the mirrored `_(AnimSet)` dir)."""
    rel = model_path.replace('\\', '/')
    marker = '_(Model)/'
    if marker not in rel:
        return ''
    sub = rel.split(marker, 1)[1]
    return sub.rsplit('/', 1)[0] if '/' in sub else ''


def _typed_animsets(d, name):
    """`X.(AnimSet).xdb` / `X-<variant>.(AnimSet).xdb` inside one directory."""
    if not os.path.isdir(d):
        return []
    low = name.lower()
    out = []
    for p in sorted(os.listdir(d)):
        pl = p.lower()
        if '(animset)' not in pl or not pl.endswith('.xdb'):
            continue
        # exact `<name>.(AnimSet).xdb` or a `<name>-variant` set; the dash keeps
        # `Peasant` from also matching `PeasantHut`
        if pl.startswith(low + '-') or pl.startswith(low + '.(animset)'):
            out.append(os.path.join(d, p))
    return out


def _untyped_animsets(d, name):
    """Old-style `X-arena.xdb` / `X-adv.xdb` sitting NEXT TO the model document.

    ToE's post-launch content and the H5A1 leftovers keep both the `<Model>` and
    its AnimSets in `Characters/Creatures/<family>/` with no `.(Type)` infix and
    no `_(AnimSet)` mirror (measured: `Hydra-arena.xdb`, and `_(AnimSet)` has no
    `Creatures/Dungeon` directory at all — spec homm5-playback.md §13.2 #4).
    Only `<name>-arena.` / `<name>-adv.` are accepted: `Hydra-arena-stir00.xdb`
    is a `<BasicSkelAnim>`, not a set, and must not be picked up here.
    """
    if not d or not os.path.isdir(d):
        return []
    low = name.lower()
    out = []
    for p in sorted(os.listdir(d)):
        pl = p.lower()
        if not pl.endswith('.xdb'):
            continue
        if pl.startswith(low + '-arena.') or pl.startswith(low + '-adv.'):
            out.append(os.path.join(d, p))
    return out


def _local_animsets(name, model_path):
    """AnimSets of this model, same directory first, then the `_(AnimSet)` mirror."""
    out = []
    if model_path:
        d0 = os.path.dirname(os.path.abspath(model_path))
        out.extend(_untyped_animsets(d0, name))
        # Some old-style folders also keep a bare typed set beside the model
        # (measured: `Characters/Creatures/Dwarves/T1_Dwarf/Defender.(AnimSet).xdb`,
        # which is not mirrored under `_(AnimSet)` at all).
        out.extend(_typed_animsets(d0, name))
    sub = _model_subdir(model_path) if model_path else ''
    if sub:
        out.extend(_typed_animsets(
            os.path.join(xdb.EXTRACT_ROOT, '_(AnimSet)', *sub.split('/')), name))
    return _drop_tests(out)


def _clip_signature(path):
    """{kind: uid} of one AnimSet — used to tell duplicates from rivals."""
    sig = {}
    base = os.path.dirname(path)
    for item in xdb.animset_info(path):
        doc = xdb.resolve_href(item['href'], base=base)
        uid = xdb.basicalskelanim_uid(doc) if os.path.exists(doc) else None
        if uid:
            sig[item['kind']] = uid
    return tuple(sorted(sig.items()))


def find_animsets(name, model_path=None, note=None):
    """AnimSets for `name`, resolved from the MODEL's own directory first.

    Why (notes/03-batch-haven.md §3.3): the basename glob is not unique. HoMM5
    ships `_(AnimSet)/Heroes/Knight_Path/Cross01-adv.(AnimSet).xdb` AND
    `_(AnimSet)/Heroes/DemonLord_Path/Cross01-adv.(AnimSet).xdb`; the two models
    are named `Cross01` but have different rigs (15 vs 3 bones) and clips of
    different lengths, so a glob fed each model the other's animation (measured:
    the written .bsa had 241 frames where the model's own clip has 33).
    `_(AnimSet)` mirrors `_(Model)`, so the model's own directory is the answer.

    Falls back to the glob only when the model's directory has no AnimSet
    (`Paladin` -> Cuscenes/FPP, several `Buildings/Dwelings/*`). If the fallback
    hits several directories that describe DIFFERENT clips, that is ambiguous:
    return nothing and put the reason in `note` — a missing animation is
    recoverable, a wrong one is not.
    """
    local = _local_animsets(name, model_path)
    if local:
        return local
    pats = ['%s-arena.(AnimSet).xdb' % name, '%s-adv.(AnimSet).xdb' % name,
            '%s.(AnimSet).xdb' % name]
    out = []
    for p in pats:
        out.extend(glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(AnimSet)', '**',
                                          p), recursive=True))
    # `_(AnimSet)/TESTS/**` holds developer leftovers that point at animations the
    # shipped data never included (measured: 6 of Cleric's 7 "clips" there have no
    # bin/animations entry in ANY pak). Real content lives under Creatures/.
    out = sorted(set(_drop_tests(out)))
    if not out:
        return out
    dirs = {os.path.dirname(p).lower() for p in out}
    if len(dirs) > 1:
        sigs = {}
        for p in out:
            sigs.setdefault(_clip_signature(p), []).append(p)
        if len(sigs) > 1:
            if note is not None:
                note.append('%s: %d AnimSets of the same name in different '
                            'directories (%s) describe different clips; skipped'
                            % (name, len(out),
                               ', '.join(sorted(os.path.basename(os.path.dirname(
                                   p)) for p in out))))
            return []
        out = sorted(sigs.values())[0]
    return sorted(out)


def clips_from_set(path, note=None):
    """Clips of ONE AnimSet document (no searching, no dedupe across sets).

    Lives here so `clips_of()` and the wired-donor lookup in `batch_convert.py`
    resolve hrefs through exactly one code path (absolute + relative, spec §12.2).
    """
    out = []
    tag = os.path.basename(path).split('.')[0]
    base = os.path.dirname(path)
    for item in xdb.animset_info(path):
        doc = xdb.resolve_href(item['href'], base=base)
        uid = xdb.basicalskelanim_uid(doc) if os.path.exists(doc) else None
        if not uid:
            if note is not None:
                note.append('%s: clip %s -> %s resolves to no document'
                            % (tag, item['kind'], item['href'].split('#')[0]))
            continue
        out.append({'kind': item['kind'], 'set': tag, 'uid': uid,
                    'anim_xdb': os.path.relpath(doc, xdb.EXTRACT_ROOT)
                    .replace('\\', '/')})
    return out


def clips_by_set(name, model_path=None, note=None):
    """[(set_tag, [clip, ...])] per AnimSet — NOT deduped across sets.

    `clips_of()` keeps one copy of a uid, and HoMM5 lists the same clip in both an
    `-adv` and an `-arena` set. The surviving copy then carries the tag of whichever
    set came first, so any consumer that filters by set tag silently loses it
    (measured 2026-10-30: `Angel_LOD` shipped 7 of 8 kinds because Angel's arena
    `idle00` had been deduped onto `Angel-adv`).
    """
    out = []
    for path in find_animsets(name, model_path, note):
        tag = os.path.basename(path).split('.')[0]
        got = clips_from_set(path, note)
        if got:
            out.append((tag, got))
    return out


def dedupe_clips(by_set):
    """Flatten `clips_by_set()` output, keeping the first copy of each uid."""
    clips, seen = [], set()
    for _tag, group in by_set:
        for clip in group:
            if clip['uid'] in seen:
                continue
            seen.add(clip['uid'])
            clips.append(clip)
    return clips


def clips_of(name, model_path=None, note=None):
    # HoMM5 mixes absolute and relative `<Anim href>` spellings; a relative one is
    # relative to the AnimSet document itself (spec §12.2) — handled in
    # `clips_from_set()`.
    return dedupe_clips(clips_by_set(name, model_path, note))


def track_map(anim):
    tracks = {}
    for group in anim['groups']:
        for tr in group['tracks']:
            tracks.setdefault(tr['name'], tr)
    return tracks


def source_locals(sk, tracks, t):
    """Per-bone (quat, pos) of the source in ITS OWN space, at time `t`.

    Untouched bones fall back to the skeleton's rest transform — not to identity:
    a clip that animates only the upper body must still have the legs standing
    where the rest pose put them.
    """
    out = []
    for b in sk['bones']:
        rest_q = b['rest']['orientation']
        rest_p = b['rest']['position']
        q, p = rest_q, rest_p
        tr = tracks.get(b['name'])
        if tr is not None:
            if tr['orientation']['dim'] == 4:
                q = sample_quat(tr['orientation'], t, rest_q)
            if tr['position']['dim'] == 3:
                v = sample_curve(tr['position'], t)
                if v and len(v) >= 3:
                    p = (v[0], v[1], v[2])
        out.append((q, p))
    return out


def clip_stem(stem, clip, taken=None):
    """`<stem>_<set>_<kind>`, disambiguated when two clips collide.

    `camera` has four `idle00` clips (four different `camera.(AnimSet)` files for
    a 2-bone rig whose bone names are identical, so the rig gate cannot separate
    them); without this they all wrote `camera_camera_idle00.bsa` and the last
    one won. Clips that are the same uid keep the plain name.
    """
    base = '%s_%s_%s' % (stem, clip['set'].split('-')[-1], clip['kind'])
    name = base
    if taken is not None:
        n = 2
        while name in taken and taken[name] != clip['uid']:
            name = '%s_%d' % (base, n)
            n += 1
        taken[name] = clip['uid']
    return name


# Clips whose horizontal travel belongs on the KB walk bone (spec
# move-root-continuity.md 3.1).  Granny (HoMM5) bakes the walk's root motion
# into the rig's trunk bone; KB's engine drives the base itself, so the travel
# has to live on bone3 (`bip01` slot) or it double-moves, the seam rule (+S at
# every straight boundary) cannot be met, and `locomotion_normalize` sees a
# zero-travel move and drops the clip.
LOCO_KINDS = ('move', 'moveStart', 'moveEnd')


def subtree_sizes(bones):
    """KB index -> number of bones in its subtree (itself included)."""
    kids = {}
    for i, b in enumerate(bones):
        kids.setdefault(b['parent'], []).append(i)
    sizes = {}

    def size(i):
        if i not in sizes:
            sizes[i] = 1 + sum(size(c) for c in kids.get(i, []))
        return sizes[i]

    for i in range(len(bones)):
        size(i)
    return sizes


def trunk_chain(bones, first=4):
    """KB indices on the rig's main spine chain(s).

    From every body root (a bone whose parent is not a body bone) follow the
    child with the largest subtree down to a leaf.  That path is where a
    Granny export puts the rig's trunk: HoMM5 `Demon` = `Global`(4) ->
    `Hip`(5) -> `Chest` -> ... (`Hip` is the parent of every deforming chain
    but *not* of `Global`, so "ancestor of every body bone" would stop one
    level too high and miss the bone that actually carries the walk).
    """
    n = len(bones)
    kids = {}
    for i, b in enumerate(bones):
        kids.setdefault(b['parent'], []).append(i)
    sizes = subtree_sizes(bones)

    def size(i):
        return sizes[i]

    # A bone that carries the body's walk must move most of the body; this
    # keeps the largest-subtree walk from drifting into an arm/wing chain.
    floor = max(4, int(0.25 * max(1, n - first)))
    chain = set()
    for root in kids.get(G2B.KB_ROOT_INDEX, []):
        i = root
        while i is not None and i >= first:
            if size(i) >= floor:
                chain.add(i)
            cs = kids.get(i) or []
            i = max(cs, key=size) if cs else None
    return sorted(chain)


def _parents(bones):
    return [b['parent'] for b in bones]


def world_mats(frames, bones):
    """Per-frame world matrices (row-vector convention) for every bone."""
    parents = _parents(bones)
    out = []
    for fr in frames:
        mats = [kbmath.engine_local_matrix(fr[i][1], fr[i][0])
                for i in range(len(bones))]
        out.append(kbmath.compose_matrices(mats, parents))
    return out


def _to_local(R_row, v_world):
    """World row-vector -> the local frame whose rotation is `R_row`."""
    return tuple(sum(v_world[k] * R_row[i][k] for k in range(3))
                 for i in range(3))


def root_carriers(frames, bones, eps=1e-3, ratio=0.85, mats=None):
    """Bones whose *own* local translation carries the clip's world travel.

    Detected in **world space**, not in the local z lane.  Reason (measured
    2026-10-26 on `Knight_LOD`): a bone's rest orientation decides which local
    axis is "forward".  `Flag_Global` sits at a 180-degree X rotation, so its
    child `Flag_stick` carries the walk in its **local y** lane
    (`0.343 -> 3.281`, which is world z `-0.343 -> -3.281`).  A z-lane-only
    detector misses it, the travel stays on the flag, `bone3` adds the body
    advance on top, and the flag moves **twice** the body (gates caught it:
    world dz -5.877 vs bone3 -2.938).

    A bone "owns" travel when its world z advance differs from its parent's,
    i.e. the advance appears in *its* local translation.  Descendants of a
    carrier therefore score 0 and are not double-cancelled.
    """
    if not frames:
        return []
    W = mats if mats is not None else world_mats(frames, bones)
    parents = _parents(bones)
    net = [W[-1][i][1][2] - W[0][i][1][2] for i in range(len(bones))]
    own = []
    for i in range(len(bones)):
        p = parents[i]
        base = net[p] if (p is not None and p >= 0) else 0.0
        own.append(net[i] - base)
    top = max((abs(v) for v in own), default=0.0)
    if top <= eps:
        return []
    return [i for i, v in enumerate(own) if abs(v) >= ratio * top]


def to_walk_bone(frames, bones, walk_bone=3, eps=1e-3, ratio=0.85):
    """Hoist the body's world travel onto `walk_bone` (spec 3.1).

    Three facts decided the shape of this function, all measured:

    * HoMM5 `Demon`: the walk travelled on the trunk bone `Hip` (z +0.3168 ->
      -2.2961) while bones 0-3 were identity -- the walk was there, the
      contract lane was empty.
    * HoMM5 `Druid`: `Staff` is a *second* root-level chain that **tracks the
      hand** -- its world position stays 0.110 from `R_Hand` for the whole
      cycle.  Pinning it to its own f0 froze that tracking and the staff left
      the hand.
    * HoMM5 `Knight_LOD` (and every rig with rotated roots): the travel is not
      always written in the local z lane.  `Flag_stick` carries it in local y
      because its parent sits at 180 degrees X.  A z-lane-only move leaves that
      chain's travel in place and doubles it under `bone3`.

    So: the reference curve is the **body** carrier's world z curve (the
    carrier that owns the most of the rig, `Hip` 113 bones vs `Staff` 6), and
    that *same world curve* is subtracted from every carrier's local
    translation, converted into each carrier's own parent frame.  Then

        bone3(t)  = T(t)              (body advance; normalizer -> -S)
        body(t)   = body(0)           (constant)
        prop(t)   = prop(t) - T(t)    (offset to the body preserved)

    World x/y (lateral sway, vertical bob) are untouched because only the
    world-vertical-forward vector is removed.  Returns the moved distance.
    """
    if not frames:
        return 0.0
    base = frames[0][walk_bone][0][2]
    if max(abs(fr[walk_bone][0][2] - base) for fr in frames) > eps:
        return 0.0                      # generator already used the right lane

    W = world_mats(frames, bones)
    carriers = root_carriers(frames, bones, eps=eps, ratio=ratio, mats=W)
    if not carriers:
        return 0.0

    parents = _parents(bones)
    sizes = subtree_sizes(bones)
    trunk = set(trunk_chain(bones))
    pool = [i for i in carriers if i in trunk] or carriers
    body = max(pool, key=lambda i: sizes[i])

    T = [W[t][body][1][2] - W[0][body][1][2] for t in range(len(frames))]

    def shift(bone, sign):
        p = parents[bone]
        for t, fr in enumerate(frames):
            if abs(T[t]) < 1e-12:
                continue
            R = W[t][p][0] if (p is not None and p >= 0) else (
                (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
            d = _to_local(R, (0.0, 0.0, T[t]))
            px, py, pz = fr[bone][0]
            fr[bone] = ((px + sign * d[0], py + sign * d[1], pz + sign * d[2]),
                        fr[bone][1])

    for i in carriers:
        shift(i, -1.0)
    shift(walk_bone, +1.0)
    return T[-1]


# ---------------------------------------------------------------------------
# base yaw (facing) -- spec move-root-continuity.md 3.2
# ---------------------------------------------------------------------------
YAW_FIX_DEG = 15.0
TRUNK_WORDS = ('hip', 'pelvis', 'spine', 'chest', 'torso', 'abdomen')


def _kb_local_rows(Wkb, parents, remap, n_bones):
    """KB-space rigid worlds -> KB local (pos, quat) rows."""
    row = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))] * n_bones
    row = list(row)
    for i in range(len(parents)):
        new = remap.get(i)
        if new is None:
            continue
        p = parents[i]
        Ri = np.array(Wkb[i][0], dtype=float)
        ti = np.array(Wkb[i][1], dtype=float)
        if p is not None and p >= 0:
            Rp = np.array(Wkb[p][0], dtype=float)
            tp = np.array(Wkb[p][1], dtype=float)
            Rl = Ri @ Rp.T
            tl = (ti - tp) @ Rp.T
        else:
            Rl, tl = Ri, ti
        q = kbmath.mat_to_quat(tuple(tuple(float(x) for x in r)
                                     for r in Rl.T))
        row[new] = (tuple(float(x) for x in tl), q)
    return row


def rest_rows(sk, rig_scale=1.0):
    """The model rest as KB rigid locals (spec homm5-playback.md 20.8)."""
    bones, remap, _ = G2B.build_bones(sk, rig_scale)
    Wsrc = G2B.rest_worlds_rigid(sk)
    Wkb = [G2B.kb_world(w[0], w[1]) for w in Wsrc]
    parents = [b['parent_index'] for b in sk['bones']]
    return _kb_local_rows(Wkb, parents, remap, len(bones)), bones


def _yaw_of(rel):
    return math.degrees(math.atan2(rel[0][2], rel[2][2]))


def base_yaw(frames, bones, rest_row):
    """Median trunk yaw of frame 0 against the rest pose, in degrees.

    Measured on HoMM5 (2026-10-26): `Imp` +62.8, `Demon` -48.4, `Balor` -70.1,
    `Druid` -9.5.  It is a *facing* offset, not a turn: within one model every
    clip carries the same sign and roughly the same value.
    """
    parents = _parents(bones)
    wr = kbmath.compose_matrices(
        [kbmath.engine_local_matrix(rest_row[i][1], rest_row[i][0])
         for i in range(len(bones))], parents)
    idx = [i for i, b in enumerate(bones)
           if any(k in b['name'].lower() for k in TRUNK_WORDS)]
    if not idx:
        idx = [4] if len(bones) > 4 else [0]
    W = kbmath.compose_matrices(
        [kbmath.engine_local_matrix(frames[0][i][1], frames[0][i][0])
         for i in range(len(bones))], parents)
    vals = []
    for i in idx:
        Rr, R0 = wr[i][0], W[i][0]
        Rt = [[Rr[c][r] for c in range(3)] for r in range(3)]
        rel = [[sum(Rt[r][k] * R0[k][c] for k in range(3)) for c in range(3)]
               for r in range(3)]
        vals.append(_yaw_of(rel))
    vals.sort()
    return vals[len(vals) // 2]


def _yaw_engine(deg):
    """Row-vector rotation about +y in the engine's convention."""
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return ((c, 0.0, -s), (0.0, 1.0, 0.0), (s, 0.0, c))


def apply_yaw(frames, yaw, walk_bone=3):
    """Rigid yaw of the whole rig on the walk bone (its own rotation only).

    Must run **after** `to_walk_bone`: the body advance is a translation on the
    walk bone expressed in its parent, so rotating the bone turns the body
    without turning the travel direction.  The other order would rotate the
    carriers' translations as well and send the walk off-axis.
    """
    Rc = _yaw_engine(yaw)
    for fr in frames:
        p, q = fr[walk_bone]
        R = kbmath.engine_local_matrix(q, (0.0, 0.0, 0.0))[0]
        Rn = [[sum(R[r][k] * Rc[k][c] for k in range(3)) for c in range(3)]
              for r in range(3)]
        fr[walk_bone] = (p, kbmath.mat_to_quat(kbmath.mat_transpose(Rn)))
    return yaw


def fix_base_yaw(frames, bones, rest_row, walk_bone=3, min_deg=YAW_FIX_DEG):
    """Rotate the rig so frame 0 faces forward; returns the applied yaw (0 = none)."""
    yaw = base_yaw(frames, bones, rest_row)
    if abs(yaw) < min_deg:
        return 0.0
    return apply_yaw(frames, yaw, walk_bone)


def build_frames(sk, anim, fps=30.0, rig_scale=1.0, clip_sk=None):
    """Sample one source animation into engine-space KB frames.

    Rest fallback = the CLIP skeleton's rest (Granny semantics); source worlds
    fold rest `scale_shear`, are rigidised, mapped to KB, then localised.
    Spec homm5-playback.md 20.8.
    """
    bones, remap, _ = G2B.build_bones(sk, rig_scale)
    bc = len(bones)
    rest_sk = clip_sk or sk
    tracks = track_map(anim)
    duration = anim['duration'] or 0.0
    frames_n = max(2, int(round(duration * fps)) + 1)
    parents = [b['parent_index'] for b in rest_sk['bones']]
    frames = []
    for fi in range(frames_n):
        t = min(duration, fi / fps) if duration > 0 else 0.0
        src = source_locals(rest_sk, tracks, t)
        mats = []
        for i, (q, p) in enumerate(src):
            R = np.array(kbmath.mat_transpose(kbmath.quat_to_mat(q)),
                         dtype=float)
            ss = (rest_sk['bones'][i].get('rest') or {}).get('scale_shear')
            S = np.eye(3) if not ss or len(ss) < 9 else \
                np.array(ss, dtype=float).reshape(3, 3)
            mats.append((tuple(tuple(float(x) for x in r)
                               for r in (S @ R)), tuple(p)))
        Wsrc = G2B.rigid_worlds(mats, parents)
        Wkb = [G2B.kb_world(w[0], w[1]) for w in Wsrc]
        frames.append(_kb_local_rows(Wkb, parents, remap, bc))
    return frames, bones, tracks


def convert_clip(info, sk, clip, out_dir, fps=30.0, quiet=False,
                 stem=None, taken=None, min_coverage=0.5, rig_scale=None):
    """`clip` is resolved against the SOURCE model; output is named for `info`.

    `rig_scale` is the root `scale_shear` (K): it multiplies the per-frame bone
    POSITIONS so the pivots match the authored mesh; the mesh itself is never
    scaled (spec `move-root-continuity.md` 3.2.2.5).  `None` = read it from the
    skeleton.

    `min_coverage` is the rig gate (notes/03-batch-haven.md §3.3): a clip whose
    tracks cover less than this fraction of the model's bones belongs to another
    rig. Measured on the two same-named `Cross01` models: the wrong AnimSet gives
    0.13 coverage, the right one 1.00. Returning None (instead of writing) is the
    point — a wrong clip plays garbage, a missing one falls back to the rest pose.

    `taken` maps already-used output stems to their clip uid so two clips that
    share (set, kind) cannot overwrite each other (`camera` has four idle00s).
    """
    if rig_scale is None:
        rig_scale = gr2.root_scale(sk)
    bones, remap, _ = G2B.build_bones(sk, rig_scale)
    bc = len(bones)
    apath = os.path.join(xdb.EXTRACT_ROOT, 'bin', 'animations', clip['uid'])
    if not os.path.exists(apath):
        raise SystemExit('animation binary missing: %s' % apath)
    f = gr2.load(apath)
    anims = gr2.read_animations(f)
    if not anims:
        raise SystemExit('%s carries no animation' % clip['uid'])
    anim = anims[0]
    clip_sk = gr2.read_skeletons(f)[0]

    tracks = track_map(anim)

    duration = anim['duration'] or 0.0
    frames_n = max(2, int(round(duration * fps)) + 1)
    src_bones = sk['bones']

    if min_coverage:
        hit = sum(1 for b in src_bones if b['name'] in tracks)
        cov = hit / float(len(src_bones) or 1)
        if cov < min_coverage:
            print('[skip] %-28s rig mismatch: %d/%d bones tracked (%.2f < %.2f)'
                  % (clip['kind'], hit, len(src_bones), cov, min_coverage))
            return None

    frames, _bones, _tracks = build_frames(sk, anim, fps=fps,
                                           rig_scale=rig_scale,
                                           clip_sk=clip_sk)
    rest_row, _rest_bones = rest_rows(sk, rig_scale)

    # spec move-root-continuity.md 3.1: locomotion travel belongs on bone3,
    # not on the rig's trunk bone.  Runs FIRST so the advance ends up on the
    # walk bone before any yaw correction (see apply_yaw).
    root_travel = 0.0
    if clip['kind'] in LOCO_KINDS:
        root_travel = to_walk_bone(frames, bones)
        if not quiet and abs(root_travel) > 1e-3:
            print('[root] %-26s trunk z travel %+.4f -> bone%d'
                  % (clip['kind'], root_travel, 3))

    # WITHDRAWN 2026-10-26 (user ruling + counter-evidence): do NOT rotate the
    # rig by its frame-0 yaw.  The offset is HoMM5's own animation data, not a
    # conversion error: in `Imp`'s move the `Hip` carries a `dim == 4`
    # orientation track and its frame-0 value is 61.9 deg about world +Y against
    # the rest pose -- that is the pose HoMM5 plays, so rotating it rewrites
    # HoMM5's motion (and it pushed the Head, which is only +6.8 deg off, to
    # -57 deg; the walk looked worse in game).  Granny composes absolute local
    # tracks with no extra re-orientation
    # (homm5/vendor/homm5-editor-main/docs/ANIMATION_FORMAT.md 3/5), and KB's
    # facing comes from the hex direction index (sub_58FC60), not from the clip.
    # `base_yaw` stays as a diagnostic; the gate for "same as HoMM5" is
    # homm5/tools/verify_pose_fidelity.py -- see spec 3.2.1.
    yaw_fix = 0.0

    os.makedirs(out_dir, exist_ok=True)
    stem = clip_stem(stem or info['name'], clip, taken)
    out = os.path.join(out_dir, stem + '.bsa')
    header = {'version_lo': 0, 'version_hi': 2, 'bone_count': bc,
              'label_anim_header': bsa_io.LABEL_ANIMATION_HEADER}
    bsa_io.write_bsa(out, header, frames)
    if not quiet:
        print('[ok] %-28s %3d frames  %2d bones  %.2fs  %s'
              % (stem, frames_n, bc, duration, os.path.basename(out)))
    return {'clip': clip['kind'], 'set': clip['set'], 'uid': clip['uid'],
            'stem': stem,
            'source_anim': anim['name'], 'duration': duration,
            'fps': fps,
            'frames': frames_n, 'bones': bc, 'file': out,
            'root_travel': root_travel, 'yaw_fix': yaw_fix,
            'tracks': len(tracks), 'tracked_bones': sum(
                1 for b in src_bones if b['name'] in tracks)}


def model_of(name):
    hits = glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**',
                                  '%s.(Model).xdb' % name), recursive=True)
    if not hits:
        raise SystemExit('no model named %r' % name)
    return hits[0]


def sk_of(name):
    """The skeleton of `name` as a bone list (for the reuse check)."""
    info = xdb.model_info(model_of(name))
    return gr2.read_skeletons(gr2.load(os.path.join(
        xdb.EXTRACT_ROOT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('models', nargs='+')
    ap.add_argument('-o', '--out', default=os.path.join(ROOT, 'out', 'bsa'))
    ap.add_argument('--fps', type=float, default=30.0)
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--clips-from', default=None,
                    help='borrow the AnimSet of another model with the same rig')
    a = ap.parse_args()

    for name in a.models:
        hits = glob.glob(os.path.join(xdb.EXTRACT_ROOT, '_(Model)', '**',
                                      '%s.(Model).xdb' % name), recursive=True)
        if not hits:
            print('[skip] no model named %r' % name)
            continue
        info = xdb.model_info(hits[0])
        if not info['skeleton_uid']:
            print('[skip] %s is not skinned' % name)
            continue
        sk = gr2.read_skeletons(gr2.load(os.path.join(
            xdb.EXTRACT_ROOT, 'bin', 'Skeletons', info['skeleton_uid'])))[0]
        source = a.clips_from or name
        notes = []
        if source != name:
            # Reuse is only safe when the rig is literally the same, so prove it:
            # same bone names in the same order with the same parents. HoMM5 ships
            # no arena AnimSet for Paladin at all (checked in BOTH installs' paks:
            # only Cavalier-arena exists), and its rig is identical to Cavalier's.
            src_sk = sk_of(source)
            same = ([(b['name'], b['parent_index']) for b in sk['bones']] ==
                    [(b['name'], b['parent_index']) for b in src_sk['bones']])
            if not same:
                print('[skip] %s: skeleton differs from %s, refusing to reuse '
                      'its clips' % (name, source))
                continue
            print('[note] %s: reusing %s clips (identical %d-bone rig; HoMM5 '
                  'ships no %s arena AnimSet)' % (name, source,
                                                  len(src_sk['bones']), name))
        clips = clips_of(source, model_of(source), notes)
        for n in notes:
            print('[note] %s' % n)
        if a.list:
            print('%s: %d clips' % (name, len(clips)))
            for c in clips:
                print('   %-14s %-16s %s' % (c['kind'], c['set'], c['uid']))
            continue
        report = []
        taken = {}
        for clip in clips:
            try:
                made = convert_clip(info, sk, clip, a.out, a.fps,
                                    a.quiet, taken=taken)
                if made:
                    report.append(made)
            except SystemExit as exc:
                print('[fail] %s/%s: %s' % (name, clip['kind'], exc))
        meta = os.path.join(a.out, info['name'] + '.clips.json')
        os.makedirs(a.out, exist_ok=True)
        with open(meta, 'w', encoding='utf-8') as fh:
            json.dump({'model': info['name'], 'skeleton': info['skeleton_uid'],
                       'clips': report}, fh, indent=1)


if __name__ == '__main__':
    main()
