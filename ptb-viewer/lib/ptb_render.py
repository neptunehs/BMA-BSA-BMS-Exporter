"""ptb_render.py - software rasterizer and camera for .ptb particle playback.

Pure standard library.  Derived from the in-tree viewer renderer; host mesh
drawing is optional and mesh particles resolve .bms/.bma next to the .ptb.
"""
from __future__ import annotations
import math
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptb_sim
import host_mesh as host_mesh_mod
BG = '#101014'
FG = '#e8e8ee'
BG_RGB = (16, 16, 20)

def mat_identity():
    return [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]

def mat_mul(a, b):
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        ai = a[i]
        oi = out[i]
        for j in range(4):
            oi[j] = ai[0] * b[0][j] + ai[1] * b[1][j] + ai[2] * b[2][j] + ai[3] * b[3][j]
    return out

def mat_scale(s):
    return [[s, 0.0, 0.0, 0.0], [0.0, s, 0.0, 0.0], [0.0, 0.0, s, 0.0], [0.0, 0.0, 0.0, 1.0]]

def mat_trans(x, y, z):
    m = mat_identity()
    (m[3][0], m[3][1], m[3][2]) = (x, y, z)
    return m

def mat_yaw_pitch_roll(yaw, pitch, roll):
    (sr, cr) = (math.sin(roll), math.cos(roll))
    (sp, cp) = (math.sin(pitch), math.cos(pitch))
    (sy, cy) = (math.sin(yaw), math.cos(yaw))
    return [[cy * cr + sy * sp * sr, -cy * sr + sy * sp * cr, sy * cp, 0.0], [cp * sr, cp * cr, -sp, 0.0], [-sy * cr + cy * sp * sr, sy * sr + cy * sp * cr, cy * cp, 0.0], [0.0, 0.0, 0.0, 1.0]]

def parse_trans(text):
    if text is None:
        return None
    vals = [float(t) for t in str(text).replace(',', '/').split('/') if t.strip() != '']
    if len(vals) == 7:
        (x, y, z, rx, ry, rz, s) = vals
        m = mat_mul(mat_scale(s), mat_yaw_pitch_roll(rx, ry, rz))
        return mat_mul(m, mat_trans(x, y, z))
    if len(vals) == 4:
        (rx, ry, rz, s) = vals
        return mat_mul(mat_scale(s), mat_yaw_pitch_roll(rx, ry, rz))
    raise ValueError('trans= 需要 4 或 7 个数（rx/ry/rz/scale 或 x/y/z/rx/ry/rz/scale），得到 %d 个' % len(vals))

def _xform_radius_scale(xf):
    if xf is None:
        return 1.0
    row = [abs(xf[i][0]) + abs(xf[i][1]) + abs(xf[i][2]) for i in range(3)]
    col = [abs(xf[0][k]) + abs(xf[1][k]) + abs(xf[2][k]) for k in range(3)]
    prod = max(row) * max(col)
    return math.sqrt(prod) if prod > 0.0 else 1.0

def xf_apply(xf, x, y, z):
    return (x * xf[0][0] + y * xf[1][0] + z * xf[2][0] + xf[3][0], x * xf[0][1] + y * xf[1][1] + z * xf[2][1] + xf[3][1], x * xf[0][2] + y * xf[1][2] + z * xf[2][2] + xf[3][2])
ENGINE_FOVY_DEG = 60.0
ENGINE_ZNEAR = 0.15
ENGINE_ZFAR = 150.0
Z_EPS = 0.001

class Cam:
    __slots__ = ('yaw', 'pitch', 'zoom', 'pan_x', 'pan_y', 'center_z', 'xform', 'proj', 'fovy', 'dist')

    def __init__(self):
        self.yaw = -0.6
        self.pitch = 0.45
        self.zoom = 120.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.center_z = 0.0
        self.xform = None
        self.proj = 'ortho'
        self.fovy = math.radians(ENGINE_FOVY_DEG)
        self.dist = 0.0

def _is_persp(cam):
    return getattr(cam, 'proj', 'ortho') == 'persp'

def _focal_px(cam, h):
    fovy = float(getattr(cam, 'fovy', math.radians(ENGINE_FOVY_DEG)))
    t = math.tan(0.5 * fovy)
    if t <= 1e-06:
        t = 1e-06
    return 0.5 * float(h) / t

def _px_per_unit(cam, w, h, z_cam):
    if _is_persp(cam):
        z = z_cam if z_cam > Z_EPS else Z_EPS
        return _focal_px(cam, h) / z
    return cam.zoom

def _focus_scale(cam, h):
    if _is_persp(cam):
        d = float(getattr(cam, 'dist', 0.0))
        if d <= 1e-06:
            d = 1e-06
        return _focal_px(cam, h) / d
    return cam.zoom

def _to_cam(cam, x, y, z):
    xf = getattr(cam, 'xform', None)
    if xf is not None:
        (x, y, z) = xf_apply(xf, x, y, z)
    x += cam.pan_x
    y += cam.pan_y
    z -= cam.center_z
    (cy, sy_) = (math.cos(cam.yaw), math.sin(cam.yaw))
    (cp, sp) = (math.cos(cam.pitch), math.sin(cam.pitch))
    x1 = x * cy + z * sy_
    z1 = -x * sy_ + z * cy
    y1 = y * cp - z1 * sp
    z2 = y * sp + z1 * cp
    if _is_persp(cam):
        z2 += float(getattr(cam, 'dist', 0.0))
    return (x1, y1, z2)

def _cam_to_screen(cam, cx, cy_, cz, w, h):
    s = _px_per_unit(cam, w, h, cz)
    return (w / 2.0 + cx * s, h / 2.0 - cy_ * s)

def project(cam, p, w, h):
    (x1, y1, z2) = _to_cam(cam, p.px, p.py, p.pz)
    (sx, sy) = _cam_to_screen(cam, x1, y1, z2, w, h)
    return (sx, sy, z2)
ENGINE_SIZE_COEFF = 0.7071067690849304

def _effect_scale(sim):
    try:
        v = float(getattr(sim, 'effect_scale', 1.0))
    except (TypeError, ValueError):
        return 1.0
    return v if v > 0.0 else 1.0

def _cam_dist(cam, x, y, z):
    (cx, cy_, cz) = _to_cam(cam, x, y, z)
    return math.sqrt(cx * cx + cy_ * cy_ + cz * cz)
POINT_SIZE_MIN = 1.0
POINT_SIZE_MAX = 64.0

def point_diameter(size, coeff, dist):
    if dist < 0.0001:
        dist = 0.0001
    dia = float(size) * coeff / dist
    if dia < POINT_SIZE_MIN:
        return POINT_SIZE_MIN
    if dia > POINT_SIZE_MAX:
        return POINT_SIZE_MAX
    return dia

