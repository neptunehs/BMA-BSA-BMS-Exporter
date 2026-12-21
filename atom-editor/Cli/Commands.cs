using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Cli;

/// <summary>Process exit codes. Every failure mode has its own code so a caller can
/// tell "you wrote the command wrong" from "the edit was refused" from "lint found
/// an Error". See the atom-editor design notes.</summary>
public enum CliExit
{
    Ok = 0,
    Usage = 1,
    Rejected = 2,
    LintError = 3,
    IoError = 4,
}

public sealed class CliOptions
{
    public bool Apply;
    public bool NoBackup;
    public bool Json;
    public int? Index;
    public string? BsaRoot;
    public string? Path;          // dump subtree filter
    public string? Expect;        // V2: the value the target occurrence must still hold
    public bool Force;            // overrides V1/V3 (never legality, never V2)
}

/// <summary>
/// One loaded document plus the facts the save-guard needs: the text as loaded and
/// its brace state. The comparison is against the LOAD state, not against zero,
/// because brace-damaged files must stay editable and saveable (4.4).
/// </summary>
public sealed class Session
{
    public Session(AtomDocument doc, string file)
    {
        Doc = doc;
        File = file;
        OriginalText = doc.Serialize();
        var (open, close) = AtomDocument.BraceCounts(OriginalText);
        WasBalanced = open == close;
        OriginalDelta = Math.Abs(open - close);
    }

    public AtomDocument Doc { get; }
    public string File { get; }
    public string OriginalText { get; }
    public bool WasBalanced { get; }
    public int OriginalDelta { get; }
    public List<string> Ops { get; } = new();
}

/// <summary>
/// The command layer. Every verb goes through the same guarded Core API the GUI
/// panes use; nothing here parses text by hand. IO is injected so the net8.0 test
/// project compiles this file and drives the verbs in memory.
/// </summary>
public static class Commands
{
    // ------------------------------------------------------------------ load

    public static Session? TryLoad(string file, out CliExit code, TextWriter err)
    {
        code = CliExit.Ok;
        try
        {
            if (!File.Exists(file))
            {
                err.WriteLine($"error: file not found: {file}");
                code = CliExit.IoError;
                return null;
            }
            return new Session(AtomDocument.ParseFile(file), file);
        }
        catch (Exception ex)
        {
            err.WriteLine($"error: cannot read '{file}': {ex.Message}");
            code = CliExit.IoError;
            return null;
        }
    }

    // ------------------------------------------------------------- addressing

    /// <summary>
    /// Resolves "name/name#2/..." to a block. Returns null for the document root
    /// (path "." or empty). Never returns a line number -- the CLI has no
    /// line-addressed verb, by design.
    /// </summary>
    public static BlockNode? ResolveBlock(AtomDocument doc, string? path, out string? error)
    {
        error = null;
        if (string.IsNullOrEmpty(path) || path == ".") return null;

        List<BlockNode> current = doc.Top;
        BlockNode? node = null;
        string walked = "";

        foreach (string seg in path.Split('/'))
        {
            if (seg.Length == 0)
            {
                error = $"empty path segment in '{path}'";
                return null;
            }

            string name = seg;
            int occ = 1;
            int hash = seg.IndexOf('#');
            if (hash >= 0)
            {
                name = seg.Substring(0, hash);
                string tail = seg.Substring(hash + 1);
                if (!int.TryParse(tail, out occ) || occ < 1)
                {
                    error = $"bad occurrence in '{seg}': expected name#N with N >= 1";
                    return null;
                }
            }

            List<BlockNode> matches = current.Where(b => b.Name == name).ToList();
            if (matches.Count == 0)
            {
                error = node == null
                    ? $"no top-level block '{name}' (top level has: {Names(doc.Top)})"
                    : $"'{walked}' has no child block '{name}' (it has: {Names(node.Blocks)})";
                return null;
            }
            if (occ > matches.Count)
            {
                error = $"'{name}' occurs {matches.Count} time(s); #{occ} is out of range";
                return null;
            }

            node = matches[occ - 1];
            walked = walked.Length == 0 ? node.Name : walked + "/" + node.Name;
            current = node.Blocks.ToList();
        }

        return node;
    }

