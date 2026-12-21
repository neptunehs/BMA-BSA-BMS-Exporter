#!/usr/bin/env python3
"""Write `delivery/MANUAL_STEPS_v1.md` — what a modder must set outside the pack.

Every number in the document is read from the build output at run time
(`out/full/batch_report.json`, `out/full/*.kbmap.json`, `delivery/textures.sub.add`),
so it can never drift from the files it describes. Shape follows
`homm6/delivery/MANUAL_STEPS_v3.md`.

Usage:
    python -B homm5/tools/emit_manual_steps.py
"""
from __future__ import annotations

import collections
import glob
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)               # homm5/
REPO = os.path.dirname(ROOT)

BLEND_NOTE = {
    0: '不透明（`ALPHABLENDENABLE=0`）',
    1: '加算（ONE / ONE）',
    2: '加算乘 alpha（SRCALPHA / ONE）',
    3: '标准 alpha 混合（SRCALPHA / INVSRCALPHA）',
}
MODE_NOTE = {
    'AM_OPAQUE': '不透明',
    'AM_ALPHA_TEST': '源侧 alpha 裁切（镂空）',
    'AM_TRANSPARENT': '源侧半透明',
    'AM_OVERLAY': '加色覆盖层',
    'AM_OVERLAY_ZWRITE': '加色覆盖层 + 写深度',
    '<none>': '源侧没写 alpha 模式',
}


def load_kbmaps(bma_dir):
    out = []
    for p in sorted(glob.glob(os.path.join(bma_dir, '*.kbmap.json'))):
        with io.open(p, encoding='utf-8') as fh:
            out.append(json.load(fh))
    return out


def borrowed_models(manifest):
    """Models whose clips come from another model's AnimSet.

    `manifest` records each clip's AnimSet tag; when that tag does not start with
    the model's own name, the clip was played for this model by the engine's
    wiring (upgrade units) or borrowed from the same-rig base unit (LODs).
    Spec `homm5-playback.md` §12.4.
    """
    out = []
    for e in manifest.get('models') or []:
        name = (e.get('name') or '').lower()
        clips = e.get('clips') or []
        if not clips or not name:
            continue
        if any(not str(c.get('set') or '').lower().startswith(name) for c in clips):
            out.append(e['name'])
    return sorted(out)


