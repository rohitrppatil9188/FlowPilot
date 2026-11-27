"""Discover typed exact argument values; never parse app task sequences."""

import itertools
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .capabilities import ARGUMENT_SCHEMAS
from .models import AutomationError, Intent

_CHORD = re.compile(r"\b(?:ctrl|control|alt|shift)(?:\s*\+\s*(?:[a-z0-9]+)){1,4}\b", re.I)


@dataclass(frozen=True)
class Value:
    value: object
    start: int = -1
    end: int = -1


def chords(text):
    for match in _CHORD.finditer(text):
        keys = [key.strip().casefold().replace("control", "ctrl") for key in match.group().split("+")]
        if (2 <= len(keys) <= 5 and len(keys) == len(set(keys))
            and all(key in ("ctrl", "alt", "shift") for key in keys[:-1])
            and not keys[-1].startswith("win") and keys[-1] not in ("delete", "ctrl", "alt", "shift")
            and not (keys == ["ctrl", "esc"])):
            yield Value(keys, match.start(), match.end())


_FOLDER_STOPWORDS = frozenset({
    "a", "an", "the", "in", "on", "to", "for", "of", "and", "or", "with", "from",
    "open", "go", "show", "folder", "file", "drive", "window", "app", "tab", "it", "this", "that",
})


def _current_shell_folder_children(observation, public_text, source_range=None):
    """Discover real child folders of the currently open Explorer window matching the active goal span."""
    from .navigation import resolve_folder

    if not observation.foreground:
        return []
    shell_win = next(
        (
            w
            for w in getattr(observation, "windows", ())
            if w.get("hwnd") == observation.foreground and w.get("shell_folder") is True and w.get("folder_path")
        ),
        None,
    )
    if shell_win is None:
        return []
    try:
        current = resolve_folder(shell_win["folder_path"])
    except AutomationError:
        return []
    scoped_text = public_text[source_range[0]:source_range[1]] if source_range is not None else public_text
    norm_goal = " " + " ".join(re.findall(r"\w+", scoped_text.casefold())) + " "
    if not norm_goal.strip():
        return []
    matches = []
    try:
        with os.scandir(current) as entries:
            for count, entry in enumerate(entries):
                if count >= 250:
                    break
                name = entry.name
                if not name or name.startswith((".", "$")) or name.casefold() == "system volume information":
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                norm_name = " ".join(re.findall(r"\w+", name.casefold()))
                if not norm_name or norm_name in _FOLDER_STOPWORDS:
                    continue
                exact = f" {norm_name} " in norm_goal
                tokens = [tok for tok in norm_name.split() if tok not in _FOLDER_STOPWORDS]
                token_hit = bool(len(tokens) >= 1 and all(f" {tok} " in norm_goal for tok in tokens))
                if exact or token_hit:
                    child = Path(entry.path)
                    matches.append((not exact, -len(norm_name), str(child)))
    except OSError:
        return []
    matches.sort()
    return [Value(path) for _, _, path in matches[:4]]


def argument_intents(context, observation, backend, quoted_spans, excluded_literals=(), *, source_range=None):
    """Bound domain cross-products. The selector still decides which operation.

    Quoted bodies are opaque: prose/numbers/chords inside one literal never
    create separate arguments. Source spans point to original, unmodified text.
    """
    from .native import SETTINGS

    domains = {domain: [] for schema in ARGUMENT_SCHEMAS.values() for domain in schema.values()}
    masked = list(context.command)
    for start, end, payload in quoted_spans:
        masked[start:end] = " " * (end - start)
        literal = Value(payload, start + 1, end - 1)
        if re.match(r"^(?:[a-zA-Z]:[\\/]|/)", payload):
            domains["path"].append(literal)
        elif re.match(r"^https?://", payload):
            domains["url"].append(literal)
        elif payload and payload not in excluded_literals:
            domains["query"].append(literal)
    public = "".join(masked)
    for match in re.finditer(r"https?://[^\s<>\"'\[\]]+", public):
        value = match.group().rstrip(".,;:!?)")
        domains["url"].append(Value(value, match.start(), match.start() + len(value)))
    for match in re.finditer(r"(?<![\w./\\:])-?\d+(?:\.\d+)?(?![\w/\\:]|\.\d)", public):
        number = float(match.group())
        number = int(number) if number.is_integer() else number
        value = Value(number, match.start(), match.end())
        if 0 <= number <= 100:
            domains["percentage"].append(value)
        if 0 <= number <= 5:
            domains["seconds"].append(value)
    for match in re.finditer(r"\b(true|false)\b", public, re.I):
        domains["boolean"].append(Value(match.group().casefold() == "true", match.start(), match.end()))
    aliases = getattr(getattr(backend, "boundary", None), "aliases", None)
    aliases = aliases if aliases is not None else dict.fromkeys(("desktop", "documents", "downloads", "pictures"))
    for domain, names in (("folder", aliases), ("settings_page", SETTINGS), ("shell_location", ("this pc",))):
        for name in names:
            match = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", public, re.I)
            if match:
                domains[domain].append(Value(name, match.start(), match.end()))
    from .task_state import Requirement, classify

    # A save/new-file argument is a file role, irrespective of its extension.
    file_spans = []
    masked_goal = list(public)
    for match in re.finditer(r"\b(?:and(?:\s+then)?|then)\b|[;\n]", public, re.I):
        masked_goal[match.start():match.end()] = "\x00" * (match.end() - match.start())
    cuts = list(re.finditer(r"\x00+", "".join(masked_goal)))
    for start, end in zip([0, *(m.end() for m in cuts)], [*(m.start() for m in cuts), len(context.command)]):
        item = Requirement("argument", context.command[start:end].strip(), start, end)
        classify(item)
        if item.kind in ("saved_file", "new_file"):
            file_spans.append((start, end))
    domains["path"] = domains["path"][:4]
    domains["directory_path"] = [value for value in domains["path"]
                                 if not any(start <= value.start < end for start, end in file_spans)]
    explorer_children = _current_shell_folder_children(observation, public, source_range=source_range)
    domains["folder"] = domains["directory_path"] + explorer_children + domains["folder"]
    if observation.foreground and observation.browser.get("mode") != "managed":
        domains["chord"].extend(chords(public))
        for control in observation.controls:
            if control.get("enabled", True):
                domains["chord"].extend(Value(value.value) for value in chords(control.get("accelerator", "")))
    for kind, schema in ARGUMENT_SCHEMAS.items():
        fields = tuple(schema)
        values = [domains[domain][:6] for domain in schema.values()]
        for combination in itertools.product(*values):
            if source_range is not None and any(value.start >= 0 and not (
                    source_range[0] <= value.start < source_range[1]) for value in combination):
                continue
            if len(combination) == 2 and combination[0].value == combination[1].value:
                continue
            args = {key: value.value for key, value in zip(fields, combination)}
            args["_argument_sources"] = {key: (value.start, value.end) for key, value in zip(fields, combination)
                                          if value.start >= 0}
            if kind == "web_search":
                args["_literal_query"] = True
            yield Intent(kind, args)
