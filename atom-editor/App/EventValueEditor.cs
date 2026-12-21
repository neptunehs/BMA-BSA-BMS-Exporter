using System;
using System.Drawing;
using System.Globalization;
using System.Windows.Forms;
using AtomEditor.Core;

namespace AtomEditor.App;

/// <summary>
/// Draws the <c>alpha</c> ramp, computed exactly the way the engine computes it.
///
/// The engine computes <c>value = TARGET + (START - TARGET) * k</c> with <c>k</c> running
/// 1 -> 0, so the curve starts at the model's <b>current</b> alpha and ends at the target.
/// That start value does not exist at edit time, so it is drawn from an assumption and
/// labelled as such; <b>nothing here is ever written to the file</b>.
///
/// The event classes, with the engine listing.
/// </summary>
internal sealed class AlphaRampView : Control
{
    private AlphaRamp? _ramp;

    public AlphaRampView()
    {
        Height = 54;
        Width = 300;
        DoubleBuffered = true;
        BackColor = Color.White;
    }

    /// <summary>Sets the ramp to draw, or null to show the "not an alpha value" note.</summary>
    internal void SetRamp(AlphaRamp? ramp)
    {
        _ramp = ramp;
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        Graphics g = e.Graphics;
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;

        if (_ramp == null)
        {
            g.DrawString("(不是 alpha 渐变 / not an alpha ramp)", Font, Brushes.Gray, 4, 4);
            return;
        }

        AlphaRamp r = _ramp;

        const int padL = 4, padT = 4, padB = 16;
        int w = Math.Max(1, Width - padL - 4);
        int h = Math.Max(1, Height - padT - padB);

        // Plot value(k) for k running 1 -> 0, so the LEFT edge is START and the RIGHT edge
        // is TARGET. That direction is the whole point: it is what makes alpha/1/B read as
        // "fades in" rather than "rises".
        using (var pen = new Pen(Color.FromArgb(0x15, 0x65, 0xC0), 2f))
        {
            PointF? prev = null;
            for (int i = 0; i < w; i++)
            {
                double k = 1.0 - (double)i / (w - 1 == 0 ? 1 : w - 1);
                double v = Clamp01(r.ValueAt(k));
                var pt = new PointF(padL + i, padT + (float)((1.0 - v) * h));
                if (prev.HasValue) g.DrawLine(pen, prev.Value, pt);
                prev = pt;
            }
        }

        // Mark the two endpoints so the direction is unambiguous.
        using (var dot = new SolidBrush(Color.FromArgb(0xC6, 0x28, 0x28)))
            g.FillEllipse(dot, padL - 2, padT + (float)((1.0 - Clamp01(r.Start)) * h) - 2, 4, 4);

        string dir = r.FadesIn ? "淡入 FADE IN ▶" : "◀ 淡出 FADE OUT";
        string dur = r.DurationSeconds is { } d
            ? $"  {d:0.###} s"
            : "  (速率 ≤ 0：引擎不推进 / rate <= 0: engine does not advance)";

        g.DrawString(dir + dur, Font, Brushes.Black, padL, Height - padB + 2);
        g.DrawString($"start=运行时的当前值(预览假设 {r.Start:0.#})  target={r.Target:0.###}",
                     new Font(Font.FontFamily, 7f), Brushes.Gray, padL + 132, Height - padB + 2);
    }

    private static double Clamp01(double v) => v < 0 ? 0 : (v > 1 ? 1 : v);
}

/// <summary>
/// The typed value control for one <c>@</c>-event row: a class dropdown plus the arguments
/// that class actually takes.
///
/// <c>color</c> deliberately gets <b>no</b> dropdown: the colour name-&gt;id registry
/// was never located, so a list would be invented
/// format knowledge. It stays free text and says so.
/// </summary>
internal sealed class EventValueEditor : FlowLayoutPanel
{
    private readonly ScalarEntry _entry;
    private readonly Action _onChanged;
    private readonly AlphaRampView _ramp = new AlphaRampView();
    private readonly Func<string[]> _scriptNames;

    private ComboBox _class = null!;
    private readonly List<Control> _argBoxes = new();
    private FlowLayoutPanel _args = null!;

    private static readonly string[] Classes =
        { "", "alpha", "scale", "color", "script", "cam" };

    internal EventValueEditor(ScalarEntry entry, Action onChanged, Func<string[]> scriptNames)
    {
        _entry = entry;
        _onChanged = onChanged;
        _scriptNames = scriptNames;

        FlowDirection = FlowDirection.LeftToRight;
        WrapContents = true;
        AutoSize = true;

        _class = new ComboBox
        {
            DropDownStyle = ComboBoxStyle.DropDownList,
            Width = 90,
        };
        foreach (string c in Classes) _class.Items.Add(c == "" ? "(无 / none)" : c);
        _class.SelectedIndexChanged += delegate { Rebuild(); };

        _args = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = true,
            AutoSize = true,
        };

