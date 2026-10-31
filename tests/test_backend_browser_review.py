import json
from types import SimpleNamespace

import pytest
from test_backend_capability_routes import routing_backend
from test_native_browser import browser_fixture, replace_descendants

from flowpilot.models import Action, AutomationError, Intent, Observation
from flowpilot.policy import confirmation_reason


def test_native_page_click_keeps_document_binding_for_postapproval_validation(monkeypatch):
    backend, state = routing_backend(monkeypatch)
    metadata = {"name": "Product help", "type": "Button", "runtime_id": [7], "rect": [0, 0, 10, 10]}
    backend.native.control = lambda args, hwnd: SimpleNamespace()
    backend.native_browser.page_control = lambda control, hwnd: True

    def validate(binding):
        if binding["document_url"] != state["binding"]["document_url"]:
            raise AutomationError("Native document changed")

    backend.native_browser.validate = validate
    observation = Observation(10, "Discovered Browser", controls=[metadata], browser={"mode": "native"})
    action = backend.candidates(Intent("browser_click", {"label": "Product help"}), observation)[0]
    assert action.args["_native_browser"]["document_url"] == state["binding"]["document_url"]
    state["binding"]["document_url"] = "https://different-context.example/"
    with pytest.raises(AutomationError, match="document changed"):
        backend.validate(action)


def test_native_search_result_with_no_query_relevance_is_not_a_local_action():
    browser, _ = browser_fixture()
    document = browser.native.desktop.window().wrapper_object().descendants("Document")[0]
    link = SimpleNamespace(
        element_info=SimpleNamespace(control_type="Hyperlink", name="Product help", runtime_id=[7]),
        is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: document,
        legacy_properties=lambda: {"Value": "https://product.example/help"},
    )
    replace_descendants(browser, lambda kind, controls: [link] if kind == "Hyperlink" else controls)
    assert browser.link_candidates(10, "CompletelyMissingXYZ") == []


def test_quit_review_is_json_serializable_and_shows_exact_target_identity():
    from test_backend_capability_routes import InstalledApp

    from flowpilot.policy import review_arguments

    app = InstalledApp("exact", "Future App", "exe", r"C:\Apps\Future.exe", signature="signature")
    action = Action("a", "quit_app", {"app": "future app", "_lifecycle": {
        "_apps": (app,), "windows": ({"hwnd": 10, "title": "Unsaved work", "pid": 100},),
        "processes": ({"pid": 100, "executable": r"C:\Apps\Future.exe"},),
    }}, "Quit Future App")
    reviewed = json.dumps(review_arguments(action))
    assert "Future App" in reviewed and "Unsaved work" in reviewed
    assert "100" in reviewed and "_apps" not in reviewed
    assert confirmation_reason(action)


def test_selected_result_navigation_gets_exact_local_review():
    action = Action("a", "browser_result", {"url": "https://example.com/account", "query": "account"}, "Current link")
    assert confirmation_reason(action)
