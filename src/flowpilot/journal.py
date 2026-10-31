"""Local dispatch checkpoints without commands, payloads or result text on disk."""

import hashlib
import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path

from .models import AutomationError

_HASH = re.compile(r"[0-9a-f]{64}")
_KIND = re.compile(r"[a-z][a-z0-9_]{0,63}")
_STATES = {"prepared", "dispatched", "verified", "failed", "uncertain"}


def _plain(value):
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    if is_dataclass(value):
        return _plain(asdict(value))
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise AutomationError("Task fingerprint contains unsupported local binding data.")


def fingerprint(value):
    encoded = json.dumps(_plain(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _plan_identity(plan):
    steps = getattr(plan, "steps", None)
    if not isinstance(plan.command, str) or not plan.command or len(plan.command) > 4000:
        raise AutomationError("Task journal needs a bounded command identity.")
    if steps is not None and not 0 < len(steps) <= 20:
        raise AutomationError("Task journal needs between one and twenty steps.")
    body = {"command": plan.command, "steps": [{"kind": step.kind, "args": step.args} for step in steps] if steps is not None else None}
    return fingerprint(body), fingerprint(plan.command), "precise" if steps is not None else "goal", len(steps) if steps is not None else 20


class TaskJournal:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._lock = threading.RLock()
        self._live = set()
        self._retry_authorized = set()

    def _path(self, task_id):
        try:
            if not isinstance(task_id, str) or str(uuid.UUID(task_id)) != task_id:
                raise ValueError
        except (ValueError, AttributeError):
            raise AutomationError("Task identity must be a canonical UUID.") from None
        path = self.root / f"{task_id}.json"
        if path.resolve().parent != self.root:
            raise AutomationError("Task identity resolves outside its journal directory.")
        return path

    def _write(self, task_id, state):
        target = self._path(task_id)
        temporary = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".tmp", dir=self.root, delete=False) as output:
                temporary = Path(output.name)
                json.dump(state, output, sort_keys=True, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
        except OSError:
            raise AutomationError("Could not persist task receipt; no new input may be dispatched.") from None
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def begin(self, plan):
        plan_hash, command_hash, mode, count = _plan_identity(plan)
        task_id = str(uuid.uuid4())
        with self._lock:
            self._write(task_id, {"version": 2, "task_id": task_id, "plan_sha256": plan_hash,
                "command_sha256": command_hash, "mode": mode, "step_count": count, "status": "active", "steps": {},
                "outcome": None})
            self._live.add(task_id)
        return task_id

    def load(self, task_id):
        with self._lock:
            try:
                target = self._path(task_id)
                if target.stat().st_size > 32768:
                    raise ValueError
                state = json.loads(target.read_text(encoding="utf-8"))
                expected = {"version", "task_id", "plan_sha256", "command_sha256", "mode", "step_count", "status", "steps"}
                if state.get("version") == 2:
                    expected.add("outcome")
                if (set(state) != expected or state["version"] not in (1, 2) or state["task_id"] != task_id
                    or not _HASH.fullmatch(state["plan_sha256"]) or not _HASH.fullmatch(state["command_sha256"])
                    or state["mode"] not in ("precise", "goal") or type(state["step_count"]) is not int
                    or not 0 < state["step_count"] <= 20 or state["status"] not in ("active", "failed", "uncertain", "complete")
                    or not isinstance(state["steps"], dict) or len(state["steps"]) > state["step_count"]):
                    raise ValueError
                outcome = state.get("outcome")
                if outcome is not None:
                    if (not isinstance(outcome, dict)
                        or set(outcome) != {"goal_sha256", "requirements", "verified", "evidence_sha256", "evidence_classes"}
                        or not _HASH.fullmatch(outcome["goal_sha256"])
                        or outcome["goal_sha256"] != state["command_sha256"]
                        or not _HASH.fullmatch(outcome["evidence_sha256"])
                        or type(outcome["requirements"]) is not int or not 1 <= outcome["requirements"] <= 20
                        or outcome["verified"] != outcome["requirements"]
                        or not isinstance(outcome["evidence_classes"], list)
                        or not outcome["evidence_classes"]
                        or any(value not in ("code", "operation", "human") for value in outcome["evidence_classes"])):
                        raise ValueError
                for key, step in state["steps"].items():
                    if (not re.fullmatch(r"0|[1-9]\d?", key) or int(key) >= state["step_count"]
                        or set(step) != {"index", "kind", "status", "retry_safe", "dispatched", "action_sha256", "error_type"}
                        or step["index"] != int(key) or not _KIND.fullmatch(step["kind"])
                        or step["status"] not in _STATES or type(step["retry_safe"]) is not bool
                        or type(step["dispatched"]) is not bool or not _HASH.fullmatch(step["action_sha256"])
                        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}|", step["error_type"])):
                        raise ValueError
                    if task_id not in self._live and step["status"] == "dispatched":
                        step["status"], state["status"] = "uncertain", "uncertain"
                return state
            except AutomationError:
                raise
            except (OSError, ValueError, TypeError, KeyError):
                raise AutomationError("Task journal is missing, corrupt or invalid; no receipt is trusted.") from None

    @staticmethod
    def _index(state, index):
        if type(index) is not int or not 0 <= index < state["step_count"]:
            raise AutomationError("Task step index is outside its bounded plan.")
        return str(index)

    def prepared(self, task_id, index, action):
        with self._lock:
            state = self.load(task_id)
            key = self._index(state, index)
            previous = state["steps"].get(key)
            if previous and (previous["status"] == "verified" or previous["dispatched"] and (task_id, index) not in self._retry_authorized):
                raise AutomationError("A dispatched or uncertain task step cannot be replayed without a fresh safe resume check.")
            if not _KIND.fullmatch(action.kind):
                raise AutomationError("Task action has an invalid capability identity.")
            state["steps"][key] = {"index": index, "kind": action.kind, "status": "prepared", "retry_safe": bool(action.retry_safe),
                "dispatched": False, "action_sha256": fingerprint({"kind": action.kind, "args": action.args, "hwnd": action.target_hwnd}), "error_type": ""}
            state["status"] = "active"
            self._write(task_id, state)
            self._retry_authorized.discard((task_id, index))
            self._live.add(task_id)

    def _transition(self, task_id, index, status, error_type=""):
        with self._lock:
            state = self.load(task_id)
            key = self._index(state, index)
            step = state["steps"].get(key)
            if step is None:
                raise AutomationError("Task step has no prepared dispatch identity.")
            if status == "dispatched" and step["status"] != "prepared":
                raise AutomationError("Task dispatch must follow a prepared identity exactly once.")
            if status == "verified" and step["status"] != "dispatched":
                raise AutomationError("A verified task receipt must follow this live dispatch.")
            if step["status"] == "verified" and status != "verified":
                raise AutomationError("A completed verified step cannot be overwritten.")
            step.update(status=status, error_type=error_type)
            if status == "dispatched":
                step["dispatched"] = True
            if status in ("failed", "uncertain"):
                state["status"] = status
            self._write(task_id, state)

    def dispatched(self, task_id, index):
        self._transition(task_id, index, "dispatched")

    def verified(self, task_id, index):
        self._transition(task_id, index, "verified")

    def failed(self, task_id, index, error, uncertain=True):
        self._transition(task_id, index, "uncertain" if uncertain else "failed", type(error).__name__[:80])

    def complete(self, task_id, outcome=None):
        with self._lock:
            state = self.load(task_id)
            count = state["step_count"] if state["mode"] == "precise" else len(state["steps"])
            if state["mode"] == "goal":
                from dataclasses import asdict

                from .task_state import CompletionProof

                if (not isinstance(outcome, CompletionProof) or outcome.goal_sha256 != state["command_sha256"]
                    or not 1 <= outcome.requirements <= 20 or outcome.verified != outcome.requirements
                    or not outcome.evidence_classes or any(value not in ("code", "operation", "human") for value in outcome.evidence_classes)):
                    raise AutomationError("Goal completion requires a matching verified outcome proof for every original requirement.")
                state["version"], state["outcome"] = 2, asdict(outcome)
            elif not count:
                raise AutomationError("Task cannot complete without its requested steps.")
            if any(state["steps"].get(str(index), {}).get("status") != "verified" for index in range(count)):
                raise AutomationError("Task cannot complete until every dispatched plan step is verified.")
            state["status"] = "complete"
            self._write(task_id, state)
            self._live.discard(task_id)

    def resume(self, task_id, plan, recheck):
        with self._lock:
            state = self.load(task_id)
            if _plan_identity(plan)[0] != state["plan_sha256"]:
                raise AutomationError("Task plan changed; old dispatch receipts cannot authorize this plan.")
            if state["mode"] != "precise":
                raise AutomationError("A flexible goal needs fresh interpretation; automatic cross-run resume is unsupported.")
            for index in range(state["step_count"]):
                step = state["steps"].get(str(index))
                if step is None:
                    return index
                if step["status"] == "verified":
                    if not recheck(index, dict(step)):
                        raise AutomationError("Completed postcondition did not recheck; resume was refused.")
                    continue
                if not step["dispatched"]:
                    return index
                if not step["retry_safe"]:
                    raise AutomationError("Dispatched or uncertain side effects cannot be replayed on resume.")
                if not recheck(index, dict(step)):
                    raise AutomationError("Retry-safe target did not pass its fresh recheck; resume was refused.")
                self._retry_authorized.add((task_id, index))
                return index
            return state["step_count"]
