"""Core: the parser, the tree, the structural rules and the value grammars.

Nothing here touches the console; the command layer (``atomcli.cli``) is the only
place that writes output, which is what lets the same code be driven from a test.
"""

from .animation_syntax import AnimShape, AnimationValue
from .bsa_index import BsaIndex
from .document import AtomDocument, AtomEncodingKind
from .nodes import BlockNode, OpaqueNode, ScalarEntry
from .structure_ops import (add_arena_bonus, reject_name, reject_value,
                            remove_arena_bonus, renumber_arena_bonuses)
from .value_guards import reject as reject_value_shape
from .value_syntax import (AlphaRamp, EventValue, SlashVector,
                           is_boolean_literal, required_key_count)

__all__ = [
    "AnimShape", "AnimationValue", "BsaIndex", "AtomDocument", "AtomEncodingKind",
    "BlockNode", "OpaqueNode", "ScalarEntry", "add_arena_bonus", "reject_name",
    "reject_value", "remove_arena_bonus", "renumber_arena_bonuses",
    "reject_value_shape", "AlphaRamp", "EventValue", "SlashVector",
    "is_boolean_literal", "required_key_count",
]
