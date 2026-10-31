from types import SimpleNamespace

import pytest

from flowpilot.native import NativeDesktop


def observed_navigation(monkeypatch, properties):
    native = NativeDesktop.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(
        IsWindow=lambda hwnd: True,
        GetForegroundWindow=lambda: 10, GetWindowText=lambda hwnd: "App")
    native.windows = lambda: [{"hwnd": 10, "title": "App"}]
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    pane = SimpleNamespace(element_info=SimpleNamespace(control_type="Pane"))
    control = SimpleNamespace(
        is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: pane,
        element_info=SimpleNamespace(
            control_type="Hyperlink", name="Overview", runtime_id=[1],
            element=SimpleNamespace(GetCurrentPropertyValue=lambda key: properties if key == 30102 else "")),
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=100, bottom=20))
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [control])))
    return native.observe().controls[0]


@pytest.mark.parametrize("properties", ["current=page", "live=polite;current=page;", " current = page "])
def test_native_observation_records_explicit_current_page(monkeypatch, properties):
    control = observed_navigation(monkeypatch, properties)
    assert control["current_page"] is True
    assert "aria_properties" not in control


@pytest.mark.parametrize("properties", [
    "", "current=false", "current=true", "current=step", "description=current=page", None, 1,
    "current=page;current=false",
    r"description=unrelated\;current=page",
])
def test_other_aria_metadata_is_not_page_proof(monkeypatch, properties):
    control = observed_navigation(monkeypatch, properties)
    assert control.get("current_page") is not True
    assert "aria_properties" not in control
