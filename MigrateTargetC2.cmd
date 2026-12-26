@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
py -3.12 "%~dp0src\migrate_target_cli.py"
set "rc=%errorlevel%"
pause
exit /b %rc%