def fit_cam(sim, w, h, xform=None, persp=False, yaw=None, pitch=None):
    cam = Cam()
    if yaw is not None:
        cam.yaw = float(yaw)
    if pitch is not None:
        cam.pitch = float(pitch)
    cam.xform = xform
    if persp:
        cam.proj = 'persp'
    try:
        escale = float(getattr(sim, 'effect_scale', 1.0))
    except (TypeError, ValueError):
        escale = 1.0
    samples = []
    xscale = _xform_radius_scale(xform)
    for eff in sim.effects:
        dims = None
        if eff.ptype == 5:
            hm = _mesh_for(sim, getattr(eff.effect, 'mesh', '') or '')
            if hm is not None:
                (lo, hi) = (hm.bbox_min, hm.bbox_max)
                dims = (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
        ribbon_half = 0.0
        if eff.ptype == 3:
            try:
                rw = float(_field(eff.effect, 'lightning_width', 0.0) or 0.0)
            except (TypeError, ValueError):
                rw = 0.0
            ribbon_half = 0.5 * (rw if rw > 0.0 else 0.25)
        for p in eff.particles:
            if getattr(p, 'a', 1.0) <= 0.02:
                continue
            if eff.ptype in (0, 6):
                b = _type0_scale(eff.effect, sim)
                hx = ENGINE_SIZE_COEFF * b * abs(p.size) / 512.0
                hy = ENGINE_SIZE_COEFF * b * abs(p.size2) / 512.0
                r = math.hypot(hx, hy)
            elif eff.ptype == 4:
                k = _type4_scale_factor(eff.effect, sim)
                hx = k * abs(p.size) / 512.0
                hy = k * abs(p.size2) / 512.0
                r = math.hypot(hx, hy) * xscale
            elif eff.ptype == 1:
                es = _effect_scale(sim)
                rx = ENGINE_SIZE_COEFF * es * abs(p.size) / 512.0
                ry = ENGINE_SIZE_COEFF * es * abs(p.size2) / 512.0
                r = math.hypot(rx, ry)
            elif eff.ptype == 3:
                r = ribbon_half
            elif eff.ptype == 5:
                b = _type0_scale(eff.effect, sim)
                sx = b * abs(p.size) / 512.0
                sy = b * abs(getattr(p, 'size2', p.size)) / 512.0
                if dims is None:
                    r = 0.5 * math.hypot(sx, sy)
                else:
                    r = 0.5 * math.hypot(dims[0] * sx, dims[1] * sy, dims[2] * sx)
            else:
                r = max(abs(p.size), abs(p.size2)) / 512.0 * 0.5 * escale
            (x, y, z) = (p.px, p.py, p.pz)
            if xform is not None:
                (x, y, z) = xf_apply(xform, x, y, z)
            samples.append((x, y, z, r))
    if not samples:
        if persp:
            cam.dist = 1.0
        return cam
    n = float(len(samples))
    cx = sum((s[0] for s in samples)) / n
    cy = sum((s[1] for s in samples)) / n
    cz = sum((s[2] for s in samples)) / n
    spans = sorted((math.sqrt((s[0] - cx) ** 2 + (s[1] - cy) ** 2 + (s[2] - cz) ** 2) + s[3] for s in samples))
    if persp:
        span = max(spans)
    else:
        span = spans[min(len(spans) - 1, int(0.95 * (len(spans) - 1)))]
    if span < 0.001:
        span = 0.001
    cam.pan_x = -cx
    cam.pan_y = -cy
    cam.center_z = cz
    cam.zoom = 0.45 * min(w, h) / span
    min_zoom = 0.1 if persp else 4.0
    if not math.isfinite(cam.zoom) or cam.zoom < min_zoom:
        cam.zoom = min_zoom
    elif cam.zoom > 4000.0:
        cam.zoom = 4000.0
    if persp:
        focal = _focal_px(cam, h)
        base_dist = focal / cam.zoom
        (cy, sy) = (math.cos(cam.yaw), math.sin(cam.yaw))
        (cp, sp) = (math.cos(cam.pitch), math.sin(cam.pitch))
        near_depths = []
        for (sx_, sy_, sz_, radius) in samples:
            x = sx_ + cam.pan_x
            y = sy_ + cam.pan_y
            z = sz_ - cam.center_z
            z1 = -x * sy + z * cy
            zc = y * sp + z1 * cp
            near_depths.append(zc - radius)
        cam.dist = base_dist - min(near_depths) + 0.001
        cam.zoom = focal / cam.dist
    return cam
D3DBLEND = {1: 'zero', 2: 'one', 3: 'srccolor', 4: 'invsrccolor', 5: 'srcalpha', 6: 'invsrcalpha', 7: 'destalpha', 8: 'invdestalpha', 9: 'destcolor', 10: 'invdestcolor', 11: 'srcalphasat', 12: 'bothsrcalpha', 13: 'bothinvsrcalpha', 14: 'blendfactor', 15: 'invblendfactor'}
D3DBLENDOP = {1: 'add', 2: 'subtract', 3: 'revsubtract', 4: 'min', 5: 'max'}

def _factor(name, src, alpha, dst, tex=1.0, dst_alpha=1.0):
    if name == 'one':
        return 1.0
    if name == 'zero':
        return 0.0
    if name == 'srcalpha':
        return alpha
    if name == 'invsrcalpha':
        return 1.0 - alpha
    if name == 'srccolor':
        return src
    if name == 'invsrccolor':
        return 1.0 - src
    if name == 'destcolor':
        return dst
    if name == 'invdestcolor':
        return 1.0 - dst
    if name == 'destalpha':
        return 1.0
    if name == 'invdestalpha':
        return 0.0
    if name == 'srcalphasat':
        return min(alpha, 1.0 - dst_alpha)
    if name == 'bothsrcalpha':
        return alpha
    if name == 'bothinvsrcalpha':
        return 1.0 - alpha
    if name == 'blendfactor':
        return 1.0
    if name == 'invblendfactor':
        return 0.0
    return 0.0

def _blend_mode(triple):
    if not triple:
        return 'add'
    (op, sf, df) = (triple[0], triple[1], triple[2])
    if D3DBLENDOP.get(op, 'add') != 'add':
        return 'generic'
    if sf == 5 and df == 2:
        return 'add'
    if sf == 5 and df == 6:
        return 'alpha'
    return 'generic'

def _field(effect, name, default=0):
    try:
        v = effect.get_field(name)
    except Exception:
        return default
    return default if v is None else v

def _type0_scale(effect, sim):
    return _effect_scale(sim) if _field(effect, 'effect_scaling', 0) else 1.0

def _type4_scale_factor(effect, sim):
    if _field(effect, 'effect_scaling', 0):
        return ENGINE_SIZE_COEFF
    return ENGINE_SIZE_COEFF / _effect_scale(sim)

def effect_blend(st):
    e = getattr(st, 'effect', st)
    t = (_field(e, 'blend0', 0), _field(e, 'blend1', 0), _field(e, 'blend2', 0))
    try:
        t = (int(t[0]), int(t[1]), int(t[2]))
    except Exception:
        return (1, 5, 2)
    if min(t) <= 0:
        return (1, 5, 2)
    return t

def _lcg_offsets(seed, jitter, count):
    st = int(seed) & 4294967295
    out = []
    for _ in range(count):
        d = []
        for _axis in range(3):
            st = st * 1664525 + 1013904223 & 4294967295
            d.append(((st & 8388607) / 8388608.0 * 2.0 - 1.0) * jitter)
        out.append(tuple(d))
    return out

class _PointProxy:
    __slots__ = ('px', 'py', 'pz', 'size', 'size2', 'rot', 'r', 'g', 'b', 'a', 'frame')

    def __init__(self, p, px, py, pz):
        (self.px, self.py, self.pz) = (px, py, pz)
        self.size = p.size
        self.size2 = p.size
        self.rot = 0.0
        (self.r, self.g, self.b, self.a) = (p.r, p.g, p.b, p.a)
        self.frame = getattr(p, 'frame', 0)

def _draw_line(buf, w, h, x0, y0, x1, y1, col, alpha=0.55):
    (dx, dy) = (x1 - x0, y1 - y0)
    steps = int(max(abs(dx), abs(dy)))
    if steps <= 0:
        return
    (sx, sy) = (dx / steps, dy / steps)
    (x, y) = (float(x0), float(y0))
    inv = 1.0 - alpha
    for _ in range(steps + 1):
        (xi, yi) = (int(x), int(y))
        if 0 <= xi < w and 0 <= yi < h:
            b = (yi * w + xi) * 3
            buf[b] = int(buf[b] * inv + col[0] * alpha)
            buf[b + 1] = int(buf[b + 1] * inv + col[1] * alpha)
            buf[b + 2] = int(buf[b + 2] * inv + col[2] * alpha)
        x += sx
        y += sy

def _blend_px(buf, b3, sr, sg, sb, aa, mode, triple):
    if mode == 'generic':
        bop = D3DBLENDOP.get(triple[0] if triple else 1, 'add')
        sf = D3DBLEND.get(triple[1] if triple else 2, 'one')
        df = D3DBLEND.get(triple[2] if triple else 1, 'zero')
        for (k, scv) in enumerate((sr, sg, sb)):
            dc = buf[b3 + k] / 255.0
            sn = scv
            s_ = sn * _factor(sf, sn, aa, dc, 1.0, 1.0)
            d_ = dc * _factor(df, sn, aa, dc, 1.0, 1.0)
            if bop == 'subtract':
                out = s_ - d_
            elif bop == 'revsubtract':
                out = d_ - s_
            elif bop == 'min':
                out = min(s_, d_)
            elif bop == 'max':
                out = max(s_, d_)
            else:
                out = s_ + d_
            vv = int(out * 255.0 + 0.5)
            buf[b3 + k] = 0 if vv < 0 else 255 if vv > 255 else vv
    elif mode == 'add':
        for (k, scv) in enumerate((sr, sg, sb)):
            vv = buf[b3 + k] + int(scv * aa * 255.0 + 0.5)
            buf[b3 + k] = 255 if vv > 255 else vv
    else:
        inv = 1.0 - aa
        for (k, scv) in enumerate((sr, sg, sb)):
            vv = int(buf[b3 + k] * inv + scv * aa * 255.0 + 0.5)
            buf[b3 + k] = 0 if vv < 0 else 255 if vv > 255 else vv
TEX_FILTER = os.environ.get('PS_VIEWER_TEX_FILTER', 'linear').strip().lower()
TEX_LINEAR = TEX_FILTER != 'point'

def _wrap01(x):
    y = x - math.floor(x)
    if y < 0.0 or y >= 1.0:
        return 0.0
    return y

def _fill_quad_tex(buf, w, h, pts, uvs, tex, cr, cg, cb, a, mode, triple, scale=1.0, wrap=False):
    a = max(0.0, min(1.0, a))
    if a <= 0.0:
        return
    ((x0, y0), (x1, y1), (x2, y2), (x3, y3)) = pts
    ((u0, v0), (u1, v1), (u2, v2), (u3, v3)) = uvs
    if wrap:
        (bu, bv) = (math.floor(u0), math.floor(v0))
        (u0, u1, u2, u3) = (u0 - bu, u1 - bu, u2 - bu, u3 - bu)
        (v0, v1, v2, v3) = (v0 - bv, v1 - bv, v2 - bv, v3 - bv)
    (ax, ay) = (x1 - x0, y1 - y0)
    (bx, by) = (x3 - x0, y3 - y0)
    det = ax * by - ay * bx
    if abs(det) < 1e-12:
        return
    if abs(x0 + x2 - (x1 + x3)) > 1e-06 or abs(y0 + y2 - (y1 + y3)) > 1e-06:
        _fill_tri_tex(buf, w, h, (pts[0], pts[1], pts[2]), (uvs[0], uvs[1], uvs[2]), tex, cr, cg, cb, a, mode, triple, scale, wrap=wrap)
        _fill_tri_tex(buf, w, h, (pts[0], pts[2], pts[3]), (uvs[0], uvs[2], uvs[3]), tex, cr, cg, cb, a, mode, triple, scale, wrap=wrap)
        return
    if tex is not None:
        (tw, th, pix) = tex
    else:
        tw = th = 1
        pix = b'\xff\xff\xff\xff'
    if tw < 1 or th < 1:
        return
    inv = 1.0 / det
    positive = det > 0.0

    def edge_ok(ax, ay, bx_, by_):
        (dx, dy) = (bx_ - ax, by_ - ay)
        if positive:
            return dy < 0.0 or (dy == 0.0 and dx > 0.0)
        return dy > 0.0 or (dy == 0.0 and dx < 0.0)
    edge_t0 = edge_ok(x0, y0, x1, y1)
    edge_s1 = edge_ok(x1, y1, x2, y2)
    edge_t1 = edge_ok(x2, y2, x3, y3)
    edge_s0 = edge_ok(x3, y3, x0, y0)
    (sx_, sy_) = (by * inv, -bx * inv)
    (tx_, ty_) = (-ay * inv, ax * inv)
    (du1, dv1) = (u1 - u0, v1 - v0)
    (du3, dv3) = (u3 - u0, v3 - v0)
    (ux_, uy_) = (du1 * sx_ + du3 * tx_, du1 * sy_ + du3 * ty_)
    (vx_, vy_) = (dv1 * sx_ + dv3 * tx_, dv1 * sy_ + dv3 * ty_)
    minx = max(0, int(math.floor(min(x0, x1, x2, x3))))
    maxx = min(w - 1, int(math.ceil(max(x0, x1, x2, x3))) - 1)
    miny = max(0, int(math.floor(min(y0, y1, y2, y3))))
    maxy = min(h - 1, int(math.ceil(max(y0, y1, y2, y3))) - 1)
    if minx > maxx or miny > maxy:
        return
    generic = mode not in ('add', 'alpha')
    kra = cr * scale * a / 255.0
    kga = cg * scale * a / 255.0
    kba = cb * scale * a / 255.0
    inv255 = 1.0 / 255.0
    (xs_lo, xs_hi) = (sx_, sy_)
    (xt_lo, xt_hi) = (tx_, ty_)
    for py in range(miny, maxy + 1):
        yc = py - y0
        lo = minx - x0
        hi = maxx - x0
        okrow = True
        for (kx, ky) in ((xs_lo, xs_hi), (xt_lo, xt_hi)):
            b = ky * yc
            if -1e-12 < kx < 1e-12:
                if b < -1e-09 or b > 1.0 + 1e-09:
                    okrow = False
                    break
                continue
            e0 = -b / kx
            e1 = (1.0 - b) / kx
            if e0 > e1:
                (e0, e1) = (e1, e0)
            if e0 > lo:
                lo = e0
            if e1 < hi:
                hi = e1
            if lo > hi + 1e-09:
                okrow = False
                break
        if not okrow:
            continue
        px0 = int(math.ceil(lo + x0 - 1e-09))
        px1 = int(math.floor(hi + x0 + 1e-09))
        if px0 < minx:
            px0 = minx
        if px1 > maxx:
            px1 = maxx
        if px0 > px1:
            continue
        xc = px0 - x0
        s = sx_ * xc + sy_ * yc
        t = tx_ * xc + ty_ * yc
        row = py * w * 3
        for px in range(px0, px1 + 1):
            if abs(t) <= 1e-09 and (not edge_t0):
                s += sx_
                t += tx_
                continue
            if abs(s - 1.0) <= 1e-09 and (not edge_s1):
                s += sx_
                t += tx_
                continue
            if abs(t - 1.0) <= 1e-09 and (not edge_t1):
                s += sx_
                t += tx_
                continue
            if abs(s) <= 1e-09 and (not edge_s0):
                s += sx_
                t += tx_
                continue
            xc_px = px - x0
            uu = u0 + ux_ * xc_px + uy_ * yc
            vv = v0 + vx_ * xc_px + vy_ * yc
            if wrap:
                (uu, vv) = (_wrap01(uu), _wrap01(vv))
            else:
                if uu < 0.0:
                    uu = 0.0
                elif uu > 0.999999:
                    uu = 0.999999
                if vv < 0.0:
                    vv = 0.0
                elif vv > 0.999999:
                    vv = 0.999999
            if TEX_LINEAR:
                fx = uu * tw - 0.5
                fy = vv * th - 0.5
                ix0 = math.floor(fx)
                iy0 = math.floor(fy)
                axx = fx - ix0
                ayy = fy - iy0
                (ix0, iy0) = (int(ix0), int(iy0))
                if wrap:
                    ix0 %= tw
                    iy0 %= th
                    ix1 = (ix0 + 1) % tw
                    iy1 = (iy0 + 1) % th
                else:
                    (raw_ix0, raw_iy0) = (ix0, iy0)
                    ix0 = min(max(raw_ix0, 0), tw - 1)
                    iy0 = min(max(raw_iy0, 0), th - 1)
                    ix1 = min(max(raw_ix0 + 1, 0), tw - 1)
                    iy1 = min(max(raw_iy0 + 1, 0), th - 1)
                o00 = (iy0 * tw + ix0) * 4
                o10 = (iy0 * tw + ix1) * 4
                o01 = (iy1 * tw + ix0) * 4
                o11 = (iy1 * tw + ix1) * 4
                w00 = (1.0 - axx) * (1.0 - ayy)
                w10 = axx * (1.0 - ayy)
                w01 = (1.0 - axx) * ayy
                w11 = axx * ayy
                ta = int(pix[o00 + 3] * w00 + pix[o10 + 3] * w10 + pix[o01 + 3] * w01 + pix[o11 + 3] * w11 + 0.5)
                if ta:
                    tr = int(pix[o00 + 2] * w00 + pix[o10 + 2] * w10 + pix[o01 + 2] * w01 + pix[o11 + 2] * w11 + 0.5)
                    tg = int(pix[o00 + 1] * w00 + pix[o10 + 1] * w10 + pix[o01 + 1] * w01 + pix[o11 + 1] * w11 + 0.5)
                    tb = int(pix[o00] * w00 + pix[o10] * w10 + pix[o01] * w01 + pix[o11] * w11 + 0.5)
                else:
                    tr = tg = tb = 0
            else:
                ix = min(max(int(uu * tw), 0), tw - 1)
                iy = min(max(int(vv * th), 0), th - 1)
                o = (iy * tw + ix) * 4
                ta = pix[o + 3]
                tr = pix[o + 2]
                tg = pix[o + 1]
                tb = pix[o]
            if ta:
                b3 = row + px * 3
                if mode == 'add':
                    x = buf[b3] + int(tr * ta * kra + 0.5)
                    buf[b3] = 255 if x > 255 else x
                    x = buf[b3 + 1] + int(tg * ta * kga + 0.5)
                    buf[b3 + 1] = 255 if x > 255 else x
                    x = buf[b3 + 2] + int(tb * ta * kba + 0.5)
                    buf[b3 + 2] = 255 if x > 255 else x
                elif mode == 'alpha':
                    ia = 1.0 - ta * a * inv255
                    x = int(buf[b3] * ia + tr * ta * kra + 0.5)
                    buf[b3] = 0 if x < 0 else 255 if x > 255 else x
                    x = int(buf[b3 + 1] * ia + tg * ta * kga + 0.5)
                    buf[b3 + 1] = 0 if x < 0 else 255 if x > 255 else x
                    x = int(buf[b3 + 2] * ia + tb * ta * kba + 0.5)
                    buf[b3 + 2] = 0 if x < 0 else 255 if x > 255 else x
                else:
                    _blend_px(buf, b3, tr * cr * scale * inv255, tg * cg * scale * inv255, tb * cb * scale * inv255, ta * a * inv255, 'generic', triple)
            s += sx_
            t += tx_

def _fill_tri_tex(buf, w, h, pts, uvs, tex, cr, cg, cb, a, mode, triple, scale=1.0, wrap=False, vcolors=None):
    a = max(0.0, min(1.0, a))
    if a <= 0.0:
        return
    ((x0, y0), (x1, y1), (x2, y2)) = pts
    ((u0, v0), (u1, v1), (u2, v2)) = uvs
    if wrap:
        (bu, bv) = (math.floor(u0), math.floor(v0))
        (u0, u1, u2) = (u0 - bu, u1 - bu, u2 - bu)
        (v0, v1, v2) = (v0 - bv, v1 - bv, v2 - bv)
    det = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    if abs(det) < 1e-12:
        return
    inv_det = 1.0 / det
    positive = det > 0.0

    def edge_ok(ax, ay, bx, by):
        (dx, dy) = (bx - ax, by - ay)
        if positive:
            return dy < 0.0 or (dy == 0.0 and dx > 0.0)
        return dy > 0.0 or (dy == 0.0 and dx < 0.0)
    edge0_ok = edge_ok(x1, y1, x2, y2)
    edge1_ok = edge_ok(x2, y2, x0, y0)
    edge2_ok = edge_ok(x0, y0, x1, y1)
    if tex is not None:
        (tw, th, pix) = tex
    else:
        tw = th = 1
        pix = b'\xff\xff\xff\xff'
    if tw < 1 or th < 1:
        return
    minx = max(0, int(math.floor(min(x0, x1, x2))))
    maxx = min(w - 1, int(math.ceil(max(x0, x1, x2))) - 1)
    miny = max(0, int(math.floor(min(y0, y1, y2))))
    maxy = min(h - 1, int(math.ceil(max(y0, y1, y2))) - 1)
    if minx > maxx or miny > maxy:
        return
    for py in range(miny, maxy + 1):
        yc = py
        row = py * w
        for px in range(minx, maxx + 1):
            xc = px
            l0 = ((y1 - y2) * (xc - x2) + (x2 - x1) * (yc - y2)) * inv_det
            if l0 < -1e-09:
                continue
            l1 = ((y2 - y0) * (xc - x2) + (x0 - x2) * (yc - y2)) * inv_det
            if l1 < -1e-09:
                continue
            l2 = 1.0 - l0 - l1
            if l2 < -1e-09:
                continue
            if abs(l0) <= 1e-09 and (not edge0_ok):
                continue
            if abs(l1) <= 1e-09 and (not edge1_ok):
                continue
            if abs(l2) <= 1e-09 and (not edge2_ok):
                continue
            if vcolors is not None:
                cr = l0 * vcolors[0][0] + l1 * vcolors[1][0] + l2 * vcolors[2][0]
                cg = l0 * vcolors[0][1] + l1 * vcolors[1][1] + l2 * vcolors[2][1]
                cb = l0 * vcolors[0][2] + l1 * vcolors[1][2] + l2 * vcolors[2][2]
            u = l0 * u0 + l1 * u1 + l2 * u2
            v = l0 * v0 + l1 * v1 + l2 * v2
            if wrap:
                (u, v) = (_wrap01(u), _wrap01(v))
            else:
                if u < 0.0:
                    u = 0.0
                elif u > 0.999999:
                    u = 0.999999
                if v < 0.0:
                    v = 0.0
                elif v > 0.999999:
                    v = 0.999999
            if TEX_LINEAR:
                fx = u * tw - 0.5
                fy = v * th - 0.5
                ix0 = math.floor(fx)
                iy0 = math.floor(fy)
                axx = fx - ix0
                ayy = fy - iy0
                (ix0, iy0) = (int(ix0), int(iy0))
                if wrap:
                    ix0 %= tw
                    iy0 %= th
                    ix1 = (ix0 + 1) % tw
                    iy1 = (iy0 + 1) % th
                else:
                    (raw_ix0, raw_iy0) = (ix0, iy0)
                    ix0 = min(max(raw_ix0, 0), tw - 1)
                    iy0 = min(max(raw_iy0, 0), th - 1)
                    ix1 = min(max(raw_ix0 + 1, 0), tw - 1)
                    iy1 = min(max(raw_iy0 + 1, 0), th - 1)
                o00 = (iy0 * tw + ix0) * 4
                o10 = (iy0 * tw + ix1) * 4
                o01 = (iy1 * tw + ix0) * 4
                o11 = (iy1 * tw + ix1) * 4
                w00 = (1.0 - axx) * (1.0 - ayy)
                w10 = axx * (1.0 - ayy)
                w01 = (1.0 - axx) * ayy
                w11 = axx * ayy
                ta = (pix[o00 + 3] * w00 + pix[o10 + 3] * w10 + pix[o01 + 3] * w01 + pix[o11 + 3] * w11) / 255.0
                sr = (pix[o00 + 2] * w00 + pix[o10 + 2] * w10 + pix[o01 + 2] * w01 + pix[o11 + 2] * w11) * (cr * scale / 255.0)
                sg = (pix[o00 + 1] * w00 + pix[o10 + 1] * w10 + pix[o01 + 1] * w01 + pix[o11 + 1] * w11) * (cg * scale / 255.0)
                sb = (pix[o00] * w00 + pix[o10] * w10 + pix[o01] * w01 + pix[o11] * w11) * (cb * scale / 255.0)
            else:
                ix = min(max(int(u * tw), 0), tw - 1)
                iy = min(max(int(v * th), 0), th - 1)
                o = (iy * tw + ix) * 4
                ta = pix[o + 3] / 255.0
                sr = pix[o + 2] / 255.0 * cr * scale
                sg = pix[o + 1] / 255.0 * cg * scale
                sb = pix[o] / 255.0 * cb * scale
            aa = a * ta
            if aa <= 0.0:
                continue
            _blend_px(buf, (row + px) * 3, sr, sg, sb, aa, mode, triple)

def _fill_poly(buf, w, h, pts4, cr, cg, cb, a, mode, triple):
    _fill_quad_tex(buf, w, h, pts4, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)), _WHITE_TEX, cr, cg, cb, a, mode, triple, 1.0)

