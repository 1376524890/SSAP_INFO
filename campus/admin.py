"""Administration, self service and first-login password changes."""

import hmac
import json
import os
import re
import secrets
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from time import monotonic
from typing import Literal
from zipfile import BadZipFile, ZipFile

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

import campus.ai_billing as campus_ai_billing
import campus.files as campus_files
import campus.profiles as campus_profiles
import campus.security as security
from campus.ai_billing import BEIJING, PROVIDERS
import campus.analysis as campus_analysis
import campus.material_review as campus_material_review
import campus.store as campus_store
import campus.operations as campus_operations
import campus.maintenance as campus_maintenance
from campus.store import today
import identity

router = APIRouter(prefix="/api")


# The account the first start creates. The console can change its password but not its login,
# so an operator who wants another name renames it in the database (done once on cyber1080).
BOOTSTRAP_LOGIN = "admin"


def initialize(db):
    password = os.getenv("SSAP_ADMIN_PASSWORD")
    if not password:
        return
    row = db.execute("SELECT id,role FROM accounts WHERE login=%s", (BOOTSTRAP_LOGIN,)).fetchone()
    if row:
        if row[1] != "admin":
            raise ValueError(f"{BOOTSTRAP_LOGIN} 登录名已被占用，请先核实原账号")
        return
    # An admin that was renamed leaves nothing to bootstrap, and SSAP_ADMIN_PASSWORD is not consulted.
    if db.execute("SELECT 1 FROM accounts WHERE role='admin'").fetchone():
        return
    if len(password) < 16:
        raise ValueError("SSAP_ADMIN_PASSWORD 至少需要 16 个字符")
    uid = db.execute(
        """INSERT INTO accounts(login,role,salt,digest,must_change,name)
        VALUES(%s,'admin',%s,%s,true,'系统管理员') RETURNING id""",
        (BOOTSTRAP_LOGIN, *identity.credential(password)),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO campus_access VALUES(%s,%s,'管理人员',true)",
        (uid, os.getenv("SSAP_ADMIN_DEPARTMENT", "信息学院")),
    )
    db.execute("INSERT INTO material_review_grants(account_id) VALUES(%s)", (uid,))


admin_user = Depends(identity.require_role("admin"))
current_user = Depends(identity.current)


def staff(user=Depends(identity.current)):
    """A teacher or an administrator; a student has no business importing a roster."""
    if not user:
        raise HTTPException(401, "请登录")
    if user["role"] not in ("teacher", "admin"):
        raise HTTPException(403, "需要教师或管理权限")
    return user


def authorized(request: Request, user=admin_user):
    if request.method != "GET":
        campus_material_review.check_origin(request)
    with security.connect_as(user) as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "登录已失效")
        yield db, user


admin_context = Depends(authorized)


def audit(ctx, action, target):
    db, user = ctx
    campus_operations.audit(db, action, str(target), user["login"])


class Password(BaseModel):
    current: str = Field(max_length=256)
    # The rule is identity.password_problem's and is reported in its words, not pydantic's.
    password: str = Field(min_length=1, max_length=256)


@router.post("/password")
def password(
    item: Password, request: Request, response: Response, user=current_user
):
    campus_material_review.check_origin(request)
    if not user:
        raise HTTPException(401, "请登录")
    problem = identity.password_problem(item.password)
    if problem is None and item.password.strip() in (item.current.strip(), user["login"]):
        problem = "新密码不能使用原密码或账号"
    if problem:
        raise HTTPException(422, problem)
    with identity.connect() as db:
        if identity.session_user(db, request, restricted=True, lock=True) != user:
            raise HTTPException(401, "请重新登录")
        uid = user["account_id"]
        salt, digest = db.execute(
            "SELECT salt,digest FROM accounts WHERE id=%s", (uid,)
        ).fetchone()
        if not hmac.compare_digest(
            identity.password_hash(item.current, bytes(salt)), bytes(digest)
        ):
            raise HTTPException(403, "当前密码错误")
        security._sign(db, "password", user.digest.hex())
        db.execute("SELECT ssap_change_password(%s,%s)", identity.credential(item.password))
        audit((db, user), "change-password", uid)
    response.delete_cookie(identity.COOKIE)
    return {"home": "/login"}


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    phone: str = Field(default="", max_length=32)
    email: str = Field(default="", max_length=128)


@router.get("/profile")
def profile(user=current_user):
    if not user:
        raise HTTPException(401, "请登录")
    with security.connect_as(user) as db:
        return (
            db.cursor(row_factory=dict_row)
            .execute(
                "SELECT name,info FROM accounts WHERE id=%s", (user["account_id"],)
            )
            .fetchone()
        )


@router.put("/profile")
def update_profile(item: Contact, request: Request, user=current_user):
    campus_material_review.check_origin(request)
    if not user:
        raise HTTPException(401, "请登录")
    with security.connect_as(user) as db:
        db.execute("SELECT ssap_contact(%s,%s)", (item.phone, item.email))
        audit((db, user), "edit-contact", user["account_id"])
    return {"saved": True}


class ProfileGrant(BaseModel):
    # A grant beyond what a teacher's own college already gives (2026-12-18): another college
    # (``department``; empty is the teacher's own and then changes nothing), a class of it (``class_name``;
    # empty is the whole college), and the fields. Own-college records are read by default.
    department: str = Field(default="", max_length=100)
    class_name: str = Field(default="", max_length=80, pattern=r"^$|\S")
    fields: list[Literal["credits","grades","courses","awards","discipline","competitions","research","student_work",
                         "practice","hardship","funding","disbursement","contact","activities"]] = Field(min_length=1, max_length=14)


class Account(Contact):
    profile_grants: list[ProfileGrant] | None = Field(default=None, max_length=100)
    is_committee: str = Field(default="",max_length=10)
    committee: str = Field(default="", max_length=80)
    staff_title: str = Field(default="", max_length=80)
    login: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    role: Literal["student", "teacher", "admin"]
    name: str = Field(min_length=1, max_length=64)
    department: str = Field(min_length=1, max_length=100)
    position: str = Field(default="", max_length=80)
    grade: str = Field(default="", max_length=30)
    major: str = Field(default="", max_length=100)
    class_name: str = Field(default="", max_length=80)
    work: str = Field(default="", max_length=500)
    insights: bool = False
    review: bool | None = None
    # 「名单查询」: its own permission. With it a teacher may ask which students of the classes whose
    # records the teacher is granted have something; it grants no record by itself.
    list_records: bool = False


class ImportedAccount(Account):
    roster: dict[str, str] = Field(default_factory=dict)


def save_account(ctx, item, uid=None):
    db = ctx[0]
    info = Jsonb(
        item.model_dump(
            include={"is_committee", "committee", "staff_title", "phone", "email", "grade", "major", "class_name", "work"}
        )
    )
    if item.role == "student" and (item.insights or item.position or item.review):
        raise HTTPException(422, "学生不能授予岗位和研判权限")
    result = {}
    if uid is None:
        initial = item.login
        if item.role == "admin":
            initial = result["temporary"] = secrets.token_urlsafe(20)
        row = db.execute(
            """INSERT INTO accounts(login,role,name,salt,digest,info,must_change)
            VALUES(%s,%s,%s,%s,%s,%s,true) ON CONFLICT DO NOTHING RETURNING id""",
            (item.login, item.role, item.name, *identity.credential(initial), info),
        ).fetchone()
        if not row:
            return append_account(ctx, item)
        uid = row[0]
    else:
        if not db.execute(
            """UPDATE accounts SET name=%s,info=%s WHERE id=%s AND login=%s AND role=%s
            AND role<>'admin'""",
            (item.name, info, uid, item.login, item.role),
        ).rowcount:
            raise HTTPException(409, "账号或身份不可修改")
        db.execute("DELETE FROM sessions WHERE account_id=%s", (uid,))
    db.execute(
        """INSERT INTO campus_access VALUES(%s,%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET
        department=excluded.department,position=excluded.position,insights=excluded.insights""",
        (uid, item.department, item.position, item.insights or item.role == "admin"),
    )
    if item.role == "teacher" and item.review is not None:
        db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (uid,))
        if item.review:
            db.execute(
                "INSERT INTO material_review_grants(account_id,department) VALUES(%s,%s)",
                (uid, item.department),
            )
    if item.role == "teacher":
        if item.profile_grants is None:
            db.execute("DELETE FROM campus_profile_grants WHERE teacher_id=%s AND department<>%s",
                       (uid, item.department))
        else:
            db.execute("DELETE FROM campus_profile_grants WHERE teacher_id=%s AND field<>'list'", (uid,))
            for grant in item.profile_grants:
                college = grant.department.strip() or item.department
                if college == item.department:
                    continue   # the teacher's own college is read by default; there is nothing to grant
                for field in grant.fields:
                    db.execute("""INSERT INTO campus_profile_grants VALUES(%s,%s,%s,%s)
                                  ON CONFLICT DO NOTHING""", (uid, college, grant.class_name.strip(), field))
        db.execute("DELETE FROM campus_profile_grants WHERE teacher_id=%s AND class_name='' AND field='list'", (uid,))
        if item.list_records:
            db.execute("""INSERT INTO campus_profile_grants VALUES(%s,%s,'','list') ON CONFLICT DO NOTHING""",
                       (uid, item.department))
            audit(ctx, "record-lists-grant", uid)
        if item.profile_grants is not None or item.list_records:
            audit(ctx, "profile-grants", uid)
    audit(ctx, "save-account", uid)
    if item.role == "admin":
        db.execute(
            "INSERT INTO material_review_grants(account_id) VALUES(%s) ON CONFLICT DO NOTHING",
            (uid,),
        )
    return dict(result, id=uid)


