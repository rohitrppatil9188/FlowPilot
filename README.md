# FlowPilot

**Control your Windows 11 laptop by typing or speaking naturally — no scripts, no rigid syntax, no cloud spyware.**

Press **`Ctrl + Alt + Space`**, type or dictate what you want (*"reduce the brightness"*, *"open test 3"*, *"go to kimi 3.1 pro benchmarks site"*, *"copy folder notes from Desktop to Documents"*), and FlowPilot verifies every action on your real screen.

---

## Start in 30 Seconds (Zero Terminal Commands)

### Option 1: Windows Installer (Easiest — No Python Needed)
1. Open the **Releases** page on GitHub and download **`FlowPilot-Setup.exe`**.
2. Run the installer and open **FlowPilot** from your Start Menu or Desktop.
3. Follow the **3-step Welcome Wizard** inside the app — paste your Jev / TypeSafe API key, click **Test Connection**, and you're ready!

### Option 2: From This GitHub Repo (1 Double-Click)
1. Click **Code → Download ZIP** (or `git clone`) and extract the folder.
2. Double-click **`Start FlowPilot.cmd`**.
   - On the very first run, it automatically sets up Python & dependencies (~30–60s once).
   - Every time after that, FlowPilot opens directly in **~2 seconds**.
3. Complete the **3-step Welcome Wizard** inside the app — **no manual `.env` editing required**.

> **Always visible:** FlowPilot opens directly on screen and lives in your **Windows System Tray** (bottom-right taskbar). Left-click the tray icon (or press **`Ctrl + Alt + Space`**) anytime to summon the bar, or right-click for **Settings & API Key** and **Quit**.

---

## What You Can Ask FlowPilot To Do

Everyday natural commands work right out of the box — **no Planner LLM required**:

| Category | Natural Examples |
| :--- | :--- |
| **Laptop Controls** | `reduce the brightness` · `dim the screen` · `set brightness to 60` · `reduce the sound` · `volume up` · `mute` |
| **Wi-Fi, Bluetooth & Data** | `open wifi` · `turn off wifi` · `open bluetooth` · `turn on bluetooth` · `open mobile data` · `open airplane mode` |
| **Apps & Windows** | `open Notepad` · `fit browser to screen` · `maximize Chrome` · `go back to Notepad` · `close it` |
| **Folders & Copying** | `open D drive and open test 3` · `go inside test 3` · `copy folder test 3 from Desktop to Documents` · `create a new folder "demo" in D drive` |
| **Browser (No `.com` Needed)** | `open YouTube` · `go to kimi 3.1 pro benchmarks site` · `search youtube for lofi beats` · `open a new tab` · `close this tab` · `scroll down and scroll up` · `refresh the page` |
| **Inside Desktop Apps** | `Change the model to GPT 5.4` · `Search for Bluetooth` · `Write "Hello world"` |

*Local Windows commands (brightness, sound, apps, folders, copying, window sizing) even work with **zero API key**.*

---

## How It Works (Simple & Safe)

- **Fast Local Lane:** Everyday Windows commands (`brightness`, `sound`, `open app/folder`, `copy folder`, `maximize`) run directly via built-in Windows APIs in milliseconds — no AI needed.
- **Browser Lane:** Controls your installed Chrome or Microsoft Edge via Playwright (live DOM scanning, tabs, scrolling, non-`.com` web lookup).
- **Smart App Lane (Jev + Vision):** Uses **Microsoft UI Automation (UIA)** and built-in **Microsoft Windows OCR** (or optional Tesseract OCR) to read buttons on screen, builds a numbered menu of safe options, and asks **Jev** to pick **one ID**. Jev can never invent shell commands or click arbitrary coordinates.
- **Optional Planners:** Advanced users who already have **Codex** or **Antigravity** CLI logins can switch to them anytime inside **Settings** (or via `Start FlowPilot - Codex.cmd` / `Start FlowPilot - Antigravity.cmd`).

---

## Privacy & Security Guarantee

- **Your API key stays 100% on your laptop:** When you enter your key in the Welcome Wizard or Settings, FlowPilot encrypts it locally with **Windows DPAPI** in `%LOCALAPPDATA%\FlowPilot\secrets.dpapi` (bound to your Windows user login). It is **never** written inside the project folder, never printed in logs, and never sent anywhere except directly to the official API endpoint you call.
- **Zero telemetry, zero middleman server:** FlowPilot has no analytics and no author backend.
- **Quoted text stays local:** Text inside quotes (like `Write "private note"`) is replaced with `[quoted text 1]` before leaving your PC and injected locally.
- **Strict safety boundaries:** Password fields, UAC/admin prompts, `C:\Windows`, `Program Files`, drive roots, symlinks, and accidental folder overwrites are strictly blocked. Press **`Ctrl + Alt + Escape`** anytime to cancel immediately.

See [SECURITY.md](SECURITY.md) to report vulnerabilities privately.

---

## Requirements

- **Windows 10 or 11** (64-bit, normal non-admin session)
- **Google Chrome** or **Microsoft Edge** (Edge is already built into Windows!)
- *(Optional)* Your own **Jev / TypeSafe API key** for smart UI & browser selection (local Windows commands work even without a key)
- *(Optional)* **Wispr Flow Desktop** for voice dictation (`Ctrl + Win + Space` by default)

---

## For Developers

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
.\.venv\Scripts\python.exe scripts/check_core.py
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

Docs: [Architecture](docs/ARCHITECTURE.md) · [Installation](docs/INSTALLATION.md) · [Configuration](docs/CONFIGURATION.md) · [Development](docs/DEVELOPMENT.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Release Readiness](docs/RELEASE_READINESS.md)

Contributions welcome — please read [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

---

## License

FlowPilot is open-source software licensed under the **Apache License 2.0** (dual-licensed under **`MIT OR Apache-2.0`** at your choice):

- [Apache License 2.0](LICENSE-APACHE)
- [MIT License](LICENSE-MIT)
- [License Scope](LICENSE) · [Third-Party Notices](THIRD_PARTY_NOTICES.md)
