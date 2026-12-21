# .atom 文件格式（.atom）

> 单位定义文件：描述一个单位的身份、模型、动画绑定、战斗数值、脚本钩子、预载资源与挂点特效。

## 概述

- **用途**：定义一个单位的全部静态数据。引擎按块名读取；每类数据由不同的子系统按需取用，没有单一入口。
- **适用**：King's Bounty: Crossworlds。
- **字节序**：纯文本，无字节序。语句以换行分隔，不使用分号。
- **相关格式**：`.bma` / `.bms`（模型与网格）、`.bsa`（动画剪辑）、`.ptb`（粒子）、`.lng`（本地化标签）。

**记法约定**

| 写法 | 含义 |
|---|---|
| `key=value` | 文件中的实际书写形式，值不加引号。 |
| `0 … 8` | 闭区间。 |
| 空 | 字符串键的空串，即 `key=` 后面什么都没有。 |
| 缺省 | 键不存在。空值与缺省在多数键上等价，但并非全部，见「空值与缺省」。 |

---

## 文件文法

本格式是行式键值树：先定义词法与结构，再逐块说明取值。

### 基本规则

| 规则 | 说明 |
|---|---|
| 语句终止 | 换行。文件中不出现分号。 |
| 注释 | `//` 到行尾。解析器同时接受 `#` 到行尾，但规范写法只用 `//`。 |
| 引号 | 值不加引号。文件中不出现 `= "`。 |
| 键值语句 | `key=value`。键是行内**第一个** `=` 之前的部分，值是第一个 `=` 之后的**整行**；值中再出现 `=` 属于值本身。 |
| 块 | `name { … }`。`name` 可为标识符、十进制数字，或以 `@` 开头的名字。 |
| 名字匹配 | 按字节精确匹配，区分大小写。 |
| 缩进 | 纯排版，不承载语义。 |
| 嵌套 | 块可以任意深度嵌套，但读取方只在**当前块的直接子节点**中查找键，不递归。 |

最后一条是最容易出错的结构规则：把 `slot=` 写进子块内部、把 `model=` 写进 `main` 之外，读取方都找不到。键必须位于该读取方所读块的直接子层。

值中带 `=` 的例子：

```
spells=spell_icethorn=2,spell_heat_drop=3
```

这里键是 `spells`，值是 `spell_icethorn=2,spell_heat_drop=3`。

### 文法

```
atom_file        := { top_level_block }
top_level_block  := NAME '{' { entry } '}'
entry            := KEY '=' VALUE
                  | NAME '{' { entry } '}'
NAME             := identifier | decimal_number | '@' identifier
```

### 最小示例

```
main {
  class=chesspiece
  model=footman.bma
  spawnscale=1.0
}

animations {
  idle=footman_idle.bsa/fr:25:50
  @idle {
    10.0?x=
  }
}
```

### 名字与嵌套

| 名字形式 | 例子 | 用途 |
|---|---|---|
| 标识符 | `main`、`arena_params` | 固定块名与键名。 |
| 十进制数字 | `0`、`1`、`7` | 挂点块、模型变体、奖励编号。数字名是**字符串**，不是数值。 |
| `@` 前缀 | `@attack` | 动画事件块。`@` 后面接动画键名。 |

数字名按十进制字符串精确匹配。写成 `01` 与 `1` 是两个不同的名字；查找 `"1"` 找不到 `01`。因此编号必须写成不带前导零的十进制。

### 值的解析规则

| 类型 | 解析方式 | 边界 |
|---|---|---|
| 整数 | 按十进制读取，遇到非数字字符停止。允许前导 `-`。 | 位域键只取有效位，超出的位被移位截断。 |
| 浮点 | 按十进制浮点读取，允许符号、小数点与指数写法。 | `fr:` 的负号由显式符号位处理，因此负值合法。 |
| 布尔 | 由字面量表判定，见「布尔字面量」。 | 无法识别的字面量一律为 false，不报错。 |
| 字符串 | 取 `=` 之后的整行原文。 | 不转义、不去引号。 |
| 列表 | 逗号分隔，项内不再切分。 | 空项按空字符串处理。 |
| 块 | 由花括号界定。 | 与同名标量互斥。 |

数值键写成空值（`distance=`）时解析为 `0`，随后仍会走该键的边界规则（例如 `distance` 的 `0` 会被替换为 `1`）。

### 类型不匹配的后果

同一个键在不同块里期望的类型不同。写成另一种类型时，后果按读取方而异，且都不会给出“类型错误”这样的提示。

| 场景 | 后果 |
|---|---|
| `attacks=` 的 token 指向标量而不是块 | 输出 `attack definition not found: %s, %s`，跳过该条，其余攻击照常。 |
| `prefetch` 不是块（写成了标量） | 整段被忽略，不读任何条目。 |
| `arena_bonuses` 的编号指向标量而不是块 | 等同于该编号缺失，奖励列表在这里截断。 |
| `@` 块的值无法识别为六类事件之一 | 该条目被丢弃，不影响同块内其它事件。 |
| 动画值无法识别为四种形状之一 | 输出 `wrong anim description: %s`，该动画键没有可用剪辑。 |
| `model` 写成块 | 合法，按多变体表解析。 |
| `model` 写成标量 | 合法，按单变体解析。 |
| `attachments` 的子块名不是 `0` 或 `1` | 走错误分支，不产生挂点。 |
| `conditions{}` 不是块 | 条件块不被读取，攻击按无条件处理。 |
| `custom_params{}` 不是块 | 名字列表为空。 |

数字与布尔的互换是单向的：数字 `1` 在布尔键上解析为 true，字符串 `true` 在数字键上解析为 `0`（无法解析）。因此布尔键可以写 `1`，数字键不能写 `true`。

### 空值与缺省

| 键类别 | `key=`（空值） | 键缺省 |
|---|---|---|
| 普通字符串 | 空字符串 | 该键的默认值，通常是空 |
| `warning` | 抑制警告消息 | 取默认标签 `sw_default` |
| `script_calccells` | 与缺省完全相同 | 不执行任何脚本 |
| `scripts.<键>` | 与键缺失完全相同 | 不执行任何脚本 |
| 布尔 | false | 该键声明的默认值 |
| 整数 / 浮点 | `0`，随后按该键的边界规则处理 | 该键声明的默认值 |
| `features` | 被拒绝，保留默认特性集 | 全局默认特性集 |

空值与缺省的差异只出现在“默认值非空”的键上：`warning`、`features`、以及带非零默认值的数值键。其余键两者等价。

### 字符串编码

字符串键分两类，写入时必须保持原有编码：

| 编码 | 键 |
|---|---|
| UTF-16 | `warning`、`infohint`、`hinthead`、`hint`、`hint_config`、`log_label`、`log_image`、`features_label`、`features_hints` |
| 单字节（ANSI） | 其余字符串键，例如 `morale`、`startspell`、`transformto`、`each_turn_script`、`cursor`、`aggro_sound`、`receiver`、各 `file` 类键与脚本名 |

把 UTF-16 键按单字节写回会得到乱码标签；把 ANSI 键按 UTF-16 写回会让引擎读到错误的名字。改写工具应逐键保留原编码，而不是统一转码。

### 花括号不平衡的后果

两个方向都会静默改变文件结构，且都不产生错误信息：

| 情况 | 后果 |
|---|---|
| 缺少 `}` | 该块之后的所有顶层块被吞进这个块内部。表现为“单位突然没有 `attachments` / `prefetch`”，或某个动画键消失。 |
| 多余 `}` | 提前关闭外层块，其后的内容被重新挂到根节点。表现为块错位、顶层块数量异常，或某个块被当成根级垃圾。 |

原版数据中两种方向都存在。写入器必须保证平衡；读取器按“遇到 `}` 关闭当前块”处理，不要假设文件一定平衡。

顶层还可以出现 `0` 这类数字块或 `particle` 块。它们不对应任何语义单元，是排版残留；工具不应生成，读取时按普通块处理即可。

---

## 顶层块

一个文件由若干顶层块组成，块名固定，块内再按各自规则嵌套。

### 块清单

块名固定，顺序不承载语义。

| 块 | 用途 | 常见内容 |
|---|---|---|
| `main` | 单位身份、类别、模型、渲染与物理参数。 | `class`、`model`、速度、缩放、开关。 |
| `editor` | 编辑器元数据。**运行时不读取**，仅供编辑器使用。 | — |
| `collisions` | 碰撞形状。 | 碰撞体尺寸与偏移。 |
| `attachments` | 按动画名挂载的粒子、声音、网格、镜头特效。 | `0{}` 骨骼挂点、`1{}` 原子根挂点。 |
| `animations` | 动画键到 `.bsa` 的绑定，以及 `@` 事件块。 | 键值绑定与帧事件。 |
| `scripts` | Lua 行为钩子。 | 键到 Lua 全局函数名的映射。 |
| `mutators` | 逐帧模型变换器。 | 逐帧作用的变换条目。 |
| `timekeys` | 定时脚本触发。 | 时间点与动作。 |
| `arena_params` | 战斗数值、攻击列表、抗性、奖励。 | 标量数值与攻击块。 |
| `prefetch` | 资源驻留钉。 | 文件名到字面量 `file` 的映射。 |
| `vars` | 自由键值袋，对脚本可见。 | 任意键值。 |
| `clippers` | `transmute` / `turnstone` / `deathclip` 剪辑定义。 | 剪辑名与参数。 |
| `multistate` | `class=multistate` 单位的子状态机。 | 状态与转移。 |
| `states` | 子状态声明列表。 | 状态名。 |
| `dynamic` | 动态状态载荷。 | 动态物件数据。 |
| `slogic` | 单位的脚本逻辑配置。 | 逻辑配置项。 |
| `spirit` | 精魂绑定载荷，同时承载精魂攻击块。 | 攻击块与 `script_calccells`。 |

`main` 是所有单位都需要的块；其余块按单位类型可选。读取方只查找自己关心的块，缺失时按各自的默认行为处理：多数是静默跳过，少数会写一条日志。

### 引用关系

文件内部的引用都是**按名字**建立的，不按位置、不按序号（编号类键除外）：

| 引用方 | 被引用 | 解析时机 |
|---|---|---|
| `main.model` | 模型文件 | 加载单位时 |
| `animations.<键>` 的路径部分 | `.bsa` 剪辑文件 | 加载单位时 |
| `animations.<键>` 的 `/m:N` | `main.model` 的变体 N | 加载单位时 |
| `animations.@<键>` | 同名的动画键 | 加载单位时 |
| `attachments.<0\|1>.<子对象>.animation` | 动画键名 | 运行到该动画时 |
| `attachments.0.slot` | 当前模型自带的挂点表 | 运行到该动画时 |
| `arena_params.attacks` | `arena_params` 内的攻击块名 | 加载单位时 |
| `arena_params/攻击块/damage` | 伤害类型名表 | 加载单位时 |
| `arena_params.arena_bonuses.N` | 编号 N | 加载单位时 |
| `scripts.<键>` | Lua 全局函数名 | 触发时 |
| `spirit.<攻击块>.script_calccells` | Lua 全局函数名 | 触发时 |
| `warning` | `.lng` 标签键 | 显示消息时 |
| `prefetch.<文件名>` | 虚拟文件系统中的资源 | 单位实例创建时 |

这张表解释了三条常见现象：动画键改名后 `@` 块与挂点会同时失效；模型换骨头后 `slot=` 会指向别的骨；Lua 函数改名后 `scripts` 静默失效。

### 资源缺失时的表现

引用指向的文件或名字不存在时，各子系统的反应不同。

| 引用 | 缺失时的表现 |
|---|---|
| `animations` 的剪辑文件 | 该动画键没有可用剪辑；请求该动作时单位保持当前姿态。 |
| `main.model` 标量 | 单位没有网格。 |
| `main.model{}` 的某个变体 | 只有该变体槽为空；`/m:N` 指向它时没有网格。 |
| `attachments` 的 `mesh` 文件 | 该子对象被销毁，不显示，不报错。 |
| `attachments` 的 `particle` 文件 | 粒子不出现，不报错。 |
| `attachments` 的 `sound` 文件 | 无声，不报错。 |
| `prefetch` 的文件名 | 该条被跳过，无日志。 |
| `warning` 的标签键 | 显示为未解析的标签。 |
| `scripts` 的 Lua 函数 | 输出一条执行失败警告，钩子按失败处理。 |
| `spell` 的法术名 | 攻击没有法术效果。 |

### 缺失与多余

- 缺失的块不报错，按各子系统的默认行为处理。
- 多余的块不会报错，也不会被读取；它们属于编辑器或其它工具的数据。
- 同一个块重复出现时，读取方按查找规则取其中一个；写入器不应生成重复块。

---

## animations：动画绑定

`animations` 的每个子项把**动画键**绑定到一条 `.bsa` 及其播放参数。键名就是引擎请求动画时使用的名字。

### 值的切分与分派

值按 `/` 切分，最多 8 个 token。`token[0]` 是 `.bsa` 路径，`token[1]` 决定这条值属于哪种描述符：

| 值形状 | 描述符 | 说明 |
|---|---|---|
| `x.bsa[/后缀]*` | 单动画 | 常规情形，`token[0]` 为路径。 |
| `/mo[/后缀]*` | 纯模型姿态 | `token[0]` 为空，`token[1]` 以 `mo` 开头。 |
| `/fwd:W1:NAME1[:W2:NAME2…]` | 加权随机组 | `token[1]` 以 `fwd` 开头。 |
| `/t:N1:N2:NAME[:N1:N2:NAME…]` | 顺序重复链 | `token[1]` 以 `t` 开头。 |

