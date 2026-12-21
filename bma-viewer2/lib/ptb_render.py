#!/usr/bin/env python3
"""Viewer 2 D3D9 particle pass for the attach-point PTB preview.

Contract: ``the specification`` §13.2 and
``the specification`` §2.12/§2.16.

The pass runs **inside the model's BeginScene/EndScene** (``StaticRenderer``
calls it as ``particle_pass`` after the group loop), so particles share the
model's camera, viewport and depth buffer.  Required states:

* ``ZENABLE=1`` and ``ZWRITEENABLE=0`` — particles are occluded by the model
  but never occlude each other;
* blend uses the effect's own ``particle_blend`` triple mapped 1:1 onto
  ``D3DRS_BLENDOP/SRCBLEND/DESTBLEND`` (ptb-player.md §2.12);
* missing texture -> 1x1 white texture (engine draws the quad with the default
  white stage, ptb-player.md §2.17), reported as ``MISSING-TEX:`` by
  ``PtbPreview.status()``.

Geometry comes from :class:`ptb_preview.PtbPreview` in world space; this module
only packs vertices and issues the draws.
"""
from __future__ import annotations

import time

import numpy as np

import ptb_preview
from scene import solid_dds_bytes

#: D3DFVF_XYZ | D3DFVF_DIFFUSE | D3DFVF_TEX1
PTB_FVF = 0x002 | 0x040 | 0x100
PTB_STRIDE = 24          # 3*float + D3DCOLOR + 2*float
#: D3DFVF_XYZ | D3DFVF_NORMAL | D3DFVF_DIFFUSE | D3DFVF_TEX1
PTB_FVF_MESH = 0x002 | 0x010 | 0x040 | 0x100
PTB_STRIDE_MESH = 36     # pos3 (12) + normal3 (12) + D3DCOLOR (4) + uv2 (8)

D3DRS_ZENABLE = 7
D3DRS_ZWRITEENABLE = 14
D3DRS_CULLMODE = 22
D3DRS_ALPHATESTENABLE = 15
D3DRS_FILLMODE = 8
#: D3DCULL_NONE (1). 3 is D3DCULL_CCW and would cull half the billboards.
D3DCULL_NONE = 1
D3DFILL_SOLID = 3
D3DZB_TRUE = 1

VERTEX_SHADER_SOURCE = r"""
// Viewer 2 PTB pass: world-space triangles -> clip space, no lighting.
float4x4 ViewProj : register(c0);

struct VSInput
{
    float3 position : POSITION0;
    float4 color    : COLOR0;
    float2 uv       : TEXCOORD0;
};

struct VSOutput
{
    float4 position : POSITION0;
    float4 color    : COLOR0;
    float2 uv       : TEXCOORD0;
};

VSOutput viewer2_ptb_vs(VSInput input)
{
    VSOutput output;
    output.position = mul(float4(input.position, 1.0), ViewProj);
    output.color = input.color;
    output.uv = input.uv;
    return output;
}
"""

PIXEL_SHADER_SOURCE = r"""
sampler2D Diffuse : register(s0);

float4 viewer2_ptb_ps(float4 color : COLOR0, float2 uv : TEXCOORD0) : COLOR
{
    // The CPU player multiplies vertex colour by the sampled texel, including
    // alpha (soft edges / alpha masks are the only shape source, §2.16.1).
    return color * tex2D(Diffuse, uv);
}
"""

MESH_VERTEX_SHADER_SOURCE = r"""
// Type-5 mesh instance: world-space position/normal -> clip space.
float4x4 ViewProj : register(c0);

struct VSInput
{
    float3 position : POSITION0;
    float3 normal   : NORMAL0;
    float4 color    : COLOR0;
    float2 uv       : TEXCOORD0;
};

struct VSOutput
{
    float4 position : POSITION0;
    float3 normal   : TEXCOORD0;
    float4 color    : COLOR0;
    float2 uv       : TEXCOORD1;
    float3 world    : TEXCOORD2;
};

VSOutput viewer2_ptb_mesh_vs(VSInput input)
{
    VSOutput output;
    output.position = mul(float4(input.position, 1.0), ViewProj);
    output.normal = input.normal;
    output.color = input.color;
    output.uv = input.uv;
    output.world = input.position;
    return output;
}
"""

