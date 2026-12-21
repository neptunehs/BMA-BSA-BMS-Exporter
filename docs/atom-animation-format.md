# Atom 动画条目（.atom / animations 段）

> `animations` 段用一行一条的键值对，把动画键名映射到一个 BSA 剪辑及其播放参数。

## 概述

- **用途**：为单位每个动画状态指定剪辑文件、播放速度、帧区间、模型槽位与组合方式。运行时按动画键名请求对应剪辑。
- **适用**：King's Bounty: Crossworlds。
- **字节序**：不适用。`.atom` 是文本配置，键名与参数名以 ASCII 书写，数值按十进制文本解析。
- **相关格式**：`atom-file-format.md`（`.atom` 的段结构、`@` 事件块）、`bsa-format.md`（剪辑文件本身）。

---

## 条目写法

一个条目由剪辑路径和若干播放参数组成，参数用 `/` 分隔，按前缀识别。

### 基本形式

`animations` 段内每行一条键值对：

```
<animation_key>=<path>.bsa/fr:BASE:SCALED[/r:START:END][/m:N][/clip:NAME][/twofold]
```

- 左值是动画键名（`idle`、`move`、`attack`…），右值是"一个 BSA 路径 + 若干参数"。
- 值与参数之间用 `/` 分隔：路径是第一段，其后每段是一个参数。
- 一个值最多切分为 8 段，即路径之外最多 7 个参数。
- 键名同时决定 `@` 事件块的名字。

参数按前缀逐个识别，所以 `fr:`、`/r:`、`/m:`、`/clip:` 的先后顺序不影响结果，只有 `twofold` 受第二段分流限制。推荐按 `fr:` → `/r:` → `/m:` → `/clip:` → `twofold` 的顺序书写，便于与本文档对照。

### 四种取值形态

值按 `/` 切分后，**第二段的前缀**决定这个值的形态：

| 第二段前缀 | 形态 | 含义 |
|---|---|---|
| `fwd` | `/fwd:W1:ANIM1:W2:ANIM2:…` | 按权重随机挑一条播放 |
| `mo` | `/mo…` | 只有模型，不带动画曲线 |
| `t` | `/t:N1:N2:ANIM:…` | 多剪辑播放链 |
| 其他，或值中不含 `/` | `path.bsa[/fr:…]` | 单个剪辑 |

- 四种形态互斥：同一条目只属于其中一种。
- 路径为空、第二段又不匹配任何前缀时，该条目无效。
- 路径非空时按单剪辑处理，参数在路径之后可以任意排列；只有路径为空时，才用第二段前缀判断 `/mo`、`/t:`、`/fwd:`。
- 因此 `twofold` 可以直接跟在路径后面；会被误判的是没有路径的裸 `/twofold`。

```
demon_attack.bsa/fr:25:50/twofold       正确
demon_attack.bsa/twofold                正确
/twofold                                没有路径，被当成 /t: 链
```

`/mo` 形态表示该状态只提供模型、没有动画曲线，值以 `/mo` 开头，后面仍可带 `/r:`、`/m:`、`/clip:` 等参数，例如 `/mo/r:0:35/clip:transmute`。`/t:` 与 `/fwd:` 则不携带路径与速度：它们只引用同一段里已有的键名，路径与 `fr:` 写在被引用的条目上。

### 参数一览

| 参数 | 类型 | 缺省 | 约束 |
|---|---|---|---|
| `fr:BASE:SCALED` | 两个 float | `25.0 : 50.0` | 可带小数；可负（倒放） |
| `/r:START:END` | 两个 int | `0 : -1` | 闭区间；`END < 0` 表示到末帧 |
| `/m:N` | int | `0` | 多模型单位的槽位下标 |
| `/clip:NAME` | string | 空 | 32 字节定长，超长截断 |
| `/twofold` | 无值 flag | 关 | 出现即置位，2 倍速播放 |

### 参数与形态的合法组合

| 形态 | 可用参数 |
|---|---|
| 单剪辑 | `fr:`、`/r:`、`/m:`、`/clip:`、`/twofold` |
| `/mo` | `/r:`、`/m:`、`/clip:` |
| `/t:` | 只有三元组，不带路径与速度 |
| `/fwd:` | 只有二元组，不带路径与速度 |

