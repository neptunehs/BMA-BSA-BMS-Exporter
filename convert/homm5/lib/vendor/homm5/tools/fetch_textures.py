"""Pull the .dds files a converted model needs, straight out of the game paks.

The converters record, per material, the *texture document* the material points
at (`<Texture href=".../Angel_Main.tga.xdb#xpointer(/Texture)"/>`). That document
names the real bitmap in `<DestName>` (`Angel_Main.tga.dds`) and sits next to it
in the pak, so the pak entry is `dirname(href) + '/' + DestName`.

Nothing is unpacked wholesale: only the textures that our own `.kbmap.json`
manifests name, and they are renamed to the name the material block already
carries (`Angel_Main.dds`) so the file and the BMA/BMS agree by construction.

Usage:
  python -B tools/fetch_textures.py -o delivery/haven/texture out/bma/*.kbmap.json
  python -B tools/fetch_textures.py --dry-run ...
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, HERE)

import xdb                      # noqa: E402

TOE_PAK = os.path.join('D:\\', 'Heroes of Might and Magic V - Tribes of the East',
                       'data', 'data.pak')
VANILLA_PAK = os.path.join('D:\\', 'Heroes of Might and Magic V', 'data', 'data.pak')


def texture_entries(href):
    """Material texture href -> (pak entry of the bitmap, the name we write)."""
    target = href.split('#', 1)[0].lstrip('/')
    doc_entry = target
    dest = None
    for pak in (TOE_PAK, VANILLA_PAK):
        if not os.path.exists(pak):
            continue
        with zipfile.ZipFile(pak) as z:
            names = set(z.namelist())
            if doc_entry in names:
                xml = z.read(doc_entry).decode('utf-8', 'replace')
                for line in xml.splitlines():
                    if '<DestName' in line:
                        dest = line.split('href="', 1)[-1].split('"', 1)[0]
                        break
                break
    if not dest:
        return None, None
    folder = os.path.dirname(doc_entry)
    entry = (folder + '/' + dest) if folder else dest
    base = os.path.basename(dest)
    if base.lower().endswith('.tga.dds'):
        name = base[:-8] + '.dds'
    elif base.lower().endswith('.dds'):
        name = base
    else:
        name = base + '.dds'
    return entry, name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('manifests', nargs='+')
    ap.add_argument('-o', '--out', default=os.path.join(ROOT, 'delivery', 'all', 'texture'))
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    files = []
    for pattern in a.manifests:
        files.extend(sorted(glob.glob(pattern)))
    if not files:
        raise SystemExit('no manifest matched')

    wanted = {}
    for path in files:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        for mat in data.get('materials', []):
            entry = mat.get('texture_entry') or ''
            name = mat.get('diffuse') or ''
            if not entry or not name:
                continue
            prev = wanted.get(name)
            if prev and prev != entry:
                print('[collision] %s from %s and %s' % (name, prev, entry))
                continue
            wanted[name] = entry

    print('%d manifest(s), %d distinct texture(s)' % (len(files), len(wanted)))
    os.makedirs(a.out, exist_ok=True)
    missing = []
    written = 0
    for pak in (TOE_PAK, VANILLA_PAK):
        if not os.path.exists(pak):
            continue
        with zipfile.ZipFile(pak) as z:
            names = set(z.namelist())
            for name, entry in sorted(wanted.items()):
                dst = os.path.join(a.out, name)
                if os.path.exists(dst) or entry not in names:
                    if entry not in names:
                        missing.append((name, entry))
                    continue
                if not a.dry_run:
                    with open(dst, 'wb') as fh:
                        fh.write(z.read(entry))
                written += 1
    print('%s %d texture(s) -> %s' % ('would write' if a.dry_run else 'wrote',
                                     written, a.out))
    for name, entry in missing:
        print('[missing] %s  (%s)' % (name, entry))
    print('%d missing' % len(missing))
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main())
