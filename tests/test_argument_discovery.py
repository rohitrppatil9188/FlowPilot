from types import SimpleNamespace

from test_goal_candidates import BindingBackend, observation

from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.models import Observation


def test_exact_values_cover_generic_actuators_without_parsing_a_command_recipe():
    backend = BindingBackend()
    context = GoalContext.from_text('The inputs are "D:/Local/a.txt", "D:/Local/b.txt", and 37. Use them as needed.')
    actions = GoalCandidates(backend).generate(context, Observation())
    assert any(action.kind == "volume" and action.args["level"] == 37 for action in actions)
    assert {tuple(action.args[key] for key in ("source", "destination")) for action in actions
            if action.kind == "copy"} == {("D:/Local/a.txt", "D:/Local/b.txt"), ("D:/Local/b.txt", "D:/Local/a.txt")}
    for action in actions:
        if action.kind in ("copy", "move", "rename", "mkdir"):
            spans = action.args["_argument_sources"]
            for key, span in spans.items():
                assert context.command[slice(*span)] == action.args[key]


def test_literals_remain_opaque_to_numeric_and_shortcut_discovery():
    context = GoalContext.from_text('Write “a title with Ctrl+Shift+P and volume 81” in this field')
    actions = GoalCandidates(BindingBackend()).generate(context, observation())
    assert not any(action.kind in ("volume", "keys") for action in actions)
    assert any(action.args.get("text") == context.payloads[0] for action in actions)


def test_keyboard_options_come_from_exact_user_chords_or_current_accelerators():
    state = observation()
    state.controls[0]["accelerator"] = "Ctrl+Shift+F9"
    actions = GoalCandidates(BindingBackend()).generate(GoalContext.from_text("Try Ctrl+Alt+P in this app"), state)
    assert {tuple(action.args["keys"]) for action in actions if action.kind == "keys"} == {
        ("ctrl", "shift", "f9"), ("ctrl", "alt", "p")}
    assert not any(action.args.get("keys") == ["ctrl", "s"] for action in actions)


def test_path_literals_can_fill_new_generic_file_dialog_fields():
    state = observation()
    state.controls = [{"name": "Destination", "type": "Edit", "runtime_id": [771], "rect": [1, 1, 100, 20]}]
    context = GoalContext.from_text('Use "D:/Local/new-output.txt" in the Destination field')
    actions = GoalCandidates(BindingBackend()).generate(context, state)
    assert any(action.kind == "type_text" and action.args.get("text") == context.payloads[0]
               and action.args["_editor"]["runtime_id"] == [771] for action in actions)


def test_invalid_or_out_of_scope_argument_does_not_hide_current_controls():
    class Scoped(BindingBackend):
        def candidates(self, intent, state):
            if intent.kind in ("mkdir", "open_path", "delete", "wait_file"):
                raise PermissionError("Path outside configured roots")
            return super().candidates(intent, state)

    source = GoalCandidates(Scoped())
    actions = source.generate(GoalContext.from_text('Use "Z:/outside/file" and Apply'), observation())
    assert any(action.kind == "click" and action.args["name"] == "Apply" for action in actions)
    assert source.errors


def test_managed_browser_does_not_bind_background_native_controls():
    calls = []
    backend = BindingBackend()
    backend.browser = SimpleNamespace(begin_candidates=lambda: calls.append("begin"))
    state = observation()
    state.browser = {"mode": "managed", "controls": [{"role": "button", "name": "Continue"}]}
    actions = GoalCandidates(backend).generate(GoalContext.from_text("Continue"), state)
    assert calls == ["begin"]
    assert any(action.kind == "browser_click" and action.args["label"] == "Continue" for action in actions)
    assert not any(action.kind in ("click", "type_text", "keys", "scroll") for action in actions)
