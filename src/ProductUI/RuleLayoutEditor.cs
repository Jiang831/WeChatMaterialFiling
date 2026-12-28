using System.Text.Json.Nodes;
using System.Drawing;
using System.Windows.Forms;

internal sealed class RuleLayoutEditor : Form
{
    readonly AntdUI.Input topic=new(),divider=new(),between=new(),nameGap=new();
    sealed class AlbumPerson {
        public readonly AntdUI.Input Name=new(),Start=new(),Event=new();
        public readonly ChoiceBox Mode=new();
        public readonly ThemeCheck Enabled=new(){AutoSize=true};
        public bool Filled=>Name.Text.Trim().Length+Start.Text.Length+Event.Text.Length>0;
        public object Data()=>new {name=Name.Text.Trim(),start=Start.Text,@event=Event.Text,enabled=Enabled.Checked,mode=new[]{"child","couple","event"}[Mode.SelectedIndex]};
    }
    readonly ThemeCheck shareVideo=new(){Text="视频沿用图片文件名模板",AutoSize=true};
    readonly AlbumPerson[] people={new(),new(),new(),new()};
    readonly ThemeCheck legacy = new(){Text="保留旧版目录与命名方式",AutoSize=true};
    readonly ThemeCheck group = new(){Text="创建群聊名称文件夹",AutoSize=true,Checked=true};
    readonly ChoiceBox type = new(){};
    readonly ThemeCheck sender = new(){Text="按发送者分类",AutoSize=true};
    readonly ChoiceBox imageQuality=new(){},videoQuality=new(){};
    readonly string[] images={"original_only","local_high","all"},videos={"confirmed_high_only","prefer_high","all"};
    readonly AntdUI.Input root=new(), start=new(), end=new(), name=new();
    readonly ThemeCheck pic=new(){Text="图片",Checked=true,AutoSize=true},movie=new(){Text="视频",Checked=true,AutoSize=true},file=new(){Text="文件",Checked=true,AutoSize=true};
    readonly AntdUI.Input folder = new(), prefix=new(), beforeTopic=new(), afterTopic=new(), image=new(), video=new();
    readonly ChoiceBox date=new(){}, time=new(){}, missing=new(){};
    readonly string[] dates={"none","year","month","day"}, times={"auto","send","created","filename"}, modes={"ignore","ask","restore"};
    readonly RuleTabs sections=new(){Dock=DockStyle.Fill};
    FlowLayoutPanel fields=null!;
    readonly TextBox previewText=new(){Dock=DockStyle.Fill,Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,WordWrap=true};
    void Section(string title){
        var tab=new Panel{Text=title,Dock=DockStyle.Fill,AutoScroll=true};
        fields=new FlowLayoutPanel{Dock=DockStyle.Top,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,
            FlowDirection=FlowDirection.TopDown,WrapContents=false,Padding=new Padding(12,6,12,14)};
        var panel=fields;
        void Fit(){
            int width=Math.Max(80,tab.ClientSize.Width-panel.Padding.Horizontal-8);
            panel.SuspendLayout();
            try{
                foreach(Control c in panel.Controls){
                    if(c is AntdUI.Input or ChoiceBox or Panel)c.Width=width;
                    else if(c is Label l)l.MaximumSize=new Size(width,0);
                }
            }finally{panel.ResumeLayout();}
        }
        tab.ClientSizeChanged+=(_,_)=>Fit();tab.VisibleChanged+=(_,_)=>{if(tab.Visible)Fit();};
        tab.Controls.Add(panel);sections.AddPage(tab);
    }
    void Note(string value)=>fields.Controls.Add(new Label{Text=value,AutoSize=true,MaximumSize=new Size(480,0),Margin=new Padding(4,4,4,7)});
    int Px(int n)=>ProductStyle.Dp(this,n);
    Panel Labeled(string title,Control input,Button? browse=null){
        var row=new Panel{Height=Px(42),Margin=Padding.Empty};
        var caption=new Label{Text=title,TextAlign=ContentAlignment.MiddleLeft,AutoEllipsis=true};
        input.AccessibleName=title;
        row.Controls.AddRange(new Control[]{caption,input});
        if(browse!=null)row.Controls.Add(browse);
        void Arrange(){
            int w=row.ClientSize.Width;
            int label=Px(title.Length>4?92:78);
            int tail=browse==null?0:Px(82);
            caption.SetBounds(0,0,label,Px(40));
            input.SetBounds(label,0,Math.Max(1,w-label-tail),Px(40));
            browse?.SetBounds(w-tail+Px(6),0,Px(76),Px(40));
        }
        row.SizeChanged+=(_,_)=>Arrange();Arrange();
        return row;
    }
    void Row(string title,Control input,Button? browse=null){
        var row=Labeled(title,input,browse);
        row.Margin=new Padding(3,2,3,2);
        fields.Controls.Add(row);
    }
    void Pair(Control left,Control right,int first=0){
        var row=new Panel{Height=Px(42),Margin=new Padding(3,2,3,2)};
        row.Controls.AddRange(new[]{left,right});
        void Arrange(){
            int w=row.ClientSize.Width;
            bool stack=w<Px(first==0?550:430);
            int split=first==0?(w-Px(12))/2:Px(first);
            int x=stack?0:split+Px(12);
            row.Height=Px(stack?86:42);
            left.SetBounds(0,left is CheckBox?Px(8):0,stack?w:split,Px(40));
            right.SetBounds(x,stack?Px(44):0,Math.Max(1,w-x),Px(40));
        }
        row.SizeChanged+=(_,_)=>Arrange();Arrange();
        fields.Controls.Add(row);
    }
    void Fold(string title,bool expanded,Action build){
        var owner=fields;
        var toggle=new Button{AutoSize=true,AccessibleName=title};
        owner.Controls.Add(toggle);
        int startIndex=owner.Controls.Count;
        build();
        var children=owner.Controls.Cast<Control>().Skip(startIndex).ToArray();
        void ShowContents(){
            owner.SuspendLayout();
            toggle.Text=(expanded?"▾  ":"▸  ")+title;
            foreach(var child in children)child.Visible=expanded&&(child.Tag is not Func<bool> show||show());
            owner.ResumeLayout(true);
        }
        toggle.Click+=(_,_)=>{expanded=!expanded;ShowContents();};
        ShowContents();
    }
    AntdUI.DatePicker Picker(AntdUI.Input storage,bool timed=false){

        var picker=new AntdUI.DatePicker{Format=timed?"yyyy-MM-dd HH:mm:ss":"yyyy-MM-dd",AllowClear=true,PlaceholderText=timed?"日期和时分秒":"不限日期"};
        if(DateTime.TryParseExact(storage.Text,new[]{"yyyy-MM-dd","yyyy-MM-dd HH:mm:ss"},System.Globalization.CultureInfo.InvariantCulture,System.Globalization.DateTimeStyles.None,out var dt))picker.Value=dt;
        picker.TextChanged+=(_,_)=>storage.Text=picker.Text.Trim();
        return picker;
    }
    const string DefaultTemplate="{素材日期}｜{主题名}｜{纯时间差}｜{素材时间}";
    void Template(string title,AntdUI.Input box){
        var choices=new (string Label,string Value)[]{
            ("默认 · 日期｜群名｜时间（设人物后自动带时间差）",DefaultTemplate),
            ("素材日期 + 时间","{素材日期}_{素材时间}"),
            ("自定义模板",""),
            ("群聊 + 日期 + 时间","{群聊}_{素材日期}_{素材时间}"),
            ("日期 + 主题名 + 时间","{素材日期}｜{主题名}｜{素材时间}"),
            ("原名（可取得时）","{原名}"),
            ("前缀 + 日期 + 时间","{前缀}_{素材日期}_{素材时间}"),
            ("日期 + 发送者 + 短摘要","{素材日期}_{发送者}_{短摘要}"),
            ("相册 · 姓名时间差","{素材日期}｜{主题名}｜{姓名时间差}｜{素材时间}"),
            ("相册 · 成长（多人时带姓名）","{素材日期}｜{主题名}｜{时间差}｜{素材时间}"),
            ("纪念 · 累计天数","{素材日期}｜{主题名}｜{累计天数}｜{素材时间}"),
            ("周年 · 纪念时长","{素材日期}｜{主题名}｜{纪念时长}｜{素材时间}")
        };
        var presets=new ChoiceBox{AccessibleName=title+"模板"};
        presets.Items.AddRange(choices.Select(c=>c.Label));
        const int custom=2;
        bool syncing=false;
        void MatchPreset(){
            int i=Array.FindIndex(choices,c=>c.Value==box.Text);
            syncing=true;
            try{presets.SelectedIndex=i<0?custom:i;}finally{syncing=false;}
        }
        MatchPreset();
        box.TextChanged+=(_,_)=>MatchPreset();
        void EditAt(int pos){
            BeginInvoke(new Action(()=>{
                if(box.IsDisposed||!box.Visible)return;
                box.Focus();box.SelectionStart=Math.Min(pos,box.Text.Length);box.SelectionLength=0;
            }));
        }
        presets.SelectedIndexChanged+=(_,_)=>{
            if(syncing)return;
            if(presets.SelectedIndex==custom)EditAt(box.Text.Length);
            else box.Text=choices[presets.SelectedIndex].Value;
        };
        var tokens=new ChoiceBox{AccessibleName=title+"插入变量"};
        tokens.Items.AddRange(new object[]{"插入变量…","时间差（不含姓名）","姓名时间差","主题名","素材日期","素材时间","群聊","前缀","发送者","原名","累计天数","纪念时长","时间差（多人时带姓名）","拍摄日期","拍摄时间","发送日期","发送时间","类型","短摘要","时间来源"});
        tokens.SelectedIndex=0;
        tokens.SelectedIndexChanged+=(_,_)=>{
            if(tokens.SelectedIndex<=0)return;
            var variable=tokens.SelectedValue?.ToString() switch{"时间差（不含姓名）"=>"纯时间差","时间差（多人时带姓名）"=>"时间差",var v=>v};
            var token="{"+variable+"}";
            var i=box.SelectionStart;
            box.Text=box.Text.Remove(i,box.SelectionLength).Insert(i,token);
            tokens.SelectedIndex=0;
            EditAt(i+token.Length);
        };
        Pair(Labeled(title,presets),tokens);
        box.PlaceholderText="输入文字，或用上方「插入变量」添加日期、主题等";
        Row("文件名格式",box);
    }

