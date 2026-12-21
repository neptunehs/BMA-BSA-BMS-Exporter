"""orc_io.py -- pure-Python reader for Black Hole ORC archives (HoMM6).

Format authority (vendored copies live in homm6/vendor/orkdec/):

  * `ork_algo.h::ork_dec()`     -- keystream generator (ork_algo.h:119-144)
  * `ork_algo.h::orc_read()`    -- per-read re-seeding keyed by file offset
                                   (ork_algo.h:242-269)
  * `ork_algo.h::ork_crc_table` -- standard CRC-32 table (ork_algo.h:50-115)
  * `orkdec.c::orc_extract()`   -- archive walk: header+name decrypted,
                                   payload read PLAIN (orkdec.c:462-530)
  * `orkdec.c::g_orc_keys[]`    -- retail HoMM6 password (orkdec.c:76)
    Vendored from http://ftp.aluigi.altervista.org/papers/orkdec.zip (GPL-2.0+),
    fetched 2026-10-16.

Empirical (all 22 retail Data*.orc): the first 4 stored bytes are 32 75 bf 2c,
which is "PK\\x03\\x04" under this keystream.  Payloads are unencrypted but
deflate-compressed (method 8) or stored (method 0).

Cipher property that makes random access work: the key state is rebuilt from
the *read's start offset* plus the 32-byte password, so a record header can be
decrypted independently -- but MUST be decrypted from its own start offset.
"""
import json
import os
import struct
import sys
import zlib

PASSWORD_RETAIL = b"WgQgJ3vyYvAAkHHhFdueKh2ssZli8Ko4"   # orkdec.c:76
PASSWORD_DEMO = b"q7BS7XalNIWp8HNzkclPKZlhdm1vVCc6"     # orkdec.c:77

PK_LOCAL = 0x04034B50
PK_CENTRAL = 0x02014B50
PK_EOCD = 0x06054B50
LOCAL_HDR_SIZE = 30
MASK = 0xFFFFFFFF


def _build_crc_table():
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ (0xEDB88320 if c & 1 else 0)
        table.append(c & MASK)
    return table


_CRC = _build_crc_table()
assert _CRC[1] == 0x77073096 and _CRC[255] == 0x2D02EF8D   # ork_algo.h anchors


class Key(object):
    """ork_key_t (ork_algo.h:34-38)."""

    __slots__ = ("k1", "k2", "k3")

    def __init__(self, k1=0, k2=0, k3=0):
        self.k1, self.k2, self.k3 = k1 & MASK, k2 & MASK, k3 & MASK

    def advance(self, data, apply_xor):
        k1, k2, k3, tbl = self.k1, self.k2, self.k3, _CRC
        for i, b in enumerate(data):
            t = (k3 | 2) & MASK
            if apply_xor:
                b ^= ((t * (t ^ 1)) >> 8) & 0xFF
                data[i] = b
            k1 = tbl[(b ^ k1) & 0xFF] ^ (k1 >> 8)
            k2 = ((k2 + (k1 & 0xFF)) * 0x114E230B + 1) & MASK
            k3 = tbl[((k2 >> 24) ^ k3) & 0xFF] ^ (k3 >> 8)
        self.k1, self.k2, self.k3 = k1 & MASK, k2 & MASK, k3 & MASK
        return data

    def copy(self):
        return Key(self.k1, self.k2, self.k3)


