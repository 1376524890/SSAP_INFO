"""Account-backed profiles and authorized academic records. No personal embeddings."""

import json
import logging
import os
import re
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import HTTPException
from psycopg.types.json import Jsonb

import campus.analysis as campus_analysis
import campus.files as campus_files
import campus.intake as campus_intake
import campus.operations as campus_operations
import campus.portrait as campus_portrait

LABELS = {
    "login": "账号",
    "name": "姓名",
    "department": "学院或部门",
    "grade": "年级",
    "major": "专业",
    "class_name": "班级",
    "committee": "班委职务",
    "is_committee": "是否班委",
    "work": "学生工作",
    "staff_title": "岗位说明",
    "phone": "电话",
    "email": "邮箱",
    "term": "学期",
    "field": "类别",
    "item": "项目",
    "value": "结果",
}
ROLE_LABELS = {"student": "学生", "teacher": "教师", "admin": "管理员"}
# What the single-account form and the roster both may fill in; these live in accounts.info.
PROFILE_FIELDS = ("grade", "major", "class_name", "work", "is_committee", "committee", "staff_title", "phone", "email")
KINDS = {"credits": "学分", "courses": "选课", "grades": "成绩", "awards": "获奖", "discipline": "处分"}
# Record kinds of the student record intake (2026-12-17). Development records are granted like the
# five above; the restricted business fields are granted field by field and are not shown to the
# student. 「联系方式」 is granted per class like a record kind.
MORE_KINDS = {"competitions": "竞赛", "research": "科研", "student_work": "学生工作", "practice": "实习实践",
              "hardship": "困难认定", "funding": "资助申请与审核", "disbursement": "实际发放", "contact": "联系方式",
              "activities": "活动安排", "roster": "名册"}
ALL_KINDS = {**KINDS, **MORE_KINDS}
RESTRICTED = ("hardship", "funding", "disbursement")
logger = logging.getLogger(__name__)
# What the question router may choose from: the catalogue it is shown beside the question text.
ROUTER_CATALOG = json.dumps({
    "records": {key: label for key, label in MORE_KINDS.items() if key != "activities"}
                | {"credits": "学分", "courses": "选课", "grades": "成绩", "awards": "获奖", "discipline": "处分"},
    "activities": "时效性活动安排：考场、考试时间地点、重修或上课时间地点、讲座、活动日程",
    # The platform's own metric table: a new metric is one line in campus_analysis.METRICS.
    "statistics": {key: {"label": label, "definition": definition} for key, (label, _, definition) in campus_analysis.METRICS.items()},
    "library": "知识库：政策、规定、通知、办事指引、流程、材料、公开资料",
}, ensure_ascii=False)
PROFILE_ORDER = ["roster", "contact", *(key for key in ALL_KINDS if key not in ("roster", "contact"))]
# Extended fields stay out of model context. Authorized lookup uses ssap_roster_of.
ROSTER_FIELDS = {
    "sex": "性别", "campus": "所在校区", "major_code": "专业代码", "class_code": "班号",
    "program_duration": "学制", "admission_college": "招生学院", "admission_major": "招生专业",
    "admission_year": "招生年度", "admission_subject": "招生科类", "student_category": "学生类别",
    "training_level": "培养层次", "training_mode": "培养方式", "birth_date": "出生日期",
    "enrollment_date": "入学日期", "ethnicity": "民族", "political_status": "政治面貌",
    "origin": "生源地", "student_tag": "学生标记", "expected_graduation_date": "预计毕业日期",
    "admission_method": "入学方式", "foreign_language": "外语类别", "high_school": "毕业中学",
    "qq": "QQ号码", "candidate_source": "考生来源",
}
ROSTER_DATES = {"birth_date", "enrollment_date", "expected_graduation_date"}
ROSTER_CODES = {"major_code", "class_code", "qq"}
PRIVATE_PREVIEW_FIELDS = ROSTER_FIELDS.keys() | {"phone", "email"}
IMPORT_MAX_ROWS = 5000
IMPORT_MAX_BYTES = 20 * 1024 * 1024
PREVIEW_ROWS = 100

COLUMNS = {"login": "学号", "term": "学期", "field": "类别", "item": "项目", "value": "结果"}
# One growth-record workbook: raised from 1,000 rows and 5 MB on 2026-12-17.
MAX_RECORDS = 20000


def receipt(raw, rows, mapping):
    return sha256(raw + json.dumps([rows, mapping], sort_keys=True).encode()).hexdigest()


def batch(ctx, filename):
    key = uuid4()
    ctx[0].execute(
        "INSERT INTO campus_profile_batches(id,source,operator_login) VALUES(%s,%s,%s)",
        (key, filename or "Excel", ctx[1]["login"]),
    )
    campus_operations.audit(ctx[0], "profile-import", str(key), ctx[1]["login"])
    return key


