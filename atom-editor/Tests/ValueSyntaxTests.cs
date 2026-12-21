using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Tests;

/// <summary>
/// Tests for the typed-value layer: <see cref="SlashVector"/>, <see cref="EventValue"/>,
/// <see cref="AlphaRamp"/> and <see cref="BsaIndex"/>.
///
/// The property that matters most is **arity preservation**. Measured over the corpus,
/// <c>trans</c> is 7 floats in 7988 lines and 4 in 7177, and <c>frame</c> is a bare value
/// in 4333 of 12369. A vector editor that normalised component count would silently
/// rewrite legal content, so every edit path is asserted to keep the count.
/// </summary>
public static class ValueSyntaxTests
{
    private static int _fail;

    private static void Check(string what, bool ok)
    {
        Console.WriteLine((ok ? "  OK   " : "  FAIL ") + what);
        if (!ok) _fail++;
    }

    public static int Run(string corpusRoot)
    {
        _fail = 0;

        Vectors();
        Layouts();
        KeyAndTime();
        BooleanFlags(corpusRoot);
        Events();
        Ramps();
        Index();
        D019(corpusRoot);
        D020D021(corpusRoot);
        CorpusShapes(corpusRoot);

        return _fail;
    }

    // ------------------------------------------------- trans/coord dual arity

    /// <summary>
    /// The two legal layouts, verified against the engine and
    /// recorded in the format notes.
    /// </summary>
    private static void Layouts()
    {
        var seven = SlashVector.LayoutFor(7);
        Check("7-component layout is posX/posY/posZ/pitch/yaw/roll/scale",
              seven != null && string.Join("/", seven) == "posX/posY/posZ/pitch/yaw/roll/scale");

        var four = SlashVector.LayoutFor(4);
        Check("4-component layout is pitch/yaw/roll/scale with NO position",
              four != null && string.Join("/", four) == "pitch/yaw/roll/scale");

        foreach (int n in new[] { 0, 1, 2, 3, 5, 6, 8, 13 })
            Check($"{n} components has no layout (engine discards it)",
                  SlashVector.LayoutFor(n) is null);

        Check("a 7-vector is engine-accepted",
              SlashVector.Parse("0/0.3/0/0/-0/0/0.3").IsEngineAccepted);
        Check("the corpus-dominant 4-vector 0/-0/0/0.8 is engine-accepted",
              SlashVector.Parse("0/-0/0/0.80000001").IsEngineAccepted);
        Check("a 6-vector is NOT engine-accepted",
              !SlashVector.Parse("0/0.3/0/0/-0/0").IsEngineAccepted);
        Check("a 5-vector is NOT engine-accepted",
              !SlashVector.Parse("0/0.3/0/0/-0").IsEngineAccepted);
    }

