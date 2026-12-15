import os
import shutil
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from .path_capabilities import PathBoundaryError, TaskPathGrant, lexical_path, validate_grants


class PathBoundary:
    def __init__(self, roots, aliases=None):
        self.roots = tuple(Path(p).expanduser().resolve() for p in roots)
        self.aliases = {k.lower(): Path(v).resolve() for k, v in (aliases or {}).items()}
        self._grants = ()
        self.task_id = None

    def _candidate_path(self, value, *, operation=None, exact=False):
        text = str(value) if exact else str(value).strip()
        if "\x00" in text or text.startswith(("\\\\", "//")):
            raise PathBoundaryError(
                "unsafe_path", "UNC/network paths and null bytes are not supported.",
                path=value, operation=operation,
            )
        parts = text.replace("\\", "/").split("/", 1)
        base = self.aliases.get(parts[0].lower())
        path = base / parts[1] if base and len(parts) == 2 else base if base else Path(text).expanduser()
        if not path.is_absolute():
            raise PathBoundaryError(
                "unsafe_path", "Use a known folder or an absolute path.", path=value, operation=operation,
            )
        if exact:
            self._check_windows_path(path, operation=operation)
        return path

    def _check_windows_path(self, path, *, operation=None, extra_protected=False):
        if os.name == "nt":
            w = PureWindowsPath(path)
            is_reserved = getattr(os.path, "isreserved", None)
            reserved = is_reserved(w) if is_reserved is not None else w.is_reserved()
            if reserved or any(
                p not in (".", "..")
                and (":" in p or p.rstrip(" .") != p or any(c in '<>"|?*' or ord(c) < 32 for c in p))
                for p in w.parts[1:]
            ):
                raise PathBoundaryError(
                    "unsafe_path", "Reserved Windows filename or alternate data stream.",
                    path=path, operation=operation,
                )
            protected = [
                Path(os.environ.get("WINDIR", "C:/Windows")),
                Path(os.environ.get("ProgramFiles", "C:/Program Files")),
                Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
            ]
            if extra_protected:
                protected += [
                    Path(os.environ.get("ProgramData", "C:/ProgramData")),
                    Path(path.anchor) / "System Volume Information",
                    Path(path.anchor) / "$Recycle.Bin",
                ]
                appdata = os.environ.get("APPDATA")
                if appdata:
                    protected.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")
                userprofile = os.environ.get("USERPROFILE")
                if userprofile:
                    protected.append(Path(userprofile) / ".ssh")
            if any(path.is_relative_to(p.resolve()) for p in protected):
                raise PathBoundaryError(
                    "protected_path", "Windows and Program Files are protected.",
                    path=path, operation=operation,
                )

    def authorize_path(self, value, *, task_id, operation):
        """Issue a single-step pinned grant for a user-authored mkdir, copy, or move path."""
        path = self._candidate_path(value, operation=operation, exact=True)
        lexical = lexical_path(path)
        resolved = path.resolve()
        if lexical.parent == lexical:
            raise PathBoundaryError(
                "root_forbidden", "A drive or filesystem root cannot receive a path grant.",
                path=lexical, operation=operation,
            )
        self._check_windows_path(resolved, operation=operation, extra_protected=True)
        if resolved != lexical:
            raise PathBoundaryError(
                "unsafe_path", "Symlink or junction paths cannot receive an exact path grant.",
                path=path, operation=operation,
            )
        return TaskPathGrant._issue(lexical, task_id=task_id, operation=operation)

    def authorize_mkdir(self, value, *, task_id):
        """Issue a grant only after trusted local user/session authorization.

        Calling this is a privileged decision. Never call it on paths merely
        proposed by a planner, MCP response, webpage, or an approval-mode flag.
        """
        return self.authorize_path(value, task_id=task_id, operation="mkdir")

    def with_grants(self, *, task_id, grants):
        """Return a separate per-task boundary without modifying base roots."""
        # Preserve the already normalized policy. Re-running construction could
        # follow a newly replaced root junction and silently broaden that policy.
        scoped = object.__new__(PathBoundary)
        scoped.roots = self.roots
        scoped.aliases = self.aliases.copy()
        scoped._grants = validate_grants(task_id, grants)
        scoped.task_id = task_id
        return scoped

    def resolve(self, value, allow_root=False, *, operation=None):
        path = self._candidate_path(value, operation=operation, exact=operation in ("mkdir", "copy", "move"))
        lexical = lexical_path(path)
        # Check the lexical grant first, before resolution can hide a replaced junction.
        if operation in ("mkdir", "copy", "move"):
            for grant in self._grants:
                if grant.operation == operation and grant.path == lexical:
                    grant.revalidate()
                    self._check_windows_path(lexical, operation=operation, extra_protected=True)
                    if path.resolve() != grant.path:
                        raise PathBoundaryError(
                            "task_scope_changed", "The granted folder path now resolves elsewhere.",
                            path=path, operation=operation,
                        )
                    return grant.path
        # resolve() follows existing symlinks/junctions for ordinary configured roots.
        resolved = path.resolve()
        if not any(resolved.is_relative_to(root) for root in self.roots):
            raise PathBoundaryError(
                "outside_roots", "Path is outside configured file roots.", path=resolved, operation=operation,
            )
        if resolved in self.roots and not allow_root:
            raise PathBoundaryError(
                "root_forbidden", "Operations on a whole root folder are forbidden.",
                path=resolved, operation=operation,
            )
        self._check_windows_path(resolved, operation=operation)
        return resolved

    @contextmanager
    def mkdir_target(self, value):
        path = self.resolve(value, operation="mkdir")
        grant = next((grant for grant in self._grants if grant.path == path), None)
        if grant is None:
            yield path
        else:
            with grant.pin():
                yield self.resolve(value, operation="mkdir")


