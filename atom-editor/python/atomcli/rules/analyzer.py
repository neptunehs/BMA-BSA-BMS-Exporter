"""The diagnostics engine (port of ``Rules/Analyzer.cs``).

Every rule here is declared in the atom-editor design  with a
citation to the format notes. Adding a rule without a citation is a spec
violation.

Message text is reproduced verbatim from the C# build, because the CLI's output
is a contract: byte-identical for the same argv and input).
"""

from ..core.numeric import try_parse_double, try_parse_int
from ..core.value_syntax import (BOOLEAN_FALSE_LITERALS, BOOLEAN_FLAG_KEYS,
                                 BOOLEAN_TRUE_LITERALS, SlashVector,
                                 is_boolean_literal, required_key_count)
from ..generated import corpus_data as C
from .diagnostic import Diagnostic, Severity


class Analyzer:
    def __init__(self, ctx):
        self._ctx = ctx
        self._out = []

    # ------------------------------------------------------------------ entry

    def run(self, doc):
        self._out = []

        self._d001_braces(doc)
        self._d002_trigger_frame(doc)
        self._d003_main_class(doc)
        self._d004_attack_class(doc)
        self._d005_arena_bonuses(doc)
        self._d006_attach_group_name(doc)
        self._d007_slot_range(doc)
        self._d008_prefetch_literal(doc)
        self._d009_script_calccells(doc)
        self._d010_warning_key(doc)
        self._d011_arena_stat_enum(doc)
        self._d012_editor_block(doc)
        self._d013_slot_zero(doc)
        self._d014_logbits_value(doc)
        self._d015_nested_attachments(doc)
        self._d016_stray_root_blocks(doc)
        self._d017_empty_warning(doc)
        self._d018_prefetch_unreferenced(doc)
        self._d019_transform_arity(doc)
        self._d020_key_arity(doc)
        self._d021_time_arity(doc)
        self._d022_boolean_flag_literal(doc)
        self._d023_shadowed_duplicate(doc)
        self._v001_rare_class(doc)
        self._v002_unknown_label(doc)
        self._v003_unknown_warning(doc)
        self._v004_unknown_damage_type(doc)

        # Errors first, then by id. Python's sort is stable, as is LINQ's
        # OrderBy/ThenBy, so rules that share a severity and an id keep their
        # emission order -- which is what keeps this identical to the C# output.
        return sorted(self._out, key=lambda d: (-int(d.severity), d.id))

    def _add(self, id, sev, msg, spec, where=None, detail=None):
        self._out.append(Diagnostic(id, sev, msg, spec, where, detail))

    # ------------------------------------------------------------------ D001

    def _d001_braces(self, doc):
        """Unbalanced braces.

        The 8 official files that ship this way are de-escalated to Info so the
        user is not alarmed about a file the game itself ships.
        """
        # serialize(), NOT raw_text: raw_text is frozen at parse time, so after a
        # structural edit this would report the balance the file had on disk and
        # stay silent about damage the user just introduced.
        o, c = _brace_counts(doc.serialize())
        if o == c:
            return

        delta = o - c
        if delta > 0:
            msg = (f"Brace imbalance: {o} '{{' vs {c} '}}' (missing {delta} '}}'). "
                   "Trailing sections are parsed as nested inside the previous block.")
        else:
            msg = (f"Brace imbalance: {o} '{{' vs {c} '}}' (surplus {-delta} '}}'). "
                   "The enclosing block closes early and later sections re-parent "
                   "to the root.")
        detail = None
        if len(self._ctx.known_brace_damaged_files) > 0:
            detail = ("Note: 8 official files ship brace-damaged and load anyway "
                      "(the parser is tolerant). This may be intentional.")
        self._add("D001", Severity.ERROR, msg, "1.1", detail=detail)

    # ------------------------------------------------------------------ D002

    def _role_bsa(self, role):
        """BSA file bound to a role, or the role name itself when unknown."""
        return self._ctx.role_bsa_files.get(role, role)

    def _d002_trigger_frame(self, doc):
        """An @-event trigger frame must be < the frame count of the wired BSA.

        Provably never fires otherwise.
        """
        if len(self._ctx.role_frame_counts) == 0:
            return

        for anims in doc.top_blocks_of("animations"):
            # role -> bsa file. The value may carry /fr:/r: suffixes and the clip
            # path itself may contain separators (models/a.bsa/fr:25:50), so the
            # shared parser is used rather than value.Split('/')[0] -- which would
            # yield "models".
            for s in anims.scalars:
                first = animation_clip_path(s.value)
                if first.lower().endswith(".bsa"):
                    self._ctx.role_bsa_files.setdefault(s.key, first)

            for at in [b for b in anims.blocks if b.is_at_block]:
                role = at.name[1:]                       # "@teleout" -> "teleout"
                nf = self._ctx.role_frame_counts.get(role)
                if nf is None:
                    continue

                for e in at.scalars:
                    # Entry key grammar is FLOAT [ '?' ACTION ], so the
                    # trigger frame is everything BEFORE the '?'. Parsing the whole
                    # key as a float silently fails on every labelled entry -- which
                    # is why this rule appeared to do nothing.
                    key_part = e.key
                    q = key_part.find("?")
                    if q >= 0:
                        key_part = key_part[:q]

                    frame = try_parse_double(key_part)
                    if frame is None:
                        continue

                    if frame >= nf:
                        self._add(
                            "D002", Severity.ERROR,
                            f"Trigger frame {key_part} is >= the frame count of "
                            f"'{self._role_bsa(role)}' ({nf}). "
                            "This event can never fire.",
                            "4.8", at.path,
                            "Playback reaches frames 0..N-1 only, so a trigger >= N "
                            "is never crossed.")

    # ------------------------------------------------------------------ D003

    def _d003_main_class(self, doc):
        for main in doc.top_blocks_of("main"):
            for c in main.scalars_of("class"):
                if c.value not in C.CLASS_REGISTRY:
                    self._add(
                        "D003", Severity.ERROR,
                        f"class='{c.value}' is not in the 17-entry unit registry. "
                        "No constructor runs; the value is ignored.",
                        "5.10", main.path,
                        "Registry: " + ", ".join(C.CLASS_REGISTRY))

    # ------------------------------------------------------------------ D004

    def _d004_attack_class(self, doc):
        for ap in doc.top_blocks_of("arena_params"):
            for atk in ap.blocks:
                for c in atk.scalars_of("class"):
                    if c.value == "spirit":
                        self._add(
                            "D004", Severity.ERROR,
                            "class=spirit is not in the attack registry (5 entries) \u2014 "
                            "aa_attack_spirit_c is dead code from the file-format point of view.",
                            "5.2", atk.path,
                            "Use spirit{} at the top level instead (see ")
                    elif c.value not in C.ATTACK_CLASS_REGISTRY:
                        self._add(
                            "D004", Severity.ERROR,
                            f"attack class='{c.value}' is not in the registry.",
                            "5.2", atk.path,
                            "Registry: " + ", ".join(C.ATTACK_CLASS_REGISTRY))

    # ------------------------------------------------------------------ D005

    def _d005_arena_bonuses(self, doc):
        for ap in doc.top_blocks_of("arena_params"):
            for ab in ap.blocks_of("arena_bonuses"):
                nums = [b.name for b in ab.blocks]
                if len(nums) == 0:
                    continue

                expected = [str(i) for i in range(1, len(nums) + 1)]
                if nums != expected:
                    self._add(
                        "D005", Severity.ERROR,
                        "arena_bonuses numbering must be contiguous from 1; found " +
                        ",".join(nums) + ". A gap silently truncates the list.",
                        "5.6", ab.path)

    # ------------------------------------------------------ D006/D007/D013

    def _d006_attach_group_name(self, doc):
        for att in doc.top_blocks_of("attachments"):
            for g in att.blocks:
                if g.name not in ("0", "1"):
                    self._add(
                        "D006", Severity.ERROR,
                        f"attachments child '{g.name}' is not '0' or '1'. "
                        "Anything else goes to a silent error path.",
                        "9.1", g.path)

    def _d007_slot_range(self, doc):
        for s, where in _all_slot_scalars(doc):
            slot = try_parse_int(s.value)
            if slot is None:
                continue
            if slot < 0 or slot > 8:
                self._add(
                    "D007", Severity.ERROR,
                    f"slot={slot} is outside 0..8 (the engine clamps, so the intent is lost).",
                    "9.1", where)

    def _d013_slot_zero(self, doc):
        for s, where in _all_slot_scalars(doc):
            if s.value == "0":
                self._add(
                    "D013", Severity.WARNING,
                    "slot=0 is indistinguishable from omitting the key \u2014 both give index 0.",
                    "9.1", where,
                    "slot indexes a 9-entry, 32-byte attach table on the loaded model "
                    "Each record names its own bone via bone_index, but that "
                    "index is assigned when the .bma is loaded, not by this file -- so "
                    "the slot-to-bone binding cannot be checked from the atom, and "
                    "renaming/reordering bones in the .bma moves every slot= that "
                    "uses it, silently.")

    # ------------------------------------------------------------------ D008

    def _d008_prefetch_literal(self, doc):
        for pf in doc.top_blocks_of("prefetch"):
            for s in pf.scalars:
                if s.value != "file":
                    self._add(
                        "D008", Severity.ERROR,
                        f"prefetch entry '{s.key}={s.value}' \u2014 the value must be "
                        "the exact literal 'file'.",
                        "8.2", pf.path,
                        "Any other value is a silent no-op with no log.")

    # ------------------------------------------------------------------ D009

    def _d009_script_calccells(self, doc):
        """``script_calccells`` names a Lua function resolved by global lookup.

        Two guards keep this from over-firing: an EMPTY value is legal and is not
        a missing function (the consumer returns early on an empty name), and the
        rule is INERT unless a vocabulary was actually loaded -- an empty
        vocabulary would otherwise flag all 244 corpus lines.
        """
        if not self._ctx.has_vocabularies or len(self._ctx.lua_functions) == 0:
            return

        for atk in _attack_blocks(doc, ("arena_params", "spirit")):
            for s in atk.scalars_of("script_calccells"):
                name = s.value.strip()
                if len(name) == 0:
                    continue                     # legal: means "no script"
                if name in self._ctx.lua_functions:
                    continue

                self._add(
                    "D009", Severity.WARNING,
                    f"script_calccells='{name}' is not a Lua function in the loaded "
                    "vocabulary. The global lookup fails, so the allowed-cell script "
                    "never runs.",
                    "10.2", atk.path,
                    f"Vocabulary: {self._ctx.vocabulary_source}. "
                    "If the function is defined in a mod's own .lua, load that folder "
                    "to widen it.")

    # ------------------------------------------------------------------ D010

    def _d010_warning_key(self, doc):
        """``warning=`` is a localisation label, not a sound ("""
        if not self._ctx.has_vocabularies or len(self._ctx.lng_keys) == 0:
            return

        for s in _all_scalars_named(doc, "warning"):
            key = s.value.strip()
            if len(key) == 0:
                continue                     # legal: suppresses the message
            if key in self._ctx.lng_keys:
                continue

            where = s.parent.path if s.parent is not None else None
            self._add(
                "D010", Severity.WARNING,
                f"warning='{key}' has no matching localisation key, so the message "
                "renders as an unresolved label.",
                "10.1", where,
                f"Vocabulary: {self._ctx.vocabulary_source}. "
                "If the key is defined in a mod's own .lng, load that folder to widen it.")

    # ------------------------------------------------------------------ D018

    def _d018_prefetch_unreferenced(self, doc):
        """``prefetch`` is a residency pin, not a discovery mechanism (8.4 F2).

        Scoped to .bsa on purpose: the corpus prefetches every hot resource type,
        and the .ptb/.dds/.bma/.wav entries are legitimately referenced by nothing
        in the animations block.
        """
        prefetch_blocks = doc.top_blocks_of("prefetch")
        if len(prefetch_blocks) == 0:
            return

        # Everything the animations blocks reference, as written and as a bare
        # basename. Basename matching is required because the engine itself falls
        # back to it (F7: the engine strips at the last separator).
        referenced = set()
        for anims in doc.top_blocks_of("animations"):
            for s in anims.scalars:
                path = animation_clip_path(s.value)
                if len(path) == 0:
                    continue
                referenced.add(path.lower())
                referenced.add(basename(path).lower())

        # Grouped by key: slime.atom pins slimeball_appear.bsa on two lines, and
        # the engine pins it twice. One diagnostic naming both is more useful than
        # two identical ones -- the user still learns there are two lines to remove.
        dead = {}

        for pf in prefetch_blocks:
            for s in pf.scalars:
                if s.value != "file":
                    continue                  # D008 owns a wrong value
                if not s.key.lower().endswith(".bsa"):
                    continue

                bare = basename(s.key)
                if s.key.lower() in referenced or bare.lower() in referenced:
                    continue

                dead[s.key] = dead.get(s.key, 0) + 1

        for key in sorted(dead.keys()):
            count = dead[key]
            self._add(
                "D018", Severity.WARNING,
                f"prefetch pins '{key}', which no animation in this file references. "
                "It is read into RAM and held for the unit's lifetime, for nothing." +
                (f" It appears on {count} lines." if count > 1 else ""),
                "8.4", prefetch_blocks[0].path,
                "Deleting the entry is safe: prefetch only prevents re-loading, it "
                "never makes a file discoverable (\u00a78.4 F2).")

    # ------------------------------------------------------------------ D019

    def _d019_transform_arity(self, doc):
        """trans/coord have exactly TWO legal arities -- 7 or 4 floats.

        Every other count is discarded silently by the engine: the
        count is compared against 7 and 4, and anything else returns 0 with the
        value thrown away. There is no error path, no log and no clamp-to-default,
        so the effect renders untransformed.
        """
        for top in doc.top:
            for s in top.all_scalars():
                if s.key != "trans" and s.key != "coord":
                    continue
                if len(s.value.strip()) == 0:
                    continue

                v = SlashVector.parse(s.value)
                if v.is_engine_accepted:
                    continue

                self._add(
                    "D019", Severity.ERROR,
                    f"{s.key} has {v.count} components. The engine accepts only 7 "
                    "(posX/posY/posZ/pitch/yaw/roll/scale) or 4 (pitch/yaw/roll/scale, "
                    f"no position) \u2014 this value is discarded silently. Got '{s.value}'.",
                    "9.3.1", s.parent.path if s.parent is not None else None,
                    "No error and no log is produced; the effect just renders untransformed.")

    # ------------------------------------------------------------------ D020

    def _d020_key_arity(self, doc):
        """``key`` is read by a DIFFERENT parser per attachment kind.

        ``omni`` -> 4, ``light_alterator`` -> 13; a wrong count is silently ignored
        and the effect renders with the engine default.
        """
        for att in doc.top_blocks_of("attachments"):
            for group in att.blocks:
                for child in group.blocks:
                    want = required_key_count(child.name)
                    if want is None:
                        continue             # kind does not constrain `key`

                    for s in child.scalars_of("key"):
                        if len(s.value.strip()) == 0:
                            continue
                        v = SlashVector.parse(s.value)
                        if v.count == want:
                            continue

                        self._add(
                            "D020", Severity.ERROR,
                            f"{child.name}/key has {v.count} components but {child.name} "
                            f"requires exactly {want}. The value is ignored and the "
                            f"effect renders with the default.",
                            "9.3.2", child.path,
                            f"Got '{s.value}'.")

    # ------------------------------------------------------------------ D021

    def _d021_time_arity(self, doc):
        """``time`` is STRICT: exactly two components, else (0.0, 24.0).

        Warning, not Error: unlike trans/coord there IS a defined fallback, so the
        value is not "lost" -- but (0, 24) is almost never what was meant.
        """
        for top in doc.top:
            for s in top.all_scalars():
                if s.key != "time":
                    continue
                if len(s.value.strip()) == 0:
                    continue

                v = SlashVector.parse(s.value)
                if v.is_time_accepted:
                    continue

                self._add(
                    "D021", Severity.WARNING,
                    f"time has {v.count} components but must have exactly 2. The engine "
                    "silently substitutes 0 / 24 seconds, which is almost certainly not "
                    "what was intended.",
                    "9.3.2", s.parent.path if s.parent is not None else None,
                    f"Got '{s.value}'. Note: `frame` behaves differently \u2014 it ignores "
                    "surplus components and keeps the first two.")

    # ------------------------------------------------------------------ D022

    def _d022_boolean_flag_literal(self, doc):
        """compass/bboxtop/nopscale/restart/iina read through a literal parser.

        The comparison is byte-exact and CASE-SENSITIVE, so
        ``compass=TRUE``, ``compass=2`` and ``compass=`` all mean OFF with no
        diagnostic from the game. That is the defect class.
        """
        for top in doc.top:
            for s in top.all_scalars():
                if s.key not in BOOLEAN_FLAG_KEYS:
                    continue
                if is_boolean_literal(s.value):
                    continue

                self._add(
                    "D022", Severity.ERROR,
                    f"{s.key}='{s.value}' is not a boolean literal the engine "
                    "recognises, so the flag is treated as FALSE \u2014 no error, no log.",
                    "9.3.4", s.parent.path if s.parent is not None else None,
                    "Accepted: " + ", ".join(BOOLEAN_TRUE_LITERALS) + "  (true)  |  " +
                    ", ".join(BOOLEAN_FALSE_LITERALS) + "  (false). "
                    "The match is CASE-SENSITIVE, so 'True' is not 'true'.")

    # ---------------------------------------------------------- D011/D014

    #: Keys the bonus handler reads **before** it reaches the arena-stat lookup, so they
    #: are not stats and must not be judged by ``the engine routine``:
    #:
    #: * ``logbits`` -- ASM 106457, string -> bitmask, tested against ``[arena+0x12464]``
    #:   (the format notes). Its value is D014's rule.
    #: * ``daytime`` -- ASM 106505, ``+0x34`` int, ``1 << hour`` mask built at
    #:   ``an assembly address 106369-106371`` and tested at ``an assembly address 106521-106523``.
    #:
    #: Measured 2026-10-21 before this exclusion: 379 + 141 of 523 D011 warnings in the
    #: 598-file snapshot were these two keys, i.e. 99.4% noise whose message ("the engine
    #: skips the child") was the opposite of what the engine does. See 
    _ARENA_BONUS_KEYS = ("logbits", "daytime")

    def _d011_arena_stat_enum(self, doc):
        for key, where in _arena_bonus_child_keys(doc):
            if key in self._ARENA_BONUS_KEYS:
                continue
            if key not in C.ARENA_STATS:
                self._add(
                    "D011", Severity.WARNING,
                    f"'{key}' is not a known arena stat. "
                    "The engine logs \"arena_bonuses: unknown param\" and skips the child.",
                    "5.6", where)

    def _d014_logbits_value(self, doc):
        for key, _where in _arena_bonus_child_keys(doc):
            if key != "logbits":
                continue
            # Faithful to the C# build: one pass per logbits occurrence, each
            # scanning every arena_bonuses child. The multiplicity is part of the
            # output contract, so it is reproduced rather than "fixed".
            for ab in doc.top_blocks_of("arena_params"):
                for b in ab.blocks_of("arena_bonuses"):
                    for n in b.blocks:
                        sc = n.scalar("logbits")
                        v = sc.value if sc is not None else None
                        if v is not None and v not in C.LOGBITS_VALUES:
                            self._add(
                                "D014", Severity.WARNING,
                                f"logbits='{v}' is outside the observed set "
                                f"({', '.join(C.LOGBITS_VALUES)}).",
                                "5.6", n.path)

    # ------------------------------------------------------------------ D012

    def _d012_editor_block(self, doc):
        if len(doc.top_blocks_of("editor")) > 0:
            self._add(
                "D012", Severity.INFO,
                "This file has an editor{} block. The game never reads it, so edits here "
                "have no effect in game. It is authoring-tool metadata.",
                "7", "editor")

    # ------------------------------------------------------------------ D015

    def _d015_nested_attachments(self, doc):
        """A real attachments block nested inside another block, with the top-level
        one an empty stub: those attach points are never loaded. ("""
        for top in doc.top_blocks:
            if top.name == "attachments":
                continue
            for nested in top.blocks_of("attachments"):
                stub = doc.top_block("attachments")
                top_level_is_empty_stub = (stub is not None and len(stub.children) == 0)
                self._add(
                    "D015", Severity.WARNING if top_level_is_empty_stub else Severity.INFO,
                    f"'{top.name}/attachments' is nested inside '{top.name}'. " +
                    ("The top-level attachments block is an empty stub, so these "
                     "attach points are never loaded by the engine."
                     if top_level_is_empty_stub else
                     "The engine reads the top-level block; this nested one is ignored."),
                    "9.1", nested.path)

    # ------------------------------------------------------------------ D016

    def _d016_stray_root_blocks(self, doc):
        for b in doc.top_blocks:
            if b.name in ("0", "particle"):
                self._add(
                    "D016", Severity.INFO,
                    f"Stray top-level '{b.name}' block. The official corpus contains a few "
                    "of these authoring artifacts (brace-balanced, not engine damage).",
                    "2", b.path)

    # ---------------------------------------------------------------- D023

    #: Parents whose children the engine resolves by NAME: `the engine routine` returns the
    #: index of the **first** child with a matching name, so a later namesake is
    #: unreachable. `attachments` and `custom_params` are deliberately absent -- their
    #: readers iterate every child (`the engine routine` the engine code 359726, `the engine routine` ASM
    #: 992258), so repeats there are legal and meaningful (447 official files ship two
    #: `1{}`). Containers whose reader is UNKNOWN are absent too: flagging those would
    #: be a guess ( 5.1 D023).
    _NAME_LOOKUP_PARENTS = frozenset({
        "main", "model", "animations", "arena_params", "arena_bonuses",
        "resistances", "damage",
    })

    #: Root children with a proven single-lookup reader (D023).
    _ROOT_LOOKUP = frozenset({
        "main", "arena_params", "attachments", "animations", "scripts", "prefetch",
    })

    def _d023_shadowed_duplicate(self, doc):
        """A repeated child name where the reader takes a name: the copy is dead."""
        seen = set()
        for b in doc.top_blocks:
            if b.name not in self._ROOT_LOOKUP:
                continue
            if b.name in seen:
                self._d023(b, "<root>", b.name)
            else:
                seen.add(b.name)
        for top in doc.top_blocks:
            self._d023_walk(top)

    def _d023_walk(self, block):
        if block.name in self._NAME_LOOKUP_PARENTS:
            seen = set()
            for child in block.children:
                # Blocks and scalars share one namespace here: the engine routine searches by
                # name and the caller then filters on the node kind.
                name = child.name if hasattr(child, "children") else child.key
                if name in seen:
                    self._d023(child, block.name, name)
                else:
                    seen.add(name)
        for child in block.blocks:
            self._d023_walk(child)

    def _d023(self, child, parent_name, name):
        where = getattr(child, "path", None)
        if where is None:                       # a scalar has no path of its own
            base = child.parent.path if child.parent is not None else ""
            where = (base + "/" if base else "") + child.key
        self._add(
            "D023", Severity.WARNING,
            f"'{where}' repeats the name '{name}' under '{parent_name}'. The engine "
            "looks that name up and stops at the first one, so this occurrence is never "
            "read. (Blocks whose loader iterates every child -- attachments, "
            "custom_params -- are not affected.)",
            "4.4", where)

    # ---------------------------------------------------------- D017/V003

    def _d017_empty_warning(self, doc):
        for v, where in _all_warning_values(doc):
            if len(v) == 0:
                self._add(
                    "D017", Severity.WARNING,
                    "warning= is empty. An empty value deliberately SUPPRESSES the message; "
                    "make sure that is intended.",
                    "10.1", where)

    def _v003_unknown_warning(self, doc):
        for v, where in _all_warning_values(doc):
            if len(v) > 0 and v not in C.WARNING_VALUES:
                self._add(
                    "V003", Severity.WARNING,
                    f"warning='{v}' is not among the 22 values observed in the official "
                    "corpus. The engine does not validate it \u2014 an unmatched key "
                    "renders as an unresolved label.",
                    "10.1", where)

    # ------------------------------------------------------------------ V001

    def _v001_rare_class(self, doc):
        for main in doc.top_blocks_of("main"):
            for c in main.scalars_of("class"):
                n = C.CLASS_COUNTS.get(c.value)
                if n is not None and n <= 10:
                    self._add(
                        "V001", Severity.INFO,
                        f"class='{c.value}' appears in only {n} of {C.FILES} official "
                        "files. Valid, but rare \u2014 check it is what you intend.",
                        "5.10", main.path)

    # ------------------------------------------------------------------ V002

    def _v002_unknown_label(self, doc):
        for anims in doc.top_blocks_of("animations"):
            for at in [b for b in anims.blocks if b.is_at_block]:
                for e in at.scalars:
                    q = e.key.find("?")
                    if q < 0:
                        continue
                    label = e.key[q + 1:]
                    if len(label) == 0:
                        continue
                    if label not in C.ACTION_LABELS:
                        self._add(
                            "V002", Severity.WARNING,
                            f"action label '?{label}' is not among the 49 observed in the "
                            "corpus. Labels are OPAQUE to the engine, so this is a novelty "
                            "flag, not an error.",
                            "4.6", at.path)

    # ------------------------------------------------------------------ V004

    def _v004_unknown_damage_type(self, doc):
        for ap in doc.top_blocks_of("arena_params"):
            for atk in ap.blocks:
                for blk in (atk.block("damage"), atk.block("resistances")):
                    if blk is None:
                        continue
                    for s in blk.scalars:
                        if s.key not in C.DAMAGE_TYPES:
                            self._add(
                                "V004", Severity.INFO,
                                f"damage/resistance type '{s.key}' is outside the five that "
                                f"ship ({', '.join(C.DAMAGE_TYPES)}). "
                                "'glacial' and 'bleed' are mod-only and do not exist in the "
                                "official data.",
                                "5.4", blk.path)


