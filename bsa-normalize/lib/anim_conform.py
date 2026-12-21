"""Conform (anchor-aligned) animation clips so their entry & exit poses match the
unit's base pose (= idle clip frame 0, or `idlemain` when `idle` is a `/t:` chain).

Role classification:
  - idle-anchored  -> conformed here: rare / attack / cast / damage / spare /
    special / happy / rancor / power / victory / cursor / telein / teleout.
  - walk-anchored  -> NOT conformed (owned by locomotion_normalize): move / lturn /
    rturn / stop / rush / appear, plus the turn/transition clips clock / contra /
    clock2 / contra2 / slew / start.
  - fallen-anchored-> respawn.
  - transition clip -> anything whose entry != exit (self_dev > threshold); left
    alone on purpose, conforming it would destroy the transition.
  - unknown keys   -> skipped (their natural anchor is unknown).

Anything not classified as idle-anchored is *not* touched.

Fixes applied 2026-10-18 (audit;):
N is searched against the real ramp, using the easing peak factor, with a
        budget of max(base clip swing, target clip swing); the cap reports itself.
every produced clip is self-verified (seam + peak step) and reported.
seam detection & reporting include per-bone POSITION, not only rotation.
v2.2 trail bytes are copied verbatim instead of being zeroed by write_bsa.
roles whose value carries `/r:START>0` are refused (the head ramp would be
        skipped); the +n_head re-fit contract is stated in the report.
the head no longer duplicates frames[0] (no 1-frame hold at the junction).
the residual junction quaternion sign flip is inherited from the source
        representatives and is reported, not "fixed" (the shipped corpus has the
        same property).

Reuses locomotion_normalize._lerp_frame / read_bsa / write_bsa.

Usage (standalone):
  python -B anim_conform.py --atom <atom> --bsa-root <dir> [--report]
        [--frames N] [--easing smooth|linear] [--threshold DEG]
        [--pos-threshold KB] [--dry-run] [--base-role idle|idlemain]
"""
import os, re, sys, math, shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import locomotion_normalize as ln
from bsa_io import read_bsa, write_bsa

IDLE_ANCHORED = {"rare", "attack", "cast", "damage", "spare", "special", "happy",
                 "rancor", "power", "victory", "cursor", "telein", "teleout"}
WALK_ANCHORED = {"move", "lturn", "rturn", "stop", "rush", "appear",
                 "clock", "contra", "clock2", "contra2", "slew", "start"}
FALLEN_ANCHORED = {"respawn"}
SKIP = {"idle", "idlemain", "rarelist", "lost", "idle2", "death", "empty"}

ANGLE_THRESHOLD = 0.5   # deg  (rotation seam tolerance -- REPORT gate)
WRITE_THRESHOLD = 2.0   # deg  (rotation write gate,!= report gate)
POS_THRESHOLD = 0.02    # KB   (position seam tolerance)
N_FLOOR = 2
N_CAP = 24


def classify_role(role):
    r = role.lower()
    if r in IDLE_ANCHORED:
        return "idle"
    if r in WALK_ANCHORED:
        return "walk"
    if r in FALLEN_ANCHORED:
        return "fallen"
    if r in SKIP:
        return "skip"
    # Unknown roles are NOT conformed by default: their natural anchor is
    # unknown (could be walk/fallen/other), and re-anchoring them to the
    # idle base would corrupt locomotion/action clips.
    return "skip"


def quat_angle(qa, qb):
    na = math.sqrt(sum(x * x for x in qa))
    nb = math.sqrt(sum(x * x for x in qb))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    d = abs(sum(a * b for a, b in zip(qa, qb))) / (na * nb)
    return math.degrees(2.0 * math.acos(max(-1.0, min(1.0, d))))


def max_bone_angle(fa, fb):
    """Max per-bone ROTATION difference, degrees (calls for both)."""
    bc = min(len(fa), len(fb))
    return max((quat_angle(fa[i][1], fb[i][1]) for i in range(bc)), default=0.0)


def max_bone_offset(fa, fb):
    """Max per-bone TANSLATION difference, KB units."""
    bc = min(len(fa), len(fb))
    return max((math.dist(fa[i][0], fb[i][0]) for i in range(bc)), default=0.0)


