using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Text.RegularExpressions;
using AtomEditor.Core;
using AtomEditor.Generated;

namespace AtomEditor.Rules;

/// <summary>
/// Loads the Lua-function and localisation-key vocabularies that D009/D010 need.
///
/// Two sources, in order:
///   1. The baked snapshot in <c>VocabData</c> (from <c>tools/gen_atom_vocab_cs.py</c>),
///      so the tool works offline with no configuration.
///   2. Any extra folders the user points at, so a mod's own <c>.lua</c>/<c>.lng</c>
///      files widen the vocabulary instead of producing false positives.
///
/// The .lng files are UTF-16LE with BOM -- decoding them as UTF-8 yields zero keys, which
/// silently turns D010 into "every warning key is unknown". That was measured, not
/// assumed: it is why <see cref="Decode"/> sniffs the BOM.
/// </summary>
public static class VocabLoader
{
    /// <summary>Seeds both sets from the baked data. Cheap and needs no disk access.</summary>
    public static void SeedBaked(AnalysisContext ctx)
    {
        SplitInto(ctx.LuaFunctions, Inflate(VocabData.LuaPacked));
        SplitInto(ctx.LngKeys, Inflate(VocabData.LngPacked));
        ctx.HasVocabularies = ctx.LuaFunctions.Count > 0 && ctx.LngKeys.Count > 0;
        ctx.VocabularySource =
            $"{VocabData.LuaFileCount} .lua + {VocabData.LngFileCount} .lng (bundled)";
    }

    /// <summary>
    /// Base64 -> raw deflate -> UTF-8. The payload is 67k identifiers; stored as string
    /// literals it cost 7.6 MB in the exe, deflated it is a fraction of that.
    /// </summary>
    private static string Inflate(string packed)
    {
        byte[] raw;
        try
        {
            raw = Convert.FromBase64String(packed);
        }
        catch (FormatException)
        {
            return "";      // a corrupt payload must disable the rules, not crash the tool
        }

        using (var input = new MemoryStream(raw))
        using (var deflate = new DeflateStream(input, CompressionMode.Decompress))
        using (var output = new MemoryStream(VocabData.LngRawBytes + VocabData.LuaRawBytes))
        {
            var buffer = new byte[64 * 1024];
            int n;
            while ((n = deflate.Read(buffer, 0, buffer.Length)) > 0)
                output.Write(buffer, 0, n);
            return new UTF8Encoding(false).GetString(output.ToArray());
        }
    }

    /// <summary>
    /// Adds every <c>.lua</c> and <c>.lng</c> under <paramref name="root"/> to the context.
    /// Returns how many files were read, so the UI can report "nothing found there".
    /// </summary>
    public static int AddFolder(AnalysisContext ctx, string root)
    {
        if (!Directory.Exists(root)) return 0;
        int read = 0;

        foreach (string file in Enumerate(root, ".lua"))
        {
            string text = ReadText(file);
            if (text == null) continue;
            read++;
            foreach (Match m in FunctionDef().Matches(text)) ctx.LuaFunctions.Add(m.Groups[1].Value);
            foreach (Match m in FunctionAssign().Matches(text)) ctx.LuaFunctions.Add(m.Groups[1].Value);
        }

        foreach (string file in Enumerate(root, ".lng"))
        {
            string text = ReadText(file);
            if (text == null) continue;
            read++;
            foreach (Match m in LngKey().Matches(text)) ctx.LngKeys.Add(m.Groups[1].Value);
        }

        if (read > 0)
        {
            ctx.HasVocabularies = ctx.LuaFunctions.Count > 0 && ctx.LngKeys.Count > 0;
            ctx.VocabularySource += $", +{read} from {root}";
        }
        return read;
    }

    // ------------------------------------------------------------------ helpers

    private static IEnumerable<string> Enumerate(string root, string ext)
    {
        // Sorted so a rebuild is deterministic; SearchOption.AllDirectories can throw on
        // a permission-denied subtree, which must not abort the load.
        string[] found;
        try { found = Directory.GetFiles(root, "*" + ext, SearchOption.AllDirectories); }
        catch (UnauthorizedAccessException) { yield break; }
        catch (IOException) { yield break; }

        Array.Sort(found, StringComparer.Ordinal);
        foreach (string f in found) yield return f;
    }

    private static string? ReadText(string path)
    {
        try
        {
            byte[] raw = File.ReadAllBytes(path);
            return Decode(raw);
        }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
    }

    private static string Decode(byte[] raw)
    {
        if (raw.Length >= 2 && (raw[0] == 0xFF && raw[1] == 0xFE || raw[0] == 0xFE && raw[1] == 0xFF))
            return new UnicodeEncoding(false, true).GetString(
                raw, 2, raw.Length - 2);

        if (raw.Length >= 3 && raw[0] == 0xEF && raw[1] == 0xBB && raw[2] == 0xBF)
            return new UTF8Encoding(false).GetString(raw, 3, raw.Length - 3);

        try
        {
            return new UTF8Encoding(false, true).GetString(raw);
        }
        catch (DecoderFallbackException)
        {
            return AtomDocument.LegacyEncoding.GetString(raw);
        }
    }

    private static void SplitInto(HashSet<string> target, string joined)
    {
        if (string.IsNullOrEmpty(joined)) return;
        foreach (string s in joined.Split('\n'))
            if (s.Length > 0) target.Add(s);
    }

    // Compiled once; these run over thousands of files when the user adds a folder.
    private const RegexOptions Opt = RegexOptions.Compiled;

    private static Regex? _fnDef;
    private static Regex? _fnAssign;
    private static Regex? _lngKey;

    private static Regex FunctionDef() =>
        _fnDef ??= new Regex(@"(?m)^[ \t]*function[ \t]+([A-Za-z_]\w*)[ \t]*\(", Opt);

    private static Regex FunctionAssign() =>
        _fnAssign ??= new Regex(@"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*function[ \t]*\(", Opt);

    private static Regex LngKey() =>
        _lngKey ??= new Regex(@"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=", Opt);
}
