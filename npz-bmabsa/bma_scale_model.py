#!/usr/bin/env python3
"""
Scale an existing BMA by a uniform factor (or to an auto target height) with
byte-level in-place patching, and optionally rescale the paired BSA translation
channels so bind x world_anim stays consistent (P = I at frame 0).

Modes
-----
- ``bounds`` : scale skeleton geometric domain only (v_start/v_end/bs_center,
  recompute bs_range, bind matrix translation).  Does NOT touch vertex data.
- ``vertex`` : repack vertex positions (adaptive ps/raw) AND sync skeleton.
- ``full``   : vertex + bounds + optional MeshBoneBoxes first-10-float rewrite.

All edits are fixed-size in place, so the output file length is identical to
the input.  Material block, indices, groups, bone slots, weights, normals, UVs
and trailing bytes are preserved byte-for-byte.

Factor selection
----------------
- ``--factor F`` : explicit uniform factor (decoded game-unit coords x F).
- ``--autoscale REF_BMA`` : factor = refHeadY / thisHeadY where headY is the
  head bone v_end world Y (same anchor as ``auto_game_scale.py``).

BSA companion judgment (user requirement)
-----------------------------------------
When a scaled BMA is used WITH a real BSA, palette = bind x world_anim and
P = I at frame 0 requires bind translation and BSA translation channels to
share the same scale (P-neq-I contract).  If the BMA is only used
in forced-T-pose / no-BSA mode, the BSA is irrelevant.  The tool auto-detects
same-stem ``*.bsa`` in the output directory; with ``--scale-bsa`` it rewrites
each paired BSA's per-frame translation channels by the same factor (quat
unchanged), preserving version and trail bytes.

Caveat (unresolved spec contradiction)
--------------------------------------
``:989-1055`` (mainscale cancels ps/mainscale ~ 1) vs
``:1491-1518`` (SHORT4 raw, dp4 includes v0.w=ps) remain
unresolved.  This tool reproduces exactly what the generator would write for a
model of that size (raw = round(coord*scale), ps = scale, mainscale = scale,
bma_writer.py:178-219,903-936), so a scaled file is byte-equivalent to a fresh
conversion at game_scale / factor.  It does NOT attempt to adjudicate the GPU
SHORT4 semantics.

Usage:
    python tools/bma_scale/bma_scale_model.py input.bma output.bma \
        --factor 2.0 [--mode full] [--rewrite-tail-bounds] \
        [--scale-bsa] [--bsa-dir DIR] [--dry-run]
    python tools/bma_scale/bma_scale_model.py input.bma output.bma \
        --autoscale ref.bma --mode vertex
"""
from __future__ import annotations

import argparse
import glob
import math
import os
import struct
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Standalone public toolset: this file ships next to bsa_io.py, so its own
# directory is the authoritative import root (development tree fallback
# `<repo>/scripts` is added only when it exists).  Public-only adjustment;
# recorded in PUBLIC_RUNTIME_MANIFEST.json.
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
_ROOT = os.path.dirname(os.path.dirname(_SCRIPT_DIR))
_SCRIPTS = os.path.join(_ROOT, "scripts")
if os.path.isdir(_SCRIPTS) and _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from bsa_io import read_bsa, write_bsa  # noqa: E402

# ── BMA section labels (bms_reader.py:35-47) ──────────────────────────────

LABEL_MESH_HEADER = 0x0000A34B
LABEL_SKELETON2 = 0x00001441
LABEL_MESH_MATERIALS = 0x0005535B
LABEL_MESH_FRAGMENTS_SKINNED = 0x02238ECB
LABEL_MESH_VERTICES_SKINNED = 0x01119C6B
LABEL_MESH_INDICES = 0x000141FB
LABEL_MESH_BONE_BOXES = 0x000564EB

VFMT_SIZE = {1: 16, 3: 24, 5: 24, 7: 32}

# Per-bone fixed block after name: parent(4) + vStart(12) + vEnd(12) +
# bsCenter(12) + bsRange(4) + bFlags(4) + matrix(64) = 112 B
BONE_FIXED_SIZE = 112
MATRIX_TRANS_OFF = 48 + 12 * 4   # matrix float[12] inside the 112B block
BS_RANGE_OFF = 4 + 12 + 12 + 12  # bsRange float offset inside the 112B block


def label_off(data: bytes, label: int, start: int = 0) -> int:
    for i in range(start, len(data) - 4):
        if struct.unpack_from("<I", data, i)[0] == label:
            return i
    return -1


