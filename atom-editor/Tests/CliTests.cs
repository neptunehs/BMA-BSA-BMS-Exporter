using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using AtomEditor.Core;
using AtomEditor.Cli;

namespace AtomEditor.Tests;

/// <summary>
/// The CLI command layer (<c>Commands.cs</c>, shared with the net48 console
/// project), driven in memory. The contract under test is the one the atom-editor
/// The design notes state: the CLI must be UNABLE to do what the GUI
/// refuses -- no line addressing, no regex, guards before any byte is written.
/// </summary>
public static class CliTests
{
    private static int _fail;
    private static readonly StringWriter Out = new();
    private static readonly StringWriter Err = new();

    private static void Check(string name, bool cond, string? detail = null)
    {
        if (cond) return;
        _fail++;
        Console.WriteLine($"FAIL  {name}{(detail is null ? "" : "  | " + detail)}");
    }

    private static string Temp(string tag)
    {
        string p = Path.Combine(Path.GetTempPath(),
            "atom_cli_test_" + tag + "_" + Guid.NewGuid().ToString("N") + ".atom");
        File.WriteAllText(p, "");
        return p;
    }

    private static CliOptions Opts(bool apply = false, bool noBackup = false,
                                   int? index = null, string? expect = null, bool force = false) => new()
    {
        Apply = apply,
        NoBackup = noBackup,
        Index = index,
        Expect = expect,
        Force = force,
    };

    // ------------------------------------------------------------------ run

    public static int Run(string corpusRoot)
    {
        _fail = 0;
        Console.WriteLine("--- CLI command layer (shared Commands.cs) ---");

        Legality();
        IndentationAndComments();
        BonusNumbering();
        EncodingRoundTrip();
        DryRunAndWrite();
        UsageErrors();
        LintExitCode();
        ValueShapes();
        VerifiedAddressing();
        NoNewErrorGate();
        RootBlock();

        Console.WriteLine(_fail == 0 ? "CLI command layer: all OK" : $"CLI command layer: {_fail} FAILED");
        return _fail;
    }

    // --------------------------------------------------------------- legality

    private static void Legality()
    {
        var s = Load("main {\n  class=static\n  model=a.bma\n}\n");
        Out.GetStringBuilder().Clear();
        Err.GetStringBuilder().Clear();

        // A value carrying a comment marker is silently truncated on re-read
        // (4.4 hazard 2) -- refused before anything is written.
        Check("set refuses a '#' value",
              Commands.CmdSet(s, "main", "model=x#y", Opts(), Out, Err) == CliExit.Rejected);
        Check("set refusal names the reason",
              Err.ToString().Contains("#"), Err.ToString());

        Check("add refuses a '{' key",
              Commands.CmdAdd(s, "main", "ba{d}=x", Opts(), Out, Err) == CliExit.Rejected);
        Check("add refuses a '//' value",
              Commands.CmdAdd(s, "main", "atag=a//b", Opts(), Out, Err) == CliExit.Rejected);

        Check("rejected ops left the document untouched",
              s.Doc.Serialize() == s.OriginalText);
    }

    // ------------------------------------------------- indentation + comments

    private static void IndentationAndComments()
    {
        // R3/R4: an edit must not reindent siblings, and a trailing comment on the
        // edited line must survive (ScalarEntry.Commit's whole job).
        var two = Load("main {\n  class=static  // keep me\n  model=a.bma\n}\n");
        Commands.CmdSet(two, "main", "class=hero", Opts(), Out, Err);
        string line = two.Doc.Serialize().Split('\n')[1];
        Check("set keeps the trailing comment", line.Contains("// keep me"), line);
        Check("set keeps the original indent", line.StartsWith("  "), line);

        // The corpus is not uniformly 2-space; ChildIndent() must follow the FILE.
        var four = Load("main {\n    class=static\n    model=a.bma\n}\n");
        Commands.CmdAdd(four, "main", "atag=x", Opts(), Out, Err);
        Check("add matches a 4-space file",
              four.Doc.Serialize().Split('\n')[3].StartsWith("    "), four.Doc.Serialize());

        var six = Load("main {\n      class=static\n      model=a.bma\n}\n");
        Commands.CmdAdd(six, "main", "atag=x", Opts(), Out, Err);
        Check("add matches a 6-space file",
              six.Doc.Serialize().Split('\n')[3].StartsWith("      "), six.Doc.Serialize());

        // An add inside a NESTED block indents one step from its own header.
        var nested = Load("main {\n  model={\n    a=b\n  }\n}\n");
        Commands.CmdAdd(nested, "main/model", "c=d", Opts(), Out, Err);
        Check("nested add indents under its parent",
              nested.Doc.Serialize().Contains("\n    c=d\n"), nested.Doc.Serialize());
    }

