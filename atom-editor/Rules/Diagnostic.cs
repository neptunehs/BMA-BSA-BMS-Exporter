using AtomEditor.Core;

namespace AtomEditor.Rules;

public enum Severity { Info, Warning, Error }

/// <summary>
/// One diagnostic. Every rule carries a citation,
/// so the UI can never show an unsourced opinion.
/// </summary>
public sealed class Diagnostic
{
    public required string Id { get; init; }        // e.g. "D002"
    public required Severity Severity { get; init; }
    public required string Message { get; init; }
    public required string SpecSection { get; init; }   // e.g. "4.8"
    public string? Where { get; init; }                // e.g. "arena_params/longattack"
    public string? Detail { get; init; }               // optional extra explanation

    public override string ToString()
        => $"[{Severity}] {Id} {Where} — {Message} (§{SpecSection})";
}

/// <summary>Extra facts a rule may need that live outside the .atom text.</summary>
public sealed class AnalysisContext
{
    /// <summary>BSA frame count per animation role, if the caller could resolve them.</summary>
    public Dictionary<string, int> RoleFrameCounts { get; } = new(StringComparer.Ordinal);

    /// <summary>Animation role -> referenced .bsa file name.</summary>
    public Dictionary<string, string> RoleBsaFiles { get; } = new(StringComparer.Ordinal);

    /// <summary>
    /// Finds clip files by name across a configured root. Null or empty means no index,
    /// so <c>D002</c> cannot resolve anything and stays inert -- which is required,
    /// because a guessed frame count produces a false "provably never fires".
    /// See the format notes for why "next to the .atom" is the wrong model.
    /// </summary>
    public AtomEditor.Core.BsaIndex? Bsa { get; set; }

    /// <summary>Set when the caller verified the file against the corpus.</summary>
    public bool IsKnownCorpusFile { get; set; }

    /// <summary>Known brace-damaged files ( so D001 can be de-escalated.</summary>
    public HashSet<string> KnownBraceDamagedFiles { get; } = new(StringComparer.OrdinalIgnoreCase);

    // ------------------------------------------------- vocabularies (D009/D010)

    /// <summary>
    /// Lua function names available to <c>script_calccells=</c> ( Seeded from
    /// the baked <c>VocabData</c>; the user may widen it at runtime with a mod's own
    /// <c>.lua</c> files.
    /// </summary>
    public HashSet<string> LuaFunctions { get; } = new(StringComparer.Ordinal);

    /// <summary>
    /// Localisation keys available to <c>warning=</c> ( Seeded from the baked
    /// <c>VocabData</c>; the user may widen it at runtime with a mod's own <c>.lng</c>.
    /// </summary>
    public HashSet<string> LngKeys { get; } = new(StringComparer.Ordinal);

    /// <summary>
    /// Whether the two vocabularies were actually loaded.
    ///
    /// This matters more than it looks: <b>an empty vocabulary must disable D009/D010,
    /// not fire them on every line.</b> Reporting "unknown function" for all 244
    /// <c>script_calccells</c> lines because the .lua files were not found would be worse
    /// than not having the rule. The rules are inert until this is true.
    /// </summary>
    public bool HasVocabularies { get; set; }

    /// <summary>Where the vocabulary came from, shown in the diagnostic text.</summary>
    public string VocabularySource { get; set; } = "";
}
