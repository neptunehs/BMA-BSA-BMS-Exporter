#!/usr/bin/env python3
"""
GLB/glTF → CMS Converter - generate KB:CW.cms collision meshes from GLB.

Collision objects are nodes whose ``name`` starts with ``collision_``
(case-insensitive) and reference a ``mesh``. Each such node's mesh is
transformed by the node's world matrix, its AABB becomes one box part
(cap 7). When the GLB has NO collision_ nodes, a single whole-model AABB
box is emitted (fallback).

AABBs are computed in the SAME game space as the GLB BMA pipeline
(``build_obj_data``): S ``(x, y, -z)`` + ``÷game_scale`` (2026-09-28).

Usage:
 python glb_to_cms.py input.glb [output.cms] [options]

Options:
 --game-scale N Game scale divisor (default 0.75 = glTF metres to game
 units; must match glb_to_bma --game-scale).
 --output PATH Output.cms path (default: collision_<model_base>.cms
 next to the input, matching the BMA naming convention).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, List, Optional, Tuple

# Add to path so we can import cms_writer + glb_reader
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from cms_writer import write_cms, MAX_PARTS
from glb_reader import GlbError, read_glb, read_acc

AABB = Tuple[Tuple[float, float, float], Tuple[float, float, float]]


# ── glTF helpers ───────────────────────────────────────────────────


def _gltf_node_local(node: dict) -> List[float]:
    """Node local matrix as 16 floats COLUMN-major (glTF native).

 Prefers ``node.matrix``; otherwise composes TRS
 (translation · rotation · scale, glTF 2.0 spec).
 """
    m = node.get("matrix")
    if m is not None:
        return [float(v) for v in m]

    t = node.get("translation", [0.0, 0.0, 0.0])
    r = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = node.get("scale", [1.0, 1.0, 1.0])
    qx, qy, qz, qw = (float(v) for v in r)

    # Column-major 3×3 rotation from quaternion
    xx, xy, xz = qx * qx, qx * qy, qx * qz
    yy, yz = qy * qy, qy * qz
    zz = qz * qz
    xw, yw, zw = qx * qw, qy * qw, qz * qw
    m = [
        1 - 2 * (yy + zz), 2 * (xy + zw), 2 * (xz - yw), 0,
        2 * (xy - zw), 1 - 2 * (xx + zz), 2 * (yz + xw), 0,
        2 * (xz + yw), 2 * (yz - xw), 1 - 2 * (xx + yy), 0,
        float(t[0]), float(t[1]), float(t[2]), 1,
    ]
    # Apply scale along rotation columns
    sx, sy, sz = (float(v) for v in s)
    for col in range(3):
        m[col * 4 + 0] *= sx
        m[col * 4 + 1] *= sy
        m[col * 4 + 2] *= sz
    return m


def _gltf_mat_mul(a: List[float], b: List[float]) -> List[float]:
    """4×4 matrix multiply (column-major): result = a · b."""
    out = [0.0] * 16
    for r in range(4):
        for c in range(4):
            out[c * 4 + r] = sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4))
    return out


def _gltf_node_world(gltf: dict, idx: int,
                     cache: Dict[int, List[float]]) -> List[float]:
    """Node world matrix (column-major) via parent chain."""
    if idx in cache:
        return cache[idx]
    nodes = gltf.get("nodes", [])
    node = nodes[idx] if idx < len(nodes) else {}
    local = _gltf_node_local(node)
    parent = None
    for pi, pnode in enumerate(nodes):
        if idx in pnode.get("children", []):
            parent = pi
            break
    if parent is not None:
        world = _gltf_mat_mul(_gltf_node_world(gltf, parent, cache), local)
    else:
        world = local
    cache[idx] = world
    return world


def _gltf_transform_point(m: List[float], p: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """Column-major 4×4 × point."""
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _mesh_positions(gltf: dict, buf: bytes, mesh_idx: int) -> List[Tuple[float, float, float]]:
    """Raw POSITION data of one glTF mesh (all primitives merged, local space)."""
    meshes = gltf.get("meshes", [])
    if mesh_idx >= len(meshes):
        return []
    pts: List[Tuple[float, float, float]] = []
    for prim in meshes[mesh_idx].get("primitives", []):
        attrs = prim.get("attributes", {})
        if "POSITION" not in attrs:
            continue
        pos = read_acc(gltf, attrs["POSITION"], buf)
        pts.extend((float(p[0]), float(p[1]), float(p[2])) for p in pos)
    return pts


def _points_aabb(points: List[Tuple[float, float, float]]) -> Optional[AABB]:
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    return ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))


def _aabb_to_game_space(box: AABB, game_scale: float) -> AABB:
    """Transform a glTF-space AABB into game space (build_obj_data convention):
 S = diag(1,1,-1) mirror (x, y, -z) + ÷game_scale (2026-09-28 RH→LH).
 Apply to all 8 corners and re-AABB."""
    (x0, y0, z0), (x1, y1, z1) = box
    corners = [
        (x0, y0, z0), (x0, y0, z1), (x0, y1, z0), (x0, y1, z1),
        (x1, y0, z0), (x1, y0, z1), (x1, y1, z0), (x1, y1, z1),
    ]
    gs = game_scale if game_scale else 1.0
    transformed = [(cx / gs, cy / gs, -cz / gs) for cx, cy, cz in corners]
    return _points_aabb(transformed)  # type: ignore[return-value]


# ── Collision detection ────────────────────────────────────────────


def _collision_boxes(gltf: dict, buf: bytes, game_scale: float) -> List[AABB]:
    """Game-space AABB list for all collision_ nodes (or whole model)."""
    nodes = gltf.get("nodes", [])
    coll_nodes = [
        (i, n) for i, n in enumerate(nodes)
        if n.get("name", "").lower().startswith("collision_")
        and "mesh" in n
    ]

    if coll_nodes:
        cache: Dict[int, List[float]] = {}
        boxes: List[AABB] = []
        for idx, node in coll_nodes:
            pts = _mesh_positions(gltf, buf, node["mesh"])
            if not pts:
                print(f"[warn] collision node {node['name']} has no POSITION - skipped")
                continue
            m = _gltf_node_world(gltf, idx, cache)
            world_pts = [_gltf_transform_point(m, p) for p in pts]
            aabb = _points_aabb(world_pts)
            if aabb is None:
                continue
            boxes.append(_aabb_to_game_space(aabb, game_scale))
        if boxes:
            return boxes[:MAX_PARTS]
        print("[warn] collision_ nodes found but none produced geometry - "
              "falling back to whole-model AABB")
    else:
        print("[info] No collision_ nodes - using whole-model AABB")

    # Whole-model fallback: merge all meshes' raw POSITION local frame.
    # (2026-09-06: glb_to_bma._extract_mesh now bakes node worlds;
    # this fallback intentionally stays raw-local — bake here as follow-up
    # if non-identity mesh nodes ever feed the CMS path.)
    all_pts: List[Tuple[float, float, float]] = []
    for mi in range(len(gltf.get("meshes", []))):
        all_pts.extend(_mesh_positions(gltf, buf, mi))
    aabb = _points_aabb(all_pts)
    if aabb is None:
        return []
    return [_aabb_to_game_space(aabb, game_scale)]


# ── Main ───────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert GLB/glTF to KB:CW .cms collision mesh "
                    "(collision_ nodes or whole-model AABB fallback)",
    )
    parser.add_argument("input", help="Source GLB/glTF file")
    parser.add_argument("--output", default="",
                        help="Output .cms path (default: collision_<model_base>.cms "
                             "next to the input)")
    parser.add_argument("--game-scale", type=float, default=0.75,
                        help="Game scale divisor (default: 0.75 = glTF metres "
                             "to game units; must match glb_to_bma --game-scale)")
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f"[error] Input GLB not found: {args.input}", file=sys.stderr)
        return 1

    print(f"[info] Parsing GLB: {args.input} ...")
    try:
        gltf, buf = read_glb(args.input)
    except GlbError as e:
        print(f"[error] Failed to parse GLB: {e}", file=sys.stderr)
        return 1

    boxes = _collision_boxes(gltf, buf, args.game_scale)
    if not boxes:
        print("[error] No geometry found in GLB - cannot build collision",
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
