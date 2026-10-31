"""End-to-end Jev verification using only explicitly bounded disposable fixtures."""

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import JevSelector
from flowpilot.parser import CommandParser
from flowpilot.platform import enable_dpi_awareness

enable_dpi_awareness()
pythoncom.CoInitialize()
config = Config.load()
fixture = config.runtime / ("live-" + str(time.time_ns()))
fixture.mkdir(parents=True)
config = replace(config, file_roots=(fixture,), runtime=fixture)
backend = WindowsBackend(config)
selector = JevSelector(config.api_key, config.model, config.confidence)
destination = fixture / "verified.txt"
events = []
command = f'Open Notepad, write "Hello World", save it to "{destination}", and close Notepad'
try:
    results = Engine(backend, selector, confirm=lambda a, r: True, emit=events.append).run(
        CommandParser().parse(command), threading.Event()
    )
    report = {
        "jev_model": selector.last_model,
        "actions_verified": len(results),
        "file_content_verified": destination.read_text(encoding="utf-8-sig").strip() == "Hello World",
        "events": events,
    }
    Path("runtime/live-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, indent=2))
finally:
    backend.close()
    selector.close()
    pythoncom.CoUninitialize()