- 只有一个 token 时，整条值就是路径，按单动画处理。
- `token[1]` 不匹配上述前缀且 `token[0]` 为空时，输出 `wrong anim description: %s` 并丢弃该值。
- 前缀匹配只看开头：`token[0]` 非空时先走单动画路径；只有 `token[0]` 为空时才用 `token[1]` 做前缀分派。因此裸 `/twofold`（没有路径）会被 `t` 前缀截获并当成顺序链；带路径的 `x.bsa/twofold` 是合法的单动画 + 双倍速。
- 四种形状互斥，一条值只能命中一种。

### fr:BASE:SCALED

播放速度，两个浮点数。省略时取默认值 `25.0 : 50.0`。

| 位置 | 含义 | 默认 |
|---|---|---:|
| `BASE` | 控制台变量 `r_anim_speed` 为 0 时的播放速度 | `25.0` |
| `SCALED` | `r_anim_speed` 大于 0 时的播放速度 | `50.0` |

- 两个值都是浮点，允许小数。
- 允许负值：负的 BASE 使剪辑**倒放**。
- `fr:0:0` 表示两种模式下速度都为 0，剪辑不推进，停在该角色 `/r:` 的起始帧。
- `fr:` **不是**帧范围。帧范围是 `/r:`。把帧号写进 `fr:` 会让播放速度变成 0 或极端值：`fr:0:61` 的字面含义是“速度 0”，不是“停在第 61 帧”。
- 默认值本身构成 2 倍关系（25 / 50），因此原版数据里大量出现的 `25:50`、`27:54`、`40:80` 只是默认值或它的整数倍，不代表第二值有额外含义。

### /r:START:END

播放区间，两个整数。

| 参数 | 默认 | 含义 |
|---|---:|---|
| `START` | `0` | 起始帧 |
| `END` | `-1` | 结束帧；`-1` 表示到剪辑末尾（末帧 = 帧数 − 1） |

- 用于把同一条 `.bsa` 切给多个动画键，例如同一份 idle 剪辑的 `0..35` 给 `telein`、`40..75` 给 `teleout`。
- 每次开始播放都会把当前帧强制设为 `START`，不会从上一段剪辑的残留帧续播。
- `END` 的取值不会被校验；写超过剪辑帧数的值不会报错。
- 省略 `END` 与写 `-1` 等价。

### /m:N

模型变体索引，一个整数，默认 `0`。

它索引 `main` 的 `model` 变体表（标量形式只有 0 号变体）。同一个单位的多个模型变体共用骨架时，用它指定该动画作用在哪一副网格上。

- 变体表只影响网格选择，不影响剪辑内容与帧数。
- `m:` 的值必须对应 `model` 中实际存在的变体编号。

### /clip:NAME

剪辑名，字符串。存放在 32 字节定长缓冲中，**超长会被静默截断**。用于脚本化能力（变形、点石、死亡剪辑等）。

- 名字按原样保存，不加路径、不加扩展名。
- 截断按字节进行，写入超过 31 字节的名字会丢失尾部。
- 该名字由脚本读取，不参与动画播放本身。

### /twofold

无参数的布尔标志，置于描述符的 `+0x34`，表示双倍速播放。写在参数后缀位置，例如：

```
run=footman_run.bsa/fr:25:50/twofold
```

- 不是第二个 token；裸写成 `/twofold`（没有路径）会被当成 `/t:` 顺序链并丢弃。必须写成 `路径/twofold`。
- 与 `fr:` 叠加：最终速度是 `fr:` 选中的值再翻倍。
- 不改变帧数，只改变每帧推进量。

### /mo

纯模型姿态：不播放动画曲线，只把模型摆到静态姿势。

- 描述符被改写为 model-only 类型。
- 仅当 `/r:` **没有**给出 `END` 时，把 `-1` 替换为 `25`。
- 作者显式写出的 `END` 原样保留，不做截断。`/mo/r:0:200` 仍然是 `0..200`。
- 允许与 `/m:`、`/clip:` 组合；允许写成裸 `/mo`。
- 常见写法是 `/mo`（静态姿势，默认 25 帧）与 `/mo/r:0:200`（显式区间）。

### /t:

顺序重复链。语法为三元组重复：

```
key=/t:N1:N2:ANIM[:N1:N2:ANIM …]
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `N1` | int | 该段重复次数下界 |
| `N2` | int | 该段重复次数上界 |
| `ANIM` | 名字 | 子动画键，按名解析 |

- 每次轮到该段时，重复次数取 `N1 + rand(N2 - N1 + 1)`，即 `[N1, N2]` 闭区间。
- 各段**按书写顺序**播放；最后一段播完后回到第一段，整条链循环。
- 两个整数都按 `atoi` 解析。段数不是 3 的倍数时，尾部不足一组的部分被截断。
- 子动画名解析失败时该段被静默丢弃；整条链不会因此报错。
- `N1 == N2` 时该段次数固定。

示例与展开：

```
idle=/t:1:4:idlemain:1:1:rarelist
```

含义是：`idlemain` 播 1–4 次，然后 `rarelist` 播 1 次，循环。

```
victory=/t:1:2:happy:1:1:rare:1:2:idlemain
```

含义是：`happy` 播 1–2 次，`rare` 播 1 次，`idlemain` 播 1–2 次，循环。

`/t:` 只能表达“顺序 + 每段随机重复次数”，不能表达权重，也不能让两段同时播放。

### /fwd:

加权随机组。语法为二元组重复：

```
key=/fwd:W1:NAME1[:W2:NAME2 …]
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `W` | float | 权重，允许负号写法 |
| `NAME` | 名字 | 子动画键，按名解析 |

- 构建时所有 `W` 被除以权重总和，归一化到合计 1.0。
- 每次请求只按权重**随机挑一条**，被挑中的那条整段播完。
- 它不是混合，也不是顺序播放：一条 `/fwd:` 永远不会在一次请求里播两个子动画。需要顺序播放请用 `/t:`。
- 子动画名解析失败时该条被静默丢弃；若所有条目都被丢弃，该角色没有可用动画。

示例与展开：

```
rarelist=/fwd:2:rare:1:spare:1:extra
```

权重总和为 4，归一化后是 `0.5 / 0.25 / 0.25`，即 50% 概率播 `rare`、25% 播 `spare`、25% 播 `extra`，每次只播一条。

```
rarelist=/fwd:1:rare
```

只有一条，归一化后权重为 1.0，等价于“每次都播 `rare`”，但仍然是随机选择的单条路径。

### 参数组合与边界

| 约束 | 说明 |
|---|---|
| token 上限 | 整条值最多 8 个 token（含路径）。超出的部分不参与解析。 |
| 互斥 | 单动画 / `/mo` / `/fwd:` / `/t:` 四选一。 |
| 后缀顺序 | `fr:`、`r:`、`m:`、`clip:`、`twofold` 可任意顺序书写。 |
| 子动画解析 | `/t:` 与 `/fwd:` 的子动画名必须在同一 `animations` 块中存在；拼错即静默丢弃该段。 |
| 帧范围 | `/r:` 的 `END` 不会被校验；写超过剪辑帧数的值不会报错。 |
| 符号 | 负速度仅 `fr:` 支持；`/t:` 的次数按非负整数使用，`/fwd:` 的权重允许带符号写法。 |
| 大小写 | 前缀与文件名都按原样匹配，剪辑文件名区分大小写。 |

### 描述符保存的状态

一条值解析完成后，引擎为它保存下列状态。这些状态决定了播放行为，也是写入时必须成对提供的信息：

| 状态 | 对应写法 | 默认 |
|---|---|---|
| 剪辑路径 | `token[0]` | 空 |
| 模型变体号 | `/m:` | `0` |
| 起始帧 | `/r:` 第一值 | `0` |
| 结束帧 | `/r:` 第二值 | `-1`（到末尾） |
| 基础速度 | `fr:` 第一值 | `25.0` |
| 缩放速度 | `fr:` 第二值 | `50.0` |
| 动画键名 | 该条值的键 | — |
| 事件列表 | 同名 `@` 块 | 空 |
| 事件容量 | — | `32` |
| 剪辑名 | `/clip:` | 空串（32 字节缓冲） |
| 双倍速标志 | `/twofold` | 关 |
| 末帧索引 | 剪辑帧数 − 1 | `-1`（剪辑未加载时） |

事件容量 32 是初始容量，不是上限；超过后事件列表会扩容。末帧索引决定触发帧的有效上界。

### 动画键约定

键名由引擎按名请求；没有对应键时不报错，只是不播该动作。

| 分组 | 键 |
|---|---|
| 待机 | `idle`、`idlemain`、`rare`、`rarelist`、`cursor` |
| 移动 | `move`、`start`、`stop`、`run`、`waft`、`takeoff`、`descent` |
| 原地转向 | `slew`、`contra`、`contra2`、`clock`、`clock2` |
| 行进转向 | `lturn`、`rturn`、`ldivert`、`rdivert`、`flight` |
| 战斗 | `attack`、`rush`、`cast`、`special`、`special2`、`longattack`、`power`、`evade`、`avoid`、`cure`、`mark`、`resur`、`eat` |
| 受击与死亡 | `damage`、`death`、`realdeath`、`respawn` |
| 出场与消失 | `telein`、`teleout`、`appear`、`disappear`、`finish`、`erase` |
| 表现 | `victory`、`happy`、`transform`、`grow`、`rotate`、`click`、`take`、`release`、`rancor`、`lost`、`spare` |

名称约定：

- 键名全小写，不带路径、不带扩展名。
- `teleout` 对应出现/到达，`telein` 对应离开；这与名字的直觉方向相反。
- 一个键只绑定一条值；同一个键写两次时只有一条生效。
- 键不存在时引擎静默回退，不会给出错误信息。

---

## @ 事件块

`@` 块是某一条动画的**帧事件列表**，写在 `animations` 段内。

### 绑定规则

- 块名必须是 `@` 加**动画键名**，例如动画键 `attack` 对应 `@attack`。
- 绑定在加载时按名字完成，不按位置或序号。块在文件中的先后顺序不承载语义。
- 找不到同名 `@` 块时事件列表为空，不报错。
- `@` 块必须位于 `animations` 段内；写在其它块里不会被找到。
- 同一个动画键可以有多个同名 `@` 块，但读取方只取其中一个；写入器不应生成重复块。

### 条目文法

```
entry := FLOAT_TEXT [ '?' ACTION_TEXT ] '=' VALUE
```

- 数字部分是触发帧，按浮点解析。`20` 与 `20.0` 等价。
- `?` 是普通分隔符：左侧是帧号，右侧原样保存为动作标签。
- 标签是普通字符串，引擎按原样携带、不据此分派。同一帧可以带不同标签。
- 值为空是合法的（`10.0?x=`），表示一个无载荷事件。
- 同一条目里 `?` 只切一次；标签内部再出现 `?` 属于标签本身。

合法与等价的写法：

| 写法 | 触发帧 | 标签 |
|---|---:|---|
| `10.0?x=` | 10.0 | `x` |
| `10?x=` | 10.0 | `x` |
| `20=` | 20.0 | 无 |
| `00.0=` | 0.0 | 无 |
| `9?bumc=` | 9.0 | `bumc` |
| `28.0?x=alpha/1/25` | 28.0 | `x` |

### 事件值类型

值按 `/` 切分（上限 8 个 token），`token[0]` 决定事件类别，`token[1..2]` 是参数。**只读取前三个 token**，第 4 个及以后被解析后丢弃。

| 值 | 类别 | 参数 | 说明 |
|---|---|---|---|
| （空） | 基础事件 | — | 只占一个触发点，无副作用。 |
| `cam` | 镜头事件 | — | 把镜头交给该单位的镜头控制器。 |
| `alpha/A/B` | 透明度渐变 | `A` 目标 alpha，`B` 时长 | 见下。 |
| `scale/A/B` | 缩放渐变 | `A` 目标倍率，`B` 时长 | 从当前缩放到 `A` 倍。 |
| `color/COLOUR/B` | 颜色渐变 | `COLOUR` **数值**（`$` 十进制 / `0x` 十六进制 / 裸十进制），`B` 时长 | 原文"颜色名解析为颜色 id；解析不到时 id 为 `0`"已于 2026-11-25 订正作废：该字段是数字解析结果，不是颜色名表。该事件写 `[model+0x90]`，官方语料 0 处使用，不是单位染色入口。 |
| `script/NAME` | 脚本事件 | `NAME` | 携带一个脚本名。 |

`alpha/1/25/extra` 这样的值只有 `alpha`、`1`、`25` 参与解析，`extra` 被丢弃。这既是兼容性，也是陷阱：多写的第四个参数不会有任何效果。

六类事件的完整写法：

```
@attack {
  0.0=cam
  2.0?x=
  3.0?rs1=script/spawn_arrow
  5.0?x=scale/1.2/2
  8.0?x=alpha/0.4/6
}
```

| 行 | 作用 |
|---|---|
| `0.0=cam` | 攻击开始的同一帧把镜头交给该单位。 |
| `2.0?x=` | 一个无载荷的同步点，供外部消费者读取。 |
| `3.0?rs1=script/spawn_arrow` | 在攻击第 3 帧执行名为 `spawn_arrow` 的脚本事件。 |
| `5.0?x=scale/1.2/2` | 第 5 帧开始把模型放大到 1.2 倍。 |
| `8.0?x=alpha/0.4/6` | 第 8 帧开始把透明度渐变到 0.4。 |

