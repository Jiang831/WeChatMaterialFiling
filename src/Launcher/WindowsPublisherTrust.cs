using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

internal static class WindowsPublisherTrust
{
    static readonly Guid Authenticode = new("00aac56b-cd44-11d0-8cc2-00c04fc295ee");

    internal static RSA OpenPublisher()
    {
        var pin = typeof(WindowsPublisherTrust).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
            .SingleOrDefault(attribute => attribute.Key == "WMF.Release.PublisherKeySha256")?.Value;
        if (!ReleasePackage.IsHash(pin)) throw new InvalidDataException("RELEASE_PUBLISHER_NOT_CONFIGURED");
        // Require the publisher pin and managed launcher to be inside the same signed PE file.
        if (Assembly.GetExecutingAssembly().Location.Length != 0
            || Environment.ProcessPath is not { } self
            || !string.Equals(Path.GetFileName(self), "WMF.Launcher.exe", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("SIGNED_SINGLE_FILE_LAUNCHER_REQUIRED");
        Verify(self);
        var publicKey = Path.Combine(Path.GetDirectoryName(self)!, "WMF.Release.PublicKey.der");
        ReleasePackage.CheckPath(publicKey);
        if (new FileInfo(publicKey).Length > 8192) throw new InvalidDataException("RELEASE_PUBLIC_KEY_INVALID");
        var key = File.ReadAllBytes(publicKey);
        if (Convert.ToHexStringLower(SHA256.HashData(key)) != pin) throw new InvalidDataException("RELEASE_PUBLIC_KEY_PIN_MISMATCH");
        var rsa = RSA.Create();
        try
        {
            rsa.ImportSubjectPublicKeyInfo(key, out int consumed);
            if (consumed != key.Length) throw new InvalidDataException("RELEASE_PUBLIC_KEY_INVALID");
            return rsa;
        }
        catch { rsa.Dispose(); throw; }
    }

    internal static void Verify(string path)
    {
        var file = new FileInfoData { Size = (uint)Marshal.SizeOf<FileInfoData>(), Path = Marshal.StringToCoTaskMemUni(path) };
        IntPtr buffer = Marshal.AllocHGlobal(Marshal.SizeOf<FileInfoData>());
        try
        {
            Marshal.StructureToPtr(file, buffer, false);
            var trust = new TrustData
            {
                Size = (uint)Marshal.SizeOf<TrustData>(), UIChoice = 2, Revocation = 1, Choice = 1, File = buffer,
                Flags = 0x80 | 0x1000 | 0x2000, // Check the chain except root, local cache only, reject weak digests.
            };
            var action = Authenticode;
            int status = WinVerifyTrust(IntPtr.Zero, ref action, ref trust);
            if (status != 0) throw new InvalidDataException($"RELEASE_AUTHENTICODE_REJECTED_{unchecked((uint)status):X8}");
        }
        finally
        {
            Marshal.FreeCoTaskMem(file.Path);
            Marshal.FreeHGlobal(buffer);
        }
    }

    [DllImport("wintrust.dll", ExactSpelling = true)]
    static extern int WinVerifyTrust(IntPtr window, ref Guid action, ref TrustData trust);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct FileInfoData
    {
        internal uint Size;
        internal IntPtr Path, Handle, KnownSubject;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct TrustData
    {
        internal uint Size;
        internal IntPtr PolicyData, SipData;
        internal uint UIChoice, Revocation, Choice;
        internal IntPtr File;
        internal uint StateAction;
        internal IntPtr StateData, Reference;
        internal uint Flags, UIContext;
        internal IntPtr SignatureSettings;
    }
}