def catalog(ctx, departments):
    """Publish the schema once per department through the normal indexing queue."""
    import campus.store as campus_store

    db = ctx[0]
    for department in sorted(departments):
        document = "profile-" + sha256(department.encode()).hexdigest()[:40]
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (document,))
        if db.execute(
            "SELECT 1 FROM campus_versions WHERE document=%s AND version='1'", (document,)
        ).fetchone():
            continue
        db.execute(
            """INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
            VALUES (%s,'档案字段目录','人工补充','学院学工','',%s,'字段变更时更新') ON CONFLICT DO NOTHING""",
            (document, department),
        )
        material = campus_operations.Material(
            document=document,
            source=document,
            version="1",
            title="学生档案字段与查询说明",
            category="学生信息",
            keywords=["个人档案", "成长记录"],
            publisher="学院学工",
            audience="本学院教师",
            audience_roles=["teacher"],
            department=department,
            body="基础档案包含年级、专业、班级和班委职务。成长记录按学期区分学分、选课、成绩、获奖和处分。"
            "教师须具备相应班级和字段授权，查询时请指定学号和类别。目录不证明具体记录存在。"
            "学分按已登记课程相加，记录缺失时无法核实，不能推断为零。",
            effective_on=campus_store.today(),
        )
        campus_operations.stage(db, material, review=True)
        campus_operations.publish(db, document, "1", ctx[1]["login"])


def import_accounts(ctx, records, columns, raw, filename, preview, confirmation, save):
    db = ctx[0]
    current = db.execute(
        """
        SELECT a.login,a.id,a.role,a.name,coalesce(c.department,''),a.info,coalesce(p.details,'{}'::jsonb) FROM accounts a
        LEFT JOIN campus_access c ON c.account_id=a.id
        LEFT JOIN campus_roster_profiles p ON p.person_id=a.id
        WHERE a.login=ANY(%s) ORDER BY a.id FOR UPDATE OF a
    """,
        ([r.login for r in records],),
    ).fetchall()
    existing = {login: data for login, *data in current}
    rows, updates, roster_updates = [], [], []
    for r in records:
        data = existing.get(r.login)
        changes = {}
        if data:
            _, role, name, department = data[:4]
            # A login is one person. A row that names another role, another person or another college is
            # refused as a whole; what the account never had (the name or the college of an account created
            # ahead of the roster) is filled in here, so the account is completed and not created twice.
            if role != r.role:
                raise HTTPException(409, f"{r.login} 已是{ROLE_LABELS[role]}账号，不能用{ROLE_LABELS[r.role]}身份重复建立，请核对学号或工号")
            if name and name != r.name:
                raise HTTPException(409, f"{r.login} 已登记为「{name}」，与本行的「{r.name}」不一致，请核对账号后单独修改")
            if department and department != r.department:
                raise HTTPException(409, f"{r.login} 已属于{department}，与本行的{r.department}不一致；学院变化请在账号编辑页修改")
            if not name:
                changes["name"] = r.name
            if not department:
                changes["department"] = r.department
        info, stored_roster = data[-2:] if data else ({}, {})
        roster_changes = {k: v for k, v in r.roster.items() if stored_roster.get(k) != v}
        roster_updates.append(roster_changes)
        changes.update({
            k: v
            for k, v in r.model_dump(include=set(columns.values()) - {"login", "name", "department"}).items()
            if v and info.get(k) != v
        })
        updates.append(changes)
        if changes.get("is_committee") in ("否", "不是", "0", "无") and info.get("committee"):
            changes["committee"] = ""
        if changes.get("committee") and (r.is_committee or info.get("is_committee")) in (
            "否",
            "不是",
            "0",
            "无",
        ):
            raise HTTPException(409, f"{r.login} 已登记为非班委，请同时确认班委身份")
        rows.append(
            {
                "login": r.login,
                "name": r.name,
                "role": r.role,
                "department": r.department,
                "action": ("更新" if changes or roster_changes else "无变化") if data else "新建",
                "changes": [
                    f"{LABELS[k]} {info.get(k) or '空'} → {v}" for k, v in sorted(changes.items())
                ] + [
                    f"{ROSTER_FIELDS[k]} {stored_roster.get(k) or '空'} → {v}"
                    for k, v in sorted(roster_changes.items())
                ],
            }
        )
    token = receipt(raw, rows, columns)
    if preview:
        labels = LABELS | ROSTER_FIELDS
        private_labels = {labels[k] for k in PRIVATE_PREVIEW_FIELDS}
        return {
            "count": len(rows),
            "rows": [
                {**row, "changes": [
                    text.partition(" ")[0] + "（新增或更新）"
                    if text.partition(" ")[0] in private_labels else text
                    for text in row["changes"]
                ]}
                for row in rows[:PREVIEW_ROWS]
            ],
            "confirmation": token,
            "columns": [f"{key} → {labels.get(value, '忽略')}" for key, value in columns.items()],
        }
    if (existing or confirmation) and confirmation != token:
        raise HTTPException(409, "已有账号或预览内容变化，请重新预览并确认")
    if any(row["action"] != "无变化" for row in rows):
        key = batch(ctx, filename)
        for r, changes, roster_changes in zip(records, updates, roster_updates):
            completed = {}
            if r.login in existing:
                if not changes and not roster_changes:
                    continue
                uid = existing[r.login][0]
                # The name and the college are columns of their own, not keys of `info`.
                completed = {k: changes.pop(k) for k in ("name", "department") if k in changes}
                if "name" in completed:
                    db.execute("UPDATE accounts SET name=%s WHERE id=%s AND coalesce(name,'')=''",
                               (completed["name"], uid))
                if "department" in completed:
                    db.execute("""INSERT INTO campus_access(account_id,department) VALUES(%s,%s)
                                  ON CONFLICT(account_id) DO UPDATE SET department=excluded.department
                                  WHERE campus_access.department=''""", (uid, completed["department"]))
                if changes:
                    db.execute("UPDATE accounts SET info=info || %s WHERE id=%s", (Jsonb(changes), uid))
            else:
                uid = save(ctx, r)["id"]
                changes.update(name=r.name, department=r.department, login=r.login)
            if roster_changes:
                db.execute(
                    """INSERT INTO campus_roster_profiles(person_id,details) VALUES(%s,%s)
                    ON CONFLICT(person_id) DO UPDATE SET
                    details=campus_roster_profiles.details||excluded.details""",
                    (uid, Jsonb(roster_changes)),
                )
            db.execute("INSERT INTO campus_profile_changes VALUES(%s,%s,%s)",
                       (key, uid, [*changes, *completed, *roster_changes]))
    catalog(ctx, {r.department for r in records if r.role == "student"})
    return {"count": len(rows)}


