import threading
from dataclasses import asdict
from types import SimpleNamespace

from flowpilot.backend import WindowsBackend
from flowpilot.models import Action, AutomationError, Intent, Observation


class Helper:
    generation = "current-worker"

    def __init__(self):
        self.requests = []

    def call(self, operation, payload, **kwargs):
        self.requests.append((operation, payload, kwargs))
        if operation == "observe":
            return asdict(Observation(10, "Owned app"))
        if operation == "validate":
            return {"valid": True}
        if operation == "focus":
            return {"focused": True}
        if operation == "clean_close_state":
            return {"state": None}
        return {"verified": True, "detail": "Selected", "operation": "select",
                "effect_verified": True, "evidence_class": "code", "evidence": {"selected": True}}


def backend():
    value = object.__new__(WindowsBackend)
    value.uia = Helper()
    value.native = SimpleNamespace(target=10, _launch_pending_app=None,
        gui=SimpleNamespace(GetWindowText=lambda hwnd: "Owned app"), ensure_safe=lambda hwnd: None,
        windows=lambda: [])
    value.candidate_cancel = threading.Event()
    value._active_browser = None
    return value


def test_runtime_observation_uses_the_supervised_actor_and_tags_its_generation():
    value = backend()
    observed = value.observe("Experiment board")
    assert observed.foreground == 10 and observed.uia_generation == "current-worker"
    assert value.uia.requests[0][0] == "observe"


def test_pattern_discovery_binds_typed_operations_without_a_control_type_recipe(monkeypatch):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    state = Observation(10, "Owned app", controls=[{"name": "Experiment board", "type": "Custom",
        "runtime_id": [4], "rect": [0, 0, 20, 20], "enabled": True, "patterns": ["invoke"]}])
    state.uia_generation = "current-worker"
    actions = value.candidates(Intent("invoke", {"runtime_id": [4]}), state)
    assert len(actions) == 1 and actions[0].kind == "invoke"
    assert actions[0].args["_uia_generation"] == "current-worker"
    assert actions[0].args["control"]["runtime_id"] == [4]


def test_typed_dispatch_crosses_only_plain_bound_data_and_preserves_receipt():
    value = backend()
    action = Action("a", "select", {"_uia_bound": True, "_uia_generation": "current-worker",
        "_pid": 44, "_title": "Owned app", "control": {"runtime_id": [4], "name": "Board"},
        "foreground": 10}, "Select Board", 10)
    receipt = value.execute(action, threading.Event())
    operation, payload, options = value.uia.requests[0]
    assert operation == "dispatch" and payload["kind"] == "select"
    assert options["generation"] == "current-worker" and options["dispatched"]
    assert receipt.effect_verified and receipt.evidence["selected"]


def test_precise_text_and_keyboard_bindings_are_owned_by_the_actor(monkeypatch):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    requests = []
    editor = {"runtime_id": [77], "name": "Destination", "type": "Edit", "rect": [1, 1, 20, 20]}

    def call(operation, payload, **kwargs):
        requests.append((operation, payload, kwargs))
        assert operation == "bind_input"
        return {"_editor" if payload["kind"] == "type_text" else "_keys_control": editor}

    value.uia.call = call
    state = Observation(10, "Owned app", uia_generation="current-worker")
    for kind, args in (("type_text", {"text": "exact local text"}), ("keys", {"keys": ["ctrl", "shift", "p"]})):
        actions = value.candidates(Intent(kind, args), state)
        assert len(actions) == 1 and actions[0].args["_actor_bound"]
        assert actions[0].args["_uia_generation"] == "current-worker"
    assert len(requests) == 2


def test_legacy_bound_validation_and_dispatch_stay_on_the_actor():
    value = backend()
    action = Action("legacy", "type_text", {"_actor_bound": True, "_uia_generation": "current-worker",
        "_pid": 44, "_title": "Owned app", "text": "local literal", "_editor": {
            "runtime_id": [77], "name": "Destination", "type": "Edit", "rect": [1, 1, 20, 20]}}, "Fill", 10)
    value.validate(action)
    result = value.execute(action, threading.Event())
    assert result.verified
    assert [request[0] for request in value.uia.requests] == ["legacy_validate", "legacy_dispatch"]
    assert value.uia.requests[1][1]["args"]["text"] == "local literal"
    assert value.uia.requests[1][2]["dispatched"]


def test_focus_and_clean_document_inspection_are_supervised_in_the_default_backend(monkeypatch):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    value._focus_window(10)
    value._clean_close_state(10)
    assert [request[0] for request in value.uia.requests] == ["focus", "clean_close_state"]


def test_review_handover_reacquires_only_the_same_bound_target_in_the_actor():
    value = backend()
    value.native.gui.GetForegroundWindow = lambda: 90
    action = Action("a", "invoke", {"_uia_bound": True, "_uia_generation": "current-worker",
        "_pid": 44, "_title": "Owned app", "control": {"runtime_id": [4], "name": "Schedule"},
        "foreground": 10}, "Schedule", 10)
    value.approval_completed(action, threading.Event())
    assert len(value.uia.requests) == 1
    operation, payload, options = value.uia.requests[0]
    assert operation == "focus_reviewed"
    assert payload["hwnd"] == 10 and payload["pid"] == 44 and payload["title"] == "Owned app"
    assert payload["review_foreground"] == 90 and payload["control"]["runtime_id"] == [4]
    assert options["generation"] == "current-worker"


def test_missing_accessibility_binding_does_not_capture_pixels_without_a_scope(monkeypatch):
    value = backend()
    value.vision = SimpleNamespace(find_text=lambda *args: (_ for _ in ()).throw(AssertionError("No unscoped OCR")))
    import pytest

    with pytest.raises(AutomationError, match="matching|structured|visual"):
        value.candidates(Intent("click", {"label": "Missing canvas target"}),
                         Observation(10, "Owned app", uia_generation="current-worker"))


def test_typed_tab_selection_preserves_the_existing_navigation_review_exemption(monkeypatch):
    import win32process

    from flowpilot.policy import confirmation_reason

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    tab = {"name": "Sessions", "type": "TabItem", "runtime_id": [8], "rect": [1, 2, 20, 30],
           "patterns": ["select"], "navigation_selection": True}
    state = Observation(10, "Owned app", controls=[tab], uia_generation="current-worker")
    action, = value.candidates(Intent("select", {"runtime_id": [8]}), state)
    assert confirmation_reason(action) is None
    value.validate(action)
    assert value.uia.requests[-1][1]["args"]["_navigation_select"] is True


def test_intent_cannot_claim_navigation_for_an_unclassified_selectable_item(monkeypatch):
    import win32process

    from flowpilot.policy import confirmation_reason

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    item = {"name": "Sessions", "type": "ListItem", "runtime_id": [8], "rect": [1, 2, 20, 30],
            "patterns": ["select"]}
    state = Observation(10, "Owned app", controls=[item], uia_generation="current-worker")
    action, = value.candidates(Intent("select", {"runtime_id": [8], "_navigation_select": True}), state)
    assert action.args.get("_navigation_select") is not True
    assert confirmation_reason(action)
