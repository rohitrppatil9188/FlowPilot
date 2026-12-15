import os
import stat
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.files import FileTools, PathBoundary


def scoped_mkdir(tmp_path, name="requested folder", task_id="task-one"):
    writable = tmp_path / "configured"
    writable.mkdir(exist_ok=True)
    boundary = PathBoundary([writable])
    target = tmp_path / name
    grant = boundary.authorize_mkdir(target, task_id=task_id)
    return boundary, boundary.with_grants(task_id=task_id, grants=(grant,)), target, grant


def make_directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link))
        except OSError:
            pytest.skip("This runtime does not permit creating symlinks or junctions")


def test_exact_mkdir_grant_creates_only_the_requested_outside_folder(tmp_path):
    base, scoped, target, _ = scoped_mkdir(tmp_path)

    FileTools(scoped).mkdir(target)

    assert target.is_dir()
    with pytest.raises(PermissionError):
        base.resolve(target, operation="mkdir")
    for unrelated in (target / "child", target.with_name("sibling")):
        with pytest.raises(PermissionError):
            FileTools(scoped).mkdir(unrelated)
        assert not unrelated.exists()


def test_mkdir_grant_does_not_authorize_other_file_operations(tmp_path):
    _, scoped, target, _ = scoped_mkdir(tmp_path)
    tools = FileTools(scoped)
    target.mkdir()
    source = scoped.roots[0] / "source.txt"
    source.write_text("keep", encoding="utf-8")

    for operation in (
        lambda: tools.write_new(target / "new.txt", "blocked"),
        lambda: tools.write_new(target, "blocked"),
        lambda: tools.copy(source, target / "copy.txt"),
        lambda: tools.move(source, target / "moved.txt"),
        lambda: tools.delete(target),
    ):
        with pytest.raises(PermissionError):
            operation()
    for operation in (None, "write_new", "copy", "move", "delete", "save_document", "open_path"):
        with pytest.raises(PermissionError):
            scoped.resolve(target, operation=operation)
    assert target.is_dir() and not tuple(target.iterdir())
    assert source.read_text(encoding="utf-8") == "keep"


def test_grants_cannot_be_reused_for_a_different_task_or_decoded_from_model_data(tmp_path):
    base, _, target, grant = scoped_mkdir(tmp_path)

    with pytest.raises(PermissionError):
        base.with_grants(task_id="another-task", grants=(grant,))
    with pytest.raises((PermissionError, TypeError)):
        base.with_grants(task_id="task-one", grants=({"path": str(target), "operation": "mkdir"},))
    with pytest.raises(FrozenInstanceError):
        grant.path = target.with_name("other")


def test_attaching_a_grant_cannot_reresolve_and_broaden_configured_roots(tmp_path, monkeypatch):
    root, redirected = tmp_path / "configured", tmp_path / "redirected"
    root.mkdir()
    redirected.mkdir()
    base = PathBoundary([root])
    grant = base.authorize_mkdir(tmp_path / "approved", task_id="task-one")
    original_resolve = Path.resolve

    def redirected_resolve(path, *args, **kwargs):
        if path == root:
            return redirected
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected_resolve)
    scoped = base.with_grants(task_id="task-one", grants=(grant,))

    with pytest.raises(PermissionError):
        scoped.resolve(redirected / "unapproved.txt")


def test_exact_folder_mkdir_is_idempotent_without_overwriting_existing_files(tmp_path):
    _, scoped, target, _ = scoped_mkdir(tmp_path)
    target.mkdir()
    kept = target / "keep.txt"
    kept.write_text("unchanged", encoding="utf-8")

    FileTools(scoped).mkdir(target)
    FileTools(scoped).mkdir(target)

    assert kept.read_text(encoding="utf-8") == "unchanged"
    file_target = tmp_path / "existing.txt"
    file_target.write_text("unchanged", encoding="utf-8")
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(file_target, task_id="task-two")
    assert file_target.read_text(encoding="utf-8") == "unchanged"


def test_creation_grant_does_not_build_missing_parent_directories(tmp_path):
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(tmp_path / "missing" / "child", task_id="task-one")
    assert not (tmp_path / "missing").exists()


def test_grant_normalizes_the_exact_target_and_keeps_default_root_protection(tmp_path):
    root = tmp_path / "configured"
    root.mkdir()
    base = PathBoundary([root], aliases={"safe": root})
    target = tmp_path / "approved"
    grant = base.authorize_mkdir(tmp_path / "ignored" / ".." / "approved", task_id="task-one")
    scoped = base.with_grants(task_id="task-one", grants=(grant,))

    assert scoped.resolve(target, operation="mkdir") == target
    assert scoped.resolve("safe", allow_root=True) == root
    with pytest.raises(PermissionError, match="whole root"):
        scoped.resolve(root)
    root_grant = base.authorize_mkdir(root, task_id="root-creation")
    exact_root = base.with_grants(task_id="root-creation", grants=(root_grant,))
    FileTools(exact_root).mkdir(root)
    with pytest.raises(PermissionError, match="whole root"):
        exact_root.resolve(root)


@pytest.mark.parametrize("path", ["relative/folder", "//server/share/new", "\\\\server\\share\\new", "bad\x00path"])
def test_grants_reject_unsafe_or_nonlocal_paths(path):
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(path, task_id="task-one")


def test_grants_reject_a_drive_or_filesystem_root(tmp_path):
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(Path(tmp_path.anchor), task_id="task-one")


