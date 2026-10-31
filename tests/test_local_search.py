import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError, Cancelled
from flowpilot.parser import CommandParser


@pytest.mark.parametrize("command,kind,mode,query", [
    ("Find screenshots on F drive", "find_local", "folders", "screenshots"),
    ("Open a screenshot on the F drive", "find_local", "images", "screenshot"),
    ("Search for recordings on F drive", "find_local", "folders", "recordings"),
    ("Open any screen recording on F drive", "find_local", "recordings", "screen recording"),
])
def test_spoken_drive_and_item_name_need_no_path(command, kind, mode, query):
    step = CommandParser().parse(command).steps[0]
    assert step.kind == kind and step.args == {"root": "F:/", "mode": mode, "query": query}


def test_open_drive_and_search_then_open_in_current_folder():
    plan = CommandParser().parse("Open This PC, go to F drive, find screenshots on F drive, and open a screenshot in that folder")
    assert [s.kind for s in plan.steps] == ["open_location", "open_path", "find_local", "find_local"]
    assert plan.steps[-1].args["root"] == "@current_folder"


def searcher(**kwargs):
    from flowpilot.local_search import LocalSearch
    return LocalSearch(**kwargs)


def test_search_finds_nested_new_folders_and_screenshot_images(tmp_path):
    nested = tmp_path / "New folder" / "New folder 2" / "Screenshots"
    nested.mkdir(parents=True)
    (nested / "Screenshot of SVG.png").write_bytes(b"image fixture")
    (nested / "run.ps1").write_text("fixture")
    tool = searcher()
    folders = tool.find(tmp_path, "screenshots", "folders", threading.Event())
    assert folders.paths == (nested,)
    images = tool.find(nested, "screenshot", "images", threading.Event())
    assert images.paths == (nested / "Screenshot of SVG.png",)
    assert not images.truncated


def test_named_folder_aliases_and_recording_extensions(tmp_path):
    captures = tmp_path / "Screen Shots"
    captures.mkdir()
    video = captures / "Screen Recording 01.mp4"
    video.write_bytes(b"video fixture")
    assert searcher().find(tmp_path, "screenshots", "folders", threading.Event()).paths == (captures,)
    assert searcher().find(tmp_path, "screen recording", "recordings", threading.Event()).paths == (video,)


