using System.Text;
// Note on cp1251: the System.Text.Encoding.CodePages package supplies
// CodePagesEncodingProvider on .NET Core, and that type lives in the System.Text
// namespace -- so the using above is all that is needed either way. .NET Framework has
// cp1251 in the BCL, so the net48 WinForms build needs no package reference at all; the
// only difference is the RegisterProvider call in LegacyEncoding.

namespace AtomEditor.Core;

public enum AtomEncodingKind { Utf8, Utf8Bom, Utf16Le, Utf16Be, Legacy }

/// <summary>
/// A parsed .atom document. Preserves everything needed for byte-exact round-trip:
/// encoding, comments, indentation, order and unrecognised text.
///
/// Strategy: the file is split into PHYSICAL LINES once, and every line keeps its
/// exact original text. The tree is built from the line list plus a brace-depth scan.
/// Serialisation then just concatenates the line list again, which makes R1
/// (byte-identical round-trip) structural rather than best-effort.
///
/// Grammar:
///     atom_file       := { top_level_block }
///     top_level_block := NAME '{' { entry } '}'
///     entry           := KEY '=' VALUE | NAME '{' { entry } '}'
/// A statement ends at a newline, '{' or '}'.
/// </summary>
public sealed class AtomDocument
{
    /// <summary>Every physical line, verbatim, in order. The round-trip substrate.</summary>
    private List<string> _lines = new();

    /// <summary>Blocks at depth 1, in order. Children reference lines by index.</summary>
    public List<BlockNode> Top { get; } = new();

    /// <summary>
    /// Statements at file root, outside any block. Legal but rare (the corpus has a
    /// stray root-level `coord=` in arena_castle_elf.atom). Kept so they round-trip.
    /// </summary>
    public List<ScalarEntry> RootScalars { get; } = new();

    public AtomEncodingKind SourceEncoding { get; set; } = AtomEncodingKind.Utf8;
    public string Newline { get; set; } = "\n";

    /// <summary>The document text as read. Kept for brace counting and raw display.</summary>
    public string RawText { get; private set; } = "";

    public IEnumerable<BlockNode> TopBlocks => Top;
    public BlockNode? TopBlock(string name) => Top.FirstOrDefault(b => b.Name == name);
    public List<BlockNode> TopBlocksOf(string name) =>
        Top.Where(b => b.Name == name).ToList();

    /// <summary>Blocks left unclosed at EOF. 0 when balanced.</summary>
    public int UnclosedDepth { get; private set; }

    // ------------------------------------------------------------------ lines

    /// <summary>
    /// Splits text into lines. A trailing newline yields a final EMPTY element, so that
    /// re-joining with the newline reproduces the original exactly. Without this the
    /// last newline is silently lost (this cost 3141 of 3196 files on first run).
    /// </summary>
    internal static List<string> SplitLines(string text)
    {
        var res = new List<string>();
        int start = 0;
        for (int i = 0; i < text.Length; i++)
        {
            if (text[i] == '\r')
            {
                res.Add(text[start..i]);
                if (i + 1 < text.Length && text[i + 1] == '\n') i++;
                start = i + 1;
            }
            else if (text[i] == '\n')
            {
                res.Add(text[start..i]);
                start = i + 1;
            }
        }
        if (start < text.Length) res.Add(text[start..]);
        else if (res.Count > 0) res.Add("");   // trailing newline
        return res;
    }

    internal string LineAt(int i) => i >= 0 && i < _lines.Count ? _lines[i] : "";

    internal void ReplaceLine(int i, string s)
    {
        if (i >= 0 && i < _lines.Count) _lines[i] = s;
    }

    /// <summary>
    /// Every ScalarEntry and BlockNode that has been bound to this document.
    ///
    /// Node positions are absolute line indices, so inserting or deleting a line moves
    /// every node after it. Without this list those indices go stale and a later
    /// <see cref="ScalarEntry.Commit"/> writes to the WRONG LINE -- producing a file
    /// that still parses but has lost a block header. That failure is silent, so the
    /// shifting is done here, at the one place lines are inserted or removed.
    /// </summary>
    private readonly List<object> _tracked = new();

    internal void RegisterTracked(object node) => _tracked.Add(node);

