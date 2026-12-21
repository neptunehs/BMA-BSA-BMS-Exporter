"""
把 .ptb 转回 .pt 文本脚本。

用法:
    python ptb_to_pt.py in.ptb [-o out.pt]
    python ptb_to_pt.py in.ptb --compare reference.pt [-v]
"""
import argparse
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptb_io  # noqa: E402











TID2CMD = {
    0x01: "particle_spawn_boxposition", 0x02: "particle_spawn_sphericalposition",
    0x03: "particle_spawn_cylindrycalposition", 0x04: "particle_spawn_randomsize",
    0x05: "particle_spawn_boxvelocity", 0x06: "particle_spawn_starvelocity",
    0x07: "particle_spawn_randomrotation", 0x08: "particle_spawn_boxcolor",
    0x09: "particle_spawn_perlinalpha",
    0x0A: "particle_spawn_randomtime", 0x0B: "particle_spawn_delaytime",
    0x0C: "particle_spawn_resetposition",
    0x0D: "particle_spawn_resetvelocity", 0x0E: "particle_spawn_resetrotation",
    0x0F: "particle_spawn_meshemission", 0x10: "particle_spawn_meshposition",
    0x11: "particle_spawn_randomspin",
    0x13: "particle_exec_chain", 0x14: "particle_exec_sinwave",
    0x15: "particle_exec_speedlimit", 0x16: "particle_exec_corkscrew",
    0x17: "particle_exec_sizespeed", 0x18: "particle_exec_acseleration",
    0x19: "particle_exec_rotationspeed", 0x1A: "particle_exec_colorspeed",
    0x1B: "particle_exec_perlinalphanoise",
    0x1C: "particle_exec_randomspawn", 0x1D: "particle_exec_groundspawn",
    0x1E: "particle_exec_groundkill", 0x1F: "particle_exec_everywhere",
    0x20: "particle_exec_decaling",
    0x21: "particle_exec_slowing",
    0x22: "particle_exec_interpolation", 0x23: "particle_exec_timekill",
    0x24: "particle_exec_jittering",
    0x25: "particle_exec_perlinvelocitynoise",
    0x26: "particle_collision_bounce",
    0x27: "particle_collision_spawnoncollision",
    0x28: "particle_collision_spawncopyoncollision",
    0x29: "particle_collision_spawnbounceoncollision",
    0x2A: "particle_collision_killoncollision",
    0x2B: "particle_spawn_meshattachemission",
    0x2C: "particle_spawn_texturestartframe",
    0x2D: "particle_exec_textureanimation", 0x2E: "particle_exec_texturenextframe",
    0x2F: "particle_exec_attachedspawn", 0x30: "particle_exec_exitnode",
    0x31: "particle_spawn_meshattachdirectionemission",
    0x32: "particle_exec_randomalpha",
    0x33: "particle_spawn_randomsizeaxis",
    0x34: "particle_exec_sizespeedxy",
}





# core attributes, in the order the .pt files use.
# kind: 'i' = int , 'f' = float
# 'b' = bool (int on disk, but the line is omitted when 0)
# 'mf' = 3 floats then 1 int (particle_effect_rotation)
CORE_ORDER = [
    ("particle_type", ("type",), "i"),
    ("particle_effect_rotation", ("effect_rot0", "effect_rot1", "effect_rot2", "effect_rot3"), "mf"),
    ("particle_effect_scaling", ("effect_scaling",), "b"),
    ("particle_layer", ("layer",), "i"),
    ("particle_blend", ("blend0", "blend1", "blend2"), "i"),
    ("particle_emissionrate", ("emissionrate",), "f"),
    ("particle_emissionlimit", ("emissionlimit",), "i"),
    ("particle_lifetime", ("lifetime0", "lifetime1"), "i"),
    ("particle_restartrandtime", ("restarttime", "restartrandtime1"), "i"),
    ("particle_perlin_scale", ("perlin_scale0", "perlin_scale1", "perlin_scale2"), "f"),
    ("particle_perlin_speed", ("perlin_speed0", "perlin_speed1", "perlin_speed2"), "f"),
    ("particle_lightning_segments", ("lightning_segments",), "i"),
    ("particle_lightning_width", ("lightning_width",), "f"),
    ("particle_lightning_scale", ("lightning_scale",), "f"),
    ("particle_lightning_step", ("lightning_step",), "i"),
    ("particle_lightning_min_step", ("lightning_min_step",), "i"),
    ("particle_lightning_max_step", ("lightning_max_step",), "i"),
    ("particle_axis_type", ("axis_type",), "i"),
    ("particle_render_pos_jitter", ("render_pos_jitter",), "f"),
    ("particle_render_boost", ("render_boost",), "i"),
    ("particle_frames_dim", ("frames_dim",), "i"),
    ("particle_spawn_density", ("spawn_density",), "f"),
    ("particle_emission_radius", ("emission_radius",), "f"),
    ("particle_animation_start_frame", ("animation_start_frame",), "i"),
    ("particle_letter_spacing", ("letter_spacing",), "f"),
    ("particle_random_alpha", ("random_alpha0", "random_alpha1"), "f"),
]




