"""Parse local, operator-approved knowledge files. No network fetch or macro execution."""
import csv
import io
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

MAX_FILE = 20 * 1024 * 1024
MAX_BATCH = 64 * 1024 * 1024
MAX_TEXT = 50000
FORMATS = {".txt", ".md", ".csv", ".json", ".docx", ".doc", ".dot", ".dotx", ".rtf", ".xlsx", ".pptx", ".pdf"}
OOXML = {".docx", ".dotx", ".xlsx", ".pptx"}


def check_office_size(data):
    with ZipFile(data) as archive:
        members = archive.infolist()
        if any(item.filename.lower().endswith("/vbaproject.bin") or item.flag_bits & 1 for item in members):
            raise ValueError("不支持含宏或加密的 Office 文件")
        if len(members) > 2000 or sum(item.file_size for item in members) > 32 * 1024 * 1024:
            raise ValueError("Office 文件解压后过大")
    data.seek(0)


def extract(filename, content):
    kind = Path(filename).suffix.lower()
    if kind not in FORMATS:
        raise ValueError(f"不支持的文件类型：{kind}")
    if not 0 < len(content) <= MAX_FILE:
        raise ValueError("文件须大于 0 且不超过 20 MiB")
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
        elif kind == ".pdf":
            from pypdf import PdfReader
            pdf = PdfReader(data, strict=True)
            if pdf.is_encrypted or len(pdf.pages) > 100:
                raise ValueError("不支持加密或超过 100 页的 PDF")
            for i, page in enumerate(pdf.pages, 1):
                if text := (page.extract_text() or "").strip():
                    yield f"第 {i} 页\n{text}"
        elif kind in (".doc", ".dot", ".rtf") and content.lstrip().startswith(b"{\\rtf"):
            from striprtf.striprtf import rtf_to_text
            yield rtf_to_text(content.decode("latin-1"))
        elif kind in (".doc", ".dot"):
            if not content.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
                raise ValueError("无法识别旧版 Word 文件，请检查文件格式")
            try:
                result = subprocess.run(["antiword", "-m", "UTF-8.txt", "-w", "0", "-"], input=content,
                                        capture_output=True, timeout=20, check=True)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                raise ValueError("无法读取旧版 Word 文件，请检查是否加密或损坏") from error
            yield result.stdout.decode("utf-8").replace("\f", "\n")
        elif kind == ".rtf":
            raise ValueError("RTF 文档格式无效")
        elif kind == ".dotx":
            from defusedxml.ElementTree import fromstring
            with ZipFile(data) as archive:
                root = fromstring(archive.read("word/document.xml"))
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            for para in root.iter(ns + "p"):
                yield "".join(node.text or "" for node in para.iter(ns + "t"))
        elif kind == ".docx":
            from docx import Document
            from docx.table import Table
            document = Document(data)
            for item in document.iter_inner_content():
                if isinstance(item, Table):
                    yield from (" | ".join(cell.text for cell in row.cells) for row in item.rows)
                else:
                    yield item.text
        elif kind == ".xlsx":
            from openpyxl import load_workbook
            book = load_workbook(data, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if sheet.sheet_state != "visible":
                        continue
                    yield f"工作表：{sheet.title}"
                    for i, row in enumerate(sheet.values, 1):
                        if i > 2000 or len(row) > 100:
                            raise ValueError("工作表超过 2000 行或 100 列")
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
        part = part.strip()
        if not part:
            continue
        if any(ord(c) < 32 and c not in "\n\t\r" for c in part):
            raise ValueError("文件含非法控制字符")
        length += len(part) + bool(parts)
        if length > MAX_TEXT:
            raise ValueError("单份资料抽取文本超过 50,000 字符，请先分档")
        parts.append(part)
    if not parts:
        raise ValueError("没有提取到正文；扫描 PDF 或图片请先 OCR")
    return "\n".join(parts)
