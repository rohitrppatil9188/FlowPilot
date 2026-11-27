"""Original requirements and registered outcome readers, separate from model done.

These predicates verify effects; they never generate an execution sequence.
Uninterpreted source spans remain visible and cannot silently become complete.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import AutomationError

REQUIREMENT_KINDS = frozenset((
    "unresolved", "visit", "select", "activate", "invoke", "open_app", "open_path",
    "focus_window", "maximize_window", "minimize_window", "restore_window", "close_window",
    "quit_app", "folder_exists", "new_file", "saved_file", "field_value", "wait", "control_property",
    "screenshot", "volume", "brightness", "mute", "settings", "clear_text", "setting_value",
))


def normalized(value):
    text = " ".join(re.findall(r"\w+", str(value).casefold()))
    return re.sub(r"^(?:the|a|an) ", "", text)


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def target_matches(expected, actual):
    expected, actual = normalized(expected), normalized(actual)
    return bool(expected and (expected == actual or " " + expected + " " in " " + actual + " "))


def navigation_matches(expected, actual):
    """Allow regular category plurals, retaining complete-label comparison."""
    def tokens(value):
        result = []
        for token in normalized(value).split():
            if len(token) > 4 and token.endswith("ies"):
                token = token[:-3] + "y"
            elif len(token) > 4 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
                token = token[:-1]
            result.append(token)
        return result
    return bool(normalized(expected) and tokens(expected) == tokens(actual))


def directional_navigation(text):
    """Recognize a bounded from/to request without treating its source as a goal.

    Quoted labels are opaque. Only the explicit view-only suffix and generic
    sidebar/navigation hints are grammar; other sentences stay uninterpreted.
    """
    from .goals import _quoted

    _, _, _, protected = _quoted(text)
    masked = list(text)
    for start, end, _ in protected:
        masked[start:end] = "\x00" * (end - start)
    masked = "".join(masked)
    for suffix in (r"\.\s*only view the page$",
                   r"\s+using\s+(?:the\s+)?(?:sidebar navigation|sidebar|navigation)$"):
        match = re.search(suffix, masked, re.I)
        if match:
            text, masked = text[:match.start()], masked[:match.start()]
    prefix = re.match(r"(?:navigate|go)\s+from\s+", masked, re.I)
    if not prefix or re.search(r"[.!?]\s+\w|\busing\b", masked, re.I):
        return None
    separators = list(re.finditer(r"\s+to\s+", masked[prefix.end():], re.I))
    if len(separators) != 1:
        return None
    separator = separators[0]
    source = text[prefix.end():prefix.end() + separator.start()].strip()
    destination = text[prefix.end() + separator.end():].strip()
    destination = re.sub(r"\s+feature page$", "", destination, flags=re.I)
    destination = re.sub(r"^the\s+", "", destination, flags=re.I)

    def label(value):
        payloads, _, _, spans = _quoted(value)
        return payloads[0] if len(spans) == 1 and spans[0][:2] == (0, len(value)) else value

    source, destination = label(source), label(destination)
    return (source, destination) if source and destination else None


@dataclass
class Requirement:
    id: str
    text: str
    start: int
    end: int
    kind: str = "unresolved"
    expected: object = None
    persistent: bool = True
    verified: bool = False
    evidence_class: str = ""
    binding: dict = field(default_factory=dict)


@dataclass(frozen=True)
class CompletionProof:
    goal_sha256: str
    requirements: int
    verified: int
    evidence_sha256: str
    evidence_classes: tuple[str, ...]


def classify(requirement):
    from .goals import _quoted

    text = re.sub(
        r"^(?:(?:please|could you|can you|would you|i want you to|i want to|i'd like to|help me|just|now)\s+)+",
        "",
        requirement.text,
        flags=re.I,
    ).strip(" .")
    scoped = re.fullmatch(r"(?:in|on|within|using)\s+(.+?)(?:,\s*|\s+)"
        r"(?=(?:go to|go from|go inside|go into|enter|navigate to|navigate from|show|reach|visit|open|create|make|type|write|put|"
        r"clear|erase|wipe|empty|select|choose|pick|use|change|set|switch|turn|activate|click|invoke|press)\b)(.+)", text, re.I)
    if scoped:
        requirement.binding["requested_app"] = scoped.group(1)
        text = scoped.group(2)
    direction = directional_navigation(text)
    if direction:
        requirement.kind, requirement.expected = "visit", direction[1]
        requirement.binding["source_context"] = direction[0]
        return
    quoted, _, _, protected = _quoted(text)
    masked = list(text)
    for start, end, _ in protected:
        masked[start:end] = " " * (end - start)
    patterns = (
        ("visit", r"(?:go to|go inside|go into|navigate to|show|reach|visit|enter)\s+(.+)"),
        ("select", r"(?:select|choose)\s+(.+)"),
        ("activate", r"activate\s+(.+)"),
        ("invoke", r"(?:click|invoke|press)\s+(.+)"),
        ("open_app", r"(?:open|launch|start)\s+(.+)"),
        ("focus_window", r"(?:switch to|focus|go back to|bring up|jump to)\s+(.+)"),
        ("maximize_window", r"(?:maximize|full\s*screen)\s+(.+)|fit\s+(.+?)\s+to\s+(?:the\s+)?screen|make\s+(.+?)\s+full\s*screen"),
        ("minimize_window", r"minimize\s+(.+)"),
        ("restore_window", r"restore\s+(.+)"),
        ("close_window", r"(?:close|shut)\s+(.+)"),
        ("quit_app", r"(?:quit|exit)\s+(.+)"),
    )
    opened_path = re.fullmatch(r"(?:open|show)\s+(?:(?:the\s+)?(?:folder|directory|path)\s+)?(.+)", text, re.I)
    if (opened_path and len(protected) == 1 and protected[0][0] == opened_path.start(1)
            and protected[0][1] == len(text) and Path(quoted[0]).is_absolute()):
        requirement.kind, requirement.expected = "open_path", quoted[0]
        return
    if re.fullmatch(
        r"(?:take\s+(?:a\s+)?|capture\s+(?:a\s+|the\s+)?|grab\s+(?:a\s+)?|snap\s+(?:a\s+)?)?screen\s*shot"
        r"|capture\s+(?:the\s+)?screen",
        text,
        re.I,
    ):
        requirement.kind, requirement.expected, requirement.persistent = "screenshot", "screenshot", False
        return
    cleared = re.fullmatch(
        r"(?:clear|erase|wipe|empty)\s+(?:all\s+(?:the\s+)?|the\s+)?"
        r"(?:text|texts|things|everything|all(?:\s+(?:text|texts|things|content|contents))?|"
        r"content|contents|editor|document|field|input|box|page|it)"
        r"(?:\s+(?:in|on|from)\s+(?:the\s+)?(.+?)(?:\s+(?:app|application|window))?)?",
        text,
        re.I,
    )
    if cleared:
        requirement.kind, requirement.expected, requirement.persistent = "clear_text", "empty", False
        if cleared.group(1):
            requirement.binding["requested_app"] = cleared.group(1).strip()
        return
    muted = re.fullmatch(
        r"(?:mute|silence)(?:\s+(?:the\s+)?(?:volume|sound|audio))?|turn\s+off\s+(?:the\s+)?(?:volume|sound|audio)",
        text,
        re.I,
    )
    if muted:
        requirement.kind, requirement.expected, requirement.persistent = "mute", "true", False
        return
    unmuted = re.fullmatch(
        r"unmute(?:\s+(?:the\s+)?(?:volume|sound|audio))?|turn\s+on\s+(?:the\s+)?(?:volume|sound|audio)",
        text,
        re.I,
    )
    if unmuted:
        requirement.kind, requirement.expected, requirement.persistent = "mute", "false", False
        return
    vol_abs = re.fullmatch(
        r"(?:set|change)\s+(?:the\s+)?(?:speaker\s+|audio\s+|sound\s+)?(?:volume|sound|audio)(?:\s+to)?\s+(\d{1,3})(?:\s*%| percent)?|"
        r"(?:the\s+)?(?:volume|sound|audio)(?:\s+to)?\s+(\d{1,3})(?:\s*%| percent)?",
        text,
        re.I,
    )
    if vol_abs:
        vol_num = int(vol_abs.group(1) or vol_abs.group(2))
        if vol_num <= 100:
            requirement.kind, requirement.expected, requirement.persistent = "volume", str(vol_num), False
            return
    vol_rel = re.fullmatch(
        r"(?:(?:volume|sound|audio)\s+(?:up|down)|(?:turn\s+(?:up|down)|increase|decrease|reduce|raise|lower|drop|boost)\s+(?:the\s+)?(?:volume|sound|audio)|"
        r"(?:make\s+(?:it\s+|the\s+(?:volume|sound|audio)\s+)?)?(?:louder|quieter))(?:\s+by\s+(\d{1,3})(?:\s*%| percent)?)?",
        text,
        re.I,
    )
    if vol_rel:
        requirement.kind, requirement.expected, requirement.persistent = "volume", "adjusted", False
        return
    bright_abs = re.fullmatch(
        r"(?:set|change)\s+(?:the\s+)?(?:screen\s+|display\s+)?brightness(?:\s+to)?\s+(\d{1,3})(?:\s*%| percent)?|"
        r"(?:the\s+)?(?:screen\s+|display\s+)?brightness(?:\s+to)?\s+(\d{1,3})(?:\s*%| percent)?",
        text,
        re.I,
    )
    if bright_abs:
        bright_num = int(bright_abs.group(1) or bright_abs.group(2))
        if bright_num <= 100:
            requirement.kind, requirement.expected, requirement.persistent = "brightness", str(bright_num), False
            return
    bright_rel = re.fullmatch(
        r"(?:(?:screen\s+|display\s+)?brightness\s+(?:up|down)|(?:turn\s+(?:up|down)|increase|decrease|reduce|raise|lower|drop|boost)\s+(?:the\s+)?(?:screen\s+|display\s+)?brightness|"
        r"(?:dim|brighten)\s+(?:the\s+)?screen|(?:make\s+(?:it\s+|the\s+(?:screen|display|brightness)\s+)?)?(?:brighter|dimmer))(?:\s+by\s+(\d{1,3})(?:\s*%| percent)?)?",
        text,
        re.I,
    )
    if bright_rel:
        requirement.kind, requirement.expected, requirement.persistent = "brightness", "adjusted", False
        return
    settings_direct = re.fullmatch(
        r"(?:open|launch|start|go\s+to|show)\s+(?:the\s+)?(wi-?fi|bluetooth|mobile\s+data|cellular|airplane\s+mode|flight\s+mode|hotspot|mobile\s+hotspot)",
        text,
        re.I,
    )
    if settings_direct:
        from .native import SETTINGS

        page = settings_direct.group(1).strip().lower()
        if page in SETTINGS:
            requirement.kind, requirement.expected, requirement.persistent = "settings", page, False
            return
    settings_match = re.fullmatch(
        r"(?:open|launch|start|go\s+to|show)\s+(?:the\s+)?(?:windows\s+)?(?:(.+?)\s+)?settings",
        text,
        re.I,
    )
    if settings_match:
        from .native import SETTINGS

        page = (settings_match.group(1) or "settings").strip().lower()
        if page in SETTINGS:
            requirement.kind, requirement.expected, requirement.persistent = "settings", page, False
            return
    folder = re.fullmatch(r"(?:create|make|ensure)\s+(?:a\s+)?(?:new\s+)?folder\s+(.+)", text, re.I)
    if folder:
        from .config import known_folders
        from .parser import CommandParser, ParseError

        try:
            parsed = CommandParser().parse(text)
            if len(parsed.steps) == 1 and parsed.steps[0].kind == "mkdir":
                raw = parsed.steps[0].args["path"].replace("\\", "/")
                parts = raw.split("/", 1)
                aliases = known_folders()
                if parts[0].lower() in aliases:
                    resolved = Path(aliases[parts[0].lower()]) / parts[1] if len(parts) == 2 else Path(aliases[parts[0].lower()])
                else:
                    resolved = Path(raw)
                if resolved.is_absolute():
                    requirement.kind, requirement.expected = "folder_exists", str(resolved)
                    return
        except (ParseError, ValueError):
            pass
        if quoted and Path(quoted[0]).is_absolute() and not re.search(r"\b(?:in|on|inside|under)\s*$", "".join(masked)[:protected[0][0]], re.I):
            requirement.kind, requirement.expected = "folder_exists", quoted[0]
            return
    new_file = re.fullmatch(r"(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:text\s+)?(?:file|document)(?:\s+.+)?", text, re.I)
    if new_file:
        requirement.kind = "new_file"
        requirement.expected = quoted[0] if len(quoted) == 1 and Path(quoted[0]).is_absolute() else None
        return
    saved = re.match(r"(?:save|save as)\b", text, re.I)
    if saved and quoted and Path(quoted[-1]).is_absolute():
        requirement.kind, requirement.expected = "saved_file", quoted[-1]
        return
    typed = re.match(r"(?:type|write|enter|put)\b", text, re.I)
    if typed and len(quoted) == 1:
        requirement.kind, requirement.expected = "field_value", digest(quoted[0])
        field_name = re.search(r"\b(?:in|into)\s+(?:the\s+)?(.+)$", "".join(masked), re.I)
        if field_name:
            requirement.binding["requested_label"] = re.sub(r"\s+(?:field|editor)$", "", field_name.group(1), flags=re.I)
        return
    wait = re.fullmatch(r"wait\s+(\d+(?:\.\d+)?)\s*(?:seconds?|s)?", text, re.I)
    if wait:
        requirement.kind, requirement.expected, requirement.persistent = "wait", float(wait.group(1)), False
        return
    setting_change = re.fullmatch(
        r"(?:change|set|switch)\s+(?:the\s+)?(.+?)(?:\s+from\s+.+?)?\s+to\s+(.+)",
        text,
        re.I,
    )
    if setting_change:
        setting_label = setting_change.group(1).strip()
        target_value = setting_change.group(2).strip('"“” ').strip()
        low_label = setting_label.casefold()
        non_settings = ("window", "tab", "app", "application", "folder", "directory", "path", "drive", "volume")
        if (
            setting_label
            and target_value
            and low_label not in non_settings
            and not any(low_label.endswith(" " + word) for word in non_settings)
        ):
            requirement.kind = "setting_value"
            requirement.expected = target_value
            requirement.binding["requested_label"] = setting_label
            requirement.persistent = False
            return
    setting_use = re.fullmatch(
        r"(?:pick|select|choose|use)\s+(.+?)\s+as\s+(?:the\s+)?(model|theme|font|language|voice|engine|provider|profile|mode)"
        r"|(?:pick|use)\s+(.+?)\s+(model|theme|font|language|voice|engine|provider|profile)",
        text,
        re.I,
    )
    if setting_use:
        val = setting_use.group(1) if setting_use.group(1) is not None else setting_use.group(3)
        lbl = setting_use.group(2) if setting_use.group(2) is not None else setting_use.group(4)
        requirement.kind = "setting_value"
        requirement.expected = val.strip('"“” ').strip()
        requirement.binding["requested_label"] = lbl.strip()
        requirement.persistent = False
        return
    setting_toggle = re.fullmatch(r"(?:turn|switch)\s+(on|off)\s+(?:the\s+)?(.+)|(enable|disable)\s+(?:the\s+)?(.+)", text, re.I)
    if setting_toggle:
        if setting_toggle.group(1):
            requirement.expected = setting_toggle.group(1).strip().lower()
            requirement.binding["requested_label"] = setting_toggle.group(2).strip()
        else:
            requirement.expected = "on" if setting_toggle.group(3).strip().lower() == "enable" else "off"
            requirement.binding["requested_label"] = setting_toggle.group(4).strip()
        requirement.kind = "setting_value"
        requirement.persistent = False
        return
    surface = re.fullmatch(r"(?:open|show)\s+(?:the\s+)?(.+\b(?:picker|dialog|menu|tab|panel|view|page))", text, re.I)
    if surface:
        requirement.kind, requirement.expected = "visit", surface.group(1)
        return
    for kind, pattern in patterns:
        match = re.fullmatch(pattern, text, re.I)
        if match:
            requirement.kind = kind
            captured = next((g for g in match.groups() if g is not None), "")
            requirement.expected = re.sub(r"\s+(?:tab|item)$", "", captured.strip('"“”'), flags=re.I)
            return


class TaskProgress:
    def __init__(self, goal, requirements, coverage_complete=True):
        self.goal, self.requirements = goal, requirements
        self.coverage_complete = coverage_complete
        self.proposed_remaining = ()
        self.evidence = []
        self.epoch = 0
        self.outputs = {}
        self._outcomes = {}
        self._typed_outcomes = set()
        self._link_new_outputs()

    def _link_new_outputs(self):
        from .file_outcomes import NewTextOutput

        # One explicit output with one literal document body is unambiguous.
        # Other creation forms remain for a registered document reader.
        creations = [r for r in self.requirements if r.kind == "new_file"]
        saves = [r for r in self.requirements if r.kind == "saved_file"]
        if len(creations) != 1 or len(saves) != 1:
            return
        creation, save = creations[0], saves[0]
        if creation.start >= save.start or creation.expected not in (None, save.expected):
            return
        edits = [r for r in self.requirements if r.kind == "field_value"
                 and creation.start < r.start < save.start and not r.binding.get("requested_label")]
        if len(edits) != 1:
            return
        edit = edits[0]
        creation.expected = save.expected
        self.outputs[save.expected] = NewTextOutput.capture(save.expected)
        for item in (creation, edit, save):
            item.binding.update(output_path=save.expected, output_text_sha256=edit.expected)

    def _output_matches(self, item):
        output = self.outputs.get(item.binding.get("output_path"))
        return output is not None and output.matches(item.binding.get("output_text_sha256"))

    @classmethod
    def from_goal(cls, context):
        from .goals import _quoted
        from .parser import _IDIOMATIC_AND_PAIRS, _PRONOUN_TARGETS, VERBS

        goal = getattr(context, "command", None) or context.public_goal
        _, _, _, protected = _quoted(goal)
        masked = list(goal)
        for start, end, _ in protected:
            masked[start:end] = "\x00" * (end - start)
        masked_text = "".join(masked)
        split_pattern = re.compile(
            r",\s*(?:(?:and(?:\s+then)?|then|after\s+that)\s+)?(?=(?:(?:please|just)\s+)?" + VERBS + r")"
            r"|\b(?:and(?:\s+then)?|then|after\s+that)\b|[;\n]",
            re.I,
        )
        scope_head = re.compile(r"^(?:in|on|within|using)\s+.+$", re.I)
        cuts = []
        last_end = 0
        for m in split_pattern.finditer(masked_text):
            head = goal[last_end:m.start()].strip()
            sep = m.group(0)
            is_bare_comma = sep.lstrip().startswith(",") and not re.search(
                r"\b(?:and|then|after\s+that)\b", sep, re.I
            )
            if is_bare_comma and (not head or scope_head.fullmatch(head)):
                continue
            if re.fullmatch(r"and", sep.strip(), re.I) and head:
                prev_words = re.findall(r"[A-Za-z]+", head)
                next_word = re.match(r"\s*([A-Za-z]+)", goal[m.end():])
                if (
                    prev_words
                    and next_word
                    and (prev_words[-1].lower(), next_word.group(1).lower()) in _IDIOMATIC_AND_PAIRS
                ):
                    continue
            cuts.append(m)
            last_end = m.end()
        ranges = list(zip([0, *(m.end() for m in cuts)], [*(m.start() for m in cuts), len(goal)]))
        requirements = []
        for start, end in ranges:
            while start < end and goal[start].isspace():
                start += 1
            while end > start and (goal[end - 1].isspace() or goal[end - 1] == ","):
                end -= 1
            if start < end:
                item = Requirement("r" + str(len(requirements)), goal[start:end], start, end)
                classify(item)
                if (
                    item.kind in ("close_window", "quit_app", "minimize_window", "maximize_window", "restore_window", "focus_window")
                    and isinstance(item.expected, str)
                    and normalized(item.expected) in _PRONOUN_TARGETS
                ):
                    prior_app = next(
                        (
                            prev.expected
                            for prev in reversed(requirements)
                            if prev.kind in ("open_app", "focus_window") and isinstance(prev.expected, str)
                        ),
                        None,
                    )
                    if prior_app:
                        item.expected = prior_app
                requirements.append(item)
        for item in requirements[:-1]:
            if item.kind in ("visit", "select", "focus_window", "open_path"):
                item.persistent = False
            elif item.kind == "open_app" and any(
                    later.kind in ("close_window", "quit_app")
                    and normalized(later.expected) == normalized(item.expected)
                    for later in requirements if later.start > item.start):
                item.persistent = False
        return cls(goal, requirements[:20], len(requirements) <= 20)

    def override_requirement(self, requirement_id, *, kind, expected, binding=None, persistent=None):
        """Attach a typed interpretation while retaining the user's source and order.

        This only changes outcome meaning. It grants no execution or completion
        authority, and cannot rewrite an already verified requirement.
        """
        matches = [item for item in self.requirements if item.id == requirement_id]
        if len(matches) != 1 or not isinstance(kind, str) or kind not in REQUIREMENT_KINDS:
            raise AutomationError("Typed requirement must name one original requirement and registered kind.")
        if persistent is not None and type(persistent) is not bool:
            raise AutomationError("Requirement persistence must be a boolean.")
        if kind in ("unresolved", "new_file") and expected is None:
            pass
        elif kind == "wait":
            if type(expected) not in (int, float) or not 0 <= expected <= 5:
                raise AutomationError("Invalid typed wait outcome.")
        elif not isinstance(expected, str) or not expected.strip() or len(expected) > 4000 or "\x00" in expected:
            raise AutomationError(
                "Invalid typed requirement target: expected must be a nonempty bounded string "
                "(an absolute path for path outcomes, an observed label/heading otherwise).")
        if kind in ("folder_exists", "open_path", "saved_file", "new_file") and expected is not None:
            if not Path(expected).is_absolute():
                raise AutomationError("Typed path outcomes require an explicit absolute path.")
        if kind == "field_value" and not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise AutomationError("Typed field outcomes require a local 64-hex value digest.")
        if binding is not None and (not isinstance(binding, dict)
                or set(binding) - {"requested_app", "requested_label", "source_context"}
                or any(not isinstance(value, str) or not value.strip() or len(value) > 400
                       or "\x00" in value for value in binding.values())):
            raise AutomationError(
                "Typed requirement context must contain bounded scope labels only: binding_json "
                "encodes an object whose keys may be requested_app, requested_label, source_context.")
        item = matches[0]
        changed = (item.kind != kind or item.expected != expected
                   or any(item.binding.get(key) != value for key, value in (binding or {}).items())
                   or persistent is not None and persistent != item.persistent)
        if item.verified and changed:
            raise AutomationError("A verified requirement cannot be reinterpreted.")
        if changed:
            # Readback and receipt identities prove the previous interpretation
            # only. Retain source context, but make the new meaning obtain its
            # own evidence instead of inheriting an anchor or completed input.
            self._outcomes.pop(item.id, None)
            self._typed_outcomes.discard(item.id)
            context = {key: value for key, value in item.binding.items()
                       if key in ("requested_app", "requested_label", "source_context")}
            item.binding.clear()
            item.binding.update(context)
            item.evidence_class = ""
        item.kind, item.expected = kind, expected
        if binding:
            item.binding.update(binding)
        if persistent is not None:
            item.persistent = persistent
        elif kind in ("wait", "screenshot", "volume", "mute", "settings", "clear_text"):
            item.persistent = False
        return item

    def bind_outcome(self, requirement_id, spec, observation=None, *, action=None):
        """Bind one explicit outcome to original source; never accept it as proof."""
        from .planner_outcomes import BoundOutcome, OutcomeSpec

        if not isinstance(spec, OutcomeSpec):
            spec = OutcomeSpec.from_mapping(spec)
        matches = [item for item in self.requirements if item.id == requirement_id]
        if len(matches) != 1:
            raise AutomationError("Expected outcome must identify one original requirement.")
        item = matches[0]
        if spec.kind == "control_property":
            previous = self._outcomes.get(item.id)
            if item.verified and (previous is None or previous.spec != spec):
                raise AutomationError("A verified requirement cannot be reinterpreted by another outcome.")
            outcome = BoundOutcome.capture(spec, observation, self.epoch, action)
            self._outcomes[item.id] = outcome
            if item.kind == "unresolved":
                item.kind, item.expected = "control_property", spec.expected
        else:
            self.override_requirement(item.id, kind=spec.kind, expected=spec.expected)
            self._outcomes.pop(item.id, None)
        self._typed_outcomes.add(item.id)
        return item

    @property
    def remaining(self):
        return tuple(r.id for r in self.requirements if not r.verified)

    def public_state(self):
        """Bounded progress for selection; raw literals and predicates stay local."""
        from .goals import GoalContext, _redact

        context = GoalContext.from_text(self.goal)
        sources = [_redact(item.text, context) for item in self.requirements]
        immediate = next((item for item in self.requirements if not item.verified), None)
        current = None
        if immediate is not None:
            current = {"id": immediate.id, "kind": immediate.kind}
            if immediate.kind in ("visit", "select", "invoke", "activate", "open_app", "focus_window",
                                  "maximize_window", "minimize_window", "restore_window", "close_window",
                                  "quit_app", "setting_value") and isinstance(immediate.expected, str):
                current["desired_target"] = _redact(immediate.expected, context)
            if immediate.binding.get("source_context"):
                current["source_context"] = _redact(immediate.binding["source_context"], context)
        for target_limit in (160, 80, 30, 0):
            bounded_current = dict(current) if current is not None else None
            for key, flag in (("desired_target", "target_truncated"), ("source_context", "source_truncated")):
                if bounded_current is not None and key in bounded_current:
                    bounded_current[key] = current[key][:target_limit]
                    if len(current[key]) > target_limit:
                        bounded_current[flag] = True
            for limit in (120, 60, 30, 0):
                rows = []
                for item, source in zip(self.requirements, sources):
                    row = {"id": item.id, "kind": item.kind, "verified": item.verified, "source": source[:limit]}
                    if len(source) > limit:
                        row["source_truncated"] = True
                    rows.append(row)
                result = {"requirements": rows, "remaining": list(self.remaining),
                          "next_requirement": next(iter(self.remaining), None),
                          "coverage_complete": self.coverage_complete}
                if bounded_current is not None:
                    result["immediate_requirement"] = bounded_current
                if len(json.dumps(result).encode("utf-8")) <= 2400:
                    return result
        raise AutomationError("Original requirement status exceeds its bounded selection budget.")

    def retain_remaining(self, proposal):
        if (not isinstance(proposal, (list, tuple)) or len(proposal) > 20
                or any(not isinstance(value, str) or not value.strip() or len(value) > 400 for value in proposal)):
            raise AutomationError("Invalid proposed remaining requirements.")
        self.proposed_remaining = tuple(proposal)

    def observe(self, observation, reader=None):
        self.epoch += 1
        for index, item in enumerate(self.requirements):
            if item.verified and not item.persistent:
                continue
            if any(not previous.verified for previous in self.requirements[:index]):
                continue
            verified = False
            try:
                if item.id in self._outcomes:
                    verified = self._outcomes[item.id].matches(observation, self.epoch)
                elif item.kind == "visit":
                    verified = any(navigation_matches(item.expected, c.get("name"))
                        for c in observation.landmarks if c.get("role") == "heading")
                    verified |= any(navigation_matches(item.expected, c.get("name"))
                                    and c.get("type") in ("Button", "TabItem", "Hyperlink", "ListItem", "TreeItem", "MenuItem", "RadioButton")
                                    and (c.get("selected") is True or c.get("current_page") is True)
                                    for c in observation.controls)
                elif item.kind == "select":
                    verified = any(target_matches(item.expected, c.get("name")) and c.get("selected") is True
                                   for c in observation.controls)
                elif item.kind == "folder_exists":
                    verified = Path(item.expected).is_dir()
                elif item.kind == "new_file":
                    verified = self._output_matches(item)
                elif item.kind == "field_value" and item.binding.get("output_path"):
                    verified = item.binding.get("input_verified") is True and self._output_matches(item)
                elif item.kind == "saved_file":
                    path = Path(item.expected)
                    verified = self._output_matches(item) or bool(item.binding.get("saved_sha256") and path.is_file()
                                    and hashlib.sha256(path.read_bytes()).hexdigest() == item.binding["saved_sha256"])
                elif item.kind == "setting_value":
                    # Verified once the matching option was selected/invoked OR a persistent non-menu control reflects it.
                    if item.verified:
                        verified = True
                    elif item.binding.get("selected_value") is True:
                        persistent_types = ("Button", "ComboBox", "TabItem", "Text", "ToggleButton", "RadioButton")
                        shown = any(
                            c.get("type") in persistent_types and target_matches(item.expected, c.get("name"))
                            for c in (*observation.controls, *observation.state_controls)
                        )
                        verified = shown or item.binding.get("effect_verified") is True
                elif item.kind in ("invoke", "activate", "wait", "screenshot", "volume", "brightness", "mute", "settings", "clear_text"):
                    verified = item.verified
                elif reader is not None and (item.binding or item.kind == "open_app"):
                    verified = reader(item) is True
            except (OSError, AutomationError, ValueError):
                verified = False
            item.verified = bool(verified)
            if verified:
                item.evidence_class = item.evidence_class or "code"

    @staticmethod
    def _matches_direct_receipt(item, action, receipt, name):
        if action.kind != item.kind or receipt.evidence_class != "code":
            return False
        if item.kind == "screenshot":
            return receipt.effect_verified is not False
        if item.kind == "clear_text":
            if receipt.effect_verified is not True:
                return False
            requested_app = item.binding.get("requested_app")
            if requested_app:
                title = action.args.get("_title", "")
                if not (target_matches(requested_app, name) or target_matches(requested_app, title)):
                    return False
            return True
        if item.kind in ("volume", "brightness"):
            if receipt.effect_verified is False:
                return False
            if isinstance(item.expected, str) and item.expected.isdigit():
                target = int(item.expected)
                actual = receipt.evidence.get("level", action.args.get("level"))
                return actual == target
            if isinstance(item.expected, int):
                actual = receipt.evidence.get("level", action.args.get("level"))
                return actual == item.expected
            delta = action.args.get("delta")
            return type(delta) is int and delta != 0 and receipt.effect_verified is True
        if item.kind == "mute":
            expected_mute = item.expected == "true" if isinstance(item.expected, str) else bool(item.expected)
            return receipt.effect_verified is not False and bool(action.args.get("enabled")) == expected_mute
        if item.kind == "settings":
            return receipt.effect_verified is not False and action.args.get("page") == item.expected
        return False

    def record(self, action, receipt, observation=None):
        # Model visual judgments remain recorded separately from code evidence.
        self.evidence.append({"kind": action.kind, "verified": bool(receipt.verified),
                              "class": receipt.evidence_class, "epoch": self.epoch})
        if not receipt.verified or receipt.evidence_class not in ("code", "operation"):
            return
        if "_expected_outcome" in action.args:
            item = self.bind_outcome(action.args.get("_requirement_id"), action.args["_expected_outcome"],
                                     observation, action=action)
            item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
        label = action.args.get("control", action.args.get("_editor", action.args))
        name = label.get("name") or action.args.get("label") or action.args.get("app") or action.args.get("target", "")
        for index, item in enumerate(self.requirements):
            blocked = any(not previous.verified for previous in self.requirements[:index])
            deferred_edit = item.kind == "field_value" and item.binding.get("output_path")
            if item.verified or blocked and not deferred_edit:
                continue
            if item.id in self._typed_outcomes:
                # Outcome specs are requests for registered readers. An accepted
                # operation, including Invoke, cannot certify their effects.
                outcome = self._outcomes.get(item.id)
                if outcome is not None:
                    from .planner_outcomes import BoundOutcome

                    relevant = target_matches(outcome.spec.expected, name) if outcome.spec.property == "name" else (
                        tuple(label.get("runtime_id", ())) == outcome.spec.anchor.runtime_id)
                    if relevant:
                        self._outcomes[item.id] = BoundOutcome.capture(outcome.spec, observation, self.epoch, action)
                        item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                else:
                    named = item.kind == action.kind and item.kind in (
                        "open_app", "focus_window", "maximize_window", "minimize_window",
                        "restore_window", "close_window", "quit_app") and target_matches(item.expected, name)
                    path = item.kind in ("folder_exists", "open_path", "saved_file") and action.kind == {
                        "folder_exists": "mkdir", "open_path": "open_path", "saved_file": "save_document",
                    }[item.kind] and action.args.get("path") == item.expected
                    if named or path:
                        item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                    elif self._matches_direct_receipt(item, action, receipt, name):
                        item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                        item.verified, item.evidence_class = not blocked, receipt.evidence_class
                continue
            verified = False
            if item.kind in ("invoke", "activate"):
                verified = (target_matches(item.expected, name) and receipt.operation in (item.kind, "invoke")
                            and action.kind in (item.kind, "click", "invoke"))
            elif item.kind == "select":
                verified = (target_matches(item.expected, name) and receipt.operation == "select"
                            and receipt.effect_verified is True)
            elif item.kind == "setting_value":
                req_label = str(item.binding.get("requested_label", "") or "")
                toggle_match = (
                    action.kind == "set_toggle"
                    and item.expected in ("on", "off")
                    and action.args.get("state") == (item.expected == "on")
                    and (
                        target_matches(req_label, name)
                        or (
                            req_label
                            and normalized(req_label).replace(" ", "") in normalized(name).replace(" ", "")
                        )
                    )
                )
                if (
                    (target_matches(item.expected, name) or toggle_match)
                    and action.kind in ("select", "invoke", "activate", "click", "set_toggle")
                    and receipt.operation in ("select", "invoke", "activate", "set_toggle", "")
                ):
                    item.binding["selected_value"] = True
                    item.binding["effect_verified"] = bool(receipt.effect_verified is True)
                    # Only certify immediately on effect-verified receipts (e.g. Select/Toggle);
                    # fire-and-forget invoke/click waits for observe() to confirm a persistent control reflects it.
                    verified = receipt.effect_verified is True
            elif item.kind == "field_value":
                verified = (receipt.effect_verified is True and receipt.evidence.get("value_sha256") == item.expected
                            and (not item.binding.get("requested_label")
                                 or target_matches(item.binding["requested_label"], name)))
            elif item.kind == "wait":
                verified = action.kind == "wait" and action.args.get("seconds") == item.expected
            elif item.kind in ("screenshot", "clear_text", "volume", "brightness", "mute", "settings"):
                verified = self._matches_direct_receipt(item, action, receipt, name)
            elif item.kind == "saved_file":
                if action.kind == "save_document" and action.args.get("path") == item.expected and Path(item.expected).is_file():
                    item.binding["saved_sha256"] = hashlib.sha256(Path(item.expected).read_bytes()).hexdigest()
                    verified = True
            elif item.kind == "open_path" and action.kind == "open_path" and action.args.get("path") == item.expected:
                item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
            elif (
                item.kind in ("open_app", "visit")
                and action.kind == "open_path"
                and receipt.evidence_class == "code"
                and receipt.effect_verified is not False
                and isinstance(action.args.get("path"), str)
                and target_matches(
                    re.sub(r"\s+folder$", "", str(item.expected or ""), flags=re.I),
                    Path(action.args["path"]).name,
                )
            ):
                item.kind = "open_path"
                item.expected = action.args["path"]
                if item is not self.requirements[-1]:
                    item.persistent = False
                item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                verified = True
            elif item.kind == action.kind and item.kind in ("open_app", "focus_window", "maximize_window", "minimize_window", "restore_window", "close_window", "quit_app"):
                matched = target_matches(item.expected, name)
                if matched:
                    item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                verified = matched and receipt.evidence_class == "code" and receipt.effect_verified is not False
            if verified:
                item.binding.update(kind=action.kind, args=dict(action.args), hwnd=action.target_hwnd)
                if deferred_edit:
                    item.binding["input_verified"] = True
                item.verified, item.evidence_class = not blocked, receipt.evidence_class
                break

    def completion_status(self):
        done = sum(item.verified for item in self.requirements)
        if self.coverage_complete and self.requirements and done == len(self.requirements):
            return "complete"
        return "partial" if done else "unverified"

    def proof(self):
        from .journal import fingerprint

        if self.completion_status() != "complete":
            raise AutomationError("Original requirements remain unverified; completion proof refused.")
        return CompletionProof(fingerprint(self.goal), len(self.requirements), len(self.requirements),
            fingerprint({"evidence": self.evidence, "requirements": [(r.id, r.kind, r.evidence_class) for r in self.requirements]}),
            tuple(sorted({r.evidence_class for r in self.requirements})))
