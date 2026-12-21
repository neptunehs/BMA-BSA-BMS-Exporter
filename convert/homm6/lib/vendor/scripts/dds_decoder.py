"""Pure-stdlib DXT1 (BC1) / DXT3 (BC2) / DXT5 (BC3) / RAW32 DDS decoder -> BGRA pixels / PNG.

Conventions align with png2dds: BGRA byte order per pixel, rows top-down
(DDS block row 0 = image top row = V=0; no vertical flip). Mip chain read
from header dwMipMapCount (0 -> 1 level).

BC2 (DXT3) added 2026-08-27 (fairy etc. use DXT3 diffuse): 8B explicit alpha
(4-bit per pixel, LSB-first bit stream over 16 pixels) + 8B BC1 color block
always in 4-color mode (no transparent slot; alpha = nibble*17).
URL: https://learn.microsoft.com/en-us/windows/win32/direct3ddds/bc2-format

RAW32 (uncompressed, fourCC=0) added 2026-09-07 (png2dds.write_dds output,
e.g. archer_00002_diff.dds): pf_flags & 0x41, dwRGBBitCount=32, per-pixel
channel extraction by R/G/B/A masks, level size = w*h*4 (pitch@20 not used
for advance; dictato_diff.dds pitch=4096=w*4 is unreliable). Only 32-bit;
24/16/8-bit raise a clear error.
"""
import struct, sys, zlib

_DDS_MAGIC = 0x20534444  # 'DDS '


def _rgb565(v):
    r = (v >> 11) & 0x1F
    g = (v >> 5) & 0x3F
    b = v & 0x1F
    # 2026-10-22: green expands by replicating its TOP TWO bits into the low two
    # (Microsoft BC1 spec; same as dds_dxt1_compress._expand_rgb565).  The old
    # (g << 2) | (g >> 1) repeated five low bits and read +14/255 too bright.
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def decode_dds_header(data):
    """Parse DDS_HEADER (Microsoft layout). Returns dict."""
    if len(data) < 128:
        raise ValueError('Not a DDS file (too short)')
    if struct.unpack_from('<I', data, 0)[0] != _DDS_MAGIC:
        raise ValueError('Not a DDS file (bad magic)')
    fourcc = data[84:88]
    if fourcc == b'DX10':
        raise ValueError('DX10-header DDS not supported (only DXT1/DXT5)')
    return {
        'w': struct.unpack_from('<I', data, 16)[0],
        'h': struct.unpack_from('<I', data, 12)[0],
        'mip_count': struct.unpack_from('<I', data, 28)[0],
        'pf_flags': struct.unpack_from('<I', data, 80)[0],
        'fourcc': fourcc,
        'bitcount': struct.unpack_from('<I', data, 88)[0],
        'masks': (struct.unpack_from('<I', data, 92)[0],   # R
                  struct.unpack_from('<I', data, 96)[0],   # G
                  struct.unpack_from('<I', data, 100)[0],  # B
                  struct.unpack_from('<I', data, 104)[0]), # A
        'caps2': struct.unpack_from('<I', data, 112)[0],
    }


