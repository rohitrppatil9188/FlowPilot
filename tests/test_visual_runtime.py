import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_visual_targets import frame

from flowpilot.capture import WindowTarget
from flowpilot.goals import GoalContext
from flowpilot.models import AutomationError, Observation, StaleBinding
from flowpilot.task_state import TaskProgress
from flowpilot.visual_targets import VisualDecision


def runtime(*, granted=True, export=True, pointer=None, vision=None):
    from flowpilot.visual_runtime import VisionPermissions, VisualRuntime

    original = frame()
    target = WindowTarget(original.hwnd, original.pid, original.process_created, original.source_rect, original.title)
    permissions = VisionPermissions()
    if granted:
        permissions.grant(target, allow_export=export)
    captures = []

    class Capture:
        def __init__(self, **kwargs):
            pass

        def capture_window(self, target, cancel, deadline_ns=None):
            captures.append(target)
            return replace(original, created_ns=time.monotonic_ns())

        def close(self):
            pass

    class Vision:
        last_frame = original
        enabled = False
        export_scope = None

        def locate(self, capture, description, cancel, deadline_ns=None):
            self.last_frame = capture
            return VisualDecision(capture.frame_id, True, False, (.2, .25, .6, .75), .99, .99, "test")

    clicks = []
    pointer = pointer or SimpleNamespace(activity_token=lambda: 1,
        inspect=lambda bound, point: (bound.hwnd, True),
        click=lambda point, operation, guard: (guard(), clicks.append(point), True)[-1])
    router = VisualRuntime(vision or Vision(), permissions, capture_factory=Capture,
                           bind_window=lambda hwnd: target, pointer=pointer)
    context = GoalContext.from_text("Click the green Apply button")
    return router, context, TaskProgress.from_goal(context), Observation(10, interaction_ready=True), captures, clicks


def test_no_visual_permission_means_no_capture_or_provider_call():
    router, context, progress, state, captures, clicks = runtime(granted=False)
    assert router.discover(context, state, progress, threading.Event()) is None
    assert not captures and not clicks


def test_local_capture_permission_does_not_grant_screenshot_export():
    router, context, progress, state, captures, clicks = runtime(export=False)
    assert router.discover(context, state, progress, threading.Event()) is None
    assert not captures and not clicks


@pytest.mark.parametrize("changes", [{"interaction_ready": False}, {"coverage": {"truncated": True}}, {"foreground": 0}])
def test_loading_truncation_or_protected_scope_is_not_an_inference_retry(changes):
    router, context, progress, state, captures, clicks = runtime()
    assert router.discover(context, replace(state, **changes), progress, threading.Event()) is None
    assert not captures and not clicks


def test_one_bound_visual_input_has_separate_model_grounding_and_effect_evidence():
    router, context, progress, state, captures, clicks = runtime()
    cancel = threading.Event()
    action = router.discover(context, state, progress, cancel)
    assert action.kind == "visual_click" and "png" not in repr(action.args)
    router.validate(action, cancel)
    receipt = router.execute(action, cancel)
    assert len(clicks) == 1 and len(captures) >= 2
    assert receipt.verified and receipt.effect_verified is False
    assert receipt.evidence_class == "model_visual"
    progress.record(action, receipt, state)
    assert progress.completion_status() == "unverified"
    with pytest.raises(AutomationError, match="replay|dispatched|repeat"):
        router.execute(action, cancel)
    assert len(clicks) == 1


def test_user_input_during_inference_revokes_the_old_visual_authority():
    token, clicks = [1], []
    pointer = SimpleNamespace(activity_token=lambda: token[0], inspect=lambda bound, point: (bound.hwnd, True),
                             click=lambda *args: clicks.append(args))
    router, context, progress, state, captures, _ = runtime(pointer=pointer)
    action = router.discover(context, state, progress, threading.Event())
    token[0] = 2
    with pytest.raises(StaleBinding, match="input|activity|takeover"):
        router.execute(action, threading.Event())
    assert not clicks


def test_same_root_overlay_or_changed_pixels_cannot_inherit_a_visual_target():
    router, context, progress, state, captures, clicks = runtime()
    action = router.discover(context, state, progress, threading.Event())
    router.pointer.inspect = lambda bound, point: (88, True)
    with pytest.raises(AutomationError, match="occlu|ownership"):
        router.execute(action, threading.Event())
    assert not clicks


