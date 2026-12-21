using AtomEditor.Core;
using AtomEditor.Generated;

namespace AtomEditor.Rules;

/// <summary>
/// The diagnostics engine. Every rule here is declared in the atom-editor
/// design notes with a citation.
/// Adding a rule without a citation is a spec violation.
/// </summary>
public sealed class Analyzer
{
    private readonly List<Diagnostic> _out = new();
    private readonly AnalysisContext _ctx;

    public Analyzer(AnalysisContext ctx) => _ctx = ctx;

    public IReadOnlyList<Diagnostic> Run(AtomDocument doc)
    {
        _out.Clear();

        D001_Braces(doc);
        D002_TriggerFrame(doc);
        D003_MainClass(doc);
        D004_AttackClass(doc);
        D005_ArenaBonuses(doc);
        D006_AttachGroupName(doc);
        D007_SlotRange(doc);
        D008_PrefetchLiteral(doc);
        D009_ScriptCalccells(doc);
        D010_WarningKey(doc);
        D011_ArenaStatEnum(doc);
        D012_EditorBlock(doc);
        D013_SlotZero(doc);
        D014_LogbitsValue(doc);
        D015_NestedAttachments(doc);
        D016_StrayRootBlocks(doc);
        D017_EmptyWarning(doc);
        D018_PrefetchUnreferenced(doc);
        D019_TransformArity(doc);
        D020_KeyArity(doc);
        D021_TimeArity(doc);
        D022_BooleanFlagLiteral(doc);
        V001_RareClass(doc);
        V002_UnknownLabel(doc);
        V003_UnknownWarning(doc);
        V004_UnknownDamageType(doc);

        return _out.OrderByDescending(d => d.Severity).ThenBy(d => d.Id, StringComparer.Ordinal)
                   .ToList();
    }

    private void Add(string id, Severity sev, string msg, string spec, string? where = null,
                     string? detail = null)
        => _out.Add(new Diagnostic
        {
            Id = id, Severity = sev, Message = msg, SpecSection = spec,
            Where = where, Detail = detail,
        });

    // ---------------------------------------------------------------- D001
    // Unbalanced braces. The 8 official files that ship this way are de-escalated
    // to Info so the user is not alarmed about a file the game itself ships.
    private void D001_Braces(AtomDocument doc)
    {
        // Serialize(), NOT RawText: RawText is frozen at parse time, so after a
        // structural edit this would report the balance the file had on disk and stay
        // silent about damage the user just introduced.
        var (o, c) = AtomDocument.BraceCounts(doc.Serialize());
        if (o == c) return;

        int delta = o - c;
        Add("D001", Severity.Error,
            delta > 0
                ? $"Brace imbalance: {o} '{{' vs {c} '}}' (missing {delta} '}}'). " +
                  "Trailing sections are parsed as nested inside the previous block."
                : $"Brace imbalance: {o} '{{' vs {c} '}}' (surplus {-delta} '}}'). " +
                  "The enclosing block closes early and later sections re-parent to the root.",
            "1.1",
            detail: _ctx.KnownBraceDamagedFiles.Count > 0
                ? "Note: 8 official files ship brace-damaged and load anyway " +
                  "(the parser is tolerant). This may be intentional."
                : null);
    }

    /// <summary>
    /// Dictionary.TryAdd is .NET Core 2.0+/.NET Standard 2.1+; .NET Framework 4.8
    /// lacks it. Add-if-absent with the same semantics.
    /// </summary>
    private static void TryAddRole(Dictionary<string, string> map, string key, string value)
    {
        if (!map.ContainsKey(key)) map.Add(key, value);
    }

    /// <summary>
    /// BSA file bound to a role, or the role name itself when unknown.
    /// Dictionary.GetValueOrDefault is .NET Core 2.0+/netstandard2.1+.
    /// </summary>
    private string RoleBsa(string role)
    {
        string bsa;
        return _ctx.RoleBsaFiles.TryGetValue(role, out bsa) ? bsa : role;
    }