NOT_COMMITTEE = ("否", "不是", "0", "无")


def append_account(ctx, item):
    """The login already has an account, so none is created. When it is the same person (the same role,
    and a name and a college that do not contradict what is on record), the fields the account lacks are
    filled in from the form and the ones already set are left as they are. The administrator is told
    both. The password and every grant stay untouched; a session ends only when the college or the
    class is filled in, as with any change of them (both are part of what a session was granted for)."""
    db = ctx[0]
    uid, role, name, active, info, department = db.execute(
        """SELECT a.id,a.role,a.name,a.active,a.info,coalesce(c.department,'') FROM accounts a
           LEFT JOIN campus_access c ON c.account_id=a.id WHERE a.login=%s""", (item.login,)
    ).fetchone()
    if "admin" in (role, item.role):
        raise HTTPException(409, f"账号 {item.login} 已存在")
    if role != item.role:
        raise HTTPException(409, f"账号 {item.login} 已存在，身份是{campus_profiles.ROLE_LABELS[role]}，"
                                 f"不能用{campus_profiles.ROLE_LABELS[item.role]}身份重复建立")
    if name and name != item.name:
        raise HTTPException(409, f"账号 {item.login} 已登记为「{name}」，与填写的「{item.name}」不一致，未建立新账号")
    if department and department != item.department:
        raise HTTPException(409, f"账号 {item.login} 已属于{department}，与填写的{item.department}不一致，未建立新账号；"
                                 "学院变化请编辑该账号")
    labels = campus_profiles.LABELS
    incoming = item.model_dump(include=set(campus_profiles.PROFILE_FIELDS))
    appended = {key: value for key, value in incoming.items() if value and not info.get(key)}
    kept = [labels[key] for key, value in incoming.items() if value and info.get(key) and info[key] != value]
    # Saying 「否」 to 班委 on a form that cannot see the registered 职务 does not erase that 职务.
    if item.is_committee in NOT_COMMITTEE and info.get("committee") and not info.get("is_committee"):
        appended.pop("is_committee", None)
        kept.append(f"{labels['is_committee']}（已登记{labels['committee']}「{info['committee']}」）")
    if not name:
        db.execute("UPDATE accounts SET name=%s WHERE id=%s AND coalesce(name,'')=''", (item.name, uid))
        appended["name"] = item.name
    if not department:
        db.execute("""INSERT INTO campus_access(account_id,department) VALUES(%s,%s)
                      ON CONFLICT(account_id) DO UPDATE SET department=excluded.department
                      WHERE campus_access.department=''""", (uid, item.department))
        appended["department"] = item.department
    filled = {key: value for key, value in appended.items() if key in campus_profiles.PROFILE_FIELDS}
    if filled:
        db.execute("UPDATE accounts SET info=info || %s WHERE id=%s", (Jsonb(filled), uid))
    audit(ctx, "append-account", f"{uid}:{len(appended)}")
    result = {"id": uid, "existing": True, "appended": [labels[key] for key in appended], "kept": kept}
    notes = []
    if not active:
        notes.append("该账号已停用，需要登录时请在账号列表中启用")
    if role == "teacher" and (item.position or item.insights or item.review is not None or item.profile_grants
                              or item.list_records):
        notes.append("权限与授权未改动，需要时请编辑该账号")
    if notes:
        result["note"] = "；".join(notes)
    return result


ACCOUNT_SORT = {
    "name": "coalesce(nullif(a.name,''),a.login)",
    "role": "a.role",
    "department": "c.department",
    "status": "CASE WHEN NOT a.active THEN 2 WHEN a.must_change THEN 1 ELSE 0 END",
    "created_at": "a.created_at",
}


@router.get("/admin/account-departments")
def account_departments(ctx=admin_context):
    return [r[0] for r in ctx[0].execute("""
        SELECT DISTINCT department FROM campus_access WHERE department<>'' ORDER BY 1
    """).fetchall()]


@router.get("/admin/accounts")
def accounts(
    q: str = Query("", max_length=120),
    offset: int = Query(0, ge=0),
    role: Literal["", "student", "teacher", "admin"] = "",
    department: str = Query("", max_length=120),
    status: Literal["", "active", "pending", "disabled"] = "",
    sort: Literal["name","role","department","status","created_at"] = "created_at",
    direction: Literal["asc","desc"] = "desc",
    ctx=admin_context,
):
    order = ACCOUNT_SORT[sort]
    # Both pieces of SQL syntax are selected from constants; filter values stay bound.
    order_dir = "ASC" if direction == "asc" else "DESC"
    return ctx[0].cursor(row_factory=dict_row).execute(
        f"""SELECT a.id,a.login,a.role,a.name,a.active,a.created_at,
        a.must_change,a.info,c.department,c.position,c.insights,
        COALESCE((SELECT jsonb_agg(g) FROM (
            SELECT department, class_name, array_agg(field ORDER BY field) AS fields FROM campus_profile_grants
            WHERE teacher_id=a.id AND field<>'list' GROUP BY department, class_name
        ) g),'[]') AS profile_grants,
        EXISTS (SELECT 1 FROM campus_profile_grants g WHERE g.teacher_id=a.id AND g.department=c.department
                AND g.class_name='' AND g.field='list') AS list_records,
        ARRAY(SELECT concat(g.department,' / ',g.position) FROM material_review_grants g
            WHERE g.account_id=a.id) AS grants FROM accounts a LEFT JOIN campus_access c ON c.account_id=a.id
        WHERE (%s='' OR concat_ws(' ',a.login,a.name,c.department,c.position) ILIKE %s)
          AND (%s='' OR a.role=%s) AND (%s='' OR c.department=%s)
          AND (%s='' OR %s=CASE WHEN NOT a.active THEN 'disabled'
                               WHEN a.must_change THEN 'pending' ELSE 'active' END)
        ORDER BY {order} {order_dir} NULLS LAST, a.id DESC LIMIT 50 OFFSET %s""",
        (q.strip(), "%" + q.strip() + "%", role, role, department, department, status, status, offset),
    ).fetchall()


@router.post("/admin/accounts")
def create(item: Account, ctx=admin_context):
    return save_account(ctx, item)


@router.put("/admin/accounts/{uid}")
def edit(uid: int, item: Account, ctx=admin_context):
    return save_account(ctx, item, uid)


@router.post("/admin/accounts/{uid}/{action}")
def manage(
    uid: int, action: Literal["reset", "enable", "disable"], ctx=admin_context
):
    db, user = ctx
    row = db.execute(
        "SELECT login,role FROM accounts WHERE id=%s FOR UPDATE", (uid,)
    ).fetchone()
    if not row or user["account_id"] == uid:
        raise HTTPException(403, "不能管理此账号")
    result = {}
    if action == "reset":
        password = row[0]
        if row[1] == "admin":
            password = result["temporary"] = secrets.token_urlsafe(20)
        db.execute(
            "UPDATE accounts SET must_change=true,salt=%s,digest=%s WHERE id=%s",
            (*identity.credential(password), uid),
        )
    else:
        db.execute(
            "UPDATE accounts SET active=%s WHERE id=%s", (action == "enable", uid)
        )
    db.execute("DELETE FROM sessions WHERE account_id=%s", (uid,))
    audit(ctx, "account-" + action, uid)
    return result


