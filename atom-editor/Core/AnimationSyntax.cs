using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;

namespace AtomEditor.Core;

/// <summary>The four mutually-exclusive animation-value shapes.</summary>
public enum AnimShape
{
    /// <summary>No '/' at all: token[0] is the whole value (the engine's plain case).</summary>
    Plain,
    /// <summary>clip.bsa[/fr:A:B][/r:A:B][/m:N][/clip:NAME][/twofold]</summary>
    Single,
    /// <summary>/mo[/fr:A:B]...  (model-only: no clip path)</summary>
    ModelOnly,
    /// <summary>/fwd:W1:ANIM1:W2:ANIM2...  (normalised weighted blend)</summary>
    Multi,
    /// <summary>/t:F1:C1:ANIM1:F2:C2:ANIM2...  (timing chain)</summary>
    Multi2,
}

/// <summary>
/// A parsed <c>animations</c> role value. The grammar and its arities come from
/// (the same engine-verified derivation the
/// clip-path helper encodes: the clip path ends at the .bsa extension, so
/// <c>models/a.bsa/fr:25:50</c> has a path of <c>models/a.bsa</c>).
///
/// This exists because a written value can be syntactically fine (no braces, no
/// comment markers) and still be garbage: <c>move.bsafr:18:36</c> -- a lost '/'
/// gluing the modifier onto the clip name -- parses as a "plain" value whose clip
/// path the engine cannot resolve. <see cref="TryParse"/> refuses it and names the
/// corrected spelling.
/// </summary>
public sealed class AnimationValue
{
    /// <summary>The /clip: buffer is a fixed 32 bytes and truncates silently (+0x28).</summary>
    public const int ClipNameMaxBytes = 31;

    public AnimShape Shape { get; private set; }
    public string Raw { get; private set; } = "";
    public List<string> Tokens { get; } = new();

    /// <summary>The clip path (empty for the /mo, /fwd and /t shapes).</summary>
    public string ClipPath { get; private set; } = "";

    /// <summary>/fr:BASE:SCALED, both floats; negatives play backwards (</summary>
    public (double baseValue, double scaled)? Fr { get; private set; }

    /// <summary>/r:START:END, both ints; END -1 means "whole file" (</summary>
    public (int start, int end)? R { get; private set; }

    /// <summary>/m:N model index.</summary>
    public int? ModelIndex { get; private set; }

    /// <summary>/clip:NAME.</summary>
    public string? ClipName { get; private set; }

    /// <summary>/twofold -- a bare flag byte at +0x34 (</summary>
    public bool Twofold { get; private set; }

    /// <summary>The /fwd pairs (weight, animation name) in written order.</summary>
    public List<(double weight, string anim)> Fwd { get; } = new();

    /// <summary>The /t triples (frames, count, animation name) in written order.</summary>
    public List<(int frames, int count, string anim)> Chain { get; } = new();

    // ------------------------------------------------------------------ parse

    /// <summary>
    /// Parses and validates. Returns null with a human-readable rejection (naming
    /// the corrected spelling where there is one) when the value cannot be written;
    /// the message is written to be shown to the author directly.
    /// </summary>
    public static AnimationValue? TryParse(string value, out string? reject)
    {
        reject = null;
        var v = new AnimationValue { Raw = value ?? "" };
        string t = v.Raw.Trim();
        if (t.Length == 0)
        {
            reject = "the animation value is empty";
            return null;
        }

        v.Tokens.AddRange(t.Split('/'));

        // ---- plain case: no '/' anywhere -------------------------------------
        if (v.Tokens.Count < 2)
        {
            v.Shape = AnimShape.Plain;
            v.ClipPath = t;
            if (RejectGlued(t, out reject)) return null;
            return v;
        }

        // ---- dispatch on tokens[1] ( --------------------------------
        string t1 = v.Tokens[1];

        if (IsDispatch(t1, "fwd")) return ParseMulti(v, t1, out reject);
        if (IsDispatch(t1, "t")) return ParseMulti2(v, t1, out reject);
        if (t1 == "mo") return ParseModelOnly(v, out reject);
        return ParseSingle(v, out reject);
    }

