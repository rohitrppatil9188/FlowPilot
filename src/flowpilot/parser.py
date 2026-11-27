"""A bounded voice grammar. Parse the complete plan before performing any action."""

import re

from .models import Intent, Plan


class ParseError(ValueError):
    pass


SETTINGS = {
    "display",
    "sound",
    "bluetooth",
    "wifi",
    "wi-fi",
    "mobile data",
    "cellular",
    "data",
    "airplane mode",
    "flight mode",
    "hotspot",
    "mobile hotspot",
    "network",
    "apps",
    "privacy",
    "windows update",
    "update",
    "mouse",
    "keyboard",
    "personalization",
    "settings",
    "battery",
    "power",
    "storage",
    "notifications",
    "about",
    "time",
    "date and time",
    "language",
    "accessibility",
}
# Known-folder names mirror config.known_folders(); they resolve through the
# same local alias mechanism, never a hardcoded task path.
KNOWN_FOLDER = re.compile(
    r"^(?:the |my )?(documents|downloads|desktop|pictures|videos|music)(?: folder)?([\\/].*)?$", re.I
)
VERBS = (
    r"(?:open|launch|start|close|shut|quit|exit|use|switch|focus|restore|write|type|enter|put|fill|send|"
    r"save|create|make|delete|recycle|erase|clear|wipe|empty|remove|copy|cut|paste|undo|redo|move|"
    r"rename|click|double|right|scroll|press|hit|set|change|turn|toggle|enable|disable|mute|unmute|silence|"
    r"increase|decrease|reduce|raise|lower|drop|boost|dim|brighten|volume|sound|audio|brightness|louder|quieter|brighter|dimmer|zoom|go|browse|search|find|look|take|"
    r"capture|snap|grab|screenshot|screen\s+shot|load|browser|wait|pause|sleep|minimize|maximize|fit|full\s*screen|"
    r"list|show|refresh|reload|reopen|select|pick|choose|bring|jump|quick\s+save|"
    r"(?:new|next|previous|prev)\s+(?:tab|window|file|document))\b"
)
_POLITE_PREFIX = re.compile(
    r"^(?:hey(?:\s+flowpilot)?,?\s+|please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|"
    r"will\s+you\s+|i\s+want\s+you\s+to\s+|i\s+want\s+to\s+|i'd\s+like\s+to\s+|help\s+me\s+|"
    r"kindly\s+|just\s+|go\s+ahead\s+and\s+)+",
    re.I,
)
_SCOPE_HEAD = re.compile(r"^(?:in|on|within|using)\s+.+$", re.I)
_CURRENT_WINDOW_WORDS = frozenset({
    "this", "this window", "this app", "current", "current window",
    "the current window", "active", "active window", "the active window",
    "current app", "window",
})
_PRONOUN_TARGETS = frozenset({"it", "that", "that window", "that app"})
_IDIOMATIC_AND_PAIRS = frozenset({
    ("copy", "paste"),
    ("cut", "paste"),
    ("undo", "redo"),
    ("date", "time"),
    ("find", "replace"),
    ("search", "replace"),
    ("drag", "drop"),
    ("old", "new"),
})


def unquote(s):
    s = s.strip()
    if len(s) >= 2 and {'"': '"', "'": "'", "“": "”", "‘": "’"}.get(s[0]) == s[-1]:
        return s[1:-1]
    return s


def _is_folder_location(raw):
    if not raw:
        return False
    dest = unquote(raw).strip()
    if not dest:
        return False
    if re.search(r"\bto\b", dest, re.I):
        return True
    if KNOWN_FOLDER.fullmatch(dest):
        return True
    if re.fullmatch(r"(?:the\s+)?[a-z](?::)?\s+drive(?:[\\/].*)?", dest, re.I):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", dest):
        return True
    return False


def _ends_with_quote(text):
    return bool(text) and text[-1] in ('"', "'", "”", "’")


def _starts_with_quote(text):
    return bool(text) and text[0] in ('"', "'", "“", "‘")


