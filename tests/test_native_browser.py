import sys
import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Cancelled


def browser_fixture():
    from flowpilot.native_browser import NativeBrowserTools

    state = {"tab": (1,), "url": "https://original.example/", "address": "original.example", "focus": 10, "events": [], "new_tab": True, "load": True,
             "identity": {"pid": 40, "create_time": 12.5, "executable": r"C:\Apps\Browser.exe"}, "tabs": [(1,)], "root_id": (800,)}
    toolbar = SimpleNamespace(element_info=SimpleNamespace(control_type="ToolBar"))
    toolbar.parent = lambda: SimpleNamespace(element_info=SimpleNamespace(control_type="Window"))
    address = SimpleNamespace(element_info=SimpleNamespace(control_type="Edit", name="Address and search bar", automation_id="omnibox", runtime_id=[2]), is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: toolbar, iface_value=SimpleNamespace(CurrentIsReadOnly=False), has_keyboard_focus=lambda: True, set_focus=lambda: None)
    document = SimpleNamespace(element_info=SimpleNamespace(control_type="Document", automation_id="RootWebArea", name="Page", runtime_id=[3]), is_visible=lambda: True, legacy_properties=lambda: {"Value": state["url"]}, parent=lambda: SimpleNamespace(element_info=SimpleNamespace(control_type="Window")))

    def tab(identity=None):
        identity = identity or state["tab"]
        return SimpleNamespace(element_info=SimpleNamespace(control_type="TabItem", runtime_id=identity), is_visible=lambda: True, iface_selection_item=SimpleNamespace(CurrentIsSelected=identity == state["tab"]))

    def descendants(control_type=None):
        controls = {"Edit": [address], "Document": [document], "TabItem": [tab(identity) for identity in dict.fromkeys([*state["tabs"], state["tab"]])], "Hyperlink": []}
        return controls.get(control_type, [address, document, tab()])

    def keys(*parts):
        state["events"].append(parts)
        if parts == ("ctrl", "t") and state["new_tab"]:
            identity = (max(3, *(tab_id[0] for tab_id in state["tabs"])) + 1,)
            state["tabs"].append(identity)
            state.update(tab=identity, url="about:blank", address="")

    def press(key):
        state["events"].append((key,))
        if key == "enter" and state["load"]:
            state["url"] = state["address"]

    native = SimpleNamespace(
        target=10, desktop=SimpleNamespace(window=lambda **kwargs: SimpleNamespace(wrapper_object=lambda: SimpleNamespace(descendants=descendants))),
        gui=SimpleNamespace(IsWindow=lambda hwnd: hwnd == 10, GetForegroundWindow=lambda: state["focus"]),
        ensure_safe=lambda hwnd: None, check_password=lambda editor: None,
        editor_metadata=lambda editor: {"runtime_id": [2], "name": "Address and search bar", "type": "Edit", "rect": [0, 0, 100, 20]},
        bound_editor=lambda hwnd, metadata: address, read_text=lambda editor: state["address"],
        focus=lambda hwnd: state.__setitem__("focus", hwnd),
        paste=lambda text, hwnd, editor: (state["events"].append(("paste", text)), state.__setitem__("address", text)),
        input=SimpleNamespace(hotkey=keys, press=press),
    )
    return NativeBrowserTools(native, timeout=0.02, poll_interval=0.001, process_identity=lambda hwnd: dict(state["identity"]),
                              window_runtime_id=lambda hwnd: state["root_id"]), state


def test_native_navigation_preserves_original_tab_and_reuses_its_owned_tab():
    browser, state = browser_fixture()
    result = browser.navigate("https://destination.example/", browser.bind(10), threading.Event())
    assert result.verified and state["tab"] == (4,)
    assert state["events"].count(("ctrl", "t")) == 1
    assert browser.navigate("https://second.example/", browser.bind(10), threading.Event()).verified
    assert state["events"].count(("ctrl", "t")) == 1


def test_wrong_selected_tab_is_refused_before_input():
    browser, state = browser_fixture()
    binding = browser.bind(10)
    state["tab"] = (99,)
    with pytest.raises(AutomationError, match="tab"):
        browser.navigate("https://destination.example/", binding, threading.Event())
    assert not state["events"]