HEADERS = {
    "学号": "login", "学生学号": "login", "工号": "login", "教工号": "login", "教职工号": "login",
    "姓名": "name", "学生姓名": "name", "教师姓名": "name",
    "学院": "department", "所属学院": "department", "院系": "department",
    "部门": "department", "所属部门": "department", "班委职务": "committee", "是否班委": "is_committee", "是否是班委": "is_committee",
    "岗位": "staff_title", "年级": "grade", "专业": "major", "班级": "class_name", "学生工作": "work",
    "电话": "phone", "手机号": "phone", "手机号码": "phone", "邮箱": "email", "电子邮箱": "email",
    "专业名称": "major",
    **{label: key for key, label in campus_profiles.ROSTER_FIELDS.items()},
    "QQ号": "qq", "qq号码": "qq", "校区": "campus",
}
ACCOUNT_COLUMNS = 128
ACCOUNT_HEADER_ROWS = 8
ACCOUNT_EXPANDED_BYTES = 96 * 1024 * 1024
STUDENT_HEADERS = {"学号", "学生学号"}
STAFF_HEADERS = {"工号", "教工号", "教职工号"}


def roster_cell(key, cell, line):
    value = cell.value
    if cell.data_type in {"f", "e"}:
        raise HTTPException(422, f"第 {line} 行含公式或单元格错误，请粘贴计算结果后导入")
    if key in campus_profiles.ROSTER_DATES:
        if isinstance(value, date):
            return (value.date() if isinstance(value, datetime) else value).isoformat()
        text = str(value).strip()
        if not text:
            return ""
        try:
            if re.fullmatch(r"[0-9]{4}", text):
                return f"{date(int(text), 1, 1).year:04d}"
            if re.fullmatch(r"[0-9]{4}[-/.年][0-9]{1,2}月?", text):
                return date(*map(int, re.findall(r"[0-9]+", text)), 1).isoformat()[:7]
            if re.fullmatch(r"[0-9]{8}", text):
                return datetime.strptime(text, "%Y%m%d").date().isoformat()
            if re.fullmatch(r"[0-9]{4}[-/.年][0-9]{1,2}[-/.月][0-9]{1,2}日?", text):
                return date(*map(int, re.findall(r"[0-9]+", text))).isoformat()
        except ValueError:
            pass
        raise HTTPException(422, f"第 {line} 行「{campus_profiles.ROSTER_FIELDS[key]}」应为有效日期")
    if key in campus_profiles.ROSTER_CODES | {"login", "phone"} and not isinstance(value, str):
        if type(value) is not int or not 0 <= value < 10**15:
            raise HTTPException(422, f"第 {line} 行含无法可靠识别的编号，请将该单元格设为文本")
        zeros = getattr(cell, "number_format", "") or ""
        return str(value).zfill(len(zeros)) if 0 < len(zeros) <= 64 and set(zeros) == {"0"} else str(value)
    return str(value).strip()


def parse_account_workbook(raw: bytes, default_department: str, columns=None, meta=None):
    """The roster rows of a workbook: one account per 学号 or 工号.

    The first visible sheet is read. ``meta``, when given, receives its title and the other visible
    sheets, which are not read (a sheet of records belongs to the record intake). A student named on a
    second line of the sheet is one account still: each line fills what the other left empty, and a
    field the two lines disagree on is refused, since neither can be preferred.
    """
    if len(raw) > campus_profiles.IMPORT_MAX_BYTES:
        raise HTTPException(413, "文件超过 20 MiB")
    if raw.startswith(campus_files.OLE) and any(   # an Excel 97-2003 workbook, not a Word document
            raw.find(marker + b"\x00") >= 0 for marker, kind in campus_files.OLE_PARTS if kind == "Excel"):
        # The roster reader is openpyxl's; an Excel 97-2003 workbook is read everywhere else (campus_files).
        raise HTTPException(422, "旧版 Excel 名册请先另存为 .xlsx 再导入")
    book = None
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist()) > ACCOUNT_EXPANDED_BYTES:
                raise HTTPException(413, "工作簿展开后过大")
        book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
        sheet = next((tab for tab in book.worksheets if tab.sheet_state == "visible"), None)
        if sheet is None:
            raise HTTPException(422, "没有可导入的可见工作表")
        if meta is not None:
            meta["sheet"] = sheet.title
            meta["unread"] = [tab.title for tab in book.worksheets if tab.sheet_state == "visible" and tab is not sheet]
        # Dimensions emitted by some Excel exporters are stale. Read actual cells
        # and reject an over-limit row rather than truncating it to max_col.
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        limit = campus_profiles.IMPORT_MAX_ROWS
        def check_width(row):
            if len(row) > ACCOUNT_COLUMNS and any(cell.value is not None for cell in row[ACCOUNT_COLUMNS:]):
                raise HTTPException(422, f"账号表最多 {ACCOUNT_COLUMNS} 列")

        for line, row in enumerate(rows, 1):
            if line > ACCOUNT_HEADER_ROWS:
                raise HTTPException(422, "前 8 行未识别到姓名与学号或工号的表头")
            check_width(row)
            keys = ["".join(str(cell.value or "").split()) for cell in row[:ACCOUNT_COLUMNS]]
            if any(HEADERS.get(k) == "name" for k in keys) and (STUDENT_HEADERS | STAFF_HEADERS).intersection(keys):
                break
        else:
            raise HTTPException(422, "未识别到姓名与学号或工号")
        if STUDENT_HEADERS.intersection(keys) and STAFF_HEADERS.intersection(keys):
            raise HTTPException(422, "学号和工号不能混在同一张表，请按学生、教师分别导入")
        role = "student" if STUDENT_HEADERS.intersection(keys) else "teacher"
        mapped = [
            field if role == "student" or field not in campus_profiles.ROSTER_FIELDS else None
            for field in map(HEADERS.get, keys)
        ]
        if columns is not None:
            columns.update({k: v for k, v in zip(keys, mapped) if k})
        relevant = [k for k in mapped if k]
        if len(relevant) != len(set(relevant)):
            raise HTTPException(422, "识别到重复字段，请保留一列姓名和一列学号或工号")
        records, earlier = [], {}
        for n, row in enumerate(rows, line + 1):
            if n > limit + ACCOUNT_HEADER_ROWS:
                raise HTTPException(422, f"账号表最多 {limit} 条记录，请拆分后重试")
            check_width(row)
            if not any(cell.value is not None for cell in row):
                continue
            if len(records) >= limit:
                raise HTTPException(422, f"账号表最多 {limit} 条记录，请拆分后重试")
            fields, roster = {}, {}
            for key, cell in zip(mapped, row):
                if not key or cell.value is None:
                    continue
                value = roster_cell(key, cell, n)
                if key in campus_profiles.ROSTER_FIELDS:
                    if len(value) > 160:
                        raise HTTPException(422, f"第 {n} 行「{campus_profiles.ROSTER_FIELDS[key]}」超过 160 字")
                    if value:
                        roster[key] = value
                else:
                    fields[key] = value
            fields["department"] = fields.get("department") or default_department
            # A second line of a student named above may leave the name or the college to that first line.
            known = earlier.get((fields.get("login") or "").strip())
            if known and not fields.get("name"):
                fields["name"] = records[known[1]].name
            if known and not fields.get("department"):
                fields["department"] = records[known[1]].department
            if not all(fields.get(k) for k in ("login", "name", "department")):
                raise HTTPException(422, f"第 {n} 行缺少姓名、账号或学院；未提供学院时请填写默认学院")
            try:
                item = ImportedAccount(role=role, roster=roster, **fields)
            except ValueError as exc:
                raise HTTPException(422, f"第 {n} 行字段格式不符合账号要求") from exc
            if item.is_committee in ("否","不是","0","无") and item.committee:
                raise HTTPException(422, f"第 {n} 行班委身份与职务冲突")
            if role == "student" and item.staff_title:
                raise HTTPException(422, f"第 {n} 行学生账号不能配置教师岗位")
            if item.login in earlier:
                at, index = earlier[item.login]
                first = records[index]
                if first.name != item.name:
                    raise HTTPException(422, f"第 {n} 行与第 {at} 行学号相同但姓名不同（{first.name}、{item.name}），请核对")
                merged = first.model_dump(exclude={"roster"})
                for key, value in item.model_dump(exclude={"roster"}).items():
                    if not value:
                        continue
                    if merged.get(key) and merged[key] != value:
                        raise HTTPException(422, f"第 {n} 行与第 {at} 行学号相同但「{campus_profiles.LABELS.get(key, key)}」不同"
                                                f"（{merged[key]}、{value}），请核对后保留一行")
                    merged[key] = value
                for key, value in item.roster.items():
                    if first.roster.get(key) and first.roster.get(key) != value:
                        raise HTTPException(422, f"第 {n} 行与第 {at} 行学号相同但「{campus_profiles.ROSTER_FIELDS[key]}」不同"
                                                f"（{first.roster[key]}、{value}），请核对后保留一行")
                    first.roster[key] = value
                item = ImportedAccount.model_validate({**merged, "roster": first.roster})
                if item.is_committee in ("否","不是","0","无") and item.committee:
                    raise HTTPException(422, f"第 {n} 行班委身份与职务冲突")
                records[index] = item
                continue
            earlier[item.login] = (n, len(records))
            records.append(item)
        if not records:
            raise HTTPException(422, "请提供至少一条记录")
        return records
    except (BadZipFile, InvalidFileException, ValueError, KeyError, IndexError, OSError) as exc:
        raise HTTPException(422, "请核对 Excel 文件及必填字段") from exc
    finally:
        if book is not None:
            book.close()


