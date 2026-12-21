using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using AtomEditor.Core;
using AtomEditor.Generated;
using AtomEditor.Rules;

namespace AtomEditor.App;

/// <summary>Grid row for one diagnostic.</summary>
internal sealed class DiagnosticRow
{
    internal string SeverityText;
    internal Color SeverityColor;
    internal string Id;
    internal string Where;
    internal string Message;
    internal string Spec;
    internal Severity Severity;
}

/// <summary>
/// Three-pane main window: structure tree | block editor | problems.
/// Layout per the atom-editor design notes.
/// </summary>
internal sealed class MainForm : Form, ILocalizable
{
    private AtomDocument _doc;
    private string _path;
    private bool _dirty;

    /// <summary>
    /// Whether the file's braces balanced when it was loaded. 8 official files are
    /// brace-damaged on disk, and those must remain editable and saveable; the guard
    /// exists to stop the editor from ADDING imbalance, not to require perfection.
    /// </summary>
    private bool _balancedAtLoad = true;

    /// <summary>
    /// Finds .bsa clips by name for D002. Empty until the user picks a root, which is
    /// exactly why D002 was effectively dead: atoms and clips live in different trees and
    /// "next to the .atom" resolves only ~3 of 33 references.
    /// </summary>
    private readonly BsaIndex _bsa = new();

    private readonly AnalysisContext _ctx = new AnalysisContext();
    private readonly List<DiagnosticRow> _rows = new List<DiagnosticRow>();

    // controls
    private ToolStrip _toolbar;
    private ToolStripButton _btnOpen, _btnSave, _btnSaveAs, _btnReload, _btnValidate, _btnVocab, _btnBsa;
    private ToolStripComboBox _langBox;
    private TreeView _tree;
    private Panel _editorHost;
    private DataGridView _problems;
    private StatusStrip _status;
    private ToolStripStatusLabel _stFile, _stEncoding, _stProblems, _stVocab, _stBsa;

    internal MainForm()
    {
        // Seed D009/D010 from the baked snapshot so they work with no configuration.
        VocabLoader.SeedBaked(_ctx);
        BuildUi();
        ApplyLanguage();
        ShowPlaceholder();
    }

    // ------------------------------------------------------------------ layout

    private void BuildUi()
    {
        Text = "Atom Editor";
        Width = 1500;
        Height = 880;
        StartPosition = FormStartPosition.CenterScreen;
        Font = new Font("Microsoft Sans Serif", 8.5f);

        // ---- toolbar
        _toolbar = new ToolStrip { GripStyle = ToolStripGripStyle.Hidden };
        _btnOpen = new ToolStripButton("Open") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnSave = new ToolStripButton("Save") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnSaveAs = new ToolStripButton("Save As") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnReload = new ToolStripButton("Reload") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnValidate = new ToolStripButton("Validate") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnVocab = new ToolStripButton("Vocabulary") { DisplayStyle = ToolStripItemDisplayStyle.Text };
        _btnBsa = new ToolStripButton("Clips") { DisplayStyle = ToolStripItemDisplayStyle.Text };

        _btnOpen.Click += delegate { DoOpen(); };
        _btnSave.Click += delegate { DoSave(); };
        _btnSaveAs.Click += delegate { DoSaveAs(); };
        _btnReload.Click += delegate { DoReload(); };
        _btnValidate.Click += delegate { Revalidate(); };
        _btnVocab.Click += delegate { DoAddVocabulary(); };
        _btnBsa.Click += delegate { DoPickBsaRoot(); };

        _langBox = new ToolStripComboBox { DropDownStyle = ComboBoxStyle.DropDownList };
        foreach (string n in Loc.LanguageNames) _langBox.Items.Add(n);
        _langBox.SelectedIndex = Array.IndexOf(Loc.Languages, Loc.Current);
        _langBox.SelectedIndexChanged += delegate
        {
            int i = _langBox.SelectedIndex;
            if (i >= 0 && i < Loc.Languages.Length) DoSetLanguage(Loc.Languages[i]);
        };

        _toolbar.Items.AddRange(new ToolStripItem[]
        {
            _btnOpen, _btnSave, _btnSaveAs, new ToolStripSeparator(),
            _btnReload, _btnValidate, _btnVocab, _btnBsa, new ToolStripSeparator(),
            _langBox,
        });

        // ---- tree
        _tree = new TreeView { Dock = DockStyle.Fill, HideSelection = false };
        _tree.AfterSelect += delegate
        {
            TreeNode n = _tree.SelectedNode;
            BlockNode b = n == null ? null : n.Tag as BlockNode;
            ShowEditorFor(b);
        };

        // ---- editor host
        _editorHost = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };

