# BMS（.bms）

> 静态网格容器：保存顶点、索引、材质与可选的阴影几何，不含骨架与蒙皮权重。

## 概述

- **用途**：存放不参与蒙皮的静态网格（道具、建筑、植被、场景装饰）。文件由若干带标签的段顺序拼接，读取端按标签定位，不依赖固定偏移。
- **适用**：King's Bounty: Crossworlds。文件版本取值 `0x00040005`（v5）、`0x00040006`（v6）、`0x00040007`（v7）、`0x00040008`（v8）。版本决定材质段布局，以及片段记录是否含额外字段。
- **字节序**：小端。整型与浮点按 x86 布局直接存放，浮点以其 32 位位型写入。
- **对齐**：无对齐填充，所有字段紧邻。
- **字符串**：统一为 `u32 长度` + `长度` 个字节 + `1 B NUL`，长度不含 NUL。
- **相关格式**：蒙皮网格为 BMA，动画为 BSA。BMS 与 BMA 共用同一套段标签体系，差异仅在标签变体、顶点格式与骨架相关段。

---

## 术语

| 术语 | 含义 |
|------|------|
| 段 | 由 4 字节标签开头的一段数据，是文件的组成单位 |
| 标签 | 段名 ASCII 串的 32 位哈希，用于定位与校验段边界 |
| 片段 | `MeshFragments*` 中的一条记录，对应一次绘制 |
| 组 | 与片段同义，一个组带一条材质 |
| 材质槽 | 片段记录中的下标，指向 `MeshMaterials` 的第几条材质 |
| 层 | bit3 置位时同一网格的 12 份顶点/索引副本，层 0 为本体 |
| `ps` | 顶点第 4 个 s16，存 `(int)scale` 的截断值 |
| `mainscale` | 头部浮点 scale，仅 adaptive 文件存在 |
| VFMT | 顶点格式编号（1 / 3 / 5 / 7），不是字节数 |
| tiled | bit1 置位，使用 `*Tiled` 标签变体 |
| adaptive | bit29 置位，头部含 `mainscale` 字段 |

---

## 文件结构

| # | 段 | 标签值 | 出现条件 |
|---|----|--------|----------|
| 1 | FileHeader | — | 恒有 |
| 2 | MeshHeader | `0x0000A34B` | 恒有 |
| 3 | MeshMaterials | `0x0005535B` | 恒有 |
| 4 | MeshFragmentsStatic / MeshFragmentsTiled | `0x010C4ECB` / `0x008A6ECB` | 恒有，二选一 |
| 5 | MeshVerticesStatic / MeshVerticesTiled | `0x00867C6B` / `0x00456C6B` | 恒有，与第 4 段同步选择 |
| 6 | MeshIndices | `0x000141FB` | 恒有 |
| 7 | ShadowGeometry、ShadowIndexBuffer、ShadowVertexBuffer、ShadowFragments | `0x000AA057`（ShadowGeometry） | 可选，四段成套出现 |
| 8 | AttachPoints | `0x0002DFE1` | 可选，位于文件尾 |

- 标签变体由 `flags` 的 bit1（`0x02`，tiled）选择：置位用 `*Tiled`，清位用 `*Static`。
- 静态网格不含 `Skeleton2` 段，也不含 `MeshBoneBoxes` 段；这两段只出现在蒙皮文件中。
- 各段的计数域之后紧跟该段数据，段间无填充；第 6 段之后是尾部（阴影段与 `AttachPoints`），尾部之外不允许有残余字节。

---

## 段布局通则

每个段都是 `4 字节标签` + 段数据的组合。标签是段名 ASCII 串（不含 NUL）先转小写、再按循环移位异或得到的 32 位哈希，因此大小写不敏感；读取端可以校验标签来确认自己停在正确的边界上。

| 段类型 | 结构 |
|--------|------|
| 计数型 | `label` + `u32 count` + `count` 条定长记录 |
| 变长型 | `label` + `u32 count` + 连续变长条目（材质条目） |
| 整块型 | `label` + 定长块（`AttachPoints` 为 320 B） |

- 段顺序固定，不允许重排或插空。
- 标签就是段边界：读取端按标签推进，不依赖前一段的长度去跳转。
- 遇到无法识别的标签时终止解析，把剩余字节视为尾部或损坏。
- 段内的计数值与段长必须互相印证；只信计数不看段长会读到相邻段。

---

## 文件头

| Offset | Size | Field | 说明 |
|--------|------|-------|------|
| 0x00 | u32 | version | `0x00040008` / `0x00040007` / `0x00040006` / `0x00040005` |
| 0x04 | u32 | label_MeshHeader | `hash("MeshHeader") = 0x0000A34B` |
| 0x08 | u32 | flags | 见下表 |
| 0x0C | u32 | mainscale | 浮点位型，**仅当 `flags & 0x20000000` 时存在** |

