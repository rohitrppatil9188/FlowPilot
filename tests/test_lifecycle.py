import importlib
import threading
from types import SimpleNamespace

import pytest

from flowpilot.apps import InstalledApp, ShortcutMetadata
from flowpilot.models import AutomationError, Cancelled


def lifecycle_module():
    assert importlib.util.find_spec("flowpilot.lifecycle"), "Graceful lifecycle adapter is missing"
    return importlib.import_module("flowpilot.lifecycle")


def installed():
    return InstalledApp(
        "editor", "Editor", "exe", r"C:\Apps\Editor.exe",
        executable=r"C:\Apps\Editor.exe", process_names=("editor.exe",), signature="fixture",
    )


def process(pid=101, created=12.5, executable=r"C:\Apps\Editor.exe", app_id=""):
    return {"pid": pid, "create_time": created, "executable": executable,
            "name": executable.rsplit("\\", 1)[-1], "app_id": app_id}


def window(hwnd=11, pid=101, title="Editor", owner=0):
    return {"hwnd": hwnd, "pid": pid, "title": title, "process": "editor.exe",
            "app_id": "", "owner": owner, "cloaked": False}


class Desktop:
    def __init__(self, windows=(), processes=()):
        self.state = list(windows)
        self.processes = list(processes)
        self.closed = []
        self.now = 0.0
        self.on_close = self.remove
        self.gui = SimpleNamespace(PostMessage=self.post, GetWindowText=self.title)

    def windows(self):
        return [dict(record) for record in self.state]

    def title(self, hwnd):
        return next(record["title"] for record in self.state if record["hwnd"] == hwnd)

    def post(self, hwnd, message, wparam, lparam):
        assert (message, wparam, lparam) == (0x0010, 0, 0)
        self.closed.append(hwnd)
        self.on_close(hwnd)

    def remove(self, hwnd):
        pid = next(record["pid"] for record in self.state if record["hwnd"] == hwnd)
        self.state[:] = [record for record in self.state if record["hwnd"] != hwnd]
        if not any(record["pid"] == pid for record in self.state):
            self.processes[:] = [record for record in self.processes if record["pid"] != pid]

    def sleep(self, duration):
        self.now += duration

    def adapter(self):
        return lifecycle_module().AppLifecycle(
            self, process_metadata=lambda: [dict(record) for record in self.processes],
            window_pid=lambda hwnd: next(record["pid"] for record in self.state if record["hwnd"] == hwnd),
            monotonic=lambda: self.now, sleep=self.sleep, timeout=0.2, poll_interval=0.05,
        )


def test_binding_is_immutable_and_background_only_process_is_not_quit_success():
    native = Desktop(processes=[process()])
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], [])
    assert binding["app_ids"] == ("editor",)
    assert binding["windows"] == ()
    assert binding["processes"][0]["create_time"] == 12.5
    with pytest.raises(TypeError):
        binding["processes"][0]["pid"] = 999
    result = lifecycle.quit(binding, threading.Event())
    assert not result.verified
    assert "process" in result.detail.casefold()
    assert native.closed == []


def test_graceful_quit_closes_each_identity_bound_window_and_checks_process_exit():
    native = Desktop([window(), window(22, 202)], [process(), process(202)])
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], native.windows())
    result = lifecycle.quit(binding, threading.Event())
    assert result.verified
    assert native.closed == [11, 22]
    assert native.processes == []


def test_close_window_without_process_exit_reports_background_remaining():
    native = Desktop([window()], [process()])
    native.on_close = lambda hwnd: native.state.clear()
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert not result.verified
    assert "process" in result.detail.casefold()
    assert native.closed == [11]


def test_first_close_can_exit_all_same_process_windows_without_replaying_close():
    native = Desktop([window(), window(22, 101)], [process()])
    native.on_close = lambda hwnd: (native.state.clear(), native.processes.clear())
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert result.verified
    assert native.closed == [11]


def test_identity_is_rechecked_after_native_safety_check_before_dispatch():
    native = Desktop([window()], [process()])
    native.ensure_safe = lambda hwnd: native.state[0].update(title="New private document")
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert not result.verified
    assert native.closed == []


@pytest.mark.parametrize("dialog", [False, True])
def test_refused_close_or_unsaved_prompt_stops_before_second_window(dialog):
    native = Desktop([window(), window(22, 202)], [process(), process(202)])
    native.on_close = (
        lambda hwnd: native.state.append(window(33, 101, "Save changes?", owner=11))
        if dialog else None
    )
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert not result.verified
    assert native.closed == [11]
    if dialog:
        assert "dialog" in result.detail.casefold() or "prompt" in result.detail.casefold()


def test_post_failure_does_not_close_later_windows():
    native = Desktop([window(), window(22, 202)], [process(), process(202)])

    def failed(hwnd):
        raise OSError("fixture denied close")

    native.on_close = failed
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert not result.verified
    assert native.closed == [11]


