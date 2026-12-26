param([ValidateSet('home','collect','environment','update','open','groups')][string]$Command='home',[switch]$Quicker,[switch]$ExistingUi,[string]$PythonPath)
$ErrorActionPreference='Stop'
$project=$PSScriptRoot
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$mutex=$null;$owned=$false;$stage=$null;$form=$null;$receipt=$null;$log=$null;$phase='启动引导';$exitCode=1;$started=[Diagnostics.Stopwatch]::StartNew()
function Set-Stage([string]$Text){
    $script:phase=$Text
    Write-Output "WMF_STAGE: $Text"
    if($script:log){Add-Content -LiteralPath $script:log -Value ((Get-Date -Format o)+' +'+$script:started.ElapsedMilliseconds+'ms '+$Text) -Encoding UTF8}
    if($script:form){$script:label.Text=$Text;Update-ProgressWindow}
}
function Update-ProgressWindow {
    if($script:form -and !$script:form.Visible -and (!$ExistingUi -or $script:started.Elapsed.TotalSeconds -ge 2)){$script:form.Show()}
    [System.Windows.Forms.Application]::DoEvents()
}
function Pump-Wait([int]$Milliseconds){Update-ProgressWindow;Start-Sleep -Milliseconds $Milliseconds}
function Read-ProductFrameBytes($Pipe,[int]$Length,$Clock){
    $buffer=New-Object byte[] $Length
    $offset=0
    while($offset -lt $Length){
        $read=$Pipe.ReadAsync($buffer,$offset,$Length-$offset)
        if(!$read.Wait([Math]::Max(1,1200-[int]$Clock.ElapsedMilliseconds))){throw '等待已有窗口回应超时。'}
        $count=$read.GetAwaiter().GetResult()
        if($count -eq 0){throw '已有窗口关闭了连接。请核对产品版本。'}
        $offset+=$count
    }
    return ,$buffer
}
function Send-ToRunningProduct([string]$Entry,[Guid]$RequestId,[string]$Version){
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    try{$sid=$identity.User}finally{$identity.Dispose()}
    $sha=[Security.Cryptography.SHA256]::Create()
    try{$suffix=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($sid.Value))).Replace('-','').Substring(0,24)}finally{$sha.Dispose()}
    $key='WMF.2.0.R4.'+$suffix
    $running=$null
    if(![Threading.Mutex]::TryOpenExisting(('Global\'+$key),[ref]$running)){return $false}
    $running.Dispose()
    $clock=[Diagnostics.Stopwatch]::StartNew()
    $pipe=[IO.Pipes.NamedPipeClientStream]::new('.',$key,[IO.Pipes.PipeDirection]::InOut,[IO.Pipes.PipeOptions]::Asynchronous,[Security.Principal.TokenImpersonationLevel]::Identification)
    try{
        $pipe.Connect(450)
        $owner=$pipe.GetAccessControl().GetOwner([Security.Principal.SecurityIdentifier])
        if($owner.Value -ne $sid.Value){throw '已有窗口所属用户不匹配。'}
        $body=@{schema_version='wmf.product.v1';type='request';product_version=$Version;request_id=$RequestId.ToString('D');command=$Entry;payload=@{}}
        $bytes=[Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $body -Compress))
        [byte[]]$frame=[BitConverter]::GetBytes([int]$bytes.Length)+$bytes
        if(!$pipe.WriteAsync($frame,0,$frame.Length).Wait([Math]::Max(1,1200-[int]$clock.ElapsedMilliseconds))){throw '发送接管请求超时。'}
        $length=[BitConverter]::ToInt32((Read-ProductFrameBytes $pipe 4 $clock),0)
        if($length -lt 1 -or $length -gt 262144){throw '已有窗口返回的回应格式不正确。'}
        $reply=[Text.Encoding]::UTF8.GetString((Read-ProductFrameBytes $pipe $length $clock))|ConvertFrom-Json
        if($reply.schema_version -cne 'wmf.product.v1' -or $reply.type -cne 'response' -or $reply.product_version -cne $Version -or $reply.request_id -cne $RequestId.ToString('D') -or $reply.status -cne 'accepted'){
            throw '接管回应与当前请求或版本不匹配。'
        }
        return $true
    }catch{throw ('入口接管未确认，请查看当前 WMF 窗口及版本。'+$_.Exception.Message)}finally{$pipe.Dispose()}
}
function Invoke-Logged([string]$File,[string]$Arguments,[int]$TimeoutSeconds,[ref]$Stdout){
    $psi=New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName=$File;$psi.Arguments=$Arguments;$psi.WorkingDirectory=$project
    $psi.UseShellExecute=$false;$psi.CreateNoWindow=$true;$psi.RedirectStandardOutput=$true;$psi.RedirectStandardError=$true
    $proc=[System.Diagnostics.Process]::Start($psi)
    if(!$proc){throw '无法创建检查/构建进程。'}
    try {
        $out=$proc.StandardOutput.ReadToEndAsync();$err=$proc.StandardError.ReadToEndAsync();$clock=[Diagnostics.Stopwatch]::StartNew()
        while(!$proc.WaitForExit(100)){
            Update-ProgressWindow
            if($script:form){$script:label.Text=$script:phase+"`r`n已等待 "+[int]$clock.Elapsed.TotalSeconds+" 秒"}
            if($TimeoutSeconds -gt 0 -and $clock.Elapsed.TotalSeconds -gt $TimeoutSeconds){try{$proc.Kill();$proc.WaitForExit()}catch{};throw [TimeoutException]::new('环境检测进程超时，未确认完成。请检查日志。')}
        }
        $proc.WaitForExit();$result=$proc.ExitCode
        $output=$out.GetAwaiter().GetResult()
        if($null -ne $Stdout){$Stdout.Value=$output}
        Add-Content -LiteralPath $script:log -Value @($output,$err.GetAwaiter().GetResult()) -Encoding UTF8
        return $result
    }finally{$proc.Dispose()}
}
try {
    $cache=Join-Path $project '.r4-product'
    $launchDir=Join-Path $cache 'launches';New-Item -ItemType Directory -Force -Path $launchDir|Out-Null
    $launchId=[Guid]::NewGuid().ToString('N');$receipt=Join-Path $launchDir ($launchId+'.json');$log=Join-Path $launchDir ($launchId+'.log')
    Set-Content -LiteralPath (Join-Path $cache 'bootstrap.log') -Value ("本次启动日志: "+$log) -Encoding UTF8
    $sourceManifest=Join-Path $project 'DEV4.source-manifest.json'
    if(!(Test-Path -LiteralPath $sourceManifest -PathType Leaf)){throw '缺少 DEV4 工程清单，请使用完整包。'}
    $productVersion='S4-R4-D-DEV4-R4-E4-D:'+(Get-FileHash -LiteralPath $sourceManifest -Algorithm SHA256).Hash
    Set-Stage '正在检查已有产品窗口…'
    if(Send-ToRunningProduct $Command ([Guid]::ParseExact($launchId,'N')) $productVersion){
        Set-Stage '已有窗口已接管入口，后续状态由产品界面反馈。'
        Write-Output 'WMF_RESULT:HANDOFF';exit 0
    }
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $form=New-Object System.Windows.Forms.Form
    $form.Text='微信素材整理 2.0 - 启动准备';$form.StartPosition='CenterScreen';$form.AutoScaleMode='Dpi';$form.ClientSize=New-Object System.Drawing.Size(480,132)
    $form.FormBorderStyle='FixedDialog';$form.ControlBox=$false;$form.ShowInTaskbar=$true
    $label=New-Object System.Windows.Forms.Label;$label.Dock='Fill';$label.Padding=New-Object System.Windows.Forms.Padding(16);$label.Text='正在启动…';$label.Font=New-Object System.Drawing.Font('Microsoft YaHei UI',11)
    $bar=New-Object System.Windows.Forms.ProgressBar;$bar.Dock='Bottom';$bar.Height=10;$bar.Style='Marquee';$bar.MarqueeAnimationSpeed=25
    $form.Controls.Add($label);$form.Controls.Add($bar);Update-ProgressWindow
    Set-Stage '正在检查启动环境及完整工程…'
    $mutex=New-Object System.Threading.Mutex($false,'Local\WMF.2.0.R4.Bootstrap')
    $deadline=[DateTime]::UtcNow.AddMinutes(10)
    try {$owned=$mutex.WaitOne(0)} catch [System.Threading.AbandonedMutexException] {$owned=$true}
    if(!$owned){Set-Stage '已有启动或构建任务，正在等待其完成…'}
    while(!$owned -and [DateTime]::UtcNow -lt $deadline){Pump-Wait 150;try{$owned=$mutex.WaitOne(0)}catch [System.Threading.AbandonedMutexException]{$owned=$true}}
    if(!$owned){throw '等待已有启动任务超时，请检查正在运行的 WMF。'}
    if(Send-ToRunningProduct $Command ([Guid]::ParseExact($launchId,'N')) $productVersion){
        Set-Stage '已有窗口已接管入口，后续状态由产品界面反馈。'
        Write-Output 'WMF_RESULT:HANDOFF';exit 0
    }
    foreach($item in @('src\product_service.py','src\closure_cli.py','src\ProductUI\WMF.Product.csproj','config\upstream.lock.json')){if(!(Test-Path -LiteralPath (Join-Path $project $item) -PathType Leaf)){throw "工程文件缺失：$item"}}
    Set-Stage '正在校验 DEV4 配套源码清单…'
    $sourceList=Get-Content -LiteralPath $sourceManifest -Raw -Encoding UTF8|ConvertFrom-Json
    if($sourceList.version -ne 'S4-R4-D-DEV4' -or !$sourceList.files){throw 'DEV4 工程清单版本不符。'}
    foreach($item in $sourceList.files){
        if($item.path -notmatch '^[a-zA-Z0-9_.-]+(/[a-zA-Z0-9_.-]+)*$' -or ($item.path.Split('/') -contains '..') -or ($item.path.Split('/') -contains '.')){throw '工程清单路径不合法。'}
        $file=Join-Path $project $item.path
        if(!(Test-Path -LiteralPath $file -PathType Leaf) -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $item.sha256){throw "工程文件不匹配：$($item.path)。请重新解压匹配完整包。"}
    }
    # Keep staging/build logs outside the owned business root. No changes to RC6 or data.
    Set-Stage '正在核验产品版本及构建缓存…'
    $files=Get-ChildItem -LiteralPath (Join-Path $project 'src\ProductUI') -File | Sort-Object Name
    $stamp=($files|ForEach-Object {(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash}) -join ''
    $sha=[System.Security.Cryptography.SHA256]::Create()
    $key=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($stamp))).Replace('-','').ToLowerInvariant();$sha.Dispose()
    $target=Join-Path $cache $key
    $exe=Join-Path $target 'WMF.Product.exe'
    $manifest=Join-Path $target 'files.json'
    function Test-Payload($folder){
        $m=Join-Path $folder 'files.json';if(!(Test-Path -LiteralPath $m)){return $false}
        $list=Get-Content -Raw -LiteralPath $m|ConvertFrom-Json
        if(!$list -or !($list|Where-Object {$_.path -eq 'WMF.Product.exe'})){return $false}
        foreach($item in $list){if($item.path -notmatch '^[a-zA-Z0-9_.-]+(/[a-zA-Z0-9_.-]+)*$' -or ($item.path.Split('/') -contains '..') -or ($item.path.Split('/') -contains '.')){return $false};$p=Join-Path $folder $item.path;if(!(Test-Path -LiteralPath $p -PathType Leaf) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -ne $item.sha256){return $false}}
        if(@(Get-ChildItem -LiteralPath $folder -File -Recurse|Where-Object {$_.FullName -ne $m}).Count -ne @($list).Count){return $false}
        return $true
    }
    Set-Stage '正在检查 Python 3.12 x64…'
    . (Join-Path $project 'src\resolve_product_python.ps1')
    $python=Resolve-ProductPython $PythonPath
    Set-Stage ('已核验 Python 3.12 x64，来源 '+$python.Source)
    $env:WMF_RESOLVED_PYTHON_EXE=$python.Path
    Set-Stage '正在检查图片元数据依赖 Pillow…'
    if((Invoke-Logged $python.Path '-B -X utf8 src\product_dependencies.py check' 20) -ne 0){
        if(!$form.Visible){$form.Show()}
        $answer=[System.Windows.Forms.MessageBox]::Show($form,'缺少 Pillow。是否从 PyPI 安装锁定版本到 WMF 私有开发依赖目录？不会修改全局 Python 或上游候选。','WMF 2.0',[System.Windows.Forms.MessageBoxButtons]::YesNo,[System.Windows.Forms.MessageBoxIcon]::Question)
        if($answer -ne [System.Windows.Forms.DialogResult]::Yes){Set-Stage '已取消依赖安装，未执行收集。';Write-Output 'WMF_RESULT:CANCELLED';$exitCode=2;throw 'WMF_CANCELLED'}
        Set-Stage '正在安装私有图片元数据依赖…'
        if((Invoke-Logged $python.Path '-B -X utf8 src\product_dependencies.py install' 600) -ne 0){throw 'Pillow 安装失败，请查看启动日志。'}
    }
    Set-Stage '正在检查已构建产品完整性…'
    if(!(Test-Payload $target)){
        if(Test-Path -LiteralPath (Join-Path $project 'candidate-manifest.json') -PathType Leaf){throw '集成候选的预编译文件缺失或校验失败。请核验配套 SHA-256，再将候选完整解压到独立测试目录。'}
        if(Test-Path -LiteralPath $target){throw "产品缓存校验失败。请退出产品后将此缓存目录改名，再重试：$target。实际运行数据未修改。"}
        Set-Stage '正在检查 .NET 10 SDK…'
        $dotnet=Get-Command dotnet.exe -ErrorAction SilentlyContinue
        if(!$dotnet){throw '缺少 .NET 10 SDK。请通过微软官网安装后再次点击：https://dotnet.microsoft.com/download/dotnet/10.0'}
        Push-Location $project
        try{
            if((Invoke-Logged $dotnet.Source '--version' 60) -ne 0){throw '未找到符合 global.json 的 .NET 10 SDK，请查看启动日志。'}
            Set-Stage '等待确认首次构建…'
            if(!$form.Visible){$form.Show()}
            $answer=[System.Windows.Forms.MessageBox]::Show($form,'当前版本首次构建：是否自动构建 R4-E4-D 开发产品并按需恢复锁定的构建依赖？可能访问 NuGet。','WMF 2.0',[System.Windows.Forms.MessageBoxButtons]::YesNo,[System.Windows.Forms.MessageBoxIcon]::Question)
            if($answer -ne [System.Windows.Forms.DialogResult]::Yes){Set-Stage '已取消构建，未执行收集。';Write-Output 'WMF_RESULT:CANCELLED';$exitCode=2;throw 'WMF_CANCELLED'}
            $stage=Join-Path $cache ('staging-'+[Guid]::NewGuid().ToString('N'))
            Set-Stage '正在自动构建产品并恢复依赖，请勿重复点击…'
            $publishArgs='publish "'+(Join-Path $project 'src\ProductUI\WMF.Product.csproj')+'" -c Release -r win-x64 --self-contained true -o "'+$stage+'"'
            $buildResult=Invoke-Logged $dotnet.Source $publishArgs 0
            if($buildResult -ne 0 -or !(Test-Path -LiteralPath (Join-Path $stage 'WMF.Product.exe'))){throw "产品自动构建失败，请查看 $log"}
            Set-Stage '正在校验构建产物…'
            # Flat .NET publish payload (subdirectories, if present, are retained).
            $list=@(Get-ChildItem -LiteralPath $stage -File -Recurse|ForEach-Object {@{path=$_.FullName.Substring($stage.Length+1).Replace('\','/');sha256=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash}})
            ConvertTo-Json -InputObject $list -Depth 4|Set-Content -LiteralPath (Join-Path $stage 'files.json') -Encoding UTF8
            if(!(Test-Payload $stage)){throw '构建产物完整性校验失败。'}
            Move-Item -LiteralPath $stage -Destination $target;$stage=$null
        }finally{Pop-Location}
    }
    Set-Stage '正在启动产品或接管已有窗口…'
    $child=Start-Process -FilePath $exe -ArgumentList @($Command,$launchId) -WorkingDirectory $project -PassThru
    $until=[DateTime]::UtcNow.AddSeconds(90)
    while(!(Test-Path -LiteralPath $receipt -PathType Leaf)){
        if($child.HasExited -and !(Test-Path -LiteralPath $receipt -PathType Leaf)){throw "产品进程提前退出（退出码 $($child.ExitCode)），未收到启动确认。"}
        if([DateTime]::UtcNow -ge $until){throw '产品窗口/命令接管确认超时。请检查现有窗口，未确认前不要重复执行收集。'}
        Pump-Wait 100
    }
    $ack=Get-Content -LiteralPath $receipt -Raw -Encoding UTF8|ConvertFrom-Json
    if($ack.id -ne $launchId -or $ack.command -ne $Command -or $ack.version -cne $productVersion){throw '启动确认与本次请求不匹配。'}
    if($ack.status -ne 'ready' -and $ack.status -ne 'accepted'){throw ('产品启动失败：'+$ack.message)}
    Set-Stage '产品窗口已显示或入口请求已接管，后续状态由产品界面反馈。'
    Write-Output 'WMF_RESULT:HANDOFF';$exitCode=0
}catch{
    if($exitCode -ne 2){
    $msg="阶段：$phase`r`n原因：$($_.Exception.Message)"
    if($log){try{Add-Content -LiteralPath $log -Value $msg -Encoding UTF8}catch{};$msg+="`r`n日志：$log"}
    [Console]::Error.WriteLine($msg)
    if(!$Quicker){if($form){[System.Windows.Forms.MessageBox]::Show($form,$msg,'WMF 2.0 - 启动失败')|Out-Null}else{try{[System.Windows.Forms.MessageBox]::Show($msg,'WMF 2.0 - 启动失败')|Out-Null}catch{}}}
    }
}finally{
    # Do not remove a staging folder while a timed-out compiler may still be using it.
    if($form){$form.Close();$form.Dispose()}
    if($owned){$mutex.ReleaseMutex()};if($mutex){$mutex.Dispose()}
}
exit $exitCode
