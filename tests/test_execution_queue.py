import importlib
import threading
import tkinter as tk

import pytest

from flowpilot.config import Config
from flowpilot.models import Cancelled
from flowpilot.ui import Palette


def control():
    module = importlib.import_module("flowpilot.execution_control")
    return module.ExecutionControl()


def test_capture_is_acknowledged_only_at_safe_boundary_and_blocks_next_action():
    gate = control()
    gate.request_capture()
    finished = threading.Event()
    thread = threading.Thread(target=lambda: (gate.checkpoint(), finished.set()))
    thread.start()
    try:
        assert gate.capture_ready.wait(1)
        assert not finished.is_set()
        gate.release_capture()
        assert finished.wait(1)
    finally:
        gate.set()
        thread.join(1)


def test_cancel_releases_a_capture_wait_without_executing_next_action():
    gate = control()
    gate.request_capture()
    errors = []
    def wait():
        try:
            gate.checkpoint()
        except Cancelled:
            errors.append("cancelled")
    thread = threading.Thread(target=wait)
    thread.start()
    assert gate.capture_ready.wait(1)
    gate.set()
    thread.join(1)
    assert errors == ["cancelled"] and not thread.is_alive()


def test_native_wait_does_not_claim_a_safe_input_boundary():
    gate = control()
    gate.request_capture()
    assert not gate.wait(0)
    assert not gate.capture_ready.is_set()
    gate.release_capture()


@pytest.fixture
def palette(tk_root):
    app = Palette(tk.Toplevel(tk_root), Config(selector="deterministic"), start_worker=False, register_hotkeys=False)
    # The real app enters its event loop before receiving a task or hotkey.
    app.root.update()
    yield app
    if not app.closed:
        app.close()


def test_busy_submission_queues_fifo_and_inherits_completed_target(palette):
    palette.entry.set_text("Wait 2 seconds")
    palette.submit()
    palette.jobs.get_nowait()
    for text in ("Open Obsidian", "Open This PC"):
        palette.cancel.request_capture()
        palette.cancel.capture_ready.set()  # No worker in this UI unit fixture.
        palette.entry.configure(state="normal")
        palette.entry.set_text(text)
        palette.submit()
    assert palette.jobs.empty() and len(palette.queued) == 2
    palette.consume({"status": "idle", "target": 55})
    plan, target = palette.jobs.get_nowait()
    assert plan.command == "Open Obsidian" and target == 55
    palette.consume({"status": "idle", "target": 66})
    plan, target = palette.jobs.get_nowait()
    assert plan.command == "Open This PC" and target == 66


def test_error_or_cancel_clears_dependent_queued_work(palette):
    palette.busy = True
    palette.cancel.request_capture()
    palette.cancel.capture_ready.set()
    palette.entry.set_text("Open This PC")
    palette.submit()
    assert len(palette.queued) == 1
    palette.consume({"status": "error", "detail": "Unverified action"})
    palette.consume({"status": "idle"})
    assert not palette.queued and palette.jobs.empty()
    palette.cancel_command()
    assert not palette.cancel.capture_requested.is_set()


def test_busy_summon_does_not_focus_input_until_worker_acknowledges(palette, monkeypatch):
    palette.busy = True
    palette.hide()
    monkeypatch.setattr(palette, "external_foreground", lambda: 999)
    palette.consume({"status": "summon", "dictate": False})
    assert palette.capture_waiting
    assert not palette.entry.has_focus()
    palette.cancel.capture_ready.set()
    palette.poll()
    # Restoring a native window delivers Map/focus events, not just idle layout.
    palette.root.update()
    assert palette.entry.has_focus()
    assert palette.run_button.cget("text") == "Queue ↵"
