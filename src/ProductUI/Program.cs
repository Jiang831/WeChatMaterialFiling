using System.Diagnostics;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Drawing;
using System.Windows.Forms;

internal static class Program
{
    [STAThread] static void Main(string[] args)
    {
        string command=args.Length==0?"home":args[0];
        bool acceptance = args.Length == 3 && args[1] == "--acceptance";
        string? launchId=args.Length==2&&Guid.TryParseExact(args[1],"N",out _)?args[1]:null;
        string? receipt=null, version=null;
        void Ack(string state,string message=""){
            if(receipt==null||File.Exists(receipt))return;
            var temp=receipt+".tmp";
            File.WriteAllText(temp,JsonSerializer.Serialize(new {id=launchId,command,status=state,message,version}),new UTF8Encoding(false));
            File.Move(temp,receipt,true);
        }
        void Fail(string message){if(receipt!=null)Ack("error",message);else ProductNotice.Show(message,"微信素材整理");}
        try {
            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            DirectoryInfo? dir=new(AppContext.BaseDirectory);
            while(dir!=null&&!File.Exists(Path.Combine(dir.FullName,"src","product_bridge.py")))dir=dir.Parent;
            if(dir!=null&&launchId!=null)receipt=Path.Combine(dir.FullName,".r4-product","launches",launchId+".json");
            if((args.Length>2 && !acceptance) || (args.Length==2&&launchId==null) || !InstanceRouter.Commands.Contains(command)){Fail("不支持的入口");return;}
            if(dir==null||!File.Exists(Path.Combine(dir.FullName,"config","upstream.lock.json"))||!File.Exists(Path.Combine(dir.FullName,"src","closure_cli.py"))){Fail("未找到完整 WMF 工程。请解压完整工程后启动。");return;}
            version=InstanceRouter.VersionPrefix+Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(Path.Combine(dir.FullName,"DEV4.source-manifest.json"))));
            var release = Environment.GetEnvironmentVariable("WMF_RELEASE_ID");
            if (release is { Length: 64 } && release.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f'))
                version += ":release:" + release;
            // The standalone personal entry must never fall back to the production database.
            var personalSession=Path.Combine(dir.FullName,".r4-product","acceptance","personal");
            bool personal=string.Equals(Path.GetFileName(Environment.ProcessPath),"微信素材整理.exe",StringComparison.OrdinalIgnoreCase)
                || Directory.Exists(personalSession);
            if(personal && args.Length>1){Fail("只接受一个操作名称。");return;}
            string? acceptanceRoot = personal ? AcceptanceRoot(dir.FullName,personalSession)
                : acceptance ? AcceptanceRoot(dir.FullName, args[2]) : null;
            if (acceptanceRoot != null)
                version += ":acceptance:" + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(acceptanceRoot.ToUpperInvariant())));
            using var legacyGate=new System.Threading.Mutex(false,@"Local\WMF.2.0.ProductPreview");
            using var gate=new System.Threading.Mutex(false,@"Global\"+InstanceRouter.Key);
            bool acquired=false;
            try {
                try { acquired=gate.WaitOne(0); } catch(System.Threading.AbandonedMutexException) { acquired=true; }
                if(!acquired){if(InstanceRouter.Forward(command,launchId==null?Guid.NewGuid():Guid.ParseExact(launchId,"N"),version))Ack("accepted");else Fail("入口接管未确认，请先查看当前 WMF 窗口及版本。");return;}
                if(personal){
                    var runtime=Task.Run(()=>PythonRuntime.Inspect(null)).GetAwaiter().GetResult();
                    if(runtime.Status!="READY" || runtime.Path==null){Fail("未找到可用的 64 位 Python 3.12，请检查本机安装。");return;}
                    Environment.SetEnvironmentVariable("WMF_RESOLVED_PYTHON_EXE",runtime.Path);
                }
                if(string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("WMF_RESOLVED_PYTHON_EXE"))){Fail("请通过 Quicker 或 OpenProductS4.cmd 启动，以便核验 Python 环境。");return;}
                bool legacy=false;try{try{legacy=legacyGate.WaitOne(0);}catch(AbandonedMutexException){legacy=true;}if(!legacy){Fail("请先关闭 R3 产品窗口。");return;}
                    using var form=new ProductForm(dir.FullName,command,()=>Ack("ready"),acceptanceRoot); _=form.Handle;
                    using var router=new InstanceRouter(version,form.AcceptCommand);Application.Run(form);
                }finally{if(legacy)legacyGate.ReleaseMutex();}
            } finally { if(acquired)gate.ReleaseMutex(); }
        }catch(Exception ex){try{Fail(ex.Message);}catch{ProductNotice.Show(ex.Message,"微信素材整理");}Environment.ExitCode=1;}
    }

    static string AcceptanceRoot(string project, string path)
    {
        if (!Path.IsPathFullyQualified(path)) throw new InvalidOperationException("验收目录必须是完整路径。");
        var session = new DirectoryInfo(Path.GetFullPath(path));
        var parent = Path.Combine(project, ".r4-product", "acceptance");
        if (!string.Equals(session.Parent?.FullName, parent, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("请选择本工程生成的专用验收目录。");
        static void Check(DirectoryInfo? item)
        {
            for (; item != null; item = item.Parent)
                if (!item.Exists || (item.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidOperationException("验收目录缺失或含目录链接。");
        }
        var root = new DirectoryInfo(Path.Combine(session.FullName, "runtime-root"));
        Check(root);
        var marker = new FileInfo(Path.Combine(session.FullName, ".wmf-acceptance"));
        if (!marker.Exists || (marker.Attributes & FileAttributes.ReparsePoint) != 0 || File.ReadAllText(marker.FullName) != "wmf.acceptance.v1\n"
            || !File.Exists(Path.Combine(root.FullName, ".wmf-project.json")))
            throw new InvalidOperationException("验收目录未完成准备。");
        return root.FullName;
    }
}
internal sealed partial class ProductForm : Form
{
    readonly string project,entry;
    static Color Ink=>ProductStyle.Ink;
    static Color Muted=>ProductStyle.Muted;
    static Color Line=>ProductStyle.Line;
    static Color Surface=>ProductStyle.Surface;
    readonly FlowLayoutPanel nav=new(){Dock=DockStyle.Fill,Padding=new Padding(8,5,8,0),FlowDirection=FlowDirection.TopDown,WrapContents=false,AutoScroll=true,BackColor=Surface};
    readonly FlowLayoutPanel listTools=new(){Dock=DockStyle.Top,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,Padding=new Padding(8,0,8,3),Visible=false};
    readonly ToolTip collectionTips=new(){AutoPopDelay=12000,InitialDelay=350};
    Form? answer;
    HashSet<string>? checkedGroups;
    FlowLayoutPanel? scopeBar;
    readonly Dictionary<string,Label> groupProgress=new();
    readonly Dictionary<string,int> missingCounts=new();
    readonly Panel stopSlot=new(){Dock=DockStyle.Right,Visible=false};
    readonly Button safeStop=new(){Dock=DockStyle.Top,Tag="safe-stop",Text="安全停止",Enabled=false};
    bool preparingCollection,abortPreparation;
    string? stoppingRun;
    readonly FlowLayoutPanel actions=new(){Dock=DockStyle.Fill,Padding=new Padding(8,5,8,0),WrapContents=true,AutoScroll=true};
    sealed class StableFlow:FlowLayoutPanel{public StableFlow(){DoubleBuffered=true;}}
    sealed class BufferedGrid:DataGridView { public BufferedGrid(){DoubleBuffered=true;} }
    readonly DataGridView list=new BufferedGrid(){Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,AllowUserToDeleteRows=false,AllowUserToResizeRows=false,RowHeadersVisible=false,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill,BackgroundColor=ProductStyle.Canvas,BorderStyle=BorderStyle.None,EnableHeadersVisualStyles=false};
    readonly TextBox log=new(){Dock=DockStyle.Fill,Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Both,WordWrap=false,BackColor=ProductStyle.Canvas,BorderStyle=BorderStyle.FixedSingle};
    readonly TextBox detail=new(){Dock=DockStyle.Fill,Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,BackColor=Surface,BorderStyle=BorderStyle.None,TabStop=false};
    readonly System.Windows.Forms.Label headline=new(){Dock=DockStyle.Fill,Padding=new Padding(12,8,8,0),Text="微信素材整理 2.0",ForeColor=Ink};
    readonly System.Windows.Forms.Label summary=new(){Dock=DockStyle.Fill,Padding=new Padding(12,0,8,0),TextAlign=ContentAlignment.MiddleLeft,AutoEllipsis=true,ForeColor=Muted};
    readonly System.Windows.Forms.Label taskStatus=new(){Dock=DockStyle.Fill,AutoEllipsis=true,Padding=new Padding(5,4,4,0),ForeColor=Muted};
    readonly System.Windows.Forms.Label status=new(){Dock=DockStyle.Fill,Padding=new Padding(12,4,4,0),AutoEllipsis=true,ForeColor=Ink};
    readonly ProgressBar progress=new(){Dock=DockStyle.Fill,Style=ProgressBarStyle.Marquee,MarqueeAnimationSpeed=0,Visible=false};
    readonly TableLayoutPanel content=new(){Dock=DockStyle.Fill,ColumnCount=1,RowCount=2,Padding=new Padding(12,0,12,0)};
    readonly TableLayoutPanel layout=new(){Dock=DockStyle.Fill,ColumnCount=1,RowCount=8,BackColor=ProductStyle.Canvas};
    readonly Dictionary<string,Button> tabs=new();
    readonly TableLayoutPanel shell=new(){Dock=DockStyle.Fill,ColumnCount=2,RowCount=1};
    readonly Panel subpage=new(){Dock=DockStyle.Fill,Visible=false};
    readonly FlowLayoutPanel rulePager=new(){Dock=DockStyle.Fill,Margin=Padding.Empty,AutoScroll=false,WrapContents=false,Visible=false};
    readonly FlowLayoutPanel versionPager=new(){Dock=DockStyle.Bottom,AutoScroll=true,WrapContents=false,Visible=false,Padding=new Padding(4)};
    readonly Panel contentFooter=new(){Dock=DockStyle.Fill};
    readonly System.Windows.Forms.Timer feedbackTimer=new(){Interval=500}; DateTime busySince;
    readonly Label elapsed=new(){AutoSize=true,ForeColor=Muted};
    readonly List<JsonObject> rows=new(); bool busy,loading,logsVisible,resizing,resizeQueued,collecting,ready,collectRequest,attached,polling; readonly System.Windows.Forms.Timer taskTimer=new(){Interval=1000}; string? activeRun,pendingRoute; bool askReviewPending; readonly Queue<string> commands=new(); string page="";string groupFilter="";int groupState=0,ruleOffset=0,rulePageSize=50,ruleSort=0; Button? rulePrev,ruleNext; Label? ruleCount;
    static string DeploymentRoot(string project)
    {
        const string standard = @"C:\Jzh.software\WeChatMaterialFiling";
        const string legacy = @"C:\Jzh.software\WMF-2.0";
        var versions = Directory.GetParent(project);
        var home = versions?.Name == "versions" && string.Equals(versions.Parent?.Name,
            "WeChatMaterialFiling", StringComparison.OrdinalIgnoreCase) ? versions.Parent!.FullName : standard;
        var state = Path.Combine(home, "state");
        return string.Equals(home, standard, StringComparison.OrdinalIgnoreCase) && !Path.Exists(state)
            && File.Exists(Path.Combine(legacy, ".wmf-project.json")) ? legacy : state;
    }
    readonly string Root;
    readonly bool acceptance;
    const string Version="S4-R4-D-DEV4";
    internal const string AppVersion="2.0.16";
    internal const string ReleaseRepo="Jiang831/WeChatMaterialFiling";
    static string? DetectWeChatVersion(){
        var paths=new List<string>();
        try{
            foreach(var p in Process.GetProcessesByName("Weixin")){
                try{
                    var file=p.MainModule?.FileName;
                    if(!string.IsNullOrWhiteSpace(file))paths.Add(file);
                }catch{}finally{p.Dispose();}
            }
        }catch{}
        foreach(var env in new[]{"ProgramFiles","ProgramFiles(x86)"}){
            var root=Environment.GetEnvironmentVariable(env);
            if(!string.IsNullOrWhiteSpace(root))paths.Add(Path.Combine(root,"Tencent","Weixin","Weixin.exe"));
        }
        foreach(var path in paths.Distinct(StringComparer.OrdinalIgnoreCase)){
            try{
                if(!File.Exists(path))continue;
                var info=FileVersionInfo.GetVersionInfo(path);
                if(!string.IsNullOrWhiteSpace(info.FileVersion))return info.FileVersion.Trim();
            }catch{}
        }
        return null;
    }
    internal static (string state,string? advisory) WeChatCompatibility(string? version){
        if(string.IsNullOrWhiteSpace(version))return ("未检测到",null);
        var clean=version.Trim();
        if(clean=="4.1.15.56"||clean.StartsWith("4.1.15.",StringComparison.Ordinal))return ("已验证稳定",null);
        if(clean.StartsWith("4.2.",StringComparison.Ordinal))
            return ("已启用离线 V2 解图",$"检测到电脑微信 {clean}，已启用内置纯离线 V2 图片解密通道（已在 4.2.1.57 实测通过）。如遇前台消息定位受限，可在微信手动切至目标群聊。");
        return ("已检测（未单独验证）",null);
    }
    void ShowSilentSummaryToast(string title,string message,ToolTipIcon tipIcon=ToolTipIcon.Info){
        if(IsDisposed||acceptance)return;
        try{
            var icon=Icon!=null?(Icon)Icon.Clone():SystemIcons.Application;
            var tray=new NotifyIcon{Icon=icon,Visible=true,Text="微信素材整理"};
            tray.ShowBalloonTip(6500,title,message,tipIcon);
            var cleanup=new System.Windows.Forms.Timer{Interval=7500};
            cleanup.Tick+=(_,_)=>{
                cleanup.Stop();cleanup.Dispose();
                try{tray.Visible=false;tray.Dispose();if(icon!=SystemIcons.Application)icon.Dispose();}catch{}
            };
            cleanup.Start();
        }catch{}
    }
    Func<ProductForm,Task>? dialogPage;
    bool changedRules;
    bool pendingChanged;
    async Task OpenDialogPage(string title,Func<ProductForm,Task> show){
        if(collecting){status.Text="请先等待当前收集结束，或安全停止后再打开。";return;}
        using var child=new ProductForm(project,"home",null,acceptance?Root:null){
            dialogPage=show,Text=title,StartPosition=FormStartPosition.CenterParent
        };
        child.nav.Visible=false;
        child.ResizeRegions();
        foreach(var pair in missingCounts)child.missingCounts[pair.Key]=pair.Value;
        child.ShowDialog(this);
        if(child.pendingChanged){pendingChanged=true;lastTaskProgress=null;displayedTask=null;}
        if(child.changedRules){
            changedRules=true;
            if(page=="collect")await CollectionPage();
            else if(page=="open")await OpenPage();
            else if(page=="settings")await SettingsPage();
        }
    }
    void ReturnButton(){
        var back=Add(actions,"返回上一级",()=>Task.CompletedTask);
        back.Click+=(_,_)=>{if(!busy&&!collecting)Close();};
        CancelButton=back;
    }
    public ProductForm(string dir,string mode,Action? onShown=null,string? acceptanceRoot=null)
    {
        Root = acceptanceRoot ?? DeploymentRoot(dir);
        acceptance = acceptanceRoot != null;
        project=dir;entry=mode;
        if(mode=="collect"&&!acceptance&&SilentCollectPreferred()&&File.Exists(Path.Combine(Root,".wmf-project.json")))WindowState=FormWindowState.Minimized;
        Text=acceptance?"WMF 2.0 · 本机隔离验收":"微信素材整理";
        StartPosition=FormStartPosition.CenterScreen;
        // The shell still owns the slot size. Fill it from the high-resolution
        // embedded icon instead of scaling a padded small associated icon.
        System.Drawing.Icon? windowIcon=null;
        void FitWindowIcon(){
            using var source=System.Drawing.Icon.ExtractIcon(Application.ExecutablePath,0,128);
            if(source==null)return;
            using var art=source.ToBitmap();
            int left=art.Width,top=art.Height,right=-1,bottom=-1;
            for(int y=0;y<art.Height;y++)for(int x=0;x<art.Width;x++){
                if(art.GetPixel(x,y).A<16)continue;
                left=Math.Min(left,x);right=Math.Max(right,x);
                top=Math.Min(top,y);bottom=Math.Max(bottom,y);
            }
            if(right<left||bottom<top)return;
            int size=SystemInformation.IconSize.Width;
            int width=right-left+1,height=bottom-top+1;
            float scale=(float)size/Math.Max(width,height);
            using var bitmap=new Bitmap(size,size);
            using(var g=Graphics.FromImage(bitmap)){
                g.InterpolationMode=System.Drawing.Drawing2D.InterpolationMode.HighQualityBicubic;
                g.PixelOffsetMode=System.Drawing.Drawing2D.PixelOffsetMode.HighQuality;
                g.DrawImage(art,new RectangleF((size-width*scale)/2,(size-height*scale)/2,width*scale,height*scale),
                    new RectangleF(left,top,width,height),GraphicsUnit.Pixel);
            }
            IntPtr native=bitmap.GetHicon();
            try{
                using var handle=System.Drawing.Icon.FromHandle(native);
                var previous=windowIcon;
                Icon=windowIcon=(System.Drawing.Icon)handle.Clone();
                previous?.Dispose();
            }finally{DestroyIcon(native);}
        }
        FitWindowIcon();
        DpiChanged+=(_,_)=>FitWindowIcon();
        Disposed+=(_,_)=>windowIcon?.Dispose();
        if(acceptance && new DirectoryInfo(acceptanceRoot!).Parent?.Name=="personal") Text="微信素材整理";
        DoubleBuffered=true;AutoScaleMode=AutoScaleMode.Dpi;Font=new Font("Microsoft YaHei UI",10);BackColor=ProductStyle.Canvas;
        Size=new Size(1120,760);MinimumSize=new Size(760,600);
        groupFont=new Font(Font,FontStyle.Bold);Disposed+=(_,_)=>groupFont.Dispose();
        headline.Font=new Font(Font.FontFamily,15,FontStyle.Bold);
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        foreach(var h in new[]{52,56,52,44})layout.RowStyles.Add(new RowStyle(SizeType.Absolute,h));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent,100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute,0));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute,12));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute,48));
        layout.Controls.Add(headline,0,0);var toolbar=new Panel{Dock=DockStyle.Fill};
        toolbar.Controls.Add(actions);toolbar.Controls.Add(stopSlot);
        stopSlot.Controls.Add(safeStop);
        ProductStyle.Button(safeStop);
        safeStop.Click+=async(_,_)=>await RequestSafeStop();
        layout.Controls.Add(toolbar,0,2);layout.Controls.Add(summary,0,3);
        
        content.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        content.RowStyles.Add(new RowStyle(SizeType.Percent,100));content.RowStyles.Add(new RowStyle(SizeType.Absolute,126));
        var table=new Panel{Dock=DockStyle.Fill,Margin=Padding.Empty};
        table.Controls.Add(list);table.Controls.Add(versionPager);content.Controls.Add(table,0,0);contentFooter.Controls.Add(new ReadingPane(detail));contentFooter.Controls.Add(rulePager);content.Controls.Add(contentFooter,0,1);var workspace=new Panel{Dock=DockStyle.Fill};workspace.Controls.Add(content);workspace.Controls.Add(subpage);var block=new Panel{Dock=DockStyle.Fill,Margin=Padding.Empty};
        block.Controls.Add(workspace);block.Controls.Add(listTools);layout.Controls.Add(block,0,4);
        layout.Controls.Add(new ReadingPane(log){Margin=new Padding(18,2,18,2)},0,5);layout.Controls.Add(progress,0,6);
        var footer=new TableLayoutPanel{Dock=DockStyle.Fill,ColumnCount=4,RowCount=1};footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,38));footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,62));footer.Margin=new Padding(18,0,18,0);
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));footer.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute,144));
        elapsed.TextAlign=taskStatus.TextAlign=status.TextAlign=ContentAlignment.MiddleLeft;
        elapsed.Anchor=AnchorStyles.Left;status.Padding=taskStatus.Padding=Padding.Empty;
        elapsed.Visible=false;elapsed.TextChanged+=(_,_)=>elapsed.Visible=elapsed.Text.Length>0;
        footer.Controls.Add(elapsed,2,0);footer.Controls.Add(taskStatus,1,0);
        footer.RowStyles.Add(new RowStyle(SizeType.Percent,100));
        footer.Controls.Add(status,0,0);var toggle=new Button{Text="展开诊断日志",Dock=DockStyle.Fill,Visible=false};
        void UpdateDiagnostics(){
            bool available=page is ("settings" or "environment" or "update") && log.TextLength>0;
            toggle.Visible=available;
            footer.ColumnStyles[3].Width=available?Dp(144):0;
            if(!available){logsVisible=false;toggle.Text="展开诊断日志";}
        }
        log.TextChanged+=(_,_)=>UpdateDiagnostics();
        refreshDiagnostics=UpdateDiagnostics;
        toggle.Click+=(_,_)=>{logsVisible=!logsVisible;ResizeRegions();toggle.Text=logsVisible?"收起诊断日志":"展开诊断日志";};footer.Controls.Add(toggle,3,0);layout.Controls.Add(footer,0,7);
        void FitFooterColumns(){
            bool progress=!string.IsNullOrWhiteSpace(taskStatus.Text);
            footer.SuspendLayout();
            taskStatus.Visible=progress;
            footer.ColumnStyles[0].Width=progress?38:100;
            footer.ColumnStyles[1].Width=progress?62:0;
            footer.ResumeLayout(true);
        }
        taskStatus.TextChanged+=(_,_)=>FitFooterColumns();
        FitFooterColumns();
        SetupLockHints();
        void FitStatus(){
            footer.ColumnStyles[3].Width=log.TextLength>0?Dp(144):0;
            footer.Margin=new Padding(Dp(18),0,Dp(18),0);
        }
        Shown+=(_,_)=>FitStatus();footer.DpiChangedAfterParent+=(_,_)=>FitStatus();
        shell.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute,192));
        shell.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        shell.RowStyles.Add(new RowStyle(SizeType.Percent,100));
        shell.Controls.Add(nav,0,0);shell.Controls.Add(layout,1,0);Controls.Add(shell);
        ClientSizeChanged+=(_,_)=>{
            ResizeRegions();
            if(IsHandleCreated&&!IsDisposed&&!resizeQueued){
                resizeQueued=true;
                BeginInvoke((Action)(()=>{resizeQueued=false;if(!IsDisposed){shell.PerformLayout();ResizeRegions();}}));
            }
        };
        summary.TextChanged+=(_,_)=>{ResizeRegions();summary.Invalidate();};
        // Keep the preferred normal size independent of temporary work-area clamps.
        Size logicalSize=new Size(1120,760);
        void RememberNormalSize(){
            if(WindowState==FormWindowState.Normal)
                logicalSize=new Size((int)Math.Round(Width*96d/DeviceDpi),(int)Math.Round(Height*96d/DeviceDpi));
        }
        // Moving to another monitor does not always raise DpiChanged.
        string normalScreen="";
        bool dragging=false;
        Size dragStart=System.Drawing.Size.Empty;
        void FitNewMonitor(){
            if(!Visible||WindowState!=FormWindowState.Normal||dragging||!IsHandleCreated)return;
            string current=Screen.FromControl(this).DeviceName;
            if(normalScreen==current||normalScreen.Length==0)return;
            normalScreen=current;
            ApplyScreenBounds(new Size(Dp(logicalSize.Width),Dp(logicalSize.Height)));
            FitStatus();
        }
        Shown+=(_,_)=>{normalScreen=Screen.FromControl(this).DeviceName;RememberNormalSize();};
        ResizeBegin+=(_,_)=>{dragging=true;dragStart=Size;};
        ResizeEnd+=(_,_)=>{
            dragging=false;
            if(Screen.FromControl(this).DeviceName==normalScreen&&Size!=dragStart)RememberNormalSize();
            FitNewMonitor();
        };
        LocationChanged+=(_,_)=>FitNewMonitor();
        Resize+=(_,_)=>FitNewMonitor();
        DpiChanged+=async (_,_)=>{
            // Explorer can update the taskbar work area after the DPI notification.
            int dpi=DeviceDpi;
            foreach(int delay in new[]{200,700,1000}){
                await Task.Delay(delay);
                if(IsDisposed||!IsHandleCreated||DeviceDpi!=dpi)return;
                ApplyScreenBounds(new Size(Dp(logicalSize.Width),Dp(logicalSize.Height)));FitStatus();
                if(delay==200&&!loading&&!busy&&(page is "groups" or "open"))RenderRules();
            }
        };
        nav.SizeChanged+=(_,_)=>ResizeRegions();actions.SizeChanged+=(_,_)=>ResizeRegions();
        ProductStyle.Grid(list);
        list.ColumnHeaderMouseClick+=RuleHeaderClick;
        list.CellContentClick+=async (_,e)=>{if((page!="groups"&&page!="open")||e.RowIndex<0||e.ColumnIndex<0||list.Rows[e.RowIndex].Tag is not JsonObject r)return;var key=list.Columns[e.ColumnIndex].Name;switch(key){case "rowToggle":await Safe(()=>Toggle(r));break;case "rowLayout":await Safe(()=>EditLayout(r));break;case "rowPolicy":await Safe(()=>Policy(r));break;case "rowOpen":await Safe(()=>OpenRuleDirectory(r));break;case "rowDelete":await Safe(()=>DeleteRule(r));break;case "rowQuality":await Safe(()=>QualityOverview(r));break;case "rowMissing":if(I(r["missing_count"])>0)await Safe(()=>MissingPage(r));break;case "rowRecords":await Safe(()=>Records(r));break;case "rowMore":ShowRuleMenu(r,e.RowIndex,e.ColumnIndex);break;}};
        list.SelectionChanged+=(_,_)=>{if(!loading&&!busy){ShowDetail();ApplyTaskControls();}};
        void SectionLabel(string text)=>nav.Controls.Add(new Label{AutoSize=true,Text=text,ForeColor=Muted,Margin=new Padding(7,9,0,4)});
        SectionLabel("常用");
        Nav("collect","收集工作台",CollectionPage);

        Nav("history","任务历史",TaskHistory);
        SectionLabel("系统");Nav("environment","设置与维护",SettingsPage);
        var palette=new AppearanceButton{AccessibleName="外观设置",Dock=DockStyle.Right,Width=Dp(36)};
        headline.Controls.Add(palette);
        var choices=new ProductMenu();
        void Appearance(int accent,bool dark){
            ProductStyle.Theme(this,accent,dark);nav.BackColor=detail.BackColor=ProductStyle.Surface;
            if(IsMaterialDetail(page))headline.ForeColor=ProductStyle.Focus;
            if(page is "open" or "groups")foreach(DataGridViewRow row in list.Rows)row.Cells[1].Style.ForeColor=ProductStyle.Focus;
            foreach(Control c in nav.Controls)if(c is Label)c.BackColor=nav.BackColor;
            Invalidate(true);
        }
        choices.Items.Add("明亮",null,(_,_)=>Appearance(ProductStyle.AccentIndex,false));
        choices.Items.Add("暗黑",null,(_,_)=>Appearance(ProductStyle.AccentIndex,true));
        choices.Items.Add(new ToolStripSeparator());
        foreach(var name in ProductStyle.Themes){
            int index=Array.IndexOf(ProductStyle.Themes,name);
            choices.Items.Add(name,ProductStyle.Swatch(index),(_,_)=>Appearance(index,ProductStyle.Dark));
        }
        choices.Opening+=(_,_)=>{
            for(int i=0;i<choices.Items.Count;i++)if(choices.Items[i] is ToolStripMenuItem item)
                item.Checked=i<2?i==(ProductStyle.Dark?1:0):i-3==ProductStyle.AccentIndex;
        };
        palette.Click+=(_,_)=>choices.Show(palette,new Point(0,palette.Height));
        palette.Disposed+=(_,_)=>choices.Dispose();
        taskStatus.TextAlign=ContentAlignment.MiddleLeft;
        var hint=new ToolTip();summary.TextChanged+=(_,_)=>hint.SetToolTip(summary,summary.Text);hint.SetToolTip(palette,"外观设置 · 主题与强调色");status.TextChanged+=(_,_)=>hint.SetToolTip(status,status.Text);taskStatus.TextChanged+=(_,_)=>hint.SetToolTip(taskStatus,taskStatus.Text);Disposed+=(_,_)=>{hint.Dispose();collectionTips.Dispose();};
        FormClosing+=(_,e)=>{if(answer!=null){e.Cancel=true;answer.Close();return;}if(busy||collecting){e.Cancel=true;if(collecting&&!busy&&Confirm("任务正在运行。隐藏窗口后将继续处理。若要停止，请取消并点击安全停止。","后台运行"))Hide();}};
        Shown+=async (_,_)=>{ApplyScreenBounds();ready=true;onShown?.Invoke();if(dialogPage!=null){await Safe(()=>dialogPage(this));return;}await Safe(async()=>{if(File.Exists(Path.Combine(Root,".wmf-project.json")))await RestoreTasks();await Route(entry);});};
        taskTimer.Tick+=async (_,_)=>{await PollTask();if(askReviewPending&&!busy&&!collecting&&Visible&&WindowState!=FormWindowState.Minimized){askReviewPending=false;await Safe(()=>ReviewAskGroups(true));}};taskTimer.Start();feedbackTimer.Tick+=(_,_)=>{if(answer!=null){elapsed.Text="等待选择";return;}if(busy)elapsed.Text="已等待 "+(int)(DateTime.UtcNow-busySince).TotalSeconds+" 秒";};FormClosed+=(_,_)=>{releasePreviews?.Invoke();taskTimer.Dispose();feedbackTimer.Dispose();};ProductStyle.Apply(this);nav.BackColor=Surface;foreach(Control c in nav.Controls)if(c is Label)c.BackColor=Surface;

    }
    void Nav(string key,string text,Func<Task> act){tabs[key]=Add(nav,text,act);tabs[key].Tag=text;tabs[key].Width=166;tabs[key].AccessibleName=text;}
    Button Add(FlowLayoutPanel panel,string text,Func<Task> act,bool primary=false){bool back=text.StartsWith("返回")||text.StartsWith("‹ ");
        if(back){text=(text.StartsWith("‹ ")?"返回"+text[2..]:text is "返回收集" or "返回素材收集"?"返回工作台":text);primary=true;}
        var b=new Button{Text=text,Width=Math.Max(Dp(68),TextRenderer.MeasureText(text=="开始收集"?"查看当前任务":text,Font).Width+Dp(20)),Height=Dp(38),Margin=new Padding(3)};ProductStyle.Button(b,primary);if(panel==actions&&new[]{"新增群聊","默认规则","历史档案初始化","缺失恢复","开始收集","重试待办及品质升级","启用 / 停用","品质设置","迁移目录","删除规则","初始化运行目录","撤销收集授权","准备指定版本依赖","安装已审核版本","回退读取环境"}.Contains(text))b.Tag="write";b.Click+=async (_,_)=>{if(panel==nav&&b.Tag is "collect"&&page=="collect"&&scopeBar!=null)return;await Safe(act);};panel.Controls.Add(b);if(back)panel.Controls.SetChildIndex(b,0);ResizeRegions();return b;}
    void AddMenu(string text,params (string label,Func<Task> action,bool writes)[] items)
    {
        var button=new Button{Text=text,Width=Math.Max(Dp(76),TextRenderer.MeasureText(text,Font).Width+Dp(56)),Height=Dp(38),Margin=new Padding(3),TextAlign=ContentAlignment.MiddleCenter};
        ProductStyle.MenuButton(button);
        var menu=new ProductMenu();
        foreach(var (label,action,writes) in items){
            var item=menu.Items.Add(label);
            item.Tag=writes;
            item.Click+=async(_,_)=>await Safe(async()=>{if(writes)GuardWrite();await action();});
        }
        menu.ShowItemToolTips=true;
        menu.Opening+=(_,_)=>{
            foreach(ToolStripItem item in menu.Items){
                bool locked=item.Tag is true&&(collecting||preparingCollection);
                bool rename=item.Text=="历史素材重命名…";
                item.Enabled=!locked&&(!rename||checkedGroups?.Count>0);
                item.ToolTipText=locked?StopHint:rename?(item.Enabled?"预览勾选群聊的图片、视频改名或撤销上次改名，包含筛选隐藏项。":"请先勾选群聊。"):"";
            }
        };
        button.Click+=(_,_)=>menu.Show(button,new Point(0,button.Height));
        button.Disposed+=(_,_)=>menu.Dispose();
        ProductStyle.Button(button);button.Padding=new Padding(0,0,Dp(18),0);actions.Controls.Add(button);
    }
    void ApplyScreenBounds(Size? preferred=null)
    {
        var area=Screen.FromControl(this).WorkingArea;
        MinimumSize=new Size(Math.Min(Dp(760),area.Width-16),Math.Min(Dp(600),area.Height-16));
        if(WindowState==FormWindowState.Normal)
        {
            int width=Math.Min(preferred?.Width??Width,area.Width-16),height=Math.Min(preferred?.Height??Height,area.Height-16);
            var fitted=new Rectangle(Math.Clamp(Left,area.Left,area.Right-width),
                Math.Clamp(Top,area.Top,area.Bottom-height),width,height);
            if(Bounds!=fitted)Bounds=fitted;
        }
        ResizeRegions();
    }
    int Dp(int x)=>Math.Max(1,(int)Math.Round(x*DeviceDpi/96.0));
    int FlowHeight(FlowLayoutPanel p){int width=Math.Max(1,p.ClientSize.Width-p.Padding.Horizontal);int used=0,row=0,total=0;foreach(Control c in p.Controls){int w=c.Width+c.Margin.Horizontal,h=c.Height+c.Margin.Vertical;if(used>0&&used+w>width){total+=row;used=0;row=0;}used+=w;row=Math.Max(row,h);if(p.GetFlowBreak(c)){total+=row;used=row=0;}}return Math.Max(Dp(44),total+row+p.Padding.Vertical+Dp(12));}
    void ResizeRegions(){if(resizing||layout.RowStyles.Count<8||content.RowStyles.Count<2||ClientSize.Height<=0)return;resizing=true;try{
        bool compact=ClientSize.Width<Dp(960);
        int navWidth=dialogPage!=null?0:Dp(compact?94:192);
        if(shell.ColumnStyles[0].Width!=navWidth){
            shell.ColumnStyles[0].Width=navWidth;
            shell.PerformLayout();
        }
        stopSlot.Width=Dp(106);
        stopSlot.Padding=new Padding(Dp(4),actions.Padding.Top+Dp(3),Dp(8),0);
        safeStop.Height=Dp(38);
        foreach(var pair in tabs){pair.Value.Width=Dp(compact?62:166);pair.Value.Height=Dp(ClientSize.Height<Dp(630)?33:38);var title=(string)pair.Value.Tag!;pair.Value.Text=compact?(pair.Key switch{"collect"=>"收集","groups"=>"群聊","history"=>"历史","open"=>"素材","versions"=>"版本","records"=>"档案","quality"=>"待办","missing"=>"恢复","environment"=>"环境",_=>"组件"}):title;ProductStyle.Button(pair.Value,pair.Key==(IsMaterialDetail(section)?"open":section switch{"groups" or "manual"=>"collect","settings" or "preferences" or "update"=>"environment",_=>section}));}int nh=0,ah=Math.Min(Math.Max(Dp(63),FlowHeight(actions)),Math.Max(Dp(48),ClientSize.Height/4));layout.RowStyles[1].Height=nh;layout.RowStyles[2].Height=ah;actions.AutoScroll=FlowHeight(actions)>ah;layout.RowStyles[3].Height=summary.Text.Length==0&&(page=="collect"||(!IsMaterialDetail(page)&&!tabs.ContainsKey(page)))?0:Dp(ClientSize.Height<Dp(620)?36:44);
        if(page is "records" or "versions" or "quality"){
            ah=Math.Max(ah,Math.Min(FlowHeight(actions)+actions.Margin.Vertical,Dp(138)));
            layout.RowStyles[2].Height=ah;
            actions.AutoScroll=FlowHeight(actions)>ah;
        }
        layout.RowStyles[0].Height=Dp(ClientSize.Height<Dp(620)?44:52);
        layout.RowStyles[6].Height=Dp(10);
        layout.RowStyles[7].Height=Dp(46);
        int space=Math.Max(0,ClientSize.Height-(int)(layout.RowStyles[0].Height+layout.RowStyles[3].Height+layout.RowStyles[6].Height+layout.RowStyles[7].Height)-nh-ah-Dp(24));
        int budget=Math.Max(0,space-Dp(110));int logHeight=logsVisible?Math.Min(Dp(150),budget/2):0;
        layout.RowStyles[5].Height=logHeight;content.RowStyles[1].Height=(page=="groups"||page=="open")?(rulePager.Visible?Dp(58):0):Math.Min(Dp(ClientSize.Height<Dp(620)?96:136),Math.Max(0,budget-logHeight));
    }finally{resizing=false;}}
    void Running(bool running){progress.Visible=running;progress.MarqueeAnimationSpeed=running?25:0;}
    public bool AcceptCommand(string cmd)
    {
        if(IsDisposed||!IsHandleCreated)return false;
        try {
            BeginInvoke(new Action(()=>{
                if(cmd!="collect"||!SilentCollectPreferred()){Show();if(WindowState==FormWindowState.Minimized)WindowState=FormWindowState.Normal;Activate();}
                if(cmd=="collect"&&(collectRequest||preparingCollection||answer!=null||commands.Contains(cmd)))return;
                // A click during collection must remain a navigation request even if the task
                // finishes while another operation delays dispatch.
                string route=cmd=="collect"&&collecting?"focus_collection":cmd;
                if(route!="focus_collection"||!commands.Contains(route))commands.Enqueue(route);
                _=Drain();
            }));
            return true;
        }catch(InvalidOperationException){return false;}
    }
    async Task Drain(){if(!ready||busy||commands.Count==0)return;var cmd=commands.Dequeue();await Safe(()=>Route(cmd));}
    async Task Route(string cmd){if((cmd!="collect"&&cmd!="focus_collection")||!SilentCollectPreferred()){Show();if(WindowState==FormWindowState.Minimized)WindowState=FormWindowState.Normal;Activate();}
        if(!File.Exists(Path.Combine(Root,".wmf-project.json"))){pendingRoute=cmd;await EnvironmentPage();return;}
        switch(cmd){case "collect":await QuickCollect();break;case "preferences":await Preferences();break;case "environment":await EnvironmentPage();break;case "update":await UpdatePage();break;case "open":await OpenPage();scopeBar?.Controls.Find("groupSearch",true).FirstOrDefault()?.Focus();break;case "groups":await CollectionPage();break;default:await CollectionPage();break;}}
    static string FriendlyError(string message)=>message.Length>0&&message.All(ch=>ch is >= 'A' and <= 'Z' or >= '0' and <= '9' or '_')?ReasonText(message):message;
    async Task Safe(Func<Task> work){if(busy)return;busy=true;busySince=DateTime.UtcNow;feedbackTimer.Start();elapsed.Text="";versionPager.Enabled=listTools.Enabled=actions.Enabled=list.Enabled=false;subpage.Enabled=scopeBar!=null;LockScope();try{await work();}catch(Exception ex){Write("未完成："+ex.Message);status.Text="操作未完成："+FriendlyError(ex.Message);}finally{busy=false;feedbackTimer.Stop();elapsed.Text="";Running(collecting);if(!collecting&&(status.Text.StartsWith("正在读取")||status.Text.StartsWith("请选择")||status.Text=="等待确认…"||status.Text=="正在处理当前操作…"||status.Text=="正在处理…"))status.Text="";versionPager.Enabled=listTools.Enabled=actions.Enabled=list.Enabled=subpage.Enabled=true;ResizeRegions();ApplyTaskControls();_ = Drain();}}
    bool Stopping=>abortPreparation||(activeRun!=null&&
        (stoppingRun==activeRun||(S(lastTaskProgress?["task"]?["id"])==activeRun&&S(lastTaskProgress?["task"]?["state"])=="cancel_requested")));
    void UpdateStop(){
        bool stopping=Stopping;
        stopSlot.Visible=page=="collect"&&(preparingCollection||collecting||stopping);
        safeStop.Enabled=(preparingCollection||collecting)&&!stopping;
        string wantText=stopping?"停止中…":"安全停止";
        string wantDesc=stopping?"已请求停止，等待安全检查点":preparingCollection?"取消本次启动":collecting?"在安全检查点停止当前任务":"当前没有运行中的任务";
        if(safeStop.Text!=wantText)safeStop.Text=wantText;
        if(safeStop.AccessibleDescription!=wantDesc)safeStop.AccessibleDescription=wantDesc;
    }
    async Task RequestSafeStop(){
        if(Stopping)return;
        if(preparingCollection){
            abortPreparation=true;answer?.Close();
            status.Text="已取消启动，正在结束检查…";
            UpdateStop();
            return;
        }
        if(!collecting||activeRun==null)return;
        var id=activeRun;
        stoppingRun=id;
        status.Text="正在请求安全停止…";
        ApplyTaskControls();
        try{await CancelCollection();}
        catch(Exception ex){
            if(activeRun==id){
                stoppingRun=null;
                status.Text="停止请求未确认，可重试："+ReasonText(ex.Message);
            }
        }finally{ApplyTaskControls();}
    }
    Button? startButtonRef; bool? startButtonPrimary;
    void ApplyTaskControls(){
        UpdateStop();LockScope();
        string nextTaskStatus=collecting&&page!="collect"?(lastTaskProgress==null?"收集任务启动中":TaskLine(lastTaskProgress)):"";
        if(taskStatus.Text!=nextTaskStatus)taskStatus.Text=nextTaskStatus;
        foreach(Control c in actions.Controls){
            if(c.Tag is "pause-fill"){
                bool vis=collecting&&fillActive;
                bool en=vis&&!Stopping;
                string txt=pauseRequested?"继续补录":"暂停补录";
                if(c.Visible!=vis)c.Visible=vis;
                if(c.Enabled!=en)c.Enabled=en;
                if(c.Text!=txt)c.Text=txt;
            }
            if(c.Tag is string tag&&tag=="write"){bool en=!collecting;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is "auto-fill"){bool en=!collecting&&!preparingCollection;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is "task-version"){bool en=list.CurrentRow?.Tag is int;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is "task-directories"){bool en=Arr(lastTaskProgress?["directories"]).Count>0;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is "rule-selected"){bool en=list.CurrentRow?.Tag is JsonObject;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is "rule-selected-write"){bool en=!collecting&&list.CurrentRow?.Tag is JsonObject;if(c.Enabled!=en)c.Enabled=en;}
            if(c.Tag is string start&&start=="start"){
                bool en=!preparingCollection;
                string txt=collecting?"查看当前任务":"收集新素材";
                bool primary=!collecting&&!preparingCollection;
                if(c.Enabled!=en)c.Enabled=en;
                if(c.Text!=txt)c.Text=txt;
                if(startButtonRef!=c||startButtonPrimary!=primary){startButtonRef=(Button)c;startButtonPrimary=primary;ProductStyle.Button((Button)c,primary);}
            }
        }
    }
    void GuardWrite(){if(collecting)throw new InvalidOperationException("收集运行中，暂不能修改规则、环境或候选。");}
    void Write(string line){if(IsDisposed)return;if(InvokeRequired){BeginInvoke(new Action(()=>Write(line)));return;}if(log.TextLength>160000)log.Clear();log.AppendText(line+Environment.NewLine);}
    void Live(string line){if(IsDisposed)return;if(InvokeRequired){BeginInvoke(new Action(()=>Live(line)));return;}Write(line);if(!string.IsNullOrWhiteSpace(line)&&busy)status.Text=line.Length>140?line[..140]+"…":line;}
    readonly Dictionary<string,(string query,int state,int sort,int offset,int size,string id)> ruleViews=new();
    string section="", restoreRule="";
    string? savedRun;
    int savedRow;
    string materialId="";
    bool fromMaterialNav;
    string returnSection="";
    async Task PrepareMaterial()
    {
        if(!fromMaterialNav&&!IsMaterialDetail(page))materialRules=await ReadRules();
    }
    static bool IsMaterialDetail(string key)=>key is "versions" or "records" or "quality" or "missing";
    JsonObject[] materialRules=Array.Empty<JsonObject>();
    async Task MaterialPage(string target)
    {
        if(dialogPage==null){await OpenDialogPage("检查缺失",d=>d.MaterialPage(target));return;}
        if(page==target&&section==target&&materialId.Length>0)return;
        if(target=="missing")GuardWrite();
        bool inList=page is "groups" or "open";
        var id=inList?S((list.CurrentRow?.Tag as JsonObject)?["rule_id"]):materialId;
        var rules=await ReadRules();
        if(rules.Length==0){status.Text="请先在收集工作台新增群聊。";return;}
        materialRules=rules;
        var rule=rules.FirstOrDefault(r=>S(r["rule_id"])==id);
        if(rule==null&&rules.Length==1&&id.Length==0)rule=rules[0];
        if(rule==null){
            fromMaterialNav=true;
            try{Reset(target,"素材库");}finally{fromMaterialNav=false;}
            materialId="";
            summary.Text="请选择要查看的群聊";
            ShowSubpage(new Panel());
            var picker=GroupPicker(target);
            BeginInvoke(new Action(()=>{if(!picker.IsDisposed&&picker.Enabled)picker.PerformClick();}));
            return;
        }
        await OpenGroup(target,rule);
    }
    ChoiceBox GroupPicker(string target)
    {
        var rules=materialRules;
        var picker=new ChoiceBox{AccessibleName="切换群聊",AutoEllipsis=true};
        var names=rules.Select(r=>S(r["display_name"])).ToArray();
        for(int i=0;i<rules.Length;i++){
            var name=names[i];
            if(names.Count(n=>n==name)>1)name+=" · "+AccountName(rules[i])+" · "+S(rules[i]["rule_id"]);
            picker.Items.Add(name);
        }
        int current=Array.FindIndex(rules,r=>S(r["rule_id"])==materialId);
        picker.SelectedIndex=current;
        if(current<0)picker.Text="选择群聊";
        actions.Controls.Add(ProductStyle.Input(this,picker,240));
        picker.SelectedIndexChanged+=async(_,_)=>{
            int index=picker.SelectedIndex;
            if(index==current||index<0)return;
            picker.SelectedIndex=current;
            if(current<0)picker.Text="选择群聊";
            await Safe(()=>OpenGroup(target,rules[index]));
        };
        return picker;
    }
    async Task OpenGroup(string target,JsonObject rule)
    {
        if(target=="missing")GuardWrite();
        fromMaterialNav=true;
        try{
            switch(target){
                case "versions":await Versions(rule);break;
                case "records":await Records(rule);break;
                case "quality":await QualityOverview(rule);break;
                case "missing":await MissingPage(rule);break;
            }
        }finally{fromMaterialNav=false;}
    }
    readonly Font groupFont;
    void AddReturn(JsonObject rule)
    {
        listTools.Visible=true;
        headline.ForeColor=ProductStyle.Focus;
        materialId=S(rule["rule_id"]);
        if(dialogPage!=null)ReturnButton();else Add(actions,"返回工作台",OpenPage);
        GroupPicker(page=="versions"?"records":page);
        foreach(var (key,label) in new[]{("records","素材"),("quality","待办"),("missing","缺失")}){
            if(key=="missing"&&page!="missing"&&missingCounts.GetValueOrDefault(materialId)<=0)continue;
            var tab=Add(actions,label,()=>OpenGroup(key,rule),page==key||page=="versions"&&key=="records");
            tab.Enabled=key!="missing"||!collecting;
        }
        if(dialogPage!=null)return;
        if(returnSection=="collect")Add(actions,"返回素材收集",CollectionPage);
        else if(returnSection=="groups")Add(actions,"返回工作台",GroupsPage);
    }
    Action? refreshDiagnostics;
    void Reset(string key,string title)
    {
        if(page.Length>0&&page!=key&&!collecting)status.Text="";
        if(page is "groups" or "open"){
            var selected=S((list.CurrentRow?.Tag as JsonObject)?["rule_id"]);
            ruleViews[page]=(groupFilter,groupState,ruleSort,ruleOffset,rulePageSize,selected);
            if(selected.Length>0)materialId=selected;
        }
        if(page=="collect"){
            savedRun=displayedTask;
            savedRow=list.CurrentRow?.Tag is int index?index:0;
        }
        if(tabs.ContainsKey(key)||IsMaterialDetail(key)||key is "update" or "groups" or "manual" or "preferences" or "settings"){
            if(!IsMaterialDetail(key)||fromMaterialNav)returnSection="";
            else if(section is "collect" or "groups")returnSection=section;
            section=key;
        }
        if(title.StartsWith("素材管理 / "))title=title["素材管理 / ".Length..];
        releasePreviews?.Invoke();releasePreviews=null;list.RowTemplate.Height=Dp(40);
        displayedTask=null;subpage.Visible=false;while(subpage.Controls.Count>0)subpage.Controls[0].Dispose();
        content.Visible=true;page=key;refreshDiagnostics?.Invoke();UpdateStop();groupFilter="";groupState=0;ruleOffset=0;rulePageSize=50;
        ruleSort=0;restoreRule="";
        if(ruleViews.TryGetValue(key,out var view))
            (groupFilter,groupState,ruleSort,ruleOffset,rulePageSize,restoreRule)=view;
        rulePrev=ruleNext=null;ruleCount=null;while(rulePager.Controls.Count>0)rulePager.Controls[0].Dispose();
        rulePager.Visible=false;detail.Parent!.Visible=key is not ("groups" or "open");headline.Text=title;headline.ForeColor=Ink;headline.AutoEllipsis=true;headline.UseMnemonic=false;
        summary.Text="";
        
        versionPager.Visible=false;
        while(versionPager.Controls.Count>0)versionPager.Controls[0].Dispose();
        groupProgress.Clear();groupCounts.Clear();scopeBar=null;refreshScope=null;
        listTools.Visible=false;
        while(listTools.Controls.Count>0)listTools.Controls[0].Dispose();
        while(actions.Controls.Count>0)actions.Controls[0].Dispose();
        loading=true;list.Rows.Clear();list.Columns.Clear();rows.Clear();loading=false;detail.Clear();
    }
    void ShowSubpage(Control control){content.Visible=false;subpage.Controls.Add(control);control.Dock=DockStyle.Fill;subpage.Visible=true;subpage.BringToFront();ResizeRegions();}
    void Columns(params (string title,int weight)[] cols){list.Columns.Clear();foreach(var c in cols)list.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=c.title,FillWeight=c.weight,SortMode=DataGridViewColumnSortMode.Automatic,MinimumWidth=70});}
    void Info(params (string title,string value)[] items){loading=true;list.Rows.Clear();Columns(("检查项目",35),("当前状态",65));foreach(var i in items)list.Rows.Add(i.title,i.value);loading=false;}
    void ShowDetail(){if(page=="versions"){if(!loading)detail.Text=list.CurrentRow?.Tag is JsonObject v?VersionDetail(v):"";return;}if(page=="collect"&&displayedTask!=null&&lastTaskProgress!=null){if(!loading&&list.CurrentRow?.Tag is int index&&index>0&&index<=Arr(lastTaskProgress["task"]?["snapshot"]?["rules"]).Count)detail.Text=TaskTotals(lastTaskProgress)+"\r\n"+TaskLine(lastTaskProgress)+"\r\n"+RuleDetail(lastTaskProgress,index);return;}if(page!="groups"&&page!="open"&&page!="collect")return;var r=list.CurrentRow?.Tag as JsonObject;if(r==null){detail.Clear();return;}detail.Text="保存目录："+S(r["destination"])+"\r\n素材类型："+Kinds(r)+"    按发送者分类："+(B(r["by_sender"])?"是":"否")+"\r\n日期范围："+(S(r["start_date"])==""?"不限":S(r["start_date"]))+" 至 "+(S(r["end_date"])==""?"不限":S(r["end_date"]))+"\r\n图片："+Quality(r["media_policy"]?["image"])+"    视频："+Quality(r["media_policy"]?["video"]);}
    static string Kinds(JsonObject r)=>r["kinds"] is JsonArray a?string.Join("、",a.Select(n=>S(n) switch {"image"=>"图片","video"=>"视频","file"=>"文件",_=>"未知"})):"未知";
    static string S(JsonNode? n)=>n?.GetValue<string>()??"";
    static string AssetState(string s)=>s switch {"no_backup"=>"没有内部备份，请尝试从微信重新收集","present"=>"文件完整","missing"=>"文件不存在","changed"=>"内容已变化","unavailable"=>"目录或文件不可访问","outside_current_root"=>"位于历史保存目录","restored"=>"已恢复","already_present"=>"文件已存在","recollected_exact"=>"已重新取得相同素材","source_unavailable_or_different"=>"源素材不可用或内容/品质不一致，历史记录保留","ready"=>"可整理","unchanged"=>"无需变化","target_conflict"=>"新路径冲突","unknown_publication"=>"历史保存状态未知","copied_verified"=>"已复制并核验","rolled_back"=>"旧绑定已恢复","cancelled"=>"已取消","pending"=>"等待处理","unknown_source_metadata"=>"缺少原始信息","outside_historical_roots"=>"历史路径无法确认",_=>s};
    static string AssetQuality(JsonNode? n)=>S(n) switch {
        "image_mid_wxgf_rgb_png"=>"普通图 · PNG 无损保存解码画面",
        "image_mid_cache_decoded"=>"普通图 · 本地缓存",
        "image_peer_original_verified"=>"同群同源原图档 · 未确认发送端原件",
        "video_peer_raw_hd_verified"=>"同群同源原视频 · 已核对且短边至少 1080",
        "image_original_message_verified"=>"原图档 · 与消息源摘要相符",
        "image_source_file_verified"=>"同群图片文件 · 与消息源摘要相符",
        "video_source_file_hd_verified"=>"同群视频文件 · 源摘要相符且短边至少 1080",
        "video_raw_hd_verified"=>"微信原视频档 · 已核对且短边至少 1080",
        "manual_image"=>"人工确认图片 · 未认证原件",
        "manual_video"=>"人工确认视频 · 未认证原件",
        "image_original_tier_decoded"=>"原图档 · 未确认发送端原件",
        "image_thumbnail_decoded"=>"缩略图",
        "video_cache_decoded"=>"本地视频",
        "video_raw_message_verified"=>"微信原视频档 · 已核对消息",
        "attachment_message_md5_size"=>"附件 · 已核对大小和摘要",
        "attachment_forward_links_verified"=>"合并转发 · 已逐项核对",
        "attachment_forward_reference_verified"=>"合并转发 · 已核对同群原附件",
        "image_forward_record_verified"=>"合并转发图片 · 已核对大小和摘要",
        "video_forward_record_verified"=>"合并转发视频 · 已核对大小和摘要",
        "file_forward_record_verified"=>"合并转发文件 · 已核对大小和摘要",
        ""=>"未记录",_=>"其他品质"};
    static string Quality(JsonNode? n)=>S(n) switch {"original_only"=>"严格原图","local_high"=>"原图档优先","confirmed_high_only"=>"仅确认高清","prefer_high"=>"原视频优先","all"=>"全部可用",_=>"未知"};
    static bool B(JsonNode? n)=>n?.GetValue<bool>()??false;
    static int I(JsonNode? n)=>n?.GetValue<int>()??0;
    JsonObject Selected()=>list.CurrentRow?.Tag as JsonObject??throw new InvalidOperationException("请先选择一条群聊规则。");
    static object Key(JsonObject r)=>new {rule_id=S(r["rule_id"]),revision=I(r["revision"])};
    bool ConfirmVideoHandled(string group,JsonObject[] videos,bool restore){
        var action=restore?"恢复为待办":"标记已处理";
        using var box=new Form{Text=action,StartPosition=FormStartPosition.CenterParent,
            ShowInTaskbar=false,MinimizeBox=false,MaximizeBox=false,FormBorderStyle=FormBorderStyle.FixedDialog,
            AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,Padding=new Padding(20,16,20,14)};
        using var heading=new Font("Microsoft YaHei UI",12,FontStyle.Bold);
        var rows=new TableLayoutPanel{AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,ColumnCount=1,
            Location=new Point(20,16),MinimumSize=new Size(394,0),Margin=Padding.Empty};
        Label Line(string text,int gap){
            var line=new Label{Text=text,UseMnemonic=false,AutoSize=true,MaximumSize=new Size(394,0),
                Margin=new Padding(0,0,0,gap)};
            rows.Controls.Add(line);
            return line;
        }
        var count=videos.Length==1?"这条":$"这 {videos.Length} 条";
        Line($"将{count}视频{action}？",10).Font=heading;
        Line(group,4);
        var details=videos.Select(v=>S(v["time"])+"    ·    视频 "+S(v["local_id"])).ToArray();
        if(details.Length<=5)Line(string.Join(Environment.NewLine,details),14);
        else{
            var list=new ListBox{Width=394,Height=140,Margin=new Padding(0,0,0,14),AccessibleName="所选视频"};
            list.Items.AddRange(details);
            rows.Controls.Add(list);
        }
        Line(restore?"恢复后，所选视频会重新计入待办。":"以后收集时不再提醒或自动重试所选视频。",4);
        Line(restore?"不会删除文件或微信消息。":"文件和微信消息都会保留。可在「查看已处理」中恢复待办。",14);
        var bar=new FlowLayoutPanel{FlowDirection=FlowDirection.RightToLeft,WrapContents=false,
            Width=394,Height=44,Margin=Padding.Empty};
        var ok=new Button{Text=action,AutoSize=true,DialogResult=DialogResult.OK};
        var cancel=new Button{Text="取消",AutoSize=true,DialogResult=DialogResult.Cancel};
        bar.Controls.AddRange(new Control[]{ok,cancel});
        rows.Controls.Add(bar);
        box.Controls.Add(rows);
        box.CancelButton=cancel;
        ProductStyle.Apply(box);
        ProductStyle.Button(ok,true);
        box.Shown+=(_,_)=>cancel.Focus();
        return box.ShowDialog(this)==DialogResult.OK;
    }
    bool Confirm(string message,string proceed="确认",string title="微信素材整理",Form? owner=null){
        var previous=status.Text;
        Running(false);
        status.Text="等待确认…";
        try{
            using var box=new Form{Text=title,StartPosition=FormStartPosition.CenterParent,
                ShowInTaskbar=false,MinimizeBox=false,MaximizeBox=false,FormBorderStyle=FormBorderStyle.FixedDialog,
                Size=new Size(480,210),Padding=new Padding(20,20,20,12)};
            var body=new Panel{Dock=DockStyle.Fill,AutoScroll=true,TabStop=false};
            var words=new Label{Text=message.ReplaceLineEndings(),AutoSize=true,UseMnemonic=false,TabStop=false,
                Location=Point.Empty,MaximumSize=new Size(420,0)};
            body.Controls.Add(words);
            var bar=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(46),FlowDirection=FlowDirection.RightToLeft,WrapContents=false};
            var ok=new Button{Text=proceed,AutoSize=true,DialogResult=DialogResult.OK};
            var cancel=new Button{Text="取消",AutoSize=true,DialogResult=DialogResult.Cancel};
            bar.Controls.AddRange(new Control[]{ok,cancel});
            box.Controls.Add(body);box.Controls.Add(bar);box.CancelButton=cancel;
            ProductStyle.Apply(box);ProductStyle.Button(ok,true);
            box.Shown+=(_,_)=>{
                var area=Screen.FromControl(box.Owner??this).WorkingArea;
                var gray=ProductStyle.Dark?Color.FromArgb(36,36,36):Color.FromArgb(245,245,245);
                box.BackColor=body.BackColor=words.BackColor=bar.BackColor=gray;
                box.Padding=new Padding(Dp(20),Dp(20),Dp(20),Dp(12));
                bar.Height=Dp(46);
                int width=Math.Max(Dp(100),box.ClientSize.Width-box.Padding.Horizontal);
                int maximum=Math.Max(Dp(60),Math.Min(Dp(380),area.Height-Dp(175)));
                words.MaximumSize=new Size(width,0);
                if(words.PreferredHeight>maximum)
                    words.MaximumSize=new Size(Math.Max(1,width-SystemInformation.VerticalScrollBarWidth-Dp(6)),0);
                box.ClientSize=new Size(box.ClientSize.Width,box.Padding.Vertical+bar.Height+Dp(18)+Math.Clamp(words.PreferredHeight,Dp(28),maximum));
                ProductStyle.Clamp(box);
                cancel.Focus();
            };
            return box.ShowDialog(owner??this)==DialogResult.OK;
        }finally{status.Text=previous;Running(collecting);}
    }
    async Task<(int code,string text)> Run(string file,IEnumerable<string> args,string? input=null,bool stream=false,bool quiet=false)
    {
        if(!quiet){Running(true);if(!collecting)status.Text="正在处理…";}try {
        var python=Environment.GetEnvironmentVariable("WMF_RESOLVED_PYTHON_EXE");
        if(string.IsNullOrEmpty(python)||!Path.IsPathFullyQualified(python)||!File.Exists(python))
            throw new InvalidOperationException("未取得已验证的 Python 路径。请通过 Quicker 或 OpenProductS4.cmd 打开产品。");
        var psi=new ProcessStartInfo(python){UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=project,RedirectStandardOutput=true,RedirectStandardError=true,RedirectStandardInput=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8,StandardInputEncoding=new UTF8Encoding(false)};
        psi.Environment["PYTHONUTF8"]="1";psi.Environment["PYTHONPATH"]=Path.Combine(project,".r4-product","python-deps");psi.ArgumentList.Add("-B");psi.ArgumentList.Add("-u");psi.ArgumentList.Add(Path.Combine(project,"src",file));
        if (acceptance)
        {
            psi.ArgumentList.Add("--root");
            psi.ArgumentList.Add(Root);
            if (file == "product_service.py") psi.ArgumentList.Add("--acceptance");
        }
        foreach(var a in args)psi.ArgumentList.Add(a);
        using var p=Process.Start(psi)??throw new InvalidOperationException("无法启动 Python 3.12");
        var output=new StringBuilder();var reader=Task.Run(async()=>{while(await p.StandardOutput.ReadLineAsync() is string line){output.AppendLine(line);if(stream)Live(line);}});
        var errors=p.StandardError.ReadToEndAsync();if(input!=null)await p.StandardInput.WriteAsync(input);p.StandardInput.Close();await p.WaitForExitAsync();await reader;var err=await errors;
        if(err.Length>0)Write("子进程有诊断输出，具体状态见本地报告。");if(p.ExitCode!=0&&output.Length==0)throw new InvalidOperationException("后台服务未返回有效结果（退出码 "+p.ExitCode+"），请检查环境及诊断日志。");return(p.ExitCode,output.ToString());
        } finally { if(!quiet){Running(collecting); if(status.Text=="正在处理…"&&!collecting)status.Text="";} }
    }
    async Task<JsonNode?> Bridge(object request)
    {
        var req=JsonSerializer.SerializeToNode(request);if(S(req?["command"]) is "toggle" or "create" or "delete" or "rule_config" or "naming_apply" or "destination_change")changedRules=true;if(S(req?["command"]) is not ("list" or "open" or "open_locations" or "upstream_status" or "records" or "asset_check" or "layout_preview" or "draft_preview" or "reorg_preview" or "quality_overview" or "asset_batch_check"))GuardWrite();
        var command=S(req?["command"]);var before=status.Text;bool show=!collecting&&!progress.Visible;
        bool browsing=command is "list" or "records" or "versions" or "quality_overview" or "asset_missing";
        if(show&&!browsing){Running(true);if(!before.StartsWith("正在"))status.Text="正在处理当前操作…";}
        try{return await Service(new {command="legacy",request});}finally{if(show&&!browsing){Running(collecting);if(status.Text=="正在处理当前操作…")status.Text=before;}}
    }
    async Task<JsonObject[]> ReadRules()=>(await Bridge(new {command="list"}))!.AsArray().Select(node=>node!.AsObject()).ToArray();
    async Task LoadRules(bool render=true){
        var data=await ReadRules();
        rows.Clear();rows.AddRange(data);if(render)RenderRules();
    }
    void BindRulePage(JsonObject[] data){
        RulePaging();rows.AddRange(data);RenderRules();
    }
    void ShowRuleMenu(JsonObject r,int row,int col,Control? anchor=null){
        var menu=new ProductMenu{BackColor=ProductStyle.Canvas,ForeColor=Ink};
        menu.ShowItemToolTips=true;
        void Item(string name,Func<Task> work,bool writes=false){
            var item=menu.Items.Add(name);
            item.Enabled=!writes||!(collecting||preparingCollection);
            if(!item.Enabled)item.ToolTipText=StopHint;
            else if(name=="补扫本群全部历史")item.ToolTipText="按本群规则逐页读取本机可用的全部历史，无固定条数上限，可安全停止。";
            item.Click+=async(_,_)=>await Safe(work);
        }
        if(collecting||preparingCollection){
            var info=menu.Items.Add("以下操作需先安全停止");
            info.Enabled=false;info.ToolTipText=StopHint;
            var hover=new ToolTip{ShowAlways=true};
            ToolStripItem? last=null;
            menu.MouseMove+=(_,e)=>{
                var item=menu.GetItemAt(e.Location);
                if(item==last)return;
                last=item;hover.Hide(menu);
                if(item!=null&&!item.Enabled)hover.Show(StopHint,menu,e.X,e.Y+Dp(22),9000);
            };
            menu.Disposed+=(_,_)=>hover.Dispose();
        }
        if(B(r["enabled"]))Item("补扫本群全部历史",async()=>{
            collectRequest=true;
            try{await CollectionPage();await ExecuteCollection(false,S(r["rule_id"]),true);}
            finally{collectRequest=false;}
        },true);
        if(page=="groups")Item("素材",()=>Records(r));
        Item("迁移目录",()=>Migrate(r),true);

        Item("移除整理…",()=>DeleteRule(r),true);
        menu.DisposeAfterClose();if(anchor!=null){if(anchor is Button trigger){var restore=ProductStyle.AfterMenu(trigger);menu.Closed+=(_,_)=>restore();}menu.Show(anchor,new Point(0,anchor.Height));return;}var rect=list.GetCellDisplayRectangle(col,row,true);menu.ShowCell(list,rect);
    }
    void RenderRules(){string selected=restoreRule.Length>0?restoreRule:S((list.CurrentRow?.Tag as JsonObject)?["rule_id"]);restoreRule="";loading=true;try{
        list.Rows.Clear();list.Columns.Clear();bool groups=page=="groups",open=page=="open";
        void TextCol(string name,int min,int weight){list.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=name,MinimumWidth=Dp(min),FillWeight=weight,SortMode=DataGridViewColumnSortMode.NotSortable});}
        void ButtonCol(string name,string header,int min){list.Columns.Add(new DataGridViewButtonColumn{Name=name,HeaderText=header,MinimumWidth=Dp(min),Width=Dp(min),AutoSizeMode=DataGridViewAutoSizeColumnMode.None,FillWeight=12,FlatStyle=FlatStyle.Flat,SortMode=DataGridViewColumnSortMode.NotSortable});}
        if(groups){ButtonCol("rowToggle","状态",76);TextCol("群聊名称",90,36);TextCol("素材类型",65,18);TextCol("图片／视频品质",90,26);TextCol("保存目录",75,30);ButtonCol("rowLayout","编辑",58);ButtonCol("rowOpen","打开",58);ButtonCol("rowMore","更多",58);}
        else if(open){TextCol("状态",76,12);TextCol("群聊名称",115,30);TextCol("保存目录",150,48);ButtonCol("rowOpen","打开目录",82);ButtonCol("rowRecords","素材",56);ButtonCol("rowQuality","待办",56);if(rows.Any(x=>I(x["missing_count"])>0))ButtonCol("rowMissing","恢复",64);ButtonCol("rowMore","更多",60);}
        else{Columns(("状态",15),("群聊名称",30),("素材类型",25),("图片品质",25),("视频品质",25));}
        if(groups||open){
            list.Columns[0].HeaderText=(groupState switch{1=>"启用",2=>"停用",_=>"状态"})+(ruleSort==3?" ▲":" ▾");
            list.Columns[0].ToolTipText="筛选启用状态或将已启用群聊排在前面";
            ProductStyle.SortHeader(list.Columns[1],"群聊名称",ruleSort==0?1:ruleSort==1?-1:0);
            ProductStyle.SortHeader(list.Columns[groups?4:2],"保存目录",ruleSort==2?1:ruleSort==4?-1:0);
            foreach(int index in new[]{1,groups?4:2})list.Columns[index].ToolTipText="点击切换升序或降序";
        }
        var filtered=rows.Where(r=>!groups&&!open||((groupState!=1||B(r["enabled"]))&&(groupState!=2||!B(r["enabled"]))&&(S(r["display_name"]).Contains(groupFilter,StringComparison.CurrentCultureIgnoreCase)||S(r["destination"]).Contains(groupFilter,StringComparison.CurrentCultureIgnoreCase)||S(r["account"]).Contains(groupFilter,StringComparison.OrdinalIgnoreCase)))).ToArray();
        if(groups||open){filtered=(ruleSort switch {1=>filtered.OrderByDescending(r=>S(r["display_name"]),StringComparer.CurrentCultureIgnoreCase),2=>filtered.OrderBy(r=>S(r["destination"]),StringComparer.OrdinalIgnoreCase),3=>filtered.OrderByDescending(r=>B(r["enabled"])),4=>filtered.OrderByDescending(r=>S(r["destination"]),StringComparer.OrdinalIgnoreCase),_=>filtered.OrderBy(r=>S(r["display_name"]),StringComparer.CurrentCultureIgnoreCase)}).ThenBy(r=>S(r["rule_id"]),StringComparer.Ordinal).ToArray();ruleOffset=Math.Min(ruleOffset,Math.Max(0,(filtered.Length-1)/rulePageSize*rulePageSize));rulePager.Visible=filtered.Length>rulePageSize;if(rulePrev!=null)rulePrev.Enabled=ruleOffset>0;if(ruleNext!=null)ruleNext.Enabled=ruleOffset+rulePageSize<filtered.Length;if(ruleCount!=null)ruleCount.Text=ProductStyle.PageStatus(ruleOffset,rulePageSize,filtered.Length);}
        foreach(var r in (groups||open?filtered.Skip(ruleOffset).Take(rulePageSize):filtered.AsEnumerable())){
            string state=B(r["enabled"])?"已启用":"已停用",name=S(r["display_name"]),kind=Kinds(r),image=Quality(r["media_policy"]?["image"]),video=Quality(r["media_policy"]?["video"]),path=S(r["destination"]);
            object[] vals=groups?new object[]{state,name,kind,image+"／"+video,path,"编辑","打开","更多"}:open?new object[]{B(r["unavailable"])?"目录不可用":state,name,path,"打开",r["material_count"]?.ToString()??"—",r["pending_count"]?.ToString()??"查看","更多"}:new object[]{state,name,kind,image,video};
            bool recovery=open&&list.Columns.Contains("rowMissing");
            if(recovery)vals=vals.Take(6).Concat(new object[]{I(r["missing_count"])>0?"恢复 "+I(r["missing_count"]):"","更多"}).ToArray();
            int idx=list.Rows.Add(vals);var row=list.Rows[idx];row.Tag=r;
            if(recovery&&I(r["missing_count"])==0)row.Cells[6]=new DataGridViewTextBoxCell{Value=""};row.Cells[1].Style.Font=groupFont;row.Cells[1].Style.ForeColor=ProductStyle.Focus;foreach(DataGridViewCell cell in row.Cells)cell.ToolTipText=Convert.ToString(cell.Value)??"";if(groups){row.Cells[0].ToolTipText="点击"+(B(r["enabled"])?"停用":"启用")+"该群聊";row.Cells[3].ToolTipText="图片："+image+"；视频："+video;}
        }
        if(list.Rows.Count>0){var match=list.Rows.Cast<DataGridViewRow>().FirstOrDefault(x=>S((x.Tag as JsonObject)?["rule_id"])==selected);list.CurrentCell=(match??list.Rows[0]).Cells[0];}summary.Text=$"本页 {list.Rows.Count} · 匹配 {filtered.Length} / {rows.Count} 条规则 · 已启用 {rows.Count(r=>B(r["enabled"]))} 条";
    }finally{loading=false;ResizeRegions();ShowDetail();ApplyTaskControls();}}
    async Task<JsonNode?> Service(object request){var r=await Run("product_service.py",Array.Empty<string>(),JsonSerializer.Serialize(request),quiet:true);var j=JsonNode.Parse(r.text);if(r.code!=0||S(j?["status"])!="OK")throw new InvalidOperationException(S(j?["reason"]));return j?["data"];}
    async Task RestoreTasks(){try{await Service(new {command="recover"});}catch(Exception){var list=(await Service(new {command="tasks"}))!.AsArray();var live=list.FirstOrDefault(n=>S(n?["state"]) is "queued" or "running" or "cancel_requested");if(live!=null){activeRun=S(live["id"]);collecting=attached=true;status.Text="已接管未结束的收集任务";}else status.Text="运行环境有其他操作，请检查后再执行。";}}
    async Task PollTask(){if(polling||!collecting||activeRun==null)return;polling=true;string id=activeRun;try{if(attached){try{await Service(new {command="recover"});}catch(Exception){}}var item=await ReadTaskProgress(id,eventCursor);if(id!=activeRun||item==null)return;eventCursor=item["next_seq"]?.GetValue<long>()??eventCursor;RenderTaskProgress(item);string state=S(item["task"]?["state"]);if(attached&&state is not ("queued" or "running" or "cancel_requested")){if((state is "partial" or "completed")&&S(item["task"]?["snapshot"]?["mode"]) is not ("normal" or "foreground_pending"))askReviewPending=true;attached=collecting=false;activeRun=null;Running(false);ApplyTaskControls();await RefreshCounts();}}catch(Exception){if(id==activeRun)taskStatus.Text="任务进度暂无法读取，正在重试";}finally{polling=false;}}

    Task<bool> ShowCollectionReview(string prompt,string details,string proceed,string[] groups)
    {
        if(answer!=null)throw new InvalidOperationException("请先完成当前选择。");
        using var dialog=new Form{Text="确认收集范围",StartPosition=FormStartPosition.CenterParent,
            ShowInTaskbar=false,Font=Font,Size=new Size(Dp(580),Dp(246+26*Math.Clamp(groups.Length,1,6))),MinimumSize=new Size(Dp(500),Dp(245)),Padding=new Padding(Dp(18))};
        var message=new Label{Text=prompt,UseMnemonic=false,Dock=DockStyle.Top,AutoSize=true,Padding=new Padding(0,0,0,Dp(14))};
        void FitPrompt()=>message.MaximumSize=new Size(Math.Max(Dp(200),dialog.ClientSize.Width-dialog.Padding.Horizontal),0);
        dialog.Resize+=(_,_)=>FitPrompt();FitPrompt();
        var names=new Panel{Dock=DockStyle.Fill,AutoScroll=true};
        var list=new Label{AutoSize=true,UseMnemonic=false,Text=string.Join("\r\n",groups.Select((name,i)=>$"{i+1}.   {name}"))};
        names.Controls.Add(list);
        names.Resize+=(_,_)=>list.MaximumSize=new Size(Math.Max(1,names.ClientSize.Width-SystemInformation.VerticalScrollBarWidth),0);
        var scope=new MessageBody{Dock=DockStyle.Fill,Text=details.ReplaceLineEndings("\r\n"),Visible=false};
        var toggle=new Button{Text="查看详情",Width=Dp(110),Height=Dp(38)};
        toggle.Click+=(_,_)=>{
            bool expand=!scope.Visible;
            names.Visible=!expand;scope.Visible=expand;
            toggle.Text=expand?"返回摘要":"查看详情";
            if(expand){scope.AutoScrollPosition=Point.Empty;}
        };
        var buttons=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(58),FlowDirection=FlowDirection.RightToLeft,Padding=new Padding(0,Dp(10),0,0)};
        var start=new Button{Text=proceed,DialogResult=DialogResult.OK,Width=Math.Max(Dp(140),TextRenderer.MeasureText(proceed,Font).Width+Dp(22)),Height=Dp(38)};
        var cancel=new Button{Text="取消",DialogResult=DialogResult.Cancel,Width=Dp(100),Height=Dp(38)};
        buttons.Controls.AddRange(new Control[]{start,cancel,toggle});
        dialog.Controls.AddRange(new Control[]{scope,names,message,buttons});
        dialog.CancelButton=cancel;
        ProductStyle.Apply(dialog);ProductStyle.Button(start,true);
        dialog.Shown+=(_,_)=>cancel.Focus();
        answer=dialog;
        try{return Task.FromResult(dialog.ShowDialog(this)==DialogResult.OK);}
        finally{answer=null;}
    }
    sealed record ScopePrefs(string Mode,string[]? Last,string[] Fixed,string? Click="collect",bool? Notify=true,bool? Silent=false);
    string ScopeFile=>Path.Combine(acceptance?Root:Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"WeChatMaterialFiling","collection-scope.json");
    static string ModeTitle(string mode)=>mode switch{"fixed"=>"固定群聊","all"=>"全部启用",_=>"跟随勾选"};
    bool SilentCollectPreferred()=>ReadScope().Silent==true;
    ScopePrefs ReadScope(){
        if(!File.Exists(ScopeFile))return new("last",null,Array.Empty<string>());
        try{
            var value=JsonSerializer.Deserialize<ScopePrefs>(File.ReadAllText(ScopeFile));
            if(value!=null&&value.Mode is ("last" or "all" or "fixed")&&value.Fixed!=null&&(value.Last!=null||value.Click!=null||value.Notify!=null||value.Silent!=null))return value;
        }catch(Exception){}
        status.Text="无法读取收集范围，请重新设置。";
        return new("last",Array.Empty<string>(),Array.Empty<string>());
    }
    void WriteScope(ScopePrefs prefs){
        Directory.CreateDirectory(Path.GetDirectoryName(ScopeFile)!);
        var temp=ScopeFile+"."+Guid.NewGuid().ToString("N");
        File.WriteAllText(temp,JsonSerializer.Serialize(prefs));File.Move(temp,ScopeFile,true);
    }
    async Task QuickCollect(){
        if(collecting){await CollectionPage();return;}
        await CollectionPage();
        var pref=ReadScope();
        var enabled=rows.Where(r=>B(r["enabled"])).Select(r=>S(r["rule_id"])).ToArray();
        string[] selected=pref.Mode switch{"all"=>enabled,"fixed"=>enabled.Intersect(pref.Fixed).ToArray(),_=>checkedGroups?.ToArray()??Array.Empty<string>()};
        if(selected.Length==0){
            Show();WindowState=FormWindowState.Normal;
            if(rows.Count==0){
                Activate();
                summary.Text="请先新增群聊，选择微信账号、群聊和素材保存目录。";
                status.Text="保存后勾选群聊，再点击「收集新素材」。本次不会自动收集。";
                if(Confirm("还没有设置收集群聊。\n\n1. 选择微信账号和群聊。\n2. 选择素材保存目录，核对规则并保存。\n3. 回到工作台，勾选群聊后点击「收集新素材」。\n\n现在新增群聊吗？")){
                    pendingRoute=null;
                    await CreateRule();
                    await CollectionPage();
                }
            }else status.Text="没有选中可收集的群聊，请检查默认范围。";
            return;
        }
        if(pref.Mode!="last"&&scopeBar!=null){
            status.Text="Quicker 范围："+ModeTitle(pref.Mode);
        }
        collectRequest=true;
        try{await ExecuteCollection(false,quickIds:selected);}finally{collectRequest=false;}
    }
    Task SettingsPage(){
        Reset("settings","设置与维护");
        var panel=new StableFlow{FlowDirection=FlowDirection.TopDown,WrapContents=false,AutoScroll=true};
        void Section(string title,string help,params (string name,Func<Task> run)[] items){
            panel.Controls.Add(new Label{Text=title,Font=new Font(Font,FontStyle.Bold),AutoSize=true,Margin=new Padding(12,18,0,6)});
            panel.Controls.Add(new Label{Text=help,AutoSize=true,MaximumSize=new Size(Dp(580),0),Margin=new Padding(12,0,0,6)});
            var tools=new StableFlow{AutoSize=true,Margin=new Padding(8,0,0,4)};
            foreach(var item in items)Add(tools,item.name,item.run);
            panel.Controls.Add(tools);
        }
        Section("收集设置","Quicker 左键 · "+ModeTitle(ReadScope().Mode)+"    默认规则用于新增群聊。",
            ("左键功能与收集范围",Preferences),("默认规则",EditDefaults));
        panel.Controls.Add(new Label{Text="收录范围与自动排除",Font=new Font(Font,FontStyle.Bold),AutoSize=true,Margin=new Padding(12,18,0,6)});
        panel.Controls.Add(new Label{Text="仅收录各群已勾选的素材类型（图片、视频、文件，含合并转发内已核验媒体），同群相同内容按首次收录自动去重，跨群独立保存。\r\n以下消息会自动跳过或排除，不进入素材库也不计入待办：纯文字、语音、表情包、系统提示、网页/公众号链接、小程序、视频号卡片、群接龙、纯文本群公告及纯文字合并转发。",AutoSize=true,MaximumSize=new Size(Dp(580),0),Margin=new Padding(12,0,0,6)});
        var backupFile=Path.Combine(Root,"data","internal-backup.txt");
        var flag=File.Exists(backupFile)?File.ReadAllText(backupFile).Trim():"off";
        bool backup=flag=="on";
        Task ToggleBackup(){
            GuardWrite();
            var current=File.Exists(backupFile)?File.ReadAllText(backupFile).Trim():"off";
            if(current!=flag)throw new InvalidOperationException("设置已变化，请重新打开设置页。");
            if(!Confirm(backup?"今后新素材只保存在收集目录。若文件丢失且微信原件不可用，将无法恢复。已有文件和备份保持原样。":"今后新素材会在本机额外保存一份，用于恢复缺失文件。会增加磁盘占用，已有素材不会补做备份。",backup?"关闭备份":"开启备份","内部备份"))return Task.CompletedTask;
            Directory.CreateDirectory(Path.GetDirectoryName(backupFile)!);
            var temp=backupFile+"."+Guid.NewGuid().ToString("N")+".tmp";
            try{File.WriteAllText(temp,backup?"off":"on");File.Move(temp,backupFile,true);}
            finally{if(File.Exists(temp))File.Delete(temp);}
            return SettingsPage();
        }
        Section("素材存储 · 内部备份"+(backup?"已开启":flag=="off"?"已关闭":"设置异常"),
            backup?"新素材在收集目录和内部归档各保存一份。关闭后仍保留已有备份。":"新素材只保存在收集目录。文件丢失后可尝试从微信重新收集，过期或被删除的原件可能无法恢复。已有归档保留。",
            (backup?"关闭内部备份":"开启内部备份",ToggleBackup),
            ("查看内部归档",()=>{OpenFolder(Path.Combine(Root,"work","configured-pilot","archive"));return Task.CompletedTask;}));
        Section("高级维护","无法启动收集或读取微信时，可在这里检查环境和组件。",
            ("环境维护",()=>OpenDialogPage("环境维护",d=>d.EnvironmentPage())),("微信读取组件",()=>OpenDialogPage("微信读取组件",d=>d.UpdatePage())));
        Section($"程序版本 · v{AppVersion}","检查 GitHub 是否有新版发布。仅查看版本说明，不会自动覆盖当前程序。",
            ("检查程序更新",CheckAppUpdate));
        ProductStyle.Apply(panel);ShowSubpage(panel);return Task.CompletedTask;
    }
    async Task CheckAppUpdate(){
        status.Text="正在检查程序更新…";
        try{
            using var client=new HttpClient{Timeout=TimeSpan.FromSeconds(15)};
            client.DefaultRequestHeaders.UserAgent.ParseAdd("WMF-App/"+AppVersion);
            client.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
            using var resp=await client.GetAsync($"https://api.github.com/repos/{ReleaseRepo}/releases/latest");
            if(!resp.IsSuccessStatusCode)throw new InvalidOperationException($"HTTP {(int)resp.StatusCode}");
            var doc=JsonNode.Parse(await resp.Content.ReadAsStringAsync());
            var tag=S(doc?["tag_name"]).Trim();
            var html=S(doc?["html_url"]).Trim();
            var body=S(doc?["body"]).Trim();
            var cleanTag=tag.StartsWith("v",StringComparison.OrdinalIgnoreCase)?tag[1..]:tag;
            if(!System.Version.TryParse(cleanTag,out var remote)||!System.Version.TryParse(AppVersion,out var local))
                throw new InvalidOperationException("远端版本号格式异常");
            status.Text="";
            if(remote<=local){
                ProductNotice.Show(this,$"当前已是最新版本（v{AppVersion}）。\r\n最新公开版本：{tag}","检查程序更新");
                return;
            }
            var notes=body.Length==0?"（无更新摘要）":body.Length>500?body[..500]+"…":body;
            var msg=$"发现新版本 {tag}（当前 v{AppVersion}）\r\n\r\n更新内容：\r\n{notes}\r\n\r\n是否打开 GitHub 发布页查看并获取新版动作？";
            if(Confirm(msg,"打开发布页","检查程序更新")){
                if(Uri.TryCreate(html,UriKind.Absolute,out var uri)&&uri.Scheme=="https"&&uri.Host=="github.com"&&
                   uri.AbsolutePath.StartsWith("/"+ReleaseRepo+"/",StringComparison.OrdinalIgnoreCase))
                    Process.Start(new ProcessStartInfo(uri.AbsoluteUri){UseShellExecute=true});
            }
        }catch(Exception ex){
            status.Text="程序更新检查失败";
            ProductNotice.Show(this,"检查程序更新失败，请检查网络连接或稍后重试。\r\n详情："+ex.Message,"检查程序更新");
        }
    }
    async Task Preferences(){
        if(dialogPage==null){
            if(page=="")await CollectionPage();
            await OpenDialogPage("Quicker 左键功能与收集范围",d=>d.Preferences());return;
        }
        var enabled=(await ReadRules()).Where(r=>B(r["enabled"])).ToArray();
        var prefs=ReadScope();
        Reset("preferences","Quicker · 左键功能与收集范围");
        var clicks=new[]{"collect","home","open","environment","update"};
        var click=new ChoiceBox{Width=Dp(190),AccessibleName="左键功能"};
        click.Items.AddRange(new object[]{"左键 · 收集新素材","左键 · 打开主界面","左键 · 查找群聊","左键 · 环境维护","左键 · 微信读取组件"});
        int index=Array.IndexOf(clicks,prefs.Click??"collect");
        click.SelectedIndex=index>=0?index:1;
        actions.Controls.Add(click);
        var mode=new ChoiceBox{Width=Dp(206)};
        mode.Items.AddRange(new object[]{"跟随上次勾选","固定指定群聊","全部启用的群聊"});
        mode.SelectedIndex=prefs.Mode=="fixed"?1:prefs.Mode=="all"?2:0;
        actions.Controls.Add(mode);
        var checks=new BufferedGrid{Dock=DockStyle.Fill,AllowUserToAddRows=false,AllowUserToDeleteRows=false,RowHeadersVisible=false,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
        checks.Columns.Add(new DataGridViewCheckBoxColumn{HeaderText="收集",Width=Dp(76),AutoSizeMode=DataGridViewAutoSizeColumnMode.None});
        foreach(var title in new[]{"群聊名称","微信账号","保存根目录"})checks.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=title,ReadOnly=true});
        foreach(DataGridViewColumn col in checks.Columns)col.SortMode=DataGridViewColumnSortMode.NotSortable;
        ProductStyle.Grid(checks);
        var draft=prefs.Fixed.ToHashSet(StringComparer.Ordinal);
        foreach(var r in enabled)checks.Rows.Add(false,S(r["display_name"]),AccountName(r),S(r["destination"]));
        var selectFixed=new Button{AutoSize=true};
        actions.Controls.Add(selectFixed);
        var silentCheck=new ThemeCheck{Text="左键收集时最小化后台运行",AutoSize=true,Checked=prefs.Silent==true,Margin=new Padding(Dp(10),Dp(8),Dp(6),0)};
        actions.Controls.Add(silentCheck);
        var notifyCheck=new ThemeCheck{Text="静默收集完成后显示结果气泡",AutoSize=true,Checked=prefs.Notify!=false,Margin=new Padding(Dp(10),Dp(8),Dp(6),0)};
        actions.Controls.Add(notifyCheck);
        void FixedCaption()=>selectFixed.Text=enabled.All(x=>draft.Contains(S(x["rule_id"])))?"取消全选":"全选当前群聊";
        selectFixed.Click+=(_,_)=>{
            bool clear=enabled.All(x=>draft.Contains(S(x["rule_id"])));
            draft.Clear();
            if(!clear)foreach(var rule in enabled)draft.Add(S(rule["rule_id"]));
            RefreshMode();
        };
        void RefreshMode(){
            selectFixed.Visible=mode.SelectedIndex==1;
            FixedCaption();
            checks.Columns[0].ReadOnly=mode.SelectedIndex!=1;
            for(int i=0;i<enabled.Length;i++){
                var id=S(enabled[i]["rule_id"]);
                checks.Rows[i].Cells[0].Value=mode.SelectedIndex switch{1=>draft.Contains(id),2=>true,_=>prefs.Last?.Contains(id)??true};
            }
            summary.Text=mode.SelectedIndex switch{1=>"勾选要固定收集的群聊，保存后生效。",2=>"包含今后新增并启用的群聊。",_=>"跟随工作台的勾选。要修改范围，请在工作台勾选群聊。"};
        }
        checks.CurrentCellDirtyStateChanged+=(_,_)=>{
            if(mode.SelectedIndex!=1||!checks.IsCurrentCellDirty||checks.CurrentCell?.ColumnIndex!=0)return;
            checks.CommitEdit(DataGridViewDataErrorContexts.Commit);
            var id=S(enabled[checks.CurrentCell.RowIndex]["rule_id"]);
            if(checks.CurrentCell.Value is true)draft.Add(id);else draft.Remove(id);
            FixedCaption();
        };
        mode.SelectedIndexChanged+=(_,_)=>RefreshMode();RefreshMode();
        Add(actions,"保存",async()=>{
            var fixedIds=mode.SelectedIndex==1?enabled.Select(r=>S(r["rule_id"])).Where(draft.Contains).ToArray():prefs.Fixed;
            if(mode.SelectedIndex==1&&fixedIds.Length==0){status.Text="请至少勾选一个固定群聊。";return;}
            WriteScope(new(new[]{"last","fixed","all"}[mode.SelectedIndex],prefs.Last??(enabled.Length==0?null:enabled.Select(r=>S(r["rule_id"])).ToArray()),fixedIds,clicks[click.SelectedIndex],notifyCheck.Checked,silentCheck.Checked));
            changedRules=true;await Task.Yield();BeginInvoke(new Action(Close));
        },true);
        ReturnButton();ShowSubpage(checks);
    }
    const string StopHint="请先点击右上角的「安全停止」，等待任务结束后再操作。";
    // Disabled controls do not receive MouseEnter. Hit-test from the form
    // so locked actions can still explain why they are unavailable.
    protected override bool ProcessDialogKey(Keys keyData){
        bool handled=base.ProcessDialogKey(keyData);
        if((keyData&Keys.KeyCode)==Keys.Tab)ProductStyle.KeyboardFocus(ActiveControl);
        return handled;
    }
    void SetupLockHints(){
        var tip=new ToolTip{ShowAlways=true};
        var clock=new System.Windows.Forms.Timer{Interval=150};
        Control? previous=null;
        int ticks=0;
        clock.Tick+=(_,_)=>{
            Control? hit=null;
            if(Visible && ContainsFocus && (collecting||preparingCollection)){
                var point=Cursor.Position;
                Control? current=this;
                while(current!=null){
                    if((current is Button && !current.Enabled && current.Tag is not "safe-stop")
                       ||current is CheckBox && scopeBar!=null && scopeBar.Contains(current)){
                        hit=current;break;
                    }
                    current=current.GetChildAtPoint(current.PointToClient(point),GetChildAtPointSkip.Invisible);
                }
            }
            if(previous!=hit){tip.Hide(this);previous=hit;ticks=0;}
            if(hit==null){if(!collecting&&!preparingCollection)clock.Stop();return;}
            if(++ticks!=2)return;
            var pos=PointToClient(Cursor.Position);
            var label=hit.Text=="编辑"?"收集中暂不能编辑规则。":"收集中暂不能更改设置或启动其他任务。";
            tip.Show(label+Environment.NewLine+StopHint,this,Math.Max(0,Math.Min(pos.X,ClientSize.Width-Dp(400))),pos.Y+Dp(20),10000);
        };
        startLockHints=()=>{if(!clock.Enabled)clock.Start();};
        Disposed+=(_,_)=>{clock.Dispose();tip.Dispose();};
    }
    Action? startLockHints;
    void LockScope(){
        if(collecting||preparingCollection)startLockHints?.Invoke();
        if(scopeBar==null)return;
        bool locked=busy||preparingCollection||collecting;
        foreach(Control row in scopeBar.Controls)foreach(Control c in row.Controls){
            if(c is CheckBox check){
                bool wantAuto=!locked&&check.Tag is string rid&&rows.Any(r=>S(r["rule_id"])==rid&&B(r["enabled"]));
                if(check.AutoCheck!=wantAuto)check.AutoCheck=wantAuto;
            }
            if(c is Panel panel)foreach(Control child in panel.Controls)if(child is Button action){
                // Only editing mutates the active rule. Directory and menu
                // access remain available while the worker holds its lock.
                bool wantEn=action.Name is "openGroup" or "groupMenu" ||
                    (action.Name=="editGroup"?!locked:!busy&&!preparingCollection);
                if(action.Enabled!=wantEn)action.Enabled=wantEn;
            }
            if(c is Button button){bool wantEn=!locked;if(button.Enabled!=wantEn)button.Enabled=wantEn;}
        }
    }
    sealed class GroupSummaryLabel:Label{
        protected override void OnPaint(PaintEventArgs e){
            if(Text.EndsWith("▲")||Text.EndsWith("▼")){
                ProductStyle.DrawSort(e.Graphics,Rectangle.FromLTRB(Padding.Left,0,Width,Height),Font,ForeColor,
                    Text.Split(' ')[0],DeviceDpi,Text.EndsWith(" ▲")?SortOrder.Ascending:Text.EndsWith(" ▼")?SortOrder.Descending:SortOrder.None);
                return;
            }
            TextRenderer.DrawText(e.Graphics,Text,Font,Rectangle.FromLTRB(Padding.Left,0,Width,Height),ForeColor,
                TextFormatFlags.NoPrefix|TextFormatFlags.HorizontalCenter|TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine|TextFormatFlags.EndEllipsis);
        }
    }
    Action? refreshScope;
    readonly Dictionary<string,Action<JsonObject>> groupCounts=new();
    async Task RefreshCounts(){
        if(page!="collect"||scopeBar==null||scopeBar.IsDisposed)return;
        var original=scopeBar;
        try{
            var data=await Service(new {command="legacy",request=new {command="list",library=true}});
            if(scopeBar!=original||original.IsDisposed||collecting)return;
            foreach(var row in Arr(data))if(row is JsonObject r&&groupCounts.TryGetValue(S(r["rule_id"]),out var update))update(r);
            refreshScope?.Invoke();
        }catch(Exception){status.Text+=" · 数量暂未刷新，请重新打开工作台";}
    }
    void GroupScope(JsonObject[] rules){
        groupCounts.Clear();
        var ids=rules.Where(r=>B(r["enabled"])).Select(r=>S(r["rule_id"])).ToHashSet(StringComparer.Ordinal);
        var prefs=ReadScope();
        checkedGroups=prefs.Last==null?new(ids):new(prefs.Last);
        checkedGroups.IntersectWith(ids);
        if(rules.Length==0){Info(("工作台","请点击上方「新增群聊」"));return;}
        var chosen=checkedGroups;
        var bar=new StableFlow{AutoSize=false,AutoScroll=true,WrapContents=false,FlowDirection=FlowDirection.TopDown,Margin=Padding.Empty};
        scopeBar=bar;
        var measuredRows=new List<(Panel cells,Label caption)>();
        var all=new ThemeCheck{Text="全选",AutoCheck=false,AutoSize=true,MinimumSize=new Size(Dp(68),Dp(38)),Margin=new Padding(Dp(5),3,Dp(8),3)};
        var count=new Label{AutoSize=true,MinimumSize=new Size(0,Dp(38)),TextAlign=ContentAlignment.MiddleCenter,Margin=new Padding(Dp(4),3,Dp(8),3)};
        var head=new StableFlow{Height=Dp(50),Margin=Padding.Empty,WrapContents=true,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink};
        head.Controls.Add(all);head.Controls.Add(count);
        var filter=new AntdUI.Input{Name="groupSearch",Width=Dp(170),Height=Dp(38),AllowClear=true,PlaceholderText="搜索群聊、账号或目录"};
        head.Controls.Add(filter);
        var subset=new ChoiceBox{Width=Dp(120),Height=Dp(38),AccessibleName="筛选群聊"};
        subset.Items.AddRange(new object[]{"全部群聊","已勾选","有待办","暂无素材"});
        if(rules.Any(r=>I(r["missing_count"])>0))subset.Items.Add("文件缺失");
        if(rules.Any(r=>!B(r["enabled"])))subset.Items.Add("已停用");
        subset.SelectedIndex=0;head.Controls.Add(subset);
        var host=new Panel();
        bar.Dock=DockStyle.Fill;head.Dock=DockStyle.Top;
        var band=new Panel{Dock=DockStyle.Top,Height=Dp(36)};
        host.Controls.AddRange(new Control[]{bar,band,head});
        bool showMissing=rules.Any(r=>I(r["missing_count"])>0);
        var header=new Panel{Tag="reading",BackColor=ProductStyle.Surface,Font=new Font(Font,FontStyle.Bold),Height=Dp(36),Margin=Padding.Empty,Padding=new Padding(6,0,6,0)};
        band.Controls.Add(header);
        void AlignHeader()=>header.Left=bar.AutoScrollPosition.X;
        bar.Scroll+=(_,_)=>AlignHeader();
        bar.Layout+=(_,_)=>AlignHeader();
        GroupSummaryLabel Cell(string text,int width,Panel parent){
            var label=new GroupSummaryLabel{Text=text,UseMnemonic=false,Dock=DockStyle.Right,Width=Dp(width),
                TextAlign=ContentAlignment.MiddleLeft,AutoEllipsis=true};
            parent.Controls.Add(label);return label;
        }
        var groupTitle=new GroupSummaryLabel{Text="群聊名称",Dock=DockStyle.Fill,Padding=new Padding(Dp(29),0,0,0)};
        header.Controls.Add(groupTitle);
        var typeTitle=Cell("素材类型",176,header);collectionTips.SetToolTip(typeTitle,"悬停下方类型查看各群的品质偏好");
        var matTitle=Cell("素材",68,header);var todoTitle=Cell("待办",64,header);
        if(showMissing)Cell("缺失",65,header);
        Cell("收集目录",104,header);Cell("编辑",56,header);Cell("更多",56,header);
        var entries=new List<(Panel row,string text,JsonObject rule)>();
        var boxes=new List<CheckBox>();bool syncing=false;
        int order=0;
        bool Matches(JsonObject r)=>subset.SelectedValue?.ToString() switch{
            "已勾选"=>chosen.Contains(S(r["rule_id"])),"有待办"=>I(r["pending_count"])>0,"暂无素材"=>I(r["material_count"])==0,
            "文件缺失"=>I(r["missing_count"])>0,"已停用"=>!B(r["enabled"]),_=>true};
        bool ShownEntry((Panel row,string text,JsonObject rule) e)=>Matches(e.rule)&&e.text.Contains(filter.Text.Trim(),StringComparison.CurrentCultureIgnoreCase);
        void Sync(){
            syncing=true;
            var visible=entries.Where(ShownEntry).Select(x=>S(x.rule["rule_id"])).ToHashSet();
            int n=visible.Count(chosen.Contains);
            all.CheckState=n==visible.Count&&n>0?CheckState.Checked:n==0?CheckState.Unchecked:CheckState.Indeterminate;
            all.Enabled=visible.Count>0;
            count.Text=visible.Count==rules.Length?$"已选 {chosen.Count} / {rules.Length} 群":$"已选 {chosen.Count} · 隐藏 {chosen.Count-n}";
            collectionTips.SetToolTip(count,$"显示 {visible.Count} 群，已勾选 {n} 群，另有 {chosen.Count-n} 个已选群被隐藏。");
            foreach(var box in boxes)box.Checked=chosen.Contains((string)box.Tag!);
            syncing=false;
        }
        void Arrange(){
            if(bar.IsDisposed)return;
            bar.SuspendLayout();
            var sorted=order switch{
                1=>entries.OrderBy(e=>S(e.rule["display_name"]),StringComparer.CurrentCultureIgnoreCase),
                -1=>entries.OrderByDescending(e=>S(e.rule["display_name"]),StringComparer.CurrentCultureIgnoreCase),
                -2=>entries.OrderBy(e=>I(e.rule["material_count"])),
                -3=>entries.OrderBy(e=>I(e.rule["pending_count"])),
                2=>entries.OrderByDescending(e=>I(e.rule["material_count"])),
                3=>entries.OrderByDescending(e=>I(e.rule["pending_count"])),
                _=>entries.AsEnumerable()};
            int index=0;
            foreach(var entry in sorted){
                entry.row.Visible=ShownEntry(entry);
                bar.Controls.SetChildIndex(entry.row,index++);
            }
            groupTitle.Text=order==1?"群聊名称 ▲":order==-1?"群聊名称 ▼":"群聊名称 ▲▼";
            matTitle.Text=order==2?"素材 ▼":order==-2?"素材 ▲":"素材 ▲▼";
            todoTitle.Text=order==3?"待办 ▼":order==-3?"待办 ▲":"待办 ▲▼";
            bar.ResumeLayout(true);
            Sync();
        }
        void SortBy(Label label,int key,string hint){
            label.Cursor=Cursors.Hand;label.MouseEnter+=(_,_)=>label.ForeColor=ProductStyle.Focus;label.MouseLeave+=(_,_)=>label.ForeColor=ProductStyle.Ink;
            collectionTips.SetToolTip(label,hint+"，再点反向，第三次恢复原顺序");
            label.Click+=(_,_)=>{order=order==key?-key:order==-key?0:key;Arrange();};
        }
        SortBy(groupTitle,1,"按群名排序");SortBy(matTitle,2,"素材多的在前");SortBy(todoTitle,3,"待办多的在前");
        filter.TextChanged+=(_,_)=>Arrange();subset.SelectedIndexChanged+=(_,_)=>Arrange();
        bool sizing=false,queued=false;
        void SizeBar(){
            if(bar.IsDisposed||sizing)return;
            sizing=true;
            bar.SuspendLayout();
            try{
                var visible=measuredRows.Where(r=>r.cells.Parent?.Visible!=false).ToArray();
                int Measure(Control c){
                    bool sort=c==groupTitle||c==matTitle||c==todoTitle;
                    return TextRenderer.MeasureText(sort?c.Text.Split(' ')[0]:c.Text,c.Font,Size.Empty,
                        TextFormatFlags.NoPrefix|TextFormatFlags.SingleLine).Width+Dp(sort?24:14);
                }
                int nameWidth=Math.Max(Measure(groupTitle),visible.Select(r=>Measure(r.caption)).DefaultIfEmpty().Max());
                int minimum=header.Padding.Horizontal+Dp(29)+nameWidth;
                for(int i=1;i<header.Controls.Count;i++){
                    var title=header.Controls[i];
                    int col=Math.Max(Measure(title),visible.Select(r=>Measure(r.cells.Controls[i])).DefaultIfEmpty().Max());
                    col=Math.Max(col,Dp(title==typeTitle?100:54));
                    title.Width=col;
                    foreach(var r in measuredRows)r.cells.Controls[i].Width=col;
                    minimum+=col;
                }
                int available=Math.Max(1,bar.ClientSize.Width-bar.Padding.Horizontal);
                int width=Math.Max(minimum,available);
                head.MaximumSize=new Size(available,0);
                header.Width=width;
                foreach(Control row in bar.Controls)row.Width=width;
                AlignHeader();
            }finally{bar.ResumeLayout(true);sizing=false;}
        }
        void QueueSize(){
            if(queued||bar.IsDisposed||!bar.IsHandleCreated)return;
            queued=true;
            bar.BeginInvoke(new Action(()=>{queued=false;SizeBar();}));
        }
        bar.ClientSizeChanged+=(_,_)=>QueueSize();
        bar.VisibleChanged+=(_,_)=>QueueSize();
        bar.DpiChangedAfterParent+=(_,_)=>QueueSize();
        refreshScope=Arrange;
        foreach(var rule in rules){
            string id=S(rule["rule_id"]),name=S(rule["display_name"]);
            if(rules.Count(r=>S(r["display_name"])==name)>1)name+=" · "+AccountName(rule);
            var box=new ThemeCheck{Text=name,UseMnemonic=false,AutoSize=true,Tag=id,Margin=new Padding(6,8,8,4)};
            collectionTips.SetToolTip(box,name+"\n"+AccountName(rule)+" · "+S(rule["destination"]));
            box.CheckedChanged+=(_,_)=>{
                if(syncing)return;
                if(!ids.Contains(id))return;
                if(box.Checked)chosen.Add(id);else chosen.Remove(id);
                if(subset.SelectedIndex==1)Arrange();else Sync();Persist();
            };
            box.Text="";
            if(!B(rule["enabled"])){
                box.AutoCheck=false;
                box.Click+=async(_,_)=>{
                    if(busy||collecting||preparingCollection)return;
                    await Safe(async()=>{
                        await Bridge(new {command="toggle",rule_id=id,revision=I(rule["revision"]),enabled=true});
                        chosen.Add(id);Persist();await CollectionPage();
                    });
                };
            }
            box.AccessibleName=name;
            var line=new Panel{Height=Dp(52),Margin=new Padding(0,0,0,1),Padding=new Padding(6,Dp(7),6,Dp(7))};
            line.Paint+=(_,e)=>{using var pen=new Pen(ProductStyle.Line);e.Graphics.DrawLine(pen,0,line.Height-1,line.Width,line.Height-1);};
            var caption=new Label{Text=name,UseMnemonic=false,AutoEllipsis=false,Dock=DockStyle.Fill,TextAlign=ContentAlignment.MiddleLeft};
            var path=S(rule["current_directory"]);if(path=="")path=S(rule["destination"]);
            entries.Add((line,name+" "+AccountName(rule)+" "+path,rule));
            line.Height=Dp(44);
            caption.Cursor=Cursors.Hand;
            caption.Click+=async(_,_)=>await Safe(()=>ViewRuleDetails(rule));
            box.Dock=DockStyle.Left;box.AutoSize=false;box.Width=Dp(29);
            var top=new Panel{Dock=DockStyle.Fill};
            top.Controls.Add(caption);
            var progressLabel=Cell(Kinds(rule),176,top);
            var policies=Arr(rule["kinds"]).Select(n=>S(n)).Where(k=>k is "image" or "video")
                .Select(k=>(k=="image"?"图片 · ":"视频 · ")+Quality(rule["media_policy"]?[k]));
            string hint=string.Join(Environment.NewLine,policies.Prepend(Kinds(rule)));
            groupProgress[id]=progressLabel;
            progressLabel.Tag=Kinds(rule);
            progressLabel.AccessibleDescription=hint;
            collectionTips.SetToolTip(progressLabel,hint);
            progressLabel.Click+=async(_,_)=>{
                if(lastTaskProgress?["task"]?["id"]!=null)await Safe(()=>ShowHistoryTask(S(lastTaskProgress["task"]!["id"])));
            };
            Button Link(string text,Func<Task> work,int w){
                var b=new Button{Tag="row-action",Text=text,Dock=DockStyle.Right,Width=Dp(w)};
                b.Click+=async(_,_)=>{
                    if(b.Name=="openGroup"){
                        try{await work();}catch(Exception ex){ProductNotice.Show(this,"无法打开素材目录。"+ex.Message,"打开目录");}
                    }else await Safe(work);
                };top.Controls.Add(b);ProductStyle.Button(b);return b;
            }
            var materials=Link(I(rule["material_count"]).ToString(),()=>Records(rule),68);
            var pending=Link(I(rule["pending_count"]).ToString(),()=>QualityOverview(rule),64);
            materials.Tag="row-count";pending.Tag="row-pending";
            pending.Font=new Font(Font,FontStyle.Bold);
            materials.AccessibleName=name+" 素材";pending.AccessibleName=name+" 待办";
            collectionTips.SetToolTip(materials,"查看素材");collectionTips.SetToolTip(pending,"查看待办");
            Button? recover=showMissing?Link(I(rule["missing_count"]).ToString(),()=>MissingPage(rule),65):null;
            groupCounts[id]=fresh=>{
                foreach(var field in new[]{"material_count","pending_count","missing_count"})rule[field]=I(fresh[field]);
                materials.Text=I(fresh["material_count"]).ToString();
                pending.Text=I(fresh["pending_count"]).ToString();
                if(recover!=null)recover.Text=I(fresh["missing_count"]).ToString();
                missingCounts[id]=I(fresh["missing_count"]);
            };
            var directory=Link("打开目录",()=>OpenRuleDirectory(rule),104);
            directory.Name="openGroup";
            directory.AccessibleName="打开收集目录";
            collectionTips.SetToolTip(directory,"打开收集目录\n"+path);
            var edit=Link("编辑",async()=>{await EditLayout(rule);await CollectionPage();},56);
            edit.Name="editGroup";
            collectionTips.SetToolTip(edit,"编辑此群的收集规则");
            var more=new Button{Name="groupMenu",Tag="row-action",Text="更多",Dock=DockStyle.Right,Width=Dp(56)};
            collectionTips.SetToolTip(more,"补扫本群历史、迁移目录或移除整理");
            more.Click+=(_,_)=>ShowRuleMenu(rule,0,0,more);top.Controls.Add(more);ProductStyle.Button(more);
            measuredRows.Add((top,caption));
            foreach(Control cell in top.Controls)cell.TextChanged+=(_,_)=>QueueSize();
            line.VisibleChanged+=(_,_)=>QueueSize();
            line.Controls.Add(top);line.Controls.Add(box);
            if(!B(rule["enabled"]))caption.Text="已停用 · "+name;
            collectionTips.SetToolTip(caption,name+"\n"+AccountName(rule)+"\n点击查看群聊信息");
            boxes.Add(box);bar.Controls.Add(line);
        }
        all.Click+=async(_,_)=>{
            if(busy||collecting||preparingCollection)return;
            var visible=entries.Where(ShownEntry).Select(x=>x.rule).ToArray();
            var scope=visible.Select(x=>S(x["rule_id"])).ToArray();
            var disabled=visible.Where(x=>!B(x["enabled"])).ToArray();
            if(disabled.Length>0){
                if(!Confirm($"同时启用 {disabled.Length} 个已停用群聊并全选当前列表？","启用并全选"))return;
                await Safe(async()=>{
                    foreach(var r in disabled)
                        await Bridge(new {command="toggle",rule_id=S(r["rule_id"]),revision=I(r["revision"]),enabled=true});
                    chosen.UnionWith(scope);Persist();await CollectionPage();
                });return;
            }
            if(scope.All(chosen.Contains))chosen.ExceptWith(scope);else chosen.UnionWith(scope);
            Arrange();Persist();
        };
        void Persist(){
            try{WriteScope(ReadScope() with {Last=chosen.ToArray()});}
            catch(Exception){status.Text="勾选未保存，请检查偏好文件权限。";}
        }
        subpage.Enabled=true;ShowSubpage(host);SizeBar();Arrange();
    }
    async Task RenameHistory(JsonObject[] selected){
        GuardWrite();
        if(selected.Length==0){status.Text="请先勾选需要处理的群聊。";return;}
        using var form=new Form{Text="历史素材重命名",StartPosition=FormStartPosition.CenterParent,
            Size=new Size(1060,680),MinimumSize=new Size(640,440),ShowInTaskbar=false,Padding=new Padding(14)};
        var scope=new Label{Dock=DockStyle.Top,Height=Dp(36),AutoEllipsis=true,UseMnemonic=false,
            Text=$"已勾选 {selected.Length} 群（含筛选隐藏项）  "+string.Join("、",selected.Select(r=>S(r["display_name"])))};
        var actionsRow=new FlowLayoutPanel{Dock=DockStyle.Top,Height=Dp(52),WrapContents=false,AutoScroll=true};
        var mode=new ChoiceBox{Width=Dp(206),AccessibleName="操作"};
        mode.Items.AddRange(new object[]{"按各群当前规则改名","撤销最近一批改名"});mode.SelectedIndex=0;
        var view=new ChoiceBox{Width=Dp(158),AccessibleName="筛选预览状态"};
        view.Items.AddRange(new object[]{"全部文件","可处理","无需变化","已区分同名","普通附件","需要核对"});
        view.SelectedIndex=0;
        var search=new AntdUI.Input{AllowClear=true,PlaceholderText="搜索群名、新旧文件名"};
        var refresh=new Button{Text="刷新预览",AutoSize=true};
        actionsRow.Controls.AddRange(new Control[]{mode,view,ProductStyle.Input(this,search,215),refresh});
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,AllowUserToDeleteRows=false,
            RowHeadersVisible=false,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,
            AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
        foreach(var col in new[]{("群聊",21),("原文件名",34),("新文件名",34),("状态",14)})
            grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=col.Item1,FillWeight=col.Item2,MinimumWidth=Dp(85),SortMode=DataGridViewColumnSortMode.Automatic});
        var buttons=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(48),FlowDirection=FlowDirection.RightToLeft};
        var execute=new Button{Text="确认改名",AutoSize=true,Enabled=false};
        var close=new Button{Text="关闭",AutoSize=true,DialogResult=DialogResult.Cancel};
        var message=new Label{Dock=DockStyle.Bottom,Height=Dp(50),UseMnemonic=false,TextAlign=ContentAlignment.MiddleLeft};
        var detail=new TextBox{Dock=DockStyle.Bottom,Height=Dp(65),Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical};
        buttons.Controls.AddRange(new Control[]{execute,close});
        form.Controls.AddRange(new Control[]{grid,actionsRow,scope,detail,message,buttons});
        form.CancelButton=close;ProductStyle.Apply(form);ProductStyle.Button(execute,true);
        grid.DefaultCellStyle.WrapMode=DataGridViewTriState.True;
        grid.AutoSizeRowsMode=DataGridViewAutoSizeRowsMode.DisplayedCellsExceptHeaders;
        bool running=false;
        string token="";
        JsonArray jobs=new();
        var refs=selected.Select(Key).ToArray();
        bool Ready(JsonNode? item)=>S(item?["state"])=="ready";
        string State(string code)=>code switch{
            "ready"=>"可改名","disambiguated"=>"已区分同名","attachment"=>"附件保留原名","legacy"=>"使用旧版命名","shared"=>"路径已占用",
            "renamed"=>"已改名","undone"=>"已撤销","stale"=>"记录已变更","needs_review"=>"请核对文件",
            "move_failed"=>"文件占用或无权限","target_conflict"=>"重名，跳过",_=>AssetState(code)};
        void ShowDetails(){
            if(grid.CurrentRow?.Tag is JsonObject job)detail.Text="原路径  "+S(job["old"])+Environment.NewLine+"新路径  "+S(job["new"]);
            else detail.Clear();
        }
        grid.SelectionChanged+=(_,_)=>ShowDetails();
        void Render(){
            grid.SuspendLayout();
            try{
                grid.Rows.Clear();
                foreach(var j in jobs.OfType<JsonObject>()){
                    string state=S(j["state"]);
                    if(!(view.SelectedIndex switch{
                        1=>Ready(j),2=>state=="unchanged",3=>state=="disambiguated",4=>state=="attachment",
                        5=>state is not ("ready" or "unchanged" or "disambiguated" or "attachment" or "renamed" or "undone"),
                        _=>true}))continue;
                    string group=S(j["group"]),old=Path.GetFileName(S(j["old"])),next=Path.GetFileName(S(j["new"]));
                    if(!(group+" "+old+" "+next).Contains(search.Text.Trim(),StringComparison.CurrentCultureIgnoreCase))continue;
                    var row=grid.Rows[grid.Rows.Add(group,old,next==""?"—":next,State(S(j["state"])))];
                    row.Tag=j;
                    if(Ready(j))row.Cells[2].Style.ForeColor=ProductStyle.Focus;
                }
            }finally{grid.ResumeLayout(true);}
            ShowDetails();
        }
        async Task RunPlan(bool apply){
            if(running)return;
            bool undo=mode.SelectedIndex==1;
            var ready=jobs.Where(Ready).ToArray();
            if(apply){
                if(token.Length==0||ready.Length==0)return;
                var groups=ready.GroupBy(j=>S(j?["group"])).Select(g=>g.Key+"  ·  "+g.Count()+" 个");
                var verb=undo?"撤销改名":"重命名";
                if(!Confirm($"将在原目录{verb} {ready.Length} 个文件，包含搜索和筛选隐藏的项目。"+Environment.NewLine+
                    string.Join(Environment.NewLine,groups)+Environment.NewLine+"不会覆盖同名文件。内容变化或被占用的文件将跳过。",
                    "确认"+verb,"核对本批范围",form))return;
            }
            running=true;
            buttons.Enabled=actionsRow.Enabled=false;
            execute.Enabled=false;
            message.Text=apply?"正在备份记录、校验文件并处理，请勿关闭程序…":"正在读取已保存的素材和各群命名规则…";
            try{
                GuardWrite();
                var result=await Bridge(new{command=apply?"rename_apply":"rename_preview",rules=refs,undo,token,approved=apply});
                jobs=Arr(result?["jobs"]);token=apply?"":S(result?["token"]);
                int n=jobs.Count(Ready),unchanged=jobs.Count(j=>S(j?["state"])=="unchanged");
                int suffix=jobs.Count(j=>S(j?["state"])=="disambiguated"),files=jobs.Count(j=>S(j?["state"])=="attachment");
                search.Text="";view.SelectedIndex=!apply&&n>0?1:0;
                execute.Text=(undo?"撤销改名":"确认改名")+$"（{n}）";
                execute.Enabled=!apply&&n>0;
                if(apply){
                    int done=jobs.Count(j=>S(j?["state"]) is "renamed" or "undone");
                    message.Text=$"操作结束，成功 {done} 个，未完成 {ready.Length-done} 个，跳过 {jobs.Count-ready.Length} 个。";
                    if(!undo&&done>0)message.Text+=" 需要恢复时请选择「撤销最近一批改名」。";
                    if(jobs.Any(j=>S(j?["state"])=="needs_review"))message.Text+=" 有文件需要核对，请查看路径。";
                }else message.Text=jobs.Count==0?(undo?"所选群聊没有可撤销的批次。":"所选群聊暂无已保存的素材。"):
                    $"共 {jobs.Count} 个文件 · 可处理 {n} · 无需变化 {unchanged} · 已区分同名 {suffix} · 普通附件 {files} · 需核对 {jobs.Count-n-unchanged-suffix-files}"+
                    Environment.NewLine+(n==0?"当前没有需要处理的文件。":"仅在原目录改名。搜索和筛选只影响显示，确认时处理所有可处理项。");
                Render();
            }catch(Exception ex){
                token="";jobs=new();Render();
                message.Text=ex.Message switch{
                    "REORG_PLAN_CHANGED" or "RULE_REVISION_CONFLICT"=>"文件或群规则发生变化，未执行。请关闭并重新预览。",
                    "REORG_TASK_ALREADY_ACTIVE"=>"有未完成的历史重整任务，请先在对应群聊的素材页中处理。",
                    "PILOT_DATABASE_MISSING"=>"尚未建立素材档案。",
                    _=>"操作未完成，请刷新预览并核对文件。"+ex.Message};
            }finally{running=false;buttons.Enabled=actionsRow.Enabled=true;}
        }
        form.FormClosing+=(_,e)=>{if(running)e.Cancel=true;};
        form.Shown+=async(_,_)=>await RunPlan(false);
        refresh.Click+=async(_,_)=>await RunPlan(false);
        mode.SelectedIndexChanged+=async(_,_)=>await RunPlan(false);
        execute.Click+=async(_,_)=>await RunPlan(true);
        view.SelectedIndexChanged+=(_,_)=>{if(!running)Render();};
        search.TextChanged+=(_,_)=>{if(!running)Render();};
        form.ShowDialog(this);
        await RefreshCounts();
    }
    static object WithSelection(object request,string[]? ids){
        if(ids==null)return request;
        var payload=JsonSerializer.SerializeToNode(request)!.AsObject();
        payload["rule_ids"]=JsonSerializer.SerializeToNode(ids);
        return payload;
    }
    async Task CollectionPage()
    {
        var inventory=(await Bridge(new {command="list",library=true}))!.AsArray().Select(x=>x!.AsObject()).ToArray();
        missingCounts.Clear();
        foreach(var r in inventory)missingCounts[S(r["rule_id"])]=I(r["missing_count"]);
        layout.SuspendLayout();
        try{
        Reset("collect","收集工作台");
        var start=Add(actions,"开始收集",Collect,primary:true);start.Tag="start";
        collectionTips.SetToolTip(start,"只收集勾选群聊的新增素材，不操作微信窗口。");
        var history=Add(actions,"收集全部历史",()=>ExecuteCollection(false,allLocal:true));
        history.Tag="auto-fill";
        collectionTips.SetToolTip(history,"仅扫描勾选群聊的本机可读历史。开始前可核对每个保存目录。");
        var auto=Add(actions,"自动补录",()=>ExecuteCollection(false,fill:true));auto.Tag="auto-fill";
        collectionTips.SetToolTip(auto,"补录是补齐之前没保存的素材。自动补录会操作前台微信，只重试勾选群聊的已有待办。尝试下载原视频，过期或删除的视频只检查本地缓存。可暂停或安全停止。");
        Add(actions,"暂停补录",ToggleFillPause).Tag="pause-fill";
        var manual=Add(actions,"人工补录",()=>ManualQueue());manual.Tag="write";
        collectionTips.SetToolTip(manual,"为勾选群聊中未保存的消息手动选择对应文件。原文件不会移动。");
        Add(actions,"新增群聊",async()=>{await CreateRule();await CollectionPage();}).Tag="write";
        AddMenu("素材维护",
            ("历史素材重命名…",()=>RenameHistory(rows.Where(r=>checkedGroups?.Contains(S(r["rule_id"]))==true).ToArray()),true),
            ("检查缺失恢复",()=>ReviewAskGroups(),true),
            ("检查文件缺失",()=>MaterialPage("missing"),true),
            ("核验历史档案",InitializeLegacyArchive,true));
        rows.AddRange(inventory);
        GroupScope(rows.ToArray());
        if(lastTaskProgress!=null)RenderTaskProgress(lastTaskProgress);
        else {
            int enabled=rows.Count(rule=>B(rule["enabled"]));
            var (_,wechatAdvice)=WeChatCompatibility(DetectWeChatVersion());
            string tip=enabled==0?"请新增群聊或勾选要整理的群聊。":"按勾选群聊收集。自动补录需打开微信并保持在前台。";
            status.Text=collecting?"正在连接收集任务":tip;
            summary.Text=wechatAdvice??"";
            ResizeRegions();
        }
        ApplyTaskControls();
        }finally{layout.ResumeLayout(true);}
    }
    async Task ShowCollectionPending()
    {
        var rules=(await Bridge(new {command="list"}))!.AsArray();
        var taskRules=Arr(lastTaskProgress?["task"]?["snapshot"]?["rules"]);
        if(list.CurrentRow?.Tag is int index&&index>0&&index<=taskRules.Count){
            var id=S(taskRules[index-1]?["rule_id"]);
            var current=rules.FirstOrDefault(r=>S(r?["rule_id"])==id) as JsonObject;
            if(current==null){status.Text="该历史群聊规则已删除，请查看任务详情。";return;}
            await QualityOverview(current);
            return;
        }
        if(rules.Count==0){status.Text="请先配置需要查看的群聊。";return;}
        var selected=Choose("选择群聊待办",rules,n=>S(n?["display_name"]));
        if(selected!=null)await QualityOverview(selected);
    }
    async Task Collect(){collectRequest=true;try{if(page!="collect")await CollectionPage();if(collecting){status.Text="已定位正在运行的收集任务";return;}await ExecuteCollection(false);}finally{collectRequest=false;if(!collecting&&page=="collect"){ApplyTaskControls();if(summary.Text.StartsWith("正在检查群聊规则")){if(lastTaskProgress!=null)RenderTaskProgress(lastTaskProgress);else{summary.Text="本次未启动收集";Info(("当前任务","无运行中的收集任务"));}}}}}

    Task TaskHistory()=>TaskHistory("", "ended", "newest", 0, 50);
    async Task TaskHistory(string query,string state,string sort,int offset,int pageSize)
    {
        var data=await Service(new {command="task_history",query,state,sort,offset,limit=pageSize});
        int total=I(data?["total"]);
        offset=I(data?["offset"]);
        Reset("history","任务历史");
        var filter=new ChoiceBox{AccessibleName="按历史群聊筛选"};
        filter.Items.Add("全部群聊");
        foreach(var name in Arr(data?["groups"]))filter.Items.Add(S(name));
        filter.SelectedIndex=query==""?0:Math.Max(0,filter.Items.IndexOf(query,1));
        var issues=new ThemeCheck{Text="只看失败、受阻和中断",MinimumSize=new Size(Dp(210),Dp(26)),AutoSize=true,Checked=state=="issues",Margin=new Padding(12,8,4,4)};
        actions.Controls.AddRange(new Control[]{ProductStyle.Input(this,filter,260),issues});
        Task Reload()=>Safe(()=>TaskHistory(filter.SelectedIndex==0?"":filter.Text,issues.Checked?"issues":"ended",sort,0,pageSize));
        filter.SelectedIndexChanged+=async(_,_)=>await Reload();
        issues.CheckedChanged+=async(_,_)=>await Reload();
        ProductStyle.Apply(actions);

        var pane=new Panel{Dock=DockStyle.Fill};
        var grid=new DataGridView{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,RowHeadersVisible=false,
            MultiSelect=false,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
        foreach(var col in new[]{"群聊","任务","结果","新保存","耗时","更新时间"})
            grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=col,SortMode=DataGridViewColumnSortMode.NotSortable,MinimumWidth=Dp(62)});
        int[] weights={205,160,110,78,100,190};
        for(int i=0;i<weights.Length;i++){
            grid.Columns[i].FillWeight=weights[i];
            if(i>0)grid.Columns[i].DefaultCellStyle.Alignment=DataGridViewContentAlignment.MiddleCenter;
        }
        ProductStyle.SortHeader(grid.Columns[5],"更新时间",sort=="oldest"?1:-1);
        grid.Columns[5].ToolTipText="点击切换最新或最早在前";
        grid.ColumnHeaderMouseClick+=async(_,e)=>{if(e.ColumnIndex==5)await Safe(()=>TaskHistory(query,state,sort=="oldest"?"newest":"oldest",0,pageSize));};
        var bold=new Font(Font,FontStyle.Bold);
        grid.Disposed+=(_,_)=>bold.Dispose();
        foreach(var row in Arr(data?["rows"])){
            var names=Arr(row?["snapshot"]?["rules"]).Select(g=>S(g?["display_name"])).ToArray();
            var result=ResultText(row);
            var label=names.Length==0?"群聊未知":names.Length==1?names[0]:names[0]+$" 等 {names.Length} 群";
            int i=grid.Rows.Add(label,TaskName(row).Split(" · ")[0],result,row?["saved"]?.ToString()??"—",RunElapsed(row).Replace("已用时 ",""),LocalDate(S(row?["updated"])));
            var item=grid.Rows[i];item.Tag=row;item.Cells[0].ToolTipText=string.Join(Environment.NewLine,names);
            item.Cells[2].ToolTipText=ReasonText(S(row?["reason"]));
            item.Cells[2].Style.Font=bold;
        }
        grid.CellFormatting+=(_,e)=>{
            if(e.ColumnIndex!=2||e.RowIndex<0||e.CellStyle==null)return;
            bool dark=ProductStyle.Dark;
            e.CellStyle.SelectionForeColor=e.CellStyle.ForeColor=e.Value?.ToString() switch{
                "已完成"=>dark?Color.LightGreen:Color.DarkGreen,"本轮结束"=>dark?Color.LightSkyBlue:Color.DarkBlue,
                "部分完成" or "受阻"=>dark?Color.FromArgb(255,191,100):Color.SaddleBrown,
                "失败" or "异常中断"=>dark?Color.LightCoral:Color.DarkRed,_=>ProductStyle.Muted};
        };
        var pager=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(57),AutoScroll=true,WrapContents=false};
        var prev=new Button{Text="上一页",AutoSize=true,Enabled=offset>0};
        var next=new Button{Text="下一页",AutoSize=true,Enabled=offset+pageSize<total};
        var size=ProductStyle.PageSize(this,pageSize);
        var open=new Button{Text="查看任务详情",AutoSize=true,Enabled=grid.Rows.Count>0};
        Task OpenSelected()=>grid.CurrentRow?.Tag is JsonNode row?ShowHistoryTask(S(row["id"])):Task.CompletedTask;
        prev.Click+=async(_,_)=>await Safe(()=>TaskHistory(query,state,sort,Math.Max(0,offset-pageSize),pageSize));
        next.Click+=async(_,_)=>await Safe(()=>TaskHistory(query,state,sort,offset+pageSize,pageSize));
        size.SelectedIndexChanged+=async(_,_)=>await Safe(()=>TaskHistory(query,state,sort,0,(int)size.SelectedValue!));
        open.Click+=async(_,_)=>await Safe(OpenSelected);
        grid.CellDoubleClick+=async(_,e)=>{if(e.RowIndex>=0)await Safe(OpenSelected);};
        if(offset>0||total>pageSize)
            pager.Controls.AddRange(new Control[]{prev,next,size,open,new Label{AutoSize=true,Anchor=AnchorStyles.Left,Text=ProductStyle.PageStatus(offset,pageSize,total)}});
        else{
            prev.Dispose();next.Dispose();size.Dispose();
            pager.Controls.Add(open);
        }
        pane.Controls.Add(grid);pane.Controls.Add(pager);
        ProductStyle.Apply(pane);ShowSubpage(pane);
        summary.Text=total==0?"没有符合条件的任务记录。":$"共 {total} 条匹配的任务记录。";
    }
    async Task CancelCollection(){if(activeRun==null)return;var id=activeRun;for(int i=0;;i++){try{await Service(new {command="cancel",run_id=id});break;}catch(InvalidOperationException ex) when(ex.Message=="TASK_NOT_FOUND"&&i<8){await Task.Delay(250);}}if(activeRun!=id)return;status.Text="已请求停止。扫描和收集会在安全检查点停止，已开始的写入会先完成。";}
    async Task ExecuteCollection(bool force,string? historyRule=null,bool allLocal=false,bool ruleRetry=false,bool fill=false,string[]? quickIds=null){
        if(collecting){status.Text="已定位正在运行的收集任务";return;}
        string[]? ids=historyRule==null?quickIds??checkedGroups?.ToArray():null;
        if(force&&quickIds is not {Length:1})throw new InvalidOperationException("请选择一个群聊进行品质检查。");
        if(ids is {Length:0}){status.Text="请至少勾选一个群聊。";return;}
        preparingCollection=true;
        abortPreparation=false;
        UpdateStop();
        try{
        if(page=="collect"){status.Text="正在检查群聊规则、读取组件和授权范围…";taskStatus.Text="";}await LoadRules(false);if(abortPreparation)return;var selected=rows.Where(r=>B(r["enabled"])).ToArray();if(selected.Length==0){pendingRoute=fill||force||historyRule!=null?null:"collect";WindowState=FormWindowState.Normal;await GroupsPage();status.Text="没有已启用规则，请先配置群聊。";return;}
        if(historyRule==null&&!force&&(ids==null||ids.Any(id=>!selected.Any(r=>S(r["rule_id"])==id)))){
            status.Text="群聊规则有变化，请重新选择本次群聊。";await CollectionPage();return;
        }
        var rt=await CheckCommand("runtime_manager.py","status");if(abortPreparation)return;if(S(rt?["selection"]?["active"])==""){pendingRoute=fill||force||historyRule!=null?null:"collect";WindowState=FormWindowState.Normal;await UpdatePage();status.Text="请先安装并选择已审核候选。";return;}
        bool batchHistory=allLocal && historyRule==null;
        var review=fill?await Service(WithSelection(new{command="review_fill"},ids)):batchHistory?await Service(WithSelection(new{command="review_selected_history"},ids)):await Service(historyRule==null ? WithSelection(new {command="review",force},ids) : new {command=ruleRetry?"review_rule_retry":allLocal?"review_all_history":"review_history",rule_id=historyRule});if(abortPreparation)return;string key=S(review?["scope_digest"]);bool confirmed=false;
        if(force){
            var reviewed=Arr(review?["scope"]?["rules"]);
            if(reviewed.Count!=1||S(reviewed[0]?["rule_id"])!=quickIds![0]||
               S(review?["scope"]?["mode"])!="force"||!B(review?["scope"]?["upgrade"])||
               B(review?["approved"])||S(review?["challenge_id"])=="")throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
        }
        if(!B(review?["approved"])){
            var reviewRules=(review?["scope"]?["rules"] as JsonArray??throw new InvalidOperationException("授权范围缺失")).Select(n=>n!.AsObject()).ToArray();
            var groupNames=reviewRules.Select(r=>S(r["display_name"])).ToArray();
            Task<bool> ConfirmCollection(string prompt,string details,string proceed)=>ShowCollectionReview(prompt,details,proceed,groupNames);
            string scope=string.Join("\r\n\r\n",reviewRules.Select((r,i)=>{
                string from=S(r["start_date"]),until=S(r["end_date"]);
                string dates=from==""&&until==""?"不限日期":(from==""?"最早":from)+" 至 "+(until==""?"最新":until);
                return $"{i+1}. {groupNames[i]}\r\n保存到  "+S(r["destination"])+"\r\n"+Kinds(r)+"  ·  "+dates+
                    "\r\n"+Quality(r["media_policy"]?["image"])+" / "+Quality(r["media_policy"]?["video"])+(B(r["by_sender"])?"  ·  按发送者分类":"");
            }))+"\r\n";
            if(ruleRetry && (S(review?["scope"]?["mode"])!="rule_retry"||I(review?["scope"]?["max_pages"])!=20||B(review?["scope"]?["upgrade"])))throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
            if(allLocal && (S(review?["scope"]?["mode"])!="all_history"||S(review?["scope"]?["max_pages"])!="all_local"))throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
            string range=batchHistory?$"收集以下 {ids!.Length} 个群的全部本机历史？\r\n仅授权本次，按各群规则保存，可安全停止。":allLocal?"按本群规则扫描电脑微信上可读取的全部历史。大群可能耗时较长，可在分页时停止。":$"从最新消息向前，每群最多读取 {I(review?["scope"]?["max_pages"])*100} 条。";
            string notice=ruleRetry?"仅此次授权，立即重试这个群的待办，也会按规则收集范围内的新素材。保留缺失恢复设置，不升级品质。":historyRule!=null?"仅此次授权，按所选规则筛选并保存，保留缺失恢复设置，不主动升级已归档素材。":"";
            if(review?["scope"]?["history_check"]!=null)scope+="\n全部本地历史会在读取前后核对本群消息编号、时间及类型。若无法核对，停止本群收集并保留旧记录。";
            if(review?["scope"]?["media_evidence"]!=null)scope+="\n在本次范围内核对同群同源的图片和视频。勾选文件时优先共用已核验的同群文件。仅确认高清还要求短边至少 1080 像素。";
            if(review?["scope"]?["ordinary_image"]!=null)scope+="\n普通图片如需转换，将保存为 PNG 以避免再次有损压缩，文件可能较大。";
            if(review?["scope"]?["forwarded_file"]!=null)scope+="\n合并转发支持多附件和嵌套记录。只核对本次范围内的同群原文件，相同内容保留一份。有附件无法核对时，整条转发保留待办。";
            if(fill && S(review?["scope"]?["mode"])!="foreground_pending")throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
            if(WindowState==FormWindowState.Minimized)WindowState=FormWindowState.Normal;
            if(batchHistory){
                var reviewed=Arr(review?["scope"]?["rules"]);
                if(ids==null||ids.Length!=reviewed.Count||!ids.ToHashSet().SetEquals(reviewed.Select(r=>S(r?["rule_id"])))||
                   checkedGroups==null||!checkedGroups.SetEquals(ids)||string.IsNullOrEmpty(S(review?["challenge_id"])))
                    throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
                confirmed=await ConfirmCollection(range,scope+"\r\n收集时不会操作微信窗口。","确认并开始");
            }else if(historyRule==null&&!force){
                var reviewed=Arr(review?["scope"]?["rules"]);
                if(ids==null||reviewed.Count!=ids.Length||!ids.ToHashSet(StringComparer.Ordinal).SetEquals(reviewed.Select(n=>S(n?["rule_id"]))))
                    throw new InvalidOperationException("群聊范围已变化，请重新选择。");
                var names=Arr(review?["scope"]?["rules"]).Select(n=>S(n?["display_name"])).ToArray();
                string groups=names.Length==1&&names[0].Length<=14?names[0]:$"{names.Length} 个群";if(quickIds!=null&&!fill)groups="Quicker "+ModeTitle(ReadScope().Mode)+" · "+groups;
                string prompt=fill?$"自动补录 · {groups}。仅处理已有待办，请保持微信在前台，可随时安全停止。"
                    :$"收集新素材 · {groups}。按规则读取并保存新增素材，不操作微信。同一范围授权 30 天。";
                if(fill&&quickIds!=null){
                    if(ids.Length!=1||string.IsNullOrEmpty(S(review?["challenge_id"])))throw new InvalidOperationException("SCOPE_CHANGED_REVIEW_AGAIN");
                    confirmed=await ConfirmCollection($"「{names[0]}」仅检查本群待办，可能操作微信。已过期且无新本地文件的视频将跳过。仅授权本次。",scope+"\r\n"+range,"重试待办");
                }else confirmed=fill ? ids.Length>0 && checkedGroups!=null && checkedGroups.SetEquals(ids) && !string.IsNullOrEmpty(S(review?["challenge_id"])) : await ConfirmCollection(prompt,scope+"\r\n"+range+(fill?" 仅授权本次前台操作。":" 可在环境维护中撤销授权。"),fill?"开始补录":"授权并收集");
            }else{
                confirmed=await ConfirmCollection(ruleRetry?"仅重试本群待办并收集新素材，可能操作微信。仅授权本次。":historyRule!=null?range+" 仅授权本次。":$"「{S(review?["scope"]?["rules"]?[0]?["display_name"])}」检查更高品质，同时收集新素材和重试待办。可能操作微信，仅限本次。",(ruleRetry?"确认仅收集这个群并立即重试待办？":historyRule!=null?"确认按以下规则补扫历史？":"确认有权读取并复制以下素材？")+"\n"+scope+"\n"+range+(force||ruleRetry?"可能操作微信窗口。":"仅在后台读取本机可用内容，不操作微信窗口。")+(historyRule!=null?notice:"仅在上述范围内立即重试待办，检查原图和原视频。保留已保存文件，不扩大历史范围。仅此次授权。"),"确认并开始");
            }
            if(!confirmed){
                status.Text="已取消，未执行收集。";
                return;
            }}
        if(abortPreparation)return;
        if(batchHistory && (checkedGroups==null||!checkedGroups.SetEquals(ids!)||!confirmed)){
            status.Text="群聊选择已变化，请重新确认。";return;
        }
        preparingCollection=false;
        stoppingRun=null;
        fillActive=fill;pauseRequested=false;
        foreach(var pair in groupProgress)pair.Value.Text=Arr(review?["scope"]?["rules"]).Any(x=>S(x?["rule_id"])==pair.Key)?"等待执行":pair.Value.Tag as string??"";
        activeRun=Guid.NewGuid().ToString("N");eventCursor=0;lastTaskProgress=null;displayedTask=null;attached=false;collecting=true;
        list.Rows.Clear();detail.Clear();summary.Text="";ResizeRegions();status.Text="正在启动收集任务…";ApplyTaskControls();_ = BackgroundCollect(activeRun,key,force,confirmed?S(review?["challenge_id"]):null,historyRule,allLocal,ruleRetry,fill,ids);
        }finally{
            preparingCollection=false;
            if(abortPreparation&&page=="collect"){
                status.Text="已取消启动，未执行收集。";
                if(lastTaskProgress!=null)RenderTaskProgress(lastTaskProgress);
                else{summary.Text="本次未启动收集";Info(("当前任务","无运行中的收集任务"));}
            }
            abortPreparation=false;
            ApplyTaskControls();
        }
    }
    static string LocalDate(string value)=>DateTimeOffset.TryParse(value,out var dt)?dt.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss"):value;
    static string ReasonText(string value)=>value switch {"PENDING_BACKUP_FAILED"=>"无法备份归档记录，待办未更改。请检查磁盘空间和权限。","PENDING_STATE_CHANGED"=>"这条待办已变化，请刷新后重试。","MANUAL_IMPORT_FAILED"=>"未能录入，原文件保留。","TASK_NOT_READY"=>"补录任务准备中，请稍后再暂停。","MANUAL_FILE_CHANGED"=>"所选文件已变化，请重新选择。","MANUAL_MEDIA_ONLY"=>"仅可绑定已识别的图片或视频。",""=>"","OBSERVATION_ONLY_PRODUCTION_GATE_BLOCKED"=>"本轮已结束，未核验全部历史","SAFE_RULE_BOUNDARY"=>"已在安全检查点停止","HOST_OR_WORKER_INTERRUPTED"=>"任务异常中断，未自动重跑","REPORT_MISSING"=>"报告缺失，请查看本地诊断","REPORT_MISMATCH" or "REPORT_RULE_COUNT_MISMATCH"=>"报告归属或统计不一致，需检查诊断","LEGACY_BLOCKED" or "ALL_RULES_BLOCKED"=>"收集条件未满足，请检查运行环境或群聊","LEGACY_ERROR" or "NO_RULE_EXECUTED" or "LEGACY_EXIT_MISMATCH"=>"后台执行异常，请查看本地诊断","SAVED_ACCOUNT_UNAVAILABLE" or "ACCOUNT_MISMATCH"=>"账号不可用，请核对微信登录","SAVED_GROUP_NOT_DISCOVERED"=>"未发现此群聊，请核对群聊范围","IMAGE_ORIGINAL_UNCONFIRMED"=>"尚未确认原图","VIDEO_HIGH_QUALITY_UNCONFIRMED"=>"尚未确认高清视频","MERGED_RECORD_UNCONFIRMED"=>"合并转发的条目无法全部核对，请单独发送所需文件","MERGED_FILE_SOURCE_UNCONFIRMED"=>"已识别转发附件，未核准同群原文件。请检查日期范围和原消息下载状态","MERGED_MEDIA_NOT_DOWNLOADED"=>"合并转发内有媒体尚未在微信下载，在电脑微信点开查看后，下次收集新素材会自动补齐","ATTACHMENT_TYPE_UNCONFIRMED"=>"附件类型或消息结构无法核实，请在微信中确认，必要时单独发送原文件","ATTACHMENT_METADATA_MISSING"=>"缺少文件名、大小或内容校验信息，请检查原文件并重试","MEDIA_NOT_AVAILABLE"=>"素材未取到，请在电脑微信中下载后重试","SOURCE_MISSING"=>"未找到原消息，请检查微信同步或清理情况","PUBLISH_INTENT"=>"归档写入曾中断，请重试以核对并续存","UNSAFE_ARTIFACT_PATH"=>"文件位置异常，已停止保存，请检查本机目录","IMAGE_KEY_UNAVAILABLE"=>"读取组件未能获取图片解密密钥，已保留待办。请确认微信已登录，打开对应图片后重试","IMAGE_READ_TIMEOUT"=>"图片读取超时。已有归档保留，可稍后重试","UPSTREAM_WARNING" or "UPSTREAM_CALL_FAILED"=>"微信读取组件未返回可验证的素材。请检查登录与同步状态，或在组件更新后重试","VIDEO_ORIGINAL_EXPIRED"=>"微信提示原视频已过期，普通版可能仍可用","VIDEO_EXPIRED_OR_DELETED"=>"微信提示视频已过期或已被删除","VIDEO_EMPTY_PLACEHOLDER"=>"本机视频缓存全为空字节，请在微信中重新下载后重试","MEDIA_DECODE_FAILED"=>"已取得素材数据，但无法安全解码，请检查文件或格式","MEDIA_VALIDATOR_UNAVAILABLE"=>"缺少媒体校验工具","QUALITY_POLICY"=>"不符合当前品质规则","MESSAGE_METADATA_MISMATCH"=>"文件大小或内容校验不一致，请在微信重新下载后重试","SOURCE_IDENTITY_MISMATCH" or "RECOVERY_IDENTITY_UNCONFIRMED"=>"原消息身份不一致，已保留记录，请核对来源","ARTIFACT_IO_FAILED" or "ITEM_EXECUTION_FAILED"=>"文件读取或处理失败","INVALID_PUBLISH_ROOT" or "TARGET_UNSUPPORTED"=>"目标目录不可用，请检查连接和权限","missing_needs_confirmation"=>"缺失文件等待确认","legacy_unknown"=>"历史保存状态未核实","changed"=>"目标文件内容已变化，不覆盖","unavailable"=>"目标目录或文件不可访问","outside_current_root"=>"位于历史目录","SCAN_CANCELLED"=>"已停止本群扫描或回查，已保存记录保留","HISTORY_RULE_UNAVAILABLE"=>"所选规则已停用或删除，请重新选择","SCAN_INDEX_UNAVAILABLE" or "SCAN_INDEX_COUNT_MISMATCH" or "SCAN_INDEX_INVALID"=>"无法核对本群本地历史清单。请检查微信是否已同步，保留原记录后重试","SCAN_INDEX_MISMATCH"=>"本群消息清单与读取结果不一致，自动重试后仍有差异，已停止本群收集","MESSAGE_IDENTITY_CHANGED"=>"已有消息的身份信息发生变化，已停止本群收集，请检查微信同步状态","SCAN_RETRY_LOST_MESSAGES"=>"重扫后有消息消失，已停止本群收集。请检查电脑微信的同步状态","SCAN_REVERSE_MISMATCH"=>"前后两次扫描的消息不一致，已停止本群收集。请等微信同步完成后重试","SCAN_REVERSE_UNAVAILABLE"=>"当前读取组件不支持双向核对，请检查环境","SCAN_BOUNDARY_MISMATCH"=>"相邻分页或消息末尾不一致，本群已停止，请重新收集","SCAN_PAGE_OVERLAP" or "SCAN_ORDER_CHANGED" or "SCAN_CHANGED_DURING_RECHECK"=>"扫描时消息发生变化，本群未继续处理，请重试","TASK_CONFLICT"=>"已有写入任务，稍后重试","OPERATION_BLOCKED"=>"当前操作受限或无法在现状态执行，请稍后重试或查看诊断日志","BRIDGE_BLOCKED"=>"后台服务暂时无法执行该操作，请检查微信状态后重试","NEED_APPROVAL" or "APPROVAL_CHALLENGE_INVALID" or "SCOPE_CHANGED_REVIEW_AGAIN"=>"授权需重新确认",_=>"原因未映射，请查看专业诊断"};
    static string ResultText(JsonNode? task,JsonNode? data=null)=>
        S(task?["snapshot"]?["mode"])=="all_history" && S(task?["state"])=="partial" && data!=null
        ? HistoryResult(data) :S(task?["state"])=="partial"&&S(task?["reason"])=="OBSERVATION_ONLY_PRODUCTION_GATE_BLOCKED"&&!B(task?["incomplete"])&&!Arr(data?["rules"]).Any(e=>S(e?["stage"])=="rule_complete"&&S(e?["status"]) is not ("COMPLETE_OBSERVED" or "COMPLETE")||B(e?["budget_exhausted"])||I(e?["counts"]?["failed"])>0)?"本轮结束":StateText(S(task?["state"]));
    static string StateText(string s)=>s switch {"completed"=>"已完成","partial"=>"部分完成","blocked"=>"受阻","failed"=>"失败","cancelled"=>"已安全停止","interrupted"=>"异常中断","running"=>"运行中","cancel_requested"=>"正在安全停止","queued"=>"等待执行","pending"=>"等待执行","paused"=>"已暂停","rolled_back"=>"已恢复旧绑定","rollback_partial"=>"部分恢复旧绑定",_=>s};
    async Task BackgroundCollect(string id,string key,bool force,string? challengeId,string? historyRule,bool allLocal,bool ruleRetry,bool fill,string[]? ids){
        bool silentRun=quickIds_like(historyRule,allLocal,ruleRetry,fill,force);
        string toastTitle="微信素材整理",toastText="";ToolTipIcon toastIcon=ToolTipIcon.Info;
        try{var result=allLocal&&historyRule==null?await Service(WithSelection(new{command="collect_selected_history",run_id=id,scope_digest=key,challenge_id=challengeId},ids)):fill?await Service(WithSelection(new{command="collect_fill",run_id=id,scope_digest=key,challenge_id=challengeId},ids)):await Service(historyRule==null ? WithSelection(new {command="collect",run_id=id,scope_digest=key,force,challenge_id=challengeId},ids) : new {command=ruleRetry?"collect_rule_retry":allLocal?"collect_all_history":"collect_history",rule_id=historyRule,run_id=id,scope_digest=key,challenge_id=challengeId});string state=S(result?["state"]);if(historyRule!=null&&(state is "partial" or "completed"))askReviewPending=true;status.Text="任务结束："+StateText(state)+" · "+ReasonText(S(result?["reason"]));try{var data=await ReadTaskProgress(id,eventCursor);if(activeRun==id&&data!=null){RenderTaskProgress(data);
            var published=Aggregate(data,i=>KnownCount((Phase(data,i,"publication_complete")??Phase(data,i,"publication"))?["counts"],"published"));
            var pending=Aggregate(data,i=>Phase(data,i,"collection_complete")?["pending_total"]);
            toastText=published=="0"&&pending=="0"?"本轮检查完成，暂无新增素材。":$"本轮结束：新保存 {published} 份，待办 {pending} 项。";
            if(state is "blocked" or "failed" or "interrupted"){toastIcon=ToolTipIcon.Warning;toastText=StateText(state)+"："+ReasonText(S(result?["reason"]));}
        }}catch(Exception){status.Text+=" · 详细进度暂无法读取，可查看任务历史";}}catch(Exception ex){status.Text="任务未确认完成："+ReasonText(ex.Message);toastIcon=ToolTipIcon.Warning;toastText="收集未完成："+ReasonText(ex.Message);if(page=="collect")Write(ex.Message);}finally{if(activeRun==id){attached=collecting=false;activeRun=null;fillActive=pauseRequested=false;Running(false);ApplyTaskControls();
        if(silentRun&&toastText.Length>0&&ReadScope().Notify!=false&&(WindowState==FormWindowState.Minimized||!ContainsFocus))
            ShowSilentSummaryToast(toastTitle,toastText,toastIcon);
        var returnId=retryGroupId;retryGroupId=null;
        await RefreshCounts();
        if(fill&&returnId!=null&&page=="collect"&&!collecting&&activeRun==null&&
           ids is {Length:1}&&ids[0]==returnId&&rows.FirstOrDefault(x=>S(x["rule_id"])==returnId) is JsonObject current&&
           S(lastTaskProgress?["task"]?["id"])==id&&S(lastTaskProgress?["task"]?["state"]) is ("partial" or "completed")){
            changedRules=true;
            retryFeedback=StateText(S(lastTaskProgress?["task"]?["state"]))+" · "+RetrySummary(Phase(lastTaskProgress,1,"collection_complete"));
            await Safe(()=>QualityOverview(current));
        }
    }}}
    static bool quickIds_like(string? historyRule,bool allLocal,bool ruleRetry,bool fill,bool force)=>historyRule==null&&!allLocal&&!ruleRetry&&!fill&&!force;
    JsonNode? lastTaskProgress; string? displayedTask; long eventCursor;
    static JsonArray Arr(JsonNode? n)=>n as JsonArray??new JsonArray();
    static string TaskName(JsonNode? task){var snap=task?["snapshot"];var groups=Arr(snap?["rules"]);if(groups.Count==0)return "历史收集任务（群聊未知）";return (S(snap?["mode"])=="foreground_pending"?"待办补录":S(snap?["mode"])=="rule_retry"?"单群收集与待办重试":S(snap?["mode"])=="all_history"?"本机全部历史补扫":S(snap?["mode"])=="history"?"历史补扫":S(snap?["mode"])=="force"?"重试待办及品质升级":"素材收集")+" · "+string.Join("、",groups.Take(3).Select(r=>S(r?["display_name"])))+(groups.Count>3?$" 等 {groups.Count} 个群聊":"");}
    static string StageText(string stage)=>stage switch {"runtime_precheck"=>"检查运行环境","account_discovery"=>"发现已授权账号","rule_start"=>"准备群聊","account_check"=>"核对账号及群聊","scan"=>"读取历史消息","scan_reverse"=>"从早到晚逐条核对","scan_restart"=>"消息有变化，正在重新扫描","history_verify"=>"核对逐条保存记录和最终消息清单","scan_recheck"=>"复核消息分页","scan_complete"=>"已完成本轮扫描","collection"=>"正在归档，本群处理完后写入目标目录","item"=>"检查或提取素材","verify"=>"核验并归档，稍后写入目标目录","quality_upgrade"=>"检查品质升级","missing_recovery"=>"检查授权的缺失恢复","missing_recovery_complete"=>"缺失恢复检查结束","collection_complete"=>"素材处理结束","publication"=>"保存到目标目录","saved_directory"=>"已验证保存文件","publication_complete"=>"本轮保存结束","rule_complete"=>"群聊处理结束","report_commit"=>"保存执行报告","cancel_requested"=>"已请求安全停止","terminal"=>"任务结束",_=>"等待有效进度"};
    static string GroupResult(string code)=>code switch {"COMPLETE_OBSERVED"=>"本轮观察范围处理结束","PARTIAL"=>"部分完成","PARTIAL_SCAN_BUDGET"=>"达到扫描上限，可从群聊菜单选择「补扫本群全部历史」","BLOCKED"=>"受阻","ERROR"=>"失败","CANCELLED"=>"已停止","PUBLISHED_OBSERVED_ARCHIVES"=>"本轮保存处理结束","NO_ELIGIBLE_FILES"=>"无符合条件的文件","ALREADY_PILOT_DESTINATION"=>"目标为内部归档","TARGET_UNSUPPORTED"=>"目标目录不支持安全保存","SKIPPED"=>"未执行保存",_=>"未确认"};
    static string MaterialText(string code)=>code switch {"image"=>"图片","video"=>"视频","file"=>"文件","file_candidate"=>"待确认附件",_=>"素材"};
    static string Num(JsonNode? value)=>value is JsonValue?value.ToString():"未统计";
    static string Count(JsonNode? counts,string key)=>counts is JsonObject?Num(counts[key]??JsonValue.Create(0)):"未统计";
    static string SkipCount(JsonNode? counts,params string[] keys)=>counts is JsonObject?keys.Sum(k=>I(counts[k])).ToString():"未统计";
    static JsonNode? Phase(JsonNode? data,int index,string stage)=>Arr(data?["rules"]).LastOrDefault(e=>I(e?["rule_index"])==index&&S(e?["stage"])==stage);
    static string Aggregate(JsonNode? data,Func<int,JsonNode?> value){int groups=Arr(data?["task"]?["snapshot"]?["rules"]).Count;int known=0,total=0;for(int i=1;i<=groups;i++){var n=value(i);if(n==null)continue;known++;total+=I(n);}return known==0?"未统计":total.ToString()+(known==groups?"":$"（{known}/{groups} 群已统计）");}
    static JsonNode? KnownCount(JsonNode? counts,string key)=>counts is JsonObject?counts[key]??JsonValue.Create(0):null;
    static string TaskTotals(JsonNode? data)=>"本轮观察消息 "+Aggregate(data,i=>(Phase(data,i,"scan_complete")??Phase(data,i,"scan"))?["scanned"])+" · 内部归档 "+Aggregate(data,i=>KnownCount((Phase(data,i,"collection_complete")??Phase(data,i,"collection"))?["counts"],"archived"))+" · 目标目录已写入 "+Aggregate(data,i=>KnownCount((Phase(data,i,"publication_complete")??Phase(data,i,"publication"))?["counts"],"published"))+" · 累计待办 "+Aggregate(data,i=>Phase(data,i,"collection_complete")?["pending_total"]);
    static string WorkCount(JsonNode? e)=>e?["processed"]==null?"未统计":Num(e["processed"])+(e["total"]==null?" / 总量未知":" / "+Num(e["total"]));
    static string Reasons(JsonNode? data)=>data is JsonObject o?(o.Count>0?string.Join("；",o.Select(x=>ReasonText(x.Key)+" "+Num(x.Value)+" 项")):"无已报告原因"):"未统计";
    static string RunElapsed(JsonNode? task){if(!DateTimeOffset.TryParse(S(task?["snapshot"]?["created"]),out var start))return "耗时未知";var end=DateTimeOffset.UtcNow;if(S(task?["state"]) is not ("queued" or "running" or "cancel_requested")&&DateTimeOffset.TryParse(S(task?["updated"]),out var finish))end=finish;return "已用时 "+TimeSpan.FromSeconds(Math.Max(0,(end-start).TotalSeconds)).ToString(@"hh\:mm\:ss");}
    static string HistoryResult(JsonNode data){
        int n=Arr(data["task"]?["snapshot"]?["rules"]).Count;
        if(n==0||B(data["gap_detected"]))return "历史收集结果待核对";
        int pending=0;
        for(int i=1;i<=n;i++){
            var scan=Phase(data,i,"scan_complete");
            var count=Phase(data,i,"collection_complete")?["pending_total"];
            if(scan?["scanned"]==null || scan["reverse_matched"]==null ||
               I(scan["scanned"])!=I(scan["reverse_matched"]) || B(scan["budget_exhausted"]) ||
               count==null || S(Phase(data,i,"rule_complete")?["status"]) is not ("COMPLETE_OBSERVED" or "PARTIAL"))
                return "部分群聊未完成，请查看明细";
            pending+=I(count);
        }
        return ObservedDone(data)?"本机历史扫描完成，素材无待办":
            pending>0?$"本机历史已扫描，{pending} 项待办，请核对保存结果":"本机历史已扫描，保存结果待核对";
    }
    static bool ObservedDone(JsonNode? data)
    {
        var task=data?["task"];int n=Arr(task?["snapshot"]?["rules"]).Count;
        if(n==0||S(task?["state"])!="partial"||S(task?["reason"])!="OBSERVATION_ONLY_PRODUCTION_GATE_BLOCKED"
            ||B(data?["gap_detected"])||!B(data?["available"]))return false;
        for(int i=1;i<=n;i++){
            var end=Phase(data,i,"rule_complete");var scan=Phase(data,i,"scan_complete");
            var pub=Phase(data,i,"publication_complete");var collect=Phase(data,i,"collection_complete");
            if(S(end?["status"])!="COMPLETE_OBSERVED"||S(pub?["status"]) is not ("PUBLISHED_OBSERVED_ARCHIVES" or "NO_ELIGIBLE_FILES")
                ||pub?["counts"] is not JsonObject counts||counts.Any(kv=>kv.Key is not ("published" or "already_present" or "history_skipped" or "legacy_verified")&&I(kv.Value)>0)
                ||scan?["scanned"]==null||scan["reverse_matched"]==null||I(scan["scanned"])!=I(scan["reverse_matched"])||B(scan["budget_exhausted"])
                ||collect?["pending_total"]==null||I(collect["pending_total"])!=0||I(collect["counts"]?["failed"])!=0)return false;
        }
        return true;
    }
    static string RetrySummary(JsonNode? work){
        if(work?["retry_outcome"] is not JsonObject result)return "本次待办结果未记录，请查看任务历史";
        string activity=work["retry_activity"] is JsonObject counts
            ? $"尝试 {Num(counts["attempted"])} 项 · 过期无新文件跳过 {Num(counts["skipped_expired"])} 项"
            : "未记录尝试次数";
        return $"{activity} · 归档或关联 {SkipCount(result,"archived","linked")} 项 · 仍待办 {Num(work["pending_total"])} 项";
    }
    static string Outcome(JsonNode? data)
    {
        string published=Aggregate(data,i=>KnownCount(Phase(data,i,"publication_complete")?["counts"],"published"));
        string skipped=Aggregate(data,i=>KnownCount(Phase(data,i,"publication_complete")?["counts"],"history_skipped"));
        return "核对 "+Aggregate(data,i=>Phase(data,i,"scan_complete")?["scanned"])+" 条消息    新写入 "+published+" 份    已有保存记录 "+skipped+" 份    待办 0 项";
    }

    static string TaskLine(JsonNode? data){if(ObservedDone(data))return "可见范围已处理 · 全部历史未验证 · "+RunElapsed(data?["task"]);var task=data?["task"];var stage=data?["latest"];var index=I(stage?["rule_index"]);var groups=Arr(task?["snapshot"]?["rules"]);string group=index>0&&index<=groups.Count?$"第 {index}/{groups.Count} 个群聊 · "+S(groups[index-1]?["display_name"]):"";string state=S(task?["state"]);bool active=state is "queued" or "running" or "cancel_requested";return ResultText(task,data)+" · "+(active?(B(data?["available"])?group+" "+StageText(S(stage?["stage"])):"进度暂不可用") : ReasonText(S(task?["reason"])))+" · "+RunElapsed(task);}
    static string CheckpointDetail(JsonNode? end)=>S(end?["local_checkpoint"]) switch {
        "SAVED"=>"\r\n已保存本机历史核对记录。下次补扫仍会检查全部本地消息。",
        "UNVERIFIED"=>"\r\n部分素材的来源、品质或保存凭据未核实。本次没有推进历史记录，请查看待办和保存结果。",
        "UNCHANGED"=>"\r\n与上次本机历史核对记录一致。正式水位未提交。",
        "CHANGED"=>"\r\n保存后未能重新确认本群清单一致，请在微信同步后重新补扫。已保存文件会去重。",
        "STALE" or "UNAVAILABLE"=>"\r\n本机历史核对记录无法安全更新，已保留原记录。请检查磁盘和任务状态。",
        "GAP" or "HELD"=>"\r\n本轮未更新本机历史核对记录，请核对同步状态、待办和保存结果。",
        _=>""};
    static string FilterDetail(JsonNode? scan,JsonNode? collect){
        var info=scan?["other_messages"]==null?"":"\r\n普通文字、表情等非收集类型 "+Num(scan["other_messages"]);
        var fetch=collect?["original_fetch"];
        int blocked=0;
        foreach(var kind in new[]{"image","video"})
            foreach(var reason in new[]{"ambiguous","chat_not_ready","unavailable","unmatched","identity_uncertain","timeout"})
                blocked+=I(fetch?[kind+"_fetch_"+reason]);
        var wrongSize=I(fetch?["image_fetch_hd_size_mismatch"]);
        var wrongDigest=I(fetch?["image_fetch_hd_digest_mismatch"]);
        if(wrongSize+wrongDigest>0)info+="\r\n微信另存候选未通过高清校验（按尝试次数），长度不符 "+wrongSize+" 次，等长但摘要不符 "+wrongDigest+" 次。未采用这些候选。";
        var previews=I(fetch?["image_fetch_preview_open"])+I(fetch?["video_fetch_preview_open"]);
        if(previews>0)info+="\r\n"+previews+" 条自动获取受微信预览窗口阻挡。请从任务栏关闭图片或视频预览（包括已最小化的窗口），保留群聊窗口后重试。";
        if(blocked>0)info+="\r\n"+blocked+" 条未能自动获取原件，请在微信打开目标群并确认原件可用后重试。";
        if(I(fetch?["video_fetch_no_raw_metadata"])>0)info+="\r\n"+I(fetch?["video_fetch_no_raw_metadata"])+" 条视频缺少原件核验信息，未主动下载。";
        if(scan?["reverse_matched"]!=null)info+="\r\n双向一致 "+Num(scan["reverse_matched"])+" 条"+(I(scan["scan_attempts"])>1?"（已重新扫描）":"");
        if(scan?["index_matched"]!=null)info+="\r\n读取前后两次核对本群清单，共匹配 "+Num(scan["index_matched"])+" 条";
        if(I(scan?["history_missing"])>0||I(scan?["history_missing_shards"])>0)
            info+="\r\n与上次核对相比，有 "+Num(scan?["history_missing"])+" 条消息未匹配，少了 "+Num(scan?["history_missing_shards"])+" 个本地分片。请检查微信同步或清理情况。";
        if(I(scan?["history_late"])>0)info+="\r\n旧序号范围内新发现 "+Num(scan?["history_late"])+" 条记录，已纳入本轮核对。";
        if(I(scan?["previously_absent"])>0)info+="\r\n曾处理的 "+Num(scan?["previously_absent"])+" 条消息本轮未读到。请检查微信同步或清理情况，原归档已保留。";
        if(collect?["retry_outcome"] is JsonObject retry && I(retry["previous"])>0)
            info+="\r\n原有待办 "+Num(retry["previous"])+" 条 · 已归档 "+Count(retry,"archived")+" · 已关联 "+Count(retry,"linked")+" · 确认非文件 "+Count(retry,"excluded")+" · 仍待办 "+Count(retry,"pending");
        if(collect?["retry_activity"]!=null)info+="\r\n"+RetrySummary(collect);
        if(collect?["retry_by_reason"] is JsonObject prior)
            foreach(var (reason,label) in new[]{("ATTACHMENT_TYPE_UNCONFIRMED","原未知附件"),("MEDIA_NOT_AVAILABLE","原不可用素材"),("MEDIA_DECODE_FAILED","原解码失败素材")})
                if(prior[reason] is JsonObject row)
                    info+="\r\n"+label+" · 已归档或关联 "+SkipCount(row,"archived","linked")+" · 确认非文件 "+Count(row,"excluded")+" · 仍待办 "+Count(row,"pending")+"（其中原因变化 "+Count(row,"reason_changed")+"）";
        if(I(collect?["recovery"]?["unresolved"])>0)info+="\r\n历史来源未能重新核对 "+Num(collect?["recovery"]?["unresolved"])+" 条，请检查本机微信的下载与同步状态。";
        if(I(collect?["recovery"]?["budget_exhausted"])>0)info+="\r\n历史待办回查已达到单轮上限，请再次重试。";
        if(I(collect?["linked_forward_entries"])>0)info+="\r\n多附件或嵌套转发中已核对 "+Num(collect?["linked_forward_entries"])+" 个附件条目，重复按消息计数";
        if(collect?["nonfile_counts"] is not JsonObject counts)return info;
        var labels=new[]{("reply","引用回复"),("mini_program","小程序"),("merged","无独立附件的合并转发"),("web_card","网页卡片"),("finder_profile","视频号名片"),("finder_post","视频号作品分享"),("finder_live","视频号直播分享"),("solitaire","群接龙"),("text_notice","纯文字群公告"),("other","其他非文件消息")};
        var parts=labels.Where(pair=>I(counts[pair.Item1])>0).Select(pair=>pair.Item2+" "+Num(counts[pair.Item1])).ToList();
        if(parts.Count>0)info+="\r\n未作为附件收集 · "+string.Join(" · ",parts);
        return info;
    }
    static string RuleDetail(JsonNode? data,int index){var group=Arr(data?["task"]?["snapshot"]?["rules"])[index-1];var scan=Phase(data,index,"scan_complete")??Phase(data,index,"scan");var collect=Phase(data,index,"collection_complete")??Phase(data,index,"collection");var pub=Phase(data,index,"publication_complete")??Phase(data,index,"publication");var end=Phase(data,index,"rule_complete");var recovery=Phase(data,index,"missing_recovery_complete");return S(group?["display_name"])+" · 账号别名："+(S(group?["account_alias"])==""?"未记录":S(group?["account_alias"])+(S(group?["account_alias_source"])=="local_label"?"（本地标识）":""))+"\r\n本轮观察消息 "+Num(scan?["scanned"])+" · 素材处理 "+WorkCount(collect)+" · 内部归档 "+Count(collect?["counts"],"archived")+" · 内容重复 "+Count(collect?["counts"],"duplicate")+FilterDetail(scan,collect)+(end?["verified_identities"]==null?"":"\r\n已核对处理记录 "+Num(end?["verified_identities"])+" 条")+CheckpointDetail(end)+(collect?["upgrades"] is JsonObject upgrades?"\r\n已升级图片 "+Count(upgrades,"upgraded_image")+" · 已升级视频 "+Count(upgrades,"upgraded_video")+" · 未升级 "+Count(upgrades,"not_improved")+" · 升级失败 "+Count(upgrades,"failed")+(I(upgrades["failed"])>0?"（保留已有归档）":"")+(collect?["upgrade_reasons"] is JsonObject failures&&failures.Count>0?"\r\n升级失败原因："+Reasons(failures):""):"")+"\r\n本轮新写入目标文件 "+Count(pub?["counts"],"published")+" · 历史记录跳过 "+Count(pub?["counts"],"history_skipped")+" · 本轮素材待办 "+Count(collect?["counts"],"pending")+" · 累计待办 "+Num(collect?["pending_total"])+" · 本轮精确恢复 "+Count(recovery?["counts"],"recollected_exact")+(I(pub?["counts"]?["history_skipped"])>0?"\r\n按记录跳过仅统计本轮候选文件，不含历史版本。可在「缺失恢复」检查文件是否仍在。":"")+"\r\n结果："+GroupResult(S(end?["status"]))+" / "+GroupResult(S(pub?["status"]))+" · "+ReasonText(S(end?["reason"]))+"\r\n本轮待办原因："+Reasons(collect?["pending_reasons"])+"；累计待办原因："+Reasons(collect?["pending_reasons_total"])+"；保存异常："+Reasons(pub?["reasons"])+(pub?["reason"]==null?"":"；"+ReasonText(S(pub["reason"])));}
    void RenderTaskProgress(JsonNode? data){if(data==null)return;lastTaskProgress=data;var task=data["task"];var rid=S(task?["id"]);string line=TaskLine(data);string nextTaskStatus="";if(page!="collect"){if(taskStatus.Text!=nextTaskStatus)taskStatus.Text=nextTaskStatus;return;}
        var groups=Arr(task?["snapshot"]?["rules"]);
        string summaryLine=ObservedDone(data)?Outcome(data):TaskName(task)+" · "+line;
        string statusTail=ObservedDone(data)?"已处理可见范围，未核验全部历史。":"";
        if(S(task?["state"]) is "completed" or "partial"){
            if(groups.Count==1&&S(task?["snapshot"]?["mode"]) is ("foreground_pending" or "rule_retry")){
                var work=Phase(data,1,"collection_complete");
                summaryLine=TaskName(task)+" · "+RetrySummary(work);
                statusTail=I(work?["retry_activity"]?["skipped_expired"])>0?"请定位原消息或人工补录。":"本轮已结束，详见任务历史。";
                nextTaskStatus=ResultText(task,data)+" · "+RunElapsed(task);
            }else if(groups.Count==1&&S(task?["snapshot"]?["mode"])=="force"){
                var upgrades=Phase(data,1,"collection_complete")?["upgrades"];
                summaryLine=ResultText(task,data)+" · 升级图片 "+Count(upgrades,"upgraded_image")+" · 升级视频 "+Count(upgrades,"upgraded_video")+" · 升级失败 "+Count(upgrades,"failed");
                statusTail="已有文件保留，可在素材中查看当前品质。";
            }else if(!ObservedDone(data)){
                summaryLine=TaskName(task)+" · "+line;
                statusTail="点击群聊旁的待办查看未保存的素材。";
            }
        }
        bool active=S(task?["state"]) is "queued" or "running" or "cancel_requested";
        string nextStatus=active?line:S(task?["state"]) is "completed" or "partial"?summaryLine+" · "+statusTail:summaryLine;
        if(taskStatus.Text!=nextTaskStatus)taskStatus.Text=nextTaskStatus;
        if(status.Text!=nextStatus)status.Text=nextStatus;
        if(summary.Text.Length!=0)summary.Text="";
        if(layout.RowStyles[3].Height!=0)ResizeRegions();
        displayedTask=rid;
        foreach(var pair in groupProgress){
            int index=Array.FindIndex(groups.ToArray(),g=>S(g?["rule_id"])==pair.Key);
            var label=pair.Value;
            if(index<0){
                string fallback=label.Tag as string??"";
                if(label.Text!=fallback)label.Text=fallback;
                string tip0=label.AccessibleDescription??"";
                if(collectionTips.GetToolTip(label)!=tip0)collectionTips.SetToolTip(label,tip0);
                continue;
            }
            var cells=ProgressCells(data,index+1);
            var info=$"{cells[0]}  ·  消息 {cells[1]}  新保存 {cells[3]}  待办 {cells[4]}  处理 {cells[2]}";
            var nextText=collecting?cells[0]+" · 已保存 "+cells[3]:label.Tag as string??"";
            if(label.Text!=nextText)label.Text=nextText;
            var nextTip=label.AccessibleDescription+Environment.NewLine+info;
            if(collectionTips.GetToolTip(label)!=nextTip)collectionTips.SetToolTip(label,nextTip);
        }
        ApplyTaskControls();
    }
    static string[] ProgressCells(JsonNode data,int i){
        var scan=Phase(data,i,"scan_complete")??Phase(data,i,"scan");
        var work=Phase(data,i,"collection_complete")??Phase(data,i,"collection");
        var pub=Phase(data,i,"publication_complete")??Phase(data,i,"publication");
        var end=Phase(data,i,"rule_complete");
        var recent=Arr(data["rules"]).LastOrDefault(e=>I(e?["rule_index"])==i);
        var state=S(data["task"]?["state"]);
        string stage=end!=null?GroupResult(S(end["status"])):state is "queued" or "running" or "cancel_requested"
            ?recent==null?"等待执行":StageText(S(recent["stage"])):recent==null?"未记录进度":StateText(state);
        if(end!=null&&S(end["publication_status"])!=""&&S(end["publication_status"])!="PUBLISHED_OBSERVED_ARCHIVES")stage+=" · "+GroupResult(S(end["publication_status"]));
        return new[]{stage,Num(scan?["scanned"]),WorkCount(work),Count(pub?["counts"],"published"),Num(work?["pending_total"])}
            .Select(x=>x.Replace("未统计","—")).ToArray();
    }
    async Task<JsonNode?> ReadTaskProgress(string id,long after=0)=>await Service(new {command="progress",run_id=id,after});
    async Task OpenTaskDirectories(JsonNode? data){if(data==null)throw new InvalidOperationException("尚无本次保存记录。");var dirs=Arr(data["directories"]);if(dirs.Count==0)throw new InvalidOperationException("本次没有已记录的新保存目录；历史或缺失记录不会被推断为新保存。");var choices=new JsonArray(dirs.Select(n=>(JsonNode)new JsonObject{["path"]=S(n)}).ToArray());var selected=Choose(B(data["directories_truncated"])?"选择保存目录（最近100个）":"选择本次实际保存目录",choices,n=>S(n?["path"]));if(selected!=null)OpenFolder(S(selected["path"]));await Task.CompletedTask;}
    void OpenTaskDiagnostics(string id){if(!Guid.TryParseExact(id,"N",out _))throw new InvalidOperationException("没有有效任务。");OpenFolder(Path.Combine(Root,"logs","runs",id));}
    async Task ExportTaskDiagnostics(string id){var data=await Service(new {command="diagnostic_summary",run_id=id});using var save=new SaveFileDialog{Filter="JSON 文件|*.json",FileName="WMF-task-diagnostic.json"};if(save.ShowDialog(this)==DialogResult.OK)File.WriteAllText(save.FileName,data?.ToJsonString(new JsonSerializerOptions{WriteIndented=true})??"{}",new UTF8Encoding(false));}
    async Task ShowHistoryTask(string id){var data=await ReadTaskProgress(id);if(data==null)return;var task=data["task"];var groups=Arr(task?["snapshot"]?["rules"]);
        using var dialog=new Form{Text="收集任务详情",Size=new Size(900,540),MinimumSize=new Size(620,400),StartPosition=FormStartPosition.CenterParent,AutoScaleMode=AutoScaleMode.Dpi,Font=Font,Padding=new Padding(12)};
        var reason=ReasonText(S(task?["reason"])).Replace("本轮已结束，","");
        var title=new Label{Dock=DockStyle.Top,Height=Dp(48),TextAlign=ContentAlignment.MiddleLeft,Text=ResultText(task,data)+"    ·    "+groups.Count+" 个群    ·    "+RunElapsed(task),AutoEllipsis=true};
        var totals=new Label{Dock=DockStyle.Top,Height=Dp(44),Text=TaskTotals(data).Replace("未统计","—")+"    （— 表示未统计）",AutoEllipsis=true};
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,RowHeadersVisible=false,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
        foreach(var col in new[]{"群聊","进度 / 结果","已读消息","素材处理","新保存","累计待办"})grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=col,SortMode=DataGridViewColumnSortMode.NotSortable,MinimumWidth=Dp(80)});
        grid.Columns[0].FillWeight=220;grid.Columns[1].FillWeight=180;
        for(int i=0;i<groups.Count;i++){
            var cells=ProgressCells(data,i+1);
            grid.Rows.Add(S(groups[i]?["display_name"]),cells[0],cells[1],cells[2],cells[3],cells[4]);
        }
        grid.Dock=DockStyle.Top;
        grid.Visible=totals.Visible=groups.Count>1;
        var box=new TextBox{Dock=DockStyle.Fill,ReadOnly=true,Multiline=true,ScrollBars=ScrollBars.Vertical,Tag="reading"};
        bool expanded=false;
        void Details(){
            if(groups.Count==0){box.Text="没有群聊明细";return;}
            var i=(grid.CurrentRow?.Index??0)+1;
            if(!expanded){
                var cells=ProgressCells(data,i);
                box.Text=string.Join(Environment.NewLine,new[]{
                    S(groups[i-1]?["display_name"]),"",
                    "本次新保存    "+cells[3]+"    ·    当时累计待办    "+cells[4],"",
                    "已读消息    "+cells[1]+"    ·    已处理素材    "+cells[2],"",
                    reason,"","待办数量以任务结束时为准。请到工作台查看当前待办。"});
                return;
            }
            var lines=RuleDetail(data,i).Split(new[]{"\r\n"," · ","；"},StringSplitOptions.RemoveEmptyEntries)
                .Where(v=>!v.Contains("未统计")&&!v.Contains("未确认 / 未确认")).ToArray();
            box.Text=string.Join(Environment.NewLine,lines);
        }
        grid.SelectionChanged+=(_,_)=>Details();dialog.Shown+=(_,_)=>Details();
        var bar=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(52),AutoScroll=true};void Op(string label,Func<Task> act){var b=new Button{Text=label,AutoSize=true,Height=Dp(38)};b.Click+=async(_,_)=>{try{await act();}catch(Exception ex){ProductNotice.Show(dialog,ex.Message,"操作未完成");}};bar.Controls.Add(b);}Op("本次保存目录",()=>OpenTaskDirectories(data));
        var expand=new Button{Text="展开处理明细",AutoSize=true};
        expand.Click+=(_,_)=>{expanded=!expanded;expand.Text=expanded?"返回摘要":"展开处理明细";Details();};
        bar.Controls.Add(expand);
        var advanced=new Button{Text="更多工具",AutoSize=true};
        bar.Controls.Add(advanced);
        using var menu=new ContextMenuStrip();
        menu.Items.Add("本地专业诊断").Click+=(_,_)=>OpenTaskDiagnostics(id);
        menu.Items.Add("导出脱敏摘要").Click+=async(_,_)=>{try{await ExportTaskDiagnostics(id);}catch(Exception ex){box.Text=ex.Message;}};
        advanced.Click+=(_,_)=>menu.Show(advanced,0,advanced.Height);
        dialog.Controls.Add(box);dialog.Controls.Add(grid);dialog.Controls.Add(totals);dialog.Controls.Add(title);dialog.Controls.Add(bar);ProductStyle.Apply(dialog);
        void Fit(){grid.Height=Math.Min(dialog.ClientSize.Height/3,grid.ColumnHeadersHeight+Math.Min(5,groups.Count)*grid.RowTemplate.Height+Dp(4));}
        dialog.Resize+=(_,_)=>Fit();dialog.Shown+=(_,_)=>Fit();
        title.ForeColor=ProductStyle.Focus;dialog.ShowDialog(this);}
    void RuleHeaderClick(object? sender,DataGridViewCellMouseEventArgs e)
    {
        if(busy||loading||page is not ("groups" or "open")||e.Button!=MouseButtons.Left)return;
        void Update(int sort,int state){
            ruleSort=sort;groupState=state;ruleOffset=0;RenderRules();
        }
        if(e.ColumnIndex==1)Update(ruleSort==0?1:0,groupState);
        else if(e.ColumnIndex==(page=="groups"?4:2))Update(ruleSort==2?4:2,groupState);
        else if(e.ColumnIndex==0){
            var menu=new ProductMenu();
            void Option(string label,int state){
                var item=menu.Items.Add((groupState==state?"✓  ":"    ")+label);
                item.Click+=(_,_)=>Update(ruleSort==3?0:ruleSort,state);
            }
            Option("全部规则",0);Option("仅已启用",1);Option("仅已停用",2);
            menu.Items.Add((ruleSort==3?"✓  ":"    ")+"启用优先").Click+=(_,_)=>Update(3,0);
            menu.DisposeAfterClose();menu.ShowCell(list,list.GetCellDisplayRectangle(0,-1,true));
        }
    }
    void RulePaging(){var search=new AntdUI.Input{AllowClear=true,Width=Dp(180),Text=groupFilter,PlaceholderText="搜索群聊、账号或目录…"};var size=ProductStyle.PageSize(this,rulePageSize);rulePrev=new Button{Text="上一页",AutoSize=true};ruleNext=new Button{Text="下一页",AutoSize=true};ruleCount=new Label{AutoSize=true,Text="第 1 页",Margin=new Padding(4,12,4,0)};
        actions.Controls.Add(ProductStyle.Input(this,search,220));rulePager.Controls.AddRange(new Control[]{rulePrev,ruleNext,ProductStyle.Input(this,size,92),ruleCount});rulePager.BringToFront();ProductStyle.Apply(actions);ProductStyle.Apply(rulePager);search.TextChanged+=(_,_)=>{groupFilter=search.Text;ruleOffset=0;RenderRules();};size.SelectedIndexChanged+=(_,_)=>{if(size.SelectedValue is int n){rulePageSize=n;ruleOffset=0;RenderRules();}};rulePrev.Click+=(_,_)=>{ruleOffset=Math.Max(0,ruleOffset-rulePageSize);RenderRules();};ruleNext.Click+=(_,_)=>{ruleOffset+=rulePageSize;RenderRules();};}
    Task GroupsPage()=>CollectionPage();
    readonly Dictionary<string,string> nicknames=new();
    string AccountName(JsonNode? rule){
        string id=S(rule?["account"]);
        return nicknames.TryGetValue(id,out var name)?name+" · "+id:id;
    }
    Task ViewRuleDetails(JsonObject rule){
        string account=S(rule["account"]);
        using var dialog=new Form{Text="群聊详情",Size=new Size(Dp(650),Dp(470)),StartPosition=FormStartPosition.CenterParent};
        var title=new Label{Dock=DockStyle.Top,Height=Dp(48),Text=S(rule["display_name"]),Font=headline.Font,UseMnemonic=false,AutoEllipsis=true,TextAlign=ContentAlignment.MiddleLeft};
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,AllowUserToDeleteRows=false,RowHeadersVisible=false,ColumnHeadersVisible=false,AutoSizeRowsMode=DataGridViewAutoSizeRowsMode.AllCells};
        grid.Columns.Add("key","项目");grid.Columns.Add("value","设置");grid.Columns[0].Width=Dp(120);grid.Columns[1].AutoSizeMode=DataGridViewAutoSizeColumnMode.Fill;
        grid.DefaultCellStyle.WrapMode=DataGridViewTriState.True;grid.DefaultCellStyle.Padding=new Padding(Dp(6));
        grid.Rows.Add("微信账号",AccountName(rule));grid.Rows.Add("账号标识",account);
        grid.Rows.Add("保存根目录",S(rule["destination"]));grid.Rows.Add("素材类型",Kinds(rule));
        string start=S(rule["start_date"]),end=S(rule["end_date"]);
        grid.Rows.Add("日期范围",(start,end) switch{("","")=>"不限",("",_)=>"截至 "+end,(_,"")=>start+" 起",_=>start+" 至 "+end});
        grid.Rows.Add("图片品质",Quality(rule["media_policy"]?["image"]));grid.Rows.Add("视频品质",Quality(rule["media_policy"]?["video"]));
        var read=new Button{Text="从本机读取昵称",Dock=DockStyle.Bottom,Height=Dp(42),Enabled=!collecting};
        read.Click+=async(_,_)=>{
            if(!Confirm("从本机读取此账号的昵称并更新本地缓存？"))return;
            read.Enabled=false;
            try{
                var result=await Bridge(new{command="account_profile",approved=true,account,cache=true});
                var name=S(result?["nickname"]);
                if(name.Length>0)nicknames[account]=name;
                grid.Rows[0].Cells[1].Value=AccountName(rule);
                read.Text=name.Length>0?(B(result?["saved"])?"刷新昵称":"仅本次显示，缓存写入失败"):"未获取到昵称，点击重试";
            }catch(Exception ex){ProductNotice.Show(dialog,ex.Message,"昵称读取失败");}
            finally{read.Enabled=true;}
        };
        dialog.Controls.Add(grid);dialog.Controls.Add(read);dialog.Controls.Add(title);
        ProductStyle.Apply(dialog);title.ForeColor=ProductStyle.Focus;dialog.ShowDialog(this);return Task.CompletedTask;
    }
    void CopyNaming(RuleLayoutEditor editor,JsonObject source,JsonObject[] inventory){
        var targets=inventory.Where(x=>S(x["account"])==S(source["account"])&&S(x["rule_id"])!=S(source["rule_id"])).ToArray();
        using var dialog=new Form{Text="应用命名到其他群",Size=new Size(580,452),MinimumSize=new Size(460,390),
            StartPosition=FormStartPosition.CenterParent,MinimizeBox=false,MaximizeBox=false,ShowInTaskbar=false,Padding=new Padding(16)};
        var note=new Label{Dock=DockStyle.Top,Height=Dp(62),AutoEllipsis=true,UseMnemonic=false,
            Text="来源群  "+S(source["display_name"])+Environment.NewLine+"复制当前图片和视频模板、分隔符。各群保留自己的目录、时间来源和前缀。"};
        var all=new ThemeCheck{Dock=DockStyle.Top,Height=Dp(34),AutoCheck=false};
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,AllowUserToDeleteRows=false,
            MultiSelect=false,RowHeadersVisible=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect};
        grid.Columns.Add(new DataGridViewCheckBoxColumn{Name="marked",HeaderText="选",Width=Dp(46)});
        grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText="目标群聊",AutoSizeMode=DataGridViewAutoSizeColumnMode.Fill});
        foreach(DataGridViewColumn c in grid.Columns)c.SortMode=DataGridViewColumnSortMode.NotSortable;
        foreach(var t in targets){
            bool usable=t["layout"]!=null&&!B(t["layout"]?["legacy_layout"]);
            var row=grid.Rows[grid.Rows.Add(false,S(t["display_name"])+(usable?(B(t["enabled"])?"":"（已停用）"):"（需先关闭旧版命名）"))];
            row.Tag=t;row.Cells[0].Tag=usable;
        }
        var details=new ThemeCheck{Text="同时替换人物、起算日期和主题（包括主题前后缀）",Dock=DockStyle.Bottom,Height=Dp(38)};
        var feedback=new ReadableStatusLabel{Dock=DockStyle.Bottom,Height=Dp(46),UseMnemonic=false,
            Text="仅影响目标群后续新增的文件。这里不会保存来源群的修改。"};
        var buttons=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(46),FlowDirection=FlowDirection.RightToLeft};
        var next=new Button{Text="预览并确认…",AutoSize=true};
        var cancel=new Button{Text="关闭",AutoSize=true,DialogResult=DialogResult.Cancel};
        buttons.Controls.AddRange(new Control[]{next,cancel});
        dialog.Controls.AddRange(new Control[]{grid,all,note,details,feedback,buttons});
        dialog.CancelButton=cancel;
        ProductStyle.Apply(dialog);ProductStyle.Button(next,true);
        var available=grid.Rows.Cast<DataGridViewRow>().Where(row=>row.Cells[0].Tag is true).ToArray();
        bool Picked(DataGridViewRow row)=>row.Cells[0].Value is true;
        void Sync(){
            int count=available.Count(Picked);
            all.Text=$"全选可用群聊    已选 {count} / {available.Length} 群";
            all.Enabled=available.Length>0;
            all.CheckState=count==0?CheckState.Unchecked:count==available.Length?CheckState.Checked:CheckState.Indeterminate;
            next.Enabled=count>0;
        }
        void Toggle(int index){
            if(index<0||grid.Rows[index].Cells[0].Tag is not true)return;
            var row=grid.Rows[index];row.Cells[0].Value=!Picked(row);Sync();
        }
        all.Click+=(_,_)=>{bool value=!available.All(Picked);foreach(var row in available)row.Cells[0].Value=value;Sync();};
        grid.CellClick+=(_,e)=>Toggle(e.RowIndex);
        grid.KeyDown+=(_,e)=>{if(e.KeyCode==Keys.Space&&grid.CurrentRow!=null){Toggle(grid.CurrentRow.Index);e.SuppressKeyPress=true;}};
        details.CheckedChanged+=(_,_)=>feedback.Text=details.Checked?
            "目标群原有的人物和主题将被替换。来源群留空的内容也会清空目标群对应设置。":
            "仅影响目标群后续新增的文件。这里不会保存来源群的修改。";
        bool working=false,applied=false;
        dialog.FormClosing+=(_,e)=>{if(working)e.Cancel=true;};
        Sync();
        if(available.Length==0)feedback.Text="当前账号没有其他使用新版命名的群聊。";
        next.Click+=async(_,_)=>{
            if(working)return;
            var selected=available.Where(Picked).Select(row=>Key((JsonObject)row.Tag!)).ToArray();
            var layout=editor.Value();bool include=details.Checked;
            object Request(bool apply)=>new{command=apply?"naming_apply":"naming_preview",approved=apply,
                rule_id=S(source["rule_id"]),revision=I(source["revision"]),targets=selected,details=include,layout};
            working=true;buttons.Enabled=grid.Enabled=all.Enabled=details.Enabled=false;
            try{
                GuardWrite();
                feedback.Text="正在预览各群的文件名…";
                var plan=await Bridge(Request(false));
                int count=I(plan?["changed"]);
                if(count==0){feedback.Text="所选群聊的命名设置已经一致，无需修改。";return;}
                var examples=Arr(plan?["rows"]).Select(x=>S(x?["name"])+(B(x?["changed"])?"":"（已一致）")+
                    Environment.NewLine+string.Join(Environment.NewLine,Arr(x?["files"]).Select(n=>"    "+S(n))));
                feedback.Text="请核对每个群的示例文件名。";
                var message=(include?"将覆盖人物、日期和主题，空白项也会覆盖。":"保留各群的人物、日期和主题。")+
                    "模板里直接写入的文字会一起复制。仅用于后续新增文件。"+Environment.NewLine+Environment.NewLine+
                    string.Join(Environment.NewLine+Environment.NewLine,examples);
                if(!Confirm(message,$"应用到 {count} 个群","确认文件命名",dialog)){feedback.Text="已取消，未修改任何群聊。";return;}
                feedback.Text="正在应用命名规则…";
                var result=await Bridge(Request(true));
                applied=true;
                status.Text=$"已更新 {I(result?["changed"])} 个群的命名规则。";
                foreach(var entry in Arr(result?["rows"])){
                    var target=targets.Single(x=>S(x["rule_id"])==S(entry?["id"]));
                    target["revision"]=I(entry?["revision"]);
                }
            }catch(Exception ex){
                feedback.Text=ex.Message switch{
                    "NAMING_NEEDS_DATES"=>"有目标群缺少起算日期。可改选「时间差（不含姓名）」，或同时复制人物和日期。",
                    "INVALID_LAYOUT_OPTIONS" or "INVALID_NAME_TEMPLATE"=>"请检查来源群的命名模板、人物和起算日期。",
                    "RULE_REVISION_CONFLICT"=>"群聊设置已变化，请重新打开编辑窗口再试。",
                    "NAMING_LEGACY"=>"请先关闭旧版命名。",
                    _=>"操作未完成，请重新打开规则核对。"+ex.Message};
            }finally{
                working=false;buttons.Enabled=grid.Enabled=details.Enabled=true;Sync();
            }
            if(applied){
                feedback.Text=status.Text+" 来源群的未保存修改仍需点击「保存规则」。";
                grid.Enabled=all.Enabled=details.Enabled=false;
                next.Visible=false;cancel.Text="完成";cancel.Focus();
            }
        };
        dialog.ShowDialog(editor);
    }
    async Task EditLayout(JsonObject r){GuardWrite();var inventory=await ReadRules();using var d=new RuleLayoutEditor(r["layout"] as JsonObject,true,r,async opt=>{
        var data=await Bridge(new{command="draft_preview",fields=opt});return B(data?["legacy"])?"保留旧版目录规则":string.Join(Environment.NewLine,data?["paths"]?.AsArray().Select(x=>S(x))??Array.Empty<string>());},copyNaming:editor=>CopyNaming(editor,r,inventory));
        if(d.ShowDialog(this)!=DialogResult.OK)return;if(!Confirm("保存品质、命名和目录设置？新规则不自动移动或恢复历史文件。"))return;
        status.Text="正在保存规则…";await Bridge(new{command="rule_config",rule_id=S(r["rule_id"]),revision=I(r["revision"]),layout=d.Value(),quality_override=d.Quality(),scope=d.Scope(),approved=true});await LoadRules(page!="collect");status.Text="规则已保存";
        var updated=rows.FirstOrDefault(x=>S(x["rule_id"])==S(r["rule_id"]));if(updated!=null&&Confirm("是否查看历史素材，选择需要按新规则重新整理的文件？（取消则仅用于后续新增）"))await Records(updated);
    }
    async Task ReviewAskGroups(bool automatic=false){
        GuardWrite();var before=status.Text;status.Text="正在检查启用询问恢复的群聊…";
        var rules=(await Bridge(new{command="list"}))!.AsArray();
        var candidates=rules.Where(n=>B(n?["enabled"])&&S(n?["layout"]?["missing_policy"])=="ask").ToArray();
        foreach(var n in candidates)await ReviewMissing(n!.AsObject(),this);
        status.Text=candidates.Length==0?(automatic?before:"没有启用询问恢复的群聊，可在素材管理主动检查。"):"缺失检查结束，未选择的文件保持原样。";
    }
    async Task ReviewMissing(JsonObject r,Form owner){
        GuardWrite();string after="";bool any=false;
        do{
            status.Text="正在检查历史保存文件："+S(r["display_name"]);progress.Visible=true;progress.MarqueeAnimationSpeed=25;
            JsonNode? data;try{data=await Bridge(new{command="asset_missing",rule_id=S(r["rule_id"]),revision=I(r["revision"]),after,limit=50});}finally{progress.Visible=false;}
            var items=data?["rows"]?.AsArray()??new JsonArray();after=S(data?["next_after"]);if(items.Count==0)continue;any=true;
            using var dlg=new Form{Text="缺失恢复 · "+S(r["display_name"]),StartPosition=FormStartPosition.CenterParent,Size=new Size(860,540),AutoScaleMode=AutoScaleMode.Dpi};
            var info=new Label{Dock=DockStyle.Top,Height=Dp(54),Text="仅勾选确定需要恢复的文件。修改或不可访问的文件不覆盖。关闭窗口不会改变历史记录。"};
            var grid=new DataGridView{Dock=DockStyle.Fill,AllowUserToAddRows=false,RowHeadersVisible=false,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
            grid.Columns.Add(new DataGridViewCheckBoxColumn{Name="select",HeaderText="恢复",FillWeight=14});grid.Columns.Add("state","状态");grid.Columns.Add("path","保存路径");grid.Columns[1].ReadOnly=grid.Columns[2].ReadOnly=true;
            foreach(var item in items){int i=grid.Rows.Add(false,AssetState(S(item?["state"])),S(item?["path"]));grid.Rows[i].Tag=item;grid.Rows[i].Cells[0].ReadOnly=S(item?["state"])!="missing";}
            var bottom=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(56),AutoScroll=true};
            var all=new Button{Text="勾选全部缺失",AutoSize=true};BindMissingSelection(grid,all);
            var restore=new Button{Text="从内部归档恢复",AutoSize=true,DialogResult=DialogResult.OK};var source=new Button{Text="从微信重新收集",AutoSize=true,DialogResult=DialogResult.Yes};var skip=new Button{Text="跳过本页",AutoSize=true,DialogResult=DialogResult.Ignore};var close=new Button{Text="暂不处理",AutoSize=true,DialogResult=DialogResult.Cancel};bottom.Controls.AddRange(new Control[]{all,restore,source,skip,close});
            grid.CurrentCellDirtyStateChanged+=(_,_)=>{if(grid.IsCurrentCellDirty)grid.CommitEdit(DataGridViewDataErrorContexts.Commit);};
            dlg.Controls.Add(grid);dlg.Controls.Add(info);dlg.Controls.Add(bottom);ProductStyle.Apply(dlg);var decision=dlg.ShowDialog(owner);if(decision is not (DialogResult.OK or DialogResult.Yes or DialogResult.Ignore))return;if(decision==DialogResult.Ignore)continue;
            var hashes=grid.Rows.Cast<DataGridViewRow>().Where(x=>!x.Cells[0].ReadOnly&&x.Cells[0].Value is true).Select(x=>S((x.Tag as JsonNode)?["digest"])).ToArray();
            if(hashes.Length==0){status.Text="没有选择需要恢复的文件。";continue;}
            if(!Confirm($"处理选中的 {hashes.Length} 项，不覆盖不同内容或清除历史记录。","确认恢复","缺失恢复",owner))continue;
            var results=new List<string>();status.Text="正在恢复选中素材…";progress.Visible=true;progress.MarqueeAnimationSpeed=25;
            try{
                if(decision==DialogResult.OK){var result=(await Bridge(new{command="asset_batch_restore",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digests=hashes,approved=true}))!.AsArray();results.AddRange(result.Select(x=>AssetState(S(x?["state"]))+" "+S(x?["reason"])));}
                else if(decision==DialogResult.Yes){foreach(var h in hashes){try{var check=await Bridge(new{command="asset_check",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=h});if(S(check?["state"])!="missing"){results.Add(AssetState(S(check?["state"])));continue;}var result=await Bridge(new{command="asset_recollect",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=h,approved=true,account=S(r["account"])});results.Add(AssetState(S(result?["state"])));}catch(Exception ex){results.Add("未完成："+ex.Message);}}}
            }finally{progress.Visible=false;}
            ProductNotice.Show(owner,string.Join(Environment.NewLine,results.GroupBy(x=>x).Select(g=>g.Key+" · "+g.Count()+" 项")),"恢复结果");
        }while(!string.IsNullOrEmpty(after));
        status.Text=any?"缺失检查完成。":"没有需要处理的历史文件。";
    }
    static void BindMissingSelection(DataGridView grid,Button toggle){
        var label=toggle.Text;
        var available=grid.Rows.Cast<DataGridViewRow>().Where(row=>!row.Cells[0].ReadOnly).ToArray();
        toggle.Enabled=available.Length>0;
        bool AllChecked()=>available.All(row=>row.Cells[0].Value is true);
        grid.CellValueChanged+=(_,e)=>{if(e.ColumnIndex==0)toggle.Text=AllChecked()?"取消全选":label;};
        toggle.Click+=(_,_)=>{
            grid.EndEdit();
            bool value=!AllChecked();
            foreach(var row in available)row.Cells[0].Value=value;
        };
    }
    async Task MissingPage(JsonObject r,string after=""){
        if(dialogPage==null){await OpenDialogPage("缺失恢复",d=>d.MissingPage(r,after));return;}
        GuardWrite();status.Text="正在检查历史保存文件…";var data=await Bridge(new{command="asset_missing",rule_id=S(r["rule_id"]),revision=I(r["revision"]),after,limit=50});
        await PrepareMaterial();Reset("missing","素材管理 / 缺失恢复");AddReturn(r);Add(listTools,"从头检查",()=>MissingPage(r));var cursor=S(data?["next_after"]);if(cursor.Length>0)Add(listTools,"检查下一批",()=>MissingPage(r,cursor));
        var pane=new Panel{Dock=DockStyle.Fill};var grid=new DataGridView{Dock=DockStyle.Fill,AllowUserToAddRows=false,AllowUserToDeleteRows=false,RowHeadersVisible=false,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};grid.Columns.Add(new DataGridViewCheckBoxColumn{Name="pick",HeaderText="恢复",FillWeight=15});grid.Columns.Add("state","文件状态");grid.Columns.Add("path","历史保存路径");grid.Columns[1].ReadOnly=grid.Columns[2].ReadOnly=true;
        foreach(var item in data?["rows"]?.AsArray()??new JsonArray()){int i=grid.Rows.Add(false,AssetState(S(item?["state"])),S(item?["path"]));grid.Rows[i].Tag=item;grid.Rows[i].Cells[0].ReadOnly=S(item?["state"])!="missing";}
        grid.CurrentCellDirtyStateChanged+=(_,_)=>{if(grid.IsCurrentCellDirty)grid.CommitEdit(DataGridViewDataErrorContexts.Commit);};
        var bottom=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(56),AutoScroll=true};var select=new Button{Text="勾选本页缺失",AutoSize=true};BindMissingSelection(grid,select);var restore=new Button{Text="从内部归档恢复",AutoSize=true};var source=new Button{Text="从微信重新收集",AutoSize=true};
        async Task Apply(bool reget){GuardWrite();grid.EndEdit();var hashes=grid.Rows.Cast<DataGridViewRow>().Where(x=>!x.Cells[0].ReadOnly&&x.Cells[0].Value is true).Select(x=>S((x.Tag as JsonNode)?["digest"])).ToArray();if(hashes.Length==0){status.Text="未选择确认缺失的素材。";return;}if(!Confirm($"确认处理 {hashes.Length} 项缺失素材？不会覆盖不同内容或删除历史记录。"))return;var results=new List<string>();if(!reget){var result=await Bridge(new{command="asset_batch_restore",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digests=hashes,approved=true});results.AddRange((result?.AsArray()??new JsonArray()).Select(x=>AssetState(S(x?["state"]))));}else foreach(var h in hashes){try{var check=await Bridge(new{command="asset_check",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=h});if(S(check?["state"])!="missing"){results.Add(AssetState(S(check?["state"])));continue;}var x=await Bridge(new{command="asset_recollect",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=h,approved=true,account=S(r["account"])});results.Add(AssetState(S(x?["state"])));}catch(Exception ex){results.Add("未完成："+ex.Message);}}ProductNotice.Show(this,string.Join(Environment.NewLine,results.GroupBy(x=>x).Select(g=>g.Key+" · "+g.Count()+" 项")),"恢复结果");await MissingPage(r,after);}
        restore.Click+=async(_,_)=>await Safe(()=>Apply(false));source.Click+=async(_,_)=>await Safe(()=>Apply(true));restore.Enabled=source.Enabled=select.Enabled=grid.Rows.Cast<DataGridViewRow>().Any(x=>!x.Cells[0].ReadOnly);bottom.Controls.AddRange(new Control[]{select,restore,source});pane.Controls.Add(grid);pane.Controls.Add(bottom);ProductStyle.Apply(pane);ShowSubpage(pane);summary.Text=S(r["display_name"])+" · 本批异常 "+grid.Rows.Count+" 项"+(cursor.Length>0?" · 还有待检查记录":" · 已到检查末尾");status.Text=grid.Rows.Count==0?"本批未发现需处理文件。":"仅可恢复明确缺失的文件；其他异常不覆盖。";
    }
    static string ArchiveLabel(string value)=>value switch {
        "archived"=>"已归档","linked"=>"已关联原件","pending"=>"待处理","handled"=>"已处理","excluded"=>"已排除",
        "skipped"=>"已跳过","ignored"=>"已忽略","failed"=>"失败",_=>"未知状态"};
    static string PublishedLabel(string value)=>value switch {
        "saved"=>"已保存","unknown"=>"历史未知","intent"=>"待确认保存","pending"=>"待处理",_=>"未确认"};
    static readonly HashSet<string> MediaExtensions=new(StringComparer.OrdinalIgnoreCase){
        ".jpg",".jpeg",".png",".gif",".webp",".bmp",".heic",".heif",".avif",".tiff",".tif",
        ".mp4",".mov",".m4v",".avi",".mkv",".wmv",".webm",".mpeg",".mpg",".3gp"};
    static readonly HashSet<string> DocumentExtensions=new(StringComparer.OrdinalIgnoreCase){
        ".pdf",".doc",".docx",".xls",".xlsx",".ppt",".pptx",".txt",".zip",".rar",".7z",".mp3",".wav",".m4a",".flac"};
    [DllImport("shell32.dll",CharSet=CharSet.Unicode,ExactSpelling=true)]
    static extern IntPtr ILCreateFromPathW(string path);
    [DllImport("shell32.dll",ExactSpelling=true)]
    static extern int SHOpenFolderAndSelectItems(IntPtr folder,uint count,IntPtr items,uint flags);
    static void RevealFile(string path){
        var id=ILCreateFromPathW(path);
        if(id==IntPtr.Zero)throw new IOException("资源管理器无法识别此文件。");
        try{Marshal.ThrowExceptionForHR(SHOpenFolderAndSelectItems(id,0,IntPtr.Zero,0));}
        finally{Marshal.FreeCoTaskMem(id);}
    }
    async Task OpenMaterial(JsonObject rule,JsonObject item,bool reveal=false){
        string path=S(item["path"]),digest=S(item["digest"]);
        if(path.Length==0||digest.Length!=64){status.Text="这条记录没有可打开的保存文件。";return;}
        var check=await Bridge(new{command="asset_check",rule_id=S(rule["rule_id"]),revision=I(rule["revision"]),digest});
        if(S(check?["state"])!="present"){status.Text=AssetState(S(check?["state"]));return;}
        if(!Path.IsPathFullyQualified(path)||S(check?["path"])!=path||!File.Exists(path))
            throw new InvalidOperationException("保存位置已变更，请刷新。");
        var ext=Path.GetExtension(path);
        if(reveal||(!MediaExtensions.Contains(ext)&&!DocumentExtensions.Contains(ext))){
            RevealFile(path);status.Text="已请求资源管理器选中 "+Path.GetFileName(path);return;
        }
        Process.Start(new ProcessStartInfo(path){UseShellExecute=true,Verb="open"});
        status.Text="已请求使用默认应用打开文件。";
    }
    [ComImport,Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IImageFactory {
        [PreserveSig]int GetImage(Size size,uint flags,out IntPtr image);
    }
    [DllImport("shell32.dll",CharSet=CharSet.Unicode,ExactSpelling=true)]
    static extern int SHCreateItemFromParsingName(string path,IntPtr context,ref Guid iid,[MarshalAs(UnmanagedType.Interface)]out IImageFactory factory);
    [DllImport("gdi32.dll")]static extern bool DeleteObject(IntPtr handle);
    [DllImport("user32.dll")]static extern bool DestroyIcon(IntPtr handle);
    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    struct ShellInfo {
        public IntPtr icon;public int index;public uint attrs;
        [MarshalAs(UnmanagedType.ByValTStr,SizeConst=260)]public string display;
        [MarshalAs(UnmanagedType.ByValTStr,SizeConst=80)]public string type;
    }
    [DllImport("shell32.dll",CharSet=CharSet.Unicode)]
    static extern IntPtr SHGetFileInfo(string path,uint attributes,out ShellInfo info,uint size,uint flags);
    static Bitmap? PreviewImage(string path){
        try{
            var ext=Path.GetExtension(path);
            if(MediaExtensions.Contains(ext)&&Path.IsPathFullyQualified(path)&&File.Exists(path)){
                var iid=typeof(IImageFactory).GUID;
                if(SHCreateItemFromParsingName(path,IntPtr.Zero,ref iid,out var factory)==0){
                    IntPtr handle=IntPtr.Zero;
                    try{
                        if(factory.GetImage(new Size(384,384),8,out handle)==0&&handle!=IntPtr.Zero)
                            return Image.FromHbitmap(handle);
                    }finally{
                        if(handle!=IntPtr.Zero)DeleteObject(handle);
                        Marshal.ReleaseComObject(factory);
                    }
                }
            }
            // Resolve the type by extension without loading an arbitrary file as an icon source.
            if(SHGetFileInfo("type"+ext,128,out var info,(uint)Marshal.SizeOf<ShellInfo>(),0x110)!=IntPtr.Zero&&info.icon!=IntPtr.Zero){
                try{using var icon=Icon.FromHandle(info.icon);return icon.ToBitmap();}
                finally{DestroyIcon(info.icon);}
            }
        }catch(Exception ex)when(ex is ExternalException or IOException or ArgumentException or UnauthorizedAccessException){ }
        return null;
    }
    Action? releasePreviews;
    void MaterialColumns(DataGridView grid,JsonObject rule,int position){
        var picture=new DataGridViewImageColumn{Name="preview",HeaderText="预览",ImageLayout=DataGridViewImageCellLayout.Zoom,
            Width=Dp(72),AutoSizeMode=DataGridViewAutoSizeColumnMode.None,SortMode=DataGridViewColumnSortMode.NotSortable};
        picture.DefaultCellStyle.NullValue=null;
        grid.Columns.Add(picture);picture.DisplayIndex=position;
        var popup=new PictureBox{Visible=false,SizeMode=PictureBoxSizeMode.Zoom,BorderStyle=BorderStyle.FixedSingle,BackColor=ProductStyle.Canvas};
        grid.Controls.Add(popup);
        var images=new Dictionary<string,Bitmap>(StringComparer.OrdinalIgnoreCase);
        var jobs=new List<(DataGridViewRow row,string path)>();
        foreach(DataGridViewRow row in grid.Rows){
            if(row.Tag is not JsonObject item)continue;
            string path=S(item["path"]);
            if(grid.AutoSizeRowsMode==DataGridViewAutoSizeRowsMode.None)row.Height=Dp(58);else row.MinimumHeight=Dp(54);
            row.Cells[picture.Index].ToolTipText=path.Length>0?"双击所在行校验并打开保存文件":"暂无保存文件";
            if(path.Length>0)jobs.Add((row,path));
        }
        bool closed=false;
        void Hide(object? sender,EventArgs e)=>popup.Visible=false;
        bool fitting=false;
        var scrollbar=grid.Controls.OfType<VScrollBar>().FirstOrDefault();
        void FitMedia(object? sender,EventArgs e){
            if(closed||fitting||grid.IsDisposed||picture.DataGridView!=grid)return;
            fitting=true;
            try{
                bool narrow=grid.ClientSize.Width<Dp(800);
                picture.Width=Dp(narrow?58:72);
                if(position==1)grid.Columns[0].Width=Dp(narrow?34:44);
                int[] widths=position==1
                    ?(narrow?new[]{0,74,54,86,49,49,84,76}:new[]{0,90,64,130,62,78,95,86})
                    :(narrow?new[]{76,66,54,82,61,98,60}:new[]{84,90,82,93,80,150,86});
                int available=grid.ClientSize.Width-picture.Width-(scrollbar?.Width??SystemInformation.VerticalScrollBarWidth);
                for(int i=position;i<widths.Length;i++){
                    var c=grid.Columns[i];
                    var font=grid.ColumnHeadersDefaultCellStyle.Font??grid.Font;
                    int label=TextRenderer.MeasureText(c.HeaderText,font,Size.Empty,TextFormatFlags.NoPadding|TextFormatFlags.SingleLine).Width;
                    int min=Math.Max(Dp(widths[i]),label+grid.ColumnHeadersDefaultCellStyle.Padding.Horizontal+8);
                    if(c.MinimumWidth!=min)c.MinimumWidth=min;
                    available-=min;
                }
                // Allocate spare pixels once, avoiding Fill rounding into the scrollbar.
                if(position==0){
                    int[] weights={3,34,28,6,5,14,10};
                    int remaining=Math.Max(0,available);
                    for(int i=0;i<weights.Length;i++){
                        var c=grid.Columns[i];
                        int extra=i==weights.Length-1?remaining:Math.Max(0,available)*weights[i]/100;
                        remaining-=extra;
                        if(c.AutoSizeMode!=DataGridViewAutoSizeColumnMode.None)c.AutoSizeMode=DataGridViewAutoSizeColumnMode.None;
                        if(c.Width!=c.MinimumWidth+extra)c.Width=c.MinimumWidth+extra;
                    }
                }
            }finally{fitting=false;}
        }
        // Scrollbar and size events can fire inside DataGridView's column autosizing pass.
        // Coalesce them and only change column properties on the next UI turn.
        bool pendingFit=false,refreshRows=true;
        void ScheduleFit(object? sender,EventArgs e){
            if(closed||pendingFit||fitting||IsDisposed||!IsHandleCreated)return;
            pendingFit=true;
            BeginInvoke(new Action(()=>{
                if(closed||grid.IsDisposed||IsDisposed)return;
                try{
                    if(refreshRows){
                        refreshRows=false;
                        foreach(DataGridViewRow row in grid.Rows)row.Height=Dp(58);
                    }
                    ResizeRegions();
                    FitMedia(grid,EventArgs.Empty);
                }finally{pendingFit=false;}
            }));
        }
        void HeightChanged(object? sender,EventArgs e){
            refreshRows=true;ScheduleFit(sender,e);
        }
        grid.SizeChanged+=ScheduleFit;
        if(scrollbar!=null)scrollbar.SizeChanged+=ScheduleFit;
        ScheduleFit(grid,EventArgs.Empty);
        void Hover(object? sender,DataGridViewCellEventArgs e){
            if(e.RowIndex<0||e.ColumnIndex!=picture.Index||grid.Rows[e.RowIndex].Cells[e.ColumnIndex].Value is not Bitmap image||Math.Max(image.Width,image.Height)<=48){popup.Visible=false;return;}
            var cell=grid.GetCellDisplayRectangle(e.ColumnIndex,e.RowIndex,true);
            int left=cell.Right+Dp(6);
            int top=grid.ColumnHeadersHeight+Dp(3);
            int side=Math.Min(Dp(320),Math.Min(grid.ClientSize.Height-top-Dp(8),grid.ClientSize.Width-left-Dp(18)));
            if(side<Dp(80)){popup.Visible=false;return;}
            popup.Image=image;popup.Bounds=new Rectangle(left,Math.Clamp(cell.Top-side/2,top,grid.ClientSize.Height-side-4),side,side);
            popup.BringToFront();popup.Visible=true;
        }
        async void Click(object? sender,DataGridViewCellMouseEventArgs e){
            if(e.Button==MouseButtons.Left&&e.RowIndex>=0&&e.ColumnIndex>=0&&grid.Columns[e.ColumnIndex].Name is not ("marked" or "savedPath" or "locate")&&grid.Rows[e.RowIndex].Tag is JsonObject item&&S(item["archive_state"])!="handled")
                await Safe(()=>S(item["archive_state"])=="pending"?LocateMessage(rule,item):OpenMaterial(rule,item));
        }
        grid.CellMouseEnter+=Hover;grid.CellMouseDoubleClick+=Click;
        grid.MouseLeave+=Hide;grid.Scroll+=Hide;grid.SizeChanged+=Hide;grid.DpiChangedAfterParent+=HeightChanged;
        void DisposePage(){
            if(closed)return;closed=true;
            grid.CellMouseEnter-=Hover;grid.CellMouseDoubleClick-=Click;
            grid.MouseLeave-=Hide;grid.Scroll-=Hide;grid.SizeChanged-=Hide;grid.DpiChangedAfterParent-=HeightChanged;
            grid.SizeChanged-=ScheduleFit;
            if(scrollbar!=null)scrollbar.SizeChanged-=ScheduleFit;
            popup.Dispose();foreach(var image in images.Values)image.Dispose();images.Clear();
        }
        releasePreviews=DisposePage;
        async Task LoadImages(){
            foreach(var (row,path) in jobs){
                if(closed)return;
                if(!images.TryGetValue(path,out var bitmap)){
                    try{bitmap=await Task.Run(()=>PreviewImage(path));}catch(Exception){continue;}
                    if(closed){bitmap?.Dispose();return;}
                    if(bitmap==null)continue;
                    images.Add(path,bitmap);
                }
                if(row.DataGridView==grid){
                    row.Cells[picture.Index].Value=bitmap;
                    var point=grid.PointToClient(Cursor.Position);
                    var hit=grid.HitTest(point.X,point.Y);
                    if(hit.ColumnIndex==picture.Index&&hit.RowIndex==row.Index)
                        Hover(grid,new DataGridViewCellEventArgs(picture.Index,row.Index));
                }
            }
        }
        _=LoadImages();
    }
    async Task Records(JsonObject r,int offset=0,string query="",string publicationFilter="materials",string sort="newest",int pageSize=50,string[]? selection=null,string kindFilter="all"){
        if(dialogPage==null||page=="groups"){await OpenDialogPage("群聊素材",d=>d.Records(r,offset,query,publicationFilter,sort,pageSize,selection,kindFilter));return;}
        status.Text="正在读取素材档案…";
        var data=await Bridge(new{command="records",rule_id=S(r["rule_id"]),revision=I(r["revision"]),offset,limit=pageSize,query,publication_filter=publicationFilter,sort,kind_filter=kindFilter});status.Text="素材档案已读取";
        if(offset>0&&offset>=I(data?["total"])){await Records(r,Math.Max(0,(I(data?["total"])-1)/pageSize*pageSize),query,publicationFilter,sort,pageSize,selection,kindFilter);return;}
        bool handled=publicationFilter=="handled";
        bool pendingOnly=handled||publicationFilter=="pending";
        await PrepareMaterial();Reset(pendingOnly?"quality":"records",handled?"待办 · 已处理":pendingOnly?"素材库 · 待办":"素材库 · 素材");AddReturn(r);summary.Text=S(r["display_name"])+" · 共 "+I(data?["total"])+" 条记录";var pane=new Panel{Dock=DockStyle.Fill};
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,RowHeadersVisible=false,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};grid.Columns.Add(new DataGridViewCheckBoxColumn{Name="marked",HeaderText="选",Width=Dp(44),AutoSizeMode=DataGridViewAutoSizeColumnMode.None,ReadOnly=true,SortMode=DataGridViewColumnSortMode.NotSortable});foreach(var c in new[]{"素材名称","素材类型","群聊发送时间","归档状态","品质或待办原因","发布状态","保存路径"})grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=c,SortMode=DataGridViewColumnSortMode.NotSortable,MinimumWidth=Dp(75)});
        foreach(var n in data?["rows"]?.AsArray()??new JsonArray()){var path=S(n?["path"]);var name=string.IsNullOrWhiteSpace(path)?Arr(n?["versions"]).Select(v=>S(v?["source"]?["original_name"])).FirstOrDefault(x=>x.Length>0)??"文件名未记录":Path.GetFileName(path);int idx=grid.Rows.Add(false,name,S(n?["kind"]) switch{"image"=>"图片","video"=>"视频","file"=>"文件","file_candidate"=>"文件候选",_=>"未知"},n?["sent_at"]==null?"未记录":LocalDate(S(n["sent_at"])),ArchiveLabel(S(n?["archive_state"])),n?["pending_reason"]!=null?ReasonText(S(n?["pending_reason"])):AssetQuality(n?["quality"]),n?["pending_reason"]!=null?"未发布":PublishedLabel(S(n?["publication_state"])),path);grid.Rows[idx].Tag=n;if(n?["pending_reason"]!=null)grid.Rows[idx].Cells[5].ToolTipText=ReasonText(S(n?["pending_reason"]));grid.Rows[idx].Cells[1].ToolTipText=name+"\n消息："+S(n?["local_id"]);grid.Rows[idx].Cells[^1].ToolTipText=path;}
        var marked=new HashSet<string>(selection??Array.Empty<string>(),StringComparer.Ordinal);
        var selectionCount=new ReadableStatusLabel{AutoSize=true,Anchor=AnchorStyles.Left};
        var pageCheck=new ThemeCheck{AutoSize=true,AutoCheck=false,Anchor=AnchorStyles.Left,Text="全选本页"};
        var clearChecks=new Button{AutoSize=true,Text="清空勾选"};
        var mark=new Button{AutoSize=true,Text=handled?"恢复为待办":"标记已处理"};
        string KeyFor(DataGridViewRow row){
            var item=(JsonObject)row.Tag!;
            if(!pendingOnly)return S(item["digest"]);
            return JsonSerializer.Serialize(new{shard=S(item["shard"]),local_id=S(item["local_id"]),
                seq=S(item["seq"]),reason=S(item["pending_reason"]),
                time=item["sent_at"]==null?"时间未记录":LocalDate(S(item["sent_at"]))});
        }
        bool Eligible(DataGridViewRow row){
            if(row.Tag is not JsonObject item)return false;
            if(!pendingOnly)return S(item["digest"]).Length==64&&S(item["archive_state"]) is ("archived" or "linked");
            return S(item["kind"])=="video"&&S(item["pending_reason"]) is ("VIDEO_EXPIRED_OR_DELETED" or "VIDEO_ORIGINAL_EXPIRED");
        }
        var pageKeys=grid.Rows.Cast<DataGridViewRow>().Where(Eligible).Select(KeyFor).Distinct().ToArray();
        void SyncChecks(){
            foreach(DataGridViewRow row in grid.Rows){
                bool can=Eligible(row);
                row.Cells[0].Value=can&&marked.Contains(KeyFor(row));
                row.Cells[0].Tag=can;
                row.DefaultCellStyle.BackColor=row.Cells[0].Value is true?ProductStyle.Selection:ProductStyle.Canvas;
                row.Cells[0].ToolTipText=can?"勾选后可跨页批量操作":pendingOnly?"仅支持微信提示已过期或被删除的视频":"无已归档文件，不能批量维护";
            }
            int n=pageKeys.Count(marked.Contains);
            pageCheck.Enabled=pageKeys.Length>0;
            pageCheck.CheckState=n==0?CheckState.Unchecked:n==pageKeys.Length?CheckState.Checked:CheckState.Indeterminate;
            clearChecks.Enabled=marked.Count>0;
            selectionCount.Text=$"已选 {marked.Count} / 100";
            if(pendingOnly)mark.Enabled=marked.Count>0&&!collecting&&B(r["enabled"]);
        }
        void ToggleMark(int index){
            if(index<0||index>=grid.Rows.Count||!Eligible(grid.Rows[index]))return;
            var key=KeyFor(grid.Rows[index]);
            if(!marked.Remove(key)){
                if(marked.Count>=100){status.Text="每批最多 100 项，请先处理已选项。";return;}
                marked.Add(key);
            }
            SyncChecks();
        }
        void TogglePage(){
            if(pageKeys.All(marked.Contains))marked.ExceptWith(pageKeys);
            else if(marked.Union(pageKeys).Count()>100){status.Text="每批最多 100 项，请先处理已选项。";return;}
            else marked.UnionWith(pageKeys);
            SyncChecks();
        }
        pageCheck.Click+=(_,_)=>TogglePage();
        clearChecks.Click+=(_,_)=>{marked.Clear();SyncChecks();};
        grid.CellClick+=(_,e)=>{if(e.ColumnIndex==0)ToggleMark(e.RowIndex);};
        grid.KeyDown+=(_,e)=>{
            if(e.Control&&e.KeyCode==Keys.A)TogglePage();
            else if(e.KeyCode==Keys.Space&&grid.CurrentCell?.ColumnIndex==0)ToggleMark(grid.CurrentCell.RowIndex);
            else return;
            e.Handled=true;e.SuppressKeyPress=true;
        };
        SyncChecks();
        var top=listTools;
        var search=new AntdUI.Input{AllowClear=true,Text=query,PlaceholderText="搜索名称、来源或摘要"};
        var applyFilter=new Button{Text="搜索",AutoSize=true};
        top.Controls.Add(ProductStyle.Input(this,search,192));top.Controls.Add(applyFilter);
        var feedback=new ReadableStatusLabel{Dock=DockStyle.Bottom,Height=Dp(36),AutoEllipsis=true,Text=I(data?["total"])==0?(S(data?["archive_status"]) switch {"database_missing"=>"尚未建立素材归档数据库，请先收集。","rule_unbound"=>"此群聊尚未建立收集绑定，请先执行收集。","rule_empty"=>"此群聊尚无素材档案记录。",_=>"当前筛选没有匹配记录，请调整筛选条件。"}):"单击路径选中文件 · 双击其他列打开文件 · 右键定位微信消息"};
        JsonNode Item()=>grid.CurrentRow?.Selected==true&&grid.CurrentRow.Tag is JsonNode node?node:throw new InvalidOperationException("请选择需要操作的素材行");
        string Hash()=>S(Item()["digest"]);
        if(pendingOnly&&!handled){
            if(B(r["enabled"])){
                Add(listTools,"重试本群待办",()=>RetryGroup(r),true).Enabled=I(data?["total"])>0&&!collecting;
                Add(listTools,"人工补录",async()=>{
                    await ManualQueue(S(r["rule_id"]));
                    changedRules=true;
                    await QualityOverview(r);
                }).Enabled=grid.Rows.Count>0&&!collecting;
            }
        }
        var compareSource=Add(listTools,"版本对比",async()=>{
            var digest=Hash();
            if(digest.Length!=64){feedback.Text="此消息没有可对比的归档版本。";return;}
            await Versions(r,compare:digest);
        });
        void UpdateComparison(){
            var versions=(grid.CurrentRow?.Tag as JsonNode)?["versions"] as JsonArray;
            compareSource.Visible=!pendingOnly&&versions!=null&&versions.Select(v=>S(v?["digest"])).Distinct().Skip(1).Any();
        }
        grid.SelectionChanged+=(_,_)=>UpdateComparison();
        UpdateComparison();
        async Task<JsonNode?> Asset(string cmd,bool approve=false,string? path=null,bool? excluded=null)=>await Bridge(new{command=cmd,rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=Hash(),approved=approve,path,excluded,account=S(r["account"])});
        var more=new Button{Text="更多维护操作",Width=Dp(152),Height=Dp(38),Padding=new Padding(0,0,Dp(18),0)};ProductStyle.MenuButton(more);var menu=new ProductMenu{BackColor=ProductStyle.Canvas,ForeColor=Ink};more.Click+=(_,_)=>menu.Show(more,new Point(0,more.Height));pane.Disposed+=(_,_)=>menu.Dispose();bool working=false;void Op(string name,Func<Task> fn,bool write=false){bool enabled=(grid.Rows.Count>0||name=="重整任务")&&(!write||!collecting);async void Execute(object? sender,EventArgs e){if(working||busy)return;await Safe(async()=>{working=true;top.Enabled=grid.Enabled=false;feedback.Text="正在"+name+"…";try{if(write)GuardWrite();await fn();if(!feedback.IsDisposed&&feedback.Text=="正在"+name+"…")feedback.Text="操作结束";}catch(Exception ex){if(feedback.IsDisposed)throw;feedback.Text="未完成："+ex.Message;}finally{working=false;if(!grid.IsDisposed)top.Enabled=grid.Enabled=true;}});}if(name!="查看来源"){var item=menu.Items.Add(name);item.Enabled=enabled;item.Click+=Execute;}else{var b=new Button{Text=name,AutoSize=true,Enabled=enabled};top.Controls.Add(b);b.Click+=Execute;}}
        Op("查看来源",()=>{using var detailDialog=new Form{Text="素材来源（本地记录）",StartPosition=FormStartPosition.CenterParent,Size=new Size(650,500)};var item=Item();var lines=new List<string>{"微信群："+S(r["display_name"]),"发送时间："+(item["sent_at"]==null?"未记录":LocalDate(S(item["sent_at"]))),"消息编号："+S(item["local_id"]),"归档状态："+ArchiveLabel(S(item["archive_state"])),"保存状态："+PublishedLabel(S(item["publication_state"])),"当前保存位置："+S(item["path"])};if(item["pending_reason"]!=null)lines.Add("待办原因："+ReasonText(S(item["pending_reason"])));foreach(var v in item["versions"]?.AsArray()??new JsonArray()){var source=v?["source"];lines.Add("\r\n品质："+AssetQuality(source?["media_quality"]??v?["quality"]));if(source?["forward_entries"] is JsonArray entries)foreach(var entry in entries)lines.Add("转发条目 "+string.Join(" → ",entry?["position"]?.AsArray().Select(x=>x!.ToString())??Array.Empty<string>())+"　"+S(entry?["original_name"])+(B(entry?["local_record"])?"（合并转发本地缓存）":"（原消息 "+entry?["local_id"]+"）"));foreach(var pair in new[]{("original_name","原始名称"),("sender","发送者"),("create_time","微信发送时间（原始时间戳）"),("obtained","首次取得时间")})if(source?[pair.Item1]!=null)lines.Add(pair.Item2+"："+source[pair.Item1]!.ToString());if(source?["metadata"] is JsonObject meta)foreach(var pair in meta)if(pair.Value!=null)lines.Add("元数据 / "+pair.Key+"："+pair.Value.ToString());}var raw=new TextBox{Dock=DockStyle.Fill,ReadOnly=true,Multiline=true,ScrollBars=ScrollBars.Both,Text=string.Join(Environment.NewLine,lines)};var technical=new Button{Dock=DockStyle.Bottom,Height=Dp(42),Text="查看原始来源记录"};technical.Click+=(_,_)=>raw.Text=item.ToJsonString(new JsonSerializerOptions{WriteIndented=true});detailDialog.Controls.Add(new ReadingPane(raw));detailDialog.Controls.Add(technical);ProductStyle.Apply(detailDialog);detailDialog.ShowDialog(this);return Task.CompletedTask;});
        Op("历史版本",()=>Versions(r,view:"history"));
        if(B(r["enabled"]))Op("检查本群品质升级",async()=>{
            await CollectionPage();
            await ExecuteCollection(true,quickIds:new[]{S(r["rule_id"])});
            changedRules=true;
        },true);
        Op("校验文件",async()=>{var x=await Asset("asset_check");feedback.Text="文件状态："+AssetState(S(x?["state"]));});
        Op("打开位置",()=>OpenMaterial(r,Item().AsObject(),true));
        Op("定位文件",async()=>{using var f=new OpenFileDialog{Title="选择已移动的同一文件（需在当前或已记录的历史保存根目录内）"};if(f.ShowDialog(this)!=DialogResult.OK)return;var x=await Asset("asset_locate",true,f.FileName);feedback.Text="已重新定位："+S(x?["path"]);},true);
        Op("恢复归档",async()=>{if(!Confirm("使用已有内部备份恢复缺失文件？没有备份时请尝试重新收集。不会覆盖不同内容。","恢复文件",owner:this))return;var x=await Asset("asset_restore",true);feedback.Text="恢复结果："+AssetState(S(x?["state"]));},true);
        Op("重新收集",async()=>{if(!Confirm("允许从微信重新读取选中源素材？只有完全匹配原摘要及品质才恢复。","重新收集",owner:this))return;var x=await Asset("asset_recollect",true);feedback.Text="重新收集结果："+AssetState(S(x?["state"]));},true);
        Op("禁止自动恢复",async()=>{await Asset("asset_exclude",true,excluded:true);feedback.Text="已禁止选中素材自动恢复";},true);
        Op("允许自动恢复",async()=>{await Asset("asset_exclude",true,excluded:false);feedback.Text="已撤销选中素材的恢复排除";},true);
        Op("历史重整",async()=>{var hashes=marked.OrderBy(x=>x,StringComparer.Ordinal).ToArray();if(hashes.Length==0)throw new InvalidOperationException("请勾选需要重整的已归档素材（可跨页）。");
            var plan=await Bridge(new{command="reorg_preview",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digests=hashes});
            using var review=new Form{Text="历史重整预览（保留旧副本）",StartPosition=FormStartPosition.CenterParent,Size=new Size(850,550),AutoScaleMode=AutoScaleMode.Dpi};var text=new TextBox{Dock=DockStyle.Fill,ReadOnly=true,Multiline=true,ScrollBars=ScrollBars.Both,Text=string.Join(Environment.NewLine+Environment.NewLine,(plan?["jobs"]?.AsArray()??new JsonArray()).Select(j=>AssetState(S(j?["state"]))+"："+S(j?["old"])+Environment.NewLine+" → "+S(j?["new"])))};var apply=new Button{Text="确认复制并更新保存记录（不删除旧文件）",Dock=DockStyle.Bottom,Height=Dp(44),DialogResult=DialogResult.OK};review.Controls.Add(text);review.Controls.Add(apply);ProductStyle.Apply(review);if(review.ShowDialog(this)!=DialogResult.OK)return;
            var result=await Bridge(new{command="reorg_start",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digests=hashes,plan,approved=true});if(result!=null)await ReorgTask(r,result);feedback.Text="历史重整任务已保存，请刷新档案查看结果。";},true);
        Op("重整任务",async()=>{var tasks=(await Bridge(new{command="reorg_tasks",rule_id=S(r["rule_id"]),revision=I(r["revision"])}))!.AsArray();var t=Choose("选择历史重整任务",tasks,n=>StateText(S(n?["state"]))+" · "+S(n?["updated"])+" · "+I(n?["done"])+"/"+I(n?["total"]));if(t!=null)await ReorgTask(r,t);},true);
        
        Op("批量校验",async()=>{var hashes=marked.OrderBy(x=>x,StringComparer.Ordinal).ToArray();if(hashes.Length==0)throw new InvalidOperationException("请勾选需要校验的已归档素材（可跨页）。");var result=(await Bridge(new{command="asset_batch_check",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digests=hashes}))!.AsArray();feedback.Text=string.Join(" · ",result.GroupBy(x=>S(x?["state"])).Select(x=>AssetState(x.Key)+" "+x.Count()+" 项"));});
        Op("核验旧记录",async()=>{using var f=new OpenFileDialog{Title="选择已保存的历史文件（摘要必须一致）"};if(f.ShowDialog(this)!=DialogResult.OK)return;await Bridge(new{command="legacy_resolve",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=Hash(),approved=true,action="verify_existing",path=f.FileName});feedback.Text="已核验旧文件并补录成功记录，请刷新。";},true);
        Op("补发旧记录",async()=>{if(!Confirm("将历史状态未知的素材按旧版归档路径保存？不会清除历史记录或覆盖不同内容。"))return;await Bridge(new{command="legacy_resolve",rule_id=S(r["rule_id"]),revision=I(r["revision"]),digest=Hash(),approved=true,action="publish_legacy"});feedback.Text="旧素材已补发，请刷新。";},true);
        if(!pendingOnly)top.Controls.Add(more);else more.Dispose();
        var bottom=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(54),Padding=new Padding(4),AutoScroll=true,WrapContents=false};var prev=new Button{Text="上一页",AutoSize=true,Enabled=offset>0};var next=new Button{Text="下一页",AutoSize=true,Enabled=offset+pageSize<I(data?["total"])};var refresh=new Button{Text="刷新",AutoSize=true};var size=ProductStyle.PageSize(this,pageSize);
        async Task Reload(int start,int count,string? type=null,string? publication=null,string? order=null){
            type??=kindFilter;publication??=publicationFilter;order??=sort;
            bool changed=search.Text!=query||publication!=publicationFilter||type!=kindFilter;
            if(changed&&marked.Count>0&&!Confirm("切换筛选条件将清空跨页勾选，是否继续？"))return;
            await Safe(()=>Records(r,changed||order!=sort?0:start,search.Text,publication,order,count,changed?null:marked.ToArray(),type));
        }
        grid.Columns[1].FillWeight=160;
        grid.Columns[2].FillWeight=76;
        grid.Columns[3].FillWeight=145;
        grid.Columns[4].FillWeight=72;
        grid.Columns[5].FillWeight=105;
        grid.Columns[6].MinimumWidth=Dp(95);
        grid.Columns[7].FillWeight=80;
        string[] sorts={"","","kind","newest","archive_state","quality","publication_state","path"};
        string[] labels={"选","素材名称","类型","发送时间","归档","品质","保存状态","保存路径"};
        var typeLabel=kindFilter switch{"image"=>"图片","video"=>"视频","file"=>"文件","unknown"=>"未知",_=>"类型"};
        labels[2]=typeLabel+" ▾";
        labels[6]=(publicationFilter switch{"materials"=>"保存状态","multiple"=>"多版本","excluded"=>"已排除","saved"=>"已保存","unknown"=>"历史未知","intent"=>"待确认","pending"=>"待处理",_=>"全部状态"})+" ▾";
        for(int i=2;i<8;i++){
            var col=grid.Columns[i];
            if(pendingOnly&&i==5)continue;
            ProductStyle.SortHeader(col,labels[i].Replace(" ▾",""),i==3&&sort=="newest"?-1:(i==3&&sort=="oldest")||sort==sorts[i]?1:0);
            col.ToolTipText=i is 2 or 6?"点击筛选或排序":i==3?"按消息顺序切换新旧":i==5?"品质或待办原因，点击排序":"点击排序，再次点击恢复最新在前";
        }
        grid.ColumnHeaderMouseClick+=async(_,e)=>{
            int i=e.ColumnIndex;
            if(busy||e.Button!=MouseButtons.Left||i<2||i>=8||pendingOnly&&i==5)return;
            if(i==3){await Reload(0,pageSize,order:sort=="newest"?"oldest":"newest");return;}
            var nextSort=sort==sorts[i]?"newest":sorts[i];
            if(i is not (2 or 6)){await Reload(0,pageSize,order:nextSort);return;}
            var choices=new ProductMenu();
            string[] values=i==2?new[]{"all","image","video","file","unknown"}:new[]{"materials","multiple","all","excluded","saved","unknown","intent","pending"};
            string[] captions=i==2?new[]{"全部类型","图片","视频","文件及候选","未知"}:new[]{"素材（隐藏已排除）","仅多版本素材","全部状态","仅已排除","已保存","历史未知","待确认保存","仅待处理"};
            for(int j=0;j<values.Length;j++){
                string value=values[j];
                var option=choices.Items.Add(((i==2?kindFilter:publicationFilter)==value?"✓  ":"    ")+captions[j]);
                option.Click+=async(_,_)=>await Reload(0,pageSize,type:i==2?value:null,publication:i==6?value:null);
            }
            choices.Items.Add(sort==sorts[i]?"恢复最新在前":i==2?"按类型排序":"按保存状态排序").Click+=async(_,_)=>await Reload(0,pageSize,order:nextSort);
            choices.DisposeAfterClose();choices.ShowCell(grid,grid.GetCellDisplayRectangle(i,-1,true));
        };
        search.KeyDown+=async(_,e)=>{if(e.KeyCode==Keys.Enter){e.SuppressKeyPress=true;await Reload(0,pageSize);}};
        search.TextChanged+=async(_,_)=>{if(!busy&&search.Text.Length==0&&query.Length>0)await Reload(0,pageSize);};

        applyFilter.Click+=async(_,_)=>await Reload(0,pageSize);prev.Click+=async(_,_)=>await Reload(Math.Max(0,offset-pageSize),pageSize);next.Click+=async(_,_)=>await Reload(offset+pageSize,pageSize);refresh.Click+=async(_,_)=>await Reload(offset,pageSize);size.SelectedIndexChanged+=async(_,_)=>{if(size.SelectedValue is int count)await Reload(0,count);};
        if(offset>0||I(data?["total"])>pageSize)
            bottom.Controls.AddRange(new Control[]{prev,next,refresh,size,selectionCount,new Label{AutoSize=true,Anchor=AnchorStyles.Left,Text=ProductStyle.PageStatus(offset,pageSize,I(data?["total"]))}});
        else{
            prev.Dispose();next.Dispose();size.Dispose();
            bottom.Controls.AddRange(new Control[]{refresh,selectionCount});
        }
        if(pendingOnly){
            var switchList=new Button{Text=handled?"返回待办":"查看已处理",AutoSize=true};
            switchList.Click+=async(_,_)=>await Safe(()=>Records(r,publicationFilter:handled?"pending":"handled"));
            mark.Click+=async(_,_)=>await Safe(async()=>{
                GuardWrite();
                if(marked.Count==0)return;
                var items=marked.Select(key=>JsonNode.Parse(key)!.AsObject()).OrderByDescending(v=>S(v["time"])).ToArray();
                if(!ConfirmVideoHandled(S(r["display_name"]),items,handled))return;
                JsonNode? result;
                try{result=await Bridge(new{command="set_video_handled",approved=true,handled=!handled,
                    rule_id=S(r["rule_id"]),revision=I(r["revision"]),account=S(r["account"]),
                    items});}
                catch(Exception e) when(e.Message is "PENDING_STATE_CHANGED" or "PENDING_BACKUP_FAILED"){status.Text=ReasonText(e.Message);return;}
                if(S(result?["state"])!=(handled?"pending":"handled"))throw new InvalidOperationException("状态未确认，请刷新待办。");
                pendingChanged=changedRules=true;
                await Records(r,offset,query,publicationFilter,sort,pageSize,null,kindFilter);
                status.Text=handled?$"已恢复 {items.Length} 条待办。":$"已处理 {items.Length} 条，可在「查看已处理」中恢复。";
            });
            bottom.Controls.AddRange(new Control[]{mark,switchList});
            bottom.Controls.SetChildIndex(mark,0);
            bottom.Controls.SetChildIndex(switchList,1);
        }
        else mark.Dispose();
        bottom.Controls.AddRange(new Control[]{pageCheck,clearChecks});
        bottom.Controls.SetChildIndex(pageCheck,0);
        bottom.Controls.SetChildIndex(selectionCount,1);
        bottom.Controls.SetChildIndex(clearChecks,2);
        bottom.WrapContents=true;
        bottom.AutoSize=true;
        bottom.AutoSizeMode=AutoSizeMode.GrowAndShrink;
        pane.Controls.Add(grid);pane.Controls.Add(bottom);pane.Controls.Add(feedback);ProductStyle.Apply(pane);ProductStyle.Apply(listTools);ProductStyle.Apply(actions);
        grid.Columns[7].Name="savedPath";
        var captureColumn=new DataGridViewTextBoxColumn{Name="capture",HeaderText="拍摄时间",MinimumWidth=Dp(106),FillWeight=130,SortMode=DataGridViewColumnSortMode.Automatic,ToolTipText="按本页拍摄时间排序"};
        grid.Columns.Add(captureColumn);captureColumn.DisplayIndex=4;
        foreach(DataGridViewRow row in grid.Rows){
            var capture=(row.Tag as JsonNode)?["capture"];
            row.Cells["capture"].Value=capture==null?"—":WallTime(capture);
        }
        bool Saved(JsonObject item)=>S(item["path"]).Length>0&&S(item["digest"]).Length==64;
        StyleSavedPaths();
        void StyleSavedPaths(){
            var linkFont=new Font(grid.Font,FontStyle.Underline);
            grid.Disposed+=(_,_)=>linkFont.Dispose();
            foreach(DataGridViewRow row in grid.Rows){
                if(row.Tag is not JsonObject item||!Saved(item))continue;
                var cell=row.Cells["savedPath"];
                cell.Style.ForeColor=ProductStyle.Focus;cell.Style.Font=linkFont;
                cell.ToolTipText="单击在资源管理器中选中文件\n"+S(item["path"]);
            }
        }
        grid.CellMouseEnter+=(_,e)=>grid.Cursor=e.RowIndex>=0&&e.ColumnIndex>=0&&(grid.Columns[e.ColumnIndex].Name=="locate"||e.ColumnIndex==7&&grid.Rows[e.RowIndex].Tag is JsonObject item&&Saved(item))?Cursors.Hand:Cursors.Default;
        grid.CellMouseClick+=async(_,e)=>{
            if(busy||e.RowIndex<0||e.ColumnIndex<0||grid.Rows[e.RowIndex].Tag is not JsonObject item)return;
            if(e.Button==MouseButtons.Left&&e.ColumnIndex==7&&e.Clicks==1&&Saved(item)){
                await Safe(()=>OpenMaterial(r,item,true));return;
            }
            if(pendingOnly)return;
            if(e.Button!=MouseButtons.Right||e.ColumnIndex==0)return;
            grid.CurrentCell=grid.Rows[e.RowIndex].Cells[e.ColumnIndex];
            var choices=new ProductMenu();
            var locate=choices.Items.Add("在微信当前群定位原消息");
            locate.Enabled=!collecting&&S(item["archive_state"]) is "archived" or "linked" or "pending";
            locate.Click+=async(_,_)=>await Safe(()=>LocateMessage(r,item));
            var reveal=choices.Items.Add("在资源管理器中选中");
            reveal.Visible=!pendingOnly;reveal.Enabled=Saved(item);reveal.Click+=async(_,_)=>await Safe(()=>OpenMaterial(r,item,true));
            choices.DisposeAfterClose();choices.ShowCell(grid,grid.GetCellDisplayRectangle(e.ColumnIndex,e.RowIndex,true));
        };
        if(pendingOnly){
            foreach(int i in new[]{4,6,7,8})grid.Columns[i].Visible=false;
            grid.Columns[5].HeaderText="未保存原因";
            grid.Columns[5].ToolTipText="微信只提示过期或删除时，无法进一步区分。";
            grid.Columns[5].DefaultCellStyle.WrapMode=DataGridViewTriState.True;
            grid.AutoSizeRowsMode=DataGridViewAutoSizeRowsMode.AllCellsExceptHeaders;
            grid.Columns[5].FillWeight=250;
            grid.Columns[3].MinimumWidth=Dp(168);
            if(!handled){
                var locateColumn=new DataGridViewButtonColumn{Name="locate",HeaderText="操作",Text="定位微信消息",
                    UseColumnTextForButtonValue=true,FlatStyle=FlatStyle.Flat,Width=Dp(128),
                    AutoSizeMode=DataGridViewAutoSizeColumnMode.None,SortMode=DataGridViewColumnSortMode.NotSortable};
                locateColumn.DefaultCellStyle.BackColor=ProductStyle.Selection;
                locateColumn.DefaultCellStyle.ForeColor=ProductStyle.Ink;
                locateColumn.DefaultCellStyle.Padding=new Padding(4,5,4,5);
                grid.Columns.Add(locateColumn);
                grid.CellPainting+=ProductStyle.PaintLocate;
                grid.CellContentClick+=async(_,e)=>{
                    if(!busy&&!collecting&&e.ColumnIndex==locateColumn.Index&&e.RowIndex>=0&&
                        grid.Rows[e.RowIndex].Tag is JsonObject target)await Safe(()=>LocateMessage(r,target));
                };
            }
            foreach(DataGridViewRow row in grid.Rows)
                if(row.Cells[1].Value?.ToString()=="文件名未记录")row.Cells[1].Value="消息 "+S((row.Tag as JsonNode)?["local_id"]);
            if(handled)feedback.Text=grid.Rows.Count>0?"勾选视频后可批量恢复为待办。":"没有符合条件的已处理视频。";
            else if(grid.Rows.Count>0)feedback.Text="勾选过期或已删除的视频可批量处理。定位只针对所点的那条消息。";
            else if(S(data?["archive_status"])=="ready")feedback.Text=query==""&&kindFilter=="all"?"暂无待办。":"当前筛选下没有待办。";
        }
        MaterialColumns(grid,r,1);
        if(pendingOnly){
            grid.Columns["preview"]!.Visible=false;
            if(retryFeedback.Length>0){feedback.Text=retryFeedback;retryFeedback="";}
        }
        ShowSubpage(pane);
        status.Text=handled?"已处理的视频不再自动重试。":pendingOnly?"重试按本群规则执行，不受列表筛选影响。":"优先显示当前品质，可在更多维护操作中查看历史版本。";
    }
    readonly Dictionary<string,string> lastReviewSeq=new();
    async Task LocateMessage(JsonObject rule,JsonObject item){
        GuardWrite();
        string group=S(rule["display_name"]),sent=item["sent_at"]==null?"时间未记录":LocalDate(S(item["sent_at"]));
        bool pendingVideo=S(item["archive_state"])=="pending"&&S(item["kind"])=="video";
        var guide=pendingVideo
            ? $"请先在微信打开「{group}」，关闭之前的聊天记录窗口。\n将从最近 400 条消息中查找 {sent} 的视频。\n找到后可点「定位到聊天位置」回到原消息。不会播放或下载。"
            : $"请先在微信打开「{group}」，将读取最近 400 条消息。\n{sent} · {Path.GetFileName(S(item["path"]))}\n转发记录可能展开两层，请先关闭其他聊天记录窗口。不会发送或下载。";
        if(!Confirm(guide+"\n定位期间请勿操作微信，切换窗口可停止。","开始定位","定位微信消息"))return;
        var id=S(rule["rule_id"]);
        var result=await Bridge(new{command="locate_message",approved=true,account=S(rule["account"]),rule_id=id,revision=I(rule["revision"]),shard=S(item["shard"]),local_id=S(item["local_id"]),seq=S(item["seq"]),digest=S(item["digest"]),pending_review=S(item["archive_state"])=="pending",previous_seq=lastReviewSeq.GetValueOrDefault(id)});
        status.Text=S(result?["state"]) switch{
            "video_history"=>"已定位到 "+sent+" 的视频，点击微信中的「定位到聊天位置」可回到原消息。",
            "found"=>"已将鼠标移至匹配的微信消息行，请核对发送时间和内容。",
            "visual"=>"已指向画面匹配的候选消息，请核对内容与发送时间。",
            "detail"=>"已指向转发记录内的文件候选，请复核文件名和顺序。",
            "detail_unconfirmed"=>"无法核对卡片内的文件，请关闭其他聊天记录窗口后重试或手动查看。",
            "context"=>"已按发送人和相邻消息定位候选 · "+sent+"，请复核。",
            "ambiguous"=>"相邻消息或文件证据不足，无法唯一确认原消息。",
            "outside"=>"最近 400 条中未找到这条消息，请按发送时间查找。",
            "not_ready"=>"请在微信打开对应群聊并关闭预览窗口，同名群无法自动确认。",
            _=>"无法唯一匹配消息，请按发送时间在微信中复核。"};
        if(S(result?["state"]) is "video_history" or "found" or "visual" or "context" or "detail")lastReviewSeq[id]=S(item["seq"]);
        else ProductNotice.Show(this,status.Text+"\n"+group+" · "+sent,"微信消息定位");
    }
    async Task ReorgTask(JsonObject rule,JsonNode initial){
        string id=S(initial["task_id"]);JsonNode state=initial;bool working=false,pause=false;using var win=new Form{Text="历史重整任务（保留旧副本）",StartPosition=FormStartPosition.CenterParent,Size=new Size(820,550),AutoScaleMode=AutoScaleMode.Dpi};
        var report=new TextBox{Dock=DockStyle.Fill,Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Both};var footer=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=48};var label=new Label{Dock=DockStyle.Top,Height=Dp(38)};var run=new Button{Text="执行 / 继续",AutoSize=true};var stop=new Button{Text="暂停",AutoSize=true};var cancel=new Button{Text="取消剩余任务",AutoSize=true};var rollback=new Button{Text="恢复旧保存绑定",AutoSize=true};var cleanup=new Button{Text="收起旧副本",AutoSize=true};var unretire=new Button{Text="恢复旧副本",AutoSize=true};footer.AutoScroll=true;footer.Height=Dp(94);footer.Controls.AddRange(new Control[]{run,stop,cancel,rollback,cleanup,unretire});win.Controls.Add(report);win.Controls.Add(footer);win.Controls.Add(label);
        async Task<JsonNode> Call(string command,bool resume=false)=>(await Bridge(new{command,rule_id=S(rule["rule_id"]),revision=I(rule["revision"]),task_id=id,approved=true,resume}))??throw new InvalidOperationException("缺少任务响应");
        bool Active()=>S(state["state"]) is "pending" or "running" or "paused";
        void Render(){label.Text=$"{StateText(S(state["state"]))} · {I(state["done"])} / {I(state["total"])} 项";report.Text=string.Join(Environment.NewLine,(state["steps"]?.AsArray()??new JsonArray()).Select(x=>AssetState(S(x?["state"]))+" | "+S(x?["job"]?["old"])+" → "+S(x?["job"]?["new"])+" "+S(x?["reason"])));run.Enabled=Active()&&!working;stop.Enabled=working;cancel.Enabled=Active()&&!working;rollback.Enabled=!Active()&&!working&&(S(state["state"]) is "completed" or "partial" or "cancelled" or "rollback_partial");cleanup.Enabled=unretire.Enabled=!working&&(S(state["state"]) is "completed" or "partial" or "cancelled");}
        run.Click+=async(_,_)=>{if(working)return;working=true;pause=false;Render();try{while(Active()&&!pause){state=await Call("reorg_step",true);Render();}if(pause&&Active())state=await Call("reorg_pause");}catch(Exception e){ProductNotice.Show(win,e.Message,"重整未完成");}finally{working=false;Render();}};
        stop.Click+=(_,_)=>{pause=true;label.Text="等待当前文件安全完成后暂停…";};cancel.Click+=async(_,_)=>{if(working||!Confirm("取消未执行的项目？已成功复制的文件和记录保留。","取消剩余项目",owner:win))return;working=true;Render();try{state=await Call("reorg_cancel");}catch(Exception e){ProductNotice.Show(win,e.Message,"取消未完成");}finally{working=false;Render();}};
        rollback.Click+=async(_,_)=>{if(working||!Confirm("仅恢复经过校验的旧保存绑定，保留新旧两份文件。继续？","恢复旧绑定",owner:win))return;working=true;Render();try{state=await Call("reorg_rollback");}catch(Exception e){ProductNotice.Show(win,e.Message,"恢复旧绑定未完成");}finally{working=false;Render();}};
        cleanup.Click+=async(_,_)=>{if(working)return;working=true;Render();try{var plan=await Call("reorg_cleanup_preview");var jobs=plan["jobs"]?.AsArray()??new JsonArray();var text=string.Join(Environment.NewLine,jobs.Select(j=>S(j?["state"])+" | "+S(j?["old"])));using var review=new Form{Text="旧副本收起预览（不会永久删除）",StartPosition=FormStartPosition.CenterParent,Size=new Size(780,520)};review.Controls.Add(new TextBox{Dock=DockStyle.Fill,Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Both,Text=text});review.Controls.Add(new Button{Dock=DockStyle.Bottom,Height=Dp(44),Text="确认：将可处理旧文件移动至原根目录 .wmf-retained",DialogResult=DialogResult.OK});ProductStyle.Apply(review);if(review.ShowDialog(win)!=DialogResult.OK)return;var result=await Bridge(new{command="reorg_cleanup_apply",rule_id=S(rule["rule_id"]),revision=I(rule["revision"]),task_id=id,plan,approved=true});ProductNotice.Show(win,string.Join(Environment.NewLine,(result?.AsArray()??new JsonArray()).Select(j=>S(j?["state"])+" | "+S(j?["retained_path"])+" "+S(j?["reason"]))),"旧副本处理结果");}catch(Exception ex){ProductNotice.Show(win,ex.Message,"旧副本未完成");}finally{working=false;Render();}};
        unretire.Click+=async(_,_)=>{if(working||!Confirm("恢复已收起的旧文件？保留新文件和恢复副本，不修改当前发布绑定。","恢复旧文件",owner:win))return;working=true;Render();try{var result=await Bridge(new{command="reorg_cleanup_restore",rule_id=S(rule["rule_id"]),revision=I(rule["revision"]),task_id=id,approved=true});ProductNotice.Show(win,string.Join(Environment.NewLine,(result?.AsArray()??new JsonArray()).Select(j=>S(j?["state"])+" | "+S(j?["old"]))),"旧副本恢复结果");}catch(Exception ex){ProductNotice.Show(win,ex.Message,"恢复旧副本未完成");}finally{working=false;Render();}};
        win.FormClosing+=(_,e)=>{if(working){pause=true;e.Cancel=true;label.Text="正在等待安全边界，请暂停后关闭。";}};Render();ProductStyle.Apply(win);win.ShowDialog(this);await Task.CompletedTask;
    }
    async Task Toggle(JsonObject? row=null){GuardWrite();var r=row??Selected();await Bridge(new {command="toggle",rule_id=S(r["rule_id"]),revision=I(r["revision"]),enabled=!B(r["enabled"])});await RefreshGroupView();}
    Task RefreshGroupView()=>page=="collect"?CollectionPage():page=="open"?OpenPage():LoadRules();
    DialogResult RemovalChoice(string name,string? preview=null){
        bool deep=preview!=null;
        using var d=new Form{Text=deep?"确认深度删除":"移除整理",StartPosition=FormStartPosition.CenterParent,
            ClientSize=new Size(Dp(620),Dp(deep?480:310)),MinimizeBox=false,MaximizeBox=false,FormBorderStyle=FormBorderStyle.FixedDialog};
        var heading=new Label{Text=name,UseMnemonic=false,AutoEllipsis=true,Dock=DockStyle.Top,Height=Dp(52),Padding=new Padding(Dp(16)),TextAlign=ContentAlignment.MiddleLeft};
        var body=new RichTextBox{ReadOnly=true,BorderStyle=BorderStyle.None,DetectUrls=false,Dock=DockStyle.Fill,
            Text=preview??"单纯删除\n只移除整理规则，保留素材、归档和历史记录。\n\n深度删除\n清除本账号该群的规则、已保存素材、内部归档、任务记录和增量进度。再次添加将从头收集。下一步可核对范围。\n\n不会删除微信原件。暂时不整理，取消勾选即可。"};
        var content=new Panel{Dock=DockStyle.Fill,Padding=new Padding(Dp(16),0,Dp(16),0)};
        content.Controls.Add(body);
        var buttons=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(60),Padding=new Padding(Dp(10),0,0,0)};
        Button Choice(string label,DialogResult result){
            var btn=new Button{Text=label,DialogResult=result,AutoSize=true,MinimumSize=new Size(Dp(120),Dp(38))};
            buttons.Controls.Add(btn);return btn;
        }
        var cancel=Choice("取消",DialogResult.Cancel);d.CancelButton=cancel;d.AcceptButton=cancel;
        if(!deep)Choice("单纯删除",DialogResult.Yes);
        Choice(deep?"确认永久删除":"深度删除…",DialogResult.OK);
        d.Controls.Add(content);d.Controls.Add(heading);d.Controls.Add(buttons);
        ProductStyle.Apply(d);d.ActiveControl=cancel;return d.ShowDialog(this);
    }
    async Task DeleteRule(JsonObject? row=null){
        GuardWrite();var r=row??Selected();var rule_id=S(r["rule_id"]);var revision=I(r["revision"]);
        string name=S(r["display_name"])+"  ·  "+AccountName(r);
        var choice=RemovalChoice(name);
        string message="已移除整理规则，素材已保留。";
        if(choice==DialogResult.Yes)await Bridge(new {command="delete",rule_id,revision,approved=true});
        else if(choice==DialogResult.OK){
            var plan=(await Bridge(new {command="delete",rule_id,revision,mode="preview"}))!;
            var paths=plan["paths"]!.AsArray();
            string preview=$"即将永久删除本账号该群的全部整理规则（包括旧规则）和增量进度。\n\n保存文件 {I(plan["count"])-I(plan["archive"])} 份    内部归档 {I(plan["archive"])} 份    关联任务 {I(plan["tasks"])} 条\n保留共享或已改动文件 {I(plan["skipped"])} 份。其他群和微信原件不受影响。\n操作前会备份数据库，已删除的文件无法撤销。\n\n待删除文件（最多列出 100 份）\n"+string.Join("\n",paths.Select(x=>S(x)));
            if(I(plan["skipped"])>0)preview+="\n\n保留文件（最多列出 20 份）\n"+string.Join("\n",Arr(plan["protected"]).Select(x=>S(x)));
            if(RemovalChoice(name,preview)!=DialogResult.OK)return;
            GuardWrite();
            var result=await Bridge(new {command="delete",rule_id,revision,mode="deep",token=S(plan["token"]),approved=true});
            lastTaskProgress=null;
            message=$"已重置该群，保留共享或已修改文件 {I(result?["skipped"])} 份。";
            if(I(result?["remaining"])>0)message+="部分临时文件未清理，请检查 "+S(result?["backup"]);
        }else return;
        var prefs=ReadScope();
        try{WriteScope(prefs with {Last=prefs.Last?.Where(x=>x!=rule_id).ToArray(),Fixed=prefs.Fixed.Where(x=>x!=rule_id).ToArray()});}
        catch(IOException){message+=" 勾选偏好写入失败。";}
        await RefreshGroupView();status.Text=message;
    }
    JsonObject? Choose(string title,JsonArray data,Func<JsonNode?,string> label){using var dialog=new Form{Text=title,StartPosition=FormStartPosition.CenterParent,Size=new Size(650,550),Font=Font,AutoScaleMode=AutoScaleMode.Dpi,MinimizeBox=false,MaximizeBox=false};
        dialog.Padding=new Padding(Dp(12));var lb=new ListBox{Dock=DockStyle.Fill,HorizontalScrollbar=true,BorderStyle=BorderStyle.None,IntegralHeight=false};var search=new AntdUI.Input{AllowClear=true,Dock=DockStyle.Top,PlaceholderText="搜索名称或标识…"};var count=new Label{Dock=DockStyle.Top,Height=Dp(34),TextAlign=ContentAlignment.MiddleLeft};var visible=new List<JsonNode?>();
        void Filter(){visible.Clear();lb.Items.Clear();foreach(var n in data){var text=label(n);if(text.Contains(search.Text,StringComparison.CurrentCultureIgnoreCase)||S(n?["account"]).Contains(search.Text,StringComparison.CurrentCultureIgnoreCase)){visible.Add(n);lb.Items.Add(text);}}count.Text=$"显示 {visible.Count} / {data.Count} 项";}
        search.TextChanged+=(_,_)=>Filter();Filter();var ok=new Button{Text="确定",Dock=DockStyle.Bottom,Height=Dp(42)};ok.Click+=(_,_)=>{if(lb.SelectedIndex>=0)dialog.DialogResult=DialogResult.OK;};dialog.Controls.Add(lb);dialog.Controls.Add(count);dialog.Controls.Add(search);dialog.Controls.Add(ok);ProductStyle.Apply(dialog);return dialog.ShowDialog(this)==DialogResult.OK&&lb.SelectedIndex>=0?visible[lb.SelectedIndex]!.AsObject():null;
    }
    async Task EditDefaults(){GuardWrite();var defaults=await Bridge(new{command="defaults_get"});using var editor=new RuleLayoutEditor(defaults as JsonObject,false,defaultsOnly:true);if(editor.ShowDialog(this)!=DialogResult.OK)return;if(!Confirm("保存新群聊默认整理规则？现有群聊不变。"))return;await Bridge(new{command="defaults_set",layout=editor.Value(),approved=true});status.Text="已保存新群聊默认规则";}
    Task QualityOverview(JsonObject rule)=>Records(rule,publicationFilter:"pending");

    string? retryGroupId;
    string retryFeedback="";
    async Task RetryGroup(JsonObject rule){
        collectRequest=true;
        try{
            await CollectionPage();
            retryGroupId=S(rule["rule_id"]);
            retryFeedback="";
            await ExecuteCollection(false,fill:true,quickIds:new[]{retryGroupId});
            if(!collecting&&retryGroupId!=null){retryGroupId=null;var note=status.Text;await QualityOverview(rule);status.Text=note;}
        }finally{collectRequest=false;}
    }
    async Task CreateRule(){GuardWrite();
        using var wizard=new GroupWizard(Bridge,nicknames);if(wizard.ShowDialog(this)!=DialogResult.OK){status.Text="已取消新增群聊，未保存规则。";return;}
        status.Text="正在保存群聊规则…";await Bridge(new{command="create",approved=true,account=wizard.Account,chat=wizard.Chat,fields=wizard.Fields});await LoadRules(false);status.Text="群聊规则已保存";if(pendingRoute=="collect"){pendingRoute=null;if(Confirm("群聊已配置，是否继续最初的收集操作？"))await Collect();else status.Text="群聊已保存，暂不收集。";}
    }
    async Task Policy(JsonObject? row=null)=>await EditLayout(row??Selected());
    async Task Migrate(JsonObject? row=null){GuardWrite();var r=row??Selected();using var f=new FolderBrowserDialog{Description="选择新的已存在保存根目录"};if(f.ShowDialog(this)!=DialogResult.OK)return;
        if(!Confirm("新保存根目录：\n"+f.SelectedPath+"\n先更新目录绑定。历史文件不会自动移动、删除或恢复；下一步可在素材档案内预览并复制选中素材。"))return;
        status.Text="正在核验并更新目录绑定…";await Bridge(new{command="destination_change",rule_id=S(r["rule_id"]),revision=I(r["revision"]),destination=f.SelectedPath,approved=true});await RefreshGroupView();status.Text="目录绑定已更新，旧文件保留";
        var updated=rows.FirstOrDefault(x=>S(x["rule_id"])==S(r["rule_id"]));if(updated!=null&&Confirm("现在打开素材档案，预览选中的历史素材迁移？"))await Records(updated);
    }
    async Task OpenRuleDirectory(JsonObject r){
        if(collecting||preparingCollection){
            var target=S(r["current_directory"]);
            var root=S(r["destination"]);
            // Before the first publication the group subfolder may not exist.
            var folder=Directory.Exists(target)?target:root;
            if(!Path.IsPathFullyQualified(folder)||folder.StartsWith(@"\\")||!Directory.Exists(folder))
                throw new IOException("当前保存位置不可用，请检查磁盘连接。");
            for(var dir=new DirectoryInfo(folder);dir!=null;dir=dir.Parent)
                if((dir.Attributes&FileAttributes.ReparsePoint)!=0)throw new IOException("保存位置包含重定向目录。");
            OpenFolder(folder);
            return;
        }
        var data=(await Bridge(new{command="open_locations",rule_id=S(r["rule_id"]),revision=I(r["revision"])}))!.AsArray();
        if(data.Count==0){status.Text="该群聊尚无可访问的素材目录，请检查保存位置或先完成收集。";return;}
        var chosen=data.Count==1?data[0]!.AsObject():Choose("选择此群聊的实际保存位置",data,n=>S(n?["label"])+" · "+S(n?["path"]));
        if(chosen==null)return;
        await Bridge(new{command="open",rule_id=S(r["rule_id"]),revision=I(r["revision"]),path=S(chosen["path"])});status.Text="已打开素材目录";
    }
    async Task InitializeLegacyArchive(){
        GuardWrite();if(!Confirm("核验所有现有群聊的历史素材档案？只读取已有数据库和文件，补录可核验的来源及保存记录。不重新读取微信、不恢复缺失文件、不移动或删除素材。"))return;
        var messages=new List<string>();var rules=rows.ToArray();int index=0;
        foreach(var r in rules){index++;string after="";int sources=0,saved=0,unknown=0,existing=0,ambiguous=0;
            try{do{status.Text=$"正在核验历史档案 {index}/{rules.Length} · {S(r["display_name"])} · 已处理 {saved+unknown+existing+ambiguous} 个文件记录";
                var result=await Bridge(new{command="legacy_backfill_apply",rule_id=S(r["rule_id"]),revision=I(r["revision"]),after,limit=50,approved=true});
                var c=result?["counts"];sources+=I(c?["source_versions_added"]);saved+=I(c?["verified_target"]);unknown+=I(c?["history_unknown"]);existing+=I(c?["existing_publication"])+I(c?["current_source_preserved"]);ambiguous+=I(c?["ambiguous_target"]);after=S(result?["next_after"]);
            }while(after.Length>0);
            messages.Add($"{S(r["display_name"])}：新增来源 {sources}，核验保存 {saved}，历史未知 {unknown}，多位置待确认 {ambiguous}，已有新版记录 {existing}");
            }catch(Exception ex){messages.Add(S(r["display_name"])+"：未全部完成，已提交批次可保留并重新执行。"+ex.Message);}
        }
        status.Text="历史档案核验结束，请查看各群聊结果";ProductNotice.Show(this,string.Join(Environment.NewLine,messages),"历史素材档案核验结果");
    }
    static string WallTime(JsonNode? node)
    {
        var raw=S(node);
        return raw.Length<19?"未知":raw.Replace('T',' ');
    }

    static string TimeBasis(JsonNode? item)=>S(item?["time_status"]) switch {
        "direct"=>"文件内记录",
        "same_message"=>"同一消息的其他版本",
        "conflict"=>"时间异常或冲突",
        _=>"无拍摄记录"
    };
    static string VersionDetail(JsonNode item)
    {
        string capture=item["capture"]==null?TimeBasis(item):WallTime(item["capture"])+" · "+TimeBasis(item)+" · "+S(item["capture_source"])+(B(item["timezone_known"])?"":"（时区未知）");
        var sent=string.Join("、",Arr(item["sent"]).Select(WallTime));
        var hints=Arr(item["filename_times"]).Select(n=>"原文件名 "+WallTime(n))
            .Concat(Arr(item["extra_times"]).Select(n=>S(n))).Concat(Arr(item["containers"]).Select(n=>"容器创建 "+WallTime(n))).ToList();
        string hintsLine=hints.Count==0?"":"\r\n参考线索（不作为拍摄时间）  "+string.Join(" · ",hints);
        return "拍摄时间  "+capture+(S(item["time_status"])=="same_message"?"（保留原文件名）":"")+"    消息发送  "+(sent.Length==0?"未知":sent)+hintsLine+
            "\r\n品质  "+string.Join("、",Arr(item["qualities"]).Select(AssetQuality))+"    SHA-256  "+S(item["digest"])[..16]+
            "\r\n保存记录  "+S(item["path"]);
    }

    async Task Versions(JsonObject rule,string view="all",int offset=0,string? compare=null)
    {
        if(dialogPage==null){await OpenDialogPage("群聊素材",d=>d.Versions(rule,view,offset,compare));return;}
        string id=S(rule["rule_id"]);int revision=I(rule["revision"]);
        var data=await Bridge(new{command="versions",rule_id=id,revision,view,offset,compare});
        if(data==null)throw new InvalidOperationException("未能读取版本记录");
        await PrepareMaterial();Reset("versions","素材库 · 版本");
        int total=I(data["total"]);
        JsonObject Pick()=>list.CurrentRow?.Tag as JsonObject??throw new InvalidOperationException("请先选择一份素材");
        AddReturn(rule);
        var filter=new ChoiceBox{AccessibleName="版本范围"};
        filter.Items.AddRange(new object[]{"全部版本","当前使用","历史版本"});
        string[] scopes={"all","current","history"};
        int activeScope=compare==null?Array.IndexOf(scopes,view):-1;
        filter.SelectedIndex=activeScope;
        if(compare!=null)filter.Text="同源对比";
        filter.SelectedIndexChanged+=async(_,_)=>{
            int index=filter.SelectedIndex;
            if(index==activeScope||index<0)return;
            filter.SelectedIndex=activeScope;
            if(compare!=null)filter.Text="同源对比";
            await Safe(()=>Versions(rule,scopes[index]));
        };
        listTools.Controls.Add(ProductStyle.Input(this,filter,140));
        if(compare!=null)Add(listTools,"退出对比",()=>Versions(rule));
        Add(listTools,"校验并定位",()=>OpenMaterial(rule,Pick(),true)).Enabled=total>0&&!collecting;
        versionPager.Height=Dp(54);
        versionPager.Visible=true;
        Add(versionPager,"上一页",()=>Versions(rule,view,offset-50,compare)).Enabled=offset>0;
        Add(versionPager,"下一页",()=>Versions(rule,view,offset+50,compare)).Enabled=offset+50<total;
        Add(versionPager,"刷新",()=>Versions(rule,view,offset,compare));
        versionPager.Controls.Add(new Label{AutoSize=true,Anchor=AnchorStyles.Left,
            Text=$"第 {offset/50+1} / {Math.Max(1,(total+49)/50)} 页 · 共 {total} 条"});
        Columns(("使用状态",11),("文件名",24),("品质",20),("分辨率",14),("大小",12),("拍摄时间",21),("依据",15));
        list.Columns[0].MinimumWidth=Dp(84);
        list.Columns[3].MinimumWidth=Dp(93);list.Columns[4].MinimumWidth=Dp(80);list.Columns[5].MinimumWidth=Dp(150);
        list.Columns[6].MinimumWidth=Dp(86);
        loading=true;
        try{
            foreach(var item in Arr(data["rows"]).OfType<JsonObject>()){
                var bytes=item["size"]?.GetValue<long>()??0;
                string size=bytes>=1048576?$"{bytes/1048576d:0.##} MB":$"{bytes/1024d:0.#} KB";
                var grades=Arr(item["qualities"]).Select(AssetQuality).Distinct().ToArray();
                var dims=string.Join(" / ",Arr(item["dimensions"]).Select(S));
                var active=B(item["current"]);
                int idx=list.Rows.Add(active?"当前使用":"历史保留",S(item["name"]),grades.FirstOrDefault()??"未知",
                    dims.Length>0?dims.Replace(" × ","×"):"—",size,item["capture"]==null?"—":WallTime(item["capture"])[..19],TimeBasis(item));
                var row=list.Rows[idx];row.Tag=item;
                row.Cells[0].Style.ForeColor=active?ProductStyle.Focus:Muted;
                row.Cells[2].ToolTipText=string.Join("\n",grades);
                row.Cells[1].ToolTipText=S(item["path"]);
            }
        }finally{loading=false;}
        MaterialColumns(list,rule,0);
        if(list.Rows.Count>0){list.CurrentCell=list.Rows[0].Cells[0];ShowDetail();}
        summary.Text=S(rule["display_name"])+"  ·  "+(compare==null?"":"同源对比  ·  ")+"当前 "+I(data["current"])+" 份    历史 "+I(data["history"])+" 份    本页 "+list.Rows.Count+" / "+total;
        status.Text=total==0?"这个范围没有保存记录":"双击行打开保存文件 · 选中一行查看时间依据";
    }

    Task OpenPage()=>CollectionPage();
    static void OpenFolder(string path){if(!Directory.Exists(path))throw new InvalidOperationException("目录不存在："+path);Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}
    async Task<JsonNode?> CheckCommand(string file,string command){var r=await Run(file,new[]{command});Write(r.text);if(r.code!=0)throw new InvalidOperationException("检查未通过，请在设置与维护中查看诊断日志。");return JsonNode.Parse(r.text);}

    static string StateLabel(bool? ok)=>ok switch{true=>"可用",false=>"需修复",null=>"未检查"};
    static string CheckedComponent(JsonNode? result)=>StateLabel(result is JsonValue value&&value.TryGetValue<bool>(out var available)?available:null);
    static string CheckedVersion(JsonNode? result)=>result is JsonValue value&&value.TryGetValue<string>(out var version)?
        (string.IsNullOrWhiteSpace(version)?"需修复":"可用"):"未检查";

    JsonNode ProviderLock()=>JsonNode.Parse(File.ReadAllText(Path.Combine(project,"config","upstream.lock.json")))!;
    Task OpenProvider(){
        var url=S(ProviderLock()["provider"]?["project"]);
        if(!Uri.TryCreate(url,UriKind.Absolute,out var uri)||uri.Scheme!="https"||uri.Host!="github.com"||
           !uri.IsDefaultPort||uri.UserInfo.Length>0||uri.Segments.Length!=3)
            throw new InvalidOperationException("组件项目链接无效。");
        Process.Start(new ProcessStartInfo(uri.AbsoluteUri){UseShellExecute=true});
        return Task.CompletedTask;
    }
    static string ReaderStatus(JsonNode? local,string target){
        if(local?["selection"] is not JsonObject selection)return "未检查";
        if(S(selection["active"]).Length==0)return "未配置读取环境";
        var installed=S(local["installed_version"]);
        if(installed.Length==0)return "已选环境，未检测到安装版本";
        return installed==target||B(local?["active_reviewed"])?"已安装":"与指定版本不符，请检查";
    }
    async Task CheckEnvironment()
    {
        bool initialized=File.Exists(Path.Combine(Root,".wmf-project.json"));
        void EnvironmentRows(string state){
            loading=true;
            try{
                list.Rows.Clear();Columns(("检查项目",29),("当前状态",35),("本机版本",36));
                foreach(var name in new[]{"Windows x64","Python 3.12 x64","SQLite","图像处理 · Pillow","FFmpeg","FFprobe","电脑微信客户端"})
                    list.Rows.Add(name,state,"—");
                list.Rows.Add("微信读取组件",initialized&&!collecting?state:"未检查","—");
            }finally{loading=false;}
        }
        EnvironmentRows("检查中");
        summary.Text="正在检查本地环境。";
        JsonNode? environment;
        try{environment=await CheckCommand("foundation.py","environment");}
        catch{
            summary.Text="本地环境检查失败，可重新检查。";
            EnvironmentRows("未检查");
            throw;
        }
        var system=environment?["data"];
        if(system is not JsonObject){
            summary.Text="未取得环境检查结果。";
            EnvironmentRows("未检查");
            return;
        }
        var spec=ProviderLock();
        var package=S(spec["provider"]?["package"]);
        var target=S(spec["candidate"]?["version"]);
        string candidate=collecting?"收集中，暂缓检查":initialized?"未检查":"未初始化";
        string installed="";
        if(initialized&&!collecting){
            try{
                var local=await CheckCommand("runtime_manager.py","status");
                candidate=ReaderStatus(local,target);installed=S(local?["installed_version"]);
            }catch(Exception ex){Write(ex.Message);}
        }
        loading=true;
        try{
            list.Rows.Clear();Columns(("检查项目",29),("当前状态",35),("本机版本",36));
            void Row(string name,string state,string version){
                list.Rows.Add(name,state,string.IsNullOrWhiteSpace(version)?"—":version);
            }
            Row("Windows x64",S(system["system"]).Length==0?"未检查":StateLabel(S(system["system"])=="Windows"&&Environment.Is64BitOperatingSystem),S(system["os_version"]));
            Row("Python 3.12 x64",CheckedComponent(system["python_target_match"]),S(system["python"]));
            Row("SQLite",CheckedVersion(system["sqlite"]),S(system["sqlite"]));
            Row("图像处理 · Pillow",system.AsObject().ContainsKey("pillow")&&system["pillow"]==null?"需修复":CheckedVersion(system["pillow"]),S(system["pillow"]));
            foreach(var key in new[]{"ffmpeg","ffprobe"}){
                string version=S(system[key+"_version"]);
                Row(key=="ffmpeg"?"FFmpeg":"FFprobe",B(system[key])&&version.Length==0?"已找到，版本未识别":CheckedComponent(system[key]),version);
            }
            var wxVersion=S(system["wechat_version"]);
            if(wxVersion.Length==0)wxVersion=DetectWeChatVersion()??"";
            var (wxState,wxAdvice)=WeChatCompatibility(wxVersion);
            Row("电脑微信客户端",wxState,wxVersion);
            Row("微信读取组件",candidate,installed);
        }finally{loading=false;}
        var (_,envAdvice)=WeChatCompatibility(S(system["wechat_version"]).Length>0?S(system["wechat_version"]):DetectWeChatVersion());
        summary.Text=initialized?$"微信读取组件   {package}    ·    初始基线版本 {target}":"请先初始化独立运行目录。";
        detail.Text=(envAdvice!=null?envAdvice+"\r\n\r\n":"")+"微信读取组件负责读取已授权的群聊消息和提取素材。仅使用本机选定的环境。\r\n本机版本来自本地检测，— 表示不适用或未取得版本。在「微信读取组件」中点击「检查线上版本」，可从更新弹窗打开项目主页。";
        Write("独立运行目录："+Root+" | 工程："+project);
    }
    async Task EnvironmentPage()
    {
        Reset("environment","环境维护");if(dialogPage!=null)ReturnButton();
        if(!File.Exists(Path.Combine(Root,".wmf-project.json"))){
            Add(actions,"初始化运行目录",async()=>{
                GuardWrite();
                if(!Confirm("初始化独立运行目录？不接管旧工程。"))return;
                await CheckCommand("foundation.py","init");
                var next=pendingRoute;pendingRoute=null;
                if(next!=null)await Route(next);else await EnvironmentPage();
            });
        }
        Add(actions,"环境检查",CheckEnvironment,primary:true);

        AddMenu("维护",
            ("撤销收集授权",async()=>{
                if(!Confirm("撤销全部已保存的收集授权？"))return;
                await Service(new {command="revoke"});status.Text="授权已撤销";
            },true),
            ("打开日志目录",()=>{OpenFolder(Path.Combine(Root,"logs"));return Task.CompletedTask;},false));
        ResizeRegions();await CheckEnvironment();
    }
    async Task CandidateStatus()
    {
        var contract=ProviderLock();
        string candidate=S(contract?["candidate"]?["version"]);
        string selected="未检查",previous="未检查",lockState="未检查";
        bool initialized=File.Exists(Path.Combine(Root,".wmf-project.json"));
        if(initialized&&!collecting){
            var local=await CheckCommand("runtime_manager.py","status");
            if(local?["selection"] is JsonObject selection){
                selected=ReaderStatus(local,candidate)+"  "+S(local?["installed_version"]);
                previous=S(selection["previous"]).Length==0?"无":S(local?["previous_version"])+" · 可回退";
            }
            if(local?["wheel_count"] is JsonValue count&&count.TryGetValue<int>(out var wheels))
                lockState=wheels>0?"已准备，需核对审查状态":"待准备";
        }
        Info(("组件名称",S(contract?["provider"]?["package"])),("初始基线版本",candidate.Length==0?"未知":candidate),("本机读取环境",selected),("上一套环境",previous),
            ("本地依赖包",lockState),("自动激活策略",contract?["activation_allowed"] is JsonValue allow&&allow.TryGetValue<bool>(out var unlocked)&&!unlocked?"仅允许已审核版本":"已开放"));
        summary.Text=!initialized?"请先在环境维护中初始化运行目录。":
            collecting?"收集运行中，暂缓检查读取环境。":"用于读取已授权的群聊消息和提取素材。检查线上版本不会自动升级。";
        detail.Text="本机读取环境显示当前使用的版本。升级后可通过高级维护恢复上一套环境。";
    }
    async Task UpdatePage()
    {
        Reset("update","微信读取组件");if(dialogPage!=null)ReturnButton();
        Add(actions,"刷新本机版本",CandidateStatus,primary:true);
        Add(actions,"检查线上版本",async()=>{
            JsonNode? local;
            string latest;
            try{
                var info=await Bridge(new {command="upstream_status"});
                latest=S(info?["pypi_current"]);
                if(!System.Version.TryParse(latest,out _))throw new InvalidOperationException("未取得有效版本号");
                local=await CheckCommand("runtime_manager.py","status");
            }catch(Exception ex){
                Write(ex.Message);
                ProductNotice.Show(this,"检查版本失败，请检查网络和本机组件状态后重试。","微信读取组件");
                return;
            }
            string installed=S(local?["installed_version"]),eligible=S(local?["reviewed_version"]),updateId=S(local?["update_id"]);
            bool current=System.Version.TryParse(installed,out var active);
            var online=System.Version.Parse(latest);
            bool allowed=current&&B(local?["update_allowed"])&&updateId.Length>0&&
                System.Version.TryParse(eligible,out var target)&&target>active&&target<=online;
            string state=!current?"未检测到已安装版本，请在高级维护中安装已审核版本。":
                online<=active?"当前已是最新版本，无需更新。":
                allowed?(eligible==latest?$"可更新至 {eligible}。":$"最新版本尚未通过兼容性审核，本次可更新至 {eligible}。"):
                "发现新版本，尚无可安装的已审核更新。请保留当前版本。";
            using var dialog=new Form{Text="检查微信读取组件更新",Font=Font,StartPosition=FormStartPosition.CenterParent,
                ShowInTaskbar=false,Size=new Size(Dp(660),Dp(355)),MinimumSize=new Size(Dp(590),Dp(330)),Padding=new Padding(Dp(18))};
            var title=new Label{Text=state,Dock=DockStyle.Top,Height=Dp(58),Font=new Font(Font,FontStyle.Bold)};
            var body=new MessageBody{Dock=DockStyle.Fill,
                Text=$"本机版本    {(current?installed:"未安装")}\r\n线上最新    {latest}\r\n\r\n已审核版本指经过本程序兼容性验证、可用于读取微信素材的版本。组件发布新版后需要单独验证。\r\n"+
                (allowed?"更新成功后保留上一套环境，可在高级维护中回退。更新失败不会切换版本。":"可打开项目主页查看组件更新内容。")};
            var buttons=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=Dp(58),FlowDirection=FlowDirection.RightToLeft,Padding=new Padding(0,Dp(10),0,0)};
            var update=new Button{Text=allowed?"更新读取组件至 "+eligible:"更新读取组件",Width=Dp(225),Height=Dp(38),Enabled=allowed&&!collecting,DialogResult=DialogResult.OK};
            var cancel=new Button{Text="取消更新",Width=Dp(110),Height=Dp(38),DialogResult=DialogResult.Cancel};
            var project=new Button{Text="打开项目主页",Width=Dp(145),Height=Dp(38)};
            project.Click+=async(_,_)=>{try{await OpenProvider();}catch(Exception ex){ProductNotice.Show(dialog,ex.Message,"打开项目主页");}};
            buttons.Controls.AddRange(new Control[]{update,cancel,project});
            dialog.Controls.AddRange(new Control[]{body,title,buttons});dialog.CancelButton=cancel;
            ProductStyle.Apply(dialog);ProductStyle.Button(update,allowed);
            dialog.Shown+=(_,_)=>cancel.Focus();
            if(dialog.ShowDialog(this)!=DialogResult.OK||!allowed)return;
            GuardWrite();
            await Service(new {command="runtime",args=new[]{"update-reviewed",updateId}});
            await CandidateStatus();
        });
        AddMenu("高级维护",
            ("准备指定版本依赖",async()=>{
                if(!Confirm("联网刷新当前锁定版本的依赖？"))return;
                await Service(new {command="runtime",args=new[]{"resolve","--refresh"}});
                await CandidateStatus();
            },true),
            ("安装已审核版本",Install,true),
            ("回退读取环境",async()=>{
                var local=await CheckCommand("runtime_manager.py","status");
                string previous=S(local?["previous_version"]);
                if(previous.Length==0){ProductNotice.Show(this,"暂无可回退版本。成功升级后会自动保留上一版。");return;}
                if(!Confirm($"确认恢复微信读取组件 {previous}？当前版本将保留为上一版。"))return;
                await Service(new {command="runtime",args=new[]{"rollback"}});
                await CandidateStatus();
            },true));
        summary.Text="正在读取本机组件状态…";
        ResizeRegions();await CandidateStatus();
    }
    async Task Install(){GuardWrite();var result=await Run("runtime_manager.py",new[]{"status"});var j=JsonNode.Parse(result.text);string key=S(j?["lock_sha256"]);if(result.code!=0||key.Length!=64)throw new InvalidOperationException("请先准备并审核依赖锁。");if(!Confirm("将安装以下依赖锁（第三方代码会执行）：\n"+key+"\n请确保你已审核本地依赖锁。"))return;await Service(new {command="runtime",args=new[]{"install","--approve-lock",key}});if(Confirm("启用这个已审核的读取环境？")){await Service(new {command="runtime",args=new[]{"select",key}});var next=pendingRoute;pendingRoute=null;if(next!=null){await Route(next);return;}}await CandidateStatus();}
}

