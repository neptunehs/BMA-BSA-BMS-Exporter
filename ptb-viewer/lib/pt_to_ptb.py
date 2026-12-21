"""
把 .pt 文本脚本编译为 .ptb 二进制。

用法:
    python pt_to_ptb.py in.pt [-o out.ptb]
    python pt_to_ptb.py in.pt --version 0x11 -o out.ptb
"""
import argparse
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptb_io          # noqa: E402
import ptb_to_pt       # noqa: E402


class PtError(Exception):
    pass















SPAWN_SIDE_EXTRA = None

CMD_RE = re.compile(r'^\s*(particle_[a-z_0-9]+|ptb_raw_update)\s*(.*?)\s*$')
RAW_RE = re.compile(r'^\s*#\s*ptb_raw_update\s+([ab])\s+(0[xX][0-9a-fA-F]+)(.*)$')
TOK = re.compile(r'"[^"]*"|[^\s"]+')


def _tok(argstr):
    return [(t[1:-1] if t.startswith('"') else t) for t in TOK.findall(argstr)]


NANBITS_RE = re.compile(r"#\s*nanbits\s+([0-9a-fA-Fx@,\s]+?)(?:\s*#|\s*$)")


def _apply_nanbits(raw, values, lineno):
    """restore exact NaN payloads recorded by ptb_to_pt._nan_bits"""
    m = NANBITS_RE.search(raw)
    if not m:
        return values
    for item in m.group(1).split(","):
        item = item.strip()
        if not item:
            continue
        try:
            bits_s, idx_s = item.split("@")
            bits = int(bits_s, 16)
            idx = int(idx_s)
        except ValueError:
            raise PtError("line %d: malformed nanbits %r" % (lineno, item))
        if not 0 <= idx < len(values):
            raise PtError("line %d: nanbits index %d out of range" % (lineno, idx))
        values[idx] = struct.unpack("<f", struct.pack("<I", bits))[0]
    return values


def _num(tok, lineno, cmd, kind="f"):
    """
    Parse one .pt argument. `kind` must be 'f' or 'i'.

    The kind matters: the renderer can emit '-0' (exact-float mode) or 'inf'
    and float('-0') is -0.0 while int('-0') is 0 -- different packed bits.
    """
    if kind == "i":
        try:
            return int(tok, 0) if re.fullmatch(r'[-+]?0[xX][0-9a-fA-F]+', tok) else int(tok)
        except ValueError:
            raise PtError("line %d: %s: cannot read %r as an integer"
                          % (lineno, cmd, tok))
    # the renderer can emit nan / -nan / inf / -inf for non-finite float32s
    return float(tok)


# --------------------------------------------------------------- parse
class _Eff:
    def __init__(self, name):
        self.name = name
        self.tex = ""
        self.core = {}          # field name -> value
        self.updates = []       # list of (command name, arg tokens, lineno, raw line)
        self.raw = []           # list of (side, type_id, tokens, lineno, comment)
        self.mesh = ""
        self.anim = ""