    // -------------------------------------------------------- bonus numbering

    private static void BonusNumbering()
    {
        Reset();
        var s = Load("arena_params {\n  arena_bonuses {\n    1 {\n      speed=1\n    }\n" +
                     "    3 {\n      attack=2\n    }\n  }\n}\n");

        // A pre-existing gap must not be carried forward.
        Check("bonus add picks max+1, closing a pre-existing gap",
              Commands.CmdAddBlock(s, "arena_params/arena_bonuses", null,
                                   new List<(string, string)> { ("defense", "3") },
                                   Opts(), Out, Err) == CliExit.Ok);
        string t = s.Doc.Serialize();
        Check("bonus block was appended as 4",
              t.Contains("4 {") && t.Contains("defense=3"), t);

        Check("bonus add refuses a caller-supplied number",
              Commands.CmdAddBlock(s, "arena_params/arena_bonuses", "7",
                                   new List<(string, string)> { ("speed", "9") },
                                   Opts(), Out, Err) == CliExit.Usage);

        // Removing one renumbers the survivors to 1..N (4.3).
        // The original file has the gap 1,3; drop block 3 so the survivors are
        // 1 and 4 -- they must come back as 1 and 2, in file order.
        Check("bonus rm exits ok",
              Commands.CmdRmBlock(s, "arena_params/arena_bonuses/3", Opts(), Out, Err) == CliExit.Ok);
        t = s.Doc.Serialize();
        Check("bonus survivors renumbered to 1..2",
              t.Contains("1 {") && t.Contains("2 {") && !t.Contains("3 {") && !t.Contains("4 {"), t);
        Check("renumber keeps file order",
              t.IndexOf("speed=1", StringComparison.Ordinal) < t.IndexOf("defense=3", StringComparison.Ordinal), t);
    }

    // -------------------------------------------------------- encoding (R6)

    private static void EncodingRoundTrip()
    {
        Reset();
        // Regression: Encoding.GetBytes() never emits the BOM, so ToBytes() used to
        // strip the mark from every UTF-8-BOM / UTF-16 file (spec R6).
        string p = Temp("u16");
        try
        {
            File.WriteAllText(p, "main {\n  class=static\n}\n", new UnicodeEncoding(false, true));
            Session s = Commands.TryLoad(p, out CliExit c, Err)!;
            Check("utf-16 file loads", c == CliExit.Ok && s.Doc.SourceEncoding == AtomEncodingKind.Utf16Le);
            byte[] bytes = s.Doc.ToBytes();
            Check("utf-16 save re-emits the BOM",
                  bytes.Length >= 2 && bytes[0] == 0xFF && bytes[1] == 0xFE,
                  string.Join("", Array.ConvertAll(bytes, b => b.ToString("x2"))[..Math.Min(4, bytes.Length)]));
            Check("utf-16 body unchanged after the fix",
                  new UnicodeEncoding(false, false).GetString(bytes, 2, bytes.Length - 2) == s.OriginalText);
        }
        finally { File.Delete(p); }

        p = Temp("u8bom");
        try
        {
            File.WriteAllText(p, "main {\n  class=static\n}\n", new UTF8Encoding(true));
            Session s = Commands.TryLoad(p, out CliExit c, Err)!;
            Check("utf-8-bom save re-emits the BOM",
                  s.Doc.ToBytes() is { Length: >= 3 } b && b[0] == 0xEF && b[1] == 0xBB && b[2] == 0xBF);
        }
        finally { File.Delete(p); }
    }

    // ------------------------------------------------------ dry-run + writing

