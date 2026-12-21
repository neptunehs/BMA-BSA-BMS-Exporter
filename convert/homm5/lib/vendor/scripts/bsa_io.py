"""
BSA (King's Bounty Skeletal Animation) reader/writer (format v2).

Header (20 bytes):
    0x00: u32 version_packed = (version_hi << 16) | version_lo
           v2.0 = 0x00020000 (no anim-box section — default for our pipeline)
           v2.2 = 0x00020002 (with the anim-box section; legacy name "trail")
    0x04: u32 label_AnimationHeader = hash("AnimationHeader") = 0x00146521
    0x08: u32 frame_count
    0x0C: u32 bone_count
    0x10: u32 reserved (UNUSED - read but never referenced by engine)

Per frame (stride = bc * 28 + 4):
    [0]:    u32 label_AnimationFrame (= hash("AnimationFrame") = 0x00083521)
    [4]:    bc bone slots, each 28B = quat(16B) + pos(12B)
           Matches FUN_0069c420 Ghidra evidence:
             for (bone = 0; bone < bone_count; bone++) { read 7 floats; }

Anim boxes at end of file (v2.2 only, 76 bytes) — legacy name "trail":
    [0]:    u32 box_count (= 3 for all v2.2 files)
    [4-75]: box[0..2] = 3 animation AABBs, each 24B = min.xyz(12B) + max.xyz(12B)

These are NOT weapon trails.  Engine side: AnimationData_i::CalcBoxes writes them
(box0/box1 = whole clip, box2 = last frame) and the animation instance's virtual
GetBox (Animation_c::vtable+0x20) feeds them to a collision segment query.
See .trellis/spec/backend/bsa-format.md -> "动画包围盒（AnimBoxes）".

Our pipeline defaults to v2.0 (no section): GetBox then returns NULL and the
engine falls back to the static model box (FUN_006d1320) — no crash, but spatial
queries silently lose animation accuracy (quantified in bsa-format.md §动画包围盒).
Box generation IS available as an opt-in: `scripts/bsa_anim_boxes.py`
(v2.2 + 3 boxes from BMA skinning; spec "生成契约" section).
Both versions coexist in KB:CW and the engine handles both.
(2026-10-16: the former "Skyfallen emeshwrite.cpp" pointer was removed by user
ruling — that SDK source is not the official exporter and is not admissible
evidence.)
"""
import struct, json, math

BONE_STRIDE = 28  # 7 floats per bone slot

def label_hash(s: str) -> int:
    h = 0
    for i, ch in enumerate(s):
        ch_lower = ord(ch.lower())
        rot = i & 0x1f
        h ^= (ch_lower << rot | ch_lower >> (32 - rot)) & 0xFFFFFFFF
    return h

LABEL_ANIMATION_HEADER = label_hash("AnimationHeader")  # 0x00146521
LABEL_ANIMATION_FRAME  = label_hash("AnimationFrame")   # 0x00083521


def _read_bones(data, foff, bc):
    """Read bc bone slots starting at foff+4 (right after AnimationFrame label).
    Each slot: quat(16B) + pos(12B) = 28B.
    """
    bones = []
    for b_idx in range(bc):
        boff = foff + 4 + b_idx * 28
        pos = struct.unpack_from("<fff", data, boff + 16)
        quat = struct.unpack_from("<ffff", data, boff)
        bones.append((pos, quat))
    return bones


def bsa_validate(path):
    """Validate BSA file structure for debug diagnostics.

    Returns dict: ``{"ok": bool, "issues": [str], "header": dict|None}``.
    **Never raises** — all reads are bounds-checked, so it is safe to call on
    a corrupt/truncated file (the whole point for BSA debug use).

    Checks:
      - file length vs expected ``20 + fc*(bc*28+4) + trail``
      - AnimationHeader label == hash("AnimationHeader") = 0x00146521
      - first AnimationFrame label == hash("AnimationFrame") = 0x00083521
    """
    info = {"ok": True, "issues": [], "header": None}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        info["ok"] = False
        info["issues"].append(f"cannot read file: {e}")
        return info
    size = len(data)
    if size < 20:
        info["ok"] = False
        info["issues"].append(
            f"file too small for header: {size} bytes (< 20)")
        return info
    ver_packed, label_hdr, fc, bc = struct.unpack_from("<IIII", data, 0)
    stride = bc * 28 + 4
    ver_lo = ver_packed & 0xFFFF
    ver_hi = ver_packed >> 16
    has_trail = ver_packed >= 0x00020002
    trail_size = 76 if has_trail else 0
    expected = 20 + fc * stride + trail_size
    info["header"] = {
        "version_packed": ver_packed, "version_hi": ver_hi,
        "version_lo": ver_lo, "label_anim_header": label_hdr,
        "frame_count": fc, "bone_count": bc, "stride": stride,
        "expected_size": expected, "actual_size": size,
    }
    if label_hdr != LABEL_ANIMATION_HEADER:
        info["ok"] = False
        info["issues"].append(
            f"bad AnimationHeader label: 0x{label_hdr:08X} "
            f"(expected 0x{LABEL_ANIMATION_HEADER:08X})")
    if expected != size:
        info["ok"] = False
        info["issues"].append(
            f"size mismatch: actual {size} != expected {expected} "
            f"(fc={fc} bc={bc} stride={stride} trail={trail_size})")
    if size >= 24:
        first_frame_label = struct.unpack_from("<I", data, 20)[0]
        if first_frame_label != LABEL_ANIMATION_FRAME:
            info["ok"] = False
            info["issues"].append(
                f"bad AnimationFrame label: 0x{first_frame_label:08X} "
                f"(expected 0x{LABEL_ANIMATION_FRAME:08X})")
    return info


