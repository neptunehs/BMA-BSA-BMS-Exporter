#!/usr/bin/env python3
"""
CMS Writer - write King's Bounty: Crossworlds .cms (collision mesh) files.

The .cms format (ColMesh_t) is an optional engine capability: units only get
collision when a ``collision_<model>.cms`` file exists next to the BMA (or is
referenced via atom ``colmesh=``).  The box generator mirrors the byte layout
of the original box-style files (collision_ice_dragon.cms / goblin_shaman.cms,
469 B): 8 corner positions / 12 triangle records / 1 face / 1 part / real AABB.

Format spec: ``.trellis/spec/backend/cms-format.md`` (evidence anchors:
sub_81A890 IDA C 2776952, sub_819B40 2776169, sub_819890 2776058,
label_hash("ColMesh_t") = 0x4BD5).

Usage:
    python cms_writer.py output.cms --box "x0,y0,z0,x1,y1,z1" [--box ...]
    python cms_writer.py --self-test

Options:
    --box "x0,y0,z0,x1,y1,z1"   One AABB in game space (repeatable, cap 7 parts).
    --self-test                 Round-trip verification (write → read → compare).
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
from typing import List, Tuple

# Engine label hash: lowercase char, rotate by pos%32, XOR accumulate.
# Same algorithm as bma_writer.py:label_hash.
def label_hash(s: str) -> int:
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1f
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h

CMS_VERSION = 0x00020002          # MAKE_ARCHIVE_VERSION(2,2) - 1390/1390 valid originals
CMS_LABEL = label_hash("ColMesh_t")  # 0x4BD5

# Byte-verified original-file constants (cms-format.md §1.1/§2):
CMS_PART_INDEX = 2                # 1390/1390 original files use 2
CMS_FACE_FLAG = 1                 # task "+32 = 1"; engine accepts 1 or 0xFFFFFFFF
                                  # (box files store 0xFFFFFFFF at file+32, complex
                                  # files store 1; both load — the reader
                                  # deserializes the full face data in read mode,
                                  # collision queries rely on the coarse bounds,
                                  # cms-format.md §3)
MAX_PARTS = 7                     # PRD: multi-object cap

AABB = Tuple[Tuple[float, float, float], Tuple[float, float, float]]


def _corner_order(box: AABB) -> List[Tuple[float, float, float]]:
    """8 corners of an AABB in the original box-file order.

    Bottom ring (min.y) 0-3 then top ring (max.y) 4-7; within a ring the
    x/z order is (min.x,min.z), (min.x,max.z), (max.x,max.z), (max.x,min.z) -
    matches goblin_shaman.cms position-pool order.
    """
    (x0, y0, z0), (x1, y1, z1) = box
    return [
        (x0, y0, z0), (x0, y0, z1), (x1, y0, z1), (x1, y0, z0),
        (x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1),
    ]


def _box_records() -> List[Tuple[int, int, int]]:
    """12 triangle records (3 position-pool indices each) for one box.

    Pattern (2 per face, quad corners a,b,c,d → (a,b,c),(c,d,a)) - exactly the
    goblin_shaman.cms record pattern.  The 4th u16 (w) is the descending
    counter nv-1-i, written by _box_part; it is NOT ignored — the engine's
    sub_81A420 uses the FIRST record's w as group count ((w>>3)+1) and loop
    upper bound (w+1 records).  See cms-format.md §1.2 (2026-11-28 correction),
    IDA C sub_81A420 2776770/2776801-2776822 + ASM 1585930/1586028.
    """
    return [
        (0, 1, 2), (2, 3, 0),   # bottom (y=min)
        (4, 5, 6), (6, 7, 4),   # top (y=max)
        (0, 3, 5), (5, 4, 0),   # -Z
        (3, 2, 6), (6, 5, 3),   # +X
        (2, 1, 7), (7, 6, 2),   # +Z
        (1, 0, 4), (4, 7, 1),   # -X
    ]


def _box_planes(box: AABB) -> List[Tuple[float, float, float, float]]:
    """6 outward plane equations (a,b,c,d): a·x+b·y+c·z+d = 0, (a,b,c) unit
    outward normal (cms-format.md §2)."""
    (x0, y0, z0), (x1, y1, z1) = box
    return [
        (1.0, 0.0, 0.0, -x1),   # +X
        (-1.0, 0.0, 0.0, x0),   # -X
        (0.0, 1.0, 0.0, -y1),   # +Y
        (0.0, -1.0, 0.0, y0),   # -Y
        (0.0, 0.0, 1.0, -z1),   # +Z
        (0.0, 0.0, -1.0, z0),   # -Z
    ]


def _build_face(box: AABB) -> bytes:
    """One 212-byte face for a box (cms-format.md §2).

    File layout (contiguous):
      +0    16 B prefix (0,1,0,0 floats)
      +16   12 B box center
      +28    4 B flag u32 (writer: 1; originals: radius float / idx pattern)
      +32   16 B index fields (writer: -1,-1,-1,0 — 0 would make
            sub_81A420 recurse infinitely via sub_818840 pointer conversion)
      +48    8 B v2.2 extra (writer: 0)
      +56   60 B legacy (writer: 0)
      +116  96 B 6×16 B plane equations
    """
    (x0, y0, z0), (x1, y1, z1) = box
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    cz = (z0 + z1) * 0.5
    prefix = struct.pack("<4f", 0.0, 1.0, 0.0, 0.0)
    center = struct.pack("<3f", cx, cy, cz)
    flag = struct.pack("<I", CMS_FACE_FLAG)
    idx_fields = struct.pack("<4i", -1, -1, -1, 0)
    pad = bytes(8 + 60)  # v2.2 extra + legacy = 68 B
    planes = b"".join(struct.pack("<4f", *p) for p in _box_planes(box))
    return prefix + center + flag + idx_fields + pad + planes


def _box_part(box: AABB) -> bytes:
    """Serialize one part: header (index/nv/nf/nx) + records + face + pool."""
    nv, nf, nx = 12, 1, 8
    header = struct.pack("<4I", CMS_PART_INDEX, nv, nf, nx)

    records = b""
    for i, tri in enumerate(_box_records()):
        # 4th u16 = nv-1-i (descending counter). Writing 0 makes sub_81A420
        # process only 1 record / build 1 group -> degenerate collision.
        records += struct.pack("<4H", tri[0], tri[1], tri[2], nv - 1 - i)

    face = _build_face(box)

    pool = b"".join(struct.pack("<3f", *c) for c in _corner_order(box))
    return header + records + face + pool


def write_cms(path: str, boxes: List[AABB]) -> None:
    """Write one .cms file from a list of AABBs (min,max tuples, game space).

    Each box → one part (8 corners / 12 triangle records / 1 face / 8-pool).
    part_index = 2, face flag = 1 (PRD "+32 = 1");
    bounds = real AABB (4th float 0).  Parts capped at 7 (PRD).
    """
    boxes = boxes[:MAX_PARTS]
    num_parts = len(boxes)
    if num_parts == 0:
        print("[error] write_cms: at least one box required", file=sys.stderr)
        sys.exit(1)

    total_verts = num_parts * 12
    header = struct.pack("<4I", CMS_VERSION, CMS_LABEL, total_verts, num_parts)

    parts = b"".join(_box_part(b) for b in boxes)

    # Tail: has_more=0 + real AABB bounds (min 4×f32, max 4×f32).
    all_min = [min(b[0][i] for b in boxes) for i in range(3)]
    all_max = [max(b[1][i] for b in boxes) for i in range(3)]
    tail = bytes([0]) + struct.pack("<4f", *all_min, 0.0) \
        + struct.pack("<4f", *all_max, 0.0)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(header + parts + tail)
    print(f"[ok] Wrote {path} ({num_parts} part(s), "
          f"{len(header + parts + tail)} bytes)")


# ── Self-test ──────────────────────────────────────────────────────

def _self_test() -> int:
    """Round-trip verification: write a known box set → read back → compare."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from cms_reader import read_cms

    boxes: List[AABB] = [
        ((-0.5, 0.0, -0.5), (0.5, 1.8, 0.5)),
        ((-1.0, 0.0, -1.0), (1.0, 0.8, 1.0)),
    ]
    path = os.path.join(os.environ.get("TEMP", "."), "_cms_selftest.cms")
    write_cms(path, boxes)
    data = read_cms(path)

    ok = True
    def check(name: str, cond: bool) -> None:
        nonlocal ok
        if not cond:
            ok = False
            print(f"[error] self-test FAIL: {name}")

    check("version", data["version"] == CMS_VERSION)
    check("label", data["label"] == CMS_LABEL)
    check("total_verts", data["total_verts"] == 24)
    check("num_parts", data["num_parts"] == 2)
    for pi, part in enumerate(data["parts"]):
        check(f"part{pi}.index", part["index"] == CMS_PART_INDEX)
        check(f"part{pi}.num_verts", part["num_verts"] == 12)
        check(f"part{pi}.num_faces", part["num_faces"] == 1)
        check(f"part{pi}.num_extra", part["num_extra"] == 8)
        check(f"part{pi}.records", len(part["records"]) == 12)
        check(f"part{pi}.record_w_descending",
              [r[3] for r in part["records"]] == list(range(11, -1, -1)))
        check(f"part{pi}.extra", len(part["extra"]) == 8)
        check(f"part{pi}.planes", len(part["faces"][0]["planes"]) == 6)
        # Face idx fields must be -1,-1,-1,0 — 0 self-pointers crash the engine
        # (sub_818840 → sub_81A420 infinite recursion, 2026-08-05).
        check(f"part{pi}.idx_fields",
              part["faces"][0]["idx_fields"] == [0xFFFFFFFF, 0xFFFFFFFF,
                                                 0xFFFFFFFF, 0])
        # Pool corners must reproduce the input AABB
        xs = [p[0] for p in part["extra"]]
        ys = [p[1] for p in part["extra"]]
        zs = [p[2] for p in part["extra"]]
        tol = 1e-6
        check(f"part{pi}.pool_min", all(abs(a - b) < tol for a, b in
                                         zip((min(xs), min(ys), min(zs)), boxes[pi][0])))
        check(f"part{pi}.pool_max", all(abs(a - b) < tol for a, b in
                                         zip((max(xs), max(ys), max(zs)), boxes[pi][1])))
    check("has_more", data["has_more"] == 0)
    check("bounds_min", all(abs(a - b) < tol for a, b in zip(data["bounds_min"][:3], (-1.0, 0.0, -1.0))))
    check("bounds_max", all(abs(a - b) < tol for a, b in zip(data["bounds_max"][:3], (1.0, 1.8, 1.0))))

    if ok:
        print("[ok] Self-test passed (round-trip read-back matches input boxes)")
        os.remove(path)
        return 0
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Write KB:CW .cms collision mesh files (box generator)",
    )
    parser.add_argument("output", nargs="?", help="Output .cms file path")
    parser.add_argument("--box", action="append", default=[],
                        help="AABB as x0,y0,z0,x1,y1,z1 (game space; repeatable, "
                             "cap 7 parts)")
    parser.add_argument("--self-test", action="store_true",
                        help="Run round-trip verification and exit")
    args = parser.parse_args()

    if args.self_test:
        return _self_test()

    if not args.output:
        parser.error("output path required (or use --self-test)")

    boxes: List[AABB] = []
    for raw in args.box:
        vals = [float(v) for v in raw.split(",")]
        if len(vals) != 6:
            parser.error(f"--box expects x0,y0,z0,x1,y1,z1, got: {raw}")
        boxes.append(((vals[0], vals[1], vals[2]), (vals[3], vals[4], vals[5])))

    write_cms(args.output, boxes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
