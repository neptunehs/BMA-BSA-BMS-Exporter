"""death+getup pair anchor for the corpse-stays-in-cell contract.

Rule: when a death clip's WORLD horizontal drift exceeds KB's own death
maximum (0.815, alchemist.bma), the corpse lands in another cell and
resurrection targets an empty-looking cell.  Cancel the horizontal part of
the drift (keep every vertical/launch/crumple shape), and shift the matching
getup's start by the same correction so death_end == getup_start.

Everything is measured in WORLD space (skinned body centroid via the
verified viewer skinning); the slot's local->world axis map is probed per
clip by perturbing local axes -- no axis-name guessing (slot4's
local-y==world-z permutation is the canonical trap).

API:
    analyze(bma, death_bsa, getup_bsa|None, threshold=0.815)
      -> {"anchored": bool, "drift": float, "reason": str}
"""
import shutil
import tempfile
import os
from pathlib import Path

import numpy as np
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bsa_io
import bma_model

PROBE = 0.5
TOL = 0.30


def _centroid(model, clip, fi):
    P, _ = model.skin_frame(fi)
    return np.asarray(P).mean(0)


def _drift_xy(a, b):
    return float(np.linalg.norm(np.delete(b - a, 1)))


def _slot_map(model, bsa_path, hdr, frames, slot, fi):
    """local axis -> world centroid shift at frame fi (3x3, columns=axes)."""
    base = _centroid(model, bsa_path, fi)
    cols = []
    for ax in range(3):
        mod = [list(r) for r in frames]
        pos, q = mod[fi][slot]
        d = [0.0, 0.0, 0.0]
        d[ax] = PROBE
        mod[fi][slot] = ((pos[0] + d[0], pos[1] + d[1], pos[2] + d[2]), q)
        tmp = tempfile.NamedTemporaryFile(suffix=".bsa", delete=False)
        tmp.close()
        bsa_io.write_bsa(tmp.name, hdr, mod)
        model.load_animation(tmp.name)
        cols.append((_centroid(model, tmp.name, fi) - base) / PROBE)
        os.unlink(tmp.name)
    return np.array(cols).T          # world = M @ local


def _anim_boxes(hdr, frames, bma_path):
    """72B v2.2 box payload computed from the model, or None for v2.0.

    The correction below shifts the corpse (and the matching getup) horizontally
    by up to the drift threshold -- 0.815 world units against a 2-3 unit box --
    so a CARRIED box would be stale by a measurable amount.  The model is
    already loaded here, so recompute; a model that cannot be used refuses the
    write instead of letting the writer emit 72 zero bytes (the engine accepts
    that degenerate box and replaces the static model box with it).
    """
    if ((int(hdr.get("version_hi", 2) or 0) << 16)
            | int(hdr.get("version_lo", 0) or 0)) < 0x00020002:
        return None
    import bsa_anim_boxes as _AB
    state = _AB.load_bma(str(bma_path))
    if not frames or len(frames[0]) != int(state["nbone"]):
        raise ValueError(
            "model %s has %d bone(s), the clip has %d"
            % (Path(bma_path).name, int(state["nbone"]),
               len(frames[0]) if frames else 0))
    return _AB.pack_boxes(_AB.compute_boxes(
        state, hdr, frames, hide_floor=_AB.HIDE_FLOOR, hide_k=_AB.HIDE_K))


