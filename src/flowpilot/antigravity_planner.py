"""Persistent official agy CLI; structured tool requests execute on FlowPilot's worker."""

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from .codex_rpc import CodexRPC, checkpoint, encode
from .command_planner import InvalidProposal, _json_value
from .models import AutomationError
from .native_planner import _TOOL_FIELDS, NATIVE_INSTRUCTIONS, NATIVE_TOOLS, CodexNativeDispatcher

DEFAULT_MODEL = "gemini-3.8-flash-high"
# agy 1.4.4 retries complex union schemas internally and may return non-JSON
# after reporting SUCCESS. Keep the wire envelope simple; the shared local tool
# session validates each complete argument contract before any dispatch.
TOOL_SCHEMA = {"type": "object", "properties": {
    "tool": {"type": "string", "enum": [tool["name"] for tool in NATIVE_TOOLS]},
    "arguments": {"type": "object"}}, "required": ["tool", "arguments"], "additionalProperties": False}
PROBE = {"probe": True, "instruction": "Return exactly the structured request for flowpilot_progress "
         "with empty arguments. This is a connection probe; do not invoke any Antigravity native tool."}


def _envelope(value):
    """Validate one carrier into a strict {tool, arguments} request or None."""
    if isinstance(value, str):
        try:
            value = _json_value(value)
        except (ValueError, TypeError):
            return None
    if not isinstance(value, dict) or not {"tool", "arguments"} <= set(value):
        return None
    # agy's finish transport may append these display-only fields even when
    # the requested schema disallows extras. They never reach execution.
    if set(value) - {"tool", "arguments", "toolAction", "toolSummary"}:
        raise InvalidProposal("Antigravity tool request contained unregistered root fields.")
    if (not isinstance(value["tool"], str) or value["tool"] not in _TOOL_FIELDS
            or not isinstance(value["arguments"], dict)):
        raise AutomationError("Antigravity returned an unregistered FlowPilot tool.")
    return {"tool": value["tool"], "arguments": value["arguments"]}


def _tool_request(result):
    """Pick one deterministic tool request from either CLI carrier.

    The model's own raw answer is used when it parses to exactly one valid
    envelope (its final emitted line is the intended request); the CLI's
    schema-extracted structured_output is the fallback when the raw text is
    prose, multi-envelope or malformed. Both pass the same strict local
    validation before anything is dispatched.
    """
    for key in ("response", "structured_output"):
        try:
            request = _envelope(result.get(key))
        except (InvalidProposal, AutomationError):
            if key == "structured_output":
                raise
            request = None  # A malformed raw answer falls back to the schema pick.
        if request is not None:
            return request
    raise InvalidProposal("Antigravity did not return a bounded structured FlowPilot tool request.")


