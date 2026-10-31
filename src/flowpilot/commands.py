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
                          "browse", "web_search", "scroll",
                          "browser_click", "browser_fill", "browser_result"})
_APP_RESOLVING = frozenset({"open_app", "quit_app", "close_window", "focus_window",
                            "minimize_window", "maximize_window", "restore_window"})


def _parsed_steps(command):
    from .parser import CommandParser, ParseError

    try:
        plan = CommandParser().parse(command)
    except (ParseError, ValueError):
        return None
    return plan.steps


def _directable(step, catalog):
    if step.kind not in DIRECT_KINDS:
        return False
    if step.kind in _APP_RESOLVING:
        name = step.args.get("app") if "app" in step.args else step.args.get("target")
        if len(catalog.exact(name or "")) != 1:
            return False
    return True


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
    for part in parts:
        try:
            steps = CommandParser().parse(part).steps
        except (ParseError, ValueError, AutomationError):
            break
        if not steps or not all(_directable(step, catalog) for step in steps):
            break
        prefix.extend(steps)
    if not prefix or len(prefix) == len(parts):
        return None
    return Plan(context.command, tuple(prefix))


def prepare_command(text):
    context = GoalContext.from_text(text)
    if re.match(r"^resume\b", text.strip(), re.I):
        raise AutomationError("Legacy resume is unavailable in dynamic mode. Describe the remaining goal; completed inputs are never replayed automatically.")
    return context


def _direct_plan(command, catalog):
    """Parse an exact locally verifiable command, or return None for the planner."""
    steps = _parsed_steps(command)
    if not steps or not all(_directable(step, catalog) for step in steps):
        return None
    return Plan(command, tuple(steps))


def resolve_command(context, catalog):
    """A bare discovered app name needs no task plan or model decision."""
    if not isinstance(context, GoalContext) or context.payloads:
        return context
    query = context.command.strip().rstrip(".!?").strip()
    if len(query) <= 200 and len(query.split()) <= 6:
        matches = catalog.exact(query)
        if not matches:
            from .task_state import TaskProgress

            requirements = TaskProgress.from_goal(context).requirements
            if len(requirements) == 1 and requirements[0].kind == "open_app":
                matches = catalog.exact(requirements[0].expected)
        if len(matches) == 1:
            selected = matches[0]
            return Plan(context.command, (Intent("open_app", {"app": selected.name, "_catalog_id": selected.id}),))
    plan = _direct_plan(query, catalog)
    return plan if plan is not None else context