def bone_angle_rms(fa, fb):
    """RMS per-bone rotation difference, degrees -- the BREADTH of a seam.

    ``max_bone_angle`` cannot tell "one knuckle off by 3 deg" from "the whole
    pose off by 3 deg"; the RMS can (slinger damage 16
    bones >= 1 deg -> rms 1.13, Centaur attack 5 bones -> rms 0.33).  Reported
    next to the max so a below-write-gate skip is auditable.
    """
    bc = min(len(fa), len(fb))
    if not bc:
        return 0.0
    s = sum(quat_angle(fa[i][1], fb[i][1]) ** 2 for i in range(bc))
    return math.sqrt(s / bc)


def frame_swing(frames):
    """Max per-frame bone rotation step inside a clip: its own velocity budget."""
    mx = 0.0
    for i in range(1, len(frames)):
        for b in range(len(frames[0])):
            a = quat_angle(frames[i - 1][b][1], frames[i][b][1])
            if a > mx:
                mx = a
    return mx


def count_sign_flips(frames):
    """(pairs with normalized dot < 0, worst dot) over consecutive frames.

    A flip is a quaternion represented by the opposite sign in one frame; the
    shipped corpus is full of them, so this is report-only, never an error.
    """
    n, worst = 0, 1.0
    for i in range(1, len(frames)):
        for b in range(len(frames[0])):
            q1, q2 = frames[i - 1][b][1], frames[i][b][1]
            n1 = math.sqrt(sum(x * x for x in q1))
            n2 = math.sqrt(sum(x * x for x in q2))
            if n1 < 1e-12 or n2 < 1e-12:
                continue
            d = sum(a * b for a, b in zip(q1, q2)) / (n1 * n2)
            if d < worst:
                worst = d
            if d < -1e-6:
                n += 1
    return n, worst


def smoothstep(t):
    return t * t * (3.0 - 2.0 * t)


def _ease(t, easing):
    return smoothstep(t) if easing == "smooth" else t


def _blend_ramp(dst, src, n, easing, head_side):
    """n frames between dst and src, both endpoints exact, no duplicate frame.

    head_side=True : t = ease(i/n), i = 0..n-1  -> frame 0 IS dst, the last frame
                     sits one eased step short of src.
    head_side=False: t = ease(i/n), i = 1..n    -> the last frame IS src.
    """
    out = []
    idxs = range(0, n) if head_side else range(1, n + 1)
    for i in idxs:
        if i == 0:
            out.append(dst)
        elif i == n:
            out.append(src)
        else:
            out.append(ln._lerp_frame(dst, src, _ease(i / float(n), easing)))
    return out


def conform_clip(frames, base, n, easing="smooth"):
    """Return (new_frames, n_head): head + frames + tail.

    head = n frames base -> frames[0] (frame 0 == base exactly)
    tail = n frames frames[-1] -> base (last frame == base exactly)
    Total length = len(frames) + 2*n.  Callers re-fit, by +n_head, the three
    absolute-frame sites: `@`-event frames, `attachments`
    `frame=A/B`, and the role's `/r:START:END`.
    """
    if not frames or n <= 0:
        return list(frames), 0
    if n == 1:
        return [base] + list(frames) + [base], 1
    head = _blend_ramp(base, frames[0], n, easing, head_side=True)
    tail = _blend_ramp(frames[-1], base, n, easing, head_side=False)
    return head + list(frames) + tail, len(head)


def choose_n(seam, budget, base, frame0, easing,
             floor_n=N_FLOOR, cap_n=N_CAP):
    """Smallest n whose ramp keeps every per-frame step <= budget.

    The old `ceil(seam/swing)` ignored the easing peak factor (~1.5/n, not 1/n)
    and overshot the budget by up to 1.9x.  Returns (n, ok); ok=False means the
    cap was hit and the budget is still exceeded (the caller must report it).
    """
    if budget <= 0 or seam <= 0:
        return max(floor_n, 1), True
    for n in range(max(floor_n, 2), cap_n + 1):
        head = _blend_ramp(base, frame0, n, easing, head_side=True)
        if frame_swing(head) <= budget + 1e-9:
            return n, True
    return cap_n, False


