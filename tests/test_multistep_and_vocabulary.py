"""Tests for 3+ step multi-tasks, spoken drive mkdir grants, screenshot, and everyday laptop vocabulary."""

import hashlib
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.apps import AppCatalog, InstalledApp
from flowpilot.backend import WindowsBackend
from flowpilot.browser_agent import browser_task
from flowpilot.commands import direct_prefix, extract_user_mkdir_paths, prepare_command, resolve_command
from flowpilot.engine import Engine
from flowpilot.files import FileTools, PathBoundary
from flowpilot.goals import GoalContext
from flowpilot.jev import DeterministicSelector
from flowpilot.models import Action, AutomationError, Intent, Observation, Plan, Result
from flowpilot.native import NativeDesktop
from flowpilot.native_planner import FlowPilotToolSession
from flowpilot.parser import CommandParser, ParseError, normalize_folder_destination
from flowpilot.planner_runtime import PlannerRuntime
from flowpilot.planning import TOOLS, PlanningFrame
from flowpilot.task_state import TaskProgress


@pytest.fixture
def common_catalog(tmp_path):
    entries = []
    for key, name in (("notepad", "Notepad"), ("calc", "Calculator"), ("chrome", "Google Chrome")):
        exe = tmp_path / f"{key}.exe"
        exe.write_bytes(b"fixture")
        aliases = ("chrome",) if key == "chrome" else ()
        entries.append(InstalledApp(key, name, "exe", str(exe), aliases=aliases))
    return AppCatalog(lambda: entries)


# ---------------------------------------------------------------------------
# 1. Spoken drive & folder creation (D: drive mkdir + TaskPathGrant safety)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command,expected_path",
    [
        ("Create a folder called Test in D drive", "D:/Test"),
        ("Create a new folder named Demo on the D drive", "D:/Demo"),
        ("Make a folder in D drive called Work", "D:/Work"),
        ("Make a new folder called Temp on D:", "D:/Temp"),
        ("New folder called Notes on Desktop", "Desktop/Notes"),
        ("Create a folder called Reports in my Downloads folder", "Downloads/Reports"),
        ("Create a folder in D drive", "D:/New folder"),
        ("Create a folder called Old and New in Downloads", "Downloads/Old and New"),
    ],
)
def test_spoken_drive_and_known_folder_mkdir_parsing(command, expected_path):
    plan = CommandParser().parse(command)
    assert len(plan.steps) == 1
    assert plan.steps[0].kind == "mkdir"
    assert plan.steps[0].args["path"] == expected_path


def test_normalize_folder_destination_handles_subpaths():
    assert normalize_folder_destination("D drive") == "D:"
    assert normalize_folder_destination("the E: drive/Projects") == "E:/Projects"
    assert normalize_folder_destination("my Documents folder/2026") == "Documents/2026"
    assert normalize_folder_destination("D:\\Work\\") == "D:/Work"


def test_engine_mkdir_outside_roots_uses_single_step_grant_and_revokes_after(tmp_path):
    configured = tmp_path / "Downloads"
    configured.mkdir()
    outside_parent = tmp_path / "OutsideDrive"
    outside_parent.mkdir()
    target = outside_parent / "Reports"

    class MinimalMkdirBackend:
        def __init__(self):
            self.boundary = PathBoundary([configured], aliases={"downloads": configured})
            self.files = FileTools(self.boundary)

        def observe_for(self, step):
            return Observation()

        def candidates(self, step, obs):
            resolved = str(self.boundary.resolve(step.args["path"], operation=step.kind))
            return [Action("a0", step.kind, {"path": resolved}, f"{step.kind}: {resolved}")]

        def validate(self, action):
            self.boundary.resolve(action.args["path"], operation=action.kind)

        def execute(self, action, cancel):
            if action.kind == "mkdir":
                self.files.mkdir(action.args["path"])
                return Result(Path(action.args["path"]).is_dir(), "Folder created")
            raise AutomationError("unexpected")

    backend = MinimalMkdirBackend()
    engine = Engine(backend, DeterministicSelector(), require_approval=False)
    results = engine.run(Plan("create folder", (Intent("mkdir", {"path": str(target)}),)), threading.Event())
    assert len(results) == 1 and results[0].verified
    assert target.is_dir()
    # Grant MUST be revoked immediately after the single mkdir step finishes.
    with pytest.raises(PermissionError):
        backend.boundary.resolve(target, operation="mkdir")
    with pytest.raises(PermissionError):
        backend.boundary.resolve(outside_parent / "Sibling", operation="mkdir")


