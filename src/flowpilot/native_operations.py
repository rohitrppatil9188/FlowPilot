"""Typed UIA operations on fresh local bindings, independent of app names."""

import hashlib
import time

from .models import AutomationError, Cancelled, Result, StaleBinding
from .planner_outcomes import NAVIGATION_TYPES

OPERATIONS = frozenset(("invoke", "select", "activate", "set_value", "set_toggle",
                        "expand", "collapse", "scroll_container"))


def bound_control(native, request):
    control = native.control(request["control"], request["hwnd"])
    if request.get("args", {}).get("_navigation_select"):
        if request["kind"] != "select" or not native.navigation_selection(control):
            raise StaleBinding("Bound tab navigation capability changed before selection.")
    return control


def focus_reviewed(native, request, cancel, deadline_ns):
    """Return focus from this controller's review, without accepting user takeover."""
    import win32process

    hwnd, review = request["hwnd"], request["review_foreground"]
    owner_pid = request["owner_pid"]

    def guard():
        if cancel.is_set() or time.monotonic_ns() >= deadline_ns:
            raise Cancelled("Review handover revoked or expired before app input.")
        foreground = native.gui.GetForegroundWindow()
        if foreground != hwnd:
            if (foreground != review or win32process.GetWindowThreadProcessId(foreground)[1] != owner_pid
                or native.gui.GetWindowText(foreground) not in (
                    "FlowPilot · Voice desktop control", "FlowPilot · Confirm action")):
                raise StaleBinding("Foreground takeover invalidated review handover.")
        native.ensure_safe(hwnd)
        if (win32process.GetWindowThreadProcessId(hwnd)[1] != request["pid"]
            or native.gui.GetWindowText(hwnd) != request["title"]):
            raise StaleBinding("Reviewed target identity changed before focus handover.")

    guard()
    args = request.get("args", {})
    metadata = request.get("control") or args.get("_keys_control") or args.get("_editor") or args
    if not metadata.get("runtime_id"):
        raise StaleBinding("Review handover has no bound control to revalidate.")
    native.control(metadata, hwnd)
    native.focus(hwnd, guard=guard)
    guard()
    native.control(metadata, hwnd)
    return {"focused": native.gui.GetForegroundWindow() == hwnd}