def record_mapping(filename, raw, supplied, recognize):
    _, headers = campus_analysis.describe(filename, raw, "")
    if recognize:
        key = os.getenv("DIFY_TABLE_SCHEMA_KEY")
        if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
            raise HTTPException(503, "信息 Agent 尚未部署")
        schema = {
            "headers": headers,
            "types": {"student_records": {"name": "学生成长记录", "required": COLUMNS, "optional": {}}},
        }
        try:
            proposal, _ = campus_intake.run_workflow(schema, api_key=key, schema_only=True)
        except (
            campus_intake.IntakeUnavailable,
            campus_intake.IntakeRejected,
            campus_intake.IntakeTimedOut,
        ) as exc:
            raise HTTPException(502, "信息 Agent 识别失败") from exc
        if not isinstance(proposal, dict) or proposal.get("kind") != "student_records":
            raise ValueError("未识别为学生成长记录")
        mapping = proposal.get("mapping")
    else:
        mapping = json.loads(supplied) if supplied else COLUMNS
    if (
        not isinstance(mapping, dict)
        or mapping.keys() != COLUMNS.keys()
        or not all(isinstance(h, str) and h in headers for h in mapping.values())
        or len(set(mapping.values())) != len(COLUMNS)
    ):
        raise ValueError("请核对表头，应包含学号、学期、类别、项目、结果")
    return mapping


def parse_records(filename, raw, mapping):
    with campus_analysis.source_rows(filename, raw, "") as (_, lines):
        header = [str(v).strip() for v in next(lines)]
        indexes = [header.index(mapping[k]) for k in COLUMNS]
        seen = set()
        for n, line in enumerate(lines, 2):
            if not any(v is not None and str(v).strip() for v in line):
                continue
            if len(seen) >= MAX_RECORDS or max(indexes) >= len(line) or not isinstance(line[indexes[0]], str):
                raise ValueError(f"第 {n} 行请检查文本学号和列数，每批最多 {MAX_RECORDS:,} 条")
            login, term, kind, item, value = [
                str(line[i]).strip() if line[i] is not None else "" for i in indexes
            ]
            if (
                not re.fullmatch(r"20\d\d-[12]", term)
                or kind not in KINDS.values()
                or not 0 < len(item) <= 100
                or not 0 < len(value) <= 300
            ):
                raise ValueError(f"第 {n} 行学期、类别、项目或结果无效")
            if kind == "学分" and re.search("总计|合计|小计|总学分|累计", item):
                raise ValueError(f"第 {n} 行请按课程登记学分，不能混入合计行")
            if kind == "学分" and not re.fullmatch(r"\d{1,3}(?:\.\d{1,2})?", value):
                raise ValueError(f"第 {n} 行学分须为非负数")
            field = next(k for k, v in KINDS.items() if v == kind)
            identity = (login, term, field, item)
            if identity in seen:
                raise ValueError(f"第 {n} 行项目重复")
            seen.add(identity)
            yield (*identity, value)
        if not seen:
            raise ValueError("没有可导入的记录")


