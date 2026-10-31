import threading

import httpx
import pytest

from flowpilot.jev import JevSelector, SelectionError


@pytest.mark.parametrize("payload", [
    {"error": {"code": "max_tokens_exceeded", "message": "private echoed request"}},
    {"error": "max_tokens_exceeded"},
])
def test_context_rejection_has_safe_reason_and_request_measurements(payload):
    events = []
    selector = JevSelector("private-key", trace=events.append, client=httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(400, json=payload))))
    try:
        with pytest.raises(SelectionError) as caught:
            selector.request_choice({"model": "test", "state": {}}, {"a": "Action"}, threading.Event())
        assert caught.value.reason == "context_limit"
        assert "max_tokens_exceeded" in str(caught.value)
        assert "private" not in str(caught.value)
        request = next(e for e in events if e["status"] == "jev_request")
        assert request["request_bytes"] > 0 and request["option_count"] == 1
        rejection = next(e for e in events if e["status"] == "jev_rejected")
        assert rejection["provider_code"] == "max_tokens_exceeded"
        assert "private" not in str(rejection)
    finally:
        selector.close()


def test_unknown_error_payload_is_not_echoed_to_user_or_trace():
    events = []
    selector = JevSelector("test", trace=events.append, client=httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(
            400, json={"error": {"code": "private-user-content", "message": "private-body"}}))))
    try:
        with pytest.raises(SelectionError) as caught:
            selector.request_choice({}, {"a": "Action"}, threading.Event())
        assert caught.value.reason == "provider_rejected"
        assert "private" not in str(caught.value)
        assert "private" not in str(events)
    finally:
        selector.close()
