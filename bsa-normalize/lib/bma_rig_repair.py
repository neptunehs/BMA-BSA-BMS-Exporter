#!/usr/bin/env python3
"""Rig repair: give a ported BMA the KB three-dummy root chain.

Repairs a rig's root chain so the locomotion contract can be expressed (its
tool
boundary and this CLI).

The two symptoms it fixes (user's wording, 2026-10-19):

  1. the model has no ``rootdummy -> dummy01 -> bip01`` three virtual bones;
  2. more than one bone hangs directly under the scene root.

Why it matters: the locomotion normalizer resolves its root lanes (turn /
stride / curve) structurally, and a rig without the chain is either refused
(``needs_rig_repair``) or -- worse -- has its displacement written into bones
that carry no skin at all (measured on the pre-repair Centaur: the declared lane
bones held 0.0% of the skinned vertices, so the unit walked in place and
teleported).  Repairing the rig is the remedy.

It must be done for the MODEL **and every clip the atom declares**: clip tracks
are per bone, so a 155-bone model with 152-track clips makes the engine read
bone i from someone else's track -- worse than not repairing at all.  Hence
``--apply`` refuses to run without ``--atom``.

Three layers: this file is the ENGINE (headless, dry-run by
default, no GUI knowledge); the normalizer owns the button and the transaction;
the viewer only looks at the result.

Everything outside the ``Skeleton2`` section is spliced through byte-for-byte
(the same splicing technique the bone-reorder tool uses), and the checks below run before
anything is written:

  v0  the rebuilt skeleton section reproduces the ORIGINAL bytes exactly
      (pins the serializer against real data)
  v1  FK per bone is a no-op for every clip frame (old bone i -> new perm[i])
  v2  skinning is equivalent slot by slot (same bone behind every palette slot)
      and the new lane covers 100% of the skinned vertices
  v3  sentinel: a clip whose bone_count is still the old value is an error
  v4  every byte outside the skeleton section is unchanged

Exit codes: 0 = nothing to do / applied, 1 = refused or failed, 3 = repair
needed (dry run only).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bms_reader import (                                # noqa: E402
    LABEL_MESH_FRAGMENTS_SKINNED,
    LABEL_MESH_MATERIALS,
    LABEL_SKELETON2,
    label_hash,
    read_bms,
)
from bsa_io import read_bsa, write_bsa                   # noqa: E402

LABEL_ATTACH_POINTS = label_hash("AttachPoints")         # 0x0002DFE1
ATTACH_SLOTS = 9
ATTACH_RECORD = 32                                       # int32 bone + 7 floats

#: the KB root chain, in slot order
CHAIN_NAMES = ("rootdummy", "dummy01", "bip01")
#: the chain always occupies indices 1/2/3 (point 1)
CHAIN_AT = (1, 2, 3)
#: "no bone" sentinel in a mesh group's palette table (u8)
NO_BONE = 255
CLIP_TRACK_BYTES = 28


def _find_label(buf: bytes, label: int, start: int = 0) -> int:
    return buf.find(struct.pack("<I", label), start)


# ──────────────────────────────────────────────────────────────────────
# Skeleton section serialisation
#
# Identical to bma_writer.make_skeleton_section; v0 below pins it against real
# files, so this copy cannot drift unnoticed.  (The published toolset carries
# this module too, so it cannot import the full writer.)
# ──────────────────────────────────────────────────────────────────────
def skeleton_section(bones) -> bytes:
    """Serialise a ``Skeleton2`` section from a list of bone dicts."""
    data = bytearray()
    data.extend(struct.pack("<I", len(bones)))
    for b in bones:
        nb = b["name"].encode("utf-8", errors="replace")
        data.extend(struct.pack("<I", len(nb)))
        data.extend(nb)
        data.extend(b"\x00")
        data.extend(struct.pack("<i", b["parent"]))
        data.extend(struct.pack("<fff", *b["v_start"]))
        data.extend(struct.pack("<fff", *b["v_end"]))
        data.extend(struct.pack("<fff", *b["bs_center"]))
        data.extend(struct.pack("<f", b["bs_range"]))
        data.extend(struct.pack("<I", b["flags"]))
        data.extend(struct.pack("<16f", *b["matrix"]))
    return bytes(data)


def _bone_dict(bone) -> dict:
    name, parent, vs, ve, bc, br, fl, mt = bone
    return {"name": name, "parent": int(parent),
            "v_start": tuple(float(v) for v in vs),
            "v_end": tuple(float(v) for v in ve),
            "bs_center": tuple(float(v) for v in bc),
            "bs_range": float(br), "flags": int(fl),
            "matrix": tuple(float(v) for v in mt)}


def _new_chain_bone(idx: int) -> dict:
    """One of the three inserted bones.

    Fields measured on the hand-repaired, in-game-validated reference
    (``Centaur.bma`` bones 1/2/3): a 0.05-long display bone, identity bind.
    Identity is the only mathematically safe choice here -- an identity parent
    chain cannot change any existing bone's world transform -- and it is right
    for a PORTED rig because every part chain already hangs below the former
    top-level roots.  (A stock KB rig carries real values in these slots:
    ``bip01``'s bind translation is the pelvis offset, because there the body
    chain is split AT bip01.)
    """
    return {"name": CHAIN_NAMES[idx - 1], "parent": idx - 1,
            "v_start": (0.0, 0.0, 0.0), "v_end": (0.0, 0.05, 0.0),
            "bs_center": (0.0, 0.025, 0.0), "bs_range": 0.05, "flags": 0x1,
            "matrix": (1.0, 0.0, 0.0, 0.0,
                       0.0, 1.0, 0.0, 0.0,
                       0.0, 0.0, 1.0, 0.0,
                       0.0, 0.0, 0.0, 1.0)}


# ──────────────────────────────────────────────────────────────────────
# 1. inspect + plan
# ──────────────────────────────────────────────────────────────────────
def inspect(model_path: str) -> dict:
    """Structural facts, whether a repair is needed, and why not if it is not."""
    d = read_bms(model_path)
    sk = d["skeleton"]
    n = len(sk)
    names = [b[0] for b in sk]
    par = [int(b[1]) for b in sk]
    scene_kids = [i for i, p in enumerate(par) if p == 0]
    lower = [nm.lower() for nm in names]
    chain_ok = (n >= 4 and lower[CHAIN_AT[0]] == CHAIN_NAMES[0]
                and lower[CHAIN_AT[1]] == CHAIN_NAMES[1]
                and lower[CHAIN_AT[2]] == CHAIN_NAMES[2])
    chain_elsewhere = [i for i, nm in enumerate(lower)
                       if nm in CHAIN_NAMES and i not in CHAIN_AT]
    multi_root = len(scene_kids) > 1

    blockers = []
    if n < 2:
        blockers.append("model has no skeleton to repair")
    if not scene_kids:
        blockers.append("no bone hangs under the scene root")
    if chain_elsewhere and not chain_ok:
        blockers.append(
            "the chain names exist at %s (not 1/2/3): reorder the skeleton first" % chain_elsewhere)

    return {"model": model_path, "n": n, "names": names, "par": par,
            "scene_kids": scene_kids, "chain_ok": bool(chain_ok),
            "chain_elsewhere": chain_elsewhere, "multi_root": bool(multi_root),
            "needs_repair": bool((not chain_ok) or multi_root) and not blockers,
            "blockers": blockers, "adaptive": bool(d.get("adaptive")),
            "version": d.get("version")}


def plan_repair(info: dict) -> dict:
    """The index mapping + who gets re-parented.  Pure data, writes nothing."""
    old_n = info["n"]
    if info["chain_ok"]:
        perm = list(range(old_n))
        insert = False
        # every OTHER top-level branch moves under bip01.  The chain's own
        # members must be excluded or bip01 would be re-parented onto itself
        # (a cycle)
        reparent = [i for i in info["scene_kids"] if i not in CHAIN_AT]
    else:
        perm = [0] + [i + len(CHAIN_AT) for i in range(1, old_n)]
        insert = True
        reparent = list(info["scene_kids"])
    return {"perm": perm, "old_n": old_n,
            "new_n": old_n + (len(CHAIN_AT) if insert else 0),
            "insert": insert, "insert_at": list(CHAIN_AT),
            "reparent": reparent}


def _new_skeleton(old_bones, plan: dict):
    """New bone list: inserted chain at 1/2/3, old bones shifted, roots moved."""
    perm = plan["perm"]
    new_bones = [None] * plan["new_n"]
    for old_i, bone in enumerate(old_bones):
        b = _bone_dict(bone)
        par = int(bone[1])
        b["parent"] = perm[par] if par >= 0 else -1
        new_bones[perm[old_i]] = b
    if plan["insert"]:
        for at in plan["insert_at"]:
            new_bones[at] = _new_chain_bone(at)
    # bip01's NEW index: the inserted chain sits at 1/2/3, and when the chain is
    # already present the permutation is the identity -- so it is CHAIN_AT[2]
    # in both cases.  (Writing perm[3] here was the bug that left the three
    # former top-level branches hanging off old bone 3: byte-identical except
    # for three parent fields, measured against the hand-repaired reference.)
    for old_i in plan["reparent"]:
        new_bones[perm[old_i]]["parent"] = CHAIN_AT[2]
    return new_bones


# ──────────────────────────────────────────────────────────────────────
# 2. the model surgery (no writes)
# ──────────────────────────────────────────────────────────────────────
def verify_roundtrip(model_path: str) -> dict:
    """v0: rebuilding the UNCHANGED skeleton must reproduce the original bytes."""
    with open(model_path, "rb") as f:
        data = f.read()
    skel_start = _find_label(data, LABEL_SKELETON2)
    skel_end = _find_label(data, LABEL_MESH_MATERIALS, skel_start + 4)
    orig = data[skel_start + 4:skel_end]
    rebuilt = skeleton_section([_bone_dict(b)
                                for b in read_bms(model_path)["skeleton"]])
    return {"ok": rebuilt == orig, "orig_bytes": len(orig),
            "rebuilt_bytes": len(rebuilt)}


def _slot_bone_names(data: bytes, frag_start: int) -> list:
    """(group, slot, bone index) triples read straight out of the binary."""
    version = struct.unpack_from("<I", data, 0)[0]
    has_vert_off = (version & 0xFF) >= 7
    part_count = struct.unpack_from("<I", data, frag_start + 4)[0]
    entry_size = 16 + (4 if has_vert_off else 0) + 4 + 16
    remap_off = 16 + (4 if has_vert_off else 0) + 4
    base0 = frag_start + 8
    out = []
    for gi in range(part_count):
        base = base0 + gi * entry_size
        for slot in range(16):
            v = data[base + remap_off + slot]
            if v != NO_BONE:
                out.append((gi, slot, v))
    return out, part_count


def repair_bytes(model_path: str, plan: dict, names_old) -> tuple:
    """Return (new_bytes, report).  Writes nothing."""
    with open(model_path, "rb") as f:
        data = f.read()
    old_bones = read_bms(model_path)["skeleton"]

    skel_start = _find_label(data, LABEL_SKELETON2)
    if skel_start < 0:
        raise SystemExit("[err] Skeleton2 label not found")
    skel_end = _find_label(data, LABEL_MESH_MATERIALS, skel_start + 4)
    if skel_end < 0:
        raise SystemExit("[err] MeshMaterials label not found")

    new_bones = _new_skeleton(old_bones, plan)
    new_names = [b["name"].lower() for b in new_bones]
    new_skel = skeleton_section(new_bones)

    out = bytearray()
    out.extend(data[:skel_start])
    out.extend(struct.pack("<I", LABEL_SKELETON2))
    out.extend(new_skel)
    out.extend(data[skel_end:])
    new_bytes = bytes(out)
    rep = {"skeleton_old_bytes": skel_end - (skel_start + 4),
           "skeleton_new_bytes": len(new_skel),
           "groups_remapped": 0, "skin_slots": 0, "skin_mismatch": 0,
           "attach_slots": 0, "attach_remapped": 0}

    # ---- mesh group bone_remap[16]: same bone behind every palette slot ----
    frag_start = _find_label(new_bytes, LABEL_MESH_FRAGMENTS_SKINNED, skel_start)
    if frag_start < 0:
        raise SystemExit("[err] MeshFragmentsSkinned label not found")
    before, part_count = _slot_bone_names(new_bytes, frag_start)
    buf = bytearray(new_bytes)
    perm = plan["perm"]
    version = struct.unpack_from("<I", new_bytes, 0)[0]
    has_vert_off = (version & 0xFF) >= 7
    entry_size = 16 + (4 if has_vert_off else 0) + 4 + 16
    remap_off = 16 + (4 if has_vert_off else 0) + 4
    base0 = frag_start + 8
    touched = set()
    for gi, slot, v in before:
        if v < plan["old_n"]:
            off = base0 + gi * entry_size + remap_off + slot
            buf[off] = perm[v]
            touched.add(off)
    new_bytes = bytes(buf)

    # group count is what the engine reads; report it
    rep["groups"] = int(part_count)
    rep["groups_remapped"] = int(part_count)
    rep["skin_slots"] = len(before)
    # skin equivalence: byte-level, on the NEW bytes
    after, _ = _slot_bone_names(new_bytes, frag_start)
    mism = 0
    for (b_g, b_s, b_v), (a_g, a_s, a_v) in zip(before, after):
        if b_g != a_g or b_s != a_s:
            mism += 1
            continue
        nb = perm[b_v] if b_v < plan["old_n"] else b_v
        if a_v != nb:
            mism += 1
    rep["skin_mismatch"] = mism

    # ---- AttachPoints bone indices ---------------------------------------
    at = _find_label(new_bytes, LABEL_ATTACH_POINTS)
    if at >= 0:
        cnt = struct.unpack_from("<I", new_bytes, at + 4)[0]
        rep["attach_slots"] = int(cnt)
        buf = bytearray(new_bytes)
        for k in range(min(int(cnt), ATTACH_SLOTS)):
            off = at + 8 + k * ATTACH_RECORD
            bone = struct.unpack_from("<i", buf, off)[0]
            if 0 < bone < plan["old_n"]:
                struct.pack_into("<i", buf, off, perm[bone])
                rep["attach_remapped"] += 1
                touched.add(off)
        new_bytes = bytes(buf)

    # ---- v4: outside the skeleton section EXACTLY these bytes changed -----
    # The skeleton section grows, so the tail is compared in its own
    # coordinates (both tails start at the MeshMaterials label).
    tail_before = data[skel_end:]
    tail_base = skel_start + 4 + len(new_skel)
    tail_after = new_bytes[tail_base:]
    wanted = set(o - tail_base for o in touched)
    if len(tail_before) == len(tail_after):
        drifted = {i for i in range(len(tail_after))
                   if tail_after[i] != tail_before[i]}
    else:
        drifted = {-1}
    rep["prefix_identical"] = (new_bytes[:skel_start + 4]
                               == data[:skel_start + 4])
    rep["tail_unchanged_bytes"] = len(tail_before) - len(drifted)
    rep["changed_outside"] = len(drifted)
    rep["changed_outside_expected"] = len(wanted)
    rep["outside_only_expected"] = (rep["prefix_identical"]
                                   and drifted == wanted)
    # ---- new chain actually occupies 1/2/3 ------------------------------
    rep["chain_at_1_2_3"] = all(new_names[i] == CHAIN_NAMES[i - 1]
                                for i in CHAIN_AT)
    rep["scene_root_children"] = [i for i, b in enumerate(new_bones)
                                  if b["parent"] == 0]
    return new_bytes, rep


def chain_coverage(model_path: str):
    """The normalizer's own measure: skinned-vertex coverage of index 3.

    Reuses ``locomotion_normalize._chain_stats`` so the repair and the tool
    that refused the rig cannot disagree about what "covered" means.

    The per-path memo is dropped first: the tool measures a rig BEFORE repairing
    it (that is how it knew the rig was broken), and the caller of this function
    is asking about the file as it is NOW.  Trusting the memo made the read-back
    of a freshly repaired model report the old 0.0 coverage and roll the whole
    transaction back
    """
    try:
        import locomotion_normalize as LN
    except Exception as exc:
        return {"ok": None, "reason": "no locomotion_normalize: %s" % exc}
    try:
        LN._CHAIN_CACHE.pop(os.path.normcase(os.path.abspath(model_path)), None)
    except Exception:
        pass
    st = LN._chain_stats(model_path)
    if not st or not st.get("total"):
        return {"ok": None, "reason": "no skinned vertices readable"}
    cov = st["cov"][CHAIN_AT[2]] / float(st["total"])
    return {"ok": abs(cov - 1.0) < 1e-9, "coverage": cov,
            "total": st["total"], "n": st["n"]}


# ──────────────────────────────────────────────────────────────────────
# 3. the clip surgery (no writes)
# ──────────────────────────────────────────────────────────────────────
def _clip_mapping(plan: dict, bone_count: int):
    """(perm_old_to_new, inserted_slots) for a clip with `bone_count` tracks."""
    if bone_count == plan["new_n"]:
        return None, []
    if bone_count == plan["old_n"]:
        return plan["perm"], (plan["insert_at"] if plan["insert"] else [])
    raise ValueError("clip has %d tracks; model has %d (old) / %d (new)"
                     % (bone_count, plan["old_n"], plan["new_n"]))


def _mat(pos, q):
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [[1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy), pos[0]],
            [2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx), pos[1]],
            [2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy), pos[2]],
            [0.0, 0.0, 0.0, 1.0]]


def _mul(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
            for r in range(4)]


def _worlds(fr, par, n):
    """World matrices of one FRAME: `fr[bone] = (pos, quat)`.

    Iterative with cycle detection: a corrupt parent array must produce a
    reported failure, not a RecursionError deep inside the repair.
    """
    out = [None] * n
    for i in range(n):
        if out[i] is not None:
            continue
        chain = []
        j = i
        while 0 <= j < n and out[j] is None:
            if j in chain:
                raise ValueError("cyclic parent chain at bone %d" % j)
            chain.append(j)
            j = par[j]
        base = out[j] if 0 <= j < n else None
        for k in reversed(chain):
            loc = _mat(fr[k][0], fr[k][1])
            base = loc if base is None else _mul(base, loc)
            out[k] = base
    return out


IDENT = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))


def locals_preserved(old_frames, new_frames, perm, inserted=()):
    """Structural guarantee: every old bone's local TRS moved VERBATIM to
    ``perm[i]``, and every inserted slot is exactly identity.

    Stronger than the FK comparison and cheaper: the FK check can be blind to a
    misplacement when the bones involved happen to share a transform (measured
    on a clip whose first bones are all identity), this cannot.
    """
    for fi in range(len(old_frames)):
        fr_old, fr_new = old_frames[fi], new_frames[fi]
        for old_i, bone in enumerate(fr_old):
            a = fr_new[perm[old_i]]
            if (tuple(a[0]) != tuple(bone[0])
                    or tuple(a[1]) != tuple(bone[1])):
                return False, (fi, old_i)
        for at in inserted:
            a = fr_new[at]
            if tuple(a[0]) != IDENT[0] or tuple(a[1]) != IDENT[1]:
                return False, (fi, at)
    return True, None


def fk_ok(old_frames, new_frames, par_before, par_after, perm, tol=1e-6):
    """Per-bone FK no-op between two measurement of the same clip.

    ``old_frames`` are indexed by the OLD bone order, ``new_frames`` by the new
    one (bone ``perm[i]`` carries the same local transform as old bone ``i``),
    so the world matrices of every old bone must be identical.  Comparing one
    set of frames against itself would pass unconditionally -- the two sides
    must come from two different readings (before/after a write).
    """
    n_new = len(par_after)
    worst, worst_bone = 0.0, -1
    for fi in range(min(len(old_frames), len(new_frames))):
        fr_old = old_frames[fi]
        fr_new = new_frames[fi]
        wb = _worlds(fr_old, par_before, len(par_before))
        wa = _worlds(fr_new, par_after, n_new)
        for old_i in range(len(par_before)):
            a, b = wb[old_i], wa[perm[old_i]]
            for r in range(4):
                for c in range(4):
                    d = abs(a[r][c] - b[r][c])
                    if d > worst:
                        worst, worst_bone = d, old_i
    return worst <= tol, worst, worst_bone


def build_clip(path: str, plan: dict, par_before, par_after) -> dict:
    """Compute (never write) the repaired bytes of one clip + its checks."""
    hdr, frames = read_bsa(path)
    bc = int(hdr["bone_count"])
    perm, inserted = _clip_mapping(plan, bc)
    if perm is None:
        return {"path": path, "action": "already-repaired",
                "frames": len(frames), "bone_count": bc, "fk_ok": True,
                "worst": 0.0, "worst_bone": -1, "ready": False}
    ident = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    new_frames = []
    for fr in frames:
        row = [None] * plan["new_n"]
        for old_i, bone in enumerate(fr):
            row[perm[old_i]] = (tuple(bone[0]), tuple(bone[1]))
        for at in inserted:
            row[at] = ident
        new_frames.append(row)
    ok, worst, worst_bone = fk_ok(frames, new_frames, par_before, par_after,
                                  perm)
    lp_ok, lp_where = locals_preserved(frames, new_frames, perm, inserted)
    hdr2 = dict(hdr)
    hdr2["bone_count"] = plan["new_n"]
    return {"path": path, "action": "remapped", "frames": len(new_frames),
            "bone_count": plan["new_n"], "fk_ok": bool(ok), "worst": worst,
            "worst_bone": worst_bone, "locals_ok": bool(lp_ok),
            "locals_where": lp_where, "ready": True, "header": hdr2,
            "frames_new": new_frames, "frames_old": frames,
            "perm": list(perm), "inserted": list(inserted)}


def _packed(hdr) -> int:
    return ((int(hdr.get("version_hi", 2) or 0) << 16)
            | int(hdr.get("version_lo", 0) or 0))


def _read_boxes(path: str, frames):
    """The 72B box payload of the OLD image, or None.

    The offset MUST come from the OLD shape.  A repair changes ``bone_count``,
    and the header handed to the writer carries the NEW one: seeking the old
    file with it lands in the wrong bytes -- or past the end, which is exactly
    how this used to end up writing 72 zeros over a real box block.
    """
    if not frames:
        return None
    off = 20 + len(frames) * (len(frames[0]) * 28 + 4) + 4
    try:
        with open(path, "rb") as fh:
            fh.seek(off)
            blob = fh.read(72)
    except OSError:
        return None
    return blob if len(blob) == 72 else None


def carried_boxes(built: dict):
    """Box payload this clip keeps, or ValueError when a v2.2 clip cannot.

    A bone remap keeps locals/FK, so the skinned geometry -- and therefore the
    boxes -- is unchanged: carrying the OLD payload is exact.  What must never
    happen is writing ``count=3`` + 72 zeros, because the engine ACCEPTS that
    degenerate box and replaces the static model box with it.
    """
    payload = _read_boxes(built["path"], built["frames_old"])
    if payload is None and _packed(built["header"]) >= 0x00020002:
        raise ValueError(
            "%s: v2.2 anim boxes are unreadable; refusing to write 72 zeros"
            % os.path.basename(built["path"]))
    return payload


def write_clip(dst: str, built: dict, payload=None) -> None:
    if payload is None:
        payload = carried_boxes(built)
    write_bsa(dst, built["header"],
              [tuple(fr) for fr in built["frames_new"]], sentry_data=payload)


# ──────────────────────────────────────────────────────────────────────
# 4. the whole job
# ──────────────────────────────────────────────────────────────────────
def _declared_clips(atom_path: str):
    """(clip paths, model path or None) exactly as the atom declares them."""
    try:
        import locomotion_normalize as LN
    except Exception:
        return [], None
    try:
        model, roles = LN._roles_from_atom(atom_path)
    except Exception:
        return [], None
    paths = []
    for key in sorted(roles):
        v = roles[key]
        for p in (v if isinstance(v, list) else [v]):
            if isinstance(p, str) and p and p not in paths:
                paths.append(p)
    return paths, model


def _model_stem(model_path: str) -> str:
    base = os.path.basename(model_path)
    return base[:-4] if base.lower().endswith(".bma") else base


def clip_set(model_path: str, atom_path: str = "", old_n: int = None) -> dict:
    """Every clip that must be rewritten, and what was deliberately left out.

    The ATOM is the unit's own index, but a ported family also carries clips
    that other atoms reference (an army atom's ``move_uni``, a rare idle wired
    from elsewhere).  A clip left at the old track count makes the engine read
    bone i from someone else's track -- worse than not repairing -- so the set
    is the DECLARED clips plus every ``<stem>_*.bsa`` beside the model that
    still carries the old track count.

    The stem prefix is exact (``stem + "_"``), so a same-directory SECOND
    creature whose name merely starts with the same letters is not swept in
    (measured: ``atoms/human/axthrower/`` holds ``axthrower_*`` and
    ``axthrowerthick_*``, two different rigs).  Anything else found with the old
    count is REPORTED, never touched.
    """
    declared, atom_model = ([], None)
    if atom_path:
        declared, atom_model = _declared_clips(atom_path)
    stem = _model_stem(model_path).lower() + "_"
    mdir = os.path.dirname(os.path.abspath(model_path))
    swept, others = [], []
    for fn in sorted(os.listdir(mdir)) if os.path.isdir(mdir) else []:
        if not fn.lower().endswith(".bsa"):
            continue
        path = os.path.join(mdir, fn)
        if any(os.path.normcase(path) == os.path.normcase(d) for d in declared):
            continue
        try:
            hdr, _frames = read_bsa(path)
        except Exception:
            continue
        if old_n is not None and int(hdr["bone_count"]) != old_n:
            continue
        (swept if fn.lower().startswith(stem) else others).append(path)
    return {"declared": declared, "swept": swept, "others": others,
            "atom_model": atom_model,
            "all": declared + swept}


def repair(model_path: str, atom_path: str = "", apply: bool = False,
           preview_dir: str = "", log=print) -> dict:
    """Plan, verify, and (only with apply=True) write the repair."""
    info = inspect(model_path)
    if info["blockers"]:
        return {"ok": False, "stage": "inspect", "model": model_path,
                "blockers": info["blockers"], "info": info}
    if not info["needs_repair"]:
        return {"ok": True, "stage": "inspect", "model": model_path,
                "no_repair_needed": True, "info": info, "clips": []}

    plan = plan_repair(info)
    cs = clip_set(model_path, atom_path, old_n=info["n"])
    clips = cs["all"]

    # v0 before anything else: the serializer must reproduce the original
    rt = verify_roundtrip(model_path)
    if not rt["ok"]:
        return {"ok": False, "stage": "roundtrip", "model": model_path,
                "info": info, "roundtrip": rt,
                "error": "skeleton-section serialisation does not round-trip; "
                         "refusing to touch the file"}

    new_bones = _new_skeleton(read_bms(model_path)["skeleton"], plan)
    par_before = list(info["par"])
    par_after = [b["parent"] for b in new_bones]

    new_bytes, brep = repair_bytes(model_path, plan, info["names"])

    rep = {"ok": True, "model": model_path, "atom": atom_path,
           "info": info, "roundtrip": rt, "bma": brep, "clips": [],
           "clips_declared": cs["declared"], "clips_swept": cs["swept"],
           "clips_other": cs["others"],
           "plan": {"insert": plan["insert"], "old_n": plan["old_n"],
                    "new_n": plan["new_n"], "insert_at": plan["insert_at"],
                    "reparent": plan["reparent"], "perm_head": plan["perm"][:6]},
           "notes": []}
    if cs["others"]:
        rep["notes"].append(
            "NOT repaired (another model's clips in the same directory): %s"
            % ", ".join(os.path.basename(p) for p in cs["others"]))

    # ---- clips -----------------------------------------------------------
    for p in clips:
        if not os.path.isfile(p):
            rep["clips"].append({"path": p, "action": "absent"})
            continue
        try:
            rep["clips"].append(build_clip(p, plan, par_before, par_after))
        except BaseException as exc:
            rep["clips"].append({"path": p, "action": "error",
                                 "error": "%s: %s" % (type(exc).__name__, exc)})
    bad_fk = [c for c in rep["clips"] if c.get("fk_ok") is False]
    bad_lp = [c for c in rep["clips"] if c.get("locals_ok") is False]
    errs = [c for c in rep["clips"] if c.get("action") == "error"]
    rep["fk_failures"] = [c["path"] for c in bad_fk]
    rep["locals_failures"] = [c["path"] for c in bad_lp]
    rep["clip_errors"] = [c["path"] for c in errs]
    if bad_fk or bad_lp or errs:
        rep["ok"] = False

    # ---- v2 coverage, measured on a temp copy of the repaired model -------
    tmp_dir = preview_dir or os.path.join(os.environ.get("TEMP", "."), "opencode")
    os.makedirs(tmp_dir, exist_ok=True)
    tmp_bma = os.path.join(tmp_dir, "_rigrepair_preview.bma")
    with open(tmp_bma, "wb") as f:
        f.write(new_bytes)
    cov = chain_coverage(tmp_bma)
    rep["coverage"] = cov
    if cov.get("ok") is False:
        rep["ok"] = False
    rep["checks"] = {
        "v0_roundtrip": bool(rt["ok"]),
        "v2_skin_slots": brep["skin_slots"],
        "v2_skin_mismatch": brep["skin_mismatch"],
        "v2_coverage": cov.get("coverage"),
        "v4_outside_changed": brep["changed_outside"],
        "v4_outside_expected": brep["changed_outside_expected"],
        "v4_outside_only_expected": bool(brep["outside_only_expected"]),
        "chain_at_1_2_3": bool(brep["chain_at_1_2_3"]),
    }
    if brep["skin_mismatch"] or not brep["outside_only_expected"]:
        rep["ok"] = False
    if cov.get("ok") is False:
        rep["ok"] = False
    if rep["ok"]:
        for c in rep["clips"]:
            if c.get("ready") and int(c["bone_count"]) != plan["new_n"]:
                rep["ok"] = False                      # v3 sentinel
                rep["notes"].append(
                    "sentinel: %s would end with %s tracks, expected %d"
                    % (c["path"], c["bone_count"], plan["new_n"]))

    if not apply:
        rep["dry_run"] = True
        rep["preview_model"] = tmp_bma
        if atom_path:
            # preview clips next to the preview model, so the viewer can open
            # the pair without any chance of confusing them with the originals
            prev = []
            for c in rep["clips"]:
                if c.get("ready"):
                    dst = os.path.join(tmp_dir,
                                       "_rigrepair_" + os.path.basename(c["path"]))
                    try:
                        write_clip(dst, c)
                    except ValueError as exc:
                        # dry run: report, do not half-preview
                        rep["notes"].append(str(exc))
                        continue
                    prev.append(dst)
            rep["preview_clips"] = prev
        return rep

    # ---- apply -----------------------------------------------------------
    if not atom_path:
        rep["ok"] = False
        rep["error"] = ("--apply needs --atom: only the atom knows every clip "
                        "of the unit, and a model repaired without its clips "
                        "would be read bone-by-bone into the wrong tracks")
        return rep
    # ---- preflight the v2.2 box payloads, BEFORE anything is written -------
    # The model file is written first and there is no rollback by design, so a
    # refusal discovered while writing clip #3 would leave a half-repaired unit.
    payloads = {}
    for c in rep["clips"]:
        if not c.get("ready"):
            continue
        try:
            payloads[c["path"]] = carried_boxes(c)
        except ValueError as exc:
            rep["ok"] = False
            rep["error"] = str(exc)
            return rep
    targets = [model_path] + [c["path"] for c in rep["clips"]
                              if c.get("ready")]
    for path in targets:
        bak = path + ".bak"
        if os.path.exists(bak):
            rep["ok"] = False
            rep["error"] = "backup already exists, refusing to overwrite: %s" % bak
            return rep
    for path in targets:
        shutil.copy2(path, path + ".bak")
    with open(model_path, "wb") as f:
        f.write(new_bytes)
    written = [model_path]
    post = []
    for c in rep["clips"]:
        if not c.get("ready"):
            continue
        write_clip(c["path"], c, payloads.get(c["path"]))
        written.append(c["path"])
        # v1/v3 measured on what is NOW on disk, not on the in-memory frames
        try:
            h2, f2 = read_bsa(c["path"])
            ok2, w2, b2 = fk_ok(c["frames_old"], f2, par_before, par_after,
                                c["perm"])
            lp2, _lpw = locals_preserved(c["frames_old"], f2, c["perm"],
                                         c.get("inserted", []))
            post.append({"path": c["path"], "tracks": int(h2["bone_count"]),
                         "expected": plan["new_n"], "fk_ok": bool(ok2),
                         "locals_ok": bool(lp2), "worst": w2,
                         "worst_bone": b2})
        except BaseException as exc:
            post.append({"path": c["path"],
                         "error": "%s: %s" % (type(exc).__name__, exc)})
    rep["verified_after_write"] = post
    bad = [p for p in post if p.get("fk_ok") is False or "error" in p
           or p.get("locals_ok") is False
           or p.get("tracks") != plan["new_n"]]
    rep["post_write_failures"] = [p["path"] for p in bad]
    # and the model that is now on disk
    info2 = inspect(model_path)
    rep["model_after_write"] = {"chain_ok": info2["chain_ok"],
                                "scene_root_children": info2["scene_kids"],
                                "n": info2["n"]}
    if bad or not info2["chain_ok"] or info2["scene_kids"] != [CHAIN_AT[0]]:
        rep["ok"] = False
    rep["written"] = written
    rep["applied"] = True
    # drop the preview copy: the real files are now the truth
    try:
        os.unlink(tmp_bma)
    except OSError:
        pass
    return rep


# ──────────────────────────────────────────────────────────────────────
# 5. CLI
# ──────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(
        description="Give a ported BMA the KB three-dummy root chain "
                    ".  Default: dry-run.")
    ap.add_argument("model", help="the .bma to repair")
    ap.add_argument("--atom", default="",
                    help="the atom declaring the unit's clips; REQUIRED with "
                         "--apply (clips must be rewritten together)")
    ap.add_argument("--apply", action="store_true",
                    help="write in place (with .bak) and rewrite every clip")
    ap.add_argument("--preview-dir", default="",
                    help="where the dry-run preview model/clips go "
                         "(default %%TEMP%%/opencode)")
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    args = ap.parse_args()

    if not os.path.isfile(args.model):
        print("[err] no such model: %s" % args.model, file=sys.stderr)
        return 2
    rep = repair(args.model, atom_path=args.atom, apply=args.apply,
                 preview_dir=args.preview_dir,
                 log=(lambda *a: None) if args.json else print)
    if args.json:
        safe = dict(rep)
        safe["clips"] = [{k: v for k, v in c.items()
                          if k not in ("frames_new", "header")}
                         for c in rep.get("clips", [])]
        print(json.dumps(safe, indent=2, ensure_ascii=False))
        if not rep.get("ok"):
            return 1
        return 0 if (rep.get("applied") or rep.get("no_repair_needed")) else 3

    info = rep.get("info") or {}
    print("model : %s" % args.model)
    print("bones: %d   scene-root children: %s   chain at 1/2/3: %s"
          % (info.get("n", -1), info.get("scene_kids"), info.get("chain_ok")))
    if rep.get("blockers"):
        print("REFUSED: %s" % "; ".join(rep["blockers"]))
        return 1
    if rep.get("no_repair_needed"):
        print("nothing to do: the rig already carries the chain at 1/2/3 with a "
              "single top-level branch")
        return 0
    if rep.get("error"):
        print("ERROR: %s" % rep["error"])
        return 1
    pl = rep["plan"]
    print("plan: %s, %d bones -> %d, chain at %s; re-parent %s under bip01"
          % ("INSERT the three dummies" if pl["insert"] else "re-parent only",
             pl["old_n"], pl["new_n"], pl["insert_at"], pl["reparent"]))
    ch = rep["checks"]
    print("checks: v0 roundtrip=%s | v2 skin slots=%d mismatch=%d coverage=%s "
          "| v4 changed-outside=%d (expected %d, only-expected=%s) "
          "| chain@1/2/3=%s"
          % (ch["v0_roundtrip"], ch["v2_skin_slots"], ch["v2_skin_mismatch"],
             ("%.4f" % ch["v2_coverage"]) if ch["v2_coverage"] is not None
             else "n/a", ch["v4_outside_changed"], ch["v4_outside_expected"],
             ch["v4_outside_only_expected"], ch["chain_at_1_2_3"]))
    print("       groups=%d attach slots=%d (remapped %d)"
          % (rep["bma"]["groups"], rep["bma"]["attach_slots"],
             rep["bma"]["attach_remapped"]))
    print("       clips: %d declared + %d swept by stem"
          % (len(rep["clips_declared"]), len(rep["clips_swept"])))
    for c in rep["clips"]:
        print("   clip %-34s %-16s fc=%-4s tracks=%-4s fk=%s locals=%s%s"
              % (os.path.basename(c["path"]), c.get("action"), c.get("frames"),
                 c.get("bone_count"), c.get("fk_ok"), c.get("locals_ok"),
                 ("  worst=%g@bone%s" % (c["worst"], c["worst_bone"]))
                 if c.get("fk_ok") is False else ""))
        if c.get("error"):
            print("        %s" % c["error"])
    for n in rep.get("notes", []):
        print("   note: %s" % n)
    if rep.get("dry_run"):
        print("\nDRY RUN: nothing written."
              "\n  preview model: %s" % rep.get("preview_model"))
        for p in rep.get("preview_clips", [])[:4]:
            print("  preview clip: %s" % p)
        print("  add --apply --atom <atom> to write it for real")
        return 0 if rep.get("ok") else 1
    print("\nwritten: %d file(s), backups: *.bak" % len(rep.get("written", [])))
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
