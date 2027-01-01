@echo off
REM Show LKM stack status.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0status.ps1" %*
echo.
pause
