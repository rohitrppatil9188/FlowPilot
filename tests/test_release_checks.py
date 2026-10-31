"""Check release-scanner behavior using synthetic tokens and archives."""

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest


def scanner():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_release.py"
    spec = importlib.util.spec_from_file_location("release_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_secret_report_contains_location_and_rule_without_the_secret():
    guard = scanner()
    value = "ghp_" + "A" * 36
    issues = guard.findings("first line\nvalue=" + value, "owned.py")
    assert issues == [{"path": "owned.py", "line": 2, "rule": "github-token"}]
    assert value not in json.dumps(issues)


@pytest.mark.parametrize("path", ["runtime/profile.json", ".env", "x/context.md", ".git/config"])
def test_archive_guard_rejects_private_state_even_without_secrets(tmp_path, path):
    target = tmp_path / "owned.whl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(path, "No secret required to make this private")
        for license_name in ("LICENSE-MIT", "LICENSE-APACHE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
            archive.writestr(license_name, "Owned fixture notice")
    issues = scanner().artifact_findings(target)["findings"]
    assert {"path": path, "rule": "private-artifact-path"} in issues


def test_example_configuration_is_permitted_but_missing_licenses_fail(tmp_path):
    target = tmp_path / "owned.whl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(".env.example", "TYPESAFE_API_KEY=\n")
    issues = scanner().artifact_findings(target)["findings"]
    assert all(issue["rule"] == "missing-artifact-license" for issue in issues)
    assert len(issues) == 4


@pytest.mark.parametrize("suffix", [".attacker.test", ":443.attacker.test"])
def test_example_url_exception_does_not_allow_lookalike_domains(suffix):
    value = "https://user:pass@example.com" + suffix
    assert scanner().findings(value, "owned.py")[0]["rule"] == "credential-url"


def test_source_archive_omits_historical_docs_and_includes_release_material(tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts" / "package_source.py"
    spec = importlib.util.spec_from_file_location("source_packager", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    names = {
        "README.md",
        "LICENSE",
        "LICENSE-MIT",
        "LICENSE-APACHE",
        "NOTICE",
        "THIRD_PARTY_NOTICES.md",
        "docs/ARCHITECTURE.md",
        "docs/RELEASE_READINESS.md",
        "scripts/check_release.py",
        "third_party/licenses/owned.txt",
        "src/flowpilot/__init__.py",
        ".env.example",
        "Start FlowPilot - Codex.cmd",
    }
    for name in names | {"docs/private-handoff.md", ".env", "runtime/cookies"}:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("Owned fixture", encoding="utf-8")
    destination = module.package(tmp_path)
    with zipfile.ZipFile(destination) as archive:
        assert {name.removeprefix("FlowPilot/") for name in archive.namelist()} == names
    assert scanner().artifact_findings(destination)["findings"] == []
