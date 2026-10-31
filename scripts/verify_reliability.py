"""Safe live cross-application regressions; commands use the real shared engine.

Only fixture files/windows/browser controls may be modified or closed. Existing
app windows are restored to their previous placements and never closed. The
report contains test names, installed app names, timings, and bounded outcomes.
"""

import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command, resolve_command
from flowpilot.config import Config
from flowpilot.engine import Engine, GoalRunner
from flowpilot.jev import JevSelector
from flowpilot.models import AutomationError
from flowpilot.native import window_matches_app
from flowpilot.platform import enable_dpi_awareness

enable_dpi_awareness()
pythoncom.CoInitialize()
loaded = Config.load()
fixture = loaded.runtime / ("reliability-" + str(time.time_ns()))
fixture.mkdir(parents=True)
config = replace(loaded, file_roots=(fixture,), runtime=fixture)
backend = WindowsBackend(config)
selector = JevSelector(config.api_key, config.model, config.confidence)
report = {"cases": [], "catalog_count": len(backend.apps.names()), "live_speech": "NOT TESTED"}
owned_hwnd = 0
server = process = None


def confirm(action, reason):
    if action.target_hwnd:
        return action.target_hwnd == owned_hwnd
    if action.kind in ("browser_click", "browser_fill"):
        return server is not None and action.args["url"].startswith(f"http://127.0.0.1:{server.server_port}/")
    paths = [Path(action.args[key]) for key in ("path", "source", "destination") if key in action.args]
    return bool(paths) and all(path.is_relative_to(fixture) for path in paths)


def run_case(name, command):
    events = []
    start = time.perf_counter()
    record = {"case": name}
    try:
        prepared = resolve_command(prepare_command(command), backend.apps)
        runner = Engine if hasattr(prepared, "steps") else GoalRunner
        results = runner(backend, selector, confirm, events.append).run(prepared, threading.Event())
        record.update(status="PASS", actions=len(results))
    except Exception as exc:
        # Persist no user contents, paths or network exception bodies.
        record.update(status="FAIL", error_type=type(exc).__name__)
        if name.startswith(("Native ", "Browser ")):
            message = str(exc).replace(config.api_key, "[redacted]") if config.api_key else str(exc)
            record["fixture_error"] = message[:400]
            print(message[:400], flush=True)
        print(f"FAIL: {name} ({type(exc).__name__})", flush=True)
    record["duration_ms"] = round((time.perf_counter() - start) * 1000, 1)
    record["phases"] = [
        {k: event[k] for k in ("phase", "kind", "duration_ms")}
        for event in events
        if event["status"] == "timing"
    ]
    report["cases"].append(record)
    print(f"{record['status']}: {name} · {record['duration_ms']:.0f} ms", flush=True)
    return record["status"] == "PASS"


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<label>Project<input></label><button onclick=\"this.textContent='Saved'\">Save</button>"
        )

    def log_message(self, *args):
        pass


