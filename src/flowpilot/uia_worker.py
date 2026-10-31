"""A supervised, generation-bound UIA process; Shell COM stays with its caller.

Only JSON observations and bound requests cross this boundary. Killing an owned
helper revokes future input but cannot undo an operation already dispatched.
"""

import json
import multiprocessing
import os
import threading
import time
import uuid

from .models import AutomationError, Cancelled, NoAvailableControl, StaleBinding

MAX_MESSAGE_BYTES = 2 * 1024 * 1024


def _encode(value, maximum=MAX_MESSAGE_BYTES):
    try:
        data = json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        if len(data) > maximum:
            raise ValueError()
        return data
    except (TypeError, ValueError, OverflowError):
        raise AutomationError("UIA messages require bounded plain JSON data and finite numbers.") from None


def _serve(connection, revoked, handler, generation, maximum):
    initialized = False
    if os.name == "nt":
        import sys

        sys.coinit_flags = 0  # Import pywinauto only after selecting this helper's MTA.
        import pythoncom

        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        initialized = True
    try:
        while True:
            request = json.loads(connection.recv_bytes(maximum))
            if request.get("generation") != generation:
                raise AutomationError("Worker generation mismatch.")
            try:
                if revoked.is_set() or time.monotonic_ns() >= request["deadline_ns"]:
                    raise Cancelled("UIA request expired before dispatch.")
                value = handler(request["operation"], request["payload"], revoked, request["deadline_ns"])
                response = {"ok": True, "value": value, "generation": generation}
            except Exception as exc:
                response = {"ok": False, "error_type": type(exc).__name__,
                            # This helper lacks the task's private-literal context.
                            # Forward typed failure, never an unredactable prefix of UI text.
                            "detail": "UIA operation failed; obtain fresh evidence before retrying.",
                            "generation": generation}
            connection.send_bytes(_encode(response, maximum))
    except (EOFError, OSError):
        pass
    finally:
        connection.close()
        if initialized:
            pythoncom.CoUninitialize()


class UIAWorker:
    def __init__(self, handler=None, timeout=5.0, maximum_message_bytes=MAX_MESSAGE_BYTES):
        if type(maximum_message_bytes) is not int or not 128 * 1024 <= maximum_message_bytes <= 32 * 1024 * 1024:
            raise AutomationError("Invalid helper message byte budget.")
        self.maximum_message_bytes = maximum_message_bytes
        self.handler = handler or native_request
        self.timeout = float(timeout)
        self.generation = ""
        self.last_outcome = "none"
        self._context = multiprocessing.get_context("spawn")
        self._process = self._pipe = self._revoked = None
        self._lock = threading.RLock()
        self._closed = False

    def _start(self):
        if self._closed:
            raise AutomationError("UIA worker is closed.")
        if self._process is not None and self._process.is_alive():
            return
        self._stop()
        parent, child = self._context.Pipe(duplex=True)
        self.generation = str(uuid.uuid4())
        self._revoked = self._context.Event()
        self._process = self._context.Process(target=_serve,
            args=(child, self._revoked, self.handler, self.generation, self.maximum_message_bytes), daemon=True,
            name="FlowPilot-UIA-MTA")
        self._process.start()
        child.close()
        self._pipe = parent

    def _stop(self):
        if self._revoked is not None:
            self._revoked.set()
        if self._pipe is not None:
            self._pipe.close()
        if self._process is not None:
            self._process.join(.1)
            if self._process.is_alive():
                self._process.terminate()
                self._process.join(.3)
            if self._process.is_alive():
                self._process.kill()
                self._process.join(.3)
            self._process.close()
        self._process = self._pipe = self._revoked = None

    def call(self, operation, payload, *, cancel=None, deadline_ns=None, generation=None, dispatched=False):
        if not isinstance(operation, str) or not operation or len(operation) > 64:
            raise AutomationError("Invalid UIA operation identity.")
        # Validate before launching a process or giving any execution authority.
        _encode(payload, self.maximum_message_bytes)
        deadline_ns = deadline_ns or time.monotonic_ns() + int(self.timeout * 1_000_000_000)
        with self._lock:
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before UIA request.")
            if time.monotonic_ns() >= deadline_ns:
                raise AutomationError("UIA request deadline expired before dispatch.")
            self._start()
            if generation is not None and generation != self.generation:
                raise StaleBinding("UIA worker generation changed; stale bindings cannot dispatch.")
            request = {"operation": operation, "payload": payload,
                       "deadline_ns": deadline_ns, "generation": self.generation}
            effectful = dispatched or operation in ("dispatch", "legacy_dispatch", "focus", "focus_reviewed")
            self.last_outcome = "unknown" if effectful else "pending"
            keep_owner = False
            try:
                self._pipe.send_bytes(_encode(request, self.maximum_message_bytes))
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("Cancelled during UIA operation; dispatched outcome may be unknown.")
                    if time.monotonic_ns() >= deadline_ns:
                        raise AutomationError("UIA deadline exceeded; dispatched outcome is unknown." if dispatched
                                              else "UIA observation deadline exceeded.")
                    if self._pipe.poll(.01):
                        reply = json.loads(self._pipe.recv_bytes(self.maximum_message_bytes))
                        if reply.get("generation") != self.generation:
                            raise StaleBinding("UIA response belongs to a stale worker generation.")
                        if not reply.get("ok"):
                            errors = {"AutomationError": AutomationError, "NoAvailableControl": NoAvailableControl,
                                      "Cancelled": Cancelled, "StaleBinding": StaleBinding}
                            error_type = reply.get("error_type")
                            keep_owner = not effectful and error_type in errors
                            if keep_owner:
                                self.last_outcome = "refused"
                            error = errors.get(error_type, AutomationError)
                            raise error(reply.get("detail", "UIA operation failed."))
                        self.last_outcome = "returned"
                        return reply["value"]
                    if not self._process.is_alive():
                        raise AutomationError("UIA helper exited; dispatched outcome is unknown." if dispatched
                                              else "UIA helper exited during observation.")
            except (EOFError, BrokenPipeError, OSError):
                self._stop()
                raise AutomationError("UIA helper response lost; dispatched outcome is unknown." if dispatched
                                      else "UIA helper response lost.") from None
            except Exception:
                # A normal read-only binding refusal does not corrupt the COM
                # owner or revoke every other binding from this observation.
                # Transport faults, deadlines and uncertain effects still do.
                if not keep_owner:
                    self._stop()
                raise

    def close(self):
        with self._lock:
            self._stop()
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


