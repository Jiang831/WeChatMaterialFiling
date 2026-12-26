using System.Text.Json;

internal static class EnvironmentReceipt
{
    internal static (string Status, string? Path) Read(string file)
    {
        try
        {
            using var stream = File.OpenRead(file);
            if (stream.Length > 262144) return ("RECEIPT_TOO_LARGE", null);
            using var document = JsonDocument.Parse(stream);
            var receipt = document.RootElement;
            var status = Text(receipt, "status");
            if (Text(receipt, "protocol") != "qem.environment.v1") return ("INVALID_INSPECT_RECEIPT", null);
            if (status is "CANCELLED" or "INVALID_REQUEST" or "ERROR" or "TIMEOUT") return (status, null);
            if (status is not ("SUCCESS" or "PARTIAL" or "READY" or "NEEDS_CHANGES") || Text(receipt, "operation") != "inspect")
                return ("INVALID_INSPECT_RECEIPT", null);
            if (!receipt.TryGetProperty("targets", out var targets) || targets.ValueKind != JsonValueKind.Array)
                return ("MISSING_TARGETS", null);

            var python = targets.EnumerateArray().Where(target => Text(target, "id") == "python").ToArray();
            if (python.Length != 1) return (python.Length == 0 ? "PYTHON_TARGET_MISSING" : "PYTHON_TARGET_REPEATED", null);
            if (!python[0].TryGetProperty("runtime", out var runtime) || runtime.ValueKind != JsonValueKind.Object)
                return (IsTrue(python[0], "ready") ? "PYTHON_PATH_NOT_RETURNED" : "PYTHON_TARGET_NOT_READY", null);
            // WMF validates its own package requirements. Optional packages in the
            // provider's request may be missing even when the interpreter is ready.
            if (!IsTrue(runtime, "ready")) return ("PYTHON_RUNTIME_NOT_READY", null);
            var path = Text(runtime, "managedExecutable");
            return string.IsNullOrWhiteSpace(path) ? ("PYTHON_PATH_NOT_RETURNED", null) : ("PYTHON_PATH_RETURNED", path);
        }
        catch (UnauthorizedAccessException) { return ("RECEIPT_ACCESS_DENIED", null); }
        catch (IOException) { return ("RECEIPT_UNAVAILABLE", null); }
        catch (JsonException) { return ("INVALID_INSPECT_RECEIPT", null); }
    }

    static string? Text(JsonElement element, string property) =>
        element.ValueKind == JsonValueKind.Object && element.TryGetProperty(property, out var value)
            && value.ValueKind == JsonValueKind.String ? value.GetString() : null;

    static bool IsTrue(JsonElement element, string property) =>
        element.TryGetProperty(property, out var value) && value.ValueKind == JsonValueKind.True;
}
