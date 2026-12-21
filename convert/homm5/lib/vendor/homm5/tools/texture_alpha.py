"""Measure whether a HoMM5 texture actually has transparency.

Why this exists: HoMM5 splits materials into `AM_ALPHA_TEST` / `AM_TRANSPARENT` /
`AM_OVERLAY` / `AM_OPAQUE`, but King's Bounty **cannot alpha-test from the file**
(bma-material-format.md §1.5: `D3DRS_ALPHATESTENABLE` is never set on the material
apply path), so the only faithful degradations are `blend=0` (opaque) or `blend=3`
(standard alpha). Choosing per-material by *intent alone* is wrong in both
directions: an alpha-test material whose texture is fully opaque would pay
blending cost and sorting artefacts for nothing, while a "transparent" material
with an all-255 alpha would lose nothing by staying opaque.

So we look at the texture. Only the SMALLEST mip is decoded — it is the image
average, which is exactly the statistic needed ("is there any alpha below the
128 cut") and costs a handful of blocks instead of a few million texels.

Usage (module):
    from texture_alpha import alpha_profile
    profile = alpha_profile(pak_entry)      # {'w','h','fourcc','min_alpha',
                                            #  'fraction_below_128','has_alpha'}
"""
from __future__ import annotations

import os
import struct
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, 'scripts'))

import dds_decoder as DD          # noqa: E402

PAKS = [os.path.join('D:\\', 'Heroes of Magic and Magic V - Tribes of the East',
                     'data', 'data.pak'),
        os.path.join('D:\\', 'Heroes of Might and Magic V - Tribes of the East',
                     'data', 'data.pak'),
        os.path.join('D:\\', 'Heroes of Might and Magic V', 'data', 'data.pak')]
_ZIPS = []
_CACHE = {}
_GRID_CACHE = {}


def _paks():
    if not _ZIPS:
        for p in PAKS:
            if os.path.exists(p):
                z = zipfile.ZipFile(p)
                _ZIPS.append((p, z, set(z.namelist())))
    return _ZIPS


def read_entry(entry):
    """Bytes of a pak entry, or None."""
    for _p, z, names in _paks():
        if entry in names:
            return z.read(entry)
    return None


