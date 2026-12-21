using System;
using System.Windows.Forms;

namespace AtomEditor.App;

/// <summary>
/// Entry point. Standard STAThread WinForms bootstrap.
/// See the atom-editor design notes for the layout.
/// </summary>
internal static class Program
{
    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MainForm());
    }
}