    private static void DryRunAndWrite()
    {
        string p = Temp("write");
        try
        {
            File.WriteAllText(p, "main {\n  class=static\n}\n");
            string before = File.ReadAllText(p);
            Reset();

            Session s = Commands.TryLoad(p, out _, Err)!;
            Check("set exits ok",
                  Commands.CmdSet(s, "main", "class=hero", Opts(), Out, Err) == CliExit.Ok);
            Check("finalize dry-run exits ok",
                  Commands.Finalize(s, Opts(), Out, Err) == CliExit.Ok);
            Check("dry run reports itself", Out.ToString().Contains("dry run"), Out.ToString());
            Check("dry run leaves the file alone", File.ReadAllText(p) == before);
            Check("dry run writes no .bak", !File.Exists(p + ".bak"));

            // Finalize is the only writer; CmdSet alone must never touch disk.
            Session s2 = Commands.TryLoad(p, out _, Err)!;
            Commands.CmdSet(s2, "main", "class=hero", Opts(apply: true), Out, Err);
            Check("mutation without finalize writes nothing", File.ReadAllText(p) == before);

            Check("finalize apply exits ok",
                  Commands.Finalize(s2, Opts(apply: true), Out, Err) == CliExit.Ok);
            Check("apply writes the new value", File.ReadAllText(p).Contains("class=hero"));
            Check("apply keeps a .bak with the original", File.ReadAllText(p + ".bak") == before);

            // The same value again must be a no-op: no write, no new .bak.
            string bakBefore = File.ReadAllText(p + ".bak");
            Session s3 = Commands.TryLoad(p, out _, Err)!;
            Commands.CmdSet(s3, "main", "class=hero", Opts(apply: true), Out, Err);
            Commands.Finalize(s3, Opts(apply: true), Out, Err);
            Check("no-change is reported", Out.ToString().Contains("no change"), Out.ToString());
            Check("no-change writes nothing", File.ReadAllText(p + ".bak") == bakBefore);
        }
        finally
        {
            File.Delete(p);
            if (File.Exists(p + ".bak")) File.Delete(p + ".bak");
        }
    }

    // ------------------------------------------------------------ usage errors

    private static void UsageErrors()
    {
        Reset();
        var s = Load("main {\n  class=static\n}\n");
        Check("unknown block path is a usage error",
              Commands.CmdSet(s, "nosuchblock", "class=hero", Opts(), Out, Err) == CliExit.Usage);
        Check("unknown key is a usage error",
              Commands.CmdSet(s, "main", "nosuchkey=1", Opts(), Out, Err) == CliExit.Usage);
        Check("duplicate occurrence syntax is validated",
              Commands.CmdSet(s, "main#x", "class=hero", Opts(), Out, Err) == CliExit.Usage);
        Check("root scalars cannot be added",
              Commands.CmdAdd(s, ".", "coord=0/0/0/0", Opts(), Out, Err) == CliExit.Usage);
    }

    // ------------------------------------------------------------------- lint

    private static void LintExitCode()
    {
        Reset();
        string p = Temp("lint");
        try
        {
            // A 6-component trans is discarded by the engine with no error (D019).
            File.WriteAllText(p,
                "main {\n  class=static\n}\nattachments {\n  0 {\n    omni {\n" +
                "      trans=0/1/2/3/4/5\n    }\n  }\n}\n");
            var files = new List<string> { p };
            Check("lint on a D019 file returns LintError",
                  Commands.CmdLint(files, Opts(), Out, Err) == CliExit.LintError);
            Check("lint names the rule", Out.ToString().Contains("D019"), Out.ToString());

            File.WriteAllText(p, "main {\n  class=static\n}\n");
            Check("lint on a clean file returns Ok",
                  Commands.CmdLint(new List<string> { p }, Opts(), Out, Err) == CliExit.Ok);
        }
        finally { File.Delete(p); }
    }

    // ------------------------------------------------------ root-level blocks

