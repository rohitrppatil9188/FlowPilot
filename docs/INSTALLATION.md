# Installation and first run

Use Windows 11 x64, Python 3.12 with Tkinter, and a normal user account. Metadata permits Python 3.11+, but other runtimes/OSs are not certified. Download the approved source archive or clone the eventual owner-approved repository URL, then open PowerShell in the source folder.

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

Setup creates `.venv`, installs `requirements.lock`, installs this app without re-resolving dependencies, and downloads Chromium to `runtime/browsers`. Add `-SkipBrowser` for native-only work or `-Python` with an installed Python executable path. It does not install/sign in to Codex, agy or Wispr. Run setup only from trusted source.

Equivalent commands:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -e '.[dev]' --no-deps
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'runtime\browsers'
.\.venv\Scripts\python.exe -m playwright install chromium
```

Copy `.env.example` to `.env` only if `.env` does not exist. Configure your own `TYPESAFE_API_KEY` and keep action review enabled. Initially test file writes in disposable owned folders. [Configuration](CONFIGURATION.md).

## Codex

Install Codex using [official instructions](https://learn.chatgpt.com/docs/codex/cli), then run:

```powershell
codex login
codex login status
```

The user needs access/allowance for their selected model. FlowPilot uses the CLI's authentication/configuration; no author account/session is shared. API-key-backed Codex is a separate user billing choice.

Open **Start FlowPilot - Codex.cmd**. FlowPilot starts/prewarms a separate background app-server. Each command starts an ephemeral task thread with registered FlowPilot tools. If discovery fails, set `FLOWPILOT_CODEX_EXECUTABLE` to the installed executable. No existing chat needs to remain open.

## Antigravity

Install the official agy CLI using [Google's setup guide](https://www.antigravity.google/docs/getting-started/). Run `agy` interactively and finish sign-in. Use `agy models` to inspect model names. Installing an IDE alone does not establish that the CLI is installed/authenticated.

Open **Start FlowPilot - Antigravity.cmd**. Discovery uses PATH, the normal agy installation or `FLOWPILOT_ANTIGRAVITY_EXECUTABLE`. FlowPilot generates scoped role/hooks under its runtime workspace, starts a separate streaming process and validates the model/conversation/gate proof before a task. Login errors, unavailable models and account limits stop connection. The launcher selects `gemini-3.8-flash`/low; change that selection if unavailable, using a model the adapter supports. A catalog entry does not prove account entitlement.

The [official headless protocol](https://www.antigravity.google/docs/cli/headless/) uses cached credentials; background startup cannot complete interactive sign-in. The process can remain warm, but every goal gets a new local task identity and fresh executable references.

## First-use checks

```powershell
.\.venv\Scripts\python.exe -m flowpilot --diagnose
.\.venv\Scripts\python.exe -m flowpilot --plan 'Open Calculator'
```

Diagnostics do not call models or operate the desktop; they do not certify login/model access. `--plan` parses only. `--live-jev` explicitly makes an authenticated connectivity request and may consume allowance. A connection receipt does not establish a complete desktop workflow.

Start the selected launcher, type `List apps`, and press Enter/Run. Try a harmless installed app and independently inspect its result. Voice is optional: open Wispr, match its hotkey, speak and finish dictation. A hotkey dispatch or simulated paste is not real microphone acceptance.

Quit through **Details → Quit** before switching providers. Source launchers require setup's `.venv`. With a wheel install, use `python -m flowpilot --planner codex` or `--planner antigravity` and an explicit private `FLOWPILOT_ENV_FILE`. Wheel runtime uses per-user application data, not site-packages. No verified desktop installer is supplied.
