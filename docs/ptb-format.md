# PTB 粒子格式（`.ptb` / `.pt`）

> 粒子效果的运行时二进制容器，以及同源的纯文本源格式：效果组、贴图、发射参数、逐帧 updater 与效果引用；引擎读取 `.ptb`，`.pt` 供编辑器与工具使用。

## 概述

- **用途**：描述一个粒子效果组。一个组内含若干命名效果（effect），每个效果有贴图、渲染参数，以及一组"出生（spawn）"和"每帧（exec）"行为。
- **适用**：King's Bounty: Crossworlds。容器在 14 / 16 / 17 三个版本下出现，读取端必须同时支持三种布局。
- **字节序**：小端（little-endian）。没有对齐填充要求，字段可以落在任意偏移。
- **相关格式**：`.atom`（在 `attachments` 块中引用 `.ptb`，并提供网格发射所使用的模型）、`.bma` / `.bms`（网格）、`.bsa`（动画）。`.ptb` 与 `.bma` / `.bms` / `.cms` 共用同一套 label-hash 容器。

---

## 1. 两个扩展名

| 扩展名 | 形态 | 角色 |
|---|---|---|
| `.pt` | 纯文本命令行 | 可编辑源文件；引擎不加载 |
| `.ptb` | 二进制容器 | 运行时实际加载的文件 |

- 游戏只读取 `.ptb`。只有 `.pt` 而没有同名 `.ptb` 时，粒子不会出现。
- `.atom` 的 attachment 用 `file=<name>.ptb` 引用粒子文件，只写文件名，不写路径。
- 一个 `.ptb` 是一个**效果组**（group）；组内的效果按名字区分，可互相引用。

---

## 2. `.pt` 文本语法

### 2.1 文件结构

纯文本、逐行、空白分隔。`#` 起到行尾为注释。文件分三段：

```
# 1) 声明段：列出本组包含的效果名
particle_effect_declare "main"
particle_effect_declare "spark"

# 2) 效果段：每个效果以 particle_effect "<name>" 开头
particle_effect "main"
particle_texture "fx_star_small.dds"
particle_type 0
particle_layer 1
particle_blend 1 1 1
particle_emissionrate 40.0
particle_emissionlimit 64
particle_lifetime 30 60
...

particle_effect "spark"
particle_texture "fx_spark.dds"
...

# 3) 编辑器段：仅供 particle tool 使用
particle_tool_cmd_0 "main"
particle_tool_cmd_1 "spark"
particle_tool_bounds -2.0 -2.0 -2.0 2.0 2.0 2.0
```

- 声明段列出全部效果名；效果段为每个声明名提供一个 `particle_effect` 块。
- 声明数必须与效果块数相等，写入 `.ptb` 时两处共用同一个计数。
- 数字按十进制解析，接受指数写法（`-2.000000e+000`）。

### 2.2 效果声明与选择

```
particle_effect_declare <s>      # 声明一个效果；已存在时不重复创建
particle_effect <s>              # 选中当前编辑的效果
```

`particle_effect` 之后的属性行都属于该效果，直到下一个 `particle_effect`。

### 2.3 核心属性

| 命令 | 参数 | 存储字段 | 类型 | 说明 |
|---|---|---|---|---|
| `particle_texture` | `s` | `texture` | `str(256)` | 贴图文件名 |
| `particle_type` | `n` | `scalar[0]` | int | 渲染类型 |
| `particle_layer` | `n` | `scalar[1]` | int | 位域；bit2 置位 = 效果局部空间，不跟随单位 |
| `particle_blend` | `n n n` | `scalar[2..4]` | int×3 | 混合参数 |
| `particle_emissionrate` | `n` | `scalar[5]` | **f32** | 发射速率 |
| `particle_emissionlimit` | `n` | `f132` | int | 同时存活的粒子上限 |
| `particle_lifetime` | `n n` | `scalar[6]`, `scalar[7]` | int×2 | 寿命下限 / 上限（tick） |
| `particle_restarttime` | `n` | `f164`（同时复制到 `f168`） | int | 重启时间 |
| `particle_restartrandtime` | `n n` | `f164`, `f168` | int×2 | 重启时间随机区间 |
| `particle_perlin_scale` | `n n n` | `v6384` | f32×3 | Perlin 噪声空间尺度 |
| `particle_perlin_speed` | `n n n` | `v6400` | f32×3 | Perlin 噪声时间速度 |
| `particle_spawn_density` | `n` | `f152` | **f32** | 出生密度（标量字段，不产生 `Update_t`） |
| `particle_emission_radius` | `n` | `f172` | **f32** | 发射半径 |
| `particle_render_pos_jitter` | `n` | `f100` | **f32** | 渲染位置抖动 |
| `particle_render_boost` | `n` | `f104` | int | 渲染增益 |
| `particle_frames_dim` | `n` | `f96` | int | 贴图帧网格的边长；总帧数 = 边长² |
| `particle_animation_start_frame` | `n` | `f176` | int | 起始帧号 |
| `particle_letter_spacing` | `n` | `f180` | **f32** | 文字粒子的字距 |
| `particle_random_alpha` | `n n` | `f6416` | f32×2 | 两个 f32 打包进一个 u64 |
| `particle_axis_type` | `n` | `f88` | int | `0` = 竖直；`1` = 四边形平铺地面 |
| `particle_effect_scaling` | `n` | `f6448` | u32（0/1） | 只存布尔，非 0 记 1 |
| `particle_effect_rotation` | `n n n n` | `f6432`/`f6436`/`f6440`/`f6444` | f32×3 + int | 前三个是旋转角，第 4 个是整数 |
| `particle_effect_mesh` | `s` | `mesh` | `str(256)` | 实例化网格文件名（v16 / v17） |
| `particle_effect_mesh_animation` | `s` | `animation` | `str(256)` | 网格动画文件名（v16 / v17） |

- 标量字段在磁盘上都占 4 字节；标成 **f32** 的字段存放 IEEE-754 位模式，按 int 读会得到无意义的大数。
- `particle_layer` 是位域而非枚举；不带该行时取声明初值 `1`。
- `particle_effect_scaling` 以"非 0 即 1"落盘，写 `0.5` 与写 `1` 等价。

### 2.4 闪电

| 命令 | 参数 | 存储字段 | 类型 |
|---|---|---|---|
| `particle_lightning_segments` | `n` | `scalar[8]` | int |
| `particle_lightning_width` | `n` | `scalar[9]` | **f32** |
| `particle_lightning_scale` | `n` | `scalar[10]` | **f32** |
| `particle_lightning_step` | `n` | `scalar[11]` | int |
| `particle_lightning_min_step` | `n` | `scalar[12]` | int |
| `particle_lightning_max_step` | `n` | `scalar[13]` | int |

### 2.5 `spawn_*` — 出生属性

出生属性只在粒子生成时执行一次。

