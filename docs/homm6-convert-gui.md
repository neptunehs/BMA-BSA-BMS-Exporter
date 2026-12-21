# gui/convert/homm6 — HoMM6 全流程转换 GUI

选一个 HoMM6 安装目录 → 选输出目录 → 点「开始转换」，自动完成
**扫描归档 → 解出模型 → 材质决策 → 抽贴图 → 转 BMA/BSA → 写清单**。
产物与 `homm6/delivery` 同构，可直接当交付包用。

- 入口：`gui/convert/homm6/gui_homm6_convert.py`
- 依赖：Python ≥ 3.10 + `numpy`（`requirements.txt`）；tkinter 随 CPython 自带
- 三语界面：中文 / English / Русский

```
python -B gui/convert/homm6/sync_lib.py      # 首次：把工具链复制进 lib/vendor/
python -B gui/convert/homm6/gui_homm6_convert.py
```

`lib/vendor/` 已经随包提供；只有在仓库里更新了 `homm6/tools/*`、`scripts/*` 或
`gui/bma-viewer/lib/*` 之后才需要重跑 `sync_lib.py`，`--check` 可检测漂移。

## 1. 界面字段

| 字段 | 说明 |
| --- | --- |
| 游戏目录 | 含 `Data1.orc` 的安装目录，**只读**，不会被写入 |
| 输出目录 | 生成 `object/high/new/` 与 `texture/New/` 的包根 |
| 工作目录 | 解包模型与中间 JSON；默认 `<输出目录>_work`，可随时删除 |
| 并行数 | 同时转换的单位数，默认 `CPU-1`（上限 8） |
| 缩放 | HoMM6 → KB 世界尺度，交付用 **2.0** |
| 环境图名 | 写进材质的 `texEnv`，默认 `envmap_homm6.dds`（现场烘焙，见 §3.5） |
| 允许写入非空目录 | 不勾选时，输出目录非空会先弹窗确认 |
| 保留工作目录 | 默认保留；删掉只会让下次重新解包 |

## 2. 十二个步骤

| # | 步骤 | 做什么 |
| --- | --- | --- |
| 1 | 准备 | 校验目录；把 `lib/vendor/` 按**原仓库布局**镜像到 `<工作目录>/run/` |
| 2 | 扫描归档 | 枚举全部 `.orc`，逐条读 `.gobj` 载荷并算 SHA256 |
| 3 | 解出模型 | 按选择结果写 `<run>/homm6/out/orc/object/high/new/<Name>.gobj`（逐字节校验） |
| 4 | 材质清单 | `mat_scan.py`：§3 材质槽 / 参数块 / 贴图角色 |
| 5 | 抽取贴图 | 按 stem 解析并写入 `<输出>/texture/New`（DDS 原样复制，TGA 转 DDS）；只抽 `.bma` 会消费的 `diff`/`spec`/`emis` 与无角色后缀的 albedo 兜底 |
| 6 | 烘焙环境图 | 用游戏自带 `texture/New/envmap.dds` 投影成 KB cubemap |
| 7 | 贴图统计 | `tex_stats.py`：luma / alpha 直方图（材质分类输入） |
| 8 | 材质决策 | `mat_plan.py`：逐材质 family / tex / blend / 双面 / 覆盖层 |
| 9 | 合成贴图 | `make_ghost_tex.py`：幽灵族 RGB=emis、A=diff alpha |
| 10 | 转换 BMA/BSA | 逐单位 `gobj_to_bma.py` + `gobj_to_bsa.py`（并行） |
| 11 | 校验 | 回读 `.bma` 汇总贴图引用，报告缺失 |
| 12 | 写出清单 | `manifest.json` + `convert_report.json` |

转换命令与已验证的 v4 交付完全一致：

```
gobj_to_bma.py <unit>.gobj --bones nodes --scale 2.0 --env envmap_homm6.dds \
    --plan out/material_plan.json --overlay-offset 0.01 --quiet --check -o <out>.bma
gobj_to_bsa.py <unit>.gobj --bones nodes --scale 2.0 --hide-scale-zero \
    --hide-bma <out>.bma -o <dir>
```

## 3. 输出

```
<输出目录>/
├── object/high/new/<Unit>.bma, <Unit>_<Clip>.bsa
├── texture/New/<Tex>.dds            （只含被 .bma 消费的角色：diff/spec/emis +
│                                      无后缀 albedo 兜底；另含 envmap_homm6.dds
│                                      与 *_ghostkb.dds）
├── manifest.json                    汇总：计数、设置、工具版本、缺失贴图
└── convert_report.json              逐单位结果 + 源归档清单 + 冲突明细
```

`manifest.json` 里的 `tool_versions` 是每个 vendored 模块的 SHA256，便于回溯
"这一包是哪版转换器出的"。

## 4. 源枚举策略（含 mod）

- 扫描**全部** `*.orc`：安装根目录，以及最多 3 层子目录（`Mods/…`）。
  没有硬编码归档数量 —— 加装 mod 归档会自动进入转换。
- 只接受 `.gobj` 且路径位于 `object/` 之下（mod 新增子树同样接受）。
- raw identity = 条目 basename 去扩展名（Unicode 原串精确分组）；
  safe name = `[^A-Za-z0-9_.-] -> _`（与 `gobj_to_bsa.safe()` 同一规则，
  否则 `.bma` / `.bsa` 无法按名配对）。
