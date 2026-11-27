"""Supervised compatibility operations; no COM wrapper leaves the MTA owner."""

import time
from dataclasses import asdict
from pathlib import Path

from .models import Action, AutomationError, Cancelled, NoAvailableControl, Result, StaleBinding
from .native import matching_controls, process_name

INPUT_KINDS = ("click", "type_text", "fill_field", "keys", "save_document", "clear_text")
SHELLS = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe"}


def handle(native, operation, payload, cancel, deadline_ns):
    hwnd, kind, args = payload["hwnd"], payload.get("kind"), dict(payload.get("args", {}))

    def guard():
        if cancel.is_set() or time.monotonic_ns() >= deadline_ns:
            raise Cancelled("Native compatibility lease revoked or expired; no further input.")
        if native.gui.GetForegroundWindow() != hwnd:
            raise StaleBinding("Another window took foreground before native input.")
        if payload.get("title") != native.gui.GetWindowText(hwnd):
            raise StaleBinding("Window title changed before native input.")
        if args.get("_native_browser"):
            from .native_browser import NativeBrowserTools

            NativeBrowserTools(native).validate(args["_native_browser"])

    if kind not in INPUT_KINDS:
        raise AutomationError("Unsupported supervised compatibility operation.")
    if kind in ("type_text", "fill_field", "keys", "clear_text") and process_name(hwnd) in SHELLS:
        raise AutomationError("Terminal input requires an explicit app/session TUI policy; arbitrary shell input is unavailable.")
    if operation == "bind_input":
        if kind == "click":
            metadata = dict(args["control"])
            control = native.control(metadata, hwnd)
            context = native.control_context(control)
            if args.get("scope") and not matching_controls(args["scope"], context):
                raise NoAvailableControl("No matching control inside the requested container.")
            if args.get("scope"):
                metadata["_scope_context"] = context
            metadata["_navigation_select"] = (native.navigation_selection(control)
                and args.get("button") not in ("double click", "right click"))
            return metadata
        if kind == "keys":
            control = native.keys_target(hwnd, args["keys"]) if hasattr(native, "keys_target") else (
                native.editor(hwnd) if args["keys"] == ["ctrl", "a"] else native.focused_control(hwnd)
            )
            native.check_password(control)
            metadata = native.editor_metadata(control)
            return {"_keys_control": metadata, "_safe_keys": args["keys"] in (["ctrl", "a"], ["ctrl", "c"])
                    and metadata["type"] in ("Edit", "Document")}
        if kind == "clear_text":
            editor = native.editor(hwnd)
            native.check_password(editor)
            return {"_editor": native.editor_metadata(editor)}
        editor = native.control(args["control"], hwnd) if kind == "fill_field" else native.editor(hwnd)
        native.check_password(editor)
        return {"_editor": native.editor_metadata(editor), "_auto_input_empty":
                kind != "save_document" and native.safe_empty_input(hwnd, editor, args.get("text", ""))}
    if operation == "legacy_validate":
        if kind == "click":
            control = native.control(args, hwnd)
            if args.get("_navigation_select") and not native.navigation_selection(control):
                raise StaleBinding("Navigation selection pattern changed.")
        else:
            control = native.bound_editor(hwnd, args.get("_keys_control") or args["_editor"])
            native.check_password(control)
            if args.get("_auto_input_empty") and native.read_text(control) != "":
                raise StaleBinding("Approved empty field changed; replacing it needs fresh review.")
        return {"valid": True}
    if operation != "legacy_dispatch":
        raise AutomationError("Unsupported supervised compatibility request.")
    guard()
    if kind == "click":
        return asdict(native.click(Action("bound", kind, args, "Bound control", hwnd), cancel, guard=guard))
    if kind == "type_text":
        return asdict(native.type_text(hwnd, args["text"], args["_editor"],
            require_empty=bool(args.get("_auto_input_empty")), cancel=cancel, guard=guard))
    if kind == "clear_text":
        return asdict(native.clear_text(hwnd, args["_editor"], cancel=cancel, guard=guard))
    if kind == "save_document":
        return asdict(native.save_document(hwnd, Path(args["path"]), cancel))
    if kind == "keys":
        control = native.bound_editor(hwnd, args["_keys_control"])
        if hasattr(native, "dispatch_keys"):
            return asdict(native.dispatch_keys(hwnd, args["keys"], control,
                safe_keys=bool(args.get("_safe_keys")), cancel=cancel, guard=guard))
        control.set_focus()
        guard()
        if not control.has_keyboard_focus():
            raise AutomationError("Bound keyboard control did not receive focus; no keys sent.")
        if args["keys"] == ["ctrl", "a"] and args.get("_safe_keys"):
            return asdict(native.select_all(control))
        before = native.fingerprint(hwnd)
        native.input.hotkey(*args["keys"])
        cancel.wait(.25)
        guard()
        changed = native.fingerprint(hwnd) != before
        return asdict(Result(changed, "Desktop accessibility state changed" if changed else
                             "Input dispatched; resulting state cannot be verified",
                             operation="keys", evidence_class="operation", effect_verified=False))
    raise AutomationError("No supervised input implementation for this compatibility operation.")
