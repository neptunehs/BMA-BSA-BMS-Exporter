#!/usr/bin/env python3
"""
Pure-stdlib GLB container + glTF JSON reader for the KB:CW GLB pipeline.

Supports:
  - ``.glb`` binary container (12B header + JSON/BIN chunks)
  - ``.gltf`` JSON with external ``.bin`` (``buffers[].uri`` relative path)
  - accessor/bufferView reading (componentType/type mapping, byteStride,
    ``accessor.normalized`` integer decoding; sparse accessors are rejected
    explicitly rather than read from their dense base)
  - image payloads: base64 data URI, external file, or ``bufferView``

Entry points
============
``read_glb(path)``
 Returns ``(gltf_dict, bin_bytes)``. For a ``.glb`` the BIN chunk is
    returned; for a ``.gltf`` the external ``.bin`` buffer is loaded (first
 ``buffers[0].uri``). The *bin_bytes* are what ``read_acc`` expects.

``read_acc(gltf, acc_idx, buf)``
 Port of ``gltf_to_bma.read_acc`` (``gltf_to_bma.py:41``) with
 byteStride support. Returns a list of tuples (one per element):
    SCALAR → 1-tuple, VEC2 → 2-tuple, VEC3 → 3-tuple, VEC4 → 4-tuple,
    MAT4 → 16-tuple (COLUMN-major, glTF native).

``read_image_bytes(gltf, img_idx, buf, base_dir)``
 Returns raw image bytes (PNG/JPEG) for ``images[img_idx]``. Handles
    ``uri`` (``data:image/...;base64,...`` or external file) and
    ``bufferView`` payloads.

``mesh_instance_worlds(gltf)``
 Returns ``[(mesh_idx, world16),...]`` — one entry per mesh INSTANCE
    (every node with a ``mesh`` reference contributes its node world
 matrix, column-major 16 floats, glTF native). Meshes referenced by
    no node fall back to a single identity entry (legacy raw-accessor
 behaviour). "GLB extract 生效 node world transform".

Coordinate / scale notes
========================
glTF is METRES, Y-up, +Z forward (right-handed) — the same orientation as
Mixamo FBX. The FBX path divides FBX-centimetre data by game_scale=75;
the GLB path divides metre data by ``game_scale=0.75`` for identical game
units.

glTF UVs have V=0 at the TOP of the image (D3D convention, same as the
game). ``glb_to_bma`` does NOT flip V by default.

MAT4 layout: glTF stores matrices COLUMN-major (``flat[c*4+r] = M[r][c]``).
``glb_to_bma`` converts to the pipeline's row-major-with-T-at-[3,7,11]
layout before binding.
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
 total length), then walks chunks. The JSON chunk is parsed; the BIN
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

 Mirrors ``gltf_to_bma.py:41`` but honours ``bufferView.byteStride``
    (Blender/TripoSR may interleave vertex attributes) and
 ``accessor.normalized`` for integer component types (glTF 2.0).

    MAT4 elements are returned as 16-tuples in glTF-native COLUMN-major
    order (callers convert to the pipeline's row-major layout).

    Sparse accessors are **rejected explicitly** (D09): a dense base
    ``bufferView`` combined with ``sparse`` overrides must not be read as if the
    overrides were absent.
    """
    accessors = gltf.get("accessors", [])
    if acc_idx >= len(accessors):
        raise GlbError(f"Accessor index {acc_idx} out of range ({len(accessors)})")
    acc = accessors[acc_idx]
    if "sparse" in acc:
        raise GlbError(
            f"Accessor {acc_idx} uses sparse storage (unsupported; refusing to "
            f"read only the dense base)")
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

    normalized = bool(acc.get("normalized", False))
    norm_scale = _normalization_scale(comp) if normalized else None

    count = acc.get("count", 0)
    out: list = []
    for i in range(count):
        off = base_off + i * stride
        vals = struct.unpack_from(f"<{ncomp}{fmt}", buf, off)
        if norm_scale is not None:
            vals = tuple(_normalize_component(v, comp) for v in vals)
        if ncomp == 1:
            out.append((vals[0],))
        else:
            out.append(vals)
    return out


