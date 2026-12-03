"""Build a public source archive from an explicit allowlist; never read credentials."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT_FILES = (
    "README.md",
    "pyproject.toml",
    "requirements.lock",
    "MANIFEST.in",
    "setup.ps1",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    "LICENSE",
    "LICENSE-MIT",
    "LICENSE-APACHE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "CHANGELOG.md",
)
PUBLIC_DOCS = (
    "ARCHITECTURE.md",
    "INSTALLATION.md",
    "CONFIGURATION.md",
    "DEVELOPMENT.md",
    "TROUBLESHOOTING.md",
    "RELEASE.md",
    "RELEASE_READINESS.md",
)


def package(root):
    root = Path(root).resolve()
    files = [root / name for name in ROOT_FILES]
    files.extend(root.glob("Start FlowPilot*.cmd"))
    files.extend(root / "docs" / name for name in PUBLIC_DOCS)
    for directory, suffixes in (
        ("src/flowpilot", {".py"}),
        ("tests", {".py"}),
        ("scripts", {".py"}),
        ("packaging", {".spec", ".iss", ".py", ".md"}),
        (".github", {".md", ".yml", ".yaml"}),
        ("third_party/licenses", None),
    ):
        files.extend(
            path
            for path in (root / directory).rglob("*")
            if path.is_file()
            and (suffixes is None or path.suffix in suffixes)
            and "__pycache__" not in path.parts
        )
    destination = root / "dist" / "FlowPilot-source.zip"
    destination.parent.mkdir(exist_ok=True)
    with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        for path in sorted(set(files)):
            if path.is_file() and not path.is_symlink():
                archive.write(path, Path("FlowPilot") / path.relative_to(root))
    with ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("Source archive integrity check failed")
        print(f"Packaged {len(archive.namelist())} source files: {destination}")
    return destination


if __name__ == "__main__":
    package(Path(__file__).resolve().parents[1])
