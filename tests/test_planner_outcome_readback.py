"""Readback must prove a requirement on one prebound, independent control."""

import json
from copy import deepcopy
from dataclasses import asdict

import pytest

from flowpilot.goals import GoalContext
from flowpilot.models import Action, AutomationError, Observation, Result
from flowpilot.planner_outcomes import OutcomeSpec, ReadbackAnchor
from flowpilot.task_state import TaskProgress


def view(name="Select mode, current: Standard", *, window=42, pid=7, generation="worker-1"):
    return Observation(window, "Workbench", windows=[{"hwnd": window, "pid": pid, "title": "Workbench"}],
                       controls=[{"name": name, "type": "Button", "runtime_id": [1, 5],
                                  "patterns": ["expand", "collapse"]},
                                 {"name": "Advanced mode", "type": "MenuItem", "runtime_id": [1, 8],
                                  "patterns": ["invoke"]}], uia_generation=generation)


def state():
    return TaskProgress.from_goal(GoalContext.from_text("In Workbench select Advanced mode"))


def bound(before=None, *, property="name", expected="Advanced mode", comparison="contains"):
    before = before or view()
    spec = OutcomeSpec(kind="control_property", expected=expected,
                       anchor=ReadbackAnchor.capture(before, [1, 5]), property=property, comparison=comparison)
    progress = state()
    progress.bind_outcome("r0", spec, before)
    return progress, before, spec


def invoke_option(progress, before, spec):
    progress.record(Action("option", "invoke", {
        "control": dict(before.controls[1]), "_pid": 7,
        "_expected_outcome": asdict(spec), "_requirement_id": "r0",
    }, "Choose option", 42), Result(True, "Accepted", operation="invoke", evidence_class="operation",
                                   effect_verified=False), before)


def test_invokable_option_requires_changed_persistent_label_before_completing_original_selection():
    progress, before, spec = bound()
    invoke_option(progress, before, spec)
    assert progress.completion_status() == "unverified"
    after = view("Select mode, current: Advanced mode")
    after.controls.pop()  # The option itself has disappeared after the picker closed.
    progress.observe(after)
    assert progress.completion_status() == "complete"
    assert progress.goal == "In Workbench select Advanced mode"
    assert progress.proof().evidence_classes == ("code",)


def test_visible_or_selected_option_does_not_replace_the_bound_persistent_label():
    progress, before, spec = bound()
    invoke_option(progress, before, spec)
    after = view()
    after.controls[1]["selected"] = True
    progress.observe(after)
    assert progress.completion_status() == "unverified"


@pytest.mark.parametrize("change", ["missing", "duplicate", "type", "window", "pid", "generation", "missing_pid"])
def test_stale_missing_or_ambiguous_readback_anchor_cannot_complete_selection(change):
    progress, _, _ = bound()
    after = view("Select mode, current: Advanced mode")
    if change == "missing":
        after.controls.pop(0)
    elif change == "duplicate":
        after.controls.append(deepcopy(after.controls[0]))
    elif change == "type":
        after.controls[0]["type"] = "MenuItem"
    elif change == "window":
        after.foreground = after.windows[0]["hwnd"] = 99
    elif change == "pid":
        after.windows[0]["pid"] = 8
    elif change == "generation":
        after.uia_generation = "replacement-worker"
    else:
        after.windows[0].pop("pid")
    progress.observe(after)
    assert progress.completion_status() == "unverified"


def test_mutating_the_preaction_snapshot_is_not_a_fresh_observation():
    progress, before, _ = bound()
    before.controls[0]["name"] = "Select mode, current: Advanced mode"
    progress.observe(before)
    assert progress.completion_status() == "unverified"


def test_option_control_cannot_be_its_own_persistent_label_evidence():
    before = view()
    before.controls[1]["type"] = "Button"
    spec = OutcomeSpec(kind="control_property", expected="Advanced mode",
                       anchor=ReadbackAnchor.capture(before, [1, 8]), property="name", comparison="contains")
    progress = state()
    with pytest.raises(AutomationError, match="independent|anchor|option"):
        invoke_option(progress, before, spec)
    assert progress.completion_status() == "unverified"