`flags` 位定义：

| 位 | 值 | 含义 |
|----|----|------|
| bit0 | `0x01` | 蒙皮。BMS 必须为 0；为 1 时文件按 BMA 解析 |
| bit1 | `0x02` | tiled。选择 `MeshFragmentsTiled` / `MeshVerticesTiled` 标签变体 |
| bit3 | `0x08` | 分层。顶点段与索引段各存 12 层，见「分层顶点/索引数组」 |
| bit29 | `0x20000000` | adaptive。置位时头部存在 `mainscale` 字段 |

**头长度随 adaptive 位变化**：`flags & 0x20000000` 清位时不存在 `mainscale`，`flags` 之后立即是下一段的标签（文件头 12 字节）；置位时多 4 字节 `mainscale`（文件头 16 字节）。读取端先读 12 字节，再按 adaptive 位决定是否多读 4 字节。

常见取值组合：

| flags | 含义 |
|-------|------|
| `0x00000000` | 静态、非 tiled、单层、非 adaptive |
| `0x00000002` | 静态、tiled |
| `0x00000008` | 静态、12 层 |
| `0x20000000` | 静态、adaptive（头含 `mainscale`） |
| `0x20000002` | adaptive + tiled |
| `0x20000008` | adaptive + 12 层 |

---

## 与 BMA 的关键差异

| 项目 | BMS | BMA |
|------|-----|-----|
| 骨架段 `Skeleton2` | 无 | 有 |
| `MeshBoneBoxes` 段 | 无 | 有（version > `0x00040002`） |
| 片段标签 | `MeshFragmentsStatic` / `MeshFragmentsTiled` | `MeshFragmentsSkinned` |
| 顶点标签 | `MeshVerticesStatic` / `MeshVerticesTiled` | `MeshVerticesSkinned` |
| 顶点格式 | VFMT 1（16 B）/ VFMT 5（24 B） | VFMT 3（24 B）/ VFMT 7（32 B） |
| 骨骼索引与权重 | 无 | 每顶点 4 个索引 + 4 个权重（打包在一个 DWORD） |
| 位置编码 | `raw = (1+coord) * scale / 2` | `raw = coord * scale` |
| 法线解码 | `b / 127.5 - 1.0` | 同 |
| 组 | 可多组 | 可多组（按绘制批次划分，不按身体区域） |
| 阴影段 | 可选 | 可选 |

---

## 顶点格式

静态网格使用两种顶点格式，由片段记录的 VFMT 选择。两者位置、法线、UV 的编码规则相同，VFMT 5 额外携带一对切线分量。

### 通用解码规则

| 字段 | 存储 | 解码 |
|------|------|------|
| 位置 xyz | 3 × s16 | `coord = 2 * raw / scale - 1`（静态网格；`scale` 见下节） |
| 位置 w | s16 | `ps`，存 `(int)scale` 的截断值；非 adaptive 写 0；不参与 GPU 解码 |
| 法线 | 4 × u8 | `n = b / 127.5 - 1.0`，逐分量；第 4 字节为填充，读取时忽略 |
| UV | 2 × s16 | `u = raw / 2048.0`，`v = raw / 2048.0` |

UV 缩放常量固定为 2048。原版存在 UV 远大于 1 的平铺贴图（可达 26 以上），因此打包时**不得**做小数折叠（`u % 1.0`）：顶点声明为 SHORT2（有符号），采样寻址为 WRAP，折叠会破坏跨越 0/1 边界的三角形。

### VFMT 1 — 紧凑位置（16 B/顶点）

```
0x00  s16  pos_x
0x02  s16  pos_y
0x04  s16  pos_z
0x06  s16  pos_w
0x08  u8   normal_x
0x09  u8   normal_y
0x0A  u8   normal_z
0x0B  u8   normal_pad
0x0C  s16  uv_u
0x0E  s16  uv_v
```

### VFMT 5 — 带切线的位置（24 B/顶点）

| Offset | Size | Field | 说明 |
|--------|------|-------|------|
| 0x00 | s16 | pos_x | 同 VFMT 1 |
| 0x02 | s16 | pos_y | |
| 0x04 | s16 | pos_z | |
| 0x06 | s16 | pos_w | 同 VFMT 1 |
| 0x08 | u8 | normal_x | 同 VFMT 1 |
| 0x09 | u8 | normal_y | |
| 0x0A | u8 | normal_z | |
| 0x0B | u8 | normal_pad | |
| 0x0C | 3×u8 + 1 pad | tangent_s | D3DCOLOR，按法线同一规则解码 |
| 0x10 | 3×u8 + 1 pad | tangent_t | 同上 |
| 0x14 | s16 | uv_u | 同 VFMT 1 |
| 0x16 | s16 | uv_v | 同上 |

`0x0C` 与 `0x10` 各是一个 4 字节的 D3DCOLOR 分量（3 个无符号字节 + 1 个填充字节），不是 4 个独立的 s16；第 4 个字节不参与解码。

