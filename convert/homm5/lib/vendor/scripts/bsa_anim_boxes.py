"""
Generate the BSA v2.2 anim-box section (legacy name "trail") from a BMA + BSA.

Engine evidence (kb.exe, decompiled C + ASM, see .trellis/spec/backend/bsa-format.md
"生成契约"): sub_69CE10 = AnimationData_i::CalcBoxes writes three boxes:
  box0 = whole clip, mode 0
  box1 = whole clip, mode 2 (which only zeroes global bone slot 1's translation,
         sub_69A410 kb.exe.c:568201-568211)
  box2 = last frame only, mode 0
The disk layout is u32 count(=3) + 3x(min.xyz 12B + max.xyz 12B) = 76B.
The DIVPS 255.0 in CalcBoxes is an internal-buffer conversion; disk values are
already world units, so this script never divides by 255.

Defaults: the production converters (fbx_to_bsa / glb_to_bsa / npz_to_bsa)
still write v2.0.  This is an explicit opt-in tool until an in-game A/B is done
(kb-unsupported-features.md section 17).

Usage:
  python -B scripts/bsa_anim_boxes.py <in.bsa> <model.bma> -o <out.bsa> \\
      [--verify <ref.bsa>]
"""
import argparse
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bms_reader import read_bms
from bsa_io import read_bsa, write_bsa

BOX_COUNT = 3
BOX_PAYLOAD_BYTES = 3 * 24
ZERO_TRANSLATION_BONE = 1  # sub_69A410: mode 2 only touches global bone slot 1

# 隐藏件（源侧 scale→0）在 KB 侧只能靠"把骨推远"表达，于是数据里会出现远超模型的平移。
# 算盒时这些顶点不该进 AABB（它们对应的几何本来就是"不显示"），否则一个 2600 km 的盒
# 会毒化引擎的线段×AABB 粗筛。判定只用几何口径，不认骨名：
#   某帧里离 bind 盒中心超过 max(HIDE_FLOOR, HIDE_K * bind 盒对角线) 的顶点视为隐藏件。
# 两个默认值 0 = 关闭，历史产物逐字节不变（homm5/homm6 老管线不受影响）。


def _q2m(q):
    """BSA quat -> D3D row-vector rotation (matches bma_viewer bma_model._q2m)."""
    x, y, z, w = q
    m = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)
    return m.T


def _vert_to_group(indices, groups, nv):
    """Vertex -> first group whose index range references it (viewer-equivalent)."""
    if not groups:
        return [0] * nv
    sets = []
    for g in groups:
        start, count = g[2], g[3]
        end = min(start + count, len(indices))
        s = set()
        for j in range(start, end):
            vi = indices[j]
            if 0 <= vi < nv:
                s.add(vi)
        sets.append(s)
    vtog = [0] * nv
    for vi in range(nv):
        for gi, s in enumerate(sets):
            if vi in s:
                vtog[vi] = gi
                break
    return vtog


def load_bma(path):
    """Return skin state: verts(N,3), gb(N,4), gw(N,4), binds(B,4,4), parents(B)."""
    mesh = read_bms(path)
    skel = mesh.get("skeleton") or []
    if not skel:
        raise ValueError(f"{path}: no skeleton (need skinned .bma, not .bms)")
    binds = np.array([b[7] for b in skel], dtype=np.float64).reshape(len(skel), 4, 4)
    parents = np.array([int(b[1]) for b in skel], dtype=np.int32)
    nb = len(skel)

    nv = len(mesh["verts"])
    verts = np.array([v["pos"] for v in mesh["verts"]], dtype=np.float64)
    vtog = _vert_to_group(mesh["indices"], mesh["groups"], nv)
    remaps = [g[6] for g in mesh["groups"]]
    gb = np.full((nv, 4), -1, dtype=np.int32)
    gw = np.zeros((nv, 4), dtype=np.float64)
    for vi in range(nv):
        remap = remaps[vtog[vi]] if vtog[vi] < len(remaps) else []
        for k in range(4):
            slot = int(mesh["verts"][vi]["bones"][k])
            if slot < 0 or slot >= len(remap):
                continue
            gidx = int(remap[slot])
            if gidx == 255 or gidx >= nb:
                continue
            w = (int(mesh["verts"][vi]["weights"]) >> (8 * k)) & 0xFF
            if w <= 0:
                continue
            gb[vi, k] = gidx
            gw[vi, k] = w / 255.0
    return {"verts": verts, "gb": gb, "gw": gw, "binds": binds,
            "parents": parents, "nbone": nb}


