using System;
using System.IO;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
var root=Path.GetFullPath(args[0]);
var zip=args[1];
foreach(var entry in new string[]{null,""," ","collect"," collect "})
    if(!Wmf20Preflight.SilentEntry(entry))throw new Exception("unexpected collection toast");
foreach(var entry in new[]{"environment","update","open","groups","unknown"})
    if(Wmf20Preflight.SilentEntry(entry))throw new Exception("unexpected notification suppression");
Console.WriteLine("PASS quiet entry and right-click feedback");
if(args.Length==3 && args[2]=="test-intro"){
    if(!Wmf20Route.PriorCollect(Wmf20Route.Settings,Wmf20Route.Home))throw new Exception("no prior collect");
    Console.WriteLine("PASS prior collect (read only)");
    return;
}
{
    var temp=Path.Combine(Path.GetTempPath(),Guid.NewGuid().ToString("N"));
    var introHome=Path.Combine(temp,"WeChatMaterialFiling");
    var release=new string('b',64);
    var dir=Directory.CreateDirectory(Path.Combine(introHome,"versions",release,".r4-product","launches"));
    try{
        var id=Guid.NewGuid().ToString("N");
        var path=Path.Combine(dir.FullName,id+".json");
        var valid=System.Text.Json.JsonSerializer.Serialize(new{id,command="collect",status="ready",message="",version="S4-R4-D-DEV4-R4-E4-D:"+Wmf20Route.SourceId+":release:"+release});
        File.WriteAllText(path,valid);
        if(Wmf20Route.PriorCollect(temp,introHome))throw new Exception("missing location");
        File.WriteAllText(Path.Combine(temp,"location-"+release+".txt"),introHome);
        foreach(var bad in new[]{"{",valid.Replace(id,"wrong"),valid.Replace("collect","open"),valid.Replace("ready","error"),valid.Replace(release,"wrong"),valid.Replace(Wmf20Route.SourceId,"wrong")}){
            File.WriteAllText(path,bad);
            if(Wmf20Route.PriorCollect(temp,introHome))throw new Exception("invalid intro receipt");
        }
        File.WriteAllText(path,valid);
        if(!Wmf20Route.PriorCollect(temp,introHome))throw new Exception("repeat intro");
    }finally{Directory.Delete(temp,true);}
}
Console.WriteLine("PASS introduction receipt checks");
foreach(var python in new[]{false,true}){
    bool ready=false;
    int calls=0;
    int Install(System.Diagnostics.ProcessStartInfo p) {
        calls++;
        var flags=p.ArgumentList;
        if(!flags.Contains(python?"Python.Python.3.12":"Microsoft.DotNet.SDK.10") ||
           !flags.Contains(python?"3.12.10":"10.0.400") || flags.Contains("--scope")!=python ||
           !flags.Contains("--interactive") || !flags.Contains("--no-upgrade"))
            throw new Exception("unexpected installer");
        ready=true;
        return 0;
    }
    if(Wmf20Route.NeedRuntime(python,_=>false,()=>false,Install)||calls!=0)throw new Exception("cancel");
    if(!Wmf20Route.NeedRuntime(python,_=>true,()=>ready,Install)||calls!=1)throw new Exception("install");
    if(!Wmf20Route.NeedRuntime(python,_=>throw new Exception("prompt"),()=>ready,Install)||calls!=1)throw new Exception("reuse");
    foreach(int code in new[]{0,1}){
        try {Wmf20Route.NeedRuntime(python,_=>true,()=>false,_=>code);}
        catch(IOException){continue;}
        throw new Exception("failed recheck");
    }
}
Console.WriteLine("PASS prerequisite planning and recheck (mock installer)");
if (Wmf20Route.Home != @"C:\Jzh.software\WeChatMaterialFiling" ||
    Wmf20Route.Versions != Wmf20Preflight.Versions)
    throw new Exception("default path mismatch");