def parse_bma(data: bytes) -> dict:
    """Walk the BMA layout like bms_reader.py:70-310 and return byte offsets."""
    pos = 0
    version = struct.unpack_from("<I", data, pos)[0]; pos += 4
    hdr_label = struct.unpack_from("<I", data, pos)[0]; pos += 4
    assert hdr_label == LABEL_MESH_HEADER, f"bad MeshHeader 0x{hdr_label:08X}"
    flags = struct.unpack_from("<I", data, pos)[0]; pos += 4
    adaptive = bool(flags & 0x20000000)

    mainscale_off = None
    mainscale = 512.0
    if adaptive:
        mainscale_off = pos
        mainscale = struct.unpack_from("<f", data, pos)[0]; pos += 4

    section_label = struct.unpack_from("<I", data, pos)[0]; pos += 4
    is_bma = section_label == LABEL_SKELETON2
    assert is_bma, f"not a BMA (Skeleton2 expected, got 0x{section_label:08X})"

    # Skeleton
    skel_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    bone_data_offs = []
    for _ in range(skel_count):
        name_len = struct.unpack_from("<I", data, pos)[0]; pos += 4
        pos += name_len + 1  # name + NUL
        bone_data_offs.append(pos)
        pos += BONE_FIXED_SIZE

    # Materials
    mat_label = struct.unpack_from("<I", data, pos)[0]; pos += 4
    assert mat_label == LABEL_MESH_MATERIALS, f"bad MeshMaterials 0x{mat_label:08X}"
    mat_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    mat_start = pos
    mat_buf = data[pos:pos + mat_count * 1024]
    marker_off = -1
    for i in range(len(mat_buf) - 4):
        if struct.unpack_from("<I", mat_buf, i)[0] == LABEL_MESH_FRAGMENTS_SKINNED:
            marker_off = mat_start + i
            break
    assert marker_off >= 0, "MeshFragmentsSkinned label not found after materials"

    pos = marker_off + 4
    part_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    groups = []
    for _ in range(part_count):
        g = {"vfmt": struct.unpack_from("<I", data, pos)[0]}; pos += 4
        g["mat_id"] = struct.unpack_from("<I", data, pos)[0]; pos += 4
        g["idx_off"] = struct.unpack_from("<I", data, pos)[0]; pos += 4
        g["idx_sz"] = struct.unpack_from("<I", data, pos)[0]; pos += 4
        if (version & 0xFF) >= 7:
            g["vert_off"] = struct.unpack_from("<I", data, pos)[0]; pos += 4
        g["bones_per_vert"] = struct.unpack_from("<I", data, pos)[0]; pos += 4
        g["remap"] = list(data[pos:pos + 16]); pos += 16
        groups.append(g)

    vert_label = struct.unpack_from("<I", data, pos)[0]; pos += 4
    assert vert_label == LABEL_MESH_VERTICES_SKINNED, \
        f"bad MeshVerticesSkinned 0x{vert_label:08X}"
    vert_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    vert_data_start = pos

    vfmt_primary = groups[0]["vfmt"] & 0x7 if groups else 3
    fmt_size = VFMT_SIZE[vfmt_primary]
    vert_data_end = vert_data_start + vert_count * fmt_size
    pos = vert_data_end

    idx_label = struct.unpack_from("<I", data, pos)[0]; pos += 4
    assert idx_label == LABEL_MESH_INDICES, f"bad MeshIndices 0x{idx_label:08X}"
    idx_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    idx_data_start = pos
    trailing_start = idx_data_start + idx_count * 2

    return {
        "version": version, "flags": flags, "adaptive": adaptive,
        "mainscale": mainscale, "mainscale_off": mainscale_off,
        "bone_data_offs": bone_data_offs,
        "vert_count": vert_count, "vert_data_start": vert_data_start,
        "fmt_size": fmt_size, "vfmt_primary": vfmt_primary,
        "trailing_start": trailing_start,
    }


def scale_vertices(data: bytearray, info: dict, factor: float,
                   keep_ps: bool = False) -> None:
    """Repack vertex positions (decoded x factor) with the writer's packing."""
    vfmt = info["vfmt_primary"]
    fmt = info["fmt_size"]
    start = info["vert_data_start"]
    adaptive = info["adaptive"]
    base_ps = info["mainscale"]

    decoded = []
    for i in range(info["vert_count"]):
        off = start + i * fmt
        px, py, pz, ps = struct.unpack_from("<HHHH", data, off)
        sx, sy, sz = (v - 0x10000 if v >= 0x8000 else v for v in (px, py, pz))
        scale = ps if ps else base_ps
        decoded.append((sx / scale, sy / scale, sz / scale))

    max_abs = max((abs(v) for p in decoded for v in p), default=0.0)
    scaled_max = max_abs * factor
    if adaptive:
        safe_scale = 32000.0 / scaled_max if scaled_max > 0 else 15000.0
        if safe_scale > 15000.0:
            safe_scale = 15000.0
    else:
        safe_scale = 512.0
        if scaled_max > 127.0:
            print(f"[warn] Non-adaptive vertex coord {scaled_max:.2f} exceeds "
                  f"±127 unit range — packed s16 will overflow.")

    new_scale = int(safe_scale) & 0xFFFF
    ps_val = new_scale if adaptive else 0x0200

    for i, (dx, dy, dz) in enumerate(decoded):
        off = start + i * fmt
        x = max(-32768, min(32767, int(round(dx * factor * safe_scale)))) & 0xFFFF
        y = max(-32768, min(32767, int(round(dy * factor * safe_scale)))) & 0xFFFF
        z = max(-32768, min(32767, int(round(dz * factor * safe_scale)))) & 0xFFFF
        struct.pack_into("<HHHH", data, off, x, y, z, ps_val)

    if adaptive and info["mainscale_off"] is not None:
        struct.pack_into("<f", data, info["mainscale_off"], safe_scale)
        info["mainscale"] = safe_scale
    print(f"[info] Vertex repack: scale={safe_scale:.2f} (max_coord*F={scaled_max:.3f})")