### GPU 端顶点声明

| VFMT | 步长 | 声明 |
|------|------|------|
| 1 | 16 | `0 SHORT4 POSITION0`、`8 D3DCOLOR NORMAL0`、`12 SHORT2 TEXCOORD0` |
| 5 | 24 | `0 SHORT4 POSITION0`、`8 D3DCOLOR NORMAL0`、`12 D3DCOLOR NORMAL1`、`16 D3DCOLOR NORMAL2`、`20 SHORT2 TEXCOORD0` |

### 位置解码常量

GPU 端每个网格上传一组位置解码常量（由头部 `mainscale` 决定）：

| 分量 | 值 | 作用 |
|------|----|------|
| 0 | `0.0` | xyz 偏置 |
| 1 | `1.0` | w 偏置 |
| 2 | `1.0 / mainscale` | xyz 缩放 |
| 3 | `2.0` | 保留，位置解码不使用 |

```
pos.xyz = raw.xyz * (1 / mainscale) + 0.0
pos.w   = raw.w   * 0.0            + 1.0  = 1.0
```

即 GPU 端只做 `raw / mainscale`。静态网格的 `2×` 缩放与 `-1` 平移由每次 draw 的模型矩阵承担，该矩阵前三行为 `(2, 0, 0, -1)`、`(0, 2, 0, -1)`、`(0, 0, 2, -1)`。因此**文件内**的位置编码是 `(1+coord) * scale / 2`，与 GPU 端的单一除法不矛盾：两层合起来才还原 `coord`。

---

## 位置量化与 adaptive scaling

位置以 3 个 s16 存储，量化尺度由 `scale` 决定。adaptive 位只决定 `scale` 的来源，不改变编码式。

### scale 的来源

| 条件 | `scale` |
|------|---------|
| `flags & 0x20000000` 置位 | 头部 `mainscale`（浮点） |
| 清位 | `512.0`（头部无该字段） |

每个顶点第 4 个 s16（`ps`）存 `(int)scale` 的截断值。读取端的取值规则是 `scale = ps if ps else mainscale`：adaptive 文件 `ps == (int)mainscale`，非 adaptive 文件 `ps == 0`，回落到 512。

### 编码与解码

```
clamp_s16(v) = min(32767, max(-32768, v))

pack_static(coord, scale)   raw = clamp_s16(int((1.0 + coord) * scale * 0.5 + 0.5))
pack_static_512(coord)      raw = clamp_s16(int((1.0 + coord) * 256.0 + 0.5))
unpack_static(raw, scale)   coord = 2.0 * raw / scale - 1.0
```

- 静态网格（BMS）的两种 flags 使用**同一条编码**：adaptive 与 non-adaptive 只差 `scale` 的取值，编码式相同。
- 蒙皮网格（BMA）用另一条编码：`raw = clamp_s16(int(coord * scale))`，解码 `coord = raw / scale`。两种网格的文件编码不同，不能互用。
- 解码不做 clamp：原版静态文件的 `raw` 可越出名义范围，最小可达约 `-0.8 × scale`，因此不要假定 `raw ∈ [0, scale]`。
- 写出 4 个 s16 时按有符号 16 位截断；`ps` 写入 `int(scale) & 0xFFFF`。

### 自适应 scale 计算

```
scale = TARGET_MAX / max_abs
scale = min(scale, 65535, 65534 / (1 + max_abs))
scale = max(scale, 100)
```

上界 `65534 / (1 + max_abs)` 保证最大 raw（`(1 + max_abs) * scale / 2`）不超出 s16；下界 100 避免过小的 scale 放大量化误差。

### 载入期的 `ps` 改写

| 条件 | 行为 |
|------|------|
| `flags & 0x08` 清位 | 载入阶段把每个顶点的 `ps` 就地改写为 `(short)(int)mainscale` |
| `flags & 0x08` 置位 | 跳过改写，磁盘上的 `ps` 原样保留 |

- 非分层文件中磁盘上的 `ps` 在载入时会被 `mainscale` 覆盖，因此写入值不影响渲染；原版非 adaptive 文件写 `0`，读取端在 `ps = 0` 时回退 `mainscale`。分层文件的层 0 保留磁盘值，不得依赖这条覆盖规则。
- 改写只影响 `ps`（记录内 `+6`），不触碰 `xyz` 与属性字节。

---

## 分层顶点/索引数组（flags bit 3）

`flags & 0x08` 置位时，第 5、6 段各存 12 层：

```
layers = ((flags & 0x08) ? 0xB : 0) + 1        # 12 或 1
```

| 项 | 公式 |
|----|------|
| 顶点段字节数 | `vert_count × fmt_size × layers` |
| 索引段字节数 | `idx_count × 2 × layers` |

