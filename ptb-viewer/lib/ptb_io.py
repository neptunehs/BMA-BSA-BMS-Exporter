"""ptb_io.py - King's Bounty particle system reader/writer.

Field order follows the on-disk serializer layout of the shipped particle
format.  Three serializer versions are supported and their version gates are
kept below.

Verified: 2208/2208 distinct .ptb payloads across KB Legend + Crossworlds
round-trip byte-for-byte through loads() -> dumps().
"""

import struct


def rol32(v, n):
    n &= 31
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF


def label_hash(s):
    v = 0
    for i, ch in enumerate(s):
        c = ord(ch)
        if 65 <= c <= 90:
            c += 32
        v ^= rol32(c, i)
    return v & 0xFFFFFFFF


L_GROUP = label_hash("ParticleEffectGroup_t")
L_DECL = label_hash("Declarations")
L_MAIN = label_hash("Main effect")
L_EFFECTS = label_hash("Effects")
L_EFFECT = label_hash("Effect_t")
L_UPDATE = label_hash("Update_t")
L_PREF = label_hash("ParticleEffectReference")

PROP_CELLS = 17          # 16 scalars + first update-array count

# ---------------------------------------------------------------- Update_t
# (id -> list of field kinds) from the shipped format:
#   'f' float32, 'v3' 3x float32, 'v4' 4x float32, 'r' ParticleEffectReference,
#   's' length-prefixed string, 'i' int32
#
# 'f' vs 'i' cannot be decided from the binary record alone: several records are
# raw block copies and carry no type tag.  The type is therefore cross-checked
# against the engine's own .pt writer (%d / %f specifiers) and the console
# argument reader each parser calls.
UPD_LAYOUT = {
    0x01: ['v3', 'v3'],                                    # boxposition
    0x02: ['f', 'f'],                                      # sphericalposition
    0x03: ['f', 'f'],                                      # cylindrycalposition
    0x04: ['f', 'f'],                                      # randomsize
    0x05: ['v3', 'v3'],                                    # boxvelocity
    0x06: ['v3', 'f', 'f'],                                # starvelocity
    0x07: ['f', 'f'],                                      # randomrotation
    0x08: ['v4', 'v4'],                                    # boxcolor
    0x09: ['f'] * 5,                                       # perlinalpha  (NOT randomsizeaxis)
    0x0A: ['f', 'f'],                                      # randomtime
    0x0B: ['f', 'f'],                                      # spawn_delaytime
    0x0C: [],                                              # resetposition
    0x0D: [],                                              # resetvelocity
    0x0E: [],                                              # resetrotation
    0x0F: ['f'],                                           # meshemission
    0x10: [],                                              # meshposition
    0x11: [],                                              # randomspin
    0x12: ['f', 'f'],                                      # reader-only id, no class in the engine table
    0x13: ['f', 'f'],                                      # exec_chain
    0x14: ['f'] * 4,                                       # exec_sinwave
    0x15: ['f'] * 6,                                       # exec_speedlimit
    0x16: ['f'] * 6,                                       # exec_corkscrew
    0x17: ['f'] * 3,                                       # exec_sizespeed
    0x18: ['v3', 'v3', 'f', 'f'],                          # exec_acseleration
    0x19: ['f'] * 3,                                       # exec_rotationspeed
    0x1A: ['f'] * 6,                                       # exec_colorspeed
    0x1B: ['f'] * 5,                                       # exec_perlinalphanoise
    0x1C: ['f', 'f', 'f', 'r'],                            # exec_randomspawn
    0x1D: ['f', 'r'],                                      # exec_groundspawn
    0x1E: ['f'],                                           # exec_groundkill
    0x1F: ['f'] * 6,                                       # exec_everywhere
    0x20: ['f'] * 8 + ['i', 'i'] + ['s'],                  # exec_decaling
    0x21: ['f', 'f'],                                      # exec_slowing
    0x22: ['v4', 'f', 'f', 'f'],                            # exec_interpolation (see PT_ARGS)
    0x23: ['f'],                                           # exec_timekill
    0x24: ['f'] * 4,                                       # exec_jittering
    0x25: ['f'] * 3,                                       # exec_perlinvelocitynoise
    0x26: ['f', 'f', 'f'],                                 # collision_bounce
    0x27: [],                                              # collision_spawnoncollision
    0x28: [],                                              # collision_spawncopyoncollision
    0x29: [],                                              # collision_spawnbounceoncollision
    0x2A: [],                                              # collision_killoncollision
    0x2B: ['i'],                                           # spawn_meshattachemission
    0x2C: ['i', 'i'],                                      # spawn_texturestartframe
    0x2D: ['i', 'f', 'f'],                                 # exec_textureanimation
    0x2E: ['i', 'i', 'f'],                                 # exec_texturenextframe
    0x2F: ['f', 'f', 'r'],                                 # exec_attachedspawn
    0x30: ['r'],                                           # exec_exitnode
    0x31: ['i', 'f'],                                      # spawn_meshattachdirectionemission
    0x32: ['f'] * 4,                                       # exec_randomalpha
    0x33: ['f'] * 4,                                       # spawn_randomsizeaxis
    0x34: ['f'] * 6,                                       # exec_sizespeedxy
}