def test_native_api_close_error_is_an_honest_failure_result():
    class NativeApiError(Exception):
        pass

    native = Desktop([window()], [process()])

    def failed(hwnd):
        raise NativeApiError("native API rejected close")

    native.on_close = failed
    lifecycle = native.adapter()
    result = lifecycle.quit(lifecycle.bind([installed()], native.windows()), threading.Event())
    assert not result.verified
    assert "rejected close" in result.detail


@pytest.mark.parametrize("mutation", ["recycled_pid", "recycled_hwnd", "changed_title", "new_window"])
def test_validate_refuses_changed_or_expanded_bound_identity(mutation):
    native = Desktop([window()], [process()])
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], native.windows())
    if mutation == "recycled_pid":
        native.processes[0]["create_time"] = 99.0
    elif mutation == "recycled_hwnd":
        native.state[0]["pid"] = 202
        native.processes.append(process(202))
    elif mutation == "changed_title":
        native.state[0]["title"] = "Different document"
    else:
        native.state.append(window(22, 202))
        native.processes.append(process(202))
    with pytest.raises(AutomationError, match="changed|new|identity|selection"):
        lifecycle.validate(binding)
    assert native.closed == []


def test_already_absent_is_success_only_after_fresh_process_and_window_check():
    native = Desktop()
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], [])
    assert lifecycle.quit(binding, threading.Event()).verified
    native.processes.append(process())
    with pytest.raises(AutomationError, match="new|changed|selection"):
        lifecycle.quit(binding, threading.Event())
    assert native.closed == []


@pytest.mark.parametrize("during_dispatch", [False, True])
def test_cancellation_never_dispatches_next_close(during_dispatch):
    native = Desktop([window(), window(22, 202)], [process(), process(202)])
    event = threading.Event()
    if during_dispatch:
        native.on_close = lambda hwnd: (native.remove(hwnd), event.set())
    else:
        event.set()
    lifecycle = native.adapter()
    with pytest.raises(Cancelled):
        lifecycle.quit(lifecycle.bind([installed()], native.windows()), event)
    assert native.closed == ([11] if during_dispatch else [])


def test_cancellation_during_final_identity_snapshot_prevents_close_dispatch():
    native = Desktop([window()], [process()])
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], native.windows())
    cancel = threading.Event()
    snapshots = []

    def metadata():
        snapshots.append(True)
        # Quit validation, first current snapshot, then final pre-dispatch snapshot.
        if len(snapshots) == 3:
            cancel.set()
        return [dict(record) for record in native.processes]

    lifecycle.process_metadata = metadata
    with pytest.raises(Cancelled):
        lifecycle.quit(binding, cancel)
    assert native.closed == []


def test_unrelated_same_binary_name_cannot_impersonate_trusted_executable():
    native = Desktop(processes=[process(executable=r"C:\Other\Editor.exe")])
    lifecycle = native.adapter()
    binding = lifecycle.bind([installed()], [])
    assert binding["processes"] == ()
    assert lifecycle.quit(binding, threading.Event()).verified


def test_pwa_shared_host_executable_does_not_bind_unrelated_browser_process_or_window():
    pwa = InstalledApp(
        "pwa", "Acme", "shortcut", r"C:\Apps\Acme.lnk",
        executable=r"C:\Apps\chrome.exe", process_names=("chrome.exe",),
        shortcut=ShortcutMetadata(r"C:\Apps\chrome.exe", "--app-id=acme", app_id="Chrome._crx.acme"),
    )
    native = Desktop(
        [{**window(), "process": "chrome.exe", "title": "Private browser"}],
        [process(executable=r"C:\Apps\chrome.exe")],
    )
    lifecycle = native.adapter()
    # A running shared host with no unique AUMID cannot establish PWA absence.
    with pytest.raises(AutomationError, match="identity|shared"):
        lifecycle.bind([pwa], native.windows())
    assert native.closed == []


@pytest.mark.parametrize("field", ["create_time", "executable"])
def test_matching_inaccessible_process_identity_refuses_false_absence(field):
    record = process()
    record[field] = None if field == "create_time" else ""
    native = Desktop(processes=[record])
    with pytest.raises(AutomationError, match="identity|inaccessible"):
        native.adapter().bind([installed()], [])


def test_registered_app_uses_exact_process_app_id_even_with_shared_executable():
    pwa = InstalledApp("pwa", "Acme", "appsfolder", "Chrome._crx.acme")
    native = Desktop(processes=[process(executable=r"C:\Apps\chrome.exe", app_id="Chrome._crx.acme")])
    lifecycle = native.adapter()
    binding = lifecycle.bind([pwa], [])
    assert len(binding["processes"]) == 1
    assert not lifecycle.quit(binding, threading.Event()).verified
