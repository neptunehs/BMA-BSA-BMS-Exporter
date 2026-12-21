"""The CLI verbs (port of ``Cli/Commands.cs``).

Exit codes, output text and guard order are the C# contract ( /
12.2 / 12.3). Ported notes that matter for byte-identical output:

* at most one trailing newline per ``WriteLine`` (the C# ``diff`` string already
  ends with one, so ``diff`` is written *plus* a newline, exactly as
  ``Console.Out.WriteLine(diff)`` does);
* diagnostics are sorted by severity descending then id, and the sort is stable in
  both languages, so equal keys keep rule-emission order.
"""

import os
import re
import shutil
import tempfile
from enum import IntEnum

from ..core.document import AtomDocument
from ..core.structure_ops import (add_arena_bonus, reject_name, reject_value,
                                 remove_arena_bonus)
from ..core.value_guards import reject as reject_value_shape
from ..rules.analyzer import Analyzer
from ..rules.diagnostic import AnalysisContext, Severity
from ..rules.vocab_loader import VocabLoader


class CliExit(IntEnum):
    """Process exit codes. Every failure mode has its own code so a caller can
    tell "you wrote the command wrong" from "the edit was refused" from "lint
    found an Error"."""

    OK = 0
    USAGE = 1
    REJECTED = 2
    LINT_ERROR = 3
    IO_ERROR = 4


class CliOptions:
    def __init__(self):
        self.apply = False
        self.no_backup = False
        self.json = False
        self.index = None
        self.bsa_root = None
        self.path = None          # dump subtree filter
        self.expect = None        # V2: the value the target occurrence must still hold
        self.force = False        # overrides V1/V3 (never legality, never V2)


class Session:
    """One loaded document plus the facts the save-guard needs.

    The comparison is against the LOAD state, not against zero, because
    brace-damaged files must stay editable and saveable.
    """

    def __init__(self, doc, file):
        self.doc = doc
        self.file = file
        self.original_text = doc.serialize()
        open_, close = AtomDocument.brace_counts(self.original_text)
        self.was_balanced = open_ == close
        self.original_delta = abs(open_ - close)
        self.ops = []


def _wl(stream, text=""):
    """``Console.Out.WriteLine`` (newline translation is the caller's business)."""
    stream.write(text + "\n")


