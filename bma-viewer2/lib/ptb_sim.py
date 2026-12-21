#!/usr/bin/env python3
"""ptb_sim.py - KB .ptb 粒子效果的离线定步长模拟（唯一实现）。

引擎语义逐条依据 the specification
  系统 tick   editor engine-routine  (L2677560-2677639)  == kb engine-routine
  出生        editor engine-routine  (L2677354-2677557)  == kb engine-routine
  逐粒子 tick editor engine-routine  (L2675988-2676266)  == kb engine-routine
  步长        dbl_1074118 = 0.01 (VA 0x1074118 -> .data 0xc72f18) => 100 Hz
  逐 id 公式  the specification §11.1/§11.3

设计约束（spec §4）：
  * 确定性：同 (effect, seed) => 逐位相同的帧序列
  * 随机数 = MSVC rand()（state*214013+2531011, (state>>16)&0x7FFF），按 rand()/32767.0 归一化
  * 内部字段按引擎单位存（size 单位 1/512、rot 单位 pi/32768、age/maxage 单位 tick）
  * 不实现/不确定的 id 不猜：登记在 UNSUPPORTED / APPROX，供界面显示

用法：
    python tools/ps_viewer/ptb_sim.py <file.ptb> --frames 300 --dump json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
import ptb_io  # noqa: E402

TICK = 0.01                 # s, dbl_1074118
TICK_HZ = 100
SPAWN_LIMIT_GUARD = 4096    # 单个 effect 的硬保护（emissionlimit=0 时当"不限"）
CHILD_DEPTH_GUARD = 8       # 子效果 spawn 递归深度上限（引擎靠池上限兜底，这里防爆栈）


def _note(owner, attr, text):
    """Add a runtime diagnostic note (deduped set) without failing when absent."""
    acc = getattr(owner, attr, None)
    if acc is None:
        acc = set()
        setattr(owner, attr, acc)
    acc.add(text)

# ---------------------------------------------------------------- 随机数

class MsvcRand:
    """MSVC CRT rand()：引擎侧写的是 (double)rand() / 32767.0（§11.1 惯用法 A）。"""

    __slots__ = ("state",)

    def __init__(self, seed=1):
        self.state = (seed & 0xFFFFFFFF) or 1

    def next(self):
        self.state = (self.state * 214013 + 2531011) & 0xFFFFFFFF
        return (self.state >> 16) & 0x7FFF

    def unit(self):
        return self.next() / 32767.0

    def sym(self, half):
        """[-half, +half]：v = -h + (h - -h) * unit()"""
        return -half + (half + half) * self.unit()

    def in_range(self, lo, hi):
        """[lo, hi]：engine-routine 形状（emission_radius 用）"""
        return lo + (hi - lo) * self.unit()

    def percent(self, n):
        """rand() % n（0x11 / 0x2C / 0x2E 用）"""
        return self.next() % n if n > 0 else 0


# ---------------------------------------------------------------- 几何小工具

def _vlen(x, y, z):
    return math.sqrt(x * x + y * y + z * z)


def _rand_in_ball(rng, r):
    """球内均匀（拒绝采样，§11.1 惯用法 C：`do{...}while(v8 > v9)`，v9 = r*r）。

    **抽数顺序按引擎**：`engine-routine`（L3822-3844）里 `v8`=第 1 个 rand→**y**、
    `v7`=第 2 个→**z**、`v6`=第 3 个→**x**，返回 `(v6,v8,v7,1)`。
    顺序错了瞬时值就不同（v2 逐字节对不齐）。
    """
    if r <= 0.0:
        return 0.0, 0.0, 0.0
    rr = r * r
    while True:
        y = rng.sym(r)
        z = rng.sym(r)
        x = rng.sym(r)
        if x * x + y * y + z * z <= rr:
            return x, y, z


def _rand_in_disk(rng, r):
    """XZ 圆盘内均匀，y 不变（`engine-routine` L3867-3895）。

    引擎顺序：第 1 个 rand→**z**（`v7`，返回 `*(this+1)`），第 2 个→**x**（`v10`，返回 `*this`）。
    """
    if r <= 0.0:
        return 0.0, 0.0
    rr = r * r
    while True:
        z = rng.sym(r)
        x = rng.sym(r)
        if x * x + z * z <= rr:
            return x, z


def _box_offsets(rng, hx, hy, hz):
    """盒内均匀偏移，抽数顺序按引擎：**z, y, x**（`engine-routine` L3780-3817）。"""
    dz = rng.sym(hz)
    dy = rng.sym(hy)
    dx = rng.sym(hx)
    return dx, dy, dz


def _i16(v):
    """引擎里尺寸/旋转/年龄这些字段是 int16（u16 写、int16 读）→ 按 int16 回绕。

    证据：`engine-routine` L2814109 `*(_WORD *)(a1 + 28) = (int)(v * 512.0);`
    """
    iv = int(v)
    return float(((iv + 32768) & 0xFFFF) - 32768)


# ---------------------------------------------------------------- 粒子记录

class Particle:
    """引擎 64B 记录的 Python 映射（§11.2）。浮点字段按引擎单位存。"""

    __slots__ = ("px", "py", "pz", "vx", "vy", "vz",
                 "age", "maxage", "size", "size2", "rot",
                 "r", "g", "b", "a", "frame", "flags", "anim_rand", "jit_seed", "jit_off",
                 "prev", "next")   # 0x13 chain 的池内邻居（引擎 +48 / +50）

    def __init__(self):
        self.px = self.py = self.pz = 0.0
        self.vx = self.vy = self.vz = 0.0
        self.age = 0
        self.maxage = 60          # engine-routine/suB_883AF0: +14 = 60
        self.size = 512.0         # 1.0 世界单位（单位 1/512）
        self.size2 = 512.0
        self.rot = 0.0            # 单位 pi/32768
        self.r = self.g = self.b = self.a = 1.0
        self.frame = 0
        self.flags = 1            # bit0 alive
        # 网格动画的**定格帧**（`engine-routine`：出生时克隆 anim 实例并 `seek(rand()*帧数)`，
        # 之后引擎**从不推进**这条路径上的动画 —— 见 spec bsa-format.md
        # 「.ptb type-5 根本没有 dt」。存 [0,1) 的随机数，渲染时再乘帧数）
        self.anim_rand = 0.0
        # type 2 抖动：引擎每次绘制都用**粒子地址**重播种 LCG，所以偏移每帧相同。
        # 地址离线拿不到，用发号器给的稳定序号代替（见 Sim.__init__）。
        self.jit_seed = 0
        self.jit_off = None       # 已算好的 (±jitter x/y/z)，懒计算后缓存
        self.prev = None          # 分配顺序上的前一个粒子（引擎 +48，无则哨兵 0x4001）
        self.next = None          # 后一个（引擎 +50）

    @property
    def alive(self):
        return self.flags & 1

    def kill(self):
        self.flags &= ~1

    def snapshot(self):
        return {
            "pos": [self.px, self.py, self.pz],
            "vel": [self.vx, self.vy, self.vz],
            "size": self.size / 512.0,
            "size2": self.size2 / 512.0,
            "rot": self.rot * (math.pi / 32768.0),
            "rgba": [self.r, self.g, self.b, self.a],
            "age": self.age,
            "maxage": self.maxage,
            "frame": self.frame,
            "flags": self.flags,
        }


# ---------------------------------------------------------------- perlin（KB 同构）
#
# 引擎的噪声是 `engine-routine`（`08_update_impl.c` L2817729-7927，201 行 SIMD）：
#   * 输入先 `+4096` 再取整，整数格低 8 位当格坐标（避开负数取整方向问题）
#   * 置换表 `the field`（512 项 int，索引最大到 510）、
#     梯度表 `the field`（512 项 × 4 float，索引 = z 格 + 置换哈希）
#   * 淡入淡出是 **3t² − 2t³**（经典 Perlin，**不是** quintic）
#   * 梯度点积的组装顺序是 **(fx, fz, fy)** —— y 分数乘梯度 z 分量
#   * 三线性插值顺序 x → y → z，最后 **clamp 到 [−0.5, 0.5]**
#
# 两张表都是**运行时生成**的：它们的 VA（0x1B9B408 / 0x1B97BD0）落在 `.bss`，
# 而 `.data` 的 file-backed 部分只到 VA 0x1027000（PE 段表实测：.data raw 只有
# 0x30000 字节，vsz 是 0xE6BE20），所以 exe 文件里没有初值，抠不出来。
# 这里按同构生成一份**确定性替身**（置换 = 固定 LCG 洗牌、梯度 = 512 个单位向量），
# 保证结构/幅度/频率与引擎一致；同一条输入上的**取值**与引擎不同（不声称逐字节）。
# 要逐字节对齐必须运行期从进程里 dump 这两张表（记在 §2.10 与 v2 清单）。

_KB_SEED = 12345


def _kb_tables():
    """-> (perm[512], grad[512]=(gx,gy,gz))；见上面的说明，引擎表在 .bss。"""
    perm = list(range(256))
    s = _KB_SEED
    for i in range(255, 0, -1):
        s = (s * 1103515245 + 12345) & 0x7FFFFFFF
        j = s % (i + 1)
        perm[i], perm[j] = perm[j], perm[i]
    perm = perm + perm
    grad = []
    g = _KB_SEED ^ 0x5DEECE66
    for _ in range(512):
        vx = vy = vz = 0.0
        while vx * vx + vy * vy + vz * vz < 1e-6:      # 拒绝零向量
            g = (g * 1103515245 + 12345) & 0x7FFFFFFF
            vx = (g % 2001) / 1000.0 - 1.0
            g = (g * 1103515245 + 12345) & 0x7FFFFFFF
            vy = (g % 2001) / 1000.0 - 1.0
            g = (g * 1103515245 + 12345) & 0x7FFFFFFF
            vz = (g % 2001) / 1000.0 - 1.0
        n = math.sqrt(vx * vx + vy * vy + vz * vz)
        grad.append((vx / n, vy / n, vz / n))
    return perm, grad


_KB_PERM, _KB_GRAD = _kb_tables()
_KB_MASK = 255          # 格坐标掩码（引擎是 `(unsigned __int8)`）


def _fade(t):
    """引擎的淡入淡出：`3t² − 2t³`（`engine-routine`：`v54 = v60*v60*(3.0 - v60*2.0)`）。"""
    return t * t * (3.0 - 2.0 * t)


def _lerp(a, b, t):
    return a + (b - a) * t


def perlin(x, y, z):
    """KB `engine-routine` 同构，返回 **[-0.5, 0.5]**（引擎末尾 clamp 过）。"""
    px = x + 4096.0
    py = y + 4096.0
    pz = z + 4096.0
    xi = int(px)
    yi = int(py)
    zi = int(pz)
    fx = px - xi
    fy = py - yi
    fz = pz - zi
    xi &= _KB_MASK
    yi &= _KB_MASK
    zi &= _KB_MASK
    p = _KB_PERM
    g = _KB_GRAD

    def corner(cx, cy, cz):
        h = p[p[(xi + cx) & _KB_MASK] + ((yi + cy) & _KB_MASK)]
        gv = g[((zi + cz) & _KB_MASK) + h]
        # 引擎把分数组装成 (fx, fz, fy)：y 分数乘梯度 z 分量、z 分数乘梯度 y 分量
        return gv[0] * (fx - cx) + gv[1] * (fz - cz) + gv[2] * (fy - cy)

    sx = _fade(fx)
    sy = _fade(fy)
    sz = _fade(fz)
    v = _lerp(_lerp(_lerp(corner(0, 0, 0), corner(1, 0, 0), sx),
                    _lerp(corner(0, 1, 0), corner(1, 1, 0), sx), sy),
              _lerp(_lerp(corner(0, 0, 1), corner(1, 0, 1), sx),
                    _lerp(corner(0, 1, 1), corner(1, 1, 1), sx), sy), sz)
    return -0.5 if v < -0.5 else (0.5 if v > 0.5 else v)


# ---------------------------------------------------------------- id 覆盖表

#: spec §11.3 有证据、v1 实现（形状/颜色/大小三类全部在此）
SUPPORTED = {
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C,
    0x0D, 0x0E, 0x11, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1E,
    0x1C, 0x1D, 0x2F,                     # 子效果 spawn（2026-11-06，见 §2.9）
    0x22, 0x25,                           # interpolation / perlinvelocitynoise（§2.10）
    0x0F, 0x10,                           # 宿主网格发射 / 包围盒中心（§2.11，要 --host-mesh）
    0x21, 0x23, 0x24, 0x2C, 0x2D, 0x2E, 0x32, 0x33, 0x34,
}
#: 实现了但公式有已知嫌疑（spec §11.6-3 / 单位未定），界面要标
APPROX = {0x16}
#: 明确不实现（需要 mesh / 碰撞世界 / 子效果 / 未定参数）；数字是语料里用到该 id 的 effect 数
UNSUPPORTED = {
    0x1F: "everywhere 周期平铺（公式已知但未实现；语料 0）",
    0x20: "decaling（10 个参数语义未定，§11.6-1；语料 0）",
    0x26: "collision_bounce（需要碰撞世界）",
    0x27: "spawnoncollision",
    0x28: "spawncopyoncollision",
    0x29: "spawnbounceoncollision",
    0x2A: "killoncollision",
    0x2B: "meshattachemission（attach 槽 -> 骨骼矩阵×偏移，骨骼矩阵的轴/存储约定未能验证；语料 7）",
    0x30: "exitnode 子效果（需要 PEE 节点树，语料 0）",
    0x31: "meshattachdirectionemission（需要宿主 .bma；语料 0）",
}
UNSUPPORTED = {k: v for k, v in UNSUPPORTED.items() if k not in SUPPORTED}


def scan_ids(effect):
    """-> (实现, 近似, 未实现) 三组 id 集合（供界面/校验用）"""
    ok, approx, miss = set(), set(), set()
    for u in list(effect.upd_a) + list(effect.upd_b):
        t = u.type_id
        if t in SUPPORTED:
            (approx if t in APPROX else ok).add(t)
        else:
            miss.add(t)
    return ok, approx, miss


# ---------------------------------------------------------------- updater 实现
# 签名： (sim, eff_state, particle, a) -> None；a 是 float 参数列表（顺序 = §11.3）

def _upd_spawn_box(a, e, p, sim):
    cx, cy, cz, hx, hy, hz = a[0], a[1], a[2], a[3], a[4], a[5]
    dx, dy, dz = _box_offsets(sim.rng, hx, hy, hz)
    p.px += cx + dx
    p.py += cy + dy
    p.pz += cz + dz


def _upd_spawn_sphere(a, e, p, sim):
    radius = a[0] + sim.rng.sym(a[1])
    dx, dy, dz = _rand_in_ball(sim.rng, radius)
    p.px += dx
    p.py += dy
    p.pz += dz


def _upd_spawn_disk(a, e, p, sim):
    radius = a[0] + sim.rng.sym(a[1])
    dx, dz = _rand_in_disk(sim.rng, radius)
    p.px += dx
    p.pz += dz


def _upd_spawn_randomsize(a, e, p, sim):
    v = (a[0] + sim.rng.sym(a[1])) * 512.0
    p.size = p.size2 = _i16(v)


def _upd_spawn_boxvelocity(a, e, p, sim):
    cx, cy, cz, hx, hy, hz = a[0], a[1], a[2], a[3], a[4], a[5]
    dx, dy, dz = _box_offsets(sim.rng, hx, hy, hz)
    p.vx += cx + dx
    p.vy += cy + dy
    p.vz += cz + dz


def _upd_spawn_starvelocity(a, e, p, sim):
    ox, oy, oz, speed, spread = a[0], a[1], a[2], a[3], a[4]
    dx, dy, dz = p.px - ox, p.py - oy, p.pz - oz
    n = _vlen(dx, dy, dz)
    if n > 0.0:
        dx, dy, dz = dx / n, dy / n, dz / n
    else:
        # 引擎同样会把 0 向量归一化成 0；这里只是把“源点重合”记进近似台账。
        _note(sim, "approx_notes", "0x06-zero-direction")
    s = speed + sim.rng.sym(spread)
    p.vx += dx * s
    p.vy += dy * s
    p.vz += dz * s


def _spin_sign(p):
    return -1.0 if (p.flags & 2) else 1.0


def _upd_spawn_randomrotation(a, e, p, sim):
    ang = a[0] + sim.rng.sym(a[1])
    p.rot += ang * (32768.0 / math.pi) * _spin_sign(p)


def _upd_spawn_boxcolor(a, e, p, sim):
    """盒色：`engine-routine` L3898-3951 —— 抽数顺序是 **a, b, g, r**（倒着来）。"""
    r = sim.rng
    p.a = a[3] + r.sym(a[7])
    p.b = a[2] + r.sym(a[6])
    p.g = a[1] + r.sym(a[5])
    p.r = a[0] + r.sym(a[4])


def _perlin_alpha(a, e, p, sim):
    """0x09 perlinalpha：`engine-routine` L4002-4048。

    噪声输入 = `pos × perlin_scale + t × perlin_speed × offset`（注意 offset 是**乘**在
    时间项上，不是加上去的），然后 `A = noise × amp + base`。
    """
    ox, oy, oz, amp, base = a[0], a[1], a[2], a[3], a[4]
    _note(sim, "approx_notes", "perlin-table")
    sc = e.perlin_scale
    sp = e.perlin_speed
    t = sim.tick * TICK
    v = perlin(p.px * sc[0] + t * sp[0] * ox,
               p.py * sc[1] + t * sp[1] * oy,
               p.pz * sc[2] + t * sp[2] * oz)
    p.a = v * amp + base


def _perlin_alpha_noise(a, e, p, sim):
    """0x1B perlinalphanoise：`engine-routine` L4904-4935。

    噪声输入 = `(pos × perlin_scale + t × perlin_speed) × offset`（整条向量按轴乘 offset）
    —— 与 0x09 的差别就在这里，别把两者写成同一个函数。
    """
    ox, oy, oz, amp, base = a[0], a[1], a[2], a[3], a[4]
    _note(sim, "approx_notes", "perlin-table")
    sc = e.perlin_scale
    sp = e.perlin_speed
    t = sim.tick * TICK
    v = perlin((p.px * sc[0] + t * sp[0]) * ox,
               (p.py * sc[1] + t * sp[1]) * oy,
               (p.pz * sc[2] + t * sp[2]) * oz)
    p.a = v * amp + base


def _upd_spawn_randomtime(a, e, p, sim):
    """`engine-routine` L4286-4309：`maxage = (int)(life ± spread)`；**负**才改成 1，0 保留。"""
    v = int(a[0] + sim.rng.sym(a[1]))
    p.maxage = 1 if v < 0 else v


def _upd_spawn_delaytime(a, e, p, sim):
    p.age = int(a[0] + sim.rng.sym(a[1]))


def _upd_spawn_resetposition(a, e, p, sim):
    p.px = p.py = p.pz = 0.0
    p.flags &= ~4


def _upd_spawn_resetvelocity(a, e, p, sim):
    p.vx = p.vy = p.vz = 0.0


def _upd_spawn_resetrotation(a, e, p, sim):
    p.rot = 0.0


def _upd_spawn_randomspin(a, e, p, sim):
    """`engine-routine` L7182-7187：`flags |= 2 * (rand() % 2)` —— 只置位，**从不清位**。"""
    if sim.rng.next() % 2:
        p.flags |= 2


def _in_age_window(p, frm, to):
    return frm <= p.age <= to


def _upd_exec_chain(a, e, p, sim):
    """`engine-routine` L2814582-4658（0x13 chain）。

    引擎在分配器 `engine-routine`（`02_runtime_objects.c` L2763460-2763500）里维护
    **每个 effect 一条按分配顺序的双向链表**：
      `particle[+48]` = 上一个分配的粒子池下标（没有则哨兵 16385 / 0x4001 = self）
      `particle[+50]` = 下一个（生成时也是哨兵，等后来者回填）
    然后本函数做：
      `pos += (pos[+48] - pos) * args[1] + (pos[+50] - pos) * args[0]`

    两个细节照抄引擎：
    * 邻居与自己 `flags & 4`（"已附着到世界"位）不同时，**用自己**代替邻居 → 该项为 0；
    * 已被回收的粒子引擎**不清 pos、也不改邻居指针**，所以死邻居仍按它最后的位置参与
      （槽位被复用的情形离线不模拟，属 v2）。
    """
    pv, nx = p.prev, p.next
    if pv is not None and ((pv.flags ^ p.flags) & 4):
        pv = None
    if nx is not None and ((nx.flags ^ p.flags) & 4):
        nx = None
    dx = dy = dz = 0.0
    if pv is not None:
        dx += (pv.px - p.px) * a[1]
        dy += (pv.py - p.py) * a[1]
        dz += (pv.pz - p.pz) * a[1]
    if nx is not None:
        dx += (nx.px - p.px) * a[0]
        dy += (nx.py - p.py) * a[0]
        dz += (nx.pz - p.pz) * a[0]
    p.px += dx
    p.py += dy
    p.pz += dz


def _upd_exec_sinwave(a, e, p, sim):
    freq = a[0]
    s = math.sin(p.age * freq)
    p.px += a[1] * s
    p.py += a[2] * s
    p.pz += a[3] * s


def _upd_exec_speedlimit(a, e, p, sim):
    p.vx = min(max(p.vx, a[0]), a[3])
    p.vy = min(max(p.vy, a[1]), a[4])
    p.vz = min(max(p.vz, a[2]), a[5])


def _upd_exec_corkscrew(a, e, p, sim):
    """pos = R(yaw,pitch,roll) * (pos - pivot) + pivot。旋转顺序/单位未在 spec 定死 -> APPROX。"""
    px, py, pz = p.px - a[0], p.py - a[1], p.pz - a[2]
    yaw, pitch, roll = a[3], a[4], a[5]
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    # D3DXMatrixRotationYawPitchRoll: R = Ry * Rx * Rz
    x1 = cr * px - sr * py
    y1 = sr * px + cr * py
    z1 = pz
    x2 = x1
    y2 = cp * y1 - sp * z1
    z2 = sp * y1 + cp * z1
    x3 = cy * x2 + sy * z2
    y3 = y2
    z3 = -sy * x2 + cy * z2
    p.px = x3 + a[0]
    p.py = y3 + a[1]
    p.pz = z3 + a[2]


def _upd_exec_sizespeed(a, e, p, sim):
    """`engine-routine` L4787-4803：窗内 `size = size2 += (int)(delta*512)`。

    增量先截断成整数再累加（int16 字段），末尾负值由 tick 循环统一回收。
    """
    if _in_age_window(p, a[1], a[2]):
        d = int(a[0] * 512.0)
        p.size = _i16(p.size + d)
        p.size2 = _i16(p.size2 + d)


def _upd_exec_acseleration(a, e, p, sim):
    """`engine-routine` L4831-4863：窗内在 `center ± half`（引擎抽数序 z,y,x）上加 vel。"""
    if _in_age_window(p, a[6], a[7]):
        dx, dy, dz = _box_offsets(sim.rng, a[3], a[4], a[5])
        p.vx += a[0] + dx
        p.vy += a[1] + dy
        p.vz += a[2] + dz


def _upd_exec_rotationspeed(a, e, p, sim):
    if _in_age_window(p, a[1], a[2]):
        p.rot += a[0] * (32768.0 / math.pi) * _spin_sign(p)


def _upd_exec_colorspeed(a, e, p, sim):
    if _in_age_window(p, a[4], a[5]):
        p.r += a[0]
        p.g += a[1]
        p.b += a[2]
        p.a += a[3]


def _upd_exec_groundkill(a, e, p, sim):
    if p.py < a[0]:
        p.kill()


def _upd_exec_slowing(a, e, p, sim):
    delta, thr = a[0], a[1]
    n = _vlen(p.vx, p.vy, p.vz)
    if n <= delta:
        p.vx = p.vy = p.vz = 0.0
    else:
        k = n / (n - delta)
        p.vx *= k
        p.vy *= k
        p.vz *= k
    if thr > 0 and e.tick_counter >= thr:
        p.vx = p.vy = p.vz = 0.0


def _upd_exec_timekill(a, e, p, sim):
    if a[0] != 0 and e.tick_counter >= a[0]:
        p.kill()


def _upd_exec_jittering(a, e, p, sim):
    """`engine-routine` L5513-5557：全局计数器 `flt_1B97BC0`，**计数器自己也在这里推进**。

    引擎写法是 `if (timer < interval) timer += 1; else { 抖动; timer = 0; }`，
    所以抖动发生在 timer 第一次达到 interval 的那个 tick，之后每 interval+1 个 tick 一次。
    """
    if sim.jitter_timer < a[3]:
        sim.jitter_timer += 1.0
    else:
        dx, dy, dz = _box_offsets(sim.rng, a[0], a[1], a[2])
        p.px += dx
        p.py += dy
        p.pz += dz
        sim.jitter_timer = 0.0


def _upd_spawn_texturestartframe(a, e, p, sim):
    """`engine-routine` L7215-7225：`frame = from + rand() % (to - from)`；from==to 时取 from。

    注意引擎是 **`% (to - from)`（上界开区间）**，不是 `to-from+1`。
    """
    frm, to = int(a[0]), int(a[1])
    n = to - frm
    p.frame = frm + (sim.rng.percent(n) if n > 0 else 0)


def _upd_exec_textureanimation(a, e, p, sim):
    step, frm, to = a[0], a[1], a[2]
    if not _in_age_window(p, frm, to):
        return
    dim = e.frames_dim or 1
    period = int(step) + 1
    if period > 0 and p.age % period == 0:
        p.frame = (p.frame + 1) % max(1, dim * dim)


def _upd_exec_texturenextframe(a, e, p, sim):
    frm, to, at = int(a[0]), int(a[1]), a[2]
    if p.age == at:
        n = to - frm
        p.frame = frm + (sim.rng.percent(n) if n > 0 else 0)


def _upd_exec_randomalpha(a, e, p, sim):
    if _in_age_window(p, a[0], a[1]):
        p.a = a[2] + sim.rng.unit() * (a[3] - a[2])


def _upd_spawn_randomsizeaxis(a, e, p, sim):
    p.size = _i16((a[0] + sim.rng.sym(a[1])) * 512.0)
    p.size2 = _i16((a[2] + sim.rng.sym(a[3])) * 512.0)


def _upd_exec_sizespeedxy(a, e, p, sim):
    """`engine-routine` L4806-4828：两个独立年龄窗；`size += (int)(delta*512)`（增量先截断）。"""
    if _in_age_window(p, a[2], a[3]):
        p.size = _i16(p.size + int(a[0] * 512.0))
    if _in_age_window(p, a[4], a[5]):
        p.size2 = _i16(p.size2 + int(a[1] * 512.0))


def _upd_spawn_meshemission(a, e, p, sim):
    """0x0F meshemission：`engine-routine`（kb L2814283-4436）。

    发射面 = **挂载方模型**（`emitter+588`，见 host_mesh.py 的证据链），采样步骤：

    1. `si = rand() % 子网格数`（`v6[9]`），再 `ti = rand() % (索引数/3)`；
    2. 取该三角形的三个顶点**当前**位置（静止 = 文件里的 bind 顶点）；
    3. 两个 rand 作重心坐标（`r1+r2>1` 时双向取反）；
    4. **直接赋值**（不是累加）：`pos = w1*V1 + w2*V2 + w3*V3`；
    5. 法线取**三角形第一个顶点**的顶点法线（`engine-routine`，不是面法线），
       `vel += n * arg[0]`；
    6. 清附着位 `flags &= ~4`。

    没有宿主网格时引擎这里是空指针（`if (v4)` 直接跳过），所以这里也**什么都不做**，
    只把 id 记进 `sim.missing_host` 让状态行提示——不是"静默丢粒子"。
    """
    hm = sim.host_mesh
    if hm is None:
        sim.missing_host.add(0x0F)
        return
    _note(sim, "approx_notes", "host-bind-pose:0x0F")
    ia, ib, ic = hm.pick_triangle(sim.rng)
    r1 = sim.rng.unit()
    r2 = sim.rng.unit()
    if r1 + r2 > 1.0:
        r1, r2 = 1.0 - r1, 1.0 - r2
    # 引擎：alpha(第二个 rand) × 顶点2，beta(第一个 rand) × 顶点1，其余 × 顶点3
    w1 = r2
    w2 = r1
    w3 = 1.0 - r1 - r2
    A, B, C = hm.pos[ia], hm.pos[ib], hm.pos[ic]
    p.px = w1 * A[0] + w2 * B[0] + w3 * C[0]
    p.py = w1 * A[1] + w2 * B[1] + w3 * C[1]
    p.pz = w1 * A[2] + w2 * B[2] + w3 * C[2]
    n = hm.nrm[ia]
    sp = a[0]
    p.vx += n[0] * sp
    p.vy += n[1] * sp
    p.vz += n[2] * sp
    p.flags &= ~4


def _upd_spawn_meshcenter(a, e, p, sim):
    """0x10 meshcenter：`engine-routine`（kb L2814438-4460）。

    `pos += (模型包围盒 min + max) * 0.5`；没有宿主模型 -> 跳过（同 0x0F）。
    """
    hm = sim.host_mesh
    if hm is None:
        sim.missing_host.add(0x10)
        return
    _note(sim, "approx_notes", "host-bind-pose:0x10")
    c = hm.center()
    p.px += c[0]
    p.py += c[1]
    p.pz += c[2]


def _upd_exec_perlinvelocitynoise(a, e, p, sim):
    """0x25 perlinvelocitynoise：`engine-routine`（kb L2815474-5524）。

    噪声输入 = `(pos × perlin_scale + t × perlin_speed) × offset`（与 0x1B 同形），
    位移     = `pos.i += 2 × noise × offset.i` —— 同一组参数又当幅度。

    引擎连着调 4 次 `engine-routine`、第 1 次结果丢弃，但它是**纯函数**
    （只读入参向量、无内部状态），所以 x/y/z 三次拿到的是**同一个噪声值**，
    不是"三个不同分量"。这一点不这么写就会得到完全不同的运动。
    """
    sc = e.perlin_scale
    sp = e.perlin_speed
    t = sim.tick * TICK
    _note(sim, "approx_notes", "perlin-table")
    ox, oy, oz = a[0], a[1], a[2]
    v = perlin((p.px * sc[0] + t * sp[0]) * ox,
               (p.py * sc[1] + t * sp[1]) * oy,
               (p.pz * sc[2] + t * sp[2]) * oz)
    p.px += (v + v) * ox
    p.py += (v + v) * oy
    p.pz += (v + v) * oz


def _upd_exec_interpolation(a, e, p, sim):
    """0x22 interpolation：`engine-routine`（kb L2815244-5428）。

    **链尾粒子**（`+50 == 0x4001`，即没有下一个 = 最新分配的那个）负责建全局标架：

        P    = 宿主目标点（`system+64` 标志 ? `system+48..60` : **参数 pos0**）
        B    = P − 该粒子位置
        N    = 系统存活粒子数（`system+16`，分配器 `engine-routine` 每次 ++，实测确认）
        step = B / N
        正交基：axis1 = normalize((−B.y, B.x, 0))，axis2/axis3 = cross(B, ·) 再归一化
        基点 = 该粒子位置；全局计数器清零

    其余粒子（每 tick、按池顺序）：

        pos = 基点 + (i+1)·step + randZ·axis3 + randY·axis2 + randX·axis1

    `i` 是全局计数器（每 tick 由链尾清零），抽数顺序 **z → y → x**。

    离线只有一处不同：宿主目标点（`system+48`/`+64`）由挂载方给，`.ptb` 里没有，
    所以走**引擎自己的回退分支**——用文件参数 pos0 当目标点（`*（_BYTE*)(result+64)`
    为假时引擎正是这么做的），不是自造数值。
    """
    if p.next is None:
        tx, ty, tz = a[0], a[1], a[2]          # 宿主目标点 / 文件 pos0
        bx, by, bz = tx - p.px, ty - p.py, tz - p.pz
        n = sim.live if sim.live > 0 else 1
        vx, vy, vz = -by, bx, 0.0
        ln = _vlen(vx, vy, vz)
        if ln < 1e-9:                          # B 竖直：引擎这里会归一化出 NaN，离线给个稳定值
            vx, vy, vz, ln = 1.0, 0.0, 0.0, 1.0
            _note(sim, "approx_notes", "0x22-vertical-axis")
        ax1 = (vx / ln, vy / ln, vz / ln)
        cx = by * ax1[2] - bz * ax1[1]
        cy = bz * ax1[0] - bx * ax1[2]
        cz = bx * ax1[1] - by * ax1[0]
        lc = _vlen(cx, cy, cz) or 1.0
        ax2 = (cx / lc, cy / lc, cz / lc)
        dx = by * ax2[2] - bz * ax2[1]
        dy = bz * ax2[0] - bx * ax2[2]
        dz = bx * ax2[1] - by * ax2[0]
        ld = _vlen(dx, dy, dz) or 1.0
        ax3 = (dx / ld, dy / ld, dz / ld)
        sim.interp = ((p.px, p.py, p.pz), (bx / n, by / n, bz / n), (ax1, ax2, ax3))
        sim.interp_counter = 0
        return
    if sim.interp is None:                     # 本 tick 链尾还没跑到，没有标架可用
        return
    base, step, axes = sim.interp
    i = sim.interp_counter + 1
    sim.interp_counter += 1
    rz = sim.rng.sym(a[6])                     # 引擎抽数顺序 z → y → x
    ry = sim.rng.sym(a[5])
    rx = sim.rng.sym(a[4])
    p.px = base[0] + i * step[0] + rx * axes[0][0] + ry * axes[1][0] + rz * axes[2][0]
    p.py = base[1] + i * step[1] + rx * axes[0][1] + ry * axes[1][1] + rz * axes[2][1]
    p.pz = base[2] + i * step[2] + rx * axes[0][2] + ry * axes[1][2] + rz * axes[2][2]


# ---------------------------------------------------------------- 子效果 spawn（0x1C / 0x1D / 0x2F）
#
# 三个 id 都是同一个引擎入口 `engine-routine(父粒子, 目标effect, 数量或0, 复制位=1)`：
#   * 数量 0 → 取**目标 effect 的 emissionrate** 当数量；
#   * 数量 >= 1 才生成，生成 `floor(数量)` 个，每次 `engine-routine` 从目标 effect 的池里
#     取一个槽、把**父粒子整条记录复制过去**（含 age/maxage！），再跑目标 effect 的
#     出生表，最后按目标 layer 决定是否"附着到世界"；
#   * 返回值是**没用掉的零头**（<1），0x2F 把它回写成下一次的累加基数。

def _upd_exec_randomspawn(a, e, p, sim, u):
    """0x1C randomspawn：`engine-routine`（kb L2814862-2876）。

    `age` 在 `[from, to]`（闭区间）内时**每 tick 掷一次** `rand()/32767 <= prob`，
    命中就 `engine-routine(p, 目标, 0.0, 1)` —— 注意是"<= 命中"（rand()==32767 时必中）。
    """
    if not _in_age_window(p, a[1], a[2]):
        return
    if sim.rng.unit() > a[0]:
        return
    tgt = sim.state_of(upd_str(u))
    if tgt is not None:
        tgt.spawn_child(p, 0.0)


def _upd_exec_groundspawn(a, e, p, sim, u):
    """0x1D groundspawn：`engine-routine`（kb L2817081-7087）。

    `if (flags & 1) && args[0] >= pos.y` → 每 tick 生成一批（没有窗口、没有累加器）。
    """
    if not (p.flags & 1):
        return
    if a[0] < p.py:
        return
    tgt = sim.state_of(upd_str(u))
    if tgt is not None:
        tgt.spawn_child(p, 0.0)


def _upd_exec_attachedspawn(a, e, p, sim, u):
    """0x2F attachedspawn：`engine-routine`（kb L2815553-2576）。

    窗内 `acc = 目标rate + acc`，然后 `acc = engine-routine(...)` 把零头存回**参数本身**。

    记录槽位是 `+16 from / +20 to / +24 累加器 / +28 目标指针`，但**文件只序列化
    from、to 和名字**（3 项）——`+24` 是加载器补的运行时槽，初值 0.0；
    `+28` 是名字解析后的指针。所以累加器从 0 起，不能从 `a[2]` 取。
    """
    if not _in_age_window(p, a[0], a[1]):
        return
    key = id(u)
    tgt = sim.state_of(upd_str(u))
    if tgt is None:
        e.upd_acc[key] = 0.0           # 引擎：目标为空 -> *(a2+24) = 0
        return
    acc = e.upd_acc.get(key, 0.0)
    e.upd_acc[key] = tgt.spawn_child(p, tgt.rate + acc)


UPDATERS = {
    0x01: _upd_spawn_box,
    0x02: _upd_spawn_sphere,
    0x03: _upd_spawn_disk,
    0x04: _upd_spawn_randomsize,
    0x05: _upd_spawn_boxvelocity,
    0x06: _upd_spawn_starvelocity,
    0x07: _upd_spawn_randomrotation,
    0x0F: _upd_spawn_meshemission,
    0x10: _upd_spawn_meshcenter,
    0x08: _upd_spawn_boxcolor,
    0x09: _perlin_alpha,
    0x0A: _upd_spawn_randomtime,
    0x0B: _upd_spawn_delaytime,
    0x0C: _upd_spawn_resetposition,
    0x0D: _upd_spawn_resetvelocity,
    0x0E: _upd_spawn_resetrotation,
    0x11: _upd_spawn_randomspin,
    0x13: _upd_exec_chain,
    0x14: _upd_exec_sinwave,
    0x15: _upd_exec_speedlimit,
    0x16: _upd_exec_corkscrew,
    0x17: _upd_exec_sizespeed,
    0x18: _upd_exec_acseleration,
    0x19: _upd_exec_rotationspeed,
    0x1A: _upd_exec_colorspeed,
    0x1B: _perlin_alpha_noise,
    0x1C: _upd_exec_randomspawn,
    0x1D: _upd_exec_groundspawn,
    0x1E: _upd_exec_groundkill,
    0x22: _upd_exec_interpolation,
    0x25: _upd_exec_perlinvelocitynoise,
    0x21: _upd_exec_slowing,
    0x23: _upd_exec_timekill,
    0x24: _upd_exec_jittering,
    0x2C: _upd_spawn_texturestartframe,
    0x2D: _upd_exec_textureanimation,
    0x2E: _upd_exec_texturenextframe,
    0x2F: _upd_exec_attachedspawn,
    0x32: _upd_exec_randomalpha,
    0x33: _upd_spawn_randomsizeaxis,
    0x34: _upd_exec_sizespeedxy,
}

#: 需要读到更新记录本身（目标名在 `u.data` 的字符串里，或要按记录做累加器）的 id
NEEDS_UPD = {0x1C, 0x1D, 0x2F}


def _run_updater(u, e, p, sim):
    """统一调用点：多数 updater 只吃数值参数，子效果三个还要吃记录本身。"""
    f = UPDATERS[u.type_id]
    if u.type_id in NEEDS_UPD:
        f(upd_args(u), e, p, sim, u)
    else:
        f(upd_args(u), e, p, sim)



def _clamp_rgba(p):
    """仅供调用方/测试使用：**模拟核心不得调用它**。

    引擎侧 RGBA 是裸 float 累加（`engine-routine` L2814822-2814825：
    `*(float*)(a1+32) += a2[4]` 之类），没有任何 clamp；越界值由渲染端钳。
    sim 里钳了会让 `colorspeed` 的后续累加与引擎分岔。
    """
    p.r = min(1.0, max(0.0, p.r))
    p.g = min(1.0, max(0.0, p.g))
    p.b = min(1.0, max(0.0, p.b))
    p.a = min(1.0, max(0.0, p.a))


def upd_args(u):
    """按顺序取 update 的数值参数（跳过字符串）。

    注意不能用 Update.floats()：它只保留 float，会把 int 参数（age 窗、帧号、
    emission 阈值这类）直接丢掉，导致下标错位。
    """
    return [x for x in u.data if isinstance(x, (int, float))]


def upd_str(u):
    """取 update 里的目标 effect 名（0x1C / 0x1D / 0x2F 的最后一个参数）。

    引擎在加载时就把名字解析成了 effect 指针（记录里存 `_DWORD` 指针），
    这里保留名字，运行时按名字查 `Sim.by_name`。
    """
    for x in u.data:
        if isinstance(x, str):
            return x
    return ""


# ---------------------------------------------------------------- effect 状态

class EffectState:
    """一个 effect 的运行实例（对应引擎的 effect 对象）。"""

    def __init__(self, effect, sim):
        self.effect = effect
        self.sim = sim
        self.life0 = int(effect.get_field("lifetime0"))
        self.life1 = int(effect.get_field("lifetime1"))
        self.rate = float(effect.get_field("emissionrate"))
        self.limit = int(effect.get_field("emissionlimit"))
        self.layer = int(effect.get_field("layer"))
        self.ptype = int(effect.get_field("type"))
        self.radius = float(effect.get_field("emission_radius"))
        self.rnd_alpha = float(effect.get_field("random_alpha1"))
        self.frames_dim = int(effect.get_field("frames_dim")) or 1
        self.perlin_scale = (float(effect.get_field("perlin_scale0")),
                             float(effect.get_field("perlin_scale1")),
                             float(effect.get_field("perlin_scale2")))
        self.perlin_speed = (float(effect.get_field("perlin_speed0")),
                             float(effect.get_field("perlin_speed1")),
                             float(effect.get_field("perlin_speed2")))
        self.tick_counter = -self.life1          # L2766032: *(this+600) = -lifetime1
        self.acc = 0.0                           # *(this+32)
        self.particles = []
        self.chain_tail = None     # 分配链尾（引擎 effect+24）
        self.upd_acc = {}          # 0x2F 的累加器：id(update) -> 上次没花完的零头
        self._spawn_upd = [u for u in effect.upd_a if u.type_id in UPDATERS]
        self._exec_upd = [u for u in effect.upd_b if u.type_id in UPDATERS]

    # -- 发射闸（§2.2）
    def _can_emit(self):
        if self.tick_counter < 0:
            return False
        if self.life0 and self.tick_counter > self.life0:
            return False
        if self.limit and len(self.particles) >= self.limit:
            return False
        if len(self.particles) >= SPAWN_LIMIT_GUARD:
            _note(self.sim, "guard_notes",
                  "spawn-limit:%s" % (getattr(self.effect, "name", "?") or "?"))
            return False
        return True

    def step(self):
        if self._can_emit() and self.rate > 0.0:
            self.acc += self.rate
            while self.acc >= 1.0 and self._can_emit():
                self._spawn()
                self.acc -= 1.0
        self._tick_particles()
        self.tick_counter += 1

    # -- 出生（§2.3）
    def _spawn(self):
        p = Particle()
        p.maxage = 60
        self.sim._jit_serial += 1
        p.jit_seed = self.sim._jit_serial
        # rot 来自 effect+6444（`engine-routine` `*(_WORD *)(v10 + 30) = *(_WORD *)(a2 + 6444)`），
        # 字段本身是 int，但只取低 16 位写进 int16 的 rot。
        p.rot = _i16(self.effect.get_field("effect_rot3"))
        # 动画定格帧：只有带 `particle_effect_mesh_animation` 的 effect 才会在出生时
        # 克隆 anim 实例并 `seek(rand()*帧数)`，所以只对这些效果抽一个随机数 ——
        # 别的效果不该因为这条多消耗一次 rand（会改掉整条随机流）。
        if getattr(self.effect, "anim", ""):
            p.anim_rand = self.sim.rng.unit()
        if self.layer & 0x800:
            p.vx = p.vy = p.vz = 0.0        # 宿主速度继承：离线无宿主 -> 0
        for u in self._spawn_upd:
            _run_updater(u, self, p, self.sim)
        # §2.6-F：emission_radius 圆盘（`04_update.c` L2768005-2083）
        #   偏移 = `engine-routine` 返回的 (r·cos + host.x, 地形高度, r·sin + host.z)，
        #   然后 **`pos += 偏移`**（L2768016-2082 是 `v30 + offset.x` 这种加法，不是覆盖）；
        #   r 均匀 [0, radius]（不是 sqrt，中心偏密），角度均匀 [0,2π)。
        if (self.layer & 0x80) and self.radius > 0.0:
            r = self.sim.rng.in_range(0.0, self.radius)
            a = self.sim.rng.in_range(0.0, 2.0) * math.pi
            p.px += r * math.cos(a)     # host.x 离线 = 0
            p.py += 0.0                 # y 分量 = 地形高度，离线 0 → 不变（**不是**清零）
            p.pz += r * math.sin(a)
            p.flags |= 4
        elif (self.layer & 4) and not (self.layer & 8):
            # `engine-routine(p, sys, 0, 1)`：把局部坐标烘到系统世界矩阵并置"世界空间"位。
            # 离线系统矩阵 = 单位阵 → 数值不变，只置位。（**不是**回收，别搞错）
            p.flags |= 4
        p.flags |= 1
        self._adopt(p)

    # -- 子效果（0x1C / 0x1D / 0x2F -> `engine-routine`）
    def _adopt(self, p):
        """收进池子：按分配顺序挂 0x13 的双向链（引擎在 `engine-routine` 里做）。"""
        tail = self.chain_tail
        if tail is not None:
            tail.next = p
        p.prev = tail
        self.chain_tail = p
        self.particles.append(p)

    def spawn_child(self, parent, count_or_zero=0.0):
        """`engine-routine`（kb L2768107-2768145）：按目标 effect 生成一批克隆，返回零头。

        `count_or_zero == 0` → 数量取本 effect 的 `emissionrate`。
        只有 `数量 >= 1` 才生成（**这是引擎的实际判据**，rate<1 的目标在 0x1C/0x1D
        这条路上永远生不出来 —— 语料里 16% 的目标是 <1 的，属引擎行为，不是 bug）。
        """
        v8 = float(count_or_zero) if count_or_zero else self.rate
        if v8 < 1.0:
            return v8
        lim = self.limit or 0
        if (lim and len(self.particles) >= lim):
            return v8                       # 满了：零头原样返回（引擎会把累加器存满）
        if len(self.particles) >= SPAWN_LIMIT_GUARD:
            _note(self.sim, "guard_notes",
                  "spawn-limit:%s" % (getattr(self.effect, "name", "?") or "?"))
            return v8
        first = self._spawn_clone(parent)
        i = v8 - 1.0
        while i >= 1.0:
            if (lim and len(self.particles) >= lim):
                break
            if len(self.particles) >= SPAWN_LIMIT_GUARD:
                _note(self.sim, "guard_notes",
                      "spawn-limit:%s" % (getattr(self.effect, "name", "?") or "?"))
                break
            if self._spawn_clone(parent) is None:
                break
            i -= 1.0
        # `engine-routine` 末尾：layer 同时有 bit2|bit3 时给整条新链做平滑（`engine-routine(…,1,count)`）。
        # 语料 462 个目标里 `layer & 8` **一次都没有** → 实测走不到，记为已知未覆盖。
        return i

    def _spawn_clone(self, parent):
        """`engine-routine`（kb L2767729-2818，a4=1 的复制分支）。

        复制父粒子的**整条记录**（含 `age` / `maxage`！），再跑**本 effect 的出生表**，
        最后按 layer 决定"附着到世界"（离线系统矩阵为单位阵 → 只置 `flags |= 4`）。
        """
        if self.sim.child_depth >= CHILD_DEPTH_GUARD:
            _note(self.sim, "guard_notes",
                  "child-depth:%s" % (getattr(self.effect, "name", "?") or "?"))
            return None
        p = Particle()
        p.px, p.py, p.pz = parent.px, parent.py, parent.pz
        p.vx, p.vy, p.vz = parent.vx, parent.vy, parent.vz
        p.size, p.size2 = parent.size, parent.size2
        p.rot = parent.rot
        p.r, p.g, p.b, p.a = parent.r, parent.g, parent.b, parent.a
        p.age, p.maxage = parent.age, parent.maxage
        p.flags = parent.flags
        p.frame = 0
        self.sim._jit_serial += 1
        p.jit_seed = self.sim._jit_serial
        # 每颗粒子自己的动画实例也是出生时再克隆一份（`engine-routine`），所以也抽一帧
        if getattr(self.effect, "anim", ""):
            p.anim_rand = self.sim.rng.unit()
        self.sim.child_depth += 1
        try:
            for u in self._spawn_upd:
                _run_updater(u, self, p, self.sim)
        finally:
            self.sim.child_depth -= 1
        p.flags |= parent.flags & 4
        if not (p.flags & 4) and (self.layer & 4) and not (self.layer & 8):
            # `engine-routine(spawned, sys, 0, 1)`：把局部坐标烘到世界矩阵；离线矩阵为单位阵
            # （场景原点），所以等价于只置"世界空间"位。**不是**回收。
            p.flags |= 4
        self._adopt(p)
        return p

    # -- 逐粒子（§2.6-C）
    def _tick_particles(self):
        n0 = len(self.particles)
        # `random_alpha` 是 **每 effect 每 tick 一次**，写该 effect 全体粒子
        # （spec §2.6-D；`04_update.c:2766542-2766549` 掷一次、`2766607-2766608` 写全体）。
        # 循环前抽，即使本 tick 没有存活粒子也照抽，保持 RNG 消耗顺序。
        alpha_val = None
        if self.rnd_alpha > 0.0:
            lo = float(self.effect.get_field("random_alpha0"))
            alpha_val = lo + (self.rnd_alpha - lo) * self.sim.rng.unit()
        alive = []
        for p in self.particles[:n0]:
            p.age += 1
            if p.age <= p.maxage:
                p.px += p.vx
                p.py += p.vy
                p.pz += p.vz
                for u in self._exec_upd:
                    _run_updater(u, self, p, self.sim)
                if alpha_val is not None:
                    p.a = alpha_val
                # 尺寸变负 => 引擎立刻回收粒子（engine-routine L2814734-2814735
                # 判 a1[14] < 0 或 (u16)a1[27] & 0x8000，然后调 engine-routine =
                # 把 maxage/flags 清零并归还池子）。不是"钳到 0"。
                if p.size < 0.0 or p.size2 < 0.0:
                    p.kill()
                if p.flags & 1:
                    alive.append(p)
            # age > maxage -> 回收（不加入 alive）
        # 本 tick 内新生成（子效果 spawn 到自己）的粒子不在上面的快照里，原样保留，
        # 下一 tick 才开始走；否则会被这行覆盖掉。
        alive.extend(self.particles[n0:])
        self.particles = alive

    def snapshot(self):
        return {
            "name": self.effect.name,
            "type": self.ptype,
            "texture": self.effect.tex,
            "tick": self.tick_counter,
            "acc": self.acc,
            "limit": self.limit,
            "rate": self.rate,
            "live": len(self.particles),
            "particles": [p.snapshot() for p in self.particles],
        }


# ---------------------------------------------------------------- Sim

class Sim:
    """整份 .ptb 的模拟（多 effect 并行，各自独立计数）。"""

    def __init__(self, ptb, seed=1, host_mesh=None):
        self.ptb = ptb
        self.tick = 0
        self.rng = MsvcRand(seed)
        # 宿主网格（0x0F / 0x10 的发射面）：引擎侧由 atom 附件提供
        # （engine-routine -> engine-routine(v7, a3, 1) -> emitter+588），见 host_mesh.py
        self.host_mesh = host_mesh
        self.missing_host = set()   # 需要宿主网格但没有提供的 id（界面提示用）
        self.approx_notes = set()   # 已知近似（与 spec 对应的稳定字符串，必须显示）
        self.guard_notes = set()    # 保护上限截断（spawn/递归深度）
        self.missing_texture = set()  # 贴图名找不到或解码失败 -> 白纹理
        self.jitter_timer = 0.0
        self.child_depth = 0        # 子效果 spawn 递归深度（引擎靠池上限兜底）
        self.interp = None          # 0x22 的全局标架：(基点, step, 三条轴)
        self.interp_counter = 0     # 0x22 的全局计数器（引擎 the field）
        self.unresolved = set()     # 解析不到的子效果名（界面要提示，不许静默）
        # 抖动种子的发号器：引擎 type 2 用**粒子记录地址**当 LCG 种子（`0x8103d5
        # MOV [0x01457568], EAX`，EAX = 粒子基址），所以同一颗粒子每帧抖动量**不变**。
        # 地址离线不可复现，这里用递增序号代替（同样是"每粒子一个稳定种子"）。
        self._jit_serial = 0
        self.effects = [EffectState(e, self) for e in ptb.effects]
        # 子效果按名字解析（引擎在加载时把记录里的名字变成 effect 指针，
        # 不存在的名字 -> 空指针 -> `engine-routine` 直接返回）
        self.by_name = {}
        for st in self.effects:
            self.by_name.setdefault(st.effect.name, st)

    def state_of(self, name):
        """按名字取 effect 实例；空名/未知名 -> None（引擎侧是空指针）。"""
        if not name:
            # 语料里 22 条子效果名是空字符串。引擎解引用空指针 -> 什么都不生；
            # 播放器必须记下来（spec §2.6 语料实测），否则状态行看不到。
            self.unresolved.add("<empty>")
            return None
        st = self.by_name.get(name)
        if st is None:
            self.unresolved.add(name)
        return st

    def step(self):
        for eff in self.effects:
            eff.step()
        # 注意：`flt_1B97BC0`（0x24 抖动定时器）由 0x24 自己推进，这里**不能**再加，
        # 否则每 tick 加两次（引擎 `engine-routine` L2815446-5448）。
        self.tick += 1

    def run(self, frames):
        out = []
        for _ in range(frames):
            self.step()
            out.append(self.snapshot())
        return out

    def snapshot(self):
        return {
            "tick": self.tick,
            "t": self.tick * TICK,
            "effects": [e.snapshot() for e in self.effects],
        }

    # -- 汇总（渲染/状态行用）
    @property
    def live(self):
        return sum(len(e.particles) for e in self.effects)


# ---------------------------------------------------------------- CLI

def load(path):
    with open(path, "rb") as f:
        return ptb_io.load(f.read())


def _dump_text(ptb, frames):
    lines = ["# %s  effects=%d  (tick=%.3fs)" % (ptb.name if hasattr(ptb, "name") else os.path.basename(path_holder[0]), len(ptb.effects), TICK)]
    for fr in frames:
        parts = []
        for e in fr["effects"]:
            parts.append("%s=%d" % (e["name"], e["live"]))
        lines.append("tick %4d t=%6.2fs  %s" % (fr["tick"], fr["t"], " ".join(parts)))
    return "\n".join(lines)


path_holder = ["?"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=".ptb offline fixed-step simulator")
    ap.add_argument("ptb")
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dump", choices=("json", "text"), default=None)
    ap.add_argument("--summary", action="store_true", help="只打印每个 effect 的实现覆盖情况")
    a = ap.parse_args(argv)

    ptb = load(a.ptb)
    path_holder[0] = a.ptb
    sim = Sim(ptb, seed=a.seed)

    if a.summary:
        for e in ptb.effects:
            ok, approx, miss = scan_ids(e)
            print("effect %-32s type=%d limit=%d rate=%g"
                  % (e.name, e.get_field("type"), e.get_field("emissionlimit"), e.get_field("emissionrate")))
            print("   implemented: %s" % " ".join("0x%02X" % i for i in sorted(ok)))
            if approx:
                print("   approx     : %s" % " ".join("0x%02X" % i for i in sorted(approx)))
            if miss:
                print("   MISSING    : %s" % " ".join("0x%02X(%s)" % (i, UNSUPPORTED.get(i, "?")) for i in sorted(miss)))
        return 0

    frames = sim.run(a.frames)
    if a.dump == "json":
        print(json.dumps({"file": a.ptb, "seed": a.seed, "tick": TICK, "frames": frames}))
    elif a.dump == "text":
        print(_dump_text(ptb, frames))
    else:
        print(_dump_text(ptb, frames[-1:] if frames else []))
    return 0


if __name__ == "__main__":
    sys.exit(main())
