#!/usr/bin/env python3
"""
Procedural neutral cubemap DDS generator for KB:CW ``texEnv``.

Generates a 6-face D3D cubemap DDS (DXT1, mip chain) whose faces show a
neutral soft vertical gradient — top (y=0) light gray → bottom dark gray —
to avoid washing out the diffuse face with a bright environment reflection.

Format matches the original game cubemaps (e.g. ``cubenv_glass.dds`` in
``textures.kfs``): 64×64, DXT1, 7 mips, ``caps=0x00401008``,
``caps2=0x0000FE00`` (DDSCAPS2_CUBEMAP | all 6 faces).

Usage:
    python scripts/make_cubemap.py out/maria_env.dds
    python scripts/make_cubemap.py out/maria_env.dds --size 128 --top 200 --bottom 60

Evidence / spec:
    .trellis/tasks/07-31-maria-face-dds-fix/research/env-cubemap-analysis.md
"""

from __future__ import annotations

import argparse
import os
import struct
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

# Reuse the DXT1 block encoder + box-filter mipmap builder from the DDS
# compressor. These are module-level functions; no side effects on import.
from dds_dxt1_compress import _encode_dxt1_block, build_mipmaps

DDS_HEADER_SIZE = 128

# Face order in a D3D cubemap DDS: +X, -X, +Y, -Y, +Z, -Z
FACE_NAMES = ("PX", "NX", "PY", "NY", "PZ", "NZ")

# Header constants
DDSD_CAPS = 0x1
DDSD_HEIGHT = 0x2
DDSD_WIDTH = 0x4
DDSD_PIXELFORMAT = 0x1000
DDSD_LINEARSIZE = 0x80000
DDSD_MIPMAPCOUNT = 0x20000
HEADER_FLAGS = (DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PIXELFORMAT
                | DDSD_LINEARSIZE | DDSD_MIPMAPCOUNT)  # 0x000A1007

DDPF_FOURCC = 0x4

DDSCAPS_COMPLEX = 0x8
DDSCAPS_TEXTURE = 0x1000
DDSCAPS_MIPMAP = 0x400000
CAPS = DDSCAPS_COMPLEX | DDSCAPS_TEXTURE | DDSCAPS_MIPMAP  # 0x00401008

DDSCAPS2_CUBEMAP = 0x200
DDSCAPS2_CUBEMAP_POSITIVEX = 0x400
DDSCAPS2_CUBEMAP_NEGATIVEX = 0x800
DDSCAPS2_CUBEMAP_POSITIVEY = 0x1000
DDSCAPS2_CUBEMAP_NEGATIVEY = 0x2000
DDSCAPS2_CUBEMAP_POSITIVEZ = 0x4000
DDSCAPS2_CUBEMAP_NEGATIVEZ = 0x8000
CAPS2_CUBEMAP = (DDSCAPS2_CUBEMAP | DDSCAPS2_CUBEMAP_POSITIVEX
                 | DDSCAPS2_CUBEMAP_NEGATIVEX | DDSCAPS2_CUBEMAP_POSITIVEY
                 | DDSCAPS2_CUBEMAP_NEGATIVEY | DDSCAPS2_CUBEMAP_POSITIVEZ
                 | DDSCAPS2_CUBEMAP_NEGATIVEZ)  # 0x0000FE00


def _mip_count_for(size: int) -> int:
    """Number of mip levels for a square power-of-two texture."""
    n = 1
    s = size
    while s > 1:
        s //= 2
        n += 1
    return n


def make_face_pixels(size: int, top: int, bottom: int) -> list:
    """Build one face's pixel list: neutral vertical gradient.

    Row y color = lerp(top, bottom, y/(size-1)). Same gradient on every
    face so the cubemap is rotationally neutral.
    """
    pixels = []
    denom = max(1, size - 1)
    for y in range(size):
        t = y / denom
        g = int(round(top + (bottom - top) * t))
        g = max(0, min(255, g))
        pixels.extend([(g, g, g)] * size)
    return pixels


def _compress_level(lw: int, lh: int, lpixels: list) -> bytes:
    """Compress one mip level to DXT1 blocks (padded to 4×4 blocks)."""
    out = bytearray()
    bw = (lw + 3) // 4
    bh = (lh + 3) // 4
    for by in range(bh):
        for bx in range(bw):
            block_pixels = []
            for dy in range(4):
                for dx in range(4):
                    px = bx * 4 + dx
                    py = by * 4 + dy
                    if px < lw and py < lh:
                        block_pixels.append(lpixels[py * lw + px])
                    else:
                        block_pixels.append((0, 0, 0))
            out.extend(_encode_dxt1_block(block_pixels))
    return bytes(out)


def build_cubemap(size: int, top: int, bottom: int) -> bytes:
    """Build the full cubemap DDS file bytes (procedural neutral gradient).

    Delegates to ``build_cubemap_from_faces`` (2026-08-08) with all 6 faces
    carrying the same gradient — existing signature/callers unchanged.
    """
    face_pixels = make_face_pixels(size, top, bottom)
    return build_cubemap_from_faces(size, [face_pixels] * 6)


