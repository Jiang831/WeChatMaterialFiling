@echo off
setlocal
rem The package records source and artifact SHA-256. Do not embed the enclosing
rem checkout revision in WMF.Product, including when building an unpacked ZIP.
set "EnableSourceControlManagerQueries=false"
set "IncludeSourceRevisionInInformationalVersion=false"
pushd "%~dp0.." || exit /b 2
py -3.12 -I -B -X utf8 src/verify_r4e4.py --candidate
set "result=%errorlevel%"
popd
exit /b %result%
