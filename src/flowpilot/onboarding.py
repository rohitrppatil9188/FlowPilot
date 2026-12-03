"""3-Step First-Run Welcome Wizard and Settings dialog (zero .env editing required)."""

from __future__ import annotations

import shutil
import threading
import tkinter as tk
from dataclasses import replace

from .palette_chrome import palette_button
from .user_settings import (
    config_to_mode,
    delete_secret,
    load_secret,
    mask_key,
    mode_to_settings,
    save_secret,
    save_user_settings,
)

BG, CARD, FG, MUTED, ACCENT = "#17191f", "#22252d", "#f4f5f7", "#abb1bf", "#b5bdff"
EDGE, HOVER, OK_FG, ERR_FG = "#383c46", "#2c303a", "#a7d1bc", "#f0b9ad"

MODE_CHOICES = (
    (
        "jev_vision",
        "Jev + Vision Only (Recommended)",
        "Fastest startup, zero Planner LLM needed. Controls apps, folders, brightness, sound, settings & browser.",
    ),
    (
        "browser_only",
        "Browser Only",
        "Dedicated Chrome/Edge web automation with Jev. Great if you only want browser control.",
    ),
    (
        "codex",
        "Advanced · Codex Planner",
        "Adds OpenAI Codex CLI planning for open-ended multi-app tasks (requires your own Codex login).",
    ),
    (
        "antigravity",
        "Advanced · Antigravity Planner",
        "Adds Antigravity CLI planning for open-ended multi-app tasks (requires your own agy login).",
    ),
)

STARTER_COMMANDS = (
    ("Open Notepad", "Open Notepad"),
    ("Open YouTube", "Open YouTube"),
    ("Reduce brightness", "Reduce the brightness"),
)


def run_system_readiness_checks(config) -> list[tuple[str, bool, str]]:
    """Run fast local readiness checks (zero network calls, zero secrets)."""
    checks: list[tuple[str, bool, str]] = []
    # 1. Browser check (Chrome or Edge installed)
    chrome_paths = (
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    )
    edge_paths = (
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    )
    from pathlib import Path

    has_chrome = any(p and Path(p).is_file() for p in chrome_paths)
    has_edge = any(p and Path(p).is_file() for p in edge_paths)
    if has_chrome:
        checks.append(("Browser", True, "Google Chrome ready"))
    elif has_edge:
        checks.append(("Browser", True, "Microsoft Edge ready"))
    else:
        checks.append(("Browser", False, "Install Chrome or run setup to download Chromium"))

    # 2. OCR / Vision check (Windows built-in OCR or Tesseract)
    try:
        from .vision import Vision

        ocr_ok = Vision(getattr(config, "tesseract", "")).available
        checks.append(("Screen Vision (OCR)", ocr_ok, "Windows OCR / Tesseract ready" if ocr_ok else "Optional: install Windows OCR language or Tesseract"))
    except Exception:
        checks.append(("Screen Vision (OCR)", False, "Unavailable in this environment"))

    # 3. Audio endpoint check
    try:
        from pycaw.pycaw import AudioUtilities

        _ = AudioUtilities.GetSpeakers()
        checks.append(("Audio & Sound", True, "Windows Core Audio ready"))
    except Exception:
        checks.append(("Audio & Sound", False, "No audio device detected"))

    # 4. API key check
    has_key = bool(getattr(config, "api_key", "").strip())
    checks.append(("Jev API Key", has_key, "Connected & encrypted locally" if has_key else "Skipped — local Windows commands still work"))
    return checks


def test_jev_connection(config, api_key: str) -> tuple[bool, str]:
    """Perform a single harmless live Jev connectivity check and redact any secret on error."""
    cleaned = str(api_key or "").strip()
    if not cleaned:
        return False, "Paste your Jev / TypeSafe API key first."
    from .__main__ import diagnose

    probe_cfg = replace(config, api_key=cleaned, selector="jev")
    try:
        result = diagnose(probe_cfg, live=True)
        status = str(result.get("jev_live", ""))
        if "Authenticated Choice response validated" in status:
            model = result.get("jev_resolved_model") or probe_cfg.model
            return True, f"Connected! Verified with {model}."
        safe = status.replace(cleaned, "[redacted]") if cleaned else status
        return False, safe or "Connection check failed."
    except Exception as exc:
        safe = str(exc).replace(cleaned, "[redacted]") if cleaned else str(exc)
        return False, f"Connection failed: {safe}"


