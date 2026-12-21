#!/usr/bin/env python3
"""Tk-free worker for the public BSA locomotion-normalize toolset.

Owns everything the GUI needs that must not live inside a Tk callback:

* :func:`detect_atom_encoding` -- BOM sniff, so a UTF-16 atom is reported as
  an encoding problem instead of degenerating into a fake gate failure;
* :class:`CheckRequest` / :class:`CheckResult` -- the typed request/result pair;
* :func:`apply_spawnscale` -- **must run before** ``normalize_universal``;
  the data-side stride is ``HEX_CELL / main.spawnscale`` and the tool only
  re-derives its constants when told to;
* :func:`run_check` -- the analysis pass: ``normalize_universal(fix=False)``
  plus ``normalize_atom_events(fix=False)``, run on the calling thread (the
  GUI wraps it in its own worker thread).  The opt-in writers live here too
  (``fix_events``/``gen_events``, ``sync_army_uni``, ``conform``), each behind
  its own request flag;
* :func:`measure_family` / :func:`measure_boundaries` -- read-only per-clip
  measurements the universal channel's report does not carry (its report has no
  ``files`` / ``boundaries`` keys), computed from the tool's own helpers so the
  numbers cannot drift from the gates.

**Read-only by default.**  ``run_check`` writes nothing unless an opt-in flag
says so.  The writers are ``fix_events``/``gen_events`` (the atom's @-blocks),
``sync_army_uni`` (the map half), and ``conform`` (the idle-anchored clips,
rewritten in place behind a ``.lnm`` backup).  Every analysis pass still gets
``fix=False`` explicitly.  The universal channel has no ``backup=`` parameter,
so the GUI's own ``backup_paths``/``restore_backups`` pass owns rollback.

**spawnscale contract.**  ``set_spawnscale`` rejects ``s <= 0`` with a
``SystemExit`` (a ``BaseException``, not an ``Exception``), so every entry point
here catches ``BaseException``.  Skipping this step would judge every atom as
if ``main.spawnscale`` were 1.0 -- wrong for 175 of the 228 atoms in
``atoms/`` that carry a non-default value.

Runtime dependencies: Python 3.10 + NumPy.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import time
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import locomotion_normalize as LN  # noqa: E402
try:  # the seam-conform pass; optional module
    import anim_conform as AC  # noqa: E402
except Exception:  # pragma: no cover - a partial tree; reported at use time
    AC = None
try:  # the rig repair engine; optional module
    import bma_rig_repair as RR  # noqa: E402
except Exception:  # pragma: no cover - a partial tree; reported at use time
    RR = None

TOOLSET_DIR = os.path.dirname(os.path.abspath(__file__))

WORKER_VERSION = "bsa_normalize_worker/1"

# Encoding sniff results.
ENC_UTF8 = "utf-8"
ENC_UTF8_BOM = "utf-8-sig"
ENC_UTF16_LE = "utf-16-le"
ENC_UTF16_BE = "utf-16-be"

#: Encodings whose role set the tool cannot parse (upstream reads utf-8).
UNPARSEABLE_ENCODINGS = (ENC_UTF16_LE, ENC_UTF16_BE)

#: Pair tolerance for "respawn f0 == death end": 0.30 is the sanctioned
#: synthesized-pair tolerance.  A reverse-generated pair is strictly more
#: precise -- it lands on exactly 0.0 -- so reversing is the preferred
#: respawn source when the family has no get-up clip of its own.
PAIR_TOL = 0.30


def detect_atom_encoding(path: str) -> str:
    """Sniff the atom's byte-order mark (or absence of one)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        return ENC_UTF8
    if head[:2] == b"\xff\xfe":
        return ENC_UTF16_LE
    if head[:2] == b"\xfe\xff":
        return ENC_UTF16_BE
    if head[:3] == b"\xef\xbb\xbf":
        return ENC_UTF8_BOM
    return ENC_UTF8


@dataclass(frozen=True)
class CheckRequest:
    """One read-only check of one atom file.

    ``model_bma`` is an **optional** override for the death/respawn
    world-space measurement.  When empty the atom's own model declaration is
    used (scalar ``model=`` or the block form ``model { 0=… }``); when the
    referenced BMA is still packed in a ``.kfs`` and has not been extracted,
    point at the extracted copy here.

    ``drop_hold`` previews the death reversal with N frames trimmed off the
    source tail (the corpse hold).  Default 0 = byte-faithful reversal.

    ``fix_events`` makes this the one path that WRITES: the @-block event-frame
    proposals are applied to the atom itself.  Off by default, and the pass
    stays read-only when off.  The repo rule "atom writes go through the CLI"
    binds the AI operator, not this tool (user ruling 2026-10-14).

    ``gen_events`` (2026-10-15, independent of ``fix_events``) also creates the
    @-blocks the atom declares a role for but never gave a `?x` line to -- six
    block names, the same values, three guards.  It shares ``fix_events``'s
    single write, so either flag alone (or both) still writes the atom once.

    ``army_atom`` and ``uni_path`` are the two ALTERNATIVES of the uni channel
    (user ruling 2026-10-15, recorded): an explicit map-half atom
    to sync, or an explicit move_uni to rebuild the combat move from.  They are
    mutually exclusive -- the GUI clears one as soon as the other is filled, and
    a caller that sets both gets a warning and the move_uni wins (the kernel
    resolves the explicit uni first).  Both empty keeps the old behaviour: the
    map half is looked up in the atom's own directory, which is a default and
    not a contract -- heroes wire their map half in hero_<name>.atom and have no
    army_*.atom at all, which is why both boxes exist.

    ``conform`` (2026-10-18) pads every
    idle-anchored clip with a base<->clip ramp so the engine's hard cut no
    longer jumps.  It is a CLIP writer: the clips are rewritten **in place**
    behind a ``.lnm`` backup, which is why the atom's ``role=`` needs no edit.
    It still does **not** touch ``@`` frames, ``attachments frame=`` or
    ``/r:`` -- see the ripple note in the log.
    """

    atom_path: str
    model_bma: str = ""
    drop_hold: int = 0
    fix_events: bool = False
    gen_events: bool = False
    sync_army_uni: bool = False
    army_atom: str = ""
    uni_path: str = ""
    conform: bool = False
    # 2026-12-09: the move/uni LOOP seam (tail -> own frame 0), separate from
    # the idle-anchored conform and independent of generation.
    loop_close: bool = False
    # 2026-12-15: event-frame writes go through atom_cli.py; backup default off
    atom_backup: bool = False
    atom_cli: str = ""

    def __post_init__(self):
        if not self.atom_path:
            raise ValueError("atom_path is required")
        if not os.path.isfile(self.atom_path):
            raise ValueError(f"not a file: {self.atom_path}")
        if self.army_atom and not os.path.isfile(self.army_atom):
            raise ValueError(f"not a file: {self.army_atom}")
        if self.uni_path and not os.path.isfile(self.uni_path):
            raise ValueError(f"not a file: {self.uni_path}")


