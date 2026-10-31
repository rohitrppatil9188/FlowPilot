from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True)
class Intent:
    kind: str
    args: Mapping[str, Any]

    def __post_init__(self):
        object.__setattr__(self, "args", MappingProxyType(dict(self.args)))


@dataclass(frozen=True)
class Plan:
    command: str
    steps: tuple[Intent, ...]
    resume_task_id: str | None = None


@dataclass(frozen=True)
class Action:
    id: str
    kind: str
    args: Mapping[str, Any]
    description: str
    target_hwnd: int = 0
    retry_safe: bool = False

    def __post_init__(self):
        object.__setattr__(self, "args", MappingProxyType(dict(self.args)))


@dataclass
class Observation:
    foreground: int = 0
    title: str = ""
    windows: list[dict] = field(default_factory=list)
    controls: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    browser: dict = field(default_factory=dict)
    interaction_ready: bool | None = None
    landmarks: list[dict] = field(default_factory=list)
    state_controls: list[dict] = field(default_factory=list)
    uia_generation: str = ""
    coverage: dict = field(default_factory=dict)
    task_progress: dict = field(default_factory=dict)
    target_focused: bool | None = None

    def for_jev(self):
        # Visible labels only: do not upload passwords or document body text.
        state = {
            "foreground": self.foreground,
            "title": self.title,
            "windows": self.windows[:15],
            "controls": self.controls[:40],
            "notes": self.notes,
        }
        if self.browser:
            state["managed_browser"] = self.browser
        if self.landmarks:
            state["landmarks"] = self.landmarks[:20]
        if self.state_controls:
            state["state_controls"] = self.state_controls[:40]
        if self.coverage:
            state["coverage"] = self.coverage
        if self.target_focused is not None:
            state["target_focused"] = self.target_focused
        return state


@dataclass(frozen=True)
class Result:
    """Receipt for an operation, with separate evidence for its requested effect.

    An accepted Invoke or pointer dispatch is not proof of a higher-level goal.
    """
    verified: bool
    detail: str
    operation: str = ""
    evidence_class: str = "code"
    effect_verified: bool | None = None
    evidence: dict = field(default_factory=dict)


class AutomationError(RuntimeError):
    pass


class Cancelled(AutomationError):
    pass


class StaleBinding(AutomationError):
    """Observation drift before dispatch; requires fresh selection and approval."""


class NoAvailableControl(AutomationError):
    """A UI transition may still be loading; observation may be retried, never input."""