# ------------------------------------------------------------------- helpers

def _brace_counts(text):
    from ..core.document import AtomDocument
    return AtomDocument.brace_counts(text)


def animation_clip_path(value):
    """The clip file path from an ``animations`` value.

    The grammar is ``path[/suffix...]`` with suffixes
    ``fr``/``t``/``r``/``fwd``/``mo``/``m``/``clip``/``twofold``. The
    obvious ``value.Split('/')[0]`` is WRONG: the path may itself contain
    separators (``models/a.bsa/fr:25:50``), and taking the first segment yields
    ``"models"``. The path therefore ends at the extension.
    """
    v = value.strip()
    dot = v.lower().find(".bsa")
    if dot >= 0:
        return v[:dot + 4]
    return v.split("/")[0].strip()


def basename(path):
    """File name after the last '/' or '\\'."""
    return path.replace("\\", "/").split("/")[-1]


def _all_slot_scalars(doc):
    for att in doc.top_blocks_of("attachments"):
        for g in att.blocks_of("0"):
            for s in g.scalars_of("slot"):
                yield s, g.path
            for child in g.blocks:
                for s in child.scalars_of("slot"):
                    yield s, child.path


def _attack_blocks(doc, names):
    """The attack sub-blocks of the given top-level block names.

    ``script_calccells`` is authored under ``arena_params/<attack>`` AND,
    separately, under a top-level ``spirit{<attack>}``: 14 of the 244
    corpus lines sit under spirit, matching the second writer).
    """
    for n in names:
        for b in doc.top_blocks_of(n):
            for atk in b.blocks:
                yield atk


def _all_scalars_named(doc, key):
    for top in doc.top:
        for s in top.all_scalars():
            if s.key == key:
                yield s


def _arena_bonus_child_keys(doc):
    """Every scalar key inside any ``arena_bonuses/N{}`` block, with its path."""
    for ab in doc.top_blocks_of("arena_params"):
        for b in ab.blocks_of("arena_bonuses"):
            for n in b.blocks:
                for s in n.scalars:
                    yield s.key, n.path


def _all_warning_values(doc):
    for ap in doc.top_blocks_of("arena_params"):
        for atk in ap.blocks:
            for s in atk.scalars_of("warning"):
                yield s.value, atk.path