def _resolve(bsa_path, bsa_root):
    if not bsa_path:
        return None
    if os.path.exists(bsa_path):
        return bsa_path
    cand = os.path.join(bsa_root, os.path.basename(str(bsa_path)))
    if os.path.exists(cand):
        return cand
    return bsa_path


def _role_values(atom_path):
    """{role: full value string, incl. /fr: /r: ...} for keys whose value has .bsa."""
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


def _r_start(value):
    """`/r:START>0` skips the whole head ramp.  Returns START or 0."""
    m = re.search(r"/r:\s*(-?\d+)\s*:", value or "")
    return int(m.group(1)) if m else 0


def _backup_once(path):
    """Copy ``path`` -> ``path.lnm`` once; never clobber an existing backup.

    Matches gui_normalize_worker.BACKUP_SUFFIX/backup_paths: the only copy worth
    rolling back to is the state before the FIRST tool write, so overwriting it
    with already-conformed bytes would make rollback a no-op and destroy the
    pristine original.  Returns (backup_path, made_now).
    """
    bak = path + ".lnm"
    if os.path.exists(bak):
        return bak, False
    shutil.copyfile(path, bak)
    return bak, True


def read_trail_bytes(path, hdr):
    """The 72-byte v2.2 trail payload (after the count), or None.

    write_bsa writes trail count=3 with 72 zero bytes when sentry_data is not
    given, which silently destroys weapon-trail data on every rewritten v2.2 clip.
    """
    vp = (hdr["version_hi"] << 16) | hdr["version_lo"]
    if vp < 0x00020002:
        return None
    stride = hdr["bone_count"] * 28 + 4
    off = 20 + hdr["frame_count"] * stride + 4
    try:
        with open(path, "rb") as f:
            f.seek(off)
            b = f.read(72)
    except OSError:
        return None
    return b if len(b) == 72 else None


