using System.Text;
using AtomEditor.Core;

namespace AtomEditor.Tests;

/// <summary>
/// R1 acceptance test: Parse -> Serialize must be byte-identical for every file.
/// The atom-editor design notes (R1).
/// </summary>
public static class RoundTrip
{
    public static int Run(string corpusRoot)
    {
        if (!Directory.Exists(corpusRoot))
        {
            Console.WriteLine("corpus not found: " + corpusRoot);
            return 0;
        }

        var files = Directory.GetFiles(corpusRoot, "*.atom", SearchOption.AllDirectories);
        Array.Sort(files, StringComparer.Ordinal);

        int ok = 0, bad = 0;
        var failures = new List<string>();

        foreach (var f in files)
        {
            try
            {
                var doc = AtomDocument.ParseFile(f);
                var text = doc.Serialize();
                var (raw, _) = AtomDocument.Decode(File.ReadAllBytes(f));
                if (string.Equals(raw, text, StringComparison.Ordinal)) ok++;
                else
                {
                    bad++;
                    if (failures.Count < 8)
                        failures.Add($"{Path.GetFileName(f)}  rawLen={raw.Length} gotLen={text.Length}");
                }
            }
            catch (Exception ex)
            {
                bad++;
                if (failures.Count < 8)
                    failures.Add($"{Path.GetFileName(f)}  EX {ex.GetType().Name}: {ex.Message}");
            }
        }

        Console.WriteLine($"round-trip: {ok}/{files.Length} byte-identical, {bad} mismatched");
        foreach (var s in failures) Console.WriteLine("   " + s);
        return bad == 0 ? 0 : 1;
    }

    /// <summary>Parser sanity on a hand-written sample with comments and nesting.</summary>
    public static int RunUnit()
    {
        string src =
            "// leading comment\n" +
            "main {\n" +
            "  class=chesspiece\n" +
            "  model=archdemon.bma\n" +
            "}\n" +
            "arena_params {\n" +
            "  attacks=dive,smash\n" +
            "  dive {\n" +
            "    class=moveattack\n" +
            "    damage {\n" +
            "      physical=88,99   // range\n" +
            "    }\n" +
            "  }\n" +
            "  arena_bonuses {\n" +
            "    1 {\n" +
            "      logbits=lava\n" +
            "      defense=50%\n" +
            "    }\n" +
            "  }\n" +
            "}\n";

        var doc = AtomDocument.Parse(src);
        string back = doc.Serialize();

        int fails = 0;
        void Check(string what, bool cond)
        {
            Console.WriteLine((cond ? "  OK   " : "  FAIL ") + what);
            if (!cond) fails++;
        }

        Check("byte-identical round-trip", back == src);
        Check("2 top-level blocks", doc.TopBlocks.Count() == 2);
        Check("main/class scalar", doc.TopBlock("main")?.Scalar("class")?.Value == "chesspiece");

        var ap = doc.TopBlock("arena_params");
        Check("attacks split value kept whole",
              ap?.Scalar("attacks")?.Value == "dive,smash");

        var dive = ap?.Block("dive");
        Check("nested attack block", dive is not null);
        Check("attack class", dive?.Scalar("class")?.Value == "moveattack");

        var dmg = dive?.Block("damage");
        Check("damage grandchild", dmg is not null);
        Check("value with comma intact", dmg?.Scalar("physical")?.Value == "88,99");

        var ab = ap?.Block("arena_bonuses");
        Check("arena_bonuses present", ab is not null);
        Check("bonus block numbered 1", ab?.Block("1") is not null);
        Check("bonus logbits", ab?.Block("1")?.Scalar("logbits")?.Value == "lava");
        Check("50% suffix intact", ab?.Block("1")?.Scalar("defense")?.Value == "50%");

        // brace counts on a damaged file
        var (o, c) = AtomDocument.BraceCounts("main {\n}\n}\n");
        Check("surplus '}' detected", o == 1 && c == 2);

        // value containing '=' must not be split further
        var d2 = AtomDocument.Parse("main {\n  spells=a=1,b=2\n}\n");
        var sp = d2.TopBlock("main")?.Scalar("spells");
        Check("value keeps inner '='", sp?.Key == "spells" && sp?.Value == "a=1,b=2");

        return fails == 0 ? 0 : 1;
    }
}
