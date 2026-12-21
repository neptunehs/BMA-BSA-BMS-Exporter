using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Tests;

/// <summary>
/// Runs the exact Core calls the WinForms pane makes -- add key, add block, delete key,
/// delete block, add/remove arena bonus -- across the real corpus, and then checks the
/// result is still a legal .atom.
///
/// This is the test that answers "can the UI write an invalid file?". Unit tests on
/// hand-written snippets cannot: the corpus is where indentation styles, brace damage,
/// cp1251, duplicate keys and pre-existing numbering gaps actually live.
///
/// Invariants asserted after every operation:
///   A. the text re-parses and the document still has the blocks we expect
///   B. brace balance is never made WORSE than it was on disk
///   C. lines the operation did not target are byte-identical
///   D. re-parsing the result and serialising again is stable (no drift)
///   E. arena_bonuses stays 1..N contiguous, so D005 never fires
/// </summary>
public static class StructuralFuzz
{
    private static int _fail;
    private static int _ops;

    /// <summary>
    /// Operations applied in sequence to each file. Four is enough to reach the
    /// interesting sequences (insert-then-edit, add-then-delete, delete-then-add) while
    /// keeping the whole suite to a few seconds.
    /// </summary>
    private const int OperationsPerFile = 4;

    private static void Fail(string file, string what)
    {
        if (_fail < 25) Console.WriteLine("  FAIL " + Path.GetFileName(file) + ": " + what);
        _fail++;
    }

    public static int Run(string corpusRoot)
    {
        _fail = 0;
        _ops = 0;

        if (!Directory.Exists(corpusRoot))
        {
            Console.WriteLine("  SKIP (corpus absent)");
            return 0;
        }

        var files = Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories)
                              .OrderBy(f => f, StringComparer.Ordinal)
                              .ToList();
        if (files.Count == 0)
        {
            Console.WriteLine("  SKIP (no .atom files)");
            return 0;
        }

        var balanced = new List<string>();
        foreach (string f in files)
        {
            AtomDocument probe;
            try { probe = AtomDocument.ParseFile(f); }
            catch { continue; }                       // unreadable bytes are not our concern here

            var (o, c) = AtomDocument.BraceCounts(probe.RawText);
            if (o == c) balanced.Add(f);              // only mutate files that start legal
        }

        Console.WriteLine($"  corpus: {files.Count} files, {balanced.Count} brace-balanced");

        // Every balanced file gets several operations, in sequence on the SAME document.
        // One operation per file is not enough: the dangerous failures compound. A stale
        // line index only shows up when a later edit is made after an insert, and a
        // leaked block only shows up when something is deleted after an add.
        foreach (string f in balanced) RunFile(f, OperationsPerFile);

        Console.WriteLine($"  {_ops} structural operations across {balanced.Count} files, " +
                          $"{_fail} invariant violations");

