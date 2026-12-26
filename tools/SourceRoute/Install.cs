 internal const string SourceZip = "__ZIP__";
 internal const string Inventory = "__INDEX__";
__LOCATION__
__SETUP__
 internal static void ConfigureBuild(ProcessStartInfo psi,string root)
 {
    psi.EnvironmentVariables["EnableSourceControlManagerQueries"]="false";
    psi.EnvironmentVariables["IncludeSourceRevisionInInformationalVersion"]="false";
    psi.EnvironmentVariables["DebugType"]="None";
    psi.EnvironmentVariables["ContinuousIntegrationBuild"]="true";
    psi.EnvironmentVariables["PathMap"]=root+"=/_/WMF2";
 }
 static string Digest(Stream stream) => Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(stream)).ToLowerInvariant();

 internal static void VerifyTree(string root)
 {
    var index = Path.Combine(root, "source-files.json");
    if ((File.GetAttributes(index)&FileAttributes.ReparsePoint)!=0) throw new InvalidDataException("源码索引不能重定向。");
    using var input = File.OpenRead(index);
    if (Digest(input) != Inventory) throw new InvalidDataException("源码索引不匹配。");
    input.Position = 0;
    using var doc = System.Text.Json.JsonDocument.Parse(input);
    foreach (var item in doc.RootElement.EnumerateObject()) {
        string path = root;
        foreach (var part in item.Name.Split('/')) {
            path = Path.Combine(path,part);
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint)!=0)
                throw new InvalidDataException("源码目录出现重定向。");
        }
        using var file = File.OpenRead(path);
        if (Digest(file) != item.Value.GetString()) throw new InvalidDataException("源码不一致，请恢复配套版本。"+item.Name);
    }
 }

 internal static string Install(string parent, string zip)
 {
    string target = Path.Combine(parent,SourceZip);
    for (var dir = new DirectoryInfo(parent); dir != null; dir = dir.Parent)
        if (dir.Exists && (dir.Attributes & FileAttributes.ReparsePoint)!=0)
            throw new InvalidDataException("安装路径不能经过重定向目录。");
    Directory.CreateDirectory(parent);
    if ((File.GetAttributes(parent) & FileAttributes.ReparsePoint)!=0) throw new InvalidDataException("安装目录不能重定向。");
    using var gate = new FileStream(Path.Combine(parent,"source.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
    if (Directory.Exists(target)) {
        if ((File.GetAttributes(target)&FileAttributes.ReparsePoint)!=0) throw new InvalidDataException("安装目录不能重定向。");
        VerifyTree(target);
        return target;
    }
    using var file = File.OpenRead(zip);
    if (Digest(file)!=SourceZip) throw new InvalidDataException("源码包与动作摘要不一致，未安装。");
    file.Position=0;
    string stage=Path.Combine(parent,"stage-"+Guid.NewGuid().ToString("N"));
    System.IO.Compression.ZipFile.ExtractToDirectory(file,stage);
    VerifyTree(stage);
    Directory.Move(stage,target);
    return target;
 }

 internal static string InstallPrebuilt(string project, string zip)
 {
    if (PrebuiltZip.Length!=64 || PrebuiltIndex.Length!=64)
        throw new InvalidDataException("当前动作未绑定预编译程序包。");
    string cache = Path.Combine(project, ".r4-product");
    Directory.CreateDirectory(cache);
    if ((File.GetAttributes(cache)&FileAttributes.ReparsePoint)!=0)
        throw new InvalidDataException("缓存目录不能重定向。");
    using var gate = new FileStream(Path.Combine(cache,"build.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None);
    string folder = Path.Combine(cache,"product");
    if (!Directory.Exists(folder)) {
        using var input = File.OpenRead(zip);
        if (Digest(input)!=PrebuiltZip) throw new InvalidDataException("预编译程序包与动作摘要不一致，未安装。");
        input.Position = 0;
        string stage = Path.Combine(cache,"prebuilt-"+Guid.NewGuid().ToString("N"));
        try {
            System.IO.Compression.ZipFile.ExtractToDirectory(input,stage);
            string indexPath = Path.Combine(stage,"files.json");
            if (!File.Exists(indexPath) || (File.GetAttributes(indexPath)&FileAttributes.ReparsePoint)!=0)
                throw new InvalidDataException("预编译程序包缺少有效文件索引。");
            using (var idx = File.OpenRead(indexPath))
                if (Digest(idx)!=PrebuiltIndex) throw new InvalidDataException("预编译程序包索引摘要不匹配。");
            var expected = JsonSerializer.Deserialize<Dictionary<string,string>>(File.ReadAllBytes(indexPath));
            var actual = FilesIn(stage);
            if (expected==null || actual.Count!=expected.Count || actual.Any(p=>!expected.TryGetValue(p.Key,out var h)||h!=p.Value))
                throw new InvalidDataException("预编译程序包内容与索引不符，已拒绝安装。");
            Directory.Move(stage,folder);
        } catch {
            if (Directory.Exists(stage)) Directory.Delete(stage,true);
            throw;
        }
    }
    var verified = FilesIn(folder);
    var locked = JsonSerializer.Deserialize<Dictionary<string,string>>(File.ReadAllBytes(Path.Combine(folder,"files.json")));
    if (locked==null || verified.Count!=locked.Count || verified.Any(p=>!locked.TryGetValue(p.Key,out var h)||h!=p.Value))
        throw new InvalidDataException("本机程序缓存损坏，请关闭程序并移走该版本的 product 缓存后重试。");
    return Path.Combine(folder,"WMF.Product.exe");
 }

 internal static string EnsureAt(string saved,string fallback,Func<string,string> choose,Func<string,string,string> obtain){
    string root=ReadHome(saved);
    string parent=Path.Combine(root,"versions");
    if(!Directory.Exists(Path.Combine(parent,SourceZip))){
        root=choose(root);
        if(root==null)return null;
        root=CheckedHome(root);
        parent=Path.Combine(root,"versions");
    }
    var zip=Directory.Exists(Path.Combine(parent,SourceZip))?null:obtain(root,fallback);
    if(zip==null && !Directory.Exists(Path.Combine(parent,SourceZip)))return null;
    return Install(parent,zip);
 }
 internal static string RecoverAt(string oldRoot,Func<string> pick,Func<string,string,string> obtain){
    var selected=pick();
    if(selected==null)return null;
    string root=CheckedHome(selected);
    string old=CheckedHome(oldRoot);
    if((root+Path.DirectorySeparatorChar).StartsWith(old+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase) ||
       (old+Path.DirectorySeparatorChar).StartsWith(root+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
        throw new InvalidDataException("请选择与原程序目录相互独立的新位置。");
    if(Directory.Exists(root) && Directory.EnumerateFileSystemEntries(root).Any())
        throw new InvalidDataException("恢复位置非空，请选择空目录。");
    string zip=obtain(root,Path.Combine(old,"WMF-source.zip"));
    if(zip==null)return null;
    using var input=File.OpenRead(zip);
    if(Digest(input)!=SourceZip)throw new InvalidDataException("恢复包与动作摘要不一致，未安装。");
    return Install(Path.Combine(root,"versions"),zip);
 }
 static string EnsureSource(Func<string,string> choose,Func<string,string,string> obtain) {
    try{return EnsureAt(LocationFile,Path.Combine(Home,"WMF-source.zip"),choose,obtain);}
    catch(UnauthorizedAccessException ex){throw new InvalidOperationException("没有读写权限，请检查程序目录或选择其他文件夹。",ex);}
 }