def _strip_polite(text):
    text = text.strip()
    if not _starts_with_quote(text):
        text = _POLITE_PREFIX.sub("", text).strip()
    if not _ends_with_quote(text):
        text = re.sub(r"[.!?]+$", "", text).strip()
        text = re.sub(r"\s+for me$", "", text, flags=re.I).strip()
    return text


def normalize_folder_destination(raw):
    """Normalize spoken drives ('D drive', 'the D drive', 'D:') and known folders ('my Downloads folder')."""
    dest = unquote(raw).strip()
    drive = re.fullmatch(r"(?:the\s+)?([a-z])(?::)?\s+drive(?:[\\/](.*))?", dest, re.I)
    if drive:
        sub = (drive[2] or "").strip("\\/")
        return f"{drive[1].upper()}:/{sub}" if sub else f"{drive[1].upper()}:"
    bare_drive = re.fullmatch(r"([a-z]):[\\/]*", dest, re.I)
    if bare_drive:
        return f"{bare_drive[1].upper()}:"
    folder = KNOWN_FOLDER.fullmatch(dest)
    if folder:
        sub = (folder[2] or "").replace("\\", "/").rstrip("/")
        return folder[1].capitalize() + sub
    if re.match(r"^[A-Za-z]:[\\/]", dest):
        cleaned = dest.replace("\\", "/").rstrip("/")
        return cleaned if len(cleaned) > 2 else cleaned + "/"
    return dest.rstrip("\\/")


def _normalize_app_target(raw):
    value = unquote(raw).strip().lower()
    if value in _CURRENT_WINDOW_WORDS:
        return "current window"
    if value in _PRONOUN_TARGETS:
        return value
    had_the = bool(re.match(r"^the\s+", value))
    if had_the:
        value = re.sub(r"^the\s+", "", value)
        value = re.sub(r"\s+(?:app|application|window)$", "", value)
    else:
        value = re.sub(r"\s+window$", "", value)
    if value in _CURRENT_WINDOW_WORDS:
        return "current window"
    return value


def _last_app_target(previous):
    for step in reversed(previous):
        if step.kind == "open_app" and step.args.get("app"):
            return step.args["app"]
        if step.kind in ("focus_window", "restore_window", "maximize_window", "minimize_window"):
            target = step.args.get("target")
            if target and target != "current window":
                return target
        if step.kind == "settings":
            return "settings"
    return None


def _with_app_focus(app_raw, intents, previous):
    if not app_raw:
        return intents
    target = _normalize_app_target(app_raw)
    if target in ("current window", "here", "editor", "document", "field", "text", "page"):
        return intents
    if target in _PRONOUN_TARGETS:
        resolved = _last_app_target(previous)
        if not resolved:
            return intents
        target = resolved
    already_target = False
    if previous:
        last = previous[-1]
        if last.kind == "open_app" and last.args.get("app", "").casefold() == target.casefold():
            already_target = True
        elif last.kind == "focus_window" and last.args.get("target", "").casefold() == target.casefold():
            already_target = True
    if already_target:
        return intents
    return [Intent("focus_window", {"target": target}), *intents]