def parse(text):
    """> (decls, effects, bounds, tool_cmds)"""
    decls = []
    effects = []
    bounds = None
    tool_cmds = {}
    cur = None
    cmd2core = {}
    kindof = {}
    for cmd, names, kind in ptb_to_pt.CORE_ORDER:
        kindof[cmd] = kind
        for i, n in enumerate(names):
            cmd2core.setdefault(cmd, []).append((n, i))

    def _corekind(cmd):
        return kindof[cmd]

    for lineno, raw in enumerate(text.splitlines(), 1):
        # a record whose type_id has no command name; must be seen before the
        # comment strip. Emitted by ptb_to_pt.to_pt.
        mr = RAW_RE.match(raw)
        if mr:
            if cur is None:
                raise PtError("line %d: ptb_raw_update outside an effect" % lineno)
            # group(3) holds "<values> [# nanbits ...]"; split the comment off
            # BEFORE tokenising, otherwise the nanbits tokens get parsed as args
            rest = mr.group(3)
            values_part, _, comment_part = rest.partition("#")
            cur.raw.append((mr.group(1), int(mr.group(2), 16),
                            _tok(values_part), lineno, comment_part))
            continue
        line = raw.split("#")[0].strip()
        if not line:
            continue
        m = CMD_RE.match(line)
        if not m:
            raise PtError("line %d: not a particle_* command: %r" % (lineno, line))
        cmd, argstr = m.group(1), m.group(2)
        toks = _tok(argstr)

        if cmd == "particle_effect_declare":
            if not toks:
                raise PtError("line %d: declare needs a name" % lineno)
            decls.append(toks[0])
            continue

        if cmd == "particle_effect":
            if not toks:
                raise PtError("line %d: particle_effect needs a name" % lineno)
            cur = _Eff(toks[0])
            effects.append(cur)
            continue

        if cmd == "particle_tool_bounds":
            if len(toks) != 6:
                raise PtError("line %d: tool_bounds needs 6 numbers" % lineno)
            bounds = [_num(t, lineno, cmd, "f") for t in toks]
            continue

        if cmd in ("particle_tool_cmd_0", "particle_tool_cmd_1"):
            tool_cmds[cmd] = toks[0] if toks else ""
            continue

        if cmd == "particle_tool_mesh":
            if cur is None:
                raise PtError("line %d: tool_mesh outside an effect" % lineno)
            cur.mesh = toks[0] if toks else ""
            continue

        if cmd == "particle_tool_animation":
            if cur is None:
                raise PtError("line %d: tool_animation outside an effect" % lineno)
            cur.anim = toks[0] if toks else ""
            continue

        if cur is None:
            raise PtError("line %d: %s appears before any particle_effect" % (lineno, cmd))

        if cmd == "particle_texture":
            cur.tex = toks[0] if toks else ""
            continue

        if cmd in cmd2core:
            names = cmd2core[cmd]
            # arity check FIRST: the comprehension below indexes kinds[idx]
            if len(toks) != len(names):
                raise PtError("line %d: %s takes %d args, got %d"
                              % (lineno, cmd, len(names), len(toks)))
            kinds = ptb_to_pt.core_kinds(_corekind(cmd), len(names))
            vals = [_num(tok, lineno, cmd, kinds[idx])
                    for idx, tok in enumerate(toks)]
            _apply_nanbits(raw, vals, lineno)
            for fname, value in zip((n for n, _ in names), vals):
                cur.core[fname] = value
            continue

        if cmd in ptb_to_pt.TID2CMD.values():
            cur.updates.append((cmd, toks, lineno, raw))
            continue

        raise PtError("line %d: unknown command %r" % (lineno, cmd))

    return decls, effects, bounds, tool_cmds


# --------------------------------------------------------------- build
def choose_main(tool_cmds, decls, explicit=None, warn=None):
    """
    Pick the 'Main effect' name.

    The .ptb stores `main` but no field of any Effect_t determines it: over the
    1866 official .ptb, every field-derived rule tried scores 90-95%, which is
    just the single-effect baseline (ptb-format.md 8 #8). What does correlate
    is particle_tool_cmd_0/1, which name it in 277/278 real .pt files.

    cmd_0 wins when both are present and differ (206 vs 16 cases), so
    explicit --main > cmd_0 > cmd_1 > first declared effect
    """
    if explicit:
        if explicit not in decls and warn is not None:
            warn.append("--main %r is not a declared effect name (decls=%r)"
                        % (explicit, decls))
        return explicit
    names = set(decls)
    for slot in ("particle_tool_cmd_0", "particle_tool_cmd_1"):
        v = tool_cmds.get(slot)
        if v and v in names:
            return v
        if v and warn is not None:
            warn.append("%s name %r is not a declared effect (decls=%r); "
                        "it cannot be the Main effect, falling through"
                        % (slot, v, decls))
    return decls[0] if decls else ""


