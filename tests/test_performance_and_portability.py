"""Regression and portability tests for speed, UIA binding, and multi-laptop improvements."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.apps import AppCatalog, InstalledApp, ShortcutMetadata
from flowpilot.backend import WindowsBackend
from flowpilot.browser import BrowserTools
from flowpilot.browser_agent import browser_steps, browser_task
from flowpilot.commands import direct_prefix, prepare_command, resolve_command
from flowpilot.models import AutomationError, Cancelled, Intent, Observation, Plan
from flowpilot.native import NativeDesktop
from flowpilot.native_planner import CodexNativeClient, FlowPilotToolSession
from flowpilot.navigation import local_drives, resolve_folder


@pytest.mark.parametrize(
    "command,expected_kind",
    [
        ("Mute", "mute"),
        ("Unmute", "mute"),
        ("Set volume to 40 percent", "volume"),
        ("Open display settings", "settings"),
        ("Create a folder called Notes in Downloads", "mkdir"),
        ("Take a screenshot", "screenshot"),
        ("Wait 1 second", "wait"),
        ("Use native browser", "browser_mode"),
        ("Use managed browser", "browser_mode"),
        ("List apps", "list_apps"),
        ("List windows", "list_windows"),
        ("List controls", "list_controls"),
        ("Refresh apps", "refresh_apps"),
    ],
)
def test_everyday_deterministic_commands_bypass_planner(command, expected_kind):
    plan = resolve_command(prepare_command(command), AppCatalog(lambda: []))
    assert isinstance(plan, Plan)
    assert plan.steps[0].kind == expected_kind


def test_non_observable_side_effects_never_run_as_direct_prefix():
    # Mute/screenshot/wait/mkdir must not execute as direct_prefix before the planner
    # receives the full original goal (prevents duplicate side effects / blocked progress).
    assert direct_prefix(
        prepare_command("Mute and change the theme to dark mode"),
        AppCatalog(lambda: []),
    ) is None
    assert direct_prefix(
        prepare_command("Take a screenshot and change the theme to dark mode"),
        AppCatalog(lambda: []),
    ) is None


def test_spoken_drive_mkdir_normalizes_cleanly_and_ambiguous_folder_stays_with_planner():
    spoken = resolve_command(
        prepare_command("Create a folder called Notes in D drive"),
        AppCatalog(lambda: []),
    )
    assert isinstance(spoken, Plan)
    assert spoken.steps[0].kind == "mkdir"
    assert spoken.steps[0].args["path"] == "D:/Notes"

    ambiguous = prepare_command("Create a folder called Notes in my project folder")
    assert resolve_command(ambiguous, AppCatalog(lambda: [])) is ambiguous

    known = resolve_command(
        prepare_command("Create a folder called Notes in Downloads"),
        AppCatalog(lambda: []),
    )
    assert isinstance(known, Plan)
    assert known.steps[0].kind == "mkdir"


def test_observe_for_skips_full_uia_and_recovers_stale_target_safely():
    backend = object.__new__(WindowsBackend)
    observed_full = []
    observed_windows = []

    class FakeNative:
        target = 999  # Stale closed HWND

        class gui:
            @staticmethod
            def GetForegroundWindow():
                return 100

            @staticmethod
            def IsWindow(hwnd):
                return hwnd == 100

            @staticmethod
            def GetWindowText(hwnd):
                return "Target Window" if hwnd == 100 else ""

        def observe(self, query=""):
            observed_full.append(query)
            return Observation(foreground=100, title="Target Window")

        def windows(self):
            observed_windows.append(True)
            return [{"hwnd": 100, "title": "Target Window", "process": "notepad.exe"}]

        def ensure_safe(self, hwnd):
            if hwnd != 100:
                raise AutomationError("Protected window")

    backend.native = FakeNative()
    for kind in (
        "open_app", "open_path", "volume", "mute", "settings",
        "mkdir", "wait", "browser_mode", "list_windows", "list_controls",
    ):
        obs = backend.observe_for(Intent(kind, {}))
        assert isinstance(obs, Observation)
    assert observed_full == []
    assert observed_windows == []

    win_obs = backend.observe_for(Intent("minimize_window", {"target": "Target Window"}))
    assert len(win_obs.windows) == 1
    assert win_obs.foreground == 100
    assert backend.native.target == 0  # Stale target 999 was reset cleanly.
    assert observed_full == []
    assert observed_windows == [True]


def test_browser_alias_resolves_to_edge_or_firefox_and_excludes_pwas(monkeypatch):
    import flowpilot.apps as apps_mod

    monkeypatch.setattr(apps_mod, "default_browser_executable", lambda: r"C:\Edge\msedge.exe")
    edge_with_pwas = AppCatalog(lambda: [
        InstalledApp(
            "pwa1", "Acme Board", "appsfolder", "Microsoft.MicrosoftEdge._crx.abc123",
            ("msedge.exe",), executable=r"C:\Edge\msedge.exe", signature="p1",
        ),
        InstalledApp(
            "pwa2", "Bing App", "shortcut", r"C:\Users\u\Bing.lnk", ("msedge.exe",),
            shortcut=ShortcutMetadata(r"C:\Edge\msedge.exe", arguments="--app=https://bing.com"),
            executable=r"C:\Edge\msedge.exe", signature="p2",
        ),
        InstalledApp(
            "edge", "Microsoft Edge", "exe", r"C:\Edge\msedge.exe",
            ("msedge.exe",), ("edge",), executable=r"C:\Edge\msedge.exe", signature="s1",
        ),
    ])
    assert [a.name for a in edge_with_pwas.exact("browser")] == ["Microsoft Edge"]
    assert [a.name for a in edge_with_pwas.search("the web browser")] == ["Microsoft Edge"]
    assert [a.name for a in edge_with_pwas.search("browser app")] == ["Microsoft Edge"]

    monkeypatch.setattr(apps_mod, "default_browser_executable", lambda: "")
    firefox_only = AppCatalog(lambda: [
        InstalledApp("ff", "Mozilla Firefox", "exe", r"C:\Firefox\firefox.exe", ("firefox.exe",), signature="s2"),
    ])
    assert [a.name for a in firefox_only.exact("a browser")] == ["Mozilla Firefox"]


def test_browser_alias_prefers_windows_registered_default_browser(monkeypatch):
    import flowpilot.apps as apps_mod

    monkeypatch.setattr(apps_mod, "default_browser_executable", lambda: r"C:\Brave\brave.exe")
    catalog = AppCatalog(lambda: [
        InstalledApp("chrome", "Google Chrome", "exe", r"C:\Chrome\chrome.exe", ("chrome.exe",), signature="s1"),
        InstalledApp("brave", "Brave", "exe", r"C:\Brave\brave.exe", ("brave.exe",), signature="s2"),
    ])
    assert [a.name for a in catalog.exact("browser")] == ["Brave"]


def test_browser_agent_does_not_steal_non_chrome_apps_or_english_words():
    # Non-Chrome apps and English words must remain desktop tasks, never silently
    # substituted with Playwright's managed Chromium.
    for cmd in (
        "Open Firefox",
        "Open Brave",
        "Open EdgeView",
        "On the edge of the screen click Help",
    ):
        assert browser_task(cmd) is False

    # Explicit browser/Chrome phrases with polite prefix and "use" work cleanly.
    assert browser_task("Use browser") is True
    assert browser_steps("Use browser")[0].kind == "launch"
    assert browser_task("Please in browser: search for Python") is True
    assert browser_steps("Please in browser: search for Python")[0].kind == "search"


def test_managed_browser_falls_back_with_isolated_profile_and_accurate_errors(tmp_path, monkeypatch):
    attempted = []
    profiles = []

    class FakeContext:
        pages = [SimpleNamespace(url="about:blank", is_closed=lambda: False)]

        def set_default_timeout(self, ms):
            pass

        def on(self, event, handler):
            pass

        def close(self):
            pass

    class FakeChromium:
        def launch_persistent_context(self, profile, **kwargs):
            channel = kwargs.get("channel")
            attempted.append(channel)
            profiles.append(Path(profile).name)
            if channel in ("chrome", "msedge"):
                raise RuntimeError(f"Chromium distribution '{channel}' is not found at expected path")
            return FakeContext()

    class FakePlaywright:
        chromium = FakeChromium()

        def stop(self):
            pass

    class FakeSync:
        def start(self):
            return FakePlaywright()

    import playwright.sync_api as pw_sync

    monkeypatch.setattr(pw_sync, "sync_playwright", lambda: FakeSync())
    tools = BrowserTools(tmp_path, headless=True, channel="chrome")
    tools.start()
    try:
        assert attempted == ["chrome", "msedge", None]
        assert profiles == ["browser-profile", "browser-profile-msedge", "browser-profile-chromium"]
        assert tools.channel is None
    finally:
        tools.close()


def test_managed_browser_missing_all_channels_gives_install_error(tmp_path, monkeypatch):
    class FakeChromium:
        def launch_persistent_context(self, profile, **kwargs):
            raise RuntimeError("Distribution not found")

    class FakePlaywright:
        chromium = FakeChromium()

        def stop(self):
            pass

    class FakeSync:
        def start(self):
            return FakePlaywright()

    import playwright.sync_api as pw_sync

    monkeypatch.setattr(pw_sync, "sync_playwright", lambda: FakeSync())
    tools = BrowserTools(tmp_path, headless=True, channel="chrome")
    with pytest.raises(AutomationError, match="playwright install chromium"):
        tools.start()


def test_editor_finds_control_beyond_legacy_500_descendant_limit():
    class FakeControl:
        def __init__(self, control_type, name, rid, focused=False):
            self.element_info = SimpleNamespace(
                control_type=control_type, name=name, runtime_id=rid, class_name="Edit"
            )
            self._focused = focused

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

        def has_keyboard_focus(self):
            return self._focused

    class FakeWindow:
        def descendants(self, control_type=None):
            all_nodes = [FakeControl("Text", f"t{i}", (1, i)) for i in range(600)]
            edit = FakeControl("Edit", "Deep Input", (1, 999))
            all_nodes.append(edit)
            if control_type is None:
                return all_nodes
            return [c for c in all_nodes if c.element_info.control_type == control_type]

    native = object.__new__(NativeDesktop)
    native.desktop = SimpleNamespace(window=lambda handle: SimpleNamespace(wrapper_object=lambda: FakeWindow()))
    native.gui = SimpleNamespace()
    found = native.editor(1234)
    assert found.element_info.name == "Deep Input"


def test_codex_seed_observation_only_observes_mentioned_apps_and_propagates_cancel():
    import threading

    from test_command_planner import owned_runtime

    runtime, _, _, _ = owned_runtime()
    runtime.backend.apps = AppCatalog(lambda: [
        InstalledApp("1p", "1Password", "exe", r"C:\Apps\1Password.exe", ("1password.exe",), signature="s0"),
        InstalledApp("owned", "Owned unfamiliar app", "exe", r"C:\Apps\owned.exe", ("owned.exe",), signature="s1"),
    ])
    # Unrelated goal (names no installed app): must NOT seed alphabetical-first 1Password!
    control = FlowPilotToolSession(runtime, "Change display brightness", threading.Event())
    try:
        state = control.start()
        seeded = CodexNativeClient._seeded_state(state, control)
        assert "initial_observation" not in seeded
    finally:
        control.close()

    # Goal naming an installed app: seeds that exact app!
    control2 = FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    try:
        state2 = control2.start()
        seeded2 = CodexNativeClient._seeded_state(state2, control2)
        assert seeded2["initial_observation"]["snapshot"]
    finally:
        control2.close()

    # Cancelled event must propagate, never be swallowed.
    cancel = threading.Event()
    control3 = FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", cancel)
    try:
        control3.start()
        cancel.set()
        with pytest.raises(Cancelled):
            control3.seed_observation()
    finally:
        control3.close()


def test_local_drives_and_missing_drive_message():
    drives = local_drives()
    assert isinstance(drives, tuple)
    if drives:
        assert all(len(d) == 3 and d[1:] == ":\\" for d in drives)
        missing = next((c for c in "ZYXWVUTSRQPONMLKJIHGFED" if not Path(f"{c}:/").exists()), None)
        if missing:
            with pytest.raises(AutomationError, match=f"Drive {missing}: does not exist on this computer"):
                resolve_folder(f"{missing}:/")
