#!/usr/bin/env python3
"""
Bidirectional bone name converter for King's Bounty: Crossworlds.

Handles all naming conventions found in 806 official BMA files:
 - Game (bip01): ``bip01 l upperarm``, ``bip01 r thigh``
 - Canonical: ``mixamorig:LeftArm``, ``mixamorig:RightUpLeg``
  - Engine-renamed: ``L UpperArm``, ``R Thigh``
 - Non-standard: ``box01``, ``tip04``, ``face03``,... (identity)
"""
from __future__ import annotations
import argparse, json, os, re, sys

CANONICAL_BONES = [
    ("root_scene","scene root",""),("root_dummy","rootdummy",""),("dummy","dummy01",""),
    ("dummy_alt","bone01",""),
    ("mixamorig:Hips","bip01",""),("mixamorig:Spine","bip01 pelvis",""),
    ("mixamorig:Spine1","bip01 spine",""),("mixamorig:Spine2","bip01 spine1",""),
    ("mixamorig:Neck","bip01 neck",""),("mixamorig:Head","bip01 head",""),
    ("mixamorig:LeftShoulder","bip01 l clavicle",""),
    ("mixamorig:LeftArm","bip01 l upperarm","L UpperArm"),
    ("mixamorig:LeftForeArm","bip01 l forearm",""),
    ("mixamorig:LeftHand","bip01 l hand",""),
    ("mixamorig:LeftHandThumb1","bip01 l finger0",""),
    ("mixamorig:LeftHandThumb2","bip01 l finger01",""),
    ("mixamorig:LeftHandIndex1","bip01 l finger1",""),
    ("mixamorig:LeftHandIndex2","bip01 l finger11",""),
    ("mixamorig:RightShoulder","bip01 r clavicle",""),
    ("mixamorig:RightArm","bip01 r upperarm","R UpperArm"),
    ("mixamorig:RightForeArm","bip01 r forearm",""),
    ("mixamorig:RightHand","bip01 r hand",""),
    ("mixamorig:RightHandThumb1","bip01 r finger0",""),
    ("mixamorig:RightHandThumb2","bip01 r finger01",""),
    ("mixamorig:RightHandIndex1","bip01 r finger1",""),
    ("mixamorig:RightHandIndex2","bip01 r finger11",""),
    ("mixamorig:LeftUpLeg","bip01 l thigh","L Thigh"),
    ("mixamorig:LeftLeg","bip01 l calf",""),("mixamorig:LeftFoot","bip01 l foot",""),
    ("mixamorig:LeftToeBase","bip01 l toe0",""),
    ("mixamorig:RightUpLeg","bip01 r thigh","R Thigh"),
    ("mixamorig:RightLeg","bip01 r calf",""),("mixamorig:RightFoot","bip01 r foot",""),
    ("mixamorig:RightToeBase","bip01 r toe0",""),
]

NON_MIXAMO_BONES = {
    "bip01 l foretwist","bip01 r foretwist","bip01 neck1","bip01 neck2",
    "bip01 neck3","bip01 neck4","bip01 spine3",
    "bip01 l toe1","bip01 l toe2","bip01 l toe3",
    "bip01 r toe1","bip01 r toe2","bip01 r toe3",
    "bip01 l toe01","bip01 l toe11","bip01 l toe21",
    "bip01 r toe01","bip01 r toe11","bip01 r toe21",
    "bip01 l toe02","bip01 l toe12","bip01 l toe22",
    "bip01 r toe02","bip01 r toe12","bip01 r toe22",
    "bip01 l horselink","bip01 r horselink",
    "bip01 ponytail1","bip01 ponytail11","bip01 ponytail12",
    "bip01 ponytail13","bip01 ponytail14",
    "bip01 ponytail2","bip01 ponytail21","bip01 ponytail22","bip01 ponytail23",
    "bip01 tail","bip01 tail1","bip01 tail2","bip01 tail3","bip01 tail4",
    "bip01 l finger2","bip01 l finger21","bip01 l finger3","bip01 l finger31",
    "bip01 l finger4","bip01 l finger41",
    "bip01 l finger02","bip01 l finger12","bip01 l finger22",
    "bip01 l finger32","bip01 l finger42",
    "bip01 r finger2","bip01 r finger21","bip01 r finger3","bip01 r finger31",
    "bip01 r finger4","bip01 r finger41",
    "bip01 r finger02","bip01 r finger12","bip01 r finger22",
    "bip01 r finger32","bip01 r finger42",
}

_canonical_to_game: dict[str, str] = {}
_game_to_canonical: dict[str, str] = {}
_engine_to_game: dict[str, str] = {}
_game_to_engine: dict[str, str] = {}

for canonical, game, engine in CANONICAL_BONES:
    _canonical_to_game[canonical.lower()] = game
    _game_to_canonical[game.lower()] = canonical
    if engine:
        _engine_to_game[engine.lower()] = game
        _game_to_engine[game.lower()] = engine
    if canonical.startswith("mixamorig:"):
        bare = canonical.replace("mixamorig:", "", 1).lower()
        _canonical_to_game[bare] = game

for name in NON_MIXAMO_BONES:
    key = name.lower()
    _game_to_canonical.setdefault(key, name)

_BIP_PREFIX_RE = re.compile(r"^(bip\d{2}|bipman\d{2}|bipfront)\s+(.+)$", re.IGNORECASE)