def antigravity_command(executable="", *, runtime):
    candidate = shutil.which(executable) if executable else None
    if executable and not candidate and Path(executable).is_file():
        candidate = str(Path(executable).resolve())
    if not executable:
        candidates = [Path(runtime) / "antigravity-cli" / "agy.exe"]
        if os.name == "nt":
            candidates.append(Path(os.getenv("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe")
        candidate = next((str(path.resolve()) for path in candidates if path.is_file()), None) or shutil.which("agy")
    if not candidate:
        raise AutomationError("Antigravity CLI (agy) not found. Install it or set FLOWPILOT_ANTIGRAVITY_EXECUTABLE.")
    return [candidate]


class AntigravityPlannerClient:
    def __init__(self, command, *, workspace, model=DEFAULT_MODEL, effort="high", timeout=60):
        if not isinstance(model, str) or not model.strip() or effort not in ("low", "medium", "high", "xhigh", "max"):
            raise AutomationError("Antigravity planner requires an explicit model and supported effort.")
        self.command, self.workspace = list(command), Path(workspace).resolve()
        self.model, self.effort, self.timeout, self.last_model = model, effort, float(timeout), ""
        self.process, self._job, self.ready = None, None, False
        self.messages, self.identity, self.turn, self.task = queue.Queue(maxsize=64), "", 0, ""
        self.proof = self.workspace / "planner-gate-proof.json"
        self.nonce = ""
        self.protocol_repairs = 0

    @classmethod
    def from_config(cls, config):
        return cls(antigravity_command(config.antigravity_executable, runtime=config.runtime),
                   workspace=config.runtime / "antigravity-planner-workspace", model=config.antigravity_model,
                   effort=config.antigravity_effort, timeout=config.antigravity_timeout)

    @property
    def pid(self):
        return self.process.pid if self.process is not None and self.process.poll() is None else None

    def _prepare(self):
        custom = self.workspace / ".agents"
        (custom / "agents").mkdir(parents=True, exist_ok=True)
        instructions = (NATIVE_INSTRUCTIONS.replace(
            "Actually call the tools; prose and JSON messages do not perform actions.",
            "Request a FlowPilot tool by returning exactly one JSON object {tool,arguments}; no prose or Markdown.")
            + "\nYour output is one JSON object {tool,arguments} matching the schema. "
            "The local bridge calls that FlowPilot tool on its existing worker and returns its result. "
            "Never invoke Antigravity native tools, even for questions, files or subagents. "
            "A new_task starts a separate user goal; discard old refs and respect its original requirements.\n"
            "One tool request per response; the bridge feeds you its result, then you request the next. "
            "Combine interpretation with an observation using flowpilot_interpret's optional app and query. "
            "flowpilot_choose_and_execute already returns the next fresh snapshot with new refs; use those "
            "refs directly instead of calling flowpilot_observe again. "
            "For open_path supply either path, or folder_ref plus relative_path; never both. "
            "A needs_replan reply carries a fresh observation; correct the proposal from it instead of "
            "repeating the failed request. Never resubmit an executed action.\n"
            "Available FlowPilot tool definitions:\n" + json.dumps(NATIVE_TOOLS, separators=(",", ":")) + "\n")
        (custom / "agents" / "flowpilot-planner.md").write_text(
            '---\nname: flowpilot-planner\ndescription: Plan through FlowPilot structured tools.\n'
            'mainAgent: true\nsubagent: false\ntools: [finish]\nmcpServers: []\nskills: []\nplugins: []\n'
            'commandExecutionPolicy: "off"\n---\n' + instructions, encoding="utf-8")
        handlers = {}
        for event, mode in (("SessionStart", "start"), ("PreToolUse", "tool")):
            command = [sys.executable, "-m", "flowpilot.antigravity_hook", mode]
            if mode == "start":
                command += ["--proof", str(self.proof), "--nonce", self.nonce]
            handler = {"type": "command", "timeout": 5, "command": subprocess.list2cmdline(command)}
            handlers[event] = ([{"matcher": "*", "hooks": [handler]}] if mode == "tool" else [handler])
        (custom / "hooks.json").write_text(json.dumps({"flowpilot-planner-role": handlers}), encoding="utf-8")
        (custom / "mcp_config.json").write_text('{"mcpServers":{}}', encoding="utf-8")
        schema = self.workspace / "flowpilot-tools.schema.json"
        schema.write_text(json.dumps(TOOL_SCHEMA), encoding="utf-8")
        return schema

    def _start(self):
        self.close()
        self.nonce = uuid.uuid4().hex
        schema = self._prepare()
        self.messages, self.turn = queue.Queue(maxsize=64), 0
        env = os.environ.copy()
        for key in ("TYPESAFE_API_KEY", "JEV_API_KEY", "TOKENHARBOR_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                    "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI", "CODEX_THREAD_ID"):
            env.pop(key, None)
        env.update(FLOWPILOT_AGY_PROOF=str(self.proof), FLOWPILOT_AGY_NONCE=self.nonce)
        args = [*self.command, "--agent", "flowpilot-planner", "--model", self.model, "--effort", self.effort,
                "--disable-slash-commands", "--input-format", "stream-json", "--output-format", "stream-json",
                "--json-schema", str(schema), "--print-timeout", str(int(self.timeout)) + "s"]
        try:
            if os.name == "nt":
                import win32job

                self._job = win32job.CreateJobObject(None, "")
                limits = win32job.QueryInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation)
                limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                win32job.SetInformationJobObject(self._job, win32job.JobObjectExtendedLimitInformation, limits)
            self.process = subprocess.Popen(args, cwd=self.workspace, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if self._job is not None:
                win32job.AssignProcessToJobObject(self._job, int(self.process._handle))
        except Exception:
            self.close()
            raise AutomationError("Could not start the official Antigravity CLI.") from None
        threading.Thread(target=self._read, args=(self.process.stdout, self.messages), daemon=True).start()
        threading.Thread(target=CodexRPC._drain_stderr, args=(self.process.stderr,), daemon=True).start()

    @staticmethod
    def _read(stream, messages):
        try:
            while True:
                line = stream.readline(262145)
                if not line:
                    raise ValueError()
                if len(line) > 262144:
                    raise ValueError()
                value = json.loads(line, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                if not isinstance(value, dict):
                    raise ValueError()
                messages.put_nowait(value)
        except (ValueError, OSError, UnicodeError, queue.Full):
            try:
                messages.put_nowait({"event": "connection_error"})
            except queue.Full:
                pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _receive(self, cancel, deadline):
        while True:
            checkpoint(cancel)
            if time.monotonic() >= deadline:
                raise AutomationError("Antigravity planner timed out; no next action sent or replayed.")
            try:
                value = self.messages.get(timeout=.05)
            except queue.Empty:
                continue
            if value.get("event") == "connection_error":
                raise AutomationError("Antigravity CLI connection closed or returned invalid JSON. Check CLI sign-in/account limits.")
            return value

    def _prompt(self, payload, cancel):
        # Format correction is before tool dispatch, within the original wait budget.
        deadline = time.monotonic() + self.timeout
        prompt = payload
        for correction in range(2):
            checkpoint(cancel)
            if time.monotonic() >= deadline:
                raise AutomationError("Antigravity planner timed out; no next action sent or replayed.")
            data = encode({"event": "user", "message": {"content": json.dumps(prompt, ensure_ascii=False,
                               allow_nan=False)}}, 262144)
            process = self.process
            if process is None or getattr(process, "stdin", None) is None:
                raise AutomationError("Antigravity CLI connection was lost; no action was replayed.")
            try:
                process.stdin.write(data)
                process.stdin.flush()
            except (OSError, ValueError):
                raise AutomationError("Antigravity CLI connection was lost; no action was replayed.") from None
            while True:
                value = self._receive(cancel, deadline)
                update = value.get("step_update", {})
                if update.get("step_type") == "tool" and update.get("tool_name") != "finish":
                    raise AutomationError("Antigravity attempted a native tool; planner role stopped before further FlowPilot input.")
                if value.get("event") != "result":
                    continue
                result = value.get("result", {})
                if (result.get("status") != "SUCCESS" or result.get("conversation_id") != self.identity
                    or type(result.get("num_turns")) is not int or result["num_turns"] <= self.turn):
                    raise AutomationError("Antigravity result failed or its session/turn changed. Check CLI sign-in/model limits.")
                self.turn = result["num_turns"]
                try:
                    return _tool_request(result)
                except InvalidProposal:
                    if correction:
                        raise AutomationError("Antigravity tool format remained invalid after one bounded correction; "
                                              "no action was sent for this response.") from None
                    self.protocol_repairs += 1
                    prompt = {**payload, "format_repair": {
                        "instruction": "The previous response was not a valid tool envelope. No tool was called. "
                        "Return exactly one JSON object with only tool and arguments, matching the registered "
                        "FlowPilot tool definitions. Preserve this task, its feedback and snapshot refs. "
                        "Do not invoke independent tools or repeat an already executed action.",
                        "schema": TOOL_SCHEMA}}
                    break

    def warmup(self, cancel):
        checkpoint(cancel)
        if self.pid and self.ready:
            return
        try:
            self._start()
            initial = self._receive(cancel, time.monotonic() + self.timeout)
            init = initial.get("init", {})
            if (initial.get("event") != "init" or init.get("model") != self.model
                or init.get("agent") != "flowpilot-planner" or not initial.get("conversation_id")):
                raise AutomationError("Antigravity model/agent handshake did not match the explicitly selected planner.")
            self.identity, self.last_model = initial["conversation_id"], init["model"]
            probe = self._prompt(PROBE, cancel)
            try:
                proof = json.loads(self.proof.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                proof = {}
            if proof != {"nonce": self.nonce, "conversation_id": self.identity}:
                raise AutomationError("Antigravity planner-role gate did not initialize; no user task sent.")
            if probe != {"tool": "flowpilot_progress", "arguments": {}}:
                raise AutomationError("Antigravity connection probe did not match the FlowPilot tool protocol.")
            self.ready = True
        except Exception:
            self.close()
            raise

    def begin_task(self, goal, cancel):
        if self.task:
            raise AutomationError("Another Antigravity planner task is active.")
        self.warmup(cancel)
        self.task = uuid.uuid4().hex

    def drive(self, state, control, cancel):
        if not self.task:
            raise AutomationError("Antigravity planner task has not started.")
        feedback, first = self._seeded_feedback(state, control), True
        try:
            while control.result is None:
                checkpoint(cancel)
                if time.monotonic() >= control.deadline:
                    raise AutomationError("Antigravity task deadline reached; unfinished outcomes remain.")
                started = time.perf_counter()
                repairs = self.protocol_repairs
                request = self._prompt({"task": self.task, "new_task": first, "feedback": feedback}, cancel)
                if self.protocol_repairs != repairs:
                    control.runtime.emit({"status": "planner_recovery", "detail": "Planner tool format corrected before input"})
                control.runtime.emit({"status": "timing", "phase": "planner", "model": self.last_model,
                                      "duration_ms": (time.perf_counter() - started) * 1000})
                feedback = control.call(request["tool"], request["arguments"])
                first = False
            return control.result
        except Exception:
            self.close()
            raise

    def _seeded_feedback(self, state, control):
        """Observe the most relevant app locally before the first model turn.

        One model round trip is saved per task; the observation itself is a
        read-only worker call identical to the planner observing itself. Any
        failure leaves the original state untouched so the planner observes.
        """
        apps = state.get("installed_apps") if isinstance(state, dict) else None
        name = apps[0].get("name") if isinstance(apps, list) and apps and isinstance(apps[0], dict) else ""
        if not name:
            return state
        try:
            observed = control.call("flowpilot_observe", {"app": name, "query": ""})
        except Exception:
            return state
        if not isinstance(observed, dict) or not observed.get("snapshot"):
            return state
        return {**state, "initial_observation": observed,
                "note": "A fresh observation of the most relevant app is attached. Use its snapshot refs "
                        "directly; do not spend a turn calling flowpilot_observe first."}

    def finish_task(self):
        self.task = ""
        # Retain one warmed conversation across tasks, but reset it fairly soon:
        # agy re-sends the whole conversation each turn, so per-turn latency creeps
        # upward with accumulated history. New tasks carry new local identities and
        # the controller requires fresh observations/proofs before any input.
        if self.turn >= 30:
            self.close()

    def close(self):
        self.ready, self.task, self.identity = False, "", ""
        process, self.process = self.process, None
        job, self._job = self._job, None
        if process is not None:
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
                if job is not None:
                    job.Close()
                # Pipe readers own their streams. Closing a pipe concurrently
                # with a blocked read can wait on its lock indefinitely when
                # the CLI's separate language-server process inherited it.
        elif job is not None:
            job.Close()


class AntigravityDispatcher(CodexNativeDispatcher):
    def __init__(self, runtime, config, *, client_factory=None):
        super().__init__(runtime, config, client_factory=client_factory or AntigravityPlannerClient.from_config)
