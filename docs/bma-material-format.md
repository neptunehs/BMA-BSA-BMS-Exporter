# BMA 材质段（.bma）

> `.bma` 文件里材质段的完整编码：条目结构、57 字节定长头、值类型、版本门控、原生材质族与选族规则。

## 概述

- **用途**：描述一个网格的每个绘制分组用哪套着色参数、哪几张贴图。材质段只存族名（着色器名）、固定渲染状态与按键名排列的参数项（贴图路径、颜色、UV 变换状态），**不含图像数据**。
- **适用**：King's Bounty: Crossworlds。文件版本字段决定条目布局与 type-5 载荷尺寸，取值 `0x00040005`..`0x00040008`（v5 / v6 / v7 / v8），各版本的差异见「版本门控」。
- **字节序**：小端（little-endian）。浮点为 IEEE-754 单精度。
- **相关格式**：`.bma`（容器、分组与顶点；分组记录的 `mat_id` 是本文材质的数组下标）、`.bms`（静态网格，材质段结构与本文相同，但第二个名字字段可存材质名）、`.bsa`（骨骼动画，不涉及材质）。

材质段是 `.bma` 段流中的第三段，标签为 `0x0005535B`（`MeshMaterials`），后面紧接分组段 `0x02238ECB`。两段之间没有长度字段，材质块必须逐条完整解析才能到达分组段。

---

## 在文件中定位

材质段不在固定偏移上，前面还有文件头与骨架段，长度都随模型变化：

```
[version : 4B]
[MeshHeader]
[Skeleton2]            ← 可选，条数随骨数变化
[MeshMaterials]        ← 本文范围
[分组段]
[顶点段]
[索引段]
[可选段 ...]
```

因此只能用「顺序走」的方式定位：校验 4 字节版本号 → 读并校验 `0x0000A34B` → 读完头部字段 → 若标志位要求骨架，按 `bone_count` 读完骨架记录 → 此时读到的 4 字节应等于 `0x0005535B`。

**不能在整个文件里搜 `0x0005535B`。** 顶点、索引、贴图路径字符串里都可能出现同样的 4 字节序列，命中位置未必是段首。同样的理由，也不能靠「搜 `k_diffuse`」来切材质块：族名是带长度前缀的普通字符串，模型数据里可能出现同名子串。

材质段起点确定后，段内的块边界只能靠逐条解析：跳着读会失去同步，而且失同步的表现往往落在几万字节之后（读到错误的分组标签或索引计数）。

一个可用的自检：解析完 `mat_count` 个材质块后，位置必须正好落在 `0x02238ECB`。若落点不匹配，回退到最近一个材质块起点，重新逐字节走一遍，不要凭偏移猜测。

---

## 材质段结构

```
[MeshMaterials : 4B = 0x0005535B]
[mat_count     : 4B  u32]
[材质块 × mat_count]
```

- `mat_count` 是材质块条数，也是分组记录里 `mat_id` 的上界。
- 每个材质块长度可变，块与块之间无填充、无对齐、无校验和。
- 段尾直接接下一段的 4 字节标签。

读取顺序：读 4 字节标签并校验 `0x0005535B` → 读 `mat_count` → 循环 `mat_count` 次解析材质块 → 结束时读取位置必须正好落在 `0x02238ECB` 上。只读族名就跳到下一块的做法会立刻错位。

### 材质块

一个材质块 = 一条**着色器条目** + 该族固定条数的**参数条目**。

```
着色器条目：
[u32 key_len][key : key_len 字节][0x00]
[u32 second_name_len = 0]
[0x00]
[定长头 56B]

参数条目 × N：
[u32 key_len][key : key_len 字节][0x00][u32 vt][payload]
```

- `key` 不含结束符，长度由 `key_len` 给出；`key_len` 之后固定跟一个 `0x00`。
- 着色器条目的 `key` 就是材质族名，例如 `k_diffuse`、`k_specularenvspecmask`、`k_diffuselumi`。原版资源里另有两个不带 `k_` 前缀的别名：`diffuse`（等价 `k_diffuse`）、`specular`（等价 `k_specular`）。切块时必须按块首的 `key_len` 前缀定位，不能假设键名一定带 `k_`。
- `second_name_len` 在 BMA 里必须为 `0`；它的空名字结束符就是定长块的第 0 字节。因此着色器条目的字节数恒为 `4 + key_len + 1 + 4 + 57`。读工具常把这 4 字节当作 `vt=0`、把其后 57 字节当作「type-0 载荷」，两种描述字节等价。
- 参数条目数 `N` 由族决定，不写在文件里；v7 / v8 的 `v21` 只是同一数值的副本（见「版本门控」）。
- 参数条目的 `vt` 必须等于该参数在族参数表里的类型 tag，不能自行填写（见「值类型」）。
- 在所有参数条目之后立即是下一个材质块，或段结束标签。

> 兼容性：`.bms` 里同一个 `second_name_len` 位置可以是非 0 的材质名（例如 `bushdead01`），那是合法字段，不是特殊块类型。处理 BMA 时写 0 并按空名解析；遇到非 0 值应报错，不要猜测后续布局。

### 参数按位置读取

参数条目的顺序不能随意调换，因为引擎按下标推进：第 *i* 条参数落到族参数表的第 *i* 项，键名文本只被读入缓冲区，**不参与选取**。这带来两个结论：

- 键名写错不会立刻报错，但值会落到别的参数上，表现为「改了颜色却影响高光」这类怪现象。
- 条目缺失或多余会直接改变后续长度计算，材质段立刻失同步。多写一条不会被跳过，少写一条也不会被补默认值。

因此键名必须与目标族参数表逐项一致，同时顺序也必须一致。写端应直接从参数表生成条目序列，不要手写键名列表。

### 解析伪代码

```python
def read_material(buf, pos, version, table):
    key_len = u32(pos); pos += 4
    key     = ascii_bytes(pos, key_len); pos += key_len
    expect(buf[pos] == 0); pos += 1

    second_len = u32(pos); pos += 4
    if second_len != 0:
        raise ValueError("BMA 材质名必须为空")

    fmt = table[key]
    fixed = buf[pos:pos + 57]          # 含定长块第 0 字节
    expect(fixed[0] == 0)
    pos += 57

    if version >= 0x00040007:
        v21 = u32(pos); pos += 4
        if v21 != fmt.count:
            raise ValueError("v21 与参数表长度不符")

    params = []
    for i in range(fmt.count):
        klen = u32(pos); pos += 4
        name = ascii_bytes(pos, klen); pos += klen
        expect(buf[pos] == 0); pos += 1
        vt = u32(pos); pos += 4
        if vt != fmt.tag[i]:
            raise ValueError("vt 与参数 tag 不符")
        value, pos = read_payload(pos, vt, version)
        params.append((name, value))
    return Material(key, fixed, params), pos
```

`read_payload` 的长度：`vt=2` → 4，`vt=3` → 16，`vt=4` → 16，`vt=5` → 按版本 80 / 20 / 32，`vt=6` → `4 + len + 1`。

### 材质与分组

材质段与分组段是两个独立的数组，通过下标关联：

- 分组记录的 `mat_id` 是材质数组下标，不是指针、不是名字。
- 一个材质可以被多个分组共用，所以通常 `mat_count` 小于分组数。
- 同一个模型的不同部位可以共用一个材质（例如整套盔甲一张贴图），也可以每个部位一份。
- 分组的 `mat_id` 必须小于 `mat_count`。越界不会崩在材质段，而是让该组索引到别的块或段外内存。
- 材质顺序不影响渲染结果，但会影响 `mat_id` 的取值。删除或插入材质时，所有 `mat_id` 大于该位置的组都要同步调整。

### 读取校验点

| 检查点 | 期望 |
|---|---|
| 段标签 | 等于 `0x0005535B` |
| `mat_count` | 与实际块数一致，且循环正好消耗完 |
| 族名 | 在参数表里存在（含 `diffuse` / `specular` 两个别名） |
| 第二名字长度 | 为 0 |
| 定长块首字节 | 为 `0x00` |
| `v21` | 仅在 `version >= 0x00040007` 时存在，且等于参数表长度 |
| 参数条数 | 等于参数表长度 |
| 参数键名 | 与参数表逐项一致 |
| 参数 `vt` | 与参数表 tag 逐项一致 |
| type-5 长度 | 与版本对应（80 / 20 / 32） |
| 段尾位置 | 正好落在 `0x02238ECB` |

任一检查失败都应在解析阶段抛出清晰错误，而不是继续读。继续读的代价是把错误推迟到几万字节之后，并且表现成无关段的结构损坏。

### 与 `.bms` 的差异

`.bms` 与 `.bma` 的材质段共用同一套条目框架与 `vt` 编码，差异集中在三处：

| 项目 | `.bma` | `.bms` |
|---|---|---|
| `second_name_len` | 恒为 0 | 可为材质名（如 `bushdead01`） |
| v5 固定结构 | 存在 | 存在 |
| 分组 / 顶点标签 | `MeshFragmentsSkinned` / `MeshVerticesSkinned` | `MeshFragmentsStatic` / `MeshVerticesStatic` 等 |

因此材质块的读写代码可以共用，但 BMA 侧必须把 `second_name_len != 0` 当作错误，BMS 侧必须保留并按长度读回材质名。把两者混为一谈的后果是：BMS 的命名材质会被误判成「模板格式块」而被拒绝，BMA 的合法块也会被错误地接受。

---

## 57 字节定长块

着色器条目在名字之后固定携带 57 字节。第 0 字节是第二个名字的空结束符，其后 56 字节是 14 个定长字段。

