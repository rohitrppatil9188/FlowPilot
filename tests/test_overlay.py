import sys
import threading
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from flowpilot.config import Config
from flowpilot.goals import GoalContext
from flowpilot.hotkeys import Hotkeys
from flowpilot.models import Action
from flowpilot.ui import Palette


@pytest.fixture
def overlay(tk_root, monkeypatch):
    palettes = []
    # Exercise the real input/queue UI while avoiding desktop automation and hotkeys.
    monkeypatch.setattr(Palette, "work", lambda self: None)
    monkeypatch.setattr(Hotkeys, "start", lambda self: None)

    def make(*, auto_submit=True, start_worker=False, register_hotkeys=False, dictate_on_summon=True):
        values = vars(Config(selector="deterministic")).copy()
        values.update(
            auto_submit=auto_submit, wispr_hotkey="ctrl+win+space", dictate_on_summon=dictate_on_summon
        )
        root = tk.Toplevel(tk_root)
        app = Palette(
            root, SimpleNamespace(**values), start_worker=start_worker, register_hotkeys=register_hotkeys
        )
        palettes.append(app)
        root.update()
        return app

    yield make
    for app in palettes:
        if not app.closed:
            app.close()
    tk_root.update()


def put_text(app, value):
    app.entry.set_text(value)
    app.root.after(40, app.root.quit)
    app.root.mainloop()


def test_overlay_fits_target_monitor_without_large_history(overlay, monkeypatch):
    monkeypatch.setattr(Palette, "work_area", lambda self: (100, 40, 800, 680), raising=False)
    app = overlay()
    assert app.root.winfo_width() <= 700
    assert app.root.winfo_height() <= app.px(110)
    assert abs(2 * app.root.winfo_x() + app.root.winfo_width() - 900) <= 1
    assert 40 <= app.root.winfo_y() <= 40 + app.px(20)
    assert app.root.overrideredirect()
    assert app.entry.winfo_height() >= round(app.entry.winfo_fpixels("18p"))
    assert app.log.winfo_toplevel() is not app.root
    assert app.log.winfo_toplevel().state() == "withdrawn"


def test_escape_hides_idle_overlay_and_shortcut_resummons_it(overlay, monkeypatch):
    app = overlay()
    app.target = 321
    app.entry.focus_force()
    app.root.update()
    app.entry.event_generate("<Escape>")
    app.root.after(40, app.root.quit)
    app.root.mainloop()
    assert app.root.state() == "withdrawn"
    assert not app.closed
    assert not app.cancel.is_set()
    monkeypatch.setattr(app, "external_foreground", lambda: 0)
    app.consume({"status": "summon"})
    app.root.update()
    assert app.root.state() == "normal"
    assert app.entry.has_focus()
    assert app.target == 321


def test_window_close_hides_instead_of_stopping_shortcut_listener(overlay):
    app = overlay()
    app.root.tk.call(app.root.protocol("WM_DELETE_WINDOW"))
    app.root.update()
    assert not app.closed
    assert app.root.state() == "withdrawn"
    assert app.jobs.empty()


def test_submission_yields_overlay_before_queueing_native_work(overlay):
    app = overlay()
    app.target = 456
    app.help()
    put_text(app, "Wait 1 second")
    app.submit()
    plan, target = app.jobs.get_nowait()
    assert isinstance(plan, GoalContext)
    assert plan.command == "Wait 1 second"
    assert target == 456
    assert app.root.state() == "withdrawn"
    assert app.details_window.state() == "withdrawn"
    assert not app.root.attributes("-topmost")
    assert not app.entry.get().strip()


def test_completed_text_auto_submits_after_stability_delay(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False, raising=False)
    put_text(app, "Open Notepad")
    clock[0] = 0.79
    app.poll()
    assert app.jobs.empty()
    clock[0] = 0.81
    app.poll()
    assert not app.jobs.empty()
    plan, _ = app.jobs.get_nowait()
    assert plan.command == "Open Notepad"
    assert app.busy
    app.consume({"status": "idle"})
    clock[0] = 5.0
    app.poll()
    assert app.jobs.empty()


def test_sentence_final_punctuation_submits_sooner(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False, raising=False)
    put_text(app, "Go to D drive.")
    clock[0] = 0.47
    app.poll()
    assert app.jobs.empty()
    clock[0] = 0.49
    app.poll()
    assert not app.jobs.empty()
    assert app.jobs.get_nowait()[0].command == "Go to D drive."