def import_records(ctx, file, preview, confirmation, supplied, recognize):
    db = ctx[0]
    raw = file.file.read(campus_files.MAX_FILE + 1)
    if len(raw) > campus_files.MAX_FILE:
        raise HTTPException(413, f"文件不能超过 {campus_files.MAX_FILE // 1024 // 1024} MiB")
    try:
        mapping = record_mapping(file.filename, raw, supplied, recognize)
        records = list(parse_records(file.filename, raw, mapping))
    except (ValueError, BadZipFile) as exc:
        raise HTTPException(422, str(exc)) from exc
    students = db.execute(
        """SELECT a.login,a.id,a.name,c.department FROM accounts a
        JOIN campus_access c ON c.account_id=a.id WHERE a.role='student' AND a.login=ANY(%s)
        ORDER BY a.id FOR UPDATE OF a""",
        ([r[0] for r in records],),
    ).fetchall()
    people = {login: data for login, *data in students}
    rows, updates = [], []
    for login, term, field, item, value in records:
        if login not in people:
            raise HTTPException(409, f"无法匹配学生学号 {login}，请核实名册")
        uid, name, department = people[login]
        args = (uid, term, field, item)
        old = db.execute(
            """SELECT value FROM campus_student_records
            WHERE person_id=%s AND term=%s AND field=%s AND item=%s""",
            args,
        ).fetchone()
        if not old or old[0] != value:
            updates.append((*args, value))
        rows.append(
            {
                "login": login,
                "name": name,
                "role": "student",
                "department": department,
                "action": ("无变化" if old[0] == value else "更新") if old else "新建",
                "changes": [f"{term} {KINDS[field]} {item} {old[0] if old else '空'} → {value}"],
            }
        )
    token = receipt(raw, rows, mapping)
    if preview:
        return {
            "count": len(rows),
            "rows": rows,
            "confirmation": token,
            "mapping": mapping,
            "columns": [f"{v} → {COLUMNS[k]}" for k, v in mapping.items()],
        }
    if confirmation != token:
        raise HTTPException(409, "请重新预览成长记录")
    if updates:
        key = batch(ctx, file.filename)
        with db.cursor() as cur:
            cur.executemany(
                """INSERT INTO campus_student_records VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT(person_id,field,term,item) DO UPDATE SET value=excluded.value,batch=excluded.batch""",
                [(*args, key) for args in updates],
            )
    catalog(ctx, {row["department"] for row in rows})
    return {"count": len(rows)}


def context(db, user, requested=()):
    import campus.store as campus_store
    from campus.store import CAMPUS_TIME

    result = {"角色": user["role"], "学院或部门": campus_store.profile(db, user)["department"]}
    # The date is this turn's, not the conversation's: a thread continued over several days carries
    # earlier turns with their own 本轮日期, and 「今天」 in the question means the latest one.
    now = datetime.now(CAMPUS_TIME)
    result["本轮日期"] = now.strftime("%Y-%m-%d 星期") + "一二三四五六日"[now.isoweekday() - 1] + now.strftime(" %H:%M")
    if user["role"] == "student":
        row = db.execute(
            """SELECT grade,major,class_name,coalesce(nullif(committee,''),is_committee) FROM campus_profiles
                            WHERE person_id=%s AND role='student'""",
            (user["account_id"],),
        ).fetchone()
        if row:
            result["年级"] = row[0]
            for key, value in zip(("专业", "班级", "班委职务"), row[1:]):
                if key in requested:
                    result[key] = value
    return json.dumps({k: v for k, v in result.items() if v}, ensure_ascii=False)


def query_plan(user, semantic):
    """Validate only the explicitly requested record operation. Never infer one from the text."""
    mode = semantic["record_mode"]
    if mode == "none":
        return None
    target = semantic["target"]
    kind = target["kind"]
    role = user["role"]
    fields = list(dict.fromkeys(key for key in semantic.get("fields", []) if key in ALL_KINDS))
    if semantic.get("activities") and "activities" not in fields:
        fields.append("activities")
    plan = {"fields": fields, "term": semantic.get("term", "")}
    if semantic.get("item"):
        plan["item"] = semantic["item"]
    if mode == "list":
        if role != "teacher":
            raise HTTPException(403, "没有名单查询权限")
        if kind != "none" or not fields:
            raise HTTPException(422, "请明确名单范围和查询字段")
        return dict(plan, kind="list")
    if role == "student":
        if kind != "self" or target.get("name") or target.get("login"):
            raise HTTPException(403, "只能查看本人档案")
        who = {}
    elif role == "teacher":
        if kind == "login" and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", target.get("login", "")):
            who = {"login": target["login"]}
        elif kind == "name" and target.get("name"):
            who = {"name": target["name"], "weak": False}
        else:
            raise HTTPException(422, "请提供学生姓名或学号")
    else:
        raise HTTPException(403, "没有查档权限")
    if mode in ("portrait", "chart"):
        return campus_portrait.routed(who, semantic)
    if mode == "full":
        return {"target": who, "fields": list(PROFILE_ORDER), "term": "", "full_profile": True}
    if mode != "personal" or not fields:
        raise HTTPException(422, "请明确需要查询的记录类别")
    return dict(plan, target=who)


