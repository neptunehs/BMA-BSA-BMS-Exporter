using System;
using System.Collections.Generic;
using System.Drawing;
using System.Linq;
using System.Windows.Forms;
using AtomEditor.Core;

namespace AtomEditor.App;

/// <summary>
/// The add/delete affordances shown at the top of every block pane.
///
/// Every action here routes through <see cref="StructureOps"/> for validation, because
/// the grammar is unforgiving in ways the user cannot see: a value containing '#' or
/// '//' is silently truncated on the next read, and a missing arena_bonuses number
/// silently truncates the whole list. The bar therefore refuses illegal input up
/// front instead of writing it and hoping a diagnostic catches it.
/// </summary>
internal sealed class StructureBar : FlowLayoutPanel
{
    private readonly BlockNode _block;

    /// <summary>Raised after the block's children changed, so the pane must be rebuilt.</summary>
    internal event Action StructureChanged;

    internal StructureBar(BlockNode block)
    {
        _block = block;
        FlowDirection = FlowDirection.LeftToRight;
        WrapContents = false;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        Margin = new Padding(0, 0, 0, 8);
        Build();
    }

    private void Build()
    {
        Controls.Clear();

        // Some blocks can only hold numeric children (arena_bonuses/N). Offering a free
        // name box there would invite an illegal one.
        bool numeric = _block.Name == "arena_bonuses";

        Button addKey = MakeButton(Loc.T("btn.addKey"), () => AddScalar());
        Button addBlock = numeric ? null : MakeButton(Loc.T("btn.addBlock"), () => AddBlock());

        Controls.Add(addKey);
        if (addBlock != null) Controls.Add(addBlock);

        Controls.Add(new Label
        {
            Text = numeric
                ? Loc.T("hint.arenaBonus")
                : Loc.T("misc.structureHint"),
            ForeColor = Color.DimGray,
            AutoSize = true,
            Margin = new Padding(10, 6, 0, 0),
        });
    }

    // -------------------------------------------------------------- add scalar

    private void AddScalar()
    {
        // Offer the keys this block already uses as suggestions -- the corpus vocabulary
        // for the block -- so the common case needs no typing at all.
        var suggestions = _block.Scalars.Select(s => s.Key)
                          .Concat(SuggestedKeysFor(_block))
                          .Distinct()
                          .OrderBy(k => k, StringComparer.Ordinal)
                          .ToList();

        using (var dlg = new PromptDialog(Loc.T("dlg.addKeyTitle"),
                                          Loc.T("col.key"), Loc.T("col.value"),
                                          suggestions))
        {
            if (dlg.ShowDialog(FindForm()) != DialogResult.OK) return;

            string key = dlg.Key.Trim();
            string value = dlg.Value.Trim();

            string err = StructureOps.RejectName(key, Loc.T("col.key"))
                      ?? StructureOps.RejectValue(value);
            if (err != null) { Warn(err); return; }

            if (StructureOps.HasKey(_block, key))
            {
                if (MessageBox.Show(FindForm(),
                        Loc.T("ask.dupKey"),
                        Loc.T("app.title"), MessageBoxButtons.YesNo,
                        MessageBoxIcon.Warning) != DialogResult.Yes)
                    return;
            }

            CommitPendingEdits();
            var added = _block.AddScalar(key, value);
            if (added == null) { Warn(Loc.T("err.noCloseBrace")); return; }

            Raise();
        }
    }

    /// <summary>
    /// Extra keys to suggest beyond the ones already in the file. Kept short and only
    /// where the spec actually enumerates a small closed set; guessing a large vocabulary
    /// would be inventing format knowledge the spec does not record.
    /// </summary>
    private static IEnumerable<string> SuggestedKeysFor(BlockNode b)
    {
        switch (b.Name)
        {
            case "arena_bonuses": return new[] { "logbits", "defense", "attack" };
            case "animations": return new[] { "attack", "move", "hit", "death", "idle" };
            default: return Array.Empty<string>();
        }
    }

