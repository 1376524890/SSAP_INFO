"""Parse local, operator-approved knowledge files. No network fetch or macro execution."""
import csv
import io
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# What one file may hold. These are the platform's own limits; the owner had them raised on
# 2026-12-17 (20 MiB, 50,000 characters, 100 PDF pages). The information Agent does not read more
# because of them: campus_intake hands it the start of a long material and keeps the whole text.
MAX_FILE = 100 * 1024 * 1024
MAX_BATCH = 256 * 1024 * 1024
MAX_TEXT = 300_000
MAX_PAGES = 400
MAX_ROWS = 50_000
MAX_COLUMNS = 256
# What an Office file may expand to when it is opened.
MAX_OFFICE = 512 * 1024 * 1024
# What an information run sees between the start and the end of a text it reads in part
# (campus_intake.workflow_text); the material itself is always filed whole.
OMISSION = "\n……\n"
FORMATS = {".txt", ".md", ".csv", ".json", ".docx", ".doc", ".dot", ".dotx", ".rtf", ".xlsx", ".pptx", ".pdf"}
OOXML = {".docx", ".dotx", ".xlsx", ".pptx"}
OLE = bytes.fromhex("D0CF11E0A1B11AE1")
OLE_PARTS = ((b"W\x00o\x00r\x00k\x00b\x00o\x00o\x00k", "Excel"), (b"P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t", "PowerPoint"))
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def check_office_size(data):
    try:
        archive = ZipFile(data)
    except BadZipFile:
        raise ValueError("Office 文件已损坏或不是真正的 Office 文件") from None
    with archive:
        members = archive.infolist()
        if any(item.filename.lower().endswith("/vbaproject.bin") or item.flag_bits & 1 for item in members):
            raise ValueError("不支持含宏或加密的 Office 文件")
        if len(members) > 20000 or sum(item.file_size for item in members) > MAX_OFFICE:
            raise ValueError("Office 文件解压后过大")
    data.seek(0)


def office_part(content):
    """Which Office format a zip really is, from its own folder names."""
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            names = [item.filename.lower() for item in archive.infolist()[:200]]
    except BadZipFile:
        return ""
    for folder, kind in (("word/", ".docx"), ("xl/", ".xlsx"), ("ppt/", ".pptx")):
        if any(name.startswith(folder) for name in names):
            return kind
    return ""


