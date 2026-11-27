"""Discover available actions from real app/window/control state, without task recipes."""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace

from .capabilities import CAPABILITIES
from .models import Action, AutomationError, Cancelled, Intent

MAX_CANDIDATES = 200
MAX_APPS = 60

def _quoted(command):
    payloads, public, normalized, spans = [], [], [], []
    start, opening, closing, last = 0, "", "", 0
    for index, char in enumerate(command):
        if opening:
            if char != closing:
                continue
            if opening == "'" and index + 1 < len(command) and command[index + 1].isalnum():
                continue
            payload = command[start + 1 : index]
            payloads.append(payload)
            public.extend([command[last:start], f"[quoted text {len(payloads)}]"])
            normalized.extend([command[last:start], '"' + payload + '"'])
            spans.append((start, index + 1, payload))
            last, opening = index + 1, ""
        elif char in ('"', "“", "‘", "'"):
            if char in ("‘", "'") and index > 0 and command[index - 1].isalnum():
                continue  # Ordinary apostrophes are not payload delimiters.
            opening, closing, start = char, {"“": "”", "‘": "’"}.get(char, char), index
        elif char in ("”", "’"):
            if char == "’" and index > 0 and command[index - 1].isalnum():
                continue
            raise AutomationError("Literal text has an unmatched quote; use balanced quotation marks.")
    if opening:
        raise AutomationError("Literal text has an unclosed quote; use balanced quotation marks.")
    public.append(command[last:])
    normalized.append(command[last:])
    return tuple(payloads), "".join(public), "".join(normalized), tuple(spans)


@dataclass(frozen=True)
class GoalContext:
    command: str
    payloads: tuple[str, ...]
    public_goal: str

    @classmethod
    def from_text(cls, command):
        if not isinstance(command, str) or not command.strip() or not 1 <= len(command) <= 4000:
            raise AutomationError("Enter a goal between 1 and 4000 characters.")
        payloads, public, _, _ = _quoted(command)
        return cls(command, payloads, public)


def _normalize(value):
    return re.sub(r"[^\w+#]+", " ", unicodedata.normalize("NFKC", value).casefold()).strip()


def _mentioned(phrase, text):
    phrase = _normalize(phrase)
    return bool(phrase and " " + phrase + " " in " " + _normalize(text) + " ")


def scoped_apps(context, entries, progress=None):
    """Resolve application context from ordered request spans, never app recipes."""
    requirements = getattr(progress, "requirements", ())
    if requirements:
        current = next((i for i, item in enumerate(requirements) if not item.verified), len(requirements) - 1)
        for item in reversed(requirements[:current + 1]):
            label = item.binding.get("requested_app")
            if not label and item.kind in ("open_app", "focus_window"):
                label = item.expected
            if label:
                matches = [entry for entry in entries if any(
                    _normalize(label) == _normalize(name) for name in (entry.name, *entry.aliases))]
                if matches:
                    return tuple(matches)
                # An explicit app label cannot inherit a different, earlier app.
                return ()
        # An unqualified current UI step must not inherit an app mentioned later.
        return ()
    return tuple(entry for entry in entries if any(
        _mentioned(label, context.public_goal) or any(_normalize(p) == _normalize(label) for p in context.payloads)
        for label in (entry.name, *entry.aliases)))


def _redact(value, context):
    from .privacy import replace_casefold

    for index, payload in sorted(enumerate(context.payloads, 1), key=lambda item: -len(item[1])):
        if payload:
            for form in {payload, repr(payload)[1:-1], json.dumps(payload, ensure_ascii=False)[1:-1]}:
                value = replace_casefold(value, form, f"[quoted text {index}]")
    return value


def _freeze(value):
    if isinstance(value, Mapping):
        return tuple(sorted((str(key), _freeze(item)) for key, item in value.items()))
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return (type(value).__name__, repr(value))


_ACTIONABLE_CONTROL_TYPES = frozenset({
    "Button", "MenuItem", "ListItem", "Edit", "ComboBox", "TabItem",
    "RadioButton", "CheckBox", "TreeItem", "Hyperlink", "ToggleButton", "DataItem",
})


def _stem_tokens(text):
    return {t[:-1] if len(t) > 3 and t.endswith("s") else t for t in text.split()}