def test_engine_mkdir_allows_two_step_nested_creation_in_same_plan(tmp_path):
    configured = tmp_path / "Downloads"
    configured.mkdir()
    outside_parent = tmp_path / "OutsideDrive"
    outside_parent.mkdir()
    first = outside_parent / "Parent"
    second = first / "Child"

    class MinimalMkdirBackend:
        def __init__(self):
            self.boundary = PathBoundary([configured])
            self.files = FileTools(self.boundary)

        def observe_for(self, step):
            return Observation()

        def candidates(self, step, obs):
            resolved = str(self.boundary.resolve(step.args["path"], operation=step.kind))
            return [Action("a0", step.kind, {"path": resolved}, f"mkdir: {resolved}")]

        def validate(self, action):
            self.boundary.resolve(action.args["path"], operation=action.kind)

        def execute(self, action, cancel):
            self.files.mkdir(action.args["path"])
            return Result(Path(action.args["path"]).is_dir(), "Folder created")

    backend = MinimalMkdirBackend()
    engine = Engine(backend, DeterministicSelector(), require_approval=False)
    plan = Plan("nested", (Intent("mkdir", {"path": str(first)}), Intent("mkdir", {"path": str(second)})))
    results = engine.run(plan, threading.Event())
    assert all(r.verified for r in results)
    assert second.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows protected directories and drives")
def test_engine_mkdir_still_blocks_protected_paths_and_missing_drives(tmp_path, monkeypatch):
    configured = tmp_path / "Downloads"
    configured.mkdir()
    fake_windows = tmp_path / "FakeWindows"
    fake_windows.mkdir()
    monkeypatch.setenv("WINDIR", str(fake_windows))

    class MinimalBackend:
        def __init__(self):
            self.boundary = PathBoundary([configured])
            self.files = FileTools(self.boundary)

        def observe_for(self, step):
            return Observation()

        def candidates(self, step, obs):
            return [Action("a0", "mkdir", {"path": str(self.boundary.resolve(step.args["path"], operation="mkdir"))}, "mkdir")]

        def validate(self, action):
            self.boundary.resolve(action.args["path"], operation="mkdir")

        def execute(self, action, cancel):
            self.files.mkdir(action.args["path"])
            return Result(True, "ok")

    engine = Engine(MinimalBackend(), DeterministicSelector(), require_approval=False)
    with pytest.raises(PermissionError, match="protected|Windows"):
        engine.run(Plan("bad", (Intent("mkdir", {"path": str(fake_windows / "evil")}),)), threading.Event())

    import flowpilot.navigation as navigation

    monkeypatch.setattr(navigation, "local_drives", lambda: ("C:\\",))
    with pytest.raises(AutomationError, match=r"Drive Z: is not available.*C:\\"):
        engine.run(Plan("missing drive", (Intent("mkdir", {"path": "Z:/Demo"}),)), threading.Event())


def test_extract_user_mkdir_paths_and_tool_session_grants_only_safe_user_paths(tmp_path):
    configured = tmp_path / "Downloads"
    configured.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    target = outside / "ProjectX"

    assert extract_user_mkdir_paths(
        f'Open Notepad, create a folder called ProjectX in "{outside}", and take a screenshot'
    ) == [str(target).replace("\\", "/")]

    backend = SimpleNamespace(
        boundary=PathBoundary([configured]),
        files=None,
        apps=AppCatalog(lambda: []),
        native=SimpleNamespace(windows=lambda: [], target=0, gui=SimpleNamespace(GetForegroundWindow=lambda: 0)),
        journal=None,
    )
    runtime = PlannerRuntime(backend, DeterministicSelector(), require_approval=False)
    session = FlowPilotToolSession(
        runtime,
        f'Open Notepad, create a folder called ProjectX in "{outside}", and take a screenshot',
        threading.Event(),
    )
    session.start()
    try:
        assert runtime.session.boundary.resolve(str(target), operation="mkdir") == target
    finally:
        session.close()


# ---------------------------------------------------------------------------
# 2. 3+ step multi-tasks, screenshot, pronoun chaining & planner support
# ---------------------------------------------------------------------------


def test_three_and_four_step_multi_tasks_parse_and_resolve_directly(common_catalog):
    p1 = resolve_command(
        prepare_command("Open Notepad, write Hello World, and take a screenshot"),
        common_catalog,
    )
    assert isinstance(p1, Plan)
    assert [s.kind for s in p1.steps] == ["open_app", "type_text", "screenshot"]
    assert p1.steps[1].args["text"] == "Hello World"

    p2 = resolve_command(
        prepare_command("Open Notepad, clear things on notepad, write Hi Rohit, and take a screenshot"),
        common_catalog,
    )
    assert isinstance(p2, Plan)
    assert [s.kind for s in p2.steps] == ["open_app", "clear_text", "type_text", "screenshot"]

    p3 = resolve_command(
        prepare_command("Open Calculator, take a screenshot, and close it"),
        common_catalog,
    )
    assert isinstance(p3, Plan)
    assert [s.kind for s in p3.steps] == ["open_app", "screenshot", "close_window"]
    assert p3.steps[2].args["target"] == "calculator"

    p4 = resolve_command(
        prepare_command("Open Notepad, copy all text, and minimize it"),
        common_catalog,
    )
    assert isinstance(p4, Plan)
    assert [s.kind for s in p4.steps] == ["open_app", "keys", "keys", "minimize_window"]
    assert p4.steps[1].args["keys"] == ["ctrl", "a"]
    assert p4.steps[2].args["keys"] == ["ctrl", "c"]
    assert p4.steps[3].args["target"] == "notepad"

    p5 = resolve_command(
        prepare_command("Create a folder called Reports in D drive, open D drive, and take a screenshot"),
        common_catalog,
    )
    assert isinstance(p5, Plan)
    assert [s.kind for s in p5.steps] == ["mkdir", "open_path", "screenshot"]
    assert p5.steps[0].args["path"] == "D:/Reports"
    assert p5.steps[1].args["path"] == "D:/"


