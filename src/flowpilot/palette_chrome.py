"""Lightweight native palette surfaces; the controls remain real Tk/Windows widgets."""

import tkinter as tk

import win32gui


def round_window(widget, radius, *, toplevel=False):
    """Clip this owned window, keeping its native input and accessibility intact."""
    previous = None

    def resize(event):
        nonlocal previous
        if event.widget is not widget or min(event.width, event.height) < 2:
            return
        size = (event.width, event.height)
        if size == previous:
            return
        previous = size
        hwnd = widget.winfo_id()
        if toplevel:
            hwnd = win32gui.GetAncestor(hwnd, 2)
        region = win32gui.CreateRoundRectRgn(0, 0, event.width + 1, event.height + 1, radius * 2, radius * 2)
        try:
            # Windows owns the region after a successful assignment.
            win32gui.SetWindowRgn(hwnd, region, True)
        except win32gui.error:
            win32gui.DeleteObject(region)

    widget.bind("<Configure>", resize, add="+")


class RoundedPanel(tk.Frame):
    def __init__(self, master, *, color, edge, radius, inset=1, **kwargs):
        super().__init__(master, bg=master.cget("bg"), bd=0, highlightthickness=0, **kwargs)
        self.color, self.edge, self.radius = color, edge, radius
        self.pack_propagate(False)
        # Keep decoration behind the native controls and outside their tab order.
        self.surface = tk.Canvas(self, bg=self.cget("bg"), bd=0, highlightthickness=0)
        self.surface.place(x=0, y=0, relwidth=1, relheight=1)
        self.content = tk.Frame(self, bg=color)
        self.content.pack(fill="both", expand=True, padx=inset, pady=inset)
        self.bind("<Configure>", self._draw)

    def _draw(self, event):
        radius = min(self.radius, event.width / 2, event.height / 2)
        x, y, right, bottom = 0.5, 0.5, event.width - 0.5, event.height - 0.5
        self.surface.delete("surface")
        self.surface.create_polygon(
            x + radius,
            y,
            right - radius,
            y,
            right,
            y,
            right,
            y + radius,
            right,
            bottom - radius,
            right,
            bottom,
            right - radius,
            bottom,
            x + radius,
            bottom,
            x,
            bottom,
            x,
            bottom - radius,
            x,
            y + radius,
            x,
            y,
            smooth=True,
            splinesteps=32,
            fill=self.color,
            outline=self.edge,
            width=1,
            tags="surface",
        )
        self.surface.tag_lower("surface")


def palette_button(master, *, name, command, background, foreground, hover, scale, primary=False):
    """One consistent hover/focus treatment without replacing button semantics."""
    button = tk.Button(
        master,
        text=name,
        command=command,
        bg=background,
        fg=foreground,
        activebackground=hover,
        activeforeground=foreground,
        disabledforeground="#777d8d",
        relief="flat",
        overrelief="flat",
        borderwidth=0,
        highlightthickness=1,
        highlightbackground=background,
        highlightcolor="#dce0ff",
        padx=scale(12 if primary else 7),
        pady=scale(6 if primary else 2),
        font=("Segoe UI Semibold" if primary else "Segoe UI", 9),
        cursor="hand2",
        takefocus=True,
    )

    def enter(_):
        if button.cget("state") != "disabled":
            button.configure(bg=hover, highlightbackground=hover)

    def leave(_):
        button.configure(bg=background, highlightbackground=background)

    button.bind("<Enter>", enter)
    button.bind("<Leave>", leave)
    round_window(button, scale(8))
    return button
