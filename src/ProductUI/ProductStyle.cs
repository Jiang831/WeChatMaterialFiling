using System.Drawing;
using System.Windows.Forms;

// Shared WinForms fallback of the frozen JZH graphite design. No independent page palette.
internal static class ProductStyle
{
    static readonly string Preference=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"WMF","palette.txt");
    static int LoadTheme(){try{return Math.Clamp(int.Parse(File.ReadAllText(Preference)),0,3);}catch{return 0;}}
    internal static Bitmap Swatch(int i){
        var bitmap=new Bitmap(18,18);
        using var g=Graphics.FromImage(bitmap);
        using var b=new SolidBrush(i switch{1=>Color.FromArgb(6,111,95),2=>Color.FromArgb(91,91,91),3=>Color.FromArgb(115,65,192),_=>Color.FromArgb(32,91,183)});
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;g.FillEllipse(b,2,2,14,14);return bitmap;
    }
    static int theme=LoadTheme();
    internal static void PaintLocate(object? sender,DataGridViewCellPaintingEventArgs e){
        if(sender is not DataGridView grid||e.RowIndex<0||e.ColumnIndex<0||grid.Columns[e.ColumnIndex].Name!="locate")return;
        e.PaintBackground(e.ClipBounds,true);
        var rect=e.CellBounds;
        rect.Inflate(-Dp(grid,7),-Dp(grid,8));
        if(rect.Height<Dp(grid,16))return;
        var g=e.Graphics!;
        var state=g.Save();
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using var shape=Corners(rect,Dp(grid,7));
        using var fill=new SolidBrush(Field);
        using var pen=new Pen(Focus);
        g.FillPath(fill,shape);
        g.DrawPath(pen,shape);
        TextRenderer.DrawText(g,e.FormattedValue?.ToString(),grid.Font,rect,Focus,
            TextFormatFlags.HorizontalCenter|TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine);
        g.Restore(state);
        e.Handled=true;
    }
    static void PaintCheck(object? sender,DataGridViewCellPaintingEventArgs e){
        if(sender is not DataGridView g||e.RowIndex<0||e.ColumnIndex<0||g.Columns[e.ColumnIndex] is not DataGridViewCheckBoxColumn)return;
        e.Paint(e.ClipBounds,e.PaintParts & ~DataGridViewPaintParts.ContentForeground);
        if(g.Rows[e.RowIndex].Cells[e.ColumnIndex].Tag is not false)ThemeCheck.Draw(g,e.Graphics!,e.CellBounds,e.FormattedValue is true?CheckState.Checked:CheckState.Unchecked,true);
        e.Handled=true;
    }
    internal static int AccentIndex=>theme;
    internal static readonly string[] Themes={"海湾蓝","松石绿","石墨灰","紫罗兰"};
    static readonly string ModeFile=Path.ChangeExtension(Preference,"mode");
    static bool LoadDark(){try{return File.ReadAllText(ModeFile)=="dark";}catch{return false;}}
    internal static bool Dark=LoadDark();
    static ProductStyle()=>SyncFramework();
    static void SyncFramework(){
        AntdUI.Config.Mode=Dark?AntdUI.TMode.Dark:AntdUI.TMode.Light;
        AntdUI.Style.SetPrimary(Accent);
        AntdUI.Style.Set(AntdUI.Colour.BgElevated,Field);
        AntdUI.Style.Set(AntdUI.Colour.BgContainer,Field);
        AntdUI.Style.Set(AntdUI.Colour.Text,Ink);
        AntdUI.Style.Set(AntdUI.Colour.BorderColor,Line);
    }
    internal static Color Ink=>Dark?Color.FromArgb(240,240,240):Color.FromArgb(31,43,61);
    internal static Color Muted=>Dark?Color.FromArgb(192,192,192):Color.FromArgb(83,98,118);
    internal static Color Line=>Dark?Color.FromArgb(72,72,72):Color.FromArgb(206,217,230);
    internal static Color Canvas=>Dark?Color.FromArgb(24,24,24):Color.White;
    internal static Color Field=>Dark?Color.FromArgb(42,42,42):Color.White;
    internal static Color Focus=>Dark?(theme switch{1=>Color.FromArgb(92,218,188),2=>Color.FromArgb(220,220,220),3=>Color.FromArgb(202,170,255),_=>Color.FromArgb(134,188,255)}):Accent;
    [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr h,int attr,ref int value,int size);
    [System.Runtime.InteropServices.DllImport("uxtheme.dll",CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
    static extern int SetWindowTheme(IntPtr h,string? name,string? id);
    static void Native(Control c){
        if(!c.IsHandleCreated)return;
        if(c is Form f&&f.TopLevel){int value=Dark?1:0;DwmSetWindowAttribute(c.Handle,20,ref value,4);}
        if(c is ScrollableControl or TextBox or ListBox or ScrollBar)
            SetWindowTheme(c.Handle,Dark?"DarkMode_Explorer":"Explorer",null);
    }
    internal static Color Accent=>Dark?(theme switch{1=>Color.FromArgb(12,120,102),2=>Color.FromArgb(91,91,91),3=>Color.FromArgb(123,76,202),_=>Color.FromArgb(45,98,185)}):theme switch{1=>Color.FromArgb(6,111,95),2=>Color.FromArgb(62,69,82),3=>Color.FromArgb(115,65,192),_=>Color.FromArgb(32,91,183)};
    internal static Color Selection=>Dark?(theme switch{1=>Color.FromArgb(25,73,69),2=>Color.FromArgb(65,65,65),3=>Color.FromArgb(71,49,99),_=>Color.FromArgb(35,64,100)}):theme switch{1=>Color.FromArgb(219,244,236),2=>Color.FromArgb(232,235,240),3=>Color.FromArgb(239,231,255),_=>Color.FromArgb(226,239,255)};
    internal static Color Surface=>Dark?Color.FromArgb(32,32,32):ControlPaint.LightLight(Selection);
    internal static void Theme(Control root,int index,bool dark){
        Dark=dark;
        theme=index;SyncFramework();
        Apply(root);
        try{Directory.CreateDirectory(Path.GetDirectoryName(Preference)!);File.WriteAllText(Preference,index.ToString());File.WriteAllText(ModeFile,Dark?"dark":"light");}
        catch(Exception){ProductNotice.Show("本次主题已切换，无法保存偏好。");}
    }
    internal static Control Input(Control owner,Control input,int width){
        input.Size=new Size(Dp(owner,width),Dp(owner,40));
        input.Margin=new Padding(Dp(owner,3));
        return input;
    }
    internal static System.Drawing.Drawing2D.GraphicsPath Corners(Rectangle r,int radius){
        var path=new System.Drawing.Drawing2D.GraphicsPath();
        int d=Math.Min(Math.Min(r.Width,r.Height),radius*2);
        if(d<2){path.AddRectangle(r);return path;}
        path.AddArc(r.Left,r.Top,d,d,180,90);
        path.AddArc(r.Right-d,r.Top,d,d,270,90);
        path.AddArc(r.Right-d,r.Bottom-d,d,d,0,90);
        path.AddArc(r.Left,r.Bottom-d,d,d,90,90);
        path.CloseFigure();
        return path;
    }
    static void Round(Graphics g,Rectangle r,Pen pen,int radius){
        r.Inflate(-1,-1);if(r.Width<2*radius||r.Height<2*radius)return;
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using var path=Corners(r,radius);g.DrawPath(pen,path);
    }
    internal static int Dp(Control c,int x)=>Math.Max(1,(int)Math.Round(x*c.DeviceDpi/96.0));
    internal static ChoiceBox PageSize(Control owner,int selected)
    {
        var size=new ChoiceBox{Width=Dp(owner,76),AccessibleName="每页条数"};
        size.Items.AddRange(new object[]{25,50,100});
        size.SelectedIndex=Array.IndexOf(new[]{25,50,100},selected);
        return size;
    }
    internal static string PageStatus(int offset,int size,int total)=>total==0?"无匹配记录":
        $"第 {offset/size+1} / {(total+size-1)/size} 页 · 共 {total} 条";
    static readonly System.Runtime.CompilerServices.ConditionalWeakTable<DataGridView,object> Styled=new();
    static readonly System.Runtime.CompilerServices.ConditionalWeakTable<Button,ButtonStateInfo> StyledButtons=new();
    internal static void DrawSort(Graphics g,Rectangle bounds,Font font,Color ink,string title,int dpi,SortOrder order){
        var flags=TextFormatFlags.NoPadding|TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine;
        int half=Math.Max(3,dpi*4/96);
        int w=Math.Min(TextRenderer.MeasureText(g,title,font,Size.Empty,flags).Width,bounds.Width-3*half);
        if(w<=0)return;
        int left=bounds.Left+(bounds.Width-w-3*half)/2;
        TextRenderer.DrawText(g,title,font,new Rectangle(left,bounds.Top,w+1,bounds.Height),ink,flags|TextFormatFlags.EndEllipsis);
        int x=left+w+2*half,y=bounds.Top+bounds.Height/2;
        using var muted=new SolidBrush(Muted);
        using var active=new SolidBrush(Focus);
        void Arrow(int cy,int direction,bool sorted)=>g.FillPolygon(sorted?active:muted,new Point[]{
            new(x-half,cy-direction*half/2),new(x+half,cy-direction*half/2),new(x,cy+direction*half/2)});
        Arrow(y-half+1,-1,order==SortOrder.Ascending);
        Arrow(y+half-1,1,order==SortOrder.Descending);
    }
    internal static void SortHeader(DataGridViewColumn col,string title,int direction){
        col.HeaderText=title;
        col.SortMode=DataGridViewColumnSortMode.Programmatic;
        col.HeaderCell.SortGlyphDirection=direction>0?SortOrder.Ascending:direction<0?SortOrder.Descending:SortOrder.None;
        var grid=col.DataGridView!;
        grid.CellPainting-=PaintSort;
        grid.CellPainting+=PaintSort;
    }
    static void PaintSort(object? sender,DataGridViewCellPaintingEventArgs e){
        if(e.RowIndex!=-1||e.ColumnIndex<0||sender is not DataGridView grid)return;
        var col=grid.Columns[e.ColumnIndex];
        if(col.SortMode==DataGridViewColumnSortMode.NotSortable)return;
        var clip=Rectangle.Intersect(e.ClipBounds,e.CellBounds);
        e.Paint(clip,e.PaintParts&~DataGridViewPaintParts.ContentForeground);
        var g=e.Graphics!;
        var state=g.Save();
        try{
            g.SetClip(clip,System.Drawing.Drawing2D.CombineMode.Intersect);
            DrawSort(g,e.CellBounds,e.CellStyle?.Font??grid.Font,e.CellStyle?.ForeColor??Ink,col.HeaderText,grid.DeviceDpi,col.HeaderCell.SortGlyphDirection);
        }finally{g.Restore(state);}
        e.Handled=true;
    }
    sealed record BoxWidth(int Value);
    internal static void Grid(DataGridView grid)
    {
        grid.CellPainting-=PaintSort;
        grid.CellPainting+=PaintSort;
        grid.CellPainting-=PaintCheck;
        grid.CellPainting+=PaintCheck;
        grid.CellBorderStyle=DataGridViewCellBorderStyle.SingleHorizontal;
        grid.ColumnHeadersBorderStyle=DataGridViewHeaderBorderStyle.None;
        grid.EnableHeadersVisualStyles=false;grid.GridColor=Line;grid.BackgroundColor=Canvas;grid.BorderStyle=BorderStyle.None;grid.SelectionMode=DataGridViewSelectionMode.FullRowSelect;
        grid.DefaultCellStyle=new DataGridViewCellStyle{ForeColor=Ink,BackColor=Canvas,SelectionBackColor=Selection,SelectionForeColor=Ink,Padding=new Padding(4),WrapMode=DataGridViewTriState.False};
        grid.ColumnHeadersDefaultCellStyle=new DataGridViewCellStyle{Alignment=DataGridViewContentAlignment.MiddleCenter,BackColor=Surface,ForeColor=Ink,SelectionBackColor=Surface,SelectionForeColor=Ink,Padding=new Padding(4)};
        grid.ColumnHeadersHeightSizeMode=DataGridViewColumnHeadersHeightSizeMode.AutoSize;grid.RowTemplate.Height=Dp(grid,40);
        foreach(DataGridViewRow row in grid.Rows)row.Height=Math.Max(row.Height,grid.RowTemplate.Height);
        if(Styled.TryGetValue(grid,out _))return;Styled.Add(grid,new object());
        // Let Fill distribute spare space. Measured minima trigger native scrolling only on overflow.
        var minima=new System.Runtime.CompilerServices.ConditionalWeakTable<DataGridViewColumn,BoxWidth>();
        bool pending=false;
        void FitColumns(){
            if(pending||grid.IsDisposed||!grid.IsHandleCreated)return;
            pending=true;
            grid.BeginInvoke(new Action(()=>{
                pending=false;
                if(grid.IsDisposed||!grid.Visible)return;
                grid.SuspendLayout();
                try{
                    foreach(DataGridViewColumn col in grid.Columns){
                        if(!col.Visible||col.InheritedAutoSizeMode!=DataGridViewAutoSizeColumnMode.Fill)continue;
                        int floor=minima.GetValue(col,c=>new BoxWidth(c.MinimumWidth)).Value;
                        int content=col.GetPreferredWidth(DataGridViewAutoSizeColumnMode.AllCellsExceptHeader,true);
                        int heading=TextRenderer.MeasureText(col.HeaderText,col.HeaderCell.InheritedStyle.Font??grid.Font).Width+
                            Dp(grid,col.SortMode==DataGridViewColumnSortMode.NotSortable?12:24);
                        int width=Math.Clamp(Math.Max(floor,Math.Max(heading,content+Dp(grid,4))),2,65536);
                        if(col.MinimumWidth!=width)col.MinimumWidth=width;
                    }
                }finally{grid.ResumeLayout(true);}
            }));
        }
        grid.ScrollBars=ScrollBars.Both;
        grid.HandleCreated+=(_,_)=>FitColumns();
        grid.VisibleChanged+=(_,_)=>FitColumns();
        grid.RowsAdded+=(_,_)=>FitColumns();
        grid.RowsRemoved+=(_,_)=>FitColumns();
        grid.ColumnAdded+=(_,_)=>FitColumns();
        grid.CellValueChanged+=(_,_)=>FitColumns();
        grid.DpiChangedAfterParent+=(_,_)=>FitColumns();
        FitColumns();
        grid.RowPostPaint+=(_,e)=>{if(e.RowIndex<0||e.RowIndex>=grid.Rows.Count||!(grid.Rows[e.RowIndex].Selected||(grid.Columns.Contains("marked")&&grid.Rows[e.RowIndex].Cells["marked"].Value is true)))return;using var brush=new SolidBrush(Accent);e.Graphics.FillRectangle(brush,e.RowBounds.Left,e.RowBounds.Top,Dp(grid,2),e.RowBounds.Height);};
        grid.DpiChangedAfterParent+=(_,_)=>{grid.RowTemplate.Height=Dp(grid,40);foreach(DataGridViewRow row in grid.Rows)row.Height=grid.RowTemplate.Height;};
    }
    sealed class ButtonStateInfo {internal bool Hover,Primary,Arrow,Swatch,MouseFocus;}
    internal static void MenuButton(Button b,bool swatch=false){
        Button(b);var style=StyledButtons.GetValue(b,_=>new ButtonStateInfo());
        style.Arrow=!swatch;style.Swatch=swatch;
    }
    internal static void KeyboardFocus(Control? control){
        if(control is Button button&&StyledButtons.TryGetValue(button,out var state)){
            state.MouseFocus=false;button.Invalidate();
        }
    }
    internal static Action AfterMenu(Button b){
        var style=StyledButtons.GetValue(b,_=>new ButtonStateInfo());
        bool mouse=style.MouseFocus;
        return ()=>{if(!b.IsDisposed){style.MouseFocus=mouse;style.Hover=false;b.Invalidate();}};
    }
    internal static void Button(Button b,bool primary=false)
    {
        if(!StyledButtons.TryGetValue(b,out var style)){
            style=new ButtonStateInfo();StyledButtons.Add(b,style);
            b.MouseDown+=(_,_)=>{style.MouseFocus=true;b.Invalidate();};
            b.LostFocus+=(_,_)=>{if(b.FindForm()?.ContainsFocus==true)style.MouseFocus=false;style.Hover=false;b.Invalidate();};
            b.KeyDown+=(_,_)=>{style.MouseFocus=false;b.Invalidate();};
            b.MouseEnter+=(_,_)=>{style.Hover=true;b.Invalidate();};
            b.MouseLeave+=(_,_)=>{style.Hover=false;b.Invalidate();};
            b.Paint+=(_,e)=>{
                var g=e.Graphics;
                var rect=b.ClientRectangle;rect.Inflate(-1,-1);
                int radius=Dp(b,7);
                if(rect.Width<2*radius||rect.Height<2*radius)return;
                bool hover=style.Hover&&b.Enabled&&b.ClientRectangle.Contains(b.PointToClient(Cursor.Position));
                bool focus=b.Focused&&!style.MouseFocus;
                bool stop=b.Tag is "safe-stop";
                bool stopping=stop&&!b.Enabled&&b.Text=="停止中…";
                bool secondary=b.Enabled&&b.Tag is "auto-fill";
                bool compact=b.Tag is "row-action" or "row-count" or "row-pending";
                if(compact&&!hover&&!focus){
                    g.Clear(b.Parent?.BackColor??Canvas);
                    Color color=!b.Enabled?Muted:b.Tag is "row-pending"?(b.Text=="0"?Muted:Dark?Color.FromArgb(255,183,94):Color.FromArgb(164,74,0)):b.Tag is "row-count"?Focus:Ink;
                    TextRenderer.DrawText(g,b.Text,b.Font,b.ClientRectangle,color,TextFormatFlags.HorizontalCenter|TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine);
                    return;
                }
                var fill=stopping?Color.FromArgb(144,79,8)
                    :!b.Enabled?Surface
                    :stop?(hover?Color.FromArgb(161,24,38):Color.FromArgb(199,35,53))
                    :style.Primary?(hover?ControlPaint.Dark(Accent,0.1f):Accent):hover?Selection:Field;
                var label=stopping?Color.White:!b.Enabled?Muted:stop||style.Primary?Color.White:secondary?Focus:Ink;
                g.Clear(b.Parent?.BackColor??Canvas);
                g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                using var brush=new SolidBrush(fill);
                using var shape=Corners(rect,radius);g.FillPath(brush,shape);
                using var outline=new Pen(focus||secondary?Focus:stop&&b.Enabled||stopping||style.Primary&&b.Enabled?fill:hover?Focus:Line,focus||secondary?2:1);
                Round(g,b.ClientRectangle,outline,radius);
                var area=style.Arrow?Rectangle.FromLTRB(0,0,Math.Max(1,b.Width-Dp(b,26)),b.Height):Rectangle.FromLTRB(b.Padding.Left,0,b.Width-b.Padding.Right,b.Height);
                TextRenderer.DrawText(g,b.Text,b.Font,area,label,TextFormatFlags.HorizontalCenter|TextFormatFlags.VerticalCenter|
                    TextFormatFlags.SingleLine|TextFormatFlags.EndEllipsis|TextFormatFlags.NoPadding|TextFormatFlags.NoPrefix);
                if(style.Arrow)ChoiceBox.Chevron(g,b,b.Width-Dp(b,17));
                if(style.Swatch&&b.Width>Dp(b,100)){
                    using var dot=new SolidBrush(Accent);
                    g.FillEllipse(dot,Dp(b,18),b.Height/2-Dp(b,6),Dp(b,12),Dp(b,12));
                    ChoiceBox.Chevron(g,b,b.Width-Dp(b,18));
                }
            };
        }
        style.Primary=primary;
        b.FlatAppearance.BorderSize=0;
        b.FlatStyle=FlatStyle.Flat;
        b.FlatAppearance.BorderColor=primary?Accent:Line;
        b.FlatAppearance.MouseOverBackColor=primary?ControlPaint.Dark(Accent,0.1f):Selection;
        b.FlatAppearance.MouseDownBackColor=primary?ControlPaint.Dark(Accent):Line;
        b.BackColor=primary?Accent:Field;
        b.ForeColor=primary?Color.White:Ink;
        b.UseVisualStyleBackColor=false;
        b.MinimumSize=new Size(Dp(b,48),Dp(b,b.Tag is "row-action" or "row-count" or "row-pending"?28:36));
        if(b.Padding.Right<=4)b.Padding=new Padding(4,0,4,0);
    }
    internal static void Clamp(Form f){var a=Screen.FromControl(f.Owner??f).WorkingArea;f.MinimumSize=new Size(Math.Min(f.MinimumSize.Width,Math.Max(1,a.Width-16)),Math.Min(f.MinimumSize.Height,Math.Max(1,a.Height-16)));f.Size=new Size(Math.Min(f.Width,Math.Max(1,a.Width-16)),Math.Min(f.Height,Math.Max(1,a.Height-16)));if(f.Owner!=null)f.Location=new Point(Math.Max(a.Left,Math.Min(f.Owner.Left+(f.Owner.Width-f.Width)/2,a.Right-f.Width)),Math.Max(a.Top,Math.Min(f.Owner.Top+(f.Owner.Height-f.Height)/2,a.Bottom-f.Height)));}
    static readonly System.Runtime.CompilerServices.ConditionalWeakTable<Control,object> Known=new();
    internal static void Apply(Control root)
    {
        bool first=!Known.TryGetValue(root,out _);
        if(first){
            Known.Add(root,new object());
            root.HandleCreated+=(_,_)=>Native(root);
            if(root is Panel or Form or TabPage)root.ControlAdded+=(_,e)=>{if(e.Control!=null)Apply(e.Control);};
        }
        Native(root);
        if(root is Form or Panel or TabPage or Label or ListBox or TabControl or CheckBox or RadioButton){
            root.ForeColor=Ink;
            if(root is not TabControl)root.BackColor=root.Tag is "reading"?Surface:root is Label or CheckBox or RadioButton?root.Parent?.BackColor??Canvas:Canvas;
        }
        if(root is Form f&&first){f.BackColor=Canvas;f.ForeColor=Ink;f.Font=new Font("Microsoft YaHei UI",10);f.AutoScaleMode=AutoScaleMode.Dpi;var logicalSize=f.Size;
            f.Shown+=(_,_)=>{
                if(!f.TopLevel)return;
                var area=Screen.FromControl(f.Owner??f).WorkingArea;
                if(f.WindowState==FormWindowState.Normal){
                    f.Size=new Size(Math.Min(Dp(f,logicalSize.Width),area.Width-12),Math.Min(Dp(f,logicalSize.Height),area.Height-12));
                    if(f.Owner==null)f.Location=new Point(area.Left+(area.Width-f.Width)/2,area.Top+(area.Height-f.Height)/2);
                }
                Clamp(f);
            };f.DpiChanged+=(_,_)=>{if(f.TopLevel)f.BeginInvoke(new Action(()=>Clamp(f)));};}
        if(root is Button b && b is not AppearanceButton){
            Button(b,StyledButtons.TryGetValue(b,out var style)&&style.Primary);
            if(first)b.DpiChangedAfterParent+=(_,_)=>b.MinimumSize=new Size(Dp(b,48),Dp(b,b.Tag is "row-action" or "row-count" or "row-pending"?28:36));
        }

        if(root is TextBox box){
            if(box.ReadOnly&&box.Multiline){box.TabStop=false;box.Select(0,0);}
            box.BorderStyle=BorderStyle.None;box.ForeColor=Ink;box.BackColor=box.ReadOnly&&box.Multiline?Surface:Field;
        }
        if(root is AntdUI.Input combo){
            combo.WaveSize=0;combo.Radius=7;combo.PlaceholderColor=Muted;
            combo.ForeColor=Ink;combo.BackColor=Field;combo.BorderColor=Line;combo.BorderActive=Focus;combo.BorderHover=Focus;
            combo.Height=Math.Max(Dp(combo,40),combo.Font.Height+Dp(combo,14));
        }
        if(root is AntdUI.Segmented seg){
            seg.BackColor=Selection;seg.BackActive=Field;seg.ForeColor=Muted;seg.ForeActive=Focus;seg.BackHover=Field;
        }
        if(root is ListBox list){list.BackColor=Field;list.ForeColor=Ink;}
        if(root is CheckBox cb){cb.FlatStyle=FlatStyle.Flat;cb.FlatAppearance.CheckedBackColor=Selection;cb.ForeColor=Ink;}
        if(root is DataGridView grid){
            Grid(grid);
            foreach(DataGridViewColumn col in grid.Columns)if(col is DataGridViewLinkColumn link)
                link.LinkColor=link.VisitedLinkColor=link.ActiveLinkColor=Focus;
            foreach(DataGridViewRow row in grid.Rows)foreach(DataGridViewCell cell in row.Cells)
                if(cell.HasStyle&&!cell.Style.ForeColor.IsEmpty)cell.Style.ForeColor=Ink;
        }
        foreach(Control child in root.Controls)Apply(child);
    }
}

internal sealed class ChoiceBox:Button
{
    public List<object> Items {get;}=new();
    int selected=-1;
    public event EventHandler? SelectedIndexChanged;
    public object? SelectedValue=>selected>=0?Items[selected]:null;
    [System.ComponentModel.DefaultValue(-1)]
    public int SelectedIndex {
        get=>selected;
        set{
            if(value==selected||value< -1||value>=Items.Count)return;
            selected=value; Text=SelectedValue?.ToString()??"";
            SelectedIndexChanged?.Invoke(this,EventArgs.Empty);
        }
    }
    public ChoiceBox(){
        AccessibleRole=AccessibleRole.ComboBox;
        ProductStyle.MenuButton(this);
        Height=ProductStyle.Dp(this,40);
    }
    protected override bool ProcessCmdKey(ref Message msg,Keys keyData){
        if(keyData is Keys.F4 or (Keys.Alt|Keys.Down)){PerformClick();return true;}
        if(keyData is Keys.Up or Keys.Down && Items.Count>0){
            SelectedIndex=Math.Clamp(selected+(keyData==Keys.Down?1:-1),0,Items.Count-1);
            return true;
        }
        return base.ProcessCmdKey(ref msg,keyData);
    }
    protected override void OnClick(EventArgs e){
        base.OnClick(e);
        if(Items.Count==0||IsDisposed)return;
        var popup=new ProductMenu();
        for(int i=0;i<Items.Count;i++){
            int index=i;
            var row=new ToolStripMenuItem(Items[i].ToString()){Checked=i==selected};
            row.Click+=(_,_)=>SelectedIndex=index;
            popup.Items.Add(row);
        }
        popup.DisposeAfterClose();
        popup.Show(this,new Point(0,Height));
        if(selected>=0&&!popup.IsDisposed)popup.Items[selected].Select();
    }
    internal static void Chevron(Graphics g,Control c,int x,bool up=false){
        int y=c.Height/2,a=ProductStyle.Dp(c,4),b=up?-ProductStyle.Dp(c,2):ProductStyle.Dp(c,2);
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using var pen=new Pen(ProductStyle.Muted,1.6f*c.DeviceDpi/96);
        g.DrawLines(pen,new Point[]{new(x-a,y-b),new(x,y+b),new(x+a,y-b)});
    }
}

internal sealed class AppearanceButton:Button
{
    public AppearanceButton(){
        FlatStyle=FlatStyle.Flat;FlatAppearance.BorderSize=0;
        Cursor=Cursors.Hand;AccessibleRole=AccessibleRole.PushButton;
    }
    protected override void OnPaint(PaintEventArgs e){
        var g=e.Graphics;g.Clear(ProductStyle.Canvas);
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        g.TranslateTransform(Width/2f,Height/2f);
        g.ScaleTransform(DeviceDpi/96f,DeviceDpi/96f);
        bool hot=ClientRectangle.Contains(PointToClient(MousePosition))||Focused;
        using var pen=new Pen(hot?ProductStyle.Focus:ProductStyle.Muted,1.5f);
        using var fill=new SolidBrush(ProductStyle.Accent);
        if(hot){using var bg=new SolidBrush(ProductStyle.Field);g.FillEllipse(bg,-15,-15,30,30);}
        g.DrawEllipse(pen,-8,-8,16,16);
        g.FillPie(fill,-6,-6,12,12,90,180);
    }
}

internal sealed class ProductMenu:ToolStripDropDown
{
    sealed class MenuRenderer:ToolStripProfessionalRenderer
    {
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e){
            var g=e.Graphics;
            g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using var pen=new Pen(ProductStyle.Line);
            int r=ProductStyle.Dp(e.ToolStrip!,8);
            using var shape=ProductStyle.Corners(new Rectangle(0,0,e.ToolStrip.Width-1,e.ToolStrip.Height-1),r);
            g.DrawPath(pen,shape);
        }
        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e){
            using var pen=new Pen(ProductStyle.Line);
            e.Graphics.DrawLine(pen,8,e.Item.Height/2,e.Item.Width-8,e.Item.Height/2);
        }
        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e){
            bool active=e.ToolStrip is ProductMenu {SourceControl:ChoiceBox} && e.Item is ToolStripMenuItem {Checked:true};
            if((!active&&!e.Item.Selected)||!e.Item.Enabled)return;
            int r=ProductStyle.Dp(e.ToolStrip!,5);
            using var brush=new SolidBrush(ProductStyle.Selection);
            e.Graphics.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using var shape=ProductStyle.Corners(new Rectangle(0,1,e.Item.Width,e.Item.Height-2),r);
            e.Graphics.FillPath(brush,shape);
        }
        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e){
            var item=e.Item;
            var rect=new Rectangle(-item.Bounds.Left,0,e.ToolStrip!.Width,item.Height);
            TextRenderer.DrawText(e.Graphics,item.Text,item.Font,rect,item.Enabled?ProductStyle.Ink:ProductStyle.Muted,
                TextFormatFlags.VerticalCenter|TextFormatFlags.HorizontalCenter|TextFormatFlags.SingleLine|TextFormatFlags.NoPadding);
            int d=ProductStyle.Dp(e.ToolStrip!,12),y=(rect.Height-d)/2;
            if(item.Image!=null)e.Graphics.DrawImage(item.Image,new Rectangle(rect.Left+d,y,d,d));
            if(e.ToolStrip is ProductMenu {SourceControl:AppearanceButton} && item is ToolStripMenuItem {Checked:true}){
                using var pen=new Pen(ProductStyle.Focus,Math.Max(1.5f,d/7f));
                int x=rect.Right-2*d;
                e.Graphics.DrawLines(pen,new Point[]{new(x,y+d/2),new(x+d/3,y+d*5/6),new(x+d,y+d/6)});
            }
        }
    }
    Control? SourceControl;
    protected override ToolStripItem CreateDefaultItem(string? text,Image? image,EventHandler? onClick)
        =>new ToolStripMenuItem(text,image,onClick);
    public new void Show(Control source,Point position){
        SourceControl=source;
        base.Show(source,position);
    }
    // WinForms still uses the dropdown while unwinding Closed.
    internal void DisposeAfterClose(){
        Closed+=(_,_)=>{
            if(SourceControl?.FindForm() is Form form && form.IsHandleCreated&&!form.IsDisposed)
                form.BeginInvoke(new Action(Dispose));
        };
    }
    Rectangle? cell;
    internal void ShowCell(Control grid,Rectangle bounds){
        cell=grid.RectangleToScreen(bounds);
        Show(grid,new Point(bounds.Left,bounds.Bottom));
    }
    protected override void OnOpened(EventArgs e){
        if(SourceControl is Control source){
            var anchor=cell??source.RectangleToScreen(source.ClientRectangle);
            var area=Screen.FromRectangle(anchor).WorkingArea;
            int x=source is AppearanceButton?anchor.Right-Width:anchor.Left+(anchor.Width-Width)/2;
            int gap=ProductStyle.Dp(source,4);
            int y=anchor.Bottom+gap+Height<=area.Bottom?anchor.Bottom+gap:anchor.Top-gap-Height;
            Location=new Point(Math.Clamp(x,area.Left,Math.Max(area.Left,area.Right-Width)),
                Math.Clamp(y,area.Top,Math.Max(area.Top,area.Bottom-Height)));
        }
        base.OnOpened(e);
    }
    protected override void OnSizeChanged(EventArgs e){
        base.OnSizeChanged(e);
        if(Width<2||Height<2)return;
        using var path=ProductStyle.Corners(ClientRectangle,ProductStyle.Dp(this,8));
        Region=new Region(path);
    }
    public ProductMenu(){
        LayoutStyle=ToolStripLayoutStyle.Flow;
        var flow=(FlowLayoutSettings)LayoutSettings!;
        flow.FlowDirection=FlowDirection.TopDown;flow.WrapContents=false;
        Renderer=new MenuRenderer();
        Opening+=(_,_)=>{
            BackColor=ProductStyle.Field;ForeColor=ProductStyle.Ink;
            var source=SourceControl??this;
            int Scale(int value)=>ProductStyle.Dp(source,value);
            Font=source.FindForm()?.Font??source.Font;
            Padding=new Padding(Scale(4));
            int width=source is ChoiceBox?Math.Min(source.Width,Scale(190))-Padding.Horizontal:Scale(84);
            foreach(ToolStripItem row in Items)
                width=Math.Max(width,TextRenderer.MeasureText(row.Text,Font,Size.Empty,TextFormatFlags.NoPadding).Width+Scale(source is AppearanceButton?60:22));
            AutoSize=false;
            int height=Padding.Vertical;
            foreach(ToolStripItem item in Items){
                item.ForeColor=ForeColor;
                item.AutoSize=false;item.Padding=Padding.Empty;item.Margin=Padding.Empty;
                item.Size=new Size(width,item is ToolStripSeparator?Scale(9):Math.Max(Scale(32),Font.Height+Scale(10)));
                height+=item.Height;
            }
            Size=new Size(width+Padding.Horizontal,height);
        };
    }
}

