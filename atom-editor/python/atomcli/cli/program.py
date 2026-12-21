"""argv parsing and dispatch (port of ``Cli/Program.cs``).

Only argv lives here -- every verb lives in :mod:`atomcli.cli.commands`, which is
IO-injected and therefore testable in memory. See the atom-editor design  for the command contract and the exit codes.
"""

from .commands import CliExit, CliOptions, Commands, parse_kv

USAGE = (
    "AtomEditor CLI -- guarded .atom editing\n"
    "\n"
    "  get       <file> <path> <key> [--index N]\n"
    "  set       <file> <path> <key>=<value> [--index N] [--expect V] [--apply] [--no-backup] [--json] [--force]\n"
    "  add       <file> <path> <key>=<value> [--apply] [--no-backup] [--json] [--force]\n"
    "  rm        <file> <path> <key> [--index N] [--expect V] [--apply] [--no-backup] [--json] [--force]\n"
    "  add-block <file> <parent> [name] [key=value ...] [--apply] [--no-backup] [--json] [--force]\n"
    "  rm-block  <file> <path> [--apply] [--no-backup] [--json] [--force]\n"
    "  dump      <file> [--path P]\n"
    "  lint      <file> [<file> ...] [--bsa-root DIR] [--json]\n"
    "  batch     <file> <script> [--apply] [--no-backup] [--json] [--force]\n"
    "\n"
    "block path: name/name#2/...  (name#N = the Nth occurrence, 1-based; '.' = root)\n"
    "a repeated key needs --index N AND --expect <its current value> (the edit is\n"
    "refused while that occurrence does not still hold it).\n"
    "\n"
    "mutations are dry-run by default; --apply writes (keeps <file>.bak unless\n"
    "--no-backup). Values are shape-checked against the format spec (animations\n"
    "grammar, @-event classes, attachment key arities) and an edit that would\n"
    "introduce a new Error diagnostic is refused; --force overrides those two and\n"
    "reports it. exit codes: 0 ok, 1 usage, 2 edit rejected, 3 lint error,\n"
    "4 IO/parse failure."
)

VALUE_OPTS = ("--index", "--path", "--bsa-root", "--expect")


class _Args:
    def __init__(self):
        self.pos = []
        self.flags = set()
        self.opts = {}


def parse_argv(argv):
    r = _Args()
    i = 0
    while i < len(argv):
        a = argv[i]
        if len(a) > 2 and a.startswith("--"):
            if a in VALUE_OPTS:
                if i + 1 >= len(argv):
                    raise ValueError(a + " needs a value")
                r.opts[a] = argv[i + 1]
                i += 2
                continue
            r.flags.add(a)
        else:
            r.pos.append(a)
        i += 1
    return r


def _options_of(a, e):
    opt = CliOptions()
    opt.apply = "--apply" in a.flags
    opt.no_backup = "--no-backup" in a.flags
    opt.json = "--json" in a.flags
    opt.force = "--force" in a.flags
    opt.path = a.opts.get("--path")
    opt.bsa_root = a.opts.get("--bsa-root")
    opt.expect = a.opts.get("--expect")
    if "--index" in a.opts:
        ix = a.opts["--index"]
        v = _try_int(ix)
        if v is None:
            e.write(f"error: --index needs an integer, got '{ix}'\n")
            opt.index = -2                  # guarantees an out-of-range report
        else:
            opt.index = v
    return opt


def _try_int(s):
    from ..core.numeric import try_parse_int
    return try_parse_int(s)


def _load_then(file, opt, op, o, e):
    s, code = Commands.try_load(file, e)
    if s is None:
        return int(code)
    r = op(s, opt)
    if r != CliExit.OK:
        return int(r)
    return int(Commands.finalize(s, opt, o, e))


# -------------------------------------------------------------------- verbs