    private static string Names(IEnumerable<BlockNode> blocks)
    {
        List<string> n = blocks.Select(b => b.Name).Distinct().ToList();
        return n.Count == 0 ? "(none)" : string.Join(", ", n);
    }

    private static List<ScalarEntry> ScalarsOf(AtomDocument doc, BlockNode? block, string key) =>
        block == null
            ? doc.RootScalars.Where(s => s.Key == key).ToList()
            : block.ScalarsOf(key);

    private static string Where(BlockNode? block) => block == null ? "the document root" : $"'{block.Path}'";

    /// <summary>Picks the addressed scalar, or explains why it cannot be picked.</summary>
    private static string? PickScalar(List<ScalarEntry> list, string key, int? index,
                                      string where, out ScalarEntry? entry)
    {
        entry = null;
        if (list.Count == 0) return $"no '{key}' in {where}";
        if (index is { } i)
        {
            if (i < 0 || i >= list.Count)
                return $"index {i} out of range: '{key}' occurs {list.Count} time(s) in {where}";
            entry = list[i];
            return null;
        }
        if (list.Count > 1)
            return $"'{key}' occurs {list.Count} times in {where}; pass --index 0..{list.Count - 1}";
        entry = list[0];
        return null;
    }

    public static (string key, string value)? ParseKv(string token, out string? error)
    {
        error = null;
        int eq = token.IndexOf('=');
        if (eq < 0)
        {
            error = $"expected key=value, got '{token}'";
            return null;
        }
        string key = token.Substring(0, eq);
        if (key.Length == 0)
        {
            error = $"empty key in '{token}'";
            return null;
        }
        return (key, token.Substring(eq + 1));
    }

    // ----------------------------------------------------------------- verbs

    public static CliExit CmdGet(Session s, string path, string key, CliOptions opt,
                                 TextWriter o, TextWriter e)
    {
        BlockNode? block = ResolveBlock(s.Doc, path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }

        List<ScalarEntry> list = ScalarsOf(s.Doc, block, key);
        if (list.Count == 0) { e.WriteLine($"error: no '{key}' in {Where(block)}"); return CliExit.Usage; }

        if (opt.Index is { } i)
        {
            if (i < 0 || i >= list.Count)
            {
                e.WriteLine($"error: index {i} out of range ('{key}' occurs {list.Count} time(s))");
                return CliExit.Usage;
            }
            PrintScalar(o, i, list[i]);
            return CliExit.Ok;
        }
        if (list.Count > 1)
            o.WriteLine($"note: '{key}' occurs {list.Count} times; address one with --index");
        for (int n = 0; n < list.Count; n++) PrintScalar(o, n, list[n]);
        return CliExit.Ok;
    }

    private static void PrintScalar(TextWriter o, int i, ScalarEntry entry) =>
        o.WriteLine($"[{i}] {entry.Key}={entry.Value}");

    public static CliExit CmdSet(Session s, string path, string kv, CliOptions opt,
                                 TextWriter o, TextWriter e)
    {
        (string key, string value)? parsed = ParseKv(kv, out string? kerr);
        if (parsed == null) { e.WriteLine("error: " + kerr); return CliExit.Usage; }
        (string key, string value) = parsed.Value;

        // Legality BEFORE anything is written: a value carrying a comment marker
        // would be silently truncated on the next read (4.4, hazard 2).
        string? reject = StructureOps.RejectValue(value);
        if (reject != null) { e.WriteLine("rejected: " + reject); return CliExit.Rejected; }

        BlockNode? block = ResolveBlock(s.Doc, path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }

        string where = Where(block);
        List<ScalarEntry> list = ScalarsOf(s.Doc, block, key);
        if (PickScalar(list, key, opt.Index, where,
                       out ScalarEntry? entry) is { } serr)
        { e.WriteLine("error: " + serr); return CliExit.Usage; }

        // V1: the value's SHAPE must parse ( Legality above stops data
        // loss on re-read; this stops the engine silently discarding the value.
        if (ValueGuards.Reject(block, key, value) is { } gerr)
        {
            if (!opt.Force) { e.WriteLine("rejected: " + gerr); return CliExit.Rejected; }
            o.WriteLine("warning: --force overrides a rejected value shape: " + gerr);
        }

        // V2: positional targeting must be proven (an ambiguous key is not guessable).
        if (VerifyTarget(block, key, entry!, list.Count, opt) is { } verr)
        { e.WriteLine("rejected: " + verr); return CliExit.Rejected; }

        entry!.Value = value;
        entry.Commit();                       // keeps indent + trailing comment
        s.Ops.Add($"set {path} {kv}");
        return CliExit.Ok;
    }