### 按需求速查

| 想要 | 写法 |
|---|---|
| 加快或放慢某条剪辑 | `fr:` 的 BASE |
| 让快速模式下速度不同 | `fr:` 的 SCALED |
| 让剪辑定格 | `fr:0:0` |
| 倒放 | `fr:` 用负值 |
| 只用一段 BSA 的某几帧 | `/r:` |
| 多模型单位选模型 | `/m:` 配合 `model { }` |
| 整条加速 2 倍 | `/twofold` |
| 给脚本一个标签 | `/clip:` |
| 从几个变体里随机挑一个 | `/fwd:` |
| 顺序串几段动作 | `/t:` |

---

## 单剪辑参数

以下参数只用于单剪辑形态。全部可以省略，省略时取表中的缺省值。

### `fr:BASE:SCALED`

两个浮点，决定播放速度。

| 分量 | 生效条件 |
|---|---|
| `BASE` | `r_anim_speed == 0` |
| `SCALED` | `r_anim_speed > 0` |

- 两个分量都按浮点读取，允许小数速度。
- 缺省值为 `25.0 : 50.0`。原版惯例是 `SCALED = BASE × 2`（`25:50`、`27:54`、`40:80`、`60:120`），与缺省值一致，因此不写 `fr:` 的条目也落在同一条惯例上。
- 两个分量各自独立取符号，负值表示倒放，例如 `fr:-25:50`。

特殊取值：

| 写法 | 行为 |
|---|---|
| `fr:0:0` | 两种模式速度都是 0，剪辑不推进，停在 `/r:` 的 START 帧；没有 `/r:` 时为第 0 帧 |
| `fr:0:N` | `r_anim_speed == 0` 时同样不动，只有 `r_anim_speed > 0` 才以速度 N 播放 |
| `fr:2500:5000` | 极快，一个游戏 tick 内播完，视觉上等于瞬切 |

`fr:` 不是帧范围。把帧数写进 `fr:`（例如想"停在第 61 帧"而写 `fr:0:61`）只会让 BASE = 0、剪辑停住。帧区间用 `/r:`。

### `/r:START:END`

以整数帧给出的播放区间，两端都包含在内。

| 项 | 规则 |
|---|---|
| 类型 | 两个 int |
| 缺省 | `START = 0`，`END = -1` |
| `END < 0` | 表示到末帧，即 `frame_count - 1` |
| 帧号基准 | 剪辑内绝对帧号，从 0 起，有效范围 `0 … frame_count - 1` |

用途是把同一个 BSA 切成几段，供不同状态共用：

```
teleout=demon_idle.bsa/fr:25:50/r:40:75
telein=demon_idle.bsa/fr:25:50/r:0:35
```

每次开始播放时，当前帧被置为 `START`，不承接上一段剪辑停留的帧。因此同一份 BSA 切给多个状态时，每段都从自己的 `START` 起播，切点位置直接决定观感。

| 状态 | 值 | 覆盖帧 |
|---|---|---|
| `idlemain` | `demon_idle.bsa/fr:25:50` | 全部（`END = -1`） |
| `telein` | `demon_idle.bsa/fr:25:50/r:0:35` | 0–35 |
| `teleout` | `demon_idle.bsa/fr:25:50/r:40:75` | 40–75 |

三段可以互相重叠，也可以留空档；区间之间没有隐含的衔接关系。

### `/m:N`

模型槽位下标，缺省 `0`。只在多模型单位里有意义：

```
main {
  model { 0=am_knight.bma 1=am_knight_mounted.bma }
}
animations {
  idle=am_knight_idle.bsa/fr:25:50
  move=am_knight_mounted_move.bsa/fr:25:50/m:1
}
```

单模型单位写 `0` 或省略。

### `/clip:NAME`

给脚本化能力用的剪辑标签（`transmute`、`turnstone`、`deathclip` 等）。值是字符串，存放在 32 字节定长缓冲里，超出部分被静默截断。