    private static void RootBlock()
    {
        Reset();
        var s = Load("main {\n  class=static\n}\n");

        // 12.9: `add-block . <name>` appends a NEW top-level section.
        Check("root block add succeeds",
              Commands.CmdAddBlock(s, ".", "attachments", new(), Opts(), Out, Err) == CliExit.Ok,
              Err.ToString());
        string text = s.Doc.Serialize();
        Check("root block lands after the last block",
              text.EndsWith("}\nattachments {\n}\n", StringComparison.Ordinal), text);
        Check("root block is addressable",
              s.Doc.TopBlock("attachments") != null &&
              s.Doc.TopBlock("attachments")!.Parent == null);

        // Nested going in, then a scalar: the ordinary path must keep working.
        Check("child of a root block can be added",
              Commands.CmdAddBlock(s, "attachments", "0", new(), Opts(), Out, Err) == CliExit.Ok);
        Check("scalar inside it can be added",
              Commands.CmdAdd(s, "attachments/0", "slot=3", Opts(), Out, Err) == CliExit.Ok);
        Check("slot is readable back",
              Commands.CmdGet(s, "attachments/0", "slot", Opts(), Out, Err) == CliExit.Ok &&
              Out.ToString().Contains("slot=3"), Out.ToString());

        // Unbalanced input: refuse rather than append into a broken file.
        Reset();
        var bad = Load("main {\n  class=static\n");
        Check("unbalanced file refuses a root block",
              Commands.CmdAddBlock(bad, ".", "attachments", new(), Opts(), Out, Err)
                  == CliExit.Rejected);
        Check("nothing was appended to the unbalanced file",
              bad.Doc.Serialize() == "main {\n  class=static\n", bad.Doc.Serialize());
    }

    // ------------------------------------------------------------------ helper

    private static Session Load(string text)

    {
        string p = Temp("mem");
        File.WriteAllText(p, text);
        var doc = AtomDocument.ParseFile(p);
        File.Delete(p);
        return new Session(doc, "(memory)");
    }

    private static void Reset()
    {
        Out.GetStringBuilder().Clear();
        Err.GetStringBuilder().Clear();
    }

    // ------------------------------------------------- V1: value shapes