`color` 的写法与 `alpha` 相同，只是第一个参数换成颜色名：`9.0?x=color/<颜色名>/4`。

### 帧与秒

`@` 块与 `attachments/.../frame` 使用**帧**，`attachments/.../time` 使用**秒**。两者不能互换：

| 位置 | 单位 | 范围 |
|---|---|---|
| `@` 条目键 | 帧索引 | `0 … N-1` |
| `frame` | 帧号 | 第一段默认 `0`，第二段默认 `10000.0` |
| `time` | 秒 | 两段都钳到 `0 … 24` |

把秒数写进 `frame` 会让特效在错误的帧出现；把帧号写进 `time` 会被钳到 24 秒上限。转换时按剪辑帧率换算，不要直接搬数字。

### 事件数据

每个事件对象保存三个字段：

| 字段 | 类型 | 含义 |
|---|---|---|
| 触发帧 | 浮点 | 与当前帧比较的唯一依据。 |
| 标签 | 字符串 | `?` 右侧的原文，或空。 |
| 载荷 | 视类别而定 | `A` / `COLOUR` 与 `B` 两个浮点，或脚本名。 |

`cam` 与空事件没有载荷。

### alpha 与 scale 的渐变语义

两个字段的起点都是**当前值**，终点是 `A`：

| 值 | 效果 |
|---|---|
| `alpha/1/B` | 渐变到完全不透明 = 淡入 |
| `alpha/0/B` | 渐变到完全透明 = 淡出 |
| `alpha/0.5/B` | 渐变到半透明 |
| `scale/1.5/5` | 放大到 1.5 倍 |
| `scale/0.5/5` | 缩小到 0.5 倍 |

- `A` 是目标 alpha，取值 `0..1`；超出范围时按数值直接参与插值。
- `B` 是时长参数；实际时长由 `B` 与该动画描述符提供的速率相除得到。描述符未提供速率时回退为 `1e-6`。
- 插值按 `value = A + (起点 − A) × k`，`k` 从 1 递减到 0，因此起点是当前值、终点是 `A`。
- `scale` 与 `alpha` 结构相同，只是 `A` 解释为缩放倍率。
- `color` 同样使用当前颜色作为起点，`COLOUR` 解析为颜色 id。

常见组合：

```
@teleout { 10.0=alpha/1/25 }   // 到达：渐变到不透明
@telein  { 10.0=alpha/0/25 }   // 离开：渐变到透明
```

### 触发

- 事件在加载时按帧号升序排序，文件中书写顺序无关。
- 每次动画推进时携带一个游标：从当前游标开始，遇到第一个 `frame > currentFrame` 的事件即停止。
- 因此事件在**第一个满足 `frame <= currentFrame` 的帧**触发；同帧的多个事件在同一 tick 全部触发。
- 游标在每次切换动画时重置为 0。
- `currentFrame` 是帧索引，不是时间。

推论：

| 情形 | 结果 |
|---|---|
| 触发帧 0 | 动画第一帧立即触发。 |
| 多个事件同帧 | 全部在同一个 tick 触发；同帧内的先后顺序不作为契约。 |
| 事件帧递减书写 | 不影响，加载时已排序。 |
| 从 A 动画切到 B 动画 | B 的游标从 0 开始，A 已触发的事件不会补触发。 |

### 触发帧范围

| 规则 | 说明 |
|---|---|
| 有效范围 | 剪辑有 N 帧时，帧索引为 `0 … N-1`。 |
| 硬约束 | 触发帧必须**小于 N**。 |
| 越界后果 | `frame >= N` 的事件永远不会触发；该角色的动画在游戏内也不会播放，单位保持 idle。 |
| 边界值 | 触发帧等于 `N-1` 时在末帧触发，合法。 |
| 维护要求 | 替换或重生成 `.bsa` 后，必须按新剪辑的帧数重新检查该角色所有 `@` 块的触发帧。 |

触发帧过早（远小于接触帧）不会让播放失败，但会让受击/死亡反应在挥砍开始前就出现，表现为动作与反馈不同步。

### 标签约定

- 标签是自由字符串，引擎不解释，也不校验。
- 常见写法是单个字母加序号：`x`、`x1`–`x4`、`m1`、`m2`、`r0`、`r1`、`rs1`–`rs4`、`re1`–`re4`、`ms1`、`ms2`、`me1`、`me2`、`as1`、`ae1`、`zx`。
- 也有描述性写法：`spawn`、`spawnwall`、`spawnegg`、`spawnenerg`、`delspawnedegg`、`delspawnenerg`、`spread`、`onemove`、`bumc`、`hand`、`handstop`、`lift`、`liftstop`、`drop`、`lump`、`quake`、`fish`、`fog`、`start`、`end`、`armour`。
- 标签供外部脚本或工具读取；同一标签在不同单位上不保证同一含义，不要跨单位复用含义假设。

---

## arena_params

战斗数值块。它同时是攻击块（`attacks=` 引用的子块）的容器，以及奖励块（`arena_bonuses{}`）的宿主。

### 结构

```
arena_params {
  <标量键>…
  resistances { <伤害类型>=<值>… }
  attacks=<攻击块名列表>
  <攻击块> { class=… damage { … } … }
  <攻击块> { … }
  arena_bonuses { 1 { … } 2 { … } }
}
```

- 标量键与子块平级。
- 攻击块是 `arena_params` 的直接子块，名字由 `attacks=` 引用。
- `resistances{}` 是 `arena_params` 的直接子块；`damage{}` 是**攻击块**的子块，不是 `arena_params` 的子块。
- `arena_bonuses{}` 是 `arena_params` 的直接子块。

### 标量键

| 键 | 类型 | 默认值 | 说明 |
|---|---|---:|---|
| `race` | 枚举 | `0xFF` | 种族。 |
| `features` | 集合 | 全局默认集 | 特性集合，见下。 |
| `resistances` | 块 | 空则跳过 | 抗性表，见下。 |
| `features_label` | UTF-16 字符串 | 空 | 特性显示名标签。 |
| `features_hints` | UTF-16 字符串 | 空 | 特性提示。 |
| `initiative` | int | `3` | 先攻。 |
| `hitpoint` | int | `10` | 生命。 |
| `krit` | int | `0` | 暴击。 |
| `autofight` | int | `0` | 自动战斗。 |
| `dismove` | int | `0` | 禁止移动。 |
| `skipmove` | int | `0` | 跳过移动。 |
| `totradius` | 位域 | `0` | 标志字 A 的第 16–19 位。 |
| `tottype` | 位域 | `0` | 标志字 A 的第 20–23 位。 |
| `rareshop` | bool | `0` | 标志字 A 的第 24 位。 |
| `arenaonly` | bool | `0` | 标志字 A 的第 25 位。 |
| `ooc` | bool | `100` | 原版数据中该键的默认值为 `100`。 |
| `knockout` | int | `0` | 标志字 A 的第 0–7 位。 |
| `loststack` | int | `0` | 损失叠层。 |
| `level` | int | `1` | 等级。 |
| `leadership` | int | `0` | 领导力。 |
| `hitpointbar` | int | `1` | 标志字 B 的第 10 位。 |
| `speed` | int | `2` | 速度。 |
| `attack` | int | `2` | 攻击。 |
| `defense` | int | `2` | 防御。 |
| `defenseup` | int | `20` | 有存活竞技场时改用 `arenacommon.defenseup_def`。这是唯一一个默认值不固定的键。 |
| `cost` | int | `1` | 价格。 |
| `movetype` | int | `0` | 标志字 B 的第 0–2 位。 |
| `hitback` | int | `0` | 2 位字段，反击。 |
| `hitbackprotect` | bool | `0` | 反击保护。 |
| `realdeath` | bool | `0` | 标志字 B 的第 3 位。 |
| `immove` | bool | `0` | 标志字 B 的第 4 位。 |
| `takedmg` | bool | `1` | 标志字 B 的第 5 位。 |
| `morale` | ANSI 字符串 | 空 | 士气类型。 |
| `startspell` | ANSI 字符串 | 空 | 开场法术。 |
| `transformto` | ANSI 字符串 | 空 | 变形目标。 |
| `each_turn_script` | ANSI 字符串 | 空 | 每回合脚本。 |
| `posthitmaster` | 列表 | 无 | 命中后主手效果，逗号分隔。每项 `{int=-100, string, byte=0}`。 |
| `posthitslave` | 列表 | 无 | 命中后副手效果，结构同上。 |
| `attacks` | 列表 | 无 | 攻击块名列表，见下。 |
| `thrower` | bool | 继承 | 投掷者标志。 |

同一个标志字承载多个键时，各键按位或写入，互不覆盖。注意这里有两个不同的标志字：`totradius`、`tottype`、`rareshop`、`arenaonly`、`knockout` 共用标志字 A；`movetype`、`hitpointbar`、`realdeath`、`immove`、`takedmg` 共用标志字 B。两个字的位号可以重复，不要跨字判冲突。

### 数值解析约定

| 情况 | 结果 |
|---|---|
| 键缺失 | 使用上表默认值。 |
| 键存在且可解析 | 使用文件中的值，随后套用该键的边界规则。 |
| 键存在但无法解析为数字 | 结果为 `0`，**不是**默认值。 |
| 键存在但为空 | 按无法解析处理，结果为 `0`。 |
| 键存在且为负数 | 按数值保存；只有声明了范围的键会钳制。 |

“存在但无法解析返回 0”这条规则很重要：把 `hitpoint=` 写成空，会得到一个 0 生命的单位，而不是默认的 10。

### attacks=

逗号分隔的**子块名列表**，每个名字指向 `arena_params` 内的一个攻击块。

```
arena_params {
  attacks=handleft,handright,row
  handleft { class=moveattack … }
  handright { class=moveattack … }
  row { class=spell … }
}
```

| 规则 | 说明 |
|---|---|
| 解析失败 | token 找不到对应块、或对应节点不是块时，输出 `attack definition not found: %s, %s` 并跳过该条，不影响其余攻击。 |
| 顺序 | 列表顺序即攻击的排列顺序。 |
| 缺省 | `attacks` 缺失时自动追加一个 `moveattack` 攻击。 |
| 攻击名 | 块自身的名字就是攻击 id。 |
| 重复 | 同一个名字出现两次会得到两个攻击条目。 |

### 攻击块的 class 注册表

每个攻击块的 `class` 决定它实例化的攻击类型。注册表恰好 5 项：

| `class=` | 说明 |
|---|---|
| `moveattack` | 近战/移动攻击。 |
| `throw` | 投掷。 |
| `respawn` | 复活。 |
| `scripted` | 脚本驱动。 |
| `spell` | 法术。 |

- `class=spirit` 不是合法值：精魂攻击不在这个注册表内，它走顶层 `spirit` 块。
- `class` 缺失或不在表中时不会构造攻击对象；该攻击在 `attacks=` 中占位但不可用。
- `class` 决定该块可以使用哪些附加键，见「各 class 附加键」。

### features=

逗号分隔的特性名列表。

| 规则 | 说明 |
|---|---|
| 空字符串 | 被拒绝，保留默认特性集。 |
| 处理方式 | 解析后做规范化与去重，结果是集合而不是原始字符串。 |
| 默认 | 全局默认特性集。攻击块上的 `features` / `nfeatures` 使用同一个默认集。 |
| 顺序 | 集合无序，书写顺序不承载语义。 |
| 任意特性名 | 按名字保留，不校验是否存在。 |

### resistances{} 与 damage{}

两个块都是**名字驱动**的：键名取自引擎的伤害类型表，而不是文件里自由定义。

| 块 | 位置 | 值的写法 |
|---|---|---|
| `resistances{}` | `arena_params` 直接子块 | `physical=…`，每种类型一条 |
| `damage{}` | 每个攻击块内 | `physical=8,10`，逗号分隔两个整数 |

- 有效的伤害类型名为 `physical`、`poison`、`fire`、`magic`、`astral`。
- `resistances{}` 的每条是 12 字节记录；中性重置值为 `{0, -1000, 0}`。块内条目数小于等于 0 时整个块被跳过。
- `damage{}` 的两半都按 `atoi` 解析，因此只接受整数；`damage{physical=8,10}` 的两个值分别保存。
- 两个块都不会因为键名不认识而报错；不认识的键不会被读取。
- 缺少某个类型时该类型取中性记录 `{0, -1000, 0}`。

`damage{}` 只向下读两层：`arena_params/<攻击块>/damage`。写更深一层的 `damage{}` 不会被读取。

### custom_params{}

只收集**子键名**，一个子节点一个名字，值被完全忽略。

```
custom_params {
  power=
  vamp=
  mass_attack=
  tars_available=
}
```

| 规则 | 说明 |
|---|---|
| 值 | 不读取。写空、写数字、写字符串都一样。 |
| 顺序 | 按子节点顺序保留。 |
| 用途 | 作为名字列表交给脚本层判断。 |
| 空块 | 得到空列表。 |

### posthitmaster 与 posthitslave

命中后触发的效果列表，逗号分隔。两个键结构相同，分别对应主手与副手。

| 项 | 内容 |
|---|---|
| 位置 | 攻击块 |
| 写法 | `posthitmaster=effect_a,effect_b` |
| 元素结构 | `{int=-100, string, byte=0}` |
| 缺省 | 空列表 |
| 顺序 | 列表顺序即触发顺序 |

- 第一个整数槽固定初始化为 `-100`，不是可配置字段。
- 字符串是效果名，由脚本层解析。
- 末尾字节初始化为 `0`。
- 同一个效果名可以在两个列表里各出现一次，互不影响。

