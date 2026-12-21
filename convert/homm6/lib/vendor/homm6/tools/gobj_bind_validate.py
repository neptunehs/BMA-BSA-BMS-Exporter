# gobj_bind_validate.py -- corpus-wide verification of the skeleton model
#
# Claim under test (established from several files by tools/gobj_bind_test.py and
# by the non-uniform-scale case in Ahribban.gobj):
#   * §2.id=64  = PARENT array of the node hierarchy (count == node count)
#   * §2.id=48  = per-node LOCAL bind transform (pos 3 / scale 3 / quat xyzw 4)
#   * world[i]  = compose the bind pose along the parent array, M3 = R * diag(scale):
#                   pos   = parent.pos + R(parent.quat) * (parent.scale (*) local.pos)
#                   quat  = parent.quat * local.quat
#                   scale = parent.scale (*) local.scale
#                 ("SRT" alternative, M3 = diag(scale) * R, scales the offset in the
#                  PARENT frame instead; both are identical unless a node with
#                  non-uniform scale has a child with non-zero local translation, so
#                  the corpus decides it.)
#   * §1.id=48 skin-bone entry i = the TRS form of M3[ u16[0] ]^-1:
#                   M3^-1 = diag(1/scale) * R(quat)^T
#                   pos   = -M3^-1 * world.pos
#                   scale = column norms of M3^-1   (== 1/scale when uniform)
#                   quat  = quat^-1                 (up to the double-cover sign)
#
# Verified with exact reproductions on Anton (56 bones), AntonMainMenu (99),
# Anastasya (70); every other file in the corpus is re-verified here by streaming
# each entry into memory (read-only, writes nothing).
#
# usage: python -B gobj_bind_validate.py <orc> [--limit N] [--json out.json]
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gobj_parse as G          # noqa: E402
import gobj_extract as X        # noqa: E402
from orc_io import OrcArchive   # noqa: E402


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def qconj(q):
    return (-q[0], -q[1], -q[2], q[3])


def qrot(q, v):
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2 * (y * vz - z * vy)
    ty = 2 * (z * vx - x * vz)
    tz = 2 * (x * vy - y * vx)
    return (vx + w * tx + (y * tz - z * ty),
            vy + w * ty + (z * tx - x * tz),
            vz + w * tz + (x * ty - y * tx))


def qmat(q):
    """row-major 3x3 rotation matrix of quaternion (x, y, z, w)."""
    x, y, z, w = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def inv_plan(W):
    """Inverse-bind of a world transform, as the engine stores it.

    Returns (pos, scale, quat) with
        M3 = R * diag(s)          (rows of R = qmat(W.quat))
        M3^-1 = diag(1/s) * R^T   -> pos = -M3^-1 * p, scale = column norms, quat = q^-1
    """
    R = qmat(W["quat"])
    s = W["scale"]
    m = [[R[j][i] / s[i] for j in range(3)] for i in range(3)]
    pos = [-sum(m[i][k] * W["pos"][k] for k in range(3)) for i in range(3)]
    sc = [math.sqrt(sum(m[i][j] * m[i][j] for i in range(3))) for j in range(3)]
    return pos, sc, list(qconj(tuple(W["quat"])))


def compose_all(bp, par, mode):
    """Compose the world transforms of every node (memoised, iterative)."""
    n = len(bp)
    world = [None] * n

    def comp(i):
        if world[i] is not None:
            return world[i]
        chain = []
        cur = i
        while world[cur] is None:
            chain.append(cur)
            p = par[cur]
            if p == 0xFFFF or not (0 <= p < n):
                break
            if world[p] is not None:
                break
            cur = p
        for node in reversed(chain):
            e = bp[node]
            p = par[node]
            if world[node] is not None:
                continue
            if p == 0xFFFF or not (0 <= p < n):
                world[node] = {"pos": list(e["pos"]), "scale": list(e["scale"]),
                               "quat": list(e["quat"])}
                continue
            pw = world[p]
            if mode == "TRS":
                rp = qrot(pw["quat"], [pw["scale"][k] * e["pos"][k] for k in range(3)])
            else:  # SRT: translate in the parent frame, then scale
                rp = qrot(pw["quat"], e["pos"])
                rp = [pw["scale"][k] * rp[k] for k in range(3)]
            world[node] = {"pos": [pw["pos"][k] + rp[k] for k in range(3)],
                           "scale": [pw["scale"][k] * e["scale"][k] for k in range(3)],
                           "quat": list(qmul(tuple(pw["quat"]), tuple(e["quat"])))}
        return world[i]

    for i in range(n):
        comp(i)
    return world


