from pathlib import Path

import pytest

from flowpilot.goals import GoalContext
from flowpilot.models import Action, AutomationError, Observation, Result


def progress(goal):
    from flowpilot.task_state import TaskProgress

    return TaskProgress.from_goal(GoalContext.from_text(goal))


def heading(name):
    return Observation(10, "Owned app", landmarks=[{"name": name, "role": "heading"}])


def test_source_spans_preserve_each_requirement_and_quoted_conjunctions():
    state = progress('Go to Board then type "first and second"')
    assert len(state.requirements) == 2
    assert [state.goal[r.start:r.end] for r in state.requirements] == [r.text for r in state.requirements]
    assert '"first and second"' in state.requirements[1].text


def test_existing_current_heading_can_prove_an_already_satisfied_navigation_goal():
    state = progress("Go to the Planning board")
    state.observe(heading("Planning board"))
    assert state.completion_status() == "complete"
    assert state.proof().verified == 1


def test_plural_navigation_category_matches_its_singular_page_heading():
    state = progress("Go to Schedules then go to Sessions")
    state.observe(heading("Schedule"))
    assert state.requirements[0].verified and state.remaining == ("r1",)
    state.observe(Observation(10, "App", controls=[{"name": "Sessions", "type": "Button"}]))
    assert state.completion_status() == "partial"


def test_registered_reader_can_prove_an_already_open_app_without_a_redundant_action():
    state = progress("Open Workbench then go to Board")
    state.observe(heading("Board"), lambda item: item.kind == "open_app")
    assert state.completion_status() == "complete"


def test_selection_progress_keeps_order_and_status_without_quoted_content():
    state = progress('Go to Schedule then type "private-content"')
    state.observe(heading("Schedule"))
    public = state.public_state()
    assert public["remaining"] == ["r1"]
    assert [r["verified"] for r in public["requirements"]] == [True, False]
    assert 'private-content' not in str(public)
    assert '[quoted text 1]' in public["requirements"][1]["source"]


def test_selection_progress_keeps_every_requirement_under_a_bounded_budget():
    import json
    state = progress(" then ".join("Go to " + str(i) + " " + "x" * 160 for i in range(20)))
    public = state.public_state()
    assert len(public["requirements"]) == 20 and len(public["remaining"]) == 20
    assert len(json.dumps(public)) <= 2400


def test_unrelated_heading_cannot_prove_a_business_or_creation_goal():
    state = progress("Create a useful project and save its output")
    state.observe(heading("Project"))
    assert state.completion_status() == "unverified"
    with pytest.raises(AutomationError, match="requirements|unverified"):
        state.proof()


def test_ordered_navigation_needs_the_first_milestone_before_the_second():
    state = progress("Go to Board then go to Home")
    state.observe(heading("Home"))
    assert state.completion_status() == "unverified"
    state.observe(heading("Board"))
    assert state.completion_status() == "partial"
    state.observe(heading("Home"))
    assert state.completion_status() == "complete"


def test_persistent_folder_requirement_is_rechecked_after_another_action(tmp_path):
    target = tmp_path / "owned folder"
    state = progress(f'Create folder "{target}" then go to Home')
    target.mkdir()
    state.observe(heading("Board"))
    assert state.completion_status() == "partial"
    target.rmdir()
    state.observe(heading("Home"))
    assert state.completion_status() != "complete"


def test_selection_receipt_does_not_prove_activation():
    state = progress("Activate Experiment")
    state.record(Action("a", "select", {"control": {"name": "Experiment"}}, "Select", 10),
                 Result(True, "Selected", operation="select", effect_verified=True,
                        evidence={"name": "Experiment", "selected": True}))
    assert state.completion_status() != "complete"


def test_model_judgment_does_not_replace_a_registered_exact_reader(tmp_path):
    path = tmp_path / "result.txt"
    state = progress(f'Save "{path}"')
    state.record(Action("a", "invoke", {"control": {"name": "Save"}}, "Save", 10),
                 Result(True, "Looks saved", operation="invoke", evidence_class="model", effect_verified=True))
    state.observe(heading("Saved"))
    assert state.completion_status() == "unverified" and not path.exists()


