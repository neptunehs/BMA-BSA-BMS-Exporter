"""Put back the untyped `.xdb` documents that `prune_extract.py` used to drop.

Why (spec homm5-playback.md §12): pre-ToE content names its documents without a
`.(Type)` infix, and those documents are real clip descriptors:

    _(AnimSet)/Creatures/Dungeon/BlackDragon-death.xdb      <BasicSkelAnim>, uid FE1A8F69…
    Characters/Creatures/Dungeon/DangeonDragon-arena-attack00.xdb

The old keep-rule (`*.(Model|…|BasicSkelAnim).xdb`) deleted 316 of them
(230.5 KB) while KEEPING every `bin/animations/<uid>` binary, so 85 models lost
their clips with no error anywhere — BlackDragon shipped with zero animations.

Scope = exactly the keep-rule added to `prune_extract.py`, so a fresh extract and
this repair tool cannot drift apart. Read-only on the paks, idempotent, and it
never overwrites a file of the same size.

Usage:
  python -B tools/restore_pruned_docs.py            # repair the extract
  python -B tools/restore_pruned_docs.py --dry-run
"""
import argparse
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import prune_extract  # keep(): one source of truth for what the extract must hold
import xdb

# ToE only: homm5/extract/toe was built from it (its `_(AnimSet)` documents are
# byte-identical to the copies on disk — CRC check in spec §12.1).  Legacy-only
# assets are NOT re-extracted here: `tools/extract_legacy_only.py` already keeps
# them under `extract/legacy_only/`, and pulling vanilla/HoF `bin/animations`
# would add 902 MB of base-game clips that ToE re-issued under new uids
# (measured: 2026-10-30, a legacy-inclusive run wrote 923.8 MB by mistake).
PAKS = [
    r'D:\Heroes of Might and Magic V - Tribes of the East\data\data.pak',
]


def wanted(name):
    """Anything `prune_extract.keep()` would keep, so the two cannot drift."""
    return prune_extract.keep(name.replace('\\', '/'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=xdb.EXTRACT_ROOT)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    written = skipped = 0
    nbytes = 0
    per_pak = []
    seen = set()
    for pak in PAKS:
        if not os.path.exists(pak):
            print('  (absent) %s' % pak)
            continue
        with zipfile.ZipFile(pak) as z:
            todo = [i for i in z.infolist() if wanted(i.filename)]
            wrote = 0
            for info in todo:
                rel = info.filename
                if rel in seen:
                    continue
                seen.add(rel)
                dst = os.path.join(a.root, *rel.split('/'))
                if os.path.exists(dst) and os.path.getsize(dst) == info.file_size:
                    skipped += 1
                    continue
                if a.dry_run:
                    if wrote < 10:
                        print('  would write %s (%d B)' % (rel, info.file_size))
                    wrote += 1
                    written += 1
                    nbytes += info.file_size
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(rel) as src, open(dst, 'wb') as fh:
                    fh.write(src.read())
                wrote += 1
                written += 1
                nbytes += info.file_size
            per_pak.append((os.path.basename(pak), len(todo), wrote))

    for name, n, wrote in per_pak:
        print('  %-16s %4d candidate(s), %4d %s' % (name, n, wrote,
                                                    'to write' if a.dry_run else 'written'))
    print('%s: %d file(s), %.1f KB | %d already present'
          % ('dry-run' if a.dry_run else 'done', written, nbytes / 1024.0, skipped))


if __name__ == '__main__':
    main()
