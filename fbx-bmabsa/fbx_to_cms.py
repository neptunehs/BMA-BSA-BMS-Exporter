#!/usr/bin/env python3
"""
FBX -> CMS Converter - generate KB:CW .cms collision meshes from FBX.

Collision objects are Model nodes whose name starts with ``collision_``
(case-insensitive).  Each such object's geometry is transformed by the
Model's full world matrix, its AABB becomes one box part (cap 7).  When the
FBX has NO collision_ objects, a single whole-model AABB box is emitted
(fallback).

AABBs are computed in the SAME game space as the BMA pipeline
(``build_obj_data``): Ry180 ``(-x, y, -z)`` + ``/game_scale``.

Usage:
    python fbx_to_cms.py input.fbx [output.cms] [options]

Options:
    --game-scale N    Game scale divisor (default 75 = FBX cm to game units).
    --output PATH     Output .cms path (default: collision_<model_base>.cms
                      next to the input, matching the BMA naming convention).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, List, Optional, Tuple

# Add this directory to path so we can import cms_writer + fbx_reader
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from cms_writer import write_cms, MAX_PARTS
from fbx_reader.fbx_parse import parse as fbx_parse
from fbx_reader.fbx_interpreter import (
    FBXInterpreter,
    elem_find_first,
    _bone_name_of,
    _read_node_local_props,
    _get_transform_from_props,
    _transform_to_16,
    _mat4_mul_16,
)

AABB = Tuple[Tuple[float, float, float], Tuple[float, float, float]]


# ── FBX helpers ────────────────────────────────────────────────────


def _model_name_of(obj) -> str:
    """Pure Model name from a Model node.

    Binary FBX stores props[1] as ``"name\x00\x01Model"`` (handled by
    ``_bone_name_of``); ASCII FBX stores ``"Model::name"`` (strip the prefix).
    """
    name = _bone_name_of(obj)
    if name.startswith("Model::"):
        name = name[len("Model::"):]
    return name


def _geometry_vertices(interp: FBXInterpreter, geom_uid: int) -> List[Tuple[float, float, float]]:
    """Raw geometry vertex positions (local space) for one Geometry node."""
    geom = interp._objects.get(geom_uid)
    if geom is None or geom.id != b'Geometry':
        return []
    verts_elem = elem_find_first(geom, b'Vertices')
    if not (verts_elem and verts_elem.props):
        return []
    flat = verts_elem.props[0]
    return [(float(flat[i]), float(flat[i + 1]), float(flat[i + 2]))
            for i in range(0, len(flat) - 2, 3)]


def _model_parent_map(interp: FBXInterpreter) -> Dict[int, int]:
    """Model uid -> parent Model uid (OO connections: src=child, dst=parent)."""
    parents: Dict[int, int] = {}
    for ctype, src, dst, prop in interp._connections:
        if ctype != "OO":
            continue
        s = interp._objects.get(src)
        d = interp._objects.get(dst)
        if s is not None and d is not None and s.id == b'Model' and d.id == b'Model':
            parents[src] = dst
    return parents


def _model_world_matrix(interp: FBXInterpreter, uid: int,
                        parents: Dict[int, int],
                        cache: Dict[int, List[float]]) -> List[float]:
    """World matrix (row-major 16, T at [3,7,11]) for a Model node.

    Composition mirrors the interpreter's node_to_world used for bones
    (world = parent_world x local).
    """
    if uid in cache:
        return cache[uid]
    obj = interp._objects.get(uid)
    if obj is None:
        cache[uid] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        return cache[uid]
    props = _read_node_local_props(obj)
    t = _get_transform_from_props(props)
    local_16 = _transform_to_16(t)
    parent = parents.get(uid)
    if parent is not None and parent in interp._objects:
        world = _mat4_mul_16(_model_world_matrix(interp, parent, parents, cache), local_16)
    else:
        world = local_16
    cache[uid] = world
    return world


def _transform_point(m: List[float], p: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Row-major 16 (T at [3,7,11]) x point (column-vector convention)."""
    x, y, z = p
    return (
        m[0] * x + m[1] * y + m[2] * z + m[3],
        m[4] * x + m[5] * y + m[6] * z + m[7],
        m[8] * x + m[9] * y + m[10] * z + m[11],
    )


def _points_aabb(points: List[Tuple[float, float, float]]) -> Optional[AABB]:
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    return ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))


