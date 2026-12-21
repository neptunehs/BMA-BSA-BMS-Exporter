using System;
using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace AtomEditor.Core;

/// <summary>
/// A parsed .atom statement. Its text lives in the document's line list, so this is
/// an index into that list plus the parsed fields.
///
/// The rule: "value = the rest of the line", so the split
/// is on the FIRST '=' only.
///
/// Implements INotifyPropertyChanged so grid bindings (DataGridView, DataGrid) see
/// property edits. Without it a BindingList only notifies on Add/Remove, so editing a
/// cell in place would silently not reach the document.
/// </summary>
public sealed class ScalarEntry : INotifyPropertyChanged
{
    private string _key = "";
    private string _value = "";

    /// <summary>Index of the owning line in AtomDocument's line list.</summary>
    public int LineIndex { get; set; }

    public BlockNode? Parent { get; set; }

    public string Key
    {
        get { return _key; }
        set { if (_key == value) return; _key = value; Raise(); }
    }

    public string Value
    {
        get { return _value; }
        set { if (_value == value) return; _value = value; Raise(); }
    }

    /// <summary>Leading whitespace of the original line (spec requirement R3).</summary>
    public string Indent
    {
        get
        {
            string raw = _doc != null ? _doc.LineAt(LineIndex) : "";
            int i = 0;
            while (i < raw.Length && (raw[i] == ' ' || raw[i] == '\t')) i++;
            return raw.Substring(0, i);
        }
    }

    private AtomDocument? _doc;

    /// <summary>
    /// Binds this entry to its document and registers it for line-index bookkeeping.
    /// Idempotent: parsing binds root scalars twice, and a duplicate registration would
    /// make the index shift apply twice.
    /// </summary>
    internal void Bind(AtomDocument d)
    {
        if (ReferenceEquals(_doc, d)) return;
        _doc = d;
        d.RegisterTracked(this);
    }

    /// <summary>The document this entry writes through, or null when unbound.</summary>
    public AtomDocument? Document => _doc;

    public bool ValueContainsEquals { get { return _value.Contains('='); } }

    /// <summary>
    /// Writes key/value back to the owning line, preserving indentation and any
    /// trailing comment. This is what keeps an edit local: nothing else is touched.
    /// </summary>
    public void Commit()
    {
        if (_doc == null) return;
        string raw = _doc.LineAt(LineIndex);

        string comment = "";
        int cut = CommentStart(raw);
        if (cut >= 0) comment = raw.Substring(cut);

        string indent = Indent;
        string eq = _key.Length == 0 ? "" : "=";
        _doc.ReplaceLine(LineIndex, indent + _key + eq + _value + comment);
    }

    /// <summary>Index of the comment start within a raw line, or -1 when none.</summary>
    public static int CommentStart(string line)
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
            if (c == '/' && i + 1 < line.Length && line[i + 1] == '/') return i;
            if (c == '#') return i;
        }
        return -1;
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    private void Raise([CallerMemberName] string? prop = null)
    {
        if (PropertyChanged != null) PropertyChanged(this, new PropertyChangedEventArgs(prop));
    }

    public override string ToString() { return _key + "=" + _value; }
}
