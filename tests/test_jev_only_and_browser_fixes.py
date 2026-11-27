"""Tests for Jev-only Explorer subfolders, 2-step pickers, browser scroll/routing/speed, Settings UWP, and unquoted text."""

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.backend import WindowsBackend
from flowpilot.browser_agent import BrowserStep, browser_steps, browser_task
from flowpilot.browser_page import BrowserPage
from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.models import Action, Observation, Result
from flowpilot.task_state import TaskProgress


class FakeGoalBackend:
    candidate_inputs_read_only = True

    def __init__(self, target=100):
        self.apps = SimpleNamespace(snapshot=lambda: ())
        self.native = SimpleNamespace(target=target)
        self.boundary = SimpleNamespace(aliases={"downloads": Path("C:/Users/test/Downloads")})

    def candidates(self, intent, obs):
        return [Action("a0", intent.kind, dict(intent.args), f"{intent.kind} {intent.args}", obs.foreground)]


# ---------------------------------------------------------------------------
# 1. File Explorer subfolder discovery in Jev-only mode
# ---------------------------------------------------------------------------


def test_explorer_current_folder_exposes_matching_subfolders_to_jev(tmp_path):
    (tmp_path / "Projects").mkdir()
    (tmp_path / "Archive 2026").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "notes.txt").write_text("file, not folder", encoding="utf-8")

    obs = Observation(
        foreground=100,
        title=tmp_path.name,
        windows=[
            {
                "hwnd": 100,
                "title": tmp_path.name,
                "process": "explorer.exe",
                "shell_folder": True,
                "folder_path": str(tmp_path),
            }
        ],
        controls=[{"name": "Projects", "type": "ListItem", "runtime_id": [1, 1], "patterns": ["select"]}],
        uia_generation="g1",
    )
    actions = GoalCandidates(FakeGoalBackend()).generate(
        GoalContext.from_text("Open Projects"), obs
    )
    open_paths = [a.args.get("path") for a in actions if a.kind == "open_path"]
    assert str(tmp_path / "Projects") in open_paths
    assert str(tmp_path / ".hidden") not in open_paths
    assert str(tmp_path / "notes.txt") not in open_paths


# ---------------------------------------------------------------------------
# 2. 2-step in-app picker tasks (OpenCode model + effort) & dropdown zoom-in
# ---------------------------------------------------------------------------


def test_dropdown_zoom_in_filters_background_controls_after_invoke_and_expand():
    obs = Observation(
        foreground=200,
        title="OpenCode",
        windows=[{"hwnd": 200, "title": "OpenCode", "process": "opencode.exe"}],
        controls=[
            {"name": "Model", "type": "Button", "runtime_id": [1], "patterns": ["invoke"]},
            {"name": "Effort", "type": "Button", "runtime_id": [2], "patterns": ["invoke"]},
            {"name": "GPT 5.4", "type": "MenuItem", "runtime_id": [99], "patterns": ["invoke"]},
        ],
        uia_generation="g1",
    )
    for prev_kind in ("invoke", "expand"):
        history = [{"verified": True, "kind": prev_kind, "_foreground_before": 200, "_control_ids_before": [[1], [2]]}]
        gc = GoalCandidates(FakeGoalBackend(target=200))
        actions = gc.generate(GoalContext.from_text("Change the model to GPT 5.4"), obs, history)
        assert gc.filtered_controls == 2
        invoke_rids = [a.args.get("runtime_id") for a in actions if a.kind == "invoke"]
        assert invoke_rids == [[99]]