# Integer componentType → divisor used by accessor.normalized (glTF).
_NORMALIZATION_DIVISOR = {
    5120: 127.0,          # BYTE, signed: max(c/127, -1)
    5121: 255.0,          # UNSIGNED_BYTE
    5122: 32767.0,        # SHORT, signed
    5123: 65535.0,        # UNSIGNED_SHORT
    5125: 4294967295.0,   # UNSIGNED_INT
}


def _normalization_scale(comp: int):
    return _NORMALIZATION_DIVISOR.get(comp)


def _normalize_component(value: int, comp: int):
    """Apply glTF integer normalization for one component."""
    div = _NORMALIZATION_DIVISOR.get(comp)
    if div is None:
        return value
    v = float(value) / div
    if comp in (5120, 5122) and v < -1.0:  # signed clamp
        v = -1.0
    return v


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


def infer_image_mime(data: bytes, uri: str = "") -> Optional[str]:
    """Infer an image MIME type from a data URI header or the magic bytes.

 glTF requires ``mimeType`` for ``bufferView`` images; a data URI can
    carry the MIME without a separate ``image.mimeType`` entry, and magic-byte
    sniffing covers PNG/JPEG/GIF/BMP/WebP/KTX2.
    """
    if uri.startswith("data:") and "," in uri:
        header = uri[5:uri.index(",")]
        mime = header.split(";")[0].strip()
        if mime:
            return mime
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:12] == b"\xabKTX 20\xbb\r\n\x1a\n":
        return "image/ktx2"
    return None


def image_mime(gltf: dict, img_idx: int, data: bytes) -> Optional[str]:
    """Return the MIME for images[img_idx]: explicit entry, else inferred."""
    images = gltf.get("images", [])
    if img_idx < len(images) and images[img_idx].get("mimeType"):
        return images[img_idx]["mimeType"]
    uri = images[img_idx].get("uri", "") if img_idx < len(images) else ""
    return infer_image_mime(data, uri)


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


# ── Node world transforms (shared by kb_autorig / glb_to_bma) ────


def _node_local_colmajor(node: dict) -> List[float]:
    """Node local matrix as 16 floats COLUMN-major (glTF native).

    Prefers ``node.matrix``; otherwise composes TRS
    (translation · rotation · scale, glTF 2.0 spec
    https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#transformations).
    Same math as ``glb_to_cms._gltf_node_local`` (kept stdlib-only here so
    every GLB consumer can share it without importing glb_to_cms).
    """
    m = node.get("matrix")
    if m is not None:
        return [float(v) for v in m]

    t = node.get("translation", [0.0, 0.0, 0.0])
    r = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = node.get("scale", [1.0, 1.0, 1.0])
    qx, qy, qz, qw = (float(v) for v in r)

    # Column-major 3×3 rotation from quaternion
    xx, xy, xz = qx * qx, qx * qy, qx * qz
    yy, yz = qy * qy, qy * qz
    zz = qz * qz
    xw, yw, zw = qx * qw, qy * qw, qz * qw
    m = [
        1 - 2 * (yy + zz), 2 * (xy + zw), 2 * (xz - yw), 0,
        2 * (xy - zw), 1 - 2 * (xx + zz), 2 * (yz + xw), 0,
        2 * (xz + yw), 2 * (yz - xw), 1 - 2 * (xx + yy), 0,
        float(t[0]), float(t[1]), float(t[2]), 1,
    ]
    # Apply scale along rotation columns
    sx, sy, sz = (float(v) for v in s)
    for col in range(3):
        m[col * 4 + 0] *= sx
        m[col * 4 + 1] *= sy
        m[col * 4 + 2] *= sz
    return m


def _mat_mul_colmajor(a: List[float], b: List[float]) -> List[float]:
    """4×4 matrix multiply (column-major): result = a · b."""
    out = [0.0] * 16
    for r in range(4):
        for c in range(4):
            out[c * 4 + r] = sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4))
    return out