def _sheet_rect(layer_bits, frames_dim, frame):
    dim = int(frames_dim) or 1
    if dim < 1:
        dim = 1
    f = int(frame)
    if layer_bits & 64:
        c = f % dim
        r = f // dim % dim
        return (c / dim, (c + 1) / dim, r / dim, (r + 1) / dim)
    if layer_bits & 4096:
        c = f % dim
        return (c / dim, (c + 1) / dim, 0.0, 1.0)
    return (0.0, 1.0, 0.0, 1.0)

def _sheet_uv_base(layer_bits, frames_dim, frame):
    dim = int(frames_dim or 1)
    if dim < 1:
        dim = 1
    f = int(frame)
    if layer_bits & 64:
        step = 1.0 / dim
        return (f % dim * step, f // dim * step, step)
    if layer_bits & 4096:
        step = 1.0 / dim
        return (f % dim * step, 0.0, step)
    return (0.0, 0.0, 1.0)

def _dds_module():
    import dds_decoder
    return dds_decoder

def _note_missing_texture(sim, name):
    if not name:
        return
    acc = getattr(sim, 'missing_texture', None)
    if acc is None:
        acc = set()
        sim.missing_texture = acc
    acc.add(name)

def _tex_for(sim, name):
    if not name:
        return None
    cache = getattr(sim, '_tex_cache', None)
    if cache is None:
        cache = {}
        sim._tex_cache = cache
    if name in cache:
        return cache[name]
    tex = None
    for d in getattr(sim, 'tex_dirs', None) or []:
        p = os.path.join(d, name)
        if not os.path.isfile(p):
            continue
        try:
            info = _dds_module().decode_dds_file(p)
            lv = info['levels'][0]
            tex = (lv[0], lv[1], lv[2])
        except Exception:
            tex = None
        break
    if tex is None:
        _note_missing_texture(sim, name)
    cache[name] = tex
    return tex

def _dds_path_for(sim, name):
    if not name:
        return None
    cache = getattr(sim, '_dds_path_cache', None)
    if cache is None:
        cache = {}
        sim._dds_path_cache = cache
    if name in cache:
        return cache[name]
    path = None
    for d in getattr(sim, 'tex_dirs', None) or []:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            path = p
            break
    cache[name] = path
    return path

def _mesh_for(sim, name):
    if not name:
        return None
    cache = getattr(sim, '_mesh_cache', None)
    if cache is None:
        cache = {}
        sim._mesh_cache = cache
    if name in cache:
        return cache[name]
    hm = None
    for d in getattr(sim, 'mesh_dirs', None) or []:
        p = os.path.join(d, name)
        if not os.path.isfile(p):
            continue
        try:
            hm = host_mesh_mod.load(p)
        except Exception:
            hm = None
        break
    cache[name] = hm
    return hm

def _dirs_for(path_ptb, extra, subdirs=()):
    dirs = []
    for d in extra:
        if d:
            dirs.append(os.path.abspath(d))
    if path_ptb:
        base = os.path.dirname(os.path.abspath(path_ptb))
        dirs.append(base)
        dirs.append(os.path.dirname(base))
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    for s in subdirs:
        dirs.append(os.path.join(root, s))
    out = []
    for d in dirs:
        d = os.path.abspath(d)
        if d not in out and os.path.isdir(d):
            out.append(d)
    return out

def _mesh_dirs_for(path_ptb, extra):
    return _dirs_for(path_ptb, extra)

def _tex_dirs_for(path_ptb, extra):
    return _dirs_for(path_ptb, extra, ('textures',))
_AXIS_PLANE = {0: (1, 2), 1: (0, 2), 2: (0, 1)}

def axis_plane(axis_type):
    try:
        return _AXIS_PLANE.get(int(axis_type))
    except Exception:
        return None

def billboard_corners_3d(px, py, pz, hx, hy, rot16=0.0, axis_type=0):
    plane = axis_plane(axis_type)
    if plane is None:
        return None
    th = (rot16 or 0.0) * math.pi / 32768.0
    (cs, sn) = (math.cos(th), math.sin(th))
    (a0, a1) = (hx * cs, hx * sn)
    (b0, b1) = (-hy * sn, hy * cs)
    (rowp, rowq) = plane

    def corner(sa, sb):
        v = [px, py, pz]
        v[rowp] += sa * a0 + sb * b0
        v[rowq] += sa * a1 + sb * b1
        return (v[0], v[1], v[2])
    corners = (corner(-1.0, -1.0), corner(-1.0, 1.0), corner(1.0, 1.0), corner(1.0, -1.0))
    if axis_type == 1:
        return (corners[2], corners[3], corners[0], corners[1])
    return corners

def billboard_corners_camera_3d(px, py, pz, hx, hy, rot16, cam):
    yaw_e = -float(cam.yaw)
    a0 = (math.cos(yaw_e), 0.0, math.sin(yaw_e))
    b0 = (0.0, 1.0, 0.0)
    th = (rot16 or 0.0) * math.pi / 32768.0
    (cs, sn) = (math.cos(th), math.sin(th))
    a = tuple((hx * (cs * a0[i] - sn * b0[i]) for i in range(3)))
    b = tuple((hy * (sn * a0[i] + cs * b0[i]) for i in range(3)))

    def corner(sa, sb):
        return (px + sa * a[0] + sb * b[0], py + sa * a[1] + sb * b[1], pz + sa * a[2] + sb * b[2])
    return (corner(-1.0, -1.0), corner(-1.0, 1.0), corner(1.0, 1.0), corner(1.0, -1.0))
_WHITE_TEX = (1, 1, b'\xff\xff\xff\xff')

def _screen_quad(sx, sy, rx, ry, rot16=0.0):
    th = (rot16 or 0.0) * math.pi / 32768.0
    (cs, sn) = (math.cos(th), math.sin(th))
    (rx_, ry_) = (cs * rx, -sn * rx)
    (ux_, uy_) = (-sn * ry, -cs * ry)
    return ((sx - rx_ - ux_, sy - ry_ - uy_), (sx - rx_ + ux_, sy - ry_ + uy_), (sx + rx_ + ux_, sy + ry_ + uy_), (sx + rx_ - ux_, sy + ry_ - uy_))

def _screen_triangle(sx, sy, rx, ry, rot16=0.0):
    th = (rot16 or 0.0) * math.pi / 32768.0

    def at(kx, ky):
        return (sx + math.sin(th + kx) * rx, sy - math.sin(th + ky) * ry)
    return (at(math.radians(60.0), math.radians(-30.0)), at(math.radians(180.0), math.radians(90.0)), at(math.radians(-60.0), math.radians(-150.0)))

def _mat3_mul(a, b):
    return tuple((tuple((a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3))) for i in range(3)))

