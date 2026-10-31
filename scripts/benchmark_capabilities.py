"""Diverse owned Win32/DOM/file command matrix; no user documents or microphone."""

import argparse
import hashlib
import json
import math
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pythoncom
import win32con
import win32gui

from flowpilot.backend import WindowsBackend
from flowpilot.browser import BrowserTools
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import DeterministicSelector
from flowpilot.models import AutomationError, Intent, Plan
from flowpilot.parser import CommandParser
from flowpilot.platform import enable_dpi_awareness
from flowpilot.readback import win32_text

HTML = b'''<!doctype html><title>FlowPilot owned capability fixture</title>
<label>Query<input aria-label="Query"></label>
<button id="apply" onclick="this.textContent='Applied'">Apply</button>
<input type="checkbox" aria-label="Option">
<button role="tab" aria-selected="false" onclick="this.setAttribute('aria-selected','true')">Research</button>
<a href="/result?exact=1">Research manual</a>
<button disabled>Disabled</button><input type="password" aria-label="Password">'''


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(HTML)

    def log_message(self, *args):
        pass


class CountingSelector(DeterministicSelector):
    def __init__(self):
        self.requests = 0

    def select(self, *args):
        self.requests += 1
        return super().select(*args)


def percentile(values, ratio):
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(len(ordered) * ratio) - 1)], 2) if ordered else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=3)
    options = parser.parse_args()
    if not 1 <= options.iterations <= 10:
        raise SystemExit("Use 1-10 bounded iterations")
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    directory = Path(__file__).resolve().parents[1] / "runtime" / f"capability-matrix-{time.time_ns()}"
    directory.mkdir(parents=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}"
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(directory,), runtime=directory))
    backend.browser = BrowserTools(directory / "managed", headless=True)
    selector = CountingSelector()
    records, fixtures, owned = [], [], set()
    original_foreground = win32gui.GetForegroundWindow()
    original_mouse = tuple(backend.native.input.position())
    cpu_start = psutil.Process().cpu_times()
    rss_start = psutil.Process().memory_info().rss

    def confirm(action, reason):
        if action.target_hwnd in owned:
            return True
        if action.kind in ("browser_click", "browser_fill", "browser_result"):
            return bool(backend.browser.page and backend.browser.page.url.startswith(url))
        if action.kind in ("move", "rename", "delete"):
            return all(Path(value).is_relative_to(directory) for key, value in action.args.items() if key in ("path", "source", "destination"))
        return False

    def run(name, command, check, *, expected_error=None, category="positive"):
        events, started, requests = [], time.perf_counter(), selector.requests
        record = {"case": name, "category": category}
        try:
            plan = CommandParser().parse(command) if isinstance(command, str) else command
            result = Engine(backend, selector, confirm, events.append).run(plan, threading.Event())
            checks = check()
            record.update(status="PASS" if expected_error is None and all(checks.values()) else "FAIL", checks=checks, verified_steps=len(result))
        except Exception as exc:
            checks = check()
            record.update(status="PASS" if expected_error and isinstance(exc, expected_error) and all(checks.values()) else "FAIL",
                          error_type=type(exc).__name__, error=str(exc)[:180], checks=checks)
        record.update(duration_ms=round((time.perf_counter() - started) * 1000, 2), selector_calls=selector.requests-requests,
                      phases=[{key: event[key] for key in ("phase", "kind", "duration_ms")} for event in events if event["status"] == "timing"])
        records.append(record)
        print(json.dumps({key: value for key, value in record.items() if key != "phases"}), flush=True)

    try:
        started = time.perf_counter()
        catalog = backend.apps.snapshot()
        catalog_ms = (time.perf_counter()-started)*1000
        kinds = {kind: sum(entry.kind == kind for entry in catalog) for kind in {entry.kind for entry in catalog}}
        print(json.dumps({"installed_catalog_entries": len(catalog), "kinds": kinds, "cold_discovery_ms": round(catalog_ms, 2)}), flush=True)
        for index in range(2):
            title = f"FlowPilot owned matrix {time.time_ns()} {index}"
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parents[1] / "tests/fixtures/native_window.py"), title], creationflags=0x08000000)
            fixtures.append((process, title))
            for _ in range(100):
                hwnd = win32gui.FindWindow("FlowPilotTestFixture", title)
                if hwnd and win32gui.IsWindowVisible(hwnd):
                    owned.add(hwnd)
                    break
                time.sleep(.05)
            else:
                raise AutomationError("Owned native fixture did not appear")
        first, second = sorted(owned)
        for iteration in range(options.iterations):
            prefix = f"{iteration+1}: "
            backend._active_browser = None
            backend.native.target = first
            text = f"Unicode {iteration} \u03a9 \U0001f680"
            edit = win32gui.GetDlgItem(first, 101)
            for repeated in range(2):
                run(prefix + f"native Unicode text/repeat {repeated}", Plan("owned text", (Intent("type_text", {"text": text}),)),
                    lambda: {"exact_edit_value": win32_text(edit) == text})
            count_before = win32gui.GetWindowText(win32gui.GetDlgItem(first, 103))
            run(prefix + "native Invoke", "Click Apply", lambda: {"specific_status_changed": win32gui.GetWindowText(win32gui.GetDlgItem(first, 103)) != count_before})
            run(prefix + "native toggle", "Click Option", lambda: {"checkbox_checked": win32gui.SendMessage(win32gui.GetDlgItem(first, 104), win32con.BM_GETCHECK, 0, 0) == 1})
            run(prefix + "native selection", "Click Blue", lambda: {"selected_list_index": win32gui.SendMessage(win32gui.GetDlgItem(first, 105), win32con.LB_GETCURSEL, 0, 0) == 1})
            run(prefix + "repeated native selection", "Click Blue", lambda: {"selected_list_index": win32gui.SendMessage(win32gui.GetDlgItem(first, 105), win32con.LB_GETCURSEL, 0, 0) == 1})
            run(prefix + "selection boundaries", "Press control a", lambda: {"whole_edit_selected": backend.native.selection_all(backend.native.editor(first)) is True})
            run(prefix + "minimize", "Minimize current window", lambda: {"iconic": bool(win32gui.IsIconic(first))})
            run(prefix + "restore", "Restore current window", lambda: {"foreground_visible": backend.native.window_ready(first)})
            run(prefix + "maximize", "Maximize current window", lambda: {"maximized": win32gui.GetWindowPlacement(first)[1] == 3})
            run(prefix + "restore maximized", "Restore current window", lambda: {"normal_foreground": backend.native.window_ready(first) and win32gui.GetWindowPlacement(first)[1] == 1})
            title = win32gui.GetWindowText(second)
            run(prefix + "switch multi-window", f'Focus "{title}"', lambda: {"exact_second_foreground": win32gui.GetForegroundWindow() == second})
            backend.native.target = first
            body = "\r\n".join(f"row {row}" for row in range(120))
            run(prefix + "multiline input", Plan("owned multiline", (Intent("type_text", {"text": body}),)), lambda: {"exact_multiline_value": win32_text(edit) == body})
            before_line = win32gui.SendMessage(edit, 0x00CE, 0, 0)
            run(prefix + "scroll readable lines", "Scroll down 4", lambda: {"first_visible_line_changed": win32gui.SendMessage(edit, 0x00CE, 0, 0) != before_line})
            button = next(control for control in backend.native.observe(query="Apply").controls if control["name"] == "Apply")
            x, y = (button["rect"][0]+button["rect"][2])//2, (button["rect"][1]+button["rect"][3])//2
            run(prefix + "mouse position", f"Move mouse to {x} {y}", lambda: {"position": tuple(backend.native.input.position()) == (x, y)})
            status = win32gui.GetWindowText(win32gui.GetDlgItem(first, 103))
            run(prefix + "guarded mouse click", f"Click at {x} {y}", lambda: {"specific_status_changed": win32gui.GetWindowText(win32gui.GetDlgItem(first, 103)) != status})
            # Reset checkbox state as fixture setup, not as an assistant receipt.
            win32gui.SendMessage(win32gui.GetDlgItem(first, 104), win32con.BM_SETCHECK, 0, 0)
            scope = directory / f"files-{iteration}"
            run(prefix + "mkdir", f'Create folder "{scope}"', lambda: {"directory": scope.is_dir()})
            source, copy, moved, renamed = (scope/name for name in ("source.txt", "copy.txt", "moved.txt", "renamed.txt"))
            source.write_text("owned fixture content", encoding="utf-8")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            run(prefix + "copy hash", f'Copy "{source}" to "{copy}"', lambda: {"bytes": copy.is_file() and hashlib.sha256(copy.read_bytes()).hexdigest() == digest})
            run(prefix + "move", f'Move "{copy}" to "{moved}"', lambda: {"moved": moved.is_file() and not copy.exists()})
            run(prefix + "rename", f'Rename "{moved}" to "{renamed}"', lambda: {"renamed": renamed.is_file() and not moved.exists()})
            run(prefix + "stable file", f'Wait for file "{renamed}"', lambda: {"output": renamed.is_file()})
            run(prefix + "Recycle owned file", f'Delete "{renamed}"', lambda: {"absent": not renamed.exists()})
            run(prefix + "managed navigate", "Use managed browser and go to " + url, lambda: {"http_document": backend.browser.page.url.rstrip("/") == url})
            page = backend.browser.page
            run(prefix + "managed exact fill", 'Fill "Query" with "owned query"', lambda: {"DOM_value": page.get_by_label("Query").input_value() == "owned query"})
            run(prefix + "managed selected tab", "Click Research", lambda: {"aria_selected": page.get_by_role("tab", name="Research").get_attribute("aria-selected") == "true"})
            run(prefix + "managed checked", "Click Option", lambda: {"checked": page.get_by_role("checkbox", name="Option").is_checked()})
            run(prefix + "managed result binding", "Open result for Research", lambda: {"exact_document_url": backend.browser.page.url == url+"/result?exact=1"})
            run(prefix + "missing result", "Open result for CompletelyMissingXYZ", lambda: {"unchanged": backend.browser.page.url == url+"/result?exact=1"}, expected_error=AutomationError, category="safe_refusal")
            run(prefix + "password exclusion", 'Fill "Password" with "never entered"', lambda: {"password_empty": backend.browser.page.get_by_label("Password").input_value() == ""}, expected_error=AutomationError, category="safe_refusal")
            run(prefix + "HTTP error refusal", "Go to "+url+"/missing", lambda: {"actual_error_document": backend.browser.page.url == url+"/missing"}, expected_error=AutomationError, category="safe_refusal")
        cpu_end = psutil.Process().cpu_times()
        positives = [record for record in records if record["category"] == "positive"]
        timings = [record["duration_ms"] for record in positives]
        report = {"scope": "owned live Win32, managed DOM and workspace file commands; installed catalog read-only", "live_speech": "NOT TESTED",
            "installed_catalog": {"entries": len(catalog), "kinds": kinds, "cold_discovery_ms": round(catalog_ms,2)}, "cases": records,
            "summary": {"positive_passed": sum(record["status"] == "PASS" for record in positives), "positive_total": len(positives),
                "all_passed": sum(record["status"] == "PASS" for record in records), "all_total": len(records),
                "positive_success_percent": round(sum(record["status"] == "PASS" for record in positives)/len(positives)*100,2),
                "p50_command_ms": round(statistics.median(timings),2), "p95_command_ms": percentile(timings,.95),
                "selector_calls": selector.requests, "rss_start_mb": round(rss_start/1048576,2), "rss_end_mb": round(psutil.Process().memory_info().rss/1048576,2),
                "CPU_seconds": round(cpu_end.user+cpu_end.system-cpu_start.user-cpu_start.system,2)}}
        output = directory/"report.json"
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report["summary"]), flush=True)
        print("Report: "+str(output), flush=True)
    finally:
        backend.close()
        for hwnd in owned:
            if win32gui.IsWindow(hwnd):
                win32gui.PostMessage(hwnd, 0x0010, 0, 0)
        for process, _ in fixtures:
            if process.poll() is None:
                process.wait(timeout=5)
        backend.native.input.moveTo(*original_mouse)
        if win32gui.IsWindow(original_foreground):
            try:
                win32gui.SetForegroundWindow(original_foreground)
            except Exception:
                pass
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
        pythoncom.CoUninitialize()
    return 0 if all(record["status"] == "PASS" for record in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