def _control_relevance(control, public_goal, current=None):
    """Rank controls matching the active target/label/tokens first so long lists never truncate the target."""
    name = _normalize(control.get("name", ""))
    if not name:
        return (3, 0, 0)
    expected = _normalize(str(getattr(current, "expected", "") or ""))
    req_label = _normalize(str((getattr(current, "binding", None) or {}).get("requested_label", "") or ""))
    norm_goal = _normalize(public_goal)
    name_tokens = set(name.split())
    name_stems = _stem_tokens(name)
    if expected and (name == expected or f" {expected} " in f" {name} "):
        return (0, -len(expected.split()), len(name))
    if expected:
        exp_tokens = set(expected.split())
        if exp_tokens and exp_tokens.issubset(name_tokens):
            return (0, -len(exp_tokens), len(name))
        overlap = len(exp_tokens & name_tokens)
        if overlap:
            return (1, -overlap, len(name))
    # For setting_value steps (e.g. "Change the model to GPT 5.4"), keep searchable picker inputs
    # like "Search models" in Tier 0 so Jev always sees the filter box in controls[:20].
    if getattr(current, "kind", None) == "setting_value" and control.get("type") in ("Edit", "ComboBox"):
        goal_stems = _stem_tokens(norm_goal) | _stem_tokens(req_label)
        if ({"search", "filter"} & name_tokens) or (name_stems & goal_stems):
            return (0, -1, len(name))
    if req_label and (name == req_label or f" {req_label} " in f" {name} "):
        return (1, -len(req_label.split()), len(name))
    if _mentioned(control.get("name", ""), public_goal):
        return (1, -len(name.split()), len(name))
    goal_stems = _stem_tokens(norm_goal)
    shared = len(goal_stems & name_stems)
    if shared:
        return (2, -shared, len(name))
    return (3, 0, 0)


def _unquoted_field_values(context, current=None):
    """Extract explicit unquoted search/field values for Jev-only mode."""
    values = []
    # If active step is a setting_value (e.g. "Change the model to GPT 5.4"), allow filtering
    # searchable dropdown boxes (like OpenCode's model search input) with the requested value,
    # even if another step in the same command has quoted payloads.
    if (
        current is not None
        and getattr(current, "kind", None) == "setting_value"
        and isinstance(getattr(current, "expected", None), str)
    ):
        expected = current.expected.strip()
        if 1 <= len(expected) <= 120 and expected not in context.payloads:
            values.append(expected)
    if context.payloads:
        return tuple(values[:3])
    text = (getattr(current, "text", None) or context.public_goal or "").strip().rstrip(".!?")
    if text:
        # Truncate trailing multi-step clauses if current requirement wasn't already split.
        text = re.split(r"\s+(?:and\s+then|and|then)\s+|[,;]", text, maxsplit=1, flags=re.I)[0].strip()
        for pattern in (
            r"\bfill\s+(?:the\s+)?[^,;]+?\s+with\s+(.+?)$",
            r"\b(?:type|write|enter)\s+(.+?)\s+(?:in|into)\s+(?:the\s+)?[^,;]+?(?:\s+(?:field|box|bar|input|search|editor))?$",
            r"\b(?:search(?:\s+for)?|find)\s+(?:the\s+)?(.+?)(?:\s+(?:in|on)\s+(?:the\s+)?[^,;]+)?$",
        ):
            m = re.search(pattern, text, re.I)
            if m:
                candidate = m.group(1).strip(" \"'.,!?")
                if 1 <= len(candidate) <= 120 and candidate not in values:
                    values.append(candidate)
                break
    return tuple(values[:3])