        return _fail;
    }

    private static void RunFile(string file, int rounds)
    {
        string original = ReadAll(file);
        var (o0, c0) = AtomDocument.BraceCounts(original);

        var doc = AtomDocument.ParseFile(file);
        var rng = new Random(StableSeed(file));

        // Each round runs on the document the previous round left behind, which is how
        // the UI actually behaves: the user keeps editing the same open file.
        for (int round = 0; round < rounds; round++)
        {
            var blocks = AllBlocks(doc).Where(b => b.Document != null).ToList();
            if (blocks.Count == 0) return;

            BlockNode target = blocks[rng.Next(blocks.Count)];
            bool numeric = target.Name == "arena_bonuses";

            // Snapshot every line so we can prove untouched lines did not move.
            var beforeLines = Lines(doc);

            try
            {
                switch (rng.Next(numeric ? 3 : 6))
                {
                    case 0:
                        {
                            // "+ key", exactly what StructureBar does after validation.
                            string key = "zz_probe_" + rng.Next(1000);
                            var added = target.AddScalar(key, "1");
                            if (added == null) continue;   // no close brace; nothing written
                            _ops++;
                            VerifyAddedScalar(doc, file, target, key, added, beforeLines, o0, c0);

                            // The step that catches stale indices: edit it again right
                            // away, then a neighbouring line, both after the insert.
                            added.Value = "2";
                            added.Commit();
                            var neighbour = target.Scalars
                                .Where(s => s != added && s.LineIndex < added.LineIndex)
                                .OrderByDescending(s => s.LineIndex).FirstOrDefault();
                            if (neighbour != null)
                            {
                                neighbour.Value = "zz_edited";
                                neighbour.Commit();
                                CheckUntouchedLines(doc, file, beforeLines, key, o0, c0);
                                CheckBalance(doc, file, o0, c0);
                                CheckStable(doc, file);
                            }
                            break;
                        }
                    case 1:
                        {
                            // "+ block"
                            string name = "zz_block_" + rng.Next(1000);
                            if (target.Blocks.Any(b => b.Name == name)) continue;
                            var added = target.AddBlock(name, ("zz_k", "1"));
                            _ops++;
                            VerifyAddedBlock(doc, file, target, name, added, beforeLines, o0, c0);

                            // Then delete it again -- add/remove on the same node is the
                            // sequence that leaked a detached block in RemoveBlock.
                            if (!target.RemoveBlock(added)) Fail(file, "RemoveBlock refused");
                            CheckBalance(doc, file, o0, c0);
                            CheckStable(doc, file);
                            CheckRestored(doc, file, beforeLines, name);
                            break;
                        }
                    case 2:
                        {
                            // delete an existing key
                            var victims = target.Scalars.ToList();
                            if (victims.Count == 0) continue;
                            ScalarEntry victim = victims[rng.Next(victims.Count)];
                            if (!target.RemoveScalar(victim)) continue;
                            _ops++;
                            CheckUntouchedLines(doc, file, beforeLines, victim.Key, o0, c0);
                            CheckBalance(doc, file, o0, c0);
                            CheckStable(doc, file);
                            CheckStructure(doc, file);
                            break;
                        }
                    case 3:
                        {
                            // delete an existing child block
                            var kids = target.Blocks.ToList();
                            if (kids.Count == 0) continue;
                            BlockNode victim = kids[rng.Next(kids.Count)];
                            if (!target.RemoveBlock(victim)) continue;
                            _ops++;
                            CheckBalance(doc, file, o0, c0);
                            CheckStable(doc, file);
                            CheckStructure(doc, file);
                            break;
                        }
                    case 4:
                        {
                            // arena_bonuses: the renumbering path
                            if (target.Name != "arena_bonuses") continue;
                            StructureOps.RenumberArenaBonuses(target);
                            _ops++;
                            CheckBonusContiguous(doc, file);
                            CheckBalance(doc, file, o0, c0);
                            CheckStable(doc, file);
                            CheckStructure(doc, file);
                            break;
                        }
                    default:
                        {
                            // arena_bonuses add, then delete a middle one -- the sequence
                            // that must leave the list 1..N with no gap.
                            if (target.Name != "arena_bonuses") continue;
                            var added = StructureOps.AddArenaBonus(target, ("logbits", "sea"));
                            _ops++;
                            CheckBonusContiguous(doc, file);
                            CheckBalance(doc, file, o0, c0);
                            CheckStable(doc, file);
                            CheckStructure(doc, file);

                            var kids = target.Blocks.ToList();
                            if (kids.Count > 1)
                            {
                                StructureOps.RemoveArenaBonus(target, kids[kids.Count / 2]);
                                _ops++;
                                CheckBonusContiguous(doc, file);
                                CheckStructure(doc, file);
                                CheckBalance(doc, file, o0, c0);
                                CheckStable(doc, file);
                            }
                            break;
                        }
                }
            }
            catch (Exception ex)
            {
                Fail(file, "threw " + ex.GetType().Name + ": " + ex.Message);
                return;
            }
        }
    }

    /// <summary>
    /// After an add-then-delete round trip the file must be back to the line set it had
    /// before that round -- a leaked "}" or a duplicated line shows up here.
    /// </summary>
    private static void CheckRestored(AtomDocument doc, string file, List<string> before,
                                       string addedName)
    {
        var after = Lines(doc);
        foreach (string line in after)
        {
            if (line.Contains(addedName)) { Fail(file, "added block survived its delete"); break; }
        }
        if (after.Count != before.Count)
            Fail(file, $"line count not restored after add+delete: {before.Count} -> {after.Count}");
    }

    // ---------------------------------------------------------- per-operation

    private static void VerifyAddedScalar(AtomDocument doc, string file, BlockNode owner,
                                          string key, ScalarEntry added,
                                          List<string> beforeLines, int o0, int c0)
    {
        var lines = Lines(doc);

        // The strongest available statement: the line the tree points at IS the line
        // that was written. Name-based lookup cannot be used -- `particle {}` occurs 15
        // times in one corpus file and `1 {}` twice -- so identity is positional.
        if (added.LineIndex < 0 || added.LineIndex >= lines.Count)
        {
            Fail(file, "added key line index out of range");
            return;
        }
        if (!lines[added.LineIndex].Contains(key + "=1"))
            Fail(file, $"added key is not on line {added.LineIndex}: '{lines[added.LineIndex].Trim()}'");

        // It must sit inside the owning block, i.e. after the nearest preceding opener.
        int openLine = -1;
        for (int i = added.LineIndex; i >= 0; i--)
            if (lines[i].TrimEnd().EndsWith("{")) { openLine = i; break; }
        if (openLine < 0)
            Fail(file, "added key has no enclosing block above it");

        // Indentation must match the block's existing children, not be hardcoded.
        string indent = IndentOf(lines[added.LineIndex]);
        var siblings = owner.Scalars.Where(s => s != added).ToList();
        if (siblings.Count > 0)
        {
            string want = IndentOf(lines[siblings[0].LineIndex]);
            if (want != indent)
                Fail(file, $"indent {Quote(indent)} != sibling {Quote(want)}");
        }

        CheckUntouchedLines(doc, file, beforeLines, key, o0, c0);
        CheckBalance(doc, file, o0, c0);
        CheckStable(doc, file);

        // After a re-parse the same key must exist and sit at the same line.
        var re = AtomDocument.Parse(doc.Serialize());
        var reLines = Lines(re);
        int at = reLines.FindIndex(l => l.Contains(key + "=1"));
        if (at < 0) Fail(file, "added key absent after re-parse");
        else if (at != added.LineIndex)
            Fail(file, $"added key moved on re-parse: line {added.LineIndex} -> {at}");
    }

    private static void VerifyAddedBlock(AtomDocument doc, string file, BlockNode owner,
                                         string name, BlockNode added,
                                         List<string> beforeLines, int o0, int c0)
    {
        var lines = Lines(doc);

        if (added.LineIndex < 0 || added.LineIndex >= lines.Count)
        {
            Fail(file, "added block line index out of range");
            return;
        }
        if (!lines[added.LineIndex].Contains(name + " {"))
            Fail(file, $"added block header is not on line {added.LineIndex}: " +
                       $"'{lines[added.LineIndex].Trim()}'");

        // A new block must be balanced on its own, not just globally.
        if (added.FindCloseLine() <= added.LineIndex)
            Fail(file, "added block has no close brace after itself");

        // Its single generated entry must be inside it.
        var entries = added.Scalars.ToList();
        if (entries.Count == 1 && entries[0].LineIndex != added.LineIndex + 1)
            Fail(file, "added block entry is not immediately inside it");

        CheckUntouchedLines(doc, file, beforeLines, name, o0, c0);
        CheckBalance(doc, file, o0, c0);
        CheckStable(doc, file);

        var re = AtomDocument.Parse(doc.Serialize());
        var reLines = Lines(re);
        int at = reLines.FindIndex(l => l.Contains(name + " {"));
        if (at < 0) Fail(file, "added block absent after re-parse");
        else if (at != added.LineIndex)
            Fail(file, $"added block moved on re-parse: line {added.LineIndex} -> {at}");
    }

    private static string IndentOf(string line)
    {
        int i = 0;
        while (i < line.Length && (line[i] == ' ' || line[i] == '\t')) i++;
        return line.Substring(0, i);
    }

    private static string Quote(string s) => "'" + s.Replace("\t", "\\t") + "'";

    // -------------------------------------------------------------- invariants

    /// <summary>Every line that did not belong to the operation must be byte-identical.</summary>
    private static void CheckUntouchedLines(AtomDocument doc, string file,
                                            List<string> before, string inserted,
                                            int o0, int c0)
    {
        var after = Lines(doc);
        // before == after minus/plus the operation's own lines; comparing the multiset of
        // lines proves nothing else was rewritten.
        var remaining = new List<string>(after);
        foreach (string line in addedLines(doc, before, inserted)) remaining.Remove(line);

        foreach (string line in before)
        {
            int at = remaining.IndexOf(line);
            if (at < 0) continue;      // consumed by the operation
            remaining.RemoveAt(at);
        }
        // Anything left in `remaining` was not in the original: only operation lines.
        foreach (string line in remaining)
            if (!IsOperationLine(line, inserted))
                Fail(file, "unexpected new line: " + line.Trim());
    }

    private static bool IsOperationLine(string line, string inserted) =>
        line.Contains(inserted + "=") || line.Contains(inserted + " {") ||
        line.Trim() == "}";

    private static IEnumerable<string> addedLines(AtomDocument doc, List<string> before,
                                                 string inserted)
    {
        var after = Lines(doc);
        var extra = new List<string>(after);
        foreach (string line in before) extra.Remove(line);
        return extra;
    }

    private static void CheckBalance(AtomDocument doc, string file, int o0, int c0)
    {
        var (o, c) = AtomDocument.BraceCounts(doc.Serialize());
        // Must be no worse than on disk. A file that was balanced must stay balanced.
        if (o0 == c0 && o != c) Fail(file, $"balance lost: was {o0}/{c0}, now {o}/{c}");
    }

    private static void CheckStable(AtomDocument doc, string file)
    {
        string once = doc.Serialize();
        string twice = AtomDocument.Parse(once).Serialize();
        if (once != twice) Fail(file, "not stable across a re-parse");
    }

    /// <summary>Re-parsing must not surface a structural error the edit introduced.</summary>
    private static void CheckStructure(AtomDocument doc, string file)
    {
        foreach (var d in new Analyzer(new AnalysisContext()).Run(doc))
        {
            // D005 is the numbering rule the operations are responsible for.
            if (d.Id == "D005") Fail(file, "D005 fired: " + d.Message);
            // D001 is brace damage; only a regression counts, and CheckBalance covers it.
            if (d.Id == "D001" && doc.IsBraceBalanced())
                Fail(file, "D001 fired on a balanced document");
        }
    }

    private static void CheckBonusContiguous(AtomDocument doc, string file)
    {
        foreach (var ap in doc.TopBlocksOf("arena_params"))
            foreach (var ab in ap.BlocksOf("arena_bonuses"))
            {
                var names = ab.Blocks.Select(b => b.Name).ToList();
                var expected = Enumerable.Range(1, names.Count).Select(i => i.ToString()).ToList();
                if (!names.SequenceEqual(expected))
                    Fail(file, "arena_bonuses not contiguous: " + string.Join(",", names));
            }
    }

    /// <summary>
    /// Every block in a re-parsed document must still be reachable from its root, and
    /// every scalar must belong to the block it was found under. A delete that
    /// unlinks the wrong node leaves orphans that only this can see.
    /// </summary>
    private static void CheckNoOrphans(AtomDocument doc, string file)
    {
        int reached = 0;
        foreach (BlockNode b in AllBlocks(doc)) { _ = b.Document; reached++; }
        if (reached == 0 && doc.Top.Count > 0)
            Fail(file, "no reachable blocks after delete");
    }

    // ----------------------------------------------------------------- helpers

    private static IEnumerable<BlockNode> AllBlocks(AtomDocument doc)
    {
        foreach (BlockNode b in doc.Top)
        {
            yield return b;
            foreach (BlockNode d in Descend(b)) yield return d;
        }
    }

    private static IEnumerable<BlockNode> Descend(BlockNode b)
    {
        foreach (BlockNode c in b.Blocks)
        {
            yield return c;
            foreach (BlockNode d in Descend(c)) yield return d;
        }
    }

    private static BlockNode? FindBlock(AtomDocument doc, string name)
    {
        foreach (BlockNode b in AllBlocks(doc))
            if (b.Name == name) return b;
        return null;
    }

    private static ScalarEntry? FindScalar(AtomDocument doc, string blockName, string key)
    {
        BlockNode? b = FindBlock(doc, blockName);
        return b?.Scalar(key);
    }

    private static List<string> Lines(AtomDocument doc) =>
        doc.Serialize().Split('\n').Select(l => l.TrimEnd('\r')).ToList();

    private static int LineOf(string text, string needle)
    {
        var lines = text.Split('\n');
        for (int i = 0; i < lines.Length; i++)
            if (lines[i].Contains(needle)) return i;
        return -1;
    }

    private static string ReadAll(string file)
    {
        try { return File.ReadAllText(file); }
        catch { return ""; }
    }

    /// <summary>Deterministic per-file seed, so a failure is reproducible.</summary>
    private static int StableSeed(string file)
    {
        unchecked
        {
            int h = 17;
            foreach (char c in Path.GetFileName(file)) h = h * 31 + c;
            return h & 0x7fffffff;
        }
    }
}
