#!/usr/bin/env python3
"""BMA Viewer 2 command line entry + M4 Tk App.

Headless: ``--render-png`` renders one offscreen PNG; CLI is unchanged (M1-M3).
If neither GUI nor headless output is requested, open the M4 Tk App (Present
D3D9 child + tabs + playback + i18n).  See frontend/bma-viewer2.md §3/§9.3.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent
_LIB = _HERE / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from bench import VIEWS, render_png  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?",
                        help="Input .bma or .bms model (omit to pick a file)")
    parser.add_argument("--render-png", metavar="OUT.png",
                        help="Render one offscreen PNG and exit")
    parser.add_argument("--bsa", metavar="FILE",
                        help="Animate a BMA with this BSA file (not valid for BMS)")
    parser.add_argument("--frame", type=int, default=0, metavar="N",
                        help="BSA frame index for headless render (default: 0)")
    parser.add_argument("--view", choices=VIEWS, default="iso",
                        help="Y-up camera preset (default: iso)")
    parser.add_argument("--zoom", type=float, default=100.0, metavar="PCT",
                        help="Zoom percentage; 100=best fit, 200=2x model size")
    parser.add_argument("--cell", type=int, default=1024, metavar="N",
                        help="Square PNG edge in pixels (headless); M4 ground-grid "
                             "cell count/extent (editor line spacing stays 16 units)")
    parser.add_argument("--export-json", action="store_true",
                        help="Export existing groups/material/bone data; never fabricate a BMS skeleton")
    diag = parser.add_mutually_exclusive_group()
    diag.add_argument("--group", type=int, metavar="N",
                      help="Diagnostic group coloring; N highlights that group index")
    diag.add_argument("--mat", type=int, metavar="N",
                      help="Diagnostic material coloring; N highlights that material index")
    parser.add_argument("--fit-material", type=int, metavar="N",
                        help="Fit the camera to the vertices of material N only; "
                             "keeps A/B cameras identical when one file adds an "
                             "offset overlay copy")
    parser.add_argument("--bench", action="store_true",
                        help="Headless fixed-frame benchmark; print palette_ms,draw_ms,present_ms,fps "
                             "at 1280x800 for 3 models")
    parser.add_argument("--frames", type=int, default=60, metavar="N", help="Bench frame count")
    parser.add_argument("--ptb-bench", nargs="?", const="", metavar="FILE.ptb",
                        help="With --bench: measure the ptb CPU stage at 1000 live particles "
                             "(default workload atoms/neutral/lava_golem/lavagolem_skin_emission.ptb)")
    parser.add_argument("--ptb-bench-frames", type=int, default=60, metavar="N",
                        help="ptb CPU bench frame count (default 60; independent of --frames)")
    parser.add_argument("--montage", metavar="OUT.png",
                        help="Render front/side/top/iso 2x2 montage PNG (each cell --cell px); atomic write")
    parser.add_argument("--offscreen", action="store_true",
                        help="Bench only: use an offscreen render target instead of Present "
                             "(marks present_ms n/a-offscreen); --render-png/--montage are always offscreen")
    parser.add_argument("--texture-source", choices=("local", "game"), default="local",
                        help="Texture lookup: local = next to the model + bundled textures/ "
                             "(default); game = engine read order through the bundled lookup")
    parser.add_argument("--game-dir", metavar="DIR",
                        help="Game install root for --texture-source game (validated: "
                             "a supported game executable + data/ or sessions/*)")
    parser.add_argument("--game-session", metavar="NAME",
                        help="Session folder under <game>/sessions for --texture-source game "
                             "(default: live pair from data/app.ini)")
    parser.add_argument("--gpu-dll", metavar="PATH",
                        help="Explicit d3d9.dll path (system or game DXVK)")
    parser.add_argument("--alpha-test", action="store_true",
                        help="Viewer override: enable alpha test and apply material alpharef (default off)")
    parser.add_argument("--fog", action="store_true",
                        help="Enable the labelled editor-constants-debug height-fog path (default off)")
    parser.add_argument("--atom", metavar="FILE.atom",
                        help="Read the .atom attachments{0/1{...}} particle list (read-only)")
    parser.add_argument("--slot-ptb", metavar="N=FILE.ptb", action="append",
                        default=[], help="Override/repeat: attach FILE.ptb to slot N (0..8) or root")
    parser.add_argument("--ptb-dir", metavar="DIR", action="append", default=[],
                        help="Extra directory to resolve .ptb / texture / mesh names")
    parser.add_argument("--ptb-kfs", metavar="FILE.kfs", action="append", default=[],
                        help="Read .ptb/texture members from this .kfs (zip) archive, read-only")
    parser.add_argument("--ptb-slot", metavar="N|root",
                        help="Headless/GUI initial slot to preview (from --atom or --slot-ptb)")
    parser.add_argument("--ptb-name", metavar="NAME",
                        help="Headless/GUI initial .ptb to play for the selected slot")
    parser.add_argument("--ptb-ticks", type=int, default=0, metavar="N",
                        help="Advance the ptb simulation N ticks before a headless render")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    wants_headless = (bool(args.render_png) or args.bench or args.export_json
                      or bool(args.montage))
    if not args.file and (wants_headless or args.bsa or args.frame or args.atom):
        print("a model file is required for headless output / --bsa / --atom",
              file=sys.stderr)
        return 2
    # No file = viewer 1 style launch: open the window and let the Open button
    # pick a model.  Double-click must not dead-end in a modal file dialog.
    model_path = Path(args.file) if args.file else None
    if model_path is not None and not model_path.is_file():
        print("model not found: %s" % model_path, file=sys.stderr)
        return 1
    if args.bsa is not None and not Path(args.bsa).is_file():
        print("BSA not found: %s" % args.bsa, file=sys.stderr)
        return 1
    if args.frame != 0 and args.bsa is None:
        print("--frame requires --bsa", file=sys.stderr)
        return 2
    if args.atom is not None and not Path(args.atom).is_file():
        print("atom not found: %s" % args.atom, file=sys.stderr)
        return 1
    if args.game_dir and args.texture_source != "game":
        print("--game-dir requires --texture-source game", file=sys.stderr)
        return 2
    if args.game_session and args.texture_source != "game":
        print("--game-session requires --texture-source game", file=sys.stderr)
        return 2
    texture_resolver = None
    if model_path is not None:
        try:
            from game_lookup import build_resolver
            texture_resolver = build_resolver(
                args.texture_source, model_path, args.game_dir, args.game_session)
        except Exception as exc:
            print("texture source: %s: %s" % (type(exc).__name__, exc),
                  file=sys.stderr)
            return 2
    args.texture_resolver = texture_resolver
    try:
        from ptb_headless import parse_slot_ptb
        slot_ptb = parse_slot_ptb(args.slot_ptb)
    except Exception as exc:
        print("bad --slot-ptb: %s" % exc, file=sys.stderr)
        return 2

    if wants_headless:
        return _run_headless(args, model_path, slot_ptb)

    # M4: launch Tk App.
    try:
        import tkinter as tk
    except Exception as exc:  # pragma: no cover - tkinter always present on Windows
        print("Tk unavailable: %s" % exc, file=sys.stderr)
        return 2
    try:
        from ui import Viewer2App
    except Exception as exc:
        print("M4 UI unavailable: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    root = tk.Tk()
    app = Viewer2App(root,
                     model_path=str(model_path) if model_path is not None else None,
                     bsa_path=args.bsa, gpu_dll=args.gpu_dll,
                     offscreen=args.offscreen, cell=args.cell,
                     view=args.view, zoom_pct=args.zoom,
                     atom_path=args.atom, slot_ptb=slot_ptb,
                     ptb_dirs=args.ptb_dir, ptb_kfs=args.ptb_kfs,
                     texture_resolver=texture_resolver)
    if args.ptb_slot:
        app.select_ptb_slot(args.ptb_slot, args.ptb_name)
    root.protocol("WM_DELETE_WINDOW", lambda: (app.shutdown(), root.destroy()))
    root.mainloop()
    return 0


def _diagnostic_shading(args) -> tuple[str, int | None]:
    """Map ``--group N`` / ``--mat N`` to the diagnostic shading path."""
    if args.mat is not None:
        return "material", args.mat
    if args.group is not None:
        return "group", args.group
    return "texture", None


def _run_headless(args, model_path: Path, slot_ptb: dict) -> int:
    if args.export_json:
        return _run_export_json(args, model_path)
    if args.bench:
        return _run_bench(args, model_path)
    if args.montage:
        return _run_montage(args, model_path)
    ptb_requested = bool(args.atom or slot_ptb or args.ptb_slot or args.ptb_name)
    if ptb_requested:
        return _run_ptb_png(args, model_path, slot_ptb)
    try:
        shading_mode, highlight_index = _diagnostic_shading(args)
        result = render_png(
            model_path, args.render_png, view=args.view,
            zoom_pct=args.zoom, cell=args.cell, offscreen=args.offscreen,
            dll_path=args.gpu_dll, bsa_path=args.bsa, frame=args.frame,
            alpha_test_override=args.alpha_test, fog_enabled=args.fog,
            shading_mode=shading_mode, highlight_index=highlight_index,
            fit_material=args.fit_material,
            texture_resolver=getattr(args, "texture_resolver", None))
    except Exception as exc:
        print("render failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    for line in result.status:
        print(line)
    print("[ok] PNG %dx%d -> %s" % (result.width, result.height, result.path))
    return 0


def _run_ptb_png(args, model_path: Path, slot_ptb: dict) -> int:
    """Headless render with the attach-point ptb pass (spec frontend/bma-viewer2.md §13)."""
    from ptb_headless import render_png as render_ptb_png
    try:
        path, frame = render_ptb_png(
            model_path, args.render_png, atom_path=args.atom,
            slot_ptb=slot_ptb, preview_slot=args.ptb_slot,
            ptb_name=args.ptb_name, bsa_path=args.bsa, frame=args.frame,
            ticks=args.ptb_ticks, view=args.view, zoom_pct=args.zoom,
            cell=args.cell, dll_path=args.gpu_dll,
            ptb_dirs=args.ptb_dir, ptb_kfs=args.ptb_kfs,
            texture_resolver=getattr(args, "texture_resolver", None))
    except Exception as exc:
        print("ptb render failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    for line in frame.status:
        print(line)
    print("[ok] PNG %dx%d -> %s (ptb vertices=%d)"
          % (frame.width, frame.height, path, frame.vertices))
    return 0


def _run_export_json(args, model_path: Path) -> int:
    import json
    from scene import Model2
    try:
        model = Model2(model_path, texture_resolver=getattr(args, "texture_resolver", None))
    except Exception as exc:
        print("load failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    # Never fabricate a BMS skeleton.
    out = {
        "path": str(model_path), "is_bma": bool(model.is_bma),
        "nvert": int(model.nvert), "ntris": int(model.ntris),
        "ngroups": int(model.ngroups), "nbone": int(model.nbone),
        "groups": [list(g) for g in model.groups],
        "materials": model.materials,
        "bone_names": list(model.bone_names),
        "tex_names": list(model.tex_names),
    }
    json.dump(out, sys.stdout, ensure_ascii=False, default=str, indent=1)
    sys.stdout.write("\n")
    return 0


def _run_montage(args, model_path: Path) -> int:
    from bench import render_montage
    try:
        shading_mode, highlight_index = _diagnostic_shading(args)
        result = render_montage(
            model_path, args.montage, cell=args.cell, zoom_pct=args.zoom,
            offscreen=args.offscreen, dll_path=args.gpu_dll, bsa_path=args.bsa,
            frame=args.frame, alpha_test_override=args.alpha_test,
            fog_enabled=args.fog,
            shading_mode=shading_mode, highlight_index=highlight_index,
            fit_material=args.fit_material,
            texture_resolver=getattr(args, "texture_resolver", None))
    except Exception as exc:
        print("montage failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    for line in result.status:
        print(line)
    print("[ok] montage %dx%d -> %s" % (result.width, result.height, result.path))
    return 0


def _run_bench(args, model_path: Path) -> int:
    """M5 real headless benchmark.  No fabricated numbers; BLOCKED if D3D9 down."""
    import json
    from bench import (BENCH_MODEL_COUNT, BENCH_WIDTH, BENCH_HEIGHT, BenchBlocked,
                       resolve_bench_models, run_benchmark)
    print("# bench: real measurement; no fabricated numbers", flush=True)
    try:
        models = resolve_bench_models(model_path, count=BENCH_MODEL_COUNT)
    except Exception as exc:
        print("palette_ms,draw_ms,present_ms,fps", flush=True)
        print("BLOCKED bench model resolution failed: %s: %s" % (type(exc).__name__, exc),
              file=sys.stderr)
        print(json.dumps({"blocked": True, "reason": "model-resolution",
                          "detail": "%s: %s" % (type(exc).__name__, exc),
                          "width": BENCH_WIDTH, "height": BENCH_HEIGHT,
                          "frames": args.frames}), flush=True)
        return 1
    # The ptb CPU stage needs no D3D9 device, so it is measured before the GPU
    # table: a device-lost desktop must not hide the attach-ptb CPU number.
    ptb_payload = None
    if args.ptb_bench is not None:
        ptb_payload = _print_ptb_bench(args, models[0])
    try:
        report = run_benchmark(
            models, frames=args.frames, view=args.view, zoom_pct=args.zoom,
            dll_path=args.gpu_dll, offscreen=args.offscreen,
            bsa_path=args.bsa, frame=args.frame,
            texture_resolver=getattr(args, "texture_resolver", None))
    except BenchBlocked as exc:
        print("palette_ms,draw_ms,present_ms,fps", flush=True)
        print("BLOCKED %s" % exc, file=sys.stderr)
        blocked = {"blocked": True, "reason": "D3D9-unavailable",
                   "detail": str(exc), "width": BENCH_WIDTH,
                   "height": BENCH_HEIGHT, "frames": args.frames}
        if ptb_payload is not None:
            blocked["ptb_bench"] = ptb_payload
        print(json.dumps(blocked), flush=True)
        return 1
    except Exception as exc:
        print("palette_ms,draw_ms,present_ms,fps", flush=True)
        print("BLOCKED bench failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        blocked = {"blocked": True, "reason": type(exc).__name__,
                   "detail": str(exc), "width": BENCH_WIDTH,
                   "height": BENCH_HEIGHT, "frames": args.frames}
        if ptb_payload is not None:
            blocked["ptb_bench"] = ptb_payload
        print(json.dumps(blocked), flush=True)
        return 1

    print("# conditions %s" % json.dumps(report.conditions, sort_keys=True), flush=True)
    print("# device %s" % json.dumps(report.device, sort_keys=True), flush=True)
    print("# width=%d height=%d frames=%d models=%d backend=%s view=%s offscreen=%s"
          % (report.width, report.height, report.frames, report.model_count,
             report.backend, report.view, report.offscreen), flush=True)
    print("palette_ms,draw_ms,present_ms,fps", flush=True)
    for m in report.models:
        print("# model=%s nvert=%d ntris=%d nbone=%d palette_frames=%d "
              "palette_ms_total=%.4f draw_ms_total=%.4f present_ms_total=%.4f "
              "wall_ms_total=%.4f present_status=%s"
              % (m.model, m.nvert, m.ntris, m.nbone, m.palette_frames,
                 m.palette_ms_total, m.draw_ms_total, m.present_ms_total,
                 m.wall_ms_total, m.present_status), flush=True)
        print(_csv4(m), flush=True)
        present = m.present_ms
        print("# model=%s palette_ms=%.4f skin_ms=%.4f draw_ms=%.4f present_ms=%s fps=%.4f"
              % (m.model, m.palette_ms, m.skin_ms, m.draw_ms, present, m.fps), flush=True)
        print("# model=%s present_note=%s" % (m.model, m.present_note), flush=True)
    payload = report.as_dict()
    if ptb_payload is not None:
        payload["ptb_bench"] = ptb_payload
    print(json.dumps(payload, sort_keys=True), flush=True)
    return 0


def _print_ptb_bench(args, model_path):
    """Emit the attach-ptb CPU measurement inside the same --bench output."""
    from ptb_bench import PtbBenchBlocked, format_lines, run_ptb_bench
    try:
        result = run_ptb_bench(model_path, ptb_path=args.ptb_bench or None,
                               frames=args.ptb_bench_frames)
    except PtbBenchBlocked as exc:
        print("BLOCKED ptb_bench: %s" % exc, flush=True)
        return {"blocked": True, "reason": str(exc)}
    except Exception as exc:
        print("BLOCKED ptb_bench: %s: %s" % (type(exc).__name__, exc), flush=True)
        return {"blocked": True, "reason": "%s: %s" % (type(exc).__name__, exc)}
    for line in format_lines(result):
        print(line, flush=True)
    return result.as_dict()


def _csv4(m) -> str:
    present = m.present_ms if isinstance(m.present_ms, str) else "%.4f" % float(m.present_ms)
    return "%.4f,%.4f,%s,%.4f" % (m.palette_ms, m.draw_ms, present, m.fps)


if __name__ == "__main__":
    raise SystemExit(main())
