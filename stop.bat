@echo off
REM Stop the LKM stack.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop.ps1" %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo [lkm] stop exited with code %CODE%.
  pause
)
exit /b %CODE%