class PageText(HTMLParser):
    """The visible text of a page that was saved with a document's file name."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def html_text(content):
    page = PageText()
    page.feed(content.decode("utf-8", "replace"))
    return "\n".join(line for line in (" ".join(part.split()) for part in "".join(page.parts).splitlines()) if line)


def kind_of(filename, content):
    """The parser a file needs and the name it goes by: what the bytes are, not what the name says.

    Sites hand out ``download.jsp`` addresses without an extension, and a ``.doc`` or ``.xlsx`` that
    is really HTML, RTF or another Office format. The name keeps its stem and takes the real suffix.
    """
    named = Path(filename).suffix.lower()
    head = content[:4096].lstrip().lower()
    if content.startswith(b"%PDF-"):
        actual = ".pdf"
    elif content.startswith(b"PK\x03\x04"):
        actual = office_part(content) or named
    elif content.startswith(b"{\\rtf"):
        actual = ".rtf"
    elif content.startswith(OLE):
        other = next((name for marker, name in OLE_PARTS if content.find(marker + b"\x00") >= 0), "")
        if other:
            raise ValueError(f"文件实际是旧版 {other} 文件，请另存为新版格式后上传")
        actual = ".doc"
    elif re.match(rb"^(?:<!doctype|<html|<head|<body|<meta|<\?xml|<p[ >]|<div|<span|<table)", head) or (
            named not in FORMATS and b"<" in head and b">" in head and re.search(rb"</?(?:p|div|span|br|td|tr|table|li)\b", head)):
        actual = ".html"
    else:
        actual = named
    if actual not in FORMATS | {".html"}:
        raise ValueError(f"不支持的文件类型：{named or '未知'}")
    return actual, str(Path(filename).with_suffix(actual)) if actual != named else filename


def docx_text(data):
    from docx import Document
    from docx.table import Table
    document = Document(data)
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            yield from (" | ".join(cell.text for cell in row.cells) for row in item.rows)
        else:
            yield item.text


def docx_xml_text(content):
    """The same paragraphs read from the XML itself, for a table python-docx cannot walk."""
    from defusedxml.ElementTree import fromstring
    with ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for para in root.iter(ns + "p"):
        yield "".join(node.text or "" for node in para.iter(ns + "t"))


def pdf_pages(data, content, ocr_pages):
    """Text of every page, in order; a page without a text layer is read by OCR within a budget."""
    import logging
    from pypdf import PdfReader
    # Many campus PDFs carry whitespace pypdf reports for every object; not worth a log line each.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        pdf = PdfReader(data, strict=True)
    except Exception:
        raise ValueError("PDF 无法读取，请检查文件是否损坏") from None
    if pdf.is_encrypted:
        raise ValueError("不支持加密的 PDF")
    if len(pdf.pages) > MAX_PAGES:
        raise ValueError(f"不支持超过 {MAX_PAGES} 页的 PDF")
    pages = {}
    for number, page in enumerate(pdf.pages, 1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if text:
            pages[number] = text
    blank = [number for number in range(1, len(pdf.pages) + 1) if number not in pages]
    note = ""
    if blank:
        if not pages and ocr_pages <= 0:
            raise ValueError("没有提取到正文；扫描 PDF 或图片请先 OCR")
        read, unread = {}, blank
        if ocr_pages > 0:
            # Not the parameter's name: an import of the same name replaced it on 2026-12-17.
            from campus_attachments import ocr_pages as scan_pages
            read, unread = scan_pages(content, blank, ocr_pages, seconds=90)
            pages.update(read)
        left = [number for number in unread if number not in read]
        note = "扫描页为图片文字识别，请核对原件。" + (f"第 {left[0]} 页起共 {len(left)} 页未识别。" if left else "")
    if note:
        yield note
    for number in sorted(pages):
        yield f"第 {number} 页\n{pages[number]}"


def extract(filename, content, *, ocr_pages=0):
    """The text of one file. ``ocr_pages`` is how many scanned PDF pages may be read by OCR here."""
    if not 0 < len(content) <= MAX_FILE:
        raise ValueError(f"文件须大于 0 且不超过 {MAX_FILE // 1024 // 1024} MiB")
    if not content.replace(b"\x00", b"").strip():
        raise ValueError("文件没有内容，站点没有给出文件")
    kind, filename = kind_of(filename, content)
    data = io.BytesIO(content)
    if kind in OOXML:
        check_office_size(data)

    def read():
        if kind in (".txt", ".md", ".csv", ".json"):
            value = content.decode("utf-8-sig")
            if kind == ".csv":
                yield from (" | ".join(row) for row in csv.reader(io.StringIO(value), strict=True))
            elif kind == ".json":
                yield json.dumps(json.loads(value), ensure_ascii=False, indent=2)
            else:
                yield value
        elif kind == ".html":
            yield html_text(content)
        elif kind == ".pdf":
            yield from pdf_pages(data, content, ocr_pages)
        elif kind in (".doc", ".dot", ".rtf") and content.lstrip().startswith(b"{\\rtf"):
            from striprtf.striprtf import rtf_to_text
            yield rtf_to_text(content.decode("latin-1"))
        elif kind in (".doc", ".dot"):
            if not content.startswith(OLE):
                raise ValueError("无法识别旧版 Word 文件，请检查文件格式")
            try:
                result = subprocess.run(["antiword", "-m", "UTF-8.txt", "-w", "0", "-"], input=content,
                                        capture_output=True, timeout=60, check=True)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                raise ValueError("无法读取旧版 Word 文件，请检查是否加密或损坏") from error
            yield result.stdout.decode("utf-8").replace("\f", "\n")
        elif kind == ".rtf":
            raise ValueError("RTF 文档格式无效")
        elif kind == ".dotx":
            yield from docx_xml_text(content)
        elif kind == ".docx":
            try:
                yield from docx_text(data)
            except Exception:
                yield from docx_xml_text(content)
        elif kind == ".xlsx":
            from openpyxl import load_workbook
            book = load_workbook(data, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if sheet.sheet_state != "visible":
                        continue
                    yield f"工作表：{sheet.title}"
                    for i, row in enumerate(sheet.values, 1):
                        if i > MAX_ROWS or len(row) > MAX_COLUMNS:
                            raise ValueError(f"工作表超过 {MAX_ROWS:,} 行或 {MAX_COLUMNS} 列")
                        if any(cell is not None for cell in row):
                            yield " | ".join("" if cell is None else str(cell) for cell in row)
            finally:
                book.close()
        else:
            from pptx import Presentation
            for i, slide in enumerate(Presentation(data).slides, 1):
                yield f"第 {i} 页"
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        yield shape.text
                    if shape.has_table:
                        yield from (" | ".join(cell.text for cell in row.cells) for row in shape.table.rows)

    parts, length = [], 0
    for part in read():
        # PDF text layers often carry codes a font did not map; they are not content.
        part = CONTROL.sub("", part).strip()
        if not part:
            continue
        length += len(part) + bool(parts)
        if length > MAX_TEXT:
            raise ValueError(f"单份资料抽取文本超过 {MAX_TEXT:,} 字符，请先分档")
        parts.append(part)
    if not parts:
        raise ValueError("没有提取到正文；扫描 PDF 或图片请先 OCR")
    return "\n".join(parts)