def test_permission_revocation_invalidates_an_already_bound_action():
    router, context, progress, state, captures, clicks = runtime()
    action = router.discover(context, state, progress, threading.Event())
    router.permissions.revoke_all()
    with pytest.raises(AutomationError, match="permission|scope"):
        router.execute(action, threading.Event())
    assert not clicks


def test_new_selection_or_intervening_operation_revokes_old_visual_bindings():
    router, context, progress, state, captures, clicks = runtime()
    cancel = threading.Event()
    first = router.discover(context, state, progress, cancel)
    second = router.discover(context, state, progress, cancel)
    with pytest.raises(AutomationError, match="invalid|supersed|revoked"):
        router.execute(first, cancel)
    router.invalidate_pending()
    with pytest.raises(AutomationError, match="invalid|revoked"):
        router.execute(second, cancel)
    assert not clicks


def test_export_scope_rechecks_revocation_before_each_provider_attempt():
    router, context, progress, state, captures, clicks = runtime()
    router.discover(context, state, progress, threading.Event())
    captured = replace(router.vision.last_frame, source="win32_printwindow")
    scope = router.vision.export_scope
    assert scope.permits(captured)
    router.permissions.revoke_all()
    assert not scope.permits(captured)


def test_visual_grounding_cannot_override_known_disabled_accessibility_state():
    router, context, progress, state, captures, clicks = runtime()
    state.state_controls = [{"name": "Apply", "enabled": False, "rect": (-1800, 100, -1000, 600)}]
    with pytest.raises(AutomationError, match="disabled"):
        router.discover(context, state, progress, threading.Event())
    assert not clicks


def test_changed_target_pixels_are_pre_dispatch_staleness_not_an_effect_retry():
    import io

    from PIL import Image

    router, context, progress, state, captures, clicks = runtime()
    action = router.discover(context, state, progress, threading.Event())
    original = router.vision.last_frame
    image = Image.new("RGB", original.image_size, "black")
    data = io.BytesIO()
    image.save(data, "PNG")
    router.capture.capture_window = lambda *args: replace(original, png=data.getvalue())
    with pytest.raises(StaleBinding, match="pixels|changed"):
        router.validate(action, threading.Event())
    assert not clicks


def test_virtual_desktop_normalization_handles_negative_monitor_origins():
    from flowpilot.visual_input import absolute_point

    assert absolute_point((-1920, -200), (-1920, -200, 3840, 1280)) == (0, 0)
    assert absolute_point((1919, 1079), (-1920, -200, 3840, 1280)) == (65535, 65535)
    with pytest.raises(AutomationError):
        absolute_point((-1921, 0), (-1920, -200, 3840, 1280))


def test_explicit_review_can_hand_input_back_after_fresh_target_validation():
    token, clicks = [1], []
    pointer = SimpleNamespace(activity_token=lambda: token[0], inspect=lambda bound, point: (bound.hwnd, True),
        click=lambda point, operation, guard: (guard(), clicks.append(point), True)[-1])
    router, context, progress, state, captures, _ = runtime(pointer=pointer)
    action = router.discover(context, state, progress, threading.Event())
    token[0] = 2  # Local approval mouse/voice input.
    router.reviewed(action, threading.Event())
    assert router.execute(action, threading.Event()).verified
    assert len(clicks) == 1


def test_goal_loop_uses_one_visual_binding_then_requires_independent_outcome():
    from flowpilot.engine import GoalRunner
    from flowpilot.jev import SelectionError

    router, _, _, state, captures, clicks = runtime()
    context = GoalContext.from_text("Go to Experiment")

    def observe():
        return replace(state, landmarks=[{"role": "heading", "name": "Experiment"}] if clicks else [])

    backend = SimpleNamespace(visual_runtime=router, observe=observe,
        validate=lambda action: router.validate(action, threading.Event()),
        execute=lambda action, cancel: router.execute(action, cancel),
        approval_completed=lambda action, cancel: router.reviewed(action, cancel))
    source = SimpleNamespace(generate=lambda *args: [], progress=None)

    def unexpected_selection(*args):
        raise SelectionError("No structured action", reason="no_match")

    result = GoalRunner(backend, SimpleNamespace(select_goal=unexpected_selection),
                        confirm=lambda action, reason: True, source=source).run(context, threading.Event())
    assert len(result) == 1 and len(clicks) == 1
    assert source.progress.completion_status() == "complete"
    assert source.progress.requirements[0].evidence_class == "code"