# per-argument print kinds for a whole command line
def core_kinds(kind, n):
    """expand a CORE_ORDER kind code into one letter per printed argument"""
    if kind == "mf":
        return ["f"] * (n - 1) + ["i"]
    if kind == "b":
        return ["i"] * n
    return [kind] * n


def upd_kinds(type_id, n):
    """
    per-argument print kinds for an Update_t, from ptb_io.UPD_LAYOUT.

    Capped at the number of arguments the engine's .pt writer prints, which for
    0x22 (exec_interpolation) is one fewer than the binary holds -- see
    ptb_io.PT_ARGS.
    """
    out = ptb_io.upd_arg_kinds(type_id)[:ptb_io.pt_arg_count(type_id)]
    if len(out) < n:
        out += ["f"] * (n - len(out))
    return out[:max(n, len(out))]


# Float rendering. Two modes
# 'g' shortest decimal that round-trips through binary32. Lossless, and the
# shortest form is also the tidiest to read ("0.5", not "0.500000").
# Nine significant digits always suffice for binary32. DEFAULT.
# 'f' "%f" -- six decimals, exactly what the engine's own .pt writer emits
# so the text matches the shipped .pt files. LOSSY: this is why 70 of
# the 2201 payloads do not survive a round-trip in this mode (mostly the
# group bounds). Use it only when byte-identical-to-engine output
# matters more than byte-identical-to-input output.
PRECISION = "g"


def set_precision(mode):
    global PRECISION
    if mode not in ("f", "g"):
        raise ValueError("precision must be 'f' or 'g'")
    PRECISION = mode


def _f32(v):
    try:
        return struct.unpack("<f", struct.pack("<f", v))[0]
    except OverflowError:
        return math.inf if v > 0 else -math.inf


def _f(v):
    """render one float32 for .pt text"""
    x = float(v)
    if x != x:                                   # NaN
        return "-nan" if math.copysign(1.0, x) < 0 else "nan"
    if x == math.inf:
        return "inf"
    if x == -math.inf:
        return "-inf"
    if PRECISION == "g":
        y = _f32(x)
        for p in range(1, 10):                   # 9 sig digits always suffice
            s = "%.*g" % (p, y)
            if _f32(float(s)) == y:
                return s
        return "%.9g" % y
    # keep the sign of -0.0: 51 negative zeros exist in the corpus and
    # normalising them would change the packed bits
    return "%f" % x


def _i(v):
    return "%d" % int(v)


def _fmt(cmd, vals, kinds):
    out = cmd
    for idx, v in enumerate(vals):
        k = kinds[idx] if idx < len(kinds) else "f"
        if k == "s" or isinstance(v, str):
            out += ' "%s"' % v
        elif k == "i":
            out += " " + _i(v)
        else:
            out += " " + _f(v)
    extra = _nan_bits(vals)
    if extra:
        out += "   # nanbits " + extra
    return out


# canonical NaN bit patterns; anything else needs its payload recorded
_NAN_CANON = (0x7FC00000, 0xFFC00000)


def _nan_bits(vals):
    """
    > '0xHEX@idx,...' for NaNs whose f32 payload is not the canonical one.

    'nan' / '-nan' preserve the sign but not the mantissa, and the corpus does
    contain 0xFFFFFFFF ("indefinite" QNaN) -- 16 values in 9 mod files. The
    exact pattern rides along as a trailing comment, which the engine ignores
    but pt_to_ptb reads back.
    """
    parts = []
    for i, v in enumerate(vals):
        if isinstance(v, float) and v != v:
            bits = struct.unpack("<I", struct.pack("<f", v))[0]
            if bits not in _NAN_CANON:
                parts.append("0x%08X@%d" % (bits, i))
    return ",".join(parts)


