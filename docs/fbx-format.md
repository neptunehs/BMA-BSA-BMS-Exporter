# FBX（.fbx）

> 三维交换格式：把模型、骨骼、蒙皮、材质与动画装进同一棵节点树，用于在 DCC 工具与游戏资产之间传递数据。

## 概述

- **用途**：存放场景图（`Model`）、网格（`Geometry`）、材质与贴图引用、蒙皮（`Deformer` / `SubDeformer`）、绑定姿势（`Pose`）与动画曲线。
- **适用**：King's Bounty: Crossworlds 的资产导入链路读取二进制 FBX v7.4（32 位节点记录），另有 `; FBX` 开头的 ASCII 变体。
- **字节序**：由文件头第 `0x16` 字节声明，`0x00` 为小端、`0x01` 为大端。实际文件几乎全为小端。
- **相关格式**：网格输出为 BMA / BMS，动画输出为 BSA。

---

## 文件头（27 字节）

```
Offset  Size  Content
──────────────────────────────────────────────────────────
0x00    21    Magic: "Kaydara FBX Binary  \x00"
              （20 个字符 + 2 个尾随空格 + NUL）
0x15    1     保留字节，固定 0x1A
0x16    1     字节序：0x00 = 小端，0x01 = 大端
0x17    4     version u32：7400 = v7.4，7500 = v7.5
```

- 常见版本号：`7300`（v7.3）、`7400`（v7.4）、`7500`（v7.5）；`6100`–`7700` 之间的取值都存在。
- 文件头之后紧跟**根节点记录**：名称为空、属性个数为 0，整个文件的内容都是它的子节点。二进制 FBX 显式写出根节点，不依赖隐式约定。

---

## 节点记录

节点记录自描述长度，子节点在属性之后递归存放；记录宽度由文件版本决定。

### 32 位（v7.4 及更早）

```
+0x00   4     u32     EndOffset        本节点结束处的绝对文件偏移
+0x04   4     u32     NumProperties    属性个数（不含子节点）
+0x08   4     u32     PropertyListLen  全部属性的序列化字节数
+0x0C   1     u8      NameLen          节点名长度
+0x0D   N     char[]  Name             不含 NUL 终止符
+0x0D+N ?     ?       Properties       NumProperties 条属性记录
+0x??   ?     Node[]  NestedList       子节点，递归
+0x??   13    u8[13]  NULL record      13 个零字节（4+4+4+1）
```

`EndOffset` 是相对文件起点的绝对偏移，不是长度。判断节点是否有子节点：属性结束位置与 `EndOffset - 13` 之间是否还有字节。13 字节的 NULL record 是节点终止标记，每个节点末尾必须写一份。

### 64 位（v7.5 及以后）

文件版本 ≥ `7500` 时，节点头的计数字段扩为 64 位：

```
+0x00   8     u64     EndOffset
+0x08   8     u64     NumProperties
+0x10   8     u64     PropertyListLen
+0x18   1     u8      NameLen
+0x19   N     char[]  Name
```

NULL record 相应变为 `8+8+8+1 = 25` 个零字节。版本与节点头宽度必须匹配：用 v7.4 的 32 位头写 v7.5 文件（或反之）会让读取端从第一个节点起就错位。

### 读取流程

```
while offset < EndOffset:
    read EndOffset, NumProperties, PropertyListLen, NameLen, Name
    read NumProperties properties
    if bytes_left(offset, EndOffset - 13):
        recurse child node
```

### 文件尾

根节点的 `EndOffset` 即节点树结束位置；其后字节不属于节点树，读取端截断处理。

---

## 属性记录

每条属性以 1 字节类型码开头，后接该类型的定长或变长数据。属性按 `NumProperties` 顺序紧邻存放，无对齐填充。

### 标量类型

| Code | 类型 | 字节数 |
|------|------|--------|
| `Y` | s16 | 2 |
| `C` | bool | 1（`0` / `1`，取最低位） |
| `I` | s32 | 4 |
| `F` | f32 | 4 |
| `D` | f64 | 8 |
| `L` | s64 | 8 |

所有标量按文件头声明的字节序存放。

### 数组类型

| Code | 元素 | 数据区字节数 |
|------|------|--------------|
| `f` | f32 | `12 + N × 4` |
| `d` | f64 | `12 + N × 8` |
| `l` | s64 | `12 + N × 8` |
| `i` | s32 | `12 + N × 4` |
| `b` | bool | `12 + N × 1` |

数组头固定 12 B：

```
+0x00   4     u32     ArrayLength
+0x04   4     u32     Encoding        0 = 原始，1 = deflate
+0x08   4     u32     CompressedLen   内容区的实际字节数
+0x0C   ?     ?       Contents
```

- `Encoding = 0`：`Contents` 为 `ArrayLength × 元素大小` 字节的原始数据。
- `Encoding = 1`：`Contents` 为 zlib/deflate 压缩流，解压后恰为 `ArrayLength × 元素大小` 字节；`CompressedLen` 是压缩流长度，不是解压后长度。
- 其它 `Encoding` 取值未出现在公开文件中；读取端遇到未知值应报错，不要按原始数据解释。

