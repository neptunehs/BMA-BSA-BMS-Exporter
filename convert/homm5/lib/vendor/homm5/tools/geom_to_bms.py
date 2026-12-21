"""HoMM5 static model -> King's Bounty `.bms` (no bone section).

Static means the source `_(Model).xdb` has no `<Skeleton>`; those are trees,
rocks, mines, bridges, resources and other props. KB has a dedicated format for
them (`.bms`, `bms-format.md`), so they must NOT be written as a `.bma`: a `.bma`
carries a skeleton and a per-vertex 4-weight skin, neither of which exists here.

Container order is the one `scripts/bms_writer.write_bms` writes (header ->
material section -> part/fragment table -> vertices -> indices); it is repeated
here — not because the order is unknown, but because `write_bms` emits exactly
ONE fragment (`mat_id=0`), and a HoMM5 prop often has 3-5 materials. Multi-fragment
files are the norm in the original game: `models/alchemist.bms` has three,
with `(vfmt, mat_id, idx_off, idx_sz, vert_off)` = `(5,0,0,12066,0)`,
`(5,1,12066,876,0)`, `(5,2,12942,1206,0)` — so `idx_off`/`idx_sz` are counted in
INDICES (they sum to the file's 14148 indices), which this writer follows.

Everything else (position/normal/UV packing, the material block template, the
adaptive scale) is imported from `bms_writer` so the two agree byte-for-byte.

Usage:
  python -B tools/geom_to_bms.py Bigtree Stump1x1_1 -o out/bms
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPO = os.path.dirname(ROOT)
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, HERE)

import geometry                     # noqa: E402
import kbmath                       # noqa: E402
import xdb                          # noqa: E402
import geom_to_bma as G2B           # noqa: E402  (material/texture naming)
import bms_writer as BW             # noqa: E402  (packing + material template)

EXT = xdb.EXTRACT_ROOT
VERSION = 0x00040006                # v6: the most common original BMS (1285/1878)
FLAGS = 0x20000000                  # adaptive (960/1878 originals; 0x20000000 wins)
VFMT = 1                            # 16 B/vertex: pos + normal + uv, no tangents


def normalize_winding(pos, nrm, tris):
    """Measure in OUTPUT space; KB wants dot(cross(v1-v0,v2-v0), n) < 0."""
    positive = 0
    for (a, b, c) in tris:
        p0, p1, p2 = pos[a], pos[b], pos[c]
        e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
        e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
        cr = (e1[1] * e2[2] - e1[2] * e2[1],
              e1[2] * e2[0] - e1[0] * e2[2],
              e1[0] * e2[1] - e1[1] * e2[0])
        nn = [0.0, 0.0, 0.0]
        for v in (a, b, c):
            for k in range(3):
                nn[k] += nrm[v][k] / 3.0
        if cr[0] * nn[0] + cr[1] * nn[1] + cr[2] * nn[2] > 0:
            positive += 1
    flip = positive > (len(tris) - positive)
    if flip:
        tris = [(a, c, b) for (a, b, c) in tris]
    return tris, positive, flip


def convert(name_or_xdb, out_dir, invert_v=False, quiet=False,
            alpha_min=0.01, probe_alpha=True, stem=None, taken=None):
    path = name_or_xdb
    if not os.path.exists(path):
        hits = glob.glob(os.path.join(EXT, '_(Model)', '**',
                                      '%s.(Model).xdb' % path), recursive=True)
        if not hits:
            raise SystemExit('no model document matched %r' % path)
        path = hits[0]
    info = xdb.model_info(path)
    if info['skeleton_uid']:
        raise SystemExit('%s HAS a skeleton: use geom_to_bma.py' % info['name'])
    gpath = os.path.join(EXT, 'bin', 'Geometries', info['geometry_uid'])
    meshes = geometry.load(gpath, want_skin=False)
    if not meshes:
        raise SystemExit('geometry %s carries no mesh data (%d bytes; the '
                         'shipped record is a stub)'
                         % (info['geometry_uid'], os.path.getsize(gpath)))

    plans = G2B.plan_materials(info, alpha_min=alpha_min,
                               probe_alpha=probe_alpha)
    meshes = G2B.declared_group_meshes(
        meshes, info['material_quantities'], len(plans))
    materials = plans

    # ---- vertices, grouped by material so each fragment is one contiguous run
    order = sorted(range(len(meshes)), key=lambda i: (meshes[i].material_index, i))
    pos, nrm, uvs = [], [], []
    vert_base = {}
    for mi in order:
        m = meshes[mi]
        vert_base[mi] = len(pos)
        for v in range(m.vertex_count):
            p = (m.positions[v * 3], m.positions[v * 3 + 1], m.positions[v * 3 + 2])
            pos.append(kbmath.map_vec(p))
            n = kbmath.map_vec((m.normals[v * 3], m.normals[v * 3 + 1],
                                m.normals[v * 3 + 2]))
            ln = math.sqrt(sum(c * c for c in n))
            nrm.append((n[0] / ln, n[1] / ln, n[2] / ln) if ln > 1e-9
                       else (0.0, 1.0, 0.0))
            uu, vv = m.uvs[v * 2], m.uvs[v * 2 + 1]
            uvs.append((uu, 1.0 - vv if invert_v else vv))

    if len(pos) > 0xFFFE:
        raise SystemExit('%s: %d vertices exceeds u16 index range'
                         % (info['name'], len(pos)))

    tris = []
    for mi in order:
        m = meshes[mi]
        base = vert_base[mi]
        for t in range(0, len(m.indices) - 2, 3):
            a, b, c = m.indices[t], m.indices[t + 1], m.indices[t + 2]
            if max(a, b, c) >= m.vertex_count:
                continue
            tris.append((base + a, base + b, base + c))
    tris, positive, flipped = normalize_winding(pos, nrm, tris)

    # one fragment per material, in material ascending order; a vertex's material
    # is the mesh it came from (its vertices are contiguous, see vert_base)
    slot_of_vertex = []
    for mi in order:
        m = meshes[mi]
        slot_of_vertex.extend([m.material_index] * m.vertex_count)

    by_mat = {}
    for (a, b, c) in tris:
        by_mat.setdefault(slot_of_vertex[a], []).append((a, b, c))

    indices = []
    fragments = []
    for slot in sorted(by_mat):
        lo = len(indices)
        for (a, b, c) in by_mat[slot]:
            indices.extend((a, b, c))
        fragments.append({'mat_id': slot, 'idx_off': lo,
                          'idx_sz': len(indices) - lo})

    # ---- pack (identical helpers to bms_writer, so both produce the same bytes)
    mainscale = BW.compute_adaptive_scale(pos)
    payload = bytearray()
    for i in range(len(pos)):
        packed = BW.pack_pos_adaptive(pos[i], mainscale)
        payload.extend(struct.pack('<HHHH', *packed))
        payload.extend(struct.pack('<I', BW.pack_normal(nrm[i])))
        pu, pv = BW.pack_uv(uvs[i])
        payload.extend(struct.pack('<HH', pu, pv))

    tex_names = [m['diffuse'] for m in plans]
    # Per-material blocks (family/blend/two-sided from plan_materials, shared with
    # the BMA path), then the MeshFragments label exactly ONCE after the last block
    # -- bms_reader finds the fragment table by searching for that label.
    mat_data = G2B.material_blocks(plans) + struct.pack(
        '<I', BW.LABEL_MESH_FRAGMENTS)

    out = bytearray()
    out.extend(struct.pack('<I', VERSION))
    out.extend(struct.pack('<I', BW.LABEL_MESH_HEADER))
    out.extend(struct.pack('<I', FLAGS))
    out.extend(struct.pack('<f', mainscale))
    out.extend(struct.pack('<I', BW.LABEL_MESH_MATERIALS))
    out.extend(struct.pack('<I', len(tex_names)))
    out.extend(mat_data)
    out.extend(struct.pack('<I', len(fragments)))
    for f in fragments:
        out.extend(struct.pack('<IIII', VFMT, f['mat_id'], f['idx_off'],
                               f['idx_sz']))
        if (VERSION & 0xFF) >= 7:
            out.extend(struct.pack('<I', 0))
    out.extend(struct.pack('<I', BW.LABEL_MESH_VERTICES))
    out.extend(struct.pack('<I', len(pos)))
    out.extend(payload)
    out.extend(struct.pack('<I', BW.LABEL_MESH_INDICES))
    out.extend(struct.pack('<I', len(indices)))
    for i in indices:
        out.extend(struct.pack('<H', i))

    os.makedirs(out_dir, exist_ok=True)
    stem = G2B.out_stem(info, stem, taken)
    dst = os.path.join(out_dir, stem + '.bms')
    with open(dst, 'wb') as fh:
        fh.write(out)

    report = {'model': info['name'], 'stem': stem, 'format': 'bms', 'file': dst,
              'geometry': info['geometry_uid'], 'vertices': len(pos),
              'triangles': len(tris), 'indices': len(indices),
              'fragments': len(fragments), 'materials': plans,
              'fragments_detail': fragments,
              'winding_positive_before': positive, 'flipped': flipped,
              'mainscale': mainscale, 'version': VERSION, 'flags': FLAGS,
              'vfmt': VFMT}
    with open(os.path.join(out_dir, stem + '.kbmap.json'), 'w',
              encoding='utf-8') as fh:
        json.dump(report, fh, indent=1, ensure_ascii=False)
    if not quiet:
        print('[ok] %-26s bms  verts=%d tris=%d frags=%d mats=%d flipped=%d'
              % (info['name'], len(pos), len(tris), len(fragments),
                 len(tex_names), 1 if flipped else 0))
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('models', nargs='+')
    ap.add_argument('-o', '--out', default=os.path.join(ROOT, 'out', 'bms'))
    ap.add_argument('--invert-v', action='store_true')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--alpha-min', type=float, default=0.01)
    ap.add_argument('--no-alpha-probe', action='store_true')
    a = ap.parse_args()
    for m in a.models:
        convert(m, a.out, a.invert_v, a.quiet, a.alpha_min,
                not a.no_alpha_probe)


if __name__ == '__main__':
    main()