```
strike {
  class=moveattack
  posthitmaster=poison,weakness
  posthitslave=poison_slave
}
```

### arena_bonuses{}

战斗奖励块。子块的键是**从 1 开始的连续十进制编号**。

| 规则 | 说明 |
|---|---|
| 起始 | `1`。 |
| 连续性 | 必须连续；解析在第一个缺失编号处停止，后面的奖励被整体截断。 |
| 编号 `0` | 不会被读取。 |
| 非块节点 | 编号对应的节点不是块时，等同于缺失，同样截断。 |
| 编号跳跃 | 例如只有 `1` 和 `3` 时，`3` 永远不会生效。 |

每个奖励块的键：

| 键 | 类型 | 说明 |
|---|---|---|
| `logbits` | 字符串 | 转成位掩码；只有当前日志位向量包含该位时，本条奖励才生效。 |
| `daytime` | int | 与 `1 << 小时` 做按位与，用于时段条件。 |
| 其它 | int 或百分比 | 按竞技场属性名解释，作为增量写入单位属性。 |

竞技场属性名：

| id | 名称 | id | 名称 |
|---:|---|---:|---|
| 0 | `speed` | 8 | `disspec` |
| 1 | `attack` | 9 | `disreload` |
| 2 | `defense` | 10 | `dismove` |
| 3 | `health` | 11 | `skipmove` |
| 4 | `initiative` | 12 | `autofight` |
| 5 | `moral` | 13 | `hitback` |
| 6 | `defenseup` | 14 | `hitbackprotect` |
| 7 | `dfactor` | 15 | `krit` |

名字不在此表中时输出 `arena_bonuses: unknown param '%s'` 并跳过该子键。属性名区分大小写，`Attack` 不是 `attack`。

### 50% 百分比后缀

奖励数值有两种写法，靠**最后一个字符**是否为 `%` 区分：

| 写法 | 含义 | 例子 |
|---|---|---|
| `<int>` | 绝对值 | `attack=20`、`moral=-2` |
| `<number>%` | 相对值 | `initiative=50%`、`defense=25%`、`krit=-50%` |

- 两种值走**不同的参数通道**：百分比值不会污染绝对值通道。
- 允许负值，绝对值与百分比都支持。
- 百分号必须是最后一个字符；写在数字前面（`%50`）不会被识别为百分比。
- 百分比按当前属性值计算增量，绝对值直接相加。

### 攻击块键

布尔键打包在同一个标志字中。字符串键分 ANSI 与 UTF-16 两种。

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `damage` | 块 | 空 | 伤害表，见上。 |
| `group` | 标志位 | **缺省时置位** | 组攻击。省略该键会**打开**两个标志位。 |
| `conditions` | 块 | 空 | 生效条件，见下。 |
| `dontusenearenemy` | bool | `0` | 不使用近战敌人。 |
| `custom_params` | 块 | 空 | 仅收集名字。 |
| `picture` | 字符串 | 空 | 图标。 |
| `picture_small` | 字符串 | 空 | 小图标。 |
| `device` | 字符串 | 空 | 装置。 |
| `warning` | UTF-16 字符串 | `sw_default` | 见「warning 与 script_calccells」。 |
| `infohint` | UTF-16 字符串 | 空 | 信息提示。 |
| `hinthead` | UTF-16 字符串 | 空 | 提示标题。 |
| `hint` | UTF-16 字符串 | 空 | 提示正文。 |
| `hint_config` | UTF-16 字符串 | 空 | 提示配置。 |
| `attack_id` | 字符串 | 空 | 攻击 id。 |
| `log_label` | UTF-16 字符串 | 空 | 日志标签。 |
| `log_image` | UTF-16 字符串 | 空 | 日志图标。 |
| `hint_gen_script` | 字符串 | 空 | 提示生成脚本。 |
| `distance` | float | `0`，随后替换为 `1` | 写 `0` 会被强制改成 `1`。 |
| `ad_factor` | bool | `1` | 攻防系数开关。 |
| `ai_ignore` | bool | `0` | AI 忽略。 |
| `no_hint` | bool | `0` | 不显示提示。 |
| `always_hint` | bool | `0` | 总是显示提示。 |
| `deadonly` | bool | `0` | 仅对死亡目标。 |
| `endmove` | bool | `1` | 结束移动。 |
| `require_skill` | 字符串 | 空 | 需要的技能。 |
| `disabled` | bool | 继承 `require_skill` | 未写时由 `require_skill` 推导。 |
| `moves` | float | `0`，随后替换为 `-100.0` | 写 `0` 会被改成 `-100.0`。 |
| `reload` | int | `0` | 装填。 |
| `base_attack` | bool | 构造参数 | 基础攻击标记。 |
| `showdmg` | bool | `0` | 显示伤害。 |
| `nonextifenemy` | bool | `0` | 不攻击相邻敌人。 |
| `nfeatures` | 集合 | 全局默认集 | 需要的特性。 |
| `features` | 集合 | 全局默认集 | 提供的特性。 |
| `script_highlight` | 字符串 | 空 | 高亮脚本。 |

`distance` 与 `moves` 把 0 视为未设置并替换成边界值，是同一类陷阱：0 不是一个可用的显式值。需要“无距离限制/无移动”时，要么省略键，要么写一个非零的小值。`group` 则是反向的：省略该键会打开标志位，需要关闭时显式写 `false`。

### 五种攻击块的写法

每个攻击块都要写 `class`；`damage` 按需要提供（缺省为空表）。其余键按 class 取用；与 class 无关的键会被忽略，不会报错。

近战/移动攻击：

```
strike {
  class=moveattack
  damage { physical=8,10 }
  distance=1.5
  moves=0.5
  endmove=1
  ad_factor=1
  anim_attack=attack
}
```

`moves` 必须写非零值；写 `0` 会被改成 `-100.0`。

投掷：

```
shot {
  class=throw
  damage { physical=6,12 }
  distance=6
  mindist=1
  friendly_fire=false
  fixpath=true
  animation=attack
  framekey=throw
}
```

`mindist`、`friendly_fire`、`fixpath` 是投掷专用的距离与路径开关。

法术：

```
bolt {
  class=spell
  spell=spell_icethorn
  level=2
  damage { magic=6,8 }
  warning=sw_firepower
}
```

`level` 是该法术的等级；`spell` 是法术名。

脚本攻击：

```
curse {
  class=scripted
  script_attack=cast_curse
  script_calccells=calccells_all_enemy_actors_takes_damage
  custom_params {
    power=
    mass_attack=
  }
  warning=
}
```

`script_attack` 决定攻击怎么执行，`script_calccells` 决定合法目标格。两者都是 Lua 全局函数名。

复活：

```
raise {
  class=respawn
  rephits=100
  animation=respawn
  cure=true
}
```

`rephits` 是复活所需命中数，默认 100。

### conditions{}

生效条件块。子键：

| 子键 | 含义 |
|---|---|
| `race` | 目标种族。 |
| `level` | 目标等级。 |
| `unit` | 目标单位。 |
| `~race` / `~level` / `~unit` | 带 `~` 前缀的写法。 |

### 各 class 附加键

| class | 附加键 |
|---|---|
| `scripted` | `penalty`、`script_attack`、`script_calccells`、`script_filter`、`attack_cursor` |
| `spell` | `spell`、`level` |
| `respawn` | `rephits`（默认 `100`）、`cure`（两个标志位）、`animation` |
| `throw` | `penalty`、`mindist`、`friendly_fire`、`fixpath`、`fixavcells`、`animation`、`framekey` |
| `moveattack` | `speed`（默认 `0`）、`usefly`（默认 `-1`）、`tocorpse_ap`、`rush_dmg_inc`、`fixpath`、`fixavcells`、`anim_attack`、`options`、`maoptions` |

说明：

| 键 | 作用 |
|---|---|
| `script_attack` | 攻击执行脚本的 Lua 全局函数名。 |
| `script_calccells` | 目标格计算脚本的 Lua 全局函数名。 |
| `script_filter` | 过滤脚本名。 |
| `attack_cursor` | 攻击光标名。 |
| `spell` | 法术名。 |
| `rephits` | 复活所需命中数，默认 100。 |
| `animation` | `throw` / `respawn` 使用的动画键名。 |
| `framekey` | 帧键名。 |
| `anim_attack` | `moveattack` 的攻击动画键名。 |
| `options` / `maoptions` | 选项列表。 |

### spirit 块

顶层 `spirit` 块是精魂单位的攻击定义容器，按攻击块名分组：

```
spirit {
  attack {
    script_attack=cast_spirit_bolt
    script_calccells=calccells_all_enemy_actors_takes_damage
    framekey=spirit_attack
  }
}
```

| 规则 | 说明 |
|---|---|
| 位置 | 顶层块，与 `main`、`arena_params` 平级。 |
| 子块 | 以攻击名命名的攻击块，块内直接写该攻击的键。 |
| 脚本键 | `script_attack`、`script_calccells`、`framekey` 在该路径上单独存放，语义与 `scripted` 攻击上的同名键相同。 |
| 与 `arena_params` 的关系 | 两者各自独立解析；同一个单位可以同时拥有两者，互不覆盖。 |
| 与攻击注册表的关系 | 精魂攻击不走 `arena_params` 的 5 项 `class` 注册表；`class=spirit` 不是合法的攻击 `class`。 |
| 空值 | `script_calccells=` 与省略该键等价，不执行脚本。 |

`spirit{}` 是精魂攻击的声明入口；`class=spirit` 是 17 项单位注册表中的精魂类别。两者名字相同但属于不同层：前者是块，后者是 `main` 的键值。

### 分隔符

| 分隔符 | 用途 |
|---|---|
| `,` | `attacks=`、`posthitmaster=`、`posthitslave=`、`features=`，以及 `damage{type=A,B}` 的两半。 |
| `%` | 仅作后缀，用于 `arena_bonuses` 的数值。 |
| `:` | 范围分隔符，用于 `editor` 的区间值；不是 `arena_params` 的列表分隔符。 |
| `/` | 不是 `arena_params` 的段分隔符。 |

### arena_params 完整示例

```
arena_params {
  race=1
  level=3
  hitpoint=120
  initiative=5
  speed=4
  attack=12
  defense=8
  cost=240
  features=undead,special_attacks
  resistances {
    physical=30
    poison=10
    fire=10
    magic=10
    astral=0
  }
  attacks=strike,bolt
  strike {
    class=moveattack
    damage { physical=8,10 }
    distance=1.5
    ad_factor=1
    endmove=1
    warning=sw_place
    custom_params {
      power=
      mass_attack=
    }
  }
  bolt {
    class=spell
    spell=spell_icethorn
    level=2
    damage { magic=6,8 }
    warning=
  }
  arena_bonuses {
    1 {
      logbits=dungeon
      attack=20
      initiative=50%
    }
    2 {
      daytime=8
      defense=25%
    }
  }
}
```

要点：

- `damage{}` 在攻击块内部，不在 `arena_params` 下。
- `arena_bonuses` 的编号从 1 开始且连续。
- `bolt` 的空 `warning=` 抑制提示消息。
- `strike` 的 `custom_params{}` 只写入名字，值写空即可。

---

## main

`main` 是单位的主块，承载身份、类别与模型。

### 分段读取

`main` 没有统一的加载器：每个子系统只取自己关心的 2–3 个键，其余键被忽略。因此表中未列出的键不会被运行时读取；它们由编辑器一侧使用。

这也意味着一件事：**一个键写错名字不会被任何一方报错**。它只是永远不会被读到。

### 键

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `class` | 枚举 | 无 | 单位类别，见下。 |
| `model` | 标量或块 | 无 | 模型，见下。 |
| `infobox` | 对象 | 空 | 信息框。 |
| `spawnscale` | float | 引擎默认 | 出场缩放。 |
| `bboxanim` | bool | `0` | 包围盒动画。 |
| `cullcat` | float | `0` | 剔除类别；小于等于 0 时钳到 `0`。 |
| `nodimming` | bool | `0` | 不受光照变暗影响。 |
| `sloping_v` | bool | `0` | 垂直斜面适配。 |
| `sloping_h` | bool | `0` | 水平斜面适配。 |
| `apass` | 2 位枚举 | `0` | 通道，不是布尔；取值 `0..3`。 |
| `cursor` | ANSI 字符串 | 空 | 光标名。 |
| `walk_speed` | float | 引擎默认 | 行走速度。 |
| `run_speed` | float | 引擎默认 | 奔跑速度。 |
| `turn_speed` | float | `0` | 转向速度。 |
| `aggro_sound` | ANSI 字符串 | 空 | 仇恨音效。 |
| `receiver` | ANSI 字符串 | 保留原值 | 接收者。 |
| `ttl` | float | 引擎默认 | 存活时间。 |
| `selfdestruct` | bool | `0` | 自毁。 |
| `mustdieforwin` | bool | `0` | 必须击杀才算胜利。 |
| `isboss` | bool | `0` | Boss 标记。 |
| `norndframe` | bool | 未置位 | 随机起始帧关闭。 |
| `minimap_pic_size` | ANSI 字符串 | 空 | 小地图图标尺寸。 |
| `minimap_pic_type` | ANSI 字符串 | 空 | 小地图图标类型。 |

`nodimming`、`sloping_v`、`sloping_h` 是**多态布尔**：读取方按节点类型分支，`true`（字符串）、`1`（布尔/整数）、`on` 都能生效。这三个键既可以写成字符串也可以写成数字，结果一致。

