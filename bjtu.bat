@echo off
setlocal
where py.exe >nul 2>&1
if errorlevel 1 (
    python.exe -I -X utf8 -B "%~dp0bjtu.py" %*
) else (
    py.exe -3 -I -X utf8 -B "%~dp0bjtu.py" %*
)
if errorlevel 1 pause