def test_browser_task_does_not_hijack_chrome_desktop_multistep_commands():
    assert browser_task("Open Chrome, take a screenshot, and close Chrome") is False
    assert browser_task("Open Chrome and create a folder called Test in D drive") is False
    assert browser_task("Open Chrome and mute volume") is False
    # Pure browser commands still route to browser_agent.
    assert browser_task("Open Chrome and go to example.com") is True
    assert browser_task("Open Chrome and search for python tutorials") is True


def test_task_progress_handles_three_step_comma_separated_goals_with_screenshot(tmp_path):
    folder = tmp_path / "Demo"
    goal = f'Open Workbench, create a folder called Demo in "{tmp_path}", and take a screenshot'
    state = TaskProgress.from_goal(GoalContext.from_text(goal))
    assert [r.kind for r in state.requirements] == ["open_app", "folder_exists", "screenshot"]
    assert Path(state.requirements[1].expected) == folder

    # Verify ordered progression through all 3 requirements.
    state.observe(Observation(10, "Workbench"), reader=lambda item: item.kind == "open_app")
    assert state.requirements[0].verified and state.remaining == ("r1", "r2")
    folder.mkdir()
    state.observe(Observation(10, "Workbench"), reader=lambda item: item.kind == "open_app")
    assert state.requirements[1].verified and state.remaining == ("r2",)
    state.record(
        Action("s0", "screenshot", {}, "Screenshot"),
        Result(True, "Saved locally", operation="screenshot", evidence_class="code", effect_verified=True),
    )
    state.observe(Observation(10, "Workbench"), reader=lambda item: item.kind == "open_app")
    assert state.completion_status() == "complete"
    assert state.proof().verified == 3


def test_task_progress_preserves_leading_scope_clause_with_comma():
    state = TaskProgress.from_goal(GoalContext.from_text("In Workbench, go to Sessions"))
    assert len(state.requirements) == 1
    assert state.requirements[0].kind == "visit"
    assert state.requirements[0].expected == "Sessions"
    assert state.requirements[0].binding["requested_app"] == "Workbench"


def test_planning_frame_supports_screenshot_settings_clear_text_and_relative_volume():
    assert "screenshot" in TOOLS
    assert "settings" in TOOLS
    assert "clear_text" in TOOLS
    frame = PlanningFrame(Observation(10, "Notepad"), (), [])
    ctx = GoalContext.from_text("Take a screenshot")

    op = frame.resolve(
        {"status": "action", "remaining": ["Take a screenshot"],
         "operation": {"kind": "screenshot", "target": "current", "args": {}}},
        ctx,
    )
    assert op.intent.kind == "screenshot"

    op_settings = frame.resolve(
        {"status": "action", "remaining": ["Open battery settings"],
         "operation": {"kind": "settings", "target": "current", "args": {"page": "battery"}}},
        ctx,
    )
    assert op_settings.intent.kind == "settings" and op_settings.intent.args["page"] == "battery"

    with pytest.raises(AutomationError, match="Settings"):
        frame.resolve(
            {"status": "action", "remaining": ["Bad settings"],
             "operation": {"kind": "settings", "target": "current", "args": {"page": "nonexistent_page"}}},
            ctx,
        )

    op_vol = frame.resolve(
        {"status": "action", "remaining": ["Volume up"],
         "operation": {"kind": "volume", "target": "current", "args": {"delta": 10}}},
        ctx,
    )
    assert op_vol.intent.args["delta"] == 10

    with pytest.raises(AutomationError, match="level or delta"):
        frame.resolve(
            {"status": "action", "remaining": ["Bad vol"],
             "operation": {"kind": "volume", "target": "current", "args": {"level": 50, "delta": 10}}},
            ctx,
        )


