# Release process and proposed notes

## Version and scope

Existing package/source metadata is 1.2.0; resetting to 0.1.0 would conceal that history. Proposed first public tag: **v1.2.0**, subject to owner approval and the final audit. No tag/release is created automatically. Use SemVer for future changes and keep package/source versions aligned.

The candidate provides Windows typed/Wispr input, dynamic app/control discovery, Codex/Antigravity planning, Jev choice validation, constrained local actions, managed/native browser routes and original-requirement tracking. Vision is experimental. No model/account, verified installer or universal-app guarantee is included.

Limits: fresh-user model/login and microphone acceptance need separate checks; native web accessibility and GUI/CLI routing differ; semantic verification can stop tasks; direct-prefix/ledger alignment needs broader acceptance; metadata can be private; CLI protocols can change. Unsigned source/wheels retain normal OS trust requirements.

## Gates

- Run strict core, owned browser checks, Ruff and `pip check`.
- Scan candidate files/reachable history with redacted findings; a negative scan is not proof of perfect security.
- Review dependencies/advisories and preserve notices. Do not distribute unknown-license binaries/weights.
- Build/inspect wheel and source archive. Install in an isolated environment outside the checkout and run entry-point diagnostics/parser checks.
- Verify both planner protocols/missing-tool/login/model paths with owned fixtures. Record live-account/microphone gaps.
- Verify private security reporting and conduct contact; confirm attribution and GitHub owner/repository.
- Review final diff and independent findings. Keep blockers in RELEASE_READINESS.md.

## Repository settings to review

Proposed description: Windows command palette for typed or Wispr-dictated desktop tasks, with Codex/Antigravity planning and Jev selection.

Topics: `windows`, `desktop-automation`, `accessibility`, `python`, `voice-control`, `codex`, `antigravity`, `jev`.

Use eventual default branch `main`, PR review and required Windows validation/security checks. Disallow protected-branch force pushes. Enable available dependency alerts, secret scanning/push protection and private vulnerability reporting. Check actual repository/account capabilities before recommending code scanning/Discussions. Nothing here asserts those settings were applied. No remote is configured locally.

## Publication after explicit approval and resolved blockers

Confirm exact owner/repository, visibility and default branch. Creating a remote/pushing requires approval for that target. Review from this app's independent root:

```powershell
git rev-parse --show-toplevel
git status --short
git log --oneline -5
# Only after approval: use the exact approved private URL, never this placeholder.
git remote add origin <OWNER_APPROVED_PRIVATE_GIT_URL>
git push -u origin codex/open-source-release
```

Prepare a private PR or establish/review `main`. Only after approval of the exact commit should the owner change visibility and verify private reporting. Tag/publish only the reviewed commit:

```powershell
git tag -a v1.2.0 <REVIEWED_COMMIT> -m 'FlowPilot first public source release'
git push origin v1.2.0
```

These are gated command templates, not executed actions. No public push, visibility change, release upload or package-registry publication is authorized by preparation. Attach only verified artifacts/checksums when specifically approved. Advertise no installer until built/tested.

Prepared launch description: “FlowPilot is an experimental Windows command palette for typed or Wispr-dictated desktop tasks. It combines Codex or Antigravity planning with Jev selection and local execution checks. Bring your own accounts and review the limitations.” This copy has not been posted.
