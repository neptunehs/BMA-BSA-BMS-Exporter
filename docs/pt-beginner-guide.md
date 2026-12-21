# `.pt` 粒子脚本初学者指南

> 配套工具：`gui/ptb-viewer/gui_ptb_viewer.py`（左栏写 `.pt`，右栏看粒子效果）。
> 本指南列出本预览器 `pt_to_ptb.py` 能接受的**全部 85 个关键字**：文件/工具级 8 个、
> 效果属性 26 个、spawn 出生更新 21 个、exec 每 tick 更新 25 个、碰撞更新 5 个。
> 关键字一律写**小写**，拼写必须逐字一致。

## ⚠️ 必须先知道的 32 限制

**每个 `particle_effect` 里的 `particle_exec_*` 行不能超过 32 行（32 条记录）；
`particle_spawn_*` 行同样不能超过 32 行（32 条记录）。**

- 这是 Crossworlds 引擎的固定表槽位限制：每个效果有 32 个 spawn 槽和 32 个 exec 槽；
  超出的记录会写坏相邻字段，轻则被截断，重则崩溃/加载失败。
- kbse 的 `ptbexecup` 插件只把 **`.ptb` 文件的 exec 上限扩到 64**，
  spawn 仍是 32，而且不是所有运行环境都装了插件——**不要依赖它**。
- 空行和 `#` 注释不算记录，但本指南建议你连空行带注释一起，把完整示例也控制在
  32 行以内，方便阅读和排查。

---

## 1. 最基本规则（先读这一节）

1. **一行一条命令**：`命令 参数 参数 ...`，用空格分隔；不要写逗号、分号、括号。
2. `#` 开头到行尾是注释；空行随意写，二进制 `.ptb` 不保存空行和注释。
3. 字符串参数必须加双引号：`particle_texture "fx_star.dds"`；
   数字参数不加引号，可以写整数、小数、负数、科学计数法。
4. 颜色和 alpha 通常按 **0.0 ~ 1.0** 写（比如红色 `1 0 0 1`）。
5. 文件固定分三段：
   - **声明段**：每个效果写一行 `particle_effect_declare "名字"`；
   - **效果段**：每个效果以 `particle_effect "名字"` 开头，属性与更新写在它下面；
   - **工具段**：`particle_tool_bounds` / `particle_tool_cmd_0` 等放最后。
6. **声明数必须等于效果块数**，名字一一对应。
   例如声明了 `"main"`，后面就必须有一个 `particle_effect "main"`。
7. `particle_spawn_*` 在粒子**出生时执行一次**；`particle_exec_*` 在粒子**存活期间每 tick 执行**；
   `particle_collision_*` 需要碰撞才触发。
8. 1 tick = 0.01 秒（100 Hz）。时间和寿命参数基本都以 tick 为单位。
9. `particle_lifetime` **不是单个粒子的寿命**，而是发射器的“持续发射时间、启动延迟”；
   单个粒子寿命用 `particle_spawn_randomtime` 控制。
10. 在左侧改完代码后点顶部 **预览**：成功就重新播放，失败会在状态栏和右侧画布用红字
    报出具体行号与原因。确认没问题再点 **保存ptb**。

### 常见错误

- 拼错命令名、写成大写、漏/多参数 → 预览直接报错并给行号。
- 写了不在本表里的命令名（例如引擎内部名 `particle_effect_mesh`、
  `particle_restarttime`）→ 本转换器不收，请用表里的
  `particle_tool_mesh`、`particle_restartrandtime`。
- `particle_spawn_boxposition` 的后 3 个数是**半长**，不是最大值。
- 颜色发黑/看不见：检查 `particle_blend` 是否为 `1 5 2`（叠加发光）或 `1 5 6`（透明混合），
  检查 alpha 是不是被写成了 0。

---

## 2. 26 行可运行模板（可直接复制进左栏）

下面这个模板已实测可编译并能在预览器里看到橙色上升粒子。
先改颜色就找 `particle_spawn_boxcolor` 那一行。

