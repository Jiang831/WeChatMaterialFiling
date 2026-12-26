@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "LOG=%~dp0WMF_S4_Build.log"
set "PROJ=%~dp0src\ProductUI\WMF.Product.csproj"
set "SOURCE=%~dp0src\ProductUI\Program.cs"
> "%LOG%" echo WMF S4-R4-D-DEV4 NET10 build
>> "%LOG%" echo Project: "%PROJ%"
>> "%LOG%" echo Entry source: "%SOURCE%"
if not exist "%PROJ%" (
  >> "%LOG%" echo ERROR: WMF_PROJECT_MISSING
  goto fail
)
if not exist "%SOURCE%" (
  >> "%LOG%" echo ERROR: WMF_ENTRY_SOURCE_MISSING
  goto fail
)
for %%F in ("%SOURCE%") do >> "%LOG%" echo Entry source bytes: %%~zF
for %%F in ("%SOURCE%") do if %%~zF EQU 0 (
  >> "%LOG%" echo ERROR: WMF_ENTRY_SOURCE_EMPTY
  goto fail
)
if not exist "%~dp0src\product_bridge.py" (
  >> "%LOG%" echo ERROR: WMF_BRIDGE_MISSING_RESTORE_FULL_PACKAGE
  goto fail
)
if not exist "%~dp0src\closure_cli.py" (
  >> "%LOG%" echo ERROR: WMF_COLLECTION_ENTRY_MISSING
  goto fail
)
if not exist "%~dp0config\upstream.lock.json" (
  >> "%LOG%" echo ERROR: WMF_LOCK_MISSING
  goto fail
)
where dotnet >> "%LOG%" 2>&1
if errorlevel 1 goto fail
dotnet --version >> "%LOG%" 2>&1
if errorlevel 1 goto fail
>> "%LOG%" echo ==== Evaluated compiler source items ====
dotnet msbuild "%PROJ%" -nologo -p:Configuration=Release -getProperty:TargetFramework,StartupObject -getItem:Compile >> "%LOG%" 2>&1
if errorlevel 1 goto fail
>> "%LOG%" echo ==== Full rebuild ====
dotnet build "%PROJ%" -c Release --no-incremental >> "%LOG%" 2>&1
if errorlevel 1 goto fail
if not exist "%~dp0src\ProductUI\bin\Release\net10.0-windows\WMF.Product.exe" (
  >> "%LOG%" echo ERROR: WMF_PRODUCT_EXE_MISSING
  goto fail
)
type "%LOG%"
echo Build complete. Run OpenProductS4.cmd.
pause
exit /b 0
:fail
type "%LOG%"
echo Build failed. Existing runtime not changed.
echo Please provide WMF_S4_Build.log.
pause
exit /b 1
