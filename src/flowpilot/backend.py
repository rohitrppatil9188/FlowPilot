import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote_plus

from .apps import AppCatalog
from .browser import validate_url
from .browser_page import BrowserPage
from .capabilities import direct_action
from .config import known_folders
from .files import FileTools, PathBoundary
from .journal import TaskJournal, fingerprint
from .lifecycle import AppLifecycle
from .local_search import LocalSearch, MediaTools, media_identity, resolve_media
from .messages import MessageTools
from .models import Action, AutomationError, Cancelled, NoAvailableControl, Observation, Result, StaleBinding
from .native import SETTINGS, NativeDesktop, matching_controls, window_is_main, window_matches_app
from .native_browser import NativeBrowserTools
from .navigation import FolderNavigation, resolve_folder
from .vision import Vision


class WindowsBackend:
    candidate_inputs_read_only = True

    @staticmethod
    def direct_action(step, candidates):
        return direct_action(step, candidates)

    def __init__(self, config):
        self.config = config
        self.boundary = PathBoundary(config.file_roots, known_folders())
        self.files = FileTools(self.boundary)
        self.vision = Vision(config.tesseract)
        self.native = NativeDesktop(self.vision)
        self.messages = MessageTools(self.native)
        self.navigation = FolderNavigation(self.native)
        self.local_search = LocalSearch()
        self.media = MediaTools(self.native)
        self.candidate_cancel = threading.Event()
        self.browser = BrowserPage(config.runtime, channel=config.browser_channel or None)
        self.native_browser = NativeBrowserTools(self.native)
        self.browser_mode = getattr(config, "browser_mode", "auto")
        self._active_browser = None
        self.lifecycle = AppLifecycle(self.native)
        self.journal = TaskJournal(config.runtime / "tasks")
        self.apps = AppCatalog()
        from .uia_worker import UIAWorker

        self.uia = UIAWorker(timeout=getattr(config, "uia_timeout", 5.0)) if getattr(config, "uia_isolation", True) else None
        if self.uia is not None:
            self.native.focus = self._focus_window
            self.native.clean_close_state = self._clean_close_state

    def _window_request(self, hwnd, kind="", args=None):
        import win32process

        return {"hwnd": hwnd, "pid": win32process.GetWindowThreadProcessId(hwnd)[1],
                "title": self.native.gui.GetWindowText(hwnd), "owner_pid": os.getpid(),
                "kind": kind, "args": args or {}}

    def _focus_window(self, hwnd):
        response = self.uia.call("focus", self._window_request(hwnd), cancel=self.candidate_cancel)
        if response.get("focused") is not True:
            raise AutomationError("The supervised target window did not receive foreground.")
        self.native.target = hwnd
        self.native._launch_pending_app = None

    def _clean_close_state(self, hwnd):
        return self.uia.call("clean_close_state", self._window_request(hwnd),
                             cancel=self.candidate_cancel).get("state")

    def _resolve_explorer_subfolder(self, name, prior_folder=None):
        """Resolve a real subfolder inside the active File Explorer directory (or prior_folder)."""
        cleaned = re.sub(r"\s+folder$", "", str(name or "").strip(), flags=re.I).strip()
        if not cleaned or any(sep in cleaned for sep in ("/", "\\", ":")):
            return None
        base = prior_folder
        if base is None:
            nav = getattr(self, "navigation", None)
            if nav is not None and callable(getattr(nav, "current_folder", None)):
                try:
                    base = nav.current_folder()
                except Exception:
                    base = None
        if base is None:
            return None
        try:
            base_path = resolve_folder(str(base), self.boundary.aliases)
        except Exception:
            return None
        target_norm = " ".join(re.findall(r"\w+", cleaned.casefold()))
        if not target_norm:
            return None
        try:
            with os.scandir(base_path) as entries:
                for count, entry in enumerate(entries):
                    if count >= 400:
                        break
                    if not entry.name or entry.name.startswith((".", "$")):
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    entry_norm = " ".join(re.findall(r"\w+", entry.name.casefold()))
                    if entry_norm == target_norm:
                        return Path(entry.path)
        except OSError:
            return None
        return None

    def preflight(self, plan):
        if any(step.kind == "refresh_apps" for step in plan.steps):
            self.apps.refresh()
        prior_folder = None
        for step in plan.steps:
            if step.kind == "open_path":
                try:
                    prior_folder = resolve_folder(step.args["path"], self.boundary.aliases)
                except Exception:
                    prior_folder = None
                continue
            if step.kind == "open_app" and not self.apps.exact(step.args["app"]):
                self.apps.refresh()
                if self.apps.exact(step.args["app"]):
                    continue
                subfolder = self._resolve_explorer_subfolder(step.args["app"], prior_folder=prior_folder)
                if subfolder is not None:
                    prior_folder = subfolder
                    continue
                names = self.apps.names()
                raise AutomationError(
                    f"No installed application matches {step.args['app']!r}. "
                    + "Use List apps to see the discovered names. "
                    + (
                        "Available examples: " + ", ".join(names[:8])
                        if names
                        else "Windows app discovery returned no entries."
                    )
                )

    def observe(self, query=""):
        helper = getattr(self, "uia", None)
        if helper is not None:
            from dataclasses import asdict

            pending = getattr(self.native, "_launch_pending_app", None)
            snapshot = helper.call("observe", {"hwnd": self.native.target, "query": query,
                "pending_app": asdict(pending) if pending is not None else None,
                "owner_pid": os.getpid()}, cancel=self.candidate_cancel)
            observation = Observation(**snapshot)
            # Shell COM belongs to this STA caller, never the isolated UIA MTA.
            # Merge its role/location evidence directly without re-enumerating every desktop window.
            observation.windows = self._merge_sta_shell_windows(observation.windows)
            observation.windows = [self.native.with_launch_identity(window) for window in observation.windows]
            observation.uia_generation = helper.generation
            self.native.target = observation.foreground
            if observation.interaction_ready:
                self.native._launch_pending_app = None
        else:
            observation = self.native.observe(query=query) if query else self.native.observe()
        active = getattr(self, "_active_browser", None)
        if active and active[0] == "managed":
            browser = self.browser.observe(query=query) if query else self.browser.observe()
            return Observation(title=browser["title"], windows=observation.windows, browser=browser,
                               notes=["Current browser actions target the explicitly selected managed Page."])
        if active and active[0] == "native" and observation.foreground == active[1]:
            observation.browser = self.native_browser.observe(active[1])
        return observation

    @staticmethod
    def merge_shell_metadata(observed, parent):
        current = {window["hwnd"]: window for window in parent}
        merged = []
        for window in observed:
            match = current.get(window["hwnd"])
            if match and all(match.get(key) == window.get(key) for key in ("pid", "title", "class_name")):
                window = {**window, **{key: match[key] for key in ("shell_folder", "folder_path") if key in match}}
            merged.append(window)
        return merged

    def _merge_sta_shell_windows(self, observed):
        if not observed:
            return observed
        gui = getattr(self.native, "gui", None)
        if gui is None:
            return observed
        import win32process

        from .native import same_executable, shell_folder_windows

        shell_windows = shell_folder_windows()
        if not shell_windows:
            return observed
        merged = []
        for window in observed:
            hwnd = window.get("hwnd")
            shell_window = shell_windows.get(hwnd)
            if shell_window and same_executable(window.get("executable"), shell_window.get("executable")):
                try:
                    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                    class_name = gui.GetClassName(hwnd) if hasattr(gui, "GetClassName") else ""
                    if (
                        pid == window.get("pid")
                        and class_name == window.get("class_name")
                        and gui.GetWindowText(hwnd) == window.get("title")
                    ):
                        window = {**window, "shell_folder": True, "folder_path": shell_window["path"]}
                except Exception:
                    pass
            merged.append(window)
        return merged

    def observe_goal(self, context):
        from .goals import scoped_apps
        from .native import CONTROLLER_HOSTS

        catalog = getattr(self, "apps", None)
        if catalog is not None:
            progress = getattr(self, "goal_progress", None)
            named = scoped_apps(context, catalog.snapshot(), progress)
            current = next((item for item in getattr(progress, "requirements", ()) if not item.verified), None)
            if not named and current is not None and current.kind in ("open_app", "visit"):
                # If File Explorer is currently focused and the requested target matches a real
                # subfolder inside the open Explorer directory, observe that Explorer window
                # instead of returning an empty observation (allows "Open test 3" inside D:\).
                gui = getattr(self.native, "gui", None)
                windows_fn = getattr(self.native, "windows", None)
                fg = gui.GetForegroundWindow() if gui is not None else 0
                raw_target = self.native.target
                if raw_target and gui is not None and callable(getattr(gui, "IsWindow", None)) and not gui.IsWindow(raw_target):
                    raw_target = 0
                all_windows = list(windows_fn()) if callable(windows_fn) else []
                if all_windows and not any(w.get("shell_folder") is True for w in all_windows):
                    try:
                        all_windows = self._merge_sta_shell_windows(all_windows)
                    except Exception:
                        pass
                shell_win = next(
                    (
                        w
                        for w in all_windows
                        if w.get("hwnd") == (raw_target or fg)
                        and w.get("shell_folder") is True
                        and w.get("folder_path")
                    ),
                    None,
                )
                if shell_win is None and fg and fg != raw_target:
                    shell_win = next(
                        (
                            w
                            for w in all_windows
                            if w.get("hwnd") == fg
                            and w.get("shell_folder") is True
                            and w.get("folder_path")
                        ),
                        None,
                    )
                if shell_win is not None:
                    from .arguments import _current_shell_folder_children

                    probe = Observation(foreground=shell_win["hwnd"], windows=[shell_win])
                    if _current_shell_folder_children(probe, current.text):
                        observation = self.native.observe(query=context.command) if getattr(self, "_active_browser", None) else self.observe(query=context.command)
                        matched = [w for w in observation.windows if w.get("hwnd") == shell_win["hwnd"]]
                        if matched:
                            observation.windows = [{**matched[0], "shell_folder": True, "folder_path": shell_win["folder_path"]}]
                        else:
                            observation.windows = [dict(shell_win)]
                        if not observation.foreground:
                            observation.foreground = shell_win["hwnd"]
                        return observation
                return Observation(notes=["Requested application has no exact discovered identity; no unrelated app was inspected."])
            if named:
                windows = [window for window in self.native.windows()
                           if window.get("process", "").casefold() not in CONTROLLER_HOSTS
                           and any(window_matches_app(entry, window) for entry in named)]
                target = self.native.target or self.native.gui.GetForegroundWindow()
                if not any(window["hwnd"] == target for window in windows):
                    return Observation(windows=windows,
                        notes=["Named application is outside the current target; open or focus its exact identity before in-app input."])
                observation = self.observe(query=context.command)
                observation.windows = [window for window in observation.windows
                                       if any(window_matches_app(entry, window) for entry in named)]
                return observation
        return self.observe(query=context.command)

    def app_windows(self, app):
        """Read an exact catalog app's Win32 identities without client observation or focus."""
        self.apps.validate(app)
        return [window for window in self.native.windows() if window_matches_app(app, window)]

    def set_target(self, hwnd):
        if hwnd != self.native.target:
            self.native._launch_pending_app = None
        if hwnd != self.native.target and getattr(self, "browser_mode", "auto") == "auto":
            self._active_browser = None
        self.native.target = hwnd

    _NO_OBSERVATION_STEPS = frozenset({
        "open_app", "open_path", "open_location", "open_media", "find_local",
        "volume", "brightness", "mute", "settings", "mkdir", "copy", "move", "rename", "delete",
        "wait", "wait_file", "screenshot", "browser_mode", "list_apps", "list_windows",
        "list_controls", "refresh_apps",
    })
    _WINDOW_ONLY_STEPS = frozenset({
        "quit_app", "close_window", "focus_window", "minimize_window",
        "maximize_window", "restore_window",
    })

    def observe_for(self, step):
        from .native_operations import OPERATIONS

        if step.kind in self._NO_OBSERVATION_STEPS:
            return Observation()
        if step.kind in self._WINDOW_ONLY_STEPS:
            from .native import CONTROLLER_HOSTS

            wins = [w for w in self.native.windows() if w.get("process", "").casefold() not in CONTROLLER_HOSTS]
            gui = self.native.gui
            hwnd = self.native.target or gui.GetForegroundWindow()
            if hwnd and not gui.IsWindow(hwnd):
                self.native.target = 0
                hwnd = gui.GetForegroundWindow()
            pending = getattr(self.native, "_launch_pending_app", None)
            if pending is not None:
                current = next((w for w in wins if w["hwnd"] == hwnd), None)
                foreground = gui.GetForegroundWindow()
                replacement = next((w for w in wins if w["hwnd"] == foreground
                                    and window_is_main(w)
                                    and window_matches_app(pending, w)), None)
                if current is not None and not window_matches_app(pending, current):
                    self.native._launch_pending_app = None
                elif replacement is not None:
                    hwnd = self.native.target = replacement["hwnd"]
                    self.native._app_windows = {**getattr(self.native, "_app_windows", {}), pending.id: hwnd}
            if hasattr(self.native, "foreground_dialog") and hwnd:
                dialog = self.native.foreground_dialog(hwnd)
                if dialog:
                    hwnd = self.native.target = dialog
            title = ""
            if hwnd:
                try:
                    if hasattr(self.native, "ensure_safe"):
                        self.native.ensure_safe(hwnd)
                    title = gui.GetWindowText(hwnd)
                except Exception:
                    hwnd = 0
                    title = ""
            return Observation(
                foreground=hwnd,
                title=title,
                windows=wins,
                target_focused=bool(hwnd and gui.GetForegroundWindow() == hwnd),
            )
        if step.kind in OPERATIONS:
            return self.observe(query=step.args.get("label", ""))
        if step.kind in ("browser_fill", "browser_click", "browser_result", "browse", "web_search") or step.kind == "type_text" and getattr(self, "_active_browser", None) == ("managed", 0):
            if getattr(self, "browser_mode", "auto") == "managed" or getattr(self, "_active_browser", None) == ("managed", 0):
                if not self.browser.page:
                    if step.kind in ("browse", "web_search"):
                        return Observation(browser={"mode": "managed"})
                    raise AutomationError("Navigate in the managed browser before selecting its controls.")
                if self.browser.page.url == "about:blank" and step.kind in ("browse", "web_search"):
                    return Observation(browser={"mode": "managed", "url": "about:blank"})
                browser = self.browser.observe(query=step.args.get("label", step.args.get("query", "")))
                return Observation(title=browser["title"], browser=browser,
                                   notes=["Action targets the selected managed Page."])
            if (step.kind in ("browse", "web_search")
                    and getattr(self, "browser_mode", "auto") == "native"):
                # Personal-browser navigation opens through the OS default handler;
                # no UIA page-document capability is required or waited for.
                return Observation(browser={"mode": "native"})
            query = step.args.get("label", "")
            observation = self.native.observe(query=query) if query else self.native.observe()
            mode, _, hwnd = self._browser_binding(observation)
            if mode == "native":
                observation.browser = self.native_browser.observe(hwnd)
                return observation
            if not self.browser.page:
                return observation
            browser = self.browser.observe()
            return Observation(
                title=browser["title"],
                windows=observation.windows,
                browser=browser,
                notes=["Action targets the managed browser DOM; native desktop focus is unrelated."],
            )
        if step.kind in ("click", "fill_field"):
            return self.observe(query=step.args["label"])
        if step.kind in ("type_text", "clear_text", "keys", "save_document") and getattr(self, "uia", None) is not None:
            return self.observe()
        return self.native.observe()

    def _browser_binding(self, observation):
        import time

        preference = getattr(self, "browser_mode", "auto")
        active = getattr(self, "_active_browser", None)
        if preference == "managed" or observation.browser.get("mode") == "managed" or active == ("managed", 0):
            return "managed", self.browser.page_binding() if self.browser.page else None, 0
        hwnd = observation.foreground or (active[1] if active and active[0] == "native" else 0)
        if hwnd:
            # A cold-started real browser paints its address bar after its frame;
            # wait briefly for the capability instead of failing the command.
            for attempt in range(30 if preference == "native" else 1):
                try:
                    return "native", self.native_browser.bind(hwnd), hwnd
                except AutomationError as exc:
                    if preference != "native" or attempt == 29:
                        if preference == "native" or self.native_browser.is_registered(hwnd):
                            raise AutomationError(
                                "Selected native browser lacks a safe current UIA address/tab/document capability. "
                                "Resolve its loading state, or explicitly say Use managed browser."
                            ) from exc
                        break
                    time.sleep(0.5)
        if preference == "native":
            raise AutomationError("Focus a browser with native UIA capabilities before this command.")
        return "managed", self.browser.page_binding() if self.browser.page else None, 0

    def candidates(self, step, observation):
        def make(*values, **kwargs):
            from dataclasses import replace

            action = Action(*values, **kwargs)
            if action.target_hwnd:
                import win32process

                arguments = dict(action.args)
                arguments["_pid"] = win32process.GetWindowThreadProcessId(action.target_hwnd)[1]
                arguments["_title"] = self.native.gui.GetWindowText(action.target_hwnd)
                return replace(action, args=arguments)
            return action

        args, kind = dict(step.args), step.kind
        hwnd = observation.foreground
        from .native_operations import OPERATIONS

        if kind in OPERATIONS:
            if not getattr(self, "uia", None) or not observation.uia_generation:
                raise AutomationError("Typed UIA operation requires a current supervised observation.")
            matches = [c for c in observation.controls if c.get("enabled", True)
                       and kind in c.get("patterns", ())
                       and (list(args["runtime_id"]) == c.get("runtime_id") if "runtime_id" in args
                            else c.get("name", "").casefold() == args.get("label", "").casefold())]
            return [make(f"u{i}", kind, {"control": dict(control),
                **{k: v for k, v in args.items() if k not in ("runtime_id", "label")},
                "_navigation_select": kind == "select" and control.get("type") == "TabItem"
                    and control.get("navigation_selection") is True,
                "foreground": hwnd, "_uia_bound": True, "_uia_generation": observation.uia_generation},
                f"{kind.replace('_', ' ')} {control.get('name') or 'unnamed supported control'!r} in {observation.title!r}", hwnd)
                for i, control in enumerate(matches)]
        if kind == "type_text" and observation.browser.get("mode") == "managed":
            return [make(f"a{i}", "browser_fill", {**args, **match}, "Type supplied text into the currently focused managed field")
                    for i, match in enumerate(self.browser.focused_candidates())]
        if kind == "browser_mode":
            if args.get("mode") not in ("auto", "native", "managed"):
                raise AutomationError("Unsupported browser mode.")
            return [make("a0", kind, args, "Use " + args["mode"] + " browser routing")]
        if kind in ("browse", "web_search", "browser_result"):
            if (kind != "browser_result" and getattr(self, "browser_mode", "auto") == "native"
                    and callable(getattr(self.native_browser, "open_default", None))):
                args["url"] = validate_url(args.get("url") or "https://www.google.com/search?q=" + quote_plus(args["query"]))
                return [make("a0", kind, {**args, "_browser_mode": "native", "_shell_url": True},
                             kind + " in the personal browser via the OS default handler")]
            mode, binding, browser_hwnd = self._browser_binding(observation)
            local = {"_browser_mode": mode, "_native_browser": binding} if mode == "native" else {
                "_browser_mode": mode, "_managed_page": binding}
            if kind == "browser_result":
                links = self.native_browser.link_candidates(browser_hwnd, args["query"]) if mode == "native" else self.browser.link_candidates(args["query"])
                return [make(f"a{i}", kind, {**args, **local, "_link": link, "url": link["_href"], "_ambiguous": link.get("_ambiguous", False)},
                             f"Open current link {link['name']!r}: {link['href']} ({mode} browser)", browser_hwnd)
                        for i, link in enumerate(links)]
            args["url"] = validate_url(args.get("url") or "https://www.google.com/search?q=" + quote_plus(args["query"]))
            return [make("a0", kind, {**args, **local}, kind + " in " + mode + " browser", browser_hwnd)]
        if kind in ("click", "fill_field", "browser_click", "browser_fill") and observation.browser.get("mode") == "managed":
            if args.get("button") or args.get("scope"):
                raise AutomationError("Managed DOM commands require an exact ordinary click or field label.")
            browser_kind = "browser_fill" if kind in ("fill_field", "browser_fill") else "browser_click"
            matches = self.browser.candidates(browser_kind, args["label"], reset=not args.get("_append_bindings", False))
            return [make(f"a{i}", browser_kind, {**args, **match}, f"{browser_kind} {args['label']!r} in the managed Page")
                    for i, match in enumerate(matches)]
        if kind in ("browser_click", "browser_fill"):
            if observation.browser.get("mode") != "native":
                raise AutomationError("No selected browser context; navigate or choose a browser mode first.")
            from dataclasses import replace

            from .models import Intent

            native_kind = "fill_field" if kind == "browser_fill" else "click"
            binding = self.native_browser.bind(hwnd)
            controls = [control for control in observation.controls if self.native_browser.page_control(
                self.native.control(control, hwnd), hwnd)]
            actions = self.candidates(Intent(native_kind, args), replace(observation, controls=controls, browser={}))
            return [replace(action, args={**action.args, "_native_browser": binding}) for action in actions]
        if (kind in ("click", "type_text", "fill_field", "keys", "save_document", "clear_text")
            and getattr(self, "uia", None) is not None and observation.uia_generation and hwnd):
            if kind == "save_document":
                args["path"] = str(self.boundary.resolve(args["path"], operation="save_document"))
            choices = [args]
            if kind in ("click", "fill_field"):
                controls = [control for control in observation.controls if kind == "click"
                            or control.get("type") in ("Edit", "ComboBox", "Document")]
                choices = [{**args, "control": control} for control in matching_controls(args["label"], controls)[:10]]
                if not choices:
                    raise NoAvailableControl("No matching structured control; visual discovery requires an explicit scope.")
            actions = []
            for index, choice in enumerate(choices):
                metadata = self.uia.call("bind_input", self._window_request(hwnd, kind, choice),
                    cancel=self.candidate_cancel, generation=observation.uia_generation)
                bound = {**args, **metadata, "_actor_bound": True, "_uia_generation": observation.uia_generation}
                actions.append(make(f"l{index}", "type_text" if kind == "fill_field" else kind, bound,
                                    f"{kind} in {observation.title!r}", hwnd))
            return actions
        file_keys = (
            ("path",)
            if kind in ("mkdir", "delete", "save_document", "wait_file")
            else (("source", "destination") if kind in ("copy", "move", "rename") else ())
        )
        if kind in ("copy", "move"):
            cur_dir = None
            nav = getattr(self, "navigation", None)
            if nav is not None and callable(getattr(nav, "current_folder", None)):
                try:
                    cur_dir = nav.current_folder()
                except Exception:
                    cur_dir = None
            for k in ("source", "destination"):
                raw_val = args.get(k, "")
                head = raw_val.replace("\\", "/").split("/", 1)[0].lower()
                if raw_val and head not in self.boundary.aliases and not Path(raw_val).is_absolute() and cur_dir is not None:
                    args[k] = str(Path(cur_dir) / raw_val)
        for key in file_keys:
            if key == "destination" and kind in ("copy", "move"):
                resolved_dst = self.boundary.resolve(args[key], allow_root=True, operation=kind)
                if resolved_dst.is_dir():
                    resolved_dst = self.boundary.resolve(resolved_dst / Path(args["source"]).name, operation=kind)
                else:
                    resolved_dst = self.boundary.resolve(args[key], operation=kind)
                args[key] = str(resolved_dst)
                continue
            resolved = self.boundary.resolve(args[key], operation=kind)
            args[key] = str(resolved)
            if kind == "mkdir" and not any(resolved.is_relative_to(root) for root in self.boundary.roots):
                args["_outside_roots"] = True
        if kind == "open_path":
            args["path"] = str(resolve_folder(args["path"], self.boundary.aliases))
        if kind == "find_local":
            root = self.navigation.current_folder() if args["root"] == "@current_folder" else resolve_folder(args["root"])
            found = self.local_search.find(root, args["query"], args["mode"], self.candidate_cancel)
            if not found.paths:
                raise AutomationError("No matching local item found in accessible folders" + ("; search coverage was incomplete, narrow the folder or name." if found.partial else ". Try another spoken name or drive."))
            results = []
            for i, path in enumerate(found.paths):
                kind = "open_path" if args["mode"] == "folders" else "open_media"
                binding = {"path": str(path), "query": args["query"], "_search_root": str(root), "_search_partial": found.partial,
                           "_search_skipped_directories": found.skipped_directories, "_search_skipped_entries": found.skipped_entries}
                if kind == "open_media":
                    binding["_media_id"] = media_identity(resolve_media(path))
                results.append(make(f"a{i}", kind, binding, f"Open discovered {args['mode']}: {path}" + (" (incomplete search coverage; more matches may exist)" if found.partial else "")))
            return results
        if kind == "open_media":
            raw = args["path"].replace("\\", "/").split("/", 1)
            alias = self.boundary.aliases.get(raw[0].casefold())
            path = Path(alias) / raw[1] if alias and len(raw) == 2 else Path(args["path"])
            args["path"] = str(resolve_media(path))
            args["_media_id"] = media_identity(Path(args["path"]))
        if kind == "open_location":
            args["_parsing_name"] = self.navigation.location(args["location"])
        if kind == "open_app":
            if args.get("project"):
                raise AutomationError("Project-specific launch recipes are disabled; use discovered application controls.")
            matches = self.apps.exact(args["app"])
            if args.get("_catalog_id"):
                matches = [app for app in matches if app.id == args["_catalog_id"]]
            if not matches and not args.get("_catalog_id"):
                subfolder = self._resolve_explorer_subfolder(args["app"])
                if subfolder is not None:
                    return [
                        make(
                            "a0",
                            "open_path",
                            {"path": str(subfolder)},
                            f"Open subfolder {subfolder.name!r}: {subfolder}",
                        )
                    ]
            return [
                make(
                    f"a{i}",
                    kind,
                    {
                        **args,
                        "_app_id": app.id,
                        "_app_signature": app.signature,
                        "_ambiguous": len(matches) > 1,
                        "_launch_details": {
                            "name": app.name,
                            "target": app.target,
                            "executable": app.executable,
                            "arguments": app.shortcut.arguments if app.shortcut else list(app.arguments),
                        },
                    },
                    f"Open installed application {app.name!r} ({app.kind})",
                )
                for i, app in enumerate(matches)
            ]
        if kind == "send_message":
            if not hwnd:
                raise AutomationError("Open the target chat application before sending a message.")
            editor, button = self.messages.bind(hwnd, args["text"])
            return [make("a0", kind, {**args, "_editor": editor, "_send_button": button}, f"Send the exact supplied message using {button['name']!r} in {observation.title!r}", hwnd)]
        if kind in ("list_apps", "refresh_apps", "list_windows", "list_controls"):
            return [make("a0", kind, args, kind.replace("_", " "))]
        if kind == "quit_app":
            installed = self.apps.search(args["app"])
            if not installed:
                raise AutomationError("No installed app identity matches this quit command. Use List apps for its registered name.")
            results = []
            for app in installed[:10]:
                binding = self.lifecycle.bind([app], observation.windows)
                results.append(make(f"a{len(results)}", kind, {**args, "_lifecycle": binding, "_ambiguous": len(installed) > 1},
                    f"Gracefully quit {app.name!r}: {len(binding['windows'])} windows, {len(binding['processes'])} matching processes; verify process exit"))
            return results
        if kind in ("close_window", "focus_window", "minimize_window", "maximize_window", "restore_window"):
            target = args["target"]
            installed = self.apps.search(target) if target not in ("current window", "window") else []
            if installed:
                matches = [
                    w for w in observation.windows if any(window_matches_app(app, w) for app in installed)
                ]
                if kind == "close_window" and not matches:
                    return [
                        make(
                            "a0",
                            kind,
                            {
                                **args,
                                "_already_closed": True,
                                "_closed_app_ids": [app.id for app in installed],
                            },
                            "No matching app window is open; closing is already satisfied",
                        )
                    ]
            else:
                matches = [
                    w
                    for w in observation.windows
                    if target in w["title"].lower()
                    or target in ("current window", "window")
                    and w["hwnd"] == hwnd
                    or (
                        target == "browser"
                        and str(w.get("process", "")).casefold()
                        in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe")
                    )
                ]
            # A sequence operates on the window established by its earlier step, never another same-app window.
            main = [w for w in matches if window_is_main(w)]
            if main:
                matches = main
            elif any(not window_is_main(w) for w in matches):
                raise AutomationError(
                    "Application has only a dialog or a window on another desktop. Resolve it before retrying."
                )
            current = [w for w in matches if w["hwnd"] == self.native.target]
            if current:
                matches = current
            return [
                make(
                    f"a{i}",
                    kind,
                    {
                        **args,
                        **(
                            {"_clean_close": self.native.clean_close_state(w["hwnd"])}
                            if kind == "close_window"
                            else {}
                        ),
                    },
                    f"{kind}: {w['title']} ({w['process']}, HWND {w['hwnd']})",
                    target_hwnd=w["hwnd"],
                    retry_safe=kind
                    in ("focus_window", "minimize_window", "maximize_window", "restore_window"),
                )
                for i, w in enumerate(matches[:10])
            ]
        if kind == "click":
            label = args["label"]
            matches = matching_controls(label, observation.controls)
            if args.get("scope"):
                scoped = []
                for meta in matches:
                    context = self.native.control_context(self.native.control(meta, hwnd))
                    if matching_controls(args["scope"], context):
                        scoped.append({**meta, "_scope_context": context})
                matches = scoped
                if not matches:
                    raise NoAvailableControl("No matching control in the requested container; no input was sent.")
            if matches:
                return [
                    make(
                        f"a{i}",
                        kind,
                        {
                            **args,
                            **m,
                            "_navigation_select": m["type"] == "TabItem"
                            and args.get("button") not in ("double click", "right click")
                            and self.native.navigation_selection(self.native.control(m, hwnd)),
                        },
                        f"Click {m['type']} {m['name']!r} at {m['rect']} in {observation.title!r}" + (f" inside {args['scope']!r}" if args.get("scope") else ""),
                        hwnd,
                    )
                    for i, m in enumerate(matches[:10])
                ]
            if not hwnd:
                return []
            if observation.controls and all(c["name"] in ("Minimize", "Maximize", "Restore", "Close") for c in observation.controls):
                raise NoAvailableControl("The window is visible but its app controls are still loading. No input was sent.")
            rect = self.native.gui.GetWindowRect(hwnd)
            hits = self.vision.find_text(label, rect)
            return [
                make(f"a{i}", kind, {**args, **h}, f"OCR click {label!r} at ({h['x']}, {h['y']})", hwnd)
                for i, h in enumerate(hits)
            ]
        if kind == "fill_field":
            matches = matching_controls(
                args["label"], [c for c in observation.controls if c["type"] in ("Edit", "ComboBox")]
            )
            actions = []
            for i, control in enumerate(matches[:10]):
                editor = self.native.control(control, hwnd)
                self.native.check_password(editor)
                actions.append(
                    make(
                        f"a{i}",
                        "type_text",
                        {
                            **args,
                            "_editor": self.native.editor_metadata(editor),
                            "_auto_input_empty": self.native.safe_empty_input(hwnd, editor, args["text"]),
                        },
                        f"Fill field {control['name']!r} in {observation.title!r}",
                        hwnd,
                    )
                )
            return actions
        if kind in ("browser_click", "browser_fill"):
            matches = self.browser.candidates(kind, args["label"])
            return [
                make(f"a{i}", kind, {**args, **m}, f"{kind} {args['label']!r} on {m['url']}, element {i}")
                for i, m in enumerate(matches)
            ]
        if kind in ("browse", "web_search"):
            args["url"] = validate_url(
                args.get("url") or "https://www.google.com/search?q=" + quote_plus(args["query"])
            )
        desktop_kinds = {"type_text", "clear_text", "keys", "scroll", "mouse_move", "mouse_click", "save_document"}
        if kind in desktop_kinds and not hwnd:
            raise AutomationError("No target window. Focus an application before summoning the palette.")
        if kind in ("type_text", "save_document", "clear_text"):
            self.native.ensure_safe(hwnd)
            editor = self.native.editor(hwnd)
            self.native.check_password(editor)
            args["_editor"] = self.native.editor_metadata(editor)
            if kind == "type_text":
                args["_auto_input_empty"] = self.native.safe_empty_input(hwnd, editor, args["text"])
        if kind == "keys":
            self.native.ensure_safe(hwnd)
            # Select All / clipboard shortcuts resolve a unique editor in this window
            # instead of firing against an unrelated toolbar button.
            control = (
                self.native.keys_target(hwnd, args["keys"])
                if hasattr(self.native, "keys_target")
                else (self.native.editor(hwnd) if args["keys"] == ["ctrl", "a"] else self.native.focused_control(hwnd))
            )
            self.native.check_password(control)
            args["_keys_control"] = self.native.editor_metadata(control)
            args["_safe_keys"] = args["keys"] in (["ctrl", "a"], ["ctrl", "c"]) and args["_keys_control"]["type"] in (
                "Edit",
                "Document",
            )
        if kind in ("delete", "move", "rename", "copy"):
            source = Path(args["path"] if kind == "delete" else args["source"])
            stat = source.stat()
            args["_file_id"] = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        description = kind + ": " + ", ".join(f"{k}={v!r}" for k, v in args.items() if k != "executable")
        if kind in desktop_kinds:
            description += f" → {observation.title!r} (HWND {hwnd})"
        return [
            make(
                "a0",
                kind,
                args,
                description,
                hwnd if kind in desktop_kinds else 0,
                retry_safe=kind in ("mkdir", "mute", "wait") or (kind in ("volume", "brightness") and "delta" not in args),
            )
        ]

    def validate(self, action):
        if action.kind == "visual_click":
            visual = getattr(self, "visual_runtime", None)
            if visual is None:
                raise AutomationError("Visual action has no configured runtime.")
            visual.validate(action, self.candidate_cancel)
            return
        if action.args.get("_actor_bound"):
            if action.kind == "save_document":
                self.boundary.resolve(action.args["path"], operation="save_document")
            self.uia.call("legacy_validate", self._uia_request(action), cancel=self.candidate_cancel,
                          generation=action.args["_uia_generation"])
            return
        if action.args.get("_uia_bound"):
            self.native.ensure_safe(action.target_hwnd)
            foreground = getattr(getattr(self.native, "gui", None), "GetForegroundWindow", None)
            if foreground is not None and foreground() != action.args.get("foreground", action.target_hwnd):
                raise StaleBinding("Target is in the background; focus its observed window before in-app input.")
            self.uia.call("validate", self._uia_request(action), cancel=self.candidate_cancel,
                          generation=action.args["_uia_generation"])
            return
        if action.target_hwnd:
            self.native.ensure_safe(action.target_hwnd)
            import win32process

            if win32process.GetWindowThreadProcessId(action.target_hwnd)[1] != action.args.get(
                "_pid"
            ):
                raise AutomationError("Target process changed after selection; no action was dispatched.")
            if self.native.gui.GetWindowText(action.target_hwnd) != action.args.get("_title"):
                raise StaleBinding("Target window changed after selection; a fresh binding is required.")
        if "_native_browser" in action.args:
            self.native_browser.validate(action.args["_native_browser"])
        if "_managed_page" in action.args:
            if action.args["_managed_page"] is not None:
                self.browser.validate_page(action.args["_managed_page"])
            elif self.browser.page is not None:
                raise AutomationError("A managed Page appeared after selection; review its exact context before navigation.")
        if "_link" in action.args:
            provider = self.native_browser if action.args["_browser_mode"] == "native" else self.browser
            provider.validate_link(action.args["_link"])
        if "_lifecycle" in action.args:
            for app in action.args["_lifecycle"]["_apps"]:
                self.apps.validate(app)
                if self.apps.get(app.id).signature != app.signature:
                    raise AutomationError("Installed application changed after quit selection.")
            self.lifecycle.validate(action.args["_lifecycle"])
        if "_editor" in action.args:
            editor = self.native.bound_editor(action.target_hwnd, action.args["_editor"])
            if action.args.get("_auto_input_empty") and self.native.read_text(editor) != "":
                raise AutomationError(
                    "Text field is no longer empty; review replacing its text before retrying."
                )
        if action.kind == "send_message":
            self.messages.validate(action.target_hwnd, action.args)
        if (
            action.args.get("_clean_close")
            and self.native.clean_close_state(action.target_hwnd) != action.args["_clean_close"]
        ):
            raise AutomationError("Unsaved-document state changed; review the window before retrying.")
        if action.args.get("_already_closed"):
            apps = [self.apps.get(app_id) for app_id in action.args["_closed_app_ids"]]
            if any(window_matches_app(app, window) for app in apps for window in self.native.windows()):
                raise AutomationError(
                    "A matching app window appeared after observation; submit the close command again."
                )
        if "_keys_control" in action.args:
            self.native.bound_editor(action.target_hwnd, action.args["_keys_control"])
        if "_file_id" in action.args:
            stat = Path(action.args.get("source") or action.args["path"]).stat()
            if (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size) != action.args["_file_id"]:
                raise AutomationError("Source file changed after selection; submit the command again.")
        if action.kind == "click" and not action.args.get("ocr"):
            control = self.native.control(action.args, action.target_hwnd)
            if action.args.get("_navigation_select") and not self.native.navigation_selection(control):
                raise AutomationError("Tab selection pattern changed; review this control before retrying.")
        if action.kind in ("browser_click", "browser_fill"):
            self.browser.validate(action.args)
        if action.kind in ("mkdir", "delete", "save_document", "wait_file"):
            self.boundary.resolve(action.args["path"], operation=action.kind)
        if action.kind == "open_path" and str(resolve_folder(action.args["path"])) != action.args["path"]:
            raise AutomationError("Selected folder changed after selection.")
        if action.kind == "open_media":
            path = resolve_media(action.args["path"])
            if str(path) != action.args["path"] or media_identity(path) != tuple(action.args["_media_id"]):
                raise AutomationError("Media file changed after selection; no file was opened.")
        if action.args.get("_search_root"):
            root = resolve_folder(action.args["_search_root"])
            if not Path(action.args["path"]).resolve(strict=True).is_relative_to(root):
                raise AutomationError("Discovered item now resolves outside the requested search folder.")
        if (
            action.kind == "open_location"
            and self.navigation.location(action.args["location"]) != action.args["_parsing_name"]
        ):
            raise AutomationError("Selected shell location changed after selection.")
        if action.kind in ("copy", "move", "rename"):
            self.boundary.resolve(action.args["source"], operation=action.kind)
            self.boundary.resolve(action.args["destination"], operation=action.kind)
        if action.kind in ("mouse_click", "mouse_move"):
            if not self.native.input.onScreen(action.args["x"], action.args["y"]):
                raise AutomationError(
                    "Coordinates must be on the primary monitor; use accessibility for other monitors."
                )
        if action.kind == "open_app":
            app = self.apps.get(action.args["_app_id"])
            self.apps.validate(app)
            if app.signature != action.args["_app_signature"]:
                raise AutomationError("Installed application changed after selection.")

    def recheck_checkpoint(self, step, stored):
        """Resume only capabilities with readable, comparable current receipts."""
        supported = {"wait", "mkdir", "volume", "mute", "open_app", "focus_window", "restore_window", "minimize_window", "maximize_window"}
        if step.kind not in supported:
            return False
        observation = self.native.observe()
        candidates = self.candidates(step, observation)
        if len(candidates) != 1 or candidates[0].args.get("_ambiguous"):
            return False
        action = candidates[0]
        if fingerprint({"kind": action.kind, "args": action.args, "hwnd": action.target_hwnd}) != stored["action_sha256"]:
            return False
        self.validate(action)
        if stored["status"] != "verified":
            return bool(action.retry_safe)
        if step.kind == "wait":
            return True
        if step.kind == "mkdir":
            return Path(action.args["path"]).is_dir()
        if step.kind in ("volume", "mute"):
            if step.kind == "volume" and "level" not in step.args:
                return False
            from pycaw.pycaw import AudioUtilities
            endpoint = AudioUtilities.GetSpeakers().EndpointVolume
            return abs(endpoint.GetMasterVolumeLevelScalar() * 100 - step.args["level"]) < 1 if step.kind == "volume" else bool(endpoint.GetMute()) == step.args["enabled"]
        if step.kind == "open_app":
            app = self.apps.get(action.args["_app_id"])
            return any(window_matches_app(app, window) and self.native.window_ready(window["hwnd"]) for window in self.native.windows())
        hwnd = action.target_hwnd
        if step.kind in ("focus_window", "restore_window"):
            return self.native.window_ready(hwnd)
        placement = self.native.gui.GetWindowPlacement(hwnd)[1]
        return placement in ((2, 6, 7) if step.kind == "minimize_window" else (3,))

    def read_requirement(self, requirement):
        """Registered local readers; a model cannot supply verification code."""
        args, hwnd = requirement.binding.get("args", {}), requirement.binding.get("hwnd", 0)
        kind = requirement.kind
        if kind == "close_window":
            if hwnd:
                return not self.native.gui.IsWindow(hwnd)
            if args.get("_already_closed") and args.get("_closed_app_ids"):
                apps = [self.apps.get(app_id) for app_id in args["_closed_app_ids"]]
                for app in apps:
                    self.apps.validate(app)
                return not any(window_matches_app(app, window)
                               for app in apps for window in self.native.windows())
            return False
        if kind == "open_path":
            target = hwnd or self.native.target
            if not target:
                return False
            expected = resolve_folder(requirement.expected)
            for window in self.native.windows():
                if (window["hwnd"] == target and window.get("shell_folder") is True
                    and window_is_main(window) and self.native.window_ready(target)
                    and (not args.get("_pid") or window.get("pid") == args["_pid"])):
                    try:
                        return resolve_folder(window.get("folder_path", "")) == expected
                    except AutomationError:
                        return False
            return False
        if kind == "open_app":
            if args.get("_app_id"):
                app = self.apps.get(args["_app_id"])
            else:
                matches = self.apps.exact(requirement.expected)
                if len(matches) != 1:
                    return False
                app = matches[0]
            self.apps.validate(app)
            return any(window_matches_app(app, window) and window_is_main(window)
                       for window in self.native.windows())
        if kind == "quit_app":
            import psutil

            for process in args.get("_lifecycle", {}).get("processes", []):
                if psutil.pid_exists(process["pid"]):
                    return False
            return bool(args.get("_lifecycle", {}).get("processes"))
        if not hwnd or not self.native.gui.IsWindow(hwnd):
            return False
        import win32process

        if win32process.GetWindowThreadProcessId(hwnd)[1] != args.get("_pid"):
            return False
        if kind == "field_value":
            control = args.get("control", args.get("_editor"))
            if not control or not getattr(self, "uia", None) or not isinstance(args.get("_title"), str):
                return False
            try:
                value = self.uia.call("read_value", {"hwnd": hwnd, "pid": args["_pid"],
                    "title": args["_title"], "owner_pid": os.getpid(), "control": dict(control)},
                    cancel=self.candidate_cancel, generation=args.get("_uia_generation", self.uia.generation))
            except StaleBinding:
                return False
            return value.get("value_sha256") == requirement.expected
        if kind == "focus_window":
            return self.native.gui.GetForegroundWindow() == hwnd
        if kind in ("maximize_window", "minimize_window", "restore_window"):
            placement = self.native.gui.GetWindowPlacement(hwnd)[1]
            return placement in ((3,) if kind == "maximize_window" else (2, 6, 7)
                                 if kind == "minimize_window" else (1,))
        return False

    def approval_completed(self, action, cancel):
        if action.kind == "visual_click":
            self.visual_runtime.reviewed(action, cancel)
        elif action.args.get("_uia_bound") or action.args.get("_actor_bound"):
            payload = {**self._uia_request(action),
                       "review_foreground": self.native.gui.GetForegroundWindow()}
            self.uia.call("focus_reviewed", payload, cancel=cancel,
                          generation=action.args["_uia_generation"], dispatched=True)
            self.native.target = action.target_hwnd

    def execute(self, action, cancel):
        kind, a, hwnd = action.kind, action.args, action.target_hwnd
        if cancel.is_set():
            raise Cancelled("Cancelled before action.")
        if kind == "visual_click":
            return self.visual_runtime.execute(action, cancel)
        visual = getattr(self, "visual_runtime", None)
        if visual:
            visual.invalidate_pending()
        if a.get("_actor_bound"):
            receipt = self.uia.call("legacy_dispatch", self._uia_request(action), cancel=cancel,
                generation=a["_uia_generation"], dispatched=True)
            return Result(**receipt)
        if a.get("_uia_bound"):
            receipt = self.uia.call("dispatch", self._uia_request(action), cancel=cancel,
                generation=a["_uia_generation"], dispatched=True)
            return Result(**receipt)
        if kind == "open_app":
            self._active_browser = None
            return self.native.open_installed_app(
                self.apps.get(a["_app_id"]), self.apps, a.get("project"), cancel
            )
        if kind == "quit_app":
            return self.lifecycle.quit(a["_lifecycle"], cancel)
        if kind == "browser_mode":
            if a["mode"] not in ("auto", "native", "managed"):
                raise AutomationError("Unsupported browser mode.")
            self.browser_mode, self._active_browser = a["mode"], None
            return Result(True, "Browser routing set to " + a["mode"])
        if kind in ("list_apps", "refresh_apps"):
            if kind == "refresh_apps":
                self.apps.refresh()
            names = self.apps.names()
            return Result(True, f"{len(names)} installed applications:\n" + "\n".join(names))
        if kind == "list_windows":
            windows = self.native.windows()
            return Result(
                True, "Open windows:\n" + "\n".join(f"{w['title']} — {w['process']}" for w in windows)
            )
        if kind == "list_controls":
            controls = self.native.observe().controls
            return Result(
                True, "Visible controls:\n" + "\n".join(f"{c['name']} ({c['type']})" for c in controls)
            )
        if kind == "mkdir":
            self.files.mkdir(a["path"])
            return Result(Path(a["path"]).is_dir(), "Folder exists: " + a["path"])
        if kind == "copy":
            import hashlib

            src, dst = Path(a["source"]), Path(a["destination"])
            if src.is_dir():
                copied = self.files.copy(src, dst)
                return Result(Path(copied).is_dir(), "Copied folder verified: " + str(copied))
            with src.open("rb") as f:
                before = hashlib.file_digest(f, "sha256").hexdigest()
            copied = self.files.copy(src, dst)
            with Path(copied).open("rb") as f:
                after = hashlib.file_digest(f, "sha256").hexdigest()
            return Result(before == after, "Copied file content verified: " + str(copied))
        if kind in ("move", "rename"):
            self.files.move(a["source"], a["destination"])
            return Result(
                Path(a["destination"]).exists() and not Path(a["source"]).exists(),
                "Destination exists and source is absent: " + a["destination"],
            )
        if kind == "delete":
            if not Path(a["path"]).exists():
                raise AutomationError("File or folder does not exist.")
            self.files.delete(a["path"])
            return Result(not Path(a["path"]).exists(), "Moved to Recycle Bin: " + a["path"])
        if kind == "open_path":
            return self.navigation.open(a["path"], cancel)
        if kind == "open_media":
            return self.media.open(a["path"], a["_media_id"], cancel)
        if kind == "open_location":
            return self.navigation.open(a["_parsing_name"], cancel, virtual=True)
        if kind == "focus_window":
            self._active_browser = None
            self.native.focus(hwnd)
            return Result(self.native.gui.GetForegroundWindow() == hwnd, "Target window is foreground")
        if kind == "restore_window":
            self.native.gui.ShowWindow(hwnd, 9)
            self.native.focus(hwnd)
            return Result(self.native.window_ready(hwnd), "Restored window is visible and foreground")
        if kind in ("minimize_window", "maximize_window"):
            self.native.gui.ShowWindow(hwnd, 6 if kind == "minimize_window" else 3)
            time.sleep(0.15)
            placement = self.native.gui.GetWindowPlacement(hwnd)[1]
            return Result(placement in ((2, 6, 7) if kind == "minimize_window" else (3,)), kind + " verified")
        if kind == "close_window":
            if a.get("_already_closed"):
                self.validate(action)
                return Result(True, "No matching app window is open; already closed",
                              operation=kind, effect_verified=True)
            self.native.focus(hwnd)
            if a.get("_clean_close") and self.native.clean_close_state(hwnd) != a["_clean_close"]:
                raise AutomationError("Unsaved-document state changed before close; no close request sent.")
            self.validate(action)
            if self.native.gui.GetForegroundWindow() != hwnd:
                raise StaleBinding("Foreground changed before close; no close request sent.")
            if cancel.is_set():
                raise Cancelled("Cancelled before sending the close request.")
            self.native.gui.PostMessage(
                hwnd, 0x0010, 0, 0
            )  # WM_CLOSE: never force-kill or dismiss unsaved prompts
            for _ in range(30):
                if cancel.wait(0.1):
                    raise Cancelled("Cancelled while closing; Windows save prompt may remain open.")
                if not self.native.gui.IsWindow(hwnd):
                    self.native.target = 0
                    return Result(True, "Window closed", operation=kind, effect_verified=True,
                                  evidence={"hwnd": hwnd, "window_exists": False})
            return Result(False, "Close requested; window remains open (possibly an unsaved-document prompt)",
                          operation=kind, effect_verified=False,
                          evidence={"hwnd": hwnd, "window_exists": True})
        if kind == "type_text":
            return self.native.type_text(
                hwnd, a["text"], a.get("_editor"), require_empty=bool(a.get("_auto_input_empty")), cancel=cancel,
                guard=(lambda: self.native_browser.validate(a["_native_browser"])) if "_native_browser" in a else None,
            )
        if kind == "clear_text":
            return self.native.clear_text(hwnd, a.get("_editor"), cancel=cancel)
        if kind == "send_message":
            return self.messages.send(hwnd, a, cancel)
        if kind == "wait_file":
            deadline, previous = time.monotonic() + a["seconds"], None
            while time.monotonic() < deadline:
                if cancel.is_set():
                    raise Cancelled("Cancelled while waiting for the output file.")
                path = self.boundary.resolve(a["path"])
                if path.is_file():
                    stat = path.stat()
                    identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                    if identity == previous:
                        return Result(True, "Output file exists and is stable: " + str(path))
                    previous = identity
                else:
                    previous = None
                if cancel.wait(0.25):
                    raise Cancelled("Cancelled while waiting for the output file.")
            return Result(False, "Output file did not become stable within the bounded wait")
        if kind == "save_document":
            return self.native.save_document(hwnd, Path(a["path"]), cancel)
        if kind == "click":
            return self.native.click(action, cancel,
                guard=(lambda: self.native_browser.validate(a["_native_browser"])) if "_native_browser" in a else None)
        if kind == "brightness":
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            wmi = monitors = methods = method = in_params = refreshed = None
            try:
                wmi = win32com.client.GetObject(r"winmgmts:root\wmi")
                monitors = list(wmi.InstancesOf("WmiMonitorBrightness"))
                methods = list(wmi.InstancesOf("WmiMonitorBrightnessMethods"))
                if not monitors or not methods:
                    raise AutomationError("No laptop/WMI brightness control is available on this display.")
                current = int(monitors[0].CurrentBrightness)
                if "delta" in a:
                    target = max(0, min(100, int(current + a["delta"])))
                else:
                    target = max(0, min(100, int(a["level"])))
                method = methods[0].Methods_("WmiSetBrightness")
                in_params = method.InParameters.SpawnInstance_()
                in_params.Timeout = 1
                in_params.Brightness = target
                methods[0].ExecMethod_("WmiSetBrightness", in_params)
                refreshed = list(wmi.InstancesOf("WmiMonitorBrightness"))
                actual = int(refreshed[0].CurrentBrightness) if refreshed else target
                verified = abs(actual - target) <= 2
                return Result(
                    verified,
                    f"Brightness verified at {actual}%",
                    operation="brightness",
                    effect_verified=verified,
                    evidence={"level": actual},
                )
            finally:
                del in_params, method, methods, monitors, refreshed, wmi
                pythoncom.CoUninitialize()
        if kind in ("volume", "mute"):
            from pycaw.pycaw import AudioUtilities

            endpoint = AudioUtilities.GetSpeakers().EndpointVolume
            if kind == "volume":
                if "delta" in a:
                    current = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                    target = max(0, min(100, int(current + a["delta"])))
                else:
                    target = max(0, min(100, int(a["level"])))
                endpoint.SetMasterVolumeLevelScalar(target / 100, None)
                actual = endpoint.GetMasterVolumeLevelScalar() * 100
                verified = abs(actual - target) < 1.5
                return Result(
                    verified,
                    f"Volume verified at {target}%",
                    operation="volume",
                    effect_verified=verified,
                    evidence={"level": target},
                )
            endpoint.SetMute(int(a["enabled"]), None)
            verified = bool(endpoint.GetMute()) == a["enabled"]
            return Result(
                verified,
                "Mute state verified",
                operation="mute",
                effect_verified=verified,
                evidence={"enabled": bool(a["enabled"])},
            )
        if kind == "settings":
            def _is_settings_window(win):
                if not window_is_main(win) or win.get("cloaked"):
                    return False
                proc = (win.get("process") or "").casefold()
                if proc == "systemsettings.exe":
                    return True
                if proc == "applicationframehost.exe":
                    app_id = (win.get("app_id") or "").casefold()
                    return "immersivecontrolpanel" in app_id
                return False

            preexisting = {w["hwnd"] for w in self.native.windows() if _is_settings_window(w)}
            os.startfile("ms-settings:" + SETTINGS[a["page"]])
            if preexisting and cancel.wait(0.25):
                raise Cancelled("Cancelled while opening settings.")
            gui = getattr(self.native, "gui", None)
            fg = getattr(gui, "GetForegroundWindow", None)
            for _ in range(50):
                if cancel.wait(0.1):
                    raise Cancelled("Cancelled while opening settings.")
                w = next((w for w in self.native.windows() if _is_settings_window(w)), None)
                if w and (w["hwnd"] not in preexisting or fg is None or fg() == w["hwnd"]):
                    self.native.target = w["hwnd"]
                    return Result(
                        True,
                        "Settings window appeared; requested page URI dispatched: " + a["page"],
                        operation="settings",
                        effect_verified=True,
                        evidence={"page": a["page"]},
                    )
            return Result(False, "Settings did not appear")
        if kind in ("browse", "web_search", "browser_result"):
            mode = a.get("_browser_mode", "managed")
            if mode == "native" and a.get("_shell_url"):
                result = self.native_browser.open_default(a["url"], cancel)  # Bounded by the 30s destination proof.
            elif mode == "native":
                result = self.native_browser.navigate(a["url"], a["_native_browser"], cancel)
                self._active_browser = ("native", a["_native_browser"]["hwnd"])
            else:
                result = self.browser.navigate(a["url"], cancel)
                self._active_browser = ("managed", 0)
            return result
        if kind in ("browser_click", "browser_fill"):
            return self.browser.execute(kind, a, cancel)
        if kind == "mouse_move":
            self.native.focus(hwnd)
            self.native.input.moveTo(a["x"], a["y"], duration=0.2)
            actual = tuple(self.native.input.position())
            verified = actual == (a["x"], a["y"])
            return Result(
                verified,
                "Mouse position verified"
                if verified
                else f"Mouse reached {actual}, expected {(a['x'], a['y'])}",
            )
        if kind in ("keys", "scroll", "mouse_click"):
            self.native.focus(hwnd)
            if kind == "keys":
                control = self.native.bound_editor(hwnd, a["_keys_control"])
                if hasattr(self.native, "dispatch_keys"):
                    return self.native.dispatch_keys(
                        hwnd, a["keys"], control, safe_keys=bool(a.get("_safe_keys")), cancel=cancel,
                    )
                before = self.native.fingerprint(hwnd)
                control.set_focus()
                if not control.has_keyboard_focus():
                    raise AutomationError("Approved keyboard target did not receive focus; no keys sent.")
                if a["keys"] == ["ctrl", "a"] and a.get("_safe_keys"):
                    return self.native.select_all(control)
                self.native.input.hotkey(*["winleft" if k == "win" else k for k in a["keys"]])
                time.sleep(0.25)
                changed = self.native.fingerprint(hwnd) != before
                return Result(
                    changed,
                    "Desktop accessibility state changed"
                    if changed
                    else "Input dispatched; resulting state cannot be verified",
                )
            before = self.native.fingerprint(hwnd)
            if kind == "scroll":
                scrolled = False
                try:
                    editor = self.native.editor(hwnd)
                    if editor.handle and editor.class_name().lower() == "edit":
                        # Classic Windows Edit controls expose line scrolling directly.
                        self.native.gui.SendMessage(editor.handle, 0x00B6, 0, -a["amount"] * 3)
                        scrolled = True
                except Exception:
                    pass
                # Move into the target client area; Windows may scroll the window under the cursor.
                r = self.native.gui.GetWindowRect(hwnd)
                if not scrolled:
                    self.native.input.moveTo((r[0] + r[2]) // 2, (r[1] + r[3]) // 2)
                    self.native.guard_point(hwnd, (r[0] + r[2]) // 2, (r[1] + r[3]) // 2)
                    self.native.input.scroll(a["amount"])
            else:
                self.native.guard_point(hwnd, a["x"], a["y"])
                self.native.input.click(
                    a["x"],
                    a["y"],
                    clicks=2 if a["button"] == "double click" else 1,
                    button="right" if a["button"] == "right click" else "left",
                )
            time.sleep(0.25)
            changed = self.native.fingerprint(hwnd) != before
            return Result(
                changed,
                "Desktop accessibility state changed"
                if changed
                else "Input dispatched; resulting state cannot be verified",
            )
        if kind == "screenshot":
            from PIL import ImageGrab

            self.config.runtime.mkdir(parents=True, exist_ok=True)
            dest = self.config.runtime / f"screenshot-{time.time_ns()}.png"
            ImageGrab.grab(all_screens=True).save(dest)
            verified = dest.is_file() and dest.stat().st_size > 0
            return Result(
                verified,
                "Screenshot saved locally: " + str(dest),
                operation="screenshot",
                effect_verified=verified,
                evidence={"path": str(dest)} if verified else {},
            )
        if kind == "wait":
            if cancel.wait(a["seconds"]):
                raise Cancelled("Wait cancelled.")
            return Result(True, f"Waited {a['seconds']} seconds")
        raise AutomationError("Unsupported action kind: " + kind)

    def close(self):
        try:
            self.browser.close()
        finally:
            if getattr(self, "uia", None):
                self.uia.close()

    @staticmethod
    def _uia_request(action):
        if action.args.get("_actor_bound"):
            fields = ("label", "button", "name", "type", "runtime_id", "rect", "text", "keys", "path",
                      "_editor", "_keys_control", "_auto_input_empty", "_safe_keys", "_scope_context",
                      "_navigation_select", "_native_browser")
            return {"hwnd": action.target_hwnd, "pid": action.args["_pid"], "title": action.args["_title"],
                    "kind": action.kind, "owner_pid": os.getpid(),
                    "args": {key: action.args[key] for key in fields if key in action.args}}
        return {"hwnd": action.target_hwnd, "pid": action.args["_pid"],
                "title": action.args["_title"], "kind": action.kind,
                "control": dict(action.args["control"]), "owner_pid": os.getpid(),
                "foreground": action.args.get("foreground", action.target_hwnd),
                "args": {key: action.args[key] for key in ("state", "amount", "text", "_navigation_select") if key in action.args}}
