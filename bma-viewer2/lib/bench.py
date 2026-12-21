"""Headless camera fitting, D3D9 rendering and PNG output.

M2 static rendering, M3a BSA animation, M3b1 per-family materials, M3b2a
material states, M3b2b1 tangent-space normal mapping, M3b2b2 TexGen2 and
M3b2c eight-light/height-fog debug paths share this renderer.  No Tk import
and no CPU rasterizer/per-vertex
skinning are used.
The historical module name is retained; M5 adds real headless benchmarking
(``run_benchmark``), 2x2 four-view montage (``render_montage``) and read-only
old-viewer comparison timing (``measure_old_viewer``).
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, field, replace
import math
import operator
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Sequence

import numpy as np

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import evidence  # noqa: E402  (same directory; needs _HERE on sys.path)

from animation import BsaAnimation  # noqa: E402
from d3d9_scene import (  # noqa: E402
    D3D9Scene,
    D3DPT_TRIANGLELIST,
)
from material_state import alpha_test_label, sampler_filter_state  # noqa: E402
from scene import C_ENV_FALLBACK, EngineRandom, Model2  # noqa: E402
from shaders import (  # noqa: E402
    C10_W,
    FogSettings,
    FOG_REGISTER_COUNT,
    FOG_REGISTER_START,
    LIGHT_ATTENUATION_REGISTER,
    LIGHT_REGISTER_START,
    LIGHT_SLOT_COUNT,
    NORMAL_DEBUG_REGISTER,
    PALETTE_BASE_REGISTER,
    PALETTE_REGISTER_COUNT,
    PS_ENTRY,
    PS_PROFILE,
    STATUS_LIGHT,
    STATUS_SAMPLER,
    UV_TRANSFORM_REGISTER,
    UV_TRANSFORM_REGISTER_COUNT,
    VERTEX_SHADER_SOURCE,
    VS_ENTRY,
    VS_PROFILE,
    identity_palette_upload,
    pack_dynamic_lights,
    pack_fog_upload,
    pack_palette_upload,
    pack_uv_transform_upload,
    pixel_shader_source,
    remap_palette,
    environment_vertex_shader_source,
    specular_vertex_shader_source,
)

VIEWS = ("front", "side", "top", "iso")
VIEW_PRESETS = {
    "front": (math.pi / 2.0, 0.0),
    "side": (0.0, 0.0),
    "top": (math.pi / 2.0, -math.pi / 2.0),
    "iso": (math.pi / 4.0, -math.pi / 6.0),
}
BACKGROUND_MID = (0.33, 0.35, 0.39)

# M4 shading PS variants (viewer-invented debug shading, not engine pixel-exact).
_SHADING_FLAT_PS = r'''
float4 ShadingColor : register(c0);
float4 viewer2_ps() : COLOR0 { return ShadingColor; }
'''
_SHADING_GRAY_PS = r'''
struct PSInput { float2 uv_base : TEXCOORD0; float4 light : TEXCOORD1; float3 normal_world : TEXCOORD2; float3 view_dir : TEXCOORD3; float4 uv_tertiary : TEXCOORD6; float4 uv_secondary : TEXCOORD7; };
float4 viewer2_ps(PSInput input) : COLOR0
{
    float3 n = normalize(input.normal_world);
    float3 L = normalize(float3(-1.0, 1.0, -1.0));
    float ndl = max(dot(n, L), 0.0);
    float g = 0.45 + 0.55 * ndl;
    return float4(g, g, g, 1.0);
}
'''
_SHADING_NORMAL_PS = r'''
struct PSInput { float2 uv_base : TEXCOORD0; float4 light : TEXCOORD1; float3 normal_world : TEXCOORD2; float3 view_dir : TEXCOORD3; float4 uv_tertiary : TEXCOORD6; float4 uv_secondary : TEXCOORD7; };
float4 viewer2_ps(PSInput input) : COLOR0
{
    float3 n = normalize(input.normal_world);
    return float4(n * 0.5 + 0.5, 1.0);
}
'''

# D3DRS_FILLMODE / D3D9 fill modes (d3d9types.h).  viewer-invented wireframe.
_D3DRS_FILLMODE = 8
_D3DFILL_WIREFRAME = 2
_D3DFILL_SOLID = 3


#: Unselected model colour while a group/material selection is active
#: (viewer 1 ``DIM_COLOR``, same triple).
_DIM_COLOR = (0.22, 0.22, 0.26, 1.0)


def _distinct_color(index: int) -> tuple[float, float, float, float]:
    """Deterministic distinct color for viewer group/material coloring."""
    palette = (
        (0.86, 0.42, 0.16, 1.0), (0.20, 0.68, 0.82, 1.0),
        (0.72, 0.30, 0.62, 1.0), (0.42, 0.74, 0.34, 1.0),
        (0.90, 0.78, 0.20, 1.0), (0.30, 0.45, 0.85, 1.0),
        (0.85, 0.30, 0.30, 1.0), (0.30, 0.78, 0.55, 1.0),
        (0.55, 0.55, 0.62, 1.0), (0.78, 0.50, 0.85, 1.0),
    )
    return palette[int(index) % len(palette)]
# Editor logic-units default light (backend/editor-model-display.md 4.6.2):
# engine-routine L1928084-1928118 -> engine-routine(dir=(1,-1,1), A=(1,1,1),
# B=(0.4,0.35,0.3), 1.0).  The direction is normalised by engine-routine itself;
# the sign of the stored vector (L vs travel) is unproven, so Viewer 2 picks
# the physically sensible reading: (1,-1,1) travels downward, and the shader
# receives its negation = direction *toward* the light.  Colour (1,1,1) and
# intensity 1.0 are exact and folded into the shader literal, so no colour
# register is uploaded.
EDITOR_AMBIENT = (0.4, 0.35, 0.3, 1.0)
# Editor logic-units preview lumi c1 upload (material updater case 0, shared
# by K_DiffuseLumi and K_DiffuseMaskLumi +0xB4):
#   c1 = T*(cLum + cDiffuse*colorB), colorB = (0.4, 0.35, 0.3).
# colorB is the light-colour constant written by the logic-units view; it is
# RGB, not a scalar 1.0.  Celestial wings cDiffuse=cLum=(1,1,1) -> c1=(1.4,1.35,1.3).
EDITOR_COLOR_B = (0.4, 0.35, 0.3)
EDITOR_LIGHT_DIRECTION = (-0.5773502691896258, 0.5773502691896258,
                          -0.5773502691896258)
DIR_LIGHT_REGISTER = 97
IDENTITY4 = (
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
)


def _normalize(vector: np.ndarray) -> np.ndarray:
    vector = np.asarray(vector, dtype=np.float64)
    length = float(np.linalg.norm(vector))
    if not math.isfinite(length) or length <= 1e-12:
        raise ValueError("相机方向无效")
    return vector / length


def _spherical_basis(yaw: float, pitch: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build the editor-backed yaw/pitch camera basis in game coordinates."""
    cos_pitch, sin_pitch = math.cos(pitch), math.sin(pitch)
    cos_yaw, sin_yaw = math.cos(yaw), math.sin(yaw)
    forward = np.array((
        cos_pitch * cos_yaw,
        sin_pitch,
        cos_pitch * sin_yaw,
    ))
    up_hint = np.array((
        -sin_pitch * cos_yaw,
        cos_pitch,
        -sin_pitch * sin_yaw,
    ))
    forward = _normalize(forward)
    right = _normalize(np.cross(up_hint, forward))
    true_up = _normalize(np.cross(forward, right))
    return forward, up_hint, right, true_up


def _view_hints(view: str) -> tuple[np.ndarray, np.ndarray]:
    """Return a preset's editor-convention forward and screen-up hint."""
    if view not in VIEW_PRESETS:
        raise ValueError("unknown view: %s" % view)
    forward, up_hint, _, _ = _spherical_basis(*VIEW_PRESETS[view])
    return forward, up_hint


