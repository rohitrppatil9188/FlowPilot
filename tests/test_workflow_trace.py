import json
import threading

import httpx
import pytest

from flowpilot.jev import JevSelector, SelectionError
from flowpilot.models import Action, Observation


def test_trace_explains_stopped_selection_without_recording_credentials_or_literal_text():
    events = []

    def respond(request):
        body = json.loads(request.content)
        options = body['questions']['action']['criteria']
        return httpx.Response(200, json={
            'model': 'test-model',
            'answers': {'action': {'type': 'choice', 'choice': 'stop', 'confidence': 0.9,
                'probabilities': {key: 1.0 if key == 'stop' else 0.0 for key in options}}},
        })

    selector = JevSelector('credential-needle', trace=events.append,
                           client=httpx.Client(transport=httpx.MockTransport(respond)))
    action = Action('write', 'type_text', {'text': 'private-literal', '_goal_payloads': ('private-literal',)},
                    'Enter private-literal', target_hwnd=4)
    with pytest.raises(SelectionError, match='abstained') as caught:
        selector.select_goal('Enter [quoted text 1]', Observation(4, 'private-literal'),
                             [action], [], threading.Event())
    assert caught.value.reason == 'no_match'
    request = next(e for e in events if e['status'] == 'jev_request')
    decision = next(e for e in events if e['status'] == 'jev_decision')
    assert set(request['request']['questions']['action']['criteria']) == {'write', 'done', 'stop'}
    assert decision['choice'] == 'stop' and decision['confidence'] == 0.9
    assert decision['probabilities']['stop'] == 1.0
    assert 'credential-needle' not in json.dumps(events)
    assert 'private-literal' not in json.dumps(events)


def test_trace_write_failure_does_not_change_action_selection():
    def broken(event):
        raise OSError('disk unavailable')

    def respond(request):
        return httpx.Response(200, json={'answers': {'action': {
            'type': 'choice', 'choice': 'wait', 'confidence': 1.0,
            'probabilities': {'wait': 1.0, 'stop': 0.0},
        }}})

    action = Action('wait', 'wait', {'seconds': 0}, 'Wait zero seconds')
    selector = JevSelector('test-key', trace=broken,
                           client=httpx.Client(transport=httpx.MockTransport(respond)))
    assert selector.select('wait', Observation(), [action], threading.Event()) is action


def test_opt_in_trace_correlates_stages_and_bounds_disk_usage(tmp_path):
    from flowpilot.diagnostics import WorkflowTrace
    trace = WorkflowTrace(tmp_path / 'trace.jsonl', maximum_bytes=1000)
    trace.record({'status': 'task_started', 'task_id': 'test-task'})
    trace.record({'status': 'observing', 'step': 2})
    trace.record({'status': 'jev_decision', 'choice': 'g4', 'confidence': 0.9})
    records = [json.loads(line) for line in trace.path.read_text().splitlines()]
    assert records[-1]['task_id'] == 'test-task' and records[-1]['step'] == 2
    assert records[-1]['monotonic_ns'] >= records[0]['monotonic_ns']
    for _ in range(50):
        trace.record({'status': 'timing', 'phase': 'selection', 'duration_ms': 2.1})
    assert trace.path.stat().st_size <= 1000
    assert trace.path.with_suffix('.previous.jsonl').stat().st_size <= 1000