    /// <summary>
    /// Math.Clamp is .NET Core 2.0+/.NET Standard 2.1+; .NET Framework 4.8 lacks it.
    /// </summary>
    private static int ClampIndex(int value, int min, int max)
        => value < min ? min : (value > max ? max : value);

    internal void InsertLine(int index, string s)
    {
        int at = ClampIndex(index, 0, _lines.Count);
        _lines.Insert(at, s);
        foreach (object n in _tracked)
            if (LineIndexOf(n) >= at) SetLineIndex(n, LineIndexOf(n) + 1);
    }

    internal void RemoveLineAt(int index)
    {
        if (index < 0 || index >= _lines.Count) return;
        _lines.RemoveAt(index);

        for (int i = _tracked.Count - 1; i >= 0; i--)
        {
            object n = _tracked[i];
            int idx = LineIndexOf(n);
            if (idx == index) _tracked.RemoveAt(i);        // this line is gone
            else if (idx > index) SetLineIndex(n, idx - 1);
        }
    }

    /// <summary>
    /// Nodes bound to this document, in no particular order. Used by tests and by the
    /// editor's "nothing else moved" verification.
    /// </summary>
    internal IReadOnlyList<object> TrackedNodes => _tracked;

    private static int LineIndexOf(object n) =>
        n is ScalarEntry s ? s.LineIndex : ((BlockNode)n).LineIndex;

    private static void SetLineIndex(object n, int v)
    {
        if (n is ScalarEntry s) s.LineIndex = v;
        else ((BlockNode)n).LineIndex = v;
    }

    /// <summary>
    /// The file's indentation step: the smallest positive indent width in the file.
    /// The corpus is not uniformly 2-space (measured: 6/2/4/8 spaces all occur, tabs
    /// almost never), so new lines must follow the file's own style instead of a
    /// hardcoded two spaces.
    /// </summary>
    public int IndentStep { get; private set; } = 2;

    internal int LineCount => _lines.Count;

    /// <summary>
    /// Appends a NEW top-level block (spec section 12.9).
    ///
    /// The tree has no root BlockNode, so this works on the line list: append
    /// <c>NAME {</c> / <c>  k=v</c> / <c>}</c> after the last line, but before the
    /// document's final empty line, so a file that ended with a newline still ends
    /// with one. Returns null when the document has unclosed blocks: an unbalanced
    /// file is never made worse (section 4.4).
    /// </summary>
    public BlockNode? AddRootBlock(string name,
                                   params (string key, string value)[] entries)
    {
        if (UnclosedDepth != 0) return null;

        int at = _lines.Count;
        if (at > 0 && _lines[at - 1].Length == 0) at--;

        InsertLine(at, name + " {");
        var b = new BlockNode { Name = name, LineIndex = at, Parent = null };
        b.Bind(this);

        string inner = new string(' ', IndentStep);
        int cursor = at + 1;
        foreach (var (k, v) in entries)
        {
            InsertLine(cursor, inner + k + "=" + v);
            var se = new ScalarEntry { Key = k, Value = v, LineIndex = cursor, Parent = b };
            se.Bind(this);
            b.Children.Add(se);
            cursor++;
        }
        InsertLine(cursor, "}");
        Top.Add(b);
        return b;
    }

    // -------------------------------------------------------------- serialize

    public string Serialize()
    {
        var sb = new StringBuilder(RawText.Length + 256);
        for (int i = 0; i < _lines.Count; i++)
        {
            if (i > 0) sb.Append(Newline);
            sb.Append(_lines[i]);
        }
        return sb.ToString();
    }

    /// <summary>
    /// The legacy codepage used by the shipped Russian content.
    ///
    /// .NET Framework has cp1251 built in, so the WinForms build needs nothing extra.
    /// .NET Core (used by the console test harness) does NOT ship it, so there the
    /// provider must be registered explicitly -- without it, 9 of the 3196 official
    /// files throw NotSupportedException and cannot be opened at all.
    /// </summary>
    public static System.Text.Encoding LegacyEncoding
    {
        get
        {
#if NETCOREAPP
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            return Encoding.GetEncoding(1251);
#else
            return Encoding.GetEncoding(1251);
#endif
        }
    }

