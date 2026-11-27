# FlowPilot release readiness — 27 November 2026

**PRIVATE PREVIEW READY; PUBLIC PUBLICATION STILL HELD ON REPORTING CHANNELS.**
Both third-party dependency licensing blockers (**MouseInfo 0.1.3** GPLv3+ and
**PyGetWindow 0.0.9** unverified notice) have been resolved by replacing
PyAutoGUI with FlowPilot's native Win32 `SendInput` adapter (`win32_input.py`)
and removing all eight PyAutoGUI-chain packages from `pyproject.toml`,
`requirements.lock` and `third_party/licenses/`. Public publication still waits
on configuring private security/conduct reporting channels and fresh-user live
acceptance. The repository remains private.

## A. What this project actually does

FlowPilot is the existing Windows Python application, package
`flowpilot-desktop` version **1.2.0**. A Tk/native EDIT command bar receives typed
commands or completed Wispr Desktop paste input. FlowPilot has no speech model or
Wispr transcription API. Exact parsed capabilities use local routes; unfamiliar
tasks can use a separately installed Codex app-server or Antigravity agy process.
Jev chooses among local candidate IDs. A worker owns UIA/Win32, file, audio and
browser operations, with fresh target bindings and effect readers. A local task
ledger checks the original requested outcomes. Vision is experimental and needs
separate capture/export permission.

The source, current architecture/module map, handoffs and relevant historical
documentation were inspected before edits. Old design proposals and successful
demo descriptions were not treated as implemented or generally verified behavior.
See [architecture](ARCHITECTURE.md) for current component relationships.

## B. Changes and preserved work

The existing architecture, version, entry points, launchers and private runtime
configuration were retained. FlowPilot now has its own local preparation branch
`codex/open-source-release`, separate from the unrelated parent repository. No
parent commit history was imported and no remote is configured. Private baseline
copies and a file hash inventory preserve the pre-preparation source.

Changes include:

- `LICENSE`, `LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`,
  `THIRD_PARTY_NOTICES.md` and `third_party/licenses/`: original-code dual-license
  scope, official full license texts and available upstream notices.
- `README.md`, public `docs/`, contribution/conduct/security policies, changelog,
  issue/PR templates and release instructions: portable setup and honest limits.
- `.gitignore`, `.gitattributes`, `.editorconfig`, package metadata,
  `MANIFEST.in`, setup and source-packaging utilities: public file allowlist,
  exclusion of private state and required notices in distributions.
- `config.py` and diagnostics: hidden key fields in repr, explicit environment
  file support, per-user wheel runtime, no implicit parent-directory write grant,
  and actionable missing-planner guidance. The example explicitly enables action
  review; the user's existing internal no-approval fallback is preserved.
- `privacy.py`, Jev, planning/goals, native/legacy planner and observation
  collectors: casefold-safe quoted-literal redaction before clipping. Full local
  binding data stays local; exported metadata is bounded afterwards. Jev requests
  exceeding 256 KiB are refused before inference without silently cutting intent.
- Planner/UIA error handling: retain local error context until redaction, and
  forward generic typed UIA errors where the worker lacks that context.
- Native execution: corrected container scroll direction, bound-title field
  readback, supervised-key uncertainty receipts and owned stderr-stream cleanup.
- Tests: privacy, bounds, error paths, packaging, diagnostics and portable
  fixtures. The input-driver fixture now ships under `scripts/`; it previously
  existed only in ignored runtime files. A configuration test selects its own
  fixture environment file.
- Dependencies: Pillow **13.0.0** and certifi **2026.10.19** replace the vulnerable
  baseline pins. Other pinned package versions were preserved.

Local historical handoffs, recordings, screenshots, browser profiles, private
environment files and generated evidence are excluded. One scanner-flagged line
in the private context file was sanitized; the rest of its history was retained.
No personal app was used for destructive testing and no live controller was
restarted by release preparation. Optional live verification scripts remain
manual; their machine-specific navigation paths and obsolete input expectations
were corrected, but those scripts were not all executed.

## C. Licensing

The SPDX expression is **MIT OR Apache-2.0**. Recipients may choose either license
for original FlowPilot material. Complete official texts are included in the
repository, wheel and source archives. The copyright notice uses **2026 Rohit**,
the confirmed name; no legal identity or contact was invented.

Dependencies keep their own terms. On 27 November 2026, `PyAutoGUI` and all
seven of its transitive packages (`MouseInfo 0.1.3` [GPLv3+], `PyGetWindow 0.0.9`
[missing exact-release notice], `PyMsgBox 2.0.1` [conflicting GPL classifier],
`pyperclip`, `PyRect`, `PyScreeze` and `pytweening`) were removed and replaced by
FlowPilot's native Win32 `SendInput` module (`src/flowpilot/win32_input.py`),
preserving mouse/keyboard behavior and the top-left `(0, 0)` failsafe.