| 载荷偏移 | 长度 | 对象偏移 | 字段 | 类型 | 含义 |
|---|---|---|---|---|---|
| `[0]` | 1 | — | `second_name_nul` | u8 | 恒 `0x00` |
| `[1:5]` | 4 | `+0x14` | `alpharef` | u32 | alpha 裁切阈值 0..255，常用 128 |
| `[5:9]` | 4 | `+0x18` | `blend` | u32 | 混合模式 0..6（见下） |
| `[9:13]` | 4 | `+0x1C` | `reserved0` | u32 | 保留，写 0 |
| `[13:17]` | 4 | `+0x20` | `flags` | u32 | 渲染状态位（见下） |
| `[17:21]` | 4 | `+0x124` | `reserved1` | u32 | 保留，写 0 |
| `[21:25]` | 4 | `+0x128` | `reserved2` | u32 | 保留，写 0 |
| `[25:29]` | 4 | `+0x12C` | `opacity` | u32 | 不透明度 0..255，默认 255 |
| `[29:33]` | 4 | `+0x130` | `fade_min` | f32 | 闪烁下限 0..1 |
| `[33:37]` | 4 | `+0x134` | `fade_max` | f32 | 闪烁上限 0..1 |
| `[37:41]` | 4 | `+0x138` | `fade_jitter` | f32 | 每周期向下抖动幅度 0..1 |
| `[41:45]` | 4 | `+0x13C` | `period_min` | f32 | 随机周期下限（秒） |
| `[45:49]` | 4 | `+0x140` | `period_max` | f32 | 随机周期上限（秒） |
| `[49:53]` | 4 | `+0x144` | `elapsed` | f32 | 运行期：当前周期已过时间；文件写 0 |
| `[53:57]` | 4 | `+0x148` | `period_current` | f32 | 运行期：当前周期；文件写 0.1 |

「对象偏移」是对应字段在运行期材质对象里的落点，只用于对照文档与调试；文件里只有载荷偏移。

字段的常用初始值（`flags` 随族与资产而变，不在此列；`k_diffuse` 写端模板用 `0x2`，通用模板用 `0x3`）：

```
alpharef       = 128
blend          = 0
opacity        = 255
fade_min       = 0.0
fade_max       = 1.0
fade_jitter    = 0.2
period_min     = 1.0
period_max     = 2.0
elapsed        = 0.0
period_current = 0.1
```

定长块的尺寸是 57 字节，不是 60。写成 60 会让后续每一条参数条目偏移 3 字节。

### `flags`（`[13:17]`）

| 位 | 名称 | 置位含义 |
|---:|---|---|
| 0 | `two_sided` | 关闭背面剔除；清 0 时用全局默认的单面剔除 |
| 2 | `no_depth_write` | 不写深度缓冲 |
| 5 | `texgen_anim` | 每个 type-5 参数对象按时间推进 UV 变换 |
| 10 | `opacity_anim` | 每帧用 `fade_*` / `period_*` 曲线重算 `opacity` |

bit1 / bit4 / bit6 / bit9 也有消费者（渲染状态位与渲染队列），但语义尚未命名；读取时原样保留，写入时不得清零、不得重排。其余位保留。原版资源里可见的组合有 `0x2`、`0x3`、`0x42`、`0x200`、`0x201`、`0x202`、`0x203`、`0x240`、`0x440`，说明这些位互相独立。

`flags` 是唯一决定单/双面的字段，与族名无关：同一个族既会出现单面块，也会出现双面块。

### `blend`（`[5:9]`）

| 值 | 状态设置 | 效果 |
|---:|---|---|
| 0 | 关闭 alpha 混合 | 不透明 |
| 1 | 开启混合，ADD，`ONE` / `ONE` | 加算 |
| 2 | 开启混合，ADD，`SRCALPHA` / `ONE` | 加算（乘 alpha） |
| 3 | 开启混合，ADD，`SRCALPHA` / `INVSRCALPHA` | 标准 alpha 混合 |
| 4 | 开启混合，REVSUBTRACT，`ONE` / `ONE` | 反减 |
| 5 | 开启混合，REVSUBTRACT，`SRCALPHA` / `ONE` | 反减（乘 alpha） |
| 6 | 满足条件时关闭深度写入，其余同 3 | alpha 混合 + 不写深度 |

写入只接受 0..6。`blend != 0` 的材质进入透明队列，按距离排序绘制，这会让同一模型的绘制次数与顺序发生变化。

### 深度写入

`flags` bit2 置位时不写深度，清 0 时写。此外 `blend = 6` 在满足调用条件时会临时关闭深度写入，效果等同 bit2。两者同时出现不叠加。

不写深度时，同一组内的重叠面按绘制顺序互相覆盖，视觉上像「透视」，与 alpha 混合是两件事：混合改变颜色合成，深度写入只改变遮挡关系。

### `opacity` 与闪烁曲线

- `opacity` 是 0..255 的材质级不透明度，`255` 为不透明。
- `flags` bit10 为 0 时，`opacity` 直接取文件值，曲线字段不参与运算。
- `flags` bit10 为 1 时，每帧按下列顺序求值：
  1. 当前周期结束时，从 `[period_min, period_max]` 中随机取一个新周期写入 `period_current`，`elapsed` 清零；
  2. 一个周期内按三角波在 `[fade_min, fade_max]` 之间往返；
  3. 结果减去 `rand() * fade_jitter`，乘 255，夹到 `[0, 255]`，写入 `opacity`。
- `elapsed` 与 `period_current` 是运行期状态，写文件时分别填 `0.0` 与 `0.1`；读取时不要把这两个字段当作素材参数。
- 透明度判定：`blend != 0` 或 `opacity != 255` 的材质需要透明队列。最终 alpha 由 `opacity` 与另外两个 0..255 因子相乘、再除以 `65025` 得到，因此 `opacity` 是材质级乘数，不改变贴图 alpha 的取值。
- 只有 `opacity` 参与透明度判定，曲线字段本身不改变队列归类。bit10 为 0 时曲线里的默认值（`fade_max = 1.0`、`period_min = 1.0` 等）不会产生任何可见效果。
- 曲线参数的合法范围：`0 <= fade_min <= fade_max <= 1`，`0 <= fade_jitter <= 1`，`0 < period_min <= period_max`。`period_min = 0` 会让周期长度为零，动画退化成每帧重取随机值。

### alpha 裁切

- `alpharef` 只在贴图资源自身带 alpha、且该资源启用了 alpha 测试时才参与比较；BMA 里没有单独的「开启 alpha 测试」字段。
- 启用时比较方式为 `GREATER`，比较值 = `alpharef × 绘制不透明度 / 255`。
- 贴图不带 alpha，或着色路径不支持 alpha 测试时，比较方式退化为 `ALWAYS`，`alpharef` 被忽略。
- 可见通道使用严格大于比较，阴影 / 深度通道使用大于等于，因此同一条阈值线在两条通道上可能相差一个像素。
- BMA 里能表达「镂空感」的稳定做法是 `blend = 3` 的 alpha 混合：它使用贴图 alpha 做混合，不做逐像素丢弃。想要真正的硬边镂空，必须让贴图资源带上 alpha 并依赖渲染路径的 alpha 测试，仅改 BMA 字段做不到。

### 三个独立轴

| 轴 | 字段 | 视觉表现 |
|---|---|---|
| 背面剔除 | `flags` bit0 | 单面时背面消失（常被误认成「脸透明」） |
| alpha 混合 | `blend` 0..6 | 半透明 / 加色 / 反减 |
| 深度写入 | `flags` bit2 | 不写深度时重叠面互相覆盖 |
| alpha 裁切 | 贴图 alpha + `alpharef` | 真正的逐像素镂空 |

判断任何一项都必须读对应字段，不能按族名推断：`k_diffuse` 的块可以是双面，`k_specularenvspecmask` 的块也可以是单面。四者的常见组合：

| 组合 | 典型用途 |
|---|---|
| `flags = 0x2`、`blend = 0` | 普通不透明实体 |
| `flags = 0x3`、`blend = 0` | 双面不透明（叶片、旗帜、发片卡片） |
| `flags = 0x203`、`blend = 3` | 双面半透明（烟雾、光晕片） |
| `flags = 0x2`、`blend = 3` | 单面半透明 |
| `flags` 的 bit2 置位、`blend = 3` | 半透明且不写深度（层叠特效） |
| `flags = 0x440`、`blend = 0` | 带不透明度动画的实体（bit6 + bit10，`opacity` 低于 255） |
| `flags` 的 bit5 置位、`blend = 0` | UV 动画材质 |

### 透明度与绘制顺序

材质本身只标记「要不要透明」，具体顺序由渲染队列决定：

- `blend = 0` 且 `opacity = 255` 的材质走不透明路径，先画，按不透明队列的规则排序。
- 其余材质进入透明队列，在全部不透明几何之后绘制，并按到相机的距离排序。
- `opacity = 0` 不会跳过绘制：材质仍然提交，只是最终 alpha 为 0。想隐藏某个部位要去掉对应的分组或索引，不能靠把不透明度调零。
- 加性混合（`blend = 1` / `2`）对顺序不敏感（加法可交换），所以叠加层不需要和自己的主体排在固定先后。
- 标准 alpha 混合（`blend = 3`）对顺序敏感：同距离的两个半透明片谁先画，结果不同。双面半透明尤其容易看出穿插，因为同一块几何的正反两面在同一个队列里没有确定先后。
- 不写深度（`flags` bit2 或 `blend = 6`）会让后续绘制覆盖前面的结果，深浅关系取决于提交顺序，而不是几何位置。它适合层叠特效，不适合实体。

由此得到一条实践规则：**不要用透明材质表达「实体的小细节」**。半透明几何一旦与主体共面，排序问题无解；正确做法是把细节烘进基础色贴图。

### 完整示例

一个 `k_diffuse` 材质块，贴图路径 `"Mutant_diffuse.dds"`，其余取默认值：

```
09 00 00 00            key_len = 9
6b 5f 64 69 66 66 75 73 65   "k_diffuse"
00                     NUL
00 00 00 00            second_name_len = 0
00                     second_name 的 NUL（定长块 [0]）
80 00 00 00            alpharef = 128
00 00 00 00            blend = 0
00 00 00 00            reserved0
02 00 00 00            flags = 0x2（单面、写深度）
00 00 00 00            reserved1
00 00 00 00            reserved2
ff 00 00 00            opacity = 255
00 00 00 00            fade_min = 0.0
00 00 80 3f            fade_max = 1.0
cd cc 4c 3e            fade_jitter = 0.2
00 00 80 3f            period_min = 1.0
00 00 00 40            period_max = 2.0
00 00 00 00            elapsed = 0.0
cd cc cc 3d            period_current = 0.1
```

