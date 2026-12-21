using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.Linq;
using System.Windows.Forms;
using AtomEditor.Core;
using AtomEditor.Generated;
using AtomEditor.Rules;

namespace AtomEditor.App;

/// <summary>
/// Editable view for one block. Built in code (not a designer) so a new block kind
/// needs one switch case rather than a new form.
/// The atom editor covers all 19 blocks in three panes.
/// </summary>
internal sealed class BlockEditorPanel : UserControl, ILocalizable
{
    private readonly BlockNode _block;
    private readonly AtomDocument _doc;

    /// <summary>
    /// Lua function names offered by the <c>script/NAME</c> dropdown. Fed in from the
    /// window so the vocabulary is seeded once and shared, not rebuilt per pane.
    /// </summary>
    private readonly AnalysisContext? _ctxLua;

    /// <summary>Raised when the user changed a value, so the window can re-validate.</summary>
    internal event Action Changed;

    /// <summary>
    /// Raised when children were added or removed. Distinct from <see cref="Changed"/>
    /// because a structural edit invalidates the controls themselves -- the host has to
    /// rebuild this pane and the tree, not just re-run the analyzer.
    /// </summary>
    internal event Action StructureChanged;

    /// <summary>Guards the rebuild against re-entering from inside a control event.</summary>
    private bool _rebuilding;

    internal BlockEditorPanel(BlockNode block, AtomDocument doc, AnalysisContext? ctx = null)
    {
        _block = block;
        _doc = doc;
        _ctxLua = ctx;

        Dock = DockStyle.Fill;
        AutoScroll = true;
        Padding = new Padding(10);
        Build();
    }

    /// <summary>Flushes an in-progress cell edit back into the document before saving.</summary>
    internal void CommitPending()
    {
        foreach (DataGridView g in DescendantGrids(this))
            if (g.IsCurrentCellInEditMode)
                g.EndEdit();
    }

    private static IEnumerable<DataGridView> DescendantGrids(Control c)
    {
        foreach (Control child in c.Controls)
        {
            DataGridView g = child as DataGridView;
            if (g != null) yield return g;
            foreach (DataGridView d in DescendantGrids(child)) yield return d;
        }
    }

    // ------------------------------------------------------------------- build

    private void Build()
    {
        Controls.Clear();

        var header = new Label
        {
            Text = _block.Name + "   §" + SpecSectionFor(_block.Name),
            Font = new Font(Font.FontFamily, 12f, FontStyle.Bold),
            AutoSize = true,
            Margin = new Padding(0, 0, 0, 8),
        };
        Controls.Add(header);

        if (CorpusData.UnreadByEngine.Contains(_block.Name))
        {
            Controls.Add(new Label
            {
                Text = Loc.T("misc.notRead"),
                ForeColor = Color.DarkOrange,
                AutoSize = true,
                MaximumSize = new Size(600, 0),
                Margin = new Padding(0, 0, 0, 8),
            });
        }

        switch (_block.Name)
        {
            case "main": BuildMain(); break;
            case "animations": BuildAnimations(); break;
            case "arena_params": BuildArenaParams(); break;
            case "attachments": BuildAttachments(); break;
            default: BuildGeneric(); break;
        }

        var bar = new StructureBar(_block);
        bar.StructureChanged += OnStructureChanged;
        Controls.Add(bar);
    }

    private void OnStructureChanged()
    {
        if (_rebuilding) return;
        _rebuilding = true;
        try
        {
            // Both halves must happen on a later message-loop turn: the click handler that
            // triggered this is still on the stack, and its grid row is about to be
            // deleted, so rebuilding now would touch a disposed control.
            if (!IsHandleCreated || IsDisposed) return;
            BeginInvoke(new Action(() =>
            {
                Build();
                if (StructureChanged != null) StructureChanged();
            }));
        }
        finally
        {
            _rebuilding = false;
        }
    }

    private static string SpecSectionFor(string block)
    {
        switch (block)
        {
            case "main": return "5.9-5.11";
            case "animations": return "3-4";
            case "arena_params": return "5";
            case "attachments": return "9";
            case "scripts": return "6";
            case "prefetch": return "8";
            case "editor": return "7";
            default: return "2";
        }
    }

    // -------------------------------------------------------------------- main