def analyze(bma_path, death_bsa, getup_bsa=None, threshold=0.815,
            backup=True):
    death_bsa = Path(death_bsa)
    hdr, frames = bsa_io.read_bsa(str(death_bsa))
    nf = len(frames)
    m = bma_model.Model(str(bma_path))
    m.load_animation(str(death_bsa))
    c0 = _centroid(m, death_bsa, 0)
    cN = _centroid(m, death_bsa, nf - 1)
    drift = _drift_xy(c0, cN)
    if drift <= threshold:
        return {"anchored": False, "drift": drift, "reason": "within KB range"}

    # carrier slot = largest local |f0->fN| in root chain (3.6)
    best, slot = -1.0, 3
    for s in range(3, min(7, len(frames[0]))):
        d = np.linalg.norm(np.array(frames[-1][s][0]) - np.array(frames[0][s][0]))
        if d > best:
            best, slot = d, s

    M = _slot_map(m, death_bsa, hdr, frames, slot, nf - 1)
    M[abs(M) < 1e-6] = 0.0
    try:
        Minv = np.linalg.pinv(M)
    except np.linalg.LinAlgError:
        return {"anchored": False, "drift": drift, "reason": "axis map singular"}

    world_corr = np.array([cN[0] - c0[0], 0.0, cN[2] - c0[2]])
    local_corr = Minv @ world_corr

    out = []
    for fi, fr in enumerate(frames):
        t = fi / max(1, nf - 1)
        row = []
        for s, (pos, q) in enumerate(fr):
            if s == slot:
                row.append((tuple(np.array(pos) - local_corr * t), q))
            else:
                row.append((pos, q))
        out.append(row)

    # verify
    tmp = tempfile.NamedTemporaryFile(suffix=".bsa", delete=False)
    tmp.close()
    try:
        payload = _anim_boxes(hdr, out, bma_path)
    except Exception as exc:
        os.unlink(tmp.name)
        return {"anchored": False, "drift": drift,
                "reason": "anim boxes: %s" % exc}
    bsa_io.write_bsa(tmp.name, hdr, out, sentry_data=payload)
    m.load_animation(tmp.name)
    cN2 = _centroid(m, tmp.name, nf - 1)
    drift2 = _drift_xy(c0, cN2)
    if drift2 > threshold:
        os.unlink(tmp.name)
        return {"anchored": False, "drift": drift,
                "reason": f"correction failed ({drift2:.3f} still > {threshold})"}
    if backup:
        shutil.copy2(death_bsa, death_bsa.with_suffix(".bsa.bak_pair"))
    death_bsa.write_bytes(Path(tmp.name).read_bytes())
    os.unlink(tmp.name)
    death_end_world = cN2

    # `written` starts with the death clip: it was committed just above, and a
    # later refusal of the getup half must not hide that.
    res = {"anchored": True, "drift": drift, "reason": "ok",
           "slot": slot, "drift_after": drift2,
           "written": [str(death_bsa)]}

    # getup: shift f0 by the same world correction, ramp to 0 at fN
    if getup_bsa:
        getup_bsa = Path(getup_bsa)
        if getup_bsa.is_file():
            hg, gf = bsa_io.read_bsa(str(getup_bsa))
            ng = len(gf)
            m.load_animation(str(getup_bsa))
            g0 = _centroid(m, getup_bsa, 0)
            need = death_end_world - g0
            need[1] = 0.0                      # horizontal only; keep rise
            if _drift_xy(g0, death_end_world) > TOL:
                best2, slot2 = -1.0, 3
                for s in range(3, min(7, len(gf[0]))):
                    d = np.linalg.norm(np.array(gf[-1][s][0]) - np.array(gf[0][s][0]))
                    if d > best2:
                        best2, slot2 = d, s
                M2 = _slot_map(m, getup_bsa, hg, gf, slot2, 0)
                M2[abs(M2) < 1e-6] = 0.0
                loc2 = np.linalg.pinv(M2) @ need
                outg = []
                for fi, fr in enumerate(gf):
                    t = fi / max(1, ng - 1)
                    row = []
                    for s, (pos, q) in enumerate(fr):
                        if s == slot2:
                            row.append((tuple(np.array(pos) + loc2 * (1.0 - t)), q))
                        else:
                            row.append((pos, q))
                    outg.append(row)
                tmp2 = tempfile.NamedTemporaryFile(suffix=".bsa", delete=False)
                tmp2.close()
                try:
                    payload2 = _anim_boxes(hg, outg, bma_path)
                except Exception as exc:
                    os.unlink(tmp2.name)
                    res["getup"] = "refused: anim boxes: %s" % exc
                    return res
                bsa_io.write_bsa(tmp2.name, hg, outg, sentry_data=payload2)
                m.load_animation(tmp2.name)
                g0b = _centroid(m, tmp2.name, 0)
                pair_err = _drift_xy(g0b, death_end_world)
                if pair_err <= TOL:
                    if backup:
                        shutil.copy2(getup_bsa,
                                     getup_bsa.with_suffix(".bsa.bak_pair"))
                    getup_bsa.write_bytes(Path(tmp2.name).read_bytes())
                    res["written"].append(str(getup_bsa))
                    res["getup"] = f"anchored (pair err {pair_err:.3f})"
                else:
                    res["getup"] = f"PAIR MISMATCH kept ({pair_err:.3f})"
                os.unlink(tmp2.name)
            else:
                res["getup"] = "already consistent"
    return res


if __name__ == "__main__":
    import sys as _s
    print(analyze(_s.argv[1], _s.argv[2],
                  _s.argv[3] if len(_s.argv) > 3 else None))
