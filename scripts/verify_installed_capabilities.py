"""Safe installed-app lifecycle and owned-tab navigation, with independent readback."""

import json
import statistics
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pythoncom
import win32gui
from benchmark_capabilities import Handler, percentile

from flowpilot.backend import WindowsBackend
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import DeterministicSelector
from flowpilot.models import AutomationError
from flowpilot.native import window_matches_app
from flowpilot.parser import CommandParser
from flowpilot.platform import enable_dpi_awareness


def main():
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    runtime = Path(__file__).resolve().parents[1] / "runtime" / f"installed-capabilities-{time.time_ns()}"
    runtime.mkdir(parents=True)
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(runtime,), runtime=runtime))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    original_foreground = win32gui.GetForegroundWindow()
    records, created_apps = [], []
    native_original = native_hwnd = None

    def handles(app):
        return {window["hwnd"] for window in backend.native.windows() if not window.get("owner") and not window.get("cloaked") and window_matches_app(app, window)}

    def confirm(action, reason):
        if action.kind == "quit_app":
            return all(app.id in {entry.id for entry in created_apps} for app in action.args["_lifecycle"]["_apps"])
        if action.kind == "browser_result":
            return action.args["url"].startswith(url)
        return False

    def run(name, command, check, expected_error=None):
        start, events = time.perf_counter(), []
        record = {"case": name}
        try:
            results = Engine(backend, DeterministicSelector(), confirm, events.append).run(CommandParser().parse(command), threading.Event())
            checks = check()
            record.update(status="PASS" if not expected_error and all(checks.values()) else "FAIL", checks=checks, actions=len(results))
        except Exception as exc:
            checks = check()
            record.update(status="PASS" if expected_error and isinstance(exc, expected_error) and all(checks.values()) else "FAIL",
                          error_type=type(exc).__name__, error=str(exc)[:200], checks=checks)
        record["duration_ms"] = round((time.perf_counter()-start)*1000,2)
        record["phases"] = [event for event in events if event["status"] in ("timing", "selection_route")]
        records.append(record)
        print(json.dumps({key:value for key,value in record.items() if key != "phases"}), flush=True)
        return record["status"] == "PASS"

    try:
        catalog = backend.apps.snapshot()
        print(json.dumps({"discovered_entries": len(catalog), "kinds": sorted({entry.kind for entry in catalog})}), flush=True)
        # Harness targets are deliberately safe; adapters resolve identities from
        # the actual discovered catalog, with no app-specific implementation.
        for name in ("Character Map", "Clock"):
            entries = backend.apps.search(name)
            if len(entries) != 1:
                records.append({"case": name, "status":"NOT_TESTED", "reason":"No unique installed registration"})
                continue
            app = entries[0]
            before = backend.lifecycle.bind([app], backend.native.windows())
            if before["windows"] or before["processes"]:
                records.append({"case": name, "status":"NOT_TESTED", "reason":"Preexisting app or background work preserved"})
                continue
            created_apps.append(app)
            opened = run(name+" launch", f'Open "{app.name}"', lambda: {"one_main_window": len(handles(app)) == 1, "foreground_ready": backend.native.window_ready(backend.native.target)})
            if not opened:
                continue
            target = backend.native.target
            for command, expected in (("Open", None), ("Minimize", 2), ("Restore", 1), ("Maximize", 3), ("Restore", 1), ("Focus", None)):
                name_command = f'{command} "{app.name}"'
                run(name+" "+command, name_command,
                    lambda expected=expected, target=target: {"same_main_window": handles(app) == {target},
                        "placement_or_focus": win32gui.GetWindowPlacement(target)[1] == expected if expected else backend.native.window_ready(target)})
            run(name+" graceful quit", f'Quit "{app.name}"', lambda: {"windows_absent": not handles(app), "matching_processes_absent": not backend.lifecycle.bind([app], backend.native.windows())["processes"]})
        # Reuse one existing discovered browser without changing its original tab.
        windows = backend.native.windows()
        browsers = []
        for window in windows:
            if window.get("owner") or window.get("cloaked") or not backend.native_browser.is_registered(window["hwnd"]):
                continue
            try:
                binding = backend.native_browser.bind(window["hwnd"])
                browsers.append((window, binding))
            except AutomationError:
                continue
        if browsers:
            window, native_original = browsers[0]
            native_hwnd = window["hwnd"]
            backend.native.target = native_hwnd
            original_ids = set(native_original["tab_ids"])
            for index in range(3):
                target = url+f"/native-{index}"
                if not run(f"native browser navigation {index+1}", "Use native browser and go to "+target,
                           lambda target=target: {"actual_document_url": backend.native_browser.document_url(native_hwnd) == target,
                               "one_owned_tab": len(set(backend.native_browser.bind(native_hwnd)["tab_ids"])-original_ids) == 1}):
                    break
                run(f"native browser exact result {index+1}", "Open result for Research",
                    lambda: {"actual_document_url": backend.native_browser.document_url(native_hwnd) == url+"/result?exact=1"})
            run("native browser missing result refusal", "Open result for CompletelyMissingXYZ",
                lambda: {"owned_tab_unchanged": backend.native_browser.document_url(native_hwnd).startswith(url)}, expected_error=AutomationError)
        else:
            records.append({"case":"native browser", "status":"NOT_TESTED", "reason":"No existing registered window exposes required safe UIA capabilities"})
    finally:
        cleanup = {}
        if native_hwnd and native_original:
            try:
                binding = backend.native_browser.bind(native_hwnd)
                # Ownership dictionary key shape is private; verify the selected
                # tab against every recorded owner token instead of assuming it.
                owned = binding["tab_id"] in backend.native_browser._owned_tabs.values()
                if owned and binding["document_url"].startswith(url):
                    backend.native.focus(native_hwnd)
                    backend.native.input.hotkey("ctrl", "w")
                    for _ in range(100):
                        if binding["tab_id"] not in backend.native_browser.bind(native_hwnd)["tab_ids"]:
                            break
                        time.sleep(.05)
                original_tab = next(tab for tab in backend.native_browser._tabs(native_hwnd, visible_only=False) if tuple(tab.element_info.runtime_id) == native_original["tab_id"])
                original_tab.iface_selection_item.Select()
                cleanup["original_tab_restored"] = backend.native_browser.selected_tab(native_hwnd) == native_original["tab_id"]
                cleanup["original_document_preserved"] = backend.native_browser.document_url(native_hwnd) == native_original["document_url"]
                cleanup["no_extra_tab"] = set(backend.native_browser.bind(native_hwnd)["tab_ids"]) == set(native_original["tab_ids"])
            except Exception as exc:
                cleanup["native_cleanup_error"] = type(exc).__name__
        backend.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if win32gui.IsWindow(original_foreground):
            try:
                win32gui.SetForegroundWindow(original_foreground)
            except Exception:
                pass
        results = [record for record in records if record["status"] != "NOT_TESTED"]
        durations = [record["duration_ms"] for record in results]
        report = {"scope":"real discovered classic/packaged app lifecycle and existing registered browser with one owned localhost tab",
            "cases":records, "cleanup":cleanup, "summary":{"passed":sum(record["status"]=="PASS" for record in results), "tested":len(results),
                "p50_command_ms": round(statistics.median(durations),2) if durations else None, "p95_command_ms":percentile(durations,.95)}}
        destination=runtime/"report.json"
        destination.write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps({"summary":report["summary"], "cleanup":cleanup}),flush=True)
        print("Report: "+str(destination),flush=True)
        pythoncom.CoUninitialize()
    return 0 if results and all(record["status"] == "PASS" for record in results) and all(value is True for value in cleanup.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
