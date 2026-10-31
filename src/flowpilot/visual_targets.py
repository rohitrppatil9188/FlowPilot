"""Immutable pixel provenance, coordinate transforms and visual input authority."""

import hashlib
import io
import math
import time
import uuid
from dataclasses import dataclass, field

from PIL import Image

from .models import AutomationError

ENDPOINT = "https://api.typesafe.ai/v1/systemone"


def _rectangle(value):
    return (isinstance(value, (tuple, list)) and len(value) == 4
            and all(type(n) is int for n in value) and value[0] < value[2] and value[1] < value[3])


@dataclass(frozen=True)
class CaptureFrame:
    hwnd: int
    pid: int
    process_created: float
    worker_generation: str
    source_rect: tuple[int, int, int, int]
    image_size: tuple[int, int]
    content_rect: tuple[int, int, int, int]
    png: bytes = field(repr=False)
    source: str = "unavailable"
    frame_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_ns: int = field(default_factory=time.monotonic_ns)
    title: str = ""
    capture_started_ns: int = 0

    def __post_init__(self):
        if (not _rectangle(self.source_rect) or not _rectangle(self.content_rect)
            or len(self.image_size) != 2 or any(type(n) is not int or not 0 < n <= 32768 for n in self.image_size)
            or self.image_size[0] * self.image_size[1] > 40_000_000
            or not 0 <= self.content_rect[0] < self.content_rect[2] <= self.image_size[0]
            or not 0 <= self.content_rect[1] < self.content_rect[3] <= self.image_size[1]
            or not isinstance(self.png, bytes) or len(self.png) > 64 * 1024 * 1024):
            raise AutomationError("Invalid capture dimensions, geometry or pixel size.")
        try:
            with Image.open(io.BytesIO(self.png)) as image:
                if image.format != "PNG" or image.size != tuple(self.image_size) or getattr(image, "is_animated", False):
                    raise ValueError()
                image.verify()
        except Exception:
            raise AutomationError("Capture image dimensions or PNG data do not match its metadata.") from None

    def region_hash(self, region):
        x1, y1, x2, y2 = self.source_rect
        left, top, right, bottom = self.content_rect
        box = ((region[0] - x1) * (right - left) / (x2 - x1) + left,
               (region[1] - y1) * (bottom - top) / (y2 - y1) + top,
               (region[2] - x1) * (right - left) / (x2 - x1) + left,
               (region[3] - y1) * (bottom - top) / (y2 - y1) + top)
        with Image.open(io.BytesIO(self.png)) as image:
            pixels = image.convert("RGB").crop(tuple(round(v) for v in box))
            return hashlib.sha256(pixels.tobytes()).hexdigest()


def map_box(frame, edges):
    if (not isinstance(edges, (tuple, list)) or len(edges) != 4
        or any(type(n) not in (int, float) or not math.isfinite(n) or not 0 <= n <= 1 for n in edges)
        or not edges[0] < edges[2] or not edges[1] < edges[3]):
        raise AutomationError("Visual box must contain finite, ordered normalized edges.")
    width, height = frame.image_size
    box = (edges[0] * width, edges[1] * height, edges[2] * width, edges[3] * height)
    left, top, right, bottom = frame.content_rect
    if box[0] < left or box[1] < top or box[2] > right or box[3] > bottom:
        raise AutomationError("Visual box enters padding outside the captured window content.")
    x1, y1, x2, y2 = frame.source_rect
    mapped = (math.floor(x1 + (box[0] - left) * (x2 - x1) / (right - left)),
              math.floor(y1 + (box[1] - top) * (y2 - y1) / (bottom - top)),
              math.ceil(x1 + (box[2] - left) * (x2 - x1) / (right - left)),
              math.ceil(y1 + (box[3] - top) * (y2 - y1) / (bottom - top)))
    if not _rectangle(mapped):
        raise AutomationError("Visual box mapped to an empty target.")
    return mapped


@dataclass(frozen=True)
class VisualDecision:
    frame_id: str
    present: bool
    ambiguous: bool
    box: tuple[float, float, float, float] | None
    confidence: float
    presence_score: float
    model: str
    usage: dict | None = None

    @property
    def grounded(self):
        return self.present and not self.ambiguous and self.box is not None


@dataclass(frozen=True)
class VisualTarget:
    frame_id: str
    hwnd: int
    pid: int
    process_created: float
    worker_generation: str
    source_rect: tuple
    image_size: tuple
    content_rect: tuple
    region: tuple
    region_sha256: str
    created_ns: int
    operation: str
    title: str

    @classmethod
    def from_box(cls, frame, edges, operation):
        if operation not in ("click", "double_click", "right_click"):
            raise AutomationError("Visual grounding cannot authorize an arbitrary operation.")
        region = map_box(frame, edges)
        return cls(frame.frame_id, frame.hwnd, frame.pid, frame.process_created,
                   frame.worker_generation, frame.source_rect, frame.image_size, frame.content_rect,
                   region, frame.region_hash(region), frame.created_ns, operation, frame.title)

    @property
    def point(self):
        return ((self.region[0] + self.region[2]) // 2, (self.region[1] + self.region[3]) // 2)


def validate_target(target, fresh, *, hit_hwnd, enabled=True, now_ns=None, maximum_age_ns=30_000_000_000):
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    if (now_ns < target.created_ns or now_ns - target.created_ns > maximum_age_ns
        or now_ns < fresh.created_ns or now_ns - fresh.created_ns > 2_000_000_000):
        raise AutomationError("Visual authority expired; a fresh capture and binding are required.")
    for key in ("hwnd", "pid", "process_created", "worker_generation", "source_rect", "image_size", "content_rect", "title"):
        if getattr(target, key) != getattr(fresh, key):
            raise AutomationError("Visual target identity, generation or geometry changed.")
    if hit_hwnd != target.hwnd:
        raise AutomationError("Visual target ownership is occluded by another window.")
    if not enabled:
        raise AutomationError("A disabled control cannot be enabled by visual grounding.")
    if fresh.region_hash(target.region) != target.region_sha256:
        raise AutomationError("Target pixels changed, including a possible same-root flyout.")


@dataclass(frozen=True)
class ExportScope:
    identities: tuple[tuple[int, int, float], ...] = ()
    expires_ns: int = 0
    allow_synthetic: bool = False
    provider: str = ENDPOINT
    scope_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @classmethod
    def synthetic(cls):
        return cls(expires_ns=time.monotonic_ns() + 600_000_000_000, allow_synthetic=True)

    def permits(self, frame):
        if self.provider != ENDPOINT or time.monotonic_ns() >= self.expires_ns:
            return False
        if frame.source == "synthetic":
            return self.allow_synthetic
        return (frame.source in ("win32_printwindow", "pillow_window", "wgc")
                and (frame.hwnd, frame.pid, frame.process_created) in self.identities)