def test_two_step_setting_change_completes_both_requirements_in_order():
    tp = TaskProgress.from_goal(
        GoalContext.from_text("Change the model to GPT 5.4 and change the effort to high")
    )
    assert [(r.kind, r.expected) for r in tp.requirements] == [
        ("setting_value", "GPT 5.4"),
        ("setting_value", "high"),
    ]
    assert tp.requirements[0].binding["requested_label"] == "model"
    assert tp.requirements[1].binding["requested_label"] == "effort"

    # Step 1: opening the Model picker does NOT mark r0 complete.
    tp.record(
        Action("a0", "invoke", {"control": {"name": "Model", "runtime_id": [1]}}, "Invoke Model", 200),
        Result(True, "Accepted", operation="invoke", evidence_class="operation", effect_verified=False),
    )
    assert not tp.requirements[0].verified

    # Step 1b: selecting GPT 5.4 checks off r0 and advances immediate_requirement to r1!
    tp.record(
        Action("a1", "select", {"control": {"name": "GPT 5.4", "runtime_id": [99]}}, "Select GPT 5.4", 200),
        Result(True, "Selected", operation="select", evidence_class="code", effect_verified=True),
    )
    tp.observe(
        Observation(200, "OpenCode", controls=[{"name": "GPT 5.4", "type": "Button", "runtime_id": [1]}])
    )
    assert tp.requirements[0].verified and tp.remaining == ("r1",)

    # Step 2: selecting high checks off r1 and completes the 2-step goal!
    tp.record(
        Action("a2", "select", {"control": {"name": "high", "runtime_id": [88]}}, "Select high", 200),
        Result(True, "Selected", operation="select", evidence_class="code", effect_verified=True),
    )
    tp.observe(
        Observation(200, "OpenCode", controls=[{"name": "high", "type": "Button", "runtime_id": [2]}])
    )
    assert tp.completion_status() == "complete"
    assert tp.proof().verified == 2


# ---------------------------------------------------------------------------
# 3. GoalRunner settling speed & unquoted search/field values
# ---------------------------------------------------------------------------


def test_goal_runner_settling_ignores_churning_pixel_rects():
    calls = [0]

    def observe():
        calls[0] += 1
        return Observation(
            10,
            "OpenCode",
            interaction_ready=True,
            controls=[
                {
                    "name": "Model",
                    "type": "Button",
                    "enabled": True,
                    "runtime_id": [1],
                    "rect": [10, 10, 100, 30 + (calls[0] % 2)],
                }
            ],
        )

    class ImmediateCancel:
        def is_set(self):
            return False

        def wait(self, delay):
            return False

    runner = GoalRunner(SimpleNamespace(observe=observe), None)
    runner.observe_ready_goal(GoalContext.from_text("Click Model"), [{"kind": "invoke"}], ImmediateCancel())
    assert calls[0] == 2


def test_unquoted_search_and_fill_generate_jev_candidates_without_affecting_quoted_privacy():
    obs = Observation(
        foreground=300,
        title="Settings",
        windows=[{"hwnd": 300, "title": "Settings", "process": "applicationframehost.exe"}],
        controls=[{"name": "Find a setting", "type": "Edit", "runtime_id": [5], "patterns": ["set_value"]}],
        uia_generation="g1",
    )
    actions = GoalCandidates(FakeGoalBackend(target=300)).generate(
        GoalContext.from_text("Search for Bluetooth"), obs
    )
    assert any(a.kind == "set_value" and a.args.get("text") == "Bluetooth" for a in actions)

    # When quoted payloads exist, ONLY quoted payloads are used.
    quoted_ctx = GoalContext.from_text('Search for "exact secret"')
    quoted_actions = GoalCandidates(FakeGoalBackend(target=300)).generate(quoted_ctx, obs)
    assert all(a.args["text"] == "exact secret" for a in quoted_actions if a.kind in ("set_value", "type_text"))


# ---------------------------------------------------------------------------
# 4. Browser routing, fast tab/scroll scan, and inner-container scrolling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command,expected_kinds",
    [
        ("Go to YouTube", ["navigate"]),
        ("Go to Gmail", ["navigate"]),
        ("Go to YouTube and scroll down", ["navigate", "scroll"]),
        ("Switch to YouTube tab", ["switch_tab"]),
        ("Go to the Gmail tab", ["switch_tab"]),
        ("Open a new tab in browser", ["new_tab"]),
        ("Scroll down in Chrome", ["scroll"]),
    ],
)
def test_natural_browser_commands_route_and_parse_cleanly(command, expected_kinds):
    assert browser_task(command, active=False) is True
    steps = browser_steps(command)
    assert [s.kind for s in steps] == expected_kinds