    private static bool IsDispatch(string token, string keyword) =>
        token == keyword || token.StartsWith(keyword + ":", StringComparison.Ordinal);

    /// <summary>
    /// Text after the .bsa extension in a single-token value: a modifier whose '/'
    /// was lost. The clip path ends at the extension (the derivation the clip-path
    /// helper makes for models/a.bsa/fr:25:50), so anything glued on after it was
    /// meant to be a separate '/' token.
    /// </summary>
    private static bool RejectGlued(string path, out string? reject)
    {
        reject = null;
        int dot = path.IndexOf(".bsa", StringComparison.OrdinalIgnoreCase);
        if (dot < 0 || dot + 4 >= path.Length) return false;

        string clip = path.Substring(0, dot + 4);
        string glued = path.Substring(dot + 4);
        reject = $"the modifier is glued to the clip name: '{glued}' follows '{clip}' " +
                 $"without a '/'. Animation values are clip.bsa/modifier:... " +
                 $"(e.g. '{clip}/{glued}')";
        return true;
    }

    // ------------------------------------------------------------ the shapes

    private static AnimationValue? ParseSingle(AnimationValue v, out string? reject)
    {
        reject = null;
        v.Shape = AnimShape.Single;

        string clip = v.Tokens[0];
        if (clip.Length == 0)
        {
            reject = "the single-clip shape needs a path before the first '/' " +
                     "(the /mo, /fwd and /t shapes start with '/')";
            return null;
        }
        v.ClipPath = clip;
        if (RejectGlued(clip, out reject)) return null;

        for (int i = 1; i < v.Tokens.Count; i++)
        {
            if (TryModifier(v, v.Tokens[i], out reject)) continue;
            return null;
        }
        return v;
    }

    private static AnimationValue? ParseModelOnly(AnimationValue v, out string? reject)
    {
        reject = null;
        v.Shape = AnimShape.ModelOnly;

        if (v.Tokens[0].Length != 0)
        {
            reject = "the /mo shape has no clip path -- the value starts with '/' " +
                     "(e.g. '/mo/r:0:24')";
            return null;
        }
        for (int i = 2; i < v.Tokens.Count; i++)
        {
            if (TryModifier(v, v.Tokens[i], out reject)) continue;
            return null;
        }
        return v;
    }

    private static AnimationValue? ParseMulti(AnimationValue v, string t1, out string? reject)
    {
        reject = null;
        v.Shape = AnimShape.Multi;

        if (v.Tokens[0].Length != 0)
        {
            reject = "the /fwd shape has no clip path -- the value starts with '/' " +
                     "(e.g. '/fwd:1:rare')";
            return null;
        }
        string argstr = t1.Length > 4 ? t1.Substring(4) : "";   // strip "fwd:"
        string[] args = argstr.Length == 0 ? Array.Empty<string>() : argstr.Split(':');
        if (args.Length == 0 || args.Length % 2 != 0)
        {
            reject = $"/fwd takes weight:anim PAIRS -- '{t1}' has {args.Length} " +
                     "argument(s), expected an even count (e.g. '/fwd:2:rare:1:spare')";
            return null;
        }
        for (int i = 0; i < args.Length; i += 2)
        {
            if (!double.TryParse(args[i], NumberStyles.Float, CultureInfo.InvariantCulture,
                                 out double w))
            {
                reject = $"/fwd weight '{args[i]}' is not a number";
                return null;
            }
            if (args[i + 1].Length == 0)
            {
                reject = "/fwd animation name must not be empty";
                return null;
            }
            v.Fwd.Add((w, args[i + 1]));
        }
        return v;
    }

