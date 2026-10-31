"""Explicitly scoped, supervised single-window capture with no desktop fallback.

PrintWindow is provider-dependent. A timeout, geometry mismatch or unusable
surface is reported; it never silently captures the desktop.
"""

import base64
import io
import os
import time
from dataclasses import asdict, dataclass

from .models import AutomationError, Cancelled, StaleBinding
from .uia_worker import UIAWorker
from .visual_targets import CaptureFrame


@dataclass(frozen=True)
class WindowTarget:
    hwnd: int
    pid: int
    process_created: float
    rect: tuple[int, int, int, int]
    title: str

    def public(self):
        return asdict(self)

    @classmethod
    def bind(cls, hwnd):
        import psutil
        import win32gui
        import win32process

        if not win32gui.IsWindow(hwnd):
            raise AutomationError("Capture target window is unavailable.")
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid == os.getpid():
            raise AutomationError("The controller's window is not a capture target.")
        return cls(hwnd, pid, psutil.Process(pid).create_time(), tuple(win32gui.GetWindowRect(hwnd)),
                   win32gui.GetWindowText(hwnd))


class CaptureService:
    def __init__(self, allowed_targets=(), timeout=5.0):
        self.allowed_identities = {(target.hwnd, target.pid, target.process_created) for target in allowed_targets}
        self.worker = UIAWorker(handler=capture_request, timeout=timeout, maximum_message_bytes=16 * 1024 * 1024)

    def capture_window(self, target, cancel, deadline_ns=None):
        if cancel.is_set():
            raise Cancelled("Cancelled before local capture.")
        if (target.hwnd, target.pid, target.process_created) not in self.allowed_identities:
            raise AutomationError("Local capture permission scope does not include this exact window identity.")
        result = self.worker.call("capture", {"target": target.public(), "owner_pid": os.getpid()},
                                  cancel=cancel, deadline_ns=deadline_ns)
        result["png"] = base64.b64decode(result.pop("png_base64"), validate=True)
        result["source_rect"] = tuple(result["source_rect"])
        result["image_size"] = tuple(result["image_size"])
        result["content_rect"] = tuple(result["content_rect"])
        result["worker_generation"] = self.worker.generation
        return CaptureFrame(**result)

    def close(self):
        self.worker.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def capture_request(operation, payload, cancel, deadline_ns):
    from .platform import enable_dpi_awareness

    enable_dpi_awareness()
    import psutil
    import win32gui
    import win32process

    from .jev_vision import prepare_frame
    from .native import NativeDesktop

    if operation != "capture":
        raise AutomationError("Unsupported capture operation.")
    target = WindowTarget(**payload["target"])

    def check():
        if cancel.is_set() or time.monotonic_ns() >= deadline_ns:
            raise Cancelled("Capture lease revoked or expired.")
        if (not win32gui.IsWindow(target.hwnd) or not win32gui.IsWindowVisible(target.hwnd)
            or win32gui.IsIconic(target.hwnd)
            or win32process.GetWindowThreadProcessId(target.hwnd)[1] != target.pid
            or target.pid == payload["owner_pid"]):
            raise AutomationError("Capture window/process identity changed or is unavailable.")
        if psutil.Process(target.pid).create_time() != target.process_created:
            raise AutomationError("Capture process identity was reused.")
        if tuple(win32gui.GetWindowRect(target.hwnd)) != tuple(target.rect) or win32gui.GetWindowText(target.hwnd) != target.title:
            raise StaleBinding("Capture target geometry or title changed.")

    check()
    guard = object.__new__(NativeDesktop)
    guard.gui = win32gui
    guard.ensure_safe(target.hwnd)
    started = time.monotonic_ns()
    # Draw in the target's DPI context, retaining the physical source rectangle
    # separately. The installed Pillow HWND path returned logical client pixels.
    image = print_window(target)
    captured = time.monotonic_ns()
    check()
    # The bitmap uses the target window's DPI context. source_rect remains in
    # physical desktop pixels; CaptureFrame retains this explicit scale.
    pixels = image.convert("RGB")
    if all(low == high == 0 for low, high in pixels.getextrema()):
        raise AutomationError("Window capture returned an unusable black surface; no desktop fallback.")
    output = io.BytesIO()
    pixels.save(output, "PNG")
    check()
    frame = CaptureFrame(hwnd=target.hwnd, pid=target.pid, process_created=target.process_created,
        worker_generation="capture-pending", source_rect=tuple(target.rect), image_size=pixels.size,
        content_rect=(0, 0, *pixels.size), png=output.getvalue(), source="win32_printwindow",
        title=target.title, created_ns=captured, capture_started_ns=started)
    frame = prepare_frame(frame)
    return {"hwnd": frame.hwnd, "pid": frame.pid, "process_created": frame.process_created,
            "source_rect": frame.source_rect, "image_size": frame.image_size, "content_rect": frame.content_rect,
            "png_base64": base64.b64encode(frame.png).decode("ascii"), "source": frame.source,
            "frame_id": frame.frame_id, "created_ns": frame.created_ns, "capture_started_ns": frame.capture_started_ns,
            "title": frame.title}


