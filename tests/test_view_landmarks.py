"""Current view evidence must reach the selector without becoming click targets."""

import json
import threading
from types import SimpleNamespace

from test_jev_goals import goal_selector

from flowpilot.models import Action, Observation
from flowpilot.native import NativeDesktop


def control(rid, kind, name, *, role="", level=80050, visible=True, password=False):
    def property_value(property_id):
        return {30101: role, 30173: level}[property_id]

    return SimpleNamespace(
        element_info=SimpleNamespace(
            control_type=kind, name=name, runtime_id=[rid],
            element=SimpleNamespace(CurrentIsPassword=password,
                                    GetCurrentPropertyValue=property_value),
        ),
        is_visible=lambda: visible, is_enabled=lambda: True,
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=25),
    )


def observing(controls):
    native = NativeDesktop.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10,
                                GetWindowText=lambda hwnd: "Unfamiliar work app")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    native.check_password = lambda c: None
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: controls)))
    return native


def test_current_headings_are_observed_separately_from_actions():
    native = observing([control(1, "Button", "Customize"),
                        control(2, "Text", "Schedule", role="heading", level=80051),
                        control(3, "Text", "Panel overview", level=80052)])
    state = native.observe()
    assert [c["name"] for c in getattr(state, "landmarks", [])] == ["Schedule", "Panel overview"]
    assert [c["name"] for c in state.controls] == ["Customize"]
    assert set(native._controls) == {(1,)}


def test_nonheading_and_hidden_or_password_content_is_not_view_evidence():
    native = observing([control(1, "Text", "private ordinary document text"),
                        control(2, "Text", "private hidden heading", role="heading", visible=False),
                        control(3, "Text", "private password heading", role="heading", password=True),
                        control(4, "Edit", "private editable content", role="heading", level=80051),
                        control(5, "Text", "Reports", role="heading", level=80051)])
    state = native.observe()
    assert [c["name"] for c in getattr(state, "landmarks", [])] == ["Reports"]


def test_missing_heading_properties_do_not_hide_valid_actions():
    c = control(1, "Text", "provider unavailable")
    c.element_info.element.GetCurrentPropertyValue = lambda _: (_ for _ in ()).throw(RuntimeError())
    native = observing([c, control(2, "Button", "Next")])
    assert [item["name"] for item in native.observe().controls] == ["Next"]


def test_native_heading_evidence_is_bounded_and_query_ranked():
    controls = [control(i, "Text", "Unrelated heading " + str(i), role="heading") for i in range(70)]
    controls.append(control(90, "Text", "Task board", role="heading"))
    state = observing(controls).observe(query="Open Task board")
    landmarks = getattr(state, "landmarks", [])
    assert landmarks and landmarks[0]["name"] == "Task board"
    assert len(landmarks) <= 20


def test_jev_receives_current_view_not_stale_history_or_private_values():
    captured = []
    state = Observation(10, "Work app", controls=[{"name": "Customize", "runtime_id": [1]}])
    state.landmarks = [
        {"name": "Schedule", "role": "heading", "type": "Text", "heading_level": 1,
         "runtime_id": [2], "value": "private-field-content", "text": "private-body"},
    ]
    action = Action("next", "click", {"label": "Customize"}, "Open Customize", 10)
    history = [{"verified": True, "kind": "click", "description": "Open Customize",
                "args": {"label": "Customize"}, "detail": "State changed"}]
    selector = goal_selector("done", capture=captured)
    selector.select_goal("Open Customize then go to Schedules", state, [action], history, threading.Event())
    desktop = captured[0]["state"]["desktop"]
    assert [item["name"] for item in desktop.get("landmarks", [])] == ["Schedule"]
    assert "private-field-content" not in json.dumps(captured)
    assert "private-body" not in json.dumps(captured)
    assert not any(item.get("name") == "Customize" for item in desktop["landmarks"])


def test_quoted_payload_echo_in_a_heading_stays_local():
    captured = []
    state = Observation(10, "Work app")
    state.landmarks = [{"name": "private-test-text", "role": "heading", "runtime_id": [2]}]
    action = Action("next", "type_text", {"text": "private-test-text",
                                          "_goal_payloads": ("private-test-text",)}, "Type [quoted text 1]", 10)
    goal_selector("next", capture=captured).select_goal("Write [quoted text 1]", state, [action], [], threading.Event())
    desktop = captured[0]["state"]["desktop"]
    assert desktop.get("landmarks")
    assert "private-test-text" not in json.dumps(captured)


def test_large_heading_snapshot_preserves_relevant_current_view_within_request_budget():
    captured = []
    state = Observation(10, "Work app")
    state.landmarks = [{"name": "Noise " + str(i) + "x" * 200, "role": "heading", "runtime_id": [i]}
                       for i in range(35)]
    state.landmarks.append({"name": "Planning board", "role": "heading", "runtime_id": [100]})
    action = Action("next", "click", {"label": "Tasks"}, "Open Tasks", 10)
    goal_selector("done", capture=captured).select_goal("Go to the Planning board", state, [action], [], threading.Event())
    desktop = captured[0]["state"]["desktop"]
    assert any(item.get("name") == "Planning board" for item in desktop.get("landmarks", []))
    assert len(json.dumps(captured[0]["state"], ensure_ascii=False)) <= 7500