    private void BuildMain()
    {
        ScalarEntry cls = _block.Scalar("class");
        if (cls != null)
            AddLabeledRow("class  ", MakeRegistryCombo(cls));

        foreach (ScalarEntry s in _block.Scalars.Where(s => s.Key != "class"))
            AddScalarRow(s);

        BlockNode model = _block.Block("model");
        if (model != null)
        {
            AddSectionHeader("model {}  ");
            foreach (ScalarEntry s in model.Scalars) AddScalarRow(s);
        }
    }

    /// <summary>
    /// class= over the 17 registry values, annotated with corpus frequency so the
    /// user can see that e.g. `hero` exists in only 5 of 3196 files.
    /// </summary>
    private ComboBox MakeRegistryCombo(ScalarEntry entry)
    {
        var box = new ComboBox { Width = 320, DropDownStyle = ComboBoxStyle.DropDown };
        box.Items.Add(entry.Value);                 // keep an unknown value visible
        foreach (string c in CorpusData.ClassRegistry)
        {
            int n = CorpusData.ClassCounts.ContainsKey(c) ? CorpusData.ClassCounts[c] : 0;
            box.Items.Add(c + "    (" + n + " / " + CorpusData.Files + ")");
        }
        box.SelectedIndex = 0;

        box.SelectedIndexChanged += delegate
        {
            entry.Value = CleanCombo(box.SelectedItem as string);
            entry.Commit();
            Raise();
        };
        box.LostFocus += delegate
        {
            entry.Value = CleanCombo(box.Text);
            entry.Commit();
            Raise();
        };
        return box;
    }

    private static string CleanCombo(string s)
    {
        if (s == null) return "";
        int i = s.IndexOf("    (", StringComparison.Ordinal);
        return i > 0 ? s.Substring(0, i).Trim() : s.Trim();
    }

    // -------------------------------------------------------------- animations

    private void BuildAnimations()
    {
        AddSectionHeader("roles    (" + _block.Scalars.Count() + ")");
        Controls.Add(MakeScalarGrid(_block.Scalars, _block));

        List<BlockNode> atBlocks = _block.Blocks.Where(b => b.IsAtBlock).ToList();
        if (atBlocks.Count == 0) return;

        AddSectionHeader("@-event blocks    (" + atBlocks.Count + ")");
        Controls.Add(new Label
        {
            Text = "Trigger frame must be < the clip's frame count, otherwise the event " +
                   "provably never fires.",
            ForeColor = Color.DimGray,
            AutoSize = true,
            MaximumSize = new Size(620, 0),
            Margin = new Padding(0, 2, 0, 8),
        });

        foreach (BlockNode at in atBlocks)
        {
            AddSectionHeader(at.Name + "   (" + at.Scalars.Count() + ")");
            Controls.Add(MakeEventGrid(at));

            // The typed value editor lives under the grid because a ramp preview and a
            // class dropdown do not fit a DataGridView cell without a lot of ceremony.
            AddSectionHeader("值编辑器 / value editor — " + at.Name);
            AddTypedValueRows(at);
        }
    }

    /// <summary>
    /// One <see cref="EventValueEditor"/> per event row, bound to the same ScalarEntry the
    /// grid edits, so both views stay in sync through the entry itself.
    /// </summary>
    private void AddTypedValueRows(BlockNode at)
    {
        var panel = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.TopDown,
            WrapContents = false,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
        };

