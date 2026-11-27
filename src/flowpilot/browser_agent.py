"""Jev-only browser task loop. No generative planner, site recipes or selector code."""

import re
import time
from dataclasses import dataclass
from urllib.parse import quote_plus

from .browser import validate_url
from .goals import GoalContext, _quoted
from .models import AutomationError, Cancelled, StaleBinding

_VERBS = (
    r"(?:open|go|navigate|visit|click|press|fill|type|enter|select|choose|check|uncheck|"
    r"scroll|search|google|look\s+up|switch|back|forward|previous|next|refresh|reload|"
    r"close\s+(?:this|the|current)\s+tab|(?:new|another)\s+tab|take\s+me|bring\s+up|pull\s+up|check\s+out|head\s+to)"
)
_URL = re.compile(r"(?:https?://|www\.)[^\s\"<>]+|\b[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?::\d+)?(?:/[^\s\"<>]*)?", re.I)


_NON_BROWSER_STEP = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|would\s+you|i\s+want\s+to|i'd\s+like\s+to|just)\s+)*("
    r"(?:take\s+(?:a\s+)?|capture\s+(?:a\s+|the\s+)?|grab\s+(?:a\s+)?|snap\s+(?:a\s+)?)?screen\s*shot$"
    r"|capture\s+(?:the\s+)?screen$"
    r"|(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\b"
    r"|(?:set\s+)?(?:the\s+)?(?:volume|sound|audio|brightness)\s+(?:to\s+)?\d+"
    r"|(?:volume|sound|audio|brightness)\s+(?:up|down)(?:\s+by\s+\d+(?:\s*%| percent)?)?$"
    r"|(?:increase|decrease|reduce|turn\s+up|turn\s+down|raise|lower|drop)\s+(?:the\s+)?(?:screen\s+)?(?:volume|sound|audio|brightness)(?:\s+by\s+\d+(?:\s*%| percent)?)?$"
    r"|(?:dim|brighten)\s+(?:the\s+)?screen$"
    r"|(?:make\s+(?:it\s+|the\s+screen\s+)?)(?:brighter|dimmer|louder|quieter)$"
    r"|(?:un)?mute(?:\s+(?:the\s+)?(?:volume|sound|audio))?$"
    r"|(?:turn|switch|enable|disable)\s+(?:on\s+|off\s+)?(?:the\s+)?(?:wi-?fi|bluetooth|mobile\s+data|cellular|data|airplane\s+mode|flight\s+mode|hotspot)$"
    r"|(?:open|show|go\s+to)\s+(?:the\s+)?(?:wi-?fi|bluetooth|mobile\s+data|cellular|airplane\s+mode|flight\s+mode|hotspot)$"
    r"|open\s+(?:the\s+)?(?:windows\s+|display\s+|sound\s+|bluetooth\s+|wi-?fi\s+|network\s+|mobile\s+data\s+|cellular\s+|airplane\s+mode\s+|hotspot\s+|apps\s+|privacy\s+|update\s+|battery\s+|storage\s+)?settings$"
    r"|(?:open|go\s+to|navigate\s+to|show)\s+(?:the\s+)?[a-z](?::)?\s+drive$"
    r"|fit\s+.+?\s+to\s+(?:the\s+)?screen$"
    r"|make\s+.+?\s+full\s*screen$"
    r"|full\s*screen\s+.+$"
    r"|(?:close|minimize|maximize|restore|quit|exit)\s+(?!this\s+tab\b|the\s+tab\b|current\s+tab\b|tab\b).+$"
    r")",
    re.I,
)


def _has_non_browser_desktop_step(public_text):
    segments = re.split(
        r"\s*(?:;\s*|,\s*(?:(?:and(?:\s+then)?|then|after\s+that)\s+)?|\b(?:and(?:\s+then)?|then|after\s+that)\b)\s*",
        public_text.rstrip(".!?").strip(),
        flags=re.I,
    )
    return any(_NON_BROWSER_STEP.match(seg.strip()) for seg in segments if seg.strip())


