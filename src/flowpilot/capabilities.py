"""Contracts for precise, locally bound actions, independent of app names."""

from dataclasses import dataclass
from types import MappingProxyType

from .models import AutomationError


@dataclass(frozen=True)
class Capability:
    actions: tuple[str, ...]
    perception: str
    verification: str


def _group(names, perception, verification):
    return {name: Capability((name,), perception, verification) for name in names.split()}


CAPABILITIES = MappingProxyType({
    **_group("invoke select activate set_value set_toggle expand collapse scroll_container", "uia_patterns", "typed pattern readback; accepted invocation is not goal proof"),
    **_group("list_apps refresh_apps", "catalog", "registered app identity and current windows"),
    "open_app": Capability(("open_app", "open_path"), "catalog", "registered app identity or active Explorer subfolder"),
    **_group("focus_window minimize_window maximize_window restore_window close_window quit_app list_windows", "win32", "window placement, foreground, disappearance or process exit"),
    **_group("click type_text clear_text keys scroll mouse_move mouse_click save_document list_controls", "uia", "bound control effect or local field/selection readback"),
    **_group("browse web_search browser_click browser_fill", "browser", "bound page/tab URL or exact element state"),
    **_group("mkdir copy move rename delete wait_file open_path open_location open_media", "filesystem", "local path identity, content or Shell/viewer state"),
    **_group("volume mute", "audio", "Core Audio value readback"),
    **_group("brightness", "display", "WMI brightness readback"),
    **_group("settings screenshot wait send_message", "native", "bounded adapter-specific receipt"),
    "fill_field": Capability(("type_text", "browser_fill"), "uia", "exact bound field value"),
    "find_local": Capability(("open_path", "open_media"), "filesystem", "bounded discovered identity"),
    "click": Capability(("click", "browser_click"), "uia/dom/ocr", "bound control state"),
    "type_text": Capability(("type_text", "browser_fill"), "uia/dom", "exact bound field value"),
    "browser_click": Capability(("browser_click", "click"), "dom/uia", "bound control state"),
    "browser_fill": Capability(("browser_fill", "type_text"), "dom/uia", "exact bound field value"),
    **_group("browser_mode browser_result", "browser", "explicit mode or current bound document URL"),
})

# Argument types for the existing actuators. These describe interfaces, not
# command phrases, app workflows, or an execution order. Values come from the
# original request or current observation and are locally bound before use.
ARGUMENT_SCHEMAS = MappingProxyType({
    "open_path": {"path": "folder"},
    "mkdir": {"path": "directory_path"}, "delete": {"path": "path"}, "wait_file": {"path": "path"},
    "copy": {"source": "path", "destination": "path"},
    "move": {"source": "path", "destination": "path"},
    "rename": {"source": "path", "destination": "path"},
    "browse": {"url": "url"}, "web_search": {"query": "query"},
    "volume": {"level": "percentage"}, "brightness": {"level": "percentage"}, "wait": {"seconds": "seconds"},
    "mute": {"enabled": "boolean"}, "settings": {"page": "settings_page"},
    "open_location": {"location": "shell_location"}, "keys": {"keys": "chord"},
})


def direct_action(step, candidates):
    """No model decision exists when one action satisfies an exact intent.

    This does not grant approval, validate the binding, or skip verification.
    Unknown extension capabilities still go through their selector.
    """
    capability = CAPABILITIES.get(step.kind)
    if capability is None:
        return None
    if any(action.kind not in capability.actions for action in candidates):
        raise AutomationError("Candidate capability does not match the requested step; no action executed.")
    if len(candidates) != 1 or candidates[0].args.get("_ambiguous"):
        return None
    return candidates[0]
