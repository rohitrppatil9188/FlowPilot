"""Safe live free-form goal across an installed app and Explorer.

Only window state/navigation changes. Existing placements are restored after
independent checking. No buttons, document editing or app closing is approved.
"""

import json
import threading
import time
from pathlib import Path

import pythoncom
from win32com.client import Dispatch

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command
from flowpilot.config import Config
from flowpilot.engine import GoalRunner
from flowpilot.jev import JevSelector
from flowpilot.models import AutomationError
from flowpilot.native import window_matches_app
from flowpilot.platform import enable_dpi_awareness


class ObservedBackend(WindowsBackend):
    def execute(self, action, cancel):
        result = super().execute(action, cancel)
        if result.verified:
            self.actions.append((action.kind, action.target_hwnd))
        return result


enable_dpi_awareness()
pythoncom.CoInitialize()
config = Config.load()
backend = ObservedBackend(config)
backend.actions = []
selector = JevSelector(config.api_key, config.model, config.confidence)
report, placements = {}, {}
timings = []
started = time.perf_counter()
try:
    apps = backend.apps.search("Obsidian")
    if len(apps) != 1:
        raise AutomationError("One installed Obsidian app is required for this scenario")
    windows = [w for w in backend.native.windows() if window_matches_app(apps[0], w) and not w.get("owner")]
    if not windows:
        raise AutomationError("Open Obsidian before this bounded goal check")
    placements = {w["hwnd"]: backend.native.gui.GetWindowPlacement(w["hwnd"]) for w in windows}
    for hwnd in placements:
        backend.native.gui.ShowWindow(hwnd, 9)
    context = prepare_command("Make Obsidian larger, and afterwards show This PC")
    assert not hasattr(context, "steps"), "This scenario must test state-driven goal selection"
    results = GoalRunner(backend, selector, confirm=lambda a, r: False,
                         emit=lambda event: timings.append({key: event[key] for key in ("phase", "kind", "duration_ms")})
                         if event["status"] == "timing" else None).run(context, threading.Event())
    enlarged = [
        index
        for index, (kind, hwnd) in enumerate(backend.actions)
        if kind == "maximize_window" and hwnd in placements
    ]
    locations = [index for index, (kind, _) in enumerate(backend.actions) if kind == "open_location"]
    report["app_enlarged_before_navigation"] = bool(enlarged and locations and enlarged[0] < locations[0])
    report["app_maximized"] = any(backend.native.gui.GetWindowPlacement(hwnd)[1] == 3 for hwnd in placements)
    this_pc = Dispatch("Shell.Application").NameSpace(17).Self.Path
    report["actual_explorer_location"] = any(
        int(window.HWND) == backend.native.target and window.Document.Folder.Self.Path == this_pc
        for window in Dispatch("Shell.Application").Windows()
        if str(window.FullName).casefold().endswith("explorer.exe")
    )
    report["results_verified"] = all(result.verified for result in results)
    report["action_kinds"] = [kind for kind, _ in backend.actions]
    report["status"] = (
        "PASS"
        if all(
            report[key]
            for key in (
                "app_enlarged_before_navigation",
                "app_maximized",
                "actual_explorer_location",
                "results_verified",
            )
        )
        else "FAIL"
    )
except Exception as exc:
    report.update(status="FAIL", error_type=type(exc).__name__)
finally:
    for hwnd, placement in placements.items():
        if backend.native.gui.IsWindow(hwnd):
            backend.native.gui.SetWindowPlacement(hwnd, placement)
    report["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    report["jev_model"] = selector.last_model
    report["timings"] = timings
    backend.close()
    selector.close()
    pythoncom.CoUninitialize()
    Path("runtime/goal-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
