# gobj_extract.py -- extract mesh / material / skeleton / animation data from a HoMM6 .gobj
#
# Everything here relies ONLY on the parts of spec/gobj-format.md that are marked
# [FILE] (structure, verified on 5 retail files) or [EMP] (payload layouts derived
# from the bytes of those files).  Items still marked as evidence gaps in the spec
# are exported raw, never interpreted.
#
# Resolved 2026-10-16 (spec 4.3/4.4/4.5, gaps G1/G2/G7 closed by corpus-wide
# numeric reproduction -- see spec 5.5 and out/gobj_bind_validate.txt):
#   * section-1 bone transform = INVERSE of the composed world bind transform
#   * section-2 id=64          = node PARENT array (0xFFFF = root)
#   * bone u16[0]              = node index (u16[1..3] still unknown, gap G4)
#   * animation channel tag    = transform component (5..7 pos, 8..11 quat, 12 scale)
#   * key element              = {t frames, value, slope_in, slope_out}, piecewise linear
#   * animation id=32 u16      = frame count
#
# usage:
#   python -B gobj_extract.py <file.gobj> [--json out.json] [--obj out.obj]
#                              [--raw outdir] [--quiet]
#
# --raw writes <outdir>/<stem>.geo<i>.vtx and .idx (raw buffers, for the converter)
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gobj_parse as G  # noqa: E402

PROPS = (0x00, 0x10, 0x20, 0x30)
TERM = 0x02
TEX_EXT = (".tga", ".dds", ".png", ".bmp", ".jpg", ".jpeg", ".tif")
VSTRIDE = 64


# ---------------------------------------------------------------- primitives
def u16(b, o=0):
    return int.from_bytes(b[o:o + 2], "little")


def u32(b, o=0):
    return int.from_bytes(b[o:o + 4], "little")


def i32(b, o=0):
    return int.from_bytes(b[o:o + 4], "little", signed=True)


def f32(b, o=0):
    return struct.unpack_from("<f", b, o)[0]


def f16(b, o=0):
    return struct.unpack_from("<e", b, o)[0]


def is_prop(r):
    return r.kind in PROPS


def r_id(r):
    """element id of a 0x04/0x35 record; tag of a 0x31 record"""
    return r.tag[0] if r.tag else None