def skin_frame(state, quats, poss, fi, zero_root_translation=False):
    """Engine-equivalent skinned vertices for BSA frame fi.

    Missing bones (BSA bc < BMA bone count) keep an identity local matrix, the
    same convention used by bma_viewer.Model.skin_frame (documented limitation).
    """
    nb = state["nbone"]
    ns = min(len(poss[fi]), nb)
    L = np.zeros((nb, 4, 4), dtype=np.float64)
    L[:] = np.eye(4)
    for bi in range(ns):
        R = _q2m(quats[fi][bi])
        L[bi, :3, :3] = R
        p = poss[fi][bi]
        if zero_root_translation and bi == ZERO_TRANSLATION_BONE:
            p = (0.0, 0.0, 0.0)
        L[bi, 3, :3] = p
    W = np.zeros((nb, 4, 4), dtype=np.float64)
    for bi in range(nb):
        pa = int(state["parents"][bi])
        W[bi] = L[bi] if pa < 0 or pa >= nb else L[bi] @ W[pa]
    P = np.einsum("nij,njk->nik", state["binds"], W)
    vh = np.concatenate([state["verts"], np.ones((len(state["verts"]), 1))], axis=1)
    out = np.zeros((len(state["verts"]), 3), dtype=np.float64)
    for k in range(4):
        valid = state["gb"][:, k] >= 0
        if not valid.any():
            continue
        gi = state["gb"][valid, k]
        tv = np.einsum("nj,njk->nk", vh[valid], P[gi])[:, :3]
        out[valid] += state["gw"][valid, k][:, None] * tv
    return out


def _aabb(V):
    return V.min(axis=0), V.max(axis=0)


# Hidden-part clip thresholds (docs/anim-boxes-hidden-parts.md, H7 handoff).
# 0/0 = OFF: the historical output must stay byte-identical (contract rule 7).
# The H7 delivery turns it on with (10.0, 4.0) -- per-asset, from its manifest.
HIDE_FLOOR = 0.0
HIDE_K = 0.0


def set_hide_parts(floor=None, k=None):
    """Turn the hidden-part clip on (floor metres / bind-diagonal multiplier)."""
    global HIDE_FLOOR, HIDE_K
    if floor is not None:
        HIDE_FLOOR = float(floor)
    if k is not None:
        HIDE_K = float(k)
    return HIDE_FLOOR, HIDE_K


def _bind_center_radius(state, hide_floor, hide_k):
    """(bind 盒中心, 隐藏判定半径)。两者任一为 0 时半径返回 None（关闭）。"""
    if hide_floor <= 0.0 and hide_k <= 0.0:
        return None, None
    V = np.asarray(state["verts"], dtype=np.float64)
    lo, hi = V.min(axis=0), V.max(axis=0)
    center = (lo + hi) * 0.5
    diag = float(np.linalg.norm(hi - lo))
    radius = max(float(hide_floor), float(hide_k) * diag)
    return center, radius


def _visible(V, center, radius):
    """隐藏件掩膜：离 bind 盒中心超过半径的顶点算"不显示"。

    半径用 bind 盒自标定（defaults: max(10 m, 4×对角线)），所以 37 m 的战械不会被误伤，
    而 20 m 起步的隐藏平移会被剔掉。返回 (保留掩膜, 是否还有可用顶点)。
    """
    if center is None:
        return None, True
    keep = np.linalg.norm(V - center, axis=1) <= radius
    return keep, bool(keep.any())


