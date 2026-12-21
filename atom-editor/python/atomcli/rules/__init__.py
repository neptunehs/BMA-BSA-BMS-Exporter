"""Rule registry and the diagnostics engine facade.

Mirrors the C# split: ``Rules/Diagnostic.cs`` -> :mod:`atomcli.rules.diagnostic`,
``Rules/Analyzer.cs`` -> :mod:`atomcli.rules.analyzer`,
``Rules/VocabLoader.cs`` -> :mod:`atomcli.rules.vocab_loader`.
"""

from .analyzer import Analyzer
from .diagnostic import AnalysisContext, Diagnostic, Severity
from .vocab_loader import VocabLoader

__all__ = ["Analyzer", "AnalysisContext", "Diagnostic", "Severity", "VocabLoader"]
