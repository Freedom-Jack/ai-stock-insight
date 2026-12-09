using System;
using System.Diagnostics;
using System.IO;

internal static class StockInsight {
    [STAThread]
    private static void Main() {
        var root = AppDomain.CurrentDomain.BaseDirectory;
        Process.Start(new ProcessStartInfo {
            FileName = Path.Combine(root, @"runtime\pythonw.exe"),
            Arguments = "-E -s -B -m stockinsight.launcher",
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true
        });
    }
}
