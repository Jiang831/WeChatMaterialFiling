using System.ComponentModel;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text.Json;

internal static class ReleaseBootstrap
{
    const string StoreMarker = "wmf.release.store.v1\n";
    const string Pointer = "selection.json";
    const string Recovery = "selection.recovery.json";
    internal record Selection(string? Current, string? Previous);

    internal static int Run(string[] args)
    {
        if (args is not (["release-verify", _] or ["release-install", _] or ["release-start", _] or ["release-rollback"]
                        or ["release-install" or "release-start", _, "--environment-result", _]
                        or ["release-rollback", "--environment-result", _]))
            return Report("RELEASE_ARGUMENTS_INVALID", 2);
        try
        {
            using var publisher = WindowsPublisherTrust.OpenPublisher();
            if (args[0] == "release-verify")
                return Report("VERIFIED", 0, ReleasePackage.VerifyArchive(LocalFile(args[1]), publisher).Id);

            if (args[0] == "release-start" && !InstanceRouter.Commands.Contains(args[1]))
                return Report("RELEASE_ENTRY_INVALID", 2);
            var providerPath = args.Length >= 3 ? EnvironmentReceipt.Read(LocalFile(args[^1])).Path : null;
            using var gate = new Mutex(false, @"Global\" + InstanceRouter.Key + ".ReleaseStore");
            bool owned;
            try { owned = gate.WaitOne(TimeSpan.FromSeconds(6)); }
            catch (AbandonedMutexException) { owned = true; }
            if (!owned) return Report("RELEASE_OPERATION_BUSY", 2);
            try
            {
                string root = StorePath();
                if (args[0] == "release-install") return Install(root, LocalFile(args[1]), publisher, providerPath);
                CheckStore(root, create: false);
                return args[0] == "release-rollback" ? Rollback(root, publisher, providerPath)
                    : Start(root, ReadSelection(root), args[1], publisher, providerPath);
            }
            finally { gate.ReleaseMutex(); }
        }
        catch (Exception error) when (error is InvalidDataException or IOException or UnauthorizedAccessException or JsonException or CryptographicException
                                      or KeyNotFoundException or InvalidOperationException or ArgumentException or Win32Exception)
        {
            string reason = error is InvalidDataException && error.Message.All(c => char.IsAsciiLetterUpper(c) || char.IsAsciiDigit(c) || c == '_')
                ? error.Message : error.GetType().Name;
            return Report(reason, 2);
        }
    }

    static int Report(string status, int code, string? release = null)
    {
        Console.WriteLine(JsonSerializer.Serialize(new { schema = "wmf.release.operation.v1", status, release }));
        return code;
    }

    static string StorePath()
    {
        var profile = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (!Path.IsPathFullyQualified(profile)) throw new InvalidDataException("RELEASE_LOCAL_PROFILE_UNAVAILABLE");
        return Path.Combine(profile, "JZH", "WMF-2.0-Release");
    }

    static string LocalFile(string path)
    {
        if (!Path.IsPathFullyQualified(path)) throw new InvalidDataException("RELEASE_ABSOLUTE_PACKAGE_PATH_REQUIRED");
        return Path.GetFullPath(path);
    }

    static void CheckStore(string root, bool create)
    {
        ReleasePackage.CheckPath(root);
        string marker = Path.Combine(root, ".wmf-release-store");
        ReleasePackage.CheckPath(marker);
        if (!File.Exists(marker))
        {
            if (!create) throw new InvalidDataException("RELEASE_NOT_INSTALLED");
            if (Directory.Exists(root) && Directory.EnumerateFileSystemEntries(root).Any())
                throw new InvalidDataException("RELEASE_STORE_UNOWNED");
            Directory.CreateDirectory(root);
            using var stream = new FileStream(marker, FileMode.CreateNew);
            stream.Write(System.Text.Encoding.ASCII.GetBytes(StoreMarker));
        }
        if (new FileInfo(marker).Length != StoreMarker.Length || File.ReadAllText(marker) != StoreMarker)
            throw new InvalidDataException("RELEASE_STORE_UNOWNED");
    }

    internal static Selection ReadSelection(string root, bool recovery = false)
    {
        string path = Path.Combine(root, recovery ? Recovery : Pointer);
        ReleasePackage.CheckPath(path);
        try
        {
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            if (stream.Length > 2048) throw new InvalidDataException("RELEASE_SELECTION_INVALID");
            using var doc = JsonDocument.Parse(stream);
            var value = doc.RootElement;
            if (value.ValueKind != JsonValueKind.Object || value.EnumerateObject().Count() != 2
                || !value.TryGetProperty("Current", out var current) || current.ValueKind != JsonValueKind.String
                || !value.TryGetProperty("Previous", out var previous)
                || previous.ValueKind is not (JsonValueKind.String or JsonValueKind.Null))
                throw new InvalidDataException("RELEASE_SELECTION_INVALID");
            var data = new Selection(current.GetString(), previous.GetString());
            if (!ReleasePackage.IsHash(data.Current) || (data.Previous != null && !ReleasePackage.IsHash(data.Previous))
                || data.Current == data.Previous) throw new InvalidDataException("RELEASE_SELECTION_INVALID");
            return data;
        }
        catch (FileNotFoundException)
        {
            if (recovery || File.Exists(Path.Combine(root, Recovery))) throw new InvalidDataException("RELEASE_SELECTION_MISSING");
            return new Selection(null, null);
        }
        catch (JsonException) { throw new InvalidDataException("RELEASE_SELECTION_INVALID"); }
    }

    internal static (Selection Selection, bool Repair) RollbackTarget(string root)
    {
        try { return (ReadSelection(root), false); }
        catch (InvalidDataException e) when (e.Message is "RELEASE_SELECTION_INVALID" or "RELEASE_SELECTION_MISSING")
        {
            var backup = ReadSelection(root, recovery: true);
            return (new Selection(null, backup.Current), true);
        }
    }

    internal static void Select(string root, Selection old, string next, bool repair = false)
    {
        if (!ReleasePackage.IsHash(next)) throw new InvalidDataException("RELEASE_SELECTION_INVALID");
        if (next == old.Current) return;
        string path = Path.Combine(root, Pointer);
        string backup = Path.Combine(root, Recovery);
        ReleasePackage.CheckPath(path);
        ReleasePackage.CheckPath(backup);
        string temp = Path.Combine(root, Guid.NewGuid().ToString("N") + ".partial");
        var created = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        try
        {
            using (created)
            {
                JsonSerializer.Serialize(created, new Selection(next, old.Current));
                created.Flush(true);
            }
            if (repair)
            {
                if (RollbackTarget(root) != (old, true) || next != old.Previous)
                    throw new InvalidDataException("RELEASE_SELECTION_CHANGED");
                File.Move(temp, path, overwrite: true);
            }
            else
            {
                if (ReadSelection(root) != old) throw new InvalidDataException("RELEASE_SELECTION_CHANGED");
                if (old.Current == null)
                {
                    File.Copy(temp, backup);
                    File.Move(temp, path);
                }
                else File.Replace(temp, path, backup);
            }
        }
        finally { File.Delete(temp); }
    }

    static bool ProductRunning()
    {
        if (!Mutex.TryOpenExisting(@"Global\" + InstanceRouter.Key, out var current)) return false;
        current.Dispose();
        return true;
    }

    static int Install(string root, string archive, RSA publisher, string? providerPath)
    {
        if (ProductRunning()) return Report("CLOSE_RUNNING_WMF_BEFORE_INSTALL", 2);
        // Detect untrusted/corrupt archives before writing an installation slot.
        var checkedArchive = ReleasePackage.VerifyArchive(archive, publisher);
        CheckStore(root, create: true);
        var old = ReadSelection(root);
        string versions = Path.Combine(root, "versions");
        ReleasePackage.CheckPath(versions);
        Directory.CreateDirectory(versions);
        string final = Path.Combine(versions, checkedArchive.Id);
        ReleasePackage.CheckPath(final);
        if (!Directory.Exists(final))
        {
            var stage = Directory.CreateDirectory(Path.Combine(versions, ".stage-" + Guid.NewGuid().ToString("N"))).FullName;
            var staged = ReleasePackage.VerifyArchive(archive, publisher, stage);
            if (staged.Id != checkedArchive.Id) throw new InvalidDataException("RELEASE_PACKAGE_CHANGED");
            CheckRuntime(stage, providerPath);
            Directory.Move(stage, final);
        }
        else
        {
            OpenSelected(root, checkedArchive.Id, publisher).Package.VerifyInstalled(final);
            CheckRuntime(final, providerPath);
        }
        if (ProductRunning()) return Report("CLOSE_RUNNING_WMF_BEFORE_INSTALL", 2);
        Select(root, old, checkedArchive.Id);
        return Report("INSTALLED", 0, checkedArchive.Id);
    }

    static (ReleasePackage Package, string Folder) OpenSelected(string root, string? id, RSA publisher)
    {
        if (!ReleasePackage.IsHash(id)) throw new InvalidDataException("RELEASE_NOT_INSTALLED");
        var folder = Path.Combine(root, "versions", id!);
        var manifest = ReleasePackage.ReadInstalled(folder, publisher);
        if (manifest.Id != id) throw new InvalidDataException("RELEASE_SELECTION_HASH_MISMATCH");
        return (manifest, folder);
    }

    static int Rollback(string root, RSA publisher, string? providerPath)
    {
        if (ProductRunning()) return Report("CLOSE_RUNNING_WMF_BEFORE_ROLLBACK", 2);
        var (selected, repair) = RollbackTarget(root);
        if (selected.Previous == null) return Report("RELEASE_NO_PREVIOUS_VERSION", 2);
        var previous = OpenSelected(root, selected.Previous, publisher);
        previous.Package.VerifyInstalled(previous.Folder);
        CheckRuntime(previous.Folder, providerPath);
        if (ProductRunning()) return Report("CLOSE_RUNNING_WMF_BEFORE_ROLLBACK", 2);
        Select(root, selected, previous.Package.Id, repair);
        return Report(repair ? "RELEASE_SELECTION_RECOVERED" : "ROLLED_BACK", 0, previous.Package.Id);
    }

    static ProcessStartInfo TrustedProcess(string executable, string folder)
    {
        var process = new ProcessStartInfo(executable) { WorkingDirectory = folder, UseShellExecute = false, CreateNoWindow = true };
        foreach (var key in process.Environment.Keys.Where(key => key.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase)
                     || key.StartsWith("PIP_", StringComparison.OrdinalIgnoreCase)).ToArray())
            process.Environment.Remove(key);
        process.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        return process;
    }

    static string CheckRuntime(string folder, string? providerPath = null)
    {
        WindowsPublisherTrust.Verify(Path.Combine(folder, ReleasePackage.Product));
        var runtime = PythonRuntime.Inspect(null, providerPath).GetAwaiter().GetResult();
        if (runtime.Path == null) throw new InvalidDataException(runtime.Status);
        var process = TrustedProcess(runtime.Path, folder);
        process.ArgumentList.Add("-I");
        process.ArgumentList.Add("-B");
        process.ArgumentList.Add(Path.Combine(folder, "src", "product_dependencies.py"));
        process.ArgumentList.Add("check");
        process.RedirectStandardOutput = true;
        process.RedirectStandardError = true;
        using var child = Process.Start(process) ?? throw new InvalidOperationException();
        var output = child.StandardOutput.ReadToEndAsync();
        var errors = child.StandardError.ReadToEndAsync();
        if (!child.WaitForExit(10000))
        {
            try { child.Kill(entireProcessTree: true); } catch (InvalidOperationException) { }
            throw new InvalidDataException("RELEASE_DEPENDENCIES_CHECK_TIMEOUT");
        }
        if (child.ExitCode != 0) throw new InvalidDataException("RELEASE_PRIVATE_DEPENDENCIES_NOT_READY");
        return runtime.Path;
    }

    static int Start(string root, Selection selected, string command, RSA publisher, string? providerPath)
    {
        var (package, folder) = OpenSelected(root, selected.Current, publisher);
        var request = Guid.NewGuid();
        string version = InstanceRouter.VersionPrefix + package.SourceHash.ToUpperInvariant() + ":release:" + package.Id;
        if (ProductRunning()) return InstanceRouter.Forward(command, request, version)
            ? Report("HANDOFF_ACCEPTED", 0, package.Id) : Report("RELEASE_EXISTING_WINDOW_INCOMPATIBLE", 2, package.Id);

        package.VerifyInstalled(folder);
        string python = CheckRuntime(folder, providerPath);
        string launches = Path.Combine(folder, ".r4-product", "launches");
        ReleasePackage.CheckPath(launches);
        Directory.CreateDirectory(launches);
        string id = request.ToString("N");
        string receipt = Path.Combine(launches, id + ".json");
        var start = TrustedProcess(Path.Combine(folder, ReleasePackage.Product), folder);
        start.Environment["WMF_RESOLVED_PYTHON_EXE"] = python;
        start.Environment["WMF_RELEASE_ID"] = package.Id;
        start.ArgumentList.Add(command);
        start.ArgumentList.Add(id);
        using var process = Process.Start(start) ?? throw new InvalidOperationException();
        var elapsed = Stopwatch.StartNew();
        while (elapsed.Elapsed < TimeSpan.FromSeconds(30))
        {
            if (File.Exists(receipt))
            {
                ReleasePackage.CheckPath(receipt);
                if (new FileInfo(receipt).Length > 16384) return Report("RELEASE_RECEIPT_INVALID", 2, package.Id);
                using var json = JsonDocument.Parse(File.ReadAllBytes(receipt));
                var ack = json.RootElement;
                if (ack.GetProperty("id").GetString() != id || ack.GetProperty("command").GetString() != command
                    || ack.GetProperty("version").GetString() != version)
                    return Report("RELEASE_RECEIPT_INVALID", 2, package.Id);
                return ack.GetProperty("status").GetString() is "ready" or "accepted"
                    ? Report("HANDOFF_ACCEPTED", 0, package.Id) : Report("RELEASE_PRODUCT_REJECTED", 2, package.Id);
            }
            if (process.HasExited) return Report("RELEASE_PRODUCT_EXITED", 2, package.Id);
            Thread.Sleep(70);
        }
        return Report("RELEASE_PRODUCT_RECEIPT_TIMEOUT", 2, package.Id);
    }
}
