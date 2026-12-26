using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;

// Format shared with the offline release assembly tool. Keep the signing key out of the build.
internal sealed class ReleasePackage
{
    internal const string Index = "release.json";
    internal const string Signature = "release.sig";
    internal const string Product = "app/WMF.Product.exe";
    internal const string SourceIndex = "DEV4.source-manifest.json";
    const long MaxPayload = 1024L * 1024 * 1024;
    static readonly HashSet<string> Reserved = new(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "PRN", "AUX", "NUL", "COM0", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT0", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
    };

    internal string Id { get; }
    internal string SourceHash => Files[SourceIndex];
    readonly Dictionary<string, string> Files;

    ReleasePackage(string id, Dictionary<string, string> files) => (Id, Files) = (id, files);

    internal static bool IsHash(string? text) => text is { Length: 64 } && text.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f');
    internal static string Digest(Stream stream) => Convert.ToHexStringLower(SHA256.HashData(stream));

    static string ReadMember(ZipArchiveEntry entry, Stream? destination)
    {
        using var stream = entry.Open();
        using var digest = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        long remaining = entry.Length;
        byte[] buffer = new byte[65536];
        while (remaining > 0)
        {
            int size = stream.Read(buffer, 0, (int)Math.Min(buffer.Length, remaining));
            if (size == 0) throw new InvalidDataException("RELEASE_ARCHIVE_SIZE_MISMATCH");
            remaining -= size;
            digest.AppendData(buffer, 0, size);
            destination?.Write(buffer, 0, size);
        }
        if (stream.ReadByte() != -1) throw new InvalidDataException("RELEASE_ARCHIVE_SIZE_MISMATCH");
        return Convert.ToHexStringLower(digest.GetHashAndReset());
    }

    static bool SafeName(string name)
    {
        if (name.Length is < 1 or > 240) return false;
        return name.Split('/').All(part => part.Length > 0 && !part.EndsWith('.') && !Reserved.Contains(part.Split('.')[0])
            && part.All(c => char.IsAsciiLetterOrDigit(c) || c is '_' or '-' or '.'));
    }

