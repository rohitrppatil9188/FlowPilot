"""Read-only evidence for an explicitly named new text output; no save recipe."""

import codecs
import hashlib
from dataclasses import dataclass
from pathlib import Path


def identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class NewTextOutput:
    path: Path
    resolved: Path
    initially_absent: bool

    @classmethod
    def capture(cls, value):
        path = Path(value)
        try:
            resolved = path.resolve()
            absent = path.is_absolute() and not path.exists() and not path.is_symlink()
            return cls(path, resolved, absent)
        except OSError:
            return cls(path, path, False)

    def matches(self, expected_sha256):
        if not self.initially_absent or not expected_sha256:
            return False
        try:
            if self.path.is_symlink() or self.path.resolve() != self.resolved:
                return False
            before = self.path.stat()
            if not self.path.is_file() or before.st_size > 131_072:
                return False
            with self.path.open("rb") as stream:
                raw = stream.read(131_073)
            after = self.path.stat()
            if (identity(before) != identity(after) or len(raw) != after.st_size
                or self.path.is_symlink() or self.path.resolve() != self.resolved):
                return False
            encoding = "utf-16" if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
            text = raw.decode(encoding).replace("\r\n", "\n")
            return hashlib.sha256(text.encode("utf-8")).hexdigest() == expected_sha256
        except (OSError, UnicodeError, ValueError):
            return False