def mesh_instance_worlds(gltf: dict) -> List[Tuple[int, List[float]]]:
    """Mesh-instance world matrices: ``[(mesh_idx, world16),...]``.

    One entry per INSTANCE — every node carrying a ``mesh`` reference
    contributes its node world matrix (column-major 16 floats, glTF
    native), composed up the parent chain (``world = parent × local``;
 parent = the node listing this node in ``children``). A mesh used
    by N nodes is emitted N times (glTF instancing semantics); a mesh
    referenced by NO node falls back to a single identity entry so
    mesh-only files keep the legacy raw-accessor behaviour.

    Parent cycles (malformed files) are cut: the repeated node reuses
    its local matrix instead of recursing forever.

    Callers bake ``world`` into POSITION (full 4×4) and NORMAL
    (inverse-transpose of the upper 3×3, renormalised); UV / indices /
 JOINTS / WEIGHTS are unaffected. Identity worlds are exact no-ops.
    """
    nodes = gltf.get("nodes", [])
    meshes = gltf.get("meshes", [])

    def node_world(idx: int, seen: Tuple[int, ...]) -> List[float]:
        node = nodes[idx] if idx < len(nodes) else {}
        local = _node_local_colmajor(node)
        parent = None
        for pi, pnode in enumerate(nodes):
            if idx in pnode.get("children", []):
                parent = pi
                break
        if parent is None or parent in seen:
            return local
        return _mat_mul_colmajor(node_world(parent, seen + (idx,)), local)

    by_mesh: Dict[int, List[List[float]]] = {}
    for ni, node in enumerate(nodes):
        if "mesh" not in node:
            continue
        mi = node["mesh"]
        if not isinstance(mi, int) or mi < 0 or mi >= len(meshes):
            continue
        by_mesh.setdefault(mi, []).append(node_world(ni, ()))

    ident = [1.0, 0.0, 0.0, 0.0,
             0.0, 1.0, 0.0, 0.0,
             0.0, 0.0, 1.0, 0.0,
             0.0, 0.0, 0.0, 1.0]
    out: List[Tuple[int, List[float]]] = []
    for mi in range(len(meshes)):
        worlds = by_mesh.get(mi)
        if not worlds:
            out.append((mi, list(ident)))
        else:
            out.extend((mi, w) for w in worlds)
    return out


def transform_point_colmajor(m: List[float],
                             p: Tuple[float, float, float]
                             ) -> Tuple[float, float, float]:
    """Column-major 4×4 world matrix × point (stdlib; same math as
    ``glb_to_cms._gltf_transform_point``)."""
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def transform_normal_colmajor(m: List[float],
                              n: Tuple[float, float, float]
                              ) -> Tuple[float, float, float]:
    """Column-major world matrix × normal: inverse-transpose of the upper
    3×3, renormalised (stdlib adjugate; exact for rigid/uniform worlds,
 correct for non-uniform scale too). Degenerate 3×3 (|det| ~ 0)
    falls back to the unrotated normal."""
    # Upper 3×3 rows (column-major storage: row r = m[r], m[4+r], m[8+r])
    a, b, c = m[0], m[4], m[8]
    d, e, f = m[1], m[5], m[9]
    g, h, i = m[2], m[6], m[10]
    # Cofactor matrix C (N = C / det, since N = inv(M)^T = cofactor(M)/det)
    c00 = e * i - f * h
    c01 = -(d * i - f * g)
    c02 = d * h - e * g
    c10 = -(b * i - c * h)
    c11 = a * i - c * g
    c12 = -(a * h - b * g)
    c20 = b * f - c * e
    c21 = -(a * f - c * d)
    c22 = a * e - b * d
    det = a * c00 + b * c01 + c * c02
    if abs(det) < 1e-24:
        return (float(n[0]), float(n[1]), float(n[2]))
    # N = inv(M)^T = cofactor(M)/det → row i of N = row i of C
    nx = (c00 * n[0] + c01 * n[1] + c02 * n[2]) / det
    ny = (c10 * n[0] + c11 * n[1] + c12 * n[2]) / det
    nz = (c20 * n[0] + c21 * n[1] + c22 * n[2]) / det
    ln = (nx * nx + ny * ny + nz * nz) ** 0.5
    if ln < 1e-12:
        return (float(n[0]), float(n[1]), float(n[2]))
    return (nx / ln, ny / ln, nz / ln)