def compute_boxes(state, hdr, frames, hide_floor=0.0, hide_k=0.0):
    """Return (box0, box1, box2), each (min(3), max(3)) float64.

    ``hide_floor`` / ``hide_k`` enable the hidden-part clip (see HIDE_FLOOR above);
    0/0 keeps the historic behaviour byte-for-byte.
    """
    # converters build a header without frame_count; frames is authoritative.
    fc = len(frames)
    # bsa_io.read_bsa yields frames[fi][bi] == (pos(3,), quat(4,))
    quats = [[bone[1] for bone in fr] for fr in frames]
    poss = [[bone[0] for bone in fr] for fr in frames]
    if fc < 1:
        raise ValueError("BSA with zero frames")

    center, radius = _bind_center_radius(state, hide_floor, hide_k)
    mn0 = np.array([np.inf] * 3)
    mx0 = np.array([-np.inf] * 3)
    mn1 = np.array([np.inf] * 3)
    mx1 = np.array([-np.inf] * 3)
    used = 0
    for fi in range(fc):
        for a, b, zero in ((mn0, mx0, False), (mn1, mx1, True)):
            V = skin_frame(state, quats, poss, fi, zero_root_translation=zero)
            keep, ok = _visible(V, center, radius)
            if keep is not None:
                if not ok:
                    continue
                V = V[keep]
            lo, hi = _aabb(V)
            np.minimum(a, lo, out=a)
            np.maximum(b, hi, out=b)
            used += 1
    if not used:
        raise ValueError("every frame is hidden (check --hide-floor/--hide-k)")
    # Each mode must have a visible frame on its own: `used` counts both, so
    # "every mode-0 frame hidden, one mode-1 frame visible" used to pass and
    # write min=+inf / max=-inf, which the engine's min<=max check ACCEPTS --
    # i.e. an infinite collision box (2026-12-13 audit).
    if not (np.isfinite(mn0).all() and np.isfinite(mx0).all()):
        raise ValueError("box0 has no visible vertex in any frame "
                         "(check --hide-floor/--hide-k)")
    if not (np.isfinite(mn1).all() and np.isfinite(mx1).all()):
        raise ValueError("box1 has no visible vertex in any frame "
                         "(check --hide-floor/--hide-k)")
    # box2 = 末帧；若末帧全部是被隐藏的件，就回退到最后一个有可见顶点的帧
    mn2 = mx2 = None
    for fi in range(fc - 1, -1, -1):
        V = skin_frame(state, quats, poss, fi)
        keep, ok = _visible(V, center, radius)
        if keep is not None:
            if not ok:
                continue
            V = V[keep]
        mn2, mx2 = _aabb(V)
        break
    if mn2 is None:
        mn2, mx2 = mn0, mx0
    return (mn0, mx0), (mn1, mx1), (mn2, mx2)


def pack_boxes(boxes):
    """Serialize 3 AABBs into the 72B sentry_data payload (min.xyz + max.xyz)."""
    out = bytearray()
    for mn, mx in boxes:
        out += struct.pack("<3f", *[float(x) for x in mn])
        out += struct.pack("<3f", *[float(x) for x in mx])
    assert len(out) == BOX_PAYLOAD_BYTES
    return bytes(out)


def read_ref_boxes(path):
    """Read the 3 stored AABBs from a v2.2 BSA (or None if v2.0)."""
    with open(path, "rb") as f:
        data = f.read()
    ver = struct.unpack_from("<I", data, 0)[0]
    if ver < 0x00020002:
        return None
    fc, bc = struct.unpack_from("<II", data, 8)
    base = 20 + fc * (4 + bc * 28)
    if base + 76 > len(data):
        return None
    count = struct.unpack_from("<I", data, base)[0]
    off = base + 4
    out = []
    for i in range(min(count, BOX_COUNT)):
        mn = struct.unpack_from("<3f", data, off + i * 24)
        mx = struct.unpack_from("<3f", data, off + i * 24 + 12)
        out.append((np.array(mn), np.array(mx)))
    return out


def _boxes_from_ref(bsa_path, bma_path, header, frames, ref_path):
    """Copy the 3 boxes verbatim from an upstream/original v2.2 BSA."""
    boxes = read_ref_boxes(ref_path)
    if not boxes or len(boxes) != BOX_COUNT:
        raise ValueError(f"{ref_path}: no complete v2.2 box section (need 3 boxes)")
    return boxes


