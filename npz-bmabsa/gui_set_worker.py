#!/usr/bin/env python3
"""Set-level worker + typed-result protocol for the public NPZ toolset (M4).

This module is deliberately **Tk-free** so the whole set-level flow can be
driven and tested headlessly.  It owns:

* :class:`SetRequest` -- the immutable request (one versioned request record is
  written into the run directory as ``gui_request.json``);
* :class:`SetRunResult` -- the **typed** result parsed from the service's
  ``manifest.json``.  A process exit of ``0`` is never treated as semantic
  success: only a full three-axis (machine / visual / game) ``passed`` manifest
  is a completed port;
* :func:`run_set` -- one worker **process** for the whole clip set (a single
  local ``port_bsa_set.py`` subprocess, not one subprocess per clip), with live
  UTF-8 log streaming, structured events and cancellation;
* :func:`export_reference_npz` -- the one-time "source model (native .bma) +
  reference BSA -> reference NPZ" export that lets the user pick a native model
  instead of a pre-exported NPZ;
* :func:`build_preview` / :func:`numeric_skin_probe` -- bounded report/preview
  access.  No 3D rendering: a numeric probe over the published output using the
  toolset's own NumPy reader layer, and the stored worst-frame/worst-region
  numbers.  Visual review is always reported as its own axis and is never
  faked.

Encoding: the child is started with ``-X utf8`` and ``PYTHONIOENCODING=utf-8``
and its output is decoded as UTF-8, so Chinese logs are readable (the previous
"decode the child's GBK as UTF-8 with errors='replace'" defect).

Contract: M4 and the format notes.  Runtime dependencies: Python + NumPy (+ the toolset's local
copy of the reviewed ``npz_pipeline`` runtime).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

__all__ = [
    "TOOLSET_DIR", "SET_CLI", "EXPORT_CLI", "PUBLIC_MANIFEST",
    "REPORT_VERSION", "PIPELINE_VERSION", "VALIDATE_VERSION",
    "STATE_PASSED", "STATE_FAILED", "STATE_NEEDS_REVIEW", "STATE_CANCELLED",
    "STATE_NOT_RUN", "AXES", "DECLARABLE_STATES", "SIZE_POLICIES", "UP_AXES",
    "EXIT_CODES",
    "SetRequestError", "SetRequest", "ClipSummary", "SetRunResult",
    "PreviewSummary", "SetEvent",
    "default_run_id", "unique_run_dir",
    "export_reference_npz", "run_set", "load_result",
    "build_preview", "numeric_skin_probe", "toolset_versions",
]

TOOLSET_DIR = os.path.dirname(os.path.abspath(__file__))
SET_CLI = os.path.join(TOOLSET_DIR, "port_bsa_set.py")
EXPORT_CLI = os.path.join(TOOLSET_DIR, "bma_bsa_to_npz.py")
PUBLIC_MANIFEST = os.path.join(TOOLSET_DIR, "PUBLIC_RUNTIME_MANIFEST.json")

# --- wire constants (mirrored from the versioned manifest, not re-derived) ----
REPORT_VERSION = "npz_pipeline.report/1"
PIPELINE_VERSION = "npz_pipeline/3"
VALIDATE_VERSION = "npz_pipeline.validate/2"

STATE_PASSED = "passed"
STATE_FAILED = "failed"
STATE_NEEDS_REVIEW = "needs_review"
STATE_CANCELLED = "cancelled"
STATE_NOT_RUN = "not_run"
AXES = ("machine", "visual", "game")
# What a human may *declare* (machine is derived from the clips, never declared).
DECLARABLE_STATES = (STATE_NOT_RUN, STATE_PASSED, STATE_FAILED, STATE_NEEDS_REVIEW)

SIZE_POLICIES = ("preserve", "match-source")
UP_AXES = ("auto", "x", "y", "z")

EXIT_CODES = {
    STATE_PASSED: 0, STATE_FAILED: 1, STATE_NEEDS_REVIEW: 2,
    STATE_NOT_RUN: 3, STATE_CANCELLED: 1,
}

TARGET_EXTS = (".bma", ".fbx", ".glb")

_CLIP_LINE = re.compile(r"^\[(passed|failed|needs_review|cancelled|not_run|resume)\] "
                        r"(\S+):\s*(.*)$")
_STATE_LINE = re.compile(r"^\[state\]\s+overall=(\S+)")
_ERROR_LINE = re.compile(r"^\[(?:error|warn)\]\s*(.*)$")


class SetRequestError(ValueError):
    """The request cannot be run; the message names the exact condition."""


# --- request -----------------------------------------------------------------

@dataclass
class SetRequest:
    """Everything one set-level Start needs (resolved before conversion)."""

    target: str = ""
    out_dir: str = ""
    run_id: str = ""
    # Source: a pre-exported reference NPZ, or a native BMA + one of its BSAs.
    source_reference: str = ""
    source_bma: str = ""
    source_bsa: str = ""
    # Clip selection: a folder or an explicit list.
    clips_dir: str = ""
    clip_files: List[str] = field(default_factory=list)
    clip_glob: str = "*.npz"
    # Reviewed size policy (D1) and motion/unit settings.
    size_policy: str = "preserve"
    rest_scale: Optional[float] = None
    out_bma: str = ""
    game_scale: float = 75.0
    up_axis: str = "auto"
    # Optional overrides.
    mapping: str = ""
    graft_json: str = ""
    attach_bone: str = ""
    part_offset: Optional[List[float]] = None
    part_rotate: Optional[List[float]] = None
    allow_no_part: bool = False
    edge_budget: Optional[float] = None
    # Human-declared axes (machine is always derived).
    visual_state: str = STATE_NOT_RUN
    game_state: str = STATE_NOT_RUN
    resume: bool = False

    # -- validation -----------------------------------------------------------

    def validate(self) -> None:
        if not self.target.strip():
            raise SetRequestError("no target model selected")
        ext = os.path.splitext(self.target)[1].lower()
        if ext not in TARGET_EXTS:
            raise SetRequestError(
                f"target must be one of {', '.join(TARGET_EXTS)}, got '{ext}'")
        if not os.path.isfile(self.target):
            raise SetRequestError(f"target model not found: {self.target}")
        if not self.out_dir.strip():
            raise SetRequestError("no output directory selected")
        if not os.path.isdir(self.out_dir):
            raise SetRequestError(f"output directory does not exist: {self.out_dir}")

        have_npz = bool(self.source_reference.strip())
        have_bma = bool(self.source_bma.strip())
        have_bsa = bool(self.source_bsa.strip())
        if not have_npz and not (have_bma and have_bsa):
            raise SetRequestError(
                "select either a source reference NPZ, or a source BMA together "
                "with one reference BSA")
        if have_npz and not os.path.isfile(self.source_reference):
            raise SetRequestError(
                f"source reference NPZ not found: {self.source_reference}")
        if have_bma and not os.path.isfile(self.source_bma):
            raise SetRequestError(f"source BMA not found: {self.source_bma}")
        if have_bsa and not os.path.isfile(self.source_bsa):
            raise SetRequestError(
                f"source reference BSA not found: {self.source_bsa}")

        if not self.clips_dir.strip() and not self.clip_files:
            raise SetRequestError("no clip set selected (folder or files)")
        if self.clips_dir.strip() and not os.path.isdir(self.clips_dir):
            raise SetRequestError(f"clip folder not found: {self.clips_dir}")
        for f in self.clip_files:
            if not os.path.isfile(f):
                raise SetRequestError(f"clip not found: {f}")

        if self.size_policy not in SIZE_POLICIES:
            raise SetRequestError(
                f"size policy must be one of {SIZE_POLICIES}")
        if self.size_policy == "match-source":
            if self.rest_scale is None:
                raise SetRequestError(
                    "match-source requires an explicit rest scale (the paired "
                    "BMA+BSA share it); refusing a silent fallback")
            if not (float(self.rest_scale) > 0.0):
                raise SetRequestError("rest scale must be a positive number")
        else:
            if self.rest_scale is not None and abs(float(self.rest_scale) - 1.0) > 1e-9:
                raise SetRequestError(
                    "preserve keeps the exact native rest; a rest scale is only "
                    "valid with match-source")

        if not (float(self.game_scale) > 0.0):
            raise SetRequestError("game-scale must be a positive number")
        if self.up_axis not in UP_AXES:
            raise SetRequestError(f"up-axis must be one of {UP_AXES}")
        if self.visual_state not in DECLARABLE_STATES:
            raise SetRequestError(f"invalid visual state: {self.visual_state!r}")
        if self.game_state not in DECLARABLE_STATES:
            raise SetRequestError(f"invalid game state: {self.game_state!r}")
        if self.mapping.strip() and not os.path.isfile(self.mapping):
            raise SetRequestError(f"mapping JSON not found: {self.mapping}")
        if self.graft_json.strip() and not os.path.isfile(self.graft_json):
            raise SetRequestError(f"graft JSON not found: {self.graft_json}")
        if self.edge_budget is not None and not (float(self.edge_budget) > 0.0):
            raise SetRequestError("edge budget must be a positive number")
        if self.out_bma.strip() and self.out_bma.strip() == self.target.strip():
            raise SetRequestError("the paired BMA output must not overwrite the target")

    # -- serialisation / argv -------------------------------------------------

    def resolved_source_reference(self) -> str:
        """The reference NPZ path (empty when the BMA+BSA export has not run)."""
        return os.path.abspath(self.source_reference) if self.source_reference.strip() else ""

    def needs_reference_export(self) -> bool:
        return not self.source_reference.strip() and bool(self.source_bma.strip())

    def run_dir(self) -> str:
        rid = self.run_id.strip() or default_run_id()
        return os.path.abspath(os.path.join(self.out_dir, rid))

    def build_argv(self, source_reference: str) -> List[str]:
        """Arguments for the local ``port_bsa_set.py`` (excluding the interpreter)."""
        src = source_reference or self.resolved_source_reference()
        argv: List[str] = [SET_CLI, "--source", os.path.abspath(src),
                           "--target", os.path.abspath(self.target),
                           "--out-dir", os.path.abspath(self.out_dir),
                           "--run-id", self.run_id.strip() or default_run_id(),
                           "--size-policy", self.size_policy,
                           "--game-scale", _fmt_num(self.game_scale),
                           "--up-axis", self.up_axis,
                           "--visual-state", self.visual_state,
                           "--game-state", self.game_state]
        if self.clips_dir.strip():
            argv += ["--clips-dir", os.path.abspath(self.clips_dir)]
            if self.clip_glob.strip() and self.clip_glob.strip() != "*.npz":
                argv += ["--clip-glob", self.clip_glob.strip()]
        for f in self.clip_files:
            argv += ["--clip", os.path.abspath(f)]
        if self.size_policy == "match-source":
            if self.rest_scale is not None:
                argv += ["--rest-scale", _fmt_num(self.rest_scale)]
            argv += ["--out-bma", os.path.abspath(self.out_bma)]
        if self.mapping.strip():
            argv += ["--mapping", os.path.abspath(self.mapping)]
        if self.graft_json.strip():
            argv += ["--graft-json", os.path.abspath(self.graft_json)]
            if self.attach_bone.strip():
                argv += ["--attach-bone", self.attach_bone.strip()]
            if self.part_offset:
                argv += ["--part-offset"] + [_fmt_num(v) for v in self.part_offset]
            if self.part_rotate:
                argv += ["--part-rotate"] + [_fmt_num(v) for v in self.part_rotate]
            if self.allow_no_part:
                argv += ["--allow-no-part"]
        if self.edge_budget is not None:
            argv += ["--edge-budget", _fmt_num(self.edge_budget)]
        if self.resume:
            argv += ["--resume"]
        return argv

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["clip_files"] = list(self.clip_files)
        return d


def _fmt_num(v) -> str:
    f = float(v)
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return repr(f)


def default_run_id(prefix: str = "gui") -> str:
    return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S', time.localtime())}"


def unique_run_dir(out_dir: str, run_id: str) -> str:
    """A run directory that does not clobber an existing one (unless resuming)."""
    base = os.path.abspath(os.path.join(out_dir, run_id))
    if not os.path.exists(base):
        return base
    n = 2
    while os.path.exists(f"{base}_{n}"):
        n += 1
    return f"{base}_{n}"


# --- typed result ------------------------------------------------------------

@dataclass
class ClipSummary:
    key: str
    machine_state: str
    source_frames: Optional[int] = None
    out_frames: Optional[int] = None
    out_bones: Optional[int] = None
    out_sha256: Optional[str] = None
    reused: bool = False
    worst_frame: Optional[int] = None
    worst_bone: Optional[int] = None
    worst_region: Optional[str] = None
    error: Optional[str] = None
    nonpassing_checks: List[Tuple[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "key": self.key, "machine_state": self.machine_state,
            "source_frames": self.source_frames, "out_frames": self.out_frames,
            "out_bones": self.out_bones, "out_sha256": self.out_sha256,
            "reused": self.reused, "worst_frame": self.worst_frame,
            "worst_bone": self.worst_bone, "worst_region": self.worst_region,
            "error": self.error,
            "nonpassing_checks": [list(c) for c in self.nonpassing_checks],
        }


@dataclass
class SetRunResult:
    """Typed outcome of one set run (never a bare exit code)."""

    run_dir: str = ""
    manifest_path: str = ""
    report_path: str = ""
    out_dir: str = ""
    target_bma: str = ""
    request_path: Optional[str] = None
    exit_code: Optional[int] = None
    cancelled: bool = False
    manifest_found: bool = False
    report_version: str = ""
    axes: Dict[str, str] = field(default_factory=dict)
    overall_state: str = STATE_NOT_RUN
    published: bool = False
    clips: List[ClipSummary] = field(default_factory=list)
    decisions: Dict[str, object] = field(default_factory=dict)
    needs_review_reasons: List[str] = field(default_factory=list)
    consistency_notes: List[str] = field(default_factory=list)
    error: Optional[str] = None

    # -- truthful predicates --------------------------------------------------

    def is_completed_success(self) -> bool:
        """Only a full three-axis pass **published** from a found manifest wins.

        A pass that was not published (or an inconsistent manifest) is not a
        completed port: publication is the service's own completed marker
        ( §7, item 6), so requiring it can only remove false successes.
        An internally inconsistent manifest -- a wrong/missing report version, a
        ``passed`` overall with a non-passing axis *or clip*, or an unpublished
        set -- is never a completed port, and neither is an empty set: every
        clip the manifest reports must itself be ``passed``.  Each added
        condition can only turn a would-be success into a non-success, never the
        reverse.
        """
        if self.cancelled or not self.manifest_found:
            return False
        if not self.published:
            return False
        if self.overall_state != STATE_PASSED:
            return False
        # Any recorded inconsistency (version mismatch, passed-overall axis/clip
        # mismatch, unpublished) blocks success -- the messages already say
        # "never success", so the predicate must agree with them.
        if self.consistency_notes:
            return False
        if not self.clips:
            return False
        for axis in AXES:
            if self.axes.get(axis) != STATE_PASSED:
                return False
        for clip in self.clips:
            if clip.machine_state != STATE_PASSED:
                return False
        return True

    def is_machine_validated(self) -> bool:
        return (self.manifest_found and not self.cancelled
                and self.axes.get("machine") == STATE_PASSED)

    def exit_consistent(self) -> Optional[bool]:
        if self.exit_code is None:
            return None
        expected = EXIT_CODES.get(self.overall_state)
        if expected is None:
            return None
        if self.cancelled:
            return self.exit_code != 0
        return self.exit_code == expected

    def summary_line(self) -> str:
        if not self.manifest_found:
            return (f"NO MANIFEST (exit {self.exit_code}) -- "
                    f"treated as not_run, never success")
        return (f"overall={self.overall_state} machine={self.axes.get('machine')} "
                f"visual={self.axes.get('visual')} game={self.axes.get('game')} "
                f"published={self.published} exit={self.exit_code}")

    def to_dict(self) -> dict:
        return {
            "run_dir": self.run_dir, "manifest_path": self.manifest_path,
            "report_path": self.report_path, "out_dir": self.out_dir,
            "request_path": self.request_path, "exit_code": self.exit_code,
            "cancelled": self.cancelled, "manifest_found": self.manifest_found,
            "report_version": self.report_version, "axes": dict(self.axes),
            "overall_state": self.overall_state, "published": self.published,
            "decisions": self.decisions,
            "needs_review_reasons": list(self.needs_review_reasons),
            "consistency_notes": list(self.consistency_notes),
            "completed_success": self.is_completed_success(),
            "clips": [c.to_dict() for c in self.clips],
            "error": self.error,
        }


def load_result(run_dir: str, *, exit_code: Optional[int] = None,
                cancelled: bool = False, request_path: Optional[str] = None
                ) -> SetRunResult:
    """Parse the run's ``manifest.json`` into a typed result (never trusts exit 0)."""
    run_dir = os.path.abspath(run_dir)
    manifest_path = os.path.join(run_dir, "manifest.json")
    report_path = os.path.join(run_dir, "")
    res = SetRunResult(
        run_dir=run_dir, manifest_path=manifest_path, report_path=report_path,
        out_dir=os.path.join(run_dir, "out"), request_path=request_path,
        exit_code=exit_code, cancelled=cancelled)
    if not os.path.isfile(manifest_path):
        res.overall_state = STATE_NOT_RUN
        res.axes = {axis: STATE_NOT_RUN for axis in AXES}
        if cancelled:
            res.error = "cancelled before a manifest was written"
        else:
            res.error = (f"no manifest at {manifest_path}; the run is not a "
                         "completed port")
        return res
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError) as exc:
        res.overall_state = STATE_NOT_RUN
        res.axes = {axis: STATE_NOT_RUN for axis in AXES}
        res.error = f"manifest unreadable: {type(exc).__name__}: {exc}"
        return res

    res.manifest_found = True
    res.report_version = str(m.get("version", ""))
    res.axes = {axis: str((m.get("axes") or {}).get(axis, STATE_NOT_RUN))
                for axis in AXES}
    res.overall_state = str(m.get("overall_state", STATE_NOT_RUN))
    # Only a real JSON boolean ``true`` counts as the service's published
    # marker; a malformed manifest ("published": "false"/1) must not read as a
    # completed port.
    res.published = m.get("published") is True
    res.decisions = dict(m.get("decisions") or {})
    if cancelled:
        res.overall_state = STATE_CANCELLED

    if res.report_version != REPORT_VERSION:
        res.consistency_notes.append(
            f"manifest version '{res.report_version}' != expected "
            f"'{REPORT_VERSION}'; treated as needs_review (never success)")

    # A cancelled subprocess can still have written a manifest; the run is not
    # a completed success and must say so.
    if cancelled:
        res.needs_review_reasons.append("run cancelled")

    for c in m.get("clips", []) or []:
        rb = c.get("readback") or {}
        nonpassing = [(str(ch.get("name")), str(ch.get("status")))
                      for ch in rb.get("checks", [])
                      if ch.get("status") not in (STATE_PASSED, None)]
        res.clips.append(ClipSummary(
            key=str(c.get("key", "")),
            machine_state=str(c.get("machine_state", STATE_NOT_RUN)),
            source_frames=c.get("source_frames"), out_frames=c.get("out_frames"),
            out_bones=c.get("out_bones"), out_sha256=c.get("out_sha256"),
            reused=bool(c.get("reused")), worst_frame=c.get("readback", {}).get("worst_frame")
            if c.get("readback") else None,
            worst_bone=(c.get("readback") or {}).get("worst_bone"),
            worst_region=(c.get("readback") or {}).get("worst_region"),
            error=c.get("error"), nonpassing_checks=nonpassing))

    res.needs_review_reasons.extend(_decision_reasons(res.decisions))
    for clip in res.clips:
        if clip.machine_state == STATE_FAILED:
            res.needs_review_reasons.append(
                f"clip '{clip.key}' failed: {clip.error or 'machine check failed'}")
        elif clip.machine_state == STATE_NEEDS_REVIEW:
            for name, status in clip.nonpassing_checks:
                res.needs_review_reasons.append(
                    f"clip '{clip.key}' check '{name}': {status}")
        if clip.nonpassing_checks and clip.machine_state == STATE_PASSED:
            # Advisory checks may report not_run/needs_review without gating;
            # surface them anyway so they are never hidden.
            for name, status in clip.nonpassing_checks:
                res.needs_review_reasons.append(
                    f"clip '{clip.key}' advisory '{name}': {status}")

    # A manifest that claims a completed success while the machine axis did not
    # pass (or nothing was published) is internally inconsistent: never show it
    # as a completed success.
    if res.overall_state == STATE_PASSED:
        if res.axes.get("machine") != STATE_PASSED:
            res.consistency_notes.append(
                "overall says passed but the machine axis is "
                f"'{res.axes.get('machine')}'")
        for axis in AXES:
            if res.axes.get(axis) != STATE_PASSED:
                res.consistency_notes.append(
                    f"overall says passed but the '{axis}' axis is "
                    f"'{res.axes.get(axis)}'")
        if not res.published:
            res.consistency_notes.append(
                "overall says passed but the set was not published")
        if not res.clips:
            res.consistency_notes.append(
                "overall says passed but the manifest lists no clips")
        for clip in res.clips:
            if clip.machine_state != STATE_PASSED:
                res.consistency_notes.append(
                    f"overall says passed but clip '{clip.key}' is "
                    f"'{clip.machine_state}'")
    if res.consistency_notes:
        res.needs_review_reasons.extend(res.consistency_notes)
    return res


