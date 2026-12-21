#!/usr/bin/env python3
"""Auto-compute ``--game-scale`` so a rigged GLB/FBX matches a reference source model.

Rule: ``gs = target_mesh_Yspan / source_head_Y``
 - target_mesh_Yspan = target rigged GLB mesh bbox Y span (art-space meters), or
 target FBX mesh Y span **after up-axis normalization** (raw FBX units; the
 FBX axis MUST match the BMA side's ``--up-axis`` — see
 ``target_mesh_yspan_fbx`` and "FBX up-axis 归一").
 - source_head_Y = reference source's HEAD bone v_end world Y (game units)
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
 python auto_game_scale.py --target <rigged.glb|.fbx> --ref <source.bma> [--up-axis auto]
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


def mesh_yspan_y(mesh) -> float:
    """Y-span of a mesh's positions (raw units). 0.0 when empty.

 Single measure shared by ``fbx_to_bma --auto-scale`` (post up-axis) and
 ``target_mesh_yspan_fbx`` so the two consumers cannot drift (spec
 "FBX up-axis 归一 → 2026-09-26 修正").
 """
    import numpy as np
    pos = np.asarray(mesh.positions, dtype=np.float64)
    if pos.size == 0:
        return 0.0
    return float(pos[:, 1].max() - pos[:, 1].min())


def target_mesh_yspan_fbx(fbx_path: str, up_axis: str = "auto") -> float:
    """Target rigged FBX mesh Y-span **after up-axis normalization** (raw FBX units).

 Mirrors ``fbx_to_bma``: parse → ``detect_up_axis`` → ``apply_up_axis`` →
 ``mesh_yspan_y``. ``up_axis`` must match the BMA side's ``--up-axis``
 (``"auto"`` detects; the caller passes its resolved value).

 **2026-09-26 fix**: the old version measured the RAW mesh Y span, which is
 the DEPTH for a z-up/x-up FBX. bowman: raw 30.6528 (=depth) vs up-normalized
 172.0584 (=height) → gs 16.84 vs 94.54 (5.613×). See
 "FBX up-axis 归一 → 2026-09-26 修正".
 """
    from fbx_reader.fbx_parse import parse
    from fbx_reader.fbx_interpreter import FBXInterpreter
    from fbx_up_axis import detect_up_axis, apply_up_axis
    root_elem, fbx_version = parse(fbx_path)
    interp = FBXInterpreter(root_elem, fbx_version)
    skel = interp.extract_skeleton()
    mesh = interp.extract_mesh()
    axis = up_axis
    if axis == "auto":
        axis = detect_up_axis(mesh, skel)
    apply_up_axis(mesh, skel, axis)
    return mesh_yspan_y(mesh)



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


def bma_mesh_yspan(bma_path: str) -> float:
    """Y-span of a BMA's decoded mesh (game units). 0.0 if unavailable.

 Used by the legacy same-rig BSA converters: the paired BMA's own mesh span
 lets them recover the BMA's game-scale without an external reference.
 """
    from bms_reader import read_bms
    import numpy as np
    m = read_bms(bma_path)
    verts = m.get("verts") or []
    if not verts:
        return 0.0
    pos = np.array([v["pos"] if isinstance(v, dict) else v for v in verts],
                   dtype=np.float64)
    if pos.size == 0:
        return 0.0
    return float(pos[:, 1].max() - pos[:, 1].min())


def same_rig_game_scale(input_mesh_yspan: float, bma_path: str) -> float:
    """gs making a same-rig animation input match its paired BMA:
 ``input_mesh_Yspan / BMA_mesh_Yspan``.

 Exact when the input's mesh is the BMA's mesh (legacy same-rig FBX/GLB
 animation): ``input = BMA_mesh * gs``, so the ratio recovers the BMA's gs.
 Verified: ``bg.glb`` (2.281 m) / ``bowman_grafted.bma`` mesh (3.0412 game
 units) = 0.75.
 """
    b = bma_mesh_yspan(bma_path)
    if b <= 1e-9:
        raise ValueError("paired BMA mesh Y-span ~0; cannot same-rig auto-scale")
    if input_mesh_yspan <= 1e-9:
        raise ValueError("input mesh Y-span ~0; cannot same-rig auto-scale")
    return input_mesh_yspan / b


def compute_game_scale(target: str, source_head_y: float, up_axis: str = "auto") -> float:
    """gs = target mesh Yspan / source_head_y. ``target`` may be GLB or FBX.

 ``up_axis`` (FBX only) must match the BMA side's ``--up-axis`` so the two
 consumers share one value.
 """
    ext = os.path.splitext(target)[1].lower()
    if ext == ".fbx":
        t = target_mesh_yspan_fbx(target, up_axis)
    elif ext in (".glb", ".gltf"):
        t = target_mesh_yspan(target)
    else:
        raise ValueError(f"unsupported target '{target}' (only .glb/.gltf/.fbx)")
    if source_head_y <= 1e-9:
        raise ValueError("source head height ~0; cannot auto-scale")
    return t / source_head_y


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Compute a game-scale from a target mesh and a reference BMA")
    ap.add_argument("--target", required=True, help="Target rigged GLB/GLTF or FBX")
    ap.add_argument("--ref", required=True, help="Reference source BMA")
    ap.add_argument("--up-axis", choices=("auto", "x", "y", "z"), default="auto",
                    help="FBX target up-axis normalization (must match the BMA side).")
    args = ap.parse_args()
    ext = os.path.splitext(args.target)[1].lower()
    if ext == ".fbx":
        span = target_mesh_yspan_fbx(args.target, args.up_axis)
        unit = f"raw FBX units, up-axis={args.up_axis}"
    else:
        span = target_mesh_yspan(args.target)
        unit = "art m"
    h = source_head_y_from_bma(args.ref)
    gs = span / h if h > 1e-9 else float("nan")
    print(f"[info] target mesh Yspan = {span:.4f} ({unit})")
    print(f"[info] source head/skull Y = {h:.4f} (game units)")
    print(f"[info] auto --game-scale = {gs:.4f}")


if __name__ == "__main__":
    main()
