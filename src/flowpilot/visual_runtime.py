"""Conditional visual grounding with separate local capture/export permissions."""

import threading
import time
import uuid
from dataclasses import dataclass

from .capture import CaptureService, WindowTarget
from .models import Action, AutomationError, Cancelled, Result, StaleBinding
from .visual_input import Win32Pointer
from .visual_targets import ExportScope, VisualTarget, validate_target


@dataclass(frozen=True)
class WindowGrant:
    identity: tuple[int, int, float]
    expires_ns: int
    allow_export: bool = False


@dataclass(frozen=True)
class LiveExportScope:
    permissions: object
    scope: ExportScope

    def permits(self, frame):
        grant = self.permissions.current(frame)
        return bool(grant and grant.allow_export and self.scope.permits(frame))


class VisionPermissions:
    def __init__(self):
        self._grants = {}
        self._lock = threading.Lock()

    def grant(self, target, *, allow_export=False, seconds=900):
        if not 0 < seconds <= 900:
            raise AutomationError("Visual permission must have a bounded expiry of at most 15 minutes.")
        identity = (target.hwnd, target.pid, target.process_created)
        grant = WindowGrant(identity, time.monotonic_ns() + int(seconds * 1e9), bool(allow_export))
        with self._lock:
            self._grants[identity] = grant
        return grant

    def current(self, target):
        identity = (target.hwnd, target.pid, target.process_created)
        with self._lock:
            grant = self._grants.get(identity)
            return grant if grant and time.monotonic_ns() < grant.expires_ns else None

    def revoke_all(self):
        with self._lock:
            self._grants.clear()


@dataclass
class Binding:
    target: VisualTarget
    activity: int
    repeat_key: tuple
    dispatched: bool = False
    invalidated: bool = False


