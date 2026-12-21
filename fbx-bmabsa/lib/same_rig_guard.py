#!/usr/bin/env python3
"""Same-rig guard for the legacy BSA writers (``fbx_to_bsa.py`` / ``glb_to_bsa.py``).

Contract
--------
``the format notes`` — "续（2026-10-20，legacy 同 rig 契约 + 守卫）".

The two legacy writers transplant the source animation's **per-bone LOCAL TRS**
verbatim: no rest-relative term, no retargeting.  That is correct *only* when the
source rest skeleton **is** the BMA rest skeleton — measured spread 1.00000–1.00001
on 8 real same-rig animation pairs.  When it is not, frame 0 already misses the bind
by up to 90 deg / 2.76 game units (``fbx_maria.bma`` vs ``Mutant.bma``).

The engine will not catch this: ``the engine routine`` compares ``BSA_bc`` vs ``BMA_bc`` and
nothing else (``the format notes``), so an equal-bone-count
mismatch renders happily and wrong.  Hence this guard.

Criterion
---------
``the format notes`` — "同 rig 判据：逐骨'局部平移比 + 离群占比'".

For every bone whose parent is a real bone (``parent >= 3``) and whose both lengths
are non-degenerate::

    r_b      = |source frame-0 local translation| / |BMA rest local translation|
    med      = median(r_b)
    bad_frac = share of bones with |r_b/med - 1| > 0.05
    spread   = max(r_b) / min(r_b)          # diagnostic only, never the gate

Same rig ⇒ ``bad_frac`` 0.000 (248-pair corpus); different skeleton ⇒ 0.759–1.000;
nothing in between.  Threshold 0.20.  Uniform scale cancels (median only), so
``--bma-ref-scale`` / ``--auto-scale-factor`` never trip it.

Why not raw ``spread``: a *correct* pair can carry a few divergent helper bones.
Measured on ``a test asset`` vs ``models/ah_free_knight.bma``: 37 of 41
bones sit at exactly 0.7500 (the game scale) while ``box29`` / ``box36`` deviate
12–90%, so raw spread is 9.94 on a pair that is genuinely the same skeleton.
``bad_frac`` there is 0.073 — comfortably inside the limit.

Why not rest rotation difference: it false-positives badly.  On the *correct* pair
``fbx/maria/Taunt.fbx`` vs ``out/glb_test/fbx_maria.bma`` 13 of 61 bones differ by
>1 deg (shoulders 131.5 deg, toes 123.0 deg), because ``FBXBone.bind_matrix`` carries
no PreRotation while the BMA bind does.  Using rotation would require replicating the
PreRotation composition order — i.e. a second copy of the frame-feeding logic.

Pure python on purpose: ``glb_to_bsa.py`` has zero numpy imports and this guard must
not add one.  Only the ``Skeleton2`` section is parsed (names / parents / bind); the
mesh is never read.
"""

import os
import struct
import sys
from typing import Dict, List, Optional, Sequence, Tuple

__all__ = [
    "BAD_FRAC_LIMIT",
    "RATIO_TOLERANCE",
    "MIN_COMPARABLE_BONES",
    "BmaRest",
    "GuardError",
    "read_bma_rest",
    "spread_report",
    "describe",
    "enforce",
]

#: Ratio tolerance: a bone counts as "disagreeing" when its length ratio deviates
#: from the median by more than this fraction.  Same-rig measurement noise is 1e-5
#: (0.001%), so 5% is deliberately generous — it absorbs float32 bind storage.
RATIO_TOLERANCE = 0.05

#: Gate: share of comparable bones that disagree.  Over the 248-pair corpus of
#: equal-bone-count ``models/*.bma`` pairs, 232 same-skeleton pairs measure 0.000 and
#: 16 different-skeleton pairs measure 0.759-1.000 — nothing in between.  A correct
#: GLB pair with a few divergent helper bones measures 0.073, so 0.20 sits ~2.7x above
#: the worst legitimate case and ~3.8x below the best real mismatch.
BAD_FRAC_LIMIT = 0.20

