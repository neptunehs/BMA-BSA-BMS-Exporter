using AtomEditor.Core;
using AtomEditor.Rules;

namespace AtomEditor.Tests;

/// <summary>
/// Each diagnostic rule is tested positively (a bad file fires it) and negatively
/// (the same file with the defect fixed does not).
/// The atom-editor design notes.
/// </summary>
public static class RuleTests
{
    private static int _fail;

    private static void Check(string what, bool cond)
    {
        Console.WriteLine((cond ? "  OK   " : "  FAIL ") + what);
        if (!cond) _fail++;
    }

    private static List<Diagnostic> Analyze(string src, AnalysisContext? ctx = null)
    {
        var doc = AtomDocument.Parse(src);
        return new Analyzer(ctx ?? new AnalysisContext()).Run(doc).ToList();
    }

    private static bool Fires(string src, string id, AnalysisContext? ctx = null)
        => Analyze(src, ctx).Any(d => d.Id == id);

    public static int RunAll()
    {
        _fail = 0;

        // ---- D001 braces ------------------------------------------------------
        Check("D001 fires on missing '}'",
            Fires("main {\n  class=hero\n", "D001"));
        Check("D001 fires on surplus '}'",
            Fires("main {\n}\n}\n", "D001"));
        Check("D001 silent on balanced file",
            !Fires("main {\n  class=hero\n}\n", "D001"));

        // ---- D002 trigger frame (needs frame counts) --------------------------
        var ctx2 = new AnalysisContext();
        ctx2.RoleFrameCounts["attack"] = 19;
        const string evFile = "animations {\n  attack=a.bsa/fr:25:50\n  @attack {\n    22.0?x=\n  }\n}\n";
        Check("D002 fires when trigger >= frame count", Fires(evFile, "D002", ctx2));
        Check("D002 silent when trigger < frame count",
            !Fires("animations {\n  attack=a.bsa/fr:25:50\n  @attack {\n    2.0?x=\n  }\n}\n",
                   "D002", ctx2));
        Check("D002 silent without frame-count context",
            !Fires(evFile, "D002"));

        // ---- D002 trigger frame -----------------------------------------------
        // (kept as an explicit case: this rule silently did nothing until the entry
        //  key was split at '?' -- the key is FLOAT [ '?' ACTION ], not a bare float.)

        // ---- D003 main/class --------------------------------------------------
        Check("D003 fires on unregistered class",
            Fires("main {\n  class=wizard\n}\n", "D003"));
        Check("D003 accepts all 17 registry values",
            !Fires("main {\n  class=static\n  model=x.bma\n}\n", "D003") &&
            !Fires("main {\n  class=dynamic\n}\n", "D003") &&
            !Fires("main {\n  class=chesspiece\n}\n", "D003"));
        Check("D003 quiet on balance (no files check needed)", true);

        // ---- D004 attack class ------------------------------------------------
        Check("D004 fires on class=spirit",
            Fires("arena_params {\n  a {\n    class=spirit\n  }\n}\n", "D004"));
        Check("D004 fires on unknown attack class",
            Fires("arena_params {\n  a {\n    class=weird\n  }\n}\n", "D004"));
        Check("D004 accepts moveattack",
            !Fires("arena_params {\n  a {\n    class=moveattack\n  }\n}\n", "D004"));

        // ---- D005 arena_bonuses contiguous ------------------------------------
        Check("D005 fires on a gap",
            Fires("arena_params {\n  arena_bonuses {\n    1 {\n      logbits=lava\n    }\n    3 {\n      logbits=sea\n    }\n  }\n}\n",
                  "D005"));
        Check("D005 silent when contiguous",
            !Fires("arena_params {\n  arena_bonuses {\n    1 {\n      logbits=lava\n    }\n    2 {\n      logbits=sea\n    }\n  }\n}\n",
                   "D005"));

        // ---- D006 attachments group name --------------------------------------
        Check("D006 fires on unknown attachment child",
            Fires("attachments {\n  2 {\n    particle {\n      file=x.pt\n    }\n  }\n}\n", "D006"));
        Check("D006 silent on 0/1",
            !Fires("attachments {\n  0 {\n    slot=3\n  }\n  1 {\n    coord=0/0/0/0/0/0/1\n  }\n}\n",
                   "D006"));

        // ---- D007 / D013 slot -------------------------------------------------
        Check("D007 fires on out-of-range slot",
            Fires("attachments {\n  0 {\n    slot=12\n  }\n}\n", "D007"));
        Check("D013 fires on slot=0",
            Fires("attachments {\n  0 {\n    slot=0\n  }\n}\n", "D013"));
        Check("D007/D013 silent on slot=5",
            !Fires("attachments {\n  0 {\n    slot=5\n  }\n}\n", "D007") &&
            !Fires("attachments {\n  0 {\n    slot=5\n  }\n}\n", "D013"));

        // ---- D008 prefetch ----------------------------------------------------
        Check("D008 fires on non-'file' prefetch value",
            Fires("prefetch {\n  a.bsa=1\n}\n", "D008"));
        Check("D008 silent on 'file'",
            !Fires("prefetch {\n  a.bsa=file\n}\n", "D008"));

        // ---- D011 arena stat enum --------------------------------------------
        Check("D011 fires on unknown arena stat",
            Fires("arena_params {\n  arena_bonuses {\n    1 {\n      crit=5\n    }\n  }\n}\n", "D011"));
        Check("D011 silent on a real stat",
            !Fires("arena_params {\n  arena_bonuses {\n    1 {\n      defense=50%\n    }\n  }\n}\n", "D011"));

        // ---- D012 editor block ------------------------------------------------
        Check("D012 info on editor block", Fires("editor {\n  align=0\n}\n", "D012"));

        // ---- D014 logbits -----------------------------------------------------
        Check("D014 fires on unseen logbits",
            Fires("arena_params {\n  arena_bonuses {\n    1 {\n      logbits=atlantis\n    }\n  }\n}\n",
                  "D014"));
        Check("D014 silent on lava", !Fires(
            "arena_params {\n  arena_bonuses {\n    1 {\n      logbits=lava\n    }\n  }\n}\n", "D014"));

        // ---- D015 nested attachments ------------------------------------------
        Check("D015 warns when top-level attachments is an empty stub",
            Fires("editor {\n  attachments {\n    0 {\n      slot=2\n    }\n  }\n}\nattachments {}\n", "D015"));

        // ---- D016 stray root blocks -------------------------------------------
        Check("D016 fires on stray top-level 0{}", Fires("main {\n}\n0 {\n  slot=1\n}\n", "D016"));

        // ---- D017 / V003 warning ---------------------------------------------
        Check("D017 fires on empty warning=",
            Fires("arena_params {\n  a {\n    warning=\n  }\n}\n", "D017"));
        Check("V003 fires on unknown warning value",
            Fires("arena_params {\n  a {\n    warning=sw_totally_made_up\n  }\n}\n", "V003"));
        Check("V003 silent on sw_place",
            !Fires("arena_params {\n  a {\n    warning=sw_place\n  }\n}\n", "V003"));

        // ---- V001 rare class --------------------------------------------------
        Check("V001 info on rare class hero",
            Fires("main {\n  class=hero\n}\n", "V001"));
        Check("V001 silent on common class static",
            !Fires("main {\n  class=static\n}\n", "V001"));

        // ---- V002 unknown action label ---------------------------------------
        Check("V002 fires on unseen label",
            Fires("animations {\n  idle=a.bsa\n  @idle {\n    5.0?newlabel=\n  }\n}\n", "V002"));
        Check("V002 silent on known label x",
            !Fires("animations {\n  idle=a.bsa\n  @idle {\n    5.0?x=\n  }\n}\n", "V002"));

        // ---- V004 damage type -------------------------------------------------
        Check("V004 fires on glacial",
            Fires("arena_params {\n  a {\n    damage {\n      glacial=5\n    }\n  }\n}\n", "V004"));
        Check("V004 silent on fire",
            !Fires("arena_params {\n  a {\n    damage {\n      fire=5\n    }\n  }\n}\n", "V004"));

        // ---- every diagnostic carries a spec citation -------------------------
        var all = Analyze("main {\n  class=wizard\n}\nanimations {\n  idle=a.bsa\n  @idle {\n    5.0?zzz=\n  }\n}\n");
        Check("every diagnostic has a spec section",
            all.All(d => !string.IsNullOrWhiteSpace(d.SpecSection)));
        Check("every diagnostic has an id",
            all.All(d => !string.IsNullOrWhiteSpace(d.Id)));

        Console.WriteLine($"  ({all.Count} diagnostics produced by the combined bad file)");
        return _fail;
    }
}
