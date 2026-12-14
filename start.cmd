@echo off
setlocal
"%~dp0scripts\python312\python.exe" -B -X utf8 -u "%~dp0scripts\chrono_workbench.py" %*
set "workbench_exit=%errorlevel%"
if not "%workbench_exit%"=="0" if "%~1"=="" pause
exit /b %workbench_exit%