MESH_PIXEL_SHADER_SOURCE = r"""
 // Type-5 mesh material: the K_Diffuse body plus the family's spec/env terms.
 //
 // Family terms come from the same shipped PS bodies the model renderer ports
 // (shaders.py): Diffuse = no spec/env, Specular = spec lobe only,
 // SpecularEnv = env * cEnv, SpecularEnvmask = env * (cEnv * texEnvmask),
 // SpecularEnvSpecmask = env * (cEnv * texSpecular).
 // MatFlags.x = specular term on, MatFlags.y = env term on; the family's env
 // mask is bound to s3 (1x1 white when the family has no mask), so the body
 // needs no branch.
 float4 Eye     : register(c9);
 float4 MatDiff : register(c10);
 float4 MatLum  : register(c11);
 float4 MatSpec : register(c12);
 float4 MatEnv  : register(c13);
 float4 MatFlags: register(c14);
 sampler2D  Diffuse : register(s0);
 sampler2D  Spec    : register(s1);
 samplerCUBE Env    : register(s2);
 sampler2D  EnvMask : register(s3);

 struct PSInput
 {
     float3 normal : TEXCOORD0;
     float4 color  : COLOR0;
     float2 uv     : TEXCOORD1;
     float3 world  : TEXCOORD2;
 };

 float4 viewer2_ptb_mesh_ps(PSInput input) : COLOR
 {
     float4 tex = tex2D(Diffuse, input.uv);
     float3 N = normalize(input.normal);
     float3 V = normalize(Eye.xyz - input.world);
     float3 L = normalize(float3(-1.0, 1.0, -1.0));
     float3 Lh = normalize(float3(L.x, 0.0, L.z));
     float ndl = max(dot(N, L), 0.0);
     float ndlh = max(dot(N, Lh), 0.0);
     float v1y = min(ndlh, 1.0 - ndl);
     float3 c28 = min(ndl + v1y, 1.0) * MatDiff.rgb;
     float v0w = max(1.0 - 2.0 * max(max(c28.r, c28.g), c28.b), 0.0);
     float3 lit = MatDiff.rgb * (ndl + v1y)
                + float3(0.4, 0.35, 0.3) * MatDiff.rgb * v0w;
     float luma = clamp(lit.r + lit.g + lit.b, 1.0, 1.2);
     lit = lit * luma + MatLum.rgb;
     float4 specTex = tex2D(Spec, input.uv);
     float3 H = normalize(V + L);
     float lobe = pow(saturate(dot(N, H)), 4.0) * 1.5;
     float3 spec = saturate(MatSpec.rgb * specTex.rgb * saturate(lobe));
     float3 env = texCUBE(Env, reflect(-V, N)).rgb;
     float3 env_mask = tex2D(EnvMask, input.uv).rgb;
     float3 rgb = saturate(lit * tex.rgb + spec * MatFlags.x);
     rgb += env * (MatEnv.rgb * env_mask) * MatFlags.y;
     return float4(rgb, tex.a) * input.color;
 }
"""


