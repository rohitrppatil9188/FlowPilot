import os

import pytest
from PIL import Image, ImageDraw, ImageFont

from flowpilot.vision import Vision


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows OCR required")
def test_windows_ocr_on_synthetic_image():
    image = Image.new("RGB", (500, 140), "white")
    draw = ImageDraw.Draw(image)
    draw.text(
        (20, 20), "Save Project", fill="black", font=ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 36)
    )
    vision = Vision()
    assert vision.available
    hits = vision.recognize(image, "Save Project", (0, 0, 500, 140))
    assert len(hits) == 1
    assert hits[0]["x"] > 20 and hits[0]["y"] > 20