def test_browser_scan_fast_path_skips_dom_snapshot_for_scroll_and_switch_tab():
    dom_walked = []

    class FakeFrame:
        url = "https://example.com"

        def evaluate_handle(self, script):
            dom_walked.append(True)
            raise AssertionError("DOM snapshot should NOT run for scroll/switch_tab/new_tab!")

    class FakePage:
        url = "https://example.com"
        frames = [FakeFrame()]

        def is_closed(self):
            return False

        def title(self):
            return "Example Tab"

    bp = object.__new__(BrowserPage)
    bp._snapshots, bp._snapshot_id, bp._scan_page, bp._scan_url, bp._tab_refs = [], "", None, "", {}
    bp._last_field = None
    bp.page = FakePage()
    bp.context = SimpleNamespace(pages=[bp.page])

    for step in (
        BrowserStep("scroll down", "scroll", value="down"),
        BrowserStep("switch to Example tab", "switch_tab", target="Example"),
        BrowserStep("new tab", "new_tab"),
        BrowserStep("back", "back"),
    ):
        state = bp.scan(step, threading.Event())
        assert state["actions"]
    assert dom_walked == []


@pytest.mark.browser
def test_browser_scroll_works_on_inner_spa_container_where_window_scrolly_stays_zero(tmp_path):
    bp = BrowserPage(tmp_path, headless=True)
    cancel = threading.Event()
    try:
        bp.start()
        bp.page.set_content(
            """<!doctype html>
            <html>
            <body style="margin:0; overflow:hidden; height:100vh;">
              <main id="scroller" style="height:100vh; overflow-y:auto;">
                <div style="height:3000px; background:linear-gradient(#eee, #333);">Tall SPA feed</div>
              </main>
            </body>
            </html>"""
        )
        # Measure scroll scan + perform speed & verify SPA container actually moved!
        t0 = time.perf_counter()
        step = BrowserStep("scroll down", "scroll", value="down")
        state = bp.scan(step, cancel)
        scan_ms = (time.perf_counter() - t0) * 1000
        result = bp.perform(state["actions"][0], step, cancel)
        assert result.verified is True
        assert scan_ms < 250
        assert bp.page.evaluate("() => window.scrollY") == 0
        assert bp.page.evaluate("() => document.getElementById('scroller').scrollTop") > 0
    finally:
        bp.close()


# ---------------------------------------------------------------------------
# 5. Windows 11 Settings UWP verification (ApplicationFrameHost.exe)
# ---------------------------------------------------------------------------


def test_settings_verification_accepts_windows_11_application_frame_host(monkeypatch):
    import os

    monkeypatch.setattr(os, "startfile", lambda uri: None)
    backend = object.__new__(WindowsBackend)
    backend.native = SimpleNamespace(
        target=0,
        windows=lambda: [
            {
                "hwnd": 777,
                "title": "Settings",
                "process": "applicationframehost.exe",
                "app_id": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
                "owner": 0,
                "cloaked": False,
                "on_current_desktop": True,
            }
        ],
    )
    res = backend.execute(Action("s0", "settings", {"page": "bluetooth"}, "Open bluetooth settings"), threading.Event())
    assert res.verified is True
    assert res.effect_verified is True
    assert backend.native.target == 777


# ---------------------------------------------------------------------------
# 6. Wave 3 Adversarial Review Regression Tests (all 8 findings)
# ---------------------------------------------------------------------------


def test_setting_value_does_not_falsely_complete_on_unverified_invoke_or_collide_with_non_settings():
    # Finding #2a/2b: Fire-and-forget invoke (effect_verified=False) waits for observe() confirmation.
    tp = TaskProgress.from_goal(GoalContext.from_text("Change the model to Opus 4.6"))
    tp.record(
        Action("a0", "invoke", {"control": {"name": "Model: Opus 4.6 / Sonnet", "runtime_id": [1]}}, "Invoke", 200),
        Result(True, "Accepted", operation="invoke", evidence_class="operation", effect_verified=False),
    )
    assert not tp.requirements[0].verified
    # Observing Sonnet still active does NOT verify Opus 4.6!
    tp.observe(Observation(200, "OpenCode", controls=[{"name": "Model: Sonnet", "type": "Button", "runtime_id": [1]}]))
    assert not tp.requirements[0].verified
    # Observing Opus 4.6 on the persistent Button DOES verify it!
    tp.observe(Observation(200, "OpenCode", controls=[{"name": "Model: Opus 4.6", "type": "Button", "runtime_id": [1]}]))
    assert tp.requirements[0].verified

    # Finding #2c: Non-setting nouns are NOT classified as setting_value; "Change volume to 50" -> volume!
    assert TaskProgress.from_goal(GoalContext.from_text("Switch window to Notepad")).requirements[0].kind != "setting_value"
    assert TaskProgress.from_goal(GoalContext.from_text("Switch tab to Settings")).requirements[0].kind != "setting_value"
    assert TaskProgress.from_goal(GoalContext.from_text("Change directory to C:\\Temp")).requirements[0].kind != "setting_value"
    assert TaskProgress.from_goal(GoalContext.from_text("Change volume to 50")).requirements[0].kind == "volume"
    assert TaskProgress.from_goal(GoalContext.from_text("Set the speaker volume to 50")).requirements[0].kind == "volume"