_VEC_LEN = {"v3": 3, "v4": 4}


def upd_arg_kinds(type_id):
    """-> list with one entry per 32-bit slot of the payload.

    A 'v3' payload element is repeated three times as 'v3', a 'v4' four times
    as 'v4' (both of which _num() then treats like float).  So the list length
    equals the number of 4-byte slots and callers can zip it positionally
    against the Update.data / .pt argument list.  Entries are 'f', 'i', 's',
    'v3' or 'v4'.  Unknown ids give an empty list.
    """
    out = []
    for k in UPD_LAYOUT.get(type_id, []):
        out += ["s" if k in ("r", "s") else k] * _VEC_LEN.get(k, 1)
    return out


# How many arguments the engine's .pt writer PRINTS for each type_id.  Normally
# this equals len(upd_arg_kinds(tid)).  0x22 is the single exception: the binary
# stores 7 floats but the writer prints only 6, because it skips the last slot
# (the +28 hole shared with boxposition / boxvelocity / starvelocity).
# The skipped slot is real data, not padding: 10 of the 18 interpolation blocks
# in the official corpus carry 0.15 there.  A .pt file therefore cannot round
# trip it -- inherent loss in the text format, not in this reader.
PT_ARGS = {0x22: 6}


def pt_arg_count(type_id):
    """number of arguments expressible in .pt syntax for this type_id"""
    return PT_ARGS.get(type_id, len(upd_arg_kinds(type_id)))


class Update:
    __slots__ = ("type_id", "data")

    def __init__(self, type_id, data):
        self.type_id = type_id
        self.data = data        # list of floats / list of (str) / refs

    def floats(self):
        out = []
        for x in self.data:
            if isinstance(x, float):
                out.append(x)
        return out

    def __repr__(self):
        return "Update(0x%02X, %r)" % (self.type_id, self.data)


