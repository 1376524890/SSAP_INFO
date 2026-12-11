"""Pixel-based reading of the display, used to check page text against what is on screen.

OCR is not the collector's source of text: at this window size it drops emoji, loses spaces and
runs neighbouring counts together (``89``, ``9`` and ``68`` come back as ``899蹲蹲68``), which is
far from the accuracy the data needs. It is reliable on one isolated, already-located box, so that
is all it is used for: re-reading the time and count fields the page reports, to confirm that the
page text is what the screen shows.
"""
RECOGNIZER_HEIGHT = 48


class Ocr:
    """RapidOCR over PIL images. Detection finds lines; the recognizer reads one known box."""

    def __init__(self):
        from rapidocr_onnxruntime import RapidOCR
        self.engine = RapidOCR()

    @staticmethod
    def available():
        try:
            import rapidocr_onnxruntime  # noqa: F401
            return True
        except ImportError:
            return False

    def lines(self, image):
        """[(text, score, (x, y, width, height))] for every line the detector finds, reading order."""
        import numpy as np
        result, _ = self.engine(np.array(image.convert("RGB"))[:, :, ::-1])
        rows = []
        for box, text, score in result or []:
            xs = [point[0] for point in box]
            ys = [point[1] for point in box]
            rows.append((text, float(score), (int(min(xs)), int(min(ys)),
                                              int(max(xs) - min(xs)), int(max(ys) - min(ys)))))
        return sorted(rows, key=lambda row: (row[2][1], row[2][0]))

    def text(self, image):
        """Everything the detector reads in an image, joined in reading order."""
        return "\n".join(text for text, _, _ in self.lines(image))

    def read_box(self, image, rect, padding=1):
        """The text inside one rectangle of ``image``: the recognizer alone, on that box.

        The rectangle comes from the page, so nothing has to be detected. Padding is kept to a
        pixel: the icons next to a count otherwise leak into the crop and read as a digit.
        """
        import numpy as np
        from PIL import Image
        x, y, width, height = rect
        crop = image.crop((x - padding, y - padding, x + width + padding, y + height + padding))
        if crop.width < 2 or crop.height < 2:
            return ""
        scale = RECOGNIZER_HEIGHT / crop.height
        crop = crop.resize((max(8, int(crop.width * scale)), RECOGNIZER_HEIGHT), Image.LANCZOS)
        result, _ = self.engine.text_rec(np.array(crop.convert("RGB"))[:, :, ::-1])
        return "".join(entry[0] for entry in (result or []))

    def has_qr(self, image):
        """True when a QR code fills part of the image: the sign-in page asks for a scan."""
        import cv2
        import numpy as np
        gray = np.array(image.convert("L"))
        found, _ = cv2.QRCodeDetector().detect(gray)
        return bool(found)
