"""Granny GR2 reader -- `bin/Skeletons/<uid>` and `bin/animations/<uid>`.

Port of `vendor/homm5-editor-main/src/format/gr2.ts` + the skeleton/animation
layer of `src/scene/animation.ts` (see homm5/notes/01-formats.md §3/§4 for the
format evidence).

A GR2 describes itself: it carries a type-definition tree naming every field of
every structure it stores, so this reader walks it BY FIELD NAME (`Bones`,
`ParentIndex`, `InverseWorldTransform`, `TransformTracks`, `Knots`, `Controls`)
instead of by offsets. Pointers are not usable as stored -- each section carries
a relocation table, and a pointer field with no entry there is null.

Only the 32-bit little-endian flavour is read; it is the only one HoMM5 ships
(checked across all 5656 Granny files by the upstream project).

Field-name inventory of the structures we touch (measured, typeTag 0x80000010
.. 0x80000015):

  FileInfo      Skeletons(RefArray) Animations(RefArray) Models(RefArray)
  Skeleton      Name(String) Bones(Array) ...
  Bone          Name ParentIndex Transform InverseWorldTransform(Real32[16])
  Animation     Name Duration(Real32) TimeStep(Real32) TrackGroups(RefArray)
  TrackGroup    Name TransformTracks(Array) ...
  TransformTrack Name PositionCurve OrientationCurve ScaleShearCurve
  Curve         Degree(Int32) Knots(RefArray<Real32>) Controls(RefArray<Real32>)
"""

from __future__ import annotations

import struct

import oodle1

MAGIC_LE32 = 0xCAB067B8
TYPE_MEMBER_STRIDE = 32
MAX_MEMBERS = 512

# Granny's member kinds, in the SDK's enum order -- the index IS the stored tag.
MEMBER_KINDS = [
    'End', 'Inline', 'Reference', 'ReferenceToArray', 'ArrayOfReferences',
    'VariantReference', 'RemovedType', 'ReferenceToVariantArray', 'String',
    'Transform', 'Real32', 'Int8', 'UInt8', 'BinormalInt8', 'NormalUInt8',
    'Int16', 'UInt16', 'BinormalInt16', 'NormalUInt16', 'Int32', 'UInt32',
    'Real16', 'EmptyReference',
]

MEMBER_SIZE = {
    'Reference': 4, 'ReferenceToArray': 8, 'ArrayOfReferences': 8,
    'VariantReference': 8, 'ReferenceToVariantArray': 12, 'String': 4,
    'Transform': 68, 'Real32': 4, 'Int8': 1, 'UInt8': 1, 'BinormalInt8': 1,
    'NormalUInt8': 1, 'Int16': 2, 'UInt16': 2, 'BinormalInt16': 2,
    'NormalUInt16': 2, 'Int32': 4, 'UInt32': 4, 'Real16': 2,
    'EmptyReference': 4,
}

