import pytest

from flowpilot.parser import CommandParser, ParseError


@pytest.mark.parametrize(
    "command,kind,args",
    [
        ("Open Chrome", "open_app", {"app": "chrome"}),
        ("Close Paint", "close_window", {"target": "paint"}),
        ("Create a folder in Downloads", "mkdir", {"path": "Downloads/New folder"}),
        ("Create a folder called Research in Downloads", "mkdir", {"path": "Downloads/Research"}),
        ("Set volume to 35 percent", "volume", {"level": 35}),
        ("Open display settings", "settings", {"page": "display"}),
        ("Switch to Notepad", "focus_window", {"target": "notepad"}),
        ("Click Save", "click", {"label": "Save"}),
        ("Press control shift s", "keys", {"keys": ["ctrl", "shift", "s"]}),
        ("Move mouse to 200 300", "mouse_move", {"x": 200, "y": 300}),
        ("Scroll down 4", "scroll", {"amount": -4}),
        ("Go to https://example.com", "browse", {"url": "https://example.com"}),
    ],
)
def test_commands(command, kind, args):
    plan = CommandParser().parse(command)
    assert plan.steps[0].kind == kind
    assert dict(plan.steps[0].args) == args


def test_notepad_sequence():
    p = CommandParser().parse("Open Notepad, write Hello World, save it to Documents, and close Notepad.")
    assert [s.kind for s in p.steps] == ["open_app", "type_text", "save_document", "close_window"]
    assert p.steps[1].args["text"] == "Hello World"
    assert p.steps[2].args["path"] == "Documents/Untitled.txt"


def test_literals_are_not_split():
    p = CommandParser().parse('Open Notepad and write "Hello, world and open Chrome"')
    assert len(p.steps) == 2
    assert p.steps[1].args["text"] == "Hello, world and open Chrome"


def test_project_request_remains_a_goal_instead_of_a_fixed_editor_macro():
    from flowpilot.commands import prepare_command
    from flowpilot.goals import GoalContext

    text = "Open VS Code and load my project"
    with pytest.raises(ParseError, match="load my project"):
        CommandParser().parse(text)
    goal = prepare_command(text)
    assert isinstance(goal, GoalContext) and goal.command == text


@pytest.mark.parametrize(
    "text",
    [
        "format C drive",
        "run powershell evil",
        "set volume to 200",
        "Open Notepad and set volume to 200",
        'write "unclosed',
    ],
)
def test_rejects_entire_unsupported_plan(text):
    with pytest.raises(ParseError):
        CommandParser().parse(text)