_desktop = None


def native_request(operation, payload, cancel, deadline_ns):
    """Private handler for typed native operations, never a shell or method eval."""
    global _desktop
    from dataclasses import asdict

    from .native import NativeDesktop
    from .vision import Vision

    if _desktop is None:
        import warnings

        with warnings.catch_warnings():
            # pywinauto announces an explicit apartment choice; this is the
            # intentional MTA owner, not an apartment mismatch to conceal.
            warnings.filterwarnings("ignore", message="Apply externally defined coinit_flags: 0",
                                    category=UserWarning, module="pywinauto")
            _desktop = NativeDesktop(Vision())
    hwnd = payload.get("hwnd", 0)
    _desktop.target = hwnd
    if operation == "observe":
        from .apps import InstalledApp, ShortcutMetadata

        pending = payload.get("pending_app")
        if pending:
            if pending.get("shortcut"):
                pending["shortcut"] = ShortcutMetadata(**pending["shortcut"])
            _desktop._launch_pending_app = InstalledApp(**pending)
        return asdict(_desktop.observe(query=payload.get("query", "")))
    _desktop.ensure_safe(hwnd)
    import win32process

    if payload.get("pid") != win32process.GetWindowThreadProcessId(hwnd)[1]:
        raise AutomationError("UIA target process changed; no operation dispatched.")
    if payload.get("pid") == payload.get("owner_pid"):
        raise AutomationError("The controller's own windows cannot be automated.")
    if payload.get("title") != _desktop.gui.GetWindowText(hwnd):
        raise StaleBinding("UIA target title changed; a fresh binding is required.")
    if operation == "focus_reviewed":
        from .native_operations import focus_reviewed

        return focus_reviewed(_desktop, payload, cancel, deadline_ns)
    if operation == "focus":
        _desktop.focus(hwnd)
        return {"focused": _desktop.gui.GetForegroundWindow() == hwnd}
    if operation == "clean_close_state":
        return {"state": _desktop.clean_close_state(hwnd)}
    if operation in ("bind_input", "legacy_validate", "legacy_dispatch"):
        from .native_legacy import handle

        return handle(_desktop, operation, payload, cancel, deadline_ns)
    if operation == "validate":
        from .native_operations import bound_control

        bound_control(_desktop, payload)
        return {"valid": True}
    if operation == "read_value":
        import hashlib

        control = _desktop.control(payload["control"], hwnd)
        _desktop.check_password(control)
        value = _desktop.read_text(control)
        return {"value_sha256": hashlib.sha256(value.replace("\r\n", "\n").encode()).hexdigest()
                if isinstance(value, str) else None}
    if operation == "dispatch":
        from .native_operations import execute_operation

        return asdict(execute_operation(_desktop, payload, cancel, deadline_ns))
    raise AutomationError("Unsupported UIA worker operation.")