def test_failed_new_tab_never_overwrites_the_original_tab():
    browser, state = browser_fixture()
    state["new_tab"] = False
    with pytest.raises(AutomationError, match="tab"):
        browser.navigate("https://destination.example/", browser.bind(10), threading.Event())
    assert not any(event[0] in ("paste", "enter") for event in state["events"])


def test_typed_address_alone_is_not_navigation_verification():
    browser, state = browser_fixture()
    state["load"] = False
    result = browser.navigate("https://destination.example/", browser.bind(10), threading.Event())
    assert not result.verified and state["events"].count(("enter",)) == 1


def test_cancelled_navigation_has_no_focus_or_input_effects():
    browser, state = browser_fixture()
    state["focus"] = 20
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        browser.navigate("https://destination.example/", browser.bind(10), cancel)
    assert state["focus"] == 20 and not state["events"]


def test_document_url_is_required_and_private_field_values_are_not_observed():
    browser, state = browser_fixture()
    observation = browser.observe(10)
    assert observation["url"] == "https://original.example/"
    assert "original.example'" not in str(observation)
    state["url"] = "chrome-error://chromewebdata/"
    with pytest.raises(AutomationError, match="URL"):
        browser.bind(10)


def test_cancellation_after_new_tab_prevents_any_address_input():
    browser, state = browser_fixture()
    cancel = threading.Event()
    original = browser.native.input.hotkey

    def hotkey(*parts):
        original(*parts)
        if parts == ("ctrl", "t"):
            cancel.set()

    browser.native.input.hotkey = hotkey
    with pytest.raises(Cancelled):
        browser.navigate("https://destination.example/", browser.bind(10), cancel)
    assert state["events"] == [("ctrl", "t")]


def replace_descendants(browser, transform):
    wrapper = browser.native.desktop.window().wrapper_object()
    original = wrapper.descendants
    browser.native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda control_type=None: transform(control_type, original(control_type)))
    ))


def test_two_selected_tabs_refuse_ambiguous_native_context():
    browser, state = browser_fixture()
    extra = SimpleNamespace(element_info=SimpleNamespace(control_type="TabItem", runtime_id=[99]),
                            is_visible=lambda: True, iface_selection_item=SimpleNamespace(CurrentIsSelected=True))
    replace_descendants(browser, lambda kind, controls: controls + [extra] if kind == "TabItem" else controls)
    with pytest.raises(AutomationError, match="tab"):
        browser.bind(10)
    assert state["events"] == []


def test_address_metadata_change_after_binding_refuses_input():
    browser, state = browser_fixture()
    binding = browser.bind(10)
    original = browser.native.editor_metadata
    browser.native.editor_metadata = lambda editor: {**original(editor), "runtime_id": [99]}
    with pytest.raises(AutomationError, match="address|editor|changed"):
        browser.navigate("https://destination.example/", binding, threading.Event())
    assert state["events"] == []


def test_group_inside_toolbar_is_valid_but_page_edit_cannot_claim_address_capability():
    browser, _ = browser_fixture()
    address = browser.native.desktop.window().wrapper_object().descendants("Edit")[0]
    toolbar = address.parent()
    address.parent = lambda: SimpleNamespace(element_info=SimpleNamespace(control_type="Group"), parent=lambda: toolbar)
    assert browser.address(10) is address
    address.parent = lambda: SimpleNamespace(element_info=SimpleNamespace(control_type="Document"))
    with pytest.raises(AutomationError, match="address|capability"):
        browser.address(10)


def test_iframe_document_url_cannot_replace_actual_top_document_evidence():
    browser, state = browser_fixture()
    document = browser.native.desktop.window().wrapper_object().descendants("Document")[0]
    iframe = SimpleNamespace(element_info=SimpleNamespace(control_type="Document", runtime_id=[98]),
                             is_visible=lambda: True, parent=lambda: document,
                             legacy_properties=lambda: {"Value": "https://destination.example/"})
    replace_descendants(browser, lambda kind, controls: [iframe, *controls] if kind == "Document" else controls)
    assert browser.document_url(10) == state["url"]