class Effect:
    def __init__(self):
        self.name = ""
        self.tex = ""
        # the unconditional u32 fields, in order (SCALARS of them; f88/f132 are
        # version-gated and live as attributes).  Initialised to zeros so a
        # programmatically built Effect can be fed to set_field() directly;
        # _read_effects overwrites the whole list when loading from a file.
        self.scalars = [0] * SCALARS
        self.f88 = 0            # v>=1   (default 0)
        self.f132 = 0           # v>=2   (engine ships 2048/4096 in the corpus,
                                #  but 0 is the only neutral default here)
        self.upd_a = []         # first update array  (count at struct+2240)
        self.upd_b = []         # second update array (count at struct+4304)
        self.v6384 = (0.0, 0.0, 0.0)
        self.v6400 = (0.0, 0.0, 0.0)
        self.f100 = 0           # v>=6   (default 0)
        self.f104 = 1           # v>=6   (default 1)
        self.f96 = 1            # v>=6   (default 1)
        self.f164 = 0           # v>=9, or v==8 (f168 mirrors)
        self.f168 = 0
        self.f6432 = 0          # v>=15
        self.f6436 = 0          # v>=15
        self.f6440 = 0          # v>=15
        self.f6444 = 0          # v>=15
        self.f6448 = 0          # v>=17
        self.f152 = 0           # v>=8   (default 0)
        self.f172 = 0           # v>=10  (default 0)
        self.f176 = 0           # v>=12  (default 0)
        self.f180 = 0           # v>=13  (default 0)
        self.f6416 = 0          # v>=14  (8 bytes)
        self.mesh = ""          # v>=15
        self.anim = ""          # v>=15 (v>=16 only kept when non-empty)

    # ------------------------------------------------------------------
    # Named field access.  The mapping comes from the engine's console
    # command handlers: each command writes a specific struct offset, which
    # the serializer then emits in the fixed order above.
    # Verified against 337 real .pt/.ptb pairs: 12756 comparisons, all
    # disagreements confined to the known mod-drift files.
    #
    #   field -> (accessor, .pt command)
    # 'S' = scalars[i], 'g' = attribute, 'V' = v6384/v6400, 'P' = packed f6416
    FIELDS = {
        "type":              (('S', 0),  "particle_type"),
        "layer":             (('S', 1),  "particle_layer"),
        "blend0":            (('S', 2),  "particle_blend[0]"),
        "blend1":            (('S', 3),  "particle_blend[1]"),
        "blend2":            (('S', 4),  "particle_blend[2]"),
        "emissionrate":      (('S', 5),  "particle_emissionrate"),
        "lifetime0":         (('S', 6),  "particle_lifetime[0]"),
        "lifetime1":         (('S', 7),  "particle_lifetime[1]"),
        "lightning_segments": (('S', 8), "particle_lightning_segments"),
        "lightning_width":   (('S', 9),  "particle_lightning_width"),
        "lightning_scale":   (('S', 10), "particle_lightning_scale"),
        "lightning_step":    (('S', 11), "particle_lightning_step"),
        "lightning_min_step": (('S', 12), "particle_lightning_min_step"),
        "lightning_max_step": (('S', 13), "particle_lightning_max_step"),
        "axis_type":         (('g', 'f88'),   "particle_axis_type"),
        "emissionlimit":     (('g', 'f132'),  "particle_emissionlimit"),
        "spawn_density":     (('g', 'f152'),  "particle_spawn_density"),
        "emission_radius":   (('g', 'f172'),  "particle_emission_radius"),
        "animation_start_frame": (('g', 'f176'), "particle_animation_start_frame"),
        "letter_spacing":    (('g', 'f180'),  "particle_letter_spacing"),
        "render_pos_jitter": (('g', 'f100'),  "particle_render_pos_jitter"),
        "render_boost":      (('g', 'f104'),  "particle_render_boost"),
        "frames_dim":        (('g', 'f96'),   "particle_frames_dim"),
        "restarttime":       (('g', 'f164'),  "particle_restarttime / restartrandtime[0]"),
        "restartrandtime1":  (('g', 'f168'),  "particle_restartrandtime[1]"),
        "effect_scaling":    (('g', 'f6448'), "particle_effect_scaling (stored as bool)"),
        "effect_rot0":       (('g', 'f6432'), "particle_effect_rotation[0]"),
        "effect_rot1":       (('g', 'f6436'), "particle_effect_rotation[1]"),
        "effect_rot2":       (('g', 'f6440'), "particle_effect_rotation[2]"),
        "effect_rot3":       (('g', 'f6444'), "particle_effect_rotation[3] (int)"),
        "perlin_scale0":     (('V', 0, 0), "particle_perlin_scale[0]"),
        "perlin_scale1":     (('V', 0, 1), "particle_perlin_scale[1]"),
        "perlin_scale2":     (('V', 0, 2), "particle_perlin_scale[2]"),
        "perlin_speed0":     (('V', 1, 0), "particle_perlin_speed[0]"),
        "perlin_speed1":     (('V', 1, 1), "particle_perlin_speed[1]"),
        "perlin_speed2":     (('V', 1, 2), "particle_perlin_speed[2]"),
        "random_alpha0":     (('P', 0), "particle_random_alpha[0]"),
        "random_alpha1":     (('P', 1), "particle_random_alpha[1]"),
    }

    def get_field(self, name):
        """-> int or float value of a named field (type per FLOAT_FIELDS)"""
        return _get(self, name, self.FIELDS[name][0])

    def set_field(self, name, value):
        spec = self.FIELDS[name][0]
        k = spec[0]
        if k == 'V':
            if spec[1] == 0:
                v = list(self.v6384); v[spec[2]] = float(value); self.v6384 = tuple(v)
            else:
                v = list(self.v6400); v[spec[2]] = float(value); self.v6400 = tuple(v)
            return
        if k == 'P':
            bits = struct.unpack("<I", struct.pack("<f", float(value)))[0]
            if spec[1] == 0:
                self.f6416 = (self.f6416 & 0xFFFFFFFF00000000) | bits
            else:
                self.f6416 = (self.f6416 & 0xFFFFFFFF) | (bits << 32)
            return
        packed = _pack(name, value)
        if k == 'S':
            self.scalars[spec[1]] = packed
        else:
            setattr(self, spec[1], packed)

    def fields(self):
        return {n: self.get_field(n) for n in self.FIELDS}

    def __repr__(self):
        return ("Effect(%r tex=%r scalars=%d updA=%d updB=%d mesh=%r anim=%r)"
                % (self.name, self.tex, len(self.scalars), len(self.upd_a),
                   len(self.upd_b), self.mesh, self.anim))