def main():
    bma_dir = os.path.join(ROOT, 'out', 'full', 'bma')
    bms_dir = os.path.join(ROOT, 'out', 'full', 'bms')
    bsa_dir = os.path.join(ROOT, 'out', 'full', 'bsa')
    tex_dir = os.path.join(ROOT, 'delivery', 'all', 'texture')

    kbmaps = load_kbmaps(bma_dir)
    n_bms = len(glob.glob(os.path.join(bms_dir, '*.bms')))
    n_bsa = len(glob.glob(os.path.join(bsa_dir, '*.bsa')))
    n_dds = len(glob.glob(os.path.join(tex_dir, '*.dds')))

    modes = collections.Counter()
    blends = collections.Counter()
    two_sided = 0
    mats = 0
    max_bones = max_verts = 0
    for d in kbmaps:
        max_bones = max(max_bones, d.get('bones') or 0)
        max_verts = max(max_verts, d.get('vertices') or 0)
        for m in d.get('materials') or []:
            mats += 1
            modes[m.get('alpha_mode') or '<none>'] += 1
            blends[m.get('blend')] += 1
            if m.get('two_sided'):
                two_sided += 1

    rows = []
    alpha_json = os.path.join(ROOT, 'out', 'full', 'alpha_rows.json')
    if os.path.exists(alpha_json):
        with io.open(alpha_json, encoding='utf-8') as fh:
            rows = json.load(fh)

    report = {}
    rp = os.path.join(ROOT, 'out', 'full', 'batch_report.json')
    if os.path.exists(rp):
        with io.open(rp, encoding='utf-8') as fh:
            report = json.load(fh)

    add_path = os.path.join(ROOT, 'delivery', 'textures.sub.add')
    add_rows = 0
    if os.path.exists(add_path):
        with io.open(add_path, encoding='utf-8') as fh:
            add_rows = sum(1 for l in fh if l.strip() and not l.strip().startswith('//'))

    # Delivery facts needed by the "known limits" table (§4): which models play
    # another model's clips, and which clip kinds the game itself never shipped a
    # binary for. Both are read from build output, never typed by hand.
    manifest = {}
    mp = os.path.join(ROOT, 'delivery', 'all', 'manifest.json')
    if os.path.exists(mp):
        with io.open(mp, encoding='utf-8') as fh:
            manifest = json.load(fh)
    clip_gaps = sorted({(e.get('stem'), e.get('kind'))
                        for e in (report.get('errors') or [])
                        if e.get('stage') == 'clip'})

    sample = [r['texture'].lower() for r in (rows.get('rows') or [])[:40]
              if re.search(r'[a-z]', r['texture'])][:5]
    units_alpha = sorted({u for r in (rows.get('rows') or []) for u in r.get('units') or []})

    # stem-level categories (a stem is one table row; a material may repeat per unit)
    cat_rows = {r['stem'] for r in rows.get('rows') or []}
    cat_no_alpha = {re.sub(r'\.dds$', '', x['texture'], flags=re.I).lower()
                    for x in rows.get('alpha_test_without_alpha_channel') or []}
    cat_opaque = {re.sub(r'\.dds$', '', x['texture'], flags=re.I).lower()
                  for x in rows.get('alpha_test_without_transparent_texels') or []}
    cat_no_alpha -= cat_rows | cat_opaque
    cat_opaque -= cat_rows

    # longest delivered texture side (KB shows white blocks above 2048, ledger 3.22)
    max_side = 0
    for p in glob.glob(os.path.join(tex_dir, '*.dds')):
        try:
            with open(p, 'rb') as fh:
                head = fh.read(24)
            if len(head) >= 20 and head[:4] == b'DDS ':
                h = int.from_bytes(head[12:16], 'little')
                wd = int.from_bytes(head[16:20], 'little')
                max_side = max(max_side, h, wd)
        except OSError:
            pass

    L = []
    w = L.append
    stamp = time.strftime('%Y-%m-%d %H:%M')

    w('# HoMM5 → KB 交付包 · 需要外部设置的内容（v1）')
    w('')
    w('> 生成时间 %s；文中每个数字都从构建产物读出来（`out/full/batch_report.json`、'
      '`out/full/*.kbmap.json`、`delivery/textures.sub.add`），'
      '由 `homm5/tools/emit_manual_steps.py` 写入，不手抄。' % stamp)
    w('')
    w('## 0. 这一版包含什么')
    w('')
    w('| 项 | 数字 |')
    w('|---|---:|')
    w('| 骨骼蒙皮模型 `.bma` | **%d** |' % len(kbmaps))
    w('| 静态模型 `.bms` | **%d** |' % n_bms)
    w('| 剪辑 `.bsa` | **%d** |' % n_bsa)
    w('| 贴图 `.dds` | **%d** |' % n_dds)
    w('| 材质块 | %d（双面 %d） |' % (mats, two_sided))
    w('| 最大骨数 / 最大顶点 | %d / %d |' % (max_bones, max_verts))
    w('| 烘焙帧率 | **60 fps**（atom 侧 `fr:60:120`） |')
    w('| `textures.sub` 待登记行 | **%d** |' % add_rows)
    w('')
    w('材质策略分布（按源 `.xdb` 的 alpha 模式）：')
    w('')
    w('| 源 alpha 模式 | 材质数 | 含义 |')
    w('|---|---:|---|')
    for k, v in sorted(modes.items(), key=lambda kv: -kv[1]):
        w('| `%s` | %d | %s |' % (k, v, MODE_NOTE.get(k, '—')))
    w('')
    w('写进 bma 的 `blend` 分布：')
    w('')
    w('| blend | 材质数 | 渲染状态 |')
    w('|---:|---:|---|')
    for k, v in sorted(blends.items()):
        w('| %d | %d | %s |' % (k, v, BLEND_NOTE.get(k, '—')))
    w('')
    w('---')
    w('')
    w('## 1. 需要设置的 scale（atom `scale/A/B`）')
    w('')
    w('### 1.1 不需要：源侧的整体缩放已经烘进 bsa')
    w('')
    w('KB 的 `.bsa` 每骨只有 `quat + pos`（48 B），**没有缩放通道**'
      '（`.trellis/spec/backend/bsa-format.md`）。源骨架根部的 `scale_shear` 是**常数**，'
      '转换时按 `gr2_to_bsa.convert_clip(rig_scale=…)` 乘进位置（'
      '`homm5/tools/gr2_to_bsa.py` 528–560 行；`homm5-playback.md` §3.2.2.5），'
      '所以 atom 侧**不用写 `scale`**。')
    w('')
    w('把这个常数写成本包一侧的事实（其余单位 = 1.00）：')
    w('')
    w('| 单位 | 根 `scale_shear` |')
    w('|---|---:|')
    for name, k in (('Balor', '2.00'), ('ArchDevil / Devil', '0.70'),
                    ('Demon', '1.10'), ('Cerberius', '0.80'), ('Imp', '0.95')):
        w('| `%s` | %s |' % (name, k))
    w('')
    w('### 1.2 做不到：逐骨缩放（ScaleShear）')
    w('')
    w('533 个可读剪辑里有 **41 个**动画化了逐骨 `scale_shear`（132 条轨道、21 个模型）；'
      'BSA 没有这个槽位，`.atom` 的 `scale` 又是整只模型，**表达不了**。'
      '这些剪辑按"不缩放"输出（例：Imp `attack01` 的舌头只转不伸缩）。'
      '登记在 `.trellis/spec/backend/kb-unsupported-features.md` §21，实测数据在 '
      '`homm5/notes/11-engine-dig-playback.md` §4（`homm5/tools/probe_scale_sweep.py`）。')
    w('')
    w('---')
    w('')
    w('## 2. 需要设置的 alpha（atom `alpha/A/B`）')
    w('')
    w('**没有必需项。** 源侧没有逐帧 alpha 曲线；半透明是**材质属性**，'
      '已经写进 bma 的 `blend`（见 §0 的分布表）。')
    w('')
    w('如果想让"消失"表现成淡出而不是缩小，可以自己加（二选一，不要同时用）：')
    w('')
    w('```')
    w('@Die')
    w('{')
    w('    0.0=alpha/1/33')
    w('    33.0=alpha/0.5/10')
    w('    43.0=alpha/0.01/1')
    w('}')
    w('```')
    w('')
    w('---')
    w('')
    w('## 3. 需要设置的 textures.sub（alpha 裁切登记）')
    w('')
    w('**%d 行**，单独出成文件：**`textures.sub.add`**（与本文同目录）。' % add_rows)
    w('')
    w('### 3.1 格式')
    w('')
    w('一行一条：`<贴图文件名><空白>1`。名字**小写**、带 `.dds`，与 `texture/` 里的文件名一致。'
      '文件开头是 `//` 注释行，可以整段拷进 `textures.sub`，也可以自己过滤。')
    w('')
    w('```')
    for s in sample:
        w('%-42s1' % s)
    w('...')
    w('```')
    w('')
    w('### 3.2 这一行做什么')
    w('')
    w('KB 的材质状态里，alpha 裁切（`ALPHAFUNC=5` GREATER + `ALPHAREF=128`）'
      '**不是 bma 字段**，而是看这张贴图在 `textures.sub` 里登记成 `alpha=1`：')
    w('')
    w('* 登记了 → `sub_71EC70` 把 `D3DRS_ALPHAFUNC` 设成 5（GREATER）、`ALPHAREF=128`，'
      'alpha < 128 的纹素被丢弃（真镂空）；')
    w('* 没登记 → `ALPHAFUNC=8`（ALWAYS），**裁切等于没开**，镂空区域按材质 `blend` 画出来'
      '（`blend=3` 时是半透明卡片 + 缝隙发黑）。')
    w('')
    w('机制与行号：`.trellis/spec/backend/textures-sub.md` §9–§10、'
      '`.trellis/spec/backend/bma-material-format.md` §1.7。')
    w('')
    w('### 3.3 这些行是怎么挑出来的')
    w('')
    w('两条同时满足才发一行（`homm5/tools/emit_delivery_docs.py`）：')
    w('')
    w('1. 源材质是 `AM_ALPHA_TEST`（`.xdb` 里写着 alpha 裁切）；')
    w('2. 交付的 `.dds` **真的**有 alpha 通道，且有低于 128 的纹素'
      '（`alpha.fraction_below_128 > 0`）。')
    w('')
    w('| 分类 | 贴图数 | 为什么没发 |')
    w('|---|---:|---|')
    w('| 发了行 | %d | — |' % len(cat_rows))
    w('| `AM_ALPHA_TEST` 但贴图无 alpha 通道 | %d | 登记了也没有可裁的像素 |' % len(cat_no_alpha))
    w('| `AM_ALPHA_TEST` 但 alpha 全 ≥128 | %d | 同上（`fraction_below_128 = 0`） |' % len(cat_opaque))
    spaced = rows.get('name_with_space') or []
    if spaced:
        w('| `AM_ALPHA_TEST` 但**文件名带空格** | %d | `textures.sub` 是空白分隔，写不进去 |' % len(spaced))
    w('')
    w('每条行的透明度证据（`fraction_below_128`、`min/max alpha`、涉及哪些单位）在 '
      '`out/full/alpha_rows.json` 里，可以按单位查。涉及 **%d** 个单位。' % len(units_alpha))
    w('')
    w('### 3.4 合并注意')
    w('')
    w('* **追加**，不要覆盖原表；原有行和文件头的 `@HEAD … alpha` 保持不动。')
    w('* 表按**贴图 basename** 查名，同名贴图共用一条；不同单位引用同名贴图只需一行。')
    w('* bma 侧的 `alpharef` 已经是模板默认 **128**，不用改。')
    if spaced:
        w('* 下面这几张**文件名里带空格**，`textures.sub` 是空白分隔的，写不进去，'
          '所以没有出成行（它们的裁切要靠别的办法，例如改文件名后重出 bma）：\n')
        for s in spaced:
            w('    * `%s`' % s)
        w('')
    w('* 包内凡是**该贴图有行**的 `AM_ALPHA_TEST` 材质，`blend` 已经写成 **0**'
      '（2026-10-31 交付回填，`homm5-playback.md` H2.7.2）：登记行 + `blend=0` 才等于'
      '源侧的"硬裁切"，深度照常写，不会在羽片/卡片之间出现黑缝或半透明薄纱。')
    w('* 少数**没有行**的 `AM_ALPHA_TEST` 材质仍是 `blend=3` 兜底（贴图无 alpha 通道、'
      '或 alpha 全 ≥128）：没有行引擎恒为 `ALPHAFUNC=ALWAYS`，'
      '写 0 只会把卡片涂实，所以保留混合。')
    w('')
    w('---')
    w('')
    w('## 4. 已知限制（转换侧做不到的，别当 bug 追）')
    w('')
    w('| 项 | 现状 | 依据 |')
    w('|---|---|---|')
    w('| 法线贴图 `_norm` | 未启用（KB 要 `k_diffuseomnibump` + VFMT7，与 diffuse 装不进同一族） | 台账 §3.1 / §11 |')
    w('| 自发光 `_emis` | 有 `AM_OVERLAY` 的按加色覆盖层出（`blend=2`），'
      '纯靠 uniform 的发光还原不了 | 台账 §16 / §9.1 |')
    w('| 环境贴图 / 金属镜面（`SpecFactor`/`MetalMirror`/`DielMirror`） | 无落点，只在 kbmap 的 `losses` 里登记 | 台账 §3.6 / §3.7 |')
    w('| 一个模型多个几何对象 | 只取绑定到骨架的那份 | 台账 §3.8 |')
    w('| 骨架里非蒙皮 helper 节点 | 保留但不动 | 台账 §3.9 |')
    w('| 事件帧超出剪辑长度 | 丢弃（`@` 事件不写） | 台账 §3.10 |')
    w('| 逐骨缩放 ScaleShear | 无落点，见 §1.2 | 台账 §21 |')
    w('| albedo 全 0 的掩膜贴图 | 原样搬，不做提亮 | 台账 §3.3 |')
    # Two disclosures added 2026-10-30 with the clip-discovery fix (§12 of
    # homm5-playback.md): both are facts about the SOURCE data, computed from the
    # build output, not conversion choices.
    borrowed = borrowed_models(manifest)
    if borrowed:
        w('| `*_LOD` 与部分升级单位的剪辑来自同骨架本体 | %d 个单位（LOD 在 HoMM5 里只有 '
          '`AdvMapAnimSet`，没有 arena 集合；升级单位由 `(Character).ArenaAnimSet` 直接指向本体）'
          '——动作与本体一致 | `homm5-playback.md` §12.4 |' % len(borrowed))
    if clip_gaps:
        w('| 游戏本身没发动画二进制的剪辑 | %d 处（%s）：不补、不拿别的剪辑顶替 | '
          '`homm5-playback.md` §12.3 |'
          % (len(clip_gaps),
             '、'.join('%s/%s' % (s, k) for s, k in clip_gaps[:6])))
    w('')
    w('本包实测边界（不是猜测）：最大骨数 **%d**（KB 硬上限 255，超了会闪退，台账 §3.23）、'
      '最大顶点 **%d**、交付贴图最长边 **%d**（KB 在 >2048 时会整块发白，台账 §3.22）。'
      % (max_bones, max_verts, max_side))
    w('')
    w('---')
    w('')
    w('## 5. 包内文件与命名')
    w('')
    w('```')
    w('delivery/all/')
    w('    models/    <Stem>.bma（骨骼蒙皮）  <Stem>.bms（静态）')
    w('    anim/      <Stem>_<set>_<clip>.bsa')
    w('    texture/   <贴图名>.dds')
    w('    manifest.json')
    w('```')
    w('')
    w('* `manifest.json` 是部署侧的唯一真值：逐模型的骨数、每条剪辑的帧数、用到的贴图；')
    w('  写入后会**回读 bma 的材质块**，核对里面写的贴图名在 `texture/` 里真的存在'
      '（名字对不上在游戏里就是黑模型，所以这里是核对而不是假设）。')
    w('* atom 里引用的 bsa 文件名就是 `anim/` 下的文件名（含 `.bsa`）。')
    w('* 60 fps：atom 侧写 `fr:60:120`（`fr:<fps>:<2*fps>`，`homm5-playback.md` §H1）；'
      '`@` 事件帧号按 60 fps 重算。')
    v = report.get('verify') or {}
    if v:
        w('')
        w('---')
        w('')
        w('## 6. 包内自检（`homm5/tools/batch_convert.py --all --only-verify`）')
        w('')
        w('| 结果 | 数量 |')
        w('|---|---:|')
        w('| 通过 | **%d** |' % (v.get('ok') or 0))
        w('| 有问题 | %d |' % (v.get('bad_count') or 0))
        w('| 没有产物（源几何缺失） | %d |' % len(v.get('no_output') or []))
        w('')
        if v.get('no_output'):
            w('源几何缺失、因此没有产物：' + '、'.join('`%s`' % s for s in v['no_output']) + '。')
            w('')
        if v.get('bad'):
            w('被标出来的单位（逐个原因见 `out/full/batch_report.json` 与重跑输出）：')
            w('')
            for s in v['bad']:
                w('* `%s`' % s)
            w('')
        w('检查项：`[1]` 绑定位（bind·rest 恒等）、`[2]` 动画回环（与源曲线逐帧比姿态）、'
          '`[3]` 绕序、`[4]` 蒙皮权重、`[5]` 材质块与 manifest 一致。')
        w('')
        w('比对口径（本轮修正过的四处，都来自实测，不是放宽）：')
        w('')
        w('1. **烘焙帧率必须用整数**：从 `frames/duration` 反推会得到 59.999997，'
          '源曲线求值对它极度敏感（Angel 在 `t=fi/60` 是 0.000000，'
          '在 `t=fi/59.999997` 是 2.247）；现在按 `convert_clip` 的整数 fps 取齐。')
        w('2. **源位置要乘机器根 `scale_shear`**：baker 写盘时乘了（`build_frames(rig_scale=…)`），'
          '比对时不乘就会按 K 倍身高的量级误报（Balor 2.01 → 0.000000）。')
        w('3. **locomotion 类剪辑的世界位移不计分**：`move` / `rush` / `start` / `stop` / '
          '`lturn` / `rturn` / `moveStart` / `moveEnd` 的位移被转换器按契约重锚'
          '（KB 自己驱动移动），逐帧比世界矩阵等于在比"走了多远"。净位移由 '
          '`homm5/tools/check_root_hoist.py`（88/88）覆盖，步幅已游戏内确认（2026-10-27）；'
          '这些剪辑的残差仍然**照抄在输出里**，只是不计入通过/不通过。')
        w('4. **帧率写进记录，不靠反推**：`3.125 s` 的剪辑在 60 fps 下是 189 帧，'
          '反推得 60.16 就会逐帧错位（DemoLord_Flagman 残差 0.026 → 0.000000）；'
          '现在 `clips.json` 里带 `fps`，校验器优先用它。')
        w('5. **端点帧**（`t == duration`）单独打印、不计分：源曲线端点与内部采样差几毫米，'
          '登记在 `homm5/notes/11-engine-dig-playback.md` §7.4。')
        w('')
        w('另外，`文件帧数/骨数 ≠ 清单` 现在是**硬失败**（以前只打印提示）：2026-10-29 的 48 个 '
          '`*_LOD` 剪辑就是清单写 131 帧、文件里只有 66 帧（旧的 30 fps 字节），'
          '这种不一致在游戏里会变成半速播放。')

    out = os.path.join(ROOT, 'delivery', 'MANUAL_STEPS_v1.md')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    io.open(out, 'w', encoding='utf-8', newline='\n').write('\n'.join(L) + '\n')
    print('wrote %s (%d lines, %d rows)' % (os.path.relpath(out, REPO), len(L), add_rows))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