def _rot_x(t):
    (c, s) = (math.cos(t), math.sin(t))
    return ((1.0, 0.0, 0.0), (0.0, c, s), (0.0, -s, c))

def _rot_y(t):
    (c, s) = (math.cos(t), math.sin(t))
    return ((c, 0.0, -s), (0.0, 1.0, 0.0), (s, 0.0, c))

def _rot_z(t):
    (c, s) = (math.cos(t), math.sin(t))
    return ((c, s, 0.0), (-s, c, 0.0), (0.0, 0.0, 1.0))

def _rot_yaw_pitch_roll(yaw, pitch, roll):
    return _mat3_mul(_mat3_mul(_rot_y(yaw), _rot_x(pitch)), _rot_z(roll))

def _f32(v):
    import struct as _struct
    return _struct.unpack('<f', _struct.pack('<I', int(v) & 4294967295))[0]

def mesh_rotation(axis_type, rot_rad):
    try:
        at = int(axis_type)
    except Exception:
        at = 0
    if at == 0:
        return _rot_y(rot_rad + math.pi / 2.0)
    if at == 1:
        return _rot_x(rot_rad + math.pi / 2.0)
    if at == 2:
        return _rot_z(rot_rad)
    return None

def ribbon_quads(cam, w, h, st):
    ps = st.particles
    if not ps:
        return []
    effect = st.effect
    try:
        strips = int(_field(effect, 'lightning_segments', 0) or 0)
        width = float(_field(effect, 'lightning_width', 0.0) or 0.0)
        vscale = float(_field(effect, 'lightning_scale', 1.0) or 0.0)
        step = int(_field(effect, 'lightning_step', 0) or 0)
    except Exception:
        (strips, width, vscale, step) = (1, 0.0, 1.0, 0)
    if strips < 1:
        strips = 1
    if strips > 64:
        strips = 64
    if width <= 0.0:
        width = 0.25
    if step < 0:
        step = 0
    cam_pts = []
    for p in ps:
        (x, y, z) = _to_cam(cam, p.px, p.py, p.pz)
        cam_pts.append((x, y, z, p))
    out = []
    for si in range(strips):
        v_acc = 0.0
        counter = 0
        prev = None
        prev_pair = None
        for i in range(si, len(cam_pts), strips):
            (x, y, z, p) = cam_pts[i]
            if prev is None:
                prev = (x, y, z)
                continue
            if counter > 0:
                counter -= 1
                continue
            (dx, dy) = (x - prev[0], y - prev[1])
            dist = math.hypot(dx, dy)
            if dist <= 1e-09:
                continue
            v_acc += dist * vscale
            k = width / (dist + dist)
            pair = (x, y, z, (-dy * k, dx * k), v_acc)
            if prev_pair is not None:
                geom = _ribbon_quad_geom(cam, w, h, prev_pair, pair, p)
                if geom is not None:
                    out.append(geom)
            prev_pair = pair
            prev = (x, y, z)
            counter = step
    return out

