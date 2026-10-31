"""Capability-bound native browser UIA, without debugging ports or profile access."""

import math
import ntpath
import os
import re
import time
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .models import AutomationError, Cancelled, Result

_START_URLS = {"about:blank", "about:newtab", "chrome://newtab", "chrome://newtab/", "edge://newtab", "edge://newtab/"}


def _http(url):
    if not isinstance(url, str) or not url or any(ord(char) < 32 for char in url):
        raise AutomationError("Native browser requires a readable HTTP(S) document URL.")
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("unsupported URL")
        if any(char.isspace() for char in parsed.hostname):
            raise ValueError("invalid hostname")
        parsed.port
    except ValueError as exc:
        raise AutomationError("Native browser supports HTTP(S) URLs without embedded credentials.") from exc
    return url


def _url_identity(url):
    _http(url)
    parsed = urlsplit(url)
    port = parsed.port
    if port == {"http": 80, "https": 443}[parsed.scheme.lower()]:
        port = None
    return (parsed.scheme.lower(), parsed.hostname.lower(), port, parsed.path or "/",
            tuple(parse_qsl(parsed.query, keep_blank_values=True)), parsed.fragment)


def _public_url(url):
    parsed = urlsplit(_http(url))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _registered_browser_executables():
    import winreg

    result = set()
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r"Software\Clients\StartMenuInternet", 0, winreg.KEY_READ | view) as root:
                    for index in range(winreg.QueryInfoKey(root)[0]):
                        try:
                            name = winreg.EnumKey(root, index)
                            with winreg.OpenKey(root, name + r"\shell\open\command") as key:
                                command = os.path.expandvars(str(winreg.QueryValueEx(key, "")[0]))
                            match = re.match(r'^\s*(?:"([^"\r\n]+\.exe)"|([^\s"\r\n]+\.exe))(?:\s|$)', command, re.I)
                            executable = next((part for part in match.groups() if part), "") if match else ""
                            if executable and ntpath.isabs(executable):
                                result.add(ntpath.normcase(ntpath.normpath(executable)))
                        except OSError:
                            continue
            except OSError:
                continue
    return tuple(sorted(result))


def _process_executable(hwnd):
    import psutil
    import win32process

    return psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).exe()


def _process_identity(hwnd):
    import psutil
    import win32process

    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    process = psutil.Process(pid)
    return {"pid": pid, "create_time": process.create_time(), "executable": process.exe()}


def _rid(control):
    return tuple(control.element_info.runtime_id or ())


def _ancestor(control, kind, stop=()):
    for _ in range(16):
        try:
            control = control.parent()
            if control is None:
                return None
            actual = control.element_info.control_type
            if actual == kind:
                return control
            if actual in stop:
                return None
        except Exception:
            return None
    return None