_KNOWN_WEB_SITES = {
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "wikipedia": "https://www.wikipedia.org",
    "reddit": "https://www.reddit.com",
    "amazon": "https://www.amazon.com",
    "netflix": "https://www.netflix.com",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "twitch": "https://www.twitch.tv",
    "perplexity": "https://www.perplexity.ai",
    "duckduckgo": "https://duckduckgo.com",
    "bing": "https://www.bing.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "notion": "https://www.notion.so",
    "spotify": "https://open.spotify.com",
    "whatsapp": "https://web.whatsapp.com",
    "huggingface": "https://huggingface.co",
    "hugging face": "https://huggingface.co",
    "hacker news": "https://news.ycombinator.com",
    "arxiv": "https://arxiv.org",
}
_KNOWN_SITES_ALT = "|".join(re.escape(k) for k in sorted(_KNOWN_WEB_SITES, key=len, reverse=True))
_CONVERSATIONAL_PREFIX = (
    r"(?:(?:please|can\s+you|could\s+you|would\s+you|i\s+want\s+to|i'd\s+like\s+to|let's|help\s+me|just|hey)\s+)*"
)
_KNOWN_WEB_SITE_RE = re.compile(
    r"^" + _CONVERSATIONAL_PREFIX
    + r"(?:go\s+to|navigate\s+to|visit|open|take\s+me\s+to|bring\s+up|pull\s+up|check\s+out|head\s+to)\s+(?:the\s+)?("
    + _KNOWN_SITES_ALT
    + r")(?:\s+(?:website|site|page))?(?:\s+in\s+(?:a\s+)?(?:new|another)\s+tab)?$",
    re.I,
)
_SITE_SEARCH_RE = re.compile(
    r"^" + _CONVERSATIONAL_PREFIX
    + r"(?:search|look\s+up|find)\s+(?:on\s+)?(" + _KNOWN_SITES_ALT + r")\s+for\s+(.+)$",
    re.I,
)
_NEW_TAB_BARE_RE = re.compile(
    r"^" + _CONVERSATIONAL_PREFIX + r"(?:(?:open|go\s+to|start)\s+(?:a\s+)?)?(?:new|another)\s+tab"
    r"(?:\s+(?:in|on)\s+(?:the\s+)?(?:browser|chrome))?$",
    re.I,
)
_WEB_LOOKUP_RE = re.compile(
    r"^" + _CONVERSATIONAL_PREFIX + r"(?:"
    r"(?:go\s+to|navigate\s+to|visit|open|show(?:\s+me)?|see|find|look\s+up|take\s+me\s+to|bring\s+up|pull\s+up|check\s+out|head\s+to)\s+.+?\s+(?:website|site|web\s*page|webpage|online)"
    r"|(?:google|look\s+up)\s+.+?"
    r")(?:\s+in\s+(?:a\s+)?(?:new|another)\s+tab)?$",
    re.I,
)
_EXPLICIT_WEB_SUFFIX_RE = re.compile(r"\s+(?:website|site|web\s*page|webpage|online)$", re.I)


def browser_task(command, *, active=False, browser_only=False):
    text = GoalContext.from_text(command).public_goal.strip()
    if re.match(r"^desktop\s*:", text, re.I):
        return False
    if not browser_only and _has_non_browser_desktop_step(text):
        return False
    if browser_only or re.match(r"^" + _CONVERSATIONAL_PREFIX + r"(?:(?:in|on)\s+)?(?:the\s+)?(?:browser|chrome)\b", text, re.I):
        return True
    if re.match(r"^" + _CONVERSATIONAL_PREFIX + r"(?:open|start|launch|use)\s+(?:(?:the|a)\s+)?(?:google chrome|chrome|browser)\b", text, re.I):
        return True
    if re.match(r"^" + _CONVERSATIONAL_PREFIX + r"(?:search (?:the )?web|web search)\b", text, re.I):
        return True
    parts = re.split(r"\b(?:and(?:\s+then)?|then|after\s+that)\b|[,;]", text, maxsplit=1, flags=re.I)
    first = parts[0].strip().rstrip(".!?")
    rest = parts[1].strip() if len(parts) > 1 else ""
    if re.search(r"\bin\s+(?:the\s+)?(?:browser|chrome)\b", first, re.I):
        return True
    if re.match(r"^" + _CONVERSATIONAL_PREFIX + r"(?:switch|go)\s+to\s+.+\s+tab\b", first, re.I):
        return True
    if _NEW_TAB_BARE_RE.match(first):
        if active:
            return True
        if rest and browser_task(rest, active=True):
            return True
    if _KNOWN_WEB_SITE_RE.match(first) or _SITE_SEARCH_RE.match(first):
        return True
    if _WEB_LOOKUP_RE.match(first):
        return True
    if _URL.match(first):
        return True
    if _URL.search(first) and re.match(r"^" + _CONVERSATIONAL_PREFIX + r"(?:go|open|navigate|visit|take\s+me|pull\s+up|https?://|www\.)", first, re.I):
        return True
    return bool(
        active
        and re.match(
            r"^" + _CONVERSATIONAL_PREFIX + r"(?:(?:(?:open|go\s+to|start)\s+(?:a\s+)?)?(?:new|another)\s+tab(?:\s+(?:in|on)\s+(?:the\s+)?(?:browser|chrome))?$|close\s+(?:this|the|current)\s+tab$|click|press|fill|type|enter|select|choose|check|uncheck|scroll|switch|back|forward|previous\s+page|next\s+page|go\s+to|search|google|look\s+up|refresh|reload)\b",
            text.rstrip(".!?"),
            re.I,
        )
    )