var clickFile=Path.GetTempFileName();
try{
    foreach(var click in new[]{"home","collect","environment","open","update","invalid"}){
        File.WriteAllText(clickFile,System.Text.Json.JsonSerializer.Serialize(new {Click=click}));
        if(Wmf20Route.ClickCommand(clickFile)!=(click=="invalid"?"home":click))throw new Exception("click");
    }
    File.WriteAllText(clickFile,"{}");
    if(Wmf20Route.ClickCommand(clickFile)!="collect")throw new Exception("legacy");
    File.WriteAllText(clickFile,"{");
    if(Wmf20Route.ClickCommand(clickFile)!="home")throw new Exception("invalid");
}finally{File.Delete(clickFile);}
foreach(var command in new[]{"collect","environment","update","open","groups","home","preferences"}) {
    if(Wmf20Route.Command(command)!=command)throw new Exception("command");
    var ok=System.Text.Json.JsonSerializer.Serialize(new{id="probe",command,status="accepted",message="",version="S4-R4-D-DEV4-R4-E4-D:"+Wmf20Route.SourceId+":release:"+Wmf20Route.SourceZip});
    Wmf20Route.Receipt(ok,"probe",command);
    Wmf20Route.Receipt(ok.Replace("accepted","ready"),"probe",command);
    foreach(var bad in new[]{ok.Replace("probe","other"),ok.Replace(command,"wrong-command"),ok.Replace(Wmf20Route.SourceId,"stale-build"),ok.Replace(Wmf20Route.SourceZip,"other"),ok.Replace("accepted","error")}) {
        try{Wmf20Route.Receipt(bad,"probe",command);}
        catch(Exception e) when(e is IOException || e is InvalidDataException){continue;}
        throw new Exception("bad receipt accepted");
    }
}
if(args.Length==4 && args[2]=="publish") {
    var source=Wmf20Route.Install(root,zip);
    if(Wmf20Route.Product(source,_=>false)!=null)throw new Exception("cancel");
    var executable=Wmf20Route.Product(source,_=>true);
    if(Wmf20Route.Product(source,_=>throw new Exception("rebuild"))!=executable)throw new Exception("reuse");
    if(Wmf20Route.Python(source,_=>false)!=null)throw new Exception("expected clean dependencies");
    string built=Path.GetDirectoryName(executable);
    foreach(string path in Directory.GetFiles(built,"*",SearchOption.AllDirectories)){
        var relative=Path.GetRelativePath(built,path);
        if(relative=="files.json")continue;
        var target=Path.Combine(args[3],relative);
        Directory.CreateDirectory(Path.GetDirectoryName(target));
        File.Copy(path,target);
    }
    Console.WriteLine("PASS compile, reuse, Python detection, dependency cancellation, receipt validation");
    return;
}
if(args.Length==3 && args[2]=="test-cache") {
    var source=Wmf20Route.Install(root,zip);
    var exe=Wmf20Route.Product(source,_=>throw new Exception("unexpected compile"));
    var extra=Path.Combine(Path.GetDirectoryName(exe),Guid.NewGuid().ToString("N")+".txt");
    File.WriteAllText(extra,"unexpected");
    try {
        Wmf20Route.Product(source,_=>throw new Exception("unexpected repair"));
        throw new Exception("unexpected file accepted");
    } catch(InvalidDataException) { Console.WriteLine("PASS unexpected cache file rejected"); }
    finally { File.Delete(extra); }
    Wmf20Route.Product(source,_=>throw new Exception("unexpected compile"));
    return;
}
if(args.Length==4 && args[2]=="test-prebuilt") {
    string prebuiltZip=args[3];
    var source=Wmf20Route.Install(root,zip);
    string wrongPre=Path.Combine(root,"wrong-prebuilt.zip");
    File.WriteAllText(wrongPre,"not-a-valid-prebuilt");
    try { Wmf20Route.InstallPrebuilt(source,wrongPre); throw new Exception("wrong prebuilt accepted"); }
    catch(InvalidDataException) {}
    var exe=Wmf20Route.Product(source,_=>throw new Exception("unexpected compile prompt"),true,()=>prebuiltZip);
    if(!File.Exists(exe))throw new Exception("prebuilt exe missing");
    if(Wmf20Route.Product(source,_=>throw new Exception("unexpected rebuild"),true,()=>throw new Exception("unexpected redownload"))!=exe)
        throw new Exception("prebuilt reuse failed");
    string tampered=Path.Combine(Path.GetDirectoryName(exe),"extra-tamper.txt");
    File.WriteAllText(tampered,"bad");
    try {
        Wmf20Route.Product(source,_=>throw new Exception("unexpected compile"),true,()=>prebuiltZip);
        throw new Exception("tampered prebuilt cache accepted");
    } catch(InvalidDataException) {}
    finally { File.Delete(tampered); }
    Console.WriteLine("PASS prebuilt verification, skip SDK compile, reuse and tamper rejection");
    return;
}
if(args.Length==3 && args[2]=="test-dependencies") {
    var source=Wmf20Route.Install(root,zip);
    if(Wmf20Route.Python(source,_=>true)==null)throw new Exception("install failed");
    if(Wmf20Route.Python(source,_=>throw new Exception("unexpected repeat prompt"))==null)throw new Exception("reuse failed");
    Console.WriteLine("PASS private dependency installation and reuse");
    return;
}
if(args.Length==3) {
    var installed=Wmf20Route.Install(root,zip);
    Console.WriteLine(installed);
    return;
}
Directory.CreateDirectory(root);
Wmf20Route.Dialog(()=>{
    var window=Wmf20Route.GuideWindow();
    var panel=(System.Windows.Controls.StackPanel)window.Content;
    var title=(System.Windows.Controls.TextBlock)panel.Children[0];
    var row=(System.Windows.Controls.StackPanel)panel.Children[2];
    foreach(int index in new[]{1,0,1,1}){
        var button=(System.Windows.Controls.Button)row.Children[index];
        if(!button.IsEnabled)throw new Exception("disabled guide navigation");
        button.RaiseEvent(new System.Windows.RoutedEventArgs(System.Windows.Controls.Button.ClickEvent));
    }
    if(!title.Text.StartsWith("3 / 3"))throw new Exception("guide navigation");
    window.Close();
    return true;
});
Console.WriteLine("PASS first-run WPF controls, next/back (not shown)");
string old=Path.Combine(root,"previous");
Directory.CreateDirectory(old);
File.WriteAllText(Path.Combine(old,"old.txt"),"old");
string wrong=Path.Combine(root,"wrong.zip");
File.WriteAllText(wrong,"wrong");
void MustReject(string package)
{
    try { Wmf20Route.Install(root,package); }
    catch(InvalidDataException) {return;}
    throw new Exception("wrong source accepted");
}
MustReject(wrong);
string project=Wmf20Route.Install(root,zip);
if(Wmf20Route.Install(root,"missing.zip")!=project) throw new Exception("reuse");
string restore=project+".hold";
Directory.Move(project,restore);
Directory.Move(restore,project);
Wmf20Route.VerifyTree(project);
string probe=Path.Combine(project,"README.md");
var bytes=File.ReadAllBytes(probe);
File.AppendAllText(probe,"changed");
MustReject(zip);
File.WriteAllBytes(probe,bytes);
Wmf20Route.VerifyTree(project);
if(File.ReadAllText(Path.Combine(old,"old.txt"))!="old") throw new Exception("previous");
Console.WriteLine("PASS source extraction, wrong ZIP, offline reuse, modified file rejection, previous sentinel, move and restore");
string testRoot=Path.Combine(root,"引导 测试");
Directory.CreateDirectory(testRoot);
string home=Path.Combine(testRoot,"WeChatMaterialFiling");
string pref=Path.Combine(testRoot,"location.txt");
Wmf20Route.Remember(pref,home);
if(Wmf20Route.EnsureAt(pref,zip,_=>null,(_,_)=>throw new Exception("download on cancel"))!=null)
    throw new Exception("cancel ignored");
