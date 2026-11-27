# Changelog

## Unreleased — open-source preparation

Existing package metadata is **1.2.0**; this does not invent a previous public release/tag.

- Harden Jev-only + Vision end-to-end execution and expand natural everyday commands: enforce `--planner none` disabling `planner_enabled` even when `.env` sets it, fix File Explorer subfolder observation & multi-step `open_path` rebinding/persistence (`Open test 3`, `Go inside test 3`), launch visible managed Chrome maximized (`--start-maximized` + `no_viewport=True`) and support `fit browser to screen` / `maximize browser`, add natural non-`.com` web lookups (`go to ... site`, `google ...`, `search youtube for ...`), `new tab` / `close this tab` / `refresh` / `scroll to top/bottom` and safe comma chaining, rank large 50+ model dropdown targets & search inputs (`Search models`) in top controls without redacting public `setting_value` filters, add native WMI screen `brightness` control without requiring percentages (`reduce the brightness`, `dim the screen`), expand natural `sound`/`audio` volume phrasing (`reduce the sound`), add `wifi`/`bluetooth`/`mobile data`/`airplane mode` quick settings & toggle verification, and support bounded recursive folder-to-folder copying (`copy folder test 3 from Desktop to Documents`).
- Upgrade Jev-only + Vision desktop and browser execution (no planner LLM required): discover real subfolders inside the currently open File Explorer folder for Jev `open_path` selection, fix browser SPA inner-container scrolling (`overflow-y: auto`) and skip heavy DOM snapshot walks on `scroll`/`switch_tab`/`new_tab`/`back`/`forward`, route natural spoken web destinations (`Go to YouTube`, `Go to Gmail`, `Switch to ... tab`) directly without hijacking desktop apps, add `invoke`/`expand` dropdown zoom-in and verified 2-step `setting_value` progression (e.g., OpenCode model + effort), stabilize `GoalRunner._marker()` against pixel jitter (cutting settling from 8 scans to 2), support unquoted search/field terms in Jev-only mode, verify Windows 11 UWP Settings (`ApplicationFrameHost.exe` + `immersivecontrolpanel`), and silence child-app console spam on `.exe` launch.
- Support natural 3+ step multi-task commands, spoken drive folder creation (e.g., `D drive` via single-step pinned `TaskPathGrant` with full protected-path/symlink/missing-drive enforcement), `screenshot`/`settings`/`clear_text`/relative `volume` in both direct and planner paths, verified `clear_text` (ValuePattern + `select_all`/Backspace fallback), Win32 `GetClipboardSequenceNumber()` verification for clipboard copy/cut, pronoun chaining (`close it`), and common day-to-day editing/tab/audio vocabulary.
- Improve execution speed and cross-laptop portability: expand zero-AI local fast-paths while protecting `direct_prefix` from side-effect replay, skip unnecessary foreground UIA scans on non-UI commands, add O(1) `AppCatalog` exact lookup and scoped Codex Turn 1 observation seeding, add O(1) HWND-verified focus lookup and deep-tree editor binding, resolve default/installed browsers dynamically (excluding PWAs) with isolated managed-browser fallback, and discover local Windows drives via `GetLogicalDrives`.
- Replace `PyAutoGUI` (and its transitive dependencies `MouseInfo`, `PyGetWindow`, `PyMsgBox`, `pyperclip`, `PyRect`, `PyScreeze`, and `pytweening`) with a native Win32 `SendInput` input adapter (`win32_input.py`), preserving top-left failsafe and resolving all GPLv3+ / unverified-attribution dependency blockers.
- Add MIT OR Apache-2.0 licensing, third-party scope and packaged notices.
- Add public install/configuration/architecture/troubleshooting/contribution guidance, community templates and Windows CI.
- Exclude personal handoffs, profiles, recordings, cached screenshots and runtime state from release material.
- Redact quoted literals in native/legacy planner state; handle Unicode casefold echoes and redact before clipping.
- Correct container scroll direction, stale field-title proof and supervised-key uncertainty receipts.
- Close the stderr stream owned by planner pipe readers.
- Remove implicit parent-directory write authority, hide credentials in config repr and use per-user wheel runtime storage.
- Preserve existing internal approval behavior; the public example explicitly enables review for new users.
- Update Pillow and certifi pins after the advisory audit; preserve exact-version notices.
- Make source archives include licenses and public fixtures while excluding private historical docs.
- Redact planner/UIA errors before export and bound all Choice metadata after redaction.

Actual validation and gates: [release readiness](docs/RELEASE_READINESS.md). No public release date is asserted.