class FileTools:
    def __init__(self, boundary):
        self.boundary = boundary

    def mkdir(self, path):
        with self.boundary.mkdir_target(path) as p:
            p.mkdir(exist_ok=True)  # idempotent; never silently builds unrelated parents

    def write_new(self, path, text):
        p = self.boundary.resolve(path)
        with p.open("x", encoding="utf-8") as f:
            f.write(text)

    def copy(self, source, destination):
        src = self.boundary.resolve(source, operation="copy")
        cand_dst = self.boundary._candidate_path(destination, operation="copy")
        if cand_dst.is_dir():
            dst = self.boundary.resolve(cand_dst / src.name, operation="copy")
        else:
            dst = self.boundary.resolve(destination, operation="copy")
        if src.is_dir():
            if dst.exists():
                raise FileExistsError(dst)
            if dst.is_relative_to(src):
                raise ValueError("Cannot copy a folder inside itself.")
            shutil.copytree(src, dst, symlinks=False, dirs_exist_ok=False)
            return dst
        if not src.is_file():
            raise ValueError("Copy source must be an existing file or folder.")
        # Exclusive creation prevents overwriting a file that appeared after confirmation.
        with src.open("rb") as r, dst.open("xb") as w:
            shutil.copyfileobj(r, w)
        return dst

    def move(self, source, destination):
        src = self.boundary.resolve(source, operation="move")
        cand_dst = self.boundary._candidate_path(destination, operation="move")
        if cand_dst.is_dir():
            dst = self.boundary.resolve(cand_dst / src.name, operation="move")
        else:
            dst = self.boundary.resolve(destination, operation="move")
        if dst.exists():
            raise FileExistsError(dst)
        if dst.is_relative_to(src):
            raise ValueError("Cannot move a folder inside itself.")
        if os.name == "nt":
            # os.rename on Windows never replaces an existing destination.
            os.rename(src, dst)
        else:
            if not src.is_file():
                raise ValueError("Directory move only supported on Windows.")
            self.copy(src, dst)
            src.unlink()

    def delete(self, path):
        from send2trash import send2trash

        send2trash(str(self.boundary.resolve(path)))
