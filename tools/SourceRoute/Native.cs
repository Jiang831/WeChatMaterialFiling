//.cs
#nullable enable annotations
using System;
using System.IO;
using System.Net.Http;
using System.Linq;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Threading;
using System.Security.Cryptography;
__PYTHON_RUNTIME__

public static class Wmf20Route
{
__INSTALL__
 internal const string SourceId="__MANIFEST__";
 internal static string ClickCommand(string file){
    if(!File.Exists(file))return "collect";
    try{
        using var doc=JsonDocument.Parse(File.ReadAllText(file));
        if(!doc.RootElement.TryGetProperty("Click",out var click))return "collect";
        var name=click.GetString();
        return name is "collect" or "home" or "open" or "environment" or "update"?name:"home";
    }catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException){return "home";}
 }
 internal static string Command(string value) {
    var command=(value??"").Trim();
    if(command=="") return ClickCommand(Path.Combine(Settings,"collection-scope.json"));
    if(command=="home")return command;
    if(command=="preferences")return command;
    if(Array.IndexOf(new[]{"collect","environment","update","open","groups"},command)<0)
        throw new InvalidOperationException("未知入口，未启动。");
    return command;
 }
 static bool Confirm(string prompt) => RouteNotice(prompt,true);
 static bool RouteNotice(string message,bool question) => Dialog(()=>{
    var panel=new System.Windows.Controls.StackPanel{Margin=new System.Windows.Thickness(20)};
    var window=new System.Windows.Window{Title="微信素材整理",Width=480,SizeToContent=System.Windows.SizeToContent.Height,
        WindowStartupLocation=System.Windows.WindowStartupLocation.CenterScreen,ResizeMode=System.Windows.ResizeMode.NoResize,Content=panel};
    var text=new System.Windows.Controls.TextBlock{Text=message,FontSize=14,TextWrapping=System.Windows.TextWrapping.Wrap};
    panel.Children.Add(new System.Windows.Controls.ScrollViewer{Content=text,MaxHeight=Math.Max(80,System.Windows.SystemParameters.WorkArea.Height-190),
        VerticalScrollBarVisibility=System.Windows.Controls.ScrollBarVisibility.Auto});
    var controls=new System.Windows.Controls.StackPanel{Orientation=System.Windows.Controls.Orientation.Horizontal,
        HorizontalAlignment=System.Windows.HorizontalAlignment.Right,Margin=new System.Windows.Thickness(0,18,0,0)};
    if(question){
        var cancel=new System.Windows.Controls.Button{Content="取消",Width=92,Height=36,IsCancel=true,IsDefault=true,
            Margin=new System.Windows.Thickness(0,0,10,0)};
        controls.Children.Add(cancel);
        window.ContentRendered+=(_,__)=>cancel.Focus();
    }
    var accept=new System.Windows.Controls.Button{Content=question?"选择目录修复":"确定",Width=120,Height=36,IsDefault=!question};
    accept.Click+=(_,__)=>window.DialogResult=true;
    controls.Children.Add(accept);panel.Children.Add(controls);
    return window.ShowDialog()==true;
 });

 internal static int Run(string project,string program,params string[] args) {
    var psi=new ProcessStartInfo(program){WorkingDirectory=project,UseShellExecute=false,CreateNoWindow=true,
        RedirectStandardOutput=true,RedirectStandardError=true};
    ConfigureBuild(psi,project);
    foreach(var arg in args) psi.ArgumentList.Add(arg);
    using var proc=Process.Start(psi)??throw new IOException("无法创建检查或编译进程。");
    var output=proc.StandardOutput.ReadToEndAsync();
    var error=proc.StandardError.ReadToEndAsync();
    if(!proc.WaitForExit(600000)) {proc.Kill(true);throw new TimeoutException("编译或环境检查超时。");}
    if(!Task.WaitAll(new Task[]{output,error},5000)) throw new IOException("无法读取环境检查结果。");
    if(proc.ExitCode!=0 && args[args.Length-1]!="check"){
        var log=Path.Combine(project,".r4-product","setup-"+Guid.NewGuid().ToString("N")+".log");
        File.WriteAllText(log,output.Result+Environment.NewLine+error.Result);
        var task=args.Last()=="--install-reviewed"?"微信读取组件安装失败。请检查网络和磁盘空间，重新打开动作可重试。":args.Last()=="install"?"图片依赖安装失败，请检查 PyPI 网络连接。":"程序编译或环境检查失败。";
        throw new IOException(task+" 诊断日志 "+log);
    }
    return proc.ExitCode;
 }
 static Dictionary<string,string> FilesIn(string folder) {
    var files=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
    void Visit(string dir) {
        if((File.GetAttributes(dir)&FileAttributes.ReparsePoint)!=0) throw new InvalidDataException("缓存路径被重定向。");
        foreach(var path in Directory.EnumerateFileSystemEntries(dir)){
            var attr=File.GetAttributes(path);
            if((attr&FileAttributes.ReparsePoint)!=0)throw new InvalidDataException("缓存包含链接。");
            if((attr&FileAttributes.Directory)!=0){Visit(path);continue;}
            var name=Path.GetRelativePath(folder,path);
            if(name=="files.json")continue;
            using var input=File.OpenRead(path);
            files.Add(name,Digest(input));
        }
    }
    Visit(folder);
    if(!files.ContainsKey("WMF.Product.exe") || !files.ContainsKey("WMF.Product.dll"))
        throw new InvalidDataException("未找到完整产品。");
    return files;
 }
 internal static bool NeedRuntime(bool python,Func<string,bool> confirm,
        Func<bool> available,Func<ProcessStartInfo,int> install) {
    if(available())return true;
    string package=python?"Python.Python.3.12":"Microsoft.DotNet.SDK.10";
    string version=python?"3.12.10":"10.0.400";
    string title=python?"Python 3.12.10 x64（当前用户）":".NET SDK 10.0.400 x64（可能需要管理员确认）";
    string website=python?"https://www.python.org/downloads/release/python-31210/":"https://dotnet.microsoft.com/download/dotnet/10.0";
    if(!confirm("未检测到可用的 "+title+"。是否通过 Windows 包管理器联网安装？请在安装窗口核对发布者和许可。取消将停止本次启动。"))return false;
    var path=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "Microsoft","WindowsApps","winget.exe");
    var psi=new ProcessStartInfo(path){UseShellExecute=false,WorkingDirectory=Environment.SystemDirectory};
    foreach(string arg in new[]{"install","--source","winget","--id",package,"--exact","--version",version,
        "--architecture","x64","--no-upgrade","--interactive"})psi.ArgumentList.Add(arg);
    if(python){psi.ArgumentList.Add("--scope");psi.ArgumentList.Add("user");}
    if(install(psi)!=0 || !available())
        throw new IOException("未能确认安装成功，请检查安装窗口或从官网安装 "+title+"，然后重试。\n"+website);
    return true;
 }
 static int InteractiveInstall(ProcessStartInfo psi) {
    if(!File.Exists(psi.FileName))return -1;
    using var process=Process.Start(psi);
    if(process==null)return -1;
    if(!process.WaitForExit(900000))throw new TimeoutException("安装尚未确认，请查看安装窗口，不要重复安装。");
    return process.ExitCode;
 }
 static bool SdkReady(string sdk,string project) {
    if(!File.Exists(sdk))return false;
    var psi=new ProcessStartInfo(sdk,"--version"){UseShellExecute=false,WorkingDirectory=project,
        CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true};
    using var process=Process.Start(psi)??throw new IOException("无法检查 .NET SDK。");
    var output=process.StandardOutput.ReadToEndAsync();
    var error=process.StandardError.ReadToEndAsync();
    if(!process.WaitForExit(30000) || !Task.WaitAll(new Task[]{output,error},3000))
        throw new TimeoutException("SDK 检查超时，未执行安装。");
    return process.ExitCode==0 && output.Result.Trim().StartsWith("10.",StringComparison.Ordinal);
 }
 internal static string Product(string project,Func<string,bool> confirm,bool approved=false) =>
    Product(project,confirm,approved,null);
 internal static string Product(string project,Func<string,bool> confirm,bool approved,Func<string> obtainPrebuilt) {
    string cache=Path.Combine(project,".r4-product");
    Directory.CreateDirectory(cache);
    if((File.GetAttributes(cache)&FileAttributes.ReparsePoint)!=0)throw new InvalidDataException("缓存目录不能重定向。");
    string folder=Path.Combine(cache,"product");
    if(!Directory.Exists(folder) && PrebuiltZip.Length==64 && PrebuiltIndex.Length==64 && obtainPrebuilt!=null){
        try{
            var prebuilt=obtainPrebuilt();
            if(prebuilt!=null)return InstallPrebuilt(project,prebuilt);
        }catch(IOException ex){
            if(!confirm("预编译程序包暂未能下载（"+ex.Message+"）。\n是否改用本机 .NET 10 SDK 从已校验的源码自行编译？取消将停止本次启动。"))
                return null;
            approved=true;
        }
    }
    using var gate=new FileStream(Path.Combine(cache,"build.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
    if(!Directory.Exists(folder)){
        if(!approved && !confirm("首次使用需本机编译，可能访问 NuGet。请确认已有 .NET 10 SDK。继续吗？"))return null;
        var stage=Path.Combine(cache,"build-"+Guid.NewGuid().ToString("N"));
        var sdk=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"dotnet","dotnet.exe");
        if(!NeedRuntime(false,confirm,()=>SdkReady(sdk,project),InteractiveInstall))return null;
        // Absolute paths containing apostrophes break the SDK PublishDir item transform.
        var publishDir = "../../.r4-product/" + Path.GetFileName(stage) + "/";
        Run(project,sdk,"publish","src/ProductUI/WMF.Product.csproj","-c","Release","-r","win-x64","--self-contained","true","-p:PublishDir="+publishDir);
        var files=FilesIn(stage);
        File.WriteAllText(Path.Combine(stage,"files.json"),JsonSerializer.Serialize(files));
        Directory.Move(stage,folder);
    }
    var actual=FilesIn(folder);
    var expected=JsonSerializer.Deserialize<Dictionary<string,string>>(File.ReadAllBytes(Path.Combine(folder,"files.json")));
    if(expected==null || actual.Count!=expected.Count || actual.Any(p=>!expected.TryGetValue(p.Key,out var hash)||hash!=p.Value))
        throw new InvalidDataException("本机构建缓存损坏，请关闭程序并移走该版本的 product 缓存后重试。");
    return Path.Combine(folder,"WMF.Product.exe");
 }
 internal static string Python(string project,Func<string,bool> confirm,bool approved=false){
    string python=null;
    bool Ready(){
        var result=Task.Run(()=>PythonRuntime.Inspect(null)).GetAwaiter().GetResult();
        if(result.Status=="READY" && result.Path!=null){python=result.Path;return true;}
        if(result.Status!="PYTHON_MISSING" || result.Attempts.Any(x=>x.Status=="EXECUTION_BLOCKED_BY_POLICY"))
            throw new IOException("本机 Python 不可用，请检查版本、权限与设备策略，未安装其他解释器。");
        return false;
    }
    if(!NeedRuntime(true,confirm,Ready,InteractiveInstall))return null;
    var script=Path.Combine(project,"src","product_dependencies.py");
    if(Run(project,python,"-B","-X","utf8",script,"check")!=0){
        if(!approved && !confirm("缺少 Pillow。是否从 PyPI 安装锁定版本到当前版本私有目录？"))return null;
        Run(project,python,"-B","-X","utf8",script,"install");
    }
    return python;
 }
 // Only suppress the introductory dialog. Rule authorization stays in the product.
 internal static bool PriorCollect(string settings,string home){
    try{
        foreach(var saved in new DirectoryInfo(settings).EnumerateFiles("location-*.txt")
                    .OrderByDescending(x=>x.LastWriteTimeUtc).Take(8)){
            try{
                var zip=Path.GetFileNameWithoutExtension(saved.Name).Substring(9);
                if(zip.Length!=64 || !zip.All(Uri.IsHexDigit) || saved.Length>4096 ||
                   saved.Attributes.HasFlag(FileAttributes.ReparsePoint) ||
                   !string.Equals(ReadHome(saved.FullName),home,StringComparison.OrdinalIgnoreCase))continue;
                var dir=new DirectoryInfo(home);
                foreach(var part in new[]{"versions",zip,".r4-product","launches"}){
                    dir=new DirectoryInfo(Path.Combine(dir.FullName,part));
                    if(!dir.Exists || dir.Attributes.HasFlag(FileAttributes.ReparsePoint)){dir=null;break;}
                }
                if(dir==null)continue;
                // A prior installation can acknowledge only the introduction.
                // Validate its manifest locally; live launch receipts still require SourceId.
                var manifest=new FileInfo(Path.Combine(home,"versions",zip,"DEV4.source-manifest.json"));
                string prior=SourceId;
                if(manifest.Exists){
                    if(manifest.Attributes.HasFlag(FileAttributes.ReparsePoint)||manifest.Length>1048576)continue;
                    using var stream=manifest.OpenRead();
                    prior=Digest(stream).ToUpperInvariant();
                    if(prior!=SourceId && prior!="045655C2BD49ABFEA72843C82D81B689121D45E17D497521A49C003B2665D162")continue;
                }
                foreach(var file in dir.EnumerateFiles("*.json").OrderByDescending(x=>x.LastWriteTimeUtc).Take(16)){
                    var id=Path.GetFileNameWithoutExtension(file.Name);
                    if(!Guid.TryParseExact(id,"N",out _) || file.Length>16384 ||
                       file.Attributes.HasFlag(FileAttributes.ReparsePoint))continue;
                    try{
                        Receipt(File.ReadAllText(file.FullName),id,"collect",zip,prior);
                        return true;
                    }catch(Exception e) when(e is IOException || e is InvalidDataException || e is JsonException ||
                                             e is KeyNotFoundException || e is InvalidOperationException){}
                }
            }catch(Exception e) when(e is IOException || e is InvalidDataException || e is UnauthorizedAccessException || e is ArgumentException){}
        }
    }catch(Exception e) when(e is IOException || e is UnauthorizedAccessException){}
    return false;
 }
 internal static void Receipt(string json,string id,string cmd,string release=SourceZip,string source=SourceId){
    using var doc=JsonDocument.Parse(json);
    var r=doc.RootElement;
    if(r.EnumerateObject().Count()!=5 || r.GetProperty("id").GetString()!=id ||
        r.GetProperty("command").GetString()!=cmd ||
        r.GetProperty("version").GetString()!="S4-R4-D-DEV4-R4-E4-D:"+source+":release:"+release)
        throw new InvalidDataException("版本或接管回执不符，请核对当前窗口。");
    var status=r.GetProperty("status").GetString();
    if(status!="ready" && status!="accepted")throw new IOException("入口接管失败。"+r.GetProperty("message").GetString());
 }
 public static void Exec(Quicker.Public.IStepContext c){
    c.SetVarValue("wm_launcher_ok",false);
    c.SetVarValue("wm_launcher_error","");
    c.SetVarValue("wm_launcher_cancelled",false);
    try{
        string cmd=Command(Convert.ToString(c.GetVarValue("wm_entry")));
        string project=null,exe=null,python=null;
        string selected=ReadHome(LocationFile);
        bool fresh=!Directory.Exists(Path.Combine(selected,"versions",SourceZip));
        bool NeedsSetup(string home){
            string state=Path.Combine(home,"state");
            const string legacy=@"C:\Jzh.software\WMF-2.0";
            if(string.Equals(home,Home,StringComparison.OrdinalIgnoreCase) && !Directory.Exists(state)
                && !File.Exists(state) && File.Exists(Path.Combine(legacy,".wmf-project.json")))state=legacy;
            return !File.Exists(Path.Combine(state,"runtime","integration","selection.json"));
        }
        bool setup=NeedsSetup(selected);
        bool hasPrebuilt=PrebuiltZip.Length==64 && PrebuiltIndex.Length==64;
        string summary=(hasPrebuilt
            ?"首次使用会自动下载并核验程序文件与微信读取组件（免装 .NET SDK），通常需要 1–3 分钟，之后启动秒开。\n\n"
            :"首次使用会自动获取源码并准备运行环境，通常需要 2–5 分钟，之后启动秒开。\n\n")+
            (cmd=="collect"?"准备完成后，如尚未配置群聊会引导你选择微信账号、群聊和素材目录；已有授权规则时将按规则收集。":"准备完成后将直接打开所选功能。");
        string details=(hasPrebuilt
            ?"• 优先复用本机配套包，否则从 GitHub Release 下载源码包与预编译桌面包，全部核验 SHA-256 与逐文件索引。\n• 若预编译包不可用，可按确认回落至本机 .NET 10 SDK 源码编译。\n"
            :"• 优先复用本机配套 ZIP，否则从 GitHub 下载源码包，校验 SHA-256 后使用 .NET 10 SDK 本机编译（可能访问 NuGet）。\n")+
            "• 使用 Python 3.12 获取已锁定的图像处理和微信读取依赖并安装至独立目录；已有群聊规则与历史记录保持不变。\n• 请保持系统安全防护开启。";
        bool approved=fresh||setup;
        if(approved){
            selected=ChooseHome(selected,summary,details);
            if(selected==null){c.SetVarValue("wm_launcher_cancelled",true);return;}
            setup=NeedsSetup(selected);
        }
        int totalSteps=setup?4:3;
        bool Prepare(Action<string> progress){
            progress($"步骤 1 / {totalSteps} · 正在获取并核验正式版源码…");
            project=EnsureSource(_=>selected,Obtain);
            if(project==null)return false;
            progress($"步骤 2 / {totalSteps} · "+(hasPrebuilt?"正在准备预编译桌面程序（核验哈希，免装 .NET SDK）…":"正在本机编译桌面程序，首次可能需要 2–5 分钟…"));
            exe=Product(project,Confirm,approved,hasPrebuilt?()=>ObtainPrebuilt(selected,Path.Combine(Home,"WMF-product-win-x64.zip")):null);
            if(exe==null)return false;
            progress($"步骤 3 / {totalSteps} · 正在检查 Python 3.12 与图像处理依赖…");
            python=Python(project,Confirm,approved);
            if(python==null)return false;
            if(setup){
                progress($"步骤 4 / {totalSteps} · 正在联网准备微信读取组件（首次约需 1–3 分钟）…");
                Run(project,python,"-B","-X","utf8",Path.Combine(project,"src","online_install.py"),"--install-reviewed");
            }
            return true;
        }
        bool ready;
        try{ready=approved?Preparing<bool>(Prepare):Prepare(_=>{});}
        catch(Exception fault) when(fault is InvalidDataException || fault is FileNotFoundException ||
                                       fault is DirectoryNotFoundException || fault is JsonException){
            if(fresh||!Directory.Exists(Path.Combine(selected,"versions",SourceZip)))throw;
            if(!Confirm("当前版本校验失败。\n"+fault.Message+"\n保留原目录并另选空目录修复？\n"+summary)){
                c.SetVarValue("wm_launcher_cancelled",true);return;
            }
            project=RecoverAt(selected,()=>Dialog(PickHome),Obtain);
            if(project==null){c.SetVarValue("wm_launcher_cancelled",true);return;}
            approved=true;
            string recoveredHome=Directory.GetParent(project).Parent.FullName;
            exe=Product(project,Confirm,true,hasPrebuilt?()=>ObtainPrebuilt(recoveredHome,Path.Combine(selected,"WMF-product-win-x64.zip")):null);
            python=exe==null?null:Python(project,Confirm,true);
            ready=python!=null;
            if(ready&&NeedsSetup(recoveredHome))Run(project,python,"-B","-X","utf8",Path.Combine(project,"src","online_install.py"),"--install-reviewed");
        }
        if(!ready){c.SetVarValue("wm_launcher_cancelled",true);return;}
        var id=Guid.NewGuid().ToString("N");
        var receipts=Directory.CreateDirectory(Path.Combine(project,".r4-product","launches"));
        string receipt=Path.Combine(receipts.FullName,id+".json");
        var psi=new ProcessStartInfo(exe){UseShellExecute=false,WorkingDirectory=project};
        psi.EnvironmentVariables["WMF_RESOLVED_PYTHON_EXE"]=python;
        psi.EnvironmentVariables["WMF_RELEASE_ID"]=SourceZip;
        psi.ArgumentList.Add(cmd);
        psi.ArgumentList.Add(id);
        using var process=Process.Start(psi)??throw new IOException("无法启动程序。");
        var timer=Stopwatch.StartNew();
        while(!File.Exists(receipt)){
            if(timer.Elapsed.TotalSeconds>90 || (process.HasExited && !File.Exists(receipt)))
                throw new IOException("未确认接管，请先查看任务窗口，避免重复收集。");
            System.Threading.Thread.Sleep(80);
        }
        Receipt(File.ReadAllText(receipt),id,cmd);
        c.SetVarValue("wm_launcher_ok",true);
        try {SaveReadyHome(LocationFile,project);}
        catch(Exception ex) when(ex is IOException || ex is UnauthorizedAccessException || ex is InvalidDataException){
            RouteNotice("程序已接管，但无法记住安装目录。请先查看任务窗口，避免重复收集。",false);
            return;
        }
    }catch(Exception ex){c.SetVarValue("wm_launcher_error",ex.Message);}
 }
}
