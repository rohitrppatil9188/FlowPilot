"""Read-only, independently collected accessibility evidence for live workflows.

No actuator imports, field values, document bodies, or screenshots. Names are
retained only for structural headings and the exact requested interface labels.
"""

import argparse
import json
import time
from datetime import datetime
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--process", required=True)
    parser.add_argument("--labels", nargs="*", default=[])
    parser.add_argument("--report", required=True)
    args = parser.parse_args()

    import psutil
    import win32gui
    import win32process
    from pywinauto import Desktop

    expected = {name.casefold() for name in args.labels}
    started = time.perf_counter()
    windows = []

    def collect(hwnd, _):
        try:
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if psutil.Process(pid).name().casefold() != args.process.casefold() or not win32gui.IsWindowVisible(hwnd):
                return
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            if right <= left or bottom <= top or win32gui.GetWindowLong(hwnd, -20) & 0x08000000:
                return
            windows.append({"hwnd": hwnd, "pid": pid, "title": win32gui.GetWindowText(hwnd)[:160],
                            "foreground": win32gui.GetForegroundWindow() == hwnd})
        except (OSError, psutil.Error):
            pass

    win32gui.EnumWindows(collect, None)
    for window in windows:
        window["labels"], window["headings"] = [], []
        root = Desktop(backend="uia").window(handle=window["hwnd"]).wrapper_object()
        controls = root.descendants()
        window["descendants_observed"] = len(controls)
        for control in controls[:5000]:
            try:
                if not control.is_visible():
                    continue
                element = control.element_info.element
                if element.CurrentIsPassword:
                    continue
                role = element.GetCurrentPropertyValue(30101)
                level = element.GetCurrentPropertyValue(30173)
                heading = role == "heading" or isinstance(level, int) and 80051 <= level <= 80059
                name = control.element_info.name
                if heading:
                    window["headings"].append(name[:160])
                if name.casefold() not in expected:
                    continue
                record = {"name": name, "type": control.element_info.control_type,
                          "enabled": bool(control.is_enabled()), "aria_role": str(role)[:50]}
                try:
                    record["selected"] = bool(control.iface_selection_item.CurrentIsSelected)
                except Exception:
                    pass
                props = element.GetCurrentPropertyValue(30102)
                if isinstance(props, str):
                    record["aria_state"] = [part for part in props.split(";")
                                            if part.startswith(("current=", "selected=", "expanded="))]
                window["labels"].append(record)
            except Exception:
                pass
    report = {"collected_at": datetime.now().astimezone().isoformat(),
              "observer": "independent Win32 and UIA; read only", "process": args.process,
              "duration_ms": round((time.perf_counter() - started) * 1000, 2), "windows": windows}
    output = Path(args.report)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
