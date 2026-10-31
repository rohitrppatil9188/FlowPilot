"""Inspect bounded control metadata; never print field values or document bodies."""

import json
import sys
import threading

import pythoncom

from flowpilot.backend import WindowsBackend
from flowpilot.config import Config
from flowpilot.engine import Engine
from flowpilot.jev import JevSelector
from flowpilot.parser import CommandParser
from flowpilot.platform import enable_dpi_awareness

enable_dpi_awareness()
pythoncom.CoInitialize()
backend = WindowsBackend(Config.load())
selector = JevSelector(backend.config.api_key, backend.config.model, backend.config.confidence)
app = sys.argv[1]
entries = backend.apps.search(app)
allowed = {"Cancel", "Home", "New chat", "Add project", "Step 5 Preview Free"}


def confirm(action, reason):
    return action.kind == "click" and action.args.get("name") in allowed or action.kind == "keys" and action.args.get("keys") == ["esc"]


try:
    if "--current" not in sys.argv:
        Engine(backend, selector, confirm).run(CommandParser().parse('Open "' + app + '"'), threading.Event())
    if len(sys.argv) > 2 and not sys.argv[2].startswith("--"):
        Engine(backend, selector, confirm).run(CommandParser().parse(sys.argv[2]), threading.Event())
    foreground = backend.native.gui.GetForegroundWindow()
    print(json.dumps({"foreground": foreground, "class": backend.native.gui.GetClassName(foreground), "owner": backend.native.gui.GetWindow(foreground, 4)}), flush=True)
    window = backend.native.desktop.window(handle=foreground).wrapper_object()
    if "--message-status" in sys.argv:
        print(json.dumps({"matching_hi": [c.element_info.control_type for c in window.descendants()[:1200] if c.is_visible() and c.element_info.name.strip() == "hi"], "current_composer_blank": backend.messages.observed_composer(foreground) == ""}), flush=True)
    if "--screenshot" in sys.argv:
        from PIL import ImageGrab

        output = backend.config.runtime / "opencode-inspection.png"
        ImageGrab.grab(bbox=backend.native.gui.GetWindowRect(foreground), all_screens=True).save(output)
        print("Screenshot: " + str(output), flush=True)
    for control in window.descendants()[:1000]:
        try:
            kind = control.element_info.control_type
            if kind not in ("Button", "MenuItem", "ComboBox", "Edit") or not control.is_visible():
                continue
            name = control.element_info.name
            writable = None
            if kind in ("Edit", "ComboBox"):
                backend.native.check_password(control)
                value = backend.native.read_text(control)
                writable = "empty" if value == "" else "has_value" if value else "unreadable"
                if "--empty-diagnostics" in sys.argv and name == "Prompt":
                    print(json.dumps({"length": len(value) if value is not None else None, "only_whitespace": bool(value and value.isspace()), "invisible_codepoints": [ord(c) for c in value or "" if not c.isprintable() or c.isspace()]}, ensure_ascii=False), flush=True)
            read_only = None
            if writable is not None:
                try:
                    read_only = bool(control.iface_value.CurrentIsReadOnly)
                except Exception:
                    pass
            parents = []
            if name == "New session" or "--context" in sys.argv:
                ancestor = control
                for _ in range(4):
                    ancestor = ancestor.parent()
                    if ancestor.element_info.control_type in ("Window", "Document"):
                        break
                    parents.append({"name": ancestor.element_info.name[:100], "type": ancestor.element_info.control_type})
            rect = control.rectangle()
            print(json.dumps({"name": name[:100], "type": kind, "automation_id": control.element_info.automation_id, "enabled": control.is_enabled(), "value_state": writable, "read_only": read_only, "rect": [rect.left, rect.top, rect.right, rect.bottom], "parents": parents}, ensure_ascii=False), flush=True)
        except Exception:
            continue
finally:
    selector.close()
    backend.close()
    pythoncom.CoUninitialize()
