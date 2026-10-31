import pytest

from flowpilot.commands import prepare_command
from flowpilot.models import AutomationError

TASK = "01a12b83-de4d-7d01-8707-577054b61cef"


def test_legacy_resume_syntax_cannot_replay_predefined_step_sequences():
    with pytest.raises(AutomationError, match="resume|Resume"):
        prepare_command(f"Resume {TASK}: Wait 0 seconds and create folder D:/Local/owned")


@pytest.mark.parametrize("command", ["Resume ../outside: Wait 0 seconds", "Resume unknown", f"Resume {TASK}: Please solve my arbitrary goal"])
def test_malformed_or_flexible_resume_is_refused_before_any_model_request(command):
    with pytest.raises(AutomationError, match="resume|Resume"):
        prepare_command(command)
