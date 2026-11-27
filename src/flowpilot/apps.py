"""Discover installed Windows applications and bind launches to their catalog identity.

Windows COM and registry imports are lazy so matching and safety checks remain usable
on other platforms. Discovery is read-only; no shortcut is created or saved.
"""

import hashlib
import os
import re
import subprocess
import unicodedata
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from .installed_identity import matching_signed_product
from .models import AutomationError, StaleBinding
from .packaged_apps import package_executable

APPS_FOLDER = "shell:::{4234d49b-0245-4df3-b780-3893943456e1}"
APP_PATHS = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
MAX_MATCHES = 20
_TRAILING_QUALIFIERS = {"desktop", "app", "application", "program"}

def _normalize(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    # Keep + and # so Notepad++, C++ and C# retain their distinct names.
    return re.sub(r"[^\w+#]+", " ", text).strip()


# Spoken names for canonical Windows surfaces map to the discovered catalog name.
# Resolution still requires the real installed entry and its fresh identity checks.
_CANONICAL_NAMES = {"file manager": "file explorer"}
_BROWSER_SPOKEN = frozenset({"browser", "a browser", "the browser", "web browser"})
_KNOWN_BROWSER_NAMES = (
    "google chrome",
    "microsoft edge",
    "brave",
    "mozilla firefox",
    "firefox",
    "opera",
    "vivaldi",
    "arc",
)


def _unique(values):
    return tuple(dict.fromkeys(v for v in values if v))


@dataclass(frozen=True)
class ShortcutMetadata:
    target: str
    arguments: str = ""
    working_directory: str = ""
    app_id: str = ""


@dataclass(frozen=True)
class InstalledApp:
    id: str
    name: str
    kind: str
    target: str
    process_names: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    arguments: tuple[str, ...] = ()
    signature: str = ""
    shortcut: ShortcutMetadata | None = None
    title_tokens: tuple[str, ...] = ()
    executable: str = ""
    window_executables: tuple[str, ...] | None = None
    shell_namespace: str = ""
    shell_handler_executable: str = ""

    def __post_init__(self):
        object.__setattr__(self, "process_names", _unique(p.casefold() for p in self.process_names))
        object.__setattr__(self, "aliases", _unique(self.aliases))
        object.__setattr__(self, "arguments", tuple(self.arguments))
        object.__setattr__(self, "title_tokens", _unique(self.title_tokens))
        if self.window_executables is not None:
            object.__setattr__(self, "window_executables", _unique(self.window_executables))


def _digest(*parts):
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()


def _path_key(path):
    return os.path.normcase(os.path.normpath(path))


def _existing_path(value, suffix):
    """Accept a single absolute installed file, never a command line or PATH name."""
    if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value):
        return ""
    expanded = os.path.expandvars(value)
    if expanded.startswith('"') and expanded.endswith('"'):
        expanded = expanded[1:-1]
    path = Path(expanded)
    if not path.is_absolute() or path.suffix.casefold() != suffix:
        return ""
    try:
        # Windows GetFinalPathNameByHandle can be denied for an otherwise readable
        # installed executable. Bind the absolute path and both link/file identities
        # below rather than requiring that extra handle permission.
        path = Path(os.path.abspath(expanded))
        return str(path) if path.is_file() and path.suffix.casefold() == suffix else ""
    except (OSError, ValueError, RuntimeError):
        return ""


def _valid_app_id(value):
    # AUMIDs have no spaces and at most 128 characters. Never accept a URI/path.
    return bool(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.!{}\-]{1,128}", value))


def folder_handler_executable():
    """Read Windows' Folder/open association; never expand it into a launch command."""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        query = ctypes.WinDLL("shlwapi").AssocQueryStringW
        query.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                          wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.LONG
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        # ASSOCSTR_EXECUTABLE returns an executable path rather than command text.
        return _existing_path(buffer.value, ".exe") if query(
            0, 2, "Folder", "open", buffer, ctypes.byref(size)) == 0 else ""
    except (OSError, AttributeError, ValueError):
        return ""


def default_browser_executable():
    """Read Windows' registered HTTPS default browser executable, or empty if unavailable."""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        query = ctypes.WinDLL("shlwapi").AssocQueryStringW
        query.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                          wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.LONG
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        return _existing_path(buffer.value, ".exe") if query(
            0, 2, "https", "open", buffer, ctypes.byref(size)) == 0 else ""
    except (OSError, AttributeError, ValueError):
        return ""


