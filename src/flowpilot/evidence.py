"""Bounded visible-label evidence, ranked locally before request redaction.

Bindings and verified results are relevance hints only. They never manufacture
current controls: every serialized desktop item comes from this observation.
"""

import json
import re
from collections.abc import Mapping

CONTROL_FIELDS = (
    "name", "label", "type", "role", "runtime_id", "rect", "enabled",
    "selected", "checked", "expanded", "pressed", "current_page", "element", "href", "patterns", "accelerator",
)
LANDMARK_FIELDS = ("name", "type", "role", "heading_level", "runtime_id")
WINDOW_FIELDS = ("hwnd", "title", "pid", "process", "class_name")
BROWSER_FIELDS = ("url", "title", "context", "mode", "context_id", "page_id", "tab_id")
STOP_WORDS = frozenset(("the", "and", "with", "into", "from", "this", "that", "text", "quoted", "user"))


def copy_values(value):
    """Copy request data without retaining mutable observation/action references."""
    if isinstance(value, Mapping):
        return {key: copy_values(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [copy_values(item) for item in value]
    return value


def visible_fields(item, fields):
    if not isinstance(item, Mapping):
        return {}
    result = {}
    for key in fields:
        value = item.get(key)
        if isinstance(value, str):
            # Known echoes must be redacted before any clipping of their prefix.
            result[key] = value
        elif isinstance(value, (bool, int, float)):
            result[key] = value
        elif key == "tab_id" and isinstance(value, (tuple, list)):
            # Public UIA identity only: never clip into a different partial token.
            if 0 < len(value) <= 16 and all(isinstance(v, int) and not isinstance(v, bool) for v in value):
                result[key] = list(value)
        elif key == "patterns" and isinstance(value, (tuple, list)):
            result[key] = [v for v in value[:8] if isinstance(v, str) and len(v) < 32]
        elif key in ("runtime_id", "rect") and isinstance(value, (tuple, list)):
            result[key] = [v for v in value[:16] if isinstance(v, int) and not isinstance(v, bool)]
    return result


def bindings(args):
    """Inspect binding metadata locally; never send wrappers or signatures."""
    yield args
    for key in ("_editor", "_send_button", "_keys_control", "control"):
        if isinstance(args.get(key), Mapping):
            yield args[key]


def words(text):
    return set(re.findall(r"\w+", str(text).casefold())) - STOP_WORDS


def labels(item):
    return " ".join(str(item.get(key, "")) for key in ("name", "label", "title"))


def goal_desktop(observation, candidates, goal, history):
    """Consume the complete observation and retain affirmative and conflicting labels.

    Match known literals before they are redacted. Selection state never changes
    rank, so a contradictory current label is retained just like confirming data.
    """
    targets = {action.target_hwnd for action in candidates if action.target_hwnd}
    if observation.foreground:
        targets.add(observation.foreground)
    bound_ids, payloads, candidate_words = set(), set(), set()
    for action in candidates:
        for binding in bindings(action.args):
            rid = tuple(binding.get("runtime_id", ()))
            if rid:
                bound_ids.add(rid)
            candidate_words.update(words(labels(binding)))
        payloads.update(p for p in action.args.get("_goal_payloads", ()) if isinstance(p, str) and p)
        payloads.update(local_payloads(action.args))
    recent_words = set()
    for record in [r for r in history if isinstance(r, Mapping) and r.get("verified") is True][-8:]:
        args = record.get("args", {})
        if isinstance(args, Mapping):
            recent_words.update(words(labels(args)))
            payloads.update(p for p in args.get("_goal_payloads", ()) if isinstance(p, str) and p)
            payloads.update(local_payloads(args))
        recent_words.update(words(record.get("detail", "")))
    goal_words = words(goal)

    def relevance(item):
        text = labels(item).casefold()
        tokens = words(text)
        return (
            tuple(item.get("runtime_id", ())) in bound_ids,
            any(payload.casefold() in text for payload in payloads),
            len(tokens & goal_words),
            len(tokens & recent_words),
            len(tokens & candidate_words),
        )

    def ranked(items, fields, score, maximum):
        current = [item for item in items if isinstance(item, Mapping)]
        return [visible_fields(item, fields) for item in sorted(current, key=score, reverse=True)[:maximum]]

    desktop = {
        "foreground": observation.foreground,
        "title": observation.title,
        "windows": ranked(observation.windows, WINDOW_FIELDS, lambda w: (w.get("hwnd") == observation.foreground, w.get("hwnd") in targets, relevance(w)), 15),
        "controls": ranked(observation.controls, CONTROL_FIELDS, relevance, 40),
        "landmarks": ranked(getattr(observation, "landmarks", ()), LANDMARK_FIELDS, relevance, 20),
        "notes": [note for note in observation.notes[:8] if isinstance(note, str)],
    }
    counts = {
        "windows_observed": len(observation.windows),
        "controls_observed": len(observation.controls),
        "landmarks_observed": len(getattr(observation, "landmarks", ())),
    }
    if observation.browser:
        browser = visible_fields(observation.browser, BROWSER_FIELDS)
        browser["controls"] = ranked(observation.browser.get("controls", ()), CONTROL_FIELDS, relevance, 40)
        desktop["managed_browser"] = browser
        counts["browser_controls_observed"] = len(observation.browser.get("controls", ()))
    desktop["evidence_counts"] = counts
    return desktop


def local_payloads(args):
    """Known user text is a local matching signal, never outgoing field evidence."""
    for key, value in args.items():
        if key == "text" and isinstance(value, str) and value:
            yield value
        elif isinstance(value, Mapping):
            yield from local_payloads(value)
        elif isinstance(value, (tuple, list)):
            for item in value:
                if isinstance(item, Mapping):
                    yield from local_payloads(item)


def clip_metadata(value, key="", *, preserve_keys=("goal",)):
    """Clip already-redacted metadata, preserving the supplied goal verbatim."""
    if isinstance(value, str):
        if key in preserve_keys:
            return value
        return value[:1000 if key == "detail" else 400 if key == "description" else 320 if key in ("url", "href") else 160]
    if isinstance(value, Mapping):
        return {k: clip_metadata(item, k, preserve_keys=preserve_keys) for k, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clip_metadata(item, key, preserve_keys=preserve_keys) for item in value]
    return value


def bound_goal_state(state, maximum=7500):
    """Trim ranked tails, retaining current evidence ahead of prior results.

    Counts disclose loss of coverage without logging private labels. The builder
    has bounded scalar metadata; this budget covers state, not Choice criteria.
    """
    result = clip_metadata(state)
    desktop = result["desktop"]
    history = result.get("history", [])
    counts = desktop["evidence_counts"]
    counts["history_observed"] = len(history)
    history[:] = history[-8:]

    def update_counts():
        counts["windows_retained"] = len(desktop["windows"])
        counts["controls_retained"] = len(desktop["controls"])
        counts["landmarks_retained"] = len(desktop.get("landmarks", []))
        counts["history_retained"] = len(history)
        if "managed_browser" in desktop:
            counts["browser_controls_retained"] = len(desktop["managed_browser"]["controls"])

    update_counts()
    while len(json.dumps(result, ensure_ascii=False)) > maximum:
        native = desktop["controls"]
        browser = desktop.get("managed_browser", {}).get("controls", [])
        landmarks = desktop.get("landmarks", [])
        # Keep history as chronology, never as replacement for absent current UI.
        if len(history) > 1:
            history.pop(0)
        elif len(desktop["windows"]) > 1:
            desktop["windows"].pop()
        elif len(native) > 1 or len(browser) > 1 or len(landmarks) > 1:
            # Both lists are relevance sorted; share space across observed layers.
            choices = [items for items in (native, browser, landmarks) if len(items) > 1]
            max(choices, key=lambda items: len(json.dumps(items, ensure_ascii=False))).pop()
        elif desktop["notes"]:
            desktop["notes"].pop()
        elif history:
            history.pop(0)
        else:
            # Never silently truncate an arbitrarily long goal into a new intent.
            raise ValueError("Goal selection state exceeds the bounded evidence budget.")
        update_counts()
    return result
