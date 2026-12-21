# HoMM5 → KB 全流程转换 GUI（gui/convert/homm5）

> 2026-11-28 建立。照 `gui/docs/homm6-convert-gui.md` 同构，但流程走 homm5
> 既有工具链，并新增 CMS + BSA v2.2 anim_boxes 两步。GUI 属对外公开版，
> 按 AGENTS.md 豁免 spec-first；它调用的 homm5 工具仍遵守 spec 先行
> （`.trellis/spec/backend/homm5-playback.md` §14/§15）。

## 1. 它做什么

选择一个 HoMM5 ToE 安装目录 → 选择输出目录 → 点「开始转换」，自动完成：

```
prepare → extract(data.pak + a2p1-data.pak) → prune/restore → inventory
        → models → clips → textures → cms → anim_boxes → delivery → audit → manifest
```

产物（与 `homm5/delivery/all` 同构）：

```
<输出>/models/   <stem>.bma | <stem>.bms | collision_<stem>.cms
<输出>/anim/     <stem>_<set>_<kind>.bsa       (v2.2，3 个 anim box)
<输出>/texture/  <name>.dds
<输出>/manifest.json      # build_delivery.py 产出，逐模型 collision / 逐 clip version
<输出>/convert_report.json # 本 GUI 的 12 步报告 + audit 发现
```

## 2. 字段

| 字段 | 含义 |
|---|---|
| 游戏目录（只读） | 含 `data/data.pak` 的 HoMM5 ToE 安装；`a2p1-data.pak` 存在时作为补丁第二个解包。GUI **从不写**该目录。 |
| 输出目录 | 交付包落点；默认 `homm5/out/gui_run/delivery`。非空时需勾选「允许写入非空输出目录」。 |
| 工作目录 | 解包/中间层；默认 `homm5/out/gui_run/work`。不得在游戏目录或输出目录内。 |
| 模型过滤 | 传给 `batch_convert.py --filter`（模型路径子串），可空。 |
| 小样数量 | 传给 `batch_convert.py --limit`；0 = 全量。小样验证用 5。 |
| 保留工作目录 | 取消勾选时仅影响提示，清理由用户自行决定（本版不自动删工作树，便于对账）。 |

## 3. 依赖与自包含

- Python ≥ 3.10；`requirements.txt` = `numpy`（vendored 工具用）。
- `sync_lib.py` 把仓库里的 `homm5/tools/*` 与 `scripts/*` 按**逐字节**复制进
  `lib/vendor/`，并生成 `MANIFEST.json`（SHA-256 + 依赖闭包）。
- 运行时 `h5_common.prepare_run_root()` 把 vendored 树按**仓库原布局**镜像到
  `<work>/run/`，因此 `homm5/tools/xdb.py` 的 `EXTRACT_ROOT` 自动指向
  `<work>/run/homm5/extract/toe`，无需改工具源码。
- `python -B sync_lib.py --check` 返回 0 才说明发布副本与仓库一致。

## 4. 各步骤与失败处理

| 步骤 | 命令 / 实现 | 失败表现 |
|---|---|---|
| prepare | `h5_env.discover()` + 目录校验 + vendor 镜像 | 游戏目录无 `data/data.pak`、输出/工作目录在游戏目录内、输出非空未授权 → 立即停止 |
| extract | `h5_inventory.extract_paks()`（ZIP 直读，补丁覆盖） | 解包异常 → 停止；日志 `logs/` 记录 |
| prune | `prune_extract.py --root <extract>` + `h5_inventory.restore()`（只认用户选的 pak） | 非零退出 → 停止 |
| inventory | `inventory.py --out <work>/run/homm5/out/full/model_inventory.json` | 0 行 → 停止 |
| models / clips / textures | `batch_convert.py --all --only-<stage>`，参数含 `--filter/--limit` | 非零退出 → 停止；源数据缺几何/二进制仍按既有口径记入 `batch_report.errors` |
| cms | `build_cms.py`（AIGeometry 优先 / Geometry 回退，轴置换 `(x,y,z)→(x,z,y)`） | 读回 CMS 失败 → 工具自身硬失败 |
| anim_boxes | `rebuild_bsa_boxes.py`（`source=skinned`，写 `bsa_v22/`，原 `bsa/` 不动） | 读回版本/盒数/min<=max 失败 → 工具自身硬失败 |
| delivery | `build_delivery.py --cms --bsa-v22` | 缺 CMS 或缺 v2.2 BSA → 工具返回 1，GUI 停止 |
| audit | 逐模型检查 collision 文件存在/字节数、逐 clip 检查 `version=2.2`/`anim_boxes=3` 与 BSA 尾部 v2.2 三盒 | 任一问题写入 `convert_report.json` 的 `audit.problems` 并停止 |
| manifest | 写 `convert_report.json`（含 manifest sha256） | — |

## 5. headless 验证入口

```powershell
# 先确认 vendor 一致
python -B gui/convert/homm5/sync_lib.py --check

# 小样（5 个模型）
python -B gui/convert/homm5/gui_homm5_convert.py --headless `
  --game "D:\Heroes of Might and Magic V - Tribes of the East" `
  --out homm5/out/gui_run/sample --work homm5/out/gui_run/sample_work `
  --filter Imp --limit 5 --overwrite

# 全量（主会话执行；约 40+ 分钟，跑前确认 D: 剩余空间）
python -B gui/convert/homm5/gui_homm5_convert.py --headless `
  --game "D:\Heroes of Might and Magic V - Tribes of the East" `
  --out homm5/out/gui_run/delivery --work homm5/out/gui_run/work
```

退出码：0 = `PASS`，1 = 失败（`FAIL`），2 = 游戏目录无效。

## 6. 已知边界 / 未做

- 本 GUI 只出包 + 离线校验，**不部署**、不改 atom。
- 竞技场/地图静态物的 AABB 在世界坐标（~300 量级），CMS 与 BMA 一样保留大坐标；
  游戏内碰撞位置未做 A/B。
- HoMM5 `bin/effects/*` 粒子/FX 不在范围内，见
  `.trellis/spec/backend/kb-unsupported-features.md` §25。
- `batch_report.json` 中 `format=null` 的源桩（几何二进制为空）不产 CMS，
  逐条原因写在 `out/full/cms_report.json`；不猜盒。
- `restore_pruned_docs.py` 的 pak 路径是硬编码的；GUI 在 `h5_inventory.restore()`
  中复用同一个 `prune_extract.keep()` 规则但读用户选择的 pak，避免漂移。
