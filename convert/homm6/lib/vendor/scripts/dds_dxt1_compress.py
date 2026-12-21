"""
Pure-Python DXT1/DXT5 DDS compressor.
DXT1: uncompressed RGBA DDS -> DXT1 compressed DDS with mipmaps (existing path).
DXT5: RGBA byte buffer -> DXT5 compressed DDS with mipmaps (2026-08-07, for
dds_upscale.py alpha-preserving output; matches dds_decoder.py BC3 semantics).
"""
import struct, os, sys

DDS_HEADER_SIZE = 128

def _rbg565(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)

def _lerp_rgb(c0, c1, t):
    return (
        int(c0[0] + (c1[0] - c0[0]) * t + 0.5),
        int(c0[1] + (c1[1] - c0[1]) * t + 0.5),
        int(c0[2] + (c1[2] - c0[2]) * t + 0.5),
    )

def _expand_rgb565(v):
    r = ((v >> 11) & 0x1F) << 3
    g = ((v >> 5) & 0x3F) << 2
    b = (v & 0x1F) << 3
    return (r | (r >> 5), g | (g >> 6), b | (b >> 5))

def _color_dist(a, b):
    dr = a[0] - b[0]
    dg = a[1] - b[1]
    db = a[2] - b[2]
    return dr * dr + dg * dg + db * db

def _encode_dxt1_block(pixels):
    """pixels: list of 16 (r,g,b) tuples. Returns 8 bytes."""
    # Find min and max colors
    min_c = pixels[0]
    max_c = pixels[0]
    for p in pixels[1:]:
        lum = p[0] * 0.299 + p[1] * 0.587 + p[2] * 0.114
        min_lum = min_c[0] * 0.299 + min_c[1] * 0.587 + min_c[2] * 0.114
        max_lum = max_c[0] * 0.299 + max_c[1] * 0.587 + max_c[2] * 0.114
        if lum < min_lum:
            min_c = p
        if lum > max_lum:
            max_c = p

    c0_565 = _rbg565(max_c[0], max_c[1], max_c[2])
    c1_565 = _rbg565(min_c[0], min_c[1], min_c[2])

    # Ensure 3-color mode (c0 > c1 in 565 space). Luminance order does NOT
    # predict 565 order (a darker red can have higher 565 value than a
    # brighter green). If c0 < c1 we'd get 4-color mode with black as 4th
    # entry → muddy/dark blocks on diffuse textures.
    if c0_565 < c1_565:
        c0_565, c1_565 = c1_565, c0_565
        max_c, min_c = min_c, max_c

    if c0_565 > c1_565:
        palette = [
            max_c,
            min_c,
            _lerp_rgb(max_c, min_c, 1 / 3),
            _lerp_rgb(max_c, min_c, 2 / 3),
        ]
    else:
        palette = [
            max_c,
            min_c,
            _lerp_rgb(max_c, min_c, 0.5),
            (0, 0, 0),
        ]

    indices = 0
    for i in range(16):
        best_dist = 999999
        best_idx = 0
        for j in range(4):
            dist = _color_dist(pixels[i], palette[j])
            if dist < best_dist:
                best_dist = dist
                best_idx = j
        indices |= best_idx << (i * 2)

    return struct.pack('<HH', c0_565, c1_565) + struct.pack('<I', indices)