    public static CliExit CmdAdd(Session s, string path, string kv, CliOptions opt,
                                 TextWriter o, TextWriter e)
    {
        (string key, string value)? parsed = ParseKv(kv, out string? kerr);
        if (parsed == null) { e.WriteLine("error: " + kerr); return CliExit.Usage; }
        (string key, string value) = parsed.Value;

        string? rejectName = StructureOps.RejectName(key, "key");
        if (rejectName != null) { e.WriteLine("rejected: " + rejectName); return CliExit.Rejected; }
        string? rejectValue = StructureOps.RejectValue(value);
        if (rejectValue != null) { e.WriteLine("rejected: " + rejectValue); return CliExit.Rejected; }

        BlockNode? block = ResolveBlock(s.Doc, path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }
        if (block == null)
        {
            e.WriteLine("error: the document root has no parent block, so a root-level " +
                        "statement cannot be added (root scalars are read-only in the CLI)");
            return CliExit.Usage;
        }

        // V1: the value's shape must parse.
        if (ValueGuards.Reject(block, key, value) is { } gerr)
        {
            if (!opt.Force) { e.WriteLine("rejected: " + gerr); return CliExit.Rejected; }
            o.WriteLine("warning: --force overrides a rejected value shape: " + gerr);
        }

        ScalarEntry? added = block.AddScalar(key, value);   // indent from ChildIndent()
        if (added == null)
        {
            e.WriteLine($"rejected: '{block.Path}' has no locatable closing brace; " +
                        "refusing to write into a damaged block");
            return CliExit.Rejected;
        }
        s.Ops.Add($"add {path} {kv}");
        return CliExit.Ok;
    }

    public static CliExit CmdRm(Session s, string path, string key,
                                CliOptions opt, TextWriter o, TextWriter e)
    {
        BlockNode? block = ResolveBlock(s.Doc, path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }
        if (block == null)
        {
            e.WriteLine("error: root-level statements are read-only in the CLI");
            return CliExit.Usage;
        }

        string where = Where(block);
        List<ScalarEntry> list = ScalarsOf(s.Doc, block, key);
        if (PickScalar(list, key, opt.Index, where,
                       out ScalarEntry? entry) is { } serr)
        { e.WriteLine("error: " + serr); return CliExit.Usage; }

        // V2: a repeated key must be pinned by its current value before removal.
        if (VerifyTarget(block, key, entry!, list.Count, opt) is { } verr)
        { e.WriteLine("rejected: " + verr); return CliExit.Rejected; }

        if (!block.RemoveScalar(entry!))
        {
            e.WriteLine($"rejected: '{entry!.Key}' in {where} could not be removed");
            return CliExit.Rejected;
        }
        s.Ops.Add($"rm {path} {key}");
        return CliExit.Ok;
    }

    /// <summary>
    /// V2: positional targeting must be proven. A key that occurs more
    /// than once in its block cannot be edited by position alone -- the caller must
    /// pass --index N together with --expect &lt;the value occurrence N still holds&gt;.
    /// This is what makes an index safe: the file changing underneath you now fails
    /// loudly instead of editing the wrong line.
    /// </summary>
    public static string? VerifyTarget(BlockNode? block, string key, ScalarEntry entry,
                                       int occurrences, CliOptions opt)
    {
        if (opt.Expect == null)
        {
            if (occurrences > 1)
                return $"'{key}' occurs {occurrences} times in {Where(block)}; positional " +
                       "editing needs proof: pass --index N --expect <current value>";
            return null;
        }
        if (opt.Index is not { } i || i < 0)
            return "--expect requires --index N (it proves WHICH occurrence you mean)";
        string current = entry.Value.Trim();
        string want = opt.Expect.Trim();
        // Accept both spellings: the bare value, or the key=value form `get` prints.
        if (current != want && key + "=" + current != want)
            return $"occurrence {i} of '{key}' in {Where(block)} is now '{current}', not " +
                   $"the expected '{opt.Expect}' -- re-read it with get before writing";
        return null;
    }