def build_cubemap_from_faces(size: int, faces_pixels: list) -> bytes:
    """Build a DXT1 face-major cubemap DDS from 6 custom face pixel lists.

    ``faces_pixels`` = list of 6 pixel lists (face order +X,-X,+Y,-Y,+Z,-Z),
    each ``size*size`` RGB triples.  Writes the same header as the original
    game cubemaps (``cubenv_*.dds``: caps=0x00401008, caps2=0x0000FE00) and
    a per-face full mip chain (face-major, D3DX9 loads by
    ``face * face_pitch``).  Used by the batch cubemap upscale
    (2026-08-08, task 08-08-batch-models-bma-face-dds-upscale: each original
    64x64 face is ESRGAN-upscaled 4x then written back via this function).
    """
    mip_count = _mip_count_for(size)

    header = bytearray(DDS_HEADER_SIZE)
    header[0:4] = b'DDS '
    struct.pack_into('<I', header, 4, DDS_HEADER_SIZE - 4)  # dwSize
    struct.pack_into('<I', header, 8, HEADER_FLAGS)
    struct.pack_into('<I', header, 12, size)  # dwHeight
    struct.pack_into('<I', header, 16, size)  # dwWidth
    # dwPitchOrLinearSize: size of the largest mip (all 6 faces' mip 0 would be
    # misleading for cubemaps; the original cubemap uses a single-face pitch).
    struct.pack_into('<I', header, 20,
                     ((size + 3) // 4) * ((size + 3) // 4) * 8)
    struct.pack_into('<I', header, 24, 0)  # depth
    struct.pack_into('<I', header, 28, mip_count)

    # Pixel format (offset 76): DXT1 fourCC
    struct.pack_into('<I', header, 76, 32)  # dwSize of DDS_PIXELFORMAT
    struct.pack_into('<I', header, 80, DDPF_FOURCC)
    header[84:88] = b'DXT1'

    # Caps (offset 108)
    struct.pack_into('<I', header, 108, CAPS)
    struct.pack_into('<I', header, 112, CAPS2_CUBEMAP)
    struct.pack_into('<I', header, 116, 0)  # caps3
    struct.pack_into('<I', header, 120, 0)  # caps4
    struct.pack_into('<I', header, 124, 0)  # reserved2

    # Face data: for each face, for each mip (same ordering as the original
    # cubemap DDS format).
    body = bytearray()
    for face in range(6):
        face_pixels = faces_pixels[face]
        levels = build_mipmaps(size, size, face_pixels)
        for lw, lh, lpixels in levels:
            body.extend(_compress_level(lw, lh, lpixels))

    return bytes(header) + bytes(body)


def verify_header(data: bytes, size: int) -> None:
    """Self-check the produced header (caps2 must be 0xFE00)."""
    if data[:4] != b'DDS ':
        raise ValueError("Not a DDS file")
    w = struct.unpack_from('<I', data, 12)[0]
    h = struct.unpack_from('<I', data, 16)[0]
    mips = struct.unpack_from('<I', data, 28)[0]
    fourcc = data[84:88]
    caps = struct.unpack_from('<I', data, 108)[0]
    caps2 = struct.unpack_from('<I', data, 112)[0]
    print(f"  width={w} height={h} mips={mips} fourCC={fourcc.decode('latin-1')}")
    print(f"  caps=0x{caps:08X} caps2=0x{caps2:08X}")
    if caps2 != CAPS2_CUBEMAP:
        raise ValueError(f"caps2=0x{caps2:08X}, expected 0x{CAPS2_CUBEMAP:08X}")
    if fourcc != b'DXT1':
        raise ValueError(f"fourCC={fourcc!r}, expected DXT1")
    if w != size or h != size:
        raise ValueError(f"size {w}x{h}, expected {size}x{size}")
    print("  [ok] cubemap header verified (caps2=0xFE00, DXT1)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a procedural neutral cubemap DDS for texEnv")
    parser.add_argument("output", help="Output .dds path")
    parser.add_argument("--size", type=int, default=64,
                        help="Face size in pixels (default: 64, matches "
                             "original cubenv_glass.dds)")
    parser.add_argument("--top", type=int, default=166,
                        help="Top (y=0) gray value 0-255 (default: 166 ~0.65)")
    parser.add_argument("--bottom", type=int, default=89,
                        help="Bottom gray value 0-255 (default: 89 ~0.35)")
    args = parser.parse_args()

    size = args.size
    if size < 4 or (size & (size - 1)) != 0:
        print(f"[error] --size must be a power of two >= 4, got {size}",
              file=sys.stderr)
        sys.exit(1)

    print(f"[info] Building cubemap: {args.output} ({size}x{size}, "
          f"gradient {args.top} -> {args.bottom})")
    data = build_cubemap(size, args.top, args.bottom)

    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"[ok] Written: {args.output} ({len(data)} bytes)")

    # Self-check: read back the header we just wrote
    verify_header(data, size)


if __name__ == "__main__":
    main()