| 命令 | 参数 | 语义 |
|---|---|---|
| `particle_spawn_ResetPosition` | — | `pos = 0`，同时清附着位 |
| `particle_spawn_ResetVelocity` | — | `vel = 0` |
| `particle_spawn_ResetRotation` | — | `rot = 0` |
| `particle_spawn_RandomSpin` | — | 随机自转方向（`flags.bit1`） |
| `particle_spawn_PerlinAlpha` | `n n n n n` | `offset.xyz`, `amp`, `base` → `A = perlin(pos·scale + t·speed + offset) × amp + base` |
| `particle_spawn_BoxPosition` | `n×6` | `center.xyz`, `half.xyz`；`pos += 盒内均匀随机点` |
| `particle_spawn_SphericalPosition` | `n n` | `radius`, `spread`；`pos += 半径 (radius ± spread) 球内随机点` |
| `particle_spawn_CylindrycalPosition` | `n n` | `radius`, `spread`；`pos.xz += 圆盘内随机点`，**`y` 不变** |
| `particle_spawn_RandomSize` | `n n` | `size`, `spread`；`size = size2 = (size ± spread) × 512` |
| `particle_spawn_RandomSizeAxis` | `n×4` | `size`, `size.spread`, `size2`, `size2.spread`；两轴独立 |
| `particle_spawn_BoxVelocity` | `n×6` | `center.xyz`, `half.xyz`；`vel += 盒内均匀随机点` |
| `particle_spawn_StarVelocity` | `n×5` | `origin.xyz`, `speed`, `spread`；`vel += normalize(pos − origin) × (speed ± spread)` |
| `particle_spawn_RandomRotation` | `n n` | `angle`, `spread`；`rot += (angle ± spread) × 32768/π × 自转方向` |
| `particle_spawn_BoxColor` | `n×8` | 起始 `rgba` 4 个 + 各通道散布 4 个；`RGBA = from ± spread` |
| `particle_spawn_RandomTime` | `n n` | `lifetime`, `spread`；`maxage = lifetime ± spread`，下限 1 |
| `particle_spawn_DelayTime` | `n n` | `delay`, `spread`；`age = delay ± spread`（出生即"已过"的 tick 数） |
| `particle_spawn_MeshEmission` | `n` | `speed.normal`；`pos` = 网格面内按面积加权的随机点，`vel += 面法线 × speed` |
| `particle_spawn_MeshPosition` | — | `pos += 网格包围盒中心`（`(min+max)/2`）；**不带参数** |
| `particle_spawn_MeshAttachEmission` | `n` | `vertex.index`（**int**）；`pos += 该顶点位置`，置附着位 |
| `particle_spawn_MeshAttachDirectionEmission` | `n n` | `vertex.index`（**int**）, `speed.normal`；`vel += 顶点法线 × speed` |
| `particle_spawn_TextureStartFrame` | `n n` | `frame.from`, `frame.to`（**两个 int**）；`frame = from + rand() % (to + 1 − from)` |

### 2.6 `exec_*` — 每帧行为

每个存活粒子每渲染帧执行一次。带年龄窗口的命令只在 `age ∈ [from, to]` 时生效。

| 命令 | 参数 | 语义 |
|---|---|---|
| `particle_exec_Chain` | `n n` | `pos += (n1 − pos) × a + (n2 − pos) × b`，与两个链接粒子互拉 |
| `particle_exec_SinWave` | `n×4` | `freq`, `amp.xyz`；`pos += amp × sin(age × freq)` |
| `particle_exec_CorkScrew` | `n×6` | `pivot.xyz`, `yaw`, `pitch`, `roll`；每 tick `pos = R × (pos − pivot) + pivot` |
| `particle_exec_SpeedLimit` | `n×6` | `min.xyz`, `max.xyz`；每个分量 `vel = clamp(vel, min, max)` |
| `particle_exec_SizeSpeed` | `n n n` | `size.delta`, `age.from`, `age.to`；窗内 `size = size2 += delta × 512` |
| `particle_exec_SizeSpeedXY` | `n×6` | `size.delta`, `size2.delta`, 窗1 `from/to`, 窗2 `from/to` |
| `particle_exec_Acseleration` | `n×8` | `center.xyz`, `half.xyz`, `age.from`, `age.to`；窗内 `vel += 盒内均匀随机点` |
| `particle_exec_RotationSpeed` | `n n n` | `rot.speed`, `age.from`, `age.to` |
| `particle_exec_ColorSpeed` | `n×6` | `rgba.delta` 4 个, `age.from`, `age.to` |
| `particle_exec_PerlinAlphaNoise` | `n×5` | `offset.xyz`, `alpha.amp`, `alpha.base` |
| `particle_exec_RandomSpawn` | `n n n s` | `probability`, `age.from`, `age.to`, 目标效果名 |
| `particle_exec_GroundSpawn` | `n s` | `height`, 目标效果名；`pos.y ≤ height` 时生成 |
| `particle_exec_GroundKill` | `n` | `height`；`pos.y < height` 时杀粒子 |
| `particle_exec_Everywhere` | `n×6` | `offset.xyz`, `wrap.xyz`；按 `wrap` 周期把 `pos` 折回并加 `offset` |
| `particle_exec_Decaling` | `n×10`, `s` | 创建与逐帧推进贴花；第 9、10 个数值按 **int** 存，最后一个是字符串 |
| `particle_exec_Slowing` | `n n` | `speed.delta`, `count.threshold`；低速清零，否则按相对量衰减 |
| `particle_exec_Interpolation` | `n×6` | `pos0.xyz`, `pos.spread.xyz`；沿基线推进并逐轴散布 |
| `particle_exec_TimeKill` | `n` | `count.threshold`；效果计数 ≥ 阈值时杀粒子；`0` = 永不触发 |
| `particle_exec_Jittering` | `n×4` | `jitter.xyz`, `interval`；全局计数器到期时抖动并清零 |
| `particle_exec_PerlinVelocityNoise` | `n n n` | `offset.xyz`；同一组数兼作相位与幅度，逐轴加到 `pos` |
| `particle_exec_TextureAnimation` | `n n n` | `frame.step`（**int**）, `age.from`, `age.to`；窗内每 `step+1` tick 换帧，对 `frames_dim²` 取模 |
| `particle_exec_TextureNextFrame` | `n n n` | `frame.from`, `frame.to`（**int**）, `frame.at`；`age == at` 时换帧 |
| `particle_exec_AttachedSpawn` | `n n s` | `age.from`, `age.to`, 目标名；窗内向目标挂接生成 |
| `particle_exec_ExitNode` | `s` | 目标名；按效果计数与目标计数比较后生成 |
| `particle_exec_RandomAlpha` | `n×4` | `age.from`, `age.to`, `alpha.from`, `alpha.to`；窗内取随机 alpha |

### 2.7 碰撞 updater

| 命令 | 参数 | 语义 |
|---|---|---|
| `particle_collision_Bounce` | `n×3` | `normal.xyz`；`vel = vel − 2(vel·n)n`，`pos = 碰撞点` |
| `particle_collision_SpawnOnCollision` | — | 碰撞时在碰撞点生成新粒子 |
| `particle_collision_SpawnCopyOnCollision` | — | 碰撞时在碰撞点复制本粒子 |
| `particle_collision_SpawnBounceOnCollision` | — | 碰撞时生成反射速度的新粒子 |
| `particle_collision_KillOnCollision` | — | 碰撞时杀粒子 |

### 2.8 `tool` 段 — 仅编辑器使用

| 命令 | 参数 | 作用 |
|---|---|---|
| `particle_tool_bounds` | `n×6` | 粒子系统包围盒；写入容器头的 `bounds_min` / `bounds_max` |
| `particle_tool_mesh` | `s` | 编辑器里预览用的网格名；**不进入 `.ptb`** |
| `particle_tool_animation` | `s` | 编辑器里预览用的动画名；**不进入 `.ptb`** |
| `particle_tool_cmd_0` | `s` | 编辑器默认播放的效果；决定 `.ptb` 的 `Main effect` |
| `particle_tool_cmd_1` | `s` | 备选效果；本身不进入 `.ptb`，`cmd_0` 缺失时作为 `Main effect` |

默认包围盒为 `-2 -2 -2 2 2 2`。

### 2.9 语法规则

1. **命令名大小写不敏感**。注册名是驼峰（`particle_spawn_BoxColor`），文件里写全小写（`particle_spawn_boxcolor`）同样有效。
2. **`s` 参数必须带双引号**：`particle_texture "fx_star_small.dds"`。
3. **数值参数不加引号**，整数与浮点在文本里写法相同；int / float 的区分由命令本身决定（见第 8 节）。
4. **效果引用必须指向已声明的名字**。`RandomSpawn` / `GroundSpawn` / `AttachedSpawn` / `ExitNode` 的 `s` 参数形成效果嵌套。
5. `spawn_*` 与 `exec_*` 是可叠加的增量行为，在文本里可以任意交错；二进制会按名字前缀重排（见第 6 节）。
6. 两条命令名保留原样的拼写错误，**不要按拼写习惯改写**：`particle_exec_Acseleration`、`particle_spawn_CylindrycalPosition`。
7. 未出现的属性行保持该字段的初值，已知初值见 4.3 的"默认"列。

---

## 3. `.ptb` 二进制容器

### 3.1 Label hash

容器中每个段落以一个 u32 label 开头。label 是名字的哈希：

