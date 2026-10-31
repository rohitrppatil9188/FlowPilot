@echo off
cd /d "%~dp0"
set PLAYWRIGHT_BROWSERS_PATH=%~dp0runtime\browsers
if not exist ".venv\Scripts\pythonw.exe" (
  echo Run setup.ps1 first.
  pause
  exit /b 1
)
start "FlowPilot - Jev Browser" ".venv\Scripts\pythonw.exe" -m flowpilot --browser-only