def render_ribbons(buf, w, h, cam, st, mode, triple):
    n = 0
    for (pts, uvs, p) in ribbon_quads(cam, w, h, st):
        cc = max(0.0, min(1.0, p.a))
        if cc <= 0.0:
            continue
        cr = max(0.0, min(1.0, p.r))
        cg = max(0.0, min(1.0, p.g))
        cb = max(0.0, min(1.0, p.b))
        _fill_quad_tex(buf, w, h, pts, uvs, _WHITE_TEX, cr, cg, cb, cc, mode, triple, 1.0)
        n += 1
    return n

def _ribbon_quad_geom(cam, w, h, a, b, p):
    (ax, ay, az, aside, av) = a
    (bx, by, bz, bside, bv) = b
    if aside is None:
        return None
    if max(0.0, min(1.0, p.a)) <= 0.0:
        return None
    pts = ((ax - aside[0], ay - aside[1], az), (ax + aside[0], ay + aside[1], az), (bx + bside[0], by + bside[1], bz), (bx - bside[0], by - bside[1], bz))
    scr = tuple((_cam_to_screen(cam, vx, vy, vz, w, h) for (vx, vy, vz) in pts))
    uvs = ((1.0, av), (0.0, av), (0.0, bv), (1.0, bv))
    return (scr, uvs, p)

def _anim_note(sim, msg):
    acc = getattr(sim, 'anim_fallback', None)
    if acc is None:
        acc = set()
        sim.anim_fallback = acc
    acc.add(msg)

def _anim_for(sim, st):
    anim_name = getattr(st.effect, 'anim', '') or ''
    if not anim_name:
        return None
    mesh_name = getattr(st.effect, 'mesh', '') or ''
    key = (mesh_name, anim_name)
    cache = getattr(sim, '_anim_cache', None)
    if cache is None:
        cache = {}
        sim._anim_cache = cache
    if key in cache:
        return cache[key]
    mesh_path = anim_path = None
    dirs = (getattr(sim, 'mesh_dirs', None) or []) + (getattr(sim, 'tex_dirs', None) or [])
    for d in dirs:
        if mesh_path is None and mesh_name:
            p = os.path.join(d, mesh_name)
            if os.path.isfile(p):
                mesh_path = p
        if anim_path is None:
            p = os.path.join(d, anim_name)
            if os.path.isfile(p):
                anim_path = p
        if mesh_path and anim_path:
            break
    res = None
    if not mesh_name.lower().endswith('.bma'):
        _anim_note(sim, 'no-skeleton:%s' % (mesh_name or '?'))
    elif not anim_path:
        _anim_note(sim, 'missing-anim:%s' % anim_name)
    elif not mesh_path:
        _anim_note(sim, 'missing-mesh:%s' % mesh_name)
    else:
        try:
            import bma_model
            model = bma_model.Model(mesh_path)
            info = model.load_animation(anim_path)
            nb = int(info.get('bone_count', 0) or 0)
            if nb != int(model.nbone) or model.nbone <= 0:
                _anim_note(sim, 'bone-mismatch:%s(%d!=%d)' % (anim_name, nb, model.nbone))
            else:
                fc = int(info.get('frame_count', 1) or 1)
                res = (model, max(1, fc))
        except Exception as exc:
            _anim_note(sim, 'load-fail:%s(%s)' % (anim_name, exc))
    cache[key] = res
    return res

