import io
import time

import pytest
from PIL import Image

from flowpilot.models import AutomationError


def frame(**overrides):
    from flowpilot.visual_targets import CaptureFrame

    image = Image.new("RGB", (500, 300), "white")
    data = io.BytesIO()
    image.save(data, "PNG")
    values = dict(hwnd=10, pid=20, process_created=1.0, worker_generation="worker-one",
                  source_rect=(-1920, 100, -920, 600), image_size=(500, 300),
                  content_rect=(0, 25, 500, 275), png=data.getvalue(), source="synthetic")
    return CaptureFrame(**{**values, **overrides})


def test_normalized_box_inverts_padding_resize_and_negative_monitor_origin():
    from flowpilot.visual_targets import map_box

    assert map_box(frame(), (.2, .25, .6, .75)) == (-1720, 200, -1320, 500)


@pytest.mark.parametrize("edges", [(0, 0, 1, 1), (.5, .5, .1, .9),
    (-.1, .2, .4, .6), (.1, .2, 1.1, .6), (float("nan"), .2, .4, .6), (True, .2, .4, .6)])
def test_invalid_or_padding_boxes_cannot_become_desktop_coordinates(edges):
    from flowpilot.visual_targets import map_box

    with pytest.raises(AutomationError):
        map_box(frame(), edges)


def test_frame_metadata_cannot_lie_about_the_encoded_image_dimensions():
    with pytest.raises(AutomationError, match="dimensions|size"):
        frame(image_size=(300, 300))


def test_visual_target_rejects_worker_restart_geometry_change_and_expiry():
    from flowpilot.visual_targets import VisualTarget, validate_target

    original = frame()
    target = VisualTarget.from_box(original, (.2, .25, .6, .75), operation="click")
    validate_target(target, frame(), hit_hwnd=10)
    for fresh in (frame(worker_generation="new-worker"), frame(pid=99),
                  frame(source_rect=(-1910, 100, -910, 600))):
        with pytest.raises(AutomationError):
            validate_target(target, fresh, hit_hwnd=10)
    with pytest.raises(AutomationError, match="expired|fresh"):
        validate_target(target, frame(), hit_hwnd=10, now_ns=original.created_ns + 40_000_000_000)


def test_visual_target_cannot_click_through_an_overlay_or_disabled_control():
    from flowpilot.visual_targets import VisualTarget, validate_target

    original = frame()
    target = VisualTarget.from_box(original, (.2, .25, .6, .75), operation="click")
    with pytest.raises(AutomationError, match="ownership|occlu"):
        validate_target(target, frame(), hit_hwnd=33)
    with pytest.raises(AutomationError, match="disabled"):
        validate_target(target, frame(), hit_hwnd=10, enabled=False)


def test_pixel_change_inside_target_invalidates_even_a_same_root_flyout():
    from flowpilot.visual_targets import CaptureFrame, VisualTarget, validate_target

    original = frame()
    target = VisualTarget.from_box(original, (.2, .25, .6, .75), operation="click")
    image = Image.open(io.BytesIO(original.png)).convert("RGB")
    image.paste("black", (100, 75, 300, 225))
    data = io.BytesIO()
    image.save(data, "PNG")
    changed = CaptureFrame(hwnd=10, pid=20, process_created=1.0, worker_generation="worker-one",
        source_rect=original.source_rect, image_size=original.image_size,
        content_rect=original.content_rect, png=data.getvalue(), source="synthetic")
    with pytest.raises(AutomationError, match="pixels|changed"):
        validate_target(target, changed, hit_hwnd=10)


def test_screenshot_export_requires_the_exact_approved_window_identity():
    from flowpilot.visual_targets import ExportScope

    capture = frame(source="win32_printwindow")
    scope = ExportScope(identities=((10, 20, 1.0),), expires_ns=time.monotonic_ns() + 1_000_000_000)
    assert scope.permits(capture)
    assert not scope.permits(frame(pid=99, source="win32_printwindow"))
    assert not scope.permits(frame(source="visible_desktop"))
    assert not ExportScope.synthetic().permits(capture)
