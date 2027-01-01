@echo off
REM One-click start for the LKM stack: bot + auth + service + desktop.
REM Keep this window open while the stack runs; close it or run stop.bat to stop.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo [lkm] start exited with code %CODE%.
  pause
)
exit /b %CODE%
