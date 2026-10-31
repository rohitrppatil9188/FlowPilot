@echo off
cd /d "%~dp0"
set PLAYWRIGHT_BROWSERS_PATH=%~dp0runtime\browsers
set "FLOWPILOT_ANTIGRAVITY_MODEL=gemini-3.8-flash"
set "FLOWPILOT_ANTIGRAVITY_EFFORT=low"
set "FLOWPILOT_BROWSER_ONLY=false"
set "FLOWPILOT_BROWSER_MODE=native"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Run setup.ps1 first.
  pause
  exit /b 1
)
start "FlowPilot - Antigravity" ".venv\Scripts\pythonw.exe" -m flowpilot --planner antigravity --planner-bridge