def read_bsa(path):
    """Read BSA file, return (header_dict, frames)."""
    with open(path, "rb") as f:
        data = f.read()

    ver_packed = struct.unpack_from("<I", data, 0)[0]
    anim_header_label = struct.unpack_from("<I", data, 4)[0]
    fc = struct.unpack_from("<I", data, 8)[0]
    bc = struct.unpack_from("<I", data, 12)[0]
    reserved = struct.unpack_from("<I", data, 16)[0]
    stride = bc * 28 + 4

    hdr = {
        "version_packed": ver_packed,
        "version_lo": ver_packed & 0xFFFF,
        "version_hi": ver_packed >> 16,
        "label_anim_header": anim_header_label,
        "frame_count": fc, "bone_count": bc,
        "reserved": reserved, "stride": stride,
    }

    frames = []
    for f_idx in range(fc):
        foff = 20 + f_idx * stride
        frames.append(_read_bones(data, foff, bc))

    return hdr, frames


def _write_bones(buf, foff, frames, f_idx, bc):
    """Write bc bone slots starting at foff+4."""
    fr = frames[f_idx]
    for b_idx in range(bc):
        pos, quat = fr[b_idx]
        boff = foff + 4 + b_idx * 28
        struct.pack_into("<ffff", buf, boff, *quat)
        struct.pack_into("<fff", buf, boff + 16, *pos)


def write_bsa(path, header, frames, sentry_data=None):
    """Write BSA file with uniform layout (all bc bones as 28B slots at +4).

    Default version is **v2.0** (no anim-box section).  Pass ``version_lo=2`` in
    the *header* dict to write v2.2 with the section.  ``sentry_data``, if given,
    provides the 72 payload bytes (3 × 24B: min.xyz + max.xyz per box).
    """
    fc = len(frames)
    bc = header.get("bone_count", len(frames[0]) if frames else 0)
    stride = bc * 28 + 4
    ver_lo = header.get("version_lo", 0)  # default: v2.0 (no anim boxes)
    ver_hi = header.get("version_hi", 2)
    ver_packed = (ver_hi << 16) | ver_lo

    # Anim-box section (legacy name "trail"): only present in v2.2+
    # v2.0 = 0x00020000, v2.2 = 0x00020002
    has_trail = ver_packed >= 0x00020002
    trail_size = 4 + 3 * 24 if has_trail else 0  # count(4) + 3×24B entries

    buf = bytearray(20 + fc * stride + trail_size)

    struct.pack_into("<I", buf, 0, ver_packed)
    struct.pack_into("<I", buf, 4, header.get("label_anim_header", LABEL_ANIMATION_HEADER))
    struct.pack_into("<I", buf, 8, fc)
    struct.pack_into("<I", buf, 12, bc)
    struct.pack_into("<I", buf, 16, header.get("reserved", 0))

    for f_idx in range(fc):
        foff = 20 + f_idx * stride
        struct.pack_into("<I", buf, foff, LABEL_ANIMATION_FRAME)
        _write_bones(buf, foff, frames, f_idx, bc)

    if has_trail:
        sentry_off = 20 + fc * stride
        struct.pack_into("<I", buf, sentry_off, 0x00000003)
        if sentry_data is not None and len(sentry_data) >= 72:
            buf[sentry_off+4:sentry_off+76] = sentry_data[:72]

    with open(path, "wb") as f:
        f.write(buf)
    return len(buf)


def bsa_info(path):
    hdr, frames = read_bsa(path)
    fc, bc = hdr["frame_count"], hdr["bone_count"]
    stride = bc * 28 + 4
    vp = (hdr['version_hi'] << 16) | hdr['version_lo']
    trail_size = 76 if vp >= 0x00020002 else 0
    total = 20 + fc * stride + trail_size
    print(f"BSA: {path}")
    vp = (hdr['version_hi'] << 16) | hdr['version_lo']
    print(f"  Version: {hdr['version_lo']}.{hdr['version_hi']} (packed=0x{vp:08X})")
    print(f"  Bones: {bc}, Frames: {fc}")
    print(f"  Stride: {stride} bytes (bc*28+4)")
    print(f"  Total size: {total} bytes")
    print(f"  Label: {hdr.get('label_anim_header',0):08X}, Reserved: {hdr.get('reserved',0):08X}")
    if frames:
        pos, quat = frames[0][0]
        print(f"  Frame 0, Slot 0: pos({pos[0]:.4f}, {pos[1]:.4f}, {pos[2]:.4f}) quat({quat[0]:.4f}, {quat[1]:.4f}, {quat[2]:.4f}, {quat[3]:.4f})")
        pos, quat = frames[-1][0]
        print(f"  Frame {fc-1}, Slot 0: pos({pos[0]:.4f}, {pos[1]:.4f}, {pos[2]:.4f}) quat({quat[0]:.4f}, {quat[1]:.4f}, {quat[2]:.4f}, {quat[3]:.4f})")
    return hdr, frames


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        bsa_info(sys.argv[1])