IDENTITY_TRANSFORM = {
    'flags': 0,
    'position': (0.0, 0.0, 0.0),
    'orientation': (0.0, 0.0, 0.0, 1.0),
    'scale_shear': (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
}


class GR2Error(Exception):
    pass


class Member:
    __slots__ = ('kind', 'name', 'ref_type', 'array_width', 'offset', 'size')

    def __init__(self, kind, name, ref_type, array_width, offset, size):
        self.kind = kind
        self.name = name
        self.ref_type = ref_type
        self.array_width = array_width
        self.offset = offset
        self.size = size

    def __repr__(self):
        return 'Member(%s %r x%d @%d +%d)' % (
            self.kind, self.name, self.array_width, self.offset, self.size)


class Section:
    __slots__ = ('index', 'compression', 'offset', 'size', 'raw_size', 'data',
                 'reloc', 'error')

    def __init__(self, index):
        self.index = index
        self.compression = 0
        self.offset = 0
        self.size = 0
        self.raw_size = 0
        self.data = None
        self.reloc = {}
        self.error = None


class GrannyFile:
    def __init__(self, buf):
        if len(buf) < 132:
            raise GR2Error('truncated (%d bytes)' % len(buf))
        magic = struct.unpack_from('<I', buf, 0)[0]
        if magic != MAGIC_LE32:
            raise GR2Error('bad magic 0x%08x' % magic)
        self.buf = buf
        self.version = struct.unpack_from('<I', buf, 32)[0]
        self.type_tag = struct.unpack_from('<I', buf, 68)[0]
        self.root_type = (struct.unpack_from('<I', buf, 52)[0],
                          struct.unpack_from('<I', buf, 56)[0])
        self.root_object = (struct.unpack_from('<I', buf, 60)[0],
                            struct.unpack_from('<I', buf, 64)[0])

        # The section array offset is relative to the info header at byte 32 --
        # NOT to the file. Read file-absolute and every section field is shifted
        # by eight bytes, which still parses; the tell is headerSize no longer
        # equalling 88 + 44 * sectionCount.
        section_array = 32 + struct.unpack_from('<I', buf, 44)[0]
        section_count = struct.unpack_from('<I', buf, 48)[0]
        declared_header = struct.unpack_from('<I', buf, 16)[0]
        if declared_header != 88 + section_count * 44:
            raise GR2Error('header arithmetic: %d != 88 + 44*%d'
                           % (declared_header, section_count))

        self.sections = []
        for i in range(section_count):
            s = section_array + i * 44
            sec = Section(i)
            (sec.compression, sec.offset, sec.size, sec.raw_size) = \
                struct.unpack_from('<IIII', buf, s)
            stop0, stop1, reloc_off, reloc_count = struct.unpack_from(
                '<IIII', buf, s + 20)
            if sec.compression == 0 and sec.offset + sec.size <= len(buf):
                sec.data = bytes(buf[sec.offset:sec.offset + sec.size])
            elif sec.raw_size > 0 and sec.offset + sec.size <= len(buf):
                try:
                    sec.data = oodle1.decompress_section(
                        buf, sec.offset, sec.size, sec.raw_size, stop0, stop1)
                except Exception as exc:          # degrade, never crash
                    sec.error = '%s: %s' % (type(exc).__name__, exc)
                    sec.data = None
            if sec.data is not None:
                for r in range(reloc_count):
                    o = reloc_off + r * 12
                    if o + 12 > len(buf):
                        break
                    target = struct.unpack_from('<I', buf, o)[0]
                    sec.reloc[target] = (struct.unpack_from('<I', buf, o + 4)[0],
                                         struct.unpack_from('<I', buf, o + 8)[0])
            self.sections.append(sec)

        self._type_cache = {}

    # -- basics ------------------------------------------------------------
    @property
    def is_unreadable(self):
        return any(s.raw_size > 0 and s.data is None for s in self.sections)

    def data(self, ref):
        if ref is None:
            return None
        sec = self.sections[ref[0]]
        return sec.data

    def pointer(self, ref):
        if ref is None:
            return None
        return self.sections[ref[0]].reloc.get(ref[1])

    def string(self, ref):
        target = self.pointer(ref)
        if target is None:
            return None
        d = self.data(target)
        if d is None:
            return None
        end = target[1]
        while end < len(d) and d[end] != 0:
            end += 1
        return d[target[1]:end].decode('latin-1')

    # -- type tree ---------------------------------------------------------
    def type(self, ref):
        if ref is None:
            return []
        key = ref
        cached = self._type_cache.get(key)
        if cached is not None:
            return cached
        members = []
        # Publish before filling: types reference each other, and a type that
        # reaches itself must find the in-progress list rather than recurse.
        self._type_cache[key] = members
        d = self.data(ref)
        if d is None:
            return members
        at = ref[1]
        offset = 0
        for _ in range(MAX_MEMBERS):
            if at + TYPE_MEMBER_STRIDE > len(d):
                break
            tag = struct.unpack_from('<I', d, at)[0]
            if tag == 0 or tag >= len(MEMBER_KINDS):
                break
            kind = MEMBER_KINDS[tag]
            m = Member(kind, self.string((ref[0], at + 4)),
                       self.pointer((ref[0], at + 8)),
                       struct.unpack_from('<i', d, at + 12)[0] or 1,
                       offset, 0)
            m.size = self._member_size(m)
            offset += m.size
            members.append(m)
            at += TYPE_MEMBER_STRIDE
        return members

    def struct_size(self, ref):
        if ref is None:
            return 0
        return sum(m.size for m in self.type(ref))

    def _member_size(self, m):
        if m.kind == 'Inline':
            return self.struct_size(m.ref_type) * m.array_width
        return MEMBER_SIZE.get(m.kind, 4) * m.array_width

    @staticmethod
    def member(typename, name):
        for m in typename:
            if m.name == name:
                return m
        return None

    @staticmethod
    def field(typename, base, name):
        m = GrannyFile.member(typename, name)
        if m is None:
            return None
        return (base[0], base[1] + m.offset)

    # -- typed reads -------------------------------------------------------
    def int32(self, ref):
        d = self.data(ref)
        if d is None or ref[1] + 4 > len(d):
            return None
        return struct.unpack_from('<i', d, ref[1])[0]

    def real32(self, ref):
        d = self.data(ref)
        if d is None or ref[1] + 4 > len(d):
            return None
        return struct.unpack_from('<f', d, ref[1])[0]

    def reals(self, ref, count):
        d = self.data(ref)
        if d is None:
            return None
        return list(struct.unpack_from('<%df' % count, d, ref[1]))

    def transform(self, ref):
        d = self.data(ref)
        if d is None:
            return dict(IDENTITY_TRANSFORM)
        at = ref[1]
        flags = struct.unpack_from('<I', d, at)[0]
        f = lambda i: struct.unpack_from('<f', d, at + 4 + i * 4)[0]
        # A component whose flag is clear is the identity, whatever bytes sit
        # in its slot.
        pos = (f(0), f(1), f(2)) if flags & 1 else (0.0, 0.0, 0.0)
        ori = (f(3), f(4), f(5), f(6)) if flags & 2 else (0.0, 0.0, 0.0, 1.0)
        ss = tuple(f(7 + i) for i in range(9)) if flags & 4 else \
            (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
        return {'flags': flags, 'position': pos, 'orientation': ori,
                'scale_shear': ss}

    def array(self, ref, element_type):
        """A ReferenceToArray: count + pointer to `count` structs laid out end to end."""
        d = self.data(ref)
        if d is None:
            return []
        count = struct.unpack_from('<i', d, ref[1])[0]
        first = self.pointer((ref[0], ref[1] + 4))
        if first is None or count <= 0:
            return []
        stride = self.struct_size(element_type)
        if stride <= 0:
            return []
        return [(first[0], first[1] + i * stride) for i in range(count)]

    def ref_array(self, ref):
        """An ArrayOfReferences: count + pointer to `count` POINTERS."""
        d = self.data(ref)
        if d is None:
            return []
        count = struct.unpack_from('<i', d, ref[1])[0]
        first = self.pointer((ref[0], ref[1] + 4))
        if first is None or count <= 0:
            return []
        out = []
        for i in range(count):
            e = self.pointer((first[0], first[1] + i * 4))
            if e is not None:
                out.append(e)
        return out

    def real_array(self, ref):
        """A ReferenceToArray of Real32, read as a flat list."""
        d = self.data(ref)
        if d is None:
            return []
        count = struct.unpack_from('<i', d, ref[1])[0]
        first = self.pointer((ref[0], ref[1] + 4))
        if first is None or count <= 0:
            return []
        src = self.data(first)
        if src is None:
            return []
        return list(struct.unpack_from('<%df' % count, src, first[1]))


# ---------------------------------------------------------------------------
# semantic layer (port of src/scene/animation.ts)
# ---------------------------------------------------------------------------

def read_skeletons(f):
    """-> [{'name':str, 'bones':[{'name','parent_index','rest','inverse_world'}]}]"""
    root_type = f.type(f.root_type)
    member = f.member(root_type, 'Skeletons')
    if member is None:
        return []
    out = []
    for skel_ref in f.ref_array(f.field(root_type, f.root_object, 'Skeletons')):
        skel_type = f.type(member.ref_type)
        bones_member = f.member(skel_type, 'Bones')
        if bones_member is None:
            continue
        bone_type = f.type(bones_member.ref_type)
        bones = []
        for bone_ref in f.array(f.field(skel_type, skel_ref, 'Bones'),
                                bones_member.ref_type):
            bones.append({
                'name': f.string(f.field(bone_type, bone_ref, 'Name')) or '',
                'parent_index': f.int32(f.field(bone_type, bone_ref, 'ParentIndex')),
                'rest': f.transform(f.field(bone_type, bone_ref, 'Transform')),
                'inverse_world': f.reals(
                    f.field(bone_type, bone_ref, 'InverseWorldTransform'), 16) or [],
            })
        out.append({
            'name': f.string(f.field(skel_type, skel_ref, 'Name')) or '',
            'bones': bones,
        })
    return out


def root_scale(sk, quiet=True):
    """The rig's root `scale_shear` -- **NOT** a display scale (read-only info).

    Measured on the shipped files (2026-10-26): the root's stored
    `InverseWorldTransform` diagonal is exactly `1/scale` (ArchDevil 0.7 ->
    1.4286, Balor 2.0 -> 0.5, Imp 0.95 -> 1.0526), and every clip's root
    `scale_shear` track is a single-knot constant equal to the rest value.
    Granny skins with `InverseWorldTransform x WorldPose`, so the constant factor
    cancels: **HoMM5 renders the mesh at its authored size**.

    => never feed this into `convert(scale=...)`; the converter must keep
    scale 1.0.  Spec: `.trellis/spec/backend/move-root-continuity.md` 3.2.2.2.

    Non-uniform values are reported but not guessed at.
    """
    bones = sk.get('bones') or []
    if not bones:
        return 1.0
    ss = (bones[0].get('rest') or {}).get('scale_shear')
    if not ss or len(ss) < 9:
        return 1.0
    diag = (ss[0], ss[4], ss[8])
    if max(diag) - min(diag) > 1e-4:
        if not quiet:
            print('[scale] %s: non-uniform root scale_shear %s' % (sk.get('name'), diag))
        return float(diag[0])
    return float(sum(diag) / 3.0)


EMPTY_CURVE = {'degree': 0, 'knots': [], 'controls': [], 'dim': 0}


def _read_curve(f, curve_type, ref):
    degree = f.int32(f.field(curve_type, ref, 'Degree')) or 0
    knots = f.real_array(f.field(curve_type, ref, 'Knots'))
    controls = f.real_array(f.field(curve_type, ref, 'Controls'))
    if not knots or not controls:
        return dict(EMPTY_CURVE)
    return {'degree': degree, 'knots': knots, 'controls': controls,
            'dim': len(controls) // len(knots)}


def read_animations(f):
    """-> [{'name','duration','time_step','groups':[{'name','tracks':[...]}]}]"""
    root_type = f.type(f.root_type)
    anim_member = f.member(root_type, 'Animations')
    if anim_member is None:
        return []
    anim_type = f.type(anim_member.ref_type)
    group_member = f.member(anim_type, 'TrackGroups')
    group_type = f.type(group_member.ref_type) if group_member else []
    track_member = f.member(group_type, 'TransformTracks') if group_member else None
    track_type = f.type(track_member.ref_type) if track_member else []
    curve_member = f.member(track_type, 'PositionCurve') if track_member else None
    curve_type = f.type(curve_member.ref_type) if curve_member else []

    out = []
    for anim_ref in f.ref_array(f.field(root_type, f.root_object, 'Animations')):
        groups = []
        for group_ref in f.ref_array(f.field(anim_type, anim_ref, 'TrackGroups')):
            tracks = []
            for track_ref in f.array(
                    f.field(group_type, group_ref, 'TransformTracks'),
                    track_member.ref_type):
                def curve(name, _tr=track_ref):
                    at = f.field(track_type, _tr, name)
                    return _read_curve(f, curve_type, at) if at else dict(EMPTY_CURVE)
                tracks.append({
                    'name': f.string(f.field(track_type, track_ref, 'Name')) or '',
                    'position': curve('PositionCurve'),
                    'orientation': curve('OrientationCurve'),
                    'scale_shear': curve('ScaleShearCurve'),
                })
            groups.append({
                'name': f.string(f.field(group_type, group_ref, 'Name')) or '',
                'tracks': tracks,
            })
        out.append({
            'name': f.string(f.field(anim_type, anim_ref, 'Name')) or '',
            'duration': f.real32(f.field(anim_type, anim_ref, 'Duration')) or 0.0,
            'time_step': f.real32(f.field(anim_type, anim_ref, 'TimeStep')) or 0.0,
            'groups': groups,
        })
    return out


def read_models(f):
    """-> [{'name':str, 'skeleton_index':int, 'mesh_count':int}] (name binding only)"""
    root_type = f.type(f.root_type)
    member = f.member(root_type, 'Models')
    if member is None:
        return []
    model_type = f.type(member.ref_type)
    out = []
    for ref in f.ref_array(f.field(root_type, f.root_object, 'Models')):
        skel = None
        sm = f.member(model_type, 'Skeleton')
        if sm is not None:
            skel = f.string(f.field(model_type, ref, 'Skeleton'))
        out.append({'name': f.string(f.field(model_type, ref, 'Name')) or '',
                    'skeleton': skel})
    return out


def load(path):
    with open(path, 'rb') as fh:
        buf = fh.read()
    return GrannyFile(buf)
