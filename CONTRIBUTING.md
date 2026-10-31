# Contributing

Start with [installation](docs/INSTALLATION.md), [architecture](docs/ARCHITECTURE.md) and [development checks](docs/DEVELOPMENT.md). Python 3.12 on Windows 11 is the supported target. The offline core needs no model credentials.

Create a focused branch from the eventual repository's default branch, such as `git switch -c fix/describe-the-problem`. The local preparation workspace assumes no remote/default branch.

`src/flowpilot/` contains the app; `tests/` contains regressions and owned fixtures; `scripts/` contains checks and explicitly invoked verification tools; `docs/` contains public guidance. Never commit private runtime, profiles or handoffs.

Keep changes focused, follow surrounding Python style and pass Ruff. Test behavior and failure paths. Preserve original-goal proofs, fresh target binding, exact path authority, cancellation and no replay after uncertain input. Do not add app-specific whole-task recipes, arbitrary model-generated shell execution or silent image export.

Use the bug form for sanitized ordinary defects. Propose significant features in an issue describing the problem, boundaries and validation before implementation. Use the private security process for vulnerabilities and follow the [code of conduct](CODE_OF_CONDUCT.md).

A PR should explain the concrete problem, resulting behavior, actual checks, skipped/live coverage and privacy/permission implications. Maintainer review and required checks are expected before merge. Branch protections remain recommendations until the owner configures them; no automatic merge is promised.

By submitting a contribution, you offer material you have authority to contribute under **MIT OR Apache-2.0**, at the recipient's choice. Preserve third-party notices and identify borrowed/adapted code with its source/license. Do not submit employer/client code without authority. This does not relicense dependencies, models or accounts. No copyright assignment or additional CLA is currently required.
