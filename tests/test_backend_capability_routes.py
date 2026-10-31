import threading
from types import SimpleNamespace

import pytest

from flowpilot.apps import InstalledApp
from flowpilot.backend import WindowsBackend
from flowpilot.models import Action, AutomationError, Intent, Observation, Result
from flowpilot.parser import CommandParser
from flowpilot.policy import confirmation_reason


def routing_backend(monkeypatch):
    import win32process

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 100))
    backend = object.__new__(WindowsBackend)
    state = {"binding": {"mode": "native", "hwnd": 10, "tab_id": (1,), "document_url": "https://original.example/"},
             "registered": False, "calls": [], "available": True}

    def bind(hwnd):
        if not state["available"]:
            raise AutomationError("No address capability")
        return dict(state["binding"], hwnd=hwnd)

    backend.native = SimpleNamespace(
        target=10, gui=SimpleNamespace(GetWindowText=lambda hwnd: "Discovered Browser"),
        ensure_safe=lambda hwnd: None, observe=lambda: Observation(10, "Discovered Browser"),
    )
    backend.native_browser = SimpleNamespace(
        bind=bind, is_registered=lambda hwnd: state["registered"], validate=lambda binding: bind(binding["hwnd"]),
        observe=lambda hwnd: {"mode": "native", "hwnd": hwnd, "url": "https://original.example/", "controls": []},
        navigate=lambda url, binding, cancel: state["calls"].append(("native", url, binding["hwnd"])) or Result(True, "Document URL verified"),
        link_candidates=lambda hwnd, query: [{"name": "Intended result", "href": "https://result.example/", "_href": "https://result.example/?exact=1", "_native_binding": bind(hwnd), "_control": {"runtime_id": [2]}}],
        validate_link=lambda binding: state["calls"].append(("validate_link",)),
    )
    backend.browser = SimpleNamespace(
        page=None,
        observe=lambda **kwargs: {"mode": "managed", "title": "Managed page", "url": "https://managed.example/", "controls": []},
        page_binding=lambda: {"mode": "managed", "page_id": "page", "url": "https://managed.example/"},
        validate_page=lambda binding: state["calls"].append(("validate_page",)),
        navigate=lambda url, cancel: state["calls"].append(("managed", url)) or Result(True, "HTTP document verified"),
        candidates=lambda kind, label, reset=True: [{"element": 1, "label": label, "url": "https://managed.example/", "mode": "managed"}],
    )
    backend.browser_mode = "auto"
    backend._active_browser = None
    backend.candidate_cancel = threading.Event()
    return backend, state


def test_search_for_and_result_pronoun_preserve_precise_sequence():
    plan = CommandParser().parse("Open Future Browser and search for ChatGPT and open it")
    assert [step.kind for step in plan.steps] == ["open_app", "web_search", "browser_result"]
    assert plan.steps[1].args["query"] == "ChatGPT"
    assert plan.steps[2].args["query"] == "ChatGPT"


def test_quit_is_process_lifecycle_while_close_remains_window_operation():
    parser = CommandParser()
    assert parser.parse("Quit Future App").steps[0] == Intent("quit_app", {"app": "future app"})
    assert parser.parse("Exit Future App").steps[0].kind == "quit_app"
    assert parser.parse("Close Future App").steps[0].kind == "close_window"
    assert parser.parse("Use managed browser and go to https://example.com").steps[0].kind == "browser_mode"


def test_unique_browser_capability_uses_native_window_without_managed_launch(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    action = backend.candidates(Intent("browse", {"url": "https://destination.example/"}), backend.native.observe())[0]
    backend.validate(action)
    assert backend.execute(action, threading.Event()).verified
    assert state["calls"] == [("native", "https://destination.example/", 10)]
    assert backend._active_browser == ("native", 10)


def test_registered_browser_with_missing_accessibility_never_silently_changes_context(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    state.update(registered=True, available=False)
    with pytest.raises(AutomationError, match="managed|capability|address"):
        backend.candidates(Intent("web_search", {"query": "safe search"}), backend.native.observe())
    assert state["calls"] == []


def test_nonbrowser_retains_old_managed_url_default_and_explicit_mode_is_bound(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    state["available"] = False
    action = backend.candidates(Intent("browse", {"url": "https://destination.example/"}), backend.native.observe())[0]
    assert backend.execute(action, threading.Event()).verified
    assert state["calls"] == [("managed", "https://destination.example/")]
    assert backend._active_browser == ("managed", 0)
    backend.execute(Action("m", "browser_mode", {"mode": "native"}, "Use native"), threading.Event())
    with pytest.raises(AutomationError):
        backend.candidates(Intent("browse", {"url": "https://destination.example/"}), backend.native.observe())


def test_managed_context_routes_generic_click_to_its_dom(monkeypatch):
    backend, _ = routing_backend(monkeypatch)
    observation = Observation(browser={"mode": "managed", "url": "https://managed.example/"})
    action = backend.candidates(Intent("click", {"label": "Documentation"}), observation)[0]
    assert action.kind == "browser_click" and not action.target_hwnd
    assert backend.direct_action(Intent("click", {"label": "Documentation"}), [action]) == action


def test_result_navigation_uses_exact_local_href_in_same_native_context(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    action = backend.candidates(Intent("browser_result", {"query": "Intended"}), backend.native.observe())[0]
    backend.validate(action)
    result = backend.execute(action, threading.Event())
    assert result.verified
    assert state["calls"][-1] == ("native", "https://result.example/?exact=1", 10)
    assert "exact=1" not in action.description


def test_quit_action_preserves_selected_registration_and_requires_exact_review(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    app = InstalledApp("app-id", "Future App", "exe", r"C:\Apps\Future.exe", signature="signature")
    backend.apps = SimpleNamespace(search=lambda query: [app], validate=lambda selected: None, get=lambda app_id: app)
    binding = {"app_ids": (app.id,), "_apps": (app,), "windows": (), "processes": ({"pid": 100},)}
    backend.lifecycle = SimpleNamespace(
        bind=lambda apps, windows: binding, validate=lambda selected: state["calls"].append(("validate_lifecycle",)),
        quit=lambda selected, cancel: Result(False, "Background process remains"),
    )
    action = backend.candidates(Intent("quit_app", {"app": "Future App"}), Observation())[0]
    assert action.args["_lifecycle"] is binding
    assert confirmation_reason(action)
    backend.validate(action)
    assert not backend.execute(action, threading.Event()).verified
    assert ("validate_lifecycle",) in state["calls"]