- 层 0 在最前，其后逐层连续存放，每层长度相同。
- **层 0 即网格本体**：其索引值域为 `[0, vert_count - 1]`。
- 索引层的词序列满足 `layer[L] = layer[0] + L × vert_count`。
- 层 L 的顶点记录与层 0 只有记录内 `+6`（第 4 个 u16，即 `ps`）不同，差值为 `+4 × L`；其余字节逐字节相同。
- 分层只出现在 `.bms` 中，不出现在 `.bma` 中。

### 布局示意

```
MeshVerticesStatic      label
u32                     vert_count
layer 0                 vert_count × fmt_size
layer 1                 vert_count × fmt_size
...
layer 11

MeshIndices             label
u32                     idx_count
layer 0                 idx_count × 2
...
layer 11
```

层与层之间没有标签、没有分隔、没有对齐填充；层数只由 `flags` bit3 决定。

读取端只解层 0，读完后分别跳过 `(layers - 1) × vert_count × fmt_size` 与 `(layers - 1) × idx_count × 2` 字节。写出端**只写 1 层并清除 bit3**：声明 12 层而实际只有 1 层，会让读取端按 12 层读过界。层 1..11 在转换中不保留。

---

## 片段（组）记录

`MeshFragments*` 段后接 `u32` 片段数，随后是连续记录，无填充。

| Offset | Size | Field | 说明 |
|--------|------|-------|------|
| +0x00 | u32 | VFMT | 1 / 3 / 5 / 7；决定本组顶点步长与属性布局 |
| +0x04 | u32 | material slot | 材质槽 id，对应 `MeshMaterials` 中的条目序号 |
| +0x08 | u32 | index offset | 该组索引在索引表内的起始索引 |
| +0x0C | u32 | index count | 该组索引数，与 `MeshIndices` 的计数域一致 |
| +0x10 | u32 | extra | **仅** `version ≥ 0x00040007` 且非 tiled 时存在 |

- 记录长度：16 字节；满足上表条件时为 20 字节。
- `0x60B` 是运行时结构体的步长，**不是**文件内的记录长度，不要用它计算偏移。
- VFMT 是"格式编号"而不是字节数：1 → 16 B，3 → 24 B，5 → 24 B，7 → 32 B。写入端应按编号选步长，不要直接把编号当长度用。

---

## 索引数组

`MeshIndices` 段紧跟顶点段：

| 项 | 说明 |
|----|------|
| 计数域 | 标签后的 `u32`，为索引总数 |
| 数据 | `count` 个 `u16`，层 0 在最前 |
| 分组 | 片段记录的 `index offset` / `index count` 指出本组区间 `[offset, offset + count)` |
| 值域 | `[0, vert_count - 1]` |
| 一致性 | 各组 `index count` 之和等于计数域 |
| 分层 | 字节数 `count × 2 × layers`，层间规则与顶点段相同 |

- 索引为无符号 16 位，因此 `vert_count` 不得超过 65536；超出时按组拆分。
- 每组的索引数应为 3 的倍数，组的顺序即绘制顺序。
- 单个文件内各组的索引区间互不重叠，且合计覆盖整个索引表。

---

## 材质段

材质段按文件版本走两套完全不同的布局。段内条目变长且没有分隔符，长度信息全部位于条目内部。

### 版本分支

| 版本 | 布局 | `v21` | type-5 值尺寸 |
|------|------|-------|----------------|
| `0x00040005`（v5） | 固定位置结构，无 key | 无 | 20 B |
| `0x00040006`（v6） | key-value | 无 | 80 B |
| `0x00040007`（v7） | key-value | 有，= 参数个数 | 20 B |
| `0x00040008`（v8） | key-value | 有，= 参数个数 | 32 B |

`MeshMaterials` 段首为 `u32` 组数，随后逐条材质条目。版本 ≤ `0x00040005` 与 ≥ `0x00040006` 走两套完全不同的解析路径，**不能混用**：v5 文件里写 key-value 条目会让长度域解出垃圾值并触发越界读，v6+ 文件里写 v5 固定结构会让后续段全部失步。

### 段内布局

```
MeshMaterials                 0x0005535B
  u32  group_count
  entry[0]                     组 0 的材质条目
  entry[1]                     组 1 的材质条目
  ...
MeshFragmentsStatic           0x010C4ECB     ← 材质段在此结束
```

- 材质条目没有长度域，也没有分隔符：读取端只能靠条目内部的字符串长度与参数类型逐个消费。
- 因此条目内部任一长度错误都会直接吞并后续条目，最终把 `MeshFragments*` 标签读成普通字节。

### 组与材质的对应

| 关系 | 规则 |
|------|------|
| 组数 | `MeshMaterials` 的组数与片段数一致，每组一条材质条目 |
| 材质引用 | 片段记录的 `material slot` 是材质条目下标（0 起） |
| 绘制顺序 | 组顺序即绘制顺序 |
| 材质槽 | 单组文件的 `material slot` 为 0 |

