#!/usr/bin/env python3
"""
Pure-stdlib GLB container + glTF JSON reader for the KB:CW GLB pipeline.

Supports:
  - ``.glb`` binary container (12B header + JSON/BIN chunks)
  - ``.gltf`` JSON with external ``.bin`` (``buffers[].uri`` relative path)
  - accessor/bufferView reading (componentType/type mapping, byteStride,
    sparse not supported — mesh2motion/TripoSR output is dense)
  - image payloads: base64 data URI, external file, or ``bufferView``

Entry points
============
``read_glb(path)``
    Returns ``(gltf_dict, bin_bytes)``.  For a ``.glb`` the BIN chunk is
    returned; for a ``.gltf`` the external ``.bin`` buffer is loaded (first
    ``buffers[0].uri``).  The *bin_bytes* are what ``read_acc`` expects.

``read_acc(gltf, acc_idx, buf)``
    Port of ``gltf_to_bma.read_acc`` (``scripts/gltf_to_bma.py:41``) with
    byteStride support.  Returns a list of tuples (one per element):
    SCALAR → 1-tuple, VEC2 → 2-tuple, VEC3 → 3-tuple, VEC4 → 4-tuple,
    MAT4 → 16-tuple (COLUMN-major, glTF native).

``read_image_bytes(gltf, img_idx, buf, base_dir)``
    Returns raw image bytes (PNG/JPEG) for ``images[img_idx]``.  Handles
    ``uri`` (``data:image/...;base64,...`` or external file) and
    ``bufferView`` payloads.

Coordinate / scale notes
========================
glTF is METRES, Y-up, +Z forward (right-handed) — the same orientation as
Mixamo FBX.  The FBX path divides FBX-centimetre data by game_scale=75;
the GLB path divides metre data by ``game_scale=0.75`` for identical game
units (1 m = 100 cm, so 75/100 = 0.75).

glTF UVs have V=0 at the TOP of the image (D3D convention, same as the
game).  ``glb_to_bma`` does NOT flip V by default — glTF's V-origin already
matches the game convention.

MAT4 layout: glTF stores matrices COLUMN-major (``flat[c*4+r] = M[r][c]``).
``glb_to_bma`` converts to the pipeline's row-major-with-T-at-[3,7,11]
layout before binding (the 4x4 transpose of the glTF column-major flat
array — translation moves from [12,13,14] to [3,7,11]).
"""

from __future__ import annotations

import base64
import json
import os
import struct
from typing import Dict, List, Optional, Tuple

# glTF componentType → struct format (little-endian)
GLTF_COMP_MAP: Dict[int, str] = {
    5120: 'b',   # BYTE
    5121: 'B',   # UNSIGNED_BYTE
    5122: 'h',   # SHORT
    5123: 'H',   # UNSIGNED_SHORT
    5125: 'I',   # UNSIGNED_INT
    5126: 'f',   # FLOAT
}

# glTF accessor.type → number of scalar components
GLTF_TYPE_SIZE: Dict[str, int] = {
    "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
    "MAT2": 4, "MAT3": 9, "MAT4": 16,
}

_GLB_MAGIC = 0x46546C67  # b'glTF'
_CHUNK_JSON = 0x4E4F534A  # b'JSON'
_CHUNK_BIN = 0x004E4942   # b'BIN\0'


class GlbError(Exception):
    """Raised on malformed GLB/glTF input."""


# ── GLB container ──────────────────────────────────────────────────