标签不参与动画播放：它只是让脚本能按名字找到这条条目。名字取短一些，避免被截断后与另一条撞名。

`/clip:` 也可以与模型槽位形态组合，例如 `/mo/r:A:B/clip:transmute`。

### `/twofold`

无值 flag，出现即置位，缺省为关。置位后该剪辑以 2 倍速播放。

```
demon_attack.bsa/fr:25:50/twofold
```

---

## 播放速度：`r_anim_speed`

控制台 CVAR，float，缺省 `0.0`。

| 取值 | 使用的速度分量 |
|---|---|
| `0` | `fr:` 的 BASE |
| `> 0` | `fr:` 的 SCALED |

设置示例：

```
setf ~r_anim_speed 2
```

它只决定 `fr:` 的两个分量里哪个生效；帧区间、链的重复次数、权重分配都不受它影响。游戏设置里的"快速动画"开关对应 `r_anim_speed = 1.0`。

因此 `fr:` 的两个数不是"最小速度/最大速度"，而是"普通模式速度/快速模式速度"两套固定取值。

---

## 播放流程

1. 引擎按动画键名请求剪辑。当前 `animations` 段里没有同名条目时，这次请求被直接忽略，不报错。
2. 条目按 `/m:` 选模型槽位。
3. 从 `/r:` 的 `START` 帧开始，按当前 `r_anim_speed` 选中的速度分量推进到 `END`。例如 `knight_attack.bsa/fr:25:50/r:10:40` 在 `r_anim_speed = 0` 时以 25 的速度播第 10–40 帧，把 CVAR 设为 1 之后改用 50。
4. 一条非循环剪辑播完后，单位回到 `idle`。`/t:` 链播完最后一条时回绕到第一条，不会退出。

播放约定：

- 同一时刻只有一个剪辑在播放；换剪辑是硬切，不做 crossfade。
- 平滑衔接只能由剪辑本身提供：相邻状态的首帧与末帧要对齐到同一姿态。
- 每条剪辑都从自己的 `START` 起播，不存在"从上一段残留帧续播"。
- 因为换剪辑是硬切，`/r:` 的切点选在动作的自然停顿处比选在动作中段更容易被接受。

### 一次移动的请求走查

以地面单位从待机走向目标为例，引擎按阶段换键：

| 阶段 | 请求的键 | 说明 |
|---|---|---|
| 起步 | `start` | 从静止进入移动 |
| 持续移动 | `move` | 路径正常推进时 |
| 拐弯一格 | `lturn` / `rturn` | 左 60° / 右 60° |
| 掉头 180° | `stop` → `slew` | 先停住，再做原地转向 |
| 到位后攻击 | `attack`；冲锋时 `rush` | `rush` 顶替 `attack` 角色 |
| 一段非循环动作播完 | `idle` | 回到待机条目 |

---

## `/t:CHAIN` — 多剪辑播放链

把多条剪辑按顺序串成一个键，每条可以重复若干次。

### `/t:` 语法

```
/t:N1:N2:ANIM1:M1:M2:ANIM2:...
```

每 3 段一组：`最小次数 : 最大次数 : 动画键`。

| 项 | 规则 |
|---|---|
| 数字 | 按 int 读取 |
| 重复次数 | 在 `[N1, N2]` 内随机取整（`N1 + rand(N2 - N1 + 1)`） |
| 推进 | 一条播完切下一条 |
| 收尾 | 播完最后一条回绕到第一条，整条链是循环列表 |
| 段数 | 必须是 3 的倍数，多余的段被忽略 |
| 引用 | `ANIM` 必须是同一 `animations` 段里的键名；找不到的子项被丢弃 |

### `/t:` 示例

| 值 | 含义 |
|---|---|
| `/t:1:1:idlemain` | `idlemain` 播一次 |
| `/t:1:4:idlemain:1:1:rarelist` | `idlemain` 随机 1–4 次，再 `rarelist` 1 次，然后回绕 |
| `/t:1:3:movemain:1:2:waft` | 走路 1–3 次，偶尔接 1–2 次 `waft` |
| `/t:1:2:happy:1:1:rare:1:2:idlemain` | `happy` 1–2 次、`rare` 1 次、`idlemain` 1–2 次，循环 |

