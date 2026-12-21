using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;

namespace AtomEditor.Cli;

/// <summary>
/// argv parsing and dispatch only -- every verb lives in Commands (which the test
/// project compiles too). See the atom-editor design notes for the
/// command contract and the exit codes.
/// </summary>
internal static class Program
{
    private const string Usage =
        "AtomEditor CLI -- guarded .atom editing\n" +
        "\n" +
        "  get       <file> <path> <key> [--index N]\n" +
        "  set       <file> <path> <key>=<value> [--index N] [--expect V] [--apply] [--no-backup] [--json] [--force]\n" +
        "  add       <file> <path> <key>=<value> [--apply] [--no-backup] [--json] [--force]\n" +
        "  rm        <file> <path> <key> [--index N] [--expect V] [--apply] [--no-backup] [--json] [--force]\n" +
        "  add-block <file> <parent> [name] [key=value ...] [--apply] [--no-backup] [--json] [--force]\n" +
        "  rm-block  <file> <path> [--apply] [--no-backup] [--json] [--force]\n" +
        "  dump      <file> [--path P]\n" +
        "  lint      <file> [<file> ...] [--bsa-root DIR] [--json]\n" +
        "  batch     <file> <script> [--apply] [--no-backup] [--json] [--force]\n" +
        "\n" +
        "block path: name/name#2/...  (name#N = the Nth occurrence, 1-based; '.' = root)\n" +
        "a repeated key needs --index N AND --expect <its current value> (the edit is\n" +
        "refused while that occurrence does not still hold it).\n" +
        "\n" +
        "mutations are dry-run by default; --apply writes (keeps <file>.bak unless\n" +
        "--no-backup). Values are shape-checked against the format spec (animations\n" +
        "grammar, @-event classes, attachment key arities) and an edit that would\n" +
        "introduce a new Error diagnostic is refused; --force overrides those two and\n" +
        "reports it. exit codes: 0 ok, 1 usage, 2 edit rejected, 3 lint error,\n" +
        "4 IO/parse failure.";

    private static int Main(string[] args)
    {
        try { Console.OutputEncoding = new UTF8Encoding(false); }
        catch { /* some hosts forbid changing it; UTF-8 output is best-effort */ }

        var o = Console.Out;
        var e = Console.Error;

        if (args.Length == 0)
        {
            Console.WriteLine(Usage);
            return (int)CliExit.Usage;
        }

        string verb = args[0];
        string[] rest = args.Skip(1).ToArray();

        try
        {
            switch (verb)
            {
                case "get": return Get(rest, o, e);
                case "set": return Mutate(rest, "set", o, e);
                case "add": return Mutate(rest, "add", o, e);
                case "rm": return Rm(rest, o, e);
                case "add-block": return AddBlock(rest, o, e);
                case "rm-block": return RmBlock(rest, o, e);
                case "dump": return Dump(rest, o, e);
                case "lint": return Lint(rest, o, e);
                case "batch": return Batch(rest, o, e);
                default:
                    e.WriteLine($"error: unknown verb '{verb}'");
                    Console.WriteLine(Usage);
                    return (int)CliExit.Usage;
            }
        }
        catch (Exception ex)
        {
            e.WriteLine($"error: {ex.Message}");
            return (int)CliExit.IoError;
        }
    }

    // ------------------------------------------------------------- arg parsing

    private sealed class Args
    {
        public List<string> Pos = new();
        public HashSet<string> Flags = new(StringComparer.Ordinal);
        public Dictionary<string, string> Opts = new(StringComparer.Ordinal);
    }

    private static readonly string[] ValueOpts = { "--index", "--path", "--bsa-root", "--expect" };

    private static Args Parse(string[] a)
    {
        var r = new Args();
        for (int i = 0; i < a.Length; i++)
        {
            if (a[i].Length > 2 && a[i].StartsWith("--"))
            {
                if (ValueOpts.Contains(a[i]))
                {
                    if (i + 1 >= a.Length) throw new Exception(a[i] + " needs a value");
                    r.Opts[a[i]] = a[++i];
                }
                else r.Flags.Add(a[i]);
            }
            else r.Pos.Add(a[i]);
        }
        return r;
    }

