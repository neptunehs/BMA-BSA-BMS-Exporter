using System;
using System.IO;
using System.Linq;
using AtomEditor.Core;
using AtomEditor.Rules;
// Deliberately no reference to AtomEditor.App: the mutation paths under test live in
// Core, which is UI-free. Keeping the test harness WinForms-free is what lets it stay
// a fast console project.

namespace AtomEditor.Tests;

/// <summary>
/// Loads a real corpus file, exercises the edits the UI performs (set Value, AddScalar,
/// AddBlock, RemoveBlock), and asserts the text survives re-parse.
/// Covers the mutation paths the WinForms panels call.
/// </summary>
public static class MutationTests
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
        string src = Path.Combine(corpusRoot, "data", "archdemon.atom");
        if (!File.Exists(src)) { Console.WriteLine("  SKIP (corpus absent)"); return 0; }

        string original = File.ReadAllText(src);

        // ---- set an existing scalar (what a text box LostFocus does)
        var doc = AtomDocument.ParseFile(src);
        var main = doc.TopBlock("main");
        var cls = main.Scalar("class");
        cls.Value = "static";
        cls.Commit();
        string t1 = doc.Serialize();
        Check("SetValue+Commit reaches the text",
              t1.Contains("class=static") && !t1.Contains("class=chesspiece"));

        // ---- add a scalar to a block (AddScalar)
        var added = main.AddScalar("zz_probe", "7");
        Check("AddScalar returns an entry", added != null);
        string t2 = doc.Serialize();
        Check("AddScalar writes the line", t2.Contains("zz_probe=7"));
        Check("AddScalar places it inside the block",
              t2.IndexOf("zz_probe=7") > t2.IndexOf("main {"));

        // ---- remove it again (RemoveScalar)
        Check("RemoveScalar reports success", main.RemoveScalar(added));
        string t3 = doc.Serialize();
        Check("RemoveScalar drops the line", !t3.Contains("zz_probe=7"));

        // ---- add a whole block (AddBlock), as the arena_bonuses UI would
        var ab = doc.TopBlock("arena_params").Block("arena_bonuses");
        Check("arena_bonuses found", ab != null);
        if (ab != null)
        {
            int before = ab.Blocks.Count();
            // archdemon.atom already has bonuses 1 and 2, so the next contiguous
            // number is 3 ( Adding "2" again must be rejected by D005 --
            // which is exactly what the negative case below asserts.
            var nb = ab.AddBlock("3", ("logbits", "sea"), ("attack", "20"));
            Check("AddBlock increases child count", ab.Blocks.Count() == before + 1);
            string t4 = doc.Serialize();
            Check("AddBlock writes name + entries",
                  t4.Contains("3 {") && t4.Contains("logbits=sea") && t4.Contains("attack=20"));

            // D005 must stay silent: 1, 2, 3 is contiguous from 1.
            var d5 = new Analyzer(new AnalysisContext()).Run(AtomDocument.Parse(t4));
            Check("D005 silent on contiguous 1,2,3", !d5.Any(x => x.Id == "D005"));

            // ...and must fire on a duplicate, which is the bug this test caught
            // when it first added "2" by mistake.
            var dup = ab.AddBlock("3", ("logbits", "sea2"), ("attack", "21"));
            string tDup = doc.Serialize();
            var d5dup = new Analyzer(new AnalysisContext()).Run(AtomDocument.Parse(tDup));
            Check("D005 fires on a duplicate bonus number",
                  d5dup.Any(x => x.Id == "D005"));

            // ---- remove both, highest line first so the stored LineIndex of the
            // lower block stays valid.
            Check("RemoveBlock reports success (dup)", ab.RemoveBlock(dup));
            Check("RemoveBlock reports success", ab.RemoveBlock(nb));
            Check("RemoveBlock restores the child count", ab.Blocks.Count() == before);
            string t5 = doc.Serialize();
            Check("RemoveBlock drops the whole block",
                  !t5.Contains("logbits=sea") && !t5.Contains("logbits=sea2"));
        }

        // ---- after all that churn the untouched parts must be byte-identical
        var rt = AtomDocument.ParseFile(src);
        string t6 = rt.Serialize();
        Check("a freshly parsed file still round-trips exactly", t6 == original);

        IndexStability();
        NameLegality();
        ArenaBonusNumbering();
        IndentStyle();
        return _fail;
    }

    /// <summary>
    /// Line indices are absolute positions in the document's line list, so inserting a
    /// line must move every node that lives after it. Without that bookkeeping an edit
    /// made after an insert writes to the WRONG LINE -- producing a file that still
    /// parses but says the wrong thing, which is the worst possible failure mode.
    /// </summary>
    private static void IndexStability()
    {
        const string src =
            "main {\r\n" +
            "  alpha=1\r\n" +
            "  zeta=2\r\n" +
            "}\r\n" +
            "animations {\r\n" +
            "  attack=a.bsa/fr:25:50\r\n" +
            "}\r\n" +
            "spirit {\r\n" +
            "  mana=7\r\n" +
            "}\r\n";

        var doc = AtomDocument.Parse(src);
        var main = doc.TopBlock("main");

        // Insert between the two existing scalars.
        main.AddScalar("mid", "99");

        var zeta = main.Scalar("zeta");
        var alpha = main.Scalar("alpha");
        Check("nodes after an insert are still locatable",
              zeta != null && alpha != null && zeta.LineIndex != alpha.LineIndex);

        zeta.Value = "222";
        zeta.Commit();
        string after = doc.Serialize();
        Check("editing a node after an insert hits its OWN line",
              after.Contains("zeta=222") && !after.Contains("zeta=2\r"));

        // ---- the real hazard: nodes in LATER blocks must shift too. If their index
        // is left stale, editing one writes over a different line entirely.
        var attack = doc.TopBlock("animations").Scalar("attack");
        Check("a node in a later block is still locatable", attack != null);
        attack.Value = "b.bsa/fr:25:50";
        attack.Commit();
        Check("editing a node in a LATER block hits its OWN line",
              doc.Serialize().Contains("attack=b.bsa/fr:25:50"));

        var mana = doc.TopBlock("spirit").Scalar("mana");
        Check("a node in the last block is still locatable", mana != null);
        mana.Value = "8";
        mana.Commit();
        Check("editing the LAST node after an insert hits its OWN line",
              doc.Serialize().Contains("mana=8") && doc.Serialize().Contains("mana=7") == false);

        // And removal must shift back.
        var added = main.Scalar("mid");
        Check("added scalar is locatable", added != null);
        if (added != null)
        {
            main.RemoveScalar(added);
            alpha.Value = "111";
            alpha.Commit();
            string after2 = doc.Serialize();
            Check("editing a node after a removal hits its OWN line",
                  after2.Contains("alpha=111") && after2.Contains("zeta=222") &&
                  !after2.Contains("mid"));
            Check("removal did not disturb later blocks",
                  after2.Contains("attack=b.bsa/fr:25:50") && after2.Contains("mana=8"));
        }

        // A block node's index must survive too: its close brace is found by index.
        var doc2 = AtomDocument.Parse(src);
        var m2 = doc2.TopBlock("main");
        m2.AddScalar("mid", "99");
        Check("block close brace still found after an insert inside it",
              m2.FindCloseLine() > m2.Scalars.Max(s => s.LineIndex));
        Check("block still serializes to balanced braces",
              doc2.Serialize().Count(c => c == '{') == doc2.Serialize().Count(c => c == '}'));
    }

    // -------------------------------------------------------------- legality

    /// <summary>
    /// A key or value containing a brace, a comment marker or '=' cannot survive a
    /// round-trip: comments are stripped BEFORE the key/value split, and the split is
    /// on the FIRST '='. Accepting one would silently truncate the user's data.
    /// </summary>
    private static void NameLegality()
    {
        Check("plain key accepted", StructureOps.RejectName("attack", "Key") is null);
        Check("key with = rejected", StructureOps.RejectName("a=b", "Key") is not null);
        Check("key with { rejected", StructureOps.RejectName("a{", "Key") is not null);
        Check("key with } rejected", StructureOps.RejectName("a}", "Key") is not null);
        Check("key with # rejected", StructureOps.RejectName("a#b", "Key") is not null);
        Check("key with // rejected", StructureOps.RejectName("a//b", "Key") is not null);
        Check("empty key rejected", StructureOps.RejectName("", "Key") is not null);
        Check("key with newline rejected", StructureOps.RejectName("a\nb", "Key") is not null);
        Check("key with quote rejected", StructureOps.RejectName("a\"b", "Key") is not null);
        Check("key with a leading space rejected", StructureOps.RejectName(" a", "Key") is not null);

        // A single '/' is fine -- only '//' starts a comment.
        Check("key with a single / accepted", StructureOps.RejectName("units/sec", "Key") is null);

        // Values: a later '=' is harmless, a comment marker is not.
        Check("value with a later = accepted", StructureOps.RejectValue("a=b=c") is null);
        Check("value with # rejected", StructureOps.RejectValue("a#b") is not null);
        Check("value with // rejected", StructureOps.RejectValue("a//b") is not null);
        Check("value with a brace rejected", StructureOps.RejectValue("a{b") is not null);
        Check("empty value accepted", StructureOps.RejectValue("") is null);
        Check("null value accepted", StructureOps.RejectValue(null) is null);

        // End-to-end proof of the data loss the checks above prevent: the value goes in,
        // and the comment marker takes the rest of it away on the next read.
        var doc = AtomDocument.Parse("main {\r\n  a=1\r\n}\r\n");
        var main = doc.TopBlock("main");
        main.AddScalar("k", "v # gone");
        Check("the illegal value does reach the file",
              doc.Serialize().Contains("k=v # gone"));
        Check("...and is lost when read back",
              AtomDocument.Parse(doc.Serialize()).TopBlock("main").Scalar("k").Value == "v");

        Check("IsInteger accepts 1 and 42",
              StructureOps.IsInteger("1") && StructureOps.IsInteger("42"));
        Check("IsInteger rejects 0-leading", !StructureOps.IsInteger("01"));
        Check("IsInteger rejects non-digits", !StructureOps.IsInteger("1a"));
        Check("IsInteger rejects empty", !StructureOps.IsInteger(""));
    }

    /// <summary>
    /// arena_bonuses/N must be 1-based and contiguous; a gap silently truncates the
    /// list. So the number is chosen by Core, and delete renumbers.
    /// </summary>
    private static void ArenaBonusNumbering()
    {
        var doc = AtomDocument.Parse(
            "arena_params {\r\n" +
            "  arena_bonuses {\r\n" +
            "    1 {\r\n      logbits=lava\r\n    }\r\n" +
            "    2 {\r\n      logbits=winter\r\n    }\r\n" +
            "  }\r\n" +
            "}\r\n");
        var ab = doc.TopBlock("arena_params").Block("arena_bonuses");
        Check("arena_bonuses parsed", ab != null);
        if (ab is null) return;

        var added = StructureOps.AddArenaBonus(ab, ("logbits", "sea"));
        Check("AddArenaBonus picks the next number itself", added.Name == "3");
        Check("added bonus keeps the list contiguous", Names(ab) == "1,2,3");
        Check("D005 silent after AddArenaBonus", !Fire(doc, "D005"));

        // Deleting from the middle must renumber rather than leave a 1,3 gap.
        StructureOps.RemoveArenaBonus(ab, ab.Block("2"));
        Check("RemoveArenaBonus renumbers to stay contiguous", Names(ab) == "1,2");
        Check("D005 silent after RemoveArenaBonus", !Fire(doc, "D005"));
        Check("surviving bonuses kept their values",
              doc.Serialize().Contains("logbits=lava") &&
              doc.Serialize().Contains("logbits=sea"));
        Check("the deleted bonus is gone", !doc.Serialize().Contains("logbits=winter"));
        Check("exactly one '2 {' remains", Count(doc.Serialize(), "\r\n    2 {") == 1);
        Check("braces balanced after delete", doc.IsBraceBalanced());

        // Deleting the first must rename the survivor down to 1.
        StructureOps.RemoveArenaBonus(ab, ab.Block("1"));
        Check("deleting the first renumbers the survivor", Names(ab) == "1");
        Check("D005 silent after deleting the first", !Fire(doc, "D005"));
        Check("the renumbered survivor still holds sea",
              doc.Serialize().Contains("logbits=sea"));
        Check("braces balanced after renaming", doc.IsBraceBalanced());

        // Emptying the list is legal.
        StructureOps.RemoveArenaBonus(ab, ab.Block("1"));
        Check("emptying the list is allowed", Names(ab) == "");
        Check("D005 silent on an empty list", !Fire(doc, "D005"));
        Check("braces balanced after emptying", doc.IsBraceBalanced());

        // A file that already has a gap must still come out contiguous.
        var gapped = AtomDocument.Parse(
            "arena_params {\r\n" +
            "  arena_bonuses {\r\n" +
            "    1 {\r\n    }\r\n" +
            "    5 {\r\n    }\r\n" +
            "  }\r\n" +
            "}\r\n");
        var gab = gapped.TopBlock("arena_params").Block("arena_bonuses");
        Check("pre-existing gap is detected by D005", Fire(gapped, "D005"));
        StructureOps.RenumberArenaBonuses(gab);
        Check("RenumberArenaBonuses closes a pre-existing gap", Names(gab) == "1,2");
        Check("D005 silent after renumbering", !Fire(gapped, "D005"));
    }

    // ----------------------------------------------------------- indentation

    /// <summary>
    /// New lines must follow the file's own indent width. The corpus is a mix of 2-, 4-,
    /// 6- and 8-space files, so a hardcoded two spaces misaligns new lines in most of
    /// them.
    /// </summary>
    private static void IndentStyle()
    {
        var d2 = AtomDocument.Parse("main {\n  a=1\n}\n");
        d2.TopBlock("main").AddScalar("b", "2");
        Check("2-space file: step measured as 2", d2.IndentStep == 2);
        Check("2-space file: new line indented 2", d2.Serialize().Contains("\n  b=2\n"));

        var d4 = AtomDocument.Parse("main {\n    a=1\n}\n");
        d4.TopBlock("main").AddScalar("b", "2");
        Check("4-space file: step measured as 4", d4.IndentStep == 4);
        Check("4-space file: new line indented 4", d4.Serialize().Contains("\n    b=2\n"));

        // A nested block must match its siblings, not derive its depth from the header.
        // This is the real corpus style for arena_params (0/2/4/6).
        var dn = AtomDocument.Parse(
            "arena_params {\n  arena_bonuses {\n    1 {\n      logbits=lava\n    }\n  }\n}\n");
        var nab = dn.TopBlock("arena_params").Block("arena_bonuses");
        StructureOps.AddArenaBonus(nab, ("logbits", "sea"));
        Check("nested file: step measured as 2", dn.IndentStep == 2);
        Check("nested bonus indented like its siblings",
              dn.Serialize().Contains("\n    2 {\n      logbits=sea\n    }\n"));
        Check("nested block stays balanced", dn.IsBraceBalanced());

        // A uniformly 6-space file must report 6, proving the step is measured and not
        // assumed.
        var d6 = AtomDocument.Parse("main {\n      a=1\n}\n");
        d6.TopBlock("main").AddScalar("b", "2");
        Check("6-space file: step measured as 6", d6.IndentStep == 6);
        Check("6-space file: new line indented 6", d6.Serialize().Contains("\n      b=2\n"));

        // Renaming must not disturb the surrounding formatting.
        var dr = AtomDocument.Parse("ab {\n    1 {  // first\n      x=1\n    }\n}\n");
        dr.TopBlock("ab").Blocks.First().Rename("7");
        Check("Rename preserves indent and comment",
              dr.Serialize().Contains("    7 {  // first"));

        // A tab-indented file keeps tabs.
        var dt = AtomDocument.Parse("main {\n\ta=1\n}\n");
        dt.TopBlock("main").AddScalar("b", "2");
        Check("tab-indented file: new line uses a tab", dt.Serialize().Contains("\n\tb=2\n"));
    }

    // --------------------------------------------------------------- helpers

    private static string Names(BlockNode b) => string.Join(",", b.Blocks.Select(x => x.Name));

    private static bool Fire(AtomDocument doc, string id) =>
        new Analyzer(new AnalysisContext()).Run(doc).Any(x => x.Id == id);

    private static int Count(string hay, string needle)
    {
        int n = 0, i = 0;
        while ((i = hay.IndexOf(needle, i, StringComparison.Ordinal)) >= 0)
        {
            n++;
            i += needle.Length;
        }
        return n;
    }
}