@dataclass
class CheckResult:
    """Everything the GUI renders.  ``ok`` mirrors the upstream report's."""

    request: CheckRequest
    ok: bool = False
    encoding: str = ENC_UTF8
    encodable: bool = True
    spawnscale: float = 1.0
    stride: float = 0.0
    model: Optional[str] = None
    model_source: str = ""
    roles: Dict[str, object] = field(default_factory=dict)
    gates: List[Tuple[str, bool, str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    content_warnings: List[str] = field(default_factory=list)
    generated: List[str] = field(default_factory=list)
    normalized: List[str] = field(default_factory=list)
    event_frames: Dict[str, object] = field(default_factory=dict)
    conform: Dict[str, object] = field(default_factory=dict)
    root_chain: Dict[str, object] = field(default_factory=dict)
    # True when the rig cannot express the KB root contract at all: the tool
    # refuses to write a lane, and the remedy is a rig repair
    needs_rig_repair: bool = False
    army_uni: Dict[str, object] = field(default_factory=dict)
    army_uni_result: Dict[str, object] = field(default_factory=dict)
    uni_rename_hints: List[dict] = field(default_factory=list)
    # the turn-slot rule: turn-slot evidence, one dict per clip whose performance and
    # slot contract disagree.  The GUI renders this as a message box; it is
    # warn-only and never blocks the run.
    turn_slot: List[dict] = field(default_factory=list)
    family: List[dict] = field(default_factory=list)
    boundaries: List[dict] = field(default_factory=list)
    death_respawn: Dict[str, object] = field(default_factory=dict)
    reverse: Dict[str, object] = field(default_factory=dict)
    log: List[str] = field(default_factory=list)
    error: Optional[str] = None
    elapsed: float = 0.0

    # -- derived counts -------------------------------------------------
    @property
    def n_gates(self) -> int:
        return len(self.gates)

    @property
    def n_fail(self) -> int:
        return sum(1 for _n, ok, _d in self.gates if not ok)

    @property
    def n_ok(self) -> int:
        return self.n_gates - self.n_fail

    def to_dict(self) -> dict:
        """Machine-readable report (the GUI's 'save report JSON' payload)."""
        return {
            "version": WORKER_VERSION,
            "atom": self.request.atom_path,
            "model": self.model,
            "model_source": self.model_source,
            "encoding": self.encoding,
            "encodable": self.encodable,
            "spawnscale": self.spawnscale,
            "stride": self.stride,
            "fix": False,
            "ok": self.ok,
            "elapsed_sec": round(self.elapsed, 3),
            "roles": {k: (list(v) if isinstance(v, list) else v)
                      for k, v in self.roles.items()},
            "gates": [{"name": n, "ok": bool(ok), "detail": d}
                      for n, ok, d in self.gates],
            "warnings": list(self.warnings),
            "content_warnings": list(self.content_warnings),
            "generated": list(self.generated),
            "normalized": list(self.normalized),
            "family": list(self.family),
            "boundaries": list(self.boundaries),
            "death_respawn": dict(self.death_respawn),
            "reverse": dict(self.reverse),
            "event_frames": self.event_frames,
            "conform": dict(self.conform),
            "root_chain": dict(self.root_chain),
            "needs_rig_repair": bool(self.needs_rig_repair),
            "uni_rename_hints": [dict(h) for h in self.uni_rename_hints],
            "turn_slot": [dict(x) for x in self.turn_slot],
            "error": self.error,
        }


def _detail(entry) -> str:
    """Render one of ``anim_conform``'s variable-length report tuples.

    ``conform_atom`` appends ``(role, reason[, numbers...])`` and the arity
    really does differ per branch -- "incompatible-bone-count" adds two counts,
    "already-conforming" adds four numbers -- so a 2-tuple unpack raises
    ValueError on exactly the entries worth reading.
    """
    if not isinstance(entry, (tuple, list)):
        return str(entry)
    return " ".join(str(x) for x in entry[1:])


def _fmt(v) -> str:
    """Format a bone coordinate for the family table."""
    try:
        return f"{float(v):+.3f}"
    except (TypeError, ValueError):
        return "-"


def apply_spawnscale(atom_path: str,
                     warn: Optional[Callable[[str], None]] = None
                     ) -> Tuple[float, float]:
    """Re-derive the tool's stride constants from ``main.spawnscale``.

    Returns ``(spawnscale, effective_stride)``.

    **This must be called before** ``normalize_universal()``: the gates judge
    against the module global ``STRIDE``, which equals ``HEX_CELL`` until
    ``set_spawnscale`` rebinds it.  Reading the atom is the same call the CLI's
    ``--atom`` channel makes; there is deliberately **no manual override** (the
    GUI mirrors the CLI rather than growing a second source of truth).

    Raises:
        BaseException: whatever ``set_spawnscale`` raises for a non-positive or
            non-finite value.  That is a ``SystemExit``, which is *not* an
            ``Exception`` -- callers must catch ``BaseException`` or the worker
            thread dies silently on e.g. ``main.spawnscale=0``.
    """
    s = LN._main_spawnscale(atom_path, warn=warn)
    stride = LN.set_spawnscale(s)
    return s, float(stride)


def measure_family(roles: Dict[str, object]) -> List[dict]:
    """Read-only per-clip summary: frames / bone2 z / bone3 z span / static.

    The universal channel's report carries no ``files`` key, so the GUI needs
    its own measurement pass.  Every number comes from the upstream helpers
    (``_b3z`` / ``_is_static`` / the slot constants) so the table cannot drift
    away from the gates that judge the same clip.
    """
    out: List[dict] = []
    stride_bone = LN.STRIDE_BONE
    walk_bone = LN.WALK_BONE

    def clip_stats(path: str) -> Optional[dict]:
        try:
            hdr, frames = LN._load(path)
        except Exception:
            return None
        if not frames or len(frames[0]) <= walk_bone:
            return None
        try:
            z0 = LN._b3z(frames[0])
            zN = LN._b3z(frames[-1])
            static = LN._is_static(frames)
        except Exception:
            return None
        return {
            "fc": len(frames),
            "bc": hdr.get("bone_count"),
            "b2z": frames[0][stride_bone][0][2],
            "b3z0": z0,
            "b3zN": zN,
            "static": bool(static),
        }

    seen: Dict[str, str] = {}
    for key, value in roles.items():
        paths = value if isinstance(value, list) else [value]
        for path in paths:
            if not path or not isinstance(path, str):
                continue
            if not os.path.isfile(path):
                out.append({"role": key, "path": path, "missing": True})
                continue
            if path in seen:
                out.append({"role": key, "path": path,
                            "duplicate_of": seen[path]})
                continue
            seen[path] = key
            stats = clip_stats(path)
            if stats is None:
                out.append({"role": key, "path": path, "unreadable": True})
                continue
            stats.update({"role": key, "path": path})
            out.append(stats)

    order = {"move": 0, "idle": 1}
    out.sort(key=lambda r: (order.get(r.get("role"), 2), str(r.get("role"))))
    return out


def measure_boundaries(roles: Dict[str, object]) -> List[dict]:
    """Read-only world-root jump across the family boundaries.

    Uses the same ``_world_z`` (bone1+bone2+bone3) definition the gates use,
    so a boundary shown here and the gate that judges it can never disagree.
    """
    order = ["start", "move", "move2", "stop", "lturn", "rturn"]
    loaded: Dict[str, object] = {}
    for key in order:
        value = roles.get(key)
        path = value[0] if isinstance(value, list) and value else value
        if not path or not isinstance(path, str) or not os.path.isfile(path):
            continue
        try:
            loaded[key] = LN._load(path)[1]
        except Exception:
            continue
    if "move" not in loaded:
        return []

    def composed(key: str, idx: int) -> Optional[float]:
        frames = loaded.get(key)
        if not frames:
            return None
        try:
            return LN._world_z(frames[idx])
        except Exception:
            return None

    pairs = [
        ("start->move", "start", -1, "move", 0),
        ("move->stop", "move", -1, "stop", 0),
        ("move loop", "move", -1, "move", 0),
        ("move->lturn", "move", -1, "lturn", 0),
        ("move->rturn", "move", -1, "rturn", 0),
    ]
    out = []
    for name, a, ai, b, bi in pairs:
        ca, cb = composed(a, ai), composed(b, bi)
        if ca is None or cb is None:
            continue
        out.append({"name": name, "jump": cb - ca, "expect": LN.STRIDE})
    return out


def _clip_frame(fi: int, total: int) -> int:
    return max(0, min(int(fi), total - 1))


def measure_death_respawn(model_bma: Optional[str], death_bsa: Optional[str],
                           respawn_bsa: Optional[str],
                           drift_max: float) -> Dict[str, object]:
    """**Read-only** world-space death/respawn measurement.

    Deliberately does NOT call ``death_pair_anchor.analyze()``: that function
    is a writer (it does ``death_bsa.write_bytes`` / ``getup_bsa.write_bytes``
    once the drift exceeds the threshold), so calling it from the check path
    would break the zero-write contract.  Only its ``drift <= threshold``
    early-return path is side-effect free.

    The axis-probing that ``analyze`` uses is only needed to invert a world
    correction back into slot-local space -- *measuring* needs nothing but two
    skinned world centroids.  ``_centroid`` / ``_drift_xy`` are reused from
    ``death_pair_anchor`` so the GUI and the tool cannot drift apart on what
    "world horizontal drift" means.

    Returns a dict; every field may be ``None`` when unavailable.  Never
    raises for a merely-unsupported input -- the caller turns a missing value
    into a warning, never a crash.
    """
    out: Dict[str, object] = {
        "measured": False,
        "death_drift": None,
        "drift_max": float(drift_max),
        "death_ok": None,
        "respawn_offset": None,
        "pair_tol": PAIR_TOL,
        "respawn_ok": None,
        "reverse_exact": None,
        "death_fc": None,
        "respawn_fc": None,
        "note": "",
    }
    if not model_bma or not os.path.isfile(model_bma):
        out["note"] = "no model BMA -- world-space skinning unavailable"
        return out
    if not death_bsa or not os.path.isfile(death_bsa):
        out["note"] = "no death clip wired"
        return out

    try:
        import death_pair_anchor as DPA   # lazy: pulls in bma_model/numpy path
    except Exception as exc:
        out["note"] = f"death_pair_anchor unavailable: {exc}"
        return out
    try:
        import bsa_io as _bsa_io
        import bma_model as _bma_model
    except Exception as exc:
        out["note"] = f"world-space reader unavailable: {exc}"
        return out

    try:
        model = _bma_model.Model(model_bma)
        hdr, frames = _bsa_io.read_bsa(death_bsa)
        nf = len(frames)
        if nf < 2:
            out["note"] = "death clip has fewer than 2 frames"
            return out
        model.load_animation(death_bsa)
        c0 = DPA._centroid(model, death_bsa, 0)
        cN = DPA._centroid(model, death_bsa, nf - 1)
        drift = DPA._drift_xy(c0, cN)
    except Exception as exc:
        out["note"] = f"death clip not skinnable: {exc}"
        return out

    out["measured"] = True
    out["death_drift"] = float(drift)
    out["death_fc"] = int(nf)
    out["death_ok"] = bool(drift <= float(drift_max))

    if not respawn_bsa or not os.path.isfile(respawn_bsa):
        out["note"] = "no respawn clip wired"
        return out
    try:
        _hg, gf = _bsa_io.read_bsa(respawn_bsa)
        model.load_animation(respawn_bsa)
        g0 = DPA._centroid(model, respawn_bsa, 0)
        offset = DPA._drift_xy(g0, cN)
    except Exception as exc:
        out["note"] = f"respawn clip not skinnable: {exc}"
        return out

    out["respawn_fc"] = int(len(gf))
    out["respawn_offset"] = float(offset)
    out["respawn_ok"] = bool(offset <= PAIR_TOL)

    # Reverse-generated respawn (a) satisfies respawn.f0 == death.fN
    # frame-by-frame (measured error 0.0) -- strictly stronger than PAIR_TOL.
    # Reported as detail only: for a synthesized respawn it simply is not
    # expected, so it must not become a hard gate here.
    try:
        if len(gf) >= 1 and nf >= 1 and len(gf[0]) == len(frames[-1]):
            out["reverse_exact"] = bool(
                _frames_identical(gf[0], frames[-1])
                and _frames_identical(gf[-1], frames[0]))
        else:
            out["reverse_exact"] = False
    except Exception:
        out["reverse_exact"] = None
    return out


def _frames_identical(a, b, tol: float = 1e-6) -> bool:
    """Slot-by-slot float equality between two BSA frames."""
    if len(a) != len(b):
        return False
    for (pa, qa), (pb, qb) in zip(a, b):
        if any(abs(float(x) - float(y)) > tol for x, y in zip(pa, pb)):
            return False
        if any(abs(float(x) - float(y)) > tol for x, y in zip(qa, qb)):
            return False
    return True


def measure_reverse(death_bsa: Optional[str], respawn_bsa: Optional[str],
                    drop_hold: int = 0,
                    canon_sign: bool = False) -> Dict[str, object]:
    """**Read-only** verification + preview of the death-reversal route.

    Simulates the reversal in memory via ``bsa_reverse.reverse_frames`` and
    checks the output-side invariants; **never calls ``reverse_bsa``**, which
    writes (``bsa_io.write_bsa``, and overwrites the source when
    ``in_place=True``).

    Reports:
      * ``death``   -- source fc / bc / version / trail presence
      * ``sim``     -- what a reversal would produce: fc, seam identity,
        quaternion norms, NaN/inf, and whether the adjacent-frame negative-dot
        pair count is preserved (reversal cannot change it, since
        dot(a,b) == dot(b,a))
      * ``existing``-- how the currently wired respawn compares against that
        simulation: byte-exact permutation / same-rotation / neither, plus the
        the round-trip identities ``respawn.f0 == death.fN`` and
        ``respawn.fN == death.f0``

    A synthesized (non-reversed) respawn is legitimate, so
    "is it a reversal" is reported, never gated: a synthesized pair within
    tolerance is a legitimate outcome, and dropping tail hold frames makes
    the reversed head land before the source's last frame, which is a
    different -- also legal -- pairing.
    """
    out: Dict[str, object] = {
        "available": False,
        "note": "",
        "drop_hold": int(drop_hold),
        "canon_sign": bool(canon_sign),
        "death": {}, "sim": {}, "existing": {},
        "seam_ok": None, "quat_norm_ok": None, "nan_free": None,
        "neg_pairs_preserved": None, "clean": None,
    }
    if not death_bsa or not os.path.isfile(death_bsa):
        out["note"] = "no death clip wired"
        return out
    try:
        import bsa_reverse as BR
        import bsa_io as _bsa_io
    except Exception as exc:
        out["note"] = f"bsa_reverse unavailable: {exc}"
        return out

    try:
        hdr, frames = _bsa_io.read_bsa(death_bsa)
    except Exception as exc:
        out["note"] = f"death clip unreadable: {exc}"
        return out
    nf = len(frames)
    bc = int(hdr.get("bone_count", 0))
    out["available"] = True
    out["death"] = {
        "fc": nf, "bc": bc,
        "version": f'{hdr.get("version_lo", 0)}.{hdr.get("version_hi", 0)}',
        "trail": BR.read_trail_bytes(death_bsa, hdr) is not None,
        "path": death_bsa,
    }
    if nf == 0:
        out["note"] = "death clip has no frames"
        return out

    try:
        sim = BR.reverse_frames([list(fr) for fr in frames],
                                drop_hold=drop_hold, canon_sign=canon_sign)
    except Exception as exc:
        out["note"] = f"reversal refused: {exc}"
        return out

    base = nf - int(drop_hold)
    seam_ok = all(BR._frame_same_rotation(sim[i], frames[base - 1 - i])
                  for i in range(len(sim)))
    src_stats = BR.quat_stats(frames)
    out_stats = BR.quat_stats(sim)

    nan_free = True
    for fr in sim:
        for _pos, q in fr:
            for v in (*_pos, *q):
                if v != v or v in (float("inf"), float("-inf")):
                    nan_free = False
                    break
    lo, hi = out_stats["norm_range"]
    quat_norm_ok = (not out_stats["bad_norm"])

    neg_ok = (len(out_stats["neg_pairs"]) == len(src_stats["neg_pairs"]))
    if canon_sign:
        neg_ok = len(out_stats["neg_pairs"]) == 0

    out["sim"] = {
        "fc": len(sim),
        "seam_detail": ("byte-identical frame-order permutation"
                        + (f" (source tail {drop_hold} dropped; "
                           f"respawn.f0 == death.f{base - 1}, not death.fN)"
                           if drop_hold else "")),
        "neg_pairs_src": len(src_stats["neg_pairs"]),
        "neg_pairs_out": len(out_stats["neg_pairs"]),
        "worst_adjacent_deg": round(out_stats["worst_deg"], 4),
        "norm_min": None if lo is None else round(lo, 8),
        "norm_max": None if hi is None else round(hi, 8),
        "warnings": _reverse_warnings(src_stats, out_stats, drop_hold,
                                      canon_sign, base),
    }
    out["seam_ok"] = bool(seam_ok)
    out["quat_norm_ok"] = bool(quat_norm_ok)
    out["nan_free"] = bool(nan_free)
    out["neg_pairs_preserved"] = bool(neg_ok)
    out["clean"] = bool(seam_ok and quat_norm_ok and nan_free and neg_ok)

    # ---- compare the wired respawn against the simulation ----------
    ex: Dict[str, object] = {"wired": bool(respawn_bsa
                                           and os.path.isfile(respawn_bsa))}
    out["existing"] = ex
    if not ex["wired"]:
        ex["kind"] = "none"
        return out
    try:
        rhdr, rframes = _bsa_io.read_bsa(respawn_bsa)
    except Exception as exc:
        ex["kind"] = "unreadable"
        ex["note"] = str(exc)
        return out

    ex["fc"] = len(rframes)
    ex["bc"] = int(rhdr.get("bone_count", 0))
    ex["fc_match"] = len(rframes) == len(sim)
    ex["bc_match"] = ex["bc"] == bc
    if ex["fc_match"] and ex["bc_match"]:
        byte_exact = all(BR._slot_bytes(rframes[i]) == BR._slot_bytes(sim[i])
                         for i in range(len(sim)))
        same_rot = all(BR._frame_same_rotation(rframes[i], sim[i])
                       for i in range(len(sim)))
        ex["byte_exact"] = bool(byte_exact)
        ex["same_rotation"] = bool(same_rot)
        ex["kind"] = ("byte-exact reverse" if byte_exact
                      else "same-rotation reverse" if same_rot
                      else "synthesized (not a reverse)")
    else:
        ex["byte_exact"] = False
        ex["same_rotation"] = False
        ex["kind"] = ("frame count differs" if not ex["fc_match"]
                      else "bone count differs")
    # round-trip identities, evaluated against the SOURCE death clip
    ex["rt_f0_eq_deathN"] = _frames_identical(rframes[0], frames[-1])
    ex["rt_fN_eq_death0"] = _frames_identical(rframes[-1], frames[0])
    return out


def _reverse_warnings(src_stats, out_stats, drop_hold, canon_sign, base):
    """Same warning set the writer's report carries, without writing."""
    w = []
    if drop_hold:
        w.append(
            f"corpse hold dropped: respawn.f0 no longer equals death.fN "
            f"(it equals death.f{base - 1}) -- the round trip gets "
            f"a small jump of the size of the dropped hold")
    if src_stats["neg_pairs"] and not canon_sign:
        w.append(f"{len(src_stats['neg_pairs'])} adjacent quaternion pair(s) "
                 f"with dot<0 in source (long-way slerp candidates); "
                 f"reversal keeps them 1:1 -- rerun with --canon-sign to remove")
    if out_stats["bad_norm"]:
        w.append(f"{len(out_stats['bad_norm'])} quaternion(s) with |q|-1 > 1e-3")
    return w


BACKUP_SUFFIX = ".lnm"

#: Reverse output lands at the path the atom's `respawn=` key declares; this
#: suffix names the side file used ONLY when the atom declares no `respawn=`.
#: It is not user-configurable: the old "output suffix" box could never reach
#: the declared address anyway (the suffix is APPENDED to the death stem, so no
#: value turns `cerberus_death` into `cerberus_respawn`).
REVERSE_FALLBACK_SUFFIX = "_respawn"
#: plan/backup item marker: "the reversal writes here"
REVERSE_TAG = "reverse_target"


def _roles_paths(roles: Dict[str, object], key: str) -> Optional[str]:
    """First path for a role key, tolerating the list-valued `move`."""
    v = roles.get(key)
    if isinstance(v, list):
        v = v[0] if v else None
    return v if isinstance(v, str) and v else None


RecipeRefused = LN.RecipeRefused


def _recipe_existing(key: str, frames, move_frames, stop_frames=None,
                     attack_frames=None, rush_no_stop=False,
                     rush_path=None, move_paths=None,
                     idle_frames=None, model=None):
    """Apply the shared role recipe to an existing clip."""
    return LN.unit_recipe_existing(
        key, frames, move_frames, stop_frames=stop_frames,
        attack_frames=attack_frames, rush_no_stop=bool(rush_no_stop),
        rush_path=rush_path, move_paths=move_paths,
        idle_frames=idle_frames, model=model)


def _recipe_create(key: str, move_frames, idle_frames, attack_frames=None,
                   stop_frames=None, model=None, gait_profile=None):
    """Synthesize a clip through the shared role recipe."""
    return LN.unit_recipe_create(
        key, move_frames, idle_frames, attack_frames=attack_frames,
        stop_frames=stop_frames, model=model, gait_profile=gait_profile)


def resolve_uni_channel(atom_path: str, army_atom_path: str = "",
                        uni_path: str = "") -> Dict[str, object]:
    """Resolve the three uni inputs into the kernel's plan + its provenance.

    Shared by the check run and the write plan, so what is reported and what
    the plan will write cannot disagree.

    The army atom and the move_uni are ALTERNATIVES (user ruling 2026-10-15):
    the move_uni wins, exactly like kernel case 1, and `ignored` names the
    input that lost, so the caller can say it out loud instead of dropping it
    in silence.

    There is deliberately NO `direction` key: the kernel's `action` is the
    decision.  Deriving a direction from "which box did the user fill" is what
    made a backfill plan call sync_army_uni() -- which wrote nothing and then
    crashed the log formatting (2026-10-16, bug 1).
    """
    army = why = None
    ignored: List[str] = []
    if uni_path:
        if army_atom_path:
            ignored.append("army_atom")
        # GUI uni channel is the explicit force path: the plan/execute
        # builder below passes force_move=True (drifting uni = body material).
        plan = LN.resolve_uni_backfill(atom_path=atom_path, uni_path=uni_path,
                                       force_move=True)
        tag = "move_uni"
    else:
        if army_atom_path:
            army, why = army_atom_path, "the map-side atom you picked"
        else:
            army, why = LN.find_army_atom(atom_path)
        plan = LN.resolve_uni_backfill(atom_path=atom_path,
                                       army_atom_path=army,
                                       force_move=True)
        tag = "army uni"
    plan["army_atom"] = army
    plan["army_lookup"] = why
    plan["tag"] = tag
    plan["ignored"] = ignored
    return plan


def plan_fix(atom_path: str, fix_existing: bool = True,
             fill_missing: bool = False, uni_plan: Optional[dict] = None,
             uni_engage: bool = True, rebuild_seams: bool = False,
             gen_flight: bool = False, gen_boxes: bool = False,
             align_flight_y: bool = False, allow_idle_move: bool = False,
             rush_no_stop: bool = False,
             ) -> Dict[str, object]:
    """Plan the locomotion-root fix.  **Writes nothing.**"""
    return LN.unit_fix_plan(
        atom_path, fix_existing=fix_existing, fill_missing=fill_missing,
        uni_plan=uni_plan, uni_engage=uni_engage,
        rebuild_seams=rebuild_seams, gen_flight=gen_flight,
        gen_boxes=gen_boxes, align_flight_y=align_flight_y,
        allow_idle_move=allow_idle_move, rush_no_stop=rush_no_stop)


def execute_fix(plan: Dict[str, object],
                on_log: Optional[Callable[[str], None]] = None,
                ) -> Dict[str, object]:
    """Execute a :func:`plan_fix` plan.  The atom file is never touched."""
    def log(msg: str) -> None:
        if on_log is not None:
            try:
                on_log(msg)
            except Exception:
                pass

    rep: Dict[str, object] = {"ok": False, "backups": [], "written": [],
                              "verified": [], "generated": [], "note": ""}
    items = list(plan.get("items") or [])
    if not items:
        rep["note"] = "empty plan"
        return rep
    LN.set_gen_boxes(bool(plan.get("gen_boxes")))
    atom = plan.get("atom")
    if not atom:
        rep["note"] = "plan has no 'atom' -- pass the Fix sub-plan, not the " \
                      "combined one"
        return rep
    try:
        rep["backups"] = backup_paths(items, on_log=log)
    except Exception as exc:
        rep["note"] = f"backup pass failed, nothing written: {exc}"
        return rep
    log("backed up %d file(s) as %s" % (len(rep["backups"]), BACKUP_SUFFIX))

    import bsa_io as _bsa_io
    try:
        _core = LN.apply_unit_fix(plan)
        if _core.get("needs_rig_repair"):
            rep["needs_rig_repair"] = True
            rep["note"] = _core.get("note") or "rig repair required"
            return rep
        if _core.get("error"):
            raise RuntimeError(str(_core["error"]))
        _m = _core.get("model_bma")
        roles = _core.get("roles") or {}
        rep["root_chain"] = _core.get("root_chain")
        rep["root_chain_source"] = _core.get("root_chain_source")
        if rep["root_chain_source"] in ("name", "hierarchy") and _m:
            _chain = rep.get("root_chain") or ()
            if len(_chain) >= 3:
                log("root chain from the RIG (%s): turn/stride/curve = "
                    "b%d/b%d/b%d" % (rep["root_chain_source"],
                                     _chain[0], _chain[1], _chain[2]))
        _written = list(_core.get("_written") or [])
        rep["written"] = _written
        _gen_ok = set()
        for _it in items:
            if (_it.get("action") == "create" or _it.get("from_uni")
                    or _it.get("from_idle") or _it.get("rebuild_seam")):
                _bn = os.path.basename(str(_it.get("path") or ""))
                if _bn:
                    _gen_ok.add(_bn.lower())
        _gen_out = []
        for _x in (_core.get("generated") or []):
            _bn = os.path.basename(str(_x))
            if _bn.lower() in _gen_ok and _bn not in _gen_out:
                _gen_out.append(_bn)
        rep["generated"] = _gen_out
        _by_path = {}
        for _it in items:
            try:
                _by_path[os.path.normcase(os.path.abspath(
                    str(_it["path"])))] = _it
            except Exception:
                pass
        for _p in _written:
            _it = _by_path.get(os.path.normcase(os.path.abspath(str(_p))), {})
            log("%s %s  (%s)" % (_it.get("action", "rewrite"),
                                 os.path.basename(str(_p)),
                                 _it.get("why", "")))
        if _core.get("rush_prepend"):
            _rp = dict(_core["rush_prepend"])
            _npre = int(_rp.get("prepended_frames") or 0)
            if _npre and not _rp.get("event_shift"):
                _rp["event_shift"] = {"rush": _npre}
            rep["rush_prepend"] = _rp
        for _w in (_core.get("warnings") or []):
            if "root baseline" in str(_w):
                rep.setdefault("warnings", [])
                if _w not in rep["warnings"]:
                    rep["warnings"].append(_w)
    except BaseException as exc:
        rep["note"] = "%s: %s" % (type(exc).__name__, exc)
        log("FAILED: %s -- restoring backups" % rep["note"])
        rep["restored"] = restore_backups(rep["backups"])
        log("restored %d file(s)" % len(rep["restored"]))
        if not isinstance(exc, Exception):
            raise
        return rep

    if (plan.get("flight_apply")
            or (plan.get("gen_flight")
                and any(roles.get(_k) for _k in getattr(LN, "FLIGHT", ())))):
        try:
            _fl = LN.apply_flight_family(
                roles, fix=True, gen=bool(plan.get("gen_flight")),
                model=_m, gen_boxes=bool(plan.get("gen_boxes")),
                align_y=bool(plan.get("align_flight_y")))
            if not _fl.get("ok"):
                raise RuntimeError("flight family: %s" % _fl.get("error"))
            rep["written"].extend(_fl.get("written") or [])
            rep.setdefault("generated", [])
            rep["generated"].extend(os.path.basename(x)
                                    for x in (_fl.get("generated") or []))
            for _sk in _fl.get("skipped") or []:
                log("flight: %s" % _sk)
            rep["flight"] = _fl.get("flight")
            log("flight: %d rewritten, %d generated"
                % (len(_fl.get("written") or []),
                   len(_fl.get("generated") or [])))
        except BaseException as exc:
            rep["note"] = "%s: %s" % (type(exc).__name__, exc)
            log("FAILED: %s -- restoring backups" % rep["note"])
            rep["restored"] = restore_backups(rep["backups"])
            log("restored %d file(s)" % len(rep["restored"]))
            if not isinstance(exc, Exception):
                raise
            return rep

    _ir = _core.get("inplace_root") or {}
    rep["inplace_root"] = {
        "ref": _ir.get("ref"),
        "members": dict(_ir.get("members") or {}),
        "shifted": list(_ir.get("shifted") or []),
    }

    _scale_clips: Dict[str, object] = {}
    try:
        for it in items:
            if it.get("flight_target") and not os.path.isfile(it["path"]):
                continue
            h, f = _bsa_io.read_bsa(it["path"])
            if not f:
                raise RuntimeError("read-back of %s produced no frames"
                                   % it["path"])
            rep["verified"].append({"path": it["path"],
                                    "role": it.get("role"),
                                    "fc": int(h["frame_count"]),
                                    "bc": int(h["bone_count"]),
                                    "vlo": int(h.get("version_lo", 0))})
            role = it.get("role") or os.path.basename(it["path"])
            _scale_clips[str(role)] = [list(fr) for fr in f]
    except BaseException as exc:
        rep["note"] = "read-back verification failed: %s" % exc
        rep["restored"] = restore_backups(rep["backups"])
        if not isinstance(exc, Exception):
            raise
        return rep

    _ref, _suspects = LN.scale_guard(_scale_clips)
    rep["scale_ref"] = _ref
    rep["scale_suspect"] = _suspects
    rep.setdefault("warnings", [])
    for _line in LN.scale_guard_warnings(_ref, _suspects):
        rep["warnings"].append(_line)
        log("WARNING %s" % _line)

    if plan.get("root_chain_source") in ("name", "hierarchy") and _m:
        targets = {}
        for _it in items:
            if _it.get("role") and _it.get("path"):
                targets.setdefault(str(_it["role"]), _it["path"])
        try:
            _rgates = LN.root_chain_write_check(
                targets, _m, float(plan.get("stride") or 0.0))
        except Exception as exc:
            _rgates = [("root displacement", False,
                        "%s: %s" % (type(exc).__name__, exc))]
        for _n, _ok, _d in _rgates:
            rep.setdefault("gates", []).append((_n, _ok, _d))
            log(("  OK  " if _ok else "  FAIL") + " " + _n + "  " + _d)

    _seam_members = {}
    for _it in items:
        _rk = _it.get("role")
        if _rk in ("start", "stop") and _rk in _scale_clips:
            _seam_members[_rk] = [_it["path"], None, _scale_clips[_rk]]
    _idle_p = _roles_paths(roles, "idle")
    _idle_frames = None
    if _idle_p and os.path.isfile(_idle_p):
        try:
            _idle_frames = LN._load(_idle_p)[1]
        except Exception:
            _idle_frames = None
    _seam_idle = ([_idle_p, None, _idle_frames]
                  if _idle_p and _idle_frames is not None else None)
    _srep = {"warnings": []}
    LN._attach_idle_seams(_srep, _seam_members, _seam_idle,
                          _srep["warnings"].append)
    rep["idle_seams"] = _srep.get("idle_seams")
    for _w in _srep["warnings"]:
        rep.setdefault("warnings", []).append(_w)
        log("WARNING %s" % _w)

    rep["model_bma"] = _m
    rep["ok"] = not any(not ok for _n, ok, _d in rep.get("gates", []))
    return rep


def sync_rush_events_after_fix(atom_path: str, rush_prepend,
                               *, fix_events: bool = False,
                               gen_events: bool = False,
                               model_bma: Optional[str] = None,
                               backup: bool = False,
                               atom_cli_path: Optional[str] = None
                               ) -> Optional[Dict[str, object]]:
    """Write event frames after ``execute_fix`` prepended stop to rush."""
    rp = rush_prepend or {}
    shift = rp.get("event_shift") or {}
    if not shift:
        return None
    return LN.apply_unit_events(
        atom_path, fix=True, fix_events=bool(fix_events),
        gen_events=bool(gen_events), rush_prepend=rp,
        model_bma=model_bma or None, backup=bool(backup),
        atom_cli_path=atom_cli_path or None)


# ── rig repair -------------------------------------------
def rig_repair_facts(model: Optional[str]) -> Dict[str, object]:
    """Read-only rig facts for the UI; never raises.

    ``needs_repair`` is the engine's own verdict: the model has no
    rootdummy -> dummy01 -> bip01 chain at 1/2/3, or more than one bone hangs
    under the scene root.  The two failure modes have one consequence -- the
    tool cannot express the root contract -- which is what the check reports as
    ``needs_rig_repair`` and what the option remedies.

    ``declared_cov`` is the share of skinned vertices the DECLARED lanes 1/2/3
    carry, i.e. the number the three-tier policy turns on, so the note can say
    what was measured instead of just "broken".
    """
    out: Dict[str, object] = {"readable": False, "needs_repair": False}
    if not model or RR is None:
        return out
    try:
        info = RR.inspect(model)
    except Exception as exc:
        out["reason"] = "%s: %s" % (type(exc).__name__, exc)
        return out
    out.update({"readable": True, "n": int(info["n"]),
                "scene_kids": [int(i) for i in info["scene_kids"]],
                "chain_ok": bool(info["chain_ok"]),
                "needs_repair": bool(info["needs_repair"]),
                "blockers": [str(b) for b in info["blockers"]]})
    try:
        out["declared_cov"] = (LN.lane_report(model) or {}).get("declared_cov")
    except Exception:
        pass
    return out


def plan_rig_repair(atom_path: str) -> Dict[str, object]:
    """Plan the rig repair of one unit.  **Writes nothing.**

.  Targets: the MODEL plus every clip of the unit -- clip
    tracks are per bone, so a model with three more bones and clips still at the
    old count makes the engine read bone i from someone else's track, which is
    worse than not repairing at all.

    Deliberately SEPARATE from plan_fix: every lane
    measurement in the family pass is taken in the CURRENT bone numbering, and
    the repair shifts every index >= 1 by three, so a family plan computed
    before the repair describes a different rig.  The UI says so and asks for a
    fresh check and Fix afterwards.

    Everything is verified before a byte is written: the skeleton section must
    round-trip, the palette slots must keep pointing at the same bone, only the
    expected bytes outside the skeleton section may move, the chain must land on
    1/2/3, and every clip's re-track must be FK-neutral with its local
    transforms moved over verbatim.
    """
    out: Dict[str, object] = {"ok": False, "note": "", "note_i18n": None,
                              "items": [], "refused": [], "atom": atom_path,
                              "rig": {}, "clips": [], "clip_absent": [],
                              "clip_other": [], "warnings": [], "plan": {}}
    if RR is None:
        out["note"] = "the rig repair engine is not present in this tree"
        return out
    try:
        model, _roles = LN._roles_from_atom(atom_path)
    except Exception as exc:
        out["note"] = "cannot read atom: %s" % exc
        return out
    if not model or not os.path.isfile(model):
        out["note"] = "the atom declares no readable model"
        return out
    try:
        info = RR.inspect(model)
    except Exception as exc:
        out["note"] = ("cannot read the model: %s: %s"
                       % (type(exc).__name__, exc))
        return out
    out["rig"] = rig_repair_facts(model)
    if info["blockers"]:
        out["note"] = "rig repair refused: %s" % "; ".join(info["blockers"])
        return out
    if not info["needs_repair"]:
        out["note"] = ("no rig repair needed: the chain is at 1/2/3 and the "
                       "scene root has one child")
        out["note_i18n"] = {"key": "plan_refuse_rig_unneeded"}
        return out

    plan = RR.plan_repair(info)
    try:
        rt = RR.verify_roundtrip(model)
    except Exception as exc:
        out["note"] = "skeleton round-trip check failed: %s" % exc
        return out
    if not rt.get("ok"):
        out["note"] = ("the skeleton section does not round-trip (the "
                       "serializer and this file disagree); refusing")
        return out
    try:
        _new_bytes, brep = RR.repair_bytes(model, plan, info["names"])
    except Exception as exc:
        out["note"] = ("the rig repair could not be built: %s: %s"
                       % (type(exc).__name__, exc))
        return out
    for _key in ("outside_only_expected", "chain_at_1_2_3"):
        if not brep.get(_key):
            out["note"] = ("rig repair verification failed (%s); refusing"
                           % _key)
            return out
    if brep.get("skin_mismatch"):
        out["note"] = ("rig repair verification failed: %d palette slot(s) "
                       "would point at another bone" % brep["skin_mismatch"])
        return out

    cs = RR.clip_set(model, atom_path, old_n=int(info["n"]))
    try:
        par_before = [int(p) for p in info["par"]]
        par_after = [int(b["parent"]) for b in
                     RR._new_skeleton(RR.read_bms(model)["skeleton"], plan)]
    except Exception as exc:
        out["note"] = ("cannot rebuild the parent map: %s: %s"
                       % (type(exc).__name__, exc))
        return out

    items = [{"role": "model", "path": model, "action": "rewrite",
              "exists": True, "rig": True,
              "why": ("rig: insert %s, re-parent %d top-level branch(es), "
                      "%d -> %d bones" % ("/".join(RR.CHAIN_NAMES),
                                          len(plan["reparent"]),
                                          plan["old_n"], plan["new_n"]))}]
    for p in cs["all"]:
        if not os.path.isfile(p):
            out["clip_absent"].append(os.path.basename(p))
            continue
        try:
            built = RR.build_clip(p, plan, par_before, par_after)
        except Exception as exc:
            out["note"] = ("%s: cannot re-track the clip: %s: %s"
                           % (os.path.basename(p), type(exc).__name__, exc))
            return out
        if not built.get("ready"):
            continue                       # already at the new track count
        if built.get("fk_ok") is False or built.get("locals_ok") is False:
            out["note"] = ("%s: the re-track is not FK-neutral (worst %g at "
                           "bone %s); refusing"
                           % (os.path.basename(p), built.get("worst", 0.0),
                              built.get("worst_bone")))
            return out
        old_tracks = (len(built["frames_old"][0])
                      if built.get("frames_old") else 0)
        items.append({"role": "clip", "path": p, "action": "rewrite",
                      "exists": True, "rig": True,
                      "why": ("rig: re-track %d -> %d bones (%d frame(s), "
                              "verbatim)"
                              % (old_tracks, int(built["bone_count"]),
                                 int(built["frames"])))})
        out["clips"].append(os.path.basename(p))
    out["clip_other"] = [os.path.basename(p) for p in cs["others"]]
    if not cs["all"]:
        out["warnings"].append(
            "no clip of this unit was found: only the model will be rewritten")
    for _p in cs["others"]:
        out["warnings"].append(
            "not touched (another model's clip in the same directory): %s"
            % os.path.basename(_p))

    out["plan"] = {"insert": bool(plan["insert"]),
                   "old_n": int(plan["old_n"]), "new_n": int(plan["new_n"]),
                   "reparent": [int(i) for i in plan["reparent"]],
                   "insert_at": [int(i) for i in plan["insert_at"]]}
    out["items"] = items
    out["ok"] = True
    return out


def execute_rig_repair(plan: Dict[str, object],
                       on_log: Optional[Callable[[str], None]] = None
                       ) -> Dict[str, object]:
    """Execute a :func:`plan_rig_repair` plan behind the tool's .lnm backups.

    The plan is never trusted for STATE (same rule the root chain follows):
    the model and every clip are re-inspected, re-planned and re-verified here,
    then written, then read back -- the model for a single lane chain whose
    coverage is 100%, every clip for its track count and FK neutrality.  Any
    failure puts the whole .lnm set back, so a half-applied rig is not a state
    this tool can leave behind.
    """
    def log(msg: str) -> None:
        if on_log is not None:
            try:
                on_log(msg)
            except Exception:
                pass

    rep: Dict[str, object] = {"ok": False, "backups": [], "written": [],
                              "verified": [], "restored": [], "note": ""}
    items = list(plan.get("items") or [])
    atom = plan.get("atom")
    if RR is None:
        rep["note"] = "the rig repair engine is not present in this tree"
        return rep
    if not items:
        rep["note"] = "empty plan"
        return rep
    if not atom:
        rep["note"] = "plan has no 'atom' -- pass the rig sub-plan"
        return rep
    try:
        rep["backups"] = backup_paths(items, on_log=log)
    except Exception as exc:
        rep["note"] = "backup pass failed, nothing written: %s" % exc
        return rep
    log("backed up %d file(s) as %s" % (len(rep["backups"]), BACKUP_SUFFIX))

    import bsa_io as _bsa_io
    try:
        fresh = plan_rig_repair(atom)
        if not fresh.get("ok"):
            raise RuntimeError(fresh.get("note")
                               or "the repair can no longer be planned")
        model, _roles = LN._roles_from_atom(atom)
        info = RR.inspect(model)
        rp = RR.plan_repair(info)
        new_bytes, _brep = RR.repair_bytes(model, rp, info["names"])
        cs = RR.clip_set(model, atom, old_n=int(info["n"]))
        par_before = [int(p) for p in info["par"]]
        par_after = [int(b["parent"]) for b in
                     RR._new_skeleton(RR.read_bms(model)["skeleton"], rp)]
        built = []
        for p in cs["all"]:
            if not os.path.isfile(p):
                continue
            b = RR.build_clip(p, rp, par_before, par_after)
            if b.get("ready"):
                built.append(b)
        log("rig repair: %d -> %d bones, %d top-level branch(es) re-parented, "
            "%d clip(s) to re-track"
            % (rp["old_n"], rp["new_n"], len(rp["reparent"]), len(built)))
        with open(model, "wb") as f:
            f.write(new_bytes)
        rep["written"].append(model)
        for b in built:
            RR.write_clip(b["path"], b)
            rep["written"].append(b["path"])

        info2 = RR.inspect(model)
        if not info2["chain_ok"] or [int(i) for i in info2["scene_kids"]] != [1]:
            raise RuntimeError("read-back: the model on disk has no single "
                               "lane chain under the scene root")
        cov = RR.chain_coverage(model)
        if cov.get("ok") is not True:
            raise RuntimeError("read-back: the lane carries %s of the skinned "
                               "vertices" % (cov.get("coverage"),))
        log("read-back: chain at 1/2/3, lane coverage %.4f" % cov["coverage"])
        for b in built:
            h2, f2 = _bsa_io.read_bsa(b["path"])
            if int(h2["bone_count"]) != int(rp["new_n"]):
                raise RuntimeError("%s: %s tracks on disk, expected %d"
                                   % (os.path.basename(b["path"]),
                                      h2["bone_count"], rp["new_n"]))
            ok2, w2, _wb = RR.fk_ok(b["frames_old"], f2, par_before, par_after,
                                    b["perm"])
            lp2, _lw = RR.locals_preserved(b["frames_old"], f2, b["perm"],
                                           b.get("inserted", []))
            if not ok2 or not lp2:
                raise RuntimeError("%s: read-back is not FK-neutral (worst %g)"
                                   % (os.path.basename(b["path"]), w2))
            rep["verified"].append({"path": b["path"],
                                    "fc": int(h2["frame_count"]),
                                    "bc": int(h2["bone_count"])})
        log("verified %d file(s) on disk" % len(rep["verified"]))
    except BaseException as exc:
        rep["note"] = "%s: %s" % (type(exc).__name__, exc)
        log("FAILED: %s -- restoring every backup" % rep["note"])
        rep["restored"] = restore_backups(rep["backups"])
        log("restored %d file(s)" % len(rep["restored"]))
        if not isinstance(exc, Exception):
            raise
        return rep
    rep["ok"] = True
    return rep


def plan_write(atom_path: str, model_bma: str = "", do_anchor: bool = False,
               do_reverse: bool = False, drop_hold: int = 0,
               canon_sign: bool = False) -> Dict[str, object]:
    """Build the write plan.  **Writes nothing.**

    The plan is plain data so the GUI can render it before the user decides.
    Ordering rule 7a: the death/respawn anchor correction runs
    *before* the reversal, otherwise ``respawn.f0`` is decoupled from the new
    death end.

    The reversal's target is **the path the atom's ``respawn=`` key declares**,
    the same rule the Fix channel follows -- the engine fetches the clip by key
    name, so any other address is referenced by nothing.  Only when the atom
    declares no ``respawn=`` does it fall back to the ``_respawn`` side file,
    and the item says so.

    Returns ``{"ok", "note", "items": [{"path", "action", "why", "exists"}],
    "refused": [{"path", "reason"}]}`` where ``action`` is ``rewrite`` or
    ``create``.  ``refused`` carries work the plan deliberately does NOT do
    (e.g. a reversal that would overwrite an existing respawn), rendered as its
    own row so the user is never left guessing why nothing was written.
    """
    out: Dict[str, object] = {"ok": False, "note": "", "items": [],
                              "refused": [],
                              "atom": atom_path, "do_anchor": bool(do_anchor),
                              "do_reverse": bool(do_reverse),
                              "model_bma": model_bma,
                              "drop_hold": int(drop_hold),
                              "canon_sign": bool(canon_sign)}
    if not (do_anchor or do_reverse):
        out["note"] = "nothing selected"
        return out
    try:
        atom_model, roles = LN._roles_from_atom(atom_path)
    except Exception as exc:
        out["note"] = f"cannot read atom: {exc}"
        return out

    # spawnscale must be applied before ANY spawnscale-derived constant is
    # read -- including LN.DEATH_DRIFT_MAX, which the anchor threshold uses.
    # Without this the module default 0.815 applies even for spawnscale=1.05,
    # judging the corpse anchor 5% too loosely on a fresh process.
    try:
        ss, _stride = apply_spawnscale(atom_path)
        out["spawnscale"] = float(ss)
    except SystemExit as exc:
        out["note"] = f"main.spawnscale is unusable: {exc}"
        return out
    except BaseException as exc:
        out["note"] = f"spawnscale pass failed: {exc}"
        return out

    # Same resolution order as run_check: an explicit override only replaces
    # variant 0 (the primary model); a role /m:N (N > 0) still selects its
    # own variant from the atom's model table.
    resolved_model = LN.resolve_role_model(
        atom_path, "death", default_model=atom_model,
        override=model_bma or None)
    _primary_model = model_bma or atom_model or ""
    _override_used = bool(model_bma) and bool(resolved_model) and (
        os.path.normcase(resolved_model) == os.path.normcase(model_bma))
    _variant_used = bool(resolved_model) and bool(_primary_model) and (
        os.path.normcase(resolved_model) != os.path.normcase(_primary_model))
    if _variant_used:
        log_note = "death/respawn model variant taken from the role /m:N"
    elif _override_used and not atom_model:
        log_note = "using the model override"
    elif _override_used:
        log_note = "using the model override (atom declares one too)"
    elif resolved_model:
        log_note = "model taken from the atom"
    else:
        log_note = "atom declares no model"
    out["model_bma"] = resolved_model
    out["model_source"] = ("override" if _override_used
                           else "atom" if atom_model else "none")
    out["model_note"] = log_note

    death = _roles_paths(roles, "death")
    respawn = _roles_paths(roles, "respawn")
    items: List[dict] = []
    # "respawn= IS the death clip" is the state this channel exists to fix --
    # not a second plan entry for the same path (anchor + reverse together
    # used to trip the duplicate guard, 2026-12-13 audit).
    _same_as_death = bool(respawn) and LN._same_file(str(respawn),
                                                    str(death))

    if do_anchor:
        if not resolved_model or not os.path.isfile(resolved_model):
            out["note"] = ("anchor needs a model BMA on disk to measure world "
                           "space: the atom declares none (or it lives in a "
                           ".kfs) -- set the override field")
            return out
        if not death or not os.path.isfile(death):
            out["note"] = "anchor needs a wired death clip"
            return out
        items.append({
            "path": death, "action": "rewrite", "exists": True,
            "why": "cancel the death clip's horizontal drift so the corpse "
                   "stays inside its cell (rule 7)",
        })
        if respawn and not _same_as_death and os.path.isfile(respawn):
            items.append({
                "path": respawn, "action": "rewrite", "exists": True,
                "why": "shift the respawn start onto the corrected death end "
                       "-- must run AFTER the death rewrite (a)",
            })

    if do_reverse:
        if not death or not os.path.isfile(death):
            out["note"] = "reversal needs a wired death clip"
            return out
        # Target address = what the atom declares.  The engine fetches the
        # respawn clip BY KEY NAME, so a clip written under any other name is
        # loaded by nothing.  Measured 2026-10-15 over the in-repo atoms: of
        # the 225 that declare respawn=, ZERO reference a *_reversed.bsa, and 4
        # declare a name no death-stem rule could derive (valkyrie_resurect.bsa,
        # skald_resurect.bsa, lava_golem_appearance.bsa).
        tail_note = (", %d tail frames dropped" % drop_hold) if drop_hold else ""
        sign_note = " + canon-sign" if canon_sign else ""
        # 2026-12-13: "respawn= is the death clip itself" is not a hand-made
        # respawn -- it is the broken state this channel exists to fix (the
        # engine plays the death forward).  Treat it as MISSING; every OTHER
        # existing file is still never overwritten (user ruling 2026-10-15).
        if respawn and not _same_as_death and os.path.isfile(respawn):
            # USER RULING 2026-10-15: an existing respawn is NEVER overwritten.
            # The file is live (the engine loads it under the "respawn" key) and
            # may well be hand-made, so the reversal skips it -- reported as a
            # visible `refused` row, because a silent skip is the same defect
            # class as the suffix naming this replaced: the user would not know
            # why nothing was written.
            reason = ("the atom's respawn= already points at an existing file "
                      "(%s); the reversal is SKIPPED so a hand-made respawn is "
                      "not overwritten -- delete that file, or clear the atom's "
                      "respawn=, to let the reversal fill it"
                      % os.path.basename(respawn))
            out["refused"].append({
                "path": respawn, "reason": reason,
                "reason_i18n": {"key": "plan_refuse_respawn_exists",
                                "params": {"name": os.path.basename(respawn)}}})
            out["reverse_skipped"] = respawn
            out["note"] = "reversal skipped: %s" % reason
        elif respawn and not _same_as_death:
            dst = respawn
            why = ("reversal of %s -> the path the atom's respawn= declares "
                   "(%s) (fc preserved%s)%s"
                   " -- the source death clip is NOT modified"
                   % (os.path.basename(death), os.path.basename(dst),
                      tail_note, sign_note))
            items.append({"path": dst, "action": "create", "exists": False,
                          "why": why, REVERSE_TAG: True})
            out["reverse_target"] = dst
        else:
            stem, ext = os.path.splitext(death)
            dst = "%s%s%s" % (stem, REVERSE_FALLBACK_SUFFIX, ext)
            if _same_as_death:
                why = ("reversal of %s -> a side file: the atom's respawn= "
                       "points at the DEATH clip itself (the death played "
                       "forward), so that address cannot be written -- point "
                       "respawn= at this file (fc preserved%s)%s"
                       " -- the source death clip is NOT modified"
                       % (os.path.basename(death), tail_note, sign_note))
            else:
                why = ("reversal of %s -> a side file: the atom declares NO "
                       "respawn=, so nothing references this name -- wire it by "
                       "hand if you want it used (fc preserved%s)%s"
                       " -- the source death clip is NOT modified"
                       % (os.path.basename(death), tail_note, sign_note))
            items.append({
                "path": dst,
                "action": "rewrite" if os.path.isfile(dst) else "create",
                "exists": os.path.isfile(dst),
                "why": why,
                REVERSE_TAG: True,
            })
            out["reverse_target"] = dst

    # One target, one backup: the anchor's respawn item and the reversal can no
    # longer collide (the reversal skips an existing respawn and otherwise
    # creates one), so a duplicate here is an internal defect, not a plan.
    seen: Dict[str, str] = {}
    for it in items:
        k = os.path.normcase(it["path"])
        if k in seen:
            out["note"] = ("internal: two plan entries target %s"
                           % it["path"])
            out["ok"] = False
            return out
        seen[k] = it["action"]

    out["items"] = items
    out["ok"] = bool(items)
    return out


def backup_paths(items: Sequence[dict],
                 on_log: Optional[Callable[[str], None]] = None
                 ) -> List[dict]:
    """Record every target for the backup pass; returns a list of dicts.

    Each entry is ``{"path", "bak", "existed"}``.  Dicts, not tuples: a
    positional 2/3-tuple already cost two unpacking bugs, and the third field
    (did the file exist before this pass?) is exactly what rollback needs.

    Never silently skips: an unreadable/missing source raises, so a partial
    backup cannot be mistaken for a complete one.

    Two rules that together make re-running the tool harmless and rollback
    exact:

    * an **existing** ``.lnm`` is never overwritten -- the only copy worth
      rolling back to is the state before the FIRST tool write, and clobbering
      it with already-fixed bytes would turn rollback into a no-op while
      destroying the user's pristine original;
    * a target that does **not** exist yet is still recorded, with
      ``existed=False``.  A ``create`` and a later failure would otherwise
      leave a half-applied file with no ``.lnm`` at all, and the next pass
      would take the ``rewrite`` branch instead of ``create``.
    """
    def say(msg: str) -> None:
        if on_log is not None:
            try:
                on_log(msg)
            except Exception:
                pass

    made = []
    for it in items:
        path = it["path"]
        bak = path + BACKUP_SUFFIX
        existed = os.path.isfile(path)
        made.append({"path": path, "bak": bak, "existed": existed})
        if not existed:
            say("no backup needed (file absent): %s" % os.path.basename(path))
            continue
        if os.path.exists(bak):
            say("backup already exists, kept: %s" % os.path.basename(bak))
            continue
        shutil.copy2(path, bak)
        say("backup %s" % os.path.basename(bak))
    return made


def restore_backups(backups: Sequence[object]) -> List[str]:
    """Undo a pass: copy each ``.lnm`` back, and delete files this pass created.

    A recorded ``existed=False`` target means the file did not exist before
    the pass, so the faithful rollback is to remove it -- not to leave a
    stray clip behind.  Legacy positional tuples are accepted too.
    """
    restored = []
    for entry in backups:
        if isinstance(entry, dict):
            path, bak = entry["path"], entry["bak"]
            existed = bool(entry.get("existed"))
        else:
            path, bak = entry[0], entry[1]
            existed = entry[2] if len(entry) > 2 else os.path.isfile(path)
        if existed:
            if os.path.isfile(bak):
                shutil.copy2(bak, path)
                restored.append(path)
        else:
            if os.path.isfile(path):
                try:
                    os.remove(path)
                    restored.append(path)
                except OSError:
                    pass
    return restored


def execute_write(plan: Dict[str, object], do_anchor: bool = False,
                  do_reverse: bool = False,
                  drop_hold: int = 0, canon_sign: bool = False,
                  on_log: Optional[Callable[[str], None]] = None,
                  ) -> Dict[str, object]:
    """Execute a plan produced by :func:`plan_write`.

    Order: backup everything -> anchor (in place) -> reversal (in place at the
    atom's declared ``respawn=`` path, or the ``_respawn`` side file when the
    atom declares none) -> read back each target.  On any failure the backups
    are put back and the error is reported; the caller never continues on a
    half-applied state.
    """
    def log(msg: str) -> None:
        if on_log is not None:
            try:
                on_log(msg)
            except Exception:
                pass

    rep: Dict[str, object] = {"ok": False, "backups": [], "written": [],
                              "verified": [], "generated": [], "note": ""}
    items = list(plan.get("items") or [])
    if not items:
        # A plan whose only entry was refused (e.g. the reversal skipped
        # because the atom's respawn= already exists) is not a malformed
        # argument -- report the reason instead of a bare "empty plan".
        ref = list(plan.get("refused") or [])
        rep["refused"] = ref
        rep["note"] = (str(plan.get("note") or "every plan entry was refused")
                       if ref else "empty plan")
        return rep

    try:
        rep["backups"] = backup_paths(items, on_log=log)
    except Exception as exc:
        rep["note"] = f"backup pass failed, nothing written: {exc}"
        return rep
    log(f"backed up {len(rep['backups'])} file(s) as {BACKUP_SUFFIX}")

    try:
        # the anchor threshold is read live from LN.DEATH_DRIFT_MAX below, so
        # the spawnscale of THIS atom must already be applied -- never assume
        # plan_write ran first in this process
        try:
            apply_spawnscale(plan.get("atom"))
        except BaseException as _ss:
            log(f"spawnscale pass failed: {_ss}")
        if do_anchor:
            import death_pair_anchor as DPA
            atom = plan.get("atom")
            _model, roles = LN._roles_from_atom(atom)
            death = _roles_paths(roles, "death")
            respawn = _roles_paths(roles, "respawn")
            # threshold is spawnscale-adjusted upstream; read it live
            res = DPA.analyze(plan.get("model_bma") or "", death, respawn,
                              threshold=LN.DEATH_DRIFT_MAX, backup=False)
            rep["anchor"] = {k: v for k, v in res.items()}
            log(f"anchor: drift {res.get('drift')} -> {res.get('drift_after')}"
                f" ({res.get('reason')})")
            if not res.get("anchored") and res.get("reason") != "within KB range":
                rep["note"] = f"anchor did not apply: {res.get('reason')}"
                raise RuntimeError(rep["note"])
            # Only what analyze() actually committed: a refused getup box
            # leaves the pair half-done and must not be reported as written.
            for p in (res.get("written") or []):
                if p and os.path.isfile(p) and p not in rep["written"]:
                    rep["written"].append(p)

        if do_reverse:
            # Read the address off the plan's tag, not from an
            # `action=="create"` search: a search found nothing whenever the
            # target was not a create (the fallback side file on a re-run), and
            # reported "reversal target missing" on a perfectly good plan.
            dst = next((i["path"] for i in items if i.get(REVERSE_TAG)), None)
            if dst is None:
                # plan_write SKIPPED the reversal -- an existing respawn is
                # never overwritten (user ruling 2026-10-15).  A recorded skip
                # is a decision; an unrecorded one is a broken plan.
                skipped = plan.get("reverse_skipped")
                if not skipped:
                    raise RuntimeError("reversal target missing")
                log("reverse: skipped -- the atom's respawn= already points at "
                    "an existing file (%s); not overwriting it"
                    % os.path.basename(str(skipped)))
                rep["reverse_skipped"] = skipped
            else:
                import bsa_reverse as BR
                _model2, roles2 = LN._roles_from_atom(plan.get("atom"))
                _model2 = plan.get("model_bma") or _model2
                death2 = _roles_paths(roles2, "death")
                if not death2:
                    raise RuntimeError("reversal has no death source")
                r = BR.reverse_bsa(death2, dst, drop_hold=drop_hold,
                                   canon_sign=canon_sign, verify=True,
                                   model=_model2)
                rep["reverse"] = {k: v for k, v in r.items()
                                  if k not in ("src", "dst")}
                rep["reverse_target"] = dst
                rep["written"].append(dst)
                rep["generated"].append(os.path.basename(dst))
                log(f"reverse: wrote {dst} ({r.get('frame_count')} frames, "
                    f"{r.get('bytes_written')} bytes, "
                    f"verified={r.get('verified')})")
    except BaseException as exc:
        # BaseException, not Exception: set_spawnscale raises SystemExit and
        # skipping restore_backups would leave a half-anchored pair
        rep["note"] = f"{type(exc).__name__}: {exc}"
        log(f"FAILED: {rep['note']} -- restoring backups")
        restored = restore_backups(rep["backups"])
        rep["restored"] = restored
        log(f"restored {len(restored)} file(s) from {BACKUP_SUFFIX}")
        return rep

    # ---- read-back verification of the created / reversed targets -----
    try:
        import bsa_io as _bsa_io
        for it in items:
            # `create` targets always; the reversal's target too, which is a
            # `rewrite` whenever the atom's declared respawn already existed
            # (Q) and used to be skipped entirely here.
            if it["action"] != "create" and not it.get(REVERSE_TAG):
                continue
            if not os.path.isfile(it["path"]):
                # a create that produced no file MUST fail: counting it as
                # verified hides a half-applied pass
                rep["note"] = (f"read-back of {it['path']}: file absent after "
                               "the write")
                raise RuntimeError(rep["note"])
            h, f = _bsa_io.read_bsa(it["path"])
            if not f:
                rep["note"] = f"read-back of {it['path']} produced no frames"
                raise RuntimeError(rep["note"])
            rep["verified"].append({"path": it["path"],
                                    "fc": int(h["frame_count"]),
                                    "bc": int(h["bone_count"]),
                                    "version_packed": int(h["version_packed"])})
            log(f"verified {os.path.basename(it['path'])}: "
                f"fc={h['frame_count']} bc={h['bone_count']}")
    except BaseException as exc:
        rep["note"] = f"read-back verification failed: {exc}"
        restored = restore_backups(rep["backups"])
        rep["restored"] = restored
        return rep

    rep["ok"] = True
    return rep


def run_check(req: CheckRequest,
              on_log: Optional[Callable[[str], None]] = None) -> CheckResult:
    """Run the **read-only** check.  Never writes a file."""
    started = time.time()
    res = CheckResult(request=req)
    # Set when a requested write refuses (e.g. a NEW v2.2 clip with no readable
    # model): the later write passes in this run (conform rewrites clips in
    # place, the event pass writes the atom) must not run.
    _write_refused = False
    lines: List[str] = res.log

    def log(msg: str) -> None:
        lines.append(msg)
        if on_log is not None:
            try:
                on_log(msg)
            except Exception:
                pass

    def finish(error: Optional[str] = None) -> CheckResult:
        res.error = error
        res.elapsed = time.time() - started
        return res

    # -- 1. encoding sniff (before anything parses the file) -----------
    res.encoding = detect_atom_encoding(req.atom_path)
    log(f"encoding: {res.encoding}")
    if res.encoding in UNPARSEABLE_ENCODINGS:
        res.encodable = False
        res.ok = False
        log("refusing to parse: this tool reads atoms as UTF-8 and the file "
            "carries a UTF-16 BOM (engine support for UTF-16 atoms is not "
            "established by hard evidence -- see the boundary contract above")
        return finish(f"unparseable atom encoding: {res.encoding}")

    # -- 2. spawnscale -> effective stride (MUST precede step 3) -------
    #     Gates judge against the module global STRIDE, which equals
    #     HEX_CELL until set_spawnscale() rebinds it.  set_spawnscale()
    #     rejects s <= 0 with SystemExit (a BaseException), so catch that.
    ss_warnings: List[str] = []
    try:
        ss, stride = apply_spawnscale(req.atom_path, warn=ss_warnings.append)
    except SystemExit as exc:
        log(f"spawnscale rejected: {exc}")
        return finish(f"main.spawnscale is unusable: "
                      f"{exc or 'rejected by set_spawnscale'}")
    except BaseException as exc:  # pragma: no cover - defensive
        log(f"spawnscale pass failed: {type(exc).__name__}: {exc}")
        return finish(f"spawnscale pass failed: {exc}")
    res.spawnscale = ss
    res.stride = stride
    res.warnings.extend(ss_warnings)
    for w in ss_warnings:
        log(f"  [warn] {w}")
    log(f"main.spawnscale={ss:g} -> effective stride {stride:.5f} "
        f"(HEX_CELL {LN.HEX_CELL})")
    if abs(ss - 1.0) > 1e-9:
        log(f"note: this unit's data must carry {stride:.4f} per straight "
            f"boundary, not {LN.HEX_CELL} ; "
            f"uncompensated residual would be {LN.HEX_CELL * (ss - 1.0):+.4f}")

    # -- 3. roles from the atom's own keys -----------------------------
    try:
        model, roles = LN._roles_from_atom(req.atom_path)
    except Exception as exc:  # unreadable / malformed
        return finish(f"cannot read atom: {exc}")
    res.model = model
    res.roles = roles
    log(f"model: {model or '-'}")
    log("roles: " + (", ".join(sorted(roles)) or "(none)"))

    # -- 3b. root chain --------------------------------
    # Same ordering rule as spawnscale: every lane measurement below
    # (normalize_universal, measure_family, measure_boundaries) reads the
    # module globals, so they are bound before any of them runs.  A refusal is
    # REPORTED rather than fatal here -- Check mode still has everything else
    # to say, and Fix mode refuses on its own.
    #
    # Three tiers by how much of the MODEL the lane carries.  The measure is
    # skinned-vertex coverage, never bone count: a 136-bone
    # branch can cover 88% of the skeleton and still leave an 11.9% limb
    # standing.  >=90% says nothing; 50-90% is written as before but the
    # shortfall is reported; <50% is refused and the remedy is a rig repair,
    # which is what `needs_rig_repair` tells the UI to offer.
    try:
        _chain, _csrc = LN.set_root_chain_for_model(model)
    except Exception as exc:
        _chain, _csrc = None, "%s: %s" % (type(exc).__name__, exc)
    try:
        _lrep = LN.lane_report(model) if model else None
    except Exception:
        _lrep = None
    _dec = (_lrep or {}).get("declared_cov")
    _res = None
    if _chain:
        try:
            _res = LN.lane_mesh_coverage(model, _chain)
        except Exception:
            _res = None
    if _lrep:
        res.root_chain = dict(_lrep)
    if _chain is None:
        res.needs_rig_repair = True
        log("root chain UNRESOLVED: the declared lane b1/b2/b3 moves "
            + ("%.1f%%" % (100 * _dec) if _dec is not None
               else "an unknown share")
            + " of the skinned vertices")
        log("  -> the root-chain rewrite is REFUSED ")
        log("  -> %s" % _csrc)
        log("  -> remedy: REPAIR THE RIG (rootdummy -> dummy01 -> bip01 with "
            "the body attached under the third dummy), then re-run")
        res.warnings.append("rig repair required: %s" % _csrc)
    else:
        _c = _res if _res is not None else _dec
        res.root_chain["source"] = _csrc
        res.root_chain["coverage"] = _c
        if tuple(_chain) != (1, 2, 3):
            log("root chain from the RIG (%s): turn/stride/curve = "
                "b%d/b%d/b%d, NOT the declared 1/2/3 "
                % (_csrc, _chain[0], _chain[1], _chain[2]))
            res.warnings.append(
                "root chain resolved from the rig (%s): b%d/b%d/b%d carries "
                "%.1f%% of the skinned vertices"
                % (_csrc, _chain[0], _chain[1], _chain[2],
                   100 * (_c if _c is not None else 0.0)))
        elif _csrc == "unverifiable":
            log("root chain unverified (model not readable); the declared "
                "1/2/3 lanes are used")
        if _c is not None:
            log("lane: b%d/b%d/b%d carries %.1f%% of the skinned vertices "
                "(source: %s)"
                % (_chain[0], _chain[1], _chain[2], 100 * _c, _csrc))
            if _c < 0.9:
                _miss = 100.0 * (1.0 - _c)
                log("  [warn] %.1f%% of the model is NOT under the lane chain: "
                    "that part will not follow the clip's root motion "
                    "(a rig repair would fix it)" % _miss)
                res.warnings.append(
                    "lane carries only %.1f%% of the skinned vertices -- %.1f%% "
                    "of the model will not follow the clip's root motion "
                    "" % (100 * _c, _miss))

    # An explicit model override only affects the death/respawn world-space
    # measurement; every other gate is model-independent.
    model_for_dr = LN.resolve_role_model(
        req.atom_path, "death", default_model=model,
        override=req.model_bma or None)
    _primary_model = req.model_bma or model or ""
    _override_used = bool(req.model_bma) and bool(model_for_dr) and (
        os.path.normcase(model_for_dr) == os.path.normcase(req.model_bma))
    _variant_used = bool(model_for_dr) and bool(_primary_model) and (
        os.path.normcase(model_for_dr) != os.path.normcase(_primary_model))
    if _variant_used:
        res.model_source = "atom"
        log(f"death/respawn model variant from role /m:N: "
            f"{os.path.basename(model_for_dr)}")
    elif _override_used:
        res.model_source = "override"
        log(f"model override for death/respawn measurement: {model_for_dr}")
    elif model:
        res.model_source = "atom"

    # -- 3. universal pass, strictly read-only -------------------------
    #     fix=False: no rescale, no synth, no write_bsa (upstream
    #     _finalize() is a no-op in this mode).
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            rep = LN.normalize_universal(roles, fix=False)
    except SystemExit as exc:
        return finish(f"normalizer refused: {exc}")
    except BaseException as exc:
        return finish(f"check failed: {type(exc).__name__}: {exc}")

    res.ok = bool(rep.get("ok"))
    res.gates = [tuple(g) for g in rep.get("gates", [])]
    # append, do not assign: step 2 may already have added spawnscale warnings
    res.warnings.extend(rep.get("warnings", []))
    res.turn_slot = [dict(x) for x in (rep.get("turn_slot") or [])]
    res.content_warnings = list(rep.get("content_warnings", []))
    res.generated = list(rep.get("generated", []))
    res.normalized = list(rep.get("normalized", []))
    log(f"gates: {res.n_gates} ({res.n_fail} FAIL)")
    for name, ok, detail in res.gates:
        if not ok:
            log(f"  FAIL {name}  {detail}")
    for w in res.warnings:
        log(f"  [warn] {w}")

    # -- 3b. a `move` that is really a uni: rename hint  ----
    #     A declared `move=` target that exists but nets zero world travel is
    #     the drift-free map variant under a combat move name.  Only the
    #     COMBAT half gets the hint: an `army`/`hero` atom is SUPPOSED to wire
    #     its move= to that variant (166/166 army atoms measured), so hinting
    #     there would be noise.  The tool renames nothing and edits no atom --
    #     and the hint must come BEFORE the re-run, because while the address
    #     is occupied the kernel's case 1 ignores any move_uni you pick.
    try:
        cls = LN.atom_class(req.atom_path)
        if cls not in ("army", "hero"):
            for p in rep.get("zero_travel_moves", []):
                base = os.path.basename(p)
                to = (base[:-len("_move.bsa")] + "_move_uni.bsa"
                      if base.lower().endswith("_move.bsa") else "")
                res.uni_rename_hints.append(
                    {"move": p, "suggested": to, "class": cls})
                log("suspected uni wired as move: %s%s"
                    % (base, (" -> rename it to %s" % to) if to else
                       " (rename it to the _move_uni convention)"))
            if res.uni_rename_hints:
                log("nothing renamed and no atom edited -- rename it yourself, "
                    "then re-run (the address must be free for the rebuild)")
    except Exception as exc:
        log("uni rename hint skipped: %s: %s" % (type(exc).__name__, exc))

    # -- 4. read-only per-clip / boundary measurements -----------------
    try:
        res.family = measure_family(roles)
        res.boundaries = measure_boundaries(roles)
    except Exception as exc:
        log(f"measurement pass skipped: {exc}")

    # -- 4b. uni channel: army-atom sync / move_uni backfill (read-only -----
    #     unless req.sync_army_uni).  THREE inputs and the
    #     last two are ALTERNATIVES (user ruling 2026-10-15):
    #       move_uni picked  -> rebuild the combat move= address from it
    #       army atom picked -> sync that map half (create / de-drift)
    #       neither          -> the map half is looked up in the atom's own
    #                           directory, as a DEFAULT only: the `army_*` name
    #                           is a convention, not the contract (heroes put
    #                           their map half in hero_<name>.atom and ship no
    #                           army_*.atom at all -- measured on
    #                           sessions/red_sands/atoms/demon/amelie/).
    #     Opt-in, Fix-mode only, same shape as the event-frame write.
    #
    #     2026-10-16 (bug 1): the DIRECTION is
    #     the kernel's `action` and nothing else.  This block used to derive it
    #     from which box the user filled; filling the army box on a plan whose
    #     action is `backfill` therefore called sync_army_uni(), which returns
    #     "action=backfill, nothing to sync" and writes NOTHING -- and the log
    #     line then formatted a None path into a TypeError that was swallowed
    #     as "uni channel skipped".  Measured on general_amelie.atom.
    try:
        plan = resolve_uni_channel(req.atom_path, req.army_atom, req.uni_path)
        res.army_uni = plan
        tag = plan["tag"]
        act = plan.get("action")
        if plan.get("ignored"):
            log("note: the army atom is ignored -- the army atom and the "
                "move_uni are alternatives; the move_uni wins")
        # Not a black box: whichever map half was used is named, with its
        # provenance -- "I did not pick one" must still show what got picked.
        if plan.get("army_atom"):
            log("army atom: %s (%s)" % (plan["army_atom"], plan["army_lookup"]))
        elif not req.uni_path:
            log("army atom: %s" % plan["army_lookup"])
        target = (plan.get("atom_move") if act == "backfill"
                  else plan.get("army_move"))
        if not plan.get("ok"):
            log("%s: refused -- %s" % (tag, plan["error"]))
        elif act == "none":
            log("%s: %s" % (tag, plan.get("note", "nothing to do")))
        else:
            what = plan.get("mode") or ("rebuild" if act == "backfill"
                                        else "sync")
            log("%s: %s %s" % (tag, what, os.path.basename(target or "?")))
            if req.sync_army_uni:
                if act == "backfill":
                    got = LN.backfill_from_uni(plan, backup=True, model=model,
                                                 force_move=True)
                else:
                    got = LN.sync_army_uni(plan, backup=True, model=model)
                res.army_uni_result = got
                if not got.get("ok"):
                    log("  %s FAILED: %s" % (tag, got.get("error")))
                    res.warnings.append("%s: %s" % (tag, got.get("error")))
                    # A requested write that refused (e.g. a NEW v2.2 clip with
                    # no readable model) is a FAILED run, not a warning -- and
                    # it stops the later write passes below (conform rewrites
                    # clips in place, the event pass writes the atom).
                    res.ok = False
                    _write_refused = True
                elif act == "backfill":
                    log("  rebuilt %s: net %+.6f over %d frame(s)"
                        % (os.path.basename(got.get("move") or "?"),
                           got.get("net") or 0.0, got.get("fc") or 0))
                else:
                    log("  army uni: %s %s (world span %s -> %s)"
                        % (got.get("mode"),
                           os.path.basename(got.get("written") or "?"),
                           ("%.6f" % got["span_before"])
                           if got.get("span_before") is not None else "new",
                           ("%.6f" % got["span_after"])
                           if got.get("span_after") is not None else "?"))
    except Exception as exc:
        log("uni channel skipped: %s: %s" % (type(exc).__name__, exc))

    # -- 4c. seam conform: idle-anchored clips -> base pose  --
    #     ORDER MATTERS TWICE (2026-10-18):
    #       * it sits AFTER 4b, because the gait/uni passes translate EVERY
    #         frame of a clip uniformly (`_shift` adds one dz to each frame's
    #         walk-bone z).  Run after the conform, such a pass would push the
    #         already-exact head/tail frames off the anchor pose and silently
    #         recreate the position seam;
    #       * it sits BEFORE 5, because normalize_atom_events DERIVES the
    #         attack/cast/special/rush strike frame from the wired clip
    #         (strike_frame(): argmax of the strike bone's FK forward position,
    #         clamped to that clip's nf).  Reading the CONFORMED clip makes
    #         the +n_head shift come out right by itself.
    #     The clips are rewritten IN PLACE behind a .lnm backup (user ruling
    #     2026-10-18), so the atom's `role=` needs no edit at all.
    conform_nhead: Dict[str, int] = {}
    if req.conform and _write_refused:
        log("conform skipped: a requested write was refused earlier in this run")
        res.warnings.append("conform skipped: an earlier write was refused")
    elif req.conform:
        if AC is None:
            log("conform skipped: the anim_conform module is not importable")
            res.warnings.append("conform: anim_conform module not importable")
        else:
            try:
                crep = AC.conform_atom(
                    req.atom_path,
                    os.path.dirname(os.path.abspath(req.atom_path)),
                    verbose=False, in_place=True)
                res.conform = crep
                done = list(crep.get("conformed") or [])
                log("conform: %d clip(s) rewritten in place, %d skipped, "
                    "%d warning(s), %d error(s)"
                    % (len(done), len(crep.get("skipped") or []),
                       len(crep.get("warnings") or []),
                       len(crep.get("errors") or [])))
                for c in done:
                    role = str(c.get("role"))
                    conform_nhead[role] = int(c.get("n_head") or 0)
                    ntot = int(c.get("n_total") or 0)
                    nramp = int(c.get("n") or 0)
                    log("  %-10s %-42s +%d head/tail  N=%d  frames %d->%d  "
                        "seam rot %.1e/%.1e pos %.1e/%.1e  %s  backup=%s"
                        % (role, c.get("out"), conform_nhead[role], nramp,
                           ntot - 2 * nramp, ntot,
                           float(c.get("seam_in") or 0.0),
                           float(c.get("seam_out") or 0.0),
                           float(c.get("seam_in_pos") or 0.0),
                           float(c.get("seam_out_pos") or 0.0),
                           "OK" if c.get("verified") else "VIOLATION",
                           c.get("backup") or "-"))
                for entry in (crep.get("skipped") or []):
                    log("  skip %-10s %s" % (entry[0], _detail(entry)))
                for entry in (crep.get("warnings") or []):
                    log("  [warn] %s: %s" % (entry[0], _detail(entry)))
                    res.warnings.append("conform %s: %s"
                                        % (entry[0], _detail(entry)))
                for entry in (crep.get("errors") or []):
                    log("  [error] %s: %s" % (entry[0], _detail(entry)))
                    res.warnings.append("conform %s: %s"
                                        % (entry[0], _detail(entry)))
                if done:
                    # B2's self-verification is only useful if it reaches the
                    # gate list: a produced clip that missed the tolerance must
                    # not look like a log-only remark.
                    bad = [c for c in done if not c.get("verified")]
                    res.gates.append((
                        "conform seams", not bad,
                        "%d clip(s) rewritten in place, %d at the noise floor, "
                        "%d VIOLATION(s)%s"
                        % (len(done), len(done) - len(bad), len(bad),
                           (": " + ", ".join(str(c.get("role")) for c in bad))
                           if bad else "")))
                    log("  originals are <clip>.bsa.lnm and an existing .lnm is "
                        "NEVER clobbered, so a rerun keeps the pristine one")
                    log("  NOT re-fitted: attachments frame=A/B and "
                        "any /r:START:END on the roles above still need "
                        "+n_head by hand")
            except Exception as exc:
                log("conform skipped: %s: %s" % (type(exc).__name__, exc))
                res.warnings.append("conform: %s: %s"
                                    % (type(exc).__name__, exc))

    # -- 4d. move/uni LOOP-seam close (2026-12-09) ---------------------
    #     Separate from the idle-anchored conform above: this closes the LOOP
    #     seam (tail -> the clip's own frame 0) of move/move_uni, and it is
    #     NOT gated on generation -- a SOURCE clip is closed too.
    if getattr(req, "loop_close", False) and _write_refused:
        log("loop-close skipped: a requested write was refused earlier in this run")
        res.warnings.append("loop-close skipped: an earlier write was refused")
    elif getattr(req, "loop_close", False):
        try:
            lrep = LN.loop_close_atom(req.atom_path, roles=("move",))
            res.conform["loop_close"] = lrep
            log("loop-close(move): %d closed, %d skipped"
                % (len(lrep.get("closed") or []),
                   len(lrep.get("skipped") or [])))
            for _role, _before in (lrep.get("seam_before") or {}).items():
                log("  %-10s seam %.2f -> %.2f deg"
                    % (_role, _before, lrep.get("seam_after", {}).get(_role, 0.0)))
            for _s in (lrep.get("skipped") or []):
                log("  skip %s" % _s)
            for _w in (lrep.get("warnings") or []):
                log("  [warn] %s" % _w)
                res.warnings.append("loop-close: %s" % _w)
            if getattr(req, "army_atom", ""):
                try:
                    urep = LN.loop_close_atom(req.army_atom, roles=("move",))
                    res.conform["loop_close_uni"] = urep
                    log("loop-close(army move): %d closed, %d skipped"
                        % (len(urep.get("closed") or []),
                           len(urep.get("skipped") or [])))
                except Exception as exc:
                    res.warnings.append("loop-close(army): %s" % exc)
        except Exception as exc:
            log("loop-close skipped: %s: %s" % (type(exc).__name__, exc))
            res.warnings.append("loop-close: %s" % (type(exc).__name__, exc))

    # -- 5. @-block event frames --------------------------------------
    #     Two independent jobs, ONE write: req.fix_events rewrites the `?x`
    #     lines that exist, req.gen_events inserts the blocks that are missing
    #     altogether.  Not routed through AtomEditor.Cli on purpose -- the
    #     frame number IS the key (`18.0?x`), so changing it is rm+add, which
    #     also reorders lines inside the block.
    #
    #     2026-10-16: the pass is always
    #     COMPUTED -- gen_events=True is pure, it returns the plan and writes
    #     nothing -- and only the WRITE is gated, by fix_create.  Piping the
    #     option through as the compute flag is what made Check mode report
    #     0 rows for the 391 corpus atoms this pass has something to say about,
    #     contradicting "the display is not gated by the option" and "a
    #     refused role must be visible".
    try:
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            ev = LN.normalize_atom_events(req.atom_path,
                                          fix=bool(req.fix_events)
                                          and not _write_refused,
                                          model_bma=model,
                                          gen_events=True,
                                          fix_create=bool(req.gen_events)
                                          and not _write_refused,
                                          backup=bool(req.atom_backup),
                                          atom_cli_path=(req.atom_cli or None))
        res.event_frames = ev
        rewritten = ev.get("rewritten", [])
        created = ev.get("created", [])
        skipped = ev.get("skipped", [])
        log("event frames: %d %s" % (len(rewritten),
                                     "WRITTEN" if req.fix_events
                                     else "proposal(s)"))
        for blk, old, new in rewritten:
            log("  @%s  %s -> %s" % (blk, old, new))
        if created:
            # Never let a written block and a merely proposed one look alike.
            log("  %d new event line(s) %s:" % (
                len(created), "WRITTEN" if ev.get("wrote_created")
                else "(proposal -- tick the missing-block option to write)"))
            for blk, frame in created:
                log("    @%s  ?x=%.1f" % (blk, float(frame)))
        if skipped:
            log("  %d role(s) skipped by the guards:" % len(skipped))
            for blk, reason in skipped:
                log("    @%s  %s" % (blk, reason))
    except Exception as exc:
        log(f"event-frame pass skipped: {exc}")

    # -- 5b. conform ripple on the CONSTANT-frame blocks  ----
    #     Step 5 is content-derived for attack/cast/special/rush, so it
    #     self-corrects on a conformed clip.  @damage/@death are NOT: the pass
    #     uses REACTION_FRAME = 2.0, a corpus constant that stays 2.0 no matter
    #     how many frames the conform prepended.  Print the value the atom now
    #     needs instead of letting a conformed reaction clip fire n_head frames
    #     early -- and say it loudest when the pass just WROTE the constant.
    if conform_nhead:
        for blk in ("damage", "death"):
            nh = conform_nhead.get(blk)
            if not nh:
                continue
            want = LN.REACTION_FRAME + nh
            wrote = (" (step 5 just set it back to the constant)"
                     if (req.fix_events or req.gen_events) else "")
            log("  @%s: REACTION_FRAME=%.1f does not follow the conform -- the "
                "atom needs %.1f (= %.1f + %d)%s"
                % (blk, LN.REACTION_FRAME, want, LN.REACTION_FRAME, nh, wrote))
            res.warnings.append(
                "conform: @%s must be %.1f (REACTION_FRAME %.1f + %d conformed "
                "frames), not the constant %.1f "
                % (blk, want, LN.REACTION_FRAME, nh, LN.REACTION_FRAME))

    # -- 6. death/respawn world-space gates (read-only) ----------------
    # rule 7 / rule 9.  NOT death_pair_anchor.analyze() --
    #     that is a writer (see measure_death_respawn).
    _first_path = lambda v: (v[0] if isinstance(v, list) and v else v)
    dr = measure_death_respawn(model_for_dr, _first_path(roles.get("death")),
                              _first_path(roles.get("respawn")),
                              LN.DEATH_DRIFT_MAX)
    res.death_respawn = dr
    if dr.get("measured"):
        drift = float(dr["death_drift"])
        dmax = float(dr["drift_max"])
        res.gates.append((
            "death in cell", bool(dr["death_ok"]),
            f"drift {drift:.4f} (fc={dr['death_fc']}) max {dmax:.4f} "
            f"-- corpse must stay inside its cell "
            f"(rule 7; max = 0.815/spawnscale)"))
        log(f"  {'OK  ' if dr['death_ok'] else 'FAIL'} death in cell"
            f"  drift {drift:.4f} max {dmax:.4f}")
        if dr.get("respawn_offset") is None:
            if dr.get("note"):
                log(f"  respawn f0 == death end: SKIPPED ({dr['note']})")
        else:
            off = float(dr["respawn_offset"])
            rev = dr.get("reverse_exact")
            extra = ""
            if rev is True:
                extra = "  [frame-exact reverse of death]"
            elif rev is False:
                extra = "  [synthesized, not a frame-exact reverse]"
            res.gates.append((
                "respawn f0 == death end", bool(dr["respawn_ok"]),
                f"offset {off:.4f} (fc={dr.get('respawn_fc')}) "
                f"tol {PAIR_TOL:.2f} -- the pair is designed as a round "
                f"trip{extra}"))
            log(f"  {'OK  ' if dr['respawn_ok'] else 'FAIL'} "
                f"respawn f0 == death end  offset {off:.4f} "
                f"tol {PAIR_TOL:.2f}{extra}")
    elif dr.get("note"):
        log(f"death/respawn gates skipped: {dr['note']}")
        res.warnings.append(f"death/respawn gates skipped: {dr['note']}")

    # -- 7. reversal preview (read-only; never calls reverse_bsa) -------
    rv = measure_reverse(_first_path(roles.get("death")),
                         _first_path(roles.get("respawn")),
                         drop_hold=req.drop_hold)
    res.reverse = rv
    if rv.get("available"):
        d = rv.get("death", {})
        s = rv.get("sim", {})
        res.gates.append((
            "death reversible", bool(rv.get("clean")),
            f"seam {'ok' if rv.get('seam_ok') else 'BROKEN'}, quat norm "
            f"{'ok' if rv.get('quat_norm_ok') else 'BAD'}, NaN/inf "
            f"{'none' if rv.get('nan_free') else 'PRESENT'}, negative-dot "
            f"pairs {s.get('neg_pairs_src')}->{s.get('neg_pairs_out')} "
            f"-- simulating a reversal of {d.get('fc')} frames yields "
            f"{s.get('fc')} (a); writing it is a P2 action"))
        log(f"  {'OK  ' if rv.get('clean') else 'FAIL'} death reversible"
            f"  fc {d.get('fc')} -> {s.get('fc')}  seam="
            f"{rv.get('seam_ok')}  negdot {s.get('neg_pairs_src')}"
            f"->{s.get('neg_pairs_out')}")
        for w in (s.get("warnings") or []):
            log(f"  [warn] {w}")
            res.warnings.append(f"reverse: {w}")
        ex = rv.get("existing", {})
        log(f"  wired respawn: {ex.get('kind', '-')}"
            + (f" (fc={ex.get('fc')}, bc={ex.get('bc')})" if ex.get("fc")
               else ""))
        if ex.get("wired"):
            log(f"  round trip: f0==death.fN {ex.get('rt_f0_eq_deathN')}  "
                f"fN==death.f0 {ex.get('rt_fN_eq_death0')}"
                "   (informational: a synthesized pair is legitimate)")
    elif rv.get("note"):
        log(f"reverse preview skipped: {rv['note']}")

    res.ok = all(ok for _n, ok, _d in res.gates)

    # leave the module global at the neutral default for the next run
    try:
        LN.set_spawnscale(1.0)
    except BaseException:  # pragma: no cover - 1.0 is always valid
        pass

    return finish()


if __name__ == "__main__":  # headless smoke
    if len(sys.argv) < 2:
        print("usage: python gui_normalize_worker.py <file.atom>")
        raise SystemExit(2)
    r = run_check(CheckRequest(atom_path=os.path.abspath(sys.argv[1])))
    for line in r.log:
        print(line)
    raise SystemExit(0 if (r.ok or r.error) else 1)