@pytest.mark.parametrize("property,expected", [("selected", True), ("current_page", True), ("checked", 1)])
def test_explicit_state_property_can_prove_a_generic_control_effect(property, expected):
    before = view()
    before.controls[0][property] = False if type(expected) is bool else 0
    progress, _, _ = bound(before, property=property, expected=expected, comparison="equals")
    after = view()
    after.controls[0][property] = expected
    progress.observe(after)
    assert progress.completion_status() == "complete"
    after = view()
    after.controls[0][property] = False if type(expected) is bool else 0
    progress.observe(after)
    assert progress.completion_status() == "unverified"


def test_contains_uses_literal_complete_tokens_so_a_different_option_does_not_match():
    progress, _, _ = bound(expected="Version 4.6")
    progress.observe(view("Select version, current: Version 4.60"))
    assert progress.completion_status() == "unverified"
    progress.observe(view("Select version, current: Version 4.6 (Stable)"))
    assert progress.completion_status() == "complete"


@pytest.mark.parametrize("change", ["unknown_property", "predicate", "regex", "zero_pid", "bool_rid", "missing_window"])
def test_malicious_or_unbound_expected_outcomes_are_rejected_before_they_can_supply_proof(change):
    before = view()
    anchor = asdict(ReadbackAnchor.capture(before, [1, 5]))
    spec = {"kind": "control_property", "expected": "Advanced mode", "anchor": anchor,
            "property": "name", "comparison": "contains"}
    if change == "unknown_property":
        spec["property"] = "body"
    elif change == "predicate":
        spec["predicate"] = "__import__('os').system('malicious')"
    elif change == "regex":
        spec["comparison"] = "regex"
    elif change == "zero_pid":
        anchor["pid"] = 0
    elif change == "bool_rid":
        anchor["runtime_id"] = [True]
    else:
        anchor["hwnd"] = 99
    with pytest.raises(AutomationError):
        state().bind_outcome("r0", OutcomeSpec.from_mapping(spec), before)


def test_local_folder_outcome_uses_existence_readback_not_mkdir_acceptance(tmp_path):
    folder = tmp_path / "owned"
    progress = TaskProgress.from_goal(GoalContext.from_text(f'Create folder "{folder}"'))
    before = view()
    progress.bind_outcome("r0", OutcomeSpec(kind="folder_exists", expected=str(folder)), before)
    progress.record(Action("make", "mkdir", {"path": str(folder)}, "Create folder"),
                    Result(True, "Accepted", operation="mkdir", evidence_class="operation", effect_verified=False), before)
    progress.observe(view())
    assert progress.completion_status() == "unverified"
    folder.mkdir()
    progress.observe(view())
    assert progress.completion_status() == "complete"


def test_outcome_public_progress_and_proof_do_not_contain_field_bodies_or_anchor_metadata():
    before = view()
    before.controls[0].update(value="private field body", body="private document")
    progress, _, spec = bound(before)
    invoke_option(progress, before, spec)
    progress.observe(view("Select mode, current: Advanced mode"))
    public = json.dumps(progress.public_state())
    assert len(public.encode("utf-8")) <= 2400
    assert "private" not in public and "runtime_id" not in public and "worker-1" not in public
    assert "private" not in str(asdict(spec)) and "private" not in str(asdict(progress.proof()))


def test_verified_control_outcome_cannot_be_reinterpreted_while_retaining_old_completion():
    progress, _, _ = bound()
    after = view("Select mode, current: Advanced mode")
    progress.observe(after)
    assert progress.completion_status() == "complete"
    changed = OutcomeSpec(kind="control_property", expected="Another mode",
                          anchor=ReadbackAnchor.capture(after, [1, 5]), property="name", comparison="contains")
    with pytest.raises(AutomationError, match="verified|reinterpret"):
        progress.bind_outcome("r0", changed, after)
    assert progress.completion_status() == "complete"