@pytest.mark.parametrize(
    "desktop_cmd",
    [
        "Open GitHub Desktop",
        "Open Reddit app",
        "Open Netflix app",
        "Open YouTube Music",
        "Open Amazon Music",
        "Open Google Drive",
        "Open Google Docs",
        "Open Bing Maps",
        "Open Twitter and close Notepad",
    ],
)
def test_known_web_sites_never_hijack_desktop_apps_or_mixed_desktop_tasks(desktop_cmd):
    # Finding #3a & #3c.
    assert browser_task(desktop_cmd, active=False) is False


def test_known_web_site_with_website_or_site_suffix_navigates_directly():
    # Finding #3b.
    assert browser_task("Open YouTube website", active=False) is True
    s1 = browser_steps("Open YouTube website")
    assert len(s1) == 1 and s1[0].kind == "navigate" and s1[0].value == "https://www.youtube.com"
    s2 = browser_steps("Go to Reddit site")
    assert len(s2) == 1 and s2[0].kind == "navigate" and s2[0].value == "https://www.reddit.com"


def test_unquoted_field_values_no_cross_fire_and_no_swallowed_clauses():
    # Finding #4.
    from flowpilot.goals import _unquoted_field_values

    assert _unquoted_field_values(GoalContext.from_text("Fill search with hello world")) == ("hello world",)
    assert _unquoted_field_values(GoalContext.from_text("Type hello in search box")) == ("hello",)
    assert _unquoted_field_values(GoalContext.from_text("Search for Bluetooth and click Pair")) == ("Bluetooth",)
    assert _unquoted_field_values(GoalContext.from_text("Search for cats then click first video")) == ("cats",)


def test_explorer_children_respects_source_range_and_ignores_stopword_folders(tmp_path):
    # Finding #5.
    from flowpilot.arguments import _current_shell_folder_children

    for name in ("open", "and", "the", "Projects"):
        (tmp_path / name).mkdir()
    obs = Observation(
        foreground=100,
        title=tmp_path.name,
        windows=[{"hwnd": 100, "title": tmp_path.name, "process": "explorer.exe", "shell_folder": True, "folder_path": str(tmp_path)}],
    )
    # Step 1 span is "Open Notepad" (0..12); neither stopword folders nor Step 2's "Projects" should leak!
    found_step1 = _current_shell_folder_children(obs, "Open Notepad and open Projects", source_range=(0, 12))
    assert found_step1 == []
    found_step2 = _current_shell_folder_children(obs, "Open Notepad and open Projects", source_range=(17, 30))
    assert [v.value for v in found_step2] == [str(tmp_path / "Projects")]


def test_goal_runner_marker_tracks_value_and_expanded_changes_while_ignoring_rect_jitter():
    # Finding #7.
    runner = GoalRunner(SimpleNamespace(), None)
    obs1 = Observation(10, "App", controls=[{"name": "Zoom", "type": "Edit", "value": "100%", "expanded": False, "rect": [0, 0, 50, 20]}])
    obs2 = Observation(10, "App", controls=[{"name": "Zoom", "type": "Edit", "value": "100%", "expanded": False, "rect": [0, 0, 50, 21]}])
    obs3 = Observation(10, "App", controls=[{"name": "Zoom", "type": "Edit", "value": "110%", "expanded": False, "rect": [0, 0, 50, 20]}])
    assert runner._marker(obs1) == runner._marker(obs2)
    assert runner._marker(obs1) != runner._marker(obs3)


# ---------------------------------------------------------------------------
# 7. Wave 4 Full End-to-End Pipeline Tests (observe_goal, Browser 2-Step, OpenCode Ranking)
# ---------------------------------------------------------------------------


