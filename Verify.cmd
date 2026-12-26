@echo off
setlocal
cd /d "%~dp0"
py -3.12 -m unittest discover -s tests -v
set "rc=%errorlevel%"
pause
exit /b %rc%
