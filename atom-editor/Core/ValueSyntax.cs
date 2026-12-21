using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace AtomEditor.Core;

/// <summary>
/// A "/"-separated value such as <c>trans=0/0.3/0/0/-0/0/0.3</c> or <c>frame=17/22</c>.
///
/// <b>The component count is data, not a constant.</b> Measured over the official corpus
/// <c>trans</c> is 7 floats in 7988 lines and **4 floats in
/// 7177</>; <c>coord</c> is 7 in 1156 and 4 in 42; <c>key</c> is 4 in 1795 and 13 in 210;
/// <c>frame</c> is 1 in 4333 and 2 in 8033. A widget that assumed a fixed arity would
/// rewrite thousands of legal lines into a different -- and illegal -- shape.
///
/// So this type round-trips the count it was given, and only ever validates that each
/// component parses as a number.
/// </summary>
public sealed class SlashVector
{
    /// <summary>Components, verbatim (never reformatted).</summary>
    public List<string> Parts { get; } = new();

    /// <summary>
    /// True when every component parses as a float. Non-numeric components are legal in
    /// the file (e.g. <c>key</c>'s AARRGGBB colour), so this is only used to warn.
    /// </summary>
    public bool AllNumeric
    {
        get
        {
            foreach (string p in Parts)
                if (!IsNumeric(p)) return false;
            return true;
        }
    }

