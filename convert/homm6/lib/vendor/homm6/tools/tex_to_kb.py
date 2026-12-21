"""tex_to_kb.py -- HoMM6 model textures -> KB-shaped `.dds`.

Read-only with respect to the game and to `scripts/` (the DXT writers are
*imported* for the `.tga` transcode path only; the `.dds` path never
re-encodes, so texture pixels are byte-faithful).

What it does, per material of a `.gobj`:

  1. read the section-3 texture references (`/dynasty/texture/new/Name_diff.tga`)
  2. resolve each against the texture archives **by stem** -- the `.gobj` stores
     the pre-shipment `.tga` name while the shipped asset is the compressed
     `.dds` (notes/06-texture-mapping.md §3.2)
  3. extract it and write `<name>.dds`
  4. for a `.dds` source, copy the payload verbatim and optionally rewrite the
     128-byte header onto a form that exists in the KB corpus (§4.2)
  5. for one of the 4 `.tga` sources that a material actually references,
     decode (raw true-colour, bottom-left origin) -> DXT1/DXT5 + full mip chain
     using the same writers the rest of the project uses

See `notes/06-texture-mapping.md` for the corpus measurements and for what is
still open (`_spec` -> `texSpecular` is a hypothesis; `_norm`/`_emis` have no
KB slot at all).

Usage
-----
  # every texture the model needs, into one directory
  python -B tools/tex_to_kb.py out/orc2/object/high/new/AntonMainMenu.gobj \\
      -o out/textures/AntonMainMenu

  # resolve and report only (no writes)
  python -B tools/tex_to_kb.py <model.gobj> --list

  # one texture by stem (any of the archives)
  python -B tools/tex_to_kb.py --stem Airini_diff -o out/tex
  python -B tools/tex_to_kb.py --stem NecroTree_diff -o out/tex   # .tga -> DXT

Options
-------
  -o, --out DIR      output directory (created if missing)
  --kinds LIST       comma list of slots to extract: diff,spec,emis,norm,mask
                     (default: all)
  --header MODE      kb (default) = move the header onto a form attested in the
                     KB corpus; keep = copy the shipped header bytes
  --list             resolve and print, write nothing
  --manifest FILE    also write a JSON manifest of the resolution
  --game DIR         game install holding Data*.orc
  --quiet            only print problems
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import orc_io                                                # noqa: E402
import gobj_to_bma as C                                      # noqa: E402
import dds_dxt1_compress as DX                               # noqa: E402

DEFAULT_GAME = r"D:\共享文件\Might and Magic Heroes VI"

# the texture-bearing archives, in the order the census indexed them.
# **This list was a census subset, not the whole texture set** -- see
# `_discover_archives()` and material-families.md §13.25.
TEX_ARCHIVES = ["Data4.orc", "Data5.orc", "Data6.orc", "Data12.orc",
                "Data15.orc", "Data19.orc", "Data20.orc"]


def _discover_archives(game_dir):
    """Every ``Data*.orc`` present in the install, in numeric order.

    2026-12-09: the fixed list above only covered the archives the original
    texture census happened to open.  6 of the 32 ``_emis.dds`` that
    ``tex_extra.py`` reported as missing live **outside** it (index 4327 ->
    4519 entries when all 22 archives are opened; material-families.md
    §13.25) -- i.e. "missing texture" was really "archive never opened".
    Falls back to ``TEX_ARCHIVES`` when the glob finds nothing, so a partial
    install behaves exactly as before.
    """
    import glob
    import re
    hits = glob.glob(os.path.join(game_dir, "Data*.orc"))
    if not hits:
        return list(TEX_ARCHIVES)

    def order(path):
        m = re.search(r"(\d+)", os.path.basename(path))
        return (int(m.group(1)) if m else -1, os.path.basename(path).lower())

    return [os.path.basename(p) for p in sorted(hits, key=order)]

# ---------------------------------------------------------------- DDS header
DDSD_CAPS = 0x00000001
DDSD_HEIGHT = 0x00000002
DDSD_WIDTH = 0x00000004
DDSD_PITCH = 0x00000008
DDSD_PIXELFORMAT = 0x00001000
DDSD_MIPMAPCOUNT = 0x00020000
DDSD_LINEARSIZE = 0x00080000

DDSCAPS_COMPLEX = 0x00000008
DDSCAPS_TEXTURE = 0x00001000
DDSCAPS_MIPMAP = 0x00400000

DDPF_ALPHAPIXELS = 0x00000001
DDPF_RGB = 0x00000040
DDPF_FOURCC = 0x00000004

# fourCC -> bytes per 4x4 block (D3D9 DXTn / ATI BCn)
BLOCK_BYTES = {"DXT1": 8, "DXT2": 16, "DXT3": 16, "DXT4": 16, "DXT5": 16,
               "ATI1": 8, "ATI2": 16, "BC4U": 8, "BC5U": 16}

# ---------------------------------------------------------------- slot kinds
# The four slots HoMM6 model materials use, with the filename suffixes it
# actually spells them with (notes/06-texture-mapping.md §3).  Order matters:
# the first suffix that matches wins, so `_diff` is tried before `_dif`.
KIND_SUFFIXES = [
    ("diff", ("_diff", "_dif", "_diftext")),
    ("spec", ("_spec", "_specular")),
    ("emis", ("_emis", "_emiss", "_emm")),
    ("norm", ("_norm", "_normal")),
    ("mask", ("_mask",)),
]
KINDS = [k for k, _ in KIND_SUFFIXES]


def kind_of(basename):
    """slot name for a texture basename, or None if it has no known suffix."""
    stem = os.path.splitext(basename)[0].lower()
    for kind, suffixes in KIND_SUFFIXES:
        if stem.endswith(suffixes):
            return kind
    return None


def dds_info(data):
    """Header fields of a legacy DDS, or None if it is not one."""
    if len(data) < 128 or data[:4] != b"DDS ":
        return None
    size, flags, h, w, pitch, _depth, mips = struct.unpack_from("<7I", data, 4)
    pf_size, pf_flags, raw_cc = struct.unpack_from("<2I4s", data, 76)
    bits = struct.unpack_from("<I", data, 88)[0]
    masks = struct.unpack_from("<4I", data, 92)
    caps, caps2 = struct.unpack_from("<2I", data, 108)
    fourcc = raw_cc.decode("latin-1").rstrip("\x00")
    block = BLOCK_BYTES.get(fourcc)
    if block is not None:
        top = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
    elif not fourcc and (pf_flags & (DDPF_RGB | DDPF_ALPHAPIXELS)) and bits:
        top = w * h * (bits // 8)
    else:
        top = None
    return {"size": size, "flags": flags, "h": h, "w": w, "pitch": pitch,
            "mips": mips, "pf_size": pf_size, "pf_flags": pf_flags,
            "fourcc": fourcc, "bits": bits, "masks": masks, "caps": caps,
            "caps2": caps2, "block": block, "top_bytes": top,
            "levels": mips if mips else 1}


def normalize_dds(data, mode="kb"):
    """Rewrite only the 128-byte header (payload bytes are copied verbatim).

    `mode="kb"` makes the *minimum* change that moves the file onto a header
    form that exists in the KB originals' corpus (notes/06 §4.2):

      * compressed -> set DDSD_LINEARSIZE, field = top-level block bytes
      * uncompressed -> set DDSD_PITCH, field = w * bpp/8
      * always  -> dwCaps2 = 0 (the 2-D convention of both corpora)

    dwCaps, dwMipMapCount, pixel format, masks and the reserved words are left
    as shipped -- they already match the KB corpus (notes/06 §4.1).
    """
    if mode == "keep":
        return data
    info = dds_info(data)
    if info is None:
        return data
    hdr = bytearray(data[:128])
    flags = info["flags"]
    if info["block"] is not None:
        flags = (flags | DDSD_LINEARSIZE) & ~DDSD_PITCH
        value = info["top_bytes"]                 # total top-level block bytes
    else:
        flags = (flags | DDSD_PITCH) & ~DDSD_LINEARSIZE
        value = info["w"] * (info["bits"] // 8)   # BYTES PER SCAN LINE
    struct.pack_into("<I", hdr, 8, flags)
    if value:
        struct.pack_into("<I", hdr, 20, value)
    struct.pack_into("<I", hdr, 112, 0)
    return bytes(hdr) + data[128:]


# ---------------------------------------------------------------- TGA decode
TGA_TYPE = {2: "truecolor", 3: "grayscale", 10: "truecolor-rle",
            11: "grayscale-rle"}


def tga_decode(data):
    """Decode an uncompressed or RLE true-colour/grayscale TGA.

    Returns (w, h, rgba) with `rgba` = R,G,B,A per pixel **top-down**, which is
    the contract of `dds_dxt1_compress.build_mipmaps_rgba_bytes`.  Only the TGA
    shapes HoMM6 ships are supported (notes/06 §2.3): type 2/10 true-colour at
    16/24/32 bpp and type 3/11 grayscale at 8 bpp, no colour map.
    """
    if len(data) < 18:
        raise ValueError("TGA too short")
    (idlen, cmap, itype, _cf, _cl, _ce, _xo, _yo, w, h, depth,
     desc) = struct.unpack_from("<BBBHHBHHHHBB", data, 0)
    if cmap:
        raise ValueError("colour-mapped TGA not supported")
    if itype not in TGA_TYPE:
        raise ValueError("TGA image type %d not supported" % itype)
    if w == 0 or h == 0:
        raise ValueError("TGA has zero size")
    off = 18 + idlen
    npx = w * h
    gray = itype in (3, 11)
    bpp = depth // 8
    if gray:
        if bpp != 1:
            raise ValueError("grayscale TGA depth %d unsupported" % depth)
    elif bpp not in (2, 3, 4):
        raise ValueError("true-colour TGA depth %d unsupported" % depth)

    def decode_px(chunk, i):
        """one pixel at byte offset i of `chunk` -> (r,g,b,a)."""
        if gray:
            v = chunk[i]
            return v, v, v, 255
        if bpp == 2:                                   # BGR555 / BGR565
            v = chunk[i] | (chunk[i + 1] << 8)
            r = ((v >> 10) & 0x1F) << 3
            g = ((v >> 5) & 0x1F) << 3
            b = (v & 0x1F) << 3
            return r | (r >> 5), g | (g >> 5), b | (b >> 5), 255
        b, g, r = chunk[i], chunk[i + 1], chunk[i + 2]
        a = chunk[i + 3] if bpp == 4 else 255
        return r, g, b, a

    rle = itype in (10, 11)
    out = bytearray(npx * 4)
    i = off
    done = 0
    while done < npx:
        if rle:
            if i >= len(data):
                raise ValueError("TGA RLE stream truncated")
            head = data[i]
            i += 1
            run = (head & 0x7F) + 1
            if head & 0x80:
                # run-length packet: one pixel repeated `run` times
                px = bytes(decode_px(data, i))
                i += bpp
                for _ in range(run):
                    if done >= npx:
                        break
                    out[done * 4:done * 4 + 4] = px
                    done += 1
            else:
                # raw packet: `run` literal pixels.
                # (2026-10-17 fix: the first reading consumed one pixel before
                # the loop and never wrote it, so every raw packet lost a pixel
                # and the image shifted.  Only the RLE branch of `_tgaprobe.py`'s
                # `StatueImageTest` exercises this, but the bug was real.)
                for _ in range(run):
                    if done >= npx:
                        break
                    if i + bpp > len(data):
                        raise ValueError("TGA raw packet truncated")
                    out[done * 4:done * 4 + 4] = bytes(decode_px(data, i))
                    i += bpp
                    done += 1
        else:
            if i + bpp > len(data):
                raise ValueError("TGA raw stream truncated")
            out[done * 4:done * 4 + 4] = bytes(decode_px(data, i))
            i += bpp
            done += 1

    # TGA default origin is bottom-left (imageDescriptor bit 5 clears it);
    # DDS/our mip writer are top-down (pipeline.md:1407-1410).
    if not (desc & 0x20):
        rows = [bytes(out[y * w * 4:(y + 1) * w * 4]) for y in range(h)]
        out = bytearray()
        for y in reversed(range(h)):
            out += rows[y]
    return w, h, bytes(out)


def tga_to_dds(data, header_mode="kb"):
    """TGA -> DXT1/DXT5 DDS with a full mip chain (same writers as the repo)."""
    w, h, rgba = tga_decode(data)
    has_alpha = any(rgba[i] != 255 for i in range(3, len(rgba), 4))
    if has_alpha:
        dds = DX.write_dxt5_dds(DX.build_mipmaps_rgba_bytes(w, h, rgba))
    else:
        rgb = [(rgba[i], rgba[i + 1], rgba[i + 2])
               for i in range(0, len(rgba), 4)]
        dds = DX.write_dxt1_dds(DX.build_mipmaps(w, h, rgb), None)
    return normalize_dds(dds, header_mode), ("DXT5" if has_alpha else "DXT1")


# ---------------------------------------------------------------- archives
class ArchiveSet(object):
    """Stem-indexed view of the HoMM6 texture archives.

    Only the seven texture-bearing archives are opened; the index maps a
    lowercase basename-without-extension to the entry, which is exactly the
    resolution rule the corpus requires (§3.2: the references are stale `.tga`
    names, the shipped files are `.dds`).

    Three stems exist as **both** `.tga` and `.dds` (`NecroTree_diff`,
    `NecroTree_spec`, `clouds_diff`) and exactly one is `.tga`-only; the index
    therefore orders each stem's hits `.dds` > `.tga` > `.bmp` so the choice is
    deterministic and does not depend on archive walk order (§2.3).
    """

    EXT_PREF = {".dds": 0, ".tga": 1, ".bmp": 2}

    def __init__(self, game_dir, names=None):
        self.game = game_dir
        self._arcs = {}
        self.index = {}
        self.count = 0
        for n in (names or _discover_archives(game_dir)):
            p = os.path.join(game_dir, n)
            if not os.path.exists(p):
                continue
            arc = orc_io.OrcArchive(p)
            self._arcs[n] = arc
            for hdr in arc.iter_entries():
                nm = hdr["name"].replace("\\", "/")
                if os.path.splitext(nm)[1].lower() not in (".dds", ".tga",
                                                           ".bmp"):
                    continue
                stem = os.path.splitext(os.path.basename(nm))[0].lower()
                self.index.setdefault(stem, []).append((n, hdr))
                self.count += 1
        for stem, hits in self.index.items():
            hits.sort(key=lambda h: (self.EXT_PREF.get(
                os.path.splitext(h[1]["name"])[1].lower(), 9),
                h[1]["name"].lower()))

    def close(self):
        for a in self._arcs.values():
            try:
                a.close()
            except Exception:                                # noqa: BLE001
                pass

    def hits(self, stem):
        return self.index.get(stem.lower(), [])

    def payload(self, hit):
        arc_name, hdr = hit
        return self._arcs[arc_name].payload(hdr)


# ---------------------------------------------------------------- model mode
def model_requests(gobj, arcset, kinds):
    """One record per (material, slot) with the resolution outcome.

    `slot` is the section-3 material index in FILE order, which is what a
    submesh's `slot` indexes (notes/04-gobj-to-bma-mapping.md §6).
    """
    d, _st, secs = C.load(gobj)
    mats = C.parse_materials(d, secs[48]) if secs.get(48) else []
    out = []
    for idx, mat in enumerate(mats):
        for ref in mat.get("textures") or []:
            base = os.path.basename(str(ref).replace("\\", "/"))
            if not base:
                continue
            kind = kind_of(base)
            if kind is None or kind not in kinds:
                continue
            stem = os.path.splitext(base)[0]
            rec = {"material": idx, "material_name": mat.get("name"),
                   "slot": kind, "ref": base, "stem": stem,
                   "resolved": None, "kb_name": None, "note": None,
                   "hit": None}
            hits = arcset.hits(stem)
            if hits:
                arc_name, hdr = hits[0]
                shipped = os.path.basename(hdr["name"].replace("\\", "/"))
                rec["resolved"] = (arc_name, hdr["name"])
                rec["hit"] = hits[0]
                rec["kb_name"] = os.path.splitext(shipped)[0] + ".dds"
                if len(hits) > 1:
                    rec["note"] = "%d archive hits, first used" % len(hits)
            else:
                rec["note"] = "no archive entry for stem %r" % stem
            out.append(rec)
    return out


def convert_model(gobj, outdir, arcset, kinds, header_mode, quiet=False):
    recs = model_requests(gobj, arcset, kinds)
    os.makedirs(outdir, exist_ok=True)
    written = {}
    stats = {"resolved": 0, "missing": 0, "files": 0, "reused": 0}
    for rec in recs:
        if rec["hit"] is None:
            stats["missing"] += 1
            print("[miss] %-9s material %d (%s): %s"
                  % (rec["slot"], rec["material"], rec["material_name"],
                     rec["ref"]))
            continue
        stats["resolved"] += 1
        name = rec["kb_name"]
        if name in written:
            stats["reused"] += 1
            continue
        raw = arcset.payload(rec["hit"])
        ext = os.path.splitext(rec["hit"][1]["name"])[1].lower()
        try:
            if ext == ".dds":
                data = normalize_dds(raw, header_mode)
                fmt = (dds_info(data) or {}).get("fourcc") or "RAW"
            else:
                data, fmt = tga_to_dds(raw, header_mode)
        except Exception as e:                               # noqa: BLE001
            stats["missing"] += 1
            print("[fail] %-9s %s: %s" % (rec["slot"], rec["ref"], e))
            continue
        dst = os.path.join(outdir, name)
        with open(dst, "wb") as f:
            f.write(data)
        written[name] = dst
        stats["files"] += 1
        if not quiet:
            print("[ok]   %-9s %-34s -> %-34s %-5s %d B"
                  % (rec["slot"], rec["ref"], name, fmt, len(data)))
    return recs, stats


def single_stem(stem, outdir, arcset, header_mode, name=None, quiet=False):
    hits = arcset.hits(stem)
    if not hits:
        print("[miss] no archive entry with stem %r" % stem)
        return 1
    arc_name, hdr = hits[0]
    shipped = os.path.basename(hdr["name"].replace("\\", "/"))
    outname = name or (os.path.splitext(shipped)[0] + ".dds")
    raw = arcset.payload(hits[0])
    ext = os.path.splitext(shipped)[1].lower()
    if ext == ".dds":
        data = normalize_dds(raw, header_mode)
        fmt = (dds_info(data) or {}).get("fourcc") or "RAW"
    else:
        data, fmt = tga_to_dds(raw, header_mode)
    os.makedirs(outdir, exist_ok=True)
    dst = os.path.join(outdir, outname)
    with open(dst, "wb") as f:
        f.write(data)
    print("[ok]   %-34s (%s) -> %-34s %-5s %d B"
          % (hdr["name"], arc_name, outname, fmt, len(data)))
    return 0


# ---------------------------------------------------------------- main
def build_parser():
    ap = argparse.ArgumentParser(
        description="HoMM6 model textures -> KB-shaped .dds")
    ap.add_argument("gobj", nargs="?", help="a .gobj to take texture refs from")
    ap.add_argument("--stem", help="extract one texture by stem instead")
    ap.add_argument("--name", help="output filename for --stem")
    ap.add_argument("-o", "--out", help="output directory")
    ap.add_argument("--kinds", default=",".join(KINDS),
                    help="comma list of %s" % ",".join(KINDS))
    ap.add_argument("--header", choices=("kb", "keep"), default="kb")
    ap.add_argument("--list", action="store_true",
                    help="resolve and report only, write nothing")
    ap.add_argument("--manifest", help="write the resolution as JSON here")
    ap.add_argument("--game", default=DEFAULT_GAME)
    ap.add_argument("--quiet", action="store_true")
    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()

    if not args.gobj and not args.stem:
        ap.error("give a .gobj or --stem")
    if not args.list and not args.out:
        ap.error("-o/--out is required unless --list")

    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        ap.error("unknown kind(s) %s (have %s)" % (bad, KINDS))

    arcset = ArchiveSet(args.game)
    if not args.quiet:
        print("[info] indexed %d texture entries in %d archive(s)"
              % (arcset.count, len(arcset._arcs)))
    try:
        if args.stem:
            return single_stem(args.stem, args.out or ".", arcset,
                               args.header, args.name, args.quiet)
        if args.list:
            recs = model_requests(args.gobj, arcset, kinds)
            for rec in recs:
                print("%-9s material %d (%s)  %-34s -> %s%s"
                      % (rec["slot"], rec["material"], rec["material_name"],
                         rec["ref"],
                         rec["kb_name"] or "UNRESOLVED",
                         ("  [%s]" % rec["note"]) if rec["note"] else ""))
            ok = sum(1 for r in recs if r["hit"])
            print("[info] %d request(s), %d resolvable, %d unresolved"
                  % (len(recs), ok, len(recs) - ok))
            if args.manifest:
                with open(args.manifest, "w", encoding="utf-8") as f:
                    json.dump([{k: v for k, v in r.items() if k != "hit"}
                               for r in recs], f, indent=1,
                              ensure_ascii=False)
            return 0
        recs, stats = convert_model(args.gobj, args.out, arcset, kinds,
                                    args.header, args.quiet)
        print("[info] %d request(s): %d resolved (%d distinct file(s), %d "
              "reused), %d unresolved/failed"
              % (len(recs), stats["resolved"], stats["files"],
                 stats["reused"], stats["missing"]))
        if args.manifest:
            with open(args.manifest, "w", encoding="utf-8") as f:
                json.dump([{k: v for k, v in r.items() if k != "hit"}
                           for r in recs], f, indent=1, ensure_ascii=False)
        return 0
    finally:
        arcset.close()


if __name__ == "__main__":
    sys.exit(main())