def _split_updates(ups, warn=None):
    
    cmd2tid = {}
    for tid, name in ptb_to_pt.TID2CMD.items():
        cmd2tid[name] = tid
    a, b = [], []
    for cmd, toks, lineno, raw in ups:
        tid = cmd2tid[cmd]
        kinds = ptb_io.upd_arg_kinds(tid)
        want = len(kinds)
        if not kinds:
            data = []
        elif len(toks) > want:
            raise PtError("line %d: %s takes %d args, got %d"
                          % (lineno, cmd, want, len(toks)))
        else:
            if len(toks) < want and warn is not None:
                # 0x22 stores 7 floats but .pt can only express 6; the missing
                # slot is real data in the binary (ptb_io.PT_ARGS)
                warn.append("line %d: %s: binary holds %d values, .pt gives %d; "
                            "padding %d with 0"
                            % (lineno, cmd, want, len(toks), want - len(toks)))
            data = [t if k == 's' else _num(t, lineno, cmd, k)
                    for t, k in zip(toks, kinds)]
            data = _apply_nanbits(raw, data, lineno)
            data += [0] * (want - len(data))
        u = ptb_io.Update(tid, data)
        on_spawn_side = cmd.startswith("particle_spawn_") or tid == SPAWN_SIDE_EXTRA
        (a if on_spawn_side else b).append(u)
    return a, b


def build(decls, effects, bounds, tool_cmds, version=0x11, minor=0x0002,
          main=None, warn=None, seed=None):
    # seed: a Ptb loaded from an existing .ptb, or None
    seed_effects = {e.name: e for e in seed.effects} if seed is not None else {}
    p = ptb_io.Ptb()
    p.ver = version
    p.minor = minor
    if bounds is not None:
        p.bmin = [float(x) for x in bounds[:3]]
        p.bmax = [float(x) for x in bounds[3:6]]
    elif seed is not None:
        # the .pt carries no tool_bounds line: keep whatever the seeded
        # binary had rather than the Ptb() default [0,0,0]
        if warn is not None:
            warn.append("no particle_tool_bounds in .pt and --seed-from supplied; "
                        "using the seeded binary's bounds %s"
                        % (list(seed.bmin) + list(seed.bmax),))
        p.bmin = list(seed.bmin)
        p.bmax = list(seed.bmax)
    p.decls = list(decls)
    if not p.decls:
        p.decls = [e.name for e in effects]
    p.main = choose_main(tool_cmds, p.decls, main, warn)

    for pe in effects:
        e = ptb_io.Effect()
        e.name = pe.name
        e.tex = pe.tex
        for fname, value in pe.core.items():
            e.set_field(fname, value)
        # version-gate check: warn when a non-default value will NOT be
        # serialised because the target version predates its gate
        vw = p.version_word
        if warn is not None:
            if e.f6448 != 0 and vw < 0x00020011:
                warn.append("effect %r: particle_effect_scaling=%d is dropped at "
                            "version word 0x%08X (gate is >= 0x00020011)" % (e.name, e.f6448, vw))
            if vw < 0x0002000F and (e.f6432 or e.f6436 or e.f6440 or e.f6444):
                warn.append("effect %r: particle_effect_rotation is dropped at "
                            "version word 0x%08X (gate is >= 0x0002000F)" % (e.name, vw))
            if (e.mesh or e.anim) and vw < 0x0002000F:
                warn.append("effect %r: tool_mesh/anim is dropped at version "
                            "word 0x%08X (gate is >= 0x0002000F)" % (e.name, vw))
        e.upd_a, e.upd_b = _split_updates(pe.updates, warn)
        for side, tid, toks, lineno, comment in pe.raw:
            kinds = ptb_io.upd_arg_kinds(tid)
            if not kinds:
                data = []
            elif len(toks) != len(kinds):
                raise PtError("line %d: ptb_raw_update 0x%02X carries %d value(s), "
                              "layout needs %d" % (lineno, tid, len(toks), len(kinds)))
            else:
                data = [t if k == 's' else _num(t, lineno, "ptb_raw_update", k)
                        for t, k in zip(toks, kinds)]
                data = _apply_nanbits(("#" + comment) if comment else comment, data, lineno)
            (e.upd_a if side == "a" else e.upd_b).append(ptb_io.Update(tid, data))
        e.mesh = pe.mesh
        e.anim = pe.anim
        if seed is not None:
            # -seed-from means "recompile without changing behaviour": the
            # shipped binary wins for mesh/animation, because 16 mod .pt files
            # declare a tool_mesh that was never compiled into the .ptb (the
            # official corpus leaves these slots empty in 1865 of 1866 files).
            old = seed_effects.get(pe.name)
            if old is not None:
                for attr in ("mesh", "anim"):
                    want = getattr(pe, attr)
                    have = getattr(old, attr)
                    if want != have:
                        if warn is not None:
                            warn.append("effect %r: .pt says %s=%r but the seeded "
                                        ".ptb has %r -- keeping the .ptb"
                                        % (pe.name, attr, want, have))
                    setattr(e, attr, have)
        p.effects.append(e)
    return p