def _boxes_from_provider(spec, bsa_path, bma_path, header, frames):
    """Call an upstream provider registered as ``module:function``.

    The callable is responsible for converting upstream units/space into KB
    world units; this module never guesses a conversion (see bsa-format.md
    "上游 provider 接口").
    """
    if ":" not in spec:
        raise ValueError("--anim-box-provider must be MODULE:FUNC")
    modname, fname = spec.rsplit(":", 1)
    import importlib
    fn = getattr(importlib.import_module(modname), fname)
    boxes = fn(bsa_path, bma_path, header, frames)
    if boxes is None or len(boxes) != BOX_COUNT:
        raise ValueError(f"provider {spec} returned {boxes!r}, expected 3 boxes")
    out = []
    for mn, mx in boxes:
        a = np.asarray(mn, dtype=np.float64).reshape(3)
        b = np.asarray(mx, dtype=np.float64).reshape(3)
        out.append((a, b))
    return out


def make_boxes(bsa_path, bma_path, header, frames, source="skinned",
               ref=None, provider=None, hide_floor=None, hide_k=None):
    """Unified box source used by the converters (spec "转换器接入")."""
    if source == "skinned":
        if not bma_path:
            raise ValueError("--anim-boxes source=skinned requires a paired BMA")
        # None = the module's per-asset setting (HIDE_FLOOR/HIDE_K), so the
        # converters obey the same hidden-part contract as the normalizer
        # instead of always writing the 2,600 km box (2026-12-13 audit).
        if hide_floor is None:
            hide_floor = HIDE_FLOOR
        if hide_k is None:
            hide_k = HIDE_K
        return compute_boxes(load_bma(bma_path), header, frames,
                             hide_floor=hide_floor, hide_k=hide_k)
    if source == "ref":
        if not ref:
            raise ValueError("--anim-boxes source=ref requires --anim-box-ref")
        return _boxes_from_ref(bsa_path, bma_path, header, frames, ref)
    if source == "provider":
        if not provider:
            raise ValueError("--anim-boxes source=provider requires --anim-box-provider")
        return _boxes_from_provider(provider, bsa_path, bma_path, header, frames)
    raise ValueError(f"unknown anim-box source: {source!r}")


def write_anim_boxes(out_path, bsa_path, bma_path, header, frames,
                     source="skinned", ref=None, provider=None,
                     hide_floor=None, hide_k=None):
    """Write a v2.2 BSA with boxes from the chosen source; return the 3 boxes."""
    boxes = make_boxes(bsa_path, bma_path, header, frames,
                       source=source, ref=ref, provider=provider,
                       hide_floor=hide_floor, hide_k=hide_k)
    out_hdr = dict(header)
    out_hdr["version_hi"] = 2
    out_hdr["version_lo"] = 2
    write_bsa(out_path, out_hdr, frames, sentry_data=pack_boxes(boxes))
    return boxes


def add_converter_args(ap):
    """Register the opt-in anim-box flags on a converter argparse parser."""
    ap.add_argument("--anim-boxes", action="store_true", default=False,
                    help="write v2.2 with 3 anim boxes (default: v2.0, no section)")
    ap.add_argument("--anim-box-source", choices=("skinned", "ref", "provider"),
                    default="skinned", help="box source when --anim-boxes is set")
    ap.add_argument("--anim-box-ref", metavar="REF_BSA", default=None,
                    help="original v2.2 BSA to copy boxes from (source=ref)")
    ap.add_argument("--anim-box-provider", metavar="MODULE:FUNC", default=None,
                    help="upstream provider (source=provider), see bsa-format.md")
    ap.add_argument("--anim-box-bma", metavar="PATH", default=None,
                    help="override the BMA used for skinned boxes")
    ap.add_argument("--hide-floor", type=float, default=None, metavar="M",
                    help="hidden-part clip: drop vertices farther than "
                         "max(M, K x bind-diagonal) from the bind centre "
                         "(default: the module's HIDE_FLOOR, 0 = off)")
    ap.add_argument("--hide-k", type=float, default=None, metavar="K",
                    help="hidden-part clip multiplier (default: the module's "
                         "HIDE_K, 0 = off); see --hide-floor")


