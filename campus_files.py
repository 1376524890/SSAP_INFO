"""Parse local, operator-approved knowledge files. No network fetch or macro execution."""
import csv
import io
import json
import logging
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, time
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple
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
WIDE_ROWS = 3000     # rows read of a sheet that reports more columns than that: 16,384 cells each
# What an Office file may expand to when it is opened.
MAX_OFFICE = 512 * 1024 * 1024
# What an information run sees between the start and the end of a text it reads in part
# (campus_intake.workflow_text); the material itself is always filed whole.
OMISSION = "\n……\n"
FORMATS = {".txt", ".md", ".csv", ".json", ".docx", ".doc", ".dot", ".dotx", ".rtf", ".xlsx", ".xls", ".xlsm", ".wps", ".pptx", ".pdf", ".mp4"}
ARCHIVES = {".zip", ".rar", ".7z"}
OOXML = {".docx", ".dotx", ".xlsx", ".xlsm", ".pptx"}
OLE = bytes.fromhex("D0CF11E0A1B11AE1")
# Streams an OLE2 compound document names in UTF-16: Excel 97-2003 says 「Workbook」 (BIFF5, 「Book」).
OLE_PARTS = ((b"W\x00o\x00r\x00k\x00b\x00o\x00o\x00k", "Excel"), (b"B\x00o\x00o\x00k\x00", "Excel"),
             (b"P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t", "PowerPoint"))
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
LOG = logging.getLogger(__name__)


def check_office_size(data):
    try:
        archive = ZipFile(data)
    except BadZipFile:
        raise ValueError("Office 文件已损坏或不是真正的 Office 文件") from None
    with archive:
        members = archive.infolist()
        # Macro-enabled workbooks (.xlsm) are read as data only; macros are never executed.
        if any(item.flag_bits & 1 for item in members):
            raise ValueError("不支持加密的 Office 文件")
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


def xls_cell(book, cell):
    """A cell of an Excel 97-2003 workbook as openpyxl gives one: text, an int for a whole number, a
    datetime for a date, a bool; nothing for an empty or an error cell."""
    import xlrd
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
        return None
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(cell.value, book.datemode)
        except ValueError:   # xlrd's own XLDateError: a number formatted as a date but out of range
            return cell.value
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == xlrd.XL_CELL_NUMBER and cell.value.is_integer():
        return int(cell.value)
    return cell.value


class XlsSheet(NamedTuple):
    title: str
    rows: list
    merged: list      # xlrd's (first row, end row, first column, end column), ends exclusive
    visible: bool


def xls_sheets(content, *, rows=True):
    """Sheets of an Excel 97-2003 workbook, read with xlrd. ``rows`` are lists of cell values as
    openpyxl gives them, padded to the sheet's width; only the first ``MAX_ROWS + 1`` rows are read,
    so a caller can tell a sheet is too long without holding all of it. ``rows=False`` names the
    sheets alone. A file xlrd cannot open is said so in the platform's words."""
    import xlrd
    try:
        # xlrd names merged cells only when it is asked for the workbook's formatting.
        book = xlrd.open_workbook(file_contents=content, on_demand=True, formatting_info=True)
    except Exception as error:  # noqa: BLE001 - xlrd's own errors and its compound-document reader's alike
        raise ValueError("无法读取旧版 Excel 文件，请检查是否加密或损坏") from error
    try:
        for name in book.sheet_names():
            sheet = book.sheet_by_name(name)
            values = []
            if rows:
                def line(number):
                    row = sheet.row(number)
                    return [xls_cell(book, cell) for cell in row] + [None] * (sheet.ncols - len(row))
                values = [line(number) for number in range(min(sheet.nrows, MAX_ROWS + 1))]
            yield XlsSheet(sheet.name, values, list(sheet.merged_cells), sheet.visibility == 0)
    except Exception as error:  # noqa: BLE001
        raise ValueError("无法读取旧版 Excel 文件，请检查是否加密或损坏") from error
    finally:
        book.release_resources()


