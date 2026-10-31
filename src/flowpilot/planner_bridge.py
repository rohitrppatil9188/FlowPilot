"""Owner-authenticated JSON IPC to a visible, running FlowPilot instance.

This is a trusted local planner adapter, not an unauthenticated model/MCP tool.
Only session creation can carry separately supplied human path authorizations.
The client never creates a backend or performs application input itself.
"""

import argparse
import json
import os
import queue
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from multiprocessing.connection import Client, Listener
from pathlib import Path

from .models import AutomationError, Cancelled

MAX_MESSAGE = 262144
DESCRIPTOR = "planner-bridge.json"


def admission_error(*, busy, closed, unavailable, draft, queued, pending):
    if closed or unavailable:
        return "FlowPilot is closed or its automation worker is unavailable."
    if busy or queued or pending:
        return "FlowPilot already has an active or queued task."
    if draft:
        return "FlowPilot has a user draft; it was preserved."
    return None


@dataclass
class PlannerJob:
    request: dict
    response: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=1))
    abandoned: threading.Event = field(default_factory=threading.Event)

    def finish(self, result):
        if self.response.empty():
            self.response.put_nowait(result)


class RequestControl:
    """The GUI cancellation and the requesting client's lifetime both revoke input."""

    def __init__(self, parent, abandoned):
        self.parent, self.abandoned = parent, abandoned

    def is_set(self):
        return self.parent.is_set() or self.abandoned.is_set()

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while not self.is_set() and time.monotonic() < deadline:
            self.abandoned.wait(min(.05, max(0, deadline - time.monotonic())))
        return self.is_set()

    def checkpoint(self):
        if hasattr(self.parent, "condition"):
            with self.parent.condition:
                if self.parent.capture_requested.is_set() and not self.is_set():
                    self.parent.capture_ready.set()
                    while self.parent.capture_requested.is_set() and not self.is_set():
                        self.parent.condition.wait(.05)
                    self.parent.capture_ready.clear()
        if self.is_set():
            raise Cancelled("Planner request cancelled or abandoned before further input.")


def _private_descriptor(path, data):
    encoded = json.dumps(data).encode("utf-8")
    temporary = path.with_name(".planner-" + uuid.uuid4().hex + ".json")
    try:
        if os.name == "nt":
            import ntsecuritycon
            import win32api
            import win32con
            import win32file
            import win32security
            from pywintypes import SECURITY_ATTRIBUTES

            token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
            try:
                sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            finally:
                token.Close()
            acl = win32security.ACL()
            acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
            descriptor = win32security.SECURITY_DESCRIPTOR()
            descriptor.SetSecurityDescriptorDacl(True, acl, False)
            descriptor.SetSecurityDescriptorControl(win32security.SE_DACL_PROTECTED, win32security.SE_DACL_PROTECTED)
            attributes = SECURITY_ATTRIBUTES()
            attributes.SECURITY_DESCRIPTOR = descriptor
            handle = win32file.CreateFile(str(temporary), win32con.GENERIC_WRITE, 0, attributes,
                win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None)
            try:
                win32file.WriteFile(handle, encoded)
                win32file.FlushFileBuffers(handle)
            finally:
                handle.Close()
        else:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(encoded)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


class PlannerServer:
    def __init__(self, runtime, submit):
        self.path = Path(runtime) / DESCRIPTOR
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.instance = uuid.uuid4().hex
        self.authkey = secrets.token_bytes(32)
        family = "AF_PIPE" if os.name == "nt" else "AF_UNIX"
        address = "\\\\.\\pipe\\flowpilot-" + self.instance if os.name == "nt" else str(self.path.parent / (".fp-" + self.instance + ".sock"))
        self.listener = Listener(address, family=family, authkey=self.authkey)
        self.closed = threading.Event()
        self.submit = submit
        self.seen = set()
        _private_descriptor(self.path, {"version": 1, "pid": os.getpid(), "instance": self.instance,
            "family": family, "address": self.listener.address, "auth": self.authkey.hex()})
        self.thread = threading.Thread(target=self._serve, name="FlowPilot-PlannerBridge", daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.closed.is_set():
            try:
                connection = self.listener.accept()
            except (OSError, EOFError):
                return
            except Exception:
                continue
            with connection:
                try:
                    if not connection.poll(5):
                        continue
                    envelope = json.loads(connection.recv_bytes(MAX_MESSAGE))
                    if (not isinstance(envelope, dict) or set(envelope) != {"instance", "id", "request"}
                            or envelope["instance"] != self.instance or not isinstance(envelope["request"], dict)
                            or not isinstance(envelope["id"], str) or len(envelope["id"]) != 32):
                        raise AutomationError("Invalid local planner envelope.")
                    identity = envelope["id"]
                    if identity in self.seen or len(self.seen) >= 10000:
                        raise AutomationError("Duplicate request or bridge session limit; no replay allowed.")
                    self.seen.add(identity)
                    job = PlannerJob(envelope["request"])
                    self.submit(job)
                    try:
                        response = job.response.get(timeout=90)
                    except queue.Empty:
                        job.abandoned.set()
                        response = {"status": "uncertain", "detail": "Worker reply timed out; do not replay the action."}
                except Exception as exc:
                    response = {"status": "error", "detail": type(exc).__name__ + ": invalid planner request"}
                try:
                    connection.send_bytes(json.dumps(response, ensure_ascii=False).encode("utf-8"))
                except (OSError, EOFError):
                    pass

    def close(self):
        self.closed.set()
        self.listener.close()
        try:
            if json.loads(self.path.read_text(encoding="utf-8")).get("instance") == self.instance:
                self.path.unlink()
        except (OSError, ValueError):
            pass


def send_request(runtime, request, *, timeout=95):
    try:
        data = json.loads((Path(runtime) / DESCRIPTOR).read_text(encoding="utf-8"))
        address = data["address"]
        family = "AF_PIPE" if os.name == "nt" else "AF_UNIX"
        valid = (isinstance(address, str) and re.fullmatch(r"\\\\\.\\pipe\\flowpilot-[0-9a-f]{32}", address)
                 if os.name == "nt" else isinstance(address, str) and Path(address).parent == Path(runtime))
        if data["version"] != 1 or data["family"] != family or not valid:
            raise ValueError()
        envelope = {"instance": data["instance"], "id": uuid.uuid4().hex, "request": request}
        encoded = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_MESSAGE:
            raise AutomationError("Planner request exceeds the local message limit.")
        with Client(address, family=family, authkey=bytes.fromhex(data["auth"])) as connection:
            connection.send_bytes(encoded)
            if not connection.poll(timeout):
                raise AutomationError("FlowPilot reply timed out; prior action may be uncertain. Do not replay.")
            return json.loads(connection.recv_bytes(MAX_MESSAGE))
    except (OSError, ValueError, KeyError, EOFError):
        raise AutomationError("Connect to the running FlowPilot GUI with --planner-bridge; no independent backend was started.") from None


def main():
    from .config import ROOT

    parser = argparse.ArgumentParser(description="Send a structured planner request to the running FlowPilot GUI")
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.request.stat().st_size > MAX_MESSAGE:
        parser.error("Planner request file is too large.")
    response = send_request(args.runtime, json.loads(args.request.read_text(encoding="utf-8-sig")))
    result = json.dumps(response, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(result, encoding="utf-8")
        print(json.dumps({"status": response["status"], "output": str(args.output.resolve())}))
    else:
        print(result)


if __name__ == "__main__":
    main()