def scale_skeleton(data: bytearray, info: dict, factor: float) -> None:
    for bdo in info["bone_data_offs"]:
        for field_off in (4, 16, 28):  # v_start, v_end, bs_center
            for k in range(3):
                v = struct.unpack_from("<f", data, bdo + field_off + k * 4)[0]
                struct.pack_into("<f", data, bdo + field_off + k * 4, v * factor)
        vs = [struct.unpack_from("<f", data, bdo + 4 + k * 4)[0] for k in range(3)]
        ve = [struct.unpack_from("<f", data, bdo + 16 + k * 4)[0] for k in range(3)]
        axis = math.sqrt(sum((a - b) ** 2 for a, b in zip(vs, ve)))
        struct.pack_into("<f", data, bdo + BS_RANGE_OFF, axis * 0.5 + 2.0)
        for k in range(3):
            v = struct.unpack_from("<f", data, bdo + MATRIX_TRANS_OFF + k * 4)[0]
            struct.pack_into("<f", data, bdo + MATRIX_TRANS_OFF + k * 4, v * factor)


def scale_tail_boxes(data: bytearray, info: dict, factor: float) -> bool:
    """Rewrite MeshBoneBoxes min/max/center/radius (first 10 floats/box)."""
    t = info["trailing_start"]
    if struct.unpack_from("<I", data, t)[0] != LABEL_MESH_BONE_BOXES:
        print("[warn] trailing data does not start with MeshBoneBoxes — "
              "refusing to rewrite unknown layout")
        return False
    count = struct.unpack_from("<I", data, t + 4)[0]
    need = 8 + count * 80
    if len(data) < t + need:
        print(f"[warn] trailing data too short for {count} boxes "
              f"({len(data) - t} < {need}) — refusing")
        return False
    for i in range(count):
        b = t + 8 + i * 80
        box = struct.unpack_from("<20f", data, b)
        box = [v * factor for v in box]
        struct.pack_into("<20f", data, b, *box)
    print(f"[info] Rewrote {count} MeshBoneBoxes (min/max/center/radius x{factor})")
    return True


def source_head_y(bma_path: str) -> float:
    from auto_game_scale import source_head_y_from_bma
    return source_head_y_from_bma(bma_path)


