"""D3D9 固定管线后端（纯 ctypes，无编译产物）。

设计依据与验收分层见 `the specification` §9。要点：

* 引擎本身就是 D3D9（`editor_unpacked.exe.c`: `Direct3DCreate9(0x20)`），
  状态映射是**恒等**的：`particle_blend[0..2]` -> `SetRenderState(171/19/20)`，
  与 `ptb-format.md` §11.7 的 `vtable[57] = IDirect3DDevice9::SetRenderState` 对应。
* 顶点是预变换的屏幕坐标：`D3DFVF_XYZRHW|DIFFUSE|TEX1`（0x144，28 B）。
* 渲染到离屏 RT 纹理，再用 `GetRenderTargetData` 回读，最后交给 Tk 上屏。

COM 调用走"vtable 索引取函数指针"，不手写 119 项结构体；索引与 §11.7 的
字节偏移一致（例如 `SetRenderState` = 第 57 项 / 228 B）。

本模块只做"能画"这一层；把它接到播放器是下一步（§9.5 L4）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import sys

# --- 常量（d3d9types.h） ---------------------------------------------------
D3D_SDK_VERSION = 32
D3DADAPTER_DEFAULT = 0
D3DDEVTYPE_HAL = 1
D3DCREATE_FPU_PRESERVE = 0x00000002
D3DCREATE_SOFTWARE_VERTEXPROCESSING = 0x00000020
D3DCREATE_HARDWARE_VERTEXPROCESSING = 0x00000040
D3DCREATE_MIXED_VERTEXPROCESSING = 0x00000010
D3DSWAPEFFECT_DISCARD = 1
D3DFMT_UNKNOWN = 0
D3DFMT_A8R8G8B8 = 21
D3DFMT_X8R8G8B8 = 22
D3DPOOL_DEFAULT = 0
D3DPOOL_SYSTEMMEM = 2
D3DUSAGE_RENDERTARGET = 0x00000001
D3DMULTISAMPLE_NONE = 0
D3DPRESENT_INTERVAL_IMMEDIATE = 0x80000000
D3DCLEAR_TARGET = 0x00000001
D3DCLEAR_ZBUFFER = 0x00000002
D3DFVF_XYZRHW = 0x004
D3DFVF_DIFFUSE = 0x040
D3DFVF_TEX1 = 0x100
D3DFVF_TLVERTEX = D3DFVF_XYZRHW | D3DFVF_DIFFUSE | D3DFVF_TEX1

D3DPT_POINTLIST = 1
D3DPT_TRIANGLELIST = 4
D3DPT_LINESTRIP = 3
D3DPT_TRIANGLESTRIP = 5
D3DPT_TRIANGLEFAN = 6
D3DPT_LINELIST = 2

# D3DRS（与 ptb-format.md §11.7 的 particle_blend 三元组同源）
D3DRS_ALPHABLENDENABLE = 27
D3DRS_SRCBLEND = 19
D3DRS_DESTBLEND = 20
D3DRS_BLENDOP = 171
D3DRS_LIGHTING = 137
D3DRS_ZENABLE = 7
D3DRS_CULLMODE = 22
D3DRS_POINTSPRITEENABLE = 156
D3DRS_POINTSCALEENABLE = 157
D3DRS_POINTSIZE = 154

D3DCULL_NONE = 1

# D3DTSS（纹理阶段）
D3DTSS_COLOROP = 1
D3DTSS_COLORARG1 = 2
D3DTSS_COLORARG2 = 3
D3DTSS_ALPHAOP = 4
D3DTSS_ALPHAARG1 = 5
D3DTSS_ALPHAARG2 = 6
D3DTOP_DISABLE = 1
D3DTOP_SELECTARG1 = 2
D3DTOP_MODULATE = 4
D3DTA_DIFFUSE = 0
D3DTA_TEXTURE = 2

# D3DSAMP
# 注意：D3D9 的枚举是 ADDRESSU=1 / ADDRESSV=2 / ADDRESSW=3 / BORDERCOLOR=4 /
# **MAGFILTER=5 / MINFILTER=6 / MIPFILTER=7** / MIPMAPLODBIAS=8 / MAXMIPLEVEL=9 /
# MAXANISOTROPY=10（2026-11-20 对照 `engine-routine` 的 `(5,1),(6,1),(7,1)` 与
# `engine-routine` 的 `(5,..),(6,..),(10,..)` 顺序确认；此前本文件把 5/6 写反了）
D3DSAMP_ADDRESSU = 1
D3DSAMP_ADDRESSV = 2
D3DSAMP_ADDRESSW = 3
D3DSAMP_MAGFILTER = 5
D3DSAMP_MINFILTER = 6
D3DSAMP_MIPFILTER = 7
D3DSAMP_MAXANISOTROPY = 10
D3DTADDRESS_WRAP = 1
D3DTADDRESS_CLAMP = 3
D3DTEXF_NONE = 0
D3DTEXF_POINT = 1
D3DTEXF_LINEAR = 2

S_OK = 0


class D3DPRESENT_PARAMETERS(ctypes.Structure):
    _fields_ = [
        ("BackBufferWidth", ctypes.c_uint),
        ("BackBufferHeight", ctypes.c_uint),
        ("BackBufferFormat", ctypes.c_uint),
        ("BackBufferCount", ctypes.c_uint),
        ("MultiSampleType", ctypes.c_uint),
        ("MultiSampleQuality", ctypes.c_uint),
        ("SwapEffect", ctypes.c_uint),
        ("hDeviceWindow", ctypes.c_void_p),
        ("Windowed", ctypes.c_int),
        ("EnableAutoDepthStencil", ctypes.c_int),
        ("AutoDepthStencilFormat", ctypes.c_uint),
        ("Flags", ctypes.c_uint),
        ("FullScreen_RefreshRateInHz", ctypes.c_uint),
        ("PresentationInterval", ctypes.c_uint),
    ]


class D3DPRESENT_PARAMETERS_PACK4(D3DPRESENT_PARAMETERS):
    _pack_ = 4


class D3DLOCKED_RECT(ctypes.Structure):
    _fields_ = [("Pitch", ctypes.c_int), ("pBits", ctypes.c_void_p)]


#: vtable 索引（IDirect3DDevice9 / IDirect3D9 / IDirect3DTexture9 / IDirect3DSurface9）
VT_CREATE_DEVICE = 16          # IDirect3D9::CreateDevice
VT_RESET = 16                  # IDirect3DDevice9::Reset（同一数字、不同接口）
VT_PRESENT = 17                # IDirect3DDevice9::Present
VT_CREATE_TEXTURE = 23
VT_GET_RENDER_TARGET_DATA = 32
VT_CREATE_OFFSCREEN_PLAIN_SURFACE = 36
VT_SET_RENDER_TARGET = 37
VT_BEGIN_SCENE = 41
VT_END_SCENE = 42
VT_CLEAR = 43
VT_SET_VIEWPORT = 47
VT_SET_RENDER_STATE = 57
VT_SET_TEXTURE = 65
VT_SET_TEXTURE_STAGE_STATE = 67
VT_SET_SAMPLER_STATE = 69
VT_DRAW_PRIMITIVE_UP = 83
VT_SET_FVF = 89
# IDirect3DTexture9 = IUnknown(0-2) + IDirect3DResource9(3-10) + IDirect3DBaseTexture9(11-16)
VT_TEX_GET_LEVEL_DESC = 17
VT_GET_SURFACE_LEVEL = 18
VT_TEX_LOCK_RECT = 19
VT_TEX_UNLOCK_RECT = 20
# IDirect3DSurface9 = IUnknown(0-2) + IDirect3DResource9(3-10)
VT_SURF_GET_DESC = 12
VT_SURF_LOCK_RECT = 13
VT_SURF_UNLOCK_RECT = 14
VT_RELEASE = 2               # IUnknown

_proto_cache: dict = {}


def _fn(obj: int, index: int, argtypes, restype=ctypes.c_long):
    """按 vtable 索引取方法，返回可调用对象（第一个参数是对象指针）。"""
    lp_vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]
    addr = ctypes.cast(lp_vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    key = (addr, index)
    f = _proto_cache.get(key)
    if f is None:
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        f = proto(addr)
        _proto_cache[key] = f
    return f


def _call(obj: int, index: int, argtypes, *args, restype=ctypes.c_long):
    return _fn(obj, index, argtypes, restype)(obj, *args)


def _check(hr: int, what: str) -> None:
    if hr != S_OK:
        raise OSError("D3D9 %s 失败: HRESULT 0x%08X" % (what, hr & 0xFFFFFFFF))


def _default_dll() -> str:
    """默认用系统 d3d9.dll；`PS_VIEWER_D3D9_DLL` 可指定游戏目录那份 DXVK。"""
    return os.environ.get("PS_VIEWER_D3D9_DLL") or "d3d9.dll"


class D3D9Offscreen:
    """离屏 D3D9 设备：渲染到 RT 纹理，回读成 RGB bytes。"""

    def __init__(self, width: int, height: int, dll_path: str | None = None,
                 hwnd: int | None = None):
        self.width = int(width)
        self.height = int(height)
        self.dll_path = dll_path or _default_dll()
        self._d3d9 = ctypes.WinDLL(self.dll_path)
        self._d3d9.Direct3DCreate9.restype = ctypes.c_void_p
        self._d3d9.Direct3DCreate9.argtypes = [ctypes.c_uint]
        self.d3d = self._d3d9.Direct3DCreate9(D3D_SDK_VERSION)
        if not self.d3d:
            raise OSError("Direct3DCreate9(%d) 返回空指针：%s" % (D3D_SDK_VERSION, self.dll_path))
        self.hwnd = hwnd or ctypes.windll.user32.GetDesktopWindow()
        self.dev = None
        self.pp_cls = "?"
        try:
            self._create_device()
            self._make_targets()
        except BaseException:
            # 构造中途失败也必须回滚已创建的 device/RT，否则每次失败都泄漏。
            try:
                self.release()
            except Exception:
                pass
            raise

    # -- 设备 -------------------------------------------------------------
    def _create_device(self) -> None:
        # 顶点处理：**硬件优先**。我们的顶点全是预变换的 `XYZRHW`，两种模式结果相同，
        # 但 `SOFTWARE` 走软件顶点管线：type 5 网格实例 6144 个三角形实测
        # 8.57 ms -> 1.44 ms（含回读，560x420，2026-11-19）。失败就依次降级并**记下来**。
        last = None
        for vp, vp_name in ((D3DCREATE_HARDWARE_VERTEXPROCESSING, "HARDWARE"),
                            (D3DCREATE_MIXED_VERTEXPROCESSING, "MIXED"),
                            (D3DCREATE_SOFTWARE_VERTEXPROCESSING, "SOFTWARE")):
            flags = vp | D3DCREATE_FPU_PRESERVE
            # 结构体对齐实测校准：`D3DPRESENT_PARAMETERS` 里 HWND 是 8 字节，
            # 4 字节 pack 与自然对齐在 64 位下偏移不同，以 CreateDevice 返回 S_OK 为准。
            for cls in (D3DPRESENT_PARAMETERS_PACK4, D3DPRESENT_PARAMETERS):
                pp = cls()
                pp.BackBufferWidth = 16
                pp.BackBufferHeight = 16
                pp.BackBufferFormat = D3DFMT_X8R8G8B8
                pp.BackBufferCount = 1
                pp.MultiSampleType = D3DMULTISAMPLE_NONE
                pp.MultiSampleQuality = 0
                pp.SwapEffect = D3DSWAPEFFECT_DISCARD
                pp.hDeviceWindow = self.hwnd
                pp.Windowed = 1
                pp.EnableAutoDepthStencil = 0
                pp.AutoDepthStencilFormat = D3DFMT_UNKNOWN
                pp.Flags = 0
                pp.FullScreen_RefreshRateInHz = 0
                pp.PresentationInterval = D3DPRESENT_INTERVAL_IMMEDIATE
                dev = ctypes.c_void_p()
                try:
                    hr = _call(self.d3d, VT_CREATE_DEVICE,
                               [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                                ctypes.POINTER(cls), ctypes.POINTER(ctypes.c_void_p)],
                               D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, self.hwnd, flags,
                               ctypes.byref(pp), ctypes.byref(dev))
                except (TypeError, OSError) as exc:
                    last = ("%s" % exc)
                    continue
                last = hr
                if hr == S_OK:
                    self.dev = dev
                    self.pp_cls = cls.__name__
                    self.vp_mode = vp_name
                    return
        raise OSError("CreateDevice 失败（顶点处理与结构体对齐的组合都试过了），"
                      "最后结果 %r" % (last,))

    def _make_targets(self) -> None:
        self.rt_tex = ctypes.c_void_p()
        # CreateTexture(Width, Height, Levels, Usage, Format, Pool, ppTexture, pSharedHandle)
        _check(_call(self.dev, VT_CREATE_TEXTURE,
                     [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                      ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.c_void_p],
                     self.width, self.height, 1, D3DUSAGE_RENDERTARGET,
                     D3DFMT_A8R8G8B8, D3DPOOL_DEFAULT, ctypes.byref(self.rt_tex), None),
               "CreateTexture(RT)")
        self.rt_surf = ctypes.c_void_p()
        _check(_call(self.rt_tex, VT_GET_SURFACE_LEVEL,
                     [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                     0, ctypes.byref(self.rt_surf)), "GetSurfaceLevel")
        _check(_call(self.dev, VT_SET_RENDER_TARGET,
                     [ctypes.c_uint, ctypes.c_void_p], 0, self.rt_surf),
               "SetRenderTarget")
        self.sys_surf = ctypes.c_void_p()
        # CreateOffscreenPlainSurface(Width, Height, Format, Pool, ppSurface, pSharedHandle)
        # 格式必须与渲染目标**完全一致**（A8R8G8B8 vs X8R8G8B8 会被 GetRenderTargetData 拒掉）
        _check(_call(self.dev, VT_CREATE_OFFSCREEN_PLAIN_SURFACE,
                     [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                      ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p],
                     self.width, self.height, D3DFMT_A8R8G8B8, D3DPOOL_SYSTEMMEM,
                     ctypes.byref(self.sys_surf), None), "CreateOffscreenPlainSurface")
        vp = (ctypes.c_uint * 6)(0, 0, self.width, self.height, 0, 1)
        _check(_call(self.dev, VT_SET_VIEWPORT, [ctypes.POINTER(ctypes.c_uint)],
                     ctypes.cast(vp, ctypes.POINTER(ctypes.c_uint))), "SetViewport")
        # 固定管线默认关了光照、关 z；剪裁模式无所谓（顶点是屏幕坐标）
        for state, value in ((D3DRS_ZENABLE, 0), (D3DRS_LIGHTING, 0),
                             (D3DRS_CULLMODE, D3DCULL_NONE),
                             (D3DRS_ALPHABLENDENABLE, 1)):
            self.set_render_state(state, value)
        _check(_call(self.dev, VT_SET_FVF, [ctypes.c_uint], D3DFVF_TLVERTEX), "SetFVF")

    # -- 状态 -------------------------------------------------------------
    def resize(self, width: int, height: int) -> None:
        """改尺寸：只重建渲染目标与系统内存面，不 Reset 设备（Reset 会丢全部资源）。"""
        width, height = int(width), int(height)
        if (width, height) == (self.width, self.height):
            return
        _call(self.dev, VT_SET_RENDER_TARGET, [ctypes.c_uint, ctypes.c_void_p], 0, None)
        for attr in ("sys_surf", "rt_surf", "rt_tex"):
            obj = getattr(self, attr, None)
            if obj:
                _call(obj, VT_RELEASE, [], restype=ctypes.c_ulong)
                setattr(self, attr, None)
        self.width, self.height = width, height
        self._make_targets()

    def set_render_state(self, state: int, value: int) -> None:
        _check(_call(self.dev, VT_SET_RENDER_STATE,
                     [ctypes.c_uint, ctypes.c_uint], state, value), "SetRenderState(%d)" % state)

    def set_blend(self, blend) -> None:
        """`particle_blend[0..2]` = (BLENDOP, SRCBLEND, DESTBLEND)，恒等映射。"""
        op, src, dst = blend
        self.set_render_state(D3DRS_ALPHABLENDENABLE, 1)
        self.set_render_state(D3DRS_BLENDOP, int(op))
        self.set_render_state(D3DRS_SRCBLEND, int(src))
        self.set_render_state(D3DRS_DESTBLEND, int(dst))

    def set_stage_modulate(self) -> None:
        """固定管线纹理阶段：颜色/alpha 都是 texture * diffuse。"""
        self.set_texture_stage_state(D3DTSS_COLOROP, D3DTOP_MODULATE)
        self.set_texture_stage_state(D3DTSS_COLORARG1, D3DTA_TEXTURE)
        self.set_texture_stage_state(D3DTSS_COLORARG2, D3DTA_DIFFUSE)
        self.set_texture_stage_state(D3DTSS_ALPHAOP, D3DTOP_MODULATE)
        self.set_texture_stage_state(D3DTSS_ALPHAARG1, D3DTA_TEXTURE)
        self.set_texture_stage_state(D3DTSS_ALPHAARG2, D3DTA_DIFFUSE)

    def set_texture_stage_state(self, kind: int, value: int, stage: int = 0) -> None:        _check(_call(self.dev, VT_SET_TEXTURE_STAGE_STATE,
                     [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], stage, kind, value),
               "SetTextureStageState(%d)" % kind)

    def set_sampler_state(self, kind: int, value: int, stage: int = 0) -> None:
        _check(_call(self.dev, VT_SET_SAMPLER_STATE,
                     [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint], stage, kind, value),
               "SetSamplerState(%d)" % kind)

    def set_sampler_wrap_linear(self, stage: int = 0, linear: bool = True,
                                wrap: bool = True) -> None:
        """引擎的采样器状态（§9.9 与 §9.11.4）。

        * ADDRESSU/V/W：`wrap=True` → `D3DTADDRESS_WRAP`(1)；`wrap=False` → `D3DTADDRESS_CLAMP`(3)。
          引擎按 effect 类型分：类型 1/2（sprite-sheet）用 CLAMP（`0x81016f`/`0x80b720` 传 3），
          类型 3/4/5/6（几何体，UV 会超过 1）用 WRAP（`0x80d698`/`0x80c041` 传 1）；
        * MAG/MIN = `D3DTEXF_LINEAR`、MIP = `D3DTEXF_NONE`
          （`engine-routine` 质量档 `DAT_00ff78ac` = 0 → `case 0`；类型 5 直设的是 LINEAR，
          播放器保留 NONE 以与只采 level 0 的 CPU 光栅一致，见 §9.11.9）。
        """
        filt = D3DTEXF_LINEAR if linear else D3DTEXF_POINT
        addr = D3DTADDRESS_WRAP if wrap else D3DTADDRESS_CLAMP
        self.set_sampler_state(D3DSAMP_ADDRESSU, addr, stage)
        self.set_sampler_state(D3DSAMP_ADDRESSV, addr, stage)
        self.set_sampler_state(D3DSAMP_ADDRESSW, addr, stage)
        self.set_sampler_state(D3DSAMP_MAGFILTER, filt, stage)
        self.set_sampler_state(D3DSAMP_MINFILTER, filt, stage)
        self.set_sampler_state(D3DSAMP_MIPFILTER, D3DTEXF_NONE, stage)

    def set_texture(self, tex, stage: int = 0) -> None:
        _check(_call(self.dev, VT_SET_TEXTURE, [ctypes.c_uint, ctypes.c_void_p],
                     stage, tex), "SetTexture")

    # -- 贴图 -------------------------------------------------------------
    def load_dds(self, data: bytes):
        """DDS 原始字节 -> IDirect3DTexture9*（走 D3DX9_43，mip 由 D3DX 处理）。"""
        if not hasattr(self, "_d3dx"):
            self._d3dx = ctypes.WinDLL(os.environ.get("PS_VIEWER_D3DX_DLL")
                                       or "d3dx9_43.dll")
            self._d3dx.D3DXCreateTextureFromFileInMemory.restype = ctypes.c_long
            self._d3dx.D3DXCreateTextureFromFileInMemory.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                ctypes.POINTER(ctypes.c_void_p)]
        buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
        tex = ctypes.c_void_p()
        hr = self._d3dx.D3DXCreateTextureFromFileInMemory(
            self.dev, ctypes.cast(buf, ctypes.c_void_p), len(data), ctypes.byref(tex))
        _check(hr, "D3DXCreateTextureFromFileInMemory")
        return tex

    # -- 几何 -------------------------------------------------------------
    def make_quad(self, x0: float, y0: float, x1: float, y1: float,
                  u0: float = 0.0, v0: float = 0.0, u1: float = 1.0,
                  v1: float = 1.0, color: int = 0xFFFFFFFF) -> bytes:
        """一个轴对齐四边形（TRIANGLESTRIP，4 顶点）。屏幕坐标 = 像素边界。"""
        v = []
        for (x, y, u, vv) in ((x0, y0, u0, v0), (x1, y0, u1, v0),
                              (x0, y1, u0, v1), (x1, y1, u1, v1)):
            v.append(struct.pack("<4fI2f", x, y, 0.0, 1.0, color, u, vv))
        return b"".join(v)

    # -- 帧 ---------------------------------------------------------------
    def begin(self, r: float = 0.0, g: float = 0.0, b: float = 0.0, a: float = 1.0) -> None:
        _check(_call(self.dev, VT_BEGIN_SCENE, []), "BeginScene")
        _check(_call(self.dev, VT_CLEAR, [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                                          ctypes.c_uint, ctypes.c_float, ctypes.c_uint],
                     0, None, D3DCLEAR_TARGET, _argb(r, g, b), ctypes.c_float(a), 0),
               "Clear")

    def end(self) -> None:
        _check(_call(self.dev, VT_END_SCENE, []), "EndScene")

    def draw_primitive_up(self, prim: int, verts: bytes, stride: int = 28) -> None:
        """`DrawPrimitiveUP(PrimitiveType, PrimitiveCount, pData, Stride)`。

        ⚠️ 第二个参数是**图元个数**不是顶点数：POINTLIST/顶点数、LINELIST/线数、
        TRIANGLELIST/三角形数、TRIANGLESTRIP/FAN = 顶点数−2。按顶点数传会让驱动
        越界读顶点缓冲（几何跑到四边形外，且不同次调用的结果还不稳定）。
        """
        nv = len(verts) // stride
        if prim == D3DPT_POINTLIST:
            count = nv
        elif prim == D3DPT_LINELIST:
            count = nv // 2
        elif prim == D3DPT_LINESTRIP:
            count = max(0, nv - 1)
        elif prim == D3DPT_TRIANGLELIST:
            count = nv // 3
        elif prim in (D3DPT_TRIANGLESTRIP, D3DPT_TRIANGLEFAN):
            count = max(0, nv - 2)
        else:
            raise ValueError("未知 D3DPRIMITIVETYPE: %d" % prim)
        if count <= 0:
            return
        buf = (ctypes.c_char * len(verts)).from_buffer_copy(verts)
        _check(_call(self.dev, VT_DRAW_PRIMITIVE_UP,
                     [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint],
                     prim, count, ctypes.cast(buf, ctypes.c_void_p), stride),
               "DrawPrimitiveUP")

    def read_rgb(self) -> bytes:
        """把 RT 回读成 RGB bytes（行序自上而下，与 Tk/PNG 一致）。"""
        _check(_call(self.dev, VT_GET_RENDER_TARGET_DATA,
                     [ctypes.c_void_p, ctypes.c_void_p], self.rt_surf, self.sys_surf),
               "GetRenderTargetData")
        rect = None
        lr = D3DLOCKED_RECT()
        # IDirect3DSurface9::LockRect(pLockedRect, pRect, Flags) —— 锁定结构在**前**
        _check(_call(self.sys_surf, VT_SURF_LOCK_RECT,
                     [ctypes.POINTER(D3DLOCKED_RECT), ctypes.c_void_p, ctypes.c_uint],
                     ctypes.byref(lr), rect, 0), "LockRect")
        try:
            pitch = lr.Pitch
            w4 = self.width * 4
            if pitch == w4:
                src = ctypes.string_at(lr.pBits, w4 * self.height)
            else:
                raw = ctypes.string_at(lr.pBits, pitch * self.height)
                src = b"".join(raw[y * pitch:y * pitch + w4] for y in range(self.height))
        finally:
            _check(_call(self.sys_surf, VT_SURF_UNLOCK_RECT, []), "UnlockRect")
        # 逐像素 BGRA->RGB 用步长切片（C 层三次扫描）；纯 Python 循环在 1100x688 上要 120 ms
        out = bytearray(self.width * self.height * 3)
        out[0::3] = src[2::4]
        out[1::3] = src[1::4]
        out[2::3] = src[0::4]
        return bytes(out)

    def release(self) -> None:
        errors = []
        for p in ("sys_surf", "rt_surf", "rt_tex", "dev", "d3d"):
            obj = getattr(self, p, None)
            if obj:
                try:
                    _call(obj, VT_RELEASE, [], restype=ctypes.c_ulong)
                except Exception as exc:
                    errors.append(exc)
                setattr(self, p, None)
        self.release_errors = [repr(exc) for exc in errors]
        if errors:
            raise errors[0]


# ---------------------------------------------------------------- 直接呈现
class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint),
                ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p), ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p), ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p), ("hIconSm", ctypes.c_void_p)]


_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_void_p, ctypes.c_uint,
                              ctypes.c_void_p, ctypes.c_void_p)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
# 64 位必须声明 restype，否则句柄被截断成 c_int（踩过）
_kernel32.GetModuleHandleW.restype = ctypes.c_void_p
_kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
_user32.RegisterClassExW.restype = ctypes.c_ushort
_user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
_user32.DestroyWindow.restype = ctypes.c_int
_user32.DestroyWindow.argtypes = [ctypes.c_void_p]
_user32.GetParent.restype = ctypes.c_void_p
_user32.GetParent.argtypes = [ctypes.c_void_p]
_user32.GetDC.restype = ctypes.c_void_p
_user32.GetDC.argtypes = [ctypes.c_void_p]
_user32.ReleaseDC.restype = ctypes.c_int
_user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.CreateWindowExW.restype = ctypes.c_void_p
_user32.CreateWindowExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                    ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
_user32.DefWindowProcW.restype = _LRESULT
_user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_void_p, ctypes.c_void_p]
_user32.SetParent.restype = ctypes.c_void_p
_user32.SetParent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.MoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int]
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]

WM_NCHITTEST = 0x0084
WM_ERASEBKGND = 0x0014
HTTRANSPARENT = -1
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000

_wndproc_keepalive = []


def _present_wndproc(hwnd, msg, wparam, lparam):
    """鼠标穿透：`WM_NCHITTEST` 回 `HTTRANSPARENT`，点击落到下面的 Tk canvas。

    （`WS_EX_TRANSPARENT` 只管绘制顺序，不管输入 —— spec §10.2 最初写成它，已更正。）
    """
    if msg == WM_NCHITTEST:
        return HTTRANSPARENT
    if msg == WM_ERASEBKGND:
        return 1
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


class DeviceLost(RuntimeError):
    """D3D9 设备丢失（`Present` 返回 `D3DERR_DEVICELOST`）。调用方必须显式处理。"""


class D3D9Present:
    """把 D3D9 swap chain 挂到父窗口（Tk 控件）里，`Present` 直接上屏。

    与 `D3D9Offscreen` 同接口（begin/end/set_*/draw_primitive_up），区别只在于
    目标窗口和"不回读"。设计见 spec §10。
    """

    _class_ready = False

    def __init__(self, parent_hwnd: int, width: int, height: int,
                 dll_path: str | None = None):
        self.width = int(width)
        self.height = int(height)
        self.parent_hwnd = int(parent_hwnd)
        self.dll_path = dll_path or _default_dll()
        self._ensure_class()
        hinst = _kernel32.GetModuleHandleW(None)
        self.hwnd = _user32.CreateWindowExW(
            WS_EX_TRANSPARENT, "PTBViewerPresent", "ptb-present",
            WS_CHILD | WS_VISIBLE, 0, 0, self.width, self.height,
            ctypes.c_void_p(self.parent_hwnd), None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败: %d" % ctypes.get_last_error())
        _user32.SetParent(ctypes.c_void_p(self.hwnd), ctypes.c_void_p(self.parent_hwnd))
        self.dev = None
        self.d3d = None
        self.pp_cls = "?"
        try:
            self._d3d9 = ctypes.WinDLL(self.dll_path)
            self._d3d9.Direct3DCreate9.restype = ctypes.c_void_p
            self._d3d9.Direct3DCreate9.argtypes = [ctypes.c_uint]
            self.d3d = self._d3d9.Direct3DCreate9(D3D_SDK_VERSION)
            if not self.d3d:
                raise OSError("Direct3DCreate9 返回空指针：%s" % self.dll_path)
            self._create_device()
            self._post_device()
        except BaseException:
            # 子窗口已创建：失败路径必须销毁窗口并释放 device/d3d。
            try:
                self.release()
            except Exception:
                pass
            raise

    # -- 窗口/设备 ---------------------------------------------------------
    @classmethod
    def _ensure_class(cls):
        if cls._class_ready:
            return
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        proc = _WNDPROC(_present_wndproc)
        _wndproc_keepalive.append(proc)
        wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
        wc.hInstance = _kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "PTBViewerPresent"
        if not _user32.RegisterClassExW(ctypes.byref(wc)):
            err = ctypes.get_last_error()
            if err not in (0, 1410):          # 1410 = 类已存在
                raise OSError("RegisterClassExW 失败: %d" % err)
        cls._class_ready = True

    def _pp(self, cls, w, h):
        pp = cls()
        for k, v in (("BackBufferWidth", w), ("BackBufferHeight", h),
                     ("BackBufferFormat", D3DFMT_X8R8G8B8), ("BackBufferCount", 1),
                     ("MultiSampleType", D3DMULTISAMPLE_NONE), ("MultiSampleQuality", 0),
                     ("SwapEffect", D3DSWAPEFFECT_DISCARD), ("hDeviceWindow", self.hwnd),
                     ("Windowed", 1), ("EnableAutoDepthStencil", 0),
                     ("AutoDepthStencilFormat", D3DFMT_UNKNOWN), ("Flags", 0),
                     ("FullScreen_RefreshRateInHz", 0),
                     ("PresentationInterval", D3DPRESENT_INTERVAL_IMMEDIATE)):
            setattr(pp, k, v)
        return pp

    def _create_device(self):
        # 与 D3D9Offscreen 同一条降级链（硬件顶点处理快 6 倍，见那里的注释）
        last = None
        for vp, vp_name in ((D3DCREATE_HARDWARE_VERTEXPROCESSING, "HARDWARE"),
                            (D3DCREATE_MIXED_VERTEXPROCESSING, "MIXED"),
                            (D3DCREATE_SOFTWARE_VERTEXPROCESSING, "SOFTWARE")):
            flags = vp | D3DCREATE_FPU_PRESERVE
            for cls in (D3DPRESENT_PARAMETERS_PACK4, D3DPRESENT_PARAMETERS):
                pp = self._pp(cls, self.width, self.height)
                dev = ctypes.c_void_p()
                try:
                    hr = _call(self.d3d, VT_CREATE_DEVICE,
                               [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                                ctypes.POINTER(cls), ctypes.POINTER(ctypes.c_void_p)],
                               D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, self.hwnd, flags,
                               ctypes.byref(pp), ctypes.byref(dev))
                except (TypeError, OSError) as exc:
                    last = "%s" % exc
                    continue
                last = hr
                if hr == S_OK:
                    self.dev = dev
                    self.pp_cls = cls.__name__
                    self.vp_mode = vp_name
                    return
        raise OSError("CreateDevice(present) 失败，最后结果 %r" % (last,))

    def _post_device(self):
        # 默认渲染目标就是 backbuffer（不再 SetRenderTarget 到纹理）
        for state, value in ((D3DRS_ZENABLE, 0), (D3DRS_LIGHTING, 0),
                             (D3DRS_CULLMODE, D3DCULL_NONE),
                             (D3DRS_ALPHABLENDENABLE, 1)):
            self.set_render_state(state, value)
        _check(_call(self.dev, VT_SET_FVF, [ctypes.c_uint], D3DFVF_TLVERTEX), "SetFVF")
        self._set_viewport()

    def _set_viewport(self):
        vp = (ctypes.c_uint * 6)(0, 0, self.width, self.height, 0, 1)
        _check(_call(self.dev, VT_SET_VIEWPORT,
                     [ctypes.POINTER(ctypes.c_uint)],
                     ctypes.cast(vp, ctypes.POINTER(ctypes.c_uint))), "SetViewport")

    # -- 与 D3D9Offscreen 同名的接口 ----------------------------------------
    def set_render_state(self, state: int, value: int) -> None:
        _check(_call(self.dev, VT_SET_RENDER_STATE,
                     [ctypes.c_uint, ctypes.c_uint], state, value), "SetRenderState(%d)" % state)

    set_blend = D3D9Offscreen.set_blend
    set_stage_modulate = D3D9Offscreen.set_stage_modulate
    set_texture_stage_state = D3D9Offscreen.set_texture_stage_state
    set_sampler_state = D3D9Offscreen.set_sampler_state
    set_sampler_wrap_linear = D3D9Offscreen.set_sampler_wrap_linear
    set_texture = D3D9Offscreen.set_texture
    load_dds = D3D9Offscreen.load_dds
    make_quad = D3D9Offscreen.make_quad
    draw_primitive_up = D3D9Offscreen.draw_primitive_up

    def begin(self, r: float = 0.0, g: float = 0.0, b: float = 0.0, a: float = 1.0) -> None:
        _check(_call(self.dev, VT_BEGIN_SCENE, []), "BeginScene")
        _check(_call(self.dev, VT_CLEAR, [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                                          ctypes.c_uint, ctypes.c_float, ctypes.c_uint],
                     0, None, D3DCLEAR_TARGET, _argb(r, g, b), ctypes.c_float(a), 0),
               "Clear")

    def end(self) -> None:
        _check(_call(self.dev, VT_END_SCENE, []), "EndScene")
        hr = _call(self.dev, VT_PRESENT,
                   [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p],
                   None, None, None, None)
        # `_call` 默认 WINFUNCTYPE(c_long)：HRESULT 是有符号 32 位，0x88760868
        # 在 Python 侧等于 -2005530520。必须先转无符号再比较，否则 DeviceLost
        # 分支永远不可达（独立复核 2026-11-28 的最小反例）。
        uhr = hr & 0xFFFFFFFF
        if uhr in (0x88760868, 0x88760870):        # DEVICELOST / DEVICEREMOVED
            raise DeviceLost("D3D9 设备丢失（0x%08X），需重建" % uhr)
        # 其他失败（INVALIDCALL / SURFACELOST / WASSTILLDRAWING …）不能当成功：
        # 自检通过后再 Present 失败会让播放器以为上屏成功，实际黑屏。
        _check(hr, "Present")

    def resize(self, width: int, height: int) -> None:
        width, height = int(width), int(height)
        if (width, height) == (self.width, self.height):
            return        _user32.MoveWindow(ctypes.c_void_p(self.hwnd), 0, 0, width, height, 1)
        last = None
        for cls in (type(self._last_pp) if getattr(self, "_last_pp", None) is not None
                    else D3DPRESENT_PARAMETERS_PACK4, D3DPRESENT_PARAMETERS):
            pp = self._pp(cls, width, height)
            hr = _call(self.dev, VT_RESET, [ctypes.POINTER(cls)], ctypes.byref(pp))
            last = hr
            if hr == S_OK:
                self._last_pp = pp
                self.width, self.height = width, height
                # Reset 会把 FVF / 渲染状态 / 视口全部还原成默认值，必须整套重设，
                # 否则下一次 DrawPrimitiveUP 直接 D3DERR_INVALIDCALL（实测 0x8876086C）
                self._post_device()
                return
        raise OSError("Reset 失败，最后 HRESULT 0x%08X" % (last & 0xFFFFFFFF))

    def selfcheck(self, pump=None, color=(255, 0, 255), tol=10) -> bool:
        """确认这个环境真的能把 swap chain 显示出来（Present 一帧纯色再抓回来比）。

        为什么需要：窗口化 D3D9 的 `Present` 返回 `S_OK` 也可能**什么都不显示**
        （2026-11-19 实测：同一份代码早上能出图，下午在同样的机器上全黑，
        `TestCooperativeLevel` 仍是 OK，旧版代码也一样黑）——这是环境/合成器的问题，
        但用户看到的就是黑屏。所以开 present 之前先自检，失败就由调用方降级到离屏。
        """
        r, g, b = (c / 255.0 for c in color)
        try:
            self.begin(r, g, b, 1.0)
            self.end()
            if pump is not None:
                pump()
            sample = grab_window_rgb(self.hwnd, self.width, self.height)
        except Exception:
            return False
        w, h = self.width, self.height
        for (px, py) in ((w // 2, h // 2), (w // 4, h // 3), (w * 3 // 4, h * 2 // 3)):
            i = (py * w + px) * 3
            if (abs(sample[i] - color[0]) > tol or abs(sample[i + 1] - color[1]) > tol
                    or abs(sample[i + 2] - color[2]) > tol):
                return False
        return True

    def release(self) -> None:
        errors = []
        for p in ("dev", "d3d"):
            obj = getattr(self, p, None)
            if obj:
                try:
                    _call(obj, VT_RELEASE, [], restype=ctypes.c_ulong)
                except Exception as exc:
                    errors.append(exc)
                setattr(self, p, None)
        if getattr(self, "hwnd", None):
            _user32.DestroyWindow(ctypes.c_void_p(self.hwnd))
            self.hwnd = None
        self.release_errors = [repr(exc) for exc in errors]
        if errors:
            raise errors[0]


def grab_window_rgb(hwnd: int, width: int, height: int) -> bytes:
    """从一个**子窗口**的 DC 抓 RGB bytes（L5 验收 / 自检用，不参与播放）。

    必须抓**子窗口自己的 DC**，不能抓桌面 DC：实测在 DWM 合成 + 窗口部分被遮挡时，
    桌面 DC 的 `BitBlt` 会抓到别的窗口内容，几何还整体偏约 1.2x（根因未核实）——
    换成本函数后与 CPU 逐像素一致（`mad=2.38`，spec §10.4）。
    """
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.BitBlt.argtypes = [ctypes.c_void_p] + [ctypes.c_int] * 4 + \
                            [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    src = _user32.GetDC(ctypes.c_void_p(hwnd))
    if not src:
        raise OSError("GetDC(hwnd) 失败")
    mem = bmp = old = None
    try:
        mem = gdi32.CreateCompatibleDC(src)
        bmp = gdi32.CreateCompatibleBitmap(src, width, height)
        old = gdi32.SelectObject(mem, bmp)
        gdi32.BitBlt(mem, 0, 0, width, height, src, 0, 0, 0x00CC0020)      # SRCCOPY
        bi = ctypes.create_string_buffer(40)
        ctypes.memmove(bi, ctypes.byref(ctypes.c_uint32(40)), 4)
        ctypes.memmove(ctypes.byref(bi, 4), ctypes.byref(ctypes.c_int32(width)), 4)
        ctypes.memmove(ctypes.byref(bi, 8), ctypes.byref(ctypes.c_int32(-height)), 4)
        ctypes.memmove(ctypes.byref(bi, 12), ctypes.byref(ctypes.c_uint16(1)), 2)
        ctypes.memmove(ctypes.byref(bi, 14), ctypes.byref(ctypes.c_uint16(32)), 2)
        raw = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(mem, bmp, 0, height, raw, bi, 0)
        src_bytes = raw.raw
    finally:
        # GDI 句柄必须无条件回收：异常路径同样不能泄漏 DC/bitmap。
        if mem and old:
            gdi32.SelectObject(mem, old)
        if bmp:
            gdi32.DeleteObject(ctypes.c_void_p(bmp))
        if mem:
            gdi32.DeleteDC(ctypes.c_void_p(mem))
        _user32.ReleaseDC(ctypes.c_void_p(hwnd), src)
    out = bytearray(width * height * 3)
    out[0::3] = src_bytes[2::4]
    out[1::3] = src_bytes[1::4]
    out[2::3] = src_bytes[0::4]
    return bytes(out)


def _argb(r: float, g: float, b: float) -> int:
    """float 0..1 -> D3DCOLOR (A8R8G8B8)。"""
    def c(v):
        v = int(round(v * 255.0))
        return 0 if v < 0 else (255 if v > 255 else v)
    return (255 << 24) | (c(r) << 16) | (c(g) << 8) | c(b)


def _bgra_to_rgb(row: bytes, width: int) -> bytes:
    mv = memoryview(row)
    out = bytearray(width * 3)
    o = 0
    for i in range(0, width * 4, 4):
        out[o] = mv[i + 2]
        out[o + 1] = mv[i + 1]
        out[o + 2] = mv[i]
        o += 3
    return bytes(out)


# --- L1/L2 冒烟 ------------------------------------------------------------
def _quadrant_dds(size: int = 32) -> bytes:
    """生成 32x32 A8R8G8B8 DDS：四象限 红/绿/蓝/白（顶点色 = 白，便于验贴图通路）。"""
    head = struct.pack("<I", 0x20534444)                    # "DDS "
    head += struct.pack("<7I", 124, 0x00081007, size, size, size * 4, 0, 0)
    head += b"\x00" * 44                                     # dwReserved1[11]
    head += struct.pack("<8I", 32, 0x41, 0, 32,
                        0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
    head += struct.pack("<5I", 0x1000, 0, 0, 0, 0)           # caps..reserved2
    px = bytearray()
    half = size // 2
    for y in range(size):
        for x in range(size):
            r, g, b = { (0, 0): (255, 0, 0), (0, 1): (0, 255, 0),
                        (1, 0): (0, 0, 255), (1, 1): (255, 255, 255) }[
                (1 if y >= half else 0, 1 if x >= half else 0)]
            px += bytes((b, g, r, 255))                      # A8R8G8B8 -> B,G,R,A
    return head + bytes(px)


def _selftest() -> int:
    W, H = 64, 48
    dev = D3D9Offscreen(W, H)
    print("device OK  dll=%s  pp=%s  hwnd=0x%X" % (dev.dll_path, dev.pp_cls, dev.hwnd))
    ok_all = True

    # L1: Clear + 回读
    dev.begin(0.25, 0.5, 0.75, 1.0)
    dev.end()
    rgb = dev.read_rgb()
    px = [tuple(rgb[(y * W + x) * 3:(y * W + x) * 3 + 3])
          for (x, y) in ((0, 0), (W - 1, 0), (0, H - 1), (W // 2, H // 2), (W - 1, H - 1))]
    want = (64, 128, 191)
    ok = all(all(abs(p[i] - want[i]) <= 1 for i in range(3)) for p in px)
    ok_all = ok_all and ok
    print("L1 Clear(0.25,0.5,0.75) -> 采样 %s  期望 %s  %s"
          % (px[:3], want, "PASS" if ok else "FAIL"))

    # L2: 32x32 四象限 DDS -> 全屏四边形 -> 回读四象限中心
    tex = dev.load_dds(_quadrant_dds(32))
    dev.set_stage_modulate()
    dev.set_blend((1, 5, 6))          # D3DBLENDOP_ADD / SRCALPHA / INVSRCALPHA
    dev.set_texture(tex)
    dev.begin(0.0, 0.0, 0.0, 1.0)
    dev.draw_primitive_up(D3DPT_TRIANGLESTRIP, dev.make_quad(0, 0, W, H))
    dev.end()
    rgb = dev.read_rgb()
    got = {k: tuple(rgb[((ry * W + rx) * 3):((ry * W + rx) * 3) + 3])
           for k, (rx, ry) in (("左上", (W // 4, H // 4)), ("右上", (3 * W // 4, H // 4)),
                               ("左下", (W // 4, 3 * H // 4)), ("右下", (3 * W // 4, 3 * H // 4)))}
    exp = {"左上": (255, 0, 0), "右上": (0, 255, 0), "左下": (0, 0, 255), "右下": (255, 255, 255)}
    ok = all(all(abs(got[k][i] - exp[k][i]) <= 2 for i in range(3)) for k in exp)
    ok_all = ok_all and ok
    print("L2 DDS 四边形 -> %s  期望 %s  %s"
          % (got, exp, "PASS" if ok else "FAIL"))

    dev.release()
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(_selftest())