def test_full_pipeline_explorer_subfolder_open_through_observe_goal_and_task_progress(tmp_path):
    # Full start-to-end chain: observe_goal() -> GoalCandidates -> open_path -> TaskProgress complete!
    from flowpilot.apps import AppCatalog, InstalledApp

    sub = tmp_path / "test 3"
    sub.mkdir()
    explorer_win = {
        "hwnd": 500,
        "title": tmp_path.name,
        "process": "explorer.exe",
        "shell_folder": True,
        "folder_path": str(tmp_path),
        "owner": 0,
        "cloaked": False,
    }
    backend = object.__new__(WindowsBackend)
    backend.apps = AppCatalog(lambda: [InstalledApp("np", "Notepad", "exe", "C:/Windows/notepad.exe", signature="s")])
    backend.native = SimpleNamespace(
        target=500,
        windows=lambda: [explorer_win],
        gui=SimpleNamespace(GetForegroundWindow=lambda: 500),
    )
    backend.observe = lambda query="": Observation(
        foreground=500,
        title=tmp_path.name,
        windows=[explorer_win],
        controls=[{"name": "test 3", "type": "ListItem", "runtime_id": [1, 1], "patterns": ["select"]}],
        uia_generation="g1",
        interaction_ready=True,
    )
    ctx = GoalContext.from_text("Open test 3")
    tp = TaskProgress.from_goal(ctx)
    backend.goal_progress = tp
    obs = backend.observe_goal(ctx)
    assert obs.foreground == 500

    # Non-existent folder when Explorer is focused still fails closed (no unrelated app inspected).
    ctx_missing = GoalContext.from_text("Open NonExistentAppXYZ")
    backend.goal_progress = TaskProgress.from_goal(ctx_missing)
    obs_missing = backend.observe_goal(ctx_missing)
    assert obs_missing.foreground == 0

    # Recording open_path for "Open test 3" rebinds open_app -> open_path and completes!
    tp.record(
        Action("a0", "open_path", {"path": str(sub)}, "Open test 3"),
        Result(True, "Opened", operation="open_path", evidence_class="code", effect_verified=True),
    )
    assert tp.requirements[0].kind == "open_path"
    assert tp.requirements[0].verified is True
    assert tp.completion_status() == "complete"


@pytest.mark.parametrize(
    "cmd,active,expected_kinds",
    [
        ("Open a new tab", True, ["new_tab"]),
        ("Go to new tab", True, ["new_tab"]),
        ("Open a new tab and go to YouTube", False, ["new_tab", "navigate"]),
        ("Open Chrome, go to YouTube, and scroll down", False, ["launch", "navigate", "scroll"]),
        ("Open YouTube in a new tab", False, ["new_tab", "navigate"]),
        ("Go to Gmail, switch to YouTube tab", False, ["navigate", "switch_tab"]),
    ],
)
def test_browser_new_tab_and_multistep_comma_chaining(cmd, active, expected_kinds):
    assert browser_task(cmd, active=active) is True
    steps = browser_steps(cmd)
    assert [s.kind for s in steps] == expected_kinds


@pytest.mark.browser
def test_real_playwright_two_step_new_tab_and_scroll_in_one_command(tmp_path):
    # Real headless Chrome executing 2-step & 3-step commands end-to-end!
    from flowpilot.browser_agent import JevBrowserRunner

    bp = BrowserPage(tmp_path, headless=True)
    cancel = threading.Event()
    try:
        bp.start()
        bp.page.set_content("<html><head><title>First Tab</title></head><body><p>Tab 1</p></body></html>")
        runner = JevBrowserRunner(bp, selector=None)
        # Step 1: Open a new tab -> verifies context now has 2 tabs!
        res = runner.run("Open a new tab", cancel)
        assert res["status"] == "complete"
        assert len(bp.context.pages) == 2

        # Step 2: Load a tall page on tab 2 and run 2-step scroll down then scroll up in ONE command!
        bp.page.set_content(
            """<html><body style="margin:0;overflow:hidden;height:100vh;">
            <div id="feed" style="height:100vh;overflow-y:auto;"><div style="height:3000px;">Feed</div></div>
            </body></html>"""
        )
        t0 = time.perf_counter()
        res2 = runner.run("scroll down and scroll up", cancel)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert res2["status"] == "complete"
        assert elapsed_ms < 2500
    finally:
        bp.close()


