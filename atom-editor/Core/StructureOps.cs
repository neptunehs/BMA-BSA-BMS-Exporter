namespace AtomEditor.Core;

/// <summary>
/// Legality rules for structural edits, plus the numbering policy that keeps
/// <c>arena_bonuses</c> legal.
///
/// This lives in Core, not in the UI, for two reasons:
///   1. The console test harness deliberately does not reference the WinForms project,
///      so policy implemented in the UI could not be covered by any test.
///   2. It is the layer that decides whether an edit may happen at all. Keeping it
///      beside the parser means the rules are stated once, next to the grammar they
///      protect.
/// </summary>
/// <remarks>
/// Grammar recap: a statement is terminated by a newline, '{'
/// or '}'. Comments ('//' and '#') are stripped BEFORE the key/value split, and the
/// split is on the FIRST '=' only. Those four facts are the whole reason the checks
/// below exist.
/// </remarks>
public static class StructureOps
{
    /// <summary>
    /// Why a key or block name cannot be used, or null when it is fine.
    /// The message is written to be shown to the user directly.
    /// </summary>
    public static string? RejectName(string? name, string what)
    {
        if (name is null) return what + " must not be empty.";
        if (name.Length == 0) return what + " must not be empty.";
        if (name.Trim() != name) return what + " must not start or end with a space.";

        foreach (char c in name)
        {
            if (c == '{' || c == '}')
                return what + " must not contain '{' or '}' -- they end the statement.";
            if (c == '=')
                return what + " must not contain '=' -- the line is split on the first one.";
            if (c == '\n' || c == '\r')
                return what + " must not contain a line break.";
            if (c == '"')
                return what + " must not contain a quote.";
            if (c == '#')
                return what + " must not contain '#' -- it starts a comment.";
        }

        if (name.IndexOf("//", StringComparison.Ordinal) >= 0)
            return what + " must not contain '//' -- it starts a comment.";
        if (char.IsWhiteSpace(name[name.Length - 1]))
            return what + " must not end with whitespace.";

        return null;
    }

    /// <summary>
    /// Why a value cannot be written, or null when it is fine.
    ///
    /// A value may legitimately contain '=' (the split is on the first one only), but it
    /// must not contain a brace or a comment marker: both would be silently truncated
    /// on re-read, which is data loss rather than a visible error.
    /// </summary>
    public static string? RejectValue(string? value)
    {
        if (value is null) return null;
        foreach (char c in value)
        {
            if (c == '{' || c == '}')
                return "Value must not contain '{' or '}'.";
            if (c == '\n' || c == '\r')
                return "Value must not contain a line break.";
            if (c == '#')
                return "Value must not contain '#' -- everything after it is a comment " +
                       "and would be lost when the file is read back.";
        }
        if (value.IndexOf("//", StringComparison.Ordinal) >= 0)
            return "Value must not contain '//' -- everything after it is a comment " +
                   "and would be lost when the file is read back.";
        return null;
    }

    /// <summary>True when <paramref name="s"/> is a plain decimal integer.</summary>
    public static bool IsInteger(string? s) =>
        !string.IsNullOrEmpty(s) &&
        s.All(c => c is >= '0' and <= '9') &&
        (s.Length == 1 || s[0] != '0');

    // ------------------------------------------------------------ arena_bonuses

    /// <summary>
    /// Adds a new <c>arena_bonuses/N{}</c> with the next free number and returns it.
    ///
    /// Numbering must be 1-based and contiguous: a gap silently truncates the list
    /// (engine-verified). So the number is never chosen by the
    /// caller -- it is always max(existing)+1, which keeps the sequence contiguous even
    /// if the file already had a gap.
    /// </summary>
    public static BlockNode AddArenaBonus(BlockNode arenaBonuses,
                                          params (string key, string value)[] entries)
    {
        int max = 0;
        foreach (BlockNode c in arenaBonuses.Blocks)
            if (IsInteger(c.Name) && int.TryParse(c.Name, out int n) && n > max) max = n;

        return arenaBonuses.AddBlock((max + 1).ToString(), entries);
    }

    /// <summary>
    /// Removes an <c>arena_bonuses/N{}</c> and renumbers the survivors to 1..N so the
    /// list stays contiguous. Returns false when the block is not a bonus of this parent.
    /// </summary>
    public static bool RemoveArenaBonus(BlockNode arenaBonuses, BlockNode bonus)
    {
        if (bonus.Parent is null || !ReferenceEquals(bonus.Parent, arenaBonuses)) return false;
        if (!arenaBonuses.RemoveBlock(bonus)) return false;
        RenumberArenaBonuses(arenaBonuses);
        return true;
    }

    /// <summary>
    /// Rewrites the child block names to 1..N in file order. This is what a plain
    /// delete would otherwise leave invalid.
    /// </summary>
    public static void RenumberArenaBonuses(BlockNode arenaBonuses)
    {
        int n = 1;
        foreach (BlockNode c in arenaBonuses.Blocks)
        {
            if (c.Name != n.ToString()) c.Rename(n.ToString());
            n++;
        }
    }

    /// <summary>
    /// The first key a block already has, or null. Used to offer sensible defaults when
    /// adding a scalar, instead of an empty box the user has to know the vocabulary for.
    /// </summary>
    public static string? FirstKeyOf(BlockNode block) =>
        block.Scalars.Select(s => s.Key).FirstOrDefault();

    /// <summary>
    /// Whether a key is already present in the block. Duplicates are legal in the format
    /// but are almost always a mistake (and D005-style rules depend on position), so the
    /// editor warns rather than refusing.
    /// </summary>
    public static bool HasKey(BlockNode block, string key) =>
        block.Scalars.Any(s => s.Key == key);
}
