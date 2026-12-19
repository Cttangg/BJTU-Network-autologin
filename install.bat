@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\install.ps1"
set "rc=%ERRORLEVEL%"
pause
exit /b %rc%
