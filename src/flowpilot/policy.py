from .models import Action


def review_arguments(action):
    """Show user intent and exact lifecycle targets, excluding internal wrappers."""
    arguments = {key: value for key, value in action.args.items() if not key.startswith("_")}
    if "_lifecycle" in action.args:
        binding = action.args["_lifecycle"]
        arguments["selected_applications"] = [app.name for app in binding["_apps"]]
        arguments["windows"] = [dict(window) for window in binding["windows"]]
        arguments["processes"] = [dict(process) for process in binding["processes"]]
    return arguments


def review_text(action):
    """Describe the real proposed effect without exposing internal binding JSON."""
    if action.kind == "click":
        name = action.args.get("name") or action.args.get("label")
        title = action.args.get("_title")
        if name and title:
            return f"Click {name!r} in {title!r}."
    if action.kind in ("type_text", "browser_fill", "send_message") and "text" in action.args:
        return action.description + "\n\n" + action.args["text"]
    details = review_arguments(action)
    lines = [action.description]
    if "_lifecycle" in action.args:
        lines.extend(f"Window: {w.get('title', '')} · PID {w.get('pid', '')}" for w in details.get("windows", []))
    for key in ("path", "source", "destination", "url"):
        if key in details:
            lines.append(key.capitalize() + ": " + str(details[key]))
    return "\n".join(lines)


def confirmation_reason(action: Action) -> str | None:
    if action.kind == "web_search" and action.args.get("_literal_query"):
        return "Send this exact supplied query to the search provider in the selected browser?"
    if action.kind == "close_window" and (
        action.args.get("_clean_close") or action.args.get("_already_closed")
    ):
        return None
    if action.kind == "type_text" and action.args.get("_auto_input_empty"):
        return None
    if action.kind == "click" and action.args.get("_navigation_select"):
        return None
    if (action.kind == "select" and action.args.get("_uia_bound")
        and action.args.get("_navigation_select") is True):
        return None
    if action.kind == "keys" and action.args.get("_safe_keys"):
        return None
    if action.kind == "mkdir" and action.args.get("_outside_roots"):
        return "Create this folder outside your default user folders?"
    if action.kind == "open_app" and action.args.get("_ambiguous"):
        return "Several installed applications match. Open this exact selected application?"
    reasons = {
        "invoke": "Invoke this exact control? Its application effect may be sensitive.",
        "activate": "Activate this exact item? Selection alone does not activate it.",
        "select": "Select this exact item in the bound application?",
        "set_value": "Set this exact field to the supplied value?",
        "set_toggle": "Change this control to the requested state?",
        "expand": "Expand this exact control?",
        "collapse": "Collapse this exact control?",
        "delete": "Move this exact file or folder to the Recycle Bin?",
        "move": "Move this file or folder?",
        "rename": "Rename this file or folder?",
        "close_window": "Close this window? Unsaved changes may require a separate Windows prompt.",
        "quit_app": "Gracefully close the exact selected app's bound windows and verify process exit? Unsaved prompts remain for your review.",
        "click": "Click this control? It may submit, purchase, delete, or change settings.",
        "keys": "Send these keys to the target window?",
        "type_text": "Enter this text into the target window?",
        "clear_text": "Clear all text in the target editor?",
        "mouse_click": "Click this screen coordinate?",
        "visual_click": "Click this exact visually located target? Review its application and effect before input.",
        "browser_click": "Click this browser element? It may perform an external action.",
        "browser_fill": "Fill this browser field?",
        "browser_result": "Navigate to this exact current link in the selected browser? Review the destination before continuing.",
        "save_document": "Save this document at this exact path?",
        "send_message": "Send this exact message from the bound composer in this application?",
    }
    return reasons.get(action.kind)
