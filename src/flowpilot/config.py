import os
from dataclasses import dataclass, field
from pathlib import Path

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
# A wheel must never write runtime data into site-packages or discover a venv's parent .env.
ROOT = (_SOURCE_ROOT if (_SOURCE_ROOT / "src" / "flowpilot" / "config.py").is_file() else
        Path(os.getenv("LOCALAPPDATA", str(Path.home() / ".local" / "share"))) / "FlowPilot")
DEFAULT_JEV_MODEL = "jev-1.14.0"


@dataclass(frozen=True)
class Config:
    api_key: str = field(default="", repr=False)
    model: str = DEFAULT_JEV_MODEL
    selector: str = "jev"
    confidence: float = 0.65
    project: str = ""
    file_roots: tuple[Path, ...] = ()
    runtime: Path = ROOT / "runtime"
    tesseract: str = ""
    auto_submit: bool = False
    auto_submit_delay: float = 0.8
    wispr_hotkey: str = "ctrl+win+space"
    dictate_on_summon: bool = True
    workflow_trace: bool = False
    planner_key: str = field(default="", repr=False)
    planner_model: str = "deepseek-v4.1-flash:free"
    planner_enabled: bool = False
    planner_provider: str = "none"
    codex_executable: str = ""
    codex_model: str = ""
    codex_effort: str = "low"
    codex_timeout: float = 60.0
    antigravity_executable: str = ""
    antigravity_model: str = "gemini-3.8-flash-high"
    antigravity_effort: str = "high"
    antigravity_timeout: float = 60.0
    browser_only: bool = False
    browser_channel: str = "chrome"
    browser_mode: str = "auto"
    browser_search_template: str = "https://www.google.com/search?q={query}"
    dictate_submit: bool = True
    uia_isolation: bool = True
    uia_timeout: float = 5.0
    vision_enabled: bool = False
    vision_model: str = DEFAULT_JEV_MODEL
    require_approval: bool = False

    @classmethod
    def load(cls):
        from dotenv import load_dotenv

        # Credentials are loaded by the app, never printed or included in diagnostics.
        explicit_env = os.getenv("FLOWPILOT_ENV_FILE")
        load_dotenv(Path(explicit_env).expanduser() if explicit_env else ROOT / ".env",
                    override=False, encoding="utf-8-sig")
        if not explicit_env and (ROOT / "src" / "flowpilot" / "config.py").is_file():
            # Compatibility with existing source installations; never used by a wheel.
            load_dotenv(ROOT.parent / ".env", override=False, encoding="utf-8-sig")
        # Load private per-user GUI settings & Windows DPAPI-encrypted secrets from
        # %LOCALAPPDATA%\FlowPilot when not overridden by env vars / explicit test env files.
        saved_settings = {}
        saved_api_key = ""
        saved_planner_key = ""
        use_user_store = bool(os.getenv("FLOWPILOT_USER_CONFIG_DIR")) or (
            not explicit_env and not os.getenv("PYTEST_CURRENT_TEST")
        )
        if use_user_store:
            from .user_settings import load_secret, load_user_settings

            saved_settings = load_user_settings()
            saved_api_key = load_secret("TYPESAFE_API_KEY")
            saved_planner_key = load_secret("TOKENHARBOR_API_KEY")
        home = Path.home()
        roots = [home / n for n in ["Documents", "Downloads", "Desktop", "Pictures"]]
        roots += [Path(p) for p in os.getenv("FLOWPILOT_FILE_ROOTS", "").split(";") if p]
        # Known Folder API deals with OneDrive and relocated user folders.
        roots += list(known_folders().values())
        selector = os.getenv("FLOWPILOT_SELECTOR", "jev")
        if selector not in ("jev", "deterministic"):
            raise ValueError("FLOWPILOT_SELECTOR must be jev or deterministic.")
        threshold = float(os.getenv("FLOWPILOT_CONFIDENCE", "0.65"))
        if not 0 <= threshold <= 1:
            raise ValueError("FLOWPILOT_CONFIDENCE must be between 0 and 1.")
        model = os.getenv("JEV_MODEL", "").strip()
        # Migrate the original template alias, which still resolves to Jev 1.13.
        # Preserve deliberately selected version IDs and other aliases.
        if model in ("", "jev-latest"):
            model = DEFAULT_JEV_MODEL
        legacy_planner = os.getenv(
            "FLOWPILOT_PLANNER_ENABLED",
            "true" if saved_settings.get("planner_enabled") is True else "false",
        ).lower() in ("true", "1", "yes")
        default_provider = (
            saved_settings.get("planner_provider")
            if isinstance(saved_settings.get("planner_provider"), str)
            and saved_settings.get("planner_provider") in ("codex", "antigravity", "tokenharbor", "none")
            else ("tokenharbor" if legacy_planner else "codex" if selector == "jev" else "none")
        )
        provider = os.getenv("FLOWPILOT_PLANNER_PROVIDER", default_provider).strip().lower()
        if provider not in ("codex", "antigravity", "tokenharbor", "none"):
            raise ValueError("FLOWPILOT_PLANNER_PROVIDER must be codex, antigravity, tokenharbor or none.")
        default_browser_only = "true" if saved_settings.get("browser_only") is True else "false"
        default_vision = "true" if saved_settings.get("vision_enabled") is True else "false"
        default_approval = "true" if saved_settings.get("require_approval") is True else "false"
        return cls(
            api_key=os.getenv("TYPESAFE_API_KEY") or os.getenv("JEV_API_KEY") or saved_api_key,
            model=model,
            selector=selector,
            confidence=threshold,
            project=os.getenv("FLOWPILOT_PROJECT", ""),
            runtime=Path(os.getenv("FLOWPILOT_RUNTIME", str(ROOT / "runtime"))).expanduser().resolve(),
            file_roots=tuple(dict.fromkeys(p.resolve() for p in roots)),
            tesseract=os.getenv("TESSERACT_CMD", ""),
            # A typing/dictation pause cannot establish that the command is complete.
            # Normal startup always waits for Enter/Run, including old installations
            # with FLOWPILOT_AUTO_SUBMIT=true left in their environment.
            auto_submit=False,
            auto_submit_delay=max(0.3, min(3.0, float(os.getenv("FLOWPILOT_AUTO_SUBMIT_DELAY", "0.8")))),
            wispr_hotkey=os.getenv("FLOWPILOT_WISPR_HOTKEY", "ctrl+win+space"),
            dictate_on_summon=os.getenv("FLOWPILOT_DICTATE_ON_SUMMON", "true").lower()
            in ("true", "1", "yes"),
            workflow_trace=os.getenv("FLOWPILOT_WORKFLOW_TRACE", "false").lower() in ("true", "1", "yes"),
            planner_key=os.getenv("TOKENHARBOR_API_KEY") or saved_planner_key,
            planner_model=os.getenv("FLOWPILOT_PLANNER_MODEL", "deepseek-v4.1-flash:free"),
            planner_enabled=legacy_planner,
            planner_provider=provider,
            codex_executable=os.getenv("FLOWPILOT_CODEX_EXECUTABLE", "").strip(),
            codex_model=os.getenv("FLOWPILOT_CODEX_MODEL", "").strip(),
            codex_effort=os.getenv("FLOWPILOT_CODEX_EFFORT", "low").strip(),
            codex_timeout=max(5.0, min(180.0, float(os.getenv("FLOWPILOT_CODEX_TIMEOUT", "60")))),
            antigravity_executable=os.getenv("FLOWPILOT_ANTIGRAVITY_EXECUTABLE", "").strip(),
            antigravity_model=os.getenv("FLOWPILOT_ANTIGRAVITY_MODEL", "gemini-3.8-flash-high").strip(),
            antigravity_effort=os.getenv("FLOWPILOT_ANTIGRAVITY_EFFORT", "high").strip(),
            antigravity_timeout=max(5.0, min(180.0, float(os.getenv("FLOWPILOT_ANTIGRAVITY_TIMEOUT", "60")))),
            browser_only=os.getenv("FLOWPILOT_BROWSER_ONLY", default_browser_only).lower() in ("true", "1", "yes"),
            browser_channel=os.getenv("FLOWPILOT_BROWSER_CHANNEL", "chrome").strip(),
            browser_mode=(value if (value := os.getenv("FLOWPILOT_BROWSER_MODE", "auto").strip().lower())
                          in ("auto", "native", "managed") else
                          (_ for _ in ()).throw(ValueError("FLOWPILOT_BROWSER_MODE must be auto, native or managed."))),
            browser_search_template=os.getenv("FLOWPILOT_BROWSER_SEARCH_TEMPLATE", "https://www.google.com/search?q={query}"),
            dictate_submit=os.getenv("FLOWPILOT_DICTATE_SUBMIT", "true").lower() in ("true", "1", "yes"),
            uia_isolation=os.getenv("FLOWPILOT_UIA_ISOLATION", "true").lower() in ("true", "1", "yes"),
            uia_timeout=max(.2, min(30.0, float(os.getenv("FLOWPILOT_UIA_TIMEOUT", "5")))),
            vision_enabled=os.getenv("FLOWPILOT_VISION_ENABLED", default_vision).lower() in ("true", "1", "yes"),
            vision_model=os.getenv("FLOWPILOT_VISION_MODEL", DEFAULT_JEV_MODEL),
            require_approval=os.getenv("FLOWPILOT_REQUIRE_APPROVAL", default_approval).lower() in ("true", "1", "yes"),
        )


def known_folders():
    home = Path.home()
    folders = {n.lower(): home / n for n in ["Documents", "Downloads", "Desktop", "Pictures", "Videos", "Music"]}
    if os.name == "nt":
        import ctypes
        import uuid

        ids = {
            "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
            "downloads": "374DE290-123F-4565-9164-39C4925E467B",
            "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
            "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
            "videos": "18989B1D-99B5-455B-841C-AB715270FDDD",
            "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
        }
        for name, value in ids.items():
            guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)
            out = ctypes.c_wchar_p()
            if (
                ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out))
                == 0
            ):
                folders[name] = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
    return folders
