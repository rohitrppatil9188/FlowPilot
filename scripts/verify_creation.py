"""One real creation task in OpenCode, with independent file and browser checks."""

import argparse
import json
import threading
import time
from dataclasses import replace
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import JevSelector
from flowpilot.models import Plan
from flowpilot.native import window_matches_app
from flowpilot.platform import enable_dpi_awareness


class Page(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cancel-owned-picker", type=int, default=0)
    options = parser.parse_args()
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    loaded = Config.load()
    fixture = loaded.runtime / ("creation-" + str(time.time_ns()))
    fixture.mkdir(parents=True)
    project = fixture / "Voice Studio"
    config = replace(loaded, file_roots=(fixture,), runtime=fixture)
    backend = WindowsBackend(config)
    selector = JevSelector(config.api_key, config.model, config.confidence)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Page, directory=str(project)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    report = {"case": "OpenCode creates an interactive dashboard", "live_speech": "NOT TESTED", "output": str(project / "index.html")}
    prompt = (
        "Create index.html in the current project folder. Build a polished dark task dashboard titled FlowPilot Studio, "
        "with a warm gold accent, a Task name input, an Add task button, and three initial task cards: Research, Build, Verify. "
        "Make adding a task and toggling its completion work. Use a single self contained HTML file with inline CSS and JavaScript. "
        "Do not install packages, contact external sites, modify files outside this project, or delete files. "
        "Finish by saving index.html. No questions are needed."
    )
    events, started = [], time.perf_counter()

    def app_handles():
        apps = backend.apps.search("OpenCode")
        return {w["hwnd"] for w in backend.native.windows() if any(window_matches_app(a, w) for a in apps) and not w.get("owner") and backend.native.gui.GetClassName(w["hwnd"]) != "#32770"}

    def confirm(action, reason):
        windows = {w["hwnd"]: w for w in backend.native.windows()}
        apps = backend.apps.search("OpenCode")
        is_app = action.target_hwnd in windows and any(window_matches_app(a, windows[action.target_hwnd]) for a in apps)
        if action.kind == "send_message":
            return is_app and action.args["text"] == prompt and action.args["_editor"]["name"] == "Prompt"
        if action.kind == "click":
            return is_app and action.args.get("name") in ("Home", "Add project", "Select Folder", "Cancel", "New session")
        return False

    def emit(event):
        events.append(event)
        if event["status"] in ("executing", "verified", "complete", "confirmation"):
            print(event["status"] + " · " + str(event.get("step", "")) + " · " + str(event.get("detail", ""))[:180], flush=True)

    try:
        if options.cancel_owned_picker:
            hwnd = options.cancel_owned_picker
            window = next((w for w in backend.native.windows() if w["hwnd"] == hwnd), None)
            apps = backend.apps.search("OpenCode")
            if window and any(window_matches_app(a, window) for a in apps) and backend.native.gui.GetClassName(hwnd) == "#32770":
                backend.native.focus(hwnd)
                dialog = backend.native.desktop.window(handle=hwnd).wrapper_object()
                buttons = [c for c in dialog.descendants(control_type="Button") if c.element_info.automation_id == "2"]
                if len(buttons) != 1:
                    raise RuntimeError("The owned inspection picker could not be reset safely")
                buttons[0].invoke()
                for _ in range(30):
                    if not backend.native.gui.IsWindow(hwnd):
                        break
                    time.sleep(0.1)
                backend.native.target = 0
                report["own_inspection_picker_closed"] = not backend.native.gui.IsWindow(hwnd)
        before = app_handles()
        # Prepare a known safe starting surface, without changing existing drafts.
        Engine(backend, selector).run(prepare_command("Open OpenCode"), threading.Event())
        if not any(c["name"] == "Add project" for c in backend.observe().controls):
            Engine(backend, selector, confirm).run(prepare_command("Click Home"), threading.Event())
        command = (
            f'Create folder "{project}", open OpenCode, click Add project, '
            f'fill "Folder:" with "{project}", click Select Folder, click "New session" in "Recent sessions", send "{prompt}", '
            f'wait for file "{project / "index.html"}", open "{project}", open "{project}", '
            f'and go to http://127.0.0.1:{server.server_port}/index.html'
        )
        plan = prepare_command(command)
        if not isinstance(plan, Plan):
            raise RuntimeError("The complete creation workflow did not parse deterministically")
        report["command"] = command
        results = Engine(backend, selector, confirm, emit).run(plan, threading.Event())
        page = backend.browser.page
        screenshot = fixture / "dashboard.png"
        page.screenshot(path=str(screenshot), full_page=True)
        report["screenshot"] = str(screenshot)
        text = page.locator("body").inner_text()
        report["checks"] = {
            "file_saved": (project / "index.html").is_file(),
            "title_visible": "FlowPilot Studio" in text,
            "initial_tasks_visible": all(task in text for task in ("Research", "Build", "Verify")),
            "one_opencode_window": len(app_handles() - before) <= (0 if before else 1),
        }
        field = page.get_by_role("textbox").first
        field.fill("Voice workflow verified")
        page.get_by_role("button", name="Add task", exact=True).click()
        report["checks"]["adding_a_task_works"] = page.get_by_text("Voice workflow verified", exact=True).is_visible()
        folders = []
        for window in backend.navigation.shell_factory().Windows():
            try:
                if Path(str(window.Document.Folder.Self.Path)).resolve() == project.resolve():
                    folders.append(int(window.HWND))
            except Exception:
                continue
        report["checks"]["one_folder_window"] = len(set(folders)) == 1
        report["status"] = "PASS" if all(report["checks"].values()) else "FAIL"
        report["actions"] = len(results)
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:400].replace(config.api_key, "[redacted]") if config.api_key else str(exc)[:400])
        print(report["error"], flush=True)
    finally:
        report["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        report["jev_model"] = selector.last_model
        report["phases"] = [{k: e[k] for k in ("phase", "kind", "duration_ms")} for e in events if e["status"] == "timing"]
        output = fixture / "report.json"
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(report["status"] + " · Report: " + str(output), flush=True)
        selector.close()
        backend.close()
        server.shutdown()
        server.server_close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
