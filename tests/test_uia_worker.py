"""The actual helper process must obey cancellation, generations and deadlines."""

import os
import threading
import time

import pytest

from flowpilot.models import AutomationError, Cancelled, NoAvailableControl, StaleBinding


def service(operation, payload, cancel, deadline_ns):
    if operation == "unavailable":
        raise NoAvailableControl("No unambiguous editable control")
    if operation == "refused":
        raise AutomationError("Unsupported read-only binding")
    if operation == "stale":
        raise StaleBinding("Observed control changed")
    if operation == "provider_fault":
        raise RuntimeError("Unexpected provider fault")
    if operation == "hang":
        time.sleep(10)
    if operation == "exit":
        os._exit(4)
    if operation == "cooperate":
        while not cancel.is_set():
            time.sleep(.01)
        raise Cancelled("Request cancelled")
    return {"operation": operation, "payload": payload, "pid": os.getpid()}


def worker(**kwargs):
    from flowpilot.uia_worker import UIAWorker

    return UIAWorker(handler=service, **kwargs)


def test_calls_run_in_a_persistent_owned_process_and_return_plain_data():
    with worker() as helper:
        first = helper.call("echo", {"value": "one"}, deadline_ns=time.monotonic_ns() + 4_000_000_000)
        second = helper.call("echo", {"value": "two"})
        assert first["pid"] == second["pid"] != os.getpid()
        assert second["payload"] == {"value": "two"}


def test_hung_provider_has_a_bounded_deadline_and_invalidates_old_bindings():
    with worker() as helper:
        helper.call("echo", {})
        generation = helper.generation
        started = time.monotonic()
        with pytest.raises(AutomationError, match="deadline|unknown|timed"):
            helper.call("hang", {}, deadline_ns=time.monotonic_ns() + 150_000_000,
                        generation=generation, dispatched=True)
        assert time.monotonic() - started < 2
        helper.call("echo", {})
        with pytest.raises(AutomationError, match="generation|stale"):
            helper.call("echo", {}, generation=generation)


def test_worker_death_leaves_dispatch_unknown_and_cannot_blindly_replay():
    with worker() as helper:
        with pytest.raises(AutomationError, match="unknown|exited|lost"):
            helper.call("exit", {}, dispatched=True)
        assert helper.last_outcome == "unknown"
        assert helper.call("echo", {})["operation"] == "echo"


def test_cancelled_request_revokes_the_helper_before_another_batch():
    cancel = threading.Event()
    with worker() as helper:
        helper.call("echo", {})
        generation = helper.generation
        timer = threading.Timer(.05, cancel.set)
        timer.start()
        try:
            with pytest.raises(Cancelled):
                helper.call("cooperate", {}, cancel=cancel, generation=generation, dispatched=True)
        finally:
            timer.cancel()
        assert helper.last_outcome == "unknown"
        with pytest.raises(Cancelled):
            helper.call("echo", {}, cancel=cancel)


def test_live_objects_and_nonfinite_values_cannot_cross_the_boundary():
    with worker() as helper:
        for payload in ({"object": object()}, {"number": float("nan")}):
            with pytest.raises(AutomationError, match="plain|serial|finite"):
                helper.call("echo", payload)


@pytest.mark.parametrize("operation,error", [("unavailable", NoAvailableControl),
    ("refused", AutomationError), ("stale", StaleBinding)])
def test_expected_read_only_refusal_preserves_the_owner_and_other_current_bindings(operation, error):
    with worker() as helper:
        first = helper.call("echo", {})
        generation = helper.generation
        with pytest.raises(error):
            helper.call(operation, {}, generation=generation)
        assert helper.last_outcome == "refused"
        current = helper.call("echo", {}, generation=generation)
        assert current["pid"] == first["pid"] and helper.generation == generation


def test_refusal_after_dispatch_still_quarantines_the_owner_and_revokes_old_bindings():
    with worker() as helper:
        helper.call("echo", {})
        generation = helper.generation
        with pytest.raises(AutomationError):
            helper.call("refused", {}, generation=generation, dispatched=True)
        helper.call("echo", {})
        assert helper.generation != generation


def test_unexpected_provider_failure_still_restarts_a_read_only_owner():
    with worker() as helper:
        helper.call("echo", {})
        generation = helper.generation
        with pytest.raises(AutomationError):
            helper.call("provider_fault", {}, generation=generation)
        helper.call("echo", {})
        assert helper.generation != generation
