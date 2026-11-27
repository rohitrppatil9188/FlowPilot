"""Windows adapters. Lazy imports keep parser/testing usable on other platforms."""

import ctypes
import hashlib
import os
import re
import time
from collections import deque
from pathlib import Path

from .models import AutomationError, Cancelled, NoAvailableControl, Observation, Result, StaleBinding
from .perception import actionable_controls, relevant_first
from .readback import win32_text

SETTINGS = {
    "settings": "",
    "display": "display",
    "sound": "sound",
    "bluetooth": "bluetooth",
    "wifi": "network-wifi",
    "wi-fi": "network-wifi",
    "mobile data": "network-cellular",
    "cellular": "network-cellular",
    "data": "network-cellular",
    "airplane mode": "network-airplanemode",
    "flight mode": "network-airplanemode",
    "hotspot": "network-mobilehotspot",
    "mobile hotspot": "network-mobilehotspot",
    "network": "network",
    "apps": "appsfeatures",
    "privacy": "privacy",
    "windows update": "windowsupdate",
    "update": "windowsupdate",
    "mouse": "mousetouchpad",
    "keyboard": "easeofaccess-keyboard",
    "personalization": "personalization",
    "battery": "batterysaver",
    "power": "powersleep",
    "storage": "storagesense",
    "notifications": "notifications",
    "about": "about",
    "time": "dateandtime",
    "date and time": "dateandtime",
    "language": "regionlanguage",
    "accessibility": "easeofaccess",
}

def clipboard_sequence_number():
    """Read Windows' monotonic clipboard sequence counter without locking or reading clipboard data."""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetClipboardSequenceNumber.restype = ctypes.c_uint32
        return int(user32.GetClipboardSequenceNumber())
    except Exception:
        return None

# Controller-host protection prevents recursive automation of the running chat.
# It does not constrain which ordinary applications can expose capabilities.
CONTROLLER_HOSTS = frozenset(("chatgpt.exe", "codex.exe"))
_SHELL_PROCESSES = frozenset(("cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe"))


def _check_not_shell(hwnd):
    try:
        name = process_name(hwnd)
    except Exception:
        # Real windows with unreadable processes are still blocked by ensure_safe().
        return
    if name in _SHELL_PROCESSES:
        raise AutomationError(
            "Terminal input requires an explicit app/session TUI policy; arbitrary shell input is unavailable."
        )
def process_name(hwnd):
    executable = process_executable(hwnd)
    return Path(executable).name.lower() if executable else ""


def process_executable(hwnd):
    import win32api
    import win32process

    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(buf))
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(int(handle), 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        handle.Close()
    return ""


def window_app_id(hwnd):
    try:
        from win32com.propsys import propsys, pscon

        value = propsys.SHGetPropertyStoreForWindow(hwnd).GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        if isinstance(value, str) and value:
            return value
    except Exception:
        pass
    return process_application_id(hwnd)


def process_application_id(hwnd):
    """Packaged desktop apps may publish an AUMID only on their process."""
    from ctypes import wintypes

    import win32api
    import win32process

    handle = None
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        handle = win32api.OpenProcess(0x1000, False, pid)
        api = ctypes.WinDLL("kernel32").GetApplicationUserModelId
        api.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        api.restype = wintypes.LONG
        length = wintypes.UINT()
        if api(int(handle), ctypes.byref(length), None) != 122 or not 1 <= length.value <= 2048:
            return ""
        buffer = ctypes.create_unicode_buffer(length.value)
        return buffer.value if api(int(handle), ctypes.byref(length), buffer) == 0 else ""
    except Exception:
        return ""
    finally:
        if handle is not None:
            handle.Close()


def window_cloak_reason(hwnd):
    """Return the DWM cloak flags; a failed read is unknown, never a desktop claim."""
    from ctypes import wintypes

    try:
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        cloaked = wintypes.DWORD()
        result = dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return cloaked.value if result == 0 else None
    except (OSError, AttributeError):
        return None


def window_cloaked(hwnd):
    return bool(window_cloak_reason(hwnd))


def window_on_current_desktop(hwnd):
    """Read documented virtual-desktop membership without switching desktops."""
    try:
        from ctypes import wintypes

        from comtypes import COMMETHOD, GUID, HRESULT, CoCreateInstance, IUnknown

        class VirtualDesktopManager(IUnknown):
            _iid_ = GUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
            _methods_ = [COMMETHOD([], HRESULT, "IsWindowOnCurrentVirtualDesktop",
                (["in"], wintypes.HWND, "hwnd"),
                (["out"], ctypes.POINTER(wintypes.BOOL), "current"))]

        manager = CoCreateInstance(GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}"),
                                   interface=VirtualDesktopManager, clsctx=1)
        return bool(manager.IsWindowOnCurrentVirtualDesktop(hwnd))
    except Exception:
        return None


def window_is_main(window):
    """Visible input candidates exclude owners, cloaks and proven other desktops."""
    return (not window.get("owner") and not window.get("cloaked")
            and window.get("on_current_desktop") is not False)


def window_can_reactivate(app, window):
    """Only exact packaged Windows frames proven on this desktop may be activated."""
    return (app.kind == "appsfolder" and "!" in app.target
            and window.get("app_id", "").casefold() == app.target.casefold()
            and window.get("class_name") in ("ApplicationFrameWindow", "Windows.UI.Core.CoreWindow")
            and not window.get("owner") and window.get("cloaked") is True
            and window.get("cloak_reason") in (1, 2, 3)
            and window.get("on_current_desktop") is True)


def same_executable(actual, expected):
    try:
        return bool(actual and expected and Path(actual).is_absolute() and Path(expected).is_absolute()
                    and os.path.samefile(actual, expected))
    except (OSError, ValueError):
        return False


def shell_folder_windows(shell=None):
    """Read Shell folder HWND, server and location metadata; never inspect file contents."""
    if shell is None:
        if os.name != "nt":
            return {}
        try:
            from .apps import _com_session

            with _com_session() as client:
                return shell_folder_windows(client.Dispatch("Shell.Application"))
        except Exception:
            return {}
    result, ambiguous = {}, set()
    try:
        for window in shell.Windows():
            try:
                hwnd = int(window.HWND)
                folder = window.Document.Folder
                if not folder:
                    continue
                metadata = {"executable": str(window.FullName), "path": str(folder.Self.Path)}
                if hwnd in ambiguous:
                    continue
                if hwnd in result and result[hwnd] != metadata:
                    ambiguous.add(hwnd)
                    result.pop(hwnd)
                else:
                    result[hwnd] = metadata
            except Exception:
                continue
    except Exception:
        return {}
    return result


def window_matches_app(app, window):
    app_id = window.get("app_id", "")
    registered = (
        app.target if app.kind == "appsfolder" else getattr(getattr(app, "shortcut", None), "app_id", "")
    )
    if registered:
        if app_id:
            return app_id.casefold() == registered.casefold()
        if "._crx." in registered.casefold():
            return False
    if (getattr(app, "shell_namespace", "") and getattr(app, "signature", "")
        and window.get("shell_folder") is True
        and same_executable(window.get("executable"), getattr(app, "shell_handler_executable", ""))):
        if window.get("launch_app_id") == app.id and window.get("launch_app_signature") == app.signature:
            return True
        # Existing namespace hosts have no new-window launch receipt. Require
        # their positive Shell role, exact discovered server file, and the full
        # catalog application caption; a generic shared executable never suffices.
        name, title = app.name.strip().casefold(), window.get("title", "").strip().casefold()
        if name and (title == name or title.endswith(" - " + name)):
            return True
    # Only catalog-unique physical files can substitute for an absent AUMID.
    # Empty prepared paths mean shared/unsupported identity, not a fallback.
    paths = getattr(app, "window_executables", None)
    if paths is None:
        if registered:
            paths = (getattr(app, "executable", ""),) if app.process_names else ()
        else:
            # Compatibility for raw, unprepared adapter fixtures. Catalog entries
            # always provide a tuple and therefore never use basename identity.
            return window.get("process", "").casefold() in {n.casefold() for n in app.process_names}
    actual = window.get("executable", "")
    if not actual or not Path(actual).is_absolute():
        return False
    for expected in paths:
        try:
            if expected and Path(expected).is_absolute() and os.path.samefile(actual, expected):
                return True
        except (OSError, ValueError):
            pass
    return False