把这两个数字当帧数读会得到说不通的结果（例如"1 帧的 idle"）；它们是重复次数。

### 用途

- 把"主体动作 + 偶发动作"合成一个 `idle`：`idle=/t:1:3:idlemain:1:2:rare`。
- 顺序播放多段表演，例如把胜利动作拆成三段再串起来。
- 链本身不带路径与速度：每个被引用的键在自己的条目里定义 `path` 与 `fr:`。
- 子项只能写键名，不能直接写文件名；写文件名会因找不到同名条目而被丢弃。

---

## `/fwd:WEIGHTS` — 按权重随机挑一条

从若干剪辑里按权重挑一个播放，每次请求只播一条。

### `/fwd:` 语法

```
/fwd:W1:ANIM1:W2:ANIM2:...
```

每 2 段一组：`权重 : 动画键`。

| 项 | 规则 |
|---|---|
| 权重 | 按 float 读取 |
| 归一化 | 构建时全部除以权重总和，使其和为 `1.0` |
| 选择 | 每次请求按归一化权重随机挑**一条**，被挑中的那条整段播完 |
| 混合 | 不做混合，也不顺序播放 |
| 段数 | 必须是 2 的倍数，多余的段被忽略 |
| 引用 | `ANIM` 必须是同一 `animations` 段里的键名 |

### `/fwd:` 示例

| 值 | 含义 |
|---|---|
| `/fwd:1:rare` | 只有一条，等于整段播 `rare` |
| `/fwd:2:rare:1:spare:1:extra` | 50% `rare`、25% `spare`、25% `extra` |
| `/fwd:0.6:happy:1:idlemain:1:rare` | 23% `happy`、38.5% `idlemain`、38.5% `rare` |

### 与 `/t:` 的区别

| 对比项 | `/t:` | `/fwd:` |
|---|---|---|
| 播放 | 顺序，一条接一条 | 每次只挑一条 |
| 随机性 | 每条的重复次数在区间内随机 | 挑哪一条随机 |
| 收尾 | 回绕到第一条 | 挑中的那条播完即结束 |
| 适合 | 循环待机、多段表演 | 从若干变体中挑一个 |

因为每次只挑一条，`/fwd:` 不能用来顺序播放"过渡 + 目标"两段；需要顺序时用 `/t:`。

---

## 动画描述条目的字段布局

每条 `animations` 值在运行时展开为一个描述条目，参数按下表存放：

| 偏移 | 内容 | 缺省 |
|---|---|---|
| `+0x04` | BSA 路径 | — |
| `+0x08` | `/m:` 模型槽位 | `0` |
| `+0x0C` | `/r:` START | `0` |
| `+0x10` | `/r:` END | `-1` |
| `+0x14` | `fr:` BASE（float） | `25.0` |
| `+0x18` | `fr:` SCALED（float） | `50.0` |
| `+0x1C` | 动画键名，`0x80` 字节缓冲 | — |
| `+0x20` | 事件条数 | `0` |
| `+0x24` | 事件表容量 | `32` |
| `+0x28` | `/clip:` 名称，32 字节定长 | 空 |
| `+0x2C` | 已载入的 BSA 对象 | `NULL` |
| `+0x30` | BSA 路径副本 | — |
| `+0x34` | `/twofold` 标志（1 字节） | `0` |
| `+0x38` | 末帧下标 = 帧数 − 1 | `-1` |

- `+0x38` 是 `/r:END < 0` 时使用的末帧下标，由 BSA 帧数减一得出。
- `+0x24` 给出该条目可挂的事件表容量 32。
- `@` 事件块按 `"@" + 动画键名` 绑定，块名必须与同一 `animations` 段里的键名完全一致，否则事件不触发。

### 动画键与 `@` 事件块

- 事件块写在 `animations` 段内，名字是 `@` 加动画键名，例如 `@attack`、`@rush`。
- 绑定发生在条目解析时，按名字查找；键改名或写错，块就成为孤儿，事件不再触发。
- 块内的帧号以该键对应剪辑的帧数为界，不得超过 `frame_count − 1`；超出部分不会触发。
- 冲锋的打击同步点挂在 `@rush` 上，与其他攻击动作的 `@attack` 是同一类用法。
- 事件块的条目语法与可用事件类型见 `atom-file-format.md`。

