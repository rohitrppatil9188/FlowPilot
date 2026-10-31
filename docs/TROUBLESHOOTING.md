# Troubleshooting

| Symptom | Check and recovery |
|---|---|
| Launcher says run setup | Use Python 3.12 x64 with Tkinter; run setup in the source folder and inspect its first failure. |
| Download times out | Check PyPI/Playwright connectivity and retry that step. Native-only setup can use `-SkipBrowser`. |
| No Jev key | Configure a private `.env`; environment wins. Do not post the key. `--live-jev` explicitly calls the service. |
| Codex missing | Install Codex, verify it in a terminal or set `FLOWPILOT_CODEX_EXECUTABLE`. App-bundle discovery depends on layout. |
| Codex needs login | Run `codex login`, finish browser sign-in and check `codex login status`. Model allowance is separate. |
| agy missing | Install the official CLI or set `FLOWPILOT_ANTIGRAVITY_EXECUTABLE`. An editor installation is insufficient proof. |
| agy handshake/login/model error | Authenticate interactively; check `agy models` and launcher selection. CLI changes can need adapter repair. No silent provider fallback occurs. |
| Browser cannot start | Install Chromium/use the template channel, or install Chrome for `chrome`. Preserve personal profiles. |
| Provider did not switch | Quit via Details before using another launcher; the running instance refuses takeover of tasks/drafts. |
| No voice text | Open Wispr, match its hotkey and finish dictation. Try Enter/Run. A hotkey dispatch is not recording proof. |
| Action is unverified | Inspect real state before repeating: a send/delete/click may already have happened. Describe only remaining work in a new goal. |
| Control unavailable | Reobserve the correct window. Some apps expose incomplete accessibility; experimental vision is not a universal fix. |
| File operation refused | Use an allowed folder. Whole roots, protected folders, UNC paths, overwrite and junction escapes are blocked. Navigation grants no write authority. |
| GUI/terminal browsing differs | CLI interception can use managed DOM while desktop launchers prefer native browsing. See configuration/architecture. |

For ordinary bugs include app/Python/Windows versions, selected provider/CLI version, sanitized steps, expected/actual results and an owned fixture if possible. Review screenshots/logs for private labels and content before sharing. Follow [SECURITY.md](../SECURITY.md) for vulnerabilities.