def test_navigation_verifies_query_encoding_and_root_slash_variants():
    browser, state = browser_fixture()
    original = browser.native.input.press

    def press(key):
        original(key)
        state["url"] = "https://destination.example/?q=hello%20world"

    browser.native.input.press = press
    assert browser.navigate("https://destination.example?q=hello+world", browser.bind(10), threading.Event()).verified


def test_browser_registration_uses_exact_discovered_executable_without_name_whitelist():
    from flowpilot.native_browser import NativeBrowserTools

    calls = []
    browser = NativeBrowserTools(SimpleNamespace(), browser_executables=lambda: calls.append(True) or [r"C:\Apps\Future Browser.exe"],
                                 process_executable=lambda hwnd: r"C:\Apps\Future Browser.exe" if hwnd == 10 else r"C:\Other\Future Browser.exe")
    assert browser.is_registered(10)
    assert not browser.is_registered(20)
    assert calls == [True]


def test_writable_address_value_pattern_avoids_replacing_the_clipboard():
    browser, state = browser_fixture()
    editor = browser.address(10)
    editor.iface_value.SetValue = lambda value: state.update(address=value)
    browser.native.paste = lambda *args: pytest.fail("Writable ValuePattern needs no clipboard")
    assert browser.navigate("https://destination.example/", browser.bind(10), threading.Event()).verified


def link_fixture():
    browser, state = browser_fixture()
    document = browser.native.desktop.window().wrapper_object().descendants("Document")[0]
    href = {"value": "https://docs.example/help?private=secret#draft"}
    link = SimpleNamespace(element_info=SimpleNamespace(control_type="Hyperlink", name="Product help", runtime_id=[50]),
                           is_visible=lambda: True, is_enabled=lambda: True, parent=lambda: document,
                           legacy_properties=lambda: {"Value": href["value"]})
    original_metadata = browser.native.editor_metadata
    browser.native.editor_metadata = lambda control: ({"runtime_id": [50], "name": "Product help", "type": "Hyperlink", "rect": [1, 1, 10, 10]}
                                                     if control is link else original_metadata(control))
    replace_descendants(browser, lambda kind, controls: [link] if kind == "Hyperlink" else controls)
    return browser, state, link, href


def test_link_observation_excludes_private_queries_and_values_but_local_target_keeps_query():
    browser, _, _, _ = link_fixture()
    observation = browser.observe(10)
    assert observation["controls"] == [{"name": "Product help", "type": "Hyperlink", "href": "https://docs.example/help"}]
    assert "secret" not in str(observation)
    candidate = browser.link_candidates(10, "help")[0]
    assert candidate["href"] == "https://docs.example/help"
    assert candidate["_href"] == "https://docs.example/help?private=secret#draft"


def test_changed_public_link_href_invalidates_selected_navigation_before_input():
    browser, state, _, href = link_fixture()
    candidate = browser.link_candidates(10)[0]
    href["value"] = "https://other.example/"
    with pytest.raises(AutomationError, match="link|changed"):
        browser.navigate(candidate["_href"], candidate["_native_binding"], threading.Event())
    assert state["events"] == []


def test_document_change_after_binding_refuses_input_even_if_address_was_untouched():
    browser, state = browser_fixture()
    binding = browser.bind(10)
    state["url"] = "https://another.example/"
    with pytest.raises(AutomationError, match="document|URL|changed"):
        browser.navigate("https://destination.example/", binding, threading.Event())
    assert state["events"] == []


@pytest.mark.parametrize("extra_tab,loaded", [(True, False), (False, True)])
def test_new_tab_ownership_requires_one_new_blank_document_tab(extra_tab, loaded):
    browser, state = browser_fixture()
    original = browser.native.input.hotkey

    def hotkey(*parts):
        original(*parts)
        if parts == ("ctrl", "t"):
            if loaded:
                state["url"] = "https://unrelated.example/"
            if extra_tab:
                extra = SimpleNamespace(element_info=SimpleNamespace(control_type="TabItem", runtime_id=[66]),
                    is_visible=lambda: True, iface_selection_item=SimpleNamespace(CurrentIsSelected=False))
                replace_descendants(browser, lambda kind, controls: controls + [extra] if kind == "TabItem" else controls)

    browser.native.input.hotkey = hotkey
    with pytest.raises(AutomationError, match="tab|document"):
        browser.navigate("https://destination.example/", browser.bind(10), threading.Event())
    assert not any(event[0] in ("paste", "enter") for event in state["events"])


