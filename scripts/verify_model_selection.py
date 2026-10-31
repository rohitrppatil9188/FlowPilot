"""Reversible live model-selection task in an existing app, with independent checks."""

import json
import threading
import time

import pythoncom
from PIL import ImageGrab

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command
from flowpilot.config import Config
from flowpilot.engine import Engine, GoalRunner
from flowpilot.jev import JevSelector
from flowpilot.models import AutomationError
from flowpilot.native import window_matches_app
from flowpilot.platform import enable_dpi_awareness


def main():
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    config = Config.load()
    backend = WindowsBackend(config)
    selector = JevSelector(config.api_key, config.model, config.confidence)
    original, desired = "Step 5 Preview Free", "Muse Spark 1.3 Free"
    report = {"case": "Change an existing app's selected model and restore it", "stages": []}
    output = config.runtime / ("model-selection-" + str(time.time_ns()) + ".json")
    app_entries = backend.apps.search("OpenCode")
    windows = [w for w in backend.native.windows() if not w.get("owner") and not w.get("cloaked") and any(window_matches_app(a, w) for a in app_entries)]
    if len(windows) != 1:
        raise AutomationError("This test requires exactly one existing OpenCode main window.")
    hwnd = windows[0]["hwnd"]
    backend.native.target = hwnd
    backend.native.focus(hwnd)
    allowed = {desired}
    real_validate = backend.validate

    def validate(action):
        if action.kind != "click" or action.target_hwnd != hwnd or action.args.get("name") not in allowed:
            raise AutomationError("Live test stopped: the proposed action is outside this reversible model-selection task.")
        real_validate(action)

    backend.validate = validate

    def check(expected):
        # Inspect the actual accessibility tree independently of Engine's click receipt.
        window = backend.native.desktop.window(handle=hwnd).wrapper_object()
        controls = [c for c in window.descendants()[:1500] if c.is_visible()]
        picker = any(c.element_info.control_type == "Text" and c.element_info.name == "Select model" for c in controls)
        buttons = [c for c in controls if c.element_info.control_type == "Button" and c.element_info.name == expected]
        return {"picker_closed": not picker, "selected_model_visible_once": len(buttons) == 1, "foreground_is_existing_app": backend.native.gui.GetForegroundWindow() == hwnd}

    def run(command):
        start, events = time.perf_counter(), []
        def emit(event):
            events.append(event)
            if event["status"] in ("executing", "verified", "complete"):
                print(event["status"] + " · " + str(event.get("detail", ""))[:140], flush=True)
        stage = {"command": command}
        try:
            plan = prepare_command(command)
            runner = Engine if hasattr(plan, "steps") else GoalRunner
            runner(backend, selector, lambda action, reason: action.target_hwnd == hwnd and action.args.get("name") in allowed, emit).run(plan, threading.Event())
            stage["status"] = "PASS"
        except Exception as exc:
            stage.update(status="FAIL", error=str(exc).replace(config.api_key, "[redacted]")[:300] if config.api_key else str(exc)[:300])
        stage["verified_steps"] = sum(e["status"] == "verified" for e in events)
        stage["timings"] = [e for e in events if e["status"] == "timing"]
        stage["duration_ms"] = round((time.perf_counter() - start) * 1000, 1)
        report["stages"].append(stage)
        print(json.dumps({k: v for k, v in stage.items() if k != "timings"}), flush=True)
        return stage

    try:
        stage = run("Switch the model from Step 5 Preview to Muse Spark 1.3")
        checks = check(desired)
        stage["independent_checks"] = checks
        if not all(checks.values()):
            stage["status"] = "FAIL"
        else:
            shot = config.runtime / "model-muse-spark-verified.png"
            ImageGrab.grab(bbox=backend.native.gui.GetWindowRect(hwnd), all_screens=True).save(shot)
            report["selected_model_screenshot"] = str(shot)
            # Restore the starting selection; do not send a prompt under either model.
            allowed.add(original)
            run('Click "' + desired + '"')
            restoration = run('Click "' + original + '"')
            restoration["independent_checks"] = check(original)
            if not all(restoration["independent_checks"].values()):
                restoration["status"] = "FAIL"
        report["jev_model"] = selector.last_model
        report["status"] = "PASS" if all(s["status"] == "PASS" for s in report["stages"]) else "FAIL"
    finally:
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("Report: " + str(output), flush=True)
        selector.close()
        backend.close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
