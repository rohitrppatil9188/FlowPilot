import json
import threading
from copy import deepcopy

import httpx
import pytest

from flowpilot.jev import JevSelector, SelectionError
from flowpilot.models import Action, Cancelled, Observation


def goal_selector(choice="focus", *, confidence=0.9, probability=0.95, answer=None, capture=None):
    def handle(request):
        body = json.loads(request.content)
        if capture is not None:
            capture.append(body)
        criteria = body["questions"]["action"]["criteria"]
        probabilities = dict.fromkeys(criteria, 0.0)
        if choice in probabilities:
            probabilities[choice] = probability
            other = "done" if choice == "stop" else "stop"
            probabilities[other] = 1 - probability
        else:
            probabilities["stop"] = 1.0
        result = answer or {
            "type": "choice",
            "choice": choice,
            "confidence": confidence,
            "probabilities": probabilities,
        }
        return httpx.Response(200, json={"model": "jev-test", "answers": {"action": result}})

    return JevSelector("private-test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))


def mixed_actions():
    return [
        Action("launch", "open_app", {"app": "paint"}, "Open Paint"),
        Action("focus", "focus_window", {"target": "Notepad"}, "Focus Notepad", target_hwnd=42),
        Action("click", "click", {"label": "Save"}, "Click Save", target_hwnd=42),
    ]


def test_goal_uses_supplied_goal_and_mixed_candidates_instead_of_first_candidate():
    body = []
    actions = mixed_actions()
    goal = "Bring my notes window forward and save the current document."
    selector = goal_selector(capture=body)
    action = selector.select_goal(
        goal,
        Observation(title="Untitled - Notepad", controls=[{"label": "Save"}]),
        actions,
        [],
        threading.Event(),
    )
    assert action is actions[1]
    assert body[0]["state"]["goal"] == goal
    assert "requested_step" not in body[0]["state"]
    assert body[0]["state"]["desktop"]["title"] == "Untitled - Notepad"
    question = body[0]["questions"]["action"]
    assert question["type"] == "choice"
    assert set(question["criteria"]) == {"launch", "focus", "click", "done", "stop"}
    assert "untrusted" in question["instructions"]
    assert selector.last_model == "jev-test"


def test_multiple_local_payloads_keep_distinct_safe_references_for_selection():
    body = []
    actions = [
        Action(
            "first",
            "type_text",
            {"text": "private first", "label": "Name", "_payload_index": 1},
            "Enter [quoted text 1]",
        ),
        Action(
            "second",
            "type_text",
            {"text": "private second", "label": "Name", "_payload_index": 2},
            "Enter [quoted text 2]",
        ),
    ]
    selector = goal_selector(choice="second", capture=body)
    assert (
        selector.select_goal("Put [quoted text 2] in Name", Observation(), actions, [], threading.Event())
        is actions[1]
    )
    criteria = body[0]["questions"]["action"]["criteria"]
    assert criteria["first"]["args"]["payload_index"] == 1
    assert criteria["second"]["args"]["payload_index"] == 2
    assert "quoted text 2" in criteria["second"]["description"]
    assert "private first" not in json.dumps(body) and "private second" not in json.dumps(body)


def test_known_literals_are_redacted_in_query_paths_echoed_desktop_and_history():
    body = []
    secret, path = "private-query-needle", "D:/Private/sensitive-name.txt"
    literals = (secret, path)
    actions = [
        Action("search", "web_search", {"query": secret, "_goal_payloads": literals}, "Search for " + secret),
        Action("save", "save_document", {"path": path, "_goal_payloads": literals}, "Save to " + path),
    ]
    history = [
        {
            "verified": True,
            "kind": "web_search",
            "args": {"query": secret, "_goal_payloads": literals},
            "description": "Search for " + secret,
            "detail": "Opened " + path,
        }
    ]
    observation = Observation(title=secret, windows=[{"title": path}], controls=[{"name": secret}])
    selector = goal_selector(choice="save", capture=body)
    selector.select_goal("Save to [quoted text 2]", observation, actions, history, threading.Event())
    outgoing = json.dumps(body)
    assert secret not in outgoing and path not in outgoing
    assert "quoted text 1" in outgoing and "quoted text 2" in outgoing


def test_goal_metadata_and_verified_history_keep_literal_text_and_internal_args_local():
    body = []
    text = "private-document-content"
    action = Action(
        "input",
        "type_text",
        {
            "text": text,
            "label": "Project notes",
            "signature": "private-signature",
            "executable": "private-executable",
            "_internal": "private-internal",
            "control": {"label": "Project notes", "text": text, "_identity": "private-identity"},
        },
        "Write " + text + " into notes",
        target_hwnd=42,
    )
    history = [
        {
            "verified": True,
            "kind": "type_text",
            "description": "Wrote " + text,
            "args": dict(action.args),
            "target_hwnd": 42,
            "detail": "Inserted " + text,
        },
        {
            "verified": False,
            "kind": "click",
            "description": "Unverified Save click",
            "args": {"label": "Save"},
            "target_hwnd": 42,
            "detail": "Unconfirmed",
        },
    ]
    selected = goal_selector("input", capture=body).select_goal(
        "Enter [user text] into Project notes", Observation(), [action], history, threading.Event()
    )
    assert selected is action
    sent = json.dumps(body[0])
    for private in (text, "private-signature", "private-executable", "private-internal", "private-identity"):
        assert private not in sent
    metadata = body[0]["questions"]["action"]["criteria"]["input"]
    assert "Project notes" in metadata["description"]
    assert "42" in metadata["description"]
    assert metadata["args"]["control"] == {"label": "Project notes"}
    assert len(body[0]["state"]["history"]) == 1
    assert body[0]["state"]["history"][0]["verified"] is True
    assert selected.args["text"] == text


def test_goal_can_select_a_candidate_after_the_first_twelve():
    actions = [
        Action(f"a-{i}", "focus_window", {"target": f"Window {i}"}, f"Focus window {i}") for i in range(15)
    ]
    selected = goal_selector("a-14").select_goal(
        "Focus window 14", Observation(), actions, [], threading.Event()
    )
    assert selected is actions[14]


def test_done_is_a_confident_finite_choice_and_does_not_invent_executable_arguments():
    done = goal_selector("done").select_goal(
        "Bring notes forward",
        Observation(title="Notes - Notepad"),
        mixed_actions(),
        [
            {
                "verified": True,
                "kind": "focus_window",
                "description": "Focus notes",
                "args": {},
                "target_hwnd": 42,
                "detail": "Notes window is foreground",
            }
        ],
        threading.Event(),
    )
    assert done == Action("done", "goal_done", {}, "Goal appears complete")


@pytest.mark.parametrize("confidence,probability", [(0.2, 0.95), (0.95, 0.2)])
def test_done_below_either_safety_threshold_is_rejected(confidence, probability):
    with pytest.raises(SelectionError, match="threshold"):
        goal_selector("done", confidence=confidence, probability=probability).select_goal(
            "Finish notes", Observation(), mixed_actions(), [], threading.Event()
        )


@pytest.mark.parametrize("choice", ["stop", "invented"])
def test_stop_and_unavailable_goal_choices_do_not_return_an_action(choice):
    with pytest.raises(SelectionError):
        goal_selector(choice).select_goal(
            "Finish notes", Observation(), mixed_actions(), [], threading.Event()
        )


@pytest.mark.parametrize(
    "answer",
    [
        {
            "type": "choice",
            "choice": "focus",
            "confidence": True,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "done": 0.0, "stop": 0.05},
        },
        {
            "type": "choice",
            "choice": "focus",
            "confidence": 0.9,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "stop": 0.05},
        },
        {
            "type": "choice",
            "choice": "focus",
            "confidence": 0.9,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "done": 0.95, "stop": 0.05},
        },
        {
            "type": "choice",
            "choice": [],
            "confidence": 0.9,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "done": 0.0, "stop": 0.05},
        },
        {
            "type": "boolean",
            "choice": "focus",
            "confidence": 0.9,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "done": 0.0, "stop": 0.05},
        },
        {
            "type": "choice",
            "choice": "focus",
            "confidence": 10**400,
            "probabilities": {"launch": 0.0, "focus": 0.95, "click": 0.0, "done": 0.0, "stop": 0.05},
        },
    ],
)
def test_goal_requires_valid_choice_response_with_every_probability(answer):
    with pytest.raises(SelectionError, match="invalid structured"):
        goal_selector(answer=answer).select_goal(
            "Finish notes", Observation(), mixed_actions(), [], threading.Event()
        )