def _skinned_verts(sim, model, frame):
    cache = getattr(sim, '_skin_cache', None)
    if cache is None:
        cache = {}
        sim._skin_cache = cache
    key = (id(model), frame)
    hit = cache.get(key)
    if hit is None:
        (verts, _joints) = model.skin_frame(frame)
        hit = tuple(((float(v[0]), float(v[1]), float(v[2])) for v in verts))
        cache[key] = hit
    return hit
_MESH_LIGHT = (-0.5773502691896258, 0.5773502691896258, -0.5773502691896258)
_MESH_LIGHT_H = (-0.7071067811865476, 0.0, -0.7071067811865476)

def _mesh_shade(nx, ny, nz, c_diff, c_lum):
    ndl = max(nx * _MESH_LIGHT[0] + ny * _MESH_LIGHT[1] + nz * _MESH_LIGHT[2], 0.0)
    ndlh = max(nx * _MESH_LIGHT_H[0] + nz * _MESH_LIGHT_H[2], 0.0)
    v1y = min(ndlh, 1.0 - ndl)
    dark = min(ndl + v1y, 1.0)
    c28 = (dark * c_diff[0], dark * c_diff[1], dark * c_diff[2])
    v0w = max(1.0 - 2.0 * max(c28), 0.0)
    r = c_diff[0] * (ndl + v1y) + 0.4 * c_diff[0] * v0w
    g = c_diff[1] * (ndl + v1y) + 0.35 * c_diff[1] * v0w
    b = c_diff[2] * (ndl + v1y) + 0.3 * c_diff[2] * v0w
    luma = min(max(r + g + b, 1.0), 1.2)
    return (min(max(r * luma + c_lum[0], 0.0), 1.0), min(max(g * luma + c_lum[1], 0.0), 1.0), min(max(b * luma + c_lum[2], 0.0), 1.0))

def _sample_2d(tex, u, v, wrap=True):
    if tex is None:
        return (1.0, 1.0, 1.0)
    (tw, th, pix) = tex
    if tw < 1 or th < 1:
        return (1.0, 1.0, 1.0)
    if wrap:
        u -= math.floor(u)
        v -= math.floor(v)
    else:
        u = min(max(u, 0.0), 0.999999)
        v = min(max(v, 0.0), 0.999999)
    fx = u * tw - 0.5
    fy = v * th - 0.5
    ix0 = math.floor(fx)
    iy0 = math.floor(fy)
    axx = fx - ix0
    ayy = fy - iy0
    (ix0, iy0) = (int(ix0), int(iy0))
    if wrap:
        ix0 %= tw
        iy0 %= th
        ix1 = (ix0 + 1) % tw
        iy1 = (iy0 + 1) % th
    else:
        ix1 = min(ix0 + 1, tw - 1)
        iy1 = min(iy0 + 1, th - 1)
        ix0 = min(max(ix0, 0), tw - 1)
        iy0 = min(max(iy0, 0), th - 1)
    o00 = (iy0 * tw + ix0) * 4
    o10 = (iy0 * tw + ix1) * 4
    o01 = (iy1 * tw + ix0) * 4
    o11 = (iy1 * tw + ix1) * 4
    w00 = (1.0 - axx) * (1.0 - ayy)
    w10 = axx * (1.0 - ayy)
    w01 = (1.0 - axx) * ayy
    w11 = axx * ayy
    r = (pix[o00 + 2] * w00 + pix[o10 + 2] * w10 + pix[o01 + 2] * w01 + pix[o11 + 2] * w11) / 255.0
    g = (pix[o00 + 1] * w00 + pix[o10 + 1] * w10 + pix[o01 + 1] * w01 + pix[o11 + 1] * w11) / 255.0
    b = (pix[o00] * w00 + pix[o10] * w10 + pix[o01] * w01 + pix[o11] * w11) / 255.0
    return (r, g, b)

def _cube_for(sim, name):
    if not name:
        return None
    cache = getattr(sim, '_cube_cache', None)
    if cache is None:
        cache = {}
        sim._cube_cache = cache
    if name in cache:
        return cache[name]
    cube = None
    for d in getattr(sim, 'tex_dirs', None) or []:
        path = os.path.join(d, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'rb') as fh:
                info = _dds_module().decode_dds_cubemap(fh.read())
            cube = (info['w'], [info['faces'][i][0] for i in range(6)])
        except Exception:
            cube = None
        break
    cache[name] = cube
    return cube

def _sample_cube(cube, x, y, z):
    if cube is None:
        return (1.0, 1.0, 1.0)
    (ax, ay, az) = (abs(x), abs(y), abs(z))
    if ax >= ay and ax >= az:
        if x >= 0.0:
            (face, sc, tc) = (0, -z / ax, -y / ax)
        else:
            (face, sc, tc) = (1, z / ax, -y / ax)
    elif ay >= ax and ay >= az:
        if y >= 0.0:
            (face, sc, tc) = (2, x / ay, z / ay)
        else:
            (face, sc, tc) = (3, x / ay, -z / ay)
    elif z >= 0.0:
        (face, sc, tc) = (4, x / az, -y / az)
    else:
        (face, sc, tc) = (5, -x / az, -y / az)
    u = (sc + 1.0) * 0.5
    v = (tc + 1.0) * 0.5
    return _sample_2d(cube[1][face], u, v, wrap=False)

def _mesh_normals(hm, sx, sy, a00, a01, a02, a10, a11, a12, a20, a21, a22):
    nsx = 1.0 / sx if sx > 1e-09 else 0.0
    nsy = 1.0 / sy if sy > 1e-09 else 0.0
    nrm = getattr(hm, 'nrm', None)
    if not nrm or len(nrm) != len(getattr(hm, 'pos', ())):
        return [(0.0, 1.0, 0.0)] * len(getattr(hm, 'pos', ()))
    out = []
    for item in nrm:
        try:
            vals = tuple((float(v) for v in item))
        except Exception:
            vals = ()
        (nx, ny, nz) = (vals + (0.0, 1.0, 0.0))[:3] if len(vals) >= 2 else (0.0, 1.0, 0.0)
        (nx, ny, nz) = (nx * nsx, ny * nsy, nz * nsx)
        wx = nx * a00 + ny * a10 + nz * a20
        wy = nx * a01 + ny * a11 + nz * a21
        wz = nx * a02 + ny * a12 + nz * a22
        length = math.sqrt(wx * wx + wy * wy + wz * wz)
        if length > 1e-09:
            out.append((wx / length, wy / length, wz / length))
        else:
            out.append((0.0, 1.0, 0.0))
    return out