def detect_format(name: str) -> str:
    if name.startswith("mixamorig:"):
        return "mixamo"
    if re.match(r"^(bip\d{2}|bipman\d{2}|bipfront)\b", name, re.IGNORECASE):
        return "game_bip"
    if name.startswith("b-") or name.startswith("b-custm"):
        return "game_custom"
    if name in ("scene root", "rootdummy", "dummy01", "bone01",
                "root", "rootdummy01", "sdummy", "megarootdummy"):
        return "game_dummy"
    if re.match(r"^(box|tip|bone|face)\d", name, re.IGNORECASE):
        return "nonstandard"
    if name.lower() in _engine_to_game:
        return "engine"
    if name.lower() in _canonical_to_game:
        return "canonical_bare"
    return "unknown"


def to_canonical_name(name: str) -> str:
    key = name.lower()
    if key in _game_to_canonical:
        return _game_to_canonical[key]
    if key in _engine_to_game:
        return to_canonical_name(_engine_to_game[key])
    if name.startswith("mixamorig:"):
        return name
    m = _BIP_PREFIX_RE.match(name)
    if m:
        rem = m.group(2)
        rem_key = ("bip01 " + rem).lower()
        if rem_key in _game_to_canonical:
            return _game_to_canonical[rem_key]
    m = re.match(r"^(?:mixamorig:)?(.+)$", name, re.IGNORECASE)
    if m:
        bare = m.group(1).lower()
        if bare in _canonical_to_game:
            return "mixamorig:" + m.group(1)
    return name


def to_game_name(name: str, bip_prefix: str = "bip01") -> str:
    key = name.lower()
    if key in _canonical_to_game:
        result = _canonical_to_game[key]
        return _reprefix(result, bip_prefix)
    if key in _engine_to_game:
        result = _engine_to_game[key]
        return _reprefix(result, bip_prefix)
    fmt = detect_format(name)
    if fmt == "game_bip":
        return _reprefix(name, bip_prefix)
    if not name.startswith("mixamorig:"):
        key2 = ("mixamorig:" + name).lower()
        if key2 in _canonical_to_game:
            return to_game_name("mixamorig:" + name, bip_prefix)
    return name


def to_engine_name(name: str) -> str:
    key = name.lower()
    if key in _game_to_engine:
        return _game_to_engine[key]
    game_via_canon = to_game_name(name)
    if game_via_canon != name:
        key2 = game_via_canon.lower()
        if key2 in _game_to_engine:
            return _game_to_engine[key2]
    return name


def _reprefix(name: str, target_prefix: str) -> str:
    if not name.startswith("bip"):
        return name
    parts = name.split(None, 1)
    if len(parts) < 2:
        return target_prefix
    return target_prefix + " " + parts[1]


def is_standard_humanoid(bone_names: list[str]) -> bool:
    required = {"bip01", "bip01 l upperarm", "bip01 r upperarm",
                "bip01 l thigh", "bip01 r thigh"}
    names_lower = {n.lower() for n in bone_names}
    return required.issubset(names_lower)


def list_mapping() -> list[dict]:
    rows = []
    for canonical, game, engine in CANONICAL_BONES:
        rows.append({"canonical": canonical, "game": game, "engine": engine})
    for name in sorted(NON_MIXAMO_BONES):
        rows.append({"canonical": name, "game": name, "engine": ""})
    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Bidirectional bone name converter for KB:CW")
    parser.add_argument("name", nargs="?", help="Bone name to convert")
    parser.add_argument("--mode", choices=["game", "canonical", "engine"],
                        default="canonical")
    parser.add_argument("--bip-prefix", default="bip01")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--bma", type=str)
    parser.add_argument("--json", action="store_true")

    args = parser.parse_args()

    if args.list:
        rows = list_mapping()
        if args.json:
            json.dump(rows, sys.stdout, indent=2, ensure_ascii=False)
        else:
            print(f"{'Canonical':<35} {'Game':<25} {'Engine':<20}")
            print("-" * 80)
            for r in rows:
                print(f"{r['canonical']:<35} {r['game']:<25} {r['engine']:<20}")
        return

    if args.bma:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from bms_reader import read_bms
        mesh = read_bms(args.bma)
        if not mesh["is_bma"]:
            print(f"[error] Not a BMA file: {args.bma}", file=sys.stderr)
            sys.exit(1)
        results = []
        for bi, bone in enumerate(mesh["skeleton"]):
            orig = bone[0]
            if args.mode == "game":
                converted = to_game_name(orig, args.bip_prefix)
            elif args.mode == "engine":
                converted = to_engine_name(orig)
            else:
                converted = to_canonical_name(orig)
            results.append({"index": bi, "original": orig,
                            "converted": converted, "parent": bone[1],
                            "format": detect_format(orig)})
        if args.json:
            json.dump(results, sys.stdout, indent=2, ensure_ascii=False)
        else:
            for r in results:
                print(f"  [{r['index']:3d}] {r['original']:<30s} ->"
                      f" {r['converted']:<35s}  ({r['format']})")
        return

    if args.name:
        if args.mode == "game":
            result = to_game_name(args.name, args.bip_prefix)
        elif args.mode == "engine":
            result = to_engine_name(args.name)
        else:
            result = to_canonical_name(args.name)
        fmt = detect_format(args.name)
        if args.json:
            json.dump({"input": args.name, "output": result,
                       "format": fmt, "mode": args.mode},
                      sys.stdout, indent=2)
        else:
            print(f"{args.name}  ({fmt})")
            print(f"  -> {result}")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