@pytest.mark.parametrize("ids", [("same", "same"), ("stop",), ("done",), ("",)])
def test_duplicate_reserved_and_empty_candidate_ids_are_rejected_before_http(ids):
    body = []
    actions = [Action(ident, "focus_window", {}, "Focus notes") for ident in ids]
    with pytest.raises(SelectionError):
        goal_selector(capture=body).select_goal("Focus notes", Observation(), actions, [], threading.Event())
    assert not body


def test_goal_choice_contract_accepts_253_candidates_without_truncation():
    body = []
    actions = [Action(f"a-{i}", "focus_window", {}, f"Focus window {i}") for i in range(253)]
    selected = goal_selector("a-252", capture=body).select_goal(
        "Focus window 252", Observation(), actions, [], threading.Event()
    )
    assert selected is actions[-1]
    assert len(body[0]["questions"]["action"]["criteria"]) == 255


def test_goal_choice_contract_rejects_254_candidates_before_http():
    body = []
    actions = [Action(f"a-{i}", "focus_window", {}, f"Focus window {i}") for i in range(254)]
    with pytest.raises(SelectionError, match="253"):
        goal_selector(capture=body).select_goal("Focus notes", Observation(), actions, [], threading.Event())
    assert not body


def test_goal_cancellation_before_http_has_no_selection_request():
    body = []
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        goal_selector(capture=body).select_goal("Finish notes", Observation(), mixed_actions(), [], cancel)
    assert not body


