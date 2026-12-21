"""HoMM5 .pak reader (they are ordinary ZIPs, no obfuscation).

Verified: every `data.pak` / `*texts.pak` / `p*c-data.pak` in both installs opens
with Python's zipfile and its entries match the on-disk `index.bin` names.
Evidence: homm5/notes/01-formats.md §1.

CLI
---
  python -B tools/pak_io.py list   <pak> [--filter PAT] [--limit N]
  python -B tools/pak_io.py info   <pak>
  python -B tools/pak_io.py extract <pak> --out DIR [--filter PAT] [--flat]
"""
import sys, os, re, zipfile, argparse, collections


def open_pak(path):
    return zipfile.ZipFile(path)


def list_entries(path, pattern=None):
    z = open_pak(path)
    names = z.namelist()
    if pattern:
        rx = re.compile(pattern, re.I)
        names = [n for n in names if rx.search(n)]
    return z, names


def cmd_info(args):
    z = open_pak(args.pak)
    infos = z.infolist()
    print('%s: %d entries, %d bytes uncompressed'
          % (args.pak, len(infos), sum(i.file_size for i in infos)))
    ext = collections.Counter()
    size = collections.Counter()
    for i in infos:
        e = i.filename.rsplit('.', 1)[-1].lower() if '.' in os.path.basename(i.filename) else '<none>'
        ext[e] += 1
        size[e] += i.file_size
    for e, c in ext.most_common(20):
        print('  %-12s %7d  %10d B' % (e, c, size[e]))


def cmd_list(args):
    z, names = list_entries(args.pak, args.filter)
    print('%d entries' % len(names))
    for n in names[:args.limit]:
        print('  %10d  %s' % (z.getinfo(n).file_size, n))


def cmd_extract(args):
    z, names = list_entries(args.pak, args.filter)
    print('extracting %d entries -> %s' % (len(names), args.out))
    done = 0
    for n in names:
        rel = n if not args.flat else os.path.basename(n)
        dst = os.path.join(args.out, *rel.split('/'))
        if os.path.exists(dst) and os.path.getsize(dst) == z.getinfo(n).file_size:
            done += 1
            continue
        os.makedirs(os.path.dirname(dst) or args.out, exist_ok=True)
        with z.open(n) as src, open(dst, 'wb') as f:
            f.write(src.read())
        done += 1
        if done % 5000 == 0:
            print('  %d/%d' % (done, len(names)), flush=True)
    print('done: %d entries' % done)


def main(argv):
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)

    q = sub.add_parser('info'); q.add_argument('pak'); q.set_defaults(fn=cmd_info)

    q = sub.add_parser('list'); q.add_argument('pak')
    q.add_argument('--filter'); q.add_argument('--limit', type=int, default=40)
    q.set_defaults(fn=cmd_list)

    q = sub.add_parser('extract'); q.add_argument('pak')
    q.add_argument('--out', required=True)
    q.add_argument('--filter'); q.add_argument('--flat', action='store_true')
    q.set_defaults(fn=cmd_extract)

    args = p.parse_args(argv)
    args.fn(args)


if __name__ == '__main__':
    main(sys.argv[1:])