```python
def rol32(x, n):
    n &= 31
    if n == 0:
        return x & 0xFFFFFFFF
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF

def label_hash(name: str) -> int:
    v = 0
    for i, ch in enumerate(name):
        v ^= rol32(ord(ch.lower()), i)
    return v & 0xFFFFFFFF
```

- 参与哈希的字符先转小写。
- 旋转量是字符下标（对 32 取模）。
- 结果按 u32 小端存放。

常用 label：

| 名字 | hash |
|---|---|
| `ParticleEffectGroup_t` | `0x04D748AA` |
| `Declarations` | `0x0002BF52` |
| `Main effect` | `0x0001555B` |
| `Effects` | `0x00001669` |
| `Effect_t` | `0x00002769` |
| `Update_t` | `0x0000242D` |
| `ParticleEffectReference` | `0x11A888AA` |

### 3.2 容器布局

```
offset  size  field
0       2     version_major  u16
2       2     version_minor  u16
4       4     label = label_hash("ParticleEffectGroup_t") = 0x04D748AA
8       12    bounds_min   3×f32
20      12    bounds_max   3×f32
32      4     count u32                          ← 声明数（= 效果数）
36      4     label "Declarations" = 0x0002BF52
40      ..    count × string                     ← 声明的效果名
..      4     label "Main effect"  = 0x0001555B
..      ..    1 × string                         ← 主效果名
..      4     label "Effects"      = 0x00001669
..      ..    count × Effect_t                   ← 见第 4 节
```

- `count` 决定声明表与效果表两处的条目数；两者必须相等，否则读取端会在第一个效果块处错位。
- `bounds_min` / `bounds_max` 来自 `.pt` 的 `particle_tool_bounds`。
- `Main effect` 决定该组默认播放的效果，与声明顺序无关，也不能由任何 `Effect_t` 字段推导（见 9.2）。
- 最后一个 `Effect_t` 之后文件立即结束，没有额外的尾块。

### 3.3 字符串编码

```
u32  len
char data[len + 1]        # 含结尾 NUL
```

- **空串占 5 字节**（`u32 0` + 1 个 NUL），不是 4 字节。
- 名字字段的缓冲区是 64 字节，写入时截断到 63 个字符；贴图 / 网格 / 动画字段的缓冲区是 256 字节，截断到 255 个字符。
- 读取时按 `len` 定位，不要靠查找 NUL 来定界。

### 3.4 三个版本

`u16 @0` 与 `u16 @2` 是真实的格式版本号，不是 magic。顶层结构在三个版本中完全相同，差异只在 `Effect_t` 的字段集合中：

| major | 门控到 | 缺失字段 |
|---|---|---|
| 14 | `ver >= 0x0002000E` | `f6432`–`f6444`、`f6448`、`mesh`、`animation` |
| 16 | `ver >= 0x0002000F` | `f6448` |
| 17 | 全部 | — |

写入端的默认版本是 17。读取端按版本字逐字段判断，不能假定任何门控字段一定存在。

### 3.5 解析骨架

字符串是变长的，因此不存在一张"固定偏移表"；下面按字段顺序给出读取流程。

```python
def read_group(buf):
    major, minor = u16(buf, 0), u16(buf, 2)
    ver = (minor << 16) | major
    assert u32(buf, 4) == label_hash("ParticleEffectGroup_t")
    bmin = (f32(buf, 8),  f32(buf, 12), f32(buf, 16))
    bmax = (f32(buf, 20), f32(buf, 24), f32(buf, 28))
    count = u32(buf, 32)

    assert u32(buf, 36) == label_hash("Declarations")
    off, decls = 40, []
    for _ in range(count):
        s, off = read_string(buf, off)
        decls.append(s)

    assert u32(buf, off) == label_hash("Main effect")
    main, off = read_string(buf, off + 4)

    assert u32(buf, off) == label_hash("Effects")
    off += 4
    effects = []
    for _ in range(count):
        e, off = read_effect(buf, off, ver)
        effects.append(e)

    assert off == len(buf)          # 必须精确消费到文件末尾
    return Group(ver, bmin, bmax, decls, main, effects)


def read_string(buf, off):
    n = u32(buf, off)
    return buf[off + 4 : off + 4 + n].decode("latin-1"), off + 4 + n + 1


def read_updates(buf, off, n):
    out = []
    for _ in range(n):
        assert u32(buf, off) == label_hash("Update_t"); off += 4
        tid = u32(buf, off); off += 4
        data, off = read_payload(buf, off, tid)
        out.append(Update(tid, data))
    return out, off


def read_payload(buf, off, tid):
    vals = []
    for kind in PAYLOAD[tid]:               # 'f' / 'i'，见 5.2
        vals.append(f32(buf, off) if kind == "f" else i32(buf, off))
        off += 4
    if tid in (0x1C, 0x1D, 0x2F, 0x30):     # 带效果引用的命令
        assert u32(buf, off) == label_hash("ParticleEffectReference"); off += 4
        s, off = read_string(buf, off)
        vals.append(s)
    return vals, off


def read_effect(buf, off, ver):
    assert u32(buf, off) == label_hash("Effect_t"); off += 4
    name, off = read_string(buf, off)
    tex,  off = read_string(buf, off)
    scalars = [u32(buf, off + 4 * i) for i in range(14)]; off += 56

    if ver >= 0x00020001: f88  = u32(buf, off); off += 4
    if ver >= 0x00020002: f132 = u32(buf, off); off += 4

    n1 = u32(buf, off); off += 4
    upd_a, off = read_updates(buf, off, n1)
    n2 = u32(buf, off); off += 4
    upd_b, off = read_updates(buf, off, n2)

    v6384 = vec3(buf, off); off += 12
    v6400 = vec3(buf, off); off += 12

    if ver >= 0x00020006:
        f100, f104, f96 = u32(buf, off), u32(buf, off + 4), u32(buf, off + 8); off += 12
    if ver >= 0x00020009:
        f164, f168 = u32(buf, off), u32(buf, off + 4); off += 8
    elif ver == 0x00020008:
        f164 = u32(buf, off); f168 = f164; off += 4
    if ver >= 0x0002000F:
        f6432, f6436, f6440, f6444 = (u32(buf, off + 4 * i) for i in range(4))
        off += 16
    if ver >= 0x00020011: f6448 = u32(buf, off); off += 4
    if ver >= 0x00020008: f152 = u32(buf, off); off += 4
    if ver >= 0x0002000A: f172 = u32(buf, off); off += 4
    if ver >= 0x0002000C: f176 = u32(buf, off); off += 4
    if ver >= 0x0002000D: f180 = u32(buf, off); off += 4
    if ver >= 0x0002000E: f6416 = u64(buf, off); off += 8
    if ver >= 0x0002000F:
        mesh, off = read_string(buf, off)
        anim, off = read_string(buf, off)
    return Effect(...), off
```

写入端按同一顺序反向执行；两处必须共用同一张 `PAYLOAD` 表，避免读写的类型定义漂移。

### 3.6 头部字节示例

两个声明（`"a"`、`"b"`）、主效果 `"a"`、版本 17：

```
0000  11 00 02 00                    version major=17 minor=2
0004  aa 48 d7 04                    label "ParticleEffectGroup_t"
0008  00 00 80 bf 00 00 80 bf
      00 00 80 bf                    bounds_min = (-1, -1, -1)
0014  00 00 80 3f 00 00 80 3f
      00 00 80 3f                    bounds_max = (1, 1, 1)
0020  02 00 00 00                    count = 2
0024  52 bf 02 00                    label "Declarations"
0028  01 00 00 00 61 00              len=1 → "a\0"
002e  01 00 00 00 62 00              len=1 → "b\0"
0034  5b 55 01 00                    label "Main effect"
0038  01 00 00 00 61 00              len=1 → "a\0"
003e  69 16 00 00                    label "Effects"
0042  69 27 00 00                    label "Effect_t"
0046  ...                            第一个效果的 name 字符串
```

`0x0046` 之后是第一个 `Effect_t`，其内部偏移随名字与贴图的长度变化。每个字符串占 `4 + len + 1` 字节，这是"不存在固定偏移表"的原因。