    public static CliExit CmdAddBlock(Session s, string parentPath, string? name,
                                      List<(string key, string value)> entries,
                                      CliOptions opt, TextWriter o, TextWriter e)
    {
        // Legality for every entry BEFORE the first line is written.
        foreach (var (k, v) in entries)
        {
            string? rn = StructureOps.RejectName(k, "key");
            if (rn != null) { e.WriteLine("rejected: " + rn); return CliExit.Rejected; }
            string? rv = StructureOps.RejectValue(v);
            if (rv != null) { e.WriteLine("rejected: " + rv); return CliExit.Rejected; }
        }

        BlockNode? parent = ResolveBlock(s.Doc, parentPath, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }
        if (parent == null)
        {
            // Root-level block (spec section 12.9). Needed for `attachments`, a
            // top-level section that is the only channel making a static prop
            // follow a bone (atom-file-format.md 9.1 / 9.3.5).
            if (name == null)
            {
                e.WriteLine("error: add-block needs a <name> (only arena_bonuses picks its own)");
                return CliExit.Usage;
            }
            string? rnr = StructureOps.RejectName(name, "block name");
            if (rnr != null) { e.WriteLine("rejected: " + rnr); return CliExit.Rejected; }
            BlockNode? rb = s.Doc.AddRootBlock(name, entries.ToArray());
            if (rb == null)
            {
                e.WriteLine("error: the document has unclosed blocks; refusing to append " +
                            "a top-level block to an unbalanced file");
                return CliExit.Rejected;
            }
            s.Ops.Add($"add-block . {name}");
            o.WriteLine($"added top-level block '{rb.Name}'");
            return CliExit.Ok;
        }

        // V1: each entry's shape must parse in the block it is going into.
        foreach (var (k, v) in entries)
        {
            if (ValueGuards.Reject(parent, k, v) is { } gerr)
            {
                if (!opt.Force) { e.WriteLine("rejected: " + gerr); return CliExit.Rejected; }
                o.WriteLine("warning: --force overrides a rejected value shape: " + gerr);
            }
        }

        // The GUI keys off the block name, not its depth (StructureBar: numeric =
        // _block.Name == "arena_bonuses"), and the corpus nests it under arena_params
        // (e.g. cerberus.atom). Match that: any block named arena_bonuses.
        bool isArenaBonuses = parent.Name == "arena_bonuses";
        BlockNode added;

        if (isArenaBonuses)
        {
            if (name != null)
            {
                e.WriteLine("error: arena_bonuses numbering is owned by the tool -- omit " +
                            "the name and max(existing)+1 is picked automatically " +
                            "(");
                return CliExit.Usage;
            }
            added = StructureOps.AddArenaBonus(parent, entries.ToArray());
        }
        else
        {
            if (name == null)
            {
                e.WriteLine("error: add-block needs a <name> (only arena_bonuses picks its own)");
                return CliExit.Usage;
            }
            string? rn = StructureOps.RejectName(name, "block name");
            if (rn != null) { e.WriteLine("rejected: " + rn); return CliExit.Rejected; }
            added = parent.AddBlock(name, entries.ToArray());
        }

        s.Ops.Add($"add-block {parentPath} {(name ?? "(auto)")}");
        o.WriteLine($"added block '{added.Name}' under '{parent.Path}'");
        return CliExit.Ok;
    }

    public static CliExit CmdRmBlock(Session s, string path, CliOptions opt,
                                     TextWriter o, TextWriter e)
    {
        BlockNode? block = ResolveBlock(s.Doc, path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }
        if (block == null)
        {
            e.WriteLine("error: the document root is not a block");
            return CliExit.Usage;
        }

        BlockNode? parent = block.Parent;
        bool ok;
        if (parent != null && parent.Name == "arena_bonuses")
            ok = StructureOps.RemoveArenaBonus(parent, block);   // renumbers to 1..N
        else
            ok = block.RemoveBlock(block);   // receiver only supplies the document

        if (!ok)
        {
            e.WriteLine($"rejected: '{block.Path}' could not be removed " +
                        "(no locatable closing brace?)");
            return CliExit.Rejected;
        }
        s.Ops.Add($"rm-block {path}");
        o.WriteLine($"removed block '{block.Path}'");
        return CliExit.Ok;
    }