string chosen=Path.Combine(testRoot,"另一个位置","WeChatMaterialFiling");
string chosenProject=Wmf20Route.EnsureAt(pref,zip,_=>chosen,(where,local)=>Wmf20Route.LocalZip(where,local));
if(Wmf20Route.ReadHome(pref)!=home)throw new Exception("location committed before launch");
string oldPref=pref;
pref=Path.Combine(testRoot,"location-next.txt");
if(Wmf20Route.ReadHome(pref)!=home)throw new Exception("legacy location lost");
Wmf20Route.SaveReadyHome(pref,chosenProject);
if(Wmf20Route.ReadHome(oldPref)!=home)throw new Exception("rollback location overwritten");
if(chosenProject!=Path.Combine(chosen,"versions",Wmf20Route.SourceZip) || Wmf20Route.ReadHome(pref)!=chosen)
    throw new Exception("custom location");
if(Wmf20Route.EnsureAt(pref,null,_=>throw new Exception("prompt"),(_,_)=>throw new Exception("network"))!=chosenProject)
    throw new Exception("reuse");
foreach(string bad in new[]{@"\\server\share\WeChatMaterialFiling","relative","C:\\Other"})
{
    try { Wmf20Route.CheckedHome(bad); }
    catch(InvalidDataException){continue;}
    throw new Exception("invalid location");
}
string damaged=Path.Combine(chosenProject,"README.md");
File.WriteAllText(damaged,"preserve");
string newHome=Path.Combine(testRoot,"异地 恢复","WeChatMaterialFiling");
foreach(string bad in new[]{chosen,Path.Combine(chosen,"sub","WeChatMaterialFiling"),home}){
    Directory.CreateDirectory(bad);
    File.WriteAllText(Path.Combine(bad,"keep.txt"),"user");
    try { Wmf20Route.RecoverAt(chosen,()=>bad,(_,_)=>throw new Exception("unexpected download")); }
    catch(InvalidDataException){continue;}
    throw new Exception("unsafe destination");
}
if(Wmf20Route.RecoverAt(chosen,()=>null,(_,_)=>throw new Exception("unexpected download"))!=null ||
   Wmf20Route.RecoverAt(chosen,()=>newHome,(_,_)=>null)!=null || Directory.Exists(newHome))
    throw new Exception("cancel wrote data");
