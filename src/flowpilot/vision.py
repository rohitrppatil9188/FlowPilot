import asyncio
import os
import shutil

from .models import AutomationError


class Vision:
    def __init__(self, executable=""):
        self.executable = executable or shutil.which("tesseract") or ""

    @property
    def available(self):
        from pathlib import Path

        if self.executable and Path(self.executable).is_file():
            return True
        if os.name == "nt":
            try:
                from winrt.windows.media.ocr import OcrEngine

                return bool(OcrEngine.try_create_from_user_profile_languages())
            except (ImportError, OSError):
                pass
        return False

    def find_text(self, label, rect):
        if not self.available:
            raise AutomationError(
                "No accessible control found. Install a Windows OCR language or configure TESSERACT_CMD."
            )
        from PIL import ImageGrab

        shot = ImageGrab.grab(bbox=tuple(rect), all_screens=True)
        return self.recognize(shot, label, rect)

    def recognize(self, shot, label, rect):
        if not self.executable and os.name == "nt":

            async def read():
                from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
                from winrt.windows.media.ocr import OcrEngine
                from winrt.windows.storage.streams import DataWriter

                engine = OcrEngine.try_create_from_user_profile_languages()
                if not engine:
                    raise AutomationError("Windows OCR has no installed recognition language.")
                if max(shot.size) > OcrEngine.max_image_dimension:
                    raise AutomationError("Target window exceeds Windows OCR maximum size.")
                writer = DataWriter()
                writer.write_bytes(shot.convert("RGBA").tobytes("raw", "BGRA"))
                bitmap = SoftwareBitmap.create_copy_from_buffer(
                    writer.detach_buffer(), BitmapPixelFormat.BGRA8, shot.width, shot.height
                )
                try:
                    result = await engine.recognize_async(bitmap)
                    hits = []
                    wanted = label.casefold().split()
                    for line in result.lines:
                        words = list(line.words)
                        for i in range(len(words) - len(wanted) + 1):
                            chunk = words[i : i + len(wanted)]
                            if [w.text.casefold() for w in chunk] == wanted:
                                left = min(w.bounding_rect.x for w in chunk)
                                top = min(w.bounding_rect.y for w in chunk)
                                right = max(w.bounding_rect.x + w.bounding_rect.width for w in chunk)
                                bottom = max(w.bounding_rect.y + w.bounding_rect.height for w in chunk)
                                hits.append(
                                    {
                                        "x": rect[0] + int((left + right) / 2),
                                        "y": rect[1] + int((top + bottom) / 2),
                                        "label": label,
                                        "rect": list(rect),
                                        "ocr": True,
                                    }
                                )
                    return hits[:8]
                finally:
                    bitmap.close()
                    writer.close()

            return asyncio.run(asyncio.wait_for(read(), 8))
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = self.executable
        data = pytesseract.image_to_data(shot, output_type=pytesseract.Output.DICT, timeout=8)
        lines = {}
        for i, text in enumerate(data["text"]):
            if text.strip() and float(data["conf"][i]) >= 55:
                key = data["block_num"][i], data["par_num"][i], data["line_num"][i]
                lines.setdefault(key, []).append(i)
        hits = []
        words = label.casefold().split()
        for indices in lines.values():
            for offset in range(len(indices) - len(words) + 1):
                chunk = indices[offset : offset + len(words)]
                if [data["text"][i].casefold() for i in chunk] != words:
                    continue
                left = min(data["left"][i] for i in chunk)
                top = min(data["top"][i] for i in chunk)
                right = max(data["left"][i] + data["width"][i] for i in chunk)
                bottom = max(data["top"][i] + data["height"][i] for i in chunk)
                hits.append(
                    {
                        "x": rect[0] + (left + right) // 2,
                        "y": rect[1] + (top + bottom) // 2,
                        "label": label,
                        "rect": list(rect),
                        "ocr": True,
                    }
                )
        return hits[:8]
