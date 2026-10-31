import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Cancelled
from flowpilot.parser import CommandParser
from flowpilot.policy import confirmation_reason


def test_send_is_a_separate_literal_step_in_a_multi_step_app_command():
    plan = CommandParser().parse('Open OpenCode, send "Create a file and then save it", and open Downloads')
    assert [step.kind for step in plan.steps] == ["open_app", "send_message", "open_path"]
    assert plan.steps[1].args["text"] == "Create a file and then save it"


def test_wait_for_output_file_has_a_bounded_timeout():
    step = CommandParser().parse('Wait for file "Documents/result.html"').steps[0]
    assert step.kind == "wait_file"
    assert step.args == {"path": "Documents/result.html", "seconds": 120}


def fixture():
    from flowpilot.messages import MessageTools

    state = {"text": "", "echoes": 0, "dispatches": 0}

    def invoke():
        state.update(text="", echoes=state["echoes"] + 1, dispatches=state["dispatches"] + 1)

    def metadata(control):
        return {"runtime_id": [control.id], "name": control.name, "type": control.kind, "rect": [0, 0, 10, 10]}

    def wrapper(name, kind, id):
        control = SimpleNamespace(id=id, name=name, kind=kind)
        control.element_info = SimpleNamespace(name=name, control_type=kind, runtime_id=[id], _element=SimpleNamespace(CurrentIsPassword=False))
        control.is_visible = lambda: True
        control.is_enabled = lambda: kind != "Button" or bool(state["text"])
        control.has_keyboard_focus = lambda: False
        control.invoke = invoke
        control.rectangle = lambda: SimpleNamespace(left=0, top=0, right=10, bottom=10)
        control.iface_value = SimpleNamespace(CurrentIsReadOnly=False)
        return control

    editor, button = wrapper("Prompt", "Edit", 1), wrapper("Send", "Button", 2)
    window = SimpleNamespace(descendants=lambda: [editor, button])
    native = SimpleNamespace(
        ensure_safe=lambda hwnd: None,
        desktop=SimpleNamespace(window=lambda **kw: SimpleNamespace(wrapper_object=lambda: window)),
        editor_metadata=metadata,
        check_password=lambda field: None,
        read_text=lambda field: state["text"],
        bound_editor=lambda hwnd, meta: editor,
        focus=lambda hwnd: None,
        gui=SimpleNamespace(GetForegroundWindow=lambda: 10),
        control_context=lambda field: [],
    )

    def type_text(hwnd, text, metadata=None, require_empty=False, empty_value=""):
        from flowpilot.models import Result
        state["text"] = text
        return Result(True, "Verified")

    native.type_text = type_text
    messages = MessageTools(native)
    messages.echo_count = lambda hwnd, text: state["echoes"]
    return messages, editor, button, state


def test_send_message_verifies_clear_composer_and_new_message_echo():
    from flowpilot.models import Action

    tools, _, _, state = fixture()
    editor, button = tools.bind(10, "hi")
    action = Action("a", "send_message", {"text": "hi", "_editor": editor, "_send_button": button}, "Send hi", 10)
    assert confirmation_reason(action)
    assert tools.send(10, action.args, threading.Event()).verified
    assert state["dispatches"] == 1


def test_existing_unrelated_draft_is_never_replaced():
    tools, _, _, state = fixture()
    state["text"] = "private draft"
    with pytest.raises(AutomationError, match="draft"):
        tools.bind(10, "hi")
    assert state["text"] == "private draft" and state["dispatches"] == 0


def test_draft_changed_after_binding_blocks_send():
    tools, _, _, state = fixture()
    editor, button = tools.bind(10, "hi")
    state["text"] = "new user draft"
    with pytest.raises(AutomationError, match="draft"):
        tools.send(10, {"text": "hi", "_editor": editor, "_send_button": button}, threading.Event())
    assert state["dispatches"] == 0


def test_changed_send_control_is_not_invoked():
    tools, _, button, state = fixture()
    editor, bound = tools.bind(10, "hi")
    button.element_info.name = "Delete"
    with pytest.raises(AutomationError, match="Send|send|changed"):
        tools.send(10, {"text": "hi", "_editor": editor, "_send_button": bound}, threading.Event())
    assert state["dispatches"] == 0


def test_cancelled_submission_does_not_type_or_dispatch():
    tools, _, _, state = fixture()
    editor, button = tools.bind(10, "hi")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        tools.send(10, {"text": "hi", "_editor": editor, "_send_button": button}, cancel)
    assert state["text"] == "" and state["dispatches"] == 0


def test_empty_contenteditable_marker_is_not_treated_as_a_user_draft():
    tools, _, _, state = fixture()
    state["text"] = "\u200b"
    editor, button = tools.bind(10, "hi")
    assert tools.send(10, {"text": "hi", "_editor": editor, "_send_button": button}, threading.Event()).verified
    assert state["dispatches"] == 1


def test_markers_do_not_hide_an_existing_nonempty_draft():
    tools, _, _, state = fixture()
    state["text"] = "\u200bprivate draft\u200b"
    with pytest.raises(AutomationError, match="draft"):
        tools.bind(10, "hi")
    assert state["dispatches"] == 0


def test_missing_message_echo_is_unverified_and_never_resent():
    tools, _, _, state = fixture()
    editor, button = tools.bind(10, "hi")
    tools.echo_count = lambda hwnd, text: 0
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: False)
    assert not tools.send(10, {"text": "hi", "_editor": editor, "_send_button": button}, cancel).verified
    assert state["dispatches"] == 1


def test_send_button_recreated_by_text_entry_can_be_rebound_at_same_location():
    tools, _, button, state = fixture()
    editor, bound = tools.bind(10, "hi")
    original = tools.native.type_text
    def enter(*args, **kwargs):
        result = original(*args, **kwargs)
        button.element_info.runtime_id = [3]
        return result
    tools.native.type_text = enter
    assert tools.send(10, {"text": "hi", "_editor": editor, "_send_button": bound}, threading.Event()).verified
    assert state["dispatches"] == 1


def test_verification_observes_the_new_composer_after_submission():
    tools, original_editor, button, state = fixture()
    editor, bound = tools.bind(10, "hi")
    import copy
    replacement = copy.copy(original_editor)
    replacement.element_info = copy.copy(original_editor.element_info)
    replacement.element_info.runtime_id = [4]
    sent = [False]
    invoke = button.invoke
    def submit():
        invoke()
        sent[0] = True
    button.invoke = submit
    tools.controls = lambda hwnd: [replacement if sent[0] else original_editor, button]
    tools.native.read_text = lambda field: "hi" if sent[0] and field is original_editor else state["text"]
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: False)
    assert tools.send(10, {"text": "hi", "_editor": editor, "_send_button": bound}, cancel).verified
    assert state["dispatches"] == 1
