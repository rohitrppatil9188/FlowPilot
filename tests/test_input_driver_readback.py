"""The UI-only driver must not mistake queued keystrokes for an execution receipt."""

import importlib.util
from pathlib import Path

import pytest


def driver():
    spec = importlib.util.spec_from_file_location(
        "flowpilot_input_only_driver", Path(__file__).parents[1] / "scripts/input_only_driver.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert callable(getattr(module, "wait_for_exact_input", None)), "Bounded asynchronous input readback is missing"
    return module


def test_queued_last_characters_are_rechecked_without_retyping(monkeypatch):
    module = driver()
    text = iter(["Open Qod", "Open Qoder"])
    clock = [0.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    assert module.wait_for_exact_input("Open Qoder", lambda: next(text), lambda: True)


def test_nonmatching_text_is_bounded_and_does_not_claim_no_execution(monkeypatch):
    module = driver()
    clock = [0.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    with pytest.raises(RuntimeError, match="may already have submitted"):
        module.wait_for_exact_input("Open Qoder", lambda: "Open Qod", lambda: True)
    assert 0.3 <= clock[0] <= 0.4


def test_lost_input_ownership_never_accepts_a_previous_text_readback():
    module = driver()
    reads = []
    with pytest.raises(RuntimeError, match="may already have submitted"):
        module.wait_for_exact_input("Open Qoder", lambda: reads.append(True) or "Open Qoder", lambda: False)
    assert reads == []


def test_atomic_entry_submits_only_after_exact_owned_readback():
    module = driver()
    value = [""]
    events = []

    def write(command):
        events.append(("write", command))
        value[0] = command

    module.submit_atomic_input("Open Cline", lambda: value[0], lambda: True,
                               write, lambda: events.append(("enter", value[0])))
    assert events == [("write", "Open Cline"), ("enter", "Open Cline")]


@pytest.mark.parametrize("existing,owned", [("user draft", True), ("", False)])
def test_atomic_entry_preserves_existing_drafts_and_lost_ownership(existing, owned):
    module = driver()
    events = []
    with pytest.raises(RuntimeError):
        module.submit_atomic_input("Open Cline", lambda: existing, lambda: owned,
                                   lambda _: events.append("write"), lambda: events.append("enter"))
    assert events == []


def test_atomic_entry_does_not_submit_after_ownership_changes_during_write():
    module = driver()
    owned = [True]
    events = []

    def write(_):
        events.append("write")
        owned[0] = False

    with pytest.raises(RuntimeError, match="may already have submitted"):
        module.submit_atomic_input("Open Cline", lambda: "", lambda: owned[0],
                                   write, lambda: events.append("enter"))
    assert events == ["write"]