def decode_name(raw):
    """Entry names are UTF-8 (verified: Data19 '...smoke 拷贝.dds' = 20 e6 8b b7 e8 b4 9d).

    orkdec writes the raw bytes to disk, so it is also UTF-8 there.  Fall back
    to cp1252 only if a name is not valid UTF-8 (nobody has produced such a name
    yet; the fallback exists so a single odd entry cannot abort a whole walk).
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def seed_for_offset(offset):
    """Offset-dependent initial state -- ork_algo.h:247-264."""
    r = offset % 3
    if r == 0:
        return Key(offset, 0x23456789, 0x34567890)
    if r == 1:
        return Key(0x12345678, offset, 0x34567890)
    return Key(0x12345678, 0x23456789, offset)


class OrcArchive(object):
    """Streaming read-only view of a .orc archive."""

    def __init__(self, path, password=PASSWORD_RETAIL):
        self.path = path
        self.password = password
        self.fh = open(path, "rb")
        self.size = os.path.getsize(path)

    def close(self):
        self.fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def read_at(self, offset, length):
        self.fh.seek(offset)
        data = self.fh.read(length)
        if len(data) != length:
            raise ValueError("short read at 0x%x (%d != %d)"
                             % (offset, len(data), length))
        return data

    # -- crypto ---------------------------------------------------------
    def key_at(self, offset):
        key = seed_for_offset(offset)
        key.advance(bytearray(self.password), False)
        return key

    def decrypt_run(self, offset, length, key=None):
        if key is None:
            key = self.key_at(offset)
        data = bytearray(self.read_at(offset, length))
        key.advance(data, True)
        return bytes(data), key

    # -- structure ------------------------------------------------------
    def local_header(self, offset, key=None):
        raw, key = self.decrypt_run(offset, LOCAL_HDR_SIZE, key)
        (magic, ver, flag, method, mtime, mdate, crc, comp, uncomp,
         name_len, extra_len) = struct.unpack("<IHHHHHIIIHH", raw)
        return {
            "offset": offset, "magic": magic, "version": ver, "flag": flag,
            "method": method, "crc": crc, "comp_size": comp,
            "uncomp_size": uncomp, "name_len": name_len, "extra_len": extra_len,
        }, key

    def read_local_entry(self, offset):
        """Header + name decrypted as ONE run seeded at *offset*.

        orkdec.c:495-499 -- the key is seeded from the header offset
        (`orc_read(&orc_key, NULL, 0, ftell(fd), password)`, offset!=-1), then the
        fixed struct and the variable-length name are read with offset=-1, i.e.
        the keystream keeps running.  It is therefore mandatory to decrypt
        both in a single call from a FRESH seed: re-decrypting the 30-byte
        header with an already-advanced key would XOR it with the wrong masks,
        which poisons k1 and corrupts every following name byte.
        """
        hdr, _ = self.local_header(offset)
        if hdr["magic"] != PK_LOCAL:
            return hdr, None, None
        raw, key = self.decrypt_run(offset, LOCAL_HDR_SIZE + hdr["name_len"])
        name = decode_name(raw[LOCAL_HDR_SIZE:])
        hdr["name"] = name
        hdr["data_offset"] = offset + LOCAL_HDR_SIZE + hdr["name_len"] + hdr["extra_len"]
        return hdr, name, key

    def iter_entries(self, limit=None):
        """Sequential walk of local headers (orkdec.c:475-523)."""
        off = 0
        count = 0
        while off + LOCAL_HDR_SIZE <= self.size:
            hdr, name, _ = self.read_local_entry(off)
            if hdr["magic"] != PK_LOCAL:
                self.walk_end = off
                self.trailing_magic = hdr["magic"]
                return
            yield hdr
            count += 1
            if limit and count >= limit:
                self.walk_end = off
                return
            off = hdr["data_offset"] + hdr["comp_size"]
        self.walk_end = off
        self.trailing_magic = None

    def find_eocd(self, window=1 << 16):
        """Locate the end-of-central-directory record (authoritative entry count).

        The EOCD is itself one encrypted run, so plain searching is useless; we
        re-seed at every candidate offset, exactly like orkdec's byte-per-byte
        magic scanner (orkdec.c:477-491).
        """
        lo = max(0, self.size - window - 22)
        for off in range(self.size - 22, lo - 1, -1):
            raw, _ = self.decrypt_run(off, 22)
            if raw[:4] == b"PK\x05\x06":
                (magic, disk, cd_disk, cd_count_disk, cd_count, cd_size,
                 cd_offset, comm_len) = struct.unpack("<IHHHHIIH", raw)
                return {
                    "offset": off, "disk": disk, "cd_count_disk": cd_count_disk,
                    "cd_count": cd_count, "cd_size": cd_size,
                    "cd_offset": cd_offset, "comment_len": comm_len,
                }
        return None

    def payload(self, entry):
        data = self.read_at(entry["data_offset"], entry["comp_size"])
        if entry["method"] == 0:
            out = data
        elif entry["method"] == 8:
            out = zlib.decompressobj(-15).decompress(data)
        else:
            raise ValueError("unsupported ZIP method %d for %s"
                             % (entry["method"], entry["name"]))
        if entry["uncomp_size"] and len(out) != entry["uncomp_size"]:
            raise ValueError("size mismatch for %s: got %d want %d"
                             % (entry["name"], len(out), entry["uncomp_size"]))
        if entry["crc"] and (zlib.crc32(out) & MASK) != entry["crc"]:
            raise ValueError("CRC mismatch for %s" % entry["name"])
        return out


# ---------------------------------------------------------------------------
def cmd_list(argv):
    """list ORC(s) -> JSON manifest (names, sizes, offsets); decodes nothing but headers."""
    out_path = None
    paths = []
    i = 0
    while i < len(argv):
        if argv[i] == "-o":
            out_path = argv[i + 1]
            i += 2
        else:
            paths.append(argv[i])
            i += 1
    manifest = {}
    for p in paths:
        with OrcArchive(p) as arc:
            ents = []
            try:
                for h in arc.iter_entries():
                    ents.append({
                        "name": h["name"], "offset": h["offset"],
                        "comp_size": h["comp_size"], "uncomp_size": h["uncomp_size"],
                        "method": h["method"], "crc": h["crc"],
                        "data_offset": h["data_offset"],
                    })
            except Exception as exc:
                print("  ! %s aborted at entry %d: %s" % (os.path.basename(p), len(ents), exc))
            eocd = arc.find_eocd()
            walk_end = getattr(arc, "walk_end", None)
            verified = bool(eocd and eocd["cd_count"] == len(ents)
                            and eocd["cd_offset"] == walk_end)
            manifest[os.path.basename(p)] = {
                "path": p, "size": arc.size, "entries": ents,
                "walk_end": walk_end,
                "trailing_magic": getattr(arc, "trailing_magic", None),
                "eocd": eocd, "eocd_verified": verified,
            }
            print("%-14s size=%-11d entries=%-6d walked=%-11d eocd_ok=%s"
                  % (os.path.basename(p), arc.size, len(ents), walk_end or 0,
                     verified))
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False)
        print("wrote %s" % out_path)
    return manifest


def cmd_extract(argv):
    src, out_dir = None, None
    names_only = False
    filters = []
    i = 0
    while i < len(argv):
        if argv[i] == "--out":
            out_dir = argv[i + 1]
            i += 2
        elif argv[i] == "--only":
            names_only = True
            i += 1
        elif argv[i] == "--filter":
            filters.append(argv[i + 1].lower())
            i += 2
        else:
            src = argv[i]
            i += 1
    total = 0
    with OrcArchive(src) as arc:
        for h in arc.iter_entries():
            if filters and not any(f in h["name"].lower() for f in filters):
                continue
            if names_only:
                print(h["name"])
                continue
            dest = os.path.join(out_dir, h["name"].replace("\\", "/"))
            data = arc.payload(h)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(data)
            total += 1
            if total % 200 == 0:
                print("  ... %d files" % total)
    if not names_only:
        print("extracted %d entries to %s" % (total, out_dir))


def cmd_info(argv):
    """info ORC(s): EOCD fields + sequential-walk entry count cross-check."""
    for p in argv:
        with OrcArchive(p) as arc:
            n = 0
            last = None
            for h in arc.iter_entries():
                n += 1
                last = h
            eocd = arc.find_eocd()
            name = os.path.basename(p)
            print("%-14s size=%-11d walk_entries=%-6d walk_end=%-11d tail=%-8d"
                  % (name, arc.size, n, getattr(arc, "walk_end", 0),
                     arc.size - getattr(arc, "walk_end", 0)))
            if eocd:
                print("               eocd@0x%-8x cd_entries=%-6d cd_size=%-9d cd_offset=%-10d comment=%d"
                      % (eocd["offset"], eocd["cd_count"], eocd["cd_size"],
                         eocd["cd_offset"], eocd["comment_len"]))
                print("               match=%s (%d vs %d)"
                      % (eocd["cd_count"] == n, n, eocd["cd_count"]))
            else:
                print("               eocd: NOT FOUND in last 64 KiB")
            if last:
                print("               last entry: %s" % last["name"])
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    mode = argv[1]
    if mode == "list":
        cmd_list(argv[2:])
    elif mode == "extract":
        cmd_extract(argv[2:])
    elif mode == "info":
        cmd_info(argv[2:])
    else:
        print("unknown mode %r (use list|extract|info)" % mode)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