`cullcat` 的钳制方向是单向的：负值变 0，正值保留。写 `-1` 想表达“不剔除”会得到 `0`。

`apass` 是 2 位字段，不是布尔。

### class 注册表

`class` 从一张 12 字节记录的表中选择单位类型。表共 **17** 项：

| `class=` | 备注 |
|---|---|
| `static` | 静态单位。 |
| `dynamic` | 动态单位。 |
| `hero` | 英雄。 |
| `army` | 队伍。 |
| `box` | 箱子。 |
| `castle` | 城堡。 |
| `npc` | NPC。 |
| `multistate` | 多状态单位，配合 `multistate{}` / `states{}`。 |
| `hollow` | 空心单位。 |
| `throwable` | 可投掷。 |
| `land` | 地形。 |
| `bridge` | 桥。 |
| `chesspiece` | 战场棋子。 |
| `pawn` | 地图 pawn，配合 `pl_*` 脚本键。 |
| `spirit` | 精魂，配合 `spirit{}`。 |
| `boat` | 船。 |
| `platform` | 平台。 |

- 17 个值之外的值不会构造任何单位对象；单位整体不出现。
- 值区分大小写，`Hero` 不是 `hero`。
- 另有一条更窄的分派路径只识别 `chesspiece`、`hero`、`boat` 三个值，以及一条只接受 `army`、`box`、`castle`、`npc` 的路径。同一个 `class` 在不同路径上的可达性不同：选择这四类之外的值时，那些路径不会处理该单位。

### model

两种写法互斥，同一文件只用其中一种：

| 写法 | 形态 | 说明 |
|---|---|---|
| 标量 | `model=footman.bma` | 单变体。等价于只有一个 0 号变体的块。 |
| 块 | `model { 0=footman.bma  1=footman_death.bma }` | 多变体表。 |

- 块内的子键是**十进制编号**，按名字查找。
- 编号必须从 `0` 开始连续。出现空号时，该变体槽位不加载任何模型，且不报错。
- 标量形式与块形式都归一到同一个“模型变体数组”；`/m:N` 索引的就是这个数组。
- 某些单位（道路、房间、纯场景对象）不声明 `model`。
- 两种写法同时出现时只有一种生效；不要这样写。

多变体单位的典型用法：基础网格是 0 号，死亡/复活网格是 1 号，相应的动画用 `/m:1` 指定到 1 号变体。

### main 示例

```
main {
  class=chesspiece
  model {
    0=archer.bma
    1=archer_death.bma
  }
  spawnscale=1.0
  walk_speed=1.4
  run_speed=2.6
  turn_speed=6.0
  cullcat=0.5
  nodimming=true
  minimap_pic_size=32
}
```

---

## warning 与 script_calccells

这两个键都属于攻击块，都容易被误当成资源引用。

### warning

| 项 | 内容 |
|---|---|
| 位置 | 攻击块 |
| 类型 | UTF-16 字符串 |
| 默认值 | `sw_default` |
| 取值 | `.lng` 文件中的标签键 |

- 值是**本地化标签键**，不是音效 id。
- 当技能无法解析出合法目标格时，引擎把它包成 `<label=…>` 并作为聊天消息发出。
- 空值（`warning=`）会**抑制**该消息。
- 法术攻击路径上，`sw_default` 会被替换为 `spell_warning_default`。
- 引擎不校验标签键是否存在；写了不存在的键会显示为未解析的标签。
- 该字段不参与目标选择、不显示警告图标、不播放声音。

标签键的命名没有强制前缀，原版内容里同时存在 `sw_*`、`warning_*` 与自由命名（如 `chieftain_feed_warn`、`wh_no_mage`）。

### script_calccells

| 项 | 内容 |
|---|---|
| 位置 | `scripted` 攻击块，以及顶层 `spirit` 块内的攻击块 |
| 类型 | 字符串 |
| 默认值 | 空 |
| 取值 | Lua 全局函数名 |

- 该 Lua 函数负责计算该攻击的合法目标格。
- 值为空与省略该键**行为完全相同**：守卫在调用 Lua 之前就返回，什么也不执行。
- 不存在默认脚本，也没有回退脚本。
- 值非空但 Lua 全局函数不存在或不是函数时，输出一条 `LUA function execution failed: %s` 警告，不崩溃。
- Lua 函数没有返回布尔值时输出一条类型警告。
- 精魂路径上的 `script_calccells` 与 `script_attack` 是另一对字段，二者位置与 `scripted` 不同，但值语义相同。

```
arena_params {
  attacks=curse
  curse {
    class=scripted
    script_attack=cast_curse
    script_calccells=calccells_all_enemy_actors_takes_damage
    warning=sw_curse
  }
}
```

---

## scripts

`scripts` 把行为钩子映射到 Lua 全局函数。

### 值

每个子键的值是一个**Lua 全局函数名**。运行时按名字在 Lua 全局表中查找，并要求它是一个函数。

```
scripts {
  idle=default_idle
  scenario=default_scenario
  after_move=bear_after_move
}
```

- 值不加引号，不加 `.lua` 后缀，不写路径。
- 没有注册表：引擎只按 `scripts{<键>}` 逐项查找。
- 引擎不提供任何默认值。文件里出现的名字都是作者写的。
- 函数名区分大小写。
- 同一个函数可以被多个键引用。

### 键与触发时机

| 键 | 触发时机 | 键缺失时 |
|---|---|---|
| `idle` | idle 脑状态。 | 句柄为空并写日志。 |
| `scenario` | 场景状态机。 | 句柄清空，部分分支写日志。 |
| `subturn_modificators` | 每个子回合，按单位逐个调用。 | 静默跳过。 |
| `pawn_change_attack` | pawn 选中的攻击变化。 | 视为“已处理”，不调用 Lua。 |
| `pl_hitback` | pawn 反击判定。 | 视为“已处理/允许”。 |
| `pl_aftermove` | pawn 移动后。 | 视为“已处理”。 |
| `boss_attack_cell` | AI 判断 boss 能否攻击该格。 | 拒绝（返回 `0`）。 |
| `cell_attack_boss` | AI 判断该格能否攻击 boss。 | 拒绝（返回 `0`）。 |
| `choose_target` | AI 选择目标。 | 保留上一个句柄。 |
| `pl_bonus` | 属性/加成重算。 | 空名称。 |
| `after_move` | pawn 移动结束。 | 静默跳过。 |

层级说明：

| 前缀 | 层级 | 读取者 |
|---|---|---|
| `pl_*` | pawn 级 | pawn 对象用自身的原子数据读取。 |
| 其余 | 角色/大脑级 | 大脑对象读取。 |

两者读的是同一个原子文件的同一个 `scripts` 段。`think` 也是可识别的键。另有 `pl_onspawn`、`pl_can_trap`、`pl_trap` 三个 pawn 级键可被识别，原版内容未使用。

### scripts 失败模式

| 情况 | 结果 |
|---|---|
| 没有 `scripts` 段 | 解析结果为 NULL；部分大脑路径输出 `atom has no any scripts`。 |
| 键缺失 | 结果为 NULL，**不写日志**。后果由调用方决定：`pl_*` 家族返回 1，`cell_attack_boss` / `boss_attack_cell` 返回 0（拒绝），`idle` 写日志。 |
| 键存在但值为空 | 与键缺失完全相同。 |
| 值非空但 Lua 全局不存在 | 输出一条 `LUA function execution failed: %s`，走失败分支；不崩溃、不 assert。 |
| Lua 函数不返回布尔值 | 输出一条类型警告。 |
| 函数执行中途报错 | 该次钩子按失败处理，游戏继续。 |

### 命名与查找

- 函数名在 Lua 全局表中查找，因此必须定义在会被加载的 `.lua` 文件里。
- 命名没有强制规则，但原版内容里同一类钩子倾向用同一前缀：`default_*`、`quest_*`、`army_*`、`*_selattack`、`*_selhitback`、`calccells_*`、`*_calccells`。
- 找不到函数时的日志只出现一次，之后按失败分支处理；不会每帧重复刷屏。
- 改名 Lua 函数时必须同步改所有引用它的 `.atom`，否则钩子静默失效。

### scripts 完整示例

```
scripts {
  idle=default_idle
  scenario=default_scenario
  subturn_modificators=orc_subturn_refresh
  pawn_change_attack=archer_selattack
  pl_hitback=archer_selhitback
  pl_aftermove=archer_aftermove
  pl_bonus=archer_bonus
  after_move=archer_after_move
  boss_attack_cell=boss_can_attack_cell
  cell_attack_boss=cell_can_attack_boss
  choose_target=archer_choose_target
}
```

要点：

- 每个值都是 Lua 全局函数名，不带路径与后缀。
- 用不到的键整条省略，不要写空值：空值与省略等价，但省略更清楚。
- `pl_*` 只对 `class=pawn` 的单位有意义；其它类别写了也不会被调用。
- `boss_attack_cell` / `cell_attack_boss` 依赖 pawn 的标志位，两键同时存在时两个判定都会执行。

---

## prefetch

`prefetch` 声明该单位需要常驻内存的资源。

### 语法

```
prefetch {
  footman_idle.bsa=file
  footman.bma=file
  ui_decal.dds=file
}
```

| 规则 | 说明 |
|---|---|
| 子键 | 资源文件名，可带路径。 |
| 值 | **必须**是字面量 `file`（区分大小写）。 |
| 允许的扩展名 | 无限制。`.bsa`、`.dds`、`.ptb`、`.bma`、`.envlp`、`.vmsp`、`.wav`、`.track` 都可用。 |
| 条目数 | 无上限、无时间预算、无字节预算。 |
| 顺序 | 不承载语义。 |
| 重复 | 同一个文件名写两次没有额外效果。 |

### 语义

- `prefetch` 是**纯驻留钉**：把文件完整读入内存，并在该单位实例存活期间保持引用。
- 每个单位实例在创建时执行一次，且只执行一次；重生会得到新实例并重新钉一次。
- 它不参与任何加载逻辑。动画、模型、粒子都走各自的加载路径；`prefetch` 只影响这些资源是否已被提前读入、是否会被换出。
- 它不能让一个引擎不认识的资源变得可用：只对已注册到虚拟文件系统的文件有效。
- 同名文件按 basename 优先解析，找不到再按完整路径解析；因此裸文件名不一定指向同目录下那一份。
- 读取是**同步、阻塞**的，发生在创建该单位的那条线程上。
- 钉住的是文件对象本身；`prefetch` 不改变任何子系统读取该文件的方式。

### 资源类型

`prefetch` 不限制扩展名，因此可以用它把单位用到的所有热资源一起钉住：

| 扩展名 | 内容 |
|---|---|
| `.bsa` | 动画剪辑。 |
| `.bma` / `.bms` | 模型与网格，包括多模型单位的变体网格。 |
| `.dds` | 贴图、贴花、UI 覆盖层。 |
| `.ptb` | 粒子效果树。 |
| `.envlp` | 镜头震动包络。 |
| `.vmsp` | 顶点网格采样数据。 |
| `.wav` | 音效。 |
| `.track` | 音乐轨。 |

列资源时按“这个单位实际会用到的文件”来列，而不是按“看起来相关的文件”。多模型单位要把 `model{}` 里每个变体的网格都列上，尤其是死亡/复活变体。

### prefetch 失败模式

| 情况 | 后果 |
|---|---|
| 值不是 `file`（如 `files`、`1`、`true`、空） | 该条被跳过，无错误、无日志。 |
| 文件名不在虚拟文件系统中 | 跳过，无日志。拼错的文件名与“正确但多余”的条目无法区分。 |
| 文件已注册但磁盘上缺失/不可读 | 读取失败，跳过，无日志。 |
| 读取长度不足 | 缓冲区释放，跳过，无日志。 |
| `animations` 用到的 `.bsa` 没有列出 | 无影响，最多在战斗中出现一次流式加载卡顿。 |
| 列出了没有任何角色引用的文件 | 文件被完整读入并钉到该实例死亡。**这是唯一会主动造成损害的错误**：浪费内存与同步读时间，N 个并发实例就是 N 份。 |
| `prefetch` 不是块 | 整段被静默忽略。 |
| 同一实例第二次尝试 | 跳过（一次性）。 |
| 内存分配失败 | 空指针解引用。仅内存耗尽时可达。 |

实践规则：**少列优于多列**。漏列的代价最多是一次卡顿；多列会按实例数长期占用内存。一个包含 3000 条 `.bsa` 的 `prefetch` 块会让每个该单位实例都把 3000 个文件读进内存。

### prefetch 示例

```
prefetch {
  archer_idle.bsa=file
  archer_attack.bsa=file
  archer_move.bsa=file
  archer_death.bsa=file
  archer.bma=file
  archer_death.bma=file
  archer_hit.wav=file
  archer_shot.ptb=file
}
```

---

## attachments

按动画名挂载的粒子、声音、网格与镜头特效。子对象在所属动画播放时激活。

### 0 与 1

`attachments` 的直接子块名只有两种合法值：

| 块名 | 挂点类型 | 挂到哪里 |
|---|---|---|
| `0` | 骨骼挂点 | 当前活动模型的挂点槽 `N`。 |
| `1` | 原子根挂点 | 原子根，附带一个局部变换。 |

- 名字按字节精确比较。其他名字不产生挂点。
- 两种块都可以在一个文件里重复任意多次，**是叠加关系，不是覆盖关系**，顺序无关。
- 每个 `N{}` 块各自携带自己的 `slot=` / `coord=`。
- 一个文件里可以有多个 `0{}`，每个指向不同的槽位；也可以有多个 `1{}`，每个带不同的 `coord`。
- `attachments` 是空的（没有任何 `0{}` / `1{}`）时，不产生挂点，也不报错。