### 字符串与原始数据

| Code | 类型 | 布局 |
|------|------|------|
| `S` | string | `[len:u32][data:len B]`，不含 NUL 终止符 |
| `R` | raw | `[len:u32][data:len B]` |

`S` 的字节内容允许包含 `\0`，长度必须按 `len` 判断，不能按 C 字符串截断。

---

## 场景图

根节点下的标准子节点：

```
RootNode（匿名）
├── FBXHeaderExtension    生成器、版本、场景信息
├── GlobalSettings        UpAxis、FrontAxis、单位比例
├── Documents             文档元数据
├── Definitions           对象类型模板
├── Objects               全部数据：模型、几何、材质等
├── Connections           对象之间的引用关系
└── Takes                 旧式动画容器，已弃用
```

`Objects` 下每个对象的第一条属性是 `(UID, Name, Class)` 三元组；UID 在文件内唯一，`0` 保留不使用。

| Class | 作用 |
|-------|------|
| `Model` | 场景节点（变换），子类型 `"Null"` / `"Mesh"` / `"LimbNode"` |
| `Geometry` | 网格数据：顶点、多边形索引、法线、UV |
| `Material` | 表面外观（着色器参数） |
| `Texture` | 图像路径或内嵌数据 |
| `Deformer` | 蒙皮控制器，把 Skin 与 Cluster 关联 |
| `SubDeformer` | 单骨骼的簇：索引、权重、绑定矩阵 |
| `AnimationStack` | 动画顶层容器 |
| `AnimationLayer` | 堆栈内的一层 |
| `AnimationCurveNode` | 连接属性与曲线的中间节点 |
| `AnimationCurve` | 关键帧数据（时间 × 值） |
| `Pose` | 绑定姿势：绑定时刻的世界矩阵 |

---

## 连接

对象之间的关系全部写在 `Connections` 节点的子节点里：

```
C: "OO", parent_uid, child_uid       父 → 子
C: "OP", src_uid, dst_uid, "prop"    属性连接
```

- `OO`：第一个 UID 是父，第二个是子，方向为 parent → child。
- `OP`：`src` 驱动 `dst` 的具名属性，例如曲线连到 CurveNode 的 `"d|X"`。

蒙皮使用三段 `OO` 连接：

```
C: "OO"  bone_model_uid, cluster_uid   骨骼驱动簇
C: "OO"  cluster_uid, skin_uid         簇属于蒙皮
C: "OO"  skin_uid, geometry_uid        蒙皮作用于几何
```

`Deformer` 必须挂在 `Objects` 下，通过上述连接指向几何；把它嵌进 `Geometry` 子节点会让多数读取端看不到蒙皮。

---

## 关键对象

以下对象承载实际数据；属性写在 `Properties70` 内，大块数组作为同名节点的数组属性存放。

### Model（变换节点）

```
Model: uid, "BoneName", "LimbNode" {
    Properties70: {
        P: "Lcl Translation", "Vector3D", "A", "", x, y, z
        P: "Lcl Rotation",    "Vector3D", "A", "", rx, ry, rz
        P: "Lcl Scaling",     "Vector3D", "A", "", sx, sy, sz
        P: "RotationOrder",   "enum", "", "", 0
        P: "InheritType",     "enum", "", "", 1
        P: "DefaultAttributeIndex", "int", "", "", 0
    }
}
```

`Properties70` 内每条 `P` 的格式为 `P: "name", "type", "label", "flags", value…`，后面按类型跟值。旋转顺序 `0 = XYZ`、`1 = YZX`、`2 = ZXY`；欧拉角以**度**为单位。

### Geometry（网格）

```
Geometry: uid, "MeshName", "Mesh" {
    Vertices:         [f32 × 3 × vertex_count]   顶点坐标平铺
    PolygonVertexIndex: [s32 × corner_count]     多边形角点索引

    LayerElementNormal: {
        Normals: [f32 × 3 × count]
        NormalsIndex: [s32 × count]
        MappingInformationType: "ByPolygonVertex"
        ReferenceInformationType: "IndexToDirect"
    }
    LayerElementUV:     { UV: [f32 × 2 × count], UVIndex: [s32 × count] }
    LayerElementMaterial: { Materials: [s32 × polygon_count] }
    LayerElementSmoothing: { Smoothing: [s32 × count] }
}
```

多边形编码：`PolygonVertexIndex` 存每个角点的顶点下标；一个多边形的**最后一个**角点下标取负值，表示多边形结束，真实下标为 `-n - 1`。三角形即 `i0, i1, ~i2`。多套 UV 与材质层通过多个 `LayerElementUV` / `LayerElementMaterial` 节点表达。

### Deformer / SubDeformer（蒙皮）

