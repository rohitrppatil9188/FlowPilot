# FlowPilot

A Windows command palette that turns typed or Wispr-dictated requests into locally executed desktop actions.

FlowPilot discovers installed apps and accessible controls, uses Codex or Antigravity to plan unfamiliar tasks, and asks Jev to choose among locally bound alternatives. Python executes the selected operation and checks the result. It is an experimental desktop assistant, not a promise of universal app control.

**Release status:** local preparation of the existing 1.2.0 codebase. No public release or installer has been published by this preparation. See [release readiness](docs/RELEASE_READINESS.md).

## Features

- Open discovered apps, focus/manage windows and navigate local folders.
- Enter supplied text, operate accessible controls and perform confined file operations.
- Execute exact commands locally; route semantic tasks through the chosen planner.
- Automate an owned Playwright profile or use accessible native browser controls.
- Accept text from the existing Wispr Flow Desktop app; typing works without Wispr.
- Cancel ongoing work and stop when a dispatched effect cannot be verified.
- Optional scoped visual grounding, currently experimental and separately permissioned.

Accessibility, cloud availability and local effect readers limit which tasks complete. No benchmark or broad application compatibility guarantee is made.

## Requirements

Windows 11, a normal unelevated session, and 64-bit Python **3.12 with Tkinter** are the supported setup target. Metadata permits Python 3.11+, but other versions are not certified by local release checks. Desktop automation is not supported on Linux/macOS.

Normal model-assisted use needs internet access, **your own Jev/TypeSafe API key**, and **one** planner: Codex or Antigravity. Accounts, model access, terms and usage charges are separate from FlowPilot's source license. Wispr Desktop is optional for voice. Managed browsing needs the Playwright browser downloaded during setup.

## Install from a clone or source archive

Open PowerShell in the downloaded FlowPilot folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
Copy-Item .env.example .env
```

The execution-policy setting applies to this setup process; administrator rights are not required. Setup creates `.venv`, installs locked Python dependencies and downloads Playwright Chromium. Add `-SkipBrowser` to omit the browser download. It does **not** install or sign in to Codex, Antigravity or Wispr. If `.env` exists, edit it rather than overwriting it.

Set `TYPESAFE_API_KEY` in `.env`. Keep `FLOWPILOT_REQUIRE_APPROVAL=true`. Configure extra write roots only when needed. Never commit credentials. See [installation](docs/INSTALLATION.md) and [configuration](docs/CONFIGURATION.md).

### Codex

Install Codex using [OpenAI's guide](https://learn.chatgpt.com/docs/codex/cli), then authenticate once:

```powershell
codex login
codex login status
```

Open **Start FlowPilot - Codex.cmd**, also used by **Start FlowPilot.cmd**. Discovery uses PATH or a supported Windows desktop-app installation location; `FLOWPILOT_CODEX_EXECUTABLE` can select an installed executable. A blank model uses the user's Codex configuration and allowance.

FlowPilot starts its own background app-server and creates a fresh ephemeral task thread for each submitted desktop goal. This chat does not need to stay open. [Authentication](https://learn.chatgpt.com/docs/auth).

### Antigravity

Install the official [agy CLI](https://www.antigravity.google/docs/getting-started/), run `agy` interactively and complete sign-in. Confirm the chosen model is available with `agy models`.

Open **Start FlowPilot - Antigravity.cmd**. Discovery uses PATH, the normal local installation or `FLOWPILOT_ANTIGRAVITY_EXECUTABLE`. The bridge generates local role/hooks, starts a separate background streaming process and checks its model/conversation/gate proof before sending a task. The launcher selects Gemini Flash/low; that model must be available to this user. [Official headless authentication and streaming](https://www.antigravity.google/docs/cli/headless/).

Both providers use the new user's local login and allowance. Cloning does not transfer the author's credentials, active conversations, browser cookies or installed planner binaries. Only one planner is needed. Quit through Details before switching launchers.

## Use

**Ctrl+Alt+Space** summons the bar. Type a request and press **Enter/Run**. For voice, install/open Wispr, match its configured shortcut to `FLOWPILOT_WISPR_HOTKEY` (default `ctrl+win+space`), use Mic and finish dictation. Only an armed, source-verified Wispr paste can submit automatically. Unknown paste ownership or edited drafts require Enter/Run; a typing pause never submits.

**Ctrl+Alt+Escape** cancels. Escape/the hide button hides the bar; **Details → Quit** exits. Completed actions are not rolled back.

Example syntax, subject to installed apps and observable effects:

```text
Open Calculator
Go to Downloads
List controls
Write "Hello world"
```

Use **Start FlowPilot - Browser.cmd** for managed browsing without a desktop planner; Jev is still required. Its browser profile is separate and website login is manual. Rich native web-page automation depends on accessibility.

## Safety and privacy

The example configuration enables action review. The internal compatibility fallback remains approvals off, so **create the configuration file** and keep its explicit true setting. Disabling review permits real sends, file changes or clicks without those prompts; validation/cancellation still apply.

Writes are confined to user/known folders and configured extra roots. Navigation is broader. No overwrite, arbitrary model-generated shell commands, elevated/UAC/password-target automation or authentication bypass is provided. Recycle Bin deletion still changes data.

The public goal, app names and scoped UI labels go to configured cloud services. Known quoted literals use local references, but this is not general sensitive-data detection: avoid credentials in commands and do not assume visible labels are private. Optional image export needs a separate scoped grant. Review local logs/screenshots before sharing. See [SECURITY.md](SECURITY.md).

Known limits include incomplete accessibility, uncertain effects, external CLI changes, GUI/CLI browser-route differences and unverified real microphone/fresh-user model acceptance. No verified Windows installer is supplied.

## Development

```powershell
.\.venv\Scripts\python.exe scripts/check_core.py
.\.venv\Scripts\python.exe -m ruff check src tests scripts
```

The unattended core uses owned fixtures without paid APIs or target-app input. GUI/browser/integration checks are separate: [development](docs/DEVELOPMENT.md), [architecture](docs/ARCHITECTURE.md), [troubleshooting](docs/TROUBLESHOOTING.md).

Read [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Report vulnerabilities privately through [SECURITY.md](SECURITY.md).

## License

Original FlowPilot source/documentation are offered under **MIT OR Apache-2.0**, at the recipient's choice: [MIT](LICENSE-MIT), [Apache](LICENSE-APACHE), [scope](LICENSE). Dependencies/external products retain their own terms: [third-party notices](THIRD_PARTY_NOTICES.md). The license does not include model accounts, subscriptions or product trademarks.