重排组时材质条目必须同步重排，否则组会引用到别的材质。

### v6+ 条目结构

```
u32   key_len
char  key[key_len]
u8    0x00
u32   name_len            # 材质名长度，可为 0
char  name[name_len]      # 通常为空
u8    0x00
u8    fixed[56]           # 56 B 固定块
u32   v21                 # 仅 version >= 0x00040007
param params[v21]
```

示例（带非空材质名）：

```
09 00 00 00  6b 5f 64 69 66 66 75 73 65 00        # key = "k_diffuse"
0a 00 00 00  62 75 73 68 64 65 61 64 30 31 00     # name = "bushdead01"
d9 00 00 00  ...                                   # 56 B 固定块
```

空 name 时 `name_len = 0`，`name` 长度为 0，NUL 紧接 56 B 固定块。

### 参数条目

| 顺序 | 字段 | 类型 |
|------|------|------|
| 1 | `key_len` | u32 |
| 2 | `key` | char[`key_len`] |
| 3 | 终止符 | u8，`0x00` |
| 4 | `type` | u32 |
| 5 | `value` | 依 `type` |

| type | 含义 | 值长度 |
|------|------|--------|
| 0 | shader 条目（仅首条） | 56 B 固定块 |
| 2 | 单个 float | 4 B |
| 3 | 16 B 原始常量/向量（如 `cColor`、`vCameraPos`、`vTex0`、`fogInfo`） | 16 B |
| 4 | 4 个 float（颜色、常量） | 16 B |
| 5 | 纹理生成参数（`tg*`） | v6 80 B / v7 20 B / v8 32 B |
| 6 | 字符串（贴图名） | `4 + len + 1` |

条目长度 = `4 + key_len + 1 + 4 + 值长度`。例如 18 字符贴图名的 type-6 条目为 `4+18+1+4+23 = 50` 字节。

### v21 字段

`version ≥ 0x00040007` 时，56 B 固定块之后必须先写一个 `u32 v21`，其值等于**紧随其后的参数条目个数**。原版 v7/v8 文件全部满足该等式（例如 `k_diffuse` 的 `texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse` 为 5）。

省略 `v21` 会让读取端把第一个参数条目的 `key_len` 当作 `v21`，随后从 key 中间开始遍历参数，材质段的消费字节数与实际不符，`MeshFragments*` 标签随之错位，最终读到垃圾片段数并挂起。

### type-5 值尺寸

| 版本 | 尺寸 | 形态 |
|------|------|------|
| v6 | 80 B | 原始 blob |
| v7 | 20 B | 5 个 u32 |
| v8 | 32 B | 8 个 u32 |

把 v6 的 80 B blob 写进 v8 文件同样会让材质段失步。type-5 的尺寸只由版本决定，与 shader 族无关。

### v5 固定结构

版本 ≤ `0x00040005` 的条目没有字符串 key，全部字段按位置排列。

| # | Field | 类型 | 长度 | 原版取值（示例） |
|---|-------|------|------|------------------|
| 1 | S1 | len-prefixed string | 4 + len + 1 | `""` |
| 2 | S2 | len-prefixed string | 4 + len + 1 | `"archer_diff.tga"` |
| 3 | S3 | len-prefixed string | 4 + len + 1 | `"none"` |
| 4 | S4 | len-prefixed string | 4 + len + 1 | `"none"` |
| 5 | S5 | len-prefixed string | 4 + len + 1 | `"none"` |
| 6 | S6 | len-prefixed string | 4 + len + 1 | `"none"` |
| 7 | v25 | u32 | 4 | `2` |
| 8 | v7a | u32 | 4 | `0` |
| 9 | v7b | u32 | 4 | `0` |
| 10 | v7c | u32 | 4 | `0` |
| 11 | v8 | float | 4 | `1.0` |
| 12 | v9 | float | 4 | `1.0` |
| 13 | v10 | float | 4 | `1.0` |
| 14 | v11 | float | 4 | `0.2117647` |
| 15 | v12 | float | 4 | `0.2117647` |
| 16 | v13 | float | 4 | `0.2117647` |
| 17 | v14a | u32 | 4 | `0` |
| 18 | v14b | u32 | 4 | `0` |
| 19 | v15 | u32 | 4 | `0` |
| 20 | v24 | float | 4 | `1.0` |
| 21 | v26 | u32 | 4 | `128` |
| 22 | v27 | u32 | 4 | `0` |
| 23 | v28 | u32 | 4 | `0` |
| 24 | v29 | u32 | 4 | `0` |
| 25 | v30 | u32 | 4 | `0` |
| 26 | v31 | u32 | 4 | `0` |
| 27 | v16 | blob | 20 | 5 个 0 u32 |
| 28 | v17 | blob | 20 | 5 个 0 u32 |

