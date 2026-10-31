"""Threaded executor/capture boundaries without native input or GUI fixtures."""

import threading

from flowpilot.engine import Engine
from flowpilot.execution_control import ExecutionControl
from flowpilot.jev import DeterministicSelector
from flowpilot.models import Action, AutomationError, Cancelled, Intent, Observation, Plan, Result


class ReceiptBackend:
    def __init__(self, count):
        self.started = [threading.Event() for _ in range(count)]
        self.release = [threading.Event() for _ in range(count)]
        self.receipts = [threading.Event() for _ in range(count)]
        self.dispatched = []

    def observe(self):
        return Observation()

    def candidates(self, step, observation):
        return [Action(step.args["index"], "wait", dict(step.args), "Bounded fixture receipt", retry_safe=True)]

    def validate(self, action):
        pass

    def execute(self, action, cancel):
        index = int(action.args["index"])
        self.dispatched.append(index)
        self.started[index].set()
        if not self.release[index].wait(2):
            raise AssertionError("Fixture receipt was not released")
        self.receipts[index].set()
        return Result(True, "Fixture action receipt verified")


def run_thread(backend, control, emit=None):
    outcomes, finished = [], threading.Event()
    plan = Plan("Fixture bounded actions", tuple(Intent("wait", {"index": str(i)}) for i in range(len(backend.started))))

    def run():
        try:
            outcomes.append(Engine(backend, DeterministicSelector(), emit=emit).run(plan, control))
        except Exception as exc:
            outcomes.append(exc)
        finally:
            finished.set()

    worker = threading.Thread(target=run)
    worker.start()
    return worker, outcomes, finished


def cleanup(worker, backend, control):
    control.set()
    for release in backend.release:
        release.set()
    worker.join(2)
    assert not worker.is_alive(), "Fixture worker did not stop"


def test_capture_during_dispatch_waits_for_receipt_and_cancel_prevents_replay():
    backend, control = ReceiptBackend(2), ExecutionControl()
    worker, outcomes, finished = run_thread(backend, control)
    try:
        assert backend.started[0].wait(2)
        control.request_capture()
        assert not control.capture_ready.wait(0.05)
        assert not backend.receipts[0].is_set()
        assert not backend.started[1].is_set()
        backend.release[0].set()
        assert control.capture_ready.wait(2)
        assert backend.receipts[0].is_set()
        assert not finished.is_set()
        assert backend.dispatched == [0]
        control.set()
        assert finished.wait(2)
        worker.join(2)
        assert len(outcomes) == 1 and isinstance(outcomes[0], Cancelled)
        assert backend.dispatched == [0]
        assert not backend.started[1].is_set()
        assert not control.capture_requested.is_set()
        assert not control.capture_ready.is_set()
    finally:
        cleanup(worker, backend, control)


def test_repeated_capture_preserves_acknowledgment_and_cancels_next_boundary():
    backend, control = ReceiptBackend(3), ExecutionControl()
    worker, outcomes, finished = run_thread(backend, control)
    try:
        assert backend.started[0].wait(2)
        control.request_capture()
        control.request_capture()
        assert not control.capture_ready.is_set()
        backend.release[0].set()
        assert control.capture_ready.wait(2)
        control.request_capture()
        control.request_capture()
        assert control.capture_ready.is_set()
        assert not backend.started[1].is_set()
        control.release_capture()
        assert backend.started[1].wait(2)
        assert backend.dispatched == [0, 1]
        assert not control.capture_ready.is_set()
        control.request_capture()
        control.request_capture()
        assert not control.capture_ready.wait(0.05)
        backend.release[1].set()
        assert control.capture_ready.wait(2)
        assert backend.receipts[1].is_set()
        control.request_capture()
        assert control.capture_ready.is_set()
        control.set()
        assert finished.wait(2)
        worker.join(2)
        assert len(outcomes) == 1 and isinstance(outcomes[0], Cancelled)
        assert backend.dispatched == [0, 1]
        assert not backend.started[2].is_set()
        assert not control.capture_requested.is_set()
        assert not control.capture_ready.is_set()
    finally:
        cleanup(worker, backend, control)


def test_cancel_during_retry_backoff_does_not_acknowledge_capture_or_replay():
    class FailedReceiptBackend(ReceiptBackend):
        def execute(self, action, cancel):
            super().execute(action, cancel)
            raise AutomationError("Fixture idempotent action failed its receipt")

    backend, control = FailedReceiptBackend(2), ExecutionControl()
    retrying = threading.Event()

    def emit(event):
        if event.get("status") == "retry":
            retrying.set()

    worker, outcomes, finished = run_thread(backend, control, emit)
    try:
        assert backend.started[0].wait(2)
        control.request_capture()
        assert not control.capture_ready.wait(0.05)
        backend.release[0].set()
        assert retrying.wait(2)
        # Retry backoff belongs to the active action, not a focus-safe boundary.
        assert not control.capture_ready.is_set()
        control.set()
        assert finished.wait(2)
        worker.join(2)
        assert len(outcomes) == 1 and isinstance(outcomes[0], Cancelled)
        assert backend.dispatched == [0]
        assert not backend.started[1].is_set()
        assert not control.capture_requested.is_set()
        assert not control.capture_ready.is_set()
    finally:
        cleanup(worker, backend, control)
