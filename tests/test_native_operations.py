import threading
import time
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Cancelled, StaleBinding


def fixture_control(**patterns):
    calls = []
    control = SimpleNamespace(**patterns)
    control.element_info = SimpleNamespace(runtime_id=[4], name="Unfamiliar item", control_type="Custom")
    native = SimpleNamespace(control=lambda args, hwnd: control,
        gui=SimpleNamespace(GetForegroundWindow=lambda: 10), ensure_safe=lambda hwnd: None)
    request = {"hwnd": 10, "kind": "invoke", "control": {"runtime_id": [4], "name": "Unfamiliar item"},
               "args": {}, "foreground": 10}
    return native, control, calls, request


def execute(native, request, cancel=None):
    from flowpilot.native_operations import execute_operation

    return execute_operation(native, request, cancel or threading.Event(), time.monotonic_ns() + 1_000_000_000)


def test_invoke_receipt_proves_accepted_operation_and_not_the_user_goal():
    native, control, calls, request = fixture_control()
    control.iface_invoke = SimpleNamespace(Invoke=lambda: calls.append("invoke"))
    receipt = execute(native, request)
    assert calls == ["invoke"] and receipt.verified
    assert receipt.operation == "invoke" and receipt.evidence_class == "operation"
    assert receipt.effect_verified is False


def test_selection_is_not_reported_as_activation():
    pattern = SimpleNamespace(CurrentIsSelected=False)
    native, control, calls, request = fixture_control(iface_selection_item=pattern)
    pattern.Select = lambda: (calls.append("select"), setattr(pattern, "CurrentIsSelected", True))
    control.iface_invoke = SimpleNamespace(Invoke=lambda: calls.append("activate"))
    request["kind"] = "select"
    receipt = execute(native, request)
    assert calls == ["select"] and receipt.operation == "select" and receipt.effect_verified
    assert receipt.evidence_class == "code" and receipt.evidence["selected"] is True


def disappearing_selection(error=None):
    pattern = SimpleNamespace(CurrentIsSelected=False)
    native, control, calls, request = fixture_control(iface_selection_item=pattern)
    request["kind"] = "select"
    pattern.Select = lambda: calls.append("select")

    def bind(args, hwnd):
        if calls:
            raise error or StaleBinding("Selected menu item no longer exists.")
        return control

    native.control = bind
    return native, control, calls, request


@pytest.mark.parametrize("error", [
    StaleBinding("Selected menu item no longer exists."),
    StaleBinding("Menu item was replaced with a different runtime ID."),
    RuntimeError("UIA provider disconnected during readback."),
])
def test_disappearing_selection_reports_accepted_dispatch_without_replaying_or_claiming_state(error):
    native, control, calls, request = disappearing_selection(error)
    receipt = execute(native, request)
    assert calls == ["select"]
    assert receipt.verified and receipt.operation == "select"
    assert receipt.evidence_class == "operation" and receipt.effect_verified is False
    assert receipt.evidence["dispatch_accepted"] is True
    assert receipt.evidence["readback"] == "unavailable" and "selected" not in receipt.evidence
    assert "accepted" in receipt.detail.lower() and "readback unavailable" in receipt.detail.lower()


def test_accepted_selection_without_readback_cannot_complete_the_select_requirement():
    from flowpilot.goals import GoalContext
    from flowpilot.models import Action
    from flowpilot.task_state import TaskProgress

    native, control, calls, request = disappearing_selection()
    receipt = execute(native, request)
    state = TaskProgress.from_goal(GoalContext.from_text("Select Unfamiliar item"))
    state.record(Action("a", "select", {"control": request["control"]}, "Select", 10), receipt)
    assert state.remaining == ("r0",) and state.completion_status() == "unverified"
    with pytest.raises(AutomationError, match="unverified|completion proof"):
        state.proof()
    assert calls == ["select"]


def test_selection_with_a_stale_pre_dispatch_binding_never_dispatches():
    native, control, calls, request = disappearing_selection()

    def stale(args, hwnd):
        raise StaleBinding("Control changed before selection.")

    native.control = stale
    with pytest.raises(StaleBinding, match="before selection"):
        execute(native, request)
    assert calls == []