### slot 与挂点表

`0{}` 的 `slot` 索引模型自带的 **32 字节挂点表**。

| 项 | 值 |
|---|---|
| 类型 | int |
| 范围 | `0 … 8`，超出时钳到边界 |
| 默认 | `0` |
| 表项数 | 9（硬编码） |
| 表项步长 | 32 字节 |

表项结构：

```c
struct attach_slot {      // 32 bytes
    int   bone_index;     // +0x00  选择模型骨骼矩阵数组中的一根骨；<= 0 表示空槽
    float pos[3];         // +0x04  模型根坐标空间中的位置（不是骨骼局部偏移）
    float rot[3];         // +0x10  欧拉角
    float scale;          // +0x1C  统一缩放
};
```

| 规则 | 说明 |
|---|---|
| `slot` 语义 | 第 N 条挂点记录；记录自己通过 `bone_index` 指定跟随哪根骨。 |
| 绑定归属 | 槽位到骨骼的映射是**被加载模型**的属性，不是 `.atom` 的属性。同一份 `.atom` 换模型后 `slot=5` 会落到另一根骨。 |
| 空槽 | `bone_index <= 0` 或槽位未被填充时，挂点回落到原子根的默认变换，无错误、无日志。 |
| `slot=0` | 与省略 `slot` 完全相同。 |
| 越界 | 钳到 `0…8`，因此不会崩，只会得到一个空挂点。 |
| 表项数 | 表固定 9 项，与模型的骨骼数量无关。骨骼再多，也只有 9 个槽。 |
| 位置语义 | `pos` 是模型根坐标系里的绝对位置，不是骨骼局部偏移；`bone_index` 只决定跟随哪根骨的动画。 |
| 旋转 | `rot` 多数记录为 `(0,0,0)`，需要朝向时才是非零欧拉角。 |
| 缩放 | `scale` 在原版记录里为 1.0。 |

**`slot` 与 `model{}` 是两条正交的轴**：`model{}` 选择用哪一副网格，`slot` 选择该网格挂点表里的第几条记录。重排模型的骨骼顺序（或重新生成模型时改变了挂点记录）会让所有引用该模型的 `slot=` 静默指向别的骨。

如果要给新模型添加挂点，必须改模型文件本身（写入那 9 条 32 字节记录）；只改 `.atom` 无法增加槽位。

### 子对象类型

`N{}` 内部按子块名精确分派：

| 子块名 | 类型 |
|---|---|
| `particle` | 粒子。 |
| `omni` | 泛光灯。 |
| `mesh` | 网格。 |
| `sound` | 声音。 |
| `camshaker` | 镜头震动。 |
| `aspawn` | 原子生成器。 |
| `ui_spawner` | UI 生成器。 |
| `dummy` | 空挂点。 |
| `light_alterator` | 光照修改器。 |

子对象初始化失败时被销毁而不是挂接。一个 `N{}` 块如果最终没有任何有效子对象，整个块被销毁，等同于不存在。

### 激活与生命周期

| 阶段 | 行为 |
|---|---|
| 加载 | 每个 `N{}` 解析出自己的子对象列表；`0{}` 与 `1{}` 追加到同一个挂点容器，互不覆盖。 |
| 动画切换 | 当前播放的动画名与子对象的 `animation` 比较；名字相同的子对象进入激活状态。 |
| 激活窗口 | 由该子对象的 `frame`（帧范围）或 `time`（秒范围）限定；未写的部分取默认值。 |
| 播放中 | `restart` 打开时特效从头循环；否则按窗口播放一次。 |
| 动画结束 | 该动画对应的激活状态结束；下一次进入同一动画时重新开始。 |
| 单位销毁 | 挂点容器随单位一起销毁，钉住的资源同时释放。 |

比较是按名字精确匹配的，因此：

- 改了动画键名就必须同步改所有引用它的 `animation` 值。
- 同一个子对象只绑定一个动画；要在多个动画里出现，就写多个子对象。
- `animation` 写错不会报错，该子对象永远不会被激活。

### 通用参数

| 键 | 文法 | 默认 / 边界 |
|---|---|---|
| `animation` | 动画键名 | 空。为空时该子对象不绑定动画。 |
| `time` | `A/B`，按 `/` 切分 | 两段按顺序钳到 `0 … 24`（秒）：`A` → `+0x00`，`B` → `+0x04`。段数不等于 2 时回落为 `+0x00 = 0`、`+0x04 = 24`。 |
| `frame` | `A/B`，按 `/` 切分 | `A` 默认 `0`；`B` 默认 `10000.0`（表示到末帧）。多余的段被忽略。 |
| `surface` | int | 有效范围 `0 … 255`；缺失或大于 255 时为 `255`。负值钳到 0。 |
| `logic_state` | int | 有效范围 `0 … 6`；其他值为 `0`。 |
| `trans` | 4 或 7 个浮点 | 见下。 |
| `coord` | 4 或 7 个浮点 | 见下。 |

`time` 的两个分量按书写顺序落到两个字段，不要交换。原版内容里出现的 `0.16666667/24`、`0/5`、`2.07421875/24`、`21/5` 都是原样的两段值；读取端按 `+0x00` / `+0x04` 分别解释，不要按大小顺序重新排列。

`frame` 的常见写法：

| 写法 | 含义 |
|---|---|
| `frame=0.01` | 从 0.01 帧播到结束（默认 10000.0）。 |
| `frame=0.01/2.01` | 只播到第 2.01 帧。 |
| `frame=0/10000` | 全段。 |

### trans 与 coord

两个键由同一套规则解析，分隔符为 `/`，**只接受两种分量个数**：

| 分量数 | 布局 |
|---:|---|
| 7 | `posX / posY / posZ / pitch / yaw / roll / scale` |
| 4 | `pitch / yaw / roll / scale`（**没有位置**） |

- 7 分量：位置做平移，三个角做旋转，`scale` 做统一缩放。
- 4 分量：只有旋转与缩放，不产生任何位移。
- 其他任何分量数（5、6、8…）整条值被**丢弃**，无错误、无日志。
- 4 分量形式写成 `0/-0/0/0.80000001` 这类值，等价于“零旋转 + 指定缩放”。
- `1{}` 的 `coord` 是块自身的标量，与 `particle{}` / `camshaker{}` 等子块平级，不写在子块内部。
- 省略 `coord` 时使用单位变换。

`trans` 与模型挂点记录复合：位置相加，缩放相乘。零位移的 `trans` 不会重置挂点锚点。

| 需要的效果 | 写法 |
|---|---|
| 只在挂点原地生成 | `trans=0/0/0/0/0/0/1`（7 分量，零位移、不缩放） |
| 整体放大一倍 | `trans=0/0/0/0/0/0/2`（7 分量） |
| 只旋转 90° | `trans=0/1.57079637/0/1`（4 分量：pitch/yaw/roll/scale） |
| 从挂点上移 1 个单位 | `trans=0/1/0/0/0/0/1`（7 分量） |

7 分量与 4 分量的选择不是风格问题：4 分量**不能**表达位移。需要位移时必须写满 7 个。

### 布尔字面量

所有布尔键共用一套字面量解析：

| 结果 | 接受的字面量 |
|---|---|
| true | `1`、`true`、`on`、`enable`、`yes` |
| false | `0`、`false`、`off`、`disable`、`no` |
| false（兜底） | 其他一切值，包括空字符串 |

比较是**逐字节且区分大小写**的：`true` 为真，`TRUE` 为假，`2` 为假，`Compass=true` 这个键名的大小写错误同样不生效。写错字面量不会报错，标志只是保持关闭。

这条规则同时适用于 `compass`、`bboxtop`、`nopscale`、`restart`、`iina` 这类通用标志，以及 `main` 里的 `nodimming` 等布尔键。

### 标志键

| 键 | 归属 | 形式 | 说明 |
|---|---|---|---|
| `compass` | 通用 | 布尔，标志位 5（`0x20`） | 公告板：旋转行被相机矩阵覆盖。 |
| `bboxtop` | 通用 | 布尔，标志位 9（`0x200`） | 以包围盒顶部作为锚点。 |
| `nopscale` | 通用 | 布尔，标志位 10（`0x400`） | 矩阵平移 Y 叠加父级偏移。 |
| `restart` | 通用 | 布尔，标志位 4（`0x10`） | 特效从头循环。 |
| `iina` | 通用 | 布尔，标志位 11（`0x800`） | 布尔标志。 |
| `fadetime` | `sound` | float，默认 `0.0` | 淡出时长，无钳制。 |
| `attenuation` | `camshaker` | float，默认 `0.0` | 衰减，无钳制，纯粹是作者取值。 |
| `atag` | `aspawn` | 字符串，默认空 | 生成的原子/特效名。 |
| `tag` | `dummy` | 字符串 | 挂点标签，与运行时标签查找匹配。 |
| `envelope` | `camshaker` | 字符串 | 包络名。 |

标志位是互不干扰的独立位；同一个子对象上可以同时写多个标志键。

`fadetime` 没有引擎默认值：省略即 `0.0`，也就是不淡出。原版内容里常见的 `60` 是作者写进文件的，不是引擎提供的默认值。

`attenuation` 没有上限也没有下限，原版内容里的取值跨度很大。不要按某个“合理范围”去校验它。

### 各子类型的键

| 子块 | 键（类型 / 默认） |
|---|---|
| `particle` | `file`（字符串，`.ptb`）、`trans`（4 或 7 浮点）、`bboxtop`（bool）、`logic_state`（int `0..6`）、`restart`（bool）、`compass`（bool）、`meshemission`（字符串）、`surface`（int `0..255`） |
| `omni` | `key`（恰好 4 个分量：`SIZE/COLOUR/BLEND/浮点`）、`lightland`（字符串）、`restart`（bool）、`trans`（4 或 7 浮点）、`animation`（动画键）、`frame`（`A/B`，`B` 默认 `10000.0`） |
| `sound` | `file`（字符串）、`fadetime`（float，默认 `0.0`）、`iina`（bool）、`time`（`A/B`，均 `0..24`）、`restart`（bool）、`trans`（4 或 7 浮点） |
| `mesh` | `file`（字符串，`.bma` / `.bms`）、`time`（`A/B`，均 `0..24`）、`frame`（`A/B`）、`animation`（动画键）、`trans`（4 或 7 浮点） |
| `camshaker` | `envelope`（字符串）、`attenuation`（float，默认 `0.0`）、`frame`（`A/B`）、`animation`（动画键）、`restart`（bool） |
| `aspawn` | `atag`（字符串）、`trans`（4 或 7 浮点）、`restart`（bool）、`frame`（`A/B`）、`animation`（动画键） |
| `dummy` | `tag`（字符串）、`trans`（4 或 7 浮点） |
| `light_alterator` | `key`（恰好 13 个浮点）、`restart`（bool）、`frame`（`A/B`）、`animation`（动画键） |

`key` 的分量数是硬约束：

| 子块 | 分量数 | 内容 |
|---|---:|---|
| `omni` | 4 | `SIZE`（float）/ `COLOUR`（AARRGGBB）/ `BLEND`（float）/ 第 4 个 float |
| `light_alterator` | 13 | 13 个 float |

分量数不符即不解析，该子对象没有灯光参数。

### 键全集

`attachments` 子对象可用的 23 个键：

```
animation  atag  attenuation  bboxtop  compass  coord  envelope
fadetime   file  frame        iina     key      lifetime  lightland
logic_state  meshemission  nopscale  restart  slot  surface  tag  time  trans
```

按子块归类后，仍然只有上表列出的组合会被读取；把 `fadetime` 写进 `particle{}` 不会生效，也不会报错。

### 完整示例

```
attachments {
  0 {
    slot=5
    particle {
      file=fire.ptb
      animation=attack
      frame=0.01
      bboxtop=true
      trans=0/0/0/0/0/0/1
    }
    sound {
      file=hit.wav
      animation=attack
      time=0/1.5
      fadetime=60
      iina=true
    }
  }
  1 {
    coord=0/1.5/0/0/0/0/1
    camshaker {
      envelope=shake_small
      attenuation=0.2
      animation=death
      frame=0.01
    }
  }
}
```

要点：

- `0{}` 的 `slot` 与内部子对象的 `animation` 配合：只有该动画播放时才从这个槽位生成特效。
- `1{}` 的 `coord` 是块自身的标量，不写进 `camshaker{}`。
- `time` 的两个分量落点与字段顺序相反；示例中的分量顺序照抄即可，不要重排。
- `fadetime=60` 是作者写的值，不是默认值；省略它就是 0。

---

## 完整文件示例

下面是一个战场弓箭手单位的完整文件，覆盖全部常用块。注释用 `//`，仅作说明；实际文件可以不带注释。

