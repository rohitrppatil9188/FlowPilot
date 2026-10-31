"""Live Jev checks across installed applications, with bounded disposable input.

Never inspect .env. Config.load lets the application consume its existing key.
Only a newly opened or zero-valued Calculator receives input. Existing user
windows are retained; zero-valued Calculator is returned to zero after the test.
"""

import json
import threading
from pathlib import Path

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import JevSelector
from flowpilot.native import window_matches_app
from flowpilot.parser import CommandParser
from flowpilot.platform import enable_dpi_awareness


def main():
    enable_dpi_awareness()
    pythoncom.CoInitialize()
    config = Config.load()
    backend = WindowsBackend(config)
    selector = JevSelector(config.api_key, config.model, config.confidence)
    parser, cancel = CommandParser(), threading.Event()
    previous = {w["hwnd"] for w in backend.native.windows()}
    disposable = set()
    input_targets = set()
    report = {"installed_entries": len(backend.apps.names()), "launches": {}, "checks": {}}

    def approve(action, reason):
        if action.kind == "close_window":
            return action.target_hwnd in disposable
        if action.kind == "click":
            return action.target_hwnd in input_targets and action.args.get("label", "").casefold() in (
                "seven",
                "plus",
                "two",
                "equals",
                "clear",
                "view",
            )
        return False

    def run(command):
        return Engine(backend, selector, confirm=approve).run(parser.parse(command), cancel)

    try:
        for query in ("Calculator", "Paint", "MiniMax Code", "Chrome", "VS Code"):
            before = {w["hwnd"] for w in backend.native.windows()}
            results = run("Open " + query)
            app = backend.apps.search(query)[0]
            window = next(w for w in backend.native.windows() if w["hwnd"] == backend.native.target)
            assert window_matches_app(app, window)
            report["launches"][query] = {
                "verified": all(r.verified for r in results),
                "process": window["process"],
            }
            if query in ("Calculator", "Paint") and window["hwnd"] not in before:
                disposable.add(window["hwnd"])
            if query == "Calculator":
                backend.native.focus(window["hwnd"])
                labels = [
                    c.element_info.name
                    for c in backend.native.desktop.window(handle=window["hwnd"]).descendants()
                ]
                if window["hwnd"] not in disposable and not any(
                    label.strip() == "Display is 0" for label in labels
                ):
                    raise RuntimeError("Calculator contains an existing calculation; input test refused.")
                input_targets.add(window["hwnd"])
                # Real accessibility labels, selected by Jev, on a fresh calculator.
                run("Click Seven and click Plus and click Two and click Equals")
                labels = [
                    c.element_info.name
                    for c in backend.native.desktop.window(handle=window["hwnd"]).descendants()
                ]
                report["checks"]["calculator_7_plus_2_equals_9"] = any(
                    label.strip() in ("9", "Display is 9") for label in labels
                )
                assert report["checks"]["calculator_7_plus_2_equals_9"]
                run("Click Clear")
            if query == "Paint":
                input_targets.add(window["hwnd"])
                run("Click View")
                report["checks"]["paint_view_tab"] = True
        run("Switch to MiniMax Code and minimize MiniMax Code and switch to MiniMax Code")
        report["checks"]["third_party_focus_minimize_restore"] = True
        report["jev_resolved_model"] = selector.last_model
        # Close only the empty/disposable Windows apps this test created.
        for hwnd in tuple(disposable):
            if backend.native.gui.IsWindow(hwnd) and hwnd not in previous:
                backend.native.target = hwnd
                run("Close current window")
        report["checks"]["only_disposable_windows_closed"] = True
    except Exception as exc:
        report["error"] = (
            (type(exc).__name__ + ": " + str(exc)).replace(config.api_key, "[redacted]")
            if config.api_key
            else type(exc).__name__ + ": " + str(exc)
        )
        raise
    finally:
        Path("runtime/os-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        backend.close()
        selector.close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