@router.post("/admin/import")
def import_accounts(
    file: UploadFile, preview: bool = False,
    default_department: str = Query("", max_length=120), ctx=admin_context, confirmation: str = "",
):
    columns = {}
    meta = {}
    raw = file.file.read(campus_profiles.IMPORT_MAX_BYTES + 1)
    records = parse_account_workbook(raw, default_department.strip(), columns, meta)
    result = campus_profiles.import_accounts(ctx, records, columns, raw, file.filename, preview,
                                             confirmation, save_account)
    if preview:
        result.update(sheet=meta["sheet"], unread=meta["unread"])
    return result


def roster_rows_with_credentials(records):
    rows, salts = [], []
    for r in records:
        salt = secrets.token_bytes(16)
        rows.append({"login": r.login, "role": r.role, "name": r.name,
                     "info": {k: v for k, v in r.model_dump(include={"is_committee", "committee", "staff_title", "phone", "email",
                                                                     "grade", "major", "class_name", "work"}).items() if v},
                     "roster": dict(r.roster), "salt": salt.hex(), "digest": identity.password_hash(r.login, salt).hex()})
    return rows


@router.post("/staff/roster/import")
def teacher_roster_import(request: Request, file: UploadFile, preview: bool = True, confirmation: str = "",
                          user=Depends(staff)):
    """A teacher imports a roster of their own college's students: the same workbook, the same
    de-duplication, through ``ssap_roster_import``, which does the comparison and every write as the
    owner and refuses another college's student or a non-student row. Only the college's students; no
    grant, password or enabled flag of an existing account is touched."""
    campus_material_review.check_origin(request)
    columns, meta = {}, {}
    raw = file.file.read(campus_profiles.IMPORT_MAX_BYTES + 1)
    with security.connect_as(user) as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "登录已失效")
        # The teacher's own college stands in where the sheet names none (and overrides what it names).
        default = campus_store.profile(db, user)["department"] if user["role"] == "teacher" else ""
        if user["role"] == "teacher" and not default:
            raise HTTPException(403, "当前账号没有所属学院，不能导入名册")
        records = parse_account_workbook(raw, default, columns, meta)
        if any(r.role != "student" for r in records):
            raise HTTPException(422, "教师只能导入学生名册；教师账号请由管理员导入")
        token = campus_profiles.receipt(raw, [[r.login, r.name] for r in records], columns)
        rows = roster_rows_with_credentials(records)
        result = db.execute("SELECT ssap_roster_import(%s,%s,%s,%s)",
                            ("", Jsonb(rows), (file.filename or "名册.xlsx")[:200], True)).fetchone()[0]
        if preview:
            labels = campus_profiles.LABELS | campus_profiles.ROSTER_FIELDS
            private = {labels[k] for k in campus_profiles.PRIVATE_PREVIEW_FIELDS}
            shown = [{**row, "changes": [c.partition(" ")[0] + "（新增或更新）" if c.partition(" ")[0] in private else c
                                     for c in row["changes"] if c]}
                     for row in result["rows"][:campus_profiles.PREVIEW_ROWS]]
            db.rollback()
            return {"count": len(result["rows"]), "rows": shown, "confirmation": token, "changed": result["changed"],
                    "sheet": meta["sheet"], "unread": meta["unread"], "department": user.get("department") or "",
                    "columns": [f"{key} → {labels.get(value, '忽略')}" for key, value in columns.items()]}
        if confirmation != token:
            raise HTTPException(409, "请重新预览名册后确认")
        done = db.execute("SELECT ssap_roster_import(%s,%s,%s,%s)",
                          ("", Jsonb(rows), (file.filename or "名册.xlsx")[:200], False)).fetchone()[0]
        audit((db, user), "roster-import", f"{file.filename}:{done['changed']}")
    return {"count": len(done["rows"]), "changed": done["changed"]}


@router.post("/admin/records")
def import_records(file: UploadFile, preview: bool = True, confirmation: str = "",
                   mapping: str = "", recognize: bool = False, ctx=admin_context):
    return campus_profiles.import_records(ctx, file, preview, confirmation, mapping, recognize)


class MaintenanceRequest(BaseModel):
    operation: Literal["archive", "cleanup", "both"]


class MaintenanceSchedule(BaseModel):
    frequency: Literal["off", "daily", "weekly"]
    weekday: int = Field(ge=1, le=7)
    clock: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


@router.get("/admin/maintenance")
def maintenance_settings(ctx=admin_context):
    with ctx[0].cursor(row_factory=dict_row) as cur:
        settings = cur.execute("""SELECT frequency,weekday,to_char(at_time,'HH24:MI') AS clock,next_run,
            (SELECT id FROM knowledge_runs WHERE state IN ('queued','running')) AS active
            FROM knowledge_schedule""").fetchone()
    return dict(settings, configured=campus_maintenance.configured())


@router.put("/admin/maintenance/schedule")
def configure_maintenance(item: MaintenanceSchedule, ctx=admin_context):
    at = time.fromisoformat(item.clock)
    upcoming = campus_maintenance.next_run(item.frequency, item.weekday, at, datetime.now(BEIJING))
    ctx[0].execute("""UPDATE knowledge_schedule SET frequency=%s,weekday=%s,at_time=%s,next_run=%s""",
                   (item.frequency, item.weekday, at, upcoming))
    audit(ctx, "maintenance-schedule", item.model_dump_json())
    return maintenance_settings(ctx)


@router.post("/admin/maintenance", status_code=202)
def start_maintenance(item: MaintenanceRequest, ctx=admin_context):
    if not campus_maintenance.configured():
        raise HTTPException(503, "知识库维护工作流尚未配置，请检查 Dify 部署")
    job = campus_maintenance.enqueue(ctx[0], item.operation, "manual")
    if not job:
        raise HTTPException(409, "已有维护任务在执行，请在任务管理中查看")
    audit(ctx, "maintenance-start", f"{job[0]} {item.operation}")
    return {"id": job[0]}


class Clock(BaseModel):
    enabled: bool = True
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


@router.put("/admin/tasks/{job}/schedule")
def schedule(job: int, item: Clock, ctx=admin_context):
    row = (
        ctx[0]
        .execute(
            """UPDATE web_collections SET daily=%s,daily_time=%s::time,
        next_run=CASE WHEN state IN ('done','partial','failed') THEN ssap_next_daily(%s::time)
        ELSE next_run END WHERE id=%s RETURNING next_run""",
            (item.enabled, item.time, item.time, job),
        )
        .fetchone()
    )
    if not row:
        raise HTTPException(404, "任务不存在")
    audit(ctx, "schedule", f"{job} {item.time} UTC+8")
    return {"next_run": row[0]}


