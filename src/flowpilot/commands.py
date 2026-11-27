"""Preserve the user's whole goal; never expand it into an app task recipe."""

import re

from .goals import GoalContext
from .models import AutomationError, Intent, Plan

# Exact single-operation intents the executor can bind and verify locally.
# A command joins the planner route unless every step is one of these, so
# semantic work never loses the whole-goal planner; this only removes the
# planner round trip for commands whose final action is already decided.
# Window-management and quit steps still run their full lifecycle safeguards
# (identity binding, dialog/save-prompt detection, no forced termination).
DIRECT_KINDS = frozenset({"open_app", "open_path", "open_location", "open_media", "find_local",
                          "quit_app", "close_window", "focus_window",
                          "minimize_window", "maximize_window", "restore_window",
                          "volume", "brightness", "mute", "settings", "mkdir", "copy", "move", "screenshot", "wait",
                          "clear_text", "type_text", "keys", "save_document",
                          "list_apps", "list_windows", "list_controls", "refresh_apps",
                          "browser_mode", "browse", "web_search", "scroll",
                          "browser_click", "browser_fill", "browser_result"})
# Only observable/idempotent state-establishing steps may execute as a leading
# direct_prefix before the whole original goal is handed to the planner; side-effect
# or non-observable steps (mute, volume, screenshot, wait, mkdir, clear_text, type_text,
# keys, save_document) would otherwise risk replay or block TaskProgress.
_PREFIX_SAFE_KINDS = frozenset({"open_app", "open_path", "open_location", "open_media", "find_local",
                                "quit_app", "close_window", "focus_window",
                                "minimize_window", "maximize_window", "restore_window",
                                "browse", "web_search", "scroll",
                                "browser_click", "browser_fill", "browser_result"})
_APP_RESOLVING = frozenset({"open_app", "quit_app", "close_window", "focus_window",
                            "minimize_window", "maximize_window", "restore_window"})
_CURRENT_WINDOW_KINDS = frozenset({"close_window", "minimize_window", "maximize_window", "restore_window"})
_KNOWN_FOLDER_HEADS = frozenset({"documents", "downloads", "desktop", "pictures", "videos", "music"})
_GENERATIVE_TEXT_PHRASE = re.compile(
    r"^(?:a|an|some|the|me\s+a|me\s+an)\s+"
    r"(?:short\s+|brief\s+|quick\s+|long\s+|formal\s+|professional\s+|casual\s+|simple\s+|good\s+)?"
    r"(?:email|mail|letter|poem|story|essay|summary|report|note|message|reply|response|paragraph|"
    r"code|script|program|function|list|bio|caption|tweet|post|draft|outline|plan|explanation|"
    r"description|blog|article|cover\s+letter|resume)\b",
    re.I,
)
_FIELD_TARGET_HINT = re.compile(
    r"\b(?:in|into)\s+(?:the\s+)?(?:search|address|url|input|text|message|chat|email|subject|"
    r"name|title|password|login|username|terminal)\b|\b(?:field|box|bar|input|terminal)\b",
    re.I,
)


def _parsed_steps(command):
    from .parser import CommandParser, ParseError

    try:
        plan = CommandParser().parse(command)
    except (ParseError, ValueError):
        return None
    return plan.steps


def _directable(step, catalog, *, for_prefix=False, payloads=()):
    allowed = _PREFIX_SAFE_KINDS if for_prefix else DIRECT_KINDS
    if step.kind not in allowed:
        return False
    if step.kind in _APP_RESOLVING:
        name = step.args.get("app") if "app" in step.args else step.args.get("target")
        if step.kind in _CURRENT_WINDOW_KINDS and name == "current window":
            return True
        if len(catalog.exact(name or "")) != 1:
            return False
    if step.kind == "mkdir":
        raw = str(step.args.get("path", "")).strip().replace("\\", "/")
        head = raw.split("/", 1)[0].casefold()
        if not (re.match(r"^[A-Za-z]:/", raw) or head in _KNOWN_FOLDER_HEADS):
            return False
    if step.kind == "type_text":
        text = str(step.args.get("text", ""))
        if not text:
            return False
        if text not in payloads:
            if _GENERATIVE_TEXT_PHRASE.match(text) or _FIELD_TARGET_HINT.search(text):
                return False
    return True


