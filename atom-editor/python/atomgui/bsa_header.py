"""Minimal BSA frame-count reader -- port of ``App/BsaHeaderReader.cs``.

``frame_count`` lives at offset ``+0x08`` of the BSA header. The editor never writes a BSA; this exists only so D002 can flag
``@``-event triggers that can never fire.

The sanity gate is not decoration: a nonsense value reported as a frame count would
make D002 emit a false "provably never fires" on every event in the file, and a
warning that cries wolf is worse than no warning.
"""

import struct

FRAME_COUNT_OFFSET = 0x08
_MAX_PLAUSIBLE_FRAMES = 100000


def frame_count(path):
    """Frame count, or ``-1`` when the file cannot be read as a BSA."""
    try:
        with open(path, "rb") as fh:
            if len(fh.read(4)) < 4:
                return -1
            fh.seek(FRAME_COUNT_OFFSET)
            raw = fh.read(4)
            if len(raw) < 4:
                return -1
            n = struct.unpack("<i", raw)[0]
    except OSError:
        return -1
    if n <= 0 or n > _MAX_PLAUSIBLE_FRAMES:
        return -1
    return n