        // ---- problems grid
        _problems = new DataGridView
        {
            Dock = DockStyle.Fill,
            AllowUserToAddRows = false,
            AllowUserToDeleteRows = false,
            ReadOnly = true,
            AutoGenerateColumns = false,
            RowHeadersVisible = false,
            // DataGridView has no GridLines property (that's ListView/ListBox).
            BorderStyle = BorderStyle.None,
            CellBorderStyle = DataGridViewCellBorderStyle.None,
            BackgroundColor = Color.White,
            EnableHeadersVisualStyles = false,
            SelectionMode = DataGridViewSelectionMode.FullRowSelect,
            MultiSelect = false,
            AutoSizeRowsMode = DataGridViewAutoSizeRowsMode.AllCells,
        };
        _problems.Columns.Add(MakeCol("Level", "SeverityText", 70));
        _problems.Columns.Add(MakeCol("Rule", "Id", 56));
        _problems.Columns.Add(MakeCol("Where", "Where", 120));
        _problems.Columns.Add(MakeCol("Message", "Message", 320));
        _problems.Columns.Add(MakeCol("Spec", "Spec", 50));

        // ---- status
        _status = new StatusStrip();
        _stFile = new ToolStripStatusLabel { Spring = true, TextAlign = ContentAlignment.MiddleLeft };
        _stEncoding = new ToolStripStatusLabel();
        _stProblems = new ToolStripStatusLabel();
        _stBsa = new ToolStripStatusLabel();
        _stVocab = new ToolStripStatusLabel
        {
            ToolTipText = "D009/D010 vocabulary; use the Vocabulary button to add your own .lua/.lng",
        };
        _status.Items.AddRange(new ToolStripItem[]
        { _stFile, _stEncoding, _stProblems, _stVocab, _stBsa });

        // ---- split layout
        SplitContainer left = new SplitContainer
        {
            Orientation = Orientation.Vertical,
            Dock = DockStyle.Fill,
            SplitterDistance = 260,
            FixedPanel = FixedPanel.Panel1,
        };
        SplitContainer right = new SplitContainer
        {
            Orientation = Orientation.Vertical,
            Dock = DockStyle.Fill,
            SplitterDistance = 640,
        };

        left.Panel1.Controls.Add(_tree);
        left.Panel2.Controls.Add(right);
        right.Panel1.Controls.Add(_editorHost);
        right.Panel2.Controls.Add(_problems);

        Controls.Add(left);
        Controls.Add(_toolbar);
        Controls.Add(_status);

