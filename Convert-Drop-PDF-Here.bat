@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
rem Explorer supplies file paths to the open drop window. Never read batch arguments.
echo Drag one or more PDFs into the drop window. Close it to cancel.
set "py313=%LocalAppData%\Programs\Python\Python313\python.exe"
if exist "%py313%" goto configured
call python -m pdf2epub --drop-window
goto finish
:configured
"%py313%" -m pdf2epub --drop-window
:finish
set "result=%errorlevel%"
popd
pause
exit /b %result%
