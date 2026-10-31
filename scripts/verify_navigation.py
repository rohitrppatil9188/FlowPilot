"""Live installed-app and read-only Explorer checks using the configured Jev key.

No messages, documents, settings, or file contents are changed. Keep the opened
apps for the user to inspect. Credentials are consumed by Config, never displayed.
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
    report = {"launches": {}, "navigation": {}}
    parser, cancel = CommandParser(), threading.Event()
    try:
        engine = Engine(backend, selector)
        for query in ("Obsidian", "ChatGPT desktop app"):
            selected = backend.apps.search(query)
            if len(selected) != 1:
                raise RuntimeError("Expected one installed application for " + query)
            results = engine.run(parser.parse("Open " + query), cancel)
            window = next(w for w in backend.native.windows() if w["hwnd"] == backend.native.target)
            assert all(result.verified for result in results) and window_matches_app(selected[0], window)
            report["launches"][query] = {
                "verified": True,
                "registered_name": selected[0].name,
                "window_title": window["title"],
                "process": window["process"],
            }
        for command in (
            "Open This PC",
            f'Open "{Path.home()}"',
            f'Navigate to "{Path(__file__).resolve().parents[1]}"',
            f'Open "{Path.home().anchor}"',
        ):
            results = engine.run(parser.parse(command), cancel)
            report["navigation"][command] = all(result.verified for result in results)
        report["jev_resolved_model"] = selector.last_model
    except Exception as exc:
        message = type(exc).__name__ + ": " + str(exc)
        report["error"] = message.replace(config.api_key, "[redacted]") if config.api_key else message
        raise
    finally:
        Path("runtime/navigation-verification.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, indent=2), flush=True)
        backend.close()
        selector.close()
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    main()
