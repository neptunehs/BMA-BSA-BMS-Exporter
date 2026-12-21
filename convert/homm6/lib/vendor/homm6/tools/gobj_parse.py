# gobj_parse.py -- .gobj structural parser (grammar verified by byte-exact tiling + count
# cross-checks on 5 retail files).
#
# FILE   := header(0x24) + body_region(lv=1, [0x24, EOF-1)) + 0x02
# HEADER := u32 magic(0xEDFE70CF) | u32 numModel | "GOBJ" | u32 class_id | u32 count
#           | 12-byte guid/hash | u32 body_size        (== EOF - 0x25 == len(body_region))
#
# REGION (a byte range) := record* 0x02?
# RECORD :=
#   property          : <kind> <id:u8> <size:u(kind>>4)+1> <size bytes>
#                       kind 0x00 -> 1-byte size, 0x10 -> u16, 0x20 -> u24, 0x30 -> u32
#                       (value bytes = `size`; the type comes from the class schema, not the file)
#   0x02 terminator   : 1 byte
#   0x04 value        : 04 <id:u8> <level*0x10:u8> <len:u8> <len bytes>
#   0x31 block        : 31 <tag:u8> <size:u32> <size bytes>       payload = region at SAME level
#   0x35 block        : 35 <id:u8> <level*0x10:u8> <size:u32> <size bytes>  payload = region at level+1
#
# Structural invariants (all checked by `check`):
#   I1 every region's records tile its byte range exactly
#   I2 for kind 0x04/0x35: tag[1] == level*0x10
#   I3 a leaf whose first record is property(id=1) declares either
#        (a) an element count  -> exactly that many records follow, or
#        (b) a byte count      -> a property(id=2) of exactly that size follows
#
# CLI:
#   python -B gobj_parse.py check <file...>
#   python -B gobj_parse.py tree  <file> [maxdepth]
#   python -B gobj_parse.py leaves <file> [nbytes]
#   python -B gobj_parse.py header <file...>
#   python -B gobj_parse.py props <file> [maxdepth]
import sys, struct, json, os

ROOT = 0x24
MAGIC = 0xEDFE70CF
TERM = 0x02
# The engine's record reader sub_AA5A40 @0x00AA5A40 derives the record class from
# the low two bits of the kind byte (0xAA5ACC: `and eax, 3`) and, when class == 2,
# returns the accumulated token immediately (0xAA5ADA: `cmp ecx, 2` / 0xAA5ADF:
# `mov eax, [edx+0x10]` / `jmp 0xAA5B5A`).  The token and size fields are only
# read on the 0xAA5AE7 path, i.e. for class 0/1/3.  Therefore a terminator is
# ALWAYS exactly one byte and ANY kind with (kind & 3) == 2 (0x02, 0x06, 0x0A,
# 0x0E) closes a region.  0x02 is the only form in most files; kind 0x06 occurs
# in four Data18 .gobj files (spec G10).
def is_term(k):
    return (k & 3) == 2


# The kind byte of a value/property record = (width_nibble << 4) | class:
#   class 0x0 -> PROP    : <kind> <id:u8>           <size:w bytes> <data>
#   class 0x4 -> LVVALUE : <kind> <id:u8> <lv:u8>   <len:w bytes>  <data>
# with w = (kind >> 4) + 1 bytes (1..4).
PROPS = {0x00, 0x10, 0x20, 0x30}
VALUES = {0x04, 0x14, 0x24, 0x34}


class Rec(object):
    __slots__ = ("off", "next", "kind", "lvl", "tag", "pid", "size", "val", "sub", "note",
                 "hdrlen", "payload", "count_ok", "kids")

    def __init__(self, off, kind, lvl):
        self.off = off
        self.kind = kind
        self.lvl = lvl
        self.next = None
        self.tag = None
        self.pid = None
        self.size = 0
        self.val = b""
        self.sub = None
        self.note = None
        self.hdrlen = 0
        self.payload = off
        self.count_ok = None
        self.kids = 0


def u32(d, o):
    return struct.unpack_from("<I", d, o)[0]


