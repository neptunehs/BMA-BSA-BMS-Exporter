"""Diagnostics + analysis context (port of ``Rules/Diagnostic.cs``)."""

from enum import IntEnum


class Severity(IntEnum):
    """Ordered so ``OrderByDescending(Severity)`` is just a numeric sort.

    The C# enum is Info, Warning, Error -- Error is the largest value, which is
    what makes "sort by severity descending" put Errors first.
    """

    INFO = 0
    WARNING = 1
    ERROR = 2

    @property
    def label(self):
        """The C# ``enum`` name, as printed by ``Diagnostic.ToString``.

        A property rather than ``__str__``: on Python 3.10 an ``IntEnum`` formats
        as its integer, so ``f"[{severity}]"`` would print ``[2]`` instead of
        ``[Error]``.
        """
        return {Severity.INFO: "Info", Severity.WARNING: "Warning",
                Severity.ERROR: "Error"}[self]


class Diagnostic:
    """One diagnostic. Every rule carries a spec citation, so the UI can never show an unsourced opinion."""

    __slots__ = ("id", "severity", "message", "spec_section", "where", "detail")

    def __init__(self, id, severity, message, spec_section, where=None, detail=None):
        self.id = id
        self.severity = severity
        self.message = message
        self.spec_section = spec_section
        self.where = where
        self.detail = detail

    def __str__(self):
        # C# string interpolation renders a null Where as the empty string, so a
        # root-level diagnostic really does print two spaces before the em dash.
        where = self.where if self.where is not None else ""
        return (f"[{self.severity.label}] {self.id} {where} "
                f"\u2014 {self.message} (\u00a7{self.spec_section})")


class AnalysisContext:
    """Extra facts a rule may need that live outside the .atom text."""

    def __init__(self):
        # BSA frame count per animation role, if the caller could resolve them.
        self.role_frame_counts = {}
        # Animation role -> referenced .bsa file name.
        self.role_bsa_files = {}
        # Finds clip files by name across a configured root. None means no index, so
        # D002 cannot resolve anything and stays inert -- which is required, because
        # a guessed frame count produces a false "provably never fires".
        self.bsa = None
        # Set when the caller verified the file against the corpus.
        self.is_known_corpus_file = False
        # Known brace-damaged files, so D001 can be de-escalated.
        self.known_brace_damaged_files = set()
        # Lua function names available to script_calccells=.
        self.lua_functions = set()
        # Localisation keys available to warning=.
        self.lng_keys = set()
        # Whether the two vocabularies were actually loaded.
        #
        # This matters more than it looks: an empty vocabulary must DISABLE
        # D009/D010, not fire them on every line. Reporting "unknown function" for
        # all 244 script_calccells lines because the .lua files were not found would
        # be worse than not having the rule. The rules are inert until this is true.
        self.has_vocabularies = False
        # Where the vocabulary came from, shown in the diagnostic text.
        self.vocabulary_source = ""