# ---------------------------------------------------------------------------
# 3. Everyday day-to-day laptop vocabulary, clear_text, clipboard & audio
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command,expected",
    [
        ("Clear all text", [("clear_text", {})]),
        ("Erase everything", [("clear_text", {})]),
        ("Delete all text", [("clear_text", {})]),
        ("Clear things on notepad", [("focus_window", {"target": "notepad"}), ("clear_text", {})]),
        ("Clear notepad", [("focus_window", {"target": "notepad"}), ("clear_text", {})]),
        ("In Notepad, clear everything", [("focus_window", {"target": "notepad"}), ("clear_text", {})]),
        ("Select all", [("keys", {"keys": ["ctrl", "a"]})]),
        ("Copy all text", [("keys", {"keys": ["ctrl", "a"]}), ("keys", {"keys": ["ctrl", "c"]})]),
        ("Copy all texts", [("keys", {"keys": ["ctrl", "a"]}), ("keys", {"keys": ["ctrl", "c"]})]),
        ("Copy everything from notepad", [
            ("focus_window", {"target": "notepad"}),
            ("keys", {"keys": ["ctrl", "a"]}),
            ("keys", {"keys": ["ctrl", "c"]}),
        ]),
        ("Copy", [("keys", {"keys": ["ctrl", "c"]})]),
        ("Cut all text", [("keys", {"keys": ["ctrl", "a"]}), ("keys", {"keys": ["ctrl", "x"]})]),
        ("Paste", [("keys", {"keys": ["ctrl", "v"]})]),
        ("Paste in notepad", [("focus_window", {"target": "notepad"}), ("keys", {"keys": ["ctrl", "v"]})]),
        ("Undo", [("keys", {"keys": ["ctrl", "z"]})]),
        ("Redo", [("keys", {"keys": ["ctrl", "y"]})]),
        ("Save file", [("keys", {"keys": ["ctrl", "s"]})]),
        ("Open find", [("keys", {"keys": ["ctrl", "f"]})]),
        ("New tab", [("keys", {"keys": ["ctrl", "t"]})]),
        ("Close this tab", [("keys", {"keys": ["ctrl", "w"]})]),
        ("Reopen closed tab", [("keys", {"keys": ["ctrl", "shift", "t"]})]),
        ("Next tab", [("keys", {"keys": ["ctrl", "tab"]})]),
        ("Previous tab", [("keys", {"keys": ["ctrl", "shift", "tab"]})]),
        ("Refresh page", [("keys", {"keys": ["f5"]})]),
        ("Zoom in", [("keys", {"keys": ["ctrl", "plus"]})]),
        ("Zoom out", [("keys", {"keys": ["ctrl", "minus"]})]),
        ("Reset zoom", [("keys", {"keys": ["ctrl", "0"]})]),
        ("Go back", [("keys", {"keys": ["alt", "left"]})]),
        ("Go forward", [("keys", {"keys": ["alt", "right"]})]),
        ("Volume up", [("volume", {"delta": 10})]),
        ("Increase the volume by 25", [("volume", {"delta": 25})]),
        ("Volume down", [("volume", {"delta": -10})]),
        ("Turn down volume by 15 percent", [("volume", {"delta": -15})]),
        ("Louder", [("volume", {"delta": 10})]),
        ("Quieter", [("volume", {"delta": -10})]),
        ("Mute sound", [("mute", {"enabled": True})]),
        ("Turn off audio", [("mute", {"enabled": True})]),
        ("Unmute audio", [("mute", {"enabled": False})]),
        ("Please take a screenshot", [("screenshot", {})]),
        ("Can you capture the screen?", [("screenshot", {})]),
        ("Minimize this window", [("minimize_window", {"target": "current window"})]),
        ("Close this window", [("close_window", {"target": "current window"})]),
        ("Open battery settings", [("settings", {"page": "battery"})]),
        ("Wait a second", [("wait", {"seconds": 1})]),
        # Ensure filesystem commands do NOT collide with editing shortcuts.
        ("Delete Downloads/old.txt", [("delete", {"path": "Downloads/old.txt"})]),
        ("Copy Documents/a.txt to Documents/b.txt", [("copy", {"source": "Documents/a.txt", "destination": "Documents/b.txt"})]),
        ("Refresh apps", [("refresh_apps", {})]),
    ],
)
def test_everyday_laptop_vocabulary_parsing(command, expected):
    plan = CommandParser().parse(command)
    assert [(s.kind, dict(s.args)) for s in plan.steps] == expected


def test_generative_writing_and_field_targets_do_not_bypass_planner(common_catalog):
    poem = prepare_command("Open Notepad and write a short poem about rain")
    assert resolve_command(poem, common_catalog) is poem
    # Leading open_app can still run as direct_prefix!
    prefix = direct_prefix(poem, common_catalog)
    assert isinstance(prefix, Plan) and [s.kind for s in prefix.steps] == ["open_app"]

    # Explicit quoted literal DOES run directly.
    quoted = resolve_command(prepare_command('Open Notepad and write "a short poem about rain"'), common_catalog)
    assert isinstance(quoted, Plan)
    assert [s.kind for s in quoted.steps] == ["open_app", "type_text"]
    assert quoted.steps[1].args["text"] == "a short poem about rain"

    # Field target parses as fill_field, not literal type_text.
    filled = CommandParser().parse("Type hello in the search box")
    assert filled.steps[0].kind == "fill_field"
    assert filled.steps[0].args["label"] == "search"
    assert filled.steps[0].args["text"] == "hello"