def check_file(d, modes=("TRS", "SRT")):
    """Score the hypothesis for one .gobj under each composition order.

    Returns None if the file has no usable skeleton, else a dict with per-mode stats.
    """
    s, e = G.body_range(d)
    recs, st = G.parse_region(d, s, e, 1)
    if recs is None:
        return None
    secs = X.find_secs(recs)
    sk = X.extract_skeleton(d, secs.get(16), secs.get(32))
    bones = sk.get("bones") or []
    bp = sk.get("bind_pose") or []
    par = sk.get("u16_array") or []
    if not bones or not bp or len(par) != len(bp):
        return None
    n = len(bp)
    out = {}
    for mode in modes:
        world = compose_all(bp, par, mode)
        worst = {"pos": 0.0, "scale": 0.0, "quat": 0.0}
        nn = {"uniform": 0, "nonuniform": 0, "uniform_bad": 0,
              "nonuniform_scale_ok": 0, "nonuniform_scale_bad": 0}
        bad = []
        for bi, b in enumerate(bones):
            ni = (b.get("u16") or [0])[0]
            if not (0 <= ni < n):
                continue
            W = world[ni]
            t = b.get("transform") or {}
            pos, sc, quat = inv_plan(W)
            uniform = max(W["scale"]) - min(W["scale"]) <= 1e-6
            dp = max(abs(t["pos"][k] - pos[k]) for k in range(3))
            ds = max(abs(t["scale"][k] - sc[k]) for k in range(3))
            dot = abs(sum(t["quat"][k] * quat[k] for k in range(4)))
            dq = 1.0 - dot
            if uniform:
                nn["uniform"] += 1
                worst["pos"] = max(worst["pos"], dp)
                worst["scale"] = max(worst["scale"], ds)
                worst["quat"] = max(worst["quat"], dq)
                if dp > 1e-3 or ds > 1e-3 or dq > 2e-5:
                    nn["uniform_bad"] += 1
                    bad.append((bi, ni, round(dp, 6), round(ds, 6), round(dq, 8),
                                "uniform"))
            else:
                nn["nonuniform"] += 1
                if ds <= 1e-4:
                    nn["nonuniform_scale_ok"] += 1
                else:
                    nn["nonuniform_scale_bad"] += 1
                if dp > 1e-3:
                    bad.append((bi, ni, round(dp, 6), round(ds, 6), round(dq, 8),
                                "nonuniform"))
        out[mode] = {"worst": worst, "counts": nn, "bad": bad}
    return out