def _get(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 3:
        e.write("usage: atomcli get <file> <path> <key> [--index N]\n")
        return 1
    s, code = Commands.try_load(pa.pos[0], e)
    if s is None:
        return int(code)
    return int(Commands.cmd_get(s, pa.pos[1], pa.pos[2], opt, o, e))


def _mutate(a, verb, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 3:
        e.write(f"usage: atomcli {verb} <file> <path> <key>=<value> [--index N] [--apply]\n")
        return 1
    op = (lambda s, p: Commands.cmd_set(s, pa.pos[1], pa.pos[2], p, o, e)) if verb == "set" \
        else (lambda s, p: Commands.cmd_add(s, pa.pos[1], pa.pos[2], p, o, e))
    return _load_then(pa.pos[0], opt, op, o, e)


def _rm(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 3:
        e.write("usage: atomcli rm <file> <path> <key> [--index N] [--apply]\n")
        return 1
    return _load_then(pa.pos[0], opt,
                      lambda s, p: Commands.cmd_rm(s, pa.pos[1], pa.pos[2], p, o, e), o, e)


def _add_block(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) < 2:
        e.write("usage: atomcli add-block <file> <parent> [name] [key=value ...] [--apply]\n")
        return 1

    file = pa.pos[0]
    parent = pa.pos[1]
    name = pa.pos[2] if len(pa.pos) >= 3 and "=" not in pa.pos[2] else None
    pairs = []
    for t in pa.pos[2 if name is None else 3:]:
        kv, kerr = parse_kv(t)
        if kv is None:
            e.write("error: " + kerr + "\n")
            return 1
        pairs.append(kv)

    return _load_then(file, opt,
                      lambda s, p: Commands.cmd_add_block(s, parent, name, pairs, p, o, e),
                      o, e)


def _rm_block(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 2:
        e.write("usage: atomcli rm-block <file> <path> [--apply]\n")
        return 1
    return _load_then(pa.pos[0], opt,
                      lambda s, p: Commands.cmd_rm_block(s, pa.pos[1], p, o, e), o, e)


def _dump(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 1:
        e.write("usage: atomcli dump <file> [--path P]\n")
        return 1
    s, code = Commands.try_load(pa.pos[0], e)
    if s is None:
        return int(code)
    return int(Commands.cmd_dump(s, opt, o, e))


def _lint(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) < 1:
        e.write("usage: atomcli lint <file> [<file> ...] [--bsa-root DIR]\n")
        return 1
    return int(Commands.cmd_lint(pa.pos, opt, o, e))


def _batch(a, o, e):
    pa = parse_argv(a)
    opt = _options_of(pa, e)
    if len(pa.pos) != 2:
        e.write("usage: atomcli batch <file> <script> [--apply] [--no-backup]\n")
        return 1
    s, code = Commands.try_load(pa.pos[0], e)
    if s is None:
        return int(code)
    r = Commands.cmd_batch(s, pa.pos[1], opt, o, e)
    if r != CliExit.OK:
        return int(r)
    return int(Commands.finalize(s, opt, o, e))


def run(argv, o, e):
    """The dispatch table, with the output streams injected. Returns the exit code."""
    if len(argv) == 0:
        o.write(USAGE + "\n")
        return int(CliExit.USAGE)

    verb = argv[0]
    rest = argv[1:]

    try:
        if verb == "get":
            return _get(rest, o, e)
        if verb == "set":
            return _mutate(rest, "set", o, e)
        if verb == "add":
            return _mutate(rest, "add", o, e)
        if verb == "rm":
            return _rm(rest, o, e)
        if verb == "add-block":
            return _add_block(rest, o, e)
        if verb == "rm-block":
            return _rm_block(rest, o, e)
        if verb == "dump":
            return _dump(rest, o, e)
        if verb == "lint":
            return _lint(rest, o, e)
        if verb == "batch":
            return _batch(rest, o, e)
        e.write(f"error: unknown verb '{verb}'\n")
        o.write(USAGE + "\n")
        return int(CliExit.USAGE)
    except Exception as ex:                                 # noqa: BLE001 -- parity
        e.write(f"error: {ex}\n")
        return int(CliExit.IO_ERROR)


def main(argv=None):
    """Console entry point. Forces UTF-8 output, as the C# build does."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception:                                   # pragma: no cover
            pass                    # some hosts forbid it; UTF-8 output is best-effort

    args = list(sys.argv[1:] if argv is None else argv)
    return run(args, sys.stdout, sys.stderr)