def test_already_selected_control_lost_during_readback_cannot_claim_a_dispatch():
    native, control, calls, request = disappearing_selection()
    control.iface_selection_item.CurrentIsSelected = True
    bindings = []

    def bind(args, hwnd):
        bindings.append(hwnd)
        if len(bindings) > 1:
            raise StaleBinding("Already-selected control disappeared.")
        return control

    native.control = bind
    with pytest.raises(StaleBinding, match="disappeared"):
        execute(native, request)
    assert calls == []


def test_selection_pattern_failure_is_not_an_accepted_dispatch_and_is_never_replayed():
    native, control, calls, request = disappearing_selection()

    def select():
        calls.append("select")
        raise RuntimeError("Provider rejected selection.")

    control.iface_selection_item.Select = select
    with pytest.raises(AutomationError, match="failed|replay"):
        execute(native, request)
    assert calls == ["select"]


@pytest.mark.parametrize(("boundary", "error", "reason"), [
    ("foreground", StaleBinding, "Foreground takeover"),
    ("cancel", Cancelled, "revoked"),
    ("deadline", AutomationError, "deadline expired"),
    ("pid", StaleBinding, "process changed"),
    ("title", StaleBinding, "title changed"),
    ("window", AutomationError, "Target window no longer exists"),
])
@pytest.mark.parametrize("when", ["after_select", "during_readback"])
def test_dispatched_selection_cannot_accept_lost_lease_or_window_identity(
    monkeypatch, boundary, error, reason, when
):
    import win32process

    from flowpilot import native_operations

    native, control, calls, request = disappearing_selection()
    state = {"foreground": 10, "pid": 44, "title": "Owned app", "now": 0, "window": True}
    cancel = threading.Event()
    request.update(pid=44, title="Owned app")
    native.gui.GetForegroundWindow = lambda: state["foreground"]
    native.gui.GetWindowText = lambda hwnd: state["title"]
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, state["pid"]))
    monkeypatch.setattr(native_operations.time, "monotonic_ns", lambda: state["now"])

    def ensure_safe(hwnd):
        if not state["window"]:
            raise AutomationError("Target window no longer exists.")

    def invalidate():
        if boundary == "cancel":
            cancel.set()
        else:
            state[{"deadline": "now"}.get(boundary, boundary)] = {
                "foreground": 22, "deadline": 2_000_000_000, "pid": 55,
                "title": "Replaced window", "window": False,
            }[boundary]

    def select():
        calls.append("select")
        if when == "after_select":
            invalidate()

    def bind(args, hwnd):
        if calls:
            invalidate()
            raise StaleBinding("Selected menu item disappeared during readback.")
        return control

    native.ensure_safe = ensure_safe
    native.control = bind
    control.iface_selection_item.Select = select
    with pytest.raises(error, match=reason):
        execute(native, request, cancel)
    assert calls == ["select"]


@pytest.mark.parametrize("identity", ["pid", "title"])
def test_selection_refuses_changed_request_window_identity_before_dispatch(monkeypatch, identity):
    import win32process

    native, control, calls, request = disappearing_selection()
    request.update(pid=44, title="Owned app")
    native.gui.GetWindowText = lambda hwnd: "Other window" if identity == "title" else "Owned app"
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId",
                        lambda hwnd: (1, 55 if identity == "pid" else 44))
    with pytest.raises(StaleBinding, match="process changed|title changed"):
        execute(native, request)
    assert calls == []


def test_readable_unselected_state_is_not_promoted_to_accepted_only_evidence(monkeypatch):
    from flowpilot import native_operations

    native, control, calls, request = disappearing_selection()
    now = [0]
    monkeypatch.setattr(native_operations.time, "monotonic_ns", lambda: now[0])

    def bind(args, hwnd):
        if calls:
            now[0] = 950_000_000
        return control

    native.control = bind
    receipt = execute(native, request)
    assert calls == ["select"]
    assert receipt.verified is False and receipt.effect_verified is False
    assert receipt.evidence_class == "code" and receipt.evidence["selected"] is False


def test_a_disappearing_toggle_cannot_use_the_selection_dispatch_fallback():
    pattern = SimpleNamespace(CurrentToggleState=0)
    native, control, calls, request = fixture_control(iface_toggle=pattern)
    request.update(kind="set_toggle", args={"state": True})
    pattern.Toggle = lambda: calls.append("toggle")

    def bind(args, hwnd):
        if calls:
            raise StaleBinding("Toggle changed after dispatch.")
        return control

    native.control = bind
    with pytest.raises(StaleBinding, match="Toggle changed"):
        execute(native, request)
    assert calls == ["toggle"]