---

## 动画键语义

引擎按状态请求固定的键名。下面按状态族列出"什么情况请求哪些键"，以及缺失时的回退。

### 原地转向

朝向差以 60° 为一格：

| 朝向差 | 角度 | 键 |
|---|---|---|
| `±3` | 180° | `slew` |
| `-2` | 逆时针 120° | `contra2` |
| `-1` | 逆时针 60° | `contra` |
| `0` | — | 不转，不请求 |
| `+1` | 顺时针 60° | `clock` |
| `+2` | 顺时针 120° | `clock2` |

- 缺 `contra2` / `clock2` 时，用 `contra` / `clock` 连续播放补足角度。
- 缺 `slew` 时，随机改为连续两次 120° 转向或一次 180° 转向。
- 180° 只由 `slew` 承担，`contra2`、`clock2` 各自只管 120°。
- 原地转向之前先播 `stop`；飞行单位播 `descent`。

一次掉头的完整请求顺序是 `stop` → `slew`；一次 120° 侧转是 `stop` → `contra2`（或 `clock2`）。如果单位没有 `contra2` / `clock2`，就从 `contra` / `clock` 连播两次补足同一个角度，因此 `contra` / `clock` 是必需的兜底键。

### 行进中转向

| 方向 | 地面单位 | 飞行单位 | 回程段 |
|---|---|---|---|
| 左转 | `lturn`（配 `move`） | `ldivert`（配 `flight`） | `lturn2`（配 `move2`） |
| 右转 | `rturn`（配 `move`） | `rdivert`（配 `flight`） | `rturn2`（配 `move2`） |

- 只有一格（60°）的转向走这一族；超过一格（含 180°）时先播 `stop` / `descent`，再走原地转向族。
- 回程段指路径掉头往回走的那一段。
- `move2` / `start2` / `lturn2` / `rturn2` 在原版单位中不存在，新建单位不必提供；地面单位走 `move` / `start` / `lturn` / `rturn` 即可。
- 飞行单位用 `ldivert` / `rdivert`，它们的配对片段是 `flight` 而不是 `move`。

### 移动与非转向片段

| 情形 | 键 |
|---|---|
| 起步 | `start`（回程 `start2`） |
| 持续移动 | `move`（回程 `move2`） |
| 飞行 | `flight`，起飞 `takeoff`，下降 `descent` |
| 停住 | `stop`（飞行单位 `descent`） |

### `cursor` — 选中与空闲切换

被选中或从选中态回到空闲时请求 `cursor`。

### `rush` — 冲锋攻击

- 对远处目标冲锋、需要先走到位时，`rush` 顶替 `attack`；近身直接攻击仍用 `attack`。
- 冲锋的位移由引擎推进，剪辑本身表现挥砍而不是跑动：`rush=` 应挂冲锋/挥砍类剪辑，不要挂 `move` / `run`。
- 打击同步点写在 `@rush` 事件块里，帧号必须在剪辑帧数之内，规则与其他 `@` 块一致。

### 动画键全集

下表按原版单位中的出现频次分组，可直接作为新建单位的覆盖清单。第一、二组覆盖绝大多数状态；其余按单位类型与技能选配。

| 覆盖级别 | 键 |
|---|---|
| 几乎所有单位 | `idle` `death` `attack` `rare` `idlemain` `move` `damage` `rarelist` |
| 大多数单位 | `cursor` `teleout` `telein` `victory` `start` `slew` `contra` `clock` `happy` `stop` `contra2` `clock2` `lturn` `rturn` `respawn` |
| 常见战斗/技能 | `cast` `special` `rush` |
| 部分单位 | `appear` `spare` `lost` `rancor` `run` |
| 飞行单位 | `rdivert` `ldivert` `flight` `descent` `takeoff` |
| 按技能或脚本选配 | `victorymain` `waft` `power` `evade` `transform` `longattack` `finish` `realdeath` `rotate` `erase` `avoid` `disappear` `release` `click` `grow` `cure` `take` `idle2` `special2` `charge` |