    public static CliExit CmdDump(Session s, CliOptions opt, TextWriter o, TextWriter e)
    {
        if (opt.Path == null)
        {
            foreach (var sc in s.Doc.RootScalars) o.WriteLine($"(root) {sc.Key}={sc.Value}");
            foreach (var b in s.Doc.Top) DumpBlock(o, b, 0);
            return CliExit.Ok;
        }

        BlockNode? block = ResolveBlock(s.Doc, opt.Path, out string? perr);
        if (perr != null) { e.WriteLine("error: " + perr); return CliExit.Usage; }
        if (block == null)
        {
            foreach (var sc in s.Doc.RootScalars) o.WriteLine($"(root) {sc.Key}={sc.Value}");
            return CliExit.Ok;
        }
        DumpBlock(o, block, 0);
        return CliExit.Ok;
    }

    private static void DumpBlock(TextWriter o, BlockNode b, int depth)
    {
        string pad = new string(' ', depth * 2);
        o.WriteLine(pad + b.Name + (b.InlineValue != null ? " " + b.InlineValue : "") + " {");
        foreach (var c in b.Children)
        {
            if (c is ScalarEntry sc)
                o.WriteLine(new string(' ', (depth + 1) * 2) + sc.Key + "=" + sc.Value);
            else
                DumpBlock(o, (BlockNode)c, depth + 1);
        }
        o.WriteLine(pad + "}");
    }

    public static CliExit CmdLint(List<string> files, CliOptions opt, TextWriter o, TextWriter e)
    {
        var ctx = new AnalysisContext();
        VocabLoader.SeedBaked(ctx);              // D009/D010 offline (bundled snapshot)
        if (opt.BsaRoot != null)
        {
            ctx.Bsa = new BsaIndex();
            ctx.Bsa.AddRoot(opt.BsaRoot);        // the only way D002 gets frame counts
        }

        int errors = 0, warnings = 0, infos = 0, unreadable = 0;
        foreach (string f in files)
        {
            Session? s = TryLoad(f, out CliExit code, e);
            if (s == null) { unreadable++; continue; }

            IReadOnlyList<Diagnostic> diags = new Analyzer(ctx).Run(s.Doc);
            o.WriteLine($"== {f}");
            foreach (var d in diags.OrderByDescending(d => d.Severity).ThenBy(d => d.Id))
            {
                o.WriteLine("  " + d.ToString());
                if (d.Severity == Severity.Error) errors++;
                else if (d.Severity == Severity.Warning) warnings++;
                else infos++;
            }
            if (diags.Count == 0) o.WriteLine("  clean");
        }

        o.WriteLine($"total: {errors} error(s), {warnings} warning(s), {infos} info");
        if (unreadable > 0) return CliExit.IoError;
        return errors > 0 ? CliExit.LintError : CliExit.Ok;
    }

