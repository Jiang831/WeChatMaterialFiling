@echo off
setlocal
cd /d "%~dp0"
py -3.12 "%~dp0src\runtime_manager.py" status
set "rc=%errorlevel%"
pause
exit /b %rc%
