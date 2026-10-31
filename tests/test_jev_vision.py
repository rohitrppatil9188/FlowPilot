import copy
import json
import threading
import time
from email import policy
from email.parser import BytesParser

import httpx
import pytest
from test_visual_targets import frame

from flowpilot.models import AutomationError, Cancelled


def answer():
    return {"model": "jev-1.14.0", "answers": {
        "present": {"type": "noul", "noul": .99},
        "count": {"type": "choice", "choice": "one", "confidence": .98,
                  "probabilities": {"none": .01, "one": .98, "several": .01}},
        "target": {"type": "box", "box": {"left": .2, "top": .25, "right": .6, "bottom": .75},
                   "confidence": .95}}, "usage": {"input_tokens": 321, "output_tokens": 41}}


def vision(response=None, *, handler=None, **options):
    from flowpilot.jev_vision import JevVision
    from flowpilot.visual_targets import ExportScope

    return JevVision("configured-test-key", enabled=True, export_scope=ExportScope.synthetic(),
        client=httpx.Client(transport=httpx.MockTransport(handler or (lambda req: httpx.Response(200,
            content=json.dumps(response or answer()).encode(), headers={"content-type": "application/json"})))),
        **options)


def test_multipart_shares_one_image_and_batches_independent_questions():
    requests = []

    def handle(request):
        requests.append(request)
        assert request.headers["TypeSafe-Danger-Zone-Images"] == "true"
        multipart = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + request.headers["content-type"].encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + request.content)
        parts = list(multipart.iter_parts())
        body = json.loads(parts[0].get_payload(decode=True))
        assert parts[0].get_param("name", header="content-disposition") == "request"
        assert parts[0].get_content_type() == "application/json"
        assert len(parts) == 2 and parts[1].get_content_type() == "image/png"
        assert body["model"] == "jev-1.14.0"
        assert set(body["questions"]) == {"present", "count", "target"}
        assert len(body["assets"]) == 1
        reference = body["state"]["screen"]
        assert json.dumps(body).count(reference) == 2  # Asset key and exactly one state reference.
        return httpx.Response(200, json=answer())

    result = vision(handler=handle).locate(frame(), "the Experiment board button", threading.Event())
    assert len(requests) == 1 and result.grounded
    assert result.usage == {"input_tokens": 321, "output_tokens": 41}


def test_absent_target_ignores_even_a_high_confidence_box():
    response = answer()
    response["answers"]["present"]["noul"] = .02
    result = vision(response).locate(frame(), "missing button", threading.Event())
    assert not result.grounded and result.box is None


def test_low_confidence_box_remains_a_non_executable_hypothesis_for_calibration():
    response = answer()
    response["answers"]["target"]["confidence"] = .32
    client = vision(response)
    result = client.locate(frame(), "button", threading.Event())
    assert not result.grounded and result.box is None
    assert client.attempts[-1]["box"] == (.2, .25, .6, .75)


@pytest.mark.parametrize("count", ["none", "several"])
def test_nonunique_target_has_no_executable_box(count):
    response = answer()
    response["answers"]["count"].update(choice=count,
        probabilities={key: .98 if key == count else .01 for key in ("none", "one", "several")})
    result = vision(response).locate(frame(), "ambiguous button", threading.Event())
    assert not result.grounded and result.box is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, -1, 1.1])
def test_invalid_box_values_are_refused(value):
    response = answer()
    response["answers"]["target"]["box"]["left"] = value
    with pytest.raises(AutomationError):
        vision(response).locate(frame(), "button", threading.Event())


def test_reversed_box_and_unexpected_response_model_are_refused():
    for mutation in (lambda r: r["answers"]["target"]["box"].update(left=.9, right=.1),
                     lambda r: r.update(model="jev-1.13.0")):
        response = answer()
        mutation(response)
        with pytest.raises(AutomationError):
            vision(response).locate(frame(), "button", threading.Event())