def test_current_window_actions_are_directable_without_app_lookup():
    catalog = AppCatalog(lambda: [])
    for cmd, kind in (
        ("Minimize this window", "minimize_window"),
        ("Maximize this window", "maximize_window"),
        ("Close this window", "close_window"),
        ("Please take a screenshot", "screenshot"),
        ("Copy all text", "keys"),
        ("Clear all text", "clear_text"),
    ):
        plan = resolve_command(prepare_command(cmd), catalog)
        assert isinstance(plan, Plan)
        assert plan.steps[0].kind == kind


def test_native_clear_text_verifies_empty_and_handles_fallback_and_already_empty(monkeypatch):
    import flowpilot.native as native_mod

    monkeypatch.setattr(native_mod, "process_name", lambda hwnd: "notepad.exe")

    class FakeEditor:
        def __init__(self, initial, *, supports_set_edit=True):
            self.text = initial
            self.supports_set_edit = supports_set_edit
            self.focused = False
            self.element_info = SimpleNamespace(control_type="Document")

        def set_focus(self):
            self.focused = True

        def has_keyboard_focus(self):
            return self.focused

        def set_edit_text(self, value):
            if not self.supports_set_edit:
                raise NotImplementedError("RichEdit")
            self.text = value

    def make_native(editor):
        native = object.__new__(NativeDesktop)
        native.gui = SimpleNamespace(GetForegroundWindow=lambda: 100)
        native.focus = lambda hwnd: None
        native.editor = lambda hwnd: editor
        native.bound_editor = lambda hwnd, meta: editor
        native.check_password = lambda ctrl: None
        native.read_text = lambda ctrl: ctrl.text
        native.select_all = lambda ctrl: Result(True, "selected")
        pressed = []

        class FakeInput:
            def press(self, key):
                pressed.append(key)
                if key == "backspace":
                    editor.text = ""

        native.input = FakeInput()
        return native, pressed

    # Already empty succeeds immediately without pressing keys.
    ed0 = FakeEditor("")
    nat0, p0 = make_native(ed0)
    r0 = nat0.clear_text(100)
    assert r0.verified and r0.effect_verified is True and p0 == []
    assert r0.evidence["value_sha256"] == hashlib.sha256(b"").hexdigest()

    # ValuePattern path clears directly.
    ed1 = FakeEditor("old content", supports_set_edit=True)
    nat1, p1 = make_native(ed1)
    r1 = nat1.clear_text(100)
    assert r1.verified and ed1.text == "" and p1 == []

    # RichEdit / Notepad fallback uses select_all + backspace and verifies readback empty.
    ed2 = FakeEditor("hello notepad", supports_set_edit=False)
    nat2, p2 = make_native(ed2)
    r2 = nat2.clear_text(100)
    assert r2.verified and ed2.text == "" and p2 == ["backspace"]

    # Shell processes are strictly refused.
    monkeypatch.setattr(native_mod, "process_name", lambda hwnd: "powershell.exe")
    with pytest.raises(AutomationError, match="Terminal"):
        nat2.clear_text(100)


def test_dispatch_keys_verifies_copy_via_clipboard_sequence_number(monkeypatch):
    import flowpilot.native as native_mod

    seq = [10]
    monkeypatch.setattr(native_mod, "clipboard_sequence_number", lambda: seq[0])

    class FakeControl:
        def __init__(self, text):
            self.text = text
            self.focused = False
            self.element_info = SimpleNamespace(control_type="Document")

        def set_focus(self):
            self.focused = True

        def has_keyboard_focus(self):
            return self.focused

    native = object.__new__(NativeDesktop)
    native.fingerprint = lambda hwnd: ("Notepad", ("same",))
    native.check_password = lambda ctrl: None
    native.read_text = lambda ctrl: ctrl.text

    def fake_hotkey(*keys):
        if list(keys) == ["ctrl", "c"] and ctrl.text:
            seq[0] += 1
        elif list(keys) == ["ctrl", "v"]:
            ctrl.text += " pasted"

    native.input = SimpleNamespace(hotkey=fake_hotkey)

    # Copy with unchanged UIA fingerprint verifies via clipboard sequence number!
    ctrl = FakeControl("important notes")
    res_copy = native.dispatch_keys(100, ["ctrl", "c"], ctrl)
    assert res_copy.verified and res_copy.effect_verified is True

    # Copy on an empty field fails honestly instead of claiming success.
    ctrl = FakeControl("")
    res_empty = native.dispatch_keys(100, ["ctrl", "c"], ctrl)
    assert not res_empty.verified and "empty" in res_empty.detail.lower()

    # Paste verifies via editor text readback even when UIA fingerprint stub is unchanged.
    ctrl = FakeControl("hello")
    res_paste = native.dispatch_keys(100, ["ctrl", "v"], ctrl)
    assert res_paste.verified and res_paste.effect_verified is True