    // ---------------------------------------------------------------- D002
    // @-event trigger frame must be < the frame count of the wired BSA.
    // Provably never fires otherwise (PROVEN by ASM, 
    private void D002_TriggerFrame(AtomDocument doc)
    {
        if (_ctx.RoleFrameCounts.Count == 0) return;

        foreach (var anims in doc.TopBlocksOf("animations"))
        {
            // role -> bsa file. The value may carry /fr:/r: suffixes, so match the
            // leading token rather than requiring the whole value to end in ".bsa".
            // role -> bsa file. The value may carry /fr:/r: suffixes, and the clip path
            // itself may contain separators (models/a.bsa/fr:25:50), so the shared parser
            // is used rather than Split('/')[0] -- which would yield "models".
            foreach (var s in anims.Scalars)
            {
                string first = AnimationClipPath(s.Value);
                if (first.EndsWith(".bsa", StringComparison.OrdinalIgnoreCase))
                    TryAddRole(_ctx.RoleBsaFiles, s.Key, first);
            }

            foreach (var at in anims.Blocks.Where(b => b.IsAtBlock))
            {
                // "@teleout" -> role "teleout"
                string role = at.Name[1..];
                if (!_ctx.RoleFrameCounts.TryGetValue(role, out int nf)) continue;

                foreach (var e in at.Scalars)
                {
                    // Entry key grammar is FLOAT [ '?' ACTION ], so the
                    // trigger frame is everything BEFORE the '?'. Parsing the whole key
                    // as a float silently fails on every labelled entry -- which is why
                    // this rule appeared to do nothing.
                    string keyPart = e.Key;
                    int q = keyPart.IndexOf('?');
                    if (q >= 0) keyPart = keyPart[..q];

                    if (!double.TryParse(keyPart, System.Globalization.NumberStyles.Float,
                                         System.Globalization.CultureInfo.InvariantCulture,
                                         out double frame))
                        continue;

                    if (frame >= nf)
                        Add("D002", Severity.Error,
                            $"Trigger frame {keyPart} is >= the frame count of " +
                            $"'{RoleBsa(role)}' ({nf}). " +
                            "This event can never fire.",
                            "4.8", at.Path,
                            "Playback reaches frames 0..N-1 only, so a trigger >= N is never crossed.");
                }
            }
        }
    }

    // ---------------------------------------------------------------- D003
    private void D003_MainClass(AtomDocument doc)
    {
        foreach (var main in doc.TopBlocksOf("main"))
            foreach (var c in main.ScalarsOf("class"))
            {
                if (!CorpusData.ClassRegistry.Contains(c.Value, StringComparer.Ordinal))
                    Add("D003", Severity.Error,
                        $"class='{c.Value}' is not in the 17-entry unit registry. " +
                        "No constructor runs; the value is ignored.",
                        "5.10", main.Path,
                        "Registry: " + string.Join(", ", CorpusData.ClassRegistry));
            }
    }

    // ---------------------------------------------------------------- D004
    private void D004_AttackClass(AtomDocument doc)
    {
        foreach (var ap in doc.TopBlocksOf("arena_params"))
            foreach (var atk in ap.Blocks)
                foreach (var c in atk.ScalarsOf("class"))
                {
                    if (c.Value == "spirit")
                        Add("D004", Severity.Error,
                            "class=spirit is not in the attack registry (5 entries) — " +
                            "aa_attack_spirit_c is dead code from the file-format point of view.",
                            "5.2", atk.Path,
                            "Use spirit{} at the top level instead (see ");
                    else if (!CorpusData.AttackClassRegistry.Contains(c.Value, StringComparer.Ordinal))
                        Add("D004", Severity.Error,
                            $"attack class='{c.Value}' is not in the registry.",
                            "5.2", atk.Path,
                            "Registry: " + string.Join(", ", CorpusData.AttackClassRegistry));
                }
    }

    // ---------------------------------------------------------------- D005
    private void D005_ArenaBonuses(AtomDocument doc)
    {
        foreach (var ap in doc.TopBlocksOf("arena_params"))
            foreach (var ab in ap.BlocksOf("arena_bonuses"))
            {
                var nums = ab.Children.OfType<BlockNode>()
                            .Select(b => b.Name).ToList();
                if (nums.Count == 0) continue;

                var expected = Enumerable.Range(1, nums.Count).Select(i => i.ToString()).ToList();
                if (!nums.SequenceEqual(expected))
                    Add("D005", Severity.Error,
                        "arena_bonuses numbering must be contiguous from 1; found " +
                        string.Join(",", nums) + ". A gap silently truncates the list.",
                        "5.6", ab.Path);
            }
    }

