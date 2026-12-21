namespace AtomEditor.Core;

/// <summary>
/// Text the tokenizer did not recognise. Preserved verbatim so that
/// structure-preserving round-trip (spec requirement R5) holds even on the
/// 8 brace-damaged official files.
/// </summary>
public sealed class OpaqueNode
{
    /// <summary>Raw text, exactly as it appeared (may span lines).</summary>
    public string Text { get; set; } = "";

    public OpaqueNode Clone() => new() { Text = Text };

    public override string ToString() => Text.Length > 40
        ? Text[..40].Replace("\n", "\\n") + "..."
        : Text.Replace("\n", "\\n");
}