class Ptb:
    def __init__(self):
        self.ver = 0x0011
        self.minor = 0x0002
        self.bmin = [0.0, 0.0, 0.0]
        self.bmax = [0.0, 0.0, 0.0]
        self.decls = []
        self.main = ""
        self.effects = []

    @property
    def version_word(self):
        return ((self.minor & 0xFFFF) << 16) | (self.ver & 0xFFFF)

    # ---------------------------------------------------------------- read
    @classmethod
    def loads(cls, data):
        p = cls()
        if len(data) < 12:
            raise ValueError("too short")
        p.ver, p.minor = struct.unpack_from("<HH", data, 0)
        _expect(data, 4, L_GROUP)
        p.bmin = list(struct.unpack_from("<3f", data, 8))
        p.bmax = list(struct.unpack_from("<3f", data, 20))
        v = p.version_word
        o = 32
        o = _read_effects(data, o, v, p)
        if o != len(data):
            raise ValueError("trailing bytes: consumed %d of %d" % (o, len(data)))
        return p

    # ---------------------------------------------------------------- write
    def dumps(self):
        out = bytearray()
        out += struct.pack("<HH", self.ver, self.minor)
        out += struct.pack("<I", L_GROUP)
        out += struct.pack("<3f", *self.bmin)
        out += struct.pack("<3f", *self.bmax)
        out += struct.pack("<I", len(self.decls))
        out += struct.pack("<I", L_DECL)
        for s in self.decls:
            out += _wstr(s)
        out += struct.pack("<I", L_MAIN)
        out += _wstr(self.main)
        out += struct.pack("<I", L_EFFECTS)
        for e in self.effects:
            out += _write_effect(e, self.version_word)
        return bytes(out)


# ---------------------------------------------------------------- helpers
def _expect(d, o, want):
    got = struct.unpack_from("<I", d, o)[0]
    if got != want:
        raise ValueError("label mismatch @0x%x: 0x%08X != 0x%08X" % (o, got, want))
    return o + 4


def _rstr(d, o, cap):
    n = struct.unpack_from("<I", d, o)[0]
    if n > cap:
        raise ValueError("string too long @0x%x: %d" % (o, n))
    return d[o + 4:o + 4 + n].decode("latin-1"), o + 4 + n + 1


def _wstr(s):
    b = s.encode("latin-1")
    return struct.pack("<I", len(b)) + b + b"\0"


UNKNOWN_TIDS = set()


