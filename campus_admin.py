"""Administration, self service and first-login password changes."""

import hmac
import os
import secrets
from decimal import Decimal
from io import BytesIO
from typing import Literal
from zipfile import BadZipFile, ZipFile

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

import campus_analysis
import campus_material_review
import campus_operations
import identity

router = APIRouter(prefix="/api")


def initialize(db):
    password = os.getenv("SSAP_ADMIN_PASSWORD")
    if not password:
        return
    row = db.execute("SELECT id,role FROM accounts WHERE login='admin'").fetchone()
    if row:
        if row[1] != "admin":
            raise ValueError("admin 登录名已被占用，请先核实原账号")
        return
    # An operator may rename the bootstrap account (the console cannot change a login). Then
    # there is nothing to bootstrap, and SSAP_ADMIN_PASSWORD is no longer consulted.
    if db.execute("SELECT 1 FROM accounts WHERE role='admin'").fetchone():
        return
    if len(password) < 16:
        raise ValueError("SSAP_ADMIN_PASSWORD 至少需要 16 个字符")
    uid = db.execute(
        """INSERT INTO accounts(login,role,salt,digest,must_change,name)
        VALUES('admin','admin',%s,%s,true,'系统管理员') RETURNING id""",
        identity.credential(password),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO campus_access VALUES(%s,%s,'管理人员',true)",
        (uid, os.getenv("SSAP_ADMIN_DEPARTMENT", "信息学院")),
    )
    db.execute("INSERT INTO material_review_grants(account_id) VALUES(%s)", (uid,))


admin_user = Depends(identity.require_role("admin"))
current_user = Depends(identity.current)


def authorized(request: Request, user=admin_user):
    if request.method != "GET":
        campus_material_review.check_origin(request)
    with identity.connect() as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "登录已失效")
        yield db, user


admin_context = Depends(authorized)


def audit(ctx, action, target):
    db, user = ctx
    campus_operations.audit(db, action, str(target), user["login"])


class Password(BaseModel):
    current: str = Field(max_length=256)
    password: str = Field(min_length=12, max_length=256)


@router.post("/password")
def password(
    item: Password, request: Request, response: Response, user=current_user
):
    campus_material_review.check_origin(request)
    if not user:
        raise HTTPException(401, "请登录")
    if len(item.password.strip()) < 12 or item.password.strip() in (
        item.current.strip(),
        user["login"],
    ):
        raise HTTPException(422, "新密码不能使用原密码或账号")
    with identity.connect() as db:
        uid = user["account_id"]
        salt, digest = db.execute(
            "SELECT salt,digest FROM accounts WHERE id=%s FOR UPDATE", (uid,)
        ).fetchone()
        if identity.session_user(db, request, restricted=True) != user:
            raise HTTPException(401, "请重新登录")
        if not hmac.compare_digest(
            identity.password_hash(item.current, bytes(salt)), bytes(digest)
        ):
            raise HTTPException(403, "当前密码错误")
        db.execute(
            "UPDATE accounts SET salt=%s,digest=%s,must_change=false WHERE id=%s",
            (*identity.credential(item.password), uid),
        )
        db.execute("DELETE FROM sessions WHERE account_id=%s", (uid,))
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
    with identity.connect() as db:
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
    with identity.connect() as db:
        db.execute(
            "UPDATE accounts SET info=info || %s WHERE id=%s",
            (Jsonb(item.model_dump()), user["account_id"]),
        )
        audit((db, user), "edit-contact", user["account_id"])
    return {"saved": True}


class Account(Contact):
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


