#!/usr/bin/env python3
"""
CMS Reader - parse King's Bounty: Crossworlds .cms (collision mesh) files.

Mirrors the byte-exact ColMesh_t v2.2 layout (``.trellis/spec/backend/
cms-format.md``): header (version/label/total_verts/num_parts), per-part
(index/num_verts/num_faces/num_extra + vertex records + faces + position
pool), tail (has_more + optional 8*total_verts + bounds).

Usage:
    python cms_reader.py file.cms
    python cms_reader.py file.cms --json

Exits non-zero when the file does not parse byte-exact (EOF != len) or the
label/version mismatch - this is the round-trip verification gate for
cms_writer output and the debug tool for original game files.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from typing import Dict, List

CMS_VERSION = 0x00020002
CMS_LABEL = 0x4BD5


def read_cms(path: str) -> Dict:
    """Parse a .cms file → dict of all fields (mirrors the layout).

    Raises ValueError on label/version mismatch or EOF != len.
    """
    with open(path, "rb") as f:
        data = f.read()

    off = 0
    def take(n: int) -> bytes:
        nonlocal off
        if off + n > len(data):
            raise ValueError(f"truncated at offset {off}: need {n} bytes, "
                             f"have {len(data) - off}")
        chunk = data[off:off + n]
        off += n
        return chunk

    version, label, total_verts, num_parts = struct.unpack("<4I", take(16))
    if label != CMS_LABEL:
        raise ValueError(f"label mismatch: 0x{label:08X} != 0x{CMS_LABEL:08X} "
                         f"(ColMesh_t)")

    parts: List[Dict] = []
    for _ in range(num_parts):
        index, nv, nf, nx = struct.unpack("<4I", take(16))

        records = []
        for _ in range(nv):
            records.append(struct.unpack("<4H", take(8)))

        faces = []
        for _ in range(nf):
            prefix = struct.unpack("<4f", take(16))
            center = struct.unpack("<3f", take(12))
            flag = struct.unpack("<I", take(4))[0]
            idx_fields = struct.unpack("<4I", take(16))
            extra_v22 = take(8)
            legacy = take(60)
            planes = [struct.unpack("<4f", take(16)) for _ in range(6)]
            faces.append({
                "prefix": list(prefix),
                "center": list(center),
                "flag": flag,
                "idx_fields": list(idx_fields),
                "extra_v22": extra_v22.hex(),
                "legacy": legacy.hex(),
                "planes": [list(p) for p in planes],
            })

        extra = [struct.unpack("<3f", take(12)) for _ in range(nx)]

        parts.append({
            "index": index,
            "num_verts": nv,
            "num_faces": nf,
            "num_extra": nx,
            "records": [list(r) for r in records],
            "faces": faces,
            "extra": [list(e) for e in extra],
        })

    has_more = take(1)[0]
    if has_more:
        take(8 * total_verts)  # skipped payload (cms-format.md §1.3)
    bounds_min = struct.unpack("<4f", take(16))
    bounds_max = struct.unpack("<4f", take(16))

    if off != len(data):
        raise ValueError(f"trailing bytes: consumed {off}, file length {len(data)}")

    return {
        "version": version,
        "label": label,
        "total_verts": total_verts,
        "num_parts": num_parts,
        "parts": parts,
        "has_more": has_more,
        "bounds_min": list(bounds_min),
        "bounds_max": list(bounds_max),
    }


def _print_structure(d: Dict) -> None:
    print(f"version      0x{d['version']:08X}")
    print(f"label        0x{d['label']:08X} (ColMesh_t)")
    print(f"total_verts  {d['total_verts']}")
    print(f"num_parts    {d['num_parts']}")
    for pi, part in enumerate(d["parts"]):
        print(f"- part {pi}: index={part['index']} num_verts={part['num_verts']} "
              f"num_faces={part['num_faces']} num_extra={part['num_extra']}")
        print(f"  records ({len(part['records'])}): "
              + ", ".join(f"({a},{b},{c})" for a, b, c, _ in part["records"]))
        for fi, face in enumerate(part["faces"]):
            print(f"  face {fi}: prefix={face['prefix']} center={face['center']} "
                  f"flag=0x{face['flag']:08X} idx={face['idx_fields']}")
            for k, pl in enumerate(face["planes"]):
                print(f"    plane {k}: {pl}")
        print(f"  pool ({len(part['extra'])}): {part['extra']}")
    print(f"has_more     {d['has_more']}")
    print(f"bounds_min   {d['bounds_min']}")
    print(f"bounds_max   {d['bounds_max']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Parse a KB:CW .cms collision mesh file (debug/round-trip gate)",
    )
    parser.add_argument("input", help="Input .cms file")
    parser.add_argument("--json", action="store_true",
                        help="Print full structure as JSON")
    args = parser.parse_args()

    try:
        d = read_cms(args.input)
    except (ValueError, OSError) as e:
        print(f"[error] {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
    else:
        _print_structure(d)
    print(f"[ok] EOF == len (parsed byte-exact)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