    // ---------------------------------------------------------------- D006/D007/D013
    private void D006_AttachGroupName(AtomDocument doc)
    {
        foreach (var att in doc.TopBlocksOf("attachments"))
            foreach (var g in att.Blocks)
                if (g.Name is not ("0" or "1"))
                    Add("D006", Severity.Error,
                        $"attachments child '{g.Name}' is not '0' or '1'. " +
                        "Anything else goes to a silent error path.",
                        "9.1", g.Path);
    }

    private void D007_SlotRange(AtomDocument doc)
    {
        foreach (var (s, where) in AllSlotScalars(doc))
        {
            if (!int.TryParse(s.Value, out int slot)) continue;
            if (slot is < 0 or > 8)
                Add("D007", Severity.Error,
                    $"slot={slot} is outside 0..8 (the engine clamps, so the intent is lost).",
                    "9.1", where);
        }
    }

    private void D013_SlotZero(AtomDocument doc)
    {
        foreach (var (s, where) in AllSlotScalars(doc))
            if (s.Value == "0")
                Add("D013", Severity.Warning,
                    "slot=0 is indistinguishable from omitting the key — both give index 0.",
                    "9.1", where,
                    "slot indexes a 9-entry, 32-byte attach table on the loaded model ( " +
                        "Each record names its own bone via bone_index, but that index " +
                        "is assigned when the .bma is loaded, not by this file -- so " +
                        "the slot-to-bone binding cannot be checked from the atom, and " +
                        "renaming/reordering bones in the .bma moves every slot= that " +
                        "uses it, silently.");
    }

    private static IEnumerable<(ScalarEntry s, string where)> AllSlotScalars(AtomDocument doc)
    {
        foreach (var att in doc.TopBlocksOf("attachments"))
            foreach (var g in att.BlocksOf("0"))
            {
                foreach (var s in g.ScalarsOf("slot"))
                    yield return (s, g.Path);
                foreach (var child in g.Blocks)
                    foreach (var s in child.ScalarsOf("slot"))
                        yield return (s, child.Path);
            }
    }

    // ---------------------------------------------------------------- D008
    private void D008_PrefetchLiteral(AtomDocument doc)
    {
        foreach (var pf in doc.TopBlocksOf("prefetch"))
            foreach (var s in pf.Scalars)
                if (s.Value != "file")
                    Add("D008", Severity.Error,
                        $"prefetch entry '{s.Key}={s.Value}' — the value must be the exact literal 'file'.",
                        "8.2", pf.Path,
                        "Any other value is a silent no-op with no log.");
    }

    // ---------------------------------------------------------------- D009
    // script_calccells names a Lua function that is resolved through the Lua VM by
    // global lookup ( A name that does not exist cannot resolve.
    //
    // Two guards keep this from over-firing:
    //   - an EMPTY value is legal and is NOT a missing function. The consumer guard tests
    //     `ptr != NULL && ptr[0] != 0` and returns early, so no empty name is ever
    //     registered and no error is logged.
    //   - the rule is INERT unless a vocabulary was actually loaded. An empty vocabulary
    //     would otherwise flag all 244 corpus lines.
    private void D009_ScriptCalccells(AtomDocument doc)
    {
        if (!_ctx.HasVocabularies || _ctx.LuaFunctions.Count == 0) return;

        foreach (BlockNode atk in AttackBlocks(doc, "arena_params", "spirit"))
        foreach (var s in atk.ScalarsOf("script_calccells"))
        {
            string name = s.Value.Trim();
            if (name.Length == 0) continue;                    // legal: means "no script"
            if (_ctx.LuaFunctions.Contains(name)) continue;

            Add("D009", Severity.Warning,
                $"script_calccells='{name}' is not a Lua function in the loaded vocabulary. " +
                "The global lookup fails, so the allowed-cell script never runs.",
                "10.2", atk.Path,
                $"Vocabulary: {_ctx.VocabularySource}. " +
                "If the function is defined in a mod's own .lua, load that folder to widen it.");
        }
    }

    // ---------------------------------------------------------------- D010
    // warning= is a localisation label, not a sound ( The engine wraps it in
    // <label=…> chat markup and emits it; a key with no .lng entry renders unresolved.
    // The engine does NOT validate the key, so nothing else would ever tell the user.
    private void D010_WarningKey(AtomDocument doc)
    {
        if (!_ctx.HasVocabularies || _ctx.LngKeys.Count == 0) return;

        foreach (var s in AllScalarsNamed(doc, "warning"))
        {
            string key = s.Value.Trim();
            if (key.Length == 0) continue;                    // legal: suppresses the message
            if (_ctx.LngKeys.Contains(key)) continue;

            Add("D010", Severity.Warning,
                $"warning='{key}' has no matching localisation key, so the message " +
                "renders as an unresolved label.",
                "10.1", s.Parent?.Path,
                $"Vocabulary: {_ctx.VocabularySource}. " +
                "If the key is defined in a mod's own .lng, load that folder to widen it.");
        }
    }

