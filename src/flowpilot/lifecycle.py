"""Graceful application shutdown with fresh window and process identity receipts.

Only WM_CLOSE is dispatched. Process inspection is read-only; a surviving process
is a failed postcondition, never permission to terminate it or approve a dialog.
"""

import ctypes
import math
import ntpath
import time
from collections.abc import Mapping
from types import MappingProxyType

from .apps import InstalledApp
from .models import AutomationError, Cancelled, Result
from .native import window_matches_app

_SHARED_HOSTS = {"chrome.exe", "msedge.exe", "explorer.exe"}


def _registered(app):
    return app.target if app.kind == "appsfolder" else getattr(app.shortcut, "app_id", "")


def _path(value):
    return ntpath.normcase(ntpath.normpath(value)) if value else ""


def _trusted_executable(app):
    executable = app.executable or (app.target if app.kind == "exe" else getattr(app.shortcut, "target", ""))
    arguments = app.shortcut.arguments if app.shortcut else app.arguments
    if "._crx." in _registered(app).casefold():
        return ""
    if ntpath.basename(executable).casefold() in _SHARED_HOSTS and arguments:
        return ""
    return _path(executable) if executable and ntpath.isabs(executable) else ""


def _process_app_id(pid):
    """Read an AUMID when Windows exposes one; ordinary Win32 apps have none."""
    from ctypes import wintypes

    import win32api

    try:
        handle = win32api.OpenProcess(0x1000, False, pid)
    except Exception as exc:
        raise AutomationError("Cannot access application process identity with these permissions.") from exc
    try:
        api = ctypes.WinDLL("kernel32").GetApplicationUserModelId
        api.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        api.restype = wintypes.LONG
        length = wintypes.UINT()
        status = api(int(handle), ctypes.byref(length), None)
        if status == 15703:  # APPMODEL_ERROR_NO_APPLICATION
            return ""
        if status != 122 or not 1 <= length.value <= 2048:
            raise AutomationError("Cannot inspect application process identity.")
        value = ctypes.create_unicode_buffer(length.value)
        if api(int(handle), ctypes.byref(length), value) != 0:
            raise AutomationError("Application process identity changed during inspection.")
        return value.value
    finally:
        handle.Close()


def _process_metadata():
    import psutil

    records = []
    for process in psutil.process_iter():
        try:
            record = {"pid": process.pid, "name": process.name()}
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            # Unknown process coverage cannot prove an application is absent.
            raise AutomationError("Application process discovery is incomplete with these permissions.") from None
        try:
            record.update(executable=process.exe(), create_time=process.create_time())
            try:
                record["app_id"] = _process_app_id(process.pid)
                record["app_id_accessible"] = True
            except (OSError, AutomationError):
                record["app_id"] = ""
                record["app_id_accessible"] = False
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            record.update(executable="", create_time=None, app_id="", app_id_accessible=False)
        records.append(record)
    return records


def _window_pid(hwnd):
    import win32process

    return win32process.GetWindowThreadProcessId(hwnd)[1]


def _immutable(record):
    return MappingProxyType(dict(record))