def _aabb_to_game_space(box: AABB, game_scale: float) -> AABB:
    """Transform an FBX-space AABB into game space (build_obj_data convention):
    Ry180 (-x, y, -z) + /game_scale.  Apply to all 8 corners and re-AABB."""
    (x0, y0, z0), (x1, y1, z1) = box
    corners = [
        (x0, y0, z0), (x0, y0, z1), (x0, y1, z0), (x0, y1, z1),
        (x1, y0, z0), (x1, y0, z1), (x1, y1, z0), (x1, y1, z1),
    ]
    gs = game_scale if game_scale else 1.0
    transformed = [(-cx / gs, cy / gs, -cz / gs) for cx, cy, cz in corners]
    return _points_aabb(transformed)  # type: ignore[return-value]


# ── Collision detection ────────────────────────────────────────────


def _collect_collision_objects(interp: FBXInterpreter) -> List[Dict]:
    """Find collision_ Model nodes and their connected Geometry uids.

    FBX connection graph: ``OO src=Geometry dst=Model`` (Geometry is the
    child, Model is the parent).  Model name at props[1]
    (``"collision_x\x00\x01Model"``, cleaned by _bone_name_of).
    """
    # Geometry uid -> owning Model uid
    geom_to_model: Dict[int, int] = {}
    for ctype, src, dst, prop in interp._connections:
        if ctype != "OO":
            continue
        s = interp._objects.get(src)
        d = interp._objects.get(dst)
        if s is None or d is None:
            continue
        if s.id == b'Geometry' and d.id == b'Model':
            geom_to_model[src] = dst
        elif d.id == b'Geometry' and s.id == b'Model':
            geom_to_model[dst] = src

    objects = []
    for geom_uid, model_uid in geom_to_model.items():
        model = interp._objects.get(model_uid)
        if model is None:
            continue
        name = _model_name_of(model)
        if not name.lower().startswith("collision_"):
            continue
        objects.append({"name": name, "geom_uid": geom_uid, "model_uid": model_uid})
    return objects


def _whole_model_aabb(interp: FBXInterpreter) -> Optional[AABB]:
    """Whole-model AABB in FBX local space (extract_mesh merged positions).

    Mirrors build_obj_data: the BMA pipeline uses mesh.positions directly
    (no per-node world transform), so the fallback box must use the same
    source.
    """
    mesh = interp.extract_mesh()
    return _points_aabb(mesh.positions)


def _collision_boxes(interp: FBXInterpreter, game_scale: float) -> List[AABB]:
    """Game-space AABB list for all collision_ objects (or whole model)."""
    objs = _collect_collision_objects(interp)
    if objs:
        parents = _model_parent_map(interp)
        cache: Dict[int, List[float]] = {}
        boxes: List[AABB] = []
        for o in objs:
            verts = _geometry_vertices(interp, o["geom_uid"])
            if not verts:
                print(f"[warn] collision object {o['name']} has no geometry - skipped")
                continue
            m = _model_world_matrix(interp, o["model_uid"], parents, cache)
            world_pts = [_transform_point(m, p) for p in verts]
            aabb = _points_aabb(world_pts)
            if aabb is None:
                continue
            boxes.append(_aabb_to_game_space(aabb, game_scale))
        if boxes:
            return boxes[:MAX_PARTS]
        print("[warn] collision_ objects found but none produced geometry - "
              "falling back to whole-model AABB")
    else:
        print("[info] No collision_ objects - using whole-model AABB")

    aabb = _whole_model_aabb(interp)
    if aabb is None:
        return []
    return [_aabb_to_game_space(aabb, game_scale)]


# ── Main ───────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert FBX to KB:CW .cms collision mesh (collision_ objects "
                    "or whole-model AABB fallback)",
    )
    parser.add_argument("input", help="Source FBX file")
    parser.add_argument("--output", default="",
                        help="Output .cms path (default: collision_<model_base>.cms "
                             "next to the input)")
    parser.add_argument("--game-scale", type=float, default=75.0,
                        help="Game scale divisor (default: 75 = FBX cm to game "
                             "units; must match the BMA --game-scale)")
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input FBX not found: {args.input}", file=sys.stderr)
        return 1

    print(f"[info] Parsing FBX: {args.input} ...")
    try:
        root_elem, fbx_version = fbx_parse(args.input)
    except Exception as e:
        print(f"[error] Failed to parse FBX: {e}", file=sys.stderr)
        return 1
    interp = FBXInterpreter(root_elem, fbx_version)

    boxes = _collision_boxes(interp, args.game_scale)
    if not boxes:
        print("[error] No geometry found in FBX - cannot build collision",
              file=sys.stderr)
        return 1

    out = args.output
    if not out:
        model_base = os.path.splitext(os.path.basename(args.input))[0]
        out = os.path.join(os.path.dirname(args.input),
                           f"collision_{model_base}.cms")
    write_cms(out, boxes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
