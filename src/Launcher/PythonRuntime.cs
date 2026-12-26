using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using Microsoft.Win32;

internal static class PythonRuntime
{
    const string Probe = "import json,platform,sqlite3,struct,sys,sysconfig; print(json.dumps(dict(path=sys.executable, version=platform.python_version(), target=sysconfig.get_platform(), sqlite=sqlite3.sqlite_version, matches=sys.implementation.name=='cpython' and sys.version_info[:2]==(3,12) and struct.calcsize('P')==8 and sysconfig.get_platform()=='win-amd64')))";
    internal record Attempt(string Source, string? Path, string Status, int? ExitCode = null);
    internal record Result(string Status, string? Path, string? Source, string? Version, string? Sqlite, List<Attempt> Attempts);

    internal static async Task<Result> Inspect(string? explicitPath, string? providerPath = null)
    {
        List<Attempt> attempts = [];
        HashSet<string> seen = new(StringComparer.OrdinalIgnoreCase);
        foreach (var (path, source) in Candidates(explicitPath, providerPath, attempts))
        {
            if (!seen.Add(path)) continue;
            var probe = await Check(path, source);
            attempts.Add(probe.Attempt);
            if (probe.Attempt.Status == "READY")
                return new("READY", probe.Attempt.Path, source, probe.Version, probe.Sqlite, attempts);
        }

        string status = explicitPath is not null ? attempts[0].Status
            : attempts.Count == 0 || attempts.All(item => item.Status is "PATH_NOT_FOUND" or "NO_REGISTERED_INTERPRETER")
                ? "PYTHON_MISSING" : "PYTHON_NOT_USABLE";
        return new(status, null, null, null, null, attempts);
    }

    static IEnumerable<(string Path, string Source)> Candidates(string? explicitPath, string? providerPath, List<Attempt> attempts)
    {
        if (explicitPath is not null)
        {
            yield return (explicitPath, "REQUESTED");
            yield break;
        }
        if (!string.IsNullOrWhiteSpace(providerPath)) yield return (providerPath, "QEM_PROVIDER");
        if (Environment.GetEnvironmentVariable("WMF_PYTHON_EXE") is { Length: > 0 } configured)
            yield return (configured, "CONFIGURED");

        foreach (var hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
        {
            var candidate = RegistryPython(hive, attempts);
            if (candidate != null) yield return (candidate, "REGISTRY");
        }
        foreach (var folder in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries))
        {
            var directory = folder.Trim().Trim('"');
            if (LocalPath(directory) && !directory.Contains(@"\Microsoft\WindowsApps", StringComparison.OrdinalIgnoreCase))
                yield return (Path.Combine(directory, "python.exe"), "PATH");
        }
        var windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        if (LocalPath(windows)) yield return (Path.Combine(windows, "py.exe"), "PY_LAUNCHER");
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (LocalPath(local)) yield return (Path.Combine(local, @"Programs\Python\Launcher\py.exe"), "PY_LAUNCHER");
    }

    static string? RegistryPython(RegistryHive hive, List<Attempt> attempts)
    {
        try
        {
            using var baseKey = RegistryKey.OpenBaseKey(hive, RegistryView.Registry64);
            using var install = baseKey.OpenSubKey(@"Software\Python\PythonCore\3.12\InstallPath");
            return install?.GetValue("ExecutablePath") as string
                ?? (install?.GetValue(null) is string folder ? Path.Combine(folder, "python.exe") : null);
        }
        catch (Exception error) when (error is UnauthorizedAccessException or System.Security.SecurityException or IOException)
        {
            attempts.Add(new("REGISTRY", null, error is IOException ? "REGISTRY_READ_FAILED" : "ACCESS_DENIED"));
            return null;
        }
    }

    static bool LocalPath(string path) => path.Length >= 3 && char.IsAsciiLetter(path[0])
        && path[1] == ':' && (path[2] is '\\' or '/') && Path.IsPathFullyQualified(path);

    static async Task<(Attempt Attempt, string? Version, string? Sqlite)> Check(string path, string source)
    {
        (Attempt, string?, string?) Fail(string status, int? code = null) => (new(source, path, status, code), null, null);
        if (!LocalPath(path) || !string.Equals(Path.GetExtension(path), ".exe", StringComparison.OrdinalIgnoreCase))
            return Fail("INVALID_EXECUTABLE_PATH");

        bool delegated = source == "PY_LAUNCHER";
        try
        {
            path = Path.GetFullPath(path);
            if ((File.GetAttributes(path) & FileAttributes.Directory) != 0) return Fail("INVALID_EXECUTABLE_PATH");
            var start = new ProcessStartInfo(path)
            {
                UseShellExecute = false, CreateNoWindow = true,
                WorkingDirectory = Environment.SystemDirectory,
                RedirectStandardOutput = true, RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8
            };
            foreach (var key in start.Environment.Keys.Where(key => key.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase)).ToArray())
                start.Environment.Remove(key);
            if (delegated) start.ArgumentList.Add("-3.12");
            foreach (var item in new[] { "-I", "-S", "-B", "-X", "utf8", "-c", Probe }) start.ArgumentList.Add(item);

            using var process = Process.Start(start) ?? throw new InvalidOperationException("Process did not start");
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(4));
            var output = process.StandardOutput.ReadToEndAsync(timeout.Token);
            var errors = process.StandardError.ReadToEndAsync(timeout.Token);
            try
            {
                await process.WaitForExitAsync(timeout.Token);
                await Task.WhenAll(output, errors);
            }
            catch (OperationCanceledException)
            {
                try { if (!process.HasExited) process.Kill(entireProcessTree: true); }
                catch (Exception error) when (error is Win32Exception or InvalidOperationException) { }
                return Fail("PROBE_TIMEOUT");
            }
            if (process.ExitCode != 0)
                return Fail(delegated && process.ExitCode == 103 ? "NO_REGISTERED_INTERPRETER" : "EXECUTION_FAILED", process.ExitCode);
            using var data = JsonDocument.Parse(await output);
            var result = data.RootElement;
            if (!result.GetProperty("matches").GetBoolean()) return Fail("VERSION_OR_ARCHITECTURE_MISMATCH");
            var reported = result.GetProperty("path").GetString();
            if (reported == null || !LocalPath(reported)) return Fail("REPORTED_PATH_INVALID");
            if (delegated)
            {
                var checkedPath = await Check(reported, "FIXED_PATH");
                return (checkedPath.Attempt with { Source = source }, checkedPath.Version, checkedPath.Sqlite);
            }
            if (!string.Equals(Path.GetFullPath(reported), path, StringComparison.OrdinalIgnoreCase))
                return Fail("REPORTED_PATH_MISMATCH");
            return (new(source, path, "READY"), result.GetProperty("version").GetString(), result.GetProperty("sqlite").GetString());
        }
        catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException) { return Fail("PATH_NOT_FOUND"); }
        catch (UnauthorizedAccessException) { return Fail("ACCESS_DENIED"); }
        catch (Win32Exception error)
        {
            return Fail(error.NativeErrorCode switch
            {
                5 or 740 => "ACCESS_DENIED",
                577 or 1260 => "EXECUTION_BLOCKED_BY_POLICY",
                _ => "EXECUTION_FAILED"
            }, error.NativeErrorCode);
        }
        catch (Exception error) when (error is JsonException or KeyNotFoundException or InvalidOperationException)
        { return Fail("INVALID_PROBE_RESPONSE"); }
        catch (ArgumentException) { return Fail("INVALID_EXECUTABLE_PATH"); }
        catch (IOException) { return Fail("EXECUTION_FAILED"); }
    }
}
