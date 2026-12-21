"""HoMM5 `.xdb` (plain XML) helpers + model descriptor extraction.

An object is described by a chain of XML documents (docs/GEOMETRY_FORMAT.md §1):

    <object>.(AdvMapStaticShared).xdb -> <Model href=".../X.(Model).xdb">
    X.(Model).xdb                     -> <Materials> <Skeleton> <Geometry>
                                         (inline, or an href to X.(Geometry).xdb)
    <uid>...                          -> bin/Geometries/<uid>
                                         bin/Skeletons/<uid>

Extraction root defaults to `homm5/extract/toe` (the pruned Tribes of the East
unpack). Hrefs are of the form `/_(Model)/Foo.(Model).xdb#xpointer(/Model)`.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET

EXTRACT_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'extract', 'toe')


class XdbError(Exception):
    pass


def strip_ns(tag):
    return tag.split('}', 1)[-1]


def localname(elem):
    return strip_ns(elem.tag) if isinstance(elem.tag, str) else None


def load(path):
    with open(path, 'rb') as fh:
        data = fh.read()
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise XdbError('%s: %s' % (path, exc))


def resolve_href(href, root=None, base=None):
    """`/_(Model)/A.(Model).xdb#xpointer(/Model)` -> absolute path in the extract.

    `base` = absolute path of the document that carries this href. HoMM5 mixes
    two href spellings, and the second one is only correct against that folder:

        absolute  `/Characters/Creatures/Dungeon/DangeonDragon-arena-attack00.xdb`
        relative  `BlackDragon-death.xdb`

    Measured on the whole corpus (spec homm5-playback.md §12.2): 441 of 441
    relative hrefs resolve against `dirname(referencing document)`, zero
    exceptions — so this is the rule, not a guess.  Without `base` the behaviour
    is byte-identical to the old absolute-only version (callers that only ever
    see absolute hrefs, e.g. probe_facing.py, need no change).
    """
    root = root or EXTRACT_ROOT
    target = href.split('#', 1)[0].replace('\\', '/')
    if target.startswith('/') or not base:
        target = target.lstrip('/')
        return os.path.join(root, *target.split('/'))
    return os.path.normpath(os.path.join(base, *target.split('/')))


def text(elem, tag, default=None):
    """First descendant named `tag` (namespace-insensitive), as stripped text."""
    if elem is None:
        return default
    for e in elem.iter():
        if localname(e) == tag:
            return (e.text or '').strip() if e.text else default
    return default


def children(elem, tag):
    if elem is None:
        return []
    return [e for e in elem if localname(e) == tag]


def first_child(elem, tag):
    for e in children(elem, tag):
        return e
    return None


class Vec3(tuple):
    def __new__(cls, x=0.0, y=0.0, z=0.0):
        return tuple.__new__(cls, (float(x), float(y), float(z)))


def point(elem):
    if elem is None:
        return Vec3()
    vals = {}
    for e in elem:
        n = localname(e)
        if n in ('x', 'y', 'z'):
            try:
                vals[n] = float((e.text or '0').strip())
            except ValueError:
                vals[n] = 0.0
    return Vec3(vals.get('x', 0.0), vals.get('y', 0.0), vals.get('z', 0.0))


def unwrap(section, kind):
    """Descend to the element that actually carries the resource's fields.

    A model document nests the inline copy one level deep:

        <Geometry href="#n:inline(Geometry)" id="item_...">   <- wrapper
            <Geometry ObjectRecordID="6138">                   <- the real one
                <uid>...</uid> <Size> <Center> ...

    and the same for `<Skeleton>`. The wrapper has no `<uid>`; the real element
    does. Descend until we find a `<uid>` child (bounded, so a malformed
    document cannot loop).
    """
    g = section
    for _ in range(4):
        if g is None:
            return None
        if first_child(g, 'uid') is not None:
            return g
        inner = first_child(g, kind)
        if inner is None:
            return g
        g = inner
    return g


def _uid_of(section):
    """The <uid> of an inline resource element, or of its href target."""
    if section is None:
        return None
    node = first_child(section, 'uid')
    if node is not None and node.text:
        return node.text.strip().upper()
    for kind in ('Geometry', 'Skeleton'):
        sub = unwrap(first_child(section, kind), kind)
        if sub is not None:
            n2 = first_child(sub, 'uid')
            if n2 is not None and n2.text:
                return n2.text.strip().upper()
    return None


def _resolve_section(section, root, kind, base=None):
    """Inline sub-element, or the href target's document root.

    `base` = absolute path of the document carrying this href. HoMM5 mixes
    absolute and relative hrefs, and a relative one is relative to that
    document's own folder (measured on the whole corpus: 441/441, spec
    homm5-playback.md §12.2). Without `base` the behaviour is the old
    absolute-only one.

    This matters for the corpus expansion of §13: the old-style `<Model>`
    documents under `Characters/` point at `X-geom.xdb` / `X-skel.xdb` with a
    bare relative href, so without `base` their geometry looked absent and the
    document was dropped from the inventory (measured: `Dwarves/T1_Dwarf/
    Defender.xdb` and 100+ siblings).
    """
    if section is None:
        return None
    if len(section):
        return section
    href = section.get('href')
    if not href:
        return section
    path = resolve_href(href, root, base=base)
    if not os.path.exists(path):
        return None
    return load(path)


def model_info(path, root=None):
    """Read a `X.(Model).xdb` -> descriptor dict (see module docstring)."""
    root = root or EXTRACT_ROOT
    doc = load(path)
    model = doc if localname(doc) == 'Model' else None
    if model is None:
        for e in doc.iter():
            if localname(e) == 'Model':
                model = e
                break
    if model is None:
        raise XdbError('%s: no <Model> element' % path)

    materials = []
    mats = first_child(model, 'Materials')
    if mats is not None:
        for item in mats:
            materials.append(item.get('href', ''))

    base = os.path.dirname(os.path.abspath(path))

    def _relative_ref(section):
        """True when this section is an href to a RELATIVE document.

        Those are the documents the pre-2026-11-22 resolver could not see (it
        resolved every href against the extract root), so they were absent from
        the old inventory.  `build_stem_map` uses the flag to keep naming
        stable: a newly-visible document may not take a name an already
        delivered one owns (spec homm5-playback.md §13.3).
        """
        href = ((section.get('href') if section is not None else '') or '').strip()
        return bool(href) and not href.startswith('/') and not href.startswith('#')

    relative_refs = (_relative_ref(first_child(model, 'Skeleton'))
                     or _relative_ref(first_child(model, 'Geometry')))

    skel_sec = _resolve_section(first_child(model, 'Skeleton'), root, 'Skeleton',
                                base=base)
    skeleton_uid = _uid_of(skel_sec) if skel_sec is not None else None
    if skel_sec is not None and skeleton_uid is None:
        node = first_child(skel_sec, 'uid')
        if node is not None and node.text:
            skeleton_uid = node.text.strip().upper()

    geo_sec = _resolve_section(first_child(model, 'Geometry'), root, 'Geometry',
                               base=base)
    geometry_uid = None
    size = center = None
    quantities = []
    mesh_names = []
    num_meshes = 0
    mesh_animated = False
    if geo_sec is not None:
        g = unwrap(first_child(geo_sec, 'Geometry'), 'Geometry')
        if g is None:
            g = geo_sec
        geometry_uid = _uid_of(g)
        size = point(first_child(g, 'Size'))
        center = point(first_child(g, 'Center'))
        q = first_child(g, 'MaterialQuantities')
        if q is not None:
            for item in q:
                try:
                    quantities.append(int((item.text or '0').strip()))
                except ValueError:
                    quantities.append(0)
        names = first_child(g, 'MeshNames')
        if names is not None:
            for item in names:
                mesh_names.append((item.text or '').strip())
        n = text(g, 'NumMeshes')
        try:
            num_meshes = int(n) if n is not None else 0
        except ValueError:
            num_meshes = 0
        mesh_animated = first_child(g, 'MeshAnimated') is not None

    name = os.path.basename(path)
    for suffix in ('.(Model).xdb', '.xdb'):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
            break

    return {
        'name': name,
        'path': os.path.relpath(path, root).replace('\\', '/'),
        'model_xdb': os.path.relpath(path, root).replace('\\', '/'),
        'skeleton_uid': skeleton_uid,
        'geometry_uid': geometry_uid,
        'size': tuple(size) if size else None,
        'center': tuple(center) if center else None,
        'num_meshes': num_meshes,
        'material_quantities': quantities,
        'mesh_names': mesh_names,
        'mesh_animated': mesh_animated,
        'materials': materials,
        # True = the geometry/skeleton is an href to a document addressed
        # RELATIVE to this one; such documents were invisible to the old
        # resolver, so their names must not displace delivered ones.
        'relative_refs': relative_refs,
    }


def material_fields(mat):
    """A `<Material>` element -> {'textures': {...}, 'params': {...}}.

    Split out of `material_info` because most creature models inline their
    materials instead of pointing at a separate `X.(Material).xdb`: the wrapper
    is `<Materials><Item href="#n:inline(Material)"><Material>…`. Same fields
    either way, so both paths share this.
    """
    textures = {}
    for tex in mat.iter():
        ln = localname(tex)
        if not ln:
            continue
        if ln.lower().endswith('map') or ln in ('Texture', 'TextureFile',
                                                'DiffuseMap'):
            href2 = tex.get('href') or (tex.text or '').strip()
            if href2:
                textures[ln] = href2
    params = {}
    for e in mat:
        n = localname(e)
        if n and len(e) == 0 and e.text and e.text.strip():
            params[n] = e.text.strip()
    return {'textures': textures, 'params': params, 'element': mat}


def inline_materials(doc):
    """Every inline `<Material>` of a model document, in document order."""
    out = []
    for parent in doc.iter():
        if localname(parent) != 'Materials':
            continue
        for item in parent:
            for child in item.iter():
                if localname(child) == 'Material':
                    out.append(child)
                    break
    return out


def material_info_path(path, root=None):
    """`material_info` for a path that is already resolved on disk."""
    root = root or EXTRACT_ROOT
    if not path or not os.path.isfile(path):
        return None
    doc = load(path)
    mat = None
    for e in doc.iter():
        if localname(e) == 'Material':
            mat = e
            break
    if mat is None:
        return None
    got = material_fields(mat)
    return {'path': os.path.relpath(path, root).replace('\\', '/'),
            'textures': got['textures'], 'params': got['params'],
            'element': mat}


def material_info(href, root=None):
    """Read a `X.(Material).xdb` -> {'textures': [...], 'params': {...}}."""
    root = root or EXTRACT_ROOT
    path = resolve_href(href, root)
    return material_info_path(path, root)


def animset_info(path, root=None):
    """Read `X-arena.(AnimSet).xdb` -> [{'kind': 'idle00', 'href': '...'}]."""
    root = root or EXTRACT_ROOT
    doc = load(path)
    out = []
    for item in doc.iter():
        if localname(item) != 'Item':
            continue
        kind = text(item, 'Kind')
        anim = first_child(item, 'Anim')
        href = anim.get('href') if anim is not None else None
        if kind and href:
            out.append({'kind': kind, 'href': href})
    return out


def basicalskelanim_uid(path, root=None):
    """`X-arena-idle00.xdb` -> the `bin/animations/<uid>` it points at."""
    root = root or EXTRACT_ROOT
    doc = load(path)
    node = None
    for e in doc.iter():
        if localname(e) == 'uid':
            node = e
            break
    return node.text.strip().upper() if node is not None and node.text else None


def character_animsets(model_path, root=None):
    """{'arena', 'adv', 'view'} -> AnimSet path or None, per the ENGINE's wiring.

    Two layouts ship the same wiring (spec homm5-playback.md §13):

    new-style — `_(Model)` mirrors `Characters`, and the character documents name
    the clips:

        Characters/Creatures/Haven/Militiaman.(Character).xdb
          <ArenaAnimSet href="/_(AnimSet)/Creatures/Haven/Peasant-arena.(AnimSet).xdb"/>
        Characters/Creatures/Haven/Paladin.(Character).xdb
          <ArenaAnimSet href="/_(AnimSet)/Creatures/Haven/Cavalier-arena.(AnimSet).xdb"/>
        Characters/Creatures/Dungeon/BlackDragon.(Character).xdb
          <ArenaAnimSet href="/_(AnimSet)/Creatures/Dungeon/BlackDragon.(AnimSet).xdb"/>

    old-style — the `<Model>` document itself lives under `Characters/`, and its
    `X.(Character).xdb` sits in the SAME folder (measured:
    `Characters/Creatures/Dungeon/Hydra.xdb` +
    `Characters/Creatures/Dungeon/Hydra.(Character).xdb`, whose ArenaAnimSet is the
    sibling `Hydra-arena.xdb` — no `_(Model)`/`_(AnimSet)` copy exists at all).

    So an upgrade unit does not necessarily own the clips it plays: the wiring
    says exactly which document the engine feeds the model, which is better
    evidence than "same bone names, so borrow" (spec homm5-playback.md §12.4).

    `arena` is `(Character).ArenaAnimSet` only — that is the combat set. LODs
    carry just `AdvMapAnimSet` (measured: `BlackDragon_LOD`), so for them `arena`
    is None and the caller must fall back to a same-rig donor. `view` is
    `(CharacterView).AnimSet`, which for LODs is often the adv set — it must NOT
    be mistaken for an arena set (that made `Angel_LOD` ship 1 clip).
    """
    root = root or EXTRACT_ROOT
    out = {'arena': None, 'adv': None, 'view': None}
    rel = os.path.abspath(model_path)
    if os.path.commonpath([os.path.abspath(root), rel]) != os.path.abspath(root):
        return out
    rel = os.path.relpath(rel, root).replace('\\', '/')
    name = os.path.basename(rel).split('.')[0]
    if '_(Model)/' in rel:
        sub = rel.split('_(Model)/', 1)[1]
        if '/' not in sub:
            return out
        subdir = sub.rsplit('/', 1)[0]
        d = os.path.join(root, 'Characters', *subdir.split('/'))
    elif rel.startswith('Characters/'):
        d = os.path.dirname(os.path.abspath(model_path))
    else:
        return out
    for doc_name, pairs in (('%s.(Character).xdb' % name,
                             (('arena', 'ArenaAnimSet'), ('adv', 'AdvMapAnimSet'))),
                            ('%s.(CharacterView).xdb' % name,
                             (('view', 'AnimSet'),))):
        p = os.path.join(d, doc_name)
        if not os.path.exists(p):
            continue
        try:
            doc = load(p)
        except XdbError:
            continue
        for key, tag in pairs:
            for e in doc.iter():
                if localname(e) != tag:
                    continue
                href = (e.get('href') or '').strip()
                if not href:
                    break                  # `<ArenaAnimSet/>` = none in arena
                target = resolve_href(href, root, base=os.path.dirname(p))
                if os.path.exists(target):
                    out[key] = target
                break
    if not any(out.values()):
        # Last resort, still engine evidence and not a name guess: the wiring
        # document may be spelled differently from the model.  Measured:
        # `Characters/Creatures/Dwarves/T1_Dwarf/Deffender.(Character).xdb` names
        # `<Model href="Defender.xdb#xpointer(/Model)"/>` and the arena set
        # `Deffender-arena.xdb` — the model file itself is `Defender.xdb`, so a
        # name-based lookup finds nothing and the Dwarf unit shipped unanimated.
        out.update(_animsets_by_model_href(model_path, root, d))
    # Some `<ArenaAnimSet>` fields point at an `-adv` document (measured:
    # `BladeJuggler_.(Character)`, `Nightmare_LOD.(Character)`).  An adv set in the
    # arena slot can only narrow what the batch borrows, and that is the same
    # failure that once cut `Angel_LOD` to one clip — keep it as adv.  A bare
    # `X.(AnimSet).xdb` (measured: `BlackDragon`) is a real arena set and has no
    # `-adv` in its name, so it is unaffected.
    if out['arena'] and '-adv' in os.path.basename(out['arena']).lower():
        out['adv'] = out['adv'] or out['arena']
        out['arena'] = None
    return out


def _animsets_by_model_href(model_path, root, folder):
    """AnimSets of the same-folder character documents that point AT this model.

    Matching is on the resolved `<Model href>` target (same rule as §12.2), never
    on the file name, so a folder with several unrelated models cannot mix them
    up.  `Character` contributes arena/adv, `CharacterView` contributes `view`
    only — promoting a view to arena is what once cut `Angel_LOD` to one clip.
    """
    out = {}
    target = os.path.abspath(model_path)
    if not os.path.isdir(folder):
        return out
    for fname in sorted(os.listdir(folder)):
        if not fname.lower().endswith('.xdb'):
            continue
        p = os.path.join(folder, fname)
        if os.path.abspath(p) == target:
            continue
        try:
            doc = load(p)
        except (XdbError, OSError):
            continue
        kind = localname(doc)
        if kind not in ('Character', 'CharacterView'):
            continue
        href = None
        for e in doc.iter():
            if localname(e) == 'Model':
                href = (e.get('href') or '').strip()
                break
        if not href or os.path.abspath(
                resolve_href(href, root, base=folder)) != target:
            continue
        pairs = ((('arena', 'ArenaAnimSet'), ('adv', 'AdvMapAnimSet'))
                 if kind == 'Character' else (('view', 'AnimSet'),))
        for key, tag in pairs:
            for e in doc.iter():
                if localname(e) != tag:
                    continue
                h = (e.get('href') or '').strip()
                if h:
                    t = resolve_href(h, root, base=folder)
                    if os.path.exists(t) and key not in out:
                        out[key] = t
                break
    return out
