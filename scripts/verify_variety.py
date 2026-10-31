"""Distinct real tasks; reuse current apps and files instead of recreating projects."""

import argparse
import json
import threading
import time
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
    parser.add_argument("--send-hi", action="store_true")
    parser.add_argument("--navigation", action="store_true")
    parser.add_argument("--image")
    parser.add_argument("--f-drive", action="store_true")
    options = parser.parse_args()
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    config = Config.load()
    backend = WindowsBackend(config)
    selector = JevSelector(config.api_key, config.model, config.confidence)
    report = {"cases": [], "live_speech": "NOT TESTED"}

    def confirm(action, reason):
        if not options.send_hi or action.kind != "send_message" or action.args.get("text") != "hi":
            return False
        window = next((w for w in backend.native.windows() if w["hwnd"] == action.target_hwnd), None)
        if not window or not any(window_matches_app(a, window) for a in backend.apps.search("OpenCode")):
            return False
        # Submit only in the test project; never replace or send an existing user's draft.
        return action.args["_editor"]["name"] == "Prompt" and any(c["name"] == "V Voice Studio" for c in backend.observe().controls)

    def run(name, command, check=None):
        record, events, start = {"case": name}, [], time.perf_counter()
        def emit(event):
            events.append(event)
            if event["status"] in ("executing", "verified", "complete"):
                print(event["status"] + " · " + str(event.get("detail", ""))[:150], flush=True)
        try:
            plan = resolve_command(prepare_command(command), backend.apps)
            runner = Engine if hasattr(plan, "steps") else GoalRunner
            results = runner(backend, selector, confirm, emit).run(plan, threading.Event())
            checks = check() if check else {"all_actions_verified": all(r.verified for r in results)}
            record.update(status="PASS" if all(checks.values()) else "FAIL", checks=checks, actions=len(results))
        except Exception as exc:
            message = str(exc).replace(config.api_key, "[redacted]") if config.api_key else str(exc)
            record.update(status="FAIL", error_type=type(exc).__name__, error=message[:400])
        record["duration_ms"] = round((time.perf_counter() - start) * 1000, 1)
        record["verified_steps"] = sum(e["status"] == "verified" for e in events)
        report["cases"].append(record)
        print(json.dumps(record), flush=True)

    try:
        if options.send_hi:
            run("One hi in the existing OpenCode test session", 'Open OpenCode, send "hi"')
        if options.navigation:
            run("Obsidian and This PC navigation in one sequence", "Open Obsidian, maximize Obsidian, restore Obsidian, open This PC, go to Downloads, go to Pictures, and switch to Obsidian")
        if options.f_drive:
            run("Discover and open an existing F-drive screenshot without a supplied path", "Open This PC, find screenshots on F drive, and open a screenshot in that folder")
        if options.image:
            image = Path(options.image).resolve(strict=True)
            run("Open an existing image after folder navigation", f'Open This PC, open "{image.parent}", and open "{image}"')
        report["jev_model"] = selector.last_model
        output = config.runtime / ("variety-" + str(time.time_ns()) + ".json")
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("Report: " + str(output), flush=True)
    finally:
        selector.close()
        backend.close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
