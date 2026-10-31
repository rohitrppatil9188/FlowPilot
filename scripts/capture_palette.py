"""Render the actual native UI with an in-memory sample command; no automation action runs."""

import tkinter as tk

from PIL import ImageGrab

from flowpilot.config import Config
from flowpilot.platform import enable_dpi_awareness
from flowpilot.ui import Palette

enable_dpi_awareness()
root = tk.Tk()
app = Palette(root, Config.load(), start_worker=False, register_hotkeys=False)
app.entry.set_text("Open Obsidian and open This PC")
app.consume(
    {"status": "verified", "step": 1, "detail": "Installed apps · Native controls · Jev action selection"}
)
app.status.set("Ready · Dictate with Wispr Flow")


def capture():
    root.update_idletasks()
    box = (
        root.winfo_rootx(),
        root.winfo_rooty(),
        root.winfo_rootx() + root.winfo_width(),
        root.winfo_rooty() + root.winfo_height(),
    )
    ImageGrab.grab(bbox=box, all_screens=True).save("runtime/FlowPilot-preview.png")
    app.close()


root.after(500, capture)
root.mainloop()