def test_opencode_52_control_dropdown_ranks_target_first_and_exposes_filter_value():
    controls = [
        {"name": f"Legacy Model {i}", "type": "MenuItem", "runtime_id": [100 + i], "patterns": ["invoke"]}
        for i in range(50)
    ]
    controls.append({"name": "Search models", "type": "Edit", "runtime_id": [900], "patterns": ["set_value"]})
    controls.append({"name": "GPT-5.4 · OpenAI", "type": "MenuItem", "runtime_id": [999], "patterns": ["invoke"]})
    obs = Observation(
        foreground=600,
        title="OpenCode",
        windows=[{"hwnd": 600, "title": "OpenCode", "process": "opencode.exe"}],
        controls=controls,
        uia_generation="g1",
    )
    ctx = GoalContext.from_text("Change the model to GPT 5.4")
    gc = GoalCandidates(FakeGoalBackend(target=600))
    gc.progress = TaskProgress.from_goal(ctx)
    actions = gc.generate(ctx, obs, [])
    invoke_ids = [a.args.get("runtime_id") for a in actions if a.kind == "invoke"]
    assert invoke_ids[0] == [999]  # Ranked #1, never truncated by controls[:40]!
    assert any(a.kind == "set_value" and a.args.get("text") == "GPT 5.4" for a in actions)


def test_passive_only_revealed_controls_after_expand_do_not_wipe_out_actionable_controls():
    obs = Observation(
        foreground=600,
        title="OpenCode",
        windows=[{"hwnd": 600, "title": "OpenCode", "process": "opencode.exe"}],
        controls=[
            {"name": "GPT-5.4", "type": "MenuItem", "runtime_id": [1], "patterns": ["invoke"]},
            {"name": "Dropdown header", "type": "Text", "runtime_id": [55], "patterns": []},
        ],
        uia_generation="g1",
    )
    hist = [{"verified": True, "kind": "expand", "_foreground_before": 600, "_control_ids_before": [[1]]}]
    gc = GoalCandidates(FakeGoalBackend(target=600))
    actions = gc.generate(GoalContext.from_text("Change the model to GPT 5.4"), obs, hist)
    assert any(a.kind == "invoke" and a.args.get("runtime_id") == [1] for a in actions)


def test_wave4_adversarial_fixes_redaction_ranking_and_new_tab_safety():
    from flowpilot.jev import redact_request

    # 1. _public_filter keeps public setting_value ("GPT 5.4") visible in goal while STILL redacting quoted payloads.
    controls = [
        {"name": f"Legacy Model {i}", "type": "MenuItem", "runtime_id": [100 + i], "patterns": ["invoke"]}
        for i in range(50)
    ]
    controls.append({"name": "Search models", "type": "Edit", "runtime_id": [900], "patterns": ["set_value"]})
    controls.append({"name": "GPT-5.4 · OpenAI", "type": "MenuItem", "runtime_id": [999], "patterns": ["invoke"]})
    obs = Observation(
        foreground=600,
        title="OpenCode",
        windows=[{"hwnd": 600, "title": "OpenCode", "process": "opencode.exe"}],
        controls=controls,
        uia_generation="g1",
    )
    ctx = GoalContext.from_text('Change the model to GPT 5.4 and type "my secret key"')
    gc = GoalCandidates(FakeGoalBackend(target=600))
    gc.progress = TaskProgress.from_goal(ctx)
    actions = gc.generate(ctx, obs, [])
    # "Search models" must be in top 3 controls (never truncated by controls[:20]).
    edit_actions = [a for a in actions if a.kind == "set_value" and a.args.get("runtime_id") == [900]]
    assert any(a.args.get("text") == "GPT 5.4" and a.args.get("_public_filter") is True for a in edit_actions)
    redacted = redact_request(
        {"goal": ctx.public_goal, "target": "GPT 5.4", "echo": "my secret key"},
        actions,
    )
    assert "GPT 5.4" in redacted["goal"]
    assert "GPT 5.4" == redacted["target"]
    assert "my secret key" not in redacted["echo"]

    # 2. Bare "Open a new tab in Notepad" or "Open a new tab" when browser inactive must NOT hijack desktop apps.
    assert browser_task("Open a new tab in Notepad", active=False) is False
    assert browser_task("Open a new tab", active=False) is False
    assert browser_task("Open a new tab", active=True) is True
    assert browser_task("Open a new tab and go to YouTube", active=False) is True

    # 3. Trailing punctuation, comma inside search query, and reload step.
    assert [s.kind for s in browser_steps("Open YouTube in a new tab.")] == ["new_tab", "navigate"]
    assert [s.kind for s in browser_steps("Refresh the page")] == ["reload"]
    search_steps = browser_steps("search the web for open source, back pain")
    assert len(search_steps) == 1 and search_steps[0].value == "open source, back pain"
    click_steps = browser_steps("click Documentation in a new tab")
    assert [s.kind for s in click_steps] == ["click"]


