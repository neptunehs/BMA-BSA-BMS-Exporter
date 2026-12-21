using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Linq;
using System.Windows.Forms;
using AtomEditor.Core;

namespace AtomEditor.App;

/// <summary>
/// Typed editors for the attachment / child keys whose values have real structure
///
///
/// Every vector editor here is <b>N-generic</b>: it preserves whatever component count the
/// file already has. That is not a stylistic choice -- measured over the corpus,
/// <c>trans</c> is 7 floats in 7988 lines and <b>4 floats in 7177</b>, and <c>frame</c> is a
/// bare value in 4333 of its 12369 lines. An editor that normalised arity would silently
/// rewrite legal content into a different shape.
/// </summary>
internal static class TypedEditors
{
    /// <summary>
    /// Builds the right editor for one key, or null when the key has no special shape and
    /// should stay a plain text box.
    /// </summary>
    internal static Control? For(ScalarEntry entry, Action onChanged)
    {
        switch (entry.Key)
        {
            // 7-or-4 floats; N-generic so both survive
            case "coord":
            case "trans":
                return VectorRow(entry, onChanged);

            // 4 components (omni) or 13 floats (light_alterator); also N-generic
            case "key":
                return VectorRow(entry, onChanged);

            // A/B with B optional -- frame's +0x0C defaults to 10000.0 ("to the end"),
            // which is why a bare "frame=0.01" is the idiomatic form.
            case "frame":
            case "time":
                return PairRow(entry, onChanged);

            // valid only 0..6, else the engine stores 0 (
            case "logic_state":
                return IntRow(entry, 0, 6, onChanged);

            // clamped [0,255]
            case "surface":
                return IntRow(entry, 0, 255, onChanged);

            // Boolean flags: the engine accepts a fixed literal set and treats anything
            // else as FALSE . A dropdown is not a convenience
            // here, it is the only way to avoid writing a value that silently does
            // nothing. The current value is kept even when unrecognised, so the editor
            // never silently rewrites the file to fix it behind the user's back.
            case "compass":
            case "bboxtop":
            case "nopscale":
            case "restart":
            case "iina":
                return BooleanRow(entry, onChanged);

            default:
                return null;
        }
    }

    /// <summary>
    /// Dropdown over the engine's boolean literals, annotated with the flag bit so the
    /// value is traceable to <c>+0x28</c>.
    /// </summary>
    private static Control BooleanRow(ScalarEntry entry, Action onChanged)
    {
        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };

        var box = new ComboBox
        {
            DropDownStyle = ComboBoxStyle.DropDown,     // editable: keep unknown values visible
            Width = 150,
        };
        box.Items.Add("(未设置 / absent)");
        foreach (string t in SlashVector.BooleanTrueLiterals) box.Items.Add(t + "  → true");
        foreach (string f in SlashVector.BooleanFalseLiterals) box.Items.Add(f + "  → false");
        box.SelectedIndex = 0;

        // Show the file's own value; if it is not a recognised literal, say so rather
        // than snapping the box to a legal value (which would rewrite the file silently).
        box.Text = entry.Value.Trim();
        if (!SlashVector.IsBooleanLiteral(box.Text))
            box.ForeColor = Color.Firebrick;

        box.SelectedIndexChanged += delegate
        {
            string v = Clean(box.SelectedItem as string);
            if (v == "(未设置 / absent)") v = "";
            if (entry.Value == v) return;
            entry.Value = v;
            entry.Commit();
            box.ForeColor = SlashVector.IsBooleanLiteral(v) ? Color.Black : Color.Firebrick;
            onChanged();
        };

        row.Controls.Add(box);

        string bit = SlashVector.FlagBitFor(entry.Key);
        if (bit != null)
        {
            row.Controls.Add(new Label
            {
                Text = "+0x28 " + bit,
                ForeColor = Color.DimGray,
                AutoSize = true,
                Margin = new Padding(8, 5, 0, 0),
            });
        }

        if (!SlashVector.IsBooleanLiteral(entry.Value.Trim()) && entry.Value.Trim().Length > 0)
        {
            row.Controls.Add(new Label
            {
                Text = "引擎会当作 FALSE / engine treats this as FALSE",
                ForeColor = Color.Firebrick,
                AutoSize = true,
                Margin = new Padding(8, 5, 0, 0),
            });
        }

