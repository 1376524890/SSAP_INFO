"""Local spreadsheet extraction. Only schema descriptors leave the platform."""
import csv
import re
from collections import Counter
from datetime import date, time
from io import BytesIO, StringIO
from itertools import zip_longest
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field

from campus_files import MAX_COLUMNS, MAX_FILE, MAX_ROWS, OLE, check_office_size, xls_sheets


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    index: int
    purpose: str = Field(min_length=1, max_length=80)
    kind: str
    mapping: dict[str, str]
    month: str
    note: str = Field(max_length=180)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sheets: list[Classification]


def clean(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, str) and "\x00" in value:
        raise ValueError("单元格含无效控制字符")
    return value


def has_hidden_sheets(filename, content):
    if filename.lower().endswith(".csv"):
        return False
    if content.startswith(OLE):
        return any(not sheet.visible for sheet in xls_sheets(content, rows=False))
    book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
    try:
        return any(sheet.sheet_state != "visible" for sheet in book.worksheets)
    finally:
        book.close()


def visible(filename, content):
    if not 0 < len(content) <= MAX_FILE:
        raise ValueError("表格为空或超过文件大小限制")
    if filename.lower().endswith(".csv"):
        yield "CSV", csv.reader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        return
    if content.startswith(OLE):
        # Excel 97-2003 has no formulas to hand over, only the values a person sees; errors are empty cells.
        for sheet in xls_sheets(content):
            if sheet.visible:
                yield sheet.title, iter(sheet.rows)
        return
    stream = BytesIO(content)
    check_office_size(stream)
    book = load_workbook(stream, read_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            sheet.reset_dimensions()
            def records():
                for number, row in enumerate(sheet, 1):
                    if any(cell.data_type in ("f", "e") for cell in row):
                        raise ValueError(f"《{sheet.title}》第 {number} 行含公式或错误值，请提供原始数值")
                    yield [cell.value for cell in row]
            yield sheet.title, records()
    finally:
        book.close()


def label(value):
    return "" if value is None else str(value).strip()


def parse(filename, content):
    try:
        return extract(filename, content)
    except (BadZipFile, InvalidFileException, ParseError, csv.Error, UnicodeError, KeyError, OSError) as error:
        raise ValueError("文件无法读取，请检查 XLSX 或 UTF-8 CSV 格式") from error


def extract(filename, content):
    sheets, skipped = [], []
    cells = 0
    for name, rows in visible(filename, content):
        lines = []
        for number, row in enumerate(rows, 1):
            cells += len(row)
            if number > MAX_ROWS + 1 or len(row) > MAX_COLUMNS or cells > 12_000_000:
                raise ValueError(f"《{name}》超出单表 {MAX_ROWS:,} 行、{MAX_COLUMNS} 列或文件 1200 万单元格限制")
            if any(label(v) for v in row):
                lines.append((number, [clean(v) for v in row]))
        if not lines:
            skipped.append(name)
            continue
        # Stop at the first multi-column heading. Looking for the densest row can
        # accidentally send a student's first data row when headings span columns.
        first = next((i for i, (_, row) in enumerate(lines[:12])
                      if sum(bool(label(v)) for v in row) >= 2), 0)
        header, values = lines[first]
        records = [row for _, row in lines[first+1:]]
        width = max(len(row) for _, row in lines[first:])
        headers = list(map(label, values)) + [""] * (width-len(values))
        context = " ".join([filename, name, *(label(v) for _, r in lines[:first] for v in r)])
        dates = re.findall(r"(?<!\d)(20\d\d)[年./-](0?[1-9]|1[0-2])(?!\d)", context)
        months = sorted({f"{year}-{int(month):02d}" for year, month in dates})
        sheets.append(dict(name=name, header=header, headers=headers, records=records,
                           numbers=[n for n, _ in lines[first+1:]], months=months,
                           preamble=lines[:first]))
    if not sheets:
        raise ValueError("没有含内容的可见工作表")
    return sheets, skipped


def schema(sheets, private):
    result = []
    for index, sheet in enumerate(sheets):
        names = [v if v and len(v) <= 64 and not private.search(v)
                 and not re.search(r"\d{7,}|@|^[=+\-]|[\r\n]", v) else "" for v in sheet["headers"]]
        if any(re.fullmatch(r"\d{7,}", v) or "@" in v for v in sheet["headers"]):
            raise ValueError(f"《{sheet['name']}》首行疑似个人数据，请核对源文件表头")
        result.append(dict(index=index, headers=names, months=sheet["months"], count=len(sheet["records"])))
    return result


def links(sheets):
    """Require a unique lookup column and full key coverage. Never join on row order."""
    columns = {}
    for i, sheet in enumerate(sheets):
        for name, values in zip(sheet["headers"], zip_longest(*sheet["records"])):
            if not name or sheet["headers"].count(name) != 1:
                continue
            counts = Counter(map(label, values))
            if counts and "" not in counts:
                columns.setdefault(name, []).append((i, counts))
    result = [[] for _ in sheets]
    for name, options in columns.items():
        for i, values in options:
            matches = [j for j, lookup in options if i != j and len(lookup) >= 2 and max(lookup.values()) == 1
                       and values.keys() <= lookup.keys()]
            if len(matches) == 1:
                result[i].append(dict(field=name, target=sheets[matches[0]]["name"]))
    return result