随后是 5 条参数条目。块内各条的长度：

| # | key | key_len | payload | 条目字节数 |
|---:|---|---:|---|---:|
| — | `k_diffuse`（着色器条目） | 9 | 57 | 75 |
| 1 | `texDiffuse` | 10 | `4 + 18 + 1` = 23 | 42 |
| 2 | `cLuminosity` | 11 | 16 | 36 |
| 3 | `cDiffuse` | 8 | 16 | 33 |
| 4 | `fShadowTransp` | 13 | 4 | 26 |
| 5 | `tgDiffuse` | 9 | 80 | 98 |

整块 310 字节；`mat_count = 1` 时整个材质段 318 字节（标签 4 + 计数 4 + 310）。同一个族在同一个版本下，块长只随贴图路径长度变化。

### 第二个示例：`k_diffuselumi`

同一个模型换成发光族，贴图路径与上面等长（18 / 13 字符）：

| # | key | key_len | payload | 条目字节数 |
|---:|---|---:|---|---:|
| — | `k_diffuselumi`（着色器条目） | 13 | 57 | 79 |
| 1 | `texDiffuse` | 10 | `4 + 18 + 1` = 23 | 42 |
| 2 | `texLumiMap` | 10 | `4 + 13 + 1` = 18 | 37 |
| 3 | `cLuminosity` | 11 | 16 | 36 |
| 4 | `cDiffuse` | 8 | 16 | 33 |
| 5 | `fShadowTransp` | 13 | 4 | 26 |
| 6 | `tgDiffuse` | 9 | 80 | 98 |
| 7 | `tgLumiMap` | 9 | 80 | 98 |

整块 449 字节。从 `k_diffuse`（310）换到 `k_diffuselumi`（449）多出 139 字节：98 字节来自多出来的 `tgLumiMap`，37 字节来自 `texLumiMap`，4 字节来自族名长度差。

这解释了为什么「给 `k_diffuse` 追加一条 `texLumiMap`」既不合格式也不省事：条目数、块长、`v21`、后续所有块的偏移都要重算，而目标族本来就是另一张参数表。

### 第三个示例：`k_specularenvspecmask`（双面半透明）

一个双面、alpha 混合的材质，固定部分取：

```
87 字节着色器条目（k_specularenvspecmask 为 21 字符）

00                     second_name 的 NUL（定长块 [0]）
80 00 00 00            alpharef = 128
03 00 00 00            blend = 3（标准 alpha 混合）
00 00 00 00            reserved0
03 02 00 00            flags = 0x203（双面；bit1 / bit9 有消费者、语义未命名）
00 00 00 00            reserved1
00 00 00 00            reserved2
ff 00 00 00            opacity = 255
00 00 00 00            fade_min = 0.0
00 00 80 3f            fade_max = 1.0
cd cc 4c 3e            fade_jitter = 0.2
00 00 80 3f            period_min = 1.0
00 00 00 40            period_max = 2.0
00 00 00 00            elapsed = 0.0
cd cc cc 3d            period_current = 0.1
```

`flags = 0x203` 的含义是 bit0（双面）+ bit1 + bit9，后两位有消费者但语义未命名，按原样保留即可；不要为了「干净」把它改成 `0x3`，那会丢掉原资产上这两位带来的渲染行为。`blend = 3` 与 `opacity = 255` 同时出现时，最终 alpha 完全由贴图 alpha 决定。

配合 10 条参数（路径长度取上文的示例长度），整块 566 字节。它与 v6 的 57 字节块、10 条参数一一对应，是这类资产的完整字节模板。

---

## 值类型（vt）

| vt | 载荷 | 长度 | 用于 |
|---:|---|---|---|
| 0 | 定长材质头 | 57 B | 着色器条目（每块第一条） |
| 1 | 无符号整数 | 4 B | BMA 中不出现 |
| 2 | 单浮点 | 4 B | `fShadowTransp` |
| 3 | 常量 / 向量 | 16 B | `cColor` 等（贴花、地形、纯色族） |
| 4 | 四元组 | 16 B | `cLuminosity` / `cDiffuse` / `cSpecular` / `cEnv` |
| 5 | UV 变换块 | 80 / 20 / 32 B 按版本 | `tgDiffuse` / `tgSpecular` / `tgMixed` / `tgLumiMap` |
| 6 | 纹理路径 | `4 + len + 1` | 所有 `tex*` |

- `vt=3` 与 `vt=4` 长度相同但语义不同：type-3 按 16 字节原样透传，type-4 是 4 个 float。同名参数在不同族里可能取不同 tag（`cColor` 在贴花族是 3、在纯色族是 4），跨族写入必须按目标族的 tag 重新编码。
- `vt=2` 虽然键名带 `f`，载荷是完整 32 位浮点，不是 half。
- `vt=6` 的路径字符串自身再带一个长度前缀：`[u32 len][len 字节 ASCII][0x00]`。

### 不变量：`vt` 序列 = 族参数 tag 序列

载荷长度实际由族参数表的 tag 决定，文件里的 `vt` 只是同一事实的副本。写出的 `vt` 与 tag 不一致时，引擎按 tag 读、按 `vt` 读的工具按 `vt` 读，同一个块在两边长度不同 → 后续条目全部错位。

必须逐项相等。例如：

```
k_diffuse                (6, 4, 4, 2, 5)
k_specularenvspecmask    (6, 6, 6, 4, 4, 4, 4, 2, 5, 5)
```

改动任何 `vt` 前，先核对该参数在族参数表里的 tag。

### 各类型的编码

| vt | 写入规则 |
|---:|---|
| 2 | 4 字节小端 float，无结束符 |
| 3 | 16 字节原样写入，不做重编码 |
| 4 | 4 个连续小端 float |
| 5 | 按版本写 80 / 20 / 32 字节；v6 用 80 字节常量，v7 / v8 用对应常量 |
| 6 | 4 字节长度 + 路径字节 + 1 个 `0x00`；长度等于路径字节数，不含结束符 |

读取时 type-6 一定要按长度前缀切，不能搜 `0x00` 当结尾：资源名里允许出现任意可打印字符，路径本身也可能包含空格。

---

## 版本门控（v5 / v6 / v7 / v8）

| 版本 | `version` 值 | 条目布局 | `v21` | type-5 尺寸 |
|---|---|---|---|---|
| v5 | ≤ `0x00040005` | 定长结构，无键名 | 无 | 20 B |
| v6 | `0x00040006` | key-value | 无 | 80 B |
| v7 | `0x00040007` | key-value | 有 | 20 B |
| v8 | ≥ `0x00040008` | key-value | 有 | 32 B |

v7 与 v8 的唯一差别是 type-5 尺寸；v6 与 v7 的差别是 `v21` 有无，以及 type-5 尺寸。

v6 / v7 / v8 完全相同的部分：

- 条目框架 `[key_len:4][key][0x00][vt:4][payload]`
- `vt` 编码，以及 0 / 2 / 3 / 4 / 5 / 6 的语义
- 57 字节定长块的布局与尺寸
- 条目顺序与条数（由族决定）
- 段两端的标签：`0x0005535B` → `0x02238ECB`

### `v21`

- 只在 `version >= 0x00040007` 时存在，位置在 57 字节定长块之后、第一个参数条目之前，4 字节无符号整数。
- 值 = 紧跟其后的参数条目数，必须等于该族参数表长度（`k_diffuse` 为 5，`k_specularenvspecmask` 为 10，`k_landscape` 为 28）。
- 该字段不参与渲染。写错只造成字节流偏移：少写 4 字节、多写 4 字节、或数值与实际条数不符，都会被读成下一条目的名字长度，材质段立即失同步。
- 写入端应填「族自己注册的参数条数」，不要填调用方临时拼出的条数。

### type-5 载荷

| 版本 | 字节数 | 内容 |
|---|---:|---|
| v6 | 80 | 整块原样 |
| v7 | 20 | 5 个 u32 |
| v8 | 32 | 8 个 u32 |

同一个 UV 变换状态在不同版本用不同写法，不能混用：给 v7 写 80 B 会多 60 字节，给 v8 写 80 B 会多 48 字节。

v6 的 80 字节：

```
[ 0: 4]  u32   = 0x00000000
[ 4:16]  12 B  = 0xCD 填充
[16:20]  u32   = 0x0000003A
[20:36]  16 B  = 0
[36:40]  u32   = 0x0000003A
[40:52]  12 B  = 0
[52:56]  f32   = 1.0
[56:60]  f32   = 1.0
[60:80]  20 B  = 0
```

v7 的 20 字节与 v8 的 32 字节是同一组恒等变换值：

```
v7 : 00000000 00000000 00000000 0000803f 0000803f
v8 : 00000000 00000000 00000000 0000803f 0000803f
     00000000 00000000 00000000
```

三个版本里 type-5 都表示「无 UV 变换」。读取时原样保留，写入时填对应版本的常量即可，不需要计算。

`flags` bit5 置位时，这些对象会被逐帧推进 UV 变换；bit5 清 0 时它们只是恒等状态。因此改 type-5 的字节不会改变静态外观，只会改变动画起点。

### v5

v5 是另一种格式：没有键名、没有 `vt`、没有着色器条目、没有 `tgDiffuse` / `tgSpecular`。字段按位置排列：6 个长度前缀字符串（第 2 个是贴图名，其余常为 `"none"`）+ 22 个定长字段 + 2 个 20 字节 UV 变换块。

v5 与 v6+ 的解析器不通用。只处理 v6 / v7 / v8 的实现应在版本检查处直接拒绝 v5 并给出明确错误，不要尝试按 key-value 解析：v5 的第一个字段就能被误读成一个巨大的键长，随后的行为是越界读取。

### 族与版本正交

v6 / v7 / v8 都能承载全部 22 个族：族名只用于查参数表，参数表条数与类型都与版本无关，版本门只控制 `v21` 与 type-5 尺寸。v5 是唯一例外，22 族模板路径不适用于它。

同一族在不同版本里的差异只有 `v21` 与 type-5 尺寸这两项，参数键名、顺序、`vt` 完全相同。