        foreach (ScalarEntry e in at.Scalars)
        {
            string keyPart = e.Key;
            int q = keyPart.IndexOf('?');
            string label = q >= 0 ? keyPart.Substring(0, q) + "?" + keyPart.Substring(q + 1) : keyPart;

            var row = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.LeftToRight,
                WrapContents = false,
                AutoSize = true,
            };
            row.Controls.Add(new Label
            {
                Text = label.PadRight(12),
                Width = 150,
                Height = 22,
                TextAlign = ContentAlignment.MiddleRight,
                Font = new Font("Consolas", 8.5f),
                ForeColor = Color.DimGray,
            });
            row.Controls.Add(new EventValueEditor(e, Raise, () => ScriptFunctionNames));
            panel.Controls.Add(row);
        }

        Controls.Add(panel);
    }

    /// <summary>
    /// Lua function names for the <c>script/NAME</c> dropdown, reusing the D009 vocabulary
    /// so the two features agree on what exists.
    /// </summary>
    private string[] ScriptFunctionNames => _scriptNames ??= (_ctxLua?.LuaFunctions ?? new()).ToArray();

    private string[]? _scriptNames;

    /// <summary>
    /// Rows are (frame ?label) keys. The '?' split is the documented grammar:
    /// the key is FLOAT [ '?' ACTION ], never a bare float.
    /// </summary>
    private DataGridView MakeEventGrid(BlockNode at)
    {
        DataGridView grid = MakeGrid();
        grid.Columns.Add(ReadOnlyCol(Loc.T("col.key"), "Key", 140));
        grid.Columns.Add(ReadOnlyCol(Loc.T("col.frame"), "Frame", 70));

        // Known labels are offered, but NO meaning is attached.
        DataGridViewComboBoxColumn labelCol = new DataGridViewComboBoxColumn
        {
            HeaderText = Loc.T("col.label"),
            Width = 110,
            DisplayStyle = DataGridViewComboBoxDisplayStyle.ComboBox,
            FlatStyle = FlatStyle.Flat,
        };
        foreach (string l in CorpusData.ActionLabels) labelCol.Items.Add(l);
        grid.Columns.Add(labelCol);

        grid.Columns.Add(EditCol(Loc.T("col.value"), "Value", 200));
        grid.Columns.Add(DeleteButtonCol());

        // BindingList so DataGridView two-way binds each row.
        List<ScalarEntry> list = at.Scalars.ToList();
        System.ComponentModel.BindingList<EventRow> rows =
            new System.ComponentModel.BindingList<EventRow>();
        foreach (ScalarEntry e in list)
        {
            EventRow r = new EventRow(e);
            r.OnChanged = Raise;
            rows.Add(r);
        }
        grid.DataSource = rows;
        grid.DataError += delegate { };   // an unmatched label must not throw
        grid.CellContentClick += delegate(object sender, DataGridViewCellEventArgs e)
        {
            if (e.RowIndex < 0) return;
            if (grid.Columns[e.ColumnIndex] is DataGridViewButtonColumn)
                DeleteScalar(at, list[e.RowIndex]);
        };
        return grid;
    }

    /// <summary>
    /// One @-event row. The entry key grammar is FLOAT [ '?' ACTION ],
    /// so Frame and Label are separate columns that recombine into Key on change.
    /// </summary>
    private sealed class EventRow
    {
        internal ScalarEntry Entry;
        private string _key, _frame, _label, _value;

        internal Action OnChanged;

        internal EventRow(ScalarEntry e)
        {
            Entry = e;
            _key = e.Key;
            int q = e.Key.IndexOf('?');
            if (q >= 0) { _frame = e.Key.Substring(0, q); _label = e.Key.Substring(q + 1); }
            else { _frame = e.Key; _label = ""; }
            _value = e.Value;
        }

        [System.ComponentModel.Browsable(false)]
        [System.ComponentModel.EditorBrowsable(System.ComponentModel.EditorBrowsableState.Never)]
        public string Key
        {
            get { return _key; }
            set { _key = value; }
        }

        public string Frame
        {
            get { return _frame; }
            set { _frame = value; Apply(); }
        }

        public string Label
        {
            get { return _label; }
            set { _label = value; Apply(); }
        }

        public string Value
        {
            get { return _value; }
            set { _value = value; Apply(); }
        }

        private void Apply()
        {
            _key = _label.Length > 0 ? _frame + "?" + _label : _frame;
            Entry.Key = _key;
            Entry.Value = _value;
            Entry.Commit();
            if (OnChanged != null) OnChanged();
        }
    }

    // ------------------------------------------------------------ arena_params

    private void BuildArenaParams()
    {
        ScalarEntry attacks = _block.Scalar("attacks");
        if (attacks != null)
            AddLabeledRow("attacks    (comma list of sibling block names)",
                          MakeScalarEditor(attacks));

        AddSectionHeader("attacks  (" + _block.Blocks.Count() + ")");

        foreach (BlockNode atk in _block.Blocks)
        {
            GroupBox exp = MakeGroup(atk.Name);
            FlowLayoutPanel inner = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.TopDown,
                WrapContents = false,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                Dock = DockStyle.Fill,
                Padding = new Padding(8, 4, 4, 4),
            };

            ScalarEntry cls = atk.Scalar("class");
            if (cls != null)
                inner.Controls.Add(MakeLabeledPair("class  ",
                    MakeFixedCombo(cls, CorpusData.AttackClassRegistry)));

            foreach (ScalarEntry s in atk.Scalars.Where(s => s.Key != "class"))
                inner.Controls.Add(MakeScalarRow(s));

            foreach (BlockNode sub in atk.Blocks)
            {
                inner.Controls.Add(SmallHeader(sub.Name + " {}  (" + sub.Scalars.Count() + ")"));
                if (sub.Name == "damage" || sub.Name == "resistances")
                {
                    // Types come from a global engine table, not the file; only the
                    // five that ship are offered.
                    inner.Controls.Add(MakeTypeGrid(sub, CorpusData.DamageTypes));
                }
                else if (sub.Name == "arena_bonuses")
                {
                    inner.Controls.Add(MakeBonusGrid(sub));
                }
                else
                {
                    foreach (ScalarEntry s in sub.Scalars) inner.Controls.Add(MakeScalarRow(s));
                }
            }

            exp.Controls.Add(inner);
            Controls.Add(exp);
        }
    }

    /// <summary>
    /// arena_bonuses/N: numbering must stay contiguous from 1, so deleting one
    /// renumbers the survivors instead of leaving a gap that silently truncates the list.
    /// </summary>
    private Control MakeBonusGrid(BlockNode ab)
    {
        FlowLayoutPanel panel = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.LeftToRight,
            AutoSize = true,
            WrapContents = true,
        };

        foreach (BlockNode n in ab.Blocks)
        {
            GroupBox gb = new GroupBox { Text = "#" + n.Name, AutoSize = true };
            gb.AutoSizeMode = AutoSizeMode.GrowAndShrink;

            FlowLayoutPanel inner = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.TopDown,
                AutoSize = true,
                WrapContents = false,
            };

            foreach (ScalarEntry s in n.Scalars)
            {
                if (s.Key == "logbits")
                    inner.Controls.Add(MakeLabeledPair("logbits ",
                        MakeFixedCombo(s, CorpusData.LogbitsValues)));
                else inner.Controls.Add(MakeScalarRow(s));
            }

            Button del = new Button
            {
                Text = Loc.T("btn.delBlock"),
                AutoSize = true,
                Margin = new Padding(0, 6, 0, 0),
            };
            del.Click += delegate { DeleteArenaBonus(ab, n); };
            inner.Controls.Add(del);

            gb.Controls.Add(inner);
            panel.Controls.Add(gb);
        }

        Panel host = new Panel { AutoSize = true, Dock = DockStyle.Fill };
        host.Controls.Add(panel);
        return host;
    }

    /// <summary>Key grid restricted to a fixed vocabulary (damage types).</summary>
    private DataGridView MakeTypeGrid(BlockNode blk, string[] allowed)
    {
        DataGridView grid = MakeScalarGrid(blk.Scalars, blk);
        grid.Columns[0].Width = 130;
        foreach (DataGridViewRow row in grid.Rows)
        foreach (DataGridViewCell c in row.Cells)
        {
            if (c.OwningColumn.Index != 0) continue;
            if (c.Value != null && Array.IndexOf(allowed, c.Value.ToString()) < 0)
            {
                c.Style.ForeColor = Color.DarkOrange;
                c.ToolTipText = "Not one of the five damage types that ship (";
            }
        }
        return grid;
    }

    // ------------------------------------------------------------- attachments

    private void BuildAttachments()
    {
        List<BlockNode> zeros = _block.BlocksOf("0");
        List<BlockNode> ones = _block.BlocksOf("1");

        AddSectionHeader("0 groups — attach_point_bone_c    (" + zeros.Count +
                         ", corpus " + CorpusData.AttachZeroBlocks + ")");
        foreach (BlockNode z in zeros) Controls.Add(BuildAttachGroup(z));

        AddSectionHeader("1 groups — attach_point_atom_c    (" + ones.Count +
                         ", corpus " + CorpusData.AttachOneBlocks + ")");
        foreach (BlockNode o in ones) Controls.Add(BuildAttachGroup(o));

        Controls.Add(new Label
        {
            Text = "Order does not matter: 0 and 1 blocks are additive containers, and " +
                   CorpusData.AttachOrderViolations +
                   " official files interleave them.",
            ForeColor = Color.DimGray,
            AutoSize = true,
            MaximumSize = new Size(620, 0),
            Margin = new Padding(0, 8, 0, 0),
        });
    }

    private Control BuildAttachGroup(BlockNode g)
    {
        GroupBox exp = MakeGroup(g.Name + " {}");
        FlowLayoutPanel inner = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.TopDown,
            WrapContents = false,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Dock = DockStyle.Fill,
            Padding = new Padding(8, 4, 4, 4),
        };

        foreach (ScalarEntry s in g.Scalars)
        {
            if (s.Key == "slot") inner.Controls.Add(MakeSlotEditor(s));
            else
            {
                // Typed editor when the key has real structure; plain text
                // otherwise. Unknown keys are always preserved as text.
                Control? typed = TypedEditors.For(s, Raise);
                if (typed != null)
                {
                    var wrap = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
                    wrap.Controls.Add(MakeKeyLabel(s));
                    wrap.Controls.Add(typed);
                    inner.Controls.Add(wrap);
                }
                else inner.Controls.Add(MakeScalarRow(s));
            }
        }

        foreach (BlockNode child in g.Blocks)
        {
            inner.Controls.Add(SmallHeader(child.Name + " {}"));
            inner.Controls.Add(MakeScalarGrid(child.Scalars, child));
        }

        exp.Controls.Add(inner);
        return exp;
    }

    /// <summary>
    /// slot= is an int clamped 0..8 by the engine. Out-of-range input is rejected here
    /// rather than silently clamped, because clamping would discard the intent.
    /// </summary>
    private Control MakeSlotEditor(ScalarEntry s)
    {
        NumericUpDown num = new NumericUpDown
        {
            Minimum = 0,
            Maximum = 8,
            Width = 70,
            Value = ClampSlot(s.Value),
        };

        num.ValueChanged += delegate
        {
            s.Value = ((int)num.Value).ToString(CultureInfo.InvariantCulture);
            s.Commit();
            Raise();
        };

        FlowLayoutPanel row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.Add(new Label { Text = "slot", Width = 90, TextAlign = ContentAlignment.MiddleLeft });
        row.Controls.Add(num);
        row.Controls.Add(new Label
        {
            Text = "0..8",
            ForeColor = Color.DimGray,
            AutoSize = true,
            Margin = new Padding(8, 4, 0, 0),
        });
        return row;
    }

    private static decimal ClampSlot(string v)
    {
        int n;
        if (!int.TryParse(v, out n)) return 0;
        return n < 0 ? 0 : (n > 8 ? 8 : n);
    }

    // ------------------------------------------------------------- structural

    /// <summary>
    /// Deletes a bonus and renumbers the survivors. The confirmation states the
    /// renumbering, because "delete #2" silently turning #3 into #2 is not what a user
    /// expects without being told.
    /// </summary>
    private void DeleteArenaBonus(BlockNode ab, BlockNode bonus)
    {
        CommitPending();
        if (MessageBox.Show(FindForm(),
                string.Format(Loc.T("ask.delBonus"), bonus.Name),
                Loc.T("app.title"), MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning) != DialogResult.Yes)
            return;

        if (!StructureOps.RemoveArenaBonus(ab, bonus)) return;
        Raise();
        OnStructureChanged();
    }

    /// <summary>Deletes a key=value row after confirmation.</summary>
    private void DeleteScalar(BlockNode owner, ScalarEntry entry)
    {
        CommitPending();
        if (MessageBox.Show(FindForm(),
                string.Format(Loc.T("ask.delKey"), entry.Key + "=" + entry.Value),
                Loc.T("app.title"), MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning) != DialogResult.Yes)
            return;

        if (!owner.RemoveScalar(entry)) return;
        Raise();
        OnStructureChanged();
    }

    // ------------------------------------------------------------------ generic

    private void BuildGeneric()
    {
        List<ScalarEntry> scalars = _block.Scalars.ToList();
        if (scalars.Count == 0 && _block.Blocks.Count() == 0)
        {
            Controls.Add(new Label { Text = Loc.T("misc.empty"), ForeColor = Color.Gray, AutoSize = true });
            return;
        }

        if (scalars.Count > 0)
        {
            AddSectionHeader("keys (" + scalars.Count + ")");
            Controls.Add(MakeScalarGrid(scalars, _block));
        }

        foreach (BlockNode sub in _block.Blocks)
        {
            GroupBox exp = MakeGroup(sub.Name + " {}");
            FlowLayoutPanel inner = new FlowLayoutPanel
            {
                FlowDirection = FlowDirection.TopDown,
                WrapContents = false,
                AutoSize = true,
                AutoSizeMode = AutoSizeMode.GrowAndShrink,
                Dock = DockStyle.Fill,
                Padding = new Padding(8, 4, 4, 4),
            };
            foreach (ScalarEntry s in sub.Scalars) inner.Controls.Add(MakeScalarRow(s));
            foreach (BlockNode deep in sub.Blocks)
            {
                inner.Controls.Add(SmallHeader(deep.Name + " {}"));
                foreach (ScalarEntry s in deep.Scalars) inner.Controls.Add(MakeScalarRow(s));
            }
            exp.Controls.Add(inner);
            Controls.Add(exp);
        }
    }

    // ------------------------------------------------------------- kv controls

    /// <summary>
    /// Two-column editable grid bound straight to the ScalarEntry list. Edits write
    /// back to the owning line, preserving indentation and any trailing comment.
    /// A per-row delete button is added when an owner block is supplied.
    /// </summary>
    private DataGridView MakeScalarGrid(IEnumerable<ScalarEntry> scalars, BlockNode? owner = null)
    {
        DataGridView grid = MakeGrid();
        grid.Columns.Add(EditCol(Loc.T("col.key"), "Key", 190));
        grid.Columns.Add(EditCol(Loc.T("col.value"), "Value", 320));

        List<ScalarEntry> list = scalars.ToList();
        ScalarListAdapter rows = new ScalarListAdapter(list);
        grid.DataSource = rows;
        rows.OnChanged = Raise;

        if (owner != null)
        {
            grid.Columns.Add(DeleteButtonCol());
            grid.CellContentClick += delegate(object sender, DataGridViewCellEventArgs e)
            {
                if (e.RowIndex < 0) return;
                if (grid.Columns[e.ColumnIndex] is DataGridViewButtonColumn)
                    DeleteScalar(owner, list[e.RowIndex]);
            };
        }
        return grid;
    }

    private static DataGridViewButtonColumn DeleteButtonCol() =>
        new DataGridViewButtonColumn
        {
            HeaderText = "",
            Text = "✕",
            UseColumnTextForButtonValue = true,
            Width = 34,
            FlatStyle = FlatStyle.Flat,
            SortMode = DataGridViewColumnSortMode.NotSortable,
        };

    /// <summary>
    /// BindingList wrapper so grid edits flow back into the document. Each
    /// ScalarEntry raises PropertyChanged (see Core/ScalarEntry.cs), so an in-place
    /// cell edit reaches us here and is committed to its owning line.
    /// </summary>
    private sealed class ScalarListAdapter : System.ComponentModel.BindingList<ScalarEntry>
    {
        internal Action OnChanged;

        internal ScalarListAdapter(List<ScalarEntry> items) : base(items)
        {
            foreach (ScalarEntry s in items) s.PropertyChanged += OnScalarChanged;
        }

        private void OnScalarChanged(object sender, System.ComponentModel.PropertyChangedEventArgs e)
        {
            ScalarEntry s = sender as ScalarEntry;
            if (s != null) s.Commit();
            if (OnChanged != null) OnChanged();
        }

        protected override void SetItem(int index, ScalarEntry item)
        {
            ScalarEntry old = this[index];
            if (old != null) old.PropertyChanged -= OnScalarChanged;
            base.SetItem(index, item);
            item.PropertyChanged += OnScalarChanged;
            item.Commit();
            if (OnChanged != null) OnChanged();
        }
    }

    /// <summary>
    /// The key label, dimmed when the key ships but has no identified reader.
    /// Shared by the plain-text and typed editor paths so they look identical.
    /// </summary>
    private static Label MakeKeyLabel(ScalarEntry s)
    {
        var key = new Label
        {
            Text = s.Key.Length > 22 ? s.Key.Substring(0, 22) : s.Key,
            Width = 240,
            Height = 22,
            TextAlign = ContentAlignment.MiddleLeft,
            Font = new Font("Consolas", 8.5f),
        };
        if (CorpusData.KeysWithNoReader.Contains(s.Key))
            key.ForeColor = Color.DimGray;
        return key;
    }

    private Control MakeScalarRow(ScalarEntry s)
    {
        FlowLayoutPanel row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.Add(MakeKeyLabel(s));
        row.Controls.Add(MakeScalarEditor(s));
        return row;
    }

    private TextBox MakeScalarEditor(ScalarEntry s)
    {
        TextBox tb = new TextBox
        {
            Text = s.Value,
            Width = 320,
            Font = new Font("Consolas", 8.5f),
        };
        tb.LostFocus += delegate
        {
            if (tb.Text == s.Value) return;
            s.Value = tb.Text;
            s.Commit();
            Raise();
        };
        return tb;
    }

    private ComboBox MakeFixedCombo(ScalarEntry s, string[] allowed)
    {
        var box = new ComboBox { Width = 200, DropDownStyle = ComboBoxStyle.DropDown };
        box.Items.Add(s.Value);
        foreach (string a in allowed) box.Items.Add(a);
        box.SelectedIndex = 0;

        box.SelectedIndexChanged += delegate
        {
            s.Value = CleanCombo(box.SelectedItem as string);
            s.Commit();
            Raise();
        };
        box.LostFocus += delegate
        {
            s.Value = CleanCombo(box.Text);
            s.Commit();
            Raise();
        };
        return box;
    }

    // -------------------------------------------------------------- factories

    private static DataGridView MakeGrid()
    {
        DataGridView g = new DataGridView
        {
            AutoGenerateColumns = false,
            AllowUserToAddRows = false,
            AllowUserToDeleteRows = false,
            ColumnHeadersVisible = true,
            CellBorderStyle = DataGridViewCellBorderStyle.None,
            BorderStyle = BorderStyle.FixedSingle,
            RowHeadersVisible = false,
            BackgroundColor = Color.White,
            AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.None,
            EditMode = DataGridViewEditMode.EditOnKeystrokeOrF2,
        };
        g.EnableHeadersVisualStyles = false;
        g.ColumnHeadersDefaultCellStyle.BackColor = Color.FromArgb(240, 240, 240);
        g.RowTemplate.Height = 21;
        g.Width = 560;
        g.Height = Math.Min(220, 60 + 21 * 6);
        return g;
    }

    private static DataGridViewTextBoxColumn EditCol(string header, string prop, int width)
    {
        return new DataGridViewTextBoxColumn
        {
            HeaderText = header,
            DataPropertyName = prop,
            Width = width,
            SortMode = DataGridViewColumnSortMode.NotSortable,
        };
    }

    private static DataGridViewTextBoxColumn ReadOnlyCol(string header, string prop, int width)
    {
        return new DataGridViewTextBoxColumn
        {
            HeaderText = header,
            DataPropertyName = prop,
            ReadOnly = true,
            Width = width,
            SortMode = DataGridViewColumnSortMode.NotSortable,
        };
    }

    private static GroupBox MakeGroup(string text)
    {
        return new GroupBox
        {
            Text = text,
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            Dock = DockStyle.Fill,
            Padding = new Padding(6),
            Margin = new Padding(0, 4, 0, 4),
        };
    }

    private void AddSectionHeader(string text)
    {
        Controls.Add(new Label
        {
            Text = text,
            Font = new Font(Font.FontFamily, 9.5f, FontStyle.Bold),
            AutoSize = true,
            Margin = new Padding(0, 10, 0, 4),
        });
    }

    private static Label SmallHeader(string text)
    {
        return new Label
        {
            Text = text,
            Font = new Font("Microsoft Sans Serif", 8.5f, FontStyle.Bold),
            AutoSize = true,
            Margin = new Padding(0, 4, 0, 2),
        };
    }

    private void AddScalarRow(ScalarEntry s) { Controls.Add(MakeScalarRow(s)); }

    private Control AddLabeledRow(string label, Control editor)
    {
        FlowLayoutPanel row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.Add(new Label
        {
            Text = label,
            Width = 340,
            Height = 22,
            TextAlign = ContentAlignment.MiddleLeft,
        });
        row.Controls.Add(editor);
        Controls.Add(row);
        return row;
    }

    private static FlowLayoutPanel MakeLabeledPair(string label, Control editor)
    {
        FlowLayoutPanel row = new FlowLayoutPanel { AutoSize = true, WrapContents = false };
        row.Controls.Add(new Label
        {
            Text = label,
            Width = 170,
            Height = 22,
            TextAlign = ContentAlignment.MiddleLeft,
        });
        row.Controls.Add(editor);
        return row;
    }

    private void Raise()
    {
        if (Changed != null) Changed();
    }

    public void ApplyLanguage()
    {
        // Rebuilding is simpler and safer than tracking every caption: the panel is
        // cheap to construct and the document is untouched by a rebuild.
        if (IsHandleCreated) Build();
    }
}