internal sealed partial class ProductForm
{
    bool fillActive, pauseRequested;
    protected override bool ShowWithoutActivation => entry=="collect" && !acceptance && !ready && WindowState==FormWindowState.Minimized;

    async Task ToggleFillPause()
    {
        if(!collecting || activeRun==null || !fillActive)return;
        var id=activeRun;
        var result=await Service(new {command="fill_pause",run_id=id,paused=!pauseRequested});
        if(activeRun!=id)return;
        pauseRequested=B(result?["paused"]);
        status.Text=pauseRequested?"已请求暂停，当前操作安全结束后等待。最多等待 60 分钟。":"已继续补录";
        ApplyTaskControls();
    }

    async Task ManualQueue(string? selected=null)
    {
        GuardWrite();
        var scopeIds=selected==null?checkedGroups:new HashSet<string>{selected};
        if(scopeIds==null||scopeIds.Count==0){status.Text="请至少勾选一个群聊。";return;}
        var rules=(await ReadRules()).Where(x=>B(x["enabled"])&&scopeIds.Contains(S(x["rule_id"]))).ToArray();
        if(rules.Length!=scopeIds.Count){status.Text="群聊规则已变化，请返回收集页重新勾选。";return;}
        var rule=rules.FirstOrDefault(r=>S(r["rule_id"])==selected)??rules[0];
        string id=S(rule["rule_id"]);int revision=I(rule["revision"]);
        using var dialog=new Form{Text="人工补录",Size=new Size(Dp(1120),Dp(740)),MinimumSize=new Size(Dp(740),Dp(520)),StartPosition=FormStartPosition.CenterParent,ShowInTaskbar=false,Font=Font,Padding=new Padding(Dp(14))};
        var pane=new Panel{Dock=DockStyle.Fill};
        var tools=new StableFlow{Dock=DockStyle.Top,AutoSize=true,WrapContents=true,Padding=new Padding(0,0,0,Dp(6))};
        var filter=new ChoiceBox{Width=Dp(175),AccessibleName="补录类型"};
        foreach(var title in new[]{"可人工处理","附件待核实","全部记录"})filter.Items.Add(title);
        filter.SelectedIndex=0;
        tools.Controls.Add(filter);
        var counts=new Label{Dock=DockStyle.Top,Height=Dp(38),TextAlign=ContentAlignment.MiddleLeft};
        dialog.Resize+=(_,_)=>tools.MaximumSize=new Size(Math.Max(1,dialog.ClientSize.Width-dialog.Padding.Horizontal),0);
        
        var decision=new Panel{Dock=DockStyle.Bottom,Height=Dp(156),Visible=false};
        var promptText=new MessageBody{Dock=DockStyle.Fill};
        var confirmBar=new StableFlow{Dock=DockStyle.Bottom,Height=Dp(48)};
        var yes=new Button{Width=Dp(115),Height=Dp(38)};
        var no=new Button{Text="取消",Width=Dp(90),Height=Dp(38)};
        confirmBar.Controls.AddRange(new Control[]{yes,no});decision.Controls.Add(promptText);decision.Controls.Add(confirmBar);
        TaskCompletionSource<bool>? pending=null;
        yes.Click+=(_,_)=>pending?.TrySetResult(true);
        no.Click+=(_,_)=>pending?.TrySetResult(false);
        async Task<bool> InlineDecision(string prompt,string details,string proceed){
            pending=new(TaskCreationOptions.RunContinuationsAsynchronously);
            yes.Text=proceed;promptText.Text=prompt+"\r\n"+details;decision.Visible=true;no.Focus();
            try{return await pending.Task;}finally{pending=null;decision.Visible=false;}
        }
        bool working=false;
        dialog.FormClosing+=(_,e)=>{if(working){e.Cancel=true;pending?.TrySetResult(false);}};
        async Task RunLocal(Func<Task> work){
            if(working)return;
            working=true;tools.Enabled=pane.Enabled=false;
            try{await work();}catch(Exception ex){counts.Text="操作未完成 · "+ex.Message;}
            finally{working=false;tools.Enabled=pane.Enabled=true;}
        }
        Button ActionButton(string text,Func<Task> work){
            var btn=new Button{Text=text,Width=Dp(124),Height=Dp(40)};
            btn.Click+=async(_,_)=>await RunLocal(work);tools.Controls.Add(btn);return btn;
        }
        var grid=new BufferedGrid{Dock=DockStyle.Fill,ReadOnly=true,MultiSelect=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,
            AllowUserToAddRows=false,RowHeadersVisible=false,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};
        foreach(var col in new[]{"群聊","状态","发送时间","类型","消息编号","原因 / 品质"})
            grid.Columns.Add(new DataGridViewTextBoxColumn{HeaderText=col,MinimumWidth=Dp(76)});
        grid.Columns[0].FillWeight=190;grid.Columns[2].FillWeight=180;grid.Columns[5].FillWeight=180;
        string State(JsonNode row)=>S(row["state"]) switch{"saved"=>"已人工收录","unpublished"=>"待发布",_=>S(row["reason"])=="VIDEO_ORIGINAL_EXPIRED"?"原视频过期":S(row["reason"])=="VIDEO_EXPIRED_OR_DELETED"?"过期或已删除":"待补录"};
        string Kind(JsonNode row)=>S(row["kind"]) switch{"image"=>"图片","video"=>"视频",_=>"附件待核实"};
        var owners=new Dictionary<JsonNode,JsonObject>();
        async Task<JsonNode[]> LoadSelected(){
            owners.Clear();
            foreach(var r in rules){
                var items=Arr(await Bridge(new{command="manual_list",rule_id=S(r["rule_id"]),revision=I(r["revision"])}));
                foreach(var item in items)if(item!=null)owners.Add(item,r);
            }
            return owners.Keys.ToArray();
        }
        var data=await LoadSelected();
        bool CanImport(JsonNode x)=>S(x["state"])=="unpublished"||S(x["state"])=="pending"&&S(x["kind"]) is "image" or "video"&&S(x["reason"])!="PUBLISH_INTENT";
        void Render(){
            grid.Rows.Clear();
            int available=0,unknown=0;
            foreach(var row in data.Where(x=>x!=null).OrderBy(x=>S(x!["state"])=="saved")){
                var x=row!;bool can=CanImport(x),check=!can&&S(x["state"])=="pending";
                if(can)available++;if(check)unknown++;
                if(filter.SelectedIndex==0&&!can||filter.SelectedIndex==1&&!check)continue;
                var i=grid.Rows.Add(S(owners[x]["display_name"]),check?"待核实":State(x),LocalDate(S(x["sent"])),Kind(x),S(x["number"]),
                    S(x["state"])=="pending"?ReasonText(S(x["reason"])):"人工确认 · 未认证原件");
                grid.Rows[i].Tag=x;
            }
            counts.Text=$"可人工处理 {available} 条    ·    附件待核实 {unknown} 条    ·    已人工收录 {data.Count(x=>S(x?["state"])=="saved")} 条";
            Detail();
        }
        var note=new MessageBody{Dock=DockStyle.Bottom,Height=Dp(112)};
        JsonNode? Pick()=>grid.CurrentRow?.Tag as JsonNode;
        string Describe(JsonNode x)=>$"{S(owners[x]["display_name"])} · {LocalDate(S(x["sent"]))} · {Kind(x)}\r\n发送者 {S(x["sender"])}   消息编号 {S(x["number"])}   顺序号 {S(x["seq"])}";
        var copy=ActionButton("复制定位信息",()=>{if(Pick() is JsonNode x)Clipboard.SetText(Describe(x));return Task.CompletedTask;});
        Button apply=null!;
        apply=ActionButton("导入或继续发布",Import);
        void Detail(){
            var x=Pick();copy.Enabled=x!=null;apply.Enabled=x!=null&&CanImport(x);
            note.Text=x==null?"当前筛选下没有记录，可切换上方类型查看其他待办。":Describe(x)+"\r\n"+
                (S(x["state"])=="saved"?S(x["path"]):!CanImport(x)?"请在微信中核对原消息是否含文件。类型未确认，暂不能导入。":S(x["reason"])=="VIDEO_ORIGINAL_EXPIRED"?"微信原视频已过期。保留普通版，不再自动点击下载。手机导入后可从本地补收。":S(x["reason"])=="VIDEO_EXPIRED_OR_DELETED"?"不再自动点开。手机导入后会检查本地视频，也可手动选择对应文件。":"先尝试自动补录。若仍未取到，请定位原消息并选择对应文件，原文件不移动。");
        }
        grid.SelectionChanged+=(_,_)=>Detail();
        tools.AutoScroll=true;
        ActionButton("从旧库补录",async()=>{
            GuardWrite();
            if(Pick() is not JsonNode row){note.Text="请先选择需要补录的群的一条记录。";return;}
            var group=owners[row];
            var rule_id=S(group["rule_id"]);
            var rev=I(group["revision"]);
            using var old=new OpenFileDialog{Title="选择旧工作目录中的 configured.db",Filter="旧归档记录|configured.db",CheckFileExists=true};
            if(old.ShowDialog(dialog)!=DialogResult.OK)return;
            using var archive=new FolderBrowserDialog{Description="选择旧素材保存目录（包含群文件夹）",UseDescriptionForTitle=true};
            if(archive.ShowDialog(dialog)!=DialogResult.OK)return;
            var database=old.FileName;
            var folder=archive.SelectedPath;
            note.Text="正在逐条核对消息身份、文件摘要及可读性…";
            var preview=await Bridge(new{command="backup_preview",rule_id,revision=rev,database,folder});
            int total=I(preview?["count"]);
            if(total==0){note.Text="本群没有匹配的待办照片或视频。请核对旧记录与素材目录。";return;}
            if(!await InlineDecision("为「"+S(group["display_name"])+"」补录 "+total+" 条待办？",
                folder+" → "+S(group["destination"])+"。保留旧文件，逐条标为人工补录。中断后可重新核对剩余项。","确认补录")){
                note.Text="已取消，未补录。";return;
            }
            var result=await Bridge(new{command="backup_apply",rule_id,revision=rev,database,folder,plan=S(preview?["plan"]),approved=true});
            await Reload();
            note.Text="已保存 "+I(result?["saved"])+" / "+total+" 条。";
        });
        async Task Import(){
            GuardWrite();
            if(Pick() is not JsonNode x)return;
            rule=owners[x];id=S(rule["rule_id"]);revision=I(rule["revision"]);
            string token=S(x["token"]),path="",sha=S(x["digest"]);
            if(S(x["state"])=="saved"){note.Text="已收录，无需重复导入。";return;}
            if(S(x["state"])=="pending"){
                if(S(x["kind"]) is not ("image" or "video")){note.Text="附件类型或子项未核实，保留待办。";return;}
                using var choose=new OpenFileDialog{Title="选择这条消息的文件，文件名不限",CheckFileExists=true};
                if(choose.ShowDialog(dialog)!=DialogResult.OK)return;
                path=choose.FileName;
                var preview=await Bridge(new{command="manual_preview",rule_id=id,revision,token,path});
                sha=S(preview?["sha256"]);
                if(sha.Length!=64)throw new InvalidOperationException("消息状态已变化，请刷新。");
                var warning=I(preview?["duplicates"])>0?"\n该内容已有归档，确认关联到这条消息？":"";
                string filename=Path.GetFileName(path);
                if(filename.Length>26)filename=filename[..12]+"…"+filename[^12..];
                if(!await InlineDecision("确认将「"+filename+"」关联到当前消息？"+(warning.Length>0?" 已有相同文件。":"")+" 标注为人工确认，不认证为原件。",
                    Describe(x)+"\r\n"+path+"\r\nSHA-256 "+sha+warning+"\r\n目标目录 "+S(rule["destination"]),"确认导入"))return;
            }else if(!await InlineDecision("将已归档文件继续保存到原规则目录？",Describe(x)+"\r\n"+S(rule["destination"]),"继续发布"))return;
            var result=await Bridge(new{command="manual_apply",rule_id=id,revision,token,path,sha256=sha,approved=true});
            await Reload();
            note.Text=S(result?["state"])=="saved"?"已人工收录 · "+S(result?["path"]):"已入档，目标尚未发布。检查目录后继续发布。";
        }
        async Task Reload(){
            grid.Rows.Clear();copy.Enabled=apply.Enabled=false;
            data=await LoadSelected();
            Render();
        }
        filter.SelectedIndexChanged+=(_,_)=>Render();
        pane.Controls.Add(grid);pane.Controls.Add(note);
        dialog.Controls.AddRange(new Control[]{pane,decision,counts,tools});
        ProductStyle.Apply(dialog);ProductStyle.Button(apply,true);ProductStyle.Button(yes,true);
        Render();
        feedbackTimer.Stop();elapsed.Text="";
        dialog.Text=selected==null?$"人工补录 · 已选 {rules.Length} 个群聊":"人工补录 · "+S(rule["display_name"]);
        dialog.KeyPreview=true;
        dialog.KeyDown+=(_,e)=>{
            if(e.KeyData!=Keys.Escape)return;
            e.SuppressKeyPress=true;
            dialog.Close();
        };
        dialog.ShowDialog(this);
        if(page=="collect")await RefreshCounts();

    }
}
