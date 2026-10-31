import importlib


def gate():
    module = importlib.import_module("flowpilot.wispr")
    assert hasattr(module, "DictationGate"), "Finished dictation delivery gate is missing"
    return module.DictationGate()


def delivery(item, **changes):
    values = dict(field=10, owner=20, before="", text="Open the owned app", current="Open the owned app",
                  focused=True, eligible=True, sources={20: 100.0}, now=2.0)
    values.update(changes)
    return item.accept(**values)


def test_only_armed_final_delivery_submits_once():
    item = gate()
    assert not delivery(item)
    item.arm(10, {20: 100.0}, "", now=1.0)
    assert delivery(item)
    assert not delivery(item)


def test_mic_finish_keeps_original_arm_and_draft_baseline():
    item = gate()
    item.arm(10, {20: 100.0}, "draft ", now=1.0)
    item.arm(10, {20: 100.0}, "changed", now=2.0)
    assert delivery(item, before="draft ", text="draft Open app", current="draft Open app")


def test_changed_identity_draft_focus_field_or_expiry_preserves_text():
    for change in ({"owner": 30}, {"sources": {20: 200.0}}, {"before": "typed a different command"},
                   {"current": "new draft"}, {"field": 11}, {"focused": False}, {"eligible": False},
                   {"now": 122.0}, {"text": "", "current": ""}):
        item = gate()
        item.arm(10, {20: 100.0}, "", now=1.0)
        assert not delivery(item, **change)
        assert not delivery(item), "Rejected paste must consume the old delivery permission"


def test_cancel_and_unknown_provider_never_submit():
    item = gate()
    item.arm(10, {20: 100.0}, "", now=1.0)
    item.disarm()
    assert not delivery(item)
    item.arm(10, {}, "", now=1.0)
    assert not delivery(item)
