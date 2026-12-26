using System.ComponentModel;
using System.Diagnostics;
using System.Text.Json;
using System.Text.RegularExpressions;

internal static class PythonSetup
{
    internal static async Task<int> Ensure(string[] args)
    {
        if (args.Length != 2 || args[0] != "--approved-version" || !Regex.IsMatch(args[1], @"\A3\.12\.[0-9]{1,3}\z"))
        {
            Console.Error.WriteLine("Usage: WMF.Launcher ensure-python --approved-version <reviewed 3.12.x version>");
            return 2;
        }

        var before = await PythonRuntime.Inspect(null);
        if (before.Status == "READY") return Report("EXISTING_RUNTIME_REUSED", before);
        if (before.Attempts.Any(result => result.Status == "EXECUTION_BLOCKED_BY_POLICY"))
            return Report("PYTHON_EXECUTION_BLOCKED_BY_POLICY", before);

        // Use the registered App Installer alias in the current user's WindowsApps directory.
        var winget = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "Microsoft", "WindowsApps", "winget.exe");
        if (!File.Exists(winget)) return Report("WINDOWS_PACKAGE_MANAGER_UNAVAILABLE", before);
        if (Console.IsInputRedirected || Console.IsOutputRedirected) return Report("INTERACTIVE_CONFIRMATION_REQUIRED", before);
        string version = args[1];
        Console.Error.WriteLine($"Install Python {version} (x64) for this Windows user from the configured WinGet source? Type INSTALL to confirm.");
        if (Console.ReadLine() != "INSTALL") return Report("CANCELLED", before);

        var start = new ProcessStartInfo(winget) { UseShellExecute = false, WorkingDirectory = Environment.SystemDirectory };
        foreach (var item in new[] { "install", "--id", "Python.Python.3.12", "--exact", "--source", "winget",
                     "--version", version, "--architecture", "x64", "--scope", "user", "--no-upgrade", "--interactive" })
            start.ArgumentList.Add(item);
        using Process? process = Start(start, before);
        if (process == null) return 2;
        // The installer may have changed the runtime even when it did not complete.
        // Wait for its exit and recheck before deciding whether startup can resume.
        await process.WaitForExitAsync();
        var after = await PythonRuntime.Inspect(null);
        if (process.ExitCode != 0) return Report("INSTALL_NOT_COMPLETED", after, process.ExitCode);
        return Report(after.Status == "READY" ? "INSTALLED_AND_RECHECKED" : "INSTALL_RECHECK_FAILED", after, process.ExitCode);
    }

    static Process? Start(ProcessStartInfo start, PythonRuntime.Result before)
    {
        try { return Process.Start(start) ?? throw new InvalidOperationException(); }
        catch (Win32Exception error)
        {
            string status = error.NativeErrorCode switch
            {
                5 or 740 => "INSTALL_ACCESS_DENIED",
                577 or 1260 => "INSTALL_BLOCKED_BY_POLICY",
                _ => "INSTALL_EXECUTION_FAILED"
            };
            Report(status, before, error.NativeErrorCode);
            return null;
        }
        catch (InvalidOperationException)
        {
            Report("INSTALL_EXECUTION_FAILED", before);
            return null;
        }
    }

    static int Report(string status, PythonRuntime.Result runtime, int? exitCode = null)
    {
        Console.WriteLine(JsonSerializer.Serialize(new
        {
            schema = "wmf.python-setup.v1", status, installer_exit_code = exitCode,
            path = runtime.Path, source = runtime.Source, version = runtime.Version, inspection = runtime.Status
        }));
        return status is "EXISTING_RUNTIME_REUSED" or "INSTALLED_AND_RECHECKED" ? 0 : 2;
    }
}
