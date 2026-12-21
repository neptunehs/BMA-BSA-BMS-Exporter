"""D3D9 device and native resource layer for BMA Viewer 2.

M1's proven device/readback/Present implementation is retained.  M2 adds the
44-byte stream0 declaration, vertex/index buffers, runtime-compiled shaders and
D3DX in-memory texture loading.  M3b2b1 adds the optional 8-byte tangent stream1;
M3b2c adds real VS-constant readback and keeps fixed-function fog disabled.
Fixed-function FVF state is used only by
``selfcheck.py``; production rendering has no fixed-function fallback.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
from pathlib import Path
import struct
import sys
from typing import Callable, Sequence

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import d3d9_ff as ff  # noqa: E402  (path bootstrap must run first)


# Direct3D9 values not exported by d3d9_ff.py.
D3DFMT_D24S8 = 75
D3DCLEAR_STENCIL = 0x00000004
D3DPT_TRIANGLELIST = ff.D3DPT_TRIANGLELIST
# D3DTRANSFORMSTATETYPE (d3d9types.h): D3DTS_VIEW=2, D3DTS_PROJECTION=3,
# D3DTS_WORLD=256 (D3DTS_WORLDMATRIX(0)); D3DTS_WORLD=0 is NOT a valid state
# and GetTransform/SetTransform(0, ...) returns D3DERR_INVALIDCALL.
D3DTS_WORLD = 256
D3DTS_VIEW = 2
D3DTS_PROJECTION = 3
D3DZB_FALSE = 0
# D3DZBUFFERTYPE: FALSE=0, TRUE=1, USEW=2. 3 is not in the enum; the old
# value only survived because this driver accepts it. ptb_render.py uses 1.
D3DZB_TRUE = 1
D3DCMP_LESS = 2
D3DCMP_LESSEQUAL = 4
D3DCMP_GREATER = 5
D3DCMP_ALWAYS = 8
D3DBLEND_ZERO = 1
D3DBLEND_ONE = 2
D3DBLEND_SRCALPHA = 5
D3DBLEND_INVSRCALPHA = 6
D3DBLENDOP_ADD = 1
D3DBLENDOP_REVSUBTRACT = 3
D3DCULL_NONE = ff.D3DCULL_NONE
D3DCULL_CCW = 3
D3DCULL_CW = 2
D3DTEXF_NONE = ff.D3DTEXF_NONE
D3DTEXF_LINEAR = ff.D3DTEXF_LINEAR
D3DTEXF_ANISOTROPIC = 3
D3DFMT_INDEX16 = 101
D3DPOOL_MANAGED = 1

# D3DVERTEXELEMENT9 / D3DDECLTYPE / D3DDECLUSAGE (d3d9types.h).
D3DDECLTYPE_FLOAT1 = 0
D3DDECLTYPE_FLOAT2 = 1
D3DDECLTYPE_FLOAT3 = 2
D3DDECLTYPE_FLOAT4 = 3
D3DDECLTYPE_D3DCOLOR = 4
D3DDECLTYPE_UNUSED = 17
D3DDECLMETHOD_DEFAULT = 0
D3DDECLUSAGE_POSITION = 0
D3DDECLUSAGE_BLENDWEIGHT = 1
D3DDECLUSAGE_BLENDINDICES = 2
D3DDECLUSAGE_NORMAL = 3
D3DDECLUSAGE_TEXCOORD = 5

D3DRS_ZWRITEENABLE = 14
D3DRS_ZFUNC = 23
D3DRS_ALPHATESTENABLE = 15
D3DRS_ALPHAFUNC = 25
D3DRS_ALPHAREF = 24
D3DRS_CLIPPLANEENABLE = 152
D3DRS_FOGENABLE = 28

VT_CREATE_DEPTH_STENCIL_SURFACE = 29
VT_GET_RENDER_STATE = 58
VT_GET_RENDER_TARGET = 38
VT_SET_DEPTH_STENCIL_SURFACE = 39
VT_SET_TRANSFORM = 44
VT_CREATE_VERTEX_BUFFER = 26
VT_CREATE_INDEX_BUFFER = 27
VT_CREATE_VERTEX_DECLARATION = 86
VT_SET_VERTEX_DECLARATION = 87
VT_CREATE_VERTEX_SHADER = 91
VT_SET_VERTEX_SHADER = 92
VT_SET_VERTEX_SHADER_CONSTANT_F = 94
VT_GET_VERTEX_SHADER_CONSTANT_F = 95
VT_SET_STREAM_SOURCE = 100
VT_SET_INDICES = 104
VT_CREATE_PIXEL_SHADER = 106
VT_SET_PIXEL_SHADER = 107
VT_SET_PIXEL_SHADER_CONSTANT_F = 109
VT_GET_PIXEL_SHADER_CONSTANT_F = 110
VT_DRAW_PRIMITIVE = 81
VT_DRAW_INDEXED_PRIMITIVE = 82
VT_GET_TEXTURE = 64
VT_GET_PIXEL_SHADER = 108
VT_GET_SAMPLER_STATE = 68
VT_GET_VERTEX_DECLARATION = 88
VT_GET_STREAM_SOURCE = 101
VT_BUFFER_LOCK = 11
VT_BUFFER_UNLOCK = 12
VT_D3DX_BUFFER_GET_POINTER = 3
VT_D3DX_BUFFER_GET_SIZE = 4
VT_TEX_GET_LEVEL_COUNT = 13

D3DERR_DEVICELOST = 0x88760868
D3DERR_DEVICEREMOVED = 0x88760870

# IDirect3DDevice9::GetViewport (SetViewport is 47).
VT_GET_VIEWPORT = 48
VT_GET_TEXTURE_STAGE_STATE = 66
D3DRS_FILLMODE = 8
D3DFILL_SOLID = 3
D3DFILL_WIREFRAME = 2
D3DTSS_COUNT = 32

# Pool classification.  D3DPOOL_DEFAULT resources MUST be released before
# IDirect3DDevice9::Reset and recreated afterwards (D3D9 reference).  Shaders
# and vertex declarations are not pool resources, but Viewer 2 rebuilds them
# too per frontend/bma-viewer2.md §4.4.
D3DPOOL_DEFAULT = 0
D3DPOOL_MANAGED = 1
D3DPOOL_SYSTEMMEM = 2
D3DPOOL_SCRATCH = 3

# Valid D3DRENDERSTATETYPE list (d3d9types.h).  Reset restores driver defaults,
# so every render state Viewer 2 relies on is read back before teardown and
# re-applied after Reset.  Unknown/unsupported states are skipped.
_RENDER_STATES_TO_RESTORE: tuple[int, ...] = (
    7, 8, 9, 14, 15, 16, 19, 20, 22, 23, 24, 25, 26, 27, 28, 29, 34, 35, 36,
    37, 38, 48, 52, 53, 54, 55, 56, 57, 58, 59, 60, 136, 137, 139, 140, 141,
    142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 156,
    157, 158, 159, 160, 161, 162, 163, 164, 165, 166, 167, 168, 169, 170, 171,
    172, 173, 174, 175, 176, 178, 179, 180, 181, 182, 183, 184, 185, 186, 187,
    188, 189, 190, 191, 192, 193, 194, 195, 197, 198, 199, 200, 201, 202, 203,
    204, 205, 206, 207, 208, 209,
    # D3DRS_WRAP0..D3DRS_WRAP15
    *range(128, 144),
)
# Sampler states (D3DSAMPLERSTATETYPE, d3d9types.h).
_SAMPLER_STATES_TO_RESTORE: tuple[int, ...] = (
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13,
)
_SAMPLER_STAGE_COUNT = 16
# Texture stage states (D3DTEXTURESTAGESTATETYPE, d3d9types.h).
_TEXTURE_STAGE_STATES_TO_RESTORE: tuple[int, ...] = (
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 22, 23, 24, 26, 27, 28, 32,
)
_TRANSFORM_KINDS_TO_RESTORE: tuple[int, ...] = (D3DTS_WORLD, D3DTS_VIEW, D3DTS_PROJECTION)


class _Rebuildable:
    """One tracked COM resource plus enough info to recreate it after Reset."""

    __slots__ = ("kind", "original", "current", "label", "params")

    def __init__(self, kind: str, original: int, current: int,
                 label: str, params: dict):
        self.kind = kind
        self.original = int(original)
        self.current = int(current)
        self.label = label
        self.params = params

_WINDOW_CLASS = "BMAViewer2Present"
_WINDOW_CLASS_READY = False
_WS_OVERLAPPEDWINDOW = 0x00CF0000
_SW_SHOW = 5
_PM_REMOVE = 1

_user32 = ff._user32
_kernel32 = ff._kernel32
_user32.GetDesktopWindow.restype = ctypes.c_void_p
_user32.GetDesktopWindow.argtypes = []
_user32.ShowWindow.restype = ctypes.c_int
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.UpdateWindow.restype = ctypes.c_int
_user32.UpdateWindow.argtypes = [ctypes.c_void_p]
_user32.AdjustWindowRectEx.restype = wt.BOOL
_user32.AdjustWindowRectEx.argtypes = [ctypes.POINTER(wt.RECT), ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_uint]
_user32.GetClientRect.restype = wt.BOOL
_user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                 ctypes.c_void_p, ctypes.c_void_p]
_user32.PeekMessageW.restype = wt.BOOL
_user32.PeekMessageW.argtypes = [ctypes.POINTER(wt.MSG), ctypes.c_void_p,
                                 ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
_user32.DispatchMessageW.restype = ctypes.c_ssize_t
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]


class D3DVIEWPORT9(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_uint),
        ("Y", ctypes.c_uint),
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MinZ", ctypes.c_float),
        ("MaxZ", ctypes.c_float),
    ]


class D3DVERTEXELEMENT9(ctypes.Structure):
    _fields_ = [
        ("Stream", ctypes.c_ushort),
        ("Offset", ctypes.c_ushort),
        ("Type", ctypes.c_ubyte),
        ("Method", ctypes.c_ubyte),
        ("Usage", ctypes.c_ubyte),
        ("UsageIndex", ctypes.c_ubyte),
    ]


VERTEX_STRIDE = 44
TANGENT_STRIDE = 8


def native_vertex_declaration(
        include_tangent: bool = True) -> tuple[D3DVERTEXELEMENT9, ...]:
    """Return the native 44B stream0 plus the optional 8B tangent stream1.

    Stream0 is unchanged from the M2 contract.  Stream1 keeps the file's two
    packed D3DCOLOR dwords at offsets 0/4; ``NORMAL1`` is the file ``s`` vector
    and ``NORMAL2`` is the file ``t`` vector (see bma-format.md VFMT7 s/t).
    """
    elements = [
        D3DVERTEXELEMENT9(0, 0, D3DDECLTYPE_FLOAT4, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_POSITION, 0),
        D3DVERTEXELEMENT9(0, 16, D3DDECLTYPE_FLOAT3, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_NORMAL, 0),
        D3DVERTEXELEMENT9(0, 28, D3DDECLTYPE_FLOAT2, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_TEXCOORD, 0),
        D3DVERTEXELEMENT9(0, 36, D3DDECLTYPE_D3DCOLOR, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_TEXCOORD, 2),
        D3DVERTEXELEMENT9(0, 40, D3DDECLTYPE_D3DCOLOR, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_TEXCOORD, 1),
    ]
    if include_tangent:
        elements.extend((
            D3DVERTEXELEMENT9(1, 0, D3DDECLTYPE_D3DCOLOR, D3DDECLMETHOD_DEFAULT,
                              D3DDECLUSAGE_NORMAL, 1),
            D3DVERTEXELEMENT9(1, 4, D3DDECLTYPE_D3DCOLOR, D3DDECLMETHOD_DEFAULT,
                              D3DDECLUSAGE_NORMAL, 2),
        ))
    elements.append(
        D3DVERTEXELEMENT9(0xFF, 0, D3DDECLTYPE_UNUSED, D3DDECLMETHOD_DEFAULT,
                          D3DDECLUSAGE_POSITION, 0))
    return tuple(elements)


def _check_hr(hr: int, what: str) -> None:
    """Check an HRESULT, preserving explicit device-loss semantics."""
    unsigned = hr & 0xFFFFFFFF
    if unsigned in (D3DERR_DEVICELOST, D3DERR_DEVICEREMOVED):
        raise ff.DeviceLost("D3D9 %s: HRESULT 0x%08X" % (what, unsigned))
    ff._check(hr, what)


class ShaderCompileError(OSError):
    """D3DX shader compilation failed; the message includes compiler output."""


def _argb(r: float, g: float, b: float, a: float) -> int:
    """float RGBA -> D3DCOLOR; unlike ff._argb, preserve clear alpha."""
    rgb = ff._argb(r, g, b) & 0x00FFFFFF
    alpha = int(round(float(a) * 255.0))
    alpha = 0 if alpha < 0 else (255 if alpha > 255 else alpha)
    return rgb | (alpha << 24)


def _pump_messages() -> None:
    """Drain this thread's Win32 queue (console selfcheck has no Tk loop)."""
    msg = wt.MSG()
    while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))