def test_non_final_open_path_is_not_persistent_across_multistep_tasks(tmp_path):
    child = tmp_path / "test 3"
    child.mkdir()
    ctx = GoalContext.from_text("Open test 3 and open Notepad")
    tp = TaskProgress.from_goal(ctx)
    action = Action("a0", "open_path", {"path": str(child)}, "Open test 3")
    tp.record(action, Result(True, "Opened", operation="open_path", effect_verified=True, evidence_class="code"))
    assert tp.requirements[0].verified is True
    assert tp.requirements[0].persistent is False
    # Observing Notepad later must NOT un-verify step 0!
    tp.observe(Observation(foreground=999, title="Notepad", windows=[]), reader=lambda item: False)
    assert tp.requirements[0].verified is True


@pytest.mark.parametrize(
    "cmd,expected_kinds",
    [
        ("go to kimi 3.1 pro benchmarks site", ["visit"]),
        ("I want to see kimi 3.1 pro benchmarks website", ["visit"]),
        ("google kimi 3.1 pro benchmarks", ["search"]),
        ("look up kimi 3.1 pro benchmarks", ["search"]),
        ("search youtube for lofi beats", ["navigate", "search"]),
        ("pull up github in a new tab", ["new_tab", "navigate"]),
        ("take me to chatgpt", ["navigate"]),
        ("go to previous page", ["back"]),
        ("go to next page", ["forward"]),
        ("scroll to bottom", ["scroll"]),
        ("scroll to top", ["scroll"]),
        ("close this tab", ["close_tab"]),
    ],
)
def test_natural_browser_commands_route_and_parse_without_dot_com(cmd, expected_kinds):
    active = cmd in ("go to previous page", "go to next page", "scroll to bottom", "scroll to top", "close this tab")
    assert browser_task(cmd, active=active) is True
    steps = browser_steps(cmd)
    assert [s.kind for s in steps] == expected_kinds
    if "site" in cmd or "website" in cmd:
        assert steps[0].web_lookup is True


def test_browser_fit_to_screen_launch_and_window_maximize():
    from flowpilot.browser import BrowserTools
    from flowpilot.parser import CommandParser

    parser = CommandParser()
    for phrase in ("fit browser to screen", "make browser full screen", "full screen chrome", "maximize browser"):
        assert browser_task(phrase, active=True) is False
        plan = parser.parse(phrase)
        assert plan.steps[0].kind == "maximize_window"

    # Visible managed browser launches maximized with no_viewport=True; headless keeps 1200x800.
    captured = {}

    class FakeContext:
        pages = [SimpleNamespace(url="about:blank")]

        def set_default_timeout(self, ms):
            pass

        def on(self, event, fn):
            pass

    class FakeChromium:
        def launch_persistent_context(self, path, **kwargs):
            captured.update(kwargs)
            return FakeContext()

    bt = BrowserTools(Path("."), headless=False, channel="chrome")
    fake_pw = SimpleNamespace(chromium=FakeChromium(), stop=lambda: None)
    import playwright.sync_api as pw_sync

    orig = pw_sync.sync_playwright
    try:
        pw_sync.sync_playwright = lambda: SimpleNamespace(start=lambda: fake_pw)
        bt.start()
        assert captured.get("no_viewport") is True
        assert "--start-maximized" in captured.get("args", [])
        assert "viewport" not in captured
    finally:
        pw_sync.sync_playwright = orig