---

## 4. `Effect_t`

### 4.1 字段顺序

```
label "Effect_t"                     0x00002769
str(64)   name
str(256)  texture
u32       scalar[0..13]              14 个无条件标量，顺序见 4.2
if ver >= 0x00020001: u32 f88
if ver >= 0x00020002: u32 f132
u32       n1
          n1 × Update_t 记录         ← upd_a
u32       n2
          n2 × Update_t 记录         ← upd_b
vec3      v6384                      3×f32
vec3      v6400                      3×f32
if ver >= 0x00020006: u32 f100 ; u32 f104 ; u32 f96
if ver >= 0x00020009: u32 f164 ; u32 f168
elif ver == 0x00020008: u32 f164     （f168 取与 f164 相同的值）
if ver >= 0x0002000F: u32 f6432 ; u32 f6436 ; u32 f6440 ; u32 f6444
if ver >= 0x00020011: u32 f6448
if ver >= 0x00020008: u32 f152
if ver >= 0x0002000A: u32 f172
if ver >= 0x0002000C: u32 f176
if ver >= 0x0002000D: u32 f180
if ver >= 0x0002000E: u64 f6416
if ver >= 0x0002000F: str(256) mesh ; str(256) animation
```

版本比较用的字是 `(minor << 16) | major`，即文件头两个 u16 拼成的 32 位值；因为 `minor` 恒为 2，门控等价于"`major` ≥ N"。

### 4.2 14 个无条件标量

| 下标 | 命令 | 类型 | 说明 |
|---|---|---|---|
| `scalar[0]` | `particle_type` | int | 渲染类型 |
| `scalar[1]` | `particle_layer` | int | 位域，声明初值 1 |
| `scalar[2]` | `particle_blend[0]` | int | |
| `scalar[3]` | `particle_blend[1]` | int | |
| `scalar[4]` | `particle_blend[2]` | int | |
| `scalar[5]` | `particle_emissionrate` | **f32** | 以位模式存放 |
| `scalar[6]` | `particle_lifetime[0]` | int | tick |
| `scalar[7]` | `particle_lifetime[1]` | int | tick |
| `scalar[8]` | `particle_lightning_segments` | int | |
| `scalar[9]` | `particle_lightning_width` | **f32** | |
| `scalar[10]` | `particle_lightning_scale` | **f32** | |
| `scalar[11]` | `particle_lightning_step` | int | |
| `scalar[12]` | `particle_lightning_min_step` | int | |
| `scalar[13]` | `particle_lightning_max_step` | int | |

`scalar` 全部是 u32 槽；标为 **f32** 的三个槽必须按 IEEE-754 解读。

### 4.3 门控字段

| 字段 | 类型 | 默认 | 对应命令 | 出现条件 |
|---|---|---|---|---|
| `f88` | int | 0 | `particle_axis_type` | major ≥ 1 |
| `f132` | int | 4096 | `particle_emissionlimit` | major ≥ 2 |
| `f96` | int | 1 | `particle_frames_dim` | major ≥ 6 |
| `f100` | f32 | 0 | `particle_render_pos_jitter` | major ≥ 6 |
| `f104` | int | 1 | `particle_render_boost` | major ≥ 6 |
| `f152` | f32 | 0 | `particle_spawn_density` | major ≥ 8 |
| `f164` | int | — | `particle_restarttime` / `restartrandtime[0]` | major ≥ 8 |
| `f168` | int | — | `particle_restartrandtime[1]` | major ≥ 9 |
| `f172` | f32 | 0 | `particle_emission_radius` | major ≥ 10 |
| `f176` | int | 0 | `particle_animation_start_frame` | major ≥ 12 |
| `f180` | f32 | 0 | `particle_letter_spacing` | major ≥ 13 |
| `f6416` | u64（2×f32） | 0 | `particle_random_alpha` | major ≥ 14 |
| `f6432` | f32 | 0 | `particle_effect_rotation[0]` | major ≥ 15 |
| `f6436` | f32 | 0 | `particle_effect_rotation[1]` | major ≥ 15 |
| `f6440` | f32 | 0 | `particle_effect_rotation[2]` | major ≥ 15 |
| `f6444` | int | 0 | `particle_effect_rotation[3]` | major ≥ 15 |
| `f6448` | u32（0/1） | 0 | `particle_effect_scaling` | major ≥ 17 |
| `mesh` | `str(256)` | 空串 | `particle_effect_mesh` | major ≥ 15 |
| `animation` | `str(256)` | 空串 | `particle_effect_mesh_animation` | major ≥ 15 |

`particle_restarttime` 写入 `f164` 时同时把 `f168` 置为同值；`particle_restartrandtime` 分别写 `f164` 与 `f168`。

### 4.4 尾部字段区

`upd_b` 之后是一段**没有 label、没有长度前缀**的定序字段区，只能按版本逐字段读：

```
v6384, v6400, f100, f104, f96, f164, f168, f6432, f6436, f6440, f6444,
f6448, f152, f172, f176, f180, f6416, mesh, animation
```

每个字段是否存在由 4.3 的"出现条件"决定。序列的最后一个字段是 `animation` 字符串，其后紧接下一个 `Effect_t` 的 label，或文件末尾。没有额外的填充、没有终止标记。

### 4.5 字段存在矩阵

| 字段 | v14 | v16 | v17 |
|---|---|---|---|
| `scalar[0..13]` | 有 | 有 | 有 |
| `f88` / `f132` | 有 | 有 | 有 |
| `n1` + `upd_a` / `n2` + `upd_b` | 有 | 有 | 有 |
| `v6384` / `v6400` | 有 | 有 | 有 |
| `f100` / `f104` / `f96` | 有 | 有 | 有 |
| `f152` | 有 | 有 | 有 |
| `f164` / `f168` | 有 | 有 | 有 |
| `f172` | 有 | 有 | 有 |
| `f176` | 有 | 有 | 有 |
| `f180` | 有 | 有 | 有 |
| `f6416` | 有 | 有 | 有 |
| `f6432` / `f6436` / `f6440` / `f6444` | 无 | 有 | 有 |
| `f6448` | 无 | 无 | 有 |
| `mesh` | 无 | 有 | 有 |
| `animation` | 无 | 有 | 有 |

版本 14 的文件无法表达 `particle_effect_rotation` 与 `particle_effect_scaling`，也装不下网格 / 动画槽；把这些字段写进 v14 会被静默丢弃。

---

## 5. `Update_t`

### 5.1 记录布局

```
u32  label "Update_t"          0x0000242D
u32  type_id
...  按 type_id 决定的 payload（见 5.2）
```

签名里带效果引用的命令，在数值 payload 之后追加：

```
u32   label "ParticleEffectReference"  0x11A888AA
u32   len ; char data[len + 1]
```

payload 中的数值全部是 4 字节裸槽（`f32` 或 `int32`），实体类型由 `type_id` 决定，不由读取原语决定。

### 5.2 `type_id` 对照表（51 项）

