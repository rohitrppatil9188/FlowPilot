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
    "network",
    "apps",
    "privacy",
    "windows update",
    "update",
    "mouse",
    "keyboard",
    "personalization",
    "settings",
}
# Known-folder names mirror config.known_folders(); they resolve through the
# same local alias mechanism, never a hardcoded task path.
KNOWN_FOLDER = re.compile(
    r"^(?:the |my )?(documents|downloads|desktop|pictures|videos|music)(?: folder)?([\\/].*)?$", re.I
)
VERBS = r"(?:open|launch|start|close|quit|exit|use|switch|focus|restore|write|type|fill|send|save|create|delete|recycle|copy|move|rename|click|double|right|scroll|press|set|change|turn|toggle|mute|unmute|go|browse|search|find|look|take|screenshot|load|browser|wait|minimize|maximize|list|show|refresh|select)\b"


def unquote(s):
    s = s.strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s


def split_steps(text):
    # Quotes protect dictated payloads containing commas, 'and' and verbs.
    quotes = False
    parts, start, i = [], 0, 0
    while i < len(text):
        if text[i] == '"':
            quotes = not quotes
        if not quotes:
            m = re.match(r"(?:,\s*(?:and\s+)?|\s+(?:and then|then|and)\s+)(?=" + VERBS + ")", text[i:], re.I)
            if m:
                parts.append(text[start:i].strip())
                i += m.end()
                start = i
                continue
        i += 1
    if quotes:
        raise ParseError("Unclosed double quote. Put literal text inside matching double quotes.")
    parts.append(text[start:].strip())
    return parts


class CommandParser:
    def parse(self, command: str) -> Plan:
        command = command.strip()
        if not command or len(command) > 4000:
            raise ParseError("Enter a command between 1 and 4000 characters.")
        cleaned = re.sub(r"[.!]$", "", command) if not command.endswith('"') else command
        parts = split_steps(cleaned)
        steps = []
        for part in parts:
            steps.append(self._one(part, steps))
        if len(steps) > 20:
            raise ParseError("Use at most 20 steps per command.")
        return Plan(command, tuple(steps))

    def _one(self, text, previous):
        def match(pattern):
            return re.fullmatch(pattern, text, re.I)

        def intent(kind, **args):
            return Intent(kind, args)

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
            return intent("quit_app", app=unquote(m[1]).lower())
        m = match(r"(?:open|go to|navigate to|show) (?:the )?([a-z])(?::)? drive")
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
            if key == "settings":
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
        if match(r"refresh (?:the )?(?:apps|applications)"):
            return intent("refresh_apps")
        m = match(r"(?:switch to|focus) (.+)")
        if m:
            return intent("focus_window", target=unquote(m[1]).lower())
        m = match(r"(close|minimize|maximize|restore) (.+)")
        if m:
            return intent(m[1].lower() + "_window", target=unquote(m[2]).lower())
        m = match(r"(?:write|type) (.+)")
        if m:
            return intent("type_text", text=unquote(m[1]))
        m = match(r'send (?:the )?(?:message )?"(.+)"(?: message)?')
        if m:
            return intent("send_message", text=m[1])
        m = match(r"fill (.+?) with (.+)")
        if m:
            return intent("fill_field", label=unquote(m[1]), text=unquote(m[2]))
        m = match(r"save(?: it)? (?:to|as) (.+)")
        if m:
            path = unquote(m[1])
            if path.lower() in ("documents", "downloads", "desktop"):
                # Do not disclose document text through a generated path sent to Jev.
                path += "/Untitled.txt"
            return intent("save_document", path=path)
        m = match(r"create (?:a )?folder(?: (?:called|named) (.+?))? in (.+)")
        if m:
            name = unquote(m[1] or "New folder")
            if "/" in name or "\\" in name or name in (".", ".."):
                raise ParseError("Folder name must be one component.")
            return intent("mkdir", path=unquote(m[2]) + "/" + name)
        m = match(r"create folder (.+)")
        if m:
            return intent("mkdir", path=unquote(m[1]))
        m = match(r"(?:delete|recycle) (?:file |folder )?(.+)")
        if m:
            return intent("delete", path=unquote(m[1]))
        m = match(r"(copy|move|rename) (?!mouse\b|the mouse\b)(.+?) to (.+)")
        if m:
            return intent(m[1].lower(), source=unquote(m[2]), destination=unquote(m[3]))
        m = match(r"(?:set )?volume(?: to)? (\d{1,3})(?: ?%| percent)?")
        if m and int(m[1]) <= 100:
            return intent("volume", level=int(m[1]))
        if text.lower() in ("mute", "mute volume", "unmute", "unmute volume"):
            return intent("mute", enabled=not text.lower().startswith("unmute"))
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
        m = match(r"press (.+)")
        if m:
            aliases = {
                "control": "ctrl",
                "escape": "esc",
                "windows": "win",
                "return": "enter",
                "delete": "delete",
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
            }
            if len(keys) > 5 or any(
                k not in allowed and not re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", k) for k in keys
            ):
                raise ParseError("Unsupported keyboard key.")
            return intent("keys", keys=keys)
        if text.lower() in ("screenshot", "take a screenshot"):
            return intent("screenshot")
        m = match(r"wait (\d{1,2})(?: seconds?)?")
        if m and int(m[1]) <= 30:
            return intent("wait", seconds=int(m[1]))
        m = match(r"wait for (?:file )?(.+)")
        if m:
            return intent("wait_file", path=unquote(m[1]), seconds=120)
        raise ParseError(
            f"Unsupported step: {text!r}. Open Help for the supported grammar; no actions were run."
        )
