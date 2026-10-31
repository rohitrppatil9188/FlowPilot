param([string]$Python = 'python', [switch]$SkipBrowser)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force 'runtime\tmp' | Out-Null
$env:TEMP = Join-Path $PSScriptRoot 'runtime\tmp'
$env:TMP = $env:TEMP
& $Python -m venv .venv
if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed. Use a working Python 3.11–3.14 installation.' }
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.lock
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
& '.\.venv\Scripts\python.exe' -m pip install -e '.[dev]' --no-deps
if ($LASTEXITCODE -ne 0) { throw 'Application installation failed.' }
if (-not $SkipBrowser) {
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PSScriptRoot 'runtime\browsers'
    & '.\.venv\Scripts\python.exe' -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw 'Browser installation failed. Native controls still work; retry browser install.' }
}
& '.\.venv\Scripts\python.exe' -m flowpilot --diagnose
if ($LASTEXITCODE -ne 0) { throw 'FlowPilot diagnostics failed. Setup is not complete; inspect the error above.' }
Write-Host 'Python setup complete. Create/edit a private .env from .env.example, add your Jev key, and install/sign in to your chosen planner. See docs/INSTALLATION.md.'
