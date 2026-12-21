"""Model-swap engine: detection, generation and save planning.

The engine is deliberately UI-free so every step can be exercised headless.
Three stages, matching the tool's three buttons:

    detect()    read the atom + extract every source file it references into a
                temporary folder; produce the full list of things that WOULD be
                written.  Nothing in the game tree is touched.
    generate()  synthesize/normalize the animations in the temporary folder and
                build the new atom text in memory.  Still nothing written to the
                game tree.
    save()      copy the prepared files into
                ``sessions/<session>/mods/<mod_name>/`` and write the atom(s)
                there.  The originals (KFS or loose) are never targets.

Why the mod folder: the engine resolves files by lowercased basename from
``data`` + primary session + session-add (the format notes),
so a session-add loose file under ``mods/`` participates normally, while the
shipped archives stay byte-identical.

Animation semantics come from ``locomotion_normalize``  -- this module only orchestrates it, and never invents a recipe.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile

import locomotion_normalize as LN
from atomcore.document import AtomDocument
from bms_reader import read_bms
from bsa_io import read_bsa

# roles normalize_universal can synthesize from the unit's own clips
GEN_ROLES = ("move", "start", "stop", "rush", "lturn", "rturn",
             "clock", "contra", "clock2", "contra2", "slew")
LOCOMOTION_ROLES = set(GEN_ROLES) | {"idle"}
# role keys the kernel takes as a single path (``roles[key] = path``); everything
# else an atom declares is passed as an "action" list, which the kernel only
# reports on and never rewrites
SINGLE_ROLES = LOCOMOTION_ROLES | {"attack", "death", "respawn"}

_DDS_RE = re.compile(rb"[A-Za-z0-9_\-./\\]{1,120}\.(?:dds|tga)", re.IGNORECASE)


# --------------------------------------------------------------------------
# value helpers
# --------------------------------------------------------------------------

def split_anim(value):
    """``path.bsa/fr:25:50/r:0:14`` -> (path, ['fr:25:50', 'r:0:14'])."""
    parts = value.split("/")
    # a chain value (`/t:...` / `/fwd:...`) has an EMPTY path and keeps every
    # parameter; the first element is the path, whether it is empty or not
    return parts[0], parts[1:]


def join_anim(path, params):
    return path + "".join("/" + p for p in params)


def anim_suffix(value):
    _p, rest = split_anim(value)
    return rest


def _fmt_num(v):
    if v is None:
        return ""
    s = ("%.4f" % float(v)).rstrip("0").rstrip(".")
    return s if s else "0"


def fr_params(value):
    """Return (base, scaled) floats from the ``fr:`` token, or None."""
    for p in anim_suffix(value):
        if p.startswith("fr:"):
            bits = p[3:].split(":")
            try:
                return float(bits[0]), float(bits[1]) if len(bits) > 1 else float(bits[0])
            except (ValueError, IndexError):
                return None
    return None


def set_fr(value, base, scaled):
    params = [p for p in anim_suffix(value) if not p.startswith("fr:")]
    params.insert(0, "fr:%s:%s" % (_fmt_num(base), _fmt_num(scaled)))
    return join_anim(split_anim(value)[0], params)


def r_range(value):
    """``.../r:0:35`` -> ``"0:35"``; no ``/r:`` token -> ``""``.

    ``/r:START:END`` is a frame window inside the clip: two ints, defaults
    start=0 / end=-1 (= every frame), ``end<0`` means ``frame_count-1``
    (``the engine routine`` = atoi).
    """
    for p in anim_suffix(value):
        if p.startswith("r:"):
            return p[2:]
    return ""


_R_RANGE_RE = re.compile(r"^-?\d+:-?\d+$")


def valid_r_range(text):
    """True for ``START:END`` with two integers (an empty window is allowed)."""
    return not text or bool(_R_RANGE_RE.match(text.strip()))


# --------------------------------------------------------------------------
# edit rows
# --------------------------------------------------------------------------

class Row:
    """One editable slot (a model key or an animation role)."""

    def __init__(self, kind, key, current, form="scalar"):
        self.kind = kind          # 'model' | 'anim'
        self.key = key            # model key ('', '0', '1', ...) or role name
        self.current = current
        self.form = form          # model form: 'scalar' | 'block'
        self.mode = "keep"        # 'keep' | 'file' | 'generate'
        self.new_file = ""
        self.new_path = ""        # absolute path when picked from disk (may be outside the game)
        self.note = ""
        self.removed = False
        # ``/r:START:END`` window, WITHOUT the ``r:`` prefix (``"0:35"``).
        # ``None`` = inherit from ``current``; ``""`` = no ``/r:`` at all.
        self.frame_range = None

    @property
    def label(self):
        if self.kind == "model":
            return "model" if self.key == "" else "model/%s" % self.key
        return self.key

    def final_path(self):
        """Basename the atom value should point at (before params)."""
        if self.mode == "file" and self.new_file:
            return os.path.basename(self.new_file)
        if self.mode == "generate":
            return ""            # filled by the engine once the name is known
        return split_anim(self.current)[0]

    def final_value(self, path=None, drop_r=False):
        """The atom value for this slot: ``path`` + the existing params.

        ``/r:START:END`` is a window into *this* clip, so it is dropped whenever
        the clip changes (``drop_r``: swapped or regenerated).  An explicit
        ``frame_range`` always wins -- that is how the user re-cuts a clip.

        Every other parameter keeps its original position; a newly added ``/r:``
        goes right after ``/fr:`` (the order the shipped corpus uses).
        """
        p = path if path is not None else self.final_path()
        rng = self.frame_range
        if rng is None:
            rng = "" if drop_r else r_range(self.current)
        params, placed = [], False
        for tok in anim_suffix(self.current):
            if tok.startswith("r:"):
                if rng:
                    params.append("r:" + rng)
                placed = True              # an existing token is replaced in place
            else:
                params.append(tok)
        if rng and not placed:
            params.insert(1 if params and params[0].startswith("fr:") else 0,
                          "r:" + rng)
        if not any(x.startswith("fr:") for x in params):
            params.insert(0, "fr:25:50")
        return join_anim(p, params)


# --------------------------------------------------------------------------
# plan items
# --------------------------------------------------------------------------

class Item:
    def __init__(self, kind, label, dest, source=None, action="copy", note=""):
        self.kind = kind
        self.label = label
        self.dest = dest
        self.source = source      # FileEntry | None
        self.action = action      # copy | generate | write-atom
        self.note = note
        self.status = "planned"   # planned | ok | skipped | failed
        self.error = ""


# --------------------------------------------------------------------------
# swap job
# --------------------------------------------------------------------------

class SwapJob:
    def __init__(self, env, unit, army, mod_root):
        self.env = env
        self.unit = unit
        self.army = army
        self.mod_root = mod_root

        if self.unit.doc is None:
            self.unit.load()
        if self.army is not None and self.army.doc is None:
            self.army.load()

        self.rows = []
        for key, value, form in unit.model_rows():
            self.rows.append(Row("model", key, value, form))
        for role, value in unit.animation_rows():
            self.rows.append(Row("anim", role, value))

        self.spawnscale = unit.spawnscale()
        self.normalize = False
        self.events = "keep"        # keep | generate
        self.fr_mode = "keep"       # keep | fit
        self.clear_attachments = False
        self.kept_attachment_removals = set()
        self.update_prefetch = True

        self.tmp = None
        self.items = []
        self.warnings = []
        self.errors = []
        self.log = []
        self._old_frames = {}
        self._gen_names = {}
        self._external_dirs = {}    # picked model basename -> source dir (for DDS)
        self._move_kind = None      # 'move' | 'uni' | None
        # set when a NEW v2.2 clip could not get its anim boxes: the run stops
        # instead of writing further files with a zero box
        self._box_abort = False
        self._orig_refs = {}        # atom name -> basenames it shipped with
        self._orig_brace = {}       # atom name -> (open, close) counts at load
        self.generated = False      # True only after a successful generate()
        self.combat_text = None
        self.army_text = None
        self.combat_doc = None
        self.army_doc = None

    # ------------------------------------------------------------- helpers
    def row(self, kind, key):
        for r in self.rows:
            if r.kind == kind and r.key == key:
                return r
        return None

    def anim_rows(self):
        return [r for r in self.rows if r.kind == "anim"]

    def model_rows(self):
        return [r for r in self.rows if r.kind == "model"]

    def say(self, text):
        self.log.append(text)

    def _tmp_name(self, name):
        return os.path.join(self.tmp, os.path.basename(name.replace("\\", "/")))

    # --------------------------------------------------------------- detect
    def detect(self):
        """Extract every source; build the plan.  No game-tree writes."""
        self.errors = []
        self.warnings = []
        self.log = []
        self.items = []
        self._old_frames = {}
        self._gen_names = {}
        self._move_kind = None
        # the combat move the tool rebuilt from a uni clip.  Kept OUT of the row
        # (spec §8): mutating Row.mode/new_file made a second detect() treat the
        # temp-only name as a user source and fail.
        self._move_override = None
        self.generated = False

        if self.tmp and os.path.isdir(self.tmp):
            shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp = tempfile.mkdtemp(prefix="kb_modelswap_")
        self.say("临时目录: %s" % self.tmp)
        self.validate_rows()

        if self.unit.doc is None:
            self.unit.load()
        # a COPY: generate() mutates this one, so a second detect/generate cycle
        # starts from the same base as the first (the user's arena/attachment
        # edits live in unit.doc and are carried over, the generated changes are
        # not accumulated)
        self.combat_doc = AtomDocument.parse(self.unit.doc.serialize())
        self.combat_text = self.combat_doc.serialize()

        if self.army is not None:
            if self.army.doc is None:
                self.army.load()
            self.army_doc = AtomDocument.parse(self.army.doc.serialize())
        else:
            self.army_doc = None

        # reflect the chosen models in the doc copies immediately: the texture
        # scan below reads the model files the atom will actually point at, so a
        # swapped model must not drag its predecessor's DDS into the mod
        self._apply_models(self.combat_doc)
        self._apply_models(self.army_doc)

        self._remember_orig_refs()

        # ---- models
        for row in self.model_rows():
            name = row.new_file if row.mode == "file" and row.new_file else row.current
            if not name:
                continue
            if row.mode == "generate":
                self.say("model/%s: 生成=保留原模型 (%s)" % (row.key, row.current))
            self._extract(name, "model", row.label,
                          path=getattr(row, "new_path", "") if row.mode == "file" else None)

        # ---- animations
        for row in self.anim_rows():
            if row.mode == "generate" and row.key not in GEN_ROLES:
                self.errors.append(
                    "槽位 %s 不能用「生成」：normalize 只合成 %s"
                    % (row.key, "/".join(GEN_ROLES)))
                continue
            if row.mode == "generate":
                # 「生成」 keeps the slot's own clip as material and lets
                # normalize rewrite it; a slot with no clip at all is only
                # filled once generate() runs.
                name = split_anim(row.current)[0]
                if not name:
                    continue
                self._extract(name, "anim", row.key, required=False)
                self._remember_old_frames(row)
                continue
            name = row.new_file if row.mode == "file" and row.new_file else split_anim(row.current)[0]
            if not name:
                continue
            self._extract(name, "anim", row.key, required=(row.mode == "file"),
                          path=getattr(row, "new_path", "") if row.mode == "file" else None)
            # snapshot the ORIGINAL clip length for the optional fr re-fit
            self._remember_old_frames(row)

        # ---- army atom animations (uni borrows the combat move)
        if self.army_doc is not None:
            for role, value in self.army.animation_rows():
                path = split_anim(value)[0]
                if path and role in ("move", "run"):
                    self._extract(path, "anim", "army/%s" % role, required=False)

        # ---- every other clip the army atom references (shipped too)
        if self.army_doc is not None:
            for role, value in self.army.animation_rows():
                path = split_anim(value)[0]
                if path and role not in ("move", "run"):
                    self._add_copy("anim", path, "animation", source=self.env.find(path),
                                   label="army/%s" % role)

        # ---- rig compatibility of a swapped model (newcomer-facing warning)
        self._check_model_rig()

        # ---- textures of every model we will ship
        self._add_texture_items()

        # ---- atom plan rows
        self._add_atom_items()
        self.say("检测完成: %d 项, %d 个警告, %d 个错误"
                 % (len(self.items), len(self.warnings), len(self.errors)))
        return self

    def _check_model_rig(self):
        """Warn when the chosen model's skeleton cannot wear the atom's clips.

        A BMA swap without matching animation is the single most common way a
        newcomer breaks a unit: the clips address bones by index, so a different
        bone count means the mesh deforms into garbage.
        """
        swapped = [r for r in self.model_rows()
                   if r.mode == "file" and r.new_file
                   and os.path.basename(r.new_file.replace("\\", "/")).lower()
                   != os.path.basename((r.current or "").replace("\\", "/")).lower()]
        if not swapped:
            return
        clip_bones = None
        row = self.row("anim", "move") or self.row("anim", "idlemain")
        if row is not None:
            # the FINAL clip: a swapped move/animation brings its own bone count
            name = row.new_file if row.mode == "file" and row.new_file \
                else split_anim(row.current)[0]
            p = self._tmp_name(name) if name else None
            if p and os.path.isfile(p):
                try:
                    clip_bones = read_bsa(p)[0]["bone_count"]
                except Exception:                          # noqa: BLE001
                    clip_bones = None
        for r in swapped:
            new_bones = self._rig_bones(r.new_file)
            old_bones = self._rig_bones(r.current) if r.current else None
            if new_bones is None:
                self.warnings.append("模型 %s 读不出骨骼信息，无法检查是否与动画匹配"
                                     % r.new_file)
                continue
            ref = clip_bones if clip_bones is not None else old_bones
            if ref is not None and new_bones != ref:
                self.warnings.append(
                    "模型 %s 有 %d 根骨骼，而动画有 %d 根：骨架不同，"
                    "换完后动画会变形。请同时换一套该骨架的动画，"
                    "或确认这是有意为之。" % (r.new_file, new_bones, ref))
            elif ref is None and not self.normalize:
                # no reference bone count to compare against: the clips will keep
                # addressing the OLD skeleton until normalize regenerates them
                self.warnings.append(
                    "换了模型但没勾 normalize：原动画仍按旧骨架，"
                    "通常需要在勾选 normalize 后重新生成。")

    def _rig_bones(self, name):
        path = self._tmp_name(name) if name else None
        if path and os.path.isfile(path):
            try:
                return len(read_bms(path)["skeleton"])
            except Exception:                              # noqa: BLE001
                return None
        entry = self.env.find(name)
        if entry is None:
            return None
        try:
            with open(path, "wb") as fh:
                fh.write(self.env.read_entry(entry))
        except Exception:                                  # noqa: BLE001
            return None
        try:
            return len(read_bms(path)["skeleton"])
        except Exception:                                  # noqa: BLE001
            return None

    def _find_external_texture(self, model_name, dds_name):
        """Locate a DDS next to a picked external model (spec §4).

        homm5-style deliveries put `.bma` in `.../models/` and DDS in the sibling
        `.../texture/`; other tools keep both in one folder.  Matching is
        case-insensitive because the repo's two toolchains use both casings.
        """
        root = self._external_dirs.get(os.path.basename(model_name).lower())
        if not root:
            return None
        parent = os.path.dirname(root)
        dirs = [root, os.path.join(parent, "texture"),
                os.path.join(parent, "textures")]
        low = dds_name.lower()
        for d in dirs:
            if not os.path.isdir(d):
                continue
            try:
                for f in os.listdir(d):
                    if f.lower() == low:
                        return os.path.join(d, f)
            except OSError:                                 # noqa: BLE001
                pass
        return None

    def _add_texture_items(self):
        for base in self._model_entries():
            try:
                raw = self._read_model_bytes(base)
            except Exception:                              # noqa: BLE001
                continue
            for name in sorted({m.decode("latin-1").replace("\\", "/").rsplit("/", 1)[-1]
                                for m in _DDS_RE.findall(raw)}):
                # a picked external DDS always wins over a same-named game file
                picked = self._find_external_texture(base, name)
                if picked is None and self.env.find(name) is None:
                    self.warnings.append("模型引用的贴图未找到: %s" % name)
                    continue
                self._extract(name, "dds", "贴图 " + name, required=False,
                              subdir="textures", path=picked)

    def _model_entries(self):
        """Basenames of every model the atoms will reference (final names only)."""
        names = []
        for row in self.model_rows():
            name = row.current if row.mode == "generate" else (
                row.new_file if row.mode == "file" and row.new_file else row.current)
            if name:
                names.append(name)
        for doc in (self.combat_doc, self.army_doc):
            names.extend(self._doc_model_names(doc))
        out, seen = [], set()
        for name in names:
            base = os.path.basename(str(name).replace("\\", "/"))
            if not base or base.lower() in seen:
                continue
            if (self.env.find(base) is None
                    and not (self.tmp and os.path.isfile(self._tmp_name(base)))):
                continue
            seen.add(base.lower())
            out.append(base)
        return out

    def _read_model_bytes(self, base):
        path = self._tmp_name(base) if self.tmp else None
        if path and os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read()
        entry = self.env.find(base)
        return (self.env.read_entry(entry) or b"") if entry is not None else b""

    def _ensure_rows_extracted(self):
        """Re-extract sources for rows the user changed after 检测 (no-op when the
        temp copy is already there)."""
        for row in self.model_rows():
            if row.mode == "file" and row.new_file:
                self._extract(row.new_file, "model", row.label,
                              path=getattr(row, "new_path", ""))
        for row in self.anim_rows():
            if row.mode == "file" and row.new_file and row.key:
                self._extract(row.new_file, "anim", row.key,
                              path=getattr(row, "new_path", ""))

    def _extract(self, name, kind, label, required=True, subdir=None, path=None):
        """Materialise ``name`` in the temp dir.

        ``path`` is the absolute source when the user picked a file from disk
        that is **not** in the game tree (the file picker is not limited to the
        installed archives); such a file is copied in as an external source and
        is still never written back anywhere outside the mod folder.

        A picked file always wins over a same-named game file: otherwise a user
        who swaps in their own ``my_unit.bma`` while the game ships one with that
        name would silently get the game copy.
        """
        entry = self.env.find(name)
        picked = path if (path and os.path.isfile(path)) else None
        if entry is None and picked is None:
            msg = "%s: 找不到文件 %s" % (label, name)
            (self.errors if required else self.warnings).append(msg)
            it = Item(kind, label, "", None, "copy", "源文件缺失")
            it.status = "failed"
            it.error = msg
            self.items.append(it)
            return None
        dest = self._tmp_name(name)
        if picked is not None:
            shutil.copyfile(picked, dest)
        elif not os.path.isfile(dest):
            with open(dest, "wb") as fh:
                fh.write(self.env.read_entry(entry))
        it = self._add_copy(kind, name,
                            subdir or ("models" if kind == "model" else "animation"),
                            source=entry, label=label, action="copy")
        if picked is not None and it is not None:
            if kind == "model":
                # remember where this model was picked from: its DDS may sit in
                # the same dir or a sibling texture/ dir (spec §4)
                self._external_dirs[os.path.basename(name).lower()] = os.path.dirname(picked)
            if entry is None:
                it.note = "外部文件: %s" % picked
            else:
                it.note = "取自: %s（覆盖游戏同名文件）" % picked
        return entry

    def _remember_old_frames(self, row):
        cur = split_anim(row.current)[0]
        if not cur:
            return
        entry = self.env.find(cur)
        if entry is None:
            return
        odir = os.path.join(self.tmp, "_orig")
        os.makedirs(odir, exist_ok=True)
        dest = os.path.join(odir, os.path.basename(cur.replace("\\", "/")))
        if not os.path.isfile(dest):
            with open(dest, "wb") as fh:
                fh.write(self.env.read_entry(entry))
        nf = _frame_count(dest)
        if nf:
            self._old_frames[row.key] = nf

    def _add_copy(self, kind, name, subdir, source=None, label=None, action=None):
        """Plan one shipped file.

        ``action`` forces the item kind: ``copy`` for an extracted source
        (including one the user picked from outside the game), ``generate`` for a
        temp product the kernel wrote.  When omitted it is inferred.
        """
        base = os.path.basename(str(name).replace("\\", "/"))
        dest = os.path.join(self.mod_root, subdir, base)
        for it in self.items:
            if os.path.normcase(it.dest) == os.path.normcase(dest):
                return it
        entry = source if source is not None else self.env.find(base)
        if entry is not None:
            it = Item(kind, label or base, dest, entry, action or "copy")
        elif self.tmp and os.path.isfile(self._tmp_name(base)):
            it = Item(kind, label or base, dest, None, action or "generate")
        else:
            it = Item(kind, label or base, dest, None, "copy", "源文件缺失")
            it.status = "failed"
            it.error = "找不到 %s" % base
        self.items.append(it)
        return it

    def _add_atom_items(self):
        base = self.unit.entry.name
        dest = os.path.join(self.mod_root, "atoms", base)
        self.items.append(Item("atom", base, dest, None, "write-atom",
                               "原子文件（写 mod，不覆盖 kfs/loose）"))
        if self.army is not None:
            abase = self.army.entry.name
            adest = os.path.join(self.mod_root, "atoms", "army_atoms", abase)
            self.items.append(Item("atom", abase, adest, None, "write-atom",
                                   "army atom（随战斗 atom 一起写）"))

    # ------------------------------------------------------------- generate
    def generate(self):
        """Run the normalize kernel on the temp copies and build atom text."""
        if self.tmp is None:
            raise RuntimeError("detect() must run first")
        self.errors = []
        self.log = []
        self._gen_names = {}
        self._move_kind = None
        self._move_override = None
        # a previous run's box refusal must not abort this one
        self._box_abort = False
        self.generated = False
        self.combat_text = None
        self.army_text = None
        if not self.validate_rows():
            self.say("生成中止：仍有错误，未修改 atom")
            return self
        # the user may have changed rows after 检测: make sure every source the
        # current rows point at is materialised in the temp dir (idempotent)
        self._ensure_rows_extracted()

        # ---- 0. predicted names for generated slots (before any atom edit)
        move_row = self.row("anim", "move")
        self._apply_models(self.combat_doc)
        self._prepare_generated_names()

        # ---- 1. combat atom edits (in memory)
        self._apply_atom_edits(self.combat_doc, self.unit, army=False)
        # write the temp atom first: the kernel resolves roles relative to it
        self._write_tmp_atom(self.combat_doc, self.unit.entry.name)

        # ---- 2. detect move flavour (move vs move_uni)
        self._move_kind = self._classify_move()
        if self._move_kind == "uni":
            if self.normalize:
                self._backfill_move_from_uni()
            elif move_row is not None and move_row.mode == "file":
                # Synthesizing is exactly what 「勾选 normalize」 means, so a
                # uni clip in the combat slot is reported rather than silently
                # rebuilt (a combat `move` that holds position makes the unit
                # walk in place --  ).
                self.errors.append(
                    "move 槽位选的 %s 没有位移（是大地图用的 move_uni）。"
                    "战斗 atom 需要会走一步的战斗 move：请勾选 normalize，"
                    "让工具按源帧反推；或换一个战斗用的 move 文件。"
                    % os.path.basename(move_row.new_file or move_row.current))
                self.say("生成中止：move 是 move_uni，未勾选 normalize，未修改 atom")
                return self

        # ---- 3. normalize the locomotion family
        report = self._run_normalize()
        if report is not None:
            self._rewire_synth(report)
        if self._box_abort:
            # a new v2.2 clip could not get its anim boxes: writing further
            # clips would only produce more zero boxes
            self.say("生成中止：v2.2 动画包围盒无法生成（见错误），后续步骤未执行")
            return self

        # ---- 4. adventure-map move_uni
        # Only synthesized when the caller asked for synthesis (normalize) or
        # when the combat `move` was actually replaced -- otherwise the army
        # side must stay exactly as shipped (requirement 3: normalize is
        # optional and nothing is invented without it).  Without an army atom
        # there is nothing that would reference the clip, so none is emitted.
        touched_move = move_row is not None and (move_row.mode != "keep"
                                                 or move_row.key in self._removed_anim_roles())
        uni_name = None
        if self.army_doc is not None and (self.normalize or touched_move):
            uni_name = self._emit_uni()

        # ---- 5. fr (optional)
        if self.fr_mode == "fit":
            self._fit_fr()

        # ---- 6. events (optional) -- rewritten on the temp atom by the kernel
        if self.events == "generate":
            newdoc = self._apply_events(self.combat_doc, self.unit.entry.name,
                                        _first_value(self.combat_doc, "model"))
            if newdoc is not None:
                self.combat_doc = newdoc
        # prefetch pins must match the FINAL animations (spec §7): normalize may
        # have rewired roles to `_synth_` clips and the move may have been
        # backfilled under a new name, both AFTER _apply_atom_edits ran
        if self.update_prefetch:
            _update_prefetch(self.combat_doc, self._prefetch_names_from_doc(self.combat_doc))
        self.combat_text = self.combat_doc.serialize()

        # ---- 7. army atom
        if self.army_doc is not None:
            self._apply_atom_edits(self.army_doc, self.army, army=True,
                                   uni_name=uni_name)
            self.army_text = self.army_doc.serialize()
            if self.events == "generate":
                newdoc = self._apply_events(self.army_doc, self.army.entry.name,
                                            _first_value(self.army_doc, "model"),
                                            army=True)
                if newdoc is not None:
                    self.army_doc = newdoc
                self.army_text = self.army_doc.serialize()

        self._refresh_plan_after_generation(report, uni_name)
        self.errors.extend(self.verify_references())
        self.generated = self.combat_text is not None and not self.errors
        self.say("生成完成: %d 项" % len(self.items))
        return self

    def validate_rows(self):
        """Refuse to build anything from a row whose source is missing."""
        ok = True
        for row in self.rows:
            if row.kind == "model":
                if (row.mode == "file" and row.new_file
                        and self.env.find(row.new_file) is None
                        and not _is_external(row)):
                    self.errors.append("model %s: 找不到 %s" % (row.key, row.new_file))
                    ok = False
                continue
            if getattr(row, "removed", False):
                continue
            if row.frame_range is not None and not valid_r_range(row.frame_range):
                self.errors.append("槽位 %s 的帧区间不合法: %r（要 START:END，两个整数）"
                                   % (row.key, row.frame_range))
                ok = False
            if row.mode == "generate":
                if not self.normalize:
                    self.errors.append("槽位 %s 标了「生成」，但没有勾选 normalize" % row.key)
                    ok = False
                elif row.key not in GEN_ROLES:
                    self.errors.append("槽位 %s 不能用「生成」（支持: %s）"
                                       % (row.key, "/".join(GEN_ROLES)))
                    ok = False
            elif row.mode == "file":
                if not row.new_file:
                    self.errors.append("槽位 %s 选了「选文件」但没填文件" % row.key)
                    ok = False
                elif self.env.find(row.new_file) is None and not _is_external(row):
                    self.errors.append("槽位 %s: 找不到 %s" % (row.key, row.new_file))
                    ok = False
        return ok

    def _prepare_generated_names(self):
        """Decide the basename each 「生成」 slot will end up pointing at.

        「生成」 means *the tool produces this clip*, so:

        * the slot already has a clip -> that clip is the material, and the
          normalize kernel rewrites it in place (same basename), unless it has
          to synthesize a separate one -- ``_rewire_synth`` follows that;
        * the slot has no clip (a slot the user just added) -> a synthesized
          name is predicted here so the atom can be wired before normalize runs.
        """
        prefix = _sanitize_stem(_first_value(self.combat_doc, "model"))
        for row in self.anim_rows():
            if row.mode != "generate" or not row.key:
                continue
            cur = split_anim(row.current)[0]
            if cur:
                self._gen_names.setdefault(row.key,
                                           os.path.basename(cur.replace("\\", "/")))
            else:
                self._gen_names.setdefault(
                    row.key,
                    self._unique_name("%s_synth_%s.bsa" % (prefix, row.key)))

    # ------------------------------------------------------- name collisions
    def _used_names(self):
        """Basenames the **combat** atom references (the army side is rewritten).

        An army reference is deliberately NOT a collision: rewriting
        ``army ... = <rig>_move_uni.bsa`` is the whole point of emitting that
        clip, so replacing the archived copy in the mod folder is correct.
        Colliding with another *combat* slot, in contrast, would silently
        replace a clip that slot still needs.
        """
        names = set()
        for row in self.rows:
            for value in (row.current, row.new_file):
                if not value:
                    continue
                p = split_anim(value)[0] if row.kind == "anim" else value
                p = os.path.basename(p.replace("\\", "/"))
                if p:
                    names.add(p.lower())
        for n in self._gen_names.values():
            if n:
                names.add(os.path.basename(n).lower())
        return names

    def _unique_name(self, name):
        """Avoid overwriting a clip another slot still points at.

        A combat unit may already carry ``<rig>_move_uni.bsa`` *as its combat
        ``move``* (measured travel, so the name lies -- ``berserk2.atom``), in
        which case emitting the map variant under the same basename would
        replace the combat clip in the mod folder.
        """
        used = self._used_names()
        base = os.path.basename(name)
        stem, ext = os.path.splitext(base)
        cand, n = base, 0
        while cand.lower() in used:
            n += 1
            cand = "%s_swap%s%s" % (stem, "" if n == 1 else str(n), ext)
        return cand

    # --------------------------------------------------------------- edits
    def _apply_models(self, doc):
        if doc is None:
            return
        for row in self.model_rows():
            if row.mode == "file" and row.new_file:
                self._set_model_value(doc, row)

    def _set_model_value(self, doc, row):
        """Write the model using the TARGET atom's own form.

        The army atom does not always use the same shape as the combat atom
        (29 of 317 pairs in ``red_sands``: combat ``model { 0 1 }``, army
        ``model=``).  Following the source row's form used to append a second
        ``model { ... }`` block beside the existing ``model=`` -- and the brace
        delta stays the same, so ``verify_atoms`` cannot see it (spec §4).
        """
        main = doc.top_block("main")
        if main is None:
            return
        scalar = main.scalar("model")
        if scalar is not None:
            # one mesh, no slots: only the primary slot has a place here
            if row.key in ("", "0"):
                scalar.value = row.new_file
                scalar.commit()
            return
        blk = main.block("model")
        if blk is None:
            main.add_scalar("model", row.new_file)
            return
        s = blk.scalar(row.key or "0")
        if s is not None:
            s.value = row.new_file
            s.commit()
        # a slot the target does not have is NOT added (spec §4)

    def _remove_anim(self, doc, role):
        anim = doc.top_block("animations")
        if anim is None:
            return
        for s in list(anim.scalars_of(role)):
            anim.remove_scalar(s)

    def _set_anim(self, doc, role, value, create=True):
        anim = doc.top_block("animations")
        if anim is None:
            if not create:
                return
            # a unit with no `animations` block at all: append one at the end
            anim = _make_top_block(doc, "animations")
        s = anim.scalar(role)
        if s is not None:
            s.value = value
            s.commit()
        else:
            anim.add_scalar(role, value)

    def _apply_atom_edits(self, doc, unit, army, uni_name=None):
        # models
        for row in self.model_rows():
            if row.mode == "file" and row.new_file:
                self._set_model_value(doc, row)
            elif row.mode == "generate":
                pass                              # keep current value
        # spawnscale
        if self.spawnscale is not None:
            main = doc.top_block("main")
            if main is not None:
                s = main.scalar("spawnscale")
                if s is not None:
                    s.value = str(self.spawnscale)
                    s.commit()
                else:
                    main.add_scalar("spawnscale", str(self.spawnscale))

        if not army:
            # animations
            for row in self.anim_rows():
                if row.key in self._removed_anim_roles():
                    self._remove_anim(doc, row.key)
                    continue
                if row.mode == "generate":
                    name = self._gen_names.get(row.key)
                    if not name:
                        self.errors.append("槽位 %s 标记为生成，但没有可用的合成结果"
                                           "（是否忘了勾选 normalize？）" % row.key)
                        continue
                    self._set_anim(doc, row.key, row.final_value(name, drop_r=True))
                elif row.mode == "file" and row.new_file:
                    # the old /r: window belongs to the OLD clip
                    self._set_anim(doc, row.key, row.final_value(drop_r=True))
                elif row.frame_range is not None and row.frame_range != r_range(row.current):
                    # keep the clip, only re-cut the window
                    self._set_anim(doc, row.key, row.final_value())
            # added rows are already part of self.rows

            # attachments
            att = doc.top_block("attachments")
            if att is not None:
                if self.clear_attachments:
                    _clear_attachments(att)
                elif self.kept_attachment_removals:
                    _remove_attachment_entries(att, self.kept_attachment_removals)

            # prefetch
            if self.update_prefetch:
                _update_prefetch(doc, self._prefetch_names_from_doc(doc))
        else:
            # army: mirror models + roles that exist on both sides
            combat_roles = {r.key: r for r in self.anim_rows()}
            for role, _value in self.army.animation_rows():
                if role == "move" or role == "run":
                    if uni_name:
                        self._set_anim(doc, role, _mirror_like(doc, role, uni_name))
                    continue
                crow = combat_roles.get(role)
                if crow is None:
                    continue
                if crow.mode == "file" and crow.new_file:
                    self._set_anim(doc, role, _mirror_like(doc, role, crow.new_file))
                elif crow.mode == "generate" and self._gen_names.get(role):
                    self._set_anim(doc, role,
                                   _mirror_like(doc, role, self._gen_names[role]))
            if self.update_prefetch:
                _update_prefetch(doc, self._prefetch_names_from_doc(doc))

    def _removed_anim_roles(self):
        return {r.key for r in self.anim_rows() if getattr(r, "removed", False)}

    def _prefetch_names_from_doc(self, doc):
        """Animation basenames exactly as they now stand in ``doc``.

        The mesh is deliberately not added: stock atoms only pin a `.bma` when a
        second-variant mesh is referenced (`/m:1`), and the primary
        mesh is already loaded before the prefetch runs (an assembly address) -- an
        extra pin would just be RAM (failure mode F6).
        """
        names = []
        anim = doc.top_block("animations")
        if anim is not None:
            for sc in anim.scalars:
                p = split_anim(sc.value)[0]
                if p:
                    names.append(p)
        out = []
        for n in names:
            n = os.path.basename(n.replace("\\", "/"))
            if n and n.lower() not in [x.lower() for x in out]:
                out.append(n)
        return out

    # ------------------------------------------------------------ normalize
    def _classify_move(self):
        """'uni' when the selected/kept combat move has ~zero world travel."""
        row = self.row("anim", "move")
        if row is None:
            return None
        name = row.new_file if row.mode == "file" and row.new_file else split_anim(row.current)[0]
        if not name:
            # a brand-new slot: the clip is synthesized to the combat contract
            return "move"
        path = self._tmp_name(name)
        if not os.path.isfile(path):
            return None
        span, _mean = LN._uni_world_span(path)
        if span is None:
            return None
        kind = "uni" if span < 0.05 else "move"
        self.say("move 识别: %s -> %s (world span %.4f)"
                 % (os.path.basename(path), kind, span))
        return kind

    def _run_normalize(self):
        if not self.normalize:
            return None
        self._prepare_generated_names()
        prefix = _sanitize_stem(_first_value(self.combat_doc, "model"))

        roles = {}
        for row in self.anim_rows():
            if getattr(row, "removed", False):
                continue
            if row.key == "move" and self._move_override:
                pname = self._move_override       # rebuilt from a uni clip
            elif row.mode == "generate":
                pname = self._gen_names.get(row.key)
            elif row.mode == "file" and row.new_file:
                pname = os.path.basename(row.new_file)
            else:
                pname = split_anim(row.current)[0]
            if not pname:
                continue                      # `/t:` / `/fwd:` chain: no file of its own
            path = self._tmp_name(pname)
            if row.key == "move":
                roles["move"] = [path]
            elif row.key in SINGLE_ROLES:
                roles[row.key] = path
            else:
                # every other declared clip is an action-family member: the
                # kernel never rewrites them, it only reports absent files
                roles.setdefault("action", []).append(path)

        if not roles.get("move"):
            self.warnings.append("没有 move 槽位：normalize 无法执行")
            return None

        model_path = self._tmp_name(_first_value(self.combat_doc, "model"))
        if not os.path.isfile(model_path):
            model_path = None

        try:
            s = float(self.spawnscale) if self.spawnscale else 1.0
            LN.set_spawnscale(s)
            self.say("normalize spawnscale = %s (stride %.4f)" % (s, LN.STRIDE))
        except SystemExit as ex:
            self.errors.append("spawnscale 不可用: %s" % ex)
            return None
        except (TypeError, ValueError) as ex:
            self.errors.append("spawnscale 不是数字: %s" % ex)
            return None
        try:
            rep = LN.normalize_universal(roles, synth_prefix=prefix, fix=True,
                                         model=model_path)
        except LN.AnimBoxError as ex:
            self.errors.append("动画包围盒无法生成，已中止: %s" % ex)
            self._box_abort = True
            return None
        except SystemExit as ex:
            self.errors.append("normalize 拒绝: %s" % ex)
            return None
        except Exception as ex:                            # noqa: BLE001
            self.errors.append("normalize 失败: %s" % ex)
            return None
        if rep.get("error"):
            # normalize_universal CAUGHT the AnimBoxError itself (it sets
            # rep["error"]/rep["ok"]=False and stops writing), so the except
            # clause above never fires.  A refused write has to stop the run
            # here too: steps 4-7 would otherwise rewrite the atom and emit
            # clips for a family that is only half written.
            self.errors.append("动画包围盒无法生成，已中止: %s" % rep["error"])
            self._box_abort = True
            return None
        for w in rep.get("warnings", []):
            self.warnings.append("normalize: " + w)
        for name, ok, detail in rep.get("gates", []):
            if not ok:
                self.warnings.append("门控未过: %s %s" % (name, detail))
        for g in rep.get("generated", []):
            self.say("生成剪辑: %s" % g)
        self.say("normalize: %d 个文件被重写" % len(rep.get("normalized", [])))
        return rep

    def _move_target_name(self):
        row = self.row("anim", "move")
        if row is None:
            return None
        if self._move_override:
            # the combat move rebuilt from a uni clip (never stored on the row)
            return self._move_override
        if row.mode == "generate":
            return self._gen_names.get("move")
        if row.mode == "file" and row.new_file:
            return os.path.basename(row.new_file)
        return split_anim(row.current)[0]

    def _rewire_synth(self, report):
        """Point roles at the clips the kernel had to synthesize for them.

        ``normalize_universal`` refuses to let two roles rewrite one file
        (``<role>: <file> already claimed by <other>; synthesizing a separate
        clip instead (REWIRE the atom role)``) and writes
        ``<prefix>_synth_<role>.bsa`` beside the others -- wiring is the
        caller's job (the kernel never edits atoms), so it is done here.
        """
        pat = re.compile(r"_synth_([A-Za-z0-9_]+)\.bsa$", re.IGNORECASE)
        for name in report.get("generated", []):
            base = os.path.basename(str(name))
            m = pat.search(base)
            if not m:
                continue
            role = m.group(1)
            if role not in GEN_ROLES or not os.path.isfile(self._tmp_name(base)):
                continue
            row = self.row("anim", role)
            if row is None or getattr(row, "removed", False):
                continue
            if row.mode == "file":
                continue                 # an explicit file choice wins
            if row.mode == "generate" and self._gen_names.get(role) == base:
                continue                 # already predicted and wired
            self._gen_names[role] = base
            # a rewired role points at a DIFFERENT clip: its /r: window is gone
            self._set_anim(self.combat_doc, role, row.final_value(base, drop_r=True))
            row.note = "改用合成剪辑 %s" % base
            self.say("角色 %s 改用合成剪辑 %s" % (role, base))

    def _backfill_move_from_uni(self):
        """The selected clip is a ``_move_uni``: rebuild the combat ``move``.

        Note: the map variant carries no net
        travel, so wiring it under the combat ``move`` makes the unit walk in
        place.  ``gen_move_from_uni`` treats the uni as BODY MATERIAL and writes
        the combat root contract, keeping the body untouched.
        """
        name = self._move_target_name()
        if not name:
            return
        src = self._tmp_name(name)
        if not os.path.isfile(src):
            return
        hdr, frames = read_bsa(src)
        try:
            out, _net = LN.gen_move_from_uni(frames)
        except Exception as ex:                            # noqa: BLE001
            self.errors.append("从 uni 反推 move 失败: %s" % ex)
            return
        row = self.row("anim", "move")
        dest_name = re.sub(r"_uni(?=\.bsa$)", "", os.path.basename(name),
                           flags=re.IGNORECASE)
        if dest_name == os.path.basename(name):
            dest_name = "%s_move.bsa" % _sanitize_stem(
                _first_value(self.combat_doc, "model"))
        dest_name = self._unique_name(dest_name)
        dest = self._tmp_name(dest_name)
        # a brand-new clip: box authoring is OFF by default (2026-12-13 user
        # ruling), so a NEW clip is written as v2.0 and the engine falls back to
        # the model's static box.  model-swap exposes no box option; passing
        # False explicitly makes that independent of per-run module state.
        _model = self._tmp_name(_first_value(self.combat_doc, "model") or "")
        LN._write_with_trail(dest, hdr, [tuple(fr) for fr in out],
                             model=_model if os.path.isfile(_model) else None,
                             gen_boxes=False)
        self._move_override = dest_name
        # a brand-new clip: the old /r: window does not apply
        self._set_anim(self.combat_doc, "move", row.final_value(dest_name, drop_r=True))
        self._gen_names["move"] = dest_name
        self.say("move 识别为 uni：已生成战斗 move %s" % dest_name)

    def _emit_uni(self):
        """Emit the drift-free adventure-map variant from the combat move."""
        if self._move_kind == "uni" and "move" not in self._gen_names:
            # no backfill happened (source missing) -- ship the uni as-is
            return self._move_target_name()
        name = self._move_target_name()
        if not name:
            return None
        src = self._tmp_name(name)
        if not os.path.isfile(src):
            return None
        hdr, frames = read_bsa(src)
        w = None
        # the army's own map clip is the position to keep; it lives
        # in `animations`, NOT in `main` -- reading `main` silently degraded to
        # the combat move's first frame (alchemist: 0.1324 -> 0.9000)
        cur = _anim_value(self.army_doc, "move")
        if cur:
            _span, mean = LN._uni_world_span(self._tmp_name(split_anim(cur)[0]))
            if mean is not None:
                w = mean
        if w is None and frames and len(frames[0]) > LN.WALK_BONE:
            # no army reference (or unmeasurable): pin the map clip to the
            # position the combat move starts from, so the unit neither sinks
            # nor floats (``normalize_family`` does the same with ``s0``).
            w = LN._world_z(frames[0])
        if w is None:
            # No army reference AND no usable combat frame: writing 0 would sink
            # the unit into the ground ("绝不写 0"), so emit nothing and
            # leave the army atom pointing at its own clip.
            self.warnings.append("army move_uni: 量不到位移基准（army 剪辑与战斗 move 都不可用），"
                                 "跳过合成，大地图侧保持原样")
            self.say("army move_uni: 跳过（无可用 world(z) 基准）")
            return None
        uni_name = self._unique_name("%s_move_uni.bsa" % _sanitize_stem(
            _first_value(self.combat_doc, "model")))
        _model = self._tmp_name(_first_value(self.combat_doc, "model") or "")
        # new clip -> v2.0 (box authoring is off), same as the move rebuild
        LN._write_with_trail(self._tmp_name(uni_name), hdr,
                             [tuple(fr) for fr in LN.gen_move_uni(frames, w)],
                             model=_model if os.path.isfile(_model) else None,
                             gen_boxes=False)
        self._gen_names["__uni"] = uni_name
        self.say("army move_uni: %s (world offset %.4f)" % (uni_name, w))
        return uni_name

    def _fit_fr(self):
        """Preserve playback duration by rescaling the speed pair.

        ``fr:BASE:SCALED`` is playback *speed* (frames per tick), not a frame
        range ( ``the engine routine``).  Keeping the same
        on-screen duration across a swap therefore needs

            speed_new = speed_old * frame_count_new / frame_count_old

        with both members of the pair scaled alike.  If either frame count or
        the old ``fr`` is unavailable the value is left alone.

        The *new* name is read back from the atom, because normalize may have
        rewired the role to a synthesized clip.
        """
        final = dict(self._doc_anim_names(self.combat_doc))
        for row in self.anim_rows():
            pair = fr_params(row.current)
            old_n = self._old_frames.get(row.key)
            if pair is None or not old_n:
                continue
            new_name = final.get(row.key)
            if not new_name:
                continue                      # chain (`/t:`, `/fwd:`)
            new_n = _frame_count(self._tmp_name(new_name))
            if not new_n:
                continue
            factor = float(new_n) / float(old_n)
            base = pair[0] * factor
            scaled = pair[1] * factor
            value = set_fr(row.final_value(new_name,
                                          drop_r=row.mode in ("file", "generate")),
                           base, scaled)
            self._set_anim(self.combat_doc, row.key, value)
            row.note = "fr %s->%s (帧 %d->%d)" % (
                _fmt_num(pair[0]), _fmt_num(base), old_n, new_n)

    # --------------------------------------------------------------- events
    def _apply_events(self, doc, atom_name, model_value, army=False):
        """Rewrite the ``@`` blocks through the kernel's own atom writer.

        ``normalize_atom_events(fix=True)`` is the only verified atom-write path
        in the toolset: it backs up, writes and reads back.  The rewrite is done
        on the TEMP atom (never on a game file), and the result is re-parsed here
        so the in-memory document matches what will be shipped.  Re-implementing
        the edit against our document was wrong twice over: with ``fix=False``
        the report carries no ``rewritten`` plan at all, and the blocks are keyed
        by role (``attack``) while the node is named ``@attack``.
        """
        tmp_atom = self._write_tmp_atom(doc, atom_name)
        model_path = self._tmp_name(model_value) if model_value else None
        try:
            rep = LN.normalize_atom_events(
                tmp_atom, fix=True, gen_events=True,
                model_bma=model_path if model_path and os.path.isfile(model_path) else None)
        except Exception as ex:                            # noqa: BLE001
            self.warnings.append("事件帧计算失败: %s" % ex)
            return None
        for blk, old, new in rep.get("rewritten", []):
            self.say("事件帧 @%s %.1f -> %.1f" % (blk, old, new))
        for blk, frame in rep.get("created", []):
            self.say("事件帧 @%s 新建 %.1f?x" % (blk, frame))
        for blk, reason in rep.get("skipped", []):
            if not army:
                self.warnings.append("事件帧 @%s 跳过: %s" % (blk, reason))
        for name, ok, detail in rep.get("gates", []):
            if not ok:
                self.warnings.append("事件帧门控未过: %s %s" % (name, detail))
        if rep.get("error"):
            # the kernel restores the atom from its .bak and clears the plan when
            # its read-back check fails -- report it instead of "nothing changed"
            self.warnings.append("事件帧写回校验失败（atom 已回滚）: %s" % rep["error"])
            return None
        if rep.get("wrote_edits") or rep.get("wrote_created"):
            try:
                return self._reparse_keeping_style(tmp_atom, doc)
            except Exception as ex:                        # noqa: BLE001
                self.warnings.append("事件帧改写后重新解析失败: %s" % ex)
                return None
        return None

    @staticmethod
    def _reparse_keeping_style(path, template):
        """Re-read a kernel-written atom, restoring the template's line endings.

        ``normalize_atom_events`` joins its lines with ``\\n``; the shipped atoms
        are mostly CRLF, so the text is re-terminated to the template's own style
        instead of silently converting the whole file.
        """
        doc = AtomDocument.parse_file(path)
        nl = template.newline or "\n"
        text = doc.serialize()
        if nl != "\n":
            text = text.replace("\r\n", "\n").replace("\n", nl)
        out = AtomDocument.parse(text)
        out.source_encoding = template.source_encoding
        return out

    # ---------------------------------------------------------- temp helpers
    def _write_tmp_atom(self, doc, atom_name):
        path = os.path.join(self.tmp, os.path.basename(atom_name))
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(doc.serialize())
        return path

    def _refresh_plan_after_generation(self, report, uni_name):
        """Rebuild the ship list from the atoms' FINAL references.

        The atom text is the only source of truth after generation: the kernel
        rewires roles to synthesized clips (``clock2`` -> ``X_synth_clock2.bsa``)
        and a backfilled combat ``move`` lives under a new name, so a plan built
        from the UI rows would ship files nothing references and omit files the
        atom does reference.
        """
        self.items = []
        for doc in (self.combat_doc, self.army_doc):
            if doc is None:
                continue
            for name in self._doc_model_names(doc):
                self._add_ref("model", name, "models", os.path.basename(name))
        for doc in (self.combat_doc, self.army_doc):
            if doc is None:
                continue
            for role, name in self._doc_anim_names(doc):
                self._add_ref("anim", name, "animation", role)
        self._add_texture_items()
        self._add_atom_items()
        for it in self.items:
            if it.action == "generate":
                self.say("待生成文件: %s" % it.label)

    # ----------------------------------------------------- final doc readers
    def _external_source(self, name):
        """The on-disk path of a row the user picked from outside the game tree."""
        base = os.path.basename(str(name).replace("\\", "/")).lower()
        if not base:
            return ""
        for row in self.rows:
            path = getattr(row, "new_path", "")
            if (path and os.path.isfile(path)
                    and os.path.basename(path.replace("\\", "/")).lower() == base):
                return path
        return ""

    def _add_ref(self, kind, name, subdir, label):
        """Plan one file the FINAL atom references.

        A file that exists only because the user picked it from disk is a
        ``copy`` carrying the ``外部文件: …`` note (spec §2), not a kernel
        product: rebuilding the plan from the atom text would otherwise label it
        ``generate`` and drop the note, because nothing else remembers where it
        came from.
        """
        entry = self.env.find(name)
        ext = None if entry is not None else self._external_source(name)
        it = self._add_copy(kind, name, subdir, source=entry, label=label,
                            action="copy" if ext else None)
        if it is not None and ext and not it.note:
            it.note = "外部文件: %s" % ext
        return it

    def _remember_orig_refs(self):
        """Basenames each ORIGINAL atom referenced (to tell our bugs from stock)."""
        self._orig_refs = {}
        self._orig_brace = {}
        for unit in (self.unit, self.army):
            if unit is None:
                continue
            self._orig_brace[unit.entry.name] = AtomDocument.brace_counts(unit.text)
        for unit in (self.unit, self.army):
            if unit is None:
                continue
            refs = set()
            for _key, value, _form in unit.model_rows():
                base = os.path.basename((value or "").replace("\\", "/"))
                if base:
                    refs.add(base.lower())
            for _role, value in unit.animation_rows():
                p = split_anim(value)[0]
                if p:
                    refs.add(os.path.basename(p.replace("\\", "/")).lower())
            self._orig_refs[unit.entry.name] = refs

    def verify_references(self):
        """Every file the FINAL atoms name must exist in the game or in temp.

        A reference that was already dangling in the stock atom is only a
        warning (some shipped atoms declare optional clips that are absent,
        e.g. ``rush``); a reference the tool introduced must never dangle.
        """
        problems = []
        for unit, doc in ((self.unit, self.combat_doc), (self.army, self.army_doc)):
            if unit is None or doc is None:
                continue
            orig = self._orig_refs.get(unit.entry.name, set())
            names = list(self._doc_model_names(doc))
            names += [b for _role, b in self._doc_anim_names(doc)]
            for base in names:
                if self.env.find(base) is not None:
                    continue
                if self.tmp and os.path.isfile(self._tmp_name(base)):
                    continue
                if base.lower() in orig:
                    self.warnings.append("%s 原本就缺 %s（保持原样，未生成）"
                                         % (unit.entry.name, base))
                    continue
                problems.append("%s: 引用的 %s 既不在游戏里也没有生成"
                                % (unit.entry.name, base))
        return problems

    def _doc_model_names(self, doc):
        if doc is None:
            return []
        main = doc.top_block("main")
        if main is None:
            return []
        out = []
        s = main.scalar("model")
        if s is not None and s.value:
            out.append(s.value)
        blk = main.block("model")
        if blk is not None:
            for sc in blk.scalars:
                if sc.value:
                    out.append(sc.value)
        return out

    def _doc_anim_names(self, doc):
        """[(role, basename)] in file order; chain roles (``/t:``) are skipped."""
        if doc is None:
            return []
        anim = doc.top_block("animations")
        if anim is None:
            return []
        out = []
        for s in anim.scalars:
            p = split_anim(s.value)[0]
            if not p:
                continue
            out.append((s.key, os.path.basename(p.replace("\\", "/"))))
        return out

    # ------------------------------------------------------------------ save
    def verify_atoms(self):
        """Re-parse + brace-balance + fixed-point guards before any write.

        Balance is compared with the ORIGINAL file's own delta, not with zero:
        ``sinister.atom`` ships with one surplus ``{`` (66/65) and the engine
        loads it, so demanding a perfect pair would refuse a unit that was never
        broken.  What must hold is that the edit does not change the delta.
        """
        problems = []
        for text, label in ((self.combat_text, self.unit.entry.name),
                            (self.army_text, self.army.entry.name if self.army else None)):
            if text is None or label is None:
                continue
            o, c = AtomDocument.brace_counts(text)
            want = self._orig_brace.get(label)
            if want is not None and (o - c) != (want[0] - want[1]):
                problems.append("%s: 花括号平衡被改动 (%d/%d, 原 %d/%d)"
                                % (label, o, c, want[0], want[1]))
                continue
            try:
                again = AtomDocument.parse(text).serialize()
            except Exception as ex:                        # noqa: BLE001
                problems.append("%s: 重新解析失败 %s" % (label, ex))
                continue
            if again != text:
                problems.append("%s: 重新序列化发生漂移" % label)
        return problems

    def save(self, ask_overwrite):
        """Copy prepared files + write atoms into the mod folder.

        ``ask_overwrite(path) -> bool`` is called only for paths inside the mod
        folder.  Nothing outside it is ever a target.
        """
        if not self.generated:
            self.errors.append("还没有生成成功（或生成失败），拒绝保存")
            return False
        problems = self.verify_atoms()
        problems += self.verify_references()
        root = os.path.normcase(os.path.abspath(self.mod_root))
        # the mod folder must not land INSIDE the game tree unless it is the
        # session's own mods/ folder: the mod name is free text, so a relative
        # path into a parent directory would move the whole root onto shipped
        # kfs/loose while every per-item
        # check below still passes (requirement 10).  A root completely outside
        # the game tree is the regression harness's temp mod root and stays legal.
        if self.env.session is None:
            problems.append("没有选定的会话，无法确定 mod 目录边界")
        else:
            base = os.path.normcase(os.path.abspath(
                os.path.join(self.env.session.dir, "mods")))
            game = os.path.normcase(os.path.abspath(self.env.game_root))
            inside_game = (root == game or root.startswith(game + os.sep))
            if inside_game and not (root == base or root.startswith(base + os.sep)):
                problems.append("mod 目录越界（游戏树内只允许 sessions/<会话>/mods/）: %s"
                                % self.mod_root)
        for it in self.items:
            dest = os.path.normcase(os.path.abspath(it.dest))
            if not (dest == root or dest.startswith(root + os.sep)):
                problems.append("目标越界（不在 mod 目录内）: %s" % it.dest)
        if problems:
            for p in problems:
                self.errors.append(p)
            return False

        written = []
        for it in self.items:
            if it.action == "write-atom":
                text = self.combat_text if it.label == self.unit.entry.name else self.army_text
                if text is None:
                    continue
                if os.path.exists(it.dest) and not ask_overwrite(it.dest):
                    it.status = "skipped"
                    continue
                os.makedirs(os.path.dirname(it.dest), exist_ok=True)
                data = _encode_like(self.unit, text) if it.label == self.unit.entry.name \
                    else _encode_like(self.army, text)
                with open(it.dest, "wb") as fh:
                    fh.write(data)
                it.status = "ok"
                written.append(it.dest)
                continue

            src = self._prepared_path(it)
            if src is None:
                it.status = "failed"
                it.error = ("生成产物缺失" if it.action == "generate"
                            else "源文件与临时文件都缺失")
                continue
            if os.path.exists(it.dest) and not ask_overwrite(it.dest):
                it.status = "skipped"
                continue
            os.makedirs(os.path.dirname(it.dest), exist_ok=True)
            shutil.copyfile(src, it.dest)
            it.status = "ok"
            written.append(it.dest)
        self.say("已写入 %d 个文件到 %s" % (len(written), self.mod_root))
        return True

    def _prepared_path(self, it):
        """Temp copy if present, else materialise it from the game tree.

        Preparation only extracts what the edit path needs; the final plan can
        reference clips that were never touched (an army-only role, a model
        texture), so the archive/loose lookup is the fallback.
        """
        base = os.path.basename(it.dest)
        path = self._tmp_name(base)
        if os.path.isfile(path):
            return path
        if not self.tmp:
            return None
        entry = it.source if it.source is not None else self.env.find(base)
        if entry is None:
            return None
        try:
            data = self.env.read_entry(entry)
        except Exception:                                  # noqa: BLE001
            return None
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def cleanup(self):
        if self.tmp and os.path.isdir(self.tmp):
            shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp = None
        # the kernel's scale and root-chain bindings are per-run module globals
        # bindings; leaving them behind makes
        # the NEXT unit's _classify_move() measure lanes that belong to this rig
        try:
            LN.set_spawnscale(1.0)
        except Exception:                                  # noqa: BLE001
            pass
        try:
            LN.set_root_chain((1, 2, 3), "default")
        except Exception:                                  # noqa: BLE001
            pass


# --------------------------------------------------------------------------
# free functions
# --------------------------------------------------------------------------

def _frame_count(path):
    try:
        return read_bsa(path)[0]["frame_count"]
    except Exception:                                      # noqa: BLE001
        return None


def _is_external(row):
    """True when the row's chosen file is a disk file outside the game tree."""
    path = getattr(row, "new_path", "")
    if not path or not os.path.isfile(path):
        return False
    want = os.path.basename((row.new_file or "").replace("\\", "/")).lower()
    return bool(want) and os.path.basename(path.replace("\\", "/")).lower() == want


def _sanitize_stem(name):
    stem = os.path.basename(name or "model")
    for ext in (".bma", ".BMA"):
        if stem.lower().endswith(ext.lower()):
            stem = stem[: -len(ext)]
            break
    stem = re.sub(r"[^A-Za-z0-9_\-]+", "_", stem)
    return stem or "model"


def _first_value(doc, key):
    """First value of ``key`` anywhere in ``main`` (scalar or model block)."""
    main = doc.top_block("main") if doc is not None else None
    if main is None:
        return ""
    s = main.scalar(key)
    if s is not None:
        return s.value
    blk = main.block(key)
    if blk is not None:
        first = blk.scalars[0] if blk.scalars else None
        if first is not None:
            return first.value
    return ""


def _anim_value(doc, role):
    """Value of an ``animations`` role (``_first_value`` only reads ``main``)."""
    anim = doc.top_block("animations") if doc is not None else None
    if anim is None:
        return ""
    s = anim.scalar(role)
    return s.value if s is not None else ""


def _make_top_block(doc, name):
    """Append an EMPTY top-level block ``name { }`` before the trailing line.

    ``line_index`` must be the index the header actually landed on: every
    ``add_scalar``/``add_block`` on the node scans for the closing brace
    starting at ``line_index``, so a wrong index silently writes the children
    into whatever block happens to end first (seen: prefetch entries landing
    inside ``main``).

    A source file **without a trailing newline** (158 atoms in ``red_sands``,
    130 of them without a ``prefetch`` block -- ``army_dread_book.atom`` for
    one) has no final empty line to insert before, so the last line's
    terminator is restored first.  Without that the new header lands INSIDE the
    last block (measured: the ``prefetch`` block became a child of
    ``attachments``), where the engine never looks it up; the brace delta is
    unchanged, so ``verify_atoms()`` cannot see it either.
    """
    from atomcore.nodes import BlockNode
    last = doc.line_count - 1
    if last >= 0 and doc.line_at(last) != "":
        doc._endings[last] = doc.newline     # 补上源文件缺失的结尾换行
        idx = doc.line_count
    else:
        idx = max(last, 0)
    doc.insert_line(idx, name + " {")
    b = BlockNode(name=name, line_index=idx)
    b.bind(doc)
    doc.insert_line(idx + 1, "}")
    doc.top.append(b)
    return b


def _mirror_like(doc, role, new_path):
    """Keep the army atom's own params for ``role``, swap only the file."""
    anim = doc.top_block("animations")
    s = anim.scalar(role) if anim is not None else None
    if s is None:
        return new_path
    _p, params = split_anim(s.value)
    return join_anim(os.path.basename(new_path), params)


def _clear_attachments(att):
    """Drop every non-``sound`` child block; scalar keys (slot=) stay."""
    for parent in list(att.blocks):
        if parent.name == "sound" or not parent.name.isdigit():
            continue
        for child in list(parent.blocks):
            if child.name != "sound":
                parent.remove_block(child)
        if not parent.children and not parent.scalars:
            att.remove_block(parent)


def _remove_attachment_entries(att, remove_ids):
    """Remove the listed ``<parent>#<i>/<child>#<j>`` entries.

    The frame slot (``0``, ``1``...) repeats inside ``attachments``, so the
    entry id carries the **occurrence index** of both the parent block and the
    child block -- removing the first ``0`` would otherwise hit the wrong slot.

    The ids are applied in **descending** order.  Deleting one child block makes
    every later sibling with the same name shift its occurrence index up by one,
    so an ascending pass removes the wrong entry as soon as two entries of one
    slot are ticked (measured: ``#1`` + ``#2`` deleted ``#1`` and ``#3``).
    ``particle`` repeats up to 18 times under a single slot
    (``aboss_driller2.atom``), so this is reachable from the UI.
    """
    parsed = []
    for ident in remove_ids:
        pname, _, cpart = ident.partition("/")
        if not cpart:
            continue
        pbase, _, pidx = pname.partition("#")
        cname, _, cidx = cpart.partition("#")
        try:
            pidx = int(pidx or "1")
            cidx = int(cidx or "1")
        except ValueError:
            continue
        parsed.append((pidx, cidx, pbase, cname))
    for pidx, cidx, pbase, cname in sorted(parsed, reverse=True):
        parents = att.blocks_of(pbase)
        if not 1 <= pidx <= len(parents):
            continue
        parent = parents[pidx - 1]
        matches = parent.blocks_of(cname)
        if not 1 <= cidx <= len(matches):
            continue
        parent.remove_block(matches[cidx - 1])


def attachment_entries(att):
    """List removable attachment entries for the UI.

    Returns ``(ident, label, child_block)``.  The ident carries the occurrence
    index of both the parent slot and the child block, because the slot names
    (``0``/``1``) repeat inside ``attachments``.
    """
    out = []
    seen_parent = {}
    for parent in att.blocks:
        if parent.name == "sound":
            continue
        pidx = seen_parent.get(parent.name, 0) + 1
        seen_parent[parent.name] = pidx
        seen_child = {}
        for child in parent.blocks:
            if child.name == "sound":
                continue
            cidx = seen_child.get(child.name, 0) + 1
            seen_child[child.name] = cidx
            out.append(("%s#%d/%s#%d" % (parent.name, pidx, child.name, cidx),
                        "槽 %s[%d] -> %s[%d]" % (parent.name, pidx, child.name, cidx),
                        child))
    return out


def _update_prefetch(doc, names):
    """Rewrite the ``.bsa`` pins to exactly the clips the atom references.

    Prefetch is a residency pin only ( §8): listing a file
    nothing needs is the only actively harmful case (F6), while a missing entry
    costs nothing (F5).  So the ``.bsa`` set is rebuilt from the atom's own final
    references and every non-``.bsa`` entry (``.dds``/``.ptb``/``.bma``/...) is
    preserved verbatim, in its original order -- those are authored pins the tool
    has no business dropping.
    """
    pf = doc.top_block("prefetch")
    if pf is None:
        pf = _make_top_block(doc, "prefetch")

    wanted = [os.path.basename(n) for n in names if n]
    want_lower = {w.lower() for w in wanted}

    # 1) drop only the .bsa pins the atom no longer references.  F6 (an unused
    #    pin keeps a whole file resident) is the single harmful case; everything
    #    else is left exactly as authored -- editing in place keeps the
    #    ``key = file`` spacing and the original order (spec §7).
    for s in list(pf.scalars):
        if s.key.lower().endswith(".bsa") and s.key.lower() not in want_lower:
            pf.remove_scalar(s)

    # 2) append the missing .bsa pins, in reference order
    have = {s.key.lower() for s in pf.scalars}
    for name in wanted:
        if name.lower() in have:
            continue
        have.add(name.lower())
        pf.add_scalar(name, "file")


def _encode_like(unit, text):
    """Serialise ``text`` using the source atom's encoding / BOM."""
    if unit is None:
        return text.encode("utf-8")
    from atomcore.document import AtomEncodingKind
    kind = unit.doc.source_encoding if unit.doc is not None else AtomEncodingKind.UTF8
    if kind is AtomEncodingKind.UTF16_LE:
        return b"\xff\xfe" + text.encode("utf-16-le")
    if kind is AtomEncodingKind.UTF16_BE:
        return b"\xfe\xff" + text.encode("utf-16-be")
    if kind is AtomEncodingKind.UTF8_BOM:
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    if kind is AtomEncodingKind.LEGACY:
        return text.encode("cp1251", "replace")
    return text.encode("utf-8")