def compile_text(text, version=0x11, minor=0x0002, main=None, warn=None,
                 seed=None):
    """
    Compile .pt text to a Ptb.

    seed: an existing Ptb (loaded from shipped .ptb) or None. When given, the
    CALLER is responsible for also passing seed.ver/seed.minor/seed.main --
    this function does not override its own arguments, it only uses seed for
    the bounds fallback and mesh/anim inheritance. The CLI (`main`) fills
    version/minor/main from seed when --seed-from is used.
    """
    decls, effects, bounds, tool_cmds = parse(text)
    if not effects:
        raise PtError("no particle_effect blocks found")
    return build(decls, effects, bounds, tool_cmds, version, minor, main, warn, seed)


# --------------------------------------------------------------- cli
def main():
    ap = argparse.ArgumentParser(description="compile a .pt script into a .ptb binary")
    ap.add_argument("input")
    ap.add_argument("-o", "--output")
    ap.add_argument("--version", default="0x11",
                    help="on-disk major version to emit (0x0E / 0x10 / 0x11, "
                         "default 0x11 = what Crossworlds ships)")
    ap.add_argument("--minor", default="0x0002")
    ap.add_argument("--main", help='force the "Main effect" name instead of '
                                   "inferring it from particle_tool_cmd_*")
    ap.add_argument("--seed-from", metavar="EXISTING_PTB",
                    help="take the version word and the Main effect name from "
                         "this .ptb, inherit its group bounds when the .pt has "
                         "no particle_tool_bounds line, and always use its "
                         "mesh/animation for matching effect names (warns on "
                         "disagreement).  Use it to recompile without changing "
                         "which effect plays.")
    a = ap.parse_args()

    with open(a.input, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    version = int(a.version, 0)
    minor = int(a.minor, 0)
    seed = None
    if a.seed_from:
        seed = ptb_io.load(a.seed_from)
        version, minor = seed.ver, seed.minor
        if a.main is None:
            a.main = seed.main
    warn = []
    try:
        ptb = compile_text(text, version, minor, a.main, warn, seed)
    except PtError as ex:
        sys.stderr.write("error: %s\n" % ex)
        return 2
    for w in warn:
        sys.stderr.write("warning: %s\n" % w)

    data = ptb.dumps()
    if a.output:
        with open(a.output, "wb") as f:
            f.write(data)
        print("wrote %s  (%d bytes, version 0x%04X, main=%r, %d effect(s))"
              % (a.output, len(data), ptb.ver, ptb.main, len(ptb.effects)))
    else:
        sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())