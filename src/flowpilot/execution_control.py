"""Cancellation plus cooperative capture of a queued voice command at safe boundaries."""

import threading

from .models import Cancelled


class ExecutionControl:
    def __init__(self):
        self.cancelled = threading.Event()
        self.capture_requested = threading.Event()
        self.capture_ready = threading.Event()
        self.condition = threading.Condition()

    def is_set(self):
        return self.cancelled.is_set()

    def set(self):
        self.cancelled.set()
        self.release_capture()

    def clear(self):
        self.cancelled.clear()

    def wait(self, seconds):
        # In-action waits are cancellation-only. A focus-safe capture must wait
        # for the executor's checkpoint, after the bounded action has finished.
        return self.cancelled.wait(seconds)

    def request_capture(self):
        with self.condition:
            if not self.capture_requested.is_set():
                self.capture_ready.clear()
                self.capture_requested.set()

    def release_capture(self):
        with self.condition:
            self.capture_requested.clear()
            self.capture_ready.clear()
            self.condition.notify_all()

    def checkpoint(self):
        with self.condition:
            if self.capture_requested.is_set() and not self.cancelled.is_set():
                self.capture_ready.set()
                while self.capture_requested.is_set() and not self.cancelled.is_set():
                    self.condition.wait(.05)
                self.capture_ready.clear()
        if self.cancelled.is_set():
            raise Cancelled("Cancelled. Completed actions are not rolled back.")