    public static CliExit CmdBatch(Session s, string script, CliOptions opt,
                                   TextWriter o, TextWriter e)
    {
        if (!File.Exists(script))
        {
            e.WriteLine($"error: script not found: {script}");
            return CliExit.IoError;
        }

        string[] lines;
        try { lines = File.ReadAllLines(script); }
        catch (Exception ex)
        {
            e.WriteLine($"error: cannot read '{script}': {ex.Message}");
            return CliExit.IoError;
        }

        // One session for the whole script: line-index shifting happens once inside
        // Core, not once per process invocation (4.4, hazard 1).
        for (int n = 0; n < lines.Length; n++)
        {
            string raw = lines[n];
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#")) continue;

            string[] tok = line.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
            string verb = tok[0];
            string rest = line.Length > verb.Length ? line.Substring(verb.Length).Trim() : "";

            CliExit r;
            switch (verb)
            {
                case "set":
                case "add":
                {
                    // "<path> [--index N] [--expect V] <key>=<value...>"
                    // The value is the REST of the line after the first '=', so the
                    // CAS flags must come BEFORE the key token.
                    if (tok.Length < 3)
                    { e.WriteLine($"error: line {n + 1}: expected '<path> <key>=<value>'"); return CliExit.Usage; }
                    string p = tok[1];
                    var sub = opt;
                    int ki = -1;
                    for (int q = 2; q < tok.Length; q++)
                    {
                        if (tok[q].Contains('=')) { ki = q; break; }
                        if (tok[q] == "--index" && q + 1 < tok.Length &&
                            int.TryParse(tok[q + 1], out int ix))
                        { sub = Clone(sub, ix); q++; }
                        else if (tok[q] == "--expect" && q + 1 < tok.Length)
                        { sub = Clone(sub, null, tok[q + 1]); q++; }
                        else
                        {
                            e.WriteLine($"error: line {n + 1}: '{tok[q]}' is not a flag and " +
                                        "not a key=value (expected --index N, --expect V, " +
                                        "or key=value)");
                            return CliExit.Usage;
                        }
                    }
                    if (ki < 0)
                    { e.WriteLine($"error: line {n + 1}: expected '<path> [flags] <key>=<value>'"); return CliExit.Usage; }

                    string kv = line.Substring(line.IndexOf(tok[ki], StringComparison.Ordinal));
                    r = verb == "set" ? CmdSet(s, p, kv, sub, o, e)
                                      : CmdAdd(s, p, kv, sub, o, e);
                    break;
                }
                case "rm":
                {
                    if (tok.Length < 3)
                    { e.WriteLine($"error: line {n + 1}: expected 'rm <path> <key> [--index N] [--expect V]'"); return CliExit.Usage; }
                    var sub = opt;
                    for (int q = 3; q < tok.Length; q++)
                    {
                        if (tok[q] == "--index" && q + 1 < tok.Length &&
                            int.TryParse(tok[q + 1], out int ix))
                        { sub = Clone(sub, ix); q++; }
                        else if (tok[q] == "--expect" && q + 1 < tok.Length)
                        { sub = Clone(sub, null, tok[q + 1]); q++; }
                        else
                        {
                            e.WriteLine($"error: line {n + 1}: unknown rm flag '{tok[q]}' " +
                                        "(expected --index N or --expect V)");
                            return CliExit.Usage;
                        }
                    }
                    r = CmdRm(s, tok[1], tok[2], sub, o, e);
                    break;
                }
                case "add-block":
                {
                    if (tok.Length < 2) { e.WriteLine($"error: line {n + 1}: expected 'add-block <parent> [name] [k=v ...]'"); return CliExit.Usage; }
                    string parent = tok[1];
                    string? name = tok.Length >= 3 && !tok[2].Contains('=') ? tok[2] : null;
                    var pairs = new List<(string, string)>();
                    foreach (string t in tok.Skip(name == null ? 2 : 3))
                    {
                        (string, string)? kv = ParseKv(t, out string? kerr);
                        if (kv == null) { e.WriteLine($"error: line {n + 1}: " + kerr); return CliExit.Usage; }
                        pairs.Add(kv.Value);
                    }
                    r = CmdAddBlock(s, parent, name, pairs, opt, o, e);
                    break;
                }
                case "rm-block":
                {
                    if (tok.Length < 2) { e.WriteLine($"error: line {n + 1}: expected 'rm-block <path>'"); return CliExit.Usage; }
                    r = CmdRmBlock(s, tok[1], opt, o, e);
                    break;
                }
                default:
                    e.WriteLine($"error: line {n + 1}: unknown batch verb '{verb}' " +
                                "(set/add/rm/add-block/rm-block)");
                    return CliExit.Usage;
            }

            if (r != CliExit.Ok)
            {
                e.WriteLine($"batch aborted at line {n + 1}; nothing was written");
                return r;
            }
        }
        return CliExit.Ok;
    }

    private static CliOptions Clone(CliOptions opt, int? index = null, string? expect = null) => new()
    {
        Apply = opt.Apply, NoBackup = opt.NoBackup, Json = opt.Json,
        Index = index ?? opt.Index, BsaRoot = opt.BsaRoot, Path = opt.Path,
        Expect = expect ?? opt.Expect, Force = opt.Force,
    };

