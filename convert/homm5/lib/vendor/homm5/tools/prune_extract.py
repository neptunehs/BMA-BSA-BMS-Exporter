"""Prune homm5/extract/toe down to what the model pipeline needs.

Keeps (user decision 2026-10-24: "只留模型相关"):
  bin/Geometries/**        mesh binaries            (3567 files, 371 MB)
  bin/Skeletons/**         Granny skeleton binaries (2242 files,  15 MB)
  bin/animations/**        Granny animation binaries(3393 files, 553 MB)
  **/*.(Model|Geometry|Skeleton|AnimSet|Material|Texture|BasicSkelAnim).xdb
  _(AnimSet|_(BasicSkelAnim)|Characters)/**.xdb   untyped pre-ToE documents
  _(Model)/Creatures/**.xdb                       untyped projectile/effect <Model> docs
  index.bin                archive name index (cross-check only)
Everything else (UI, DialogScenes, Dialogs, Maps, Sounds, texts, lua, effects,
lightmaps, AIGeometries) is dropped; the archive is the source of truth and any
of it can be re-extracted on demand with tools/pak_io.py.

`.dds` is dropped on purpose (1477 MB, the single biggest block): the converters
read textures straight out of `data.pak` with tools/pak_io.py, so nothing needs
a second copy on disk. Same for the 60 817 unrelated `.xdb`.

Usage: python -B tools/prune_extract.py [--root extract/toe] [--dry-run]
"""
import argparse, os, sys, shutil

KEEP_DIRS = ('bin/Geometries', 'bin/Skeletons', 'bin/animations')
KEEP_SUFFIX = (
    '.(Model).xdb', '.(Geometry).xdb', '.(Skeleton).xdb', '.(AnimSet).xdb',
    '.(Material).xdb', '.(Texture).xdb', '.(BasicSkelAnim).xdb',
    # The engine's own wiring: `<Character>.ArenaAnimSet` / `<CharacterView>.AnimSet`
    # name the AnimSet actually played for a model (measured: Militiaman ->
    # Peasant-arena, Paladin -> Cavalier-arena). 1080 files, 328 KB.
    '.(Character).xdb', '.(CharacterView).xdb',
    # href-form resources carry no `.(Type)` infix: `X.(Model).xdb` may point at
    # `X-geom.xdb` / `X-skel.xdb` instead of inlining them.  Dropping those left
    # the model with `geometry_exists=false` and silently out of the build
    # (measured: `_(Model)/Creatures/Haven/Marksman_LOD.(Model).xdb`,
    # `_(Model)/Creatures/Selection/Fortress/Selection.(Model).xdb`;
    # spec homm5-playback.md §13.2 #3).  A few hundred KB in total.
    '-geom.xdb', '-skel.xdb', '-geom-AI.xdb',
)
KEEP_FILES = ('index.bin',)

# Pre-ToE content names its documents WITHOUT a `.(Type)` infix, and they are
# real clip descriptors: `_(AnimSet)/Creatures/Dungeon/BlackDragon-death.xdb` is a
# `<BasicSkelAnim>`, `Characters/.../DangeonDragon-arena-attack00.xdb` likewise.
# The typed-suffix rule above dropped 316 of them (230.5 KB), which silently
# removed the clips of 85 models (spec homm5-playback.md §12).  Scoped to the
# directories that can carry clips: 520 + 92 + 3339 files, ~3 MB — nothing next
# to the 133 MB of `Maps/` or the 1477 MB of `.dds` this tool exists to drop.
KEEP_UNTYPED_DIRS = ('_(AnimSet)/', '_(BasicSkelAnim)/', 'Characters/',
                     # Projectile/effect `<Model>` docs are named without a
                     # `.(Type)` infix (`WarProdgy/Spearthrower_pike.xdb`,
                     # `Gremlin_CannonBall.xdb`, `RangerArrow.xdb`, ...).  The
                     # Shot docs under `GameMechanics/Shot/**` point straight at
                     # them; dropping them made ranged creatures fire nothing
                     # (spec homm5-playback.md §21).  17 files / 15.8 KB total.
                     '_(Model)/Creatures/')


def keep(rel):
    p = rel.replace('\\', '/')
    if p in KEEP_FILES:
        return True
    for d in KEEP_DIRS:
        if p.startswith(d + '/'):
            return True
    low = p.lower()
    if low.endswith('.dds'):
        return False
    if any(p.endswith(s) for s in KEEP_SUFFIX):
        return True
    return low.endswith('.xdb') and p.startswith(KEEP_UNTYPED_DIRS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=r'extract\toe')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    drop_files, drop_bytes, kept, kept_bytes = [], 0, 0, 0
    for dirpath, _, files in os.walk(a.root):
        for f in files:
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, a.root)
            n = os.path.getsize(full)
            if keep(rel):
                kept += 1
                kept_bytes += n
            else:
                drop_files.append(full)
                drop_bytes += n
    print('keep %d files %.2f MB | drop %d files %.2f MB'
          % (kept, kept_bytes / 1e6, len(drop_files), drop_bytes / 1e6))
    if a.dry_run:
        for f in drop_files[:10]:
            print('  drop', os.path.relpath(f, a.root))
        return
    for f in drop_files:
        os.remove(f)
    # remove now-empty directories
    for dirpath, dirnames, files in os.walk(a.root, topdown=False):
        if not os.listdir(dirpath):
            os.rmdir(dirpath)
    print('pruned.')


if __name__ == '__main__':
    main()