// Keep the native text control for selection, copying, accessibility and keyboard navigation.
internal sealed class ReadingPane:Panel
{
    readonly TextBox text;
    readonly Rail rail;
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern IntPtr SendMessage(IntPtr h,int msg,IntPtr w,IntPtr l);
    int Line(int msg)=>text.IsHandleCreated?(int)SendMessage(text.Handle,msg,0,0):0;
    int First=>Line(0xCE);
    int Count=>Line(0xBA);
    int LineHeight(){
        if(text.IsHandleCreated&&Count>1){
            int next=text.GetFirstCharIndexFromLine(1);
            if(next>0){
                int h=text.GetPositionFromCharIndex(next).Y-text.GetPositionFromCharIndex(0).Y;
                if(h>0&&h<=2*text.Font.Height)return h;
            }
        }
        return Math.Max(1,TextRenderer.MeasureText("图Ag",text.Font,Size.Empty,TextFormatFlags.NoPadding|TextFormatFlags.SingleLine).Height);
    }
    int Page=>Math.Max(1,text.ClientSize.Height/LineHeight());
    int Max=>Math.Max(0,Count-Page);
    void MoveTo(int pos){
        if(!text.IsHandleCreated)return;
        SendMessage(text.Handle,0xB6,0,Math.Clamp(pos,0,Max)-First);
        rail.Invalidate();
    }
    public ReadingPane(TextBox box){
        Tag="reading";Dock=DockStyle.Fill;Padding=new Padding(9,5,4,5);
        text=box;box.BorderStyle=BorderStyle.None;box.ScrollBars=ScrollBars.None;box.WordWrap=true;box.Dock=DockStyle.Fill;
        rail=new Rail(this){Dock=DockStyle.Right,Width=ProductStyle.Dp(this,14)};
        Controls.Add(box);Controls.Add(rail);
        void AlignLines(){
            if(ClientSize.Height<Font.Height+4)return;
            int spare=(ClientSize.Height-4)%LineHeight();
            var pad=new Padding(9,2+spare/2,4,2+spare-spare/2);
            if(Padding!=pad)Padding=pad;
        }
        Resize+=(_,_)=>AlignLines();box.FontChanged+=(_,_)=>AlignLines();AlignLines();
        box.TextChanged+=(_,_)=>{AlignLines();rail.Invalidate();};box.Resize+=(_,_)=>rail.Invalidate();
        box.KeyUp+=(_,_)=>rail.Invalidate();box.MouseUp+=(_,_)=>rail.Invalidate();
        box.MouseWheel+=(_,e)=>{if(e is HandledMouseEventArgs he)he.Handled=true;MoveTo(First-Math.Sign(e.Delta)*3);};
        box.VisibleChanged+=(_,_)=>rail.Invalidate();
    }
    sealed class Rail:Control
    {
        readonly ReadingPane pane;
        int offset;
        public Rail(ReadingPane p){pane=p;DoubleBuffered=true;TabStop=false;}
        Rectangle Thumb(){
            if(pane.Max==0||Height<10)return Rectangle.Empty;
            int h=Math.Min(Height,Math.Max(ProductStyle.Dp(this,18),Height*pane.Page/Math.Max(1,pane.Count)));
            int w=ProductStyle.Dp(this,Capture||ClientRectangle.Contains(PointToClient(MousePosition))?8:5);
            return new Rectangle((Width-w)/2,(Height-h)*Math.Min(pane.First,pane.Max)/Math.Max(1,pane.Max),w,h);
        }
        protected override void OnPaint(PaintEventArgs e){
            e.Graphics.Clear(ProductStyle.Surface);var r=Thumb();if(r.IsEmpty)return;
            e.Graphics.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using var brush=new SolidBrush(Capture?ProductStyle.Focus:Color.FromArgb(150,ProductStyle.Muted));
            e.Graphics.FillRoundedRectangle(brush,r,new Size(r.Width/2,r.Width/2));
        }
        protected override void OnMouseDown(MouseEventArgs e){
            var t=Thumb();if(t.IsEmpty||e.Button!=MouseButtons.Left)return;
            if(e.Y<t.Top||e.Y>=t.Bottom){pane.MoveTo(pane.First+(e.Y<t.Top?-pane.Page:pane.Page));return;}
            offset=e.Y-t.Top;Capture=true;Invalidate();
        }
        protected override void OnMouseMove(MouseEventArgs e){if(Capture)pane.MoveTo((int)((long)(e.Y-offset)*pane.Max/Math.Max(1,Height-Thumb().Height)));}
        protected override void OnMouseUp(MouseEventArgs e){Capture=false;Invalidate();}
        protected override void OnMouseEnter(EventArgs e)=>Invalidate();
        protected override void OnMouseLeave(EventArgs e)=>Invalidate();
        protected override void OnMouseWheel(MouseEventArgs e)=>pane.MoveTo(pane.First-Math.Sign(e.Delta)*3);
    }
}

