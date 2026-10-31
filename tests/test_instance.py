import os
import uuid

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows mutex")
def test_second_launch_reuses_the_same_assistant_instance(tmp_path):
    from flowpilot.instance import DesktopInstance

    name = "FlowPilotTest-" + uuid.uuid4().hex
    first = DesktopInstance(name, tmp_path / "instance.json", planner_provider="codex")
    second = DesktopInstance(name, tmp_path / "instance.json", planner_provider="antigravity")
    try:
        assert first.primary
        assert not second.primary
        assert second.planner_mismatch("codex") == ""
        assert second.planner_mismatch(None) == ""
        assert "already running with the codex planner" in second.planner_mismatch("antigravity")
    finally:
        first.close()
        second.close()
    with DesktopInstance(name) as restarted:
        assert restarted.primary
