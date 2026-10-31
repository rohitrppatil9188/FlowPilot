import json

from flowpilot.diagnostics import Diagnostics


def test_diagnostics_persist_only_bounded_operational_metadata(tmp_path):
    diagnostics = Diagnostics(tmp_path / "diagnostics.json", limit=3)
    for number in range(5):
        diagnostics.record(
            {
                "status": "timing",
                "phase": "selection",
                "kind": "open_app",
                "duration_ms": number,
                "detail": "private document text",
                "api_key": "private credential",
                "args": {"text": "private transcript"},
            }
        )
    raw = diagnostics.path.read_text()
    data = json.loads(raw)
    assert len(data) == 3
    assert data[-1]["duration_ms"] == 4
    assert "private" not in raw and "args" not in raw


def test_unwritable_diagnostics_never_interrupt_automation(tmp_path):
    diagnostics = Diagnostics(tmp_path, limit=3)  # A directory is not a writable JSON file.
    assert not diagnostics.record({"status": "complete"})


def test_existing_diagnostic_file_is_sanitized_before_reuse(tmp_path):
    path = tmp_path / "diagnostics.json"
    path.write_text('[{"status":"error","detail":"secret"}]')
    diagnostics = Diagnostics(path)
    assert diagnostics.record({"status": "idle"})
    assert "secret" not in path.read_text()


def test_missing_planner_is_actionable_without_network_or_credential_output(monkeypatch):
    from flowpilot.__main__ import diagnose
    from flowpilot.codex_rpc import AutomationError
    from flowpilot.config import Config

    def missing(*args):
        raise AutomationError("Codex CLI not found. Install/sign in to Codex.")

    monkeypatch.setattr("flowpilot.codex_rpc.codex_command", missing)
    report = diagnose(Config(api_key="owned-hidden-key", planner_provider="codex"))
    assert report["planner_executable_found"] is False
    assert "Install/sign in" in report["planner_setup"]
    assert report["planner_authentication"] == "not checked"
    assert "owned-hidden-key" not in json.dumps(report)