def save_account(ctx, item, uid=None):
    db = ctx[0]
    info = Jsonb(
        item.model_dump(
            include={"phone", "email", "grade", "major", "class_name", "work"}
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
            raise HTTPException(409, f"账号 {item.login} 已存在")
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
    audit(ctx, "save-account", uid)
    if item.role == "admin":
        db.execute(
            "INSERT INTO material_review_grants(account_id) VALUES(%s) ON CONFLICT DO NOTHING",
            (uid,),
        )
    return dict(result, id=uid)


@router.get("/admin/accounts")
def accounts(q: str = "", offset: int = 0, ctx=admin_context):
    return (
        ctx[0]
        .cursor(row_factory=dict_row)
        .execute(
            """SELECT a.id,a.login,a.role,a.name,a.active,
        a.must_change,a.info,c.department,c.position,c.insights,
        ARRAY(SELECT concat(g.department,' / ',g.position) FROM material_review_grants g
            WHERE g.account_id=a.id) AS grants FROM accounts a LEFT JOIN campus_access c
        ON c.account_id=a.id WHERE concat_ws(' ',a.login,a.name,c.department) ILIKE %s
        ORDER BY a.id DESC LIMIT 50 OFFSET %s""",
            ("%" + q + "%", max(offset, 0)),
        )
        .fetchall()
    )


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
    "学号": "login",
    "工号": "login",
    "姓名": "name",
    "学院": "department",
    "岗位": "position",
    "年级": "grade",
    "专业": "major",
    "班级": "class_name",
    "学生工作": "work",
    "电话": "phone",
    "邮箱": "email",
}


@router.post("/admin/import")
def import_accounts(file: UploadFile, ctx=admin_context):
    raw = file.file.read(5_000_001)
    if len(raw) > 5_000_000:
        raise HTTPException(413, "文件超过 5 MB")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 32_000_000:
                raise HTTPException(413, "工作簿展开后过大")
        book = load_workbook(BytesIO(raw), read_only=True)
        sheet = book.worksheets[0]
        if (sheet.max_row or 0) > 1001 or (sheet.max_column or 0) > 32:
            raise HTTPException(422, "最多 1000 条记录、32 列")
        rows = sheet.iter_rows(values_only=True)
        keys = [str(k).strip() for k in next(rows)]
        role = "student" if "学号" in keys else "teacher"
        if (
            len(set(keys)) != len(keys)
            or len({"学号", "工号"}.intersection(keys)) != 1
            or not {"姓名", "学院"} <= set(keys)
        ):
            raise HTTPException(422, "请提供学号或工号、姓名、学院，表头不得重复")
        records = []
        for n, row in enumerate(rows, 2):
            if all(v is None for v in row):
                continue
            fields = {
                HEADERS[k]: str(v).strip()
                for k, v in zip(keys, row)
                if k in HEADERS and v is not None
            }
            if not isinstance(
                row[keys.index("学号" if role == "student" else "工号")], str
            ):
                raise HTTPException(422, f"第 {n} 行请将账号保存为文本，保留前导零")
            records.append(Account(role=role, **fields))
        book.close()
    except (
        BadZipFile,
        InvalidFileException,
        ValueError,
        StopIteration,
        KeyError,
        IndexError,
        OSError,
    ) as exc:
        raise HTTPException(422, "请核对 Excel 文件及必填字段") from exc
    if not records or len(records) > 1000:
        raise HTTPException(422, "请提供 1 至 1000 条记录")
    for item in records:
        save_account(ctx, item)
    return {"count": len(records)}


class Clock(BaseModel):
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


@router.put("/admin/tasks/{job}/schedule")
def schedule(job: int, item: Clock, ctx=admin_context):
    row = (
        ctx[0]
        .execute(
            """UPDATE web_collections SET daily=true,daily_time=%s::time,
        next_run=CASE WHEN state IN ('done','partial','failed') THEN ssap_next_daily(%s::time)
        ELSE next_run END WHERE id=%s RETURNING next_run""",
            (item.time, item.time, job),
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
        counts = cur.execute("""SELECT (SELECT count(*) FROM accounts WHERE active) AS users,
            (SELECT count(*) FROM campus_versions WHERE state='published') AS published,
            (SELECT count(*) FROM material_review_tickets WHERE status='pending') AS pending,
            (SELECT count(*) FROM web_collections WHERE daily) AS daily""").fetchone()
        counts["categories"] = (
            cur.execute("""SELECT category AS label,count(*) AS n FROM campus_versions
            WHERE state='published' GROUP BY category ORDER BY n DESC""").fetchall()
        )
        counts["roles"] = cur.execute(
            "SELECT role AS label,count(*) AS n FROM accounts WHERE active GROUP BY role ORDER BY role"
        ).fetchall()
        return counts


@router.get("/admin/materials")
def inventory(q: str = "", offset: int = 0, ctx=admin_context):
    return (
        ctx[0]
        .cursor(row_factory=dict_row)
        .execute(
            """SELECT v.id,v.document,v.version,v.title,v.category,
        v.state,v.department,v.position,v.audience_roles,v.effective_on,v.expires_on,
        a.login,a.role,s.department AS source_department,d.id AS table_id
        FROM campus_versions v JOIN campus_documents doc ON doc.key=v.document JOIN campus_sources s ON s.key=doc.source
        LEFT JOIN campus_data_versions d ON d.catalog_id=v.id
        LEFT JOIN accounts a ON a.id=coalesce(d.uploaded_by,
            (SELECT m.uploaded_by FROM material_originals m WHERE m.key=split_part(v.original_url,'/originals/',2)),
            (SELECT c.id FROM campus_audit log JOIN accounts c ON c.id::text=log.operator
             WHERE log.action='material-submit' AND log.target=v.document||':'||v.version ORDER BY log.id LIMIT 1))
        WHERE concat_ws(' ',v.document,v.title,v.version,v.category,a.login) ILIKE %s
        ORDER BY v.id DESC LIMIT 50 OFFSET %s""",
            ("%" + q + "%", max(0, offset)),
        )
        .fetchall()
    )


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
        WHERE v.id=%s AND doc.key=v.document AND (s.department='' OR s.department=%s)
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


PROVIDERS = {
    "DeepSeek": ("https://api.deepseek.com", "deepseek-chat"),
    "通义千问": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "智谱": ("https://open.bigmodel.cn/api/paas/v4", "glm-4-plus"),
}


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


@router.put("/admin/ai")
def configure(item: Model, ctx=admin_context):
    db = ctx[0]
    if item.provider not in PROVIDERS:
        raise HTTPException(422, "请选择预设服务商")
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
        """INSERT INTO admin_ai(provider,model,secret,input_rate,output_rate) VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(provider) DO UPDATE SET model=excluded.model,secret=excluded.secret,input_rate=excluded.input_rate,
        output_rate=excluded.output_rate,checked_at=NULL,connected=NULL""",
        (item.provider, item.model, secret, item.input_rate, item.output_rate),
    )
    audit(ctx, "ai-config", item.provider)
    return {"saved": True}


def record_usage(db, provider, model, usage, rates=None):
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    cost, currency = usage.get("total_price"), usage.get("currency")
    if rates and prompt is not None and completion is not None:
        cost, currency = (rates[0] * prompt + rates[1] * completion) / 1_000_000, "CNY"
    db.execute(
        """INSERT INTO ai_usage(provider,model,prompt,completion,cost,currency)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (
            provider,
            model,
            prompt,
            completion,
            cost or (0 if cost == 0 else None),
            currency,
        ),
    )


@router.get("/admin/ai")
def models(ctx=admin_context):
    cur = ctx[0].cursor(row_factory=dict_row)
    return {
        "presets": PROVIDERS,
        "settings": cur.execute("""SELECT provider,model,input_rate,output_rate,checked_at,connected
        FROM admin_ai ORDER BY provider""").fetchall(),
        "usage": cur.execute("""SELECT provider,model,currency,count(*) AS calls,
        sum(prompt) AS prompt,sum(completion) AS completion,sum(cost) AS cost FROM ai_usage
        GROUP BY provider,model,currency ORDER BY provider,model""").fetchall(),
    }


@router.post("/admin/ai/{provider}/{action}")
def query(
    provider: str,
    action: Literal["check", "balance", "report"],
    ctx=admin_context,
):
    db = ctx[0]
    row = db.execute(
        "SELECT model,secret,input_rate,output_rate FROM admin_ai WHERE provider=%s",
        (provider,),
    ).fetchone()
    if not row or provider not in PROVIDERS:
        raise HTTPException(404, "请先配置模型")
    url = PROVIDERS[provider][0]
    headers = {"Authorization": "Bearer " + cipher().decrypt(bytes(row[1])).decode()}
    if action == "balance" and provider != "DeepSeek":
        raise HTTPException(422, "该服务商请在控制台查询余额")
    audit(ctx, "ai-" + action, provider)
    try:
        if action == "balance":
            response = httpx.get(url + "/user/balance", headers=headers, timeout=10)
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
                json={
                    "model": row[0],
                    "messages": [{"role": "user", "content": question}],
                    "max_tokens": 16 if action == "check" else 800,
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
        record_usage(db, provider, row[0], data.get("usage") or {}, row[2:])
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
