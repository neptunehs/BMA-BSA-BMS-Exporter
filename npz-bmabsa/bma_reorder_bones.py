#!/usr/bin/env python3
"""
Reorder a read-back BMA's skeleton to match an original BMA's bone order.

After the GLB refine loop (bma_to_glb -> Blender subdivide -> glb_to_bma), the
read-back BMA's bone order is whatever Blender re-exported (joints reordered).
The engine composes palette[i] = bind[i] x world_anim[i] BY INDEX, so pairing
the refined BMA with the ORIGINAL BSA distorts animation. This tool rewrites
the skeleton section (bone order + parent indices) and each group's
bone_remap[16] values (global bone indices) to match the original BMA.
Vertex palette slot indices (0-15 per group) are untouched — only the remap
table values change.

Usage:
    python bma_reorder_bones.py <reordered_in.bma> <original.bma> <output.bma>
    python bma_reorder_bones.py <input.bma> --reorder-to <original.bma> --output <output.bma>

Bone-name normalization is INDEX-AWARE (2026-08-09, fix for batch refine
failures): bone01<->dummy01 are treated as the same bone ONLY in the dummy
slots (indices 0-2). A skeleton may also contain a real BUSINESS bone
named "bone01" (e.g. 1amelie3.bma [168], archdemon.bma [19]); those keep
their own name so they never collide with the dummy-slot "dummy01". See
_norm/_norm_at/_norm_keys below and the 留痕.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bms_reader import read_bms  # noqa: E402
from bma_writer import make_skeleton_section  # noqa: E402

# ── BMA binary section labels ───────────────────────────────────────────

LABEL_SKELETON2 = 0x00001441
LABEL_MESH_MATERIALS = 0x0005535B
LABEL_MESH_FRAGMENTS = 0x02238ECB


# ── Bone-name normalization for skeleton matching ────────────────────
# Dummy bones always occupy skeleton indices 0-2 (scene root / rootdummy /
# bone01-or-dummy01). The read-back pipeline (glb_to_bma.add_dummy_bones)
# names the THIRD dummy "bone01", while original game BMAs name it
# "dummy01". To match them we normalize bone01->dummy01, but ONLY in the
# dummy slots (index < _DUMMY_SLOT_COUNT): a skeleton may ALSO contain a
# real BUSINESS bone named "bone01" (1amelie3.bma [168] bind_t=[-0.1287,
# -0.9066, 0.3426], archdemon.bma [19], chosha.bma [3], shiva.bma [3],...).
# Collapsing those too would make them collide with the dummy-slot
# "dummy01" in the name->index map and hard-error with "Duplicate normalized
# name in original" (bug fixed 2026-08-09 留痕
# "bma_reorder_bones bone01 归一化重名"). algae_brown_single.bma is the
# edge case where the business bone01 sits inside the dummy-slot range
# (dummy01@1 + business bone01@2) — _norm_keys() keeps it distinct via the
# conflict fallback below.
_DUMMY_SLOT_COUNT = 3


def _norm(name: str) -> str:
    """Normalize bone name for matching (case + strip only).

    Deliberately does NOT map bone01->dummy01 — that mapping is only valid
    for dummy-slot bones (index < _DUMMY_SLOT_COUNT), see _norm_at().
    """
    n = name.strip().lower()
    return n


def _norm_at(name: str, idx: int) -> str:
    """Index-aware normalization: in the dummy slots (0-2), treat "bone01"
    and "dummy01" as the same bone (read-back vs original naming); business
    bones (idx >= _DUMMY_SLOT_COUNT) keep "bone01" as-is so a real business
    bone01 never collapses into the dummy-slot "dummy01" namespace.
    """
    n = _norm(name)
    if idx < _DUMMY_SLOT_COUNT and n == "bone01":
        n = "dummy01"
    return n


def _norm_keys(skel) -> list:
    """Per-index normalized names, with dummy-slot conflict resolution.

    Returns a list parallel to ``skel`` where entry i = _norm_at(name_i, i),
    EXCEPT when a dummy-slot "bone01" (idx < _DUMMY_SLOT_COUNT) would
    collapse onto a real "dummy01" key that is already present: the dummy
    slot is already taken by "dummy01", so that "bone01" is a genuine
    business bone (algae_brown_single.bma: dummy01@1 + bone01@2) and keeps
    its own raw name instead of collapsing.
    """
    keys = []
    used = set()
    for i, b in enumerate(skel):
        key = _norm_at(b[0], i)
        if key in used:
            fallback = _norm(b[0])
            if fallback != key and fallback not in used:
                key = fallback
        keys.append(key)
        used.add(key)
    return keys


def _find_label(data: bytes, label: int, start: int = 0) -> int:
    for i in range(start, len(data) - 4):
        if struct.unpack_from("<I", data, i)[0] == label:
            return i
    return -1


def build_permutation(src_skel, tgt_skel) -> list:
    """Return perm[src_idx] = tgt_idx, matching bones by normalized name.

    Hard-errors on any unmatched bone, duplicate normalized name, or bone
    count mismatch (no silent fallback — the same contract as glb_to_bsa).
    """
    if len(src_skel) != len(tgt_skel):
        raise SystemExit(
            f"[error] Bone count mismatch: source {len(src_skel)} vs "
            f"original {len(tgt_skel)}"
        )
    tgt_by_name = {}
    for i, k in enumerate(_norm_keys(tgt_skel)):
        if k in tgt_by_name:
            raise SystemExit(
                f"[error] Duplicate normalized name in original: {tgt_skel[i][0]!r}")
        tgt_by_name[k] = i
    perm = []
    src_keys = _norm_keys(src_skel)
    for i, k in enumerate(src_keys):
        if k not in tgt_by_name:
            raise SystemExit(
                f"[error] Source bone {src_skel[i][0]!r} not found in original skeleton "
                f"(normalized {k!r})"
            )
        perm.append(tgt_by_name[k])
    # Bijection check (each target index used exactly once).
    if sorted(perm) != list(range(len(tgt_skel))):
        raise SystemExit("[error] Normalized-name matching is not a bijection")
    return perm


def bone_order_matches(bma_path: str, orig_bma_path: str) -> bool:
    """True when bma_path's normalized bone-name sequence == the original's.

    Decision criterion for --reorder-to (spec: 判断标准 = 归一化骨名序列
    是否一致, NOT byte/index comparison — group bone_remap values do not
    need to equal the original, reordering only guarantees the slot→global
    bone semantics are preserved).
    """
    src = read_bms(bma_path)
    tgt = read_bms(orig_bma_path)
    if len(src["skeleton"]) != len(tgt["skeleton"]):
        return False
    # Use the same _norm_keys sequence as build_permutation/verify_reorder
    # (with dummy-slot conflict fallback) so the "normalized bone-name
    # sequence" definition is single-source — no latent divergence between
    # "should reorder?" (this check) and "can reorder?" (build_permutation).
    return _norm_keys(src["skeleton"]) == _norm_keys(tgt["skeleton"])


def reorder_bma(src_path: str, tgt_path: str, out_path: str) -> dict:
    """Reorder src BMA's skeleton to tgt BMA's bone order; write out_path.

    Returns a dict with verification numbers (name/bind/parent/remap).
    """
    src = read_bms(src_path)
    tgt = read_bms(tgt_path)
    perm = build_permutation(src["skeleton"], tgt["skeleton"])

    # ── Rebuild skeleton section (target order, original names, source data)
    new_bones = [None] * len(perm)
    for si in range(len(perm)):
        ti = perm[si]
        _, parent, v_start, v_end, bs_center, bs_range, bflags, matrix = src["skeleton"][si]
        # Adopt the ORIGINAL name (name sequence must equal the original);
        # keep the SOURCE bind/boxes/flags (refined data is the deploy truth).
        tgt_name = tgt["skeleton"][ti][0]
        new_parent = perm[parent] if parent >= 0 else -1
        new_bones[ti] = {
            "name": tgt_name,
            "parent": new_parent,
            "v_start": list(v_start),
            "v_end": list(v_end),
            "bs_center": list(bs_center),
            "bs_range": bs_range,
            "flags": bflags,
            "matrix": list(matrix),
        }
    new_skel = make_skeleton_section(new_bones)

    # ── Splice skeleton section into the binary ──────────────────────
    with open(src_path, "rb") as f:
        data = f.read()
    skel_start = _find_label(data, LABEL_SKELETON2)
    if skel_start < 0:
        raise SystemExit("[error] Skeleton2 label not found")
    skel_end = _find_label(data, LABEL_MESH_MATERIALS, skel_start + 4)
    if skel_end < 0:
        raise SystemExit("[error] MeshMaterials label not found")
    out = bytearray()
    out.extend(data[:skel_start])
    out.extend(struct.pack("<I", LABEL_SKELETON2))
    out.extend(new_skel)
    out.extend(data[skel_end:])
    new_bytes = bytes(out)

    # ── Remap group bone_remap[16] values in place (on the NEW binary) ─
    # Group entry (BMA v6): vfmt(4) mat_id(4) idx_off(4) idx_sz(4)
    # bones_per_vert(4) bone_remap[16] = 36B; v7+ inserts vert_off(4).
    version = struct.unpack_from("<I", new_bytes, 0)[0]
    has_vert_off = (version & 0xFF) >= 7
    frag_start = _find_label(new_bytes, LABEL_MESH_FRAGMENTS, skel_start)
    if frag_start < 0:
        raise SystemExit("[error] MeshFragmentsSkinned label not found")
    part_count = struct.unpack_from("<I", new_bytes, frag_start + 4)[0]
    group_base = frag_start + 8
    entry_size = 16 + (4 if has_vert_off else 0) + 4 + 16
    remap_off = 16 + (4 if has_vert_off else 0) + 4
    for gi in range(part_count):
        base = group_base + gi * entry_size
        for slot in range(16):
            v = new_bytes[base + remap_off + slot]
            if v < len(perm):  # 255/84 NO_BONE sentinels stay
                out[base + remap_off + slot] = perm[v]
    new_bytes = bytes(out)

    # ── Write ────────────────────────────────────────────────────────
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(new_bytes)

    return verify_reorder(src, out_path, tgt_path)


def verify_reorder(src_mesh, out_path: str, tgt_path: str) -> dict:
    """Verify the reordered BMA matches the original bone order/names.

    src_mesh is the PRE-reorder read_bms result (passed in, not re-read from
    disk — in in-place mode (src_path == out_path) re-reading would compare
    the output against itself and make the remap semantic check vacuous).
    """
    out = read_bms(out_path)
    tgt = read_bms(tgt_path)

    # 1. Bone name sequence (exact) vs original
    names_ok = [a[0] == b[0] for a, b in zip(out["skeleton"], tgt["skeleton"])]
    name_mismatch = sum(1 for ok in names_ok if not ok)

    # 2. Bind per name (max diff)
    tgt_keys = _norm_keys(tgt["skeleton"])
    tgt_by_name = {}
    for i, k in enumerate(tgt_keys):
        tgt_by_name[k] = tgt["skeleton"][i][7]
    out_keys = _norm_keys(out["skeleton"])
    max_bind_diff = 0.0
    worst = None
    for i, b in enumerate(out["skeleton"]):
        tm = tgt_by_name.get(out_keys[i])
        if tm is None:
            continue
        d = max(abs(tm[k] - b[7][k]) for k in range(16))
        if d > max_bind_diff:
            max_bind_diff = d
            worst = (b[0], d)

    # 3. Parent per name
    tgt_parent = {}
    for i, k in enumerate(tgt_keys):
        tgt_parent[k] = tgt["skeleton"][i][1]
    parent_mismatch = 0
    for i, b in enumerate(out["skeleton"]):
        if tgt_parent[out_keys[i]] != b[1]:
            parent_mismatch += 1

    # 4. Group remap semantic preservation: remap values' bone NAMES must
    # match between source (pre-reorder) and output (post-reorder).
    # (Group partition itself is recomputed by the refine loop's
    # _greedy_grouping, so only the slot->bone semantics must hold.)
    src = src_mesh
    src_keys = _norm_keys(src["skeleton"])
    remap_semantic_mismatch = 0
    for sg, og in zip(src["groups"], out["groups"]):
        for sv, ov in zip(sg[6], og[6]):
            if sv >= len(src_keys) and ov >= len(out_keys):
                continue  # NO_BONE sentinel on both sides
            skey = src_keys[sv] if sv < len(src_keys) else None
            okey = out_keys[ov] if ov < len(out_keys) else None
            if skey != okey:
                remap_semantic_mismatch += 1
    return {
        "bones": len(out["skeleton"]),
        "name_mismatch": name_mismatch,
        "max_bind_diff": max_bind_diff,
        "worst_bind": worst,
        "parent_mismatch": parent_mismatch,
        "remap_semantic_mismatch": remap_semantic_mismatch,
    }


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Reorder a read-back BMA's skeleton to an original BMA's bone order",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", nargs="?", help="Input .bma (read-back / reordered) file")
    ap.add_argument("original", nargs="?", help="Original .bma (bone-order reference)")
    ap.add_argument("output", nargs="?", help="Output .bma file")
    ap.add_argument("--reorder-to", help="Original .bma to match bone order")
    ap.add_argument("--output", dest="output_flag", help="Output .bma file")
    args = ap.parse_args()

    src = args.input
    tgt = args.reorder_to or args.original
    dst = args.output_flag or args.output
    if not src or not tgt or not dst:
        ap.error("usage: bma_reorder_bones.py <input.bma> <original.bma> <output.bma> "
                 "or <input.bma> --reorder-to <orig.bma> --output <out.bma>")

    if not os.path.isfile(src):
        ap.error(f"Input file not found: {src}")
    if not os.path.isfile(tgt):
        ap.error(f"Reference file not found: {tgt}")

    print(f"[info] Source:     {src}")
    print(f"[info] Reorder to: {tgt}")
    print(f"[info] Output:     {dst}")
    res = reorder_bma(src, tgt, dst)
    print(f"[ok] Wrote {dst}")
    print(f"     Bones: {res['bones']}")
    print(f"     Name sequence mismatch vs original: {res['name_mismatch']}")
    print(f"     Parent mismatch vs original:        {res['parent_mismatch']}")
    print(f"     Group remap semantic mismatch:      {res['remap_semantic_mismatch']}")
    print(f"     Max bind diff vs original (per name): {res['max_bind_diff']:.6g}"
          + (f" at {res['worst_bind'][0]}" if res["worst_bind"] else ""))


if __name__ == "__main__":
    main()
