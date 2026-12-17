"""Extract text from temporary student attachments without saving original bytes."""
from io import BytesIO
from pathlib import PurePath
from subprocess import PIPE, CalledProcessError, TimeoutExpired, run
from threading import BoundedSemaphore
from time import monotonic

from PIL import Image, ImageOps, UnidentifiedImageError

import campus_files

IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
MAX_PIXELS = 12_000_000
MAX_EXCERPT = 1200
OCR_SLOTS = BoundedSemaphore(2)
TESSERACT = ["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "3"]


def read(filename, content, ocr_pages=30):
    if not 0 < len(content) <= campus_files.MAX_FILE:
        raise ValueError(f"文件须大于 0 且不超过 {campus_files.MAX_FILE // 1024 // 1024} MiB")
    if suffix not in IMAGE_FORMATS:
        # An upload someone is waiting for: a scanned PDF is read page by page, within a short budget.
        return campus_files.extract(filename, content, ocr_pages=ocr_pages), "document"
    suffix = PurePath(filename).suffix.lower()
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
        raise ValueError(f"识别文字超过 {campus_files.MAX_TEXT:,} 字符，请分档")
    return text, "ocr"


def ocr_pages(content, pages, budget, seconds):
    """Text of scanned pages of a PDF: each page is rendered and read with tesseract.

    ``pages`` are 1-based page numbers, ``budget`` how many may be read and ``seconds`` how long the
    whole job may take. Returns ``(texts, unread)``: the text per page and the pages left unread
    because the budget ran out. The caller's upload is waiting, so the slot is held only for the job.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError:
        raise ValueError("扫描 PDF 的文字识别组件未安装") from None
    if not OCR_SLOTS.acquire(timeout=30):
        raise ValueError("图片识别服务正在处理其他文件，请稍后重试")
    try:
        try:
            pdf = pdfium.PdfDocument(content)
            if len(pdf) < max(pages):
                raise ValueError("扫描 PDF 的页面无法打开，请核对文件")
        except ValueError:
            raise
        except Exception:
            raise ValueError("扫描 PDF 无法打开，请核对文件") from None
        started = monotonic()
        texts, unread, stopped = {}, [], False
        for number in pages[:budget]:
            if stopped or monotonic() - started > seconds:
                stopped = True
                unread.append(number)
                continue
            try:
                page = pdf[number - 1]
                width, height = page.get_size()
                image = page.render(scale=min(3.0, 2200 / max(width, height, 1))).to_pil().convert("L")
                data = BytesIO()
                image.save(data, format="PNG")
                process = run(TESSERACT, input=data.getvalue(), stdout=PIPE, stderr=PIPE, check=True, timeout=60)
            except (CalledProcessError, TimeoutExpired, OSError) as error:
                raise ValueError("扫描 PDF 的页面无法完成文字识别，请核对文件") from error
            except Exception:
                # A page PDFium cannot open is not worth the whole file: it stays unread.
                unread.append(number)
                continue
            if text := process.stdout.decode("utf-8", "replace").strip():
                texts[number] = text
        return texts, unread + list(pages[budget:])
    finally:
        OCR_SLOTS.release()


def excerpt(text, question):
    """Pick the most relevant bounded excerpts while keeping their order."""
    terms = {question[index:index + 2].lower() for index in range(len(question) - 1)}
    segments = [text[start:start + 360] for start in range(0, len(text), 360)]
    order = sorted(range(len(segments)), key=lambda index: -sum(term in segments[index].lower() for term in terms))
    return "\n\n".join(segments[index] for index in sorted(order[:3]))[:MAX_EXCERPT]
