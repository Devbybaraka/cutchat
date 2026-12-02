@echo off
rem CutChat: one command to run the API, the render worker and the web UI.
rem The logic lives in start-local.ps1 so there is only one copy of it.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-local.ps1" %*
if errorlevel 1 (
  echo.
  pause
)
endlocal
