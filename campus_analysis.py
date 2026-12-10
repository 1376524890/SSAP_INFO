"""Versioned teacher tables and deterministic, shareable-by-reference results."""
import csv
from datetime import date
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import PurePath
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.types.json import Jsonb

from campus_files import MAX_FILE, check_office_size

MAX_ROWS = 20000
MAX_COLUMNS = 80
FIELDS = {"roster": ("student_id",), "activities": ("activity_id", "category"),
          "registrations": ("activity_id", "student_id"), "attendance": ("activity_id", "student_id")}
METRICS = {
    "students": ("学生人数", ("roster",), "本月名册中的去重学生编号"),
    "activities": ("活动场次", ("activities",), "活动表中的去重活动编号"),
    "registrations": ("报名人次", ("registrations",), "按活动编号与学生编号去重"),
    "attendance": ("到场人次", ("attendance",), "按活动编号与学生编号去重"),
    "attendance_rate": ("到场率", ("registrations", "attendance"), "已报名且到场人次 ÷ 报名人次"),
}
MONTH = r"20[0-9]{2}-(0[1-9]|1[0-2])"


def month_date(month):
    return date.fromisoformat(month + "-01")


def identifier(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("编号须为文本或整数")
    name = str(value).strip()
    if not name or len(name) > 160:
        raise ValueError("编号缺失或超过 160 个字符")
    return sha256(name.encode()).hexdigest()


def read_rows(lines, kind, mapping):
    header = next(lines, ())
    columns = [str(value).strip() if value is not None else "" for value in header]
    if (len(columns) > MAX_COLUMNS or set(mapping) != set(FIELDS[kind])
            or any(columns.count(name) != 1 for name in mapping.values())
            or len(set(mapping.values())) != len(mapping)):
        raise ValueError("表头缺失、重复或映射有误")
    indexes = [columns.index(mapping[field]) for field in FIELDS[kind]]
    imported = {}
    for line, row in enumerate(lines, 2):
        if line > MAX_ROWS + 1 or len(row) > MAX_COLUMNS:
            raise ValueError("表格超过 20000 行或 80 列")
        if not any(value is not None and value != "" for value in row):
            continue
        if max(indexes) >= len(row):
            raise ValueError(f"第 {line} 行缺少映射字段")
        values = [row[index] for index in indexes]
        try:
            keys = [identifier(value) for field, value in zip(FIELDS[kind], values) if field != "category"]
        except ValueError as exc:
            raise ValueError(f"第 {line} 行：{exc}") from None
        category = ""
        if kind == "activities":
            category = values[1].strip() if isinstance(values[1], str) else ""
            if not category or len(category) > 80 or not category.isprintable():
                raise ValueError(f"第 {line} 行活动类别缺失或无效")
        key = "/".join(keys)
        if key in imported and imported[key] != category:
            raise ValueError(f"第 {line} 行同一活动的类别存在冲突")
        imported[key] = category
    return imported


def parse(filename, content, kind, mapping, sheet):
    if not 0 < len(content) <= MAX_FILE:
        raise ValueError("文件须大于 0 且不超过 8 MiB")
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".csv":
        if sheet:
            raise ValueError("CSV 无须指定工作表")
        return "CSV", read_rows(csv.reader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True),
                                kind, mapping)
    if suffix != ".xlsx":
        raise ValueError("须上传 XLSX 或 UTF-8 CSV")
    data = BytesIO(content)
    check_office_size(data)
    book = load_workbook(data, read_only=True, data_only=False, keep_links=False)
    try:
        sheets = [item for item in book.worksheets if item.sheet_state == "visible"]
        target = next((item for item in sheets if item.title == sheet), None) if sheet else (
            sheets[0] if len(sheets) == 1 else None)
        if target is None:
            raise ValueError("请准确指定需要导入的可见工作表")
        if (target.max_column or 0) > MAX_COLUMNS or (target.max_row or 0) > MAX_ROWS + 1:
            raise ValueError("工作表超过 20000 行或 80 列")
        def rows():
            for index, row in enumerate(target.iter_rows(), 1):
                if any(cell.data_type in ("f", "e") for cell in row):
                    raise ValueError(f"第 {index} 行含公式或单元格错误，请提供原始数值")
                yield [cell.value for cell in row]
        return target.title, read_rows(rows(), kind, mapping)
    finally:
        book.close()


def publish(db, scope, kind, month, filename, content, sheet, mapping, rows):
    source = {"file": filename, "sheet": sheet, "mapping": mapping}
    fingerprint = sha256(content).hexdigest()
    identity = "\n".join((scope["department"], kind, month))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (identity,))
    active = db.execute("""
        SELECT id,fingerprint,source FROM campus_data_versions
        WHERE department=%s AND kind=%s AND period=%s AND NOT revoked ORDER BY id DESC LIMIT 1
    """, (scope["department"], kind, month_date(month))).fetchone()
    if active and active[1] == fingerprint and all(active[2].get(key) == source[key] for key in ("sheet", "mapping")):
        return {"version": active[0], "rows": len(rows), "duplicate": True}
    row = db.execute("""
        INSERT INTO campus_data_versions(department,kind,period,filename,fingerprint,source,entries,uploaded_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
    """, (scope["department"], kind, month_date(month), filename, fingerprint, Jsonb(source),
          Jsonb(rows), scope["account_id"])).fetchone()
    return {"version": row[0], "rows": len(rows), "duplicate": False}