### 版本改写

把一份文件从 v6 改到 v7，除了改文件头的 `version`，材质段必须同时做两件事：

1. 每个材质块在定长块之后插入 4 字节 `v21`，值为该族的参数条数；
2. 每条 type-5 载荷从 80 字节换成 20 字节（v8 换成 32 字节）。

v7 → v8 只有第 2 项要做，字节数 20 → 32。

**版本号不只门控材质段**：分组记录在 v7 及以上会多出一个顶点偏移字段，记录长度从 36 变成 40 字节（`.bms`/`.bma` 的分组记录规则见容器格式）。只改材质段而不改分组段，结果比不改更糟：材质段读对了，分组段整体错位。跨版本改写必须同时处理两段，并重新核对每个组的索引起点。

以「贴图路径 18 字符的 `k_diffuse` 块」为例，整块字节数随版本变化：

| 版本 | 着色器条目 | `v21` | 4 条参数（不含 tg） | tgDiffuse | 整块 |
|---|---:|---:|---:|---:|---:|
| v6 | 75 | 0 | 137 | 98 | 310 |
| v7 | 75 | 4 | 137 | 38 | 254 |
| v8 | 75 | 4 | 137 | 50 | 266 |

v6 → v7 缩了 56 字节，v7 → v8 又长了 12 字节。一个 4 材质模型跨版本改写后，材质段总长度的变化会累积到几十到几百字节，后续所有段的偏移都必须重算；靠「在原位置覆盖」是不可行的。

规模更大的一族同理：`k_specularenvspecmask` 的示例块在 v6 是 566 字节，v7 是 450（`+4` 的 `v21`、两条 type-5 各 `-60`），v8 是 474（两条 type-5 各 `-48`）。

---

## 材质族

### 参数表结构

每个族对应一张参数表，决定该族的条目顺序、键名与类型。

```
+0x00  5 × u32     5 个维度值
+0x14  u32         参数条数
+0x18  ptr         参数记录数组
+0x1C  ptr         族名字符串
+0x20  u32         type id
+0x24  4 × u32     0
```

每条参数记录 52 字节：

```
[type:u32][label_ptr:u32][key_ptr:u32][object_offset:u32][required:u32][8 × f32]
```

- `type` 就是文件里该参数的 `vt`。
- `key` 是写入文件的键名（`texDiffuse`、`cDiffuse` …）。
- `object_offset` 是该参数在材质对象里的落点；跨族同名参数的落点不一定相同，所以换族不能只改名字。
- `required` 标记该参数是否必须出现。
- 末尾 8 个 float 是该参数的默认值 / 取值范围。参数未出现在文件里时由材质对象自带的默认值兜底，但合法文件仍必须写全每一条参数条目。

参数表条数决定三件事：v7 / v8 的 `v21`、材质块的条目数、读取端的循环次数。三者必须同源，不能各自写一份。

### 族清单

22 个族，type id 从 22 到 43，连续、无重复、无空洞。「参数（文件顺序）」即写入顺序。

| id | 族 | 参数（文件顺序） |
|---:|---|---|
| 22 | `k_alphadecal` | texDiffuse, cColor, fHeightScale, fShadowTransp, vCameraPos, fogCW, fogCW2, fogColor, vTex0 |
| 23 | `k_alphadecalhf` | 同 22 |
| 24 | `k_bumpomni` | texDiffuse, texMixed, texBump, texSpecular, cLuminosity, cDiffuse, cSpecular, fShadowTransp, tgDiffuse, tgMixed |
| 25 | `k_bumpspecular` | 同 24 |
| 26 | `k_diffuse` | texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse |
| 27 | `k_diffuseclip` | texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse, vClipBounds, vTex0, texLandscape |
| 28 | `k_diffuselumi` | texDiffuse, texLumiMap, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse, tgLumiMap |
| 29 | `k_diffusemasklumi` | 同 28 |
| 30 | `k_diffuseomnibump` | texDiffuse, texNormal, cLuminosity, cDiffuse, cSpecular, tgDiffuse, tgMixed, fShadowTransp |
| 31 | `k_landscape` | texLayer0..5, texClouds, texBump0..5, fHeightScale, fShadowTransp, fCloudsIntensity, vTex0..5, vTexClouds, vGeo1..3, cSpecular, fSpecularPower |
| 32 | `k_levelsdiffuse` | texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse |
| 33 | `k_levelsspecial` | texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse, vTex0, texLandscape |
| 34 | `k_skyarena` | texDiffuse, tgDiffuse, cDiffuse |
| 35 | `k_skydiffuse` | texDiffuse, tgDiffuse, cDiffuse, fogInfo |
| 36 | `k_solid` | texDiffuse, texLand, cColor, fHeightScale, fShadowTransp, vTex0 |
| 37 | `k_specular` | texDiffuse, texSpecular, cLuminosity, cDiffuse, cSpecular, fShadowTransp, tgDiffuse, tgSpecular |
| 38 | `k_specularenv` | texDiffuse, texSpecular, texEnv, cLuminosity, cDiffuse, cSpecular, cEnv, fShadowTransp, tgDiffuse, tgSpecular |
| 39 | `k_specularenvmask` | texDiffuse, texSpecular, texEnv, texEnvmask, cLuminosity, cDiffuse, cSpecular, cEnv, fShadowTransp, tgDiffuse, tgSpecular |
| 40 | `k_specularenvspecmask` | 同 38 |
| 41 | `k_specularenvspecmask_uvanim` | 同 38（族名声明 UV 动画） |
| 42 | `k_texture` | texDiffuse, tgDiffuse, cDiffuse |
| 43 | `k_treeleaf` | texDiffuse, cLuminosity, cDiffuse, fShadowTransp, tgDiffuse |

22 / 23 / 27 / 31 / 33 / 35 / 36 属于贴花、地形、天空族，参数里含大量 type-3 常量（`cColor`、`vCameraPos`、`vTex0`、`vClipBounds`、`fogInfo`）与地形 / 天空专用贴图键。**角色与道具材质不应选这些族**：它们的参数面向场景级对象（地形层、天空、贴花），没有角色材质需要的通道。

### 角色可用族速查

| id | 族 | 条目数 | 角色组合 | 使用要点 |
|---:|---|---:|---|---|
| 24 | `k_bumpomni` | 10 | D+N（常量高光） | 法线写 `texMixed`（s3）；`texBump` / `texSpecular` 必须存在但不生效 |
| 25 | `k_bumpspecular` | 10 | D+N（常量高光） | 与 24 相反：基础色在 s3、法线在 s1 |
| 26 | `k_diffuse` | 5 | D | 最省事；没有高光 / 法线 / 发光；空路径会崩 |
| 28 | `k_diffuselumi` | 7 | D+E | 发光是加性项；不能与 S / V / N 并存 |
| 29 | `k_diffusemasklumi` | 7 | D+E（受漫反射调制） | 漫反射为 0 时发光仍黑，不能替代 28 |
| 30 | `k_diffuseomnibump` | 8 | D+N | 唯一「参数名即语义」的法线族；法线在 s0；需 `vfmt = 7` |
| 32 | `k_levelsdiffuse` | 5 | D | 参数集与 26 相同，关卡专用 |
| 34 | `k_skyarena` | 3 | D | 基础色在 s0，不是 s3 |
| 37 | `k_specular` | 8 | D+S | 高光掩膜在 s1；没有独立的高光强度参数 |
| 38 | `k_specularenv` | 10 | D+S+V | 环境项 = `env × c0 × texSpecular` |
| 39 | `k_specularenvmask` | 11 | D+S+V+mask | 唯一的四贴图角色族；`texEnvmask` 在 s4 |
| 40 | `k_specularenvspecmask` | 10 | D+S+V | 与 38 同参数，原版最常用的高光族 |
| 41 | `k_specularenvspecmask_uvanim` | 10 | D+S+V | 与 40 同参数，靠 `flags` bit5 驱动 UV 动画 |
| 42 | `k_texture` | 3 | D | 三参数最简族，基础色在 s0 |
| 43 | `k_treeleaf` | 5 | D | 参数集与 26 相同，用于树叶 |

### 纹理角色与 stage 绑定

| 角色 | 参数 | 可用族 | 绑定 stage |
|---|---|---|---|
| 基础色 | `texDiffuse` | 24 / 30 / 25 / 26 / 27 / 28 / 29 / 32 / 33 / 37 / 38 / 40 / 41 / 43 / 34 / 35 / 42 | 24 / 30 → s1；25 / 26 / 27 / 28 / 29 / 32 / 33 / 37 / 38 / 40 / 41 / 43 → s3；34 / 35 / 42 → s0 |
| 法线 | `texNormal` | 30 | s0 |
| 法线（打包族） | `texMixed` | 24 / 25 | 24 → s3；25 → s1 |
| 高光掩膜 | `texSpecular` | 37 / 38 / 39 / 40 / 41 | s1 |
| 环境立方图 | `texEnv` | 38 / 39 / 40 / 41 | s2 |
| 环境混合掩膜 | `texEnvmask` | 39 | s4 |
| 自发光 | `texLumiMap` | 28 / 29 | s2 |

stage 编号不是全局约定，逐个族不同，必须按上表读，不能假设「diffuse 永远在 s0」。

`texBump`（24 / 25）在参数表里声明，但写入无效：引擎加载后不创建纹理，法线必须写 `texMixed`（见下）。

若干族在 s0 / s2 上使用引擎全局贴图（一张 2D 纹理、一张 64³ 立方图），它们不是材质参数，写入这些族的块时不需要为这两个 stage 提供贴图。这也解释了为什么 `k_bumpspecular` 的立方采样看起来「没有对应参数」：它用的是全局环境图。

### 可用贴图组合

一个材质块能表达的贴图组合只有七种：