def conform_atom(atom_path, bsa_root, n_frames=None, easing="smooth",
                 threshold=ANGLE_THRESHOLD, pos_threshold=POS_THRESHOLD,
                 dry_run=False, verbose=True, base_role=None, in_place=False,
                 write_threshold=WRITE_THRESHOLD):
    """Align the idle-anchored clips to the base pose.

    in_place=False (default) writes ``<clip>_conformed.bsa`` beside the original,
    leaving the atom untouched (its ``role=`` must then be re-pointed).
    in_place=True  writes back over the ORIGINAL clip path after
    making a ``.lnm`` backup, so the atom needs no role edit at all.

    ``threshold`` is the REPORT gate and ``write_threshold`` the WRITE gate: a clip between the two is listed as ``below-write-gate``
    with its measured numbers instead of being silently rewritten.
    """
    model, roles, blocks, lines, _enc = ln._atom_roles_and_blocks(atom_path)
    report = {"atom": atom_path, "conformed": [], "skipped": [],
              "errors": [], "warnings": []}

    if base_role is None:
        base_role = "idle" if "idle" in roles else "idlemain"
    base_path = _resolve(roles.get(base_role), bsa_root)
    base_pose, base_frames = None, []
    if base_path and os.path.exists(base_path):
        _, base_frames = read_bsa(base_path)
        if base_frames:
            base_pose = base_frames[0]
    if base_pose is None:
        report["errors"].append(("base", "no-base-pose", base_path))
        print("ERROR: cannot resolve base pose from role %r (path=%s)" % (base_role, base_path))
        return report
    base_swing = frame_swing(base_frames) if len(base_frames) > 1 else 0.0
    values = _role_values(atom_path)

    for role, bsa_path in (roles or {}).items():
        bsa_path = _resolve(bsa_path, bsa_root)
        cls = classify_role(role)
        if cls != "idle":
            report["skipped"].append((role, cls))
            continue
        if not bsa_path or not os.path.exists(bsa_path):
            report["errors"].append((role, "missing-file", bsa_path))
            continue
        if _r_start(values.get(role)) > 0:
            report["warnings"].append(
                (role, "/r:START>0 -> the head ramp would be skipped; re-fit or "
                       "drop /r: before conforming; NOT conformed"))
            continue
        hdr, frames = read_bsa(bsa_path)
        if not frames:
            report["errors"].append((role, "empty-bsa", bsa_path))
            continue
        if len(frames[0]) != len(base_pose):
            report["skipped"].append((role, "incompatible-bone-count",
                                      len(frames[0]), len(base_pose)))
            continue
        entry, exitp = frames[0], frames[-1]
        self_dev = max_bone_angle(entry, exitp)
        if self_dev > threshold:
            report["skipped"].append(
                (role, "transition-clip (entry!=exit, self_dev=%.2f)" % self_dev))
            continue
        entry_dev = max_bone_angle(entry, base_pose)
        exit_dev = max_bone_angle(exitp, base_pose)
        entry_pos = max_bone_offset(entry, base_pose)
        exit_pos = max_bone_offset(exitp, base_pose)
        if (entry_dev < threshold and exit_dev < threshold
                and entry_pos < pos_threshold and exit_pos < pos_threshold):
            report["skipped"].append((role, "already-conforming",
                                      round(entry_dev, 3), round(exit_dev, 3),
                                      round(entry_pos, 5), round(exit_pos, 5)))
            continue
        # ---- write gate  ---------------------------------------
        # The report gate above answers "is this a violation"; THIS one answers
        # "is it worth rewriting a clip (and paying the atom's +n_head re-fit)".
        # 2.0 deg is ~1.2 frames of the median idle's own motion (measured
        # p50 = 1.62 deg/frame over 187 corpus clips), and the whole 0.5-1 deg
        # band below it has not one bone reaching 1 deg -- pure quantisation.
        # Position keeps the report tolerance as its write gate: 0.02 KB is a
        # deliberate ~hand-width line, four orders above the float32 noise.
        max_dev = max(entry_dev, exit_dev)
        max_pos = max(entry_pos, exit_pos)
        if max_dev < write_threshold and max_pos < pos_threshold:
            reason = ("below-write-gate (max=%.2f deg rms=%.2f deg "
                      "base_step=%.2f deg/frame)"
                      % (max_dev, bone_angle_rms(entry, base_pose),
                         base_swing))
            report["skipped"].append((role, reason))
            if verbose:
                print("SKIP    %-12s %s  %s"
                      % (role, os.path.basename(bsa_path), reason))
            continue
        target_swing = frame_swing(frames)
        budget = max(base_swing, target_swing)
        if n_frames is not None:
            n, budget_ok = int(n_frames), None      # caller override: not searched
        else:
            n, budget_ok = choose_n(max(entry_dev, exit_dev), budget,
                                    base_pose, frames[0], easing)
        new_frames, n_head = conform_clip(frames, base_pose, n, easing)

        # ---- self-verification  ------------------------
        s_in = max_bone_angle(new_frames[0], base_pose)
        s_out = max_bone_angle(new_frames[-1], base_pose)
        sp_in = max_bone_offset(new_frames[0], base_pose)
        sp_out = max_bone_offset(new_frames[-1], base_pose)
        peak = frame_swing(new_frames)
        verified = peak <= budget + 1e-6
        if not verified:
            if budget_ok is False:
                report["warnings"].append(
                    (role, "N hit the search cap (%d) and the budget is still "
                           "exceeded: peak %.2f > budget %.2f "
                           % (N_CAP, peak, budget)))
            else:
                report["warnings"].append(
                    (role, "peak %.2f deg exceeds budget %.2f deg "
                           % (peak, budget)))
        # report the sign flips this ramp adds, never hide them.
        src_flips, _ = count_sign_flips(frames)
        new_flips, _ = count_sign_flips(new_frames)
        if new_flips > src_flips:
            report["warnings"].append(
                (role, "ramp adds %d quaternion sign flip pair(s) (source has %d); "
                       "same class as the shipped corpus, informational "
                       % (new_flips - src_flips, src_flips)))

        stem, ext = os.path.splitext(os.path.basename(bsa_path))
        if in_place:
            # Write back over the original name: the atom's role=
            # then needs no edit at all.  A `.lnm` is made first, and an
            # existing one is never clobbered.
            out_name = os.path.basename(bsa_path)
            out_path = bsa_path
        else:
            out_name = "%s_conformed%s" % (stem, ext)
            out_path = os.path.join(os.path.dirname(bsa_path), out_name)
        backup = None
        if not dry_run:
            # Read the payload BEFORE any backup/write, and refuse a v2.2 clip
            # whose 72B block cannot be read: the writer would emit 3 empty
            # boxes (min=max=origin), the engine ACCEPTS them and then REPLACES
            # the static model box with them -- strictly worse than no section
            # at all.  The conformed clip is the same performance with a head
            # ramp, so carrying the source boxes is the intended deal and needs
            # no model.
            trail = read_trail_bytes(bsa_path, hdr)
            v22 = ((int(hdr.get("version_hi", 2) or 0) << 16)
                   | int(hdr.get("version_lo", 0) or 0)) >= 0x00020002
            if trail is None and v22:
                report["skipped"].append(
                    (role, "v2.2 anim boxes unreadable; refusing to zero them"))
                continue
            if in_place:
                bak, made = _backup_once(bsa_path)
                backup = os.path.basename(bak)
                if not made:
                    report["warnings"].append(
                        (role, "%s already existed -- kept the ORIGINAL backup, "
                               "not this run's input " % backup))
            if trail is None:
                write_bsa(out_path, hdr, new_frames)
            else:
                write_bsa(out_path, hdr, new_frames, sentry_data=trail)
                report["warnings"].append(
                    (role, "v2.2: trail bytes copied verbatim, not re-authored "
                           ""))
        report["conformed"].append({
            "role": role, "src": os.path.basename(bsa_path), "out": out_name,
            "n_head": n_head, "n_total": len(new_frames),
            "entry_dev": round(entry_dev, 3), "exit_dev": round(exit_dev, 3),
            "entry_pos": round(entry_pos, 5), "exit_pos": round(exit_pos, 5),
            "swing": round(target_swing, 3), "budget": round(budget, 3),
            "n": n, "peak": round(peak, 3), "verified": verified,
            "seam_in": round(s_in, 6), "seam_out": round(s_out, 6),
            "seam_in_pos": round(sp_in, 6), "seam_out_pos": round(sp_out, 6),
            "flips_src": src_flips, "flips_new": new_flips,
            "in_place": bool(in_place), "backup": backup,
        })
        if verbose:
            print("CONFORM %-12s %s -> %s  (rot %.2f/%.2f pos %.4f/%.4f "
                  "swing %.2f budget %.2f -> N=%d, +%d head, %d frames)"
                  % (role, os.path.basename(bsa_path), out_name,
                     entry_dev, exit_dev, entry_pos, exit_pos,
                     target_swing, budget, n, n_head, len(new_frames)))
            print("        seams rot %.6f/%.6f deg  pos %.6f/%.6f KB   peak step "
                  "%.2f (budget %.2f)  %s   sign flips src=%d new=%d%s"
                  % (s_in, s_out, sp_in, sp_out, peak, budget,
                     "OK" if verified else "VIOLATION", src_flips, new_flips,
                     ("   backup=%s" % backup) if backup else ""))
    return report