class PtbRenderer:
    """One GPU particle pass bound to a :class:`ptb_preview.PtbPreview`."""

    def __init__(self, scene, preview: ptb_preview.PtbPreview):
        self.scene = scene
        self.preview = preview
        try:
            preview.viewport = int(scene.height)
        except Exception:
            pass
        self.vertex_shader = None
        self.pixel_shader = None
        self.mesh_vertex_shader = None
        self.mesh_pixel_shader = None
        self._textures: dict[str, object] = {}
        self._cubes: dict[str, object] = {}
        self._mesh_material_notes: set[tuple] = set()
        self._white = None
        self.texture_status: list[str] = []
        self.last_cpu_ms: float | None = None
        self.last_vertices = 0
        self.released = False
        try:
            vs = scene.compile_shader(VERTEX_SHADER_SOURCE, "vs_2_0", "viewer2_ptb_vs")
            self.vertex_shader = scene.create_vertex_shader(vs)
            ps = scene.compile_shader(PIXEL_SHADER_SOURCE, "ps_2_0", "viewer2_ptb_ps")
            self.pixel_shader = scene.create_pixel_shader(ps)
            mvs = scene.compile_shader(MESH_VERTEX_SHADER_SOURCE, "vs_2_0", "viewer2_ptb_mesh_vs")
            self.mesh_vertex_shader = scene.create_vertex_shader(mvs)
            mps = scene.compile_shader(MESH_PIXEL_SHADER_SOURCE, "ps_2_0", "viewer2_ptb_mesh_ps")
            self.mesh_pixel_shader = scene.create_pixel_shader(mps)
        except BaseException:
            self.release()
            raise

    # -- textures ------------------------------------------------------------
    def _white_texture(self):
        if self._white is None:
            data = solid_dds_bytes((1.0, 1.0, 1.0, 1.0), 1)
            self._white = self.scene.load_texture_memory(data, "ptb-white-1x1")
        return self._white

    def texture_for(self, name: str):
        key = (name or "").lower()
        if not key:
            return self._white_texture()
        if key in self._textures:
            return self._textures[key]
        data = self.preview.texture_resolver.resolve_bytes(name)
        if data is None:
            self._textures[key] = None
            self.texture_status.append("MISSING-TEX:%s" % name)
            self.preview.missing_textures.add(key)
            return self._white_texture()
        try:
            handle = self.scene.load_texture_memory(data, "ptb-tex:%s" % name)
        except Exception as exc:
            self._textures[key] = None
            self.texture_status.append("ptb-texture-error:%s:%s" % (name, exc))
            self.preview.missing_textures.add(key)
            return self._white_texture()
        self._textures[key] = handle
        return handle

    def _cube_texture_for(self, name: str):
        key = (name or "").lower()
        if not key:
            return self._white_texture()
        if key in self._cubes:
            return self._cubes[key]
        data = self.preview.texture_resolver.resolve_bytes(name)
        handle = None
        if data is None:
            self.texture_status.append("MISSING-TEX-CUBE:%s" % name)
        else:
            try:
                handle = self.scene.load_cube_texture_memory(
                    data, "ptb-cube:%s" % name)
            except Exception as exc:
                self.texture_status.append(
                    "cube-texture-error:%s:%s" % (name, exc))
        if handle is None:
            # A failed cubemap is reported and drawn white; it is not silently
            # treated as a valid environment map (MISSING-TEX is the contract).
            self.preview.missing_textures.add(key)
            handle = self._white_texture()
        self._cubes[key] = handle
        return handle

    def _draw_mesh_batch(self, batch, camera) -> bool:
        """Draw one type-5 mesh instance with its material family's terms."""
        if self.mesh_vertex_shader is None or self.mesh_pixel_shader is None:
            return False
        if batch.normal is None or batch.material is None:
            return False
        data = _pack_mesh_vertices(batch)
        if not data:
            return False
        scene = self.scene
        scene.set_fvf(PTB_FVF_MESH)
        scene.set_vertex_shader(self.mesh_vertex_shader)
        scene.set_pixel_shader(self.mesh_pixel_shader)
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        c_diff, c_lum, c_spec, c_env, family = batch.material
        use_spec, env_kind = ptb_preview.mesh_family_terms(family)
        eye = getattr(camera, "eye", (0.0, 0.0, 0.0))
        consts = (float(eye[0]), float(eye[1]), float(eye[2]), 1.0,
                  float(c_diff[0]), float(c_diff[1]), float(c_diff[2]), 1.0,
                  float(c_lum[0]), float(c_lum[1]), float(c_lum[2]), 1.0,
                  float(c_spec[0]), float(c_spec[1]), float(c_spec[2]), 1.0,
                  float(c_env[0]), float(c_env[1]), float(c_env[2]), 1.0)
        scene.set_pixel_shader_constants(9, consts, 5)
        flags = (1.0 if use_spec else 0.0, 1.0 if env_kind else 0.0, 0.0, 0.0)
        scene.set_pixel_shader_constants(14, flags, 1)
        scene.set_texture(self.texture_for(batch.texture), 0)
        scene.set_texture(self.texture_for(batch.spec_texture), 1)
        scene.set_texture(self._cube_texture_for(batch.env_texture), 2)
        if env_kind == 3:
            mask = self.texture_for(batch.spec_texture)
        elif env_kind == 2:
            mask = self.texture_for(batch.env_mask_texture)
        else:
            mask = self._white_texture()
        scene.set_texture(mask, 3)
        note_key = (batch.spec_texture, batch.env_texture, family,
                    batch.env_mask_texture)
        if note_key not in self._mesh_material_notes:
            self._mesh_material_notes.add(note_key)
            self.texture_status.append(
                "mesh-material=%s;spec:%s;env:%s;env-mask:%s;spec-term:%s"
                % (family or "unknown", batch.spec_texture or "none",
                   batch.env_texture or "none",
                   {0: "none", 1: "cEnv", 2: "texEnvmask",
                    3: "specular-dds"}[env_kind],
                   "on" if use_spec else "off"))
            if family not in ptb_preview.MESH_FAMILY_TERMS:
                self.texture_status.append(
                    "mesh-family-not-dispatched:%s" % (family or "unknown"))
        scene.set_sampler_wrap_linear(0, linear=True, wrap=True)
        scene.set_sampler_wrap_linear(1, linear=True, wrap=True)
        scene.set_sampler_wrap_linear(3, linear=True, wrap=True)
        scene.draw_triangles_up(data, PTB_STRIDE_MESH)
        return True

    # -- drawing -------------------------------------------------------------
    def render(self, camera) -> int:
        """Draw every batch; must be called between BeginScene and EndScene."""
        if self.released or self.preview is None or self.preview.sim is None:
            return 0
        cpu_start = time.perf_counter()
        batches = self.preview.collect(camera)
        if not batches:
            self.last_cpu_ms = (time.perf_counter() - cpu_start) * 1000.0
            self.last_vertices = 0
            return 0
        scene = self.scene
        scene.set_fvf(PTB_FVF)
        scene.set_stream_source(0, None, 0, 0)
        scene.set_indices(None)
        scene.set_vertex_shader(self.vertex_shader)
        scene.set_pixel_shader(self.pixel_shader)
        scene.set_vertex_shader_constants(0, camera.view_proj_upload, 4)
        scene.set_render_state(D3DRS_ZENABLE, D3DZB_TRUE)
        scene.set_render_state(D3DRS_ZWRITEENABLE, 0)
        scene.set_render_state(D3DRS_ALPHATESTENABLE, 0)
        scene.set_render_state(D3DRS_CULLMODE, D3DCULL_NONE)
        scene.set_render_state(D3DRS_FILLMODE, D3DFILL_SOLID)
        vertices = 0
        for batch in batches:
            op, src, dst = batch.blend
            scene.set_blend(int(op), int(src), int(dst), enabled=True)
            if batch.kind == "mesh" and self._draw_mesh_batch(batch, camera):
                vertices += batch.vertex_count
                continue
            texture = self.texture_for(batch.texture)
            scene.set_texture(texture, 0)
            scene.set_sampler_wrap_linear(0, linear=True, wrap=True)
            data = _pack_vertices(batch)
            if not data:
                continue
            scene.draw_triangles_up(data, PTB_STRIDE)
            vertices += len(data) // PTB_STRIDE
        scene.set_render_state(D3DRS_FILLMODE, D3DFILL_SOLID)
        scene.set_render_state(D3DRS_ZWRITEENABLE, 1)
        self.last_cpu_ms = (time.perf_counter() - cpu_start) * 1000.0
        self.last_vertices = vertices
        return vertices

    def status(self) -> list[str]:
        return list(self.texture_status)

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        errors = []
        handles = list(self._textures.values()) + list(self._cubes.values()) + [self._white]
        seen = set()
        for handle in handles:
            if not handle:
                continue
            pointer = self.scene._pointer_value(handle)
            if pointer in seen:
                continue
            seen.add(pointer)
            try:
                self.scene.release_resource(handle)
            except Exception as exc:
                errors.append("ptb-texture: %r" % (exc,))
        self._textures.clear()
        self._cubes.clear()
        self._white = None
        for label, handle in (("ptb-vs", self.vertex_shader),
                              ("ptb-ps", self.pixel_shader),
                              ("ptb-mesh-vs", self.mesh_vertex_shader),
                              ("ptb-mesh-ps", self.mesh_pixel_shader)):
            if not handle:
                continue
            try:
                self.scene.release_resource(handle)
            except Exception as exc:
                errors.append("%s: %r" % (label, exc))
        self.vertex_shader = None
        self.pixel_shader = None
        self.mesh_vertex_shader = None
        self.mesh_pixel_shader = None
        if errors:
            raise OSError("PtbRenderer release 失败: " + "; ".join(errors))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            self.release()
        except Exception as cleanup:
            self.scene.release_errors.append("PtbRenderer cleanup: %r" % (cleanup,))
            if exc_type is None:
                raise
        return False