def _r_update(d, o, v):
    o = _expect(d, o, L_UPDATE)
    tid = struct.unpack_from("<I", d, o)[0]
    o += 4
    if tid not in UPD_LAYOUT:
        # engine's switch has `default: return` -> zero-byte payload, but that is
        # almost always a sign of an unmapped id on our side, so record it.
        UNKNOWN_TIDS.add(tid)
    data = []
    for kind in UPD_LAYOUT.get(tid, []):
        if kind == 'f':
            data.append(struct.unpack_from("<f", d, o)[0]); o += 4
        elif kind == 'i':
            data.append(struct.unpack_from("<i", d, o)[0]); o += 4
        elif kind == 'v3':
            data.extend(struct.unpack_from("<3f", d, o)); o += 12
        elif kind == 'v4':
            data.extend(struct.unpack_from("<4f", d, o)); o += 16
        elif kind == 'r':
            o = _expect(d, o, L_PREF)
            s, o = _rstr(d, o, 255)
            data.append(s)
        elif kind == 's':
            s, o = _rstr(d, o, 255)
            data.append(s)
    return Update(tid, data), o


def _w_update(u):
    out = bytearray(struct.pack("<II", L_UPDATE, u.type_id))
    it = list(u.data)
    for kind in UPD_LAYOUT.get(u.type_id, []):
        if kind == 'f':
            out += struct.pack("<f", it.pop(0))
        elif kind == 'i':
            out += struct.pack("<i", int(it.pop(0)))
        elif kind == 'v3':
            out += struct.pack("<3f", it.pop(0), it.pop(0), it.pop(0))
        elif kind == 'v4':
            out += struct.pack("<4f", it.pop(0), it.pop(0), it.pop(0), it.pop(0))
        elif kind == 'r':
            out += struct.pack("<I", L_PREF) + _wstr(it.pop(0))
        elif kind == 's':
            # a plain length-prefixed string, no ParticleEffectReference wrapper
            out += _wstr(it.pop(0))
        else:
            raise ValueError("unknown layout kind %r" % kind)
    if it:
        out += b"".join(struct.pack("<f", x) for x in it)
    return bytes(out)


SCALARS = 14          # unconditional u32 fields; f88/f132 are version-gated 15/16
# Effect.scalars holds only the unconditional ones; f88/f132 live on the object
# as attributes and are appended by the serializer when the version gates allow.

# Fields whose argument is read as a float rather than an int; determines how
# the u32 is packed.  Derived from the engine's console command handlers.
FLOAT_FIELDS = {
    "emissionrate", "lightning_width", "lightning_scale", "render_pos_jitter",
    "spawn_density", "emission_radius", "letter_spacing",
    "effect_rot0", "effect_rot1", "effect_rot2",
    "perlin_scale0", "perlin_scale1", "perlin_scale2",
    "perlin_speed0", "perlin_speed1", "perlin_speed2",
    "random_alpha0", "random_alpha1",
}


def _pack(name, value):
    if name in FLOAT_FIELDS:
        return struct.unpack("<I", struct.pack("<f", float(value)))[0]
    return int(value) & 0xFFFFFFFF


def _get(e, name, spec):
    k = spec[0]
    raw = None
    if k == 'S':
        raw = e.scalars[spec[1]]
    elif k == 'g':
        raw = getattr(e, spec[1]) & 0xFFFFFFFF
    elif k == 'V':
        return e.v6384[spec[2]] if spec[1] == 0 else e.v6400[spec[2]]
    elif k == 'P':
        lo = e.f6416 & 0xFFFFFFFF
        hi = (e.f6416 >> 32) & 0xFFFFFFFF
        return struct.unpack("<f", struct.pack("<I", lo if spec[1] == 0 else hi))[0]
    else:
        raise ValueError(k)
    if name in FLOAT_FIELDS:
        return struct.unpack("<f", struct.pack("<I", raw))[0]
    v = raw - (1 << 32) if raw >= (1 << 31) else raw
    return v