    private static void ValueShapes()
    {
        Reset();
        // The incident: a lost '/' glues the modifier onto the clip name. It passes
        // every character check, so only the grammar gate stops it.
        AnimationValue? bad = AnimationValue.TryParse("move.bsafr:18:36", out string? g1);
        Check("glued modifier is rejected", bad == null && g1 != null, g1);
        Check("the rejection names the corrected spelling",
              g1 != null && g1.Contains("move.bsa/fr:18:36"), g1);

        // The corrected spelling parses, with the modifier in the right place.
        AnimationValue? good = AnimationValue.TryParse("move.bsa/fr:18:36", out string? g2b);
        Check("the corrected spelling parses",
              good != null && good.Shape == AnimShape.Single && g2b == null, g2b);
        AnimationValue? frOk = AnimationValue.TryParse("x.bsa/fr:25:50", out _);
        Check("fr parses as two floats",
              frOk != null && frOk.Fr is { } fr && fr.baseValue == 25 && fr.scaled == 50);
        Check("negative fr parses (reverse playback)",
              AnimationValue.TryParse("x.bsa/fr:-25:50", out _) != null);
        Check("fr with one argument is rejected",
              AnimationValue.TryParse("x.bsa/fr:18", out string? g3) == null && g3 != null, g3);
        Check("unknown modifier is rejected",
              AnimationValue.TryParse("x.bsa/xy:1", out string? g4) == null && g4 != null, g4);
        Check("r parses as two ints",
              AnimationValue.TryParse("x.bsa/fr:25:50/r:0:35", out _) is { R: not null });
        Check("m parses as one int",
              AnimationValue.TryParse("x.bsa/fr:25:50/m:1", out _) is { ModelIndex: 1 });
        Check("twofold parses as a bare flag",
              AnimationValue.TryParse("x.bsa/fr:25:50/twofold", out _) is { Twofold: true });
        Check("over-long clip: name is rejected (32-byte buffer)",
              AnimationValue.TryParse("x.bsa/clip:" + new string('a', 40), out string? g5) == null
              && g5 != null, g5);
        Check("a 31-byte clip: name is accepted",
              AnimationValue.TryParse("x.bsa/clip:" + new string('a', 31), out _) != null);

        // The other three shapes
        Check("/mo parses", AnimationValue.TryParse("/mo", out _) is { Shape: AnimShape.ModelOnly });
        Check("/mo with suffixes parses",
              AnimationValue.TryParse("/mo/r:0:24", out _) is { R: not null });
        Check("/mo with a clip path is rejected",
              AnimationValue.TryParse("x.bsa/mo", out string? g6) == null && g6 != null, g6);
        Check("/fwd pairs parse",
              AnimationValue.TryParse("/fwd:2:rare:1:spare", out _) is { Fwd.Count: 2 });
        Check("/fwd with an odd argument count is rejected",
              AnimationValue.TryParse("/fwd:1", out string? g7) == null && g7 != null, g7);
        Check("/t triples parse",
              AnimationValue.TryParse("/t:1:4:idlemain:1:1:rare", out _) is { Chain.Count: 2 });
        Check("/t with a broken triple is rejected",
              AnimationValue.TryParse("/t:1:4:idlemain:1:1", out string? g8) == null && g8 != null, g8);

        // Typed attachment keys (D019-D022 tables, shared with the rules)
        var att = Load("attachments {\n  0 {\n    omni {\n      key=1/2/3/4\n    }\n  }\n}\n");
        BlockNode? omni = Commands.ResolveBlock(att.Doc, "attachments/0/omni", out _);
        Check("6-component trans refused",
              ValueGuards.Reject(omni, "trans", "1/2/3/4/5/6") != null);
        Check("7-component trans accepted",
              ValueGuards.Reject(omni, "trans", "1/2/3/4/5/6/7") == null);
        Check("time with 3 components refused",
              ValueGuards.Reject(omni, "time", "1/2/3") != null);
        Check("slot out of 0..8 refused",
              ValueGuards.Reject(omni, "slot", "9") != null);
        Check("a boolean flag must be a case-sensitive literal",
              ValueGuards.Reject(omni, "compass", "TRUE") != null);
        Check("a boolean flag accepts 'true'",
              ValueGuards.Reject(omni, "compass", "true") == null);
        Check("a slot-like key outside attachments is not constrained",
              ValueGuards.Reject(Commands.ResolveBlock(att.Doc, ".", out _), "slot", "999") == null);

        // @-event values
        var ev = Load("animations {\n  idle=a.bsa/fr:25:50\n  @idle {\n    1.0?x=\n  }\n}\n");
        BlockNode? atBlock = Commands.ResolveBlock(ev.Doc, "animations/@idle", out _);
        Check("unknown @-event class refused",
              ValueGuards.Reject(atBlock, "1.0?x", "banana/1") != null);
        Check("alpha arity enforced",
              ValueGuards.Reject(atBlock, "1.0?x", "alpha/1") != null);
        Check("alpha/1/2 accepted",
              ValueGuards.Reject(atBlock, "1.0?x", "alpha/1/2") == null);
        Check("cam (payload-less) accepted",
              ValueGuards.Reject(atBlock, "1.0?x", "cam") == null);
        Check("empty @-event value accepted",
              ValueGuards.Reject(atBlock, "1.0?x", "") == null);
    }

    // ------------------------------------------- V2: verified addressing (CAS)