try { Wmf20Route.RecoverAt(chosen,()=>newHome,(_,_)=>wrong); throw new Exception("wrong repair zip"); }
catch(InvalidDataException){}
if(Directory.Exists(newHome))throw new Exception("wrong zip left a partial install");
string repaired=Wmf20Route.RecoverAt(chosen,()=>newHome,(_,_)=>zip);
Wmf20Route.VerifyTree(repaired);
if(File.ReadAllText(damaged)!="preserve" || Wmf20Route.ReadHome(pref)!=chosen ||
   File.ReadAllText(Path.Combine(home,"keep.txt"))!="user")throw new Exception("recovery changed previous state");
Wmf20Route.SaveReadyHome(pref,repaired);
if(Wmf20Route.ReadHome(pref)==chosen || Wmf20Route.ReadHome(oldPref)!=home)throw new Exception("repair preference");
Console.WriteLine("PASS recovery, cancellation, wrong zip, independent empty location, deferred preference");
string downloadFile=Path.Combine(testRoot,"download.zip");
foreach(var mode in new[]{"network","server","stream","denied"}){
    var source=new FakeSource(mode,zip);
    using var client=new HttpClient(source);
    string target=downloadFile+"."+mode;
    try{
        Wmf20Route.Fetch(client,target,CancellationToken.None).GetAwaiter().GetResult();
        if(mode=="denied"||source.Calls!=2||!File.Exists(target))throw new Exception("retry count");
    }catch(IOException e) when(mode=="denied"&&source.Calls==1&&e.Message.Contains("HTTP 403")){}
}
Console.WriteLine("PASS transport, 503 and interrupted read retries, 403 diagnostic");
foreach(var mode in new[]{"wrong","redirect","missing","truncate","ok"}){
    using var client=new HttpClient(new FakeSource(mode,zip));
    try {
        Wmf20Route.Fetch(client,downloadFile,CancellationToken.None).GetAwaiter().GetResult();
        if(mode!="ok")throw new Exception("bad download");
    } catch(Exception ex) when(mode!="ok" && (ex is InvalidDataException || ex is IOException)) {
        if(File.Exists(downloadFile) || Directory.GetFiles(testRoot,"*.part").Length>0)throw new Exception("partial download");
    }
}
if(Wmf20Route.LocalZip(testRoot,downloadFile)!=downloadFile)throw new Exception("download verification");
Console.WriteLine("PASS install chooser, cancellation, offline reuse, HTTPS redirect, 404, wrong digest, interrupted and matching download (simulated)");
sealed class FakeSource(string mode,string zip):HttpMessageHandler {
    int calls;
    public int Calls=>calls;
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken token){
        calls++;
        if(req.Headers.UserAgent.Count==0)throw new Exception("missing agent");
        if(calls==1 && req.RequestUri.AbsoluteUri!=Wmf20Route.DownloadUrl)throw new Exception("URL");
        if(mode=="denied")return Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.Forbidden));
        if(calls==1&&mode=="network")throw new HttpRequestException("temporary");
        if(calls==1&&mode=="server")return Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.ServiceUnavailable));
        if(calls==1&&mode=="stream")return Task.FromResult(new HttpResponseMessage{Content=new StreamContent(new Interrupted(File.ReadAllBytes(zip)))});
        if(calls==1 && (mode=="redirect"||mode=="ok")){
            var redirect=new HttpResponseMessage(System.Net.HttpStatusCode.Redirect);
            redirect.Headers.Location=new Uri(mode=="ok"?"https://release-assets.githubusercontent.com/download":"https://github.com.invalid/download");
            return Task.FromResult(redirect);
        }
        if(mode=="truncate")return Task.FromResult(new HttpResponseMessage{Content=new StreamContent(new Interrupted(File.ReadAllBytes(zip)))});
        return Task.FromResult(new HttpResponseMessage(mode=="missing"?System.Net.HttpStatusCode.NotFound:System.Net.HttpStatusCode.OK){
            Content=new ByteArrayContent(mode=="wrong"?new byte[]{1}:File.ReadAllBytes(zip))});
    }
}
sealed class Interrupted(byte[] data):MemoryStream(data){
    public override ValueTask<int> ReadAsync(Memory<byte> buffer,CancellationToken token=default) =>
        Position==0?base.ReadAsync(buffer.Slice(0,8),token):throw new IOException("interrupted");
}