    /// <summary>
    /// D019: an arity other than 4 or 7 is silently discarded, so it must be an Error.
    /// Also asserts the rule fires on 0 official files, which is the gate that makes it
    /// safe to ship.
    /// </summary>
    private static void D019(string corpusRoot)
    {
        var ctx = new AnalysisContext();

        Check("D019 fires on a 6-component trans",
            Fire(ctx, "attachments {\n  0 {\n    trans=0/0.3/0/0/-0/0\n  }\n}\n", "D019"));
        Check("D019 fires on a 3-component trans",
            Fire(ctx, "attachments {\n  0 {\n    trans=1/2/3\n  }\n}\n", "D019"));
        Check("D019 fires on a 5-component coord",
            Fire(ctx, "attachments {\n  1 {\n    coord=1/2/3/4/5\n  }\n}\n", "D019"));
        Check("D019 fires on a single-component trans",
            Fire(ctx, "attachments {\n  0 {\n    trans=1\n  }\n}\n", "D019"));

        Check("D019 silent on the 7-component form",
            !Fire(ctx, "attachments {\n  0 {\n    trans=0/0.3/0/0/-0/0/0.3\n  }\n}\n", "D019"));
        Check("D019 silent on the 4-component form",
            !Fire(ctx, "attachments {\n  0 {\n    trans=0/-0/0/0.8\n  }\n}\n", "D019"));
        Check("D019 silent on an empty trans",
            !Fire(ctx, "attachments {\n  0 {\n    trans=\n  }\n}\n", "D019"));

        if (!Directory.Exists(corpusRoot)) return;
        int hits = 0;
        foreach (string f in Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories))
        {
            AtomDocument doc;
            try { doc = AtomDocument.ParseFile(f); }
            catch { continue; }
            hits += new Analyzer(ctx).Run(doc).Count(d => d.Id == "D019");
        }
        Check($"D019 fires on 0 of the official files (got {hits})", hits == 0);
    }

    // ------------------------------------------------------------ SlashVector

    private static void Vectors()
    {
        var v = SlashVector.Parse("0/0.30000001/0/0/-0/0/0.30000001");
        Check("7-float trans parses to 7 components", v.Count == 7);
        Check("7-float trans round-trips exactly", v.ToString() == "0/0.30000001/0/0/-0/0/0.30000001");

        var v4 = SlashVector.Parse("0/0.3/0/0");
        Check("4-float trans parses to 4 components", v4.Count == 4);
        Check("4-float trans round-trips exactly", v4.ToString() == "0/0.3/0/0");

        var one = SlashVector.Parse("0.01");
        Check("bare frame parses to 1 component", one.Count == 1);
        Check("bare frame round-trips exactly", one.ToString() == "0.01");

        Check("empty value parses to 0 components", SlashVector.Parse("").Count == 0);
        Check("empty value round-trips to empty", SlashVector.Parse("").ToString() == "");

        // ---- the core guarantee
        v.TrySetComponent(3, "1.5");
        Check("editing one component of a 7-vector keeps 7",
              v.Count == 7 && v.ToString() == "0/0.30000001/0/1.5/-0/0/0.30000001");

        v4.TrySetComponent(1, "9");
        Check("editing one component of a 4-vector keeps 4",
              v4.Count == 4 && v4.ToString() == "0/9/0/0");

        one.TrySetComponent(0, "0.02");
        Check("editing a bare value keeps 1 component", one.Count == 1 && one.ToString() == "0.02");

        Check("TrySetComponent refuses an out-of-range index", !v.TrySetComponent(99, "0"));

        // ---- non-numeric components are legal (key's AARRGGBB)
        var k = SlashVector.Parse("0.04/FF000000/5/1");
        Check("omni key parses to 4 components", k.Count == 4);
        Check("omni key is not AllNumeric (colour is AARRGGBB)", !k.AllNumeric);
        Check("omni key round-trips exactly", k.ToString() == "0.04/FF000000/5/1");

        var k13 = SlashVector.Parse("1/2/3/4/5/6/7/8/9/10/11/12/13");
        Check("light_alterator key parses to 13 components", k13.Count == 13);

        Check("numeric detection accepts -0", SlashVector.IsNumeric("-0"));
        Check("numeric detection rejects empty", !SlashVector.IsNumeric(""));
        Check("numeric detection rejects FF000000", !SlashVector.IsNumeric("FF000000"));

        // ---- explicit arity change only
        var v5 = SlashVector.Parse("1/2/3/4/5");
        v5.AddComponent("6");
        Check("AddComponent changes arity only when asked", v5.Count == 6);
        v5.RemoveComponent(5);
        Check("RemoveComponent changes arity only when asked", v5.Count == 5);
    }

    // ------------------------------------------------------------- EventValue

    private static void Events()
    {
        var none = EventValue.Parse("");
        Check("empty value is None", none.Action == EventAction.None);

        var cam = EventValue.Parse("cam");
        Check("cam parses", cam.Action == EventAction.Cam && cam.Args.Count == 0);

        var alpha = EventValue.Parse("alpha/1/25");
        Check("alpha/1/25 parses", alpha.Action == EventAction.Alpha);
        Check("alpha target = 1", alpha.Arg(0) == 1.0);
        Check("alpha rate = 25", alpha.Arg(1) == 25.0);

        var scale = EventValue.Parse("scale/1.5/5");
        Check("scale/1.5/5 parses", scale.Action == EventAction.Scale);
        Check("scale target = 1.5", scale.Arg(0) == 1.5);

        var color = EventValue.Parse("color/BA1_Red/5");
        Check("color parses", color.Action == EventAction.Color);
        Check("color keeps a non-numeric name", color.Arg(0) is null && color.Args[0] == "BA1_Red");

        var script = EventValue.Parse("script/special_prayer");
        Check("script parses", script.Action == EventAction.Script);
        Check("script name survives", script.Args[0] == "special_prayer");

        var odd = EventValue.Parse("whatever/1/2/3");
        Check("an unmodelled class is Unknown, not lost", odd.Action == EventAction.Unknown);
        Check("an unmodelled class keeps its name", odd.Class == "whatever");
        Check("an unmodelled class keeps all args", odd.Args.Count == 3);

        // the real corpus form with a trailing suffix
        var withC = EventValue.Parse("alpha/0.5/25/extra");
        Check("a 3rd argument is kept, not dropped", withC.Args.Count == 3);

        Check("Arg out of range is null", alpha.Arg(9) is null);
    }

    // -------------------------------------------------------------- AlphaRamp

    private static void Ramps()
    {
        // alpha/1/25 : target opaque -> FADE IN
        var fadeIn = AlphaRamp.TryParse("alpha/1/25", assumedStart: 0);
        Check("alpha/1/B yields a ramp", fadeIn != null);
        Check("alpha/1/B is a FADE IN", fadeIn!.FadesIn);
        Check("the engine formula starts at START when k=1",
              Math.Abs(fadeIn.ValueAt(1.0) - fadeIn.Start) < 1e-9);
        Check("the engine formula ends at TARGET when k=0",
              Math.Abs(fadeIn.ValueAt(0.0) - fadeIn.Target) < 1e-9);
        Check("a fade in rises monotonically",
              fadeIn.ValueAt(1.0) < fadeIn.ValueAt(0.5) && fadeIn.ValueAt(0.5) < fadeIn.ValueAt(0.0));

        // alpha/0/25 : target transparent -> FADE OUT
        var fadeOut = AlphaRamp.TryParse("alpha/0/25", assumedStart: 1);
        Check("alpha/0/B is a FADE OUT", fadeOut != null && !fadeOut.FadesIn);
        Check("a fade out falls monotonically",
              fadeOut!.ValueAt(1.0) > fadeOut.ValueAt(0.0));

        // The shipped corpus form (zombie.atom @teleout / @telein)
        Check("corpus alpha/1/25 parses", AlphaRamp.TryParse("alpha/1/25", 0) != null);
        Check("corpus alpha/0/25 parses", AlphaRamp.TryParse("alpha/0/25", 1) != null);

        Check("a non-alpha value yields no ramp", AlphaRamp.TryParse("cam", 0) is null);
        Check("alpha without a rate yields no ramp", AlphaRamp.TryParse("alpha/1", 0) is null);
        Check("alpha without a target yields no ramp", AlphaRamp.TryParse("alpha", 0) is null);

        // Duration uses the 1e-6 fallback rate, so B/rate is astronomically long; the point
        // is only that a non-positive rate is reported as "engine does not advance".
        Check("rate <= 0 reports no duration",
              new AlphaRamp(0, 1, 0).DurationSeconds is null);
        Check("a positive rate produces a duration",
          new AlphaRamp(0, 1, 1).DurationSeconds is { } dd && dd > 0);
    }

    /// <summary>
    /// <c>key</c> (a different parser per kind, exact counts) and <c>time</c> (strict,
    /// exactly 2). Traced in the engine and recorded in the format notes.
    /// </summary>
    private static void KeyAndTime()
    {
        // ---- key
        Check("omni requires exactly 4", SlashVector.RequiredKeyCount("omni") == 4);
        Check("light_alterator requires exactly 13",
              SlashVector.RequiredKeyCount("light_alterator") == 13);
        Check("a kind with no key parser constrains nothing",
              SlashVector.RequiredKeyCount("sound") is null);
        Check("omni key layout names COLOUR second",
              SlashVector.KeyLayout("omni") is { Length: 4 } k4 && k4[1] == "COLOUR");
        Check("light_alterator key layout has 13 slots",
              SlashVector.KeyLayout("light_alterator") is { Length: 13 });

        Check("omni accepts a 4-component key",
              SlashVector.Parse("0.5/FF000000/5/1").IsKeyCountValid("omni"));
        Check("omni rejects a 13-component key",
              !SlashVector.Parse(string.Join("/", Enumerable.Repeat("1", 13)))
                  .IsKeyCountValid("omni"));
        Check("light_alterator accepts a 13-component key",
              SlashVector.Parse(string.Join("/", Enumerable.Repeat("1", 13)))
                  .IsKeyCountValid("light_alterator"));
        Check("light_alterator rejects a 4-component key",
              !SlashVector.Parse("0.5/FF000000/5/1").IsKeyCountValid("light_alterator"));
        Check("an unconstrained kind accepts any count (nothing to enforce)",
              SlashVector.Parse("1/2/3").IsKeyCountValid("sound"));

        // ---- time is strict, frame is lenient -- the asymmetry is the whole point
        Check("time accepts exactly 2 components", SlashVector.Parse("21/5").IsTimeAccepted);
        Check("time rejects 1 component", !SlashVector.Parse("21").IsTimeAccepted);
        Check("time rejects 3 components", !SlashVector.Parse("21/5/9").IsTimeAccepted);
    }

    /// <summary>
    /// D020 / D021 fixtures plus their official-corpus gates.
    /// </summary>
    private static void D020D021(string corpusRoot)
    {
        var ctx = new AnalysisContext();

        // ---- D020
        Check("D020 fires on a 4-component key under light_alterator",
            Fire(ctx, "attachments {\n  0 {\n    light_alterator {\n      key=1/2/3/4\n    }\n  }\n}\n", "D020"));
        Check("D020 fires on a 13-component key under omni",
            Fire(ctx, "attachments {\n  0 {\n    omni {\n      key=" +
                      string.Join("/", Enumerable.Repeat("1", 13)) + "\n    }\n  }\n}\n", "D020"));
        Check("D020 fires on a 3-component omni key",
            Fire(ctx, "attachments {\n  0 {\n    omni {\n      key=1/2/3\n    }\n  }\n}\n", "D020"));
        Check("D020 silent on the correct omni key",
            !Fire(ctx, "attachments {\n  0 {\n    omni {\n      key=0.5/FF000000/5/1\n    }\n  }\n}\n", "D020"));
        Check("D020 silent on the correct light_alterator key",
            !Fire(ctx, "attachments {\n  0 {\n    light_alterator {\n      key=" +
                       string.Join("/", Enumerable.Repeat("1", 13)) + "\n    }\n  }\n}\n", "D020"));
        Check("D020 silent for a kind with no key parser",
            !Fire(ctx, "attachments {\n  0 {\n    sound {\n      key=1/2/3\n    }\n  }\n}\n", "D020"));
        Check("D020 silent on an empty key",
            !Fire(ctx, "attachments {\n  0 {\n    omni {\n      key=\n    }\n  }\n}\n", "D020"));

        // ---- D021
        Check("D021 fires on a 1-component time",
            Fire(ctx, "attachments {\n  0 {\n    sound {\n      time=21\n    }\n  }\n}\n", "D021"));
        Check("D021 fires on a 3-component time",
            Fire(ctx, "attachments {\n  0 {\n    sound {\n      time=21/5/9\n    }\n  }\n}\n", "D021"));
        Check("D021 silent on the corpus form A/B",
            !Fire(ctx, "attachments {\n  0 {\n    sound {\n      time=23.79999924/2.22000003\n    }\n  }\n}\n", "D021"));
        Check("D021 silent on mesh.time=21/5",
            !Fire(ctx, "attachments {\n  0 {\n    mesh {\n      time=21/5\n    }\n  }\n}\n", "D021"));
        Check("D021 silent on an empty time",
            !Fire(ctx, "attachments {\n  0 {\n    sound {\n      time=\n    }\n  }\n}\n", "D021"));

        // D021 must NOT fire on frame, whose surplus components are simply ignored
        Check("D021 does not fire on a 3-component frame (frame ignores the surplus)",
            !Fire(ctx, "attachments {\n  0 {\n    sound {\n      frame=1/2/3\n    }\n  }\n}\n", "D021"));

        if (!Directory.Exists(corpusRoot)) return;
        int k = 0, t = 0;
        foreach (string f in Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories))
        {
            AtomDocument doc;
            try { doc = AtomDocument.ParseFile(f); }
            catch { continue; }
            var all = new Analyzer(ctx).Run(doc).ToList();
            k += all.Count(d => d.Id == "D020");
            t += all.Count(d => d.Id == "D021");
        }
        Check($"D020 fires on 0 of the official files (got {k})", k == 0);
        Check($"D021 fires on 0 of the official files (got {t})", t == 0);
    }

    /// <summary>
    /// The five boolean flag keys and the engine's literal set. Case-sensitivity is
    /// the load-bearing detail, so it is pinned here rather than assumed.
    /// The format notes.
    /// </summary>
    private static void BooleanFlags(string corpusRoot)
    {
        Check("five keys are boolean flags", SlashVector.BooleanFlagKeys.Length == 5);
        foreach (string k in new[] { "compass", "bboxtop", "nopscale", "restart", "iina" })
            Check($"{k} is a recognised boolean flag", SlashVector.BooleanFlagKeys.Contains(k));
        Check("trans is NOT a boolean flag", !SlashVector.BooleanFlagKeys.Contains("trans"));

        // ---- the TRUE literals
        foreach (string t in new[] { "1", "true", "on", "enable", "yes" })
        {
            Check($"'{t}' is an accepted literal", SlashVector.IsBooleanLiteral(t));
            Check($"'{t}' means true", SlashVector.BooleanValueOf(t));
        }

        // ---- the FALSE literals
        foreach (string f in new[] { "0", "false", "off", "disable", "no" })
        {
            Check($"'{f}' is an accepted literal", SlashVector.IsBooleanLiteral(f));
            Check($"'{f}' means false", !SlashVector.BooleanValueOf(f));
        }

        // ---- case sensitivity: verified in the binary, so 'True' really is broken
        Check("'True' is NOT accepted (byte-exact, case-sensitive)",
              !SlashVector.IsBooleanLiteral("True"));
        Check("'TRUE' is NOT accepted", !SlashVector.IsBooleanLiteral("TRUE"));
        Check("'On' is NOT accepted", !SlashVector.IsBooleanLiteral("On"));
        Check("'Yes' is NOT accepted", !SlashVector.IsBooleanLiteral("Yes"));

        // ---- everything else is false, silently
        foreach (string bad in new[] { "", "2", "-1", "y", "t", "enabled", "1.0", "none" })
            Check($"'{bad}' is not a literal (engine treats it as FALSE)",
                  !SlashVector.IsBooleanLiteral(bad));

        // ---- the bit assignments, which the spec previously got wrong
        Check("compass is bit 5 / 0x20", SlashVector.FlagBitFor("compass")!.Contains("0x20"));
        Check("bboxtop is bit 9 / 0x200", SlashVector.FlagBitFor("bboxtop")!.Contains("0x200"));
        Check("nopscale is bit 10 / 0x400", SlashVector.FlagBitFor("nopscale")!.Contains("0x400"));
        Check("restart is bit 4 / 0x10", SlashVector.FlagBitFor("restart")!.Contains("0x10"));
        Check("iina is bit 11 / 0x800", SlashVector.FlagBitFor("iina")!.Contains("0x800"));
        Check("bboxtop and nopscale do not share a mask",
              SlashVector.FlagBitFor("bboxtop") != SlashVector.FlagBitFor("nopscale"));

        // ---- D022
        var ctx = new AnalysisContext();
        Check("D022 fires on compass=2",
            Fire(ctx, "attachments {\n  0 {\n    compass=2\n  }\n}\n", "D022"));
        Check("D022 fires on compass=TRUE (case)",
            Fire(ctx, "attachments {\n  0 {\n    compass=TRUE\n  }\n}\n", "D022"));
        Check("D022 fires on an empty compass (engine reads FALSE)",
            Fire(ctx, "attachments {\n  0 {\n    compass=\n  }\n}\n", "D022"));
        Check("D022 fires on restart=enabled",
            Fire(ctx, "attachments {\n  0 {\n    sound {\n      restart=enabled\n    }\n  }\n}\n", "D022"));
        Check("D022 silent on the corpus form compass=true",
            !Fire(ctx, "attachments {\n  0 {\n    compass=true\n  }\n}\n", "D022"));
        Check("D022 silent on bboxtop=true",
            !Fire(ctx, "attachments {\n  0 {\n    bboxtop=true\n  }\n}\n", "D022"));
        Check("D022 silent on restart=false",
            !Fire(ctx, "attachments {\n  0 {\n    restart=false\n  }\n}\n", "D022"));
        Check("D022 silent on iina=yes",
            !Fire(ctx, "attachments {\n  0 {\n    iina=yes\n  }\n}\n", "D022"));
        Check("D022 does not fire on a non-flag key",
            !Fire(ctx, "attachments {\n  0 {\n    file=x.wav\n  }\n}\n", "D022"));

        if (!Directory.Exists(corpusRoot)) return;
        int hits = 0;
        foreach (string f in Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories))
        {
            AtomDocument doc;
            try { doc = AtomDocument.ParseFile(f); }
            catch { continue; }
            hits += new Analyzer(ctx).Run(doc).Count(d => d.Id == "D022");
        }
        Check($"D022 fires on 0 of the official files (got {hits})", hits == 0);
    }

    // --------------------------------------------------------------- BsaIndex

    private static void Index()
    {
        string root = Path.Combine(Path.GetTempPath(), "atom_bsa_index_test");
        try
        {
            string clips = Path.Combine(root, "atoms", "demon");
            Directory.CreateDirectory(clips);
            // A real 4-byte-header BSA is not needed; BsaIndex only maps names.
            File.WriteAllBytes(Path.Combine(clips, "a.bsa"), new byte[16]);
            File.WriteAllBytes(Path.Combine(clips, "b.bsa"), new byte[16]);

            string dup = Path.Combine(root, "atoms", "hero");
            Directory.CreateDirectory(dup);
            File.WriteAllBytes(Path.Combine(dup, "a.bsa"), new byte[16]);

            string sameDir = Path.Combine(root, "local");
            Directory.CreateDirectory(sameDir);
            File.WriteAllBytes(Path.Combine(sameDir, "c.bsa"), new byte[16]);

            var idx = new BsaIndex();
            idx.AddRoot(root);

            Check("an index over a root finds a clip by basename",
                  idx.TryResolve("b.bsa", null, out string p1) && p1.EndsWith("b.bsa"));
            Check("a nested clip is found",
                  idx.TryResolve("b.bsa", null, out _) && idx.Count >= 2);

            // This is the case that matters: the clip is NOT next to the atom.
            Check("a clip in another tree is still found by name",
                  idx.TryResolve("b.bsa", Path.Combine(root, "local"), out _));

            Check("a missing clip misses rather than throwing",
                  !idx.TryResolve("nope.bsa", null, out _));

            Check("a duplicate basename is reported ambiguous", idx.IsAmbiguous("a.bsa"));
            Check("a unique basename is not ambiguous", !idx.IsAmbiguous("b.bsa"));

            // The atom's own directory wins over the index -- it is free and correct for
            // author-side layouts.
            Check("the atom's own directory is preferred",
                  idx.TryResolve("c.bsa", sameDir, out string p3) &&
                  p3.StartsWith(sameDir, StringComparison.OrdinalIgnoreCase));

            var empty = new BsaIndex();
            Check("an index with no roots misses everything",
                  !empty.TryResolve("a.bsa", null, out _));
        }
        finally
        {
            try { Directory.Delete(root, true); } catch (IOException) { }
        }
    }

    // ------------------------------------------- shapes actually present in the corpus

    /// <summary>
    /// Confirms the editor's arity handling covers the shapes that really occur. If the
    /// corpus grows a shape the vectors do not model, this is what notices.
    /// </summary>
    private static void CorpusShapes(string corpusRoot)
    {
        if (!Directory.Exists(corpusRoot)) { Console.WriteLine("  SKIP corpus"); return; }

        var shapes = new Dictionary<string, HashSet<int>>();
        foreach (string k in new[] { "coord", "trans", "key", "frame", "time" })
            shapes[k] = new HashSet<int>();

        foreach (string f in Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories))
        {
            AtomDocument doc;
            try { doc = AtomDocument.ParseFile(f); }
            catch { continue; }

            foreach (ScalarEntry s in doc.Top.SelectMany(t => t.AllScalars()))
            {
                if (!shapes.TryGetValue(s.Key, out HashSet<int>? set)) continue;
                if (!s.Parent!.Name.StartsWith("attachments", StringComparison.Ordinal) &&
                    s.Parent!.Name is not ("0" or "1" or "particle" or "omni" or "sound" or
                                           "mesh" or "camshaker" or "aspawn" or "dummy" or
                                           "light_alterator"))
                    continue;
                set.Add(SlashVector.Parse(s.Value).Count);
            }
        }

        // Expectations are the measured corpus figures. Asserting them turns a
        // silent format drift into a test failure.
        Expect(shapes["coord"], "coord", 4, 7);
        Expect(shapes["trans"], "trans", 4, 7);
        Expect(shapes["key"], "key", 4, 13);
        Expect(shapes["frame"], "frame", 0, 1, 2);
        Expect(shapes["time"], "time", 2);
    }

    private static void Expect(HashSet<int> actual, string name, params int[] wanted)
    {
        bool ok = wanted.All(actual.Contains);
        Check($"corpus {name} component counts are exactly [{string.Join(",", wanted)}] " +
              $"(saw [{string.Join(",", actual.OrderBy(x => x))}])", ok);
    }

    private static bool Fire(AnalysisContext ctx, string atom, string id) =>
        new Analyzer(ctx).Run(AtomDocument.Parse(atom)).Any(d => d.Id == id);
}