def calculate(db, scope, metric, months, category):
    label, needed, definition = METRICS[metric]
    if category:
        if metric == "students":
            raise HTTPException(422, "名册人数不支持按活动类别筛选")
        needed = tuple(dict.fromkeys((*needed, "activities")))
        definition += "，限所选活动类别"
    versions = db.execute("""
        SELECT DISTINCT ON (kind,period) id,kind,period,source,entries
        FROM campus_data_versions WHERE department=%s AND period=ANY(%s) AND kind=ANY(%s) AND NOT revoked
        ORDER BY kind,period,id DESC
    """, (scope["department"], [month_date(item) for item in months], list(needed))).fetchall()
    selected = {(kind, day.strftime("%Y-%m")): (version, source, rows)
                for version, kind, day, source, rows in versions}
    periods = []
    for month in months:
        tables = {kind: selected[(kind, month)][2] for kind in needed if (kind, month) in selected}
        missing = [kind for kind in needed if kind not in tables]
        numerator = denominator = value = None
        if not missing:
            lookup = lambda kind: set(tables[kind])
            if category:
                activity_ids = {key for key, group in tables["activities"].items() if group == category}
                lookup = lambda kind: {key for key in tables[kind] if key.split("/", 1)[0] in activity_ids}
            if metric == "attendance_rate":
                enrolled, attended = lookup("registrations"), lookup("attendance")
                numerator, denominator = len(enrolled & attended), len(enrolled)
                value = round(numerator / denominator, 8) if denominator else None
            else:
                value = len(lookup(needed[0]))
        periods.append({"month": month, "value": value, "numerator": numerator, "denominator": denominator,
                        "missing": missing})
    covered = sum(row["value"] is not None for row in periods)
    comparison = periods[-1]["value"] - periods[0]["value"] if covered == len(periods) and len(periods) > 1 else None
    result = {"metric": metric, "label": label, "definition": definition, "category": category, "periods": periods,
              "comparison": round(comparison, 8) if comparison is not None else None,
              "coverage": covered, "department": scope["department"],
              "sources": [dict(source, version=version, month=day.strftime("%Y-%m"), kind=kind)
                          for version, kind, day, source, _ in versions]}
    result_id = uuid4()
    db.execute("""
        INSERT INTO campus_analysis_results(id,account_id,department,version_ids,result)
        VALUES (%s,%s,%s,%s,%s)
    """, (result_id, scope["account_id"], scope["department"], [row[0] for row in versions], Jsonb(result)))
    return dict(result, id=str(result_id))


def result(db, scope, result_id):
    row = db.execute("""
        SELECT result FROM campus_analysis_results r WHERE r.id=%s AND r.account_id=%s AND r.department=%s
          AND NOT EXISTS (SELECT 1 FROM campus_data_versions v WHERE v.id=ANY(r.version_ids) AND v.revoked)
    """, (result_id, scope["account_id"], scope["department"])).fetchone()
    if row is None:
        raise HTTPException(404, "分析结果不可查看")
    return dict(row[0], id=str(result_id))


def excel(result):
    book = Workbook()
    totals = book.active
    totals.title = "汇总"
    totals.append(["指标", result["label"]])
    totals.append(["学院", result["department"]])
    totals.append(["口径", result["definition"]])
    totals.append(["有效期间数", result["coverage"]])
    totals.append(["末期与首期差值", result["comparison"]])
    metrics = book.create_sheet("指标数据")
    metrics.append(["月份", "指标值", "分子", "分母", "缺失数据"])
    percentage = result["metric"] == "attendance_rate"
    if percentage:
        totals["B5"].number_format = "0.00%"
    for period in result["periods"]:
        metrics.append([month_date(period["month"]), period["value"], period["numerator"], period["denominator"],
                        "、".join(period["missing"])])
        metrics.cell(metrics.max_row, 1).number_format = "yyyy-mm"
        if percentage:
            metrics.cell(metrics.max_row, 2).number_format = "0.00%"
    if result["coverage"]:
        chart = BarChart()
        chart.title = result["label"]
        chart.add_data(Reference(metrics, min_col=2, min_row=1, max_row=metrics.max_row), titles_from_data=True)
        chart.set_categories(Reference(metrics, min_col=1, min_row=2, max_row=metrics.max_row))
        totals.add_chart(chart, "A8")
    sources = book.create_sheet("口径与来源")
    sources.append(["版本编号", "统计月份", "资料类型", "文件", "工作表"])
    for source in result["sources"]:
        sources.append([source[key] for key in ("version", "month", "kind", "file", "sheet")])
    for sheet in book:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    data = BytesIO()
    book.save(data)
    return data.getvalue()
