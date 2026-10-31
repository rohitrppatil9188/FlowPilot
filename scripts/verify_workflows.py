"""Observed real workflows and window-count regressions, never user-document cleanup."""

import argparse
import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command, resolve_command
from flowpilot.config import Config
from flowpilot.engine import Engine, GoalRunner
from flowpilot.jev import JevSelector
from flowpilot.native import window_matches_app
from flowpilot.platform import enable_dpi_awareness


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--duplicates", action="store_true")
    parser.add_argument("--inspect", action="store_true")
    options = parser.parse_args()
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    loaded = Config.load()  # Consume configured credentials without displaying them.
    fixture = loaded.runtime / ("workflows-" + str(time.time_ns()))
    fixture.mkdir(parents=True)
    config = replace(loaded, file_roots=(fixture,), runtime=fixture)
    backend = WindowsBackend(config)
    selector = JevSelector(config.api_key, config.model, config.confidence)
    report = {"cases": [], "fixture": str(fixture), "live_speech": "NOT TESTED"}

    def run(name, command, check):
        events, started = [], time.perf_counter()
        record = {"case": name}
        try:
            prepared = resolve_command(prepare_command(command), backend.apps)
            runner = Engine if hasattr(prepared, "steps") else GoalRunner
            results = runner(backend, selector, emit=events.append).run(prepared, threading.Event())
            checks = check()
            record.update(status="PASS" if all(checks.values()) else "FAIL", actions=len(results), checks=checks)
        except Exception as exc:
            record.update(status="FAIL", error_type=type(exc).__name__)
            if type(exc).__name__ == "SelectionError":
                record["error"] = str(exc)[:300]
        record["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        record["phases"] = [
            {key: event[key] for key in ("phase", "kind", "duration_ms")}
            for event in events if event["status"] == "timing"
        ]
        report["cases"].append(record)
        print(json.dumps({k: v for k, v in record.items() if k != "phases"}), flush=True)

    def folder_handles(path):
        result = set()
        for window in backend.navigation.shell_factory().Windows():
            try:
                if Path(str(window.Document.Folder.Self.Path)).resolve() == path.resolve():
                    result.add(int(window.HWND))
            except Exception:
                continue
        return result

    try:
        if options.duplicates:
            folder = fixture / "Research"
            run(
                "Create and open the same folder three times",
                f'Create folder "{folder}", open "{folder}", open "{folder}", and open "{folder}"',
                lambda: {"folder_exists": folder.is_dir(), "exactly_one_folder_window": len(folder_handles(folder)) == 1},
            )
            report["matching_folder_windows"] = len(folder_handles(folder))
            for name in ("OpenCode", "ChatGPT", "Obsidian", "Google Chrome"):
                matches = backend.apps.search(name)
                if len(matches) != 1:
                    report["cases"].append({"case": name + " reuse", "status": "NOT TESTED"})
                    continue
                app = matches[0]

                def handles(app=app):
                    return {w["hwnd"] for w in backend.native.windows() if window_matches_app(app, w) and not w.get("owner") and not w.get("cloaked")}

                before = handles()
                run(
                    name + " three opens reuse the app window",
                    f'Open "{name}", open "{name}", and open "{name}"',
                    lambda: {"window_ready": backend.native.window_ready(backend.native.target), "no_extra_window": len(handles() - before) <= (0 if before else 1)},
                )
                report[name + "_new_windows"] = len(handles() - before)
        if options.inspect:
            for name in ("OpenCode", "ChatGPT"):
                entries = backend.apps.search(name)
                print(json.dumps({"app": name, "entries": [{"name": a.name, "kind": a.kind, "target": a.target, "executable": a.executable, "shortcut_target": a.shortcut.target if a.shortcut else ""} for a in entries]}), flush=True)
                for window in backend.native.windows():
                    if any(window_matches_app(app, window) for app in entries) and not window.get("owner"):
                        backend.native.target = window["hwnd"]
                        backend.native.focus(window["hwnd"])
                        observation = backend.observe()
                        print(json.dumps({"app": name, "controls": [c for c in observation.controls if c["type"] != "Document"]}, ensure_ascii=False), flush=True)
        report["jev_model"] = selector.last_model
        output = fixture / "report.json"
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("Report: " + str(output), flush=True)
    finally:
        selector.close()
        backend.browser.close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