@pytest.mark.skipif(os.name != "nt", reason="Windows path rules")
@pytest.mark.parametrize(
    "leaf",
    ["CON", "LPT1.txt", "CONIN$", "CONOUT$", "CON .txt", "COM\u00b9", "name:stream", "trailing.", "trailing ",
     "bad<name", "bad>name", "bad?name", "bad*name", 'bad"name', "bad|name", "bad\x01name"],
)
def test_grants_reject_windows_reserved_names_and_streams(tmp_path, leaf):
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(tmp_path / leaf, task_id="task-one")


@pytest.mark.skipif(os.name != "nt", reason="Windows path rules")
def test_windows_path_check_uses_os_path_isreserved_when_available(tmp_path, monkeypatch):
    seen = []

    def fake_isreserved(value):
        seen.append(str(value))
        return os.path.basename(str(value)).upper().split(".")[0] == "CON"

    monkeypatch.setattr(os.path, "isreserved", fake_isreserved, raising=False)
    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(tmp_path / "CON.txt", task_id="task-one")
    assert seen
    grant = PathBoundary([]).authorize_mkdir(tmp_path / "safe_folder", task_id="task-one")
    assert grant.path == (tmp_path / "safe_folder").resolve()


@pytest.mark.skipif(os.name != "nt", reason="Windows protected directories")
def test_grants_cannot_bypass_windows_protected_directory_policy(tmp_path, monkeypatch):
    protected = tmp_path / "fake windows"
    protected.mkdir()
    monkeypatch.setenv("WINDIR", str(protected))

    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(protected / "folder", task_id="task-one")


def test_scope_revalidates_parent_identity_before_each_resolution(tmp_path):
    parent = tmp_path / "outside parent"
    parent.mkdir()
    base = PathBoundary([])
    target = parent / "approved"
    grant = base.authorize_mkdir(target, task_id="task-one")
    scoped = base.with_grants(task_id="task-one", grants=(grant,))
    assert scoped.resolve(target, operation="mkdir") == target
    parent.rename(tmp_path / "original parent")
    parent.mkdir()

    with pytest.raises(PermissionError) as blocked:
        FileTools(scoped).mkdir(target)
    assert blocked.value.code == "task_scope_changed"
    assert not target.exists()


def test_scope_rejects_a_parent_redirected_by_a_symlink_or_junction(tmp_path):
    parent = tmp_path / "outside parent"
    redirected = tmp_path / "redirected"
    parent.mkdir()
    redirected.mkdir()
    base = PathBoundary([])
    target = parent / "approved"
    grant = base.authorize_mkdir(target, task_id="task-one")
    scoped = base.with_grants(task_id="task-one", grants=(grant,))
    parent.rename(tmp_path / "original parent")
    make_directory_link(parent, redirected)

    with pytest.raises(PermissionError):
        FileTools(scoped).mkdir(target)
    assert not (redirected / "approved").exists()


def test_grant_rejects_existing_symlink_or_junction_ancestry(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    make_directory_link(link, real)

    with pytest.raises(PermissionError):
        PathBoundary([]).authorize_mkdir(link / "approved", task_id="task-one")
    assert not (real / "approved").exists()


def test_scope_rejects_a_symlink_or_junction_at_the_exact_target(tmp_path):
    _, scoped, target, _ = scoped_mkdir(tmp_path)
    redirected = tmp_path / "redirected"
    redirected.mkdir()
    make_directory_link(target, redirected)

    with pytest.raises(PermissionError):
        FileTools(scoped).mkdir(target)
    assert not tuple(redirected.iterdir())


@pytest.mark.parametrize("changed_after_issue", [False, True])
def test_reparse_attribute_fails_closed_without_link_creation_privileges(tmp_path, monkeypatch, changed_after_issue):
    parent = tmp_path / "parent"
    parent.mkdir()
    base = PathBoundary([])
    target = parent / "approved"
    grant = base.authorize_mkdir(target, task_id="task-one") if changed_after_issue else None
    original_lstat = Path.lstat

    def reparse_lstat(path, *args, **kwargs):
        info = original_lstat(path, *args, **kwargs)
        if path == parent:
            return SimpleNamespace(
                st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                st_file_attributes=getattr(info, "st_file_attributes", 0)
                | getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400),
            )
        return info

    monkeypatch.setattr(Path, "lstat", reparse_lstat)
    with pytest.raises(PermissionError):
        if grant is None:
            base.authorize_mkdir(target, task_id="task-one")
        else:
            scoped = base.with_grants(task_id="task-one", grants=(grant,))
            FileTools(scoped).mkdir(target)
    assert not target.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing locks")
def test_mkdir_pins_parent_identity_during_the_filesystem_mutation(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    parent.mkdir()
    target = parent / "approved"
    base = PathBoundary([])
    grant = base.authorize_mkdir(target, task_id="task-one")
    scoped = base.with_grants(task_id="task-one", grants=(grant,))
    original_mkdir = Path.mkdir

    def interleaved_mkdir(path, *args, **kwargs):
        if path == target:
            with pytest.raises(PermissionError):
                parent.rename(tmp_path / "moved parent")
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", interleaved_mkdir)
    FileTools(scoped).mkdir(target)
    assert target.is_dir()
    assert not (tmp_path / "moved parent").exists()


def test_blocked_path_exposes_a_structured_permission_diagnostic(tmp_path):
    base = PathBoundary([tmp_path / "configured"])
    target = tmp_path / "outside"

    with pytest.raises(PermissionError) as blocked:
        base.resolve(target, operation="mkdir")

    error = blocked.value
    assert error.code == "outside_roots"
    assert error.path == str(target)
    assert error.operation == "mkdir"
    diagnostic = error.as_diagnostic()
    assert diagnostic["code"] == "outside_roots"
    assert diagnostic["path"] == str(target)
    assert diagnostic["operation"] == "mkdir"
    assert "outside configured file roots" in diagnostic["reason"]