@router.get("/admin/dashboard")
def dashboard(ctx=admin_context):
    db = ctx[0]
    with db.cursor(row_factory=dict_row) as cur:
        counts = cur.execute("""
            WITH day AS (SELECT (now() AT TIME ZONE 'Asia/Shanghai')::date AS value),
            bounds AS (
                SELECT value, value::timestamp AT TIME ZONE 'Asia/Shanghai' AS starts,
                       (value+1)::timestamp AT TIME ZONE 'Asia/Shanghai' AS ends
                FROM day
            )
            SELECT (SELECT count(*) FROM accounts WHERE active) AS users,
                   (SELECT count(*) FROM material_review_tickets WHERE status='pending') AS pending,
                   (SELECT count(*) FROM campus_versions v
                    JOIN campus_documents d ON d.key=v.document
                    JOIN campus_sources s ON s.key=d.source
                    JOIN material_review_tickets t ON t.version_id=v.id
                    WHERE v.state='published' AND s.active AND NOT t.is_synthetic
                      AND v.effective_on<=bounds.value
                      AND (v.expires_on IS NULL OR v.expires_on>=bounds.value)
                      AND (EXISTS (SELECT 1 FROM web_pages p WHERE p.ticket=t.id)
                           OR EXISTS (SELECT 1 FROM web_revisions r WHERE r.ticket=t.id)
                           -- Keep provenance when collection history has been removed.
                           OR (t.document ~ '^web-[0-9a-f]{48}$' AND t.version ~ '^web-[0-9]+-[0-9a-f]{12}$'))
                      AND EXISTS (SELECT 1 FROM campus_dify_index i WHERE i.version_id=v.id AND i.ready)
                      AND EXISTS (SELECT 1 FROM campus_audit a WHERE a.action='publish'
                                  AND a.target=v.document||':'||v.version
                                  AND a.recorded_at>=bounds.starts AND a.recorded_at<bounds.ends)
                      AND NOT EXISTS (
                          SELECT 1 FROM campus_versions old
                          JOIN campus_audit a ON a.action='publish' AND a.target=old.document||':'||old.version
                          WHERE old.document=v.document AND a.recorded_at<bounds.starts
                      )) AS collected_today
            FROM bounds
        """).fetchone()
        counts["daily_updates"] = cur.execute("""
            WITH bounds AS (SELECT (now() AT TIME ZONE 'Asia/Shanghai')::date AS day),
            daily AS (
                SELECT (a.recorded_at AT TIME ZONE 'Asia/Shanghai')::date AS day,
                       count(DISTINCT v.id) AS n
                FROM campus_audit a
                JOIN campus_versions v ON a.target=v.document||':'||v.version
                CROSS JOIN bounds
                WHERE a.action='publish'
                  AND a.recorded_at >= ((bounds.day-6)::timestamp AT TIME ZONE 'Asia/Shanghai')
                  AND a.recorded_at < ((bounds.day+1)::timestamp AT TIME ZONE 'Asia/Shanghai')
                GROUP BY 1
            )
            SELECT bounds.day - days.n AS day, coalesce(daily.n,0) AS n
            FROM bounds CROSS JOIN generate_series(0,6) AS days(n)
            LEFT JOIN daily ON daily.day=bounds.day - days.n ORDER BY 1
        """).fetchall()
        counts["categories"] = cur.execute("""
            SELECT category AS label, count(*) AS n
            FROM campus_versions WHERE state='published'
            GROUP BY category ORDER BY n DESC, label
        """).fetchall()
        counts["published"] = sum(row["n"] for row in counts["categories"])
        return counts


@router.get("/admin/material-changes")
def material_changes(
    q: str = Query("", max_length=120),
    category: str = Query("", max_length=40),
    start: date | None = None,
    end: date | None = None,
    offset: int = Query(0, ge=0, le=100000),
    ctx=admin_context,
    latest_only: bool = False,
):
    if start and end and start > end:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    db = ctx[0]
    rows = db.cursor(row_factory=dict_row).execute("""
        WITH events AS (
            SELECT 'audit:' || a.id AS event_id, a.recorded_at AS happened_at, a.action,
                   v.id AS version_id
            FROM campus_audit a
            JOIN campus_versions v ON a.target=v.document||':'||v.version
            WHERE a.action IN ('material-submit','import-files','publish-request','publish')
            UNION ALL
            SELECT 'audit:' || a.id, a.recorded_at, a.action, v.id
            FROM campus_audit a
            JOIN campus_versions v ON split_part(a.target,' ',1)=v.id::text
            WHERE a.action IN ('material-access','material-settings','admin-withdraw')
            UNION ALL
            SELECT 'table:' || d.id, d.uploaded_at, 'table-upload', d.catalog_id
            FROM campus_data_versions d WHERE d.catalog_id IS NOT NULL
        )
        SELECT event_id,happened_at,action,title,document,version,category FROM (
        SELECT e.event_id, e.happened_at, e.action, v.title, v.document, v.version, v.category,
               row_number() OVER (PARTITION BY v.id ORDER BY e.happened_at DESC,
                   split_part(e.event_id,':',2)::bigint DESC) AS sequence_number
        FROM events e JOIN campus_versions v ON v.id=e.version_id
        WHERE (%(category)s='' OR v.category=%(category)s)
          AND (%(start)s::date IS NULL OR e.happened_at >= (%(start)s::date::timestamp AT TIME ZONE 'Asia/Shanghai'))
          AND (%(end)s::date IS NULL OR e.happened_at < ((%(end)s::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai'))
          AND (%(q)s='' OR strpos(lower(concat_ws(' ',v.title,v.document,v.version,v.body,
                 v.search_summary,array_to_string(v.keywords || v.admin_tags,' '))),lower(%(q)s))>0)
        ) latest WHERE NOT %(latest_only)s OR sequence_number=1
        ORDER BY happened_at DESC,event_id DESC LIMIT 21 OFFSET %(offset)s
    """, {"q": q.strip(), "category": category, "start": start, "end": end, "offset": offset, "latest_only": latest_only}).fetchall()
    categories = [row[0] for row in db.execute("SELECT DISTINCT category FROM campus_versions ORDER BY 1")]
    return {"items": rows[:20], "categories": categories, "has_more": len(rows) > 20}


MATERIAL_ORDER = {
    "title": "v.title", "uploader": "a.login", "scope": "v.department",
    "state": "v.state", "effective_on": "v.effective_on",
}


@router.get("/admin/material-filters")
def material_filters(ctx=admin_context):
    db = ctx[0]
    return {
        "categories": [r[0] for r in db.execute("SELECT DISTINCT category FROM campus_versions ORDER BY 1")],
        "tags": [r[0] for r in db.execute("SELECT DISTINCT unnest(admin_tags) AS tag FROM campus_versions ORDER BY 1")],
    }


@router.get("/admin/materials")
def inventory(
    q: str = Query("", max_length=120), offset: int = Query(0, ge=0),
    category: str = Query("", max_length=40), tag: str = Query("", max_length=40),
    state: Literal["", "pending", "published", "archived", "superseded", "withdrawn"] = "",
    scope: Literal["", "campus", "department", "position"] = "",
    validity: Literal["", "current", "future", "expired"] = "",
    sort: Literal["title", "uploader", "scope", "state", "effective_on"] | None = None,
    direction: Literal["asc","desc"] = "desc",
    ctx=admin_context,
):
    order = MATERIAL_ORDER[sort] if sort else "v.id"
    order_dir = "ASC" if direction == "asc" else "DESC"
    day = today()
    filters = """(%(category)s='' OR v.category=%(category)s)
          AND (%(tag)s='' OR %(tag)s=ANY(v.admin_tags))
          AND (%(state)s='' OR v.state=%(state)s)
          AND (%(scope)s='' OR %(scope)s=CASE WHEN v.position<>'' THEN 'position'
                WHEN v.department<>'' THEN 'department' ELSE 'campus' END)
          AND (%(validity)s='' OR %(validity)s=CASE WHEN v.effective_on>%(day)s THEN 'future'
                WHEN v.state='archived' OR v.expires_on<%(day)s THEN 'expired' ELSE 'current' END)"""
    ordering = f"{order} {order_dir} NULLS LAST, v.id DESC" if sort else f"v.id {order_dir}"
    # The uploader lookup consults the original and audit log. Only a search or
    # uploader sort needs it before pagination. Project IDs only, never page bodies.
    window = f"ORDER BY {ordering} LIMIT 50 OFFSET %(offset)s"
    if q.strip() or sort == "uploader":
        source = "campus_versions v"
        if q.strip():
            filters += """ AND strpos(lower(concat_ws(' ',v.document,v.title,v.version,v.category,a.login,
            array_to_string(v.keywords || v.admin_tags,' '))),lower(%(q)s))>0"""
        tail = f"WHERE {filters} {window}"
    else:
        source = f"""(SELECT v.id FROM campus_versions v WHERE {filters} {window}) page
                     JOIN campus_versions v ON v.id=page.id"""
        tail = f"ORDER BY {ordering}"
    return ctx[0].cursor(row_factory=dict_row).execute(
        f"""SELECT v.id,v.document,v.version,v.title,v.category,v.admin_tags,
        v.state,v.department,v.position,v.audience_roles,v.effective_on,v.expires_on,
        to_char(v.event_cutoff AT TIME ZONE 'Asia/Shanghai','HH24:MI') AS event_time, a.login,a.role,s.department AS source_department,d.id AS table_id
        FROM {source} JOIN campus_documents doc ON doc.key=v.document JOIN campus_sources s ON s.key=doc.source
        LEFT JOIN campus_data_versions d ON d.catalog_id=v.id
        LEFT JOIN accounts a ON a.id=coalesce(d.uploaded_by,
            (SELECT m.uploaded_by FROM material_originals m WHERE m.key=split_part(v.original_url,'/originals/',2)),
            (SELECT c.id FROM campus_audit log JOIN accounts c ON c.id::text=log.operator
             WHERE log.action='material-submit' AND log.target=v.document||':'||v.version ORDER BY log.id LIMIT 1))
        {tail}""",
        dict(q=q.strip(), offset=offset, category=category, tag=tag, state=state,
             scope=scope, validity=validity, day=day),
    ).fetchall()


