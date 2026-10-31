import ctypes
import os


def enable_dpi_awareness():
    """Keep UIA, Win32, Tk and screenshots in the same physical coordinate system."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()