    /// <summary>True for a float literal, using invariant culture.</summary>
    public static bool IsNumeric(string s)
    {
        s = s.Trim();
        if (s.Length == 0) return false;
        return double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out _);
    }

    /// <summary>
    /// Splits on '/'. An empty input yields an empty vector, which is the correct
    /// representation of <c>key=</c>.
    /// </summary>
    public static SlashVector Parse(string value)
    {
        var v = new SlashVector();
        if (string.IsNullOrEmpty(value)) return v;
        foreach (string p in value.Split('/')) v.Parts.Add(p.Trim());
        return v;
    }

    /// <summary>Joins back with '/', preserving the component count exactly.</summary>
    public override string ToString() => string.Join("/", Parts);

    /// <summary>
    /// The component names for a value the engine actually accepts.
    ///
    /// <c>trans</c>/<c>coord</c> have exactly TWO legal arities, verified against the
    /// engine: 7 and 4 floats are accepted, every other count is discarded. The
    /// 7-float form is
    /// <c>posX/posY/posZ/pitch/yaw/roll/scale</c>; the 4-float form is
    /// <c>pitch/yaw/roll/scale</c> with **no position**. See the format notes.
    ///
    /// Returns null for any other count — and that is the point: the engine discards those
    /// silently, so the editor must both label them null and flag them.
    /// </summary>
    public static string[]? LayoutFor(int count) => count switch
    {
        7 => new[] { "posX", "posY", "posZ", "pitch", "yaw", "roll", "scale" },
        4 => new[] { "pitch", "yaw", "roll", "scale" },
        _ => null,
    };

    /// <summary>
    /// The literals the engine's boolean parser accepts, and nothing else.
    ///
    /// ⚠ The comparison is <b>byte-exact and CASE-SENSITIVE</b> — verified through all
    /// three helpers it uses: <c>"1"/"0"/"true"</c> are
    /// compared inline, <c>on/false/off</c> through a byte-compare helper, and
    /// <c>enable/yes/disable/no</c> through a plain memcmp helper
    /// — none of which fold case.
    ///
    /// So <c>compass=TRUE</c> and <c>compass=2</c> are both <b>false</b>, with no error.
    /// That silent failure is what <c>D022</c> reports.
    /// </summary>
    public static readonly string[] BooleanTrueLiterals = { "1", "true", "on", "enable", "yes" };

    /// <summary>Literals that are explicitly false. See <see cref="BooleanTrueLiterals"/>.</summary>
    public static readonly string[] BooleanFalseLiterals =
        { "0", "false", "off", "disable", "no" };

    /// <summary>
    /// Attachment keys that are boolean flags rather than values. All five read through the
    /// same engine path for all five, and they share the literal set
    /// above.
    /// </summary>
    public static readonly string[] BooleanFlagKeys =
        { "compass", "bboxtop", "nopscale", "restart", "iina" };

    /// <summary>The flag bit each key sets in the word at <c>+0x28</c>, for display.</summary>
    public static string? FlagBitFor(string key) => key switch
    {
        "compass" => "0x20  (bit 5)",
        "bboxtop" => "0x200 (bit 9)",
        "nopscale" => "0x400 (bit 10)",
        "restart" => "0x10  (bit 4)",
        "iina" => "0x800 (bit 11)",
        _ => null,
    };

    /// <summary>
    /// Whether a value is a literal the engine's boolean parser recognises.
    ///
    /// Case-sensitive on purpose: <c>True</c> genuinely does not work in the game, and
    /// reporting it is correct rather than a false positive.
    /// </summary>
    public static bool IsBooleanLiteral(string value) =>
        BooleanTrueLiterals.Contains(value) || BooleanFalseLiterals.Contains(value);

    /// <summary>What the engine will actually do with this value, for the diagnostic text.</summary>
    public static bool BooleanValueOf(string value) =>
        BooleanTrueLiterals.Contains(value);

    /// <summary>
    /// True when the engine will accept this vector at all. False means the whole
    /// <c>trans</c>/<c>coord</c> is thrown away with no error and no log.
    /// </summary>
    public bool IsEngineAccepted => LayoutFor(Count) != null;

    /// <summary>
    /// Component names for a <c>key</c>, which is read by a <b>different parser per
    /// attachment kind</b> and each demands an exact count
    ///
    /// <list type="bullet">
    ///   <item><c>omni</c> — exactly 4 components</item>
    ///   <item><c>light_alterator</c> — exactly 13 components</item>
    /// </list>
    /// The corpus agrees exactly: 4-component keys are all under <c>omni{}</c> (1795) and
    /// 13-component ones all under <c>light_alterator{}</c> (210), with no crossover.
    /// </summary>
    public static string[]? KeyLayout(string attachmentKind) => attachmentKind switch
    {
        "omni" => new[] { "SIZE", "COLOUR", "BLEND", "extra" },
        "light_alterator" => new[]
        {
            "f0", "f1", "f2", "f3", "f4", "f5", "f6",
            "f7", "f8", "f9", "f10", "f11", "f12",
        },
        _ => null,
    };

    /// <summary>The exact component count a kind's parser demands, or null if unconstrained.</summary>
    public static int? RequiredKeyCount(string attachmentKind) => attachmentKind switch
    {
        "omni" => 4,
        "light_alterator" => 13,
        _ => null,
    };

    /// <summary>
    /// Whether this <c>key</c>'s component count is valid for the given attachment kind.
    ///
    /// A kind with no <c>key</c> parser constrains nothing, and that is reported as
    /// <b>valid</b> rather than invalid: the answer to "should the editor flag this?" is
    /// no, and returning false would make the UI paint legal content red. A wrong count
    /// where the kind <i>does</i> constrain is silently ignored by the engine.
    /// </summary>
    public bool IsKeyCountValid(string attachmentKind) =>
        RequiredKeyCount(attachmentKind) is not { } want || Count == want;

    /// <summary>
    /// True when the engine accepts this <c>time</c>.
    ///
    /// <c>time</c> is <b>strict</b>: it requires exactly two components, and anything else
    /// silently becomes the pair <c>(0.0, 24.0)</c> — the two fallback slots default
    /// to 0.0 and 24.0. So a 3-component
    /// <c>time</c> is treated as if it were absent, unlike <c>frame</c>, which ignores
    /// surplus components and keeps the first two.
    /// </summary>
    public bool IsTimeAccepted => Count == 2;

    /// <summary>
    /// Rewrites one component, refusing to change the arity.
    ///
    /// The arity guard is the whole point: editing one float of a 7-float <c>trans</c> must
    /// never silently produce a 4-float one. Returns false rather than throwing, because
    /// the caller is a text box that can legitimately hold anything mid-edit.
    /// </summary>
    public bool TrySetComponent(int index, string value)
    {
        if (index < 0 || index >= Parts.Count) return false;
        Parts[index] = value.Trim();
        return true;
    }

    /// <summary>
    /// Appends a component. Used only by an explicit "add component" affordance, never
    /// as a side effect of editing.
    /// </summary>
    public void AddComponent(string value = "0") => Parts.Add(value);

    public void RemoveComponent(int index)
    {
        if (index >= 0 && index < Parts.Count) Parts.RemoveAt(index);
    }

    public int Count => Parts.Count;
}

/// <summary>What an <c>@</c>-event value is asking the engine to do.</summary>
public enum EventAction
{
    /// <summary>Empty value -- legal, means "no action".</summary>
    None,
    Cam,
    Alpha,
    Scale,
    Color,
    Script,
    /// <summary>A class this build does not model; kept as raw text.</summary>
    Unknown,
}

