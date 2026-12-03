"""Per-user local settings and Windows DPAPI-encrypted secret storage.

User preferences and API keys live strictly in the user's private local
application data folder (%LOCALAPPDATA%\\FlowPilot), never inside a cloned git
repository. On Windows, API keys are encrypted with native Windows DPAPI
(CryptProtectData) bound to the current Windows user account.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

ALLOWED_MODES = frozenset({"jev_vision", "browser_only", "codex", "antigravity"})
ALLOWED_SECRET_NAMES = frozenset({"TYPESAFE_API_KEY", "TOKENHARBOR_API_KEY"})
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def user_config_dir() -> Path:
    """Return the private per-user FlowPilot config directory (outside any repo)."""
    override = os.getenv("FLOWPILOT_USER_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.getenv("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base).expanduser().resolve() / "FlowPilot"


def settings_path() -> Path:
    return user_config_dir() / "settings.json"


def secrets_path() -> Path:
    return user_config_dir() / "secrets.dpapi"


def mask_key(value: str) -> str:
    """Return a display-safe masked preview of an API key (never exposes raw secret)."""
    cleaned = str(value or "").strip()
    if not cleaned:
        return "Not set"
    if len(cleaned) <= 8:
        return "••••••••"
    return "••••••••" + cleaned[-4:]


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi_protect(raw: bytes) -> bytes:
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows.")
    if not raw:
        return b""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
    blob_in = _DataBlob(len(raw), buf)
    blob_out = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "FlowPilot local credential",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(protected: bytes) -> bytes:
    if os.name != "nt":
        raise OSError("Windows DPAPI is only available on Windows.")
    if not protected:
        return b""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (ctypes.c_byte * len(protected)).from_buffer_copy(protected)
    blob_in = _DataBlob(len(protected), buf)
    blob_out = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def load_user_settings() -> dict:
    """Read non-secret user preferences from %LOCALAPPDATA%\\FlowPilot\\settings.json."""
    path = settings_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def save_user_settings(updates: dict) -> dict:
    """Merge and atomically persist non-secret user preferences."""
    current = load_user_settings()
    for key, value in updates.items():
        if key in ALLOWED_SECRET_NAMES or "key" in key.casefold() or "token" in key.casefold():
            raise ValueError("Refusing to store secrets in plain settings.json; use save_secret().")
        current[key] = value
    encoded = json.dumps(current, indent=2, sort_keys=True).encode("utf-8")
    _atomic_write_bytes(settings_path(), encoded)
    return current


def _load_secret_store() -> dict[str, str]:
    path = secrets_path()
    if not path.is_file():
        return {}
    try:
        raw_envelope = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw_envelope, dict):
            return {}
        if raw_envelope.get("scheme") == "windows-dpapi" and os.name == "nt":
            cipher = base64.b64decode(raw_envelope["blob"])
            plaintext = _dpapi_unprotect(cipher)
            data = json.loads(plaintext.decode("utf-8"))
            return {k: str(v) for k, v in data.items() if k in ALLOWED_SECRET_NAMES and isinstance(v, str)}
    except Exception:
        return {}
    return {}


def _save_secret_store(store: dict[str, str]) -> None:
    clean = {k: v.strip() for k, v in store.items() if k in ALLOWED_SECRET_NAMES and isinstance(v, str) and v.strip()}
    path = secrets_path()
    if not clean:
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass
        return
    plaintext = json.dumps(clean, ensure_ascii=False).encode("utf-8")
    if os.name == "nt":
        cipher = _dpapi_protect(plaintext)
        envelope = {
            "version": 1,
            "scheme": "windows-dpapi",
            "blob": base64.b64encode(cipher).decode("ascii"),
        }
        _atomic_write_bytes(path, json.dumps(envelope, indent=2).encode("utf-8"))
    else:
        raise OSError("Refusing to save unencrypted secrets on non-Windows platform.")


def load_secret(name: str) -> str:
    if name not in ALLOWED_SECRET_NAMES:
        raise ValueError(f"Unsupported secret name: {name!r}")
    return _load_secret_store().get(name, "")


def save_secret(name: str, value: str) -> None:
    if name not in ALLOWED_SECRET_NAMES:
        raise ValueError(f"Unsupported secret name: {name!r}")
    store = _load_secret_store()
    cleaned = str(value or "").strip()
    if cleaned:
        store[name] = cleaned
    else:
        store.pop(name, None)
    _save_secret_store(store)


def delete_secret(name: str) -> None:
    save_secret(name, "")


def mode_to_settings(mode: str) -> dict:
    """Translate a friendly UI mode name into FlowPilot config fields."""
    if mode not in ALLOWED_MODES:
        raise ValueError(f"Unsupported mode: {mode!r}")
    if mode == "jev_vision":
        return {
            "mode": "jev_vision",
            "planner_provider": "none",
            "planner_enabled": False,
            "browser_only": False,
            "vision_enabled": True,
        }
    if mode == "browser_only":
        return {
            "mode": "browser_only",
            "planner_provider": "none",
            "planner_enabled": False,
            "browser_only": True,
            "vision_enabled": True,
        }
    return {
        "mode": mode,
        "planner_provider": mode,
        "planner_enabled": False,
        "browser_only": False,
        "vision_enabled": True,
    }


def config_to_mode(config) -> str:
    if getattr(config, "browser_only", False):
        return "browser_only"
    provider = getattr(config, "planner_provider", "none")
    if provider in ("codex", "antigravity"):
        return provider
    return "jev_vision"


def should_show_onboarding(config) -> bool:
    """Show the 3-step Welcome Wizard on first launch when no API key is configured yet."""
    if os.getenv("FLOWPILOT_SKIP_ONBOARDING", "").lower() in ("true", "1", "yes"):
        return False
    saved = load_user_settings()
    if saved.get("onboarding_completed") is True:
        return False
    return not bool(getattr(config, "api_key", "").strip())