def _view_basis(view: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if view not in VIEW_PRESETS:
        raise ValueError("unknown view: %s" % view)
    forward, _, right, true_up = _spherical_basis(*VIEW_PRESETS[view])
    return forward, right, true_up


@dataclass(frozen=True)
class Camera:
    name: str
    eye: np.ndarray
    target: np.ndarray
    forward: np.ndarray
    right: np.ndarray
    up: np.ndarray
    view_matrix: np.ndarray
    projection_matrix: np.ndarray
    view_proj: np.ndarray
    near: float
    far: float
    half_width: float
    half_height: float
    radius: float

    @property
    def view_proj_upload(self) -> tuple[float, ...]:
        """Row-vector View*Projection, transposed for SetVertexShaderConstantF."""
        return tuple(float(v) for v in self.view_proj.T.reshape(-1))


def material_positions(model: Model2, material_index: int) -> np.ndarray:
    """Vertex positions drawn by the groups bound to one material.

    Camera fitting normally uses every vertex.  An A/B that adds a slightly
    offset overlay copy therefore shifts the bounding box and the camera by a
    pixel or two, which pollutes the comparison.  Fitting only the base
    material keeps the camera identical between base and overlay variants.
    """
    index = operator.index(material_index)
    if not 0 <= index < len(model.materials):
        raise ValueError("fit material %d out of range: model has %d materials"
                         % (index, len(model.materials)))
    picked: set[int] = set()
    for group in model.groups:
        if int(group[1]) != index:
            continue
        start, count = int(group[2]), int(group[3])
        picked.update(int(v) for v in model.indices[start:start + count])
    if not picked:
        raise ValueError("fit material %d has no groups" % index)
    return np.asarray(model.V, dtype=np.float64)[sorted(picked)]


def fit_camera(model: Model2, view: str = "iso", width: int = 1024,
               height: int = 1024, zoom_pct: float = 100.0,
               positions: np.ndarray | None = None,
               yaw_pitch: tuple[float, float] | None = None) -> Camera:
    """Fit a Y-up orthographic camera; 200% makes the model appear twice as large.

    ``yaw_pitch`` lets the Tk UI orbit the camera with the same editor
    ``CamCtl_Maya_c`` spherical convention used by the presets.  Presets are
    used when it is omitted; the benchmark/montage paths stay deterministic.
    """
    if view not in VIEWS:
        raise ValueError("view must be one of %s" % (VIEWS,))
    if int(width) <= 0 or int(height) <= 0:
        raise ValueError("width/height must be positive")
    zoom_pct = float(zoom_pct)
    if not math.isfinite(zoom_pct) or zoom_pct <= 0:
        raise ValueError("zoom percentage must be finite and positive")
    points = np.asarray(model.V if positions is None else positions,
                        dtype=np.float64)
    if points.ndim != 2 or points.shape[1] < 3 or len(points) == 0:
        raise ValueError("camera fit requires non-empty (N,3) positions")
    if not np.isfinite(points[:, :3]).all():
        raise ValueError("camera fit positions contain NaN/Inf")
    points = points[:, :3]
    low, high = points.min(axis=0), points.max(axis=0)
    center = (low + high) * 0.5
    span = float(np.ptp(points, axis=0).max())
    if yaw_pitch is None:
        forward, right, up = _view_basis(view)
    else:
        forward, _, right, up = _spherical_basis(float(yaw_pitch[0]),
                                                 float(yaw_pitch[1]))
    relative = points - center
    x = relative @ right
    y = relative @ up
    half_width = float(np.max(np.abs(x)))
    half_height = float(np.max(np.abs(y)))
    aspect = float(width) / float(height)
    fit = max(half_height, half_width / max(aspect, 1e-12), span * 1e-3, 1e-4)
    fit *= 1.12  # fixed viewer margin, not an engine display parameter
    half_height = fit * (100.0 / zoom_pct)
    half_width = half_height * aspect
    radius = max(half_width, half_height, span * 0.5, 1e-3)
    distance = radius * 4.0 + max(span, 1.0) * 2.0
    eye = center - forward * distance
    near = max(0.01, radius * 0.001)
    far = distance + radius * 8.0 + max(span, 1.0)

    # Row-vector convention: v' = v @ View @ Projection.  Basis vectors are
    # therefore columns of View, and the homogeneous translation is row 3.
    view_matrix = np.array((
        (right[0], up[0], forward[0], 0.0),
        (right[1], up[1], forward[1], 0.0),
        (right[2], up[2], forward[2], 0.0),
        (-float(np.dot(right, eye)), -float(np.dot(up, eye)),
         -float(np.dot(forward, eye)), 1.0),
    ), dtype=np.float64)
    projection = np.array((
        (1.0 / half_width, 0.0, 0.0, 0.0),
        (0.0, 1.0 / half_height, 0.0, 0.0),
        (0.0, 0.0, 1.0 / (far - near), 0.0),
        (0.0, 0.0, -near / (far - near), 1.0),
    ), dtype=np.float64)
    view_proj = view_matrix @ projection
    return Camera(
        name=view, eye=eye, target=center, forward=forward, right=right,
        up=up, view_matrix=view_matrix, projection_matrix=projection,
        view_proj=view_proj, near=near, far=far,
        half_width=half_width, half_height=half_height, radius=radius)


def _background_rgb(background: Sequence[float]) -> tuple[int, int, int]:
    if len(background) not in (3, 4):
        raise ValueError("background must be RGB or RGBA")
    return tuple(int(round(float(background[i]) * 255.0)) for i in range(3))


def image_metrics(rgb: bytes, width: int, height: int,
                  background: Sequence[float] = BACKGROUND_MID) -> tuple[int, int, float, float]:
    """Return model/background pixel counts and ratios using clear-color distance."""
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError("RGB byte length mismatch: %d != %d" % (len(rgb), expected))
    pixels = np.frombuffer(rgb, dtype=np.uint8).reshape(height, width, 3)
    bg = np.asarray(_background_rgb(background), dtype=np.int16)
    delta = np.abs(pixels.astype(np.int16) - bg)
    background_mask = np.max(delta, axis=2) <= 1
    model_count = int(np.count_nonzero(~background_mask))
    background_count = int(np.count_nonzero(background_mask))
    total = width * height
    return model_count, background_count, model_count / total, background_count / total


class StaticRenderer:
    """One Model2 draw with optional BSA animation and per-group palettes."""

    def __init__(self, scene: D3D9Scene, model: Model2,
                 animation: BsaAnimation | None = None, frame: int = 0,
                 filter_mode: int = 1, alpha_test_override: bool = False,
                 normal_map_enabled: bool = True, fog_enabled: bool = False,
                 fog: FogSettings | None = None, lights: Sequence | None = None,
                 uv_time: float = 0.0):
        self.scene = scene
        self.model = model
        self.anim_time = float(uv_time)
        # Engine parity for +0x20 bit10 opacity flicker (bma-viewer2.md 7.7):
        # one shared MSVC rand() stream, materials stepped in index order.
        self._rand = EngineRandom()
        self._flickers = model.opacity_flickers()
        self.alpha_test_status = alpha_test_label(alpha_test_override)
        self.alpha_test_override = alpha_test_override
        self.normal_map_enabled = bool(normal_map_enabled)
        self.fog_enabled = bool(fog_enabled)
        self.fog = fog
        self.lights = lights
        self.filter_state = sampler_filter_state(filter_mode)
        self.filter_mode = self.filter_state.mode
        self.vertex_shader = None
        self.specular_vertex_shader = None
        self.environment_vertex_shader = None
        self.pixel_shaders: dict[tuple, object] = {}
        self.resources = None
        self.released = False
        self._in_scene = False
        self.animation: BsaAnimation | None = None
        self.frame = 0
        self._palette_frame: int | None = None
        self._group_palette_uploads: tuple[tuple[float, ...], ...] = ()
        self._last_palette_recomputed: bool = False
        self.last_timing: RenderTiming = RenderTiming()
        self._debug_light_upload: tuple[tuple[float, ...], tuple[float, ...]] | None = None
        self._fog_upload: tuple[float, ...] | None = None
        # M4 shading: texture / group / material / stored-normal + wireframe.
        self.shading_mode: str = "texture"
        self.highlight_index: int | None = None
        self.highlight_indices: set[int] = set()
        self.wireframe: bool = False
        self._shading_ps: dict[str, object] = {}
        self.set_animation(animation, frame)
        try:
            vs_code = scene.compile_shader(VERTEX_SHADER_SOURCE, VS_PROFILE, VS_ENTRY)
            self.vertex_shader = scene.create_vertex_shader(vs_code)
            spec_vs_code = scene.compile_shader(
                specular_vertex_shader_source(), VS_PROFILE, VS_ENTRY)
            self.specular_vertex_shader = scene.create_vertex_shader(spec_vs_code)
            env_vs_code = scene.compile_shader(
                environment_vertex_shader_source(), VS_PROFILE, VS_ENTRY)
            self.environment_vertex_shader = scene.create_vertex_shader(env_vs_code)
            self.resources = model.create_gpu_resources(scene)
            used_materials = sorted({int(group[1]) for group in model.groups})
            for material_index in used_materials:
                stage = self.effective_stage(material_index)
                key = stage.shader_key
                if key in self.pixel_shaders:
                    continue
                source = pixel_shader_source(stage)
                ps_code = scene.compile_shader(source, PS_PROFILE, PS_ENTRY)
                self.pixel_shaders[key] = scene.create_pixel_shader(ps_code)
            self._shading_ps["flat"] = scene.create_pixel_shader(
                scene.compile_shader(_SHADING_FLAT_PS, PS_PROFILE, PS_ENTRY))
            self._shading_ps["normal"] = scene.create_pixel_shader(
                scene.compile_shader(_SHADING_NORMAL_PS, PS_PROFILE, PS_ENTRY))
            self._shading_ps["gray"] = scene.create_pixel_shader(
                scene.compile_shader(_SHADING_GRAY_PS, PS_PROFILE, PS_ENTRY))
        except BaseException:
            self.release()
            raise

    @property
    def uv_time(self) -> float:
        """Legacy name for :attr:`anim_time` (the shared UV/opacity clock)."""
        return self.anim_time

    @uv_time.setter
    def uv_time(self, value: float) -> None:
        # Deterministic clock override used by acceptance renders.  The opacity
        # curve is stateful (random periods), so it only advances via advance().
        self.anim_time = float(value)

    def advance(self, dt: float) -> None:
        """Advance the shared animation clock one frame (the game executable engine-routine).

        UV transforms read ``anim_time`` directly; each bit10 material steps its
        own ``engine-routine`` state and rewrites its opacity.
        """
        dt = float(dt)
        if not math.isfinite(dt) or dt <= 0.0:
            return
        self.anim_time += dt
        for index in sorted(self._flickers):
            self._flickers[index].step(dt, self._rand.unit)

    def _material_opacity(self, material_index: int) -> int:
        flicker = self._flickers.get(int(material_index))
        if flicker is not None:
            return int(flicker.opacity)
        return int(self.model.materials[int(material_index)]["opacity"])

    def normal_map_fallback_reason(self, material_index: int) -> str:
        """Return an explicit reason when a normal family cannot use its PS."""
        stage = self.model.material_stage_map(material_index)
        if stage.ps_variant != "normal-map":
            return ""
        if not self.normal_map_enabled:
            return "viewer-disabled"
        if self.model.tangent_status != "raw-vfmt7":
            return "default-tangent-frame"
        if self.resources is None:
            return "resources-unavailable"
        textures = self.resources.material_textures[int(material_index)]
        if textures.handles.get("normal") is None or textures.paths.get("normal") is None:
            if any(line.startswith("texture=normal:error:")
                   for line in self.resources.texture_status):
                return "normal-texture-load-error"
            return "missing-normal-texture"
        return ""

    def effective_stage(self, material_index: int):
        """Resolve requested PS/samplers, excluding normal on explicit fallback."""
        stage = self.model.material_stage_map(material_index)
        if stage.ps_variant == "normal-map" and self.normal_map_fallback_reason(material_index):
            return replace(stage, normal=None, ps_variant="diffuse")
        return stage

    def set_animation(self, animation: BsaAnimation | None, frame: int = 0) -> None:
        """Bind a BSA to this exact model and select a validated frame."""
        if animation is not None:
            if animation.model is not self.model:
                raise ValueError("BSA animation belongs to a different Model2 instance")
            if not self.model.is_bma:
                raise ValueError("BSA animation requires a BMA, not BMS")
            frame = animation.frame_index(frame)
        else:
            try:
                frame = operator.index(frame)
            except TypeError as exc:
                raise ValueError("frame must be an integer") from exc
            if frame != 0:
                raise ValueError("a nonzero frame requires --bsa")
        self.animation = animation
        self.frame = int(frame)
        self._palette_frame = None
        self._group_palette_uploads = ()
        self._last_palette_recomputed = False

    def set_frame(self, frame: int) -> None:
        """Select a frame; repeated renders of the same frame reuse group uploads."""
        if self.animation is None:
            self.set_animation(None, frame)
            return
        self.frame = self.animation.frame_index(frame)

    def set_lights(self, lights: Sequence | None) -> None:
        """Replace the eight controlled slots; ``None`` restores camera defaults."""
        self.lights = lights
        self._debug_light_upload = None

    def _prepare_group_palettes(self) -> tuple[tuple[float, ...], ...]:
        if self.animation is None:
            if self._palette_frame == -1 and self._group_palette_uploads:
                self._last_palette_recomputed = False
                return self._group_palette_uploads
            self._group_palette_uploads = tuple(
                identity_palette_upload() for _ in self.model.groups)
            self._palette_frame = -1
            self._last_palette_recomputed = True
            return self._group_palette_uploads
        if self._palette_frame == self.frame and self._group_palette_uploads:
            self._last_palette_recomputed = False
            return self._group_palette_uploads
        palette = self.animation.palette(self.frame)
        self._group_palette_uploads = tuple(
            pack_palette_upload(remap_palette(palette, group[6]))
            for group in self.model.groups)
        self._palette_frame = self.frame
        self._last_palette_recomputed = True
        return self._group_palette_uploads

    @staticmethod
    def _uv_roles_for_stage(stage) -> list[str]:
        roles = ["base"]
        if stage.specular is not None:
            roles.append("specular")
        if stage.normal is not None:
            roles.append("normal")
        if stage.lumi is not None:
            roles.append("lumi")
        return roles

    @staticmethod
    def _tertiary_uv_role(stage) -> str | None:
        if stage.normal is not None:
            return "normal"
        if stage.lumi is not None:
            return "lumi"
        return None

    def _uv_upload(self, material_index: int) -> tuple[float, ...]:
        # UV constants describe the file's requested material roles even when a
        # missing normal map selects the diffuse PS fallback.  PS fallback must
        # not rewrite parser output or silently substitute base UV.
        stage = self.model.material_stage_map(material_index)
        base = self.model.material_uv_transform(material_index, "base")
        secondary = (self.model.material_uv_transform(material_index, "specular")
                     if stage.specular is not None else None)
        tertiary_role = self._tertiary_uv_role(stage)
        tertiary = (self.model.material_uv_transform(material_index, tertiary_role)
                    if tertiary_role is not None else None)
        # Only +0x20 bit5 materials advance elapsed (the game executable engine-routine).
        elapsed = self.model.material_uv_elapsed(material_index, self.uv_time)
        return pack_uv_transform_upload(base, secondary, tertiary,
                                        elapsed=elapsed)

    def _opacity_summary(self) -> str:
        """Status token for +0x20 bit10 (bma-viewer2.md 7.7)."""
        if not self._flickers:
            return "static;flicker=not-present"
        return ("flicker;engine=engine-routine;flicker-rng=shared-msvc-rand;t=%.3f"
                % self.anim_time)

    def _uv_summary(self) -> tuple[str, str]:
        states: set[str] = set()
        animations: set[str] = set()
        for material_index in sorted({int(group[1]) for group in self.model.groups}):
            if not 0 <= material_index < len(self.model.materials):
                continue
            stage = self.model.material_stage_map(material_index)
            for role in self._uv_roles_for_stage(stage):
                states.add(self.model.material_uv_transform(material_index, role).state)
            # Effective kind, already gated by the material's +0x20 bit5.
            animations.add(self.model.material_uv_animation(material_index))
        state = ("fallback" if "fallback" in states
                 else ("active" if "active" in states else "identity"))
        if "mode1-rotate" in animations:
            animation = "mode1-rotate"
        elif "mode0-scroll" in animations:
            animation = "mode0-scroll"
        else:
            animation = "not-present"
        return state, animation

    @property
    def status(self) -> list[str]:
        model = self.model
        animation = self.animation
        uv_state, uv_animation = self._uv_summary()
        lines = [
            "model=%s" % model.path.name,
            "kind=%s" % ("BMA" if model.is_bma else "BMS"),
            "backend=%s" % self.scene.backend,
            "vp=orthographic-LH",
            "vertices=%d" % model.nvert,
            "triangles=%d" % model.ntris,
            "bones=%d" % model.nbone,
            "bsa=%s" % (animation.path.name if animation else "none"),
            "frame=%s" % (self.frame if animation else "none"),
            "bone_count=%d" % (animation.bone_count if animation else model.nbone),
            "warning=%s" % (animation.warning if animation else "none"),
            "palette=per-group-16",
            "skin=%s" % ("gpu-palette" if animation else
                         ("bind-identity" if model.is_bma else "non-skinned")),
            "shader=vs_2_0+ps_2_0",
            "sampler=%s" % STATUS_SAMPLER,
            "sampler_strategy=per-family",
            "filter-mode=%d" % self.filter_mode,
            "sampler_filter=%s" % (
                "viewer-linear-nomip" if self.filter_mode == 0
                else self.filter_state.label),
            "alpha-test=%s" % self.alpha_test_status,
            "opacity=%s" % self._opacity_summary(),
            "light=%s" % STATUS_LIGHT,
            "lights=%d(empty-by-default)" % LIGHT_SLOT_COUNT,
            "attenuation=structural",
            "light_dir=exact(1,-1,1)",
            "light_values=editor-default;weights=default-light-exact",
            "ambient=editor-logicunits(0.4,0.35,0.3)",
            "specular-lobe=engine-ps",
            "lightmap=not-a-BMA-input",
            "fog=%s" % ("editor-constants-debug-height" if self.fog_enabled else "exact-off"),
            "fog-model=height",
            "fog-stage=vs-factor-ps-lerp",
            # The unit preview never calls the fog setter; the global fog
            # mode is zero-initialised and the reset routine writes 0, so the
            # state apply disables FOGENABLE.  The --fog path is a viewer debug
            # feature, not the editor target.
            "fog-switch=global-switch-default-0;unit-preview-never-sets-it",
            "fog-start-end=uploaded-unused",
            # The light half is now exact: the logic-units preview calls the
            # light setup with (1,-1,1), colorA=(1,1,1), colorB=(0.4,0.35,0.3)
            # and no dynamic-light argument.  The per-family PS body still is
            # not a line-by-line port of the shipped ps_2_0 blobs.
            "material-ps=engine-equation;light=editor-logicunits-exact;diffuse=cdiffuse-case2",
            "normal=file-decoded",
            "tangent=%s" % model.tangent_status,
            "tangent-axes=NORMAL2=T;-NORMAL1=B",
            "constants=c12-fog-params;c13-fog-derived;c14-fog-color;c8.z=compatibility-only",
            "buffers=VERTEX44+TANGENT8/INDEX16",
            "states=editor-base;material-overrides=per-material",
            "position=decoded-native;uv=texcoord0",
            "uv-transform=%s" % uv_state,
            "uv-animation=%s" % uv_animation,
            "uv_time=%.3f" % self.uv_time,
            "uv-layout=c23-secondaryB;c24-baseB;c25-baseA;c26-secondaryA;c27-tertiaryB;c28-tertiaryA;c29-reserved-zero",
            "uv-interpolators=base:TEXCOORD0;specular:TEXCOORD7;normal-lumi:TEXCOORD6",
            "material-parser=%s" % getattr(model, "material_parser", "unknown"),
            "animation=%s" % (animation.version_label if animation else "none"),
            "grid=off",
            evidence.summary(),
        ]
        if self.fog_enabled:
            # Only the explicit viewer debug path advertises the approximate
            # height-fog values; the default editor target runs fog-off.
            lines.append("fog-values=viewer-debug")
            lines.append("fog-exactness=not-claimed")
        used_materials = sorted({int(group[1]) for group in model.groups})
        for index in used_materials:
            if not 0 <= index < len(model.materials):
                continue
            requested_stage = model.material_stage_map(index)
            stage = self.effective_stage(index)
            family = stage.family
            lines.append("material-family=%s" % family)
            v5_class = model.materials[index].get("v5_class")
            if v5_class:
                # bma-viewer2.md 5.1.2: the class is the engine's own choice
                # (engine-routine), not a viewer label.  The legacy class's
                # technique is still unverified against the k_* variant.
                lines.append("v5-class=%s;family-source=engine-routine" % v5_class)
                lines.append("v5-technique=byte-identical-to-k_diffuse")
                lines.append("v5-colours=raw-env-branch-only")
                if model.materials[index].get("v5_note"):
                    lines.append("v5-note=%s" % model.materials[index]["v5_note"])
            lines.append("material=%s" % (
                "approx:%s" % family if stage.approximate else family))
            if stage.approximate:
                lines.append("approximation=%s" % (
                    stage.approximation_reason or "viewer-debug"))
            lines.append("sampler-map=%s" % stage.sampler_map_label)
            lines.append("ps-variant=%s" % stage.ps_variant)
            uv_roles = self._uv_roles_for_stage(requested_stage)
            uv_states = {self.model.material_uv_transform(index, role).state
                         for role in uv_roles}
            material_uv_state = ("fallback" if "fallback" in uv_states
                                 else ("active" if "active" in uv_states else "identity"))
            material_uv_animation = self.model.material_uv_animation(index)
            lines.append("uv-transform[%d]=%s" % (index, material_uv_state))
            lines.append("uv-animation[%d]=%s" % (index, material_uv_animation))
            flicker = self._flickers.get(index)
            if flicker is not None:
                lines.append("opacity[%d]=%d;flicker=%s%s" % (
                    index, flicker.opacity, flicker.curve.status_text(),
                    (";warning=%s" % flicker.warning) if flicker.warning else ""))
            else:
                lines.append("opacity[%d]=%d;flicker=not-present" % (
                    index, int(model.materials[index]["opacity"])))
            tertiary_role = self._tertiary_uv_role(requested_stage)
            if tertiary_role is not None:
                lines.append("uv-tertiary-role[%d]=%s;interpolator=TEXCOORD6"
                             % (index, tertiary_role))
            for role in uv_roles:
                transform = self.model.material_uv_transform(index, role)
                lines.append("uv-%s[%d]=%s;parameter=%s" %
                             (role, index, transform.status_text, transform.parameter))
            if requested_stage.ps_variant != stage.ps_variant:
                lines.append("ps-requested=%s" % requested_stage.ps_variant)
            if stage.specular is not None:
                lines.append("specular=engine-ps-lobe")
                if stage.family == "k_specular":
                    lines.append("specular-structure=editor-ps(v1/wrap/c1..c4);shadow-mask=1")
                else:
                    lines.append("specular-structure=sat(D*L+cSpec*texSpec.rgb*intensity)")
            if stage.env is not None:
                lines.append("env=engine-ps-cube-tint")
            if stage.envmask is not None:
                lines.append("envmask=engine-ps-c0*texmask")
            if stage.lumi is not None:
                lines.append("lumi=%s" % (
                    "additive-emission" if stage.ps_variant == "lumi"
                    else "lit-mask-before-D"))
                lines.append("lumi-c1=editor-upload(cLum+cDiffuse*colorB);"
                             "colorB=(0.4,0.35,0.3);"
                             "source=DiffuseLumi:0x00C0BFC0;"
                             "DiffuseMaskLumi:0x00C55370")
            if requested_stage.ps_variant != "normal-map":
                lines.append("normal-map=not-used")
            else:
                reason = self.normal_map_fallback_reason(index)
                lines.append("normal-map=%s" % ("fallback" if reason else "active"))
                if reason:
                    lines.append("normal-map-reason=%s" % reason)
                    lines.append("ps-fallback=diffuse")
                else:
                    lines.append("normal-frame=world-orthonormalized")
                    lines.append("normal-light=vs8-aggregate-ps-directional-debug")
            lines.append("material-state[%d]=%s" % (
                index, model.material_render_state(
                    index, alpha_test_override=self.alpha_test_override,
                    opacity=self._material_opacity(index)).status_text))
        lines.extend("uv-warning=%s" % warning for warning in model.uv_warnings)
        lines.extend(self.resources.texture_status if self.resources else [])
        return lines

    def _debug_lights(self, camera: Camera) -> tuple[tuple[float, ...], tuple[float, ...]]:
        """Return the eight editor-layout slots, empty by default.

        The logic-units tool lights its preview with its own default directional
        light (``EDITOR_LIGHT_DIRECTION``; colour and intensity are the exact
        constants folded into the shader), not with the eight slots, so the
        default state is "no scene lights" (editor-model-display section 4.6.2).
        ``lights`` still accepts any eight-slot sequence for the structural
        acceptance path and for callers that want explicit slots.
        """
        if self.lights is not None:
            return pack_dynamic_lights(self.lights)
        return pack_dynamic_lights(())

    def _fog_settings(self, camera: Camera) -> FogSettings:
        if self.fog is not None:
            return self.fog
        # No editor fog defaults were recovered.  Camera-relative values keep
        # --fog useful at any model scale and remain explicitly viewer-debug.
        radius = max(camera.radius, 1e-3)
        return FogSettings(
            start=0.0, end=radius * 16.0, density=1.5 / radius,
            height=float(camera.target[1] - radius * 0.5),
            color=(0.55, 0.65, 0.85))

    def _upload_constants(self, camera: Camera) -> None:
        scene, model = self.scene, self.model
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        scene.set_vertex_shader_constants(4, (0.0,) * 16, 4)
        mainscale = model.mainscale if math.isfinite(model.mainscale) and model.mainscale > 0 else 512.0
        scene.set_vertex_shader_constants(8, (0.0, 1.0, 1.0 / mainscale, 2.0), 1)
        ambient = EDITOR_AMBIENT
        scene.set_vertex_shader_constants(9, ambient, 1)
        scene.set_vertex_shader_constants(11, (*camera.eye, 1.0 / 2048.0), 1)
        self._fog_upload = pack_fog_upload(
            self._fog_settings(camera), enabled=self.fog_enabled)
        scene.set_vertex_shader_constants(
            FOG_REGISTER_START, self._fog_upload, FOG_REGISTER_COUNT)
        scene.set_vertex_shader_constants(15, IDENTITY4, 4)
        scene.set_vertex_shader_constants(19, IDENTITY4, 4)
        # c23..c29 are uploaded per material immediately before its draw:
        # base/specular/tertiary plus reserved-zero c29.  No draw can inherit
        # stale UV constants from the previously selected material.
        lights, attenuation = self._debug_lights(camera)
        self._debug_light_upload = (lights, attenuation)
        scene.set_vertex_shader_constants(LIGHT_REGISTER_START, lights, 16)
        scene.set_vertex_shader_constants(LIGHT_ATTENUATION_REGISTER, attenuation, 2)
        # Editor logic-units default light: one directional light, exact values.
        scene.set_vertex_shader_constants(
            DIR_LIGHT_REGISTER, (*EDITOR_LIGHT_DIRECTION, 1.0), 1)

    def _upload_material_constants(self, material_index: int) -> None:
        model = self.model
        index = int(material_index)
        self.scene.set_vertex_shader_constants(
            UV_TRANSFORM_REGISTER, self._uv_upload(index),
            UV_TRANSFORM_REGISTER_COUNT)
        env = (model.c_envs[index]
               if index < len(model.c_envs) else C_ENV_FALLBACK)
        lumi = model.c_lums[index] if index < len(model.c_lums) else (0.0, 0.0, 0.0)
        diff = (model.c_diffs[index]
                if index < len(model.c_diffs) else (0.0, 0.0, 0.0))
        spec = model.c_specs[index] if index < len(model.c_specs) else (0.0, 0.0, 0.0)
        spec_alpha = model.c_spec_alphas[index] if index < len(model.c_spec_alphas) else 1.0
        env_alpha = model.c_env_alphas[index] if index < len(model.c_env_alphas) else 1.0
        opacity = self._material_opacity(index)
        stage = self.effective_stage(index)
        if stage.ps_variant in ("lumi", "lumi-mask"):
            # Editor update case 0: c1 = T*(cLum + cDiffuse*colorB);
            # both lumi families share the same +0xB4 uploader.
            lumi = tuple(diff[k] * EDITOR_COLOR_B[k] + lumi[k]
                         for k in range(3))
        if stage.ps_variant == "normal-map":
            tint = model.material_tint(index)
            ambient = tuple(EDITOR_AMBIENT[channel] * tint[channel]
                            for channel in range(3))
            self.scene.set_pixel_shader_constants(0, (*ambient, 0.5), 1)
            self.scene.set_pixel_shader_constants(1, (*spec, spec_alpha), 1)
            self.scene.set_pixel_shader_constants(
                2, (0.0, 0.0, 0.0, opacity / 255.0), 1)
        elif stage.family == "k_specular":
            # K_Specular uploader: c1=T*cLum; c2=(spec*colorA, opacity/255);
            # c3=T*cDiffuse*colorA; c4=T*cDiffuse*colorB.
            diff_upload = (model.c_diffs[index] if index < len(model.c_diffs)
                           else (1.0, 1.0, 1.0))
            wrap = tuple(diff_upload[k] * EDITOR_COLOR_B[k] for k in range(3))
            self.scene.set_pixel_shader_constants(0, (0.0, 0.0, 0.0, 1.0), 1)
            self.scene.set_pixel_shader_constants(
                1, (lumi[0], lumi[1], lumi[2], 1.0), 1)
            self.scene.set_pixel_shader_constants(
                2, (spec[0], spec[1], spec[2], opacity / 255.0), 1)
            self.scene.set_pixel_shader_constants(
                3, (diff_upload[0], diff_upload[1], diff_upload[2], 1.0), 1)
            self.scene.set_pixel_shader_constants(
                4, (wrap[0], wrap[1], wrap[2], 1.0), 1)
        elif stage.family in ("k_specularenv", "k_specularenvmask",
                              "k_specularenvspecmask",
                              "k_specularenvspecmask_uvanim"):
            # Env/EnvMask uploaders (ps20 case 2/4) put c0=cEnv, c1=shadow, c2=cLum,
            # c3=(spec, opacity), c4=cDiffuse, c5=cDiffuse*colorB.  The
            # EnvSpecmask type 40 layout shifts: c0=cEnv, c1=fade colour,
            # c2=shadow, c3=cLum, c4=(spec,opacity), c5=cDiffuse,
            # c6=cDiffuse*colorB.
            diff_upload = (model.c_diffs[index] if index < len(model.c_diffs)
                           else (1.0, 1.0, 1.0))
            wrap = tuple(diff_upload[k] * EDITOR_COLOR_B[k] for k in range(3))
            env_rgba = (env[0], env[1], env[2], env_alpha)
            spec_rgba = (spec[0], spec[1], spec[2], opacity / 255.0)
            if stage.family == "k_specularenvspecmask":
                self.scene.set_pixel_shader_constants(0, env_rgba, 1)
                # c1 is a scene-global fade target; fresh preview leaves it
                # zero, and height fade is 0, so it is inert.
                self.scene.set_pixel_shader_constants(1, (0.0, 0.0, 0.0, 0.0), 1)
                self.scene.set_pixel_shader_constants(2, (0.0, 1.0, 1.0, 1.0), 1)
                self.scene.set_pixel_shader_constants(
                    3, (lumi[0], lumi[1], lumi[2], 1.0), 1)
                self.scene.set_pixel_shader_constants(4, spec_rgba, 1)
                self.scene.set_pixel_shader_constants(
                    5, (diff_upload[0], diff_upload[1], diff_upload[2], 1.0), 1)
                self.scene.set_pixel_shader_constants(
                    6, (wrap[0], wrap[1], wrap[2], 1.0), 1)
            else:
                self.scene.set_pixel_shader_constants(0, env_rgba, 1)
                self.scene.set_pixel_shader_constants(1, (0.0, 1.0, 1.0, 1.0), 1)
                self.scene.set_pixel_shader_constants(
                    2, (lumi[0], lumi[1], lumi[2], 1.0), 1)
                self.scene.set_pixel_shader_constants(3, spec_rgba, 1)
                self.scene.set_pixel_shader_constants(
                    4, (diff_upload[0], diff_upload[1], diff_upload[2], 1.0), 1)
                self.scene.set_pixel_shader_constants(
                    5, (wrap[0], wrap[1], wrap[2], 1.0), 1)
        else:
            self.scene.set_pixel_shader_constants(
                0, (env[0], env[1], env[2], env_alpha), 1)
            self.scene.set_pixel_shader_constants(
                1, (lumi[0], lumi[1], lumi[2], 1.0), 1)
            self.scene.set_pixel_shader_constants(
                2, (spec[0], spec[1], spec[2], spec_alpha), 1)
            self.scene.set_pixel_shader_constants(
                3, (0.0, 0.0, 0.0, opacity / 255.0), 1)
            diff = (model.c_diffs[index] if index < len(model.c_diffs)
                    else (1.0, 1.0, 1.0))
            self.scene.set_pixel_shader_constants(
                4, (diff[0], diff[1], diff[2], 1.0), 1)

    def render(self, camera: Camera,
               background: Sequence[float] = BACKGROUND_MID,
               particle_pass=None) -> list[str]:
        """Draw the model; ``particle_pass`` runs inside the same BeginScene.

        The attach-point PTB preview uses ``particle_pass`` so its particles
        share the model's camera, viewport and depth buffer (spec §13.2).  The
        callable receives this renderer and must not begin/end the scene.
        """
        if self.released or self.resources is None:
            raise RuntimeError("StaticRenderer 已释放")
        scene, model = self.scene, self.model
        unsupported = [(index, int(group[4])) for index, group in enumerate(model.groups)
                       if int(group[4]) != 0]
        if unsupported:
            raise ValueError(
                "nonzero vert_off is not supported by Viewer 2 M2: %r"
                % (unsupported,))
        _t_palette = time.perf_counter()
        group_palettes = self._prepare_group_palettes()
        palette_ms = (time.perf_counter() - _t_palette) * 1000.0
        palette_counted = bool(self._last_palette_recomputed)
        scene.set_base_render_states()
        scene.set_render_state(_D3DRS_FILLMODE,
                               _D3DFILL_WIREFRAME if self.wireframe else _D3DFILL_SOLID)
        mode = getattr(self, "shading_mode", "texture") or "texture"
        for sampler_stage in range(8):
            scene.set_sampler_filter_state(self.filter_state, sampler_stage)
        scene.set_vertex_shader(self.vertex_shader)
        self._upload_constants(camera)
        _t_draw = time.perf_counter()
        scene.begin(*background[:3], 1.0)
        self._in_scene = True
        try:
            for group_index, group in enumerate(model.groups):
                index_start = int(group[2])
                primitive_count = int(group[3]) // 3
                if primitive_count <= 0:
                    continue
                material_index = int(group[1])
                if not 0 <= material_index < self.resources.material_count:
                    raise RuntimeError("group material id out of range: %d" % material_index)
                stage = self.effective_stage(material_index)
                if stage.family == "k_specular":
                    active_vs = self.specular_vertex_shader
                elif stage.family in ("k_specularenv", "k_specularenvmask",
                                      "k_specularenvspecmask",
                                      "k_specularenvspecmask_uvanim"):
                    active_vs = self.environment_vertex_shader
                else:
                    active_vs = self.vertex_shader
                scene.set_vertex_shader(active_vs)
                # Rebind both streams for every group draw.  In particular,
                # stream1 must remain the stride-8 tangent source at each draw.
                self.resources.bind(scene)
                for sampler_stage in range(8):
                    scene.set_texture(None, sampler_stage)
                for role, sampler_stage in stage.role_stages.items():
                    texture = self.resources.texture_for(material_index, role)
                    if texture is None:
                        raise RuntimeError(
                            "material %d role %s has no texture handle"
                            % (material_index, role))
                    scene.set_texture(texture, sampler_stage)
                shading_flat = mode in ("group", "material")
                if mode == "stored-normal":
                    scene.set_pixel_shader(self._shading_ps["normal"])
                elif mode == "gray":
                    scene.set_pixel_shader(self._shading_ps["gray"])
                elif shading_flat:
                    scene.set_pixel_shader(self._shading_ps["flat"])
                else:
                    scene.set_pixel_shader(self.pixel_shaders[stage.shader_key])
                self._upload_material_constants(material_index)
                if shading_flat:
                    # Re-apply shading color after _upload_material_constants.
                    # Viewer 1 selection semantics: a selected group/material
                    # keeps its own colour and everything else is dimmed
                    # (multi-select allowed).  ``highlight_index`` stays the
                    # single-selection CLI form.
                    selected = set(self.highlight_indices)
                    if not selected and self.highlight_index is not None:
                        selected = {int(self.highlight_index)}
                    if mode == "group":
                        own = _distinct_color(group_index)
                        color = ((own if group_index in selected else _DIM_COLOR)
                                 if selected else own)
                    else:
                        tint = model.material_tint(material_index)
                        own = (tint[0], tint[1], tint[2], 1.0)
                        color = ((own if material_index in selected else _DIM_COLOR)
                                 if selected else own)
                    scene.set_pixel_shader_constants(0, color, 1)
                # The editor uploads VS c27 = cDiffuse*colorA (colorA=(1,1,1))
                # for both lumi families: the lumi VS D term is (N.L)*cDiffuse
                # with no ambient.  c10 carries cDiffuse via material_tint.
                tint = model.material_tint(material_index)
                scene.set_vertex_shader_constants(
                    10, (tint[0], tint[1], tint[2], C10_W), 1)
                # ViewerDebug.z = lumi VS mode; w = normal-map aggregate mode.
                scene.set_vertex_shader_constants(
                    NORMAL_DEBUG_REGISTER,
                    (0.0, 0.0,
                     1.0 if stage.ps_variant in ("lumi", "lumi-mask") else 0.0,
                     1.0 if stage.ps_variant == "normal-map" else 0.0), 1)
                # The editor upload unit is one group: 16 slots x 3 registers.
                # Vertex slot bytes stay group-local; only these constants change.
                scene.set_vertex_shader_constants(
                    PALETTE_BASE_REGISTER, group_palettes[group_index],
                    PALETTE_REGISTER_COUNT)
                scene.set_material_render_state(model.material_render_state(
                    material_index,
                    alpha_test_override=self.alpha_test_override,
                    opacity=self._material_opacity(material_index)))
                scene.draw_indexed_primitive(
                    D3DPT_TRIANGLELIST, 0, 0, model.nvert,
                    index_start, primitive_count)
            if particle_pass is not None:
                # Same BeginScene/EndScene, same depth buffer: particles are
                # drawn after the model and cannot clear the frame.
                particle_pass(self, camera)
        except BaseException:
            try:
                scene.end()
            except Exception as cleanup:
                scene.release_errors.append("render EndScene rollback: %r" % (cleanup,))
            raise
        finally:
            self._in_scene = False
        scene.set_render_state(_D3DRS_FILLMODE, _D3DFILL_SOLID)
        scene.end()
        draw_ms = (time.perf_counter() - _t_draw) * 1000.0
        self.last_timing = RenderTiming(
            palette_ms=palette_ms, draw_ms=draw_ms,
            palette_counted=palette_counted)
        status = list(self.status)
        status.extend(("view=%s" % camera.name,
                       "projection=orthographic-LH",
                       "background=%s" % (_background_rgb(background),)))
        return status

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        errors: list[str] = []
        if self.resources is not None:
            try:
                self.resources.release()
            except Exception as exc:
                errors.append("resources: %r" % (exc,))
            self.resources = None
        shader_handles = [("vertex-shader", self.vertex_shader),
                          ("specular-vertex-shader", self.specular_vertex_shader),
                          ("environment-vertex-shader", self.environment_vertex_shader)]
        shader_handles.extend(
            ("pixel-shader", shader) for shader in self.pixel_shaders.values())
        shader_handles.extend(
            ("shading-pixel-shader", shader) for shader in self._shading_ps.values())
        seen_shader_pointers: set[int] = set()
        for label, shader in shader_handles:
            if not shader:
                continue
            pointer = self.scene._pointer_value(shader)
            if pointer in seen_shader_pointers:
                continue
            seen_shader_pointers.add(pointer)
            try:
                self.scene.release_resource(shader)
            except Exception as exc:
                errors.append("%s: %r" % (label, exc))
        self.vertex_shader = None
        self.specular_vertex_shader = None
        self.environment_vertex_shader = None
        self.pixel_shaders.clear()
        self._shading_ps.clear()
        if errors:
            raise OSError("StaticRenderer release 失败: " + "; ".join(errors))

    def __enter__(self) -> "StaticRenderer":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            self.release()
        except Exception as cleanup:
            self.scene.release_errors.append("StaticRenderer cleanup: %r" % (cleanup,))
            if exc_type is None:
                raise
        return False


@dataclass
class RenderTiming:
    """Per-frame three-stage timing in milliseconds (M5 bench instrumentation).

    ``palette_ms`` measures CPU bone-palette preparation only.  It is ~0 when
    the animation frame is unchanged because the palette is cached; no
    per-vertex skinning ever runs.  ``palette_counted`` is True only on frames
    where a palette was actually (re)computed.  ``draw_ms`` covers
    BeginScene..EndScene submission.  Present timing is added by the caller.
    """

    palette_ms: float = 0.0
    draw_ms: float = 0.0
    palette_counted: bool = False

    @property
    def skin_ms(self) -> float:
        """Alias used by the M5 wording; identical to ``palette_ms``."""
        return self.palette_ms


@dataclass(frozen=True)
class RenderResult:
    path: Path
    width: int
    height: int
    model_pixels: int
    background_pixels: int
    model_ratio: float
    background_ratio: float
    status: tuple[str, ...]


def _validate_highlight(model, shading_mode: str,
                        highlight_index: int | None) -> None:
    """Reject --group/--mat indices that cannot select anything.

    Without this an out-of-range N renders every group dimmed, which looks
    like a valid result instead of a typo.
    """
    if highlight_index is None:
        return
    if shading_mode == "group" and highlight_index >= len(model.groups):
        raise ValueError("--group %d out of range: model has %d groups"
                         % (highlight_index, len(model.groups)))
    if shading_mode == "material" and highlight_index >= len(model.materials):
        raise ValueError("--mat %d out of range: model has %d materials"
                         % (highlight_index, len(model.materials)))


def render_png(model_path, output_path, *, view: str = "iso",
               zoom_pct: float = 100.0, cell: int = 1024,
               offscreen: bool = True, dll_path: str | None = None,
               background: Sequence[float] = BACKGROUND_MID,
               bsa_path=None, frame: int = 0, filter_mode: int = 1,
               alpha_test_override: bool = False,
               normal_map_enabled: bool = True, fog_enabled: bool = False,
               fog: FogSettings | None = None,
               shading_mode: str = "texture",
               highlight_index: int | None = None,
               fit_material: int | None = None,
               texture_resolver=None) -> RenderResult:
    """Render one static or BSA-animated Model2 frame offscreen as RGB PNG."""
    cell = int(cell)
    if cell <= 0:
        raise ValueError("cell must be positive")
    if view not in VIEWS:
        raise ValueError("view must be one of %s" % (VIEWS,))
    if shading_mode not in ("texture", "group", "material", "stored-normal", "gray"):
        raise ValueError(
            "shading_mode must be texture/group/material/stored-normal")
    if highlight_index is not None:
        highlight_index = operator.index(highlight_index)
        if highlight_index < 0:
            raise ValueError("highlight_index must be non-negative")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    model = Model2(model_path, texture_resolver=texture_resolver)
    _validate_highlight(model, shading_mode, highlight_index)
    try:
        frame = operator.index(frame)
    except TypeError as exc:
        raise ValueError("frame must be an integer") from exc
    animation = BsaAnimation(model, bsa_path) if bsa_path is not None else None
    if animation is not None:
        animation.frame_index(frame)
    elif frame != 0:
        raise ValueError("a nonzero frame requires --bsa")
    scene = D3D9Scene(cell, cell, mode="offscreen", dll_path=dll_path)
    renderer = None
    cleanup_errors: list[str] = []
    try:
        renderer = StaticRenderer(scene, model, animation=animation, frame=frame,
                                  filter_mode=filter_mode,
                                  alpha_test_override=alpha_test_override,
                                  normal_map_enabled=normal_map_enabled,
                                  fog_enabled=fog_enabled, fog=fog)
        renderer.shading_mode = shading_mode
        renderer.highlight_index = highlight_index
        positions = (material_positions(model, fit_material)
                     if fit_material is not None else None)
        camera = fit_camera(model, view, cell, cell, zoom_pct, positions=positions)
        status = renderer.render(camera, background)
        rgb = scene.read_rgb()
        model_pixels, bg_pixels, model_ratio, bg_ratio = image_metrics(
            rgb, cell, cell, background)
        try:
            from PIL import Image
        except ImportError as exc:  # explicit: PNG output requires Pillow
            raise RuntimeError("Pillow is required for --render-png") from exc
        Image.frombytes("RGB", (cell, cell), rgb).save(output, format="PNG")
        if not output.is_file() or output.stat().st_size <= 0:
            raise OSError("PNG write produced an empty file: %s" % output)
        status.extend((
            "offscreen=headless",
            "shading=%s" % shading_mode,
            "png=%s" % output,
            "model_pixels=%d(%.4f%%)" % (model_pixels, model_ratio * 100.0),
            "background_pixels=%d(%.4f%%)" % (bg_pixels, bg_ratio * 100.0),
        ))
        if highlight_index is not None:
            status.append("highlight=%d" % highlight_index)
        return RenderResult(
            path=output, width=cell, height=cell,
            model_pixels=model_pixels, background_pixels=bg_pixels,
            model_ratio=model_ratio, background_ratio=bg_ratio,
            status=tuple(status))
    finally:
        if renderer is not None:
            try:
                renderer.release()
            except Exception as exc:
                cleanup_errors.append("renderer.release: %r" % (exc,))
        try:
            scene.release()
        except Exception as exc:
            cleanup_errors.append("scene.release: %r" % (exc,))
        if cleanup_errors:
            scene.release_errors.extend(cleanup_errors)
            if sys.exc_info()[0] is None:
                raise OSError("render cleanup failed: " + "; ".join(cleanup_errors))


# --------------------------------------------------------------------------
# M5: four-view 2x2 montage with atomic output
# --------------------------------------------------------------------------

MONTAGE_VIEWS = ("front", "side", "top", "iso")


def atomic_write_png(image, output_path) -> Path:
    """Write a Pillow image to a temp sibling then atomically os.replace it.

    Never leaves a partially-written PNG at ``output_path``.
    """
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=output.name + ".", suffix=".tmp", dir=str(output.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        image.save(tmp_path, format="PNG")
        # ensure bytes are on disk before atomic rename
        with open(tmp_path, "rb") as probe:
            probe.read(1)
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise OSError("PNG temp write produced an empty file: %s" % tmp_path)
        os.replace(tmp_path, output)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    if not output.is_file() or output.stat().st_size <= 0:
        raise OSError("PNG write produced an empty file: %s" % output)
    return output


@dataclass(frozen=True)
class MontageCell:
    view: str
    model_pixels: int
    background_pixels: int
    model_ratio: float
    background_ratio: float


@dataclass(frozen=True)
class MontageResult:
    path: Path
    cell: int
    width: int
    height: int
    cells: tuple[MontageCell, ...]
    views: tuple[str, ...]
    model_pixels_total: int
    model_ratio_total: float
    background_ratio_total: float
    status: tuple[str, ...]

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)


def render_montage(model_path, output_path, *, cell: int = 1024,
                   zoom_pct: float = 100.0, offscreen: bool = True,
                   dll_path: str | None = None,
                   background: Sequence[float] = BACKGROUND_MID,
                   bsa_path=None, frame: int = 0, filter_mode: int = 1,
                   alpha_test_override: bool = False,
                   normal_map_enabled: bool = True, fog_enabled: bool = False,
                   fog: FogSettings | None = None,
                   shading_mode: str = "texture",
                   highlight_index: int | None = None,
                   fit_material: int | None = None,
                   texture_resolver=None) -> MontageResult:
    """Render front/side/top/iso into a 2x2 PNG; each cell is ``cell`` px.

    Uses the editor ``CamCtl_Maya_c`` presets in ``VIEW_PRESETS``.  Output is
    ``(2*cell, 2*cell)``; written atomically.  One D3D9Scene + StaticRenderer
    is reused for all four cells; the animation frame is identical in each.
    """
    cell = int(cell)
    if cell <= 0:
        raise ValueError("cell must be positive")
    if shading_mode not in ("texture", "group", "material", "stored-normal"):
        raise ValueError(
            "shading_mode must be texture/group/material/stored-normal")
    if highlight_index is not None:
        highlight_index = operator.index(highlight_index)
        if highlight_index < 0:
            raise ValueError("highlight_index must be non-negative")
    output = Path(output_path)
    model = Model2(model_path, texture_resolver=texture_resolver)
    _validate_highlight(model, shading_mode, highlight_index)
    try:
        frame = operator.index(frame)
    except TypeError as exc:
        raise ValueError("frame must be an integer") from exc
    animation = BsaAnimation(model, bsa_path) if bsa_path is not None else None
    if animation is not None:
        animation.frame_index(frame)
    elif frame != 0:
        raise ValueError("a nonzero frame requires --bsa")
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Pillow is required for montage output") from exc

    scene = D3D9Scene(cell, cell, mode="offscreen", dll_path=dll_path)
    renderer = None
    cleanup_errors: list[str] = []
    try:
        renderer = StaticRenderer(scene, model, animation=animation, frame=frame,
                                  filter_mode=filter_mode,
                                  alpha_test_override=alpha_test_override,
                                  normal_map_enabled=normal_map_enabled,
                                  fog_enabled=fog_enabled, fog=fog)
        renderer.shading_mode = shading_mode
        renderer.highlight_index = highlight_index
        montage = Image.new("RGB", (cell * 2, cell * 2))
        cells: list[MontageCell] = []
        total_pixels = cell * cell * len(MONTAGE_VIEWS)
        model_total = 0
        bg_total = 0
        positions = (material_positions(model, fit_material)
                     if fit_material is not None else None)
        for slot, view in enumerate(MONTAGE_VIEWS):
            camera = fit_camera(model, view, cell, cell, zoom_pct,
                                positions=positions)
            renderer.render(camera, background)
            rgb = scene.read_rgb()
            if len(rgb) != cell * cell * 3:
                raise OSError("readback length mismatch in cell %s" % view)
            cell_image = Image.frombytes("RGB", (cell, cell), rgb)
            col = slot % 2
            row = slot // 2
            montage.paste(cell_image, (col * cell, row * cell))
            model_pixels, bg_pixels, model_ratio, bg_ratio = image_metrics(
                rgb, cell, cell, background)
            cells.append(MontageCell(
                view=view, model_pixels=model_pixels, background_pixels=bg_pixels,
                model_ratio=model_ratio, background_ratio=bg_ratio))
            model_total += model_pixels
            bg_total += bg_pixels
        atomic_write_png(montage, output)
        status = [
            "montage=2x2",
            "views=%s" % ",".join(MONTAGE_VIEWS),
            "cell=%d" % cell,
            "size=%dx%d" % (cell * 2, cell * 2),
            "camera=CamCtl_Maya_c-presets",
            "atomic=os.replace",
            "shading=%s" % shading_mode,
            "model_pixels_total=%d" % model_total,
            "model_ratio_total=%.4f%%" % (model_total / total_pixels * 100.0),
            "background_ratio_total=%.4f%%" % (bg_total / total_pixels * 100.0),
        ]
        if highlight_index is not None:
            status.append("highlight=%d" % highlight_index)
        return MontageResult(
            path=output, cell=cell, width=cell * 2, height=cell * 2,
            cells=tuple(cells), views=MONTAGE_VIEWS,
            model_pixels_total=model_total,
            model_ratio_total=model_total / total_pixels,
            background_ratio_total=bg_total / total_pixels,
            status=tuple(status))
    finally:
        if renderer is not None:
            try:
                renderer.release()
            except Exception as exc:
                cleanup_errors.append("renderer.release: %r" % (exc,))
        try:
            scene.release()
        except Exception as exc:
            cleanup_errors.append("scene.release: %r" % (exc,))
        if cleanup_errors:
            scene.release_errors.extend(cleanup_errors)
            if sys.exc_info()[0] is None:
                raise OSError("montage cleanup failed: " + "; ".join(cleanup_errors))


# --------------------------------------------------------------------------
# M5: real headless benchmark (--bench)
# --------------------------------------------------------------------------

BENCH_WIDTH = 1280
BENCH_HEIGHT = 800
BENCH_MODEL_COUNT = 3

# Canonical repo models used to reach BENCH_MODEL_COUNT.  Order is stable.
_CANONICAL_BENCH_MODELS = (
    "models/bowman.bma",
    "models/unicorn.bma",
    "models/knight.bma",
    "models/abbey.bms",
)

PRESENT_MS_NA_OFFSCREEN = "n/a-offscreen"
OFFSCREEN_PRESENT_NOTE = (
    "offscreen mode renders to a D3D9 render target and does not call Present; "
    "present_ms is n/a-offscreen (numeric 0.0); readback is not timed as present")
PRESENT_MS_NOTE = ("present_ms measured around IDirect3DDevice9::Present to a "
                   "parked (shown off-screen) 1280x800 window")


class BenchBlocked(RuntimeError):
    """D3D9 unavailable; benchmark is BLOCKED, no fabricated numbers."""


@dataclass(frozen=True)
class BenchModelResult:
    model: str
    nvert: int
    ntris: int
    nbone: int
    frames: int
    frame: int
    # averages per rendered frame, milliseconds
    palette_ms: float
    skin_ms: float
    draw_ms: float
    present_ms: float | str
    fps: float
    # totals across the measured frames, milliseconds
    palette_ms_total: float
    draw_ms_total: float
    present_ms_total: float
    wall_ms_total: float
    palette_frames: int
    present_ms_numeric: float
    present_status: str
    present_note: str
    # structure context
    width: int
    height: int
    backend: str
    offscreen: bool
    view: str

    @property
    def present_ms_label(self) -> str:
        return str(self.present_ms)

    def csv_row(self) -> str:
        present = self.present_ms
        return ",".join((
            self.model,
            _csv_num(self.palette_ms), _csv_num(self.draw_ms),
            present if isinstance(present, str) else _csv_num(float(present)),
            _csv_num(self.fps)))

    def as_dict(self) -> dict:
        return {
            "model": self.model, "nvert": self.nvert, "ntris": self.ntris,
            "nbone": self.nbone, "frames": self.frames, "frame": self.frame,
            "palette_ms": self.palette_ms, "skin_ms": self.skin_ms,
            "draw_ms": self.draw_ms, "present_ms": self.present_ms,
            "present_ms_numeric": self.present_ms_numeric,
            "present_status": self.present_status, "present_note": self.present_note,
            "fps": self.fps, "palette_ms_total": self.palette_ms_total,
            "draw_ms_total": self.draw_ms_total,
            "present_ms_total": self.present_ms_total,
            "wall_ms_total": self.wall_ms_total,
            "palette_frames": self.palette_frames, "width": self.width,
            "height": self.height, "backend": self.backend,
            "offscreen": self.offscreen, "view": self.view,
        }


@dataclass(frozen=True)
class BenchmarkReport:
    width: int
    height: int
    frames: int
    models: tuple[BenchModelResult, ...]
    offscreen: bool
    backend: str
    view: str
    device: dict
    blocked: bool = False
    blocked_reason: str = ""
    conditions: dict = field(default_factory=dict)

    @property
    def model_count(self) -> int:
        return len(self.models)

    def as_dict(self) -> dict:
        return {
            "width": self.width, "height": self.height, "frames": self.frames,
            "model_count": self.model_count, "offscreen": self.offscreen,
            "backend": self.backend, "view": self.view, "device": self.device,
            "blocked": self.blocked, "blocked_reason": self.blocked_reason,
            "conditions": self.conditions,
            "models": [m.as_dict() for m in self.models],
        }


def _csv_num(value: float) -> str:
    if value != value:  # NaN
        return "nan"
    if math.isinf(value):
        return "inf"
    return "%.4f" % float(value)


def _repo_root() -> Path:
    return _HERE.parent


def _resolve_model_path(model) -> str:
    path = Path(model)
    if path.is_file():
        return str(path)
    candidate = _repo_root() / model
    if candidate.is_file():
        return str(candidate)
    return str(path)


def resolve_bench_models(primary, *, extra=(), count: int = BENCH_MODEL_COUNT,
                         root=None) -> list[str]:
    """Return ``count`` distinct existing model paths, primary first.

    The given ``primary`` model always leads.  Canonical repo models (then any
    ``extra`` entries) fill remaining slots; missing files are skipped.  Raises
    if fewer than ``count`` distinct existing models can be found.
    """
    root = Path(root) if root is not None else _repo_root()
    ordered: list[str] = []
    seen: set[str] = set()

    def add(raw):
        resolved = _resolve_model_path(raw)
        key = os.path.normcase(os.path.abspath(resolved))
        if key in seen:
            return
        if not Path(resolved).is_file():
            return
        seen.add(key)
        ordered.append(resolved)

    add(primary)
    for raw in extra:
        add(raw)
    for raw in _CANONICAL_BENCH_MODELS:
        add(raw if Path(raw).is_absolute() else str(root / raw))
    if len(ordered) < count:
        raise FileNotFoundError(
            "bench needs %d distinct existing models; found %d: %r"
            % (count, len(ordered), ordered))
    return ordered[:count]


# D3DADAPTER_IDENTIFIER9 (d3d9types.h); standard 4-byte packing.
class _D3DADAPTER_IDENTIFIER9(ctypes.Structure):
    _fields_ = [
        ("Driver", ctypes.c_char * 512),
        ("Description", ctypes.c_char * 512),
        ("DeviceName", ctypes.c_char * 32),
        ("DriverVersion", ctypes.c_longlong),
        ("VendorId", ctypes.c_uint),
        ("DeviceId", ctypes.c_uint),
        ("SubSysId", ctypes.c_uint),
        ("Revision", ctypes.c_uint),
        ("DeviceIdentifier", ctypes.c_byte * 16),
        ("WHQLLevel", ctypes.c_uint),
    ]


def _adapter_identifier(scene) -> dict:
    """Best-effort real adapter info via IDirect3D9::GetAdapterIdentifier (idx 5).

    Never fabricates a device name; unknown fields stay 'unknown'.
    """
    from d3d9_scene import _call  # read-only reuse of the proven COM shim
    info = {"adapter": "unknown", "driver": "unknown", "vendor_id": None,
            "device_id": None, "device_name": "unknown"}
    try:
        ident = _D3DADAPTER_IDENTIFIER9()
        hr = _call(scene.d3d, 5, [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p],
                   0, 0, ctypes.byref(ident))
        if int(hr) != 0:
            info["adapter"] = "unknown (GetAdapterIdentifier hr=0x%08X)" % (int(hr) & 0xFFFFFFFF)
            return info
        def _s(raw: bytes) -> str:
            return raw.split(b"\x00", 1)[0].decode("ascii", "replace") or "unknown"
        info["adapter"] = _s(ident.Description)
        info["driver"] = _s(ident.Driver)
        info["device_name"] = _s(ident.DeviceName)
        info["vendor_id"] = int(ident.VendorId)
        info["device_id"] = int(ident.DeviceId)
    except Exception as exc:  # honest unknown, never guess
        info["adapter"] = "unknown (%s)" % type(exc).__name__
    return info


def _create_hidden_host_window(width: int, height: int) -> int:
    """Create a parked (shown, off-screen) host window for bench Present.

    A truly hidden window (no ``WS_VISIBLE``) fails ``Present`` with
    ``HRESULT 0x08760878`` on 2026-12-03 driver state (bma-viewer2.md 10.1.1).
    The window is therefore shown with ``SW_SHOWNOACTIVATE`` far off-screen and
    marked ``WS_EX_TOOLWINDOW`` so it never appears on screen or in the taskbar.
    """
    import ctypes.wintypes as wt
    from d3d9_scene import (_ensure_window_class, _kernel32, _pump_messages,
                            _user32, _WINDOW_CLASS, _WS_OVERLAPPEDWINDOW)
    _ensure_window_class()
    rect = wt.RECT(0, 0, int(width), int(height))
    _user32.AdjustWindowRectEx(ctypes.byref(rect), _WS_OVERLAPPEDWINDOW, 0, 0)
    outer_w = rect.right - rect.left
    outer_h = rect.bottom - rect.top
    ws_visible = 0x10000000
    ws_ex_toolwindow = 0x00000080
    hwnd = _user32.CreateWindowExW(
        ws_ex_toolwindow, _WINDOW_CLASS, "BMA Viewer 2 bench",
        _WS_OVERLAPPEDWINDOW | ws_visible,
        -32000, -32000, outer_w, outer_h,
        None, None, _kernel32.GetModuleHandleW(None), None)
    if not hwnd:
        raise OSError("CreateWindowExW(bench host) failed: %d"
                      % ctypes.get_last_error())
    _user32.ShowWindow(ctypes.c_void_p(hwnd), 4)  # SW_SHOWNOACTIVATE
    _pump_messages()
    return int(hwnd)


def run_benchmark(models, *, frames: int = 60, view: str = "iso",
                  zoom_pct: float = 100.0, background=BACKGROUND_MID,
                  dll_path: str | None = None, offscreen: bool = False,
                  bsa_path=None, frame: int = 0,
                  width: int = BENCH_WIDTH, height: int = BENCH_HEIGHT,
                  advance_animation: bool = False,
                  texture_resolver=None) -> BenchmarkReport:
    """Real headless benchmark.  Raises BenchBlocked if D3D9 cannot start.

    Renders ``frames`` fixed frames per model at ``width x height`` (default
    1280x800).  No CPU per-vertex skinning; palette is cached.  With no
    animation frame change, ``palette_ms`` ~= 0.  ``offscreen`` uses a D3D9
    render target without Present; ``present_ms`` is n/a-offscreen / 0.0.
    Otherwise Present is timed to a parked (shown off-screen) window.  No
    fabricated numbers.
    """
    frames = int(frames)
    if frames <= 0:
        raise ValueError("frames must be a positive integer")
    if view not in VIEWS:
        raise ValueError("view must be one of %s" % (VIEWS,))
    model_list = [_resolve_model_path(m) for m in models]
    if len(model_list) == 0:
        raise ValueError("bench requires at least one model")

    from d3d9_scene import D3D9Scene, destroy_window

    mode = "offscreen" if offscreen else "present"
    host_hwnd = None
    scene = None
    conditions = {
        "width": int(width), "height": int(height), "frames": frames,
        "view": view, "zoom_pct": float(zoom_pct), "background": list(background[:3]),
        "offscreen": bool(offscreen), "mode": mode, "dll_path": dll_path or "d3d9.dll",
        "timing": "time.perf_counter around palette/draw/present; wall-clock fps",
        "window": "offscreen-parked" if not offscreen else "none-offscreen",
        "skinning": "gpu-palette; no CPU per-vertex; palette cached per frame",
    }
    try:
        if offscreen:
            scene = D3D9Scene(int(width), int(height), mode="offscreen", dll_path=dll_path)
        else:
            host_hwnd = _create_hidden_host_window(int(width), int(height))
            scene = D3D9Scene(int(width), int(height), mode="present",
                              parent_hwnd=host_hwnd, dll_path=dll_path)
    except Exception as exc:
        # D3D9 unavailable: explicit BLOCKED, no retry, no fabricated numbers.
        cleanup = ""
        if scene is not None:
            try:
                scene.release()
            except Exception as cexc:
                cleanup = " (cleanup: %r)" % (cexc,)
        if host_hwnd:
            try:
                destroy_window(host_hwnd)
            except Exception:
                pass
        raise BenchBlocked(
            "D3D9 unavailable; benchmark BLOCKED: %s: %s%s"
            % (type(exc).__name__, exc, cleanup)) from exc

    device = _adapter_identifier(scene)
    results: list[BenchModelResult] = []
    renderer = None
    try:
        for model_path in model_list:
            model = Model2(model_path, texture_resolver=texture_resolver)
            animation = BsaAnimation(model, bsa_path) if bsa_path is not None else None
            renderer = StaticRenderer(scene, model, animation=animation, frame=frame)
            camera = fit_camera(model, view, int(width), int(height), zoom_pct)
            frame_count = animation.frame_count if animation is not None else 0
            palette_total = 0.0
            draw_total = 0.0
            present_total = 0.0
            palette_frames = 0
            renderer.frame = animation.frame_index(frame) if animation is not None else 0
            wall_start = time.perf_counter()
            for i in range(frames):
                if advance_animation and animation is not None and frame_count > 0:
                    renderer.frame = animation.frame_index((renderer.frame + 1) % frame_count
                                                           if i else renderer.frame)
                renderer.render(camera, background)
                palette_total += renderer.last_timing.palette_ms
                draw_total += renderer.last_timing.draw_ms
                if renderer.last_timing.palette_counted:
                    palette_frames += 1
                if not offscreen:
                    _tp = time.perf_counter()
                    scene.present()
                    present_total += (time.perf_counter() - _tp) * 1000.0
            wall_ms = (time.perf_counter() - wall_start) * 1000.0
            report_frame = int(getattr(renderer, "frame", frame) or 0)
            renderer.release()
            renderer = None
            n = float(frames)
            palette_ms = palette_total / n
            draw_ms = draw_total / n
            wall_seconds = wall_ms / 1000.0
            fps = (n / wall_seconds) if wall_seconds > 0.0 else 0.0
            if offscreen:
                present_avg = 0.0
                present_value: float | str = PRESENT_MS_NA_OFFSCREEN
                present_status = PRESENT_MS_NA_OFFSCREEN
                present_note = OFFSCREEN_PRESENT_NOTE
                present_numeric = 0.0
            else:
                present_avg = present_total / n
                present_value = present_avg
                present_status = "measured"
                present_note = PRESENT_MS_NOTE
                present_numeric = present_avg
            results.append(BenchModelResult(
                model=os.path.basename(model_path), nvert=int(model.nvert),
                ntris=int(model.ntris), nbone=int(model.nbone), frames=frames,
                frame=report_frame,
                palette_ms=palette_ms, skin_ms=palette_ms, draw_ms=draw_ms,
                present_ms=present_value, fps=fps, palette_ms_total=palette_total,
                draw_ms_total=draw_total, present_ms_total=present_total,
                wall_ms_total=wall_ms, palette_frames=palette_frames,
                present_ms_numeric=present_numeric, present_status=present_status,
                present_note=present_note, width=int(width), height=int(height),
                backend=scene.backend, offscreen=bool(offscreen), view=view))
    finally:
        if renderer is not None:
            try:
                renderer.release()
            except Exception:
                pass
        if scene is not None:
            try:
                scene.release()
            except Exception:
                pass
        if host_hwnd:
            try:
                destroy_window(host_hwnd)
            except Exception:
                pass
    return BenchmarkReport(
        width=int(width), height=int(height), frames=frames, models=tuple(results),
        offscreen=bool(offscreen), backend=scene.backend if scene is not None else "unknown",
        view=view, device=device, conditions=conditions)


# --------------------------------------------------------------------------
# M5: read-only old-viewer (matplotlib) per-frame comparison timing
# --------------------------------------------------------------------------

def measure_old_viewer(model_path, *, size: int = 800, frames: int = 3,
                       view: str = "front", zoom: float = 1.0,
                       mode: str = "texture", bg=None) -> dict:
    """Time the old viewer's drawing entry externally; never modify it.

    Reads ``tools/bma_viewer`` read-only, imports ``bma_model.Model`` and
    ``bma_viewer.render_view_rgba``.  The old viewer's ``render_view_rgba``
    emits a SQUARE ``size x size`` image; it cannot render a 1280x800 rectangle
    without modification, so strictly-same-condition 1280x800 is reported
    ``unknown`` while a real per-frame number at square ``size`` is measured.
    Same model, same view, same (unanimated) frame; no window (FigureCanvasAgg).

    Returns a dict; on failure returns ``{"per_frame_ms": "unknown", ...reason}``.
    Never fabricates a number.
    """
    result: dict = {
        "model": os.path.basename(os.fspath(model_path)),
        "view": view, "size": int(size), "frames": int(frames),
        "drawing_entry": "tools.bma_viewer.bma_viewer.render_view_rgba",
        "model_loader": "tools.bma_viewer.lib.bma_model.Model",
        "condition": "square size=%d (old viewer cannot emit 1280x800 without modification)" % int(size),
        "same_condition_1280x800": "unknown",
        "same_condition_1280x800_reason": (
            "old viewer render_view_rgba emits square size x size; it cannot render "
            "a 1280x800 rectangle without modifying it; per-frame timing IS "
            "measurable externally at square size; see per_frame_ms"),
        "headless": True, "windowless": True,
    }
    repo_root = _repo_root()
    old_root = repo_root / "tools" / "bma_viewer"
    old_lib = old_root / "lib"
    for p in (str(old_root), str(old_lib), str(repo_root / "scripts")):
        if p not in sys.path:
            sys.path.insert(0, p)
    try:
        os.environ.setdefault("MPLBACKEND", "Agg")
        import matplotlib
        try:
            matplotlib.use("Agg", force=False)
        except Exception:
            pass
        import bma_viewer as legacy_viewer  # read-only
        from bma_model import Model as LegacyModel  # read-only
    except Exception as exc:
        result["per_frame_ms"] = "unknown"
        result["ok"] = False
        result["reason"] = "old viewer import failed (headless): %s: %s" % (
            type(exc).__name__, exc)
        return result
    try:
        legacy_model = LegacyModel(os.fspath(model_path))
    except Exception as exc:
        result["per_frame_ms"] = "unknown"
        result["ok"] = False
        result["reason"] = "old viewer model load failed: %s: %s" % (
            type(exc).__name__, exc)
        return result
    bg_value = bg if bg is not None else legacy_viewer.BG_DARK
    frames = int(frames)
    if frames <= 0:
        frames = 1
    # warmup once (texture/projection caches); not counted
    try:
        legacy_viewer.render_view_rgba(legacy_model, view, size=int(size),
                                       zoom=float(zoom), mode=mode, bg=bg_value)
    except Exception as exc:
        result["per_frame_ms"] = "unknown"
        result["ok"] = False
        result["reason"] = "old viewer render_view_rgba failed headless: %s: %s" % (
            type(exc).__name__, exc)
        return result
    samples_ms: list[float] = []
    for _ in range(frames):
        start = time.perf_counter()
        legacy_viewer.render_view_rgba(legacy_model, view, size=int(size),
                                       zoom=float(zoom), mode=mode, bg=bg_value)
        samples_ms.append((time.perf_counter() - start) * 1000.0)
    samples_ms.sort()
    total = sum(samples_ms)
    mean = total / len(samples_ms)
    result.update({
        "ok": True,
        "per_frame_ms": mean,                      # real measured, not fabricated
        "per_frame_ms_total": total,
        "per_frame_ms_min": samples_ms[0],
        "per_frame_ms_max": samples_ms[-1],
        "per_frame_ms_median": samples_ms[len(samples_ms) // 2],
        "samples_ms": samples_ms,
        "nvert": int(getattr(legacy_model, "nvert", 0) or 0),
    })
    return result