- 字段 7 原版写 `2`，字段 21 写 `128`。
- 字段 27/28 的 blob 在版本 ≥ `0x00040008` 时为 8 个 u32（32 B），低于该版本为 5 个 u32（20 B）。
- 长度核算：6 个字符串 61 B + 22 个固定字段 80 B + 两个 blob 40 B = 181 B。
- 字符串长度域**不做上限检查**：读取端直接按文件中的长度读 `len + 1` 字节。写入时必须保证长度等于实际字节数，否则会越界读。
- 该布局适用于版本 `0x00040002`..`0x00040005`。版本低于 `0x00040002` 使用更短的分支（5 个字符串、更少 DWORD），不属于 BMS 的版本范围。

#### v5 材质块字节示例

```
00 00 00 00 00                                      # S1: len=0，仅 NUL
0F 00 00 00 61 72 63 68 65 72 5F 64 69 66 66 2E 74 67 61 00   # S2: "archer_diff.tga"
04 00 00 00 6E 6F 6E 65 00                          # S3: "none"
04 00 00 00 6E 6F 6E 65 00                          # S4
04 00 00 00 6E 6F 6E 65 00                          # S5
04 00 00 00 6E 6F 6E 65 00                          # S6
```

| 部分 | 内容 | 字节 | 累计 |
|------|------|------|------|
| S1 | 空串 | 5 | 5 |
| S2 | `archer_diff.tga`（15 字符） | 20 | 25 |
| S3–S6 | `none`（各 4 字符） | 9 × 4 | 61 |
| 字段 7–28 | 22 个固定字段 | 80 | 141 |
| v16 | 5 个 0 u32 | 20 | 161 |
| v17 | 5 个 0 u32 | 20 | 181 |

空串也要写满 `4 + 0 + 1 = 5` 字节，不能省略长度域或终止符。

### 材质模板

BMS 与 BMA 共用同一张 22 个原生族的参数表；完整的族清单、参数顺序、`vt` 与 stage 绑定见 [BMA 材质段](./bma-material-format.md)。本节只列两个最常用的模板。

`type` 为 0 的首条目决定该材质块使用哪种模板，模板特征值位于 56 B 固定块内：

| 模板 | DWORD[0] | DWORD[3] |
|------|----------|----------|
| `k_diffuse` | `0x00008600` | `0x00000200` |
| `k_specularenvspecmask` | `0x00008000` | `0x00000300` |

切换模板时保留固定块中的 DWORD 9–12（颜色/常量区），不要用另一族的默认值覆盖。

#### `k_diffuse`（6 条目）

| # | key | type | value |
|---|-----|------|-------|
| 1 | `k_diffuse` | 0 | 56 B 固定块 |
| 2 | `texDiffuse` | 6 | 漫反射贴图名 |
| 3 | `cLuminosity` | 4 | 4 个 float |
| 4 | `cDiffuse` | 4 | 4 个 float |
| 5 | `fShadowTransp` | 2 | 1 个 float |
| 6 | `tgDiffuse` | 5 | tg blob（尺寸按版本） |

`v21 = 5`（`k_diffuse` 键之后有 5 个参数条目）。

#### `k_specularenvspecmask`（11 条目）

| # | key | type | value | 原版取值示例 |
|---|-----|------|-------|--------------|
| 1 | `k_specularenvspecmask` | 0 | 56 B 固定块 | `DWORD[0]=0x00008000`、`DWORD[3]=0x00000300` |
| 2 | `texDiffuse` | 6 | 贴图名 | `alchemist_diff.dds` |
| 3 | `texSpecular` | 6 | 贴图名 | `alchemist_mask_spec.dds` |
| 4 | `texEnv` | 6 | 立方环境贴图名 | `cubenv_silver.dds` |
| 5 | `cLuminosity` | 4 | 4 个 float | `[0.078, 0.078, 0.078, 1.0]` |
| 6 | `cDiffuse` | 4 | 4 个 float | `[1, 1, 1, 1]` |
| 7 | `cSpecular` | 4 | 4 个 float | `[0.6, 0.6, 0.6, 0.6]` |
| 8 | `cEnv` | 4 | 4 个 float | `[1, 1, 0.6, 1]` |
| 9 | `fShadowTransp` | 2 | 1 个 float | `1.0` |
| 10 | `tgDiffuse` | 5 | tg blob（尺寸按版本） | v6 为 80 B |
| 11 | `tgSpecular` | 5 | tg blob（尺寸按版本） | v6 为 80 B |

- `v21 = 10`（键之后有 10 个参数条目）。
- 条目顺序固定，**不可省略任何条目**：读取端按固定顺序推进，少一条就会把后续字节当作本条目的值。
- 条目本身是变长的（贴图名长度不同），因此块长度不固定；顺序与 type 恒定。
- 原版文件中该模板的材质块均为 v6（版本 `0x00040006`）；写入 v7/v8 时仍按版本规则补 `v21` 与对应 type-5 尺寸。