try:
    # Sample currently running apps by registered identity, not a product app whitelist.
    initial = backend.native.windows()
    placements = {
        w["hwnd"]: backend.native.gui.GetWindowPlacement(w["hwnd"])
        for w in initial
        if not w.get("owner") and not w.get("cloaked")
    }
    entries = {entry.id: entry for name in backend.apps.names() for entry in backend.apps.search(name)}
    running = [
        entry
        for entry in entries.values()
        if any(
            window_matches_app(entry, window) and not window.get("owner") and not window.get("cloaked")
            for window in initial
        )
    ]
    safe = []
    for app in running:
        if any(term in app.name.casefold() for term in ("antigravity", "notepad", "calculator", "paint", "visual studio", "vs code")):
            continue  # Rohit explicitly excluded these from further live testing.
        if any(process in ("notepad.exe", "wispr flow.exe", "codex.exe") for process in app.process_names):
            continue  # Avoid restored documents, dictation toggles and this active development UI.
        windows = [w for w in initial if window_matches_app(app, w)]
        try:
            backend.native.ensure_safe(windows[0]["hwnd"])
            safe.append(app)
        except Exception:
            pass
    report["running_apps_tested"] = [app.name for app in safe[:8]]
    print("Discovered running test apps: " + ", ".join(report["running_apps_tested"]), flush=True)
    # Include installed apps that are not running. These are test scenarios,
    # never a whitelist in the assistant's application discovery or control.
    sampled = {app.id: app for app in safe[:8]}
    for requested in ("Obsidian", "OpenCode", "Google Chrome"):
        matches = backend.apps.search(requested)
        if len(matches) == 1:
            sampled[matches[0].id] = matches[0]
    report["installed_apps_tested"] = [app.name for app in sampled.values()]
    for app in sampled.values():
        run_case(
            app.name + " open/maximize/minimize/restore/switch",
            f'Open "{app.name}", maximize "{app.name}", minimize "{app.name}", restore "{app.name}", and switch to "{app.name}"',
        )
        for hwnd, placement in placements.items():
            if backend.native.gui.IsWindow(hwnd):
                backend.native.gui.SetWindowPlacement(hwnd, placement)

    run_case("Explorer multi-step locations", f'Open This PC and go to Downloads and open "{fixture}"')
    if len(backend.apps.search("Obsidian")) == 1 and len(backend.apps.search("VS Code")) == 1:
        run_case(
            "Cross-app Obsidian/Explorer/VS Code sequence",
            "Open Obsidian, open This PC, go to Downloads, open VS Code, and switch to Obsidian",
        )
    (fixture / "source.txt").write_text("Fixture text", encoding="utf-8")
    run_case(
        "Create/copy/rename/view fixture folder",
        f'Create folder "{fixture / "Research"}", copy "{fixture / "source.txt"}" to "{fixture / "Research/copy.txt"}", rename "{fixture / "Research/copy.txt"}" to "{fixture / "Research/result.txt"}", and open "{fixture / "Research"}"',
    )
    report["fixture_file_content_verified"] = (fixture / "Research/result.txt").read_text() == "Fixture text"

    fixture_title = f"FlowPilot Reliability Fixture {time.time_ns()}"
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).parents[1] / "tests/fixtures/native_window.py"), fixture_title]
    )
    for _ in range(60):
        target = next((w for w in backend.native.windows() if w["title"] == fixture_title), None)
        if target:
            owned_hwnd = target["hwnd"]
            break
        time.sleep(0.05)
    if not owned_hwnd:
        raise AutomationError("Disposable native fixture did not appear")
    backend.native.target = owned_hwnd
    run_case(
        "Native typing/click/keyboard sequence", 'Write "Fixture text", click Apply, and press control a'
    )
    run_case("Native repeated Select All", "Press control a and press control a")
    button = next(control for control in backend.observe().controls if control["name"] == "Apply")
    x = (button["rect"][0] + button["rect"][2]) // 2
    y = (button["rect"][1] + button["rect"][3]) // 2
    run_case("Native mouse movement and click", f"Move mouse to {x} {y} and click at {x} {y}")
    run_case("Native close disposable window", f'Close "{fixture_title}"')
    process.wait(timeout=5)
    report["fixture_window_closed"] = not backend.native.gui.IsWindow(owned_hwnd)
    report["fixture_process_exited"] = process.returncode == 0

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run_case(
        "Browser navigate/fill/click sequence",
        f'Go to http://127.0.0.1:{server.server_port}/ and browser fill "Project" with "Fixture project" and browser click "Save"',
    )
    report["browser_fixture_value_verified"] = (
        backend.browser.page.locator("input").input_value() == "Fixture project"
    )
    report["browser_fixture_button_verified"] = backend.browser.page.locator("button").inner_text() == "Saved"
finally:
    if process is not None and process.poll() is None:
        if owned_hwnd and backend.native.gui.IsWindow(owned_hwnd):
            backend.native.gui.PostMessage(owned_hwnd, 0x0010, 0, 0)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()  # This PID is exclusively our disposable fixture.
    if server:
        server.shutdown()
        server.server_close()
    report["jev_model"] = selector.last_model
    report["passed"] = sum(case["status"] == "PASS" for case in report["cases"])
    report["attempted"] = len(report["cases"])
    Path("runtime/reliability-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    backend.close()
    selector.close()
    pythoncom.CoUninitialize()
    print(json.dumps({key: value for key, value in report.items() if key != "cases"}, indent=2))
