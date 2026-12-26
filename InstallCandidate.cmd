@echo off
setlocal
cd /d "%~dp0"
py -3.12 "%~dp0src\runtime_manager.py" status
if errorlevel 1 goto fail
rem Python validates input without passing it through cmd expansion.
py -3.12 "%~dp0src\install_interactive.py"
set "rc=%errorlevel%"
pause
exit /b %rc%
:fail
pause
exit /b 1