| id | `.pt` 命令 | payload | 备注 |
|---|---|---|---|
| `0x01` | `particle_spawn_BoxPosition` | 6×f32（24 B） | center + half |
| `0x02` | `particle_spawn_SphericalPosition` | 2×f32（8 B） | |
| `0x03` | `particle_spawn_CylindrycalPosition` | 2×f32（8 B） | |
| `0x04` | `particle_spawn_RandomSize` | 2×f32（8 B） | |
| `0x05` | `particle_spawn_BoxVelocity` | 6×f32（24 B） | center + half |
| `0x06` | `particle_spawn_StarVelocity` | 5×f32（20 B） | origin + speed + spread |
| `0x07` | `particle_spawn_RandomRotation` | 2×f32（8 B） | |
| `0x08` | `particle_spawn_BoxColor` | 8×f32（32 B） | rgba + 4 个散布 |
| `0x09` | `particle_spawn_PerlinAlpha` | 5×f32（20 B） | offset + amp + base |
| `0x0A` | `particle_spawn_RandomTime` | 2×f32（8 B） | |
| `0x0B` | `particle_spawn_DelayTime` | 2×f32（8 B） | |
| `0x0C` | `particle_spawn_ResetPosition` | 0 B | |
| `0x0D` | `particle_spawn_ResetVelocity` | 0 B | |
| `0x0E` | `particle_spawn_ResetRotation` | 0 B | |
| `0x0F` | `particle_spawn_MeshEmission` | 1×f32（4 B） | |
| `0x10` | `particle_spawn_MeshPosition` | 0 B | |
| `0x11` | `particle_spawn_RandomSpin` | 0 B | |
| `0x13` | `particle_exec_Chain` | 2×f32（8 B） | |
| `0x14` | `particle_exec_SinWave` | 4×f32（16 B） | |
| `0x15` | `particle_exec_SpeedLimit` | 6×f32（24 B） | |
| `0x16` | `particle_exec_CorkScrew` | 6×f32（24 B） | |
| `0x17` | `particle_exec_SizeSpeed` | 3×f32（12 B） | |
| `0x18` | `particle_exec_Acseleration` | 8×f32（32 B） | |
| `0x19` | `particle_exec_RotationSpeed` | 3×f32（12 B） | |
| `0x1A` | `particle_exec_ColorSpeed` | 6×f32（24 B） | |
| `0x1B` | `particle_exec_PerlinAlphaNoise` | 5×f32（20 B） | |
| `0x1C` | `particle_exec_RandomSpawn` | 3×f32 + ref | |
| `0x1D` | `particle_exec_GroundSpawn` | 1×f32 + ref | |
| `0x1E` | `particle_exec_GroundKill` | 1×f32（4 B） | |
| `0x1F` | `particle_exec_Everywhere` | 6×f32（24 B） | offset + wrap |
| `0x20` | `particle_exec_Decaling` | 8×f32 + 2×int32 + str | 40 B + 字符串 |
| `0x21` | `particle_exec_Slowing` | 2×f32（8 B） | |
| `0x22` | `particle_exec_Interpolation` | 7×f32（28 B） | 第 4 槽无法用 `.pt` 表达 |
| `0x23` | `particle_exec_TimeKill` | 1×f32（4 B） | |
| `0x24` | `particle_exec_Jittering` | 4×f32（16 B） | |
| `0x25` | `particle_exec_PerlinVelocityNoise` | 3×f32（12 B） | |
| `0x26` | `particle_collision_Bounce` | 3×f32（12 B） | |
| `0x27` | `particle_collision_SpawnOnCollision` | 0 B | |
| `0x28` | `particle_collision_SpawnCopyOnCollision` | 0 B | |
| `0x29` | `particle_collision_SpawnBounceOnCollision` | 0 B | |
| `0x2A` | `particle_collision_KillOnCollision` | 0 B | |
| `0x2B` | `particle_spawn_MeshAttachEmission` | 1×int32（4 B） | **int**，不是 float |
| `0x2C` | `particle_spawn_TextureStartFrame` | 2×int32（8 B） | **两个 int** |
| `0x2D` | `particle_exec_TextureAnimation` | int32 + f32 + f32（12 B） | 首参 **int** |
| `0x2E` | `particle_exec_TextureNextFrame` | int32 + int32 + f32（12 B） | 前两参 **int** |
| `0x2F` | `particle_exec_AttachedSpawn` | 2×f32 + ref | |
| `0x30` | `particle_exec_ExitNode` | ref | 只有引用 |
| `0x31` | `particle_spawn_MeshAttachDirectionEmission` | int32 + f32（8 B） | 首参 **int** |
| `0x32` | `particle_exec_RandomAlpha` | 4×f32（16 B） | |
| `0x33` | `particle_spawn_RandomSizeAxis` | 4×f32（16 B） | |
| `0x34` | `particle_exec_SizeSpeedXY` | 6×f32（24 B） | |

- 表中没有的 id 不得写入；读取端遇到表外 id 应报错而不是跳过。
- `0x20` 的字符串参数同样按 `u32 len` + `len+1` 字节存放。
- `0x22` 的 7 个槽中，`.pt` 只能表达 6 个（第 4 个槽被文本格式跳过），见 9.3。

### 5.3 效果引用与嵌套

带 `s` 参数的命令（`0x1C`、`0x1D`、`0x2F`、`0x30`）在数值 payload 之后写一条引用记录：

```
u32  label "ParticleEffectReference"   0x11A888AA
u32  len ; char data[len + 1]
```

- 引用的是**名字**，不是下标或偏移。目标必须出现在同一个 `.ptb` 的 `Declarations` 表里；跨文件引用不存在。
- 被引用的效果自身也可以带引用记录，形成嵌套链（例如效果 A 周期性生成效果 B，B 再生成 C）。
- 组内改名必须同步改写所有引用行，否则引用悬空。
- `0x30` 只有引用记录、没有数值参数，记录在字符串之后立即结束。
- 文本层写 `particle_exec_RandomSpawn 0.4 10 30 "spark"` 时，`"spark"` 必须已经 `particle_effect_declare` 过；声明顺序本身不影响引用解析。

---

## 6. 两个更新数组（`upd_a` / `upd_b`）

`Effect_t` 有**两个**独立的更新数组，各有自己的计数，而不是一条连续列表。

**切分规则**：按命令名逐条分类。

- 命令名以 `particle_spawn_` 开头 → `upd_a`
- 其余（`particle_exec_*`、`particle_collision_*`）→ `upd_b`

没有任何例外。`0x2B` 是 `particle_spawn_MeshAttachEmission`，按前缀自然落在 `upd_a`。

**文本顺序**：`.pt` 只有一条扁平命令序列，写出二进制时 `upd_a` 在前、`upd_b` 在后。读取二进制生成文本时，按 `upd_a` 的全部记录、再按 `upd_b` 的全部记录输出。

**不要**用"第一条 `exec_*` 之前切分"来实现：手写 `.pt` 允许交错，交错时按前缀分类与按位置切分会得到不同结果。写入端必须先全表分类，再分别计数。

`particle_spawn_density` 是 `Effect_t` 的标量字段，**不产生** `Update_t`。`ResetPosition` / `ResetVelocity` / `ResetRotation` / `RandomSpin` 产生 0 字节 payload，但仍然各占一条记录。

---

## 7. updater 参数语义

### 7.1 粒子记录与单位

粒子池步长 64 字节。写入端要换算的字段：

| 字段 | 偏移 | 类型 | 单位 |
|---|---|---|---|
| `pos` | +0/+4/+8 | f32×3 | 世界单位 |
| `age` | +12 | u16 | tick（1 tick = 1/100 s） |
| `maxage` | +14 | u16 | tick |
| `vel` | +16/+20/+24 | f32×3 | 单位 / tick |
| `size` | +28 | u16 | 1/512 单位；写入时 `× 512` |
| `rotation` | +30 | u16 | π/32768 rad；写入时 `× 32768/π` |
| RGBA | +32/+36/+40/+44 | f32×4 | 0..1，A 在 +44 |
| 链接下标 a / b | +48/+50 | u16 | 池内下标；`0x4001` 表示无链接 |
| `flags` | +52 | u8 | bit0 = 存活；bit1 = 自转方向；bit2 = 已附着网格 |
| 当前纹理帧 | +53 | u8 | 帧号 |
| `size2`（副轴） | +54 | u16 | 1/512 单位 |
| 贴花 / 网格指针 | +56 | ptr | — |

所有 `pos` / `vel` 的改动都是**每 tick** 的增量，不是每秒。

### 7.2 共用惯用法

| 惯用法 | 形式 |
|---|---|
| 随机源 | `rand() / 32767.0` → `u ∈ [0, 1]` |
| 基值 + 散布 | `value = base + (2u − 1) × spread`（等价于 `base ± spread`） |
| 盒 | 参数是**中心 + 半长**，不是 min/max；每轴独立取 `center + (2u−1) × half` |
| 球 / 圆盘 | 拒绝采样到半径内；`CylindrycalPosition` 是 XZ 圆盘且 `y` 恒不变 |
| 年龄窗 | `age ∈ [from, to]` 才生效，`age` 单位是 tick |
| 自转方向 | `flags.bit1` 决定旋转增量的符号 |