def extract_user_mkdir_paths(goal_text: str) -> list[str]:
    """Extract explicitly user-authored drive mkdir targets from the user's original goal string.

    Only called by the trusted local controller on the user's own command text — never
    on planner output, UI labels, or webpage content. Uses GoalContext quote parsing
    so single/curly/double-quoted text payloads can never inject a folder grant.
    """
    from .parser import CommandParser, ParseError, split_steps

    cleaned = str(goal_text or "").strip()
    if not cleaned:
        return []
    try:
        # Validate balanced quotes using the same delimiter grammar as GoalContext.
        GoalContext.from_text(cleaned)
    except AutomationError:
        return []
    if cleaned[-1] not in ('"', "'", "”", "’"):
        cleaned = re.sub(r"[.!?]+$", "", cleaned)
    try:
        parts = split_steps(cleaned)
    except (ParseError, ValueError):
        return []
    paths = []
    parser = CommandParser()
    for part in parts:
        try:
            steps = parser.parse(part).steps
        except (ParseError, ValueError, AutomationError):
            continue
        for step in steps:
            if step.kind == "mkdir":
                raw = str(step.args.get("path", "")).strip().replace("\\", "/")
                if re.match(r"^[A-Za-z]:/", raw) and raw not in paths:
                    paths.append(raw)
    return paths


def direct_prefix(context, catalog):
    """Leading exact steps of a mixed command can run locally right away.

    The semantic remainder keeps the whole-goal planner route, which observes
    the already-verified prefix instead of repeating it. Each spoken segment
    is parsed on its own, so an unparseable semantic tail never blocks the
    exact head. A fully direct command is resolve_command's job; a command
    whose head is not exact returns None.
    """
    if not isinstance(context, GoalContext) or context.payloads:
        return None
    from .parser import CommandParser, ParseError, split_steps

    command = context.command.strip().rstrip(".!?").strip()
    try:
        parts = split_steps(command)
    except (ParseError, ValueError):
        return None
    prefix = []
    consumed_parts = 0
    for part in parts:
        try:
            steps = CommandParser().parse(part).steps
        except (ParseError, ValueError, AutomationError):
            break
        if not steps or not all(_directable(step, catalog, for_prefix=True) for step in steps):
            break
        prefix.extend(steps)
        consumed_parts += 1
    if not prefix or consumed_parts == len(parts):
        return None
    return Plan(context.command, tuple(prefix))


def prepare_command(text):
    context = GoalContext.from_text(text)
    if re.match(r"^resume\b", text.strip(), re.I):
        raise AutomationError("Legacy resume is unavailable in dynamic mode. Describe the remaining goal; completed inputs are never replayed automatically.")
    return context


def _direct_plan(command, catalog, *, payloads=(), subfolder_resolver=None):
    """Parse an exact locally verifiable command, or return None for the planner."""
    steps = _parsed_steps(command)
    if not steps:
        return None
    resolved_steps = []
    prior_folder = None
    for step in steps:
        if step.kind == "open_path":
            prior_folder = step.args.get("path")
            resolved_steps.append(step)
            continue
        if (
            step.kind == "open_app"
            and subfolder_resolver is not None
            and len(catalog.exact(step.args.get("app") or "")) != 1
        ):
            child = subfolder_resolver(step.args.get("app") or "", prior_folder=prior_folder)
            if child is not None:
                prior_folder = str(child)
                resolved_steps.append(Intent("open_path", {"path": str(child)}))
                continue
        if not _directable(step, catalog, payloads=payloads):
            return None
        resolved_steps.append(step)
    return Plan(command, tuple(resolved_steps))


def resolve_command(context, catalog, *, subfolder_resolver=None):
    """A bare discovered app name needs no task plan or model decision."""
    if not isinstance(context, GoalContext):
        return context
    query = context.command.strip()
    if not query.endswith('"'):
        query = query.rstrip(".!?").strip()
    if not context.payloads and len(query) <= 200 and len(query.split()) <= 6:
        matches = catalog.exact(query)
        if not matches:
            from .task_state import TaskProgress

            requirements = TaskProgress.from_goal(context).requirements
            if len(requirements) == 1 and requirements[0].kind == "open_app":
                matches = catalog.exact(requirements[0].expected)
        if len(matches) == 1:
            selected = matches[0]
            return Plan(context.command, (Intent("open_app", {"app": selected.name, "_catalog_id": selected.id}),))
    plan = _direct_plan(query, catalog, payloads=context.payloads, subfolder_resolver=subfolder_resolver)
    return plan if plan is not None else context