```
// 单位：弓箭手

main {
  class=chesspiece
  model {
    0=archer.bma
    1=archer_death.bma
  }
  spawnscale=1.0
  walk_speed=1.4
  run_speed=2.6
  turn_speed=6.0
  cullcat=0.5
  nodimming=true
  bboxanim=false
  minimap_pic_size=32
}

animations {
  idle=/t:1:3:idlemain:1:1:rarelist
  idlemain=archer_idle.bsa/fr:25:50/r:0:35
  rarelist=/fwd:1:rare
  rare=archer_rare.bsa/fr:25:50
  move=archer_move.bsa/fr:25:50
  start=archer_move.bsa/fr:25:50/r:0:10
  stop=archer_move.bsa/fr:25:50/r:20:30
  attack=archer_attack.bsa/fr:25:50
  cast=archer_cast.bsa/fr:25:50
  damage=archer_damage.bsa/fr:25:50
  death=archer_death.bsa/fr:25:50/m:1
  telein=/mo/r:0:25
  teleout=archer_idle.bsa/fr:25:50/r:40:75

  @attack {
    8.0?x=
    0.0=cam
  }
  @cast {
    12.0?x=
  }
  @damage {
    2.0?x=
  }
  @death {
    2.0?x=
    20.0=alpha/0/25
  }
}

arena_params {
  race=1
  level=2
  hitpoint=90
  initiative=6
  speed=4
  attack=10
  defense=6
  cost=180
  hitpointbar=1
  features=archer,human
  resistances {
    physical=15
    poison=5
    fire=5
    magic=5
    astral=0
  }
  attacks=shot,volley
  shot {
    class=throw
    damage { physical=6,10 }
    distance=6
    mindist=1
    friendly_fire=false
    fixpath=true
    animation=attack
    warning=sw_near
  }
  volley {
    class=scripted
    script_attack=cast_volley
    script_calccells=calccells_all_enemy_actors_takes_damage
    custom_params {
      mass_attack=
      power=
    }
    warning=sw_place
  }
  arena_bonuses {
    1 {
      logbits=dungeon
      attack=15%
    }
  }
}

scripts {
  idle=default_idle
  scenario=default_scenario
  pl_aftermove=archer_aftermove
}

prefetch {
  archer_idle.bsa=file
  archer_rare.bsa=file
  archer_move.bsa=file
  archer_attack.bsa=file
  archer_cast.bsa=file
  archer_damage.bsa=file
  archer_death.bsa=file
  archer.bma=file
  archer_death.bma=file
  archer_quiver.bma=file
  archer_shot.wav=file
  arrow_trail.ptb=file
}

attachments {
  0 {
    slot=5
    particle {
      file=arrow_trail.ptb
      animation=attack
      frame=0.0/0.8
      trans=0/0/0/0/0/0/1
    }
  }
  0 {
    slot=2
    mesh {
      file=archer_quiver.bma
      animation=idle
      frame=0.01
      trans=0/0/0/0/0/0/1
    }
  }
  1 {
    coord=0/0/0/0/0/0/1
    sound {
      file=archer_shot.wav
      animation=attack
      time=0/1.0
      fadetime=0
      iina=false
    }
  }
}

vars {
  ai_role=archer
}
```

逐块说明：

| 块 | 要点 |
|---|---|
| `main` | `class` 必须在 17 项注册表内；`model{}` 的编号从 0 连续。 |
| `animations` | 覆盖了四种值形状：单动画、`/t:` 链、`/fwd:` 组、`/mo` 静态姿势。`death` 用 `/m:1` 指向死亡网格。 |
| `@attack` / `@cast` / `@damage` / `@death` | 每个块名都对应 `animations` 里的同名键；触发帧必须小于对应剪辑的帧数。 |
| `arena_params` | `resistances{}` 是 `arena_params` 的直接子块；两个 `damage{}` 都在攻击块内部。 |
| `arena_bonuses` | 编号从 1 开始；`attack=15%` 是相对值。 |
| `scripts` | 三个钩子分别对应待机、场景与 pawn 移动后。 |
| `prefetch` | 列出该单位实际会用到的全部资源，包含死亡变体网格。 |
| `attachments` | 两个 `0{}` 指向不同槽位，一个 `1{}` 挂在原子根；`coord` 是块自身的标量。 |
| `vars` | 自由键值，供脚本读取。 |

适配到其它单位时必须检查的四处：

1. `@` 块的触发帧与各自剪辑的帧数是否匹配。
2. `slot=` 指向的模型槽位是否存在（换模型后尤其要查）。
3. `prefetch` 的文件名与 `animations` / `model` 中引用的名字是否一致。
4. `damage{}` 的伤害类型名是否在五种有效类型之内。

### 第二个示例：地图 pawn

地图上的中立生物走另一套路径：`class=pawn`，使用 `pl_*` 钩子，通常不需要 `arena_params`。

```
// 地图上的中立生物

main {
  class=pawn
  model=boar.bma
  walk_speed=2.0
  run_speed=3.2
  turn_speed=4.0
  norndframe=true
}

animations {
  idle=boar_idle.bsa/fr:25:50
  move=boar_move.bsa/fr:25:50
  start=boar_move.bsa/fr:25:50/r:0:8
  stop=boar_move.bsa/fr:25:50/r:12:20
  lturn=boar_move.bsa/fr:25:50/r:0:8
  rturn=boar_move.bsa/fr:25:50/r:12:20
  attack=boar_attack.bsa/fr:25:50
  damage=boar_damage.bsa/fr:25:50
  death=boar_death.bsa/fr:25:50
  cursor=/mo/r:0:10

  @attack {
    6.0?x=
  }
  @death {
    2.0?x=
  }
}

scripts {
  idle=default_idle
  scenario=object_scenario
  pl_aftermove=boar_aftermove
  pl_hitback=boar_hitback
}

prefetch {
  boar_idle.bsa=file
  boar_move.bsa=file
  boar_attack.bsa=file
  boar_damage.bsa=file
  boar_death.bsa=file
  boar.bma=file
}

vars {
  tamable=true
}
```

与战场单位的差异：

| 项 | 战场单位 | 地图 pawn |
|---|---|---|
| `class` | `chesspiece` 等 | `pawn` |
| `arena_params` | 通常需要 | 通常不需要；没有该块时不参与竞技场战斗。 |
| 转向动画 | `slew` / `contra` / `clock` | `lturn` / `rturn`，可复用 `move` 剪辑的帧段 |
| 脚本钩子 | `idle` / `scenario` 为主 | 额外使用 `pl_aftermove`、`pl_hitback`、`pl_bonus` |
| 模型变体 | 常见死亡/复活变体 | 多数是单变体 |
| `cursor` | 可用 | 可用，常用 `/mo` 静态姿势 |

复用要点：`lturn` / `rturn` 指向同一条 `move` 剪辑的不同帧段时，`/r:` 的两个值必须落在该剪辑的帧数之内；`start` / `stop` 同理。这样可以用一条剪辑覆盖多个移动相关动作，代价是一改剪辑长度就要同步改所有 `/r:`。

---

## 常见错误

| 现象 | 原因 | 处理 |
|---|---|---|
| 单位后半段的块全部失效 | 少写一个 `}`，后续顶层块被吞进前一个块。 | 逐块检查花括号平衡；顶层块数量应与预期一致。 |
| 某角色的动画不播，单位站着不动 | 该角色 `@` 块的触发帧大于等于剪辑帧数。 | 按新剪辑帧数重设所有触发帧，最大为 `N-1`。 |
| 动作与反馈不同步 | 触发帧远早于接触帧。 | 把触发帧调到动作的打击/释放点。 |
| 布尔键写了却不生效 | 字面量大小写错误，或写了 `2` 之类无法识别的值。 | 只用 `1`/`true`/`on`/`enable`/`yes`。 |
| 挂点特效位置完全不对 | `trans` / `coord` 的分量数不是 4 或 7，整条值被丢弃。 | 需要位移时写满 7 个分量。 |
| 挂点特效落在原点 | `slot` 指向空槽，回落到原子根变换。 | 确认模型该槽位有记录，且 `bone_index > 0`。 |
| 换模型后挂点跑到别的骨 | 槽位到骨骼的映射由模型决定。 | 保持骨骼顺序，或同步调整模型的挂点表。 |
| 奖励只生效了一部分 | `arena_bonuses` 的编号从 0 开始或中间有空号。 | 从 1 开始连续编号。 |
| 多模型单位的某个变体加载不出来 | `model{}` 的编号不连续。 | 用 `0,1,2,…` 连续编号。 |
| 动画指向的变体不存在 | `/m:N` 与 `model{}` 的变体号不一致。 | 核对变体号，或改用标量形式。 |
| `prefetch` 看起来没起作用 | 值不是字面量 `file`，或文件名拼错。 | 两者都无日志，只能逐条核对名字与值。 |
| 单位完全不出现 | `class` 不在 17 项注册表中。 | 使用注册表内的值。 |
| 想用 `/fwd:` 做过渡，结果只有一个动作 | `/fwd:` 按权重随机挑一条并整段播完。 | 顺序播放要用 `/t:`。 |
| 特效时长异常 | `time` 写了 3 段，两个时间字段回落到 `0` 与 `24`。 | `time` 只能写两段。 |
| 特效没有位移 | 用了 4 分量 `trans` / `coord`。 | 改用 7 分量。 |
| 脚本钩子毫无反应 | `scripts` 的键名拼错，或 Lua 全局函数不存在。 | 核对键名与函数名；空值与缺省同样不执行。 |
| 提示消息不出现 | `warning=` 为空。 | 空值是抑制写法；需要消息时写标签键。 |
| 攻击块写了但不可用 | `class` 缺失或不在 5 项注册表中。 | 使用 `moveattack`/`throw`/`respawn`/`scripted`/`spell`。 |
| `distance`/`moves` 写了 0 却变成别的值 | 这两个键把 0 视为未设置。 | 省略键，或写非零值。 |
| `group` 没写却表现为开启 | 该键缺省时置位。 | 需要关闭时显式写 `false`。 |

---

## 附录：键名索引

按字母序排列，列出每个键所属的块与取值形态。同一名字出现在多个块时分行列出。

