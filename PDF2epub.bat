@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "py313=%LocalAppData%\Programs\Python\Python313"
if exist "%py313%\pythonw.exe" goto configured_window
if exist "%py313%\python.exe" goto configured_console
where /q pythonw
if errorlevel 1 goto console
call pythonw -m pdf2epub --gui
goto finish
:configured_window
"%py313%\pythonw.exe" -m pdf2epub --gui
goto finish
:configured_console
"%py313%\python.exe" -m pdf2epub --gui
goto finish
:console
call python -m pdf2epub --gui
:finish
set "result=%errorlevel%"
popd
exit /b %result%