def xls_text(cell):
    """A cell of an Excel 97-2003 workbook as text: a date is ISO, as a person reads it in the sheet."""
    if isinstance(cell, datetime):
        return cell.date().isoformat() if cell.time() == time() else cell.isoformat(sep=" ")
    return str(cell)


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
        # A plain zip (no OOXML folders inside) is an archive, not a broken Office file.
        actual = office_part(content) or ".zip"
    elif content.startswith(b"Rar!\x1a\x07"):
        actual = ".rar"
    elif content.startswith(b"7z\xbc\xaf\x27\x1c"):
        actual = ".7z"
    elif content.startswith(b"{\\rtf"):
        actual = ".rtf"
    elif content.startswith(OLE):
        other = next((name for marker, name in OLE_PARTS if content.find(marker + b"\x00") >= 0), "")
        if other == "PowerPoint":
            raise ValueError(f"文件实际是旧版 {other} 文件，请另存为新版格式后上传")
        actual = ".xls" if other else ".doc"
    elif len(content) >= 12 and content[4:8] == b"ftyp":
        actual = ".mp4"
    elif re.match(rb"^(?:<!doctype|<html|<head|<body|<meta|<\?xml|<p[ >]|<div|<span|<table|<section)", head) or (
            named not in FORMATS and b"<" in head and b">" in head and re.search(rb"</?(?:p|div|span|br|td|tr|table|li)\b", head)):
        actual = ".html"
    else:
        actual = named
    if actual not in FORMATS | ARCHIVES | {".html"}:
        raise ValueError(f"不支持的文件类型：{named or '未知'}")
    if actual == named:
        return actual, filename
    # 「附件.xls.bin」 is the crawler's placeholder for a link whose words carried a suffix it did not
    # know yet: the words are the name, not a second suffix (2026-12-19: 「….xls.xls」).
    stem = Path(filename).stem
    if named == ".bin" and stem.lower().endswith(actual):
        return actual, stem
    return actual, str(Path(filename).with_suffix(actual))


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


def libreoffice(content, suffix, target):
    """A legacy Office file converted by LibreOffice, for the binaries antiword and xlrd cannot parse.

    The school hands out .doc and .xls files written by WPS or by newer Word versions (2026-12-22:
    seven real OLE files from the OA announcements that antiword refused). LibreOffice reads those;
    it is the fallback, after the quick readers, and only where the image carries it. Returns the
    converted bytes, or raises ValueError when even this reader cannot open the file."""
    if not shutil.which("soffice"):
        raise ValueError("未安装 LibreOffice，无法读取此旧版 Office 文件")
    with tempfile.TemporaryDirectory(prefix="ssap-lo-") as work:
        source = Path(work) / ("input" + suffix)
        source.write_bytes(content)
        profile = Path(work) / "profile"
        out = Path(work) / "out"
        out.mkdir()
        try:
            run = subprocess.run(["soffice", "--headless", "--norestore", "--nolockcheck", "--nodefault",
                                  f"-env:UserInstallation={profile.as_uri()}", "--convert-to", target,
                                  "--outdir", str(out), str(source)],
                                 capture_output=True, timeout=240, check=True, cwd=work)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as error:
            raise ValueError(f"LibreOffice 无法转换此旧版 Office 文件：{type(error).__name__}") from None
        result = out / ("input." + target.split(":")[0])
        if not result.is_file() or result.stat().st_size == 0:
            raise ValueError("LibreOffice 没有从此旧版 Office 文件读出内容（可能已加密）")
        return result.read_bytes()


