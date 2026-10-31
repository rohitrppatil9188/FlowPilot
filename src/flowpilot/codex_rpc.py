"""Persistent, bounded JSON-RPC for a planner-only installed Codex process."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from .models import AutomationError, Cancelled

PLANNER_CONFIG = {
    "features": {name: False for name in (
        "shell_tool", "unified_exec", "computer_use", "code_mode", "multi_agent", "apps", "plugins",
        "shell_snapshot", "skill_search", "skill_mcp_dependency_install", "standalone_web_search",
    )},
    "mcp_servers": {}, "apps": {"_default": {"enabled": False}},
    "web_search": "disabled", "project_doc_max_bytes": 0,
}
PLANNER_CONFIG["features"]["skip_host_skill_discovery"] = True


def codex_command(executable=""):
    candidate = shutil.which(executable or "codex")
    if not candidate and executable and Path(executable).is_file():
        candidate = str(Path(executable).resolve())
    if not candidate and not executable and os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
        paths = list(root.glob("*/codex.exe"))[:32] if root.is_dir() else []
        candidate = str(max(paths, key=lambda p: p.stat().st_mtime)) if paths else None
    if not candidate:
        raise AutomationError("Codex CLI not found. Install/sign in to Codex, or set FLOWPILOT_CODEX_EXECUTABLE.")
    args = [candidate, "app-server", "--stdio"]
    for name, value in PLANNER_CONFIG["features"].items():
        args += ["-c", f"features.{name}={'true' if value else 'false'}"]
    args += ["-c", "mcp_servers={}", "-c", "apps._default.enabled=false",
             "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0"]
    return args


def checkpoint(cancel):
    if cancel.is_set():
        raise Cancelled("Codex planning cancelled before further input.")
    if hasattr(cancel, "checkpoint"):
        cancel.checkpoint()


def encode(value, maximum):
    try:
        result = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
        if len(result) > maximum:
            raise ValueError()
        return result
    except (TypeError, ValueError, OverflowError):
        raise AutomationError("Codex protocol requires bounded JSON and finite values.") from None


class CodexRPC:
    def __init__(self, command, *, cwd, timeout=60, max_bytes=262144):
        self.command, self.cwd = list(command), Path(cwd)
        self.timeout, self.max_bytes = float(timeout), int(max_bytes)
        self.process = None
        self._job = None
        self.messages = queue.Queue(maxsize=64)
        self.notifications = deque(maxlen=128)
        self._next_id, self._initialized = 0, False
        self._lock = threading.RLock()
        self.clear_tools()

    def clear_tools(self):
        self.tool_thread = self.tool_turn = None
        self.allowed_tools, self.tool_handler = frozenset(), None
        self._tool_replies = {}

    def bind_tools(self, thread_id, names, handler):
        self.clear_tools()
        if not isinstance(thread_id, str) or not thread_id or not callable(handler) or not names:
            raise AutomationError("Native tool registration requires an owned thread and explicit tools.")
        self.tool_thread, self.allowed_tools, self.tool_handler = thread_id, frozenset(names), handler

    def _tool_call(self, request, cancel):
        params = request.get("params", {})
        if (not isinstance(params, dict) or self.tool_handler is None
                or params.get("threadId") != self.tool_thread or not self.tool_turn
                or params.get("turnId") != self.tool_turn or params.get("namespace") is not None
                or params.get("tool") not in self.allowed_tools or not isinstance(params.get("arguments"), dict)
                or not isinstance(params.get("callId"), str) or not 1 <= len(params["callId"]) <= 200):
            raise AutomationError("Native tool call is outside its registered thread, turn or tool scope.")
        key = params["callId"]
        signature = json.dumps([params["tool"], params["arguments"]], sort_keys=True, allow_nan=False)
        if key in self._tool_replies:
            previous, result = self._tool_replies[key]
            if previous != signature:
                raise AutomationError("Native tool call identity was reused with different arguments.")
        else:
            if len(self._tool_replies) >= 60:
                raise AutomationError("Native tool call budget exhausted.")
            checkpoint(cancel)
            value = self.tool_handler(params["tool"], params["arguments"], cancel)
            result = {"contentItems": [{"type": "inputText", "text": json.dumps(value, ensure_ascii=False, allow_nan=False)}],
                      "success": value.get("status") not in ("needs_replan", "error", "observation_unavailable")}
            encode(result, self.max_bytes)
            self._tool_replies[key] = (signature, result)
        self._send({"id": request["id"], "result": result})
        return {"method": "flowpilot/toolHandled", "params": {"callId": key}}

    @property
    def pid(self):
        return self.process.pid if self.process is not None and self.process.poll() is None else None

    def _start(self):
        if self.pid:
            return
        self.close()
        self.messages = queue.Queue(maxsize=64)
        self.notifications.clear()
        env = os.environ.copy()
        # The planner has its own native login; executor credentials never enter its environment.
        for name in ("TYPESAFE_API_KEY", "JEV_API_KEY", "TOKENHARBOR_API_KEY"):
            env.pop(name, None)
        env.pop("CODEX_THREAD_ID", None)
        try:
            if os.name == "nt":
                import win32job

                self._job = win32job.CreateJobObject(None, "")
                limits = win32job.QueryInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation)
                limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                win32job.SetInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation, limits)
            self.process = subprocess.Popen(self.command, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if self._job is not None:
                win32job.AssignProcessToJobObject(self._job, int(self.process._handle))
        except Exception:
            self.close()
            raise AutomationError("Could not start the configured Codex CLI. Check its installed executable.") from None
        threading.Thread(target=self._read_stdout, args=(self.process.stdout, self.messages), daemon=True).start()
        threading.Thread(target=self._drain_stderr, args=(self.process.stderr,), daemon=True).start()

    def _read_stdout(self, stream, messages):
        try:
            while True:
                line = stream.readline(self.max_bytes + 1)
                if not line:
                    messages.put_nowait(("error", "Codex protocol stream closed."))
                    return
                if len(line) > self.max_bytes:
                    raise ValueError()
                value = json.loads(line, parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
                if not isinstance(value, dict):
                    raise ValueError()
                messages.put_nowait(("message", value))
        except (ValueError, UnicodeError, OSError, queue.Full):
            try:
                messages.put_nowait(("error", "Invalid or oversized Codex JSON protocol message."))
            except queue.Full:
                pass

    @staticmethod
    def _drain_stderr(stream):
        try:
            while stream.read(4096):
                pass  # Never persist or echo provider/credential diagnostics.
        except (OSError, ValueError):
            pass
        finally:
            stream.close()

    def _send(self, value):
        data = encode(value, self.max_bytes)
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise AutomationError("Codex protocol connection was lost; no action was replayed.") from None

    def _receive(self, cancel, deadline):
        while True:
            checkpoint(cancel)
            if time.monotonic() >= deadline:
                raise AutomationError("Codex planner deadline exceeded; no next action was sent.")
            try:
                kind, value = self.messages.get(timeout=min(.05, max(.001, deadline - time.monotonic())))
            except queue.Empty:
                if not self.pid:
                    raise AutomationError("Codex CLI exited during planning.") from None
                continue
            if kind == "error":
                raise AutomationError(value)
            if "method" in value and "id" in value:
                if value["method"] == "item/tool/call" and self.tool_handler is not None:
                    return self._tool_call(value, cancel)
                self._send({"id": value["id"], "error": {"code": -32601,
                    "message": "FlowPilot planner-only connection refuses executable tools and approval requests."}})
                raise AutomationError("Codex requested a tool/approval on its planner-only connection.")
            if value.get("method") in ("item/started", "item/completed"):
                item = value.get("params", {}).get("item", {})
                if item.get("type") == "dynamicToolCall" and self.tool_handler is not None:
                    if (item.get("tool") not in self.allowed_tools
                            or value.get("params", {}).get("threadId") != self.tool_thread):
                        raise AutomationError("Unregistered native tool item refused.")
                    return value
                if item.get("type") not in ("agentMessage", "userMessage", "reasoning", "contextCompaction", "plan"):
                    raise AutomationError("Codex planner-only session attempted an unsupported tool item.")
            return value

    def _call(self, method, params, cancel, deadline):
        self._next_id += 1
        identity = self._next_id
        self._send({"id": identity, "method": method, "params": params})
        while True:
            message = self._receive(cancel, deadline)
            if "id" not in message:
                self.notifications.append(message)
                continue
            if message["id"] != identity:
                raise AutomationError("Codex response identity changed; request refused.")
            if "error" in message:
                code = message["error"].get("code", "unknown") if isinstance(message["error"], dict) else "unknown"
                raise AutomationError(f"Codex rejected {method} (code {code}). Check CLI login and planner settings.")
            if "result" not in message:
                raise AutomationError("Codex JSON protocol response has no result.")
            return message["result"]

    def request(self, method, params, cancel, *, timeout=None):
        encode({"method": method, "params": params}, self.max_bytes)
        with self._lock:
            try:
                checkpoint(cancel)
                self._start()
                deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
                if not self._initialized:
                    self._call("initialize", {"clientInfo": {"name": "flowpilot_planner", "title": "FlowPilot Planner",
                        "version": "1.2.0"}, "capabilities": {"experimentalApi": True}}, cancel, deadline)
                    self._send({"method": "initialized", "params": {}})
                    self._initialized = True
                return self._call(method, params, cancel, deadline)
            except Exception:
                self.close()
                raise

    def next_notification(self, cancel, *, deadline):
        try:
            while True:
                message = self.notifications.popleft() if self.notifications else self._receive(cancel, deadline)
                if "method" in message:
                    return message
                raise AutomationError("Unexpected Codex response outside a pending request.")
        except Exception:
            self.close()
            raise

    def close(self):
        process, self.process = self.process, None
        job, self._job = self._job, None
        self._initialized = False
        self.notifications.clear()
        self.clear_tools()
        if process is None:
            if job is not None:
                job.Close()
            return
        try:
            process.stdin.close()
            process.wait(timeout=.2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)
        finally:
            # Kill only descendants of our owned process before joining pipe readers.
            if job is not None:
                job.Close()
            for stream in (process.stdout, process.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
