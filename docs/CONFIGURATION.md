# Configuration

Copy `.env.example` to `.env` in the source folder and edit that private copy. Process environment values take precedence. Restart to apply changes. Never paste keys in bug reports.

Source installations retain legacy parent-folder `.env` fallback after their own file. Set `FLOWPILOT_ENV_FILE` to an explicit trusted file to avoid it. Wheels do not search a virtual environment's parent. `FLOWPILOT_RUNTIME` can select a private runtime directory; otherwise the default is source-local or per-user for wheels.

| Setting | Meaning |
|---|---|
| `TYPESAFE_API_KEY` / `JEV_API_KEY` | User's Jev credential; fixed TypeSafe endpoint. |
| `JEV_MODEL` | Pinned default `jev-1.14.0`; availability is external. |
| `FLOWPILOT_SELECTOR` | `jev`, or offline `deterministic`, which refuses ambiguous choices. |
| `FLOWPILOT_CONFIDENCE` | Minimum confidence, default .65, within 0–1. |
| `FLOWPILOT_REQUIRE_APPROVAL` | Template `true`; compatibility fallback without template `false`. Review never replaces validation. |
| `FLOWPILOT_FILE_ROOTS` | Semicolon-separated extra write roots. Blank adds none beyond user/known folders. |
| `FLOWPILOT_PROJECT` | Optional explicit named project; no machine-specific default. |
| `FLOWPILOT_PLANNER_PROVIDER` | `codex`, `antigravity`, `none`, or legacy `tokenharbor`; normal Jev startup defaults to Codex. |
| `FLOWPILOT_CODEX_EXECUTABLE` | Optional installed executable; otherwise PATH/supported Windows app layout. |
| `FLOWPILOT_CODEX_MODEL` | Blank uses the user's Codex configuration. |
| `FLOWPILOT_CODEX_EFFORT` / `FLOWPILOT_CODEX_TIMEOUT` | Low effort and 60-second transport defaults; native task budgets are separate. |
| `FLOWPILOT_ANTIGRAVITY_EXECUTABLE` | Optional installed agy executable. |
| `FLOWPILOT_ANTIGRAVITY_MODEL` / `FLOWPILOT_ANTIGRAVITY_EFFORT` | Template/launcher Flash/low; legacy internal defaults High/High. Launcher variables override `.env`. |
| `FLOWPILOT_ANTIGRAVITY_TIMEOUT` | Default 60-second per-turn timeout, bounded locally. |
| `FLOWPILOT_BROWSER_CHANNEL` | Template `chromium` uses downloaded Chromium; `chrome` requires installed Chrome. Compatibility fallback is Chrome. |
| `FLOWPILOT_BROWSER_MODE` | `auto`, `native`, `managed`; desktop launchers set native. Routing is not a security mode. |
| `FLOWPILOT_BROWSER_ONLY` | Bypasses desktop planners; Jev remains in use. |
| `FLOWPILOT_WISPR_HOTKEY` | Match Wispr's shortcut, default `ctrl+win+space`. |
| `FLOWPILOT_DICTATE_SUBMIT` | Permit only armed/source-verified final Wispr paste submission. |
| `FLOWPILOT_VISION_ENABLED` | Experimental path, default false; separate capture/export grant still required. |
| `FLOWPILOT_WORKFLOW_TRACE` | Local trace, default false. Review before sharing. |
| `TESSERACT_CMD` | Optional separately installed OCR executable. |

Use trusted planner executables: they have their user's process/credential access. Protocol tool restrictions do not sandbox a malicious executable. Public goals and scoped metadata leave the machine for configured cloud inference; known-literal redaction is not general personal-data detection.

Legacy TokenHarbor needs an explicit provider and its own `TOKENHARBOR_API_KEY`; it does not reuse the Jev key. No current free-model availability is promised.
