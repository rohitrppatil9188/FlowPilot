from test_goal_candidates import BindingBackend, app, observation

from flowpilot.goals import GoalCandidates, GoalContext


def test_goal_generation_does_not_invent_keyboard_shortcut_steps():
    source = GoalCandidates(BindingBackend())
    actions = source.generate(GoalContext.from_text("Arrange this unfamiliar app's panels"), observation())
    assert not any(a.kind == "keys" for a in actions)


def test_exact_argument_domains_restore_capability_coverage_without_fixed_recipes():
    backend = BindingBackend()
    source = GoalCandidates(backend)
    context = GoalContext.from_text('Create folder "D:/Local/new" and set volume 37 and open display settings')
    actions = source.generate(context, observation())
    assert any(a.kind == "mkdir" and a.args["path"] == "D:/Local/new" for a in actions)
    assert any(a.kind == "volume" and a.args["level"] == 37 for a in actions)
    assert any(a.kind == "settings" and a.args["page"] == "display" for a in actions)
    assert any(a.kind == "delete" for a in actions)  # Options are not an executable task sequence.


def test_unfamiliar_app_controls_remain_discoverable_without_a_recipe():
    backend = BindingBackend(app("Zephyr Bench", "zephyr"))
    state = observation()
    state.controls = [{"name": "Experiment board", "type": "Button", "runtime_id": [44], "rect": [0, 0, 20, 20]}]
    actions = GoalCandidates(backend).generate(GoalContext.from_text("Use Zephyr Bench to inspect the experiment board"), state)
    assert any(a.kind == "open_app" and a.args["_app_id"] == "zephyr" for a in actions)
    assert any(a.kind == "click" and a.args["runtime_id"] == [44] for a in actions)
