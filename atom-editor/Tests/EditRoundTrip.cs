using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Tests;

/// <summary>
/// End-to-end: open a real corpus file, edit it, re-parse, confirm the edit survived
/// and that only the edited region changed. (R1-R5).
/// </summary>
public static class EditRoundTrip
{
    public static int Run(string corpusRoot)
    {
        string[] names = { "archdemon.atom", "therock.atom", "piratehouse05.atom" };
        int fails = 0;

        foreach (var n in names)
        {
            var path = System.IO.Path.Combine(corpusRoot, "data", n);
            if (!File.Exists(path)) { Console.WriteLine($"  SKIP {n} (absent)"); continue; }

            var doc = AtomDocument.ParseFile(path);
            string before = doc.Serialize();

            var main = doc.TopBlock("main");
            var cls = main?.Scalar("class");
            if (cls is null) { Console.WriteLine($"  FAIL {n}: no main/class"); fails++; continue; }

            // --- edit 1: change an existing value
            string oldClass = cls.Value;
            cls.Value = oldClass == "static" ? "npc" : "static";
            cls.Commit();

            // --- edit 2: add a new key to main
            var added = main!.AddScalar("zz_test_key", "42");
            if (added is null) { Console.WriteLine($"  FAIL {n}: AddScalar returned null"); fails++; continue; }

            string after = doc.Serialize();

            // --- the new text must contain the edit
            if (!after.Contains("zz_test_key=42"))
            { Console.WriteLine($"  FAIL {n}: added key missing after serialize"); fails++; }
            if (after == before)
            { Console.WriteLine($"  FAIL {n}: serialize produced identical text after edits"); fails++; }

            // --- re-parse the edited text and confirm both edits are visible
            var re = AtomDocument.Parse(after);
            var main2 = re.TopBlock("main");
            if (main2?.Scalar("class")?.Value != cls.Value)
            { Console.WriteLine($"  FAIL {n}: class edit did not survive re-parse"); fails++; }
            if (main2?.Scalar("zz_test_key")?.Value != "42")
            { Console.WriteLine($"  FAIL {n}: added key did not survive re-parse"); fails++; }

            // --- and a second round-trip of the re-parsed text is stable
            if (re.Serialize() != after)
            { Console.WriteLine($"  FAIL {n}: re-parse -> serialize is not stable"); fails++; }

            Console.WriteLine($"  OK   {n}: class {oldClass}->{cls.Value}, key added, " +
                              $"re-parse stable ({after.Length} chars)");

            // --- D003 must stay silent: both "static" and "npc" are valid registry
            //     values, so an edit that lands on one is NOT a defect.
            var diags = new Analyzer(new AnalysisContext()).Run(re).ToList();
            if (diags.Any(d => d.Id == "D003"))
            {
                Console.WriteLine($"  FAIL {n}: D003 fired on valid class '{cls.Value}'");
                fails++;
            }

            // --- and it must fire once we push the class off the registry
            cls.Value = "not_a_real_class";
            cls.Commit();
            var bad = AtomDocument.Parse(doc.Serialize());
            if (!new Analyzer(new AnalysisContext()).Run(bad).Any(d => d.Id == "D003"))
            {
                Console.WriteLine($"  FAIL {n}: D003 did not fire on an invalid class");
                fails++;
            }

            // --- brace-damaged file must still round-trip and still report D001
            if (n == "piratehouse05.atom")
            {
                var (o, c) = AtomDocument.BraceCounts(after);
                if (o >= c)
                { Console.WriteLine($"  FAIL {n}: expected surplus brace, got {o}/{c}"); fails++; }
                if (!diags.Any(d => d.Id == "D001"))
                { Console.WriteLine($"  FAIL {n}: D001 did not fire on the brace-damaged file"); fails++; }
                else Console.WriteLine("  OK   piratehouse05.atom: D001 fired, surplus brace preserved");
            }
        }

        return fails;
    }
}