@router.get("/admin/materials/{vid}")
def material_detail(vid: int, ctx=admin_context):
    db = ctx[0]
    with db.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""
            SELECT v.id,v.document,v.version,v.title,v.category,v.admin_tags,v.keywords,
              v.state,v.department,v.position,v.audience_roles,v.effective_on,v.expires_on,
              to_char(v.event_cutoff AT TIME ZONE 'Asia/Shanghai','HH24:MI') AS event_time,
              v.body,v.original_url,v.publisher,s.name AS source_name,
              v.state IN ('published','archived') AND s.active AND v.wall_observation_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM campus_data_versions WHERE catalog_id=v.id)
              AND NOT EXISTS (SELECT 1 FROM campus_wall_observations WHERE catalog_id=v.id) AS editable
            FROM campus_versions v JOIN campus_documents d ON d.key=v.document
            JOIN campus_sources s ON s.key=d.source WHERE v.id=%s
        """, (vid,)).fetchone()
        if not row:
            raise HTTPException(404, "未找到资料版本")
        row["versions"] = cur.execute("""
            SELECT id,title,version,state,effective_on,expires_on,
                   to_char(event_cutoff AT TIME ZONE 'Asia/Shanghai','HH24:MI') AS event_time FROM campus_versions
            WHERE document=%s ORDER BY id DESC
        """, (row["document"],)).fetchall()
    return row


class Visibility(BaseModel):
    roles: list[Literal["student", "teacher"]] = Field(min_length=1, max_length=2)
    department: str = Field(max_length=100)
    position: str = Field(max_length=100)


@router.put("/admin/materials/{vid}")
def visibility(vid: int, item: Visibility, ctx=admin_context):
    db = ctx[0]
    if len(set(item.roles)) != len(item.roles):
        raise HTTPException(422, "身份不能重复")
    if item.position and ("student" in item.roles or not item.department):
        raise HTTPException(422, "岗位资料请指定学院并仅授权教师")
    row = db.execute(
        """UPDATE campus_versions v SET department=%s,position=%s,audience_roles=%s,
        audience=%s FROM campus_documents doc JOIN campus_sources s ON s.key=doc.source
        WHERE v.id=%s AND doc.key=v.document AND (%s='' OR s.department='' OR s.department=%s)
        AND v.state='published' AND v.wall_observation_id IS NULL
        AND NOT EXISTS (SELECT 1 FROM campus_data_versions WHERE catalog_id=v.id)
        AND NOT EXISTS (SELECT 1 FROM campus_wall_observations WHERE catalog_id=v.id)
        RETURNING v.document""",
        (
            item.department,
            item.position,
            item.roles,
            "在校师生"
            if len(item.roles) == 2
            else "教师"
            if item.roles == ["teacher"]
            else "学生",
            vid,
            item.department,
            item.department,
        ),
    ).fetchone()
    if not row:
        raise HTTPException(
            409, "请核对来源学院和发布状态，业务表格和校园墙保留专用权限"
        )
    db.execute(
        "UPDATE campus_dify_index SET ready=false,validity_tagged=false,next_attempt=now() WHERE version_id=%s",
        (vid,),
    )
    audit(ctx, "material-access", f"{vid} {item.model_dump_json()}")
    return {"saved": True}


class MaterialSettings(Visibility):
    effective_on: date
    expires_on: date | None = None
    admin_tags: list[str] = Field(default_factory=list, max_length=20)


@router.put("/admin/materials/{vid}/settings")
def edit_material_settings(vid: int, item: MaterialSettings, ctx=admin_context):
    db = ctx[0]
    item.department = item.department.strip()
    item.position = item.position.strip()
    tags = list(dict.fromkeys(tag.strip() for tag in item.admin_tags if tag.strip()))
    if any(len(tag)>40 for tag in tags):
        raise HTTPException(422, "每个标签最多 40 个字")
    if len(set(item.roles)) != len(item.roles):
        raise HTTPException(422, "身份不能重复")
    if item.expires_on and item.expires_on < item.effective_on:
        raise HTTPException(422, "失效日期不能早于生效日期")
    if item.position and ("student" in item.roles or not item.department):
        raise HTTPException(422, "岗位资料请指定学院并仅授权教师")
    doc = db.execute("""
        SELECT d.key FROM campus_documents d JOIN campus_versions v ON v.document=d.key
        WHERE v.id=%s FOR UPDATE OF d
    """, (vid,)).fetchone()
    if not doc:
        raise HTTPException(404, "未找到资料版本")
    with db.cursor(row_factory=dict_row) as cur:
        old = cur.execute("""
            SELECT v.department,v.position,v.audience_roles,v.effective_on,v.expires_on,v.admin_tags,v.category,
                   s.department AS source_department
            FROM campus_versions v JOIN campus_documents d ON d.key=v.document
            JOIN campus_sources s ON s.key=d.source
            WHERE v.id=%s AND v.state IN ('published','archived') AND s.active AND v.wall_observation_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM campus_data_versions WHERE catalog_id=v.id)
              AND NOT EXISTS (SELECT 1 FROM campus_wall_observations WHERE catalog_id=v.id)
            FOR UPDATE OF v FOR SHARE OF s
        """, (vid,)).fetchone()
    if not old:
        raise HTTPException(409, "只可编辑已发布或已归档的普通资料")
    # A material filed under a college's source may be opened to the whole school or stay with that
    # college; the source's college does not hand it to another one.
    if item.department and old["source_department"] and old["source_department"] != item.department:
        raise HTTPException(422, "可见学院必须与已登记来源一致，留空则为全校")
    if old["category"] in ("工作资料","学生信息","校园热点") and item.roles != ["teacher"]:
        raise HTTPException(422, "该类别只能授权教师")
    after = dict(department=item.department, position=item.position, audience_roles=item.roles,
                 effective_on=item.effective_on, expires_on=item.expires_on, admin_tags=tags)
    if all(old[k] == value for k, value in after.items()):
        return {"saved": True}
    label = "在校师生" if len(item.roles) == 2 else "教师" if item.roles == ["teacher"] else "学生"
    db.execute("""
        UPDATE campus_versions SET department=%(department)s, position=%(position)s,
          audience_roles=%(audience_roles)s, audience=%(label)s,
          effective_on=%(effective_on)s, expires_on=%(expires_on)s, freshness_due=NULL,
          deadline_reviewed=deadline_reviewed OR expires_on IS DISTINCT FROM %(expires_on)s, admin_tags=%(admin_tags)s
        WHERE id=%(id)s
    """, {**after, "id": vid, "label": label})
    # Management tags are for the admin list, not prompt text or search expansion.
    if any(old[k] != after[k] for k in after if k != "admin_tags"):
        db.execute("""
            UPDATE campus_dify_index SET ready=false,validity_tagged=false,next_attempt=now()
            WHERE version_id=%s
        """, (vid,))
    audit(ctx, "material-settings", f"{vid} " + json.dumps(
        {"before": {k:old[k] for k in after}, "after": after}, ensure_ascii=False, default=str))
    return {"saved": True}


@router.delete("/admin/materials/{vid}")
def remove(vid: int, ctx=admin_context):
    db = ctx[0]
    data = db.execute(
        "SELECT id,department,uploaded_by FROM campus_data_versions WHERE catalog_id=%s",
        (vid,),
    ).fetchone()
    if data:
        campus_analysis.revoke(
            db, {"department": data[1], "account_id": data[2]}, data[0]
        )
    elif not db.execute(
        "UPDATE campus_versions SET state='withdrawn' WHERE id=%s AND state<>'withdrawn'",
        (vid,),
    ).rowcount:
        raise HTTPException(409, "版本不存在或已经撤回")
    db.execute(
        "UPDATE campus_dify_index SET requested_by=NULL,next_attempt=now() WHERE version_id=%s",
        (vid,),
    )
    audit(ctx, "admin-withdraw", vid)
    return {"removed": True}





def cipher():
    if not os.getenv("SSAP_AI_KEY"):
        raise HTTPException(503, "请通过启动脚本生成模型加密密钥")
    return Fernet(os.environ["SSAP_AI_KEY"].encode())


class Model(BaseModel):
    provider: str
    model: str = Field(pattern=r"^[a-zA-Z0-9._:/-]{1,120}$")
    secret: str = Field(default="", max_length=1024, pattern=r"^[!-~]*$")
    input_rate: Decimal = Field(ge=0, le=1000000)
    output_rate: Decimal = Field(ge=0, le=1000000)
    api_url: str = Field(default="", max_length=320)
    peak_input_rate: Decimal | None = Field(default=None, ge=0, le=1000000)
    peak_output_rate: Decimal | None = Field(default=None, ge=0, le=1000000)
    peak_start: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    peak_end: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


def resolve_url(provider, api_url="", db=None):
    """The API root for a provider. Presets are fixed; 自定义 carries its own stored or submitted root."""
    if provider == campus_ai_billing.CUSTOM:
        if not api_url and db is not None:
            row = db.execute("SELECT api_url FROM admin_ai WHERE provider=%s", (provider,)).fetchone()
            api_url = row[0] if row else ""
        try:
            return campus_ai_billing.canonical(api_url or "")
        except ValueError as exc:
            raise HTTPException(422, "请填写自定义服务的 OpenAI 兼容 API 地址") from exc
    return PROVIDERS[provider][0]


def check_peak(item):
    if (item.peak_start is None) != (item.peak_end is None):
        raise HTTPException(422, "高峰时段的起止时间须同时填写")
    if item.peak_start is not None and (item.peak_input_rate is None or item.peak_output_rate is None):
        raise HTTPException(422, "填写高峰时段后请同时填写高峰单价")
    if item.peak_start is not None and item.peak_start == item.peak_end:
        raise HTTPException(422, "高峰时段起止时间不能相同")


@router.put("/admin/ai")
def configure(item: Model, ctx=admin_context):
    db = ctx[0]
    if item.provider not in PROVIDERS:
        raise HTTPException(422, "请选择预设服务商")
    check_peak(item)
    url = resolve_url(item.provider, item.api_url, db)
    if item.secret:
        secret = cipher().encrypt(item.secret.encode())
    else:
        row = db.execute(
            "SELECT secret FROM admin_ai WHERE provider=%s", (item.provider,)
        ).fetchone()
        if not row:
            raise HTTPException(422, "首次配置请填写 API Key")
        secret = row[0]
    db.execute(
        """INSERT INTO admin_ai(provider,model,secret,input_rate,output_rate,api_url,
               peak_input_rate,peak_output_rate,peak_start,peak_end)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(provider) DO UPDATE SET model=excluded.model,secret=excluded.secret,input_rate=excluded.input_rate,
        output_rate=excluded.output_rate,api_url=excluded.api_url,peak_input_rate=excluded.peak_input_rate,
        peak_output_rate=excluded.peak_output_rate,peak_start=excluded.peak_start,peak_end=excluded.peak_end,
        checked_at=NULL,connected=NULL""",
        (item.provider, item.model, secret, item.input_rate, item.output_rate,
         url if item.provider == campus_ai_billing.CUSTOM else None,
         item.peak_input_rate, item.peak_output_rate, item.peak_start, item.peak_end),
    )
    audit(ctx, "ai-config", item.provider)
    return {"saved": True}


def record_usage(db, provider, model, usage, rates=None, peak=None, *, account=None, kind=None, app=None):
    """rates is (input_rate, output_rate) in CNY per million tokens; peak is the optional
    (peak_input_rate, peak_output_rate, peak_start, peak_end). The tier follows the request's Beijing
    time, so an off-peak call is never billed at the peak rate.

    ``account`` is the signed-in user the tokens were spent for (the principal of a chat turn), so that
    the usage can be followed per user; ``kind`` says what the call was (chat, test) and ``app`` which
    application made it."""
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    cost, currency = usage.get("total_price"), usage.get("currency")
    if provider == "OpenRouter" and usage.get("cost") is not None:
        cost, currency = usage["cost"], "USD"
    if cost is None and prompt is not None and completion is not None:
        chosen = rates
        if peak and all(v is not None for v in peak[:2]) and campus_ai_billing.peak_tier(peak[2], peak[3], datetime.now(BEIJING)) == "peak":
            chosen = peak[:2]
        if chosen and any(chosen):
            cost, currency = (chosen[0] * prompt + chosen[1] * completion) / 1_000_000, "CNY"
    db.execute(
        """INSERT INTO ai_usage(provider,model,prompt,completion,cost,currency,account_id,login,role,kind,app)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            provider,
            model,
            prompt,
            completion,
            cost or (0 if cost == 0 else None),
            currency,
            account.get("account_id") if account else None,
            account.get("login") if account else None,
            account.get("role") if account else None,
            kind,
            app,
        ),
    )