def seam_report_atom(atom_path, bsa_root, base_role="idle",
                     threshold=5.0, pos_threshold=POS_THRESHOLD):
    if base_role is None:
        base_role = "idle"
    model, roles, blocks, lines, _enc = ln._atom_roles_and_blocks(atom_path)
    if not roles:
        print("no roles parsed from %s" % atom_path)
        return
    if base_role not in roles:
        base_role = "idlemain" if "idlemain" in roles else base_role
    base_path = _resolve(roles.get(base_role), bsa_root)
    if base_path is None or not os.path.exists(base_path):
        print("base role %r not found or file missing: %s" % (base_role, base_path))
        return
    _, base_frames = read_bsa(base_path)
    if not base_frames:
        print("base file has no frames: %s" % base_path)
        return
    base_pose = base_frames[0]
    print("SEAM REPORT  atom=%s  base=%s (%s)  rot>%.1f deg or pos>%.3f KB = VIOLATION"
          % (atom_path, base_role, os.path.basename(base_path), threshold, pos_threshold))
    print("%-11s %-30s %7s %7s %8s %8s %7s  %s"
          % ("role", "file", "rot_in", "rot_out", "pos_in", "pos_out", "swing", "flag"))
    for role in sorted(roles):
        p = _resolve(roles[role], bsa_root)
        if not p or not os.path.exists(p):
            print("%-11s %-30s  MISSING %s" % (role, os.path.basename(p or "?"), p))
            continue
        _, frames = read_bsa(p)
        if not frames or len(frames[0]) != len(base_pose):
            print("%-11s %-30s  INCOMPATIBLE" % (role, os.path.basename(p)))
            continue
        ed = max_bone_angle(frames[0], base_pose)
        xd = max_bone_angle(frames[-1], base_pose)
        ep = max_bone_offset(frames[0], base_pose)
        xp = max_bone_offset(frames[-1], base_pose)
        sw = frame_swing(frames)
        bad = (ed > threshold or xd > threshold
               or ep > pos_threshold or xp > pos_threshold)
        print("%-11s %-30s %7.2f %7.2f %8.4f %8.4f %7.2f%s"
              % (role, os.path.basename(p), ed, xd, ep, xp, sw,
                 "  <-- VIOLATION" if bad else ""))