def mesh_triangles(sim, cam, w, h, st):
    missing = getattr(sim, 'missing_mesh', None)
    if missing is None:
        missing = set()
        sim.missing_mesh = missing
    name = getattr(st.effect, 'mesh', '') or ''
    hm = _mesh_for(sim, name)
    if hm is None:
        missing.add(name or '?')
        return []
    axis_type = _field(st.effect, 'axis_type', 0)
    axis_type = int(axis_type) if isinstance(axis_type, (int, float)) else 0
    tris = [t for sub in hm.subs for t in sub]
    uvs_all = getattr(hm, 'uv', None) or [(0.0, 0.0)] * len(hm.pos)
    rot_anim = None
    try:
        (ya, pit, rol) = (_f32(st.effect.f6432), _f32(st.effect.f6436), _f32(st.effect.f6440))
        if ya or pit or rol:
            rot_anim = _rot_yaw_pitch_roll(ya, pit, rol)
    except Exception:
        rot_anim = None
    fallback = getattr(sim, 'axis_fallback', None)
    if fallback is None:
        fallback = set()
        sim.axis_fallback = fallback
    anim = _anim_for(sim, st)
    escale = _type0_scale(st.effect, sim)
    zf = cam.zoom
    (hw, hh) = (w / 2.0, h / 2.0)
    (cy_, sy_) = (math.cos(cam.yaw), math.sin(cam.yaw))
    (cp_, sp_) = (math.cos(cam.pitch), math.sin(cam.pitch))
    (v00, v01) = (cy_, sy_ * sp_)
    (v10, v11) = (0.0, cp_)
    (v20, v21) = (sy_, -cy_ * sp_)
    (v02, v12, v22) = (-sy_ * cp_, sp_, cy_ * cp_)
    persp = _is_persp(cam)
    focal = _focal_px(cam, h) if persp else 0.0
    spec_texq = _tex_for(sim, getattr(hm, 'spec_tex', '') or '') if getattr(hm, 'spec_tex', '') else None
    env_cube = _cube_for(sim, getattr(hm, 'env_tex', '') or '')
    c_diff = getattr(hm, 'c_diff', (1.0, 1.0, 1.0))
    c_lum = getattr(hm, 'c_lum', (0.0, 0.0, 0.0))
    c_spec = getattr(hm, 'c_spec', (0.0, 0.0, 0.0))
    c_env = getattr(hm, 'c_env', (0.0, 0.0, 0.0))
    _ls = 1.0 / math.sqrt(3.0)
    lcx = -_ls * v00 + _ls * v10 + -_ls * v20
    lcy = -_ls * v01 + _ls * v11 + -_ls * v21
    lcz = -_ls * v02 + _ls * v12 + -_ls * v22
    out = []
    for p in st.particles:
        a = max(0.0, min(1.0, p.a))
        if a <= 0.0:
            continue
        th = (getattr(p, 'rot', 0.0) or 0.0) * math.pi / 32768.0
        R = mesh_rotation(axis_type, th)
        if R is None:
            fallback.add('type5-axis%d:%s' % (axis_type, getattr(st.effect, 'name', '?') or '?'))
            R = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        A = _mat3_mul(rot_anim, R) if rot_anim is not None else R
        (a00, a01, a02) = A[0]
        (a10, a11, a12) = A[1]
        (a20, a21, a22) = A[2]
        m00 = a00 * v00 + a01 * v10 + a02 * v20
        m01 = a00 * v01 + a01 * v11 + a02 * v21
        m10 = a10 * v00 + a11 * v10 + a12 * v20
        m11 = a10 * v01 + a11 * v11 + a12 * v21
        m20 = a20 * v00 + a21 * v10 + a22 * v20
        m21 = a20 * v01 + a21 * v11 + a22 * v21
        m02 = a00 * v02 + a01 * v12 + a02 * v22
        m12 = a10 * v02 + a11 * v12 + a12 * v22
        m22 = a20 * v02 + a21 * v12 + a22 * v22
        sx = escale * abs(p.size) / 512.0
        sy = escale * abs(getattr(p, 'size2', p.size)) / 512.0
        (cx, cy, depth) = _to_cam(cam, p.px, p.py, p.pz)
        pos_src = hm.pos
        if anim is not None:
            (model, fc) = anim
            fr = int((getattr(p, 'anim_rand', 0.0) or 0.0) * fc) % fc
            skinned = _skinned_verts(sim, model, fr)
            if len(skinned) == len(hm.pos):
                pos_src = skinned
            else:
                _anim_note(sim, 'vert-count:%s' % (getattr(st.effect, 'anim', '') or '?'))
        scr = []
        vcol = []
        nmat = _mesh_normals(hm, sx, sy, a00, a01, a02, a10, a11, a12, a20, a21, a22)
        pr = max(0.0, min(1.0, p.r))
        pg = max(0.0, min(1.0, p.g))
        pb = max(0.0, min(1.0, p.b))
        for (vi, (vx, vy, vz)) in enumerate(pos_src):
            ux = vx * sx
            uy = vy * sy
            uz = vz * sx
            x1 = ux * m00 + uy * m10 + uz * m20
            y1 = ux * m01 + uy * m11 + uz * m21
            z1 = ux * m02 + uy * m12 + uz * m22
            pcz = depth + z1
            if persp:
                s = focal / (pcz if pcz > Z_EPS else Z_EPS)
                scr.append((hw + (cx + x1) * s, hh - (cy + y1) * s))
            else:
                scr.append((hw + (cx + x1) * zf, hh - (cy + y1) * zf))
            (nx, ny, nz) = nmat[vi]
            base = _mesh_shade(nx, ny, nz, c_diff, c_lum)
            (ppx, ppy, ppz) = (cx + x1, cy + y1, pcz)
            plen = math.sqrt(ppx * ppx + ppy * ppy + ppz * ppz)
            if plen > 1e-09:
                (vcx, vcy, vcz) = (-ppx / plen, -ppy / plen, -ppz / plen)
            else:
                (vcx, vcy, vcz) = (0.0, 0.0, 1.0)
            ncx = nx * v00 + ny * v10 + nz * v20
            ncy = nx * v01 + ny * v11 + nz * v21
            ncz = nx * v02 + ny * v12 + nz * v22
            nlen = math.sqrt(ncx * ncx + ncy * ncy + ncz * ncz)
            if nlen > 1e-09:
                (ncx, ncy, ncz) = (ncx / nlen, ncy / nlen, ncz / nlen)
            hx = vcx + lcx
            hy = vcy + lcy
            hz = vcz + lcz
            hlen = math.sqrt(hx * hx + hy * hy + hz * hz)
            if hlen > 1e-09:
                (hx, hy, hz) = (hx / hlen, hy / hlen, hz / hlen)
            ndoth = max(ncx * hx + ncy * hy + ncz * hz, 0.0)
            lobe = ndoth * ndoth
            lobe = lobe * lobe * 1.5
            (u_s, v_s) = uvs_all[vi]
            spec_texel = _sample_2d(spec_texq, u_s, v_s, wrap=True)
            spec = (c_spec[0] * spec_texel[0] * lobe, c_spec[1] * spec_texel[1] * lobe, c_spec[2] * spec_texel[2] * lobe)
            vdn = vcx * ncx + vcy * ncy + vcz * ncz
            rx = -vcx + 2.0 * vdn * ncx
            ry = -vcy + 2.0 * vdn * ncy
            rz = -vcz + 2.0 * vdn * ncz
            env = _sample_cube(env_cube, rx, ry, rz)
            env_r = env[0] * c_env[0] * spec_texel[0]
            env_g = env[1] * c_env[1] * spec_texel[1]
            env_b = env[2] * c_env[2] * spec_texel[2]
            vcol.append((min(max(base[0] + spec[0] + env_r, 0.0), 1.0) * pr, min(max(base[1] + spec[1] + env_g, 0.0), 1.0) * pg, min(max(base[2] + spec[2] + env_b, 0.0), 1.0) * pb))
        for (ia, ib, ic) in tris:
            out.append((depth, (scr[ia], scr[ib], scr[ic]), (uvs_all[ia], uvs_all[ib], uvs_all[ic]), p, (vcol[ia], vcol[ib], vcol[ic])))
    return out

def render_mesh_particles(sim, cam, buf, w, h, blend='auto'):
    count = 0
    for st in sim.effects:
        if st.ptype != 5:
            continue
        triple = effect_blend(st)
        mode = blend if blend in ('add', 'alpha', 'generic') else _blend_mode(triple)
        texq = _tex_for(sim, getattr(st.effect, 'tex', '') or '') or _WHITE_TEX
        drawn = 0
        for (_depth, pts3, uvs3, p, vcol) in mesh_triangles(sim, cam, w, h, st):
            _fill_tri_tex(buf, w, h, pts3, uvs3, texq, max(0.0, min(1.0, p.r)), max(0.0, min(1.0, p.g)), max(0.0, min(1.0, p.b)), max(0.0, min(1.0, p.a)), mode, triple, 1.0, wrap=True, vcolors=vcol)
            drawn += 1
        if drawn:
            count += 1
    sim.mesh_instances = getattr(sim, 'mesh_instances', 0) + count
    return count

