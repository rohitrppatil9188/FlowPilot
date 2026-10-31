"""Rank visible action labels locally before bounding a perception snapshot."""

import re
import unicodedata


def actionable_controls(controls):
    """Keep the real action instead of an identical inert wrapper around it."""
    by_id = {tuple(c.get("runtime_id", ())): c for c in controls if c.get("runtime_id")}
    wrappers = set()

    def words(name):
        return tuple(re.findall(r"\w+", unicodedata.normalize("NFKC", name).casefold()))

    for child in controls:
        if child.get("type") not in ("Button", "Hyperlink", "MenuItem"):
            continue
        parent_id = tuple(child.get("parent_runtime_id", ()))
        parent = by_id.get(parent_id)
        if (parent and parent.get("type") in ("ListItem", "DataItem", "TreeItem")
                and "selected" not in parent and not parent.get("invokable")
                and words(child.get("name", "")) and words(child["name"]) == words(parent.get("name", ""))):
            wrappers.add(parent_id)
    return [c for c in controls if tuple(c.get("runtime_id", ())) not in wrappers]


def relevant_first(controls, query, limit=80):
    tokens = set(re.findall(r"\w+", str(query).casefold()))

    def rank(control):
        words = set(re.findall(r"\w+", str(control.get("name", "")).casefold()))
        return (-len(tokens & words), not bool(control.get("selected")), not bool(control.get("checked")))

    return sorted(controls, key=rank)[:limit] if tokens else controls[:limit]