    // ------------------------------------------------------- V3: new-Error gate

    /// <summary>
    /// Error-severity diagnostics the edited document now has that the load-time
    /// document did not. Identity is id+where+message, so a diagnostic that merely
    /// moved (a renumbered bonus) is not "new", while a genuinely new violation is.
    /// </summary>
    private static List<Diagnostic> NewErrors(Session s, CliOptions opt)
    {
        var ctx = new AnalysisContext();
        VocabLoader.SeedBaked(ctx);              // D009/D010 offline (bundled snapshot)
        if (opt.BsaRoot != null)
        {
            ctx.Bsa = new BsaIndex();
            ctx.Bsa.AddRoot(opt.BsaRoot);        // the only way D002 gets frame counts
        }

        var before = new HashSet<string>(StringComparer.Ordinal);
        foreach (var d in new Analyzer(ctx).Run(AtomDocument.Parse(s.OriginalText)))
            if (d.Severity == Severity.Error)
                before.Add(Sig(d));

        var fresh = new List<Diagnostic>();
        foreach (var d in new Analyzer(ctx).Run(s.Doc))
            if (d.Severity == Severity.Error && !before.Contains(Sig(d)))
                fresh.Add(d);
        return fresh;
    }

    private static string Sig(Diagnostic d) => $"{d.Id}|{d.Where}|{d.Message}";

    // ------------------------------------------------------- save with guards

    /// <summary>
    /// The all-or-nothing write path: brace balance no worse than at load, re-parse
    /// stability, then a diff, then (only with --apply) the write itself.
    /// </summary>
    public static CliExit Finalize(Session s, CliOptions opt, TextWriter o, TextWriter e)
    {
        string newText = s.Doc.Serialize();

        if (newText == s.OriginalText)
        {
            o.WriteLine("no change");
            return CliExit.Ok;
        }

        var (open, close) = AtomDocument.BraceCounts(newText);
        int delta = Math.Abs(open - close);
        if (s.WasBalanced && delta != 0)
        {
            e.WriteLine($"rejected: the edits unbalanced the braces (open={open}, " +
                        $"close={close}); nothing was written");
            return CliExit.Rejected;
        }
        if (!s.WasBalanced && delta > s.OriginalDelta)
        {
            e.WriteLine($"rejected: the edits made the brace damage worse " +
                        $"(delta {s.OriginalDelta} -> {delta}); nothing was written");
            return CliExit.Rejected;
        }

        // Drift guard: one more Parse -> Serialize must be a fixed point.
        string? reparsed = null;
        try { reparsed = AtomDocument.Parse(newText).Serialize(); }
        catch (Exception ex)
        {
            e.WriteLine($"rejected: the edited text no longer parses ({ex.Message}); " +
                        "nothing was written");
            return CliExit.Rejected;
        }
        if (reparsed != newText)
        {
            e.WriteLine("rejected: re-parsing the edited text produced different text " +
                        "(drift); nothing was written");
            return CliExit.Rejected;
        }

        // V3: the edit must not introduce a NEW Error-severity diagnostic.
        // The Analyzer runs on the load-time text and on the edited result, so every
        // rule the lint path knows becomes a write guard. Pre-existing Errors never
        // block an edit -- the 8 brace-damaged files stay editable and saveable.
        List<Diagnostic> introduced = NewErrors(s, opt);
        if (introduced.Count > 0)
        {
            if (!opt.Force)
            {
                e.WriteLine($"rejected: the edit introduces {introduced.Count} new error " +
                            "diagnostic(s):");
                foreach (var d in introduced) e.WriteLine("  " + d.ToString());
                e.WriteLine("nothing was written (fix the value, or override with --force)");
                return CliExit.Rejected;
            }
            o.WriteLine($"warning: --force overrides {introduced.Count} new error diagnostic(s)");
        }

        string diff = Diff(s.OriginalText, newText);

        if (!opt.Apply)
        {
            if (opt.Json) o.WriteLine(JsonSummary(s, false, diff, null));
            else
            {
                o.WriteLine(diff);
                o.WriteLine("dry run: pass --apply to write");
            }
            return CliExit.Ok;
        }

        try
        {
            if (!opt.NoBackup)
            {
                File.Copy(s.File, s.File + ".bak", overwrite: true);
                o.WriteLine($"backup: {s.File}.bak");
            }
            File.WriteAllBytes(s.File, s.Doc.ToBytes());   // encoding preserved (R6)
        }
        catch (Exception ex)
        {
            e.WriteLine($"error: write failed: {ex.Message}");
            return CliExit.IoError;
        }

        if (opt.Json) o.WriteLine(JsonSummary(s, true, diff, null));
        else
        {
            o.WriteLine(diff);
            o.WriteLine($"written: {s.File} ({s.Ops.Count} op(s))");
        }
        return CliExit.Ok;
    }

