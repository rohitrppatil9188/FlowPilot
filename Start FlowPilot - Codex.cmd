@echo off
cd /d "%~dp0"
set PLAYWRIGHT_BROWSERS_PATH=%~dp0runtime\browsers
set "FLOWPILOT_BROWSER_ONLY=false"
set "FLOWPILOT_BROWSER_MODE=native"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Run setup.ps1 first.
  pause
  exit /b 1
)
start "FlowPilot - Codex" ".venv\Scripts\pythonw.exe" -m flowpilot --planner codex --planner-bridge
