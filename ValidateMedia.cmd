@echo off
setlocal
cd /d "%~dp0"
py -3.12 "%~dp0src\live_validation.py"
set "rc=%errorlevel%"
pause
exit /b %rc%