def matching_controls(label, controls):
    def normalized(text):
        text = text.split("\t", 1)[0].replace("&", "").replace("…", "").replace("...", "")
        return " ".join(re.findall(r"\w+", text.casefold()))

    query = normalized(label)
    if not query:
        return []
    exact = [c for c in controls if normalized(c["name"]) == query]
    if exact:
        return exact
    tokens = set(query.split())
    return [c for c in controls if tokens <= set(normalized(c["name"]).split())]


class NativeDesktop:
    def __init__(self, vision):
        if os.name != "nt":
            raise AutomationError("Native desktop control requires Windows 11.")
        import win32gui
        from pywinauto import Desktop

        self.gui, self.desktop, self.vision = win32gui, Desktop(backend="uia"), vision
        self.target = 0
        self._launch_pending_app = None
        self._app_windows = {}
        self._controls = {}
        from .win32_input import Win32Input

        self.input = Win32Input(failsafe=True, pause=0.08)

    def windows(self):
        result = []
        shell_windows = shell_folder_windows()

        def append(hwnd, _):
            if (not self.gui.IsWindowVisible(hwnd) or not self.gui.GetWindowText(hwnd)
                or not self.has_interactive_client(hwnd)):
                return
            import win32process

            if win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
                return
            try:
                executable = process_executable(hwnd)
                class_name = self.gui.GetClassName(hwnd) if hasattr(self.gui, "GetClassName") else ""
                window = {
                        "hwnd": hwnd,
                        "title": self.gui.GetWindowText(hwnd),
                        "process": Path(executable).name.lower() if executable else process_name(hwnd),
                        "executable": executable,
                        "app_id": window_app_id(hwnd),
                        "pid": win32process.GetWindowThreadProcessId(hwnd)[1],
                        "class_name": class_name,
                        "owner": self.gui.GetWindow(hwnd, 4),
                        "cloaked": window_cloaked(hwnd),
                        "cloak_reason": window_cloak_reason(hwnd),
                        "on_current_desktop": window_on_current_desktop(hwnd),
                    }
                shell_window = shell_windows.get(hwnd)
                if shell_window and same_executable(executable, shell_window["executable"]):
                    window.update(shell_folder=True, folder_path=shell_window["path"])
                result.append(self.with_launch_identity(window))
            except Exception:
                pass

        self.gui.EnumWindows(append, None)
        return result

    def with_launch_identity(self, window):
        """Reattach this executor's causal binding only while PID/file/Shell role still agree."""
        binding = getattr(self, "_shell_window_bindings", {}).get(window["hwnd"])
        if (binding and window.get("pid") == binding["pid"] and window.get("shell_folder") is True
            and same_executable(window.get("executable"), binding["executable"])):
            return {**window, "launch_app_id": binding["app_id"],
                    "launch_app_signature": binding["signature"]}
        return window

    def _bind_shell_launch(self, app, previous, windows):
        """Bind only an unambiguous new foreground folder HWND after exact registration launch.

        A namespace target does not identify a running executable. Folder/open
        association and Shell.Windows are supplementary evidence only after launch;
        they never match a pre-existing window or any shared browser/PWA process.
        """
        if (app.kind != "appsfolder" or not getattr(app, "shell_namespace", "")
            or not getattr(app, "shell_handler_executable", "") or not app.signature
            or "._crx." in app.target.casefold()):
            return None
        candidates = [window for window in windows if window["hwnd"] not in previous
                      and window_is_main(window) and window.get("on_current_desktop") is True
                      and window.get("pid") and not window.get("app_id")
                      and window.get("shell_folder") is True
                      and same_executable(window.get("executable"), app.shell_handler_executable)]
        if len(candidates) != 1 or candidates[0]["hwnd"] != self.gui.GetForegroundWindow():
            return None
        window = candidates[0]
        bindings = getattr(self, "_shell_window_bindings", {})
        self._shell_window_bindings = {**bindings, window["hwnd"]: {
            "app_id": app.id, "signature": app.signature, "pid": window["pid"],
            "executable": window["executable"]}}
        return self.with_launch_identity(window)

    def has_interactive_client(self, hwnd):
        """Event/tray/notification HWNDs are not application input surfaces."""
        try:
            left, top, right, bottom = self.gui.GetClientRect(hwnd)
            # WS_EX_NOACTIVATE explicitly declares a non-activating surface.
            if self.gui.GetWindowLong(hwnd, -20) & 0x08000000:
                return False
            if right > left and bottom > top:
                return True
            # Minimized application windows can report a zero client rectangle.
            # Their normal restore bounds preserve identity without admitting
            # zero-size event/tray windows or treating them as ready for input.
            if self.gui.IsIconic(hwnd):
                left, top, right, bottom = self.gui.GetWindowPlacement(hwnd)[4]
                return right > left and bottom > top
            return False
        except Exception:
            return False

    def observe(self, query=""):
        wins = [window for window in self.windows() if window.get("process", "").casefold() not in CONTROLLER_HOSTS]
        hwnd = self.target or self.gui.GetForegroundWindow()
        if not self.gui.IsWindow(hwnd):
            self.target = 0
            hwnd = self.gui.GetForegroundWindow()
        pending = getattr(self, "_launch_pending_app", None)
        if pending is not None:
            current = next((w for w in wins if w["hwnd"] == hwnd), None)
            foreground = self.gui.GetForegroundWindow()
            replacement = next((w for w in wins if w["hwnd"] == foreground
                                and window_is_main(w)
                                and window_matches_app(pending, w)), None)
            if current is not None and not window_matches_app(pending, current):
                self._launch_pending_app = None
            elif replacement is not None:
                # A launch can expose a transient bootstrap HWND before the real
                # app takes foreground. Follow only this pending catalog identity.
                hwnd = self.target = replacement["hwnd"]
                self._app_windows = {**getattr(self, "_app_windows", {}), pending.id: hwnd}
        dialog = self.foreground_dialog(hwnd)
        if dialog:
            hwnd = self.target = dialog
        result = Observation(hwnd, self.gui.GetWindowText(hwnd) if hwnd else "", wins,
                             interaction_ready=False,
                             target_focused=bool(hwnd and self.gui.GetForegroundWindow() == hwnd))
        if not hwnd:
            return result
        try:
            self.ensure_safe(hwnd)
        except Exception:
            # Observation of an inaccessible foreground must not prevent opening a safe application.
            result.foreground = 0
            result.title = ""
            result.target_focused = False
            result.notes.append(
                "Current foreground is inaccessible or protected; no input candidates allowed."
            )
            return result
        try:
            self._controls = {}
            window = self.desktop.window(handle=hwnd).wrapper_object()
            for c in self.bounded_descendants(window):
                try:
                    if not c.is_visible():
                        continue
                    heading = self.heading_metadata(c)
                    if heading:
                        result.landmarks.append(heading)
                        result.interaction_ready = True
                        continue
                    patterns = self.pattern_operations(c)
                    enabled = bool(c.is_enabled())
                    if (
                        not patterns and c.element_info.control_type
                        not in (
                            "Button",
                            "MenuItem",
                            "TabItem",
                            "CheckBox",
                            "RadioButton",
                            "Hyperlink",
                            "ComboBox",
                            "ListItem",
                            "TreeItem",
                            "DataItem",
                            "Edit",
                        )
                    ):
                        continue
                    name = c.element_info.name
                    if c.element_info.control_type == "Edit":
                        self.check_password(c)
                    if not name and not patterns:
                        continue
                    rid = tuple(c.element_info.runtime_id or ())
                    r = c.rectangle()
                    meta = {
                        "name": name,
                        "type": c.element_info.control_type,
                        "runtime_id": list(rid),
                        "rect": [r.left, r.top, r.right, r.bottom],
                        "window_chrome": self.is_window_chrome(c),
                        "enabled": enabled,
                        "patterns": patterns,
                    }
                    if meta["type"] == "TabItem":
                        meta["navigation_selection"] = self.navigation_selection(c)
                    if self.current_page(c):
                        meta["current_page"] = True
                    if not meta["window_chrome"] and (name.strip() or meta["type"] in (
                            "Edit", "ComboBox", "CheckBox", "RadioButton")):
                        result.interaction_ready = True
                    try:
                        accelerator = c.element_info.element.CurrentAcceleratorKey
                        if accelerator and isinstance(accelerator, str):
                            meta["accelerator"] = accelerator[:80]
                    except Exception:
                        pass
                    try:
                        meta["parent_runtime_id"] = list(c.parent().element_info.runtime_id or ())
                    except Exception:
                        pass
                    if meta["type"] in ("ListItem", "DataItem", "TreeItem"):
                        try:
                            meta["invokable"] = c.iface_invoke is not None
                        except Exception:
                            pass
                    for key, interface, attribute in (
                        ("selected", "iface_selection_item", "CurrentIsSelected"),
                        ("checked", "iface_toggle", "CurrentToggleState"),
                        ("expanded", "iface_expand_collapse", "CurrentExpandCollapseState"),
                    ):
                        try:
                            value = getattr(getattr(c, interface), attribute)
                            meta[key] = bool(value) if key == "selected" else value
                        except Exception:
                            pass
                    if enabled and rid:
                        result.controls.append(meta)
                        self._controls[rid] = c
                    else:
                        result.state_controls.append(meta)
                except Exception:
                    continue
        except Exception:
            result.notes.append("Accessibility tree unavailable; OCR can be used for explicit click labels.")
        count = len(result.controls)
        result.coverage = dict(getattr(self, "_perception_coverage", {}))
        result.coverage.update(actionable_observed=count, state_observed=len(result.state_controls))
        result.state_controls = relevant_first(result.state_controls, query, limit=40)
        result.landmarks = relevant_first(result.landmarks, query, limit=20)
        result.controls = relevant_first(actionable_controls(result.controls), query)
        self._controls = {tuple(control["runtime_id"]): self._controls[tuple(control["runtime_id"])] for control in result.controls}
        if count > len(result.controls):
            result.notes.append(f"Ranked {count} visible actionable controls before retaining {len(result.controls)}; use an exact label for focused perception.")
        if result.interaction_ready:
            self._launch_pending_app = None
        return result

    def bounded_descendants(self, window, limit=5000, budget=2.5):
        """Traverse scoped children, never materialize a full descendant tree first.

        The supervising actor bounds a provider call that itself hangs. Cache
        each wrapper's properties locally during this single observation.
        """
        started = time.monotonic()
        coverage = self._perception_coverage = {"visited": 0, "truncated": False, "omitted_at_least": 0}
        if not callable(getattr(window, "children", None)):
            pending = iter(window.descendants())
            for control in pending:
                if coverage["visited"] >= limit or time.monotonic() - started >= budget:
                    coverage.update(truncated=True, omitted_at_least=1)
                    break
                coverage["visited"] += 1
                yield control
            return
        pending = deque((child, 1) for child in window.children())
        while pending:
            if coverage["visited"] >= limit or time.monotonic() - started >= budget:
                coverage.update(truncated=True, omitted_at_least=len(pending))
                break
            control, depth = pending.popleft()
            coverage["visited"] += 1
            try:
                control.element_info.set_cache_strategy(True)
            except (AttributeError, TypeError):
                pass
            yield control
            if depth >= 30:
                coverage.update(truncated=True, omitted_at_least=max(1, coverage["omitted_at_least"]))
                continue
            try:
                pending.extend((child, depth + 1) for child in control.children())
            except Exception:
                coverage["truncated"] = True

    @staticmethod
    def pattern_operations(control):
        result = []
        control_type = getattr(getattr(control, "element_info", None), "control_type", "")
        for interface, operations in (
            ("iface_invoke", ("activate",) if control_type in ("ListItem", "DataItem", "TreeItem") else ("invoke",)),
            ("iface_selection_item", ("select",)),
            ("iface_value", ("set_value",)),
            ("iface_toggle", ("set_toggle",)),
            ("iface_expand_collapse", ("expand", "collapse")),
            ("iface_scroll", ("scroll_container",)),
        ):
            try:
                pattern = getattr(control, interface)
                if pattern is not None:
                    if interface == "iface_value" and pattern.CurrentIsReadOnly:
                        continue
                    if interface == "iface_expand_collapse" and pattern.CurrentExpandCollapseState not in (0, 1):
                        continue
                    if interface == "iface_scroll" and not pattern.CurrentVerticallyScrollable:
                        continue
                    result.extend(operations)
            except Exception:
                pass
        return result

    @staticmethod
    def heading_metadata(control):
        """Observe structural heading names, never document/field values."""
        if control.element_info.control_type not in ("Text", "Group", "Pane", "Custom"):
            return None
        try:
            element = control.element_info.element
            if element.CurrentIsPassword:
                return None
            role = element.GetCurrentPropertyValue(30101)  # UIA_AriaRolePropertyId
            level = element.GetCurrentPropertyValue(30173)  # UIA_HeadingLevelPropertyId
            heading_level = level - 80050 if isinstance(level, int) and 80051 <= level <= 80059 else 0
            if role != "heading" and not heading_level:
                return None
            name = control.element_info.name
            if not name:
                return None
            return {"name": name, "type": control.element_info.control_type,
                    "role": "heading", "heading_level": heading_level,
                    "runtime_id": list(control.element_info.runtime_id or ())}
        except Exception:
            return None  # An optional property does not remove valid action controls.

    @staticmethod
    def current_page(control):
        """Keep only an explicit current-page flag, never raw ARIA properties."""
        try:
            properties = control.element_info.element.GetCurrentPropertyValue(30102)
            # Escaped/duplicate properties are ambiguous; absence is safer than false proof.
            if not isinstance(properties, str) or len(properties) > 4096 or "\\" in properties:
                return False
            current = [value.strip() for item in properties.split(";")
                       for key, separator, value in (item.partition("="),)
                       if separator and key.strip() == "current"]
            return current == ["page"]
        except Exception:
            return False

    @staticmethod
    def is_window_chrome(control):
        """Native titlebar buttons are not evidence that client content has loaded."""
        try:
            for _ in range(8):
                if control is None:
                    break
                info = control.element_info
                kind = info.control_type
                if kind == "TitleBar":
                    return True
                if (getattr(info, "framework_id", "") == "Chrome"
                    and getattr(info, "class_name", "") in ("WinCaptionButton", "WinCaptionButtonContainer")):
                    return True
                if kind in ("Window", "Document"):
                    break
                control = control.parent()
        except Exception:
            pass
        return False

    def foreground_dialog(self, hwnd):
        foreground = self.gui.GetForegroundWindow()
        if not hwnd or not foreground or foreground == hwnd:
            return 0
        try:
            import win32process

            if self.gui.GetClassName(foreground) == "#32770" and win32process.GetWindowThreadProcessId(foreground)[1] == win32process.GetWindowThreadProcessId(hwnd)[1]:
                self.ensure_safe(foreground)
                return foreground
        except Exception:
            pass
        return 0

    def ensure_safe(self, hwnd):
        if not self.gui.IsWindow(hwnd):
            raise AutomationError("Target window no longer exists.")
        if window_on_current_desktop(hwnd) is False:
            raise AutomationError("Target window is on another desktop; no input or activation is allowed.")
        if process_name(hwnd) in CONTROLLER_HOSTS:
            raise AutomationError("The running chat/controller host is excluded from automation.")
        import win32api
        import win32process
        import win32security

        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid == os.getpid():
            raise AutomationError("Cannot automate the assistant itself. Summon from the target application.")
        process = win32api.OpenProcess(0x1000, False, pid)
        try:
            token = win32security.OpenProcessToken(process, 0x8)
            try:
                if win32security.GetTokenInformation(token, win32security.TokenElevation):
                    raise AutomationError(
                        "Elevated applications are excluded. Run FlowPilot without administrator privileges."
                    )
            finally:
                token.Close()
        finally:
            process.Close()
        if process_name(hwnd) in ("consent.exe", "logonui.exe", "credentialuibroker.exe", "winlogon.exe"):
            raise AutomationError("Windows security and credential prompts cannot be automated.")
        # A secure input desktop is inaccessible to a standard process. Refuse rather than try elevation.
        from ctypes import wintypes

        user = ctypes.WinDLL("user32", use_last_error=True)
        user.OpenInputDesktop.restype = wintypes.HANDLE
        user.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user.CloseDesktop.argtypes = [wintypes.HANDLE]
        handle = user.OpenInputDesktop(0, False, 1)
        if not handle:
            raise AutomationError("Windows input desktop is unavailable or protected.")
        user.CloseDesktop(handle)

    def focus(self, hwnd, guard=None):
        if guard:
            guard()
        self.ensure_safe(hwnd)
        self._launch_pending_app = None
        w = self.desktop.window(handle=hwnd).wrapper_object()
        if self.gui.IsIconic(hwnd):
            if guard:
                guard()
            self.gui.ShowWindow(hwnd, 9)
        if guard:
            guard()
        w.set_focus()
        for _ in range(20):
            if guard:
                guard()
            if self.gui.GetForegroundWindow() == hwnd:
                break
            time.sleep(0.05)
            if guard:
                guard()
            try:
                self.gui.SetForegroundWindow(hwnd)
            except Exception:
                continue
        if self.gui.GetForegroundWindow() != hwnd:
            raise AutomationError(
                "Could not acquire the target foreground window. Focus it manually and retry."
            )
        if guard:
            guard()
        self.target = hwnd

    def window_ready(self, hwnd):
        if (
            not self.gui.IsWindow(hwnd)
            or not self.gui.IsWindowVisible(hwnd)
            or self.gui.IsIconic(hwnd)
            or window_cloaked(hwnd)
            or window_on_current_desktop(hwnd) is False
            or self.gui.GetForegroundWindow() != hwnd
            or not self.has_interactive_client(hwnd)
        ):
            return False
        left, top, right, bottom = self.gui.GetWindowRect(hwnd)
        return right > left and bottom > top

    def clean_close_state(self, hwnd):
        """Prove all Windows 11 Notepad tabs clean; unknown/localized state needs review."""
        import hashlib

        self.ensure_safe(hwnd)
        if process_name(hwnd) != "notepad.exe" or self.gui.GetWindowText(hwnd).startswith("*"):
            return None
        try:
            tabs = self.desktop.window(handle=hwnd).wrapper_object().descendants(control_type="TabItem")
            if not 1 <= len(tabs) <= 100:
                return None
            state = []
            for tab in tabs:
                name, rid = tab.element_info.name, tuple(tab.element_info.runtime_id or ())
                if not rid or not name.endswith(". Unmodified."):
                    return None
                state.append((rid, name))
            return hashlib.sha256(repr(state).encode()).hexdigest()
        except Exception:
            return None

    def safe_empty_input(self, hwnd, editor, text):
        self.check_password(editor)
        process = process_name(hwnd)
        if process in ("cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe"):
            return False
        if ("\r" in text or "\n" in text) and process != "notepad.exe":
            return False
        try:
            if editor.iface_value.CurrentIsReadOnly:
                return False
        except Exception:
            if process != "notepad.exe":
                return False
        return self.read_text(editor) == ""

    @staticmethod
    def navigation_selection(control):
        # Selecting an actual tab through SelectionItem is bounded navigation.
        # Do not classify arbitrary buttons or menus by a reassuring label.
        if control.element_info.control_type != "TabItem":
            return False
        try:
            return control.iface_selection_item is not None
        except Exception:
            return False

    def open_installed_app(self, app, catalog, project, cancel):
        if cancel.is_set():
            raise Cancelled("Cancelled before opening the installed application.")
        catalog.validate(app)
        self._launch_pending_app = None
        before = self.windows()
        previous = {w["hwnd"] for w in before}
        existing = [w for w in before if window_matches_app(app, w)]
        main = [w for w in existing if window_is_main(w) and not window_cloaked(w["hwnd"])]
        remembered = getattr(self, "_app_windows", {}).get(app.id)
        if not project and main:
            foreground = self.gui.GetForegroundWindow()
            window = next(
                (w for w in main if w["hwnd"] == self.target),
                next(
                    (w for w in main if w["hwnd"] == remembered),
                    next((w for w in main if w["hwnd"] == foreground), main[-1]),
                ),
            )
            self.focus(window["hwnd"])
            if cancel.is_set():
                raise Cancelled("Cancelled while focusing the installed application.")
            identity = any(
                w["hwnd"] == window["hwnd"] and window_matches_app(app, w) for w in self.windows()
            )
            if not identity or not self.window_ready(window["hwnd"]):
                return Result(False, "Existing app window changed or was not ready; no duplicate launch attempted")
            self._app_windows = {**getattr(self, "_app_windows", {}), app.id: window["hwnd"]}
            return Result(True, f"Focused existing {app.name} window")
        if not project and existing:
            if not all(window_can_reactivate(app, w) for w in existing):
                raise AutomationError("Application has a dialog or a window on another desktop; no extra instance launched.")
            # A shell-cloaked package on the current desktop needs its registered
            # activation path. Never focus the hidden frame or alter its cloak.
            identity = {w["hwnd"]: (w.get("pid"), w.get("class_name"), w.get("app_id")) for w in existing}
            for window in existing:
                self.ensure_safe(window["hwnd"])
            current = [w for w in self.windows() if window_matches_app(app, w)]
            if (identity != {w["hwnd"]: (w.get("pid"), w.get("class_name"), w.get("app_id")) for w in current}
                    or not all(window_can_reactivate(app, w) for w in current)):
                raise AutomationError("Packaged window identity or desktop changed before activation.")
        if cancel.is_set():
            raise Cancelled("Cancelled before launching the installed application.")
        catalog.launch(app, project)
        def launch_process_alive():
            # A dispatched heavyweight app (a real browser with a large profile)
            # can paint its first window slowly. While its process is alive the
            # launch is real, just slow; only a dead launch fails at 12 seconds.
            import psutil

            names = {name.casefold() for name in app.process_names}
            executable = app.executable or getattr(app.shortcut, "target", "")
            if executable:
                names.add(Path(executable).name.casefold())
            if not names:
                return False
            try:
                return any((proc.info["name"] or "").casefold() in names
                           for proc in psutil.process_iter(["name"]))
            except psutil.Error:
                return False

        for attempt in range(300):
            if cancel.wait(0.1):
                raise Cancelled("Cancelled while waiting for the installed application.")
            if attempt == 120 and not launch_process_alive():
                break
            after = self.windows()
            matches = [
                w for w in after if window_matches_app(app, w)
                and window_is_main(w) and not window_cloaked(w["hwnd"])
            ]
            if not matches:
                shell_window = self._bind_shell_launch(app, previous, after)
                if shell_window is not None:
                    matches = [shell_window]
            if project:
                matches = [
                    w
                    for w in matches
                    if w["hwnd"] not in previous and Path(project).name.casefold() in w["title"].casefold()
                ]
            if not matches:
                continue
            foreground = self.gui.GetForegroundWindow()
            fresh = [w for w in matches if w["hwnd"] not in previous]
            window = next((w for w in matches if w["hwnd"] == foreground), (fresh or matches)[-1])
            self.focus(window["hwnd"])
            if cancel.wait(0.15):
                raise Cancelled("Cancelled while checking application readiness.")
            if not self.window_ready(window["hwnd"]):
                continue
            self._app_windows = {**getattr(self, "_app_windows", {}), app.id: window["hwnd"]}
            self._launch_pending_app = app
            return Result(True, f"Opened {app.name}: {window['title']}")
        return Result(
            False, f"{app.name} was dispatched, but no matching application window appeared within "
                   + ("30" if attempt >= 120 else "12") + " seconds"
        )

    @staticmethod
    def control_context(control):
        """Bound container labels distinguish repeated buttons; document contents stay local."""
        context = []
        for _ in range(4):
            try:
                control = control.parent()
                if control is None:
                    break
                info = control.element_info
                if info.control_type in ("Group", "Pane", "Button", "TabItem", "ToolBar") and info.name:
                    context.append({"name": info.name, "type": info.control_type})
                if info.control_type in ("Window", "Document"):
                    break
            except Exception:
                break
        return context

    def control(self, args, hwnd):
        self.ensure_safe(hwnd)
        rid = tuple(args["runtime_id"])
        # Re-find from the same window, not a stale wrapper cached before confirmation.
        window = self.desktop.window(handle=hwnd).wrapper_object()
        criteria = {"title_re": "^" + re.escape(args["name"]) + (".*" if len(args["name"]) == 120 else "$")}
        if args.get("type"):
            criteria["control_type"] = args["type"]
        try:
            matches = window.descendants(**criteria)
        except TypeError:
            # Minimal wrapper implementations may not expose provider-side filters.
            matches = window.descendants()
        for c in matches:
            if tuple(c.element_info.runtime_id or ()) == rid:
                r = c.rectangle()
                if (
                    c.element_info.name != args["name"]
                    or [r.left, r.top, r.right, r.bottom] != args["rect"]
                    or "_scope_context" in args and self.control_context(c) != args["_scope_context"]
                ):
                    break
                if c.is_visible() and c.is_enabled():
                    return c
        raise StaleBinding("Control changed after selection; a fresh binding is required.")

    def _focused_uia_control(self, hwnd):
        """O(1) UIA GetFocusedElement lookup strictly verified to belong to target hwnd."""
        gui = getattr(self, "gui", None)
        desktop = getattr(self, "desktop", None)
        if not hasattr(desktop, "window") or not hasattr(gui, "GetAncestor") or not hasattr(gui, "GetForegroundWindow"):
            return None
        try:
            if gui.GetForegroundWindow() != hwnd:
                return None
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_defines import IUIA
            from pywinauto.uia_element_info import UIAElementInfo

            iuia = IUIA().iuia
            element = iuia.GetFocusedElement()
            if element is None:
                return None
            # Walk UIA ancestors until an owning Win32 HWND is found; never trust
            # PID alone because one process can own multiple windows or dialogs.
            walker = iuia.ControlViewWalker
            node = element
            owned = False
            for _ in range(32):
                if node is None:
                    break
                native_hwnd = int(node.CurrentNativeWindowHandle or 0)
                if native_hwnd:
                    if native_hwnd == hwnd or gui.GetAncestor(native_hwnd, 2) == hwnd:
                        owned = True
                    break
                node = walker.GetParentElement(node)
            if not owned:
                return None
            wrapper = UIAWrapper(UIAElementInfo(element))
            if wrapper.is_visible() and wrapper.is_enabled():
                return wrapper
        except Exception:
            return None
        return None

    def _typed_descendants(self, window, control_types=(), limit=5000):
        if control_types:
            found = []
            seen = set()
            supported = True
            for control_type in control_types:
                try:
                    batch = window.descendants(control_type=control_type)
                except TypeError:
                    supported = False
                    break
                for item in batch:
                    info = getattr(item, "element_info", None)
                    rid = tuple(getattr(info, "runtime_id", None) or ()) if info is not None else ()
                    key = rid or id(item)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append(item)
                    if len(found) >= limit:
                        return found
            if supported:
                return found
        return list(self.bounded_descendants(window, limit=limit))

    def editor(self, hwnd):
        focused = self._focused_uia_control(hwnd)
        if focused is not None and getattr(focused.element_info, "control_type", "") in ("Edit", "Document"):
            try:
                read_only = bool(focused.iface_value.CurrentIsReadOnly)
            except Exception:
                read_only = False
            if not read_only and "password" not in getattr(focused.element_info, "class_name", "").lower():
                return focused
        window = self.desktop.window(handle=hwnd).wrapper_object()
        matches = []
        for e in self._typed_descendants(window, ("Edit", "Document")):
            if e.element_info.control_type in ("Edit", "Document") and e.is_visible() and e.is_enabled():
                try:
                    if e.iface_value.CurrentIsReadOnly:
                        continue
                except Exception:
                    pass
                if getattr(e.element_info, "class_name", "").lower().find("password") >= 0:
                    continue
                try:
                    if e.has_keyboard_focus():
                        return e
                except Exception:
                    pass
                matches.append(e)
        if len(matches) == 1:
            return matches[0]
        raise NoAvailableControl("No unique editable field. Focus a text field first.")

    @staticmethod
    def editor_metadata(editor):
        r = editor.rectangle()
        return {
            "runtime_id": list(editor.element_info.runtime_id or ()),
            "name": editor.element_info.name,
            "type": editor.element_info.control_type,
            "rect": [r.left, r.top, r.right, r.bottom],
        }

    @staticmethod
    def check_password(editor):
        try:
            is_password = editor.element_info._element.CurrentIsPassword
        except Exception:
            raise AutomationError("Password status cannot be determined; field excluded.") from None
        if is_password:
            raise AutomationError("Password fields cannot be automated.")

    def bound_editor(self, hwnd, metadata):
        window = self.desktop.window(handle=hwnd).wrapper_object()
        target_type = metadata.get("type")
        candidates = [window, *self._typed_descendants(window, (target_type,) if target_type else ())]
        for editor in candidates:
            if (
                getattr(editor, "element_info", None) is not None
                and list(editor.element_info.runtime_id or ()) == metadata["runtime_id"]
                and self.editor_metadata(editor) == metadata
                and editor.is_visible()
                and editor.is_enabled()
            ):
                self.check_password(editor)
                return editor
        raise AutomationError("Approved text field changed; submit the command again.")

    def focused_control(self, hwnd):
        focused = self._focused_uia_control(hwnd)
        if focused is not None:
            self.check_password(focused)
            return focused
        window = self.desktop.window(handle=hwnd).wrapper_object()
        for control in [window, *self.bounded_descendants(window)]:
            if control.has_keyboard_focus() and control.is_visible() and control.is_enabled():
                self.check_password(control)
                return control
        raise AutomationError("Keyboard focus/password status cannot be determined; no keys sent.")

    def guard_point(self, hwnd, x, y):
        hit = self.gui.WindowFromPoint((x, y))
        if not hit or self.gui.GetAncestor(hit, 3) != self.gui.GetAncestor(hwnd, 3):
            raise AutomationError("Coordinate is covered by a different window; move the overlay and retry.")

    @staticmethod
    def read_text(editor):
        try:
            if editor.handle and editor.class_name().casefold() == "edit":
                value = win32_text(editor.handle)
                if value is not None:
                    return value
        except (AttributeError, OSError):
            pass
        try:
            return editor.iface_value.CurrentValue
        except Exception:
            try:
                return editor.iface_text.DocumentRange.GetText(-1).rstrip("\r\n")
            except Exception:
                return None

    def selection_all(self, editor):
        """Verify the selection boundaries, without relying on a changed window."""
        self.check_password(editor)
        try:
            pattern = editor.iface_text
            selected = pattern.GetSelection()
            if selected.Length != 1:
                return False
            current, document = selected.GetElement(0), pattern.DocumentRange
            return (
                current.CompareEndpoints(0, document, 0) == 0
                and current.CompareEndpoints(1, document, 1) == 0
            )
        except Exception:
            pass
        if not editor.handle or editor.class_name().casefold() != "edit":
            return None
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendMessageTimeoutW
        send.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send.restype = wintypes.LPARAM
        start, end, result = wintypes.DWORD(), wintypes.DWORD(), ctypes.c_size_t()
        # EM_GETSEL is a system message; Windows marshals these DWORD pointers.
        if not send(
            editor.handle,
            0x00B0,
            ctypes.addressof(start),
            ctypes.addressof(end),
            2,
            500,
            ctypes.byref(result),
        ):
            return None
        text = self.read_text(editor)
        if text is None:
            return None
        return start.value == 0 and end.value == len(text.encode("utf-16-le")) // 2

    def select_all(self, editor):
        self.check_password(editor)
        if self.selection_all(editor) is True:
            return Result(True, "All text is already selected")
        try:
            editor.iface_text.DocumentRange.Select()
        except Exception:
            if editor.handle and editor.class_name().casefold() == "edit":
                self.gui.SendMessage(editor.handle, 0x00B1, 0, -1)  # EM_SETSEL
            else:
                self.input.hotkey("ctrl", "a")
        for _ in range(10):
            if self.selection_all(editor) is True:
                return Result(True, "Full text selection verified")
            time.sleep(0.05)
        return Result(False, "Full text selection could not be verified")

    def type_text(self, hwnd, text, metadata=None, require_empty=False, empty_value="", cancel=None, guard=None):
        from pywinauto.uia_defines import NoPatternInterfaceError

        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before further text input; dispatched text is not replayed.")

        def wait(delay):
            if cancel is not None:
                if cancel.wait(delay):
                    check()
            else:
                time.sleep(delay)

        def input_guard():
            check()
            if guard:
                guard()
            check()

        check()
        _check_not_shell(hwnd)
        if not isinstance(empty_value, str) or empty_value.strip("\u200b"):
            raise AutomationError("An empty field value can contain only rich-text boundary markers.")
        self.focus(hwnd)
        editor = self.bound_editor(hwnd, metadata) if metadata else self.editor(hwnd)
        self.check_password(editor)
        editor.set_focus()
        for _ in range(40):
            if editor.has_keyboard_focus() and self.gui.GetForegroundWindow() == hwnd:
                break
            wait(0.05)
        else:
            return Result(False, "Approved text field could not receive focus; no text was entered")
        before = self.read_text(editor)
        if before is None:
            return Result(False, "Text field has no readable value; no text was entered")
        if require_empty and before != empty_value:
            raise AutomationError("Text field is no longer empty; review replacing its text before retrying.")
        if before == text:
            return Result(True, "Text field already contains the requested text", operation="set_value",
                          effect_verified=True, evidence={"value_sha256": hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()})
        input_guard()
        try:
            editor.set_edit_text(text)
        except (AttributeError, NotImplementedError, NoPatternInterfaceError):
            # Clipboard supports Unicode. It is restored only if still unchanged by the user.
            self.paste(text, hwnd, editor, cancel=cancel, guard=guard)
        def matches(value):
            return isinstance(value, str) and value.replace("\r\n", "\n") == text.replace("\r\n", "\n")

        after = self.read_text(editor)
        for _ in range(20):
            if matches(after):
                break
            check()
            wait(0.05)
            after = self.read_text(editor)
        return Result(
            matches(after),
            "Text field content verified"
            if matches(after)
            else "Text entry did not match the expected readable value",
            operation="set_value", effect_verified=matches(after),
            evidence={"value_sha256": hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()} if matches(after) else {},
        )

    def clear_text(self, hwnd, metadata=None, cancel=None, guard=None):
        """Clear all text in a bound non-password, non-shell editor and verify readback empty."""
        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before clearing text.")

        def wait(delay):
            if cancel is not None:
                if cancel.wait(delay):
                    check()
            else:
                time.sleep(delay)

        def input_guard():
            check()
            if guard:
                guard()
            check()

        check()
        _check_not_shell(hwnd)
        self.focus(hwnd)
        editor = self.bound_editor(hwnd, metadata) if metadata else self.editor(hwnd)
        self.check_password(editor)
        editor.set_focus()
        for _ in range(40):
            if editor.has_keyboard_focus() and self.gui.GetForegroundWindow() == hwnd:
                break
            wait(0.05)
        else:
            return Result(False, "Approved text field could not receive focus; nothing cleared")
        before = self.read_text(editor)
        if before is None:
            return Result(False, "Text field has no readable value; nothing cleared")
        empty_sha = hashlib.sha256(b"").hexdigest()
        if before == "":
            return Result(
                True,
                "Text field is already empty",
                operation="clear_text",
                effect_verified=True,
                evidence={"value_sha256": empty_sha},
            )
        input_guard()
        cleared_via_value = False
        try:
            editor.set_edit_text("")
            cleared_via_value = self.read_text(editor) == ""
        except Cancelled:
            raise
        except Exception:
            cleared_via_value = False
        if not cleared_via_value:
            input_guard()
            selected = self.select_all(editor)
            if not selected.verified:
                return Result(False, "Could not select all text before clearing; nothing deleted")
            input_guard()
            self.input.press("backspace")
        after = self.read_text(editor)
        for _ in range(20):
            if after == "":
                break
            check()
            wait(0.05)
            after = self.read_text(editor)
        cleared = after == ""
        return Result(
            cleared,
            "Text field cleared and verified empty" if cleared else "Text field could not be cleared",
            operation="clear_text",
            effect_verified=cleared,
            evidence={"value_sha256": empty_sha} if cleared else {},
        )

    def keys_target(self, hwnd, keys):
        """Resolve the best non-password control for keyboard shortcuts without stealing focus."""
        normalized = [str(k).lower() for k in keys]
        if normalized == ["ctrl", "a"]:
            return self.editor(hwnd)
        if normalized in (["ctrl", "c"], ["ctrl", "x"], ["ctrl", "v"], ["ctrl", "z"], ["ctrl", "y"]):
            try:
                focused = self.focused_control(hwnd)
                ctype = getattr(getattr(focused, "element_info", None), "control_type", "")
                if ctype not in ("", "Window", "Pane", "Button", "ToolBar", "TitleBar", "MenuBar"):
                    return focused
            except AutomationError:
                focused = None
            try:
                return self.editor(hwnd)
            except AutomationError:
                if focused is not None:
                    return focused
        return self.focused_control(hwnd)

    def dispatch_keys(self, hwnd, keys, control, *, safe_keys=False, cancel=None, guard=None):
        """Send a validated keyboard shortcut and verify its real effect (including clipboard ops)."""
        _check_not_shell(hwnd)
        normalized = [str(k).lower() for k in keys]
        control.set_focus()
        if guard:
            guard()
        if not control.has_keyboard_focus():
            raise AutomationError("Bound keyboard control did not receive focus; no keys sent.")
        if normalized == ["ctrl", "a"] and safe_keys:
            return self.select_all(control)
        before_fp = self.fingerprint(hwnd)
        tracks_clip = normalized in (["ctrl", "c"], ["ctrl", "x"])
        before_clip = clipboard_sequence_number() if tracks_clip else None
        before_text = None
        if getattr(getattr(control, "element_info", None), "control_type", "") in ("Edit", "Document"):
            try:
                self.check_password(control)
                before_text = self.read_text(control)
            except Exception:
                before_text = None
        self.input.hotkey(*["winleft" if k == "win" else k for k in normalized])
        if cancel is not None:
            if cancel.wait(0.25):
                raise Cancelled("Cancelled after keyboard shortcut dispatch.")
        else:
            time.sleep(0.25)
        if guard:
            guard()
        if normalized == ["ctrl", "c"]:
            clip_changed = False
            if before_clip is not None:
                for _ in range(6):
                    now_clip = clipboard_sequence_number()
                    if now_clip is not None and now_clip != before_clip:
                        clip_changed = True
                        break
                    if cancel is not None:
                        if cancel.wait(0.05):
                            raise Cancelled("Cancelled while verifying clipboard copy.")
                    else:
                        time.sleep(0.05)
            if clip_changed:
                return Result(
                    True,
                    "Copied selection to clipboard (verified)",
                    operation="keys",
                    evidence_class="code",
                    effect_verified=True,
                )
            if before_text == "":
                return Result(
                    False,
                    "Text field is empty; nothing copied",
                    operation="keys",
                    evidence_class="operation",
                    effect_verified=False,
                )
            changed = self.fingerprint(hwnd) != before_fp
            return Result(
                changed,
                "Desktop accessibility state changed" if changed else "Copy dispatched; clipboard did not change",
                operation="keys",
                evidence_class="operation",
                effect_verified=False,
            )
        if normalized == ["ctrl", "x"]:
            now_clip = clipboard_sequence_number() if before_clip is not None else None
            clip_changed = before_clip is not None and now_clip is not None and now_clip != before_clip
            after_text = self.read_text(control) if before_text is not None else None
            text_changed = before_text is not None and after_text is not None and after_text != before_text
            if clip_changed or text_changed:
                return Result(
                    True,
                    "Cut selection to clipboard (verified)",
                    operation="keys",
                    evidence_class="code",
                    effect_verified=True,
                )
        if normalized in (["ctrl", "v"], ["ctrl", "z"], ["ctrl", "y"]) and before_text is not None:
            after_text = self.read_text(control)
            if after_text is not None and after_text != before_text:
                return Result(
                    True,
                    "Editor text updated (verified)",
                    operation="keys",
                    evidence_class="code",
                    effect_verified=True,
                )
        changed = self.fingerprint(hwnd) != before_fp
        return Result(
            changed,
            "Desktop accessibility state changed" if changed else "Input dispatched; resulting state cannot be verified",
            operation="keys",
            evidence_class="operation",
            effect_verified=False,
        )

    def paste(self, text, hwnd=None, editor=None, cancel=None, guard=None):
        import win32clipboard

        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before paste input; dispatched text is not replayed.")
            if guard:
                guard()
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before paste input; dispatched text is not replayed.")

        check()
        if hwnd is not None and (self.gui.GetForegroundWindow() != hwnd or not editor.has_keyboard_focus()):
            raise AutomationError("Approved paste target lost focus; no text was entered.")

        old = None
        for _ in range(10):
            try:
                win32clipboard.OpenClipboard()
                break
            except Exception:
                check()
                time.sleep(0.05)
        else:
            raise AutomationError("Clipboard is busy.")
        try:
            if win32clipboard.IsClipboardFormatAvailable(13):
                old = win32clipboard.GetClipboardData(13)
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, 13)
        finally:
            win32clipboard.CloseClipboard()
        try:
            check()
            if hwnd is not None and (
                self.gui.GetForegroundWindow() != hwnd or not editor.has_keyboard_focus()
            ):
                raise AutomationError("Approved paste target lost focus before input; no keys were sent.")
            self.input.hotkey("ctrl", "v")
            time.sleep(0.2)
        finally:
            # Restore text clipboard even on a refused input. Rich formats cannot
            # be reconstructed; do not overwrite a clipboard changed by the user.
            if old is not None:
                try:
                    win32clipboard.OpenClipboard()
                    if win32clipboard.GetClipboardData(13) == text:
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardText(old, 13)
                    win32clipboard.CloseClipboard()
                except Exception:
                    try:
                        win32clipboard.CloseClipboard()
                    except Exception:
                        pass

    def save_document(self, hwnd, path, cancel):
        if process_name(hwnd) != "notepad.exe":
            raise AutomationError("Verified Save As currently supports Notepad only.")
        if path.exists():
            raise AutomationError(
                "Destination already exists. Choose a new filename; overwrite is deliberately refused."
            )
        self.focus(hwnd)
        content = self.read_text(self.editor(hwnd))
        self.input.hotkey("ctrl", "shift", "s")
        dialog = None
        for _ in range(40):
            if cancel.wait(0.1):
                raise Cancelled("Cancelled while waiting for Save As. Dialog may remain open.")
            # Common Save As dialogs have class #32770 across localized Windows builds.
            dialogs = [
                w
                for w in self.desktop.window(handle=hwnd).wrapper_object().descendants(control_type="Window")
                if w.is_visible() and process_name(w.handle) == "notepad.exe" and w.class_name() == "#32770"
            ]
            dialogs += [
                w
                for w in self.desktop.windows(class_name="#32770")
                if w.is_visible()
                and process_name(w.handle) == "notepad.exe"
                and (self.gui.GetWindow(w.handle, 4) == hwnd or w.handle == hwnd)
            ]
            if dialogs:
                dialog = dialogs[-1]
                break
        if dialog is None:
            return Result(False, "Notepad Save As dialog did not appear")
        self.ensure_safe(dialog.handle)
        # UIA automation id 1001 is the filename edit in the Windows common file dialog.
        edits = [e for e in dialog.descendants(control_type="Edit") if e.element_info.automation_id == "1001"]
        if not edits:
            return Result(False, "Save As filename field not found; dialog left for manual handling")
        # Common file dialogs maintain internal filename state that WM_SETTEXT/ValuePattern
        # alone does not reliably update. Send real edit input, then verify the displayed value.
        self.focus(dialog.handle)
        # Keep the document as the sequence target after the modal closes.
        self.target = hwnd
        edits[0].set_focus()
        for _ in range(20):
            if edits[0].has_keyboard_focus():
                break
            if cancel.wait(0.05):
                raise Cancelled("Cancelled before filename entry.")
        else:
            return Result(False, "Save As filename field could not receive keyboard focus; save not invoked")
        self.input.hotkey("ctrl", "a")
        self.paste(str(path), dialog.handle, edits[0])
        for _ in range(20):
            if self.read_text(edits[0]) == str(path):
                break
            if cancel.wait(0.05):
                raise Cancelled("Cancelled before save dispatch.")
        if self.read_text(edits[0]) != str(path):
            return Result(False, "Save As filename did not match the approved destination; save not invoked")
        buttons = [
            b for b in dialog.descendants(control_type="Button") if b.element_info.automation_id == "1"
        ]
        if not buttons:
            return Result(False, "Save As button not found; dialog left for manual handling")
        if path.exists():
            raise AutomationError("Destination appeared during Save As; refusing overwrite.")
        buttons[0].invoke()
        for _ in range(50):
            if cancel.wait(0.1):
                raise Cancelled("Cancelled after save dispatch. Check the destination before retrying.")
            if path.is_file():
                raw = path.read_bytes()
                decoded = None
                for encoding in ("utf-8-sig", "utf-16", "cp1252"):
                    try:
                        decoded = raw.decode(encoding).replace("\r\n", "\n").rstrip("\n")
                        break
                    except UnicodeError:
                        continue
                return Result(
                    content is not None and decoded == content.replace("\r\n", "\n").rstrip("\n"),
                    "Saved file content verified: " + str(path),
                )
        return Result(False, "Save dispatched; destination file did not appear")

    def fingerprint(self, hwnd):
        import hashlib

        if not self.gui.IsWindow(hwnd):
            return ("closed",)
        w = self.desktop.window(handle=hwnd).wrapper_object()
        names = []
        for c in w.descendants()[:150]:
            try:
                state = [c.element_info.control_type, c.element_info.name[:100]]
                try:
                    state.append(("keyboard_focus", c.has_keyboard_focus()))
                    state.append(("selected", bool(c.iface_selection_item.CurrentIsSelected)))
                except Exception:
                    pass
                try:
                    state.append(("toggle", c.iface_toggle.CurrentToggleState))
                except Exception:
                    pass
                try:
                    state.append(
                        (
                            "scroll",
                            c.iface_scroll.CurrentHorizontalScrollPercent,
                            c.iface_scroll.CurrentVerticalScrollPercent,
                        )
                    )
                except Exception:
                    pass
                if c.element_info.control_type in ("Edit", "Document"):
                    try:
                        self.check_password(c)
                        text = self.read_text(c)
                        if text is not None:
                            state.append(("value_hash", hashlib.sha256(text.encode()).hexdigest()))
                        selections = c.iface_text.GetSelection()
                        state.append(
                            (
                                "selection_hash",
                                tuple(hashlib.sha256(s.GetText(-1).encode()).hexdigest() for s in selections),
                            )
                        )
                    except Exception:
                        pass
                    try:
                        state.append(("scrollbar", repr(self.gui.GetScrollInfo(c.handle, 1))))
                    except Exception:
                        pass
                    try:
                        state.append(("selection", self.gui.SendMessage(c.handle, 0x00B0, 0, 0)))
                        state.append(("first_visible_line", self.gui.SendMessage(c.handle, 0x00CE, 0, 0)))
                        state.append(("scroll_position", self.gui.GetScrollPos(c.handle, 1)))
                    except Exception:
                        pass
                names.append(tuple(state))
            except Exception:
                pass
        return self.gui.GetWindowText(hwnd), tuple(names)

    def click(self, action, cancel=None, guard=None):
        from pywinauto.uia_defines import NoPatternInterfaceError

        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled("Cancelled before further native input; dispatched input is not replayed.")

        def wait(delay):
            if cancel is not None:
                if cancel.wait(delay):
                    check()
            else:
                time.sleep(delay)

        def input_guard():
            check()
            if guard:
                guard()
            check()

        check()
        self.focus(action.target_hwnd)
        args = action.args
        if args.get("ocr"):
            hits = self.vision.find_text(args["label"], args["rect"])
            check()
            if not any(h["x"] == args["x"] and h["y"] == args["y"] for h in hits):
                raise AutomationError("OCR target changed after confirmation.")
            self.guard_point(action.target_hwnd, args["x"], args["y"])
            input_guard()
            self.input.click(
                args["x"],
                args["y"],
                clicks=2 if args.get("button") == "double click" else 1,
                button="right" if args.get("button") == "right click" else "left",
            )
        else:
            c = self.control(args, action.target_hwnd)
            check()
            control_type = getattr(getattr(c, "element_info", None), "control_type", "")
            if control_type in ("TabItem", "ListItem", "RadioButton", "TreeItem", "DataItem") and args.get("button") not in ("double click", "right click"):
                try:
                    selection = c.iface_selection_item
                    selected = bool(selection.CurrentIsSelected)
                except (AttributeError, NotImplementedError, NoPatternInterfaceError):
                    selection = None
                if selection is not None:
                    if not selected:
                        input_guard()
                        selection.Select()
                    for _ in range(20):
                        check()
                        try:
                            if self.control(args, action.target_hwnd).iface_selection_item.CurrentIsSelected:
                                return Result(True, "Requested item selection verified")
                        except Exception:
                            return Result(False, "Selection dispatched once; selected item no longer exposes a receipt")
                        wait(0.05)
                    return Result(False, "Selection dispatched once; requested item is not selected")
            if args.get("_navigation_select"):
                if not self.navigation_selection(c) or args.get("button") in ("double click", "right click"):
                    raise AutomationError("Selected control is no longer safe tab navigation.")
                input_guard()
                c.iface_selection_item.Select()
                for _ in range(20):
                    check()
                    try:
                        if self.control(args, action.target_hwnd).iface_selection_item.CurrentIsSelected:
                            return Result(True, "Requested tab selection verified")
                    except Exception:
                        return Result(False, "Tab selection dispatched once; current receipt unavailable")
                    wait(0.05)
                return Result(False, "Requested tab was not selected")
            if control_type in ("CheckBox", "Button") and args.get("button") not in ("double click", "right click"):
                try:
                    toggle = c.iface_toggle
                    before_toggle = toggle.CurrentToggleState
                except (AttributeError, NotImplementedError, NoPatternInterfaceError):
                    toggle = None
                if toggle is not None:
                    input_guard()
                    toggle.Toggle()
                    for _ in range(20):
                        check()
                        try:
                            if self.control(args, action.target_hwnd).iface_toggle.CurrentToggleState != before_toggle:
                                return Result(True, "Requested control toggle state verified")
                        except Exception:
                            return Result(False, "Toggle dispatched once; current receipt unavailable")
                        wait(0.05)
                    return Result(False, "Toggle dispatched once; requested control state did not change")
            if args.get("button") in ("double click", "right click"):
                r = c.rectangle()
                self.guard_point(action.target_hwnd, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
                input_guard()
                c.click_input(
                    button="right" if args["button"] == "right click" else "left",
                    double=args["button"] == "double click",
                )
            else:
                try:
                    input_guard()
                    c.invoke()
                    check()
                    dialog = self.foreground_dialog(action.target_hwnd)
                    if dialog:
                        self.target = dialog
                    elif getattr(self, "gui", None) and self.gui.GetForegroundWindow() not in (0, action.target_hwnd):
                        return Result(False, "Invocation accepted but another application took foreground; no further input",
                                      operation="invoke", evidence_class="operation", effect_verified=False)
                    return Result(True, "UIA invocation accepted; requested goal effect needs fresh evidence",
                                  operation="invoke", evidence_class="operation", effect_verified=False,
                                  evidence={"dialog_hwnd": dialog} if dialog else {})
                except (AttributeError, NotImplementedError, NoPatternInterfaceError):
                    r = c.rectangle()
                    self.guard_point(action.target_hwnd, (r.left + r.right) // 2, (r.top + r.bottom) // 2)
                    input_guard()
                    c.click_input()
        for _ in range(10):
            wait(0.1)
            check()
            dialog = self.foreground_dialog(action.target_hwnd)
            if dialog:
                self.target = dialog
                return Result(True, "New foreground dialog in the target application verified")
        return Result(False, "Click dispatched; semantic result not observable")