def write_converter_output(args, out_path, default_bma, header, frames):
    """Converter hook: plain v2.0 unless --anim-boxes was given."""
    if not getattr(args, "anim_boxes", False):
        write_bsa(out_path, header, frames)
        return None
    bma = getattr(args, "anim_box_bma", None) or default_bma
    boxes = make_boxes(out_path, bma, header, frames,
                       source=args.anim_box_source,
                       ref=getattr(args, "anim_box_ref", None),
                       provider=getattr(args, "anim_box_provider", None),
                       hide_floor=getattr(args, "hide_floor", None),
                       hide_k=getattr(args, "hide_k", None))
    out_hdr = dict(header)
    out_hdr["version_hi"] = 2
    out_hdr["version_lo"] = 2
    write_bsa(out_path, out_hdr, frames, sentry_data=pack_boxes(boxes))
    print(f"[anim-boxes] v2.2, source={args.anim_box_source}, "
          f"bma={bma or '-'}")
    return boxes


def verify(generated, reference):
    """Print per-box max component error; return all-exact (<1e-3) boolean."""
    if reference is None or len(reference) != BOX_COUNT:
        print("[verify] reference has no complete v2.2 box section")
        return False
    all_exact = True
    names = ("box0 (whole clip, mode 0)",
             "box1 (whole clip, mode 2 / root slot1 pos=0)",
             "box2 (last frame, mode 0)")
    for i, name in enumerate(names):
        emn = float(np.max(np.abs(generated[i][0] - reference[i][0])))
        emx = float(np.max(np.abs(generated[i][1] - reference[i][1])))
        e = max(emn, emx)
        exact = e < 1e-3
        all_exact &= exact
        print(f"[verify] {name:48s} max_err={e:.6f} {'EXACT' if exact else 'DIFF'}")
    return all_exact


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bsa", help="input BSA (v2.0 or v2.2)")
    ap.add_argument("bma", help="paired skinned BMA")
    ap.add_argument("-o", "--output", required=True, help="output BSA (v2.2)")
    ap.add_argument("--verify", metavar="REF_BSA",
                    help="compare generated boxes against this original v2.2 BSA")
    ap.add_argument("--source", choices=("skinned", "ref", "provider"),
                    default="skinned", help="box source (default: skinned BMA)")
    ap.add_argument("--ref", metavar="REF_BSA",
                    help="original v2.2 BSA for --source ref")
    ap.add_argument("--provider", metavar="MODULE:FUNC",
                    help="upstream provider for --source provider")
    ap.add_argument("--hide-floor", type=float, default=0.0,
                    help="隐藏件剔除：离 bind 盒中心超过 max(该值, hide_k×对角线) 的顶点"
                         "不进盒（默认 0 = 关闭）")
    ap.add_argument("--hide-k", type=float, default=0.0,
                    help="隐藏件剔除的倍数（与 --hide-floor 取大；默认 0 = 关闭）")
    args = ap.parse_args(argv)

    hdr, frames = read_bsa(args.bsa)
    if not frames:
        raise SystemExit("input BSA has no frames")
    if args.source == "skinned":
        state = load_bma(args.bma)
        if len(frames[0]) > state["nbone"]:
            print(f"[warn] BSA bone_count {len(frames[0])} > BMA skeleton "
                  f"{state['nbone']}; extra slots ignored")
        elif len(frames[0]) < state["nbone"]:
            print(f"[warn] BSA bone_count {len(frames[0])} < BMA skeleton "
                  f"{state['nbone']}; missing bones held at identity local")

    boxes = make_boxes(args.bsa, args.bma, hdr, frames,
                       source=args.source, ref=args.ref, provider=args.provider,
                       hide_floor=args.hide_floor, hide_k=args.hide_k)
    out_hdr = dict(hdr)
    out_hdr["version_hi"] = 2
    out_hdr["version_lo"] = 2
    n = write_bsa(args.output, out_hdr, frames, sentry_data=pack_boxes(boxes))
    print(f"[write] {args.output}: {n} bytes, v2.2, 3 anim boxes "
          f"(source={args.source})")
    for i, (mn, mx) in enumerate(boxes):
        print(f"  box{i} min={np.round(mn, 4)} max={np.round(mx, 4)}")

    if args.verify:
        ref = read_ref_boxes(args.verify)
        exact = verify(boxes, ref)
        print(f"[verify] {'ALL EXACT' if exact else 'MISMATCH (see spec for known exceptions)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