def test_planner_remaining_is_retained_as_a_proposal_without_completing_a_goal():
    state = progress("Go to Board then save the output")
    state.retain_remaining(["Save the output"])
    state.observe(heading("Board"))
    assert state.proposed_remaining == ("Save the output",)
    assert state.remaining and state.completion_status() != "complete"


def test_real_journal_accepts_zero_dispatch_only_with_a_matching_goal_proof(tmp_path):
    from flowpilot.journal import TaskJournal

    context = GoalContext.from_text("Go to Board")
    state = progress(context.command)
    state.observe(heading("Board"))
    store = TaskJournal(tmp_path / "journal")
    task = store.begin(context)
    store.complete(task, outcome=state.proof())
    assert store.load(task)["status"] == "complete"
    stored = Path(store.root / (task + ".json")).read_text()
    assert "Go to Board" not in stored and "Board" not in stored


def test_journal_refuses_a_different_goals_proof(tmp_path):
    from flowpilot.journal import TaskJournal

    state = progress("Go to Board")
    state.observe(heading("Board"))
    store = TaskJournal(tmp_path)
    task = store.begin(GoalContext.from_text("Go to Home"))
    with pytest.raises(AutomationError, match="goal|proof|identity"):
        store.complete(task, outcome=state.proof())
def test_field_predicate_keeps_opaque_curly_literal_and_ignores_in_inside_it():
    from flowpilot.goals import GoalContext
    from flowpilot.task_state import TaskProgress, digest

    literal = 'a message in "quotation marks" and nothing else'
    progress = TaskProgress.from_goal(GoalContext.from_text('Type “' + literal + '”'))
    requirement = progress.requirements[0]
    assert requirement.kind == "field_value" and requirement.expected == digest(literal)
    assert "requested_label" not in requirement.binding


def test_app_scoped_navigation_and_opening_ui_surfaces_are_not_app_launches():
    state = progress("In Workbench go to Sessions then open the model picker")
    assert [(r.kind, r.expected) for r in state.requirements] == [
        ("visit", "Sessions"), ("visit", "model picker")]
    assert state.requirements[0].binding["requested_app"] == "Workbench"


def test_new_file_edit_save_can_be_verified_from_exact_new_output_without_save_macro(tmp_path):
    from flowpilot.task_state import digest

    output = tmp_path / "workflow.txt"
    state = progress(f'Create a new file then type "exact body" then save as "{output}"')
    assert state.requirements[0].kind == "new_file"
    edit = Action("edit", "set_value", {"control": {"name": "Document", "runtime_id": [7]}}, "Edit", 10)
    state.record(edit, Result(True, "Exact value read back", operation="set_value", effect_verified=True,
                             evidence={"value_sha256": digest("exact body")}))
    assert state.completion_status() != "complete"
    state.record(Action("save", "invoke", {"control": {"name": "Save"}}, "Invoke", 10),
                 Result(True, "Accepted", operation="invoke", evidence_class="operation", effect_verified=False))
    output.write_bytes(b"exact body")
    state.observe(Observation(10, "Saved"))
    assert state.completion_status() == "complete"
    output.write_bytes(b"changed body")
    state.observe(Observation(10, "Saved"))
    assert state.completion_status() != "complete"


@pytest.mark.parametrize("preexisting,contents,typed", [
    (True, "exact body", True), (False, "wrong body", True), (False, "exact body", False),
])
def test_new_output_does_not_accept_old_files_wrong_content_or_missing_edit_receipt(tmp_path, preexisting, contents, typed):
    from flowpilot.task_state import digest

    output = tmp_path / "workflow.txt"
    if preexisting:
        output.write_text("old body", encoding="utf-8")
    state = progress(f'Create a new file then type "exact body" then save as "{output}"')
    assert state.requirements[0].kind == "new_file"
    if typed:
        state.record(Action("edit", "set_value", {"control": {"name": "Document"}}, "Edit", 10),
                     Result(True, "Exact", operation="set_value", effect_verified=True,
                            evidence={"value_sha256": digest("exact body")}))
    output.write_text(contents, encoding="utf-8")
    state.observe(Observation(10, "Saved"))
    assert state.completion_status() != "complete"


def test_standalone_new_file_requires_a_registered_document_reader():
    state = progress("Create a new file")
    assert state.requirements[0].kind == "new_file"
    state.observe(heading("Untitled"))
    assert state.completion_status() != "complete"