def extract(filename, content, *, ocr_pages=0, volumes=None):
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
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                # WPS and newer Word writers leave antiword nothing; LibreOffice may still read it.
                try:
                    yield from libreoffice_text(content, kind)
                except ValueError as fallback_error:
                    LOG.debug("LibreOffice could not read a .doc either: %s", fallback_error)
                    raise ValueError("无法读取旧版 Word 文件，请检查是否加密或损坏") from fallback_error
            else:
                yield result.stdout.decode("utf-8").replace("\f", "\n")
        elif kind == ".wps":
            raise ValueError("无法读取 WPS 文件，请另存为 DOCX 或 PDF 格式")
        elif kind == ".mp4":
            if len(content) < 12 or content[4:8] != b"ftyp":
                raise ValueError("视频文件无法读取，请确认是有效的 MP4 文件")
            yield f"视频文件：{filename}（{len(content) / 1024 / 1024:.1f} MiB）。视频内容不提取为文字，请打开原件查看。"
        elif kind == ".rtf":
            raise ValueError("RTF 文档格式无效")
        elif kind == ".dotx":
            yield from docx_xml_text(content)
        elif kind == ".docx":
            try:
                yield from docx_text(data)
            except Exception:
                yield from docx_xml_text(content)
        elif kind in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            book = load_workbook(data, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if sheet.sheet_state != "visible":
                        continue
                    yield f"工作表：{sheet.title}"
                    held, width = [], 0
                    for i, row in enumerate(sheet.values, 1):
                        # The width that counts is the one with values. A sheet formatted to its last column
                        # (A1:XFD43) reports 16,384 of them, and six real lists were refused as too wide
                        # (2026-12-21: 43 rows and 428 cells in the first of them). A sheet of ordinary
                        # width is written out exactly as before, so nothing already filed reads as changed.
                        used = max((index for index, cell in enumerate(row) if cell is not None), default=-1) + 1
                        if i > MAX_ROWS or used > MAX_COLUMNS or len(row) > MAX_COLUMNS and i > WIDE_ROWS:
                            raise ValueError(f"工作表超过 {MAX_ROWS:,} 行或 {MAX_COLUMNS} 列")
                        if not any(cell is not None for cell in row):
                            continue
                        if len(row) <= MAX_COLUMNS:
                            yield " | ".join("" if cell is None else str(cell) for cell in row)
                        else:
                            held, width = held + [(used, row[:used])], max(width, used)
                    for used, cells in held:       # one width for the whole sheet, as an ordinary sheet has
                        yield " | ".join("" if cell is None else str(cell) for cell in (*cells, *([None] * (width - used))))
            finally:
                book.close()
        elif kind == ".xls":
            try:
                sheets = list(xls_sheets(content))
            except ValueError as first_error:
                # A workbook xlrd cannot open (WPS, encrypted) is converted to .xlsx and read like one.
                # LibreOffice opens a broken file as an empty workbook; sheet titles alone are not content.
                try:
                    converted = extract("converted.xlsx", libreoffice(content, kind, "xlsx"), ocr_pages=ocr_pages)
                    rows = [line for line in converted.splitlines() if not line.startswith("工作表：")]
                    if len(rows) < 3 and not any(" | " in line for line in rows):
                        raise ValueError("LibreOffice opened the file but found no table")
                except ValueError as fallback_error:
                    LOG.debug("LibreOffice could not read the .xls either: %s", fallback_error)
                    raise ValueError("无法读取旧版 Excel 文件，请检查是否加密或损坏") from fallback_error
                yield converted
            else:
                for title, rows, _, visible in sheets:
                    if not visible:
                        continue
                    yield f"工作表：{title}"
                    for i, row in enumerate(rows, 1):
                        if i > MAX_ROWS:
                            raise ValueError(f"工作表超过 {MAX_ROWS:,} 行或 {MAX_COLUMNS} 列")
                        if any(cell is not None for cell in row):
                            yield " | ".join("" if cell is None else xls_text(cell) for cell in row)
        else:
            from pptx import Presentation
            for i, slide in enumerate(Presentation(data).slides, 1):
                yield f"第 {i} 页"
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        yield shape.text
                    if shape.has_table:
                        yield from (" | ".join(cell.text for cell in row.cells) for row in shape.table.rows)

    limit = volumes or MAX_TEXT
    parts, length = [], 0
    for part in read():
        # PDF text layers often carry codes a font did not map; they are not content.
        part = CONTROL.sub("", part).strip()
        if not part:
            continue
        if len(part) > limit:
            raise ValueError(f"单份资料抽取文本超过 {MAX_TEXT:,} 字符，且有一行超过分档上限" if volumes
                             else f"单份资料抽取文本超过 {MAX_TEXT:,} 字符，请先分档")
        if length + len(part) + bool(length) > limit:
            if not volumes:
                raise ValueError(f"单份资料抽取文本超过 {MAX_TEXT:,} 字符，请先分档")
            parts.append(None)        # the volume boundary
            length = 0
        length += len(part) + bool(length)
        parts.append(part)
    if not parts:
        raise ValueError("没有提取到正文；扫描 PDF 或图片请先 OCR")
    if not volumes:
        return "\n".join(parts)
    # Filed in volumes: a whole-semester timetable is one workbook with more text than one material
    # may hold (2026-12-22). Every volume after the first opens with the document's heading and the
    # table's header row, so a reader of any volume knows what its rows are.
    books, book = [], []
    for part in parts:
        if part is None:
            books.append(book)
            book = []
        else:
            book.append(part)
    books.append(book)
    head, size = [], 0
    for part in books[0][:HEAD_LINES]:
        head.append(part)
        size += len(part) + 1
        if " | " in part or size > HEAD_CHARS:
            break
    return ["\n".join(book if number == 1 else [*head, *book]) for number, book in enumerate(books, 1)]


HEAD_LINES, HEAD_CHARS = 20, 4000   # what a volume repeats of the document's start


def libreoffice_text(content, kind):
    """The text of a legacy Word file antiword could not parse, through LibreOffice."""
    text = libreoffice(content, kind, "txt:Text").decode("utf-8-sig", "replace")
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("无法读取旧版 Word 文件，请检查是否加密或损坏")
    yield from lines
