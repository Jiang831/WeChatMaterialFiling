using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;

// Offline build tool. No production store, startup, installation or private-key input.
static void Require(bool ok, string reason)
{
    if (!ok) throw new InvalidDataException(reason);
}

static RSA PublicKey(string path, string pin)
{
    ReleasePackage.CheckPath(path);
    Require(ReleasePackage.IsHash(pin) && new FileInfo(path).Length <= 8192, "INVALID_PUBLISHER_KEY");
    byte[] data = File.ReadAllBytes(path);
    Require(Convert.ToHexStringLower(SHA256.HashData(data)) == pin, "PUBLISHER_PIN_MISMATCH");
    var key = RSA.Create();
    try
    {
        key.ImportSubjectPublicKeyInfo(data, out int used);
        Require(used == data.Length && key.KeySize >= 2048, "INVALID_PUBLISHER_KEY");
        return key;
    }
    catch { key.Dispose(); throw; }
}

static void CheckProduct(string path, string expected)
{
    ReleasePackage.CheckPath(path);
    using var stream = File.OpenRead(path);
    Require(ReleasePackage.IsHash(expected) && ReleasePackage.Digest(stream) == expected, "SIGNED_PRODUCT_HASH_MISMATCH");
    WindowsPublisherTrust.Verify(path);
}

static void Reject(Action attempt, string reason)
{
    try { attempt(); }
    catch (InvalidDataException e) when (e.Message == reason) { return; }
    throw new InvalidOperationException("EXPECTED_" + reason);
}

