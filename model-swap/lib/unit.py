"""Unit (``.atom``) inspection for the model-swap tool.

Reading is done with the same lossless document Core the atom editor's CLI
uses (``atomcore``), so a value this tool rewrites keeps the file's own
indentation, line endings and encoding.

For the unit LIST a cheap text probe is used instead: the base install ships
3070 atoms inside ``data.kfs`` and only ~500 are combat units, so parsing all
of them would make the scan needlessly slow.  The probe only slices the
``main`` block (brace-balanced) and looks for ``arena_params {``.
"""

from __future__ import annotations

import os
import re

from atomcore.document import AtomDocument

MAIN_RE = re.compile(r"(?m)^[ \t]*main[ \t]*\{")


def _block_body(text, name_re):
    """Text between the header line's '{' and its matching '}', or None."""
    m = name_re.search(text)
    if not m:
        return None
    i = text.find("{", m.start())
    if i < 0:
        return None
    depth = 0
    n = len(text)
    start = i + 1
    while i < n:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i]
        i += 1
    return None


def probe(text):
    """Cheap facts used by the unit list (no tree, no node objects)."""
    main = _block_body(text, MAIN_RE)
    if main is None:
        return None
    facts = {"class": "", "model": "", "models": [], "spawnscale": None,
             "has_arena": bool(re.search(r"(?m)^[ \t]*arena_params[ \t]*\{", text)),
             "has_animations": bool(re.search(r"(?m)^[ \t]*animations[ \t]*\{", text)),
             "has_attachments": bool(re.search(r"(?m)^[ \t]*attachments[ \t]*\{", text)),
             "has_prefetch": bool(re.search(r"(?m)^[ \t]*prefetch[ \t]*[\{=]", text))}
    model_block = None
    lines = main.splitlines()
    for idx, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        if s.startswith("model") and "{" in s:
            model_block = idx
            continue
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip()
        if k == "class":
            facts["class"] = v
        elif k == "model":
            facts["model"] = v
            facts["models"] = [v]
        elif k == "spawnscale":
            facts["spawnscale"] = v
    if model_block is not None:
        for line in lines[model_block + 1:]:
            s = line.strip()
            if s.startswith("}"):
                break
            if "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip()
            if not k.isdigit():
                continue
            facts["models"].append(v)
            if k == "0":
                facts["model"] = v
    return facts


class Unit:
    """One atom file plus the selected-session context."""

    def __init__(self, entry, text, env=None):
        self.entry = entry
        self.text = text
        self.env = env
        self.doc = None
        self.facts = probe(text) or {}

    # ------------------------------------------------------------------ load
    def load(self):
        self.doc = AtomDocument.parse(self.text)
        return self

    @property
    def name(self):
        return self.entry.name

    @property
    def stem(self):
        base = self.entry.name
        return base[:-5] if base.lower().endswith(".atom") else base

    @property
    def origin(self):
        return self.entry.origin

    # --------------------------------------------------------------- blocks
    def main(self):
        return self.doc.top_block("main") if self.doc else None

    def animations(self):
        return self.doc.top_block("animations") if self.doc else None

    def attachments(self):
        return self.doc.top_block("attachments") if self.doc else None

    def prefetch(self):
        return self.doc.top_block("prefetch") if self.doc else None

    def arena(self):
        return self.doc.top_block("arena_params") if self.doc else None

    # ---------------------------------------------------------------- model
    def model_rows(self):
        """[(key, value, form)] -- form is 'scalar' or 'block'."""
        main = self.main()
        if main is None:
            return []
        scal = main.scalar("model")
        if scal is not None:
            return [("", scal.value, "scalar")]
        blk = main.block("model")
        if blk is None:
            return []
        rows = []
        for s in blk.scalars:
            rows.append((s.key, s.value, "block"))
        return rows

    def spawnscale(self):
        main = self.main()
        if main is None:
            return None
        s = main.scalar("spawnscale")
        return s.value if s is not None else None

    # ------------------------------------------------------------ animations
    def animation_rows(self):
        anim = self.animations()
        if anim is None:
            return []
        return [(s.key, s.value) for s in anim.scalars]

    def prefetch_entries(self):
        pf = self.prefetch()
        if pf is None:
            return []
        return [(s.key, s.value) for s in pf.scalars]

    # ----------------------------------------------------------- arena stats
    ARENA_SCALARS = (
        "attack", "defense", "defenseup", "hitpoint", "speed", "initiative",
        "level", "leadership", "cost", "krit", "morale", "movetype",
        "hitback", "hitbackprotect", "race", "attacks", "features",
        "features_label", "features_hints", "posthitmaster", "posthitslave",
    )


# --------------------------------------------------------------- army atoms

def find_army(env, unit, all_army):
    """Locate the adventure-map army atom for a combat unit.

    Evidence: (a) -- 91/93 army atoms pair
    with a combat atom **in the same directory**, and the name is NOT derivable
    from the stem (``army_sylph`` sits next to ``sylph2.atom``; ``army_beholder2``
    next to ``beholder.atom``).  So:

      1. same directory: any ``army_*.atom`` whose ``model=`` matches the unit,
         else the only ``army_*.atom`` there;
      2. otherwise: the session's ``army_atoms/`` index, matched by model
         basename first, then by ``army_<stem>``.

    Returns ``(entry, reason)``; ``entry`` is None when there is none.
    """
    base_dir = os.path.dirname(unit.entry.path) if not unit.entry.is_archive else None
    unit_models = {os.path.basename(m).lower() for m in unit.facts.get("models", []) if m}
    if base_dir and os.path.isdir(base_dir):
        cands = []
        for fn in sorted(os.listdir(base_dir), key=str.lower):
            if fn.lower().startswith("army_") and fn.lower().endswith(".atom"):
                cands.append(os.path.join(base_dir, fn))
        for path in cands:
            info = env.find(os.path.basename(path))
            if info is None:
                continue
            try:
                text = _read_text(env, info)
            except Exception:
                continue
            f = probe(text) or {}
            models = {os.path.basename(m).lower() for m in f.get("models", []) if m}
            if models & unit_models:
                return info, "same directory, model=%s" % (f.get("model") or "?")
        if len(cands) == 1:
            info = env.find(os.path.basename(cands[0]))
            if info is not None:
                return info, "same directory, only army_*.atom"

    by_model = []
    by_name = []
    unit_stem = unit.stem.lower()
    for entry, f in all_army:
        models = {os.path.basename(m).lower() for m in f.get("models", []) if m}
        if models & unit_models:
            by_model.append((entry, f))
        st = entry.name[:-5].lower()
        if st == "army_" + unit_stem or st == unit_stem:
            by_name.append((entry, f))
    if len(by_model) == 1:
        return by_model[0][0], "index, model=%s" % by_model[0][1].get("model", "?")
    if len(by_name) == 1:
        return by_name[0][0], "index, name match"
    return None, "no army atom"


def _read_text(env, entry):
    raw = env.read_entry(entry)
    text, _kind = AtomDocument.decode(raw)
    return text
