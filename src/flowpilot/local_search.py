"""Bounded local metadata discovery from spoken drive, folder and media names."""

import os
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .models import AutomationError, Cancelled, Result
from .navigation import resolve_folder

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".svg"}
RECORDINGS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".wmv"}
GENERIC_MEDIA = {
    "images": {"", "image", "images", "photo", "photos", "picture", "pictures"},
    "recordings": {"", "video", "videos", "recording", "recordings", "screenrecording", "screenrecordings"},
}
EXCLUDED = {"node_modules", "windows", "program files", "program files (x86)", "appdata", "system volume information", "$recycle.bin"}


def term(value):
    return "".join(re.findall(r"\w+", str(value).casefold()))


def matching_name(name, query):
    name, query = term(name), term(query)
    aliases = {"screenshots": ("screenshot", "screencapture", "captures"), "screenshot": ("screenshot", "screencapture", "captures"), "recordings": ("recording", "captures"), "screenrecording": ("recording", "capture")}
    return any(token in name for token in aliases.get(query, (query,)))


def resolve_media(value):
    path = Path(value)
    # Validate the parent through the same local-only, non-device navigation rules.
    resolve_folder(str(path.parent))
    try:
        path = path.resolve(strict=True)
        if not path.is_file() or path.suffix.casefold() not in IMAGES | RECORDINGS:
            raise AutomationError("Open a local image or recording; executable and shortcut files are excluded.")
        resolve_folder(str(path.parent))
        return path
    except OSError as exc:
        raise AutomationError("Media file is missing or cannot be accessed with your Windows permissions.") from exc


def media_identity(path):
    try:
        stat = path.stat()
    except OSError as exc:
        raise AutomationError("Media file is missing or cannot be accessed with your Windows permissions.") from exc
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class SearchResult:
    paths: tuple[Path, ...]
    scanned: int
    truncated: bool
    duration_ms: float
    skipped_directories: int = 0
    skipped_entries: int = 0

    @property
    def partial(self):
        return self.truncated or bool(self.skipped_directories or self.skipped_entries)


class LocalSearch:
    def __init__(self, max_entries=20000, timeout=8, max_depth=12):
        self.max_entries, self.timeout, self.max_depth = max_entries, timeout, max_depth

    def find(self, root, query, mode, cancel):
        if cancel.is_set():
            raise Cancelled("Cancelled before file discovery.")
        root = resolve_folder(root)
        if mode not in ("folders", "images", "recordings") or mode == "folders" and not term(query):
            raise AutomationError("Supply a folder or media name to search for.")
        generic = term(query) in GENERIC_MEDIA.get(mode, ())
        started, scanned, truncated = time.monotonic(), 0, False
        skipped_directories, skipped_entries = 0, 0
        queue, found, parents = deque([(root, 0)]), {}, {}
        extensions = IMAGES if mode == "images" else RECORDINGS
        while queue:
            if cancel.is_set():
                raise Cancelled("Cancelled during file discovery.")
            folder, depth = queue.popleft()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if cancel.is_set():
                            raise Cancelled("Cancelled during file discovery.")
                        if scanned >= self.max_entries or time.monotonic() - started >= self.timeout:
                            truncated = True
                            break
                        scanned += 1
                        if entry.name.startswith((".", "$", "~$")) or entry.name.casefold() in EXCLUDED:
                            continue
                        try:
                            stat = entry.stat(follow_symlinks=False)
                            # Do not cross junctions, symbolic links, hidden/system directories or volumes.
                            if entry.is_symlink() or getattr(stat, "st_file_attributes", 0) & (0x400 | 2 | 4):
                                continue
                            path = Path(entry.path)
                            if entry.is_dir(follow_symlinks=False):
                                if mode == "folders" and matching_name(entry.name, query):
                                    found[path] = stat.st_mtime_ns
                                if depth < self.max_depth:
                                    queue.append((path, depth + 1))
                                else:
                                    truncated = True
                            elif entry.is_file(follow_symlinks=False):
                                extension = path.suffix.casefold()
                                if mode != "folders" and extension in extensions and (generic or matching_name(entry.name, query) or matching_name(folder.name, query)):
                                    found[path] = stat.st_mtime_ns
                                elif mode == "folders" and term(query) in ("screenshot", "screenshots") and extension in IMAGES and matching_name(entry.name, query):
                                    parents[folder] = max(parents.get(folder, 0), stat.st_mtime_ns)
                        except OSError:
                            skipped_entries += 1
                            continue
            except OSError:
                skipped_directories += 1
                continue  # Permission failures do not widen access or abort other accessible folders.
            if scanned >= self.max_entries or time.monotonic() - started >= self.timeout:
                truncated = True
                break
        if cancel.is_set():
            raise Cancelled("Cancelled during file discovery.")
        ranked = found or parents
        paths = tuple(sorted(ranked, key=lambda p: (term(p.stem) != term(query), -ranked[p], str(p).casefold()))[:20])
        return SearchResult(paths, scanned, truncated, (time.monotonic() - started) * 1000,
                            skipped_directories, skipped_entries)


class MediaTools:
    def __init__(self, native):
        self.native = native
        self.opened = {}

    def open(self, path, identity, cancel):
        path = resolve_media(path)
        if media_identity(path) != tuple(identity):
            raise AutomationError("Media file changed after selection; no file was opened.")
        if cancel.is_set():
            raise Cancelled("Cancelled before opening media.")
        # A basename (including one cached for this path) cannot prove which file
        # a reused viewer currently displays. Unchanged pre-existing titles do
        # not establish a result for this dispatch.
        before = {window["hwnd"]: window["title"] for window in self.native.windows()}
        if cancel.is_set():
            raise Cancelled("Cancelled before opening media.")
        # Refresh immediately before the one association dispatch as window
        # discovery can take time or coincide with the file being replaced.
        if media_identity(resolve_media(path)) != tuple(identity):
            raise AutomationError("Media file changed after selection; no file was opened.")
        if cancel.is_set():
            raise Cancelled("Cancelled before opening media.")
        try:
            os.startfile(str(path), "open")
        except OSError as exc:
            raise AutomationError("Windows could not dispatch the media viewer association; no retry attempted.") from exc
        for _ in range(80):
            if cancel.wait(.1):
                raise Cancelled("Cancelled after media dispatch; the viewer may already be open.")
            matches = [w for w in self.native.windows() if path.name.casefold() in w["title"].casefold()
                       and before.get(w["hwnd"]) != w["title"] and not w.get("owner") and not w.get("cloaked")]
            for window in matches:
                self.native.focus(window["hwnd"])
                if cancel.is_set():
                    raise Cancelled("Cancelled after media dispatch; the viewer may already be open.")
                if self.native.window_ready(window["hwnd"]) and path.name.casefold() in self.native.gui.GetWindowText(window["hwnd"]).casefold():
                    self.opened[str(path)] = window["hwnd"]
                    return Result(True, "Media viewer foreground and requested filename visible: " + path.name)
        return Result(False, "Media dispatched once; a viewer showing the filename could not be verified. Check the viewer before retrying.")