### 7.3 逐 id 参数角色

参数角色按 `payload` 顺序列出，顺序即写入顺序。

| id | 命令 | 参数角色 | 写 | 机制 |
|---|---|---|---|---|
| `0x01` | `particle_spawn_BoxPosition` | center.xyz, half.xyz | pos | `pos += 盒内均匀随机点` |
| `0x02` | `particle_spawn_SphericalPosition` | radius, radius.spread | pos | `pos += 半径 (radius ± spread) 球内随机点` |
| `0x03` | `particle_spawn_CylindrycalPosition` | radius, radius.spread | pos | `pos.xz += 圆盘内随机点`，`y` 不变 |
| `0x04` | `particle_spawn_RandomSize` | size, size.spread | size, size2 | `size = size2 = (size ± spread) × 512` |
| `0x05` | `particle_spawn_BoxVelocity` | center.xyz, half.xyz | vel | 同 `0x01`，加到 `vel` |
| `0x06` | `particle_spawn_StarVelocity` | origin.xyz, speed, speed.spread | vel | `vel += normalize(pos − origin) × (speed ± spread)` |
| `0x07` | `particle_spawn_RandomRotation` | angle, angle.spread | rot | `rot += (angle ± spread) × 32768/π × 方向` |
| `0x08` | `particle_spawn_BoxColor` | rgba.from.r/g/b/a, rgba.spread.r/g/b/a | RGBA | `RGBA = from ± spread` |
| `0x09` | `particle_spawn_PerlinAlpha` | offset.xyz, alpha.amp, alpha.base | alpha | `A = perlin(pos·scale + t·speed + offset) × amp + base` |
| `0x0A` | `particle_spawn_RandomTime` | lifetime, lifetime.spread | maxage | `maxage = lifetime ± spread`，下限 1 |
| `0x0B` | `particle_spawn_DelayTime` | delay, delay.spread | age | `age = delay ± spread` |
| `0x0C` | `particle_spawn_ResetPosition` | — | pos, flags | `pos = 0`，清附着位 |
| `0x0D` | `particle_spawn_ResetVelocity` | — | vel | `vel = 0` |
| `0x0E` | `particle_spawn_ResetRotation` | — | rot | `rot = 0` |
| `0x0F` | `particle_spawn_MeshEmission` | speed.normal | pos, vel, flags | 面内按面积加权取点；`vel += 面法线 × speed` |
| `0x10` | `particle_spawn_MeshPosition` | — | pos | `pos += 网格包围盒中心` |
| `0x11` | `particle_spawn_RandomSpin` | — | flags | `flags.bit1 = 2 × rand()%2` |
| `0x13` | `particle_exec_Chain` | link.a, link.b | pos | `pos += (n[+48] − pos) × a + (n[+50] − pos) × b` |
| `0x14` | `particle_exec_SinWave` | freq, amp.xyz | pos | `pos += amp × sin(age × freq)` |
| `0x15` | `particle_exec_SpeedLimit` | clamp.min.xyz, clamp.max.xyz | vel | 每个分量 `vel = clamp(vel, min, max)` |
| `0x16` | `particle_exec_CorkScrew` | pivot.xyz, yaw, pitch, roll | pos | 每 tick `pos = R(yaw,pitch,roll) × (pos − pivot) + pivot` |
| `0x17` | `particle_exec_SizeSpeed` | size.delta, age.from, age.to | size, size2 | 窗内 `size = size2 += delta × 512` |
| `0x18` | `particle_exec_Acseleration` | center.xyz, half.xyz, age.from, age.to | vel | 窗内 `vel += 盒内均匀随机点` |
| `0x19` | `particle_exec_RotationSpeed` | rot.speed, age.from, age.to | rot | 窗内 `rot += speed × 32768/π × 方向` |
| `0x1A` | `particle_exec_ColorSpeed` | rgba.delta.r/g/b/a, age.from, age.to | RGBA | 窗内 `RGBA += delta` |
| `0x1B` | `particle_exec_PerlinAlphaNoise` | offset.xyz, alpha.amp, alpha.base | alpha | 与 `0x09` 同公式 |
| `0x1C` | `particle_exec_RandomSpawn` | probability, age.from, age.to, name | spawn | 窗内且 `rand ≤ probability` → 生成 `name` |
| `0x1D` | `particle_exec_GroundSpawn` | height, name | spawn | `pos.y ≤ height` → 生成 `name` |
| `0x1E` | `particle_exec_GroundKill` | height | kill | `pos.y < height` → 杀粒子 |
| `0x1F` | `particle_exec_Everywhere` | offset.xyz, wrap.xyz | pos | 按 `wrap` 周期折回并加 `offset` |
| `0x20` | `particle_exec_Decaling` | 8×f32, 2×int32, str | decal | 贴花的创建与逐帧推进 |
| `0x21` | `particle_exec_Slowing` | speed.delta, count.threshold | vel | `abs(v) ≤ delta → v = 0`；否则 `v ×= abs(v)/(abs(v) − delta)`；达到阈值同样清零 |
| `0x22` | `particle_exec_Interpolation` | pos0.xyz, pos.spread.xyz | pos | 首个粒子建基线，其余沿基线推进并逐轴散布 |
| `0x23` | `particle_exec_TimeKill` | count.threshold | kill | 计数 ≥ 阈值时杀粒子；`0` = 不触发 |
| `0x24` | `particle_exec_Jittering` | jitter.xyz, interval | pos | **全局**计数器 ≥ `interval` → `pos += rand(±jitter)`，计数器清零 |
| `0x25` | `particle_exec_PerlinVelocityNoise` | offset.xyz | pos | `pos.i += 2 × perlin(...) × offset.i`（同一组数兼作相位与幅度） |
| `0x26` | `particle_collision_Bounce` | normal.xyz | vel, pos | `vel = vel − 2(vel·n)n`；`pos = 碰撞点` |
| `0x27` | `particle_collision_SpawnOnCollision` | — | spawn | 碰撞时在碰撞点生成新粒子 |
| `0x28` | `particle_collision_SpawnCopyOnCollision` | — | spawn | 碰撞点复制本粒子 |
| `0x29` | `particle_collision_SpawnBounceOnCollision` | — | spawn | 碰撞点生成反射速度的新粒子 |
| `0x2A` | `particle_collision_KillOnCollision` | — | kill | 碰撞时杀粒子 |
| `0x2B` | `particle_spawn_MeshAttachEmission` | vertex.index | pos, flags | `pos += 顶点 #index 位置`，置附着位 |
| `0x2C` | `particle_spawn_TextureStartFrame` | frame.from, frame.to | frame | `from + rand() % (to + 1 − from)`；`from == to` 时把上限改成 `to + 1` |
| `0x2D` | `particle_exec_TextureAnimation` | frame.step, age.from, age.to | frame | 窗内每 `step+1` tick：`frame = (frame+1) % frames_dim²` |
| `0x2E` | `particle_exec_TextureNextFrame` | frame.from, frame.to, frame.at | frame | `age == at` → `frame = from + rand() % (to − from)` |
| `0x2F` | `particle_exec_AttachedSpawn` | age.from, age.to, name | spawn | 窗内按目标对象的计时器挂接生成 |
| `0x30` | `particle_exec_ExitNode` | name | spawn | 效果计数超过目标计数时挂接生成 |
| `0x31` | `particle_spawn_MeshAttachDirectionEmission` | vertex.index, speed.normal | pos, vel, flags | `pos += 顶点位置`；`vel += 顶点法线 × speed` |
| `0x32` | `particle_exec_RandomAlpha` | age.from, age.to, alpha.from, alpha.to | alpha | 窗内 `A = from + rand() × (to − from)` |
| `0x33` | `particle_spawn_RandomSizeAxis` | size, size.spread, size2, size2.spread | size, size2 | `size = (a0 ± a1)×512`；`size2 = (a2 ± a3)×512` |
| `0x34` | `particle_exec_SizeSpeedXY` | size.delta, size2.delta, age1.from, age1.to, age2.from, age2.to | size, size2 | 窗1 内 `size += a0×512`；窗2 内 `size2 += a1×512` |

