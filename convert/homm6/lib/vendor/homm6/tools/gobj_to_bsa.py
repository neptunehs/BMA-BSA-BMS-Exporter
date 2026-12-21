#!/usr/bin/env python3
"""gobj_to_bsa.py -- HoMM6 `.gobj` section-2 animations -> King's Bounty `.bsa`.

One `.gobj` holds several named animations (§2), so one input produces one
`.bsa` per animation: `<outdir>/<model>_<anim>.bsa`.

What a KB BSA stores (`.trellis/spec/backend/bsa-format.md`): per frame, one
28-byte slot per bone -- `quat(x,y,z,w)` + `pos(x,y,z)`.  The slot index **is**
the bone index of the matching `.bma`, so this converter takes the bone list
straight from `gobj_to_bma.build_bones` (which owns the ordering: topological,
behind the 4-bone KB root chain "scene root"/"rootdummy"/"dummy01"/"bip01") and
fills slot `j` from the source node recorded on bone `j` (the four prefix bones
carry `node = None` and therefore get identity slots).

Why the stored value is the source local
----------------------------------------
The KB engine (game-verified formulas, `scripts/check_skin_sim.py`; decompiled
per-frame local at `sub_69A410` Pass 1, bma-format.md 366):

    L_i = eng_local_mat(pos_i, quat_i)   # 3x3 = q2m(quat)^T, translation in row 3
    W_i = L_i @ W_parent(i)              # row-vector, child-first
    palette_i = bind_i @ W_i             # bind_i = the .bma's 16 floats
    v' = sum_k w_k * ([v,1] @ palette_gb(k))

`gobj_to_bma` writes `bind_i` as the *unit-scale* inverse bind, so with
`q_stored = q_local` the engine's local is the transpose of the source local and
the engine reproduces the source's `W(f) @ inv(B)` exactly -- **provided the
accumulated scale matches**.  Since the engine's local has no scale channel
(`D3DXMatrixTransformation(..., NULL, ...)`), the accumulated animated scale must
equal the accumulated *bind* scale for the scale to cancel.  It does not always
(`AirElemental/Die`: 0.01, `Airini_mounted/Ability`: 19.3), so this converter:

  * uses the bind scale throughout (a rigid animation: rotations and translations
    exact, the scale effect dropped), and
  * multiplies each slot translation by the parent's accumulated bind scale --
    the source composes `t_i = t_p + R_p (S_p . t_local)` (G2), the engine
    composes `t_i = t_p + R_p (pos_stored)`, so `pos_stored = S_p . t_local`;
  * reports every clip whose accumulated animated scale leaves the bind value, so
    the loss is visible rather than silent.

Frame count: `§2.id=32 u16` (G1: `Idle` = 89).  Sampling is cubic Hermite per
segment -- `(value[i], tangent_b[i]) -> (value[i+1], tangent_a[i+1])`, tangents
in dv/dt per frame (spec §4.5 v2.5) -- and the four quaternion components are
sampled independently, then normalised (the stored quats are not unit).

Usage:
    python -B tools/gobj_to_bsa.py <file.gobj> -o out/bsa [--anim NAME]
                                   [--bones {nodes,table}] [--list] [--quiet]
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import gobj_to_bma as C          # noqa: E402
import gobj_extract as X         # noqa: E402
import gobj_bind_validate as BV  # noqa: E402
import bsa_io as BI              # noqa: E402


# ---------------------------------------------------------------- sampling
def hermite(keys, f):
    """Cubic Hermite sample of one channel at frame ``f``.

    ``keys`` = ``[[t, value, tangent_a, tangent_b], ...]``, ``t`` in frames,
    tangents in dv/dt per frame.  Segment *i* uses
    ``(value[i], tangent_b[i]) -> (value[i+1], tangent_a[i+1])`` (spec §4.5 v2.5,
    which corrected an earlier "piecewise linear" reading taken from one
    hand-picked channel).
    """
    if not keys:
        return None
    if len(keys) == 1 or f <= keys[0][0]:
        return keys[0][1]
    if f >= keys[-1][0]:
        return keys[-1][1]
    for i in range(len(keys) - 1):
        t0, v0, _ta0, tb0 = keys[i]
        t1, v1, ta1, _tb1 = keys[i + 1]
        if t0 <= f <= t1:
            dt = t1 - t0
            if dt <= 1e-9:
                return v0
            u = (f - t0) / dt
            m0 = tb0 * dt
            m1 = ta1 * dt
            u2 = u * u
            u3 = u2 * u
            return ((2 * u3 - 3 * u2 + 1) * v0 + (u3 - 2 * u2 + u) * m0
                    + (-2 * u3 + 3 * u2) * v1 + (u3 - u2) * m1)
    return keys[-1][1]


def channel_map(anim):
    """``group (node) -> component -> keys`` for one animation."""
    m = {}
    for c in anim.get("bones") or []:
        comp = c.get("component")
        if comp is None or not c.get("keys"):
            continue
        m.setdefault(c["group"], {})[comp] = c["keys"]
    return m


def norm_quat(q):
    n = math.sqrt(sum(x * x for x in q))
    if n < 1e-9:
        return [0.0, 0.0, 0.0, 1.0]
    return [x / n for x in q]


def _qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz]


def _qconj(q):
    return [-q[0], -q[1], -q[2], q[3]]


def _qrot(q, v):
    """Rotate ``v`` by ``q`` (v' = R(q) . v, the convention G2 uses)."""
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2 * (y * vz - z * vy)
    ty = 2 * (z * vx - x * vz)
    tz = 2 * (x * vy - y * vx)
    return [vx + w * tx + (y * tz - z * ty),
            vy + w * ty + (z * tx - x * tz),
            vz + w * tz + (x * ty - y * tx)]


_IDENT = {"pos": [0.0, 0.0, 0.0], "quat": [0.0, 0.0, 0.0, 1.0],
          "scale": [1.0, 1.0, 1.0]}


def engine_pose(bones, world_of):
    """-> (slots, worlds): the engine-representable local of every bone.

    ``world_of(node)`` must return the composed SOURCE world TRS of that node for
    the pose being converted.  Bone ``j``'s slot is

        L_j = W_src[node_j] ∘ inv(W_eng[parent_j])      (projected to rigid)

    where ``W_eng`` is accumulated along the **KB bone chain**.  Taking the
    difference against the *engine* parent (not the source parent) is what makes
    this correct in every mode:

    * a skipped intermediate ancestor (``--bones table``) is **baked** into its
      nearest surviving descendant instead of being lost;
    * the scale projection error does not accumulate down the chain, and the
      accumulated *positions* come out exact even when the animated scale drifts
      (the engine composes ``t_j = t_p + R_p(pos_stored)``, so
      ``pos_stored = R_p^T (t_src_j - t_eng_p)``);
    * the scale itself is still dropped -- the engine's per-frame local is built
      with no scale channel (``sub_69A410`` Pass 1, bma-format.md 366).

    Returns ``(slots, worlds)``: ``slots[j] = (pos, quat)`` (what goes in the
    .bsa) and ``worlds[j]`` = the engine world TRS of bone ``j`` (scale 1), which
    is what the palette multiplies: ``palette_j = bind_j @ worlds[j]``.
    """
    slots = []
    worlds = []
    for j, b in enumerate(bones):
        p = b.get("parent", -1)
        wp = worlds[p] if 0 <= p < len(worlds) else _IDENT
        n = b.get("node")
        ws = _IDENT if n is None else world_of(n)
        d = [ws["pos"][k] - wp["pos"][k] for k in range(3)]
        pos = _qrot(_qconj(wp["quat"]), d)
        quat = norm_quat(_qmul(_qconj(wp["quat"]), ws["quat"]))
        slots.append((pos, quat))
        worlds.append({"pos": [wp["pos"][k] + _qrot(wp["quat"], pos)[k]
                               for k in range(3)],
                       "quat": norm_quat(_qmul(wp["quat"], quat)),
                       "scale": [1.0, 1.0, 1.0]})
    return slots, worlds


# Uniform model scale (HoMM6 units -> KB units); set by --scale in main().
SCALE = 1.0

# --- "hide by scale -> 0" -> translation hide (2026-10-22) -------------------
# The HoMM6 exporter hides props by animating a bone's scale down to 0 (262 real
# zero switches in 36 models out of the 1994-model corpus; e.g. Centaur
# `AttackRanged` node_14 (the held arrow) = (57, 1.0) -> (58, 0.0)).  The KB
# per-frame local has NO scale channel -- `sub_69A410` Pass 1 builds it with
# `D3DXMatrixTransformation(..., pScaling = NULL, ...)` (kb.exe.asm
# 1158033-1158044) -- and the .bsa slot is only quat(16) + pos(12) = 28 B/bone
# (3302 stock files, no exception), so a source-hidden prop would stay visible
# forever.  KB's own data solves the same problem by *translating* the bone:
# `elf_attack` moves the arrow back to the quiver between f28 and f29 in one
# frame (a teleport), and `rockaxe_idle` parks a weapon 34 units away.  So the
# conversion used here is: on frames where the source scale is 0, translate that
# bone so the prop is out of sight.  Only BINARY switches are converted (see
# `scale_zero_spans`); gradual ramps are left alone.
#
# WHERE it is translated to (2026-10-22, after a wrong first cut): the first
# version pushed the bone +100 along its LOCAL +Y.  Measured on the delivered
# Centaur_AttackRanged that takes the model's animated bounding box from
# diag 4.41 to 102.48 (23x) from frame 58 on -- anything that frames the animated
# bounds (the bma viewer, and plausibly the engine's own culling / shadow sizing)
# then sees a 100-unit model, and the blend back to Idle drags the arrow across
# 100 units.  The prop therefore goes DOWN IN WORLD SPACE, just far enough to sit
# under the unit's feet (the battlefield ground is opaque, so it is occluded):
# HIDE_OFFSET defaults to 4 KB units, which clears a ~3-unit-tall model, and the
# bounds only grow to ~6.8.  `--hide-dir local` restores the old local-+Y mode.
# Spec + evidence: .trellis/spec/backend/kb-unsupported-features.md §14.
# Set by --hide-scale-zero / --hide-offset / --hide-dir / --hide-eps /
# --hide-binary-min.
HIDE_SCALE_ZERO = False
HIDE_EPS = 0.01        # uniform scale below this counts as "hidden"
HIDE_OFFSET = 4.0      # KB units the prop is pushed (world -Y by default)
HIDE_BINARY_MIN = 0.9  # neighbours of a hidden span must be >= this to convert
HIDE_WORLD_DOWN = True  # False = legacy local +Y offset (bounds explode)

# Elided-component policy (2026-10-17 CORRECTION, spec/gobj-format.md 4.5).
# True  = an elided (`count = 0`) position/quaternion component is 0 (a wholly
#         absent quaternion is (0,0,0,1)).  The scale channel KEEPS its bind
#         fallback -- see the note inside node_local().  This is the corrected
#         reading.
# False = the legacy reading that kept the bind-pose value for every component
#         (wrong: it makes partially specified quaternions non-unit and drags
#         whole subtrees).
# Kept as a switch so the two readings can be A/B compared (out/_hyp6.py swept
# the same policies independently).
FILL_ELIDED_NEUTRAL = True


def node_local(ch, bp, f):
    """Source local ``(pos, quat, scale)`` of one node at frame ``f``.

    An ELIDED component (``count = 0``) takes its NEUTRAL value, **not** the bind
    pose value: 0.0 for a position or quaternion component, 1.0 for the scale, and
    (0,0,0,1) when a whole quaternion is absent.  The exporter only omits a
    component that stays neutral for the whole clip, and the section-2 bind pose
    stores placeholder (neutral) transforms for the helper nodes that are absent
    from the section-1 bone table -- so their bind local is an *absolute* offset
    that must not be used as a fallback.

    2026-10-17 CORRECTION of the earlier "count = 0 means keep the bind" reading
    (spec/gobj-format.md 4.5, "★ 2026-10-17 订正"; the old text is kept there):
      * node 44 `NMA_spine_end_jnt`: keys px=0.0386, qz=-0.1230, qw=0.9924 with
        py/pz/qx/qy elided.  Bind fill -> |q| = 1.25421 (not a quaternion) and the
        normalised ~126 deg error swung its world x from -0.0328 to -0.762, dragging
        its whole subtree (clavicle->arm->hand and the L_Cloth chain, 1.0-1.07).
      * node 5 `NMA_hip_jnt`: px,py,pz,qx,qy,qz present, w elided.  Bind fill gives
        |q| = 1.10100, w = 0 gives |q| = 1.00000.
      * AntonMainMenu/Idle frame 0 then matches the BIND pose to 0.0102 with 0.0% of
        triangle edges distorted; with the bind fill it inflated the extent to
        1.174/1.078/0.890 with 8.2% distorted.
    `bp` is kept for the legacy path below and as a last-resort fallback.
    """
    bpos = bp["pos"] if bp else [0.0, 0.0, 0.0]
    bquat = bp["quat"] if bp else [0.0, 0.0, 0.0, 1.0]
    bscale = bp["scale"] if bp else [1.0, 1.0, 1.0]

    def val(comp, default):
        k = ch.get(comp)
        if not k:
            return default
        v = hermite(k, f)
        return default if v is None else v

    if FILL_ELIDED_NEUTRAL:
        pos = [val("pos.x", 0.0) * SCALE, val("pos.y", 0.0) * SCALE,
               val("pos.z", 0.0) * SCALE]
        quat = norm_quat([val("quat.x", 0.0), val("quat.y", 0.0),
                          val("quat.z", 0.0), val("quat.w", 0.0)])
        # Scale is deliberately NOT part of the correction above.  The proven rule is
        # "a channel whose whole-clip value is a ZERO constant is omitted" (that is why
        # the hip's elided w is 0 and not the identity's 1); a zero *scale* is
        # impossible, so the rule says nothing about an absent scale channel, and a
        # node's non-animated scale is a model property whose only carrier here is the
        # section-2 bind.  Keep the legacy reading (bind) for the scale.
        sc = val("scale", None)
        return pos, quat, [sc, sc, sc] if sc is not None else list(bscale)

    # ---- legacy (pre-2026-10-17) reading, kept for A/B comparison ----
    pos = [val("pos.x", bpos[0]) * SCALE, val("pos.y", bpos[1]) * SCALE,
           val("pos.z", bpos[2]) * SCALE]
    quat = norm_quat([val("quat.x", bquat[0]), val("quat.y", bquat[1]),
                      val("quat.z", bquat[2]), val("quat.w", bquat[3])])
    sc = val("scale", None)
    scale = [sc, sc, sc] if sc is not None else list(bscale)
    return pos, quat, scale


def _scale_samples(ch, fc):
    """Uniform scale of one node sampled at every frame, or None if not animated."""
    k = ch.get("scale")
    if not k or not fc:
        return None
    return [hermite(k, f) for f in range(fc)]


def scale_zero_spans(ch, fc, eps=None, binary_min=None):
    """Inclusive frame spans where the source hides this node with scale -> 0.

    A span is returned only when the switch is BINARY, i.e. the scale right
    before ``start`` (and right after ``end``, when the span does not run to the
    end of the clip) is >= ``binary_min``.  That is how the HoMM6 exporter writes
    "hide this prop": a single key drops to 0 and another brings it back.

    Gradual ramps are rejected on purpose -- `Phoenix/Ability` climbs
    0 -> 0.02 -> 0.14 -> 0.29 -> 1 over 14 bones, `Namtaru` morphs 27 bones the
    same way.  A translation can only pop, so converting a ramp would replace an
    in-place pop with "flies in from far away", which is worse.  See
    .trellis/spec/backend/kb-unsupported-features.md §14.4.
    """
    eps = HIDE_EPS if eps is None else eps
    binary_min = HIDE_BINARY_MIN if binary_min is None else binary_min
    v = _scale_samples(ch, fc)
    if v is None:
        return []
    hidden = [x is not None and x < eps for x in v]
    spans, start = [], None
    for f in range(fc):
        if hidden[f]:
            if start is None:
                start = f
        elif start is not None:
            spans.append((start, f - 1))
            start = None
    if start is not None:
        spans.append((start, fc - 1))
    out = []
    for a, b in spans:
        before = v[a - 1] if a > 0 else None
        after = v[b + 1] if b + 1 < fc else None
        if ((before is None or before >= binary_min)
                and (after is None or after >= binary_min)):
            out.append((a, b))
    return out


def _frame_ranges(frames):
    """[58,59,60,70] -> [(58, 60), (70, 70)] (for the build log)."""
    out, start, prev = [], None, None
    for f in frames:
        if start is None:
            start = prev = f
        elif f == prev + 1:
            prev = f
        else:
            out.append((start, prev))
            start = prev = f
    if start is not None:
        out.append((start, prev))
    return out


def _ancestor_hidden(plan, bones, j, f):
    """True when an ancestor of bone ``j`` is already offset at frame ``f``.

    The engine accumulates the palette down the chain, so a hidden parent already
    carries its whole subtree; offsetting the child as well would move it twice
    (200 units instead of 100).  `bones` is topologically ordered, so an ancestor
    is always processed before its descendants.
    """
    p = bones[j].get("parent", -1)
    while 0 <= p < len(bones):
        if (p, f) in plan:
            return True
        p = bones[p].get("parent", -1)
    return False


def hide_scale_zero_plan(bones, anim, eps=None, binary_min=None):
    """-> ({(bone_index, frame): True}, report): bones to translate-hide.

    ``report`` is ``[(bone_name, node, spans), ...]`` so every applied switch is
    visible in the build log instead of being a silent change.  A bone whose
    ancestor is hidden on the same frame is left to inherit that offset.
    """
    fc = anim.get("frame_count") or 0
    cm = channel_map(anim)
    plan = {}
    report = []
    for j, b in enumerate(bones):
        n = b.get("node")
        if n is None or not fc:
            continue
        spans = scale_zero_spans(cm.get(n) or {}, fc, eps, binary_min)
        if not spans:
            continue
        kept = []
        for a, b2 in spans:
            frames = [f for f in range(a, b2 + 1)
                      if not _ancestor_hidden(plan, bones, j, f)]
            for f in frames:
                plan[(j, f)] = True
            kept.extend(_frame_ranges(frames))
        if kept:
            report.append((j, b.get("name"), n, kept))
    return plan, report


def hide_gate(bma_path, bones, plan):
    """Check the hide entries against the .bma they will be played on.

    Only ONE hard check, because the source semantics makes the other one
    unnecessary:

      * Weight purity (VETO).  The vertices the target dominates must carry a
        single-bone weight; if they are shared with a bone that stays put, they
        are dragged halfway and the surface is stretched into a spike instead of
        moving as a rigid piece (measured: Skeleton `node_69` 50 blended
        vertices, SkeletonUpgrade `node_1` 37).
      * Subtree geometry (INFO only).  A collapsed scale multiplies down the
        whole subtree, so in the source EVERY descendant of the bone vanishes --
        translating the parent carries exactly the same geometry away, which is
        faithful, not a side effect.  (Earlier revision vetoed here; that was
        wrong and is recorded as a correction in the spec, §14.4.)  The carried
        vertex count is reported so an unexpectedly huge subtree is visible in
        the log.

    Returns ``(plan, dropped, info)``: ``dropped`` / ``info`` are
    ``[(bone_name, text), ...]``.
    """
    import numpy as np

    root = os.path.abspath(os.path.join(HERE, "..", ".."))
    lib = os.path.join(root, "gui", "bma-viewer", "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import bma_model as BM      # noqa: E402  (numpy-only data layer)

    m = BM.Model(bma_path)
    names = list(m.bone_names)
    if len(names) != len(bones):
        raise SystemExit("[hide-gate] %s has %d bones, the .bsa being built has %d "
                         "-- the .bma and .bsa do not match"
                         % (os.path.basename(bma_path), len(names), len(bones)))
    dom = np.asarray(m.dom)
    gw = np.asarray(m.gw)
    hid = {}
    for (j, f) in plan:
        hid.setdefault(j, set()).add(f)

    # subtree lookup over the .bma chain
    kids = {}
    for j in range(len(names)):
        kids.setdefault(int(m.parents[j]), []).append(j)

    def sub(j):
        out, stack = [], [j]
        while stack:
            i = stack.pop()
            out.append(i)
            stack.extend(kids.get(i, []))
        return out

    dropped = []
    info = []
    for j in sorted(hid):
        name = names[j]
        own = np.where(dom == j)[0]
        st = sub(j)
        carried = sum(int((dom == d).sum()) for d in st)
        if len(st) > 1:
            info.append((name, "carries %d vertices over %d bones (subtree)"
                         % (carried, len(st))))
        blended = int((gw[own].max(axis=1) < 250).sum()) if len(own) else 0
        if blended:
            dropped.append((name, "%d of %d vertices are blended with another bone "
                                  "(would stretch, not translate)"
                             % (blended, len(own))))
            for f in list(hid[j]):
                plan.pop((j, f), None)
    return plan, dropped, info


def build_frames(bones, anim, bind_pose, parents, hide_plan=None):
    """-> (frames, stats); ``frames[f][j] = (pos, quat)`` for KB slot ``j``.

    Each frame composes the SOURCE world of every §2 node (G2's SRT composition)
    and then projects it onto the KB bone chain with `engine_pose` -- so a bone
    whose KB parent is not its source parent (table mode) is baked, and a bone
    whose source parent chain carries scale keeps exact positions.

    ``hide_plan`` (from `hide_scale_zero_plan`) marks ``(bone_index, frame)``
    pairs where the source hides the bone by scale -> 0; those slots get
    HIDE_OFFSET added to their local pos.  Adding it to the *parent* slot is what
    carries the whole subtree along, which is exactly what the source got from a
    collapsed scale.  Balanced by construction: the plan is a dict, so no bone is
    ever offset twice.
    """
    fc = anim.get("frame_count") or 0
    cm = channel_map(anim)
    frames = []
    for f in range(fc):
        locs = []
        for i in range(len(parents)):
            bp = bind_pose[i] if i < len(bind_pose) else None
            pos, quat, sc = node_local(cm.get(i) or {}, bp, f)
            locs.append({"pos": pos, "scale": sc, "quat": quat})
        world = BV.compose_all(locs, parents, "SRT")
        slots, worlds = engine_pose(bones, lambda n: world[n])
        if hide_plan:
            for j in range(len(slots)):
                if (j, f) not in hide_plan:
                    continue
                pos, quat = slots[j]
                if HIDE_WORLD_DOWN:
                    # translate in WORLD space, so the prop always ends up below
                    # the unit regardless of how its bone is oriented
                    p = bones[j].get("parent", -1)
                    wp = worlds[p] if 0 <= p < len(worlds) else _IDENT
                    d = _qrot(_qconj(wp["quat"]), [0.0, -HIDE_OFFSET, 0.0])
                    slots[j] = ([pos[k] + d[k] for k in range(3)], quat)
                else:
                    slots[j] = ([pos[0], pos[1] + HIDE_OFFSET, pos[2]], quat)
        frames.append(slots)
    stats = {"frames": fc, "bones": len(bones),
             "channels": len(anim.get("bones") or []),
             "groups": len({c["group"] for c in (anim.get("bones") or [])}),
             "skipped_nodes": [b.get("node") for b in bones
                               if b.get("node") is None]}
    return frames, stats


def scale_deviation(bones, anim, bind_pose, parents, frames_max=24):
    """Max |animated/bind accumulated scale - 1| over nodes and sampled frames.

    This -- not the per-node *local* scale -- is the quantity the engine needs to
    match, because the accumulated scales cancel in `W @ inv(B)`.  AntonMainMenu
    even relocates its 0.864 factor between nodes, so local scales differ while
    the accumulated ones agree.
    """
    nodes = [b.get("node") for b in bones]
    src_parents = [0xFFFF if n is None else parents[n] for n in nodes]
    # node index -> bone index, so the composed world can be read back
    bone_of_node = {n: j for j, n in enumerate(nodes) if n is not None}
    cm = channel_map(anim)
    fc = anim.get("frame_count") or 0
    if not fc:
        return 0.0, None
    step = max(1, fc // frames_max)
    worst = 0.0
    where = None
    for f in range(0, fc, step):
        loc = []
        for j, n in enumerate(nodes):
            if n is None:
                loc.append({"pos": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0],
                            "quat": [0.0, 0.0, 0.0, 1.0]})
                continue
            bp = bind_pose[n] if n < len(bind_pose) else None
            pos, quat, sc = node_local(cm.get(n) or {}, bp, f)
            loc.append({"pos": pos, "scale": sc, "quat": quat})
        # compose with the ENGINE chain (bone parents), which is what the engine
        # will accumulate
        chain = [loc[j]["scale"] for j in range(len(loc))]
        acc = [None] * len(loc)

        def get(j):
            if acc[j] is None:
                p = bones[j].get("parent", -1)
                if 0 <= p < len(loc):
                    a = get(p)
                    acc[j] = [a[k] * chain[j][k] for k in range(3)]
                else:
                    acc[j] = list(chain[j])
            return acc[j]

        for j in range(len(loc)):
            get(j)
            bsc = bones[j]["world"]["scale"]
            for k in range(3):
                if abs(bsc[k]) > 1e-9:
                    r = abs(acc[j][k] / bsc[k] - 1.0)
                    if r > worst:
                        worst = r
                        where = (anim.get("name"), f, bones[j].get("name"),
                                 round(acc[j][k], 5), round(bsc[k], 5))
    return worst, where


# ---------------------------------------------------------------- main
def safe(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def main():
    global SCALE, HIDE_SCALE_ZERO, HIDE_OFFSET, HIDE_EPS, HIDE_BINARY_MIN
    global HIDE_WORLD_DOWN
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("gobj")
    ap.add_argument("-o", "--outdir", required=True)
    ap.add_argument("--anim", default=None,
                    help="only this animation (default: all)")
    ap.add_argument("--bones", choices=("nodes", "table"), default="nodes",
                    help="skeleton mode; must match the .bma you ship (nodes is "
                         "the default and the only mode where every animated node "
                         "is a bone)")
    ap.add_argument("--list", action="store_true", help="list animations and exit")
    ap.add_argument("--allow-undecodable", action="store_true",
                    help="write clips whose es8 channels carry no usable PROP(id=4) "
                         "scale as static instead of failing (default: fail -- a "
                         "frozen BSA is a wrong deliverable, see spec 9.8)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="uniform scale (HoMM6 units -> KB units; default 1.0)")
    ap.add_argument("--hide-scale-zero", action="store_true",
                    help="convert source 'hide by scale -> 0' (binary switches "
                         "only) into a bone translation of --hide-offset; KB has no "
                         "scale channel (spec/backend/kb-unsupported-features.md "
                         "§14)")
    ap.add_argument("--hide-offset", type=float, default=HIDE_OFFSET,
                    help="KB units the hidden prop is pushed (default %g)"
                         % HIDE_OFFSET)
    ap.add_argument("--hide-dir", choices=("down", "local"), default="down",
                    help="down = push the prop straight down in world space so the "
                         "ground occludes it (default); local = legacy +Y in the "
                         "bone's own frame (blows the animated bounds up ~23x)")
    ap.add_argument("--hide-eps", type=float, default=HIDE_EPS,
                    help="uniform scale below this counts as hidden (default %g)"
                         % HIDE_EPS)
    ap.add_argument("--hide-binary-min", type=float, default=HIDE_BINARY_MIN,
                    help="a hidden span is converted only if the scale just "
                         "before/after it is >= this (default %g)" % HIDE_BINARY_MIN)
    ap.add_argument("--hide-bma", default=None,
                    help="the .bma built from the same skeleton; enables the "
                         "isolation gate (subtree geometry must be hidden too, and "
                         "the bone's vertices must be single-weighted)")
    args = ap.parse_args()
    SCALE = float(args.scale or 1.0)
    HIDE_SCALE_ZERO = bool(args.hide_scale_zero)
    HIDE_OFFSET = float(args.hide_offset)
    HIDE_WORLD_DOWN = (args.hide_dir == "down")
    HIDE_EPS = float(args.hide_eps)
    HIDE_BINARY_MIN = float(args.hide_binary_min)

    d, st, secs = C.load(args.gobj)
    bones, _byte_to_bone = C.build_bones(d, secs, args.bones)
    sk = X.extract_skeleton(d, secs[16], secs[32])
    bind_pose = sk.get("bind_pose") or []
    parents = sk.get("parents") or []
    anims = X.extract_animations(d, secs[32])
    model = os.path.splitext(os.path.basename(args.gobj))[0]

    if args.list:
        for a in anims:
            print("%-32s frames=%-4s channels=%-5d groups=%d"
                  % (a["name"], a["frame_count"], len(a.get("bones") or []),
                     len({c["group"] for c in (a.get("bones") or [])})))
        return 0

    if not anims:
        print("[warn] no animations in %s" % args.gobj)
        return 0
    if len(bones) > 255:
        print("[warn] %d bones -- KB vertex bone indices are u8 (max 255)" % len(bones))

    os.makedirs(args.outdir, exist_ok=True)
    n_written = 0
    n_scale = 0
    bad = X.undecodable_channels(anims)
    if bad:
        msg = "; ".join("%s: %d channel(s)" % (n, k) for n, k in bad)
        if not args.allow_undecodable:
            raise SystemExit(
                "[error] undecodable animation channels (no usable PROP(id=4) "
                "dequantisation scale): %s\n"
                "        refusing to write a frozen BSA (spec/gobj-format.md 9.8); "
                "pass --allow-undecodable to degrade explicitly." % msg)
        print("[warn] undecodable animation channels written as static: %s" % msg)
    for a in anims:
        if args.anim and a["name"] != args.anim:
            continue
        hide_plan, hide_report = ({}, [])
        if HIDE_SCALE_ZERO:
            hide_plan, hide_report = hide_scale_zero_plan(bones, a)
            if hide_plan and args.hide_bma:
                hide_plan, dropped, info = hide_gate(args.hide_bma, bones, hide_plan)
                for bname, why in dropped:
                    print("  [hide-gate] %-26s %-10s DROPPED: %s"
                          % (a["name"], bname, why))
                if not args.quiet:
                    for bname, msg in info:
                        print("  [hide-gate] %-26s %-10s %s"
                              % (a["name"], bname, msg))
            elif hide_plan and not args.hide_bma:
                print("  [hide-gate] %s: --hide-bma not given, isolation checks "
                      "SKIPPED" % a["name"])
            live = {j for (j, _f) in hide_plan}
            for j, bname, node, spans in hide_report:
                if not args.quiet and j in live:
                    print("  [hide] %-28s %-10s node %-4d frames %s -> %s %g"
                          % (a["name"], bname, node,
                             ",".join("%d-%d" % s for s in spans),
                             "world -Y" if HIDE_WORLD_DOWN else "local +Y",
                             HIDE_OFFSET))
        frames, stats = build_frames(bones, a, bind_pose, parents, hide_plan)
        if not frames:
            print("[warn] %s: no frames" % a["name"])
            continue
        header = {"version_lo": 0, "version_hi": 2,
                  "label_anim_header": 0x00146521, "reserved": 0,
                  "bone_count": len(bones)}
        out = os.path.join(args.outdir, "%s_%s.bsa" % (safe(model), safe(a["name"])))
        BI.write_bsa(out, header, frames)
        n_written += 1
        dev, where = scale_deviation(bones, a, bind_pose, parents)
        note = ""
        if dev > 1e-3:
            n_scale += 1
            if hide_plan:
                note = ("  [scale %.3f at %s] animation scales -> binary hide spans "
                        "translated instead (--hide-scale-zero)" % (dev, where))
            else:
                note = "  [scale %.3f at %s] animation scales; KB slots cannot carry it" % (
                    dev, where)
        if not args.quiet:
            print("%-34s frames=%-4d bones=%-4d groups=%-4d -> %s (%d B)%s"
                  % (a["name"], stats["frames"], stats["bones"], stats["groups"],
                     os.path.basename(out), os.path.getsize(out), note))
    if not args.quiet:
        print("[ok] %d .bsa written to %s%s"
              % (n_written, args.outdir,
                 "; %d clip(s) animate scale (dropped)" % n_scale if n_scale else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