class NativeBrowserTools:
    def __init__(self, native, timeout=10, poll_interval=0.1, *, browser_executables=None, process_executable=None, process_identity=None, window_runtime_id=None):
        if not math.isfinite(timeout) or not 0 < timeout <= 30 or not math.isfinite(poll_interval) or not 0 < poll_interval <= timeout:
            raise ValueError("Native browser timing must be positive, bounded and have poll_interval <= timeout.")
        self.native, self.timeout, self.poll_interval = native, timeout, poll_interval
        self._browser_executables = browser_executables or _registered_browser_executables
        self._process_executable = process_executable or _process_executable
        self._process_identity = process_identity or _process_identity
        self._window_runtime_id = window_runtime_id
        self._registered_paths = None
        self._owned_tabs = {}

    def _window_identity(self, hwnd):
        try:
            identity = dict(self._process_identity(hwnd))
            pid, created, executable = identity["pid"], identity["create_time"], identity["executable"]
            if not isinstance(pid, int) or pid <= 0 or not isinstance(created, (int, float)) or not math.isfinite(created) or created <= 0 or not ntpath.isabs(executable):
                raise ValueError("incomplete identity")
            root_id = tuple(self._window_runtime_id(hwnd)) if self._window_runtime_id is not None else _rid(
                self.native.desktop.window(handle=hwnd).wrapper_object()
            )
            if not root_id:
                raise ValueError("missing root window UIA runtime identity")
            return {"pid": pid, "create_time": created, "executable": ntpath.normcase(ntpath.normpath(executable)),
                    "root_runtime_id": root_id}
        except Exception as exc:
            raise AutomationError("Native browser window process identity cannot be verified.") from exc

    def is_registered(self, hwnd):
        try:
            if self._registered_paths is None:
                self._registered_paths = frozenset(ntpath.normcase(ntpath.normpath(path)) for path in self._browser_executables())
            executable = self._process_executable(hwnd)
            return bool(executable and ntpath.isabs(executable) and ntpath.normcase(ntpath.normpath(executable)) in self._registered_paths)
        except Exception:
            return False

    @staticmethod
    def _cancel(cancel):
        if cancel is not None and cancel.is_set():
            raise Cancelled("Native browser operation cancelled; dispatched input will not be replayed.")

    def _controls(self, hwnd, kind):
        if not self.native.gui.IsWindow(hwnd):
            raise AutomationError("Native browser window changed or disappeared.")
        self.native.ensure_safe(hwnd)
        try:
            return self.native.desktop.window(handle=hwnd).wrapper_object().descendants(control_type=kind)
        except Exception as exc:
            raise AutomationError("Native browser UIA capability is unavailable; no browser context was switched.") from exc

    def address(self, hwnd):
        matches = []
        for editor in self._controls(hwnd, "Edit"):
            try:
                info = editor.element_info
                label = re.sub(r"[^a-z0-9]+", " ", str(getattr(info, "name", "")).casefold()).strip()
                automation_id = re.sub(r"[^a-z0-9]+", "", str(getattr(info, "automation_id", "")).casefold())
                capability = bool(re.search(r"\b(?:address|location|url)\b|\bsearch bar\b", label)) or any(
                    word in automation_id for word in ("omnibox", "address", "urlbar", "locationbar", "searchbar")
                )
                if (
                    not capability or not editor.is_visible() or not editor.is_enabled()
                    or editor.iface_value.CurrentIsReadOnly
                    or _ancestor(editor, "ToolBar", stop=("Document", "Window")) is None
                    or not _rid(editor)
                ):
                    continue
                self.native.check_password(editor)
                matches.append(editor)
            except AutomationError:
                raise
            except Exception:
                continue
        if len(matches) != 1:
            raise AutomationError("Native browser has no unique safe writable address-bar capability exposed by UIA.")
        return matches[0]

    def _tabs(self, hwnd, visible_only=True):
        return [tab for tab in self._controls(hwnd, "TabItem") if _rid(tab) and (not visible_only or tab.is_visible())]

    def selected_tab(self, hwnd):
        selected = []
        for tab in self._tabs(hwnd):
            try:
                if tab.iface_selection_item.CurrentIsSelected:
                    selected.append(_rid(tab))
            except Exception:
                continue
        if len(selected) != 1:
            raise AutomationError("Native browser has no unique actual selected tab identity exposed by UIA.")
        return selected[0]

    def _document(self, hwnd):
        documents = []
        for document in self._controls(hwnd, "Document"):
            try:
                if document.is_visible() and _ancestor(document, "Document", stop=("Window",)) is None:
                    documents.append(document)
            except Exception:
                continue
        if len(documents) != 1:
            raise AutomationError("Native browser has no unique top document URL capability exposed by UIA.")
        return documents[0]

    def document_url(self, hwnd):
        document = self._document(hwnd)
        try:
            value = document.legacy_properties().get("Value", "")
        except Exception as exc:
            raise AutomationError("Native browser top document has no readable LegacyIAccessible URL.") from exc
        if value in _START_URLS:
            return value
        return _http(value)

    def bind(self, hwnd):
        editor = self.address(hwnd)
        tab = self.selected_tab(hwnd)
        document = self._document(hwnd)
        return {"mode": "native", "hwnd": hwnd, "_editor": dict(self.native.editor_metadata(editor)),
                "_window_identity": self._window_identity(hwnd),
                "tab_id": tab, "tab_ids": tuple(_rid(tab) for tab in self._tabs(hwnd, visible_only=False)),
                "document_id": _rid(document), "document_url": self.document_url(hwnd)}

    def validate(self, binding):
        if binding.get("mode") != "native" or not binding.get("hwnd"):
            raise AutomationError("Native browser selection has no bound window identity.")
        current = self.bind(binding["hwnd"])
        if current["_window_identity"] != binding.get("_window_identity"):
            raise AutomationError("Native browser window process identity changed after selection.")
        if current["tab_id"] != tuple(binding.get("tab_id", ())):
            raise AutomationError("Selected native browser tab changed after selection.")
        if current["_editor"] != binding.get("_editor"):
            raise AutomationError("Native browser address editor changed after selection.")
        if current["document_id"] != tuple(binding.get("document_id", ())) or current["document_url"] != binding.get("document_url"):
            raise AutomationError("Native browser document URL or identity changed after selection.")
        if "_link" in binding:
            link = binding["_link"]
            valid = False
            for control in self._controls(binding["hwnd"], "Hyperlink"):
                try:
                    parent = _ancestor(control, "Document", stop=("Window",))
                    if (
                        control.is_visible() and control.is_enabled()
                        and parent is not None and _rid(parent) == current["document_id"]
                        and self.native.editor_metadata(control) == link
                        and control.legacy_properties().get("Value", "") == binding.get("_link_href")
                    ):
                        valid = True
                        break
                except Exception:
                    continue
            if not valid:
                raise AutomationError("Native browser link changed after selection; no navigation was sent.")
        return self.native.bound_editor(binding["hwnd"], binding["_editor"])

    def _foreground(self, hwnd, cancel, editor=None):
        self._cancel(cancel)
        self.native.ensure_safe(hwnd)
        if not self.native.gui.IsWindow(hwnd) or self.native.gui.GetForegroundWindow() != hwnd:
            raise AutomationError("Native browser lost foreground focus; no further input was sent.")
        if editor is not None and not editor.has_keyboard_focus():
            raise AutomationError("Native browser address editor lost focus; no further input was sent.")
        self._cancel(cancel)

    def _guard_tab(self, binding, cancel, editor=None):
        self._foreground(binding["hwnd"], cancel, editor)
        if self._window_identity(binding["hwnd"]) != binding["_window_identity"]:
            raise AutomationError("Native browser window process identity changed before input.")
        if self.selected_tab(binding["hwnd"]) != binding["tab_id"]:
            raise AutomationError("Native browser selected tab changed before input.")
        if self.native.editor_metadata(self.address(binding["hwnd"])) != binding["_editor"]:
            raise AutomationError("Native browser address editor changed before input.")
        self._cancel(cancel)

    def _wait(self, cancel):
        if cancel is not None:
            if cancel.wait(self.poll_interval):
                self._cancel(cancel)
        else:
            time.sleep(self.poll_interval)

    def _tab_domain(self, hwnd, fallback):
        """The domain the tab actually landed on; redirects change it."""
        try:
            editor = self.address(hwnd)
            value = str(editor.legacy_properties().get("Value", "")).lower()
            netloc = urlsplit(value if "//" in value else "https://" + value).netloc
            if netloc:
                return netloc.removeprefix("www.")
        except Exception:
            pass
        return fallback

    def open_default(self, url, cancel=None):
        """Open a URL with the OS default browser and verify the destination.

        This is the same mechanism as a user clicking a link in another app:
        the personal browser gains one new tab, and no UIA page-document
        capability is required. Destination proof comes from the new tab's
        title and, when exposed, its address bar text.
        """
        self._cancel(cancel)
        parts = urlsplit(url)
        domain = parts.netloc.removeprefix("www.").lower()
        brand = next((part for part in domain.split(".") if len(part) >= 4), domain)
        tokens = [word for word in re.findall(r"[a-z0-9]{4,}", (parts.path + " " + parts.query).lower())
                  if word not in ("http", "https", "search", "query", "google", brand)]
        # Reuse the assistant's own tab while it still shows the page we opened;
        # a tab the user navigated away is never typed over.
        tracked = getattr(self, "_assistant_tab", None)
        if tracked:
            tracked_hwnd, last_domain = tracked
            try:
                if self.is_registered(tracked_hwnd) and last_domain:
                    editor = self.address(tracked_hwnd)
                    value = str(editor.legacy_properties().get("Value", "")).lower()
                    if last_domain in value:
                        before_title = (self.native.gui.GetWindowText(tracked_hwnd) or "").lower()
                        self.native.focus(tracked_hwnd)
                        editor.set_focus()
                        set_value = getattr(editor.iface_value, "SetValue", None)
                        if set_value is not None:
                            set_value(url)
                        else:
                            self.native.paste(url, tracked_hwnd, editor)
                        if self.native.read_text(editor).lower() != url.lower():
                            raise AutomationError("Assistant tab address readback mismatch; not sending Enter.")
                        self.native.input.press("enter")
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            self._cancel(cancel)
                            time.sleep(0.5)
                            title = (self.native.gui.GetWindowText(tracked_hwnd) or "").lower()
                            if title != before_title and (brand and brand in title
                                                          or sum(token in title for token in tokens) >= 2):
                                self._assistant_tab = (tracked_hwnd, self._tab_domain(tracked_hwnd, domain))
                                return Result(True, f"Navigated the assistant tab to {domain or url}")
            except Exception:
                pass  # Any doubt falls back to one fresh tab via the default handler.
        before = {window["hwnd"]: (window.get("title") or "")
                  for window in self.native.windows() if self.is_registered(window["hwnd"])}
        os.startfile(url)  # The default browser opens exactly this URL.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self._cancel(cancel)
            time.sleep(0.5)
            for window in self.native.windows():
                hwnd = window["hwnd"]
                if not self.is_registered(hwnd):
                    continue
                # A new tab in an existing window keeps the hwnd but changes its
                # title; a new window adds an hwnd. Only those may be our tab.
                if hwnd in before and before[hwnd] == (window.get("title") or ""):
                    continue
                title = (window.get("title") or "").lower()
                if title and (brand and brand in title or sum(token in title for token in tokens) >= 2):
                    self._assistant_tab = (hwnd, self._tab_domain(hwnd, domain))
                    return Result(True, f"Opened {domain or url} in the personal browser")
                try:
                    editor = self.address(hwnd)
                    value = str(editor.legacy_properties().get("Value", "")).lower()
                except Exception:
                    continue
                if domain and domain in value:
                    self._assistant_tab = (hwnd, domain)
                    return Result(True, f"Opened {domain or url} in the personal browser")
        return Result(False, "The default browser did not confirm the requested destination within 30 seconds")

    def navigate(self, url, binding, cancel=None):
        self._cancel(cancel)
        target = _url_identity(url)
        self.validate(binding)
        self._cancel(cancel)
        hwnd = binding["hwnd"]
        self.native.focus(hwnd)
        self._foreground(hwnd, cancel)
        self.validate(binding)
        active = binding
        identity = binding["_window_identity"]
        owner_key = (hwnd, identity["pid"], identity["create_time"], identity["executable"], identity["root_runtime_id"])
        if self._owned_tabs.get(owner_key) != binding["tab_id"]:
            self._guard_tab(binding, cancel)
            self.native.input.hotkey("ctrl", "t")
            deadline = time.monotonic() + self.timeout
            while True:
                self._cancel(cancel)
                self._foreground(hwnd, cancel)
                if self._window_identity(hwnd) != binding["_window_identity"]:
                    raise AutomationError("Native browser window process identity changed during new tab creation.")
                tab = self.selected_tab(hwnd)
                if tab != binding["tab_id"]:
                    if tab in binding["tab_ids"]:
                        raise AutomationError("New tab creation selected an existing user tab; no address input sent.")
                    active = self.bind(hwnd)
                    original_tabs, current_tabs = set(binding["tab_ids"]), set(active["tab_ids"])
                    if current_tabs - original_tabs != {tab} or not original_tabs <= current_tabs:
                        raise AutomationError("New tab creation did not produce exactly one new selected tab while preserving original tabs.")
                    if active["document_url"] not in _START_URLS:
                        raise AutomationError("New selected tab has a nonblank document; assistant ownership cannot be proven.")
                    self._owned_tabs[owner_key] = tab
                    break
                if time.monotonic() >= deadline:
                    raise AutomationError("New assistant tab could not be verified; original tab was preserved.")
                self._wait(cancel)
        self._cancel(cancel)
        editor = self.validate(active)
        self._cancel(cancel)
        editor.set_focus()
        self._guard_tab(active, cancel, editor)
        self.native.input.hotkey("ctrl", "a")
        self._guard_tab(active, cancel, editor)
        set_value = getattr(editor.iface_value, "SetValue", None)
        if set_value is not None:
            set_value(url)
        else:
            self.native.paste(url, hwnd, editor)
        self._guard_tab(active, cancel, editor)
        if self.native.read_text(editor) != url:
            raise AutomationError("Native browser address readback did not match; Enter was not sent.")
        self._guard_tab(active, cancel, editor)
        self.native.input.press("enter")
        deadline = time.monotonic() + self.timeout
        while True:
            self._cancel(cancel)
            if self._window_identity(hwnd) != active["_window_identity"]:
                raise AutomationError("Native browser window process identity changed during navigation verification.")
            if self.selected_tab(hwnd) != active["tab_id"]:
                raise AutomationError("Native browser tab changed during navigation verification.")
            try:
                actual = self.document_url(hwnd)
                if actual not in _START_URLS and _url_identity(actual) == target:
                    return Result(True, "Native browser document URL verified: " + _public_url(actual))
            except AutomationError:
                pass  # A loading/error document is never treated as success.
            if time.monotonic() >= deadline:
                return Result(False, "Native browser document URL did not verify navigation; input was sent once.")
            self._wait(cancel)

    def page_control(self, control, hwnd):
        try:
            parent = _ancestor(control, "Document", stop=("Window",))
            return parent is not None and bool(_rid(parent)) and _rid(parent) == _rid(self._document(hwnd))
        except Exception:
            return False

    def validate_link(self, candidate):
        binding = candidate.get("_native_binding", {})
        if candidate.get("_control") != binding.get("_link") or candidate.get("_href") != binding.get("_link_href"):
            raise AutomationError("Native browser link target identity changed after selection.")
        _http(candidate.get("_href"))
        self.validate(binding)
        return candidate

    def link_candidates(self, hwnd, query=""):
        binding = self.bind(hwnd)
        document = self._document(hwnd)
        words = set(re.findall(r"\w+", query.casefold()))
        candidates = []
        for control in self._controls(hwnd, "Hyperlink"):
            try:
                parent = _ancestor(control, "Document", stop=("Window",))
                if not control.is_visible() or not control.is_enabled() or parent is None or _rid(parent) != _rid(document):
                    continue
                label = str(control.element_info.name or "").strip()
                href = _http(control.legacy_properties().get("Value", ""))
                metadata = dict(self.native.editor_metadata(control))
                if not label or not _rid(control):
                    continue
                score = len(words.intersection(re.findall(r"\w+", (label + " " + _public_url(href)).casefold())))
                if words and not score:
                    continue
                candidates.append((score, {"name": label, "label": label, "type": "Hyperlink",
                    "href": _public_url(href), "url": _public_url(href), "runtime_id": list(_rid(control)),
                    "_href": href, "_control": metadata, "_ambiguous": bool(words and score < len(words)),
                    "_native_binding": {**binding, "_link": metadata, "_link_href": href}}))
            except Exception:
                continue
        return [candidate for _, candidate in sorted(candidates, key=lambda item: -item[0])[:40]]

    def observe(self, hwnd):
        binding = self.bind(hwnd)
        document = self._document(hwnd)
        url = binding["document_url"]
        return {"mode": "native", "hwnd": hwnd, "tab_id": binding["tab_id"],
                "url": _public_url(url) if url not in _START_URLS else url,
                "title": str(getattr(document.element_info, "name", "")),
                "controls": [{"name": link["name"], "type": "Hyperlink", "href": link["href"]}
                             for link in self.link_candidates(hwnd)]}