@router.get("/admin/ai")
def models(ctx=admin_context):
    cur = ctx[0].cursor(row_factory=dict_row)
    return {
        "presets": PROVIDERS,
        "addresses": campus_ai_billing.URLS,
        "settings": cur.execute("""SELECT provider,model,input_rate,output_rate,checked_at,connected,
               api_url,peak_input_rate,peak_output_rate,peak_start,peak_end
        FROM admin_ai ORDER BY provider""").fetchall(),
        "usage": cur.execute("""SELECT provider,model,currency,count(*) AS calls,
        sum(prompt) AS prompt,sum(completion) AS completion,sum(cost) AS cost FROM ai_usage
        GROUP BY provider,model,currency ORDER BY provider,model""").fetchall(),
    }


@router.get("/admin/ai/usage")
def usage_report(
    days: int = Query(7, ge=7, le=90), model: str = Query("", max_length=120), ctx=admin_context,
):
    db = ctx[0]
    with db.cursor(row_factory=dict_row) as cur:
        params = {"days": days, "model": model}
        model_options = [r["model"] for r in cur.execute("SELECT DISTINCT model FROM ai_usage ORDER BY model")]
        daily = cur.execute("""
            WITH local_day AS (SELECT (now() AT TIME ZONE 'Asia/Shanghai')::date AS day),
            dates AS (SELECT day - n AS day FROM local_day, generate_series(0, %(days)s-1) AS n),
            groups AS (
                SELECT (recorded_at AT TIME ZONE 'Asia/Shanghai')::date AS day,
                       count(*) AS calls, coalesce(sum(prompt),0)+coalesce(sum(completion),0) AS tokens,
                       sum(prompt) AS prompt, sum(completion) AS completion,
                       count(*) FILTER (WHERE prompt IS NULL OR completion IS NULL) AS incomplete
                FROM ai_usage,local_day
                WHERE recorded_at>=((local_day.day-(%(days)s-1))::timestamp AT TIME ZONE 'Asia/Shanghai')
                  AND (%(model)s='' OR model=%(model)s)
                GROUP BY 1
            )
            SELECT d.day,coalesce(g.calls,0) AS calls,coalesce(g.tokens,0) AS tokens,g.prompt,g.completion,
                coalesce(g.incomplete,0) AS incomplete FROM dates d LEFT JOIN groups g USING(day) ORDER BY 1
        """, params).fetchall()
        providers = cur.execute("""
            SELECT provider,model,currency,count(*) AS calls,sum(prompt) AS prompt,
                   sum(completion) AS completion,sum(cost) AS cost
            FROM ai_usage WHERE recorded_at>=(((now() AT TIME ZONE 'Asia/Shanghai')::date-(%(days)s-1))
                    ::timestamp AT TIME ZONE 'Asia/Shanghai')
              AND (%(model)s='' OR model=%(model)s)
            GROUP BY provider,model,currency ORDER BY calls DESC, provider,model
        """, params).fetchall()
        # Who spent it: every recorded chat turn carries the signed-in account (2026-12-18 onward).
        users = cur.execute("""
            SELECT u.account_id, coalesce(a.login, u.login) AS login, a.name, coalesce(a.role, u.role) AS role,
                   u.app, u.currency, count(*) AS calls, sum(u.prompt) AS prompt,
                   sum(u.completion) AS completion, sum(u.cost) AS cost
            FROM ai_usage u LEFT JOIN accounts a ON a.id=u.account_id
            WHERE u.account_id IS NOT NULL AND u.recorded_at>=(((now() AT TIME ZONE 'Asia/Shanghai')::date-(%(days)s-1))
                    ::timestamp AT TIME ZONE 'Asia/Shanghai')
              AND (%(model)s='' OR u.model=%(model)s)
            GROUP BY u.account_id, a.login, a.name, a.role, u.login, u.role, u.app, u.currency
            ORDER BY coalesce(sum(u.prompt),0)+coalesce(sum(u.completion),0) DESC, u.account_id LIMIT 200
        """, params).fetchall()
    rate_info = None
    if any(str(r["currency"]).upper() == "USD" and r["cost"] is not None for r in providers):
        db.commit()  # No writes; avoid retaining the session lock during exchange-rate lookup.
        _, rate_info = campus_ai_billing.status(campus_ai_billing.usd_to_cny)
    for r in providers + users:
        currency = str(r.pop("currency")).upper()
        cost = r.pop("cost")
        r["cost_cny"] = None
        r["converted"] = False
        if cost is not None and currency in ("CNY", "RMB"):
            r["cost_cny"] = cost
        elif cost is not None and currency == "USD" and rate_info:
            r["cost_cny"] = cost * rate_info[0]
            r["converted"] = True
        r["cost_unconverted"] = cost is not None and r["cost_cny"] is None
    return {"model_options": model_options, "daily": daily, "providers": providers, "users": users,
            "fx_date": rate_info[1] if rate_info else None}


