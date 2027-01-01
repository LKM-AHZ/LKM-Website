@echo off
REM Register the LKM stack to start automatically at Windows logon.
REM Pass -NoDesktop to omit the Flutter client from the autostart task.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -InstallAutostart %*
echo.
pause