        return row;
    }

    private static string Clean(string? item)
    {
        if (item == null) return "";
        int i = item.IndexOf("  →", StringComparison.Ordinal);
        return (i > 0 ? item.Substring(0, i) : item).Trim();
    }

    // ------------------------------------------------------------- vector row

    /// <summary>
    /// One text box per '/'-separated component, plus +/- to change the count
    /// <b>explicitly</b>. Editing a component never changes the count.
    /// </summary>
    private static Control VectorRow(ScalarEntry entry, Action onChanged)
    {
        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        var vec = SlashVector.Parse(entry.Value);

        // trans/coord have exactly two legal layouts; anything else the engine discards
        // so say so instead of showing blank headers.
        string[]? layout = SlashVector.LayoutFor(vec.Count);
        bool engineAccepts = layout != null;

        var boxes = new List<TextBox>();
        for (int i = 0; i < vec.Parts.Count; i++)
        {
            int idx = i;
            var tb = new TextBox
            {
                Text = vec.Parts[i],
                Width = 74,
                Font = new Font("Consolas", 8.5f),
                Tag = vec,
            };
            tb.LostFocus += delegate
            {
                SlashVector v = (SlashVector)tb.Tag!;
                // A non-numeric component is legal in the file (key's AARRGGBB), so it is
                // accepted; only the arity is protected.
                v.TrySetComponent(idx, tb.Text);
                Commit(entry, v, onChanged);
            };
            boxes.Add(tb);

            if (layout != null)
            {
                row.Controls.Add(new Label
                {
                    Text = layout[i],
                    AutoSize = true,
                    ForeColor = Color.DimGray,
                    Margin = new Padding(0, 5, 2, 0),
                });
            }
            row.Controls.Add(tb);
        }

        var add = new Button { Text = "+", Width = 26, Height = 22, Margin = new Padding(4, 0, 0, 0) };
        add.Click += delegate
        {
            SlashVector v = (SlashVector)boxes[0].Tag!;
            v.AddComponent("0");
            Commit(entry, v, onChanged);
        };
        row.Controls.Add(add);

        var minus = new Button { Text = "−", Width = 26, Height = 22, Margin = new Padding(2, 0, 0, 0) };
        minus.Click += delegate
        {
            SlashVector v = (SlashVector)boxes[0].Tag!;
            if (v.Count <= 1) return;             // never reduce to an empty value
            v.RemoveComponent(v.Count - 1);
            Commit(entry, v, onChanged);
        };
        row.Controls.Add(minus);

        if (!engineAccepts)
        {
            row.Controls.Add(new Label
            {
                Text = $"{vec.Count} 分量不是 4 或 7 —— 引擎会静默丢弃 / engine discards this",
                ForeColor = Color.Firebrick,
                AutoSize = true,
                Margin = new Padding(8, 5, 0, 0),
            });
        }

        return row;
    }

    // --------------------------------------------------------------- pair row

    private static Control PairRow(ScalarEntry entry, Action onChanged)
    {
        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        var vec = SlashVector.Parse(entry.Value);

        TextBox a = MakeBox(vec.Count > 0 ? vec.Parts[0] : "");
        TextBox b = MakeBox(vec.Count > 1 ? vec.Parts[1] : "");

        a.LostFocus += delegate { Commit(entry, Rebuild(vec, a.Text, b.Text, vec.Count > 1), onChanged); };
        b.LostFocus += delegate { Commit(entry, Rebuild(vec, a.Text, b.Text, vec.Count > 1), onChanged); };

        row.Controls.Add(a);
        row.Controls.Add(new Label { Text = "/", AutoSize = true, Margin = new Padding(4, 5, 4, 0) });
        row.Controls.Add(b);

        if (entry.Key == "frame")
        {
            row.Controls.Add(new Label
            {
                Text = "(B 省略 = 播到结尾 10000 / B omitted = play to end)",
                ForeColor = Color.DimGray,
                AutoSize = true,
                Margin = new Padding(8, 5, 0, 0),
            });
        }
        return row;
    }

    /// <summary>
    /// Rebuilds the vector, keeping the ORIGINAL arity. A blank second box on a value that
    /// only ever had one component writes back one component, not two.
    /// </summary>
    private static SlashVector Rebuild(SlashVector old, string a, string b, bool hadTwo)
    {
        var v = new SlashVector();
        v.Parts.Add(a.Trim());
        if (hadTwo || b.Trim().Length > 0) v.Parts.Add(b.Trim());
        return v;
    }

    // --------------------------------------------------------------- int rows

    private static Control IntRow(ScalarEntry entry, int min, int max, Action onChanged)
    {
        int n;
        if (!int.TryParse(entry.Value, NumberStyles.Integer,
                          CultureInfo.InvariantCulture, out n)) n = min;
        if (n < min) n = min;
        if (n > max) n = max;

        NumericUpDown num = new NumericUpDown
        {
            Minimum = min,
            Maximum = max,
            Width = 70,
            Value = n,
        };
        num.ValueChanged += delegate
        {
            entry.Value = ((int)num.Value).ToString(CultureInfo.InvariantCulture);
            entry.Commit();
            onChanged();
        };

        var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.Add(num);
        row.Controls.Add(new Label
        {
            Text = $"{min}..{max}",
            ForeColor = Color.DimGray,
            AutoSize = true,
            Margin = new Padding(8, 5, 0, 0),
        });
        return row;
    }

    // --------------------------------------------------------------- helpers

    private static TextBox MakeBox(string text) => new TextBox
    {
        Text = text,
        Width = 90,
        Font = new Font("Consolas", 8.5f),
    };

    private static void Commit(ScalarEntry entry, SlashVector v, Action onChanged)
    {
        string text = v.ToString();
        if (entry.Value == text) return;
        entry.Value = text;
        entry.Commit();
        onChanged();
    }
}