def execute_operation(native, request, cancel, deadline_ns):
    hwnd, kind = request["hwnd"], request["kind"]
    metadata, arguments = request["control"], request.get("args", {})
    if kind not in OPERATIONS:
        raise AutomationError("Unsupported typed UIA operation.")
    navigation_accepted, title_transition, window_class = False, False, ""

    def check():
        nonlocal title_transition
        if cancel.is_set():
            raise Cancelled("Input lease revoked; no further batch may begin.")
        if time.monotonic_ns() >= deadline_ns:
            raise AutomationError("Input lease deadline expired; prior dispatch may be uncertain.")
        if native.gui.GetForegroundWindow() != request.get("foreground", hwnd):
            raise StaleBinding("Foreground takeover invalidated the input lease.")
        if "pid" in request:
            import win32process

            if win32process.GetWindowThreadProcessId(hwnd)[1] != request["pid"]:
                raise StaleBinding("UIA target process changed; the input lease is invalid.")
        if navigation_accepted and native.gui.GetClassName(hwnd) != window_class:
            raise StaleBinding("UIA target class changed after navigation; fresh identity is required.")
        if "title" in request and native.gui.GetWindowText(hwnd) != request["title"]:
            if not navigation_accepted:
                raise StaleBinding("UIA target title changed; the input lease is invalid.")
            title_transition = True

    def guard():
        check()
        native.ensure_safe(hwnd)
        check()

    def current():
        guard()
        return bound_control(native, request)

    evidence = {"hwnd": hwnd, "runtime_id": list(metadata["runtime_id"]),
                "name": metadata.get("name", "")}

    def receipt(ok, detail, **state):
        return Result(bool(ok), detail, operation=kind, evidence_class="code",
                      effect_verified=bool(ok), evidence={**evidence, **state})

    def accept_navigation():
        nonlocal navigation_accepted
        # Only one successful pattern call can enter this read-only phase. No
        # further input uses its old title/control binding. HWND, PID, class,
        # foreground, safety, cancellation and deadline remain checked.
        navigation_accepted = bool(request.get("pid") and window_class
            and metadata.get("type") in NAVIGATION_TYPES | {"DataItem"})

    def transitioned():
        return Result(True, "Navigation accepted; title changed; requested destination needs fresh evidence",
            operation=kind, evidence_class="operation", effect_verified=False,
            evidence={**evidence, "dispatch_accepted": True, "requires_fresh_observation": True})

    def wait_for(read, expected, key, *, selection_dispatched=False):
        # A bounded readback does not repeat the operation that preceded it.
        until = min(deadline_ns, time.monotonic_ns() + 900_000_000)

        def unavailable():
            # Losing an ephemeral menu is not a new lease or a selected-state proof.
            guard()
            if selection_dispatched:
                return Result(True, "UIA selection accepted; typed selected-state readback unavailable; "
                              "requested goal effect needs fresh evidence", operation=kind,
                              evidence_class="operation", effect_verified=False,
                              evidence={**evidence, "dispatch_accepted": True, "readback": "unavailable"})
            return receipt(False, "Operation dispatched once; current typed readback unavailable")

        while True:
            # Lease and window-safety failures must not become readback receipts.
            guard()
            if title_transition:
                return transitioned()
            try:
                value = read(bound_control(native, request))
            except StaleBinding:
                if selection_dispatched:
                    return unavailable()
                raise
            except AutomationError:
                raise
            except Exception:
                return unavailable()
            guard()
            if title_transition:
                return transitioned()
            if value == expected:
                return receipt(True, "Requested " + kind + " state verified", **{key: value})
            if time.monotonic_ns() >= until:
                return receipt(False, "Operation dispatched once; requested state did not appear", **{key: value})
            if cancel.wait(.02):
                check()

    control = current()
    class_reader = getattr(native.gui, "GetClassName", None)
    if request.get("pid") and callable(class_reader):
        window_class = class_reader(hwnd)
    try:
        if kind in ("invoke", "activate"):
            pattern = control.iface_invoke
            check()
            pattern.Invoke()
            accept_navigation()
            guard()
            if title_transition:
                return transitioned()
            return Result(True, "UIA invocation accepted; requested goal effect needs fresh evidence",
                          operation=kind, evidence_class="operation", effect_verified=False, evidence=evidence)
        if kind == "select":
            pattern = control.iface_selection_item
            dispatched = False
            if not pattern.CurrentIsSelected:
                check()
                pattern.Select()
                dispatched = True
                accept_navigation()
            return wait_for(lambda c: bool(c.iface_selection_item.CurrentIsSelected), True, "selected",
                            selection_dispatched=dispatched)
        if kind == "set_toggle":
            desired = arguments.get("state")
            if type(desired) is not bool:
                raise AutomationError("Toggle requires an explicit desired boolean state.")
            pattern = control.iface_toggle
            state = pattern.CurrentToggleState
            if state not in (0, 1):
                raise AutomationError("Only observed two-state toggles are supported; indeterminate state refused.")
            if state != int(desired):
                check()
                pattern.Toggle()
            return wait_for(lambda c: c.iface_toggle.CurrentToggleState, int(desired), "checked")
        if kind in ("expand", "collapse"):
            pattern = control.iface_expand_collapse
            desired = 1 if kind == "expand" else 0
            if pattern.CurrentExpandCollapseState not in (0, 1):
                raise AutomationError("Expanded state is indeterminate or a leaf; operation unsupported.")
            if pattern.CurrentExpandCollapseState != desired:
                check()
                (pattern.Expand if desired else pattern.Collapse)()
            return wait_for(lambda c: c.iface_expand_collapse.CurrentExpandCollapseState, desired, "expanded")
        if kind == "set_value":
            text = arguments.get("text")
            if not isinstance(text, str) or len(text) > 8000 or "\x00" in text:
                raise AutomationError("Text value is invalid or exceeds the bounded value operation.")
            editor = {key: metadata[key] for key in ("runtime_id", "name", "type", "rect")}
            result = native.type_text(hwnd, text, editor, cancel=cancel, guard=check)
            return receipt(result.verified, result.detail,
                           value_sha256=hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest())
        amount = arguments.get("amount")
        if type(amount) is not int or not 1 <= abs(amount) <= 10:
            raise AutomationError("Scroll amount must be a nonzero integer within ten small steps.")
        pattern = control.iface_scroll
        before = pattern.CurrentVerticalScrollPercent
        if not pattern.CurrentVerticallyScrollable or not 0 <= before <= 100:
            raise AutomationError("This container does not expose a readable vertical scroll pattern.")
        for _ in range(abs(amount)):
            check()
            pattern.Scroll(2, 1 if amount > 0 else 4)  # NoAmount; positive means up.
        after = current().iface_scroll.CurrentVerticalScrollPercent
        return receipt(after < before if amount > 0 else after > before,
                       "Container scroll percent read back", before_percent=before, after_percent=after)
    except (AutomationError, Cancelled):
        raise
    except Exception:
        raise AutomationError("Requested UIA pattern is unavailable or failed; no automatic replay.") from None
