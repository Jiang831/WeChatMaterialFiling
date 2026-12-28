@echo off
setlocal
cd /d "%~dp0"
set "WMF_BOOTSTRAP=%~dp0StartProductR4.ps1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -STA -Command "$ErrorActionPreference='Stop'; if ((Get-FileHash -LiteralPath $env:WMF_BOOTSTRAP -Algorithm SHA256).Hash -ne '89286B194CD71B880050B9722604F48E53A91AECD777A8C2D6542612FF108F9E') { throw 'WMF R4-D-DEV4 bootstrap hash mismatch; apply matching package.' }; if ((Get-FileHash -LiteralPath (Join-Path (Split-Path $env:WMF_BOOTSTRAP) 'DEV4.source-manifest.json') -Algorithm SHA256).Hash -ne 'FB3AA2095DAADD1BFAC548FFE5DAA93BDFB6DEC46999CE3F44ED9DF396A75605') { throw 'WMF DEV4 source manifest mismatch' }; & $env:WMF_BOOTSTRAP -Command home; exit $LASTEXITCODE"
set "RC=%errorlevel%"
if not "%RC%"=="0" if not "%RC%"=="2" pause
exit /b %RC%
