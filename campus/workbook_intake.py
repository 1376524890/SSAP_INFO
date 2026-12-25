"""Review an entire workbook atomically. The searchable material is a catalog only."""
from collections import Counter
from hashlib import sha256
import json
import os
import re

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import ValidationError

import campus.analysis as analysis
import campus.intake as intake
import campus.material_review as review
import campus.operations as operations
import campus.store as campus_store
import campus.workbook as workbook


def classify(sheets, types):
    key = os.getenv("DIFY_TABLE_SCHEMA_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "表格识别工作流尚未部署")
    batches = []
    try:
        schemas = workbook.schema(sheets, analysis.PRIVATE_HEADER)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    for sheet in schemas:
        if not batches or len(batches[-1]["sheets"]) >= 8 or len(json.dumps(
                batches[-1], ensure_ascii=False)) + len(json.dumps(sheet, ensure_ascii=False)) > 11990:
            batches.append(dict(mode="workbook", types=types, sheets=[]))
        batches[-1]["sheets"].append(sheet)
    proposals, runs = {}, []
    for batch in batches:
        try:
            result, run = intake.run_workflow(batch, api_key=key, schema_only=True)
            items = workbook.Proposal.model_validate(result).sheets
        except intake.IntakeTimedOut:
            raise HTTPException(504, "表格识别超时，请重新提交该文件") from None
        except (ValidationError, intake.IntakeRejected, intake.IntakeUnavailable):
            raise HTTPException(502, "表格识别结果无效，请核对已部署的工作流") from None
        if sorted(p.index for p in items) != [s["index"] for s in batch["sheets"]]:
            raise HTTPException(502, "工作流遗漏或重复识别了工作表")
        runs.append(run)
        proposals.update({p.index: p for p in items})
    return proposals, runs


def describe(sheets, proposals, department):
    descriptors = []
    for i, links in enumerate(workbook.links(sheets)):
        sheet, p = sheets[i], proposals[i]
        if p.kind not in {*analysis.FIELDS, "general"} or (p.kind == "general" and p.mapping):
            raise HTTPException(502, "表格分类结果与工作流约定不符")
        month = sheet["months"][0] if len(sheet["months"]) == 1 else ""
        if p.kind == "roster" and any(re.search(r"座位|考场|场次|成绩|获奖|论文|签到|报名", h)
                                      for h in sheet["headers"]):
            raise HTTPException(502, "业务明细与名册分类冲突，已停止写入")
        if p.kind != "general":
            try:
                filtered = workbook.schema([sheet], analysis.PRIVATE_HEADER)[0]["headers"]
                analysis.mapped_fields(filtered, p.kind, p.mapping)
                analysis.mapped_fields(sheet["headers"], p.kind, p.mapping)
            except ValueError as exc:
                raise HTTPException(502, f"《{sheet['name']}》{exc}") from None
        if p.month and p.month != month:
            raise HTTPException(502, "工作流返回了未经证实的统计月份")
        headers = sheet["headers"]
        supported = p.kind != "general" and (month or p.kind == "scholarships")
        warning = ""
        if p.kind != "general" and not supported:
            warning = "统计期间不明确，保留原表，不替换月度统计"
        if supported:
            try:
                analysis.read_rows(iter([headers, *sheet["records"]]), p.kind, p.mapping, department)
            except ValueError as exc:
                raise HTTPException(422, f"《{sheet['name']}》{exc}") from None
        descriptors.append(dict(name=sheet["name"], header=sheet["header"], headers=headers,
                                count=len(sheet["records"]), purpose=p.purpose, note=p.note,
                                kind=p.kind, mapping=p.mapping, month=month, links=links,
                                fields={analysis.FIELD_LABELS[k]: v for k, v in p.mapping.items()},
                                statistics=bool(supported), warning=warning))
    counts = Counter((d["kind"], d["month"]) for d in descriptors if d["statistics"])
    for d in descriptors:
        if counts[d["kind"], d["month"]] > 1:
            d.update(statistics=False, warning="同一期间有多张同类表，分别归档，避免互相覆盖")
    return descriptors


def source_for(db, scope, source_id):
    account, college = scope["account_id"], scope["department"]
    review.grants(db, account)
    key = source_id or intake.default_source(db, account, department=college)
    source = review.registered_source(db, key, {"", college}, lock=True)
    if not db.execute("""SELECT 1 FROM material_review_grants WHERE account_id=%s
                          AND (department='' OR (department=%s AND position=''))""",
                      (account, college)).fetchone():
        raise HTTPException(403, "缺少所属学院的表格审核权限")
    return key, source


def duplicate(db, college, source, digest, document):
    existing = db.execute("""
        SELECT t.id,t.document,t.version FROM campus_workbooks w
        JOIN material_review_tickets t ON t.id=w.ticket_id
        WHERE w.department=%s AND w.fingerprint=%s AND t.source_id=%s
        AND t.status IN ('pending','approved') AND (%s='' OR t.document=%s)
        ORDER BY t.id DESC LIMIT 1
    """, (college, digest, source, document, document)).fetchone()
    if existing:
        return dict(ticket_id=str(existing[0]), document=existing[1], version=existing[2], created=False)


def file_ticket(db, scope, source_id, filename, content, document, version, sheets, skipped, descriptors, runs):
    college, account = scope["department"], scope["account_id"]
    key, source = source_for(db, scope, source_id)
    digest = sha256(content).hexdigest()
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
    repeat = duplicate(db, college, key, digest, document)
    if repeat:
        return repeat
    history = db.execute("""
        SELECT t.version,t.source_id,w.department,t.status FROM material_review_tickets t
        LEFT JOIN campus_workbooks w ON w.ticket_id=t.id WHERE t.document=%s ORDER BY t.id DESC
    """, (document,)).fetchall()
    if any(row[1:3] != (key, college) for row in history) or (not history and db.execute(
            "SELECT 1 FROM campus_documents WHERE key=%s", (document,)).fetchone()):
        raise HTTPException(409, "该资料编号已用于其他资料")
    if any(row[3] == "pending" for row in history):
        raise HTTPException(409, "同一资料已有待审核版本，请先处理已有工单")
    version = version or intake.next_version(campus_store.today().isoformat(), {r[0] for r in history})
    if any(r[0] == version for r in history):
        raise HTTPException(409, "该版本编号已使用")
    lines = []
    for i, d in enumerate(descriptors, 1):
        line = f"工作表 {i} · {d['purpose']} · {d['count']} 条记录"
        for link in d["links"]:
            target = next(j for j, other in enumerate(descriptors, 1) if other["name"] == link["target"])
            line += f" · 可关联工作表 {target}"
        lines.append(line)
    body = "\n".join(lines)
    summary = f"共 {len(sheets)} 张工作表，{sum(d['count'] for d in descriptors)} 条记录。"+body
    if len(body) > 50000:
        raise HTTPException(422, "表格目录过长，请分批上传")
    title = descriptors[0]["purpose"] + " · " + document[-8:]
    material = operations.Material(document=document, source=key, version=version, title=title,
        category="学生信息" if any(
            analysis.PRIVATE_HEADER.search(h) or "学号" in h for d in descriptors for h in d["headers"]
        ) else "工作资料", keywords=["表格目录"], publisher=source[2] or source[0], audience="本学院教师",
        audience_roles=["teacher"], department=college, body=body, effective_on=campus_store.today(),
        search_summary=summary[:400]).model_dump(mode="json")
    # Only a general, non-personal catalog is eligible for wider distribution.
    shareable = material["category"] != "学生信息" and not workbook.has_hidden_sheets(filename, content) and all(
        d["kind"] == "general" and not any(re.search("工号|成绩|学分|处分|获奖|名单|学籍|学号", h)
                                           for h in d["headers"]) for d in descriptors)
    evidence = dict(workbook=True, scope_locked=not shareable, review_department=college,
                    suggested_scope="school" if shareable and not source[4] else "college")
    ticket = db.execute("""
        INSERT INTO material_review_tickets(source_id,document,version,material,payload_hash,run_id,
            summary,quality_flags,version_note,is_synthetic,version_evidence,extraction_ok)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,false,%s,true) RETURNING id
    """, (key,document,version,Jsonb(material),digest,runs[0],summary[:400],
          [f"已跳过 {len(skipped)} 张空表"] if skipped else [],
          "上次提交版本 "+history[0][0] if history else "首次收录", Jsonb(evidence))).fetchone()[0]
    db.execute("""INSERT INTO campus_workbooks(ticket_id,department,uploaded_by,filename,fingerprint,
                  original,skipped,run_refs) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
               (ticket,college,account,filename,digest,content,skipped,runs))
    for i, (descriptor, data) in enumerate(zip(descriptors, sheets, strict=True)):
        db.execute("""INSERT INTO campus_workbook_sheets(ticket_id,ordinal,descriptor,contents)
                      VALUES (%s,%s,%s,%s)""", (ticket,i,Jsonb(descriptor),Jsonb(data)))
    operations.audit(db, "material-review-submit", str(ticket), str(account))
    return dict(ticket_id=str(ticket), document=document, version=version, created=True)


def inspect(db, user, ticket_id):
    scope = campus_store.profile(db, user, insights=True)
    book = db.execute("""SELECT filename,skipped FROM campus_workbooks
                         WHERE ticket_id=%s AND department=%s""", (ticket_id, scope["department"])).fetchone()
    if not book:
        raise HTTPException(403, "仅可审核当前所属学院的表格")
    sheets = db.execute("""SELECT descriptor FROM campus_workbook_sheets
                           WHERE ticket_id=%s ORDER BY ordinal""", (ticket_id,)).fetchall()
    return dict(filename=book[0], skipped=book[1], sheets=[row[0] for row in sheets])


def approve(db, scope, ticket_id):
    filename, content = db.execute("""SELECT filename,original FROM campus_workbooks
                                     WHERE ticket_id=%s AND department=%s""",
                                   (ticket_id, scope["department"])).fetchone()
    sheets = db.execute("""
        SELECT ordinal,descriptor,contents->'records' FROM campus_workbook_sheets
        WHERE ticket_id=%s AND descriptor->>'statistics'='true'
        ORDER BY descriptor->>'kind', descriptor->>'month'
    """, (ticket_id,)).fetchall()
    for index, d, records in sheets:
        rows = analysis.read_rows(iter([d["headers"], *records]), d["kind"], d["mapping"], scope["department"])
        receipt = analysis.publish(db, scope, d["kind"], d["month"], filename, bytes(content),
                                   d["name"], d["mapping"], rows)
        db.execute("""UPDATE campus_workbook_sheets SET data_version_id=%s
                      WHERE ticket_id=%s AND ordinal=%s""", (receipt["version"],ticket_id,index))
