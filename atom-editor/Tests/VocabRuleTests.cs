using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Tests;

/// <summary>
/// Coverage tests for D009 / D010 / D018.
///
/// The decisive property is not "the rule fires on a bad file" -- that is easy. It is
/// **the rule does not fire on the official corpus**, because the official content is
/// known-good and shipped. A vocabulary rule that flags shipped content is worse than no
/// rule: it teaches the user to ignore the warning.
///
/// The expected numbers were measured independently in Python before the rules were
/// written, and they cross-validate three figures already recorded in
/// Corpus figures (244/82/68 script_calccells, 67/22/6 warning).
/// </summary>
public static class VocabRuleTests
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

        FixtureTests();
        CorpusTests(corpusRoot);

        return _fail;
    }

    // ------------------------------------------------------- positive fixtures

    /// <summary>Each rule must fire on a bad file and stay silent on the fixed one.</summary>
    private static void FixtureTests()
    {
        var ctx = Ctx();

        // ---- D009
        Check("D009 fires on an unknown Lua function",
            Fire(ctx, "arena_params {\n  a {\n    script_calccells=no_such_function_xyz\n  }\n}\n",
                  "D009"));
        Check("D009 silent on a known function",
            !Fire(ctx, "arena_params {\n  a {\n    script_calccells=calccells_totem\n  }\n}\n",
                   "D009"));
        Check("D009 silent on an EMPTY value (legal: means no script)",
            !Fire(ctx, "arena_params {\n  a {\n    script_calccells=\n  }\n}\n", "D009"));
        Check("D009 silent when the vocabulary is absent (must not flag everything)",
            !Fire(new AnalysisContext(),
                   "arena_params {\n  a {\n    script_calccells=calccells_totem\n  }\n}\n", "D009"));

        // : 14 of the 244 corpus lines sit under a top-level spirit{}
        Check("D009 also checks the spirit{} route",
            Fire(ctx, "spirit {\n  a {\n    script_calccells=no_such_function_xyz\n  }\n}\n", "D009"));

        // ---- D010
        Check("D010 fires on an unknown localisation key",
            Fire(ctx, "arena_params {\n  a {\n    warning=sw_totally_made_up\n  }\n}\n", "D010"));
        Check("D010 silent on a known key (sw_long is in eng_units_specials.lng)",
            !Fire(ctx, "arena_params {\n  a {\n    warning=sw_long\n  }\n}\n", "D010"));
        Check("D010 silent on an EMPTY value (legal: suppresses the message)",
            !Fire(ctx, "arena_params {\n  a {\n    warning=\n  }\n}\n", "D010"));
        Check("D010 silent when the vocabulary is absent",
            !Fire(new AnalysisContext(),
                   "arena_params {\n  a {\n    warning=sw_long\n  }\n}\n", "D010"));

        // ---- D018
        Check("D018 fires on a prefetch nothing references",
            Fire(ctx,
                "animations {\n  idle=a.bsa/fr:25:50\n}\nprefetch {\n  unused.bsa=file\n}\n", "D018"));
        Check("D018 silent when the animation references it",
            !Fire(ctx,
                   "animations {\n  idle=a.bsa/fr:25:50\n}\nprefetch {\n  a.bsa=file\n}\n", "D018"));
        CheckSilent(ctx,
                   "animations {\n  idle=models/a.bsa/fr:25:50\n}\nprefetch {\n  a.bsa=file\n}\n",
                   "D018", "D018 silent when the animation references it by basename only");
        CheckSilent(ctx,
                   "animations {\n  idle=models/a.bsa/fr:25:50\n}\nprefetch {\n  models/a.bsa=file\n}\n",
                   "D018", "D018 silent on a full path that matches");

        // : non-.bsa prefetch entries are legitimate and must never be flagged
        Check("D018 ignores .ptb entries (corpus prefetches every hot type)",
            !Fire(ctx,
                   "animations {\n  idle=a.bsa/fr:25:50\n}\nprefetch {\n  fire.ptb=file\n  tex.dds=file\n}\n",
                   "D018"));
        Check("D018 ignores .bma entries",
            !Fire(ctx,
                   "animations {\n  idle=a.bsa/fr:25:50\n}\nprefetch {\n  unit.bma=file\n}\n", "D018"));

        // /twofold is only a flag byte at +0x34; it does NOT rename the file, so a
        // prefetch of the "2" variant really is dead. This is the phoenix_2contra.bsa case.
        Check("D018 fires when only the 2-variant is prefetched (the twofold case)",
            Fire(ctx,
                "animations {\n  clock2=phoenix_clock.bsa/fr:25:50/twofold\n}\n" +
                "prefetch {\n  phoenix_2clock.bsa=file\n}\n", "D018"));
    }

    // -------------------------------------------------- official corpus (the gate)

    private static void CorpusTests(string corpusRoot)
    {
        if (!Directory.Exists(corpusRoot)) { Console.WriteLine("  SKIP corpus"); return; }

        var ctx = Ctx();
        var d9 = new List<string>();
        var d10 = new List<string>();
        var d18 = new List<string>();
        var d18Files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var d18Keys = new List<string>();
        int calccellsLines = 0, warningLines = 0;

        foreach (string f in Directory.GetFiles(corpusRoot, "*.atom",
                                                 SearchOption.AllDirectories))
        {
            AtomDocument doc;
            try { doc = AtomDocument.ParseFile(f); }
            catch { continue; }

            // Reproduce the spec's counts so a drift in the parser shows up here.
            foreach (BlockNode top in doc.Top)
                foreach (ScalarEntry s in top.AllScalars())
                {
                    if (s.Key == "script_calccells") { calccellsLines++; }
                    else if (s.Key == "warning") { warningLines++; }
                }

            foreach (Diagnostic d in new Analyzer(ctx).Run(doc))
            {
                if (d.Id == "D009") d9.Add(Path.GetFileName(f) + ": " + d.Message);
                else if (d.Id == "D010") d10.Add(Path.GetFileName(f) + ": " + d.Message);
                else if (d.Id == "D018")
                {
                    d18.Add(Path.GetFileName(f) + ": " + d.Message);
                    d18Files.Add(Path.GetFileName(f));
                    d18Keys.Add(Path.GetFileName(f) + "|" + FirstQuoted(d.Message));
                }
            }
        }

        // Independently measured in Python; these three also match
        //  (244 / 82 distinct / 68 empty) and  (67 / 22 / 6).
        Check($"corpus script_calccells lines = 244, got {calccellsLines}",
              calccellsLines == 244);
        Check($"corpus warning lines = 67, got {warningLines}",
              warningLines == 67);

        // THE gate: shipped content must not be flagged.
        Check($"D009 fires on 0 of the official files (got {d9.Count})", d9.Count == 0);
        foreach (string s in d9.Take(10)) Console.WriteLine("         " + s);
        Check($"D010 fires on 0 of the official files (got {d10.Count})", d10.Count == 0);
        foreach (string s in d10.Take(10)) Console.WriteLine("         " + s);

        // D018 is EXPECTED to fire on official content: 231 dead .bsa entries across 52
        // files. This is a real authoring wart the spec documents as F6 -- the clearest
        // example is phoenix.atom, which pins phoenix_2clock.bsa and phoenix_2contra.bsa
        // while its animations only reference phoenix_clock.bsa with a /twofold flag
        // (twofold is a flag byte at +0x34; it does not rename the file, 
        //
        // The 231/52 figures were cross-checked against an independent Python scanner;
        // the two agree exactly. A count guard, not a zero guard.
        Check($"D018 fires on 231 official entries (measured), got {d18.Count}",
              d18.Count == 231);
        Check($"D018 affects 52 official files (measured), got {d18Files.Count}",
              d18Files.Count == 52);

        Console.WriteLine($"  vocabulary: {ctx.VocabularySource}");

        // Dump the D018 verdict so this implementation can be diffed against the
        // independent Python scanner. Set ATOM_EDITOR_DUMP_D018=<path>.
        string? dump = Environment.GetEnvironmentVariable("ATOM_EDITOR_DUMP_D018");
        if (!string.IsNullOrEmpty(dump))
            File.WriteAllLines(dump, d18Keys.OrderBy(x => x, StringComparer.Ordinal));
    }

    // ------------------------------------------------------------------ helpers

    private static AnalysisContext Ctx()
    {
        var ctx = new AnalysisContext();
        VocabLoader.SeedBaked(ctx);
        return ctx;
    }

    private static bool Fire(AnalysisContext ctx, string atom, string id) =>
        new Analyzer(ctx).Run(AtomDocument.Parse(atom)).Any(d => d.Id == id);

    /// <summary>When a "must be silent" fixture actually fires, show what fired.</summary>
    private static void CheckSilent(AnalysisContext ctx, string atom, string id, string what)
    {
        var hits = new Analyzer(ctx).Run(AtomDocument.Parse(atom)).Where(d => d.Id == id).ToList();
        Check(what, hits.Count == 0);
        foreach (Diagnostic d in hits) Console.WriteLine("         unexpected: " + d.Message);
    }

    /// <summary>The single-quoted token inside a message, for diffing two implementations.</summary>
    private static string FirstQuoted(string s)
    {
        int a = s.IndexOf('\'');
        if (a < 0) return s;
        int b = s.IndexOf('\'', a + 1);
        return b < 0 ? s : s.Substring(a + 1, b - a - 1);
    }
}