class VisualRuntime:
    def __init__(self, vision, permissions, *, capture_factory=CaptureService,
                 bind_window=WindowTarget.bind, pointer=None, emit=None):
        self.vision, self.permissions = vision, permissions
        self.capture_factory, self.bind_window = capture_factory, bind_window
        self.pointer = pointer or Win32Pointer()
        self.emit = emit or (lambda event: None)
        self.capture = None
        self.capture_identity = None
        self.bindings, self.used = {}, set()

    def start_task(self):
        self.bindings.clear()
        self.used.clear()

    def invalidate_pending(self):
        for binding in self.bindings.values():
            if not binding.dispatched:
                binding.invalidated = True

    @staticmethod
    def _check(cancel):
        if cancel.is_set():
            raise Cancelled("Cancelled before visual input; no input is replayed.")

    def discover(self, context, observation, progress, cancel):
        self._check(cancel)
        if (not observation.foreground or observation.interaction_ready is False
            or observation.coverage.get("truncated") or observation.browser.get("mode") == "managed"):
            return None
        requirement = next((r for r in progress.requirements if not r.verified), None)
        # Free-form business outcomes need a proposed next target or a reader;
        # guessing a button from an unknown outcome is not a supported actuator.
        if not requirement or requirement.kind not in ("invoke", "activate", "select", "visit"):
            return None
        window = self.bind_window(observation.foreground)
        grant = self.permissions.current(window)
        if grant is None or not grant.allow_export:
            return None
        identity = (window.hwnd, window.pid, window.process_created)
        if self.capture_identity != identity:
            if self.capture:
                self.capture.close()
            self.capture = self.capture_factory(allowed_targets=(window,))
            self.capture_identity = identity
        activity = self.pointer.activity_token()
        captured = self.capture.capture_window(window, cancel)
        self.vision.enabled = True
        self.vision.export_scope = LiveExportScope(self.permissions, ExportScope((identity,), grant.expires_ns))
        self.emit({"status": "visual_grounding", "detail": "Locating one target in the approved window"})
        decision = self.vision.locate(captured, str(requirement.expected), cancel)
        self._check(cancel)
        if not decision.grounded:
            raise AutomationError("Visual target is absent, ambiguous or below the grounding threshold; no input.")
        prepared = self.vision.last_frame
        if decision.frame_id != prepared.frame_id or prepared.frame_id != captured.frame_id:
            raise AutomationError("Visual decision does not refer to the captured frame.")
        target = VisualTarget.from_box(prepared, decision.box, "click")
        x, y = target.point
        if any(not control.get("enabled", True) and len(control.get("rect", ())) == 4
               and control["rect"][0] <= x < control["rect"][2]
               and control["rect"][1] <= y < control["rect"][3] for control in observation.state_controls):
            raise AutomationError("Visual grounding cannot override a known disabled accessibility control.")
        repeat_key = (requirement.id, identity, target.region, target.region_sha256, str(requirement.expected))
        if repeat_key in self.used:
            raise AutomationError("The same visual target was dispatched without a verified effect; no replay.")
        token = str(uuid.uuid4())
        self.invalidate_pending()
        self.bindings[token] = Binding(target, activity, repeat_key)
        # Keep pixels, COM objects and mutable model responses out of actions/logs.
        return Action("visual-" + token, "visual_click", {"_visual_binding": token,
            "_pid": target.pid, "_title": target.title, "label": str(requirement.expected),
            "rect": target.region, "operation": target.operation},
            f"Click {requirement.expected!r} in {window.title!r} at {target.point}", target.hwnd)

    def _binding(self, action):
        binding = self.bindings.get(action.args.get("_visual_binding"))
        if binding is None or binding.target.hwnd != action.target_hwnd:
            raise AutomationError("Visual action has no current local binding.")
        if binding.dispatched:
            raise AutomationError("Visual binding was already dispatched; no replay.")
        if binding.invalidated:
            raise StaleBinding("Visual binding was invalidated by another selection or operation.")
        return binding

    def _guard(self, binding, cancel, *, check_activity=True):
        self._check(cancel)
        grant = self.permissions.current(binding.target)
        if grant is None or not grant.allow_export:
            raise AutomationError("Visual permission scope was revoked or expired.")
        if check_activity and self.pointer.activity_token() != binding.activity:
            raise StaleBinding("User input activity changed; the visual authority needs fresh selection.")
        hit, enabled = self.pointer.inspect(binding.target, binding.target.point)
        if hit != binding.target.hwnd or not enabled:
            raise StaleBinding("Visual target ownership is occluded or the control is disabled.")
        return hit, enabled

    def validate(self, action, cancel, *, check_activity=True):
        binding = self._binding(action)
        hit, enabled = self._guard(binding, cancel, check_activity=check_activity)
        fresh = self.capture.capture_window(self.bind_window(binding.target.hwnd), cancel)
        try:
            validate_target(binding.target, fresh, hit_hwnd=hit, enabled=enabled)
        except AutomationError as error:
            raise StaleBinding(str(error)) from None
        self._guard(binding, cancel, check_activity=check_activity)

    def reviewed(self, action, cancel):
        # A concrete local approval can include mouse/voice input. Accept that
        # handover only after the SAME target pixels/identity are checked again.
        self.validate(action, cancel, check_activity=False)
        self._binding(action).activity = self.pointer.activity_token()

    def execute(self, action, cancel):
        self.validate(action, cancel)
        binding = self._binding(action)
        binding.dispatched = True
        self.used.add(binding.repeat_key)  # Unknown/partial input is never replayed.
        accepted = self.pointer.click(binding.target.point, binding.target.operation,
                                      lambda: self._guard(binding, cancel))
        return Result(bool(accepted), "Pointer batch accepted; requested effect needs fresh evidence"
                      if accepted else "Pointer dispatch was incomplete; outcome uncertain, no replay",
                      operation="pointer_click", evidence_class="model_visual", effect_verified=False,
                      evidence={"frame_id": binding.target.frame_id})

    def close(self):
        self.bindings.clear()
        if self.capture:
            self.capture.close()
