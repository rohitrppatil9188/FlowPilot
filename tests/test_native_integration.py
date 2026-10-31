"""Legacy opt-in Notepad check; ordinary integration runs use owned fixtures."""

import os
import threading
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Requires Windows")
@pytest.mark.skipif(os.environ.get("FLOWPILOT_TEST_NOTEPAD") != "owned-only", reason="Requires explicit legacy Notepad opt-in")
def test_notepad_write_save_close(tmp_path):
    import psutil
    import pythoncom

    from flowpilot.backend import WindowsBackend
    from flowpilot.config import Config
    from flowpilot.engine import Engine
    from flowpilot.jev import DeterministicSelector
    from flowpilot.parser import CommandParser

    if any(process.info["name"].casefold() == "notepad.exe" for process in psutil.process_iter(["name"]) if process.info["name"]):
        pytest.skip("Existing Notepad process: user documents must not be reused")

    pythoncom.CoInitialize()
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(tmp_path,), runtime=tmp_path))
    dest = tmp_path / "flowpilot-test.txt"
    plan = CommandParser().parse(f'Open Notepad, write "Hello World", save it to "{dest}", and close Notepad')
    reviewed = []

    def confirm(action, reason):
        reviewed.append(action.kind)
        return action.kind == "save_document"

    try:
        results = Engine(backend, DeterministicSelector(), confirm=confirm).run(plan, threading.Event())
        assert len(results) == 4 and all(r.verified for r in results)
        assert dest.read_text(encoding="utf-8-sig").strip() == "Hello World"
        assert reviewed == ["save_document"]
    finally:
        import json

        Path("runtime/native-target.json").write_text(
            json.dumps({"hwnd": backend.native.target, "destination": str(dest)})
        )
        backend.close()
        pythoncom.CoUninitialize()