def _decision_reasons(decisions: Dict[str, object]) -> List[str]:
    out: List[str] = []
    status = decisions.get("correspondence_status")
    if status and status != STATE_PASSED:
        out.append(f"model-level correspondence status: {status}")
    for rc in decisions.get("role_conflicts") or []:
        out.append(f"role conflict: {rc}")
    regions = decisions.get("required_regions") or []
    if regions:
        out.append(f"weights bind an influential region to a foreign pivot "
                   f"(required regions {list(regions)}); correcting this needs a "
                   "reweighted target BMA, which the animation port does not do")
    for key in ("graft_body_equality", "locomotion_family"):
        det = decisions.get(key)
        if isinstance(det, dict) and det.get("status") not in (None, STATE_PASSED):
            out.append(f"{key}: {det.get('status')} -- {det.get('detail', '')}")
    return out


# --- worker (one process for the whole set) ----------------------------------

SetEvent = Dict[str, object]


def _child_env() -> Dict[str, str]:
    env = dict(os.environ)
    # Force the child into UTF-8 so its Chinese log lines survive the pipe.
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _child_cmd(script: str) -> List[str]:
    # -u: the child's stdout is a pipe (not a tty), so Python would block-buffer
    # it and a small set's log lines would only appear at exit.  Unbuffered
    # output is what makes the GUI log/report stream live.
    return [sys.executable, "-u", "-X", "utf8", script]


