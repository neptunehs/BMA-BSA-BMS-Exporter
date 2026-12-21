# King's Bounty Crossworlds Tools

GUI tools for converting character models and animations into the file formats used by
**King's Bounty: Crossworlds**, plus editors and viewers for those formats.

No Blender and no compiled reader are required: the FBX reader is pure Python.

## What the formats are

| Extension | Role |
|---|---|
| `.bma` | skinned mesh: skeleton, weights, material, UV |
| `.bsa` | skeletal animation (frames, bones, translation channel) |
| `.bms` | static mesh (scenery, props) |
| `.atom` | unit definition: which model / animation / events a unit uses |
| `.bma` + `.bsa` → `.glb` | reverse export back to art space |

Detailed format references live in [`docs/`](docs/).

## Toolsets

Each directory is self-contained: copy it elsewhere and it still runs. Entry scripts sit at
the top level; runtime modules live in `lib/`; dependencies are listed in `requirements.txt`.

| Directory | Run | Purpose | Dependencies |
|---|---|---|---|
| `fbx-bmabsa/` | `gui_convert.py`, `gui_bma_edit.py` | Mixamo FBX → BMA/BSA; edit BMA material parameters | numpy, pillow |
| `glb-bmabsa/` | `gui_convert.py`, `gui_bma_edit.py` | GLB/glTF → BMA (+BSA); material editor | numpy, pillow |
| `obj-bms/` | `gui_bms_convert.py`, `gui_bms_edit.py` | OBJ → BMS; edit BMS material parameters | standard library |
| `bmabsa-glb/` | `gui_convert.py` | BMA + BSA → GLB (art-space reverse export) | standard library |
| `npz-bmabsa/` | `gui_bsa_from_npz.py`, `gui_npz_from_bsa.py` | Retarget NPZ animation to a target rig; export BMA+BSA → NPZ; set-level one-click port | numpy |
| `bma-viewer/` | `bma_viewer.py` | 3D viewer: mesh, skeleton, per-bone influence, material | numpy, matplotlib |
| `bma-viewer2/` | `gui_bma_viewer2.py` | D3D9 viewer: mesh, textures, BSA animation, materials, attach-point PTB preview | numpy, pillow (DirectX 9 runtime) |
| `ptb-viewer/` | `gui_ptb_viewer.py` | `.ptb` particle structure/parameter browser (tree + tables, zh/en/ru) | standard library |
| `bsa-normalize/` | `gui_bsa_normalize.py` | Locomotion-family normalization and gate checks (Check / Fix) | numpy |
| `model-swap/` | `gui_model_swap.py` | Swap a unit's model / animation, with event-frame and prefetch handling | standard library |
| `wide-ui/` | `gui_wide_ui.py` | Migrate a mod's UI schemes (`.ui` + `forms` table) to newer resolutions; folder-name input + game directory, overwrite same-name or `wideui\` | standard library |
| `atom-editor/` | `python/atom_gui.py` (Python), or prebuilt `App/bin/Release/AtomEditor.exe` (net48, zero install) | Edit `.atom` unit definitions | standard library / .NET Framework 4.8 |
| `convert/homm6/` | `gui_homm6_convert.py` | HoMM6 `.orc` install → BMA/BSA + DDS package (all archives, mod-aware); `selftest.py` is the headless check | numpy |
| `convert/homm5/` | `gui_homm5_convert.py` | HoMM5 `.pak` install → BMA/BMS/BSA/CMS + DDS package | numpy |

Game-install converters live under `convert/`: `homm6/` (Heroes VI `.orc`) and
`homm5/` (Heroes V `.pak`). Both scan the whole install, including mods.

## Quick start

```bat
python -m pip install -r requirements.txt
python fbx-bmabsa/gui_convert.py
```

Pick the toolset you need from the table above and run its entry script from its own
directory. Each GUI has three languages (中文 / English / Русский) selected at runtime.

Typical workflows:

- **Mixamo FBX → game files**: prepare one FBX per animation, then use `fbx-bmabsa`.
  One BMA plus one BSA per clip is the normal result.
- **GLB from a 3D generator → game files**: use `glb-bmabsa`. If the GLB has no animation,
  the BSA step is skipped automatically.
- **Retarget an existing animation**: use `npz-bmabsa` (single clip or a whole set).
- **Inspect the result**: open the generated BMA with `bma-viewer`.

Format details and troubleshooting notes are in [`docs/index.md`](docs/index.md).

## Notes

- Outputs are written to the folder you choose; existing files with the same name are
  overwritten without a prompt. Keep backups of originals.
- Material editors rewrite only the material section of a file; the rest of the bytes are
  preserved.
- The public copies are self-contained and do not reach into any authoring/source tree.

## Credits

Thanks to the original *BmaBms2OBJ* work by olegkagirinai, and to everyone who documented
the game's file formats. The FBX reader shipped here is an independent pure-Python
implementation; no third-party native reader binary is bundled.

Project page: <https://github.com/neptunehs/kings-bounty-crossworlds-tools>

---

## 中文速览

本仓库是《King's Bounty: Crossworlds》的模型/动画格式工具集：

- `fbx-bmabsa`：Mixamo FBX → BMA/BSA
- `glb-bmabsa`：GLB → BMA/BSA
- `obj-bms`：OBJ → BMS
- `bmabsa-glb`：BMA+BSA → GLB 反向导出
- `npz-bmabsa`：NPZ 动画重定向 / 一键整套移植
- `bma-viewer`：BMA 3D 查看器
- `bma-viewer2`：D3D9 查看器（网格/贴图/BSA 动画/材质/挂点 PTB 预览）
- `ptb-viewer`：`.ptb` 粒子效果结构/参数浏览器（树 + 参数表，中/英/俄）
- `bsa-normalize`：移动动画归一化与门控检查
- `model-swap`：兵种换模型/换动画
- `wide-ui`：mod UI（`.ui` + `forms` 表）→ 新分辨率迁移（只填 mod 文件夹名 + 选游戏目录）
- `atom-editor`：`.atom` 单位定义编辑器
- `convert/homm6`：HoMM6 安装目录 → BMA/BSA/贴图整包
- `convert/homm5`：HoMM5 安装目录 → BMA/BMS/BSA/CMS/贴图整包

每个子目录都可单独拷贝使用；先 `pip install -r requirements.txt`，再运行对应入口
`gui_*.py`。格式文档见 [`docs/index.md`](docs/index.md)。
