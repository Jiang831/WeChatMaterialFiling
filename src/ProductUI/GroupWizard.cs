using System.Drawing;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows.Forms;

// One owner window, immutable account/chat selection; no write until final confirmation.
internal sealed class GroupWizard : Form
{
    readonly Func<object,Task<JsonNode?>> call;
    readonly TableLayoutPanel body=new(){Dock=DockStyle.Fill,ColumnCount=1,RowCount=3};
    readonly Label heading=new(){Dock=DockStyle.Fill,Padding=new Padding(12)};
    readonly Panel host=new(){Dock=DockStyle.Fill};
    readonly FlowLayoutPanel footer=new(){Dock=DockStyle.Fill,FlowDirection=FlowDirection.RightToLeft,Padding=new Padding(4)};
    readonly Button next=new(){Text="下一步",Width=110,Height=38},back=new(){Text="上一步",Width=100,Height=38},cancel=new(){Text="取消",Width=90,Height=38};
    Label feedback=new(){AutoSize=true};
    JsonArray accounts=new(),groups=new(); JsonObject? account,group; JsonObject? defaults; RuleLayoutEditor? editor;
    bool loading,cancelPending; int stage; string searchAccount="",searchGroup="";
    readonly System.Windows.Forms.Timer ticker=new(){Interval=500}; DateTime started; string phase="";
    internal string Account=>account?["account"]?.GetValue<string>()??"";
    internal string Chat=>group?["chat"]?.GetValue<string>()??"";
    internal object Fields=>editor!.CreateFields();
    static string S(JsonNode? n)=>n?.GetValue<string>()??"";
    readonly Dictionary<string,string> nicknames;
    public GroupWizard(Func<object,Task<JsonNode?>> bridge,Dictionary<string,string> names)
    {
        call=bridge;nicknames=names;Text="新增群聊 · 收集规则向导";StartPosition=FormStartPosition.CenterParent;Size=new Size(800,760);MinimumSize=new Size(360,360);AutoScaleMode=AutoScaleMode.Dpi;
        body.RowStyles.Add(new RowStyle(SizeType.Absolute,52));body.RowStyles.Add(new RowStyle(SizeType.Percent,100));body.RowStyles.Add(new RowStyle(SizeType.Absolute,62));body.Controls.Add(heading,0,0);body.Controls.Add(host,0,1);body.Controls.Add(footer,0,2);footer.Controls.AddRange(new Control[]{next,back,cancel});Controls.Add(body);
        void FitWizard(){
            int Px(int n)=>ProductStyle.Dp(this,n);
            body.RowStyles[0].Height=Px(52);body.RowStyles[2].Height=footer.Visible?Px(62):0;
            foreach(var b in new[]{next,back,cancel})b.Size=new Size(Px(106),Px(38));
        }
        Shown+=(_,_)=>FitWizard();DpiChanged+=(_,_)=>FitWizard();
        next.Click+=async(_,_)=>await Next();back.Click+=(_,_)=>Back();cancel.Click+=(_,_)=>RequestCancel();ticker.Tick+=(_,_)=>feedback.Text=phase+" · 已等待 "+(int)(DateTime.UtcNow-started).TotalSeconds+" 秒";
        FormClosing+=(_,e)=>{if(loading){e.Cancel=true;RequestCancel();}};FormClosed+=(_,_)=>ticker.Dispose();Disposed+=(_,_)=>editor?.Dispose();Shown+=async(_,_)=>await LoadAccounts();ProductStyle.Apply(this);ProductStyle.Button(next,true);
    }
    protected override bool ProcessCmdKey(ref Message message,Keys keyData)
    {
        if(keyData==Keys.Escape){RequestCancel();return true;}
        return base.ProcessCmdKey(ref message,keyData);
    }
    void RequestCancel(){if(loading){cancelPending=true;phase="已请求取消，等待当前只读操作结束";feedback.Text=phase;cancel.Enabled=false;}else DialogResult=DialogResult.Cancel;}
    void ClearHost(){foreach(Control c in host.Controls.Cast<Control>().ToArray()){host.Controls.Remove(c);if(c!=editor)c.Dispose();else c.Hide();} }
    void Header(int n,string title){pendingChoice=null;commitChoice=null;stage=n;heading.Text=$"{n} / 4   {title}";back.Enabled=n>1;next.Enabled=false;footer.Visible=true;body.RowStyles[2].Height=ProductStyle.Dp(this,62);next.Text=n==4?"确认保存":"下一步";}
    async Task LoadStepAsync(string text,Func<Task> fn){loading=true;started=DateTime.UtcNow;phase=text;ClearHost();feedback=new Label{AutoSize=true};Header(stage==0?1:stage,text);back.Enabled=false;feedback.Text=text;var panel=new FlowLayoutPanel{Dock=DockStyle.Fill,FlowDirection=FlowDirection.TopDown,Padding=new Padding(20)};panel.Controls.Add(feedback);panel.Controls.Add(new ProgressBar{Style=ProgressBarStyle.Marquee,Width=220,Height=12});host.Controls.Add(panel);ticker.Start();try{await fn();}catch(Exception ex){if(!cancelPending){feedback.Text="读取未完成："+ex.Message;next.Text="重试";next.Enabled=true;back.Enabled=stage>1;}}finally{loading=false;ticker.Stop();if(cancelPending)DialogResult=DialogResult.Cancel;}}
    Func<Task>? fillProfiles;
    async Task LoadAccounts(){
        stage=1;
        await LoadStepAsync("正在读取微信账号",async()=>{
            accounts=(await call(new{command="accounts",approved=true,profiles=true}))!.AsArray();
            if(cancelPending)return;
            foreach(var row in accounts.OfType<JsonObject>()){
                string name=S(row["cached_name"]);
                if(name.Length>0)nicknames[S(row["account"])]=name;
            }
            ticker.Stop();
            AccountPage();
            if(fillProfiles!=null)await fillProfiles();
        });
    }
    async Task LoadGroups(){stage=2;await LoadStepAsync("正在读取群聊列表",async()=>{groups=(await call(new{command="groups",approved=true,account=Account}))!.AsArray();var existing=(await call(new{command="list"}))!.AsArray().Where(n=>S(n?["account"])==Account).Select(n=>S(n?["chat"])).ToHashSet();configured=existing;defaults=await call(new{command="defaults_get"}) as JsonObject;if(!cancelPending)GroupPage();});}
    HashSet<string> configured=new(); bool selectionReady; JsonObject? pendingChoice; Action<JsonObject>? commitChoice;
    void SelectionPage(JsonArray data,Func<JsonObject,string> label,Func<JsonObject,bool> allowed,JsonObject? selected,string query,Action<string> remember,Action<JsonObject> choose){ClearHost();selectionReady=true;commitChoice=choose;var grid=new DataGridView{Dock=DockStyle.Fill,ReadOnly=true,AllowUserToAddRows=false,AllowUserToDeleteRows=false,RowHeadersVisible=false,SelectionMode=DataGridViewSelectionMode.FullRowSelect,MultiSelect=false,AutoSizeColumnsMode=DataGridViewAutoSizeColumnsMode.Fill};grid.Columns.Add("name",stage==1?"微信账号标识（wxid）":"群聊名称");if(stage==1){
            grid.Columns.Add("nickname","微信昵称");
            grid.Columns[0].FillWeight=60;grid.Columns[1].FillWeight=40;
        }
        var input=new AntdUI.Input{AllowClear=true,Dock=DockStyle.Top,PlaceholderText="搜索名称或标识…",Text=query};var count=new Label{Dock=DockStyle.Bottom,Height=ProductStyle.Dp(this,34)};
        bool filtering=false;void Filter(){filtering=true;var keep=grid.CurrentRow?.Tag as JsonObject??selected;string key=stage==1?"account":"chat";grid.Rows.Clear();foreach(var n in data.OfType<JsonObject>()){var title=label(n);
            string id=S(n["account"]);
            string nickname=stage==1?nicknames.GetValueOrDefault(id,""):"";
            if(!nickname.Contains(input.Text,StringComparison.CurrentCultureIgnoreCase)&&!title.Contains(input.Text,StringComparison.CurrentCultureIgnoreCase)&&!S(n[stage==1?"account":"chat"]).Contains(input.Text,StringComparison.OrdinalIgnoreCase))continue;int i=stage==1?grid.Rows.Add(title,nickname.Length>0?nickname:""):grid.Rows.Add(title);grid.Rows[i].Tag=n;grid.Rows[i].Cells[0].ToolTipText=S(n[stage==1?"account":"chat"]);if(keep!=null&&S(n[key])==S(keep[key]))grid.CurrentCell=grid.Rows[i].Cells[0];}count.Text=data.Count==0?(stage==1?"未发现可用微信账号。":"当前账号未返回群聊。"):$"显示 {grid.Rows.Count} / {data.Count} 项"+(grid.Rows.Count==0?" · 无匹配记录":"");filtering=false;Selection();}
        void Selection(){var row=grid.CurrentRow?.Tag as JsonObject;pendingChoice=row!=null&&allowed(row)?row:null;next.Enabled=pendingChoice!=null;}
        grid.SelectionChanged+=(_,_)=>{if(!filtering)Selection();};input.TextChanged+=(_,_)=>{remember(input.Text);Filter();};host.Controls.Add(grid);
        fillProfiles=null;
        if(stage==1&&data.Count>0){
            var read=new Button{Dock=DockStyle.Bottom,Height=ProductStyle.Dp(this,42),Text="刷新所选账号昵称"};
            host.Controls.Add(read);
            host.Controls.Add(new Label{Dock=DockStyle.Bottom,Height=ProductStyle.Dp(this,44),TextAlign=ContentAlignment.MiddleLeft,Text="仅操作你有权访问的账号。昵称缓存在本机，选定账号后才读取群聊列表，不发送消息。"});
            async Task<string> Fetch(string id,bool automatic){
                var result=await call(new{command="account_profile",approved=true,account=id,cache=true,automatic});
                var name=S(result?["nickname"]).Trim();
                if(name.Length>0){nicknames[id]=name;Filter();}
                if(result?["saved"]?.GetValue<bool>()!=true)return "昵称缓存未保存";
                return name.Length>0?"":"未读取到昵称";
            }
            fillProfiles=async()=>{
                var pending=data.OfType<JsonObject>().Where(n=>!n.ContainsKey("cached_name")&&!nicknames.ContainsKey(S(n["account"]))).ToArray();
                if(pending.Length==0)return;
                feedback=count;
                grid.Enabled=input.Enabled=next.Enabled=read.Enabled=false;
                int errors=0;
                try{
                    for(int i=0;i<pending.Length&&!cancelPending;i++){
                        count.Text=$"正在读取昵称 {i+1} / {pending.Length}，以后优先使用本机缓存";
                        try{if(await Fetch(S(pending[i]["account"]),true)!="")errors++;}
                        catch(Exception){errors++;}
                        next.Enabled=false;
                    }
                }finally{
                    grid.Enabled=input.Enabled=read.Enabled=true;
                    Filter();
                    if(errors>0)count.Text+=$" · {errors} 项未读到或未缓存，可选中后刷新";
                }
            };
            read.Click+=async(_,_)=>{
                if(loading||grid.CurrentRow?.Tag is not JsonObject row)return;
                string id=S(row["account"]);
                loading=true;feedback=count;
                grid.Enabled=input.Enabled=next.Enabled=read.Enabled=false;
                read.Text="正在读取所选账号昵称…";
                try{
                    var issue=await Fetch(id,false);
                    if(issue.Length>0)count.Text=issue+"，可按账号标识选择。";
                }catch(Exception){count.Text="无法读取所选账号昵称，请核对微信登录状态。";}
                finally{
                    loading=false;
                    grid.Enabled=input.Enabled=read.Enabled=true;
                    read.Text="刷新所选账号昵称";
                    Selection();
                    if(cancelPending)DialogResult=DialogResult.Cancel;
                }
            };
        }
        host.Controls.Add(input);host.Controls.Add(count);if(data.Count==0){var retry=new Button{Dock=DockStyle.Bottom,Height=ProductStyle.Dp(this,38),Text="重新读取"};retry.Click+=async(_,_)=>{if(loading)return;if(stage==1)await LoadAccounts();else await LoadGroups();};host.Controls.Add(retry);}ProductStyle.Apply(host);Filter();}
    void AccountPage(){Header(1,"选择微信账号");SelectionPage(accounts,n=>{
        var id=S(n["wxid"]);
        return id.Length==0||accounts.Count(a=>S(a?["wxid"])==id)>1?S(n["account"]):id;
    },_=>true,account,searchAccount,x=>searchAccount=x,n=>{if(Account!=S(n["account"])){group=null;editor?.Dispose();editor=null;searchGroup="";}account=n;});}
    void GroupPage(){Header(2,"选择常用群聊");SelectionPage(groups,n=>S(n["display_name"])+(configured.Contains(S(n["chat"]))?" · 已配置":""),n=>!configured.Contains(S(n["chat"])),group,searchGroup,x=>searchGroup=x,n=>{if(Chat!=S(n["chat"])){editor?.Dispose();editor=null;}group=n;});}
    void EditPage(){ClearHost();Header(3,"配置收集规则");footer.Visible=false;body.RowStyles[2].Height=0;if(editor==null){editor=new RuleLayoutEditor(defaults,false,group,async fields=>{var result=await call(new{command="draft_preview",fields});return string.Join(Environment.NewLine,result?["paths"]?.AsArray().Select(x=>S(x))??Array.Empty<string>());},onAccept:_=>ReviewPage(),onBack:GroupPage);editor.TopLevel=false;editor.FormBorderStyle=FormBorderStyle.None;editor.Dock=DockStyle.Fill;}host.Controls.Add(editor);editor.Show();}
    static string GroupFolder(string raw)
    {
        // Match collection_core.safe_name, including its Unicode character limit.
        string clean=System.Text.RegularExpressions.Regex.Replace(raw,@"[<>:""/\\|?*\x00-\x1f]","_").Trim(' ','.');
        clean=string.Concat(clean.EnumerateRunes().Take(64).Select(r=>r.ToString())).TrimEnd(' ','.');
        if(clean.Length==0)return "unknown";
        return System.Text.RegularExpressions.Regex.IsMatch(clean,@"(?i)^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)")?"_"+clean:clean;
    }

