"""Parse local, operator-approved knowledge files. No network fetch or macro execution."""
import csv
import io
import json
from pathlib import Path
from zipfile import ZipFile

MAX_FILE = 20 * 1024 * 1024
MAX_BATCH = 64 * 1024 * 1024
MAX_TEXT = 50000
FORMATS = {".txt", ".md", ".csv", ".json", ".docx", ".xlsx", ".pptx", ".pdf"}
OOXML = {".docx", ".xlsx", ".pptx"}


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
