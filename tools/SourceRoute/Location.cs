 internal const string Home = @"__HOME__";
 internal static string Settings => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"WeChatMaterialFiling");
 internal static string LocationFile => Path.Combine(Settings,"location-__ZIP__.txt");
 internal static string CheckedHome(string value) {
    if(string.IsNullOrWhiteSpace(value) || !Path.IsPathFullyQualified(value) || value.StartsWith(@"\\") ||
       value.Length<4 || value[1]!=':' || value.Substring(2).Contains(':'))
        throw new InvalidDataException("请选择本机磁盘上的程序目录。");
    var full=Path.TrimEndingDirectorySeparator(Path.GetFullPath(value));
    if(!string.Equals(Path.GetFileName(full),"WeChatMaterialFiling",StringComparison.OrdinalIgnoreCase))
        throw new InvalidDataException("程序目录记录无效，请检查 "+LocationFile);
    for(var dir=new DirectoryInfo(full);dir!=null;dir=dir.Parent)
        if(dir.Exists && (dir.Attributes&FileAttributes.ReparsePoint)!=0)
            throw new InvalidDataException("安装路径不能经过重定向目录。");
    return full;
 }
 internal static string ReadHome(string file) {
    if(!File.Exists(file))file=Path.Combine(Path.GetDirectoryName(file),"location.txt");
    return File.Exists(file)?CheckedHome(File.ReadAllText(file)):Home;
 }
 internal static void SaveReadyHome(string file,string project) {
    var version=new DirectoryInfo(project);
    if(version.Parent?.Name!="versions" || version.Parent.Parent==null)
        throw new InvalidDataException("程序版本目录无效。");
    var root=CheckedHome(version.Parent.Parent.FullName);
    if(!File.Exists(file) || ReadHome(file)!=root)Remember(file,root);
 }
 internal static void Remember(string file,string location) {
    string full=CheckedHome(location);
    Directory.CreateDirectory(Path.GetDirectoryName(file));
    string temp=file+"."+Guid.NewGuid().ToString("N");
    try {File.WriteAllText(temp,full);File.Move(temp,file,true);}
    finally {if(File.Exists(temp))File.Delete(temp);}
 }
 internal static string Versions => Path.Combine(ReadHome(LocationFile),"versions");