def effect_to_pt_lines(e, skip_defaults=True, emit_tool=True,
                        omit_zero_rotation=False):
    lines = []
    lines.append("# effect '%s'" % e.name)
    lines.append('particle_effect "%s"' % e.name)
    lines.append('particle_texture "%s"' % e.tex)
    for cmd, names, kind in CORE_ORDER:
        vals = [e.get_field(n) for n in names]
        if skip_defaults:
            # effect_scaling is stored as a bool: 0 means "not present" and the
            # .pt files omit the line entirely.
            if kind == 'b' and not vals[0]:
                continue
        # The binary cannot distinguish "wrote 0 0 0 0" from "wrote nothing", so
        # an all-zero effect_rotation may or may not have had a line in the
        # source. 329/337 shipped .pt files do carry the line, so by default we
        # emit it; omit_zero_rotation trades that for textual similarity.
        if omit_zero_rotation and kind == 'mf' and all(float(v) == 0.0 for v in vals):
            continue
        lines.append(_fmt(cmd, vals, core_kinds(kind, len(vals))))
    for side, arr in (("a", e.upd_a), ("b", e.upd_b)):
        for u in arr:
            name = TID2CMD.get(u.type_id)
            if name is None:
                # No command name for this id. The official corpus has none
                # one mod file uses 0x0B (layout ['f','f'] but no writer, so no
                # name). Emit a machine-readable comment with the payload and
                # the array it came from, so pt_to_ptb rebuilds it in place
                # instead of silently dropping the record.
                kinds = upd_kinds(u.type_id, len(u.data))
                vals = list(u.data)[:len(kinds)]
                # build the value list by hand so a non-canonical NaN's
                # '# nanbits' comment lands at the END of the line, not in the
                # middle of the values (pt_to_ptb tokenises the values, so a
                # comment spliced in breaks parsing -- trellis-check #1)
                parts = []
                for v, k in zip(vals, kinds):
                    if k == "s" or isinstance(v, str):
                        parts.append('"%s"' % v)
                    elif k == "i":
                        parts.append(_i(v))
                    else:
                        parts.append(_f(v))
                line = "# ptb_raw_update %s 0x%02X" % (side, u.type_id)
                if parts:
                    line += " " + " ".join(parts)
                extra = _nan_bits(vals)
                if extra:
                    line += "   # nanbits " + extra
                lines.append(line)
                continue
            kinds = upd_kinds(u.type_id, len(u.data))
            vals = list(u.data)[:len(kinds)]
            if len(vals) < len(u.data):
                # value the .pt syntax cannot express (0x22's skipped slot)
                lines.append("# %s: %d stored value(s), only %d printable in .pt; "
                             "dropped %r" % (name, len(u.data), len(vals),
                                             list(u.data)[len(vals):]))
            lines.append(_fmt(name, vals, kinds))
    if emit_tool and (e.mesh or e.anim):
        lines.append("")
        lines.append("# extra information for particle tool")
        if e.mesh:
            lines.append('particle_tool_mesh "%s"' % e.mesh)
        if e.anim:
            lines.append('particle_tool_animation "%s"' % e.anim)
    return lines


def to_pt(ptb, skip_defaults=True, emit_tool=True, omit_zero_rotation=False):
    out = []
    out.append("# declarations")
    for d in ptb.decls:
        out.append('particle_effect_declare "%s"' % d)
    out.append("")
    out.append("# effects")
    for e in ptb.effects:
        out.append("")
        out.extend(effect_to_pt_lines(e, skip_defaults, emit_tool,
                                      omit_zero_rotation))
    out.append("")
    out.append("# extra information for particle tool")
    out.append("particle_tool_bounds " + " ".join(
        _f(v) for v in list(ptb.bmin) + list(ptb.bmax)))
    # The .ptb has no slot for particle_tool_cmd_0/1, but the main effect name
    # IS stored, and 277/278 real .pt files name it in one of those two slots.
    # Echoing it through cmd_0 is what makes .pt -> .ptb -> .pt lossless for
    # `main`; see pt_to_ptb.choose_main for the read side.
    out.append('particle_tool_cmd_0 "%s"' % ptb.main)
    out.append("")
    return "\n".join(out)


def normalise(text, drop=()):
    """strip comments/blank lines, canonicalise whitespace, drop given commands"""
    import re as _re
    res = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        toks = _re.findall(r'"[^"]*"|\S+', line)
        if not toks:
            continue
        if toks[0] in drop:
            continue
        res.append(" ".join(toks))
    return res


_CMD_RE = re.compile(r'^\s*(particle_[a-z_0-9]+)\s*(.*?)\s*$')
# no capture groups: findall then returns whole matches, so an unmatched
# alternative can never be mistaken for an empty-string argument
_TOK = re.compile(r'"[^"]*"|[^\s"]+')
# editor-only / not-stored lines that cannot survive a roundtrip
_IGNORE = {"particle_effect_declare", "particle_tool_cmd_0", "particle_tool_cmd_1",
           "particle_tool_bounds", "particle_tool_mesh", "particle_tool_animation"}