```text
# 1) 声明（名字必须和下面的效果一一对应）
particle_effect_declare "main"

# 2) 效果：从 particle_effect 开始
particle_effect "main"
particle_texture "fx_star_small.dds"
particle_type 0
particle_layer 1
particle_blend 1 5 2
particle_emissionrate 40.0
particle_emissionlimit 64
particle_lifetime 0 0
particle_axis_type 0
particle_render_boost 1
particle_spawn_boxposition 0 0 0 0.1 0.1 0.1
particle_spawn_randomsize 0.2 0.05
particle_spawn_boxcolor 1 0.8 0.2 1 0 0 0 0
particle_spawn_boxvelocity 0 0.05 0 0 0 0
particle_spawn_randomtime 40 10
particle_spawn_randomrotation 0 30
particle_exec_colorspeed 0 0 0 -0.03 10 50
particle_exec_sizespeed -0.01 10 60

# 3) 编辑器信息（放在所有效果后面）
particle_tool_bounds -1 -1 -1 1 1 1
particle_tool_cmd_0 "main"
```

新写一个效果时，最简单的套路是：

1. 写 `particle_effect_declare "名字"`；
2. 写 `particle_effect "名字"`；
3. 从模板复制核心属性（`particle_type`、`particle_layer`、`particle_blend`、
   `particle_emissionrate`、`particle_emissionlimit`、`particle_lifetime`）；
4. 加 1~3 条 `particle_spawn_*`（从哪里出生、多大、什么颜色、活多久）；
5. 加 0~2 条 `particle_exec_*`（怎么动、怎么变色/变大）；
6. 最后别忘了 `particle_tool_bounds` 和 `particle_tool_cmd_0 "名字"`。

---

## 3. 全部可用关键字

### 3.1 文件 / 工具级关键字（8 个）

| 关键字 | 参数 | 用途 / 用法 |
|---|---|---|
| `particle_effect_declare` | `"名字"` | 声明一个效果名；必须与后面的效果块一一对应，数量相等 |
| `particle_effect` | `"名字"` | 开始一个效果块；下面的属性与更新行都属于它，直到下一个 `particle_effect` |
| `particle_texture` | `"文件.dds"` | 该效果用的贴图；文件名带双引号；找不到时预览用白纹理（颜色仍显示） |
| `particle_tool_mesh` | `"文件.bma/.bms"` | 该效果用的网格名（写在 `particle_effect` 块内） |
| `particle_tool_animation` | `"文件.bsa"` | 该效果用的网格动画名（写在 `particle_effect` 块内） |
| `particle_tool_bounds` | `minx miny minz maxx maxy maxz` | 编辑器包围盒，6 个浮点数；只影响编辑器显示范围，一般写 `-1 -1 -1 1 1 1` |
| `particle_tool_cmd_0` | `"名字"` | 默认播放哪个效果；决定 `.ptb` 的 Main effect，写一个已声明的效果名 |
| `particle_tool_cmd_1` | `"名字"` | 备用效果名；`cmd_0` 缺失时才用它决定 Main effect |

### 3.2 效果核心属性（26 个，写在 `particle_effect` 块内）