        // SplitterDistance must be set after the control has a real size.
        Shown += delegate
        {
            if (left.Width > 300) left.SplitterDistance = 260;
            if (right.Width > 700) right.SplitterDistance = right.Width - 480;
        };
    }

    private static DataGridViewTextBoxColumn MakeCol(string header, string prop, int width)
    {
        return new DataGridViewTextBoxColumn
        {
            HeaderText = header,
            DataPropertyName = prop,
            ReadOnly = true,
            Width = width,
            AutoSizeMode = DataGridViewAutoSizeColumnMode.None,
        };
    }

    // ---------------------------------------------------------------- language

    private void DoSetLanguage(string lang)
    {
        if (Loc.Current == lang) return;
        Loc.SetLanguage(lang);
        ApplyLanguage();
    }

    public void ApplyLanguage()
    {
        _btnOpen.Text = Loc.T("btn.open");
        _btnSave.Text = Loc.T("btn.save");
        _btnSaveAs.Text = Loc.T("btn.saveas");
        _btnReload.Text = Loc.T("btn.reload");
        _btnValidate.Text = Loc.T("btn.validate");
        _btnVocab.Text = Loc.T("btn.vocab");
        _btnBsa.Text = Loc.T("btn.bsa");

        _problems.Columns[0].HeaderText = Loc.T("col.level");
        _problems.Columns[1].HeaderText = Loc.T("col.rule");
        _problems.Columns[2].HeaderText = Loc.T("col.where");
        _problems.Columns[3].HeaderText = Loc.T("col.message");
        _problems.Columns[4].HeaderText = Loc.T("col.spec");

        Text = Loc.T("app.title") + (_path != null ? " — " + Path.GetFileName(_path) : "");
        Revalidate();          // severity labels are localized
        UpdateStatus();
    }

    // ------------------------------------------------------------------- files

    private void DoOpen()
    {
        using (OpenFileDialog dlg = new OpenFileDialog())
        {
            dlg.Filter = "Atom files (*.atom)|*.atom|All files (*.*)|*.*";
            dlg.Title = Loc.T("open.title");
            if (dlg.ShowDialog(this) == DialogResult.OK) LoadFile(dlg.FileName);
        }
    }

    private void LoadFile(string path)
    {
        try
        {
            _doc = AtomDocument.ParseFile(path);
            _path = path;
            _dirty = false;
            var (open, close) = AtomDocument.BraceCounts(_doc.RawText);
            _balancedAtLoad = open == close;
            BuildTree();
            ResolveFrameCounts();
            Revalidate();
            ShowEditorFor(_doc.TopBlock("main"));
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, Loc.T("err.open"),
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private void DoReload()
    {
        if (_path == null) return;
        if (_dirty &&
            MessageBox.Show(this, Loc.T("misc.discard"), Text,
                            MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
            return;
        LoadFile(_path);
    }

    private void DoSave()
    {
        if (_doc == null || _path == null) { DoSaveAs(); return; }
        if (!CommitPendingEdits()) return;
        try
        {
            _doc.Save(_path);      // keeps a .bak copy
            _dirty = false;
            _balancedAtLoad = true;  // what we just wrote is now the baseline
            UpdateStatus();
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, Loc.T("err.save"),
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private void DoSaveAs()
    {
        if (_doc == null) return;
        using (SaveFileDialog dlg = new SaveFileDialog())
        {
            dlg.Filter = "Atom files (*.atom)|*.atom";
            dlg.FileName = _path != null ? Path.GetFileName(_path) : "new.atom";
            if (dlg.ShowDialog(this) != DialogResult.OK) return;
            if (!CommitPendingEdits()) return;
            try
            {
                _doc.SaveAs(dlg.FileName);
                _path = dlg.FileName;
                _dirty = false;
                _balancedAtLoad = true;
                UpdateStatus();
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, ex.Message, Loc.T("err.save"),
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
    }

    /// <summary>
    /// Pushes any in-progress cell edit into the document, then refuses to continue if
    /// the edits unbalanced the braces.
    ///
    /// The comparison is against the balance at LOAD time, not against zero, because 8
    /// of the official files are brace-damaged in the first place and must stay
    /// saveable. What must never happen is the editor making the damage worse.
    /// </summary>
    private bool CommitPendingEdits()
    {
        if (_editorHost.Controls.Count > 0)
        {
            BlockEditorPanel p = _editorHost.Controls[0] as BlockEditorPanel;
            if (p != null) p.CommitPending();
        }
        _dirty = true;

        if (_doc == null || !_balancedAtLoad) return true;

        var (open, close) = AtomDocument.BraceCounts(_doc.Serialize());
        if (open == close) return true;

        MessageBox.Show(this, string.Format(Loc.T("err.unbalanced"), open, close),
                        Loc.T("err.title"), MessageBoxButtons.OK, MessageBoxIcon.Error);
        return false;
    }

    // -------------------------------------------------------------------- tree

    private void BuildTree()
    {
        _tree.Nodes.Clear();
        if (_doc == null) return;

        foreach (BlockNode b in _doc.Top)
        {
            string label = b.Name;
            if (CorpusData.UnreadByEngine.Contains(b.Name)) label += "   (not read by engine)";
            TreeNode item = new TreeNode(label) { Tag = b };
            AddChildren(item, b);
            _tree.Nodes.Add(item);
        }

        // expand the interesting blocks by default
        foreach (TreeNode n in _tree.Nodes)
        {
            BlockNode b = n.Tag as BlockNode;
            if (b == null) continue;
            if (b.Name == "main" || b.Name == "arena_params" || b.Name == "animations")
            {
                n.Expand();
                foreach (TreeNode c in n.Nodes) c.Expand();
            }
        }
    }

    private static void AddChildren(TreeNode item, BlockNode b)
    {
        foreach (object c in b.Children)
        {
            BlockNode cb = c as BlockNode;
            if (cb == null) continue;
            TreeNode child = new TreeNode(cb.Name) { Tag = cb };
            AddChildren(child, cb);
            item.Nodes.Add(child);
        }
    }

    /// <summary>
    /// Widens the D009/D010 vocabulary with a folder of the user's own .lua / .lng files.
    ///
    /// This exists because the bundled vocabulary is a snapshot of one install. A mod that
    /// ships its own Lua functions or localisation keys would otherwise be reported as
    /// broken, and a warning that cries wolf on correct content is worse than no warning.
    /// </summary>
    private void DoAddVocabulary()
    {
        using (FolderBrowserDialog dlg = new FolderBrowserDialog())
        {
            dlg.Description = Loc.T("vocab.pick");
            if (dlg.ShowDialog(this) != DialogResult.OK) return;

            int read = VocabLoader.AddFolder(_ctx, dlg.SelectedPath);
            if (read == 0)
            {
                MessageBox.Show(this, Loc.T("vocab.none"), Loc.T("app.title"),
                                MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }

            _stVocab.Text = string.Format(Loc.T("vocab.status"),
                                          _ctx.LuaFunctions.Count, _ctx.LngKeys.Count);
            Revalidate();
        }
    }

    // ---------------------------------------------------------------- analyzer

    /// <summary>
    /// Reads BSA frame counts for roles whose clip can be found, so D002 can fire.
    ///
    /// Resolution is by NAME through <see cref="BsaIndex"/>, not by filesystem proximity:
    /// the engine uses a VFS hash and the corpus install keeps .atom and .bsa in separate
    /// trees. A clip that cannot be found leaves the rule inactive -- a
    /// never-guess path, because a wrong frame count produces a false "never fires".
    /// </summary>
    private void ResolveFrameCounts()
    {
        _ctx.RoleFrameCounts.Clear();
        _ctx.RoleBsaFiles.Clear();
        _ctx.Bsa = _bsa;
        if (_doc == null) return;

        string dir = _path != null ? Path.GetDirectoryName(_path) : null;

        foreach (BlockNode anims in _doc.TopBlocksOf("animations"))
        {
            foreach (ScalarEntry s in anims.Scalars)
            {
                string first = Analyzer.AnimationClipPath(s.Value);
                if (!first.EndsWith(".bsa", StringComparison.OrdinalIgnoreCase)) continue;

                if (!_bsa.TryResolve(first, dir, out string found)) continue;

                int nf = BsaHeaderReader.FrameCount(found);
                if (nf > 0)
                {
                    _ctx.RoleFrameCounts[s.Key] = nf;
                    _ctx.RoleBsaFiles[s.Key] = first;
                }
            }
        }
    }

    /// <summary>Lets the user point at the session/game tree so clips can be found by name.</summary>
    private void DoPickBsaRoot()
    {
        using (FolderBrowserDialog dlg = new FolderBrowserDialog())
        {
            dlg.Description = Loc.T("bsa.pick");
            if (dlg.ShowDialog(this) != DialogResult.OK) return;

            _bsa.AddRoot(dlg.SelectedPath);
            _bsa.AddRoot(Path.Combine(dlg.SelectedPath, "sessions"));   // a common shape
            ResolveFrameCounts();
            Revalidate();
            UpdateBsaStatus();
        }
    }

    private void UpdateBsaStatus()
    {
        _stBsa.Text = _bsa.IsBuilt && _bsa.Count > 0
            ? string.Format(Loc.T("bsa.status"), _bsa.Count)
            : Loc.T("bsa.none");
    }

    private void Revalidate()
    {
        _rows.Clear();
        _problems.DataSource = null;

        if (_doc != null)
        {
            foreach (Diagnostic d in new Analyzer(_ctx).Run(_doc))
            {
                _rows.Add(new DiagnosticRow
                {
                    SeverityText = SeverityText(d.Severity),
                    SeverityColor = SeverityColor(d.Severity),
                    Id = d.Id,
                    Where = d.Where ?? "",
                    Message = d.Message,
                    Spec = "§" + d.SpecSection,     // citation is never localized
                    Severity = d.Severity,
                });
            }
        }

        _problems.DataSource = _rows;
        ApplyRowColors();
        UpdateStatus();
    }

    private void ApplyRowColors()
    {
        foreach (DataGridViewRow r in _problems.Rows)
        {
            DiagnosticRow d = r.DataBoundItem as DiagnosticRow;
            if (d == null) continue;
            r.DefaultCellStyle.ForeColor = d.SeverityColor;
            r.DefaultCellStyle.SelectionForeColor = d.SeverityColor;
        }
    }

    private static string SeverityText(Severity s)
    {
        switch (s)
        {
            case Severity.Error: return Loc.T("sev.error");
            case Severity.Warning: return Loc.T("sev.warning");
            default: return Loc.T("sev.info");
        }
    }

    private static Color SeverityColor(Severity s)
    {
        switch (s)
        {
            case Severity.Error: return Color.FromArgb(0xC6, 0x28, 0x28);
            case Severity.Warning: return Color.FromArgb(0xEF, 0x6C, 0x00);
            default: return Color.FromArgb(0x15, 0x65, 0xC0);
        }
    }

    private void UpdateStatus()
    {
        if (_doc == null || _path == null)
        {
            _stFile.Text = Loc.T("status.noFile");
            _stEncoding.Text = "";
            _stProblems.Text = "";
            _stVocab.Text = "";
            UpdateBsaStatus();
            return;
        }

        _stFile.Text = (_dirty ? "* " : "") + _path;
        _stEncoding.Text = _doc.SourceEncoding.ToString();
        if (_ctx.HasVocabularies && _stVocab.Text.Length == 0)
            _stVocab.Text = string.Format(Loc.T("vocab.status"),
                                          _ctx.LuaFunctions.Count, _ctx.LngKeys.Count);

        int err = _rows.Count(r => r.Severity == Severity.Error);
        int warn = _rows.Count(r => r.Severity == Severity.Warning);

        _stProblems.Text = _rows.Count == 0
            ? Loc.T("status.clean")
            : err + " " + Loc.T("sev.error") + ", " + warn + " " + Loc.T("sev.warning");
        _stProblems.ForeColor = err > 0 ? Color.Firebrick
            : warn > 0 ? Color.DarkOrange : Color.SeaGreen;

        Text = Loc.T("app.title") + " — " + Path.GetFileName(_path);
    }

    // ------------------------------------------------------------------ editor

    private void ShowPlaceholder()
    {
        _editorHost.Controls.Clear();
        _editorHost.Controls.Add(new Label
        {
            Text = Loc.T("misc.select"),
            ForeColor = Color.Gray,
            AutoSize = true,
            Location = new Point(16, 16),
        });
    }

    private void ShowEditorFor(BlockNode b)
    {
        if (b == null || _doc == null) { ShowPlaceholder(); return; }

        BlockEditorPanel panel = new BlockEditorPanel(b, _doc, _ctx);
        panel.Changed += delegate { _dirty = true; Revalidate(); };
        panel.StructureChanged += delegate
        {
            _dirty = true;
            // A structural edit can add a top-level block, so the tree must be rebuilt
            // too -- and the panel rebuilds itself, which recreates this subscription.
            BuildTree();
            Revalidate();
        };
        _editorHost.Controls.Clear();
        _editorHost.Controls.Add(panel);
    }
}