第一组是状态循环与战斗反馈；第二组是选中、传送、胜利与转向；第三组是技能与冲锋；第四组是可选表演；第五组只对飞行单位有意义；第六组由具体技能与脚本决定，缺省时对应状态直接没有动画。

### 按单位类型的最小键集合

| 单位类型 | 至少提供 |
|---|---|
| 地面单位 | `idle` `move` `start` `stop` `lturn` `rturn` `contra` `clock` `slew` `attack` `damage` `death` `cursor` |
| 飞行单位 | 移动族换成 `flight` `ldivert` `rdivert`，并补 `takeoff` `descent` |
| 会传送 | `telein` `teleout` |
| 会冲锋 | `rush` |
| 有主动技能 | `cast` `special` |
| 会出场或复活 | `appear` `respawn` |
| 需要胜利动作 | `victory` |

缺哪个键，对应状态就没有动画可播；这次请求被忽略，不报错。

### 命名约定

- 键名全小写，多词不加分隔符：`idlemain`、`rarelist`、`victorymain`、`longattack`、`realdeath`。
- 数字后缀有两种用法：`idle2`、`special2` 表示同一角色的第二个变体；`contra2`、`clock2` 表示两格（120°）的转向。
- `telein` / `teleout` 成对描述传送进出。
- `rare` 是一条剪辑，`rarelist` 是候选列表，通常写成 `/fwd:` 从若干 `rare` 类剪辑里挑一个。
- 键名同时决定 `@` 事件块的名字，改键名要连带改块名。

### 常用组合

```
idle=/t:1:3:idlemain:1:2:rare
rarelist=/fwd:1:rare
victory=/fwd:0.6:happy:1:idlemain:1:rare
```

这三条互相配合的方式是：`idle` 用链把主体待机 `idlemain` 与偶发动作 `rare` 串成循环，`rare` 本身是一条剪辑，而 `rarelist` 从多个稀有动作里按权重挑一个。想要"待机里偶尔做点别的"，改 `idle` 链的次数区间；想要"稀有动作有若干种"，改 `rarelist` 的权重列表。

`telein` / `teleout` 常共用同一个 `idle.bsa`，用 `/r:` 切出不同帧段。

---

## 完整示例

一个地面单位的 `animations` 段（文件名与键名为示意）：

```
animations {
  idle=/t:1:3:idlemain:1:2:rare
  idlemain=am_knight_idle.bsa/fr:25:50/r:0:35
  rare=am_knight_rare.bsa/fr:25:50
  rarelist=/fwd:2:rare:1:spare
  spare=am_knight_spare.bsa/fr:25:50
  move=am_knight_move.bsa/fr:25:50
  start=am_knight_start.bsa/fr:25:50
  stop=am_knight_stop.bsa/fr:25:50
  lturn=am_knight_lturn.bsa/fr:25:50
  rturn=am_knight_rturn.bsa/fr:25:50
  attack=am_knight_attack.bsa/fr:25:50
  rush=am_knight_charge.bsa/fr:25:50
  cast=am_knight_cast.bsa/fr:25:50/clip:transmute
  special=am_knight_special.bsa/fr:25:50/twofold
  damage=am_knight_damage.bsa/fr:25:50
  death=am_knight_death.bsa/fr:25:50
  cursor=am_knight_cursor.bsa/fr:25:50
  teleout=am_knight_idle.bsa/fr:25:50/r:40:75
  telein=am_knight_idle.bsa/fr:25:50/r:0:35
  @rush { 12.0 }
}
```

要点：

- `idle` 引用两个键，这两个键各自有独立条目，都带路径与 `fr:`。
- `teleout` / `telein` 与 `idlemain` 共用同一个 BSA，靠 `/r:` 区分帧段。
- `@rush` 的帧号以 `rush` 那条剪辑的帧数为界。

飞行单位把移动族换掉即可，转向用 `ldivert` / `rdivert`，停住用 `descent`：