    void ReviewPage()
    {
        ClearHost();
        Header(4,"确认保存");
        var fields=System.Text.Json.JsonSerializer.SerializeToNode(Fields)!;
        var layout=fields["layout"]!;
        var quality=fields["quality_override"]!;
        var kinds=fields["kinds"]!.AsArray().Select(S).ToArray();
        var title=S(fields["display_name"]);
        var folder=S(layout["folder_name"]);
        var root=S(fields["destination"]);
        bool sub=layout["group_folder"]?.GetValue<bool>()==true;
        string target=sub?Path.Combine(root,GroupFolder(string.IsNullOrWhiteSpace(folder)?title:folder)):root;
        var from=S(fields["start_date"]);var to=S(fields["end_date"]);
        var dates=(from,to) switch{
            ("","")=>"日期不限",("",_)=>"截至 "+to,(_,"")=>"从 "+from+" 起",_=>from+" 至 "+to
        };
        var categories=new List<string>();
        if(layout["three_folders"]?.GetValue<bool>()==true)categories.Add("媒体类 / 文档类 / 程序类");
        else if(layout["by_type"]?.GetValue<bool>()==true)categories.Add("按类型");
        var date=S(layout["date_layout"]) switch{"year"=>"按年","month"=>"按年月","day"=>"按年月日",_=>""};
        if(date.Length>0)categories.Add(date);
        if(layout["by_sender"]?.GetValue<bool>()==true)categories.Add("按发送者");

        int Px(int value)=>ProductStyle.Dp(this,value);
        var scroll=new Panel{Dock=DockStyle.Fill,AutoScroll=true,Padding=new Padding(Px(16),0,Px(16),Px(10))};
        var table=new TableLayoutPanel{Dock=DockStyle.Top,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,
            ColumnCount=2,RowCount=0,Margin=Padding.Empty};
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute,Px(108)));
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
        var wrapping=new List<(Label label,int inset)>();
        var bold=new Font(Font,FontStyle.Bold);
        table.Disposed+=(_,_)=>bold.Dispose();
        int NewRow(){
            int row=table.RowCount++;
            table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            return row;
        }
        Label TextCell(string text,bool strong=false){
            return new Label{AutoSize=true,UseMnemonic=false,Text=text,Font=strong?bold:Font,
                Margin=new Padding(Px(10),Px(5),Px(6),Px(5)),Anchor=AnchorStyles.Left,TextAlign=ContentAlignment.MiddleLeft};
        }
        void Section(string caption){
            var label=TextCell(caption,true);
            label.Dock=DockStyle.Fill;
            label.Tag="reading";
            label.Padding=new Padding(Px(10),Px(7),0,Px(7));
            label.Margin=new Padding(0,Px(8),0,Px(3));
            table.Controls.Add(label,0,NewRow());
            table.SetColumnSpan(label,2);
        }
        void Row(string key,string value,bool strong=false){
            int row=NewRow();
            var label=TextCell(value,strong);
            label.AccessibleName=key+" "+value;
            table.Controls.Add(TextCell(key),0,row);
            table.Controls.Add(label,1,row);
            wrapping.Add((label,108));
        }
        table.SuspendLayout();
        Section("账号与群聊");
        Row("群聊",title,true);
        Row("微信账号",nicknames.TryGetValue(Account,out var nick)&&nick.Length>0?nick+"  ·  "+Account:Account);
        Section("保存位置");
        Row("保存到",target,true);
        Row("目录分类",categories.Count==0?"不再分层":string.Join("  /  ",categories));
        Row("文件缺失",S(layout["missing_policy"]) switch{"ignore"=>"忽略已删除素材","ask"=>"询问后恢复","restore"=>"自动恢复",_=>"待核对"});
        Section("收集范围");
        Row("素材类型",string.Join("  /  ",kinds.Select(k=>k switch{"image"=>"图片","video"=>"视频","file"=>"文件",_=>"未知"})));
        Row("日期范围",dates);
        Row("自动排除","纯文字、语音、表情、链接、小程序、视频号卡片、群接龙、纯文本公告等；同群相同内容按首次收录自动去重");
        bool picture=kinds.Contains("image"),video=kinds.Contains("video");
        if(picture||video){
            Section("命名与品质");
            string pic=S(layout["image_template"]),movie=S(layout["video_template"]);
            if(picture&&video&&pic==movie)Row("图片和视频",pic);
            else{
                if(picture)Row("图片模板",pic);
                if(video)Row("视频模板",movie);
            }
            var details=new List<string>();
            if(picture)details.Add(Quality(S(quality["image"])));
            if(video)details.Add(Quality(S(quality["video"])));
            Row("保存品质",string.Join("  /  ",details));
        }
        var note=TextCell("本次只保存规则，不会移动或恢复历史素材。");
        note.Margin=new Padding(Px(10),Px(14),Px(6),Px(8));
        table.Controls.Add(note,0,NewRow());
        table.SetColumnSpan(note,2);
        wrapping.Add((note,0));
        void Fit(){
            foreach(var (label,inset) in wrapping)
                label.MaximumSize=new Size(Math.Max(Px(88),table.ClientSize.Width-Px(inset+20)),0);
        }
        scroll.Controls.Add(table);
        host.Controls.Add(scroll);
        table.SizeChanged+=(_,_)=>Fit();
        Fit();
        table.ResumeLayout(true);
        next.Enabled=true;
    }
    static string Quality(string s)=>s switch{"original_only"=>"严格原图","local_high"=>"原图档优先","confirmed_high_only"=>"仅确认高清","prefer_high"=>"原视频优先","all"=>"全部可用",_=>s};
    async Task Next(){if(loading)return;if(next.Text=="重试"){selectionReady=false;if(stage==1)await LoadAccounts();else await LoadGroups();return;}if((stage==1||stage==2)&&selectionReady&&pendingChoice!=null&&commitChoice!=null){bool changed=stage==1?Account!=S(pendingChoice["account"]):Chat!=S(pendingChoice["chat"]);if(changed&&editor!=null&&ProductNotice.Show(this,"切换账号或群聊将放弃当前未保存的规则草稿，是否继续？","确认切换",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)return;commitChoice(pendingChoice);if(stage==1)await LoadGroups();else EditPage();}else if(stage==4)DialogResult=DialogResult.OK;}
    void Back(){if(loading)return;if(stage==4)EditPage();else if(stage==3)GroupPage();else if(stage==2)AccountPage();}
}
