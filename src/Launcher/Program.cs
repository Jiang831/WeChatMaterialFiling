using System.Diagnostics;
using System.Text;
using System.Text.Json;

if (args.Length > 0 && args[0] is "release-verify" or "release-install" or "release-start" or "release-rollback")
{
    if (!OperatingSystem.IsWindows()) return 2;
    return ReleaseBootstrap.Run(args);
}

if (args.Length > 0 && args[0] == "ensure-python")
{
    if (!OperatingSystem.IsWindows()) return 2;
    return await PythonSetup.Ensure(args.Skip(1).ToArray());
}

if (args.Length > 0 && args[0] == "inspect-python")
{
    if (!OperatingSystem.IsWindows()) return 2;
    string? path = null;
    string? providerPath = null;
    string? receiptStatus = null;
    if (args.Length == 3 && args[1] == "--path") path = args[2];
    else if (args.Length == 3 && args[1] == "--environment-result")
    {
        (receiptStatus, providerPath) = EnvironmentReceipt.Read(args[2]);
    }
    else if (args.Length != 1)
    {
        Console.Error.WriteLine("Usage: WMF.Launcher inspect-python [--path <python.exe> | --environment-result <receipt.json>]");
        return 2;
    }
    var result = await PythonRuntime.Inspect(path, providerPath);
    Console.OutputEncoding = new UTF8Encoding(false);
    Console.WriteLine(JsonSerializer.Serialize(new
    {
        schema = "wmf.python-inspection.v1",
        status = result.Status,
        path = result.Path,
        source = result.Source,
        version = result.Version,
        sqlite = result.Sqlite,
        environment_result = receiptStatus,
        attempts = result.Attempts
    }, new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower }));
    return result.Status == "READY" ? 0 : 2;
}

// Legacy maintenance commands retain their original dispatch contracts.
var allowed = new HashSet<string>(StringComparer.Ordinal) { "init", "status", "environment", "collect", "groups", "open", "update", "runtime-status", "resolve", "static", "rollback" };
if (args.Length != 1 || !allowed.Contains(args[0])) { Console.Error.WriteLine("WMF: unsupported command"); return 2; }
DirectoryInfo? root = new DirectoryInfo(AppContext.BaseDirectory);
while (root != null && !File.Exists(Path.Combine(root.FullName, "src", "foundation.py"))) root = root.Parent;
if (root == null) { Console.Error.WriteLine("WMF: project files not found"); return 2; }
var cmd = args[0];
var runtime = new HashSet<string> { "runtime-status", "resolve", "static", "rollback" }.Contains(cmd);
var psi = new ProcessStartInfo { FileName = "py.exe", UseShellExecute = false, WorkingDirectory = root.FullName };
psi.ArgumentList.Add("-3.12"); psi.ArgumentList.Add(Path.Combine(root.FullName,"src", runtime ? "runtime_manager.py" : "foundation.py"));
psi.ArgumentList.Add(cmd == "runtime-status" ? "status" : cmd);
try { using var p = Process.Start(psi); if (p == null) return 1; p.WaitForExit(); return p.ExitCode; }
catch (Exception) { Console.Error.WriteLine("WMF: cannot start Python 3.12 launcher"); return 1; }
