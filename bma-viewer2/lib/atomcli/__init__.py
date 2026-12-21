"""atomcli -- guarded .atom editing, pure Python.

Python port of the C# AtomEditor CLI (``gui/atom-editor/{Core,Rules,Cli}``).
The design contract is  / 12.2 / 12.3 of
``: structural addressing (never a line
number), all-or-nothing guards before any write, dry-run by default, and the
same exit codes as the C# build.

The C# sources remain the reference implementation; this package mirrors their
module layout one-to-one so the two can be diffed by reading:

    core/document.py         <- Core/AtomDocument.cs
    core/nodes.py            <- Core/BlockNode.cs + Core/ScalarEntry.cs + OpaqueNode.cs
    core/structure_ops.py    <- Core/StructureOps.cs
    core/value_syntax.py     <- Core/ValueSyntax.cs
    core/animation_syntax.py <- Core/AnimationSyntax.cs
    core/value_guards.py     <- Core/ValueGuards.cs
    core/bsa_index.py        <- Core/BsaIndex.cs
    rules/diagnostic.py      <- Rules/Diagnostic.cs
    rules/analyzer.py        <- Rules/Analyzer.cs
    rules/vocab_loader.py    <- Rules/VocabLoader.cs
    generated/corpus_data.py <- Generated/CorpusData.g.cs
    cli/commands.py          <- Cli/Commands.cs
    cli/program.py           <- Cli/Program.cs
"""

__all__ = ["core", "rules", "generated", "cli"]
