import tkinter as tk

from flowpilot.config import Config
from flowpilot.ui import Palette


def test_hidden_bar_shows_command_errors_without_resubmitting(tk_root):
    root = tk.Toplevel(tk_root)
    app = Palette(root, Config(), start_worker=False, register_hotkeys=False)
    try:
        app.hide()
        app.consume({"status": "error", "detail": "Application is not installed"})
        root.update_idletasks()
        assert root.state() == "normal"
        assert "not installed" in app.status.get()
        assert app.jobs.empty()
    finally:
        app.close()


def test_planner_phase_timing_does_not_require_an_action_kind(tk_root):
    app = Palette(tk.Toplevel(tk_root), Config(), start_worker=False, register_hotkeys=False)
    try:
        app.consume({"status": "timing", "phase": "planner", "duration_ms": 42})
        assert "planner" in app.log.get("1.0", "end")
        assert app.jobs.empty()
    finally:
        app.close()


def test_worker_failure_keeps_error_and_details_visible(tk_root):
    app = Palette(tk.Toplevel(tk_root), Config(), start_worker=False, register_hotkeys=False)
    try:
        app.hide()
        app.consume({"status": "error", "detail": "Owned initialization failure"})
        app.consume({"status": "worker_failed"})
        app.root.update()
        assert app.root.state() == "normal" and app.unavailable
        assert "initialization failure" in app.status.get()
        assert app.run_button.cget("state") == "disabled"
        assert app.jobs.empty()
        app.consume({"status": "idle"})
        assert app.unavailable and app.run_button.cget("state") == "disabled"
    finally:
        app.close()


def test_idle_restores_bar_without_claiming_unverified_work_complete(tk_root):
    app = Palette(tk.Toplevel(tk_root), Config(), start_worker=False, register_hotkeys=False)
    try:
        app.busy = True
        app.hide()
        app.status.set("Working on your desktop goal")
        app.consume({"status": "idle"})
        app.root.update()
        assert app.root.state() == "normal" and not app.busy
        assert "Complete" not in app.status.get()
        assert app.jobs.empty()
    finally:
        app.close()


def test_read_only_health_inspects_busy_bar_without_touching_task_or_draft(tk_root):
    from flowpilot.planner_bridge import PlannerJob

    app = Palette(tk.Toplevel(tk_root), Config(planner_provider="antigravity"),
                  start_worker=False, register_hotkeys=False)
    try:
        app.entry.set_text("An unsubmitted owned draft")
        app.busy = True
        app.hide()
        original_status = app.status.get()
        request = PlannerJob({"op": "health"})
        app.consume({"status": "planner_request", "job": request})
        response = request.response.get_nowait()
        assert response["status"] == "health" and response["busy"]
        assert response["provider"] == "antigravity"
        assert response["draft_characters"] == len(app.entry.get())
        assert response["bar"] == "withdrawn"
        assert app.busy and app.root.state() == "withdrawn" and app.jobs.empty()
        assert app.status.get() == original_status
        assert "An unsubmitted owned draft" not in str(response)
    finally:
        app.close()
