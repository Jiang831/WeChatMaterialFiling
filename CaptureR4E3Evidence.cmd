@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
echo Stop all WMF operations before capturing evidence.
echo B = before historical archive initialization; A = after initialization only.
echo Do not collect, edit rules or move files between these snapshots.
choice /C BA /N /M "B=before, A=after: "
if errorlevel 3 exit /b 1
if not errorlevel 1 exit /b 1
if errorlevel 2 (set "STAGE=after") else (set "STAGE=before")
py -3.12 src\r4e3_evidence.py --root "C:\Jzh.software\WMF-2.0" --evidence-dir "%~dp0.r4-product\e3-evidence" --stage %STAGE%
set "RC=%errorlevel%"
echo Evidence directory: "%~dp0.r4-product\e3-evidence"
echo Exit code: %RC% (0=captured/legacy rows unchanged, 2=review required, other=failed)
pause
exit /b %RC%
