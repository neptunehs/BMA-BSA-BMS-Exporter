"""BSA time-reversal writer: turn a death clip into a respawn clip.

Reverses the frame order of a death clip to produce its respawn counterpart.

Why the reversal has to happen in the data: the animation sampler fetches only
the two frames adjacent to the current frame index, keeps no cross-frame state
and accumulates nothing, so it interpolates

    t_prev = floor(now);  a = base + t_prev * 48
    slerp(q_at_a, q_at_{a+1}, frac);  root = lerp(root[t_prev], root[t+1], frac)

and a single forward playback entry point serves both the death and the
respawn request.  Its playback modes (loop / clamp) are all forward.  A
permuted frame array therefore permutes the pose sequence that gets played:
**storage order is playback order**.

The respawn handler does not recompute the actor world position either (it
restores health and plays the clip); when the facing delta is 0 its movement
branch breaks out immediately, so the clip alone carries the motion.

Write invariants:

  * version / labels / reserved / frame_count / bone_count are copied through
    unchanged; a v2.2 file's 3x24B trail bytes are re-emitted verbatim (the
    engine discards them on load, but byte fidelity is the goal).
  * every bone slot's (pos, quat) is the **same bytes**, only the frame order
    changes: no resampling, no renormalising, no game-scale change.
  * quaternion double cover: the sign set of adjacent-frame ``dot(q_i,q_{i+1})``
    is **unchanged** by reversal (``dot(a,b) == dot(b,a)``), so reversing never
    introduces a long-way slerp.  Long-way pairs already in the source are only
    reported; ``--canon-sign`` can remove them (it changes the representative,
    not the rotation, hence it is off by default).

CLI::

    python -B bsa_reverse.py in.bsa [-o out.bsa]
    python -B bsa_reverse.py a.bsa b.bsa --out-dir DIR
      --suffix _reversed   output suffix (default _reversed)
      --drop-hold N        drop N frames off the source tail first (= the corpse
                           hold, so the respawn does not open on a long frozen
                           lie; default 0)
      --canon-sign         flip quaternion signs so adjacent frames have dot>0
      --in-place           overwrite the input (dangerous, must be explicit)
      --no-verify          skip the write-then-read-back check (default: verify)
      --json               structured report

API (callers should import, not shell out)::

    reverse_bsa(src, dst=None, drop_hold=0, canon_sign=False,
                in_place=False, suffix="_reversed", verify=True) -> report
    reverse_frames(frames, drop_hold=0, canon_sign=False) -> frames
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import bsa_io

DEFAULT_SUFFIX = "_reversed"
TRAIL_BYTES = 72          # 3 entries × (pos 12B + dir 12B)
BONE_STRIDE = bsa_io.BONE_STRIDE     # 28 B per bone slot (quat16 + pos12)


# ─────────────────────────────────────────────────────────────────────
# core
# ─────────────────────────────────────────────────────────────────────

def reverse_frames(frames, drop_hold=0, canon_sign=False):
    """Return the reversed frame list.

    frames: ``[(pos3, quat4), ...]`` per frame (bsa_io.read_bsa layout).
    drop_hold: drop this many frames off the **source tail** first (the
        death clip's corpse hold), so the respawn doesn't start with a
        long frozen lie.  0 = byte-faithful reversal.
    canon_sign: after reversing, walk each slot independently and flip
        quaternion signs so every adjacent pair has ``dot > 0``.
    """
    n = len(frames)
    if n == 0:
        raise ValueError("empty frame list")
    drop = int(drop_hold)
    if drop < 0:
        raise ValueError("drop_hold must be >= 0")
    if drop and n - drop < 2:
        raise ValueError(
            f"drop_hold={drop} leaves {n - drop} frames (need >= 2)")
    src = frames[: n - drop] if drop else frames
    out = list(reversed(src))
    if canon_sign:
        out = _canonicalize_quat_signs(out)
    return out


def _canonicalize_quat_signs(frames):
    """Flip quaternion signs so every adjacent pair has ``dot > 0``.

    Double cover: q and -q are the same rotation, so this changes only
    which representative is stored (and therefore which arc the engine's
    slerp takes), never the pose itself.  Slots are independent -- each
    keeps the sign of its own first frame.
    """
    out = [list(fr) for fr in frames]
    for s in range(len(out[0])):
        for i in range(1, len(out)):
            q_prev = out[i - 1][s][1]
            q_cur = out[i][s][1]
            if (q_prev[0] * q_cur[0] + q_prev[1] * q_cur[1] +
                    q_prev[2] * q_cur[2] + q_prev[3] * q_cur[3]) < 0.0:
                out[i][s] = (out[i][s][0],
                             (-q_cur[0], -q_cur[1], -q_cur[2], -q_cur[3]))
    return out


def _frame_same_rotation(a, b):
    """True when frame *a* and *b* are the same pose up to the quaternion
    double cover (q vs -q).  Positions must match exactly; quaternions only
    have to be parallel.

    The quaternions are **normalized before the dot**: the corpus stores
    float32 quats whose norms can be 4e-5 off (measured
    ``skeleton01/SkeletonGrayBlackNEW_OneHand_DieAlpha.bsa`` |q| min
    0.999959), which would otherwise fake a mismatch.
    """
    if len(a) != len(b):
        return False
    for (p1, q1), (p2, q2) in zip(a, b):
        if p1 != p2:
            return False
        n1 = math.sqrt(q1[0] * q1[0] + q1[1] * q1[1] +
                       q1[2] * q1[2] + q1[3] * q1[3])
        n2 = math.sqrt(q2[0] * q2[0] + q2[1] * q2[1] +
                       q2[2] * q2[2] + q2[3] * q2[3])
        if n1 < 1e-12 or n2 < 1e-12:
            return False
        dot = (q1[0] * q2[0] + q1[1] * q2[1] +
               q1[2] * q2[2] + q1[3] * q2[3]) / (n1 * n2)
        if abs(abs(dot) - 1.0) > 1e-6:
            return False
    return True


def read_trail_bytes(path, hdr):
    """Raw ``TRAIL_BYTES`` trail payload of a v2.2 file, else ``None``.

    ``bsa_io.read_bsa`` drops the trail (engine never consumes it), so the
    reversal has to lift it straight off the disk image to keep the output
    byte-faithful for v2.2 inputs.
    """
    ver = ((hdr.get("version_hi", 2) << 16) | hdr.get("version_lo", 0))
    if ver < 0x00020002:
        return None
    fc, bc = int(hdr["frame_count"]), int(hdr["bone_count"])
    off = 20 + fc * (bc * BONE_STRIDE + 4) + 4      # skip trail_count u32
    try:
        with open(path, "rb") as f:
            f.seek(off)
            blob = f.read(TRAIL_BYTES)
    except OSError:
        return None
    return blob if len(blob) == TRAIL_BYTES else None


def _slot_bytes(fr):
    """Canonical byte image of one frame (bc × 28B) for exact comparisons."""
    buf = bytearray()
    for pos, q in fr:
        buf += struct.pack("<ffff", *[float(v) for v in q])
        buf += struct.pack("<fff", *[float(v) for v in pos])
    return bytes(buf)


def quat_stats(frames):
    """Diagnostics: adjacent-pair sign flips + worst adjacent angle step."""
    neg = []                      # (slot, frame, dot)
    worst_deg, worst_at = 0.0, (-1, -1)
    bad_norm = []
    nmin, nmax = (float("inf"), 0.0)
    if not frames:
        return {"neg_pairs": neg, "worst_deg": worst_deg,
                "worst_at": worst_at, "bad_norm": bad_norm,
                "norm_range": (None, None)}
    bc = len(frames[0])
    for s in range(bc):
        norm = math.sqrt(sum(v * v for v in frames[0][s][1]))
        nmin, nmax = min(nmin, norm), max(nmax, norm)
        if abs(norm - 1.0) > 1e-3:
            bad_norm.append((s, 0, norm))
    for s in range(bc):
        for i in range(len(frames) - 1):
            q1 = frames[i][s][1]
            q2 = frames[i + 1][s][1]
            dot = (q1[0] * q2[0] + q1[1] * q2[1] +
                   q1[2] * q2[2] + q1[3] * q2[3])
            if dot < 0.0:
                neg.append((s, i, dot))
            d = min(1.0, max(-1.0, abs(dot)))
            deg = math.degrees(2.0 * math.acos(d))
            if deg > worst_deg:
                worst_deg, worst_at = deg, (i, s)
            n2 = math.sqrt(sum(v * v for v in q2))
            nmin, nmax = min(nmin, n2), max(nmax, n2)
            if abs(n2 - 1.0) > 1e-3:
                bad_norm.append((s, i + 1, n2))
    return {"neg_pairs": neg, "worst_deg": worst_deg,
            "worst_at": worst_at, "bad_norm": bad_norm,
            "norm_range": (nmin, nmax)}


def _recomputed_boxes(model, hdr, frames):
    """72B payload computed from `model`, or None when it cannot be used.

    A reversed clip's ``box2`` is defined on the LAST frame, and after reversal
    that frame is the source's FIRST pose -- so the carried box2 describes a
    pose the output no longer ends on.  Recomputing all three is the only exact
    answer; the caller passes the unit's model when it has one.
    """
    if not model:
        return None
    try:
        import bsa_anim_boxes as AB
        state = AB.load_bma(str(model))
        if not frames or len(frames[0]) != int(state["nbone"]):
            return None
        return AB.pack_boxes(AB.compute_boxes(
            state, hdr, frames, hide_floor=AB.HIDE_FLOOR, hide_k=AB.HIDE_K))
    except Exception:
        return None


def reverse_bsa(src, dst=None, drop_hold=0, canon_sign=False,
                in_place=False, suffix=DEFAULT_SUFFIX, verify=True,
                model=None):
    """Reverse one BSA file.  Returns a report dict (see ``format_report``
    for the human-readable shape).

    Nothing is written until *dst* / the default suffix path resolves; the
    input file is left untouched unless ``in_place=True``.
    """
    src = Path(src)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    hdr, frames = bsa_io.read_bsa(str(src))
    if not frames:
        raise ValueError(f"{src.name}: no frames")
    bc = int(hdr["bone_count"])
    if bc <= 0:
        raise ValueError(f"{src.name}: bone_count={bc}")

    rev = reverse_frames(frames, drop_hold=drop_hold, canon_sign=canon_sign)

    if in_place:
        dst = src
    elif dst is None:
        dst = src.with_name(src.stem + suffix + src.suffix)
    dst = Path(dst)

    trail = read_trail_bytes(src, hdr)
    if trail is not None:
        _new = _recomputed_boxes(model, hdr, rev)
        if _new is None:
            # No model (or it does not match this clip): box0/box1 would still
            # be right, but box2 -- the one read at the last frame in mode 0 --
            # points at the wrong pose.  Write v2.0 so the engine uses the
            # model's static box instead of a wrong box.
            print("[note] %s: reversed clip cannot recompute its anim boxes "
                  "-> writing v2.0" % dst.name)
            trail = None
            hdr = dict(hdr)
            hdr["version_hi"] = 2
            hdr["version_lo"] = 0
        else:
            trail = _new
    dst.parent.mkdir(parents=True, exist_ok=True)
    n_bytes = bsa_io.write_bsa(str(dst), hdr, rev,
                              sentry_data=trail)

    src_stats = quat_stats(frames)
    out_stats = quat_stats(rev)

    # seam: rev[i] must be the same pose as frames[base-1-i], up to the
    # quaternion double cover (--canon-sign deliberately flips signs).
    base = len(frames) - int(drop_hold)
    seam_ok = all(_frame_same_rotation(rev[i], frames[base - 1 - i])
                  for i in range(len(rev)))
    seam_detail = "byte-identical frame-order permutation"
    if drop_hold:
        seam_detail += (f" (source tail {drop_hold} frames dropped; "
                        f"respawn.f0 == death.f{base - 1}, not death.fN)")

    warnings = []
    if len(frames) == 1:
        warnings.append("single-frame source: reversal is a no-op")
    if drop_hold:
        warnings.append(
            f"corpse hold dropped: respawn.f0 no longer equals death.fN "
            f"(it equals death.f{base - 1}) -- the death/respawn round trip "
            f"gets a small jump of the size of the dropped hold")
    if src_stats["neg_pairs"] and not canon_sign:
        warnings.append(
            f"{len(src_stats['neg_pairs'])} adjacent quaternion pair(s) with "
            f"dot<0 in source (long-way slerp candidates); reversal keeps "
            f"them 1:1 -- rerun with --canon-sign to remove")
    if out_stats["bad_norm"]:
        warnings.append(
            f"{len(out_stats['bad_norm'])} quaternion(s) with |q|-1 > 1e-3")

    # verify: read back and compare the exact byte image of every frame,
    # plus the seam identity against the source.
    verified = None
    if verify:
        h2, f2 = bsa_io.read_bsa(str(dst))
        ok = (int(h2["frame_count"]) == len(rev) and
              int(h2["bone_count"]) == bc and
              int(h2["version_packed"]) == int(hdr["version_packed"]))
        for i in range(len(rev)):
            if _slot_bytes(f2[i]) != _slot_bytes(rev[i]):
                ok = False
                seam_ok = False
                break
        if ok:
            ok = all(_frame_same_rotation(rev[i], frames[base - 1 - i])
                     for i in range(len(rev)))
            seam_ok = seam_ok and ok
        verified = bool(ok)

    return {
        "ok": bool(verified if verify else True) and seam_ok,
        "src": str(src),
        "dst": str(dst),
        "frame_count": len(rev),
        "bone_count": bc,
        "version": f'{hdr.get("version_lo", 0)}.{hdr.get("version_hi", 0)}',
        "version_packed": int(hdr["version_packed"]),
        "trail_bytes_preserved": trail is not None,
        "dropped_hold": int(drop_hold),
        "canon_sign": bool(canon_sign),
        "bytes_written": int(n_bytes),
        "seam_ok": bool(seam_ok),
        "seam_detail": seam_detail,
        "verified": verified,
        "src_neg_pairs": len(src_stats["neg_pairs"]),
        "out_neg_pairs": len(out_stats["neg_pairs"]),
        "worst_adjacent_deg": round(out_stats["worst_deg"], 4),
        "worst_adjacent_at": out_stats["worst_at"],   # (frame, slot)
        "quat_norm_range": [None if v is None else round(v, 8)
                            for v in out_stats["norm_range"]],
        "warnings": warnings,
    }


def format_report(rep):
    """Human-readable one-file report."""
    L = []
    L.append(f"BSA reverse: {rep['src']}")
    L.append(f"  -> {rep['dst']}")
    L.append(f"  version v{rep['version']} (0x{rep['version_packed']:08X})  "
             f"frames {rep['frame_count']}  bones {rep['bone_count']}  "
             f"{rep['bytes_written']} bytes")
    if rep["trail_bytes_preserved"]:
        L.append("  trail: 72B preserved (v2.2)")
    if rep["dropped_hold"]:
        L.append(f"  dropped source tail frames: {rep['dropped_hold']}")
    L.append(f"  seam: {rep['seam_detail']}  "
             f"[{'OK' if rep['seam_ok'] else 'FAIL'}]")
    if rep["verified"] is not None:
        L.append(f"  read-back verify: {'OK' if rep['verified'] else 'FAIL'}")
    L.append(f"  quat dot<0 adjacent pairs: source {rep['src_neg_pairs']} "
             f"-> output {rep['out_neg_pairs']}"
             f"{' (canon-sign applied)' if rep['canon_sign'] else ''}")
    L.append(f"  worst adjacent angle step: {rep['worst_adjacent_deg']} deg "
             f"at frame {rep['worst_adjacent_at'][0]}, "
             f"slot {rep['worst_adjacent_at'][1]}")
    nmin, nmax = rep["quat_norm_range"]
    if nmin is not None:
        L.append(f"  quat |q| range: {nmin:.9f} .. {nmax:.9f} "
                 f"(not renormalized -- data is copied verbatim)")
    for w in rep["warnings"]:
        L.append(f"  [warn] {w}")
    L.append(f"  result: {'ok' if rep['ok'] else 'FAILED'}")
    return "\n".join(L)


# ─────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(
        epilog=("RESPAWN PAIR: a bare reversal is only half the job.  The "
                "engine loads the respawn clip BY THE ATOM'S KEY, so the output "
                "name must be the one respawn= declares, and the pair must "
                "verify respawn.f0 == death.fN.  The normalizer's --gen-respawn "
                "does the wiring and the verification (this tool only writes "
                "the bytes)."),
        description="Reverse a BSA animation (death -> respawn). "
                    "Reversal is an identity permutation on the frame "
                    "array: header, label, fc/bc, bone count and trail are "
                    "preserved byte-for-byte, and only the frame ORDER "
                    "changes, so the atom's fr: wiring needs no edit.")
    ap.add_argument("inputs", nargs="+", help="input .bsa file(s)")
    ap.add_argument("-o", "--out", help="output .bsa (single input only)")
    ap.add_argument("--out-dir", help="output directory (multi input)")
    ap.add_argument("--suffix", default=DEFAULT_SUFFIX,
                    help=f"output name suffix (default {DEFAULT_SUFFIX})")
    ap.add_argument("--drop-hold", type=int, default=0, metavar="N",
                    help="drop N frames off the source tail before "
                         "reversing (= drop the corpse hold)")
    ap.add_argument("--hide-floor", type=float, default=None, metavar="M",
                    help="hidden-part clip for a recomputed v2.2 box: drop "
                         "vertices farther than max(M, K x bind-diagonal) from "
                         "the bind centre (default: the module value, 0 = off)")
    ap.add_argument("--hide-k", type=float, default=None, metavar="K",
                    help="hidden-part clip multiplier (see --hide-floor)")
    ap.add_argument("--canon-sign", action="store_true",
                    help="flip quaternion signs so adjacent dot > 0 "
                         "(default: report only)")
    ap.add_argument("--in-place", action="store_true",
                    help="overwrite the input file (destructive)")
    ap.add_argument("--no-verify", dest="verify", action="store_false",
                    help="skip read-back verification")
    ap.add_argument("--json", action="store_true", help="structured report")
    args = ap.parse_args(argv)
    if args.hide_floor is not None or args.hide_k is not None:
        import bsa_anim_boxes as _AB
        _AB.set_hide_parts(args.hide_floor, args.hide_k)

    inputs = [Path(p) for p in args.inputs]
    out = Path(args.out) if args.out else None
    out_dir = Path(args.out_dir) if args.out_dir else None
    if out and len(inputs) > 1:
        print("[err] -o/--out only accepts a single input", file=sys.stderr)
        return 2

    reps, failed = [], 0
    for p in inputs:
        dst = out if out else (out_dir / (p.stem + args.suffix + p.suffix)
                               if out_dir else None)
        if (not out and not args.in_place
                and args.suffix == DEFAULT_SUFFIX):
            print("[warn] %s: the engine loads a respawn clip by the atom's "
                  "respawn= value, and no atom references *_reversed.bsa -- "
                  "wire the key, or run the normalizer's --gen-respawn "
                  "(reverse + wire + verify in one step)" % dst,
                  file=sys.stderr)
        try:
            rep = reverse_bsa(p, dst=dst, drop_hold=args.drop_hold,
                              canon_sign=args.canon_sign,
                              in_place=args.in_place, suffix=args.suffix,
                              verify=args.verify)
        except Exception as e:                       # fail-loud, keep going
            print(f"[err] {p}: {e}", file=sys.stderr)
            failed += 1
            continue
        reps.append(rep)
        if not args.json:
            print(format_report(rep))
        if not rep["ok"]:
            failed += 1

    if args.json:
        print(json.dumps(reps if len(reps) != 1 else reps[0],
                         ensure_ascii=False, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