class ModelDiscovery(BaseModel):
    api_url: str = Field(max_length=320)
    secret: str = Field(default="", max_length=1024, pattern=r"^[!-~]*$")


@router.post("/admin/ai/discover")
def discover(item: ModelDiscovery, ctx=admin_context):
    try:
        provider = campus_ai_billing.provider_for(item.api_url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    key = item.secret
    if not key:
        row = ctx[0].execute("SELECT secret FROM admin_ai WHERE provider=%s", (provider,)).fetchone()
        if not row:
            raise HTTPException(422, "首次配置请填写 API Key")
        key = cipher().decrypt(bytes(row[0])).decode()
    audit(ctx, "ai-discover", provider)
    ctx[0].commit()  # Release the session lock before contacting service providers.
    return campus_ai_billing.snapshot(provider, key, item.api_url)


@router.post("/admin/ai/{provider}/inspect")
def inspect_provider(provider: str, item: Model, kind: Literal["models", "test"], ctx=admin_context):
    if provider not in PROVIDERS or item.provider != provider:
        raise HTTPException(422, "请选择预设服务商")
    db = ctx[0]
    key = item.secret
    if not key:
        row = db.execute("SELECT secret FROM admin_ai WHERE provider=%s", (provider,)).fetchone()
        if not row:
            raise HTTPException(422, "请填写 API Key 或使用已保存的密钥")
        key = cipher().decrypt(bytes(row[0])).decode()
    started = monotonic()
    url = resolve_url(provider, item.api_url, db)
    headers = {"Authorization": "Bearer " + key}
    result = {"provider": provider, "model": item.model, "kind": kind, "ok": False}
    if provider == campus_ai_billing.CUSTOM:
        result["api_url"] = url
    audit(ctx, "ai-inspect-" + kind, provider)
    try:
        if kind == "models":
            response = httpx.get(url + "/models", headers=headers, timeout=10, follow_redirects=False)
        else:
            response = httpx.post(url + "/chat/completions", headers=headers, timeout=25, follow_redirects=False,
                                  json={"model": item.model,
                                        "messages": [{"role":"user", "content":"请仅回复 OK"}],
                                        **campus_ai_billing.output_limit(provider, 16)})
        response.raise_for_status()
        data = response.json()
        if kind == "models":
            rows = data.get("data", [])
            if not isinstance(rows, list):
                raise ValueError("invalid model list")
            result["models"] = sorted({r["id"] for r in rows if isinstance(r, dict)
                                       and isinstance(r.get("id"),str) and 0 < len(r["id"]) <= 120})[:300]
        else:
            usage = data.get("usage")
            record_usage(db, provider, item.model, usage if isinstance(usage,dict) else {},
                         (item.input_rate, item.output_rate),
                         (item.peak_input_rate, item.peak_output_rate, item.peak_start, item.peak_end),
                         account=ctx[1], kind="test")
            response_text = data["choices"][0]["message"].get("content")
            if not isinstance(response_text,str) or not response_text.strip():
                raise ValueError("empty completion")
        result["ok"] = True
        result["message"] = ("模型列表已读取" if result.get("models") else "服务商未返回模型，可手动填写") if kind == "models" else "已收到模型回复，配置未保存"
    except httpx.HTTPStatusError as exc:
        result["message"] = f"服务商返回 HTTP {exc.response.status_code}；请核对密钥、模型和账户状态"
    except httpx.TimeoutException:
        result["message"] = "服务商响应超时"
    except httpx.HTTPError:
        result["message"] = "未能连接服务商"
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        result["message"] = "服务商返回的格式不符合预期"
    result["duration_ms"] = round((monotonic() - started) * 1000)
    return result


@router.post("/admin/ai/{provider}/{action}")
def query(
    provider: str,
    action: Literal["check", "balance", "report"],
    ctx=admin_context,
):
    db = ctx[0]
    row = db.execute(
        "SELECT model,secret,input_rate,output_rate,api_url,peak_input_rate,peak_output_rate,peak_start,peak_end FROM admin_ai WHERE provider=%s",
        (provider,),
    ).fetchone()
    if not row or provider not in PROVIDERS:
        raise HTTPException(404, "请先配置模型")
    url = resolve_url(provider, row[4], db)
    headers = {"Authorization": "Bearer " + cipher().decrypt(bytes(row[1])).decode()}
    if action == "balance" and provider != "DeepSeek":
        raise HTTPException(422, "该服务商请在控制台查询余额")
    audit(ctx, "ai-" + action, provider)
    try:
        if action == "balance":
            response = httpx.get(url + "/user/balance", headers=headers, timeout=10, follow_redirects=False)
        else:
            question = (
                "请仅回复 OK"
                if action == "check"
                else "请根据以下学工平台汇总数字，简要列出管理建议，不推测未提供的数据。"
                + str(dashboard(ctx))
            )
            response = httpx.post(
                url + "/chat/completions",
                headers=headers,
                timeout=45,
                follow_redirects=False,
                json={
                    "model": row[0],
                    "messages": [{"role": "user", "content": question}],
                    **campus_ai_billing.output_limit(provider, 16 if action == "check" else 800),
                },
            )
        response.raise_for_status()
        data = response.json()
        if action == "balance":
            return {
                "message": " · ".join(
                    f"{v['currency']} {v['total_balance']}"
                    for v in data["balance_infos"]
                )
            }
        message = data["choices"][0]["message"]["content"]
        record_usage(db, provider, row[0], data.get("usage") or {}, (row[2], row[3]),
                     (row[5], row[6], row[7], row[8]), account=ctx[1], kind="test")
        db.execute(
            "UPDATE admin_ai SET checked_at=now(),connected=true WHERE provider=%s",
            (provider,),
        )
        return {"message": message if action == "report" else "连接成功"}
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        if action != "balance":
            db.execute(
                "UPDATE admin_ai SET checked_at=now(),connected=false WHERE provider=%s",
                (provider,),
            )
        code = (
            exc.response.status_code
            if isinstance(exc, httpx.HTTPStatusError)
            else "网络或响应格式异常"
        )
        return {"message": f"请求失败，{code}"}