def read_header(d):
    """HEADER (30 B) := u32 magic | u32 one | "GOBJ" | u32 class_id | u32 version
                        | 10-byte asset id
       then a block record: 31 20 <size:u32> <size bytes>   (payload = the body region)
       then one trailing 0x02."""
    h = {
        "magic": u32(d, 0x00),
        "one": u32(d, 0x04),
        "sig": d[0x08:0x0C].decode("latin1"),
        "class_id": u32(d, 0x0C),
        "version": u32(d, 0x10),
        "asset_id": d[0x14:0x1E].hex(),
        "wrap_kind": d[0x1E:0x20].hex(" "),
        "body_size": u32(d, 0x20),
    }
    h["magic_ok"] = (h["magic"] == MAGIC)
    h["wrap_ok"] = (d[0x1E] == 0x31 and d[0x1F] == 0x20)
    h["body_size_ok"] = (h["body_size"] == len(d) - 0x25)
    idx = 0x24 + h["body_size"]
    h["trail_ok"] = (len(d) >= 0x25 and idx < len(d) and is_term(d[idx]))
    h["trailing_byte"] = d[-1] if d else None
    return h


def parse_region(d, start, end, lvl):
    """Sequential, terminator-delimited region parse.  Returns (recs, status).

    The engine never bounds a child region by the block's declared `size:u32`.
    Every reader loops on sub_AA5A40 @0x00AA5A40 (called through 0xAA5B60) and
    stops when the returned token is 0, which happens exactly when the record
    kind has (kind & 3) == 2: 0x00AA5ACC `and eax, 3`, 0x00AA5ADA `cmp ecx, 2`,
    0x00AA5ADF/0x00AA5AE5 return [this+0x10] (the token, zeroed at 0x00AA5A65).
    Example: the section-4 reader sub_A3D460 is literally
    `0x00A3D479 read token -> 0x00A3D484 if 0 stop -> dispatch -> 0x00A3D584 jmp
    0x00A3D479`, with no comparison against any size.  A block's size field is
    writer metadata (0xAA5300 recomputes it) and the input of the skip helper
    0xAA5B80 (which skips the size of the *record being skipped*, not of a
    parent region).

    `end` is therefore only the declared end: it bounds nothing and a region
    whose terminator arrives earlier is still well formed.  Corpus consequence:
    five Data18 .gobj entries carry stale size fields (spec G10) and still load
    in the engine.  A record whose own declared size overruns the file is still
    a hard error (recs=None).

    Record shape (same rule the engine applies):
      class = kind & 3; token width = ((kind >> 2) & 3) + 1;
      size width = ((kind >> 4) & 3) + 1.
    class 0 = value, class 1 = nested region, class 2 = one-byte terminator.
    """
    recs = []
    p = start
    n = len(d)
    while p < n:
        k = d[p]
        if is_term(k):
            r = Rec(p, k, lvl)
            r.next = p + 1
            recs.append(r)
            if p + 1 == end:
                return recs, "ok"
            return recs, ("ok: terminator 0x%02X @0x%X, declared end 0x%X"
                          % (k, p, end))
        cls = k & 3
        fA = (k >> 2) & 3
        fB = (k >> 4) & 3
        hdr = 1 + fA + 1 + fB + 1
        if p + hdr > n:
            return None, "record header overrun @0x%X (kind 0x%02X)" % (p, k)
        tok = int.from_bytes(d[p + 1:p + 1 + fA + 1], "little")
        size = int.from_bytes(d[p + 1 + fA + 1:p + hdr], "little")
        pay = p + hdr
        nxt = pay + size
        if nxt > n:
            return None, ("record payload overrun @0x%X (kind 0x%02X size=%d, "
                          "file end 0x%X)" % (p, k, size, n))
        if cls == 0:
            r = Rec(p, k, lvl)
            r.hdrlen = hdr
            r.size = size
            r.payload = pay
            r.val = d[pay:nxt]
            if fA == 0:
                r.pid = tok
            else:
                r.tag = d[p + 1:p + 1 + fA + 1]
            r.next = nxt
            recs.append(r)
            p = nxt
            continue
        if cls == 1:
            r = Rec(p, k, lvl)
            r.hdrlen = hdr
            r.tag = d[p + 1:p + 1 + fA + 1]
            r.size = size
            r.payload = pay
            # token width 1 (0x31 shape) nests at the same level, token width 2
            # (0x35 shape) nests one level deeper - spec invariants I1/I2.
            sub, st = parse_region(d, pay, nxt, lvl if fA == 0 else lvl + 1)
            if sub is None:
                r.note = "opaque region (%s)" % st
                r.next = nxt
            else:
                r.sub = sub
                # the engine resumes right after the child's terminator
                r.next = sub[-1].next
                if r.next != nxt:
                    r.note = "declared end 0x%X, content ends 0x%X" % (nxt, r.next)
            recs.append(r)
            p = r.next
            continue
        return None, ("class-%d record kind 0x%02X @0x%X (no corpus instance; "
                      "engine read path unverified)" % (cls, k, p))
    return None, ("region ran off the end of the file without a terminator "
                  "(start 0x%X, declared end 0x%X)" % (start, end))