def main():
    argv = sys.argv[1:]
    out_json = None
    if "--json" in argv:
        out_json = argv[argv.index("--json") + 1]
        del argv[argv.index("--json"):argv.index("--json") + 2]
    limit = None
    if "--limit" in argv:
        limit = int(argv[argv.index("--limit") + 1])
        del argv[argv.index("--limit"):argv.index("--limit") + 2]
    if not argv:
        print("usage: gobj_bind_validate.py <orc> [--limit N] [--json out.json]")
        return 2
    arc_path = argv[0]
    nfile = 0
    nskel = 0
    noskel = 0
    tot = {m: {"uniform": 0, "nonuniform": 0, "uniform_bad": 0,
               "nonuniform_scale_ok": 0, "nonuniform_scale_bad": 0}
           for m in ("TRS", "SRT")}
    worst = {m: {"pos": 0.0, "scale": 0.0, "quat": 0.0} for m in ("TRS", "SRT")}
    bad_files = {"TRS": [], "SRT": []}
    nonunif_files = []
    trs_wins = srt_wins = tie = 0
    with OrcArchive(arc_path) as arc:
        for h in arc.iter_entries():
            if not h["name"].lower().endswith(".gobj"):
                continue
            nfile += 1
            if limit and nfile > limit:
                break
            if nfile % 250 == 0:
                print("  ... %d files" % nfile, flush=True)
            try:
                d = arc.payload(h)
            except Exception:  # noqa: BLE001
                continue
            r = check_file(d)
            if r is None:
                noskel += 1
                continue
            nskel += 1
            t_bad = r["TRS"]["counts"]["uniform_bad"]
            s_bad = r["SRT"]["counts"]["uniform_bad"]
            if t_bad < s_bad:
                trs_wins += 1
            elif s_bad < t_bad:
                srt_wins += 1
            else:
                tie += 1
            for m in ("TRS", "SRT"):
                for k in tot[m]:
                    tot[m][k] += r[m]["counts"][k]
                for f in worst[m]:
                    worst[m][f] = max(worst[m][f], r[m]["worst"][f])
                if r[m]["counts"]["uniform_bad"]:
                    bad_files[m].append((h["name"], r[m]["counts"]["uniform_bad"],
                                         len(r[m]["bad"]),
                                         round(r[m]["worst"]["pos"], 6),
                                         round(r[m]["worst"]["scale"], 6)))
            if r["TRS"]["counts"]["nonuniform"]:
                nonunif_files.append((h["name"], r["TRS"]["counts"]["nonuniform"],
                                      r["TRS"]["counts"]["nonuniform_scale_ok"],
                                      r["TRS"]["counts"]["nonuniform_scale_bad"]))
    print("")
    print("== skeleton model validation (skin bone table == inverse bind) ==")
    print("archives              %s" % arc_path)
    print(".gobj entries         %d" % nfile)
    print("with skeleton data    %d   (static / no skeleton: %d)" % (nskel, noskel))
    print("files where TRS beats SRT: %d ; SRT beats TRS: %d ; tie: %d"
          % (trs_wins, srt_wins, tie))
    for m in ("TRS", "SRT"):
        c = tot[m]
        print("[%s] uniform-scale bones: %d  violations: %d" % (m, c["uniform"],
                                                                c["uniform_bad"]))
        print("      worst |d|: pos=%.2e scale=%.2e quat(1-|dot|)=%.2e"
              % (worst[m]["pos"], worst[m]["scale"], worst[m]["quat"]))
        print("      non-uniform-scale bones: %d  (scale rule matched: %d, not: %d)"
              % (c["nonuniform"], c["nonuniform_scale_ok"], c["nonuniform_scale_bad"]))
    print("")
    print("files with violating uniform bones under TRS: %d" % len(bad_files["TRS"]))
    for t in bad_files["TRS"][:15]:
        print("   %s uniform_bad=%d any_bad=%d worst_pos=%.2e worst_scale=%.2e" % t)
    print("files with non-uniform-scale bones: %d" % len(nonunif_files))
    for t in nonunif_files[:15]:
        print("   %s nonuniform=%d scale_rule_ok=%d scale_rule_bad=%d" % t)
    if out_json:
        with open(out_json, "w", encoding="utf-8") as fh:
            json.dump({"entries": nfile, "with_skeleton": nskel,
                       "trs_wins": trs_wins, "srt_wins": srt_wins, "tie": tie,
                       "totals": tot, "worst": worst,
                       "bad_files_TRS": bad_files["TRS"],
                       "nonuniform_files": nonunif_files}, fh, indent=1)
        print("wrote %s" % out_json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