def test_missing_usage_stays_unknown_instead_of_zero():
    response = answer()
    response.pop("usage")
    assert vision(response).locate(frame(), "button", threading.Event()).usage is None


def test_cancellation_after_http_response_cannot_authorize_a_target():
    cancel = threading.Event()

    def handle(request):
        cancel.set()
        return httpx.Response(200, json=answer())

    with pytest.raises(Cancelled):
        vision(handler=handle).locate(frame(), "button", cancel)


def test_late_response_cannot_authorize_a_target_after_absolute_deadline():
    def handle(request):
        time.sleep(.04)
        return httpx.Response(200, json=answer())

    with pytest.raises(AutomationError, match="deadline"):
        vision(handler=handle).locate(frame(), "button", threading.Event(),
                                     deadline_ns=time.monotonic_ns() + 20_000_000)


def test_raw_pixels_and_private_target_text_do_not_enter_trace_records():
    records = []
    capture = frame()
    client = vision(trace=records.append)
    client.locate(capture, "private-test-target", threading.Event())
    encoded = json.dumps(records)
    assert "private-test-target" not in encoded and "data_base64" not in encoded
    assert str(capture.png[:20]) not in encoded
    assert any(record.get("usage", {}).get("input_tokens") == 321 for record in records)


def test_disabled_vision_or_missing_scope_makes_no_request():
    from flowpilot.jev_vision import JevVision

    requests = []
    transport = httpx.Client(transport=httpx.MockTransport(lambda req: requests.append(req) or httpx.Response(200)))
    for options in ({}, {"enabled": True}):
        with pytest.raises(AutomationError, match="disabled|scope|export"):
            JevVision("key", client=transport, **options).locate(frame(), "button", threading.Event())
    assert not requests


def test_wrong_question_type_and_invalid_probability_map_are_refused():
    for mutate in (lambda r: r["answers"]["present"].update(type="score"),
                   lambda r: r["answers"]["count"].update(probabilities={"one": .99})):
        response = copy.deepcopy(answer())
        mutate(response)
        with pytest.raises(AutomationError):
            vision(response).locate(frame(), "button", threading.Event())


def test_cancelled_response_still_accounts_for_its_attempt_and_reported_usage():
    cancel = threading.Event()

    def handle(request):
        cancel.set()
        return httpx.Response(200, json=answer())

    client = vision(handler=handle)
    with pytest.raises(Cancelled):
        client.locate(frame(), "button", cancel)
    assert len(client.attempts) == 1
    assert client.attempts[0]["usage"]["input_tokens"] == 321


def test_malformed_decision_does_not_disappear_from_attempt_and_cost_accounting():
    response = answer()
    response["answers"].pop("target")
    client = vision(response)
    with pytest.raises(AutomationError):
        client.locate(frame(), "button", threading.Event())
    assert len(client.attempts) == 1
    assert client.attempts[0]["usage"] == {"input_tokens": 321, "output_tokens": 41}


@pytest.mark.parametrize("size", [(256, 256), (20, 10), (1920, 1080), (10, 5000)])
def test_api_image_preparation_preserves_full_content_mapping_across_resize_and_padding(size):
    import io

    from PIL import Image

    from flowpilot.jev_vision import prepare_frame
    from flowpilot.visual_targets import CaptureFrame, map_box

    image = Image.new("RGB", size, "white")
    output = io.BytesIO()
    image.save(output, "PNG")
    original = CaptureFrame(0, 0, 0.0, "owned-synthetic", (0, 0, *size), size,
                            (0, 0, *size), output.getvalue(), source="synthetic")
    prepared = prepare_frame(original)
    width, height = prepared.image_size
    assert 256 <= min(width, height) and max(width, height) <= 1568 and width * height >= 78_400
    left, top, right, bottom = prepared.content_rect
    assert map_box(prepared, (left / width, top / height, right / width, bottom / height)) == original.source_rect