    private static void VerifiedAddressing()
    {
        Reset();
        var s = Load("attachments {\n  0 {\n    omni {\n      slot=1\n      slot=3\n" +
                     "      key=1/2/3/4\n    }\n  }\n}\n");

        // Ambiguous without an index: usage error (PickScalar), not a silent pick.
        Check("ambiguous set without --index is a usage error",
              Commands.CmdSet(s, "attachments/0/omni", "slot=2", Opts(), Out, Err)
              == CliExit.Usage);

        // Indexed but unproven: the positional edit needs the current value.
        Check("indexed set without --expect is refused",
              Commands.CmdSet(s, "attachments/0/omni", "slot=2", Opts(index: 1), Out, Err)
              == CliExit.Rejected);
        Check("the refusal explains what is required",
              Err.ToString().Contains("--expect"), Err.ToString());

        // Wrong proof: the occurrence is not what the caller thinks it is.
        Check("stale --expect is refused",
              Commands.CmdSet(s, "attachments/0/omni", "slot=2",
                              Opts(index: 1, expect: "slot=1"), Out, Err) == CliExit.Rejected);
        Check("the stale refusal names the ACTUAL current value",
              Err.ToString().Contains("is now '3'"), Err.ToString());

        // Correct proof: the edit lands on the intended occurrence only.
        Check("proven --expect edits",
              Commands.CmdSet(s, "attachments/0/omni", "slot=2",
                              Opts(index: 1, expect: "slot=3"), Out, Err) == CliExit.Ok);
        string t = s.Doc.Serialize();
        Check("only the proven occurrence changed",
              t.Contains("slot=1") && t.Contains("slot=2") && !t.Contains("slot=3"), t);

        // rm is verified the same way.
        Check("ambiguous rm without proof is refused",
              Commands.CmdRm(s, "attachments/0/omni", "slot", Opts(index: 0), Out, Err)
              == CliExit.Rejected);
        Check("proven rm removes the intended occurrence",
              Commands.CmdRm(s, "attachments/0/omni", "slot",
                             Opts(index: 0, expect: "slot=1"), Out, Err) == CliExit.Ok);
        Check("the other occurrence survives",
              s.Doc.Serialize().Contains("slot=2") && !s.Doc.Serialize().Contains("slot=1"));
    }

    // ---------------------------------------------- V3: no-new-Error gate

    private static void NoNewErrorGate()
    {
        Reset();
        // An edit that introduces a NEW Error diagnostic is refused even when the
        // value itself has no shape rule (no ValueGuards entry knows main/class).
        // The gate lives in Finalize -- the only writer -- so "nothing was written"
        // is a statement about the FILE, which is what these checks assert.
        string p = Temp("gate");
        try
        {
            File.WriteAllText(p, "main {\n  class=static\n  model=a.bma\n}\n");
            string before = File.ReadAllText(p);

            var s = Commands.TryLoad(p, out _, Err)!;
            Check("set to an unregistered class is refused by the gate",
                  Commands.CmdSet(s, "main", "class=nosuchclass", Opts(), Out, Err) == CliExit.Ok &&
                  Commands.Finalize(s, Opts(), Out, Err) == CliExit.Rejected);
            Check("the gate names the new diagnostic and its citation",
                  Err.ToString().Contains("D003") && Err.ToString().Contains("5.10"), Err.ToString());
            Check("the refusal wrote nothing to disk", File.ReadAllText(p) == before);

            var s2 = Commands.TryLoad(p, out _, Err)!;
            Check("--force writes through and says so",
                  Commands.CmdSet(s2, "main", "class=nosuchclass", Opts(force: true), Out, Err) == CliExit.Ok &&
                  Commands.Finalize(s2, Opts(force: true, apply: true), Out, Err) == CliExit.Ok);
            Check("the forced edit really landed", File.ReadAllText(p).Contains("class=nosuchclass"));
        }
        finally
        {
            File.Delete(p);
            if (File.Exists(p + ".bak")) File.Delete(p + ".bak");
        }

        // A PRE-EXISTING Error must never block an edit: the 8 brace-damaged files
        // stay editable and saveable ( save-guard).
        var dmg = Load("main {\n  class=static\n");     // missing the closing brace
        Check("a brace-damaged file still takes edits",
              Commands.CmdSet(dmg, "main", "class=hero", Opts(), Out, Err) == CliExit.Ok &&
              Commands.Finalize(dmg, Opts(), Out, Err) == CliExit.Ok);

        // A value SHAPE violation is also refused by V1 before the gate runs.
        var v = Load("attachments {\n  0 {\n    omni {\n      trans=0/0/0/0/0/0/1\n    }\n" +
                     "  }\n}\n");
        Check("a wrong-arity trans is refused by the value gate",
              Commands.CmdSet(v, "attachments/0/omni", "trans=1/2/3", Opts(), Out, Err)
              == CliExit.Rejected);
        Check("correcting the arity is allowed",
              Commands.CmdSet(v, "attachments/0/omni", "trans=1/2/3/4/5/6/7", Opts(), Out, Err)
              == CliExit.Ok &&
              Commands.Finalize(v, Opts(), Out, Err) == CliExit.Ok);
    }
}