```
Deformer: uid, "Skin", "Deformer" {
    Properties70: { P: "Link_DeformAcuracy", "double", "", "", 50.0 }
}

SubDeformer: uid, "BoneName", "Cluster" {
    Properties70: {
        P: "Indexes",   "int",    "", "", count
        P: "Weights",   "double", "", "", count
        P: "Transform", "Matrix", "", "", 16 doubles
        P: "TransformLink", "Matrix", "", "", 16 doubles
    }
    Indexes: [s32 × count]
    Weights: [f64 × count]
    Transform:     [f64 × 16]   绑定时刻的网格世界矩阵
    TransformLink: [f64 × 16]   绑定时刻的骨骼世界矩阵
}
```

两个矩阵都是 4×4，按 16 个 double 平铺存放，**行主序**。标准绑定公式：

```
global_bind_pose_inverse = TransformLink⁻¹ × Transform
```

`Transform` 为单位矩阵时退化为 `TransformLink⁻¹`，即骨骼绑定世界矩阵的逆。绑定矩阵与动画必须来自同一坐标系。

### 动画

```
AnimationStack: uid, "AnimName", "" {
    Properties70: { P: "LocalTimeSpan", "TimeSpan", "", "", start_ktime, end_ktime }
}
AnimationLayer: uid, "BaseLayer", "" { }
AnimationCurveNode: uid, "NodeName", "" {
    Properties70: { P: "d|X", "Number", "", "", value … }
}
AnimationCurve: uid, "", "" {
    Properties70: { P: "Default", "float", "", "", 0.0 }
    KeyTime:         [s64 × count]
    KeyValueFloat:   [f32 × count]
    KeyAttrFlags:    [s32 × count]
    KeyAttrDataFloat:[f32 × count]
    KeyAttrRefCount: [s32 × count]
}
```

FBX 的时间基为 **46,186,158,000 KTime / 秒**（`FBXSDK_TIME_ONE_SECOND`）：

```
frame_time = 46186158000 / frame_rate
ktime      = frame_index × frame_time

30 fps → 1,539,538,600
60 fps → 769,769,300
24 fps → 1,924,423,250
```

`KeyValueFloat` 的元素类型是 **f32**。写成 `d`（f64）数组会让数据区长度翻倍，读取端按 `count × 4` 消费，从此错位。

### Pose（绑定姿势）

```
Pose: uid, "BindPose", "Pose" {
    Type: "BindPose"
    Version: 2
    NbPoseNodes: count
    PoseNode: { Node: bone_uid,     Matrix: [f64 × 16] }
    PoseNode: { Node: geometry_uid, Matrix: [f64 × 16] }
}
```

`PoseNode.Matrix` 是 16 个 double 的行主序 4×4 矩阵，存绑定时刻**世界空间**变换。骨骼与网格都要有对应节点；只写骨骼不写网格时，导入端会拿不到网格的绑定变换。

---

## 坐标系统

FBX 默认坐标系由 `GlobalSettings` 声明：

| 属性 | 默认值 | 说明 |
|------|--------|------|
| `UpAxis` | Y | 可配置 |
| `FrontAxis` | Z | +Z 为前方（Maya 约定），不是 OpenGL 相机约定 |
| `CoordAxis` | X | 右 |
| `Handedness` | 右手系 | 可配置 |

旋转默认为欧拉 XYZ，单位为度。

**本项目约定**：输出 v7.4（32 位节点记录）、Y 轴向上、`GlobalSettings` 声明与几何数据一致。朝向对齐只对顶点位置施加 Ry(180)（`x → -x`、`z → -z`）；绑定矩阵与动画数据不做旋转——两者必须在同一坐标系中，否则蒙皮结果会整体偏移。

---

## 常见错误

| 错误 | 后果 |
|------|------|
| 版本号与节点头宽度不匹配（v7.5 配 32 位头） | 读取端从第一个节点起错位 |
| 缺少 NULL record 终止符 | 子节点递归无法结束 |
| 数值类型写错（`D` 与 `F`、`d` 与 `f`） | 数据区长度翻倍，后续属性全部错位 |
| `Transform` 与 `TransformLink` 互换或写成同一矩阵 | 骨骼偏移取逆或退化为单位矩阵，蒙皮错乱 |
| `RotationOrder` 非 XYZ 而按 XYZ 解读 | 欧拉角分解结果不一致 |
| 缺少 `Pose` 或缺少网格的 `PoseNode` | 导入端回退到错误绑定姿势 |
| 两个对象共用同一 UID | 对象查找结果不确定 |
| `Deformer` 嵌在 `Geometry` 下 | 蒙皮不可见，模型按静态网格导入 |
| `PolygonVertexIndex` 末位未取负 | 多边形边界丢失，索引被当成顶点下标 |

---

## 参考资料

- [Blender Foundation: FBX binary file format specification](https://code.blender.org/2013/08/fbx-binary-file-format-specification/)
- [ufbx — C 语言 FBX 加载器](https://github.com/ufbx/ufbx)
- [OpenFBX — C++ FBX 导入器](https://github.com/nem0/OpenFBX)
- [Autodesk FBX SDK 文档](https://help.autodesk.com/view/FBX/2020/ENU/)