    // ------------------------------------------------------------------ diff

    /// <summary>A minimal unified diff (LCS over lines). A preview, not a patch:
    /// it shows content, never addresses.</summary>
    public static string Diff(string before, string after)
    {
        string[] ops = LcsOps(Split(before), Split(after));
        var sb = new StringBuilder();
        sb.AppendLine("--- original");
        sb.AppendLine("+++ edited");

        int i = 0;
        while (i < ops.Length)
        {
            if (ops[i][0] == ' ') { i++; continue; }

            int start = Math.Max(0, i - 3);
            int end = i;
            while (end < ops.Length)
            {
                if (ops[end][0] != ' ') { end++; continue; }
                int run = 0;
                while (end + run < ops.Length && ops[end + run][0] == ' ') run++;
                if (run > 6) break;             // more than 2x context between changes
                end += run;
            }
            int stop = Math.Min(ops.Length, end + 3);
            for (int k = start; k < stop; k++) sb.AppendLine(ops[k]);
            sb.AppendLine();
            i = stop;
        }
        return sb.ToString();
    }

    private static List<string> Split(string text)
    {
        var res = new List<string>();
        int start = 0;
        for (int i = 0; i < text.Length; i++)
        {
            if (text[i] != '\n') continue;
            int end = i;
            if (end > start && text[end - 1] == '\r') end--;
            res.Add(text.Substring(start, end - start));
            start = i + 1;
        }
        if (start < text.Length) res.Add(text.Substring(start));
        return res;
    }

    private static string[] LcsOps(IList<string> a, IList<string> b)
    {
        int n = a.Count, m = b.Count;
        var dp = new int[n + 1, m + 1];
        for (int i = n - 1; i >= 0; i--)
            for (int j = m - 1; j >= 0; j--)
                dp[i, j] = a[i] == b[j] ? dp[i + 1, j + 1] + 1 : Math.Max(dp[i + 1, j], dp[i, j + 1]);

        var ops = new List<string>();
        int x = 0, y = 0;
        while (x < n && y < m)
        {
            if (a[x] == b[y]) { ops.Add(" " + a[x]); x++; y++; }
            else if (dp[x + 1, y] >= dp[x, y + 1]) { ops.Add("-" + a[x]); x++; }
            else { ops.Add("+" + b[y]); y++; }
        }
        while (x < n) { ops.Add("-" + a[x]); x++; }
        while (y < m) { ops.Add("+" + b[y]); y++; }
        return ops.ToArray();
    }

    // ------------------------------------------------------------------ json

    private static string JsonEscape(string s) =>
        s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "");

    private static string JsonSummary(Session s, bool applied, string diff, string? error)
    {
        var sb = new StringBuilder();
        sb.Append('{');
        sb.Append("\"file\":\"").Append(JsonEscape(s.File)).Append("\",");
        sb.Append("\"applied\":").Append(applied ? "true" : "false").Append(',');
        sb.Append("\"ops\":[");
        for (int i = 0; i < s.Ops.Count; i++)
        {
            if (i > 0) sb.Append(',');
            sb.Append('"').Append(JsonEscape(s.Ops[i])).Append('"');
        }
        sb.Append("],");
        if (error == null)
            sb.Append("\"diff\":\"").Append(JsonEscape(diff)).Append('"');
        else
            sb.Append("\"error\":\"").Append(JsonEscape(error)).Append('"');
        sb.Append('}');
        return sb.ToString();
    }
}
