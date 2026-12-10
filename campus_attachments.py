"""Extract text from temporary student attachments without saving original bytes."""
from io import BytesIO
from pathlib import PurePath
from subprocess import PIPE, CalledProcessError, TimeoutExpired, run
from threading import BoundedSemaphore

from PIL import Image, ImageOps, UnidentifiedImageError

import campus_files

IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
MAX_PIXELS = 12_000_000
MAX_EXCERPT = 1200
OCR_SLOTS = BoundedSemaphore(2)


def read(filename, content):
    if not 0 < len(content) <= campus_files.MAX_FILE:
        raise ValueError("文件须大于 0 且不超过 20 MiB")
    suffix = PurePath(filename).suffix.lower()
    if suffix not in IMAGE_FORMATS:
        return campus_files.extract(filename, content), "document"
    if not OCR_SLOTS.acquire(blocking=False):
        raise ValueError("图片识别服务正在处理其他文件，请稍后重试")
    try:
        try:
            with Image.open(BytesIO(content), formats=[IMAGE_FORMATS[suffix]]) as image:
                if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
                    raise ValueError("图片须为单帧且不超过 1200 万像素")
                prepared = ImageOps.exif_transpose(image).convert("RGB")
                data = BytesIO()
                prepared.save(data, format="PNG")
            process = run(["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "3"],
                          input=data.getvalue(), stdout=PIPE, stderr=PIPE, check=True, timeout=20)
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, CalledProcessError, TimeoutExpired):
            raise ValueError("图片无法完成文字识别，请换用清晰的 JPG、PNG 或 WebP") from None
    finally:
        OCR_SLOTS.release()
    text = process.stdout.decode().strip()
    if not text:
        raise ValueError("未识别到文字，请上传含有清晰文字的图片")
    if len(text) > campus_files.MAX_TEXT:
        raise ValueError("识别文字超过 50,000 字符，请分档")
    return text, "ocr"


def excerpt(text, question):
    """Pick the most relevant bounded excerpts while keeping their order."""
    terms = {question[index:index + 2].lower() for index in range(len(question) - 1)}
    segments = [text[start:start + 360] for start in range(0, len(text), 360)]
    order = sorted(range(len(segments)), key=lambda index: -sum(term in segments[index].lower() for term in terms))
    return "\n\n".join(segments[index] for index in sorted(order[:3]))[:MAX_EXCERPT]