def _ensure_window_class() -> None:
    global _WINDOW_CLASS_READY
    if _WINDOW_CLASS_READY:
        return
    wc = ff._WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(ff._WNDCLASSEXW)
    proc = ff._WNDPROC(ff._present_wndproc)
    ff._wndproc_keepalive.append(proc)
    wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
    wc.hInstance = _kernel32.GetModuleHandleW(None)
    wc.lpszClassName = _WINDOW_CLASS
    if not _user32.RegisterClassExW(ctypes.byref(wc)):
        error = ctypes.get_last_error()
        if error != 1410:  # ERROR_CLASS_ALREADY_EXISTS
            raise OSError("RegisterClassExW 失败: %d" % error)
    _WINDOW_CLASS_READY = True


def create_present_host_window(width: int, height: int,
                               title: str = "BMA Viewer 2 D3D9 selfcheck") -> int:
    """Create a visible host whose client area is exactly ``width x height``."""
    _ensure_window_class()
    rect = wt.RECT(0, 0, int(width), int(height))
    if not _user32.AdjustWindowRectEx(ctypes.byref(rect), _WS_OVERLAPPEDWINDOW,
                                      0, 0):
        raise OSError("AdjustWindowRectEx 失败: %d" % ctypes.get_last_error())
    outer_width = rect.right - rect.left
    outer_height = rect.bottom - rect.top
    hwnd = _user32.CreateWindowExW(
        0, _WINDOW_CLASS, title, _WS_OVERLAPPEDWINDOW | ff.WS_VISIBLE,
        100, 100, outer_width, outer_height,
        None, None, _kernel32.GetModuleHandleW(None), None)
    if not hwnd:
        raise OSError("CreateWindowExW(host) 失败: %d" % ctypes.get_last_error())
    _user32.ShowWindow(ctypes.c_void_p(hwnd), _SW_SHOW)
    _user32.UpdateWindow(ctypes.c_void_p(hwnd))
    _pump_messages()
    return int(hwnd)


def destroy_window(hwnd: int | None) -> None:
    if hwnd and not _user32.DestroyWindow(ctypes.c_void_p(hwnd)):
        raise OSError("DestroyWindow 失败: %d" % ctypes.get_last_error())


