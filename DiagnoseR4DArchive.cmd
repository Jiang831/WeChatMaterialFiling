@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
py -3.12 src\archive_inventory.py --root "C:\Jzh.software\WMF-2.0" > "%~dp0WMF_R4D_Archive_Inventory.json" 2>&1
if errorlevel 1 (echo Diagnostic failed; see report.) else (echo Read-only diagnostic complete.)
echo "%~dp0WMF_R4D_Archive_Inventory.json"
pause