@pytest.mark.parametrize("already", [False, True])
def test_requested_two_state_toggle_is_idempotent_and_reads_exact_state(already):
    pattern = SimpleNamespace(CurrentToggleState=int(already))
    native, control, calls, request = fixture_control(iface_toggle=pattern)
    pattern.Toggle = lambda: (calls.append("toggle"), setattr(pattern, "CurrentToggleState", 1))
    request.update(kind="set_toggle", args={"state": True})
    receipt = execute(native, request)
    assert receipt.verified and receipt.effect_verified
    assert calls == ([] if already else ["toggle"])
    assert receipt.evidence["checked"] == 1


def test_indeterminate_toggle_is_refused_without_cycling_or_inventing_a_state():
    native, control, calls, request = fixture_control(iface_toggle=SimpleNamespace(
        CurrentToggleState=2, Toggle=lambda: calls.append("toggle")))
    request.update(kind="set_toggle", args={"state": False})
    with pytest.raises(AutomationError, match="two-state|indeterminate"):
        execute(native, request)
    assert not calls


def test_user_foreground_takeover_refuses_input():
    native, control, calls, request = fixture_control(iface_invoke=SimpleNamespace(Invoke=lambda: calls.append("invoke")))
    native.gui.GetForegroundWindow = lambda: 22
    with pytest.raises(StaleBinding, match="foreground|takeover"):
        execute(native, request)
    assert not calls


def test_revoked_input_lease_dispatches_no_pattern_operation():
    native, control, calls, request = fixture_control(iface_invoke=SimpleNamespace(Invoke=lambda: calls.append("invoke")))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        execute(native, request, cancel)
    assert not calls


def test_expand_reads_the_requested_expanded_state():
    pattern = SimpleNamespace(CurrentExpandCollapseState=0)
    native, control, calls, request = fixture_control(iface_expand_collapse=pattern)
    pattern.Expand = lambda: (calls.append("expand"), setattr(pattern, "CurrentExpandCollapseState", 1))
    request["kind"] = "expand"
    assert execute(native, request).effect_verified
    assert calls == ["expand"]


def test_automatic_tab_navigation_rechecks_the_structural_capability_before_selection():
    native, control, calls, request = fixture_control()
    pattern = SimpleNamespace(CurrentIsSelected=False)
    pattern.Select = lambda: calls.append("select")
    control.iface_selection_item = pattern
    native.navigation_selection = lambda c: c.element_info.control_type == "TabItem"
    request.update(kind="select", args={"_navigation_select": True})
    with pytest.raises(StaleBinding, match="navigation|tab"):
        execute(native, request)
    assert calls == []


def test_automatic_tab_navigation_reads_the_selected_state_without_invoking():
    native, control, calls, request = fixture_control()
    control.element_info.control_type = "TabItem"
    native.navigation_selection = lambda c: c.element_info.control_type == "TabItem"
    pattern = SimpleNamespace(CurrentIsSelected=False)
    pattern.Select = lambda: (calls.append("select"), setattr(pattern, "CurrentIsSelected", True))
    control.iface_selection_item = pattern
    control.iface_invoke = SimpleNamespace(Invoke=lambda: calls.append("invoke"))
    request.update(kind="select", args={"_navigation_select": True})
    assert execute(native, request).effect_verified
    assert calls == ["select"]


def test_actor_validation_refuses_navigation_capability_drift_before_policy_check(monkeypatch):
    import win32process

    from flowpilot import uia_worker

    native, control, calls, request = fixture_control()
    native.gui.GetWindowText = lambda hwnd: "Owned app"
    native.navigation_selection = lambda c: False
    monkeypatch.setattr(uia_worker, "_desktop", native)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    request.update(kind="select", args={"_navigation_select": True}, pid=44, title="Owned app", owner_pid=999)
    with pytest.raises(StaleBinding, match="navigation|tab"):
        uia_worker.native_request("validate", request, threading.Event(), time.monotonic_ns() + 1_000_000_000)
    assert calls == []
