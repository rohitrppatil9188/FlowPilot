import pytest


def test_decision_and_vision_defaults_use_requested_jev_release():
    from flowpilot.config import Config

    config = Config()
    assert config.model == config.vision_model == "jev-1.14.0"


@pytest.mark.parametrize("configured", [None, "", "jev-latest", " jev-latest "])
def test_startup_migrates_legacy_model_alias_to_requested_release(monkeypatch, configured):
    import dotenv

    from flowpilot.config import Config

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    if configured is None:
        monkeypatch.delenv("JEV_MODEL", raising=False)
    else:
        monkeypatch.setenv("JEV_MODEL", configured)
    assert Config.load().model == "jev-1.14.0"


@pytest.mark.parametrize("configured", ["jev-1.13.0", "jev-preview"])
def test_startup_preserves_explicit_model_overrides(monkeypatch, configured):
    import dotenv

    from flowpilot.config import Config

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("JEV_MODEL", configured)
    assert Config.load().model == configured


def test_windows_utf8_bom_config_loads_without_printing_key(tmp_path, monkeypatch, caplog):
    import flowpilot.config as module

    root = tmp_path / "fixture"
    root.mkdir()
    (root / ".env").write_text("JEV_API_KEY=fixture-key-not-a-real-secret\n", encoding="utf-8-sig")
    monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setenv("FLOWPILOT_ENV_FILE", str(root / ".env"))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    try:
        assert module.Config.load().api_key == "fixture-key-not-a-real-secret"
        assert "could not parse" not in caplog.text
    finally:
        monkeypatch.delenv("JEV_API_KEY", raising=False)


def test_free_planner_config_is_opt_in_and_does_not_repurpose_jev_credentials(tmp_path, monkeypatch):
    import flowpilot.config as module

    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setenv("TOKENHARBOR_API_KEY", "private-planner-test-key")
    monkeypatch.setenv("JEV_API_KEY", "different-jev-test-key")
    monkeypatch.delenv("FLOWPILOT_PLANNER_ENABLED", raising=False)
    config = module.Config.load()
    assert getattr(config, "planner_key", "") == "private-planner-test-key"
    assert getattr(config, "planner_model", "").endswith(":free")
    assert not getattr(config, "planner_enabled", True)


def test_normal_startup_selects_codex_without_a_new_planner_api_key(tmp_path, monkeypatch):
    import dotenv

    import flowpilot.config as module

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    for name in ("FLOWPILOT_PLANNER_PROVIDER", "FLOWPILOT_PLANNER_ENABLED", "TOKENHARBOR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FLOWPILOT_SELECTOR", "jev")
    config = module.Config.load()
    assert getattr(config, "planner_provider", None) == "codex"
    assert getattr(config, "codex_model", None) == ""
    assert getattr(config, "codex_effort", None) == "low"
    assert not config.auto_submit and not config.planner_key


def test_legacy_api_planner_is_preserved_when_explicitly_enabled(tmp_path, monkeypatch):
    import dotenv

    from flowpilot.config import Config

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.delenv("FLOWPILOT_PLANNER_PROVIDER", raising=False)
    monkeypatch.setenv("FLOWPILOT_PLANNER_ENABLED", "true")
    assert getattr(Config.load(), "planner_provider", None) == "tokenharbor"


@pytest.mark.parametrize("configured,expected", [(None, 0.8), ("0.5", 0.5), ("0.1", 0.3), ("9", 3.0)])
def test_auto_submit_delay_is_configurable_and_clamped(monkeypatch, configured, expected):
    import dotenv

    from flowpilot.config import Config

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    if configured is None:
        monkeypatch.delenv("FLOWPILOT_AUTO_SUBMIT_DELAY", raising=False)
    else:
        monkeypatch.setenv("FLOWPILOT_AUTO_SUBMIT_DELAY", configured)
    assert Config.load().auto_submit_delay == expected


def test_invalid_planner_provider_is_rejected_before_initialization(monkeypatch):
    import dotenv

    from flowpilot.config import Config

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("FLOWPILOT_PLANNER_PROVIDER", "unknown-executable")
    with pytest.raises(ValueError, match="PLANNER_PROVIDER"):
        Config.load()