def read_glb(path: str) -> Tuple[dict, bytes]:
    """Parse a GLB/glTF file → ``(gltf_dict, bin_bytes)``.

    For ``.glb``: validates the 12B header (magic ``0x46546C67``, version 2,
    total length), then walks chunks.  The JSON chunk is parsed; the BIN
    chunk (optional) becomes *bin_bytes*.

    For ``.gltf``: loads the JSON directly and reads the first external
    ``buffers[0].uri`` file as *bin_bytes* (base64 data URIs are decoded).
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".glb":
        return _read_glb_container(path)
    if ext in (".gltf", ""):
        return _read_gltf_external(path)
    raise GlbError(f"Unsupported extension: {ext} (expected .glb or .gltf)")


def _read_glb_container(path: str) -> Tuple[dict, bytes]:
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 12:
        raise GlbError(f"GLB too small ({len(data)} B)")
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != _GLB_MAGIC:
        raise GlbError(f"Bad GLB magic 0x{magic:08X} (expected 0x{_GLB_MAGIC:08X})")
    if version != 2:
        raise GlbError(f"Unsupported GLB version {version} (expected 2)")
    if length > len(data):
        raise GlbError(f"GLB header length {length} exceeds file size {len(data)}")

    gltf: Optional[dict] = None
    bin_bytes = b""
    off = 12
    while off + 8 <= len(data):
        chunk_len, chunk_type = struct.unpack_from("<II", data, off)
        start = off + 8
        end = start + chunk_len
        if end > len(data):
            raise GlbError(f"Chunk overruns file (off {off}, len {chunk_len})")
        payload = data[start:end]
        if chunk_type == _CHUNK_JSON:
            gltf = json.loads(payload.decode("utf-8", errors="replace"))
        elif chunk_type == _CHUNK_BIN:
            bin_bytes = payload
        off = (end + 3) & ~3  # chunks are 4-byte aligned
        if off >= len(data) or chunk_len == 0:
            break

    if gltf is None:
        raise GlbError("GLB has no JSON chunk")
    return gltf, bin_bytes


def _read_gltf_external(path: str) -> Tuple[dict, bytes]:
    with open(path, "r", encoding="utf-8") as f:
        gltf = json.load(f)

    bin_bytes = b""
    buffers = gltf.get("buffers", [])
    if buffers:
        uri = buffers[0].get("uri", "")
        base_dir = os.path.dirname(os.path.abspath(path))
        if uri.startswith("data:"):
            bin_bytes = _decode_data_uri(uri)
        else:
            bin_path = os.path.join(base_dir, uri)
            if not os.path.isfile(bin_path):
                raise GlbError(f"External buffer not found: {bin_path}")
            with open(bin_path, "rb") as f:
                bin_bytes = f.read()
    return gltf, bin_bytes


def _decode_data_uri(uri: str) -> bytes:
    """Decode a ``data:[mime];base64,....`` URI to raw bytes."""
    if "," not in uri:
        raise GlbError(f"Malformed data URI: {uri[:64]}")
    header, payload = uri.split(",", 1)
    if ";base64" in header:
        return base64.b64decode(payload)
    # Percent-encoded raw data URI — rare in practice
    import urllib.parse
    return urllib.parse.unquote_to_bytes(payload)


# ── Accessor reading ──────────────────────────────────────────────


def read_acc(gltf: dict, acc_idx: int, buf: bytes) -> list:
    """Read a glTF accessor → list of per-element tuples.

    Mirrors ``scripts/gltf_to_bma.py:41`` but honours ``bufferView.byteStride``
    (Blender/TripoSR may interleave vertex attributes).

    MAT4 elements are returned as 16-tuples in glTF-native COLUMN-major
    order (callers convert to the pipeline's row-major layout).
    """
    accessors = gltf.get("accessors", [])
    if acc_idx >= len(accessors):
        raise GlbError(f"Accessor index {acc_idx} out of range ({len(accessors)})")
    acc = accessors[acc_idx]
    if "bufferView" not in acc:
        raise GlbError(f"Accessor {acc_idx} has no bufferView (sparse unsupported)")

    comp = acc.get("componentType", 5126)
    if comp not in GLTF_COMP_MAP:
        raise GlbError(f"Unsupported componentType {comp}")
    fmt = GLTF_COMP_MAP[comp]
    el_size = struct.calcsize(fmt)
    atype = acc.get("type", "SCALAR")
    if atype not in GLTF_TYPE_SIZE:
        raise GlbError(f"Unsupported accessor type {atype}")
    ncomp = GLTF_TYPE_SIZE[atype]

    bvs = gltf.get("bufferViews", [])
    bv_idx = acc["bufferView"]
    if bv_idx >= len(bvs):
        raise GlbError(f"bufferView {bv_idx} out of range ({len(bvs)})")
    bv = bvs[bv_idx]

    # Buffer index → bytes (default 0 = the single BIN chunk we carry)
    buf_idx = bv.get("buffer", 0)
    if buf_idx != 0:
        raise GlbError(f"bufferView references buffer {buf_idx} (only buffer 0 supported)")

    base_off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride")
    if stride is None:
        stride = ncomp * el_size

    count = acc.get("count", 0)
    out: list = []
    for i in range(count):
        off = base_off + i * stride
        vals = struct.unpack_from(f"<{ncomp}{fmt}", buf, off)
        if ncomp == 1:
            out.append((vals[0],))
        else:
            out.append(vals)
    return out


def read_scalar_times(gltf: dict, acc_idx: int, buf: bytes) -> List[float]:
    """Read a SCALAR accessor as a flat float list (animation input times)."""
    raw = read_acc(gltf, acc_idx, buf)
    return [float(r[0]) for r in raw]


# ── Images ────────────────────────────────────────────────────────


def read_image_bytes(gltf: dict, img_idx: int, buf: bytes,
                     base_dir: str = "") -> bytes:
    """Return the raw (PNG/JPEG) bytes of ``images[img_idx]``.

    Handles, in order:
      1. ``image.uri`` — base64 data URI or external file path
      2. ``image.bufferView`` — payload inside the BIN chunk
    """
    images = gltf.get("images", [])
    if img_idx >= len(images):
        raise GlbError(f"Image index {img_idx} out of range ({len(images)})")
    img = images[img_idx]

    uri = img.get("uri")
    if uri:
        if uri.startswith("data:"):
            return _decode_data_uri(uri)
        img_path = os.path.join(base_dir, uri)
        if not os.path.isfile(img_path):
            raise GlbError(f"Image file not found: {img_path}")
        with open(img_path, "rb") as f:
            return f.read()

    if "bufferView" in img:
        bvs = gltf.get("bufferViews", [])
        bv = bvs[img["bufferView"]]
        off = bv.get("byteOffset", 0)
        length = bv.get("byteLength", 0)
        return bytes(buf[off:off + length])

    raise GlbError(f"Image {img_idx} has neither uri nor bufferView")


def image_name(gltf: dict, img_idx: int) -> str:
    """Return a display name for images[img_idx] (uri basename / name / idx)."""
    images = gltf.get("images", [])
    if img_idx >= len(images):
        return f"image_{img_idx}"
    img = images[img_idx]
    if img.get("name"):
        return img["name"]
    uri = img.get("uri", "")
    return os.path.basename(uri) if uri else f"image_{img_idx}"


# ── Animation helpers (shared by glb_to_bsa) ─────────────────────


def animation_duration(gltf: dict, buf: bytes) -> float:
    """Return the animation duration (seconds) of animations[0]."""
    anims = gltf.get("animations", [])
    if not anims:
        return 0.0
    max_t = 0.0
    for s_idx in anims[0].get("samplers", []):
        t = read_scalar_times(gltf, s_idx["input"], buf)
        if t:
            max_t = max(max_t, max(t))
    return max_t


def node_names(gltf: dict) -> List[str]:
    """Return ``nodes[i].name`` for every node (fallback ``node_{i}``)."""
    nodes = gltf.get("nodes", [])
    return [n.get("name", f"node_{i}") for i, n in enumerate(nodes)]
