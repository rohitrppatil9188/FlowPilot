"""Live & adversarial tests for DPAPI secret storage, Welcome Wizard, Settings, Tray, and packaging."""

import json
import os
from pathlib import Path

import pytest

from flowpilot.config import Config
from flowpilot.onboarding import run_system_readiness_checks
from flowpilot.tray import FlowPilotTray, render_tray_icon_file
from flowpilot.user_settings import (
    config_to_mode,
    delete_secret,
    load_secret,
    load_user_settings,
    mask_key,
    mode_to_settings,
    save_secret,
    save_user_settings,
    secrets_path,
    settings_path,
    should_show_onboarding,
)


def test_dpapi_secret_storage_encrypts_on_disk_and_fails_closed_on_tamper(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWPILOT_USER_CONFIG_DIR", str(tmp_path / "user_cfg"))
    secret_val = "fp-live-super-secret-987654321"
    save_secret("TYPESAFE_API_KEY", secret_val)

    # File exists outside repo, is encrypted with Windows DPAPI, and NEVER contains plaintext key.
    sf = secrets_path()
    assert sf.is_file()
    raw_disk = sf.read_text(encoding="utf-8")
    assert secret_val not in raw_disk
    assert "987654321" not in raw_disk
    parsed = json.loads(raw_disk)
    assert parsed["scheme"] == "windows-dpapi"

    # Real Windows DPAPI round-trip decrypts back to the exact secret.
    assert load_secret("TYPESAFE_API_KEY") == secret_val

    # Adversarial: tampered/corrupted DPAPI blob fails closed (returns "" instead of crashing).
    sf.write_text(json.dumps({"version": 1, "scheme": "windows-dpapi", "blob": "AAAA_CORRUPTED=="}), encoding="utf-8")
    assert load_secret("TYPESAFE_API_KEY") == ""

    # Delete cleanly removes the secret store when empty.
    save_secret("TYPESAFE_API_KEY", secret_val)
    delete_secret("TYPESAFE_API_KEY")
    assert load_secret("TYPESAFE_API_KEY") == ""
    assert not sf.exists()


def test_user_settings_refuses_secrets_in_plain_json_and_config_precedence(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "user_cfg"
    monkeypatch.setenv("FLOWPILOT_USER_CONFIG_DIR", str(cfg_dir))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.delenv("FLOWPILOT_PLANNER_PROVIDER", raising=False)
    monkeypatch.delenv("FLOWPILOT_VISION_ENABLED", raising=False)
    monkeypatch.delenv("FLOWPILOT_REQUIRE_APPROVAL", raising=False)
    monkeypatch.setenv("FLOWPILOT_ENV_FILE", str(tmp_path / "empty.env"))

    # Adversarial: refuse saving API keys or tokens in plain settings.json.
    with pytest.raises(ValueError, match="Refusing to store secrets"):
        save_user_settings({"TYPESAFE_API_KEY": "oops"})
    with pytest.raises(ValueError, match="Refusing to store secrets"):
        save_user_settings({"my_api_key": "oops"})
    with pytest.raises(ValueError, match="Unsupported secret name"):
        save_secret("RANDOM_SECRET", "x")

    # Save valid user preferences + DPAPI secret.
    save_user_settings({**mode_to_settings("jev_vision"), "require_approval": True, "onboarding_completed": True})
    save_secret("TYPESAFE_API_KEY", "dpapi-stored-key-1234")

    loaded = Config.load()
    assert loaded.api_key == "dpapi-stored-key-1234"
    assert loaded.planner_provider == "none"
    assert loaded.vision_enabled is True
    assert loaded.require_approval is True
    assert "dpapi-stored-key-1234" not in repr(loaded)

    # Explicit environment variables ALWAYS override saved preferences.
    monkeypatch.setenv("TYPESAFE_API_KEY", "env-override-key")
    monkeypatch.setenv("FLOWPILOT_PLANNER_PROVIDER", "codex")
    overridden = Config.load()
    assert overridden.api_key == "env-override-key"
    assert overridden.planner_provider == "codex"


def test_onboarding_visibility_and_mask_key_edges(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWPILOT_USER_CONFIG_DIR", str(tmp_path / "user_cfg"))
    monkeypatch.delenv("FLOWPILOT_SKIP_ONBOARDING", raising=False)

    assert mask_key("") == "Not set"
    assert mask_key("short") == "••••••••"
    assert mask_key("sk-1234567890abcd") == "••••••••abcd"

    # Fresh user with no key -> show wizard.
    assert should_show_onboarding(Config(api_key="")) is True
    # User who already configured key via .env -> skip wizard.
    assert should_show_onboarding(Config(api_key="existing-key")) is False
    # User who completed wizard without a key (local-only mode) -> do not nag again.
    save_user_settings({"onboarding_completed": True})
    assert should_show_onboarding(Config(api_key="")) is False
    # Corrupted settings.json fails closed without crashing.
    settings_path().write_text("{broken json", encoding="utf-8")
    assert load_user_settings() == {}


def test_mode_roundtrip_and_system_readiness_checks():
    for mode in ("jev_vision", "browser_only", "codex", "antigravity"):
        updates = mode_to_settings(mode)
        cfg = Config(
            planner_provider=updates["planner_provider"],
            browser_only=updates["browser_only"],
            vision_enabled=updates["vision_enabled"],
        )
        assert config_to_mode(cfg) == mode
    with pytest.raises(ValueError):
        mode_to_settings("unknown_mode")

    checks = run_system_readiness_checks(Config(api_key=""))
    assert len(checks) == 4
    assert all(isinstance(label, str) and isinstance(ok, bool) and isinstance(detail, str) for label, ok, detail in checks)


def test_tray_icon_rendering_and_no_tray_guard(tmp_path, monkeypatch):
    ico = render_tray_icon_file(tmp_path / "tray.ico")
    assert ico is not None and ico.is_file() and ico.stat().st_size > 100

    # FLOWPILOT_NO_TRAY=1 cleanly skips Win32 tray creation for headless/CI environments.
    monkeypatch.setenv("FLOWPILOT_NO_TRAY", "1")
    tray = FlowPilotTray(
        tmp_path,
        on_open=lambda: None,
        on_settings=lambda: None,
        on_wizard=lambda: None,
        on_quit=lambda: None,
    )
    assert tray.start() is False
    tray.close()


@pytest.mark.gui
def test_onboarding_wizard_and_settings_dialog_live_tk_flow(tmp_path, monkeypatch):
    import tkinter as tk

    from flowpilot.onboarding import OnboardingWizard, SettingsDialog

    monkeypatch.setenv("FLOWPILOT_USER_CONFIG_DIR", str(tmp_path / "gui_cfg"))
    root = tk.Tk()
    root.withdraw()
    try:
        completed = []
        tried = []
        wiz = OnboardingWizard(
            root,
            Config(api_key=""),
            on_complete=completed.append,
            on_try_command=tried.append,
        )
        root.update()
        # Step 1 -> select jev_vision -> Next
        wiz._select_mode("jev_vision")
        wiz._next()
        assert wiz.step == 1
        # Step 2 -> enter key -> Save & Continue
        wiz.key_var.set("live-wizard-key-9999")
        wiz._next()
        assert wiz.step == 2
        # Step 3 -> click starter command
        wiz._finish(run_command="Open Notepad")
        root.update()

        assert len(completed) == 1
        assert completed[0].api_key == "live-wizard-key-9999"
        assert completed[0].planner_provider == "none"
        assert completed[0].vision_enabled is True
        assert tried == ["Open Notepad"]
        assert load_secret("TYPESAFE_API_KEY") == "live-wizard-key-9999"
        assert load_user_settings().get("onboarding_completed") is True

        # SettingsDialog: Clear Saved Key + Save & Apply must actually clear in-memory config.api_key!
        saved_cfgs = []
        dlg = SettingsDialog(root, completed[0], on_save=saved_cfgs.append)
        root.update()
        dlg._clear_key()
        dlg._save()
        root.update()
        assert len(saved_cfgs) == 1
        assert saved_cfgs[0].api_key == ""
        assert load_secret("TYPESAFE_API_KEY") == ""
    finally:
        root.destroy()


def test_public_packaging_files_and_apache_license_exist():
    repo = Path(__file__).resolve().parents[1]
    assert (repo / "LICENSE").is_file()
    assert (repo / "Start FlowPilot.cmd").is_file()
    assert (repo / "packaging" / "flowpilot.spec").is_file()
    assert (repo / "packaging" / "FlowPilot.iss").is_file()
    assert (repo / ".github" / "workflows" / "release-installer.yml").is_file()
    cmd_text = (repo / "Start FlowPilot.cmd").read_text(encoding="utf-8")
    assert "winget" in cmd_text and "setup.ps1" in cmd_text
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert "Apache License 2.0" in readme and "DPAPI" in readme and "Start FlowPilot.cmd" in readme
    license_text = (repo / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text and "Version 2.0" in license_text
    assert os.path.getsize(repo / "LICENSE") > 10000