All 34 remaining locked Python dependencies use permissive or file-scoped
licenses (MIT, Apache-2.0, BSD, PSF-2.0, and MPL-2.0 for `certifi`), with full
notices preserved in `third_party/licenses/` (including the shared WinRT MIT
notice recovered from upstream tag `v3.2.1`).
See [third-party inventory and primary sources](../THIRD_PARTY_NOTICES.md).

The owner confirmed AI-assisted development with Codex, Zcode and Grok bot. This
does not establish the provenance of every generated fragment. No vendored model
weights, proprietary application binaries, fonts or launch artwork are included.

## D. Security findings and cleanup

Confirmed defects were reproduced and fixed with regressions: quoted text in
planner task/feedback, Unicode echo redaction, clipping before redaction, long
error prefixes, unbounded outgoing label copies, stale field-title proof,
incorrect scroll direction, optimistic keyboard receipts and stderr cleanup.
Independent review identified additional error/Choice export paths; those were
also corrected before the final core run.

The public candidate and distributions were scanned with a redacted location-only
guard and Gitleaks 8.30.1. No known credential was found in those release files.
Private configuration remains on the owner's laptop so the existing app can
authenticate; it is not part of the release.

An API credential was discovered in two local parent-repository checkpoint tree
references, rather than normal commits. With the owner's cleanup authorization,
the private environment file was removed from those references and exclusions
were added to prevent recapture. Parent main commits were unchanged. Unreachable
old Git objects may still exist locally; no remote rewrite, garbage collection
or credential revocation was performed. If those private snapshots were shared,
the credential must be replaced at its provider. No exposure to a public remote
was established.

Residual boundaries: this is normal-user desktop automation, not a hostile-process
sandbox. UI/page content remains untrusted, quoted-text handling is not general
personal-data detection, and scoped metadata can go to cloud services. Source
installs retain the documented parent `.env` compatibility fallback; explicit
`FLOWPILOT_ENV_FILE` avoids it. Follow the example's review setting. Review local
logs and images before sharing. See [security policy](../SECURITY.md).

## E. Verification actually performed

Target: Windows 11 x64 and Python **3.12.14**. Commands below use the fresh
candidate's Python when testing the clean installation. No paid inference,
microphone or personal target-app operations were needed.

| Check | Actual result |
|---|---|
| Baseline strict core | 12 failed, 1,079 passed, 2 skipped; failures were owned pipe-cleanup warnings |
| Final clean core: `python scripts/check_core.py` | **1,126 passed, 2 skipped, 107 deselected**, 48.69 s |
| Owned headless browser: `python -m pytest -q -W error -m 'browser and not integration and not gui'` | **46 passed** in the fresh environment |
| Owned Windows UI: `python -m pytest -q -W error -m 'gui and not integration'` | **51 passed** in the fresh environment |
| Focused review regressions | **132 passed**; new privacy/bounds regressions were also observed failing before their fixes |
| `python -m ruff check src tests scripts` | Passed |
| Ruff formatting of the five listed release utilities/tests | Passed |
| Fresh `setup.ps1 -SkipBrowser` from exported public files | Passed; a new virtual environment installed all pins and the app |
| `python -m pip check` in that environment | No broken requirements |
| `pip_audit -r requirements.lock --no-deps --disable-pip` | 42 pinned packages audited, no known vulnerabilities in the completed audit |
| `python -m build --no-isolation` | Wheel and sdist built; full notices included |
| `python scripts/package_source.py` | Public source ZIP built and integrity checked |
| Candidate/history/artifact guard and Gitleaks | No findings in the scanned public material |
| Installed-wheel diagnostics and `--plan 'Open Calculator'` outside the checkout | Passed; imported module confirmed inside wheel environment, no configured API key |

The wheel smoke environment linked dependencies from the independently installed
candidate environment; it did not perform a second network dependency install.
`-SkipBrowser` omitted a new browser download; headless checks used the existing
matching Playwright browser cache with isolated owned profiles. This was a clean
source/venv test on the same laptop, not a second machine or clean Windows VM.

A restricted AppContainer run failed at the owner-authenticated named-pipe
fixture and skipped additional isolation cases. The same full offline core was
then run outside that restriction and passed. No security check was weakened to
make it pass. Two symlink tests remain skipped under the account's available
privileges. Other integration tests remain deliberately deselected.

Read-only executable checks found Codex CLI `0.166.0-alpha.5.1` and agy `1.4.7`;
Codex's installed help accepts `app-server --stdio`. Executable discovery and
protocol fixtures do not establish fresh-user login, model entitlement or live
end-to-end task completion. Those, real microphone delivery, broad unfamiliar
app workflows and hosted GitHub Actions have **NOT BEEN VERIFIED**.

