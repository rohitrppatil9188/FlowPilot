import pytest

from flowpilot.commands import direct_prefix, prepare_command, resolve_command
from flowpilot.goals import GoalContext
from flowpilot.models import AutomationError, Plan


def test_multi_step_input_keeps_whole_goal_without_predefined_steps():
    goal = prepare_command("Open Paint and maximize Paint")
    assert isinstance(goal, GoalContext)
    assert goal.command == "Open Paint and maximize Paint"


def test_natural_goal_does_not_require_an_exact_verb_phrase():
    plan = prepare_command("Could you bring up MiniMax Code for me?")
    assert isinstance(plan, GoalContext)
    assert plan.command == "Could you bring up MiniMax Code for me?"


def test_goal_keeps_quoted_document_text_local():
    goal = prepare_command('Please put "my private text" in the visible text field')
    assert "my private text" not in goal.public_goal
    assert goal.payloads == ("my private text",)


@pytest.mark.parametrize("command", ["", 'Please enter "unclosed text', "x" * 4001])
def test_invalid_goal_input_cannot_reach_the_execution_queue(command):
    with pytest.raises(AutomationError):
        prepare_command(command)


def test_bare_installed_app_name_uses_single_action_plan(tmp_path):
    from flowpilot.apps import AppCatalog, InstalledApp

    executable = tmp_path / "editor.exe"
    executable.write_bytes(b"fixture")
    catalog = AppCatalog(lambda: [InstalledApp("editor", "My Study Editor", "exe", str(executable))])
    context = prepare_command("My Study Editor")
    assert isinstance(context, GoalContext)
    plan = resolve_command(context, catalog)
    assert isinstance(plan, Plan)
    assert plan.command == "My Study Editor"
    assert plan.steps[0].args["app"] == "My Study Editor"


def test_app_resolution_does_not_turn_quoted_payload_into_launch(tmp_path):
    from flowpilot.apps import AppCatalog

    context = prepare_command('Please put "My Study Editor" in the visible text field')
    assert resolve_command(context, AppCatalog(lambda: [])) is context


@pytest.mark.parametrize("command", ["please close the Notepad app", "Can you close Notepad for me?"])
def test_polite_close_remains_a_goal_for_current_state_planning(command):
    plan = prepare_command(command)
    assert isinstance(plan, GoalContext)
    assert plan.command == command


def test_polite_prefix_never_changes_literal_text():
    plan = prepare_command('Please write "please open Calculator for me"')
    assert plan.payloads == ("please open Calculator for me",)


def test_project_request_cannot_expand_into_a_vscode_recipe():
    goal = prepare_command("Open VS Code and load my project")
    assert isinstance(goal, GoalContext)
    assert goal.command == "Open VS Code and load my project"


@pytest.fixture
def study_catalog(tmp_path):
    from flowpilot.apps import AppCatalog, InstalledApp

    executable = tmp_path / "editor.exe"
    executable.write_bytes(b"fixture")
    return AppCatalog(lambda: [InstalledApp("editor", "My Study Editor", "exe", str(executable))])


def test_exact_open_app_command_runs_without_a_planner_round_trip(study_catalog):
    plan = resolve_command(prepare_command("Open My Study Editor"), study_catalog)
    assert isinstance(plan, Plan)
    assert plan.steps[0].kind == "open_app"
    assert plan.steps[0].args["app"].casefold() == "my study editor"


def test_go_to_drive_command_uses_exact_local_open_path():
    from flowpilot.apps import AppCatalog

    plan = resolve_command(prepare_command("Go to D drive"), AppCatalog(lambda: []))
    assert isinstance(plan, Plan)
    assert plan.steps[0].kind == "open_path"
    assert plan.steps[0].args["path"] == "D:/"


@pytest.mark.parametrize("command,kind", [
    ("Close My Study Editor", "close_window"),
    ("Quit My Study Editor", "quit_app"),
    ("Minimize My Study Editor", "minimize_window"),
    ("Focus My Study Editor", "focus_window"),
])
def test_window_management_commands_run_without_a_planner_round_trip(study_catalog, command, kind):
    plan = resolve_command(prepare_command(command), study_catalog)
    assert isinstance(plan, Plan)
    assert plan.steps[0].kind == kind


def test_unknown_close_target_stays_with_the_planner(tmp_path):
    from flowpilot.apps import AppCatalog

    context = prepare_command("Close Unheard Study Editor")
    assert resolve_command(context, AppCatalog(lambda: [])) is context


def test_mixed_command_runs_only_its_exact_leading_steps_locally(study_catalog):
    prefix = direct_prefix(prepare_command("Open My Study Editor and type hello world"), study_catalog)
    assert isinstance(prefix, Plan)
    assert [step.kind for step in prefix.steps] == ["open_app"]


def test_semantic_change_tail_still_yields_its_exact_open_prefix(study_catalog):
    prefix = direct_prefix(
        prepare_command("Open My Study Editor and change the theme to dark mode"), study_catalog)
    assert isinstance(prefix, Plan)
    assert [step.kind for step in prefix.steps] == ["open_app"]


def test_fully_direct_command_has_no_separate_prefix(study_catalog):
    assert direct_prefix(prepare_command("Open My Study Editor and go to D drive"), study_catalog) is None


def test_semantic_first_step_has_no_prefix(study_catalog):
    context = prepare_command("Change the theme to dark in My Study Editor")
    assert direct_prefix(context, study_catalog) is None


def test_folder_discovery_command_runs_without_the_planner():
    from flowpilot.apps import AppCatalog

    plan = resolve_command(prepare_command("Open the test 6 folder in D drive"), AppCatalog(lambda: []))
    assert isinstance(plan, Plan)
    assert plan.steps[0].kind == "find_local"
    assert plan.steps[0].args["root"] == "D:/"


def test_exact_open_and_drive_steps_combine_into_one_local_plan(study_catalog):
    plan = resolve_command(prepare_command("Open My Study Editor and go to D drive"), study_catalog)
    assert isinstance(plan, Plan)
    assert [step.kind for step in plan.steps] == ["open_app", "open_path"]


def test_unresolved_spoken_app_name_stays_with_the_planner(tmp_path):
    from flowpilot.apps import AppCatalog

    context = prepare_command("Open Unheard Study Editor")
    assert resolve_command(context, AppCatalog(lambda: [])) is context


def test_semantic_model_change_task_stays_with_the_planner(study_catalog):
    context = prepare_command(
        "Go to Antigravity and change the model from Gemini 3.8 Flash high to Opus 4.6")
    assert resolve_command(context, study_catalog) is context


def test_ambiguous_app_name_is_never_guessed_locally(tmp_path):
    from flowpilot.apps import AppCatalog, InstalledApp

    first, second = tmp_path / "one.exe", tmp_path / "two.exe"
    first.write_bytes(b"fixture")
    second.write_bytes(b"fixture")
    entries = [InstalledApp("a", "Study Editor", "exe", str(first)),
               InstalledApp("b", "Study Editor", "exe", str(second))]
    context = prepare_command("Open Study Editor")
    assert resolve_command(context, AppCatalog(lambda: entries)) is context
