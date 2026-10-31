"""Read-only release guard. Reports locations/rules, never matching secret text.

This is a targeted guard, not a substitute for manual review or secret scanning
by the hosting provider. Run it before staging, after commits and on artifacts.
"""

import argparse
import json
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

RULES = {
    "private-key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{70,})\b"),
    "google-api-key": re.compile(r"\bAIza[A-Za-z0-9_-]{35}\b"),
    "aws-access-key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "openai-style-key": re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}\b"),
    "credential-url": re.compile(r"https?://[^\s/@:]+:[^\s/@]+@", re.I),
}
PRIVATE_PARTS = {".git", ".venv", "runtime", "__pycache__", "chrome-profile", "browser-profile"}
PRIVATE_NAMES = {"context.md", "handoff.md", "answer.md", "auth.json", "cookies", "login data"}
ROOT = Path(__file__).resolve().parents[1]


def findings(data, location):
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    result = []
    for rule, pattern in RULES.items():
        for match in pattern.finditer(text):
            if rule == "credential-url" and any(
                re.match(re.escape(example) + r"(?=$|[\s/\x22\x27<>)\]?#])", text[match.start() :])
                for example in ("https://user:pass@example.com", "https://user:password@example.test/")
            ):
                continue  # Exact inert URL fixtures used to test rejection; no real credentials.
            result.append({"path": location, "line": text.count("\n", 0, match.start()) + 1, "rule": rule})
    return result


def private_path(name):
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return any(p.lower() in PRIVATE_PARTS for p in parts) or any(
        p.lower() in PRIVATE_NAMES or (p.startswith(".env") and p != ".env.example") for p in parts
    )


def candidate_files(root):
    output = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root
    )
    return sorted(set(p.decode("utf-8") for p in output.split(b"\0") if p))


def history_findings(root):
    output = subprocess.check_output(["git", "rev-list", "--objects", "--all"], cwd=root)
    entries = [row.partition(" ") for row in output.decode("utf-8").splitlines()]
    types = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input="".join(oid + "\n" for oid, _, _ in entries),
        text=True,
        stdout=subprocess.PIPE,
        check=True,
        cwd=root,
    ).stdout.splitlines()
    names = {oid: name for oid, _, name in entries}
    blobs = [row.split()[0] for row in types if row.endswith(" blob")]
    issues = []
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
        for oid in blobs:
            process.stdin.write((oid + "\n").encode())
            process.stdin.flush()
            header = process.stdout.readline().split()
            data = process.stdout.read(int(header[2]))
            process.stdout.read(1)
            name = names[oid]
            if private_path(name):
                issues.append({"path": name, "object": oid, "rule": "private-history-path"})
            issues.extend({**issue, "object": oid} for issue in findings(data, name))
        process.stdin.close()
        process.wait(timeout=10)
    return {"blobs": len(blobs), "findings": issues}


def artifact_findings(path):
    issues, members = [], []
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            members = [(name, archive.read(name)) for name in archive.namelist() if not name.endswith("/")]
    else:
        with tarfile.open(path, "r:*") as archive:
            for member in archive.getmembers():
                if member.isfile():
                    members.append((member.name, archive.extractfile(member).read()))
                elif member.issym() or member.islnk():
                    issues.append({"path": member.name, "rule": "archive-link"})
    for name, content in members:
        if private_path(name):
            issues.append({"path": name, "rule": "private-artifact-path"})
        issues.extend(findings(content, name))
    for name in ("LICENSE-MIT", "LICENSE-APACHE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
        if not any(PurePosixPath(member).name == name for member, _ in members):
            issues.append({"path": name, "rule": "missing-artifact-license"})
    return {"artifact": path.name, "files": len(members), "findings": issues}


def check_candidates(root):
    names, issues = candidate_files(root), []
    for name in names:
        path = root / name
        if private_path(name) or path.is_symlink():
            issues.append({"path": name, "rule": "private-or-linked-candidate"})
        if path.is_file():
            issues.extend(findings(path.read_bytes(), name))
        # Preserve upstream notices verbatim; their links refer to upstream trees.
        if path.suffix == ".md" and path.is_file() and not name.startswith("third_party/licenses/"):
            content = path.read_text(encoding="utf-8-sig")
            for target in re.findall(r"\]\(([^)]+)\)", content):
                target = target.strip("<>").split("#", 1)[0]
                if (
                    target
                    and not re.match(r"^[a-zA-Z][\w+.-]*:", target)
                    and not (path.parent / target).exists()
                ):
                    issues.append({"path": name, "rule": "missing-local-link", "target": target})
    return {"candidate_files": len(names), "findings": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, action="append", default=[])
    parser.add_argument("--history", action="store_true")
    args = parser.parse_args()
    report = check_candidates(ROOT)
    if args.history:
        report["history"] = history_findings(ROOT)
    report["artifacts"] = [artifact_findings(path) for path in args.artifact]
    print(json.dumps(report, indent=2))
    return int(
        bool(
            report["findings"]
            or report.get("history", {}).get("findings")
            or any(item["findings"] for item in report["artifacts"])
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