#: Below this many comparable bones the statistic is meaningless (props, 2-bone
#: rigs); the guard reports "undecided" instead of guessing.
MIN_COMPARABLE_BONES = 6

#: Lengths below this (game units) are treated as degenerate and skipped.
_LEN_EPS = 1e-5

#: Lane 0-2 are the three dummy bones; ``parent < 3`` means "root of a real chain".
_FIRST_REAL = 3


class GuardError(ValueError):
    """The BMA could not be read as a skinned skeleton."""


class BmaRest:
    """Rest geometry of a BMA, derived from the Skeleton2 bind matrices."""

    __slots__ = ("path", "names", "parents", "pivot", "rest_lpos")

    def __init__(self, path: str, names: List[str], parents: List[int],
                 pivot: List[Tuple[float, float, float]],
                 rest_lpos: List[Optional[Tuple[float, float, float]]]) -> None:
        self.path = path
        self.names = names
        self.parents = parents
        self.pivot = pivot
        self.rest_lpos = rest_lpos

    def __len__(self) -> int:
        return len(self.names)


def _mat3_inv(m: Sequence[Sequence[float]]) -> Optional[List[List[float]]]:
    """3x3 inverse (row-vector convention); ``None`` when singular."""
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if not (abs(det) > 1e-12):
        return None
    inv = [
        [(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
        [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
        [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det],
    ]
    return inv


def _row_mul_row(r: Sequence[float], m: Sequence[Sequence[float]]) -> List[float]:
    return [r[0] * m[0][k] + r[1] * m[1][k] + r[2] * m[2][k] for k in range(3)]


def read_bma_rest(bma_path: str) -> BmaRest:
    """Read names / parents / rest pivots from a BMA's ``Skeleton2`` section.

    Layout per ``the format notes`` and
    ``the pipeline's own writer``::

        [4] name_len  [L] name  [1] NUL  [4] parent(int32)
        [12] vStart  [12] vEnd  [12] bsCenter  [4] bsRange  [4] bFlags  [64] bind

    The stored ``bind`` is ``inv(rest_world)`` (the BMA format notes), so the rest
    pivot is ``inv(bind)[3][0:3]`` and the engine's parent-relative rest translation
    follows ``engine_rest_matrices`` (``npz_pipeline/native_target.py:251-266``):
    compose only ``parent > 0``, otherwise the local IS the world.
    """
    if not os.path.isfile(bma_path):
        raise GuardError("BMA not found: %s" % bma_path)
    with open(bma_path, "rb") as fh:
        data = fh.read()

    if len(data) < 24:
        raise GuardError("BMA too short to hold a Skeleton2 section: %s" % bma_path)

    try:
        flags = struct.unpack_from("<I", data, 8)[0]
        adaptive = bool(flags & 0x20000000)
        pos = 12 if adaptive else 8
        pos += 4                      # MeshHeader label
        pos += 4                      # Skeleton2 label
        bone_count = struct.unpack_from("<I", data, pos)[0]
        pos += 4

        names: List[str] = []
        parents: List[int] = []
        pivots: List[Tuple[float, float, float]] = []
        rots: List[Optional[List[List[float]]]] = []
        rot_invs: List[Optional[List[List[float]]]] = []
        for _ in range(bone_count):
            name_len = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            name = data[pos:pos + name_len].decode("utf-8", errors="replace")
            pos += name_len
            pos += 1                  # NUL
            parent = struct.unpack_from("<i", data, pos)[0]
            pos += 4
            pos += 12 + 12 + 12 + 4 + 4   # vStart, vEnd, bsCenter, bsRange, bFlags
            bind = struct.unpack_from("<16f", data, pos)
            pos += 64

            rot = ((bind[0], bind[1], bind[2]),
                   (bind[4], bind[5], bind[6]),
                   (bind[8], bind[9], bind[10]))
            trans = (bind[12], bind[13], bind[14])
            rot_inv = _mat3_inv(rot)
            rot_invs.append(rot_inv)
            rots.append([list(rot[0]), list(rot[1]), list(rot[2])])
            if rot_inv is None:
                pivots.append((float("nan"),) * 3)   # singular bind: unusable pivot
            else:
                neg = (-trans[0], -trans[1], -trans[2])
                pivots.append(tuple(_row_mul_row(neg, rot_inv)))  # type: ignore[arg-type]
            names.append(name)
            parents.append(parent)
    except struct.error as exc:
        raise GuardError("truncated Skeleton2 section in %s: %s" % (bma_path, exc))

    rest_lpos: List[Optional[Tuple[float, float, float]]] = []
    for j in range(len(names)):
        p = parents[j]
        pj = pivots[j]
        if any(v != v for v in pj):       # NaN -> singular bind
            rest_lpos.append(None)
            continue
        if p <= 0:
            rest_lpos.append(pj)
            continue
        pp = pivots[p]
        rp = rots[p]
        if any(v != v for v in pp) or rp is None:
            rest_lpos.append(None)
            continue
        d = (pj[0] - pp[0], pj[1] - pp[1], pj[2] - pp[2])
        # local = W_j @ inv(W_p); W = inv(bind) -> Rw_p^-1 == bind_p rotation.
        rest_lpos.append(tuple(_row_mul_row(d, rp)))  # type: ignore[arg-type]

    return BmaRest(bma_path, names, parents, pivots, rest_lpos)


def spread_report(source_lengths: Dict[str, float],
                  rest: BmaRest,
                  bad_frac_limit: float = BAD_FRAC_LIMIT,
                  tolerance: float = RATIO_TOLERANCE,
                  min_bones: int = MIN_COMPARABLE_BONES) -> dict:
    """Compare source frame-0 local translations against the BMA rest.

    ``source_lengths`` maps **BMA bone name** -> |source local translation|
    (already S-conjugated and divided by the game scale; only ratios matter, so any
    uniform scale — ``--bma-ref-scale`` included — cancels out).

    Returns a dict with ``decided`` (False = not enough comparable bones),
    ``n_compared``, ``bad_frac``, ``spread`` (diagnostic), ``median_ratio``,
    ``ok``, ``worst`` and ``reason``.
    """
    index = {name: i for i, name in enumerate(rest.names)}
    ratios: List[Tuple[float, str]] = []
    for name, src_len in source_lengths.items():
        j = index.get(name)
        if j is None or rest.parents[j] < _FIRST_REAL:
            continue
        rel = rest.rest_lpos[j]
        if rel is None or src_len is None:
            continue
        tgt_len = (rel[0] * rel[0] + rel[1] * rel[1] + rel[2] * rel[2]) ** 0.5
        if not (src_len > _LEN_EPS and tgt_len > _LEN_EPS):
            continue
        ratios.append((src_len / tgt_len, name))

    report = {
        "decided": False,
        "ok": True,
        "n_compared": len(ratios),
        "bad_frac": None,
        "spread": None,
        "median_ratio": None,
        "limit": bad_frac_limit,
        "tolerance": tolerance,
        "worst": [],
        "reason": "",
    }
    if len(ratios) < min_bones:
        report["reason"] = (
            "only %d comparable bone(s) (need >= %d)" % (len(ratios), min_bones))
        return report

    ratios.sort()
    values = [r for r, _ in ratios]
    mid = len(values) // 2
    median = (values[mid] if len(values) % 2 else 0.5 * (values[mid - 1] + values[mid]))

    deviations = [(abs(r / median - 1.0), name, r) for r, name in ratios]
    bad = [d for d in deviations if d[0] > tolerance]
    bad.sort(reverse=True)

    report.update({
        "decided": True,
        "ok": (len(bad) / len(ratios)) <= bad_frac_limit,
        "bad_frac": len(bad) / len(ratios),
        "spread": values[-1] / values[0],
        "median_ratio": median,
        "worst": [(d[2], d[1], d[0]) for d in bad[:4]],
    })
    return report


def describe(report: dict, bma_path: str, srclabel: str) -> str:
    """One-line human summary (for ``[info]`` / ``[error]`` lines)."""
    if not report["decided"]:
        return ("same-rig guard SKIPPED for %s vs %s: %s"
                % (srclabel, os.path.basename(bma_path), report["reason"]))
    worst = ", ".join("%s %.4f (%.1f%%)" % (n, r, d * 100.0)
                      for r, n, d in report["worst"]) or "none"
    return ("same-rig guard: %s vs %s — %d bones, ratio median %.4f, "
            "disagreeing %d/%d = %.3f (limit %.2f), raw spread %.4f; worst: %s"
            % (srclabel, os.path.basename(bma_path), report["n_compared"],
               report["median_ratio"], round(report["bad_frac"] * report["n_compared"]),
               report["n_compared"], report["bad_frac"], report["limit"],
               report["spread"], worst))


def enforce(bma_path: str,
            frame0_bones: Sequence[Sequence],
            srclabel: str = "source",
            allow_mismatch: bool = False,
            bad_frac_limit: float = BAD_FRAC_LIMIT) -> bool:
    """Run the guard for one BSA about to be written; return False to abort.

    ``frame0_bones`` is the writer's frame-0 list in **BSA bone order**
    (``[(pos, quat), ...]``, the 3 dummies first), i.e. index ``j`` corresponds to
    ``read_bma_rest(bma_path).names[j]`` — the writers build it by iterating the BMA
    bone list, so no name plumbing is needed.

    Printing policy: pass -> ``[info]``; undecidable (few comparable bones, or a BMA
    the reader cannot parse) -> ``[warn]`` and pass; mismatch -> ``[error]`` and
    return False, unless ``allow_mismatch`` (then ``[warn]`` and pass).
    """
    try:
        rest = read_bma_rest(bma_path)
    except GuardError as exc:
        print("[warn] same-rig guard SKIPPED for %s vs %s: %s"
              % (srclabel, os.path.basename(bma_path), exc))
        return True

    if len(frame0_bones) != len(rest.names):
        print("[warn] same-rig guard SKIPPED for %s vs %s: frame has %d bones but the "
              "BMA has %d" % (srclabel, os.path.basename(bma_path),
                              len(frame0_bones), len(rest.names)))
        return True

    lengths: Dict[str, float] = {}
    for j, bone in enumerate(frame0_bones):
        pos = bone[0]
        lengths[rest.names[j]] = (pos[0] * pos[0] + pos[1] * pos[1]
                                  + pos[2] * pos[2]) ** 0.5

    report = spread_report(lengths, rest, bad_frac_limit=bad_frac_limit)
    message = describe(report, bma_path, srclabel)

    if not report["decided"]:
        print("[warn] " + message)
        return True
    if report["ok"]:
        print("[info] " + message)
        return True
    if allow_mismatch:
        print("[warn] " + message)
        print("[warn] --allow-rig-mismatch: writing anyway. This legacy path does not "
              "retarget, so expect a wrong result unless the two skeletons really do "
              "agree.")
        return True
    print("[error] " + message, file=sys.stderr)
    print("[error] Skeleton mismatch: the source animation and this BMA do not share "
          "one rest skeleton. This legacy path transplants the source locals verbatim "
          "and does NOT retarget, so the clip would be wrong from frame 0. Use "
          "`npz_to_bsa` for an animation authored on another skeleton, or pass "
          "--allow-rig-mismatch if you are certain.", file=sys.stderr)
    return False
