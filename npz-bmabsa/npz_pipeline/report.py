#!/usr/bin/env python3
"""Versioned run report, aggregation, staging and resume for the set port (M3).

The M3 checklist, items 5 and 6: every run emits a versioned JSON manifest and
a Markdown report with input fingerprints, resolved contracts, per-clip results,
per-stage timings, output hashes and explicit decisions/limits; and a single
``needs_review`` or unresolved (``not_run``) required check must prevent the run
from being reported as a completed success.

State model 
----------------------------
``passed`` / ``failed`` / ``needs_review`` / ``cancelled`` / ``not_run`` are kept
**separately** for machine validation, visual review and game validation.  A
process exit of zero is not the semantic success signal: only a full three-axis
``passed`` is a completed success.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

__all__ = [
    "REPORT_VERSION",
    "STATE_PASSED", "STATE_FAILED", "STATE_NEEDS_REVIEW", "STATE_CANCELLED",
    "STATE_NOT_RUN", "AXES",
    "EXIT_PASSED", "EXIT_FAILED", "EXIT_NEEDS_REVIEW", "EXIT_NOT_RUN",
    "EXIT_USAGE",
    "StageTiming", "ClipResult", "RunManifest",
    "sha256_file", "sha256_bytes", "sha256_text", "sha256_json",
    "aggregate_axes", "overall_state", "exit_code_for",
    "write_json", "write_markdown", "load_manifest", "resume_key", "utc_now",
]

REPORT_VERSION = "npz_pipeline.report/1"

STATE_PASSED = "passed"
STATE_FAILED = "failed"
STATE_NEEDS_REVIEW = "needs_review"
STATE_CANCELLED = "cancelled"
STATE_NOT_RUN = "not_run"
AXES = ("machine", "visual", "game")

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_NEEDS_REVIEW = 2
EXIT_NOT_RUN = 3
EXIT_USAGE = 4


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(obj) -> str:
    return sha256_text(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                  default=str))


@dataclass(frozen=True)
class StageTiming:
    stage: str
    seconds: float

    def to_dict(self) -> dict:
        return {"stage": self.stage, "seconds": float(self.seconds)}


@dataclass
class ClipResult:
    """One clip's conversion + read-back outcome (machine axis authoritative)."""

    key: str
    source_path: str
    source_sha256: Optional[str]
    out_path: Optional[str]
    out_sha256: Optional[str]
    source_frames: Optional[int]
    source_bones: Optional[int]
    out_frames: Optional[int]
    out_bones: Optional[int]
    machine_state: str
    readback: Optional[dict] = None
    decisions: Dict[str, object] = field(default_factory=dict)
    timings: List[StageTiming] = field(default_factory=list)
    error: Optional[str] = None
    reused: bool = False

    def to_dict(self) -> dict:
        return {
            "key": self.key, "source_path": self.source_path,
            "source_sha256": self.source_sha256, "out_path": self.out_path,
            "out_sha256": self.out_sha256, "source_frames": self.source_frames,
            "source_bones": self.source_bones, "out_frames": self.out_frames,
            "out_bones": self.out_bones, "machine_state": self.machine_state,
            "readback": self.readback, "decisions": self.decisions,
            "timings": [t.to_dict() for t in self.timings], "error": self.error,
            "reused": bool(self.reused),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ClipResult":
        return cls(
            key=d["key"], source_path=d.get("source_path", ""),
            source_sha256=d.get("source_sha256"), out_path=d.get("out_path"),
            out_sha256=d.get("out_sha256"),
            source_frames=d.get("source_frames"), source_bones=d.get("source_bones"),
            out_frames=d.get("out_frames"), out_bones=d.get("out_bones"),
            machine_state=d.get("machine_state", STATE_NOT_RUN),
            readback=d.get("readback"), decisions=d.get("decisions") or {},
            timings=[StageTiming(t["stage"], t["seconds"])
                     for t in d.get("timings", [])],
            error=d.get("error"), reused=bool(d.get("reused", False)))


@dataclass
class RunManifest:
    """Versioned, machine-readable outcome of one set-level run."""

    version: str = REPORT_VERSION
    run_id: str = ""
    created_utc: str = ""
    pipeline_version: str = ""
    validation_version: str = ""
    resume_key: str = ""
    inputs: Dict[str, object] = field(default_factory=dict)
    settings: Dict[str, object] = field(default_factory=dict)
    clips: List[ClipResult] = field(default_factory=list)
    axes: Dict[str, str] = field(default_factory=dict)
    overall_state: str = STATE_NOT_RUN
    published: bool = False
    cancelled: bool = False
    decisions: Dict[str, object] = field(default_factory=dict)
    limits: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    timings: List[StageTiming] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "version": self.version, "run_id": self.run_id,
            "created_utc": self.created_utc,
            "pipeline_version": self.pipeline_version,
            "validation_version": self.validation_version,
            "resume_key": self.resume_key,
            "inputs": self.inputs, "settings": self.settings,
            "axes": self.axes, "overall_state": self.overall_state,
            "published": bool(self.published), "cancelled": bool(self.cancelled),
            "decisions": self.decisions, "limits": self.limits,
            "notes": self.notes,
            "timings": [t.to_dict() for t in self.timings],
            "clips": [c.to_dict() for c in self.clips],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RunManifest":
        m = cls(
            version=d.get("version", REPORT_VERSION), run_id=d.get("run_id", ""),
            created_utc=d.get("created_utc", ""),
            pipeline_version=d.get("pipeline_version", ""),
            validation_version=d.get("validation_version", ""),
            resume_key=d.get("resume_key", ""), inputs=d.get("inputs") or {},
            settings=d.get("settings") or {}, axes=d.get("axes") or {},
            overall_state=d.get("overall_state", STATE_NOT_RUN),
            published=bool(d.get("published")), cancelled=bool(d.get("cancelled")),
            decisions=d.get("decisions") or {}, limits=d.get("limits") or [],
            notes=d.get("notes") or [],
            timings=[StageTiming(t["stage"], t["seconds"])
                     for t in d.get("timings", [])])
        m.clips = [ClipResult.from_dict(c) for c in d.get("clips", [])]
        return m


# --- aggregation -------------------------------------------------------------

def aggregate_axes(clips: Sequence[ClipResult], *, cancelled: bool = False,
                   visual_state: str = STATE_NOT_RUN,
                   game_state: str = STATE_NOT_RUN) -> Dict[str, str]:
    """Per-axis aggregate.  ``machine`` is derived from the clips, the others declared."""
    states = [c.machine_state for c in clips]
    if cancelled:
        machine = STATE_CANCELLED
    elif any(s == STATE_FAILED for s in states):
        machine = STATE_FAILED
    elif any(s == STATE_CANCELLED for s in states):
        machine = STATE_CANCELLED
    elif any(s == STATE_NEEDS_REVIEW for s in states):
        machine = STATE_NEEDS_REVIEW
    elif states and all(s == STATE_PASSED for s in states):
        machine = STATE_PASSED
    else:
        machine = STATE_NOT_RUN
    return {"machine": machine, "visual": visual_state, "game": game_state}


def overall_state(axes: Dict[str, str]) -> str:
    """A single ``needs_review``/``not_run``/``failed`` blocks completed success."""
    if axes.get("machine") == STATE_CANCELLED:
        return STATE_CANCELLED
    for axis in AXES:
        if axes.get(axis) == STATE_FAILED:
            return STATE_FAILED
    for axis in AXES:
        if axes.get(axis) == STATE_NEEDS_REVIEW:
            return STATE_NEEDS_REVIEW
    if axes.get("machine") != STATE_PASSED:
        return STATE_NOT_RUN
    if axes.get("visual") != STATE_PASSED or axes.get("game") != STATE_PASSED:
        # Machine-validated publication only; NOT a completed success.
        return STATE_NOT_RUN
    return STATE_PASSED


def exit_code_for(state: str) -> int:
    return {
        STATE_PASSED: EXIT_PASSED,
        STATE_FAILED: EXIT_FAILED,
        STATE_NEEDS_REVIEW: EXIT_NEEDS_REVIEW,
        STATE_CANCELLED: EXIT_FAILED,
        STATE_NOT_RUN: EXIT_NOT_RUN,
    }.get(state, EXIT_USAGE)


def resume_key(inputs: Dict[str, object], settings: Dict[str, object],
               pipeline_version: str, validation_version: str) -> str:
    """Hash of every input/settings/kernel/validation fact a resume must match."""
    return sha256_json({
        "inputs": inputs, "settings": settings,
        "pipeline_version": pipeline_version,
        "validation_version": validation_version,
    })


# --- IO ----------------------------------------------------------------------

def write_json(path: str, obj) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    text = json.dumps(obj, indent=2, ensure_ascii=False, default=str)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def load_manifest(path: str) -> RunManifest:
    with open(path, encoding="utf-8") as fh:
        return RunManifest.from_dict(json.load(fh))


_STATE_GLYPH = {
    STATE_PASSED: "PASS", STATE_FAILED: "FAIL", STATE_NEEDS_REVIEW: "REVIEW",
    STATE_CANCELLED: "CANCEL", STATE_NOT_RUN: "NOT_RUN",
}


def write_markdown(path: str, manifest: RunManifest) -> str:
    """Human-readable report; the JSON manifest remains authoritative."""
    lines: List[str] = []
    a = lines.append
    a(f"# NPZ port run {manifest.run_id}")
    a("")
    a(f"- Report version: `{manifest.version}`")
    a(f"- Pipeline: `{manifest.pipeline_version}`  Validation: "
      f"`{manifest.validation_version}`")
    a(f"- Created (UTC): {manifest.created_utc}")
    a(f"- **Overall state: `{manifest.overall_state}`** "
      f"(completed success: {'yes' if manifest.overall_state == STATE_PASSED else 'NO'})")
    a(f"- Machine: `{manifest.axes.get('machine')}` | Visual: "
      f"`{manifest.axes.get('visual')}` | Game: `{manifest.axes.get('game')}`")
    a(f"- Published validated set: {'yes' if manifest.published else 'no'}")
    a("")
    a("## Inputs")
    a("")
    for k, v in manifest.inputs.items():
        a(f"- `{k}`: `{v}`")
    a("")
    a("## Resolved settings")
    a("")
    for k, v in manifest.settings.items():
        a(f"- `{k}`: {v}")
    a("")
    a("## Clips")
    a("")
    a("| clip | frames | bones | machine | out sha256 | reused |")
    a("|---|---:|---:|---|---|---|")
    for c in manifest.clips:
        a(f"| {c.key} | {c.source_frames} | {c.source_bones} | "
          f"{_STATE_GLYPH.get(c.machine_state, c.machine_state)} | "
          f"`{(c.out_sha256 or '')[:16]}` | {'yes' if c.reused else 'no'} |")
    a("")
    for c in manifest.clips:
        a(f"### {c.key}")
        a("")
        a(f"- Source: `{c.source_path}` sha256 `{c.source_sha256}`")
        a(f"- Output: `{c.out_path}` sha256 `{c.out_sha256}`")
        a(f"- Frames/bones: source {c.source_frames}/{c.source_bones} -> "
          f"output {c.out_frames}/{c.out_bones}")
        a(f"- Machine state: `{c.machine_state}`")
        if c.error:
            a(f"- Error: {c.error}")
        rb = c.readback or {}
        for check in rb.get("checks", []):
            mark = _STATE_GLYPH.get(check.get("status"), check.get("status"))
            req = "required" if check.get("required") else "advisory"
            a(f"- [{mark}] `{check.get('name')}` ({check.get('kind')}, {req}): "
              f"{check.get('detail')}")
        if c.timings:
            a("- Timings: " + ", ".join(f"{t.stage}={t.seconds:.3f}s"
                                        for t in c.timings))
        a("")
    if manifest.decisions:
        a("## Decisions / limits")
        a("")
        for k, v in manifest.decisions.items():
            a(f"- `{k}`: {v}")
        a("")
    for note in manifest.limits:
        a(f"> limit: {note}")
    for note in manifest.notes:
        a(f"> note: {note}")
    a("")
    a("A run whose machine axis passed but whose visual/game axes are `not_run` has "
      "published a **machine-validated** set, not a completed port.")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
