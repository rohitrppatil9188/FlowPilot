from types import SimpleNamespace

from flowpilot.native import NativeDesktop


def control(kind, class_name="", parent=None, framework="Chrome"):
    return SimpleNamespace(element_info=SimpleNamespace(control_type=kind, class_name=class_name,
        framework_id=framework), parent=lambda: parent)


def test_chromium_caption_control_is_chrome_without_english_name_matching():
    frame = control("Window", "Chrome_WidgetWin_1")
    container = control("Pane", "WinCaptionButtonContainer", frame)
    button = control("Button", "WinCaptionButton", container)
    assert NativeDesktop.is_window_chrome(button)


def test_pane_ancestor_does_not_hide_a_structural_titlebar():
    button = control("Button", parent=control("Pane", parent=control("TitleBar")))
    assert NativeDesktop.is_window_chrome(button)


def test_client_buttons_are_not_chrome_merely_because_they_use_chromium():
    button = control("Button", "button", control("Document", "RootWebArea"))
    assert not NativeDesktop.is_window_chrome(button)