| 关键字 | 参数 | 用途 / 用法 |
|---|---|---|
| `particle_type` | `n` | 渲染类型（int）：`0`=普通贴图粒子（初学首选）；`4`=按 `axis_type` 放置的平面；`2`=点精灵簇；`3`=条带；`5`=网格实例 |
| `particle_effect_rotation` | `f f f i` | 效果旋转初值（3 个浮点 + 1 个整数）；不用就写 `0 0 0 0` |
| `particle_effect_scaling` | `0/1` | 效果缩放标志（0/1）；不用可省略，或写 `1` |
| `particle_layer` | `n` | 层级/空间位域（int）；初学写 `1` 即可（高级位控制局部空间、贴地、宿主速度等） |
| `particle_blend` | `op src dst` | 混合三元组（3 个 int）；`1 5 2`=叠加发光（推荐），`1 5 6`=普通透明混合 |
| `particle_emissionrate` | `f` | 每 tick 期望发射的粒子数（浮点）；1 tick=0.01 秒，常用 1~20，40 已经很密 |
| `particle_emissionlimit` | `n` | 同时存活粒子上限（int）；`0`=不限（预览器有 4096 保护） |
| `particle_lifetime` | `持续tick 延迟tick` | **发射器**的持续发射 tick 数与开始前延迟 tick 数；`0 0`=立刻并一直发射；持续写 `0`=不自动停 |
| `particle_restartrandtime` | `n n` | 重启时间随机区间（两个 int）；普通效果不用写，或写 `0 0` / `0 1` |
| `particle_perlin_scale` | `f f f` | Perlin 噪声空间尺度；不用写 `1 1 1` |
| `particle_perlin_speed` | `f f f` | Perlin 噪声时间速度；不用写 `0 0 0` |
| `particle_lightning_segments` | `n` | 闪电/丝带分段数（int）；普通 type 0 不用写 |
| `particle_lightning_width` | `f` | 闪电/丝带宽度（浮点） |
| `particle_lightning_scale` | `f` | 闪电/丝带缩放（浮点） |
| `particle_lightning_step` | `n` | 闪电步进（int） |
| `particle_lightning_min_step` | `n` | 闪电最小步进（int） |
| `particle_lightning_max_step` | `n` | 闪电最大步进（int） |
| `particle_axis_type` | `n` | 平面方向（type 4 用）：`0`=默认竖直面；`1`=平铺地面；`3`=朝向相机；初学写 `0` |
| `particle_render_pos_jitter` | `f` | 渲染位置抖动（浮点）；不需要写 `0` |
| `particle_render_boost` | `n` | 渲染增益（int）；普通效果写 `1`，type 2 用来展开点簇数量 |
| `particle_frames_dim` | `n` | 序列帧网格边长（int）；总帧数 = 边长×边长，`1`=单帧 |
| `particle_spawn_density` | `f` | 出生密度标量（浮点）；普通效果写 `0` 或省略 |
| `particle_emission_radius` | `f` | 发射半径（浮点）；需配合特定 layer 位，普通效果写 `0` |
| `particle_animation_start_frame` | `n` | 序列帧起始帧号（int），普通写 `0` |
| `particle_letter_spacing` | `f` | 文字粒子字距（浮点），普通写 `0` |
| `particle_random_alpha` | `f f` | 随机 alpha 的两个参数（浮点）；普通写 `0 0` |

> 说明：没写的属性保持默认值；初学时按模板写最保险。

### 3.3 `particle_spawn_*` — 出生时执行一次（21 个）

> 下面参数里 `f` 表示小数、`n` 表示整数、`"名字"` 表示带双引号的字符串。
> 未特别标注的都是浮点数。

| 关键字 | 参数 | 用途 / 用法 |
|---|---|---|
| `particle_spawn_boxposition` | `cx cy cz hx hy hz` | 出生位置 += 盒中心 `(cx,cy,cz)` ± 每轴半长 `(hx,hy,hz)` 内的随机点；想固定一点就后三个写 0 |
| `particle_spawn_sphericalposition` | `radius spread` | 出生位置 += 半径 `radius ± spread` 的球内随机点 |
| `particle_spawn_cylindrycalposition` | `radius spread` | 出生位置 XZ += 圆盘内随机点，Y 不变（注意拼写是 `cylindrycal`） |
| `particle_spawn_randomsize` | `size spread` | 初始尺寸（世界单位）= `size ± spread`；主轴和副轴同尺寸 |
| `particle_spawn_boxvelocity` | `cx cy cz hx hy hz` | 初始速度 += 盒内随机速度；想向上飘可写 `0 0.05 0 0 0 0` |
| `particle_spawn_starvelocity` | `ox oy oz speed spread` | 初始速度 += 从 `(ox,oy,oz)` 指向粒子的方向 × `(speed ± spread)`（向外发散） |
| `particle_spawn_randomrotation` | `angle spread` | 初始旋转角 += `angle ± spread`（弧度）；旋转方向由 `randomspin` 决定 |
| `particle_spawn_boxcolor` | `r g b a sr sg sb sa` | 初始 RGBA = 前 4 个数 ± 后 4 个通道散布；不透明红：`1 0 0 1 0 0 0 0` |
| `particle_spawn_perlinalpha` | `ox oy oz amp base` | 用 Perlin 噪声设 alpha：`A = noise × amp + base` |
| `particle_spawn_randomtime` | `life spread` | **单个粒子寿命**（tick）= `life ± spread`，至少 1；如 `40 10` ≈ 0.3~0.5 秒 |
| `particle_spawn_delaytime` | `delay spread` | 出生时的初始年龄（tick）= `delay ± spread`，让粒子一出生就从生命中期开始 |
| `particle_spawn_resetposition` | 无参数 | 位置清零，并清除附着标记 |
| `particle_spawn_resetvelocity` | 无参数 | 速度清零 |
| `particle_spawn_resetrotation` | 无参数 | 旋转清零 |
| `particle_spawn_meshemission` | `speed` | 从宿主网格表面随机出生，沿面法线给速度 `speed`（需要提供宿主模型） |
| `particle_spawn_meshposition` | 无参数 | 位置移到网格包围盒中心（官方语料未出现） |
| `particle_spawn_randomspin` | 无参数 | 随机决定旋转方向（正/反） |
| `particle_spawn_meshattachemission` | `index`（int） | 位置设为网格第 `index` 个顶点（⚠ 预览器暂不支持此 id） |
| `particle_spawn_texturestartframe` | `from to`（int int） | 初始序列帧在 `from..to` 中随机取一帧 |
| `particle_spawn_meshattachdirectionemission` | `index speed`（int + 小数） | 位置设为网格第 `index` 个顶点，沿该点法线给速度 `speed`（⚠ 预览器暂不支持） |
| `particle_spawn_randomsizeaxis` | `size spread size2 spread2` | 两个轴分别设初始尺寸：轴1=`size±spread`，轴2=`size2±spread2` |

