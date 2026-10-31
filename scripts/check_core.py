"""Explicit unattended checks: no Tk windows, native input, live Jev or microphone."""

import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
runtime = root / "runtime"
runtime.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix="core-check-", dir=runtime) as temporary:
    target = Path(temporary).resolve()
    assert target.is_relative_to(runtime.resolve()), "Core fixture directory must stay in workspace runtime"
    completed = subprocess.run(
    [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-W",
        "error",
        "-m",
        "not integration and not gui and not browser",
        "-p", "no:cacheprovider",
        "--basetemp",
        str(target),
        str(root / "tests"),
    ],
    cwd=root,
    )
raise SystemExit(completed.returncode)
