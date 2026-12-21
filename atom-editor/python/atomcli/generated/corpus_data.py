"""Official-corpus numbers (port of ``Generated/CorpusData.g.cs``).

Source of truth: the format notes (52/52 anchors verified OK
via ``analysis/atom/atom_corpus.py --anchors``; the C# counterpart file is
validated by ``python tools/gen_atom_corpus_cs.py --check``).

These are the OFFICIAL-corpus numbers from the kfs extract (3196 files). They are
used ONLY for advisory diagnostics (format notes). Nothing
here gates an Error-severity rule.
"""

# Official corpus root (not shipped with the tool; absent is tolerated).
OFFICIAL_ROOT = r"C:\Users\neptunehs\AppData\Local\Temp\opencode\atom_kfs"

FILES = 3196
BRACE_IMBALANCE_FILES = 8
ANIMATION_VALUES = 11128
ANIMATION_KEYS = 366

# ---  5.10 : the 17-entry main/class registry -------------
CLASS_REGISTRY = (
    "static", "dynamic", "hero", "army", "box", "castle", "npc", "multistate",
    "hollow", "throwable", "land", "bridge", "chesspiece", "pawn", "spirit",
    "boat", "platform",
)

CLASS_COUNTS = {
    "static": 1376, "throwable": 318, "dynamic": 250, "npc": 207,
    "army": 193, "castle": 187, "chesspiece": 176, "box": 148,
    "hollow": 94, "pawn": 77, "multistate": 67, "bridge": 66,
    "boat": 12, "land": 8, "platform": 8, "hero": 5, "spirit": 4,
}

# ---  5.2 : the 5-entry attack class registry -------------
ATTACK_CLASS_REGISTRY = ("moveattack", "throw", "respawn", "scripted", "spell")

# ---  5.4 : damage types observed in the official corpus --
# (engine table is global and unnamed; these five are all that ship)
DAMAGE_TYPES = ("physical", "poison", "fire", "magic", "astral")

# ---  5.6 : arena stat enum (engine table) ----------------
ARENA_STATS = (
    "speed", "attack", "defense", "health", "initiative", "moral", "defenseup",
    "dfactor", "disspec", "disreload", "dismove", "skipmove", "autofight",
    "hitback", "hitbackprotect", "krit",
)

LOGBITS_VALUES = ("dungeon", "cemetery", "lava", "winter", "sea")

# ---  4.6 : the 49 observed ?-action labels ---------------
# OPAQUE by spec: used for autocomplete + novelty flags only, never for meaning.
ACTION_LABELS = (
    "x", "y", "z", "w", "v", "x1", "x2", "x3", "x4", "m1", "m2", "r0", "r1",
    "rs1", "rs2", "rs3", "rs4", "re1", "re2", "re3", "re4",
    "ms1", "ms2", "me1", "me2", "as1", "ae1", "zx",
    "spawn", "spawnwall", "spawnegg", "spawnenerg",
    "delspawnedegg", "delspawnenerg", "spread", "onemove", "bumc",
    "hand", "handstop", "lift", "liftstop", "drop",
    "lump", "quake", "fish", "fog", "start", "end", "armour",
)

# ---  10.1 : the 22 observed warning= values --------------
WARNING_VALUES = {
    "sw_long", "sw_place", "sw_near", "", "sw_gulp", "warning_resurrect",
    "sw_chest", "warning_loot", "sw_holywater", "sw_firepower", "sw_charm",
    "sw_necro", "warning_cure", "sw_corpse", "sw_eat_corpse", "warning_eat_gobot",
    "warning_not_gobot", "sw_training", "warning_gain_mana", "warning_egg",
    "chieftain_feed_warn", "wh_no_mage",
}

# ---  9.3 : the 23-key attachment vocabulary -------------
# lifetime and nopscale are in the vocabulary but never appear in the corpus.
ATTACHMENT_KEYS = (
    "animation", "atag", "attenuation", "bboxtop", "compass", "coord",
    "envelope", "fadetime", "file", "frame", "iina", "key", "lifetime",
    "lightland", "logic_state", "meshemission", "nopscale", "restart",
    "slot", "surface", "tag", "time", "trans",
)

UNUSED_ATTACHMENT_KEYS = ("lifetime", "nopscale")

# ---  2 : the 19 top-level block names -------------------
TOP_LEVEL_BLOCKS = (
    "main", "editor", "collisions", "attachments", "animations", "scripts",
    "mutators", "timekeys", "arena_params", "prefetch", "vars", "multistate",
    "dynamic", "clippers", "states", "slogic", "spirit",
    # authoring artifacts, brace-balanced, listed so the tree can label them
    "0", "particle",
)

#: Blocks the game never reads. Editing them has no runtime effect.
UNREAD_BY_ENGINE = {"editor"}

#: Keys known to have no identified reader.
KEYS_WITH_NO_READER = {"logicunit", "blend", "hitdist", "decal", "lutemplate"}

# --- per-anim value statistics, used for Info-level context -----------------
ATTACH_ORDER_VIOLATIONS = 129     # 0-after-1: order is meaningless
ATTACH_ZERO_BLOCKS = 700
ATTACH_ONE_BLOCKS = 3168
ATTACH_FILES_TWO_ONE = 529
ATTACH_FILES_THREE_PLUS_ONE = 385
SCRIPT_KEYS_DISTINCT = 12

# coord= inside 1{} blocks (attach_point_atom_c).  records that
# coord is the positional override there; kept for parity with the 
# anchor table. Not currently referenced by a rule.
COORD_IN_ONE_BLOCKS = 1193
