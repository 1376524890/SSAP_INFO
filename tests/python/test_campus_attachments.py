import shutil
import unittest
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

import campus.attachments as campus_attachments


class CampusAttachmentTests(unittest.TestCase):
    def test_text_extraction(self):
        text, kind = campus_attachments.read("通知.txt", "请到学院办公室领取证明。".encode())
        self.assertEqual(kind, "document")
        self.assertEqual(text, "请到学院办公室领取证明。")

    @unittest.skipUnless(shutil.which("tesseract"), "requires Tesseract")
    def test_rasterized_notice_recognition(self):
        data = BytesIO()
        with Image.new("RGB", (820, 110), "white") as image:
            ImageDraw.Draw(image).text((35, 25), "Student Service Center", fill="black",
                                       font=ImageFont.load_default(size=44))
            image.save(data, format="PNG")
        text, kind = campus_attachments.read("notice.png", data.getvalue())
        self.assertEqual(kind, "ocr")
        self.assertIn("Student Service Center", " ".join(text.split()))