def test_preserved_original_tab_can_be_offscreen_after_creating_new_tab():
    browser, state = browser_fixture()

    def hide_original(kind, controls):
        if kind == "TabItem" and state["tab"] != (1,):
            for control in controls:
                if tuple(control.element_info.runtime_id) == (1,):
                    control.is_visible = lambda: False
        return controls

    replace_descendants(browser, hide_original)
    assert browser.navigate("https://destination.example/", browser.bind(10), threading.Event()).verified


def test_recycled_window_identity_refuses_binding_and_never_inherits_owned_tab():
    browser, state = browser_fixture()
    assert browser.navigate("https://destination.example/", browser.bind(10), threading.Event()).verified
    old = browser.bind(10)
    state["identity"]["create_time"] = 99.0
    with pytest.raises(AutomationError, match="identity|window|process"):
        browser.validate(old)
    assert browser.navigate("https://next.example/", browser.bind(10), threading.Event()).verified
    assert state["events"].count(("ctrl", "t")) == 2


def test_recycled_hwnd_with_same_process_and_tab_id_does_not_inherit_ownership():
    browser, state = browser_fixture()
    assert browser.navigate("https://destination.example/", browser.bind(10), threading.Event()).verified
    old = browser.bind(10)
    state["root_id"] = (900,)
    with pytest.raises(AutomationError, match="identity|window"):
        browser.validate(old)
    assert browser.navigate("https://next.example/", browser.bind(10), threading.Event()).verified
    assert state["events"].count(("ctrl", "t")) == 2


def test_page_control_accepts_only_actual_top_document_descendants():
    browser, _, link, _ = link_fixture()
    assert browser.page_control(link, 10)
    iframe = SimpleNamespace(element_info=SimpleNamespace(control_type="Document", runtime_id=[98]),
                             parent=lambda: link.parent())
    inner = SimpleNamespace(parent=lambda: iframe)
    assert not browser.page_control(inner, 10)
    address = browser.native.desktop.window().wrapper_object().descendants("Edit")[0]
    assert not browser.page_control(address, 10)


def test_validate_link_refuses_changed_target_and_window_identity():
    browser, state, _, href = link_fixture()
    candidate = browser.link_candidates(10)[0]
    browser.validate_link(candidate)
    href["value"] = "https://changed.example/"
    with pytest.raises(AutomationError, match="link|changed"):
        browser.validate_link(candidate)
    href["value"] = candidate["_href"]
    state["identity"]["pid"] = 999
    with pytest.raises(AutomationError, match="window|identity|process"):
        browser.validate_link(candidate)


def test_registration_discovery_reads_both_user_machine_registry_views_and_exact_commands(monkeypatch):
    from flowpilot.native_browser import _registered_browser_executables

    roots = []

    class RegistryKey:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def open_key(parent, name, reserved=0, access=0):
        if not isinstance(parent, RegistryKey):
            roots.append((parent, access))
        return RegistryKey(name)

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2, KEY_WOW64_64KEY=64,
        KEY_WOW64_32KEY=32, KEY_READ=8, OpenKey=open_key,
        QueryInfoKey=lambda key: (2, 0, 0), EnumKey=lambda key, index: ("Future", "Unsafe")[index],
        QueryValueEx=lambda key, name: ((r'"C:\Apps\Future Browser.exe" --open "%1"' if key.name.startswith("Future")
                                      else r'C:\Apps\Unquoted Browser.exe --open "%1"'), 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert _registered_browser_executables() == (r"c:\apps\future browser.exe",)
    assert set(roots) == {(1, 72), (1, 40), (2, 72), (2, 40)}