def test_goal_reuses_bounded_http_retries_and_preserves_backoff():
    calls = []

    class NoWaitCancel:
        def __init__(self):
            self.delays = []

        def is_set(self):
            return False

        def wait(self, seconds):
            self.delays.append(seconds)
            return False

    def handle(request):
        calls.append(json.loads(request.content))
        if len(calls) < 3:
            return httpx.Response(429 if len(calls) == 1 else 503)
        return httpx.Response(
            200,
            json={
                "model": "jev-test",
                "answers": {
                    "action": {
                        "type": "choice",
                        "choice": "focus",
                        "confidence": 0.9,
                        "probabilities": {
                            "launch": 0.0,
                            "focus": 0.95,
                            "click": 0.0,
                            "done": 0.0,
                            "stop": 0.05,
                        },
                    }
                },
            },
        )

    selector = JevSelector("private-test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))
    cancel = NoWaitCancel()
    actions = mixed_actions()
    assert selector.select_goal("Bring notes forward", Observation(), actions, [], cancel) is actions[1]
    assert len(calls) == 3
    assert cancel.delays == [0.5, 1.0]


def test_goal_cancellation_after_http_does_not_return_the_selected_action():
    cancel = threading.Event()

    def handle(request):
        cancel.set()
        return httpx.Response(
            200,
            json={
                "model": "jev-test",
                "answers": {
                    "action": {
                        "type": "choice",
                        "choice": "focus",
                        "confidence": 0.9,
                        "probabilities": {
                            "launch": 0.0,
                            "focus": 0.95,
                            "click": 0.0,
                            "done": 0.0,
                            "stop": 0.05,
                        },
                    }
                },
            },
        )

    selector = JevSelector("private-test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(Cancelled, match="inference"):
        selector.select_goal("Bring notes forward", Observation(), mixed_actions(), [], cancel)


@pytest.mark.parametrize("position", [35, 65])
def test_goal_retains_late_current_binding_and_conflicting_payload_evidence(position):
    body = []
    payload = "private-model-name"
    controls = [
        {"name": "Unrelated " + str(i) + "x" * 115, "type": "Button", "runtime_id": [i], "rect": [0, 0, 100, 100]}
        for i in range(80)
    ]
    controls[position] = {"name": payload + " selected", "type": "RadioButton", "runtime_id": [500], "selected": True}
    controls[position + 1] = {"name": payload + " not selected", "type": "RadioButton", "runtime_id": [501], "selected": False}
    action = Action("choose", "click", {"label": payload, "runtime_id": [500], "_goal_payloads": (payload,)}, "Choose model", 42)
    observation = Observation(42, "Model picker", controls=controls)
    before = deepcopy(observation)
    goal_selector("choose", capture=body).select_goal("Select [quoted text 1]", observation, [action], [], threading.Event())
    current = body[0]["state"]["desktop"]["controls"]
    assert {tuple(c["runtime_id"]) for c in current} >= {(500,), (501,)}
    assert next(c for c in current if c["runtime_id"] == [501])["selected"] is False
    assert payload not in json.dumps(body)
    assert observation == before


def test_goal_ranks_recent_verified_result_and_actual_target_from_complete_observation():
    body = []
    action = Action("choose", "click", {"label": "Model menu"}, "Choose model", 900)
    history = [{"verified": True, "kind": "click", "args": {"label": "Research mode"}, "detail": "Research mode selection verified", "target_hwnd": 900}]
    controls = [{"name": "Noise " + str(i) + "x" * 115, "runtime_id": [i]} for i in range(75)]
    controls.append({"name": "Research mode unavailable", "runtime_id": [800], "enabled": False})
    windows = [{"hwnd": i, "title": "Background " + str(i)} for i in range(30)]
    windows.append({"hwnd": 900, "title": "Model picker"})
    observation = Observation(900, "Model picker", windows=windows, controls=controls)
    goal_selector("choose", capture=body).select_goal("Choose a model", observation, [action], history, threading.Event())
    desktop = body[0]["state"]["desktop"]
    assert any(w["hwnd"] == 900 for w in desktop["windows"])
    assert any(c["runtime_id"] == [800] and c["enabled"] is False for c in desktop["controls"])
    assert len(json.dumps(body[0]["state"], ensure_ascii=False)) <= 7500


def test_goal_current_control_never_uses_replaced_binding_as_desktop_evidence():
    body = []
    action = Action("choose", "click", {"name": "Old selected model", "label": "Old selected model", "runtime_id": [500]}, "Choose model", 42)
    history = [{"verified": True, "kind": "click", "args": dict(action.args), "detail": "Old selected model verified", "target_hwnd": 42}]
    controls = [{"name": "Noise " + str(i) + "x" * 115, "runtime_id": [i]} for i in range(75)]
    controls.append({"name": "Replacement model not selected", "runtime_id": [501], "selected": False})
    goal_selector("choose", capture=body).select_goal("Choose Replacement model", Observation(42, "Model picker", controls=controls), [action], history, threading.Event())
    desktop = body[0]["state"]["desktop"]
    assert any(c["runtime_id"] == [501] and c["selected"] is False for c in desktop["controls"])
    assert not any(c["runtime_id"] == [500] for c in desktop["controls"])
    assert "current" in body[0]["questions"]["action"]["instructions"].lower()


def test_goal_never_serializes_document_bodies_or_field_contents():
    body = []
    observation = Observation(
        42, "Editor",
        windows=[{"hwnd": 42, "title": "Editor", "body": "private-window-body"}],
        controls=[{"name": "Name", "type": "Edit", "runtime_id": [1], "value": "private-field-value", "text": "private-control-text", "document": "private-document-body"}],
        browser={"url": "https://example.test", "title": "Form", "body": "private-page-body", "controls": [{"role": "textbox", "name": "Name", "value": "private-browser-value", "text": "private-browser-text"}]},
    )
    action = Action("input", "type_text", {"text": "private-known-echo", "label": "Name", "_goal_payloads": ("private-known-echo",)}, "Fill Name", 42)
    before = deepcopy(observation)
    goal_selector("input", capture=body).select_goal("Fill Name", observation, [action], [], threading.Event())
    outgoing = json.dumps(body)
    for private in ("private-window-body", "private-field-value", "private-control-text", "private-document-body", "private-page-body", "private-browser-value", "private-browser-text", "private-known-echo"):
        assert private not in outgoing
    assert observation == before


def test_goal_managed_browser_retains_late_goal_labels_without_private_values():
    body = []
    browser = {"title": "Settings", "url": "https://example.test", "controls": [{"name": "Noise " + str(i) + "x" * 115, "role": "button"} for i in range(90)]}
    browser["controls"].append({"name": "Research mode unavailable", "role": "radio", "checked": False, "value": "private-field"})
    action = Action("choose", "browser_click", {"label": "Research mode"}, "Choose mode")
    goal_selector("choose", capture=body).select_goal("Select Research mode", Observation(browser=browser), [action], [], threading.Event())
    sent = body[0]["state"]["desktop"]["managed_browser"]["controls"]
    assert any(c["name"] == "Research mode unavailable" and c["checked"] is False for c in sent)
    assert "private-field" not in json.dumps(body)
    assert len(json.dumps(body[0]["state"], ensure_ascii=False)) <= 7500


def test_request_body_compaction_does_not_mutate_supplied_state():
    state = {"goal": "Choose model", "desktop": {"controls": [{"name": "Noise" + "x" * 115} for _ in range(80)], "windows": [{"hwnd": i, "title": "Window"} for i in range(15)]}}
    before = deepcopy(state)
    selector = goal_selector()
    selector.body(state, {"choose": {}}, "Choose current evidence")
    assert state == before


def test_long_known_echo_is_redacted_before_bounded_label_clipping():
    body = []
    payload = "PRIVATE-CONTENT-" * 50
    action = Action("choose", "click", {"label": "Model", "_goal_payloads": (payload,)}, "Choose model", 42)
    observation = Observation(42, "Picker", controls=[{"name": payload + " selected", "runtime_id": [500], "selected": True}])
    goal_selector("choose", capture=body).select_goal("Choose model", observation, [action], [], threading.Event())
    outgoing = json.dumps(body)
    assert payload[:80] not in outgoing
    assert "[quoted text 1] selected" in outgoing


def test_long_known_literals_in_candidate_and_verified_result_do_not_leak_prefixes():
    body = []
    payload = "PRIVATE-CONTENT-" * 100
    action = Action("choose", "click", {"label": "Model", "_goal_payloads": (payload,)}, "Choose " + payload, 42)
    history = [{"verified": True, "kind": "click", "args": dict(action.args), "description": "Selected " + payload, "detail": "Selection verified: " + payload, "target_hwnd": 42}]
    goal_selector("choose", capture=body).select_goal("Choose model", Observation(42, "Picker"), [action], history, threading.Event())
    outgoing = json.dumps(body)
    assert payload[:80] not in outgoing
    assert "[quoted text 1]" in outgoing


def test_compacted_goal_keeps_latest_verified_result_and_reports_omitted_coverage():
    body = []
    actions = [Action("choose", "click", {"label": "Research mode", "runtime_id": [900]}, "Choose mode", 42)]
    history = [{"verified": True, "kind": "click", "args": {"label": "Research mode"}, "detail": "Research mode selection verified", "target_hwnd": 42}]
    controls = [{"name": "Background " + str(i) + "x" * 115, "runtime_id": [i], "rect": [0, 0, 100, 100], "type": "Button"} for i in range(90)]
    controls.append({"name": "Research mode not selected", "runtime_id": [900], "selected": False})
    observation = Observation(42, "Picker", controls=controls)
    goal_selector("choose", capture=body).select_goal("Choose Research mode", observation, actions, history, threading.Event())
    state = body[0]["state"]
    assert state["history"][-1]["detail"] == "Research mode selection verified"
    counts = state["desktop"]["evidence_counts"]
    assert counts["controls_observed"] == 91
    assert 0 < counts["controls_retained"] < counts["controls_observed"]
    assert counts["history_retained"] == 1
    assert len(json.dumps(state, ensure_ascii=False)) <= 7500


def test_goal_retains_current_browser_context_identity_and_state():
    body = []
    browser = {"mode": "native", "context_id": "window:42", "page_id": "current:7", "tab_id": "tab:9", "url": "https://example.test", "title": "Settings", "controls": [{"name": "Research mode", "role": "link", "href": "https://example.test/settings", "expanded": False}]}
    action = Action("choose", "browser_click", {"label": "Research mode"}, "Choose mode")
    goal_selector("choose", capture=body).select_goal("Choose Research mode", Observation(browser=browser), [action], [], threading.Event())
    current = body[0]["state"]["desktop"]["managed_browser"]
    assert (current["mode"], current["context_id"], current["page_id"], current["tab_id"]) == ("native", "window:42", "current:7", "tab:9")
    assert current["controls"][0]["href"] == "https://example.test/settings"
    assert current["controls"][0]["expanded"] is False


def test_short_payload_redaction_is_bounded_after_final_serialization():
    body = []
    action = Action("choose", "click", {"label": "Model", "_goal_payloads": ("e",)}, "Choose model", 42)
    controls = [{"name": "Relevant evidence " + str(i) + "x" * 100, "runtime_id": [i], "type": "Button"} for i in range(80)]
    goal_selector("choose", capture=body).select_goal("Choose model", Observation(42, "Picker", controls=controls), [action], [], threading.Event())
    state = body[0]["state"]
    assert len(json.dumps(state, ensure_ascii=False)) <= 7500
    assert not any("[quot[quoted" in c["name"] for c in state["desktop"]["controls"])


@pytest.mark.parametrize("tab_id", [(7, 42, 9), [7, 42, 9]])
def test_native_browser_integer_tab_identity_survives_private_evidence_filtering(tab_id):
    body = []
    browser = {"mode": "native", "tab_id": tab_id, "url": "https://example.test", "title": "Settings", "body": "private-document", "controls": [{"name": "Research mode", "role": "radio", "value": "private-field", "selected": False}]}
    observation = Observation(browser=browser)
    before = deepcopy(observation)
    action = Action("choose", "browser_click", {"label": "Research mode"}, "Choose mode")
    goal_selector("choose", capture=body).select_goal("Choose Research mode", observation, [action], [], threading.Event())
    state = body[0]["state"]
    assert state["desktop"]["managed_browser"]["tab_id"] == [7, 42, 9]
    assert "private-document" not in json.dumps(body) and "private-field" not in json.dumps(body)
    assert len(json.dumps(state, ensure_ascii=False)) <= 7500
    assert observation == before


@pytest.mark.parametrize("tab_id", [(7, "private-field", 9), (7, True), tuple(range(17))])
def test_native_browser_tab_identity_does_not_emit_private_or_partial_tokens(tab_id):
    body = []
    observation = Observation(browser={"mode": "native", "tab_id": tab_id, "url": "https://example.test"})
    action = Action("choose", "browser_click", {"label": "Research mode"}, "Choose mode")
    goal_selector("choose", capture=body).select_goal("Choose Research mode", observation, [action], [], threading.Event())
    assert "tab_id" not in body[0]["state"]["desktop"]["managed_browser"]
    assert "private-field" not in json.dumps(body)
def test_history_keeps_operation_acceptance_distinct_from_effect_verification():
    from flowpilot.jev import verified_history

    history = [{"verified": True, "kind": "invoke", "args": {}, "description": "Apply",
                "operation": "invoke", "effect_verified": False, "evidence_class": "operation"}]
    public = verified_history(history)[0]
    assert public["operation"] == "invoke"
    assert public["effect_verified"] is False and public["evidence_class"] == "operation"


def test_selector_receives_locally_verified_original_requirement_progress():
    from flowpilot.goals import GoalContext
    from flowpilot.task_state import TaskProgress
    body = []
    state = TaskProgress.from_goal(GoalContext.from_text("Go to Schedule then go to Sessions"))
    observation = Observation(42, "App", landmarks=[{"name": "Schedule", "role": "heading"}])
    state.observe(observation)
    observation.task_progress = state.public_state()
    action = Action("choose", "invoke", {"control": {"name": "Previous page"}}, "Go back", 42)
    goal_selector("choose", capture=body).select_goal(state.goal, observation, [action], [], threading.Event())
    sent = body[0]["state"]["task_progress"]
    assert sent["remaining"] == ["r1"] and sent["requirements"][0]["verified"]
