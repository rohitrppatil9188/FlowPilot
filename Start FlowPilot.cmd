@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "VENV_PYW=%~dp0.venv\Scripts\pythonw.exe"
set "USER_SETTINGS=%LOCALAPPDATA%\FlowPilot\settings.json"

if not exist "%VENV_PY%" (
    echo ============================================================
    echo   FlowPilot First-Time Setup ^(runs once, ~30-60 seconds^)
    echo ============================================================
    echo.
    set "PY_CMD="
    where py >nul 2>nul && (
        for /f "delims=" %%I in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_CMD=%%I"
    )
    if not defined PY_CMD (
        where python >nul 2>nul && (
            for /f "delims=" %%I in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PY_CMD=%%I"
        )
    )
    if not defined PY_CMD (
        echo Python 3.12 was not found on this PC.
        where winget >nul 2>nul
        if not errorlevel 1 (
            echo Installing Python 3.12 automatically via Windows winget...
            winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
            echo.
            echo Python 3.12 installed! Please double-click "Start FlowPilot.cmd" once more to finish setup.
            pause
            exit /b 0
        ) else (
            echo Please install Python 3.12 from https://www.python.org/downloads/
            echo Make sure to check "Add python.exe to PATH", then double-click Start FlowPilot.cmd again.
            pause
            exit /b 1
        )
    )

    set "SKIP_BROWSER="
    if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "SKIP_BROWSER=-SkipBrowser"
    if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "SKIP_BROWSER=-SkipBrowser"
    if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "SKIP_BROWSER=-SkipBrowser"
    if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "SKIP_BROWSER=-SkipBrowser"

    echo Setting up FlowPilot environment...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -Python "%PY_CMD%" %SKIP_BROWSER%
    if errorlevel 1 (
        echo.
        echo Setup encountered an issue. Please review the message above.
        pause
        exit /b 1
    )
    echo.
    echo Setup complete! Launching FlowPilot...
)

set "FLOWPILOT_VISION_ENABLED=true"
if exist "%USER_SETTINGS%" (
    if exist "%VENV_PYW%" (
        start "" "%VENV_PYW%" -m flowpilot
    ) else (
        start "" "%VENV_PY%" -m flowpilot
    )
) else (
    if exist "%VENV_PYW%" (
        start "" "%VENV_PYW%" -m flowpilot --planner none
    ) else (
        start "" "%VENV_PY%" -m flowpilot --planner none
    )
)
exit /b 0
