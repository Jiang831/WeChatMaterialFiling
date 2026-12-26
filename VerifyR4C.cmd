@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src"
set "LOG=%~dp0WMF_R4C_Windows_Verify.log"
> "%LOG%" echo WMF S4-R4-C verification (no WeChat collection)
py -3.12 -c "import sys,struct;assert sys.version_info[:2]==(3,12) and struct.calcsize('P')==8" >> "%LOG%" 2>&1
if errorlevel 1 goto fail
py -3.12 -m unittest discover -s tests -v >> "%LOG%" 2>&1
if errorlevel 1 goto fail
dotnet build src\ProductUI\WMF.Product.csproj -c Release >> "%LOG%" 2>&1
if errorlevel 1 goto fail
echo Automated checks passed; real Quicker and WeChat remain NOT_RUN. >> "%LOG%"
echo PASS. See "%LOG%"
pause
exit /b 0
:fail
echo FAIL. See "%LOG%"
pause
exit /b 1