        Controls.Add(_class);
        Controls.Add(_args);
        Controls.Add(_ramp);

        Rebuild();
    }

    private void Rebuild()
    {
        EventValue cur = EventValue.Parse(_entry.Value);
        _args.Controls.Clear();
        _argBoxes.Clear();

        // Keep the written class if we do not model it, so an unknown action is not lost.
        string cls = cur.Action == EventAction.Unknown ? cur.Class : cur.Class;
        int idx = Array.IndexOf(Classes, cls);
        _class.SelectedIndex = idx >= 0 ? idx : 0;

        switch (cur.Action)
        {
            case EventAction.Alpha:
            case EventAction.Scale:
                AddArg("A", 0);
                AddArg("B", 1);
                break;

            case EventAction.Color:
                AddArg("颜色名 / colour name", 0);
                AddArg("B", 1);
                _args.Controls.Add(new Label
                {
                    Text = "(词表未知，表未定位 / vocabulary UNKNOWN, table not located)",
                    ForeColor = Color.DarkOrange,
                    AutoSize = true,
                    Margin = new Padding(8, 5, 0, 0),
                });
                break;

            case EventAction.Script:
                {
                    ComboBox cb = new ComboBox
                    {
                        DropDownStyle = ComboBoxStyle.DropDown,
                        Width = 210,
                    };
                    string[] names = _scriptNames();
                    foreach (string n in names) cb.Items.Add(n);
                    cb.Text = cur.Arg(0) is { } d ? d.ToString("R", CultureInfo.InvariantCulture) : FirstScriptArg(cur);
                    cb.LostFocus += delegate { Commit(cb.Text); };
                    _args.Controls.Add(new Label { Text = "NAME", AutoSize = true, Margin = new Padding(0, 5, 4, 0) });
                    _args.Controls.Add(cb);
                    _argBoxes.Add(cb);
                    break;
                }

            case EventAction.Cam:
                _args.Controls.Add(new Label
                {
                    Text = "(cam 无负载 / cam carries no payload)",
                    ForeColor = Color.DimGray,
                    AutoSize = true,
                    Margin = new Padding(4, 5, 0, 0),
                });
                break;
        }

        UpdateRamp(cur);
    }

    private string FirstScriptArg(EventValue cur) =>
        cur.Args.Count > 0 ? cur.Args[0] : "";

    private void AddArg(string label, int index)
    {
        EventValue cur = EventValue.Parse(_entry.Value);
        string text = index < cur.Args.Count ? cur.Args[index] : "";

        TextBox tb = new TextBox
        {
            Text = text,
            Width = 86,
            Font = new Font("Consolas", 8.5f),
            Tag = index,
        };
        tb.LostFocus += delegate { Commit(); };

        _args.Controls.Add(new Label
        {
            Text = label,
            AutoSize = true,
            Margin = new Padding(0, 5, 4, 0),
        });
        _args.Controls.Add(tb);
        _argBoxes.Add(tb);
    }

    /// <summary>Reassembles the value from the current controls, preserving unknown tails.</summary>
    private void Commit(string? overrideFirst = null)
    {
        EventValue old = EventValue.Parse(_entry.Value);

        string cls = _class.SelectedIndex > 0 ? Classes[_class.SelectedIndex] : "";
        if (cls.Length == 0)
        {
            // "(none)" clears the value but keeps any extra components the file had.
            if (_entry.Value.Length == 0) return;
            _entry.Value = "";
            _entry.Commit();
            _onChanged();
            return;
        }

        var parts = new System.Collections.Generic.List<string> { cls };
        foreach (Control c in _argBoxes)
        {
            if (c is ComboBox cb) parts.Add(overrideFirst ?? cb.Text);
            else if (c is TextBox tb) parts.Add(tb.Text);
        }

        // An argument the editor does not model must survive untouched.
        for (int i = parts.Count; i < old.Args.Count; i++) parts.Add(old.Args[i]);

        string text = string.Join("/", parts.ToArray());
        if (_entry.Value == text) return;
        _entry.Value = text;
        _entry.Commit();
        _onChanged();
        UpdateRamp(EventValue.Parse(text));
    }

    private void UpdateRamp(EventValue cur)
    {
        if (cur.Action != EventAction.Alpha) { _ramp.SetRamp(null); return; }

        double? target = cur.Arg(0);
        if (target is null) { _ramp.SetRamp(null); return; }

        // Preview-only assumption: a fade in starts transparent, a fade out starts opaque.
        // Never written to the file.
        double assumedStart = target.Value >= 1.0 ? 0.0 : 1.0;
        _ramp.SetRamp(new AlphaRamp(assumedStart, target.Value, cur.Arg(1) ?? 0));
    }
}