    // --------------------------------------------------------------- add block

    private void AddBlock()
    {
        using (var dlg = new PromptDialog(Loc.T("dlg.addBlockTitle"),
                                          Loc.T("col.key"), "", null))
        {
            if (dlg.ShowDialog(FindForm()) != DialogResult.OK) return;

            string name = dlg.Key.Trim();
            string err = StructureOps.RejectName(name, Loc.T("col.key"));
            if (err != null) { Warn(err); return; }

            if (_block.Blocks.Any(b => b.Name == name))
            {
                Warn(Loc.T("err.dupBlockName"));
                return;
            }

            CommitPendingEdits();
            try
            {
                _block.AddBlock(name);
            }
            catch (InvalidOperationException)
            {
                Warn(Loc.T("err.noCloseBrace"));
                return;
            }
            Raise();
        }
    }

    // ------------------------------------------------------------------ shared

    private void CommitPendingEdits()
    {
        Control? host = Parent;
        while (host != null && !(host is BlockEditorPanel)) host = host.Parent;
        (host as BlockEditorPanel)?.CommitPending();
    }

    private void Raise()
    {
        if (StructureChanged != null) StructureChanged();
    }

    private void Warn(string message) =>
        MessageBox.Show(FindForm(), message, Loc.T("err.title"),
                        MessageBoxButtons.OK, MessageBoxIcon.Warning);

    private static Button MakeButton(string text, Action onClick)
    {
        var b = new Button { Text = text, AutoSize = true, Height = 26, Margin = new Padding(0, 0, 6, 0) };
        b.Click += delegate { onClick(); };
        return b;
    }
}

/// <summary>
/// Minimal two-field input dialog. Built in code so it can host a combo box of
/// suggestions for the key without a second form.
/// </summary>
internal sealed class PromptDialog : Form
{
    private readonly ComboBox _key;
    private readonly TextBox _value;

    internal string Key => _key.Text;
    internal string Value => _value.Text;

    internal PromptDialog(string title, string keyLabel, string valueLabel,
                          IEnumerable<string>? suggestions)
    {
        Text = title;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        StartPosition = FormStartPosition.CenterParent;
        MinimizeBox = false;
        MaximizeBox = false;
        ShowInTaskbar = false;
        ClientSize = new Size(420, valueLabel.Length > 0 ? 130 : 100);
        Font = new Font("Microsoft Sans Serif", 8.5f);

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Top,
            ColumnCount = 2,
            RowCount = valueLabel.Length > 0 ? 2 : 1,
            Padding = new Padding(10),
            AutoSize = true,
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 90));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));

        _key = new ComboBox { Dock = DockStyle.Fill, DropDownStyle = ComboBoxStyle.DropDown };
        if (suggestions != null)
            foreach (string s in suggestions) _key.Items.Add(s);
        _value = new TextBox { Dock = DockStyle.Fill, Font = new Font("Consolas", 8.5f) };

        layout.Controls.Add(new Label { Text = keyLabel, Dock = DockStyle.Fill }, 0, 0);
        layout.Controls.Add(_key, 1, 0);
        if (valueLabel.Length > 0)
        {
            layout.Controls.Add(new Label { Text = valueLabel, Dock = DockStyle.Fill }, 0, 1);
            layout.Controls.Add(_value, 1, 1);
        }

        var ok = new Button { Text = "OK", DialogResult = DialogResult.OK, Width = 80 };
        var cancel = new Button { Text = Loc.T("btn.cancel"), DialogResult = DialogResult.Cancel, Width = 80 };
        var buttons = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.RightToLeft,
            Dock = DockStyle.Bottom,
            Height = 44,
            Padding = new Padding(10),
        };
        buttons.Controls.Add(cancel);
        buttons.Controls.Add(ok);

        Controls.Add(layout);
        Controls.Add(buttons);
        AcceptButton = ok;
        CancelButton = cancel;
    }
}