def normalized(text):
    return " ".join(re.findall(r"\w+", str(text).casefold()))


def matches(target, label):
    target, label = normalized(target), normalized(label)
    return bool(target and (target == label or " " + target + " " in " " + label + " "))


def _literal(text):
    text = text.strip()
    if len(text) >= 2 and {"\"": "\"", "'": "'", "“": "”", "‘": "’"}.get(text[0]) == text[-1]:
        return text[1:-1]
    return text


def _target(text):
    text = re.sub(r"^(?:the|a|an)\s+", "", _literal(text).rstrip(".!?"), flags=re.I)
    return re.sub(r"\s+(?:button|link|field|textbox|text box|tab|page|website|site|section)$", "", text, flags=re.I).strip()


@dataclass(frozen=True)
class BrowserStep:
    source: str
    kind: str
    target: str = ""
    value: str = ""
    web_lookup: bool = False

    def public(self):
        return {"kind": self.kind, "target": self.target, "has_user_text": bool(self.value)}


def browser_steps(command):
    GoalContext.from_text(command)
    _, _, _, spans = _quoted(command)
    masked = list(command)
    for start, end, _ in spans:
        masked[start:end] = "\x00" * (end - start)
    raw_cuts = list(
        re.finditer(
            r"(?:,\s*(?:(?:and(?:\s+then)?|then|after\s+that)\s+)?(?=(?:(?:please|just)\s+)?" + _VERBS + r"\b)"
            r"|\b(?:and(?:\s+then)?|then|after\s+that)\s+(?=(?:(?:please|just)\s+)?" + _VERBS + r"\b)"
            r"|[;\n])",
            "".join(masked),
            re.I,
        )
    )
    # Never split on a bare comma inside a free-text search/fill/type clause (e.g. "search for open source, back pain").
    cuts = []
    prev_end = 0
    for cut in raw_cuts:
        matched_sep = cut.group(0)
        if matched_sep.lstrip().startswith(",") and not re.search(r"\b(?:and|then|after\s+that)\b", matched_sep, re.I):
            segment_head = command[prev_end:cut.start()].strip()
            segment_head = re.sub(r"^(?:please\s+|can you\s+|could you\s+)", "", segment_head, flags=re.I)
            segment_head = re.sub(r"^(?:(?:in|on)\s+)?(?:the\s+)?(?:browser|chrome)\s*[:,]?\s*", "", segment_head, flags=re.I)
            if re.match(r"^(?:search(?:\s+the)?(?:\s+web)?|web\s+search|google|look\s+up|fill|type|enter)\b", segment_head, re.I):
                continue
        cuts.append(cut)
        prev_end = cut.end()
    ranges = zip([0, *(c.end() for c in cuts)], [*(c.start() for c in cuts), len(command)])
    result = []
    for start, end in ranges:
        source = command[start:end].strip(" ,")
        if not source:
            continue
        text = re.sub(r"^" + _CONVERSATIONAL_PREFIX, "", source, flags=re.I)
        text = re.sub(r"^(?:(?:in|on)\s+)?(?:the\s+)?(?:browser|chrome)\s*[:,]?\s*", "", text, flags=re.I)
        text = re.sub(r"\s+(?:in|on)\s+(?:the\s+)?(?:browser|chrome)$", "", text.rstrip(".!?"), flags=re.I)
        text = re.sub(r"^" + _CONVERSATIONAL_PREFIX, "", text, flags=re.I).strip()
        open_in_new_tab = False
        if re.search(r"\s+in\s+(?:a\s+)?(?:new|another)\s+tab$", text, re.I):
            stripped = re.sub(r"\s+in\s+(?:a\s+)?(?:new|another)\s+tab$", "", text, flags=re.I).strip()
            if stripped:
                open_in_new_tab = True
                text = stripped
        if re.fullmatch(r"(?:open|start|launch|use)(?:\s+(?:the|a))?\s+(?:chrome|browser|google chrome)", text, re.I) or not text:
            step = BrowserStep(source, "launch")
        elif re.fullmatch(r"(?:(?:open|go\s+to|start)\s+(?:a\s+)?)?(?:new|another)\s+tab", text, re.I):
            step = BrowserStep(source, "new_tab")
        elif re.fullmatch(r"close\s+(?:this|the|current)\s+tab", text, re.I):
            step = BrowserStep(source, "close_tab")
        elif re.fullmatch(r"(?:refresh|reload)(?:\s+(?:the\s+|this\s+)?page)?", text, re.I):
            step = BrowserStep(source, "reload")
        elif re.match(r"^(?:(?:go\s+)?(?:back|forward)|(?:go\s+to\s+(?:the\s+)?)?(?:previous|next)\s+page)\b", text, re.I):
            step = BrowserStep(source, "forward" if re.search(r"\b(?:forward|next)\b", text, re.I) else "back")
        elif re.match(r"^(?:scroll\b|(?:go\s+to|jump\s+to)\s+(?:the\s+)?(?:top|bottom)\b)", text, re.I):
            if re.search(r"\btop\b", text, re.I):
                direction = "top"
            elif re.search(r"\bbottom\b", text, re.I):
                direction = "bottom"
            elif re.search(r"\bup\b", text, re.I):
                direction = "up"
            else:
                direction = "down"
            step = BrowserStep(source, "scroll", value=direction)
        elif re.fullmatch(r"(?:press|hit)\s+(?:enter|return)", text, re.I):
            step = BrowserStep(source, "submit")
        elif (found := re.match(r"^fill\s+(.+?)\s+with\s+(.+)$", text, re.I)):
            step = BrowserStep(source, "fill", _target(found[1]), _literal(found[2]))
        elif (found := re.match(r"^(?:type|enter)\s+(.+?)\s+(?:into|in)\s+(.+)$", text, re.I)):
            step = BrowserStep(source, "fill", _target(found[2]), _literal(found[1]))
        elif (found := re.match(r"^(?:select|choose)\s+(.+?)\s+(?:from|in)\s+(.+)$", text, re.I)):
            step = BrowserStep(source, "select", _target(found[2]), _literal(found[1]))
        elif (found := re.match(r"^(uncheck|check)\s+(.+)$", text, re.I)):
            step = BrowserStep(source, found[1].lower(), _target(found[2]))
        elif re.match(r"^(?:switch\b|go\s+to\s+.+\s+tab\b)", text, re.I):
            step = BrowserStep(source, "switch_tab", _target(re.sub(r"^(?:switch|go)\s+(?:to\s+)?", "", text, flags=re.I)))
        elif (site_search := _SITE_SEARCH_RE.match(text)):
            site_url = validate_url(_KNOWN_WEB_SITES[site_search[1].casefold()])
            if open_in_new_tab:
                result.append(BrowserStep(source, "new_tab"))
            result.append(BrowserStep(source, "navigate", value=site_url))
            result.append(BrowserStep(source, "search", target="page", value=_literal(site_search[2])))
            continue
        elif (found := re.match(r"^(?:google|look\s+up)\s+(.+)$", text, re.I)):
            query = _EXPLICIT_WEB_SUFFIX_RE.sub("", _literal(found[1]).rstrip(".!?")).strip()
            step = BrowserStep(source, "search", target="web", value=query)
        elif (found := re.match(r"^(?:search(?:\s+the)?(?:\s+web)?|web search)(?:\s+for)?\s+(.+)$", text, re.I)):
            step = BrowserStep(source, "search", target="web" if re.search(r"\bweb\b", text, re.I) else "page",
                               value=_literal(found[1]))
        elif re.match(r"^(?:click|press)\b", text, re.I):
            step = BrowserStep(source, "click", _target(re.sub(r"^(?:click|press)\s+(?:on\s+)?", "", text, flags=re.I)))
        elif (url := _URL.search(text)):
            if text[url.end():].strip(" \"'.,!?"):
                raise AutomationError("Extra instructions after the browser URL are unresolved. Separate each supported action with 'then'.")
            value = url.group().rstrip(".,!?)")
            step = BrowserStep(source, "navigate", value=validate_url(value if "://" in value else "https://" + value))
        else:
            explicit_web = bool(_EXPLICIT_WEB_SUFFIX_RE.search(text))
            target = re.sub(
                r"^(?:go(?:\s+to)?|navigate(?:\s+to)?|visit|open|show(?:\s+me)?|see|find|take\s+me\s+to|bring\s+up|pull\s+up|check\s+out|head\s+to)\s+",
                "",
                text,
                flags=re.I,
            )
            cleaned_target = _target(_EXPLICIT_WEB_SUFFIX_RE.sub("", target))
            known_url = _KNOWN_WEB_SITES.get(cleaned_target.casefold())
            if known_url:
                step = BrowserStep(source, "navigate", value=validate_url(known_url))
            else:
                step = BrowserStep(source, "visit", cleaned_target, web_lookup=explicit_web)
        if step.kind in ("visit", "click", "fill", "select", "switch_tab", "check", "uncheck") and not step.target:
            raise AutomationError("Name the browser control or destination in this step.")
        if open_in_new_tab and step.kind in ("navigate", "visit", "search"):
            result.append(BrowserStep(source, "new_tab"))
        result.append(step)
    if not result or len(result) > 20:
        raise AutomationError("Use between one and twenty ordered browser steps.")
    return result