    internal static void CheckPath(string path)
    {
        for (string? part = path; part != null; part = Path.GetDirectoryName(part))
        {
            try
            {
                if ((File.GetAttributes(part) & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidDataException("RELEASE_REPARSE_POINT");
            }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
        }
    }

    static byte[] ReadBounded(Stream stream, int limit)
    {
        using var buffer = new MemoryStream();
        byte[] chunk = new byte[8192];
        int count;
        while ((count = stream.Read(chunk, 0, chunk.Length)) != 0)
        {
            if (buffer.Length + count > limit) throw new InvalidDataException("RELEASE_METADATA_TOO_LARGE");
            buffer.Write(chunk, 0, count);
        }
        return buffer.ToArray();
    }

    static ReleasePackage Identify(Stream index, Stream signature, RSA publisher)
    {
        var contents = ReadBounded(index, 524288);
        var proof = ReadBounded(signature, 1024);
        if (publisher.KeySize < 2048 || !publisher.VerifyData(contents, proof, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1))
            throw new InvalidDataException("RELEASE_SIGNATURE_INVALID");
        using var document = JsonDocument.Parse(contents);
        var value = document.RootElement;
        if (value.ValueKind != JsonValueKind.Object || value.EnumerateObject().Count() != 4
            || value.GetProperty("schema").GetString() != "wmf.release.v1"
            || value.GetProperty("platform").GetString() != "win-x64"
            || value.GetProperty("data_contract").GetString() != "wmf.r4d.data.v1")
            throw new InvalidDataException("RELEASE_CONTRACT_UNSUPPORTED");
        var files = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var member in value.GetProperty("files").EnumerateObject())
        {
            var hash = member.Value.GetString();
            if (!SafeName(member.Name) || !IsHash(hash) || !AllowedPayload(member.Name) || !files.TryAdd(member.Name, hash!))
                throw new InvalidDataException("RELEASE_MANIFEST_ENTRY_INVALID");
        }
        string[] mandatory = [Product, "app/WMF.Product.dll", SourceIndex, "src/product_bridge.py",
            "src/closure_cli.py", "src/product_dependencies.py", "config/desktop-dependencies-win312.txt", "config/upstream.lock.json"];
        if (files.Count > 4096 || mandatory.Any(name => !files.ContainsKey(name)))
            throw new InvalidDataException("RELEASE_PAYLOAD_INCOMPLETE");
        return new ReleasePackage(Convert.ToHexStringLower(SHA256.HashData(contents)), files);
    }

    static bool AllowedPayload(string name) => name == SourceIndex || name.StartsWith("app/", StringComparison.Ordinal)
        || name.StartsWith("src/", StringComparison.Ordinal) || name.StartsWith("config/", StringComparison.Ordinal)
        || name.StartsWith(".r4-product/python-deps/", StringComparison.Ordinal);

    internal static ReleasePackage ReadInstalled(string folder, RSA publisher)
    {
        var index = Path.Combine(folder, Index);
        var proof = Path.Combine(folder, Signature);
        CheckPath(index);
        CheckPath(proof);
        using var metadata = File.OpenRead(index);
        using var signature = File.OpenRead(proof);
        return Identify(metadata, signature, publisher);
    }

    internal void VerifyInstalled(string folder)
    {
        var found = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void CheckFolder(string path)
        {
            foreach (var member in Directory.EnumerateFileSystemEntries(path))
            {
                var relative = Path.GetRelativePath(folder, member).Replace('\\', '/');
                if ((File.GetAttributes(member) & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidDataException("RELEASE_REPARSE_POINT");
                if (Directory.Exists(member))
                {
                    // Only the receipt directory is writable at run time. None of its files are loaded as code.
                    if (relative != ".r4-product/launches") CheckFolder(member);
                    continue;
                }
                if (relative is Index or Signature) continue;
                if (!Files.TryGetValue(relative, out var expected) || !found.Add(relative))
                    throw new InvalidDataException("RELEASE_UNEXPECTED_FILE");
                using var stream = File.OpenRead(member);
                if (Digest(stream) != expected) throw new InvalidDataException("RELEASE_FILE_HASH_MISMATCH");
            }
        }
        CheckPath(folder);
        CheckFolder(folder);
        if (found.Count != Files.Count) throw new InvalidDataException("RELEASE_PAYLOAD_INCOMPLETE");
    }

    internal static ReleasePackage VerifyArchive(string file, RSA publisher, string? stage = null)
    {
        CheckPath(file);
        if (stage != null)
        {
            CheckPath(stage);
            if (Directory.EnumerateFileSystemEntries(stage).Any()) throw new InvalidDataException("RELEASE_STAGE_NOT_EMPTY");
        }
        using var input = ZipFile.OpenRead(file);
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long size = 0;
        foreach (var entry in input.Entries)
        {
            // Unix symlink entries are rejected even though extraction writes regular files.
            if (!SafeName(entry.FullName) || !names.Add(entry.FullName) || ((entry.ExternalAttributes >> 16) & 0xf000) == 0xa000
                || entry.Length > MaxPayload - size || names.Count > 4098)
                throw new InvalidDataException("RELEASE_ARCHIVE_ENTRY_INVALID");
            size += entry.Length;
        }
        using var metadata = (input.GetEntry(Index) ?? throw new InvalidDataException("RELEASE_MANIFEST_MISSING")).Open();
        using var signature = (input.GetEntry(Signature) ?? throw new InvalidDataException("RELEASE_SIGNATURE_MISSING")).Open();
        var package = Identify(metadata, signature, publisher);
        if (!names.SetEquals(package.Files.Keys.Append(Index).Append(Signature)))
            throw new InvalidDataException("RELEASE_ARCHIVE_COVERAGE_MISMATCH");

        foreach (var entry in input.Entries)
        {
            if (!package.Files.TryGetValue(entry.FullName, out var expected) && stage == null) continue;
            if (stage == null)
            {
                if (ReadMember(entry, null) != expected) throw new InvalidDataException("RELEASE_FILE_HASH_MISMATCH");
                continue;
            }
            string output = Path.Combine(stage, entry.FullName.Replace('/', Path.DirectorySeparatorChar));
            CheckPath(output);
            Directory.CreateDirectory(Path.GetDirectoryName(output)!);
            using var destination = new FileStream(output, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            var actual = ReadMember(entry, destination);
            if (expected != null && actual != expected) throw new InvalidDataException("RELEASE_FILE_HASH_MISMATCH");
        }
        if (stage != null)
        {
            if (ReadInstalled(stage, publisher).Id != package.Id) throw new InvalidDataException("RELEASE_METADATA_CHANGED");
            package.VerifyInstalled(stage);
        }
        return package;
    }
}
