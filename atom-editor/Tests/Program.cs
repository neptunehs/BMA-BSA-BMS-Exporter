namespace AtomEditor.Tests;

public static class Program
{
    public static int Main(string[] args)
    {
        string corpus = args.Length > 0
            ? args[0]
            : @"C:\Users\neptunehs\AppData\Local\Temp\opencode\atom_kfs";

        Console.WriteLine("=== atom editor: parser unit tests ===");
        int a = RoundTrip.RunUnit();

        Console.WriteLine();
        Console.WriteLine("=== atom editor: diagnostics rule tests ===");
        int b = RuleTests.RunAll();

        Console.WriteLine();
        Console.WriteLine("=== atom editor: corpus round-trip (R1) ===");
        int c = RoundTrip.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: edit round-trip (end to end) ===");
        int d = EditRoundTrip.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: mutation paths (Add/Remove/SetValue) ===");
        int m = MutationTests.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: structural edits across the real corpus ===");
        int f = StructuralFuzz.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: vocabulary rules D009/D010/D018 ===");
        int v = VocabRuleTests.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: typed value layer (SlashVector/EventValue/AlphaRamp/BsaIndex) ===");
        int s = ValueSyntaxTests.Run(corpus);

        Console.WriteLine();
        Console.WriteLine("=== atom editor: CLI command layer (guards, indent, encoding, numbering) ===");
        int k = CliTests.Run(corpus);

        int total = a + b + c + d + m + f + v + s + k;
        Console.WriteLine();
        Console.WriteLine(total == 0
            ? "ALL TESTS PASSED"
            : $"FAILURES: unit={a} rules={b} roundtrip={c} edit={d} mutation={m} fuzz={f} vocab={v} syntax={s} cli={k}");
        return total;
    }
}