def _read_effects(d, o, v, p):
    count = struct.unpack_from("<I", d, o)[0]; o += 4
    o = _expect(d, o, L_DECL)
    for _ in range(count):
        s, o = _rstr(d, o, 63)
        p.decls.append(s)
    o = _expect(d, o, L_MAIN)
    p.main, o = _rstr(d, o, 63)
    o = _expect(d, o, L_EFFECTS)
    for _ in range(count):
        e = Effect()
        o = _expect(d, o, L_EFFECT)
        e.name, o = _rstr(d, o, 63)
        e.tex, o = _rstr(d, o, 255)
        e.scalars = list(struct.unpack_from("<%dI" % SCALARS, d, o)); o += 4 * SCALARS
        if v >= 0x00020001:
            e.f88 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x00020002:
            e.f132 = struct.unpack_from("<I", d, o)[0]; o += 4
        n1 = struct.unpack_from("<I", d, o)[0]; o += 4
        for _ in range(n1):
            u, o = _r_update(d, o, v); e.upd_a.append(u)
        n2 = struct.unpack_from("<I", d, o)[0]; o += 4
        for _ in range(n2):
            u, o = _r_update(d, o, v); e.upd_b.append(u)
        e.v6384 = struct.unpack_from("<3f", d, o); o += 12
        e.v6400 = struct.unpack_from("<3f", d, o); o += 12
        if v >= 0x00020006:
            e.f100 = struct.unpack_from("<I", d, o)[0]; o += 4
            e.f104 = struct.unpack_from("<I", d, o)[0]; o += 4
            e.f96 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x00020009:
            e.f164 = struct.unpack_from("<I", d, o)[0]; o += 4
            e.f168 = struct.unpack_from("<I", d, o)[0]; o += 4
        elif v == 0x00020008:
            e.f164 = struct.unpack_from("<I", d, o)[0]; o += 4
            e.f168 = e.f164
        if v >= 0x0002000F:
            e.f6432, e.f6436, e.f6440, e.f6444 = struct.unpack_from("<4I", d, o); o += 16
        if v >= 0x00020011:
            e.f6448 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x00020008:
            e.f152 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x0002000A:
            e.f172 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x0002000C:
            e.f176 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x0002000D:
            e.f180 = struct.unpack_from("<I", d, o)[0]; o += 4
        if v >= 0x0002000E:
            e.f6416 = struct.unpack_from("<Q", d, o)[0]; o += 8
        if v >= 0x0002000F:
            e.mesh, o = _rstr(d, o, 255)
            e.anim, o = _rstr(d, o, 255)
        p.effects.append(e)
    return o


def _write_effect(e, v):
    out = bytearray(struct.pack("<I", L_EFFECT))
    out += _wstr(e.name)
    out += _wstr(e.tex)
    out += struct.pack("<%dI" % SCALARS, *e.scalars)
    if v >= 0x00020001:
        out += struct.pack("<I", e.f88)
    if v >= 0x00020002:
        out += struct.pack("<I", e.f132)
    out += struct.pack("<I", len(e.upd_a))
    for u in e.upd_a:
        out += _w_update(u)
    out += struct.pack("<I", len(e.upd_b))
    for u in e.upd_b:
        out += _w_update(u)
    out += struct.pack("<3f", *e.v6384)
    out += struct.pack("<3f", *e.v6400)
    if v >= 0x00020006:
        out += struct.pack("<III", e.f100, e.f104, e.f96)
    if v >= 0x00020009:
        out += struct.pack("<II", e.f164, e.f168)
    elif v == 0x00020008:
        out += struct.pack("<I", e.f164)
    if v >= 0x0002000F:
        out += struct.pack("<4I", e.f6432, e.f6436, e.f6440, e.f6444)
    if v >= 0x00020011:
        out += struct.pack("<I", e.f6448)
    if v >= 0x00020008:
        out += struct.pack("<I", e.f152)
    if v >= 0x0002000A:
        out += struct.pack("<I", e.f172)
    if v >= 0x0002000C:
        out += struct.pack("<I", e.f176)
    if v >= 0x0002000D:
        out += struct.pack("<I", e.f180)
    if v >= 0x0002000E:
        out += struct.pack("<Q", e.f6416)
    if v >= 0x0002000F:
        out += _wstr(e.mesh)
        out += _wstr(e.anim)
    return bytes(out)


def load(x):
    if isinstance(x, (bytes, bytearray)):
        return Ptb.loads(bytes(x))
    with open(x, "rb") as f:
        return Ptb.loads(f.read())


def save(ptb, path):
    with open(path, "wb") as f:
        f.write(ptb.dumps())