| # | 组合 | 族 | 说明 |
|---:|---|---|---|
| 1 | D | `k_diffuse` (26) | 基线 |
| 2 | D+S | `k_specular` (37) | spec 是掩膜；gloss 强度来自 `texEnv` 蓝通道（仅 env 族） |
| 3 | D+S+V | `k_specularenv` (38) / `k_specularenvspecmask` (40) / `_uvanim` (41) | 环境项 = `env × c0 × texSpecular` |
| 4 | D+S+V+mask | `k_specularenvmask` (39) | 唯一的四贴图角色族 |
| 5 | D+E | `k_diffuselumi` (28) | 发光是加性项，不参与光照 |
| 6 | D+N | `k_diffuseomnibump` (30) | 唯一参数名与法线角色一致的族 |
| 7 | D+N+常量高光 | `k_bumpomni` (24) / `k_bumpspecular` (25) | 法线写 `texMixed`；高光是常量，不是贴图 |

表外的组合没有捷径：要么拆成多个材质块（多个分组各画一部分），要么在渲染层做额外处理。材质格式本身不提供组合扩展点。

### 硬约束

- **发光与高光 / 环境 / 法线互斥。** 没有任何族同时声明 `texLumiMap` 与 `texSpecular` / `texEnv` / `texNormal` / `texMixed`。同时需要时只能拆成多个材质组，或叠加一层额外绘制。
- **法线与环境互斥。** 没有任何族同时声明法线角色与 `texEnv`。「带法线且反射环境」在单个材质块里无法表达。
- **`texBump` 是死参数。** 24 / 25 声明了它，但加载时不创建纹理，写入不产生任何效果。法线写 `texMixed`；`texBump` 与 `texSpecular` 条目仍必须按模板顺序存在（值可为空串），否则后面的参数会错位。
- **`k_diffuse` 与 `k_diffuselumi` 是两个族。** 前者没有第二张贴图，后者采样第二个纹理并做加性叠加。给 `k_diffuse` 末尾追加 `texLumiMap` 不会产生发光：族名与整个条目序列（连同块长）都必须换成目标族的。
- **`k_diffusemasklumi` (29) 不能替代 28。** 它的发光项会再乘一次漫反射项，漫反射为 0 时结果仍是黑。
- **`cLuminosity` 的含义随族变化。** 在 `k_diffuse` / `k_specular` 里它进入光照项；在 `k_diffuselumi` 里它是 `texLumiMap` 的乘数（`c1 = T × (cDiffuse × G + cLuminosity)`）。按参数名搜索「发光」会得到错误结论。

### 被忽略的参数

有些参数在文件里合法存在，但对应族的渲染路径不消费它。写入不会报错，只是没有效果：

| 参数 | 族 | 情况 |
|---|---|---|
| `texBump` | 24 / 25 | 在参数表里声明，但加载时不创建纹理，写入恒被忽略 |
| `texSpecular` | 24 / 25 | 同样声明但不绑定，保留条目只为占住位置 |
| `elapsed` / `period_current` | 全部 | 运行期状态；bit10 = 1 时每帧被覆盖，文件值只决定首帧 |

写这类参数不会崩、不会报错，也不会改变画面。**不要用「改了没效果」推断字段写错了**：先确认该族是否消费这个参数。反过来，`texBump` 与 `texSpecular` 虽然无效，却必须存在于 24 / 25 的条目序列中——删掉会让后面的参数整体错位。

### 参数键名速查

| key | vt | 载荷 | 语义 |
|---|---|---:|---|
| `texDiffuse` | 6 | 路径 | 基础色，同时提供 alpha |
| `texSpecular` | 6 | 路径 | 高光掩膜 |
| `texEnv` | 6 | 路径 | 环境立方图 |
| `texEnvmask` | 6 | 路径 | 环境混合掩膜（仅 39） |
| `texNormal` | 6 | 路径 | 法线图（仅 30） |
| `texMixed` | 6 | 路径 | 打包的法线+漫反射图（24 / 25），实际按法线采样 |
| `texLumiMap` | 6 | 路径 | 自发光（28 / 29），加性项 |
| `texBump` | 6 | 路径 | 声明但不绑定（24 / 25） |
| `texLandscape` | 6 | 路径 | 地形（27 / 33） |
| `texLayer0..5`、`texClouds`、`texBump0..5`、`texLand` | 6 | 路径 | 地形 / 天空专用 |
| `cDiffuse` | 4 | 4 × f32 | 漫反射色 |
| `cSpecular` | 4 | 4 × f32 | 高光色 |
| `cEnv` | 4 | 4 × f32 | 环境色 |
| `cLuminosity` | 4 | 4 × f32 | 亮度系数（含义随族变化，见上） |
| `cColor` | 3 或 4 | 16 B | 纯色 / 贴花族常量色 |
| `fShadowTransp` | 2 | 1 × f32 | 阴影透射 |
| `tgDiffuse`、`tgSpecular`、`tgMixed`、`tgLumiMap` | 5 | 80 / 20 / 32 B | UV 变换状态，恒等值 |
| `vCameraPos`、`vTex0`、`vClipBounds`、`fogInfo` | 3 | 16 B | 贴花 / 地形 / 天空族常量 |

### 贴图与颜色的关系

- `k_diffuse` 的输出颜色是 `texDiffuse.rgb ×` 光照项，alpha 是 `texDiffuse.a ×` 常量。材质色 `cDiffuse` 在这条路径里没有乘算点，所以「不写贴图、只靠参数上色」不可行。
- 原版 `k_diffuse` 块没有一个是空 `texDiffuse`：每个材质都必须落一张贴图，哪怕是一张很小的纯色图。
- 高光掩膜必须逐像素有变化。常数掩膜等于告诉着色器「处处同样高光」，视觉上等同无高光，只多出一张贴图和一次采样。
- `texEnv` 应从模型自身的 `texDiffuse` 降采样得到，不要所有模型共用同一张环境图。
- `k_specularenv*` 的环境项是 `env × c0 × texSpecular`：`texSpecular` 为纯黑时环境项恒为 0，换环境图没有任何作用。
- `k_diffuselumi` 的发光项不受光照项影响；`k_diffusemasklumi` 的发光项会被漫反射项调制。

### 颜色与光照项的语义

四个颜色参数都是 4 个 float，但进入渲染公式的位置不同：

| 参数 | 在 `k_diffuse` / `k_specular` | 在 `k_diffuselumi` | 在 env 族 |
|---|---|---|---|
| `cDiffuse` | 与光照项相乘，决定漫反射底色 | 进入发光公式 `c1 = T × (cDiffuse × G + cLuminosity)` | 同 `k_specular` |
| `cLuminosity` | 加到光照项里，抬高整体亮度 | 作为 `texLumiMap` 的乘数 | 同 `k_specular` |
| `cSpecular` | 高光颜色（与高光掩膜相乘） | 不使用 | 高光颜色 |
| `cEnv` | 不使用 | 不使用 | 环境项的颜色因子 |

由此得到几条实际约束：

- `cLuminosity` 在 `k_diffuse` 里抬高的是「受光部分」，暗面仍然暗；在 `k_diffuselumi` 里抬高的是发光贴图本身，暗处也会亮。同名参数、两种完全不同的行为，不能照抄数值。
- `fShadowTransp` 是单个 float，不是四元组；按 4 字节写。
- 高光强度没有独立参数，它由 `cSpecular` 与控制高光的贴图（`texSpecular`，或 env 族里 `texEnv` 的蓝通道）共同决定。想减弱高光，改这两处之一，不要去找「强度」键。

### 常见族的写入要点

**24 / 25（`k_bumpomni` / `k_bumpspecular`）**：两族的参数集相同但 stage 相反，24 的基础色在 s1、法线在 s3，25 的基础色在 s3、法线在 s1。法线一律写 `texMixed`。`texBump` 与 `texSpecular` 必须按顺序出现，写成空串最省事。高光来自 `cSpecular` 常量，没有高光贴图可写。两族的法线贴图必须是 DXT5，且顶点格式要 7。

**26 / 32 / 43（`k_diffuse` / `k_levelsdiffuse` / `k_treeleaf`）**：三者参数集相同，五个条目：贴图、亮度、漫反射色、阴影透射、UV 变换。这是最稳的落点：条数少、无互斥、无额外几何要求。缺点是没有高光、法线、发光。

**28（`k_diffuselumi`）**：七个条目，第二个就是 `texLumiMap`。发光是纯加性项，与光照无关，所以贴图里的发光区域在暗处也会亮。`cLuminosity` 在这族里是发光乘数，不是亮度增益。不能同时放高光掩膜。

**30（`k_diffuseomnibump`）**：八个条目，`texNormal` 紧跟 `texDiffuse`。这是唯一参数名与法线角色一致的族，也是唯一把法线放在 s0 的族。必须配 `vfmt = 7`，否则法线没有切线基可依。

**37 / 38 / 40 / 41（`k_specular` 及 env 族）**：37 是 8 条（贴图、高光掩膜、亮度、漫反射、高光色、阴影透射、两个 UV 变换），38 / 40 / 41 是 10 条，多出 `texEnv` 与 `cEnv`。环境族的反射强度实际由 `texSpecular` 的亮度调制，掩膜太暗就看不到反射。41 与 40 参数完全相同，区别只在族名与 `flags` bit5 的使用习惯。

**39（`k_specularenvmask`）**：在 38 的参数集上多一个 `texEnvmask`，是唯一能用四张贴图的角色族。`texEnvmask` 在 s4，且是环境混合掩膜，不是通用遮罩。

**34 / 42（`k_skyarena` / `k_texture`）**：都是三条参数，基础色在 s0。适合极简材质或远景物件，但 stage 位置与主流族不同，混用时要单独核对。

---

## 材质拆分与分组

一族的贴图角色上限是硬约束，所以「源材质通道多于一个族能装下的数量」只能靠拆分成多个材质块解决。拆分的代价落在分组段：每个材质块都要有分组去引用它，而分组还带着自己的索引范围与骨骼映射。

### 什么时候必须拆

| 源材质需要 | 单块能否表达 | 处理 |
|---|---|---|
| D + E | 可以（28） | 不拆 |
| D + S + V | 可以（38 / 40 / 41） | 不拆 |
| D + S + V + envmask | 可以（39） | 不拆 |
| D + N | 可以（30） | 不拆 |
| D + E + S | 不可以 | 拆两块：主体 28 + 高光层 37 |
| D + N + E | 不可以 | 拆两块：主体 30 + 发光层 28 |
| D + N + V | 不可以 | 拆两块：主体 30 + 环境层 38 |
| D + E + S + V + N | 不可以 | 至少拆三块 |