def _decode_level(data, off, w, h, fourcc):
    """Decode one mip level -> BGRA bytes, row-major top-down."""
    is_dxt5 = fourcc == b'DXT5'
    is_dxt3 = fourcc == b'DXT3'
    bgra = bytearray(w * h * 4)
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    for by in range(bh):
        for bx in range(bw):
            if is_dxt5:
                a0 = data[off]
                a1 = data[off + 1]
                a_bits = int.from_bytes(data[off + 2:off + 8], 'little')
                if a0 > a1:
                    at = [a0, a1] + [((8 - k) * a0 + (k - 1) * a1) // 7 for k in range(2, 8)]
                else:
                    at = [a0, a1] + [((6 - k) * a0 + (k - 1) * a1) // 5 for k in range(2, 6)] + [0, 255]
                c0, c1, idx = struct.unpack_from('<HHI', data, off + 8)
            elif is_dxt3:
                a_bits = int.from_bytes(data[off:off + 8], 'little')
                c0, c1, idx = struct.unpack_from('<HHI', data, off + 8)
            else:
                c0, c1, idx = struct.unpack_from('<HHI', data, off)
            r0, g0, b0 = _rgb565(c0)
            r1, g1, b1 = _rgb565(c1)
            if is_dxt3 or c0 > c1:
                pal = [
                    (b0, g0, r0), (b1, g1, r1),
                    ((2 * b0 + b1) // 3, (2 * g0 + g1) // 3, (2 * r0 + r1) // 3),
                    ((b0 + 2 * b1) // 3, (g0 + 2 * g1) // 3, (r0 + 2 * r1) // 3),
                ]
                transparent_idx = -1
            else:
                pal = [
                    (b0, g0, r0), (b1, g1, r1),
                    ((b0 + b1) // 2, (g0 + g1) // 2, (r0 + r1) // 2),
                    (0, 0, 0),
                ]
                # BC1: 3-color mode makes the 4th entry transparent; BC3 alpha
                # comes from the separate alpha block, so no transparent slot.
                transparent_idx = 3 if not is_dxt5 else -1
            for i in range(16):
                pi = (idx >> (i * 2)) & 3
                x = bx * 4 + (i & 3)
                y = by * 4 + (i >> 2)
                if x >= w or y >= h:
                    continue
                j = (y * w + x) * 4
                bgra[j] = pal[pi][0]
                bgra[j + 1] = pal[pi][1]
                bgra[j + 2] = pal[pi][2]
                if is_dxt5:
                    bgra[j + 3] = at[(a_bits >> (i * 3)) & 7]
                elif is_dxt3:
                    bgra[j + 3] = ((a_bits >> (i * 4)) & 0xF) * 17
                else:
                    bgra[j + 3] = 0 if pi == transparent_idx else 255
            off += 16 if (is_dxt5 or is_dxt3) else 8
    return bytes(bgra)


def _mask_shift_bits(mask):
    shift = (mask & -mask).bit_length() - 1
    return shift, mask.bit_length() - shift


def _decode_raw24_level(data, off, w, h, masks):
    """Decode one uncompressed 24-bit level -> BGRA bytes.

    3 bytes/pixel.  With all-zero channel masks (TQ ships those, e.g.
    earthelemental01.tex) the D3D default D3DFMT_R8G8B8 applies: memory byte
    order B,G,R -- i.e. masks (0xFF0000, 0xFF00, 0xFF, 0) on the little-endian
    24-bit word; explicit masks are honoured.  Alpha is always 255
    (bma-viewer.md 8.11 2026-10-08).
    """
    rm, gm, bm, am = masks
    if not (rm or gm or bm):
        rm, gm, bm, am = 0xFF0000, 0xFF00, 0xFF, 0
    rs, rb = _mask_shift_bits(rm)
    gs, gb = _mask_shift_bits(gm)
    bs, bb = _mask_shift_bits(bm)
    rmax, gmax, bmax = (1 << rb) - 1, (1 << gb) - 1, (1 << bb) - 1
    bgra = bytearray(w * h * 4)
    j = 0
    for i in range(off, off + w * h * 3, 3):
        px = data[i] | (data[i + 1] << 8) | (data[i + 2] << 16)
        bgra[j] = ((px >> bs) & bmax) * 255 // bmax
        bgra[j + 1] = ((px >> gs) & gmax) * 255 // gmax
        bgra[j + 2] = ((px >> rs) & rmax) * 255 // rmax
        bgra[j + 3] = 255
        j += 4
    return bytes(bgra)


def _decode_raw_level(data, off, w, h, masks):
    """Decode one uncompressed 32-bit level -> BGRA bytes, row-major top-down.

    Per-pixel channel extraction by bitmask (shift = trailing zeros,
    bits = mask bit width, scaled to 8-bit when bits < 8; standard A8R8G8B8
    files decode byte-identical). masks = (r, g, b, a); a zero alpha mask
    -> 255.
    """
    rm, gm, bm, am = masks
    rs, rb = _mask_shift_bits(rm)
    gs, gb = _mask_shift_bits(gm)
    bs, bb = _mask_shift_bits(bm)
    if am:
        as_, ab = _mask_shift_bits(am)
    else:
        as_, ab = 0, 0
    rmax = (1 << rb) - 1
    gmax = (1 << gb) - 1
    bmax = (1 << bb) - 1
    amax = (1 << ab) - 1
    bgra = bytearray(w * h * 4)
    pxs = struct.unpack_from(f'<{w * h}I', data, off)
    j = 0
    for px in pxs:
        bgra[j] = ((px >> bs) & bmax) * 255 // bmax
        bgra[j + 1] = ((px >> gs) & gmax) * 255 // gmax
        bgra[j + 2] = ((px >> rs) & rmax) * 255 // rmax
        bgra[j + 3] = ((px >> as_) & amax) * 255 // amax if am else 255
        j += 4
    return bytes(bgra)


def decode_dds(data):
    """Decode a whole DDS -> dict {w,h,fourcc,mip_count,levels[(w,h,bgra)]}.

    Supports DXT1/DXT3/DXT5 and uncompressed 32-bit (fourCC=0, RAW32; level
    size = w*h*4, header pitch@20 not used for advance — dictato_diff.dds
    pitch=4096=w*4 is unreliable). Raises ValueError for cubemap DDS
    (``caps2 & 0x200``): the data is
    face-major (6 faces each with a full mip chain), not a single 2D image —
    decoding it here would silently misread faces 1-5 as the mip chain
    (2026-08-08, task 08-08-batch-models-bma-face-dds-upscale).  Use
    ``decode_dds_cubemap`` instead.
    """
    hdr = decode_dds_header(data)
    if hdr['caps2'] & 0x200:
        raise ValueError(
            'Cubemap DDS (caps2 & 0x200): use decode_dds_cubemap() '
            '(face-major, 6 faces each with a full mip chain)')
    fourcc = hdr['fourcc']
    raw = fourcc == b'\x00\x00\x00\x00'
    if raw:
        # Uncompressed (png2dds.write_dds output & original RAW32 files).
        if not hdr['pf_flags'] & 0x40:
            raise ValueError('Uncompressed DDS without DDPF_RGB flag not supported')
        if hdr['bitcount'] not in (32, 24):
            raise ValueError(
                f'Unsupported uncompressed DDS bitcount {hdr["bitcount"]} '
                '(only 32/24-bit; 16/8-bit out of scope)')
        masks = hdr['masks']
    elif fourcc not in (b'DXT1', b'DXT3', b'DXT5'):
        raise ValueError(f'Unsupported DDS fourCC {fourcc!r} '
                         '(only DXT1/DXT3/DXT5/uncompressed 32/24-bit)')
    levels = []
    w, h = hdr['w'], hdr['h']
    off = 128
    count = hdr['mip_count'] or 1
    for _ in range(count):
        if w < 1 or h < 1:
            break
        if raw:
            sz = w * h * (hdr['bitcount'] // 8)
        else:
            sz = ((w + 3) // 4) * ((h + 3) // 4) * (16 if fourcc in (b'DXT3', b'DXT5') else 8)
        if off + sz > len(data):
            raise ValueError(f'DDS data truncated at mip level {len(levels)}')
        if raw:
            if hdr['bitcount'] == 24:
                levels.append((w, h, _decode_raw24_level(data, off, w, h, masks)))
            else:
                levels.append((w, h, _decode_raw_level(data, off, w, h, masks)))
        else:
            levels.append((w, h, _decode_level(data, off, w, h, fourcc)))
        off += sz
        w, h = max(1, w // 2), max(1, h // 2)
    return {
        'w': hdr['w'], 'h': hdr['h'],
        'fourcc': ('RAW%d' % hdr['bitcount']) if raw else fourcc.decode('ascii'),
        'mip_count': len(levels),
        'levels': levels,
    }


def decode_dds_cubemap(data):
    """Decode a cubemap DDS -> {w,h,fourcc,mip_count,faces}.

    ``faces`` = list of 6 entries (face order +X,-X,+Y,-Y,+Z,-Z), each a
    full per-face mip chain [(w,h,bgra), ...] — the face-major layout used
    by the original game ``cubenv_*.dds`` (DXT1 64x64, 7 mips, caps2=0xFE00,
    16592 B: 128 header + 6 x 2744 B).  D3DX9 loads cubemaps by
    ``face * face_pitch`` where face_pitch = one full mip chain
    (2026-08-08, task 08-08-batch-models-bma-face-dds-upscale).
    """
    hdr = decode_dds_header(data)
    if not (hdr['caps2'] & 0x200):
        raise ValueError('Not a cubemap DDS (caps2 & 0x200 not set)')
    fourcc = hdr['fourcc']
    if fourcc not in (b'DXT1', b'DXT3', b'DXT5'):
        raise ValueError(f'Unsupported cubemap fourCC {fourcc!r} (only DXT1/DXT3/DXT5)')
    count = hdr['mip_count'] or 1
    faces = []
    off = 128
    for _face in range(6):
        levels = []
        w, h = hdr['w'], hdr['h']
        for _mip in range(count):
            if w < 1 or h < 1:
                break
            sz = ((w + 3) // 4) * ((h + 3) // 4) * (16 if fourcc in (b'DXT3', b'DXT5') else 8)
            if off + sz > len(data):
                raise ValueError(f'Cubemap data truncated at face {_face} '
                                 f'mip {len(levels)}')
            levels.append((w, h, _decode_level(data, off, w, h, fourcc)))
            off += sz
            w, h = max(1, w // 2), max(1, h // 2)
        faces.append(levels)
    return {
        'w': hdr['w'], 'h': hdr['h'],
        'fourcc': fourcc.decode('ascii'),
        'mip_count': len(levels),
        'faces': faces,
    }


def decode_dds_file(path):
    with open(path, 'rb') as f:
        return decode_dds(f.read())


def _png_chunk(tag, payload):
    return (struct.pack('>I', len(payload)) + tag + payload
            + struct.pack('>I', zlib.crc32(tag + payload) & 0xFFFFFFFF))


def write_png(w, h, bgra, path):
    """Write BGRA pixels (top-down) to an RGBA8 PNG (pure stdlib)."""
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
    rows = bytearray()
    for y in range(h):
        rows.append(0)  # filter: None
        base = y * w * 4
        for x in range(w):
            i = base + x * 4
            rows.append(bgra[i + 2])  # R
            rows.append(bgra[i + 1])  # G
            rows.append(bgra[i])      # B
            rows.append(bgra[i + 3])  # A
    png = (b'\x89PNG\r\n\x1a\n'
           + _png_chunk(b'IHDR', ihdr)
           + _png_chunk(b'IDAT', zlib.compress(bytes(rows), 6))
           + _png_chunk(b'IEND', b''))
    with open(path, 'wb') as f:
        f.write(png)


def main(argv):
    import argparse
    p = argparse.ArgumentParser(description='Decode DXT1/DXT3/DXT5/uncompressed-32bit DDS to PNG')
    p.add_argument('input', help='input .dds')
    p.add_argument('output', help='output .png')
    p.add_argument('--mip', type=int, default=0, help='mip level to export (default 0)')
    args = p.parse_args(argv)
    dec = decode_dds_file(args.input)
    if not (0 <= args.mip < len(dec['levels'])):
        raise ValueError(f'--mip {args.mip} out of range (0..{len(dec["levels"]) - 1})')
    w, h, bgra = dec['levels'][args.mip]
    write_png(w, h, bgra, args.output)
    print(f'{args.input}: {dec["fourcc"]} {dec["w"]}x{dec["h"]}, '
          f'{dec["mip_count"]} mip(s) -> mip {args.mip} {w}x{h} -> {args.output}')


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
