import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque

from .commands import direct_prefix, prepare_command, resolve_command
from .config import Config
from .engine import Engine, GoalRunner
from .execution_control import ExecutionControl
from .hotkeys import Hotkeys
from .jev import DeterministicSelector, JevSelector
from .models import AutomationError, Cancelled, Plan
from .native_input import NativeInput
from .palette_chrome import RoundedPanel, palette_button, round_window
from .policy import review_text
from .visual_runtime import VisionPermissions
from .wispr import DictationGate

BG, CARD, FG, MUTED, ACCENT = "#17191f", "#22252d", "#f4f5f7", "#abb1bf", "#b5bdff"
EDGE, HOVER = "#383c46", "#2c303a"
HELP = """Focus the target app → Ctrl+Alt+Space → describe the complete task with Wispr Flow.
Enter or Run submits immediately. Drafts stay open while you type, dictate or pause.
FlowPilot discovers installed applications and current controls; it has no predefined app workflows.
Codex or Antigravity planning uses its own CLI login and proposes grounded choices to this worker.
Jev selects alternatives; FlowPilot executes and verifies. Exact operations can run locally.
Browser tasks use Jev directly in a dedicated Chrome profile. No desktop planner is needed.
Say "open Chrome and go to example.com", or start with "browser:" for page controls.
Mic/summon can submit a completed Wispr-owned paste; typing pauses never submit.
Vision is off by default. Vision… permits local capture or Jev image export for one window for 15 minutes.
Your submitted command and relevant UI labels go to the configured planner; Jev uses local text references.
Reviews describe the selected target and effect; they do not ask you to define control labels.
Action approval prompts are off by default; cancellation and target validation remain active.
Escape hides the idle bar. Ctrl+Alt+Escape cancels at a safe action boundary.
Details → Quit exits FlowPilot. Mic uses the configured Wispr Desktop shortcut.
Unsaved work is never force-closed. Uncertain effects stop the task instead of claiming success.
"""