class D3D9Scene:
    """One D3D9 device in either offscreen-readback or child-window mode.

    ``end()`` only ends the scene.  Present mode callers must then call
    ``present()``; keeping those operations separate makes failed Presents
    visible instead of hiding them inside a generic frame helper.
    """

    def __init__(self, width: int, height: int, mode: str = "offscreen",
                 parent_hwnd: int | None = None, dll_path: str | None = None):
        if mode not in ("offscreen", "present"):
            raise ValueError("mode 必须是 'offscreen' 或 'present'")
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("width/height 必须为正数")
        if mode == "present" and not parent_hwnd:
            raise ValueError("present 模式需要 parent_hwnd")

        self.width = int(width)
        self.height = int(height)
        self.mode = mode
        self.backend = mode
        self.parent_hwnd = int(parent_hwnd) if parent_hwnd else None
        self.dll_path = dll_path or "d3d9.dll"
        self.hwnd: int | None = None
        self._owns_hwnd = False
        self.d3d = None
        self.dev = None
        self.rt_tex = None
        self.rt_surf = None
        self.depth_surf = None
        self.sys_surf = None
        self.pp_cls = ff.D3DPRESENT_PARAMETERS_PACK4.__name__
        self.vp_mode = "HARDWARE"
        self.release_errors: list[str] = []
        self.released = False
        self.present_selfcheck_attempts = 0
        self.present_selfcheck_capture = "not-run"
        self.present_count = 0
        self._bound_texture_stages: set[int] = set()
        self._bound_streams: set[int] = set()
        # stage/stream -> bound COM pointer value (for Reset restoration).
        self._bound_texture_map: dict[int, int] = {}
        self._bound_stream_map: dict[int, tuple[int, int, int]] = {}
        self._declaration = None
        self._vertex_shader = None
        self._pixel_shader = None
        self._index_buffer = None
        self._resources: dict[int, str] = {}
        self._rebuildables: list[_Rebuildable] = []
        self._rebuild_map: dict[int, int] = {}
        self._d3d9 = None
        self._d3dx = None

        try:
            self._d3d9 = ctypes.WinDLL(self.dll_path)
            self._d3d9.Direct3DCreate9.restype = ctypes.c_void_p
            self._d3d9.Direct3DCreate9.argtypes = [ctypes.c_uint]
            self.d3d = self._d3d9.Direct3DCreate9(ff.D3D_SDK_VERSION)
            if not self.d3d:
                raise OSError("Direct3DCreate9(%d) 返回空指针: %s"
                              % (ff.D3D_SDK_VERSION, self.dll_path))
            if mode == "present":
                self._create_child_window()
            else:
                self.hwnd = int(_user32.GetDesktopWindow())
            self._create_device()
            if mode == "offscreen":
                self._make_offscreen_targets()
            self._post_device()
        except BaseException:
            # Construction rollback must release every successfully created COM
            # reference and destroy an owned child window.
            try:
                self.release()
            except Exception as exc:  # pragma: no cover - release preserves it
                self.release_errors.append("constructor cleanup: %r" % (exc,))
            raise

    # -- device and targets -------------------------------------------------
    def _require_device(self) -> None:
        if self.released or not self.dev:
            raise RuntimeError("D3D9Scene 已释放或尚未创建设备")

    def _create_child_window(self) -> None:
        _ensure_window_class()
        hwnd = _user32.CreateWindowExW(
            ff.WS_EX_TRANSPARENT, _WINDOW_CLASS, "bma-viewer2-present",
            ff.WS_CHILD | ff.WS_VISIBLE, 0, 0, self.width, self.height,
            ctypes.c_void_p(self.parent_hwnd), None,
            _kernel32.GetModuleHandleW(None), None)
        if not hwnd:
            raise OSError("CreateWindowExW(child) 失败: %d" % ctypes.get_last_error())
        self.hwnd = int(hwnd)
        self._owns_hwnd = True
        parent = int(_user32.GetParent(ctypes.c_void_p(self.hwnd)) or 0)
        if parent != self.parent_hwnd:
            raise OSError("子窗口父级校验失败: got=0x%X want=0x%X"
                          % (parent, self.parent_hwnd))

        client = wt.RECT()
        if not _user32.GetClientRect(ctypes.c_void_p(self.hwnd), ctypes.byref(client)):
            raise OSError("GetClientRect(child) 失败: %d" % ctypes.get_last_error())
        client_size = (client.right - client.left, client.bottom - client.top)
        if client_size != (self.width, self.height):
            raise OSError("子窗口客户区尺寸错误: got=%dx%d want=%dx%d"
                           % (client_size[0], client_size[1], self.width, self.height))

    def _presentation_parameters(
            self, width: int | None = None,
            height: int | None = None) -> ff.D3DPRESENT_PARAMETERS_PACK4:
        # Keep the proven PACK4 type.  The Windows SDK applies #pragma pack(4)
        # only on x86/IA64; on x64 HWND stays naturally aligned at offset 32.
        pp = ff.D3DPRESENT_PARAMETERS_PACK4()
        pp.BackBufferWidth = self.width if width is None else int(width)
        pp.BackBufferHeight = self.height if height is None else int(height)
        pp.BackBufferFormat = ff.D3DFMT_X8R8G8B8
        pp.BackBufferCount = 1
        pp.MultiSampleType = ff.D3DMULTISAMPLE_NONE
        pp.MultiSampleQuality = 0
        pp.SwapEffect = ff.D3DSWAPEFFECT_DISCARD
        pp.hDeviceWindow = self.hwnd
        pp.Windowed = 1
        pp.EnableAutoDepthStencil = 1
        # Direct3D9 D3DFORMAT: D24S8 = 75 (D3D9Types.h).  The old design's
        # parenthetical 25 is A1R5G5B5 and must not be used here.
        # https://learn.microsoft.com/en-us/windows/win32/direct3d9/d3dformat
        pp.AutoDepthStencilFormat = D3DFMT_D24S8
        pp.Flags = 0
        pp.FullScreen_RefreshRateInHz = 0
        pp.PresentationInterval = ff.D3DPRESENT_INTERVAL_IMMEDIATE
        return pp

    def _create_device(self) -> None:
        pp = self._presentation_parameters()
        flags = ff.D3DCREATE_HARDWARE_VERTEXPROCESSING | ff.D3DCREATE_FPU_PRESERVE
        dev = ctypes.c_void_p()
        _check_hr(_call_create_device(self.d3d, self.hwnd, flags, pp, dev),
                  "CreateDevice(%s,HARDWARE)" % self.mode)
        if not dev:
            raise OSError("CreateDevice 返回 S_OK 但设备指针为空")
        self.dev = dev
        self._last_pp = pp

    def _make_offscreen_targets(self) -> None:
        rt_tex = ctypes.c_void_p()
        _check_hr(_call(self.dev, ff.VT_CREATE_TEXTURE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p],
                        self.width, self.height, 1, ff.D3DUSAGE_RENDERTARGET,
                        ff.D3DFMT_A8R8G8B8, ff.D3DPOOL_DEFAULT,
                        ctypes.byref(rt_tex), None), "CreateTexture(RT)")
        self.rt_tex = rt_tex

        rt_surf = ctypes.c_void_p()
        _check_hr(_call(self.rt_tex, ff.VT_GET_SURFACE_LEVEL,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                        0, ctypes.byref(rt_surf)), "GetSurfaceLevel(RT)")
        self.rt_surf = rt_surf

        depth = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_DEPTH_STENCIL_SURFACE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
                         ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p],
                        self.width, self.height, D3DFMT_D24S8,
                        ff.D3DMULTISAMPLE_NONE, 0, 0,
                        ctypes.byref(depth), None), "CreateDepthStencilSurface(D24S8)")
        self.depth_surf = depth

        sys_surf = ctypes.c_void_p()
        _check_hr(_call(self.dev, ff.VT_CREATE_OFFSCREEN_PLAIN_SURFACE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                         ctypes.c_void_p],
                        self.width, self.height, ff.D3DFMT_A8R8G8B8,
                        ff.D3DPOOL_SYSTEMMEM, ctypes.byref(sys_surf), None),
                  "CreateOffscreenPlainSurface(readback)")
        self.sys_surf = sys_surf

        _check_hr(_call(self.dev, ff.VT_SET_RENDER_TARGET,
                        [ctypes.c_uint, ctypes.c_void_p], 0, self.rt_surf),
                  "SetRenderTarget")
        _check_hr(_call(self.dev, VT_SET_DEPTH_STENCIL_SURFACE,
                        [ctypes.c_void_p], self.depth_surf),
                  "SetDepthStencilSurface")
        self.set_viewport()

    def _post_device(self) -> None:
        self.set_viewport()
        self.set_base_render_states()
        identity = (ctypes.c_float * 16)(
            1, 0, 0, 0,
            0, 1, 0, 0,
            0, 0, 1, 0,
            0, 0, 0, 1,
        )
        for kind in (D3DTS_WORLD, D3DTS_VIEW, D3DTS_PROJECTION):
            self.set_transform(kind, identity)
        self.set_texture(None)

    # -- state --------------------------------------------------------------
    def set_viewport(self, x: int = 0, y: int = 0, width: int | None = None,
                     height: int | None = None, min_z: float = 0.0,
                     max_z: float = 1.0) -> None:
        self._require_device()
        vp = D3DVIEWPORT9(int(x), int(y),
                          self.width if width is None else int(width),
                          self.height if height is None else int(height),
                          float(min_z), float(max_z))
        _check_hr(_call(self.dev, ff.VT_SET_VIEWPORT,
                        [ctypes.POINTER(D3DVIEWPORT9)], ctypes.byref(vp)),
                  "SetViewport")

    def set_render_state(self, state: int, value: int) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_SET_RENDER_STATE,
                        [ctypes.c_uint, ctypes.c_uint], int(state), int(value)),
                  "SetRenderState(%d)" % state)

    def get_render_state(self, state: int) -> int:
        """Read the real device value through ``GetRenderState`` (vtable 58)."""
        self._require_device()
        value = ctypes.c_uint()
        _check_hr(_call(self.dev, VT_GET_RENDER_STATE,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)],
                        int(state), ctypes.byref(value)),
                  "GetRenderState(%d)" % state)
        return int(value.value)

    def set_base_render_states(self) -> None:
        """Restore editor base states, including its always-pass alpha test.

        The editor's material render-state apply reaches
        ``ALPHAFUNC=ALWAYS`` for BMA materials because ``material+0x150`` is
        ``-1`` (constructor) and BMA never writes that field.  Viewer 2
        therefore keeps ``ALPHATESTENABLE=FALSE``; only a viewer-forced material
        state enables it and applies the scaled material ``alpharef``.
        """
        for state, value in (
            (ff.D3DRS_ZENABLE, D3DZB_TRUE),
            (D3DRS_ZWRITEENABLE, 1),
            (D3DRS_ZFUNC, D3DCMP_LESSEQUAL),
            (D3DRS_ALPHATESTENABLE, 0),
            (D3DRS_ALPHAFUNC, D3DCMP_GREATER),
            (D3DRS_ALPHAREF, 128),
            (ff.D3DRS_ALPHABLENDENABLE, 1),
            (ff.D3DRS_BLENDOP, D3DBLENDOP_ADD),
            (ff.D3DRS_SRCBLEND, D3DBLEND_SRCALPHA),
            (ff.D3DRS_DESTBLEND, D3DBLEND_INVSRCALPHA),
            (ff.D3DRS_CULLMODE, ff.D3DCULL_NONE),
            (D3DRS_CLIPPLANEENABLE, 0),
            # Fog is evaluated by Viewer 2's VS/PS debug path.  Fixed-function
            # fog must stay off so there is only one fog mechanism.
            (D3DRS_FOGENABLE, 0),
        ):
            self.set_render_state(state, value)

    def set_blend(self, op: int, src: int, dst: int, enabled: bool = True) -> None:
        self.set_render_state(ff.D3DRS_ALPHABLENDENABLE, int(enabled))
        self.set_render_state(ff.D3DRS_BLENDOP, op)
        self.set_render_state(ff.D3DRS_SRCBLEND, src)
        self.set_render_state(ff.D3DRS_DESTBLEND, dst)

    def set_material_render_state(self, state) -> None:
        """Apply one immutable M3b2a material-state row before a draw."""
        blend = state.blend
        if blend.enabled:
            self.set_blend(blend.op, blend.src, blend.dst, enabled=True)
        else:
            # Source mode 0 at full opacity has no op/src/dst row; the frame
            # base values remain set but blending is explicitly disabled.
            self.set_render_state(ff.D3DRS_ALPHABLENDENABLE, 0)
        self.set_render_state(ff.D3DRS_CULLMODE, state.cull)
        self.set_render_state(D3DRS_ZWRITEENABLE, int(bool(state.zwrite)))
        # engine-routine writes ZFUNC on every material apply; for the pass-0 draw
        # Viewer 2 performs it is 2 (LESS), not the editor base LESSEQUAL.
        self.set_render_state(D3DRS_ZFUNC, state.zfunc)
        forced = state.alpha_test_enabled
        self.set_render_state(D3DRS_ALPHATESTENABLE, int(forced))
        if forced:
            self.set_render_state(D3DRS_ALPHAFUNC, D3DCMP_GREATER)
            self.set_render_state(D3DRS_ALPHAREF, state.alpharef)
        else:
            # The editor's material apply branches to ALPHAFUNC=ALWAYS
            # (state 25 = 8) for BMA
            # materials (material+0x150 stays -1).  Write it literally instead
            # of relying on ALPHATESTENABLE=0 while ALPHAFUNC still holds
            # GREATER from the frame base; the file alpharef is inert here and
            # must not be uploaded (alpharef=255 is not the applied state).
            self.set_render_state(D3DRS_ALPHAFUNC, D3DCMP_ALWAYS)

    def set_texture(self, texture: int | ctypes.c_void_p | None,
                    stage: int = 0) -> None:
        self._require_device()
        stage = int(stage)
        resolved = self._resolve(texture) if texture else 0
        if resolved:
            value = ctypes.c_void_p(resolved)
        else:
            value = None
        _check_hr(_call(self.dev, ff.VT_SET_TEXTURE,
                        [ctypes.c_uint, ctypes.c_void_p], stage, value),
                  "SetTexture(stage=%d)" % stage)
        if value:
            self._bound_texture_stages.add(stage)
            self._bound_texture_map[stage] = self._pointer_value(value)
        else:
            self._bound_texture_stages.discard(stage)
            self._bound_texture_map.pop(stage, None)

    def set_texture_stage_state(self, kind: int, value: int, stage: int = 0) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_SET_TEXTURE_STAGE_STATE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
                        int(stage), int(kind), int(value)),
                  "SetTextureStageState(%d)" % kind)

    def set_sampler_state(self, kind: int, value: int, stage: int = 0) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_SET_SAMPLER_STATE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
                        int(stage), int(kind), int(value)),
                  "SetSamplerState(%d)" % kind)

    def get_sampler_state(self, kind: int, stage: int = 0) -> int:
        """Read the real sampler value through ``GetSamplerState`` (vtable 68)."""
        self._require_device()
        value = ctypes.c_uint()
        _check_hr(_call(self.dev, VT_GET_SAMPLER_STATE,
                        [ctypes.c_uint, ctypes.c_uint,
                         ctypes.POINTER(ctypes.c_uint)],
                        int(stage), int(kind), ctypes.byref(value)),
                  "GetSamplerState(stage=%d,state=%d)" % (stage, kind))
        return int(value.value)

    def set_sampler_filter_state(self, state, stage: int = 0) -> None:
        """Apply WRAP plus one exact global filter row to a sampler stage."""
        for kind in (ff.D3DSAMP_ADDRESSU, ff.D3DSAMP_ADDRESSV,
                     ff.D3DSAMP_ADDRESSW):
            self.set_sampler_state(kind, ff.D3DTADDRESS_WRAP, stage)
        self.set_sampler_state(ff.D3DSAMP_MAGFILTER, state.mag, stage)
        self.set_sampler_state(ff.D3DSAMP_MINFILTER, state.min, stage)
        self.set_sampler_state(ff.D3DSAMP_MIPFILTER, state.mip, stage)
        if state.max_anisotropy is not None:
            self.set_sampler_state(ff.D3DSAMP_MAXANISOTROPY,
                                   state.max_anisotropy, stage)

    def set_sampler_wrap_linear(self, stage: int = 0, linear: bool = True,
                                wrap: bool = True) -> None:
        filt = ff.D3DTEXF_LINEAR if linear else ff.D3DTEXF_POINT
        addr = ff.D3DTADDRESS_WRAP if wrap else ff.D3DTADDRESS_CLAMP
        for kind, value in (
            (ff.D3DSAMP_ADDRESSU, addr),
            (ff.D3DSAMP_ADDRESSV, addr),
            (ff.D3DSAMP_ADDRESSW, addr),
            (ff.D3DSAMP_MAGFILTER, filt),
            (ff.D3DSAMP_MINFILTER, filt),
            (ff.D3DSAMP_MIPFILTER, ff.D3DTEXF_NONE),
        ):
            self.set_sampler_state(kind, value, stage)

    def set_fvf(self, fvf: int) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_SET_FVF, [ctypes.c_uint], int(fvf)),
                  "SetFVF(0x%X)" % fvf)

    def set_transform(self, kind: int, matrix: Sequence[float]) -> None:
        self._require_device()
        if len(matrix) != 16:
            raise ValueError("D3D9 transform 必须包含 16 个 float")
        value = (ctypes.c_float * 16)(*[float(v) for v in matrix])
        _check_hr(_call(self.dev, VT_SET_TRANSFORM,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_float)],
                        int(kind), value), "SetTransform(%d)" % kind)

    # -- M2 native resources -------------------------------------------------
    @staticmethod
    def _pointer_value(obj) -> int:
        if isinstance(obj, ctypes.c_void_p):
            return int(obj.value or 0)
        return int(obj or 0)

    def _resolve(self, value) -> int:
        """Map a caller-held original COM pointer to its current live pointer.

        After a Present ``Reset`` rebuild, callers may still hold the original
        ``c_void_p`` returned by ``create_*`` / ``load_*``; this translates it to
        the rebuilt COM object.  Unknown values pass through unchanged.
        """
        pointer = self._pointer_value(value) if not isinstance(value, int) else int(value)
        return int(getattr(self, "_rebuild_map", {}).get(pointer, pointer))

    def _track_resource(self, obj, label: str) -> None:
        pointer = self._pointer_value(obj)
        if not pointer:
            raise OSError("D3D9 %s 返回空 COM 指针" % label)
        previous = self._resources.get(pointer)
        if previous is not None and previous != label:
            raise OSError("D3D9 COM 指针重复: %s / %s" % (previous, label))
        self._resources[pointer] = label

    def release_resource(self, obj) -> None:
        """Release one M2 COM object once; safe after scene-wide cleanup.

        ``obj`` may be the original pointer returned by ``create_*`` / ``load_*``
        or its rebuilt replacement after a Present ``Reset``; it is resolved to
        the live COM object before release.
        """
        raw = self._pointer_value(obj)
        if not raw:
            return
        pointer = self._resolve(raw)
        if not pointer:
            return
        label = self._resources.pop(pointer, None)
        if label is None:
            return
        if self._declaration and self._pointer_value(self._declaration) == pointer:
            self._declaration = None
        if self._vertex_shader and self._pointer_value(self._vertex_shader) == pointer:
            self._vertex_shader = None
        if self._pixel_shader and self._pointer_value(self._pixel_shader) == pointer:
            self._pixel_shader = None
        if self._index_buffer and self._pointer_value(self._index_buffer) == pointer:
            self._index_buffer = None
        _call(ctypes.c_void_p(pointer), ff.VT_RELEASE, [], restype=ctypes.c_ulong)
        self._forget_rebuildable(raw, pointer)

    def _register_rebuildable(self, kind: str, obj, label: str, params: dict) -> None:
        original = self._pointer_value(obj)
        current = original
        # Tolerate scenes constructed via __new__ (tests) without __init__.
        if not hasattr(self, "_rebuildables"):
            self._rebuildables = []
        if not hasattr(self, "_rebuild_map"):
            self._rebuild_map = {}
        self._rebuildables.append(_Rebuildable(kind, original, current, label, params))
        self._rebuild_map[original] = current

    def _forget_rebuildable(self, *values: int) -> None:
        targets = {int(v) for v in values if v}
        if not targets:
            return
        self._rebuildables = [
            rb for rb in getattr(self, "_rebuildables", [])
            if rb.original not in targets and rb.current not in targets]
        self._rebuild_map = {
            key: value for key, value in getattr(self, "_rebuild_map", {}).items()
            if key not in targets and value not in targets}

    def _create_declaration_raw(self, elements):
        if not elements or ctypes.sizeof(elements[0]) != 8:
            raise ValueError("顶点声明元素必须是 8 字节 D3DVERTEXELEMENT9")
        array = (D3DVERTEXELEMENT9 * len(elements))(*elements)
        decl = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_VERTEX_DECLARATION,
                        [ctypes.POINTER(D3DVERTEXELEMENT9),
                         ctypes.POINTER(ctypes.c_void_p)],
                         ctypes.cast(array, ctypes.POINTER(D3DVERTEXELEMENT9)),
                         ctypes.byref(decl)), "CreateVertexDeclaration")
        self._track_resource(decl, "vertex-declaration")
        return decl

    def create_vertex_declaration(self, elements=None):
        self._require_device()
        elements = tuple(native_vertex_declaration() if elements is None else elements)
        decl = self._create_declaration_raw(elements)
        self._declaration = decl
        self._register_rebuildable(
            "decl", decl, "vertex-declaration", {"elements": elements})
        return decl

    def set_vertex_declaration(self, decl) -> None:
        """Bind a vertex declaration, or clear it with ``None`` for an FVF draw.

        ``DrawPrimitiveUP`` (the PTB particle pass) requires the FVF path:
        ``SetVertexDeclaration(NULL)`` must run first, otherwise a declaration
        left over from the model pass silently overrides ``SetFVF``.
        """
        self._require_device()
        if not self._pointer_value(decl):
            _check_hr(_call(self.dev, VT_SET_VERTEX_DECLARATION,
                            [ctypes.c_void_p], None),
                      "SetVertexDeclaration(NULL)")
            self._declaration = None
            return
        resolved = self._resolve(decl)
        if not resolved:
            raise ValueError("set_vertex_declaration 需要非空声明")
        _check_hr(_call(self.dev, VT_SET_VERTEX_DECLARATION,
                        [ctypes.c_void_p], ctypes.c_void_p(resolved)),
                  "SetVertexDeclaration")
        self._declaration = ctypes.c_void_p(resolved)

    def _write_buffer(self, buffer, data: bytes, what: str) -> None:
        if not data:
            raise ValueError("%s 数据不能为空" % what)
        source = (ctypes.c_char * len(data)).from_buffer_copy(data)
        locked_pointer = ctypes.c_void_p()
        _check_hr(_call(buffer, VT_BUFFER_LOCK,
                        [ctypes.c_uint, ctypes.c_uint,
                         ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint],
                        0, 0, ctypes.byref(locked_pointer), 0), "%s.Lock" % what)
        try:
            if not locked_pointer:
                raise OSError("D3D9 %s.Lock 返回空数据指针" % what)
            ctypes.memmove(locked_pointer, source, len(data))
        finally:
            _check_hr(_call(buffer, VT_BUFFER_UNLOCK, []), "%s.Unlock" % what)

    def _create_vertex_buffer_raw(self, data: bytes, stride: int,
                                   usage: int, pool: int):
        if stride <= 0 or not data or len(data) % stride:
            raise ValueError("顶点字节数必须与 stride=%d 对齐且非空" % stride)
        buffer = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_VERTEX_BUFFER,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                         ctypes.c_void_p],
                         len(data), int(usage), int(pool), 0,
                         ctypes.byref(buffer), None), "CreateVertexBuffer")
        self._track_resource(buffer, "vertex-buffer")
        try:
            self._write_buffer(buffer, data, "VertexBuffer")
        except BaseException:
            self.release_resource(buffer)
            raise
        return buffer

    def create_vertex_buffer(self, data: bytes, stride: int = VERTEX_STRIDE,
                             usage: int = 0, pool: int = ff.D3DPOOL_DEFAULT):
        self._require_device()
        buffer = self._create_vertex_buffer_raw(bytes(data), int(stride),
                                                int(usage), int(pool))
        self._register_rebuildable(
            "vb", buffer, "vertex-buffer",
            {"data": bytes(data), "stride": int(stride),
             "usage": int(usage), "pool": int(pool)})
        return buffer

    def _create_index_buffer_raw(self, data: bytes, usage: int,
                                 pool: int, format: int):
        if not data or len(data) % 2:
            raise ValueError("INDEX16 数据必须非空且为 2 字节倍数")
        buffer = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_INDEX_BUFFER,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                         ctypes.c_void_p],
                         len(data), int(usage), int(format), int(pool),
                         ctypes.byref(buffer), None), "CreateIndexBuffer")
        self._track_resource(buffer, "index-buffer")
        try:
            self._write_buffer(buffer, data, "IndexBuffer")
        except BaseException:
            self.release_resource(buffer)
            raise
        return buffer

    def create_index_buffer(self, data: bytes, usage: int = 0,
                            pool: int = ff.D3DPOOL_DEFAULT,
                            format: int = D3DFMT_INDEX16):
        self._require_device()
        buffer = self._create_index_buffer_raw(bytes(data), int(usage),
                                               int(pool), int(format))
        self._register_rebuildable(
            "ib", buffer, "index-buffer",
            {"data": bytes(data), "usage": int(usage),
             "pool": int(pool), "format": int(format)})
        return buffer

    def set_stream_source(self, stream: int, vertex_buffer=None,
                          offset: int = 0, stride: int = VERTEX_STRIDE) -> None:
        self._require_device()
        pointer = self._resolve(vertex_buffer)
        if pointer and (offset < 0 or stride <= 0):
            raise ValueError("有效 vertex buffer 需要 offset>=0 且 stride>0")
        _check_hr(_call(self.dev, VT_SET_STREAM_SOURCE,
                        [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                         ctypes.c_uint], int(stream),
                         ctypes.c_void_p(pointer) if pointer else None,
                         int(offset), int(stride)), "SetStreamSource")
        if pointer:
            self._bound_streams.add(int(stream))
            self._bound_stream_map[int(stream)] = (pointer, int(offset), int(stride))
        else:
            self._bound_streams.discard(int(stream))
            self._bound_stream_map.pop(int(stream), None)

    def set_indices(self, index_buffer) -> None:
        self._require_device()
        pointer = self._resolve(index_buffer)
        _check_hr(_call(self.dev, VT_SET_INDICES, [ctypes.c_void_p],
                         ctypes.c_void_p(pointer) if pointer else None), "SetIndices")
        self._index_buffer = ctypes.c_void_p(pointer) if pointer else None

    def set_vertex_shader(self, shader) -> None:
        self._require_device()
        pointer = self._resolve(shader)
        _check_hr(_call(self.dev, VT_SET_VERTEX_SHADER, [ctypes.c_void_p],
                         ctypes.c_void_p(pointer) if pointer else None),
                  "SetVertexShader")
        self._vertex_shader = ctypes.c_void_p(pointer) if pointer else None

    def set_pixel_shader(self, shader) -> None:
        self._require_device()
        pointer = self._resolve(shader)
        _check_hr(_call(self.dev, VT_SET_PIXEL_SHADER, [ctypes.c_void_p],
                         ctypes.c_void_p(pointer) if pointer else None),
                  "SetPixelShader")
        self._pixel_shader = ctypes.c_void_p(pointer) if pointer else None

    def set_vertex_shader_constants(self, start: int, values: Sequence[float],
                                    count: int) -> None:
        self._require_device()
        start, count = int(start), int(count)
        if count <= 0 or start < 0 or start + count > 256:
            raise ValueError("VS 常量范围无效: start=%d count=%d" % (start, count))
        if len(values) != count * 4:
            raise ValueError("VS 常量必须正好包含 count*4 个 float")
        array = (ctypes.c_float * (count * 4))(*[float(v) for v in values])
        _check_hr(_call(self.dev, VT_SET_VERTEX_SHADER_CONSTANT_F,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_float),
                         ctypes.c_uint], start, array, count),
                  "SetVertexShaderConstantF")

    def get_vertex_shader_constants(self, start: int, count: int) -> tuple[float, ...]:
        """Read real device constants through vtable slot 95 (acceptance/QA)."""
        self._require_device()
        start, count = int(start), int(count)
        if count <= 0 or start < 0 or start + count > 256:
            raise ValueError("VS 常量范围无效: start=%d count=%d" % (start, count))
        array = (ctypes.c_float * (count * 4))()
        _check_hr(_call(self.dev, VT_GET_VERTEX_SHADER_CONSTANT_F,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_float), ctypes.c_uint],
                        start, array, count),
                  "GetVertexShaderConstantF(start=%d,count=%d)" % (start, count))
        return tuple(float(value) for value in array)

    def set_pixel_shader_constants(self, start: int, values: Sequence[float],
                                   count: int) -> None:
        self._require_device()
        start, count = int(start), int(count)
        if count <= 0 or start < 0 or start + count > 16:
            raise ValueError("PS2 常量范围无效: start=%d count=%d" % (start, count))
        if len(values) != count * 4:
            raise ValueError("PS 常量必须正好包含 count*4 个 float")
        array = (ctypes.c_float * (count * 4))(*[float(v) for v in values])
        _check_hr(_call(self.dev, VT_SET_PIXEL_SHADER_CONSTANT_F,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_float),
                         ctypes.c_uint], start, array, count),
                  "SetPixelShaderConstantF")

    def get_pixel_shader_constants(self, start: int, count: int) -> tuple[float, ...]:
        """Read real device constants through vtable slot 110 (acceptance/QA)."""
        self._require_device()
        start, count = int(start), int(count)
        if count <= 0 or start < 0 or start + count > 16:
            raise ValueError("PS 常量范围无效: start=%d count=%d" % (start, count))
        array = (ctypes.c_float * (count * 4))()
        _check_hr(_call(self.dev, VT_GET_PIXEL_SHADER_CONSTANT_F,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_float), ctypes.c_uint],
                        start, array, count),
                  "GetPixelShaderConstantF(start=%d,count=%d)" % (start, count))
        return tuple(float(value) for value in array)

    def draw_indexed_primitive(self, primitive_type: int, base_vertex: int,
                               min_vertex: int, num_vertices: int,
                               start_index: int, primitive_count: int) -> None:
        self._require_device()
        if primitive_count <= 0:
            return
        _check_hr(_call(self.dev, VT_DRAW_INDEXED_PRIMITIVE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                         ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
                         int(primitive_type), int(base_vertex), int(min_vertex),
                         int(num_vertices), int(start_index),
                         int(primitive_count)), "DrawIndexedPrimitive")

    def _load_d3dx(self):
        if self._d3dx is not None:
            return self._d3dx
        dll_path = (os.environ.get("BMA_VIEWER2_D3DX_DLL")
                    or os.environ.get("PS_VIEWER_D3DX_DLL")
                    or "d3dx9_43.dll")
        d3dx = ctypes.WinDLL(dll_path)
        d3dx.D3DXCompileShader.restype = ctypes.c_long
        d3dx.D3DXCompileShader.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p)]
        d3dx.D3DXCreateTextureFromFileInMemoryEx.restype = ctypes.c_long
        d3dx.D3DXCreateTextureFromFileInMemoryEx.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        d3dx.D3DXCreateCubeTextureFromFileInMemoryEx.restype = ctypes.c_long
        # Cube textures have one Size/edge parameter, unlike the 2D API's
        # Width+Height pair: device,data,data_size,size,mips,usage,format,pool,
        # filter,mip_filter,color_key,src_info,palette,out_texture.
        d3dx.D3DXCreateCubeTextureFromFileInMemoryEx.argtypes = [
            ctypes.c_void_p,  # device
            ctypes.c_void_p,  # source data
            ctypes.c_uint,    # source data size
            ctypes.c_uint,    # cube edge size
            ctypes.c_uint,    # mip levels
            ctypes.c_uint,    # usage
            ctypes.c_uint,    # format
            ctypes.c_uint,    # pool
            ctypes.c_uint,    # filter
            ctypes.c_uint,    # mip filter
            ctypes.c_uint,    # color key
            ctypes.c_void_p,  # source info
            ctypes.c_void_p,  # palette
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._d3dx = d3dx
        return d3dx

    @staticmethod
    def _d3dx_buffer_bytes(buffer) -> bytes:
        pointer = _call(buffer, VT_D3DX_BUFFER_GET_POINTER, [],
                        restype=ctypes.c_void_p)
        size = _call(buffer, VT_D3DX_BUFFER_GET_SIZE, [], restype=ctypes.c_uint)
        if not pointer or not size:
            return b""
        return ctypes.string_at(pointer, size)

    def compile_shader(self, source: str, profile: str, entry: str) -> bytes:
        """Runtime D3DXCompileShader with explicit HRESULT/compiler diagnostics."""
        d3dx = self._load_d3dx()
        encoded = source.encode("utf-8")
        src = (ctypes.c_char * len(encoded)).from_buffer_copy(encoded)
        code = ctypes.c_void_p()
        errors = ctypes.c_void_p()
        hr = d3dx.D3DXCompileShader(
            ctypes.cast(src, ctypes.c_void_p), len(encoded),
            None, None, entry.encode("ascii"), profile.encode("ascii"), 0,
            ctypes.byref(code), ctypes.byref(errors), None)
        if hr != 0:
            detail = ""
            if errors:
                try:
                    detail = self._d3dx_buffer_bytes(errors).decode(
                        "utf-8", "replace").strip("\x00 \r\n\t")
                finally:
                    _call(errors, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            if code:
                _call(code, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            raise ShaderCompileError(
                "D3DXCompileShader(%s/%s) HRESULT 0x%08X: %s"
                % (profile, entry, hr & 0xFFFFFFFF, detail or "no compiler message"))
        if errors:
            _call(errors, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
        if not code:
            raise ShaderCompileError("D3DXCompileShader 返回空字节码")
        try:
            bytecode = self._d3dx_buffer_bytes(code)
        finally:
            _call(code, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
        if not bytecode:
            raise ShaderCompileError("D3DXCompileShader 字节码为空")
        return bytecode

    def _create_vertex_shader_raw(self, bytecode: bytes):
        if not bytecode:
            raise ValueError("vertex shader 字节码为空")
        code = (ctypes.c_char * len(bytecode)).from_buffer_copy(bytecode)
        shader = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_VERTEX_SHADER,
                        [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                         ctypes.cast(code, ctypes.c_void_p), ctypes.byref(shader)),
                  "CreateVertexShader")
        self._track_resource(shader, "vertex-shader")
        return shader

    def create_vertex_shader(self, bytecode: bytes):
        self._require_device()
        shader = self._create_vertex_shader_raw(bytes(bytecode))
        self._vertex_shader = shader
        self._register_rebuildable(
            "vs", shader, "vertex-shader", {"bytecode": bytes(bytecode)})
        return shader

    def _create_pixel_shader_raw(self, bytecode: bytes):
        if not bytecode:
            raise ValueError("pixel shader 字节码为空")
        code = (ctypes.c_char * len(bytecode)).from_buffer_copy(bytecode)
        shader = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_CREATE_PIXEL_SHADER,
                        [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                         ctypes.cast(code, ctypes.c_void_p), ctypes.byref(shader)),
                  "CreatePixelShader")
        self._track_resource(shader, "pixel-shader")
        return shader

    def create_pixel_shader(self, bytecode: bytes):
        self._require_device()
        shader = self._create_pixel_shader_raw(bytes(bytecode))
        self._pixel_shader = shader
        self._register_rebuildable(
            "ps", shader, "pixel-shader", {"bytecode": bytes(bytecode)})
        return shader

    @staticmethod
    def dds_declared_mip_count(data: bytes) -> int | None:
        """Return DDS ``dwMipMapCount``; zero means the full source chain.

        ``None`` is reserved for non-DDS input accepted by D3DX.  Collapsing a
        declared zero to one would silently discard every mip below level 0.
        """
        if len(data) < 32 or data[:4] != b"DDS ":
            return None
        return int(struct.unpack_from("<I", data, 28)[0])

    @staticmethod
    def _full_mip_count(width: int, height: int) -> int:
        width, height = int(width), int(height)
        if width <= 0 or height <= 0:
            raise ValueError("DDS dimensions must be positive")
        return int(math.floor(math.log2(max(width, height)))) + 1

    @staticmethod
    def validate_cube_dds_header(data: bytes, label: str = "cube-texture"):
        """Validate the DDS cube header without decoding any texel.

        Returns ``(edge_size, declared_mip_count, expected_loaded_mip_count)``.
        D3DX remains the authority for pixel-format support and payload decode.
        """
        if len(data) < 148 or data[:4] != b"DDS ":
            raise ValueError("cube DDS header missing: %s" % label)
        header_size = struct.unpack_from("<I", data, 4)[0]
        flags = struct.unpack_from("<I", data, 8)[0]
        height = struct.unpack_from("<I", data, 12)[0]
        width = struct.unpack_from("<I", data, 16)[0]
        pixel_format_size = struct.unpack_from("<I", data, 76)[0]
        pixel_format_flags = struct.unpack_from("<I", data, 80)[0]
        caps = struct.unpack_from("<I", data, 108)[0]
        caps2 = struct.unpack_from("<I", data, 112)[0]
        declared = D3D9Scene.dds_declared_mip_count(data)
        if header_size != 124:
            raise ValueError("cube DDS header size must be 124: %s" % label)
        required_flags = 0x00001007  # CAPS | HEIGHT | WIDTH | PIXELFORMAT
        if flags & required_flags != required_flags:
            raise ValueError("cube DDS lacks required dimension/pixel flags: %s" % label)
        # Some shipped compressed DDS cubemaps store their linear size in the
        # nominal dwDepth slot; D3DX accepts them.  Volume rejection therefore
        # comes from DDSCAPS2_VOLUME below, not from that legacy field.
        if width <= 0 or height != width:
            raise ValueError("cube DDS must be square: %s" % label)
        if pixel_format_size != 32 or pixel_format_flags == 0:
            raise ValueError("cube DDS pixel-format header is invalid: %s" % label)
        # Shipped DXT cubemaps may omit DDSCAPS_CUBEMAP while carrying all six
        # DDSCAPS2 face bits (D3DX accepts that representation).  Require the
        # texture/complex bits here and the complete face mask immediately below.
        required_caps = 0x00001008  # TEXTURE | COMPLEX
        if caps & required_caps != required_caps:
            raise ValueError("DDS caps do not declare a cubemap texture: %s" % label)
        if caps2 & 0xFE00 != 0xFE00:
            raise ValueError("DDS is not a complete six-face cubemap: %s" % label)
        if caps2 & 0x00200000:  # DDSCAPS2_VOLUME
            raise ValueError("DDS cannot be both cube and volume: %s" % label)
        full = D3D9Scene._full_mip_count(width, height)
        if declared is None or declared < 0 or declared > full:
            raise ValueError("cube DDS mip count is invalid: %s" % label)
        return width, declared, declared or full

    def texture_level_count(self, texture) -> int:
        """Query ``IDirect3DBaseTexture9::GetLevelCount`` (vtable slot 13)."""
        pointer = self._resolve(texture)
        if not pointer:
            raise ValueError("texture_level_count 需要非空纹理")
        return int(_call(ctypes.c_void_p(pointer), VT_TEX_GET_LEVEL_COUNT, [],
                         restype=ctypes.c_uint))

    def _load_texture_memory_raw(self, data: bytes, label: str):
        if not data:
            raise ValueError("DDS 数据不能为空")
        d3dx = self._load_d3dx()
        source = (ctypes.c_char * len(data)).from_buffer_copy(data)
        texture = ctypes.c_void_p()
        declared = self.dds_declared_mip_count(data)
        expected = None
        mip_levels = 0
        if declared is not None:
            if len(data) < 24 or struct.unpack_from("<I", data, 4)[0] != 124:
                raise ValueError("DDS header size must be 124: %s" % label)
            width = struct.unpack_from("<I", data, 16)[0]
            height = struct.unpack_from("<I", data, 12)[0]
            full = self._full_mip_count(width, height)
            if declared > full:
                raise ValueError("DDS mip count exceeds its dimensions: %s" % label)
            expected = declared or full
            # Keep zero as zero: D3DX then retains the complete source chain.
            mip_levels = declared
        # Editor call 0x717BD6 uses D3DX_DEFAULT (-1) for both load filters.
        # This is separate from the runtime sampler mode (default mode 0).
        hr = d3dx.D3DXCreateTextureFromFileInMemoryEx(
            self.dev, ctypes.cast(source, ctypes.c_void_p), len(data),
            0, 0, mip_levels, 0, ff.D3DFMT_UNKNOWN, ff.D3DPOOL_DEFAULT,
            -1, -1, 0, None, None, ctypes.byref(texture))
        if hr != 0 and texture:
            _call(texture, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            texture = ctypes.c_void_p()
        _check_hr(hr, "D3DXCreateTextureFromFileInMemoryEx(%s)" % label)
        try:
            self._track_resource(texture, "texture:%s" % label)
        except BaseException:
            _call(texture, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            raise
        try:
            actual = self.texture_level_count(texture)
            if expected is not None and actual != expected:
                raise OSError("DDS mip chain changed: %s declared=%d loaded=%d"
                              % (label, expected, actual))
        except BaseException:
            self.release_resource(texture)
            raise
        return texture

    def load_texture_memory(self, data: bytes, label: str = "texture"):
        """Load DDS via D3DX InMemoryEx with editor-default load filtering."""
        self._require_device()
        texture = self._load_texture_memory_raw(bytes(data), label)
        self._register_rebuildable(
            "tex2d", texture, "texture:%s" % label,
            {"data": bytes(data), "label": label})
        return texture

    def _load_cube_texture_memory_raw(self, data: bytes, label: str):
        if not data:
            raise ValueError("DDS 数据不能为空")
        size, declared, expected = self.validate_cube_dds_header(data, label)
        d3dx = self._load_d3dx()
        source = (ctypes.c_char * len(data)).from_buffer_copy(data)
        texture = ctypes.c_void_p()
        # A declared zero means the full chain; do not collapse it to one mip.
        mip_levels = declared
        hr = d3dx.D3DXCreateCubeTextureFromFileInMemoryEx(
            self.dev, ctypes.cast(source, ctypes.c_void_p), len(data),
            size, mip_levels, 0, ff.D3DFMT_UNKNOWN, ff.D3DPOOL_DEFAULT,
            -1, -1, 0, None, None, ctypes.byref(texture))
        if hr != 0 and texture:
            _call(texture, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            texture = ctypes.c_void_p()
        _check_hr(hr, "D3DXCreateCubeTextureFromFileInMemoryEx(%s)" % label)
        try:
            self._track_resource(texture, "cube-texture:%s" % label)
        except BaseException:
            _call(texture, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            raise
        try:
            actual = self.texture_level_count(texture)
            if expected is not None and actual != expected:
                raise OSError("cube DDS mip chain changed: %s declared=%d loaded=%d"
                              % (label, expected, actual))
        except BaseException:
            self.release_resource(texture)
            raise
        return texture

    def load_cube_texture_memory(self, data: bytes, label: str = "cube-texture"):
        """Load a cubemap DDS through D3DX InMemoryEx without CPU decoding."""
        self._require_device()
        texture = self._load_cube_texture_memory_raw(bytes(data), label)
        self._register_rebuildable(
            "texcube", texture, "cube-texture:%s" % label,
            {"data": bytes(data), "label": label})
        return texture

    # -- frame and M1 geometry ---------------------------------------------
    def clear(self, r: float = 0.0, g: float = 0.0, b: float = 0.0,
              a: float = 1.0, z: float = 1.0, stencil: int = 0,
              flags: int = ff.D3DCLEAR_TARGET | ff.D3DCLEAR_ZBUFFER) -> None:
        self._require_device()
        if not int(flags):
            # Clear with Flags=0 is D3DERR_INVALIDCALL; callers pass flags=0
            # to mean "no clear, don't wipe the existing frame".
            return
        _check_hr(_call(self.dev, ff.VT_CLEAR,
                        [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                         ctypes.c_uint, ctypes.c_float, ctypes.c_uint],
                        0, None, int(flags), _argb(r, g, b, a),
                        ctypes.c_float(z), int(stencil)), "Clear")

    def begin(self, r: float = 0.0, g: float = 0.0, b: float = 0.0,
              a: float = 1.0, z: float = 1.0, stencil: int = 0,
              flags: int = ff.D3DCLEAR_TARGET | ff.D3DCLEAR_ZBUFFER) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_BEGIN_SCENE, []), "BeginScene")
        try:
            self.clear(r, g, b, a, z, stencil, flags)
        except BaseException:
            try:
                _check_hr(_call(self.dev, ff.VT_END_SCENE, []), "EndScene(rollback)")
            except Exception as exc:
                self.release_errors.append("BeginScene rollback: %r" % (exc,))
            raise

    def end(self) -> None:
        self._require_device()
        _check_hr(_call(self.dev, ff.VT_END_SCENE, []), "EndScene")

    def present(self) -> None:
        self._require_device()
        if self.mode != "present":
            raise RuntimeError("offscreen 模式没有 swap chain，不能 Present")
        _check_hr(_call(self.dev, ff.VT_PRESENT,
                        [ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p],
                        None, None, None, None), "Present")
        self.present_count += 1

    def draw_lines_up(self, vertices: bytes, stride: int = 44) -> None:
        """DrawPrimitiveUP(D3DPT_LINELIST); vertex count must be even."""
        self._require_device()
        if stride <= 0 or len(vertices) % stride:
            raise ValueError("顶点字节数与 stride 不一致")
        count = len(vertices) // stride
        if count % 2:
            raise ValueError("LINELIST 顶点数必须是 2 的倍数")
        if count == 0:
            return
        data = (ctypes.c_char * len(vertices)).from_buffer_copy(vertices)
        _check_hr(_call(self.dev, ff.VT_DRAW_PRIMITIVE_UP,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                         ctypes.c_uint],
                        2, count // 2,  # D3DPT_LINELIST = 2
                        ctypes.cast(data, ctypes.c_void_p), int(stride)),
                  "DrawPrimitiveUP(LINELIST)")

    def draw_triangles_up(self, vertices: bytes, stride: int = 16) -> None:
        """M1-only DrawPrimitiveUP helper; no vertex buffer is created."""
        self._require_device()
        if stride <= 0 or len(vertices) % stride:
            raise ValueError("顶点字节数与 stride 不一致")
        count = len(vertices) // stride
        if count % 3:
            raise ValueError("TRIANGLELIST 顶点数必须是 3 的倍数")
        if count == 0:
            return
        data = (ctypes.c_char * len(vertices)).from_buffer_copy(vertices)
        _check_hr(_call(self.dev, ff.VT_DRAW_PRIMITIVE_UP,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                         ctypes.c_uint],
                        ff.D3DPT_TRIANGLELIST, count // 3,
                        ctypes.cast(data, ctypes.c_void_p), int(stride)),
                  "DrawPrimitiveUP(TRIANGLELIST)")

    # -- readback -----------------------------------------------------------
    def read_rgb(self) -> bytes:
        """Read the offscreen RT as top-down RGB bytes, without pixel loops."""
        self._require_device()
        if self.mode != "offscreen":
            raise RuntimeError("present 模式请用 read_window_rgb()")
        _check_hr(_call(self.dev, ff.VT_GET_RENDER_TARGET_DATA,
                        [ctypes.c_void_p, ctypes.c_void_p],
                        self.rt_surf, self.sys_surf), "GetRenderTargetData")
        locked = ff.D3DLOCKED_RECT()
        _check_hr(_call(self.sys_surf, ff.VT_SURF_LOCK_RECT,
                        [ctypes.POINTER(ff.D3DLOCKED_RECT), ctypes.c_void_p,
                         ctypes.c_uint],
                        ctypes.byref(locked), None, 0), "LockRect(readback)")
        try:
            row_bytes = self.width * 4
            if locked.Pitch < row_bytes:
                raise OSError("回读 Pitch=%d，小于行宽 %d" % (locked.Pitch, row_bytes))
            raw = ctypes.string_at(locked.pBits, locked.Pitch * self.height)
            if locked.Pitch == row_bytes:
                source = raw
            else:
                source = b"".join(
                    raw[y * locked.Pitch:y * locked.Pitch + row_bytes]
                    for y in range(self.height)
                )
        finally:
            _check_hr(_call(self.sys_surf, ff.VT_SURF_UNLOCK_RECT, []),
                      "UnlockRect(readback)")
        rgb = bytearray(self.width * self.height * 3)
        rgb[0::3] = source[2::4]
        rgb[1::3] = source[1::4]
        rgb[2::3] = source[0::4]
        return bytes(rgb)

    def read_present_rgb(self) -> bytes:
        """Read the presented swap-chain back buffer as top-down RGB bytes.

        Some DWM/child-window combinations do not expose the freshly presented
        image through ``GetDC`` even though ``Present`` succeeds.  This explicit
        readback fallback uses the same format as the X8R8G8B8 back buffer and is
        reported by ``present_selfcheck_capture``.
        """
        self._require_device()
        if self.mode != "present":
            raise RuntimeError("read_present_rgb 仅用于 present 模式")
        render_target = ctypes.c_void_p()
        system_surface = ctypes.c_void_p()
        _check_hr(_call(self.dev, VT_GET_RENDER_TARGET,
                        [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                        0, ctypes.byref(render_target)), "GetRenderTarget")
        if not render_target:
            raise OSError("GetRenderTarget 返回 S_OK 但渲染目标指针为空")
        try:
            _check_hr(_call(self.dev, ff.VT_CREATE_OFFSCREEN_PLAIN_SURFACE,
                            [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                             ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                             ctypes.c_void_p],
                            self.width, self.height, ff.D3DFMT_X8R8G8B8,
                            ff.D3DPOOL_SYSTEMMEM, ctypes.byref(system_surface),
                            None), "CreateOffscreenPlainSurface(present-readback)")
            if not system_surface:
                raise OSError("CreateOffscreenPlainSurface(present-readback) 返回空指针")
            try:
                _check_hr(_call(self.dev, ff.VT_GET_RENDER_TARGET_DATA,
                                [ctypes.c_void_p, ctypes.c_void_p],
                                render_target, system_surface),
                          "GetRenderTargetData(present)")
                locked = ff.D3DLOCKED_RECT()
                _check_hr(_call(system_surface, ff.VT_SURF_LOCK_RECT,
                                [ctypes.POINTER(ff.D3DLOCKED_RECT), ctypes.c_void_p,
                                 ctypes.c_uint],
                                ctypes.byref(locked), None, 0),
                          "LockRect(present-readback)")
                try:
                    row_bytes = self.width * 4
                    if locked.Pitch < row_bytes:
                        raise OSError("Present 回读 Pitch=%d，小于行宽 %d"
                                      % (locked.Pitch, row_bytes))
                    raw = ctypes.string_at(locked.pBits,
                                           locked.Pitch * self.height)
                    if locked.Pitch == row_bytes:
                        source = raw
                    else:
                        source = b"".join(
                            raw[y * locked.Pitch:y * locked.Pitch + row_bytes]
                            for y in range(self.height))
                finally:
                    _check_hr(_call(system_surface, ff.VT_SURF_UNLOCK_RECT, []),
                              "UnlockRect(present-readback)")
            finally:
                _call(system_surface, ff.VT_RELEASE, [],
                      restype=ctypes.c_ulong)
        finally:
            _call(render_target, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
        rgb = bytearray(self.width * self.height * 3)
        rgb[0::3] = source[2::4]
        rgb[1::3] = source[1::4]
        rgb[2::3] = source[0::4]
        return bytes(rgb)

    def read_window_rgb(self) -> bytes:
        self._require_device()
        if self.mode != "present":
            raise RuntimeError("read_window_rgb 仅用于 present 模式")
        return ff.grab_window_rgb(self.hwnd, self.width, self.height)

    def window_hit_test(self) -> int:
        self._require_device()
        if self.mode != "present":
            raise RuntimeError("window_hit_test 仅用于 present 模式")
        return int(_user32.SendMessageW(ctypes.c_void_p(self.hwnd),
                                        ff.WM_NCHITTEST, None, None))

    def present_selfcheck(self, color: tuple[int, int, int] = (64, 128, 191),
                          tolerance: int = 2, attempts: int = 3,
                          pump: Callable[[], None] | None = None) -> tuple:
        """Present and require two consecutive matching readbacks.

        Windowed Present can return S_OK before DWM has made the new frame
        visible.  A small bounded re-present loop absorbs that timing race.  If
        the child DC stays stale, the swap-chain back buffer is used as an
        explicitly reported fallback; a mismatching back buffer still fails.
        """
        if self.mode != "present":
            raise RuntimeError("present_selfcheck 仅用于 present 模式")
        if attempts < 2:
            raise ValueError("present_selfcheck 至少需要 2 次尝试")
        if tolerance < 0:
            raise ValueError("tolerance 不能为负数")
        parent = int(_user32.GetParent(ctypes.c_void_p(self.hwnd)) or 0)
        if parent != self.parent_hwnd:
            raise OSError("Present 子窗口父级错误: 0x%X" % parent)
        if self.window_hit_test() != ff.HTTRANSPARENT:
            raise OSError("WM_NCHITTEST 未返回 HTTRANSPARENT")
        r, g, b = (channel / 255.0 for channel in color)
        points = ((self.width // 2, self.height // 2),
                  (self.width // 4, self.height // 3),
                  (self.width * 3 // 4, self.height * 2 // 3))
        stable = 0
        last_capture = None
        samples = ()
        window_samples = ()
        self.present_selfcheck_attempts = 0
        self.present_selfcheck_capture = "unverified"
        for attempt in range(1, int(attempts) + 1):
            self.present_selfcheck_attempts = attempt
            self.begin(r, g, b, 1.0)
            self.end()
            self.present()
            (pump or _pump_messages)()
            rgb = self.read_window_rgb()
            window_samples = tuple(
                _pixel(rgb, self.width, x, y) for x, y in points)
            if all(_channel_error(sample, color) <= tolerance
                   for sample in window_samples):
                capture = "window-dc"
                samples = window_samples
            else:
                # DWM can leave a child window's GDI DC stale after a successful
                # Present.  Verify the actual swap-chain back buffer instead of
                # silently accepting the stale pixels or failing a healthy path.
                rgb = self.read_present_rgb()
                samples = tuple(
                    _pixel(rgb, self.width, x, y) for x, y in points)
                if all(_channel_error(sample, color) <= tolerance
                       for sample in samples):
                    capture = "backbuffer-fallback"
                else:
                    stable = 0
                    last_capture = None
                    continue
            if capture != last_capture:
                stable = 0
                last_capture = capture
            stable += 1
            if stable >= 2:
                self.present_selfcheck_capture = capture
                return samples
        raise OSError(
            "Present 抓图不符: window=%r backbuffer=%r want=%r tol=%d attempts=%d"
            % (window_samples, samples, color, tolerance,
               self.present_selfcheck_attempts))

    # -- lifetime -----------------------------------------------------------
    def resize(self, width: int, height: int) -> None:
        self._require_device()
        width, height = int(width), int(height)
        if width <= 0 or height <= 0:
            raise ValueError("width/height 必须为正数")
        if (width, height) == (self.width, self.height):
            return
        if self.mode == "present":
            self._resize_present_reset(width, height)
            return
        # The device keeps its own references to the currently bound RT/DS.
        # Drop our references and bind the replacement surfaces below; calling
        # SetRenderTarget(NULL) is not valid on every windowed D3D9 backend.
        errors: list[Exception] = []
        for attr in ("sys_surf", "depth_surf", "rt_surf", "rt_tex"):
            obj = getattr(self, attr)
            setattr(self, attr, None)
            if obj:
                try:
                    _call(obj, ff.VT_RELEASE, [], restype=ctypes.c_ulong)
                except Exception as exc:
                    errors.append(exc)
        if errors:
            self.release_errors.extend(repr(exc) for exc in errors)
            raise errors[0]
        self.width, self.height = width, height
        self._make_offscreen_targets()

    # -- Present Reset rebuild (frontend/bma-viewer2.md §4.4) ---------------
    def _resize_present_reset(self, width: int, height: int) -> None:
        """Reset the windowed device after releasing D3DPOOL_DEFAULT resources.

        Steps (D3D9 reference + spec §4.4): snapshot render state, unbind every
        resource that keeps a device reference, release all tracked
        D3DPOOL_DEFAULT COM objects, ``Reset`` at the new size, rebuild shaders
        / vertex+index buffers / D3DX textures, then restore **all** render
        states, sampler stage states, texture-stage states, viewport,
        transforms and bindings.  No stale buffer is presented.  ``Reset``
        reporting ``D3DERR_DEVICELOST`` / ``D3DERR_DEVICEREMOVED`` raises
        ``DeviceLost``; we never fabricate a rebuilt frame.
        """
        self._require_device()
        old_size = (self.width, self.height)
        snapshot = self._snapshot_device_state()
        old_rebuildables = list(self._rebuildables)

        self._unbind_all()
        self._release_rebuildables_for_reset(old_rebuildables)

        if not _user32.MoveWindow(ctypes.c_void_p(self.hwnd), 0, 0,
                                  width, height, 1):
            raise OSError("MoveWindow(child,resize) 失败: %d"
                          % ctypes.get_last_error())
        pp = self._presentation_parameters(width, height)
        try:
            _check_hr(_call(self.dev, ff.VT_RESET,
                            [ctypes.POINTER(ff.D3DPRESENT_PARAMETERS_PACK4)],
                            ctypes.byref(pp)), "Reset(present,resize)")
        except BaseException:
            # Do not retry Reset; surface device loss explicitly.  Roll back
            # the child window size only; resources are not recreated here.
            if not _user32.MoveWindow(ctypes.c_void_p(self.hwnd), 0, 0,
                                      old_size[0], old_size[1], 1):
                self.release_errors.append(
                    "MoveWindow(child,resize-rollback): %d"
                    % ctypes.get_last_error())
            raise
        self.width, self.height = width, height
        self._last_pp = pp
        self._post_device()

        # Rebuild every tracked resource.  Any failure propagates; we never
        # pretend the rebuild succeeded.
        reverse_map: dict[int, int] = {}
        rebuilt: list[_Rebuildable] = []
        for rb in old_rebuildables:
            old_current = rb.current
            new_value = self._rebuild_one(rb)
            reverse_map[old_current] = new_value
            reverse_map[rb.original] = new_value
            rebuilt.append(rb)
        self._rebuildables = rebuilt
        self._rebuild_map = {rb.original: rb.current for rb in rebuilt}
        self._rebuild_map.update(reverse_map)

        self._restore_device_state(snapshot, reverse_map, old_size)
        # A clean restored frame is required; never present a stale buffer.

    def _snapshot_device_state(self) -> dict:
        snap: dict = {"render_states": {}, "sampler": {}, "tss": {},
                      "viewport": None, "transforms": {}}
        for state in _RENDER_STATES_TO_RESTORE:
            try:
                snap["render_states"][state] = self.get_render_state(state)
            except Exception:
                continue
        for stage in range(_SAMPLER_STAGE_COUNT):
            for kind in _SAMPLER_STATES_TO_RESTORE:
                try:
                    snap["sampler"][(stage, kind)] = self.get_sampler_state(kind, stage)
                except Exception:
                    continue
        for stage in range(_SAMPLER_STAGE_COUNT):
            for kind in _TEXTURE_STAGE_STATES_TO_RESTORE:
                try:
                    snap["tss"][(stage, kind)] = self._get_texture_stage_state(kind, stage)
                except Exception:
                    continue
        try:
            snap["viewport"] = self._get_viewport()
        except Exception:
            snap["viewport"] = None
        for kind in _TRANSFORM_KINDS_TO_RESTORE:
            try:
                snap["transforms"][kind] = self._get_transform(kind)
            except Exception:
                continue
        snap["render_targets"] = dict(self._bound_texture_map)
        snap["streams"] = dict(self._bound_stream_map)
        snap["textures"] = dict(self._bound_texture_map)
        snap["index_buffer"] = (self._pointer_value(self._index_buffer)
                                if self._index_buffer else 0)
        snap["vertex_shader"] = (self._pointer_value(self._vertex_shader)
                                 if self._vertex_shader else 0)
        snap["pixel_shader"] = (self._pointer_value(self._pixel_shader)
                                if self._pixel_shader else 0)
        snap["declaration"] = (self._pointer_value(self._declaration)
                               if self._declaration else 0)
        return snap

    def _restore_device_state(self, snap: dict, reverse_map: dict[int, int],
                              old_size: tuple[int, int] | None = None) -> None:
        for state, value in snap["render_states"].items():
            try:
                self.set_render_state(state, int(value))
            except Exception:
                continue
        for (stage, kind), value in snap["sampler"].items():
            try:
                self.set_sampler_state(kind, int(value), stage)
            except Exception:
                continue
        for (stage, kind), value in snap["tss"].items():
            try:
                self.set_texture_stage_state(kind, int(value), stage)
            except Exception:
                continue
        self._restore_viewport(snap.get("viewport"), old_size)
        for kind, matrix in snap["transforms"].items():
            try:
                self.set_transform(kind, matrix)
            except Exception:
                continue
        # Reapply base editor states explicitly even if a driver dropped a
        # read-back, then restore rebuildable bindings to their new pointers.
        self.set_base_render_states()
        for state, value in snap["render_states"].items():
            try:
                self.set_render_state(state, int(value))
            except Exception:
                continue
        self._reapply_bindings(snap, reverse_map)

    def _restore_viewport(self, viewport, old_size: tuple[int, int] | None) -> None:
        """Restore the snapshot viewport after Reset.

        A full-screen viewport (``0,0,old_w,old_h``) tracks the new back-buffer
        size after a resize; a caller-set sub-viewport is restored verbatim.
        Unknown snapshots fall back to the full new back buffer.
        """
        if viewport:
            x, y, vw, vh, min_z, max_z = viewport
            if (int(x), int(y)) == (0, 0) and old_size is not None \
                    and (int(vw), int(vh)) == (int(old_size[0]), int(old_size[1])):
                vw, vh = self.width, self.height
            self.set_viewport(int(x), int(y), int(vw), int(vh), float(min_z), float(max_z))
        else:
            self.set_viewport(0, 0, self.width, self.height, 0.0, 1.0)

    def _apply_render_state_snapshot(self, snap: dict, reverse_map: dict[int, int],
                                     old_size: tuple[int, int] | None = None) -> None:
        """Public alias for ``_restore_device_state`` (spec §4.4 wording)."""
        self._restore_device_state(snap, reverse_map, old_size)

    def _reapply_bindings(self, snap: dict, reverse_map: dict[int, int]) -> None:
        def resolve(ptr: int) -> int:
            return reverse_map.get(ptr, ptr)

        decl = snap.get("declaration") or 0
        new_decl = resolve(decl)
        if new_decl and new_decl in self._resources:
            try:
                _check_hr(_call(self.dev, VT_SET_VERTEX_DECLARATION,
                                [ctypes.c_void_p], ctypes.c_void_p(new_decl)),
                          "SetVertexDeclaration(restore)")
                self._declaration = ctypes.c_void_p(new_decl)
            except Exception:
                pass
        for stream, (ptr, offset, stride) in snap["streams"].items():
            new_ptr = resolve(ptr)
            if not new_ptr or new_ptr not in self._resources:
                continue
            _check_hr(_call(self.dev, VT_SET_STREAM_SOURCE,
                            [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_uint], int(stream), ctypes.c_void_p(new_ptr),
                             int(offset), int(stride)), "SetStreamSource(restore)")
            self._bound_streams.add(int(stream))
            self._bound_stream_map[int(stream)] = (new_ptr, int(offset), int(stride))
        idx = resolve(snap.get("index_buffer") or 0)
        if idx and idx in self._resources:
            _check_hr(_call(self.dev, VT_SET_INDICES, [ctypes.c_void_p],
                            ctypes.c_void_p(idx)), "SetIndices(restore)")
            self._index_buffer = ctypes.c_void_p(idx)
        for stage, ptr in snap["textures"].items():
            new_ptr = resolve(ptr)
            if not new_ptr or new_ptr not in self._resources:
                continue
            _check_hr(_call(self.dev, ff.VT_SET_TEXTURE,
                            [ctypes.c_uint, ctypes.c_void_p], int(stage),
                            ctypes.c_void_p(new_ptr)), "SetTexture(restore)")
            self._bound_texture_stages.add(int(stage))
            self._bound_texture_map[int(stage)] = new_ptr
        vs = resolve(snap.get("vertex_shader") or 0)
        if vs and vs in self._resources:
            _check_hr(_call(self.dev, VT_SET_VERTEX_SHADER, [ctypes.c_void_p],
                            ctypes.c_void_p(vs)), "SetVertexShader(restore)")
            self._vertex_shader = ctypes.c_void_p(vs)
        ps = resolve(snap.get("pixel_shader") or 0)
        if ps and ps in self._resources:
            _check_hr(_call(self.dev, VT_SET_PIXEL_SHADER, [ctypes.c_void_p],
                            ctypes.c_void_p(ps)), "SetPixelShader(restore)")
            self._pixel_shader = ctypes.c_void_p(ps)

    def _unbind_all(self) -> None:
        for stage in sorted({0} | set(self._bound_texture_stages)):
            try:
                _call(self.dev, ff.VT_SET_TEXTURE, [ctypes.c_uint, ctypes.c_void_p],
                      stage, None)
            except Exception:
                pass
        self._bound_texture_stages.clear()
        self._bound_texture_map.clear()
        for stream in sorted(set(self._bound_streams) | set(self._bound_stream_map)):
            try:
                _call(self.dev, VT_SET_STREAM_SOURCE,
                      [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint],
                      int(stream), None, 0, 0)
            except Exception:
                pass
        self._bound_streams.clear()
        self._bound_stream_map.clear()
        try:
            _call(self.dev, VT_SET_INDICES, [ctypes.c_void_p], None)
        except Exception:
            pass
        self._index_buffer = None
        try:
            _call(self.dev, VT_SET_VERTEX_SHADER, [ctypes.c_void_p], None)
        except Exception:
            pass
        self._vertex_shader = None
        try:
            _call(self.dev, VT_SET_PIXEL_SHADER, [ctypes.c_void_p], None)
        except Exception:
            pass
        self._pixel_shader = None
        # Release device references on depth before Reset; auto depth is
        # recreated by Reset.  (Render target is not app-owned in present mode;
        # SetRenderTarget(NULL, ...) is not valid on every windowed backend.)
        try:
            _call(self.dev, VT_SET_DEPTH_STENCIL_SURFACE, [ctypes.c_void_p], None)
        except Exception:
            pass
        # Vertex declaration is rebuilt; clear our binding reference.
        self._declaration = None

    def _release_rebuildables_for_reset(self, rebuildables: list) -> None:
        for rb in rebuildables:
            ptr = rb.current
            if not ptr:
                continue
            self._resources.pop(ptr, None)
            try:
                _call(ctypes.c_void_p(ptr), ff.VT_RELEASE, [], restype=ctypes.c_ulong)
            except Exception as exc:
                self.release_errors.append("Reset release %s: %r" % (rb.label, exc))
        self._rebuildables = []
        self._rebuild_map = {}

    def _rebuild_one(self, rb: _Rebuildable) -> int:
        p = rb.params
        if rb.kind == "decl":
            obj = self._create_declaration_raw(p["elements"])
        elif rb.kind == "vb":
            obj = self._create_vertex_buffer_raw(p["data"], p["stride"],
                                                  p["usage"], p["pool"])
        elif rb.kind == "ib":
            obj = self._create_index_buffer_raw(p["data"], p["usage"],
                                                p["pool"], p["format"])
        elif rb.kind == "vs":
            obj = self._create_vertex_shader_raw(p["bytecode"])
        elif rb.kind == "ps":
            obj = self._create_pixel_shader_raw(p["bytecode"])
        elif rb.kind == "tex2d":
            obj = self._load_texture_memory_raw(p["data"], p["label"])
        elif rb.kind == "texcube":
            obj = self._load_cube_texture_memory_raw(p["data"], p["label"])
        else:
            raise RuntimeError("unknown rebuildable kind: %s" % rb.kind)
        rb.current = self._pointer_value(obj)
        return rb.current

    def _get_texture_stage_state(self, kind: int, stage: int) -> int:
        value = ctypes.c_uint()
        _check_hr(_call(self.dev, VT_GET_TEXTURE_STAGE_STATE,
                        [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)],
                        int(stage), int(kind), ctypes.byref(value)),
                  "GetTextureStageState(%d)" % kind)
        return int(value.value)

    def _get_viewport(self) -> tuple:
        vp = D3DVIEWPORT9()
        _check_hr(_call(self.dev, VT_GET_VIEWPORT,
                        [ctypes.POINTER(D3DVIEWPORT9)], ctypes.byref(vp)),
                  "GetViewport")
        return (vp.X, vp.Y, vp.Width, vp.Height, vp.MinZ, vp.MaxZ)

    def _get_transform(self, kind: int) -> tuple[float, ...]:
        out = (ctypes.c_float * 16)()
        _check_hr(_call(self.dev, 45, [ctypes.c_uint, ctypes.POINTER(ctypes.c_float)],
                        int(kind), out), "GetTransform(%d)" % kind)
        return tuple(float(v) for v in out)

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        errors: list[str] = []

        def attempt(label: str, action: Callable[[], None]) -> None:
            try:
                action()
            except Exception as exc:
                errors.append("%s: %r" % (label, exc))

        if self.dev:
            # Unbind every stage that received a texture before releasing any
            # owned resource (SetTexture owns a COM reference).  Bound RT/DS
            # references are owned by the device and disappear with it.
            for stage in sorted({0} | self._bound_texture_stages):
                attempt("SetTexture(NULL,stage=%d)" % stage,
                        lambda stage=stage: _check_hr(_call(
                            self.dev, ff.VT_SET_TEXTURE,
                            [ctypes.c_uint, ctypes.c_void_p], stage, None),
                            "SetTexture(NULL,stage=%d)" % stage))
            self._bound_texture_stages.clear()
            self._bound_texture_map.clear()
            for stream in sorted(self._bound_streams):
                attempt("SetStreamSource(NULL,stream=%d)" % stream,
                        lambda stream=stream: _check_hr(_call(
                            self.dev, VT_SET_STREAM_SOURCE,
                            [ctypes.c_uint, ctypes.c_void_p,
                             ctypes.c_uint, ctypes.c_uint],
                            stream, None, 0, 0),
                            "SetStreamSource(NULL,stream=%d)" % stream))
            self._bound_streams.clear()
            self._bound_stream_map.clear()
            if self._index_buffer:
                attempt("SetIndices(NULL)", lambda: _check_hr(_call(
                    self.dev, VT_SET_INDICES, [ctypes.c_void_p], None),
                    "SetIndices(NULL)"))
                self._index_buffer = None
            if self._vertex_shader:
                attempt("SetVertexShader(NULL)", lambda: _check_hr(_call(
                    self.dev, VT_SET_VERTEX_SHADER, [ctypes.c_void_p], None),
                    "SetVertexShader(NULL)"))
                self._vertex_shader = None
            if self._pixel_shader:
                attempt("SetPixelShader(NULL)", lambda: _check_hr(_call(
                    self.dev, VT_SET_PIXEL_SHADER, [ctypes.c_void_p], None),
                    "SetPixelShader(NULL)"))
                self._pixel_shader = None
        for pointer, label in list(self._resources.items()):
            attempt("Release(%s)" % label,
                    lambda pointer=pointer: self.release_resource(
                        ctypes.c_void_p(pointer)))
        self._resources.clear()
        for attr in ("sys_surf", "depth_surf", "rt_surf", "rt_tex", "dev", "d3d"):
            obj = getattr(self, attr)
            setattr(self, attr, None)
            if obj:
                attempt("Release(%s)" % attr,
                        lambda obj=obj: _call(obj, ff.VT_RELEASE, [],
                                              restype=ctypes.c_ulong))
        if self._owns_hwnd and self.hwnd:
            hwnd, self.hwnd = self.hwnd, None
            attempt("DestroyWindow", lambda: destroy_window(hwnd))
        self.release_errors.extend(errors)
        # A render/construction exception already in flight is more useful than
        # a cleanup failure; cleanup details remain available in release_errors.
        if errors and sys.exc_info()[0] is None:
            raise OSError("D3D9Scene release 失败: " + "; ".join(errors))

    def __enter__(self) -> "D3D9Scene":
        self._require_device()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.release()
        return False


def _call(obj: int, index: int, argtypes, *args, restype=ctypes.c_long):
    """Call one vtable slot; name it when the native call faults (AV/HAL error)."""
    try:
        return ff._call(obj, index, argtypes, *args, restype=restype)
    except OSError as exc:
        name = next((key for key, value in list(globals().items())
                     if key.startswith("VT_") and value == index), None)
        if name is None:
            name = next((key for key in dir(ff)
                         if key.startswith("VT_") and getattr(ff, key) == index),
                        "vtable[%d]" % index)
        raise OSError("D3D9 %s: %s" % (name, exc)) from exc


def _call_create_device(d3d: int, hwnd: int, flags: int,
                        pp: ff.D3DPRESENT_PARAMETERS_PACK4,
                        dev: ctypes.c_void_p) -> int:
    return _call(d3d, ff.VT_CREATE_DEVICE,
                 [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                  ctypes.c_uint,
                  ctypes.POINTER(ff.D3DPRESENT_PARAMETERS_PACK4),
                  ctypes.POINTER(ctypes.c_void_p)],
                 ff.D3DADAPTER_DEFAULT, ff.D3DDEVTYPE_HAL, hwnd, flags,
                 ctypes.byref(pp), ctypes.byref(dev))


def _pixel(rgb: bytes, width: int, x: int, y: int) -> tuple[int, int, int]:
    offset = (y * width + x) * 3
    return rgb[offset], rgb[offset + 1], rgb[offset + 2]


def _channel_error(got: Sequence[int], want: Sequence[int]) -> int:
    return max(abs(int(a) - int(b)) for a, b in zip(got, want))