def test_search_cancellation_is_checked_inside_scanning(tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        searcher().find(tmp_path, "screenshots", "folders", cancel)


def test_budget_limit_is_reported_without_claiming_complete_search(tmp_path):
    for i in range(8):
        (tmp_path / ("Folder " + str(i))).mkdir()
    result = searcher(max_entries=2).find(tmp_path, "screenshots", "folders", threading.Event())
    assert result.truncated and result.scanned <= 2


def test_search_does_not_follow_symlinks_or_hidden_metadata(tmp_path):
    (tmp_path / ".git" / "Screenshots").mkdir(parents=True)
    result = searcher().find(tmp_path, "screenshots", "folders", threading.Event())
    assert result.paths == ()


def test_no_network_or_missing_search_root():
    for root in ("//server/share", "no such root"):
        with pytest.raises(AutomationError):
            searcher().find(root, "screenshots", "folders", threading.Event())


def test_resolving_media_never_allows_executables(tmp_path):
    from flowpilot.local_search import resolve_media
    file = tmp_path / "installer.exe"
    file.write_bytes(b"fixture")
    with pytest.raises(AutomationError, match="image|recording|media"):
        resolve_media(file)


def test_file_type_and_identity_are_rechecked_before_open(tmp_path):
    from flowpilot.local_search import media_identity, resolve_media
    file = tmp_path / "Screenshot.png"
    file.write_bytes(b"fixture")
    resolved = resolve_media(file)
    before = media_identity(resolved)
    file.write_bytes(b"new contents")
    assert media_identity(resolved) != before


@pytest.mark.parametrize("mode,query,filename", [
    ("images", "image", "holiday.PNG"),
    ("images", "photos", "holiday.jpg"),
    ("images", "pictures", "holiday.webp"),
    ("images", "", "holiday.png"),
    ("recordings", "video", "holiday.MP4"),
    ("recordings", "recordings", "holiday.mov"),
    ("recordings", "screen recording", "holiday.webm"),
    ("recordings", "", "holiday.mkv"),
])
def test_generic_media_queries_find_unrelated_filenames_by_extension(tmp_path, mode, query, filename):
    media = tmp_path / filename
    media.write_bytes(b"metadata fixture only")
    (tmp_path / "holiday.exe").write_bytes(b"excluded")
    assert searcher().find(tmp_path, query, mode, threading.Event()).paths == (media,)


@pytest.mark.parametrize("mode,query,matching,other", [
    ("images", "screenshot", "Screenshot 1.png", "holiday.png"),
    ("images", "holiday", "holiday.png", "unrelated.png"),
    ("recordings", "meeting", "meeting.mp4", "unrelated.mp4"),
])
def test_specific_media_queries_preserve_name_matching(tmp_path, mode, query, matching, other):
    requested = tmp_path / matching
    requested.write_bytes(b"fixture")
    (tmp_path / other).write_bytes(b"fixture")
    assert searcher().find(tmp_path, query, mode, threading.Event()).paths == (requested,)


def test_inaccessible_directory_reports_partial_coverage_and_accessible_matches(tmp_path, monkeypatch):
    from flowpilot import local_search
    blocked = tmp_path / "Restricted"
    blocked.mkdir()
    readable = tmp_path / "Readable"
    readable.mkdir()
    image = readable / "holiday.png"
    image.write_bytes(b"fixture")
    actual_scandir = local_search.os.scandir

    def scandir(folder):
        if Path(folder) == blocked:
            raise PermissionError("fixture access denied")
        return actual_scandir(folder)

    monkeypatch.setattr(local_search.os, "scandir", scandir)
    result = searcher().find(tmp_path, "images", "images", threading.Event())
    assert result.paths == (image,)
    assert result.partial and not result.truncated
    assert result.skipped_directories == 1 and result.skipped_entries == 0


def test_entry_stat_failure_reports_partial_coverage(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    entry = SimpleNamespace(name=image.name, path=str(image))

    def denied_stat(**kwargs):
        raise PermissionError("fixture stat access denied")

    entry.stat = denied_stat
    class Entries:
        def __enter__(self):
            return iter([entry])

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(local_search.os, "scandir", lambda folder: Entries())
    result = searcher().find(tmp_path, "images", "images", threading.Event())
    assert result.paths == () and result.partial
    assert result.skipped_entries == 1 and result.skipped_directories == 0


def test_old_search_result_construction_defaults_to_complete_coverage():
    from flowpilot.local_search import SearchResult
    result = SearchResult((), 3, False, 1.0)
    assert not result.partial
    assert result.skipped_entries == result.skipped_directories == 0


def test_depth_limit_reports_partial_coverage(tmp_path):
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "holiday.png").write_bytes(b"fixture")
    result = searcher(max_depth=0).find(tmp_path, "images", "images", threading.Event())
    assert result.paths == () and result.truncated and result.partial


def test_search_cancellation_during_entry_stat_aborts_without_results(tmp_path, monkeypatch):
    from flowpilot import local_search
    cancel = threading.Event()
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    entry = SimpleNamespace(name=image.name, path=str(image))

    def cancel_stat(**kwargs):
        cancel.set()
        return image.stat()

    entry.stat = cancel_stat
    entry.is_symlink = lambda: False
    entry.is_dir = lambda **kwargs: False
    entry.is_file = lambda **kwargs: True
    class Entries:
        def __enter__(self):
            return iter([entry])

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(local_search.os, "scandir", lambda folder: Entries())
    with pytest.raises(Cancelled):
        searcher().find(tmp_path, "images", "images", cancel)


def test_resolving_missing_media_normalizes_error(tmp_path):
    from flowpilot.local_search import resolve_media
    with pytest.raises(AutomationError, match="missing|access"):
        resolve_media(tmp_path / "missing.png")


def test_resolving_inaccessible_media_normalizes_error(tmp_path, monkeypatch):
    from flowpilot.local_search import resolve_media
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    actual_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        if path == image:
            raise PermissionError("fixture access denied")
        return actual_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(AutomationError, match="missing|access"):
        resolve_media(image)


def media_native():
    native = SimpleNamespace()
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetWindowText=lambda hwnd: "holiday.png")
    native.focused = []
    native.focus = native.focused.append
    native.window_ready = lambda hwnd: True
    native.windows = lambda: []
    return native