    public byte[] ToBytes()
    {
        var text = Serialize();
        System.Text.Encoding enc = SourceEncoding switch
        {
            AtomEncodingKind.Utf8Bom => new UTF8Encoding(true),
            AtomEncodingKind.Utf16Le => new UnicodeEncoding(false, true),
            AtomEncodingKind.Utf16Be => new UnicodeEncoding(true, true),
            AtomEncodingKind.Legacy => LegacyEncoding,
            _ => new UTF8Encoding(false),
        };
        // GetBytes() NEVER emits the BOM: the constructor's byteOrderMark flag only
        // controls GetPreamble(). Writing the body alone silently stripped the mark
        // from every UTF-8-BOM / UTF-16 file, so the saved file came back WITHOUT its
        // BOM and the next read decoded it as plain UTF-8 -- mojibake, and R6
        // ("saved in the same encoding") broken. Found by the CLI smoke test on a real
        // UTF-16LE corpus file; the GUI's Save path shares this method and was hit by
        // the same bug. Raw text round-trips (R1) never caught it: they never go
        // through bytes.
        byte[] preamble = enc.GetPreamble();
        byte[] body = enc.GetBytes(text);
        if (preamble.Length == 0) return body;
        var res = new byte[preamble.Length + body.Length];
        Buffer.BlockCopy(preamble, 0, res, 0, preamble.Length);
        Buffer.BlockCopy(body, 0, res, preamble.Length, body.Length);
        return res;
    }

    /// <summary>Writes to a new path without touching the original.</summary>
    public void SaveAs(string path) => File.WriteAllBytes(path, ToBytes());

    /// <summary>Writes over the original, keeping a .bak copy (ary>
    public void Save(string path)
    {
        if (File.Exists(path)) File.Copy(path, path + ".bak", overwrite: true);
        File.WriteAllBytes(path, ToBytes());
    }

    // ------------------------------------------------------------------ parse

    public static AtomDocument ParseFile(string path)
    {
        var bytes = File.ReadAllBytes(path);
        var (text, kind) = Decode(bytes);
        var doc = Parse(text);
        doc.SourceEncoding = kind;
        return doc;
    }

    public static AtomDocument Parse(string text)
    {
        var doc = new AtomDocument { RawText = text };
        doc.Newline = text.Contains("\r\n") ? "\r\n" : "\n";
        doc._lines = SplitLines(text);

        var stack = new Stack<BlockNode>();

        for (int i = 0; i < doc._lines.Count; i++)
        {
            string raw = doc._lines[i];
            string code = StripComment(raw).Trim();
            if (code.Length == 0) continue;

            // Consume any leading closers on this line.
            while (code.Length > 0 && code[0] == '}')
            {
                if (stack.Count > 0) stack.Pop();
                code = code[1..].TrimStart();
            }
            if (code.Length == 0) continue;

            bool opens = code.EndsWith("{");
            string head = opens ? code[..^1].TrimEnd() : code;
            if (head.Length == 0) continue;

            if (opens)
            {
                string name = head, inline = null;
                int eq = head.IndexOf('=');
                if (eq >= 0) { name = head[..eq].Trim(); inline = head[(eq + 1)..].Trim(); }

                var b = new BlockNode { Name = name, InlineValue = inline, LineIndex = i };
                b.Bind(doc);
                if (stack.Count > 0) stack.Peek().Children.Add(b);
                else doc.Top.Add(b);
                stack.Push(b);
            }
            else
            {
                string key = head, val = "";
                int eq = head.IndexOf('=');
                if (eq >= 0) { key = head[..eq].Trim(); val = head[(eq + 1)..].Trim(); }

                var s = new ScalarEntry { Key = key, Value = val, LineIndex = i };
                s.Bind(doc);
                if (stack.Count > 0) stack.Peek().Children.Add(s);
                else doc.RootScalars.Add(s);
            }
        }

        doc.UnclosedDepth = stack.Count;
        foreach (var b in doc.Top) FixupParents(b, null);
        foreach (var s in doc.RootScalars) { s.Parent = null; s.Bind(doc); }
        doc.IndentStep = MeasureIndentStep(doc._lines);
        return doc;
    }

