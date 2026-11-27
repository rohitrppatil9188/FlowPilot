"""Typed outcome data and local readback, without executable predicates.

The planner can request a comparison against one locally captured control. It
cannot make a visible option, an accepted operation, or an unrelated label into
proof of the persistent setting it was asked to change.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .models import AutomationError

LOCAL_OUTCOME_KINDS = frozenset((
    "visit", "select", "activate", "invoke", "open_app", "open_path", "focus_window",
    "maximize_window", "minimize_window", "restore_window", "close_window", "quit_app",
    "folder_exists", "new_file", "saved_file", "field_value", "wait",
    "screenshot", "volume", "brightness", "mute", "settings", "clear_text", "setting_value",
))
NAVIGATION_TYPES = frozenset(("Button", "TabItem", "Hyperlink", "ListItem", "TreeItem", "MenuItem", "RadioButton"))


def _runtime_id(value):
    if (not isinstance(value, (tuple, list)) or not 1 <= len(value) <= 32
            or any(type(part) is not int for part in value)):
        raise AutomationError("A readback anchor requires a plain runtime identity.")
    return tuple(value)


def _controls_with_id(observation, runtime_id):
    matches = []
    for control in getattr(observation, "controls", ()):
        if not isinstance(control, Mapping):
            continue
        try:
            if _runtime_id(control.get("runtime_id")) == runtime_id:
                matches.append(control)
        except AutomationError:
            continue
    return matches


@dataclass(frozen=True)
class ReadbackAnchor:
    hwnd: int
    pid: int
    runtime_id: tuple[int, ...]
    control_type: str
    generation: str

    def __post_init__(self):
        if type(self.hwnd) is not int or self.hwnd <= 0 or type(self.pid) is not int or self.pid <= 0:
            raise AutomationError("A readback anchor requires a known window and process.")
        object.__setattr__(self, "runtime_id", _runtime_id(self.runtime_id))
        if (not isinstance(self.control_type, str) or not self.control_type
                or len(self.control_type) > 64 or "\x00" in self.control_type
                or not isinstance(self.generation, str) or not self.generation
                or len(self.generation) > 128 or "\x00" in self.generation):
            raise AutomationError("A readback anchor requires a known control type and worker generation.")

    @classmethod
    def from_mapping(cls, value):
        fields = {"hwnd", "pid", "runtime_id", "control_type", "generation"}
        if not isinstance(value, Mapping) or set(value) != fields:
            raise AutomationError("Invalid readback anchor fields.")
        return cls(**value)

    @classmethod
    def capture(cls, observation, runtime_id):
        """Resolve an already observed local identity, without searching names."""
        runtime_id = _runtime_id(runtime_id)
        hwnd = getattr(observation, "foreground", 0)
        windows = [window for window in getattr(observation, "windows", ())
                   if isinstance(window, Mapping) and window.get("hwnd") == hwnd]
        controls = _controls_with_id(observation, runtime_id)
        if len(windows) != 1 or len(controls) != 1:
            raise AutomationError("Readback anchor is missing or ambiguous in its original observation.")
        anchor = cls(hwnd, windows[0].get("pid"), runtime_id, controls[0].get("type"),
                     getattr(observation, "uia_generation", ""))
        if anchor.control(observation) is None:
            raise AutomationError("Readback anchor does not belong to the observed window and process.")
        return anchor

    def control(self, observation):
        if (getattr(observation, "foreground", 0) != self.hwnd
                or getattr(observation, "uia_generation", "") != self.generation):
            return None
        windows = [window for window in getattr(observation, "windows", ())
                   if isinstance(window, Mapping) and window.get("hwnd") == self.hwnd]
        if len(windows) != 1 or type(windows[0].get("pid")) is not int or windows[0]["pid"] != self.pid:
            return None
        controls = _controls_with_id(observation, self.runtime_id)
        if len(controls) != 1:
            return None
        control = controls[0]
        if (control.get("type") != self.control_type or control.get("hwnd", self.hwnd) != self.hwnd
                or control.get("pid", self.pid) != self.pid or control.get("is_password") is True):
            return None
        return control


@dataclass(frozen=True)
class OutcomeSpec:
    kind: str
    expected: object
    anchor: ReadbackAnchor | None = None
    property: str = ""
    comparison: str = "equals"

    def __post_init__(self):
        if not isinstance(self.kind, str) or self.kind not in LOCAL_OUTCOME_KINDS | {"control_property"}:
            raise AutomationError("Outcome kind has no registered local reader.")
        if self.kind != "control_property":
            if self.anchor is not None or self.property or self.comparison != "equals":
                raise AutomationError("Local outcome readers do not accept control predicates.")
            return
        if not isinstance(self.anchor, ReadbackAnchor):
            raise AutomationError("Control outcomes require a locally bound readback anchor.")
        if not isinstance(self.property, str) or self.property not in ("name", "selected", "checked", "current_page"):
            raise AutomationError("Outcome property is outside the visible-state readback contract.")
        if self.comparison not in ("equals", "contains") or self.property != "name" and self.comparison != "equals":
            raise AutomationError("Outcome comparison must be a literal visible-state comparison.")
        if self.property == "name":
            if (not isinstance(self.expected, str) or not self.expected.strip()
                    or len(self.expected) > 4000 or "\x00" in self.expected):
                raise AutomationError("Name outcomes require a bounded literal target.")
            if self.anchor.control_type in ("Edit", "Document", "MenuItem", "ListItem", "TreeItem"):
                raise AutomationError("A persistent label anchor cannot be a field body or picker option.")
        elif self.property == "checked":
            if type(self.expected) not in (bool, int) or self.expected not in (False, True):
                raise AutomationError("Checked outcomes require an explicit boolean or binary state.")
        elif type(self.expected) is not bool or self.anchor.control_type not in NAVIGATION_TYPES:
            raise AutomationError("Selection and page outcomes require explicit boolean navigation state.")

    @classmethod
    def from_mapping(cls, value):
        fields = {"kind", "expected", "anchor", "property", "comparison"}
        if (not isinstance(value, Mapping) or set(value) - fields
                or not {"kind", "expected"}.issubset(value)):
            raise AutomationError("Invalid expected outcome fields; executable predicates are unsupported.")
        values = dict(value)
        if values.get("anchor") is not None and not isinstance(values["anchor"], ReadbackAnchor):
            values["anchor"] = ReadbackAnchor.from_mapping(values["anchor"])
        return cls(**values)


@dataclass(frozen=True)
class BoundOutcome:
    spec: OutcomeSpec
    epoch: int
    observation: object = field(repr=False, compare=False)
    before_value: object = field(repr=False)

    @classmethod
    def capture(cls, spec, observation, epoch, action=None):
        control = spec.anchor.control(observation)
        if control is None:
            raise AutomationError("Expected outcome anchor is missing, stale, ambiguous, or in a different window.")
        if action is not None:
            if action.target_hwnd != spec.anchor.hwnd or action.args.get("_pid", spec.anchor.pid) != spec.anchor.pid:
                raise AutomationError("Expected outcome anchor and action window identity differ.")
            if spec.property == "name":
                target = action.args.get("control", action.args.get("_editor", action.args))
                if target.get("runtime_id") and _runtime_id(target["runtime_id"]) == spec.anchor.runtime_id:
                    raise AutomationError("Persistent label readback requires an independent anchor, not the clicked option.")
        return cls(spec, epoch, observation, control.get(spec.property))

    def matches(self, observation, epoch):
        # Worker generation is a lifetime identity, not an observation sequence.
        # The caller owns fresh local observation; reusing its original mutable
        # object or reading before the next ledger observation is never proof.
        if observation is self.observation or epoch <= self.epoch:
            return False
        control = self.spec.anchor.control(observation)
        if control is None:
            return False
        value, expected = control.get(self.spec.property), self.spec.expected
        if self.spec.property == "name":
            if not isinstance(value, str):
                return False
            if self.spec.comparison == "equals":
                return value.casefold() == expected.casefold()
            return re.search(r"(?<!\w)" + re.escape(expected.casefold()) + r"(?!\w)", value.casefold()) is not None
        if self.spec.property == "checked":
            return type(value) in (bool, int) and value in (False, True) and value == expected
        return type(value) is bool and value == expected
