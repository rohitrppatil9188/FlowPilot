# Architecture

This describes the current implementation; older local design proposals are historical records.

```mermaid
flowchart TD
    Input[Typed text or Wispr paste] --> Bar[Tk and native EDIT palette]
    Bar --> Worker[GUI automation worker]
    Worker --> Direct[Exact parser and local capabilities]
    Worker --> Planner[Codex or Antigravity]
    Worker --> Browser[Managed browser route]
    Planner --> Binding[Fresh observations and candidate binding]
    Direct --> Binding
    Browser --> Binding
    Binding --> Choice[Jev for meaningful alternatives]
    Choice --> Policy[Target, path and approval checks]
    Binding --> Policy
    Policy --> Execute[One local operation]
    Execute --> Proof[Effect readers and original requirement ledger]
    Proof --> Worker
```

Wispr is an existing dictation application activated with its configured hotkey. FlowPilot ships no speech model and calls no Wispr transcription API. `wispr.py`, `native_input.py`, `execution_control.py` and `ui.py` manage armed paste delivery, manual drafts, cancellation and queued commands. The GUI thread owns controls; the automation worker owns COM/UIA/browser work.

`commands.py`, `parser.py` and `apps.py` resolve exact commands against the machine's discovered applications and folders. An exact leading segment can execute before semantic planning. The planner still receives the whole public goal; prefix/ledger alignment merits broader acceptance testing.

`native_planner.py` and `codex_rpc.py` connect to a separately installed Codex app-server through JSON pipes, native tool callbacks and ephemeral task threads. `antigravity_planner.py` uses a separately installed agy CLI, local role/hooks and a persistent streaming conversation. Prewarm checks connectivity; each goal has a separate local task identity. Independent shell/app/MCP tools are disabled or denied. These restrictions are protocol/policy safeguards, not an OS sandbox around a malicious executable.

`planner_runtime.py`, `planning.py` and `task_state.py` own fresh references, typed original requirements, bounded attempts and local completion proofs. Model prose does not prove completion. `jev.py` selects supplied candidate IDs and validates probability/confidence responses. The optional legacy TokenHarbor adapter is separate from normal Codex/Antigravity use.

## Local adapters

- `backend.py` binds capabilities to native, file, browser and audio implementations.
- `uia_worker.py`, `native.py`, `win32_input.py`, `native_operations.py` and `native_legacy.py` isolate UIA, dispatch native Win32 `SendInput` mouse/keyboard input with top-left failsafe, and revalidate HWND/PID/title/control identities.
- `files.py` and `path_capabilities.py` enforce roots and separately authorized task grants, exclusive creation and Recycle Bin deletion.
- `browser.py` / `browser_page.py` own a Playwright profile and original DOM-node bindings. `native_browser.py` uses accessible controls and OS URL handling without importing personal cookies.
- `capture.py`, `visual_targets.py`, `jev_vision.py` and `visual_runtime.py` provide experimental scoped capture/export and grounded pointer input.
- `journal.py` and `diagnostics.py` retain local checkpoints/operational metadata. Runtime profiles and evidence are excluded from Git/packages.

## Boundaries

Automation requires normal-user Windows permissions; elevated/secure/password targets are excluded. Uncertain input stops rather than replaying. Accessibility, effect-reader quality, cloud latency and model availability limit completion.

GUI and CLI browser routes differ: terminal interception can choose managed DOM while desktop launchers prefer native browsing. Metadata can contain personal information. Known-literal redaction is not a general prompt-injection or data-loss-prevention system. See [security](../SECURITY.md) and [release limitations](RELEASE.md).