def parse_pt(text):
    """> {effect_name: [(cmd, [values])]} for semantic comparison"""
    out, cur = {}, None
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        m = _CMD_RE.match(line)
        if not m:
            continue
        cmd = m.group(1).lower()
        if cmd in _IGNORE:
            continue
        args = [(t[1:-1] if t.startswith('"') else float(t))
                for t in _TOK.findall(m.group(2))]
        if cmd == "particle_effect":
            cur = args[0] if args else None
            out.setdefault(cur, [])
            continue
        out.setdefault(cur, []).append((cmd, args))
    return out


def _close(a, b):
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    return abs(float(a) - float(b)) <= 1e-5 * max(1.0, abs(float(a)), abs(float(b)))


def diff_effects(gen, ref):
    """
    > list of (kind, command, detail) semantic differences.

    `detail` always starts with the command name so verbose output is readable.
    """
    problems = []
    gmap, rmap = {}, {}
    for c, v in gen:
        gmap.setdefault(c, []).append(v)
    for c, v in ref:
        rmap.setdefault(c, []).append(v)
    for c in rmap:
        if c not in gmap:
            problems.append(("missing", c, "%s %r" % (c, rmap[c][0])))
    for c in gmap:
        if c not in rmap:
            problems.append(("extra", c, "%s %r" % (c, gmap[c][0])))
            continue
        if len(gmap[c]) != len(rmap[c]):
            problems.append(("count", c, "%s: %d vs %d" % (c, len(gmap[c]), len(rmap[c]))))
            continue
        for gv, rv in zip(gmap[c], rmap[c]):
            if len(gv) != len(rv):
                problems.append(("arity", c, "%s: %r vs %r" % (c, gv, rv)))
            elif not all(_close(x, y) for x, y in zip(gv, rv)):
                problems.append(("value", c, "%s: %r vs %r" % (c, gv, rv)))
    return problems


def compare(ptb_path, ref_path, verbose=False, **kw):
    """Semantic comparison. Returns (identical_text, identical_semantics, problems)."""
    ptb = ptb_io.load(ptb_path)
    gen_text = to_pt(ptb, **kw)
    ref_text = open(ref_path, "r", encoding="utf-8", errors="replace").read()
    same_text = normalise(gen_text, _IGNORE) == normalise(ref_text, _IGNORE)
    gen, ref = parse_pt(gen_text), parse_pt(ref_text)
    problems = []
    for name in sorted(set(gen) | set(ref), key=lambda x: (x is None, x)):
        if name not in gen or name not in ref:
            problems.append(("effect", name, "effect %r only in one side" % name))
            continue
        problems += [("effect %r" % name, k, d) for k, c, d in diff_effects(gen[name], ref[name])]
    return same_text, not problems, problems


def main():
    ap = argparse.ArgumentParser(description="render a .ptb back into .pt text")
    ap.add_argument("input")
    ap.add_argument("-o", "--output")
    ap.add_argument("--compare", metavar="REF_PT",
                    help="semantically diff the generated .pt against REF_PT")
    ap.add_argument("--all-defaults", action="store_true",
                    help="emit particle_effect_scaling even when the bool is 0")
    ap.add_argument("--omit-zero-rotation", action="store_true",
                    help="drop an all-zero particle_effect_rotation line, matching "
                         "the .pt files that leave it out (the binary cannot tell "
                         "'written as 0' from 'not written')")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--precision", choices=("f", "g"), default=None,
                    help="float rendering: 'g' = shortest decimal that "
                         "round-trips through binary32, byte-exact (default); "
                         "'f' = six decimals like the engine's own writer, "
                         "matches shipped .pt files but lossy")
    a = ap.parse_args()

    if a.precision:
        set_precision(a.precision)
    kw = dict(skip_defaults=not a.all_defaults,
              omit_zero_rotation=a.omit_zero_rotation)

    if a.compare:
        same_text, same_sem, problems = compare(a.input, a.compare, a.verbose, **kw)
        tag = "IDENTICAL" if same_sem else ("text-differs" if same_text else "SEMANTIC DIFF")
        print("%-46s %s" % (os.path.basename(a.input), tag))
        if problems and a.verbose:
            for eff, kind, det in problems[:40]:
                print("    [%s] %s %s" % (eff, kind, det))
        return 0 if same_sem else 1

    ptb = ptb_io.load(a.input)
    text = to_pt(ptb, **kw)
    if a.output:
        with open(a.output, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("wrote", a.output)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())