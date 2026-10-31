import pytest

from flowpilot.files import FileTools, PathBoundary
from flowpilot.models import Action
from flowpilot.policy import confirmation_reason


def test_boundary_and_file_operations(tmp_path):
    b = PathBoundary([tmp_path], aliases={"downloads": tmp_path})
    f = FileTools(b)
    target = b.resolve("Downloads/Research")
    f.mkdir(target)
    assert target.is_dir()
    src = target / "a.txt"
    f.write_new(src, "Hello")
    dst = target / "b.txt"
    f.copy(src, dst)
    assert dst.read_text() == "Hello"
    with pytest.raises(FileExistsError):
        f.copy(src, dst)
    with pytest.raises(PermissionError):
        b.resolve(tmp_path.parent / "escape")
    with pytest.raises(PermissionError):
        b.resolve(tmp_path)


def test_symlink_escape(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "_outside")
    outside.mkdir(exist_ok=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires developer mode on this Windows account")
    with pytest.raises(PermissionError):
        PathBoundary([tmp_path]).resolve(link / "secret.txt")


@pytest.mark.parametrize(
    "kind",
    [
        "delete",
        "move",
        "close_window",
        "click",
        "keys",
        "type_text",
        "mouse_click",
        "browser_click",
        "browser_fill",
        "save_document",
    ],
)
def test_sensitive_operations_require_confirmation(kind):
    assert confirmation_reason(Action("a", kind, {}, "test", target_hwnd=1))


def test_readonly_actions_do_not_require_confirmation():
    assert not confirmation_reason(Action("a", "open_app", {"app": "notepad"}, "open"))