class Palette:
    def __init__(self, root, config: Config, start_worker=True, register_hotkeys=True, planner_bridge=False):
        self.root, self.config = root, config
        self.events, self.jobs = queue.Queue(), queue.Queue()
        self.cancel = ExecutionControl()
        self.vision_permissions = VisionPermissions()
        self.queued = deque()
        self.task_failed = False
        self.capture_waiting = self.capture_dictate = False
        self.busy = self.closed = False
        self.unavailable = False
        self.pending = None
        self.confirm_window = None
        self.confirmation_input = None
        self.approval_text = ""
        self.approval_changed_at = None
        self.target = self.foreground()
        self.auto_submit = bool(getattr(config, "auto_submit", False) and start_worker)
        self.register_hotkeys = register_hotkeys
        self.summon_dictation_after = None
        self.input_text = ""
        self.input_changed_at = None
        self.last_auto_attempt = ""
        self.wispr = None
        self.dictation_gate = DictationGate()
        self.hotkeys = Hotkeys(self.events.put)
        self.root.title("FlowPilot · Voice desktop control")
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.ui_scale = max(1.0, self.root.winfo_fpixels("1i") / 96)
        self.build()
        self.position()
        from .activation import Activation

        self.activation = Activation(
            self.root, lambda: None if self.closed else self.consume({"status": "summon", "dictate": False})
        )
        self.root.bind("<Return>", lambda event: self.submit())
        self.root.bind("<Escape>", lambda event: (self.escape(), "break")[1])
        self.root.bind("<Control-Return>", lambda event: self.submit())
        self.worker = None
        self.planner_server = None
        self.tray = None
        self.onboarding_window = None
        self.settings_dialog = None
        if start_worker:
            self.worker = threading.Thread(target=self.work, daemon=True, name="FlowPilot-Automation")
            self.worker.start()
            if planner_bridge:
                from .planner_bridge import PlannerServer

                self.planner_server = PlannerServer(config.runtime,
                    lambda job: self.events.put({"status": "planner_request", "job": job}))
        if register_hotkeys:
            self.hotkeys.start()
        if start_worker and register_hotkeys:
            from .tray import FlowPilotTray
            from .user_settings import should_show_onboarding

            self.tray = FlowPilotTray(
                config.runtime,
                on_open=lambda: self.root.after(0, lambda: self.consume({"status": "summon", "dictate": False})),
                on_settings=lambda: self.root.after(0, self.open_settings),
                on_wizard=lambda: self.root.after(0, self.open_wizard),
                on_quit=lambda: self.root.after(0, self.close),
            )
            self.tray.start()
            if should_show_onboarding(config):
                self.root.after(150, self.open_wizard)
            else:
                self.root.deiconify()
                self.root.lift()
        self.root.after(50, self.poll)
        self.entry.focus_set()

    @staticmethod
    def foreground():
        try:
            import win32gui

            return win32gui.GetForegroundWindow()
        except ImportError:
            return 0

    @staticmethod
    def external_foreground():
        hwnd = Palette.foreground()
        if hwnd:
            try:
                import win32process

                from .native import process_name

                if (
                    win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid()
                    and "wispr" not in process_name(hwnd).casefold()
                ):
                    return hwnd
            except Exception:
                # A destroyed/unknown window must not replace a known target.
                pass
        return 0

    def work_area(self):
        try:
            import win32api

            monitor = win32api.MonitorFromWindow(self.target or self.foreground(), 2)
            return win32api.GetMonitorInfo(monitor)["Work"]
        except Exception:
            return (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())

    def position(self):
        left, top, right, bottom = self.work_area()
        width = max(1, min(self.px(720), right - left - self.px(24)))
        height = min(self.px(100), max(1, bottom - top))
        x, y = left + (right - left - width) // 2, top + min(self.px(14), max(0, bottom - top - height))
        # '+-100' specifies an absolute negative position on a monitor left of the primary.
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def px(self, value):
        return max(1, round(value * self.ui_scale))

    @staticmethod
    def accessible_name(widget, name):
        # Tk paints its own widgets; publish their labels to Windows accessibility.
        import win32gui

        win32gui.SetWindowText(widget.winfo_id(), name)
        return widget

    def build(self):
        shell = RoundedPanel(self.root, color=BG, edge=EDGE, radius=self.px(16), inset=self.px(8),
                             width=self.px(720), height=self.px(100))
        shell.pack(fill="both", expand=True)
        round_window(self.root, self.px(16), toplevel=True)
        main = tk.Frame(shell.content, bg=BG)
        main.pack(fill="both", expand=True, padx=self.px(5), pady=self.px(3))
        row = tk.Frame(main, bg=BG)
        row.pack(fill="x")
        row.columnconfigure(1, weight=1)
        mark = tk.Canvas(row, bg=BG, width=self.px(28), height=self.px(40), bd=0, highlightthickness=0)
        mark.grid(row=0, column=0, padx=(0, self.px(10)))
        for x, height in ((6, 10), (12, 22), (18, 15)):
            mark.create_line(self.px(x), self.px(20 - height / 2), self.px(x), self.px(20 + height / 2),
                             fill=ACCENT, width=self.px(3), capstyle="round")
        self.input_surface = RoundedPanel(row, color=CARD, edge=EDGE, radius=self.px(10),
                                          inset=self.px(5), height=self.px(44), width=1)
        self.input_surface.grid(row=0, column=1, sticky="ew", padx=(0, self.px(8)))
        self.entry = NativeInput(self.input_surface.content, bg=CARD, fg=FG,
                                 on_change=self.input_changed, on_paste=self.dictation_delivered)
        self.entry.pack(fill="both", expand=True, padx=self.px(2))
        self.entry.bind("<Return>", lambda event: (self.submit(), "break")[1])
        self.entry.bind("<Shift-Return>", lambda event: "break")
        self.entry.bind("<Control-Return>", lambda event: self.submit())
        self.entry.bind("<Escape>", lambda event: self.escape())
        self.bar_buttons = {}
        for column, (name, callback) in enumerate((("Mic", self.toggle_dictation), ("Run ↵", self.submit),
                                                  ("×", self.hide)), start=2):
            primary = name == "Run ↵"
            button = palette_button(row, name=name, command=callback,
                                    background=ACCENT if primary else BG, foreground=BG if primary else FG,
                                    hover="#c8ceff" if primary else HOVER, scale=self.px, primary=primary)
            button.grid(row=0, column=column, padx=(0, self.px(6)), ipady=self.px(3) if not primary else 0)
            self.accessible_name(button, name)
            self.bar_buttons[name] = button
            if name == "Run ↵":
                self.run_button = button
            elif name == "Mic":
                self.mic_button = button
        footer = tk.Frame(main, bg=BG)
        footer.pack(fill="x", pady=(self.px(6), 0))
        footer.columnconfigure(1, weight=1)
        dot = self.status_dot = tk.Canvas(footer, width=self.px(12), height=self.px(16),
                                         bg=BG, bd=0, highlightthickness=0)
        dot.grid(row=0, column=0, padx=(0, self.px(5)))
        dot.create_oval(self.px(2), self.px(6), self.px(6), self.px(10), fill=ACCENT, outline="", tags="indicator")
        self.status = tk.StringVar(value="Ready · type or dictate a command")
        self.status_display = tk.StringVar()
        self.status_font = tkfont.Font(root=self.root, family="Segoe UI", size=9)
        self.status_label = tk.Label(
            footer,
            textvariable=self.status_display,
            fg=MUTED,
            bg=BG,
            font=self.status_font,
            anchor="w",
        )
        self.status_label.grid(row=0, column=1, sticky="ew")
        self.status.trace_add("write", lambda *args: self.refresh_status())
        self.status_label.bind("<Configure>", lambda event: self.refresh_status())
        self.refresh_status()
        for column, (name, callback) in enumerate((("Cancel", self.cancel_command), ("Details", self.details),
                                                  ("Settings", self.open_settings), ("Vision…", self.vision_scope)), start=2):
            button = palette_button(footer, name=name, command=callback, background=BG, foreground=MUTED,
                                    hover=HOVER, scale=self.px)
            button.grid(row=0, column=column, padx=(self.px(3), 0))
            self.accessible_name(button, name)
            self.bar_buttons[name] = button
        self.hint = tk.Label(
            footer,
            text="Wispr · " + ("Auto-run on" if self.auto_submit else "Enter to run"),
            fg=MUTED,
            bg=BG,
            font=("Segoe UI", 9),
        )
        self.hint.grid(row=0, column=6, padx=(self.px(12), 0))

        def fit_footer(event):
            if event.widget is self.root:
                if event.width < self.px(650):
                    self.hint.grid_remove()
                else:
                    self.hint.grid()

        self.root.bind("<Configure>", fit_footer, add="+")
        self.build_details()

    def refresh_status(self):
        text = self.status.get()
        self.accessible_name(self.status_label, text)
        color = MUTED
        if text.startswith(("Stopped with an error", "Result could not be verified", "Needs correction",
                            "Shortcut unavailable")):
            color = "#f0b9ad"
        elif text.startswith(("Complete", "Verified")):
            color = "#a7d1bc"
        self.status_label.configure(fg=color)
        self.status_dot.itemconfigure("indicator", fill=ACCENT if color == MUTED else color)
        available = max(0, self.status_label.winfo_width() - 4)
        if self.status_font.measure(text) > available:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if self.status_font.measure(text[:middle] + "…") <= available:
                    low = middle
                else:
                    high = middle - 1
            text = text[:low].rstrip() + "…" if self.status_font.measure("…") <= available else ""
        self.status_display.set(text)

    def build_details(self):
        window = self.details_window = tk.Toplevel(self.root)
        window.withdraw()
        window.title("FlowPilot · History & help")
        window.configure(bg=BG)
        window.geometry("720x600")
        window.minsize(460, 360)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        window.bind("<Escape>", lambda event: window.withdraw())
        top = tk.Frame(window, bg=BG, padx=16, pady=12)
        top.pack(fill="x")
        tk.Label(top, text="FlowPilot", fg=FG, bg=BG, font=("Segoe UI Semibold", 16)).pack(side="left")
        mode = (
            "JEV CONFIGURED"
            if self.config.selector == "jev" and self.config.api_key
            else ("KEY REQUIRED" if self.config.selector == "jev" else "DETERMINISTIC")
        )
        # 'Configured' does not imply connectivity. Actual authentication is a diagnostic/first request.
        tk.Label(top, text=mode, bg=CARD, fg=ACCENT, font=("Segoe UI", 8), padx=9, pady=6).pack(side="right")
        tabs = tk.Frame(window, bg=BG, padx=16)
        tabs.pack(fill="x")
        tk.Button(
            tabs,
            text="History",
            command=lambda: self.details_tab(False),
            bg=CARD,
            fg=FG,
            relief="flat",
            padx=14,
            pady=7,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            tabs,
            text="Commands & shortcuts",
            command=lambda: self.details_tab(True),
            bg=CARD,
            fg=FG,
            relief="flat",
            padx=14,
            pady=7,
        ).pack(side="left")
        footer = tk.Frame(window, bg=BG, padx=16, pady=12)
        footer.pack(side="bottom", fill="x")
        tk.Label(
            footer,
            text="Ctrl+Alt+Space · summon    Ctrl+Alt+Esc · cancel",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left")
        tk.Button(
            footer, text="Quit FlowPilot", command=self.close, bg=CARD, fg=FG, relief="flat", padx=14, pady=7
        ).pack(side="right")
        body = tk.Frame(window, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(12, 0))
        self.history_frame = tk.Frame(body, bg=CARD)
        self.commands_frame = tk.Frame(body, bg=CARD)
        self.log = tk.Text(
            self.history_frame,
            bg=CARD,
            fg=MUTED,
            relief="flat",
            wrap="word",
            padx=12,
            pady=10,
            font=("Segoe UI", 10),
            state="disabled",
        )
        scroll = tk.Scrollbar(self.history_frame, command=self.log.yview)
        scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(fill="both", expand=True)
        text = tk.Text(
            self.commands_frame,
            bg=CARD,
            fg=FG,
            relief="flat",
            font=("Segoe UI", 10),
            padx=12,
            pady=10,
            wrap="word",
        )
        scroll = tk.Scrollbar(self.commands_frame, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(fill="both", expand=True)
        text.insert("1.0", HELP)
        text.configure(state="disabled")
        self.details_tab(False)

    def details_tab(self, show_help):
        self.history_frame.pack_forget()
        self.commands_frame.pack_forget()
        (self.commands_frame if show_help else self.history_frame).pack(fill="both", expand=True)

    def details(self):
        if self.closed:
            return
        self.details_window.deiconify()
        self.details_window.update_idletasks()
        import win32gui

        win32gui.ShowWindow(win32gui.GetAncestor(self.details_window.winfo_id(), 2), 9)
        self.details_window.lift()

    def vision_scope(self):
        from tkinter import messagebox

        from .capture import WindowTarget

        if self.busy:
            self.status.set("Cancel or finish the current task before changing visual permissions")
            return
        if not self.target:
            self.status.set("Focus the intended application before granting a visual scope")
            return
        try:
            target = WindowTarget.bind(self.target)
        except AutomationError as error:
            self.status.set(str(error))
            return
        choice = messagebox.askyesnocancel("FlowPilot · Visual permission",
            f"Window: {target.title}\nPID: {target.pid}\n\n"
            "Yes: allow this window's pixels, visible text and target description to be sent to "
            "TypeSafe Jev for visual grounding for 15 minutes.\n\n"
            "No: allow local window capture only, without image export.\n\n"
            "Cancel: revoke all current visual permissions.\n\n"
            "Each proposed click still receives its own action review.", parent=self.root)
        if choice is None:
            self.vision_permissions.revoke_all()
            self.status.set("Visual permissions revoked")
        else:
            self.vision_permissions.grant(target, allow_export=choice)
            self.status.set("Visual scope for this window · " + ("Jev image export allowed" if choice else "local capture only"))

    def input_changed(self, event=None):
        text = self.entry.get().strip()
        if text != self.input_text:
            self.input_text = text
            self.input_changed_at = time.monotonic() if text else None
            self.last_auto_attempt = ""

    @staticmethod
    def dictation_modifiers_held():
        if os.name != "nt":
            return False
        import ctypes

        # Inspect modifiers only. FlowPilot registers just its two global shortcuts.
        user = ctypes.WinDLL("user32", use_last_error=True)
        return any(user.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))

    def auto_submit_ready(self):
        self.input_changed()
        if (
            not self.auto_submit
            or self.busy and not self.cancel.capture_ready.is_set()
            or self.pending
            or self.closed
            or self.unavailable
            or self.input_changed_at is None
            or self.root.state() != "normal"
            or self.input_text == self.last_auto_attempt
        ):
            return
        if self.dictation_modifiers_held():
            self.input_changed_at = time.monotonic()
            return
        # Sentence-final punctuation shortens the wait: dictation that ended a
        # sentence is far less likely to grow. Plain text keeps the full window.
        text = self.input_text
        window = self.config_auto_submit_delay()
        if text and text[-1] in ".!?":
            window = max(0.3, window * 0.6)
        if time.monotonic() - self.input_changed_at >= window:
            self.last_auto_attempt = self.input_text
            self.submit()

    def config_auto_submit_delay(self):
        delay = getattr(self.config, "auto_submit_delay", 0.8)
        try:
            return 0.8 if not isinstance(delay, (int, float)) else min(3.0, max(0.3, float(delay)))
        except (TypeError, ValueError):
            return 0.8

    def toggle_dictation(self):
        if self.closed:
            return
        if self.busy and not self.pending:
            if not self.cancel.capture_ready.is_set():
                self.request_capture(dictate=True)
                return
        field = self.confirmation_input if self.pending else self.entry
        field.focus_force()
        try:
            from .wispr import WisprBridge

            if self.wispr is None:
                self.wispr = WisprBridge()
            if not self.pending and getattr(self.config, "dictate_submit", True):
                sources = getattr(self.wispr, "sources", lambda: {})()
                self.dictation_gate.arm(field.hwnd, sources, field.get())
            message = self.wispr.toggle(getattr(self.config, "wispr_hotkey", "ctrl+win+space"))
        except Exception as exc:
            self.dictation_gate.disarm()
            message = f"Wispr shortcut failed: {type(exc).__name__}: {exc}"
        # Sending a shortcut does not prove Wispr is recording or connected.
        self.status.set(message)
        self.append(message)

    def dictation_delivered(self, event):
        eligible = (getattr(self.config, "dictate_submit", True) and not self.closed and not self.pending
                    and not self.unavailable and self.root.state() == "normal"
                    and (not self.busy or self.cancel.capture_ready.is_set()))
        try:
            sources = getattr(self.wispr, "sources", lambda: {})()
        except Exception:
            sources = {}
        if self.dictation_gate.accept(**event, current=self.entry.get(), focused=self.entry.has_focus(),
                                      eligible=eligible, sources=sources):
            self.submit()

    def dictate_when_summoned(self):
        self.summon_dictation_after = None
        if not self.closed and (not self.busy or self.pending or self.cancel.capture_ready.is_set()) and self.root.state() == "normal":
            if self.dictation_modifiers_held():
                self.summon_dictation_after = self.root.after(100, self.dictate_when_summoned)
                return
            self.toggle_dictation()

    def cancel_summon_dictation(self):
        if self.summon_dictation_after is not None:
            self.root.after_cancel(self.summon_dictation_after)
            self.summon_dictation_after = None

    def hide(self):
        self.dictation_gate.disarm()
        self.cancel_summon_dictation()
        self.root.attributes("-topmost", False)
        self.details_window.withdraw()
        self.root.withdraw()
        self.capture_waiting = self.capture_dictate = False
        self.cancel.release_capture()

    def show_result(self):
        self.position()
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()

    def escape(self):
        if self.cancel.capture_requested.is_set() and not self.pending:
            self.hide()
        elif self.busy or self.pending:
            self.cancel_command()
        else:
            self.hide()

    def append(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        # Keep a bounded in-memory history; no commands are persisted to disk.
        if int(self.log.index("end-1c").split(".")[0]) > 200:
            self.log.delete("1.0", "50.0")
        self.log.configure(state="disabled")

    def submit(self):
        self.dictation_gate.disarm()
        if self.unavailable or self.closed or self.pending:
            return
        if self.busy and not self.cancel.capture_ready.is_set():
            self.status.set("Waiting for the current action before accepting the next command")
            return
        text = self.entry.get().strip()
        try:
            plan = prepare_command(text)
        except (ValueError, AutomationError) as exc:
            self.status.set("Needs correction · " + str(exc).replace("\n", " ")[:140])
            self.append(str(exc))
            return
        if self.busy or self.queued:
            if len(self.queued) >= 5:
                self.status.set("Queue is full · up to five commands can wait")
                return
            self.queued.append(plan)
            self.append("Queued › " + text)
            self.status.set(f"Queued · {len(self.queued)} command(s) waiting")
            self.entry.set_text("")
            self.input_changed()
            self.hide()
            return
        self.start_plan(plan)

    def start_plan(self, plan):
        self.busy = True
        self.task_failed = False
        self.cancel.clear()
        self.run_button.configure(state="disabled")
        self.status.set(
            f"Running {len(plan.steps)} step(s)" if isinstance(plan, Plan) else "Working on your desktop goal"
        )
        self.append("› " + plan.command)
        self.entry.set_text("")
        self.input_changed()
        self.entry.configure(state="disabled")
        # Yield focus and the screen before a worker can send native input.
        self.hide()
        self.jobs.put((plan, self.target))

    def request_capture(self, dictate=False):
        self.capture_waiting = True
        self.capture_dictate = self.capture_dictate or dictate
        self.cancel.request_capture()
        # The active action still owns focus until it acknowledges the pause.
        # Do not use hide(): it releases the capture request.
        self.root.attributes("-topmost", False)
        self.details_window.withdraw()
        self.root.withdraw()
        self.run_button.configure(state="disabled")
        self.entry.configure(state="disabled")
        self.status.set("Finishing current action · preparing to queue your next command")

    def show_capture(self):
        self.capture_waiting = False
        self.position()
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.entry.configure(state="normal")
        self.run_button.configure(state="normal", text="Queue ↵" if self.busy or self.queued else "Run ↵")
        self.entry.focus_force()
        self.status.set(f"Dictate the next command · {len(self.queued)} queued")
        if self.capture_dictate:
            self.capture_dictate = False
            self.cancel_summon_dictation()
            self.summon_dictation_after = self.root.after(150, self.dictate_when_summoned)

    def start_next(self):
        if not self.busy and self.queued and not self.task_failed and not self.cancel.capture_requested.is_set():
            self.start_plan(self.queued.popleft())

    def confirm(self, action, reason):
        done = threading.Event()
        request = {"action": action, "reason": reason, "done": done, "approved": False}
        self.events.put({"status": "confirm_request", "request": request})
        while not done.wait(0.05):
            if self.cancel.is_set() or self.closed:
                return False
        return request["approved"] and not self.cancel.is_set()

    def work(self):
        import pythoncom

        pythoncom.CoInitialize()
        backend = selector = planner = transport = vision = visual = codex = None
        try:
            from .backend import WindowsBackend
            from .diagnostics import Diagnostics, WorkflowTrace

            diagnostics = Diagnostics(self.config.runtime / "diagnostics.json")
            trace = WorkflowTrace(self.config.runtime / "workflow-trace.jsonl") if self.config.workflow_trace else None

            def emit(event):
                diagnostics.record(event)
                if trace:
                    trace.record(event)
                self.events.put(event)

            backend = WindowsBackend(self.config)
            if self.config.selector == "jev" or getattr(self.config, "planner_enabled", False):
                import httpx

                from .inference_transport import InferenceTransport

                transport = InferenceTransport(httpx.Client(follow_redirects=False), owns_client=True)
            provider = getattr(self.config, "planner_provider", "none")
            if not self.config.browser_only and (provider == "tokenharbor" or
                    provider == "none" and getattr(self.config, "planner_enabled", False)):
                from .planning import TokenHarborPlanner

                planner = TokenHarborPlanner(self.config.planner_key, self.config.planner_model, transport=transport)
            selector = (
                JevSelector(self.config.api_key, self.config.model, self.config.confidence,
                            trace=trace.record if trace else None, transport=transport)
                if self.config.selector == "jev"
                else DeterministicSelector()
            )
            if self.config.selector == "jev":
                from .jev_vision import JevVision
                from .visual_runtime import VisualRuntime

                vision = JevVision(self.config.api_key, self.config.vision_model, transport=transport,
                                   enabled=self.config.vision_enabled, trace=trace.record if trace else None)
                visual = VisualRuntime(vision, self.vision_permissions, emit=emit)
                backend.visual_runtime = visual
            # Discover once on this COM worker while the native input stays responsive.
            if not self.config.browser_only:
                backend.apps.names()
            emit({"status": "approval_policy", "required": self.config.require_approval,
                  "detail": "Action approval prompts on" if self.config.require_approval else "Action approval prompts off"})
            from .planner_bridge import PlannerJob, RequestControl
            from .planner_runtime import PlannerRuntime

            bridge = PlannerRuntime(backend, selector, self.confirm, emit,
                                    require_approval=self.config.require_approval)
            from .browser_agent import JevBrowserRunner

            browser_runner = JevBrowserRunner(backend.browser, selector, emit=emit, confirm=self.confirm,
                require_approval=self.config.require_approval, search_template=self.config.browser_search_template)
            if not self.config.browser_only and provider in ("codex", "antigravity"):
                from .native_planner import native_dispatcher

                codex = native_dispatcher(bridge, self.config)
                emit({"status": "capabilities", "detail": "Jev browser ready · desktop planner connects for desktop tasks"})

                def prewarm_planner():
                    # Connect the planner process before the first command; this
                    # grants no task, session or authority, and a failed prewarm
                    # only falls back to the existing lazy first-command connect.
                    try:
                        codex.warmup(threading.Event())
                        emit({"status": "capabilities",
                              "detail": "Jev browser ready · desktop planner connected and warm"})
                    except Exception:
                        pass

                threading.Thread(target=prewarm_planner, name="FlowPilot-PlannerPrewarm", daemon=True).start()
            elif self.config.browser_only:
                emit({"status": "capabilities", "detail": "Jev browser ready · Chrome opens on your first task"})
            else:
                emit({"status": "capabilities", "detail": "Dynamic task planner enabled · free route"
                      if planner else "Dynamic UI discovery active · general planner not configured"})
            while True:
                job = self.jobs.get()
                if job is None:
                    return
                if isinstance(job, dict) and "_reload_config" in job:
                    self.config = job["_reload_config"]
                    if selector:
                        try:
                            selector.close()
                        except Exception:
                            pass
                    selector = (
                        JevSelector(self.config.api_key, self.config.model, self.config.confidence,
                                    trace=trace.record if trace else None, transport=transport)
                        if self.config.selector == "jev"
                        else DeterministicSelector()
                    )
                    if vision is not None:
                        vision.api_key = self.config.api_key
                        vision.enabled = self.config.vision_enabled
                    browser_runner.selector = selector
                    browser_runner.require_approval = self.config.require_approval
                    bridge.selector = selector
                    bridge.require_approval = self.config.require_approval
                    if codex is not None:
                        try:
                            codex.close()
                        except Exception:
                            pass
                        codex = None
                    provider = getattr(self.config, "planner_provider", "none")
                    if not self.config.browser_only and provider in ("codex", "antigravity"):
                        from .native_planner import native_dispatcher

                        codex = native_dispatcher(bridge, self.config)
                    emit({"status": "approval_policy", "required": self.config.require_approval,
                          "detail": "Settings applied · ready for commands"})
                    continue
                if isinstance(job, PlannerJob):
                    try:
                        if job.abandoned.is_set():
                            raise Cancelled("Planner request expired before worker admission.")
                        response = bridge.handle(job.request, RequestControl(self.cancel, job.abandoned))
                    except Exception as exc:
                        response = {"status": "cancelled" if isinstance(exc, Cancelled) else "error",
                                    "detail": type(exc).__name__ + ": " + str(exc)[:1000]}
                    # Errors are local data, but still scrub provider credentials.
                    import json

                    encoded = json.dumps(response, ensure_ascii=False)
                    for secret in (self.config.api_key, getattr(self.config, "planner_key", "")):
                        if secret:
                            encoded = encoded.replace(secret, "[redacted]")
                    response = json.loads(encoded)
                    if response["status"] in ("cancelled", "error", "uncertain", "needs_replan"):
                        emit({"status": "cancelled" if response["status"] == "cancelled" else "error",
                              "detail": response.get("detail", "Planner task stopped before further input")})
                    self.events.put({"status": "idle", "target": backend.native.target})
                    job.finish(response)
                    continue
                # A new human submission supersedes an external planner session.
                bridge.session = None
                plan, target = job
                backend.set_target(target)
                try:
                    if browser_runner.accepts(plan.command, browser_only=self.config.browser_only,
                                              native_preferred=getattr(backend, "browser_mode", "auto") == "native"):
                        browser_runner.run(plan.command, self.cancel)
                        continue
                    plan = resolve_command(
                        plan,
                        backend.apps,
                        subfolder_resolver=getattr(backend, "_resolve_explorer_subfolder", None),
                    )
                    if isinstance(plan, Plan):
                        Engine(backend, selector, self.confirm, emit,
                               require_approval=self.config.require_approval).run(plan, self.cancel)
                    elif codex is not None:
                        # Leading exact steps (opening the app, a navigation)
                        # run locally now; the planner only handles the semantic
                        # remainder, observing the verified prefix instead of
                        # spending a model turn repeating it.
                        prefix = direct_prefix(plan, backend.apps)
                        if prefix is not None:
                            emit({"status": "direct_prefix", "detail": "Ran " + str(len(prefix.steps))
                                  + " exact leading step(s) locally; the planner continues the rest"})
                            Engine(backend, selector, self.confirm, emit,
                                   require_approval=self.config.require_approval).run(prefix, self.cancel)
                        codex.run(plan.command, self.cancel)
                    else:
                        from .goals import GoalCandidates

                        GoalRunner(backend, selector, self.confirm, emit,
                                   source=GoalCandidates(backend, planner),
                                   require_approval=self.config.require_approval).run(plan, self.cancel)
                except Cancelled as exc:
                    if trace:
                        trace.record({"status": "cancelled", "error_type": type(exc).__name__})
                    self.events.put({"status": "cancelled", "detail": str(exc)})
                except Exception as exc:
                    failure = {"status": "error", "error_type": type(exc).__name__}
                    if getattr(exc, "reason", "") in ("no_match", "invalid_choice", "uncertain", "step_mismatch", "context_limit", "provider_rejected"):
                        failure["reason"] = exc.reason
                    diagnostics.record(failure)
                    if trace:
                        trace.record(failure)
                    # Never include network request headers or config in error output.
                    message = str(exc)
                    if self.config.api_key:
                        message = message.replace(self.config.api_key, "[redacted]")
                    if getattr(self.config, "planner_key", ""):
                        message = message.replace(self.config.planner_key, "[redacted]")
                    self.events.put({"status": "error", "detail": type(exc).__name__ + ": " + message[:1000]})
                finally:
                    self.events.put({"status": "idle", "target": backend.native.target})
        except Exception as exc:
            self.events.put(
                {
                    "status": "error",
                    "detail": f"Automation initialization failed: {type(exc).__name__}: {exc}",
                }
            )
            self.events.put({"status": "worker_failed"})
        finally:
            if backend:
                backend.close()
            if selector:
                selector.close()
            if planner:
                planner.close()
            if codex:
                codex.close()
            if visual:
                visual.close()
            if vision:
                vision.close()
            if transport:
                transport.close()
            pythoncom.CoUninitialize()

    def consume(self, event):
        status = event["status"]
        if status in ("planner_frame", "planner_proposal"):
            return  # Optional local trace metadata is not a user-facing status.
        if status == "planner_request":
            from .planner_bridge import admission_error

            job = event["job"]
            if job.request == {"op": "health"}:
                job.finish({"status": "health", "bar": self.root.state(), "busy": self.busy,
                    "draft_characters": len(self.entry.get()), "queued": len(self.queued),
                    "unavailable": self.unavailable,
                    "worker_alive": bool(self.worker and self.worker.is_alive()),
                    "provider": self.config.planner_provider, "message": self.status.get()})
                return
            error = admission_error(busy=self.busy, closed=self.closed, unavailable=self.unavailable,
                draft=self.entry.get(), queued=bool(self.queued), pending=bool(self.pending))
            if error or job.abandoned.is_set():
                job.finish({"status": "busy", "detail": error or "Planner request expired; no action executed."})
                return
            self.busy, self.task_failed = True, False
            self.cancel.clear()
            self.entry.configure(state="disabled")
            self.run_button.configure(state="disabled")
            self.status.set("Planner connected · FlowPilot executing" if job.request.get("op") == "act"
                            else "Planner connected · reading current state")
            if job.request.get("op") == "act":
                self.append("Planner → " + str(job.request.get("step", ""))[:240])
                self.hide()
            self.jobs.put(job)
            return
        if status in ("action_selected", "action_result"):
            return
        if status == "timing":
            self.append(f"Time · {event.get('kind', 'command')} · {event['phase']}: {event['duration_ms']:.0f} ms")
            return
        if status == "summon":
            if self.busy and not self.pending:
                self.cancel_summon_dictation()
                self.request_capture(dictate=self.register_hotkeys and event.get("dictate", True) and getattr(self.config, "dictate_on_summon", True))
                return
            hwnd = self.external_foreground()
            if hwnd and not self.busy:
                self.target = hwnd
            self.position()
            self.root.deiconify()
            self.root.attributes("-topmost", not self.busy)
            self.root.lift()
            if self.pending and self.confirmation_input:
                self.confirm_window.deiconify()
                self.confirm_window.lift()
                self.confirmation_input.focus_force()
            else:
                self.entry.focus_force()
            self.cancel_summon_dictation()
            if (
                self.register_hotkeys
                and event.get("dictate", True)
                and getattr(self.config, "dictate_on_summon", True)
                and (not self.busy or self.pending)
            ):
                # Let the desktop shortcut's modifier keys be released before dispatching Wispr.
                self.summon_dictation_after = self.root.after(150, self.dictate_when_summoned)
            return
        if status == "cancel_hotkey":
            self.cancel_command()
            return
        if status == "confirm_request":
            self.cancel_summon_dictation()
            request = event["request"]
            if self.cancel.is_set() or self.closed:
                request["approved"] = False
                request["done"].set()
                return
            if self.pending:
                self.finish_confirmation(False)
            self.pending = request
            self.root.deiconify()
            self.status.set("Review required · confirmation defaults to Cancel")
            detail = review_text(request["action"])
            # A nonblocking modal keeps the queue/global cancellation responsive.
            window = self.confirm_window = tk.Toplevel(self.root)
            window.title("FlowPilot · Confirm action")
            window.configure(bg=BG)
            window.geometry("610x440")
            window.transient(self.root)
            window.attributes("-topmost", True)
            tk.Label(
                window,
                text=request["reason"],
                fg=FG,
                bg=BG,
                font=("Segoe UI Semibold", 12),
                wraplength=560,
                justify="left",
                padx=20,
                pady=20,
            ).pack(fill="x")
            text = tk.Text(window, bg=CARD, fg=FG, font=("Segoe UI", 10), wrap="word", padx=12, pady=12)
            text.insert("1.0", detail)
            text.configure(state="disabled")
            row = tk.Frame(window, bg=BG, padx=20, pady=16)
            # Allocate the safety controls before the expanding action details.
            row.pack(side="bottom", fill="x")
            voice = tk.Frame(window, bg=BG, padx=20, pady=8)
            voice.pack(side="bottom", fill="x")
            tk.Label(
                voice,
                text='For voice approval: dictate "Approve this action" or "Cancel".',
                fg=MUTED,
                bg=BG,
                font=("Segoe UI", 9),
            ).pack(anchor="w")
            self.confirmation_input = NativeInput(voice, bg=CARD, fg=FG, size=10)
            self.confirmation_input.pack(side="left", fill="x", expand=True, pady=(5, 0))
            self.confirmation_input.bind("<Return>", lambda e: (self.submit_voice_confirmation(), "break")[1])
            self.confirmation_input.bind("<Control-Return>", lambda e: self.submit_voice_confirmation())
            self.confirmation_input.bind("<Escape>", lambda e: self.cancel_command())
            tk.Button(voice, text="Mic", command=self.toggle_dictation, bg=CARD, fg=FG, relief="flat").pack(
                side="right", padx=(8, 0)
            )
            self.approval_text = ""
            self.approval_changed_at = None
            text.pack(fill="both", expand=True, padx=20)
            deny = tk.Button(
                row,
                text="Cancel",
                default="active",
                command=lambda: self.finish_confirmation(False),
                bg=CARD,
                fg=FG,
                relief="flat",
                padx=20,
                pady=9,
            )
            deny.pack(side="right")
            tk.Button(
                row,
                text="Approve this action",
                command=lambda: self.finish_confirmation(True),
                bg=ACCENT,
                fg=BG,
                relief="flat",
                padx=20,
                pady=9,
            ).pack(side="left")
            window.protocol("WM_DELETE_WINDOW", lambda: self.finish_confirmation(False))
            window.bind("<Escape>", lambda e: self.cancel_command())
            window.bind("<Return>", lambda e: (self.finish_confirmation(False), "break")[1])
            window.grab_set()
            window.update_idletasks()
            deny.focus_force()
            return
        if status == "idle":
            self.busy = False
            self.target = event.get("target", self.target)
            if self.unavailable:
                self.show_result()
                return
            self.run_button.configure(state="normal", text="Run ↵")
            self.entry.configure(state="normal")
            if self.capture_waiting:
                self.show_capture()
            else:
                self.start_next()
                if not self.busy and not self.closed:
                    if self.status.get().startswith(("Working on", "Running ", "Planning ", "Executing")):
                        self.status.set("Task ended · open Details to review the result")
                    self.show_result()
            return
        if status == "worker_failed":
            self.queued.clear()
            self.hide()
            self.unavailable = True
            self.busy = False
            self.run_button.configure(state="disabled")
            self.entry.configure(state="disabled")
            self.show_result()
            return
        detail = event.get("detail", "")
        if status in ("error", "unverified", "cancelled"):
            self.task_failed = True
            if self.queued:
                self.append(f"Cleared {len(self.queued)} queued command(s) after the task stopped")
            self.queued.clear()
            self.capture_waiting = self.capture_dictate = False
            self.cancel.release_capture()
            self.input_changed()
            self.last_auto_attempt = self.input_text
            self.input_changed_at = None
        labels = {
            "planning": "Planning next step",
            "observing": "Observing desktop",
            "selecting": "Selecting next action",
            "confirmation": "Waiting for your confirmation",
            "executing": "Executing",
            "verified": "Verified",
            "complete": "Complete",
            "error": "Stopped with an error",
            "unverified": "Result could not be verified",
            "cancelled": "Cancelled",
            "retry": "Retrying",
            "hotkey_error": "Shortcut unavailable",
            "direct_prefix": "Exact steps ran locally",
        }
        label = labels.get(status, status) + (f" · Step {event['step']}" if "step" in event else "")
        if detail:
            label += " · " + detail.replace("\n", " ")[:140]
        self.status.set(label)
        if detail:
            self.append(("✓ " if status == "verified" else "") + detail)
        if status in ("error", "unverified", "cancelled", "complete"):
            self.show_result()

    def poll(self):
        if self.closed:
            return
        for _ in range(50):
            try:
                self.consume(self.events.get_nowait())
            except queue.Empty:
                break
        if self.capture_waiting and (not self.busy or self.cancel.capture_ready.is_set()):
            self.show_capture()
        self.start_next()
        self.auto_submit_ready()
        self.auto_voice_confirmation()
        self.root.after(50, self.poll)

    def cancel_command(self):
        self.dictation_gate.disarm()
        self.queued.clear()
        self.capture_waiting = self.capture_dictate = False
        self.input_changed()
        self.last_auto_attempt = self.input_text
        self.input_changed_at = None
        self.cancel_summon_dictation()
        self.cancel.set()
        self.finish_confirmation(False)
        self.status.set(
            "Cancellation requested · finishing current bounded operation"
            if self.busy
            else "Cancelled · ready for a new command"
        )

    def finish_confirmation(self, approved):
        request = self.pending
        if not request:
            return
        request["approved"] = approved and not self.cancel.is_set()
        self.pending = None
        if self.confirm_window:
            try:
                self.confirm_window.grab_release()
            except tk.TclError:
                pass
            self.confirm_window.destroy()
            self.confirm_window = None
        self.confirmation_input = None
        self.approval_text = ""
        self.approval_changed_at = None
        self.hide()
        request["done"].set()

    def auto_voice_confirmation(self):
        if not self.pending or not self.confirmation_input or not self.auto_submit:
            return
        text = self.confirmation_input.get().strip()
        if text != self.approval_text:
            self.approval_text = text
            self.approval_changed_at = time.monotonic() if text else None
        if self.dictation_modifiers_held():
            self.approval_changed_at = time.monotonic() if text else None
            return
        if self.approval_changed_at is not None and time.monotonic() - self.approval_changed_at >= 1:
            self.approval_changed_at = None
            self.submit_voice_confirmation()

    def submit_voice_confirmation(self):
        if not self.pending or not self.confirmation_input:
            return
        text = self.confirmation_input.get().strip().casefold().rstrip(".!?").strip()
        if text == "approve this action":
            self.finish_confirmation(True)
        elif text in ("cancel", "cancel this action"):
            self.cancel_command()
        else:
            self.status.set('Review required · say exactly "Approve this action" or "Cancel"')

    def open_wizard(self):
        if self.closed:
            return
        from .onboarding import OnboardingWizard

        if self.onboarding_window is not None and not getattr(self.onboarding_window, "_closed", True):
            try:
                self.onboarding_window.window.lift()
                return
            except tk.TclError:
                pass
        self.onboarding_window = OnboardingWizard(
            self.root,
            self.config,
            on_complete=self.apply_settings,
            on_try_command=self._run_starter_command,
            scale=self.px,
        )

    def open_settings(self):
        if self.closed:
            return
        from .onboarding import SettingsDialog

        if self.settings_dialog is not None and not getattr(self.settings_dialog, "_closed", True):
            try:
                self.settings_dialog.window.lift()
                return
            except tk.TclError:
                pass
        self.settings_dialog = SettingsDialog(
            self.root,
            self.config,
            on_save=self.apply_settings,
            on_open_wizard=self.open_wizard,
            scale=self.px,
        )

    def apply_settings(self, new_config):
        self.config = new_config
        if self.worker is not None and self.worker.is_alive():
            self.jobs.put({"_reload_config": new_config})
        self.root.deiconify()
        self.root.lift()
        self.status.set("Ready · settings saved (press Ctrl+Alt+Space anytime)")
        self.entry.focus_set()

    def _run_starter_command(self, command_text):
        self.root.deiconify()
        self.root.lift()
        self.entry.set_text(command_text)
        self.submit()

    def help(self):
        self.details_tab(True)
        self.details()

    def close(self):
        self.dictation_gate.disarm()
        if self.closed:
            return
        self.closed = True
        if self.tray:
            self.tray.close()
        if self.onboarding_window and not getattr(self.onboarding_window, "_closed", True):
            try:
                self.onboarding_window._closed = True
                self.onboarding_window.window.destroy()
            except tk.TclError:
                pass
        if self.settings_dialog:
            self.settings_dialog.close()
        if self.planner_server:
            self.planner_server.close()
        self.cancel.set()
        self.finish_confirmation(False)
        self.jobs.put(None)
        self.hotkeys.close()
        self.hide()
        self.shutdown_deadline = time.monotonic() + 20
        self.wait_shutdown()

    def wait_shutdown(self):
        if self.worker and self.worker.is_alive() and time.monotonic() < self.shutdown_deadline:
            self.root.after(50, self.wait_shutdown)
        else:
            self.activation.close()
            self.root.destroy()


def launch(config=None, *, planner_bridge=False):
    from .platform import enable_dpi_awareness

    enable_dpi_awareness()
    root = tk.Tk()
    Palette(root, config or Config.load(), planner_bridge=planner_bridge)
    root.mainloop()