    private static CliOptions OptionsOf(Args a, TextWriter e)
    {
        var opt = new CliOptions
        {
            Apply = a.Flags.Contains("--apply"),
            NoBackup = a.Flags.Contains("--no-backup"),
            Json = a.Flags.Contains("--json"),
            Force = a.Flags.Contains("--force"),
            Path = a.Opts.TryGetValue("--path", out string? p) ? p : null,
            BsaRoot = a.Opts.TryGetValue("--bsa-root", out string? b) ? b : null,
            Expect = a.Opts.TryGetValue("--expect", out string? x) ? x : null,
        };
        if (a.Opts.TryGetValue("--index", out string? ix))
        {
            if (!int.TryParse(ix, out int v))
            {
                e.WriteLine($"error: --index needs an integer, got '{ix}'");
                opt.Index = -2;                     // guarantees an out-of-range report
            }
            else opt.Index = v;
        }
        return opt;
    }

    private static int LoadThen(string file, CliOptions opt, Func<Session, CliOptions, CliExit> op,
                                TextWriter o, TextWriter e)
    {
        Session? s = Commands.TryLoad(file, out CliExit code, e);
        if (s == null) return (int)code;
        CliExit r = op(s, opt);
        if (r != CliExit.Ok) return (int)r;
        return (int)Commands.Finalize(s, opt, o, e);
    }

    // ------------------------------------------------------------------ verbs

    private static int Get(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 3)
        { e.WriteLine("usage: atomcli get <file> <path> <key> [--index N]"); return 1; }
        Session? s = Commands.TryLoad(pa.Pos[0], out CliExit code, e);
        if (s == null) return (int)code;
        return (int)Commands.CmdGet(s, pa.Pos[1], pa.Pos[2], opt, o, e);
    }

    private static int Mutate(string[] a, string verb, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 3)
        { e.WriteLine($"usage: atomcli {verb} <file> <path> <key>=<value> [--index N] [--apply]"); return 1; }
        return LoadThen(pa.Pos[0], opt, (s, p) => verb == "set"
            ? Commands.CmdSet(s, pa.Pos[1], pa.Pos[2], p, o, e)
            : Commands.CmdAdd(s, pa.Pos[1], pa.Pos[2], p, o, e), o, e);
    }

    private static int Rm(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 3)
        { e.WriteLine("usage: atomcli rm <file> <path> <key> [--index N] [--apply]"); return 1; }
        return LoadThen(pa.Pos[0], opt, (s, p) => Commands.CmdRm(s, pa.Pos[1], pa.Pos[2], p, o, e), o, e);
    }

    private static int AddBlock(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count < 2)
        { e.WriteLine("usage: atomcli add-block <file> <parent> [name] [key=value ...] [--apply]"); return 1; }

        string file = pa.Pos[0];
        string parent = pa.Pos[1];
        string? name = pa.Pos.Count >= 3 && !pa.Pos[2].Contains('=') ? pa.Pos[2] : null;
        var pairs = new List<(string, string)>();
        foreach (string t in pa.Pos.Skip(name == null ? 2 : 3))
        {
            (string, string)? kv = Commands.ParseKv(t, out string? kerr);
            if (kv == null) { e.WriteLine("error: " + kerr); return 1; }
            pairs.Add(kv.Value);
        }

        return LoadThen(file, opt, (s, p) => Commands.CmdAddBlock(s, parent, name, pairs, p, o, e), o, e);
    }

    private static int RmBlock(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 2)
        { e.WriteLine("usage: atomcli rm-block <file> <path> [--apply]"); return 1; }
        return LoadThen(pa.Pos[0], opt, (s, p) => Commands.CmdRmBlock(s, pa.Pos[1], p, o, e), o, e);
    }

    private static int Dump(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 1)
        { e.WriteLine("usage: atomcli dump <file> [--path P]"); return 1; }
        Session? s = Commands.TryLoad(pa.Pos[0], out CliExit code, e);
        if (s == null) return (int)code;
        return (int)Commands.CmdDump(s, opt, o, e);
    }

    private static int Lint(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count < 1)
        { e.WriteLine("usage: atomcli lint <file> [<file> ...] [--bsa-root DIR]"); return 1; }
        return (int)Commands.CmdLint(pa.Pos, opt, o, e);
    }

    private static int Batch(string[] a, TextWriter o, TextWriter e)
    {
        Args pa = Parse(a);
        CliOptions opt = OptionsOf(pa, e);
        if (pa.Pos.Count != 2)
        { e.WriteLine("usage: atomcli batch <file> <script> [--apply] [--no-backup]"); return 1; }
        Session? s = Commands.TryLoad(pa.Pos[0], out CliExit code, e);
        if (s == null) return (int)code;
        CliExit r = Commands.CmdBatch(s, pa.Pos[1], opt, o, e);
        if (r != CliExit.Ok) return (int)r;
        return (int)Commands.Finalize(s, opt, o, e);
    }
}
