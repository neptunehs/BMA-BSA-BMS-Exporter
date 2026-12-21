#!/usr/bin/env python3
"""Auto-compute ``--game-scale`` so a rigged GLB matches a reference source model.

Rule: ``gs = target_mesh_Yspan / source_head_Y``
  - target_mesh_Yspan = target rigged GLB mesh bbox Y span (art-space meters)
  - source_head_Y     = reference source's HEAD bone v_end world Y (game units)
    = the model's skull/nose-top height.

**Adaptive-immune**（2026-08-27 实测）：skeleton 的 v_start/v_end 在 adaptive 与
non-adaptive BMA 中都是**世界坐标**（unicorn.bma 非自适应 head v_end=[…,1.661,…]
与 unicorn2.bma 自适应逐位相同），只有 mesh 顶点解码随 adaptive 变。因此源头高
一律取 **skeleton v_end**（非 mesh verts），不受 adaptive 影响。仅供内部使用——
本仓库自产 BMA 强制 adaptive（见 ），源头为任一 adaptive 状态均可。

为何不用其它锚（实测 unicorn2: 全 mesh Yspan 1.9967 / 躯干背线 0.993 / 头骨
1.661 / 32 变形骨 y-span 1.3346）：全 mesh 含 horn 尖刺会把无角目标放大；
变形骨 y-span 会偏小；head v_end（头骨）是中值、等于可视头/鼻顶、不受 box 骨
（角/鬃/翅）影响。

两个消费端（glb_to_bma / npz_to_bsa）都用同一公式 ⇒ 同一 gs（二者必须同值，
否则 BMA bind 与 BSA rest 空间不一致 ⇒ P != I）。

Usage:
    python auto_game_scale.py --target <rigged.glb> --ref <source.bma>
"""
from __future__ import annotations
import argparse, os, sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)


def _head_bone_index(names: list) -> int | None:
    """Bone index whose name ends with 'head' (prefer a plain *head, not HeadTop)."""
    cands = [i for i, n in enumerate(names) if n.strip().lower().endswith("head")]
    if not cands:
        return None
    plain = [i for i in cands if "headtop" not in names[i].lower()
             and "head_top" not in names[i].lower()]
    return plain[0] if plain else cands[0]


def target_mesh_yspan(glb_path: str) -> float:
    from glb_reader import read_glb, read_acc
    import numpy as np
    gltf, buf = read_glb(glb_path)
    ymin, ymax = np.inf, -np.inf
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            if "POSITION" not in prim.get("attributes", {}):
                continue
            pos = np.asarray(read_acc(gltf, prim["attributes"]["POSITION"], buf),
                             dtype=np.float64)
            ymin = min(ymin, pos[:, 1].min())
            ymax = max(ymax, pos[:, 1].max())
    return float(ymax - ymin)


def target_mesh_yspan_fbx(fbx_path: str) -> float:
    """Target rigged FBX mesh Y-span (raw FBX units). Mirrors glb_to_bma/fbx_to_bma
    default mesh-Yspan measure. Added 2026-08-28 for the FBX target path."""
    from fbx_reader.fbx_parse import parse
    from fbx_reader.fbx_interpreter import FBXInterpreter
    import numpy as np
    root_elem, fbx_version = parse(fbx_path)
    interp = FBXInterpreter(root_elem, fbx_version)
    mesh = interp.extract_mesh()
    pos = np.array(mesh.positions, dtype=np.float64)
    return float(pos[:, 1].max() - pos[:, 1].min())


def source_head_y_from_bma(bma_path: str) -> float:
    """Head bone v_end world Y from a BMA. Adaptive-immune (skeleton, world coords)."""
    from bms_reader import read_bms
    import numpy as np
    m = read_bms(bma_path)
    names = [b[0] for b in m["skeleton"]]
    i = _head_bone_index(names)
    if i is not None:
        return float(m["skeleton"][i][3][1])          # v_end world Y
    return float(max(b[3][1] for b in m["skeleton"]))


def source_head_y_from_npz(npz_path: str) -> float:
    """Head bone v_end world Y from an NPZ (bone_v_end, world coords — adaptive-immune)."""
    import numpy as np
    d = np_load(npz_path)
    be = np.asarray(d["bone_v_end"], dtype=np.float64)
    names = [str(x) for x in d["bone_names"]]
    i = _head_bone_index(names)
    if i is not None:
        return float(be[i][1])
    return float(be[:, 1].max())


def np_load(npz_path: str):
    import numpy as np
    return np.load(npz_path, allow_pickle=True)


def compute_game_scale(target: str, source_head_y: float) -> float:
    """gs = target mesh Yspan / source_head_y. ``target`` may be GLB or FBX."""
    ext = os.path.splitext(target)[1].lower()
    if ext == ".fbx":
        t = target_mesh_yspan_fbx(target)
    elif ext == ".glb":
        t = target_mesh_yspan(target)
    else:
        raise ValueError(f"unsupported target '{target}' (only .glb/.fbx)")
    if source_head_y <= 1e-9:
        raise ValueError("source head height ~0; cannot auto-scale")
    return t / source_head_y


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", required=True, help="Target rigged GLB")
    ap.add_argument("--ref", required=True, help="Reference source BMA")
    args = ap.parse_args()
    h = source_head_y_from_bma(args.ref)
    gs = compute_game_scale(args.target, h)
    print(f"[info] target mesh Yspan = {target_mesh_yspan(args.target):.4f} (art m)")
    print(f"[info] source head/skull Y = {h:.4f} (game units)")
    print(f"[info] auto --game-scale = {gs:.4f}")


if __name__ == "__main__":
    main()