def collect_items(sim, cam, w, h, blend='auto', wire=False, draw_specials=True, make_buf=True):
    buf = bytearray(list(BG_RGB) * (w * h)) if make_buf else bytearray(list(BG_RGB))
    items = []
    specials = []
    axis_fb = getattr(sim, 'axis_fallback', None)
    if axis_fb is None:
        axis_fb = set()
        sim.axis_fallback = axis_fb
    for eff in sim.effects:
        if eff.ptype == 3:
            triple = effect_blend(eff)
            mode = blend if blend in ('add', 'alpha', 'generic') else _blend_mode(triple)
            if draw_specials and make_buf:
                render_ribbons(buf, w, h, cam, eff, mode, triple)
            else:
                for (pts, uvs, p) in ribbon_quads(cam, w, h, eff):
                    items.append((-1e+30, 'quad', pts, uvs, p, mode, triple, _WHITE_TEX, '', True))
    if getattr(sim, 'effects', None) and any((e.ptype == 5 for e in sim.effects)):
        if draw_specials and make_buf:
            specials.append(('mesh', None))
            render_mesh_particles(sim, cam, buf, w, h, blend)
        else:
            for eff in sim.effects:
                if eff.ptype != 5:
                    continue
                triple = effect_blend(eff)
                mode = blend if blend in ('add', 'alpha', 'generic') else _blend_mode(triple)
                tex_name = getattr(eff.effect, 'tex', '') or ''
                texq = _tex_for(sim, tex_name) or _WHITE_TEX
                for (depth, pts3, uvs3, p, vcol) in mesh_triangles(sim, cam, w, h, eff):
                    items.append((depth, 'tri', pts3, uvs3, p, mode, triple, texq, tex_name, True, vcol))
    for eff in sim.effects:
        if eff.ptype in (3, 5):
            continue
        triple = effect_blend(eff)
        mode = blend if blend in ('add', 'alpha', 'generic') else _blend_mode(triple)
        tex_name = getattr(eff.effect, 'tex', '') or ''
        tex = _tex_for(sim, tex_name)
        texq = tex if tex is not None else _WHITE_TEX
        layer_bits = int(getattr(eff, 'layer', 0) or 0)
        frames_dim = int(getattr(eff, 'frames_dim', 1) or 1)
        axis_type = _field(eff.effect, 'axis_type', 0)
        if not isinstance(axis_type, (int, float)):
            axis_type = 0
        axis_type = int(axis_type)
        boost = 1
        jitter = 0.0
        point_coeff = 1.0
        if eff.ptype == 2:
            point_coeff = 1.0 if layer_bits & 4096 else _effect_scale(sim) / 512.0 * 327.67
            try:
                boost = int(_field(eff.effect, 'render_boost', 1) or 1)
                jitter = float(_field(eff.effect, 'render_pos_jitter', 0.0) or 0.0)
            except Exception:
                (boost, jitter) = (1, 0.0)
            if boost < 1:
                boost = 1
            if boost > 128:
                boost = 128
        for p in eff.particles:
            if boost == 1 and jitter == 0.0:
                (sx, sy, depth) = project(cam, p, w, h)
                if eff.ptype == 1:
                    s_px = _px_per_unit(cam, w, h, depth)
                    es = _effect_scale(sim)
                    rx = es * abs(p.size) / 512.0 * ENGINE_SIZE_COEFF * s_px
                    ry = es * abs(getattr(p, 'size2', p.size)) / 512.0 * ENGINE_SIZE_COEFF * s_px
                    (ub, vb, stp) = _sheet_uv_base(layer_bits, frames_dim, p.frame)
                    uvs3 = ((ub - 0.5, vb + stp), (ub + 0.5, vb - stp), (ub + stp + 0.5, vb + stp))
                    items.append((depth, 'tri', _screen_triangle(sx, sy, rx, ry, p.rot), uvs3, p, mode, triple, texq, tex_name, False))
                    continue
                if eff.ptype == 4:
                    k = _type4_scale_factor(eff.effect, sim)
                    hxw = p.size / 512.0 * k
                    hyw = p.size2 / 512.0 * k
                    if axis_type == 3:
                        corners = billboard_corners_camera_3d(p.px, p.py, p.pz, hxw, hyw, p.rot, cam)
                    else:
                        corners = billboard_corners_3d(p.px, p.py, p.pz, hxw, hyw, p.rot, axis_type)
                    if corners is None:
                        axis_fb.add('%s:%s' % (getattr(eff.effect, 'name', '?') or '?', axis_type))
                        continue
                    else:
                        pts4 = []
                        for (cx_, cy_, cz_) in corners:
                            (vx_, vy_, vz_) = _to_cam(cam, cx_, cy_, cz_)
                            pts4.append(_cam_to_screen(cam, vx_, vy_, vz_, w, h))
                        (u0, u1, v0, v1) = _sheet_rect(layer_bits, frames_dim, p.frame)
                        uvs4 = ((u1, v1), (u1, v0), (u0, v0), (u0, v1))
                        items.append((depth, 'quad', tuple(pts4), uvs4, p, mode, triple, texq, tex_name, True))
                        continue
                if eff.ptype == 2:
                    hx = hy = 0.5 * point_diameter(p.size, point_coeff, _cam_dist(cam, p.px, p.py, p.pz))
                else:
                    s = _px_per_unit(cam, w, h, depth)
                    b = _type0_scale(eff.effect, sim)
                    hx = p.size / 512.0 * ENGINE_SIZE_COEFF * b * s
                    hy = p.size2 / 512.0 * ENGINE_SIZE_COEFF * b * s
                if eff.ptype == 2:
                    (u0, u1, v0, v1) = (0.0, 1.0, 0.0, 1.0)
                else:
                    (u0, u1, v0, v1) = _sheet_rect(layer_bits, frames_dim, p.frame)
                uvs4 = ((u1, v1), (u1, v0), (u0, v0), (u0, v1))
                items.append((depth, 'quad', _screen_quad(sx, sy, hx, hy, p.rot), uvs4, p, mode, triple, texq, tex_name, eff.ptype not in (1, 2)))
                continue
            if jitter:
                joffs = p.jit_off
                if joffs is None or len(joffs) != boost:
                    joffs = p.jit_off = _lcg_offsets(p.jit_seed, jitter, boost)
                    ptb_sim._note(sim, 'approx_notes', 'type2-address-seed')
            else:
                joffs = None
            for k in range(boost):
                if joffs is not None:
                    qx = p.px + joffs[k][0]
                    qy = p.py + joffs[k][1]
                    qz = p.pz + joffs[k][2]
                else:
                    (qx, qy, qz) = (p.px, p.py, p.pz)
                q = _PointProxy(p, qx, qy, qz)
                (sx, sy, depth) = project(cam, q, w, h)
                hx = 0.5 * point_diameter(q.size, point_coeff, _cam_dist(cam, qx, qy, qz))
                items.append((depth, 'quad', _screen_quad(sx, sy, hx, hx, 0.0), ((1.0, 1.0), (1.0, 0.0), (0.0, 0.0), (0.0, 1.0)), q, mode, triple, texq, tex_name, False))
    lines = []
    if wire:
        hm = getattr(sim, 'host_mesh', None)
        if hm is not None:
            proj = []
            for (x, y, z) in hm.pos:
                p = type('_P', (), {'px': x, 'py': y, 'pz': z})()
                (sx, sy, _d) = project(cam, p, w, h)
                proj.append((sx, sy))
            for (a_, b_) in hm.edges():
                (xa, ya) = proj[a_]
                (xb, yb) = proj[b_]
                lines.append((xa, ya, xb, yb))
                if make_buf:
                    _draw_line(buf, w, h, xa, ya, xb, yb, (70, 74, 96))
    items.sort(key=lambda t: t[0])
    return (buf, items, lines, specials)

def render_rgb(sim, cam, w, h, blend='auto', wire=False):
    (buf, items, _lines, _specials) = collect_items(sim, cam, w, h, blend, wire)
    for item in items:
        (_d, kind, pts4, uvs4, p, mode, triple, tex, _tex_name, wrap) = item
        a = max(0.0, min(1.0, p.a))
        if a <= 0.0:
            continue
        cr = max(0.0, min(1.0, p.r))
        cg = max(0.0, min(1.0, p.g))
        cb = max(0.0, min(1.0, p.b))
        if kind == 'tri':
            _fill_tri_tex(buf, w, h, pts4, uvs4, tex, cr, cg, cb, a, mode, triple, 1.0, wrap=wrap)
            continue
        _fill_quad_tex(buf, w, h, pts4, uvs4, tex, cr, cg, cb, a, mode, triple, 1.0, wrap=wrap)
    return buf

def png_bytes(w, h, rgb):
    import struct
    import zlib
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 4294967295)
    out = b'\x89PNG\r\n\x1a\n'
    out += chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
    out += chunk(b'IDAT', zlib.compress(bytes(raw), 6))
    out += chunk(b'IEND', b'')
    return out

def write_png(path, w, h, rgb):
    with open(path, 'wb') as f:
        f.write(png_bytes(w, h, rgb))

def runtime_diagnostics(sim):
    out = {}

    def add(kind, values):
        vals = [str(v) for v in values or ()]
        if vals:
            out.setdefault(kind, set()).update(vals)
    ptb = getattr(sim, 'ptb', None)
    for eff in getattr(ptb, 'effects', ()) or ():
        try:
            (_ok, approx, miss) = ptb_sim.scan_ids(eff)
        except Exception:
            (approx, miss) = ((), ())
        nm = getattr(eff, 'name', '?') or '?'
        add('APPROX', ['%s:0x%02X' % (nm, i) for i in sorted(approx)])
        add('MISSING', ['%s:0x%02X' % (nm, i) for i in sorted(miss)])
    add('APPROX', getattr(sim, 'approx_notes', ()))
    add('UNRESOLVED-CHILD', getattr(sim, 'unresolved', ()))
    add('NEEDS-MESH', getattr(sim, 'missing_mesh', ()))
    add('AXIS-FALLBACK', getattr(sim, 'axis_fallback', ()))
    add('ANIM-FALLBACK', getattr(sim, 'anim_fallback', ()))
    add('NEEDS-HOST', ['0x%02X' % i for i in sorted(getattr(sim, 'missing_host', ()) or ())])
    add('GPU-UNSUPPORTED', getattr(sim, 'gpu_unsupported', ()))
    add('MISSING-TEX', getattr(sim, 'missing_texture', ()))
    add('GUARD', getattr(sim, 'guard_notes', ()))
    return {k: sorted(v) for (k, v) in out.items()}

def format_diagnostics(sim):
    diag = runtime_diagnostics(sim)
    return ''.join(('   %s:%s' % (k, ','.join(diag[k])) for k in sorted(diag)))
