#!/usr/bin/env python3
"""Real ptb CPU cost measurement at 1000 live particles (attach-ptb AC R6).

What is measured
----------------
The ptb stage of a viewer frame, on the CPU, at 1280x800:

* ``advance``: one fixed 100 Hz tick (``ptb_preview.advance(0.01)``);
* ``collect``: world-space triangle construction for every live particle
  (``ptb_preview.collect(camera)``).

``cpu_ms`` is ``advance_ms + collect_ms`` per frame.  The D3D9 draw/present
cost is *not* part of this number (``--bench`` already reports it separately);
adding it here would hide the CPU budget the AC is about.

Workload
--------
The shipped ``atoms/neutral/lava_golem/lavagolem_skin_emission.ptb`` reaches
exactly 1000 live particles (``particle_emissionlimit 1500``,
``particle_emissionrate 200``, one ``particle_type 1`` effect) after 250 ticks
at 100 Hz.  It is a shipped effect, not a fixture.  Any other ``.ptb`` can be
passed; the result reports the actual live count, so a workload that cannot
reach the target is reported as ``target_reached=False`` instead of being
silently accepted.

No number here is hard-coded: every value is measured with
``time.perf_counter`` on this machine and printed as data.
"""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent.parent
for _p in (_HERE, _REPO_ROOT / "scripts", _REPO_ROOT / "tools" / "bma_viewer" / "lib"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

PTB_BENCH_TARGET_LIVE = 1000
PTB_BENCH_WIDTH = 1280
PTB_BENCH_HEIGHT = 800
PTB_BENCH_FRAMES = 60
PTB_BENCH_MAX_MS = 8.0
PTB_BENCH_DEFAULT_PTB = _REPO_ROOT / "atoms" / "neutral" / "lava_golem" / "lavagolem_skin_emission.ptb"
PTB_BENCH_TICKS = 0.01                     # one tick at 100 Hz (ptb_sim.TICK)
PTB_BENCH_WARMUP_FRAMES = 5


class PtbBenchBlocked(RuntimeError):
    """The ptb workload cannot be built; no fabricated timing."""


@dataclass(frozen=True)
class PtbBenchResult:
    model: str
    ptb: str
    slot: int
    bone: int
    target_live: int
    target_reached: bool
    ticks_to_target: int
    frames: int
    live_min: int
    live_max: int
    records: int
    batches: int
    vertices: int
    advance_ms: float
    collect_ms: float
    cpu_ms: float
    width: int
    height: int
    view: str

    @property
    def under_budget(self) -> bool:
        return self.target_reached and self.cpu_ms <= PTB_BENCH_MAX_MS

    def as_dict(self) -> dict:
        return {
            "model": self.model, "ptb": self.ptb, "slot": self.slot,
            "bone": self.bone, "target_live": self.target_live,
            "target_reached": self.target_reached,
            "ticks_to_target": self.ticks_to_target, "frames": self.frames,
            "live_min": self.live_min, "live_max": self.live_max,
            "records": self.records, "batches": self.batches,
            "vertices": self.vertices, "advance_ms": self.advance_ms,
            "collect_ms": self.collect_ms, "cpu_ms": self.cpu_ms,
            "width": self.width, "height": self.height, "view": self.view,
            "budget_ms": PTB_BENCH_MAX_MS, "under_budget": self.under_budget,
        }


def _resolve_ptb(ptb_path, model_path) -> Path:
    candidates = []
    if ptb_path:
        candidates.append(Path(os.fspath(ptb_path)))
    candidates.append(PTB_BENCH_DEFAULT_PTB)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
        if not candidate.is_absolute():
            for base in (Path(os.path.abspath(os.fspath(model_path))).parent,
                         _REPO_ROOT):
                joined = base / candidate
                if joined.is_file():
                    return joined
    raise PtbBenchBlocked("no .ptb for the 1000-particle workload: %r"
                          % (str(ptb_path) if ptb_path else str(PTB_BENCH_DEFAULT_PTB),))


def run_ptb_bench(model_path, *, ptb_path=None, target_live: int = PTB_BENCH_TARGET_LIVE,
                  frames: int = PTB_BENCH_FRAMES, width: int = PTB_BENCH_WIDTH,
                  height: int = PTB_BENCH_HEIGHT, view: str = "iso",
                  max_ticks: int = 1200) -> PtbBenchResult:
    """Measure the ptb CPU stage at ``target_live`` live particles."""
    from bench import fit_camera
    from ptb_headless import PtbSession
    from scene import Model2

    ptb_file = _resolve_ptb(ptb_path, model_path)
    model = Model2(str(model_path))
    session = PtbSession(model, max_particles=max(20000, int(target_live) * 4))
    skinned = [row for row in session.rows if row.bone > 0]
    if not skinned:
        raise PtbBenchBlocked("model has no attach slot with bone_index > 0: %s"
                              % (model_path,))
    row = skinned[0]
    data = ptb_file.read_bytes()
    if not session.select(str(row.slot), ptb_file.name, data=data):
        raise PtbBenchBlocked("ptb slot select failed: %s"
                              % (session.preview.sim_error or ptb_file.name,))

    ticks = 0
    live = session.preview.particle_counts()[1]
    while live < target_live and ticks < max_ticks:
        session.preview.run_ticks(1)
        ticks += 1
        live = session.preview.particle_counts()[1]
    target_reached = live >= target_live

    camera = fit_camera(model, view, width, height)
    for _ in range(PTB_BENCH_WARMUP_FRAMES):
        session.preview.advance(PTB_BENCH_TICKS)
        session.preview.collect(camera)

    advance_total = 0.0
    collect_total = 0.0
    lives: list[int] = []
    batches = 0
    vertices = 0
    for _ in range(max(1, int(frames))):
        start = time.perf_counter()
        session.preview.advance(PTB_BENCH_TICKS)
        advance_total += time.perf_counter() - start
        start = time.perf_counter()
        drawn = session.preview.collect(camera)
        collect_total += time.perf_counter() - start
        batches = len(drawn)
        vertices = sum(batch.vertex_count for batch in drawn)
        lives.append(session.preview.particle_counts()[1])

    count = float(max(1, int(frames)))
    records, _alive = session.preview.particle_counts()
    return PtbBenchResult(
        model=str(model_path), ptb=ptb_file.name, slot=int(row.slot),
        bone=int(row.bone), target_live=int(target_live),
        target_reached=target_reached, ticks_to_target=ticks,
        frames=int(frames), live_min=min(lives), live_max=max(lives),
        records=int(records), batches=int(batches), vertices=int(vertices),
        advance_ms=advance_total / count * 1000.0,
        collect_ms=collect_total / count * 1000.0,
        cpu_ms=(advance_total + collect_total) / count * 1000.0,
        width=int(width), height=int(height), view=str(view))


def format_lines(result: PtbBenchResult) -> list[str]:
    """``--bench`` text lines for one ptb measurement (CSV + comment)."""
    return [
        "ptb_advance_ms,ptb_collect_ms,ptb_cpu_ms,ptb_live",
        "%.4f,%.4f,%.4f,%d" % (result.advance_ms, result.collect_ms,
                               result.cpu_ms, result.live_max),
        ("# ptb_bench model=%s ptb=%s slot=%d bone=%d target_live=%d "
         "target_reached=%s ticks_to_target=%d frames=%d live=%d..%d "
         "records=%d batches=%d vertices=%d width=%d height=%d view=%s "
         "budget_ms=%.1f under_budget=%s"
         % (result.model, result.ptb, result.slot, result.bone,
            result.target_live, result.target_reached, result.ticks_to_target,
            result.frames, result.live_min, result.live_max, result.records,
            result.batches, result.vertices, result.width, result.height,
            result.view, PTB_BENCH_MAX_MS, result.under_budget)),
    ]


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", default=str(_REPO_ROOT / "models" / "bowman.bma"))
    parser.add_argument("--ptb", default=None, metavar="FILE.ptb")
    parser.add_argument("--frames", type=int, default=PTB_BENCH_FRAMES)
    parser.add_argument("--live", type=int, default=PTB_BENCH_TARGET_LIVE)
    args = parser.parse_args(argv)
    try:
        result = run_ptb_bench(args.model, ptb_path=args.ptb,
                               target_live=args.live, frames=args.frames)
    except PtbBenchBlocked as exc:
        print("BLOCKED %s" % exc)
        return 1
    for line in format_lines(result):
        print(line)
    return 0 if result.under_budget else 1


if __name__ == "__main__":
    raise SystemExit(main())