def _run_child(argv: List[str], *, on_event: Optional[Callable[[SetEvent], None]],
               cancel: Optional[threading.Event], cwd: str,
               line_filter: Optional[Callable[[str], None]] = None
               ) -> Tuple[int, List[str], bool]:
    """Run one child process, stream UTF-8 lines as events, honour cancellation."""
    emit = on_event or (lambda _e: None)
    proc = subprocess.Popen(
        argv, cwd=cwd, env=_child_env(), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", bufsize=1)
    lines: List[str] = []
    stopper = threading.Event()
    terminated = threading.Event()

    if cancel is not None:
        def _watch():
            while not stopper.is_set():
                if cancel.is_set():
                    terminated.set()
                    try:
                        proc.terminate()
                    except Exception:  # noqa: BLE001 - best-effort termination
                        pass
                    return
                time.sleep(0.1)

        threading.Thread(target=_watch, daemon=True).start()

    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            lines.append(line)
            emit({"type": "log", "text": line})
            if line_filter is not None:
                line_filter(line)
    finally:
        stopper.set()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    return (int(proc.returncode if proc.returncode is not None else -1),
            lines, terminated.is_set())


def export_reference_npz(source_bma: str, source_bsa: str, out_npz: str, *,
                         on_event: Optional[Callable[[SetEvent], None]] = None,
                         cancel: Optional[threading.Event] = None
                         ) -> Tuple[int, List[str], bool]:
    """Export a reference NPZ from a native BMA + one of its BSAs (one child)."""
    argv = _child_cmd(EXPORT_CLI) + [os.path.abspath(source_bma),
                                     os.path.abspath(out_npz)]
    if source_bsa.strip():
        argv += ["--bsa", os.path.abspath(source_bsa)]
    os.makedirs(os.path.dirname(os.path.abspath(out_npz)) or ".", exist_ok=True)
    return _run_child(argv, on_event=on_event, cancel=cancel, cwd=TOOLSET_DIR)


def run_set(req: SetRequest, *, on_event: Optional[Callable[[SetEvent], None]] = None,
            cancel: Optional[threading.Event] = None,
            keep_run_id: bool = False) -> SetRunResult:
    """Run the whole clip set through **one** local ``port_bsa_set.py`` process.

    ``on_event`` receives structured events:
    ``{"type": "request"|"log"|"clip"|"stage"|"done", ...}``.
    ``cancel`` is a :class:`threading.Event`; when set, the child is terminated at
    the next boundary and the result is typed ``cancelled`` (never success).
    """
    req.validate()
    emit = on_event or (lambda _e: None)

    if not req.run_id.strip():
        req.run_id = default_run_id()
    run_dir = req.run_dir()
    if os.path.exists(run_dir) and not req.resume:
        if not keep_run_id:
            run_dir = unique_run_dir(req.out_dir, req.run_id)
            req.run_id = os.path.basename(run_dir)
    os.makedirs(run_dir, exist_ok=True)

    # --- source reference: export once from the native model when requested ---
    src_ref = req.resolved_source_reference()
    if req.needs_reference_export():
        src_ref = os.path.join(run_dir, "source_reference.npz")
        emit({"type": "stage", "stage": "export_reference",
              "detail": f"{os.path.basename(req.source_bma)} + "
                        f"{os.path.basename(req.source_bsa)} -> "
                        f"{os.path.basename(src_ref)}"})
        code, log, cancelled = export_reference_npz(
            req.source_bma, req.source_bsa, src_ref, on_event=on_event,
            cancel=cancel)
        if cancelled or code != 0:
            res = SetRunResult(
                run_dir=run_dir, manifest_path=os.path.join(run_dir, "manifest.json"),
                report_path=os.path.join(run_dir, ""),
                out_dir=os.path.join(run_dir, "out"), exit_code=code,
                cancelled=bool(cancelled))
            res.axes = {axis: STATE_NOT_RUN for axis in AXES}
            res.error = ("cancelled during reference export" if cancelled else
                         f"reference NPZ export failed (exit {code})")
            emit({"type": "done", "result": res.to_dict()})
            return res
        if not os.path.isfile(src_ref):
            res = SetRunResult(
                run_dir=run_dir, manifest_path=os.path.join(run_dir, "manifest.json"),
                report_path=os.path.join(run_dir, ""),
                out_dir=os.path.join(run_dir, "out"), exit_code=code)
            res.axes = {axis: STATE_NOT_RUN for axis in AXES}
            res.error = "reference export produced no NPZ"
            emit({"type": "done", "result": res.to_dict()})
            return res

    if req.size_policy == "match-source" and not req.out_bma.strip():
        stem = os.path.splitext(os.path.basename(req.target))[0]
        req.out_bma = os.path.join(run_dir, "out-bma",
                                   f"{stem}_x{_fmt_num(req.rest_scale)}.bma")

    # build_argv returns the service script + its arguments; the launcher needs
    # the interpreter first (a bare .py path cannot be executed by Popen on
    # Windows: CreateProcess raises WinError 193).
    argv = _child_cmd(SET_CLI) + list(req.build_argv(src_ref)[1:])
    request_path = os.path.join(run_dir, "gui_request.json")
    _write_json(request_path, {
        "toolset": "gui/npz-bmabsa",
        "pipeline_version": PIPELINE_VERSION,
        "report_version": REPORT_VERSION,
        "validate_version": VALIDATE_VERSION,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "run_dir": run_dir,
        "source_reference_used": src_ref,
        "request": req.to_dict(),
        "argv": list(argv),
    })
    emit({"type": "request", "path": request_path,
          "argv": argv, "run_dir": run_dir})

    def _line_filter(line: str):
        m = _CLIP_LINE.match(line)
        if m:
            tag, key, detail = m.group(1), m.group(2), m.group(3)
            if tag == "resume":
                emit({"type": "clip", "key": key, "state": "reused",
                      "detail": detail})
            else:
                emit({"type": "clip", "key": key, "state": tag, "detail": detail})
            return
        m = _STATE_LINE.match(line)
        if m:
            emit({"type": "state", "overall": m.group(1)})
            return
        m = _ERROR_LINE.match(line)
        if m:
            emit({"type": "error", "detail": m.group(1)})

    code, _lines, cancelled = _run_child(
        argv, on_event=on_event, cancel=cancel, cwd=TOOLSET_DIR,
        line_filter=_line_filter)

    res = load_result(run_dir, exit_code=code, cancelled=cancelled,
                      request_path=request_path)
    res.target_bma = os.path.abspath(req.target)
    res.out_dir = os.path.join(run_dir, "out")
    emit({"type": "done", "result": res.to_dict()})
    return res


def _write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False, default=str)


