import importlib
import threading
from types import SimpleNamespace

import pytest

from flowpilot.models import Action, AutomationError, Cancelled, Result


def module():
    return importlib.import_module("flowpilot.browser_agent")


@pytest.mark.parametrize("command", [
    "Open Chrome and go to example.com and click Documentation",
    "browser: open an unfamiliar website", "Search the web for astronomy", "go to https://example.com",
])
def test_browser_tasks_route_without_any_desktop_planner(command):
    assert module().browser_task(command)


@pytest.mark.parametrize("command", ["Open File Manager", "Open Cline and go to Remote", "close VS Code"])
def test_desktop_tasks_keep_the_desktop_route(command):
    assert not module().browser_task(command)


def test_switching_to_desktop_releases_prior_browser_followup_scope():
    runner = module().JevBrowserRunner(None, None)
    runner.active = True
    assert not runner.accepts("Open Owned unfamiliar app")
    assert not runner.active
    assert not runner.accepts("go to Automation task")
    assert runner.accepts("browser: click Documentation")


def test_mixed_desktop_task_is_not_stolen_just_because_a_later_step_has_a_url():
    assert not module().browser_task("Open VS Code and go to https://example.com")


def test_browser_word_inside_literal_text_does_not_steal_an_editor_task():
    assert not module().browser_task('Open VS Code and type "Chrome browser"')
    assert module().browser_task("example.com")


def test_browser_choice_keeps_quoted_text_private_even_during_a_later_submit():
    import json

    import httpx

    from flowpilot.jev import JevSelector

    requests = []

    def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        options = body["questions"]["action"]["criteria"]
        return httpx.Response(200, json={"model": "jev-1.14.0", "answers": {"action": {"type": "choice",
            "choice": "b0", "confidence": 1, "probabilities": {key: int(key == "b0") for key in options}}}})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        selector = JevSelector("owned-key", client=client)
        action = Action("b0", "browser_submit", {"label": "Search"}, "Submit Search")
        chosen = selector.select_browser('browser: fill Search with "private phrase" then press Enter',
            module().BrowserStep("press Enter", "submit"), {"title": "Owned"}, [action], [], threading.Event())
    assert chosen is action and "private phrase" not in json.dumps(requests)


def test_literal_punctuation_and_spaces_are_not_rewritten():
    step, = module().browser_steps('browser: fill Notes with "  Hello, world!  "')
    assert step.value == "  Hello, world!  "


def test_clicking_a_filename_is_not_reinterpreted_as_url_navigation():
    step, = module().browser_steps("browser: click report.pdf")
    assert step.kind == "click" and step.target == "report.pdf"


def test_additional_unhandled_text_after_a_url_is_not_silently_dropped():
    with pytest.raises(AutomationError):
        module().browser_steps("Open Chrome and go to example.com and summarize the article")


def test_website_lookup_does_not_count_search_result_title_as_visited_site():
    page, selector = Page(), Selector()
    page.page.url = "about:blank"

    def navigate(url, cancel):
        page.page.url = "https://owned.test/search?q=Alpha"
        page.current = "Alpha"
        return Result(True, "Search loaded")

    page.navigate = navigate
    result = module().JevBrowserRunner(page, selector).run("browser: go to Alpha", threading.Event())
    assert result["status"] == "complete" and len(page.executed) == 1


def test_ordered_steps_preserve_quoted_conjunctions_and_spoken_field_arguments():
    steps = module().browser_steps('Open Chrome and go to example.com then fill Search with "bread and butter" and click Submit')
    assert [s.kind for s in steps] == ["launch", "navigate", "fill", "click"]
    assert steps[1].value == "https://example.com"
    assert steps[2].target == "Search" and steps[2].value == "bread and butter"
    assert steps[3].target == "Submit"
    assert module().browser_steps("type headphones into the search field")[0].value == "headphones"


def test_browser_only_interprets_unknown_labels_without_site_recipes():
    step, = module().browser_steps("browser: go to the Orbital workbench")
    assert step.kind == "visit" and step.target == "Orbital workbench"


class Page:
    def __init__(self):
        self.started, self.executed, self.visited = False, [], []
        self.current = "Start"
        self.page = SimpleNamespace(is_closed=lambda: False)

    def start(self):
        self.started = True

    def navigate(self, url, cancel):
        self.visited.append(url)
        return Result(True, "URL verified")

    def scan(self, step, cancel):
        return {"title": self.current, "url": "https://owned.test/", "headings": [self.current],
                "controls": [], "actions": [Action("a0", "browser_click", {"label": step.target}, step.target)]}

    def satisfied(self, step, state):
        return step.kind == "visit" and step.target == self.current

    def perform(self, action, step, cancel):
        self.executed.append(action)
        self.current = step.target
        return Result(True, "Requested target verified")

    def target_matches(self, action, step):
        return action.args["label"] == step.target


class Selector:
    def __init__(self, selected=None):
        self.selected, self.calls = selected, []

    def select_browser(self, goal, step, state, actions, history, cancel):
        self.calls.append((goal, step, state, actions))
        return self.selected or actions[0]


def test_one_prompt_completes_every_ordered_step_without_planner_or_extra_done_call():
    page, selector, events = Page(), Selector(), []
    runner = module().JevBrowserRunner(page, selector, emit=events.append)
    result = runner.run("Open Chrome and go to https://owned.test then go to Alpha and go to Beta", threading.Event())
    assert result["status"] == "complete" and len(result["completed"]) == 4
    assert page.started and page.visited == ["https://owned.test"] and len(page.executed) == 2
    assert len(selector.calls) == 2 and page.current == "Beta"


def test_model_done_cannot_skip_original_browser_steps():
    page = Page()
    runner = module().JevBrowserRunner(page, Selector(Action("done", "goal_done", {}, "Done")))
    with pytest.raises(AutomationError, match="completion|unfinished|listed"):
        runner.run("browser: go to Alpha and go to Beta", threading.Event())
    assert not page.executed


def test_uncertain_browser_action_is_never_replayed_and_later_steps_stay_pending():
    page = Page()
    page.perform = lambda *args: (page.executed.append(args[0]) or Result(False, "No effect proof"))
    runner = module().JevBrowserRunner(page, Selector())
    with pytest.raises(AutomationError, match="unverified|uncertain|proof"):
        runner.run("browser: click Alpha and click Beta", threading.Event())
    assert len(page.executed) == 1


def test_cancelled_browser_task_does_not_launch_or_select():
    page, selector, cancel = Page(), Selector(), threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        module().JevBrowserRunner(page, selector).run("Open Chrome and go to example.com", cancel)
    assert not page.started and not selector.calls