def _file_signature(path, *, contents=False):
    source = Path(path)
    try:
        absolute = Path(os.path.abspath(source))
        stat, link_stat = absolute.stat(), absolute.lstat()
        if not absolute.is_file():
            raise OSError("Not a file")
        content_hash = hashlib.sha256(absolute.read_bytes()).hexdigest() if contents else ""
        return _digest(
            _path_key(str(absolute)),
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            link_stat.st_ino,
            link_stat.st_mtime_ns,
            content_hash,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        raise AutomationError(
            "Installed application target is missing or inaccessible; refresh the app list."
        ) from exc


def _window_targets(app):
    """Discover physical UI binaries, including a bounded installed updater layout."""
    executable = app.executable or (app.target if app.kind == "exe" else "")
    if app.shortcut:
        executable = app.shortcut.target
    if not executable:
        return ()
    arguments = app.shortcut.arguments if app.shortcut else subprocess.list2cmdline(app.arguments)
    launched = re.search(r'--processStart\s+(?:"([^"/\\]+\.exe)"|([^\s/\\]+\.exe))',
                         arguments, re.IGNORECASE)
    if arguments and not launched:
        return ()
    try:
        primary = Path(executable).resolve(strict=True)
        if not primary.is_file():
            return ()
        root = primary.parent
        name = (launched.group(1) or launched.group(2)) if launched else primary.name
        paths = [] if launched else [str(primary)]
        updater = root / "Update.exe"
        updater_present = updater.is_file() and updater.resolve(strict=True).is_relative_to(root)
        if launched and not updater_present:
            return tuple(paths)
        # The updater marker and version directories are discovered metadata,
        # never an app-name alias or an unrestricted descendant-path match.
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 128:
                    break
                if not re.fullmatch(r"app-\d+(?:\.\d+){1,4}(?:-[A-Za-z0-9.-]+)?", entry.name):
                    continue
                try:
                    candidate = (Path(entry.path) / name).resolve(strict=True)
                    if (candidate.is_file() and candidate.is_relative_to(root)
                            and (updater_present or matching_signed_product(primary, candidate))):
                        paths.append(str(candidate))
                except (OSError, ValueError, RuntimeError):
                    continue
        if launched:
            try:
                candidate = (root / name).resolve(strict=True)
                if candidate.is_file() and candidate.is_relative_to(root):
                    paths.append(str(candidate))
            except (OSError, ValueError, RuntimeError):
                pass
        return _unique(sorted(paths, key=_path_key))
    except (OSError, ValueError, RuntimeError):
        return ()


def _signature(app):
    identities = tuple((path, _file_signature(path)) for path in _window_targets(app))
    if app.kind == "exe":
        if not _existing_path(app.target, ".exe"):
            raise AutomationError("Application launch requires a discovered absolute .exe path.")
        return _digest(app.kind, app.target, app.arguments, _file_signature(app.target), identities)
    if app.kind == "shortcut":
        if not _existing_path(app.target, ".lnk") or not app.shortcut:
            raise AutomationError(
                "Application shortcut is missing or was not discovered from the Start menu."
            )
        executable = _existing_path(app.shortcut.target, ".exe")
        if not executable:
            raise AutomationError("Installed shortcut has no existing absolute executable target.")
        return _digest(
            app.kind,
            app.target,
            app.shortcut,
            _file_signature(app.target, contents=True),
            _file_signature(executable),
            identities,
        )
    if app.kind == "appsfolder":
        if not _valid_app_id(app.target):
            raise AutomationError("Application has no valid discovered AppsFolder ID.")
        physical = _file_signature(app.executable) if app.executable else ""
        shell_handler = _file_signature(app.shell_handler_executable) if app.shell_handler_executable else ""
        return _digest(app.kind, app.target, app.executable, physical, identities,
                       app.shell_namespace, app.shell_handler_executable, shell_handler)
    raise AutomationError("Unsupported installed application launch type.")


def _prepare(app):
    executable = app.executable or (app.target if app.kind == "exe" else "")
    if app.shortcut:
        executable = app.shortcut.target
    processes = list(app.process_names)
    if executable and Path(executable).suffix.casefold() == ".exe":
        process = Path(executable).name.casefold()
        # Squirrel shortcuts launch Update.exe, then the installed named executable.
        launched = re.search(
            r"--processStart\s+(?:\"([^\"]+\.exe)\"|([^\s]+\.exe))",
            app.shortcut.arguments if app.shortcut else "",
            re.IGNORECASE,
        )
        if launched:
            child = Path(launched.group(1) or launched.group(2)).name.casefold()
            processes.append(child)
        elif not app.arguments and not (app.shortcut and app.shortcut.arguments):
            processes.append(process)
    aliases = list(app.aliases)
    if app.kind == "exe" and executable and not app.arguments:
        stem = Path(executable).stem
        if _normalize(stem) != _normalize(app.name):
            aliases.append(stem)
    ignored = {"microsoft", "windows", "app", "application", "bit", "x64", "x86", "64", "32"}
    tokens = app.title_tokens or tuple(
        t for t in _normalize(app.name).split() if t not in ignored and not t.isdigit()
    )
    prepared = replace(
        app, executable=executable, process_names=_unique(processes), aliases=_unique(aliases), title_tokens=tokens
    )
    prepared = replace(prepared, window_executables=_window_targets(prepared))
    if not prepared.signature:
        try:
            prepared = replace(prepared, signature=_signature(prepared))
        except AutomationError:
            # A custom catalog can still be searched; launch fails closed on invalid targets.
            pass
    return prepared


def _launch_key(app):
    if app.kind == "shortcut" and app.shortcut:
        return ("exe", _path_key(app.shortcut.target), app.shortcut.arguments)
    if app.kind == "exe":
        return ("exe", _path_key(app.target), subprocess.list2cmdline(app.arguments))
    return (app.kind, app.target.casefold())


def _deduplicate(records):
    prepared = [
        _prepare(raw) for raw in records if isinstance(raw, InstalledApp) and raw.id and raw.name.strip()
    ]
    registered = {app.target.casefold(): app for app in prepared if app.kind == "appsfolder"}
    by_executable = {}
    for app in registered.values():
        if app.executable:
            by_executable.setdefault(_path_key(app.executable), []).append(app)
    groups = {}
    for app in prepared:
        key = _launch_key(app)
        registered_app = None
        if app.shortcut and app.shortcut.app_id:
            registered_app = registered.get(app.shortcut.app_id.casefold())
        elif (
            app.kind in ("exe", "shortcut")
            and app.executable
            and not app.arguments
            and (not app.shortcut or not app.shortcut.arguments)
        ):
            labels = {_normalize(app.name), *(_normalize(a) for a in app.aliases)}
            candidates = [
                candidate
                for candidate in by_executable.get(_path_key(app.executable), [])
                if labels.intersection(
                    {_normalize(candidate.name), *(_normalize(a) for a in candidate.aliases)}
                )
            ]
            if len(candidates) == 1:
                registered_app = candidates[0]
        if registered_app:
            key = _launch_key(registered_app)
        groups.setdefault(key, []).append(app)
    result = []
    priority = {"appsfolder": 0, "exe": 1, "shortcut": 2}
    for apps in groups.values():
        selected = min(apps, key=lambda a: (priority.get(a.kind, 3), a.id))
        aliases = _unique(
            [
                *selected.aliases,
                *(a.name for a in apps if a.name != selected.name),
                *(v for a in apps for v in a.aliases),
            ]
        )
        processes = _unique(p for a in apps for p in a.process_names)
        result.append(replace(selected, aliases=aliases, process_names=processes))
    # Shared process names cannot distinguish different registered applications.
    # Derive this from discovered identities rather than a curated host-app list.
    owners = {}
    for app in result:
        for process in app.process_names:
            owners.setdefault(process, set()).add(_launch_key(app))
    result = [replace(app, process_names=tuple(process for process in app.process_names
              if len(owners[process]) == 1)) for app in result]
    path_owners = {}
    for app in result:
        for path in app.window_executables or ():
            path_owners.setdefault(_path_key(path), set()).add(_launch_key(app))
    result = [replace(app, window_executables=tuple(path for path in app.window_executables or ()
              if len(path_owners[_path_key(path)]) == 1)) for app in result]
    return sorted(result, key=lambda a: (_normalize(a.name), a.id))


class AppCatalog:
    """A lazy installed-app snapshot. Call refresh after installing or removing software."""

    def __init__(self, discover: Callable[[], Iterable[InstalledApp]] | None = None):
        self._discover = discover
        self._apps = None
        self._index = None
        self._exact_map = None
        self._collapsed_map = None

    def _load(self):
        if self._apps is None:
            apps = tuple(_deduplicate((self._discover or discover_installed_apps)()))
            index = []
            exact_map: dict[str, list[InstalledApp]] = {}
            collapsed_map: dict[str, list[InstalledApp]] = {}
            for app in apps:
                norm_name = _normalize(app.name)
                labels = tuple(dict.fromkeys((norm_name, *(_normalize(a) for a in app.aliases))))
                label_set = frozenset(label for label in labels if label)
                collapsed_set = frozenset(self._collapsed(label) for label in label_set)
                word_lists = tuple(tuple(label.split()) for label in labels if label)
                index.append((app, norm_name, labels, label_set, collapsed_set, word_lists))
                for label in label_set:
                    exact_map.setdefault(label, []).append(app)
                for collapsed in collapsed_set:
                    collapsed_map.setdefault(collapsed, []).append(app)
            self._index = tuple(index)
            self._exact_map = {k: tuple(v) for k, v in exact_map.items()}
            self._collapsed_map = {k: tuple(v) for k, v in collapsed_map.items()}
            self._apps = apps
        return self._apps

    def _entries(self):
        self._load()
        return self._index

    def snapshot(self) -> tuple[InstalledApp, ...]:
        """Return all cached immutable launch records, without name-match limits.

        Refresh replaces the snapshot; an already returned tuple keeps its original
        entries. This is discovery evidence, not fresh validation before execution.
        """
        return self._load()

    def refresh(self):
        self._apps = None
        self._index = None
        self._exact_map = None
        self._collapsed_map = None
        return list(self._load())

    def names(self):
        return [app.name for app in self._load()]

    @staticmethod
    def _collapsed(value):
        # Spoken transcriptions often join a multi-word product name ("Grok Bot"
        # heard as "GrokBot"); space-insensitive comparison rescues exactly that.
        return value.replace(" ", "")

    @staticmethod
    def _is_hosted_app(app):
        """Exclude Chromium/Edge PWAs and --app= shortcuts from generic browser resolution."""
        if "._crx." in app.target.casefold():
            return True
        if app.arguments:
            return True
        return bool(app.shortcut and app.shortcut.arguments)

    def _resolve_browser(self, entries):
        """Resolve generic spoken 'browser' to the laptop's default or first installed browser."""
        default_exe = default_browser_executable()
        if default_exe:
            target_key = _path_key(default_exe)
            matched = [
                (app, label_set) for app, _, _, label_set, _, _ in entries
                if not self._is_hosted_app(app) and (
                    (app.executable and _path_key(app.executable) == target_key)
                    or (app.shortcut and app.shortcut.target and _path_key(app.shortcut.target) == target_key)
                    or (app.kind == "exe" and app.target and _path_key(app.target) == target_key)
                )
            ]
            if matched:
                # Prefer recognized browser display names over arbitrary wrappers sharing the exe.
                known = [app for app, labels in matched if any(name in labels for name in _KNOWN_BROWSER_NAMES)]
                return [known[0]] if known else [matched[0][0]]
        for candidate_name in _KNOWN_BROWSER_NAMES:
            matched = [
                app for app, _, _, label_set, _, _ in entries
                if candidate_name in label_set and not self._is_hosted_app(app)
            ]
            if matched:
                return matched[:1]
        return []

    def exact(self, query):
        """Executable resolution uses only discovered names and metadata aliases."""
        if not isinstance(query, str) or len(query) > 200 or re.search(r"[;&|<>`$\\/\x00-\x1f]", query):
            return []
        normalized = _normalize(query)
        if not normalized:
            return []
        entries = self._entries()
        if normalized in _BROWSER_SPOKEN:
            return self._resolve_browser(entries)
        canonical = _CANONICAL_NAMES.get(normalized, normalized)
        matches = self._exact_map.get(canonical)
        if matches:
            return list(matches)
        collapsed = self._collapsed(canonical)
        return list(self._collapsed_map.get(collapsed, ())) if collapsed else []

    def search(self, query):
        if not isinstance(query, str) or len(query) > 200 or re.search(r"[;&|<>`$\\/\x00-\x1f]", query):
            return []
        normalized = _normalize(query)
        if not normalized:
            return []
        entries = self._entries()
        while normalized:
            if normalized in _BROWSER_SPOKEN:
                found = self._resolve_browser(entries)
                if found:
                    return found
            canonical = _CANONICAL_NAMES.get(normalized, normalized)
            exact, partial = [], []
            tokens = canonical.split()
            collapsed = self._collapsed(canonical)
            for app, norm_name, _, label_set, collapsed_set, word_lists in entries:
                if canonical in label_set or collapsed in collapsed_set:
                    exact.append(app)
                    continue
                for words in word_lists:
                    if all(
                        any(token == word or len(token) >= 3 and word.startswith(token) for word in words)
                        for token in tokens
                    ):
                        partial.append((len(words) - len(tokens), norm_name, app))
                        break
            # Full names and token matches win before generic speech qualifiers.
            if exact:
                return exact[:MAX_MATCHES]
            if partial:
                return [
                    app for _, _, app in sorted(partial, key=lambda item: (item[0], item[1]))
                ][:MAX_MATCHES]
            raw_tokens = normalized.split()
            if raw_tokens[-1] in _TRAILING_QUALIFIERS:
                normalized = " ".join(raw_tokens[:-1])
            elif raw_tokens[0] == "the" and len(raw_tokens) > 1:
                normalized = " ".join(raw_tokens[1:])
            else:
                break
        return []

    def get(self, app_id):
        for app in self._load():
            if app.id == app_id:
                return app
        raise AutomationError(
            "Application is no longer in the installed-app catalog; refresh or list installed apps."
        )

    def validate(self, app):
        if not isinstance(app, InstalledApp):
            raise AutomationError("Application selection is not a bound installed-app catalog entry.")
        current = self.get(app.id)
        if current != app or not app.signature:
            self._stale(
                "Application changed after selection; refresh and submit the command again."
            )
        if app.kind == "shortcut" and _read_shortcut(app.target) != app.shortcut:
            self._stale("Application shortcut changed after selection; refreshing choices before execution.")
        if app.kind == "appsfolder":
            fresh = self._discover() if self._discover else _discover_apps_folder(app_id=app.target)
            installed = next(
                (
                    _prepare(candidate)
                    for candidate in fresh
                    if candidate.target == app.target and candidate.kind == app.kind
                ),
                None,
            )
            if installed is None or installed.signature != app.signature:
                self._stale(
                    "Application registration is unavailable or changed; refreshing choices before execution."
                )
        try:
            changed = _signature(app) != app.signature
        except AutomationError:
            self._stale("Application launch target is missing, inaccessible or changed; refreshing choices before execution.")
        if changed:
            self._stale("Application launch target changed after selection; refreshing choices before execution.")
        return current

    def _stale(self, message):
        # Selection may refresh once; the old action is always refused. Never
        # replace its identity or replay it after a dispatch may have occurred.
        self._apps = None
        self._index = None
        self._exact_map = None
        self._collapsed_map = None
        raise StaleBinding(message)

    def launch(self, app, project=None):
        current = self.validate(app)
        args = None
        if project is not None:
            raise AutomationError("Project-specific launch recipes are disabled; use discovered application controls.")
        elif current.kind == "exe":
            args = [current.target, *current.arguments]
        try:
            if args is not None:
                subprocess.Popen(args, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif current.kind == "shortcut":
                os.startfile(current.target)
            else:
                os.startfile("shell:AppsFolder\\" + current.target)
        except (OSError, AttributeError) as exc:
            raise AutomationError(f"Could not launch installed application {current.name}: {exc}") from exc
        return current


@contextmanager
def _com_session():
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        yield win32com.client
    finally:
        pythoncom.CoUninitialize()


def _extended(item, name):
    try:
        return str(item.ExtendedProperty(name) or "")
    except Exception:
        return ""


def _discover_apps_folder(shell=None, *, app_id=None):
    if shell is None:
        if os.name != "nt":
            return []
        with _com_session() as client:
            return _discover_apps_folder(client.Dispatch("Shell.Application"), app_id=app_id)
    folder = shell.NameSpace(APPS_FOLDER)
    if folder is None:
        return []
    result = []
    items = folder.Items()
    if app_id is not None:
        try:
            selected = items.Item(app_id)
            items = (selected,) if selected is not None else ()
        except AttributeError:
            # Simple test adapters can supply an iterable without the Shell method.
            pass
        except Exception:
            return []
    for item in items:
        try:
            path = str(item.Path)
            item_id = _extended(item, "System.AppUserModel.ID") or path
            if app_id is not None and item_id != app_id:
                continue
            name = str(item.Name)
            parsing_name = _extended(item, "System.Link.TargetParsingPath")
            executable = _existing_path(parsing_name, ".exe")
            executable = executable or _existing_path(path, ".exe")
            if _valid_app_id(item_id):
                executable = executable or package_executable(item_id)
                namespace = parsing_name if (not executable and isinstance(parsing_name, str)
                    and re.fullmatch(r"::\{[0-9a-fA-F-]{36}\}", parsing_name)) else ""
                result.append(
                    InstalledApp("appsfolder:" + item_id, name, "appsfolder", item_id, executable=executable,
                                 shell_namespace=namespace,
                                 shell_handler_executable=folder_handler_executable() if namespace else "")
                )
            elif executable:
                result.append(InstalledApp("exe:" + _digest(_path_key(executable)), name, "exe", executable))
        except Exception:
            # One broken registration must not hide other installed applications.
            continue
    return result


def _read_shortcut(path, shell=None, app_shell=None):
    existing = _existing_path(path, ".lnk")
    if not existing:
        raise AutomationError("Installed application shortcut is missing; refresh the app list.")
    if shell is None:
        with _com_session() as client:
            return _read_shortcut(
                existing, client.Dispatch("WScript.Shell"), client.Dispatch("Shell.Application")
            )
    try:
        shortcut = shell.CreateShortcut(existing)
        target = _existing_path(str(shortcut.TargetPath), ".exe")
        app_id = ""
        if app_shell is not None:
            folder = app_shell.NameSpace(str(Path(existing).parent))
            app_id = (
                _extended(folder.ParseName(Path(existing).name), "System.AppUserModel.ID") if folder else ""
            )
        return ShortcutMetadata(
            target, str(shortcut.Arguments or ""), str(shortcut.WorkingDirectory or ""), app_id
        )
    except Exception as exc:
        raise AutomationError("Cannot read installed shortcut metadata; refresh the app list.") from exc


def _start_menu_roots(shell):
    result = []
    for key in ("Programs", "AllUsersPrograms"):
        try:
            value = str(shell.SpecialFolders(key))
            if value:
                result.append(Path(value))
        except Exception:
            pass
    for variable in ("APPDATA", "PROGRAMDATA"):
        value = os.environ.get(variable)
        if value:
            result.append(Path(value) / "Microsoft/Windows/Start Menu/Programs")
    return list(dict.fromkeys(path for path in result if path.is_dir()))


def _discover_shortcuts(shell, roots, app_shell=None):
    result = []
    for root in roots:
        try:
            links = root.rglob("*.lnk")
            for link in links:
                try:
                    path = _existing_path(str(link), ".lnk")
                    metadata = _read_shortcut(path, shell, app_shell)
                    if metadata.target:
                        result.append(
                            InstalledApp(
                                "shortcut:" + _digest(_path_key(path)),
                                link.stem,
                                "shortcut",
                                path,
                                shortcut=metadata,
                            )
                        )
                except (AutomationError, OSError):
                    continue
        except OSError:
            continue
    return result


def _discover_app_paths():
    import winreg

    result = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, APP_PATHS, 0, winreg.KEY_READ | view) as root:
                    count = winreg.QueryInfoKey(root)[0]
                    for index in range(count):
                        try:
                            key_name = winreg.EnumKey(root, index)
                            if not key_name.casefold().endswith(".exe"):
                                continue
                            with winreg.OpenKey(root, key_name) as key:
                                value = winreg.QueryValueEx(key, "")[0]
                                target = _existing_path(value, ".exe")
                            if target:
                                result.append(
                                    InstalledApp(
                                        "exe:" + _digest(_path_key(target)),
                                        Path(key_name).stem,
                                        "exe",
                                        target,
                                    )
                                )
                        except OSError:
                            continue
            except OSError:
                continue
    return result


def discover_installed_apps():
    """Current-user AppsFolder + user/common Start menus + user/machine App Paths."""
    if os.name != "nt":
        return []
    result = []
    try:
        with _com_session() as client:
            try:
                result.extend(_discover_apps_folder(client.Dispatch("Shell.Application")))
            except Exception:
                pass
            try:
                shell = client.Dispatch("WScript.Shell")
                result.extend(
                    _discover_shortcuts(shell, _start_menu_roots(shell), client.Dispatch("Shell.Application"))
                )
            except Exception:
                pass
    except ImportError:
        pass
    result.extend(_discover_app_paths())
    return result
