import threading
import time

import httpx
import pytest

from flowpilot.execution_control import ExecutionControl
from flowpilot.models import AutomationError, Cancelled


def transport(handler):
    from flowpilot.inference_transport import InferenceTransport

    return InferenceTransport(httpx.Client(transport=httpx.MockTransport(handler)))


def in_thread(call):
    result = []

    def run():
        try:
            result.append(call())
        except Exception as error:
            result.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def test_voice_capture_is_acknowledged_during_nonmutating_inference_and_result_waits():
    entered, release = threading.Event(), threading.Event()
    control = ExecutionControl()

    def handle(request):
        entered.set()
        assert release.wait(2)
        return httpx.Response(200, json={"usage": {"input_tokens": 12, "output_tokens": 3}})

    lane = transport(handle)
    thread, result = in_thread(lambda: lane.post("https://test.invalid", cancel=control))
    try:
        assert entered.wait(1)
        control.request_capture()
        assert control.capture_ready.wait(1)
        release.set()
        assert not result  # Capture owns focus until explicitly released.
        control.release_capture()
        thread.join(1)
        assert len(result) == 1 and isinstance(result[0], httpx.Response)
        assert lane.attempts[0]["usage"] == {"input_tokens": 12, "output_tokens": 3}
    finally:
        release.set()
        control.release_capture()
        thread.join(2)
        lane.close()


def test_cancel_returns_promptly_and_late_usage_is_retained_without_an_authorized_result():
    entered, release, accounted = (threading.Event() for _ in range(3))
    cancel = threading.Event()

    def handle(request):
        entered.set()
        assert release.wait(2)
        return httpx.Response(200, json={"usage": {"input_tokens": 20, "output_tokens": 5}})

    lane = transport(handle)
    thread, result = in_thread(lambda: lane.post("https://test.invalid", cancel=cancel,
                                               on_response=lambda response: accounted.set()))
    try:
        assert entered.wait(1)
        started = time.monotonic()
        cancel.set()
        thread.join(.5)
        assert time.monotonic() - started < .5
        assert len(result) == 1 and isinstance(result[0], Cancelled)
        with pytest.raises(AutomationError, match="pending|flight|busy"):
            lane.post("https://test.invalid", cancel=threading.Event())
        release.set()
        assert accounted.wait(1)
        assert lane.attempts[0]["usage"] == {"input_tokens": 20, "output_tokens": 5}
        assert lane.attempts[0]["abandoned"] is True
    finally:
        release.set()
        thread.join(2)
        lane.close()


def test_absolute_deadline_rejects_late_results_and_limits_http_timeouts():
    release, entered = threading.Event(), threading.Event()
    extensions = []

    def handle(request):
        extensions.append(request.extensions)
        entered.set()
        assert release.wait(2)
        return httpx.Response(200)

    lane = transport(handle)
    thread, result = in_thread(lambda: lane.post("https://test.invalid", cancel=threading.Event(),
                                               deadline_ns=time.monotonic_ns() + 60_000_000))
    try:
        assert entered.wait(1)
        thread.join(.5)
        assert len(result) == 1 and isinstance(result[0], AutomationError)
        assert "deadline" in str(result[0]).lower()
        assert all(0 < value <= .06 for value in extensions[0]["timeout"].values())
    finally:
        release.set()
        thread.join(2)
        lane.close()


def test_transport_keeps_private_request_content_out_of_usage_records():
    lane = transport(lambda request: httpx.Response(200, json={"usage": {"input_tokens": True, "output_tokens": 3}}))
    try:
        lane.post("https://test.invalid", cancel=threading.Event(), json={"secret": "private-test-content"})
        assert lane.attempts[0]["usage"] is None
        assert "private-test-content" not in str(lane.attempts)
    finally:
        lane.close()


@pytest.mark.parametrize("service", ["choice", "planner", "vision"])
def test_all_model_services_allow_capture_while_http_is_in_flight(service):
    from test_jev_vision import answer
    from test_visual_targets import frame

    from flowpilot.goals import GoalContext
    from flowpilot.jev import JevSelector
    from flowpilot.jev_vision import JevVision
    from flowpilot.models import Observation
    from flowpilot.planning import TokenHarborPlanner
    from flowpilot.visual_targets import ExportScope

    entered, release = threading.Event(), threading.Event()
    control = ExecutionControl()
    body = {"choice": {"model": "jev-test", "answers": {"action": {
                "type": "choice", "choice": "a", "confidence": .99, "probabilities": {"a": 1}}}},
            "planner": {"choices": [{"message": {"content": '{"status":"action","remaining":["wait"],"operation":{"kind":"wait","target":"current","args":{"seconds":0}}}'}}]},
            "vision": answer()}[service]

    def handle(request):
        entered.set()
        assert release.wait(2)
        return httpx.Response(200, json=body)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    if service == "choice":
        model = JevSelector("test", client=client)
        def call():
            return model.request_choice({}, {"a": "Action"}, control)
    elif service == "planner":
        model = TokenHarborPlanner("test", client=client)
        def call():
            return model.plan(GoalContext.from_text("wait"), Observation(), (), [], control)
    else:
        model = JevVision("test", client=client, enabled=True, export_scope=ExportScope.synthetic())
        def call():
            return model.locate(frame(), "button", control)
    thread, result = in_thread(call)
    try:
        assert entered.wait(1)
        control.request_capture()
        assert control.capture_ready.wait(.5)
        release.set()
        assert not result
        control.release_capture()
        thread.join(1)
        assert result and not isinstance(result[0], Exception)
    finally:
        release.set()
        control.release_capture()
        thread.join(2)
        model.close()
        client.close()
