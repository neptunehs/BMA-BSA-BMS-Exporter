#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h6_env.py -- bake the KB cubemap that the ``.bma`` materials reference.

HoMM6 ships a **lat-long 2-D** environment map (``texture/New/envmap.dds``,
512x256 DXT1, ``caps2=0``).  King's Bounty's ``texEnv`` slot must be a cubemap,
so the GUI bakes one from the user's own copy of that file -- it is never
shipped with the tool.

The projection is the engine's own sampling formula, not a guess
(``out/shaders/shader/Utilities.hlsl:161-170``):

    f3Reflect = reflect(f3View, f3Normal);
    f2UV = float2(atan2(f3Reflect.z, f3Reflect.x)/PI, f3Reflect.y)*0.5 + 0.5;

i.e. ``u = atan2(d.z, d.x)/(2*pi) + 0.5`` and ``v = d.y*0.5 + 0.5``, called from
``FWPhong.hlsl:212`` and ``GBufferPhong.hlsl:277``.  ``f3View`` points
surface->eye, so ``reflect()`` returns the *negated* true reflection direction;
the sample direction is therefore negated before projection (same as the
verified ``homm6/out/_bake_env.py``).

Output: 64x64 face-major DXT1 cubemap (16592 B, ``caps2=0xFE00``), written as
``texture/New/envmap_homm6.dds`` -- the name ``gobj_to_bma --env`` embeds.
"""
from __future__ import annotations

import math
import os
import struct

ENV_ENTRY = "texture/new/envmap.dds"
ENV_NAME = "envmap_homm6.dds"


def find_envmap(archive_paths, on_progress=None):
    """Return (archive_path, entry_name, payload) or None."""
    import orc_io

    total = len(archive_paths)
    for n, path in enumerate(archive_paths, 1):
        if on_progress:
            on_progress(n, total, os.path.basename(path))
        try:
            with orc_io.OrcArchive(path) as arc:
                for hdr in arc.iter_entries():
                    if hdr["name"].replace("\\", "/").lstrip("/").lower() == ENV_ENTRY:
                        return path, hdr["name"], arc.payload(hdr)
        except Exception:                              # noqa: BLE001
            continue
    return None


def _dir_for_face(face, s, t):
    """Standard D3D cube sampling: in-face (s,t) in [-1,1] -> unit direction."""
    if face == 0:      # +X
        return (1.0, -t, -s)
    if face == 1:      # -X
        return (-1.0, -t, s)
    if face == 2:      # +Y
        return (s, 1.0, t)
    if face == 3:      # -Y
        return (s, -1.0, -t)
    if face == 4:      # +Z
        return (s, -t, 1.0)
    return (-s, -t, -1.0)                              # -Z


def bake(payload, size=64, negate=True):
    """lat-long DDS payload -> (cubemap bytes, face pixel lists)."""
    import dds_decoder as DEC
    import make_cubemap as MC

    info = DEC.decode_dds(payload)
    sw, sh, bgra = info["levels"][0]

    def sample(u, v):
        u = u - math.floor(u)               # wrap horizontally
        v = min(max(v, 0.0), 1.0)           # clamp vertically
        fx, fy = u * sw - 0.5, v * sh - 0.5
        x0, y0 = int(math.floor(fx)), int(math.floor(fy))
        ax, ay = fx - x0, fy - y0
        acc = [0.0, 0.0, 0.0]
        for dy in (0, 1):
            for dx in (0, 1):
                w = (ax if dx else 1.0 - ax) * (ay if dy else 1.0 - ay)
                if w <= 0.0:
                    continue
                x = (x0 + dx) % sw
                y = min(max(y0 + dy, 0), sh - 1)
                o = (y * sw + x) * 4
                acc[0] += bgra[o + 2] * w   # BGRA -> R
                acc[1] += bgra[o + 1] * w   # G
                acc[2] += bgra[o] * w       # B
        return (int(acc[0] + 0.5), int(acc[1] + 0.5), int(acc[2] + 0.5))

    faces = []
    for face in range(6):
        px = []
        for y in range(size):
            t = 2.0 * (y + 0.5) / size - 1.0
            for x in range(size):
                s = 2.0 * (x + 0.5) / size - 1.0
                dx, dy, dz = _dir_for_face(face, s, t)
                n = math.sqrt(dx * dx + dy * dy + dz * dz)
                dx, dy, dz = dx / n, dy / n, dz / n
                if negate:
                    dx, dy, dz = -dx, -dy, -dz
                u = math.atan2(dz, dx) / (2.0 * math.pi) + 0.5
                v = dy * 0.5 + 0.5
                px.append(sample(u, v))
        faces.append(px)
    return MC.build_cubemap_from_faces(size, faces), faces


def ensure(archive_paths, tex_dir, size=64, on_log=None, on_progress=None):
    """Bake ``<tex_dir>/envmap_homm6.dds`` if it is not there yet."""
    dst = os.path.join(tex_dir, ENV_NAME)
    if os.path.isfile(dst) and os.path.getsize(dst) > 0:
        return {"status": "reused", "path": dst,
                "bytes": os.path.getsize(dst)}
    found = find_envmap(archive_paths, on_progress=on_progress)
    if not found:
        return {"status": "missing_source", "path": dst,
                "error": "texture/new/envmap.dds not found in any archive"}
    _arc, entry, payload = found
    data, _faces = bake(payload, size=size)
    caps2 = struct.unpack_from("<I", data, 112)[0]
    os.makedirs(tex_dir, exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dst)
    if on_log:
        on_log("[env] %s -> %s (%d B, caps2=0x%08X, cube=%s)"
               % (entry, ENV_NAME, len(data), caps2, bool(caps2 & 0x200)))
    return {"status": "baked", "path": dst, "bytes": len(data),
            "source": entry, "caps2": "0x%08X" % caps2,
            "cubemap": bool(caps2 & 0x200)}
