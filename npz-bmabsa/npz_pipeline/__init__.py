#!/usr/bin/env python3
"""``npz_pipeline`` -- reviewed runtime contracts for the NPZ animation port.

This package is the M1 home for the **paired rig and size contract** of task
``09-19-npz-oneclick-animation-port`` ( §3/§4,  M1).  It is
a pure-computation layer: it reads original assets through the existing readers
and exposes immutable, validated contracts for the retarget entry
``npz_to_bsa.py``.

Modules
-------
``native_target``
    Direct native-BMA target adapter (slot IDs/order, raw parents, full binds,
    original group palettes).  No GLB carrier, no implicit three-slot prefix.
``paired_rig``
    D1 size policy (``preserve`` vs ``match_source``), the shared paired
    BMA+BSA rest transform, the new-BMA emitter and the pairing validator.
``transfer`` (M2)
    The single authoritative ordinary row-space transfer operator
    (``T_rest @ inv(S_rest) @ S_anim``, true inverse), the row point proxy, and
    the named/inspectable target policies (``PolicyReport``).
``correspondence`` (M2)
    Indexed source->target correspondence decisions (fail-loud explicit
    overrides, exact/canonical/family-side/geometry stages), measured
    weighted-region role evidence, and the motion contract separating dynamic
    carriers from the semantic pelvis.
``validate`` (M3)
    Independent read-back validation (structural gates + an FK/palette/skinning
    path that does not import the production retargeter) and the two M0-gap
    detectors: all-frame no-graft vs graft body equality, and the wrist/contact
    anomaly detector (hand/forearm palette disagreement + hand-to-part gap).
``family`` (M3)
    Read-only locomotion-family continuity check: detects the actual native
    root slot, reports straight-boundary world displacement, and never writes a
    file or calls ``locomotion_normalize.normalize_family``.
``job`` (M3)
    The set-level ``PortJob`` service: one immutable model-level analysis, then
    deterministic per-clip processing with bounded memory.
``report`` (M3)
    Versioned JSON/Markdown manifest, per-axis aggregation (machine / visual /
    game), staging/publication and hash-gated resume.

The set-level CLI wrapper is ``port_bsa_set.py``.

Evidence for the engine contracts lives in
the engine-contract research notes
(E1/E2/E3/E4, M1/M2) and the owning format notes
(including the dated M2 corrections).
"""

PIPELINE_VERSION = "npz_pipeline/2"