```
animations {
  idle=/t:1:3:idlemain:1:1:rare
  idlemain=am_wyvern_idle.bsa/fr:25:50
  rare=am_wyvern_rare.bsa/fr:25:50
  flight=am_wyvern_flight.bsa/fr:25:50
  takeoff=am_wyvern_takeoff.bsa/fr:25:50
  descent=am_wyvern_descent.bsa/fr:25:50
  ldivert=am_wyvern_ldivert.bsa/fr:25:50
  rdivert=am_wyvern_rdivert.bsa/fr:25:50
  stop=am_wyvern_descent.bsa/fr:25:50
  attack=am_wyvern_attack.bsa/fr:25:50
  damage=am_wyvern_damage.bsa/fr:25:50
  death=am_wyvern_death.bsa/fr:25:50
  cursor=am_wyvern_cursor.bsa/fr:25:50
}
```

- 飞行单位用飞行族替代地面移动族，其余键与地面单位相同。
- 同一个 `.bsa` 可以同时被 `stop` 与 `descent` 引用；两条条目各自独立带 `fr:` 与 `/r:`。

---

## 不变量与边界

| 项 | 限制 |
|---|---|
| 值的段数 | 最多 8 段：路径 + 最多 7 个参数 |
| 键名缓冲 | `0x80` 字节 |
| `/clip:` 名称 | 32 字节，超出静默截断 |
| 事件表容量 | 32 |
| `/r:` 帧号 | `0 … frame_count − 1` |
| `@` 事件帧 | 不得超过 `frame_count − 1` |
| `/t:` 段数 | 3 的倍数 |
| `/fwd:` 段数 | 2 的倍数 |

### 读入一条值时的检查清单

1. 值是否以 `/` 切成不超过 8 段。
2. 第二段是否会把形态分流到错误的类型（`fwd` / `mo` / `t`）。
3. 单剪辑条目是否带 `fr:`，两个分量是否是想要的模式速度。
4. `/r:` 的 `START` / `END` 是否落在 `0 … frame_count − 1` 内，`END` 是否该用 `-1`。
5. 链与权重列表里引用的键名是否都在同一段中存在。
6. 段的个数是否是 3（`/t:`）或 2（`/fwd:`）的倍数。
7. 对应 `@` 块的块名是否与键名一致，帧号是否在剪辑范围内。

---

## 常见错误

| 写法 | 结果 |
|---|---|
| 把帧范围写进 `fr:`（如 `fr:0:61` 想"停在第 61 帧"） | BASE = 0，剪辑不推进；帧范围要用 `/r:` |
| 用 `/fwd:` 挂"过渡 + 目标"两段 | 每次只随机挑一条播完，不会顺序播放；顺序播放用 `/t:` |
| `/t:` 段数不是 3 的倍数 | 多余的段被忽略 |
| `/fwd:` 段数不是 2 的倍数 | 多余的段被忽略 |
| `/clip:` 名字超过 32 字节 | 名称被静默截断 |
| 键名拼错 | 找不到就当作没有该动画，不报错 |
| `@` 块名与键名不一致 | 事件不触发 |
| 裸 `/twofold`（没有路径） | 被当成 `/t:` 链解析 |
| 同一 BSA 切给多个状态时切点选在动作中段 | 换剪辑是硬切，切点处会看到跳变 |

排查顺序：先确认键名在同一段里存在，再确认 `@` 块名与键名一致，然后看 `fr:` 是否把速度写成了 0，最后看 `/r:` 区间是否落在剪辑帧数内。

---

## 术语

| 术语 | 含义 |
|---|---|
| 动画键 | `animations` 段的左值，也是引擎请求动画时用的名字 |
| 条目 | 一个键值对展开后的描述记录 |
| 剪辑 | 一条 `.bsa`，或它被 `/r:` 切出的一段帧 |
| 帧区间 | `START` 到 `END` 的闭区间 |
| 末帧 | 剪辑最后一帧的下标 `frame_count − 1` |
| 槽位 | 多模型单位里 `model { }` 的下标 |
| 链 | `/t:` 定义的顺序播放列表 |
| 权重 | `/fwd:` 里决定被挑中概率的数值 |