def semantic_plan(question, role):
    import campus.store as campus_store
    from campus.teacher_sql import terms

    key = os.getenv("DIFY_QUESTION_ROUTER_KEY", "")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "问题分流服务尚未配置，请联系管理员")
    day = campus_store.today()
    payload = {"task": "route", "role": role, "question": question, "today": str(day),
               "terms": terms(day), "catalog": json.loads(ROUTER_CATALOG)}
    try:
        proposal, _ = campus_intake.run_workflow(payload, api_key=key, schema_only=True)
    except (campus_intake.IntakeTimedOut, campus_intake.IntakeRejected, campus_intake.IntakeUnavailable) as error:
        logger.warning("问题分流工作流没有给出计划：%s", error)
        raise HTTPException(503, "问题分流服务暂时不可用，请稍后重试") from error
    if not isinstance(proposal, dict) or proposal.get("record_mode") not in (
            "none", "personal", "full", "list", "portrait", "chart"):
        raise HTTPException(502, "问题分流结果无效，请检查 Dify 问题分流工作流版本")
    target = proposal.get("target")
    if not isinstance(target, dict) or target.get("kind") not in ("self", "name", "login", "none"):
        raise HTTPException(502, "问题分流返回了无效的查询对象")
    if proposal["record_mode"] != "none" and target["kind"] in ("name", "login"):
        value = target.get(target["kind"])
        if not isinstance(value, str) or not value or value not in question:
            raise HTTPException(422, "无法核实查询对象，请明确学生姓名或学号")
    return {"record_mode": proposal["record_mode"], "target": target,
            "clarification": str(proposal.get("clarification") or "")[:200],
            "context": [k for k in ("专业", "班级", "班委职务") if k in (proposal.get("context") or [])]
            if isinstance(proposal.get("context"), list) else [],
            "fields": [key for key in proposal.get("records") or [] if isinstance(key, str) and key in ALL_KINDS and key != "activities"]
            if isinstance(proposal.get("records"), list) else [],
            "term": str(proposal.get("term") or "") if re.fullmatch(r"20\d\d-[12]", str(proposal.get("term") or "")) else "",
            "activities": proposal.get("activities") is True, "statistics": proposal.get("statistics") is True,
            "library": proposal.get("library") is True, "reason": str(proposal.get("reason") or "")[:120],
            "item": str(proposal.get("award") or "").strip()[:40],
            "college_query": proposal.get("college_query") is True,
            "unsupported": proposal.get("unsupported") is True,
            "association": proposal.get("association") is True,
            "focus": [str(topic).strip()[:24] for topic in (proposal.get("focus") or []) if isinstance(topic, str)][:8]
            if isinstance(proposal.get("focus"), list) else [],
            "stats": proposal.get("stats") if isinstance(proposal.get("stats"), dict) else None}


def statistics_plan(semantic):
    """The statistics the router chose, checked against the platform's catalogue: ``{"metric", "months",
    "status", "major", "category", "unsupported", "clarify"}``. A metric, a month or a status the platform
    does not have is not run; it is said instead."""
    stats = semantic.get("stats") or {}
    metric = stats.get("metric") if stats.get("metric") in campus_analysis.METRICS else ""
    raw_months = stats.get("months") if isinstance(stats.get("months"), list) else []
    months = sorted({m for m in raw_months if isinstance(m, str) and re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m)})
    status = stats.get("status") if stats.get("status") in campus_analysis.REVIEW_STATES else ""
    return {"metric": metric, "months": months, "status": status, "major": str(stats.get("major") or "").strip()[:80],
            "category": str(semantic.get("item") or stats.get("award") or "").strip()[:80],
            "unsupported": semantic.get("unsupported") is True,
            "unknown_months": [m for m in raw_months if m not in months]}


def _answer(status, lines):
    return {"status": status, "mode": "statistics", "sources": [], "answer": "\n\n".join(lines)}


def _describe(attrs):
    return "，".join(f"{key} {value}" for key, value in (attrs or {}).items() if not key.startswith("_") and value not in ("", None)) if attrs else ""


