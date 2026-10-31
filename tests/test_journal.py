import importlib
import json
from pathlib import Path

import pytest

from flowpilot.models import Action, AutomationError, Intent, Plan


def module():
    assert importlib.util.find_spec("flowpilot.journal"), "Durable task journal is missing"
    return importlib.import_module("flowpilot.journal")


def plan():
    return Plan('Send "private literal" and browse https://private.example/token', (
        Intent("send_message", {"text": "private literal", "path": r"D:\Secret\notes.txt"}),
        Intent("browse", {"url": "https://private.example/token"}),
    ))


def action(kind="send_message", retry_safe=False):
    return Action("g0", kind, {"text": "private literal", "path": r"D:\Secret\notes.txt"},
                  "sensitive description", retry_safe=retry_safe)


def journal(tmp_path):
    return module().TaskJournal(tmp_path / "runtime" / "tasks")


def test_journal_keeps_only_hashes_and_nonpayload_receipts(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    store.prepared(task, 0, action())
    store.dispatched(task, 0)
    store.failed(task, 0, ValueError("private literal https://private.example/token"))
    state = store.load(task)
    raw = (store.root / f"{task}.json").read_text(encoding="utf-8")
    assert state["steps"]["0"]["status"] == "uncertain"
    assert state["steps"]["0"]["error_type"] == "ValueError"
    for private in ("private literal", "private.example", "Secret", "sensitive description", "g0"):
        assert private not in raw
    assert len(state["plan_sha256"]) == len(state["command_sha256"]) == 64
    assert len(state["steps"]["0"]["action_sha256"]) == 64


@pytest.mark.parametrize("kind", ["send_message", "open_app"])
def test_interrupted_send_or_slow_launch_recovers_uncertain_and_never_replays(tmp_path, kind):
    store = journal(tmp_path)
    task = store.begin(plan())
    store.prepared(task, 0, action(kind))
    store.dispatched(task, 0)
    recovered = module().TaskJournal(store.root)
    assert recovered.load(task)["steps"]["0"]["status"] == "uncertain"
    with pytest.raises(AutomationError, match="uncertain|dispatch|replay"):
        recovered.resume(task, plan(), lambda index, step: True)
    with pytest.raises(AutomationError, match="uncertain|dispatch|replay"):
        recovered.prepared(task, 0, action(kind))


def test_resume_rechecks_each_verified_step_before_returning_next_index(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    store.prepared(task, 0, action())
    store.dispatched(task, 0)
    store.verified(task, 0)
    checks = []
    assert store.resume(task, plan(), lambda index, step: checks.append((index, step["status"])) or True) == 1
    assert checks == [(0, "verified")]
    with pytest.raises(AutomationError, match="recheck|verified|postcondition"):
        store.resume(task, plan(), lambda index, step: False)


def test_changed_plan_is_refused_before_backend_recheck(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    changed = Plan("different command", plan().steps)
    checks = []
    with pytest.raises(AutomationError, match="plan|changed"):
        store.resume(task, changed, lambda *args: checks.append(True))
    assert checks == []


def test_failed_before_dispatch_can_resume_but_dispatched_unsafe_failure_cannot(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    store.prepared(task, 0, action())
    store.failed(task, 0, RuntimeError("private error"), uncertain=False)
    assert store.resume(task, plan(), lambda *args: False) == 0
    store.prepared(task, 0, action())
    store.dispatched(task, 0)
    store.failed(task, 0, RuntimeError("failed send"), uncertain=False)
    with pytest.raises(AutomationError, match="retry|dispatch|replay"):
        store.resume(task, plan(), lambda *args: True)


def test_dispatched_retry_safe_failure_requires_fresh_backend_target_recheck(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    store.prepared(task, 0, action("open_app", retry_safe=True))
    store.dispatched(task, 0)
    store.failed(task, 0, RuntimeError("known failure"), uncertain=False)
    with pytest.raises(AutomationError, match="recheck|retry|safe"):
        store.resume(task, plan(), lambda *args: False)
    checked = []
    assert store.resume(task, plan(), lambda index, step: checked.append((index, step["retry_safe"])) or True) == 0
    assert checked == [(0, True)]
    store.prepared(task, 0, action("open_app", retry_safe=True))
    store.dispatched(task, 0)


def test_complete_requires_every_step_verified_and_completed_resume_rechecks_all(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    with pytest.raises(AutomationError, match="verified|complete"):
        store.complete(task)
    for index, intent in enumerate(plan().steps):
        store.prepared(task, index, action(intent.kind))
        store.dispatched(task, index)
        store.verified(task, index)
    store.complete(task)
    seen = []
    assert store.resume(task, plan(), lambda index, step: seen.append(index) or True) == 2
    assert seen == [0, 1]
    assert store.load(task)["status"] == "complete"


@pytest.mark.parametrize("task_id", ["../outside", r"..\outside", "/absolute", "not-a-uuid", "", "1234.json"])
def test_task_id_traversal_and_nonuuid_are_refused(tmp_path, task_id):
    with pytest.raises(AutomationError, match="task|UUID|identity"):
        journal(tmp_path).load(task_id)


def test_corrupt_or_unknown_payload_journal_file_is_refused_without_echo(tmp_path):
    store = journal(tmp_path)
    task = store.begin(plan())
    target = store.root / f"{task}.json"
    target.write_text('{"private":"raw sensitive payload"}', encoding="utf-8")
    with pytest.raises(AutomationError) as error:
        store.load(task)
    assert "raw sensitive payload" not in str(error.value)
    target.write_text("broken json private literal", encoding="utf-8")
    with pytest.raises(AutomationError, match="corrupt|invalid|read"):
        store.load(task)


def test_atomic_replacement_keeps_old_valid_receipt_when_replace_fails(tmp_path, monkeypatch):
    library = module()
    store = journal(tmp_path)
    task = store.begin(plan())
    target = store.root / f"{task}.json"
    before = target.read_bytes()
    replace_calls = []

    def fail_replace(source, destination):
        replace_calls.append((Path(source), Path(destination)))
        assert Path(source).parent == store.root
        assert json.loads(Path(source).read_text(encoding="utf-8"))["steps"]["0"]["status"] == "prepared"
        raise OSError("simulated interrupted atomic commit")

    monkeypatch.setattr(library.os, "replace", fail_replace)
    with pytest.raises(AutomationError, match="write|persist|save"):
        store.prepared(task, 0, action())
    assert target.read_bytes() == before
    assert replace_calls[0][1] == target
    assert list(store.root.glob("*.tmp")) == []