- 同一身份多份载荷时的优先级：
  `Data1 > Data18 > Data12 > Data8 > Data15 > Data16`，然后是其它
  `Data*.orc`（按编号），最后是 mod 归档（按名字）。**每一个冲突都会写进日志和
  `convert_report.json`**，不会静默丢弃。
- `Pet_Alma` 保持延后（Data15/Data16 载荷冲突，v4 任务已批准延后，
  见 `homm6/spec/gobj-format.md` §9.3），日志里会列出来。
- 两个不同 raw stem 映射到同一个 safe name 时，保留优先级高的一个，其余列进
  `collisions`。

## 5. 断点续跑

每个单位成功后会写 `<工作目录>/state/<Unit>.json`（源 SHA256 + BMA/BSA 的
SHA256）。再次运行且工作目录不变时，已完成且哈希未变的单位直接跳过 —— 中断后
重跑不会重做几千个单位。删除工作目录 = 从头开始。

## 6. 已验证 / 未验证

**已真机跑通**（2026-12-05，`D:\共享文件\Might and Magic Heroes VI`，全新工作目录）：

- 用 `selftest.py` 在真实安装上跑**完整 12 步**（归档扫描 / 解包 / 贴图抽取 /
  环境图烘焙全部走真实路径，不是桩化）：22 个 `.orc`、4564 条 `.gobj`、
  选出 2561 个单位；样本 6 个单位（`Assassin` / `Centaur` / `Celestial_upg` /
  `AbyssalWorm` / `Katsue` / `NecropolisFemaleMagicDeath`）全流程约 62 秒。
- 产出 **6 个 BMA + 全部 97 个 BSA 与 `homm6/delivery` 逐字节相同**。
- 22 个贴图里 20 个与 delivery 逐字节相同；`Assassin_emis.dds` 是 GUI 多抽的
  一张（见下）；`envmap_homm6.dds` 是现场烘焙，尺寸 / 格式 / 6 面一致，逐像素
  平均差 `1.82/255`、最大 `88/255` —— 这是 DXT1 编码器差异，不是投影错误。
- 归档扫描、贴图抽取、环境图烘焙三步都已在真实安装上跑过。

**为什么多出 `Assassin_emis.dds`**：旧 `tools/tex_extra.py` 只打开 7 个"贴图归档"
（`Data4/5/6/12/15/19/20`），这张图在 `Data18.orc`，所以 v4 交付里没有；GUI 索引
**全部** `.orc`，能抽到它。`.bma` 不引用它（Assassin 的 emis 亮度不够，材质决策
不用），多一个文件无害，所以 `selftest.py` 把它列为 `extra` 而不是失败。

**未验证**：游戏内表现 —— `homm6/delivery` 本身的游戏内状态仍是 `not_run`。

## 7. 已知边界

- **缺失贴图只报告不猜**：原版就有 19 个 `.bma` 引用的贴图在归档里不存在
  （14 个 Dungeon 英雄 `dynasty/texture/new/*`、`hmage.dds`、
  `skeleton_upgrade_spec.dds`、`plainsrock_diff.dds`、`plainsgarden_diff.dds`、
  `tiranocchar_diftext.dds`）。见 `manifest.json.textures.missing`。
- **不含粒子贴图**：`texture/New/particle/*` 由 `.fx` 引用，与模型材质链无关，
  不进交付（备用池见 `homm6/notes/06-texture-mapping.md` §18）。
- **松散文件不扫描**：只认 `.orc` 归档（游戏本身也只从归档加载）。
- **只写 BMA/BSA**：不生成 `.atom`、不部署到游戏目录。

## 8. 常见错误

| 现象 | 原因 / 处理 |
| --- | --- |
| `lib/vendor/ is missing` | 跑一次 `python -B sync_lib.py` |
| `numpy is missing` | `pip install numpy` |
| `no .orc archive in <dir>` | 选错目录；应选含 `Data1.orc` 的那一层 |
| `output directory is not empty` | 勾「允许写入非空目录」，或换空目录 |
| 某单位 `BMA_FAIL` / `BSA_FAIL` | 看 `<工作目录>/logs/<Unit>.log`，通常是个别 mod 资源格式异常 |
| 某单位 `UNDECODABLE` | 动画键缺 `PROP(id=4)` 缩放，转换器**拒绝**写定格动画（`gobj-format.md` §9.8） |

## 9. 维护

```bash
python -B gui/convert/homm6/sync_lib.py --check   # 0 = 与仓库一致
python -B gui/convert/homm6/sync_lib.py           # 重新复制

# 真机端到端自检（无 GUI；跑真实 12 步，可选对比交付包）
python -B gui/convert/homm6/selftest.py --game "<安装目录>" \
    --compare homm6/delivery
```

`selftest.py` 默认样本就是 §6 的 6 个单位，可用 `--sample A,B,C` 换；退出码
`0` = 通过、`1` = 有真实差异、`2` = 流程抛异常。没有 `--compare` 时只跑流程并
检查内部计数 / 贴图审计，所以 `homm6/` 删掉后仍然可用。

`lib/vendor/` 是**逐字节复制**，不要在里面手改：`--check` 会把本地修改报成
`vendored file was edited locally`，`gui/` 与主 pipeline 的漂移也就藏不住了。
发布副本（`homm6/tools/` 不在上层）里 `--check` 会自动退化为只校验
`lib/vendor/` 与它自己的 `MANIFEST.json`，输出
`[OK] lib/vendor/ matches its MANIFEST`，独立拷贝也能自检。