# --- preview / report --------------------------------------------------------

@dataclass
class PreviewSummary:
    available: bool = False
    report_path: str = ""
    manifest_path: str = ""
    out_dir: str = ""
    worst_clip: str = ""
    worst_frame: Optional[int] = None
    worst_region: Optional[str] = None
    worst_bone: Optional[int] = None
    machine_state: str = STATE_NOT_RUN
    visual_state: str = STATE_NOT_RUN
    game_state: str = STATE_NOT_RUN
    visual_not_run: bool = True
    rows: List[Tuple[str, str, str]] = field(default_factory=list)
    numeric_probe: Optional[dict] = None
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "available": self.available, "report_path": self.report_path,
            "manifest_path": self.manifest_path, "out_dir": self.out_dir,
            "worst_clip": self.worst_clip, "worst_frame": self.worst_frame,
            "worst_region": self.worst_region, "worst_bone": self.worst_bone,
            "machine_state": self.machine_state, "visual_state": self.visual_state,
            "game_state": self.game_state, "visual_not_run": self.visual_not_run,
            "rows": [list(r) for r in self.rows],
            "numeric_probe": self.numeric_probe, "note": self.note,
        }


def build_preview(result: SetRunResult, *, target_bma: str = "",
                  probe: bool = True) -> PreviewSummary:
    """Bounded preview/report summary for a finished run (no 3D rendering).

    The stored worst-frame/worst-region numbers and the report path are always
    shown.  Visual review is reported as its own axis and stays ``not_run``
    until a human records it -- this function never fakes a passing visual
    state.  When a native BMA and a published/staged output BSA exist, a
    best-effort numeric skin probe is added using the toolset's own NumPy reader
    layer.
    """
    p = PreviewSummary(
        available=bool(result.manifest_found),
        report_path=result.report_path, manifest_path=result.manifest_path,
        out_dir=result.out_dir,
        machine_state=result.axes.get("machine", STATE_NOT_RUN),
        visual_state=result.axes.get("visual", STATE_NOT_RUN),
        game_state=result.axes.get("game", STATE_NOT_RUN),
        visual_not_run=result.axes.get("visual") != STATE_PASSED)
    worst = None
    for c in result.clips:
        rows_state = c.machine_state
        detail = f"{c.out_frames or '?'} frames / {c.out_bones or '?'} bones"
        if c.worst_frame is not None:
            detail += (f"; worst frame {c.worst_frame}"
                       f"{(' region ' + str(c.worst_region)) if c.worst_region else ''}"
                       f"{(' #' + str(c.worst_bone)) if c.worst_bone is not None else ''}")
        if c.error:
            detail += f"; {c.error}"
        p.rows.append((c.key, rows_state, detail))
        if c.worst_frame is not None and worst is None:
            worst = c
    if worst is not None:
        p.worst_clip = worst.key
        p.worst_frame = worst.worst_frame
        p.worst_region = worst.worst_region
        p.worst_bone = worst.worst_bone
    else:
        for c in result.clips:
            p.worst_clip = c.key
            break
    if not result.manifest_found:
        p.note = ("No manifest: nothing was validated. Full 3D preview is not "
                  "implemented in this milestone; visual review stays not_run.")
        return p
    if probe and target_bma:
        out_bsa = ""
        publish = os.path.join(result.out_dir, f"{p.worst_clip}.bsa")
        staging = os.path.join(result.run_dir, "staging", f"{p.worst_clip}.bsa")
        if os.path.isfile(publish):
            out_bsa = publish
        elif os.path.isfile(staging):
            out_bsa = staging
        if out_bsa and os.path.isfile(target_bma):
            p.numeric_probe = numeric_skin_probe(
                target_bma, out_bsa, p.worst_frame or 0)
    p.note = ("Numeric preview only (no 3D rendering in this milestone). "
              "Visual review is a separate axis and stays not_run until a human "
              "records it; the report path and worst-frame/region numbers are "
              "shown above.")
    return p