def _level_offsets(hdr, data_len):
    """[(offset, w, h)] per mip level, for the formats dds_decoder supports.

    HoMM5 writes `<NMips>0</NMips>` and commonly leaves the header's mip count at
    0, so the count is DERIVED from the payload length: walk the level sizes and
    stop when they exactly account for the bytes after the 128-byte header. That
    keeps the decode to the tiny last level instead of the full 2048² base image.
    """
    fourcc = hdr['fourcc']
    w, h = hdr['w'], hdr['h']
    raw = fourcc == b'\x00\x00\x00\x00'

    def level_size(ww, hh):
        if raw:
            return ww * hh * (hdr['bitcount'] // 8)
        blocks = max(1, (ww + 3) // 4) * max(1, (hh + 3) // 4)
        return blocks * (8 if fourcc == b'DXT1' else 16)

    payload = max(0, data_len - 128)
    levels = []
    off = 128
    lw, lh = max(1, w), max(1, h)
    while True:
        size = level_size(lw, lh)
        if off + size > data_len:
            break
        levels.append((off, lw, lh))
        off += size
        if lw == 1 and lh == 1:
            break
        lw = max(1, lw // 2)
        lh = max(1, lh // 2)
        if len(levels) > 20:
            break
    if not levels:
        levels = [(128, max(1, w), max(1, h))]
    # if the tail is unaccounted for, trust the base level (safer than guessing)
    if payload - (off - 128) > 16:
        return [(128, max(1, w), max(1, h))]
    return levels


def alpha_profile(entry):
    """{'w','h','fourcc','has_alpha','min_alpha','fraction_below_128'} or None."""
    if not entry:
        return None
    if entry in _CACHE:
        return _CACHE[entry]
    data = read_entry(entry)
    if not data:
        _CACHE[entry] = None
        return None
    try:
        hdr = DD.decode_dds_header(data)
    except Exception:
        _CACHE[entry] = None
        return None
    fourcc = hdr['fourcc']
    has_alpha = False
    if fourcc == b'\x00\x00\x00\x00':
        # uncompressed: alpha only exists if the pixel format declares it
        has_alpha = bool(hdr['pf_flags'] & 0x01) and hdr['bitcount'] == 32
    elif fourcc in (b'DXT3', b'DXT5'):
        has_alpha = True
    elif fourcc == b'DXT1':
        has_alpha = bool(hdr['pf_flags'] & 0x01)   # 1-bit (punch-through) alpha
    if not has_alpha:
        _CACHE[entry] = {'w': hdr['w'], 'h': hdr['h'],
                         'fourcc': fourcc.decode('latin-1'),
                         'has_alpha': False, 'min_alpha': 255,
                         'fraction_below_128': 0.0}
        return _CACHE[entry]

    levels = _level_offsets(hdr, len(data))
    if not levels:
        return None
    off, w, h = levels[-1]          # smallest mip = the image average
    try:
        bgra = DD._decode_level(data, off, w, h, fourcc)
        if isinstance(bgra, tuple):
            bgra = bgra[-1]
    except Exception:
        _CACHE[entry] = {'w': hdr['w'], 'h': hdr['h'],
                         'fourcc': fourcc.decode('latin-1'), 'has_alpha': True,
                         'min_alpha': None, 'fraction_below_128': None}
        return _CACHE[entry]
    n = len(bgra) // 4
    if n <= 0:
        return None
    alphas = [bgra[i * 4 + 3] for i in range(n)]
    below = sum(1 for a in alphas if a < 128)
    _CACHE[entry] = {'w': hdr['w'], 'h': hdr['h'],
                     'fourcc': fourcc.decode('latin-1'), 'has_alpha': True,
                     'min_alpha': min(alphas),
                     'fraction_below_128': below / float(n)}
    return _CACHE[entry]


def alpha_grid(entry):
    """Base-mip ALPHA of `entry` as a ``(h, w)`` uint8 numpy array, or None.

    Why the FULL mip is decoded here (and not the small one `alpha_profile`
    uses): baking the cut into geometry needs the alpha that sits under a given
    UV, so the highest resolution is the right one.  The sampling convention is
    the viewer's (`tools/bma_viewer`: ``flip_v=False``), i.e.
    ``alpha[int(v*h), int(u*w)]``, which is what makes an offline bake agree
    with what the viewer shows.
    """
    if not entry:
        return None
    if entry in _GRID_CACHE:
        return _GRID_CACHE[entry]
    _GRID_CACHE[entry] = None
    data = read_entry(entry)
    if not data or len(data) <= 128:
        return None
    try:
        import numpy as np
        hdr = DD.decode_dds_header(data)
    except Exception:
        return None
    fourcc = hdr['fourcc']
    w, h = max(1, hdr['w']), max(1, hdr['h'])
    try:
        if fourcc == b'\x00\x00\x00\x00':
            if hdr['bitcount'] not in (32, 24):
                return None
            if hdr['bitcount'] == 24:
                bgra = DD._decode_raw24_level(data, 128, w, h, hdr['masks'])
            else:
                bgra = DD._decode_raw_level(data, 128, w, h, hdr['masks'])
        elif fourcc in (b'DXT3', b'DXT5', b'DXT1'):
            bgra = DD._decode_level(data, 128, w, h, fourcc)
            if isinstance(bgra, tuple):
                bgra = bgra[-1]
        else:
            return None
        grid = np.frombuffer(bgra, dtype=np.uint8)[:w * h * 4].reshape(h, w, 4)
        _GRID_CACHE[entry] = grid[:, :, 3].copy()
    except Exception:
        _GRID_CACHE[entry] = None
    return _GRID_CACHE[entry]


if __name__ == '__main__':
    for e in sys.argv[1:]:
        print(e, '->', alpha_profile(e))
