@echo off
"C:\Python314\python.exe" "%~dp0autologin.pyw" 1>>"%~dp0worker-console.log" 2>&1
exit /b %errorlevel%