def test_moved_media_is_rejected_without_association_dispatch(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    identity = local_search.media_identity(image)
    image.rename(tmp_path / "moved.png")
    dispatched = []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    with pytest.raises(AutomationError):
        local_search.MediaTools(media_native()).open(image, identity, threading.Event())
    assert dispatched == []


def test_replaced_media_identity_is_rejected_without_dispatch(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    identity = local_search.media_identity(image)
    image.rename(tmp_path / "old.png")
    image.write_bytes(b"other fixture")
    dispatched = []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    with pytest.raises(AutomationError, match="changed"):
        local_search.MediaTools(media_native()).open(image, identity, threading.Event())
    assert dispatched == []


def test_existing_same_filename_window_is_not_reused_as_path_evidence(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    native = media_native()
    native.windows = lambda: [{"hwnd": 7, "title": "holiday.png", "owner": 0, "cloaked": False}]
    tool = local_search.MediaTools(native)
    tool.opened[str(image.resolve())] = 7
    dispatched = []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda timeout: False)
    result = tool.open(image, local_search.media_identity(image), cancel)
    assert not result.verified and native.focused == []
    assert dispatched == [(str(image.resolve()), "open")]


def test_association_error_is_normalized_and_never_retried(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    dispatched = []

    def denied_dispatch(*args):
        dispatched.append(args)
        raise OSError("fixture no association")

    monkeypatch.setattr(local_search.os, "startfile", denied_dispatch)
    with pytest.raises(AutomationError, match="association|dispatch|viewer"):
        local_search.MediaTools(media_native()).open(image, local_search.media_identity(image), threading.Event())
    assert len(dispatched) == 1


def test_media_replaced_during_window_observation_is_not_dispatched(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    identity = local_search.media_identity(image)
    native = media_native()

    def windows():
        image.write_bytes(b"changed while observing")
        return []

    native.windows = windows
    dispatched = []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    with pytest.raises(AutomationError, match="changed"):
        local_search.MediaTools(native).open(image, identity, threading.Event())
    assert dispatched == []


def test_cancelled_final_media_identity_check_prevents_dispatch(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    cancel = threading.Event()
    identity = local_search.media_identity(image)
    actual_identity = local_search.media_identity
    checks = []

    def cancelling_identity(path):
        checks.append(path)
        if len(checks) == 2:
            cancel.set()
        return actual_identity(path)

    monkeypatch.setattr(local_search, "media_identity", cancelling_identity)
    dispatched = []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    with pytest.raises(Cancelled):
        local_search.MediaTools(media_native()).open(image, identity, cancel)
    assert dispatched == []


def test_viewer_filename_readback_after_focus_must_still_match(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    native = media_native()
    native.gui.GetWindowText = lambda hwnd: "different.png"
    windows = [{"hwnd": 7, "title": "holiday.png", "owner": 0, "cloaked": False}]
    dispatched = []
    native.windows = lambda: windows if dispatched else []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda timeout: False)
    result = local_search.MediaTools(native).open(image, local_search.media_identity(image), cancel)
    assert not result.verified and len(dispatched) == 1


def test_time_budget_reports_partial_before_scanning_entries(tmp_path):
    (tmp_path / "holiday.png").write_bytes(b"fixture")
    result = searcher(timeout=0).find(tmp_path, "images", "images", threading.Event())
    assert result.paths == () and result.scanned == 0 and result.partial


def test_cancel_after_dispatch_never_replays_association(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"fixture")
    cancel = threading.Event()
    dispatched = []

    def dispatch(*args):
        dispatched.append(args)
        cancel.set()

    monkeypatch.setattr(local_search.os, "startfile", dispatch)
    with pytest.raises(Cancelled, match="after media dispatch"):
        local_search.MediaTools(media_native()).open(image, local_search.media_identity(image), cancel)
    assert len(dispatched) == 1


def test_new_viewer_reports_only_filename_and_foreground_evidence(tmp_path, monkeypatch):
    from flowpilot import local_search
    image = tmp_path / "holiday.png"
    image.write_bytes(b"metadata fixture, not decoded image data")
    native = media_native()
    windows = [{"hwnd": 7, "title": "holiday.png", "owner": 0, "cloaked": False}]
    dispatched = []
    native.windows = lambda: windows if dispatched else []
    monkeypatch.setattr(local_search.os, "startfile", lambda *args: dispatched.append(args))
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda timeout: False)
    result = local_search.MediaTools(native).open(image, local_search.media_identity(image), cancel)
    assert result.verified and native.focused == [7] and len(dispatched) == 1
    assert "filename visible" in result.detail


def test_media_identity_stat_error_is_normalized(tmp_path):
    from flowpilot.local_search import media_identity
    with pytest.raises(AutomationError, match="missing|access"):
        media_identity(tmp_path / "missing.png")


@pytest.mark.parametrize("path", ["//server/share/holiday.png", "\\\\?\\C:\\holiday.png"])
def test_media_resolution_rejects_network_and_device_paths(path):
    from flowpilot.local_search import resolve_media
    with pytest.raises(AutomationError):
        resolve_media(path)