def numeric_skin_probe(target_bma: str, out_bsa: str,
                       frame_index: int = 0) -> dict:
    """Best-effort numeric skin probe over one output frame (viewer data path).

    Uses the toolset's own ``bms_reader`` / ``bsa_io`` plus the reviewed
    ``npz_pipeline.validate`` kinematics helpers -- the same NumPy decode path
    the BMA viewer uses.  It renders nothing; it reports frames/bones, the
    skinned vertex bounding box and the maximum vertex displacement against the
    stored rest positions.  Any failure is reported as ``not_run`` (never a
    fake pass).
    """
    try:
        from bms_reader import read_bms
        from bsa_io import read_bsa
        from npz_pipeline.validate import (
            mesh_group_remaps, palette_frames, skin_vertices,
        )

        mesh = read_bms(target_bma)
        header, frames = read_bsa(out_bsa)
        if not frames:
            return {"status": STATE_NOT_RUN, "detail": "output BSA has no frames"}
        f = max(0, min(int(frame_index), len(frames) - 1))
        skel = mesh["skeleton"]
        binds = [tuple(s[7]) for s in skel]
        parents = [int(s[1]) for s in skel]
        palette = palette_frames(binds, parents, frames[f:f + 1])[0]
        _vg, remaps = mesh_group_remaps(mesh)
        pos = skin_vertices(mesh, remaps, palette)
        import numpy as _np
        rest = _np.array([v["pos"] for v in mesh["verts"]], dtype=float)
        if len(pos) == 0:
            return {"status": STATE_NOT_RUN, "detail": "target mesh has no vertices"}
        disp = _np.linalg.norm(pos - rest, axis=1)
        return {
            "status": "ok",
            "frame": f,
            "frames_total": len(frames),
            "bones": int(header.get("bone_count", len(skel)))
            if isinstance(header, dict) else len(skel),
            "vertices": int(len(pos)),
            "anim_bbox": [float(x) for x in _np.min(pos, axis=0)] +
                         [float(x) for x in _np.max(pos, axis=0)],
            "rest_bbox": [float(x) for x in _np.min(rest, axis=0)] +
                         [float(x) for x in _np.max(rest, axis=0)],
            "max_displacement": float(disp.max()) if disp.size else 0.0,
            "mean_displacement": float(disp.mean()) if disp.size else 0.0,
        }
    except Exception as exc:  # noqa: BLE001 - a probe must never fake a result
        return {"status": STATE_NOT_RUN,
                "detail": f"{type(exc).__name__}: {exc}"}


def toolset_versions() -> dict:
    """Read the public runtime allowlist/version record (best-effort)."""
    try:
        with open(PUBLIC_MANIFEST, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"pipeline_version": PIPELINE_VERSION}
