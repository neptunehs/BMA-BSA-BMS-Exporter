#!/usr/bin/env python3
"""gobj_to_bma.py -- map a HoMM6 `.gobj` model onto a King's Bounty `.bma`.

This tool is the *mapping* layer: it reads a `.gobj` with `tools/gobj_parse.py`
+ `tools/gobj_extract.py` and feeds the existing, in-game-verified writer
`scripts/bma_writer.py` (imported read-only -- this tool never edits it).

Mapping decisions (all evidence-backed; see notes/04-gobj-to-bma-mapping.md):

  mesh          every geometry element (§1.0x2020 -> SElement[]) is concatenated
                into ONE vertex/index buffer, exactly like KB's single-group
                BMA.  Submesh (`SBatch`) ranges become per-vertex `mat`.
  winding       NOT inverted: both games put the engine front face on the same
                side, `dot(cross(v1-v0,v2-v0), n) < 0`.  HoMM6 stores `dot<0`
                (Centaur 0.01%, AntonMainMenu 0.07%, Anton 0.55% of triangles
                with `dot>0`) and every stock KB asset is `dot<0` as well
                (660-file pack: max 0.95%, median 0.00%; KB heroes 0.00-0.16%).
                The stored order is therefore kept verbatim; `--flip-winding`
                exists only as an escape hatch.  See notes/04 §2 (2026-10-18
                correction: flipping produced `dot>0` and the in-game symptom
                "face see-through", exactly the class of bug recorded in
                docs/winding-render-fix-2026-09-29.md).
  materials     one `k_diffuse` block per §3 material slot.  `k_diffuse` is the
                engine's SINGLE-sided material, so the winding above decides
                whether the skin or the inner wall is drawn -- this is why the
                winding had to be fixed rather than masked with a double-sided
                shader.
  axes          NO mirror: both games are Y-up, left = +X, and the toe of the
                left foot points the same way (-Z) in HoMM6 (`NMA_lf_ball_jnt`
                z = -0.121 vs ankle -0.056) and in KB (`bip01 l foot` z = +0.060
                vs ankle +0.144).  `--mirror-z` exists only as an escape hatch.
  skeleton      `--bones table` (default): one BMA bone per §1.0x2030 bone-table
                entry (the engine's own skin list).  The vertex 4x u8 indices are
                then BMA bone indices *verbatim* (no remap).  `--bones nodes`
                emits one bone per §2 node instead (full animation hierarchy).
                Parent = nearest ancestor that is also a bone (nodes: identity).
  bind matrix   §1.0x2030 stores the INVERSE of the composed world bind transform
                as a TRS (G2).  KB stores `inv(world_bind)` transposed (row-vector
                layout: rotation rows at 0/4/8, translation at 12..14) -- see
                spec/backend/bma-format.md "Bind Convention".  We therefore write
                `transpose(diag(scale) * R(quat) | pos)`.
  weights       HoMM6 float4 (sums to 1.0000 on every vertex) -> KB packed
                DWORD of 4 x u8 (each lane rounded, largest lane absorbing the
                rounding remainder so the four lanes sum to 255; 0 stays 0).
                A mesh whose source weights are ALL zero (HoMM6 rigid parts:
                weapons, props, doors/bridges) is written as a KB rigid part
                instead: every vertex 100% on ONE bone (weight 255), because
                the engine's skinning VS multiplies each lane by its weight and
                a zero-weight vertex collapses to the origin (bma-format.md
                "整件无权重 ⇒ 不可渲染；刚性件必须写成单影响加权").

Usage:
    python -B tools/gobj_to_bma.py <file.gobj> -o out.bma [options]

Options:
    -o/--out FILE      output .bma
    --bones {table,nodes}   bone list source (default: table)
    --diffuse NAME     diffuse texture name written into the material block
    --specular NAME    non-empty -> k_specularenvspecmask material
    --env NAME         environment map (only with --specular)
    --no-flip-winding  keep the stored winding
    --mirror-z         mirror positions/normals z -> -z (escape hatch)
    --no-partition     single 16-slot palette (KB warns for >16 bones)
    --dump-alpha FILE  also write the intermediate alpha JSON
    --dump-obj FILE    also write a WaveFront OBJ for inspection
    --check            read the result back with scripts/bms_reader.py
    --quiet            less chatter
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import gobj_parse as G          # noqa: E402
import gobj_extract as X        # noqa: E402
import gobj_bind_validate as BV  # noqa: E402

import bma_writer as BW          # noqa: E402  (read-only use)
from bms_writer import ObjData   # noqa: E402


# ---------------------------------------------------------------- helpers
# KB engine limit on the bone table.  `sub_69A410` keeps its bone->group map in a
# 256-entry stack array (`local_410[256]`, memset 0x400 -- bma-format.md 398) and
# Pass 1/Pass 3 loop over `skeleton.bone_count`, so a larger table is an
# out-of-bounds stack access; the per-vertex bone byte is a u8 as well, with 255
# reserved as the "no influence" sentinel.  255 bones (indices 0..254) is the
# largest table that stays inside both limits.
KB_MAX_BONES = 255


def bone_matrix(pos, scale, quat):
    """KB bind matrix (16 floats) from HoMM6's stored inverse-bind TRS.

    HoMM6 stores M3^-1 = diag(scale) * R(quat) with translation `pos`
    (column-vector convention; verified by tools/gobj_bind_validate.py).
    KB stores the *transpose* of that matrix (row-vector layout with the
    translation in the last row) -- spec/backend/bma-format.md.
    """
    R = BV.qmat(tuple(quat))
    L = [[scale[i] * R[i][j] for j in range(3)] for i in range(3)]
    return [L[0][0], L[1][0], L[2][0], 0.0,
            L[0][1], L[1][1], L[2][1], 0.0,
            L[0][2], L[1][2], L[2][2], 0.0,
            pos[0], pos[1], pos[2], 1.0]


def packed_weights(w4):
    """float4 (sum 1.0) -> KB packed DWORD of 4 x u8 lanes.

    All-zero stays all-zero; the caller must NOT ship such a vertex in a BMA
    (see ``build_mesh``'s rigid-part branch): the engine's skinning VS is
    ``pos = sum(lane) matrix[slot_lane] * weight_lane * v0``
    (``shader/exe_shader_00EE4E70.vso.txt:8-27``), so four zero weights put every
    vertex at the origin and the mesh disappears.  KB expresses a rigid part as
    "100% on one bone" (90/806 original BMAs: ``bones_per_vert=1``,
    ``palette[0]=last box bone``), never as a weightless vertex
    (``bma-format.md`` "整件无权重 ⇒ 不可渲染").  Otherwise the four lanes sum to
    exactly 255, with the rounding remainder absorbed by the largest lane.
    """
    if not any(w > 0.0 for w in w4):
        return 0
    lanes = [0, 0, 0, 0]
    for i in range(4):
        w = w4[i]
        lanes[i] = 0 if w <= 0.0 else max(1, min(255, int(round(w * 255.0))))
    diff = 255 - sum(lanes)
    if diff:
        j = max(range(4), key=lambda i: lanes[i])
        lanes[j] = max(0, min(255, lanes[j] + diff))
    return lanes[0] | (lanes[1] << 8) | (lanes[2] << 16) | (lanes[3] << 24)


def load(path):
    d = open(path, "rb").read()
    recs, st = G.parse_region(d, *G.body_range(d), 1)
    if recs is None:
        raise SystemExit("parse failed: %s" % st)
    secs = X.find_secs(recs)
    return d, st, secs


def mesh_of(d, secs):
    m = X.extract_mesh(d, secs[16])
    geo = m["geometry"]
    X.attach_buffers(d, m, geo)
    return m, geo


def block_table_bases(m, geo):
    """每个几何块的骨表号数组 = `§1.id=16` descriptor 条目的 `CArray<u16>`。

    spec/gobj-format.md 4.2.1 v2.11（2026-10-19）。引擎侧证据：
      * `sub_A3F940`（0x00A3F940）= §1.id=16 读取器，条目步长 **0x18**；
      * `sub_A3EEF0`（0x00A3EEF0）= 单条目读取器：+0x00/+0x04/+0x08 u32、
        +0x0C u16、**+0x10 = CArray<u16>（读取器 0x00A3DBF0）**；
      * 全库 1983 个模型：数组为空时子网格 flags 恒为 0xFFFF；非空时
        `flags < len(list)` 恒成立，且多元素数组必为 `[0,1,...,n-1]`。
    使用方式：`表号 = list[flags]`；descriptor 数与块数不等时返回 None（退回旧规则）。
    """
    descs = (m or {}).get("descriptor_entries") or []
    if not geo:
        return None
    if len(descs) == len(geo):
        return [e.get("list") for e in descs]
    if len(descs) < len(geo):
        # descriptor 只覆盖**第一个几何对象**的块（spec §4.1 v2.12，1994/1994 成立）；
        # 第 2..N 个对象的块没有自己的 descriptor ⇒ 返回 None，build_mesh 退回
        # SBatch.flags（数据检验：14 个多对象模型的 39 个子网格，两条规则都 0 越界，
        # 且这些 list 全是恒等 [0..n-1]，数值等价）。
        return [e.get("list") for e in descs] + [None] * (len(geo) - len(descs))
    return None


# ---------------------------------------------------------------- skeleton
def _inv_bind_world(t):
    """Invert section 1's stored INVERSE-bind TRS -> the bone's world bind TRS.

    Section 1 stores ``M3^-1 = diag(scale) * R(quat)`` with translation ``pos``
    (G2 closed 2026-10-16, spec 4.3), so the world bind is
    ``M = (M3^-1)^-1 = [[R(q)^T diag(1/s), -(R(q)^T diag(1/s)) pos], [0, 1]]``:
    rotation ``conj(quat)``, scale ``1/scale``, and
    ``pos_w[i] = -sum_j R[j][i] * pos[j] / scale[j]`` (column convention).
    """
    s = t.get("scale") or [1.0, 1.0, 1.0]
    q = t.get("quat") or [0.0, 0.0, 0.0, 1.0]
    p = t.get("pos") or [0.0, 0.0, 0.0]
    R = BV.qmat(tuple(q))
    s_inv = [1.0 / v if abs(v) > 1e-12 else 0.0 for v in s]
    pw = [-sum(R[j][i] * p[j] * s_inv[j] for j in range(3)) for i in range(3)]
    return {"pos": pw, "scale": s_inv, "quat": list(BV.qconj(tuple(q)))}


def _unit_bind_matrix(w):
    """KB bind from a world bind TRS, scale stripped (bma-format.md 600-654).

    ``bind = [R_wb | -(R_wb . T_wb); 0 | 1]`` -- the world bind's ROTATION and the
    inverse's translation.  The engine builds the per-frame local with
    ``D3DXMatrixTransformation(..., NULL /*scale*/, ..., &rot, &trans)``
    (sub_69A410 Pass 1, bma-format.md 366), so a scale left in the bind is never
    cancelled by the animation and deforms the mesh at rest: measured on
    AntonMainMenu the palette-identity error is 1.73 with the scale kept in the
    bind, 0.15 with the bind fixed but the slot translations unscaled, and 6e-6
    with both fixes (tools/gobj_bma_roundtrip.py --palette).
    """
    q = list(BV.qconj(tuple(w["quat"])))
    t = w["pos"]
    R = BV.qmat(tuple(w["quat"]))
    p = [-sum(R[j][i] * t[j] for j in range(3)) for i in range(3)]
    return bone_matrix(p, [1.0, 1.0, 1.0], q)


def _topo_order(raw):
    """Parent-before-child order (stable).  Section 2's parent array is NOT
    topological: a child routinely has a higher index than its parent
    (AntonMainMenu: 19 such pairs, up to 53 in Airini_mounted)."""
    n = len(raw)
    order = []
    state = [0] * n

    def visit(i, depth=0):
        if state[i] or depth > 4096:
            return
        state[i] = 1
        p = raw[i].get("parent")
        if p is not None and 0 <= p < n and p != i:
            visit(p, depth + 1)
        state[i] = 2
        order.append(i)

    for i in range(n):
        visit(i)
    return order


def _synth_bone(name, parent):
    """One identity KB root-chain bone (no source node, no vertices)."""
    head = [0.0, 0.0, 0.0]
    tail = [0.0, 0.05, 0.0]
    return {
        "name": name, "parent": parent, "node": None,
        "world": {"pos": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0],
                  "quat": [0.0, 0.0, 0.0, 1.0]},
        "v_start": head, "v_end": tail, "bs_center": [0.0, 0.025, 0.0],
        "bs_range": 0.05, "flags": 0,
        "matrix": bone_matrix([0.0, 0.0, 0.0], [1.0, 1.0, 1.0],
                              [0.0, 0.0, 0.0, 1.0]),
    }


# KB root chain, in slot order after bone 0.  Stock skeleton (measured on
# models/bowman.bma, models/1amelie1.bma): 0 "scene root" (parent -1) /
# 1 "rootdummy" / 2 "dummy01" / 3 "bip01" = the body root every deforming bone
# descends from (subtree 50, 0 vertices).  Slots 1-3 are identity and unweighted.
#
# Why we mirror it (2026-10-18, notes/04 §14): the engine only validates bone
# COUNT (sub_812C30, bma-format.md) and never name-matches these three names
# (sub_69BB90, kb.exe.c:2521147-2521217), but the KB locomotion tooling addresses
# them BY INDEX -- scripts/locomotion_normalize.py:65-66
# "WALK_BONE = 3  # generator contract: [3 dummies][target bones...]", and its
# zero-drift sum `world = bone1.z + bone2.z + bone3.z` (L67) only holds when
# 1 -> 2 -> 3 is a chain.  With a single synthetic root our slot 1-3 were a
# 5-bone HoMM6 side branch (0 vertices), so every root write landed nowhere.
KB_PREFIX = ("rootdummy", "dummy01", "bip01")
# Every source root hangs off this slot (the KB "body root").
KB_ROOT_INDEX = 3


def _synth_prefix():
    """-> the 4 identity bones that precede every source bone."""
    bones = [_synth_bone("scene root", -1)]
    for i, nm in enumerate(KB_PREFIX, start=1):
        bones.append(_synth_bone(nm, i - 1))
    return bones


def build_bones(d, secs, mode, scale=1.0):
    """-> (bones_list, byte_to_bone) with KB-shaped bone dicts.

    ``byte_to_bone`` is keyed by the section-1 ``SRefTransform[]`` index -- the
    per-vertex ``u8`` at offset 44 -- and valued by the emitted KB bone index.

    Engine constraints honoured here (bma-format.md 382-417): exactly one root,
    at index 0, and ``0 <= parent[i] < i`` for every ``i > 0`` -- Pass 1/Pass 3 of
    ``sub_69A410`` read ``local_410[parent]`` unguarded, so a violation is a crash,
    not a wrong pose.  Section 2's parent array satisfies neither (measured: 2..9
    roots and up to 53 parent>=child pairs per model), so the bones are sorted
    topologically and every source root is hung off the KB body root at slot 3
    (``bip01``), behind the 4-bone KB root chain -- see ``KB_PREFIX`` above and
    notes/04-gobj-to-bma-mapping.md S14 (2026-10-18).

    Each bone dict also carries ``node`` (its section-2 node index, or None for
    the synthetic root) and ``world`` (its composed bind world TRS); the BSA
    converter needs both to line animation channels up with slots.
    """
    sk = X.extract_skeleton(d, secs[16], secs[32])
    parents = sk.get("parents") or []
    names = sk.get("names") or []
    bp = sk.get("bind_pose") or []
    # Uniform model scale: HoMM6 units -> KB units (see notes/05, scale factor).
    if scale and abs(scale - 1.0) > 1e-9:
        bp = [{"pos": [x * scale for x in (p.get("pos") or [0, 0, 0])],
               "scale": list(p.get("scale") or [1, 1, 1]),
               "quat": list(p.get("quat") or [0, 0, 0, 1])}
              for p in bp]
    world = BV.compose_all(bp, parents, "SRT") if bp and parents else []

    table = sk.get("bones") or []          # §1.0x2030 entries, in file order
    node_of = [b.get("node") for b in table]

    def wpos(i):
        return world[i]["pos"] if i is not None and i < len(world) else [0.0, 0.0, 0.0]

    def nm(i):
        if i is not None and i < len(names) and names[i]:
            return names[i]
        return "node_%s" % i

    def _raw_for(m):
        """Bone list for one mode -> ``(raw, src_map)``."""
        raw = []
        if m == "table":
            # one KB bone per §1 bone-table entry; parent = nearest ancestor bone
            node_to_raw = {}
            for bi, n in enumerate(node_of):
                if n is not None:
                    node_to_raw.setdefault(n, bi)
            for bi, ent in enumerate(table):
                n = ent.get("node")
                t = ent.get("transform") or {"pos": [0, 0, 0], "scale": [1, 1, 1],
                                             "quat": [0, 0, 0, 1]}
                # nearest ancestor that is itself a bone
                par = -1
                p = parents[n] if (n is not None and n < len(parents)) else 0xFFFF
                guard = 0
                while p != 0xFFFF and guard < 512:
                    if p in node_to_raw and node_to_raw[p] != bi:
                        par = node_to_raw[p]
                        break
                    p = parents[p] if p < len(parents) else 0xFFFF
                    guard += 1
                w = _inv_bind_world(t)
                # Table binds still come from section 1, but the derived
                # world-bind translation must share the model scale used by
                # vertices and BSA translations (gobj-format.md v2.13).
                if scale and abs(scale - 1.0) > 1e-9:
                    w["pos"] = [x * scale for x in w["pos"]]
                raw.append({"name": nm(n), "node": n, "parent": par,
                            "world": w})
            return raw, node_to_raw
        # mode == "nodes": one KB bone per §2 node
        for i in range(len(parents)):
            p = parents[i]
            w = (world[i] if i < len(world)
                 else {"pos": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0],
                       "quat": [0.0, 0.0, 0.0, 1.0]})
            raw.append({"name": nm(i), "node": i,
                        "parent": -1 if p in (None, 0xFFFF) else p, "world": w})
        return raw, {i: i for i in range(len(parents))}

    raw, src_map = _raw_for(mode)
    prefix = _synth_prefix()
    prefix_n = len(prefix)
    if mode == "nodes" and len(raw) + prefix_n > KB_MAX_BONES:
        if len(raw) + 1 <= KB_MAX_BONES:
            # Keep the node-faithful skeleton: dropping the 3 root dummies is a
            # far smaller change than switching to table mode, which bakes
            # skipped ancestors and hands the model a different bone set
            # (measured: 254 -> 209 bones on SanctuaryMaleMight*_mounted).
            print("[warn] %d node bones + the 4-bone KB root chain would be %d > "
                  "%d: keeping node mode with the bare 'scene root' shape"
                  % (len(raw), len(raw) + prefix_n, KB_MAX_BONES))
            prefix = prefix[:1]
            prefix_n = 1
        else:
            # sub_69A410 keeps its bone->group map in a 256-entry stack array
            # (`local_410[256]`, memset 0x400 -- bma-format.md 398) and Pass 1/Pass 3
            # loop over skeleton.bone_count, so more than 256 bones is out of bounds;
            # the per-vertex bone byte is a u8 as well (255 = "no influence").
            # `table` mode is bounded by the §1 bone table (corpus max 254) and is
            # exact now that engine_pose bakes skipped ancestors.
            print("[warn] %d section-2 nodes -> %d KB bones, over the engine limit "
                  "of %d: using table mode (%d bones) instead"
                  % (len(raw), len(raw) + prefix_n, KB_MAX_BONES,
                     len(table) + prefix_n))
            mode = "table"
            raw, src_map = _raw_for("table")
    if len(raw) + prefix_n > KB_MAX_BONES:
        # 255-cap exception (notes/04 S14.15).  The u8 per-vertex bone index
        # cannot address more than 255, so an at-cap model has no room for the
        # 3-bone KB root chain.  Keep the model buildable with the bare
        # "scene root" shape (the pre-2026-10-18 layout) instead of failing --
        # its root lanes then are slot 0, which `resolve_root_chain()` finds
        # through the hierarchy tier anyway.
        if len(raw) + 1 > KB_MAX_BONES:
            raise ValueError("%d bones exceeds the KB engine limit of %d"
                             % (len(raw) + 1, KB_MAX_BONES))
        print("[warn] %d bones at the %d limit: KB root chain would need %d -- "
              "emitting the bare 'scene root' shape for this model"
              % (len(raw), KB_MAX_BONES, len(raw) + prefix_n))
        prefix = prefix[:1]
        prefix_n = 1
    root_idx = prefix_n - 1

    order = _topo_order(raw)
    remap = {old: new for new, old in enumerate(order, start=prefix_n)}
    bones = list(prefix)
    for old in order:
        b = raw[old]
        n = b["node"]
        head = wpos(n)
        tail = [head[0], head[1] + 0.05, head[2]]
        # point at the first child bone if there is one
        for ci, cp in enumerate(parents):
            if cp == n and ci in src_map and src_map[ci] != old:
                cw = wpos(ci)
                v = [cw[k] - head[k] for k in range(3)]
                ln = math.sqrt(sum(x * x for x in v))
                if ln > 1e-6:
                    tail = [head[k] + v[k] / ln * max(0.02, ln * 0.5)
                            for k in range(3)]
                break
        par = b["parent"]
        bones.append({
            "name": b["name"],
            # every source root hangs off the KB body root (slot 3, or slot 0
            # in the 255-cap fallback)
            "parent": remap[par] if (par is not None and 0 <= par < len(raw)
                                     and par != old) else root_idx,
            "node": n,
            "world": b["world"],
            "v_start": head,
            "v_end": tail,
            "bs_center": [(head[k] + tail[k]) * 0.5 for k in range(3)],
            "bs_range": max(0.05, math.dist(head, tail) * 0.5 + 0.05),
            "flags": 0,
            "matrix": _unit_bind_matrix(b["world"]),
        })
    # The per-vertex ``u8`` at offset 44 is an index into the section-1
    # ``SRefTransform[]`` table, and that entry's ``u16[0]`` is the section-2 node
    # it drives (spec/gobj-format.md G7 / S4.2 / S5.3: vertex 4x u8 -> the
    # section-1 bone table -> u16[0] node -> the section-2 parent array).  The
    # lookup is therefore keyed by the TABLE INDEX, never by the node -- keying
    # it by node silently resolves the byte to whatever node happens to share
    # its number (always, in `nodes` mode) and otherwise emits the 255 sentinel
    # on a weighted lane, which the spec records as impossible in the source
    # data (gobj-format.md:746).  See notes/04-gobj-to-bma-mapping.md S4 / S10
    # (2026-10-17 correction).
    byte_to_bone = {}
    for t, ent in enumerate(table):
        r = t if mode == "table" else src_map.get(ent.get("node"))
        if r in remap:
            byte_to_bone[t] = remap[r]
    return bones, byte_to_bone


# ---------------------------------------------------------------- bone lists
def bone_arrays(d, secs):
    """-> the per-submesh bone lists of ``SS1.id=48`` / ``kid(tag 48,48)``.

    ``arrs[i]`` maps a vertex ``BLENDINDICES`` byte to a **SS1 bone-table
    index**; the submesh's ``SBatch.flags`` selects which list to use, and the
    bone table entry's ``u16[0]`` is then the §2 node (spec/gobj-format.md
    "4.2.1 顶点骨骼索引的两级寻址").

    The old reading (the byte *is* the bone-table index) is wrong whenever a
    model has more than one list: Centaur's table has 132 entries while the
    vertex bytes only reach 73, so the foot bones (table indices 82/83/120/121)
    are unreachable and the ground vertices end up bound to chest bones.
    """
    out = []
    b48 = X.blocks(secs[16].sub, 48) if secs.get(16) is not None else []
    for kid in (b48[0].sub if b48 else []):
        if tuple(kid.tag or ()) != (48, 48):
            continue
        for sub in kid.sub or []:
            if sub.kind != 0x31:
                continue
            for p in sub.sub or []:
                if p.kind in (0x00, 0x10, 0x20, 0x30) and p.pid == 2:
                    n = p.size // 2
                    off = p.payload
                    out.append([int.from_bytes(d[off + 2 * i:off + 2 * i + 2],
                                               "little") for i in range(n)])
    return out


# ---------------------------------------------------------------- mesh
def _all_vertices_unweighted(geo):
    """True when every source vertex of the model has four zero weights.

    That is the HoMM6 rigid-part shape (weapons / props / door-bridge pieces):
    the mesh carries no skinning at all and is moved by the engine's attachment
    or by its single node.  Returns ``(unweighted, n_verts)``.
    """
    total = 0
    for blk in geo:
        for v in (blk.get("_verts") or []):
            total += 1
            if any(w > 0.0 for w in v["weights"]):
                return False, total
    return total > 0, total


def build_mesh(d, geo, byte_to_bone, bone_count, mirror_z, flip_winding, scale=1.0,
               arrays=None, block_lists=None):
    obj = ObjData()
    vertices = []
    vert_mat = []
    faces = []
    base = 0
    nflip = 0
    n_unresolved = 0
    # KB rigid part (bma-format.md "整件无权重 ⇒ 不可渲染"): a source mesh with no
    # skin weights must still be skinned to ONE bone, otherwise the engine's VS
    # multiplies it by weight 0 and the mesh collapses to the origin.  KB's own
    # rigid parts (90/806 original BMAs, e.g. goblin_axe.bma) bind every vertex
    # 100% to the skeleton's LAST bone (a ``box*`` helper).
    unweighted, n_src_verts = _all_vertices_unweighted(geo)
    rigid_bone = bone_count - 1 if bone_count > 0 else -1
    n_partial_zero = 0
    if unweighted:
        print("[info] rigid part: %d source verts carry no skin weight -> "
              "100%% on bone %d (KB rigid-part form)" % (n_src_verts, rigid_bone))
    for bi, blk in enumerate(geo):
        vs = blk.get("_verts") or []
        idx = blk.get("_idx") or []
        subs = blk.get("submeshes") or []
        if not vs:
            continue
        # Bone-table index list of this geometry block: `§1.id=16`
        # descriptor entry's CArray<u16> (spec/gobj-format.md 4.2.1 v2.11,
        # engine readers 0xA3EEF0 / 0xA3DBF0).  Models whose geometry is split
        # into several blocks with a single submesh each (ghoul, ghoul_upg,
        # sharkwarrior_presentation, ...) carry the table number here instead
        # of in SBatch.flags (which is 0 for all their submeshes).
        lst = None
        if block_lists and bi < len(block_lists):
            lst = block_lists[bi]
        # submesh -> index range (index offsets are contiguous, corpus-verified)
        ranges = []
        off = 0
        for s in subs:
            end = off + 3 * (s.get("numTris") or 0)
            ranges.append((off, min(end, len(idx)), s.get("slot") or 0,
                           s.get("flags")))
            off = end
        if not ranges:
            ranges = [(0, len(idx), 0, None)]
        # Per-vertex material and bone-list index = the first submesh that
        # references the vertex.  `SBatch.flags` is the index of the bone list
        # that translates the vertex's BLENDINDICES byte into a bone-table
        # index (spec/gobj-format.md 4.2.1); 0xFFFF/None = no list.
        vmat = [None] * len(vs)
        varr = [None] * len(vs)
        for (a, b, slot, fl) in ranges:
            for t in range(a, b):
                vi = idx[t]
                if vi < len(vs) and vmat[vi] is None:
                    vmat[vi] = slot
                    varr[vi] = fl
        for li, v in enumerate(vs):
            p = v["pos"]
            n = v["nrm"]
            uv = v["uv"]
            if mirror_z:
                p = [p[0], p[1], -p[2]]
                n = [n[0], n[1], -n[2]]
            obj.positions.append((p[0] * scale, p[1] * scale, p[2] * scale))
            obj.normals.append((n[0], n[1], n[2]))
            obj.texcoords.append((uv[0], uv[1]))
            arr = None
            fl = varr[li]
            # table index = descriptor CArray<u16>[SBatch.flags]  (v2.11)
            k = None
            if lst:
                if fl is not None and fl != 0xFFFF and 0 <= int(fl) < len(lst):
                    k = int(lst[int(fl)])
                else:
                    k = int(lst[0])
            elif fl is not None and fl != 0xFFFF:
                k = int(fl)
            if arrays and k is not None and 0 <= k < len(arrays):
                arr = arrays[k]
            bs = []
            for b in v["bones"]:
                if b == 255:
                    bs.append(255)
                    continue
                # two-level addressing: the byte is a LOCAL index into this
                # submesh's bone list; the list's value is the bone-table index
                # (spec/gobj-format.md 4.2.1).  No list / out of range falls
                # back to the legacy "byte IS the table index" reading.
                t = arr[b] if (arr is not None and b < len(arr)) else b
                if t in byte_to_bone:
                    bs.append(byte_to_bone[t])
                else:
                    # Unresolvable byte: a stale/absent §1 table entry, or one
                    # whose node is outside the emitted skeleton.  The spec
                    # records 0xFF paired with w>0 as impossible in the source
                    # (gobj-format.md:746), so a WEIGHTED lane here is a
                    # converter defect -- count it instead of silently
                    # deforming the vertex.
                    bs.append(255)
            # a lane whose weight is zero must carry the sentinel
            w = v["weights"]
            for i in range(4):
                if w[i] <= 0.0:
                    bs[i] = 255
                elif bs[i] == 255:
                    n_unresolved += 1
            if unweighted:
                # KB rigid part: one influence, weight 255, slot 0 -> the last bone.
                bs = [rigid_bone, 255, 255, 255]
                w = [1.0, 0.0, 0.0, 0.0]
            elif not any(x > 0.0 for x in w):
                # Mixed model (some vertices weighted, this one not).  The
                # corpus has 0 such models, and KB has no weightless-vertex
                # form, so it cannot be resolved automatically -- report it.
                n_partial_zero += 1
            vertices.append({"bones": bs, "weights": packed_weights(w)})
            vert_mat.append(vmat[li] or 0)
        for (a, b, slot, _fl) in ranges:
            for t in range(a, b - 2, 3):
                i0, i1, i2 = idx[t], idx[t + 1], idx[t + 2]
                if max(i0, i1, i2) >= len(vs):
                    continue
                if flip_winding:
                    i1, i2 = i2, i1
                    nflip += 1
                # ObjData.faces is a FLAT list of (vi, ti, ni) per face vertex
                # (3 entries per triangle) -- bma_writer takes `v[0]` of each.
                for vi in (i0, i1, i2):
                    gi = base + vi
                    faces.append((gi, gi, gi))
        base += len(vs)
    obj.faces = faces
    if n_unresolved:
        print("[warn] %d weighted vertex lane(s) could not be resolved through the "
              "§1 bone table: the 0xFF sentinel was written with a non-zero "
              "weight, which spec/gobj-format.md:746 records as impossible in the "
              "source data" % n_unresolved)
    if n_partial_zero:
        print("[warn] %d vertex/vertices have no skin weight while the rest of the "
              "model does.  KB has no weightless-vertex form, so these stay "
              "zero-weight and will collapse to the origin; resolve the source "
              "weights instead of shipping this model" % n_partial_zero)
    return obj, vertices, vert_mat, nflip


def add_emis_overlay(obj, vertices, vert_mat, overlay_index, offset=0.0,
                     src_n=None):
    """Duplicate the geometry of overlaid material slots for one overlay pass.

    `overlay_index` maps a base material slot -> that pass's overlay material
    index.  The copy keeps position / normal / UV / bone indices / weights
    verbatim, so skinning and UVs are bit-identical; only the per-vertex
    material id changes.

    `src_n` is the vertex count of the **base** block.  It defaults to the
    current vertex count (one pass, the historical behaviour); callers that
    append several passes must pass the original count, otherwise the second
    call would copy pass 1 as well and grow the mesh quadratically
    (spec `material-families.md` §13.1: 3 layers ⇒ one base + 2 copies).

    Prev: `homm6/spec/material-families.md` §10 (2026-10-22 Celestial 4-texture
    overlay), §13.7 (multi-pass vertex budget).  Vertices are duplicated as a
    whole block (index shift +N); only the triangles whose material is overlaid
    are re-emitted, so a model with a single emissive slot does not double the
    whole mesh.

    Returns the number of triangles added.
    """
    n0 = src_n if src_n is not None else len(obj.positions)
    if not n0 or not overlay_index:
        return 0
    dst0 = len(obj.positions)
    obj.positions.extend(obj.positions[:n0])
    obj.normals.extend(obj.normals[:n0])
    obj.texcoords.extend(obj.texcoords[:n0])
    if offset:
        # spec material-families.md §10.6.1：pass0 的 ZFUNC = LESS，同深度的覆盖层会被
        # 全部拒掉；沿法线外扩一点让它比 base 更靠近相机（纯数据，不改深度状态）。
        for i in range(dst0, dst0 + n0):
            px, py, pz = obj.positions[i]
            nx, ny, nz = obj.normals[i]
            ln = (nx * nx + ny * ny + nz * nz) ** 0.5 or 1.0
            k = offset / ln
            obj.positions[i] = (px + nx * k, py + ny * k, pz + nz * k)
    vertices.extend([dict(v) for v in vertices[:n0]])
    vert_mat.extend([overlay_index.get(m, m) for m in vert_mat[:n0]])
    faces = obj.faces
    add = []
    for t in range(0, len(faces) - 2, 3):
        vi = faces[t][0]
        if vi < n0 and vert_mat[vi] in overlay_index:
            for j in range(3):
                a, b, c = faces[t + j]
                add.append((a + dst0, b + dst0, c + dst0))
    obj.faces.extend(add)
    return len(add) // 3


# ---------------------------------------------------------------- textures
def pick_textures(d, secs, override_diffuse, override_specular, override_env):
    mats = X.extract_materials(d, secs.get(48)) if secs.get(48) else None
    texs = [t["path"] for t in (mats or {}).get("textures", [])]
    names = [m["name"] for m in (mats or {}).get("materials", [])]

    def find(*keys):
        for t in texs:
            low = t.lower()
            if any(k in low for k in keys):
                return kb_texture_name(t)
        return ""

    diff = override_diffuse if override_diffuse is not None else find("_diff", "_dif", "diffuse")
    if not diff and texs:
        diff = kb_texture_name(texs[0])
    # spec mask: `--specular` wins; otherwise the §3 texture list's own `_spec`.
    # `parse_materials` returns 0 for many models that still list `Ghoul_spec.tga`
    # (notes/06-texture-mapping.md §10.4), so the fallback must not depend on
    # `materials` being non-empty.
    if override_specular is not None:
        spec = kb_texture_name(override_specular)
    else:
        spec = find("_spec", "_specular")
    env = override_env if override_env is not None else ""
    return diff, spec, env, names, texs


# ---------------------------------------------------------------- materials
def parse_materials(d, sec3):
    """One dict per §3 material, in FILE order, with its texture paths.

    §3 is a *sequential* list: `k00 id=1 (count)` followed by one region per
    material (AntonMainMenu: 7 names at 2354921, 2355616, 2356311, ... -- all
    inside §3's 4969-byte span).  Rather than guess the nesting, the names and
    texture paths are taken from `gobj_extract.extract_materials` (which walks
    the whole subtree) and grouped by file offset: every texture that follows a
    name belongs to it.

    The stored order IS the material index (`SBatch.slot` indexes this list),
    even though the names `Material_<k>` are usually -- but not always -- in
    the same order (AntonMainMenu stores `Material_4, Material_2, Material_3,
    Material_1, Material_0, Material_5, Material_6`).  See `slot_materials` and
    notes/04-gobj-to-bma-mapping.md §6 for the evidence.
    """
    res = X.extract_materials(d, sec3) or {}
    items = [(m["off"], 0, m["name"]) for m in (res.get("materials") or [])]
    items += [(t["off"], 1, t["path"]) for t in (res.get("textures") or [])]
    items.sort()
    mats = []
    cur = None
    for _off, kind, val in items:
        if kind == 0:
            # 2026-10-23: an EMPTY name is legal (spec/gobj-format.md §3 -- 1009 of
            # 2008 material-bearing files).  The name is never used to address a
            # material (submeshes use the slot INDEX), so a positional name is
            # enough; without this the whole §3 of those models was dropped.
            name = val or ("Material_%d" % len(mats))
            m = re.match(r"^Material_(\d+)$", name)
            cur = {"name": name,
                   "k": int(m.group(1)) if m else None,
                   "textures": [],
                   "name_synthesized": not val}
            mats.append(cur)
        elif cur is not None:
            cur["textures"].append(val)
    return mats


def kb_texture_name(name):
    """A texture reference in the form a KB material block must carry.

    The KB texture dispatcher branches on the **extension** and recovers only
    `dds/avi/ddv/bik/ogm` (`.trellis/spec/backend/pipeline.md:1484-1493`), so a
    `.tga` name can never resolve.  The `.gobj` stores the pre-shipment `.tga`
    name while the shipped asset is the compressed `.dds` with the same stem
    (homm6/notes/06-texture-mapping.md §3.2), so the extension is rewritten and
    everything else (including the case) is left alone.

    An empty name stays empty (that is the "no texture" sentinel, which the
    `k_specularenvspecmask` shader resolves to white).
    """
    if not name:
        return ""
    base = os.path.basename(str(name).replace("\\", "/"))
    if not os.path.splitext(base)[1]:
        return base
    return os.path.splitext(base)[0] + ".dds"


def material_texture(mat, kind="_diff"):
    """diffuse (or other) texture name of a material, or ''.

    Returns the name in KB form (`.dds`), see `kb_texture_name`.
    """
    if not mat:
        return ""
    for t in mat.get("textures") or []:
        if kind in t.lower():
            return kb_texture_name(t)
    ts = mat.get("textures") or []
    return kb_texture_name(ts[0]) if ts else ""


def material_texture_strict(mat, kind):
    """Like `material_texture` but WITHOUT the "first texture" fallback.

    Needed for `_emis`: a material without an emissive map must yield "" so the
    caller does not silently bind the diffuse as emissive (2026-10-22, the
    Celestial overlay path).
    """
    for t in (mat or {}).get("textures") or []:
        if kind in t.lower():
            return kb_texture_name(t)
    return ""


# ------------------------------------------------- diffuses without colour
# notes/06-texture-mapping.md §11 (2026-10-21): HoMM6 有些材质的 `_diff` 是**纯 alpha
# 掩膜**（RGB 全 0），颜色只存在于 `_emis`：
#   GBufferPhong.hlsl:313  GBuffer.f4Albedo = f4Color.rgb * f4DiffuseTexel.rgb * fBlendWeight;
#   FWPhong.hlsl:161/174/244  f4Color.rgb += f4Emissive.rgb  （且 f4Emissive *= 1-f4DiffuseTexel.a）
# KB 的 bma 材质块没有自发光槽（只有 texDiffuse/texSpecular/texEnv），照旧绑 `_diff`
# 就只能是死黑（Celestial 翅膀）。规则：diffuse RGB max < 8 **且** 同材质里有同 stem
# 的非黑 `_emis`/`_ghost_emis` 时，用 emis 顶替 texDiffuse；其余情况一律原样返回。
BLACK_TEX_MAX = 8
_TEX_STATS = None


def texture_stats():
    """`out/texture_stats.json` -> {小写 basename: max RGB}（缺失时返回 {}，fail-open）。"""
    global _TEX_STATS
    if _TEX_STATS is None:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "out", "texture_stats.json")
        try:
            with open(path, encoding="utf-8") as fh:
                _TEX_STATS = json.load(fh)
        except Exception:                      # noqa: BLE001
            _TEX_STATS = {}
    return _TEX_STATS


def diffuse_fallback(tex, mat):
    """`tex` 无颜色而材质里有同 stem 的非黑 emis 时返回 emis 名，否则原样返回。"""
    if not tex or not mat:
        return tex
    st = texture_stats()
    if not st:
        return tex
    key = os.path.basename(str(tex).replace("\\", "/")).lower()
    val = st.get(key)
    if val is None or val >= BLACK_TEX_MAX:
        return tex
    stem = os.path.splitext(key)[0]
    for suf in ("_diffuse", "_diff", "_dif"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    ghost = None
    for t in mat.get("textures") or []:
        bn = os.path.splitext(os.path.basename(str(t).replace("\\", "/")).lower())[0]
        if bn not in (stem + "_emis", stem + "_ghost_emis"):
            continue
        if (st.get(bn + ".dds") or 0) < BLACK_TEX_MAX:
            continue
        if bn == stem + "_emis":
            return kb_texture_name(t)
        ghost = kb_texture_name(t)
    if ghost:
        return ghost
    # 有些模型（LightElemental_upg）根本没有 §3 材质段，diffuse 名是从贴图表推出来的；
    # 此时按同一 stem 约定在统计表里找 emis（表里查得到且非黑才用，仍属数据判定）。
    for suf in ("_emis", "_ghost_emis"):
        cand = stem + suf + ".dds"
        if (st.get(cand) or 0) >= BLACK_TEX_MAX:
            return os.path.basename(cand)
    return tex


def slot_materials(mats, slots):
    """Resolve slot -> material and return (blocks, note).

    `blocks[k]` is the material used by submesh slot `k`.  The slot is an index
    into the §3 list **in file order** -- NOT the `k` of `Material_<k>`.  Three
    independent pieces of evidence (notes/04-gobj-to-bma-mapping.md §6):

      * spatial test on AntonMainMenu: the thin, far-offset submesh (the only
        candidate for the sword) maps to `Material_1` = `sword_diff.dds` under
        file order, and to `Material_3` = `UpperbodyCape_diff.dds` under the
        name reading; the wide cape submesh maps to `UpperbodyCape_diff.dds`
        only under file order; the upper-body submesh to `upperbody_diff.tga`
        only under file order;
      * SanctuaryTown_T3/T4 name their materials `Waterfall`/`Stone`/`Buildings`/
        `Water` -- no `Material_<k>` to index by;
      * corpus: file order holds in 985/988 material-bearing Data1 files, the
        name reading in 980.

    The list is padded so every observed slot has an entry: the KB material
    block must contain at least `max(mat_id)+1` materials because a fragment's
    `mat_id` indexes it directly.  Padding is needed for the 8 Data1 files whose
    §3 count prop declares more materials than were actually written
    (HavenCatapult declares 2, writes 1, and uses slots {0,1}).
    """
    if not mats:
        return [], "no §3 materials"
    hi = max([max(slots) if slots else 0, len(mats) - 1])
    blocks = [mats[k] if k < len(mats) else None for k in range(hi + 1)]
    missing = [k for k, b in enumerate(blocks) if b is None]
    note = "file-order" + (" +%d pad" % len(missing) if missing else "")
    return blocks, note


# k_specularenvspecmask constants, corpus-grounded (out/_kbspec.py over the 806
# stock models/*.bma: 228 of them use this shader, 222 with both texSpecular and
# texEnv).  Dominant shipped values:
#   cSpecular 0.6 (108/228)   cEnv 1.0 (81) or 0.6 (60)
#   cLuminosity 0.0 (156/228)
# cLuminosity must be 0.0 here, not the k_diffuse template's 1.0: in the shipped
# k_spec pixel shader c3 is ADDITIVE (`add_pp r0.xyz, r0, c3`, docs/
# spec-mask-ps-evidence-2026-10-11.md §4), so 1.0 would wash the model out.
KSPEC_C_LUM = [0.0, 0.0, 0.0, 1.0]
KSPEC_C_DIF = [1.0, 1.0, 1.0, 1.0]
KSPEC_C_SPEC = [0.6, 0.6, 0.6, 1.0]
KSPEC_C_ENV = [1.0, 1.0, 1.0, 1.0]


def _params_with_blend(base, blend, flags=None):
    """57 B type0 参数块里把 `[5:9]`（blend 0..6）换成给定值。

    bma-material-format.md §1.5：`+0x18` 是 blend 跳表（`sub_71EC70`，asm 1347246 起），
    `blend=3` = SRCALPHA/INVSRCALPHA（吃贴图 alpha），`blend=1` = ONE/ONE 加色。
    `flags` 非 None 时同时写 `[13:17]`（`+0x20`：bit0 双面，bit2 关 z-write）。
    """
    buf = bytearray(base)
    struct.pack_into("<I", buf, 5, int(blend) & 0xFFFFFFFF)
    if flags is not None:
        struct.pack_into("<I", buf, 13, int(flags) & 0xFFFFFFFF)
    return bytes(buf)


def build_material_data(blocks, default_tex, env_cube=None, spec_override=None,
                        mat_diffuse=None, mat_blend=None, tex_fallback=True,
                        overlay_emis=None, overlay_diffuse="black.dds"):
    """One KB material block per §3 material slot.

    Per `pipeline.md:1873-1905` (original-game rule) a source material that
    really carries a specular texture gets the 11-entry
    `k_specularenvspecmask` block; everything else keeps the 6-entry
    `k_diffuse`.  `k_spec` also needs a `texEnv` cube, so it is only emitted
    when `env_cube` is supplied -- otherwise the slot falls back to
    `k_diffuse` rather than inventing a cube name.

    `bma_writer.write_bma` accepts preserved material bytes through
    ``alpha["material_data"]`` and derives ``mat_count`` from the number of
    `texDiffuse` occurrences, so N blocks give an N-material BMA whose fragment
    `mat_id`s are in range.  The 11-entry order is fixed -- omitting an entry
    shifts the stream and crashes the engine (bma-material-format.md
    "Crash Prevention Checklist" #7), which `_build_material_block` handles.
    """
    out = bytearray()

    def slot_diffuse(bi, b):
        tex = (material_texture(b) if b else "") or default_tex or ""
        # notes/06 §11.5：diffuse 是零颜色掩膜、同材质有非黑 emis 时，用 emis 当 texDiffuse
        # （§13 起可用 --no-diffuse-fallback 关掉，产出"原版 bma"）
        if tex_fallback:
            tex = diffuse_fallback(tex, b)
        # notes/06 §12.4：A/B 实验开关，按材质块序号覆盖（不传则逐字节不变）
        if mat_diffuse and bi in mat_diffuse:
            tex = mat_diffuse[bi]
        return tex

    for bi, b in enumerate(blocks):
        tex = slot_diffuse(bi, b)
        # 2026-10-23: STRICT -- a material only gets `k_specularenvspecmask` when it
        # really lists a `_spec` texture.  `material_texture()` falls back to the
        # material's first texture, which for a diff/norm/emis-only material made
        # the *diffuse* act as the specular mask (AirElemental, HavenCatapult[1]).
        # `pick_textures`' global `spec` is still the fallback in the single-material
        # path, so models that rely on that are untouched.
        spec = spec_override or (material_texture_strict(b, "_spec") if b else "")
        bl = mat_blend.get(bi) if mat_blend else None
        if spec and env_cube:
            out.extend(BW._build_material_block(
                tex, tex_specular=spec, tex_env=env_cube,
                c_luminosity=KSPEC_C_LUM, c_diffuse=KSPEC_C_DIF,
                c_specular=KSPEC_C_SPEC, c_env=KSPEC_C_ENV,
                shader_params=(_params_with_blend(BW._DEFAULT_SHADER_PARAMS, bl)
                               if bl is not None else None)))
        else:
            out.extend(BW._build_k_diffuse_block(
                tex,
                k_diffuse_params=(_params_with_blend(BW._DEFAULT_KDiffuse_PARAMS, bl)
                                  if bl is not None else None)))
    # 覆盖层（2026-10-22，spec material-families.md §10）：base 之后追加
    # k_diffuselumi 块，blend=1（ONE/ONE 加色）+ flags bit2（不写深度）。
    # mat_id = len(blocks) + 序号（升序），与 add_emis_overlay 的映射一致。
    if overlay_emis:
        n_base = len(blocks)
        for k, bi in enumerate(sorted(overlay_emis)):
            b = blocks[bi] if bi < len(blocks) else None
            out.extend(BW._build_k_diffuselumi_block(
                overlay_diffuse,
                overlay_emis[bi],
                c_luminosity=(1.0, 1.0, 1.0, 1.0),
                c_diffuse=(0.0, 0.0, 0.0, 1.0),
                params=_params_with_blend(BW._DEFAULT_KDiffuse_PARAMS, 1, 0x7)))
        del n_base
    return bytes(out)


# ---------------------------------------------------------------- 逐材质计划
def _params_for(base, blend, two_sided):
    """族模板 57B 参数块：换 blend，并按 `two_sided` 改 `+0x20` bit0。

    模板里 bit9/bit8 等位是有意义的（k_diffuse 0x200、k_spec 0x300），
    所以**不能**直接写 0/1，必须先读出模板的 DWORD 再 OR/清 bit0。

    2026-12-14: `two_sided=False` 必须**清** bit0。旧实现只 OR 不清，而
    `_DEFAULT_SHADER_PARAMS[13:17]` 本来就是 0x3（bit0=1），于是整个
    `k_specularenvspecmask` 族无论计划写什么都成了双面（material-families.md §14）。
    """
    flags = struct.unpack_from("<I", base, 13)[0]
    flags = (flags | 1) if two_sided else (flags & ~1)
    return _params_with_blend(base, blend, flags)


def build_material_data_plan(blocks, plan_mats, default_tex, env_cube,
                             spec_override=None, overlay_diffuse="black.dds",
                             bump_family="k_diffuseomnibump"):
    """按 `out/material_plan.json` 的逐材质决策写材质段。

    支持的 family：`k_diffuse` / `k_specularenvspecmask` / `k_diffuselumi` /
    `k_diffuseomnibump`（法线 base，§13）/ `k_bumpspecular`（法线 base，§13.21）。

    `bump_family` 只决定**法线 base 块**用哪个族；覆盖层的族与顺序不受影响。
    `k_diffuseomnibump` 的基变体把 `oD0` 写成常量 0（§13.19），受光项恒 0；
    `k_bumpspecular` 的 `oD0` 是引擎算出来的 `(cLum+cDif·const)·a3[1]`（§13.20）。

    块顺序 = 几何 pass 顺序（`plan_overlay_passes` 是唯一真源）：
    先 n 个 base 块，再 spec/env 覆盖块，最后 emis 覆盖块；
    mat_id 依次为 base 块数 + 升序序号。
    """
    out = bytearray()

    def slot_tex(bi, pm):
        # 计划里已经把"角色贴图不能顶 albedo"判过了（mat_plan.plain_texture），
        # 这里空就是空，直接落模型级 default_tex，不再取"第一个贴图"。
        return pm.get("tex") or default_tex or ""

    for bi, pm in enumerate(plan_mats):
        b = blocks[bi] if bi < len(blocks) else None
        tex = slot_tex(bi, pm)
        blend = int(pm.get("blend") or 0)
        two = bool(pm.get("two_sided"))
        fam = pm.get("family") or "k_diffuse"
        spec = spec_override or (material_texture_strict(b, "_spec") if b else "")
        if pm.get("bump") and pm.get("norm"):
            if bump_family == "k_bumpspecular":
                # §13.21：s1=texMixed 才是法线（sub_720B70 只绑 stage1/3）；
                # cSpecular 只喂 PS c5（加性高光），归零把高光留给覆盖层。
                out.extend(BW.build_family_block(
                    "k_bumpspecular",
                    tex={"texDiffuse": tex, "texMixed": pm["norm"]},
                    values={"cLuminosity": (0.0, 0.0, 0.0, 1.0),
                            "cDiffuse": (1.0, 1.0, 1.0, 1.0),
                            "cSpecular": (0.0, 0.0, 0.0, 0.0),
                            "fShadowTransp": 1.0},
                    shader_params=_params_for(BW._DEFAULT_SHADER_PARAMS,
                                              blend, two)))
            else:
                # §13.1 base：albedo + 法线。cLum/cDif/cSpec 取运行期 fixture 那组值
                # （§13.4），不是 writer 默认的 1.0/1.0/0.6。
                out.extend(BW.build_family_block(
                    "k_diffuseomnibump",
                    tex={"texDiffuse": tex, "texNormal": pm["norm"]},
                    values={"cLuminosity": (0.0, 0.0, 0.0, 1.0),
                            "cDiffuse": (1.0, 1.0, 1.0, 1.0),
                            "cSpecular": (1.0, 1.0, 1.0, 1.0),
                            "fShadowTransp": 1.0},
                    shader_params=_params_for(BW._DEFAULT_SHADER_PARAMS, blend,
                                              two)))
        elif fam == "k_specularenvspecmask" and spec and env_cube:
            out.extend(BW._build_material_block(
                tex, tex_specular=spec, tex_env=env_cube,
                c_luminosity=KSPEC_C_LUM, c_diffuse=KSPEC_C_DIF,
                c_specular=KSPEC_C_SPEC, c_env=KSPEC_C_ENV,
                shader_params=_params_for(BW._DEFAULT_SHADER_PARAMS, blend, two)))
        elif fam == "k_diffuselumi":
            # §12.10：albedo 全黑 + emis 直接发单遍 k_diffuselumi（就是 base 块，
            # 不再有加色 overlay）；c_diffuse 用 (1,1,1,1) 保持 base 语义
            # （texDiffuse 本身 RGB=0，两者结果相同）。加色 overlay 那一路
            # 仍用 (0,0,0,1)，见下面第二个循环。
            out.extend(BW._build_k_diffuselumi_block(
                tex, pm.get("lumi") or "",
                c_luminosity=(1.0, 1.0, 1.0, 1.0),
                c_diffuse=((1.0, 1.0, 1.0, 1.0) if pm.get("lumi_base")
                           else (0.0, 0.0, 0.0, 1.0)),
                params=_params_for(BW._DEFAULT_KDiffuse_PARAMS, blend, two)))
        else:
            out.extend(BW._build_k_diffuse_block(
                tex,
                k_diffuse_params=_params_for(BW._DEFAULT_KDiffuse_PARAMS,
                                             blend, two)))

    # 覆盖层，按 pass 顺序写块（mat_id 与 plan_overlay_passes 一致）
    for kind, mapping in plan_overlay_passes(plan_mats, len(plan_mats),
                                             have_env=bool(env_cube)):
        for bi in sorted(mapping):
            pm = plan_mats[bi]
            b = blocks[bi] if bi < len(blocks) else None
            if kind == "spec_env":
                # §13.3：黑 texDiffuse ⇒ PS 只剩 spec + env；cLum 必须是 0。
                spec = spec_override or (material_texture_strict(b, "_spec") if b else "")
                out.extend(BW._build_material_block(
                    overlay_diffuse,
                    tex_specular=spec, tex_env=env_cube,
                    c_luminosity=(0.0, 0.0, 0.0, 1.0),
                    c_diffuse=KSPEC_C_DIF,
                    c_specular=KSPEC_C_SPEC, c_env=KSPEC_C_ENV,
                    shader_params=_params_with_blend(BW._DEFAULT_SHADER_PARAMS,
                                                     1, 0x7)))
            else:
                # §12.9：基材质 albedo RGB≈0 时 mat_plan 会给出 overlay_diffuse=
                # 基材质 diffuse，这样 alpha 裁切（羽毛/披风镂空）同样作用到加色那一遍；
                # 否则退回 black.dds。
                out.extend(BW._build_k_diffuselumi_block(
                    pm.get("overlay_diffuse") or overlay_diffuse, pm["overlay"],
                    c_luminosity=(1.0, 1.0, 1.0, 1.0),
                    c_diffuse=(0.0, 0.0, 0.0, 1.0),
                    params=_params_with_blend(BW._DEFAULT_KDiffuse_PARAMS, 1, 0x7)))
    return bytes(out)


def plan_overlay_passes(plan_mats, n_base, have_env=True):
    """覆盖层 pass 列表 `[(kind, {base_slot: mat_id}), ...]`（只含非空 pass）。

    与 `build_material_data_plan` 的块顺序**同源**：同一 index 既是材质块序号，
    也是 `add_emis_overlay` 的复制参数。kind：
      * `spec_env` — §13.1 第 1 层（`k_specularenvspecmask` + black.dds）
      * `emis`     — §12.9 加色自发光

    `have_env=False`（构建时没给 `--env`）时 spec/env 覆盖层整条不发：env 是
    该族的必需纹理，缺了只能退回"没有高光覆盖层"，否则块数与几何 pass 会错位。
    """
    passes = []
    spec_env = {}
    emis = {}
    for bi, pm in enumerate(plan_mats):
        if pm.get("bump") and pm.get("bump_specenv") and have_env:
            spec_env[bi] = 0
        if pm.get("overlay"):
            emis[bi] = 0
    n = n_base
    if spec_env:
        for bi in sorted(spec_env):
            spec_env[bi] = n
            n += 1
        passes.append(("spec_env", spec_env))
    if emis:
        for bi in sorted(emis):
            emis[bi] = n
            n += 1
        passes.append(("emis", emis))
    return passes


def plan_overlay_index(plan_mats, n_base):
    """emis 覆盖层材质号：base + spec/env 之后（与块顺序一致，§13.1）。"""
    for kind, mapping in plan_overlay_passes(plan_mats, n_base):
        if kind == "emis":
            return mapping
    return {}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("gobj")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--bones", choices=("nodes", "table"), default="nodes",
                    help="nodes = one KB bone per section-2 node (the complete "
                         "chain; required for animation), table = one bone per "
                         "section-1 bone-table entry (legacy, skips non-bone "
                         "ancestors)")
    ap.add_argument("--diffuse", default=None)
    ap.add_argument("--specular", default=None,
                    help="override the spec mask for every material; without it "
                         "each §3 material's own `_spec` texture is used")
    ap.add_argument("--env", default=None,
                    help="environment CUBE name. Supplying it switches every "
                         "material that HAS a spec mask to the double-sided "
                         "k_specularenvspecmask block (11 entries); materials "
                         "without one stay k_diffuse. Without --env everything "
                         "stays k_diffuse (corpus rule: pipeline.md:1873-1905)")
    ap.add_argument("--flip-winding", action="store_true",
                    help="escape hatch: re-wind every triangle (a,b,c)->(a,c,b). "
                         "OFF by default -- HoMM6 and KB share the dot<0 front "
                         "orientation (notes/04 §2, 2026-10-18)")
    ap.add_argument("--no-flip-winding", action="store_true",
                    help="deprecated no-op; keeping the stored winding is now "
                         "the default")
    ap.add_argument("--mirror-z", action="store_true")
    ap.add_argument("--no-partition", action="store_true")
    ap.add_argument("--single-material", action="store_true",
                    help="write one material (all groups mat_id=0) instead of "
                         "one k_diffuse block per HoMM6 material slot")
    ap.add_argument("--no-diffuse-fallback", action="store_true",
                    help="禁用 notes/06 §11.5 的\"零颜色 diffuse → 用 emis 顶替\"，"
                         "产出指向**原版** dds 的 bma（§13 的双产物约定）")
    ap.add_argument("--mat-blend", action="append", default=[], metavar="IDX=N",
                    help="override the blend mode (0..6) of material block IDX "
                         "(repeatable). 3 = SRCALPHA/INVSRCALPHA（吃贴图 alpha），"
                         "见 .trellis/spec/backend/bma-material-format.md §1.5")
    ap.add_argument("--mat-diffuse", action="append", default=[], metavar="IDX=NAME",
                    help="override the texDiffuse of material block IDX (0-based, "
                         "repeatable). A/B 实验用，见 notes/06-texture-mapping.md §12.4；"
                         "不传时输出逐字节不变")
    ap.add_argument("--plan", default=None, metavar="FILE",
                    help="逐材质决策表（tools/mat_plan.py 生成的 out/material_plan.json）。"
                         "按 gobj 文件名（不含扩展名）查 units[key]，命中时按计划写 "
                         "family/tex/lumi/blend/two_sided/overlay，"
                         "忽略 --mat-blend / --mat-diffuse / --overlay-emis")
    ap.add_argument("--overlay-offset", type=float, default=0.01, metavar="U",
                    help="覆盖层顶点沿法线外扩的距离（最终单位；pass0 的 ZFUNC=LESS，"
                         "同深度会被拒，需 >0 才画得出，见 material-families.md §10.6.1）。"
                         "2026-11-19 起默认 0.01（kb-unsupported-features.md §16 游戏内已验证的"
                         "外扩量）；仅在 --overlay-emis 打开时消费，非覆盖层产物逐字节不变。"
                         "注意：单一外扩量不保证双面卡片所有视角都更靠近相机（O2），仍需目标模型验收")
    ap.add_argument("--overlay-emis", action="store_true",
                    help="为每个有 _emis 的材质槽追加一个加色 k_diffuselumi 覆盖层"
                         "（复制该槽几何、blend=1、不写深度）。"
                         "见 homm6/spec/material-families.md §10；默认关闭，"
                         "不传时输出逐字节不变")
    ap.add_argument("--overlay-diffuse", default="black.dds",
                    help="加色覆盖层自己的 texDiffuse（默认交付包里的 black.dds）。"
                         "不能沿用 base 的 diffuse：k_diffuselumi 的 PS 是 "
                         "sat(texDiffuse*light)+E*c1，同图会让本体被再照一次"
                         "（homm6/spec/material-families.md §12.2，SunRider 实测 +30%%）")
    ap.add_argument("--tangents", action="store_true",
                    help="emit VFMT 7 with UV-derived s/t (needed for normal-mapped "
                         "materials; +8 B per vertex)")
    ap.add_argument("--bump-family", default="k_diffuseomnibump",
                    choices=("k_diffuseomnibump", "k_bumpspecular"),
                    help="法线 base 块用哪个族（只影响 base，不影响覆盖层）。"
                         "k_diffuseomnibump 的基变体 oD0≡0，法线永不可见"
                         "（material-families.md §13.19）；k_bumpspecular 的 oD0 "
                         "由引擎按 cLum/cDif 算出（§13.20/§13.21）")
    ap.add_argument("--dump-alpha")
    ap.add_argument("--dump-obj")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="uniform scale applied to vertices and bones "
                         "(HoMM6 units -> KB units; default 1.0)")
    args = ap.parse_args()

    # model scale (HoMM6 units -> KB units); default 1.0 (no scaling)
    scale = float(getattr(args, "scale", 1.0) or 1.0)

    log = (lambda *a: None) if args.quiet else print

    d, st, secs = load(args.gobj)
    log("[info] %s  status=%s  sections=%s"
        % (os.path.basename(args.gobj), st,
           sorted(k for k in secs if k is not None)))

    m, geo = mesh_of(d, secs)
    bones, byte_to_bone = build_bones(d, secs, args.bones, scale)
    arrays = bone_arrays(d, secs)
    # bone-table base per geometry block: §1.id=16 descriptor entry's `sub2`
    # (spec/gobj-format.md 4.2.1 v2.11); None => flags-only fallback.
    block_lists = block_table_bases(m, geo)
    obj, vertices, vert_mat, nflip = build_mesh(
        d, geo, byte_to_bone, len(bones), args.mirror_z,
        args.flip_winding, scale, arrays, block_lists)
    diff, spec, env, mat_names, texs = pick_textures(
        d, secs, args.diffuse, args.specular, args.env)

    # ── materials ─────────────────────────────────────────────────
    # KB stores one material block per fragment `mat_id`; HoMM6 has one
    # material per submesh slot.  Emit one k_diffuse block per slot so every
    # group's mat_id stays in range (see notes/04-gobj-to-bma-mapping.md).
    mats = parse_materials(d, secs[48]) if secs.get(48) else []
    slots = []
    for b in geo:
        for s in (b.get("submeshes") or []):
            if s.get("slot") is not None:
                slots.append(s["slot"])
    blocks, mat_note = slot_materials(mats, slots)
    n_kspec = 0                      # 0 §3 材质段时 blocks 为空，走下面的 single 分支
    spec_override = kb_texture_name(args.specular) if args.specular else None
    mat_diffuse = {}
    for spec_txt in (getattr(args, "mat_diffuse", None) or []):
        if "=" in spec_txt:
            idx_txt, name_txt = spec_txt.split("=", 1)
            mat_diffuse[int(idx_txt)] = kb_texture_name(name_txt)
    mat_blend = {}
    for bl_txt in (getattr(args, "mat_blend", None) or []):
        if "=" in bl_txt:
            idx_txt, val_txt = bl_txt.split("=", 1)
            mat_blend[int(idx_txt)] = int(val_txt)
    # 覆盖层（spec material-families.md §10）：只有显式 --overlay-emis 且该槽**
    # 自己**列了 `_emis` 才做；overlay 材质号 = base 块数 + 升序序号。
    overlay_emis = {}
    overlay_index = {}
    if getattr(args, "overlay_emis", False) and blocks:
        for bi, b in enumerate(blocks):
            em = material_texture_strict(b, "_emis") if b else ""
            if em:
                overlay_emis[bi] = em
        for k, bi in enumerate(sorted(overlay_emis)):
            overlay_index[bi] = len(blocks) + k
    # 逐材质计划（tools/mat_plan.py）：命中时整段接管材质写法
    plan_mats = None
    if getattr(args, "plan", None):
        _plan = json.load(open(args.plan, encoding="utf-8"))
        _key = os.path.splitext(os.path.basename(args.gobj))[0]
        plan_mats = (_plan.get("units") or {}).get(_key)
        if plan_mats is None:
            log("[plan] %s 不在计划里，按原规则输出" % _key)
        elif blocks and len(plan_mats) != len(blocks):
            log("[plan] %s 材质数不符（计划 %d / 实际 %d），按原规则输出"
                % (_key, len(plan_mats), len(blocks)))
            plan_mats = None
    # 16-bit 索引闸（`bma-format.md` 的 index buffer 是 u16）：`add_emis_overlay` 是
    # **整块复制顶点**（`obj.positions[:n0]`，索引 +N），所以复制后唯一顶点数 =
    # n0 × (1 + pass 数)（§13.7：法线版是 base + spec/env + emis = 3 份）。
    # 一旦超过 65535，写端会直接拒绝（"index value ... exceeds 16-bit"）。
    # 超了就整件放弃 overlay（material-families.md §12.5 的降级路径），而不是构建失败。
    def _overlay_fits():
        npass = (len(plan_overlay_passes(plan_mats, len(plan_mats),
                                         have_env=bool(args.env)))
                 if plan_mats else (1 if overlay_emis else 0))
        total = len(vertices) * (1 + npass)
        return total <= 65535, total

    if plan_mats:
        _ov = ([i for i, pm in enumerate(plan_mats) if pm.get("overlay")]
               + [i for i, pm in enumerate(plan_mats) if pm.get("bump")])
        _ok, _total = _overlay_fits()
        if _ov and not _ok:
            log("[warn] overlay skipped: %d verts after wholesale copy > 65535 "
                "(u16 index); 单位保持单层" % _total)
            plan_mats = [dict(pm) for pm in plan_mats]
            for pm in plan_mats:
                pm["overlay"] = ""
                pm["bump"] = False
                pm["bump_specenv"] = False
    elif overlay_emis:
        _ok, _total = _overlay_fits()
        if not _ok:
            log("[warn] overlay skipped: %d verts after wholesale copy > 65535 "
                "(u16 index)" % _total)
            overlay_emis = {}
            overlay_index = {}

    if args.single_material or not blocks:
        vert_mat = [0] * len(vert_mat)
        blocks = []
        mat_note = "single"
        # 无 §3 材质的模型（ghoul / sharkwarrior_presentation / HavenBlockingWall …）
        # 也能走 k_spec：spec 名由 pick_textures 的 `_spec` 兜底解析，
        # env 由 --env 给（notes/06-texture-mapping.md §10.4）。
        # 没有 spec 或没有 env 时保持原来的 b""（逐字节不变，§9.8 回归约束）。
        if (spec_override or spec) and args.env:
            mat_data = build_material_data(
                [None], diff, kb_texture_name(args.env), spec_override or spec,
                mat_diffuse={0: mat_diffuse[0]} if 0 in mat_diffuse else None,
                mat_blend={0: mat_blend[0]} if 0 in mat_blend else None,
                tex_fallback=not args.no_diffuse_fallback)
        else:
            mat_data = b""
    else:
        # 多槽模型逐槽判定：spec 用该材质自己的 `_spec`，只有 --specular 才全局覆盖。
        if plan_mats:
            mat_data = build_material_data_plan(
                blocks, plan_mats, diff,
                kb_texture_name(args.env) if args.env else None, spec_override,
                overlay_diffuse=args.overlay_diffuse,
                bump_family=args.bump_family)
            overlay_emis = {i: pm["overlay"] for i, pm in enumerate(plan_mats)
                            if pm.get("overlay")}
            overlay_index = plan_overlay_index(plan_mats, len(blocks))
        else:
            mat_data = build_material_data(
                blocks, diff,
                kb_texture_name(args.env) if args.env else None,
                spec_override, mat_diffuse or None,
                mat_blend or None,
                tex_fallback=not args.no_diffuse_fallback,
                overlay_emis=overlay_emis or None,
                overlay_diffuse=args.overlay_diffuse)
    n_kspec = mat_data.count(b"k_specularenvspecmask")

    # 几何 pass：与材质块顺序同源（§13.1）。多 pass 必须传 src_n=base 顶点数，
    # 否则第二遍会把第一遍的副本再复制一次。
    n_overlay_tris = 0
    if plan_mats:
        overlay_passes = plan_overlay_passes(plan_mats, len(blocks),
                                             have_env=bool(args.env))
    else:
        overlay_passes = [("emis", overlay_index)] if overlay_index else []
    base_nverts = len(obj.positions)
    for _pass_kind, _pass_map in overlay_passes:
        n_overlay_tris += add_emis_overlay(
            obj, vertices, vert_mat, _pass_map,
            getattr(args, "overlay_offset", 0.0) or 0.0, src_n=base_nverts)

    if not args.quiet:
        log("[info] mesh: %d verts, %d indices (%d tris), %d geometry element(s)"
            % (len(obj.positions), len(obj.faces), len(obj.faces) // 3, len(geo)))
        log("[info] skeleton: %d bones (mode=%s)  %d §3 materials  "
            "submesh bone lists=%s  flags=%s"
            % (len(bones), args.bones, len(mats), [len(a) for a in arrays],
               [s.get("flags") for b in geo
                for s in (b.get("submeshes") or [])]))
        log("[info] materials: %d block(s) [%s] k_specularenvspecmask=%d slots=%s "
            "diffuses=%s"
            % (len(blocks), mat_note, n_kspec, sorted(set(slots)),
               [material_texture(b) for b in blocks][:8] or [diff]))
        log("[info] textures: diffuse=%r specular=%r env=%r (%d in file)"
            % (diff, spec, env, len(texs)))
        log("[info] winding: flipped %d triangles" % nflip)
        if overlay_passes:
            log("[info] overlay: %d pass -> %s；复制三角形 +%d（blend=1 加色、不写深度）"
                % (len(overlay_passes),
                   [(_kind, sorted(_map.items())) for _kind, _map in overlay_passes],
                   n_overlay_tris))

    alpha = {
        "version": 0x40006,
        "flags": 0x20000000 | 1,          # adaptive | skinned
        "mainscale": 512.0,
        "bones": bones,
        "vertices": vertices,
        "groups": [{
            "vfmt": 7 if args.tangents else 3,
            "mat_id": 0,
            "idx_off": 0,
            "idx_sz": len(obj.faces),
            "vert_off": 0,
            "bones_per_vert": 4,
            "bone_remap": list(range(16)),
        }],
        "textures": {"diffuse": diff, "specular": spec, "env": env},
        "material_data": base64.b64encode(mat_data).decode("ascii") if mat_data else "",
        "tail_data": "",
    }

    if args.dump_alpha:
        with open(args.dump_alpha, "w", encoding="utf-8") as f:
            json.dump(alpha, f)
        log("[ok] wrote alpha JSON %s" % args.dump_alpha)
    if args.dump_obj:
        with open(args.dump_obj, "w", encoding="utf-8", newline="\n") as f:
            for p in obj.positions:
                f.write("v %.6f %.6f %.6f\n" % p)
            for t in obj.texcoords:
                f.write("vt %.6f %.6f\n" % t)
            for n in obj.normals:
                f.write("vn %.6f %.6f %.6f\n" % n)
            for i, (a, b, c) in enumerate(obj.faces):
                f.write("f %d/%d/%d %d/%d/%d %d/%d/%d\n"
                        % (a + 1, a + 1, a + 1, b + 1, b + 1, b + 1,
                           c + 1, c + 1, c + 1))
        log("[ok] wrote OBJ %s" % args.dump_obj)

    BW.write_bma(
        obj, alpha, args.out,
        tex_name=diff,
        tex_specular=(spec if args.env else ""),   # k_spec 需要 env；无 --env 时保持
        tex_env=env,                               # k_diffuse 的逐字节回归（§9.8）
        flip_v=False,
        no_partition=args.no_partition,
        preserve_groups=False,
        vert_mat=vert_mat,
    )
    log("[ok] wrote %s (%d bytes)" % (args.out, os.path.getsize(args.out)))

    if args.check:
        from bms_reader import read_bms
        rb = read_bms(args.out)
        log("[check] %s | %d verts, %d indices, %d groups, %d bones"
            % ("BMA" if rb["is_bma"] else "BMS",
               len(rb["verts"]), len(rb["indices"]),
               len(rb["groups"]), len(rb["skeleton"])))
        log("[check] source: %d verts, %d indices, %d bones"
            % (len(obj.positions), len(obj.faces), len(bones)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