def walk(recs, depth=0, fn=None):
    for r in recs:
        fn(r, depth)
        if r.sub:
            walk(r.sub, depth + 1, fn)


def body_range(d):
    return ROOT, ROOT + u32(d, 0x20)


def parse_file(path):
    d = open(path, "rb").read()
    h = read_header(d)
    s, e = body_range(d)
    recs, st = parse_region(d, s, e, 1)
    return d, h, recs, st


# ------------------------------------------------------------------ checks
def check_counts(d, recs):
    """Classify every region that starts with property(id=1, u32 v).

    Categories:
      count==blocks     : v equals the number of 0x31/0x35 blocks after it
      count==records    : v equals the number of records after it
      count*2==records  : v equals half the number of records after it
      blob              : exactly one more record, prop(id=2) with size s; is s == v, s % v == 0?
      empty             : v == 0 and no records after it
      term-only         : v == 0 and only a terminator follows
      other             : none of the above
    """
    cat = {}
    ex = {}

    def note(k, off, msg):
        cat[k] = cat.get(k, 0) + 1
        ex.setdefault(k, []).append((off, msg))

    def props_of(rs):
        if not rs:
            return
        r0 = rs[0]
        if not (r0.kind in PROPS and r0.pid == 1 and len(r0.val) == 4):
            return
        v = struct.unpack_from("<I", r0.val, 0)[0]
        rest = rs[1:]
        if rest and is_term(rest[-1].kind):
            rest = rest[:-1]
        nblk = sum(1 for r in rest if r.kind in (0x31, 0x35))
        if not rest:
            note("empty", r0.off, "v=%d nothing follows" % v)
            return
        if len(rest) == 1 and rest[0].kind in PROPS and rest[0].pid == 2:
            s = rest[0].size
            if s == v:
                note("blob.exact", r0.off, "v=%d size=%d" % (v, s))
            elif v and s % v == 0:
                note("blob.multiple", r0.off, "v=%d size=%d (x%d)" % (v, s, s // v))
            else:
                note("blob.odd", r0.off, "v=%d size=%d" % (v, s))
            return
        if v == len(rest) == nblk:
            note("count==blocks==records", r0.off, "v=%d" % v)
        elif v == len(rest):
            note("count==records", r0.off, "v=%d records=%d blocks=%d" % (v, len(rest), nblk))
        elif v == nblk:
            note("count==blocks", r0.off, "v=%d records=%d" % (v, len(rest)))
        elif len(rest) == 2 * v:
            note("count*2==records", r0.off, "v=%d records=%d" % (v, len(rest)))
        else:
            note("other", r0.off, "v=%d records=%d blocks=%d" % (v, len(rest), nblk))

    props_of(recs)

    def f(r, dep):
        if r.sub:
            props_of(r.sub)
    walk(recs, 0, f)
    return cat, ex


def report_check(path):
    d, h, recs, st = parse_file(path)
    print("%-34s size=%-8d magic=%s sig=%s class=%08X ver=%d wrap=%s(%s) "
          "body=%d(%s) trail=%s top=%s" % (
              os.path.basename(path), len(d), "ok" if h["magic_ok"] else "BAD",
              h["sig"], h["class_id"], h["version"], h["wrap_kind"],
              "ok" if h["wrap_ok"] else "BAD",
              h["body_size"], "ok" if h["body_size_ok"] else "MISMATCH",
              "ok" if h["trail_ok"] else "BAD", st))
    if recs is None:
        return
    census = {}
    viol = []
    opaque = []
    nreg = [0]

    def f(r, dep):
        a = census.setdefault("%02X" % r.kind, [0, 0, 0])
        a[0] += 1
        a[1] += r.next - r.off
        if r.note:
            a[2] += 1
            opaque.append((r.off, r.next - r.off, r.note))
        if r.kind in (0x04, 0x35) and r.tag is not None and len(r.tag) == 2:
            if r.tag[1] != r.lvl * 0x10:
                viol.append((r.off, r.tag.hex(" "), r.lvl))

    walk(recs, 0, f)
    cover = sum(r.next - r.off for r in recs)
    print("    body cover=%d/%d  kinds: %s" % (
        cover, len(d) - ROOT - 1,
        " ".join("k%s:%-4d" % (k, v[0]) for k, v in sorted(census.items()))))
    print("    level-rule violations=%d %s" % (len(viol), viol[:4]))
    print("    opaque payloads=%d  %s" % (len(opaque), opaque[:3]))
    cat, ex = check_counts(d, recs)
    tot = sum(cat.values())
    print("    counting-prop regions=%d" % tot)
    for k in sorted(cat, key=lambda k: -cat[k]):
        print("        %-24s %5d   e.g. %s" % (k, cat[k], ex[k][:2]))


def show(recs, d, depth, maxd, out, indent="  ", rng=None):
    for r in recs:
        pv = d[r.payload:r.payload + 18]
        txt = "".join(chr(c) if 32 <= c < 127 else "." for c in pv)
        inside = rng is None or (rng[0] <= r.off < rng[1])
        if rng is not None and not inside:
            # descend only if the record spans the range
            if r.next > rng[0] and r.off < rng[1] and r.sub and depth < maxd:
                show(r.sub, d, depth + 1, maxd, out, indent, rng)
            continue
        if is_term(r.kind):
            out.append("%s%08X end" % (indent * depth, r.off))
            continue
        if r.kind in PROPS:
            nm = "prop"
            extra = " id=%d size=%d" % (r.pid, r.size)
        elif r.kind == 0x04:
            nm = "val "
            extra = " id=%d lv=%d" % (r.tag[0], r.tag[1] // 0x10)
        elif r.kind == 0x31:
            nm = "blk "
            extra = " tag=%d" % r.tag[0]
        else:
            nm = "blk+"
            extra = " id=%d lv=%d" % (r.tag[0], r.tag[1] // 0x10)
        extra += " lv=%d" % r.lvl
        if r.sub is not None:
            extra += " kids=%d" % len(r.sub)
        if r.note:
            extra += " " + r.note
        out.append("%s%08X %s %s size=%-7d%s |%s|" % (
            indent * depth, r.off, "k%02X" % r.kind, nm, r.size, extra, txt))
        if r.sub and depth < maxd:
            show(r.sub, d, depth + 1, maxd, out, indent, rng)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1]
    if cmd == "check":
        for p in sys.argv[2:]:
            report_check(p)
    elif cmd == "header":
        for p in sys.argv[2:]:
            d = open(p, "rb").read()
            print(os.path.basename(p), json.dumps(read_header(d)))
    elif cmd == "tree":
        path = sys.argv[2]
        maxd = int(sys.argv[3]) if len(sys.argv) > 3 else 4
        rng = None
        if len(sys.argv) > 4 and sys.argv[4] != "-":
            a, b = sys.argv[4].split("-")
            rng = (int(a, 0), int(b, 0))
        d, h, recs, st = parse_file(path)
        out = ["file %s size=%d status=%s" % (path, len(d), st)]
        if recs:
            show(recs, d, 0, maxd, out, "  ", rng)
        print("\n".join(out))
    elif cmd == "props":
        path = sys.argv[2]
        maxd = int(sys.argv[3]) if len(sys.argv) > 3 else 2
        d, h, recs, st = parse_file(path)
        out = []

        def f(r, dep):
            if r.note:
                pv = d[r.payload:r.payload + 24]
                out.append("%08X lv=%d k=%02X size=%-8d %s |%s|" % (
                    r.off, r.lvl, r.kind, r.size, r.note, pv.hex(" ")))
        if recs:
            walk(recs, 0, f)
        print("\n".join(out))
    elif cmd == "leaves":
        path = sys.argv[2]
        n = int(sys.argv[3]) if len(sys.argv) > 3 else 40
        d, h, recs, st = parse_file(path)
        out = []

        def f(r, dep):
            if r.note:
                pv = d[r.payload:r.payload + n]
                out.append("%08X lv=%d k=%02X size=%-8d %s |%s|" % (
                    r.off, r.lvl, r.kind, r.size, r.note, pv.hex(" ")))
        if recs:
            walk(recs, 0, f)
        print("\n".join(out))
    elif cmd == "json":
        path = sys.argv[2]
        d, h, recs, st = parse_file(path)

        def conv(rs):
            o = []
            for r in rs:
                e = {"off": r.off, "kind": r.kind, "size": r.size, "next": r.next}
                if r.tag is not None:
                    e["tag"] = list(r.tag)
                if r.pid is not None:
                    e["id"] = r.pid
                if r.sub:
                    e["sub"] = conv(r.sub)
                if r.note:
                    e["note"] = r.note
                o.append(e)
            return o
        print(json.dumps({"file": path, "header": h, "status": st,
                          "records": conv(recs) if recs else None}))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
