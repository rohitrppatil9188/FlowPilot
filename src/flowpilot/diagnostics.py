"""Bounded local operational records; never persist commands or desktop contents."""

import json
import math
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path


def _clean(event):
    record = {}
    for key in ("status", "phase", "kind", "error_type"):
        value = event.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z_]{1,50}", value):
            record[key] = value
    duration = event.get("duration_ms")
    if isinstance(duration, (int, float)) and math.isfinite(duration) and 0 <= duration <= 86400000:
        record["duration_ms"] = round(duration, 1)
    if isinstance(event.get("at"), str) and re.fullmatch(r"[0-9T:.+Z-]{10,40}", event["at"]):
        record["at"] = event["at"]
    return record


class Diagnostics:
    def __init__(self, path, limit=256):
        self.path, self.limit = Path(path), limit
        self.lock = threading.Lock()
        self.records = []
        try:
            if self.path.is_file() and self.path.stat().st_size <= 128000:
                values = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(values, list):
                    self.records = [_clean(value) for value in values[-limit:] if isinstance(value, dict)]
        except (OSError, ValueError):
            pass

    def record(self, event):
        value = _clean(event)
        value["at"] = datetime.now(UTC).isoformat(timespec="seconds")
        with self.lock:
            self.records = [*self.records, value][-self.limit :]
            temporary = self.path.with_suffix(".tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_text(json.dumps(self.records, indent=2), encoding="utf-8")
                temporary.replace(self.path)
                return True
            except OSError:
                # Reporting must never prevent cancellation or a desktop command.
                return False


class WorkflowTrace:
    """Opt-in local evidence of already-redacted selector requests and execution events.

    Unlike the default operational log this contains visible UI labels. It is
    enabled explicitly for a diagnostic session and never transmitted anywhere.
    """

    def __init__(self, path, maximum_bytes=2_000_000):
        self.path = Path(path)
        self.maximum_bytes = maximum_bytes
        self.task_id = None
        self.step = None

    def record(self, event):
        if event.get("status") == "task_started":
            self.task_id, self.step = event.get("task_id"), None
        if "step" in event:
            self.step = event["step"]
        record = {"task_id": self.task_id, "step": self.step, **event,
                  "at": datetime.now(UTC).isoformat(timespec="milliseconds"),
                  "monotonic_ns": time.perf_counter_ns()}
        try:
            line = json.dumps(record, ensure_ascii=True) + "\n"
            size = len(line.encode("utf-8"))
            if size > self.maximum_bytes:
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size + size > self.maximum_bytes:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
            return True
        except (OSError, TypeError, ValueError):
            return False
