import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows native test")
def test_select_all_verifies_full_selection_and_repeated_command(tmp_path):
    import pythoncom

    from flowpilot.backend import WindowsBackend
    from flowpilot.config import Config
    from flowpilot.engine import Engine
    from flowpilot.jev import DeterministicSelector
    from flowpilot.models import Intent, Plan

    pythoncom.CoInitialize()
    title = f"FlowPilot Select All {time.time_ns()}"
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"), title]
    )
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(tmp_path,), runtime=tmp_path))
    target = None
    try:
        for _ in range(60):
            target = next((w for w in backend.native.windows() if w["title"] == title), None)
            if target:
                break
            time.sleep(0.05)
        assert target
        backend.native.target = target["hwnd"]
        engine = Engine(
            backend, DeterministicSelector(), confirm=lambda a, r: a.target_hwnd == target["hwnd"]
        )
        engine.run(
            Plan("fixture", (Intent("type_text", {"text": "Unicode \U0001f680\r\nsecond line"}),)),
            threading.Event(),
        )
        engine.run(Plan("Apply then select", (Intent("click", {"label": "Apply"}),)), threading.Event())
        for _ in range(2):
            result = engine.run(
                Plan("select all", (Intent("keys", {"keys": ["ctrl", "a"]}),)), threading.Event()
            )
            assert result[0].verified
            editor = backend.native.editor(target["hwnd"])
            assert backend.native.selection_all(editor) is True
        backend.native.gui.SendMessage(editor.handle, 0x00B1, 1, 2)
        assert backend.native.selection_all(editor) is False
    finally:
        backend.close()
        if target and backend.native.gui.IsWindow(target["hwnd"]):
            backend.native.gui.PostMessage(target["hwnd"], 0x0010, 0, 0)
        if process.poll() is None:
            process.wait(timeout=5)
        pythoncom.CoUninitialize()


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows native test")
def test_native_click_keyboard_mouse_scroll_and_audio(tmp_path):
    import pythoncom

    from flowpilot.backend import WindowsBackend
    from flowpilot.config import Config
    from flowpilot.engine import Engine
    from flowpilot.jev import DeterministicSelector
    from flowpilot.parser import CommandParser

    pythoncom.CoInitialize()
    title = f"FlowPilot Input Fixture {time.time_ns()}"
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "fixtures/native_window.py"), title]
    )
    backend = WindowsBackend(Config(selector="deterministic", file_roots=(tmp_path,), runtime=tmp_path))
    cancel = threading.Event()
    engine = Engine(backend, DeterministicSelector(), confirm=lambda a, r: True)
    target = None
    try:
        for _ in range(60):
            windows = backend.native.windows()
            target = next((w for w in windows if w["title"] == title), None)
            if target:
                break
            time.sleep(0.05)
        assert target
        backend.native.target = target["hwnd"]
        assert engine.run(CommandParser().parse('Write "Hello" and click Apply'), cancel)[-1].verified
        backend.native.editor(target["hwnd"]).set_focus()
        assert engine.run(CommandParser().parse("Press control a"), cancel)[0].verified
        button = next(c for c in backend.observe().controls if c["name"] == "Apply")
        x, y = (button["rect"][0] + button["rect"][2]) // 2, (button["rect"][1] + button["rect"][3]) // 2
        assert engine.run(CommandParser().parse(f"Move mouse to {x} {y}"), cancel)[0].verified
        assert engine.run(CommandParser().parse(f"Click at {x} {y}"), cancel)[0].verified
        body = "\\n".join("line " + str(i) for i in range(150))
        # Use real newlines in an immutable plan payload, avoiding voice punctuation ambiguity.
        from flowpilot.models import Intent, Plan

        engine.run(
            Plan("Scroll fixture", (Intent("type_text", {"text": body.replace("\\n", "\r\n")}),)), cancel
        )
        assert engine.run(CommandParser().parse("Scroll down 4"), cancel)[0].verified
        from pycaw.pycaw import AudioUtilities

        endpoint = AudioUtilities.GetSpeakers().EndpointVolume
        previous, muted = endpoint.GetMasterVolumeLevelScalar(), bool(endpoint.GetMute())
        try:
            assert engine.run(
                CommandParser().parse(f"Set volume to {round(previous * 100)} percent"), cancel
            )[0].verified
            assert engine.run(CommandParser().parse("Mute" if muted else "Unmute"), cancel)[0].verified
        finally:
            endpoint.SetMasterVolumeLevelScalar(previous, None)
            endpoint.SetMute(int(muted), None)
    finally:
        backend.close()
        if target and backend.native.gui.IsWindow(target["hwnd"]):
            backend.native.gui.PostMessage(target["hwnd"], 0x0010, 0, 0)
        if process.poll() is None:
            process.wait(timeout=5)
        pythoncom.CoUninitialize()
