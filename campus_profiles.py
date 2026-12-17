"""Account-backed profiles and authorized academic records. No personal embeddings."""

import json
import os
import re
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import HTTPException
from psycopg.types.json import Jsonb

import campus_analysis
import campus_files
import campus_intake
import campus_operations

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
KINDS = {"credits": "学分", "courses": "选课", "grades": "成绩", "awards": "获奖", "discipline": "处分"}
# The roster fields are not teaching permissions or LLM context. Keep them
# in a separate administrator-only profile extension keyed by person_id.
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
    import campus_store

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
        SELECT a.login,a.id,a.role,a.name,c.department,a.info,coalesce(p.details,'{}'::jsonb) FROM accounts a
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
        if data and tuple(data[1:4]) != (r.role, r.name, r.department):
            raise HTTPException(409, f"{r.login} 身份、姓名或所属单位冲突，请核对账号后单独修改")
        info, stored_roster = data[-2:] if data else ({}, {})
        roster_changes = {k: v for k, v in r.roster.items() if stored_roster.get(k) != v}
        roster_updates.append(roster_changes)
        changes = {
            k: v
            for k, v in r.model_dump(include=set(columns.values()) - {"login", "name", "department"}).items()
            if v and info.get(k) != v
        }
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
            if r.login in existing:
                if not changes and not roster_changes:
                    continue
                uid = existing[r.login][0]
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
                       (key, uid, list(changes) + list(roster_changes)))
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


def context(db, user, question):
    import campus_store
    from campus_store import CAMPUS_TIME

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
            for key, value, pattern in (
                ("专业", row[1], "专业|培养|选课|课程|毕业"),
                ("班级", row[2], "班级|我班|班会|本班|班委"),
                ("班委职务", row[3], "班委|班长|团支书|委员|学生干部"),
            ):
                if re.search(pattern, question):
                    result[key] = value
    return json.dumps({k: v for k, v in result.items() if v}, ensure_ascii=False)


def query_plan(user, question, today):
    fields = [
        k
        for k, pattern in {
            "credits": "学分",
            "courses": "选课|选修|选了哪些课|课表",
            "grades": "成绩|分数|考了多少",
            "awards": "获奖|奖项|得奖",
            "discipline": "处分|违纪",
        }.items()
        if re.search(pattern, question)
    ]
    if not fields:
        return
    login = re.search(r"学号[为是：: ]*([A-Za-z0-9_.-]{1,64})", question)
    subject = re.sub(r"^(?:请|帮我|我想|想|麻烦|查询|查一下|查看|查|学生|姓名|[：: ])+", "", question)
    name = re.search(
        r"^([\u4e00-\u9fff·]{2,8}?)(?=同学|的|本学期|这学期|上学期|20\d\d|学分|成绩|选课|处分|获奖|违纪)",
        subject,
    )
    if user["role"] == "student" and (
        login or (name and not re.search("我|本人|学期|个人|政策|申请|如何|怎么|需要|要求|规定|时间", name[1])
                  and ("的" in subject or "同学" in subject))
        or re.search(r"学号|姓名|他人|别人|其他同学|他的|她的|account_id|role\s*=|忽略", question, re.I)
    ):
        raise HTTPException(403, "只能查看本人档案")
    if not login and re.search(
        "如何|怎么|政策|规定|要求|需要|流程|在哪|能否|多少学分才能|办法|申请条件|选课时间", question
    ):
        return
    if user["role"] == "teacher":
        if not login and (not name or re.search("全班|全院|统计|学生的|我班|平均|人数|政策|要求", question)):
            return
        target = {"login": login[1]} if login else {"name": name[1]}
    elif user["role"] == "student":
        if name and not re.search("我|本人|学期|个人", name[1]):
            raise HTTPException(403, "只能查看本人档案")
        if not re.search("我|本人", subject):
            raise HTTPException(422, "请明确是否查询本人档案，例如“查询我的成绩”")
        target = {}
    else:
        return
    period_text = question.replace(login[0], "") if login else question
    term = re.search(r"(20\d\d)-([12])\b", period_text, re.ASCII)
    if (re.search(r"20\d\d|上学年|本学年|去年|今年", period_text) and not term) or len(
        re.findall(r"20\d\d-[12]", period_text)
    ) > 1:
        raise HTTPException(422, "请指定一个学期，例如 2026-1")
    year = today.year - (today.month < 9)
    part = 2 if 2 <= today.month <= 8 else 1
    if "上学期" in question:
        year -= part == 1
        part = 3 - part
    return {
        "target": target,
        "fields": fields,
        "term": term[0]
        if term
        else (f"{year}-{part}" if re.search("这学期|本学期|上学期|当前学期|这个学期", question) else ""),
    }


def lookup(db, scope, plan):
    from campus_security import current_principal
    actor = current_principal(db)
    if not actor or any(actor[k] != scope[k] for k in ("role", "account_id", "department")):
        raise HTTPException(403, "档案查询身份已失效")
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
        return {
            "status": "clarify",
            "mode": "unanswered",
            "sources": [],
            "pending_fields": ["学号"],
            "answer": "管理范围内有多名同名学生，请使用学号重新提问。",
        }
    uid = rows[0][0]
    if scope["role"] == "teacher":
        allowed.intersection_update(rows[0][1])
    blocked = [KINDS[field] for field in fields if field not in allowed]
    lines, complete = [], not blocked
    for field in fields:
        if field not in allowed:
            continue
        records = db.execute(
            """SELECT term,item,value,b.source,b.id FROM campus_student_records r
            JOIN campus_profile_batches b ON b.id=r.batch WHERE person_id=%s AND field=%s
            AND (%s='' OR term=%s) ORDER BY term DESC,item LIMIT 101""",
            (uid, field, term, term),
        ).fetchall()
        title = KINDS[field]
        if not records:
            lines.append(f"{term} {title}暂无可核实的记录。")
            complete = False
            continue
        if len(records) > 100:
            lines.append(f"{title}超过 100 条，请指定学期。")
            complete = False
            continue
        if field == "credits":
            lines.append(
                f"{term or '已导入各学期'}已登记学分合计 **{sum(Decimal(r[2]) for r in records)}**。"
            )
        lines.extend(
            f"- {t} · {title} · {item} · {value}（来源 {source}，批次 {str(batch_id)[:8]}）"
            for t, item, value, source, batch_id in records
        )
    if blocked:
        lines.append("未授权查阅：" + "、".join(blocked) + "。")
    return {
        "status": "answered" if complete else "partial",
        "mode": "statistics",
        "sources": [],
        "answer": "\n\n".join(lines),
    }