def test_normal_startup_keeps_paused_drafts_visible_until_explicit_enter(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(auto_submit=Config().auto_submit, start_worker=True)
    for at, text in ((0.0, "Open Workbench"), (3.0, "Open Workbench and go to Usage"),
                     (65.0, "Open Workbench and go to Usage Stats and then go to General")):
        clock[0] = at
        put_text(app, text)
        clock[0] = at + 2.0
        app.poll()
        assert app.root.state() == "normal"
        assert app.jobs.empty()
        assert app.entry.get() == text
    clock[0] = 300.0
    app.poll()
    assert app.root.state() == "normal" and app.jobs.empty()
    assert "Enter to run" in app.hint.cget("text")
    app.entry.event_generate("<Return>")
    app.root.after(40, app.root.quit)
    app.root.mainloop()
    assert app.jobs.get_nowait()[0].command == text
    assert app.jobs.empty()
    assert app.root.state() == "withdrawn"


def test_editing_restarts_stability_delay(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False, raising=False)
    put_text(app, "Open Notepad")
    clock[0] = 0.75
    put_text(app, "Open Notepad and wait 2 seconds")
    clock[0] = 1.1
    app.poll()
    assert app.jobs.empty()
    clock[0] = 1.8
    app.poll()
    assert not app.jobs.empty()
    plan, _ = app.jobs.get_nowait()
    assert isinstance(plan, GoalContext)
    assert plan.command == "Open Notepad and wait 2 seconds"


def test_auto_submit_waits_for_a_complete_parseable_command(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False, raising=False)
    put_text(app, 'Write "hello')
    clock[0] = 1.1
    app.poll()
    assert app.jobs.empty()
    assert "quote" in app.status.get().lower()
    first_log = app.log.get("1.0", "end")
    app.poll()
    assert app.log.get("1.0", "end") == first_log
    put_text(app, 'Write "hello"')
    clock[0] = 2.2
    app.poll()
    assert not app.jobs.empty()
    plan, _ = app.jobs.get_nowait()
    assert isinstance(plan, GoalContext)
    assert plan.command == 'Write "hello"'
    assert plan.payloads == ("hello",)


def test_auto_submit_waits_until_dictation_modifiers_are_released(overlay, monkeypatch):
    clock = [0.0]
    held = [True]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: held[0], raising=False)
    put_text(app, "Open Notepad")
    clock[0] = 1.1
    app.poll()
    assert app.jobs.empty()
    held[0] = False
    clock[0] = 1.2
    app.poll()
    assert app.jobs.empty()
    clock[0] = 2.2
    app.poll()
    assert not app.jobs.empty()
    assert app.jobs.get_nowait()[0].command == "Open Notepad"


@pytest.mark.parametrize("auto_submit,start_worker", [(False, True), (True, False)])
def test_auto_execution_can_be_disabled_without_disabling_enter(
    overlay, monkeypatch, auto_submit, start_worker
):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(auto_submit=auto_submit, start_worker=start_worker)
    put_text(app, "Open Notepad")
    clock[0] = 2.0
    app.poll()
    assert app.jobs.empty()
    app.entry.focus_force()
    app.root.update()
    app.entry.event_generate("<Return>")
    app.root.after(40, app.root.quit)
    app.root.mainloop()
    assert app.jobs.get_nowait()[0].command == "Open Notepad"


def confirmation_request():
    return {
        "action": Action("delete-1", "delete", {"path": "Documents/example.txt"}, "Recycle example.txt"),
        "reason": "Review this file before deletion.",
        "done": threading.Event(),
        "approved": False,
    }


def test_default_review_uses_discovered_target_without_label_name_json(overlay):
    app = overlay()
    request = confirmation_request()
    request["action"] = Action("chosen", "click", {"label": "Planning board", "name": "Planning board",
        "type": "Button", "_title": "Unfamiliar Workbench"}, "Click the discovered control", 10)
    app.consume({"status": "confirm_request", "request": request})
    app.root.update()
    content = "\n".join(child.get("1.0", "end") for child in app.confirm_window.winfo_children() if isinstance(child, tk.Text))
    assert "Planning board" in content and "Unfamiliar Workbench" in content
    assert '"label"' not in content and '"name"' not in content
    app.finish_confirmation(False)


def test_confirmation_defaults_to_cancel_and_global_cancel_remains_responsive(overlay):
    app = overlay()
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    app.root.update()
    assert not request["done"].is_set()
    assert not request["approved"]
    focused = app.confirm_window.focus_get()
    assert isinstance(focused, tk.Button)
    assert focused.cget("text") == "Cancel"
    app.consume({"status": "cancel_hotkey"})
    assert request["done"].is_set()
    assert not request["approved"]
    assert app.confirm_window is None
    assert app.cancel.is_set()


def test_full_error_is_visible_in_details_with_a_useful_compact_status(overlay):
    app = overlay()
    app.consume({"status": "error", "detail": "Target window disappeared before input."})
    assert "window disappeared" in app.status.get()
    app.details()
    app.root.update()
    assert app.details_window.state() == "normal"
    assert "Target window disappeared before input." in app.log.get("1.0", "end")


