#!/usr/bin/env python3
"""KB autorig core — standalone (public) subset.

This is the **trimmed standalone copy** shipped with the public NPZ toolset.
Only the two modules the NPZ animation port actually consumes are present:

* :mod:`kb_autorig_core.matrices`  -- row/column matrix helpers
* :mod:`kb_autorig_core.reference` -- original BMA decode (ReferenceRig)

``npz_pipeline.native_target`` imports ``ReferenceRig`` / ``decode_reference``
from :mod:`kb_autorig_core.reference`; nothing else from this package is used by
the port.

Why this file differs from the development ``kb_autorig_core/__init__.py``
------------------------------------------------------------------------------
The development package eagerly re-exports every module, including the M2/M3/M4
fitting stack (``fit`` / ``incremental`` / ``weights`` / ``ownership`` /
``solve`` / ``reduce``), which requires **SciPy**.  The public toolset's declared
runtime dependency set is Python + NumPy only, so the eager imports are removed
here and only the shipped submodules are re-exported.  Importing any of the
omitted names is a packaging error in this copy, not a supported use.

Synced from ``kb_autorig_core/{matrices,reference}.py`` (see
``PUBLIC_RUNTIME_MANIFEST.json`` for the recorded source hashes).
"""

from .matrices import (  # noqa: F401
    bind_condition,
    bind_from_flat,
    bind_pivot,
    is_valid_bind,
)
from .reference import (  # noqa: F401
    ReferenceRig,
    decode_reference,
)

__all__ = [
    "bind_condition",
    "bind_from_flat",
    "bind_pivot",
    "is_valid_bind",
    "ReferenceRig",
    "decode_reference",
]
