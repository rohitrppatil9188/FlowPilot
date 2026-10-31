"""Live protocol verification using generated pixels, never a desktop capture."""

import argparse
import io
import json
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from flowpilot.config import Config
from flowpilot.jev_vision import JevVision
from flowpilot.models import AutomationError
from flowpilot.visual_targets import CaptureFrame, ExportScope, map_box


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    config = Config.load()
    report = {"fixture": "generated three-button diagram", "model": "jev-1.14.0", "probes": []}
    output = options.report or config.runtime / "architecture-jev-live-synthetic-01.json"
    if not config.api_key:
        report["status"] = "unavailable_credential"
    else:
        image = Image.new("RGB", (800, 500), "#f7f8fc")
        draw = ImageDraw.Draw(image)
        font_path = Path("C:/Windows/Fonts/arial.ttf")
        font = ImageFont.truetype(str(font_path), 30) if font_path.exists() else ImageFont.load_default(size=30)
        draw.text((40, 40), "FlowPilot generated protocol fixture", fill="#121520", font=font)
        for box, label, color in [((50, 170, 250, 260), "Launch", "#176bde"),
                                  ((300, 170, 500, 260), "Pause", "#aa5000"),
                                  ((550, 170, 750, 260), "Apply", "#138246")]:
            draw.rectangle(box, fill=color)
            draw.text(((box[0] + box[2]) / 2, 215), label, fill="white", font=font, anchor="mm")
        pixels = io.BytesIO()
        image.save(pixels, "PNG")
        vision = JevVision(config.api_key, enabled=True, export_scope=ExportScope.synthetic())
        try:
            for description, expected in [("the green Apply button", (650, 215)),
                                          ("a purple Delete button", None)]:
                frame = CaptureFrame(0, 0, 0.0, "generated", (0, 0, 800, 500),
                                     (800, 500), (0, 0, 800, 500), pixels.getvalue(), source="synthetic")
                started = time.perf_counter()
                row = {"case": "present" if expected else "absent", "expected_point": expected}
                try:
                    decision = vision.locate(frame, description, threading.Event(),
                                             time.monotonic_ns() + 30_000_000_000)
                    region = map_box(vision.last_frame, decision.box) if decision.grounded else None
                    row.update(grounded=decision.grounded, present=decision.present,
                               ambiguous=decision.ambiguous, box=decision.box, mapped_region=region,
                               hypothesis_box=vision.attempts[-1].get("box"),
                               confidence=decision.confidence, presence_score=decision.presence_score,
                               response_model=decision.model, usage=decision.usage)
                    row["passed"] = (not decision.grounded if expected is None else
                                     bool(region and region[0] <= expected[0] <= region[2]
                                          and region[1] <= expected[1] <= region[3]))
                except AutomationError as error:
                    row.update(passed=False, error=str(error))
                row["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
                report["probes"].append(row)
            report.update(status="passed" if all(row["passed"] for row in report["probes"]) else "failed",
                          attempts=vision.attempts, usage_totals=vision.usage_totals)
        finally:
            vision.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