def test_enter_on_confirmation_rejects_the_action(overlay):
    app = overlay()
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    app.root.update()
    app.confirm_window.focus_get().event_generate("<Return>")
    app.root.update()
    assert request["done"].is_set()
    assert not request["approved"]
    assert app.confirm_window is None


def test_approval_yields_dialog_and_preserves_exact_request(overlay):
    app = overlay()
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    app.root.update()
    approve = next(
        child
        for frame in app.confirm_window.winfo_children()
        for child in frame.winfo_children()
        if isinstance(child, tk.Button) and child.cget("text") == "Approve this action"
    )
    assert approve.winfo_ismapped()
    approve.invoke()
    assert request["done"].is_set()
    assert request["approved"]
    assert request["action"].args["path"] == "Documents/example.txt"
    assert app.confirm_window is None
    assert app.root.state() == "withdrawn"


def test_summon_remembers_external_target_and_does_not_change_it_while_running(overlay, monkeypatch):
    app = overlay()
    monkeypatch.setattr(app, "external_foreground", lambda: 789)
    app.consume({"status": "summon"})
    assert app.target == 789
    app.busy = True
    monkeypatch.setattr(app, "external_foreground", lambda: 999)
    app.consume({"status": "summon"})
    assert app.target == 789
    assert not app.root.attributes("-topmost")


def test_mic_shows_honest_wispr_dispatch_status(overlay, monkeypatch):
    app = overlay()

    class Bridge:
        def toggle(self, hotkey):
            assert hotkey == "ctrl+win+space"
            return "Wispr shortcut sent · check Wispr's indicator"

    monkeypatch.setitem(sys.modules, "flowpilot.wispr", SimpleNamespace(WisprBridge=Bridge))
    app.mic_button.invoke()
    assert "shortcut sent" in app.status.get()
    assert "shortcut sent" in app.log.get("1.0", "end")
    assert "recording" not in app.status.get().lower()
    assert app.entry.has_focus()


def test_armed_provider_delivery_submits_one_complete_command_without_pause_timer(overlay, monkeypatch):
    app = overlay(auto_submit=False)
    monkeypatch.setattr(app.entry, "has_focus", lambda: True)
    app.wispr = SimpleNamespace(sources=lambda: {20: 100.0}, toggle=lambda hotkey: "Shortcut sent")
    app.toggle_dictation()
    app.entry.set_text("Open Owned unfamiliar app and go to Alpha")
    event = {"field": app.entry.hwnd, "owner": 20, "before": "", "text": app.entry.get()}
    assert hasattr(app, "dictation_delivered"), "GUI finished-dictation delivery integration is missing"
    app.dictation_delivered(event)
    assert app.busy and app.jobs.qsize() == 1 and app.entry.get() == ""
    app.dictation_delivered(event)
    assert app.jobs.qsize() == 1


def test_unrelated_paste_or_cancel_preserves_new_draft(overlay, monkeypatch):
    for cancel in (False, True):
        app = overlay(auto_submit=False)
        monkeypatch.setattr(app.entry, "has_focus", lambda: True)
        app.wispr = SimpleNamespace(sources=lambda: {20: 100.0}, toggle=lambda hotkey: "Shortcut sent")
        app.toggle_dictation()
        if cancel:
            app.cancel_command()
        app.entry.set_text("Open Owned unfamiliar app")
        assert hasattr(app, "dictation_delivered"), "GUI finished-dictation delivery integration is missing"
        app.dictation_delivered({"field": app.entry.hwnd, "owner": 20 if cancel else 30,
                                "before": "", "text": app.entry.get()})
        assert not app.busy and app.jobs.empty() and app.entry.get() == "Open Owned unfamiliar app"


@pytest.mark.parametrize(
    "register_hotkeys,dictate_on_summon,expected",
    [(True, True, True), (False, True, False), (True, False, False)],
)
def test_shortcut_summon_dispatches_wispr_only_in_enabled_hotkey_mode(
    overlay, monkeypatch, register_hotkeys, dictate_on_summon, expected
):
    app = overlay(register_hotkeys=register_hotkeys, dictate_on_summon=dictate_on_summon)

    class Bridge:
        def toggle(self, hotkey):
            assert hotkey == "ctrl+win+space"
            return "Wispr shortcut dispatched"

    monkeypatch.setitem(sys.modules, "flowpilot.wispr", SimpleNamespace(WisprBridge=Bridge))
    monkeypatch.setattr(app, "external_foreground", lambda: 0)
    app.hide()
    app.consume({"status": "summon"})
    app.root.update()
    assert app.entry.has_focus()
    assert "dispatched" not in app.status.get()
    app.root.after(180, app.root.quit)
    app.root.mainloop()
    assert ("dispatched" in app.status.get()) == expected