def _pack_vertices(batch: ptb_preview.DrawBatch) -> bytes:
    """Pack ``(pos, rgba, uv)`` into ``FLOAT3 + D3DCOLOR + FLOAT2`` bytes."""
    count = int(batch.pos.shape[0])
    if count <= 0:
        return b""
    dtype = np.dtype([("pos", "<f4", (3,)), ("color", "<u4"), ("uv", "<f4", (2,))])
    out = np.zeros(count, dtype=dtype)
    out["pos"] = batch.pos.astype(np.float32, copy=False)
    rgba = np.clip(np.asarray(batch.rgba, dtype=np.float32), 0.0, 1.0)
    channels = np.rint(rgba * 255.0).astype(np.uint32)
    out["color"] = ((channels[:, 3] & 0xFF) << 24 | (channels[:, 0] & 0xFF) << 16
                    | (channels[:, 1] & 0xFF) << 8 | (channels[:, 2] & 0xFF))
    out["uv"] = np.asarray(batch.uv, dtype=np.float32)
    return out.tobytes()


def _pack_mesh_vertices(batch: ptb_preview.DrawBatch) -> bytes:
    """Pack ``(pos, normal, rgba, uv)`` for the 48B mesh-material vertex."""
    count = int(batch.pos.shape[0])
    if count <= 0 or batch.normal is None:
        return b""
    nrm = np.asarray(batch.normal, dtype=np.float32)
    if nrm.shape[0] != count:
        return b""
    dtype = np.dtype([("pos", "<f4", (3,)), ("normal", "<f4", (3,)),
                      ("color", "<u4"), ("uv", "<f4", (2,))])
    out = np.zeros(count, dtype=dtype)
    out["pos"] = batch.pos.astype(np.float32, copy=False)
    out["normal"] = nrm
    rgba = np.clip(np.asarray(batch.rgba, dtype=np.float32), 0.0, 1.0)
    channels = np.rint(rgba * 255.0).astype(np.uint32)
    out["color"] = ((channels[:, 3] & 0xFF) << 24 | (channels[:, 0] & 0xFF) << 16
                    | (channels[:, 1] & 0xFF) << 8 | (channels[:, 2] & 0xFF))
    out["uv"] = np.asarray(batch.uv, dtype=np.float32)
    return out.tobytes()
