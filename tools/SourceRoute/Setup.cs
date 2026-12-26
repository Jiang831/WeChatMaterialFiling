 internal const string AppVersion="__VERSION__";
 internal const string DownloadUrl="https://github.com/__REPOSITORY__/releases/download/v__VERSION__/WMF-source.zip";
 internal const string PrebuiltUrl="https://github.com/__REPOSITORY__/releases/download/v__VERSION__/WMF-product-win-x64.zip";
 internal const string PrebuiltZip="__PREBUILT_ZIP__";
 internal const string PrebuiltIndex="__PREBUILT_INDEX__";
 internal static bool Trusted(Uri uri) =>
    uri.IsAbsoluteUri && uri.Scheme=="https" && uri.IsDefaultPort && uri.UserInfo=="" &&
    (uri.Host=="github.com" || uri.Host=="release-assets.githubusercontent.com" || uri.Host=="objects.githubusercontent.com");
 internal static Task Fetch(HttpClient client,string target,CancellationToken cancel) =>
    FetchFrom(client,DownloadUrl,SourceZip,target,"源码包",64L*1024*1024,cancel);
 internal static Task FetchPrebuilt(HttpClient client,string target,CancellationToken cancel) =>
    FetchFrom(client,PrebuiltUrl,PrebuiltZip,target,"预编译程序包",256L*1024*1024,cancel);
 internal static async Task FetchFrom(HttpClient client,string downloadUrl,string expectedSha,string target,string label,long maxBytes,CancellationToken cancel) {
    if(client.DefaultRequestHeaders.UserAgent.Count==0)
        client.DefaultRequestHeaders.UserAgent.ParseAdd("WMF-Installer/"+AppVersion);
    for(int attempt=1;attempt<=3;attempt++){
        cancel.ThrowIfCancellationRequested();
        using var budget=CancellationTokenSource.CreateLinkedTokenSource(cancel);
        budget.CancelAfter(TimeSpan.FromSeconds(maxBytes>64L*1024*1024?120:50));
        string stage="连接 GitHub";
        try{
            await FetchOnce(client,downloadUrl,expectedSha,target,label,maxBytes,budget.Token,s=>stage=s).ConfigureAwait(false);
            return;
        }catch(Exception e) when(e is HttpRequestException || (e is OperationCanceledException && !cancel.IsCancellationRequested)){
            var status=(e as HttpRequestException)?.StatusCode;
            int code=status.HasValue?(int)status.Value:0;
            bool retry=code==0||code==408||code==429||code>=500;
            if(!retry||attempt==3){
                string detail=code!=0?"HTTP "+code:e is OperationCanceledException?"连接超时":e.GetBaseException().GetType().Name;
                throw new IOException(stage+"失败（"+detail+"，共尝试 "+attempt+" 次）。请检查网络或代理后重新运行动作。",e);
            }
            await Task.Delay(1000*attempt,cancel).ConfigureAwait(false);
        }
    }
 }
 internal static async Task FetchOnce(HttpClient client,string downloadUrl,string expectedSha,string target,string label,long maxBytes,CancellationToken cancel,Action<string> progress) {
    Uri uri=new Uri(downloadUrl);
    for(int i=0;i<5;i++){
        if(!Trusted(uri))throw new InvalidDataException("下载地址不属于受信任的 GitHub 域名。");
        progress(i==0?"连接 GitHub 发布页":"连接 GitHub 附件服务器");
        using var request=new HttpRequestMessage(HttpMethod.Get,uri);
        request.Headers.CacheControl=new System.Net.Http.Headers.CacheControlHeaderValue{NoCache=true};
        using var response=await client.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,cancel).ConfigureAwait(false);
        if((int)response.StatusCode>=300 && (int)response.StatusCode<400 && response.Headers.Location!=null){
            uri=new Uri(uri,response.Headers.Location);
            continue;
        }
        if((int)response.StatusCode==404)throw new IOException("GitHub 尚未提供此版本的公开"+label+"。可选择本机配套 ZIP。");
        response.EnsureSuccessStatusCode();
        progress("接收 GitHub "+label);
        if(response.Content.Headers.ContentLength>maxBytes)throw new InvalidDataException(label+"过大。");
        string tmp=target+"."+Guid.NewGuid().ToString("N")+".part";
        using var input=await response.Content.ReadAsStreamAsync(cancel).ConfigureAwait(false);
        using(var output=new FileStream(tmp,FileMode.CreateNew,FileAccess.ReadWrite,FileShare.None)){
            try {
                var buffer=new byte[65536];
                int count;
                while(true){
                    try{count=await input.ReadAsync(buffer.AsMemory(),cancel).ConfigureAwait(false);}
                    catch(IOException e){throw new HttpRequestException("网络读取中断",e);}
                    if(count==0)break;
                    if(output.Length+count>maxBytes)throw new InvalidDataException(label+"过大。");
                    output.Write(buffer,0,count);
                }
                if(response.Content.Headers.ContentLength is long expected && output.Length!=expected)
                    throw new HttpRequestException("下载长度不足");
                output.Position=0;
                if(Digest(output)!=expectedSha)throw new InvalidDataException(label+"下载摘要不匹配，已停止安装。");
            }catch{output.Dispose();File.Delete(tmp);throw;}
        }
        try{cancel.ThrowIfCancellationRequested();File.Move(tmp,target);}
        finally{if(File.Exists(tmp))File.Delete(tmp);}
        return;
    }
    throw new IOException("GitHub 重定向次数过多。");
 }
 internal static string LocalZip(string root,string fallback) {
    foreach(string path in new[]{Path.Combine(root,"WMF-source.zip"),Path.Combine(root,"WMF-"+SourceZip+".zip"),fallback}){
        if(string.IsNullOrWhiteSpace(path)||!File.Exists(path))continue;
        using var f=File.OpenRead(path);
        if(f.Length<=64L*1024*1024 && Digest(f)==SourceZip)return path;
    }
    return null;
 }
 internal static string LocalPrebuiltZip(string root,string fallback) {
    if(PrebuiltZip.Length!=64)return null;
    foreach(string path in new[]{Path.Combine(root,"WMF-product-win-x64.zip"),Path.Combine(root,"WMF-product-"+PrebuiltZip+".zip"),fallback}){
        if(string.IsNullOrWhiteSpace(path)||!File.Exists(path))continue;
        using var f=File.OpenRead(path);
        if(f.Length<=256L*1024*1024 && Digest(f)==PrebuiltZip)return path;
    }
    return null;
 }
 static string ChooseHome(string suggested,string summary,string details=""){
    return Dialog(()=>{
        var panel=new System.Windows.Controls.StackPanel{Margin=new System.Windows.Thickness(24)};
        var window=new System.Windows.Window{Title="微信素材整理 · 首次准备",Width=540,SizeToContent=System.Windows.SizeToContent.Height,
          WindowStartupLocation=System.Windows.WindowStartupLocation.CenterScreen,ResizeMode=System.Windows.ResizeMode.NoResize,Content=panel};
        var title=new System.Windows.Controls.TextBlock{Text="准备微信素材整理 "+AppVersion,FontSize=21,FontWeight=System.Windows.FontWeights.SemiBold};
        var note=new System.Windows.Controls.TextBlock{Text=summary,FontSize=14,LineHeight=22,TextWrapping=System.Windows.TextWrapping.Wrap,Margin=new System.Windows.Thickness(0,14,0,12)};
        var pathLabel=new System.Windows.Controls.TextBlock{Text="程序安装位置（微信素材会另行选择保存文件夹）",FontSize=12,Opacity=0.75,Margin=new System.Windows.Thickness(0,4,0,4)};
        var path=new System.Windows.Controls.TextBlock{Text=suggested,FontSize=13,TextWrapping=System.Windows.TextWrapping.Wrap};
        panel.Children.Add(title);panel.Children.Add(note);
        if(!string.IsNullOrWhiteSpace(details)){
            var detailText=new System.Windows.Controls.TextBlock{Text=details,FontSize=12.5,LineHeight=20,TextWrapping=System.Windows.TextWrapping.Wrap,Margin=new System.Windows.Thickness(4,6,4,4)};
            var expander=new System.Windows.Controls.Expander{Header="查看技术与安全说明",Content=detailText,IsExpanded=false,Margin=new System.Windows.Thickness(0,0,0,10)};
            panel.Children.Add(expander);
        }
        panel.Children.Add(pathLabel);panel.Children.Add(path);
        var controls=new System.Windows.Controls.StackPanel{Orientation=System.Windows.Controls.Orientation.Horizontal,HorizontalAlignment=System.Windows.HorizontalAlignment.Right,Margin=new System.Windows.Thickness(0,18,0,0)};
        var change=new System.Windows.Controls.Button{Content="更改目录",Width=100,Height=34};
        var cancel=new System.Windows.Controls.Button{Content="取消",IsCancel=true,Width=88,Height=34,Margin=new System.Windows.Thickness(12,0,12,0)};
        var install=new System.Windows.Controls.Button{Content="开始准备并继续",Width=145,Height=34,IsDefault=true};
        change.Click+=(_,__)=>{var selected=PickHome();if(selected!=null)path.Text=selected;};
        install.Click+=(_,__)=>window.DialogResult=true;
        controls.Children.Add(change);controls.Children.Add(cancel);controls.Children.Add(install);
        panel.Children.Add(controls);
        return window.ShowDialog()==true?path.Text:null;
    });
 }
 static T Preparing<T>(Func<Action<string>,T> work){
    return Dialog(()=>{
        var panel=new System.Windows.Controls.StackPanel{Margin=new System.Windows.Thickness(22)};
        var note=new System.Windows.Controls.TextBlock{Text="正在准备微信素材整理…",FontSize=15,TextWrapping=System.Windows.TextWrapping.Wrap};
        var bar=new System.Windows.Controls.ProgressBar{IsIndeterminate=true,Height=10,Margin=new System.Windows.Thickness(0,14,0,10)};
        var timerNote=new System.Windows.Controls.TextBlock{Text="首次准备需要下载或校验依赖，请稍候（已等待 0 秒）",FontSize=12.5,Opacity=0.75};
        panel.Children.Add(note);panel.Children.Add(bar);panel.Children.Add(timerNote);
        var window=new System.Windows.Window{Title="微信素材整理 · 正在准备",Width=490,SizeToContent=System.Windows.SizeToContent.Height,Content=panel,
            WindowStartupLocation=System.Windows.WindowStartupLocation.CenterScreen,ResizeMode=System.Windows.ResizeMode.NoResize};
        bool running=true;
        T result=default;
        Exception error=null;
        var started=DateTime.UtcNow;
        var clock=new System.Windows.Threading.DispatcherTimer{Interval=TimeSpan.FromSeconds(1)};
        clock.Tick+=(_,__)=>{timerNote.Text="首次准备需要下载或校验依赖，请稍候（已等待 "+(int)(DateTime.UtcNow-started).TotalSeconds+" 秒）";};
        window.Closing+=(_,e)=>e.Cancel=running;
        window.Loaded+=async (_,__)=>{
            clock.Start();
            try{result=await Task.Run(()=>work(msg=>note.Dispatcher.Invoke(()=>{note.Text=msg;})));}
            catch(Exception ex){error=ex;}
            finally{clock.Stop();running=false;window.Close();}
        };
        window.ShowDialog();
        if(error!=null)throw error;
        return result;
    });
 }
 static string PickHome(){
    var dialog=new Microsoft.Win32.OpenFolderDialog {Title="选择本机程序目录，将自动使用 WeChatMaterialFiling 子目录"};
    if(dialog.ShowDialog()!=true)return null;
    string selected=dialog.FolderName;
    return CheckedHome(string.Equals(Path.GetFileName(selected),"WeChatMaterialFiling",StringComparison.OrdinalIgnoreCase)
        ?selected:Path.Combine(selected,"WeChatMaterialFiling"));
 }
 static string Obtain(string root,string fallback){
    string local=LocalZip(root,fallback);
    if(local!=null)return local;
    Directory.CreateDirectory(root);
    string target=Path.Combine(root,"WMF-source.zip");
    if(File.Exists(target))target=Path.Combine(root,"WMF-"+SourceZip+".zip");
    if(File.Exists(target))throw new InvalidDataException("已有同名文件且摘要不符，未覆盖。请检查 "+target);
    using var client=new HttpClient(new HttpClientHandler {AllowAutoRedirect=false,UseCookies=false});
    using var timeout=new CancellationTokenSource(TimeSpan.FromMinutes(3));
    try{Fetch(client,target,timeout.Token).GetAwaiter().GetResult();}
    catch(OperationCanceledException){throw new IOException("下载超时，未安装。");}
    return target;
 }
 static string ObtainPrebuilt(string root,string fallback){
    if(PrebuiltZip.Length!=64)return null;
    string local=LocalPrebuiltZip(root,fallback);
    if(local!=null)return local;
    Directory.CreateDirectory(root);
    string target=Path.Combine(root,"WMF-product-win-x64.zip");
    if(File.Exists(target))target=Path.Combine(root,"WMF-product-"+PrebuiltZip+".zip");
    if(File.Exists(target))throw new InvalidDataException("已有同名预编译包且摘要不符，未覆盖。请检查 "+target);
    using var client=new HttpClient(new HttpClientHandler {AllowAutoRedirect=false,UseCookies=false});
    using var timeout=new CancellationTokenSource(TimeSpan.FromMinutes(5));
    try{FetchPrebuilt(client,target,timeout.Token).GetAwaiter().GetResult();}
    catch(OperationCanceledException){throw new IOException("预编译程序包下载超时，未安装。");}
    return target;
 }
 internal static T Dialog<T>(Func<T> show){
    // Quicker owns the WPF theme resources on its application dispatcher.
    var dispatcher=System.Windows.Application.Current?.Dispatcher;
    if(dispatcher!=null && !dispatcher.CheckAccess())return dispatcher.Invoke(show);
    if(Thread.CurrentThread.GetApartmentState()==ApartmentState.STA)return show();
    T result=default;
    Exception error=null;
    var thread=new Thread(()=>{try{result=show();}catch(Exception ex){error=ex;}});
    thread.SetApartmentState(ApartmentState.STA);
    thread.Start();
    thread.Join();
    if(error!=null)throw new IOException("无法打开设置窗口。"+error.Message,error);
    return result;
 }
 internal static readonly string[] Headings={"确认微信已登录","添加群聊与保存目录","勾选群聊并开始收集"};
 internal static readonly string[] Instructions={
    "请先登录电脑版微信。首次启动后，程序会自动准备运行环境和微信读取组件；如提示版本兼容或环境异常，可在左侧「设置与维护」中检查。",
    "在「收集工作台」点击「新增群聊」，核对微信账号和群名，并选择素材保存文件夹。素材目录与程序安装位置相互独立，可自由选择任意本机磁盘。",
    "勾选要整理的群聊后点击「收集新素材」，核对范围后即可开始。日常左键默认静默增量收集；若需补齐未下载的旧视频或图片，可在工作台主动使用「自动补录」或「人工补录」。"
 };
 internal static System.Windows.Window GuideWindow(){
    var panel=new System.Windows.Controls.StackPanel{Margin=new System.Windows.Thickness(24)};
    var window=new System.Windows.Window{Title="微信素材整理 · 首次设置",Width=490,SizeToContent=System.Windows.SizeToContent.Height,
        WindowStartupLocation=System.Windows.WindowStartupLocation.CenterScreen,ResizeMode=System.Windows.ResizeMode.NoResize,Content=panel};
    var title=new System.Windows.Controls.TextBlock{FontSize=19,FontWeight=System.Windows.FontWeights.SemiBold};
    var note=new System.Windows.Controls.TextBlock{FontSize=15,TextWrapping=System.Windows.TextWrapping.Wrap,LineHeight=25,Margin=new System.Windows.Thickness(0,14,0,22)};
    var buttons=new System.Windows.Controls.StackPanel{Orientation=System.Windows.Controls.Orientation.Horizontal,HorizontalAlignment=System.Windows.HorizontalAlignment.Right};
    var back=new System.Windows.Controls.Button{Content="上一步",Width=96,Height=34,Margin=new System.Windows.Thickness(0,0,10,0)};
    var next=new System.Windows.Controls.Button{Width=112,Height=34,IsDefault=true};
    panel.Children.Add(title);panel.Children.Add(note);panel.Children.Add(buttons);
    buttons.Children.Add(back);buttons.Children.Add(next);
    int page=0;
    void Refresh(){
        title.Text=(page+1)+" / 3    "+Headings[page];
        note.Text=Instructions[page];
        back.IsEnabled=page>0;
        next.Content=page==2?"返回程序":"下一步";
    }
    back.Click+=(_,_)=>{if(page>0)page--;Refresh();};
    next.Click+=(_,_)=>{if(page==2){window.DialogResult=true;return;}page++;Refresh();};
    Refresh();
    return window;
 }