def split_steps(text):
    # All quote styles (ASCII and curly) protect dictated payloads containing commas, 'and' and verbs.
    opening, closing = "", ""
    parts, start, i = [], 0, 0
    connector = re.compile(
        r"(?:;\s*|,\s*(?:(?:and\s+then|and\s+also|then|and|also)\s+)?|"
        r"\s+(?:and\s+then|and\s+also|after\s+that,?|then,?|and|also)\s+)"
        r"(?=(?:(?:please|just)\s+)?" + VERBS + ")",
        re.I,
    )
    while i < len(text):
        ch = text[i]
        if opening:
            if ch == closing:
                if opening == "'" and i + 1 < len(text) and text[i + 1].isalnum():
                    i += 1
                    continue
                opening, closing = "", ""
            i += 1
            continue
        if ch in ('"', "“", "‘", "'"):
            if ch in ("‘", "'") and i > 0 and text[i - 1].isalnum():
                i += 1
                continue  # Ordinary apostrophes are not quote delimiters.
            opening, closing = ch, {"“": "”", "‘": "’"}.get(ch, ch)
            i += 1
            continue
        m = connector.match(text, i)
        if m:
            head = text[start:i].strip()
            sep = m.group(0)
            is_bare_comma = sep.lstrip().startswith(",") and not re.search(
                r"\b(?:and|then|also)\b", sep, re.I
            )
            is_bare_and = bool(re.fullmatch(r"\s+and\s+", sep, re.I))
            if is_bare_and and head:
                prev_word = re.findall(r"[A-Za-z]+", head)
                next_word = re.match(r"([A-Za-z]+)", text[m.end():])
                if (
                    prev_word
                    and next_word
                    and (prev_word[-1].lower(), next_word.group(1).lower()) in _IDIOMATIC_AND_PAIRS
                ):
                    i += 1
                    continue
            if head and not (is_bare_comma and _SCOPE_HEAD.fullmatch(head)):
                parts.append(head)
                i = m.end()
                start = i
                continue
        i += 1
    if opening:
        raise ParseError("Unclosed quote. Put literal text inside matching quotation marks.")
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