class OnboardingWizard:
    """3-step First-Run Welcome Wizard that never asks the user to edit .env."""

    def __init__(self, parent, config, *, on_complete, on_try_command=None, scale=None):
        self.parent = parent
        self.config = config
        self.on_complete = on_complete
        self.on_try_command = on_try_command
        self.px = scale or (lambda v: v)
        self.step = 0
        self.mode_var = tk.StringVar(value=config_to_mode(config))
        self.key_var = tk.StringVar(value="")
        self.show_key_var = tk.BooleanVar(value=False)
        self.approval_var = tk.BooleanVar(value=True)
        self.test_status = tk.StringVar(value="")
        self.test_ok = False
        self._closed = False

        self.window = tk.Toplevel(parent)
        self.window.title("Welcome to FlowPilot")
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self._finish)

        w, h = self.px(560), self.px(470)
        sw, sh = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        self.window.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        header = tk.Frame(self.window, bg=BG)
        header.pack(fill="x", padx=self.px(22), pady=(self.px(18), self.px(8)))
        tk.Label(header, text="Welcome to FlowPilot", bg=BG, fg=FG, font=("Segoe UI Semibold", 15)).pack(anchor="w")
        self.subtitle = tk.Label(header, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.subtitle.pack(anchor="w", pady=(self.px(2), 0))

        self.body = tk.Frame(self.window, bg=BG)
        self.body.pack(fill="both", expand=True, padx=self.px(22), pady=self.px(8))

        footer = tk.Frame(self.window, bg=BG)
        footer.pack(fill="x", padx=self.px(22), pady=(self.px(6), self.px(18)))
        self.back_btn = palette_button(footer, name="Back", command=self._prev, background=CARD, foreground=FG, hover=HOVER, scale=self.px)
        self.back_btn.pack(side="left")
        self.next_btn = palette_button(footer, name="Next →", command=self._next, background=ACCENT, foreground=BG, hover="#c8ceff", scale=self.px, primary=True)
        self.next_btn.pack(side="right")
        self.skip_btn = palette_button(footer, name="Skip for now", command=self._skip_key, background=BG, foreground=MUTED, hover=HOVER, scale=self.px)

        self._render_step()

    def _clear_body(self):
        for child in self.body.winfo_children():
            child.destroy()

    def _render_step(self):
        self._clear_body()
        self.skip_btn.pack_forget()
        if self.step == 0:
            self.subtitle.configure(text="Step 1 of 3 · Choose how you want FlowPilot to run")
            self.back_btn.configure(state="disabled")
            self.next_btn.configure(text="Next →")
            for mode_id, title, desc in MODE_CHOICES:
                selected = self.mode_var.get() == mode_id
                card = tk.Frame(
                    self.body,
                    bg=CARD,
                    highlightthickness=2 if selected else 1,
                    highlightbackground=ACCENT if selected else EDGE,
                    cursor="hand2",
                )
                card.pack(fill="x", pady=self.px(5))
                inner = tk.Frame(card, bg=CARD)
                inner.pack(fill="x", padx=self.px(12), pady=self.px(9))
                lbl = tk.Label(inner, text=title, bg=CARD, fg=ACCENT if selected else FG, font=("Segoe UI Semibold", 10), anchor="w")
                lbl.pack(fill="x")
                sub = tk.Label(inner, text=desc, bg=CARD, fg=MUTED, font=("Segoe UI", 9), anchor="w", wraplength=self.px(480), justify="left")
                sub.pack(fill="x", pady=(self.px(2), 0))
                for widget in (card, inner, lbl, sub):
                    widget.bind("<Button-1>", lambda _e, m=mode_id: self._select_mode(m))
        elif self.step == 1:
            self.subtitle.configure(text="Step 2 of 3 · Connect your Jev / TypeSafe API key (stays 100% local)")
            self.back_btn.configure(state="normal")
            self.next_btn.configure(text="Save & Continue →")
            self.skip_btn.pack(side="right", padx=(0, self.px(8)))

            existing = load_secret("TYPESAFE_API_KEY") or getattr(self.config, "api_key", "")
            box = tk.Frame(self.body, bg=CARD, highlightthickness=1, highlightbackground=EDGE)
            box.pack(fill="x", pady=self.px(6))
            inner = tk.Frame(box, bg=CARD)
            inner.pack(fill="x", padx=self.px(14), pady=self.px(12))

            tk.Label(inner, text="Jev / TypeSafe API Key", bg=CARD, fg=FG, font=("Segoe UI Semibold", 10)).pack(anchor="w")
            if existing:
                tk.Label(inner, text=f"Already configured ({mask_key(existing)}). Leave blank to keep it.", bg=CARD, fg=OK_FG, font=("Segoe UI", 9)).pack(anchor="w", pady=(self.px(2), self.px(4)))

            entry_row = tk.Frame(inner, bg=CARD)
            entry_row.pack(fill="x", pady=(self.px(4), self.px(6)))
            self.key_entry = tk.Entry(
                entry_row,
                textvariable=self.key_var,
                show="" if self.show_key_var.get() else "•",
                bg=BG,
                fg=FG,
                insertbackground=FG,
                relief="flat",
                font=("Segoe UI", 10),
            )
            self.key_entry.pack(side="left", fill="x", expand=True, ipady=self.px(6), padx=(0, self.px(8)))
            palette_button(entry_row, name="Show/Hide", command=self._toggle_show_key, background=BG, foreground=MUTED, hover=HOVER, scale=self.px).pack(side="right")

            action_row = tk.Frame(inner, bg=CARD)
            action_row.pack(fill="x", pady=(self.px(4), 0))
            palette_button(action_row, name="Test Connection", command=self._test_key, background=BG, foreground=ACCENT, hover=HOVER, scale=self.px).pack(side="left")
            self.status_lbl = tk.Label(action_row, textvariable=self.test_status, bg=CARD, fg=MUTED, font=("Segoe UI", 9), wraplength=self.px(330), justify="left")
            self.status_lbl.pack(side="left", padx=(self.px(10), 0))

            tk.Label(
                self.body,
                text="Privacy guarantee: Your key is encrypted locally using Windows DPAPI in %LOCALAPPDATA%\\FlowPilot and never stored inside the git repo or sent to any third-party server.",
                bg=BG,
                fg=MUTED,
                font=("Segoe UI", 8),
                wraplength=self.px(500),
                justify="left",
            ).pack(anchor="w", pady=(self.px(8), self.px(10)))

            tk.Checkbutton(
                self.body,
                text="Ask my approval before sensitive actions (copy/move/delete/send)",
                variable=self.approval_var,
                bg=BG,
                fg=FG,
                selectcolor=CARD,
                activebackground=BG,
                activeforeground=FG,
                font=("Segoe UI", 9),
            ).pack(anchor="w")
        else:
            self.subtitle.configure(text="Step 3 of 3 · System Check & Ready to Go!")
            self.back_btn.configure(state="normal")
            self.next_btn.configure(text="Launch FlowPilot")

            checks_card = tk.Frame(self.body, bg=CARD, highlightthickness=1, highlightbackground=EDGE)
            checks_card.pack(fill="x", pady=(self.px(4), self.px(10)))
            checks_inner = tk.Frame(checks_card, bg=CARD)
            checks_inner.pack(fill="x", padx=self.px(14), pady=self.px(10))
            tk.Label(checks_inner, text="Local System Check", bg=CARD, fg=FG, font=("Segoe UI Semibold", 10)).pack(anchor="w", pady=(0, self.px(6)))
            for label, ok, detail in run_system_readiness_checks(self._build_updated_config()):
                row = tk.Frame(checks_inner, bg=CARD)
                row.pack(fill="x", pady=self.px(2))
                tk.Label(row, text=("✓ " if ok else "• ") + label, bg=CARD, fg=OK_FG if ok else "#f3d49b", font=("Segoe UI Semibold", 9), width=20, anchor="w").pack(side="left")
                tk.Label(row, text=detail, bg=CARD, fg=MUTED, font=("Segoe UI", 9), anchor="w").pack(side="left")

            tk.Label(self.body, text="Try a 1-click starter command (or press Ctrl+Alt+Space anytime):", bg=BG, fg=FG, font=("Segoe UI Semibold", 9)).pack(anchor="w", pady=(self.px(4), self.px(6)))
            starters = tk.Frame(self.body, bg=BG)
            starters.pack(fill="x")
            for title, cmd in STARTER_COMMANDS:
                palette_button(
                    starters,
                    name=title,
                    command=lambda c=cmd: self._finish(run_command=c),
                    background=CARD,
                    foreground=ACCENT,
                    hover=HOVER,
                    scale=self.px,
                ).pack(side="left", padx=(0, self.px(8)))

    def _select_mode(self, mode_id: str):
        self.mode_var.set(mode_id)
        self._render_step()

    def _toggle_show_key(self):
        self.show_key_var.set(not self.show_key_var.get())
        if hasattr(self, "key_entry"):
            self.key_entry.configure(show="" if self.show_key_var.get() else "•")

    def _test_key(self):
        candidate = self.key_var.get().strip() or load_secret("TYPESAFE_API_KEY") or getattr(self.config, "api_key", "")
        self.test_status.set("Testing connection…")
        if hasattr(self, "status_lbl"):
            self.status_lbl.configure(fg=MUTED)

        def worker():
            ok, msg = test_jev_connection(self.config, candidate)
            if not self._closed:
                self.window.after(0, lambda: self._apply_test_result(ok, msg))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_test_result(self, ok: bool, msg: str):
        self.test_ok = ok
        self.test_status.set(msg)
        if hasattr(self, "status_lbl"):
            self.status_lbl.configure(fg=OK_FG if ok else ERR_FG)

    def _persist_current(self, *, mark_completed: bool):
        updates = mode_to_settings(self.mode_var.get())
        updates["require_approval"] = bool(self.approval_var.get())
        if mark_completed:
            updates["onboarding_completed"] = True
        save_user_settings(updates)
        typed_key = self.key_var.get().strip()
        if typed_key:
            save_secret("TYPESAFE_API_KEY", typed_key)

    def _build_updated_config(self):
        updates = mode_to_settings(self.mode_var.get())
        effective_key = self.key_var.get().strip() or load_secret("TYPESAFE_API_KEY") or getattr(self.config, "api_key", "")
        return replace(
            self.config,
            api_key=effective_key,
            planner_provider=updates["planner_provider"],
            planner_enabled=updates["planner_enabled"],
            browser_only=updates["browser_only"],
            vision_enabled=updates["vision_enabled"],
            require_approval=bool(self.approval_var.get()),
        )

    def _prev(self):
        if self.step > 0:
            self.step -= 1
            self._render_step()

    def _skip_key(self):
        self.key_var.set("")
        self.step = 2
        self._render_step()

    def _next(self):
        if self.step == 0:
            self.step = 1
            self._render_step()
        elif self.step == 1:
            self._persist_current(mark_completed=False)
            self.step = 2
            self._render_step()
        else:
            self._finish()

    def _finish(self, *, run_command: str | None = None):
        if self._closed:
            return
        self._closed = True
        try:
            self._persist_current(mark_completed=True)
        except Exception:
            pass
        new_cfg = self._build_updated_config()
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.on_complete(new_cfg)
        if run_command and self.on_try_command:
            self.on_try_command(run_command)


class SettingsDialog:
    """In-app Settings window to change mode, API key, vision, and approval without editing .env."""

    def __init__(self, parent, config, *, on_save, on_open_wizard=None, scale=None):
        self.parent = parent
        self.config = config
        self.on_save = on_save
        self.on_open_wizard = on_open_wizard
        self.px = scale or (lambda v: v)
        self._closed = False
        self._key_cleared = False

        self.mode_var = tk.StringVar(value=config_to_mode(config))
        self.key_var = tk.StringVar(value="")
        self.vision_var = tk.BooleanVar(value=bool(getattr(config, "vision_enabled", True)))
        self.approval_var = tk.BooleanVar(value=bool(getattr(config, "require_approval", False)))
        self.status_var = tk.StringVar(value="")

        self.window = tk.Toplevel(parent)
        self.window.title("FlowPilot · Settings")
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        w, h = self.px(520), self.px(440)
        sw, sh = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        self.window.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        body = tk.Frame(self.window, bg=BG)
        body.pack(fill="both", expand=True, padx=self.px(20), pady=self.px(16))

        tk.Label(body, text="FlowPilot Settings", bg=BG, fg=FG, font=("Segoe UI Semibold", 14)).pack(anchor="w")
        tk.Label(body, text="Saved privately on your laptop (%LOCALAPPDATA%\\FlowPilot). Zero .env editing needed.", bg=BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(self.px(2), self.px(12)))

        tk.Label(body, text="Operating Mode", bg=BG, fg=FG, font=("Segoe UI Semibold", 10)).pack(anchor="w")
        for mode_id, title, _ in MODE_CHOICES:
            tk.Radiobutton(
                body,
                text=title,
                variable=self.mode_var,
                value=mode_id,
                bg=BG,
                fg=FG,
                selectcolor=CARD,
                activebackground=BG,
                activeforeground=FG,
                font=("Segoe UI", 9),
            ).pack(anchor="w")

        key_frame = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=EDGE)
        key_frame.pack(fill="x", pady=(self.px(10), self.px(8)))
        kf = tk.Frame(key_frame, bg=CARD)
        kf.pack(fill="x", padx=self.px(12), pady=self.px(10))
        existing = load_secret("TYPESAFE_API_KEY") or getattr(config, "api_key", "")
        tk.Label(kf, text=f"Jev / TypeSafe API Key (current: {mask_key(existing)})", bg=CARD, fg=FG, font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Entry(kf, textvariable=self.key_var, show="•", bg=BG, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 10)).pack(fill="x", ipady=self.px(5), pady=(self.px(5), self.px(6)))
        kbtns = tk.Frame(kf, bg=CARD)
        kbtns.pack(fill="x")
        palette_button(kbtns, name="Test Key", command=self._test_key, background=BG, foreground=ACCENT, hover=HOVER, scale=self.px).pack(side="left", padx=(0, self.px(6)))
        palette_button(kbtns, name="Clear Saved Key", command=self._clear_key, background=BG, foreground=ERR_FG, hover=HOVER, scale=self.px).pack(side="left")
        self.status_lbl = tk.Label(kbtns, textvariable=self.status_var, bg=CARD, fg=MUTED, font=("Segoe UI", 8))
        self.status_lbl.pack(side="left", padx=(self.px(8), 0))

        tk.Checkbutton(body, text="Enable Screen Vision (Windows OCR / Tesseract)", variable=self.vision_var, bg=BG, fg=FG, selectcolor=CARD, activebackground=BG, activeforeground=FG, font=("Segoe UI", 9)).pack(anchor="w")
        tk.Checkbutton(body, text="Ask approval before sensitive actions", variable=self.approval_var, bg=BG, fg=FG, selectcolor=CARD, activebackground=BG, activeforeground=FG, font=("Segoe UI", 9)).pack(anchor="w")

        footer = tk.Frame(self.window, bg=BG)
        footer.pack(fill="x", padx=self.px(20), pady=(0, self.px(16)))
        if on_open_wizard:
            palette_button(footer, name="Setup Wizard…", command=self._launch_wizard, background=CARD, foreground=MUTED, hover=HOVER, scale=self.px).pack(side="left")
        palette_button(footer, name="Save & Apply", command=self._save, background=ACCENT, foreground=BG, hover="#c8ceff", scale=self.px, primary=True).pack(side="right")
        palette_button(footer, name="Cancel", command=self.close, background=BG, foreground=MUTED, hover=HOVER, scale=self.px).pack(side="right", padx=(0, self.px(8)))

    def _test_key(self):
        candidate = self.key_var.get().strip() or load_secret("TYPESAFE_API_KEY") or getattr(self.config, "api_key", "")
        self.status_var.set("Testing…")

        def worker():
            ok, msg = test_jev_connection(self.config, candidate)
            if not self._closed:
                self.window.after(0, lambda: (self.status_var.set(msg), self.status_lbl.configure(fg=OK_FG if ok else ERR_FG)))

        threading.Thread(target=worker, daemon=True).start()

    def _clear_key(self):
        delete_secret("TYPESAFE_API_KEY")
        self._key_cleared = True
        self.key_var.set("")
        self.status_var.set("Saved key cleared.")
        self.status_lbl.configure(fg=OK_FG)

    def _launch_wizard(self):
        self.close()
        if self.on_open_wizard:
            self.on_open_wizard()

    def _save(self):
        updates = mode_to_settings(self.mode_var.get())
        updates["vision_enabled"] = bool(self.vision_var.get())
        updates["require_approval"] = bool(self.approval_var.get())
        updates["onboarding_completed"] = True
        save_user_settings(updates)
        typed = self.key_var.get().strip()
        if typed:
            save_secret("TYPESAFE_API_KEY", typed)
        if typed:
            effective_key = typed
        elif self._key_cleared:
            effective_key = ""
        else:
            effective_key = load_secret("TYPESAFE_API_KEY") or getattr(self.config, "api_key", "")
        new_cfg = replace(
            self.config,
            api_key=effective_key,
            planner_provider=updates["planner_provider"],
            planner_enabled=updates["planner_enabled"],
            browser_only=updates["browser_only"],
            vision_enabled=updates["vision_enabled"],
            require_approval=updates["require_approval"],
        )
        self.close()
        self.on_save(new_cfg)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.window.destroy()
        except tk.TclError:
            pass