class AppLifecycle:
    def __init__(
        self, native, *, process_metadata=None, window_pid=None,
        timeout=2.0, poll_interval=0.05, monotonic=None, sleep=None,
    ):
        if not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError("Lifecycle timeout must be between zero and 30 seconds.")
        if not math.isfinite(poll_interval) or not 0 < poll_interval <= timeout:
            raise ValueError("Lifecycle poll interval must be positive and no larger than its timeout.")
        self.native = native
        self.process_metadata = process_metadata or _process_metadata
        self.window_pid = window_pid or _window_pid
        self.timeout, self.poll_interval = timeout, poll_interval
        self.monotonic, self.sleep = monotonic or time.monotonic, sleep or time.sleep

    @staticmethod
    def _check_cancel(cancel):
        if cancel is not None and cancel.is_set():
            raise Cancelled("Application quit was cancelled; already dispatched closes will not be replayed.")

    @staticmethod
    def _identity(record):
        pid, created, executable = record.get("pid"), record.get("create_time"), record.get("executable", "")
        if (
            not isinstance(pid, int) or pid <= 0 or not isinstance(created, (int, float))
            or not math.isfinite(created) or created <= 0 or not executable or not ntpath.isabs(executable)
        ):
            raise AutomationError("Cannot bind a complete application process identity with these permissions.")
        return {
            "pid": pid, "create_time": created, "executable": _path(executable),
            "app_id": str(record.get("app_id", "")),
        }

    @staticmethod
    def _process_matches(app, record):
        registered, app_id = _registered(app), record.get("app_id", "")
        if registered and app_id:
            return registered.casefold() == app_id.casefold()
        executable = _trusted_executable(app)
        if executable and _path(record.get("executable", "")) == executable:
            return True
        names = {name.casefold() for name in app.process_names}
        launch_executable = app.executable or getattr(app.shortcut, "target", "")
        if launch_executable:
            names.add(ntpath.basename(launch_executable).casefold())
        if record.get("name", "").casefold() in names:
            if not record.get("executable"):
                raise AutomationError("Matching application process identity is inaccessible; quit is not safe.")
            if not executable and not app_id:
                raise AutomationError("Shared or registered application process has no unique app identity; quit is not safe.")
        if registered and not executable and record.get("app_id_accessible") is False and not names:
            raise AutomationError("Registered application process identity coverage is incomplete; absence cannot be verified.")
        return False

    def _snapshot(self, apps, windows=None):
        try:
            all_processes = tuple(dict(record) for record in self.process_metadata())
            all_windows = tuple(self.native.windows() if windows is None else windows)
        except (OSError, ValueError, TypeError) as exc:
            raise AutomationError("Cannot inspect current application lifecycle state.") from exc
        processes = {}
        by_pid = {record.get("pid"): record for record in all_processes}
        for record in all_processes:
            if any(self._process_matches(app, record) for app in apps):
                identity = self._identity(record)
                processes[identity["pid"]] = identity
        bound_windows = []
        for window in all_windows:
            if window.get("owner") or window.get("cloaked"):
                continue
            matching = [app for app in apps if window_matches_app(app, window)]
            if not matching:
                continue
            hwnd = window.get("hwnd")
            try:
                pid = self.window_pid(hwnd)
                record = by_pid.get(pid)
                if record is None:
                    raise AutomationError("Application window process disappeared during selection.")
                # A basename alone cannot impersonate an installed launch path.
                if not any(
                    self._process_matches(app, record)
                    or bool(_registered(app) and window.get("app_id", "").casefold() == _registered(app).casefold())
                    for app in matching
                ):
                    continue
                identity = self._identity(record)
                title = self.native.gui.GetWindowText(hwnd)
            except (OSError, StopIteration, ValueError, TypeError) as exc:
                raise AutomationError("Application window identity changed during selection.") from exc
            processes[pid] = identity
            bound_windows.append({
                "hwnd": hwnd, "pid": pid, "create_time": identity["create_time"],
                "title": title, "app_id": window.get("app_id", ""),
            })
        return tuple(bound_windows), tuple(processes[pid] for pid in sorted(processes)), all_windows

    def bind(self, apps, windows):
        apps = tuple(apps)
        if not apps or any(not isinstance(app, InstalledApp) for app in apps):
            raise AutomationError("Application quit requires installed-app catalog identities.")
        bound_windows, processes, _ = self._snapshot(apps, windows)
        return _immutable({
            "app_ids": tuple(app.id for app in apps), "_apps": apps,
            "windows": tuple(_immutable(window) for window in bound_windows),
            "processes": tuple(_immutable(process) for process in processes),
        })

    @staticmethod
    def _apps(binding):
        if not isinstance(binding, Mapping):
            raise AutomationError("Application lifecycle selection has no identity binding.")
        apps = binding.get("_apps", ())
        if (
            not apps or any(not isinstance(app, InstalledApp) for app in apps)
            or tuple(app.id for app in apps) != binding.get("app_ids")
            or "windows" not in binding or "processes" not in binding
        ):
            raise AutomationError("Application lifecycle selection has an invalid identity binding.")
        return apps

    def validate(self, binding):
        windows, processes, _ = self._snapshot(self._apps(binding))
        if windows != binding["windows"] or processes != binding["processes"]:
            raise AutomationError("Application windows or processes changed after selection; bind again before quit.")
        return binding

    def _current(self, binding, closed):
        windows, processes, all_windows = self._snapshot(self._apps(binding))
        expected_windows = {window["hwnd"]: window for window in binding["windows"]}
        expected_processes = {process["pid"]: process for process in binding["processes"]}
        current_windows = {window["hwnd"]: window for window in windows}
        current_processes = {process["pid"]: process for process in processes}
        for hwnd, window in current_windows.items():
            if hwnd not in expected_windows or window != expected_windows[hwnd]:
                raise AutomationError("A new or changed application window appeared during quit; stopping.")
        for pid, process in current_processes.items():
            if pid not in expected_processes or process != expected_processes[pid]:
                raise AutomationError("A new or recycled application process appeared during quit; stopping.")
        # A later window disappearing externally must not redirect input elsewhere.
        for hwnd in expected_windows.keys() - current_windows.keys() - closed:
            if expected_windows[hwnd]["pid"] in current_processes:
                raise AutomationError(f"Application window {hwnd} changed before its close was dispatched.")
        bound_pids = set(expected_processes)
        dialogs = [
            window for window in all_windows
            if window.get("owner") and self.window_pid(window["hwnd"]) in bound_pids
        ]
        return current_windows, current_processes, dialogs

    def quit(self, binding, cancel=None):
        self._check_cancel(cancel)
        self.validate(binding)
        self._check_cancel(cancel)
        closed = set()
        try:
            for window in binding["windows"]:
                self._check_cancel(cancel)
                windows, processes, dialogs = self._current(binding, closed)
                if dialogs:
                    return Result(False, "Application has an unresolved dialog; no further windows were closed.")
                if window["hwnd"] not in windows and window["pid"] not in processes:
                    closed.add(window["hwnd"])
                    continue  # An earlier graceful close exited this entire process.
                ensure_safe = getattr(self.native, "ensure_safe", None)
                if ensure_safe:
                    ensure_safe(window["hwnd"])
                self._check_cancel(cancel)
                _, _, dialogs = self._current(binding, closed)
                if dialogs:
                    return Result(False, "Application has an unresolved dialog; no further windows were closed.")
                try:
                    self._check_cancel(cancel)
                    self.native.gui.PostMessage(window["hwnd"], 0x0010, 0, 0)
                except Cancelled:
                    raise
                except Exception as exc:
                    # pywintypes.error does not consistently inherit OSError.
                    raise AutomationError(f"Native API rejected graceful close: {exc}") from exc
                closed.add(window["hwnd"])
                deadline = self.monotonic() + self.timeout
                while True:
                    self._check_cancel(cancel)
                    windows, _, dialogs = self._current(binding, closed)
                    if dialogs:
                        return Result(False, "Application opened a dialog or save prompt; no further windows were closed.")
                    if window["hwnd"] not in windows:
                        break
                    if self.monotonic() >= deadline:
                        return Result(False, "Application refused graceful close or is still waiting; no further windows were closed.")
                    self.sleep(min(self.poll_interval, max(0, deadline - self.monotonic())))
            deadline = self.monotonic() + self.timeout
            while True:
                self._check_cancel(cancel)
                windows, processes, dialogs = self._current(binding, closed)
                if dialogs:
                    return Result(False, "Application still has a dialog or save prompt; quit is not verified.")
                if not windows and not processes:
                    return Result(True, "All bound application windows and processes have exited.")
                if self.monotonic() >= deadline:
                    return Result(False, f"Application process exit is not verified: {len(processes)} bound process(es) remain; no process was terminated.")
                self.sleep(min(self.poll_interval, max(0, deadline - self.monotonic())))
        except Cancelled:
            raise
        except (AutomationError, OSError) as exc:
            return Result(False, f"Graceful application quit stopped: {exc}")
