"""Bound accessible chat composers and verify one submission, without app-specific APIs."""

import re

from .models import AutomationError, Cancelled, NoAvailableControl, Result

COMPOSER_NAMES = {"prompt", "message", "message input", "ask anything", "ask chatgpt", "send a message", "chat input"}
SEND_NAMES = {"send", "send message", "send prompt", "submit message"}


def normalized(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


def composer_text(value):
    # Rich-text editors may expose a zero-width boundary marker even when blank.
    # Preserve markers inside actual message text and all ordinary whitespace.
    return value.strip("\u200b") if isinstance(value, str) else value


class MessageTools:
    def __init__(self, native):
        self.native = native

    def controls(self, hwnd):
        self.native.ensure_safe(hwnd)
        return self.native.desktop.window(handle=hwnd).wrapper_object().descendants()[:1200]

    def bind(self, hwnd, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise AutomationError("Provide the exact message text, between 1 and 4000 characters.")
        editors, buttons = [], []
        for control in self.controls(hwnd):
            info = control.element_info
            if not control.is_visible():
                continue
            if info.control_type == "Button" and normalized(info.name) in SEND_NAMES:
                buttons.append(control)  # Send is commonly disabled until a composer has text.
            elif info.control_type in ("Edit", "ComboBox", "Document") and normalized(info.name) in COMPOSER_NAMES and control.is_enabled():
                self.native.check_password(control)
                try:
                    if control.iface_value.CurrentIsReadOnly:
                        continue
                except Exception:
                    if self.native.read_text(control) is None:
                        continue
                editors.append(control)
        if len(editors) != 1 or len(buttons) != 1:
            raise NoAvailableControl("No unique accessible message composer and Send button. Open a new chat or session first.")
        current = composer_text(self.native.read_text(editors[0]))
        if current not in ("", text):
            raise AutomationError("The composer contains an existing draft; no message was entered or sent.")
        button = {**self.native.editor_metadata(buttons[0]), "_context": self.native.control_context(buttons[0])}
        return self.native.editor_metadata(editors[0]), button

    def button(self, hwnd, metadata, *, enabled=False, allow_recreated=False):
        replacements = []
        for control in self.controls(hwnd):
            info = control.element_info
            if info.name == metadata["name"] and info.control_type == "Button" and normalized(info.name) in SEND_NAMES and self.native.control_context(control) == metadata.get("_context", []):
                if control.is_visible() and (not enabled or control.is_enabled()):
                    if list(info.runtime_id or ()) == metadata["runtime_id"]:
                        return control
                    if allow_recreated and self.native.editor_metadata(control)["rect"] == metadata["rect"]:
                        replacements.append(control)
        if len(replacements) == 1:
            return replacements[0]
        raise AutomationError("The bound Send control changed or is unavailable; no message was submitted.")

    def validate(self, hwnd, args):
        editor = self.native.bound_editor(hwnd, args["_editor"])
        if composer_text(self.native.read_text(editor)) not in ("", args["text"]):
            raise AutomationError("The composer draft changed; no message was sent.")
        self.button(hwnd, args["_send_button"])

    def echo_count(self, hwnd, text):
        # This comparison is local. Message contents never enter the Jev observation.
        return sum(
            1 for control in self.controls(hwnd)
            if control.is_visible() and control.element_info.control_type == "Text"
            and control.element_info.name.strip() == text.strip()
        )

    def observed_composer(self, hwnd):
        matches = [c for c in self.controls(hwnd) if c.is_visible() and c.is_enabled() and c.element_info.control_type in ("Edit", "ComboBox", "Document") and normalized(c.element_info.name) in COMPOSER_NAMES]
        if len(matches) != 1:
            return None
        self.native.check_password(matches[0])
        return composer_text(self.native.read_text(matches[0]))

    def send(self, hwnd, args, cancel):
        if cancel.is_set():
            raise Cancelled("Cancelled before message entry.")
        self.validate(hwnd, args)
        before = self.echo_count(hwnd, args["text"])
        editor = self.native.bound_editor(hwnd, args["_editor"])
        current = self.native.read_text(editor)
        entered = composer_text(current) == ""
        if composer_text(current) == "":
            result = self.native.type_text(hwnd, args["text"], args["_editor"], require_empty=True, empty_value=current)
            if not result.verified:
                return result
        else:
            self.native.focus(hwnd)
        if cancel.is_set():
            raise Cancelled("Cancelled before submission; the dictated draft remains in the composer.")
        if composer_text(self.native.read_text(editor)) != args["text"] or self.native.gui.GetForegroundWindow() != hwnd:
            raise AutomationError("Message or foreground changed before submission; no message was sent.")
        button = self.button(hwnd, args["_send_button"], enabled=True, allow_recreated=entered)
        from pywinauto.uia_defines import NoPatternInterfaceError

        try:
            button.invoke()
        except (AttributeError, NotImplementedError, NoPatternInterfaceError):
            rect = button.rectangle()
            x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
            self.native.guard_point(hwnd, x, y)
            button.click_input()
        # Never redispatch a send, including on cancellation or a missing echo.
        for _ in range(60):
            if cancel.is_set():
                raise Cancelled("Cancelled after one submission; check the chat before retrying.")
            if self.observed_composer(hwnd) == "" and self.echo_count(hwnd, args["text"]) > before:
                return Result(True, "Message submission verified: composer cleared and new matching message visible")
            if cancel.wait(0.1):
                raise Cancelled("Cancelled after one submission; check the chat before retrying.")
        return Result(False, "Send was dispatched once; cleared composer and a new matching message could not both be verified")