#### 旧材质名（别名）

BMS 的原版材质里还出现两个不带 `k_` 前缀的旧名：

| key | 参数表 | 处理 |
|-----|--------|------|
| `specularenv` | 与 `k_specularenv` 的 10 条参数逐项相同 | 视作 `k_specularenv` 的别名，保留原 key 写回 |
| `diffuseenv` | 7 条：`texDiffuse`、`texEnv`、`cLuminosity`、`cDiffuse`、`cEnv`、`fShadowTransp`、`tgDiffuse` | 独立参数表；固定块用 `DWORD[0] = 0x00008000` |

其余旧名（`diffusecolor`、`diffuseenvmask`、`gloss`、`parallax` 等）没有可用的参数表，遇到时按未知模板处理：保留原始字节或直接拒绝写入，不要推测参数数量。

### 材质写入约束

- 每个材质块必须以 `type` 为 0 的 shader 条目开头，且其 56 B 固定块内容有效；缺少该条目会触发空指针解引用。
- `v21`、type-5 尺寸、v5 固定结构三者必须与文件版本一致。
- 材质的字节总长必须自洽：读取端按条目内部长度逐个消费，任何一处长度错误都会让后续段错位。
- v5 文件必须写固定结构；保留原始材质字节是往返 v5 文件最安全的方式。

---

## 尾部结构

索引段之后是可选的阴影几何与可选的 `AttachPoints`，两者都不影响主网格的顶点与索引布局。

### 阴影几何

阴影段位于索引段之后，成套出现，顺序固定：

| 段 | 内容 |
|----|------|
| `ShadowGeometry` | 标签 + 计数域 |
| `ShadowIndexBuffer` | 标签 + `u32` 索引数 + `u16` 索引数组 |
| `ShadowVertexBuffer` | 标签 + `u32` 顶点数 + 12 B 顶点记录 |
| `ShadowFragments` | 标签 + `u32` 片段数 + 96 B 记录 |

阴影顶点记录为 **12 字节**：

```
0x00  s16  x
0x02  s16  y
0x04  s16  z
0x06  u16  w      # (int)mainscale
0x08  u8[2] 未用
```

- 阴影段**不**分层：12 层规则不作用于阴影几何，`si_count` 通常等于主索引数（原版存在个别不等）。
- 阴影网格是独立的简化网格，顶点数通常少于主网格，**不得**假设 `sv_count == vert_count`。
- `ShadowFragments` 的计数是真实计数（原版多为 1，也存在 2），记录长度恒为 96 B。

### AttachPoints

`AttachPoints` 段位于文件最末：标签 `0x0002DFE1`，整段共 **320 字节**（标签 4 B + 其后 316 B），块内计数域为 9。该段不参与几何或材质解码，可按原字节保留。

该段可以缺省。缺少时，文件在索引段（有阴影段则在阴影段）之后直接结束，不保留任何残余字节。

---

## 读写不变量

- 标签必须与 `flags` 一致：tiled 置位时写 `*Tiled` 变体，否则写 `*Static`。
- 段长度必须与计数一致：顶点段 `vert_count × fmt_size × layers`，索引段 `idx_count × 2 × layers`。
- 层 0 的索引值域必须落在 `[0, vert_count - 1]`。
- 片段记录中的 `index count` 必须与 `MeshIndices` 的计数域自洽。
- 所有字符串的长度域必须等于实际字节数。
- 写出分层网格时必须清 bit3，且只写 1 层。
- 材质、尾部数据只能与来源文件配对复用；顶点数或索引数变化后不能沿用旧数据。
- 文件中不允许出现段间填充或段后残余字节。

---

## 精度与容差

| 项 | 存储 | 量化步长 | 说明 |
|----|------|----------|------|
| 位置 | 3 × s16 | `2 / scale` | 舍入误差不超过 `1 / scale`；`scale = 512` 时约 0.0039 |
| 位置范围 | s16 | — | `coord` 上限 `2 × 32767 / scale - 1`（`scale = 512` 时约 127） |
| 法线 | 3 × u8 | `2 / 255` | 角度误差约 0.8° |
| UV | 2 × s16 | `1 / 2048` | 超出 1 的 UV 合法，不要折叠 |
| 切线（VFMT 5） | 2 × 3 × u8 | 同法线 | 需在重建时重新计算 |

- 提高 `scale` 可以减小位置量化误差，但 `scale` 必须与顶点 `ps` 及头部 `mainscale` 一致。
- s16 饱和会削平超出范围的几何，而不是缩小它；写出前应先检查 `coord` 范围。
- 法线与切线是方向量，重算后需归一化；UV 与位置不需要归一化。

---

## 读取流程