def print_window(target):
    """Copy only the named window into an owned bitmap; never use desktop BitBlt.

    Runs solely in the supervised capture process because PrintWindow can block.
    https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-printwindow
    """
    import ctypes
    from ctypes import wintypes

    from PIL import Image

    class BitmapHeader(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
                    ("image_size", wintypes.DWORD), ("x_ppm", wintypes.LONG), ("y_ppm", wintypes.LONG),
                    ("colors", wintypes.DWORD), ("important", wintypes.DWORD)]

    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    handle = ctypes.c_void_p
    user.GetWindowDC.argtypes, user.GetWindowDC.restype = [wintypes.HWND], handle
    user.ReleaseDC.argtypes, user.ReleaseDC.restype = [wintypes.HWND, handle], ctypes.c_int
    user.PrintWindow.argtypes, user.PrintWindow.restype = [wintypes.HWND, handle, wintypes.UINT], wintypes.BOOL
    user.GetWindowDpiAwarenessContext.argtypes, user.GetWindowDpiAwarenessContext.restype = [wintypes.HWND], handle
    user.SetThreadDpiAwarenessContext.argtypes, user.SetThreadDpiAwarenessContext.restype = [handle], handle
    user.GetWindowRect.argtypes, user.GetWindowRect.restype = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL
    gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = [handle], handle
    gdi.CreateCompatibleBitmap.argtypes, gdi.CreateCompatibleBitmap.restype = [handle, ctypes.c_int, ctypes.c_int], handle
    gdi.SelectObject.argtypes, gdi.SelectObject.restype = [handle, handle], handle
    gdi.GetDIBits.argtypes = [handle, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi.GetDIBits.restype = ctypes.c_int
    gdi.DeleteObject.argtypes, gdi.DeleteObject.restype = [handle], wintypes.BOOL
    gdi.DeleteDC.argtypes, gdi.DeleteDC.restype = [handle], wintypes.BOOL
    source = memory = bitmap = previous = None
    original_context = None
    try:
        context = user.GetWindowDpiAwarenessContext(target.hwnd)
        if not context:
            raise AutomationError("Target window DPI context is unavailable.")
        original_context = user.SetThreadDpiAwarenessContext(context)
        if not original_context:
            raise AutomationError("Target window DPI context cannot be selected for capture.")
        logical = wintypes.RECT()
        if not user.GetWindowRect(target.hwnd, ctypes.byref(logical)):
            raise AutomationError("Target window logical capture bounds are unavailable.")
        width, height = logical.right - logical.left, logical.bottom - logical.top
        if width <= 0 or height <= 0 or width * height > 40_000_000:
            raise AutomationError("Window bitmap exceeds the local capture pixel budget.")
        source = user.GetWindowDC(target.hwnd)
        if not source:
            raise AutomationError("Window capture DC is unavailable.")
        memory = gdi.CreateCompatibleDC(source)
        bitmap = gdi.CreateCompatibleBitmap(source, width, height)
        if not memory or not bitmap:
            raise AutomationError("Window capture bitmap could not be allocated.")
        previous = gdi.SelectObject(memory, bitmap)
        if not previous or previous == ctypes.c_void_p(-1).value:
            raise AutomationError("Window capture bitmap could not be selected.")
        if not user.PrintWindow(target.hwnd, memory, 2):
            raise AutomationError("The target application did not provide a PrintWindow surface.")
        gdi.SelectObject(memory, previous)
        previous = None
        header = BitmapHeader()
        header.size, header.width, header.height = ctypes.sizeof(header), width, -height
        header.planes, header.bits = 1, 32
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi.GetDIBits(source, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            raise AutomationError("Window capture pixels could not be read back.")
        return Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX", 0, 1)
    finally:
        if previous and memory:
            gdi.SelectObject(memory, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if memory:
            gdi.DeleteDC(memory)
        if source:
            user.ReleaseDC(target.hwnd, source)
        if original_context:
            user.SetThreadDpiAwarenessContext(original_context)