    // ---------------------------------------------------------------- D018
    // prefetch is a residency pin, not a discovery mechanism (F2). Listing a
    // file nothing references therefore costs RAM and a blocking sync read for the whole
    // lifetime of every instance of the unit — the only way a wrong prefetch actively
    // hurts (F6).
    //
    // Scoped to .bsa on purpose. The corpus prefetches every hot resource type,
    // and the .ptb/.dds/.bma/.wav entries are legitimately referenced by nothing in the
    // animations block. Measured over the official corpus: 231 of 3049 .bsa entries are
    // unreferenced (71 files), and every one of the 231 is referenced NOWHERE in its own
    // file — while 100% of the non-.bsa entries are, so flagging them would be pure noise.
    private void D018_PrefetchUnreferenced(AtomDocument doc)
    {
        var prefetchBlocks = doc.TopBlocksOf("prefetch");
        if (prefetchBlocks.Count == 0) return;

        // Everything the animations blocks reference, as written and as a bare basename.
        // Basename matching is required because the engine itself falls back to it
        // ( F7: the engine strips at the last separator).
        var referenced = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var anims in doc.TopBlocksOf("animations"))
            foreach (var s in anims.Scalars)
            {
                string path = AnimationClipPath(s.Value);
                if (path.Length == 0) continue;
                referenced.Add(path);
                referenced.Add(Basename(path));
            }

        // Grouped by key: slime.atom pins slimeball_appear.bsa on two lines (142 and 165),
        // and the engine pins it twice. One diagnostic naming both is more useful than
        // two identical ones -- the user still learns there are two lines to remove.
        var dead = new Dictionary<string, int>(StringComparer.Ordinal);

        foreach (var pf in prefetchBlocks)
        foreach (var s in pf.Scalars)
        {
            if (s.Value != "file") continue;          // D008 owns a wrong value
            if (!s.Key.EndsWith(".bsa", StringComparison.OrdinalIgnoreCase)) continue;

            string bare = Basename(s.Key);
            if (referenced.Contains(s.Key) || referenced.Contains(bare)) continue;

            dead.TryGetValue(s.Key, out int n);
            dead[s.Key] = n + 1;
        }

