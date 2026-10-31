import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import Observation
from flowpilot.native import NativeDesktop


def test_native_label_query_does_not_lose_target_after_irrelevant_tree_nodes():
    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10, GetWindowText=lambda hwnd: "Owned fixture")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    native.check_password = lambda control: None

    def control(index, kind, label):
        return SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True,
            element_info=SimpleNamespace(control_type=kind, name=label, runtime_id=[index]),
            rectangle=lambda: SimpleNamespace(left=0, top=0, right=10, bottom=10))

    controls = [control(i, "Pane", "") for i in range(700)]
    controls += [control(800+i, "Button", f"Unrelated {i}") for i in range(100)]
    controls.append(control(999, "Button", "Research"))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(wrapper_object=lambda: SimpleNamespace(descendants=lambda: controls)))
    observation = native.observe(query="Choose Research")
    assert observation.controls[0]["name"] == "Research"
    assert len(observation.controls) <= 80


def test_goal_runner_requests_goal_relevant_perception_when_supported():
    from flowpilot.engine import GoalRunner
    from flowpilot.goals import GoalContext
    from flowpilot.models import Action, Result

    observed = []
    backend = SimpleNamespace(observe=lambda: Observation(), observe_goal=lambda context: observed.append(context.public_goal) or Observation(),
        validate=lambda action: None, execute=lambda action, cancel: Result(True, "Selection verified"))
    calls = []
    selector = SimpleNamespace(select_goal=lambda *args: calls.append(True) or (Action("a", "wait", {}, "Wait") if len(calls) == 1 else Action("d", "goal_done", {}, "Done")))
    source = SimpleNamespace(generate=lambda *args: [Action("a", "wait", {}, "Wait")])
    from flowpilot.models import AutomationError

    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(backend, selector, source=source).run(GoalContext.from_text("Choose Research"), threading.Event())
    assert observed == ["Choose Research", "Choose Research"]


def test_titlebar_controls_do_not_prove_application_content_is_ready():
    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10,
                                  GetWindowText=lambda hwnd: 'Loading application')
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    chrome = SimpleNamespace(element_info=SimpleNamespace(control_type='TitleBar'))
    button = SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True,
        parent=lambda: chrome, element_info=SimpleNamespace(control_type='Button', name='Close', runtime_id=[4]),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=10, bottom=10))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [button])))
    assert native.observe().interaction_ready is False
    chrome.element_info.control_type = 'Pane'
    assert native.observe().interaction_ready is True


def test_unnamed_invokable_container_does_not_prove_client_is_ready():
    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10,
                                GetWindowText=lambda hwnd: "Owned loading app")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    control = SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True, iface_invoke=object(),
        element_info=SimpleNamespace(control_type="Group", name="", runtime_id=[8]),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=100))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [control])))
    assert native.observe().interaction_ready is False
    control.element_info.name = "Loaded client"
    assert native.observe().interaction_ready is True


def test_nested_button_does_not_compete_with_its_nonselectable_wrapper():
    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10,
                                GetWindowText=lambda hwnd: "Editor")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    pane = SimpleNamespace(element_info=SimpleNamespace(control_type="Pane", runtime_id=[7]))
    wrapper = SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: pane,
        element_info=SimpleNamespace(control_type="ListItem", name="\uea7fNew File...", runtime_id=[8]),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=40))
    button = SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: wrapper,
        element_info=SimpleNamespace(control_type="Button", name="\uea7f New File...", runtime_id=[9]),
        rectangle=lambda: SimpleNamespace(left=2, top=2, right=80, bottom=38))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [wrapper, button])))
    assert [(c["name"], c["type"]) for c in native.observe().controls] == [("\uea7f New File...", "Button")]
    wrapper.iface_selection_item = SimpleNamespace(CurrentIsSelected=False)
    assert len(native.observe().controls) == 2


def test_observation_marks_only_actual_tab_selection_as_navigation():
    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 10,
                                GetWindowText=lambda hwnd: "Owned app")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    tab = SimpleNamespace(is_visible=lambda: True, is_enabled=lambda: True,
        element_info=SimpleNamespace(control_type="TabItem", name="Sessions", runtime_id=[8]),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=40),
        iface_selection_item=SimpleNamespace(CurrentIsSelected=False))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [tab])))
    assert native.observe().controls[0].get("navigation_selection") is True
    tab.iface_selection_item.CurrentIsSelected = 1
    assert native.observe().controls[0]["selected"] is True
    tab.element_info.control_type = "ListItem"
    assert native.observe().controls[0].get("navigation_selection") is not True