Private local evidence is retained under `runtime/release-prep/` and is excluded
from all public material. The final artifact hashes are in that evidence folder.

## F. Engineering readiness score

**82/100**, a completeness assessment rather than a security or legal guarantee:

| Area | Score | Basis |
|---|---:|---|
| Documentation | 17/20 | Current architecture, setup, both planners and limitations; live acceptance incomplete |
| Security | 21/25 | Reproduced fixes, source/artifact scans and advisory review; residual desktop/cloud risks |
| Build and verification | 21/25 | Fresh install, core/UI/browser checks and distributions; hosted CI/second machine unverified |
| Licensing | 14/15 | Original MIT/Apache texts and all 34 dependency notices verified after removing PyAutoGUI chain; AI-assisted provenance remains uncertified |
| Contribution readiness | 9/15 | Templates and guidance implemented; private reporting/contact and remote rules unconfigured |

The score does not override the remaining private-contact/publication blockers.

## G. Final audit matrix and remaining work

| Required item | Status | Evidence or remaining action |
|---|---|---|
| Important project context read | PASS | Source reconciliation and private phase-0 report |
| Existing functionality preserved within executed checks | PASS | Core, owned UI/browser and targeted regression results above |
| Broad/live functionality preserved | NOT VERIFIED | Fresh accounts, microphone and unfamiliar apps need acceptance |
| Git working state understood | PASS | Independent local branch; parent work preserved; no remote |
| No known secrets in release material | PASS | Redacted guard, Gitleaks and known-value artifact checks |
| Sensitive Git history reviewed | PASS | Parent reachable-object review and authorized checkpoint cleanup; isolated release history |
| Confirmed critical application findings addressed | PASS | Regression-backed privacy/bounds/effect-proof fixes and independent review |
| Third-party licensing cleared | PASS | PyAutoGUI chain (including MouseInfo GPLv3+ and PyGetWindow) removed and replaced with native Win32 `SendInput` (`win32_input.py`) |
| Complete MIT text | PASS | LICENSE-MIT and inspected distributions |
| Complete Apache 2.0 text | PASS | LICENSE-APACHE and inspected distributions |
| Dual licensing correctly scoped | PASS | LICENSE, metadata, README and third-party exclusions |
| Copyright label correct | PASS | Confirmed name Rohit; no invented identity |
| Provenance of every generated fragment | NOT VERIFIED | Coding-tool use alone cannot establish this |
| All required dependency attributions established | PASS | All 34 locked dependencies have verified notices preserved in `third_party/licenses/` |
| README reflects implementation | PASS | Source-based capability/privacy/setup reconciliation |
| Installation instructions tested | PASS | Fresh public export and new environment; stated same-laptop limits |
| Contribution guidelines | PASS | CONTRIBUTING and development guidance |
| Code-of-conduct enforcement contact | BLOCKED | Owner must designate a monitored private contact |
| Security policy/reporting route ready | BLOCKED | Enable and verify private GitHub reporting or provide private email |
| GitHub issue/PR templates | PASS | Local forms and template prepared |
| Automated tests/build run | PASS | Executed results above |
| Hosted Actions/settings operational | NOT VERIFIED | No remote or settings changes authorized/executed |
| Release artifacts exclude private state | PASS | Manifest/ZIP allowlist and archive member scans |
| Release notes and tag proposal prepared | PASS | CHANGELOG and RELEASE; proposed v1.2.0, not created |
| Outstanding blockers documented | PASS | This report and third-party/security/conduct policies |

Remaining public-publication blockers are the required private security/conduct
reporting channels (both third-party dependency licensing blockers are now
resolved). Recommended pre-release acceptance is one new-user run for each
planner, cancellation/error recovery and actual Wispr microphone delivery on an
owned fixture. Hash-locked dependencies, a clean VM matrix, stronger
unknown-sensitive-data handling and a signed installer are future improvements;
no installer is claimed or distributed here.

## H. Publication procedure

Use the exact gated commands and settings checklist in [RELEASE.md](RELEASE.md).
Confirm the intended owner/repository, keep the initial remote private, review the
committed candidate in a private PR, and verify reporting routes and CI before
requesting approval to change visibility. Proposed first public tag is **v1.2.0**,
preserving the existing package version.

## I. Decision

**PRIVATE REPOSITORY READY; PUBLIC RELEASE HELD ON REPORTING CHANNELS.** Third-party
dependency licensing and attribution are cleared (zero GPLv3+ or unverified-notice
dependencies remain). Keep the GitHub repository private until security/conduct
reporting channels and live fresh-user acceptance are finalized.
