# This file is loaded only after the bootstrap has checked the source manifest.
function Resolve-ProductPython([string]$RequestedPath) {
    $probe = '-I -B -X utf8 -c "import os,platform,struct,sys;ok=platform.python_implementation()==''CPython'' and sys.version_info[:2]==(3,12) and struct.calcsize(''P'')==8 and platform.machine().lower() in (''amd64'',''x86_64'');print(os.path.abspath(sys.executable));sys.exit(0 if ok else 42)"'
    $candidates = [Collections.Generic.List[object]]::new()
    if ($RequestedPath) { $candidates.Add(@{ Path = $RequestedPath; Source = 'REQUESTED' }) }
    if ($env:WMF_PYTHON_EXE) { $candidates.Add(@{ Path = $env:WMF_PYTHON_EXE; Source = 'CONFIGURED' }) }
    foreach ($registry in @('HKCU:\Software\Python\PythonCore\3.12\InstallPath', 'HKLM:\Software\Python\PythonCore\3.12\InstallPath')) {
        $entry = Get-Item -LiteralPath $registry -ErrorAction SilentlyContinue
        if (!$entry) { continue }
        $path = $entry.GetValue('ExecutablePath')
        $installPath = $entry.GetValue('')
        if (!$path -and $installPath) { $path = Join-Path $installPath 'python.exe' }
        if ($path) { $candidates.Add(@{ Path = $path; Source = 'REGISTRY' }) }
    }
    foreach ($application in @(Get-Command python.exe -CommandType Application -All -ErrorAction SilentlyContinue)) {
        if ($application.Source -notmatch '\\Microsoft\\WindowsApps\\') {
            $candidates.Add(@{ Path = $application.Source; Source = 'PATH' })
        }
    }
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($launcher) { $candidates.Add(@{ Path = $launcher.Source; Source = 'PY_LAUNCHER' }) }

    $seen = @{}
    $failures = [Collections.Generic.List[string]]::new()
    foreach ($candidate in $candidates) {
        $path = [string]$candidate.Path
        $source = $candidate.Source
        if ($seen.ContainsKey($path)) { continue }
        $seen[$path] = $true
        $reason = 'PATH_NOT_ABSOLUTE'
        if ($path -match '^[a-zA-Z]:[\\/]' -and [IO.Path]::GetExtension($path) -ieq '.exe') {
            try {
                $file = Get-Item -LiteralPath $path -ErrorAction Stop
                if ($file.PSIsContainer) { throw [IO.FileNotFoundException]::new() }
                $arguments = $probe
                if ($source -eq 'PY_LAUNCHER') { $arguments = '-3.12 ' + $arguments }
                $stdout = ''
                $code = Invoke-Logged $file.FullName $arguments 4 ([ref]$stdout)
                $actual = $stdout.Trim()
                if ($code -eq 42) { $reason = 'VERSION_OR_ARCHITECTURE_MISMATCH' }
                elseif ($code -ne 0) { $reason = "EXECUTION_FAILED_$code" }
                elseif ($actual -notmatch '^[a-zA-Z]:[\\/]' -or !([IO.File]::Exists($actual))) { $reason = 'REPORTED_PATH_INVALID' }
                elseif ($source -eq 'PY_LAUNCHER') {
                    $reported = ''
                    if ((Invoke-Logged $actual $probe 4 ([ref]$reported)) -eq 0 -and $reported.Trim() -ieq $actual) {
                        return @{ Path = $actual; Source = $source }
                    }
                    $reason = 'FIXED_PATH_RECHECK_FAILED'
                }
                elseif ($actual -ieq $file.FullName) { return @{ Path = $actual; Source = $source } }
                else { $reason = 'REPORTED_PATH_MISMATCH' }
            } catch [System.UnauthorizedAccessException] { $reason = 'ACCESS_DENIED' }
              catch [System.Management.Automation.ItemNotFoundException] { $reason = 'PATH_NOT_FOUND' }
              catch [IO.FileNotFoundException] { $reason = 'PATH_NOT_FOUND' }
              catch [TimeoutException] { $reason = 'PROBE_TIMEOUT' }
              catch {
                  $cause = $_.Exception.GetBaseException()
                  $reason = if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 5) { 'ACCESS_DENIED' } else { 'EXECUTION_FAILED' }
              }
        }
        $failures.Add("${source}:$reason")
        Add-Content -LiteralPath $script:log -Value "PYTHON_PROBE ${source}:$reason ($path)" -Encoding UTF8
    }
    if (!$failures.Count) { $failures.Add('NO_LOCAL_CANDIDATE') }
    throw ('未确认可运行的 Python 3.12 x64。可在环境管理中核对解释器路径，或将已知绝对路径配置为 WMF_PYTHON_EXE。检测结果：' + ($failures -join '，'))
}