    private static AnimationValue? ParseMulti2(AnimationValue v, string t1, out string? reject)
    {
        reject = null;
        v.Shape = AnimShape.Multi2;

        if (v.Tokens[0].Length != 0)
        {
            reject = "the /t shape has no clip path -- the value starts with '/' " +
                     "(e.g. '/t:1:4:idlemain:1:1:rarelist')";
            return null;
        }
        string argstr = t1.Length > 2 ? t1.Substring(2) : "";   // strip "t:"
        string[] args = argstr.Length == 0 ? Array.Empty<string>() : argstr.Split(':');
        if (args.Length == 0 || args.Length % 3 != 0)
        {
            reject = $"/t takes frames:count:anim TRIPLES -- '{t1}' has {args.Length} " +
                     "argument(s), expected a multiple of 3 " +
                     "(e.g. '/t:1:4:idlemain:1:1:rarelist')";
            return null;
        }
        for (int i = 0; i < args.Length; i += 3)
        {
            if (!int.TryParse(args[i], out int frames) ||
                !int.TryParse(args[i + 1], out int count))
            {
                reject = $"/t frames/count '{args[i]}:{args[i + 1]}' are not integers";
                return null;
            }
            if (args[i + 2].Length == 0)
            {
                reject = "/t animation name must not be empty";
                return null;
            }
            v.Chain.Add((frames, count, args[i + 2]));
        }
        return v;
    }

    /// <summary>Validates one suffix token of the single/mo shapes.</summary>
    private static bool TryModifier(AnimationValue v, string token, out string? reject)
    {
        reject = null;

        if (token.Length == 0)
        {
            reject = "an animation value must not end with (or contain) an empty " +
                     "'/' segment";
            return false;
        }

        // bare flag
        if (token == "twofold") { v.Twofold = true; return true; }

        int colon = token.IndexOf(':');
        if (colon < 0)
        {
            reject = $"unknown animation modifier '/{token}' -- the grammar is " +
                     "clip.bsa[/fr:A:B][/r:A:B][/m:N][/clip:NAME][/twofold] " +
                     "(fr: is play SPEED, r: is the FRAME RANGE)";
            return false;
        }

        string name = token.Substring(0, colon);
        string[] args = token.Substring(colon + 1).Split(':');

        switch (name)
        {
            case "fr":
                if (args.Length != 2 ||
                    !double.TryParse(args[0], NumberStyles.Float, CultureInfo.InvariantCulture,
                                     out double fb) ||
                    !double.TryParse(args[1], NumberStyles.Float, CultureInfo.InvariantCulture,
                                     out double fs))
                {
                    reject = $"/fr:BASE:SCALED takes two numbers (play SPEED; negatives " +
                             $"play backwards) -- got '{token}'";
                    return false;
                }
                v.Fr = (fb, fs);
                return true;

            case "r":
                if (args.Length != 2 || !int.TryParse(args[0], out int rs) ||
                    !int.TryParse(args[1], out int re))
                {
                    reject = $"/r:START:END takes two integers (the FRAME range; " +
                             $"END -1 means the whole file) -- got '{token}'";
                    return false;
                }
                v.R = (rs, re);
                return true;

            case "m":
                if (args.Length != 1 || !int.TryParse(args[0], out int mi))
                {
                    reject = $"/m:N takes one integer (the model index) -- got '{token}'";
                    return false;
                }
                v.ModelIndex = mi;
                return true;

            case "clip":
                if (args.Length != 1 || args[0].Length == 0)
                {
                    reject = $"/clip:NAME takes one non-empty name -- got '{token}'";
                    return false;
                }
                int bytes = Encoding.UTF8.GetByteCount(args[0]);
                if (bytes > ClipNameMaxBytes)
                {
                    reject = $"/clip:NAME is limited to {ClipNameMaxBytes} bytes -- " +
                             $"'{args[0]}' is {bytes} and the engine's fixed 32-byte " +
                             "buffer truncates it silently";
                    return false;
                }
                v.ClipName = args[0];
                return true;

            default:
                reject = $"unknown animation modifier '/{token}' -- the grammar is " +
                         "clip.bsa[/fr:A:B][/r:A:B][/m:N][/clip:NAME][/twofold] " +
                         "(fr: is play SPEED, r: is the FRAME RANGE)";
                return false;
        }
    }

    public override string ToString() => Raw;
}
