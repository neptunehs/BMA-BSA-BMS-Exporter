using System;
using System.Globalization;

namespace AtomEditor.Core;

/// <summary>
/// Value-shape rules for the write path. Every check here states the spec section
/// it comes from and produces a message written for the author, because the
/// failure it prevents is silent in the engine: a wrong-shape value is accepted by
/// the file grammar and then discarded, clamped or ignored by the game.
///
/// This is the single place the key grammars are stated. It deliberately reuses
/// the same tables the diagnostics use (D019 arities, the ten boolean literals),
/// so a write refusal and a lint diagnostic can never disagree about a shape.
/// </summary>
public static class ValueGuards
{
    /// <summary>
    /// Why this value must not be written at this location, or null when it is fine.
    /// <paramref name="parent"/> is the block the value lives in (null = document root).
    /// </summary>
    public static string? Reject(BlockNode? parent, string key, string value)
    {
        if (parent == null) return null;

        // ---- animations role values -----
        if (parent.Parent == null && parent.Name == "animations")
        {
            AnimationValue? parsed = AnimationValue.TryParse(value, out string? anim);
            return anim;   // null when the value parses
        }

        // ---- @-event values: CLASS/arg[/arg...]
        if (parent.IsAtBlock)
        {
            EventValue ev = EventValue.Parse(value);
            switch (ev.Action)
            {
                case EventAction.None:
                case EventAction.Cam:
                    return null;                       // empty and payload-less cam are legal
                case EventAction.Alpha:
                    return ev.Args.Count is 2 or 3 ? null
                        : $"alpha/A/B[/C] takes 2 or 3 arguments, got {ev.Args.Count}";
                case EventAction.Scale:
                    return ev.Args.Count == 2 ? null
                        : $"scale/A/B takes 2 arguments, got {ev.Args.Count}";
                case EventAction.Color:
                    return ev.Args.Count == 2 ? null
                        : $"color/COLOUR/B takes 2 arguments, got {ev.Args.Count}";
                case EventAction.Script:
                    return ev.Args.Count == 1 ? null
                        : $"script/NAME takes 1 argument, got {ev.Args.Count}";
                default:
                    return $"unknown @-event class '{ev.Class}' -- the documented classes " +
                           "are cam / alpha / scale / color / script (an unknown class is " +
                           "silently ignored)";
            }
        }

        // ---- typed attachment keys ----------
        // trans/coord/time are checked wherever they appear (the D-rules are global
        // too). slot/surface/boolean flags only exist under attachments/0|1/<kind>,
        // so they are scoped to that subtree: a same-named key anywhere else is not
        // one of these and must not be refused.
        string v = value.Trim();
        bool inAttachments = InAttachments(parent);

        switch (key)
        {
            case "trans":
            case "coord":
                // Exactly 4 or 7 numeric components; every other count is discarded
                // by the engine with no error and no log (D019, 
                return VectorReject(key, v, new[] { 4, 7 }, numeric: true);

            case "key":
            {
                // The count its attachment kind's parser demands; a wrong count is
                // ignored and the default is used (D020, 
                int? want = SlashVector.RequiredKeyCount(parent.Name);
                if (want == null) return null;         // that kind does not constrain key
                return VectorReject(key, v, new[] { want.Value }, numeric: false);
            }

            case "time":
                // Strict: exactly two components, else the record silently becomes
                // (0.0, 24.0) (D021, 
                return VectorReject(key, v, new[] { 2 }, numeric: true);

            case "slot":
                if (!inAttachments) break;
                if (!IsInteger(v))
                    return $"slot must be an integer, got '{v}'";
                if (!int.TryParse(v, out int slot) || slot < 0 || slot > 8)
                    return $"slot must be 0..8 (the engine clamps, silently discarding " +
                           $"your intent) -- got '{v}'";
                return null;

            case "surface":
                if (!inAttachments) break;
                if (!IsInteger(v))
                    return $"surface must be an integer, got '{v}'";
                if (!int.TryParse(v, out int surface) || surface < 0 || surface > 255)
                    return $"surface is clamped to 0..255 (absent means 255) -- got '{v}'";
                return null;

            case "compass":
            case "bboxtop":
            case "nopscale":
            case "restart":
            case "iina":
                if (!inAttachments) break;
                // Byte-exact, case-sensitive literals; anything else is silently
                // FALSE (D022, 
                return SlashVector.IsBooleanLiteral(v) ? null
                    : $"'{key}' takes one of the engine's ten literals " +
                      "(1/true/on/enable/yes or 0/false/off/disable/no, " +
                      $"CASE-SENSITIVE) -- '{v}' would be silently FALSE";
        }

        return null;
    }

    /// <summary>True when the block sits under an attachments/0|1/... subtree.</summary>
    private static bool InAttachments(BlockNode block) =>
        block.Path.StartsWith("attachments/", StringComparison.Ordinal) ||
        block.Path.IndexOf("/attachments/", StringComparison.Ordinal) >= 0;

    private static string? VectorReject(string key, string value, int[] allowed, bool numeric)
    {
        SlashVector vec = SlashVector.Parse(value);
        int count = vec.Count;
        string want = string.Join(" or ", allowed);

        bool ok = false;
        foreach (int a in allowed) if (a == count) { ok = true; break; }
        if (!ok)
            return $"{key} must have {want} components, got {count} " +
                   $"(any other count is discarded by the engine with no error and no log)";

        if (numeric && !vec.AllNumeric)
            return $"{key} components must all be numbers, got '{value}'";
        return null;
    }

    private static bool IsInteger(string s) =>
        s.Length > 0 && int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out _);
}
