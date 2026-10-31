"""Real tab navigation without modal reviews; selector accuracy is separate."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows UIA")
def test_owned_three_step_tab_workflow_has_exact_readbacks_and_no_review(tmp_path):
    import pythoncom
    import win32gui

    from flowpilot.apps import AppCatalog
    from flowpilot.backend import WindowsBackend
    from flowpilot.config import Config
    from flowpilot.engine import GoalRunner
    from flowpilot.goals import GoalContext

    pythoncom.CoInitialize()
    title = "FlowPilot tab workflow " + str(time.time_ns())
    process = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"),
                                title, "--tabs"], creationflags=subprocess.CREATE_NO_WINDOW)
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(tmp_path,), runtime=tmp_path))
    backend.apps = AppCatalog(discover=lambda: [])
    hwnd, states, reviews, events, observed_tabs = 0, [], [], [], []
    try:
        for _ in range(80):
            hwnd = win32gui.FindWindow("FlowPilotTestFixture", title)
            if hwnd and win32gui.GetDlgItem(hwnd, 106):
                break
            time.sleep(.05)
        assert hwnd
        tabs = win32gui.GetDlgItem(hwnd, 106)
        assert tabs and win32gui.SendMessage(tabs, 0x130B, 0, 0) == 0
        backend.set_target(hwnd)
        backend.native.focus(hwnd)
        requested = ("Sessions", "Models", "Overview")
        dispatch = backend.execute

        def execute(action, cancel):
            result = dispatch(action, cancel)
            states.append(win32gui.SendMessage(tabs, 0x130B, 0, 0))
            return result

        def select(goal, observation, candidates, history, cancel):
            observed_tabs.append([{key: c.get(key) for key in ("name", "selected")}
                                  for c in observation.controls if c.get("type") == "TabItem"])
            assert len(history) < len(requested), {"states": states, "tabs": observed_tabs}
            target = requested[len(history)]
            matches = [a for a in candidates if a.kind == "select" and a.args["control"]["name"] == target]
            assert len(matches) == 1
            return matches[0]

        backend.execute = execute
        runner = GoalRunner(backend, SimpleNamespace(select_goal=select),
                            confirm=lambda *args: reviews.append(True) or False, emit=events.append)
        started = time.perf_counter()
        results = runner.run(GoalContext.from_text("Go to Sessions then go to Models then go to Overview"),
                             threading.Event())
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert states == [1, 2, 0] and reviews == []
        assert len(results) == 3 and all(r.effect_verified for r in results)
        assert runner.progress.completion_status() == "complete"
        assert backend.journal.load(runner.task_id)["status"] == "complete"
        (tmp_path / "three-tabs-evidence.json").write_text(json.dumps({
            "scope": "owned fixture; deterministic selector, not Jev accuracy or voice acceptance",
            "elapsed_ms": elapsed_ms, "independent_selected_indices": states, "reviews": len(reviews),
            "phase_timings": [e for e in events if e.get("status") == "timing"]}, indent=2), encoding="utf-8")
    finally:
        (tmp_path / "three-tabs-diagnostic.json").write_text(json.dumps({
            "independent_selected_indices": states, "reviews": len(reviews), "tabs": observed_tabs}, indent=2), encoding="utf-8")
        backend.close()
        if hwnd and win32gui.IsWindow(hwnd):
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        if process.poll() is None:
            process.wait(timeout=5)
        pythoncom.CoUninitialize()