def test_natural_brightness_sound_wifi_bluetooth_data_and_folder_copy(tmp_path):
    from flowpilot.files import FileTools, PathBoundary
    from flowpilot.models import Intent
    from flowpilot.parser import CommandParser

    parser = CommandParser()
    # Natural brightness without %
    assert parser.parse("reduce the brightness").steps[0] == Intent("brightness", {"delta": -15})
    assert parser.parse("lower brightness").steps[0] == Intent("brightness", {"delta": -15})
    assert parser.parse("dim the screen").steps[0] == Intent("brightness", {"delta": -15})
    assert parser.parse("make it dimmer").steps[0] == Intent("brightness", {"delta": -15})
    assert parser.parse("increase brightness").steps[0] == Intent("brightness", {"delta": 15})
    assert parser.parse("make the screen brighter").steps[0] == Intent("brightness", {"delta": 15})
    assert parser.parse("set brightness to 60").steps[0] == Intent("brightness", {"level": 60})

    # Natural sound without %
    assert parser.parse("reduce the sound").steps[0] == Intent("volume", {"delta": -10})
    assert parser.parse("lower the sound").steps[0] == Intent("volume", {"delta": -10})
    assert parser.parse("turn down the audio").steps[0] == Intent("volume", {"delta": -10})
    assert parser.parse("increase the sound").steps[0] == Intent("volume", {"delta": 10})
    assert parser.parse("sound up").steps[0] == Intent("volume", {"delta": 10})
    assert parser.parse("sound down").steps[0] == Intent("volume", {"delta": -10})
    assert parser.parse("set sound to 45").steps[0] == Intent("volume", {"level": 45})

    # Wi-Fi, Bluetooth, Mobile Data, Airplane Mode
    assert parser.parse("open wifi").steps[0] == Intent("settings", {"page": "wifi"})
    assert parser.parse("open bluetooth").steps[0] == Intent("settings", {"page": "bluetooth"})
    assert parser.parse("open mobile data").steps[0] == Intent("settings", {"page": "mobile data"})
    assert parser.parse("open airplane mode").steps[0] == Intent("settings", {"page": "airplane mode"})
    assert browser_task("turn off wifi", active=True) is False
    assert browser_task("turn on bluetooth", active=True) is False
    assert browser_task("turn off mobile data", active=True) is False
    assert browser_task("reduce the brightness", active=True) is False
    assert browser_task("reduce the sound", active=True) is False

    # TaskProgress verifies "turn off wifi" when Settings Wi-Fi toggle is set to False.
    tp = TaskProgress.from_goal(GoalContext.from_text("turn off wifi"))
    assert tp.requirements[0].kind == "setting_value"
    assert tp.requirements[0].expected == "off"
    tp.record(
        Action("u0", "set_toggle", {"control": {"name": "Wi-Fi"}, "state": False}, "Toggle Wi-Fi off"),
        Result(True, "Toggled", operation="set_toggle", effect_verified=True, evidence_class="code"),
    )
    assert tp.requirements[0].verified is True

    # Natural folder-to-folder copying (parser + real FileTools recursive copy + safety guards).
    parsed_copy = parser.parse("copy folder test 3 from Desktop to Documents")
    assert parsed_copy.steps[0] == Intent("copy", {"source": "Desktop/test 3", "destination": "Documents"})

    desktop = tmp_path / "Desktop"
    docs = tmp_path / "Documents"
    src_folder = desktop / "test 3"
    src_folder.mkdir(parents=True)
    (src_folder / "hello.txt").write_text("hi rohit", encoding="utf-8")
    docs.mkdir()
    boundary = PathBoundary([desktop, docs], aliases={"desktop": desktop, "documents": docs})
    ft = FileTools(boundary)
    copied_path = ft.copy("Desktop/test 3", "Documents")
    assert copied_path == (docs / "test 3").resolve()
    assert (docs / "test 3" / "hello.txt").read_text(encoding="utf-8") == "hi rohit"
    # Refuses overwrite if destination already exists
    with pytest.raises(FileExistsError):
        ft.copy("Desktop/test 3", "Documents")


@pytest.mark.browser
def test_real_playwright_natural_browser_reload_scroll_and_close_tab(tmp_path):
    from flowpilot.browser_agent import JevBrowserRunner

    bp = BrowserPage(tmp_path, headless=True)
    cancel = threading.Event()
    try:
        bp.start()
        bp.page.set_content(
            '<html><head><title>Page 1</title></head><body><div style="height:3000px;">Tall</div></body></html>'
        )
        runner = JevBrowserRunner(bp, selector=None)
        assert runner.run("scroll to bottom and scroll to top", cancel)["status"] == "complete"
        assert runner.run("open a new tab", cancel)["status"] == "complete"
        assert len(bp.context.pages) == 2
        assert runner.run("close this tab", cancel)["status"] == "complete"
        assert len([p for p in bp.context.pages if not p.is_closed()]) == 1
    finally:
        bp.close()