internal sealed class RuleTabs:Panel
{
    readonly FlowLayoutPanel bar=new(){Dock=DockStyle.Top,AutoSize=true,Padding=new Padding(8,4,8,4)};
    readonly Panel pages=new(){Dock=DockStyle.Fill};
    public RuleTabs(){Controls.Add(pages);Controls.Add(bar);}
    public void AddPage(Panel page){
        var button=new Button{Text=page.Text,AutoSize=true,AccessibleName=page.Text};
        pages.Controls.Add(page);bar.Controls.Add(button);
        page.Visible=pages.Controls.Count==1;ProductStyle.Button(button,pages.Controls.Count==1);
        button.Click+=(_,_)=>{
            foreach(Control item in pages.Controls)item.Visible=item==page;
            foreach(Button item in bar.Controls)ProductStyle.Button(item,item==button);
        };
    }
}

internal sealed class ThemeCheck:CheckBox {
    public ThemeCheck(){DoubleBuffered=true;FlatStyle=FlatStyle.Flat;Cursor=Cursors.Hand;}
    public override Size GetPreferredSize(Size size){
        var result=base.GetPreferredSize(size);
        return new Size(result.Width+ProductStyle.Dp(this,10),Math.Max(result.Height,ProductStyle.Dp(this,24)));
    }
    internal static void Draw(Control owner,Graphics g,Rectangle rect,CheckState state,bool center=false){
        int n=Math.Min(ProductStyle.Dp(owner,16),Math.Min(rect.Width,rect.Height)-2);
        if(n<4)return;
        var saved=g.Save();
        g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        g.TranslateTransform(rect.X+(center?(rect.Width-n)/2:1),rect.Y+(rect.Height-n)/2);
        g.ScaleTransform(n/16f,n/16f);
        bool on=state!=CheckState.Unchecked;
        using var path=new System.Drawing.Drawing2D.GraphicsPath();
        path.AddArc(0,0,7,7,180,90);path.AddArc(9,0,7,7,270,90);path.AddArc(9,9,7,7,0,90);path.AddArc(0,9,7,7,90,90);path.CloseFigure();
        using var fill=new SolidBrush(on?ProductStyle.Accent:ProductStyle.Field);
        using var edge=new Pen(on?ProductStyle.Accent:ProductStyle.Muted,1.3f);
        g.FillPath(fill,path);g.DrawPath(edge,path);
        using var tick=new Pen(Color.White,2);
        if(state==CheckState.Checked)g.DrawLines(tick,new Point[]{new(3,8),new(7,12),new(13,4)});
        else if(on)g.DrawLine(tick,3,8,13,8);
        g.Restore(saved);
    }
    protected override void OnPaint(PaintEventArgs e){
        e.Graphics.Clear(BackColor);
        Draw(this,e.Graphics,ClientRectangle,CheckState);
        int x=ProductStyle.Dp(this,24);
        if(Width>x)TextRenderer.DrawText(e.Graphics,Text,Font,new Rectangle(x,0,Width-x,Height),Enabled?ProductStyle.Ink:ProductStyle.Muted,TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine|TextFormatFlags.NoPrefix|TextFormatFlags.EndEllipsis);
        if(Focused&&ShowFocusCues)ControlPaint.DrawFocusRectangle(e.Graphics,ClientRectangle,ProductStyle.Focus,BackColor);
    }
}
internal sealed class ScopeList:CheckedListBox {
    protected override void OnDrawItem(DrawItemEventArgs e){
        if(e.Index<0||e.Index>=Items.Count)return;
        e.DrawBackground();
        ThemeCheck.Draw(this,e.Graphics,e.Bounds,GetItemCheckState(e.Index));
        var r=e.Bounds;int x=ProductStyle.Dp(this,24);r.X+=x;r.Width-=x;
        TextRenderer.DrawText(e.Graphics,GetItemText(Items[e.Index]),Font,r,e.ForeColor,TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine|TextFormatFlags.NoPrefix);
        e.DrawFocusRectangle();
    }
}


