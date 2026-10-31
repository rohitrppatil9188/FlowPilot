import pytest

from flowpilot.models import AutomationError
from flowpilot.parser import CommandParser
from flowpilot.wispr import WisprBridge


@pytest.mark.parametrize(
    "text,name",
    [
        ("Open Telegram", "telegram"),
        ("Launch Adobe Photoshop", "adobe photoshop"),
        ("Start the Discord app", "discord"),
    ],
)
def test_installed_app_commands_are_not_limited_to_a_fixed_list(text, name):
    assert dict(CommandParser().parse(text).steps[0].args) == {"app": name}


def test_sequence_launch_synonyms_and_inspection():
    plan = CommandParser().parse("Open Calculator and launch Paint and list windows")
    assert [i.kind for i in plan.steps] == ["open_app", "open_app", "list_windows"]
    assert CommandParser().parse("Click on the Save button").steps[0].args["label"] == "Save"


def test_restore_is_a_separate_ordered_step_in_a_window_sequence():
    plan = CommandParser().parse(
        "Open Obsidian, maximize Obsidian, minimize Obsidian, restore Obsidian, and switch to Obsidian"
    )
    assert [i.kind for i in plan.steps] == [
        "open_app",
        "maximize_window",
        "minimize_window",
        "restore_window",
        "focus_window",
    ]
    assert all(i.args["target"] == "obsidian" for i in plan.steps[1:])


def test_wispr_shortcut_only_sends_valid_keyboard_combinations():
    assert WisprBridge.keys("ctrl+win+space") == ["ctrl", "winleft", "space"]
    with pytest.raises(AutomationError):
        WisprBridge.keys("powershell+evil")