1. 读 12 字节：`version`、`label_MeshHeader`、`flags`；校验标签。
2. `flags & 0x20000000` 置位 → 再读 4 字节 `mainscale`；否则 `mainscale = 512.0`。
3. `flags & 0x01` 置位 → 文件是蒙皮网格，静态网格读取路径应拒绝处理。
4. 读 `MeshMaterials`：组数 + 逐条材质，按 `version` 选择 v5 或 v6+ 分支。
5. 读 `MeshFragmentsStatic`（或 `Tiled`）：片段数 + 片段记录；`version ≥ 0x00040007` 且非 tiled 时每条记录多 4 字节。
6. 读 `MeshVerticesStatic`（或 `Tiled`）：顶点数 + `vert_count × fmt_size × layers` 字节。
7. 读 `MeshIndices`：索引数 + `idx_count × 2 × layers` 字节。
8. 若下一标签为 `ShadowGeometry`，依次读四个阴影段。
9. 若下一标签为 `AttachPoints`，整段共 320 字节（标签 4 B + 其后 316 B），跳过 316 字节即可到达文件末尾。
10. 校验已到文件末尾；有剩余字节说明某段的长度算错。

`fmt_size` 与 `layers` 分别来自片段记录的 VFMT 与头部的 bit3。任何一步的标签校验失败都应停止解析，而不是继续按偏移硬读。

---

## Common Mistakes

以下做法会写出错位的数据、让后续段失步，或在载入时挂起。

### VFMT 编号不是字节数

VFMT 是格式 id：1 → 16 B/顶点，5 → 24 B/顶点，3 → 24 B/顶点（BMA），7 → 32 B/顶点（BMA）。按 id 直接算步长会整体错位。

### 静态网格用了蒙皮的位置编码

静态网格的编码是 `(1 + coord) * scale / 2`，蒙皮网格是 `coord * scale`。两者混用会让所有位置缩放两倍并平移半个单位，网格贴地关系全错。写出端按网格种类选公式，与 adaptive 位无关。

### 材质块缺少 type-0 条目

材质块必须以 `type` 为 0 的 shader 条目开头。缺少该条目或其固定块无效时，引擎在解引用 shader 参数时崩溃。

### v5 文件写入 v6+ key-value 材质

v5 按固定位置结构解析，key 字节会被当成字符串长度：短则几十字节，长则数 GB，随后一次读出 `len + 1` 字节到固定大小的缓冲区，导致越界读并挂起。往返 v5 文件时保留原始材质字节。

### v7/v8 材质缺 `v21`

`v21` 必须紧跟 56 B 固定块，值等于后续参数条目数。缺失时读取端把第一个 `key_len` 当作 `v21`，从 key 中间开始遍历参数，材质段消费的字节数与实际不符，后续标签全部错位。

### v7/v8 的 type-5 尺寸写错

type-5 的值长度由版本决定：v6 80 B、v7 20 B、v8 32 B。尺寸写错会让材质段失步，症状与缺 `v21` 相同。

### 用 8 字节读阴影顶点

阴影顶点记录是 12 字节。按 8 字节读会每记录少读 4 字节，从第二条起全部错位，并凭空多出大量伪造顶点。

### 忽略分层标志

`flags & 0x08` 置位时，顶点段和索引段各存 12 层。按 1 层读会把层 1..11 的字节当作索引段或尾部，表现为缓冲区长度不足或静默的错误数据。写出时必须只写 1 层并清 bit3。

### 转换时无条件改写 flags

无条件设置 `0x20000000` 会给文件头加 4 字节 `mainscale`，其后所有段前移，并改变 `scale` 的取值。往返时应保留原文件的 `flags`；确实需要换编码时，重新计算全部顶点的量化值，不要只改标志位。

### UV 缩放或折叠

UV 缩放恒为 2048。使用别的缩放值会让贴图密度整体偏大或偏小。对 UV 做小数折叠（`u % 1.0`）会把平铺贴图压回单块，并破坏跨 0/1 边界的三角形。

### 材质与几何数据张冠李戴

材质字节、阴影段、尾部数据都是与具体文件绑定的。顶点数或索引数变化后继续沿用旧的保留数据，会让引擎按错误的尺寸读取。

---

## 与 BMA 的关系

BMS 与 BMA 使用同一套段标签与序列化结构，两者由 `flags` bit0（蒙皮）区分：

- bit0 清位 → 静态网格，跳过骨架段，使用 `MeshFragmentsStatic`/`MeshVerticesStatic`（或 `Tiled` 变体）。
- bit0 置位 → 蒙皮网格，读取骨架段，使用 `MeshFragmentsSkinned`/`MeshVerticesSkinned`。

因此同一套读取器可以按 bit0 分派两种文件，差异集中在骨架段、顶点格式与位置编码三处：静态网格没有骨骼索引与权重，位置编码为 `(1+coord) * scale / 2`，蒙皮网格为 `coord * scale`。材质段、片段记录、阴影段与尾部结构在两种文件中的含义相同。