def test_hiding_before_delayed_summon_prevents_wispr_dispatch(overlay, monkeypatch):
    app = overlay(register_hotkeys=True)

    class Bridge:
        def toggle(self, hotkey):
            return "Wispr shortcut dispatched"

    monkeypatch.setitem(sys.modules, "flowpilot.wispr", SimpleNamespace(WisprBridge=Bridge))
    monkeypatch.setattr(app, "external_foreground", lambda: 0)
    app.consume({"status": "summon"})
    app.hide()
    app.root.after(180, app.root.quit)
    app.root.mainloop()
    assert "dispatched" not in app.log.get("1.0", "end")


def test_cancel_during_auto_run_delay_prevents_execution_until_new_input(overlay, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    app = overlay(start_worker=True)
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False)
    put_text(app, "Open Calculator")
    app.cancel_command()
    clock[0] = 2.0
    app.poll()
    assert app.jobs.empty()
    put_text(app, "Open Paint")
    clock[0] = 3.1
    app.poll()
    assert app.jobs.get_nowait()[0].command == "Open Paint"


def test_summon_dictation_waits_for_all_shortcut_modifiers(overlay, monkeypatch):
    app = overlay(register_hotkeys=True)
    held = [True]
    calls = []
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: held[0])
    monkeypatch.setattr(app, "toggle_dictation", lambda: calls.append("sent"))
    app.dictate_when_summoned()
    assert not calls
    assert app.summon_dictation_after is not None
    held[0] = False
    app.root.after(130, app.root.quit)
    app.root.mainloop()
    assert calls == ["sent"]


def test_voice_confirmation_accepts_only_the_explicit_approval_phrase(overlay):
    app = overlay()
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    app.confirmation_input.set_text("yes")
    app.submit_voice_confirmation()
    assert not request["done"].is_set()
    app.confirmation_input.set_text("Approve this action.")
    app.submit_voice_confirmation()
    assert request["done"].is_set() and request["approved"]


def test_voice_confirmation_cancel_never_approves(overlay):
    app = overlay()
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    app.confirmation_input.set_text("cancel")
    app.submit_voice_confirmation()
    assert request["done"].is_set() and not request["approved"]


def test_summoning_during_confirmation_targets_approval_input(overlay, monkeypatch):
    app = overlay(register_hotkeys=True)
    request = confirmation_request()
    app.consume({"status": "confirm_request", "request": request})
    calls = []
    monkeypatch.setattr(app, "dictation_modifiers_held", lambda: False)
    monkeypatch.setattr(app, "toggle_dictation", lambda: calls.append("sent"))
    app.consume({"status": "summon"})
    app.root.update()
    assert app.confirmation_input.has_focus()
    app.root.after(190, app.root.quit)
    app.root.mainloop()
    assert calls == ["sent"]


def test_wispr_toolbar_cannot_replace_the_desktop_target(monkeypatch):
    import os

    import win32process

    import flowpilot.native as native

    monkeypatch.setattr(Palette, "foreground", lambda: 123)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, os.getpid() + 100))
    monkeypatch.setattr(native, "process_name", lambda hwnd: "Wispr Flow.exe")
    assert Palette.external_foreground() == 0


def test_bar_controls_and_status_have_accessible_windows_names(overlay):
    import win32gui
    from pywinauto import Desktop

    app = overlay()
    hwnd = win32gui.GetAncestor(app.root.winfo_id(), 2)
    window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    names = {control.element_info.name for control in window.descendants(control_type="Button")}
    assert {"Mic", "Run ↵", "Cancel", "Details", "×"} <= names
    app.status.set("Ready for dictation")
    assert win32gui.GetWindowText(app.status_label.winfo_id()) == "Ready for dictation"


def test_second_launch_restores_the_real_hidden_tk_client(overlay, tmp_path):
    import uuid

    from flowpilot.instance import DesktopInstance

    app = overlay()
    app.hide()
    with DesktopInstance("FlowPilot-test-" + uuid.uuid4().hex, tmp_path / "instance.json") as instance:
        assert instance.activate()
        app.root.after(40, app.root.quit)
        app.root.mainloop()
        assert app.root.state() == "normal"
        assert app.entry.winfo_ismapped()
        assert app.entry.has_focus()


def test_details_restores_an_iconified_window(overlay):
    import win32gui

    app = overlay()
    app.details()
    app.root.update()
    hwnd = win32gui.GetAncestor(app.details_window.winfo_id(), 2)
    win32gui.ShowWindow(hwnd, 6)
    app.details()
    app.root.update()
    assert not win32gui.IsIconic(hwnd)
