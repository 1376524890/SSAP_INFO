"""Versioned teacher tables and deterministic, shareable-by-reference results."""
import csv
from datetime import date
from decimal import Decimal
import re
from hashlib import sha256
from contextlib import contextmanager
from io import BytesIO, StringIO
from pathlib import PurePath
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.types.json import Jsonb

import campus.operations as campus_operations
from campus.files import MAX_FILE, check_office_size
from campus.store import today

MAX_ROWS = 20000
MAX_COLUMNS = 80
FIELDS = {"roster": ("student_id",), "activities": ("activity_id", "category"),
          "registrations": ("activity_id", "student_id"), "attendance": ("activity_id", "student_id"),
          "scholarships": ("award_name", "review_status", "award_level", "amount")}
OPTIONAL_FIELDS = {"roster": ("grade", "major", "class_name"), "scholarships": ("student_id", "application_level", "department")}
FIELD_LABELS = {
    "student_id": "学号", "activity_id": "活动编号", "category": "活动类别", "grade": "年级",
    "major": "专业名称", "class_name": "班级", "award_name": "奖学金名称", "review_status": "审核状态",
    "award_level": "评定等级", "application_level": "申请等级", "amount": "金额", "department": "学院",
}
KIND_LABELS = {"roster": "学生名册", "activities": "活动清单", "registrations": "报名明细",
               "attendance": "签到明细", "scholarships": "奖学金评定"}
REVIEW_STATES = ("草稿", "待辅导员审核", "待学院审核", "待学校审核", "审核中", "已通过", "未通过", "已退回")
SCHOLARSHIP_METRICS = ("scholarship_records", "scholarship_amount", "scholarship_approved_records",
                       "scholarship_approved_amount", "scholarship_students")
# Browser and API both treat these columns as out of scope, even if selected manually.
PRIVATE_HEADER = re.compile(r"姓\s*名|证件|身份证|电话|手机|住址|地址|邮政|寝室|宿舍|邮箱|银行卡|银行账号|准考证|考生号|报到号|出生|政治面貌|民族|国籍")
METRICS = {
    "students": ("学生人数", ("roster",), "本月名册中的去重学生编号"),
    "activities": ("活动场次", ("activities",), "活动表中的去重活动编号"),
    "registrations": ("报名人次", ("registrations",), "按活动编号与学生编号去重"),
    "attendance": ("到场人次", ("attendance",), "按活动编号与学生编号去重"),
    "attendance_rate": ("到场率", ("registrations", "attendance"), "已报名且到场人次 ÷ 报名人次"),
    "scholarship_records": ("奖学金记录数", ("scholarships",), "按来源表中符合筛选条件的业务行计数"),
    "scholarship_amount": ("奖学金记录金额", ("scholarships",), "符合筛选条件的表内金额合计（元）"),
    "scholarship_approved_records": ("审核通过记录数", ("scholarships",), "审核状态为已通过的业务行数量"),
    "scholarship_approved_amount": ("审核通过记录金额", ("scholarships",), "仅汇总已通过记录的表内金额（元）"),
    "scholarship_students": ("获奖人数", ("scholarships",), "对已通过、评定等级明确且金额大于零的记录，按学生编号去重"),

}
MONTH = r"20[0-9]{2}-(0[1-9]|1[0-2])"


def month_date(month):
    return date.fromisoformat(month + "-01") if month else None