def main():
    import argparse
    ap = argparse.ArgumentParser(
        description="Conform idle-anchored animation clips to the base pose.")
    ap.add_argument("--atom", required=True)
    ap.add_argument("--bsa-root", required=True)
    ap.add_argument("--frames", type=int, default=None,
                    help="override N (default: searched from the easing peak factor)")
    ap.add_argument("--easing", default="smooth", choices=["smooth", "linear"])
    ap.add_argument("--threshold", type=float, default=ANGLE_THRESHOLD,
                    metavar="DEG", help="rotation seam tolerance (REPORT gate)")
    ap.add_argument("--write-threshold", type=float, default=WRITE_THRESHOLD,
                    metavar="DEG",
                    help="rotation WRITE gate (default 2.0): clips "
                         "below it are reported as below-write-gate instead of "
                         "being rewritten -- 2.0 deg is ~1.2 frames of the median "
                         "idle's own motion, and the 0.5-1 deg band moves no bone "
                         "by even 1 deg")
    ap.add_argument("--pos-threshold", type=float, default=POS_THRESHOLD,
                    metavar="KB", help="position seam tolerance in KB units")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--base-role", default=None)
    ap.add_argument("--in-place", action="store_true",
                    help="write back over the ORIGINAL clip path (a .lnm backup "
                         "is made once and never clobbered) instead "
                         "of <clip>_conformed.bsa")
    args = ap.parse_args()
    if args.report:
        seam_report_atom(args.atom, args.bsa_root,
                         base_role=args.base_role or "idle",
                         threshold=args.threshold,
                         pos_threshold=args.pos_threshold)
        return
    rep = conform_atom(args.atom, args.bsa_root, n_frames=args.frames,
                       easing=args.easing, threshold=args.threshold,
                       pos_threshold=args.pos_threshold,
                       dry_run=args.dry_run, verbose=True,
                       base_role=args.base_role, in_place=args.in_place,
                       write_threshold=args.write_threshold)
    print("\nSUMMARY: conformed=%d  skipped=%d  warnings=%d  errors=%d"
          % (len(rep["conformed"]), len(rep["skipped"]),
             len(rep["warnings"]), len(rep["errors"])))
    for w in rep["warnings"]:
        print("  WARN", w)
    for e in rep["errors"]:
        print("  ERR ", e)
    if rep["conformed"]:
        print("NOTE: each clip grew by 2*N frames.  Re-fit by +n_head the three "
              "absolute-frame sites: @-event frames, attachments "
              "frame=A/B, and the role's /r:START:END.")
        print("      Run the @-event pass AFTER this one: strike_frame() is "
              "content-derived so attack/cast/special/rush self-correct, but "
              "@damage/@death use the constant 2.0 and still need +n_head "
              ".")
        if not args.in_place:
            print("      The atom was NOT edited: re-point each role at its "
                  "*_conformed.bsa, or re-run with --in-place.")


if __name__ == "__main__":
    main()