拆分的判定只看角色集合，与贴图分辨率、名字、数量无关。

### 分组要与材质块配对

- 每个额外材质块需要一个分组去引用，分组记录的 `mat_id` 指向它。
- 分组携带索引范围，所以「拆材质」实际上是把同一段三角形分成两次绘制：每个分组覆盖哪个索引区间，必须由拆分方决定。
- 同一组几何用多个材质绘制时，两个分组会指向同一段索引（重复绘制），这会让该区域被画两遍。对加性层（发光）这是期望行为，对不透明层会浪费填充率并可能改变深度结果。
- 复制出来的分组要复制原来的骨骼重映射表，否则该层会用错骨骼。
- 拆出来的材质块顺序任意，但 `mat_id` 必须同步改到每个分组，不能改完材质不改编号。

### 叠加层的材质字段

用于叠加的材质块（例如发光层）通常与主体不同：

- `blend = 1`：纯加算，只会让画面变亮，不会压暗底色。
- `cDiffuse = (0, 0, 0, 1)`、`cLuminosity = (1, 1, 1, 1)`：让发光项只由贴图提供，不受底色调制。
- `flags` 的 bit0 沿用主体的剔除设置，避免叠加层在背面露出来。
- 57 字节定长块的其余字段（`opacity`、曲线、`alpharef`、深度写入）沿用主体，不要留 0。

叠加层的分组通常与原组共用索引区间，但 `mat_id` 指向新块。这样做的代价是同一批三角形被提交两次，收益是不需要重建几何。

### 不拆分时的降级

拆不动（例如没有写分组的能力）时，只能在一个族内做取舍：

- 保留基础色与最难替代的角色，把其余角色写进丢失报告。
- 不要为了「都保住」把两张贴图塞进同一个参数（例如把法线贴进 `texSpecular`）：格式允许，但渲染结果与预期无关，属于不可诊断的错误。
- 降级后必须重写 `texEnv` / `texSpecular` 之类伴随参数，避免留下指向旧角色的值。
- 降级只能改材质，不能改 `flags` 来「补偿」：把不透明件改半透明不会找回丢失的通道，只会多一个排序问题。

### 多材质模型的检查

一个模型常有 3..6 个材质块，错误往往只出现在其中一个。写完后逐材质过一遍：

| # | 检查 | 期望 |
|---:|---|---|
| 1 | `mat_count` | 等于实际块数，且大于所有分组的 `mat_id` |
| 2 | 每个块的族 | 与预期一致，没有因为复制粘贴而串族 |
| 3 | 每个块的 `flags` | 按几何与贴图各自决定，不是整模型一套 |
| 4 | 每个块的 stage | 与所选族一致（基础色 s0 / s1 / s3 各不相同） |
| 5 | 顶点格式 | 含法线族的组必须声明 `vfmt = 7`，且与顶点步长一致 |
| 6 | 贴图共享 | 不同族共用同一张贴图时，确认它在各自族里的角色相同 |
| 7 | 透明材质 | 是否真的需要 `blend != 0`，能否改成不透明并把透明信息烘进贴图 |
| 8 | 丢失报告 | 每个块各一行，不能合并成整个文件一行 |
| 9 | 分组引用 | 每个块至少被一个分组引用，没有孤立材质 |
| 10 | 块顺序 | 与 `mat_id` 的对应关系一致，插入/删除后已重排 |

孤立材质不会报错，也不会画出来，是最难发现的一类问题：文件能加载、能进游戏、只是模型缺一块。

---

## 选族：源贴图角色 → 原生族

### 源角色与目标参数

| 源角色 | 目标参数 | 可用族 |
|---|---|---|
| albedo / base color | `texDiffuse` | 全部材质族 |
| normal | `texNormal` | 30 |
| normal（打包族） | `texMixed` | 24 / 25 |
| specular mask | `texSpecular` | 37 / 38 / 39 / 40 / 41 |
| env cube | `texEnv` | 38 / 39 / 40 / 41 |
| env mask | `texEnvmask` | 39 |
| emissive | `texLumiMap` | 28 / 29 |
| roughness / metallic / AO | 无参数 | — |

22 个族都没有 roughness / metallic / AO 的槽位。`texEnvmask` 是环境混合掩膜，不能当通用掩膜使用。这些角色必须报告丢弃，不能映射到近似的槽位。

### 判定顺序

按序判定，命中即停：

```
roles = {D, N, S, V, E} 与可选的 envmask

if N and policy == "normal":  family = k_diffuseomnibump (30)   # D+N
elif E:                       family = k_diffuselumi (28)       # D+E
elif S and V and envmask:     family = k_specularenvmask (39)   # D+S+V+mask
elif S and V:                 family = k_specularenvspecmask (40)
elif S:                       family = k_specular (37)          # D+S
else:                         family = k_diffuse (26)           # D，或 V 无 S 时
```

- `policy = normal`（默认）：四图 PBR（D+N+roughness+metallic）得到 **D+N**，roughness 与 metallic 丢弃。
- `policy = spec`：得到 **D+S+V**（roughness 与 metallic 合成一张高光掩膜），法线丢弃。
- 有 V 无 S 时仍选 26：`k_diffuse` 不采样环境贴图，V 等价于丢弃。
- 29 永不作为 28 的替代。
- 24 / 25 的法线写 `texMixed`，禁止写 `texBump`；这两族的 `texBump` / `texSpecular` 条目仍要按模板顺序存在（值可为空串）。

判定顺序不能调换。例如把 `elif E` 放在 `if N` 之前，同时带法线与发光的源材质会拿到 28，然后在 28 里没有法线槽位，只能丢弃法线；而按现在的顺序，法线优先，发光被丢弃而不是法线。选择哪一个取决于 `policy`，不取决于哪张贴图更大。

### 场景示例

**四图 PBR（D+N+roughness+metallic），`policy = normal`**

```
family = k_diffuseomnibump (30)
keep   = albedo:texDiffuse, normal:texNormal
loss   = roughness, metallic
vfmt   = 7（UV 导数生成 s/t）
DDS    = texDiffuse → DXT1，texNormal → DXT5
```

**四图 PBR，`policy = spec`**

```
family = k_specularenvspecmask (40)
keep   = albedo:texDiffuse, specular:texSpecular, env:texEnv
loss   = normal
说明   = roughness 与 metallic 合成一张高光掩膜，原始通道不再单独保留
```

**源材质带自发光（D+E）**

```
family = k_diffuselumi (28)
keep   = albedo:texDiffuse, emissive:texLumiMap
loss   = （无）
注意   = cLuminosity 在本族是发光乘数，不是亮度增益
```

**源材质同时有发光与高光（D+S+E）**

```
family = k_diffuselumi (28)
keep   = albedo:texDiffuse, emissive:texLumiMap
loss   = specular
处理   = 若高光不可丢，拆成两个材质块与两个分组：
         主体走 28，高光部分走 37（或反之），各自带自己的贴图
```

### 按资产类型

| 资产类型 | 推荐族 | 注意 |
|---|---|---|
| 角色皮肤、布料（只要基础色） | 26 | 最稳；没有高光/发光 |
| 金属盔甲（带高光掩膜） | 37 或 40 | 37 无环境；40 有环境但需要 `texEnv` |
| 皮革、木纹（带法线） | 30 | 必须 `vfmt = 7`，法线存 DXT5 |
| 树叶、植被卡片 | 43 或 26 | 必须置 `flags` bit0 双面 |
| 发光水晶、魔法物件 | 28 | 发光是加性项，暗处也亮 |
| 玻璃、水面 | 40 + `blend = 3` | 透明度靠贴图 alpha，不靠 `opacity` |
| 远景装饰、天幕 | 34 或 42 | 基础色在 s0，注意 stage 与主流族不同 |
| 墙面痕迹、地面贴花 | 26 或 40 + `blend = 3` | 优先考虑不写深度（bit2） |

这张表是选型起点，不是引擎规则：族能表达什么由参数表决定，能不能画对由 stage 与几何决定。

### 法线的几何前提

- 30 与 24 / 25 的法线路径要求顶点带切线基：`vfmt = 7`（32 B/顶点），切线在 s、t 两个分量里（`0x0C-0x0F`、`0x10-0x13`）。
- `vfmt = 3`（24 B/顶点）没有 s/t，禁止与法线族同时使用。
- s/t 必须由 UV 导数生成；UV 退化的顶点回落到与法线正交的基。退化的典型原因是整块 UV 压成一点、或三角形面积为 0。
- 选到法线族但顶点格式不是 7 时，写端应自动改用 7 并记录；显式指定 3 时应报错。
- 法线贴图存 DXT5（保留 alpha 通道，法线 / 高度 / gloss 常打包在一起），albedo 与自发光存 DXT1。
- 顶点格式由分组记录携带：只要某个组使用法线族，该组就必须声明 7，并且与该组索引到的顶点步长一致。不要给同一份顶点缓冲同时声明两种步长。

### 双面

优先级：显式开关 > 源文件语义 > 缺省单面。

- glTF：`materials[i].doubleSided`。
- FBX：`Material` / `Model` 节点的 `Properties70` 中 `DoubleSided` / `TwoSided`。
- 两者都没有时按单面写（`flags` bit0 = 0）。
- 写入时只翻 bit0，其余位（例如 `0x200`、`0x40`）原样保留。
- 不得用族名或 `shader` 名推断单/双面。跨族转换时 57 字节定长块原样保留，因此剔除位不会因为换族而改变。

`auto` 缺省取单面，理由是引擎全局默认就是单面剔除；双面只能通过 bit0 显式打开。反过来，如果源材质的几何是反向绕序（例如从别的引擎导入的左右手系不一致），置 bit0 也能让背面可见，但正确做法是修绕序，否则光照法线仍然是反的。

### 丢失报告

每个材质必须输出一行汇总：选中的族、每个角色落到哪个参数、哪些角色被丢弃、是否双面。

