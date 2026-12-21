namespace AtomEditor.Core;

/// <summary>
/// A parsed .atom block: "NAME {" ... "}". Children are ScalarEntry or BlockNode in
/// original file order (spec requirement R4).
/// </summary>
public sealed class BlockNode
{
    /// <summary>Index of the header line in the document's line list.</summary>
    public int LineIndex { get; set; }

    /// <summary>Value between name and '{' on the header line, if any.</summary>
    public string? InlineValue { get; set; }

    public BlockNode? Parent { get; set; }

    public string Name { get; set; } = "";

    /// <summary>Children in file order.</summary>
    public List<object> Children { get; } = new();

    private AtomDocument? _doc;

    /// <summary>
    /// Binds this block to its document and registers it for line-index bookkeeping.
    /// Idempotent, for the same reason as ScalarEntry.Bind.
    /// </summary>
    internal void Bind(AtomDocument d)
    {
        if (ReferenceEquals(_doc, d)) return;
        _doc = d;
        d.RegisterTracked(this);
    }

    /// <summary>The document this block writes through, or null when unbound.</summary>
    public AtomDocument? Document => _doc;

    public bool IsAtBlock => Name.StartsWith("@", StringComparison.Ordinal);

    public IEnumerable<ScalarEntry> Scalars => Children.OfType<ScalarEntry>();
    public IEnumerable<BlockNode> Blocks => Children.OfType<BlockNode>();

    public ScalarEntry? Scalar(string key) =>
        Children.OfType<ScalarEntry>().FirstOrDefault(s => s.Key == key);

    public List<ScalarEntry> ScalarsOf(string key) =>
        Children.OfType<ScalarEntry>().Where(s => s.Key == key).ToList();

    public BlockNode? Block(string name) =>
        Children.OfType<BlockNode>().FirstOrDefault(b => b.Name == name);

    public List<BlockNode> BlocksOf(string name) =>
        Children.OfType<BlockNode>().Where(b => b.Name == name).ToList();

    public IEnumerable<ScalarEntry> AllScalars()
    {
        foreach (var c in Children)
        {
            if (c is ScalarEntry s) yield return s;
            else if (c is BlockNode b)
                foreach (var d in b.AllScalars()) yield return d;
        }
    }

    /// <summary>Dotted path used in diagnostics, e.g. arena_params/longattack.</summary>
    public string Path
    {
        get
        {
            if (Parent is null) return Name;
            var p = Parent.Path;
            return p.Length == 0 ? Name : p + "/" + Name;
        }
    }

    // -------------------------------------------------------------- mutation

    /// <summary>
    /// Indentation to use for a NEW direct child of this block.
    ///
    /// Taken from the block's existing children when it has any, so an append always
    /// matches its neighbours; otherwise derived from the header using the document's
    /// own measured indent step. Never a hardcoded two spaces -- the corpus contains
    /// 2-, 4-, 6- and 8-space files.
    /// </summary>
    public string ChildIndent()
    {
        foreach (object c in Children)
        {
            int idx = c is ScalarEntry s ? s.LineIndex : ((BlockNode)c).LineIndex;
            string raw = _doc?.LineAt(idx);
            if (string.IsNullOrEmpty(raw)) continue;
            return IndentOf(raw);
        }
        return IndentOfHeader() + new string(' ', _doc?.IndentStep ?? 2);
    }

    private static string IndentOf(string raw)
    {
        int i = 0;
        while (i < raw.Length && (raw[i] == ' ' || raw[i] == '\t')) i++;
        return raw[..i];
    }

    /// <summary>
    /// Adds "key=value" as the last child of this block, just before its closing brace.
    /// Returns the new entry, or null when the block has no locatable close brace --
    /// in which case nothing is written, so an unbalanced file is never made worse.
    /// </summary>
    public ScalarEntry? AddScalar(string key, string value)
    {
        if (_doc is null) return null;
        int close = FindCloseLine();
        if (close < 0) return null;

        string indent = ChildIndent();
        _doc.InsertLine(close, $"{indent}{key}={value}");
        var e = new ScalarEntry { Key = key, Value = value, LineIndex = close, Parent = this };
        e.Bind(_doc);
        Children.Add(e);
        return e;
    }