def test_backend_relative_volume_clamps_cleanly(monkeypatch):
    import sys

    class FakeEndpoint:
        def __init__(self, scalar):
            self.scalar = scalar

        def GetMasterVolumeLevelScalar(self):
            return self.scalar

        def SetMasterVolumeLevelScalar(self, val, ctx):
            self.scalar = val

    endpoint = FakeEndpoint(0.95)
    fake_pycaw = SimpleNamespace(AudioUtilities=SimpleNamespace(GetSpeakers=lambda: SimpleNamespace(EndpointVolume=endpoint)))
    monkeypatch.setitem(sys.modules, "pycaw", SimpleNamespace(pycaw=fake_pycaw))
    monkeypatch.setitem(sys.modules, "pycaw.pycaw", fake_pycaw)

    backend = object.__new__(WindowsBackend)
    res_up = backend.execute(Action("a0", "volume", {"delta": 10}, "vol up"), threading.Event())
    assert res_up.verified and res_up.evidence["level"] == 100
    res_down = backend.execute(Action("a1", "volume", {"delta": -30}, "vol down"), threading.Event())
    assert res_down.verified and res_down.evidence["level"] == 70


def test_pronoun_without_prior_app_raises_clear_parse_error():
    with pytest.raises(ParseError, match="open an app first"):
        CommandParser().parse("Close it")
    with pytest.raises(ParseError, match="open an app first"):
        CommandParser().parse("Quit it")


# ---------------------------------------------------------------------------
# 4. Adversarial review regression tests (all 13 findings)
# ---------------------------------------------------------------------------


def test_quoted_single_and_curly_literals_never_inject_mkdir_grants():
    # Finding #1: Single/curly-quoted payloads must never split or grant mkdir authority.
    assert extract_user_mkdir_paths(
        "Open Notepad and write 'hi and create a folder called Evil in D drive and close it'"
    ) == []
    assert extract_user_mkdir_paths(
        "Open Notepad and write “hi and create a folder called Evil in D drive”"
    ) == []
    plan = CommandParser().parse("Open Notepad and write 'foo and open calc'")
    assert [s.kind for s in plan.steps] == ["open_app", "type_text"]
    assert plan.steps[1].args["text"] == "foo and open calc"


def test_direct_text_and_keys_block_shells_and_preserve_save_document_boundary(tmp_path, monkeypatch):
    # Finding #2: Shells are refused even without UIAWorker; save_document enforces PathBoundary under UIA.
    import flowpilot.native as native_mod

    monkeypatch.setattr(native_mod, "process_name", lambda hwnd: "powershell.exe")
    native = object.__new__(NativeDesktop)
    with pytest.raises(AutomationError, match="Terminal"):
        native.type_text(100, "whoami")
    with pytest.raises(AutomationError, match="Terminal"):
        native.dispatch_keys(100, ["ctrl", "v"], SimpleNamespace())

    configured = tmp_path / "Docs"
    configured.mkdir()
    outside = tmp_path / "Outside" / "leak.txt"
    backend = object.__new__(WindowsBackend)
    backend.boundary = PathBoundary([configured])
    backend.uia = SimpleNamespace(call=lambda *a, **kw: {"_editor": {"runtime_id": [1], "type": "Document"}})
    backend.native = SimpleNamespace(gui=SimpleNamespace(GetWindowText=lambda h: "Notepad"))
    backend.candidate_cancel = threading.Event()
    obs = Observation(foreground=100, title="Notepad", uia_generation="gen-1")
    with pytest.raises(PermissionError):
        backend.candidates(Intent("save_document", {"path": str(outside)}), obs)


