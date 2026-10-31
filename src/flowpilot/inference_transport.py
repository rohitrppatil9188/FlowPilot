"""Bounded HTTP waits that permit voice capture only during nonmutating inference.

Cancellation revokes the caller's result immediately. A socket already in flight
may finish later; its usage is retained and its result cannot cause OS input.
At most two provider requests run in this process and one per shared lane.
"""

import queue
import threading
import time

import httpx

from .models import AutomationError, Cancelled

_jobs = queue.SimpleQueue()
_slots = threading.BoundedSemaphore(2)
_pool_lock = threading.Lock()
_started = False


def pause(cancel, seconds, deadline_ns):
    """Inference backoff is also a safe voice-capture boundary."""
    if not hasattr(cancel, "checkpoint"):
        cancel.wait(min(seconds, max(0, (deadline_ns - time.monotonic_ns()) / 1e9)))
        InferenceTransport._check(cancel, deadline_ns)
        return
    until = min(deadline_ns, time.monotonic_ns() + int(seconds * 1e9))
    while time.monotonic_ns() < until:
        InferenceTransport._check(cancel, deadline_ns)
        if hasattr(cancel, "checkpoint"):
            cancel.checkpoint()
        cancel.wait(min(.02, max(0, (until - time.monotonic_ns()) / 1e9)))
    InferenceTransport._check(cancel, deadline_ns)


def _worker():
    while True:
        job = _jobs.get()
        try:
            job()
        finally:
            _slots.release()


def _submit(job):
    global _started
    if not _slots.acquire(blocking=False):
        raise AutomationError("Inference workers are busy with pending requests; no new request was sent.")
    with _pool_lock:
        if not _started:
            for index in range(2):
                threading.Thread(target=_worker, name=f"FlowPilotInference-{index}", daemon=True).start()
            _started = True
    _jobs.put(job)


def usage_of(response):
    try:
        if len(response.content) > 256 * 1024:
            return None
        value = response.json().get("usage")
        if isinstance(value, dict) and all(type(value.get(key)) is int and value[key] >= 0
                                           for key in ("input_tokens", "output_tokens")):
            return {key: value[key] for key in ("input_tokens", "output_tokens")}
        # Free planner uses the OpenAI-compatible usage vocabulary.
        if isinstance(value, dict) and all(type(value.get(key)) is int and value[key] >= 0
                                           for key in ("prompt_tokens", "completion_tokens")):
            return {"input_tokens": value["prompt_tokens"], "output_tokens": value["completion_tokens"]}
    except (ValueError, AttributeError, TypeError):
        pass
    return None


class InferenceTransport:
    def __init__(self, client, *, owns_client=False):
        self.client, self.owns_client = client, owns_client
        self._lock = threading.Lock()
        self._busy = self._closed = False
        self.attempts = []
        self.request_count = 0
        self.usage_totals = {"input_tokens": 0, "output_tokens": 0, "unknown_attempts": 0}

    @staticmethod
    def _check(cancel, deadline_ns):
        if cancel.is_set():
            raise Cancelled("Cancelled during inference; the result has no input authority.")
        if time.monotonic_ns() >= deadline_ns:
            raise AutomationError("Inference deadline expired; the result has no input authority.")

    def post(self, url, *, cancel, deadline_ns=None, on_response=None, **kwargs):
        deadline_ns = deadline_ns or time.monotonic_ns() + 15_000_000_000
        self._check(cancel, deadline_ns)
        # No effect can be in flight on this caller while it waits for a model.
        if hasattr(cancel, "checkpoint"):
            cancel.checkpoint()
        self._check(cancel, deadline_ns)
        with self._lock:
            if self._closed or self._busy:
                raise AutomationError("Inference lane is closed or has a request pending in flight.")
            self._busy = True
        done, result = threading.Event(), {}
        record = {"usage": None, "abandoned": False}
        remaining = max(.001, (deadline_ns - time.monotonic_ns()) / 1e9)
        kwargs["timeout"] = httpx.Timeout(remaining, connect=min(5, remaining))

        def request():
            started = time.perf_counter()
            try:
                response = self.client.post(url, **kwargs)
                result["response"] = response
                record.update(http_status=response.status_code, usage=usage_of(response))
                if record["usage"] is not None:
                    with self._lock:
                        self.usage_totals["unknown_attempts"] -= 1
                        for key in ("input_tokens", "output_tokens"):
                            self.usage_totals[key] += record["usage"][key]
                if on_response:
                    try:
                        on_response(response)
                    except Exception:
                        pass  # Accounting cannot authorize input or change a response.
            except Exception as error:
                result["error"] = error
                record["error_type"] = type(error).__name__
            finally:
                record["duration_ms"] = (time.perf_counter() - started) * 1000
                with self._lock:
                    self._busy = False
                    if self._closed and self.owns_client:
                        self.client.close()
                done.set()

        try:
            with self._lock:
                self.request_count += 1
                record["request_index"] = self.request_count
                self.attempts.append(record)
                self.attempts[:] = self.attempts[-256:]
                self.usage_totals["unknown_attempts"] += 1
            try:
                _submit(request)
            except Exception:
                with self._lock:
                    self._busy = False
                    self.usage_totals["unknown_attempts"] -= 1
                    record["not_sent"] = True
                raise
            while True:
                self._check(cancel, deadline_ns)
                if hasattr(cancel, "checkpoint"):
                    cancel.checkpoint()
                self._check(cancel, deadline_ns)
                if done.wait(min(.02, max(.001, (deadline_ns - time.monotonic_ns()) / 1e9))):
                    self._check(cancel, deadline_ns)
                    if "error" in result:
                        raise result["error"]
                    return result["response"]
        except (Cancelled, AutomationError):
            record["abandoned"] = True
            raise

    def close(self):
        # Never wait on a socket to close the UI. The owned client closes after
        # its bounded request returns; a late response remains data only.
        with self._lock:
            self._closed = True
            if not self._busy and self.owns_client:
                self.client.close()
