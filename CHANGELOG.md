# Changelog

## Unreleased — open-source preparation

Existing package metadata is **1.2.0**; this does not invent a previous public release/tag.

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