def test_task_progress_observe_keeps_verified_point_in_time_outcomes_and_validates_values():
    # Findings #3 & #4: observe() must not un-verify screenshot/clear_text/volume; volume & clear_text check targets.
    tp = TaskProgress.from_goal(GoalContext.from_text("In Notepad, clear all text"))
    assert tp.requirements[0].kind == "clear_text"
    assert tp.requirements[0].binding["requested_app"] == "Notepad"

    # Clearing Chrome must NOT verify "In Notepad, clear all text".
    tp.record(
        Action("c0", "clear_text", {"_title": "Google Chrome"}, "Clear", 10),
        Result(True, "Cleared", operation="clear_text", evidence_class="code", effect_verified=True),
    )
    assert not tp.requirements[0].verified

    # Clearing Notepad verifies it, and subsequent observe() with reader returning False keeps it verified!
    tp.record(
        Action("c1", "clear_text", {"_title": "Untitled - Notepad"}, "Clear", 10),
        Result(True, "Cleared", operation="clear_text", evidence_class="code", effect_verified=True),
    )
    assert tp.requirements[0].verified
    tp.observe(Observation(10, "Untitled - Notepad"), reader=lambda item: False)
    assert tp.requirements[0].verified

    # Interpreted screenshot via bind_outcome stays verified across observe()!
    tp_shot = TaskProgress.from_goal(GoalContext.from_text("Capture the current state"))
    tp_shot.bind_outcome("r0", {"kind": "screenshot", "expected": "screenshot"})
    tp_shot.record(
        Action("s0", "screenshot", {}, "Screenshot"),
        Result(True, "Saved", operation="screenshot", evidence_class="code", effect_verified=True),
    )
    assert tp_shot.requirements[0].verified
    tp_shot.observe(Observation(10, "App"), reader=lambda item: False)
    assert tp_shot.requirements[0].verified

    # Exact volume target must reject wrong level and delta=0.
    tp_vol = TaskProgress.from_goal(GoalContext.from_text("Set volume to 50"))
    tp_vol.record(
        Action("v0", "volume", {"level": 10}, "Vol"),
        Result(True, "Vol 10", operation="volume", evidence_class="code", effect_verified=True, evidence={"level": 10}),
    )
    assert not tp_vol.requirements[0].verified
    tp_vol.record(
        Action("v1", "volume", {"level": 50}, "Vol"),
        Result(True, "Vol 50", operation="volume", evidence_class="code", effect_verified=True, evidence={"level": 50}),
    )
    assert tp_vol.requirements[0].verified


def test_planning_frame_rejects_zero_or_fractional_volume_delta():
    # Finding #4: delta=0 and fractional deltas rejected.
    frame = PlanningFrame(Observation(10, "App"), (), [])
    ctx = GoalContext.from_text("Volume up")
    for bad in (0, 0.4, -0.5):
        with pytest.raises(AutomationError, match="delta"):
            frame.resolve(
                {"status": "action", "remaining": ["Volume up"],
                 "operation": {"kind": "volume", "target": "current", "args": {"delta": bad}}},
                ctx,
            )


def test_engine_resume_handles_outside_root_mkdir_checkpoint_and_outside_approval(tmp_path):
    # Findings #5 & #6: resume rechecks outside-root mkdir cleanly; outside_roots sets confirmation reason;
    # known-folder alias outside custom file_roots is NOT overridden.
    from flowpilot.journal import TaskJournal
    from flowpilot.policy import confirmation_reason

    configured = tmp_path / "Sandbox"
    configured.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    target = outside / "ResumedFolder"
    restricted_downloads = tmp_path / "RestrictedDownloads"
    restricted_downloads.mkdir()

    class ResumableBackend:
        def __init__(self):
            self.boundary = PathBoundary([configured], aliases={"downloads": restricted_downloads})
            self.files = FileTools(self.boundary)
            self.journal = TaskJournal(tmp_path / "journal")
            self.fail_wait = True

        def observe_for(self, step):
            return Observation()

        def candidates(self, step, obs):
            if step.kind == "mkdir":
                resolved = self.boundary.resolve(step.args["path"], operation="mkdir")
                args = {"path": str(resolved)}
                if not any(resolved.is_relative_to(r) for r in self.boundary.roots):
                    args["_outside_roots"] = True
                return [Action("a0", "mkdir", args, "mkdir", retry_safe=True)]
            return [Action("a0", "wait", dict(step.args), "wait", retry_safe=True)]

        def validate(self, action):
            if action.kind == "mkdir":
                self.boundary.resolve(action.args["path"], operation="mkdir")

        def execute(self, action, cancel):
            if action.kind == "mkdir":
                self.files.mkdir(action.args["path"])
                return Result(Path(action.args["path"]).is_dir(), "created")
            if self.fail_wait:
                raise AutomationError("transient stop")
            return Result(True, "waited")

        def recheck_checkpoint(self, step, stored):
            if step.kind == "mkdir":
                path = self.boundary.resolve(step.args["path"], operation="mkdir")
                return path.is_dir()
            return step.kind == "wait"

    backend = ResumableBackend()
    engine = Engine(backend, DeterministicSelector(), require_approval=False)
    plan = Plan("two step", (Intent("mkdir", {"path": str(target)}), Intent("wait", {"seconds": 0})))
    with pytest.raises(AutomationError, match="transient stop"):
        engine.run(plan, threading.Event())
    assert target.is_dir()
    task_id = engine.task_id

    backend.fail_wait = False
    resumed = engine.run(plan, threading.Event(), resume_task_id=task_id)
    assert len(resumed) == 1 and resumed[0].verified

    # Finding #6a: Outside-root mkdir requires confirmation when require_approval=True.
    outside_action = Action("a0", "mkdir", {"path": str(target), "_outside_roots": True}, "mkdir")
    assert confirmation_reason(outside_action) is not None

    # Finding #6b: Known-folder alias outside sandboxed file_roots is NOT granted!
    with pytest.raises(PermissionError):
        engine.run(Plan("alias", (Intent("mkdir", {"path": "Downloads/Bypass"}),)), threading.Event())