def identifier(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("编号须为文本或整数")
    name = str(value).strip()
    if not name or len(name) > 160:
        raise ValueError("编号缺失或超过 160 个字符")
    return sha256(name.encode()).hexdigest()


def label(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("分类字段须为文本或整数")
    value = str(value).strip()
    if not value or len(value) > 80 or not value.isprintable():
        raise ValueError("分类字段缺失或无效")
    return value


def scholarship_amount(value):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", str(value).strip()):
        raise ValueError("金额须为非负数，最多两位小数")
    return str(Decimal(str(value).strip()).quantize(Decimal("0.01")))


def mapped_fields(columns, kind, mapping):
    allowed = set(FIELDS[kind]) | set(OPTIONAL_FIELDS.get(kind, ()))
    if (len(columns) > MAX_COLUMNS or not set(FIELDS[kind]) <= mapping.keys() <= allowed
            or len(set(mapping.values())) != len(mapping)
            or any(not name or columns.count(name) != 1 or PRIVATE_HEADER.search(name) for name in mapping.values())):
        raise ValueError("表头缺失、重复、包含受限字段或映射有误")
    return {field: columns.index(name) for field, name in mapping.items()}


def read_rows(lines, kind, mapping, department=None):
    header = next(lines, ())
    columns = [str(value).strip() if value is not None else "" for value in header]
    indexes = mapped_fields(columns, kind, mapping)
    # Where present, the source department is always checked against the signed-in scope.
    if kind in ("roster", "scholarships") and "学院" in columns:
        if columns.count("学院") != 1 or mapping.get("department", "学院") != "学院":
            raise ValueError("请使用唯一的学院列核验数据范围")
        indexes["department"] = columns.index("学院")
    imported = {}
    for line, row in enumerate(lines, 2):
        if line > MAX_ROWS + 1 or len(row) > MAX_COLUMNS:
            raise ValueError("表格超过 20000 行或 80 列")
        if not any(value is not None and str(value).strip() for value in row):
            continue
        if max(indexes.values()) >= len(row):
            raise ValueError(f"第 {line} 行缺少映射字段")
        values = {field: row[index] for field, index in indexes.items()}
        try:
            source_department = values.pop("department", None)
            if source_department and department is not None and label(source_department) != department:
                raise ValueError("记录中的学院与当前授权学院不符")
            if kind == "scholarships":
                record = {field: label(values[field]) for field in ("award_name", "review_status", "award_level")}
                if record["review_status"] not in REVIEW_STATES:
                    raise ValueError("审核状态无法识别")
                record["amount"] = scholarship_amount(values["amount"])
                for field in ("student_id", "application_level"):
                    if values.get(field) is not None and str(values[field]).strip():
                        record[field] = identifier(values[field]) if field == "student_id" else label(values[field])
                imported[str(line)] = record
                continue
            keys = [identifier(values[field]) for field in FIELDS[kind] if field != "category"]
            entry = label(values["category"]) if kind == "activities" else ""
            if kind == "roster":
                entry = {field: label(values[field]) for field in OPTIONAL_FIELDS["roster"]
                         if values.get(field) is not None and str(values[field]).strip()}
            key = "/".join(keys)
            if key in imported and imported[key] != entry:
                raise ValueError("同一编号的记录存在冲突")
            imported[key] = entry
        except ValueError as exc:
            raise ValueError(f"第 {line} 行：{exc}") from None
    if not imported:
        raise ValueError("表格只有表头或空白行，缺少业务记录")
    return imported


@contextmanager
def source_rows(filename, content, sheet):
    if not 0 < len(content) <= MAX_FILE:
        raise ValueError(f"文件须大于 0 且不超过 {MAX_FILE // 1024 // 1024} MiB")
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".csv":
        if sheet:
            raise ValueError("CSV 无须指定工作表")
        yield "CSV", csv.reader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        return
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
        yield target.title, rows()
    finally:
        book.close()


def describe(filename, content, sheet):
    with source_rows(filename, content, sheet) as (title, rows):
        columns = [str(value).strip() if value is not None else "" for value in next(rows, ())]
        if not any(columns) or len(columns) > MAX_COLUMNS:
            raise ValueError("表头为空或超过 80 列")
        available = [name for name in columns if name and len(name) <= 80 and name.isprintable()
                     and not PRIVATE_HEADER.search(name) and not re.search(r"\d{7,}", name)
                     and columns.count(name) == 1]
        if not available:
            raise ValueError("没有可供识别的唯一表头")
        if not any(any(value is not None and str(value).strip() for value in row) for row in rows):
            raise ValueError("表格只有表头或空白行，缺少业务记录")
    return title, available


def parse(filename, content, kind, mapping, sheet, department=None):
    with source_rows(filename, content, sheet) as (title, rows):
        return title, read_rows(rows, kind, mapping, department)


def preview_rows(kind, parsed):
    """Show at most five normalized rows without disclosing stored identifier digests."""
    from itertools import islice
    sample = []
    for entry in islice(parsed.values(), 5):
        if kind == "activities":
            sample.append({"activity_id": "已校验", "category": entry})
        elif kind == "roster":
            sample.append({"student_id": "已校验（脱敏）", **entry})
        elif kind == "scholarships":
            sample.append({k: "已校验（脱敏）" if k == "student_id" else v for k,v in entry.items()})
        else:
            sample.append({"activity_id": "已校验", "student_id": "已校验（脱敏）"})
    return sample


def link_catalog(db, scope, kind, month, version_id):
    department = scope["department"]
    source_key = "table-" + sha256(department.encode()).hexdigest()[:40]
    document = "table-" + sha256(f"{department}\n{kind}\n{month}".encode()).hexdigest()[:40]
    label = KIND_LABELS[kind]
    period = month or "期间未标注"
    db.execute("""
        INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
        VALUES (%s,'学院表格目录','人工补充','学院学工','',%s,'随结构化版本更新') ON CONFLICT DO NOTHING
    """, (source_key, department))
    definitions = "；".join(f"{metric}: {definition}" for metric, required, definition in METRICS.values()
                            if kind in required)
    body = (f"数据集：{label}。统计期间：{period}。平台表格版本：{version_id}。"
            f"支持口径：{definitions}。引用此目录时通过平台表格查询核验数值；此处仅收录口径与版本。")
    item = campus_operations.Material(document=document, source=source_key, version=str(version_id),
        title=f"{label} · {period}", category="学生信息" if kind == "roster" else "学工数据", keywords=[label, "表格统计"],
        publisher="学院学工", audience="本学院教师", audience_roles=["teacher"], department=department,
        body=body, effective_on=today())
    campus_operations.stage(db, item, review=True)
    catalog_id = db.execute("SELECT id FROM campus_versions WHERE document=%s AND version=%s",
                            (document, str(version_id))).fetchone()[0]
    db.execute("UPDATE campus_versions SET original_url=%s WHERE id=%s",
               (f"/api/staff/data/versions/{version_id}/reference", catalog_id))
    campus_operations.publish(db, document, str(version_id), str(scope["account_id"]))
    db.execute("UPDATE campus_data_versions SET catalog_id=%s WHERE id=%s", (catalog_id, version_id))
    return catalog_id


def publish(db, scope, kind, month, filename, content, sheet, mapping, rows, proposal_id=None):
    source = {"file": filename, "sheet": sheet, "mapping": mapping}
    fingerprint = sha256(content).hexdigest()
    if proposal_id:
        proposal = db.execute("""
            SELECT proposal,run_ref FROM campus_table_schema_runs
            WHERE id=%s AND account_id=%s AND department=%s AND fingerprint=%s AND sheet=%s
              AND created_at > now() - interval '1 day'
        """, (proposal_id, scope["account_id"], scope["department"], fingerprint, sheet)).fetchone()
        if not proposal:
            raise ValueError("识别记录已失效，或文件和工作表已变化，请重新识别")
        source["agent_run"] = proposal[1]
        source["mapping_changed"] = proposal[0] != {"kind": kind, "mapping": mapping}
    identity = "\n".join((scope["department"], kind, month))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (identity,))
    active = db.execute("""
        SELECT id,fingerprint,source FROM campus_data_versions
        WHERE department=%s AND kind=%s AND period IS NOT DISTINCT FROM %s AND NOT revoked ORDER BY id DESC LIMIT 1
    """, (scope["department"], kind, month_date(month))).fetchone()
    if active and active[1] == fingerprint and all(active[2].get(key) == source[key] for key in ("sheet", "mapping")):
        catalog_id = db.execute("SELECT catalog_id FROM campus_data_versions WHERE id=%s", (active[0],)).fetchone()[0]
        if catalog_id is None:
            catalog_id = link_catalog(db, scope, kind, month, active[0])
        return {"version": active[0], "rows": len(rows), "duplicate": True, "catalog_id": catalog_id}
    row = db.execute("""
        INSERT INTO campus_data_versions(department,kind,period,filename,fingerprint,source,entries,uploaded_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
    """, (scope["department"], kind, month_date(month), filename, fingerprint, Jsonb(source),
          Jsonb(rows), scope["account_id"])).fetchone()
    catalog_id = link_catalog(db, scope, kind, month, row[0])
    return {"version": row[0], "rows": len(rows), "duplicate": False, "catalog_id": catalog_id}


def mentioned_awards(db, scope, question, months):
    rows = db.execute("""
        SELECT DISTINCT entry.value->>'award_name'
        FROM (
            SELECT DISTINCT ON (period) entries FROM campus_data_versions
            WHERE department=%s AND kind='scholarships' AND NOT revoked
              AND (period=ANY(%s::date[]) OR (%s AND period IS NULL))
            ORDER BY period,id DESC
        ) current
        CROSS JOIN LATERAL jsonb_each(current.entries) entry
        WHERE strpos(%s, entry.value->>'award_name') > 0
    """, (scope["department"], [month_date(month) for month in months], not months, question)).fetchall()
    names = [row[0] for row in rows]
    return [name for name in names if not any(name != other and name in other for other in names)]


def scholarship_value(entries, metric, category, status, roster=None, major=""):
    records = [row for row in entries.values()
               if (not category or row["award_name"] == category) and (not status or row["review_status"] == status)]
    if metric in ("scholarship_approved_records", "scholarship_approved_amount", "scholarship_students"):
        records = [row for row in records if row["review_status"] == "已通过"]
    if metric == "scholarship_students":
        records = [row for row in records if Decimal(row["amount"]) > 0 and row["award_level"] != "不发放奖学金"]
    if major:
        ids = [row.get("student_id") for row in records]
        if any(key not in roster or not isinstance(roster[key], dict) or not roster[key].get("major") for key in ids):
            return None, "部分奖学金记录无法关联同月名册中的专业，无法核验该专业的统计"
        records = [row for row in records if roster[row["student_id"]]["major"] == major]
    if metric in ("scholarship_amount", "scholarship_approved_amount"):
        return float(sum(Decimal(row["amount"]) for row in records)), ""
    if metric == "scholarship_students":
        if any("student_id" not in row for row in records):
            return None, "有效获奖记录缺少可关联的学生编号，无法核验去重人数"
        return len({row["student_id"] for row in records}), ""
    return len(records), ""


def calculate(db, scope, metric, months, category, status="", major="", *, group_by="", protected=False):
    label, needed, definition = METRICS[metric]
    scholarship = metric in SCHOLARSHIP_METRICS
    if group_by and (group_by != "review_status" or not scholarship or status):
        raise HTTPException(422, "仅奖学金指标可按审核状态分组，分组时无需另选状态")
    if group_by and metric in ("scholarship_approved_records", "scholarship_approved_amount", "scholarship_students"):
        raise HTTPException(422, "该指标已限定审核通过，请使用记录数或记录金额做分组")
    if major:
        if not scholarship and metric != "students":
            raise HTTPException(422, "专业筛选适用于学生名册和奖学金")
        if scholarship:
            needed = (*needed, "roster")
        definition += "，限所选专业。奖学金按学生编号关联同一期间的名册" if scholarship else "，限所选专业"
    if status and not scholarship:
        raise HTTPException(422, "审核状态筛选仅适用于奖学金")
    if status and status != "已通过" and metric in (
            "scholarship_approved_records", "scholarship_approved_amount", "scholarship_students"):
        raise HTTPException(422, "该指标须按已通过状态计算")
    if category:
        if metric == "students":
            raise HTTPException(422, "名册人数不支持按活动类别筛选")
        if not scholarship:
            needed = tuple(dict.fromkeys((*needed, "activities")))
        definition += "，限所选类别"
    if status:
        definition += "，审核状态为" + status
    versions = db.execute("""
        SELECT DISTINCT ON (v.kind,v.period) v.id,v.kind,v.period,v.source,v.entries,v.catalog_id,
            EXISTS(SELECT 1 FROM campus_dify_index i WHERE i.version_id=v.catalog_id AND i.ready) AS indexed
        FROM campus_data_versions v
        WHERE v.department=%s AND (v.period=ANY(%s::date[]) OR (%s AND v.period IS NULL))
          AND v.kind=ANY(%s) AND NOT v.revoked
        ORDER BY v.kind,v.period,v.id DESC
    """, (scope["department"], [month_date(item) for item in months if item], "" in months, list(needed))).fetchall()
    selected = {(kind, day.strftime("%Y-%m") if day else ""): (version, source, rows)
                for version, kind, day, source, rows, _, _ in versions}
    periods = []
    for month in months:
        tables = {kind: selected[(kind, month)][2] for kind in needed if (kind, month) in selected}
        missing = [kind for kind in needed if kind not in tables or not tables[kind]]
        reason = ""
        groups = []
        numerator = denominator = value = None
        if not missing:
            if scholarship:
                value, reason = scholarship_value(tables["scholarships"], metric, category, status,
                                                  tables.get("roster"), major)
                if protected:
                    count, _ = scholarship_value(tables["scholarships"], "scholarship_students" if
                        metric == "scholarship_students" else "scholarship_approved_records" if
                        metric in ("scholarship_approved_amount", "scholarship_approved_records") else
                        "scholarship_records", category, status, tables.get("roster"), major)
                    if count is not None and 0 < count < 5:
                        value, reason = None, "样本少于五条，已隐藏"
                if group_by:
                    for state in REVIEW_STATES:
                        count, _ = scholarship_value(tables["scholarships"], "scholarship_records",
                                                      category, state, tables.get("roster"), major)
                        item, note = scholarship_value(tables["scholarships"], metric, category, state,
                                                       tables.get("roster"), major)
                        if count == 0:
                            continue
                        if protected and count is not None and count < 5:
                            item, note = None, "样本少于五条，已隐藏"
                        groups.append({"label": state, "value": item, "reason": note})
                    if any(group["value"] is None for group in groups) and protected:
                        value, reason = None, "分组含受保护样本，已隐藏总计"

            elif metric == "students" and major:
                roster = tables["roster"]
                if any(not isinstance(row, dict) or not row.get("major") for row in roster.values()):
                    reason = "名册欠缺专业字段，无法核验该专业的学生人数"
                else:
                    value = sum(row["major"] == major for row in roster.values())
            else:
                activity_ids = {key for key, group in tables.get("activities", {}).items() if group == category}
                def lookup(kind):
                    return {key for key in tables[kind] if not category or key.partition("/")[0] in activity_ids}
                if metric == "attendance_rate":
                    enrolled, attended = lookup("registrations"), lookup("attendance")
                    numerator, denominator = len(enrolled & attended), len(enrolled)
                    value = round(numerator / denominator, 8) if denominator else None
                else:
                    value = len(lookup(needed[0]))
        if month and scholarship and missing and "" not in months and db.execute("""
            SELECT 1 FROM campus_data_versions WHERE department=%s AND kind='scholarships'
            AND period IS NULL AND NOT revoked LIMIT 1
        """, (scope["department"],)).fetchone():
            reason = "已有奖学金表缺少统计期间，无法用于指定月份或跨期比较"
        if protected and not scholarship:
            count = denominator if denominator is not None else value
            if count is not None and 0 < count < 5:
                value = numerator = denominator = None
                reason = "样本少于五条，已隐藏"
        periods.append({"month": month, "value": value, "numerator": numerator, "denominator": denominator,
                        "missing": missing, "reason": reason, "groups": groups})
    covered = sum(row["value"] is not None for row in periods)
    comparison = periods[-1]["value"] - periods[0]["value"] if covered == len(periods) and len(periods) > 1 and all(months) else None
    result = {"metric": metric, "label": label, "definition": definition, "category": category, "periods": periods,
              "comparison": round(comparison, 8) if comparison is not None else None,
              "coverage": covered, "department": scope["department"], "major": major,
              "unit": "比例" if metric == "attendance_rate" else "元" if metric.endswith("_amount") else
                      "人" if metric in ("students", "scholarship_students") else "条",
              "group_by": group_by, "review_status": status, "definition_version": 1,
              "sources": [dict(source, version=version, month=day.strftime("%Y-%m") if day else "",
                               kind=kind, catalog_id=catalog_id, indexed=indexed,
                               reference_url=f"/api/staff/data/versions/{version}/reference")
                          for version, kind, day, source, _, catalog_id, indexed in versions]}
    result_id = uuid4()
    db.execute("""
        INSERT INTO campus_analysis_results(id,account_id,department,version_ids,result)
        VALUES (%s,%s,%s,%s,%s)
    """, (result_id, scope["account_id"], scope["department"], [row[0] for row in versions], Jsonb(result)))
    return dict(result, id=str(result_id))


def describe_result(result):
    """Render a verified result with the same values used in its chart and Excel."""
    unit = result["unit"]
    periods = []
    for row in result["periods"]:
        month = row["month"] or "期间未标注"
        value = row["value"]
        if value is None:
            periods.append(f'{month}，{row["reason"] or "缺少数据或分母"}')
        elif unit == "比例":
            periods.append(f'{month}到场率为 {value:.2%}（{row["numerator"]}/{row["denominator"]}）')
        else:
            periods.append(f"{month}为 {value:g} {unit}")
    text = f'{result["label"]}。' + "；".join(periods) + f'。统计口径为{result["definition"]}。'
    difference = result["comparison"]
    if difference is not None:
        direction = "增加" if difference > 0 else "减少" if difference < 0 else "持平"
        text += f"首期至末期{direction}。"
    return text


def reference(db, scope, version_id):
    row = db.execute("""
        SELECT v.kind,v.period,v.source,v.catalog_id,c.body,
               EXISTS(SELECT 1 FROM campus_dify_index i WHERE i.version_id=v.catalog_id AND i.ready)
        FROM campus_data_versions v LEFT JOIN campus_versions c ON c.id=v.catalog_id
        WHERE v.id=%s AND v.department=%s AND NOT v.revoked
    """, (version_id, scope["department"])).fetchone()
    if not row:
        raise HTTPException(404, "数据版本不可查看")
    kind, period, source, catalog_id, body, indexed = row
    return dict(source, version=version_id, kind=kind, period=period.strftime("%Y-%m") if period else None,
                catalog_id=catalog_id, catalog_text=body, indexed=indexed)


def revoke(db, scope, version_id):
    owner = (version_id, scope["department"], scope["account_id"])
    target = db.execute("""
        SELECT kind,period FROM campus_data_versions
        WHERE id=%s AND department=%s AND uploaded_by=%s AND NOT revoked
    """, owner).fetchone()
    if not target:
        raise HTTPException(404, "数据版本不可撤回")
    kind, period = target
    identity = "\n".join((scope["department"], kind, period.strftime("%Y-%m") if period else ""))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (identity,))
    row = db.execute("""
        UPDATE campus_data_versions SET revoked=true
        WHERE id=%s AND department=%s AND uploaded_by=%s AND NOT revoked RETURNING catalog_id
    """, owner).fetchone()
    if not row:
        raise HTTPException(404, "数据版本不可撤回")
    if row[0] is None:
        return
    document, state = db.execute("SELECT document,state FROM campus_versions WHERE id=%s FOR UPDATE",
                                 (row[0],)).fetchone()
    db.execute("UPDATE campus_versions SET state='withdrawn' WHERE id=%s", (row[0],))
    if state == "published":
        previous = db.execute("""
            SELECT catalog_id FROM campus_data_versions
            WHERE department=%s AND kind=%s AND period IS NOT DISTINCT FROM %s AND NOT revoked
            ORDER BY id DESC LIMIT 1
        """, (scope["department"], kind, period)).fetchone()
        if previous and previous[0]:
            campus_operations.activate_version(db, document, previous[0])
    db.execute("UPDATE campus_dify_index SET next_attempt=now() WHERE version_id=%s", (row[0],))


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
    totals.append(["口径版本", result.get("definition_version", 1)])
    totals.append(["单位", result.get("unit", "")])
    metrics = book.create_sheet("指标数据")
    metrics.append(["月份", "指标值", "分子", "分母", "缺失数据", "核验说明"])
    percentage = result["metric"] == "attendance_rate"
    if percentage:
        totals["B5"].number_format = "0.00%"
    for period in result["periods"]:
        metrics.append([month_date(period["month"]) or "期间未标注", period["value"], period["numerator"], period["denominator"],
                        "、".join(period["missing"]), period.get("reason", "")])
        metrics.cell(metrics.max_row, 1).number_format = "yyyy-mm"
        if percentage:
            metrics.cell(metrics.max_row, 2).number_format = "0.00%"
    if result["coverage"]:
        chart = BarChart()
        chart.title = result["label"]
        chart.add_data(Reference(metrics, min_col=2, min_row=1, max_row=metrics.max_row), titles_from_data=True)
        chart.set_categories(Reference(metrics, min_col=1, min_row=2, max_row=metrics.max_row))
        totals.add_chart(chart, "A8")
    if result.get("group_by"):
        groups = book.create_sheet("分组")
        groups.append(["月份", "分组", "指标值", "缺失原因"])
        for period in result["periods"]:
            for row in period.get("groups", []):
                groups.append([period["month"] or "期间未标注", row["label"], row["value"], row["reason"]])
    sources = book.create_sheet("口径与来源")
    sources.append(["版本编号", "统计月份", "资料类型", "文件", "工作表", "知识库目录编号"])
    for source in result["sources"]:
        sources.append([source[key] for key in ("version", "month", "kind", "file", "sheet")] + [source.get("catalog_id")])
    for sheet in book:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    data = BytesIO()
    book.save(data)
    return data.getvalue()