### 3.4 `particle_exec_*` — 每 tick 执行（25 个）

带年龄窗的命令只在 `age ∈ [from, to]`（单位 tick）时生效。

| 关键字 | 参数 | 用途 / 用法 |
|---|---|---|
| `particle_exec_chain` | `a b` | 与前后相邻粒子互相拉扯：位置 += 邻居差 × 系数 a/b |
| `particle_exec_sinwave` | `freq ampx ampy ampz` | 位置 += `(ampx,ampy,ampz) × sin(age × freq)`，正弦摆动 |
| `particle_exec_speedlimit` | `minx miny minz maxx maxy maxz` | 速度每个分量限制在 `[min, max]` |
| `particle_exec_corkscrew` | `px py pz yaw pitch roll` | 每 tick 绕轴心 `(px,py,pz)` 按 yaw/pitch/roll（弧度）旋转位置 |
| `particle_exec_sizespeed` | `delta from to` | 年龄在 `[from,to]` 内时，每 tick 尺寸增加 `delta`（世界单位；负值缩小） |
| `particle_exec_acseleration` | `cx cy cz hx hy hz from to` | 年龄在窗内时，每 tick 速度 += 盒内随机加速度（注意拼写 `acseleration`） |
| `particle_exec_rotationspeed` | `speed from to` | 窗内每 tick 旋转 += `speed` 弧度（正负由方向标志决定） |
| `particle_exec_colorspeed` | `dr dg db da from to` | 窗内每 tick RGBA 加上 `(dr,dg,db,da)`；淡出常用 `da` 为负 |
| `particle_exec_perlinalphanoise` | `ox oy oz amp base` | 用 Perlin 噪声设 alpha：`A = noise × amp + base` |
| `particle_exec_randomspawn` | `prob from to "名字"` | 窗内每 tick 以概率 `prob`（0~1）生成名为 `"名字"` 的已声明效果 |
| `particle_exec_groundspawn` | `height "名字"` | 粒子 `y ≤ height` 时生成子效果 `"名字"` |
| `particle_exec_groundkill` | `height` | 粒子 `y < height` 时杀死自己 |
| `particle_exec_everywhere` | `ox oy oz wx wy wz` | 按 `wrap` 周期把位置折回并加偏移（⚠ 预览器暂不支持） |
| `particle_exec_decaling` | `8个小数 2个整数 "名字"` | 创建/推进贴花；语义未完全定（⚠ 预览器暂不支持，新手跳过） |
| `particle_exec_slowing` | `delta threshold` | 速度低于 `delta` 时归零，否则按相对量减速；`threshold` 为计数清零阈值（0=不启用） |
| `particle_exec_interpolation` | `p0x p0y p0z sx sy sz` | 沿基线插值：第一个粒子建立基线，其余沿基线排列并逐轴散布（文本写 6 个参数） |
| `particle_exec_timekill` | `threshold` | 该效果存活粒子数 ≥ `threshold` 时杀粒子；`0`=永不触发，**不是按年龄杀** |
| `particle_exec_jittering` | `jx jy jz interval` | 全局计数器每到 `interval` 时位置随机抖动 `(±jx,±jy,±jz)`，然后计数清零 |
| `particle_exec_perlinvelocitynoise` | `ox oy oz` | 每分量用 Perlin 噪声给位置增量；同组数兼作相位与幅度 |
| `particle_exec_textureanimation` | `step from to`（int + 小数×2） | 窗内每 `step+1` tick 换下一帧，对 `frames_dim²` 取模 |
| `particle_exec_texturenextframe` | `from to at`（int int 小数） | 当 `age == at` 时把帧号设为 `from..to` 内随机（要求 `to > from`） |
| `particle_exec_attachedspawn` | `from to "名字"` | 窗内挂接到目标对象并生成子效果 `"名字"` |
| `particle_exec_exitnode` | `"名字"` | 满足条件时生成子效果 `"名字"`（⚠ 预览器暂不支持） |
| `particle_exec_randomalpha` | `from to alpha_from alpha_to` | 窗内把 alpha 随机设为 `[alpha_from, alpha_to]` |
| `particle_exec_sizespeedxy` | `d1 d2 from1 to1 from2 to2` | 窗1内主轴尺寸每 tick 加 `d1`；窗2内副轴尺寸每 tick 加 `d2` |