```
[material] <name> family=k_diffuse(26) two_sided=0 runtime=unverified
           keep=albedo:texDiffuse
           loss=normal,emissive,roughness,metallic,ao
```

- `runtime` 标记该材质是否已在游戏内实际渲染验证：`runtime=verified` / `runtime=unverified`。只按契约写出、尚未进游戏观察的材质必须标 `unverified`，不得写成已验证。

- 禁止静默丢弃 normal / emissive / roughness / metallic / AO。
- 每个已绑定的参数再单独一行，说明对应贴图与目标键名。
- 丢弃项要写清是哪一类角色，不要只写「部分贴图未使用」。
- 同一份材质如果因为族约束把 D+S+V 降级成 D+S，必须把 V 列入丢弃项。
- 报告必须逐材质输出，不能只在整个文件末尾给一句汇总：一个模型常有 3..6 个材质，丢的可能是其中任意一个。

### 跨族转换

跨族改族名时，除重写整个参数条目序列外，还要注意：

- 57 字节定长块的字段全部保留（剔除 / blend / 深度 / opacity / 曲线），只按目标需要翻 bit0。
- 同名参数在新族里的类型可能不同（`cColor` 3 ↔ 4），按目标族 tag 重编码。
- 同名参数在新族里的对象落点也可能不同，所以不能只改键名。
- 条目数会变，块长随之变化；`v21`、后续块的偏移、段尾位置都必须重算。
- 目标族没有的键必须整条删除，不能留空条目占位（唯一例外是 24 / 25 的 `texBump` / `texSpecular`，它们必须存在但值可为空串）。
- 换族前后都要重新核对 `mat_id`：材质数不变时下标不变，条目数变化不影响 `mat_id`，但拆分成多个材质块时会多出下标。

---

## 从源资产到材质块

把一组源贴图变成合法材质块的固定流程：

| # | 步骤 | 规则 |
|---:|---|---|
| 1 | 归类角色 | 归一化为 D（基础色）、N（法线）、S（高光）、V（环境）、E（发光）、envmask；roughness / metallic / AO 单列为丢弃项 |
| 2 | 选策略 | `normal`（默认，D+N 优先）或 `spec`（D+S+V 优先） |
| 3 | 定族 | 按「判定顺序」逐条判，命中即停 |
| 4 | 查冲突 | E 与 S/V/N 互斥、N 与 V 互斥；冲突时转「材质拆分与分组」 |
| 5 | 定 `flags` | bit0 由源语义决定；bit2 只在确实需要层叠时置位；bit5 只在需要 UV 动画时置位 |
| 6 | 定 `vfmt` | 有 N → 7（32 B）；否则 3（24 B）；声明值必须与顶点步长一致 |
| 7 | 定贴图格式 | 基础色与自发光 DXT1；法线 DXT5 |
| 8 | 定 57 字节块 | 未指定的字段取默认值（`alpharef 128`、`blend 0`、`opacity 255`、曲线取默认） |
| 9 | 生成条目 | 按目标族参数表顺序；v7 / v8 写 `v21`；type-5 用版本常量 |
| 10 | 输出报告 | 每材质一行：族、绑定、丢弃、是否双面 |
| 11 | 自检 | 段尾落在下一段标签、条目数、`vt` 序列、type-5 尺寸 |

第 4 步是最容易跳过的一步：源资产几乎总有三四个通道，而单块上限就是两三个角色。跳过冲突检查的结果是「族已选定、贴图没处放」，最后只能在第 9 步静默丢弃。

---

## 常量汇总

| 常量 | 值 | 用途 |
|---|---|---|
| 材质段起始标签 | `0x0005535B` | `MeshMaterials` |
| 材质段结束标签 | `0x02238ECB` | 下一段（分组段）的标签 |
| 定长块长度 | 57 | 着色器条目里的固定部分 |
| 着色器条目开销 | `4 + len(key) + 1 + 4 + 57` | 不含参数条目 |
| 版本值 | `0x00040005`..`0x00040008` | v5 / v6 / v7 / v8 |
| v7 起的 `v21` | 4 B | 参数条目数 |
| type-5 尺寸 | 80 / 20 / 32 | v6 / v7 / v8 |
| 参数表记录 | 52 B | `type, label, key, offset, required, 8 × f32` |
| 族数量 | 22 | type id 22..43 |
| 最大族参数数 | 28 | `k_landscape` |
| `blend` 取值 | 0..6 | 其他值无效 |
| `alpharef` | 0..255 | 常用 128 |
| `opacity` | 0..255 | 默认 255 |
| 曲线参数 | 0..1（周期为秒） | `fade_*`、`period_*` |
| 最终 alpha 除数 | 65025 | `255 × 255` |
| stage 编号 | 0..4 | 逐族不同 |
| `vfmt` | 3（24 B）或 7（32 B） | 法线族必须 7 |

---

## 整体装配位置

从零写一个 `.bma` 时，材质段的位置是固定的：

```
[version]
[MeshHeader]
[Skeleton2]         ← 蒙皮网格
[MeshMaterials]     ← 本文范围：标签 + mat_count + 材质块
[分组段]             ← 引用 mat_id，必须与材质数一致
[顶点段]
[索引段]
[可选段]
```

三条装配规则：

- 材质段必须在骨架段之后、分组段之前。顺序错了读端会在骨架段就读到错误的记录长度。
- 段与段之间不留空字节、不做对齐；块长为奇数时，下一段的标签紧接在最后一个字节之后。
- 材质段的长度由块内容决定，没有回填字段。改任何一块都要重算后续所有段的偏移。

---

## 纹理路径

- 路径是 ASCII 字符串，自带 4 字节长度前缀，后跟一个 `0x00` 结束符。长度不含结束符。
- 路径包含扩展名，常见为 `.dds`；环境贴图用立方图文件（例如 `cubenv_red.dds`）。
- 路径是游戏资源系统内的相对路径，不带盘符，也不要写绝对路径。
- 多数族的 `texDiffuse` 不允许为空串：长度为 0 时后续字段会被误读，表现为加载即崩。唯一例外是 `k_specularenvspecmask` 的 `texDiffuse`：写空串时用 `cDiffuse` 的白色回落，得到无贴图的白色模型，而不是缺失贴图的紫色。
- 贴图找不到时不会让材质段错位，模型显示为缺失贴图的紫色（或纯白，视回落而定）。因此「紫色」是路径问题，「白模」是空路径或回落。
- 路径字符串里不要放 NUL，长度前缀与实际字节数必须一致；两者不符会让紧随其后的 `vt` 被读成路径的一部分。
- 同一个材质的多条贴图键可以指向同一张图（例如 `texSpecular` 与 `texDiffuse` 共用），不会额外占空间。

### 贴图文件要求

- 格式为 `.dds`。基础色与自发光用 DXT1，法线用 DXT5（需要 alpha 通道保存高度/gloss）。
- 需要完整 mip 链：材质在不同距离都会采样，缺 mip 会让远处出现噪点或整片闪烁。
- 环境贴图是立方图，6 个面同尺寸。
- 带 alpha 裁切或 alpha 混合的贴图必须在 DDS 里保留 alpha 通道；转成无 alpha 的 DXT1 会让 `blend = 3` 退化成完全不透明。
- 同一模型内各张贴图的尺寸不建议相差过大：显存占用与小物件采样质量都会受影响。

---

## 条目顺序

每个族的条目数与顺序固定。写入按表顺序；读取时条数不足或超界都说明流已错位。

### `k_diffuse`（5 条参数）

| # | key | vt | 条目字节数（示例路径 18 字符） |
|---:|---|---:|---:|
| 1 | texDiffuse | 6 | 42 |
| 2 | cLuminosity | 4 | 36 |
| 3 | cDiffuse | 4 | 33 |
| 4 | fShadowTransp | 2 | 26 |
| 5 | tgDiffuse | 5 | 98 |

### `k_specularenvspecmask`（10 条参数）

| # | key | vt | 条目字节数 |
|---:|---|---:|---:|
| 1 | texDiffuse | 6 | 42 |
| 2 | texSpecular | 6 | 48 |
| 3 | texEnv | 6 | 34 |
| 4 | cLuminosity | 4 | 36 |
| 5 | cDiffuse | 4 | 33 |
| 6 | cSpecular | 4 | 34 |
| 7 | cEnv | 4 | 29 |
| 8 | fShadowTransp | 2 | 26 |
| 9 | tgDiffuse | 5 | 98 |
| 10 | tgSpecular | 5 | 99 |

着色器条目本身 87 字节（`k_specularenvspecmask` 为 21 字符：`4 + 21 + 1 + 4 + 57`），整块 566 字节。

### `k_diffuselumi`（7 条参数）

| # | key | vt |
|---:|---|---:|
| 1 | texDiffuse | 6 |
| 2 | texLumiMap | 6 |
| 3 | cLuminosity | 4 |
| 4 | cDiffuse | 4 |
| 5 | fShadowTransp | 2 |
| 6 | tgDiffuse | 5 |
| 7 | tgLumiMap | 5 |

### `k_diffuseomnibump`（8 条参数）

| # | key | vt |
|---:|---|---:|
| 1 | texDiffuse | 6 |
| 2 | texNormal | 6 |
| 3 | cLuminosity | 4 |
| 4 | cDiffuse | 4 |
| 5 | cSpecular | 4 |
| 6 | tgDiffuse | 5 |
| 7 | tgMixed | 5 |
| 8 | fShadowTransp | 2 |

### `k_bumpomni` / `k_bumpspecular`（10 条参数）

| # | key | vt |
|---:|---|---:|
| 1 | texDiffuse | 6 |
| 2 | texMixed | 6 |
| 3 | texBump | 6 |
| 4 | texSpecular | 6 |
| 5 | cLuminosity | 4 |
| 6 | cDiffuse | 4 |
| 7 | cSpecular | 4 |
| 8 | fShadowTransp | 2 |
| 9 | tgDiffuse | 5 |
| 10 | tgMixed | 5 |

### `k_specular`（8 条参数）

