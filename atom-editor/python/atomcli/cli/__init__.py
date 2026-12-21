"""The command layer (port of ``Cli/Commands.cs`` + ``Cli/Program.cs``).

Every verb goes through the same guarded Core API; nothing here parses text by
hand, and no verb addresses a line number. Output streams are injected, so the
verbs can be driven in memory by a test as well as by the console.
"""

from .commands import CliExit, CliOptions, Commands, Session
from .program import main

__all__ = ["CliExit", "CliOptions", "Commands", "Session", "main"]