class JevBrowserRunner:
    def __init__(self, page, selector, *, emit=None, confirm=None, require_approval=False,
                 search_template="https://www.google.com/search?q={query}"):
        if search_template.count("{query}") != 1:
            raise AutomationError("Browser search template needs one {query} placeholder.")
        validate_url(search_template.replace("{query}", "test"))
        self.page, self.selector, self.emit = page, selector, emit or (lambda event: None)
        self.confirm, self.require_approval = confirm, require_approval
        self.search_template, self.active = search_template, False

    def accepts(self, command, *, browser_only=False, native_preferred=False):
        if native_preferred and not browser_only:
            # The user pinned their personal browser: never spin up the managed
            # profile. Browser commands fall through to the native precise path
            # (installed Chrome, address bar, links) and the planner.
            self.active = False
            return False
        accepted = browser_task(command, active=self.active, browser_only=browser_only)
        if not accepted:
            # A desktop command transfers follow-up scope away from the managed
            # page, even though its Chrome session can remain open.
            self.active = False
        return accepted

    @staticmethod
    def check(cancel):
        if cancel.is_set():
            raise Cancelled("Browser task cancelled; accepted input is never replayed.")

    def run(self, command, cancel):
        steps = browser_steps(command)  # Validate the whole request before launching.
        self.check(cancel)
        started, completed, history = time.perf_counter(), [], []
        self.emit({"status": "task_started", "mode": "jev_browser", "total": len(steps)})
        self.page.start()
        self.active = True
        try:
            for index, step in enumerate(steps):
                self.check(cancel)
                if time.perf_counter() - started > 180:
                    raise AutomationError("Browser task deadline reached before the next step.")
                self.emit({"status": "observing", "step": index + 1, "total": len(steps),
                           "detail": "Browser · " + step.kind})
                if step.kind == "launch":
                    completed.append(step.source)
                    continue
                site_search = (step.kind == "search" and step.target != "web" and
                               getattr(self.page.page, "url", None) not in (None, "about:blank"))
                decision_step = BrowserStep(step.source, "fill", "Search", step.value) if site_search else step
                if step.kind == "navigate" or step.kind == "search" and not site_search:
                    url = step.value if step.kind == "navigate" else self.search_template.format(query=quote_plus(step.value))
                    result = self.page.navigate(url, cancel)
                    if not result.verified:
                        raise AutomationError("Browser navigation has no effect proof; later steps remain unfinished.")
                else:
                    lookup_url = None
                    if step.kind == "visit" and (step.web_lookup or getattr(self.page.page, "url", None) == "about:blank"):
                        result = self.page.navigate(self.search_template.format(query=quote_plus(step.target)), cancel)
                        if not result.verified:
                            raise AutomationError("Initial website search could not be verified.")
                        lookup_url = self.page.page.url
                    for attempt in range(12):
                        self.check(cancel)
                        if time.perf_counter() - started > 180 or len(history) >= 40:
                            raise AutomationError("Browser task budget reached; original remaining steps are unfinished.")
                        before = time.perf_counter()
                        state = self.page.scan(decision_step, cancel)
                        self.emit({"status": "timing", "phase": "browser_observation",
                                   "duration_ms": (time.perf_counter() - before) * 1000})
                        if (lookup_url is None or getattr(self.page.page, "url", None) != lookup_url) and self.page.satisfied(decision_step, state):
                            break
                        actions = state.pop("actions")
                        if not actions:
                            raise AutomationError("No supported browser controls currently advance this step.")
                        exact = {"browser_submit", "browser_new_tab", "browser_close_tab", "browser_back", "browser_forward", "browser_reload", "browser_scroll"}
                        if len(actions) == 1 and actions[0].kind in exact:
                            action = actions[0]
                        else:
                            before = time.perf_counter()
                            action = self.selector.select_browser(command, decision_step, state, actions, history, cancel)
                            self.emit({"status": "timing", "phase": "browser_selection",
                                       "duration_ms": (time.perf_counter() - before) * 1000})
                        self.check(cancel)
                        if time.perf_counter() - started > 180:
                            raise AutomationError("Browser task deadline reached before dispatch; no input sent.")
                        if action not in actions or action.kind == "goal_done":
                            raise AutomationError("Unlisted browser action or unsupported completion; original steps remain unfinished.")
                        if self.require_approval and (not self.confirm or not self.confirm(action, action.description)):
                            raise Cancelled("Browser action was not approved.")
                        self.check(cancel)
                        self.emit({"status": "executing", "step": index + 1, "detail": "Browser · " + action.kind})
                        before = time.perf_counter()
                        try:
                            result = self.page.perform(action, decision_step, cancel)
                        except StaleBinding:
                            # Modern pages re-render nodes mid-flight; nothing was
                            # dispatched, so rescan and reselect the fresh control
                            # within the same bounded attempt budget.
                            self.emit({"status": "recovery", "step": index + 1,
                                       "detail": "Page re-rendered before dispatch; rebinding the fresh control"})
                            continue
                        self.emit({"status": "timing", "phase": "browser_execution",
                                   "duration_ms": (time.perf_counter() - before) * 1000})
                        if not result.verified:
                            raise AutomationError("Browser input dispatched but its effect is unverified; no replay or later action permitted.")
                        history.append({"kind": action.kind, "label": action.args.get("label", ""), "verified": True})
                        if site_search and decision_step.kind == "fill":
                            decision_step = BrowserStep(step.source, "submit", action.args.get("label", "Search"))
                            continue
                        if step.kind != "visit" or self.page.target_matches(action, step):
                            break
                    else:
                        raise AutomationError("Browser destination remains unfinished after bounded discovery.")
                completed.append(step.source)
                self.emit({"status": "verified", "step": index + 1, "detail": "Browser step verified"})
            self.emit({"status": "complete", "detail": "All browser steps verified"})
            return {"status": "complete", "completed": completed, "actions": len(history)}
        finally:
            release = getattr(self.page, "release_snapshot", None)
            if release:
                release()
            self.emit({"status": "timing", "phase": "browser_total", "duration_ms": (time.perf_counter() - started) * 1000})