static void Exercise(string scratch)
{
    // These keys and archives are used only with synthetic files in an empty temporary folder.
    using var key = RSA.Create(2048);
    using var other = RSA.Create(2048);
    string[] paths = [ReleasePackage.Product, "app/WMF.Product.dll", ReleasePackage.SourceIndex,
        "src/product_bridge.py", "src/closure_cli.py", "src/product_dependencies.py",
        "config/desktop-dependencies-win312.txt", "config/upstream.lock.json"];
    var files = paths.ToDictionary(x => x, x => Convert.ToHexStringLower(SHA256.HashData("sample"u8)));
    var manifest = JsonSerializer.SerializeToUtf8Bytes(new
        { schema = "wmf.release.v1", platform = "win-x64", data_contract = "wmf.r4d.data.v1", files });
    var proof = key.SignData(manifest, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
    var keyPath = Path.Combine(scratch, "sample.der");
    File.WriteAllBytes(keyPath, key.ExportSubjectPublicKeyInfo());
    var pin = Convert.ToHexStringLower(SHA256.HashData(key.ExportSubjectPublicKeyInfo()));
    using var verifier = PublicKey(keyPath, pin);
    Reject(() => PublicKey(keyPath, new string('0',64)), "PUBLISHER_PIN_MISMATCH");
    string Make(string mode)
    {
        var path = Path.Combine(scratch, mode + ".zip");
        using var zip = ZipFile.Open(path, ZipArchiveMode.Create);
        void Put(string member, ReadOnlySpan<byte> bytes)
        {
            using var stream = zip.CreateEntry(member).Open();
            stream.Write(bytes);
        }
        Put(ReleasePackage.Index, manifest);
        Put(ReleasePackage.Signature, mode == "bad-signature" ? new byte[proof.Length] : proof);
        foreach (string member in paths)
        {
            if (mode == "missing" && member == ReleasePackage.Product) continue;
            Put(member, mode == "changed" && member == ReleasePackage.Product ? "broken"u8 : "sample"u8);
        }
        return path;
    }
    string good = Make("valid-fixture");
    string stage = Directory.CreateDirectory(Path.Combine(scratch,"staged")).FullName;
    var verified = ReleasePackage.VerifyArchive(good, verifier, stage);
    Require(ReleasePackage.ReadInstalled(stage, verifier).Id == verified.Id, "INSTALLED_ID");
    verified.VerifyInstalled(stage);
    Reject(() => ReleasePackage.VerifyArchive(good, other), "RELEASE_SIGNATURE_INVALID");
    Reject(() => ReleasePackage.VerifyArchive(Make("bad-signature"), verifier), "RELEASE_SIGNATURE_INVALID");
    Reject(() => ReleasePackage.VerifyArchive(Make("changed"), verifier), "RELEASE_FILE_HASH_MISMATCH");
    Reject(() => ReleasePackage.VerifyArchive(Make("missing"), verifier), "RELEASE_ARCHIVE_COVERAGE_MISMATCH");
    File.WriteAllText(Path.Combine(stage,"extra.txt"),"unexpected");
    Reject(() => verified.VerifyInstalled(stage),"RELEASE_UNEXPECTED_FILE");

    var root = Directory.CreateDirectory(Path.Combine(scratch, "selection")).FullName;
    var pointer = Path.Combine(root,"selection.json");
    string a = new('a',64), b = new('b',64), c = new('c',64);
    var initial = ReleaseBootstrap.ReadSelection(root);
    ReleaseBootstrap.Select(root, initial, a);
    var first = ReleaseBootstrap.ReadSelection(root);
    ReleaseBootstrap.Select(root, first, b);
    var second = ReleaseBootstrap.ReadSelection(root);
    Require(second.Current == b && second.Previous == a, "PREVIOUS_LOST");
    Reject(() => ReleaseBootstrap.Select(root, first, c),"RELEASE_SELECTION_CHANGED");
    Require(ReleaseBootstrap.ReadSelection(root) == second, "CONFLICT_OVERWRITE");
    ReleaseBootstrap.Select(root, second, c);
    Require(ReleaseBootstrap.RollbackTarget(root).Selection.Previous == b, "ROLLBACK_TARGET");
    File.WriteAllText(pointer,"{");
    Reject(() => ReleaseBootstrap.ReadSelection(root),"RELEASE_SELECTION_INVALID");
    var recovery = ReleaseBootstrap.RollbackTarget(root);
    Require(recovery.Repair && recovery.Selection.Previous == b, "RECOVERY_TARGET");
    ReleaseBootstrap.Select(root, recovery.Selection, b, true);
    Require(ReleaseBootstrap.ReadSelection(root).Current == b, "RECOVERY_SWITCH");
    File.Delete(pointer);
    Reject(() => ReleaseBootstrap.ReadSelection(root),"RELEASE_SELECTION_MISSING");
    Require(ReleaseBootstrap.RollbackTarget(root) == recovery, "MISSING_RECOVERY");
    File.WriteAllText(Path.Combine(root,"selection.recovery.json"),"{}");
    Reject(() => ReleaseBootstrap.RollbackTarget(root),"RELEASE_SELECTION_INVALID");
    Require(!Directory.EnumerateFiles(root,"*.partial").Any(),"LEFTOVER_SELECTION");
}

try
{
    if (!OperatingSystem.IsWindows()) throw new InvalidOperationException("WINDOWS_REQUIRED");
    if (args is ["product", var exe, var digest])
        CheckProduct(exe, digest);
    else if (args is ["archive", var archive, var keyPath, var pin, var stage])
    {
        using var key = PublicKey(keyPath, pin);
        ReleasePackage.VerifyArchive(archive, key, stage);
        WindowsPublisherTrust.Verify(Path.Combine(stage, ReleasePackage.Product));
    }
    else if (args is ["exercise", var scratch])
    {
        ReleasePackage.CheckPath(scratch);
        Require(!Directory.EnumerateFileSystemEntries(scratch).Any(),"EMPTY_TEST_DIRECTORY_REQUIRED");
        Exercise(scratch);
    }
    else throw new ArgumentException("INVALID_AUDIT_ARGUMENTS");
    Console.WriteLine(args[0] == "exercise" ? "ISOLATED_DRILL_PASS" : "VERIFIED");
    return 0;
}
catch (Exception e)
{
    Console.Error.WriteLine(e is InvalidDataException or InvalidOperationException
        && e.Message.All(c=>char.IsAsciiLetterUpper(c) || char.IsAsciiDigit(c) || c=='_') ? e.Message : e.GetType().Name);
    return 2;
}
