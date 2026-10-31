"""Normal startup must never interpret a typing pause as permission to run."""

from flowpilot.config import Config


def test_default_configuration_requires_explicit_command_submission():
    assert not Config().auto_submit


def test_old_environment_setting_cannot_restore_premature_draft_submission(monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("FLOWPILOT_AUTO_SUBMIT", "true")
    assert not Config.load().auto_submit