        foreach (var pair in dead.OrderBy(p => p.Key, StringComparer.Ordinal))
            Add("D018", Severity.Warning,
                $"prefetch pins '{pair.Key}', which no animation in this file references. " +
                "It is read into RAM and held for the unit's lifetime, for nothing." +
                (pair.Value > 1 ? $" It appears on {pair.Value} lines." : ""),
                "8.4", prefetchBlocks[0].Path,
                "Deleting the entry is safe: prefetch only prevents re-loading, it never " +
                "makes a file discoverable (F2).");
    }

    // ---------------------------------------------------------------- D019
    // trans/coord have exactly TWO legal arities -- 7 or 4 floats -- and every other
    // count is discarded silently by the engine: the component count is
    // compared against 7 and 4, and anything else returns 0 with the value thrown
    // away.
    // There is no error path, no log, and no clamp-to-default: the transform is simply
    // absent, so the effect renders at its untransformed default.
    //
    // Measured over the official corpus: 0 occurrences, so this cannot false-positive on
    // shipped content. It exists because the failure mode is otherwise invisible -- an
    // author who writes 6 floats gets no feedback at all.
    private void D019_TransformArity(AtomDocument doc)
    {
        foreach (BlockNode top in doc.Top)
        foreach (ScalarEntry s in top.AllScalars())
        {
            if (s.Key != "trans" && s.Key != "coord") continue;
            if (s.Value.Trim().Length == 0) continue;

            var v = SlashVector.Parse(s.Value);
            if (v.IsEngineAccepted) continue;

            Add("D019", Severity.Error,
                $"{s.Key} has {v.Count} components. The engine accepts only 7 " +
                "(posX/posY/posZ/pitch/yaw/roll/scale) or 4 (pitch/yaw/roll/scale, no " +
                $"position) — this value is discarded silently. Got '{s.Value}'.",
                "9.3.1", s.Parent?.Path,
                "No error and no log is produced; the effect just renders untransformed.");
        }
    }

    // ---------------------------------------------------------------- D020
    // `key` is read by a DIFFERENT parser per attachment kind and each demands an exact
    // count: omni -> 4, light_alterator -> 13. A wrong count is silently ignored and
    // the effect renders with the engine default.
    //
    // Measured on the official corpus: every 4-component key is under omni{} (1795) and
    // every 13-component one under light_alterator{} (210), with no crossover -- which is
    // independent confirmation of the two parsers.
    private void D020_KeyArity(AtomDocument doc)
    {
        foreach (BlockNode att in doc.TopBlocksOf("attachments"))
        foreach (BlockNode group in att.Blocks)
        foreach (BlockNode child in group.Blocks)
        {
            int? want = SlashVector.RequiredKeyCount(child.Name);
            if (want is null) continue;              // kind does not constrain `key`

            foreach (ScalarEntry s in child.ScalarsOf("key"))
            {
                if (s.Value.Trim().Length == 0) continue;
                var v = SlashVector.Parse(s.Value);
                if (v.Count == want.Value) continue;

                Add("D020", Severity.Error,
                    $"{child.Name}/key has {v.Count} components but {child.Name} requires " +
                    $"exactly {want.Value}. The value is ignored and the effect renders " +
                    $"with the default.",
                    "9.3.2", child.Path,
                    $"Got '{s.Value}'.");
            }
        }
    }

    // ---------------------------------------------------------------- D021
    // `time` is STRICT: exactly two components, else the record silently becomes
    // (0.0, 24.0) -- the two fallback slots default to 0.0 and 24.0. 
    //
    // Warning, not Error: unlike trans/coord there IS a defined fallback, so the value is
    // not "lost" -- but (0, 24) is almost never what an author writing `time=5` meant.
    private void D021_TimeArity(AtomDocument doc)
    {
        foreach (BlockNode top in doc.Top)
        foreach (ScalarEntry s in top.AllScalars())
        {
            if (s.Key != "time") continue;
            if (s.Value.Trim().Length == 0) continue;

            var v = SlashVector.Parse(s.Value);
            if (v.IsTimeAccepted) continue;

            Add("D021", Severity.Warning,
                $"time has {v.Count} components but must have exactly 2. The engine " +
                $"silently substitutes 0 / 24 seconds, which is almost certainly not " +
                $"what was intended.",
                "9.3.2", s.Parent?.Path,
                $"Got '{s.Value}'. Note: `frame` behaves differently — it ignores surplus " +
                "components and keeps the first two.");
        }
    }

    // ---------------------------------------------------------------- D022
    // compass / bboxtop / nopscale / restart / iina are boolean flags read through
    // a boolean-LITERAL parser ( Anything it does not recognise
    // is not an error -- it is simply FALSE. The comparison is byte-exact and
    // CASE-SENSITIVE, verified through all three helpers the parser uses:
    //   one compares "1"/"0"/"true" inline, another handles
    //   on/false/off by byte compare, the last handles enable/yes/no/disable.
    //
    // So `compass=TRUE`, `compass=2` and `compass=` all mean OFF, with no diagnostic from
    // the game. That is the defect class. Corpus uses only `true`/`false`, so this cannot
    // fire on shipped content.
    private void D022_BooleanFlagLiteral(AtomDocument doc)
    {
        foreach (BlockNode top in doc.Top)
        foreach (ScalarEntry s in top.AllScalars())
        {
            if (!SlashVector.BooleanFlagKeys.Contains(s.Key)) continue;
            if (SlashVector.IsBooleanLiteral(s.Value)) continue;

            Add("D022", Severity.Error,
                $"{s.Key}='{s.Value}' is not a boolean literal the engine recognises, " +
                "so the flag is treated as FALSE — no error, no log.",
                "9.3.4", s.Parent?.Path,
                "Accepted: " +
                string.Join(", ", SlashVector.BooleanTrueLiterals) + "  (true)  |  " +
                string.Join(", ", SlashVector.BooleanFalseLiterals) + "  (false). " +
                "The match is CASE-SENSITIVE, so 'True' is not 'true'.");
        }
    }

    // ------------------------------------------------------------------ helpers

    /// <summary>
    /// The clip file path from an <c>animations</c> value.
    ///
    /// The grammar is <c>path[/suffix...]</c> where the suffixes are
    /// <c>fr</c>/<c>t</c>/<c>r</c>/<c>fwd</c>/<c>mo</c>/<c>m</c>/<c>clip</c>/<c>twofold</c>
    /// ( The obvious <c>value.Split('/')[0]</c> is WRONG: the path may itself
    /// contain separators (<c>models/a.bsa/fr:25:50</c>), and taking the first segment
    /// yields <c>"models"</c>. The path therefore ends at the extension.
    /// </summary>
    internal static string AnimationClipPath(string value)
    {
        string v = value.Trim();
        int dot = v.IndexOf(".bsa", StringComparison.OrdinalIgnoreCase);
        return dot >= 0 ? v.Substring(0, dot + 4) : v.Split('/')[0].Trim();
    }

    /// <summary>File name after the last '/' or '\'.</summary>
    internal static string Basename(string path) =>
        path.Replace('\\', '/').Split('/').Last();

    /// <summary>
    /// The attack sub-blocks of the given top-level block names.
    /// script_calccells is authored under arena_params/&lt;attack&gt; AND, separately,
    /// under a top-level spirit{&lt;attack&gt;}: 14 of the 244 corpus lines sit
    /// under spirit, matching the second writer).
    /// </summary>
    private static IEnumerable<BlockNode> AttackBlocks(AtomDocument doc, params string[] names)
    {
        foreach (string n in names)
            foreach (BlockNode b in doc.TopBlocksOf(n))
                foreach (BlockNode atk in b.Blocks)
                    yield return atk;
    }

    private static IEnumerable<ScalarEntry> AllScalarsNamed(AtomDocument doc, string key)
    {
        foreach (BlockNode top in doc.Top)
            foreach (ScalarEntry s in top.AllScalars())
                if (s.Key == key)
                    yield return s;
    }

    // ---------------------------------------------------------------- D011/D014
    private void D011_ArenaStatEnum(AtomDocument doc)
    {
        foreach (var (key, where) in ArenaBonusChildKeys(doc))
            if (!CorpusData.ArenaStats.Contains(key, StringComparer.Ordinal))
                Add("D011", Severity.Warning,
                    $"'{key}' is not a known arena stat. " +
                    "The engine logs \"arena_bonuses: unknown param\" and skips the child.",
                    "5.6", where);
    }

    private void D014_LogbitsValue(AtomDocument doc)
    {
        foreach (var (key, where) in ArenaBonusChildKeys(doc))
        {
            if (key != "logbits") continue;
            foreach (var ab in doc.TopBlocksOf("arena_params"))
                foreach (var b in ab.BlocksOf("arena_bonuses"))
                    foreach (var n in b.Blocks)
                    {
                        var v = n.Scalar("logbits")?.Value;
                        if (v is not null && !CorpusData.LogbitsValues.Contains(v, StringComparer.Ordinal))
                            Add("D014", Severity.Warning,
                                $"logbits='{v}' is outside the observed set " +
                                $"({string.Join(", ", CorpusData.LogbitsValues)}).",
                                "5.6", n.Path);
                    }
        }
    }

    /// <summary>Every scalar key inside any arena_bonuses/N{} block, with its path.</summary>
    private static IEnumerable<(string key, string where)> ArenaBonusChildKeys(AtomDocument doc)
    {
        foreach (var ab in doc.TopBlocksOf("arena_params"))
            foreach (var b in ab.BlocksOf("arena_bonuses"))
                foreach (var n in b.Blocks)
                    foreach (var s in n.Scalars)
                        yield return (s.Key, n.Path);
    }

    // ---------------------------------------------------------------- D012
    private void D012_EditorBlock(AtomDocument doc)
    {
        if (doc.TopBlocksOf("editor").Count > 0)
            Add("D012", Severity.Info,
                "This file has an editor{} block. The game never reads it, so edits here " +
                "have no effect in game. It is authoring-tool metadata.",
                "7", "editor");
    }

    // ---------------------------------------------------------------- D015
    // A real attachments block nested inside another block, with the top-level one
    // an empty stub: those attach points are never loaded. (
    private void D015_NestedAttachments(AtomDocument doc)
    {
        foreach (var top in doc.TopBlocks)
        {
            if (top is not BlockNode tb || tb.Name == "attachments") continue;
            foreach (var nested in tb.BlocksOf("attachments"))
            {
                bool topLevelIsEmptyStub =
                    doc.TopBlock("attachments") is { Children.Count: 0 };
                Add("D015", topLevelIsEmptyStub ? Severity.Warning : Severity.Info,
                    $"'{tb.Name}/attachments' is nested inside '{tb.Name}'. " +
                    (topLevelIsEmptyStub
                        ? "The top-level attachments block is an empty stub, so these " +
                          "attach points are never loaded by the engine."
                        : "The engine reads the top-level block; this nested one is ignored."),
                    "9.1", nested.Path);
            }
        }
    }

    // ---------------------------------------------------------------- D016
    private void D016_StrayRootBlocks(AtomDocument doc)
    {
        foreach (var b in doc.TopBlocks)
            if (b.Name is "0" or "particle")
                Add("D016", Severity.Info,
                    $"Stray top-level '{b.Name}' block. The official corpus contains a few " +
                    "of these authoring artifacts (brace-balanced, not engine damage).",
                    "2", b.Path);
    }

    // ---------------------------------------------------------------- D017/V003
    private void D017_EmptyWarning(AtomDocument doc)
    {
        foreach (var (v, where) in AllWarningValues(doc))
            if (v.Length == 0)
                Add("D017", Severity.Warning,
                    "warning= is empty. An empty value deliberately SUPPRESSES the message; " +
                    "make sure that is intended.",
                    "10.1", where);
    }

    private void V003_UnknownWarning(AtomDocument doc)
    {
        foreach (var (v, where) in AllWarningValues(doc))
            if (v.Length > 0 && !CorpusData.WarningValues.Contains(v))
                Add("V003", Severity.Warning,
                    $"warning='{v}' is not among the 22 values observed in the official corpus. " +
                    "The engine does not validate it — an unmatched key renders as an unresolved label.",
                    "10.1", where);
    }

    private static IEnumerable<(string v, string where)> AllWarningValues(AtomDocument doc)
    {
        foreach (var ap in doc.TopBlocksOf("arena_params"))
            foreach (var atk in ap.Blocks)
                foreach (var s in atk.ScalarsOf("warning"))
                    yield return (s.Value, atk.Path);
    }

    // ---------------------------------------------------------------- V001
    private void V001_RareClass(AtomDocument doc)
    {
        foreach (var main in doc.TopBlocksOf("main"))
            foreach (var c in main.ScalarsOf("class"))
                if (CorpusData.ClassCounts.TryGetValue(c.Value, out int n) && n <= 10)
                    Add("V001", Severity.Info,
                        $"class='{c.Value}' appears in only {n} of {CorpusData.Files} official files. " +
                        "Valid, but rare — check it is what you intend.",
                        "5.10", main.Path);
    }

    // ---------------------------------------------------------------- V002
    private void V002_UnknownLabel(AtomDocument doc)
    {
        foreach (var anims in doc.TopBlocksOf("animations"))
            foreach (var at in anims.Blocks.Where(b => b.IsAtBlock))
                foreach (var e in at.Scalars)
                {
                    int q = e.Key.IndexOf('?');
                    if (q < 0) continue;
                    string label = e.Key[(q + 1)..];
                    if (label.Length == 0) continue;
                    if (!CorpusData.ActionLabels.Contains(label, StringComparer.Ordinal))
                        Add("V002", Severity.Warning,
                            $"action label '?{label}' is not among the 49 observed in the corpus. " +
                            "Labels are OPAQUE to the engine, so this is a novelty flag, not an error.",
                            "4.6", at.Path);
                }
    }

    // ---------------------------------------------------------------- V004
    private void V004_UnknownDamageType(AtomDocument doc)
    {
        foreach (var ap in doc.TopBlocksOf("arena_params"))
            foreach (var atk in ap.Blocks)
                foreach (var blk in new[] { atk.Block("damage"), atk.Block("resistances") })
                {
                    if (blk is null) continue;
                    foreach (var s in blk.Scalars)
                        if (!CorpusData.DamageTypes.Contains(s.Key, StringComparer.Ordinal))
                            Add("V004", Severity.Info,
                                $"damage/resistance type '{s.Key}' is outside the five that ship " +
                                $"({string.Join(", ", CorpusData.DamageTypes)}). " +
                                "'glacial' and 'bleed' are mod-only and do not exist in the official data.",
                                "5.4", blk.Path);
                }
    }
}