    /// <summary>Removes a scalar and its line. Returns false when not removable.</summary>
    public bool RemoveScalar(ScalarEntry s)
    {
        if (_doc is null) return false;
        if (!Children.Remove(s)) return false;
        _doc.RemoveLineAt(s.LineIndex);
        return true;
    }

    /// <summary>
    /// Appends a child block "name {" ... "}" and returns it.
    /// The indent follows the document's own step, so the result nests correctly in
    /// both 2-space and 4-space files.
    /// </summary>
    public BlockNode AddBlock(string name, params (string key, string value)[] entries)
    {
        if (_doc is null) throw new InvalidOperationException("block is not bound to a document");
        int close = FindCloseLine();
        if (close < 0) close = _doc.LineCount;

        string indent = ChildIndent();
        string inner = indent + new string(' ', _doc.IndentStep);
        _doc.InsertLine(close, $"{indent}{name} {{");
        var b = new BlockNode { Name = name, LineIndex = close, Parent = this };
        b.Bind(_doc);

        int cursor = close + 1;
        foreach (var (k, v) in entries)
        {
            _doc.InsertLine(cursor, $"{inner}{k}={v}");
            var se = new ScalarEntry { Key = k, Value = v, LineIndex = cursor, Parent = b };
            se.Bind(_doc);
            b.Children.Add(se);
            cursor++;
        }
        _doc.InsertLine(cursor, $"{indent}}}");
        Children.Add(b);
        return b;
    }

    public bool RemoveBlock(BlockNode b)
    {
        if (_doc is null) return false;
        int open = b.LineIndex;
        int close = b.FindCloseLine(_doc);
        if (open < 0 || close < 0) return false;

        for (int i = close; i >= open; i--) _doc.RemoveLineAt(i);

        // Unlink from the tree. This must use b.Parent, not `Parent`: the receiver is
        // the containing block, whose own parent is one level higher, so removing from
        // `Parent` silently failed to detach the child from `Children`.
        if (b.Parent is not null) b.Parent.Children.Remove(b);
        else _doc.Top.Remove(b);
        return true;
    }

    /// <summary>
    /// Line index of the '}' that closes this block, or -1 when unbalanced.
    /// Scans forward balancing braces, ignoring comment tails.
    /// </summary>
    public int FindCloseLine(AtomDocument? doc = null)
    {
        doc ??= _doc;
        if (doc is null) return -1;

        int depth = 0;
        for (int i = LineIndex; i < doc.LineCount; i++)
        {
            string code = AtomDocument.StripComment(doc.LineAt(i));
            foreach (char c in code)
            {
                if (c == '{') depth++;
                else if (c == '}')
                {
                    depth--;
                    if (depth == 0) return i;
                }
            }
        }
        return -1;
    }

    /// <summary>
    /// Renames the block in place, rewriting only its header line.
    ///
    /// The replacement is surgical: the old name is located immediately after the
    /// indentation and exactly that span is swapped. Reconstructing the line from
    /// indent/name/value/comment parts instead would silently drop the spacing between
    /// "{" and a trailing "// comment", reformatting a line the user never touched.
    ///
    /// Used by the arena_bonuses renumbering, which must keep the 1..N sequence
    /// contiguous after a delete.
    /// </summary>
    public bool Rename(string newName)
    {
        if (_doc is null || Name.Length == 0) return false;
        string raw = _doc.LineAt(LineIndex);
        int start = IndentOf(raw).Length;

        if (start + Name.Length > raw.Length ||
            string.CompareOrdinal(raw, start, Name, 0, Name.Length) != 0)
        {
            return false;   // the header no longer looks the way we remember it
        }

        _doc.ReplaceLine(LineIndex, raw[..start] + newName + raw[(start + Name.Length)..]);
        Name = newName;
        return true;
    }

    private string IndentOfHeader() => _doc is null ? "" : IndentOf(_doc.LineAt(LineIndex));

    public override string ToString() => $"{Name} {{ ... }}";
}
