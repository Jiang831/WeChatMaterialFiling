@echo off
rem S4-R4-D-DEV4 package compatibility; records R4-E4-D Windows verification.
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "WMF_VERIFY_MODE="
if /I not "%~1"=="--candidate" goto select_python
set "WMF_VERIFY_MODE=--candidate"
shift
:select_python
if not "%~1"=="" goto explicit
python.exe -I -B -c "import struct,sys;sys.exit(not (sys.version_info[:2]==(3,12) and struct.calcsize(chr(80))==8))" >nul 2>&1
if errorlevel 1 goto launcher
python.exe -I -B -X utf8 src\verify_r4e4.py %WMF_VERIFY_MODE%
exit /b %errorlevel%
:launcher
py.exe -3.12 -I -B -c "import struct,sys;sys.exit(not (sys.version_info[:2]==(3,12) and struct.calcsize(chr(80))==8))" >nul 2>&1
if errorlevel 1 goto missing
py.exe -3.12 -I -B -X utf8 src\verify_r4e4.py %WMF_VERIFY_MODE%
exit /b %errorlevel%
:explicit
"%~f1" -I -B -X utf8 src\verify_r4e4.py %WMF_VERIFY_MODE%
exit /b %errorlevel%
:missing
echo Verification blocked. Provide the full path to a working Python 3.12 x64 executable as the first argument.
exit /b 2