def _ramp8(a0, a1):
    """BC3 8-step alpha ramp (a0 > a1). Matches dds_decoder.py decode."""
    return [a0, a1] + [((8 - k) * a0 + (k - 1) * a1) // 7 for k in range(2, 8)]


def _ramp6(a0, a1):
    """BC3 6-step + 0/255 alpha ramp (a0 <= a1)."""
    return [a0, a1] + [((6 - k) * a0 + (k - 1) * a1) // 5 for k in range(2, 6)] + [0, 255]


def _encode_alpha_block(alphas):
    """BC3 alpha block (8 bytes): a0/a1 + 16 3-bit indices (LSB-first).

    Tries both ramp modes (8-step with a0=max/a1=min, and 6-step+0/255 with
    endpoints from the block's interior values, mirroring the game's D3DX
    encoder) and keeps the lowest-SSE candidate.
    """
    lo, hi = min(alphas), max(alphas)
    interior = [a for a in alphas if a not in (0, 255)]
    cands = []
    if hi > lo:
        cands.append((_ramp8(hi, lo), struct.pack('<BB', hi, lo)))
    if interior:
        cands.append((_ramp6(min(interior), max(interior)),
                      struct.pack('<BB', min(interior), max(interior))))
    if lo < hi:
        cands.append((_ramp6(lo, hi), struct.pack('<BB', lo, hi)))
    if not cands:
        cands.append((_ramp6(lo, lo), struct.pack('<BB', lo, lo)))
    best = None
    for ramp, hdr in cands:
        sse = 0
        idx = 0
        for i, a in enumerate(alphas):
            best_j, best_d = 0, abs(a - ramp[0])
            for j in range(1, 8):
                d = abs(a - ramp[j])
                if d < best_d:
                    best_j, best_d = j, d
            sse += best_d * best_d
            idx |= best_j << (i * 3)
        if best is None or sse < best[0]:
            best = (sse, hdr, idx)
            if sse == 0:
                break
    _, hdr, idx = best
    return hdr + idx.to_bytes(6, 'little')


def _encode_dxt5_block(pixels_rgba):
    """pixels_rgba: 16 (r,g,b,a). Returns 16 bytes (8 alpha + 8 color)."""
    alpha = [p[3] for p in pixels_rgba]
    color = _encode_dxt1_block([(p[0], p[1], p[2]) for p in pixels_rgba])
    return _encode_alpha_block(alpha) + color


def read_rgba_dds(path):
    """Read an uncompressed RGBA DDS file, return (w, h, pixels).
    pixels is a list of (r,g,b) per pixel, row-major, top-to-bottom.
    """
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'DDS ':
        raise ValueError("Not a DDS file")
    w = struct.unpack_from('<I', data, 12)[0]
    h = struct.unpack_from('<I', data, 16)[0]
    pitch = struct.unpack_from('<I', data, 20)[0]
    bpp = struct.unpack_from('<I', data, 88)[0]
    if bpp != 32:
        raise ValueError(f"Expected 32bpp RGBA DDS, got {bpp}bpp")
    if pitch == 0:
        pitch = w * 4
    row_size = w * 4
    pixel_data = data[128:]
    pixels = []
    for y in range(h):
        row_start = y * row_size
        for x in range(w):
            off = row_start + x * 4
            b = pixel_data[off]
            g = pixel_data[off + 1]
            r = pixel_data[off + 2]
            a = pixel_data[off + 3]
            pixels.append((r, g, b))
    return w, h, pixels


def build_mipmaps(w, h, pixels):
    """Generate mipmap chain. Returns list of (w, h, pixel_list)."""
    levels = [(w, h, pixels)]
    while w > 1 or h > 1:
        nw = max(1, w // 2)
        nh = max(1, h // 2)
        # Simple box filter downsample
        new_pixels = []
        for y in range(nh):
            for x in range(nw):
                rs, gs, bs, cnt = 0, 0, 0, 0
                for dy in range(2):
                    for dx in range(2):
                        sx = x * 2 + dx
                        sy = y * 2 + dy
                        if sx < w and sy < h:
                            idx = sy * w + sx
                            r, g, b = pixels[idx]
                            rs += r
                            gs += g
                            bs += b
                            cnt += 1
                new_pixels.append((rs // cnt, gs // cnt, bs // cnt))
        w, h = nw, nh
        pixels = new_pixels
        levels.append((w, h, pixels))
    return levels


def build_mipmaps_rgba_bytes(w, h, rgba_bytes):
    """Mip chain from RGBA byte buffer (R,G,B,A per pixel, top-down).
    Returns list of (w, h, rgba_bytes). Keeps alpha (box filter per channel)."""
    levels = [(w, h, rgba_bytes)]
    while w > 1 or h > 1:
        nw, nh = max(1, w // 2), max(1, h // 2)
        out = bytearray(nw * nh * 4)
        for y in range(nh):
            for x in range(nw):
                rs = gs = bs = asum = cnt = 0
                for dy in range(2):
                    for dx in range(2):
                        sx, sy = x * 2 + dx, y * 2 + dy
                        if sx < w and sy < h:
                            i = (sy * w + sx) * 4
                            rs += rgba_bytes[i]
                            gs += rgba_bytes[i + 1]
                            bs += rgba_bytes[i + 2]
                            asum += rgba_bytes[i + 3]
                            cnt += 1
                j = (y * nw + x) * 4
                out[j] = rs // cnt
                out[j + 1] = gs // cnt
                out[j + 2] = bs // cnt
                out[j + 3] = asum // cnt
        w, h, rgba_bytes = nw, nh, bytes(out)
        levels.append((w, h, rgba_bytes))
    return levels


def write_dxt1_dds(levels, dst=None):
    """Write DXT1 compressed DDS with mipmaps.

    Returns the DDS bytes.  ``dst`` is accepted for symmetry with
    ``write_dxt5_dds`` but is NOT used - this function never touches the disk
    (2026-10-20: callers must write the return value themselves; the HoMM7
    tex_to_kb.py DXT1 branch silently produced no file because of this).
    """
    w0, h0, _ = levels[0]
    mip_count = len(levels)

    # Header
    header = bytearray(DDS_HEADER_SIZE)
    header[0:4] = b'DDS '
    struct.pack_into('<I', header, 4, DDS_HEADER_SIZE - 4)  # size of rest of header
    struct.pack_into('<I', header, 8, 0x000A1007)  # flags (DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PIXELFORMAT | DDSD_LINEARSIZE | DDSD_MIPMAPCOUNT)
    struct.pack_into('<I', header, 12, h0)
    struct.pack_into('<I', header, 16, w0)
    struct.pack_into('<I', header, 20, max(1, ((w0 + 3) // 4) * ((h0 + 3) // 4) * 8))  # pitch/linear size
    struct.pack_into('<I', header, 24, 0)  # depth
    struct.pack_into('<I', header, 28, mip_count)  # mipmap count

    # Pixel format (standard DDS: offset 76 from file start)
    struct.pack_into('<I', header, 76, 32)  # size = 32
    struct.pack_into('<I', header, 80, 0x00000004)  # pf flags (DDPF_FOURCC)
    header[84:88] = b'DXT1'  # fourCC
    struct.pack_into('<I', header, 88, 0)  # rgb bit count
    struct.pack_into('<I', header, 92, 0)  # r bitmask
    struct.pack_into('<I', header, 96, 0)  # g bitmask
    struct.pack_into('<I', header, 100, 0)  # b bitmask
    struct.pack_into('<I', header, 104, 0)  # a bitmask

    # Caps (standard DDS: offset 108 from file start)
    struct.pack_into('<I', header, 108, 0x1000 | 0x400000 | 0x8)  # caps (DDSCAPS_TEXTURE | DDSCAPS_MIPMAP | DDSCAPS_COMPLEX)
    struct.pack_into('<I', header, 112, mip_count if mip_count > 1 else 0)  # caps2

    # Compress all levels
    body = bytearray()
    for level_idx, (lw, lh, lpixels) in enumerate(levels):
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
                body.extend(_encode_dxt1_block(block_pixels))

    return bytes(header) + bytes(body)


def write_dxt5_dds(levels, dst=None):
    """Write DXT5 compressed DDS with mipmaps.
    levels: list of (w, h, rgba_bytes) from build_mipmaps_rgba_bytes.
    Returns bytes (header layout mirrors write_dxt1_dds, fourCC DXT5)."""
    w0, h0, _ = levels[0]
    mip_count = len(levels)

    header = bytearray(DDS_HEADER_SIZE)
    header[0:4] = b'DDS '
    struct.pack_into('<I', header, 4, DDS_HEADER_SIZE - 4)
    struct.pack_into('<I', header, 8, 0x000A1007)
    struct.pack_into('<I', header, 12, h0)
    struct.pack_into('<I', header, 16, w0)
    struct.pack_into('<I', header, 20, max(1, ((w0 + 3) // 4) * ((h0 + 3) // 4) * 16))
    struct.pack_into('<I', header, 24, 0)
    struct.pack_into('<I', header, 28, mip_count)

    struct.pack_into('<I', header, 76, 32)
    struct.pack_into('<I', header, 80, 0x00000004)
    header[84:88] = b'DXT5'
    struct.pack_into('<I', header, 88, 0)
    struct.pack_into('<I', header, 92, 0)
    struct.pack_into('<I', header, 96, 0)
    struct.pack_into('<I', header, 100, 0)
    struct.pack_into('<I', header, 104, 0)

    struct.pack_into('<I', header, 108, 0x1000 | 0x400000 | 0x8)
    struct.pack_into('<I', header, 112, mip_count if mip_count > 1 else 0)

    body = bytearray()
    for lw, lh, px in levels:
        bw = (lw + 3) // 4
        bh = (lh + 3) // 4
        for by in range(bh):
            for bx in range(bw):
                block = []
                for dy in range(4):
                    for dx in range(4):
                        x = bx * 4 + dx
                        y = by * 4 + dy
                        if x < lw and y < lh:
                            i = (y * lw + x) * 4
                            block.append((px[i], px[i + 1], px[i + 2], px[i + 3]))
                        else:
                            block.append((0, 0, 0, 0))
                body.extend(_encode_dxt5_block(block))

    return bytes(header) + bytes(body)


def convert_dds(src_dds, dst_dds=None):
    if dst_dds is None:
        dst_dds = src_dds.replace('.dds', '_dxt1.dds')
    print(f'Reading {src_dds}...')
    w, h, pixels = read_rgba_dds(src_dds)
    print(f'  {w}x{h}, generating mipmaps...')
    levels = build_mipmaps(w, h, pixels)
    print(f'  {len(levels)} mip levels')
    print(f'Compressing to DXT1...')
    data = write_dxt1_dds(levels, dst_dds)
    with open(dst_dds, 'wb') as f:
        f.write(data)
    size_mb = len(data) / (1024 * 1024)
    print(f'Written: {dst_dds} ({size_mb:.1f} MB)')

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: python png2dds_dxt1.py input_rgba.dds [output.dds]')
        sys.exit(1)
    convert_dds(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