| 键 | 所属块 | 类型 / 取值 |
|---|---|---|
| `ad_factor` | 攻击块 | bool，默认 `1` |
| `after_move` | `scripts` | Lua 函数名 |
| `aggro_sound` | `main` | 字符串 |
| `ai_ignore` | 攻击块 | bool，默认 `0` |
| `always_hint` | 攻击块 | bool，默认 `0` |
| `alpha` | `@` 事件值 | `alpha/A/B` |
| `anim_attack` | `moveattack` | 动画键名 |
| `animation` | `attachments` 子对象 | 动画键名 |
| `animation` | `throw` / `respawn` / `moveattack` | 动画键名 |
| `apass` | `main` | 2 位枚举，`0..3` |
| `arenaonly` | `arena_params` | bool，标志位 25 |
| `atag` | `aspawn` | 字符串 |
| `attack` | `arena_params` | int，默认 `2` |
| `attack_cursor` | `scripted` | 光标名 |
| `attack_id` | 攻击块 | 字符串 |
| `attacks` | `arena_params` | 攻击块名列表，逗号分隔 |
| `attenuation` | `camshaker` | float，默认 `0.0`，无钳制 |
| `autofight` | `arena_params` | int，默认 `0` |
| `base_attack` | 攻击块 | bool |
| `bboxanim` | `main` | bool，默认 `0` |
| `bboxtop` | `attachments` 通用 | bool，标志位 9 |
| `boss_attack_cell` | `scripts` | Lua 函数名 |
| `cam` | `@` 事件值 | 无参数 |
| `cell_attack_boss` | `scripts` | Lua 函数名 |
| `choose_target` | `scripts` | Lua 函数名 |
| `class` | `main` | 枚举，17 项 |
| `clip` | 动画值后缀 | 字符串，32 字节缓冲 |
| `color` | `@` 事件值 | `color/COLOUR/B` |
| `compass` | `attachments` 通用 | bool，标志位 5 |
| `conditions` | 攻击块 | 块，子键 `race`/`level`/`unit` |
| `coord` | `attachments` | 4 或 7 个浮点 |
| `cost` | `arena_params` | int，默认 `1` |
| `cullcat` | `main` | float，`<=0` 钳到 `0` |
| `cure` | `respawn` | bool |
| `cursor` | `main` | 字符串 |
| `custom_params` | 攻击块 | 块，仅收集子键名 |
| `damage` | 攻击块 | 块，`TYPE=A,B` |
| `daytime` | `arena_bonuses` | int |
| `deadonly` | 攻击块 | bool，默认 `0` |
| `defense` | `arena_params` | int，默认 `2` |
| `defenseup` | `arena_params` | int，默认 `20` |
| `device` | 攻击块 | 字符串 |
| `disabled` | 攻击块 | bool，继承 `require_skill` |
| `dismove` | `arena_params` | int，默认 `0` |
| `distance` | 攻击块 | float，`0` 改为 `1` |
| `dontusenearenemy` | 攻击块 | bool，默认 `0` |
| `each_turn_script` | `arena_params` | 字符串 |
| `endmove` | 攻击块 | bool，默认 `1` |
| `envelope` | `camshaker` | 字符串 |
| `fadetime` | `sound` | float，默认 `0.0`，无钳制 |
| `features` | `arena_params` | 特性列表，逗号分隔 |
| `features` | 攻击块 | 特性集合，默认全局集 |
| `features_hints` | `arena_params` | UTF-16 字符串 |
| `features_label` | `arena_params` | UTF-16 字符串 |
| `file` | `particle` | `.ptb` 文件名 |
| `file` | `mesh` | `.bma` / `.bms` 文件名 |
| `file` | `sound` | 音频文件名 |
| `fixavcells` | `throw` / `moveattack` | bool |
| `fixpath` | `throw` / `moveattack` | bool |
| `frame` | `attachments` 子对象 | `A/B`，`B` 默认 `10000.0` |
| `framekey` | `throw` / `respawn` | 帧键名 |
| `fr` | 动画值后缀 | 两个浮点，默认 `25.0:50.0` |
| `friendly_fire` | `throw` | bool |
| `group` | 攻击块 | bool，缺省时置位 |
| `hitback` | `arena_params` | int，2 位，`0..3` |
| `hitbackprotect` | `arena_params` | bool，默认 `0` |
| `hint` | 攻击块 | UTF-16 字符串 |
| `hint_config` | 攻击块 | UTF-16 字符串 |
| `hint_gen_script` | 攻击块 | 字符串 |
| `hinthead` | 攻击块 | UTF-16 字符串 |
| `hitpoint` | `arena_params` | int，默认 `10` |
| `hitpointbar` | `arena_params` | int，标志位 10 |
| `idle` | `scripts` | Lua 函数名 |
| `iina` | `attachments` 通用 | bool，标志位 11 |
| `infobox` | `main` | 对象 |
| `infohint` | 攻击块 | UTF-16 字符串 |
| `initiative` | `arena_params` | int，默认 `3` |
| `isboss` | `main` | bool，默认 `0` |
| `key` | `omni` | 恰好 4 个分量 |
| `key` | `light_alterator` | 恰好 13 个浮点 |
| `knockout` | `arena_params` | int，8 位，`0..255` |
| `krit` | `arena_params` | int，默认 `0` |
| `leadership` | `arena_params` | int，默认 `0` |
| `level` | `arena_params` | int，默认 `1` |
| `level` | `spell` | int |
| `lightland` | `omni` | 字符串 |
| `log_image` | 攻击块 | UTF-16 字符串 |
| `log_label` | 攻击块 | UTF-16 字符串 |
| `logbits` | `arena_bonuses` | 字符串，转位掩码 |
| `logic_state` | `attachments` 子对象 | int，`0..6` |
| `loststack` | `arena_params` | int，默认 `0` |
| `m` | 动画值后缀 | int，默认 `0` |
| `maoptions` | `moveattack` | 列表 |
| `meshemission` | `particle` | 字符串 |
| `mindist` | `throw` | 数值 |
| `minimap_pic_size` | `main` | 字符串 |
| `minimap_pic_type` | `main` | 字符串 |
| `mo` | 动画值前缀 | 无参数 |
| `model` | `main` | 标量或块 |
| `morale` | `arena_params` | 字符串 |
| `movetype` | `arena_params` | int，3 位，`0..7` |
| `moves` | 攻击块 | float，`0` 改为 `-100.0` |
| `mustdieforwin` | `main` | bool，默认 `0` |
| `nfeatures` | 攻击块 | 特性集合，默认全局集 |
| `no_hint` | 攻击块 | bool，默认 `0` |
| `nodimming` | `main` | 多态布尔 |
| `nonextifenemy` | 攻击块 | bool，默认 `0` |
| `nopscale` | `attachments` 通用 | bool，标志位 10 |
| `norndframe` | `main` | bool，未置位 |
| `ooc` | `arena_params` | bool，默认 `100` |
| `options` | `moveattack` | 列表 |
| `pawn_change_attack` | `scripts` | Lua 函数名 |
| `penalty` | `scripted` / `throw` | 数值 |
| `picture` | 攻击块 | 字符串 |
| `picture_small` | 攻击块 | 字符串 |
| `pl_aftermove` | `scripts` | Lua 函数名 |
| `pl_bonus` | `scripts` | Lua 函数名 |
| `pl_can_trap` | `scripts` | Lua 函数名 |
| `pl_hitback` | `scripts` | Lua 函数名 |
| `pl_onspawn` | `scripts` | Lua 函数名 |
| `pl_trap` | `scripts` | Lua 函数名 |
| `posthitmaster` | `arena_params` | 列表，逗号分隔 |
| `posthitslave` | `arena_params` | 列表，逗号分隔 |
| `r` | 动画值后缀 | 两个 int，默认 `0:-1` |
| `race` | `arena_params` | 枚举，默认 `0xFF` |
| `race` | `conditions` | 条件 |
| `rareshop` | `arena_params` | bool，标志位 24 |
| `realdeath` | `arena_params` | bool，标志位 3 |
| `receiver` | `main` | 字符串 |
| `reload` | 攻击块 | int，默认 `0` |
| `rephits` | `respawn` | int，默认 `100` |
| `require_skill` | 攻击块 | 字符串 |
| `resistances` | `arena_params` | 块 |
| `restart` | `attachments` 通用 | bool，标志位 4 |
| `run_speed` | `main` | float |
| `rush_dmg_inc` | `moveattack` | 数值 |
| `scale` | `@` 事件值 | `scale/A/B` |
| `scenario` | `scripts` | Lua 函数名 |
| `script` | `@` 事件值 | `script/NAME` |
| `script_attack` | `scripted` | Lua 函数名 |
| `script_calccells` | `scripted` / `spirit` 攻击块 | Lua 函数名 |
| `script_filter` | `scripted` | Lua 函数名 |
| `script_highlight` | 攻击块 | 字符串 |
| `selfdestruct` | `main` | bool，默认 `0` |
| `showdmg` | 攻击块 | bool，默认 `0` |
| `skipmove` | `arena_params` | int，默认 `0` |
| `sloping_h` | `main` | 多态布尔 |
| `sloping_v` | `main` | 多态布尔 |
| `slot` | `attachments` `0{}` | int，`0..8`，默认 `0` |
| `spawnscale` | `main` | float |
| `speed` | `arena_params` | int，默认 `2` |
| `speed` | `moveattack` | 数值，默认 `0` |
| `spell` | `spell` | 法术名 |
| `startspell` | `arena_params` | 字符串 |
| `subturn_modificators` | `scripts` | Lua 函数名 |
| `surface` | `attachments` 子对象 | int，`0..255` |
| `t` | 动画值前缀 | 三元组链 |
| `tag` | `dummy` | 字符串 |
| `takedmg` | `arena_params` | bool，默认 `1`，标志位 5 |
| `think` | `scripts` | Lua 函数名 |
| `thrower` | `arena_params` | bool，继承 |
| `time` | `attachments` 子对象 | `A/B`，均为 `0..24` |
| `totradius` | `arena_params` | int，4 位，`0..15` |
| `tottype` | `arena_params` | int，4 位，`0..15` |
| `trans` | `attachments` 子对象 | 4 或 7 个浮点 |
| `transformto` | `arena_params` | 字符串 |
| `turn_speed` | `main` | float |
| `twofold` | 动画值后缀 | 无参数 |
| `usefly` | `moveattack` | int，默认 `-1` |
| `walk_speed` | `main` | float |
| `warning` | 攻击块 | UTF-16 字符串，默认 `sw_default` |

位域键的取值范围：

| 键 | 位数 | 范围 |
|---|---:|---|
| `knockout` | 8 | `0 … 255` |
| `movetype` | 3 | `0 … 7` |
| `totradius` | 4 | `0 … 15` |
| `tottype` | 4 | `0 … 15` |
| `hitback` | 2 | `0 … 3` |
| `rareshop` / `arenaonly` / `realdeath` / `immove` / `takedmg` / `hitpointbar` | 1 | `0` / `1` |

同一个标志字内的键按位或写入，可以同时存在；写入前先确认要写的位没有被同一个标志字里的另一个键共用。标志字 A 与标志字 B 是两个字，位号重复不代表冲突。

---

## 附录：值文法速查

各键的值可以归入有限的几种文法。写入前先确定键属于哪一种，再套用对应的规则。

### 动画值

```
animation_value :=
      PATH { '/fr:' FLOAT ':' FLOAT }
           { '/r:' INT ':' INT }
           { '/m:' INT }
           { '/clip:' NAME }
           { '/twofold' }
    | '/mo' { '/r:' INT ':' INT } { '/m:' INT } { '/clip:' NAME }
    | '/t:' INT ':' INT ':' ANIM { ':' INT ':' INT ':' ANIM }
    | '/fwd:' FLOAT ':' ANIM { ':' FLOAT ':' ANIM }
```

| 产生式 | 约束 |
|---|---|
| `PATH` | 剪辑文件名；为空时必须有 `/mo`、`/t:` 或 `/fwd:` 前缀。 |
| `fr:` 两个 FLOAT | 省略即 25.0 / 50.0；允许负值。 |
| `r:` 两个 INT | 省略即 0 / -1；`-1` 表示到末尾。 |
| `m:` 一个 INT | 省略即 0。 |
| `clip:` | 最长 31 字节有效，超出截断。 |
| `twofold` | 无参数；必须放在后缀位置。 |
| `t:` | 三元组重复；不足一组的部分丢弃。 |
| `fwd:` | 二元组重复；权重归一化。 |

### 事件值

```
event_entry := FLOAT [ '?' TEXT ] '=' event_value
event_value :=
      ''
    | 'cam'
    | 'alpha/' FLOAT '/' FLOAT
    | 'scale/' FLOAT '/' FLOAT
    | 'color/' NAME '/' FLOAT
    | 'script/' NAME
```

- `FLOAT` 是触发帧，必须落在 `0 … N-1`。
- `TEXT` 是自由标签，可省略。
- 事件值的参数最多读到第三个 token。

### 变换值

```
transform_7 := FLOAT '/' FLOAT '/' FLOAT '/' FLOAT '/' FLOAT '/' FLOAT '/' FLOAT
transform_4 := FLOAT '/' FLOAT '/' FLOAT '/' FLOAT
```

| 形式 | 字段顺序 |
|---|---|
| 7 分量 | `posX / posY / posZ / pitch / yaw / roll / scale` |
| 4 分量 | `pitch / yaw / roll / scale` |

其他分量数一律丢弃。

### 范围值

```
range_2 := NUMBER '/' NUMBER
key_4   := NUMBER '/' NUMBER '/' NUMBER '/' NUMBER
key_13  := NUMBER '/' NUMBER … （共 13 个）
```

| 键 | 产生式 | 缺省行为 |
|---|---|---|
| `time` | `range_2` | 段数不符 → `0 / 24` |
| `frame` | `range_2` | 缺第二段 → `10000.0` |
| `omni.key` | `key_4` | 分量数不符 → 不解析 |
| `light_alterator.key` | `key_13` | 分量数不符 → 不解析 |

### 列表与百分比

```
list       := item { ',' item }
percentage := NUMBER '%'
```

| 键 | 元素含义 |
|---|---|
| `attacks` | 攻击块名 |
| `features` | 特性名 |
| `posthitmaster` / `posthitslave` | 效果名 |
| `damage{TYPE}` | 两个整数，逗号分隔 |
| `arena_bonuses` 数值 | 整数或百分比 |

### 布尔

```
bool_true  := '1' | 'true' | 'on' | 'enable' | 'yes'
bool_false := '0' | 'false' | 'off' | 'disable' | 'no' | <其它任意值>
```

比较区分大小写。

---

## 附录：写入检查清单

生成或修改 `.atom` 后，按此表逐项检查。表中每一项都对应一种静默失败：不检查也不会报错，只会在游戏里表现异常。

| # | 检查项 | 通过标准 |
|---:|---|---|
| 1 | 花括号平衡 | 每个 `{` 都有对应的 `}`；顶层块数量与预期一致。 |
| 2 | 分隔符 | 全文没有分号；语句以换行结束。 |
| 3 | 注释 | 只用 `//`；被注释掉的块连同其花括号一起注释。 |
| 4 | 引号 | 值不带引号。 |
| 5 | 键的层级 | 每个键都在读取方所读块的直接子层。 |
| 6 | 动画键 | 每个 `@` 块都有同名动画键；每个 `/t:`、`/fwd:` 子动画名都存在。 |
| 7 | 触发帧 | 每个 `@` 条目的帧号都在 `0 … N-1` 内。 |
| 8 | `fr:` | 只写速度，不写帧号；两个值都是浮点。 |
| 9 | `twofold` | 位于后缀位置，不作为第二个 token。 |
| 10 | `model{}` | 编号从 0 开始连续。 |
| 11 | `/m:N` | 变体号在 `model{}` 的范围内。 |
| 12 | `class` | 在 17 项单位注册表内。 |
| 13 | 攻击 `class` | 在 5 项攻击注册表内。 |
| 14 | `attacks=` | 每个 token 都有对应的攻击块。 |
| 15 | `damage{}` | 伤害类型名在五种有效类型内；两半都是整数。 |
| 16 | `arena_bonuses{}` | 编号从 1 开始连续，无空号。 |
| 17 | 百分比 | `%` 是最后一个字符。 |
| 18 | 布尔 | 只使用小写字面量。 |
| 19 | `trans` / `coord` | 分量数为 4 或 7。 |
| 20 | `time` | 恰好两段，且都在 `0 … 24`。 |
| 21 | `frame` | 最多两段；需要到末帧时省略第二段。 |
| 22 | `key` | `omni` 为 4 个分量，`light_alterator` 为 13 个。 |
| 23 | `slot` | 在 `0 … 8`；换模型后重新核对。 |
| 24 | `prefetch` | 每条值都是字面量 `file`；文件名与引用一致。 |
| 25 | `scripts` | 每个值都是可解析的 Lua 全局函数名。 |
| 26 | `warning` | 要么是存在的 `.lng` 标签，要么是空值（抑制）。 |
| 27 | 字符串编码 | UTF-16 键保持 UTF-16，ANSI 键保持 ANSI。 |
| 28 | 重复 | 没有重复的顶层块、重复的 `@` 块或重复的键。 |

检查顺序建议：先结构（1–6），再动画与事件（7–11），再战斗数据（12–18），最后挂点与资源（19–28）。结构错误会让后面的检查全部失去意义。
