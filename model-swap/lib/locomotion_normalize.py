"""Locomotion BSA post-processor for King's Bounty: Crossworlds.

Three features (spec: doc §6):

1. Normalize a generated {start,move,stop,lturn,rturn} BSA family so the
   engine's root contract holds — no position pops at any animation
   boundary (straight jumps exactly +1 stride, turn endpoints pinned to
   move, bone2 stride constants).  Only `move` is required; every other
   member is optional and simply skipped when absent.

2. Generate missing members from the normalized move (--gen-missing):
   start / stop (gait phase-wrapped synthesis) and lturn / rturn (move
   curve + bone1 ±60deg yaw).  Also --emit-uni writes the adventure-map
   `<prefix>_move_uni.bsa` (drift-free root variant).

3. In-place turn family clock/contra/clock2/contra2/slew (--gen-inplace).
   These are NOT move-linked: the engine rotates the actor itself by
   ±60/±120/180 deg (engine code) and the clip must carry a
   STATIC root — bone2 z = 0, bone3 no translation, f0 == fN, bone1
   identity.  Feeding them a translation-carrying clip such as `move`
   makes the unit lurch on every turn (observed in game 2026-10-02), and
   feeding them `death` for `slew` makes it lie down on a 180 about-face.
   Synthesized from a static source (`idle` by default; falls back to a
   staticized `move`), which is the engine's own documented fallback.

CLI (GUI-friendly: everything is also available via normalize_family()):
    python locomotion_normalize.py <dir> <prefix> [options]
    python locomotion_normalize.py file1.bsa file2.bsa ... [options]

Options:
    --gen-missing   synthesize absent start/stop/lturn/rturn from move
    --gen-inplace   synthesize absent clock/contra/clock2/contra2/slew
    --inplace-src F static source clip for --gen-inplace (default: idle if
                    found next to move, else `move` staticized)
    --emit-uni      also write <prefix>_move_uni.bsa (adventure map)
    --frames N      frame count for synthesized start/stop (default: derived
                  from the move clip -- contract)
    --backup        keep .lnm copies before rewriting
    --json          print machine-readable report (for GUI)

Works purely on BSA content + engine constants (stride 1.8 hex cell,
60deg hex turn), so it is shared by the npz retarget pipeline and the
direct FBX pipeline.
"""
import argparse
import json
import math
import os
import re
import shutil
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bsa_io import read_bsa, write_bsa  # noqa: E402

# Hex cell size in WORLD units.  The engine advances the actor's base by
# exactly one cell per move boundary, regardless of any scale
# (spec doc §4).  Never scale this constant.
HEX_CELL = 1.8
TURN_DEG = 60.0
START_NET_MAX_FRAC = 0.85   # start net must stay under one stride, else the
                            # stop would have to drift backwards to rest
WALK_BONE = 3          # generator contract: [3 dummies][target bones...]
STRIDE_BONE = 2
TURN_BONE = 1          # bone1: the turn-yaw carrier (contract point 4)
# --- 2026-10-18 (contract): the three lanes above are the KB generator
# contract, and they are now RESOLVED per rig instead of assumed.
#
# A rig that does not follow the contract gets its stride written where nothing
# can see it: Centaur.bma puts them at b1/b2/b3, which are dead-end helper
# nodes (they are an ancestor of 5 / 4 / 1 of the 152 bones), so the model
# steps in place while the engine advances the actor one cell -- "原地踏步 +
# 瞬移" -- and the old self-check passed because it read the very bones it had
# just written (contract recorded this as an open gap; 6.7.1.0.4 closes
# it).  Rule, in order:
#   1. if the declared (1,2,3) IS a body ancestor chain -> use it and change
#      NOTHING (83 of the 95 session models stay byte-identical);
#   2. else the NAME tier: rootdummy -> its only child -> its only child, with
#      parent[] validated (names disambiguate, they never SELECT a bone);
#   3. else the STRUCTURE tier: heaviest-child chain from the scene root,
#      accepted only when it clearly dominates (see _resolve_chain);
#   4. else REFUSE the root-chain rewrite -- never guess an index.
# set_root_chain() rebinds the three globals for one run, exactly like
# set_spawnscale() rebinds STRIDE; every gate and writer reads them at call
# time, so no call site can go stale.
ROOT_CHAIN_SOURCE = "default"     # default | name | hierarchy
# Largest world(z) span -- world = bone1.z + bone2.z + bone3.z -- still accepted
# as the zero-drift contract of a move_uni clip.  Measured 2026-10-14 over the
# 12 army uni targets present on disk: the zero-drift group spans
# 0.000000..0.060761, the drifting group 0.081247..1.820374, so 0.05 sits in
# the gap.  n=12, so this is an EMPIRICAL CUT, not a derived one (contract).
UNI_SPAN_MAX = 0.05
# --- 2026-10-14 (contract): BIP01_BONE / ACTION_ROOT_GATE and the action
# root-displacement transfer are GONE.  They were hardcoded to slots 3/4,
# which misfires on every rig whose root lane is not 1/2/3 -- on vanhelsing
# (lane 5/6/7) slot3/4 are two EQUIPMENT ANCHOR bones, so it would move one
# wrist item s motion onto the other.  It is a GD-converter debt and went out
# with the GD/TQ fork.  Do not reintroduce it here.
FAMILY = ("start", "move", "stop", "lturn", "rturn")

# The rest of the profile (STRIDE / B2_Z / PROF_Z / DEATH_DRIFT_MAX) is
# DERIVED from HEX_CELL and the atom's `main.spawnscale`, and is re-derived by
# set_spawnscale():
#
#     STRIDE = HEX_CELL / spawnscale
#
# Why: the RENDER path multiplies the animation root by spawnscale, but the
# base advance does not.  ASM chain (spec doc section):
# fn builds T(pos)*RotY(yaw)*Scale(spawnscale) -> fn ->
# fn -> fn (node+0x40) -> fn (mesh+0x14) ->
# fn uploads it transposed to c15; the skinning shader computes
# oPos = c0 * c15 * P_bone * v0, so the bone2/bone3 root translation IS
# scaled.  Hence the data must carry 1.8/spawnscale, or every straight
# boundary pops by 1.8*(spawnscale-1).  User-measured in game 2026-10-08:
# spawnscale=3 pops by ~3.6 -- very obvious.
#
# BMA game_scale / mainscale is a DIFFERENT channel (per-vertex
# c8.z = 1/mainscale) and does NOT scale animation root displacement, so it
# must not enter here -- see spec doc section.
#
# Stock corroboration: the gorguana family (spawnscale 0.741) ships bone2
# ladder 0 -> 2.4 -> 4.8, i.e. 1.8/0.75 (section).  The other ~75 stock units
# with spawnscale != 1 ship a plain 1.8 and therefore carry a residual of
# 1.8*(spawnscale-1) world units -- unnoticed because |spawnscale-1| is small.

STRIDE = HEX_CELL
SPAWN_SCALE = 1.0            # atom `main.spawnscale`; set via set_spawnscale()
B2_Z = {"start": 0.0, "move": STRIDE, "stop": 2 * STRIDE,
        "lturn": STRIDE, "rturn": STRIDE}
# `rush` is the engine's IN-PLACE-OF-STOP clip (the branch that would request
# "stop" requests "rush" instead -- evidence in spec doc
# "Rush -- 冲锋攻击" / doc 1.4.3), so it carries the STOP
# contract -- contract.  Measured on 30 original
# units (animation/*_rush.bsa): rush.fN == stop.fN exactly (30/30) and
# rush.f0 - move.fN == +S (30/30).  The middle surge is per-clip (0.0 .. 2.05)
# and is carried from the source, never invented.
RUSH_CONTRACT = "stop"
# `rush`'s INTERIOR is a stop-shaped arc (fast early, settling), not a straight
# line -- contract (2026-10-18).  A straight lane
# carries no performance, and `_pin_z`'s near-flat branch used to hand a flat
# rush source exactly that: a uniform glide over the whole clip, still sliding
# after the swing had visually ended (the user report: the model shifts forward
# a little AFTER the attack, a half cell = 0.9).  The threshold sits in a
# MEASURED gap (probe %TEMP%\opencode\probes\rush_arc_composed.py, 2026-10-18):
# straight ramps measure <= 0.044 (stock *_move: median 0.010, max 0.044) while
# 33/35 stock *_rush measure >= 0.231 (median 0.876, max 3.562); 2/35 are
# degenerate flats (dummydoll, spider).  A source carrying an arc keeps it as
# authored; one that carries none gets the stop arc.
RUSH_ARC_TOL = 0.05
# In-place turn family (contract / 6.4.1).  Not linked
# to move: static root, engine rotates the actor.  The degree values are for
# the report only -- the clip carries NO yaw (engine code passes the
# angle to the engine as an animation parameter).
INPLACE = ("clock", "contra", "clock2", "contra2", "slew")
# 2026-10-19 correction: the line above used to be read as "a stock in-place
# clip carries no yaw".  That is WRONG and was corrected 2026-10-18 (spec
# 6.4.3): stock in-place clips DO carry their own yaw ramp on a root-chain bone
# (atoms/ lineage on bone1, the animation/ lineage on bone2), and this tool
# writes/verifies that ramp.  The engine's degree table is what the clip's ramp
# is CHECKED against; it is not a substitute for the ramp.
#
# stock in-place turn lengths, medians measured 2026-10-05 (spec
# doc 6.4.2): the engine spreads the actor rotation
# over the FULL clip length, so turn clips must be short like stock's.
INPLACE_FRAMES = {"clock": 21, "contra": 21,
                  "clock2": 41, "contra2": 41, "slew": 31}
INPLACE_DEG = {"clock": 60.0, "contra": -60.0,
               "clock2": 120.0, "contra2": -120.0, "slew": 180.0}
# 2026-12-09 (contract, user ruling): when clock/contra carry data the
# +/-120 and +/-180 roles are DERIVED from that pivot performance instead of
# idle -- 2 copies for clock2/contra2, 3 for slew, each later copy starting
# at frame 1 (seam frame dropped).  idle is only the fallback when the base
# clip is absent.
INPLACE_BASE = {"clock2": "clock", "contra2": "contra", "slew": "clock"}
INPLACE_COPIES = {"clock2": 2, "contra2": 2, "slew": 3}

# fr:BASE:SCALED is the clip's BAKE rate, and the pair is always base : 2*base
# (official corpus 6828/7226).  The base does NOT track unit speed
# (arena_params/speed: corr ~0) nor spawnscale (0.5..1.4 flat).  The atom's own
# fr is NOT read: in a swapped unit it is usually the previous model's leftover.
#
# Two cases (user ruling 2026-12-09/10):
#   * a clip the tool GENERATED lives at the role's frame contract, so it gets
#     the role's bake fps exactly;
#   * a SOURCE clip keeps the role's stock DURATION, so its own frame count
#     scales the rate: base * clip_fc / stock_fc.
# ROLE_CONTRACT_FC below is the official stock frame count per role, measured
# on the unique clips referenced by data.kfs atoms (median, 2026-12-10).
FLIGHT = ("takeoff", "flight", "descent", "ldivert", "rdivert", "waft")
# 2026-12-15 (contract1.5): the flight family carries the same b2 stride lane as
# its ground twin (start=takeoff 0, move/flight S, stop/descent 2S, lturn S);
# stock waft also has b2.z=S (measured on the shipped animation/ clips).
FLIGHT_B2_MULT = {"takeoff": 0.0, "flight": 1.0, "descent": 2.0,
                  "ldivert": 1.0, "rdivert": 1.0, "waft": 1.0}


def _flight_b2z(key, stride=None):
    s = STRIDE if stride is None else stride
    return FLIGHT_B2_MULT.get(key, 0.0) * s


def _q_is_identity(q, tol=1e-3):
    return (abs(abs(q[3]) - 1.0) <= tol
            and abs(q[0]) <= tol and abs(q[1]) <= tol and abs(q[2]) <= tol)


def _flight_carrier_from_model(model, ref_frame):
    """Deep dummy root carrier on ported rigs, from the model skeleton.

    Walks the dominant-coverage child chain below WALK_BONE and returns the
    last dummy bone whose reference pose is identity/zero.  Stock rigs end
    on a rotating or translated body bone -> None.
    """
    if not model or ref_frame is None:
        return None
    st = _chain_stats(model)
    if not st or st.get("mesh") != "ok" or st.get("total", 0) <= 0:
        return None
    n, cov, kids, total = st["n"], st["cov"], st["kids"], st["total"]
    if WALK_BONE >= n or len(ref_frame) <= WALK_BONE:
        return None
    cur, cand, seen = WALK_BONE, None, set()
    while cur not in seen:
        seen.add(cur)
        cands = [c for c in kids[cur]
                 if c < n and c < len(ref_frame)
                 and cov[c] >= 0.9 * total]
        if not cands:
            break
        nxt = max(cands, key=lambda c: (cov[c], st["size"][c]))
        p, q = ref_frame[nxt]
        if not (_q_is_identity(q)
                and max(abs(p[0]), abs(p[1]), abs(p[2])) <= 1e-4):
            break
        cand = nxt
        cur = nxt
    return cand


def _flight_carrier_from_frames(framesets, ref_frame=None):
    """Fallback carrier detection without a model: an identity-rotated bone
    below WALK_BONE whose y (height) or z (forward) translation moves, or
    differs from the ground reference pose (a constant flight-loop offset)."""
    fs = [f for f in framesets if f]
    if not fs:
        return None
    nb = min(len(f[0]) for f in fs)
    if ref_frame is not None and len(ref_frame) < nb:
        nb = len(ref_frame)
    if nb <= WALK_BONE + 1:
        return None
    best = None
    for b in range(WALK_BONE + 1, nb):
        ok = True
        span = 0.0
        for f in fs:
            for fr in f:
                if len(fr) <= b or not _q_is_identity(fr[b][1]):
                    ok = False
                    break
            if not ok:
                break
            ys = [fr[b][0][1] for fr in f]
            zs = [fr[b][0][2] for fr in f]
            span = max(span, max(ys) - min(ys), max(zs) - min(zs))
            if ref_frame is not None and len(ref_frame) > b:
                rp = ref_frame[b][0]
                for fr in f:
                    p = fr[b][0]
                    span = max(span, abs(p[1] - rp[1]),
                               abs(p[2] - rp[2]))
        if ok and span > 0.1:
            if best is None or (span, b) > best:
                best = (span, b)
    return best[1] if best else None


def _flight_deep_carrier(model, framesets, ref_frame):
    b = _flight_carrier_from_model(model, ref_frame)
    if b is not None:
        return b
    return _flight_carrier_from_frames(framesets, ref_frame)


def _flight_ref_xz(ref_frame, carrier):
    if carrier is None or ref_frame is None or len(ref_frame) <= carrier:
        return 0.0, 0.0
    p = ref_frame[carrier][0]
    return float(p[0]), float(p[2])


def _neutralize_flight_carrier(frames, carrier, base_x, base_z):
    """Reset the deep carrier's horizontal x/z; its y (height) stays."""
    if carrier is None:
        return
    for fr in frames:
        if len(fr) <= carrier:
            continue
        p = list(fr[carrier][0])
        p[0], p[2] = base_x, base_z
        fr[carrier] = (tuple(p), fr[carrier][1])


def _flight_height_bone(carrier):
    return carrier if carrier is not None else WALK_BONE


def _flight_y(fr, carrier):
    return fr[_flight_height_bone(carrier)][0][1]


def _flight_landing_z(fr, carrier):
    """World z of the visual root: lanes 1/2/3 plus the deep carrier z."""
    cz = 0.0
    if carrier is not None and len(fr) > carrier:
        cz = float(fr[carrier][0][2])
    return _world_z(fr) + cz


def _flight_height_bone_from_frames(frames, carrier):
    """Pick the y lane with the largest height span in this clip."""
    if not frames or len(frames) < 2:
        return None
    nb = min(len(fr) for fr in frames)
    cands = [TURN_BONE, STRIDE_BONE, WALK_BONE]
    if carrier is not None and carrier not in cands:
        cands.append(carrier)
    best = None
    for b in cands:
        if b >= nb:
            continue
        ys = [fr[b][0][1] for fr in frames]
        span = max(ys) - min(ys)
        if best is None or span > best[0]:
            best = (span, b)
    if best is None or best[0] <= 0.05:
        return None
    return best[1]


def _flight_height_progress(frames, hb):
    n = len(frames)
    if hb is None or n < 2:
        return None
    y0 = frames[0][hb][0][1]
    y1 = frames[-1][hb][0][1]
    dy = y1 - y0
    if abs(dy) < 1e-9:
        return None
    out = []
    prev = 0.0
    for fr in frames:
        p = (fr[hb][0][1] - y0) / dy
        if p != p:
            p = prev
        p = min(1.0, max(prev, p))
        prev = p
        out.append(p)
    return out


def _flight_drop_frames(frames, hb):
    """Frames from descent start until the height reaches its final value."""
    if not frames or hb is None:
        return max(1, len(frames) - 1) if frames else 1
    ys = [fr[hb][0][1] for fr in frames]
    span = max(ys) - min(ys)
    if span <= 0.05:
        return max(1, len(frames) - 1)
    target = ys[-1]
    tol = max(0.02, 0.02 * span)
    for i, y in enumerate(ys):
        if abs(y - target) <= tol:
            return max(1, i)
    return max(1, len(frames) - 1)


def _flight_baseline_delta(flight_frames, descent_frames, carrier):
    """Extra horizontal flight baseline that a momentum-consistent landing needs.

    D = min(STRIDE, STRIDE * drop_frames / flight_fc); delta = max(0, D - S/2).
    This uses clip frame counts only: atom fr is deliberately not consulted.
    """
    if not flight_frames or not descent_frames:
        return 0.0
    hb = _flight_height_bone_from_frames(descent_frames, carrier)
    if hb is None:
        return 0.0
    drop = _flight_drop_frames(descent_frames, hb)
    s = STRIDE
    d = min(s, s * drop / float(max(1, len(flight_frames))))
    return max(0.0, d - 0.5 * s)


def _apply_flight_baseline(frames, key, delta, carrier):
    """Write the flight baseline on bone1.z (absolute, idempotent).

    bone1.z is a tool-owned lane for the flight family (all declared flight
    role clips author it at 0).  Absolute assignment keeps a second fix
    byte-identical and also clears a baseline left by an older additive
    release.
    """
    if not frames:
        return
    if key == "takeoff":
        hb = _flight_height_bone_from_frames(frames, carrier)
        ps = _flight_height_progress(frames, hb)
        if ps is None:
            n = len(frames)
            ps = [i / float(n - 1) if n > 1 else 1.0 for i in range(n)]
        for fr, p in zip(frames, ps):
            pos = list(fr[TURN_BONE][0])
            pos[2] = delta * p
            fr[TURN_BONE] = (tuple(pos), fr[TURN_BONE][1])
    elif key == "descent":
        hb = _flight_height_bone_from_frames(frames, carrier)
        ps = _flight_height_progress(frames, hb)
        if ps is None:
            # no height change to follow: release linearly so a generated
            # descent still meets the flight baseline (same fallback as
            # takeoff above) instead of jumping by delta at the seam
            n = len(frames)
            ps = [i / float(n - 1) if n > 1 else 0.0 for i in range(n)]
        for fr, p in zip(frames, ps):
            pos = list(fr[TURN_BONE][0])
            pos[2] = delta * (1.0 - p)
            fr[TURN_BONE] = (tuple(pos), fr[TURN_BONE][1])
    elif key in FLIGHT:
        for fr in frames:
            pos = list(fr[TURN_BONE][0])
            pos[2] = delta
            fr[TURN_BONE] = (tuple(pos), fr[TURN_BONE][1])


def _sync_flight_height_arc(frames, key, carrier):
    """Shape b3.z along the clip height change for takeoff/descent.

    The height bone is chosen from the root lanes plus an optional deep
    carrier (largest y span in this clip), so the rule is rig-agnostic.  The
    root moves diagonally while the height changes and stops at its end value
    once the height reaches ground or cruise height.
    """
    if key not in ("takeoff", "descent") or len(frames) < 2:
        return
    nb = min(len(fr) for fr in frames)
    cands = [TURN_BONE, STRIDE_BONE, WALK_BONE]
    if carrier is not None and carrier not in cands:
        cands.append(carrier)
    best = None
    for b in cands:
        if b >= nb:
            continue
        ys = [fr[b][0][1] for fr in frames]
        span = max(ys) - min(ys)
        if best is None or span > best[0]:
            best = (span, b)
    if best is None or best[0] <= 0.05:
        return
    hb = best[1]
    y0 = frames[0][hb][0][1]
    y1 = frames[-1][hb][0][1]
    dy = y1 - y0
    if abs(dy) < 0.05:
        return
    z0, z1 = _b3z(frames[0]), _b3z(frames[-1])
    prev = 0.0
    for fr in frames:
        if len(fr) <= hb:
            continue
        p = (fr[hb][0][1] - y0) / dy
        if p != p:
            p = prev
        p = min(1.0, max(prev, p))
        if p < 0.0:
            p = 0.0
        prev = p
        _set_b3z(fr, z0 + (z1 - z0) * p)


def flight_endpoints(move_frames, start_frames=None, stop_frames=None,
                     stride=None):
    """The bone3.z endpoints every flight role must land on (contract1.2).

    Endpoints, never lengths: takeoff/descent are not one stride, and the
    stock difference from `-STRIDE` is exactly the stop tail.  A missing
    start/stop leaves that end None -- the caller must NOT invent it.
    """
    s = STRIDE if stride is None else stride
    m0, mN = _b3z(move_frames[0]), _b3z(move_frames[-1])
    return {
        "takeoff": (_b3z(start_frames[0]) if start_frames else None, m0),
        "flight": (m0, mN),
        "descent": (mN, _b3z(stop_frames[-1]) if stop_frames else None),
        "waft": (m0, m0 - 3.0 * s),
        "ldivert": (m0, mN),
        "rdivert": (m0, mN),
    }


def apply_flight_family(roles, fix=True, gen=True, model=None,
                        gen_boxes=None, align_y=False):
    """Re-anchor / synthesize the flight roles an atom declares.

    Shared by the CLI (``--fix`` re-anchors, ``--gen-flight`` adds missing) and
    the GUI's flight option.  Pins bone3.z, writes the b2 stride lane and
    resets a deep root carrier's horizontal x/z (its y height curve stays).
    A clip shared by two roles is left alone (one file, two roles ->
    re-anchoring slides the other role).
    """
    rep = {"ok": False, "error": "", "written": [], "generated": [],
           "skipped": [], "flight": {}, "aligned": []}

    def _first(key):
        v = roles.get(key)
        if isinstance(v, (list, tuple)):
            v = v[0] if v else None
        return v

    def _frames(path):
        if not path or not os.path.isfile(str(path)):
            return None
        try:
            return read_bsa(str(path))[1]
        except Exception:
            return None

    def _hdr(path):
        try:
            return read_bsa(str(path))[0]
        except Exception:
            return None

    mv = _first("move")
    mf = _frames(mv)
    if not mf:
        rep["error"] = "no readable move= clip (the flight family anchors to it)"
        return rep
    sf = _frames(_first("start"))
    stf = _frames(_first("stop"))
    ends = flight_endpoints(mf, sf, stf)

    base_role = "flight" if _first("flight") else "move"
    base_p = _first(base_role)
    bf = _frames(base_p)
    bh = _hdr(base_p)
    if bf is None and base_role == "flight":
        # Declared but absent: the inline channel (normalize_universal) falls
        # back to `move` here, and the two channels must answer the same
        # question -- otherwise the GUI generates nothing on exactly the atoms
        # the CLI generates from move (2026-12-13 audit).
        base_p = _first("move")
        bf = _frames(base_p)
        bh = _hdr(base_p)

    # 2026-12-15 (contract1.5): deep root carrier + b2 stride lane.  Ported
    # H6 rigs keep a dummy chain under bone3 and animate its deepest bone
    # with the whole-body height/travel; reset its x/z, keep its y.
    _fl_orig = {}
    for _k in FLIGHT:
        _p = _first(_k)
        if _p and os.path.isfile(str(_p)):
            _f = _frames(_p)
            if _f:
                _fl_orig[_k] = _f
    _ref_fr = sf[0] if sf else (mf[0] if mf else (stf[0] if stf else None))
    carrier = _flight_deep_carrier(model, list(_fl_orig.values()), _ref_fr)
    _base_x, _base_z = _flight_ref_xz(_ref_fr, carrier)
    _hb = _flight_height_bone(carrier)
    _actual_flight = _fl_orig.get("flight")
    _actual_descent = _fl_orig.get("descent")
    if (_actual_flight and _actual_descent
            and len(_actual_flight[0]) != len(_actual_descent[0])):
        rep["error"] = ("flight and descent bone_count differ (%d vs %d): "
                        "they are not from the same rig"
                        % (len(_actual_flight[0]), len(_actual_descent[0])))
        return rep
    _fl_delta = 0.0
    if _actual_flight:
        if _actual_descent:
            _fl_delta = _flight_baseline_delta(
                _actual_flight, _actual_descent, carrier)
        elif fix and gen and _first("descent"):
            _fl_delta = 0.5 * STRIDE

    # one file, one role: a shared path is skipped, never re-anchored
    seen = {}
    for key in FLIGHT:
        p = _first(key)
        if p:
            seen.setdefault(_norm_path(p), []).append(key)
    _other_paths = set()
    for _k in (("move", "start", "stop", "idle", "lturn", "rturn")
               + tuple(INPLACE) + ("attack",)):
        _v = roles.get(_k)
        if isinstance(_v, (list, tuple)):
            _v = _v[0] if _v else None
        if isinstance(_v, str) and _v:
            _other_paths.add(_norm_path(_v))
    for _v in (roles.get("rush") or []):
        if isinstance(_v, str) and _v:
            _other_paths.add(_norm_path(_v))
    for _v in (roles.get("action") or []):
        if isinstance(_v, str) and _v:
            _other_paths.add(_norm_path(_v))
    for _k in FLIGHT:
        _p = _first(_k)
        if _p and _norm_path(_p) in _other_paths:
            seen.setdefault(_norm_path(_p), []).append("other")

    # A generated takeoff/descent is only meaningful when BOTH endpoints are
    # known (start.f0 / stop.fN).  Refuse before writing anything instead of
    # writing an unpinned clip that fails the gates.
    if fix and gen and bf is not None:
        for key in FLIGHT:
            p = _first(key)
            if not p or os.path.isfile(p):
                continue
            z0, zN = ends[key]
            if z0 is None or zN is None:
                rep["error"] = (
                    "%s: one endpoint is unknown (no %s) -- refusing to "
                    "generate an unpinned clip; provide the declared %s clip"
                    % (key, "start" if z0 is None else "stop",
                       "start" if z0 is None else "stop"))
                return rep

    for key in FLIGHT:
        p = _first(key)
        if not p:
            continue
        z0, zN = ends[key]
        if len(seen.get(_norm_path(p), [key])) > 1:
            rep["skipped"].append(key + ": file shared by another role")
            continue
        if os.path.isfile(p):
            if not fix:
                rep["skipped"].append(key + ": exists (check only)")
                continue
            if z0 is None or zN is None:
                rep["skipped"].append(
                    key + ": one endpoint is unknown (no %s) - left as "
                    "authored" % ("start" if z0 is None else "stop"))
                continue
            h = _hdr(p)
            f = [list(fr) for fr in _frames(p)]
            if z0 is not None and zN is not None:
                _pin_z(f, z0, zN)
            _set_b2(f, _flight_b2z(key))
            _neutralize_flight_carrier(f, carrier, _base_x, _base_z)
            _sync_flight_height_arc(f, key, carrier)
            _apply_flight_baseline(f, key, _fl_delta, carrier)
            try:
                _write_with_trail(p, h, f, model=model, gen_boxes=gen_boxes)
            except Exception as exc:
                rep["error"] = "%s: %s" % (key, exc)
                return rep
            rep["written"].append(p)
        elif fix and gen and bf is not None:
            if key == "waft":
                f = _repeat_clip(bf, 3)          # engine fallback = flight x3
            else:
                f = [list(fr) for fr in bf]
            if key == "takeoff":
                _y0 = (_flight_y(sf[0], carrier) if sf
                       else _flight_y(f[0], carrier))
                _ramp_bone_y(f, _hb, _y0, _flight_y(f[0], carrier))
            elif key == "descent":
                _y1 = (_flight_y(stf[-1], carrier) if stf
                       else _flight_y(f[0], carrier))
                _ramp_bone_y(f, _hb, _flight_y(f[0], carrier), _y1)
            elif key in ("ldivert", "rdivert"):
                _sign = -1 if key == "ldivert" else 1
                for _fi, _fr in enumerate(f):
                    _fr[TURN_BONE] = (_fr[TURN_BONE][0],
                                      _turn_yaw(_sign, _fi, len(f)))
            if z0 is not None and zN is not None:
                _pin_z(f, z0, zN)
            _set_b2(f, _flight_b2z(key))
            _neutralize_flight_carrier(f, carrier, _base_x, _base_z)
            _sync_flight_height_arc(f, key, carrier)
            _apply_flight_baseline(f, key, _fl_delta, carrier)
            try:
                _write_with_trail(p, bh, f, model=model, gen_boxes=gen_boxes)
            except Exception as exc:
                rep["error"] = "%s: %s" % (key, exc)
                return rep
            rep["generated"].append(p)
        else:
            rep["skipped"].append(key + ": missing")

    _aligned_y = {}
    if fix and align_y:
        # OPT-IN (2026-12-13): a source loop whose bone3.y baseline sits at a
        # different height than the takeoff end / descent start (H7's
        # Fly_Loop is -1.193 while the rest is 0) makes the family jump.  The
        # target is the cruise height the transitions already land on; the
        # loop (and the copies derived from it) is shifted by the delta, shape
        # preserved.  Never touches takeoff/descent (they ARE the reference).
        _ys = []
        for _k, _idx in (("takeoff", -1), ("descent", 0)):
            _p = _first(_k)
            if _p and os.path.isfile(_p):
                _f = _frames(_p)
                if _f:
                    _ys.append(float(_flight_y(_f[_idx], carrier)))
        if _ys:
            _target = sum(_ys) / len(_ys)
            for _k in ("flight", "waft", "ldivert", "rdivert"):
                _p = _first(_k)
                if not _p or not os.path.isfile(_p):
                    continue
                _f = _frames(_p)
                if not _f:
                    continue
                _delta = _target - float(_flight_y(_f[0], carrier))
                if abs(_delta) <= 0.15:
                    continue
                _h = _hdr(_p)
                _f = [list(fr) for fr in _f]
                for _fr in _f:
                    if _hb >= len(_fr):
                        continue
                    _pp = list(_fr[_hb][0])
                    _pp[1] += _delta
                    _fr[_hb] = (tuple(_pp), _fr[_hb][1])
                try:
                    _write_with_trail(_p, _h, _f, model=model,
                                      gen_boxes=gen_boxes)
                except Exception as exc:
                    rep["error"] = "%s: %s" % (_k, exc)
                    return rep
                rep["aligned"].append(_k)
                _aligned_y[_k] = round(_delta, 4)

    # Report AFTER align_y: y0/yN used to be captured before the alignment,
    # so the report showed the pre-alignment height (2026-12-15 audit).
    for key in FLIGHT:
        p = _first(key)
        if not p:
            continue
        f = _frames(p)
        if not f:
            continue
        _info = {
            "file": os.path.basename(str(p)),
            "fc": len(f),
            "f0": round(_b3z(f[0]), 4),
            "fN": round(_b3z(f[-1]), 4),
            "net": round(_b3z(f[-1]) - _b3z(f[0]), 4),
            "b2": round(f[0][STRIDE_BONE][0][2], 4),
            "y0": round(_flight_y(f[0], carrier), 4),
            "yN": round(_flight_y(f[-1], carrier), 4),
        }
        if key in _aligned_y:
            _info["y_aligned"] = _aligned_y[key]
        rep["flight"][key] = _info

    rep["ok"] = True
    return rep


def _ramp_bone_y(frames, bone, y0, y1):
    """Linear height ramp on the flight family's height carrier bone."""
    n = len(frames)
    if n < 2:
        return
    for i, fr in enumerate(frames):
        if bone >= len(fr):
            continue
        p = list(fr[bone][0])
        p[1] = y0 + (y1 - y0) * (i / float(n - 1))
        fr[bone] = (tuple(p), fr[bone][1])


def _ramp_b3_y(frames, y0, y1):
    """Linear height ramp on bone3.y (stock/H7 rig height lane)."""
    _ramp_bone_y(frames, WALK_BONE, y0, y1)


ROLE_BAKE_FPS = {
    "move": 25.0, "move_uni": 25.0, "run": 25.0, "attack": 25.0,
    "idle": 25.0, "idlemain": 25.0, "rare": 25.0, "spare": 25.0,
    "death": 25.0, "damage": 25.0, "respawn": 25.0,
    "start": 25.0, "stop": 25.0, "finish": 25.0,
    "cast": 25.0, "special": 25.0, "rush": 25.0,
    "evade": 25.0, "avoid": 25.0, "take": 25.0, "victory": 25.0,
    "clock": 40.0, "contra": 40.0, "clock2": 40.0, "contra2": 40.0,
    "slew": 35.0, "lturn": 25.0, "rturn": 25.0,
    "appear": 25.0, "disappear": 25.0, "telein": 25.0, "teleout": 25.0,
    "rotate": 25.0, "flight": 25.0, "dead": 25.0, "empty": 25.0,
    "victorymain": 25.0, "descent": 25.0, "takeoff": 25.0, "idle2": 25.0,
    "ldivert": 25.0, "rdivert": 25.0, "waft": 25.0,
    "cursor": 25.0, "rancor": 25.0, "happy": 25.0, "extra": 25.0,
    "click": 25.0, "release": 25.0, "charge": 25.0,
}

ROLE_CONTRACT_FC = {
    "move": 24, "move_uni": 24, "run": 21, "attack": 41,
    "idle": 81, "idlemain": 86, "rare": 81, "spare": 81,
    "death": 46, "damage": 31, "respawn": 46,
    "start": 16, "stop": 19, "finish": 21,
    "cast": 61, "special": 66, "rush": 28,
    "evade": 36, "avoid": 51, "take": 11, "victory": 56,
    "clock": 21, "contra": 21, "clock2": 21, "contra2": 21,
    "slew": 31, "lturn": 17, "rturn": 17,
    "appear": 81, "disappear": 61, "telein": 84, "teleout": 86,
    "rotate": 25, "flight": 16, "dead": 11, "empty": 6,
    "victorymain": 68, "descent": 31, "takeoff": 28, "idle2": 51,
    "ldivert": 16, "rdivert": 16, "waft": 31,
    "cursor": 46, "rancor": 61, "happy": 61, "extra": 91,
    "click": 15, "release": 12, "charge": 6,
}


PAIR_ANGLE_TOL = 2.0     # deg: respawn.f0 vs death.fN (a reversal is exact)
PAIR_POS_TOL = 0.02      # KB units, same order as the seam position gate


def _read_frames(path):
    try:
        return read_bsa(path)[1]
    except Exception:
        return None


def _pair_pose_offset(a, b):
    """(max bone angle deg, max |pos|) between two single frames, or None.

    Bone-wise, both directions (the quaternion double cover is handled by
    |dot|), so a correct reversal measures 0/0 regardless of quat signs.
    """
    if not a or not b:
        return None
    n = min(len(a), len(b))
    ang = pos = 0.0
    for i in range(n):
        (pa, qa), (pb, qb) = a[i], b[i]
        d = abs(sum(x * y for x, y in zip(qa, qb)))
        ang = max(ang, math.degrees(2.0 * math.acos(max(-1.0, min(1.0, d)))))
        pos = max(pos, math.dist(pa, pb))
    return ang, pos


def _fmt_fr_num(x):
    """The atom's own formatting rule: integer, else 3 decimals, no tail zeros."""
    x = float(x)
    if abs(x - round(x)) < 1e-4:
        return "%d" % int(round(x))
    return ("%.3f" % x).rstrip("0").rstrip(".")


def _rewire_atom_respawn(atom_path, value, backup=True):
    """Point ``animations.respawn=`` at ``value`` via atom_cli (the only writer)."""
    import subprocess
    cli = _find_atom_cli()
    if not cli:
        return False, "atom_cli.py not found (set ATOM_CLI)"
    last = ""
    for verb in ("set", "add"):
        cmd = [sys.executable, "-B", cli, verb, atom_path, "animations",
               "respawn=" + value, "--apply", "--json"]
        if not backup:
            cmd.append("--no-backup")
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
        except OSError as exc:
            return False, "atom_cli could not start: %s" % exc
        if p.returncode == 0:
            return True, ""
        last = ((p.stderr or "") + (p.stdout or "")).strip()[-300:]
        if verb == "set" and "no 'respawn'" not in last:
            break
    return False, last or "atom_cli refused the edit"



def generate_respawn(atom_path, roles, model=None, drop_hold=0, rewire=False,
                     backup=True):
    """Generate the respawn clip as the DEATH clip REVERSED (2026-12-11).

    Evidence: the stock pair is a reversal (``respawn.f0 == death.fN`` and
    ``respawn.fN == death.f0``; the frame counts differ only because the corpse
    hold is dropped).  The engine fetches the clip BY KEY NAME, so the target
    is the path ``respawn=`` already declares.  When that key points at the
    DEATH clip itself -- the "death played forward" state -- or is absent, the
    reversal goes to ``<death>_respawn.bsa`` and, with ``rewire=True``, the
    atom's key is pointed at it through atom_cli.
    """
    rep = {"ok": False, "error": "", "note": "", "written": [], "dst": None,
           "rewired": False, "atom_line": "", "fc": None, "need_atom": False}
    death = roles.get("death")
    if isinstance(death, (list, tuple)):
        death = death[0] if death else None
    if not death or not os.path.isfile(str(death)):
        rep["error"] = ("no readable death= clip: the reversal needs its "
                        "source")
        return rep
    death = str(death)
    respawn = roles.get("respawn")
    respawn = str(respawn) if respawn else None
    same = _same_file(respawn, death)
    if respawn and not same and os.path.isfile(respawn):
        rep["ok"] = True
        rep["note"] = ("the atom's respawn= already points at an existing file "
                       "(%s); left untouched (delete it to regenerate)"
                       % os.path.basename(respawn))
        return rep

    need_atom = False
    if respawn and not same:
        dst = respawn
    else:
        stem, ext = os.path.splitext(death)
        dst = stem + "_respawn" + ext
        need_atom = True

    _existed = os.path.exists(dst)
    import bsa_reverse as BR
    try:
        BR.reverse_bsa(death, dst, drop_hold=drop_hold,
                       model=model or BOX_MODEL)
    except Exception as exc:
        rep["error"] = "reversal failed: %s" % exc
        return rep

    def _drop_written():
        # A refusal must not leave the "broken" clip at the address the atom
        # declares.  Only delete what THIS call created -- never an old file.
        if not _existed:
            try:
                os.remove(dst)
            except OSError:
                pass

    hdr, rev = read_bsa(dst)
    hd, dfa = read_bsa(death)
    if not rev or not dfa:
        _drop_written()
        rep["error"] = "reversal produced no frames"
        return rep
    # reverse_frames drops the source TAIL before reversing, so rev[0] is
    # death[-1-drop], not death[-1] (2026-12-13 audit).
    _drop = max(0, int(drop_hold))
    o0 = _pair_pose_offset(dfa[-1 - _drop] if len(dfa) > _drop else dfa[-1],
                           rev[0])
    o1 = _pair_pose_offset(dfa[0], rev[-1])
    bad = [o for o in (o0, o1)
           if o is None or o[0] > PAIR_ANGLE_TOL or o[1] > PAIR_POS_TOL]
    if bad:
        _drop_written()
        rep["error"] = (
            "reversal verification failed (respawn.f0 vs death.fN: %.2f deg / "
            "%.3f; respawn.fN vs death.f0: %.2f deg / %.3f)"
            % (o0[0], o0[1], o1[0], o1[1]))
        return rep

    rep["written"].append(dst)
    rep["dst"] = dst
    rep["need_atom"] = need_atom
    rep["fc"] = len(rev)
    base, scaled = generate_fr(len(rev), "respawn", generated=True)
    value = "%s/fr:%s:%s" % (os.path.basename(dst), _fmt_fr_num(base),
                             _fmt_fr_num(scaled))
    rep["atom_line"] = "respawn=" + value
    if need_atom:
        if rewire:
            ok, msg = _rewire_atom_respawn(atom_path, value, backup=backup)
            rep["rewired"] = bool(ok)
            if not ok:
                rep["error"] = ("the clip was written but the atom could not be "
                                "rewired (%s); set [%s] by hand"
                                % (msg, rep["atom_line"]))
                return rep
        else:
            rep["note"] = ("wrote %s; the atom still points elsewhere -- set "
                           "[%s] or re-run with --rewire-atom"
                           % (os.path.basename(dst), rep["atom_line"]))
    rep["ok"] = True
    return rep


def generate_fr(fc, role, generated=False, ref=None):
    """Return the ``fr:BASE:SCALED`` pair for one animation value.

    A SOURCE clip is rescaled by its own frame count so it keeps the role's
    stock duration: ``base * fc / stock_fc``.

    MOVE-FAMILY GENERATED CLIPS SHARE MOVE'S DURATION (2026-12-14): the
    synthesizers do NOT put start/stop/turn at their role frame contract --
    ``synth_turn`` copies move's frames, ``loco_frames`` derives 0.73/0.805 of
    move, and ``_ramp_phase`` covers one full cycle -- so the old "generated ->
    bake fps" shortcut made a 49-frame turn play 1.96 s next to its 0.96 s
    move.  FAMILY generated clips now use the move contract: ``25 * fc / 24``
    (the stock move duration; equals ``fr_move * fc / fc_move`` once the source
    move is normalized).  Other generated roles keep their own rule
    (clock2/slew 2x/3x, flight scales).

    FLIGHT-FAMILY ROLES ALWAYS RESCALE (2026-12-13): ``--gen-flight`` does not
    resample its output (flight = a copy of the unit's loop, waft = 3 copies),
    so the "generated -> bake fps" shortcut would give a 42-frame loop 25:50 =
    1.68 s per cell (stock band 0.24-1.04 s) and a 124-frame waft 4.96 s --
    the exactly-reported "gliding is a slideshow".  The rule that reproduces
    the stock timings is the same formula as for sources: ``25 * fc / stock_fc``
    (stock_fc 16/28/31/31/16).  Measured stock durations at 25 fps: flight
    0.24-1.04 (median 0.54), takeoff 0.72-1.84 (1.24), descent 0.92-1.24
    (1.24), waft 1.00-1.84 (1.24), ld/rdivert 0.24-1.64 (0.44).

    The atom's current ``fr`` is deliberately not an input (it is usually the
    previous model's leftover).  Unknown roles fall back to 25 fps and are not
    rescaled (their stock frame count is unknown).

    A GENERATED ``rush`` is a copy of the unit's attack clip, so it can only be
    timed from that source: pass ``ref=(fc_attack, fr_attack)``.  Without a
    reference the duration is unknowable, so it raises instead of returning a
    bogus 25 fps pair (the GUI handles the same rule via fr_plan_for_role).
    """
    if generated and role == "rush":
        if not ref:
            raise ValueError("a generated rush copies the attack clip; "
                             "pass ref=(fc_attack, fr_attack)")
        fc_src, fr_src = ref
        base = float(fr_src) * float(fc) / float(fc_src)
        return base, base * 2.0
    base = float(ROLE_BAKE_FPS.get(role, 25.0))
    cf = ROLE_CONTRACT_FC.get(role)
    if generated and role in FAMILY:
        # one full gait: same duration as the move it was derived from
        base = (float(ROLE_BAKE_FPS["move"]) * float(fc)
                / float(ROLE_CONTRACT_FC["move"]))
    elif cf and (not generated or role in FLIGHT):
        base *= float(fc) / float(cf)
    return base, base * 2.0

# --- 2026-10-19 (contract): skeleton-scale consistency guard.  REPORT ONLY.
#
# A rig's bone LENGTHS live in the bones' local translations, which are the very
# numbers a clip carries -- so a clip authored in another unit scale (the
# homm6 port's source-metre exports, scale 1.0 instead of the unit's own 1.6)
# renders a uniformly smaller skeleton: the reported in-game symptom was
# "sinks into the ground while turning" (body height 1.2383 instead of 1.9813 at
# the hip, i.e. the whole skeleton at 0.625x, rotations bit-identical).
#
# Measured band (2026-10-19, 2145 same-rig clip pairs over the deployed slots
# plus the atoms/ and animation/ corpora): the MEDIAN ratio is 1.0000 from p1 to
# p99; only 9 pairs deviate by >10%, and only 2 of those are a UNIFORM scale --
# the reported unit's clock/contra at 0.6250 (uniform 1.000).  The rest are
# appear/cast/death effect clips whose ratio differs per bone (uniform
# 0.09-0.31), i.e. not a scale at all.  Hence:
SCALE_TOL = 0.05          # |median - 1| beyond this is suspicious
SCALE_UNIFORM_MIN = 0.90  # ...and it must be a UNIFORM scale to be reported
SCALE_MIN_SLOTS = 20      # comparable slots needed for the statistic to mean
SCALE_SCALE_TOL = 0.10    # "uniform" = within +-10% of the median ratio
SCALE_EPS = 1e-4          # a bone translation below this is "no length"
# Reference clip per family, first one present that is not the clip itself.
SCALE_REF_KEYS = ("idle", "idlemain", "move", "start", "stop")
# --- 2026-10-19 (contract): in-place root-baseline consistency.
# The in-place family must share ONE root baseline: the contract is "no travel"
# (contract) and the absolute value is the unit's own root offset, which IS
# rendered (visual = pos_base + R(facing) * L).  A member pinned to a different
# lineage's baseline (a ported clip whose frame 0 was a stride ladder's start,
# -0.9 = -STRIDE/2 instead of the unit's 0.0) teleports the unit half a cell at
# every turn boundary -- the user report this constant exists for.  Measured
# 2026-10-19 over 88 stock units with >= 2 in-place members: the within-unit
# spread is 0.0000 from p1 to p95, p99 = 0.0139, worst 0.0844 (animation/elf),
# while the reported defect is 0.9000.  The reference is the family's own
# median -- NOT the idle: 5 stock units keep five in-place members at a value
# the idle does not share (atoms/human/horsevalkyrie +0.5288 vs -0.0955).
ROOT_NG_TOL = 0.20

# Synthesized start/stop frame counts and velocity profiles are DERIVED from the
# move clip's frame count, not fixed.  contract.
#
# Stock keeps the per-frame RATE continuous across the seams: over 57 humanoid
# bip01 units the start.fN-segment / move.f0-segment ratio has median 0.95 (IQR
# 0.88~1.00, 91% inside 1+-0.25) and the move.fN / stop.f0 ratio median 1.05.
#
# What the old code actually produced (measured by running the parent commit's
# synth_start/synth_stop, NOT a hypothetical linear profile): start's seam ratio
# ran 0.033 (N_move=13) .. 0.121 (N_move=45) -- i.e. the accel clip ended at
# 3-12% of walk speed, far worse than it looks -- and the stop ratio crossed 1.0
# with move length (1.96 at N_move=13, 1.02 at 24, 0.53 at 45).  The old start
# used smoothstep (a BELL velocity: slow-fast-slow), so it decelerated again at
# the handoff; that is the "marching in place" the user reported.
#
# 24 was never justified: it arrived in b7f4019 as a gobot one-off and became
# the module default, unlike the in-place turn family which got a real corpus
# measurement (contract -> INPLACE_FRAMES).
#
# LEGACY: still 24 because out-of-tree callers pass it EXPLICITLY as an override
# (sibling pipeline/tools/deploy_*.py, reanchor_rest.py).  It is NOT what the tool
# defaults to any more -- every in-kernel default is None (= derive).  Do not
# read it as "the default frame count".
DEFAULT_SYNTH_FRAMES = 24
# Velocity profile endpoints as multiples of the clip's own mean step, and the
# frame-count ratio solved so the seam segments match (contract / 6.6.0.4).
# Stock's own curves are hand-authored per clip (start first value IQR 0.20~0.55),
# so these are defaults with room to move, not a reproduction of one clip.
# "move" is listed only to document that the constant walk profile is linear.
LOCO_V = {"start": (0.31, 1.46), "move": (1.00, 1.00), "stop": (1.61, 0.18)}
LOCO_FC_RATIO = {"start": 0.730, "stop": 0.805}
# Anti-aliasing floor, as a multiple of the move clip's own length.  The old
# code floored at n >= len(move)-1, which contradicts the seam derivation for
# any move longer than ~37 frames (it forced start to match move's length and
# put the seam ratio straight back to 0.5).  What actually broke on the
# 161-frame obelisk was >2x gait downsampling ("跳了几帧", 2026-10-04), so the
# floor is now "never sample more than 2x down".  contract.
LOCO_FC_MIN_RATIO = 0.5

# ---- idle<->start / stop<->idle BODY seam (contract, 2026-12-06) --------
# The root contract only covers bones 1-3.  The engine switches clips with a
# hard cut (doc C7), so the body pose at the seam has to
# be baked into the asset: start.f0 must read as the idle stance, stop.fN must
# hand the idle stance back.  Opt-in (callers pass idle_frames); default off.
BODY_BONE = 4            # bone 0..3 = the KB root chain ([3 dummies][body...])
IDLE_BRIDGE_RATIO = 0.40 # transition length as a fraction of the clip
IDLE_BRIDGE_MIN_FRAMES = 3
# K is deliberately NOT the whole clip: smoothstep over all 27 frames spends
# the first third moving only 26% of the pose while the root already advances
# ~0.19 m -> the feet slide.  At K=0.4*N the transition's own peak is
# ~97.2*1.5/10 = 14.6 deg/frame, still below move's own 43.81 deg/frame peak.


def _smoothstep(t):
    return t * t * (3.0 - 2.0 * t)


def _blend_body_frame(dst, src, t):
    """Pose-only blend: bone 0-3 come from `src` verbatim, bone>=4 from `dst`.

    `t=0` returns the idle body with the gait frame's root chain; `t=1`
    returns `src` exactly (no 1-ulp drift at the endpoint).  Quaternions use
    the same shortest-arc nlerp as `_lerp_frame`.
    """
    t = max(0.0, min(1.0, float(t)))
    out = []
    for i, (ps, qs) in enumerate(src):
        if i < BODY_BONE:
            out.append((ps, qs))
        elif t <= 0.0:
            out.append(dst[i])
        elif t >= 1.0:
            out.append((ps, qs))
        else:
            pd, qd = dst[i]
            p = tuple(pd[k] + (ps[k] - pd[k]) * t for k in range(3))
            q1 = np.asarray(qd, dtype=float)
            q2 = np.asarray(qs, dtype=float)
            if q1 @ q2 < 0:
                q2 = -q2
            q = (1.0 - t) * q1 + t * q2
            n = np.linalg.norm(q)
            q = q if n < 1e-9 else q / n
            out.append((p, tuple(q)))
    return out


def _bridge_count(n_frames, fade_frames=None):
    """Transition length K for the head/tail pose fade (contract)."""
    n = int(n_frames)
    if fade_frames is not None:
        return max(2, min(n, int(fade_frames)))
    return max(IDLE_BRIDGE_MIN_FRAMES,
               min(n, int(round(n * IDLE_BRIDGE_RATIO))))


def _fade_head(frames, idle_pose, k):
    """Blend the first K frames of `frames` from `idle_pose` into the gait."""
    k = min(int(k), len(frames))
    out = []
    for i, fr in enumerate(frames):
        if i >= k:
            out.append(fr)
            continue
        t = 1.0 if k <= 1 else _smoothstep(i / float(k - 1))
        out.append(_blend_body_frame(idle_pose, fr, t))
    return out


def _fade_tail(frames, idle_pose, k):
    """Blend the last K frames of `frames` from the gait into `idle_pose`."""
    k = min(int(k), len(frames))
    out = list(frames)
    n = len(frames)
    for j in range(k):
        i = n - 1 - j
        t = 1.0 if k <= 1 else _smoothstep(j / float(k - 1))
        out[i] = _blend_body_frame(idle_pose, frames[i], t)
    return out


# ---------------------------------------------------------------- helpers
def _load(path):
    h, f = read_bsa(path)
    return h, [list(fr) for fr in f]


def _b3z(fr):
    return fr[WALK_BONE][0][2]


def _set_b3z(fr, z):
    p = list(fr[WALK_BONE][0])
    p[2] = z
    fr[WALK_BONE] = (tuple(p), fr[WALK_BONE][1])


def _shift(frames, dz):
    for fr in frames:
        _set_b3z(fr, _b3z(fr) + dz)


def _rescale_net(frames, new_net):
    """Scale walk-bone z profile relative to f0 so fN-f0 == new_net."""
    f0 = _b3z(frames[0])
    old = _b3z(frames[-1]) - f0
    if abs(old) < 1e-3:
        raise SystemExit("[err] move net ~0, cannot normalize")
    k = new_net / old
    for fr in frames:
        _set_b3z(fr, f0 + (_b3z(fr) - f0) * k)


def _set_b2(frames, z):
    """Set the stride bone's **z** lane only (contract rule 10, 2026-10-16).

    It used to write ``(0, 0, z)``.  b2's x/y are the rig's own posture -- the
    vertical (hip height) lives in y and its carrier bone differs per rig -- so
    zeroing them drops the whole model: amelie's shipped ``slew`` carries
    ``b2 = (-0.1217, +0.1958, 0)`` and came out 0.1958 lower (contract bug 4).
    """
    for fr in frames:
        p = list(fr[STRIDE_BONE][0])
        p[2] = z
        fr[STRIDE_BONE] = (tuple(p), fr[STRIDE_BONE][1])


def _lerp_frame(a, b, t):
    """Interpolate one full frame (all bones): pos lerp + quat nlerp."""
    out = []
    for (pa, qa), (pb, qb) in zip(a, b):
        p = tuple(pa[k] + (pb[k] - pa[k]) * t for k in range(3))
        q1 = np.asarray(qa, dtype=float)
        q2 = np.asarray(qb, dtype=float)
        if q1 @ q2 < 0:
            q2 = -q2
        q = (1 - t) * q1 + t * q2
        n = np.linalg.norm(q)
        q = q if n < 1e-9 else q / n
        out.append((p, tuple(q)))
    return out


def _sample(frames, idx):
    """Sample `frames` at fractional index idx (clamped)."""
    nf = len(frames)
    i0 = int(math.floor(max(0.0, min(idx, nf - 1))))
    i1 = min(nf - 1, i0 + 1)
    return _lerp_frame(frames[i0], frames[i1], idx - i0)


def _wrap_sample(frames, start_idx, frac):
    """Sample the cycle starting at start_idx wrapping around, 0<=frac<=1."""
    nf = len(frames)
    idx = (start_idx + frac * (nf - 1)) % nf
    i0 = int(math.floor(idx))
    t = idx - i0
    return _lerp_frame(frames[i0 % nf], frames[(i0 + 1) % nf], t)


def _turn_yaw(sign, fi, nf):
    yaw = math.radians(sign * TURN_DEG * fi / max(1, nf - 1))
    return (0.0, math.sin(yaw / 2), 0.0, math.cos(yaw / 2))


# ------------------------------------------------------------- synthesis
def _ramp_weights(n_frames, v0, v1):
    """Per-segment velocity weights (mean 1) for a power-law ramp.

    v(t) = A + B*t^p with p solved from "mean == 1" (i.e. the endpoint values
    must average to one step), so the two knobs are just the first and last
    segment speeds.  contract: stock start fits p=2/3 (0.31 -> 1.46),
    stop p=4/3 (1.61 -> 0.18), move p=1 (linear).
    """
    n = int(n_frames) - 1
    if n <= 0:
        return np.zeros(0)
    b = float(v1) - float(v0)
    if abs(b) < 1e-9:
        return np.ones(n)
    p = (b / (1.0 - v0) - 1.0) if abs(1.0 - v0) > 1e-9 else 1.0
    p = min(6.0, max(0.05, p))
    t = (np.arange(n) + 0.5) / n
    v = v0 + b * t ** p
    m = float(v.mean())
    return v / m if m > 1e-12 else np.ones(n)


def _ramp_phase(n_frames, v0, v1):
    """0->1 position curve obtained by integrating the ramp velocity.

    This drives BOTH the gait phase and the root z, so pose and travel stay
    coherent (contract: "按相位包裹采样 move 姿态 + 缓动 z 趋势").
    """
    n = int(n_frames)
    if n <= 1:
        return np.zeros(max(n, 0))
    e = np.concatenate([[0.0], np.cumsum(_ramp_weights(n, v0, v1))])
    return e / e[-1] if e[-1] > 1e-12 else np.linspace(0.0, 1.0, n)


def loco_frames(key, move_frames, override=None):
    """Frame count for a synthesized start/stop clip.

    Derived so the seam segments share move's per-frame rate: the clip's last
    (start) / first (stop) segment must equal move's constant segment.  contract.  `override` is the --frames value when the caller asked for one
    (0 is honoured, not treated as "unset").

    Two floors apply, both documented in the constants above: never fewer than
    3 frames (the seam identity needs a segment), and never more than
    LOCO_FC_MIN_RATIO x the move length (gait anti-aliasing).  The second floor
    only ever binds on clips far longer than stock's (median start 16 / move 19).
    """
    if override is not None:
        return max(3, int(override))
    if key not in LOCO_FC_RATIO:
        raise KeyError("no derived frame count for %r (have %s)"
                       % (key, sorted(LOCO_FC_RATIO)))
    nm = max(2, len(move_frames) - 1)
    n = int(round(LOCO_FC_RATIO[key] * nm)) + 1
    return max(3, n, int(math.ceil(LOCO_FC_MIN_RATIO * nm)))


# ---- 2026-12-16 (contract / 6.4.10): gait-implied speed & pivot ----
STARTSTOP_BRIDGE_FRAMES = 3


def _rows_q2m(q):
    """BSA quat -> D3D row-vector rotation (same as bsa_anim_boxes._q2m)."""
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return np.eye(3)
    x, y, z, w = x / n, y / n, z / n, w / n
    m = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ], dtype=float)
    return m.T


def _q_from_rows(R):
    """Inverse of _rows_q2m: BSA quat for a row-vector rotation matrix."""
    m = np.asarray(R, dtype=float).T
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    n = math.sqrt(x * x + y * y + z * z + w * w)
    return (x / n, y / n, z / n, w / n)


def _ry_mat(a):
    return _rows_q2m((0.0, math.sin(a / 2.0), 0.0, math.cos(a / 2.0)))


def _align_rows(a, b):
    a = np.asarray(a, float)
    b = np.asarray(b, float)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < 1e-9 or nb < 1e-9:
        return np.eye(3)
    a, b = a / na, b / nb
    c = float(np.dot(a, b))
    if c > 1 - 1e-10:
        return np.eye(3)
    if c < -1 + 1e-8:
        axis = np.cross(a, np.array([1.0, 0.0, 0.0]))
        if float(np.linalg.norm(axis)) < 1e-6:
            axis = np.cross(a, np.array([0.0, 1.0, 0.0]))
        axis = axis / np.linalg.norm(axis)
        return (2 * np.outer(axis, axis) - np.eye(3)).T
    v = np.cross(a, b)
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return (np.eye(3) + vx + vx @ vx * (1.0 / (1.0 + c))).T


def _fk_world_mats(frames, parents):
    nb = len(parents)
    out = []
    for fr in frames:
        ns = min(len(fr), nb)
        W = [None] * nb
        for b in range(nb):
            L = np.eye(4)
            if b < ns:
                L[:3, :3] = _rows_q2m(fr[b][1])
                L[3, :3] = fr[b][0]
            pa = int(parents[b])
            W[b] = L if pa < 0 or pa >= nb else L @ W[pa]
        out.append(W)
    return out


def _skin_subset(st, frames, parents, band):
    """Engine-equivalent LBS of the given vertex indices for all frames."""
    W = _fk_world_mats(frames, parents)
    v = np.asarray(st["verts"], dtype=float)[band]
    vh = np.concatenate([v, np.ones((len(v), 1))], axis=1)
    gb = np.asarray(st["gb"])[band]
    gw = np.asarray(st["gw"])[band]
    binds = np.asarray(st["binds"], dtype=float)
    out = np.zeros((len(frames), len(band), 3), dtype=float)
    for fi, w in enumerate(W):
        P = np.einsum("nij,njk->nik", binds, np.stack(w))
        pts = np.zeros((len(band), 3), dtype=float)
        for k in range(4):
            ok = gb[:, k] >= 0
            if not ok.any():
                continue
            q = np.einsum("nj,njk->nk", vh[ok], P[gb[ok, k]])[:, :3]
            pts[ok] += gw[ok, k][:, None] * q
        out[fi] = pts
    return W, out


def _pick_ground_band(P0, band_frac=0.10, sub=240):
    """Lowest band of the frame-0 skinned pose, skipping thin slivers."""
    ys = P0[:, 1]
    lo, hi = float(ys.min()), float(ys.max())
    hgt = max(hi - lo, 1e-6)
    order = np.argsort(ys)
    sy = ys[order]
    need = 0.03 * hgt
    ground = float(sy[0])
    for k in range(1, len(order) + 1):
        ch = order[:k]
        ext = math.hypot(float(P0[ch, 0].max() - P0[ch, 0].min()),
                         float(P0[ch, 2].max() - P0[ch, 2].min()))
        if ext >= need:
            ground = float(sy[k - 1])
            break
    band = np.where((ys >= ground - 1e-6) & (ys <= ground + band_frac * hgt))[0]
    if len(band) > sub:
        band = band[np.linspace(0, len(band) - 1, sub).astype(int)]
    return band, ground, hgt


def _gait_speed_profile(model, move_frames, tol=0.03):
    """Per-interval backward foot speed implied by a move clip's own gait.

    Measured from the skinned ground-contact vertices in the root-lane frame
    (engine-equivalent skinning convention, doc evidence anchor):
    the stance cluster sweeps backward (+z); clothes/tails/props moving the
    other way are excluded by taking the upper percentile cluster.
    Returns a list of floats (len = len(move_frames) - 1) or None.
    """
    if not model or not os.path.isfile(model) or len(move_frames) < 4:
        return None
    try:
        import bsa_anim_boxes as _AB
        st = _AB.load_bma(model)
    except Exception:
        return None
    try:
        parents = [int(p) for p in st["parents"]]
        nv = len(st["verts"])
        W0, P0 = _skin_subset(st, move_frames[:1], parents, np.arange(nv))
        band, ground, hgt = _pick_ground_band(P0[0])
        if len(band) < 4:
            return None
        W, P = _skin_subset(st, move_frames, parents, band)
    except Exception:
        return None
    nf = len(move_frames)
    nb = len(parents)
    lb = WALK_BONE if 0 <= WALK_BONE < nb else 3
    lane = np.array([w[lb][3, :3] for w in W])
    py = P[:, :, 1]
    contact = py <= (py.min(axis=0)[None, :] + tol)
    vg = []
    for i in range(nf - 1):
        common = contact[i] & contact[i + 1]
        if int(common.sum()) < 3:
            vg.append(float("nan"))
            continue
        dr = (P[i + 1, common] - P[i, common])[:, [0, 2]] - \
            (lane[i + 1] - lane[i])[[0, 2]]
        dz = dr[:, 1]
        pos = dz[dz > 0]
        if len(pos) >= max(1, len(dz) // 4):
            sel = dz >= np.percentile(dz, 60)
            vg.append(float(np.median(dz[sel])))
        else:
            vg.append(float(np.median(dz)))
    arr = np.array(vg, dtype=float)
    ok = ~np.isnan(arr)
    if not ok.any():
        return None
    if not ok.all():
        idx = np.arange(len(arr))
        arr = np.interp(idx, idx[ok], arr[ok])
    if not np.all(np.isfinite(arr)) or float(np.sum(arr)) <= 1e-6:
        return None
    return [float(x) for x in arr]


def _gait_integral(vg, a, b):
    """Integrate a per-interval speed profile over [a, b] (wrap mod len)."""
    n = len(vg)
    if n <= 0 or b <= a:
        return 0.0
    tot = 0.0
    x = float(a)
    guard = 0
    while x < b - 1e-12 and guard < 4 * n + 16:
        i0 = int(math.floor(x))
        frac = min(b - x, 1.0 - (x - i0))
        tot += float(vg[i0 % n]) * frac
        x += frac
        guard += 1
    return tot


def _sample_cycle(loop, phase):
    """Sample a looping frame list at fractional phase (wraps modulo N)."""
    n = len(loop)
    x = phase % n
    i0 = int(math.floor(x))
    t = x - i0
    if t <= 1e-12:
        return list(loop[i0 % n])
    return _lerp_frame(loop[i0 % n], loop[(i0 + 1) % n], t)


def _gait_start_frames(move_frames, n_frames, net, vg):
    src = move_frames
    N = len(src) - 1
    if N < 2 or len(vg) != N:
        return None
    cyc = [list(fr) for fr in src[:N]]
    p0, p1 = 0.5 * N, float(N)
    total = _gait_integral(vg, p0, p1)
    if total <= 1e-12:
        return None
    ep = src[0]
    z_end = _b3z(src[0])
    z0 = z_end + net
    out = []
    for i in range(int(n_frames)):
        e = i / float(n_frames - 1) if n_frames > 1 else 0.0
        phase = p0 + (p1 - p0) * e
        fr = _sample_cycle(cyc, phase)
        cdf = _gait_integral(vg, p0, phase) / total
        fr[TURN_BONE] = (tuple(ep[TURN_BONE][0]), fr[TURN_BONE][1])
        fr[STRIDE_BONE] = (tuple(ep[STRIDE_BONE][0]), fr[STRIDE_BONE][1])
        p = list(fr[WALK_BONE][0])
        p[2] = z_end if i == int(n_frames) - 1 else (
            z0 + (z_end - z0) * float(cdf))
        fr[WALK_BONE] = (tuple(p), fr[WALK_BONE][1])
        out.append(fr)
    return out


def _gait_stop_frames(move_frames, n_frames, z_end, vg):
    src = move_frames
    N = len(src) - 1
    if N < 2 or len(vg) != N:
        return None
    # loop starts at the exact move.fN frame and continues src[1..N-1]
    cyc = [list(src[N])] + [list(src[k]) for k in range(1, N)]
    p0, p1 = 0.0, 0.5 * N
    total = _gait_integral(vg, p0, p1)
    if total <= 1e-12:
        return None
    ep = src[-1]
    z_start = _b3z(src[-1])
    out = []
    for i in range(int(n_frames)):
        e = i / float(n_frames - 1) if n_frames > 1 else 0.0
        phase = p0 + (p1 - p0) * e
        fr = _sample_cycle(cyc, phase)
        cdf = _gait_integral(vg, p0, phase) / total
        fr[TURN_BONE] = (tuple(ep[TURN_BONE][0]), fr[TURN_BONE][1])
        fr[STRIDE_BONE] = (tuple(ep[STRIDE_BONE][0]), fr[STRIDE_BONE][1])
        p = list(fr[WALK_BONE][0])
        p[2] = z_start if i == 0 else (
            z_end if i == int(n_frames) - 1 else
            z_start + (z_end - z_start) * float(cdf))
        fr[WALK_BONE] = (tuple(p), fr[WALK_BONE][1])
        out.append(fr)
    return out


def synth_start(move_frames, n_frames, net, idle_frames=None,
                fade_frames=None, gait_profile=None):
    """Acceleration into the walk: one full gait cycle, ramped z.

    Endpoint contract: fN pose/z == move.f0 (chaining shift becomes 0).

    The z/phase curve is the integral of the LOCO_V["start"] velocity ramp
    (0.31 -> 1.46 of the mean step), NOT smoothstep.  smoothstep gives a
    bell-shaped velocity -- fast, then slow again -- while stock accelerates
    monotonically (contract, 43/55 humanoid starts are monotonic ramps).

    [2026-10-04 phase-snap fix] K is the WHOLE cycle (nf-1), so the last
    frame lands on the loop-closure pose (== move.f0) and the start->move
    handoff is phase-continuous.  The old K=(nf-1)/2 ended mid-gait (the
    opposite foot), which produced a visible pose snap at start->move --
    the user's "跳了几帧" on the 161-frame obelisk; the docstring's
    "fN == move.f0" was simply false under the old K.  Callers should pass
    n_frames >= K for long sources (a 24-frame synth on a 161-frame clip was
    also a 3.3x downsampling alias, the second half of that symptom).

    `idle_frames` (opt-in, contract, 2026-12-06): the walk body is faded
    in from the idle stance over the first K frames, so frame 0 reads as
    idle.fN and the engine's hard idle->start cut has no body teleport.  The
    root chain (bones 0-3) is never touched and the frame count is unchanged.
    """
    src = move_frames
    if gait_profile is not None:
        # contract (2026-12-16): the gait-driven half-cycle start.
        # Phase runs [-1/2, 0] (one step) and ends exactly on move.f0; the
        # root z follows the gait's own stance-foot speed profile scaled to
        # `net` (S/2), so the planted foot stays locked.  The idle bridge
        # defaults to STARTSTOP_BRIDGE_FRAMES (3) because a longer body-only
        # fade fights the foot lock (measured planted_frac 0.90 -> 0.65).
        out = _gait_start_frames(src, n_frames, net, gait_profile)
        if out is not None:
            if idle_frames:
                pose = idle_frames[-1]
                if len(pose) == len(out[0]):
                    k = _bridge_count(
                        len(out),
                        STARTSTOP_BRIDGE_FRAMES if fade_frames is None
                        else fade_frames)
                    out = _fade_head(out, pose, k)
            return out
    # legacy (no model / no gait profile): one full gait cycle, ramped z
    K = max(2.0, float(len(src) - 1))
    z0 = _b3z(src[0]) + net
    v0, v1 = LOCO_V["start"]
    out = []
    for e in _ramp_phase(n_frames, v0, v1):
        fr = list(_sample(src, float(e) * K))
        _set_b3z(fr, z0 + (_b3z(src[0]) - z0) * float(e))
        out.append(fr)
    if idle_frames:
        pose = idle_frames[-1]          # idle.fN: the frame a move interrupts
        if len(pose) == len(out[0]):
            out = _fade_head(out, pose, _bridge_count(len(out), fade_frames))
    return out


def synth_stop(move_frames, n_frames, z_end, idle_frames=None,
               fade_frames=None, gait_profile=None):
    """Deceleration to rest: continue gait from move.fN wrapping forward.

    Endpoint contract: f0 == move.fN, fN z == z_end (= s0 - 2*STRIDE).
    Velocity ramp LOCO_V["stop"] (1.61 -> 0.18), contract.

    `idle_frames` (opt-in, contract, 2026-12-06): the last K frames fade
    the gait back into the idle stance (frame N-1 == idle.f0), so the
    engine's hard stop->idle cut has no body teleport.
    """
    src = move_frames
    if gait_profile is not None:
        # contract: gait-driven half-cycle stop (phase [0, +1/2]).
        out = _gait_stop_frames(src, n_frames, z_end, gait_profile)
        if out is not None:
            if idle_frames:
                pose = idle_frames[0]
                if len(pose) == len(out[0]):
                    k = _bridge_count(
                        len(out),
                        STARTSTOP_BRIDGE_FRAMES if fade_frames is None
                        else fade_frames)
                    out = _fade_tail(out, pose, k)
            return out
    nf = len(src)
    zn = _b3z(src[-1])
    v0, v1 = LOCO_V["stop"]
    out = []
    for e in _ramp_phase(n_frames, v0, v1):
        e = float(e)
        fr = list(_wrap_sample(src, nf - 1, e))
        _set_b3z(fr, zn + (z_end - zn) * e)
        out.append(fr)
    if idle_frames:
        pose = idle_frames[0]           # idle.f0: idle restarts from here
        if len(pose) == len(out[0]):
            out = _fade_tail(out, pose, _bridge_count(len(out), fade_frames))
    return out


def synth_turn(move_frames, sign):
    """Move-path turn: full copy of move + bone1 yaw ramp + bone2 stride."""
    out = []
    nf = len(move_frames)
    for fi, fr in enumerate(move_frames):
        fr = [list(b) for b in fr]
        fr[TURN_BONE] = (fr[TURN_BONE][0], _turn_yaw(sign, fi, nf))
        # the yaw contract belongs to TURN_BONE only; a legacy ramp on the
        # stride bone would compose into 2x yaw
        fr[STRIDE_BONE] = (fr[STRIDE_BONE][0], (0.0, 0.0, 0.0, 1.0))
        out.append(fr)
    return out


def _resample_frames(frames, count):
    """Resample a whole clip (every bone) onto `count` frames."""
    n = len(frames)
    if n == count or count <= 1:
        return [[list(b) for b in fr] for fr in frames]
    return [[list(b) for b in _sample(frames, i * (n - 1) / (count - 1))]
            for i in range(count)]


# ------------------------------------------------- action-clip root transfer
def _qrot(q, v):
    """Rotate vector v by quaternion q=(x,y,z,w)."""
    x, y, z, w = q
    tx = 2 * (y * v[2] - z * v[1])
    ty = 2 * (z * v[0] - x * v[2])
    tz = 2 * (x * v[1] - y * v[0])
    cx = y * tz - z * ty
    cy = z * tx - x * tz
    cz = x * ty - y * tx
    return (v[0] + w * tx + cx, v[1] + w * ty + cy, v[2] + w * tz + cz)


# ------------------------------------------- atom @-block event frames
# (contract/4.9, 2026-10-07)
STRIKE_BLOCKS = ("attack", "special", "rush", "cast")
REACTION_FRAME = 2.0    # @damage/@death corpus constant (256/303, 280/307)
# The only blocks this tool will CREATE when the atom declares the role but has
# no @-block for it (contract, 2026-10-15).  The other
# 30-odd ?x-bearing block names in the corpus have no rule and are not guessed.
GEN_EVENT_BLOCKS = STRIKE_BLOCKS + ("damage", "death")
_STRIKE_BONE_NAMES = ("bip01 r weapon", "bip01 r hand", "weapon_r", "r weapon",
                      "jaw", "mouth", "bite", "head", "claw", "pincer",
                      "sting", "tentacle", "arm_r", "hand", "horn", "snout",
                      "beak")


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def strike_frame(parent, names, frames):
    """Computed contact frame: argmax over the clip of the strike bone's world
    forward (-z) position (FK).  Stock-validated on @attack (footman marker
    11.0 == computed f11; archmage 16 vs f18) and STRONGLY on @rush (49 units:
    94% within +-3, median 0).  Bone pick: name candidates first (humanoid
    weapon hand, monster jaw/claw/sting/tentacle/...), else the front-half
    bone with the largest forward range (covers rigs with no recognizable
    names).  Returns (frame:int, bone_name) or None."""
    nb = len(parent)
    if nb <= 4:
        return None
    zs = np.zeros((len(frames), nb))
    for f in range(len(frames)):
        wp = [None] * nb
        wq = [None] * nb
        for i in range(nb):
            lp, lq = frames[f][i]
            p = parent[i]
            if p < 0:
                wp[i] = np.array(lp)
                wq[i] = np.array(lq)
            else:
                wq[i] = np.array(_qmul(wq[p], lq))
                wp[i] = wp[p] + np.array(_qrot(wq[p], np.array(lp)))
        zs[f] = [-wp[i][2] for i in range(nb)]
    bone = None
    for cand in _STRIKE_BONE_NAMES:
        for i, n in enumerate(names):
            if n == cand:
                bone = i
                break
        if bone is not None:
            break
    if bone is None:
        f0z = zs[0]
        rng = zs.max(axis=0) - zs.min(axis=0)
        thr = np.median(f0z[4:])
        cands = [i for i in range(4, nb) if f0z[i] >= thr]
        if not cands:
            return None
        bone = max(cands, key=lambda i: rng[i])
    return int(np.argmax(zs[:, bone])), names[bone]


def _read_atom_text(atom_path):
    """(text, (encoding, bom, eol)) from the RAW bytes, BOM first.

    Same order as the atom CLI: BOM -> UTF-8 (strict) -> cp1251.  The old
    writer read UTF-8 with ``errors="replace"`` and wrote UTF-8, so a cp1251
    atom came back with U+FFFD in every non-ASCII byte (measured 104 on
    loki.atom).  ``eol`` is the per-line suffix to give INSERTED lines so a
    CRLF file does not grow bare-LF lines.
    """
    with open(atom_path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"\xff\xfe":
        text, enc, bom = raw[2:].decode("utf-16-le"), "utf-16-le", b"\xff\xfe"
    elif raw[:2] == b"\xfe\xff":
        text, enc, bom = raw[2:].decode("utf-16-be"), "utf-16-be", b"\xfe\xff"
    elif raw[:3] == b"\xef\xbb\xbf":
        text, enc, bom = raw[3:].decode("utf-8"), "utf-8", b"\xef\xbb\xbf"
    else:
        try:
            text, enc, bom = raw.decode("utf-8"), "utf-8", b""
        except UnicodeDecodeError:
            bits = []
            for b in raw:
                try:
                    bits.append(bytes([b]).decode("cp1251"))
                except UnicodeDecodeError:
                    bits.append(chr(b))       # .NET maps undefined bytes to C1
            text, enc, bom = "".join(bits), "cp1251", b""
    crlf = text.count("\r\n")
    eol = "\r" if crlf and crlf >= (text.count("\n") - crlf) else ""
    return text, (enc, bom, eol)


def _write_atom_text(atom_path, text, enc_info):
    """Write ``text`` back in the atom's own encoding, BOM and endings included."""
    enc, bom, _eol = enc_info
    with open(atom_path, "wb") as f:
        f.write(bom + text.encode(enc, "replace"))


def _atom_strip_comment(line):
    in_str = False
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            i += 1
            continue
        if c == "/" and i + 1 < n and line[i + 1] == "/":
            return line[:i]
        if c == "#":
            return line[:i]
        i += 1
    return line


def _atom_brace_delta(line):
    code = _atom_strip_comment(line)
    in_str = False
    depth = 0
    i = 0
    n = len(code)
    while i < n:
        c = code[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return depth


def _atom_code(line):
    return _atom_strip_comment(line).strip()


def _atom_roles_and_blocks(atom_path, bsa_root=None):
    """Parse an atom into model, roles, event blocks, lines and encoding info."""
    import re as _re
    d = os.path.dirname(os.path.abspath(atom_path))
    text, enc_info = _read_atom_text(atom_path)
    lines = text.split("\n")
    model, roles, blocks = None, {}, {}
    cur = None
    for i, ln in enumerate(lines):
        s = _atom_code(ln)
        m = _re.match(r"^@(\w+)\s*\{\s*$", s)
        if m:
            cur = m.group(1)
            continue
        if s == "}":
            cur = None
            continue
        if cur:
            fm = _re.match(r"^([\d.]+)(?:\?(\w+))?(?:=(.*))?$", s)
            if fm:
                val = fm.group(3)
                if val is not None:
                    val = val.strip()
                blocks.setdefault(cur, []).append(
                    (i, float(fm.group(1)), fm.group(2), val))
            continue
        if "=" in s:
            k, v = (x.strip() for x in s.split("=", 1))
            if k == "model" and v.lower().endswith(".bma"):
                model = os.path.join(d, v)
            elif ".bsa" in v:
                roles[k] = _clip_path(d, v.split("/")[0], bsa_root)
    return model, roles, blocks, lines, enc_info



def _has_event_x(entries):
    """True when a parsed @-block carries an `?x` line (the re-fit target)."""
    return any(e[2] == "x" for e in (entries or []))


def _top_block_spans(lines, name):
    pat = re.compile(r"^%s\s*\{\s*$" % re.escape(name))
    spans = []
    depth = 0
    start = None
    for i, raw in enumerate(lines):
        code = _atom_code(raw)
        if depth == 0 and pat.match(code):
            start = i
        depth += _atom_brace_delta(raw)
        if start is not None and depth <= 0:
            spans.append((start, i))
            start = None
    return spans


def _animations_span(lines):
    sp = _top_block_spans(lines, "animations")
    if not sp:
        return (None, None)
    start, end = sp[0]
    return (start + 1, end)



def _child_indent(lines, body_start, body_end):
    """The section's own child indentation ('' when its children are flush).

    New blocks copy the file's existing style rather than imposing one; the
    atom CLI does the same (contract).
    """
    for ln in lines[body_start:body_end]:
        if ln.strip():
            return ln[:len(ln) - len(ln.lstrip())]
    return "  "


def _find_block(lines, name):
    """(open_index, close_index) of the FIRST block for `@name`, or None."""
    pat = re.compile(r"^@%s\s*\{\s*$" % re.escape(name))
    open_i = None
    for i, ln in enumerate(lines):
        if pat.match(_atom_code(ln)):
            open_i = i
            break
    if open_i is None:
        return None
    depth = 0
    for j in range(open_i, len(lines)):
        depth += _atom_brace_delta(lines[j])
        if depth <= 0:
            return (open_i, j)
    return (open_i, len(lines) - 1)



def _body_indent(lines, open_i, close_i, child_indent):
    """Indentation for a line inserted as the first body line of a block.

    Follows whatever that block already uses; a block that is empty gets one
    step deeper than the section's own children.
    """
    for ln in lines[open_i + 1:close_i]:
        if ln.strip():
            return ln[:len(ln) - len(ln.lstrip())]
    return child_indent + "  "


def _plan_event_generation(roles, blocks, lines, skel, nf_of,
                           target_overrides=None):
    """Missing @-block events for roles the atom declares (contract).

    Returns ``(created, skipped, ins)``: ``created`` is ``[(block, frame)]``
    for the blocks that get a new `?x` line; ``skipped`` is
    ``[(block, reason)]`` for every role a guard refused -- both are reported
    to the caller, so nothing is silent.  ``ins`` is ``[(line_index, [text])]``
    to splice in, back to front.  Reads only: the caller owns the write.
    """
    created, skipped = [], []
    cands = [b for b in GEN_EVENT_BLOCKS
             if b in roles and not _has_event_x(blocks.get(b))]
    if not cands:
        return created, skipped, []
    if not any(ln.strip() == "arena_params {" for ln in lines):
        # G1 -- not an arena combatant.  148 of the 153 stock atoms that have
        # `animations` but no `arena_params` carry no ?x at all (art, fixtures,
        # adventure-map units); phrasing them in would invent behaviour.
        return created, [(b, "no arena_params -- not an arena combatant")
                         for b in cands], []
    body_start, body_end = _animations_span(lines)
    if body_end is None:
        return created, [(b, "no animations section to append to")
                         for b in cands], []
    by_clip = {}
    for r, p in roles.items():
        if p:
            by_clip.setdefault(os.path.normcase(os.path.abspath(p)),
                               []).append(r)
    indent = _child_indent(lines, body_start, body_end)
    ins, new_blocks = [], []
    for blk in GEN_EVENT_BLOCKS:
        if blk not in cands:
            continue
        clip = roles[blk]
        nf = nf_of(clip)
        if nf is None:
            skipped.append((blk, "clip missing on disk"))
            continue
        rivals = sorted(r for r in
                        by_clip.get(os.path.normcase(os.path.abspath(clip)), ())
                        if r != blk and _has_event_x(blocks.get(r)))
        if rivals:
            # G2 -- the author declared this clip's event under another role
            # wired to the same file (24 of the 62 non-army missing cases in
            # stock).  Declaring it twice would fire the event twice.
            skipped.append((blk, "clip shared with @" + "/@".join(rivals)
                            + ", which already declares ?x"))
            continue
        if blk in ("damage", "death"):
            target = REACTION_FRAME
        else:
            # G3 -- no invented strike frame.  Same bone-count gate the re-fit
            # path uses: a mismatch means the clip is not of this model.
            target = None
            if target_overrides and blk in target_overrides:
                target = float(target_overrides[blk])
            if (target is None and skel is not None
                    and len(skel[0]) == nf_bsa_bc(clip)):
                try:
                    _h, frames = read_bsa(clip)
                    r = strike_frame(skel[0], skel[1], frames)
                    if r is not None:
                        target = float(r[0])
                except Exception:
                    target = None
            if target is None:
                skipped.append((blk, "strike frame not computable"))
                continue
        if not (0.0 <= target < nf):
            skipped.append((blk, "%.1f out of range (nf=%d)" % (target, nf)))
            continue
        target = min(max(target, 0.0), nf - 1.0)
        created.append((blk, target))
        span = _find_block(lines, blk)
        if span is None:
            # No block at all -- append a whole one (the demon.atom case).
            new_blocks += ["%s@%s {" % (indent, blk),
                           "%s%s%.1f?x=" % (indent, indent, target),
                           "%s}" % indent]
        else:
            # The block IS there, it just never got a ?x line.  The corpus puts
            # that line FIRST inside its block (1587 first vs 34 later, and
            # never later for attack/rush/cast/special/damage), while a second
            # block of the same name, though legal, exists in only 7 stock
            # atoms -- so the line goes in and the block is not duplicated.
            ins.append((span[0] + 1,
                        ["%s%.1f?x=" % (_body_indent(lines, span[0], span[1],
                                                     indent), target)]))
    if new_blocks:
        ins.append((body_end, new_blocks))
    return created, skipped, ins


def _find_atom_cli(explicit=None):
    """Locate the sanctioned .atom writer (tools/atom_editor/atom_cli.py)."""
    cands = []
    if explicit:
        cands.append(str(explicit))
    env = os.environ.get("ATOM_CLI", "").strip()
    if env:
        cands.append(env)
    cur = os.path.dirname(os.path.abspath(__file__))
    for _ in range(8):
        cands.append(os.path.join(cur, "tools", "atom_editor",
                                  "atom_cli.py"))
        cands.append(os.path.join(cur, "gui", "atom-editor", "python",
                                  "atom_cli.py"))
        cands.append(os.path.join(cur, "atom-editor", "python",
                                  "atom_cli.py"))
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None



def normalize_atom_events(atom_path, fix=False, model_bma=None,
                          gen_events=False, fix_create=None, bsa_root=None,
                          backup=True, atom_cli_path=None,
                          role_frame_shifts=None, fix_blocks=None):
    """Compute and (fix=True) rewrite an atom's @-block event frames.

    The WRITE goes through ``atom_cli.py batch --apply`` only (the sanctioned
    .atom writer): frame changes become rm old-key + add new-key, missing
    ?x lines / blocks become add / add-block.  atom_cli reorders an edited
    event line to the end of its @-block (rm+add); that is accepted to keep
    the single-writer contract.  ``backup=False`` appends ``--no-backup`` so
    no <atom>.bak is produced; when True atom_cli's own copy is reported as
    ``atom_backup``.
    """
    if isinstance(fix_blocks, str):
        fix_blocks = (fix_blocks,)
    _fix_blocks = None if fix_blocks is None else set(fix_blocks)
    rep = {"rewritten": [], "created": [], "skipped": [], "gates": [],
           "wrote_edits": False, "wrote_created": False}
    if fix_create is None:
        fix_create = fix
    model, roles, blocks, lines, enc_info = _atom_roles_and_blocks(
        atom_path, bsa_root=bsa_root)
    if model_bma:
        model = model_bma
    skel = None
    if model and os.path.exists(model):
        try:
            from bms_reader import read_bms
            sk = read_bms(model)["skeleton"]
            skel = ([b[1] for b in sk], [b[0].lower() for b in sk])
        except Exception:
            skel = None

    def nf_of(path):
        if not path or not os.path.exists(path):
            return None
        try:
            h, _f = read_bsa(path)
            return h["frame_count"]
        except Exception:
            return None

    _rush_comp_cache = {}

    def _rush_composite_target():
        """Frame for @rush on a stop+rush composite (tail strike + prepend)."""
        if "v" in _rush_comp_cache:
            return _rush_comp_cache["v"]
        val = None
        rp = roles.get("rush")
        sp = roles.get("stop")
        ap = roles.get("attack")
        try:
            if rp and os.path.exists(rp):
                _rh, rf = read_bsa(rp)
                shifted_tail = None
                # Preferred: the composite tail is the unit attack clip body
                # (the attack-copy case).  Find its offset by matching body
                # poses, which is independent of the old on-disk @rush value.
                if (ap and os.path.exists(ap) and skel is not None
                        and len(skel[0]) == len(rf[0])):
                    _ah, af = read_bsa(ap)
                    if (len(rf) > len(af)
                            and rush_body_pose_diff(rf[len(rf) - len(af):], af)
                            <= RUSH_ATTACK_COPY_TOL):
                        shifted_tail = (len(rf) - len(af), rf[len(rf) - len(af):])
                if shifted_tail is None and sp and os.path.exists(sp):
                    _sh, sf = read_bsa(sp)
                    ts, pre = detect_rush_prepend(rf, sf)
                    if pre > 0 and ts < len(rf):
                        shifted_tail = (pre, rf[ts:])
                if (shifted_tail is not None and skel is not None
                        and len(skel[0]) == len(shifted_tail[1][0])):
                    r = strike_frame(skel[0], skel[1], shifted_tail[1])
                    if r is not None:
                        val = float(r[0]) + float(shifted_tail[0])
        except Exception:
            val = None
        _rush_comp_cache["v"] = val
        return val

    edits = {}
    for blk, entries in blocks.items():
        if _fix_blocks is not None and blk not in _fix_blocks:
            continue
        clip = roles.get(blk)
        nf = nf_of(clip)
        for (li, fr, label, _cmd) in entries:
            target = None
            if label == "x" and blk in ("damage", "death") and nf:
                target = REACTION_FRAME
            elif label == "x" and blk in STRIKE_BLOCKS and nf:
                target = None
                if (blk == "rush" and role_frame_shifts
                        and "rush" in role_frame_shifts):
                    target = float(fr) + float(role_frame_shifts["rush"])
                elif blk == "rush":
                    target = _rush_composite_target()
                if (target is None and skel is not None and clip
                        and len(skel[0]) == nf_bsa_bc(clip)):
                    try:
                        _h, frames = read_bsa(clip)
                        r = strike_frame(skel[0], skel[1], frames)
                        if r is not None:
                            target = float(r[0])
                    except Exception:
                        target = None
                if target is None and 0.0 <= fr < nf:
                    target = fr          # uncomputable: keep in-range value
            if target is None:
                if nf and not (0.0 <= fr < nf):
                    target = nf - 1.0    # out of range -> clamp
                else:
                    continue
            if nf:
                target = min(max(target, 0.0), nf - 1.0)
            rep["gates"].append((f"@{blk} line {li + 1}",
                                 0.0 <= target and (not nf or target < nf),
                                 f"{fr}->{target:.1f} nf={nf}"))
            if abs(target - fr) > 1e-6:
                edits[li] = (blk, fr, target)
    if gen_events:
        _rc = _rush_composite_target()
        _ov = {"rush": _rc} if _rc is not None else None
        created, skipped, ins = _plan_event_generation(
            roles, blocks, lines, skel, nf_of, target_overrides=_ov)
        rep["created"] = created
        rep["skipped"] = skipped
    else:
        ins = []

    do_edits = bool(fix and edits)
    do_ins = bool(fix_create and ins)
    if do_edits or do_ins:
        ev_re = re.compile(r"^(\s*)(\d+(?:\.\d+)?)([?=].*)$")
        spans = []

        def _block_spans():
            if spans:
                return spans
            anims = _top_block_spans(lines, "animations")
            for ai, (as_, ae) in enumerate(anims):
                i = as_ + 1
                while i < ae:
                    code = _atom_code(lines[i])
                    m = re.match(r"^@(\w+)\s*\{\s*$", code)
                    if not m:
                        i += 1
                        continue
                    depth, end = 0, ae
                    for j in range(i, ae + 1):
                        depth += _atom_brace_delta(lines[j])
                        if depth <= 0:
                            end = j
                            break
                    spans.append((m.group(1), i, end, ai))
                    i = end + 1
            return spans

        def _span_for_line(li):
            sp = _block_spans()
            anims = _top_block_spans(lines, "animations")
            for k, (nm, s, e, ai) in enumerate(sp):
                if s <= li <= e:
                    same = [q for q, (nn, _s, _e, a2) in enumerate(sp)
                            if nn == nm and a2 == ai]
                    bsuf = ("#%d" % (same.index(k) + 1)) if len(same) > 1 else ""
                    asuf = ("#%d" % (ai + 1)) if len(anims) > 1 else ""
                    return ("animations%s/@%s%s" % (asuf, nm, bsuf),
                            s, e, nm)
            return None, None, None, None

        ops = []
        build_err = None
        if do_edits:
            rm_ops, add_ops = [], []
            for li, (blk, old, new) in sorted(edits.items()):
                raw = _atom_strip_comment(lines[li].rstrip("\r\n"))
                m = ev_re.match(raw)
                path, s0, e0, nm = _span_for_line(li)
                if not m or not path:
                    build_err = ("cannot address @%s line %d through atom_cli"
                                 % (blk, li + 1))
                    break
                tail = m.group(3)
                if "=" in tail:
                    suffix, _eq, val = tail.partition("=")
                    val = val.strip()
                else:
                    suffix, val = tail, ""
                old_key = m.group(2) + suffix
                new_key = ("%.1f" % new) + suffix
                cnt = 0
                for j in range(s0 + 1, e0):
                    sj = _atom_code(lines[j])
                    if sj.split("=", 1)[0] == old_key:
                        cnt += 1
                if cnt > 1:
                    build_err = ("duplicate event key '%s' in @%s needs --expect; "
                                 "refusing (atom_cli requires proof for repeats)"
                                 % (old_key, nm))
                    break
                rm_ops.append("rm %s %s" % (path, old_key))
                add_ops.append("add %s %s=%s" % (path, new_key, val))
            if build_err is None:
                ops.extend(rm_ops)
                ops.extend(add_ops)
        if do_ins and build_err is None:
            for at, chunk in sorted(ins, key=lambda t: -t[0]):
                i = 0
                while i < len(chunk):
                    s = chunk[i].strip()
                    mb = re.match(r"^@(\w+)\s*\{$", s)
                    if mb:
                        nm = mb.group(1)
                        ops.append("add-block animations @%s" % nm)
                        i += 1
                        while i < len(chunk) and chunk[i].strip() != "}":
                            es = chunk[i].strip()
                            if es and "=" in es:
                                ops.append("add animations/@%s %s" % (nm, es))
                            i += 1
                        i += 1
                    else:
                        if s and "=" in s:
                            path, _s, _e, _nm = _span_for_line(at - 1)
                            if not path:
                                build_err = ("cannot locate @-block at "
                                             "insertion line %d" % at)
                                break
                            ops.append("add %s %s" % (path, s))
                        i += 1
                if build_err is not None:
                    break
        cli = _find_atom_cli(atom_cli_path)
        if build_err is None and not cli:
            build_err = ("atom_cli.py not found -- the .atom write must go "
                         "through atom_cli (set ATOM_CLI or pass atom_cli_path)")
        if build_err is None and ops:
            import subprocess
            import tempfile
            fd, script = tempfile.mkstemp(prefix="atom_events_",
                                          suffix=".batch")
            proc = None
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("\n".join(ops) + "\n")
                cmd = [sys.executable, "-B", cli, "batch", atom_path, script,
                       "--apply", "--json"]
                if not backup:
                    cmd.append("--no-backup")
                try:
                    proc = subprocess.run(
                        cmd, capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
                except OSError as exc:
                    rep["error"] = "atom_cli could not start: %s" % exc
                    rep["rewritten"] = []
                    rep["created"] = []
                    rep["wrote_edits"] = False
                    rep["wrote_created"] = False
                    return rep
            finally:
                try:
                    os.unlink(script)
                except OSError:
                    pass
            if proc.returncode != 0:
                last = ((proc.stderr or "") + (proc.stdout or "")).strip()[-400:]
                rep["error"] = ("atom_cli refused the event write: %s"
                                % (last or "exit %d" % proc.returncode))
                rep["rewritten"] = []
                rep["created"] = []
                rep["wrote_edits"] = False
                rep["wrote_created"] = False
                return rep
            if backup:
                bak = atom_path + ".bak"
                if os.path.isfile(bak):
                    rep["atom_backup"] = bak
            try:
                back, _enc2 = _read_atom_text(atom_path)
                if not back:
                    raise ValueError("empty read-back")
                _m2, _roles2, _blocks2, _lines2, _enc3 = \
                    _atom_roles_and_blocks(atom_path, bsa_root=bsa_root)
                if do_edits:
                    for _li, (blk, old, new) in sorted(edits.items()):
                        if not any(e[2] == "x" and abs(e[1] - new) < 1e-6
                                   for e in _blocks2.get(blk, [])):
                            raise ValueError(
                                "edit not present in @%s (%.1f)" % (blk, new))
                if do_ins:
                    for blk, target in created:
                        if not any(e[2] == "x" and abs(e[1] - target) < 1e-6
                                   for e in _blocks2.get(blk, [])):
                            raise ValueError(
                                "created event not present in @%s (%.1f)"
                                % (blk, target))
            except Exception as exc:
                rep["error"] = ("event-frame write did not verify: %s" % exc)
                rep["rewritten"] = []
                rep["created"] = []
                rep["wrote_edits"] = False
                rep["wrote_created"] = False
                return rep
            rep["wrote_edits"] = do_edits
            rep["wrote_created"] = do_ins
            for li, (blk, old, new) in sorted(edits.items()):
                rep["rewritten"].append((blk, old, new))
        elif build_err is not None:
            rep["error"] = build_err
            rep["rewritten"] = []
            rep["created"] = []
            return rep
    else:
        for li, (blk, old, new) in sorted(edits.items()):
            rep["rewritten"].append((blk, old, new))
    return rep

def nf_bsa_bc(path):
    with open(path, "rb") as f:
        import struct as _st
        return _st.unpack_from("<I", f.read(16), 12)[0]


def staticize(frames):
    """Pin a clip to the in-place-turn root contract (spec section).

    * bone2 (stride) **z** := 0 -- x/y are the rig's own posture, kept
      verbatim (contract rule 10; this used to write (0,0,0) and dropped the
      body by b2.y, see contract bug 4)
    * bone1 / bone3 positions  := their frame-0 value (no translation)
    * every rotation untouched -- this keeps the weight-shift performance

    The engine rotates the actor by +-60/+-120/180 deg itself for the
    clock/contra/clock2/contra2/slew family, so any **z** translation left in
    the clip is added on top of that turn and the unit lurches sideways.
    """
    p1 = tuple(frames[0][TURN_BONE][0])
    p3 = tuple(frames[0][WALK_BONE][0])
    out = []
    for fr in frames:
        fr = [list(b) for b in fr]
        fr[TURN_BONE] = (p1, fr[TURN_BONE][1])
        p2 = fr[STRIDE_BONE][0]
        fr[STRIDE_BONE] = ((p2[0], p2[1], 0.0), fr[STRIDE_BONE][1])
        fr[WALK_BONE] = (p3, fr[WALK_BONE][1])
        out.append(fr)
    return out


# ---- 2026-12-16 (contract): procedural stepping-pivot in-place turn ----
def _pivot_side_of(name):
    ln = name.lower()
    if (re.search(r"(^|[^a-z])l([^a-z]|$)|left", ln)
            or re.search(r"[-_]l[-_]", ln)):
        return "L"
    if (re.search(r"(^|[^a-z])r([^a-z]|$)|right", ln)
            or re.search(r"[-_]r[-_]", ln)):
        return "R"
    return None


def _pivot_detect_legs(model, base_frame):
    """Geometry-only leg chains below the common merge joint.

    Foot bones are the semantic Foot/Hoof/Paw/Claw/Ankle bones (L/R by name);
    the chain is walked up to the common ancestor (merge).  The lowest three
    chain bones become thigh/shin/end for a 2-bone analytic IK; bones below
    end keep their source-frame locals.
    """
    try:
        import bsa_anim_boxes as _AB
        from bms_reader import read_bms as _read_bms
    except Exception:
        return None
    try:
        sk = _read_bms(model).get("skeleton") or []
        names = [str(b[0]) for b in sk]
        parents = [int(b[1]) for b in sk]
        st = _AB.load_bma(model)
    except Exception:
        return None
    nb = len(parents)
    if nb < 4:
        return None
    try:
        W0, P0 = _skin_subset(st, [base_frame], parents, np.arange(len(st["verts"])))
    except Exception:
        return None
    W0, P0 = W0[0], P0[0]
    hgt = float(P0[:, 1].max() - P0[:, 1].min())
    cands = []
    for i, n in enumerate(names):
        ln = n.lower()
        if any(k in ln for k in ("foot", "hoof", "paw", "claw", "ankle")) and \
                "finger" not in ln and "toe" not in ln:
            cands.append((i, n))
    feet, seen = [], set()
    for i, n in cands:
        side = _pivot_side_of(n)
        if side is not None and side in seen:
            continue
        if side is not None:
            seen.add(side)
        feet.append(i)
        if len(feet) == 2:
            break
    if len(feet) != 2:
        return None
    root_set = {TURN_BONE, STRIDE_BONE, WALK_BONE}

    def anc(i):
        out = []
        x = int(i)
        while x >= 0 and x not in root_set and len(out) < 40:
            out.append(x)
            x = int(parents[x])
        return out

    a0, a1 = anc(feet[0]), anc(feet[1])
    merge = next((x for x in a0 if x in a1), None)
    if merge is None or merge in root_set:
        return None
    legs = []
    for foot in feet:
        chain = []
        x = int(foot)
        while x >= 0 and x != merge and x not in root_set:
            chain.append(x)
            x = int(parents[x])
        if len(chain) < 3:
            return None
        thigh = chain[-1]
        shin = chain[-2]
        end = chain[-3]
        par = int(parents[thigh])
        if par < 0 or par >= nb:
            return None
        Wp = W0[par]
        pinv = np.linalg.inv(Wp)
        Vt0 = W0[thigh] @ pinv
        Vs0 = W0[shin] @ pinv
        Ve0 = W0[end] @ pinv
        R_ft = W0[foot] @ np.linalg.inv(W0[end])
        l1 = float(np.linalg.norm(Vs0[3, :3] - Vt0[3, :3]))
        l2 = float(np.linalg.norm(Ve0[3, :3] - Vs0[3, :3]))
        if l1 < 1e-5 or l2 < 1e-5:
            return None
        legs.append({"foot": foot, "end": end, "shin": shin, "thigh": thigh,
                     "par": par, "Vt0": Vt0, "Vs0": Vs0, "Ve0": Ve0,
                     "R_ft": R_ft, "l1": l1, "l2": l2})
    return {"names": names, "parents": parents, "W0": W0, "legs": legs,
            "merge": merge, "height": hgt}


def _pivot_solve_leg(leg, Wpar, Tpos_world, TR_world):
    Vt0, Vs0, Ve0 = leg["Vt0"], leg["Vs0"], leg["Ve0"]
    l1, l2 = leg["l1"], leg["l2"]
    W_t = np.eye(4)
    W_t[:3, :3] = TR_world
    W_t[3, :3] = Tpos_world
    V_t = W_t @ np.linalg.inv(Wpar)
    H = Vt0[3, :3].copy()
    E0 = Vs0[3, :3].copy()
    A0 = Ve0[3, :3].copy()
    T = V_t[3, :3].copy()
    TR = V_t[:3, :3].copy()
    dvec = T - H
    dn = float(np.linalg.norm(dvec))
    if dn < 1e-7:
        return None
    d = min(max(dn, abs(l1 - l2)), l1 + l2)
    u = dvec / dn
    a0v = A0 - H
    a0n = max(1e-9, float(np.linalg.norm(a0v)))
    pole0 = (E0 - H) - np.dot(E0 - H, a0v / a0n) * (a0v / a0n)
    if float(np.linalg.norm(pole0)) < 1e-6:
        pole0 = np.cross(a0v / a0n, np.array([0.0, 0.0, 1.0]))
        if float(np.linalg.norm(pole0)) < 1e-6:
            pole0 = np.cross(a0v / a0n, np.array([1.0, 0.0, 0.0]))
    R_delta = np.linalg.inv(Ve0[:3, :3]) @ TR
    pole = pole0 @ R_delta
    pole = pole - np.dot(pole, u) * u
    if float(np.linalg.norm(pole)) < 1e-6:
        pole = np.cross(u, np.array([1.0, 0.0, 0.0]))
        if float(np.linalg.norm(pole)) < 1e-6:
            pole = np.cross(u, np.array([0.0, 0.0, 1.0]))
    pole = pole / np.linalg.norm(pole)
    a = (l1 * l1 - l2 * l2 + d * d) / (2 * d)
    hh = math.sqrt(max(0.0, l1 * l1 - a * a))
    E = H + a * u + hh * pole
    Tcl = H + d * u
    Rt = Vt0[:3, :3] @ _align_rows(E0 - H, E - H)
    Rs = Vs0[:3, :3] @ _align_rows(A0 - E0, Tcl - E)
    Wt = np.eye(4); Wt[:3, :3] = Rt; Wt[3, :3] = H
    Ws = np.eye(4); Ws[:3, :3] = Rs; Ws[3, :3] = E
    We = np.eye(4); We[:3, :3] = TR; We[3, :3] = Tcl
    L_t = Wt
    L_s = Ws @ np.linalg.inv(Wt)
    L_e = We @ np.linalg.inv(Ws)
    out = {}
    for b, L in ((leg["thigh"], L_t), (leg["shin"], L_s), (leg["end"], L_e)):
        out[b] = (tuple(float(x) for x in L[3, :3]),
                  _q_from_rows(L[:3, :3]))
    return out


def _pivot_synth(model, src_frames, n_frames, yaw_deg, lift=None):
    """Stepping-pivot in-place turn: 2 half-steps per 60 deg (contract)."""
    if not src_frames or not model or not os.path.isfile(model) or \
            not yaw_deg or abs(yaw_deg) < 1e-6 or int(n_frames) < 3:
        return None
    try:
        base = staticize([[list(b) for b in src_frames[0]]])[0]
    except Exception:
        return None
    info = _pivot_detect_legs(model, base)
    if not info:
        return None
    parents = info["parents"]
    legs = info["legs"]
    W0 = info["W0"]
    merge = info["merge"]
    if lift is None:
        lift = min(0.15, max(0.06, 0.045 * float(info["height"])))
    deg = float(yaw_deg)
    nb = len(parents)
    K = 2 * max(1, int(round(abs(deg) / TURN_DEG)))
    step_angle = math.radians(deg / (K / 2.0))
    margin = 1e-5
    out = []
    for i in range(int(n_frames)):
        e = i / float(n_frames - 1) if n_frames > 1 else 0.0
        yaw = math.radians(deg) * e
        fr = [list(b) for b in base]
        fr[TURN_BONE] = (tuple(base[TURN_BONE][0]),
                         (0.0, math.sin(yaw / 2.0), 0.0, math.cos(yaw / 2.0)))
        try:
            Wclip = _fk_world_mats([fr], parents)[0]
        except Exception:
            return None
        sfl = e * K
        j = min(K - 1, int(math.floor(sfl)))
        frac = max(0.0, min(1.0, sfl - j))
        sm = frac * frac * (3 - 2 * frac)
        swing = 1 - (j % 2)
        targets = []
        for li, lg in enumerate(legs):
            done = (j + 1) // 2 if li == 1 else j // 2
            park_rot = done * step_angle
            if li == swing:
                rot_w = park_rot + step_angle * sm
                lift_now = lift * math.sin(math.pi * frac)
            else:
                rot_w = park_rot
                lift_now = 0.0
            foot = lg["foot"]
            Wf0 = W0[foot]
            Rw = _ry_mat(rot_w)
            Tpos = Wf0[3, :3] @ Rw + np.array([0.0, lift_now, 0.0])
            TR = Wf0[:3, :3] @ Rw
            W_foot_t = np.eye(4)
            W_foot_t[:3, :3] = TR
            W_foot_t[3, :3] = Tpos
            W_end_t = np.linalg.inv(lg["R_ft"]) @ W_foot_t
            targets.append(W_end_t)
        # body shift so every leg reaches its target (weight shift / crouch)
        delta = np.zeros(3)
        for _ in range(60):
            changed = False
            for li, lg in enumerate(legs):
                Wpar = Wclip[lg["par"]]
                H = (lg["Vt0"] @ Wpar)[3, :3] + delta
                T = targets[li][3, :3]
                R = lg["l1"] + lg["l2"] - margin
                dv = T - H
                dvn = float(np.linalg.norm(dv))
                if dvn > R + 1e-7:
                    delta += dv * ((dvn - R) / dvn) * 0.8
                    changed = True
            if not changed:
                break
        if not np.all(np.isfinite(delta)):
            return None
        if float(np.linalg.norm(delta)) > 1e-4:
            Wm = Wclip[merge]
            Wp = Wclip[int(parents[merge])]
            Wm_new = Wm.copy()
            Wm_new[3, :3] = Wm[3, :3] + delta
            Lm = Wm_new @ np.linalg.inv(Wp)
            fr[merge] = (tuple(float(x) for x in Lm[3, :3]),
                         _q_from_rows(Lm[:3, :3]))
        for li, lg in enumerate(legs):
            Wpar = Wclip[lg["par"]].copy()
            Wpar[3, :3] = Wpar[3, :3] + delta
            W_end = targets[li]
            res = _pivot_solve_leg(lg, Wpar, W_end[3, :3].copy(),
                                   W_end[:3, :3].copy())
            if res is None:
                return None
            for b, (p, q) in res.items():
                if b >= nb:
                    return None
                fr[b] = (p, q)
        out.append(fr)
    return out


def _body_matches_idle(clip_frames, idle_frames, tol=2e-3):
    """True when a clip's body (bone >= BODY_BONE) is an idle replay."""
    if not clip_frames or not idle_frames:
        return False
    try:
        res = _resample_frames(idle_frames, len(clip_frames))
    except Exception:
        return False
    if len(res) != len(clip_frames):
        return False
    for a, b in zip(clip_frames, res):
        for bi in range(BODY_BONE, min(len(a), len(b))):
            for k in range(3):
                if abs(float(a[bi][0][k]) - float(b[bi][0][k])) > tol:
                    return False
            qa, qb = a[bi][1], b[bi][1]
            dot = (float(qa[0]) * float(qb[0]) + float(qa[1]) * float(qb[1])
                   + float(qa[2]) * float(qb[2]) + float(qa[3]) * float(qb[3]))
            s = -1.0 if dot < 0 else 1.0
            for k in range(4):
                if abs(float(qa[k]) - s * float(qb[k])) > tol:
                    return False
    return True


def synth_inplace(src_frames, n_frames=None, yaw_deg=0.0, model=None,
                  use_pivot=False):
    """In-place turn clip: static root + src's performance (idle by default)
    + the bone1 yaw ramp to yaw_deg (contract 2026-10-05 correction:
    stock in-place turns DO carry the smooth rotation in bone1 --
    priestess_slew 0->180, priest_clock 0->+60 linear; the engine's own
    facing change snaps at the boundary where bone1 returns to identity).

    2026-12-16 (contract): with `use_pivot=True` and a readable `model`,
    synthesize a stepping pivot from src's frame 0 stance (feet alternate
    planted/swing, 2 half-steps per 60 deg); falls back to the legacy
    staticize+yaw path when the model or the semantic foot chains are absent.
    """
    if use_pivot and model is not None and yaw_deg and src_frames:
        try:
            nf = int(n_frames) if n_frames else len(src_frames)
            pv = _pivot_synth(model, src_frames, nf, float(yaw_deg))
        except Exception:
            pv = None
        if pv:
            return pv
    out = staticize(_resample_frames(src_frames, n_frames)
                    if n_frames else src_frames)
    if yaw_deg:
        nf = len(out)
        for fi, fr in enumerate(out):
            yaw = math.radians(yaw_deg * fi / max(1, nf - 1))
            fr[TURN_BONE] = (fr[TURN_BONE][0], (0.0, math.sin(yaw / 2), 0.0,
                                                math.cos(yaw / 2)))
    return out


def _repeat_clip(frames, copies):
    """Concatenate `copies` copies of a pivot performance, dropping each
    later copy's first frame (the seam) -- the clock2/contra2 (2) and slew
    (3) recipe from contract.  The caller still resamples to the contract
    frame count and rewrites the yaw ramp via ``synth_inplace``.
    """
    if not frames or copies <= 0:
        return []
    out = [list(fr) for fr in frames]
    for _ in range(copies - 1):
        out.extend([list(fr) for fr in frames[1:]])
    return out


def _slerp_q(a, b, w):
    """Shortest-path slerp a->b at weight w, normalized."""
    d = sum(x * y for x, y in zip(a, b))
    if d < 0.0:
        b = tuple(-x for x in b)
        d = -d
    if d > 0.9995:
        out = tuple((1.0 - w) * x + w * y for x, y in zip(a, b))
    else:
        th = math.acos(max(-1.0, min(1.0, d)))
        s = math.sin(th)
        s0 = math.sin((1.0 - w) * th) / s
        s1 = math.sin(w * th) / s
        out = tuple(s0 * x + s1 * y for x, y in zip(a, b))
    n = math.sqrt(sum(x * x for x in out))
    return tuple(x / n for x in out) if n > 1e-9 else tuple(a)


# A real seam is closed; float32 noise is not written.  _body_seam returns
# ~0.05 deg for two identical poses, so 1.0 deg is comfortably above the floor
# (the old 5.0 deg gate silently left unit_amazon's 3.81 deg seam in place).
LOOP_CLOSE_MIN_DEG = 1.0


def _body_seam(frames):
    """Max body rotation jump last->first, EXCLUDING the root chain (0-3)."""
    if len(frames) < 2:
        return 0.0
    f0, fl = frames[0], frames[-1]
    m = 0.0
    for b in range(len(f0)):
        if b < BODY_BONE:            # bones 0-3 are the KB root chain
            continue
        d = abs(sum(x * y for x, y in zip(f0[b][1], fl[b][1])))
        m = max(m, math.degrees(2.0 * math.acos(max(-1.0, min(1.0, d)))))
    return m


IDLE_SEAM_WARN_DEG = 5.0
IDLE_SEAM_WARN_POS = 0.05


def _body_seam_metrics(fa, fb, bc=None):
    """(max quat angle deg, max position delta) over bones >= BODY_BONE."""
    if not fa or not fb:
        return None
    n = min(len(fa), len(fb))
    if bc is not None:
        n = min(n, bc)
    if n <= BODY_BONE:
        return None
    max_ang = 0.0
    max_pos = 0.0
    for b in range(BODY_BONE, n):
        qa, qb = fa[b][1], fb[b][1]
        na = math.sqrt(sum(x * x for x in qa))
        nb = math.sqrt(sum(x * x for x in qb))
        if na > 1e-12 and nb > 1e-12:
            d = abs(sum(x * y for x, y in zip(qa, qb))) / (na * nb)
            max_ang = max(max_ang, math.degrees(2.0 * math.acos(
                max(-1.0, min(1.0, d)))))
        pa, pb = fa[b][0], fb[b][0]
        max_pos = max(max_pos, math.sqrt(sum(
            (pa[k] - pb[k]) ** 2 for k in range(3))))
    return max_ang, max_pos


def _idle_cloud_stats(frame, idle_frames, bc=None):
    if not frame or not idle_frames:
        return None
    vals = []
    for fr in idle_frames:
        m = _body_seam_metrics(frame, fr, bc)
        if m is not None:
            vals.append(m[0])
    if not vals:
        return None
    vals.sort()
    return {"max": round(vals[-1], 3),
            "median": round(vals[len(vals) // 2], 3)}


def _attach_idle_seams(rep, members, idle, warn):
    """Report-only idle<->start / stop<->idle body+root seam evidence."""
    info = {"available": bool(idle and idle[2][0] if idle and idle[2] else False),
            "start": None, "stop": None, "start_root": None,
            "stop_root": None, "idle_cloud": None}
    if info["available"]:
        i_frames = idle[2]
        i0, iN = i_frames[0], i_frames[-1]
        bc = len(i0)
        for role, frame_of, ref, label in (
                ("start", lambda f: f[0], iN, "idle.fN->start.f0"),
                ("stop", lambda f: f[-1], i0, "stop.fN->idle.f0")):
            if role not in members:
                continue
            f = members[role][2]
            if not f:
                continue
            frame = frame_of(f)
            m = _body_seam_metrics(frame, ref, min(bc, len(frame)))
            info[role] = (None if m is None else
                          {"deg": round(m[0], 3), "pos": round(m[1], 5)})
            if m is not None and (m[0] > IDLE_SEAM_WARN_DEG
                                  or m[1] > IDLE_SEAM_WARN_POS):
                warn(f"{label} body seam: {m[0]:.2f} deg / {m[1]:.4f} "
                     f"(report-only; source clip not rebuilt - use "
                     f"--rebuild-seams to bake the idle endpoint)")
            rg = None
            if len(frame) > WALK_BONE and len(ref) > WALK_BONE:
                try:
                    rg = _world_z(frame) - _world_z(ref)
                except Exception:
                    rg = None
            info[f"{role}_root"] = (None if rg is None else round(rg, 4))
            if rg is not None and abs(rg) > 0.02:
                warn(f"{label} root seam: {rg:+.4f} world-z (report-only)")
        if "start" in members and members["start"][2]:
            info["idle_cloud"] = _idle_cloud_stats(
                members["start"][2][0], i_frames, bc)
    elif "start" in members or "stop" in members:
        warn("idle unavailable: idle<->start/stop body and root seams "
             "cannot be bridged or checked")
    rep["idle_seams"] = info


def loop_close_frames(frames, n_frames=4):
    """Close a LOOPING clip's body seam.

    Slerps the last ``n_frames`` frames' BODY rotations toward frames[0],
    leaving the root chain untouched (the -STRIDE net is preserved) and the
    frame count unchanged (so ``fr`` needs no rescale).  This is the loop
    analogue of the idle-anchored conform, and it applies to SOURCE clips too,
    not only synthesized ones.
    """
    N = len(frames)
    out = [[list(b) for b in fr] for fr in frames]
    if N < 2 or n_frames <= 0:
        return out
    n = min(int(n_frames), N - 1)
    base = frames[0]
    for k in range(n):
        i = N - n + k
        w = (k + 1) / float(n)
        for b in range(len(out[i])):
            if b < BODY_BONE:        # bones 0-3 are the KB root chain
                continue
            out[i][b] = (out[i][b][0], _slerp_q(out[i][b][1], base[b][1], w))
    return out


def _atom_role_values(atom_path):
    vals = {}
    try:
        lines = open(atom_path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return vals
    for ln_ in lines:
        s = ln_.strip()
        if s.startswith("@") or "=" not in s:
            continue
        k, v = (x.strip() for x in s.split("=", 1))
        if ".bsa" in v and k not in vals:
            vals[k] = v
    return vals


class AnimBoxError(RuntimeError):
    """A NEW v2.2 clip needs an anim-box payload and the model is unusable.

    ``bsa_io.write_bsa`` writes the 76B section as ``count=3`` + 72 ZERO bytes
    when ``sentry_data`` is None, i.e. three min==max==(0,0,0) boxes.  That
    PASSES ``fn``'s ``min<=max`` check, so the degenerate box REPLACES
    the static model box in the mesh instance (+0x60) instead of falling back to
    it -- strictly worse than v2.0.  Stock data has no such file (0/1265
    sampled v2.2), so a new file REFUSES rather than writes one.
    spec doc "normalizer 写盘决策"; doc 10.
    """


# Which .bma a NEW v2.2 clip computes its anim boxes from.  Same per-run-state
# design as the lane globals (set_root_chain): a GUI caller that resolved the
# model once does not have to thread it through every writer.
BOX_MODEL = None

_BOX_STATE = {}


def set_box_model(model):
    """Rebind which .bma a NEW v2.2 clip takes its anim boxes from."""
    global BOX_MODEL
    BOX_MODEL = model or None
    return BOX_MODEL


# User ruling 2026-12-13: authoring the 3 anim boxes is OPT-IN ("生成盒").
# Default OFF = DO NOT TOUCH the box part: a NEW clip is written without a
# section (v2.0), and an existing file still inherits its own version/payload.
# Nothing is ever removed.  ON = the policy: a NEW v2.2 clip computes its boxes
# from the model and refuses when it cannot (never a zero box).
GEN_BOXES = False


def set_gen_boxes(flag):
    global GEN_BOXES
    GEN_BOXES = bool(flag)
    return GEN_BOXES


def _packed_version(header):
    """Version as the writer compares it: ``(hi << 16) | lo``.

    Comparing ``version_lo >= 2`` alone disagreed with ``write_bsa``'s
    ``ver_packed >= 0x00020002`` test for a header whose hi word is not 2, and
    the writer would then emit the section with no payload.
    """
    try:
        hi = int(header.get("version_hi", 2) or 0)
        lo = int(header.get("version_lo", 0) or 0)
    except (TypeError, ValueError):
        return 0x00020000
    return (hi << 16) | lo


def _box_state(model):
    """Parsed BMA skin state, cached per (path, mtime, size).

    The rig-repair pass rewrites the model in place in the same process, so a
    path-only key would keep the pre-repair skeleton -- and its bone count.
    One rig per run: the cache is replaced, never grown.
    """
    base = os.path.normcase(os.path.abspath(model))
    try:
        st = os.stat(model)
        key = (base, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (base, 0, 0)
    state = _BOX_STATE.get(key)
    if state is None:
        import bsa_anim_boxes as _AB
        state = _AB.load_bma(model)
        _BOX_STATE.clear()
        _BOX_STATE[key] = state
    return state


def _read_trail_section(path, frames):
    """The raw 76B section (u32 count + 72B payload) of an existing v2.2 file.

    Byte-level only: the unchecked path carries this verbatim and never looks
    inside (spec doc "不勾 = 不动").
    """
    if not frames:
        return None
    off = 20 + len(frames) * (len(frames[0]) * 28 + 4)
    try:
        with open(path, "rb") as fh:
            fh.seek(off)
            blob = fh.read(76)
    except OSError:
        return None
    return blob if len(blob) == 76 else None


def _read_trail_bytes(path, frames):
    """Raw 72B anim-box payload of an existing v2.2 image, or None.

    Self-contained on purpose: the published copies must not depend on the
    reversal module (it is not shipped with every toolset), and this is the
    same offset the writer writes.  Legacy name "trail".
    """
    if not frames:
        return None
    fc, bc = len(frames), len(frames[0])
    off = 20 + fc * (bc * 28 + 4) + 4          # skip the u32 box count
    try:
        with open(path, "rb") as fh:
            fh.seek(off)
            blob = fh.read(72)
    except OSError:
        return None
    return blob if len(blob) == 72 else None


def _anim_box_payload(path, header, frames, model):
    """72B anim-box payload for a NEW clip; raises AnimBoxError otherwise."""
    model = model or BOX_MODEL
    name = os.path.basename(path)
    if not model:
        raise AnimBoxError(
            "cannot write %s as v%s.%s: a new clip needs the 3 anim boxes, but "
            "no model is known (the atom's main{model=} did not resolve and no "
            "--model was given); refusing to write a 72-zero box"
            % (name, header.get("version_hi", 2), header.get("version_lo", 2)))
    if not os.path.exists(model):
        raise AnimBoxError(
            "cannot write %s as v2.2: model %s is declared but not on disk "
            "(still packed in a .kfs?); extract it first -- this tool does not "
            "unpack archives" % (name, model))
    try:
        import bsa_anim_boxes as _AB
        state = _box_state(model)
    except Exception as exc:
        raise AnimBoxError(
            "cannot write %s as v2.2: model %s is unreadable (%s)"
            % (name, model, exc))
    bc = len(frames[0]) if frames else 0
    try:
        hbc = int(header.get("bone_count", bc))
    except (TypeError, ValueError):
        hbc = -1
    if bc != int(state["nbone"]) or hbc != bc:
        raise AnimBoxError(
            "cannot write %s as v2.2: model %s has %d bone(s), the clip has %d "
            "and the header declares %d -- the boxes would be computed on a "
            "different skeleton" % (name, model, int(state["nbone"]), bc, hbc))
    try:
        boxes = _AB.compute_boxes(state, header, frames,
                                  hide_floor=_AB.HIDE_FLOOR,
                                  hide_k=_AB.HIDE_K)
    except Exception as exc:
        raise AnimBoxError(
            "cannot write %s as v2.2: box computation failed (%s)"
            % (name, exc))
    return _AB.pack_boxes(boxes)


def _write_with_trail(path, header, frames, model=None, gen_boxes=None):
    """``write_bsa`` with the v2.2 anim-box payload decided correctly.

    Overwrite: the OLD file's version AND its own 72B payload are inherited (a
    v2.0 target must not grow a section because the source header says 2.2).
    New file: the version follows the caller's (source's) header, and a v2.2
    header REQUIRES a computed payload -- never ``write_bsa``'s 72-zero
    default.  With box authoring ON, a target that exists but cannot be read
    is treated as new, so a read failure cannot silently turn into a zero box
    either.

    With box authoring OFF a target that exists but cannot be read (or whose
    section is truncated / declares a count other than 3) is REFUSED: the run
    cannot prove it is not dropping a real v2.2 section, and "不勾 = 不动"
    outranks rewriting it as v2.0 (2026-12-13 audit).
    """
    if not (GEN_BOXES if gen_boxes is None else gen_boxes):
        # 2026-12-13 user ruling ("不选就不动"): carry the section's BYTES,
        # never interpret them.  An overwrite copies the old section verbatim
        # (no zeros, no recompute, nothing removed); a NEW file has no old
        # section to carry, so it is written without one (v2.0).  No model is
        # used.  A target that cannot be PROVEN not to carry a v2.2 section is
        # refused (2026-12-13 audit): the old fallback rewrote it as v2.0,
        # silently dropping a real box.
        if os.path.exists(path):
            try:
                old_h, old_f = read_bsa(path)
            except Exception as exc:
                raise AnimBoxError(
                    "cannot rewrite %s: the existing file is unreadable (%s), "
                    "so its v2.2 anim-box section cannot be carried; box "
                    "authoring is off, so nothing may drop it -- delete or "
                    "repair the file, or enable the box option"
                    % (os.path.basename(path), exc))
            blob = _read_trail_section(path, old_f)
            if blob is not None:
                if blob[:4] != b"\x03\x00\x00\x00":
                    raise AnimBoxError(
                        "cannot rewrite %s: its anim-box section declares "
                        "count=%d, and this writer carries exactly 3 boxes; "
                        "carrying it would drop boxes -- repair the file or "
                        "enable box authoring"
                        % (os.path.basename(path),
                           int.from_bytes(blob[:4], "little")))
                header = dict(header)
                header["version_hi"] = old_h.get("version_hi", 2)
                header["version_lo"] = old_h.get("version_lo", 0)
                write_bsa(path, header, frames, sentry_data=blob[4:])
                return
            if _packed_version(old_h) >= 0x00020002:
                raise AnimBoxError(
                    "cannot rewrite %s: it declares v2.2 but its anim-box "
                    "block is missing or short (truncated file?); refusing to "
                    "rewrite it as v2.0 and drop the section -- repair the "
                    "file or enable box authoring" % os.path.basename(path))
            header = dict(header)
            header["version_hi"] = 2
            header["version_lo"] = 0
            write_bsa(path, header, frames)
            return
        header = dict(header)
        header["version_hi"] = 2
        header["version_lo"] = 0
        write_bsa(path, header, frames)
        return
    trail = None
    inherited = False
    if os.path.exists(path):
        try:
            old_h, old_f = read_bsa(path)
            header = dict(header)
            header["version_hi"] = old_h.get("version_hi", 2)
            header["version_lo"] = old_h.get("version_lo", 0)
            if _packed_version(header) >= 0x00020002:
                trail = _read_trail_bytes(path, old_f)
                inherited = trail is not None
            else:
                inherited = True
        except Exception:
            trail, inherited = None, False
    if not inherited and _packed_version(header) >= 0x00020002:
        trail = _anim_box_payload(path, header, frames, model)
    write_bsa(path, header, frames, sentry_data=trail)


def loop_close_atom(atom_path, roles=("move",), n_frames=4, backup=True,
                    bsa_root=None, gen_boxes=False):
    """In-place body-seam close for looping clips named in the atom.

    Works on source clips; skipped when the seam is already small.  Returns a
    report dict (closed / skipped / seam_before / seam_after).
    """
    out = {"closed": [], "skipped": [], "seam_before": {}, "seam_after": {}}
    set_gen_boxes(gen_boxes)
    base_dir = os.path.dirname(os.path.abspath(atom_path))
    vals = _atom_role_values(atom_path)
    for role in roles:
        value = vals.get(role)
        if not value:
            out["skipped"].append(role + ": not declared")
            continue
        m = re.search(r"([^/\s]+?\.bsa)", value, re.I)
        if not m:
            out["skipped"].append(role + ": no .bsa")
            continue
        p = _clip_path(base_dir, m.group(1), bsa_root)
        if not os.path.exists(p):
            out["skipped"].append(role + ": missing " + m.group(1))
            continue
        try:
            h, f = read_bsa(p)
        except Exception as exc:
            out["skipped"].append(role + ": read failed %s" % exc)
            continue
        if len(f) < 2:
            out["skipped"].append("%s: fewer than 2 frames" % role)
            continue
        before = _body_seam(f)
        nf = loop_close_frames(f, n_frames)
        after = _body_seam(nf)
        if before < LOOP_CLOSE_MIN_DEG or after >= before - 0.5:
            out["skipped"].append("%s: already closed (%.2f deg)" % (role, before))
            continue
        if backup and not os.path.exists(p + ".lnm"):
            shutil.copyfile(p, p + ".lnm")
        try:
            _write_with_trail(p, h, [tuple(fr) for fr in nf])
        except (AnimBoxError, OSError) as exc:
            # The target exists, so the payload is normally inherited; this
            # only fires when a v2.2 file's own box block is unreadable
            # (spec doc "normalizer 写盘决策").
            out["skipped"].append(role + ": refused " + str(exc))
            continue
        out["closed"].append(role)
        out["seam_before"][role] = round(before, 2)
        out["seam_after"][role] = round(after, 2)
        if role == "move":
            # closing the move loop rewrites the tail pose; report (never
            # gate) whether the start/stop body seams now sit far apart so a
            # caller can re-bake them with --rebuild-seams.
            for _dk, _mi, _di, _lab in (
                    ("start", 0, -1, "start.fN->move.f0"),
                    ("stop", -1, 0, "move.fN->stop.f0")):
                _dv = vals.get(_dk)
                if not _dv:
                    continue
                _dm = re.search(r"([^/\s]+?\.bsa)", _dv, re.I)
                if not _dm:
                    continue
                _dp = _clip_path(base_dir, _dm.group(1), bsa_root)
                if not os.path.exists(_dp):
                    continue
                try:
                    _dh, _df = read_bsa(_dp)
                except Exception:
                    continue
                if not _df or not nf or len(_df[0]) != len(nf[0]):
                    continue
                _ga, _gb = (_df[_di], nf[_mi])
                _mg = 0.0
                for _b in range(BODY_BONE, min(len(_ga), len(_gb))):
                    _qa, _qb = _ga[_b][1], _gb[_b][1]
                    _na = math.sqrt(sum(x * x for x in _qa))
                    _nb = math.sqrt(sum(x * x for x in _qb))
                    if _na > 1e-12 and _nb > 1e-12:
                        _dd = abs(sum(x * y for x, y in zip(_qa, _qb))) / (_na * _nb)
                        _mg = max(_mg, math.degrees(2.0 * math.acos(
                            max(-1.0, min(1.0, _dd)))))
                if _mg > 5.0:
                    out.setdefault("warnings", []).append(
                        "%s body seam %.2f deg after loop-close (report-only; "
                        "re-bake with --rebuild-seams if needed)" % (_lab, _mg))
    return out


def _is_static(frames):
    """True when the root chain already satisfies the in-place contract.

    Root positions constant over the clip and bone2's **z** zero (contract rule
    10: x/y are posture and must not be judged -- nor touched).
    """
    for i in (TURN_BONE, STRIDE_BONE, WALK_BONE):
        P = [fr[i][0] for fr in frames]
        if max(abs(P[0][k] - p[k]) for p in P for k in range(3)) > 1e-6:
            return False
    return abs(frames[0][STRIDE_BONE][0][2]) < 1e-6


def gen_move_from_uni(uni_frames, stride=None):
    """Build a contract-conforming combat `move` out of a `_move_uni` clip.

    The uni is treated purely as SOURCE MATERIAL.  How much its own root
    travelled is irrelevant: a move's root profile is fixed by contract
    (bone1z = 0 const, bone2z = stride const, bone3 = the linear ramp from
    -S/2 to -3S/2 that produces the -stride net), so the whole root chain is
    REWRITTEN to that profile rather than rescaled from whatever the uni
    happened to do.

    2026-10-16: the ramp used to START at 0, which is a different absolute
    profile -- and the gates judge absolute ones (contract rule 1: "刚体锚
    f0→-S/2").  A backfilled move therefore passed `move net` but failed
    `move anchors` (0.000->-1.241 vs -0.621->-1.862), `start->move jump`
    (+1.862 vs +1.241) and `move->stop jump` (+0.621 vs +1.241) -- measured in
    a sandbox on sessions/red_sands/atoms/demon/amelie.  Fixing it here (the
    single builder both backfill_from_uni and the GUI plan use) means a
    freshly rebuilt move satisfies the boundary gates with no second pass.
    See contract bug 3.

    This matters because a uni is not always well-formed for the purpose.
    Measured on the shipped archive: `robber_move_uni` has bone3 net -1.8 and
    reverses exactly, while `ah_plugens_robber_move_uni` has bone3 net +0.010
    and world span 0.016 -- scaling that to a stride would stretch the body
    181x.  Rewriting instead of rescaling makes the output identical either
    way, which is the point: the clip is a body-performance donor, nothing
    more.

    Everything from WALK_BONE outward -- positions and quaternions -- is
    carried over untouched, so the unit keeps its own animation.

    2026-10-16 (contract rule 10, bug 4): only the **z** lane is rewritten.
    bones 1/2/3 keep the source's x/y **verbatim** -- the vertical (hip height)
    lives in y and its carrier bone differs per rig (bone3 for most rigs,
    bone1.y = 0.8213 for slinger_man).  This function used to zero them, which
    put the whole model on the floor: measured on
    sessions/red_sands/atoms/demon/amelie, the rebuilt move's world height was
    0.0000 while the rest of the family sits at 0.6729..0.8687, i.e. the unit
    sank a hip height (0.75-0.87) whenever it walked -- the user's in-game
    report "移动时潜入地下".  The shipped same-rig `uni` vs combat `move` pairs
    (knight/demon/cyclop) differ in nothing but b1.z/b2.z, which is the
    evidence for "carry, never recompute".
    """
    s = STRIDE if stride is None else stride
    nf = len(uni_frames)
    ident = (0.0, 0.0, 0.0, 1.0)
    out = []
    for fi, fr in enumerate(uni_frames):
        fr = [list(b) for b in fr]
        # turn bone: no stride and NO ROTATION.  A uni may carry a tilt
        # here (measured: 13.82 deg off identity on slinger_man);
        # keeping it skews the whole ramp, because the chain above the
        # walk bone rotates bone3's translation off the travel axis -- in
        # game that showed up as 15% of the stride leaking to y and the
        # unit crabbing sideways instead of advancing.  Stock combat
        # moves hold identity on this bone and on the stride bone.
        # Position x/y are NOT ours to touch (contract rule 10).
        p1 = list(fr[TURN_BONE][0])
        p1[2] = 0.0
        fr[TURN_BONE] = (tuple(p1), ident)
        # stride bone: one stride, held constant (z only)
        p2 = list(fr[STRIDE_BONE][0])
        p2[2] = s
        fr[STRIDE_BONE] = (tuple(p2), ident)
        # walk bone: the contract ramp, on the ABSOLUTE profile.  fN - f0 == -s
        # and f0 == -s/2 (PROF_Z["move"], contract rule 1), so the engine's
        # base advance cancels exactly at every boundary -- a ramp from 0 would
        # pass `move net` and still fail the three boundary gates
        # (contract bug 3).
        if nf > 1:
            z = ROOT_BASE - s / 2.0 - s * fi / (nf - 1)
        else:
            z = ROOT_BASE - s / 2.0
        p3 = list(fr[WALK_BONE][0])
        p3[2] = z
        fr[WALK_BONE] = (tuple(p3), fr[WALK_BONE][1])
        out.append(fr)
    net = _b3z(out[-1]) - _b3z(out[0])
    return out, net


def synth_move_from_idle(idle_frames):
    """OPT-IN (--allow-idle-move): build a combat move from the idle clip.

    H6 runtime evidence (doc: the engine
    falls back to Idle when a unit has no Move descriptor — it explicitly
    loops its Idle clip as eTypeMove while moving the entity.  This helper
    reproduces that in KB: the body performance is the idle clip (staticized
    root positions, body bones untouched) and the root chain is rewritten to
    the combat-move contract by gen_move_from_uni (bone1=0/identity,
    bone2=STRIDE/identity, bone3 ramp ROOT_BASE-S/2 .. ROOT_BASE-3S/2).
    Never called unless allow_idle_move is explicitly enabled.
    """
    if not idle_frames or len(idle_frames) < 2:
        raise ValueError("idle clip has fewer than 2 frames; cannot build a "
                         "move loop from it")
    if len(idle_frames[0]) <= WALK_BONE:
        raise ValueError("idle clip has bone_count=%d; the root chain needs "
                         ">=%d bones" % (len(idle_frames[0]), WALK_BONE + 1))
    base = staticize([list(fr) for fr in idle_frames])
    return gen_move_from_uni(base, STRIDE)


def gen_move_uni(move_frames, w_offset, c1=0.0):
    """Adventure-map drift-free variant: world(fi) == w_offset constant.

    bone3 kept; bone1 z = c1 const; bone2 z(fi) = W - c1 - bone3z(fi).

    2026-10-16 (contract rule 10, bug 4): the z lanes are the whole contract --
    b1/b2 keep the source's x/y verbatim.  Zeroing them dropped the emitted uni
    by the rig's hip height (the shipped uni/move pairs of a rig differ in
    nothing but b1.z/b2.z).
    """
    out = []
    for fr in move_frames:
        fr = [list(b) for b in fr]
        p1 = list(fr[TURN_BONE][0]); p1[2] = c1
        fr[TURN_BONE] = (tuple(p1), fr[TURN_BONE][1])
        p2 = list(fr[STRIDE_BONE][0])
        p2[2] = w_offset - c1 - _b3z(fr)
        fr[STRIDE_BONE] = (tuple(p2), fr[STRIDE_BONE][1])
        out.append(fr)
    return out


# ------------------------------------------------------------------ main
def normalize_family(paths, gen_missing=False, emit_uni=False,
                     synth_frames=None, backup=False,
                     uni_w=None, gen_inplace=False, inplace_src=None,
                     idle_bridge=True, model=None, gen_boxes=False,
                     rebuild_seams=False, allow_idle_move=False,
                     rush_no_stop=False):
    """Normalize (+optionally extend) a locomotion family in place.

    paths: {family_key: bsa_path}, must contain 'move'.  May also contain
           any of INPLACE (clock/contra/clock2/contra2/slew) plus an 'idle'
           entry used as the default static source for --gen-inplace.
           'rush' (the clip the engine plays INSTEAD OF `stop`, contract) is
           anchored to the stop's endpoints; 'attack' is its synthesis source
           when the rush file is declared but absent and gen_missing is on.
    synth_frames: explicit frame count for a synthesized start/stop, or None
           (the default) to derive it from the move clip -- see loco_frames().
    gen_inplace: synthesize absent in-place turn clips from `inplace_src`
           (default the 'idle' path when present, else the move, staticized).
    In-place clips that DO exist are checked against the same contract: a
    bone1 end yaw off by >5 deg is rebuilt from the clip's OWN performance,
    a non-static root chain is flattened (contract).
    Turn-slot evidence (contract) is emitted here too, but this channel has
    NO model: `travel` is measured on whatever lanes are currently BOUND (the
    declared 1/2/3 in a normal CLI run; a caller that rebound them through
    set_root_chain() gets those), so a rig whose real chain is resolved
    somewhere else (5 of 806 stock models) is judged on those lanes.  Use
    :func:`normalize_universal` (which takes `model`) when a per-rig verdict
    matters.
    model: optional .bma path.  Only used when this pass CREATES a file whose
           header says v2.2: the 3 anim boxes are then computed from it, and a
           missing/unreadable model ABORTS the run with AnimBoxError instead of
           writing ``write_bsa``'s 72-zero section (spec doc
           "normalizer 写盘决策").  Overwrites inherit the old file's own box,
           so they need no model.
    Returns a report dict (GUI-friendly).
    """
    # A NEW v2.2 file needs THIS pass's model; None must CLEAR the previous
    # run's binding rather than inherit it.  A long-lived GUI process serves
    # many units, and a stale rig would supply another character's boxes.
    set_box_model(model)
    set_gen_boxes(gen_boxes)
    rep = {"normalized": [], "generated": [], "warnings": [],
           "boundaries": {}, "files": {}, "gates": [], "ok": True,
           # contract: skeleton-scale report (report-only, never rescales)
           "scale_ref": None, "scale_suspect": [],
           # contract: in-place root baseline (filled before the write)
           "inplace_root": None,
           # contract: turn-slot evidence, same channel as normalize_universal
           "turn_slot": [], "idle_seams": None, "idle_move": None}
    fam = {}
    for k in FAMILY:
        if k in paths and os.path.exists(paths[k]):
            fam[k] = _load(paths[k])

    # idle is loaded first: it is the root baseline and the (opt-in) move donor
    idle_frames = None
    _idle_all = None
    _idle_warn = []
    _ih = None
    _ip = paths.get("idle")
    if _ip and os.path.exists(_ip):
        try:
            _ih, _if = _load(_ip)
            if _if and _if[0] and len(_if[0]) > WALK_BONE:
                _idle_all = _if
            elif idle_bridge:
                _idle_warn.append(
                    "idle bridge: idle has no usable frames - skipped")
        except Exception as e:
            if idle_bridge:
                _idle_warn.append("idle bridge: cannot read idle (%s)" % e)
    elif idle_bridge:
        _idle_warn.append(
            "idle bridge: no idle member - start/stop keep the move pose")

    _idle_move_used = False
    if "move" not in fam:
        if allow_idle_move and _idle_all is not None:
            try:
                _mf, _mnet = synth_move_from_idle(_idle_all)
            except Exception as e:
                raise SystemExit(
                    "[err] move.bsa missing and idle cannot synthesize a "
                    "move: %s" % e)
            _mpath = paths.get("move")
            if not _mpath:
                _idir = os.path.dirname(_ip)
                _ib = os.path.basename(_ip)
                _ist = _ib[:-4] if _ib.lower().endswith(".bsa") else _ib
                _imname = ((_ist[:-5] + "_move.bsa")
                           if _ist.lower().endswith("_idle")
                           else (_ist + "_synth_move.bsa"))
                _mpath = os.path.join(_idir, _imname)
            fam["move"] = (_ih, _mf)
            paths["move"] = _mpath
            _idle_move_used = True
            rep["generated"].append("move")
            rep["idle_move"] = {"source": _ip, "target": _mpath,
                                "fc": len(_mf), "net": _mnet}
            rep["warnings"].append(
                "OPT-IN idle->move: synthesized move from idle (%s) -> %s; "
                "existing start/stop are rebuilt against it"
                % (os.path.basename(_ip), os.path.basename(_mpath)))
        else:
            raise SystemExit(
                "[err] move.bsa missing - nothing to anchor on"
                + ("" if allow_idle_move else
                   " (pass --allow-idle-move with an idle clip to synthesize "
                   "one from idle)"))
    if "move" in fam and _idle_all is not None:
        if len(_idle_all[0]) == len(fam["move"][1][0]):
            idle_frames = _idle_all
        elif idle_bridge:
            _idle_warn.append(
                "idle bridge: idle has %d bones, move has %d - skipped"
                % (len(_idle_all[0]), len(fam["move"][1][0])))
    if not idle_bridge:
        idle_frames = None
    set_root_base(root_baseline(_idle_all))
    _eff_rebuild = rebuild_seams or _idle_move_used
    _idle_warned = [False]

    # write-address fallback for members synthesized in this pass (paths[k]
    # is otherwise filled only at the final write section, but turn_slot
    # evidence needs a path while rebuilding an existing/generated turn)
    _mdir = os.path.dirname(paths["move"])
    _mname = os.path.basename(paths["move"])
    _pref = _mname[:-len("_move.bsa")] if _mname.endswith("_move.bsa") else _mname[:-4]
    def _write_path(k):
        return paths.get(k) or os.path.join(_mdir, f"{_pref}_{k}.bsa")

    inp = {}
    for k in INPLACE:
        if k in paths and os.path.exists(paths[k]):
            inp[k] = _load(paths[k])

    hm, fm = fam["move"]
    def _warn_idle():
        if _idle_warn and not _idle_warned[0]:
            rep["warnings"].extend(_idle_warn)
            _idle_warned[0] = True

    # ---- feature 1: normalize move net to exactly -STRIDE
    _lane_bad = _move_lane_problem(fm)
    if _lane_bad:
        raise SystemExit("[err] move refused: %s" % _lane_bad)
    _wnet = _world_z(fm[-1]) - _world_z(fm[0])
    if abs(abs(_wnet) - STRIDE) > 0.5 * STRIDE:
        raise SystemExit(
            "[err] move refused: world travel %+.4f is not one stride (%.4f)"
            % (_wnet, STRIDE))
    if (abs(_b3z(fm[-1]) - _b3z(fm[0]) + STRIDE) > 1e-5
            or abs(_b3z(fm[0]) - PROF_Z["move"][0]) > 1e-5):
        _rescale_net(fm, -STRIDE)
        _shift(fm, PROF_Z["move"][0] - _b3z(fm[0]))
    _gait_profile = None
    if model and "move" in fam:
        try:
            _gait_profile = _gait_speed_profile(model, fm)
        except Exception:
            _gait_profile = None

    # ---- clamp oversized start net (retarget scale overshoot guard):
    # scaled start net > one stride would force the stop to walk backwards
    if "start" in fam:
        fs = fam["start"][1]
        net = _b3z(fs[-1]) - _b3z(fs[0])
        limit = START_NET_MAX_FRAC * STRIDE
        if abs(net) > limit:
            _rescale_net(fs, limit * (1 if net > 0 else -1))
            rep["warnings"].append(
                f"start net {net:+.3f} exceeded {limit:.3f} "
                f"(retarget scale overshoot) - clamped")

    if _eff_rebuild:
        _rs0 = None
        if "start" in fam or _idle_move_used:
            _warn_idle()
            fam["start"] = (hm, synth_start(
                fm, loco_frames("start", fm, synth_frames),
                0.5 * STRIDE, idle_frames=idle_frames,
                gait_profile=_gait_profile))
            _rs0 = _b3z(fam["start"][1][0])
            if "start" not in rep["generated"]:
                rep["generated"].append("start")
        if "stop" in fam or _idle_move_used:
            if _rs0 is None:
                rep["warnings"].append(
                    "rebuild-seams: no start clip; stop left as-is")
            else:
                _warn_idle()
                fam["stop"] = (hm, synth_stop(
                    fm, loco_frames("stop", fm, synth_frames),
                    _rs0 - 2 * STRIDE, idle_frames=idle_frames,
                    gait_profile=_gait_profile))
                if "stop" not in rep["generated"]:
                    rep["generated"].append("stop")

    # ---- feature 2: synthesize missing members from normalized move
    s0 = None
    if "start" not in fam and gen_missing:
        _warn_idle()
        net_start = 0.5 * STRIDE
        s0 = _b3z(fm[0]) + net_start
        fam["start"] = (hm, synth_start(fm, loco_frames("start", fm, synth_frames),
                                    net_start, idle_frames=idle_frames,
                                    gait_profile=_gait_profile))
        rep["generated"].append("start")
    if "start" in fam:
        s0 = _b3z(fam["start"][1][0])
    if "stop" not in fam and gen_missing and s0 is not None:
        _warn_idle()
        fam["stop"] = (hm, synth_stop(fm, loco_frames("stop", fm, synth_frames),
                                  s0 - 2 * STRIDE, idle_frames=idle_frames,
                                  gait_profile=_gait_profile))
        rep["generated"].append("stop")
    for k, sign in (("rturn", +1), ("lturn", -1)):
        if k not in fam and gen_missing:
            fam[k] = (hm, synth_turn(fm, sign))
            rep["generated"].append(k)

    # ---- chaining (rigid shifts; generated members need ~no shift)
    if "start" in fam:
        fs = fam["start"][1]
        _shift(fm, _b3z(fs[-1]) - _b3z(fm[0]))
    else:
        rep["warnings"].append("start absent: move kept at its own anchor")
    if "stop" in fam:
        fst = fam["stop"][1]
        _shift(fst, _b3z(fm[-1]) - _b3z(fst[0]))
        if s0 is not None:
            _z_end = s0 - 2 * STRIDE
            if abs(_b3z(fst[-1]) - _b3z(fst[0])) < MOVE_NET_EPS:
                _pin_z(fst, _b3z(fst[0]), _z_end)
            else:
                _rescale_net(fst, _z_end - _b3z(fst[0]))
        else:
            rep["warnings"].append(
                "start absent: stop end not re-anchored to rest")

    # ---- rush: the clip the engine plays INSTEAD OF `stop` (contract 1.4.3) ----
    # Measured on 30 original units: rush.fN == stop.fN EXACTLY and
    # rush.f0 - move.fN == +S, so the rush carries the stop contract.  It is
    # therefore anchored to the very endpoints the stop just received, with its
    # own performance -- and any surge it already carries -- left as authored
    # (never invented: the corpus surge runs 0.0 .. 2.05 per clip).  A missing
    # rush is NOT synthesised any more: the engine falls back to stop -> attack.
    # An existing attack-copy rush that lacks its own stop gets the stop clip
    # prepended (unless rush_no_stop is set or the rush is self-contained).
    rush_path = paths.get("rush")
    frush = None
    if rush_path and os.path.exists(rush_path):
        frush = _load(rush_path)
    elif rush_path:
        rep["warnings"].append(
            "rush declared but absent; not synthesised "
            "(the engine falls back to stop -> attack)")
    if frush is not None:
        fam["rush"] = frush
        fst = fam["stop"][1] if "stop" in fam else None
        af = None
        atk = paths.get("attack")
        if atk and os.path.exists(atk):
            try:
                _ah, af = _load(atk)
            except Exception:
                af = None
        if (not rush_no_stop and fst is not None
                and not rush_has_self_stop(
                    frush[1], fst, af, fm, rush_path, paths.get("move"))):
            _old_fc = len(frush[1])
            _nf, _npre, _dup = prepend_stop_to_rush(fst, frush[1])
            frush = (frush[0], _nf)
            fam["rush"] = frush
            rep["rush_prepend"] = {
                "path": rush_path, "prepended_frames": _npre,
                "seam_dedup": _dup, "old_fc": _old_fc,
                "new_fc": len(_nf)}
            _set_b2(frush[1], B2_Z["rush"])
        elif fst is not None:
            # _pin_z, not _shift+_rescale_net: a ported attack clip has a FLAT
            # root (the Centaur's does), and rescaling a zero net raises.  _pin_z
            # rescales a sloped profile and ramps the delta in when it is flat,
            # which is exactly the two cases a rush source can be.
            # contract 1.4.4: a source with no arc of its own gets the stop arc
            # instead of that linear ramp.
            pin_rush(frush[1], _b3z(fst[0]), _b3z(fst[-1]), fst)
            _set_b2(frush[1], B2_Z["rush"])
        else:
            pin_rush(frush[1], *PROF_Z["rush"])
            _set_b2(frush[1], B2_Z["rush"])

    # ---- turns rebuild (existing: keep body bones; generated: move body)
    for k, sign in (("rturn", +1), ("lturn", -1)):
        if k not in fam:
            continue
        ft = fam[k][1]
        # contract: measure the SOURCE before the rewrite (this channel has
        # no model, so the declared 1/2/3 lanes are the only thing it can read)
        _ts_travel = clip_travel(ft)
        curve = _resample_walk(fm, len(ft))
        for fi, fr in enumerate(ft):
            fr[WALK_BONE] = (tuple(curve[fi][0]), tuple(curve[fi][1]))
            fr[TURN_BONE] = (fr[TURN_BONE][0], _turn_yaw(sign, fi, len(ft)))
            fr[STRIDE_BONE] = (fr[STRIDE_BONE][0], (0.0, 0.0, 0.0, 1.0))
        turn_slot_notes(rep, k, _ts_travel, _write_path(k), STRIDE, False)

    # ---- feature 3: in-place turn family clock/contra/clock2/contra2/slew
    # Not move-linked: static root, the engine rotates the actor itself
    # (contract / 6.4.1).  Never yawed in-clip.
    _pivot_keys = set()
    if gen_inplace or inp:
        src_path = inplace_src or paths.get("idle")
        src_hdr = hm
        if src_path and os.path.exists(src_path):
            try:
                src_hdr, src = _load(src_path)
            except Exception:
                src, src_hdr = fm, hm
            src_desc = os.path.basename(src_path)
            if src and src[0] and len(src[0]) != len(fm[0]):
                rep["warnings"].append(
                    "in-place source %s has %d bones, move has %d - "
                    "fallback to staticized move"
                    % (os.path.basename(src_path), len(src[0]), len(fm[0])))
                src, src_hdr, src_desc = fm, hm, "move (staticized)"
        else:
            src = fm
            src_desc = "move (staticized)"
            rep["warnings"].append(
                "in-place turns: no idle source, fell back to staticized move")
        for k in INPLACE:
            if k in inp:
                # contract: measure the SOURCE before rebuild/staticize
                turn_slot_notes(rep, k, clip_travel(inp[k][1]), _write_path(k),
                                STRIDE, True)
                f = inp[k][1]
                deg = INPLACE_DEG[k]
                if model and idle_frames and \
                        _body_matches_idle(f, idle_frames):
                    pv = None
                    try:
                        pv = _pivot_synth(model, f, INPLACE_FRAMES[k], deg)
                    except Exception:
                        pv = None
                    if pv:
                        inp[k] = (inp[k][0], pv)
                        f = inp[k][1]
                        _pivot_keys.add(k)
                        rep["warnings"].append(
                            f"{k}: body is an idle replay (no stepping) - "
                            f"rebuilt as stepping pivot")
                own = _yaw_deg(f[-1][TURN_BONE][1]) if f else 0.0
                donor = (None if _yaw_ok(own, deg)
                         else _turn_ramp_bone(f, deg))
                if donor is not None:
                    # contract: the clip's own turn already ramps on another
                    # root-chain bone (legacy `dummy01` lineage).  Adding the
                    # tool's bone1 ramp as well would compose and turn the body
                    # twice, so report it and leave the rotations alone.
                    rep["warnings"].append(
                        f"{k}: own turn ramp is on bone{donor} "
                        f"(bone{TURN_BONE} empty) - left alone, no second ramp")
                elif not _yaw_ok(own, deg):
                    # contract (2026-10-18): an in-place clip must carry its
                    # own bone1 yaw ramp; a source that lacks one (a ported
                    # pivot, a legacy static synth) gets one built from ITS OWN
                    # performance -- same branch normalize_universal has had
                    # since 2026-10-05.  synth_inplace() also staticizes, so a
                    # rebuild covers the root contract as well.
                    inp[k] = (inp[k][0],
                              synth_inplace(f, INPLACE_FRAMES[k], deg))
                    rep["warnings"].append(
                        f"{k}: no bone1 yaw ramp (fN {own:+.1f} vs {deg:+.1f}) "
                        f"- rebuilt from its own performance")
                # contract (2026-10-19, user ruling): the frame COUNT is part
                # of the in-place contract too (stock medians 21/41/31, spec
                # 6.4.2).  Resample ONLY -- a ramp that already ends on the
                # contract angle is the author's and is not rewritten -- and do
                # it for the another-bone-lineage case as well: resampling adds
                # no second ramp.
                f = inp[k][1]
                if len(f) != INPLACE_FRAMES[k]:
                    inp[k] = (inp[k][0], _resample_frames(f, INPLACE_FRAMES[k]))
                    rep["warnings"].append(
                        f"{k}: {len(f)} frames -> {INPLACE_FRAMES[k]} "
                        f"(stock median for the in-place family, contract)")
                if not _is_static(inp[k][1]):
                    f = inp[k][1]
                    rep["warnings"].append(
                        f"{k}: root chain was not static - flattened "
                        f"(was b2z={f[0][STRIDE_BONE][0][2]:+.3f}, "
                        f"b3 span {max(fr[WALK_BONE][0][2] for fr in f) - min(fr[WALK_BONE][0][2] for fr in f):.3f})")
                    inp[k] = (inp[k][0], staticize(f))
            elif gen_inplace:
                pv = None
                if model:
                    try:
                        pv = _pivot_synth(model, src, INPLACE_FRAMES[k],
                                          INPLACE_DEG[k])
                    except Exception:
                        pv = None
                if pv:
                    inp[k] = (src_hdr, pv)
                    _pivot_keys.add(k)
                else:
                    inp[k] = (src_hdr, synth_inplace(src, INPLACE_FRAMES[k],
                                                     INPLACE_DEG[k]))
                rep["generated"].append(k)
        rep["inplace_src"] = src_desc
        rep["inplace_deg"] = {k: INPLACE_DEG[k] for k in INPLACE if k in inp}

    # ---- in-place root baseline (contract): the family's own constant ----
    # normalize_family is the fixing channel, so the correction is applied
    # here; the report always names it.  Only members further from the median
    # than ROOT_NG_TOL move (0.20 vs a stock worst-case spread of 0.0844).
    _ir_ref, _ir_vals, _ir_shift = inplace_root_guard(
        dict((k, inp[k][1]) for k in inp))
    for _s in _ir_shift:
        shift_root_z(inp[_s["key"]][1], _s["delta"])
    rep["inplace_root"] = {
        "ref": None if _ir_ref is None else round(_ir_ref, 4),
        "members": dict((k, round(v, 4)) for k, v in _ir_vals.items()),
        "shifted": [s["key"] for s in _ir_shift],
    }
    rep["warnings"].extend(inplace_root_warnings(_ir_shift, True))

    # 2026-12-09 (contract, user ruling): clock2/contra2/slew derive from
    # the clock/contra pivot AFTER the baseline guard, so the corrected base
    # is what the 120/180 roles copy.  idle is only the fallback when the base
    # is absent -- that case was already synthesized in the loop.
    for _key in ("clock2", "contra2", "slew"):
        _base = INPLACE_BASE.get(_key)
        if _key == "slew" and _base not in inp and "contra" in inp:
            _base = "contra"
        if _base is not None and _base in inp and _key in inp:
            pv = None
            if model and _base in _pivot_keys:
                try:
                    pv = _pivot_synth(model, inp[_base][1],
                                      INPLACE_FRAMES[_key], INPLACE_DEG[_key])
                except Exception:
                    pv = None
            if pv:
                inp[_key] = (inp[_key][0], pv)
                _pivot_keys.add(_key)
            else:
                inp[_key] = (inp[_key][0],
                             synth_inplace(_repeat_clip(inp[_base][1],
                                                        INPLACE_COPIES[_key]),
                                           INPLACE_FRAMES[_key],
                                           INPLACE_DEG[_key]))
            if _key not in rep["generated"]:
                rep["generated"].append(_key)

    # ---- bone2 constants
    for k in FAMILY:
        if k in fam:
            _set_b2(fam[k][1], B2_Z[k])

    # ---- idle seam report (warn-only; body + root; idle cloud) ----
    _seam_members = {}
    for _k, _v in fam.items():
        _seam_members[_k] = [paths.get(_k, _write_path(_k)), _v[0], _v[1]]
    for _k, _v in inp.items():
        _seam_members[_k] = [paths.get(_k, _write_path(_k)), _v[0], _v[1]]
    _seam_idle = None
    if _idle_all is not None and _ip:
        _seam_idle = [_ip, _ih, _idle_all]
    _attach_idle_seams(rep, _seam_members, _seam_idle,
                       rep["warnings"].append)

    # ---- skeleton-scale guard (contract): report only, never rescale ----
    # A clip authored in another unit scale (the homm6 port's source-metre
    # exports) shrinks the whole skeleton and sinks the unit into the ground;
    # the correct scale is a property of the UNIT, so this can only be
    # reported -- see scale_guard().
    _sg = {}
    _idle_p = paths.get("idle")
    if _idle_p and os.path.exists(_idle_p):
        try:
            _sg["idle"] = _load(_idle_p)[1]
        except Exception:
            pass
    for _k in fam:
        _sg[_k] = fam[_k][1]
    for _k in inp:
        _sg[_k] = inp[_k][1]
    rep["scale_ref"], rep["scale_suspect"] = scale_guard(_sg)
    rep["warnings"].extend(scale_guard_warnings(rep["scale_ref"],
                                               rep["scale_suspect"]))

    # ---- report
    def wz(a, b):
        return (_world_z(fam[b][1][0]) - _world_z(fam[a][1][-1]))

    def _fg(name, ok, detail=""):
        rep["gates"].append((name, bool(ok), detail))
        if not ok:
            rep["ok"] = False

    for k in tuple(FAMILY) + ("rush",):
        if k in fam:
            f = fam[k][1]
            rep["files"][k] = {
                "fc": len(f),
                "b2z": f[0][STRIDE_BONE][0][2],
                "b3z0": round(_b3z(f[0]), 4),
                "b3zN": round(_b3z(f[-1]), 4),
            }
    for k in INPLACE:
        if k in inp:
            f = inp[k][1]
            own = _yaw_deg(f[-1][TURN_BONE][1]) if f else 0.0
            rep["files"][k] = {
                "fc": len(f),
                "b2z": f[0][STRIDE_BONE][0][2],
                "b3z0": round(_b3z(f[0]), 4),
                "b3zN": round(_b3z(f[-1]), 4),
                "inplace_deg": INPLACE_DEG[k],
                # contract/6.4.4: the MEASURED bone1 end yaw plus which
                # root-chain bone carries the clip's own turn ramp (1 = the
                # contract bone, 2/3 = a legacy lineage, None = nobody).
                "yaw_fN": round(own, 3),
                "ramp_bone": (TURN_BONE if _yaw_ok(own, INPLACE_DEG[k])
                              else _turn_ramp_bone(f, INPLACE_DEG[k])),
                "static": _is_static(f),
            }
    if "start" in fam:
        rep["boundaries"]["start->move"] = round(wz("start", "move"), 4)
    if "stop" in fam:
        rep["boundaries"]["move->stop"] = round(wz("move", "stop"), 4)
    if "rush" in fam:
        # contract: the rush entry is a full stride from move's end, exactly
        # like move->stop (30/30 original units).
        rep["boundaries"]["move->rush"] = round(wz("move", "rush"), 4)
    rep["boundaries"]["move loop"] = round(
        _b3z(fm[0]) - _b3z(fm[-1]), 4)
    for k in ("lturn", "rturn"):
        if k in fam:
            rep["boundaries"][f"move->{k}"] = round(wz("move", k), 4)
    if "start" in fam:
        _v = rep["boundaries"].get("start->move")
        if _v is not None:
            _fg("start->move jump", abs(_v - STRIDE) < 1e-2,
                "%+.3f expect +%.3f" % (_v, STRIDE))
    if "stop" in fam:
        _v = rep["boundaries"].get("move->stop")
        if _v is not None:
            _fg("move->stop jump", abs(_v - STRIDE) < 1e-2,
                "%+.3f expect +%.3f" % (_v, STRIDE))
    _ml = rep["boundaries"].get("move loop")
    if _ml is not None:
        _fg("move loop jump", abs(_ml - STRIDE) < 1e-2,
            "%+.3f expect +%.3f" % (_ml, STRIDE))
    if "rush" in fam:
        _v = rep["boundaries"].get("move->rush")
        if _v is not None:
            _fg("move->rush jump", abs(_v - STRIDE) < 1e-2,
                "%+.3f expect +%.3f" % (_v, STRIDE))

    # ---- write
    mdir, mname = os.path.split(paths["move"])
    prefix = mname[:-len("_move.bsa")] if mname.endswith("_move.bsa") \
        else mname[:-4]
    for k in tuple(FAMILY) + ("rush",):
        if k in fam and k not in paths:
            paths[k] = os.path.join(mdir, f"{prefix}_{k}.bsa")
    for k in INPLACE:
        if k in inp and k not in paths:
            paths[k] = os.path.join(mdir, f"{prefix}_{k}.bsa")
    # ---- write (one aborted AnimBoxError stops the whole run; already
    # written files are kept -- spec doc "normalizer 写盘决策")
    try:
        for d in (fam, inp):
            for k, (h, f) in d.items():
                p = paths[k]
                # only back up what exists: a member synthesized in this same
                # pass has no previous image to copy (the move_uni branch below
                # already checks, and accept_fix asserts a created file has no
                # pre-existing backup).  Without the check, `--backup` + a
                # missing family member -- e.g. a declared-but-absent `rush`,
                # contract -- raised FileNotFoundError instead of writing.
                if (backup and os.path.exists(p)
                        and not os.path.exists(p + ".lnm")):
                    shutil.copyfile(p, p + ".lnm")
                _write_with_trail(p, h, [tuple(fr) for fr in f], model=model)
                rep["normalized"].append(os.path.basename(p))

        # ---- feature 2: adventure-map move_uni
        if emit_uni:
            upath = paths["move"].replace("_move.bsa", "_move_uni.bsa")
            if os.path.exists(upath) and not backup:
                pass  # overwrite silently; with --backup a .lnm was NOT yet made
            if (backup and os.path.exists(upath)
                    and not os.path.exists(upath + ".lnm")):
                shutil.copyfile(upath, upath + ".lnm")
            if uni_w is None:
                uni_w = s0 if s0 is not None else 0.0
            uf = gen_move_uni(fm, uni_w)
            _write_with_trail(upath, hm, [tuple(fr) for fr in uf], model=model)
            rep["generated"].append(os.path.basename(upath))
            rep["files"]["move_uni"] = {"fc": len(uf),
                                        "w_const": round(uni_w, 4)}
    except (AnimBoxError, OSError) as exc:
        rep["error"] = str(exc)
        rep["ok"] = False
        return rep

    return rep


def _rot_sum(frames):
    """Total per-bone max rotation-from-f0 (deg), summed over bones.
    A cross-rig shared clip (GD aliases humanoid anims into a monster
    family) converts to a body-static clip (rotΣ ~ 0.3) -- garbage as a
    move (pure gliding) or as an action clip."""
    bc = len(frames[0])
    tot = 0.0
    for s in range(bc):
        m = 0.0
        q0 = frames[0][s][1]
        for fr in frames:
            dot = abs(sum(a * b for a, b in zip(fr[s][1], q0)))
            m = max(m, math.degrees(2 * math.acos(min(1.0, dot))))
        tot += m
    return tot


FROZEN_ROT_SUM = 5.0    # move clips below this rotΣ are frozen cross-rig
                        # shares (contract-10-07)

MOVE_NET_EPS = 1e-3     # world-lane net below this = zero travel, i.e. the clip
                        # is the drift-free map variant sitting under a combat
                        # `move` name (contract).  ONE constant: the loader's
                        # drop guard and the GUI's rename hint must never
                        # disagree -- a private copy of this threshold already
                        # cost us one defect (see the fix-recipe history).


def _resample_walk(src_frames, count):
    """Resample walk-bone (pos,quat) pairs onto `count` frames."""
    pairs = [(tuple(fr[WALK_BONE][0]), tuple(fr[WALK_BONE][1]))
             for fr in src_frames]
    n = len(pairs)
    if n == count:
        return pairs
    out = []
    for i in range(count):
        t = i * (n - 1) / max(1, count - 1)
        i0 = int(math.floor(t)); i1 = min(n - 1, i0 + 1); a = t - i0
        p0, q0 = pairs[i0]; p1, q1 = pairs[i1]
        q1v, q2v = np.asarray(q0, float), np.asarray(q1, float)
        if q1v @ q2v < 0:
            q2v = -q2v
        q = (1 - a) * q1v + a * q2v
        nn = np.linalg.norm(q)
        q = q if nn < 1e-9 else q / nn
        out.append((tuple(p0[k] + (p1[k] - p0[k]) * a for k in range(3)),
                    tuple(q)))
    return out


# ==================================== universal atom-driven normalizer
# (contract, 2026-10-05)
# Absolute root profile -- every value is a function of STRIDE (hex size),
# zero model parameters:
#   idle(0) -> start(0 -> -S/2) -> move(-S/2 -> -3S/2) -> stop(-3S/2 -> -2S)
# Public channel: --atom (roles from the atom's own keys).  Pipeline
# channel: normalize_universal(roles dict).

ROOT_BASE = 0.0


def _prof_z_for(base):
    return {"start": (base, base - STRIDE / 2),
            "move": (base - STRIDE / 2, base - 1.5 * STRIDE),
            "stop": (base - 1.5 * STRIDE, base - 2.0 * STRIDE)}


def root_baseline(idle_frames):
    """World-z baseline of the transition family, from the idle clip.

    Stock idle is NOT at world 0 (81 idle+start+stop families: idle.f0
    median +0.0846, max +0.7307; start.f0 == idle.f0 in 81/81).  The b3
    profile (PROF_Z) is offset by this baseline so start/stop/move stitch
    to idle without a root jump; idle itself is never rewritten.
    """
    if not idle_frames or not idle_frames[0]:
        return 0.0
    fr = idle_frames[0]
    if len(fr) <= WALK_BONE:
        return 0.0
    try:
        w = _world_z(fr)
        b1 = fr[TURN_BONE][0][2]
        if not (math.isfinite(w) and math.isfinite(b1)):
            return 0.0
        return w - b1
    except Exception:
        return 0.0


def set_root_base(base):
    global ROOT_BASE, PROF_Z
    try:
        b = float(base)
        if not math.isfinite(b):
            b = 0.0
    except Exception:
        b = 0.0
    ROOT_BASE = b
    PROF_Z = _prof_z_for(ROOT_BASE)
    PROF_Z["rush"] = PROF_Z[RUSH_CONTRACT]
    return ROOT_BASE


PROF_Z = _prof_z_for(0.0)
# contract: rush carries the stop contract (same entry/exit anchors).
B2_Z["rush"] = B2_Z[RUSH_CONTRACT]
PROF_Z["rush"] = PROF_Z[RUSH_CONTRACT]
TURN_SIGN = (("lturn", -1), ("rturn", +1))
DEATH_DRIFT_MAX = 0.815      # KB stock max death travel (alchemist), contract


def set_spawnscale(s):
    """Re-derive every spawnscale-dependent constant.  Call once per run,
    before normalize_universal()/normalize_family().

    s == 1.0 (the default, and every unit without `main.spawnscale`) is a
    no-op, so existing callers and the GUI keep their behaviour.

    Only the *data-side* constants move.  TURN_DEG (an angle), INPLACE_FRAMES
    (frame counts), INPLACE_DEG and FROZEN_ROT_SUM are scale-invariant and
    deliberately left alone.  DEATH_DRIFT_MAX does scale:
    the death clip's rendered drift is drift_data * s, so the "corpse must not
    leave the cell" bound has to be divided the same way as STRIDE.

    contract / 6.8.5.
    """
    global STRIDE, SPAWN_SCALE, B2_Z, PROF_Z, DEATH_DRIFT_MAX
    s = float(s)
    if not (s > 0.0) or s != s or s in (float("inf"),):
        raise SystemExit(f"[err] spawnscale must be a positive float, got {s!r}")
    SPAWN_SCALE = s
    STRIDE = HEX_CELL / s
    B2_Z = {"start": 0.0, "move": STRIDE, "stop": 2 * STRIDE,
            "lturn": STRIDE, "rturn": STRIDE}
    # re-derive the profile at the CURRENT root baseline (the idle anchor)
    set_root_base(ROOT_BASE)
    # contract: rush = "the other stop" (same anchors); re-derived here for
    # the same reason as every other spawnscale-dependent constant.
    B2_Z["rush"] = B2_Z[RUSH_CONTRACT]
    PROF_Z["rush"] = PROF_Z[RUSH_CONTRACT]
    DEATH_DRIFT_MAX = 0.815 / s
    return STRIDE


def _pin_z(frames, z0, zN):
    """Keep the z-profile shape; pin bone3 endpoints to z0/zN.

    Near-flat profiles (|net| too small to rescale, e.g. legacy zero-net
    synths) get the endpoint delta ramped in linearly instead.
    """
    if len(frames) < 2:
        return
    cur0, curN = _b3z(frames[0]), _b3z(frames[-1])
    # Already on the contract -> touch nothing.  Rescaling by k = 1.0 and then
    # shifting by ~0 is NOT bit-exact, and the ~1 ulp drift crosses a float32
    # rounding boundary on a few frames of a 47 KB clip, so a second Fix pass
    # rewrote 3 bytes (measured 2026-10-18 on axthrowerthick_rush.bsa, which is
    # why accept_fix's idempotency assertion failed).  The tolerance is ~2 ulp
    # at these magnitudes: a value read back from a written BSA is float32, so
    # |cur - z| is <= ~1.2e-7 even when the contract is satisfied exactly.
    if abs(cur0 - z0) < 5e-7 and abs(curN - zN) < 5e-7:
        return
    if abs(curN - cur0) > 0.2 * abs(zN - z0):
        _rescale_net(frames, zN - z0)
        _shift(frames, z0 - _b3z(frames[0]))
    else:
        nf = len(frames)
        d0, dN = z0 - cur0, zN - curN
        for i, fr in enumerate(frames):
            t = i / (nf - 1)
            _set_b3z(fr, _b3z(fr) + d0 + (dN - d0) * t)


# ------------------------------------------------------ rush interior arc
# contract (2026-10-18).  `_pin_z` above only ever
# moves the ENDPOINTS: it keeps a source's own shape and, when the source is
# flat, ramps the delta in LINEARLY.  That linear ramp is right for nothing in
# the family -- start/stop are synthesized from move's gait with their own
# velocity profile (LOCO_V, contract) -- but a rush whose source is a
# ported attack (flat root) has no performance to keep, and a uniform glide
# over 102 frames reads as the model sliding after the swing is over.  The
# corpus says what the interior should be instead: a fast-early arc.
def _lane(fr):
    """The composed root lane the engine advances against: b2.z + b3.z.

    contract measures the contract in exactly this quantity; the walk bone
    alone is not enough, because some rigs carry the stride ladder in b2 while
    b3 stays flat (stock marauder: b3 flat, b2 spans 2.08).
    """
    return fr[STRIDE_BONE][0][2] + fr[WALK_BONE][0][2]


def lane_progress(frames):
    """The clip's own 0 -> 1 lane progress, or None when it has no slope."""
    if not frames or len(frames) < 2:
        return None
    v = np.array([_lane(fr) for fr in frames], dtype=float)
    if abs(v[-1] - v[0]) < 1e-3:
        return None
    return (v - v[0]) / (v[-1] - v[0])


def arc_strength(frames):
    """max |progress - t|: 0.0 is a straight ramp, large is an authored arc.

    Measured 2026-10-18 over the extracted stock corpus (probe
    %TEMP%\opencode\probes\rush_arc_composed.py): *_rush 33/35 >= 0.231
    (median 0.876; 2 flats), *_stop median 0.198, *_move median 0.010 /
    max 0.044.  contract pt 3.
    """
    p = lane_progress(frames)
    if p is None:
        return 0.0
    t = np.linspace(0.0, 1.0, len(p))
    return float(np.max(np.abs(p - t)))


def _resample_progress(progress, n):
    """Progress curve -> length `n`, monotone, ending exactly at 0 and 1."""
    s = np.clip(np.maximum.accumulate(np.asarray(progress, dtype=float)),
                0.0, 1.0)
    if len(s) == n:
        out = s.copy()
    else:
        out = np.interp(np.linspace(0.0, 1.0, n),
                        np.linspace(0.0, 1.0, len(s)), s)
    out[0], out[-1] = 0.0, 1.0
    return out


def rush_arc(n_frames, stop_frames=None):
    """The arc a straight/flat rush source is written with (contract).

    Preferred source is the unit's OWN stop clip -- the same rig, and the very
    deceleration the engine plays beside this clip -- so the rush copies an arc
    the unit already owns rather than a constant.  A stop that is itself
    straight/flat (or absent) falls back to the tool's own stop contract curve,
    LOCO_V["stop"] = 1.61 -> 0.18 integrated by _ramp_phase (contract).
    The unit's stop measured on the live Centaur slot is this same curve to
    < 1e-4 per frame, so both paths agree there.
    """
    if stop_frames is not None and arc_strength(stop_frames) >= RUSH_ARC_TOL:
        return _resample_progress(lane_progress(stop_frames), n_frames)
    return np.asarray(_ramp_phase(n_frames, *LOCO_V["stop"]), dtype=float)


def _reshape_lane(frames, z0, zN, shape):
    """Replace the walk bone's z with z0 + (zN - z0) * shape[i]."""
    for i, fr in enumerate(frames):
        s = float(shape[min(i, len(shape) - 1)])
        _set_b3z(fr, z0 + (zN - z0) * s)


def pin_rush(frames, z0, zN, stop_frames=None):
    """Pin a rush to its (= stop's) endpoints, arc-shaping a flat source.

    contract.  Returns True when the interior was
    rewritten with the stop arc, False when the source's own arc was kept (in
    which case this is byte for byte the old `_pin_z` path: 33/35 stock rushes
    and every rush already on the contract land here).
    """
    if len(frames) < 2 or arc_strength(frames) >= RUSH_ARC_TOL:
        _pin_z(frames, z0, zN)
        return False
    _reshape_lane(frames, z0, zN, rush_arc(len(frames), stop_frames))
    return True


# ------------------------------------------- rush stop-prepend (2026-12-16)
# The engine plays rush instead of stop; a missing/unplayable rush falls back
# to stop -> attack natively.  Never synthesize a rush.  An existing rush that
# is not self-contained (for example an attack copy with only the root
# re-pinned) gets the unit's stop clip prepended; the tail root stays at the
# stop end (rest).  Stock standalone rush clips already carry their own stop
# contract/performance and are left as authored.
RUSH_ATTACK_COPY_TOL = 1.0
RUSH_SEAM_ANGLE_TOL = 1.0
RUSH_SEAM_POS_TOL = 0.05


def _frame_pose_diff(fa, fb, skip=0):
    """(max quat angle deg, max position delta) over bones >= skip."""
    n = min(len(fa), len(fb))
    if n <= skip:
        return 0.0, 0.0
    max_ang = 0.0
    max_pos = 0.0
    for b in range(skip, n):
        qa, qb = fa[b][1], fb[b][1]
        na = math.sqrt(sum(x * x for x in qa))
        nb = math.sqrt(sum(x * x for x in qb))
        if na > 1e-12 and nb > 1e-12:
            d = abs(sum(x * y for x, y in zip(qa, qb))) / (na * nb)
            max_ang = max(max_ang,
                          math.degrees(2.0 * math.acos(
                              max(-1.0, min(1.0, d)))))
        pa, pb = fa[b][0], fb[b][0]
        max_pos = max(max_pos, max(abs(x - y) for x, y in zip(pa, pb)))
    return max_ang, max_pos


def _frames_close(fa, fb, skip=0, ang_tol=RUSH_SEAM_ANGLE_TOL,
                  pos_tol=RUSH_SEAM_POS_TOL):
    if len(fa) != len(fb):
        return False
    ang, pos = _frame_pose_diff(fa, fb, skip)
    return ang <= ang_tol and pos <= pos_tol


def rush_body_pose_diff(a, b, skip=4):
    """Max body rotation angle (deg) between two clips, root excluded."""
    if not a or not b:
        return 0.0
    mx = 0.0
    for i in range(min(len(a), len(b))):
        mx = max(mx, _frame_pose_diff(a[i], b[i], skip)[0])
    return mx


def rush_is_attack_copy(rush_frames, attack_frames):
    """True when rush copies the unit attack frame-for-frame (root excluded)."""
    if not rush_frames or not attack_frames:
        return False
    if len(rush_frames) != len(attack_frames):
        return False
    return rush_body_pose_diff(rush_frames, attack_frames) <= RUSH_ATTACK_COPY_TOL


def rush_root_matches_stop(rush_frames, stop_frames):
    if not rush_frames or not stop_frames:
        return False
    return (abs(_world_z(rush_frames[0]) - _world_z(stop_frames[0])) < 1e-2
            and abs(_world_z(rush_frames[-1]) - _world_z(stop_frames[-1])) < 1e-2)


def rush_has_self_stop(rush_frames, stop_frames=None, attack_frames=None,
                       move_frames=None, rush_path=None, move_paths=None):
    """Whether rush already contains its own stop/continuous charge.

    True for rush aliasing move (continuous charge) and for authored rushes
    that already satisfy the stop root contract and are not an attack copy.
    False for an attack-copy rush (even if its root was pinned to stop).
    """
    if not rush_frames:
        return False
    if rush_path:
        rn = _norm_path(rush_path)
        mps = move_paths if isinstance(move_paths, (list, tuple)) else (
            [move_paths] if move_paths else [])
        for mp in mps:
            if isinstance(mp, str) and mp and _norm_path(mp) == rn:
                return True
    if attack_frames is not None and rush_is_attack_copy(
            rush_frames, attack_frames):
        return False
    if stop_frames is not None and rush_root_matches_stop(
            rush_frames, stop_frames):
        return True
    return False


def prepend_stop_to_rush(stop_frames, rush_frames):
    """(frames, prepended_frames, seam_dedup) for a stop+rush composite.

    The seam duplicate frame (stop.fN vs rush.f0 body pose within tolerance)
    is collapsed by dropping stop's final frame and keeping rush's frame 0,
    whose root chain is overwritten to stop's final root (rest).  Every tail
    frame keeps its body but has the root chain held at stop's final root, so
    the composite never doubles the root displacement.  prepended_frames is
    the index shift of every old rush frame in the composite.
    """
    if not stop_frames or not rush_frames:
        return [list(fr) for fr in rush_frames], 0, False
    dup = _frames_close(stop_frames[-1], rush_frames[0], skip=BODY_BONE)
    base = [list(fr) for fr in (stop_frames[:-1] if dup else stop_frames)]
    end_root = stop_frames[-1]
    tail = []
    for fr in rush_frames:
        nf = list(fr)
        for b in (TURN_BONE, STRIDE_BONE, WALK_BONE):
            if b < len(nf) and b < len(end_root):
                nf[b] = end_root[b]
        tail.append(nf)
    return base + tail, len(base), dup


def detect_rush_prepend(rush_frames, stop_frames):
    """(tail_start, prepended_frames) if rush is a stop+tail composite else (0, 0).

    Exact prefix match with stop picks the tail start.  Used by event-frame
    syncing after a prepend has already been written to disk.
    """
    if not rush_frames or not stop_frames:
        return 0, 0
    if len(rush_frames) <= len(stop_frames):
        return 0, 0
    nst = len(stop_frames)
    k = 0
    limit = min(nst, len(rush_frames) - 1)
    while k < limit:
        ang, pos = _frame_pose_diff(rush_frames[k], stop_frames[k], 0)
        if ang <= 1e-3 and pos <= 1e-4:
            k += 1
        else:
            break
    if k == nst:
        return nst, nst
    if nst > 1 and k == nst - 1:
        ang, pos = _frame_pose_diff(rush_frames[k], stop_frames[k], 0)
        if ang <= RUSH_SEAM_ANGLE_TOL and pos <= RUSH_SEAM_POS_TOL:
            return k, k
    return 0, 0


# ------------------------------------------------------- root-chain resolution
# contract (2026-10-18).  The rule is documented
# with the lane constants at the top of this file; this is the implementation.
_TURN_ALIASES = ("rootdummy", "root_dummy", "rootdummy01")
_CHAIN_CACHE = {}


def _chain_stats(model):
    """Per-model rig facts, or None.  Keys:

    ``names`` / ``par`` / ``kids`` / ``roots``   the hierarchy (-1 = no parent)
    ``size[i]``   how many bones hang under bone i (subtree, itself included)
    ``cov[i]``    how many SKINNED VERTICES hang under bone i
    ``total``     total skinned vertex bindings in the mesh (0 = no mesh)
    ``n``         bone count
    ``mesh``      "ok" (coverage measured), "none" (the model has no mesh at
                  all -- nothing to leave behind) or "error" (a mesh exists but
                  the bindings could not be read; ``mesh_error`` says why).
                  ``total == 0`` alone conflates the last two, and the lane
                  policy treats a missing total as a pass (contract).

    ``cov`` is the measure that matters (contract): a lane's job is to
    move the MODEL, and bone count cannot answer that -- a ported rig can have
    a 136-bone branch that carries 88% of the skeleton and still leaves an
    11.9% limb standing (measured on the pre-repair Centaur).  Vertex lanes are
    per-group palette slots, so each group's ``bone_remap`` must be applied
    before the sum; indices are counted in INDEX units, not bytes.
    """
    if not model:
        return None
    _abs_m = os.path.abspath(model)
    try:
        _mst = os.stat(_abs_m)
        key = (os.path.normcase(_abs_m), _mst.st_mtime_ns, _mst.st_size)
    except OSError:
        key = (os.path.normcase(_abs_m), None, None)
    if key in _CHAIN_CACHE:
        return _CHAIN_CACHE[key]
    out = None
    try:
        from bms_reader import read_bms
        d = read_bms(model)
        sk = d["skeleton"]
        n = len(sk)
        names = [b[0] for b in sk]
        par = [int(b[1]) for b in sk]
        kids = [[] for _ in range(n)]
        for i, p in enumerate(par):
            if 0 <= p < n:
                kids[p].append(i)
        roots = [i for i, p in enumerate(par) if not (0 <= p < n)]
        size = [0] * n

        def _size(i):
            if not size[i]:
                size[i] = 1 + sum(_size(c) for c in kids[i])
            return size[i]

        for i in range(n):
            _size(i)
        bind = [0] * n
        total = 0
        # contract / audit F10 + G4/G5: "no coverage evidence" and
        # "coverage is 0" are different facts and must not collapse into
        # total == 0 -- _lane_ok treats a missing total as a vacuous PASS, so
        # a swallowed failure here used to silently upgrade a refusal into a
        # write.  "Has a mesh" is decided by `groups`, never by verts/indices
        # happening to be non-empty, and a referenced vertex that cannot be
        # read is a coverage hole, not something to skip silently.
        groups = d.get("groups") or []
        verts = d.get("verts") or []
        idx = d.get("indices") or []
        mesh, mesh_error = "none", None
        if groups and (not verts or not idx):
            mesh = "error"
            mesh_error = "mesh groups are present but the vertex/index block is empty"
        unread = 0
        try:
            if mesh != "error":
                for grp in groups:
                    remap = grp[6]
                    io, isz = grp[2], grp[3]
                    for vi in set(idx[io:io + isz]):
                        try:
                            lanes = verts[vi]["bones"]
                        except Exception:
                            unread += 1
                            continue
                        for slot in lanes:
                            if slot == 255 or slot >= len(remap):
                                continue
                            gb = remap[slot]
                            if 0 <= gb < n:
                                bind[gb] += 1
                                total += 1
                if unread:
                    mesh = "error"
                    mesh_error = ("%d referenced vertices could not be read"
                                  % unread)
                elif groups:
                    # a mesh exists but not one vertex bound to a bone: that
                    # is a data/remap failure, not a mesh-less rig
                    mesh = "ok" if total else "error"
                    if not total:
                        mesh_error = ("mesh present but no vertex is bound "
                                      "to a bone")
        except Exception as e:
            bind, total = [0] * n, 0
            mesh, mesh_error = "error", "%s: %s" % (type(e).__name__, e)
        cov = [0] * n
        for i in range(n):
            b = bind[i]
            if not b:
                continue
            j = i
            while 0 <= j < n:
                cov[j] += b
                j = par[j]
        out = {"names": names, "par": par, "kids": kids, "roots": roots,
               "size": size, "cov": cov, "total": total, "n": n,
               "mesh": mesh, "mesh_error": mesh_error}
    except Exception:
        out = None
    _CHAIN_CACHE[key] = out
    return out


# ------------------------------------------------- turn-slot evidence 6.4.8
# "This clip carries a stride" -- measured over seven corpora (contract):
# every non-KB turn clip sits at <= 0.039 (p90) and every KB/dow2 turn clip at
# exactly 1.800, so 0.25*STRIDE falls into a 46x gap.  It is a per-CLIP
# measurement, never an engine or slot rule: in the same corpus homm5 `move`
# carries 3.79 and KB `move_uni` carries 0.00.
TRAVEL_STRIDE_FRAC = 0.25


def clip_travel(frames):
    """Net travel of a clip along the KB root contract: ``|Δ(b2.z + b3.z)|``.

    This is the ENGINE's own quantity -- spec §5: ``visual = pos_base +
    R(facing)·L`` with ``L`` the composed root value -- so it is rotation
    invariant: a pivot about the root never counts as travel, and
    ``staticize()`` really brings it to 0 (measured: a staticized KB `lturn`
    reads 1.24 m in world space but 0.000 here).

    It answers exactly one question: **does this clip advance the body along
    the lane the engine consumes?**  It cannot answer "which slot was this
    performance meant for" -- that stays a human decision (contract).

    The lanes are the RESOLVED root chain, i.e. the same bones this tool
    writes, so the verdict always matches what the fix will actually do.
    """
    if not frames or len(frames) < 2:
        # one frame cannot express travel, and a 0.0 would read as "carries no
        # stride" -- the decision table would then report a performance the
        # clip never had (audit G2)
        return None
    try:
        travel = abs(_world_z(frames[-1]) - _world_z(frames[0]))
    except Exception:
        return None
    # NaN/inf: unmeasurable, not "no stride"
    return travel if math.isfinite(travel) else None


def turn_slot_notes(rep, key, travel, path, stride, inplace_slot):
    """Record the turn-slot evidence for one clip (contract).

    Warn-only on purpose (user ruling 2026-12-07): the slot defines what the
    engine consumes, the clip says what the source actually does, and when the
    two disagree the tool states the cost without rewriting the decision.
    A mismatch goes into ``rep["turn_slot"]`` (the GUI turns that into a
    message box) and into ``rep["warnings"]``.

    One row per FILE: ``lturn`` and ``rturn`` may legitimately declare the same
    clip, and two identical rows would only add noise to the message box.
    """
    if travel is None:
        rep["warnings"].append(
            f"{key}: turn-slot evidence unmeasurable ({os.path.basename(path)}) "
            f"- the clip has no frames or its root lanes are missing, so the "
            f"slot contract is applied blind (contract)")
        return None
    _abs = os.path.normcase(os.path.abspath(path))
    for _row in rep["turn_slot"]:
        if os.path.normcase(os.path.abspath(_row.get("file") or "")) == _abs:
            return None
    carries = travel >= TRAVEL_STRIDE_FRAC * stride
    if inplace_slot:
        if not carries:
            return None
        action = "stride-removed"
        msg = (f"{key}: source carries a stride (travel {travel:.3f} >= "
               f"{TRAVEL_STRIDE_FRAC * stride:.3f}) - the in-place family "
               f"would remove it with staticize (contract)")
    else:
        if carries:
            return None
        action = "stride-added"
        msg = (f"{key}: source carries NO stride (travel {travel:.3f} < "
               f"{TRAVEL_STRIDE_FRAC * stride:.3f}) - the KB turn contract "
               f"would add one the source never had; foot-slide risk "
               f"(contract)")
    rep["turn_slot"].append({"key": key, "file": path,
                             "travel": round(travel, 4), "carries": carries,
                             "action": action})
    rep["warnings"].append(msg)
    return action


# How much of the model a lane must move.  Two bars, deliberately different
# (contract, measured over the 95 models the sessions reference):
#   * the DECLARED lanes (1/2/3) are existing behaviour: they must move the
#     MAJORITY of the model, and a rig that fails even that is not normalised
#     at all.  84/95 models sit at >=95% and stay byte-identical;
#   * a chain the tool PICKS must carry nearly the whole model: writing a lane
#     that leaves a limb behind is a NEW artifact, not a fix, so the tool
#     refuses and the remedy is a rig repair.
MESH_DECLARED = 0.5
MESH_RESOLVED = 0.9


def _lane_ok(i, st, mesh_min):
    """A lane bone must dominate the skeleton AND carry the mesh."""
    if not (0 <= i < st["n"]):
        return False
    if st["size"][i] < 0.5 * st["n"]:
        return False
    if st.get("mesh") == "error":
        # contract / audit F10: without usable coverage evidence no lane
        # can be certified -- a missing total used to read as "carries nothing,
        # so nobody is left behind", which silently upgraded the refusal
        return False
    tot = st["total"]
    return (not tot) or (st["cov"][i] >= mesh_min * tot)


def _usable_chain(t, s, w, st, mesh_min=MESH_DECLARED):
    """(t, s, w) is a body chain: strict parent-child + bone and mesh cover."""
    if len({t, s, w}) != 3:
        return False
    if not (_lane_ok(t, st, mesh_min) and _lane_ok(s, st, mesh_min)
            and _lane_ok(w, st, mesh_min)):
        return False
    return st["par"][s] == t and st["par"][w] == s


def lane_mesh_coverage(model, chain):
    """Fraction of the model's skinned vertices under `chain`'s curve bone."""
    st = _chain_stats(model)
    if st is None or not st["total"] or not chain:
        return None
    if st.get("mesh") != "ok":
        # a partial/unreadable mesh has no honest coverage number (audit G5)
        return None
    return st["cov"][chain[2]] / float(st["total"])


def lane_report(model):
    """What the rig looks like, for the report.  None when unreadable.

    ``declared_cov`` is the number the three-tier policy turns on: >=90% is
    normal, 50-90% is written with a warning (parts of the model will lag),
    <50% is refused with the rig-repair remedy (contract).
    """
    st = _chain_stats(model)
    if st is None:
        return None
    tot = st["total"]
    n = st["n"]

    def _cov(b):
        if not tot or not (0 <= b < n):
            return None
        return st["cov"][b] / float(tot)

    best, best_cov = None, None
    if tot:
        for b in range(n):
            c = st["cov"][b] / float(tot)
            if best_cov is None or c > best_cov:
                best, best_cov = b, c
    return {"n": n, "bones_below_scene_root":
            len(st["kids"][st["roots"][0]]) if st["roots"] else 0,
            "declared": (1, 2, 3),
            "declared_cov": (_cov(3) if st.get("mesh") == "ok" else None),
            "best": best, "best_cov": best_cov,
            # contract / audit F10: why a coverage number is missing
            "mesh": st.get("mesh"), "mesh_error": st.get("mesh_error")}


def resolve_root_chain(model):
    """((turn, stride, curve), source) -- or (None, reason) to REFUSE.

    contract + 6.7.1.0.5.  Never guesses an index.  Three outcomes:

    * the DECLARED lanes 1/2/3 are a body chain that moves the majority of the
      model  -> ``((1,2,3), "default")``, and every caller behaves exactly as
      before (84 of the 95 models the sessions reference);
    * they are not -> the name tier, then the structure tier, each required to
      carry >=90% of the model's skinned vertices;
    * neither -> REFUSE, and say what was measured, because the remaining
      remedy is a rig repair, not a best-effort lane.
    """
    st = _chain_stats(model)
    if st is None:
        return None, "model skeleton unreadable"
    if st["n"] < 4:
        return None, ("%d bones -- not a rig, there is no lane to write"
                      % st["n"])
    if st.get("mesh") == "error":
        # contract / audit F10: no coverage evidence.  Keep the DECLARED
        # lanes (refusing to normalize a unit would be a regression) but never
        # PICK a chain: a lane chosen without evidence can leave a limb behind.
        return (1, 2, 3), "unverifiable-mesh"
    # The DECLARED lanes are the literal 1/2/3, never the module globals: a
    # previous call may have rebound them, and "declared" means the KB/generator
    # contract, so this check must stay recomputable and idempotent.
    if _usable_chain(1, 2, 3, st, MESH_DECLARED):
        return (1, 2, 3), "default"
    names, kids, roots = st["names"], st["kids"], st["roots"]
    # --- tier 2: canonical names; the CHAIN validates, the name disambiguates
    for t, nm in enumerate(names):
        if t in roots or nm.strip().lower() not in _TURN_ALIASES:
            continue
        if len(kids[t]) != 1:
            continue
        s = kids[t][0]
        if len(kids[s]) != 1:
            continue
        w = kids[s][0]
        if _usable_chain(t, s, w, st, MESH_RESOLVED):
            return (t, s, w), "name"
    # --- tier 3: structure -- heaviest-child chain from the scene root -----
    root = roots[0] if roots else 0
    if kids[root]:
        order = sorted(kids[root], key=lambda c: st["size"][c], reverse=True)
        top = order[0]
        second = st["size"][order[1]] if len(order) > 1 else 0
        # a second comparable chain means the answer is ambiguous (rider/mount
        # rigs: unit_ork_scout is 54% / 44%) -> refuse rather than pick one
        if st["size"][top] >= 0.5 * st["n"] and second < 0.25 * st["n"]:
            chain, ok = [top], True
            for _ in range(2):
                cur = chain[-1]
                if len(kids[cur]) != 1:
                    ok = False
                    break
                nxt = kids[cur][0]
                if st["size"][nxt] < 0.9 * st["size"][cur]:
                    ok = False
                    break
                chain.append(nxt)
            if ok and _usable_chain(chain[0], chain[1], chain[2], st,
                                    MESH_RESOLVED):
                return (chain[0], chain[1], chain[2]), "hierarchy"
    # --- refuse, with the measurements that justify it ---------------------
    tot = st["total"]

    def _pct(b):
        return (100.0 * st["cov"][b] / tot) if tot and 0 <= b < st["n"] else 0.0

    branches = sorted(kids[root] or [], key=lambda c: st["cov"][c],
                      reverse=True)[:4]
    detail = ", ".join("b%d(%s) %.1f%%" % (b, names[b], _pct(b))
                       for b in branches) or "(none)"
    # the scene root itself always carries 100%, but it is the PARENT of the
    # lane space, not a lane: only bones below it are candidates
    below = [b for b in range(st["n"]) if b not in roots]
    best_b = max(below, key=lambda b: st["cov"][b]) if below else None
    return None, (
        "no TURN/STRIDE/CURVE chain below the scene root carries the model: "
        "its branches are %s; "
        "the declared lane b1/b2/b3 covers %.1f%% of the skinned vertices and "
        "the best bone below the scene root, b%s, covers %.1f%% (the scene "
        "root b%s covers 100%% but is not a lane). A lane that leaves part of "
        "the mesh behind is not written -- repair the rig to the KB root "
        "contract (rootdummy -> dummy01 -> bip01 with the body attached under "
        "the third dummy) and re-run (contract)"
        % (detail, _pct(3), best_b,
           _pct(best_b) if best_b is not None else 0.0,
           root))


def set_root_chain(chain, source="default"):
    """Rebind the three lane globals for one run (contract).

    Like set_spawnscale(), this is per-run state: every gate and writer reads
    the globals at CALL time, so passing (1, 2, 3) restores the legacy
    behaviour for the next caller.
    """
    global TURN_BONE, STRIDE_BONE, WALK_BONE, ROOT_CHAIN_SOURCE
    TURN_BONE, STRIDE_BONE, WALK_BONE = chain
    ROOT_CHAIN_SOURCE = source
    return chain


def set_root_chain_for_model(model):
    """Resolve + rebind the root chain for `model`.

    Returns ``((turn, stride, curve), source)``, or ``(None, reason)`` when the
    rewrite must be REFUSED.  ``source`` is "default" (declared lanes are a
    body chain), "name", "hierarchy", "unverifiable" (no readable .bma --
    the declared lanes are kept, because refusing to normalize a unit whose
    model is still packed in a .kfs would be a regression, not a fix) or
    "unverifiable-mesh" (the mesh bindings could not be read, so no chain can
    be certified -- same principle, contract / audit F10).
    """
    # Also rebind the BOX_MODEL: a NEW v2.2 clip needs the same .bma to compute
    # its anim boxes, and the GUI resolves the model here once instead of
    # threading it through every writer (spec doc
    # "normalizer 写盘决策").  Set it BEFORE the usability test so a declared
    # but missing .bma still produces a message that names it.
    set_box_model(model)
    if not model or not os.path.exists(model) or _chain_stats(model) is None:
        set_root_chain((1, 2, 3), "default")
        return (1, 2, 3), "unverifiable"
    chain, src = resolve_root_chain(model)
    if chain is None:
        set_root_chain((1, 2, 3), "default")
        return None, src
    set_root_chain(chain, src)
    return chain, src


def set_root_chain_for_atom(atom_path):
    """Same, taking the model from the atom's own `main{}` block."""
    model = None
    try:
        model, _roles = _roles_from_atom(atom_path)
    except Exception:
        model = None
    return set_root_chain_for_model(model)


def root_chain_write_check(targets, model, stride):
    """[(gate_name, ok, detail)] -- does the WRITE actually move the MODEL?

    contract.  Reads the written files back and measures the world-z
    travel of a BODY bone by FK, against the contract value.  Needed because
    every structural gate goes through _b3z()/_composed(), i.e. it reads the
    very bone the run just wrote -- which is how a rig whose lanes are not body
    ancestors shipped with "0 FAIL" while nothing in the model moved.
    """
    st = _chain_stats(model) if model else None
    if st is None:
        return []
    par = st["par"]
    probe = body_probe_bone(model, WALK_BONE)
    if probe is None:
        return []
    out = []
    for key, path in sorted(targets.items()):
        exp = stride / 2.0 if key in ("start", "stop") else stride
        try:
            _h, fr = read_bsa(path)
        except Exception as exc:
            out.append(("%s root displacement" % key, False,
                        "cannot read back %s: %s"
                        % (os.path.basename(str(path)), exc)))
            continue
        got = abs(world_net_z(fr, probe, par))
        out.append(("%s root displacement" % key, got >= 0.25 * exp,
                    "body bone b%d travels %.3f world-z, contract %.3f"
                    % (probe, got, exp)))
    return out


def body_probe_bone(model, curve):
    """A BODY bone below the chain, for the world-space check.

    The check must read a bone the tool did NOT write -- otherwise it repeats
    the self-referential mistake of contract (`_b3z` reads the very bone
    it just wrote).  The heaviest child one level below `curve` is the body's
    own root (Centaur b24, amelie b4).
    """
    st = _chain_stats(model)
    if st is None or not (0 <= curve < st["n"]):
        return None
    kids = st["kids"]
    if not kids[curve]:
        return curve
    # prefer the child that carries MESH, then the heaviest subtree: the probe
    # has to be a bone of the model, or the measurement proves nothing
    return max(kids[curve], key=lambda c: (st["cov"][c], st["size"][c]))


def world_net_z(frames, bone, par):
    """Net world-z of `bone` across the clip, by FK.  q = (x, y, z, w)."""
    if not frames or bone is None or not (0 <= bone < len(par)):
        return 0.0
    n = len(par)

    def at(fr):
        wp = [None] * n
        wq = [None] * n
        for i in range(n):
            lp, lq = fr[i]
            p = par[i]
            if p < 0 or p >= n:
                wp[i], wq[i] = tuple(lp), tuple(lq)
            else:
                wq[i] = _qmul(wq[p], lq)
                wp[i] = tuple(a + b for a, b in zip(wp[p], _qrot(wq[p], lp)))
        return wp[bone]

    return at(frames[-1])[2] - at(frames[0])[2]


def _yaw_deg(q):
    return math.degrees(2.0 * math.atan2(q[1], q[3]))


def _yaw_ok(own, deg, tol=5.0):
    """Is ``own`` the same ORIENTATION as ``deg`` (mod 360)?

    ``_yaw_deg`` returns 2*atan2(y, w), i.e. (-360, 360), so the same rotation
    reads +240 or -120 depending on which cover of the quaternion pair the
    author happened to write.  Stock data does both: clown_2contra ends at
    +240 for a -120 contract angle.  The old ``abs(own - deg) > 5`` test
    therefore called a correct stock clip broken and rebuilt it -- re-timing
    it (21 -> 41 frames) AND flipping the turn from a 240 deg sweep to a
    120 deg one.  Compare on the circle instead.
    """
    d = abs((own - deg + 180.0) % 360.0 - 180.0)
    return d <= tol


def _turn_ramp_bone(frames, deg):
    """Root-chain bone that already carries this clip's OWN turn ramp.

    Returns the bone index (2 or 3) when a root-chain bone other than
    TURN_BONE ramps to the contract orientation, else None.

    Why this exists (contract): stock data comes in two authoring
    conventions -- the Crossworlds fixtures put the in-place yaw on
    ``rootdummy`` (index 1, = TURN_BONE), while a large legacy lineage
    (``animation/``, 687 units / 72 with clock) puts the very same ramp on
    ``dummy01`` (index 2).  ``rootdummy`` and ``dummy01`` have identity bind
    rotation, zero translation and dummy01 is rootdummy's ONLY child
    (measured on models/archer.bma and atoms/neutral/clown/clown.bma), so the
    two placements sweep the identical subtree -- but they COMPOSE: writing a
    second ramp on TURN_BONE on top of an existing one would turn the body
    twice.  So a clip that already ramps elsewhere is reported, never
    double-ramped.
    """
    if not frames:
        return None
    for b in (STRIDE_BONE, WALK_BONE):
        ys = [_yaw_deg(fr[b][1]) for fr in frames]
        for i in range(1, len(ys)):                 # unwrap
            while ys[i] - ys[i - 1] > 180.0:
                ys[i] -= 360.0
            while ys[i] - ys[i - 1] < -180.0:
                ys[i] += 360.0
        if not _yaw_ok(ys[-1], deg):
            continue
        sgn = 1.0 if ys[-1] > ys[0] else -1.0
        step = [sgn * (ys[i + 1] - ys[i]) for i in range(len(ys) - 1)]
        if step and min(step) >= -2.0:              # monotone = a ramp, not sway
            return b
    return None


def _composed(fr):
    """Root value of one frame: bone2 z + bone3 z."""
    return fr[STRIDE_BONE][0][2] + fr[WALK_BONE][0][2]


def _bone_lengths(fr):
    """Per-slot |local translation| of one frame (contract).

    A bone's local translation is the rig's own offset -- its length -- while
    the pose lives in the quaternion, so this vector is the pose-blind scale
    fingerprint of a clip.
    """
    out = []
    for bone in fr:
        p = bone[0]
        out.append(math.sqrt(p[0] * p[0] + p[1] * p[1] + p[2] * p[2]))
    return out


def _scale_stat(ref_frames, cur_frames):
    """(median, uniform, slots) of cur/ref bone-length ratios, or None.

    Only slots >= 4 (the root chain is rewritten by this tool and carries no
    rig length) where BOTH clips have a non-zero translation are comparable.
    ``uniform`` = fraction of those slots whose ratio sits within
    SCALE_SCALE_TOL of the median: a clip authored in a different unit scale
    scales EVERY bone by the same factor, whereas a different pose moves only
    some of them (contract, measured).
    """
    if not ref_frames or not cur_frames:
        return None
    ref, cur = _bone_lengths(ref_frames[0]), _bone_lengths(cur_frames[0])
    n = min(len(ref), len(cur))
    idx = [i for i in range(4, n)
           if ref[i] > SCALE_EPS and cur[i] > SCALE_EPS]
    if len(idx) < SCALE_MIN_SLOTS:
        # frame 0 can be a bind-like frame with no translations; one retry on
        # the last frame is enough, and failing both means "not measurable".
        ref, cur = _bone_lengths(ref_frames[-1]), _bone_lengths(cur_frames[-1])
        idx = [i for i in range(4, n)
               if ref[i] > SCALE_EPS and cur[i] > SCALE_EPS]
        if len(idx) < SCALE_MIN_SLOTS:
            return None
    r = sorted(cur[i] / ref[i] for i in idx)
    med = r[len(r) // 2] if len(r) % 2 else 0.5 * (r[len(r) // 2 - 1] +
                                                 r[len(r) // 2])
    if med <= 0.0:
        return None
    unif = sum(1 for x in r
               if abs(x - med) <= SCALE_SCALE_TOL * med) / float(len(r))
    return med, unif, len(idx)


def scale_guard(clips):
    """Report clips whose skeleton scale disagrees with their own family.

    ``clips``: {family_key: frames}.  Returns
    ``(ref_key, [{"key", "ref", "ratio", "uniform", "slots"}, ...])``.

    REPORT ONLY -- it never rescales anything and never blocks a write
    (contract): the correct unit scale is a property of the unit, not of the
    clip, so the tool cannot derive it.  Comparing is only meaningful between
    the SAME RIG, hence a bone-count mismatch disqualifies a pair silently.
    """
    ref_key = None
    for k in SCALE_REF_KEYS:
        if k in clips and clips[k]:
            ref_key = k
            break
    out = []
    if ref_key is None:
        return None, out
    ref = clips[ref_key]
    ref_n = len(ref[0]) if ref and ref[0] else 0
    for k in sorted(clips):
        if k == ref_key or not clips[k] or not clips[k][0]:
            continue
        if len(clips[k][0]) != ref_n:          # different rig: not comparable
            continue
        st = _scale_stat(ref, clips[k])
        if st is None:
            continue
        ratio, uniform, slots = st
        if uniform < SCALE_UNIFORM_MIN or abs(ratio - 1.0) <= SCALE_TOL:
            continue
        out.append({"key": k, "ref": ref_key, "ratio": round(ratio, 4),
                    "uniform": round(uniform, 3), "slots": slots})
    return ref_key, out


def scale_guard_warnings(ref_key, suspects):
    """The report lines for :func:`scale_guard` (text channels + GUI log)."""
    return ["%s: skeleton scale %.4fx the unit's %s (uniform over %d slots) - "
            "source rig scale mismatch? left as-is (contract)"
            % (s["key"], s["ratio"], s["ref"], s["slots"])
            for s in suspects]


def inplace_root_guard(clips):
    """Consensus root baseline of the IN-PLACE family (contract).

    ``clips``: {family_key: frames}; only INPLACE keys are looked at.  Returns
    ``(ref, {key: own}, [{"key", "own", "ref", "delta"}, ...])``.

    The in-place contract is "root chain carries NO travel" (contract) -- the
    ABSOLUTE value is the unit's own root offset and is rendered
    (``visual = pos_base + R(facing) * L``), so a member at a different
    baseline JUMPS the unit by that difference at every turn boundary.  The
    reported case: clock/contra pinned to -0.9000 (the ladder start of the
    source they were ported from) while the rest of the family sits at 0.0000,
    i.e. a half-cell teleport in game.

    The reference is the family's OWN median, never the idle: measured
    2026-10-19 over the stock corpora, 5 units keep five in-place members at a
    value the idle does not share (atoms/human/horsevalkyrie: members +0.5288,
    idle -0.0955), so an idle-anchored rule would rewrite authored data.  The
    same measurement gives the tolerance: the within-unit spread is 0.0000 from
    p1 to p95, p99 = 0.0139 and the worst unit is 0.0844 (animation/elf), so
    ROOT_NG_TOL = 0.20 leaves a 2.4x margin while the reported defect is 0.9000.
    """
    vals = {}
    for k in INPLACE:
        f = clips.get(k)
        if f:
            vals[k] = _world_z(f[0])
    if len(vals) < 3:
        return None, vals, []
    ordered = sorted(vals.values())
    mid = len(ordered) // 2
    ref = ordered[mid] if len(ordered) % 2 else \
        0.5 * (ordered[mid - 1] + ordered[mid])
    shifted = [{"key": k, "own": round(v, 4), "ref": round(ref, 4),
                "delta": round(ref - v, 4)}
               for k, v in sorted(vals.items()) if abs(v - ref) > ROOT_NG_TOL]
    return ref, vals, shifted


def shift_root_z(frames, delta):
    """Rigid z shift of bone3: the in-place baseline correction (contract).

    Only bone3.z moves.  bone2.z stays at the 6.4.1 contract value, b1/b3's x/y
    are the rig's own posture (contract rule 10) and every quaternion is
    untouched -- so the author's own curve shape and the turn ramp survive
    verbatim; only the baseline the whole clip is drawn around changes.
    """
    for fr in frames:
        p = list(fr[WALK_BONE][0])
        p[2] += delta
        fr[WALK_BONE] = (tuple(p), fr[WALK_BONE][1])


def inplace_root_warnings(shifted, applied):
    """The report lines for :func:`inplace_root_guard` (text + GUI log)."""
    verb = "shifted" if applied else "would shift"
    return ["%s: root baseline %+.4f vs the family's %+.4f - %s (contract)"
            % (s["key"], s["own"], s["ref"], verb) for s in shifted]


def _declared_synth_prefix(roles):
    """The ``<prefix>`` in any declared ``<prefix>_synth_<role>.bsa``, or None.

    The atom is the address: a declared synth name already carries the unit
    prefix, so the generated file can land where the atom points without
    inventing a name from the directory (which made every unit in one folder
    write the same ``animation_synth_*.bsa``).
    """
    for val in roles.values():
        vals = val if isinstance(val, (list, tuple)) else [val]
        for p in vals:
            if not p:
                continue
            m = re.match(r"(.+?)_synth_", os.path.basename(str(p)), re.I)
            if m:
                return m.group(1)
    return None


def normalize_universal(roles, synth_prefix=None, fix=True,
                        death_analyzer=None, model=None, synth_frames=None,
                        idle_bridge=True, gen_flight=False,
                        gen_boxes=False, align_flight_y=False,
                        force_move_uni=False, rebuild_seams=False,
                        allow_idle_move=False, rush_no_stop=False,
                        fix_existing=True, fill_missing=None,
                        uni_plan=None, uni_engage=True,
                        allow_no_move_fix=False,
                        handle_flight=True,
                        collect_plan=False, write_fix=True):
    """Zero-model-parameter locomotion normalizer (contract).

    roles: {"move": [paths..] (primary first), optional "idle", "start",
            "stop", "lturn", "rturn", any INPLACE key: path}.  Paths may
            be absent -- missing members are synthesized when fix=True.
    synth_prefix: prefix for generated clip names.  Default: the
            declared ``<prefix>_synth_<role>`` prefix, else the move
            dir name.  Atom-declared paths are used directly (2026-12-14).
    synth_frames: explicit frame count for a synthesized start/stop, or None
            to derive it from the move clip (contract -- a fixed count only
            keeps the seam rate continuous at one particular move length).
    idle_bridge: opt-in body bridge for the synthesized start/stop
            (contract, 2026-12-06): start.f0 reads as idle.fN and
            stop.fN hands idle.f0 back, so the engine's hard cut has no body
            teleport.  Also re-synthesizes start/stop whose path basename is
            this tool's own <prefix>_synth_<role>.bsa, which makes the fix
            reach already-deployed families and keeps the run idempotent.
    fix=False: check-only -- gates evaluated on the files as found,
            nothing written, nothing synthesized.
    gen_flight: with fix=True, synthesize a DECLARED-BUT-ABSENT flight /
            takeoff / descent / ld-rdivert / waft from the unit's own flight
            loop (waft = 3 copies, the engine's fallback; the height / yaw lane
            is written by the tool).  contract contract.txt C11.
    death_analyzer: optional fn(model_bma, death_bsa, respawn_bsa|None)
            -> {"drift": f, "drift_after": f, ...} (fix mode only).
    Returns {"normalized": [], "generated": [], "warnings": [],
             "content_warnings": [], "gates": [(name, ok, detail)],
             "scale_ref": key|None, "scale_suspect": [ {key, ref, ratio,
             uniform, slots} ], "inplace_root": {ref, members, shifted},
             "turn_slot": [ {key, file, travel, carries, action} ],
             "zero_travel_moves": [paths..], "ok": bool}.
             `ok` reflects
             structural gates only; quat/NaN issues are source-data content
             warnings.  `zero_travel_moves` lists every declared `move` that
             exists but nets ~0 world travel -- the drift-free map variant
             wired under a combat move name (contract).  The GUI reads it to
             suggest a rename; this module only records it.  `scale_suspect`
             lists clips whose skeleton scale disagrees with the rest of the
             family -- a source rig scale mismatch, REPORTED and never rescaled
             (contract); it is not a gate.  `inplace_root` is the in-place
             family's root-baseline judgement: a member further than
             ROOT_NG_TOL from the family's own median is shifted onto it in fix
             mode (the half-cell turn-boundary teleport, contract), and a
             check run only reports it.
    """
    
    set_box_model(model)
    set_gen_boxes(gen_boxes)
    rep = {"normalized": [], "generated": [], "warnings": [],
           "content_warnings": [], "gates": [], "zero_travel_moves": [],
           "unsupported_moves": [], "shared_paths": [], "idle_seams": None,
           "idle_move": None,
           
           "scale_ref": None, "scale_suspect": [],
           
           "inplace_root": None,
           
           "turn_slot": [],
           "ok": True}
    warn = rep["warnings"].append

    def gate(name, ok, detail=""):
        rep["gates"].append((name, bool(ok), detail))
        if not ok:
            rep["ok"] = False

    if fill_missing is None:
        fill_missing = True
    _plan_on = bool(collect_plan)
    _plan_items = []
    _plan_refused = []
    _plan_meta = {"uni_move_note": "", "uni_move_note_i18n": None,
                  "move_invalid": None, "move_from_uni": None,
                  "move_from_uni_net": None, "valid_moves": 0,
                  "inplace_shifts": []}
    _member_write = {}

    def _plan_add(key, role, path, action, exists, why, **extra):
        if not _plan_on:
            return None
        rec = {"key": key, "role": role, "path": path,
               "action": action, "exists": bool(exists), "why": why}
        rec.update(extra)
        _plan_items.append(rec)
        return rec

    def _plan_refuse(role, path, reason, i18n=None):
        if not _plan_on:
            return
        row = {"path": path, "role": role, "reason": reason}
        if i18n:
            row["reason_i18n"] = i18n
        _plan_refused.append(row)

    def _refuse_recipe(role, path, detail):
        _plan_refuse(role, path, detail,
                     {"key": "plan_refuse_recipe",
                      "params": {"detail": detail}})

    def _refuse_unreadable(role, path):
        _plan_refuse(role, path, "unreadable BSA",
                     {"key": "plan_refuse_unreadable", "params": {}})

    def _plan_find(key):
        for _r in reversed(_plan_items):
            if _r.get("key") == key:
                return _r
        return None

    if _plan_on:
        rep["_plan_build"] = {"items": _plan_items,
                              "refused": _plan_refused,
                              "meta": _plan_meta}

    def _plan_commit():
        if not _plan_on:
            return
        rep["_plan"] = {"items": _plan_items, "refused": _plan_refused}
        rep["_plan"].update(_plan_meta)
        rep.pop("_plan_build", None)

    
    
    
    
    
    
    
    
    
    
    
    
    
    chain_par = None
    root_chain_replaced = False
    if model:
        _chain, _src = set_root_chain_for_model(model)
        if _chain is None:
            gate("root chain", False, _src)
            warn("root chain unresolvable (%s): root-chain rewrite refused, "
                 "nothing written (contract)" % _src)
            
            
            
            _finalize(rep, {}, fix, model)
            _plan_commit()
            return rep
    else:
        _chain, _src = (TURN_BONE, STRIDE_BONE, WALK_BONE), ROOT_CHAIN_SOURCE
    root_chain_replaced = _src in ("name", "hierarchy")
    if root_chain_replaced:
        warn("root chain resolved from the RIG (%s): turn/stride/curve = "
             "b%d/b%d/b%d, not the declared 1/2/3 (contract)"
             % (_src, _chain[0], _chain[1], _chain[2]))
        _st = _chain_stats(model) if model else None
        chain_par = _st["par"] if _st else None
    elif _src in ("unverifiable", "unverifiable-mesh"):
        warn("root chain unverified (%s): the declared 1/2/3 lanes are used, "
             "nothing is resolved"
             % ("mesh unreadable" if _src.endswith("-mesh")
                else "model not readable"))

    
    _ip_b = roles.get("idle")
    if isinstance(_ip_b, list):
        _ip_b = _ip_b[0] if _ip_b else None
    _idle_pre = None
    if isinstance(_ip_b, str) and _ip_b and os.path.exists(_ip_b):
        try:
            _idle_pre = _load(_ip_b)[1]
        except Exception:
            _idle_pre = None
    set_root_base(root_baseline(_idle_pre))

    
    
    
    
    _shared_conflicts, _twofold_alias = _shared_path_conflicts(roles)
    for _pk, _ks in _shared_conflicts.items():
        rep["shared_paths"].append({"path": _pk, "roles": _ks})
        warn(f"shared path: {os.path.basename(_pk)} used by "
             f"{'+'.join(_ks)} - refused; rewire the atom roles")
        gate(f"shared path: {'+'.join(_ks)}", False,
             os.path.basename(_pk))
    for _tk in sorted(_twofold_alias):
        _tp = roles.get(_tk)
        if isinstance(_tp, list):
            _tp = _tp[0] if _tp else None
        warn(f"{_tk}: shares {os.path.basename(str(_tp or ''))} via /twofold "
             f"(stock wiring) - left alone")
    if _plan_on:
        def _role_decl_path(_rk, _pk):
            if _rk in ("move", "rush", "action"):
                for _rpth in (roles.get(_rk) or []):
                    if isinstance(_rpth, str) and _norm_path(_rpth) == _pk:
                        return _rpth
                return _pk
            _rv = roles.get(_rk)
            if isinstance(_rv, list):
                _rv = _rv[0] if _rv else None
            return _rv if isinstance(_rv, str) else _pk
        _plan_shared_managed = set(
            ("move", "idle", "attack", "start", "stop", "rush", "action",
             "lturn", "rturn") + tuple(INPLACE) + tuple(FLIGHT))
        for _pk, _ks in sorted(_shared_conflicts.items()):
            _roles_s = "+".join(_ks)
            for _k in _ks:
                if _k not in _plan_shared_managed:
                    continue
                _plan_refuse(
                    _k, _role_decl_path(_k, _pk),
                    "two roles share one file (%s) -- a human must rewire "
                    "the atom; this tool never edits it and will not pick a "
                    "winner" % _roles_s,
                    {"key": "plan_refuse_shared_file",
                     "params": {"roles": _roles_s}})

    def _is_shared(p):
        return isinstance(p, str) and _norm_path(p) in _shared_conflicts

    members = {}             
    claimed = {}             
    missing = []
    
    
    
    for _rp in (roles.get("action") or []):
        if isinstance(_rp, str) and _rp:
            claimed.setdefault(_norm_path(_rp), "action")
    if isinstance(roles.get("attack"), str) and roles.get("attack"):
        claimed.setdefault(_norm_path(roles.get("attack")), "attack")

    def claim(key, path):
        """True if `key` may rewrite `path`; False -> caller synthesizes."""
        _kp = _norm_path(path)
        prev = claimed.get(_kp)
        if prev is None:
            claimed[_kp] = key
            return True
        if prev == key:
            return True
        warn(f"{key}: {os.path.basename(path)} already claimed by {prev}; "
             f"synthesizing a separate clip instead (REWIRE the atom role)")
        return False

    
    move_keys = []
    _uni_target = None
    _uni_src = None
    _uni_frames = None
    _uni_hdr = None
    _uni_note = ""
    _uni_note_i18n = None
    if uni_plan and uni_plan.get("ok") and uni_plan.get("action") == "backfill":
        _ut = uni_plan.get("atom_move")
        if _ut and not os.path.isfile(_ut):
            _us = uni_plan.get("uni")
            _uname = os.path.basename(_us or "?")
            if uni_engage:
                try:
                    _uh, _uf, _unet = build_move_from_uni(
                        _us, force_move=True)
                except ValueError as _ue:
                    _uni_note = " (%s: %s)" % (_uname, _ue)
                    _uni_note_i18n = {"key": "plan_refuse_uni_bad",
                                      "params": {"uni": _uname,
                                                 "err": str(_ue)}}
                else:
                    _uni_target = _ut
                    _uni_src = _us
                    _uni_frames = _uf
                    _uni_hdr = _uh
                    _plan_meta["move_from_uni"] = _us
                    _plan_meta["move_from_uni_net"] = _unet
            else:
                _uni_note = (" (a move_uni is available: %s -- tick the "
                             "uni channel option to rebuild the move from it)"
                             % _uname)
                _uni_note_i18n = {"key": "plan_refuse_uni_available",
                                  "params": {"uni": _uname,
                                             "opt": "@uni_opt_short"}}
    _plan_meta["uni_move_note"] = _uni_note
    _plan_meta["uni_move_note_i18n"] = _uni_note_i18n
    for p in roles.get("move", []):
        if _uni_target is not None and p == _uni_target:
            claimed[_norm_path(p)] = "move"
            k = "move" if not move_keys else f"move{len(move_keys) + 1}"
            _uf = [[list(b) for b in fr] for fr in _uni_frames]
            members[k] = [p, _uni_hdr, _uf]
            _member_write[k] = True
            move_keys.append(k)
            _plan_meta["move_invalid"] = None
            _plan_meta["valid_moves"] += 1
            rep["generated"].append(os.path.basename(p))
            _plan_add(k, "move", p, "create", False,
                      "rebuilt from %s (one stride per loop, on the "
                      "absolute profile)" % os.path.basename(_uni_src or "?"),
                      from_uni=_uni_src)
            continue
        if _is_shared(p):
            continue
        if not os.path.exists(p):
            claimed.setdefault(_norm_path(p), "move")
            missing.append(f"move:{os.path.basename(p)}")
            if _plan_on and fix and fill_missing and allow_no_move_fix:
                _mreason = ("declared but absent, and there is no move "
                            "clip to synthesise from" + _uni_note)
                _plan_refuse(
                    "move", p, _mreason,
                    _uni_note_i18n
                    or {"key": "plan_refuse_no_move_src", "params": {}})
            continue
        try:
            h, f = _load(p)
        except Exception as exc:
            warn(f"move unreadable: {os.path.basename(p)} ({exc})")
            rep["unsupported_moves"].append(p)
            _plan_meta["move_invalid"] = "unreadable BSA"
            _refuse_unreadable("move", p)
            continue
        f = [list(fr) for fr in f]
        _lane_bad = _move_lane_problem(f)
        if _lane_bad:
            warn(f"move refused ({_lane_bad}): {os.path.basename(p)} - "
                 f"unsupported source, not rewritten")
            rep["unsupported_moves"].append(p)
            _bad_why = (
                "unsupported move root layout (%s) -- the kernel refuses it "
                "rather than misreading/rewriting the root lanes" % _lane_bad)
            _plan_meta["move_invalid"] = _bad_why
            _refuse_recipe("move", p, _bad_why)
            continue
        net = _world_z(f[-1]) - _world_z(f[0])
        rot = _rot_sum(f)
        if abs(net) < MOVE_NET_EPS:
            if fix and force_move_uni and len(f[0]) > WALK_BONE:
                
                
                
                
                
                f, net = gen_move_from_uni(f, STRIDE)
                f = [list(fr) for fr in f]
                warn(f"zero-travel move forced: {os.path.basename(p)} "
                     f"(root chain rebuilt from its own body"
                     + ("" if rot >= FROZEN_ROT_SUM else
                        "; body is static, expect sliding") + ")")
            else:
                if force_move_uni and not fix and len(f[0]) > WALK_BONE:
                    warn(f"zero-travel move (check): {os.path.basename(p)} "
                         f"would be rebuilt with --force --fix; on disk it is "
                         f"still a move_uni")
                elif force_move_uni:
                    warn(f"zero-travel move cannot be forced: "
                         f"{os.path.basename(p)} has {len(f[0])} bone(s) "
                         f"(need > {WALK_BONE})")
                elif rot >= FROZEN_ROT_SUM:
                    warn(f"zero-travel move dropped: {os.path.basename(p)} "
                         f"-- in-place walk (body moves); rebuild its root "
                         f"chain with --force --fix, or rename it to "
                         f"<stem>_move_uni.bsa / --backfill-from-uni")
                    rep["zero_travel_hint"] = (
                        "the move has zero travel: rename it to "
                        "<stem>_move_uni.bsa and backfill the combat move, or "
                        "pass --force --fix to rewrite the root chain from its "
                        "own body")
                else:
                    warn(f"zero-travel move dropped: {os.path.basename(p)} "
                         f"-- body static; it looks like a move_uni")
                rep["zero_travel_moves"].append(p)
                _zt_why = (
                    "zero-travel move (world net %.3e) -- the kernel drops "
                    "these; rescaling would amplify noise %.3gx"
                    % (net, (STRIDE / net) if net else float("inf")))
                _plan_meta["move_invalid"] = _zt_why
                _refuse_recipe("move", p, _zt_why)
                continue
        elif abs(abs(net) - STRIDE) > 0.5 * STRIDE:
            warn(f"move refused: {os.path.basename(p)} world travel "
                 f"{net:+.4f} is not one stride ({STRIDE:.4f}) - "
                 f"multi-stride/unsupported, not rewritten")
            rep["unsupported_moves"].append(p)
            _ms_why = (
                "multi-stride move (world net %+.4f vs one stride %.4f) -- "
                "unsupported source, refused instead of rewritten"
                % (net, STRIDE))
            _plan_meta["move_invalid"] = _ms_why
            _refuse_recipe("move", p, _ms_why)
            continue
        elif rot < FROZEN_ROT_SUM:
            
            
            
            warn(f"frozen move dropped: {os.path.basename(p)} "
                 f"(rotΣ={rot:.1f} — cross-rig shared clip, body static)")
            _fz_why = (
                "frozen move (rotSum %.2f < %.1f) -- cross-rig shared clip "
                "with a static body; the kernel drops it"
                % (rot, FROZEN_ROT_SUM))
            _plan_meta["move_invalid"] = _fz_why
            _refuse_recipe("move", p, _fz_why)
            continue
        if fix:
            claimed[_norm_path(p)] = "move"
            
            
            
            if (abs(_b3z(f[-1]) - _b3z(f[0]) + STRIDE) > 1e-5
                    or abs(_b3z(f[0]) - PROF_Z["move"][0]) > 1e-5):
                _rescale_net(f, -STRIDE)
                _shift(f, PROF_Z["move"][0] - _b3z(f[0]))
            _set_b2(f, B2_Z["move"])
        k = "move" if not move_keys else f"move{len(move_keys) + 1}"
        members[k] = [p, h, f]
        _member_write[k] = bool(fix_existing) if fix else True
        move_keys.append(k)
        _plan_meta["move_invalid"] = None
        _plan_meta["valid_moves"] += 1
        if _plan_on and fix and fix_existing:
            _plan_add(k, "move", p, "rewrite", True,
                      "rescaled to -STRIDE and anchored to the absolute "
                      "profile")

    idle = None
    ip = roles.get("idle")
    if isinstance(ip, list):
        ip = ip[0] if ip else None
    if ip:
        claimed.setdefault(_norm_path(ip), "idle")
    if ip and not _is_shared(ip) and os.path.exists(ip):
        try:
            h, f = _load(ip)
        except Exception as exc:
            warn(f"idle unreadable: {os.path.basename(ip)} ({exc})")
            h, f = None, None
        if f and f[0] and len(f[0]) > WALK_BONE:
            idle = [ip, h, [list(fr) for fr in f]]
        else:
            missing.append(f"idle:{os.path.basename(ip)}")
    elif ip:
        missing.append(f"idle:{os.path.basename(ip)}")
        if (_plan_on and fix and fill_missing
                and not _is_shared(ip) and not os.path.exists(ip)):
            _plan_refuse(
                "idle", ip,
                "declared but absent, and this role has a no synthesis recipe: "
                "idle is produced by the retarget pipeline, not from move",
                {"key": "plan_refuse_no_recipe_idle", "params": {}})

    _idle_move_used = False
    if not move_keys and allow_idle_move and fix and idle is not None:
        
        
        
        
        
        _im_frames = None
        try:
            _im_frames, _im_net = synth_move_from_idle(idle[2])
        except Exception as exc:
            warn("allow-idle-move: cannot synthesize a move from idle (%s)"
                 % exc)
        if _im_frames is not None:
            _im_decl = [p for p in (roles.get("move") or [])
                        if isinstance(p, str) and p and not _is_shared(p)]
            if _im_decl:
                _im_targets = [_im_decl[0]]
            else:
                _idir0 = os.path.dirname(idle[0])
                _ipref0 = (synth_prefix or _declared_synth_prefix(roles)
                           or os.path.basename(_idir0))
                _im_targets = [os.path.join(
                    _idir0, "%s_synth_move.bsa" % _ipref0)]
            _im_roles = {}
            def _im_add_role(_rk, _rv):
                if isinstance(_rv, (list, tuple)):
                    _rv = _rv[0] if _rv else None
                if isinstance(_rv, str) and _rv:
                    _im_roles.setdefault(_norm_path(_rv), set()).add(_rk)
            for _rk in (("idle", "attack", "death", "respawn", "start",
                         "stop", "lturn", "rturn")
                        + tuple(INPLACE) + tuple(FLIGHT)):
                _im_add_role(_rk, roles.get(_rk))
            for _rk in ("rush", "action"):
                for _rv in (roles.get(_rk) or []):
                    _im_add_role(_rk, _rv)
            _im_written = []
            for _tp in _im_targets:
                if _is_shared(_tp):
                    continue
                _tp_np = _norm_path(_tp)
                _claimants = _im_roles.get(_tp_np, set())
                if any(_c != "move" for _c in _claimants):
                    _roles_s = "+".join(sorted(_claimants))
                    warn("allow-idle-move: generated move target %s collides "
                         "with declared role(s) %s - refused"
                         % (os.path.basename(_tp), _roles_s))
                    _plan_refuse(
                        "move", _tp,
                        "two roles share one file (%s) -- a human must rewire "
                        "the atom; this tool never edits it and will not pick a "
                        "winner" % _roles_s,
                        {"key": "plan_refuse_shared_file",
                         "params": {"roles": _roles_s}})
                    _plan_meta["move_invalid"] = (
                        "generated move target %s collides with declared "
                        "role(s) %s" % (os.path.basename(_tp), _roles_s))
                    continue
                _k = "move" if not move_keys else "move%d" % (len(move_keys) + 1)
                _tp_existed = os.path.isfile(_tp)
                members[_k] = [_tp, idle[1],
                               [[list(b) for b in fr] for fr in _im_frames]]
                _member_write[_k] = True
                move_keys.append(_k)
                claimed[_tp_np] = "move"
                _im_written.append(_tp)
                _plan_meta["valid_moves"] += 1
                _plan_add(_k, "move", _tp,
                          "rewrite" if _tp_existed else "create",
                          _tp_existed,
                          "synthesized from idle (OPT-IN idle->move; root "
                          "rewritten to the move contract)",
                          from_idle=True)
                if os.path.basename(_tp) not in rep["generated"]:
                    rep["generated"].append(os.path.basename(_tp))
                _mb = "move:" + os.path.basename(_tp)
                if _mb in missing:
                    missing.remove(_mb)
            if _im_written:
                _idle_move_used = True
                _plan_meta["move_invalid"] = None
                _written_np = set(_norm_path(t) for t in _im_written)
                _plan_refused[:] = [
                    r for r in _plan_refused
                    if not (r.get("role") == "move"
                            and _norm_path(str(r.get("path") or ""))
                            in _written_np)]
                rep["idle_move"] = {
                    "source": idle[0], "targets": _im_written,
                    "fc": len(_im_frames), "net": _im_net}
                rep["zero_travel_moves"][:] = [
                    x for x in rep["zero_travel_moves"]
                    if _norm_path(x) not in _written_np]
                rep["unsupported_moves"][:] = [
                    x for x in rep.get("unsupported_moves", [])
                    if _norm_path(x) not in _written_np]
                if not rep["zero_travel_moves"]:
                    rep.pop("zero_travel_hint", None)
                _bn_set = set(os.path.basename(t).lower()
                              for t in _im_written)
                def _im_stale_warn(_w):
                    _lw = _w.lower()
                    if not any(_b in _lw for _b in _bn_set):
                        return False
                    return any(_p in _lw for _p in (
                        "zero-travel move", "move refused",
                        "frozen move dropped", "unsupported source"))
                rep["warnings"][:] = [
                    w for w in rep["warnings"] if not _im_stale_warn(w)]
                warn("OPT-IN idle->move: synthesized move from idle (%s) -> "
                     "%s; existing start/stop are rebuilt against it"
                     % (os.path.basename(idle[0]),
                        ", ".join(os.path.basename(t) for t in _im_written)))
            else:
                warn("allow-idle-move: no writable target path for the "
                     "idle-derived move")

    if not move_keys and not (allow_no_move_fix and fix):
        if allow_idle_move and not fix and idle is not None:
            warn("check mode: --allow-idle-move would synthesize a move from "
                 "idle; run with --fix to write it")
        gate("move present", False,
             "no usable move and no idle" if idle is None else
             "no usable move: the declared move is missing or was dropped "
             "(zero-travel/frozen); this tool does not synthesize a move from "
             "idle unless --allow-idle-move (dangerous opt-in) is enabled")
        _finalize(rep, members, fix, model)
        _plan_commit()
        return rep

    if move_keys:
        dirn = os.path.dirname(members[move_keys[0]][0])
    else:
        _anyp = idle[0] if isinstance(idle, list) and idle else None
        if not _anyp:
            for _k0 in ("start", "stop", "lturn", "rturn") + tuple(INPLACE):
                if isinstance(roles.get(_k0), str):
                    _anyp = roles.get(_k0)
                    break
        dirn = os.path.dirname(_anyp) if _anyp else ""
    prefix = (synth_prefix or _declared_synth_prefix(roles)
              or os.path.basename(dirn))

    def synth_path(key):
        return os.path.join(dirn, f"{prefix}_synth_{key}.bsa")

    _eff_rebuild = rebuild_seams or _idle_move_used

    
    
    
    
    
    for key in ("start", "stop", "rush"):
        z0, zN = PROF_Z[key]
        
        
        
        stf = members.get("stop", (None, None, None))[2]
        p = roles.get(key)
        if isinstance(p, list):
            p = p[0] if p else None
        if key == "rush" and not p:
            continue            
                                
        if p and _is_shared(p):
            continue
        if p and fix and allow_no_move_fix \
                and _plan_meta["move_invalid"] is not None:
            _md = _plan_meta["move_invalid"]
            _plan_refuse(
                key, p,
                "not rewritten: the move clip was refused (%s)" % _md,
                {"key": "plan_refuse_recipe", "params": {"detail": _md}})
            continue
        exists = bool(p) and os.path.exists(p)
        if fix and not fix_existing and exists:
            try:
                _eh, _ef = _load(p)
            except Exception:
                _eh, _ef = None, None
            if _ef is not None:
                members[key] = [p, _eh, [list(fr) for fr in _ef]]
                _member_write[key] = False
            continue
        
        
        
        
        _synth_regen = (fix and key in ("start", "stop") and exists
                        and os.path.basename(p) == os.path.basename(synth_path(key)))
        _idle_ok = bool(idle and idle[2] and idle[2][0]
                        and len(idle[2][0]) == len(members[move_keys[0]][2][0])
                        ) if move_keys else False
        _regen_note = ""
        if (_synth_regen and not _eff_rebuild and idle_bridge
                and not _idle_ok):
            
            
            warn(f"{key}: idle unavailable - keeping existing synth clip "
                 f"(use --rebuild-seams to force a move-only rebuild)")
            _synth_regen = False
            _regen_note = "; idle unavailable - keeping existing synth clip"
        regen = (fix and key in ("start", "stop") and exists
                 and (_eff_rebuild or _synth_regen))
        rewritable = exists and not regen and (not fix or claim(key, p))
        if rewritable:
            try:
                h, f = _load(p)
            except Exception as exc:
                warn(f"{key} unreadable: {os.path.basename(p)} ({exc})")
                _refuse_unreadable(key, p)
                continue
            f = [list(fr) for fr in f]
            _why = ""
            if fix:
                if key == "rush":
                    _atk_p = roles.get("attack")
                    _atk_f = None
                    if _atk_p and os.path.exists(_atk_p):
                        try:
                            _atk_f = _load(_atk_p)[1]
                        except Exception:
                            _atk_f = None
                    _mv_f = (members[move_keys[0]][2]
                             if move_keys and move_keys[0] in members else None)
                    if (not rush_no_stop and stf is not None
                            and not rush_has_self_stop(
                                f, stf, _atk_f, _mv_f, p,
                                roles.get("move"))):
                        _old_fc = len(f)
                        _nf, _npre, _dup = prepend_stop_to_rush(stf, f)
                        f = _nf
                        rep["rush_prepend"] = {
                            "path": p, "prepended_frames": _npre,
                            "seam_dedup": _dup, "old_fc": _old_fc,
                            "new_fc": len(f)}
                        _set_b2(f, B2_Z[key])
                        _why = ("prepended %d stop frame(s)%s; tail root "
                                "held at stop's final root"
                                % (_npre, ", seam duplicate dropped"
                                   if _dup else ""))
                    else:
                        
                        
                        _arc = pin_rush(f, z0, zN, stf)
                        _set_b2(f, B2_Z[key])
                        _why_pre = ""
                        if rush_no_stop or rush_has_self_stop(
                                f, stf, _atk_f, _mv_f, p,
                                roles.get("move")):
                            _why_pre = ("; rush_no_stop opt-out"
                                        if rush_no_stop else
                                        "; self-contained rush kept as "
                                        "authored")
                        _why = ("endpoints pinned to the absolute rush "
                                "profile (= stop's)"
                                + ("; interior shaped as the stop arc "
                                   "(source had no arc of its own)" if _arc
                                   else "; interior kept as authored "
                                        "(source carries its own arc)")
                                + _why_pre)
                else:
                    _pin_z(f, z0, zN)
                    _set_b2(f, B2_Z[key])
                    _why = ("endpoints pinned to the absolute start profile"
                            if key == "start" else
                            "endpoints pinned to the absolute stop profile")
                    _why += _regen_note
            members[key] = [p, h, f]
            _member_write[key] = bool(fix_existing) if fix else True
            if _plan_on and fix and fix_existing:
                _plan_add(key, key, p, "rewrite", True, _why)
        elif fix and key == "rush":
            
            
            
            warn("%s: declared but absent - not synthesised "
                 "(the engine falls back to stop -> attack)"
                 % os.path.basename(p or "rush"))
            if _plan_on and fill_missing:
                _plan_refuse(
                    "rush", p,
                    "declared rush is absent - not synthesised (the engine "
                    "falls back to stop -> attack)",
                    {"key": "plan_rush_missing_no_synth", "params": {}})
            continue
        elif fix and p and move_keys and (fill_missing or exists):
            
            
            
            if not exists or regen:
                tgt = p if claim(key, p) else synth_path(key)
            else:
                tgt = synth_path(key)
            hm, fm = members[move_keys[0]][1], members[move_keys[0]][2]
            
            
            ib = None
            if idle_bridge:
                if idle is None:
                    warn("idle bridge: atom declares no idle clip - %s keeps "
                         "the move pose" % key)
                elif len(idle[2][0]) != len(fm[0]):
                    warn("idle bridge: idle has %d bones, move has %d - %s "
                         "keeps the move pose"
                         % (len(idle[2][0]), len(fm[0]), key))
                else:
                    ib = idle[2]
            _vg = None
            if model:
                try:
                    _vg = _gait_speed_profile(model, fm)
                except Exception:
                    _vg = None
            if key == "start":
                n = loco_frames("start", fm, synth_frames)
                f = synth_start(fm, n, +STRIDE / 2,   
                                idle_frames=ib, gait_profile=_vg)
            else:
                n = loco_frames("stop", fm, synth_frames)
                f = synth_stop(fm, n,
                               PROF_Z["stop"][1], idle_frames=ib,
                               gait_profile=_vg)
            _set_b2(f, B2_Z[key])
            members[key] = [tgt, hm, f]
            _member_write[key] = True
            rep["generated"].append(os.path.basename(tgt))
            _src_desc = "move + idle" if ib is not None else "move"
            if key == "start":
                _cwhy = ("synthesised from %s over a full gait cycle (%d "
                         "frames, derived so the seam rate matches move)"
                         % (_src_desc, n))
            else:
                _cwhy = ("synthesised from %s, wrapping forward to rest "
                         "(%d frames, derived)" % (_src_desc, n))
            if exists:
                _plan_add(key, key, tgt, "rewrite", True,
                          "rebuilt from the move's gait (not trusted as-is): "
                          + _cwhy, rebuild_seam=True)
            else:
                _plan_add(key, key, tgt, "create", False, _cwhy)
        elif fix and p and not move_keys and allow_no_move_fix:
            if exists and fix_existing and (_eff_rebuild or _synth_regen):
                _plan_refuse(
                    key, p,
                    "rebuild from the move was requested, but there is no "
                    "move clip on disk to rebuild from",
                    {"key": "plan_refuse_seam_no_move", "params": {}})
                continue
            if fill_missing and not exists:
                if _plan_meta["move_invalid"] is not None:
                    _mdetail = _plan_meta["move_invalid"]
                    _plan_refuse(
                        key, p,
                        "not rewritten: the move clip was refused (%s)"
                        % _mdetail,
                        {"key": "plan_refuse_recipe",
                         "params": {"detail": _mdetail}})
                else:
                    _plan_refuse(
                        key, p,
                        "declared but absent, and there is no move clip to "
                        "synthesise from",
                        {"key": "plan_refuse_no_move_src", "params": {}})
        elif p:
            if not fix or fill_missing:
                missing.append(key)

    
    for key, sign in TURN_SIGN:
        p = roles.get(key)
        if p and _is_shared(p):
            continue
        if p and fix and allow_no_move_fix \
                and _plan_meta["move_invalid"] is not None:
            _md = _plan_meta["move_invalid"]
            _plan_refuse(
                key, p,
                "not rewritten: the move clip was refused (%s)" % _md,
                {"key": "plan_refuse_recipe", "params": {"detail": _md}})
            continue
        if p and os.path.exists(p) and (
                not fix or (fix_existing and claim(key, p))):
            try:
                h, f = _load(p)
            except Exception as exc:
                warn(f"{key} unreadable: {os.path.basename(p)} ({exc})")
                _refuse_unreadable(key, p)
                continue
            
            
            
            src_travel = clip_travel(f)
            f = [list(fr) for fr in f]
            _why = ""
            if fix and (move_keys or allow_no_move_fix):
                fm = members[move_keys[0]][2] if move_keys else None
                if fm is not None:
                    curve = _resample_walk(fm, len(f))
                    _walk = "walk curve resampled from move"
                else:
                    curve = None
                    _walk = "walk curve kept (no move clip to resample from)"
                for fi, fr in enumerate(f):
                    if curve is not None:
                        fr[WALK_BONE] = (tuple(curve[fi][0]),
                                         tuple(curve[fi][1]))
                    fr[TURN_BONE] = (fr[TURN_BONE][0],
                                     _turn_yaw(sign, fi, len(f)))
                    
                    
                    fr[STRIDE_BONE] = (fr[STRIDE_BONE][0],
                                       (0.0, 0.0, 0.0, 1.0))
                _set_b2(f, B2_Z[key])
                _why = ("%s + bone%d yaw ramp to %+d deg"
                        % (_walk, TURN_BONE, sign * TURN_DEG))
            members[key] = [p, h, f]
            _member_write[key] = True
            if _plan_on and fix and fix_existing:
                _plan_add(key, key, p, "rewrite", True, _why)
            turn_slot_notes(rep, key, src_travel, p, STRIDE, False)
        elif p and os.path.exists(p) and fix and not fix_existing:
            try:
                _eh, _ef = _load(p)
            except Exception:
                _eh, _ef = None, None
            if _ef is not None:
                members[key] = [p, _eh, [list(fr) for fr in _ef]]
                _member_write[key] = False
            continue
        elif fix and p and move_keys and (fill_missing or os.path.exists(p)):
            hm, fm = members[move_keys[0]][1], members[move_keys[0]][2]
            f = synth_turn(fm, sign)
            _set_b2(f, B2_Z[key])
            
            
            
            if p and not os.path.exists(p) and claim(key, p):
                tgt = p
            else:
                tgt = synth_path(key)
            members[key] = [tgt, hm, f]
            _member_write[key] = True
            rep["generated"].append(os.path.basename(members[key][0]))
            _plan_add(key, key, tgt, "create", False,
                      "synthesised from move + bone%d yaw ramp to %+d deg"
                      % (TURN_BONE, sign * TURN_DEG))
        elif (fix and p and not move_keys and allow_no_move_fix
              and fill_missing and not os.path.exists(p)):
            if _plan_meta["move_invalid"] is not None:
                _mdetail = _plan_meta["move_invalid"]
                _plan_refuse(
                    key, p,
                    "not rewritten: the move clip was refused (%s)" % _mdetail,
                    {"key": "plan_refuse_recipe",
                     "params": {"detail": _mdetail}})
            else:
                _plan_refuse(
                    key, p,
                    "declared but absent, and there is no move clip to "
                    "synthesise from",
                    {"key": "plan_refuse_no_move_src", "params": {}})
        elif p:
            if not fix or fill_missing:
                missing.append(key)

    
    for key in INPLACE:
        deg = INPLACE_DEG[key]
        p = roles.get(key)
        if p and _is_shared(p):
            continue
        if key in _twofold_alias:
            continue
        if p and fix and allow_no_move_fix \
                and _plan_meta["move_invalid"] is not None:
            _md = _plan_meta["move_invalid"]
            _plan_refuse(
                key, p,
                "not rewritten: the move clip was refused (%s)" % _md,
                {"key": "plan_refuse_recipe", "params": {"detail": _md}})
            continue
        if p and os.path.exists(p) and (
                not fix or not fix_existing or claim(key, p)):
            try:
                h, f = _load(p)
            except Exception as exc:
                warn(f"{key} unreadable: {os.path.basename(p)} ({exc})")
                _refuse_unreadable(key, p)
                continue
            
            src_travel = clip_travel(f)
            f = [list(fr) for fr in f]
            _why = ""
            if fix:
                _pv_used = False
                if model and idle is not None and \
                        _body_matches_idle(f, idle[2]):
                    pv = None
                    try:
                        pv = _pivot_synth(model, f, INPLACE_FRAMES[key], deg)
                    except Exception:
                        pv = None
                    if pv:
                        f = pv
                        _pv_used = True
                        rep.setdefault("stepping_pivot", []).append(key)
                        warn(f"{key}: body is an idle replay (no stepping) - "
                             f"rebuilt as stepping pivot")
                if _pv_used:
                    _why = ("body is an idle replay (no stepping) - rebuilt "
                            "as stepping pivot")
                else:
                    own_yaw = _yaw_deg(f[-1][TURN_BONE][1]) if f else 0.0
                    donor = (None if _yaw_ok(own_yaw, deg)
                             else _turn_ramp_bone(f, deg))
                    if donor is not None:
                        
                        
                        
                        warn(f"{key}: own turn ramp is on bone{donor} "
                             f"(bone{TURN_BONE} empty) - left alone, no second ramp")
                        _why = ("own turn ramp is on bone%d (bone%d empty) - "
                                "left alone, no second ramp"
                                % (donor, TURN_BONE))
                    elif not _yaw_ok(own_yaw, deg):
                        
                        
                        f = synth_inplace(f, INPLACE_FRAMES[key], deg)
                        warn(f"{key}: no bone1 yaw ramp "
                             f"(fN {own_yaw:+.1f} vs {deg:+.1f}) - rebuilt")
                        _why = ("no bone%d yaw ramp (fN %+.1f vs %+.1f) - "
                                "rebuilt" % (TURN_BONE, own_yaw, deg))
                    else:
                        _why = "already satisfies the static+yaw contract"
                
                
                
                
                
                
                
                
                if len(f) != INPLACE_FRAMES[key]:
                    _old_n = len(f)
                    f = _resample_frames(f, INPLACE_FRAMES[key])
                    warn(f"{key}: {_old_n} frames -> {INPLACE_FRAMES[key]} "
                         f"(stock median for the in-place family, contract)")
                    _why += ("; %d frames -> %d (stock median for the "
                             "in-place family)" % (_old_n, INPLACE_FRAMES[key]))
                if not _is_static(f):
                    f = staticize(f)
                    warn(f"{key}: root was not static - staticized")
                    _why += "; root chain was not static - staticized"
            members[key] = [p, h, f]
            _member_write[key] = bool(fix_existing) if fix else True
            if _plan_on and fix and fix_existing:
                _plan_add(key, key, p, "rewrite", True, _why)
            if not fix or fix_existing:
                turn_slot_notes(rep, key, src_travel, p, STRIDE, True)
        elif fix and p and (fill_missing or os.path.exists(p)):
            src, h = (idle[2], idle[1]) if idle else (None, None)
            _what = "idle"
            if src is None and move_keys:
                src = members[move_keys[0]][2]
                h = members[move_keys[0]][1]
                _what = "staticised move (no idle)"
                warn(f"{key}: no idle - in-place synth from staticized move")
            if src is None:
                missing.append(key)
                if _plan_on and allow_no_move_fix:
                    _plan_refuse(
                        key, p,
                        "declared but absent, and there is neither an idle "
                        "nor a move clip to synthesise from",
                        {"key": "plan_refuse_neither_idle_nor_move",
                         "params": {}})
                continue
            tgt = (p if (not os.path.exists(p) and claim(key, p))
                   else synth_path(key))
            pv = None
            if model:
                try:
                    pv = _pivot_synth(model, src, INPLACE_FRAMES[key], deg)
                except Exception:
                    pv = None
            if pv:
                members[key] = [tgt, h, pv]
                rep.setdefault("stepping_pivot", []).append(key)
                _cwhy = ("synthesised as stepping pivot from %s: static root "
                         "+ bone%d yaw ramp to %+d deg"
                         % (_what, TURN_BONE, deg))
            else:
                members[key] = [tgt, h,
                                synth_inplace(src, INPLACE_FRAMES[key], deg)]
                _cwhy = ("synthesised from %s: static root + bone%d yaw ramp "
                         "to %+d deg" % (_what, TURN_BONE, deg))
            _member_write[key] = True
            rep["generated"].append(os.path.basename(members[key][0]))
            if _plan_on:
                _plan_add(key, key, tgt, "create", False, _cwhy)
        elif p:
            missing.append(key)

    
    
    
    
    
    
    
    for p in list(roles.get("action", [])):
        if p and not os.path.exists(p):
            missing.append(f"action:{os.path.basename(p)}")

    
    
    
    
    
    
    
    
    
    if handle_flight and roles.get("flight"):
        
        
        
        
        _fl_base = None
        _fl_hdr = None
        _fl_name = None
        _fp = roles.get("flight")
        if isinstance(_fp, list):
            _fp = _fp[0] if _fp else None
        if _fp and os.path.exists(str(_fp)):
            try:
                _fl_hdr, _fl_base = _load(str(_fp))
                _fl_name = "flight"
            except Exception:
                _fl_base = None
        if _fl_base is None and move_keys:
            _fl_base = members[move_keys[0]][2]
            _fl_hdr = members[move_keys[0]][1]
            _fl_name = move_keys[0]
        _fm = members.get(move_keys[0], (None, None, None))[2] if move_keys \
            else None
        if _fm:
            _m0, _mN = _b3z(_fm[0]), _b3z(_fm[-1])
            _s = members.get("start")
            _st = members.get("stop")
            _ends = flight_endpoints(_fm, _s[2] if _s else None,
                                     _st[2] if _st else None)
            _fl_orig = {}
            for _fk in FLIGHT:
                _fpv = roles.get(_fk)
                if isinstance(_fpv, list):
                    _fpv = _fpv[0] if _fpv else None
                if _fpv and os.path.exists(str(_fpv)):
                    try:
                        _fl_orig[_fk] = _load(str(_fpv))
                    except Exception:
                        pass
            _ref_fr = ((_s[2][0] if _s and _s[2] else None)
                       or (_fm[0] if _fm else None))
            _carrier = _flight_deep_carrier(
                model, [v[1] for v in _fl_orig.values()], _ref_fr)
            _base_x, _base_z = _flight_ref_xz(_ref_fr, _carrier)
            _hb = _flight_height_bone(_carrier)
            _actual_flight = _fl_orig.get("flight")
            _actual_descent = _fl_orig.get("descent")
            _fl_bc_error = None
            if (_actual_flight and _actual_descent
                    and len(_actual_flight[1][0])
                    != len(_actual_descent[1][0])):
                _fl_bc_error = (
                    "flight and descent bone_count differ (%d vs %d): "
                    "they are not from the same rig"
                    % (len(_actual_flight[1][0]),
                       len(_actual_descent[1][0])))
            _fl_delta = 0.0
            if _actual_flight and _fl_bc_error is None:
                if _actual_descent:
                    _fl_delta = _flight_baseline_delta(
                        _actual_flight[1], _actual_descent[1], _carrier)
                elif fix and gen_flight and roles.get("descent"):
                    _fl_delta = 0.5 * STRIDE
            _fl_seen = {}
            for _fk in FLIGHT:
                _fpv = roles.get(_fk)
                if isinstance(_fpv, list):
                    _fpv = _fpv[0] if _fpv else None
                if _fpv:
                    _fl_seen.setdefault(
                        os.path.normcase(os.path.abspath(_fpv)), []).append(_fk)
            for key in FLIGHT:
                p = roles.get(key)
                if isinstance(p, list):
                    p = p[0] if p else None
                if not p:
                    continue
                if len(_fl_seen.get(os.path.normcase(os.path.abspath(p)),
                                    [key])) > 1 or _is_shared(p):
                    warn("%s: file shared by another role - left as authored"
                         % key)
                    continue
                z0, zN = _ends[key]
                if os.path.exists(p):
                    h, f = _load(p)
                    f = [list(fr) for fr in f]
                    if fix:
                        if z0 is not None and zN is not None:
                            _pin_z(f, z0, zN)
                        else:
                            warn("%s: one endpoint is unknown (no %s) - left "
                                 "as authored" % (key, "start" if z0 is None
                                                  else "stop"))
                        _set_b2(f, _flight_b2z(key))
                        _neutralize_flight_carrier(f, _carrier, _base_x,
                                                   _base_z)
                        _sync_flight_height_arc(f, key, _carrier)
                        _apply_flight_baseline(f, key, _fl_delta, _carrier)
                    members[key] = [p, h, f]
                elif fix and gen_flight and _fl_base is not None:
                    if z0 is None or zN is None:
                        warn("%s: one endpoint is unknown (no %s) - cannot "
                             "generate an unpinned clip"
                             % (key, "start" if z0 is None else "stop"))
                        missing.append(key)
                        continue
                    
                    
                    
                    
                    if key == "waft":
                        f = _repeat_clip(_fl_base, 3)   
                    else:
                        f = [list(fr) for fr in _fl_base]
                    if key == "takeoff":
                        _y0 = (_flight_y(_s[2][0], _carrier) if _s
                               else _flight_y(f[0], _carrier))
                        _ramp_bone_y(f, _hb, _y0, _flight_y(f[0], _carrier))
                    elif key == "descent":
                        _y1 = (_flight_y(_st[2][-1], _carrier) if _st
                               else _flight_y(f[0], _carrier))
                        _ramp_bone_y(f, _hb, _flight_y(f[0], _carrier), _y1)
                    elif key in ("ldivert", "rdivert"):
                        _sign = -1 if key == "ldivert" else 1
                        for _fi, _fr in enumerate(f):
                            _fr[TURN_BONE] = (_fr[TURN_BONE][0],
                                              _turn_yaw(_sign, _fi, len(f)))
                    if z0 is not None and zN is not None:
                        _pin_z(f, z0, zN)
                    _set_b2(f, _flight_b2z(key))
                    _neutralize_flight_carrier(f, _carrier, _base_x, _base_z)
                    _sync_flight_height_arc(f, key, _carrier)
                    _apply_flight_baseline(f, key, _fl_delta, _carrier)
                    tgt = p if claim(key, p) else synth_path(key)
                    members[key] = [tgt, _fl_hdr, f]
                    rep["generated"].append(os.path.basename(tgt))
                    warn("%s: synthesized from %s (body copied; the height/yaw "
                         "lane is written by the tool, not authored)"
                         % (key, os.path.basename(_fl_name or "the base")))
                else:
                    missing.append(key)

            if fix and align_flight_y:
                
                
                
                
                
                _ays = []
                for _ak, _ai in (("takeoff", -1), ("descent", 0)):
                    if _ak in members:
                        _ays.append(float(_flight_y(
                            members[_ak][2][_ai], _carrier)))
                if _ays:
                    _atgt = sum(_ays) / len(_ays)
                    for _ak in ("flight", "waft", "ldivert", "rdivert"):
                        if _ak not in members:
                            continue
                        _af = members[_ak][2]
                        _adel = _atgt - float(_flight_y(_af[0], _carrier))
                        if abs(_adel) <= 0.15:
                            continue
                        for _afr in _af:
                            if _hb >= len(_afr):
                                continue
                            _app = list(_afr[_hb][0])
                            _app[1] += _adel
                            _afr[_hb] = (tuple(_app), _afr[_hb][1])
                        warn("%s: y baseline aligned %+.3f (cruise height "
                             "from takeoff/descent)" % (_ak, _adel))

            
            if _fl_bc_error:
                gate("flight bone_count", False, _fl_bc_error)

            def _fz(k, i=0):
                return _b3z(members[k][2][i])

            def _fy(k, i=0):
                return _flight_y(members[k][2][i], _carrier)

            if "takeoff" in members:
                if _s is not None:
                    _d = abs(_fz("takeoff") - _fz("start"))
                    gate("takeoff.f0 == start.f0", _d <= 0.02,
                         "delta %.4f" % _d)
                _d = abs(_fz("takeoff", -1) - _m0)
                gate("takeoff.fN == move.f0", _d <= 0.02, "delta %.4f" % _d)
            if "flight" in members:
                _d = abs(_fz("flight") - _m0)
                gate("flight.f0 == move.f0", _d <= 0.02, "delta %.4f" % _d)
                _net = _fz("flight", -1) - _fz("flight", 0)
                gate("flight net", abs(_net + STRIDE) <= 0.02 * STRIDE,
                     "%+.3f expect %+.3f" % (_net, -STRIDE))
                if "takeoff" in members:
                    _d = abs(_fy("takeoff", -1) - _fy("flight"))
                    gate("takeoff->flight height", _d <= 0.15,
                         "delta %.3f" % _d)
            if "waft" in members:
                _net = _fz("waft", -1) - _fz("waft", 0)
                gate("waft net", abs(_net + 3.0 * STRIDE) <= 0.02 * 3.0 * STRIDE,
                     "%+.3f expect %+.3f" % (_net, -3.0 * STRIDE))
            if "descent" in members:
                _d = abs(_fz("descent") - _mN)
                gate("descent.f0 == move.fN", _d <= 0.02, "delta %.4f" % _d)
                if _st is not None:
                    _d = abs(_fz("descent", -1) - _fz("stop", -1))
                    gate("descent.fN == stop.fN", _d <= 0.02,
                         "delta %.4f" % _d)
                    _d = abs(_fy("descent", -1) - _fy("stop", -1))
                    gate("descent->stop height", _d <= 0.15,
                         "delta %.3f" % _d)
                if "flight" in members:
                    _d = abs(_fy("descent") - _fy("flight"))
                    gate("flight->descent height", _d <= 0.15,
                         "delta %.3f" % _d)
            for key in ("ldivert", "rdivert"):
                if key in members:
                    _net = _fz(key, -1) - _fz(key, 0)
                    gate("%s net" % key, abs(_net + STRIDE) <= 0.02 * STRIDE,
                         "%+.3f expect %+.3f" % (_net, -STRIDE))
                    
                    
                    _q = members[key][2][-1][TURN_BONE][1]
                    _yaw = math.degrees(2.0 * math.atan2(_q[1], _q[3]))
                    _want = -TURN_DEG if key == "ldivert" else TURN_DEG
                    gate("%s yaw" % key, abs(_yaw - _want) <= 1.0,
                         "%+.2f deg expect %+.2f" % (_yaw, _want))
            for key in FLIGHT:
                if key in members:
                    _want_b2 = _flight_b2z(key)
                    _b2s = [fr[STRIDE_BONE][0][2]
                            for fr in members[key][2]]
                    _b2ok = bool(_b2s) and all(
                        abs(v - _want_b2) <= 0.02 for v in _b2s)
                    gate("%s b2.z" % key, _b2ok,
                         "%+.3f..%+.3f expect %+.3f"
                         % (min(_b2s) if _b2s else 0.0,
                            max(_b2s) if _b2s else 0.0, _want_b2))
            if "descent" in members:
                _de = _flight_landing_z(members["descent"][2][-1], _carrier)
                _refz = (_flight_landing_z(members["stop"][2][-1], _carrier)
                         if _st is not None else ROOT_BASE)
                _d = abs(_de - _refz)
                gate("descent lands at rest", _d <= 0.02,
                     "delta %.4f" % _d)

            rep["flight"] = {}
            for key in FLIGHT:
                if key in members:
                    _f = members[key][2]
                    rep["flight"][key] = {
                        "file": os.path.basename(members[key][0]),
                        "fc": len(_f),
                        "f0": round(_b3z(_f[0]), 4),
                        "fN": round(_b3z(_f[-1]), 4),
                        "net": round(_b3z(_f[-1]) - _b3z(_f[0]), 4),
                        "b2": round(_f[0][STRIDE_BONE][0][2], 4),
                        "y0": round(_flight_y(_f[0], _carrier), 4),
                        "yN": round(_flight_y(_f[-1], _carrier), 4),
                    }

    
    _attach_idle_seams(rep, members, idle, warn)

    
    def comp(key, i):
        return _world_z(members[key][2][i])

    if "start" in members and move_keys:
        j = comp(move_keys[0], 0) - comp("start", -1)
        gate("start->move jump", abs(j - STRIDE) < 1e-2,
             f"{j:+.3f} expect +{STRIDE}")
        net = _b3z(members["start"][2][-1]) - _b3z(members["start"][2][0])
        gate("start net", abs(net + STRIDE / 2) < 0.05 * STRIDE,
             f"{net:+.3f} expect {-STRIDE / 2:+.3f}")
    for mk in move_keys:
        f = members[mk][2]
        j = comp(mk, 0) - comp(mk, -1)
        gate(f"{mk} loop jump", abs(j - STRIDE) < 1e-2,
             f"{j:+.3f} expect +{STRIDE}")
        net = _b3z(f[-1]) - _b3z(f[0])
        gate(f"{mk} net", abs(net + STRIDE) < 1e-2,
             f"{net:+.3f} expect {-STRIDE:+.3f}")
        gate(f"{mk} anchors",
             abs(_b3z(f[0]) - PROF_Z["move"][0]) < 1e-2 and
             abs(_b3z(f[-1]) - PROF_Z["move"][1]) < 1e-2,
             f"{_b3z(f[0]):+.3f}->{_b3z(f[-1]):+.3f} expect "
             f"{PROF_Z['move'][0]:+.3f}->{PROF_Z['move'][1]:+.3f}")
    if "stop" in members and move_keys:
        j = comp("stop", 0) - comp(move_keys[0], -1)
        gate("move->stop jump", abs(j - STRIDE) < 1e-2,
             f"{j:+.3f} expect +{STRIDE}")
        net = _b3z(members["stop"][2][-1]) - _b3z(members["stop"][2][0])
        gate("stop net", abs(net + STRIDE / 2) < 0.05 * STRIDE,
             f"{net:+.3f} expect {-STRIDE / 2:+.3f}")
        gate("stop->rest", abs(comp("stop", -1) - ROOT_BASE) < 1e-2,
             f"world fN {comp('stop', -1):+.3f} expect {ROOT_BASE:+.3f}")
    
    
    if "rush" in members and move_keys:
        j = comp("rush", 0) - comp(move_keys[0], -1)
        gate("move->rush jump", abs(j - STRIDE) < 1e-2,
             f"{j:+.3f} expect +{STRIDE}")
        gate("rush->rest", abs(comp("rush", -1) - ROOT_BASE) < 1e-2,
             f"world fN {comp('rush', -1):+.3f} expect {ROOT_BASE:+.3f}")
        if "stop" in members:
            d = comp("rush", -1) - comp("stop", -1)
            gate("rush.fN == stop.fN", abs(d) < 1e-2, f"delta {d:+.3f}")
    for key, sign in TURN_SIGN:
        if key not in members:
            continue
        f = members[key][2]
        y0, yN = _yaw_deg(f[0][TURN_BONE][1]), _yaw_deg(f[-1][TURN_BONE][1])
        _yok = abs(y0) < 1.0 and abs(yN - sign * TURN_DEG) < 1.0
        gate(f"{key} yaw", _yok,
             f"{y0:+.1f}->{yN:+.1f} expect 0->{sign * TURN_DEG:+.1f}"
             + ("" if _yok else "; this slot is a %+d deg turn over +1.8 "
                "travel -- a standing pivot belongs to clock/contra "
                "(see --roles)" % (sign * TURN_DEG)))
        if move_keys:
            fm = members[move_keys[0]][2]
            gate(f"{key} bone3==move",
                 abs(_b3z(f[0]) - _b3z(fm[0])) < 1e-2 and
                 abs(_b3z(f[-1]) - _b3z(fm[-1])) < 1e-2,
                 f"{_b3z(f[0]):+.3f}->{_b3z(f[-1]):+.3f} vs move "
                 f"{_b3z(fm[0]):+.3f}->{_b3z(fm[-1]):+.3f}")
        _b2y = max(abs(_yaw_deg(f[0][STRIDE_BONE][1])),
                   abs(_yaw_deg(f[-1][STRIDE_BONE][1])))
        gate(f"{key} stride-bone identity", _b2y < 1.0,
             f"stride bone end yaw {_b2y:+.1f} deg (must be 0; legacy "
             f"another-bone ramp composes with bone{TURN_BONE})")
    for key in INPLACE:
        if key in _twofold_alias:
            continue
        if key in members:
            f = members[key][2]
            yN = _yaw_deg(f[-1][TURN_BONE][1])
            
            
            
            donor = (None if _yaw_ok(yN, INPLACE_DEG[key])
                     else _turn_ramp_bone(f, INPLACE_DEG[key]))
            _ok = (_is_static(f) and (donor is not None or
                                       _yaw_ok(yN, INPLACE_DEG[key], 2.0)))
            gate(f"{key} static+yaw", _ok,
                 f"fN yaw {yN:+.1f} expect {INPLACE_DEG[key]:+.1f}"
                 + (f" (own ramp on bone{donor})" if donor else "")
                 + ("" if _ok else "; the role needs a static root AND a "
                    "%+.0f deg body ramp -- synthesize it with --gen-inplace "
                    "(see --roles)" % INPLACE_DEG[key]))
    for m in missing:
        gate(f"missing: {m}", False, "file absent (no kfs fallback yet)")
    counts = {h["bone_count"] for _p, h, _f in members.values()}
    gate("bone_count consistent", len(counts) <= 1, str(sorted(counts)))

    
    for key, (_p, _h, f) in members.items():
        for fr in f:
            bad = None
            for bi, (pos, q) in enumerate(fr):
                if any(math.isnan(v) or math.isinf(v) for v in (*pos, *q)):
                    bad = f"NaN/inf bone{bi}"
                    break
                n = math.sqrt(sum(v * v for v in q))
                if abs(n - 1.0) > 1e-3:
                    bad = f"quat norm {n:.4f} bone{bi}"
                    break
            if bad:
                rep["content_warnings"].append(f"{key}: {bad}")
                break

    
    if fix and death_analyzer is not None and model and roles.get("death"):
        deaths = roles["death"]
        if isinstance(deaths, str):
            deaths = [deaths]
        for dp in deaths:
            if not os.path.exists(dp):
                gate("death present", False, os.path.basename(dp))
                continue
            try:
                r = death_analyzer(model, dp, roles.get("respawn"))
                da = r.get("drift_after", r.get("drift", 0.0))
                gate("death in cell", da <= DEATH_DRIFT_MAX,
                     f"drift {r.get('drift', 0):.2f}->{da:.2f} "
                     f"max {DEATH_DRIFT_MAX}")
            except Exception as e:
                warn(f"death analyzer failed on {os.path.basename(dp)}: {e}")

    
    
    
    
    
    _d = roles.get("death")
    if isinstance(_d, (list, tuple)):
        _d = _d[0] if _d else None
    _r = roles.get("respawn")
    if _d and _r and _same_file(str(_d), str(_r)):
        gate("respawn pair", False,
             "respawn= points at the DEATH clip itself (%s): the engine plays "
             "the death forward; reverse it with --gen-respawn (see --roles)"
             % os.path.basename(str(_d)))
    elif _d and _r:
        _da, _ra = _read_frames(str(_d)), _read_frames(str(_r))
        if _da is None or _ra is None:
            gate("respawn pair", False,
                 "clip unreadable (death=%s, respawn=%s)"
                 % (os.path.basename(str(_d)), os.path.basename(str(_r))))
        else:
            _off = _pair_pose_offset(_da[-1], _ra[0])
            
            
            
            
            
            if (_off is not None and (_off[0] > PAIR_ANGLE_TOL
                                      or _off[1] > PAIR_POS_TOL)):
                warn("respawn pair: respawn.f0 vs death.fN is %.2f deg / %.3f; "
                     "a reversal would be 0/0.  Hand-made / appearance respawns "
                     "are legitimate -- if this one is just the death played "
                     "forward, regenerate it with --gen-respawn (see --roles)"
                     % (_off[0], _off[1]))
    elif _d and not _r:
        rep["content_warnings"].append(
            "respawn: the atom declares no respawn= -- the engine requests the "
            "key and nothing wires it (--gen-respawn can make one)")

    
    
    
    
    
    
    
    if fix and root_chain_replaced and model and chain_par:
        probe = body_probe_bone(model, WALK_BONE)
        for key in sorted(members):
            exp = STRIDE / 2.0 if key in ("start", "stop") else STRIDE
            got = abs(world_net_z(members[key][2], probe, chain_par))
            gate(f"{key} root displacement",
                 got >= 0.25 * exp,
                 f"body bone b{probe} travels {got:.3f} world-z, contract "
                 f"{exp:.3f} (contract: written into a body ancestor?)")

    _finalize(rep, members, fix, model,
              idle[2] if idle is not None else None,
              member_write=_member_write, write_fix=write_fix)
    _plan_commit()
    return rep


def _finalize(rep, members, fix, model=None, idle_frames=None,
              member_write=None, write_fix=True):
    def _do_write(k):
        return (True if member_write is None
                else bool(member_write.get(k, True)))
    _pb = rep.get("_plan_build")
    
    
    
    
    
    _ir_clips = dict((k, v[2]) for k, v in members.items()
                     if k in INPLACE and (not fix or _do_write(k)))
    if not fix:
        
        
        
        
        
        _ir_clips = dict(
            (k, f if _is_static(f) else staticize([list(fr) for fr in f]))
            for k, f in _ir_clips.items())
    _ir_ref, _ir_vals, _ir_shift = inplace_root_guard(_ir_clips)
    if fix:
        for _s in _ir_shift:
            shift_root_z(members[_s["key"]][2], _s["delta"])
    rep["inplace_root"] = {
        "ref": None if _ir_ref is None else round(_ir_ref, 4),
        "members": dict((k, round(v, 4)) for k, v in _ir_vals.items()),
        "shifted": [s["key"] for s in _ir_shift],
    }
    rep["warnings"].extend(inplace_root_warnings(_ir_shift, bool(fix)))
    if _pb is not None:
        _pb["meta"]["inplace_shifts"] = _ir_shift
        for _s in _ir_shift:
            _btxt = ("; root baseline %+.4f -> %+.4f (the in-place "
                     "family's own)" % (_s["own"], _s["ref"]))
            for _it in _pb["items"]:
                if _it.get("key") == _s["key"]:
                    _it["why"] += _btxt

    
    
    
    
    if fix:
        for _key in ("clock2", "contra2", "slew"):
            if not _do_write(_key):
                continue
            _base = INPLACE_BASE.get(_key)
            if _key == "slew" and _base not in members and "contra" in members:
                _base = "contra"
            if _base is not None and _base in members and _key in members:
                import struct as _st
                _bf = [[(tuple(_st.unpack("<f", _st.pack("<f", float(_v)))[0]
                               for _v in _pos),
                         tuple(_st.unpack("<f", _st.pack("<f", float(_v)))[0]
                               for _v in _quat))
                        for _pos, _quat in _fr]
                       for _fr in members[_base][2]]
                _pv = None
                if model and _base in set(rep.get("stepping_pivot", [])):
                    try:
                        _pv = _pivot_synth(model, _bf,
                                           INPLACE_FRAMES[_key],
                                           INPLACE_DEG[_key])
                    except Exception:
                        _pv = None
                if _pv:
                    members[_key] = [members[_key][0], members[_base][1], _pv]
                    rep.setdefault("stepping_pivot", []).append(_key)
                else:
                    members[_key] = [
                        members[_key][0],
                        members[_base][1],
                        synth_inplace(_repeat_clip(_bf,
                                                   INPLACE_COPIES[_key]),
                                      INPLACE_FRAMES[_key], INPLACE_DEG[_key])]
                _bn = os.path.basename(members[_key][0])
                if _bn not in rep["generated"]:
                    rep["generated"].append(_bn)
                if _pb is not None:
                    for _it in _pb["items"]:
                        if _it.get("key") == _key:
                            if _pv:
                                _it["why"] += (
                                    "; stepping pivot from %s (%d copies, "
                                    "bone%d yaw ramp to %+d deg)"
                                    % (_base, INPLACE_COPIES[_key],
                                       TURN_BONE, INPLACE_DEG[_key]))
                            else:
                                _it["why"] += (
                                    "; %d copies derived from %s "
                                    "(bone%d yaw ramp to %+d deg)"
                                    % (INPLACE_COPIES[_key], _base,
                                       TURN_BONE, INPLACE_DEG[_key]))

    
    
    
    
    
    
    
    
    _sg = dict((k, v[2]) for k, v in members.items())
    if idle_frames is not None:
        _sg.setdefault("idle", idle_frames)
    rep["scale_ref"], rep["scale_suspect"] = scale_guard(_sg)
    rep["warnings"].extend(scale_guard_warnings(rep["scale_ref"],
                                               rep["scale_suspect"]))
    if fix and write_fix:
        
        
        try:
            for key, (p, h, f) in members.items():
                if not _do_write(key):
                    continue
                _write_with_trail(p, h, [tuple(fr) for fr in f], model=model)
                rep["normalized"].append(os.path.basename(p))
                rep.setdefault("_written", []).append(p)
        except (AnimBoxError, OSError) as exc:
            rep["error"] = str(exc)
            rep["ok"] = False
            return rep




class RecipeRefused(Exception):
    """A clip whose root contract cannot be satisfied is refused, not written."""


def unit_recipe_existing(key, frames, move_frames, stop_frames=None,
                         attack_frames=None, rush_no_stop=False,
                         rush_path=None, move_paths=None,
                         idle_frames=None, model=None):
    f = [list(fr) for fr in frames]
    if key in ("move", "move2"):
        bad = _move_lane_problem(f)
        if bad:
            raise RecipeRefused(
                "unsupported move root layout (%s) -- the kernel refuses it "
                "rather than misreading/rewriting the root lanes" % bad)
        net = _world_z(f[-1]) - _world_z(f[0])
        if abs(net) < MOVE_NET_EPS:
            raise RecipeRefused(
                "zero-travel move (world net %.3e) -- the kernel drops these; "
                "rescaling would amplify noise %.3gx"
                % (net, (STRIDE / net) if net else float("inf")))
        if abs(abs(net) - STRIDE) > 0.5 * STRIDE:
            raise RecipeRefused(
                "multi-stride move (world net %+.4f vs one stride %.4f) -- "
                "unsupported source, refused instead of rewritten"
                % (net, STRIDE))
        rot = _rot_sum(f)
        if rot < FROZEN_ROT_SUM:
            raise RecipeRefused(
                "frozen move (rotSum %.2f < %.1f) -- cross-rig shared clip "
                "with a static body; the kernel drops it" % (rot,
                                                             FROZEN_ROT_SUM))
        if (abs(_b3z(f[-1]) - _b3z(f[0]) + STRIDE) > 1e-5
                or abs(_b3z(f[0]) - PROF_Z["move"][0]) > 1e-5):
            _rescale_net(f, -STRIDE)
            _shift(f, PROF_Z["move"][0] - _b3z(f[0]))
        _set_b2(f, B2_Z["move"])
        return f, "rescaled to -STRIDE and anchored to the absolute profile"
    if key == "start":
        _pin_z(f, *PROF_Z["start"])
        _set_b2(f, B2_Z["start"])
        return f, "endpoints pinned to the absolute start profile"
    if key == "stop":
        _pin_z(f, *PROF_Z["stop"])
        _set_b2(f, B2_Z["stop"])
        return f, "endpoints pinned to the absolute stop profile"
    if key in ("lturn", "rturn"):
        sign = -1 if key == "lturn" else 1
        if move_frames is not None:
            curve = _resample_walk(move_frames, len(f))
            for fi, fr in enumerate(f):
                fr[WALK_BONE] = (tuple(curve[fi][0]), tuple(curve[fi][1]))
            walk = "walk curve resampled from move"
        else:
            walk = "walk curve kept (no move clip to resample from)"
        for fi, fr in enumerate(f):
            fr[TURN_BONE] = (fr[TURN_BONE][0],
                             _turn_yaw(sign, fi, len(f)))
            fr[STRIDE_BONE] = (fr[STRIDE_BONE][0],
                               (0.0, 0.0, 0.0, 1.0))
        _set_b2(f, B2_Z[key])
        return f, ("%s + bone%d yaw ramp to %+d deg"
                   % (walk, TURN_BONE, sign * TURN_DEG))
    if key in INPLACE:
        deg = INPLACE_DEG[key]
        want_n = INPLACE_FRAMES[key]
        _pv = None
        if (model and idle_frames is not None
                and _body_matches_idle(f, idle_frames)):
            try:
                _pv = _pivot_synth(model, f, want_n, deg)
            except Exception:
                _pv = None
        if _pv:
            f = _pv
            note = ("body is an idle replay (no stepping) - rebuilt as "
                    "stepping pivot")
        else:
            own = _yaw_deg(f[-1][TURN_BONE][1]) if f else 0.0
            donor = (None if _yaw_ok(own, deg)
                     else _turn_ramp_bone(f, deg))
            if donor is not None:
                note = ("own turn ramp is on bone%d (bone%d empty) - left "
                        "alone, no second ramp" % (donor, TURN_BONE))
            elif not _yaw_ok(own, deg):
                f = synth_inplace(f, want_n, deg)
                note = "no bone%d yaw ramp (fN %+.1f vs %+.1f) - rebuilt" % (
                    TURN_BONE, own, deg)
            else:
                note = "already satisfies the static+yaw contract"
        if len(f) != want_n:
            note += "; %d frames -> %d (stock median for the in-place family)" \
                    % (len(f), want_n)
            f = _resample_frames(f, want_n)
        if not _is_static(f):
            f = staticize(f)
            note += "; root chain was not static - staticized"
        return f, note
    if key == "rush":
        if (not rush_no_stop and stop_frames is not None
                and not rush_has_self_stop(
                    f, stop_frames, attack_frames, move_frames,
                    rush_path, move_paths)):
            f, npre, dup = prepend_stop_to_rush(stop_frames, f)
            _set_b2(f, B2_Z["rush"])
            return f, ("prepended %d stop frame(s)%s; tail root held at "
                       "stop's final root" % (npre,
                                              ", seam duplicate dropped"
                                              if dup else ""))
        if rush_no_stop or rush_has_self_stop(
                f, stop_frames, attack_frames, move_frames,
                rush_path, move_paths):
            why_pre = ("; rush_no_stop opt-out" if rush_no_stop
                       else "; self-contained rush kept as authored")
        else:
            why_pre = ""
        arc = pin_rush(f, *PROF_Z["rush"], stop_frames)
        _set_b2(f, B2_Z["rush"])
        return f, ("endpoints pinned to the absolute rush profile (= stop's)"
                   + ("; interior shaped as the stop arc (source had no arc "
                      "of its own)" if arc else
                      "; interior kept as authored (source carries its own "
                      "arc)") + why_pre)
    return f, "action clip left as-is (root transfer removed)"


def unit_recipe_create(key, move_frames, idle_frames, attack_frames=None,
                       stop_frames=None, model=None, gait_profile=None):
    if key == "rush":
        if attack_frames is None:
            raise RecipeRefused(
                "no attack clip to synthesise the rush from (rush "
                "is the charge-swing role; a move clip is not a valid source)")
        f = [list(fr) for fr in attack_frames]
        arc = pin_rush(f, *PROF_Z["rush"], stop_frames)
        _set_b2(f, B2_Z["rush"])
        return f, ("synthesised from the attack clip: same performance, root "
                   "pinned to the rush profile (= stop's endpoints)"
                   + (", interior shaped as the stop arc (fast early, "
                      "settling)" if arc else
                      ", interior kept as authored (source carries its own "
                      "arc)"))
    if key == "start":
        _vg = gait_profile
        if _vg is None and model and move_frames is not None:
            try:
                _vg = _gait_speed_profile(model, move_frames)
            except Exception:
                _vg = None
        n = loco_frames("start", move_frames)
        f = synth_start(move_frames, n, +STRIDE / 2,
                        idle_frames=idle_frames, gait_profile=_vg)
        _set_b2(f, B2_Z["start"])
        _src = ("move + idle" if idle_frames
                and len(idle_frames[0]) == len(f[0]) else "move")
        return f, ("synthesised from %s over a full gait cycle (%d frames, "
                   "derived so the seam rate matches move)" % (_src, n))
    if key == "stop":
        _vg = gait_profile
        if _vg is None and model and move_frames is not None:
            try:
                _vg = _gait_speed_profile(model, move_frames)
            except Exception:
                _vg = None
        n = loco_frames("stop", move_frames)
        f = synth_stop(move_frames, n, PROF_Z["stop"][1],
                       idle_frames=idle_frames, gait_profile=_vg)
        _set_b2(f, B2_Z["stop"])
        _src = ("move + idle" if idle_frames
                and len(idle_frames[0]) == len(f[0]) else "move")
        return f, ("synthesised from %s, wrapping forward to rest "
                   "(%d frames, derived)" % (_src, n))
    if key in ("lturn", "rturn"):
        sign = -1 if key == "lturn" else 1
        f = synth_turn(move_frames, sign)
        _set_b2(f, B2_Z[key])
        return f, ("synthesised from move + bone%d yaw ramp to %+d deg"
                   % (TURN_BONE, sign * TURN_DEG))
    if key in INPLACE:
        src = idle_frames
        what = "idle"
        if src is None:
            src = staticize([list(fr) for fr in move_frames])
            what = "staticised move (no idle)"
        _pv = None
        if model:
            try:
                _pv = _pivot_synth(model, src, INPLACE_FRAMES[key],
                                   INPLACE_DEG[key])
            except Exception:
                _pv = None
        if _pv:
            return _pv, ("synthesised as stepping pivot from %s: static root "
                         "+ bone%d yaw ramp to %+d deg"
                         % (what, TURN_BONE, INPLACE_DEG[key]))
        return (synth_inplace(src, INPLACE_FRAMES[key], INPLACE_DEG[key]),
                "synthesised from %s: static root + bone%d yaw ramp to %+d deg"
                % (what, TURN_BONE, INPLACE_DEG[key]))
    raise ValueError("no synthesis recipe for %r" % key)


def unit_fix_plan(atom_path, fix_existing=True, fill_missing=False,
                  uni_plan=None, uni_engage=True, rebuild_seams=False,
                  gen_flight=False, gen_boxes=False, align_flight_y=False,
                  allow_idle_move=False, rush_no_stop=False):
    out = {"ok": False, "note": "", "items": [], "refused": [],
           "atom": atom_path, "stride": 0.0, "spawnscale": 1.0,
           "fix_existing": bool(fix_existing),
           "fill_missing": bool(fill_missing),
           "gen_flight": bool(gen_flight),
           "gen_boxes": bool(gen_boxes),
           "align_flight_y": bool(align_flight_y),
           "allow_idle_move": bool(allow_idle_move),
           "rush_no_stop": bool(rush_no_stop),
           "rebuild_seams": bool(rebuild_seams)}
    if not (fix_existing or fill_missing):
        out["note"] = "nothing selected"
        return out
    try:
        _m, roles = _roles_from_atom(atom_path)
    except Exception as exc:
        out["note"] = "cannot read atom: %s" % exc
        return out
    try:
        ss = _main_spawnscale(atom_path)
        stride = set_spawnscale(ss)
    except SystemExit as exc:
        out["note"] = "main.spawnscale is unusable: %s" % exc
        return out
    except BaseException as exc:
        out["note"] = "spawnscale pass failed: %s" % exc
        return out
    out["spawnscale"] = ss
    out["stride"] = float(stride)
    _chain, _csrc = set_root_chain_for_model(_m)
    if _chain is None:
        out["needs_rig_repair"] = True
        out["note"] = "rig repair required: %s" % _csrc
        return out
    out["root_chain"] = list(_chain)
    out["root_chain_source"] = _csrc
    try:
        out["root_chain_coverage"] = lane_mesh_coverage(_m, _chain)
        _rep0 = lane_report(_m) or {}
        out["root_chain_declared_coverage"] = _rep0.get("declared_cov")
    except Exception:
        pass
    _, _twofold_skip = _shared_path_conflicts(roles)
    if _twofold_skip:
        out["twofold_left_alone"] = sorted(_twofold_skip)
    _prefix = (_declared_synth_prefix(roles)
               or os.path.splitext(os.path.basename(atom_path))[0])
    try:
        _rep = normalize_universal(
            roles, synth_prefix=_prefix, fix=True, death_analyzer=None,
            model=_m, synth_frames=None, idle_bridge=True,
            gen_flight=False, gen_boxes=bool(gen_boxes),
            align_flight_y=False, force_move_uni=False,
            rebuild_seams=bool(rebuild_seams),
            allow_idle_move=bool(allow_idle_move),
            rush_no_stop=bool(rush_no_stop),
            fix_existing=bool(fix_existing),
            fill_missing=bool(fill_missing),
            uni_plan=uni_plan, uni_engage=bool(uni_engage),
            allow_no_move_fix=True, handle_flight=False,
            collect_plan=True, write_fix=False)
    except BaseException as exc:
        out["note"] = "%s: %s" % (type(exc).__name__, exc)
        return out
    _pd = _rep.get("_plan") or {}
    _meta = _pd
    items = []
    for rec in (_pd.get("items") or []):
        it = {"path": rec["path"], "role": rec["role"],
              "action": rec["action"], "exists": bool(rec["exists"]),
              "why": rec["why"]}
        for _k in ("rebuild_seam", "from_uni", "from_idle"):
            if rec.get(_k):
                it[_k] = rec[_k]
        items.append(it)
    _declared = []
    for _mp in (roles.get("move") or []):
        if isinstance(_mp, str):
            _declared.append(("move", _mp))
    for _rk in (tuple(k for k in FAMILY if k != "move")
                + tuple(INPLACE) + ("idle",)):
        _rv = roles.get(_rk)
        if isinstance(_rv, list):
            _rv = _rv[0] if _rv else None
        if isinstance(_rv, str) and _rv:
            _declared.append((_rk, _rv))
    for _ap in (roles.get("action") or []):
        if isinstance(_ap, str):
            _declared.append(("action", _ap))
    for _rp in (roles.get("rush") or []):
        if isinstance(_rp, str):
            _declared.append(("rush", _rp))
    _atk = roles.get("attack")
    if isinstance(_atk, str) and _atk:
        _declared.append(("attack", _atk))
    for _fk in FLIGHT:
        _fv = roles.get(_fk)
        if isinstance(_fv, list):
            _fv = _fv[0] if _fv else None
        if isinstance(_fv, str) and _fv:
            _declared.append((_fk, _fv))

    def _rank_item(it):
        _np = _norm_path(it["path"])
        for _ix, (_rk, _rp) in enumerate(_declared):
            if _rk == it["role"] and _norm_path(_rp) == _np:
                return _ix
        if it["role"] == "move":
            return -1
        return len(_declared) + 1

    items.sort(key=_rank_item)
    out["items"] = items
    out["refused"] = [dict(r) for r in (_pd.get("refused") or [])]
    if _meta.get("move_from_uni") is not None:
        out["move_from_uni"] = _meta["move_from_uni"]
        out["move_from_uni_net"] = _meta["move_from_uni_net"]
    _irp = _rep.get("inplace_root") or {}
    out["inplace_root"] = {
        "ref": _irp.get("ref"),
        "members": dict(_irp.get("members") or {}),
        "shifted": list(_pd.get("inplace_shifts") or [])}
    if _rep.get("idle_move") is not None:
        out["idle_move"] = True
    _fl_decl = any(roles.get(_k) for _k in FLIGHT)
    if (_fl_decl and (gen_flight or fix_existing)
            and _pd.get("move_invalid") is None):
        _fl_rows = []
        for _k in FLIGHT:
            _p = roles.get(_k)
            if isinstance(_p, list):
                _p = _p[0] if _p else None
            if not _p:
                continue
            _ex = os.path.isfile(_p)
            if not _ex and not gen_flight:
                continue
            _fl_rows.append({
                "path": _p,
                "action": "rewrite" if _ex else "create",
                "exists": _ex,
                "why": ("flight family: %s %s (bone3.z + b2 lane; deep-root "
                        "carrier horizontal reset, height curve kept)"
                        % (_k, "re-anchored to the contract" if _ex
                           else "generated from the unit's flight loop")),
                "flight_target": True,
            })
        if _fl_rows:
            out["items"].extend(_fl_rows)
            out["flight_apply"] = True
    out["ok"] = bool(out["items"])
    if not out["ok"] and not out["refused"]:
        out["note"] = "nothing to do"
    return out


def apply_unit_fix(plan):
    _rep = {"ok": False, "error": None, "note": "", "written": [],
            "generated": [], "normalized": []}
    atom = plan.get("atom")
    if not atom:
        _rep["note"] = ("plan has no 'atom' -- pass the Fix sub-plan, not "
                        "the combined one")
        return _rep
    try:
        set_spawnscale(float(plan.get("spawnscale", 1.0)))
        _m, roles = _roles_from_atom(atom)
        _chain, _csrc = set_root_chain_for_model(_m)
        if _chain is None:
            _rep["needs_rig_repair"] = True
            _rep["note"] = "rig repair required: %s" % _csrc
            _rep["model_bma"] = _m
            _rep["roles"] = roles
            return _rep
        _rep["root_chain"] = list(_chain)
        _rep["root_chain_source"] = _csrc
        _uni_plan = None
        if plan.get("move_from_uni"):
            _utgt = None
            for _it in plan.get("items") or []:
                if _it.get("from_uni"):
                    _utgt = _it.get("path")
                    break
            if _utgt:
                _uni_plan = {"ok": True, "action": "backfill",
                             "atom_move": _utgt,
                             "uni": plan.get("move_from_uni")}
        _prefix = (_declared_synth_prefix(roles)
                   or os.path.splitext(os.path.basename(atom))[0])
        _r = normalize_universal(
            roles, synth_prefix=_prefix, fix=True, death_analyzer=None,
            model=_m, synth_frames=None, idle_bridge=True,
            gen_flight=False, gen_boxes=bool(plan.get("gen_boxes")),
            align_flight_y=False, force_move_uni=False,
            rebuild_seams=bool(plan.get("rebuild_seams")),
            allow_idle_move=bool(plan.get("allow_idle_move")),
            rush_no_stop=bool(plan.get("rush_no_stop")),
            fix_existing=bool(plan.get("fix_existing", True)),
            fill_missing=bool(plan.get("fill_missing", False)),
            uni_plan=_uni_plan, uni_engage=True,
            allow_no_move_fix=True, handle_flight=False,
            collect_plan=True, write_fix=True)
        _r["written"] = list(_r.get("_written") or [])
        _r["model_bma"] = _m
        _r["roles"] = roles
        return _r
    except BaseException:
        raise


def apply_unit_events(atom_path, *, fix=False, fix_events=False,
                      gen_events=False, rush_prepend=None,
                      model_bma=None, backup=False, atom_cli_path=None,
                      bsa_root=None):
    shift = None
    if rush_prepend:
        shift = rush_prepend.get("event_shift")
        if not shift and rush_prepend.get("prepended_frames"):
            shift = {"rush": int(rush_prepend["prepended_frames"])}
        if not shift:
            shift = None
    if fix:
        if shift is not None:
            return normalize_atom_events(
                atom_path, fix=True, gen_events=bool(gen_events),
                fix_create=bool(gen_events), model_bma=model_bma or None,
                role_frame_shifts=shift, bsa_root=bsa_root,
                backup=bool(backup), atom_cli_path=atom_cli_path or None,
                fix_blocks=None if fix_events else tuple(shift.keys()))
        return normalize_atom_events(
            atom_path, fix=bool(fix_events), gen_events=bool(gen_events),
            fix_create=bool(gen_events), model_bma=model_bma or None,
            bsa_root=bsa_root, backup=bool(backup),
            atom_cli_path=atom_cli_path or None)
    return normalize_atom_events(
        atom_path, fix=False, gen_events=bool(gen_events),
        fix_create=False, model_bma=model_bma or None,
        role_frame_shifts=shift, bsa_root=bsa_root, backup=False,
        atom_cli_path=atom_cli_path or None)


def atom_spawnscale(atom_path, override=None, warn=None):
    ss = override if override is not None else _main_spawnscale(
        atom_path, warn=warn)
    eff = set_spawnscale(ss)
    return ss, eff


def run_atom_unit(atom_path, *, fix=False, spawnscale=None,
                  model_override=None, synth_prefix=None, frames=None,
                  idle_bridge=True, rebuild_seams=False,
                  allow_idle_move=False, rush_no_stop=False,
                  gen_flight=False, gen_boxes=False, align_flight_y=False,
                  force_move_uni=False, gen_respawn=False,
                  rewire_atom=False, drop_hold=0, gen_events=False,
                  atom_backup=False, bsa_root=None):
    _ss_warns = []
    if spawnscale is None:
        ss, _eff = atom_spawnscale(atom_path, None, warn=_ss_warns.append)
    else:
        ss = spawnscale
        set_spawnscale(ss)
    model, roles = _roles_from_atom(atom_path, bsa_root)
    if model_override:
        model = model_override
    set_box_model(model)
    death_analyzer = None
    death_model = None
    death_analyzer_error = None
    if fix and model:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import death_pair_anchor as _DPA
            _dm = resolve_role_model(
                atom_path, "death", default_model=model,
                override=model_override or None, bsa_root=bsa_root)
            death_model = _dm
            death_analyzer = (lambda m, d, r:
                              _DPA.analyze(_dm or m, d, r,
                                           threshold=DEATH_DRIFT_MAX))
        except Exception as e:
            death_analyzer_error = str(e)
    _sp = (synth_prefix or _declared_synth_prefix(roles)
           or os.path.splitext(os.path.basename(atom_path))[0])
    rep = normalize_universal(
        roles, synth_prefix=_sp, fix=fix, death_analyzer=death_analyzer,
        model=model, force_move_uni=force_move_uni, synth_frames=frames,
        idle_bridge=idle_bridge, rebuild_seams=rebuild_seams,
        allow_idle_move=allow_idle_move, rush_no_stop=rush_no_stop,
        gen_flight=gen_flight, gen_boxes=gen_boxes,
        align_flight_y=align_flight_y)
    if _ss_warns:
        rep.setdefault("warnings", [])
        for _w in _ss_warns:
            if _w not in rep["warnings"]:
                rep["warnings"].append(_w)
    if gen_respawn and not rep.get("error"):
        _d_model = resolve_role_model(
            atom_path, "death", default_model=model,
            override=model_override or None, bsa_root=bsa_root)
        _r_model = resolve_role_model(
            atom_path, "respawn", default_model=_d_model,
            override=model_override or None, bsa_root=bsa_root)
        _gr = generate_respawn(atom_path, roles, model=_r_model,
                               drop_hold=drop_hold, rewire=rewire_atom,
                               backup=atom_backup)
        rep["respawn"] = _gr
        if not _gr.get("ok"):
            rep["ok"] = False
            rep["error"] = _gr.get("error") or "respawn generation failed"
        else:
            if _gr.get("note"):
                rep["warnings"].append(_gr["note"])
            if _gr.get("need_atom") and not _gr.get("rewired"):
                rep["gates"].append((
                    "respawn pending", False,
                    "generated %s but the atom still points at the old "
                    "respawn=; use --rewire-atom or set [%s]"
                    % (os.path.basename(str(_gr.get("dst"))),
                       _gr.get("atom_line"))))
                rep["ok"] = False
            else:
                rep["gates"] = [g for g in rep["gates"]
                                if g[0] != "respawn pair"]
                rep["gates"].append((
                    "respawn pair", True,
                    "regenerated by --gen-respawn (%s)"
                    % os.path.basename(str(_gr.get("dst")))))
                rep["ok"] = all(bool(g[1]) for g in rep["gates"])
    if rep.get("error"):
        ev = {"gates": [], "rewritten": [], "created": [], "skipped": [],
              "error": None}
        rep["warnings"].append(
            "event pass skipped: the write aborted (%s)" % rep["error"])
    else:
        _rp = rep.get("rush_prepend") if isinstance(rep, dict) else None
        ev = apply_unit_events(
            atom_path, fix=fix, fix_events=fix, gen_events=gen_events,
            rush_prepend=_rp, model_bma=model, bsa_root=bsa_root,
            backup=atom_backup)
    rep["event_frames"] = ev
    for name, ok, detail in ev.get("gates", []):
        if not ok:
            rep["ok"] = False
            rep["gates"].append((f"event: {name}", ok, detail))
    return {"ok": bool(rep.get("ok")), "error": rep.get("error"),
            "rep": rep, "event_frames": ev, "roles": roles,
            "model": model, "death_model": death_model,
            "death_analyzer_error": death_analyzer_error,
            "spawnscale": ss, "spawn_warnings": _ss_warns}


def _main_block(txt):
    """Text inside `main { ... }`, brace-balanced.

    A non-greedy `main\\s*\\{(.*?)\\n\\s*\\}` is WRONG here: a nested block's
    closing brace matches the same pattern, so the slice stops at the first
    nested block and everything after it is invisible.  That silently lost
    `main.spawnscale` for 5 atoms (worst: `spider_nest.atom` s=0.52 judged at
    stride 1.8 instead of 3.46).  contract H.2.
    """
    m = re.search(r"(?m)^[ \t]*main[ \t]*\{", txt)
    if not m:
        return None
    i, depth = m.end(), 1
    n = len(txt)
    while i < n and depth:
        ch = txt[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return txt[m.end():i - 1] if depth == 0 else None


def _models_from_main_block(txt):
    """main.model table: {variant_index: bma_name}; scalar model is {0: name}."""
    main = _main_block(txt)
    if main is None:
        return {}
    for line in main.splitlines():
        s = line.strip()
        if s.startswith("model") and "=" in s:
            k, v = (x.strip() for x in s.split("=", 1))
            if k == "model" and v.lower().endswith(".bma"):
                return {0: v}
    lines = main.splitlines()
    for idx, line in enumerate(lines):
        if not re.match(r"^[ \t]*model[ \t]*\{[ \t]*$", line):
            continue
        depth, kids = 1, {}
        for ln in lines[idx + 1:]:
            t = ln.strip()
            if t.startswith("}"):
                depth -= 1
                if depth == 0:
                    break
                continue
            km = re.match(r"^[ \t]*(\d+)[ \t]*=[ \t]*(\S+)[ \t]*$", ln)
            if km and depth == 1:
                kids.setdefault(int(km.group(1)), km.group(2))
        if kids:
            return kids
    return {}


def _model_from_main_block(txt):
    """main.model primary path (variant 0 / lowest index)."""
    kids = _models_from_main_block(txt)
    if 0 in kids:
        return kids[0]
    if kids:
        return kids[min(kids)]
    return None


def _role_model_variant(atom_path, role):
    """(variant index from /m:N on the role line) or None when role absent."""
    try:
        text, _enc = _read_atom_text(atom_path)
    except Exception:
        return None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("@") or "=" not in s:
            continue
        k, v = (x.strip() for x in s.split("=", 1))
        if k != role or ".bsa" not in v.lower():
            continue
        m = re.search(r"/m:(\d+)", v, re.I)
        return int(m.group(1)) if m else 0
    return None


def resolve_role_model(atom_path, role, default_model=None, override=None,
                       bsa_root=None):
    """Resolve the .bma for a role, honoring main{model{N=...}} + role /m:N.

    override only replaces variant 0 (the primary model): a role line with
    /m:N (N > 0) still selects model N from the atom.  Variant files are
    looked up beside the override, beside the atom, beside default_model and
    in sibling models/ dirs (the session layout has atoms/ next to models/).
    A missing variant falls back to the override/default/primary model.
    """
    variants = {}
    idx = None
    atom_dir = None
    try:
        if atom_path and os.path.isfile(atom_path):
            atom_dir = os.path.dirname(os.path.abspath(atom_path))
            text, _enc = _read_atom_text(atom_path)
            variants = _models_from_main_block(text)
            idx = _role_model_variant(atom_path, role)
    except Exception:
        pass

    search_dirs = []

    def _add_search(d):
        if not d:
            return
        try:
            d = os.path.abspath(d)
        except Exception:
            return
        if any(os.path.normcase(d) == os.path.normcase(x)
               for x in search_dirs):
            return
        search_dirs.append(d)

    def _add_file_dir(p):
        if not p:
            return
        try:
            d = (os.path.abspath(p) if os.path.isdir(p)
                 else os.path.dirname(os.path.abspath(p)))
        except Exception:
            return
        _add_search(d)

    _add_file_dir(override)
    _add_search(atom_dir)
    _add_file_dir(default_model)
    _bases = [atom_dir]
    if override:
        try:
            _bases.append(os.path.dirname(os.path.abspath(override)))
        except Exception:
            pass
    if default_model:
        try:
            _bases.append(os.path.dirname(os.path.abspath(default_model)))
        except Exception:
            pass
    if bsa_root:
        try:
            _bases.append(os.path.abspath(bsa_root))
        except Exception:
            pass
    for _base in _bases:
        if not _base:
            continue
        try:
            cur = os.path.abspath(_base)
        except Exception:
            continue
        for _ in range(5):
            _add_search(os.path.join(cur, "models"))
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent

    def _find_file(name):
        if not name:
            return None
        try:
            if os.path.isabs(name):
                return name if os.path.isfile(name) else None
            for d in search_dirs:
                p = os.path.normpath(os.path.join(d, name))
                if os.path.isfile(p):
                    return p
        except Exception:
            return None
        return None

    def _primary_name():
        if 0 in variants:
            return variants[0]
        if variants:
            return variants[min(variants)]
        return None

    def _primary_fallback():
        if override:
            return override
        pname = _primary_name()
        if pname:
            hit = _find_file(pname)
            if hit:
                return hit
        if default_model:
            return default_model
        if pname and atom_dir:
            return os.path.join(atom_dir, pname)
        return None

    if idx is None:
        if override:
            return override
        if default_model:
            return default_model
        return _primary_fallback()

    if idx <= 0:
        return _primary_fallback()

    vname = variants.get(idx)
    if vname:
        hit = _find_file(vname)
        if hit:
            return hit
    # Variant index absent from the table or the variant file is missing:
    # fall back to override / primary model instead of a nonexistent path.
    return _primary_fallback()


def _main_spawnscale(atom_path, warn=None):
    """`main { spawnscale=... }` from the atom, default 1.0.

    Only the `main` block matters: the same key also exists in the `map` and
    `arena` blocks (contract.x), but those describe map
    placement, not the battle actor, and this tool only fixes battle
    locomotion.  Read from `main` so a stray map/arena key cannot skew the
    stride.

    A range value (`0.9:1.1`, legal per spec for map/arena) is ambiguous for a
    battle unit -- the engine would pick per spawn -- so it is refused rather
    than silently taking the low end.  contract.

    The `main` slice is brace-balanced (`_main_block`): a non-greedy regex
    stops at the first nested block and silently loses any `spawnscale` that
    follows one.  contract H.2.
    """
    try:
        txt = open(atom_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return 1.0
    main = _main_block(txt)
    if main is None:
        return 1.0
    hit = re.search(r"(?<![\w/])spawnscale\s*=\s*([^\s/]+)", main)
    if not hit:
        return 1.0
    raw = hit.group(1).strip()
    if ":" in raw:
        if warn:
            warn(f"main.spawnscale={raw} is a range; the engine picks per "
                 f"spawn so no single stride is correct -- using 1.0")
        return 1.0
    try:
        return float(raw)
    except ValueError:
        if warn:
            warn(f"main.spawnscale={raw!r} unparsable; using 1.0")
        return 1.0


def atom_class(atom_path):
    """The unit's `class` value -- the `main` block's one, or "".

    Measured over 3800 `*.atom` files (the shipped corpus plus every session
    copy): the FIRST `class=` line in a file is always the `main` block's --
    0 files carry theirs after `animations {` and 0 before `main {`, and 134
    carry no `class=` at all.  So a flat first-match scan equals block
    tracking; it is the first-match rule that makes that true.

    Consumers use it to tell the adventure-map half (`army`, `hero`) from the
    combat half: only the combat half should own a `move` that nets one stride
    per loop (contract).
    """
    try:
        with open(atom_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"\s*class\s*=\s*(\w+)", line)
                if m:
                    return m.group(1)
    except OSError:
        return ""
    return ""


def _clip_path(base_dir, name, bsa_root=None, for_write=False):
    """Resolve an atom's clip value to a path.

    ``bsa_root`` lets the clips live in a different folder from the atom
    (``--bsa-root`` on the CLI).  A READ prefers an existing file -- the atom's
    own folder first, then the root -- so an existing same-folder setup keeps
    its behaviour.  A WRITE ADDRESS follows the root when one is given, so a
    backfill lands where the rest of that unit's clips are.
    """
    if not bsa_root:
        return os.path.join(base_dir, name)
    alt = os.path.join(bsa_root, name)
    if for_write:
        return alt
    same = os.path.join(base_dir, name)
    if os.path.exists(same):
        return same
    # A declared-but-absent clip is a WRITE ADDRESS: follow the root, so a
    # generated file lands where the rest of that unit's clips live
    # (`--bsa-root B:\animation\k --fix --gen-flight` used to write into the
    # atom folder when neither side had the file).  Existing clips keep the
    # folder they actually live in.
    return alt


def _roles_from_atom(atom_path, bsa_root=None):
    """Public channel: roles from the atom's own animation keys (contract).

    Role semantics come from the KEY, never the filename, so a role wired
    to the wrong clip (lturn -> plain move) is caught by the gates.

    `model` is read in BOTH forms (contract): the scalar
    `model=<file>` shows up in the line scan below, the sub-block
    `model { 0=... 1=... }` does not (its children are numeric keys), so a
    brace-balanced second pass fills it in when the scan found nothing.
    Missing that left `model` None for 44 of the 525 unit atoms under
    `atoms/` -- silently degrading strike_frame to its positional fallback and
    skipping the death/respawn world-space gates.  spec contract H.1.
    """
    d = os.path.dirname(os.path.abspath(atom_path))
    model = None
    roles = {"move": []}
    primary, secondary = [], []
    _twofold = set()
    try:
        with open(atom_path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None, roles
    for ln in lines:
        if "=" not in ln:
            continue
        k, v = (s.strip() for s in ln.split("=", 1))
        if k == "model":
            model = os.path.join(d, v)
            continue
        f = v.split("/")[0]
        if not f.lower().endswith(".bsa"):
            continue
        _toks = v.split("/")[1:]
        if any(t.split(":")[0].strip().lower() == "twofold"
               for t in _toks if t):
            _twofold.add(k)
        p = _clip_path(d, f, bsa_root)
        if k == "move":
            primary.append(p)
        elif k in ("rush", "charge"):
            secondary.append(p)
        elif k == "attack":
            # The rush synthesis source (contract): a declared-but-absent
            # `rush` is built from this clip's performance.  Read-only here --
            # the kernel never writes it.
            roles.setdefault("attack", p)
        elif k in ("start", "stop", "lturn", "rturn") or k in INPLACE:
            roles[k] = p
        elif k in ("idlemain", "idle"):
            roles.setdefault("idle", p)
        elif k == "death":
            roles["death"] = p
        elif k == "respawn":
            roles["respawn"] = p
        elif k in FLIGHT:
            roles[k] = p
    if model is None:
        block_model = _model_from_main_block("\n".join(lines))
        if block_model:
            model = os.path.join(d, block_model)
    for p in primary:
        if p not in roles["move"]:
            roles["move"].append(p)
    # rush/charge: contract (2026-10-18).  The engine
    # plays `rush` IN PLACE OF `stop` at the last cell boundary (the "would play
    # stop" branch requests "rush" instead -- evidence in spec
    # doc "Rush -- 冲锋攻击"), so the
    # clip carries the STOP contract -- 30/30 original units have
    # rush.fN == stop.fN (exact) and rush.f0 - move.fN == +S.  It is therefore a
    # CONTRACT role like start/stop, not an action clip; the old action-set
    # routing (root transfer, deleted 2026-10-14 per 1.4.2) left it unwritten.
    # A rush key that aliases the move file itself stays a move variant.
    for p in secondary:
        if p in roles["move"]:
            continue
        roles.setdefault("rush", []).append(p)
    if _twofold:
        roles["_twofold"] = _twofold
    return model, roles


def _world_z(fr):
    """world(z) of one frame: the sum of the three root lanes.

    A move_uni holds this constant across the clip; a combat move lets it ramp
    by exactly one stride per loop (contract).
    """
    return (fr[TURN_BONE][0][2] + fr[STRIDE_BONE][0][2]
            + fr[WALK_BONE][0][2])


def _norm_path(p):
    return os.path.normcase(os.path.abspath(str(p)))


def _twofold_roles(roles):
    v = roles.get("_twofold")
    if isinstance(v, (set, list, tuple)):
        return set(v)
    return set()


def _move_lane_problem(frames):
    """Why a source move is not a single-bone3 stride we can safely rewrite.

    Returns None when bone1/bone2 are constant and world travel is carried by
    bone3 (the standard contract); otherwise a short reason string.  Stock
    marauder (b2 ramp, 2-cell stride) and other non-standard moves are refused
    rather than misread as zero-travel or rewritten to 1.8.
    """
    if not frames or len(frames) < 2:
        return "fewer than 2 frames"
    if len(frames[0]) <= WALK_BONE:
        return "bone_count %d <= %d" % (len(frames[0]), WALK_BONE)
    b1 = [fr[TURN_BONE][0][2] for fr in frames]
    b2 = [fr[STRIDE_BONE][0][2] for fr in frames]
    if not (all(math.isfinite(x) for x in b1)
            and all(math.isfinite(x) for x in b2)):
        return "non-finite root lane"
    if max(b1) - min(b1) > 1e-3:
        return "bone%d.z varies (travel not on bone%d)" % (TURN_BONE, WALK_BONE)
    if max(b2) - min(b2) > 1e-3:
        return "bone%d.z varies (stride not on bone%d)" % (STRIDE_BONE, WALK_BONE)
    b3net = _b3z(frames[-1]) - _b3z(frames[0])
    wnet = _world_z(frames[-1]) - _world_z(frames[0])
    if not (math.isfinite(b3net) and math.isfinite(wnet)):
        return "non-finite root travel"
    if abs(wnet - b3net) > 1e-3:
        return "world travel %.4f != bone%d travel %.4f" % (
            wnet, WALK_BONE, b3net)
    return None


def _shared_path_conflicts(roles):
    """(conflicts, allowed_twofold_roles) over every declared role path.

    conflicts: {norm_path: sorted role keys}; shared paths are refused
    wholesale (no side-file writer wins silently).  The one stock-valid
    exception is clock2/contra2 pointing at clock/contra's file with
    /twofold: those aliases are left alone.
    """
    claimants = {}
    def add(k, p):
        if isinstance(p, str) and p:
            claimants.setdefault(_norm_path(p), []).append(k)
    for p in (roles.get("move") or []):
        add("move", p)
    for k in (("idle", "attack", "death", "respawn", "start", "stop",
               "lturn", "rturn") + tuple(INPLACE) + tuple(FLIGHT)):
        v = roles.get(k)
        if isinstance(v, list):
            v = v[0] if v else None
        if isinstance(v, str):
            add(k, v)
    for p in (roles.get("rush") or []):
        add("rush", p)
    for p in (roles.get("action") or []):
        add("action", p)
    tf = _twofold_roles(roles)
    conflicts = {}
    allowed = set()
    for pk, ks in claimants.items():
        uniq = sorted(set(ks))
        if len(uniq) <= 1:
            continue
        if len(uniq) == 2:
            s = set(uniq)
            if (("clock2" in tf and s == {"clock", "clock2"})
                    or ("contra2" in tf and s == {"contra", "contra2"})):
                allowed.update(uniq)
                continue
        conflicts[pk] = uniq
    return conflicts, allowed


def _uni_world_span(path):
    """(span, mean) of world(z) across the clip, or (None, None) if unmeasurable.

    None means "do not conclude anything": fc < 2 has no span to measure, and
    bone_count <= WALK_BONE means lanes 1/2/3 do not all exist.  Both are
    refusals in the callers, never a pass.
    """
    try:
        hdr, frames = read_bsa(path)
    except Exception:
        return None, None
    if len(frames) < 2 or len(frames[0]) <= WALK_BONE:
        return None, None
    w = [_world_z(f) for f in frames]
    return max(w) - min(w), sum(w) / len(w)


def _uni_stale_reason(src_frames, uni_frames, w, tol=1e-4):
    """Why an existing army move_uni != gen_move_uni(src, w), or None if equal.

    Catches stale root chain lanes, baseline W, frame count and body changes
    that a world-span-only check cannot see.
    """
    if len(uni_frames) != len(src_frames):
        return ("frame_count %d != combat move %d"
                % (len(uni_frames), len(src_frames)))
    if (not src_frames or not uni_frames
            or len(src_frames[0]) != len(uni_frames[0])):
        return ("bone_count %d != combat move %d"
                % (len(uni_frames[0]) if uni_frames else 0,
                   len(src_frames[0]) if src_frames else 0))
    want = gen_move_uni(src_frames, w)
    worst, where = 0.0, ""
    for fi, (a, b) in enumerate(zip(uni_frames, want)):
        for bi, (ba, bb) in enumerate(zip(a, b)):
            pa, qa = ba[0], ba[1]
            pb, qb = bb[0], bb[1]
            for k in range(3):
                d = abs(pa[k] - pb[k])
                if not math.isfinite(d):
                    d = float("inf")
                if d > worst:
                    worst, where = d, "frame %d bone %d pos[%d]" % (fi, bi, k)
            if sum(x * y for x, y in zip(qa, qb)) < 0.0:
                qb = tuple(-x for x in qb)
            for k in range(4):
                d = abs(qa[k] - qb[k])
                if not math.isfinite(d):
                    d = float("inf")
                if d > worst:
                    worst, where = d, "frame %d bone %d quat[%d]" % (fi, bi, k)
    if worst > tol:
        return ("stale %s differs by %.4g > %.1g" % (where, worst, tol))
    return None


def _same_file(a, b):
    return bool(a) and bool(b) and os.path.normcase(a) == os.path.normcase(b)


def find_army_atom(atom_path):
    """The army atom for a combat atom: (path, note).

    Corpus 2026-10-14: 91 of 93 army atoms sit in the same directory as their
    combat atom and are named army_<stem>.atom.  The 2 that do not are named
    after a DIFFERENT unit (army_sylph.atom lives in sylph2/, army_beholder2.atom
    in beholder/), so stem matching alone would miss them -- hence the
    single-candidate fallback.

    This is only the DEFAULT.  The `army_*` name is a convention, not the
    contract, so the GUI takes an explicit army atom and uses it instead of
    calling this (contract, user ruling 2026-10-15: auto-picking the army
    atom is not reliable).  Heroes are the counter-example: their map-half
    atom is hero_<name>.atom and there is no army_*.atom beside it, so this
    answers "may not exist" while the map half is right there -- measured on
    sessions/red_sands/atoms/demon/amelie/ (general_amelie.atom sits beside
    hero_amelie.atom, which wires move= to amelie1_move_uni.bsa).  Scanning
    hero_*.atom as well is deliberately NOT done: that would be a second
    guess.

    Returns (None, why) when there is no candidate, or more than one and stem
    matching did not settle it.  Never guesses between two live candidates.
    """
    if not atom_path:
        return None, "no atom selected"
    if not os.path.isfile(atom_path):
        return None, "the atom does not exist: %s" % atom_path
    d = os.path.dirname(os.path.abspath(atom_path))
    stem = os.path.splitext(os.path.basename(atom_path))[0]
    exact = os.path.join(d, "army_%s.atom" % stem)
    if os.path.isfile(exact):
        return exact, "named after the combat atom (army_%s.atom)" % stem
    cands = sorted(os.path.join(d, n) for n in os.listdir(d)
                   if n.startswith("army_") and n.endswith(".atom"))
    if not cands:
        return None, ("no army_*.atom in %s; heroes wire their map half in "
                      "hero_<name>.atom instead, and a session may ship "
                      "neither -- pass the map-side atom by hand"
                      % os.path.basename(d))
    if len(cands) == 1:
        return cands[0], ("not named army_%s.atom, but it is the only army "
                          "atom in the directory" % stem)
    return None, ("%d army atoms in %s and none is army_%s.atom -- pass the "
                  "one you want explicitly"
                  % (len(cands), os.path.basename(d), stem))


def _atom_move_target(atom_path, bsa_root=None):
    """The file the atom's own `move=` key points at (None if no such key).

    Deliberately NOT resolved to an existing file: this returns the ADDRESS,
    i.e. "what should exist".  Whether it exists on disk is the caller's
    question.  Returns None when the atom cannot be read.
    """
    if not atom_path or not os.path.isfile(atom_path):
        return None
    try:
        with open(atom_path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    for ln in lines:
        if "=" not in ln:
            continue
        k, v = (s.strip() for s in ln.split("=", 1))
        if k != "move":
            continue
        f = v.split("/")[0]
        if f.lower().endswith(".bsa"):
            return _clip_path(os.path.dirname(os.path.abspath(atom_path)), f,
                              bsa_root, for_write=True)
    return None


def resolve_uni_backfill(atom_path=None, army_atom_path=None, uni_path=None,
                         stride=None, bsa_root=None, force_move=False,
                         force_uni=False):
    """Decide what to do about a missing `move`, given the three inputs.

    An adventure-map atom wires `move=` to its drift-free `_move_uni` clip and
    ships no combat `move` at all; the whole start/stop/turn family is missing
    with it.  Corpus census: of 1239 atoms carrying a `move` key, 445 point at
    a `_move_uni` file, and 142 of those have all nine family keys absent with
    no real `_move.bsa` anywhere on disk.

    The atom's `move=` is the ADDRESS of what should exist; if that file is
    there we leave everything alone.  The user edits the atom to point at the
    generated `<u>_move.bsa` and re-runs -- until then both sides "exist" and
    nothing is touched.  This function never writes: it only resolves.

    Decision table (user ruling 2026-10-12):
      uni given, atom move missing      -> backfill from that uni
      uni given, atom move present      -> ignore (two sources coexist)
      atom + army atom, move present,
                 army move missing      -> emit a uni for the army atom
      atom + army atom, move missing,
                 army move present      -> implicit: backfill from the
                                          army atom's uni
      atom + army atom, both missing    -> error
      only one of atom/army atom        -> error, name the missing input
    Returns a dict describing the action; `ok=False` carries `error`.

    `stride` is accepted and ignored: which action to take, and which address
    to write to, do not depend on the stride.  It was previously read into a
    local and dropped on the floor (`s = ...` then `_ = s`), which read as
    though the plan depended on it.  The step size matters to the EXECUTOR
    (backfill_from_uni), which reads the module global -- so main() has to
    have called set_spawnscale() first (contract).

    A `backfill` plan validates the selected uni through build_move_from_uni()
    (the one guard implementation the executor uses).  A drifting uni is
    therefore refused at PLAN time too unless ``force_move=True`` -- the CLI
    plan-only run and the execute run answer the same question (2026-12-15
    audit).
    """
    rep = {"ok": False, "action": None, "error": "",
           "atom_move": None, "army_move": None, "uni": None,
           "needs": [], "note": "", "army_uni_stale": None,
}

    a_tgt = _atom_move_target(atom_path, bsa_root)
    u_tgt = _atom_move_target(army_atom_path, bsa_root)
    rep["atom_move"] = a_tgt
    rep["army_move"] = u_tgt

    a_ok = bool(a_tgt) and os.path.isfile(a_tgt)
    u_ok = bool(u_tgt) and os.path.isfile(u_tgt)

    # ---- same-file guard (user ruling 2026-10-14, contract) -------------
    # Compare PATHS, not the raw `move=` strings: horsevalkyrie and pegasos both
    # name valkyrie_move.bsa but slice it differently (/fr:35:70 vs /fr:25:50),
    # and those are still one file -- matching on the whole string would let
    # 2 of the 6 corpus cases through.
    #
    # A shared path cannot carry both contracts (combat nets one stride per
    # loop, army holds world constant) and telling them apart means editing an
    # atom, which this tool does not do.  So: refuse, write nothing.
    if _same_file(a_tgt, u_tgt):
        rep["error"] = (
            "the atom's move= and the army atom's move= both point at %s; one "
            "file cannot carry both contracts (combat nets one stride per "
            "loop, army holds world constant). Splitting them means editing an "
            "atom, which this tool does not do -- point one of them at its own "
            "clip by hand." % os.path.basename(a_tgt))
        return rep

    if not atom_path and not army_atom_path and not uni_path:
        rep["error"] = "nothing selected: need an atom, an army atom, or a move_uni"
        return rep

    # ---- case 1: an explicit uni was chosen -----------------------------
    if uni_path:
        if not os.path.isfile(uni_path):
            rep["error"] = "the selected move_uni does not exist: %s" % uni_path
            return rep
        if a_ok:
            # user ruling: two sources coexist -> ignore
            rep["ok"] = True
            rep["action"] = "none"
            rep["note"] = ("the atom's move= already resolves to an existing "
                           "clip; move_uni selection ignored")
            return rep
        if not a_tgt:
            if not atom_path:
                rep["error"] = ("no atom selected, so there is no "
                                   "move= address to write the rebuilt "
                                   "clip to")
            elif not os.path.isfile(atom_path):
                rep["error"] = "the selected atom does not exist: %s" \
                    % atom_path
            else:
                rep["error"] = ("the atom has no move= key naming a "
                                   ".bsa, so there is no address to write "
                                   "the rebuilt move to")
            return rep
        try:
            build_move_from_uni(uni_path, stride=STRIDE,
                                force_move=force_move)
        except ValueError as exc:
            rep["error"] = str(exc)
            return rep
        rep["uni"] = os.path.abspath(uni_path)
        rep["needs"] = ["move"]
        rep["ok"] = True
        rep["action"] = "backfill"
        return rep

    # ---- case 2: atom + army atom ---------------------------------------
    if not atom_path or not army_atom_path:
        missing = "atom" if not atom_path else "army atom"
        have = "army atom" if not atom_path else "atom"
        rep["error"] = ("selecting both is required; the %s is missing "
                       "(%s alone carries no counterpart)" % (missing, have))
        return rep

    if a_ok and not u_tgt:
        rep["error"] = ("the army atom has no move= key naming a .bsa, so "
                        "there is no address to write the uni to")
        return rep

    if a_ok:
        rep["ok"] = True
        rep["action"] = "emit_uni"
        rep["needs"] = ["army_uni"]
        if u_ok:
            # it exists -- rewrite when it drifts OR is stale (root chain,
            # baseline W, frame count, body) vs the current combat move.
            span, _mean = _uni_world_span(u_tgt)
            if force_uni:
                rep["army_span"] = span
                rep["mode"] = "fix"
                rep["army_uni_stale"] = "forced"
                rep["note"] = ("the army move= clip refresh is forced "
                               "(--force-army-uni); it will be regenerated "
                               "from the combat move=")
                return rep
            if span is None:
                rep["ok"] = False
                rep["action"] = None
                rep["error"] = (
                    "cannot measure the army move= clip (needs fc>=2 and "
                    "bone_count>=%d): %s" % (WALK_BONE + 1,
                                             os.path.basename(u_tgt)))
                return rep
            rep["army_span"] = span
            if span <= UNI_SPAN_MAX:
                stale = None
                try:
                    _uh, uf = read_bsa(u_tgt)
                    _sh, sf = read_bsa(a_tgt)
                    if not sf or len(sf) < 2:
                        stale = "combat move has fewer than 2 frames"
                    elif len(sf[0]) <= WALK_BONE:
                        stale = ("combat move bone_count=%d <= %d"
                                 % (len(sf[0]), WALK_BONE))
                    else:
                        w_cur = sum(_world_z(f) for f in sf) / len(sf)
                        stale = _uni_stale_reason(sf, uf, w_cur)
                except Exception as exc:
                    stale = "unreadable (%s)" % exc
                rep["army_uni_stale"] = stale
                if stale is None:
                    rep["action"] = "none"
                    rep["note"] = ("the army move= clip matches the combat "
                                   "move (zero drift, root chain/baseline/"
                                   "frame count/body current; span %.6f); "
                                   "nothing to write" % span)
                else:
                    rep["mode"] = "fix"
                    rep["note"] = ("the army move= clip is stale (%s); it "
                                   "will be regenerated from the combat "
                                   "move=" % stale)
                    return rep
            else:
                rep["mode"] = "fix"
                rep["army_uni_stale"] = "world span drift"
                rep["note"] = ("the army move= clip drifts (world span %.6f > "
                               "%.2f); it will be regenerated from the combat "
                               "move=" % (span, UNI_SPAN_MAX))
                return rep
        else:
            rep["mode"] = "create"
        return rep

    if not a_ok and u_ok:
        # The army atom's uni stands in for the user's pick -- but the
        # rebuilt clip has to be written to the atom's own move= address,
        # so an atom with no move= key at all cannot be backfilled.
        # (Case 1 above already guards this; without the same guard here
        # backfill_from_uni hit os.path.exists(None) -> TypeError.)
        if not a_tgt:
            rep["error"] = (
                "the atom has no move= key naming a .bsa, so there is no "
                "address to write the rebuilt move to; give an atom whose "
                "move= points at a file, or select a move_uni explicitly")
            return rep
        try:
            build_move_from_uni(u_tgt, stride=STRIDE,
                                force_move=force_move)
        except ValueError as exc:
            rep["error"] = str(exc)
            return rep
        rep["uni"] = os.path.abspath(u_tgt)
        rep["needs"] = ["move"]
        rep["note"] = "no move_uni selected; using the army atom's own move= clip"
        rep["ok"] = True
        rep["action"] = "backfill"
        return rep

    if not a_ok and not u_ok:
        rep["error"] = ("neither the atom's move= nor the army atom's move= "
                        "resolves to an existing clip, and no move_uni was "
                        "selected -- nothing to build from")
        return rep

    rep["ok"] = True
    rep["action"] = "none"
    rep["note"] = "both move targets already exist; nothing to do"
    return rep


def _model_from_plan_atom(plan, keys=("atom", "army_atom")):
    """The .bma a plan's atom names, or None.

    A NEW v2.2 file needs it for its anim boxes (spec doc
    "normalizer 写盘决策").  The plan carries the atom it was resolved for
    (`atom`; the army atom is the fallback), so the writer can resolve the
    model without the caller threading it through.  ``keys`` orders the
    preference: sync_army_uni() writes the ARMY file, so it asks for
    "army_atom" first.
    """
    for key in keys:
        atom = plan.get(key)
        if not atom:
            continue
        try:
            model, _roles = _roles_from_atom(atom)
        except Exception:
            model = None
        if model:
            return model
    return None


def backfill_from_uni(plan, backup=True, stride=None, model=None,
                      gen_boxes=False, force_move=False):
    """Execute the `backfill` plan from resolve_uni_backfill().

    Rebuilds a combat `move` from an adventure-map `_move_uni` clip and
    writes it to the address the atom's `move=` key names.

    The uni is treated as body material only: its own root travel is
    irrelevant, because the root chain is rewritten to the contract
    (turn bone identity, stride bone constant at one stride, walk bone the
    linear ramp that nets -stride).  The uni itself is NEVER touched --
    its values were hand tuned to hold the adventure map's zero drift,
    and regenerating it from a synthesized move would discard that.

    `needs` is left as planned by resolve_uni_backfill; this function does
    not synthesize the rest of the family.
    """
    s = STRIDE if stride is None else stride
    rep = {"ok": False, "written": [], "generated": [], "warnings": [],
           "error": "", "net": None, "fc": None, "move": None}
    if not plan.get("ok"):
        rep["error"] = plan.get("error", "no plan")
        return rep
    if plan.get("action") != "backfill":
        rep["ok"] = True
        rep["warnings"].append("action=%s, nothing to backfill"
                               % plan.get("action"))
        return rep

    uni = plan["uni"]
    target = plan["atom_move"]
    model = model or _model_from_plan_atom(plan)
    set_box_model(model)
    set_gen_boxes(gen_boxes)
    try:
        hdr, frames, net = build_move_from_uni(uni, force_move=force_move)
    except ValueError as exc:
        rep["error"] = str(exc)
        return rep
    rep["net"] = round(net, 9)
    rep["fc"] = len(frames)

    if os.path.exists(target) and backup:
        shutil.copyfile(target, target + ".lnm")
    try:
        _write_with_trail(target, hdr, [tuple(fr) for fr in frames], model=model)
    except AnimBoxError as exc:
        # A new v2.2 file without a usable model: refuse (spec doc
        # "normalizer 写盘决策"), never write the 72-zero box.
        rep["error"] = str(exc)
        return rep
    except OSError as exc:
        # e.g. the address is occupied by a directory.  Report it like every
        # other refusal instead of letting the traceback reach the user.
        rep["error"] = "cannot write %s: %s" % (target, exc)
        return rep
    rep["written"].append(os.path.basename(target))
    rep["move"] = target
    rep["ok"] = True
    return rep


def build_move_from_uni(uni_path, stride=None, force_move=False):
    """Read a `_move_uni` clip and build the combat `move` frames -- NO write.

    The ONE implementation of the guards on the body material (2026-10-16
    refactor): backfill_from_uni() writes what this returns, and the GUI
    plan/execute path (execute_fix's `from_uni` item) builds the same frames,
    so the two can no longer disagree about what a usable uni is.  Before the
    refactor the guards lived inline in backfill_from_uni, and the plan page
    had no way to reach them at all.

    The decision table (contract) only resolves paths; whether the clip can
    CARRY a root chain is checked here, so the caller gets a cause instead of
    an IndexError trace:
      * no frames        -> the ramp would index out[-1]
      * bone_count <= 3  -> bone1/2/3 do not all exist (fr[WALK_BONE])

    Returns (hdr, frames, net); raises ValueError carrying the caller-facing
    sentence (the same wording backfill_from_uni has always reported).
    """
    s = STRIDE if stride is None else stride
    try:
        hdr, uni_frames = read_bsa(uni_path)
    except Exception as exc:
        raise ValueError("cannot read the move_uni clip: %s" % exc)
    # The GUI's file picker accepts any .bsa, and a sibling helper clip in
    # the same folder routinely has fewer than four bones.
    if not uni_frames:
        raise ValueError("the move_uni clip has no frames (fc=0), so there is "
                         "no root profile to rebuild from")
    nb = len(uni_frames[0])
    if nb <= WALK_BONE:
        raise ValueError("the move_uni clip has bone_count=%d; the root chain "
                         "needs bone_count>=%d (bone1 / bone2 / bone%d), so "
                         "it cannot carry a combat move -- this is probably "
                         "not a _move_uni clip"
                         % (nb, WALK_BONE + 1, WALK_BONE))
    # World z = turn + stride + walk, the same measure _uni_world_span()
    # uses.  _composed() omits bone1, so a bone1 drift compensated by bone2
    # (a valid uni on a re-bound rig) was misjudged (2026-12-15 audit).
    _w = [_world_z(fr) for fr in uni_frames]
    _span = max(_w) - min(_w)
    if _span > UNI_SPAN_MAX and not force_move:
        raise ValueError(
            "the selected move_uni drifts (world span %.4f > %.2f): it looks "
            "like a combat move, not a map variant. Use it as the move, or "
            "pass --force to treat it as body material"
            % (_span, UNI_SPAN_MAX))

    frames, net = gen_move_from_uni(uni_frames, s)

    # The root profile is written to contract, so the only thing left to
    # verify is that it really landed: the net must be the stride we asked
    # for.  (An earlier version rescaled the uni's own bone3 instead, which
    # meant a uni with near-zero travel got stretched -- up to 181x on
    # ah_plugens_robber -- or had to be refused outright.)
    #
    # WHAT THIS DOES NOT PROVE: it reads WALK_BONE, which is the very bone
    # just written, so on a rig whose lane is not at 1/2/3 it certifies the
    # wrong bone.  Mutation-checked: writing the ramp to bone 4 instead left
    # this check passing and accept_uni green.  It catches only nf == 1.
    # contract records the known gap.
    if abs(net + s) > 1e-6:
        raise ValueError("rebuilt root did not reach the stride: net %.6f, "
                         "expected %.6f" % (net, -s))
    return hdr, frames, net


def sync_army_uni(plan, backup=True, model=None, gen_boxes=False):
    """Make the army atom's `move=` clip satisfy the zero-drift contract.

    Covers both `mode`s that resolve_uni_backfill() can hand out:
      create -- the address is empty; write a fresh uni there
      fix    -- the file exists but drifts; regenerate it in place

    The combat `move` clip is BODY MATERIAL ONLY.  gen_move_uni() keeps bone3
    and every bone above it and rewrites just lanes 1/2, so
    world(fi) = bone1.z + bone2.z + bone3.z comes out constant (contract).
    W is inherited from the source clip's own mean, so the unit keeps the
    placement it already had; nothing here is a stride.

    Never touches the combat clip, and refuses if the two paths are the same
    file even when the plan somehow says otherwise.
    """
    rep = {"ok": False, "written": None, "mode": None, "span_before": None,
           "span_after": None, "w": None, "backup": None, "error": "",
           "warnings": []}
    if not plan.get("ok"):
        rep["error"] = plan.get("error", "no plan")
        return rep
    if plan.get("action") != "emit_uni":
        rep["ok"] = True
        rep["warnings"].append("action=%s, nothing to sync"
                               % plan.get("action"))
        return rep

    src = plan.get("atom_move")
    dst = plan.get("army_move")
    if not src or not os.path.isfile(src):
        rep["error"] = "the combat move= clip is not readable: %s" % src
        return rep
    if not dst:
        rep["error"] = "no army address to write to"
        return rep
    if _same_file(src, dst):
        rep["error"] = ("refusing to write: the army address and the combat "
                        "clip are one file (%s)" % os.path.basename(dst))
        return rep

    try:
        hdr, src_frames = read_bsa(src)
    except Exception as exc:
        rep["error"] = "cannot read the combat move= clip: %s" % exc
        return rep
    if len(src_frames) < 2:
        rep["error"] = ("the combat move= clip has %d frame(s); a uni needs at "
                        "least 2 to have a span" % len(src_frames))
        return rep
    nb = len(src_frames[0])
    if nb <= WALK_BONE:
        rep["error"] = ("the combat move= clip has bone_count=%d; lanes "
                        "1/2/%d must all exist to carry a root chain, so it "
                        "cannot serve as uni body material"
                        % (nb, WALK_BONE))
        return rep

    w = sum(_world_z(f) for f in src_frames) / len(src_frames)
    rep["w"] = w
    rep["mode"] = plan.get("mode", "create")
    # This writer creates the ARMY file, so the army atom's model is the right
    # one for a NEW v2.2 clip's anim boxes (spec doc
    # "normalizer 写盘决策").
    model = model or _model_from_plan_atom(plan, ("army_atom", "atom"))
    set_box_model(model)
    set_gen_boxes(gen_boxes)

    if os.path.exists(dst):
        span, _mean = _uni_world_span(dst)
        rep["span_before"] = span
        if backup:
            bak = dst + ".lnm"
            try:
                shutil.copyfile(dst, bak)
                rep["backup"] = bak
            except OSError as exc:
                rep["error"] = ("cannot back up %s to %s: %s"
                                % (os.path.basename(dst), bak, exc))
                return rep

    out = gen_move_uni(src_frames, w)
    try:
        _write_with_trail(dst, hdr, [tuple(fr) for fr in out], model=model)
    except AnimBoxError as exc:
        # A new v2.2 file without a usable model: refuse (spec doc
        # "normalizer 写盘决策"), never write the 72-zero box.
        rep["error"] = str(exc)
        return rep
    except OSError as exc:
        # e.g. the address is occupied by a directory.  Report it like every
        # other refusal instead of letting the traceback reach the user.
        if rep["backup"]:
            shutil.copyfile(rep["backup"], dst)
        rep["error"] = "cannot write %s: %s%s" % (
            os.path.basename(dst), exc,
            " (restored from %s)" % rep["backup"] if rep["backup"] else "")
        return rep

    # Read-back.  gen_move_uni() is an identity map on world(z) by
    # construction, so anything above the cut here means the write did not land
    # as computed -- same rule as every other BSA write in this toolset.
    span, _mean = _uni_world_span(dst)
    rep["span_after"] = span
    if span is None or span > UNI_SPAN_MAX:
        if rep["backup"]:
            shutil.copyfile(rep["backup"], dst)
            rep["warnings"].append("restored from %s" % rep["backup"])
        else:
            try:
                os.remove(dst)
                rep["warnings"].append("removed the clip this run created")
            except OSError:
                pass
        rep["error"] = ("the write did not verify: world span %s after, limit "
                        "%.2f" % (span, UNI_SPAN_MAX))
        return rep

    rep["written"] = dst
    rep["ok"] = True
    return rep


def _discover(args):
    """Resolve family paths from CLI args (dir+prefix or explicit files)."""
    keys = FAMILY + INPLACE + ("idle", "rush", "attack")
    paths = {}
    rest = list(args.inputs)
    _allow_idle = getattr(args, "allow_idle_move", False)
    if len(rest) >= 2 and os.path.isdir(rest[0]):
        d, prefix = rest[0], rest[1].rstrip("_")
        for k in keys:
            p = os.path.join(d, f"{prefix}_{k}.bsa")
            if os.path.exists(p) or (_allow_idle and k == "move"):
                paths[k] = p
        return paths
    for item in rest:
        base = os.path.basename(item)
        for k in keys:
            if base.endswith(f"_{k}.bsa"):
                paths[k] = item
                break
        else:
            raise SystemExit(
                "[err] %s: the family channel only accepts "
                "<prefix>_<role>.bsa for role in {%s}; any other clip name "
                "(e.g. *_lturn90.bsa) must be wired in the atom -- use --atom "
                "(see --roles)" % (item, ", ".join(keys)))
    return paths


def roles_table():
    """The role -> clip contract, generated from the constants above.

    One source of truth: the numbers printed here ARE ``INPLACE_DEG`` /
    ``INPLACE_FRAMES`` / ``INPLACE_BASE`` / ``INPLACE_COPIES`` / ``TURN_DEG``,
    so the table cannot drift from what the gates enforce.
    """
    lines = [
        "ROLE -> CLIP CONTRACT -- what a role's clip MUST be",
        "(the atom key is the role; the clip's NAME is not evidence)",
        "=" * 62,
        "",
        "walk family (the engine moves the root):",
        "  move         travel = +1.8 (STRIDE), b2.z constant, b3 linear",
        "  move_uni     travel = 0 (adventure-map); never the same file as move",
        "  start        b2.z = 0        stop   b2.z = 2 x STRIDE",
        "  rush         carries the STOP contract (rush.fN == stop.fN)",
        "  lturn/rturn  +1.8 travel AND a +/-%d deg end yaw" % TURN_DEG,
        "               a standing 90 deg pivot belongs to clock/contra,",
        "               NOT here",
        "",
        "in-place family (static root; the engine rotates the actor):",
    ]
    for _k in INPLACE:
        _base = INPLACE_BASE.get(_k)
        _how = ("derive: %d copies of %s" % (INPLACE_COPIES[_k], _base)
                if _base else "idle fallback")
        lines.append("  %-9s static root + %+.0f deg ramp, %d frames (%s)"
                     % (_k, INPLACE_DEG[_k], INPLACE_FRAMES[_k], _how))
    lines += [
        "  -> an ACTION clip (defend/attack/...) has no turn ramp: it does",
        "     not fit.  Synthesize with --gen-inplace; renaming changes",
        "     nothing.",
        "",
        "idle-anchored action roles (attack/cast/rare/...):",
        "  entry and exit must return to the idle base",
        "  (0.5 deg / 0.02 position).",
        "",
        "fallen:",
        "  death + respawn are a pair; death.fN must equal respawn.f0",
        "  (+/-0.30).",
        "",
        "flight family (the engine flies when the PATH needs it; contract1):",
        "  takeoff      f0 = start.f0, fN = move.f0   (height rises)",
        "  flight       f0 = move.f0, net = -1 stride  (one cell per loop)",
        "  descent      f0 = move.fN, fN = stop.fN     (height falls)",
        "  waft         net = -3 strides (engine fallback = flight x3)",
        "  ld/rdivert   net = -1 stride, + a +/-%d deg turn ramp" % TURN_DEG,
        "  -> only declared flight= is judged; --gen-flight synthesizes the",
        "     missing ones from the unit's flight loop (height/yaw written).",
        "",
        "Gates that enforce this: lturn/rturn yaw, clock..slew static+yaw,",
        "walk jump/net/anchors, death in cell, flight endpoints (C11).",
        "Warnings that hint at a wrong slot: turn_slot, zero_travel_moves,",
        "scale_suspect.",
    ]
    return "\n".join(lines)


QUICKSTART = """QUICKSTART -- copy-paste, in the order most people need it
===========================================================

Prereqs: clips are resolved from the atom's own folder; when they live
elsewhere pass --bsa-root DIR (writes land there too), and the model is a
separate --model PATH.  A new v2.2 clip needs that .bma for its anim boxes;
with no bma the run REFUSES (it never writes a 72-zero box).

1. CHECK a unit (read-only; exit 0 = clean, 1 = a gate failed)
     python -B locomotion_normalize.py --atom <unit>.atom

2. FIX that unit (rewrite + synthesize whatever the atom declares)
     python -B locomotion_normalize.py --atom <unit>.atom --fix

3. FIX + write the @-event frames the atom never got (opt-in)
     python -B locomotion_normalize.py --atom <unit>.atom --fix --gen-events

4. Rebuild a missing combat move from the map-half move_uni
     python -B locomotion_normalize.py --atom <unit>.atom --army-atom <army>.atom --backfill-from-uni --fix

5. Generate the respawn clip: the DEATH clip REVERSED.  A respawn=
   that points at the death clip plays the death forward -- Check
   now FAILs on it.
     python -B locomotion_normalize.py --atom <unit>.atom --fix --gen-respawn
     (add --rewire-atom to point animations.respawn= at it through
      atom_cli)

Family channel (no atom; WRITES IN PLACE -- it has no check mode)
     python -B locomotion_normalize.py <dir> <prefix>
     python -B locomotion_normalize.py <dir> <prefix> --gen-missing --backup

Role -> clip contract (which clip belongs in move / lturn / clock / slew / death):
     python -B locomotion_normalize.py --roles

Conform idle-anchored clips (entry/exit seams):
     python -B locomotion_normalize.py --atom <unit>.atom --seam-report
     python -B locomotion_normalize.py --atom <unit>.atom --conform --dry-run

Exit codes: 0 ok | 1 a gate failed or a write was refused | 2 bad usage.
Add --json for a machine-readable report on the family / uni-plan channels (the --atom channel prints text only).  Nothing is written without --fix
(the conform channel writes unless --dry-run).  Full notes:
doc"""


def main():
    ap = argparse.ArgumentParser(
        description="Locomotion BSA post-processor: check / fix / synthesize "
                    "a unit's locomotion clips.  Run --quickstart for the five "
                    "copy-paste commands, or --help for every flag.",
        epilog=QUICKSTART,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="*",
                    help="'<dir> <prefix>'  or  explicit family .bsa files")
    ap.add_argument("--atom", metavar="ATOM",
                    help="universal mode (contract): roles from the atom's "
                         "own keys; checks the same-folder bsas (default) "
                         "or fixes them with --fix")
    ap.add_argument("--force", action="store_true",
                    help="force the move/uni misclassification paths: a "
                         "zero-travel combat move is rebuilt from its own body "
                         "(like the GUI's move_uni backfill), and a move_uni "
                         "with travel is treated as body material.  Default: "
                         "hint + error")
    ap.add_argument("--force-army-uni", action="store_true",
                    help="with --sync-army-uni: regenerate the army move= clip "
                         "even when it matches the combat move (default: only "
                         "drift or stale root chain/baseline/frame count/body "
                         "triggers a rewrite)")
    ap.add_argument("--fix", action="store_true",
                    help="with --atom: normalize + synthesize in place "
                         "(default is check-only)")
    ap.add_argument("--gen-events", action="store_true",
                    help="with --atom: also COMPUTE the @-blocks a declared "
                         "role never got a ?x line for (the same kernel switch "
                         "as the GUI's 'generate missing event blocks', contract "
                         "contract.txt 4.8.1 / contract.txt "
                         "6.9.7.e).  It only computes; --fix is what writes them")
    ap.add_argument("--gen-missing", action="store_true",
                    help="synthesize absent start/stop/lturn/rturn from move")
    ap.add_argument("--idle-bridge", dest="idle_bridge",
                    action="store_true", default=True,
                    help="DEPRECATED compatibility flag: synthesized "
                         "start/stop use move + idle by default (KB has no "
                         "runtime blend; contract). Kept so old command "
                         "lines still work; use --no-idle-bridge for the old "
                         "move-only bytes.")
    ap.add_argument("--no-idle-bridge", dest="idle_bridge",
                    action="store_false",
                    help="legacy exact output: synthesize start/stop from "
                         "move only (no body blend from/to idle)")
    ap.add_argument("--rebuild-seams", action="store_true",
                    help="with --fix: rebuild existing declared start/stop "
                         "from move + idle (KB idle<->move transition), even "
                         "when they are source-authored; the dedicated "
                         "conversion option for old / HoMM start-stop clips")
    ap.add_argument("--allow-idle-move", action="store_true",
                    help="DANGEROUS OPT-IN (default off): when there is no "
                         "usable move, synthesize one from the declared idle "
                         "clip and rebuild start/stop against it (H6 units "
                         "without Move loop Idle as move). Only use this if "
                         "you know exactly what you are doing")
    ap.add_argument("--rush-no-stop", action="store_true",
                    help="do not prepend the stop clip to an existing rush "
                         "(only when the rush itself is a stop-then-attack or "
                         "continuous rush=move charge); rush is never "
                         "synthesized when its declared file is missing")
    ap.add_argument("--atom-backup", action="store_true",
                    help="with --fix: let atom_cli keep <atom>.bak when it "
                         "writes @ event frames / rewires respawn (default off: "
                         "pass --no-backup, no .atom.bak left behind)")
    ap.add_argument("--gen-inplace", action="store_true",
                    help="synthesize absent clock/contra/clock2/contra2/slew "
                         "(static root; engine rotates the actor)")
    ap.add_argument("--inplace-src", metavar="BSA",
                    help="static source clip for --gen-inplace "
                         "(default: the 'idle' family member, else move)")
    ap.add_argument("--emit-uni", action="store_true",
                    help="also write <prefix>_move_uni.bsa (adventure map)")
    ap.add_argument("--army-atom", metavar="ATOM",
                    help="the adventure-map atom whose move= names the "
                         "move_uni clip; combine with --atom for the "
                         "move_uni backfill decision")
    ap.add_argument("--uni", metavar="BSA",
                    help="explicit move_uni clip to rebuild a missing move "
                         "from (implies --backfill-from-uni)")
    ap.add_argument("--frames", type=int, default=None,
                    help="frame count for synthesized start/stop "
                         "(default: derived from the move clip so the seam "
                         "rate stays continuous, contract)")
    ap.add_argument("--backup", action="store_true",
                    help="keep .lnm copies before rewriting")
    ap.add_argument("--spawnscale", type=float, metavar="S",
                    help="override main.spawnscale (default: read it from "
                         "--atom).  The stride is HEX_CELL/S because the "
                         "render path scales the animation root by spawnscale "
                         "while the base advance does not (contract)")
    ap.add_argument("--json", action="store_true",
                    help="print machine-readable report (family and uni-plan "
                         "channels; the --atom channel prints text only)")
    ap.add_argument("--align-flight-y", action="store_true",
                    help="with --atom --fix: shift the flight loop (and its "
                         "waft/ldivert/rdivert copies) in bone3.y so it meets "
                         "the cruise height the takeoff/descent transitions "
                         "land on.  For source loops whose y baseline is on a "
                         "different scale (H7 Fly_Loop = -1.193 vs 0).  "
                         "Default OFF: the mismatch is only reported")
    ap.add_argument("--hide-floor", type=float, default=None, metavar="M",
                    help="hidden-part clip for anim boxes: vertices further "
                         "than max(M, K x bind-diagonal) from the bind centre "
                         "are left out of the AABBs (H7 uses 10).  Default "
                         "off, which keeps the historical output byte-identical")
    ap.add_argument("--hide-k", type=float, default=None, metavar="K",
                    help="hidden-part clip multiplier (H7 uses 4); see "
                         "--hide-floor")
    ap.add_argument("--gen-boxes", action="store_true",
                    help="AUTHOR the 3 anim boxes for a clip this run CREATES: "
                         "a new v2.2 file gets them computed from the model "
                         "(refuses rather than write 72 zeros if it cannot).  "
                         "Default OFF: an overwrite carries the old box's 76 "
                         "bytes verbatim (never recomputed or zeroed), and a "
                         "new clip is written without one (v2.0)")
    ap.add_argument("--gen-flight", action="store_true",
                    help="with --atom --fix: synthesize a DECLARED-BUT-ABSENT "
                         "flight/takeoff/descent/ldivert/rdivert/waft from the "
                         "unit's own flight loop (waft = 3 copies, the engine's "
                         "fallback; height/yaw written by the tool).  Judged "
                         "only when the atom declares flight=")
    ap.add_argument("--gen-respawn", action="store_true",
                    help="with --atom --fix: generate the respawn clip as the "
                         "death clip REVERSED (respawn.f0 == death.fN, the "
                         "stock contract).  An existing, different respawn "
                         "file is left untouched; when respawn= points at the "
                         "death clip itself (death played forward) a side file "
                         "<death>_respawn.bsa is written and the atom line is "
                         "printed (add --rewire-atom to apply it via atom_cli)")
    ap.add_argument("--drop-hold", type=int, default=0, metavar="N",
                    help="with --gen-respawn: drop N tail frames of the death "
                         "clip (the corpse hold) before reversing")
    ap.add_argument("--rewire-atom", action="store_true",
                    help="with --gen-respawn: point animations.respawn= at the "
                         "generated clip through atom_cli (the only sanctioned "
                         "atom writer); without it the command is printed")
    ap.add_argument("--roles", action="store_true",
                    help="print the role -> clip contract (which clip belongs "
                         "in move / lturn / clock / slew / death ...), generated "
                         "from the same constants the gates enforce, then exit")
    ap.add_argument("--quickstart", action="store_true",
                    help="print the five copy-paste commands (check / fix / "
                         "events / uni backfill / respawn), the prerequisites and "
                         "exit codes, then exit")
    ap.add_argument("--model", metavar="BMA",
                    help="model .bma to compute a NEW v2.2 clip's anim boxes "
                         "from (default: the atom's main{model=}).  Required "
                         "when a synthesized file would be v2.2 and the atom "
                         "names no readable model: the run then REFUSES rather "
                         "than write a 72-zero box (contract contract.txt)")
    ap.add_argument("--backfill-from-uni", action="store_true",
                    help="resolve the missing-move decision for --atom / "
                         "--army-atom / --uni and report it; with --fix it "
                         "rebuilds the combat move from the uni clip")
    
    ap.add_argument("--conform", action="store_true",
                    help="conform idle-anchored clips (rare/attack/cast/...) so "
                         "entry & exit match the base pose (mode 1). "
                         "Writes *_conformed.bsa beside the originals unless "
                         "--conform-in-place is given.")
    ap.add_argument("--conform-in-place", action="store_true",
                    help="with --conform: write back over the ORIGINAL clip "
                         "path (a .lnm backup is made once and never clobbered, "
                         "contract.10) so the atom's role= needs no re-pointing")
    ap.add_argument("--seam-report", action="store_true",
                    help="print per-role seam deviation vs the base pose "
                         "(mode 0, read-only).")
    ap.add_argument("--conform-frames", type=int, default=None, metavar="N",
                    help="override the transition frame count (default: searched "
                         "against the easing peak factor, contract.1)")
    ap.add_argument("--conform-easing", default="smooth",
                    choices=["smooth", "linear"],
                    help="easing for the conform blend (default: smooth)")
    ap.add_argument("--conform-threshold", type=float, default=0.5, metavar="DEG",
                    help="rotation seam REPORT tolerance in degrees (default 0.5)")
    ap.add_argument("--conform-write-threshold", type=float, default=2.0,
                    metavar="DEG",
                    help="rotation WRITE gate (default 2.0, contract.11): clips "
                         "between the report gate and this one are listed as "
                         "below-write-gate, not rewritten -- 2.0 deg is ~1.2 "
                         "frames of the median idle's own motion")
    ap.add_argument("--conform-pos-threshold", type=float, default=0.02, metavar="KB",
                    help="position seam tolerance in KB units (default 0.02); "
                         "the seam test needs BOTH rotation and position (contract.2)")
    ap.add_argument("--synth-prefix", metavar="PREFIX", default=None,
                    help="prefix for generated clip names when the atom declares "
                         "no <prefix>_synth_<role> path (default: the declared "
                         "prefix, else the atom file stem).  A declared path is "
                         "written as-is")
    ap.add_argument("--bsa-root", metavar="DIR",
                    help="directory holding this unit's .bsa files when they "
                         "are NOT next to the atom.  Applies to the whole "
                         "--atom channel (check/fix, events, uni backfill) and "
                         "to --conform; a write lands there.  Reads still "
                         "prefer a file that exists in the atom's own folder, "
                         "so an existing same-folder setup is unchanged.  The "
                         "model is separate: use --model")
    ap.add_argument("--dry-run", action="store_true",
                    help="with --conform: compute + print but do not write")
    ap.add_argument("--sync-army-uni", action="store_true",
                    help="make the army atom's move= clip satisfy the "
                         "zero-drift contract (contract): create it when the "
                         "address is empty, regenerate it when it drifts, and "
                         "refuse when the combat and army move= share one "
                         "file. --army-atom is optional here: with only --atom "
                         "the army atom is looked up beside it")
    args = ap.parse_args()
    if args.uni:
        args.backfill_from_uni = True
    if args.hide_floor is not None or args.hide_k is not None:
        import bsa_anim_boxes as _AB
        _AB.set_hide_parts(args.hide_floor, args.hide_k)
    if args.roles:
        print(roles_table())
        raise SystemExit(0)
    if args.quickstart:
        print(QUICKSTART)
        raise SystemExit(0)
    if args.gen_respawn and not args.fix:
        
        
        print("[err] --gen-respawn writes a clip (and --rewire-atom edits the "
              ".atom); add --fix (the check itself stays read-only)",
              file=sys.stderr)
        return 2

    
    
    
    if getattr(args, "seam_report", False) or getattr(args, "conform", False):
        import anim_conform as _ac
        if args.seam_report:
            _ac.seam_report_atom(args.atom, args.bsa_root if hasattr(args, "bsa_root")
                                 else os.path.dirname(os.path.abspath(args.atom)),
                                 base_role=None, threshold=args.conform_threshold,
                                 pos_threshold=args.conform_pos_threshold)
            raise SystemExit(0)
        rep = _ac.conform_atom(
            args.atom,
            args.bsa_root if hasattr(args, "bsa_root")
            else os.path.dirname(os.path.abspath(args.atom)),
            n_frames=args.conform_frames, easing=args.conform_easing,
            threshold=args.conform_threshold,
            pos_threshold=args.conform_pos_threshold,
            dry_run=args.dry_run, verbose=True,
            in_place=bool(getattr(args, "conform_in_place", False)),
            write_threshold=args.conform_write_threshold)
        print("\nSUMMARY: conformed=%d  skipped=%d  warnings=%d  errors=%d"
              % (len(rep["conformed"]), len(rep["skipped"]),
                 len(rep["warnings"]), len(rep["errors"])))
        for w in rep["warnings"]:
            print("  WARN", w)
        for e in rep["errors"]:
            print("  ERR ", e)
        if rep["conformed"]:
            print("NOTE: each clip grew by 2*N frames.  Re-fit by +n_head the three"
                  " absolute-frame sites (contract.4): @-event frames, attachments"
                  " frame=A/B, and the role's /r:START:END.")
            print("      Run the @-event pass AFTER this one: strike_frame() is"
                  " content-derived so attack/cast/special/rush self-correct, but"
                  " @damage/@death use the constant 2.0 and still need +n_head"
                  " (contract.10.3).")
            if not getattr(args, "conform_in_place", False):
                print("      The clips were NOT written in place: re-point each"
                      " role at its *_conformed.bsa, or re-run with"
                      " --conform-in-place.")
        raise SystemExit(0 if not rep["errors"] else 1)

    pre_warn = []

    
    
    
    
    
    
    atom_ss = atom_eff = None
    if args.atom:
        atom_ss, atom_eff = atom_spawnscale(
            args.atom, args.spawnscale, warn=pre_warn.append)
        for w in pre_warn:
            print(f"  [warn] {w}")
        
        
        
        print(f"  spawnscale={atom_ss:g} -> stride {atom_eff:.4f} "
              f"(hex cell {HEX_CELL} / {atom_ss:g})")

    
    if args.backfill_from_uni or args.uni or args.sync_army_uni:
        
        
        
        if args.atom and os.path.isfile(args.atom):
            try:
                _m0, _r0 = _roles_from_atom(args.atom, args.bsa_root)
            except Exception:
                _m0, _r0 = None, {}
            if args.model:
                _m0 = args.model
            if _m0:
                set_root_chain_for_model(_m0)
            _ip0 = _r0.get("idle")
            if isinstance(_ip0, str) and _ip0 and os.path.exists(_ip0):
                try:
                    set_root_base(root_baseline(_load(_ip0)[1]))
                except Exception:
                    set_root_base(0.0)
            else:
                set_root_base(0.0)
        army = args.army_atom
        if (not army and args.atom
                and (args.sync_army_uni
                     or (args.backfill_from_uni and not args.uni))):
            army, why = find_army_atom(args.atom)
            print("[info] army atom: %s" % (os.path.basename(army) if army
                                           else "(none) -- %s" % why))
        plan = resolve_uni_backfill(atom_path=args.atom,
                                    army_atom_path=army,
                                    uni_path=args.uni,
                                    bsa_root=args.bsa_root,
                                    force_move=args.force,
                                    force_uni=args.force_army_uni)
        if not plan["ok"]:
            print("[err] %s" % plan["error"], file=sys.stderr)
            return 1
        if plan["action"] == "backfill":
            if args.backfill_from_uni and args.fix:
                
                
                
                rep = backfill_from_uni(plan, backup=args.backup,
                                        stride=atom_eff, model=args.model,
                                        gen_boxes=args.gen_boxes,
                                        force_move=args.force)
                if not rep["ok"]:
                    print("[err] %s" % rep["error"], file=sys.stderr)
                    return 1
                print("[ok] rebuilt %s from %s (fc=%d, bone3 net %+.6f)"
                      % (rep["written"][0], os.path.basename(plan["uni"]),
                         rep["fc"], rep["net"]))
                print("     the move_uni itself is left untouched; now re-run "
                      "to normalize and synthesize the missing family keys")
            else:
                print("[plan] would rebuild %s from %s (no --fix, nothing "
                      "written)" % (os.path.basename(plan["atom_move"]),
                                    os.path.basename(plan["uni"])))
        elif plan["action"] == "emit_uni":
            if args.sync_army_uni and args.fix:
                got = sync_army_uni(plan, backup=args.backup,
                                    model=args.model,
                                    gen_boxes=args.gen_boxes)
                if not got["ok"]:
                    print("[err] %s" % got["error"], file=sys.stderr)
                    return 1
                print("[ok] %s %s (world pinned at %.6f)"
                      % ("regenerated" if got["mode"] == "fix" else "created",
                         os.path.basename(got["written"]), got["w"]))
                if got["span_before"] is not None:
                    print("     world span %.6f -> %.6f"
                          % (got["span_before"], got["span_after"]))
                if got["backup"]:
                    print("     previous copy kept as %s"
                          % os.path.basename(got["backup"]))
                print("     the combat move= clip is untouched")
            else:
                print("[plan] %s" % plan.get("note",
                                             "would sync the army uni"))
        else:
            print("[plan] %s" % plan["note"])
        if args.json:
            print(json.dumps({"uni_backfill": plan}, ensure_ascii=False,
                             indent=1))
        if not args.atom or args.backfill_from_uni:
            return 0
    if args.atom:
        _out = run_atom_unit(
            args.atom, fix=args.fix, spawnscale=atom_ss,
            model_override=args.model or None,
            synth_prefix=args.synth_prefix, frames=args.frames,
            idle_bridge=args.idle_bridge, rebuild_seams=args.rebuild_seams,
            allow_idle_move=args.allow_idle_move,
            rush_no_stop=args.rush_no_stop, gen_flight=args.gen_flight,
            gen_boxes=args.gen_boxes, align_flight_y=args.align_flight_y,
            force_move_uni=args.force, gen_respawn=args.gen_respawn,
            rewire_atom=args.rewire_atom, drop_hold=args.drop_hold,
            gen_events=args.gen_events, atom_backup=args.atom_backup,
            bsa_root=args.bsa_root)
        if (_out.get("death_model") and _out.get("model")
                and os.path.normcase(_out["death_model"])
                != os.path.normcase(_out["model"])):
            print("  death model variant: %s"
                  % os.path.basename(_out["death_model"]))
        if _out.get("death_analyzer_error"):
            print(f"[warn] death analyzer unavailable "
                  f"({_out['death_analyzer_error']}); death gate skipped")
        rep = _out["rep"]
        print(f"== locomotion_normalize --atom ({'FIX' if args.fix else 'CHECK'}) ==")
        if rep.get("error"):
            print(f"  [err] {rep['error']}")
        for name, ok, detail in rep["gates"]:
            mark = "ok  " if ok else "FAIL"
            print(f"  {mark} {name}" + (f"  {detail}" if detail else ""))
        for w in rep["warnings"]:
            print(f"  [warn] {w}")
        for w in rep["content_warnings"]:
            print(f"  [content] {w}")
        if rep["generated"]:
            print(f"  generated: {', '.join(rep['generated'])}")
        if rep.get("respawn"):
            _rs = rep["respawn"]
            if _rs.get("written"):
                print("  respawn: wrote %s (fc=%s)%s"
                      % (os.path.basename(_rs["dst"]), _rs.get("fc"),
                         ", atom rewired" if _rs.get("rewired") else ""))
            for _ln in (_rs.get("note"), _rs.get("atom_line")):
                if _ln:
                    print("  respawn: " + _ln)
        for blk, old, new in rep.get("event_frames", {}).get("rewritten", []):
            print(f"  [@{blk}] {old} -> {new}")
        for blk, frame in rep.get("event_frames", {}).get("created", []):
            print(f"  [@{blk}] create {frame:.1f}?x=")
        for blk, why in rep.get("event_frames", {}).get("skipped", []):
            print(f"  [@{blk}] skip: {why}")
        if args.fix:
            print(f"  written: {len(rep['normalized'])} files")
        raise SystemExit(0 if rep["ok"] else 1)

    if not args.inputs:
        
        
        
        print("[err] no inputs: pass --atom <unit>.atom, or <dir> <prefix>, "
              "or explicit *_<role>.bsa files", file=sys.stderr)
        print("      run  python -B %s --quickstart  for the five "
              "copy-paste commands" % sys.argv[0], file=sys.stderr)
        return 2
    
    
    
    
    
    
    
    eff = set_spawnscale(args.spawnscale if args.spawnscale is not None
                         else 1.0)
    if args.spawnscale is not None:
        print(f"  spawnscale={args.spawnscale:g} -> stride {eff:.4f}")
    else:
        print(f"  spawnscale=1 (no atom) -> stride {eff:.4f}")
    print("  [note] family channel writes in place: it has no check-only "
          "mode (use --atom <unit>.atom for a read-only check)")
    paths = _discover(args)
    if not paths:
        raise SystemExit("[err] no family BSAs found")
    if "move" not in paths and not (args.allow_idle_move
                                    and "idle" in paths):
        raise SystemExit("[err] move.bsa not found among inputs "
                         "(it is the required anchor)")

    if args.model:
        _fch, _fcs = set_root_chain_for_model(args.model)
        if _fch is None:
            raise SystemExit("[err] root chain unresolvable: %s" % _fcs)
    else:
        set_root_chain((1, 2, 3), "default")
    rep = normalize_family(paths, gen_missing=args.gen_missing,
                           emit_uni=args.emit_uni, synth_frames=args.frames,
                           backup=args.backup, gen_inplace=args.gen_inplace,
                           inplace_src=args.inplace_src,
                           idle_bridge=args.idle_bridge, model=args.model,
                           gen_boxes=args.gen_boxes,
                           rebuild_seams=args.rebuild_seams,
                           allow_idle_move=args.allow_idle_move,
                           rush_no_stop=args.rush_no_stop)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print("== locomotion_normalize ==")
        for k, info in rep["files"].items():
            if "b3z0" in info:
                extra = f" b3z {info['b3z0']:+.4f}->{info['b3zN']:+.4f}"
                b2 = f" b2z={info['b2z']:+.2f}"
                if "inplace_deg" in info:
                    b2 += (f" in-place {info['inplace_deg']:+.0f}deg"
                           f" static={'Y' if info['static'] else 'N'}")
            else:
                extra = f" w_const={info.get('w_const')}"
                b2 = ""
            print(f"  {k:9s} fc={info['fc']}{b2}{extra}")
        if rep.get("inplace_src"):
            print(f"  in-place source: {rep['inplace_src']}")
        for k, v in rep["boundaries"].items():
            ok = "OK" if abs(v - STRIDE) < 1e-3 else "<< CHECK"
            print(f"  {k:14s} = {v:+.4f} (expect +{STRIDE}) {ok}")
        for w in rep["warnings"]:
            print(f"  [warn] {w}")
        if rep["generated"]:
            print(f"  generated: {', '.join(rep['generated'])}")

    if rep.get("error"):
        
        
        
        
        print("[err] %s" % rep["error"], file=sys.stderr)
        return 1
    if not rep.get("ok", True):
        for _n, _ok, _d in rep.get("gates", []):
            if not _ok:
                print("[fail] %s  %s" % (_n, _d), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # main() returns an exit code; discarding it made EVERY error path exit 0
    # (a bad --uni, a refused plan, a failed backfill all printed [err] and
    # then reported success to the shell).
    sys.exit(main() or 0)