/// <summary>
/// A parsed <c>@</c>-event value: <c>CLASS/arg[/arg…]</c>.
///
/// The classes and their arity come from the format notes, where each was
/// traced to the engine's constructors. Nothing here is inferred from the corpus.
/// </summary>
public sealed class EventValue
{
    public EventAction Action { get; private set; } = EventAction.None;

    /// <summary>The class token exactly as written, e.g. <c>alpha</c>.</summary>
    public string Class { get; private set; } = "";

    /// <summary>Arguments after the class, verbatim.</summary>
    public List<string> Args { get; } = new();

    /// <summary>The original text, so an unparsed value can be shown unchanged.</summary>
    public string Raw { get; private set; } = "";

    public static EventValue Parse(string value)
    {
        var ev = new EventValue { Raw = value ?? "" };
        string v = ev.Raw.Trim();
        if (v.Length == 0) { ev.Action = EventAction.None; return ev; }

        var parts = v.Split('/');
        ev.Class = parts[0].Trim();
        for (int i = 1; i < parts.Length; i++) ev.Args.Add(parts[i].Trim());

        ev.Action = ev.Class switch
        {
            "cam" => EventAction.Cam,
            "alpha" => EventAction.Alpha,
            "scale" => EventAction.Scale,
            "color" => EventAction.Color,
            "script" => EventAction.Script,
            "" => EventAction.None,
            _ => EventAction.Unknown,
        };
        return ev;
    }

    /// <summary>Argument as a float, or null when absent / not numeric.</summary>
    public double? Arg(int index)
    {
        if (index < 0 || index >= Args.Count) return null;
        string s = Args[index];
        if (s.Length == 0) return null;
        return double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out double d)
            ? d : (double?)null;
    }

    public override string ToString() => Raw;
}

/// <summary>
/// An <c>alpha</c> ramp, described exactly as the engine computes it.
///
/// From the engine's alpha-event handler, from the format notes:
/// <code>
/// value = TARGET + (START - TARGET) * k      with k = t/duration running 1 -> 0
/// </code>
/// so <c>k=1</c> is START and <c>k=0</c> is TARGET; <c>[0x14]</c> is the start value and
/// <c>[0x18]</c> is the target, and <c>[0x18] = A</c>. Therefore
/// <c>alpha/1/B</c> fades <b>in</b> (to opaque) and <c>alpha/0/B</c> fades <b>out</c>.
///
/// The START value is the model's alpha <b>at the moment the event fires</b>, which does
/// not exist at edit time. It is therefore a parameter here and is used for drawing only.
/// </summary>
public sealed class AlphaRamp
{
    public double Start { get; }
    public double Target { get; }

    /// <summary>Rate as written (the B component). Duration = B / rate.</summary>
    public double Rate { get; }

    /// <summary>
    /// Rate fallback when the animation desc supplies none: <c>1e-6</c>, i.e. "essentially
    /// immediately".
    /// </summary>
    public const double RateFallback = 1e-6;

    public AlphaRamp(double start, double target, double rate)
    {
        Start = start;
        Target = target;
        Rate = rate;
    }

    /// <summary>Duration in seconds, or null when the value does not carry a usable rate.</summary>
    public double? DurationSeconds
    {
        get
        {
            if (Rate <= 0) return null;
            return Rate / RateFallback;
        }
    }

    /// <summary>True when the target is opaque -- the spec's "fade IN".</summary>
    public bool FadesIn => Target >= 1.0;

    /// <summary>
    /// The engine's formula, exposed so the preview and the tests use one implementation.
    /// <paramref name="k"/> runs 1 -> 0 over the duration.
    /// </summary>
    public double ValueAt(double k) => Target + (Start - Target) * k;

    /// <summary>
    /// Parses an <c>alpha/A/B</c> value. Returns null when the value is not a usable alpha
    /// ramp -- a missing target or a missing rate -- so the caller can fall back to text.
    /// </summary>
    public static AlphaRamp? TryParse(string value, double assumedStart)
    {
        EventValue ev = EventValue.Parse(value);
        if (ev.Action != EventAction.Alpha) return null;

        double? target = ev.Arg(0);
        double? rate = ev.Arg(1);
        if (target is null || rate is null) return null;

        return new AlphaRamp(assumedStart, target.Value, rate.Value);
    }
}