### 3.5 `particle_collision_*` — 碰撞触发（5 个）

> 这些命令能正常写进 `.ptb`，但碰撞需要游戏世界/碰撞体；**预览器不模拟碰撞**，
> 所以预览里看不到它们的效果。

| 关键字 | 参数 | 用途 / 用法 |
|---|---|---|
| `particle_collision_bounce` | `nx ny nz` | 按法线 `(nx,ny,nz)` 反射速度并把位置移到碰撞点（法线要是单位向量） |
| `particle_collision_spawnoncollision` | 无参数 | 碰撞时在碰撞点生成一个新粒子 |
| `particle_collision_spawncopyoncollision` | 无参数 | 碰撞时在碰撞点复制当前粒子 |
| `particle_collision_spawnbounceoncollision` | 无参数 | 碰撞时生成一个速度被反射的新粒子 |
| `particle_collision_killoncollision` | 无参数 | 碰撞时杀死该粒子 |

---

## 4. 常用改法（片段，插入到已有 `particle_effect` 块内）

### 改颜色

找到或添加：

```text
particle_spawn_boxcolor 1 0 0 1 0 0 0 0
```

前 4 个数是 RGBA 基色，后 4 个是各通道随机散布（不想要随机就写 4 个 0）。
纯红=`1 0 0 1`，纯绿=`0 1 0 1`，纯蓝=`0 0 1 1`，黄色=`1 1 0 1`。
如果颜色变化太快，检查 `particle_exec_colorspeed`，测试纯色时可把它的 6 个参数都写 0。

### 让粒子向上飘

```text
particle_spawn_boxvelocity 0 0.05 0 0 0 0
```

### 让粒子淡出

```text
particle_exec_colorspeed 0 0 0 -0.02 0 60
```

`da = -0.02` 表示每 tick alpha 减 0.02；年龄范围 `0..60` 是生效窗口（可改成配合
`particle_spawn_randomtime` 的寿命）。

### 生成第二个效果（子效果）

```text
particle_effect_declare "main"
particle_effect_declare "spark"
...
particle_effect "main"
...
particle_exec_randomspawn 0.05 0 60 "spark"

particle_effect "spark"
...
```

两个名字都必须先在声明段声明，且总声明数=效果块数；子效果自身也要遵守
spawn/exec 各不超过 32 行的限制。

---

## 5. 预览器诊断与限制

- 编译失败：状态栏红字 `pt → ptb 编译失败: line N: ...`，右侧画布红字显示同样内容；
  按行号修左侧即可。
- 贴图找不到：提示行会显示 `MISSING-TEX:文件名`，粒子仍会用白色纹理显示，颜色可以正常看。
- 预览器暂不模拟：碰撞 5 个命令、`particle_exec_everywhere`、
  `particle_exec_decaling`、`particle_spawn_meshattachemission`、
  `particle_spawn_meshattachdirectionemission`、`particle_exec_exitnode`；
  它们能保存/编译，但预览中不会产生行为。
- 网格类（type 5、`meshemission` 等）需要在 `.ptb` 同目录或上级目录放对应的
  `.bms/.bma` / `.bsa` 才能看到网格；否则提示行会给出缺失诊断。
- 预览只是离线近似：没有真实游戏碰撞、贴图混合细节以游戏内为准；但颜色、大小、位置、
  寿命、速度等基本行为与游戏一致。
