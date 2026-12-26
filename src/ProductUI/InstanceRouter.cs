using System.IO.Pipes;
using System.Text;
using System.Text.Json;
using System.Security.Principal;
using System.Security.Cryptography;

internal sealed class InstanceRouter : IDisposable
{
    internal static readonly string[] Commands={"home","collect","environment","update","open","groups","preferences"};
    internal const string VersionPrefix="S4-R4-D-DEV4-R4-E4-D:";
    internal static readonly string Key="WMF.2.0.R4."+Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(WindowsIdentity.GetCurrent().User!.Value)))[..24];
    readonly CancellationTokenSource stop=new();
    readonly Dictionary<Guid,string> seen=new();
    readonly Queue<Guid> order=new();
    readonly Func<string,bool> dispatch;
    readonly string version;
    public InstanceRouter(string version,Func<string,bool> dispatch){this.version=version;this.dispatch=dispatch;_ = Listen();}
    static async Task<byte[]> ReadFrame(Stream s,CancellationToken ct){var size=new byte[4];await s.ReadExactlyAsync(size,ct);int n=BitConverter.ToInt32(size);if(n<1||n>262144)throw new InvalidDataException();var bytes=new byte[n];await s.ReadExactlyAsync(bytes,ct);return bytes;}
    static async Task WriteFrame(Stream s,object o,CancellationToken ct){var b=JsonSerializer.SerializeToUtf8Bytes(o);await s.WriteAsync(BitConverter.GetBytes(b.Length),ct);await s.WriteAsync(b,ct);await s.FlushAsync(ct);}
    async Task Listen(){while(!stop.IsCancellationRequested){try{
        using var pipe=new NamedPipeServerStream(Key,PipeDirection.InOut,1,PipeTransmissionMode.Byte,PipeOptions.Asynchronous|PipeOptions.CurrentUserOnly);
        await pipe.WaitForConnectionAsync(stop.Token).ConfigureAwait(false);
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(stop.Token);timeout.CancelAfter(3000);var ct=timeout.Token;
        using var doc=JsonDocument.Parse(await ReadFrame(pipe,ct).ConfigureAwait(false));var r=doc.RootElement;
        if(r.ValueKind!=JsonValueKind.Object||r.EnumerateObject().Count()!=6||!r.TryGetProperty("product_version",out var requestedVersion)||r.GetProperty("schema_version").GetString()!="wmf.product.v1"||r.GetProperty("type").GetString()!="request"||!r.GetProperty("request_id").TryGetGuid(out var id)||r.GetProperty("payload").ValueKind!=JsonValueKind.Object||r.GetProperty("payload").EnumerateObject().Any())continue;
        string cmd=r.GetProperty("command").GetString()??"";bool ok=false;
        if(requestedVersion.GetString()==version && Commands.Contains(cmd)){
            if(seen.TryGetValue(id,out var old))ok=old==cmd;
            else if(dispatch(cmd)){ok=true;seen[id]=cmd;order.Enqueue(id);if(order.Count>1024)seen.Remove(order.Dequeue());}
        }
        await WriteFrame(pipe,new {schema_version="wmf.product.v1",type="response",product_version=version,request_id=id,status=ok?"accepted":"error",reason=ok?"COMMAND_ACCEPTED":"COMMAND_REJECTED",data=new {}},ct).ConfigureAwait(false);
    }catch(OperationCanceledException){}catch(Exception){} }}
    public static bool Forward(string cmd,Guid id,string version){var until=DateTime.UtcNow.AddSeconds(3);do{try{
        using var pipe=new NamedPipeClientStream(".",Key,PipeDirection.InOut,PipeOptions.Asynchronous|PipeOptions.CurrentUserOnly);
        using var timeout=new CancellationTokenSource(700);var ct=timeout.Token;
        pipe.ConnectAsync(ct).GetAwaiter().GetResult();WriteFrame(pipe,new {schema_version="wmf.product.v1",type="request",product_version=version,request_id=id,command=cmd,payload=new {}},ct).GetAwaiter().GetResult();
        using var doc=JsonDocument.Parse(ReadFrame(pipe,ct).GetAwaiter().GetResult());return doc.RootElement.TryGetProperty("product_version",out var actualVersion)&&actualVersion.GetString()==version&&doc.RootElement.GetProperty("request_id").GetGuid()==id&&doc.RootElement.GetProperty("status").GetString()=="accepted";
    }catch(Exception){Thread.Sleep(150);}}while(DateTime.UtcNow<until);return false;}
    public void Dispose(){stop.Cancel();}
}
