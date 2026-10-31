# Development and verification

Use Python 3.12 on Windows 11 and the installation instructions. Runtime requirements live in `pyproject.toml`; `requirements.lock` pins the tested Windows environment including developer tools. It is a version lock, not a hash-verified supply-chain guarantee. Do not regenerate it from a machine with unrelated packages.

```powershell
.\.venv\Scripts\python.exe scripts/check_core.py
.\.venv\Scripts\python.exe -m ruff check --no-cache src tests scripts
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe scripts/check_release.py
```

The strict unattended core excludes `integration`, `gui` and `browser`, treats warnings as errors, and uses local owned fixtures. It needs no live model key or target-app input.

Headless browser checks require Playwright Chromium:

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'runtime\browsers'
.\.venv\Scripts\python.exe -m pytest -q -W error -m 'browser and not integration and not gui'
```

GUI fixtures create owned Tk/native controls and can briefly take focus. Run them only in an interactive desktop with no sensitive work in progress:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m 'gui and not integration'
```

`integration` tests and scripts named `verify_*` may control real apps or call paid services. Read them and select owned targets first. Do not run every script blindly. Actual microphone delivery, fresh-user account/model access and broad unfamiliar-app usability are separate acceptance checks.

`scripts/input_only_driver.py` is a manual GUI test driver. It sends the chosen
command to an existing FlowPilot bar; pressing Enter can execute that command.
It is not part of unattended CI. Its readback/ownership helpers are tested with
local callables. Test fixtures must ship in `tests/` or `scripts/`, never ignored
runtime folders.

Ruff checks existing project rules. New release utilities use Ruff formatting; legacy modules retain their layout to avoid an unrelated broad reformat. CI checks formatting on the explicitly listed new utilities.

Keep execution on the existing automation worker. Planner proposals use current local IDs and typed arguments. Add a failing regression before each safety fix. Mock paid transports and native input at their external boundary; keep the real parser, bindings, policy and ledger wherever practical. Do not weaken uncertainty stops to get a green result.

## Packaging

```powershell
python -m pip install build
python -m build
```

Build isolation installs the declared backend. Inspect wheel/source archive members, required licenses and absence of private data. Install the wheel in a new environment outside the checkout and verify diagnostics/parser entry points there. See [release process](RELEASE.md) and [actual results](RELEASE_READINESS.md).

Ignored historical handoffs/traces in an owner's workspace are deliberately excluded by the public-root allowlist and source manifest. Public technical docs are the contributor-facing guidance.