    /// <summary>
    /// Smallest positive indent width in the file, which is the nesting step its author
    /// actually used. A 2-space and a 4-space file are both common in the corpus, so a
    /// fixed "  " would misalign new lines in half of them.
    /// </summary>
    private static int MeasureIndentStep(List<string> lines)
    {
        int best = int.MaxValue;
        foreach (string raw in lines)
        {
            if (raw.Length == 0) continue;
            int i = 0;
            while (i < raw.Length && (raw[i] == ' ' || raw[i] == '\t')) i++;
            if (i == 0 || i == raw.Length) continue;   // no indent, or blank line
            if (i < best) best = i;
            if (best == 1) break;                      // cannot do better
        }
        return best == int.MaxValue ? 2 : best;
    }

    private static void FixupParents(BlockNode b, BlockNode? parent)
    {
        b.Parent = parent;
        foreach (var c in b.Children)
        {
            if (c is BlockNode cb) FixupParents(cb, b);
            else if (c is ScalarEntry se) se.Parent = b;
        }
    }

    /// <summary>Removes a // or # comment from a line, leaving code + leading indent.</summary>
    public static string StripComment(string line)
    {
        bool inStr = false;
        for (int i = 0; i < line.Length; i++)
        {
            char c = line[i];
            if (inStr)
            {
                if (c == '\\') { i++; continue; }
                if (c == '"') inStr = false;
                continue;
            }
            if (c == '"') { inStr = true; continue; }
            if (c == '/' && i + 1 < line.Length && line[i + 1] == '/') return line[..i];
            if (c == '#') return line[..i];
        }
        return line;
    }

    // ----------------------------------------------------------------- decode

    public static (string text, AtomEncodingKind kind) Decode(byte[] bytes)
    {
        if (bytes.Length >= 2 && bytes[0] == 0xFF && bytes[1] == 0xFE)
            return (new UnicodeEncoding(false, true).GetString(bytes, 2, bytes.Length - 2),
                    AtomEncodingKind.Utf16Le);
        if (bytes.Length >= 2 && bytes[0] == 0xFE && bytes[1] == 0xFF)
            return (new UnicodeEncoding(true, true).GetString(bytes, 2, bytes.Length - 2),
                    AtomEncodingKind.Utf16Be);
        if (bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF)
            return (new UTF8Encoding(false).GetString(bytes, 3, bytes.Length - 3),
                    AtomEncodingKind.Utf8Bom);

        try
        {
            return (new UTF8Encoding(false, true).GetString(bytes), AtomEncodingKind.Utf8);
        }
        catch (DecoderFallbackException)
        {
            // Legacy codepage. .NET Core needs the provider registered explicitly,
            // otherwise this throws NotSupportedException and the file cannot be read
            // at all (9 of the 3196 official files take this path).
            return (LegacyEncoding.GetString(bytes), AtomEncodingKind.Legacy);
        }
    }

    // ------------------------------------------------------- structural facts

    /// <summary>
    /// Raw '{' vs '}' counts with // and # comments removed. The only reliable
    /// imbalance test: the tolerant parse hides surplus '}'.
    ///
    /// </summary>
    public static (int open, int close) BraceCounts(string text)
    {
        int o = 0, c = 0;
        bool inStr = false;
        for (int i = 0; i < text.Length; i++)
        {
            char ch = text[i];
            if (inStr)
            {
                if (ch == '\\') { i++; continue; }
                if (ch == '"') inStr = false;
                continue;
            }
            if (ch == '"') { inStr = true; continue; }
            if (ch == '/' && i + 1 < text.Length && text[i + 1] == '/')
            { while (i < text.Length && text[i] != '\n') i++; continue; }
            if (ch == '#')
            { while (i < text.Length && text[i] != '\n') i++; continue; }
            if (ch == '{') o++;
            else if (ch == '}') c++;
        }
        return (o, c);
    }

    /// <summary>True when '{' and '}' counts match over the current text.</summary>
    public bool IsBraceBalanced()
    {
        var (o, c) = BraceCounts(Serialize());
        return o == c;
    }

    /// <summary>
    /// Number of lines the document currently holds. The editor snapshots this at load
    /// time and re-checks brace balance on save, so a structural edit that unbalances
    /// the file is caught before it reaches disk.
    /// </summary>
    public bool IntroducedImbalance(bool wasBalancedAtLoad) =>
        wasBalancedAtLoad && !IsBraceBalanced();
}