| # | key | vt |
|---:|---|---:|
| 1 | texDiffuse | 6 |
| 2 | texSpecular | 6 |
| 3 | cLuminosity | 4 |
| 4 | cDiffuse | 4 |
| 5 | cSpecular | 4 |
| 6 | fShadowTransp | 2 |
| 7 | tgDiffuse | 5 |
| 8 | tgSpecular | 5 |

### `k_texture` / `k_skyarena`（3 条参数）

| # | key | vt |
|---:|---|---:|
| 1 | texDiffuse | 6 |
| 2 | tgDiffuse | 5 |
| 3 | cDiffuse | 4 |

### 常用取值

一个 `k_specularenvspecmask` 材质的常用取值：

| key | 取值 |
|---|---|
| `texDiffuse` | `"<模型>_diffuse.dds"` |
| `texSpecular` | `"<模型>_mask_spec.dds"` |
| `texEnv` | `"cubenv_<color>.dds"` |
| `cLuminosity` | `[0.306, 0.306, 0.306, 1.0]` |
| `cDiffuse` | `[1.0, 1.0, 1.0, 1.0]` |
| `cSpecular` | `[0.682, 0.043, 0.043, 1.0]` |
| `cEnv` | `[0.988, 0.988, 0.988, 1.0]` |
| `fShadowTransp` | `1.0` |
| `tgDiffuse` / `tgSpecular` | 恒等 80 字节（两键内容相同） |

`tgDiffuse` 与 `tgSpecular` 在同一个材质里通常写相同的字节：

```
00000000 cdcdcdcd cdcdcdcd cdcdcdcd 0000003a
00000000 00000000 00000000 00000000 0000003a
00000000 00000000 00000000 00000000 00000000
0000803f 0000803f 00000000 00000000 00000000
```

---

## 构造材质段

写端按下面的顺序生成，逻辑与解析相反，但用同一张参数表：

```python
def build_section(materials, version):
    out  = u32(0x0005535B)
    out += u32(len(materials))
    for m in materials:
        out += build_block(m, version)
    return out

def build_block(m, version):
    fmt = TABLE[m.family]
    out  = str32(m.family)        # key_len + key + NUL
    out += u32(0)                 # second_name_len
    out += pack_fixed57(m)        # 57 字节，见字段表
    if version >= 0x00040007:
        out += u32(fmt.count)     # v21
    for i in range(fmt.count):
        p = fmt.params[i]
        out += str32(p.key)
        out += u32(p.tag)         # vt 必须等于 tag
        out += encode(m.values[i], p.tag, version)
    return out
```

四条不变量：

1. `pack_fixed57` 必须返回正好 57 字节，第 0 字节为 `0x00`。
2. `str32` 写的是 `[u32 字节数][字节][0x00]`，长度不含结束符。
3. `fmt.count`、`v21`、循环次数三者来自同一个 `fmt`，不能各写一遍。
4. `p.tag` 与写入的 `vt` 必须是同一个值，`encode` 的长度必须与该 tag 匹配。

生成后建议按下面的顺序自检，任何一步失败都停下来修，不要继续写下一个块：

| # | 自检 | 期望 |
|---:|---|---|
| 1 | 每个块的定长块长度 | 57 |
| 2 | 每个块的条目数 | 等于该族参数表长度 |
| 3 | 每个块的 `vt` 序列 | 等于参数表 tag 序列 |
| 4 | v7 / v8 的 `v21` | 等于同块的条目数 |
| 5 | 每条 type-6 的路径长度 | 大于 0（有例外族） |
| 6 | 每条 type-5 的长度 | 与版本对应 |
| 7 | 段尾 4 字节 | `0x02238ECB` |
| 8 | 段内块数 | 等于 `mat_count` |

### 排错顺序

材质段出错时，症状通常出现在很远的地方（分组标签读错、索引数量异常、进游戏卡死），所以要从材质段的起点往后找第一个坏块，而不是从崩溃点往前猜。

| 症状 | 先查 |
|---|---|
| 第一个块就读不完 | 段起点是否算错（骨架段长度、头部可选字段） |
| 第 N 个块突然读不通 | 第 N−1 个块的条目数或 type-5 / type-6 长度 |
| 族名可读但参数对不上 | 该块的条目顺序与键名 |
| 位置落到段尾之前 | 少写了条目，或 type-6 长度少算 1 |
| 位置落到段尾之后 | 多写了条目，或 type-6 长度多算 1 |
| 值落到了别的参数上 | 键名/顺序与参数表不一致 |
| 版本 ≥ `0x00040007` 却立刻错位 | 漏写 `v21` |

修复的原则是**用参数表重建整块**，而不是在原字节上补几个字节。就地补字节会掩盖「条目序列已经和参数表不一致」这个根因，下一次改动会以同样的方式再坏一次。

---

## 术语

| 词 | 含义 |
|---|---|
| 族 | 一套固定的参数表，由着色器名标识（`k_diffuse` 等 22 个） |
| 条目 | 一个 `[键名][vt][载荷]` 单元；参数条目按族参数表排列 |
| 着色器条目 | 材质块的第一条，键名即族名，后跟 57 字节定长块 |
| 定长块 | 材质块里固定 57 字节的渲染状态区 |
| 参数表 | 族对应的 52 字节记录数组，决定条目顺序、键名、类型 |
| stage | 纹理采样槽位编号（s0、s1 …），逐族不同 |
| 角色 | 贴图的用途分类：基础色、法线、高光、环境、自发光、遮罩 |
| 掩膜 | 用像素值当系数使用的贴图，通常取单通道 |
| 恒等变换 | type-5 的默认状态，表示不做 UV 平移/缩放/旋转 |
| 回落 | 字段缺失或为空时引擎使用的默认行为（如 `cDiffuse` 白色） |
| 失同步 | 读写位置与真实块边界偏离，后续全部按错误长度解释 |

---

## 写入检查清单

| # | 规则 |
|---:|---|
| 1 | 定长块必须是 57 字节，首字节 `0x00`。写成 60 会让后续条目整体偏移。 |
| 2 | `second_name_len` 写 0。非 0 在 BMA 里不是合法布局。 |
| 3 | 参数条目按该族参数表顺序**全部**存在，既不省略也不追加。该族参数表是 10 条，省一条就错位。 |
| 4 | 参数键名与顺序逐项匹配参数表；参数是按下标读取的，键名写错不会报错，只会让值落到别的参数上。 |
| 5 | 参数条目的 `vt` 必须等于该参数在族参数表里的 tag。 |
| 6 | v7 / v8 必须写 `v21`，且等于实际写入的参数条数；v6 不能写。 |
| 7 | type-5 载荷尺寸按版本取 80 / 20 / 32，不能跨版本复用。 |
| 8 | type-6 路径不得为空。唯一例外是 `k_specularenvspecmask` 的 `texDiffuse` 可以写空串。 |
| 9 | `flags` 的保留位原样保留；跨族只翻 bit0，不要整字段重写。 |
| 10 | 不能按族名推断单/双面、blend、深度写入；这三项各读各的字段。 |
| 11 | 不能通过给 `k_diffuse` 追加 `texLumiMap` 得到发光；必须换族并重建条目序列。 |
| 12 | 24 / 25 的法线写 `texMixed`，`texBump` 写不写都不生效，但条目必须存在。 |
| 13 | 法线族必须 `vfmt = 7`，s/t 由 UV 导数生成。 |
| 14 | 写完后重新核对段尾位置：下一个 4 字节必须等于 `0x02238ECB`。 |
| 15 | 改版本号时同时改分组段的记录长度，不能只改材质段。 |

### 常见错误

| 现象 | 原因 | 规则 |
|---|---|---|
| 加载即崩溃，越界写 | type-6 路径长度为 0，长度字段被后续字节解释 | 写非空路径，或使用第 8 条的例外 |
| 加载即崩溃或读到垃圾标签 | 定长块写成 60 字节 | 固定 57 字节 |
| 加载即崩溃 | 省略或多写参数条目，材质段失同步 | 按族参数表逐条写满 |
| 进游戏卡死 | v7 / v8 漏写 `v21`，或 type-5 尺寸用错 | 按版本门控写 `v21` 与 80 / 20 / 32 |
| 进游戏卡死 | `vt` 与族 tag 不一致，引擎与工具读出的块长不同 | 逐项核对 tag 序列 |
| 模型背部消失 | `flags` bit0 = 0，而几何是反向绕序 | 置 bit0；长期应从绕序本身解决 |
| 半透明层互相遮挡、排序怪异 | `blend = 3` 但同时写深度 | 置 bit2 关深度写入 |
| 材质发紫 | 贴图路径为空、拼错、或落在错误的 stage | 路径非空且与族 stage 表一致 |
| 纯白模型 | `texDiffuse` 写了空串并触发白色回落 | 这是回落行为，不是缺失贴图 |
| 有环境图但没有反射 | `texSpecular` 是纯黑，环境项被乘成 0 | 高光掩膜必须有非零像素 |
| 高光处处相同、看不出立体 | 高光掩膜是常数色 | 掩膜必须逐像素有变化 |
| 增加了发光贴图但画面没变 | 把 `texLumiMap` 加进了非 28 / 29 族 | 换 `k_diffuselumi` 并重建条目 |
| 法线贴图无效果 | 写进 `texBump`，或顶点格式是 3 没有切线基 | 写 `texMixed` / `texNormal`，`vfmt = 7` |
| 改了颜色却影响高光 | 参数顺序错位，键名不参与选取 | 按参数表顺序生成条目 |
| 换族后模型全黑 | 路径落在了该族不采样的 stage，或颜色参数被清零 | 核对目标族的 stage 表与颜色默认值 |
| 材质块读到了别的段的字节 | 块长按错误的 `vt` 计算 | `vt` 必须等于模板 tag |
| 材质串到了别的部位 | 增删材质后 `mat_id` 未同步 | 改材质数组就必须重排所有分组引用 |
| 发光过强或整体偏暗 | 把 `cLuminosity` 在 `k_diffuse` 与 `k_diffuselumi` 之间的取值照抄 | 两族的 `cLuminosity` 语义不同，要分别调 |
| 换顶点格式后模型变形 | 分组的 `vfmt` 与实际顶点步长不一致 | 声明与数据必须同为 24 B 或 32 B |