class Commands:
    # ------------------------------------------------------------------ load

    @staticmethod
    def try_load(file, err):
        """-> (Session, CliExit). Session is None on failure."""
        try:
            if not os.path.isfile(file):
                _wl(err, f"error: file not found: {file}")
                return None, CliExit.IO_ERROR
            return Session(AtomDocument.parse_file(file), file), CliExit.OK
        except Exception as ex:                            # noqa: BLE001 -- parity
            _wl(err, f"error: cannot read '{file}': {ex}")
            return None, CliExit.IO_ERROR

    # ------------------------------------------------------------- addressing

    @staticmethod
    def resolve_block(doc, path):
        """Resolves ``name/name#2/...`` to a block -> (block, error).

        Returns ``(None, None)`` for the document root (path "." or empty).
        Never returns a line number -- the CLI has no line-addressed verb, by
        design.
        """
        if not path or path == ".":
            return None, None

        current = doc.top
        node = None
        walked = ""

        for seg in path.split("/"):
            if len(seg) == 0:
                return None, f"empty path segment in '{path}'"

            name = seg
            occ = 1
            hash_ = seg.find("#")
            if hash_ >= 0:
                name = seg[:hash_]
                tail = seg[hash_ + 1:]
                occ = _parse_plain_int(tail)
                if occ is None or occ < 1:
                    return None, f"bad occurrence in '{seg}': expected name#N with N >= 1"

            matches = [b for b in current if b.name == name]
            if len(matches) == 0:
                if node is None:
                    error = (f"no top-level block '{name}' (top level has: "
                             f"{_names(doc.top)})")
                else:
                    error = (f"'{walked}' has no child block '{name}' (it has: "
                             f"{_names(node.blocks)})")
                return None, error
            if occ > len(matches):
                return None, f"'{name}' occurs {len(matches)} time(s); #{occ} is out of range"

            node = matches[occ - 1]
            walked = node.name if len(walked) == 0 else walked + "/" + node.name
            current = node.blocks

        return node, None

    # ----------------------------------------------------------------- verbs

    @staticmethod
    def cmd_get(s, path, key, opt, o, e):
        block, perr = Commands.resolve_block(s.doc, path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE

        lst = _scalars_of(s.doc, block, key)
        if len(lst) == 0:
            _wl(e, f"error: no '{key}' in {_where(block)}")
            return CliExit.USAGE

        if opt.index is not None:
            i = opt.index
            if i < 0 or i >= len(lst):
                _wl(e, f"error: index {i} out of range ('{key}' occurs {len(lst)} time(s))")
                return CliExit.USAGE
            _print_scalar(o, i, lst[i])
            return CliExit.OK
        if len(lst) > 1:
            _wl(o, f"note: '{key}' occurs {len(lst)} times; address one with --index")
        for n in range(len(lst)):
            _print_scalar(o, n, lst[n])
        return CliExit.OK

    @staticmethod
    def cmd_set(s, path, kv, opt, o, e):
        parsed, kerr = parse_kv(kv)
        if parsed is None:
            _wl(e, "error: " + kerr)
            return CliExit.USAGE
        key, value = parsed

        # Legality BEFORE anything is written: a value carrying a comment marker
        # would be silently truncated on the next read (hazard 2).
        reject = reject_value(value)
        if reject is not None:
            _wl(e, "rejected: " + reject)
            return CliExit.REJECTED

        block, perr = Commands.resolve_block(s.doc, path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE

        where = _where(block)
        lst = _scalars_of(s.doc, block, key)
        entry, serr = _pick_scalar(lst, key, opt.index, where)
        if serr is not None:
            _wl(e, "error: " + serr)
            return CliExit.USAGE

        # V1: the value's SHAPE must parse Legality above stops data
        # loss on re-read; this stops the engine silently discarding the value.
        gerr = reject_value_shape(block, key, value)
        if gerr is not None:
            if not opt.force:
                _wl(e, "rejected: " + gerr)
                return CliExit.REJECTED
            _wl(o, "warning: --force overrides a rejected value shape: " + gerr)

        # V2: positional targeting must be proven (an ambiguous key is not guessable).
        verr = Commands.verify_target(block, key, entry, len(lst), opt)
        if verr is not None:
            _wl(e, "rejected: " + verr)
            return CliExit.REJECTED

        entry.value = value
        entry.commit()                       # keeps indent + trailing comment
        s.ops.append(f"set {path} {kv}")
        return CliExit.OK

    @staticmethod
    def cmd_add(s, path, kv, opt, o, e):
        parsed, kerr = parse_kv(kv)
        if parsed is None:
            _wl(e, "error: " + kerr)
            return CliExit.USAGE
        key, value = parsed

        reject_n = reject_name(key, "key")
        if reject_n is not None:
            _wl(e, "rejected: " + reject_n)
            return CliExit.REJECTED
        reject_v = reject_value(value)
        if reject_v is not None:
            _wl(e, "rejected: " + reject_v)
            return CliExit.REJECTED

        block, perr = Commands.resolve_block(s.doc, path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE
        if block is None:
            _wl(e, "error: the document root has no parent block, so a root-level "
                   "statement cannot be added (root scalars are read-only in the CLI)")
            return CliExit.USAGE

        # V1: the value's shape must parse.
        gerr = reject_value_shape(block, key, value)
        if gerr is not None:
            if not opt.force:
                _wl(e, "rejected: " + gerr)
                return CliExit.REJECTED
            _wl(o, "warning: --force overrides a rejected value shape: " + gerr)

        added = block.add_scalar(key, value)     # indent from child_indent()
        if added is None:
            _wl(e, f"rejected: '{block.path}' has no locatable closing brace; "
                   "refusing to write into a damaged block")
            return CliExit.REJECTED
        s.ops.append(f"add {path} {kv}")
        return CliExit.OK

    @staticmethod
    def cmd_rm(s, path, key, opt, o, e):
        block, perr = Commands.resolve_block(s.doc, path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE
        if block is None:
            _wl(e, "error: root-level statements are read-only in the CLI")
            return CliExit.USAGE

        where = _where(block)
        lst = _scalars_of(s.doc, block, key)
        entry, serr = _pick_scalar(lst, key, opt.index, where)
        if serr is not None:
            _wl(e, "error: " + serr)
            return CliExit.USAGE

        # V2: a repeated key must be pinned by its current value before removal.
        verr = Commands.verify_target(block, key, entry, len(lst), opt)
        if verr is not None:
            _wl(e, "rejected: " + verr)
            return CliExit.REJECTED

        if not block.remove_scalar(entry):
            _wl(e, f"rejected: '{entry.key}' in {where} could not be removed")
            return CliExit.REJECTED
        s.ops.append(f"rm {path} {key}")
        return CliExit.OK

    @staticmethod
    def verify_target(block, key, entry, occurrences, opt):
        """V2: positional targeting must be proven.

        A key that occurs more than once in its block cannot be edited by position
        alone -- the caller must pass ``--index N`` together with
        ``--expect <the value occurrence N still holds>``. This is what makes an
        index safe: the file changing underneath you now fails loudly instead of
        editing the wrong line.
        """
        if opt.expect is None:
            if occurrences > 1:
                return (f"'{key}' occurs {occurrences} times in {_where(block)}; "
                        "positional editing needs proof: pass --index N "
                        "--expect <current value>")
            return None
        i = opt.index
        if i is None or i < 0:
            return "--expect requires --index N (it proves WHICH occurrence you mean)"
        current = entry.value.strip()
        want = opt.expect.strip()
        # Accept both spellings: the bare value, or the key=value form `get` prints.
        if current != want and key + "=" + current != want:
            return (f"occurrence {i} of '{key}' in {_where(block)} is now '{current}', "
                    f"not the expected '{opt.expect}' -- re-read it with get before writing")
        return None

    @staticmethod
    def cmd_add_block(s, parent_path, name, entries, opt, o, e):
        # Legality for every entry BEFORE the first line is written.
        for k, v in entries:
            rn = reject_name(k, "key")
            if rn is not None:
                _wl(e, "rejected: " + rn)
                return CliExit.REJECTED
            rv = reject_value(v)
            if rv is not None:
                _wl(e, "rejected: " + rv)
                return CliExit.REJECTED

        parent, perr = Commands.resolve_block(s.doc, parent_path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE
        if parent is None:
            _wl(e, "error: a top-level block cannot be added (the editing API has "
                   "no root parent); only nested blocks can be added")
            return CliExit.USAGE

        # V1: each entry's shape must parse in the block it is going into (12.2).
        for k, v in entries:
            gerr = reject_value_shape(parent, k, v)
            if gerr is not None:
                if not opt.force:
                    _wl(e, "rejected: " + gerr)
                    return CliExit.REJECTED
                _wl(o, "warning: --force overrides a rejected value shape: " + gerr)

        # The GUI keys off the block name, not its depth, and the corpus nests it
        # under arena_params. Match that: any block named arena_bonuses.
        is_arena_bonuses = parent.name == "arena_bonuses"

        if is_arena_bonuses:
            if name is not None:
                _wl(e, "error: arena_bonuses numbering is owned by the tool -- omit "
                       "the name and max(existing)+1 is picked automatically "
                       "(")
                return CliExit.USAGE
            added = add_arena_bonus(parent, entries)
        else:
            if name is None:
                _wl(e, "error: add-block needs a <name> (only arena_bonuses picks its own)")
                return CliExit.USAGE
            rn = reject_name(name, "block name")
            if rn is not None:
                _wl(e, "rejected: " + rn)
                return CliExit.REJECTED
            added = parent.add_block(name, entries)

        s.ops.append(f"add-block {parent_path} {name if name is not None else '(auto)'}")
        _wl(o, f"added block '{added.name}' under '{parent.path}'")
        return CliExit.OK

    @staticmethod
    def cmd_rm_block(s, path, opt, o, e):
        block, perr = Commands.resolve_block(s.doc, path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE
        if block is None:
            _wl(e, "error: the document root is not a block")
            return CliExit.USAGE

        parent = block.parent
        if parent is not None and parent.name == "arena_bonuses":
            ok = remove_arena_bonus(parent, block)      # renumbers to 1..N
        else:
            ok = block.remove_block(block)              # receiver supplies the document

        if not ok:
            _wl(e, f"rejected: '{block.path}' could not be removed "
                   "(no locatable closing brace?)")
            return CliExit.REJECTED
        s.ops.append(f"rm-block {path}")
        _wl(o, f"removed block '{block.path}'")
        return CliExit.OK

    @staticmethod
    def cmd_dump(s, opt, o, e):
        if opt.path is None:
            for sc in s.doc.root_scalars:
                _wl(o, f"(root) {sc.key}={sc.value}")
            for b in s.doc.top:
                _dump_block(o, b, 0)
            return CliExit.OK

        block, perr = Commands.resolve_block(s.doc, opt.path)
        if perr is not None:
            _wl(e, "error: " + perr)
            return CliExit.USAGE
        if block is None:
            for sc in s.doc.root_scalars:
                _wl(o, f"(root) {sc.key}={sc.value}")
            return CliExit.OK
        _dump_block(o, block, 0)
        return CliExit.OK

    @staticmethod
    def cmd_lint(files, opt, o, e):
        ctx = AnalysisContext()
        VocabLoader.seed_baked(ctx)          # D009/D010 offline (bundled snapshot)
        if opt.bsa_root is not None:
            from ..core.bsa_index import BsaIndex
            ctx.bsa = BsaIndex()
            ctx.bsa.add_root(opt.bsa_root)   # the only way D002 gets frame counts

        errors = warnings = infos = unreadable = 0
        for f in files:
            s, _code = Commands.try_load(f, e)
            if s is None:
                unreadable += 1
                continue

            diags = Analyzer(ctx).run(s.doc)
            _wl(o, f"== {f}")
            for d in sorted(diags, key=lambda d: (-int(d.severity), d.id)):
                _wl(o, "  " + str(d))
                if d.severity == Severity.ERROR:
                    errors += 1
                elif d.severity == Severity.WARNING:
                    warnings += 1
                else:
                    infos += 1
            if len(diags) == 0:
                _wl(o, "  clean")

        _wl(o, f"total: {errors} error(s), {warnings} warning(s), {infos} info")
        if unreadable > 0:
            return CliExit.IO_ERROR
        return CliExit.LINT_ERROR if errors > 0 else CliExit.OK

    @staticmethod
    def cmd_batch(s, script, opt, o, e):
        if not os.path.isfile(script):
            _wl(e, f"error: script not found: {script}")
            return CliExit.IO_ERROR

        try:
            with open(script, "rb") as fh:
                raw = fh.read()
            text, _kind = AtomDocument.decode(raw)
            lines = text.splitlines()
        except Exception as ex:                            # noqa: BLE001 -- parity
            _wl(e, f"error: cannot read '{script}': {ex}")
            return CliExit.IO_ERROR

        # One session for the whole script: line-index shifting happens once inside
        # Core, not once per process invocation (hazard 1).
        for n, raw_line in enumerate(lines):
            line = raw_line.strip()
            if len(line) == 0 or line.startswith("#"):
                continue

            tok = [t for t in re.split(r"[ \t]+", line) if t]
            verb = tok[0]

            if verb in ("set", "add"):
                # "<path> [--index N] [--expect V] <key>=<value...>"
                # The value is the REST of the line after the first '=', so the CAS
                # flags must come BEFORE the key token.
                if len(tok) < 3:
                    _wl(e, f"error: line {n + 1}: expected '<path> <key>=<value>'")
                    return CliExit.USAGE
                p = tok[1]
                sub = opt
                ki = -1
                q = 2
                while q < len(tok):
                    if "=" in tok[q]:
                        ki = q
                        break
                    ix = _parse_plain_int(tok[q + 1]) if tok[q] == "--index" and q + 1 < len(tok) else None
                    if ix is not None:
                        sub = _clone(sub, ix)
                        q += 2
                        continue
                    if tok[q] == "--expect" and q + 1 < len(tok):
                        sub = _clone(sub, None, tok[q + 1])
                        q += 2
                        continue
                    _wl(e, f"error: line {n + 1}: '{tok[q]}' is not a flag and not a "
                           "key=value (expected --index N, --expect V, or key=value)")
                    return CliExit.USAGE
                if ki < 0:
                    _wl(e, f"error: line {n + 1}: expected '<path> [flags] <key>=<value>'")
                    return CliExit.USAGE

                kv = line[line.find(tok[ki]):]
                r = (Commands.cmd_set(s, p, kv, sub, o, e) if verb == "set"
                     else Commands.cmd_add(s, p, kv, sub, o, e))

            elif verb == "rm":
                if len(tok) < 3:
                    _wl(e, f"error: line {n + 1}: expected 'rm <path> <key> "
                           "[--index N] [--expect V]'")
                    return CliExit.USAGE
                sub = opt
                q = 3
                while q < len(tok):
                    ix = _parse_plain_int(tok[q + 1]) if tok[q] == "--index" and q + 1 < len(tok) else None
                    if ix is not None:
                        sub = _clone(sub, ix)
                        q += 2
                        continue
                    if tok[q] == "--expect" and q + 1 < len(tok):
                        sub = _clone(sub, None, tok[q + 1])
                        q += 2
                        continue
                    _wl(e, f"error: line {n + 1}: unknown rm flag '{tok[q]}' "
                           "(expected --index N or --expect V)")
                    return CliExit.USAGE
                r = Commands.cmd_rm(s, tok[1], tok[2], sub, o, e)

            elif verb == "add-block":
                if len(tok) < 2:
                    _wl(e, f"error: line {n + 1}: expected 'add-block <parent> "
                           "[name] [k=v ...]'")
                    return CliExit.USAGE
                parent = tok[1]
                name = tok[2] if len(tok) >= 3 and "=" not in tok[2] else None
                pairs = []
                for t in tok[2 if name is None else 3:]:
                    kv, kerr = parse_kv(t)
                    if kv is None:
                        _wl(e, f"error: line {n + 1}: " + kerr)
                        return CliExit.USAGE
                    pairs.append(kv)
                r = Commands.cmd_add_block(s, parent, name, pairs, opt, o, e)

            elif verb == "rm-block":
                if len(tok) < 2:
                    _wl(e, f"error: line {n + 1}: expected 'rm-block <path>'")
                    return CliExit.USAGE
                r = Commands.cmd_rm_block(s, tok[1], opt, o, e)

            else:
                _wl(e, f"error: line {n + 1}: unknown batch verb '{verb}' "
                       "(set/add/rm/add-block/rm-block)")
                return CliExit.USAGE

            if r != CliExit.OK:
                _wl(e, f"batch aborted at line {n + 1}; nothing was written")
                return r
        return CliExit.OK

    # ------------------------------------------------------- V3: new-Error gate

    @staticmethod
    def new_errors(s, opt):
        """Error-severity diagnostics the edited document now has that the
        load-time document did not.

        Identity is id+where+message, so a diagnostic that merely moved (a
        renumbered bonus) is not "new", while a genuinely new violation is.
        """
        ctx = AnalysisContext()
        VocabLoader.seed_baked(ctx)          # D009/D010 offline (bundled snapshot)
        if opt.bsa_root is not None:
            from ..core.bsa_index import BsaIndex
            ctx.bsa = BsaIndex()
            ctx.bsa.add_root(opt.bsa_root)   # the only way D002 gets frame counts

        before = set()
        for d in Analyzer(ctx).run(AtomDocument.parse(s.original_text)):
            if d.severity == Severity.ERROR:
                before.add(_sig(d))

        fresh = []
        for d in Analyzer(ctx).run(s.doc):
            if d.severity == Severity.ERROR and _sig(d) not in before:
                fresh.append(d)
        return fresh

    # ------------------------------------------------------- save with guards

    @staticmethod
    def finalize(s, opt, o, e):
        """The all-or-nothing write path.

        Brace balance no worse than at load, re-parse stability, then a diff, then
        (only with ``--apply``) the write itself.
        """
        new_text = s.doc.serialize()

        if new_text == s.original_text:
            _wl(o, "no change")
            return CliExit.OK

        open_, close = AtomDocument.brace_counts(new_text)
        delta = abs(open_ - close)
        if s.was_balanced and delta != 0:
            _wl(e, f"rejected: the edits unbalanced the braces (open={open_}, "
                   f"close={close}); nothing was written")
            return CliExit.REJECTED
        if not s.was_balanced and delta > s.original_delta:
            _wl(e, "rejected: the edits made the brace damage worse "
                   f"(delta {s.original_delta} -> {delta}); nothing was written")
            return CliExit.REJECTED

        # Drift guard: one more Parse -> Serialize must be a fixed point.
        try:
            reparsed = AtomDocument.parse(new_text).serialize()
        except Exception as ex:                            # noqa: BLE001 -- parity
            _wl(e, f"rejected: the edited text no longer parses ({ex}); "
                   "nothing was written")
            return CliExit.REJECTED
        if reparsed != new_text:
            _wl(e, "rejected: re-parsing the edited text produced different text "
                   "(drift); nothing was written")
            return CliExit.REJECTED

        # V3: the edit must not introduce a NEW Error-severity diagnostic (12.2).
        # Pre-existing Errors never block an edit -- the 8 brace-damaged files stay
        # editable and saveable.
        introduced = Commands.new_errors(s, opt)
        if len(introduced) > 0:
            if not opt.force:
                _wl(e, f"rejected: the edit introduces {len(introduced)} new error "
                       "diagnostic(s):")
                for d in introduced:
                    _wl(e, "  " + str(d))
                _wl(e, "nothing was written (fix the value, or override with --force)")
                return CliExit.REJECTED
            _wl(o, f"warning: --force overrides {len(introduced)} new error diagnostic(s)")

        diff = diff_text(s.original_text, new_text)

        if not opt.apply:
            if opt.json:
                _wl(o, json_summary(s, False, diff, None))
            else:
                _wl(o, diff)
                _wl(o, "dry run: pass --apply to write")
            return CliExit.OK

        try:
            with open(s.file, "rb") as fh:
                original_bytes = fh.read()
        except OSError:
            original_bytes = None
        data = s.doc.to_bytes()          # encoding preserved (R6)
        tmp_path = None
        try:
            if not opt.no_backup:
                shutil.copyfile(s.file, s.file + ".bak")
                _wl(o, f"backup: {s.file}.bak")
            fd, tmp_path = tempfile.mkstemp(
                prefix=os.path.basename(s.file) + ".", suffix=".tmp",
                dir=os.path.dirname(os.path.abspath(s.file)) or ".")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, s.file)
            tmp_path = None
        except Exception as ex:                            # noqa: BLE001 -- parity
            if tmp_path:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
            _wl(e, f"error: write failed: {ex}")
            return CliExit.IO_ERROR

        # Read-back is part of the write contract: verify the file on disk is
        # the exact byte sequence we meant to write; on mismatch restore the
        # original bytes atomically when we captured them.
        try:
            with open(s.file, "rb") as fh:
                back_bytes = fh.read()
            if back_bytes != data:
                raise OSError("read-back did not match the written bytes")
        except Exception as ex:                            # noqa: BLE001 -- parity
            if original_bytes is not None:
                try:
                    fd, tmp2 = tempfile.mkstemp(
                        prefix=os.path.basename(s.file) + ".",
                        suffix=".restore",
                        dir=os.path.dirname(os.path.abspath(s.file)) or ".")
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(original_bytes)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp2, s.file)
                except Exception:
                    pass
            _wl(e, f"error: write verification failed: {ex}")
            return CliExit.IO_ERROR

        if opt.json:
            _wl(o, json_summary(s, True, diff, None))
        else:
            _wl(o, diff)
            _wl(o, f"written: {s.file} ({len(s.ops)} op(s))")
        return CliExit.OK


# --------------------------------------------------------------------- diff

def diff_text(before, after):
    """A minimal unified diff (LCS over lines).

    A preview, not a patch: it shows content, never addresses.
    """
    ops = _lcs_ops(_split(before), _split(after))
    out = ["--- original", "+++ edited"]

    i = 0
    n = len(ops)
    while i < n:
        if ops[i][0] == " ":
            i += 1
            continue

        start = max(0, i - 3)
        end = i
        while end < n:
            if ops[end][0] != " ":
                end += 1
                continue
            run = 0
            while end + run < n and ops[end + run][0] == " ":
                run += 1
            if run > 6:                      # more than 2x context between changes
                break
            end += run
        stop = min(n, end + 3)
        for k in range(start, stop):
            out.append(ops[k])
        out.append("")
        i = stop
    return "\n".join(out) + "\n"


def _split(text):
    res = []
    start = 0
    for i, ch in enumerate(text):
        if ch != "\n":
            continue
        end = i
        if end > start and text[end - 1] == "\r":
            end -= 1
        res.append(text[start:end])
        start = i + 1
    if start < len(text):
        res.append(text[start:])
    return res


def _lcs_ops(a, b):
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i] == b[j]:
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])

    ops = []
    x = y = 0
    while x < n and y < m:
        if a[x] == b[y]:
            ops.append(" " + a[x])
            x += 1
            y += 1
        elif dp[x + 1][y] >= dp[x][y + 1]:
            ops.append("-" + a[x])
            x += 1
        else:
            ops.append("+" + b[y])
            y += 1
    while x < n:
        ops.append("-" + a[x])
        x += 1
    while y < m:
        ops.append("+" + b[y])
        y += 1
    return ops


# --------------------------------------------------------------------- json

def _json_escape(s):
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\"":
            out.append("\\\"")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ord(ch) < 0x20:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def json_summary(s, applied, diff, error):
    parts = ['{"file":"' + _json_escape(s.file) + '",',
             '"applied":' + ("true" if applied else "false") + ",",
             '"ops":[' + ",".join('"' + _json_escape(op) + '"' for op in s.ops) + "],"]
    if error is None:
        parts.append('"diff":"' + _json_escape(diff) + '"')
    else:
        parts.append('"error":"' + _json_escape(error) + '"')
    parts.append("}")
    return "".join(parts)


# ------------------------------------------------------------------ helpers

def _parse_plain_int(s):
    """A leading-sign-free decimal integer, or None (the C# ``int.TryParse``)."""
    from ..core.numeric import try_parse_int
    return try_parse_int(s)


def parse_kv(token):
    """``key=value`` -> ((key, value), None) or (None, error)."""
    eq = token.find("=")
    if eq < 0:
        return None, f"expected key=value, got '{token}'"
    key = token[:eq]
    if len(key) == 0:
        return None, f"empty key in '{token}'"
    return (key, token[eq + 1:]), None


def _names(blocks):
    n = []
    for b in blocks:
        if b.name not in n:
            n.append(b.name)
    return "(none)" if len(n) == 0 else ", ".join(n)


def _scalars_of(doc, block, key):
    if block is None:
        return [s for s in doc.root_scalars if s.key == key]
    return block.scalars_of(key)


def _where(block):
    return "the document root" if block is None else f"'{block.path}'"


def _pick_scalar(lst, key, index, where):
    """Picks the addressed scalar -> (entry, error)."""
    if len(lst) == 0:
        return None, f"no '{key}' in {where}"
    if index is not None:
        if index < 0 or index >= len(lst):
            return None, (f"index {index} out of range: '{key}' occurs {len(lst)} "
                          f"time(s) in {where}")
        return lst[index], None
    if len(lst) > 1:
        return None, (f"'{key}' occurs {len(lst)} times in {where}; pass --index "
                      f"0..{len(lst) - 1}")
    return lst[0], None


def _print_scalar(o, i, entry):
    _wl(o, f"[{i}] {entry.key}={entry.value}")


def _dump_block(o, b, depth):
    pad = " " * (depth * 2)
    _wl(o, pad + b.name + (" " + b.inline_value if b.inline_value is not None else "") + " {")
    for c in b.children:
        if hasattr(c, "children"):
            _dump_block(o, c, depth + 1)
        else:
            _wl(o, " " * ((depth + 1) * 2) + c.key + "=" + c.value)
    _wl(o, pad + "}")


def _clone(opt, index=None, expect=None):
    c = CliOptions()
    c.apply = opt.apply
    c.no_backup = opt.no_backup
    c.json = opt.json
    c.index = index if index is not None else opt.index
    c.bsa_root = opt.bsa_root
    c.path = opt.path
    c.expect = expect if expect is not None else opt.expect
    c.force = opt.force
    return c


def _sig(d):
    where = d.where if d.where is not None else ""
    return f"{d.id}|{where}|{d.message}"