`0x20` 的 8 个 f32 与贴花对象的状态高度耦合，逐项名称不固定，写入端按顺序原样搬运即可。

### 7.4 逐 id 注意事项

| id | 注意 |
|---|---|
| `0x01` / `0x05` | 盒参数是"中心 + 半长"，没有 min/max 形式；半长为 0 时退化为固定点。 |
| `0x02` / `0x03` | 球会改 `y`，圆柱圆盘不会；两者都在半径内拒绝采样，密度在体积 / 面积上均匀。 |
| `0x04` / `0x33` | 尺寸量化为 1/512，绝对值小于 1/512 的尺寸会被截断成 0。 |
| `0x06` | `origin` 是绝对坐标；速度方向由 `pos − origin` 归一化得到。 |
| `0x07` / `0x19` | 角度存储为 u16、步长 `π/32768`；单次增量超过 `2π` 会绕回。 |
| `0x0A` | `maxage` 至少 1 tick，负值按 1 处理。 |
| `0x0B` | 直接把 `age` 设成延迟值，粒子一出生就处于"已存活 delay tick"的状态。 |
| `0x0F` | 需要 atom 侧 `meshemission=true` 且模型存在，否则没有发射面。 |
| `0x10` | 只取包围盒中心，不做表面采样。 |
| `0x16` | 只旋转不位移；`pivot` 是绝对坐标，`yaw/pitch/roll` 是每 tick 的增量。 |
| `0x17` / `0x34` | 增量单位是 1/512 尺寸，年龄窗单位是 tick；两个窗口互不影响。 |
| `0x18` | 8 个参数的最后两个是年龄窗，不是速度。 |
| `0x1C` / `0x1D` / `0x2F` / `0x30` | `s` 必须是同组内已声明的效果名；引用记录是"label + 字符串"，不是裸名字。 |
| `0x1F` | `wrap` 的分量用作除数，不能为 0。 |
| `0x21` | `delta` 取负表示相对减速；`threshold = 0` 表示不启用计数清零。 |
| `0x22` | 二进制 7 槽、文本 6 槽，第 4 槽只在二进制里存在。 |
| `0x23` | 参数是计数阈值，`0` 表示永不触发；它不是寿命。 |
| `0x24` | 计数器是整个效果共享的，多个 `Jittering` 会互相打乱节奏。 |
| `0x26` | `normal` 必须是单位向量，反射公式才成立。 |
| `0x2B` / `0x31` | 顶点下标是 int，必须小于网格顶点数；`0x2B` 的参数槽不是 float。 |
| `0x2C` | `from == to` 时上限自动加 1，保证至少能取到一帧。 |
| `0x2D` | 取模用的是 `particle_frames_dim²`，该字段必须 ≥ 1。 |
| `0x2E` | 取模范围是 `to − from`，必须 `to > from`。 |
| `0x30` | 只带引用，没有数值参数；引用记录之后记录立即结束。 |

---

## 8. 参数类型

磁盘上每个数值槽都是 4 字节。哪些槽按 int 解释、哪些按 f32 解释，由命令决定：

| 命令 | 逐参数类型 |
|---|---|
| `particle_spawn_MeshAttachEmission` | `i` |
| `particle_spawn_MeshAttachDirectionEmission` | `i, f` |
| `particle_spawn_TextureStartFrame` | `i, i` |
| `particle_exec_TextureAnimation` | `i, f, f` |
| `particle_exec_TextureNextFrame` | `i, i, f` |
| `particle_exec_Decaling` | `f × 8, i, i` |
| 其余全部 updater | 全部 `f` |

规则：

1. 除上表列出的槽位外，所有 updater 数值参数都是 **f32**。
2. `Effect_t` 的 `scalar[]` 里只有 `scalar[5]`、`scalar[9]`、`scalar[10]` 是 f32，其余是 int。
3. 门控字段的类型见 4.3；`f172`、`f180`、`f152`、`f100`、`f6432`–`f6440` 是 f32，`f6416` 是两个 f32 打包成的 u64，其余是 int。
4. `.pt` 文本本身不区分 int 与 float：`particle_spawn_texturestartframe 0 9` 的两个数是 int，`particle_exec_chain 0.1 0.2` 的两个数是 f32。读取端必须按命令查表。

**这一区分不会在字节级往返中暴露**：`00 00 00 09` 无论按 int32 还是 f32 打包都是同样的 4 字节。错误只会表现为"`.ptb` → `.pt` 生成的文本里数值变成 0 或 `1e-45` 级垃圾"，再编译回二进制时静默丢失数据。

---

## 9. 读写规则

### 9.1 字节级往返

一个正确的读取端 + 写入端对同一文件必须逐字节还原。要求：

1. **精确消费到文件末尾**。解析结束后偏移必须等于文件长度；任何字段错位都会在这里暴露。
2. **按版本字逐字段判断**，不要为不存在的门控字段预留或写入空间。
3. **两个更新数组各自计数**，计数写入位置固定（`n1` 在 `f132` 之后、`n2` 在 `upd_a` 之后）。
4. **空串写 5 字节**。
5. **没有对齐填充**；不要为了 4 字节对齐插入任何字节。
6. **按 `type_id` 表写 payload**；0 字节 payload 的命令也要写出完整的 label + `type_id`。
7. 带引用的命令，引用记录紧跟在数值 payload 之后，顺序不可交换。

满足以上条件的实现，对任意合法 `.ptb` 都能做到"解析 → 写回"字节相同。

### 9.2 文本往返与精度

`.pt` 的文本原生精度是 6 位小数（`%f` 风格），而 binary32 需要最多 9 位有效数字才能精确还原。因此：

- **`.ptb` → `.pt`**：用最短可精确还原的十进制表示（9 位有效数字），不要固定 6 位。固定 6 位会让部分数值差 1 ULP，且包围盒这类数值会明显偏移。
- **`.pt` → `.ptb`**：按命令的 int / f32 归属解析（第 8 节），`i` 槽取整、`f` 槽取浮点。
- **负零**必须保留符号：`-0.0` 与 `0.0` 的位模式不同，不能被规整成 0。
- **NaN / Inf**：文本可以写 `nan` / `-nan` / `inf` / `-inf`，但十进制文本保不住 NaN 的尾数位。需要精确往返时，在对应行末加注释 `# nanbits 0x<32 位十六进制>@<槽位>`（例如 `# nanbits 0xFFFFFFFF@2`）；读取文本的工具按注释还原位模式，不读注释的一方会忽略它。
- **未命名的 `type_id`**：遇到没有命令名的 id 时，不要把记录丢掉；保留一条带原始数值的注释记录，编译时原样写回，才能维持字节级往返。
- **`Main effect`**：它存在 `.ptb` 里，但不由任何 `Effect_t` 字段决定，也不能从效果列表顺序推导。写入规则是取 `particle_tool_cmd_0`，没有则取 `particle_tool_cmd_1`，都没有则取第一条声明；把 `.ptb` 转成 `.pt` 时把 `main` 写回 `particle_tool_cmd_0`，这样文本往返不会改变它。

### 9.3 二进制比文本多存的值

`.pt` 表达能力弱于 `.ptb`，以下差异属于格式本身，不是实现缺陷：

| 情况 | 二进制 | 文本 | 处理方式 |
|---|---|---|---|
| `particle_exec_Interpolation` | 7 个 f32 | 只能写 6 个（第 4 槽被跳过） | 生成文本时丢弃第 4 槽；编译文本时补 0 并给出警告 |
| `particle_effect_scaling` | u32，0 或 1 | 写 `1` 或整行省略 | 省略与写 0 在二进制中无法区分，按 0 处理 |
| `particle_effect_rotation` 全零 | 4 个 0 | 可以整行省略 | 省略等价于全零；生成文本时总是写出该行 |
| `particle_tool_cmd_1` | 不存 | 可以写 | 只影响编辑器，不参与运行时 |
| `particle_tool_mesh` / `particle_tool_animation` | 不存 | 可以写 | 只影响编辑器；网格发射不依赖它们 |

### 9.4 常见错误