def list_records(db, scope, plan):
    """Which students of the classes a teacher may list have records of the asked kinds, cut down to the
    award the question names when it names one (``plan["item"]``).

    The list permission is the teacher's own (``ssap_record_lists``); the students and kinds are those
    of the teacher's per-class field grants, so a list never shows more than a personal query would.
    The answer says apart what was listed, what is granted but has no record, and what is not granted.
    """
    if scope["role"] != "teacher" or not db.execute("SELECT ssap_record_lists()").fetchone()[0]:
        raise HTTPException(403, "没有名单查询权限")
    fields, term, item = plan["fields"], plan.get("term", ""), plan.get("item", "")
    allowed = {kind for (kind,) in db.execute(
        "SELECT DISTINCT field FROM ssap_students(NULL,NULL) WHERE field=ANY(%s)", (fields,)).fetchall()}
    if not allowed:
        raise HTTPException(403, "没有所负责班级的相关查档授权，无法列出名单")
    shown, capped, lines = [], [], []
    for field in ALL_KINDS:
        if field not in allowed:
            continue
        people = "ARRAY(SELECT person_id FROM ssap_students(NULL,NULL) WHERE field=%s)"
        if field == "contact":
            rows = db.execute("""
                SELECT c.person_id, n.name, n.class_name, n.value, c.value FROM ssap_contacts_of(""" + people + """) c
                JOIN ssap_student_names(""" + people + """) n ON n.person_id=c.person_id
                ORDER BY 3,2,1,4 LIMIT 301""", (field, field)).fetchall()
            describe = lambda row: f"{ {'phone': '手机', 'email': '邮箱', 'qq': 'QQ'}.get(row[3], row[3])} {row[4]}"
        else:
            rows = db.execute("""
                SELECT r.person_id, n.name, n.class_name, r.term, r.item, r.value, r.attrs FROM campus_student_records r
                JOIN ssap_student_names(""" + people + """) n ON n.person_id=r.person_id
                WHERE r.field=%s AND (%s='' OR r.term=%s) AND (%s='' OR r.item LIKE '%%' || %s || '%%')
                  AND (r.person_id,r.field) IN (SELECT * FROM ssap_students(NULL,NULL))
                ORDER BY 3,2,1,r.term DESC,r.item LIMIT 301""", (field, field, term, term, item, item)).fetchall()

            def describe(row):
                attrs = [f"{key} {value}" for key, value in (row[6] or {}).items() if value]
                return f"{row[4]}：{row[5]}" + (f"（{'，'.join(attrs)}）" if attrs else "") + (f"（{row[3]}）" if row[3] else "")
        if len(rows) > 300:
            capped.append(ALL_KINDS[field])
            continue
        if not rows and field in ("funding", "disbursement") and item:
            # A published list of grants and scholarships files them as awards: a grant asked about by
            # name is found there, and said to be filed as an award.
            rows = db.execute("""
                SELECT r.person_id, n.name, n.class_name, r.term, r.item, r.value, r.attrs FROM campus_student_records r
                JOIN ssap_student_names(""" + people + """) n ON n.person_id=r.person_id
                WHERE r.field='awards' AND r.item LIKE '%%' || %s || '%%' AND (%s='' OR r.term=%s)
                  AND (r.person_id,'awards') IN (SELECT * FROM ssap_students(NULL,NULL))
                ORDER BY 3,2,1,r.term DESC,r.item LIMIT 301""", (field, item, term, term)).fetchall()
            if rows:
                shown.append(field)
                lines.append(f"**{ALL_KINDS[field]}**（按名称在获奖记录里找到 {len({row[0] for row in rows})} 人，{len(rows)} 条；"
                             "公布的名单按获奖入档，没有单独的申请与发放记录）")
                last = None
                for row in rows:
                    if row[0] != last:
                        lines.append(f"- {row[2] + ' ' if row[2] else ''}{row[1]}：")
                        last = row[0]
                    lines.append(f"  - {describe(row)}")
                continue
        if not rows:
            continue
        shown.append(field)
        lines.append(f"**{ALL_KINDS[field]}**（{len({row[0] for row in rows})} 人，{len(rows)} 条）")
        last = None
        for row in rows:
            if row[0] != last:
                lines.append(f"- {row[2] + ' ' if row[2] else ''}{row[1]}：")
                last = row[0]
            lines.append(f"  - {describe(row)}")
    named = f"名称含「{item}」的" if item else ""
    if not shown:
        lines.append("本学院及获授权范围的档案里没有" + named + "、".join(ALL_KINDS[field] for field in fields if field in allowed) + "记录。")
    else:
        lines.insert(0, f"以下是本学院及获授权范围已入档的{named}记录{('（' + term + '）') if term else ''}。名单来自学生档案，未入档的不会出现。")
    missing = [ALL_KINDS[field] for field in fields if field in allowed and field not in shown and field not in capped]
    if missing:
        lines.append("有查档授权但没有记录：" + "、".join(missing) + "。")
    if capped:
        lines.append("超过 300 条，未列出，请指定学期后查询：" + "、".join(capped) + "。")
    denied = [ALL_KINDS[field] for field in fields if field not in allowed]
    if denied:
        lines.append("未授权查阅：" + "、".join(denied) + "。")
    complete = not denied and not missing and not capped
    return _answer("answered" if complete else "partial" if shown or not denied else "no_evidence", lines)