def r_lvl(r):
    return (r.tag[1] // 0x10) if (r.tag and len(r.tag) > 1) else None


def rid(recs, val):
    return [r for r in recs if r.kind == 0x04 and r_id(r) == val]


def blocks(recs, val=None):
    return [r for r in recs if r.kind == 0x35 and (val is None or r_id(r) == val)]


def inlines(recs, tag=None):
    return [r for r in recs if r.kind == 0x31 and (tag is None or r_id(r) == tag)]


def prop(recs, pid):
    return [r for r in recs if is_prop(r) and r.pid == pid]


def prop1(recs, pid):
    f = prop(recs, pid)
    return f[0] if f else None


def value(d, r):
    return d[r.payload:r.payload + r.size]


def one_rid(recs, val):
    """the single 0x04 record with this id, or None"""
    f = rid(recs, val)
    return f[0] if f else None


def buffer_leaf(d, r):
    """A 'leaf' whose region is  PROP(id=1,count) [PROP(id=2,blob)] TERM.

    This is the generic shape of every raw byte buffer in the format
    (vertex buffers, index buffers, animation channels, ...).
    Returns (count, blob_off, blob_size, elemsize) or None.
    """
    sub = r.sub
    if sub is None:
        return None
    cp = prop1(sub, 1)
    if cp is None:
        return None
    rest = [x for x in sub if not G.is_term(x.kind)]
    if len(rest) not in (1, 2):
        return None
    count = u32(value(d, cp)) if cp.size == 4 else int.from_bytes(value(d, cp), "little")
    boff, bsize = 0, 0
    if len(rest) == 2:
        bp = rest[1]
        if not (is_prop(bp) and bp.pid == 2):
            return None
        boff, bsize = bp.payload, bp.size
    es = (bsize // count) if count else 0
    return count, boff, bsize, es


# ---------------------------------------------------------------- vertex data
def snorm8(x):
    """DEPRECATED (v2.7): the s8/127 reading.  Kept only so old callers do not
    silently change meaning; the engine formula is `unpack_ubyte4` below.
    It is wrong for 0xFF (gives +2.008, out of range)."""
    return max(x / 127.0, -1.0)


def snorm16(x):
    return x / 32767.0


def unpack_ubyte4(b):
    """Utilities.hlsl:37-47 `UnpackUByte4` -> byte/255*2-1.

    This is the ENGINE formula for the NORMAL and TANGENT attributes
    (spec/gobj-format.md 4.2, G5; the old `s8/127` reading is wrong and
    overflows to +2.008 on the byte 0xFF)."""
    return [(b[i] / 255.0) * 2.0 - 1.0 for i in range(3)]


def decode_vertices(blob):
    """64-byte stride, layout per spec/gobj-format.md 4.2 (v2.7):

        0  POSITION   FLOAT16_4 (xyz + w)      8  NORMAL   UBYTE4
       12  TANGENT    UBYTE4 (w = binormal sign) 16 TEXCOORD0 SHORT2N
       20  TEXCOORD3  SHORT2N (always 0)      24  COLOR0   UBYTE4
       28  BLENDWEIGHT FLOAT4                 44  BLENDINDICES UBYTE4
       48  POSITION1  (instancing slot, always 0)
    """
    out = []
    for o in range(0, len(blob), VSTRIDE):
        v = blob[o:o + VSTRIDE]
        out.append({
            "pos": [round(f16(v, 0), 6), round(f16(v, 2), 6), round(f16(v, 4), 6)],
            "w": round(f16(v, 6), 6),
            "nrm": [round(x, 6) for x in unpack_ubyte4(v[8:11])],
            "tan": [round(x, 6) for x in unpack_ubyte4(v[12:15])],
            "tan_w": v[15],          # raw byte 3; shader uses -sign(unpack(w)) as the binormal sign
            "nrm_w": v[11],          # raw byte 3 of NORMAL (0 in the whole corpus)
            "uv": [round(snorm16(u16(v, 16)), 6), round(snorm16(u16(v, 18)), 6)],
            "uv3": [round(snorm16(u16(v, 20)), 6), round(snorm16(u16(v, 22)), 6)],
            "color": list(v[24:28]),
            "bones": list(v[44:48]),
            "weights": [round(f32(v, 28 + 4 * i), 6) for i in range(4)],
            "pos1_zero": not any(v[48:64]),
            "res24": i32(v, 24),
            "res8w": v[11], "res12w": v[15],
        })
    return out


# ---------------------------------------------------------------- extractors
def find_secs(recs):
    """top level = 4 nested blocks, ids 16/32/48/64"""
    secs = {}
    for r in blocks(recs):
        secs.setdefault(r_id(r), r)
    return secs


def extract_mesh(d, sec1):
    """sec1 = §1 (id=16): [descriptor, geometry, skeleton]"""
    res = {"geometry": [], "errors": []}
    # --- the asset descriptor table (constants 509/125/101/0) -----------------
    desc = blocks(sec1.sub, 16)
    if desc:
        dr = desc[0]
        cnt = prop1(dr.sub, 1)
        n = int.from_bytes(value(d, cnt), "little") if cnt else 0
        res["descriptor_count"] = n
        res["descriptor_entries"] = []
        for b in inlines(dr.sub, 2):
            ent = {}
            for v in rid(b.sub, 16):
                ent["a"] = u32(value(d, v))
            for v in rid(b.sub, 32):
                ent["b"] = u32(value(d, v))
            for v in rid(b.sub, 48):
                ent["c"] = u32(value(d, v))
            for v in rid(b.sub, 64):
                ent["d"] = u16(value(d, v))
            nb = blocks(b.sub, 80)
            if nb:
                p = prop1(nb[0].sub, 1)
                ent["sub1"] = int.from_bytes(value(d, p), "little") if p else None
                p = prop1(nb[0].sub, 2)
                ent["sub2"] = u16(value(d, p)) if p else None
                # 完整数组：引擎侧 sub_A3EEF0 把 +0x10 当作 CArray<u16>（0xA3DBF0）读入，
                # 元素是该几何块可用的骨表号，子网格用 SBatch.flags 作为下标
                # （spec/gobj-format.md 4.2.1 v2.11）。
                if p:
                    blob = value(d, p)
                    ent["list"] = [int.from_bytes(blob[k:k + 2], "little")
                                   for k in range(0, len(blob) - 1, 2)]
                else:
                    ent["list"] = []
            res["descriptor_entries"].append(ent)

    # --- geometry: mesh name -> material slot -> N geometry blocks -----------
    gn = blocks(sec1.sub, 32)
    if not gn:
        res["errors"].append("no geometry block (id=32) in §1")
        return res
    node = gn[0]
    inl = inlines(node.sub, 2)
    if not inl:
        res["errors"].append("geometry wrapper not a 31 02 block")
        return res
    # §1.id=32 里可以有 **N 个几何对象**（spec/gobj-format.md §4.1 v2.12，2026-10-21）：
    # 全库 1994 个模型里 1980 个是 1 个、10 个是 2 个、3 个是 4 个、1 个是 6 个。
    # 旧实现只取 inl[0] ⇒ Celestial 的身体（c:Celestial_baseShape, 6636 t）等
    # 14 个模型的第 2..N 个对象被整段丢掉。这里按文件顺序全部展平，块内
    # 索引缓冲各自从 0 开始，build_mesh 逐块拼接（与 ghoul 的 5 块同一路径）。
    res["objects"] = []
    gi = 0
    for oi, obj in enumerate(inl):
        oinfo = {"index": oi}
        nm = one_rid(obj.sub, 16)
        if nm:
            oinfo["name"] = value(d, nm).rstrip(b"\0").decode("latin1", "replace")
        nxt = blocks(obj.sub, 32)
        if not nxt:
            oinfo["error"] = "no geometry container (35 20 30)"
            res["objects"].append(oinfo)
            continue
        inl2 = inlines(nxt[0].sub, 2)
        if inl2:
            ms = one_rid(inl2[0].sub, 16)
            if ms:
                oinfo["material_slot"] = value(d, ms).rstrip(b"\0").decode("latin1", "replace")
        nxt2 = blocks(inl2[0].sub, 32) if inl2 else []
        if not nxt2:
            oinfo["error"] = "no geometry list (35 20 40)"
            res["objects"].append(oinfo)
            continue
        gnode = nxt2[0]
        cp = prop1(gnode.sub, 1)
        oinfo["geometry_count"] = int.from_bytes(value(d, cp), "little") if cp else None
        oinfo["blocks"] = len(inlines(gnode.sub, 2))
        res["objects"].append(oinfo)
        for blk in inlines(gnode.sub, 2):
            rec = {"gi": gi, "obj": oi, "obj_name": oinfo.get("name"),
                   "material_slot": oinfo.get("material_slot")}
            gi += 1
            for want, tag in ((16, "vertex"), (32, "index"), (48, "meta")):
                nb = blocks(blk.sub, want)
                if not nb:
                    rec.setdefault("errors", []).append("missing %s block" % tag)
                    continue
                if tag == "meta":
                    # shape: PROP(id=1, M) + M x (31 02 -> [id16 u16, id32 u16, id48 u32, id64 u32]) + TERM
                    # => M submesh descriptors {slot, flags, indexOffset, triCount}   [FILE]
                    cp = prop1(nb[0].sub, 1)
                    rec["submesh_count_prop"] = (int.from_bytes(value(d, cp), "little")
                                                 if cp is not None else None)
                    subs = []
                    for mm in inlines(nb[0].sub):
                        s = {}
                        f = one_rid(mm.sub, 16)
                        s["slot"] = u16(value(d, f)) if f else None
                        f = one_rid(mm.sub, 32)
                        s["flags"] = u16(value(d, f)) if f else None
                        f = one_rid(mm.sub, 48)
                        s["index_off"] = u32(value(d, f)) if f else None
                        f = one_rid(mm.sub, 64)
                        s["numTris"] = u32(value(d, f)) if f else None
                        subs.append(s)
                    off = 0
                    for s in subs:
                        s["index_off_contiguous"] = (s["index_off"] == off)
                        off += 3 * (s["numTris"] or 0)
                    rec["submeshes"] = subs
                    rec["num_tris_from_submeshes"] = sum(s["numTris"] or 0 for s in subs)
                    it = rec.get("num_tris_from_index")
                    rec["numTris_ok"] = ((rec["num_tris_from_submeshes"] == it)
                                         if it is not None else None)
                    continue
                b = buffer_leaf(d, nb[0])
                if b is None:
                    rec.setdefault("errors", []).append("%s leaf is not count+blob" % tag)
                    continue
                count, boff, bsize, es = b
                rec[tag] = {"count": count, "bytes": bsize, "elemsize": es,
                            "off": boff}
                if tag == "vertex":
                    if bsize % VSTRIDE:
                        rec["errors"] = rec.get("errors", []) + [
                            "vertex bytes %d not a multiple of %d" % (bsize, VSTRIDE)]
                    rec["vertex_count"] = bsize // VSTRIDE if bsize % VSTRIDE == 0 else None
                elif tag == "index":
                    rec["index_count"] = bsize // 2
                    rec["num_tris_from_index"] = bsize // 6
            res["geometry"].append(rec)
    # 兼容旧调用方：这两个键仍表示"第一个对象"（spec §4.1 v2.12）
    if res["objects"]:
        first = res["objects"][0]
        res["mesh_name"] = first.get("name")
        res["material_slot"] = first.get("material_slot")
        res["geometry_count"] = first.get("geometry_count")
    return res


def collect_textures(d, recs, out):
    """any property value that is printable ASCII ending in a texture extension"""
    for r in recs:
        if is_prop(r) and r.size >= 5:
            raw = value(d, r)
            if b"\0" in raw[:-1]:
                continue
            s = raw.rstrip(b"\0")
            if all(32 <= c < 127 for c in s):
                t = s.decode("latin1")
                if t.lower().endswith(TEX_EXT):
                    out.append({"off": r.off, "id": r.pid, "path": t})
        if r.sub:
            collect_textures(d, r.sub, out)


def extract_materials(d, rec):
    m = {"materials": [], "textures": []}
    # material names: a property (any id) inside §3 whose value is a short string
    collect_textures(d, rec.sub or [], m["textures"])
    for b in inlines(rec.sub or [], 2):
        for nb in blocks(b.sub, 32):
            for p in nb.sub or []:
                # 2026-10-23: the name may legitimately be EMPTY (`size = 1`, a lone
                # NUL) -- 1009 of the 2008 material-bearing .gobj files in the corpus
                # have no material names at all (spec/gobj-format.md §3).  The old
                # `and s` test threw those away, which made `parse_materials` return
                # 0 and collapsed every multi-material model into one.
                if is_prop(p) and 1 <= p.size <= 64:
                    s = value(d, p).rstrip(b"\0")
                    if all(32 <= c < 127 for c in s):
                        m["materials"].append({"off": p.off, "id": p.pid,
                                               "name": s.decode("latin1")})
    return m


def extract_skeleton(d, sec1, sec2):
    sk = {}
    # §1.id=48 : bone descriptors  {40-byte transform, 4 x u16}
    b48 = blocks(sec1.sub, 48)
    if b48:
        inner = blocks(b48[0].sub, 16)
        if inner:
            bones = []
            cp = prop1(inner[0].sub, 1)
            sk["bone_count_prop"] = (int.from_bytes(value(d, cp), "little")
                                     if cp else None)
            for blk in inlines(inner[0].sub, 2):
                b = {"u16": []}
                tv = one_rid(blk.sub, 16)
                if tv and tv.size == 40:
                    # INVERSE bind transform (spec 4.3)
                    b["transform"] = decode_trs(value(d, tv))
                for i in (32, 48, 64, 80):
                    v = one_rid(blk.sub, i)
                    b["u16"].append(u16(value(d, v)) if v else None)
                # u16[0] = NODE index into the section-2 node space (G7 closed);
                # u16[1..3] still unknown (G4).  AntonMainMenu: (n, 0xFFFF, 0, 0xFFFF)
                b["node"] = b["u16"][0] if b["u16"] else None
                bones.append(b)
            sk["bones"] = bones
            sk["bone_u16_names"] = ["node", "?", "?", "?"]
    # §2.id=48 : bind pose (one 40-byte transform per bone)
    if sec2 is not None:
        n48 = blocks(sec2.sub, 48)
        if n48:
            cp = prop1(n48[0].sub, 1)
            sk["bind_pose_count"] = int.from_bytes(value(d, cp), "little") if cp else None
            pose = []
            for blk in inlines(n48[0].sub, 2):
                tv = one_rid(blk.sub, 16)
                pose.append(decode_trs(value(d, tv)) if tv and tv.size == 40 else None)
            sk["bind_pose"] = pose
        n64 = blocks(sec2.sub, 64)
        if n64:
            b = buffer_leaf(d, n64[0])
            if b and b[3] == 2:
                ub = d[b[1]:b[1] + b[2]]
                sk["u16_array"] = [u16(ub, i) for i in range(0, len(ub) - 1, 2)]
                # section-2 id=64 IS the node parent array (G7 closed, spec 4.4/5.5):
                # one entry per node, 0xFFFF = root.  "parents[j]" = parent of node j.
                sk["parents"] = sk["u16_array"]
                sk["parent_root_sentinel"] = 0xFFFF
            nb = blocks(sec2.sub, 80)
            if nb:
                names = []
                for inl in inlines(nb[0].sub, 2):
                    v = one_rid(inl.sub, 16)
                    if v is not None:
                        names.append(value(d, v).rstrip(b"\0").decode("latin1", "replace"))
                sk["names"] = names
    return sk


def decode_trs(b):
    """40-byte transform: 3 f32 position, 3 f32 scale, 4 f32 quaternion.

    Field order / quaternion sign resolved 2026-10-16 (spec §4.3, G2 closed):
    the quaternion is stored (x, y, z, w) -- w LAST (the community plugin's
    "pos + quat with -w" reading is wrong).

    NB for section-1 bones (sk["bones"][i]["transform"]) this is the INVERSE of the
    composed world bind transform:
        M3 = R(quat) * diag(scale)          (M3^-1 = diag(1/scale) * R(quat)^T)
        pos = -M3^-1 * world_pos,  scale = column norms of M3^-1,  quat = q^-1
    whereas section-2 transforms (sk["bind_pose"][i]) are ordinary LOCAL transforms
    that compose down the parent array:
        pos = parent.pos + R(parent.quat) * (parent.scale (.) local.pos)
        quat = parent.quat * local.quat,  scale = parent.scale (.) local.scale
    """
    if len(b) != 40:
        return None
    f = [round(f32(b, 4 * i), 6) for i in range(10)]
    return {"pos": f[0:3], "scale": f[3:6], "quat": f[6:10]}


# animation channel tag -> transform component (G1 closed 2026-10-16, spec 4.5)
CHANNEL_COMPONENT = {5: "pos.x", 6: "pos.y", 7: "pos.z",
                     8: "quat.x", 9: "quat.y", 10: "quat.z", 11: "quat.w",
                     12: "scale"}
# 16-byte key element field names: {t (frames), value, tangent_a, tangent_b}.
# Sampling model (spec 4.5, corrected 2026-10-16 v2.5): cubic HERMITE per segment
# using (value[i], tangent_b[i]) -> (value[i+1], tangent_a[i+1]); tangents are in
# dv/dt per frame.  Only ~80% of segments happen to be straight (both tangents ==
# the secant) -- an earlier "piecewise linear" claim came from a single hand-picked
# channel and is wrong.  Evidence: tools/gobj_anim_tangents.py.
KEY_FIELDS = ["t", "value", "tangent_a", "tangent_b"]


def key_quant_scale(d, ch):
    """f32 dequantisation scale of an ``elemsize == 8`` channel, or None.

    spec/gobj-format.md 4.5.2: a quantised channel node carries a sibling
    ``PROP(id=4, 4 bytes)`` right after its ``31 03`` leaf.  All 937,318 es8
    channel leaves in the corpus have it; a missing/invalid one must never be
    papered over with a guessed scale (spec 9.8).
    """
    q = prop1(ch.sub, 4)
    if q is None or q.size != 4:
        return None
    v = f32(value(d, q))
    if not (v == v) or v in (float("inf"), float("-inf")) or v == 0.0:
        return None
    return v


def extract_animations(d, sec2):
    out = []
    if sec2 is None:
        return out
    n16 = blocks(sec2.sub, 16)
    if not n16:
        return out
    for blk in inlines(n16[0].sub, 2):
        nm = one_rid(blk.sub, 16)
        if nm is None:
            continue
        a = {"name": value(d, nm).rstrip(b"\0").decode("latin1", "replace")}
        p = one_rid(blk.sub, 32)
        # id=32 u16 = FRAME COUNT (G1 closed: Idle = 89 = last key's t)
        a["u16"] = u16(value(d, p)) if p else None
        a["frame_count"] = a["u16"]
        p = one_rid(blk.sub, 48)
        a["u8"] = value(d, p)[0] if p else None
        a["flags"] = a["u8"]
        a["key_fields"] = list(KEY_FIELDS)
        # the channel container: 35 id=80  -> 31 02 -> 35 id=19 -> 8 channels/bone
        cont = blocks(blk.sub, 80)
        a["bones"] = []
        # channels whose group tag says "quantised" but that carry no usable
        # PROP(id=4).  Never guessed -- reported and counted (spec 9.8).
        undecodable = []
        if cont:
            cp = prop1(cont[0].sub, 1)
            a["bone_count"] = int.from_bytes(value(d, cp), "little") if cp else None
            for gi, g in enumerate(inlines(cont[0].sub, 2)):
                gn = blocks(g.sub)
                if not gn:
                    continue
                # tag[0] 0x13 = 16-byte f32 keys, 0x14 = 8-byte s16 * scale
                # (spec 4.5.2; corpus-wide, 1,014,413 groups, 0 violations)
                enc = r_id(gn[0])
                for bi, ch in enumerate(inlines(gn[0].sub)):
                    if r_id(ch) in (None,) or r_id(ch) == 3:
                        pass
                    q = key_quant_scale(d, ch) if enc == 0x14 else None
                    for c in inlines(ch.sub, 3):
                        b = buffer_leaf(d, c)
                        if b is None:
                            continue
                        cnt, boff, bsize, es = b
                        blob = d[boff:boff + bsize]
                        keys = []
                        if es == 16:
                            for i in range(cnt):
                                o = i * 16
                                keys.append([round(f32(blob, o), 5),
                                             round(f32(blob, o + 4), 5),
                                             round(f32(blob, o + 8), 5),
                                             round(f32(blob, o + 12), 5)])
                        elif es == 8 and q is not None:
                            # {u16 t, s16 value, s16 tangent_a, s16 tangent_b} * q
                            for i in range(cnt):
                                o = i * 8
                                t, kv, ka, kb = struct.unpack_from("<H3h", blob, o)
                                keys.append([t, round(kv * q, 5),
                                             round(ka * q, 5), round(kb * q, 5)])
                        elif es == 8:
                            undecodable.append({"group": gi, "channel": r_id(ch),
                                                "count": cnt, "elemsize": es})
                        tag = r_id(ch)
                        # NB: the channels are grouped per NODE, and the group order
                        # matches the section-2 names/bind-pose node order.  Group index
                        # == node index when bone_count == node count (verified:
                        # AntonMainMenu 124/124, Anton 68/68); Acamas has per-animation
                        # group counts of 105 or 133, so the mapping is not proven there
                        # (open gap G9) -- hence "group", not "node".
                        a["bones"].append({"channel": tag,
                                           "component": CHANNEL_COMPONENT.get(tag),
                                           "group": gi, "count": cnt,
                                           "elemsize": es, "keys": keys})
        if undecodable:
            # loud, counted, never silently static (spec 9.8 rule 2)
            a["undecodable_channels"] = undecodable
        out.append(a)
    return out


def undecodable_channels(anims):
    """-> [(anim name, n channels)] for clips with un-decodable es8 channels.

    Callers that write a BSA must treat a non-empty result as a hard error
    (or an explicit, reported degradation).  `gobj-format.md` 9.8 rule 2.
    """
    return [(a.get("name"), len(a.get("undecodable_channels") or []))
            for a in (anims or []) if a.get("undecodable_channels")]


def extract_bbox(d, sec4):
    if sec4 is None:
        return None
    for i in (16, 32):
        nb = blocks(sec4.sub, i)
        if nb:
            vs = rid(nb[0].sub, 16)
            vs += rid(nb[0].sub, 32)
            if len(vs) == 2:
                mn = [round(f32(value(d, vs[0]), 4 * k), 5) for k in range(3)]
                mx = [round(f32(value(d, vs[1]), 4 * k), 5) for k in range(3)]
                return {"min": mn, "max": mx, "block": i}
    return None


# ---------------------------------------------------------------- obj / raw
def write_obj(path, d, mesh, geo, mat):
    vbase = 1
    lines = ["# %s" % os.path.basename(path), "mtllib %s.mtl" % os.path.splitext(
        os.path.basename(path))[0]]
    for b in geo:
        lines.append("o geo%d" % b["gi"])
        if "vertex_count" in b and b["vertex_count"]:
            recs = b.get("_verts") or []
            for v in recs:
                lines.append("v %.6f %.6f %.6f" % tuple(v["pos"]))
            for v in recs:
                lines.append("vt %.6f %.6f" % tuple(v["uv"]))
            for v in recs:
                lines.append("vn %.6f %.6f %.6f" % tuple(v["nrm"]))
            n = len(recs)
            idx = b.get("_idx") or []
            subs = b.get("submeshes") or []
            if subs:
                off = 0
                for si, s in enumerate(subs):
                    lines.append("g geo%d_sub%d_slot%s_tris%s" % (
                        b["gi"], si, s.get("slot"), s.get("numTris")))
                    end = off + 3 * (s.get("numTris") or 0)
                    for t in range(off, min(end, len(idx)) - 2, 3):
                        a, bb, c = idx[t], idx[t + 1], idx[t + 2]
                        lines.append("f %d/%d/%d %d/%d/%d %d/%d/%d" % (
                            vbase + a, vbase + a, vbase + a,
                            vbase + bb, vbase + bb, vbase + bb,
                            vbase + c, vbase + c, vbase + c))
                    off = end
            else:
                for t in range(0, len(idx) - 2, 3):
                    a, bb, c = idx[t], idx[t + 1], idx[t + 2]
                    lines.append("f %d/%d/%d %d/%d/%d %d/%d/%d" % (
                        vbase + a, vbase + a, vbase + a,
                        vbase + bb, vbase + bb, vbase + bb,
                        vbase + c, vbase + c, vbase + c))
            vbase += n
    lines.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    # a minimal mtl so viewers show something
    mp = os.path.splitext(path)[0] + ".mtl"
    texs = [t["path"] for t in (mat or {}).get("textures", [])]
    with open(mp, "w", encoding="utf-8", newline="\n") as f:
        f.write("newmtl Default\nKd 0.8 0.8 0.8\n")
        if texs:
            f.write("map_Kd %s\n" % os.path.basename(texs[0]))
    return len(lines)


def attach_buffers(d, mesh, geo):
    """decode every geometry block's vertex/index buffers into the record"""
    for b in geo:
        v = b.get("vertex")
        if not v:
            continue
        blob = d[v["off"]:v["off"] + v["bytes"]]
        if len(blob) % VSTRIDE == 0:
            b["_verts"] = decode_vertices(blob)
        i = b.get("index")
        if i:
            ib = d[i["off"]:i["off"] + i["bytes"]]
            b["_idx"] = [u16(ib, k) for k in range(0, len(ib) - 1, 2)]


def validate(head, geo, bbox):
    """independent sanity checks of the [EMP] payload layouts"""
    out = []
    for b in geo:
        vs = b.get("_verts") or []
        idx = b.get("_idx") or []
        if not vs:
            continue
        n = len(vs)
        mn = [min(v["pos"][k] for v in vs) for k in range(3)]
        mx = [max(v["pos"][k] for v in vs) for k in range(3)]
        out.append("geo%d v=%d i=%d idxmax=%d(%s) "
                   "bbox_from_verts=[%s]..[%s]" % (
                       b["gi"], n, len(idx), max(idx) if idx else -1,
                       "ok" if (not idx or max(idx) < n) else "OUT OF RANGE",
                       ", ".join("%.4f" % x for x in mn),
                       ", ".join("%.4f" % x for x in mx)))
        if bbox:
            bb = bbox
            bad_v = 0
            # allow a small tolerance: positions are f16, the bbox f32
            for v in vs:
                for k in range(3):
                    lo = bb["min"][k] - 0.02
                    hi = bb["max"][k] + 0.02
                    if not (lo <= v["pos"][k] <= hi):
                        bad_v += 1
                        break
            out.append("      verts outside §4 bbox = %d / %d" % (bad_v, n))
        ws = [sum(v["weights"]) for v in vs]
        good = sum(1 for w in ws if 0.97 <= w <= 1.03)
        zero = sum(1 for w in ws if w < 1e-6)
        out.append("      weight sums: in[0.97,1.03]=%d/%-6d zero=%d  min=%.4f max=%.4f" % (
            good, n, zero, min(ws), max(ws)))
        allb = [x for v in vs for x in v["bones"] if x != 255]
        nfirst = [v["bones"][0] for v in vs]
        out.append("      bone idx: all-4-slots distinct=%d max=%s ;; slot0 distinct=%d max=%s ;; "
                   "no-bone verts=%d ;; vertex @24 (w4) distinct=%s" % (
                       len(set(allb)), max(allb) if allb else None,
                       len(set(nfirst)), max(nfirst) if nfirst else None,
                       sum(1 for v in vs if all(x == 255 for x in v["bones"])),
                       sorted(set(v["res24"] for v in vs))[:3]))
    return out


# ---------------------------------------------------------------- main
def extract(path):
    d, h, recs, st = G.parse_file(path)
    if recs is None:
        return {"file": path, "status": st, "error": "parse failed"}
    secs = find_secs(recs)
    sec1, sec2, sec3, sec4 = secs.get(16), secs.get(32), secs.get(48), secs.get(64)
    out = {
        "file": os.path.basename(path),
        "size": len(d),
        "status": st,
        "header": {k: (v if not isinstance(v, bytes) else v.hex()) for k, v in h.items()},
        "sections": {("id%d" % k): (v.next - v.off) for k, v in secs.items()},
        "mesh": extract_mesh(d, sec1) if sec1 else None,
        "materials": extract_materials(d, sec3) if sec3 else None,
        "skeleton": extract_skeleton(d, sec1, sec2) if sec1 else None,
        "animations": extract_animations(d, sec2),
        "bbox": extract_bbox(d, sec4),
    }
    return out


def main():
    args = [a for a in sys.argv[1:]]
    if not args:
        print(__doc__ or "usage: gobj_extract.py <file.gobj> [--json f] [--obj f] [--raw dir]")
        return 2
    path = args[0]
    opt = {}
    i = 1
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            key = a[2:]
            opt[key] = args[i + 1] if (i + 1 < len(args) and not args[i + 1].startswith("--")) else True
            i += 2 if (i + 1 < len(args) and not args[i + 1].startswith("--")) else 1
        else:
            i += 1
    quiet = "quiet" in opt
    info = extract(path)
    m = info.get("mesh") or {}
    geo = m.get("geometry") or []
    attach_buffers(open(path, "rb").read(), m, geo)
    if "raw" in opt:
        d = open(path, "rb").read()
        rd = opt["raw"]
        os.makedirs(rd, exist_ok=True)
        stem = os.path.splitext(os.path.basename(path))[0]
        for b in geo:
            for tag, suff in (("vertex", "vtx"), ("index", "idx")):
                r = b.get(tag)
                if r:
                    p = os.path.join(rd, "%s.geo%d.%s" % (stem, b["gi"], suff))
                    open(p, "wb").write(d[r["off"]:r["off"] + r["bytes"]])
    if "json" in opt:
        j = dict(info)
        if j.get("mesh"):
            j["mesh"] = {k: v for k, v in j["mesh"].items()}
            j["mesh"]["geometry"] = [{k: v for k, v in b.items() if not k.startswith("_")}
                                     for b in j["mesh"]["geometry"]]
        open(opt["json"], "w", encoding="utf-8").write(json.dumps(j, indent=1))
    if "obj" in opt and geo:
        info["mesh"]["geometry"] = geo
        write_obj(opt["obj"], path, m, geo, info.get("materials"))
    if not quiet:
        print("file        %s (%d bytes) status=%s" % (info["file"], info["size"], info["status"]))
        print("sections    %s" % info["sections"])
        print("mesh        %s  material slot=%s  geometry blocks=%s" % (
            m.get("mesh_name"), m.get("material_slot"), m.get("geometry_count")))
        for b in geo:
            print("  geo%-3d verts=%-6s tris=%-6s submeshes=%-2s tris_sum=%-6s ok=%s %s" % (
                b["gi"], b.get("vertex_count"),
                b.get("num_tris_from_index"), len(b.get("submeshes") or []),
                b.get("num_tris_from_submeshes"), b.get("numTris_ok"),
                b.get("errors", "")))
            for si, s in enumerate(b.get("submeshes") or []):
                if not s.get("index_off_contiguous"):
                    print("      ! submesh%d not contiguous: %s" % (si, s))
        print("textures    %s" % [t["path"] for t in (info.get("materials") or {}).get("textures", [])])
        sk = info.get("skeleton") or {}
        print("skeleton    bones=%s bind_pose=%s names=%s" % (
            len(sk.get("bones") or []), len(sk.get("bind_pose") or []),
            len(sk.get("names") or [])))
        for a in info["animations"]:
            print("anim        %-16s u16=%-6s u8=%-4s bones=%s channels=%d" % (
                a.get("name"), a.get("u16"), a.get("u8"), a.get("bone_count"),
                len(a.get("bones") or [])))
        print("bbox        %s" % (info.get("bbox"),))
        if "check" in opt:
            for line in validate(info.get("header"), geo, info.get("bbox")):
                print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