1. **把 f32 槽当 int 读**：`emissionrate`、`lightning_width`、`lightning_scale`、`spawn_density` 等会得到天文数字。
2. **把 int 槽当 f32 读**：小整数会变成 `1e-45` 级垃圾，写回文本时被截断成 `0`，造成静默丢数据。
3. **按位置切分更新数组**：应改为按命令名前缀逐条分类。
4. **空串按 4 字节处理**：整条记录从此错位。
5. **假定存在 4 字节对齐**：会在 label 后插入多余字节。
6. **只支持版本 17**：版本 14 / 16 的文件会在 `Effect_t` 中段错位。
7. **用 `particle_tool_mesh` 期待网格发射**：该命令不进入二进制，网格来自 `.atom`。
8. **按拼写习惯改写 `Acseleration` / `CylindrycalPosition`**：命令将不被识别。
9. **用 6 位小数生成 `.pt`**：包围盒与部分参数无法精确还原。
10. **声明数与效果块数不一致**：读取端在第一个 `Effect_t` 之后必然错位。

### 9.5 量化与取值范围

粒子字段是定点 / 窄整型，文本里的浮点值在写入时会被量化：

| 量 | 存储 | 步长 / 编码 | 有效范围 |
|---|---|---|---|
| `age` / `maxage` | u16 | 1 tick = 10 ms | 0–65535 tick（655.35 s） |
| `size` / `size2` | u16 | 1/512 | 0–127.99 |
| `rotation` | u16 | `π/32768` ≈ 9.59e-5 rad | 0–2π，超出后绕回 |
| 纹理帧 | u8 | 1 | 0–255 |
| 链接下标 | u16 | 1 | `0x4001` 表示无链接 |
| `flags` | u8 | 位域 | bit0 存活 / bit1 自转方向 / bit2 已附着 |
| RGBA | f32×4 | — | 0–1 |
| `pos` / `vel` | f32×3 | — | 世界单位 / 单位每 tick |

写入端不做范围检查：超出 u16 / u8 容纳范围的值会被截断或绕回。需要精确的尺寸或角度时，按上表的步长取整后再写。

---

## 10. 网格发射

**结论**：网格发射路径不携带网格名。`particle_spawn_MeshEmission` 只声明"从网格表面发射"这一行为，它唯一的参数是沿法线的初速；发射面来自挂载它的 `.atom`。`Effect_t` 另有一个 `mesh` 字符串槽，服务于实例化渲染，与网格发射是两条独立路径（见本节末尾）。

运行机制：

1. `.atom` 的 attachment 块引用 `.ptb`，并用 `meshemission=true` 打开网格发射开关。
2. 发射面取 **atom 自己的模型**，即该 atom 渲染所用的 `.bma`（蒙皮网格）或 `.bms`（静态网格）。
3. 粒子在网格面内按面积加权取随机点，初速沿面法线乘 `particle_spawn_MeshEmission` 的参数。
4. 顶点级发射用 `particle_spawn_MeshAttachEmission`（顶点下标）与 `particle_spawn_MeshAttachDirectionEmission`（顶点下标 + 法线速度）。

因此任何带 `.bma` / `.bms` 的 atom，只要挂一个含 mesh 发射 updater 的 `.ptb` 并置 `meshemission=true`，粒子就会从模型表面发射，不需要在 `.pt` / `.ptb` 里指定任何网格。

所需的资源：

| 资源 | 作用 |
|---|---|
| `.ptb` | 提供发射参数与其余 updater |
| `.atom` | 提供网格与 attachment 挂点 |
| `.bma` / `.bms` | 发射面（atom 自身的模型） |
| `.bsa` | 动画槽引用的资源类型；网格发射不需要 |

`Effect_t` 末尾的 `mesh` / `animation` 字符串槽是另一条独立路径：它让每个存活粒子实例化一个 `.bms` / `.bma` 网格（一个粒子 = 一个实例），实例位置与朝向跟随粒子的 `pos`、`effect_rotation` 与 `axis_type`。不需要实例化渲染时，这两个槽写成空串（`u32 0` + NUL）。

---

## 11. 部署与命名

### 11.1 文件命名

- 扩展名必须是 `.ptb`；`.pt` 不会被加载。
- `.atom` 的 `file=` 只写文件名，例如 `file=viking_skin_emission.ptb`，不写目录。
- 文件名必须与 `file=` 完全一致；同一目录下不要放同名的大小写变体。
- 一个 `.ptb` 是一个完整效果组，组内可以有多个效果；组内的效果名与文件名无关。

### 11.2 放置位置

- `.ptb` 放在归档中与其它粒子文件相同的目录层。
- 官方归档把粒子文件放在归档根；扩展归档也可以把它们放在 `particles/` 子目录下，引用方式不变（仍然是 `file=<name>.ptb`）。
- `.pt` 只是源文件，不必随包发布。
- `.ptb` 可以与引用它的 `.atom` 位于不同目录，两者通过文件名匹配，不通过相对路径。

### 11.3 `.atom` attachment 块

```
attachments {
  1 {
    particle {
      trans=0/-0.6/0/0/-0/0/1
      animation=idle
      frame=40/90
      file=magic_gift_runetable_cloudeff.ptb
      meshemission=true
    }
  }
}
```

| key | 含义 |
|---|---|
| `file` | 粒子文件名，必填 |
| `animation` | 触发该 attachment 的 atom 动作名 |
| `frame` | 动作中的帧区间 `A/B`；必须是真实区间，写 `0/1` 只会播 1–2 帧 |
| `trans` | 7 个 float：`x/y/z/rx/ry/rz/scale` |
| `meshemission` | `true` 时打开网格发射，网格取 atom 自身模型 |

- 常驻效果（例如持续燃烧）挂在默认 / idle 动作上；触发式效果挂在 `attack`、`move` 等动作上。
- 一个 atom 可以挂多个 `particle` attachment，各自独立引用不同的 `.ptb`。

### 11.4 完整示例

下面是一个可编译为 `.ptb` 的最小效果组，覆盖声明段、效果段与编辑器段：

```
# declarations
particle_effect_declare "main"

# effects
particle_effect "main"
particle_texture "fx_star_small.dds"
particle_type 0
particle_layer 1
particle_blend 1 1 1
particle_emissionrate 30.0
particle_emissionlimit 48
particle_lifetime 40 70
particle_restarttime 0
particle_restartrandtime 0 0
particle_spawn_density 1.0
particle_emission_radius 0.5
particle_perlin_scale 1.0 1.0 1.0
particle_perlin_speed 0.5 0.5 0.5
particle_lightning_segments 0
particle_lightning_width 0.0
particle_lightning_scale 0.0
particle_lightning_step 0
particle_lightning_min_step 0
particle_lightning_max_step 0
particle_render_pos_jitter 0.0
particle_render_boost 1
particle_frames_dim 1
particle_animation_start_frame 0
particle_letter_spacing 1.0
particle_random_alpha 1.0 1.0
particle_axis_type 0
particle_effect_rotation 0 0 0 0
particle_effect_scaling 1

particle_spawn_BoxPosition 0 0 0 0.1 0.1 0.1
particle_spawn_BoxVelocity 0 0 0.2 0.05 0.05 0.05
particle_spawn_RandomSize 0.5 0.1
particle_spawn_BoxColor 1 1 1 1 0 0 0 0

particle_exec_SizeSpeed -0.002 0 70
particle_exec_ColorSpeed 0 0 0 -0.02 0 70

# extra information for particle tool
particle_tool_cmd_0 "main"
particle_tool_bounds -1.0 -1.0 -1.0 1.0 1.0 1.0
```

对应到二进制：

- 声明表只有 `"main"`，计数为 1；`Effects` 下只有一个 `Effect_t`。
- `particle_tool_bounds` 写入容器头的 `bounds_min` / `bounds_max`。
- 四条 `particle_spawn_*` 进入 `upd_a`（`n1 = 4`），两条 `particle_exec_*` 进入 `upd_b`（`n2 = 2`）。
- `particle_tool_cmd_0 "main"` 使 `Main effect` 为 `"main"`。
- 版本取 17 时，`particle_effect_rotation` 与 `particle_effect_scaling` 都会落盘；若改写成版本 14，这两行会被丢弃。