def lookup(db, scope, plan):
    from campus.security import current_principal
    from campus.store import CAMPUS_TIME
    actor = current_principal(db)
    if not actor or any(actor[k] != scope[k] for k in ("role", "account_id", "department")):
        raise HTTPException(403, "档案查询身份已失效")
    if plan.get("kind") == "list":
        return list_records(db, scope, plan)
    fields, term, target = plan["fields"], plan["term"], plan["target"]
    allowed = set(fields)
    if scope["role"] == "student":
        if target:
            raise HTTPException(403, "只能查看本人档案")
        rows = db.execute(
            """SELECT person_id FROM campus_profiles WHERE role='student' AND active
            AND person_id=%s""",
            (scope["account_id"],),
        ).fetchall()
        # The restricted business fields are not shown to the student: they read as not granted.
        allowed.difference_update(RESTRICTED)
        allowed.add("roster")
    elif scope["role"] == "teacher" and scope["department"] and target:
        # Resolve the person before intersecting grants, so a field filter cannot
        # silently choose between visible students with the same name.
        rows = db.execute(
            """SELECT person_id, array_agg(DISTINCT field) FROM ssap_students(%s,%s)
               GROUP BY person_id ORDER BY bool_or(field=ANY(%s)) DESC, person_id LIMIT 2""",
            (target.get("login"), target.get("name"), fields),
        ).fetchall()
    else:
        rows = []
    if not rows or (scope["role"] == "teacher" and not any(allowed.intersection(grants) for _, grants in rows)):
        raise HTTPException(403, "无法核实查询对象或查档权限")
    if len(rows) > 1:
        return {"status": "clarify", "mode": "unanswered", "sources": [],
                "pending_fields": ["学号"],
                "answer": "管理范围内有多名同名学生，请使用学号重新提问。"}
    uid = rows[0][0]
    if scope["role"] == "teacher":
        allowed.intersection_update(rows[0][1])
    if plan.get("portrait"):
        return campus_portrait.collect(db, uid, allowed, plan["focus"], scope["role"], plan.get("chart_only", False))
    full = scope["role"] == "teacher" and plan.get("full_profile") is True
    contact_details = {}
    blocked = [ALL_KINDS[field] for field in fields if field not in allowed]
    found, empty, lines = [], [], []   # field keys: the summary lines below name them through ALL_KINDS
    quiet = bool(plan.get("quiet"))   # every field was read on the router's say-so: only what has a record is told
    complete = not blocked
    for field in fields:
        if field not in allowed:
            continue
        title = ALL_KINDS[field]
        if field == "roster":
            # The account's basic profile and the roster's extended fields, read under the caller's own
            # right (ssap_roster_of); given as they are stored, not through a model.
            data = db.execute("SELECT ssap_roster_of(%s)", (uid,)).fetchone()[0] or {}
            basic, roster = (data.get("basic") or {}), (data.get("roster") or {})
            info = basic.get("info") or {}
            shown = [("姓名", basic.get("name")), ("学号", basic.get("login")), ("学院", data.get("department"))]
            shown += [(LABELS[key], info.get(key)) for key in ("grade", "major", "class_name", "is_committee", "committee", "work")]
            shown += [(label, roster.get(key)) for key, label in ROSTER_FIELDS.items() if key != "qq"]
            contact_details = {"phone": info.get("phone"), "email": info.get("email"), "qq": roster.get("qq")}
            if not full:
                shown += [("电话", info.get("phone")), ("邮箱", info.get("email")), ("QQ号码", roster.get("qq"))]
            if not basic:
                raise HTTPException(403, "无法核实查询对象或查档权限")
            found.append(field)
            lines.append("**学生档案**\n" + "\n".join(f"- {k}：{v}" for k, v in shown if v))
            continue
        if field == "activities":
            # Published ones only: a week after the event they are archived and no longer recalled.
            shown = db.execute("""SELECT kind,title,detail,event_at,event_end FROM ssap_activities_visible(%s)
                WHERE NOT %s OR person_id=%s""", (uid, full, uid)).fetchall()
            if shown:
                found.append(field)
                for kind_name, item, detail, start, end in shown:
                    when = (f"{start.astimezone(CAMPUS_TIME):%m月%d日 %H:%M}" if start else "")
                    when += f" 至 {end.astimezone(CAMPUS_TIME):%H:%M}" if end and start and end.date() == start.date() \
                        else (f" 至 {end.astimezone(CAMPUS_TIME):%m月%d日 %H:%M}" if end else "")
                    lines.append(f"- {kind_name} · {item}" + (f"（{when}）" if when else "") + "".join(
                        f" · {key} {value}" for key, value in (detail or {}).items() if value and not key.startswith("_")))
            else:
                empty.append(field)
                if not quiet and not full:
                    lines.append(f"{title}暂无可核实的记录。")
            continue
        if field == "contact":
            shown = db.execute("""
                SELECT c.channel, c.value FROM ssap_contacts_of(ARRAY[%s]::bigint[]) c
                WHERE (c.person_id,'contact') IN (SELECT * FROM ssap_students(NULL,NULL))""", (uid,)).fetchall()
            if full:
                contact_details.update(shown)
                shown = [(k, v) for k, v in contact_details.items() if v]
            if shown:
                found.append(field)
                lines.append(title + "：" + "，".join(
                    f"{ {'phone': '手机', 'email': '邮箱', 'qq': 'QQ'}.get(channel, channel)} {value}" for channel, value in shown) + "。")
            else:
                empty.append(field)
                if not quiet and not full:
                    lines.append(f"{title}暂无可核实的记录。")
            continue
        records = db.execute(
            """SELECT term,item,value,attrs,b.source,b.id FROM campus_student_records r
            JOIN campus_profile_batches b ON b.id=r.batch WHERE person_id=%s AND field=%s
            AND (%s='' OR term=%s) ORDER BY term DESC,item LIMIT %s""",
            (uid, field, term, term, None if full else 101),
        ).fetchall()
        if not records and field in ("funding", "disbursement") and plan.get("item"):
            # A published list of grants and scholarships files them as awards.
            awards = db.execute("""SELECT term,item,value,attrs FROM campus_student_records
                WHERE person_id=%s AND field='awards' AND item LIKE '%%' || %s || '%%' ORDER BY term DESC,item LIMIT 20""",
                (uid, plan["item"])).fetchall()
            if awards:
                lines.append(f"获奖记录里有名称含「{plan['item']}」的条目（公布的名单按获奖入档，没有单独的申请与发放记录）：")
                lines.extend(f"- {t} · 获奖 · {item} · {value}" + (f"（{_describe(attrs)}）" if attrs else "") for t, item, value, attrs in awards)
                complete = False
                continue
        if not records:
            empty.append(field)
            if not quiet and not full:
                lines.append(f"{term + ' ' if term else ''}{title}暂无可核实的记录。")
            continue
        if not full and len(records) > 100:
            lines.append(f"{title}超过 100 条，请指定学期。")
            complete = False
            continue
        found.append(field)
        if full:
            lines.append(f"**{title}（{len(records)} 条）**")
        if field == "credits":
            lines.append(f"{term or '已入档各学期'}已登记学分合计 **{sum(Decimal(r[2]) for r in records)}**。")
        lines.extend(
            f"- {t} · {title} · {item} · {value}" + (f"（{_describe(attrs)}）" if attrs else "")
            + f"（来源 {source}，批次 {str(batch_id)[:8]}）"
            for t, item, value, attrs, source, batch_id in records
        )
    if full:
        if empty:
            lines.append("暂无记录：" + "、".join(ALL_KINDS[key] for key in empty) + "。")
        if blocked:
            lines.append("未授权查阅：" + "、".join(blocked) + "。")
        return _answer("partial" if blocked else "answered" if found else "no_evidence", lines)
    if quiet:
        # Read because the question was about this person, not because a field was named: an empty field is
        # not news, and the question goes on to the other sources.
        return (_answer("answered", lines) if found else _answer("no_evidence", ["学生档案里没有与这个问题相关的记录。"]))
    if blocked:
        lines.append("未授权查阅：" + "、".join(blocked) + "。")
    # Say plainly what is confirmed, what is missing although the student is in the grant, and what is not granted.
    if "awards" in found and any(kind in empty for kind in ("funding", "disbursement")):
        lines.append("有获奖记录，但没有" + "、".join(ALL_KINDS[kind] for kind in ("funding", "disbursement") if kind in empty)
                     + "的记录：金额和是否发放无法从档案确认。")
    if found:
        lines.insert(0, "档案里已确认：" + "、".join(ALL_KINDS[f] for f in fields if f in found) + "。")
    if empty:
        lines.insert(1 if found else 0, "没有记录（已授权，档案中未登记）：" + "、".join(ALL_KINDS[f] for f in fields if f in empty) + "。")
    if not found:
        complete = False
    return _answer("answered" if complete else "partial" if found or blocked else "no_evidence", lines)
