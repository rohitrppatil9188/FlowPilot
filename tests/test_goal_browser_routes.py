from types import SimpleNamespace

from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.models import Action, Observation


def test_managed_goal_offers_current_dom_actions_and_keeps_bindings_in_one_generation():
    calls = []

    def candidates(intent, observation):
        calls.append(intent)
        if intent.kind in ("browser_fill", "browser_click"):
            return [Action("node", intent.kind, {**intent.args, "element": len(calls), "mode": "managed", "page_id": "current"}, "Bound DOM action")]
        return []

    backend = SimpleNamespace(candidate_inputs_read_only=True, candidates=candidates,
                              browser=SimpleNamespace(begin_candidates=lambda: calls.append("begin")))
    observation = Observation(browser={"mode": "managed", "page_id": "current", "controls": [
        {"role": "textbox", "name": "Search"}, {"role": "tab", "name": "Research", "selected": False},
        {"role": "button", "name": "Disabled", "enabled": False},
    ]})
    actions = GoalCandidates(backend).generate(GoalContext.from_text('Put "supplied phrase" in Search, then choose Research'), observation)
    assert len([call for call in calls if call == "begin"]) == 1
    assert {action.kind for action in actions} == {"browser_fill", "browser_click"}
    assert all(action.args["_append_bindings"] for action in actions)
    assert any(action.args.get("text") == "supplied phrase" for action in actions)
    assert not any(action.args.get("label") == "Disabled" for action in actions)


def test_literal_can_target_search_or_a_current_field_without_a_phrase_recipe():
    from test_goal_candidates import BindingBackend, observation

    actions = GoalCandidates(BindingBackend()).generate(GoalContext.from_text('Search for "invoice"'), observation())
    assert any(action.kind == "web_search" and action.args["query"] == "invoice" for action in actions)
    assert any(action.kind == "type_text" and action.args["text"] == "invoice" for action in actions)
    from flowpilot.policy import confirmation_reason

    assert all(confirmation_reason(action) for action in actions if action.kind == "web_search")
