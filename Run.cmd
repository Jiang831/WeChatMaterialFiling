@echo off
setlocal
cd /d "%~dp0"
py -3.12 "%~dp0src\foundation.py" environment
if errorlevel 1 goto fail
py -3.12 "%~dp0src\foundation.py" init
if errorlevel 1 goto fail
py -3.12 "%~dp0src\foundation.py" status
if errorlevel 1 goto fail
echo.
echo Foundation initialized. Collection is intentionally disabled in S2R03-S3R02.
pause
exit /b 0
:fail
echo Foundation initialization failed. No legacy project is adopted.
pause
exit /b 1