class GoalCandidates:
    def __init__(self, backend, planner=None):
        self.backend, self.planner = backend, planner
        self.errors = ()
        self.cancel = None
        self.expand_controls = False
        self.filtered_controls = 0
        self.requested_step = None
        self.completion_verified = False
        self.completion_claimed = False
        self.remaining = ()
        self.progress = None
        self.required_action = None

    def _check_cancel(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled("Goal candidate generation was cancelled.")

    def generate(self, context, observation, history=()):
        self._check_cancel()
        if not isinstance(context, GoalContext):
            raise AutomationError("Goal candidates require a validated GoalContext.")
        catalog = getattr(self.backend, "apps", None)
        entries = tuple(catalog.snapshot()) if catalog is not None else ()
        self._check_cancel()
        self.requested_step = None
        self.completion_verified = False
        self.completion_claimed = False
        self.required_action = None
        if self.planner is not None:
            choice = self.planner.plan(context, observation, entries, list(history), self.cancel)
            self._check_cancel()
            self.requested_step = choice.intent
            self.remaining = tuple(choice.remaining)
            self.completion_claimed = choice.complete
            if self.progress is not None:
                self.progress.retain_remaining(self.remaining)
            # A planner completion is a proposal. The runner owns the proof.
            self.completion_verified = bool(choice.complete and self.progress is not None
                                            and self.progress.completion_status() == "complete")
            self.errors = ()
            return choice.bind(self.backend)
        actions, seen, errors, app_bindings = [], set(), [], {}
        readonly_inputs = bool(getattr(self.backend, "candidate_inputs_read_only", False))

        allowed_texts = set(context.payloads) | set(_unquoted_field_values(context, getattr(self.progress, "requirements", None) and next((r for r in self.progress.requirements if not r.verified), None)))

        def bind(intent, state=observation, accept=None):
            self._check_cancel()
            if len(actions) >= MAX_CANDIDATES or intent.kind in ("keys", "type_text", "fill_field") and not readonly_inputs:
                return
            capability = CAPABILITIES.get(intent.kind)
            expected = capability.actions if capability else (intent.kind,)
            try:
                if intent.kind == "open_app":
                    key = _freeze(intent.args)
                    if key not in app_bindings:
                        app_bindings[key] = tuple(self.backend.candidates(intent, state))
                    available = app_bindings[key]
                else:
                    available = self.backend.candidates(intent, state)
            except Cancelled:
                raise
            except (AutomationError, PermissionError, FileNotFoundError, NotADirectoryError, FileExistsError) as exc:
                errors.append(_redact(f"{intent.kind}: {exc}", context))
                return
            for action in available:
                self._check_cancel()
                if len(actions) >= MAX_CANDIDATES:
                    break
                if not isinstance(action, Action) or action.kind not in expected or accept and not accept(action):
                    continue
                arguments = {**action.args, "_goal_payloads": context.payloads}
                if action.kind in ("type_text", "browser_fill", "set_value"):
                    text_val = arguments.get("text")
                    if text_val not in allowed_texts:
                        continue
                    if text_val in context.payloads:
                        arguments["_payload_index"] = context.payloads.index(text_val) + 1
                key = (action.kind, _freeze(arguments), action.target_hwnd)
                if action.kind in ("type_text", "browser_fill", "set_value"):
                    editor = arguments.get("_editor", arguments.get("control", {}))
                    if editor.get("runtime_id"):
                        key = ("set_value", action.target_hwnd, tuple(editor["runtime_id"]), arguments.get("text"))
                if action.kind == "open_app":
                    key = ("open_app", arguments.get("_app_id"))
                if key in seen:
                    continue
                seen.add(key)
                actions.append(replace(action, id=f"g{len(actions)}", args=arguments,
                                       description=_redact(action.description, context)))

        named_entries = scoped_apps(context, entries, self.progress)
        named_ids = {entry.id for entry in named_entries}
        current = next((item for item in getattr(self.progress, "requirements", ()) if not item.verified), None)
        missing_requested_app = current is not None and current.kind == "open_app" and not named_entries

        def rank_app(entry):
            self._check_cancel()
            named = entry.id in named_ids
            return (not named, _normalize(entry.name), entry.id)

        ranked = sorted((rank_app(entry), entry) for entry in entries)[:MAX_APPS]
        named = any(not rank[0] for rank, _ in ranked)
        for rank, entry in ranked:
            if not missing_requested_app and (not rank[0] or not named
                    and not (observation.controls or observation.browser.get("controls"))):
                bind(Intent("open_app", {"app": entry.name}),
                     accept=lambda a, app_id=entry.id: a.args.get("_app_id") == app_id)

        from .arguments import argument_intents

        parameters = {p for p in context.payloads if any(_normalize(p) == _normalize(c.get("name", ""))
                                                       for c in observation.controls + observation.browser.get("controls", []))
                      or any(_normalize(p) == _normalize(label) for entry in entries for label in (entry.name, *entry.aliases))}
        source_range = (current.start, current.end) if current is not None else None
        for intent in argument_intents(context, observation, self.backend, _quoted(context.command)[3], parameters,
                                       source_range=source_range):
            bind(intent)
        managed = observation.browser.get("mode") == "managed"
        controls = [] if managed else observation.controls
        self.filtered_controls = 0
        if history and not self.expand_controls:
            previous = history[-1]
            if (previous.get("verified") is True
                    and previous.get("kind") in ("click", "keys", "invoke", "expand")
                    and previous.get("_foreground_before") == observation.foreground):
                before = {tuple(rid) for rid in previous.get("_control_ids_before", ())}
                revealed = [c for c in controls if tuple(c.get("runtime_id", ())) not in before and not c.get("window_chrome")]
                has_actionable = any(
                    c.get("enabled", True) and (c.get("patterns") or c.get("type") in _ACTIONABLE_CONTROL_TYPES)
                    for c in revealed
                )
                if before and has_actionable:
                    self.filtered_controls = len(controls) - len(revealed)
                    controls = revealed
        unquoted = _unquoted_field_values(context, current)
        public_filters = (
            {current.expected.strip()}
            if (
                current is not None
                and getattr(current, "kind", None) == "setting_value"
                and isinstance(getattr(current, "expected", None), str)
                and current.expected.strip() not in context.payloads
            )
            else set()
        )
        payloads = [p for p in context.payloads if p and p not in parameters] + [
            val for val in unquoted if val and val not in parameters and val not in context.payloads
        ]
        if managed and observation.browser.get("controls"):
            self.backend.browser.begin_candidates()
            for control in observation.browser["controls"]:
                if not control.get("name") or not control.get("enabled", True):
                    continue
                base = {"label": control["name"], "_append_bindings": True}
                if control.get("role") in ("textbox", "combobox"):
                    for payload in payloads:
                        extra = {"_public_filter": True} if payload in public_filters else {}
                        bind(Intent("browser_fill", {**base, "text": payload, **extra}))
                else:
                    bind(Intent("browser_click", base))
        controls = sorted(controls, key=lambda c: _control_relevance(c, context.public_goal, current))
        for control in controls:
            if not observation.foreground or not control.get("runtime_id") or not control.get("enabled", True):
                continue
            rid = tuple(control["runtime_id"])
            if observation.uia_generation and control.get("patterns"):
                for operation in control["patterns"]:
                    base = {"runtime_id": list(rid)}
                    if operation == "set_value":
                        for payload in payloads:
                            extra = {"_public_filter": True} if payload in public_filters else {}
                            bind(Intent(operation, {**base, "text": payload, **extra}))
                    elif operation == "set_toggle":
                        if control.get("checked") in (0, 1):
                            for state in (False, True):
                                bind(Intent(operation, {**base, "state": state}))
                    elif operation == "scroll_container":
                        for amount in (3, -3):
                            bind(Intent(operation, {**base, "amount": amount}))
                    elif operation in ("invoke", "select", "activate", "expand", "collapse"):
                        bind(Intent(operation, base))
                continue
            if not control.get("name"):
                continue
            def exact(action, expected_rid=rid):
                metadata = action.args.get("_editor", action.args)
                return action.target_hwnd == observation.foreground and tuple(metadata.get("runtime_id", ())) == expected_rid
            if control.get("type") in ("Edit", "ComboBox"):
                for payload in payloads:
                    extra = {"_public_filter": True} if payload in public_filters else {}
                    bind(Intent("fill_field", {"label": control["name"], "text": payload, **extra}), accept=exact)
            else:
                bind(Intent("click", {"label": control["name"]}), accept=exact)
        if observation.foreground and not managed:
            for payload in payloads:
                extra = {"_public_filter": True} if payload in public_filters else {}
                bind(Intent("type_text", {"text": payload, **extra}), accept=lambda a: a.target_hwnd == observation.foreground)
            for amount in (3, -3):
                bind(Intent("scroll", {"amount": amount}), accept=lambda a: a.target_hwnd == observation.foreground)
        for window in observation.windows:
            if not window.get("hwnd") or not window.get("title"):
                continue
            state = replace(observation, foreground=window["hwnd"], title=window["title"], windows=[window])
            for kind in ("focus_window", "minimize_window", "maximize_window", "restore_window", "close_window"):
                bind(Intent(kind, {"target": window["title"].casefold()}), state,
                     accept=lambda a, hwnd=window["hwnd"]: a.target_hwnd == hwnd)
        if not observation.foreground and named_entries:
            from .native import window_matches_app

            matches = {window["hwnd"] for window in observation.windows
                       if not window.get("cloaked") and any(window_matches_app(entry, window) for entry in named_entries)}
            focuses = [action for action in actions if action.kind == "focus_window" and action.target_hwnd in matches]
            if len(matches) == len(focuses) == 1:
                self.required_action = focuses[0]
        self.errors = tuple(errors)
        return actions