// Keep status text readable while the parent panel is locked during a lookup.
internal sealed class ReadableStatusLabel:Label
{
    protected override void OnPaint(PaintEventArgs e)
    {
        if(Enabled){base.OnPaint(e);return;}
        TextRenderer.DrawText(e.Graphics,Text,Font,ClientRectangle,ProductStyle.Muted,
            TextFormatFlags.VerticalCenter|TextFormatFlags.SingleLine|TextFormatFlags.NoPrefix|TextFormatFlags.EndEllipsis);
    }
}

// Plain explanatory text. Scroll the container only on true overflow.
internal sealed class MessageBody:Panel
{
    readonly Label content=new(){AutoSize=true,UseMnemonic=false,Margin=Padding.Empty};
    public MessageBody(){
        AutoScroll=true;TabStop=false;Controls.Add(content);
        ClientSizeChanged+=(_,_)=>Wrap();
        TextChanged+=(_,_)=>{AutoScrollPosition=Point.Empty;content.Text=Text;Wrap();};
    }
    void Wrap(){
        int width=Math.Max(1,Width-SystemInformation.VerticalScrollBarWidth-Padding.Horizontal);
        if(content.MaximumSize.Width!=width)content.MaximumSize=new Size(width,0);
    }
}

internal static class ProductNotice
{
    internal static DialogResult Show(string message,string title="微信素材整理")
        =>Show(Form.ActiveForm,message,title);