class CommandParser:
    def parse(self, command: str) -> Plan:
        command = command.strip()
        if not command or len(command) > 4000:
            raise ParseError("Enter a command between 1 and 4000 characters.")
        cleaned = re.sub(r"[.!?]+$", "", command) if not _ends_with_quote(command) else command
        parts = split_steps(cleaned)
        steps = []
        for part in parts:
            parsed = self._one(part, steps)
            if isinstance(parsed, (list, tuple)):
                steps.extend(parsed)
            else:
                steps.append(parsed)
        if not steps or len(steps) > 20:
            raise ParseError("Use between 1 and 20 steps per command.")
        return Plan(command, tuple(steps))

    def _one(self, text, previous):
        text = _strip_polite(text)

        def match(pattern):
            return re.fullmatch(pattern, text, re.I)

        def intent(kind, **args):
            return Intent(kind, args)

        # Allow a leading app scope like "in Notepad, clear everything" or "on Notepad copy all text".
        scoped_prefix = re.fullmatch(
            r"(?:in|on|within|using)\s+(?:the\s+)?(.+?)(?:\s+(?:app|application|window))?(?:,\s*|\s+)"
            r"(?=(?:clear|erase|wipe|empty|select|copy|cut|paste|undo|redo|save|write|type|press|hit|scroll|zoom|refresh|reload|find)\b)(.+)",
            text,
            re.I,
        )
        if scoped_prefix:
            scoped_app, inner = scoped_prefix[1], scoped_prefix[2]
            inner_result = self._one(inner, previous)
            inner_list = list(inner_result) if isinstance(inner_result, (list, tuple)) else [inner_result]
            return _with_app_focus(scoped_app, inner_list, previous)

        m = match(r"use (?:the )?(native|managed|automatic) browser")
        if m:
            return intent("browser_mode", mode={"automatic": "auto"}.get(m[1].lower(), m[1].lower()))
        m = match(r"(?:open|select) (?:the )?(?:intended |matching )?(?:search )?result(?: for (.+))?")
        pronoun = match(r"open (?:it|that result)")
        if m or pronoun:
            search = next((step for step in reversed(previous) if step.kind == "web_search"), None)
            query = unquote(m[1]) if m and m[1] else search.args["query"] if search else ""
            if not query:
                raise ParseError("Name the search result, or search before Open it.")
            return intent("browser_result", query=query)
        m = match(r"(?:quit|exit) (?:the )?(.+)")
        if m:
            raw_quit = m[1]
            if re.match(r"^(?:quit|exit)\s+the\s+", text, re.I):
                raw_quit = "the " + raw_quit
            target = _normalize_app_target(raw_quit)
            if target in _PRONOUN_TARGETS:
                target = _last_app_target(previous) or ""
                if not target:
                    raise ParseError("Name the app to quit, or open an app first.")
            return intent("quit_app", app=target)

        # Screenshot variations.
        if match(
            r"(?:take (?:a )?|capture (?:a |the )?|grab (?:a )?|snap (?:a )?)?screen ?shot"
            r"|capture (?:the )?screen"
        ):
            return intent("screenshot")

        # Refresh apps must precede generic page refresh/reload.
        if match(r"refresh (?:the )?(?:apps|applications)"):
            return intent("refresh_apps")

        # Clear / erase text in the current or named editor (before filesystem delete).
        m = match(
            r"(?:clear|erase|wipe|empty) (?:all (?:the )?|the )?"
            r"(?:text|texts|things|everything|all(?: (?:text|texts|things|content|contents))?|"
            r"content|contents|editor|document|field|input|box|page|it)"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("clear_text")], previous)
        m = match(r"(?:clear|erase|wipe|empty) (?:the )?(notepad|wordpad)")
        if m:
            return _with_app_focus(m[1], [intent("clear_text")], previous)
        m = match(
            r"(?:delete|remove) (?:all (?:the )?(?:text|texts|things|content|contents)|everything)"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("clear_text")], previous)

        # Common clipboard & editing shortcuts (before file copy/move/rename).
        m = match(
            r"select (?:all(?: (?:the )?(?:text|texts|things|content|contents))?|everything)"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("keys", keys=["ctrl", "a"])], previous)
        m = match(
            r"copy (?:all(?: (?:the )?(?:text|texts|things|content|contents))?|everything|"
            r"(?:the )?(?:entire |whole )?(?:text|texts|document|content|contents))"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(
                m[1],
                [intent("keys", keys=["ctrl", "a"]), intent("keys", keys=["ctrl", "c"])],
                previous,
            )
        m = match(
            r"copy(?: (?:that|this|it|selected(?: text)?|selection))?"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("keys", keys=["ctrl", "c"])], previous)
        m = match(
            r"cut (?:all(?: (?:the )?(?:text|texts|things|content|contents))?|everything)"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(
                m[1],
                [intent("keys", keys=["ctrl", "a"]), intent("keys", keys=["ctrl", "x"])],
                previous,
            )
        m = match(
            r"cut(?: (?:that|this|it|selected(?: text)?|selection))?"
            r"(?: (?:in|on|from) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("keys", keys=["ctrl", "x"])], previous)
        m = match(
            r"paste(?: (?:that|this|it|here|text|clipboard))?"
            r"(?: (?:in|into|on) (?:the )?(.+?)(?: app| application| window)?)?"
        )
        if m and not _is_folder_location(m[1]):
            return _with_app_focus(m[1], [intent("keys", keys=["ctrl", "v"])], previous)
        if match(r"undo(?: (?:that|this|it|last(?: action| change)?))?"):
            return intent("keys", keys=["ctrl", "z"])
        if match(r"redo(?: (?:that|this|it|last(?: action| change)?))?"):
            return intent("keys", keys=["ctrl", "y"])
        if match(r"(?:quick )?save(?: (?:this|it|(?:the )?file|(?:the )?document|changes))?"):
            return intent("keys", keys=["ctrl", "s"])
        if match(r"(?:open )?find(?: in page)?"):
            return intent("keys", keys=["ctrl", "f"])

        # Common tab / navigation / zoom shortcuts.
        if match(r"(?:open )?(?:a )?new tab"):
            return intent("keys", keys=["ctrl", "t"])
        if match(r"close (?:this |the |current )?tab"):
            return intent("keys", keys=["ctrl", "w"])
        if match(r"reopen (?:the )?(?:closed |last )?tab"):
            return intent("keys", keys=["ctrl", "shift", "t"])
        if match(r"(?:switch to |go to )?(?:the )?next tab"):
            return intent("keys", keys=["ctrl", "tab"])
        if match(r"(?:switch to |go to )?(?:the )?(?:previous|prev) tab"):
            return intent("keys", keys=["ctrl", "shift", "tab"])
        if match(r"(?:open )?(?:a )?new window"):
            return intent("keys", keys=["ctrl", "n"])
        if match(r"(?:refresh|reload)(?: (?:the |this )?(?:page|tab|window))?"):
            return intent("keys", keys=["f5"])
        if match(r"zoom in"):
            return intent("keys", keys=["ctrl", "plus"])
        if match(r"zoom out"):
            return intent("keys", keys=["ctrl", "minus"])
        if match(r"reset zoom"):
            return intent("keys", keys=["ctrl", "0"])
        if match(r"(?:go )?back"):
            return intent("keys", keys=["alt", "left"])
        if match(r"(?:go )?forward"):
            return intent("keys", keys=["alt", "right"])

        m = match(r"(?:open|go to|navigate to|show) (?:the )?([a-z])(?::)? drive")
        if m:
            return intent("open_path", path=m[1].upper() + ":/")
        m = match(r"(?:open|go to|navigate to|show) (?:the )?([a-z]):[\\/]?")
        if m:
            return intent("open_path", path=m[1].upper() + ":/")
        m = match(r"(?:find|search for|look for|open|show|go to) (?:the )?(.+?) (?:on|in) (?:(?:the )?([a-z])(?::)? drive|(that|this|the current) folder)")
        if m:
            query = unquote(m[1]).lower()
            single = re.fullmatch(r"(?:a|an|any|one|the latest|the newest) (screenshot(?: image)?|image|screen recording|recording|video)", query)
            mode = "recordings" if single and single[1] in ("screen recording", "recording", "video") else "images" if single else "folders"
            if single:
                query = single[1].removesuffix(" image")
            return intent("find_local", root=m[2].upper() + ":/" if m[2] else "@current_folder", mode=mode, query=query)
        m = match(r"(?:open|show|go to|navigate to) (?:the )?(?:this pc|my computer|computer)")
        if m:
            return intent("open_location", location="this pc")
        m = match(r"(?:open|show|go to|navigate to) (?:the )?(wi-?fi|bluetooth|mobile data|cellular|airplane mode|flight mode|hotspot|mobile hotspot)")
        if m:
            return intent("settings", page=m[1].strip().lower())
        m = match(r"(?:go to|navigate to|show) (?:the )?(?:windows )?(.+?) settings")
        if m and m[1].strip().lower() in SETTINGS:
            return intent("settings", page=m[1].strip().lower())
        if match(r"(?:go to|navigate to|show) (?:the )?(?:windows )?settings"):
            return intent("settings", page="settings")
        m = match(r"(?:go to|navigate to|browse) (.+)")
        if m:
            value = unquote(m[1])
            if re.match(r"^[A-Za-z]:[\\/]", value):
                return intent("open_path", path=value)
            folder = KNOWN_FOLDER.fullmatch(value)
            if folder:
                return intent("open_path", path=folder[1].lower() + (folder[2] or ""))
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}(/[\w\-./?%&=]*)?", value):
                # A spoken bare domain is a website destination, never a shell path.
                return intent("browse", url="https://" + value)
        m = match(r"(?:open|launch|start) (?:the )?(.+?)(?: app| application)?")
        if m:
            value = unquote(m[1])
            key = value.lower()
            if key.endswith(" settings") and key[:-9] in SETTINGS:
                return intent("settings", page=key[:-9])
            if key in ("settings", "windows settings"):
                return intent("settings", page="settings")
            if re.match(r"^[A-Za-z]:[\\/]", value):
                from pathlib import PureWindowsPath

                from .local_search import IMAGES, RECORDINGS
                if PureWindowsPath(value).suffix.casefold() in IMAGES | RECORDINGS:
                    return intent("open_media", path=value)
                return intent("open_path", path=value)
            folder = KNOWN_FOLDER.fullmatch(value)
            if folder:
                return intent("open_path", path=folder[1].lower() + (folder[2] or ""))
            # Resolution is against the installed application catalog, never shell text.
            return intent("open_app", app=key)
        m = match(
            r"(?:list|show)(?: me)? (?:my |the |all |installed )?(apps|applications|windows|controls|buttons)"
        )
        if m:
            return intent(
                "list_" + {"applications": "apps", "buttons": "controls"}.get(m[1].lower(), m[1].lower())
            )
        m = match(r"(?:switch to|focus|go back to|bring up|jump to) (.+)")
        if m:
            target = _normalize_app_target(m[1])
            if target in _PRONOUN_TARGETS:
                target = _last_app_target(previous) or ""
                if not target:
                    raise ParseError("Name the window to focus, or open an app first.")
            return intent("focus_window", target=target)
        m = match(r"fit (.+?) to (?:the )?screen|make (.+?) full ?screen|full ?screen (.+)")
        if m:
            target = _normalize_app_target(m[1] or m[2] or m[3])
            if target in _PRONOUN_TARGETS:
                target = _last_app_target(previous) or ""
                if not target:
                    raise ParseError("Name the window to maximize, or open an app first.")
            return intent("maximize_window", target=target)
        m = match(r"(close|shut|minimize|maximize|restore) (.+)")
        if m:
            target = _normalize_app_target(m[2])
            if target in _PRONOUN_TARGETS:
                target = _last_app_target(previous) or ""
                if not target:
                    raise ParseError("Name the window to act on, or open an app first.")
            verb = "close" if m[1].lower() == "shut" else m[1].lower()
            return intent(verb + "_window", target=target)
        m = match(r'send (?:the )?(?:message )?"(.+)"(?: message)?')
        if m:
            return intent("send_message", text=m[1])
        m = match(r"fill (.+?) with (.+)")
        if m:
            return intent("fill_field", label=unquote(m[1]), text=unquote(m[2]))
        m = match(r'(?:write|type) "(.+)"')
        if m:
            return intent("type_text", text=m[1])
        m = match(r"(?:write|type|enter|put) (.+?) (?:in|into) (?:the )?(.+?)\s+(?:field|box|bar|input|editor)")
        if m:
            return intent("fill_field", label=unquote(m[2]), text=unquote(m[1]))
        m = match(r"(?:write|type) (.+)")
        if m:
            return intent("type_text", text=unquote(m[1]))
        m = match(r"save(?: it)? (?:to|as) (.+)")
        if m:
            path = normalize_folder_destination(m[1])
            if path.lower() in ("documents", "downloads", "desktop"):
                # Do not disclose document text through a generated path sent to Jev.
                path += "/Untitled.txt"
            return intent("save_document", path=path)
        # Folder creation with spoken drive & known-folder normalization.
        m = match(r"(?:create|make) (?:a )?(?:new )?folder (?:in|on|inside|under) (.+?) (?:called|named) (.+)")
        if m:
            name = unquote(m[2])
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ParseError("Folder name must be one component.")
            dest = normalize_folder_destination(m[1]).rstrip("/")
            return intent("mkdir", path=dest + "/" + name)
        m = match(r"(?:create|make) (?:a )?(?:new )?folder(?: (?:called|named) (.+?))? (?:in|on|inside|under) (.+)")
        if m:
            name = unquote(m[1] or "New folder")
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ParseError("Folder name must be one component.")
            dest = normalize_folder_destination(m[2]).rstrip("/")
            return intent("mkdir", path=dest + "/" + name)
        m = match(r"new folder(?: (?:called|named))? (.+?) (?:in|on|inside|under) (.+)")
        if m:
            name = unquote(m[1])
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ParseError("Folder name must be one component.")
            dest = normalize_folder_destination(m[2]).rstrip("/")
            return intent("mkdir", path=dest + "/" + name)
        m = match(r"(?:create|make) (?:a )?(?:new )?folder (.+)")
        if m:
            return intent("mkdir", path=normalize_folder_destination(m[1]))
        m = match(r"(?:delete|recycle) (?:file |folder )?(.+)")
        if m:
            return intent("delete", path=normalize_folder_destination(m[1]))
        def _clean_item_name(raw):
            raw_s = raw.strip()
            if _starts_with_quote(raw_s) and _ends_with_quote(raw_s):
                return unquote(raw_s)
            val = re.sub(r"^(?:the\s+)?(?:folder|file)\s+", "", raw_s, flags=re.I)
            val = re.sub(r"\s+(?:folder|file)$", "", val, flags=re.I)
            return val.strip()

        def _clean_dest(raw):
            raw_s = raw.strip()
            if _starts_with_quote(raw_s) and _ends_with_quote(raw_s):
                return normalize_folder_destination(unquote(raw_s))
            if KNOWN_FOLDER.fullmatch(raw_s) or re.fullmatch(r"(?:the\s+)?[a-z](?::)?\s+drive(?:[\\/].*)?", raw_s, re.I):
                return normalize_folder_destination(raw_s)
            nested = re.fullmatch(r"(.+?)\s+(?:in|on|inside|under)\s+(.+)", raw_s, re.I)
            if nested and _is_folder_location(nested[2]):
                parent = normalize_folder_destination(nested[2]).rstrip("/")
                child = _clean_item_name(nested[1]).strip("\\/")
                if child:
                    return f"{parent}/{child}"
            val = re.sub(r"^(?:the\s+)?(?:folder|file)\s+", "", raw_s, flags=re.I)
            val = re.sub(r"\s+(?:folder|file)$", "", val, flags=re.I)
            return normalize_folder_destination(val.strip())

        m = match(r"(copy|move) (?!mouse\b|the mouse\b)(.+?) (?:from|in|inside) (.+?) (?:to|into) (.+)")
        if m:
            src_root = _clean_dest(m[3]).rstrip("/")
            src_name = _clean_item_name(m[2]).strip("\\/")
            return intent(
                m[1].lower(),
                source=f"{src_root}/{src_name}",
                destination=_clean_dest(m[4]),
            )
        m = match(r"(copy|move|rename) (?!mouse\b|the mouse\b)(.+?) (?:to|into) (.+)")
        if m:
            return intent(
                m[1].lower(),
                source=_clean_dest(m[2]),
                destination=_clean_dest(m[3]),
            )
        m = match(r"(?:set |change )?(?:the )?(?:speaker |audio |sound )?(?:volume|sound|audio)(?: to)? (\d{1,3})(?: ?%| percent)?")
        if m and int(m[1]) <= 100:
            return intent("volume", level=int(m[1]))
        m = match(
            r"(?:(?:volume|sound|audio) up|(?:turn up|increase|raise|boost) (?:the )?(?:volume|sound|audio)|(?:make (?:it |the (?:volume|sound|audio) )?)?louder)"
            r"(?: by (\d{1,3})(?: ?%| percent)?)?"
        )
        if m:
            amount = int(m[1]) if m[1] else 10
            if 1 <= amount <= 100:
                return intent("volume", delta=amount)
        m = match(
            r"(?:(?:volume|sound|audio) down|(?:turn down|decrease|reduce|lower|drop) (?:the )?(?:volume|sound|audio)|(?:make (?:it |the (?:volume|sound|audio) )?)?quieter)"
            r"(?: by (\d{1,3})(?: ?%| percent)?)?"
        )
        if m:
            amount = int(m[1]) if m[1] else 10
            if 1 <= amount <= 100:
                return intent("volume", delta=-amount)
        m = match(r"(?:set |change )?(?:the )?(?:screen |display )?brightness(?: to)? (\d{1,3})(?: ?%| percent)?")
        if m and int(m[1]) <= 100:
            return intent("brightness", level=int(m[1]))
        m = match(
            r"(?:(?:screen |display )?brightness up|(?:turn up|increase|raise|boost) (?:the )?(?:screen |display )?brightness|"
            r"brighten (?:the )?screen|(?:make (?:it |the (?:screen|display|brightness) )?)?brighter)"
            r"(?: by (\d{1,3})(?: ?%| percent)?)?"
        )
        if m:
            amount = int(m[1]) if m[1] else 15
            if 1 <= amount <= 100:
                return intent("brightness", delta=amount)
        m = match(
            r"(?:(?:screen |display )?brightness down|(?:turn down|decrease|reduce|lower|drop) (?:the )?(?:screen |display )?brightness|"
            r"dim (?:the )?screen|(?:make (?:it |the (?:screen|display|brightness) )?)?dimmer)"
            r"(?: by (\d{1,3})(?: ?%| percent)?)?"
        )
        if m:
            amount = int(m[1]) if m[1] else 15
            if 1 <= amount <= 100:
                return intent("brightness", delta=-amount)
        if match(r"(?:mute|silence)(?: (?:the )?(?:volume|sound|audio))?|turn off (?:the )?(?:volume|sound|audio)"):
            return intent("mute", enabled=True)
        if match(r"unmute(?: (?:the )?(?:volume|sound|audio))?|turn on (?:the )?(?:volume|sound|audio)"):
            return intent("mute", enabled=False)
        m = match(r"(?:go to|browse|navigate to) (https?://\S+)")
        if m:
            return intent("browse", url=m[1])
        m = match(r"search (?:(?:the web )?for )?(.+)")
        if m:
            return intent("web_search", query=unquote(m[1]))
        m = match(r"browser (click|fill) (.+?)(?: with (.+))?")
        if m:
            if m[1].lower() == "fill" and not m[3]:
                raise ParseError('Use: browser fill "field label" with "text".')
            return intent(
                "browser_" + m[1].lower(), label=unquote(m[2]), **({"text": unquote(m[3])} if m[3] else {})
            )
        m = match(r"(click|double click|right click)(?: on)? (?:the )?(.+?)(?: button)?")
        if m:
            coords = re.fullmatch(r"(?:at )?(\d+)\s*[, ]\s*(\d+)", m[2])
            if coords:
                return intent("mouse_click", x=int(coords[1]), y=int(coords[2]), button=m[1].lower())
            scoped = re.fullmatch(r'"([^"\n]+)" in "([^"\n]+)"', m[2], re.I)
            return intent(
                "click", label=scoped[1] if scoped else unquote(m[2]),
                **({"scope": scoped[2]} if scoped else {}),
                **({"button": m[1].lower()} if m[1].lower() != "click" else {})
            )
        m = match(r"move (?:the )?mouse to (\d+)\s*[, ]\s*(\d+)")
        if m:
            return intent("mouse_move", x=int(m[1]), y=int(m[2]))
        m = match(r"scroll (up|down)(?: (\d{1,2}))?")
        if m:
            return intent("scroll", amount=int(m[2] or 3) * (1 if m[1].lower() == "up" else -1))
        m = match(r"(?:press|hit) (.+)")
        if m:
            aliases = {
                "control": "ctrl",
                "escape": "esc",
                "windows": "win",
                "return": "enter",
                "delete": "delete",
                "del": "delete",
                "pgup": "pageup",
                "pgdn": "pagedown",
            }
            keys = [aliases.get(k, k) for k in re.split(r"[+\s]+", m[1].lower())]
            allowed = {
                "ctrl",
                "alt",
                "shift",
                "win",
                "enter",
                "tab",
                "esc",
                "space",
                "backspace",
                "delete",
                "up",
                "down",
                "left",
                "right",
                "home",
                "end",
                "pageup",
                "pagedown",
                "plus",
                "minus",
                "add",
                "subtract",
                "equal",
                "equals",
            }
            if len(keys) > 5 or any(
                k not in allowed and not re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", k) for k in keys
            ):
                raise ParseError("Unsupported keyboard key.")
            return intent("keys", keys=keys)
        if match(r"(?:wait|pause|sleep) (?:for )?(?:a|one) second"):
            return intent("wait", seconds=1)
        m = match(r"(?:wait|pause|sleep)(?: for)? (\d{1,2})(?: seconds?| s)?")
        if m and int(m[1]) <= 30:
            return intent("wait", seconds=int(m[1]))
        m = match(r"wait for (?:file )?(.+)")
        if m:
            return intent("wait_file", path=unquote(m[1]), seconds=120)
        raise ParseError(
            f"Unsupported step: {text!r}. Open Help for the supported grammar; no actions were run."
        )
