"""In-process capabilities issued only by the trusted local task/session layer.

Planner responses and other external content are data, not authorization. They
must never be deserialized into these objects or passed to a grant issuer.
"""

import os
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

_ISSUER = object()


class PathBoundaryError(PermissionError):
    """A blocked path with a stable reason for local candidate diagnostics."""

    def __init__(self, code, reason, *, path=None, operation=None):
        super().__init__(reason)
        self.code = code
        self.path = str(path) if path is not None else None
        self.operation = operation

    def as_diagnostic(self):
        return {"code": self.code, "reason": str(self), "path": self.path, "operation": self.operation}


def _plain_directory_identity(path, *, operation="mkdir", changed=False):
    code = "task_scope_changed" if changed else "unsafe_path"
    try:
        info = path.lstat()
    except OSError as exc:
        raise PathBoundaryError(
            code, "The exact folder grant requires an existing, unchanged parent directory.",
            path=path, operation=operation,
        ) from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    ):
        raise PathBoundaryError(
            code, "Symlink, junction, or non-directory paths cannot receive an exact folder grant.",
            path=path, operation=operation,
        )
    return info.st_dev, info.st_ino


def _check_target(path, *, changed=False):
    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PathBoundaryError(
            "task_scope_changed" if changed else "unsafe_path", "Cannot verify the exact folder target.",
            path=path, operation="mkdir",
        ) from exc
    _plain_directory_identity(path, changed=changed)


@contextmanager
def _pin_windows_directory(path):
    """Deny concurrent writes/renames to an ancestor during one exact mkdir."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    close = kernel32.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES, FILE_SHARE_READ, OPEN_EXISTING, and
    # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT. Denying write
    # and delete sharing prevents retagging or moving the pinned directory.
    # Attribute-only handles do not participate in Windows sharing checks.
    handle = create(str(path), 0x81, 0x1, None, 3, 0x02000000 | 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise PathBoundaryError(
            "task_scope_changed", "Cannot pin the exact folder's parent directory for creation.",
            path=path, operation="mkdir",
        )
    try:
        yield
    finally:
        close(handle)


@dataclass(frozen=True, init=False)
class TaskPathGrant:
    """One exact mkdir target, pinned to its real parent directory ancestry.

    Obtain this through PathBoundary.authorize_mkdir after the trusted local
    session has established the user's permission. This is deliberately not a
    data-model constructor or a planner-supplied approval flag.
    """

    task_id: str
    path: Path
    operation: str
    _ancestry: tuple = field(repr=False)
    _issuer: object = field(repr=False, compare=False)

    @classmethod
    def _issue(cls, path, *, task_id, operation="mkdir"):
        if not isinstance(task_id, str) or not task_id.strip():
            raise PathBoundaryError("task_grant_mismatch", "An exact folder grant requires a task ID.")
        if operation not in ("mkdir", "copy", "move"):
            raise PathBoundaryError("task_grant_mismatch", "Unsupported task path grant operation.")
        ancestry = tuple(
            (parent, _plain_directory_identity(parent)) for parent in reversed(path.parents)
        )
        _check_target(path)
        grant = object.__new__(cls)
        for name, value in (
            ("task_id", task_id), ("path", path), ("operation", operation),
            ("_ancestry", ancestry), ("_issuer", _ISSUER),
        ):
            object.__setattr__(grant, name, value)
        return grant

    def revalidate(self):
        for parent, identity in self._ancestry:
            if _plain_directory_identity(parent, changed=True) != identity:
                raise PathBoundaryError(
                    "task_scope_changed", "A parent directory changed after the exact folder grant was issued.",
                    path=self.path, operation=self.operation,
                )
        _check_target(self.path, changed=True)

    @contextmanager
    def pin(self):
        """Hold existing ancestors stable for the Windows filesystem effect."""
        with ExitStack() as stack:
            if os.name == "nt":
                for parent, _ in self._ancestry:
                    stack.enter_context(_pin_windows_directory(parent))
            self.revalidate()
            yield
            self.revalidate()


def validate_grants(task_id, grants):
    """Freeze issued objects for one task; mappings and external flags fail closed."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise PathBoundaryError("task_grant_mismatch", "A folder grant scope requires a task ID.")
    grants = tuple(grants)
    if any(
        not isinstance(grant, TaskPathGrant)
        or getattr(grant, "_issuer", None) is not _ISSUER
        or grant.task_id != task_id
        for grant in grants
    ):
        raise PathBoundaryError("task_grant_mismatch", "Folder grants belong only to their issuing task.")
    return grants


def lexical_path(path):
    """Normalize dots and case through Path without following junctions or links."""
    return Path(os.path.abspath(path))