@pytest.mark.parametrize(
    "command",
    [
        "Open Chrome and click mute",
        "Open Chrome and click unmute",
        "In Chrome, click mute",
        "Open Chrome and go to youtube.com and click mute",
        "Open Chrome and go to example.com/mute",
        "Open Chrome and search for mute button",
        "Open Chrome and search for how to take a screenshot",
        "Open Chrome and search for c drive",
        "Open Chrome and search for how to open settings",
        "In browser, search for volume up",
    ],
)
def test_browser_task_preserves_legitimate_browser_commands_with_desktop_words(command):
    # Finding #7: Anchored step-level checks do not hijack browser clicks/URLs/searches.
    assert browser_task(command) is True


def test_parser_prevents_idiomatic_and_splitting_and_folder_clipboard_collisions():
    # Finding #8: Idiomatic pairs stay intact; folder paths don't collide with clipboard/clear.
    s1 = CommandParser().parse("Search for copy and paste")
    assert len(s1.steps) == 1 and s1.steps[0].kind == "web_search"
    assert s1.steps[0].args["query"] == "copy and paste"

    s2 = CommandParser().parse("Search for undo and redo")
    assert len(s2.steps) == 1 and s2.steps[0].kind == "web_search"

    s3 = CommandParser().parse("Create a folder called Copy and Paste in D drive")
    assert len(s3.steps) == 1 and s3.steps[0].kind == "mkdir"
    assert s3.steps[0].args["path"] == "D:/Copy and Paste"

    s4 = CommandParser().parse("Open date and time settings")
    assert len(s4.steps) == 1 and s4.steps[0].kind == "settings"
    assert s4.steps[0].args["page"] == "date and time"

    # Folder targets must not silently invoke clipboard/clear shortcuts.
    with pytest.raises(ParseError):
        CommandParser().parse("paste in Documents")
    del_plan = CommandParser().parse("delete everything in Downloads")
    assert del_plan.steps[0].kind == "delete"
    copy_plan = CommandParser().parse("copy all from Downloads to Desktop")
    assert copy_plan.steps[0].kind == "copy"


def test_relative_volume_is_not_retry_safe_and_keys_target_preserves_focused_listitem():
    # Findings #9 & #11.
    backend = object.__new__(WindowsBackend)
    obs = Observation()
    rel = backend.candidates(Intent("volume", {"delta": 10}), obs)
    assert rel[0].retry_safe is False
    abs_vol = backend.candidates(Intent("volume", {"level": 50}), obs)
    assert abs_vol[0].retry_safe is True

    list_item = SimpleNamespace(element_info=SimpleNamespace(control_type="ListItem"))
    search_box = SimpleNamespace(element_info=SimpleNamespace(control_type="Edit"))
    native = object.__new__(NativeDesktop)
    native.focused_control = lambda hwnd: list_item
    native.editor = lambda hwnd: search_box
    assert native.keys_target(100, ["ctrl", "c"]) is list_item
    assert native.keys_target(100, ["ctrl", "a"]) is search_box


def test_clear_text_falls_back_on_com_error_and_task_progress_resolves_pronouns(monkeypatch):
    # Findings #12 & #13.
    import flowpilot.native as native_mod

    monkeypatch.setattr(native_mod, "process_name", lambda hwnd: "notepad.exe")

    class ComFailEditor:
        text = "winui text"
        focused = False
        element_info = SimpleNamespace(control_type="Document")

        def set_focus(self):
            self.focused = True

        def has_keyboard_focus(self):
            return self.focused

        def set_edit_text(self, value):
            raise RuntimeError("UIA_E_INVALIDOPERATION")

    ed = ComFailEditor()
    native = object.__new__(NativeDesktop)
    native.gui = SimpleNamespace(GetForegroundWindow=lambda: 100)
    native.focus = lambda hwnd: None
    native.editor = lambda hwnd: ed
    native.bound_editor = lambda hwnd, meta: ed
    native.check_password = lambda ctrl: None
    native.read_text = lambda ctrl: ctrl.text
    native.select_all = lambda ctrl: Result(True, "selected")
    native.input = SimpleNamespace(press=lambda k: setattr(ed, "text", "") if k == "backspace" else None)
    assert native.clear_text(100).verified and ed.text == ""

    tp = TaskProgress.from_goal(GoalContext.from_text("Open Notepad, write a short poem, and close it"))
    assert [r.kind for r in tp.requirements] == ["open_app", "unresolved", "close_window"]
    assert tp.requirements[2].expected == "Notepad"
    assert tp.requirements[0].persistent is False

    tp_dt = TaskProgress.from_goal(GoalContext.from_text("Open date and time settings"))
    assert len(tp_dt.requirements) == 1
    assert tp_dt.requirements[0].kind == "settings"
    assert tp_dt.requirements[0].expected == "date and time"