def test_changing_an_unverified_control_outcome_to_a_local_reader_replaces_the_old_reader(tmp_path):
    progress, _, _ = bound()
    folder = tmp_path / "prepared"
    progress.bind_outcome("r0", OutcomeSpec(kind="folder_exists", expected=str(folder)))
    folder.mkdir()
    progress.observe(view())
    assert progress.completion_status() == "complete"


def test_prebound_local_window_outcome_retains_receipt_target_for_its_registered_reader():
    progress = TaskProgress.from_goal(GoalContext.from_text("Close Workbench"))
    before = view()
    progress.bind_outcome("r0", OutcomeSpec(kind="close_window", expected="Workbench"), before)
    progress.record(Action("close", "close_window", {"target": "Workbench", "_pid": 7}, "Close", 42),
                    Result(True, "Accepted", operation="close_window", evidence_class="operation",
                           effect_verified=False), before)
    assert progress.completion_status() == "unverified"
    progress.observe(Observation(), lambda item: item.binding.get("hwnd") == 42
                     and item.binding.get("args", {}).get("_pid") == 7)
    assert progress.completion_status() == "complete"


def test_prebound_name_outcome_without_serialized_metadata_still_rejects_the_clicked_option_anchor():
    before = view()
    before.controls[1]["type"] = "Button"
    spec = OutcomeSpec(kind="control_property", expected="Advanced mode",
                       anchor=ReadbackAnchor.capture(before, [1, 8]), property="name", comparison="contains")
    progress = state()
    progress.bind_outcome("r0", spec, before)
    with pytest.raises(AutomationError, match="independent|anchor|option"):
        progress.record(Action("option", "invoke", {"control": dict(before.controls[1]), "_pid": 7},
                               "Choose option", 42), Result(True, "Accepted", operation="invoke",
                                                            evidence_class="operation", effect_verified=False), before)


def test_direct_requirement_override_cannot_reuse_old_anchor_to_prove_a_nonexistent_folder(tmp_path):
    progress, before, spec = bound()
    invoke_option(progress, before, spec)
    folder = tmp_path / "not-created"
    progress.override_requirement("r0", kind="folder_exists", expected=str(folder))
    progress.observe(view("Select mode, current: Advanced mode"))
    assert not folder.exists()
    assert progress.completion_status() == "unverified"
    with pytest.raises(AutomationError, match="unverified|requirements"):
        progress.proof()
    folder.mkdir()
    progress.observe(view())
    assert progress.completion_status() == "complete"


def test_direct_override_removes_old_typed_status_so_a_new_explicit_operation_can_be_verified():
    progress, _, _ = bound()
    progress.override_requirement("r0", kind="invoke", expected="Apply")
    progress.record(Action("apply", "invoke", {"control": {"name": "Apply"}}, "Apply", 42),
                    Result(True, "Invoked", operation="invoke", evidence_class="operation", effect_verified=False))
    assert progress.completion_status() == "complete"


def test_direct_override_discards_obsolete_action_target_but_keeps_original_scope():
    progress, before, spec = bound()
    invoke_option(progress, before, spec)
    progress.override_requirement("r0", kind="close_window", expected="Other window")
    progress.observe(Observation(), lambda item: item.binding.get("hwnd") == 42)
    assert progress.completion_status() == "unverified"
    assert progress.requirements[0].binding["requested_app"] == "Workbench"
    assert "args" not in progress.requirements[0].binding
    progress.record(Action("close", "close_window", {"target": "Other window", "_pid": 9}, "Close", 99),
                    Result(True, "Accepted", operation="close_window", evidence_class="operation", effect_verified=False))
    progress.observe(Observation(), lambda item: item.binding.get("hwnd") == 99)
    assert progress.completion_status() == "complete"


def test_direct_override_cannot_change_a_verified_requirement_or_remove_its_valid_proof(tmp_path):
    progress, _, _ = bound()
    after = view("Select mode, current: Advanced mode")
    progress.observe(after)
    with pytest.raises(AutomationError, match="verified|reinterpret"):
        progress.override_requirement("r0", kind="folder_exists", expected=str(tmp_path / "absent"))
    assert progress.completion_status() == "complete"
    progress.observe(view("Select mode, current: Standard"))
    assert progress.completion_status() == "unverified"
