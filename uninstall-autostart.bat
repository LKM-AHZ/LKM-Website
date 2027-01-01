@echo off
REM Remove the LKM logon autostart task (does not stop a running stack).
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -UninstallAutostart
echo.
pause