    static string Read(JsonObject? o,string key,string fallback="")=>o?[key]?.GetValue<string>()??fallback;
    static bool ReadBool(JsonObject? o,string key,bool fallback=false)=>o?[key]?.GetValue<bool>()??fallback;
    static int Choice(string[] choices,string value)=>Math.Max(0,Array.IndexOf(choices,value));
    public RuleLayoutEditor(JsonObject? old,bool existing,JsonObject? rule=null,Func<object,Task<string>>? preview=null,bool defaultsOnly=false,Action<RuleLayoutEditor>? onAccept=null,Action? onBack=null,Action<RuleLayoutEditor>? copyNaming=null)
    {
        Text=defaultsOnly?"新群聊默认整理规则":existing?"编辑收集规则":"第 3 步 · 配置收集规则";StartPosition=FormStartPosition.CenterParent;AutoScaleMode=AutoScaleMode.Dpi;Font=new Font("Microsoft YaHei UI",10);Size=new Size(760,740);MinimumSize=new Size(350,350);
        legacy.Checked=existing&&(old==null||ReadBool(old,"legacy_layout"));group.Checked=ReadBool(old,"group_folder",true);type.Items.AddRange(new object[]{"不按类型分类","图片 / 视频 / 文件","媒体类 / 文档类 / 程序类"});type.SelectedIndex=ReadBool(old,"three_folders")?2:ReadBool(old,"by_type")?1:0;sender.Checked=ReadBool(old,"by_sender");folder.Text=Read(old,"folder_name");prefix.Text=Read(old,"prefix");image.Text=Read(old,"image_template",existing?"{素材日期}_{素材时间}":DefaultTemplate);video.Text=Read(old,"video_template",existing?"{素材日期}_{素材时间}":DefaultTemplate);
        date.Items.AddRange(new object[]{"不按日期分类","年份","年份 / 月份","年份 / 月份 / 日期"});date.SelectedIndex=Choice(dates,Read(old,"date_layout"));
        time.Items.AddRange(new object[]{"可信拍摄时间优先（发送时间兜底）","微信发送时间","数字化 / 容器创建优先（缺失用发送时间）","拍摄 → 原文件名 → 微信发送"});time.SelectedIndex=Choice(times,Read(old,"time_policy"));
        missing.Items.AddRange(new object[]{"忽略：已保存后删除不再下载","检查缺失并列为待确认","自动恢复（优先内部归档，授权范围内尝试重取）"});missing.SelectedIndex=Choice(modes,Read(old,"missing_policy"));
        name.Text=Read(rule,"display_name");root.Text=Read(rule,"destination");start.Text=Read(rule,"start_date");end.Text=Read(rule,"end_date");

        if(rule?["kinds"] is JsonArray kinds){
            pic.Checked=kinds.Any(x=>x?.GetValue<string>()=="image");
            movie.Checked=kinds.Any(x=>x?.GetValue<string>()=="video");
            file.Checked=kinds.Any(x=>x?.GetValue<string>()=="file");
        }
        imageQuality.Items.AddRange(new object[]{"严格原图","原图档优先","所有可用图片"});
        videoQuality.Items.AddRange(new object[]{"仅确认高清","原视频优先","所有可用视频"});
        imageQuality.SelectedIndex=Choice(images,Read(rule?["media_policy"] as JsonObject,"image"));
        videoQuality.SelectedIndex=Choice(videos,Read(rule?["media_policy"] as JsonObject,"video"));
        Section("收集与保存");
        if(defaultsOnly)Note("这些设置只用于以后新增的群聊。");
        if(existing)fields.Controls.Add(legacy);
        if(!defaultsOnly){
            Row("群聊名称",name);
            root.ReadOnly=existing;
            root.PlaceholderText="粘贴已有文件夹的完整路径，或点浏览选择";
            if(existing){
                Row("保存根目录",root);
                Note("如需更改根目录，请从群聊行的「迁移目录」进入。");
            }else{
                var browse=new Button{Text="浏览…",AccessibleName="浏览保存目录"};
                browse.Click+=(_,_)=>{
                    using var d=new FolderBrowserDialog{Description="选择保存根目录，不必另外创建群名文件夹"};
                    if(Directory.Exists(root.Text))d.SelectedPath=root.Text;
                    if(d.ShowDialog(this)==DialogResult.OK)root.Text=d.SelectedPath;
                };
                Row("保存根目录",root,browse);
            }
        }
        group.Text="按群名建子文件夹";
        if(defaultsOnly){folder.Text="";fields.Controls.Add(group);}
        else{
            folder.PlaceholderText="自定义子文件夹名（留空使用群名）";
            Pair(group,folder,190);
        }
        var hint=new Label{AutoSize=true,UseMnemonic=false,Margin=new Padding(4,0,4,6)};
        fields.Controls.Add(hint);
        void UpdateFolderHint(){
            group.Enabled=!legacy.Checked;
            folder.Enabled=group.Checked&&!legacy.Checked;
            string child=folder.Text.Trim().Length>0?folder.Text.Trim():name.Text.Trim();
            hint.Text=legacy.Checked?"保留旧版目录与命名方式，以下分类和命名设置暂不生效。"
                :!group.Checked?"直接保存到根目录下，仍按下方分类设置整理。"
                :child.Length==0?"在根目录下自动创建群名子文件夹，无需手动添加群名。"
                :"自动创建子文件夹「"+child+"」，根目录无需重复填写。";
        }
        name.TextChanged+=(_,_)=>UpdateFolderHint();folder.TextChanged+=(_,_)=>UpdateFolderHint();
        legacy.CheckedChanged+=(_,_)=>UpdateFolderHint();group.CheckedChanged+=(_,_)=>UpdateFolderHint();
        UpdateFolderHint();
        if(!defaultsOnly){
            var kindsRow=new FlowLayoutPanel{WrapContents=false};
            kindsRow.Controls.AddRange(new Control[]{pic,movie,file});
            Row("收集范围",kindsRow);
            Note("仅收录所选类型（含合并转发内的图片、视频、文件），同群相同内容按首次收录自动去重；纯文字、语音、表情、链接、小程序、视频号卡片、群接龙、纯文本公告及纯文字合并转发会自动跳过或排除。");
            if(!existing)Note("已预设推荐规则：不限日期、严格品质优先、删掉的素材不重复下载。选好保存根目录后即可直接点「下一步」。");
        }
        void AdvancedScopeFields(){
            if(!defaultsOnly){
                Pair(Labeled("开始日期",Picker(start)),Labeled("结束日期",Picker(end)));
                Pair(Labeled("图片品质",imageQuality),Labeled("视频品质",videoQuality));
            }
            Pair(Labeled("类型分类",type),Labeled("日期分类",date));
            fields.Controls.Add(sender);
            Row("缺失处理",missing);
            Note("仅处理已确认缺失的文件。保存目录离线时保留原记录。");
        }
        if(!existing&&!defaultsOnly)Fold("更多收集、品质与分类设置（已使用推荐默认值）",false,AdvancedScopeFields);
        else AdvancedScopeFields();
        Fold(defaultsOnly?"分类说明":"品质与分类说明",false,()=>{
            if(!defaultsOnly){
                Note("严格原图要求与消息源摘要相符。仅确认高清要求已核验的微信原视频或源文件，画面短边至少 1080 像素。证据不足时留在待办。");
                Note("同时勾选文件时，优先共用范围内与消息源摘要匹配的同群文件。微信 WXGF 普通图片解码后保存为 PNG，体积可能更大。");
                Note("原图档优先、原视频优先会选择可核验的最高品质，只有普通版时保存普通版。已有文件可在素材的更多维护操作中检查品质升级。");
                Note("同群内字节完全一致的重复发送或转发只保留首次收录的文件，跨不同群独立保存。未达到所选品质或本地尚未下载的素材留在待办，不会静默降级。");
            }
            Note("三类模式下，图片和视频进入媒体类，常见压缩包及安装包进入程序类，其他附件进入文档类。只影响后续保存。");
        });
        Section("文件命名");
        if(existing){
            var warning=new Label{Text="当前保留旧版命名。如需启用模板，请在「收集与保存」中取消保留旧版。",AutoSize=true,Visible=legacy.Checked};
            legacy.CheckedChanged+=(_,_)=>warning.Visible=legacy.Checked;
            fields.Controls.Add(warning);
        }
        Note("普通群直接使用默认模板即可（自动生成 日期｜群名｜时间）；如需宝宝成长或纪念日计时，展开下方「人物与纪念日」填日期即可。普通附件保留原名。");
        Template("图片文件名",image);
        Note("例如，输入 旅行_{素材日期} 会得到 旅行_20261220。花括号内的内容会自动替换，无需填写扩展名。");
        shareVideo.Checked=image.Text==video.Text;
        fields.Controls.Add(shareVideo);
        
        int videoFirst=fields.Controls.Count;
        Template("视频文件名",video);
        var videoFields=fields.Controls.Cast<Control>().Skip(videoFirst).ToArray();
        void VideoMode(){foreach(var field in videoFields)field.Visible=!shareVideo.Checked;}
        shareVideo.CheckedChanged+=(_,_)=>VideoMode();VideoMode();
        Note("要显示时间差，请展开「人物与纪念日」填写日期。未设置时，默认模板只显示日期、主题名和时间。");
        var saved=old?["subjects"] as JsonArray;
        Fold("人物与纪念日 · 设置起算日期",false,()=>{
        Note("日期可精确到时分秒，旧日期保留按天计算。填写起点后，出生或结婚时自动切换。最多四人，多人请填写姓名。");
        Note("取消勾选保留资料，清空姓名和两个日期移除对象。");
        if(defaultsOnly)Note("此处填写的姓名与日期将用于所有新群。");
        int shown=Math.Clamp(saved?.Count??0,1,4);
        var blocks=new List<Control[]>();
        for(int i=0;i<people.Length;i++){
            var first=fields.Controls.Count;
            var person=people[i];
            var row=saved!=null&&i<saved.Count?saved[i] as JsonObject:null;
            person.Enabled.Text=$"对象 {i+1} · 参与命名";
            person.Enabled.Checked=ReadBool(row,"enabled",true);fields.Controls.Add(person.Enabled);
            person.Mode.Items.AddRange(new object[]{"宝宝成长","情侣纪念","一般纪念日"});
            person.Mode.SelectedIndex=Read(row,"mode") switch{"couple"=>1,"event"=>2,_=>0};
            person.Name.Text=Read(row,"name");
            person.Event.Text=Read(row,"event",i==0?Read(old,"origin_date"):"");
            person.Start.Text=Read(row,"start");
            Pair(Labeled("类型",person.Mode),Labeled("姓名",person.Name));
            var from=Labeled("怀孕日期",Picker(person.Start,true));
            var until=Labeled("出生日期",Picker(person.Event,true));
            Pair(from,until);
            void UpdateDates(){
                var labels=person.Mode.SelectedIndex switch{0=>("怀孕日期","出生日期"),1=>("恋爱日期","结婚日期"),_=>("开始日期","纪念日期")};
                from.Controls[0].Text=from.Controls[1].AccessibleName=labels.Item1;
                until.Controls[0].Text=until.Controls[1].AccessibleName=labels.Item2;
            }
            person.Mode.SelectedIndexChanged+=(_,_)=>UpdateDates();UpdateDates();
            var block=fields.Controls.Cast<Control>().Skip(first).ToArray();blocks.Add(block);
            int index=i;
            foreach(var control in block)control.Tag=(Func<bool>)(()=>index<shown);
        }
        var addPerson=new Button{Text="添加对象",AutoSize=true};
        fields.Controls.Add(addPerson);
        void UpdateAdd(){addPerson.Enabled=shown<4;addPerson.Text=shown<4?$"添加对象（{shown}/4）":"已达上限（4/4）";}
        addPerson.Click+=(_,_)=>{if(shown>=4)return;var block=blocks[shown++];foreach(var x in block)x.Visible=true;UpdateAdd();};
        UpdateAdd();
        Pair(Labeled("多人间隔",between),Labeled("姓名间隔",nameGap));
        });
        topic.Text=Read(old,"topic_override");beforeTopic.Text=Read(old,"topic_before");afterTopic.Text=Read(old,"topic_after");
        divider.Text=Read(old,"album_sep","｜");between.Text=Read(old,"subject_join","&");nameGap.Text=Read(old,"name_join");
        Fold("相册主题与分隔符",topic.Text.Length>0||beforeTopic.Text.Length>0||afterTopic.Text.Length>0,()=>{
            Row("主题名称",topic);topic.PlaceholderText="留空使用群名";
            Pair(Labeled("主题前缀",beforeTopic),Labeled("主题后缀",afterTopic));
            Row("分隔符",divider);
            Note("模板中的 {主题名} 使用上述文字，｜ 会替换为这里的分隔符。");
        });
        Fold("更多设置 · 时间来源与文件名前缀",false,()=>{
            Row("时间来源",time);
            Row("文件名前缀",prefix);
            Note("使用 {前缀} 时会插入这里的文字。时间来源也用于日期目录。");
            Note("容器创建时间可能是转码时间，按记录时区显示。原文件名仅识别完整日期和时间，如 IMG_20261123_174432.jpg。");
        });
        var footer=new FlowLayoutPanel{Dock=DockStyle.Fill,FlowDirection=FlowDirection.RightToLeft,Padding=new Padding(4),WrapContents=false};
        var previewArea=new TableLayoutPanel{Dock=DockStyle.Fill,ColumnCount=1,RowCount=2,Padding=new Padding(8)};previewArea.RowStyles.Add(new RowStyle(SizeType.Absolute,38));previewArea.RowStyles.Add(new RowStyle(SizeType.Percent,100));if(preview!=null){var b=new Button{Text="刷新预览",Dock=DockStyle.Right,Width=Px(106)};
            var header=new Panel{Dock=DockStyle.Fill,Margin=Padding.Empty};
            header.Controls.Add(new Label{Text="保存路径预览（自动更新，不写入文件）",AutoEllipsis=true,Dock=DockStyle.Fill,TextAlign=ContentAlignment.MiddleLeft});
            if(existing&&copyNaming!=null){
                var copy=new Button{Text="应用命名到其他群…",Dock=DockStyle.Right,Width=Px(164),Visible=false,Enabled=!legacy.Checked};
                var namingPage=fields.Parent!;
                namingPage.VisibleChanged+=(_,_)=>copy.Visible=namingPage.Visible;
                legacy.CheckedChanged+=(_,_)=>copy.Enabled=!legacy.Checked;
                copy.Click+=(_,_)=>copyNaming(this);
                header.Controls.Add(copy);
            }
            header.Controls.Add(b);var result=previewText;result.Text="设置保存位置及命名后显示示例路径。";previewArea.Controls.Add(header,0,0);previewArea.Controls.Add(new ReadingPane(result),0,1);
            var timer=new System.Windows.Forms.Timer{Interval=600};int generation=0;bool running=false;
            async Task RefreshPreview(){if(running||IsDisposed||!Visible)return;if(!pic.Checked&&!movie.Checked&&!file.Checked){result.Text="请选择至少一种素材。";return;}if(string.IsNullOrWhiteSpace(root.Text)||string.IsNullOrWhiteSpace(name.Text)){result.Text="请先设置保存目录及名称。";return;}running=true;var captured=generation;b.Enabled=false;result.Text="正在生成路径预览…";try{var value=await preview(CreateFields());if(!IsDisposed&&captured==generation)result.Text=value;}catch(Exception ex){if(!IsDisposed&&captured==generation)result.Text="预览失败："+ex.Message;}finally{running=false;if(!IsDisposed){b.Enabled=true;if(captured!=generation){timer.Stop();timer.Start();}}}}
            void Changed(){generation++;timer.Stop();if(Visible){result.Text="正在更新路径预览…";timer.Start();}}
            timer.Tick+=async(_,_)=>{timer.Stop();await RefreshPreview();};b.Click+=async(_,_)=>{timer.Stop();await RefreshPreview();};
            foreach(var x in new AntdUI.Input[]{root,name,start,end,folder,prefix,topic,divider,between,nameGap,beforeTopic,afterTopic,image,video})x.TextChanged+=(_,_)=>Changed();foreach(var x in new CheckBox[]{legacy,group,sender,pic,movie,file,shareVideo})x.CheckedChanged+=(_,_)=>Changed();foreach(var x in new ChoiceBox[]{type,date,time,missing,imageQuality,videoQuality})x.SelectedIndexChanged+=(_,_)=>Changed();
            foreach(var person in people){
                foreach(var x in new[]{person.Name,person.Start,person.Event})x.TextChanged+=(_,_)=>Changed();
                person.Mode.SelectedIndexChanged+=(_,_)=>Changed();person.Enabled.CheckedChanged+=(_,_)=>Changed();
            }
            Disposed+=(_,_)=>timer.Dispose();Shown+=(_,_)=>Changed();VisibleChanged+=(_,_)=>{if(!IsDisposed){if(Visible)Changed();else timer.Stop();}};}
        var ok=new Button{Text=defaultsOnly?"保存默认值":onAccept!=null?"下一步":"保存规则",Width=116,Height=38};ok.Click+=(_,_)=>{var templates=image.Text+(shareVideo.Checked?"":video.Text);
            var active=people.Where(p=>p.Filled&&p.Enabled.Checked).ToArray();
            bool ValidDay(string s)=>s==""||DateTime.TryParseExact(s,new[]{"yyyy-MM-dd","yyyy-MM-dd HH:mm:ss"},System.Globalization.CultureInfo.InvariantCulture,System.Globalization.DateTimeStyles.None,out _);
            foreach(var p in people.Where(p=>p.Filled)){
                if(!ValidDay(p.Start.Text)||!ValidDay(p.Event.Text)||p.Start.Text+p.Event.Text==""||(p.Event.Text!=""&&p.Start.Text!=""&&DateTime.Parse(p.Start.Text,System.Globalization.CultureInfo.InvariantCulture)>=DateTime.Parse(p.Event.Text,System.Globalization.CultureInfo.InvariantCulture))){
                    ProductNotice.Show(this,p.Enabled.Text+" 请设置有效日期，起点需早于纪念日。");return;
                }
                if(p.Name.Text.Trim().Length>24||(active.Length>1&&p.Enabled.Checked&&p.Name.Text.Trim()=="")){
                    ProductNotice.Show(this,"多人参与时请分别填写姓名。每个姓名最多 24 个字符。");return;
                }
            }
            if(active.Length==0&&new[]{"{时间差}","{累计天数}","{纪念时长}","{姓名时间差}"}.Any(t=>templates.Contains(t))){
                ProductNotice.Show(this,"请在「文件命名」的「人物与纪念日」中填写日期，并勾选至少一个对象。");return;
            }
            if(new[]{divider,between,nameGap}.Any(x=>x.Text.Length>8||x.Text.IndexOfAny(Path.GetInvalidFileNameChars())>=0||x.Text.Contains('{')||x.Text.Contains('}'))){
                ProductNotice.Show(this,"连接符最多 8 个字符，请使用全角 ｜ 等有效字符。");return;
            }
            if(new[]{topic,beforeTopic,afterTopic}.Any(x=>x.Text.Length>80)){ProductNotice.Show(this,"主题及前后追加文字每项最多 80 个字符。");return;}
            if(existing&&legacy.Checked&&new[]{"{纯时间差}","{主题名}","{时间差}","{累计天数}","{姓名时间差}","{纪念时长}"}.Any(t=>templates.Contains(t))){
                if(ProductNotice.Show(this,"旧版命名不会使用相册模板。要关闭旧版命名并启用当前目录与模板设置吗？","启用相册命名",MessageBoxButtons.YesNo)!=DialogResult.Yes)return;
                legacy.Checked=false;
            }
            if(!defaultsOnly&&!existing){
                string path=root.Text.Trim().Trim('"');
                if(!Path.IsPathFullyQualified(path)||path.StartsWith(@"\\")||!Directory.Exists(path)){
                    ProductNotice.Show(this,"请输入已存在的本机文件夹完整路径，或点击浏览选择。");return;
                }
                root.Text=Path.GetFullPath(path);
            }
            if(!defaultsOnly&&(string.IsNullOrWhiteSpace(name.Text)||(!existing&&!Directory.Exists(root.Text))||(!pic.Checked&&!movie.Checked&&!file.Checked))){ProductNotice.Show(this,"请填写名称、选择已存在的保存目录，并至少选择一种素材。","微信素材整理");return;}if(start.Text.Length>0&&end.Text.Length>0&&string.CompareOrdinal(start.Text,end.Text)>0){ProductNotice.Show(this,"开始日期不能晚于结束日期。","微信素材整理");return;}if(onAccept!=null)onAccept(this);else DialogResult=DialogResult.OK;};var cancel=new Button{Text=onBack!=null?"上一步":"取消",Width=100,Height=38};cancel.Click+=(_,_)=>{if(onBack!=null)onBack();else DialogResult=DialogResult.Cancel;};footer.Controls.Add(ok);footer.Controls.Add(cancel);if(onBack==null)CancelButton=cancel;
        var body=new TableLayoutPanel{Dock=DockStyle.Fill,ColumnCount=1,RowCount=3};body.RowStyles.Add(new RowStyle(SizeType.Percent,100));body.RowStyles.Add(new RowStyle(SizeType.Absolute,preview!=null?152:0));body.RowStyles.Add(new RowStyle(SizeType.Absolute,62));body.Controls.Add(sections,0,0);body.Controls.Add(previewArea,0,1);body.Controls.Add(footer,0,2);Controls.Add(body);ProductStyle.Apply(this);ProductStyle.Button(ok,true);
        void FitRows(){
            int Px(int value)=>ProductStyle.Dp(this,value);
            body.RowStyles[1].Height=preview==null?0:Math.Clamp(ClientSize.Height/4,Px(104),Px(152));
            body.RowStyles[2].Height=Px(58);
            previewArea.RowStyles[0].Height=Px(44);
            previewArea.Padding=new Padding(Px(8),Px(2),Px(8),0);
            ok.Size=new Size(Px(116),Px(38));cancel.Size=new Size(Px(100),Px(38));
        }
        Resize+=(_,_)=>FitRows();Shown+=(_,_)=>FitRows();DpiChangedAfterParent+=(_,_)=>FitRows();FitRows();

    }
    void Field(string title,Control c){fields.Controls.Add(new Label{Text=title,AutoSize=true,Margin=new Padding(3,9,3,2)});c.Width=Math.Max(100,fields.ClientSize.Width-fields.Padding.Horizontal-SystemInformation.VerticalScrollBarWidth-12);var input=ProductStyle.Input(this,c,260);input.Width=c.Width;fields.Controls.Add(input);}
    public object Scope()=>new{display_name=name.Text,kinds=new[]{(pic,"image"),(movie,"video"),(file,"file")}.Where(x=>x.Item1.Checked).Select(x=>x.Item2).ToArray(),start_date=string.IsNullOrWhiteSpace(start.Text)?null:start.Text.Trim(),end_date=string.IsNullOrWhiteSpace(end.Text)?null:end.Text.Trim()};
    public object Quality()=>new{image=images[imageQuality.SelectedIndex],video=videos[videoQuality.SelectedIndex]};
    public object CreateFields()=>new{display_name=name.Text,destination=root.Text,kinds=new[]{(pic,"image"),(movie,"video"),(file,"file")}.Where(x=>x.Item1.Checked).Select(x=>x.Item2).ToArray(),start_date=string.IsNullOrWhiteSpace(start.Text)?null:start.Text.Trim(),end_date=string.IsNullOrWhiteSpace(end.Text)?null:end.Text.Trim(),by_sender=false,layout=Value(),quality_override=Quality()};
    public object Value()=>new {legacy_layout=legacy.Checked,group_folder=group.Checked,folder_name=folder.Text,by_type=type.SelectedIndex==1,three_folders=type.SelectedIndex==2,by_sender=sender.Checked,date_layout=dates[date.SelectedIndex],time_policy=times[time.SelectedIndex],missing_policy=modes[missing.SelectedIndex],prefix=prefix.Text,topic_before=beforeTopic.Text,topic_after=afterTopic.Text,topic_override=topic.Text.Trim(),album_sep=divider.Text,subject_join=between.Text,name_join=nameGap.Text,subjects=people.Where(p=>p.Filled).Select(p=>p.Data()).ToArray(),image_template=image.Text,video_template=shareVideo.Checked?image.Text:video.Text};
}