    internal static DialogResult Show(Form? owner,string message,string title="微信素材整理",
        MessageBoxButtons buttons=MessageBoxButtons.OK,MessageBoxIcon icon=MessageBoxIcon.None,
        MessageBoxDefaultButton defaultButton=MessageBoxDefaultButton.Button1)
    {
        if(owner!=null)owner=owner.TopLevelControl as Form??Form.ActiveForm;
        bool question=buttons==MessageBoxButtons.YesNo;
        using var font=new Font("Microsoft YaHei UI",10);
        var measured=TextRenderer.MeasureText(message,font,new Size(420,int.MaxValue),
            TextFormatFlags.WordBreak|TextFormatFlags.NoPrefix);
        int height=Math.Clamp(measured.Height+136,172,520);
        using var box=new Form{Text=title=="WMF"?"微信素材整理":title,Font=font,ShowInTaskbar=false,
            StartPosition=owner==null?FormStartPosition.CenterScreen:FormStartPosition.CenterParent,
            MinimizeBox=false,MaximizeBox=false,Size=new Size(500,height),MinimumSize=new Size(360,172),
            Padding=new Padding(18,16,18,12)};
        var body=new MessageBody{Dock=DockStyle.Fill,Text=message.ReplaceLineEndings()};
        var bar=new FlowLayoutPanel{Dock=DockStyle.Bottom,Height=56,FlowDirection=FlowDirection.RightToLeft,
            Padding=new Padding(0,12,0,0),WrapContents=false};
        var accept=new Button{Text=question?"是":"确定",DialogResult=question?DialogResult.Yes:DialogResult.OK,Width=98,Height=38};
        var decline=new Button{Text="否",DialogResult=DialogResult.No,Width=98,Height=38,Visible=question};
        bar.Controls.AddRange(new Control[]{accept,decline});
        box.Controls.AddRange(new Control[]{body,bar});
        ProductStyle.Apply(box);
        body.BackColor=ProductStyle.Canvas;
        ProductStyle.Button(accept,true);
        var initial=question&&defaultButton==MessageBoxDefaultButton.Button2?decline:accept;
        box.AcceptButton=initial;
        box.CancelButton=question?decline:accept;
        box.Shown+=(_,_)=>initial.Focus();
        return owner==null?box.ShowDialog():box.ShowDialog(owner);
    }
}
