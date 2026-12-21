"""Convert PNG to DDS (uncompressed BGRA) with correct PNG filter decoding."""
import io, struct, zlib, os, sys

def paeth_predictor(a, b, c):
    """Paeth predictor: median of a, b, a+b-c."""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    elif pb <= pc:
        return b
    return c

def read_png_bytes(data):
    """Decode PNG from in-memory bytes, return (width, height, bytes BGRA, top-down).

    Shared core for ``read_png`` (file path) and embedded-texture extraction
    (FBX ``Video``/``Texture`` ``Content`` child, which holds PNG bytes).
    """
    f = io.BytesIO(data)
    sig = f.read(8)
    if sig != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Not a PNG file')

    def read_chunk():
        l = struct.unpack('>I', f.read(4))[0]
        t = f.read(4)
        d = f.read(l)
        f.read(4)  # crc
        return t, d

    # IHDR
    t, d = read_chunk()
    if t != b'IHDR':
        raise ValueError('No IHDR')
    w, h, bit_depth, color_type = struct.unpack('>IIBB', d[:10])

    # Determine bytes per pixel
    if color_type == 6:
        bpp = 4
    elif color_type == 2:
        bpp = 3
    elif color_type == 3:
        bpp = 1
    elif color_type == 0:
        bpp = 1
    elif color_type == 4:
        bpp = 2
    else:
        raise ValueError(f'Unsupported color_type={color_type}')

    raw = b''
    palette = None
    trns = None
    while True:
        t, d = read_chunk()
        if t == b'IDAT':
            raw += d
        elif t == b'PLTE':
            palette = d
        elif t == b'tRNS':
            trns = d
        elif t == b'IEND':
            break

    raw = zlib.decompress(raw)
    stride = w * bpp + 1  # +1 for filter byte

    # Decode scanlines
    decoded_rows = []
    prev_row = None
    for y in range(h):
        offset = y * stride
        fb = raw[offset]
        enc = raw[offset + 1:offset + stride]

        if fb == 0:  # None
            row = list(enc)
        elif fb == 1:  # Sub
            row = list(enc)
            for i in range(bpp, len(row)):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif fb == 2:  # Up
            row = list(enc)
            if prev_row is not None:
                for i in range(len(row)):
                    row[i] = (row[i] + prev_row[i]) & 0xFF
        elif fb == 3:  # Average
            row = list(enc)
            for i in range(len(row)):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i] if prev_row is not None else 0
                row[i] = (row[i] + (a + b) // 2) & 0xFF
        elif fb == 4:  # Paeth
            row = list(enc)
            for i in range(len(row)):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i] if prev_row is not None else 0
                c = prev_row[i - bpp] if prev_row is not None and i >= bpp else 0
                row[i] = (row[i] + paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError(f'Unknown filter {fb}')

        decoded_rows.append(row)
        prev_row = row

    # Convert to RGBA if needed, then BGRA
    bgra = bytearray(w * h * 4)
    for y in range(h):
        rgba = decoded_rows[y]  # DDS stores top-to-bottom (same as PNG)

        if color_type == 6:
            # RGBA directly
            for x in range(w):
                i = x * 4
                j = (y * w + x) * 4
                bgra[j]     = rgba[i + 2]  # B
                bgra[j + 1] = rgba[i + 1]  # G
                bgra[j + 2] = rgba[i]      # R
                bgra[j + 3] = rgba[i + 3]  # A
        elif color_type == 2:
            # RGB -> RGBA
            for x in range(w):
                i = x * 3
                j = (y * w + x) * 4
                bgra[j]     = rgba[i + 2]
                bgra[j + 1] = rgba[i + 1]
                bgra[j + 2] = rgba[i]
                bgra[j + 3] = 255
        elif color_type == 3:
            # Indexed -> RGBA via palette
            for x in range(w):
                idx = rgba[x]
                base = idx * 3
                r = palette[base]
                g = palette[base + 1]
                b2 = palette[base + 2]
                a = trns[idx] if trns and idx < len(trns) else 255
                j = (y * w + x) * 4
                bgra[j]     = b2
                bgra[j + 1] = g
                bgra[j + 2] = r
                bgra[j + 3] = a
        elif color_type == 0 or color_type == 4:
            # Grayscale or grayscale+alpha
            for x in range(w):
                if color_type == 0:
                    v = rgba[x]
                    a = 255
                else:
                    v = rgba[x * 2]
                    a = rgba[x * 2 + 1]
                j = (y * w + x) * 4
                bgra[j]     = v
                bgra[j + 1] = v
                bgra[j + 2] = v
                bgra[j + 3] = a

    return w, h, bytes(bgra)


def read_png(path):
    """Decode PNG, return (width, height, bytes BGRA, top-down)."""
    with open(path, 'rb') as f:
        data = f.read()
    return read_png_bytes(data)


def write_dds(w, h, bgra_data, dds_path):
    """Write uncompressed BGRA DDS."""
    header = bytearray(128)
    struct.pack_into('<I', header, 0, 0x20534444)        # 'DDS '
    struct.pack_into('<I', header, 4, 124)                # size
    struct.pack_into('<I', header, 8, 0x1007)             # flags
    struct.pack_into('<I', header, 12, h)
    struct.pack_into('<I', header, 16, w)
    struct.pack_into('<I', header, 20, w * h * 4)         # pitch
    # pixel format
    struct.pack_into('<I', header, 76, 32)                # size
    struct.pack_into('<I', header, 80, 0x41)              # RGBA|FOURCC
    struct.pack_into('<I', header, 84, 0)                 # fourCC = uncompressed
    struct.pack_into('<I', header, 88, 32)                # bit count
    struct.pack_into('<I', header, 92, 0x00FF0000)        # R mask
    struct.pack_into('<I', header, 96, 0x0000FF00)        # G mask
    struct.pack_into('<I', header, 100, 0x000000FF)       # B mask
    struct.pack_into('<I', header, 104, 0xFF000000)       # A mask
    struct.pack_into('<I', header, 108, 0x1000)           # caps

    with open(dds_path, 'wb') as f:
        f.write(header)
        f.write(bgra_data)

    return os.path.getsize(dds_path)


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print(f'Usage: {sys.argv[0]} input.png output.dds')
        sys.exit(1)
    png_path = sys.argv[1]
    dds_path = sys.argv[2]
    w, h, bgra = read_png(png_path)
    size = write_dds(w, h, bgra, dds_path)
    print(f'{png_path} -> {dds_path}: {w}x{h}, {size / (1024*1024):.1f} MB')