def scale_bsa_manual(path: str, factor: float, out_path: str) -> None:
    """Scale BSA per-frame translation channels xF, quats unchanged."""
    with open(path, "rb") as f:
        raw = f.read()
    hdr, frames = read_bsa(path)
    vp = hdr["version_packed"]
    sentry_data = None
    if vp >= 0x00020002:
        stride = hdr["stride"]
        fc = hdr["frame_count"]
        off = 20 + fc * stride
        sentry_data = raw[off + 4:off + 4 + 72]

    scaled = []
    for fr in frames:
        nf = []
        for pos, quat in fr:
            nf.append((tuple(p * factor for p in pos), quat))
        scaled.append(nf)
    write_bsa(out_path, hdr, scaled, sentry_data=sentry_data)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Scale an existing BMA by a uniform factor (byte-level, "
                    "in-place, same output length) and optionally rescale the "
                    "paired BSA translation channels.")
    ap.add_argument("input", help="Source .bma")
    ap.add_argument("output", help="Output .bma (new file; input unchanged)")
    ap.add_argument("--factor", type=float, default=None,
                    help="Uniform scale factor for decoded game-unit coords.")
    ap.add_argument("--autoscale", default=None, metavar="REF_BMA",
                    help="Compute factor = refHeadY / thisHeadY "
                         "(auto_game_scale semantics, head bone v_end Y).")
    ap.add_argument("--mode", choices=("bounds", "vertex", "full"),
                    default="full",
                    help="bounds: skeleton only; vertex: + repack vertices; "
                         "full: + optional MeshBoneBoxes rewrite (default full)")
    ap.add_argument("--rewrite-tail-bounds", action="store_true",
                    help="In full mode, also rewrite MeshBoneBoxes first-10 "
                         "floats (min/max/center/radius).")
    ap.add_argument("--scale-bsa", action="store_true",
                    help="Also rescale same-stem BSA translation channels in "
                         "--bsa-dir by the same factor.")
    ap.add_argument("--bsa-dir", default=None,
                    help="Directory to scan for same-stem *.bsa (default: "
                         "dirname of output).")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print the plan and BSA judgment without writing.")
    args = ap.parse_args()

    if (args.factor is None) == (args.autoscale is None):
        ap.error("exactly one of --factor or --autoscale is required")

    if not os.path.isfile(args.input):
        ap.error(f"input not found: {args.input}")

    if args.autoscale is not None:
        factor = source_head_y(args.autoscale) / source_head_y(args.input)
        print(f"[info] --autoscale {args.autoscale}: factor = "
              f"{source_head_y(args.autoscale):.4f} / "
              f"{source_head_y(args.input):.4f} = {factor:.4f}")
    else:
        factor = args.factor
    print(f"[info] Scale factor: {factor:.6f}")

    with open(args.input, "rb") as f:
        data = bytearray(f.read())
    info = parse_bma(bytes(data))
    print(f"[info] {os.path.basename(args.input)}: "
          f"{len(info['bone_data_offs'])} bones, {info['vert_count']} verts, "
          f"flags=0x{info['flags']:08X} {'adaptive' if info['adaptive'] else 'non-adaptive'}")

    if args.mode in ("bounds", "full"):
        print("[info] Scaling skeleton geometric domain + bind translation")
        if not args.dry_run:
            scale_skeleton(data, info, factor)
    if args.mode in ("vertex", "full"):
        print("[info] Repacking vertex positions")
        if not args.dry_run:
            scale_vertices(data, info, factor)
    if args.mode == "full" and args.rewrite_tail_bounds:
        print("[info] Rewriting MeshBoneBoxes")
        if not args.dry_run:
            scale_tail_boxes(data, info, factor)

    # ── BSA companion judgment ─────────────────────────────────────
    out_stem = os.path.splitext(os.path.basename(args.output))[0]
    bsa_dir = args.bsa_dir or os.path.dirname(args.output) or "."
    bsa_candidates = sorted(glob.glob(os.path.join(bsa_dir, out_stem) + "*.bsa")) \
        + sorted(glob.glob(os.path.join(bsa_dir, "*_" + out_stem) + "*.bsa"))
    if bsa_candidates:
        print(f"[bsa] Found {len(bsa_candidates)} same-stem BSA candidate(s) "
              f"in {bsa_dir}")
        for b in bsa_candidates[:12]:
            print(f"        {os.path.basename(b)}")
        if len(bsa_candidates) > 12:
            print(f"        ... and {len(bsa_candidates) - 12} more")
        if args.mode in ("vertex", "full") and factor != 1.0:
            print("[bsa] JUDGMENT: with a real BSA, bind × world_anim = I at "
                  "frame 0 requires BSA translation channels to be scaled by "
                  f"the same factor {factor:.6f} (quat unchanged).")
            if not args.scale_bsa:
                print("[bsa] --scale-bsa not given; BSA left untouched. "
                      "Safe only for forced-T-pose / no-BSA static tests.")
            elif args.dry_run:
                print(f"[bsa] --scale-bsa given: would rewrite "
                      f"{len(bsa_candidates)} BSA translation channels xF")
            else:
                written = 0
                for b in bsa_candidates:
                    hdr, _ = read_bsa(b)
                    if hdr["bone_count"] != len(info["bone_data_offs"]):
                        print(f"[warn] skip {os.path.basename(b)}: bone_count "
                              f"{hdr['bone_count']} != BMA "
                              f"{len(info['bone_data_offs'])}")
                        continue
                    out_b = os.path.join(bsa_dir,
                                         os.path.basename(b).replace(
                                             out_stem, out_stem + "_scaled"))
                    scale_bsa_manual(b, factor, out_b)
                    written += 1
                print(f"[bsa] Rewrote {written} BSA translation channels into "
                      f"{bsa_dir} (suffix _scaled)")
        else:
            print("[bsa] Mode=bounds or factor==1: BSA companion unchanged "
                  "(skeleton-only scale does not affect palette binding).")
    else:
        print("[bsa] No same-stem BSA found; nothing to judge.")

    if args.dry_run:
        print("[dry-run] no files written")
        return

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"[ok] Wrote {args.output}  ({len(data)} bytes, "
          f"input length preserved)")


if __name__ == "__main__":
    main()
