import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
from openpyxl import Workbook
from secrets import compare_digest
from typing import Annotated
from uuid import UUID, uuid4
from urllib.parse import quote, unquote

import campus_dify
import campus_oa
import campus_crawler
import campus_profiles
import campus_cohort
import campus_teacher_sql
import campus_portrait
import campus_portrait_refresh
import campus_security as security
import httpx
import campus_audit
import campus_analysis
import campus_workbook
import campus_workbook_intake as workbooks
import campus_attachments
import campus_chat_files
import campus_context
import campus_dify_chat
import campus_files
import campus_indexing
import campus_intake
import campus_material_review as material_review
import campus_history
import campus_insights
import campus_store
import campus_tasks
import campus_turn_budget
import campus_wall
import campus_wall_pipeline
from fastapi import (Depends, FastAPI, File, Form, HTTPException, Path, Query, Request,
                     Response, UploadFile)
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse, StreamingResponse
import identity
import campus_admin
import campus_maintenance
import campus_validity_review
import campus_progress
import campus_records
import campus_unplaced
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, HttpUrl, model_validator
from typing import Annotated, Literal, get_args
from starlette.concurrency import run_in_threadpool

connect = identity.connect
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app):
    app.state.dify_insights_tokens = configured_insights_tokens()
    app.state.dify_ingest_tokens = configured_insights_tokens("DIFY_INGEST_TOKENS")
    app.state.campus_wall_tokens = configured_insights_tokens("CAMPUS_WALL_TOKENS")
    knowledge = campus_dify.configuration()
    app.state.knowledge = knowledge
    if knowledge and not (knowledge.provider and knowledge.model):
        logger.warning("Dify 知识库未配置重排模型，按加权混合得分检索（联调模式）")
    with connect() as db:
        security.verify_runtime(db)
    # Classification, retrieval and generation live in Dify Chatflow; there is no local AI path.
    dify_chat = campus_dify_chat.configuration()
    if dify_chat is None:
        logger.warning("DIFY_CHAT_BASE_URL 与 DIFY_*_CHAT_KEY 未配置：问答接口将返回 unavailable")
    app.state.dify_chat = dify_chat
    wall_keys = campus_wall_pipeline.configuration()
    stopped = asyncio.Event()
    app.state.portrait_wake = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(campus_chat_files.cleanup(stopped))
        if knowledge is not None:
            tasks.create_task(campus_indexing.run(knowledge, stopped))
        tasks.create_task(campus_tasks.run(stopped))
        tasks.create_task(campus_oa.login_monitor(stopped))
        tasks.create_task(campus_maintenance.run(stopped))
        # The unattended record intake: approved materials filed since its cutoff become change lists.
        tasks.create_task(campus_records.run(stopped))
        tasks.create_task(campus_portrait_refresh.run(stopped, app.state.portrait_wake))
        # What no entry could place is registered; the Agent says what it is, a person decides.
        tasks.create_task(campus_unplaced.run(stopped))
        if campus_validity_review.configured():
            tasks.create_task(campus_validity_review.run(stopped))
        if wall_keys:
            tasks.create_task(campus_wall_pipeline.run(wall_keys, stopped))
        try:
            yield
        finally:
            stopped.set()
            app.state.portrait_wake.set()

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.add_middleware(campus_turn_budget.ToolCallbackTally)
app.include_router(campus_admin.router)
app.include_router(campus_unplaced.admin_router)
app.include_router(campus_unplaced.staff_router)
app.include_router(campus_records.router)

@app.middleware("http")
async def private_response(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-store"
    return response

class Login(BaseModel):
    login: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)

@app.post("/api/login")
def login(item: Login, request: Request, response: Response):
    with connect() as db:
        account_id, role = identity.authenticate(db, item.login.strip(), item.password)
        change = db.execute("SELECT must_change FROM accounts WHERE id=%s", (account_id,)).fetchone()[0]
        identity.issue_session(db, account_id, request, response, role=role)
    return {"home": "/password" if change else identity.HOME[role]}

@app.post("/api/logout")
def logout(request: Request, response: Response):
    with connect() as db:
        security.bind_session(db, identity.session_digest(request), restricted=True)
        db.execute("DELETE FROM sessions WHERE digest=%s", (identity.session_digest(request),))
    response.delete_cookie(identity.COOKIE)
    return {"logged_out": True}

@app.get("/api/me")
def me(user=Depends(identity.current)):
    if not user:
        raise HTTPException(401, "请登录")
    if user.get("must_change"):
        return {k: v for k, v in user.items() if k != "account_id"}
    with security.connect_as(user) as db:
        result = campus_store.profile(db, user)
        result.pop("account_id")
        return dict(result, available_roles=identity.roles(db, user))

@app.get("/health/ready")
def ready():
    with connect() as db:
        db.execute("SELECT 1").fetchone()
    return {"ready": True}


def signed_in(user=Depends(identity.current)):
    if user is None:
        raise HTTPException(401, "请登录")
    if user["role"] == "admin":
        raise HTTPException(403, "请使用管理端")
    return user


student = identity.require_role("student")
teacher = identity.require_role("teacher")
admin = identity.require_role("admin")

def staff_member(user=Depends(identity.current)):
    if not user:
        raise HTTPException(401, "请登录")
    if user["role"] not in ("teacher", "admin"):
        raise HTTPException(403, "需要教师或管理权限")
    return user


app.include_router(campus_oa.oa_router(staff_member))


class SpaceChange(BaseModel):
    role: Literal["student", "teacher"]


def locked_session(db, request, user):
    if identity.session_user(db, request, lock=True) != user:
        raise HTTPException(401, "会话已变化，请重新登录")


@app.post("/api/session/space")
def switch_space(item: SpaceChange, request: Request, response: Response, user=Depends(signed_in)):
    with security.connect_as(user) as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "会话已变化，请重新登录")
        if item.role not in identity.roles(db, user):
            raise HTTPException(403, "当前账号未获得该身份")
        identity.issue_session(db, user["account_id"], request, response, role=item.role)
    return {"home": identity.HOME[item.role]}


@app.get("/api/conversations")
def list_history(request: Request, user=Depends(signed_in)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_history.list_conversations(db, user)


@app.post("/api/conversations/{conversation_id}/title")
def name_conversation(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    key = os.getenv("DIFY_CONVERSATION_TITLE_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "对话命名工作流尚未部署")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        claim = campus_history.claim_title(db, user, conversation_id)
    if not claim:
        return {"title": None}
    requested_at, questions = claim
    # Release database and session locks before waiting for Dify.
    try:
        proposal, _ = campus_intake.run_workflow({"questions": questions}, api_key=key, schema_only=True)
    except (campus_intake.IntakeUnavailable, campus_intake.IntakeRejected, campus_intake.IntakeTimedOut):
        raise HTTPException(502, "对话命名失败，请稍后重试") from None
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return {"title": campus_history.save_title(db, user, conversation_id, requested_at, proposal)}


@app.get("/api/conversations/{conversation_id}")
def read_history(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_history.read(db, user, conversation_id)


@app.delete("/api/conversations/{conversation_id}")
def delete_history(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        campus_history.delete(db, user, conversation_id)
    return {"deleted": True}


@app.get("/api/student/services")
def student_services(document: str = "", user=Depends(student)):
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user)
        rows = campus_store.materials(db, scope, document=document)
    return {
        "activities": [row for row in rows if row["category"] == "活动"],
        "guides": [dict(row, official_entry_url=campus_store.official_entry_url(row))
                   for row in rows if row["category"] in ("办事指引", "官方入口")],
    }


@app.get("/api/staff/materials")
def staff_materials(search: str = "", category: str = "", user=Depends(teacher)):
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user)
        return [(row | campus_store.source_metadata(row))
                for row in campus_store.materials(db, scope, category=category, search=search)]


STAFF_ATTACHMENT_LIMIT = campus_files.MAX_FILE
STAFF_ATTACHMENT_TYPES = {".txt", ".md", ".csv", ".json", ".docx"}


@app.post("/api/staff/attachments/read")
async def read_staff_attachment(request: Request, user=Depends(teacher)):
    """Read one conversation attachment without storing or indexing it."""
    from pathlib import PurePath

    filename = unquote(request.headers.get("x-attachment-name", ""))
    if (not filename or len(filename) > 180 or "/" in filename or "\\" in filename
            or any(ord(char) < 32 for char in filename)
            or PurePath(filename).suffix.lower() not in STAFF_ATTACHMENT_TYPES):
        raise HTTPException(415, "支持 TXT、Markdown、CSV、JSON 和 DOCX。")
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "附件须以二进制上传。")
    length = request.headers.get("content-length")
    if length and (not length.isdecimal() or len(length) > 9 or int(length) > STAFF_ATTACHMENT_LIMIT):
        raise HTTPException(413, f"单份附件最大 {campus_files.MAX_FILE // 1024 // 1024} MiB。")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > STAFF_ATTACHMENT_LIMIT:
            raise HTTPException(413, f"单份附件最大 {campus_files.MAX_FILE // 1024 // 1024} MiB。")
        content.extend(chunk)
    try:
        result = await run_in_threadpool(campus_files.extract, filename, bytes(content))
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except Exception:
        # Parser errors can contain file data or local metadata. Never return or log them.
        raise HTTPException(422, "无法提取附件正文，请确认文件可打开、含有文字且未加密。") from None
    if await run_in_threadpool(identity.current, request) != user:
        raise HTTPException(401, "会话已变化，请重新登录")
    return {"text": result}


@app.post("/api/student/attachments/read")
async def read_student_attachment(request: Request, user=Depends(student)):
    material_review.check_origin(request)
    filename = unquote(request.headers.get("x-attachment-name", ""))
    if not filename or len(filename) > 180 or not filename.isprintable() or "/" in filename or chr(92) in filename:
        raise HTTPException(422, "附件名称无效")
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "附件须以二进制上传")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > campus_files.MAX_FILE:
            raise HTTPException(413, f"单份附件最大 {campus_files.MAX_FILE // 1024 // 1024} MiB")
        content.extend(chunk)
    try:
        text, kind = await run_in_threadpool(campus_attachments.read, filename, bytes(content))
    except Exception:
        raise HTTPException(422, "无法读取附件。请确认文件可打开并含有可识别的文字。") from None
    if await run_in_threadpool(identity.current, request) != user:
        raise HTTPException(401, "会话已变化，请重新登录")
    return {"text": text[:campus_files.MAX_TEXT], "kind": kind, "truncated": len(text) > campus_files.MAX_TEXT}


@app.get("/api/staff/insights")
def staff_insights(user=Depends(teacher)):
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user, insights=True)
        return {
            "reports": campus_insights.reports(db, scope["department"]),
            "threshold": campus_insights.MIN_EVENTS,
            "definitions": campus_insights.DEFINITIONS,
        }


@app.post("/api/conversations/attachments")
def upload_chat_attachment(request: Request, file: UploadFile = File(), conversation_id: UUID | None = Form(None),
                           purpose: Literal["session", "archive"] = Form("session"), user=Depends(signed_in)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        if purpose == "archive" and user["role"] != "teacher":
            raise HTTPException(403, "当前身份仅可在对话中使用附件")
        filename, content = read_table_upload(file)
        if purpose == "archive":
            if campus_chat_files.is_table(filename):
                campus_store.profile(db, user, insights=True)
            else:
                material_review.grants(db, user["account_id"])
        if len(content) > campus_files.MAX_FILE:
            raise HTTPException(413, f"单份附件最大 {campus_files.MAX_FILE // 1024 // 1024} MiB")
        try:
            body, kind = campus_attachments.read(filename, content)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except Exception:
            raise HTTPException(422, "文件格式异常或无法提取正文，请核对原件") from None
        if campus_history.access_scope(campus_store.profile(db, user)) != campus_history.access_scope(scope):
            raise HTTPException(409, "访问权限已变化，请重新上传")
        return campus_chat_files.add(db, user, scope, conversation_id, filename, content, body, kind, purpose == "archive")


@app.get("/api/conversations/{conversation_id}/attachments")
def list_chat_attachments(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        campus_history.require(db, user, conversation_id)
        rows = db.execute("""
            SELECT a.id,a.filename,a.kind,a.original IS NOT NULL,t.id,t.status,
                CASE WHEN d.revoked THEN 'withdrawn' WHEN d.id IS NOT NULL THEN 'data_imported'
                     WHEN t.status='approved' AND v.state='pending' THEN 'approved' ELSE v.state END,
                d.id
            FROM chat_attachments a LEFT JOIN chat_archive_receipts r
            ON a.archive_requested AND r.account_id=%s AND r.department=a.department AND r.fingerprint=a.fingerprint
            LEFT JOIN material_review_tickets t ON t.id=r.ticket_id
            LEFT JOIN campus_versions v ON v.id=t.version_id
            LEFT JOIN campus_data_versions d ON d.id=a.data_version_id
            WHERE a.conversation_id=%s AND a.access_scope=%s AND NOT a.revoked AND a.expires_at>now()
            ORDER BY a.expires_at DESC,a.id LIMIT 3
        """, (user["account_id"], conversation_id, Jsonb(campus_history.access_scope(scope)))).fetchall()
        return [{"id": str(key), "filename": name, "kind": kind, "can_archive": pending,
                 "ticket_id": str(ticket) if ticket else None, "archive_status": state or status, "data_version": data_version}
                for key, name, kind, pending, ticket, status, state, data_version in rows]


@app.delete("/api/conversations/attachments/{attachment_id}")
def revoke_chat_attachment(attachment_id: UUID, request: Request, user=Depends(signed_in)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        key, _, _, _ = campus_chat_files.original(db, user, scope, attachment_id)
        db.execute("DELETE FROM chat_attachments WHERE id=%s", (key,))
    return {"revoked": True}


@app.post("/api/conversations/attachments/{attachment_id}/archive")
def archive_chat_attachment(attachment_id: UUID, request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        material_review.grants(db, user["account_id"])
        row = campus_chat_files.original(db, user, scope, attachment_id, for_archive=True)
        return campus_chat_files.archive(db, user, scope, row, str(request.base_url).rstrip("/"))


@app.post("/api/intake/campus-wall/batches")
@app.post("/api/intake/campus-wall/observations")
async def receive_campus_wall(request: Request):
    from pydantic import ValidationError

    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    departments = {department for token, department in request.app.state.campus_wall_tokens
                   if compare_digest(token, value.encode())}
    if scheme.lower() != "bearer" or not value or not departments:
        raise HTTPException(401, "无效的校园墙接收凭据")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "批次须以 JSON 提交")
    ranked = request.url.path.endswith("/observations")
    max_body = 32 * 1024 * 1024 if ranked else campus_wall.MAX_BODY
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > max_body:
            raise HTTPException(413, f"校园墙批次最大 {max_body // (1024 * 1024)} MiB")
        data.extend(chunk)
    schema = campus_wall_pipeline.Observation if ranked else campus_wall.Batch
    try:
        batch = schema.model_validate_json(data)
    except ValidationError as exc:
        raise HTTPException(422, [
            {"field": list(error["loc"]), "message": error["msg"]}
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        ]) from None
    if (batch.scope if ranked else batch.department) not in departments:
        raise HTTPException(403, "接收凭据无权提交该学院的批次")

    def persist():
        with connect() as db:
            return (campus_wall_pipeline.receive if ranked else campus_wall.receive)(db, batch)

    return await run_in_threadpool(persist)


@app.get("/api/staff/campus-wall")
def staff_campus_wall(request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        return campus_wall.overview(db, scope["department"])


@app.post("/api/dify/portraits/dispatch")
async def dispatch_portraits(request: Request):
    token = os.getenv("DIFY_PORTRAIT_DISPATCH_TOKEN")
    if not token or not compare_digest(request.headers.get("authorization", "").encode(), ("Bearer " + token).encode()):
        raise HTTPException(403, "调度凭据无效")
    request.app.state.portrait_wake.set()
    return {"accepted": True}


@app.get("/api/staff/portraits")
def portrait_directory(request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return JSONResponse(campus_cohort.read(db, statuses=True), headers={"Cache-Control": "private, no-store"})


class PortraitRequest(BaseModel):
    grade: str = Field("", max_length=120)
    classroom: str = Field("", max_length=160)
    login: str = Field("", max_length=120)
    question: str = Field("", max_length=1000)


@app.post("/api/staff/portraits/analyse")
def portrait_analysis(item: PortraitRequest, request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        before = campus_cohort.read(db, item.grade, item.classroom)
    if item.login:
        if not any(s["login"] == item.login for s in before["students"]):
            raise HTTPException(403, "查阅范围已变化，请刷新")
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            uid, state, _, _ = campus_portrait_refresh.cached(db, item.login)
        if state in ("initial", "pending"):
            campus_portrait_refresh.refresh(uid)
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            current, state, result, generated = campus_portrait_refresh.cached(db, item.login)
            if current != uid or before != campus_cohort.read(db, item.grade, item.classroom):
                raise HTTPException(409, "查询范围已变化，请刷新后查看")
            if state != "ready":
                raise HTTPException(409, "分析未完成，已安排重试" if state == "retry" else "成长档案正在更新，请稍后查看")
            return JSONResponse({**result, "generatedAt": generated.isoformat()}, headers={"Cache-Control": "private, no-store"})
    else:
        question = item.question.strip() or "综合评估当前群体的成长记录覆盖、跨学期变化与领域联系，给出有依据的教师跟进建议。"
        if len(question) < 2 or "【平台统计结果】" in question or "【本轮附件摘录】" in question:
            raise HTTPException(422, "请填写完整问题并移除平台保留标记")
        routed = campus_profiles.semantic_plan(question) if item.question.strip() else {}
        result = campus_teacher_sql.answer(request, user, question, locked_session, cohort=before)
        if routed.get("library") and result["status"] != "clarify":
            lookup = "请仅检索与以下问题相关的政策及工作资料，说明适用范围和来源：" + question
            policy = ask_via_dify(Question(text=lookup), request, user, lookup)
            if policy.get("status") == "unavailable":
                result = compose_answer([("成长记录", result)], ["成长记录"], ["政策与工作资料"])
            else:
                result = compose_answer([("成长记录", result), ("政策与工作资料", policy)],
                                        ["成长记录", "知识库"], [])
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        if before != campus_cohort.read(db, item.grade, item.classroom):
            raise HTTPException(409, "名册或记录已变化，请刷新后重新分析")
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@app.get("/api/staff/campus-wall/dashboard")
def staff_wall_dashboard(request: Request, board: Literal["today", "week"] = "today",
                         topic: str = Query("", max_length=80), scope: str = Query("全校", max_length=100),
                         user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        profile = campus_store.profile(db, user, insights=True)
        if scope not in (campus_wall_pipeline.SCHOOL, profile["department"]):
            raise HTTPException(403, "当前账号无权查看此校园墙范围")
        return campus_wall_pipeline.dashboard(db, scope, board, topic)


class WallRetry(BaseModel):
    run_id: UUID
    board: Literal["today", "week"]
    scope: str = Field(default="全校", min_length=1, max_length=100)


@app.post("/api/staff/campus-wall/index-retry")
@app.post("/api/staff/campus-wall/analysis-retry")
def staff_wall_retry(item: WallRetry, request: Request, user=Depends(staff_member)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        profile = campus_store.profile(db, user, insights=True)
        if user["role"] != "admin" and item.scope not in (campus_wall_pipeline.SCHOOL, profile["department"]):
            raise HTTPException(403, "当前账号无权重试此校园墙范围")
        config = campus_wall_pipeline.configuration()
        if config is None:
            raise HTTPException(503, "请恢复 Dify 工作流和知识库配置后重试")
        if request.url.path.endswith("/analysis-retry"):
            return campus_wall_pipeline.retry_analysis(db, item.scope, item.board, item.run_id)
        return campus_wall_pipeline.retry_index(db, item.scope, item.board, item.run_id, config[2])


@app.get("/api/citations/{version_id}")
def citation(version_id: int, user=Depends(signed_in)):
    if version_id <= 0:
        raise HTTPException(404, "资料当前不可查看")
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user)
        matches = campus_store.materials(db, scope, version_id=version_id)
        if not matches:
            raise HTTPException(404, "资料当前不可查看")
        original = matches[0]["original_url"]
        if original.startswith("/api/citations/"):
            attachment = db.execute("SELECT filename, content FROM campus_attachments WHERE version_id=%s",
                                    (version_id,)).fetchone()
            if not attachment:
                raise HTTPException(404, "原始文件不可查看")
            filename, content = attachment
            return Response(content, media_type="application/octet-stream", headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
                "X-Content-Type-Options": "nosniff",
            })
    return RedirectResponse(original, status_code=303)


@app.get("/api/materials/originals/{key}")
def material_original(request: Request, key: str = Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,100}$"),
                      user=Depends(identity.current)):
    """Serve uploaded originals only under current publication or review permissions."""
    if not user:
        raise HTTPException(401, "请登录")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        if user["role"] == "teacher":
            file = db.execute("SELECT ticket_id FROM ssap_teacher_files() WHERE original_key=%s", (key,)).fetchone()
            if file:
                return teacher_file(db, file[0])
        row = db.execute("SELECT filename,content,source_id,uploaded_by FROM material_originals WHERE key=%s",
                         (key,)).fetchone()
        if not row:
            raise HTTPException(404, "原始文件不可查看")
        filename, content, source_id, uploader = row
        url_suffix = campus_intake.ORIGINAL_ROUTE + key
        visible = db.execute("SELECT v.id " + campus_store.VISIBLE_VERSION_SQL + """
            AND s.key=%(source)s AND right(v.original_url, length(%(suffix)s))=%(suffix)s LIMIT 1
        """, dict(scope, today=campus_store.today(), source=source_id, suffix=url_suffix)).fetchone()
        if user["role"] == "admin":
            visible = db.execute("SELECT 1 FROM material_review_grants WHERE account_id=%s AND department=''",
                                 (user["account_id"],)).fetchone()
        if not visible and user["role"] == "teacher":
            visible = db.execute("""
                SELECT 1 FROM material_review_tickets t JOIN campus_sources s ON s.key=t.source_id
                WHERE s.key=%(source)s AND s.active
                  AND right(t.material->>'original_url', length(%(suffix)s))=%(suffix)s
                  AND """ + material_review.VISIBLE,
                dict(account=user["account_id"], source=source_id, suffix=url_suffix)).fetchone()
        if not visible:
            raise HTTPException(404, "原始文件不可查看")
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/api/citations/{version_id}/official")
def official_entry(version_id: int, user=Depends(signed_in)):
    if version_id <= 0:
        raise HTTPException(404, "当前没有可用的官方办理入口")
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user)
        matches = campus_store.materials(db, scope, version_id=version_id)
        url = matches[0]["official_url"] if matches and matches[0]["state"] == "published" else None
    if not url:
        raise HTTPException(404, "当前没有可用的官方办理入口")
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


class AnalysisRequest(BaseModel):
    metric: Literal["students", "activities", "registrations", "attendance", "attendance_rate",
                    "scholarship_records", "scholarship_amount", "scholarship_approved_records",
                    "scholarship_approved_amount", "scholarship_students"]
    months: list[Annotated[str, Field(pattern="^" + campus_analysis.MONTH + "$")]] = Field(max_length=12)
    category: str = Field(default="", max_length=80)
    major: str = Field(default="", max_length=80)
    review_status: Literal["", "草稿", "待辅导员审核", "待学院审核", "待学校审核", "审核中", "已通过", "未通过", "已退回"] = ""

    @model_validator(mode="after")
    def require_period(self):
        if not self.months and self.metric not in campus_analysis.SCHOLARSHIP_METRICS:
            raise ValueError("请选择至少一个统计月份")
        return self


def read_table_upload(file):
    filename = file.filename or ""
    if not filename or len(filename) > 180 or not filename.isprintable() or "/" in filename or chr(92) in filename:
        raise HTTPException(422, "文件名称无效")
    content = file.file.read(campus_files.MAX_FILE + 1)
    if len(content) > campus_files.MAX_FILE:
        raise HTTPException(413, f"单份文件最大 {campus_files.MAX_FILE // 1024 // 1024} MiB")
    return filename, content


def table_input(db, user, scope, file, attachment_id):
    if attachment_id is not None:
        if file is not None:
            raise HTTPException(422, "请选择一份表格")
        _, filename, _, content = campus_chat_files.original(db, user, scope, attachment_id)
        if content is None or not filename.lower().endswith((".xlsx", ".csv")):
            raise HTTPException(422, "附件未授权结构化归档或格式不支持")
        return filename, content
    if file is None:
        raise HTTPException(422, "请选择要处理的表格")
    return read_table_upload(file)


def table_types():
    return {
        kind: {"name": campus_analysis.KIND_LABELS[kind],
               "required": {field: campus_analysis.FIELD_LABELS[field] for field in required},
               "optional": {field: campus_analysis.FIELD_LABELS[field] for field in campus_analysis.OPTIONAL_FIELDS.get(kind, ())}}
        for kind, required in campus_analysis.FIELDS.items()}


@app.post("/api/staff/data/recognize")
def recognize_data_version(request: Request, sheet: str = Form(default="", max_length=100),
                           file: UploadFile | None = File(None), attachment_id: UUID | None = Form(None),
                           user=Depends(staff_member)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        filename, content = table_input(db, user, scope, file, attachment_id)
    try:
        title, headers = campus_analysis.describe(filename, content, sheet)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from None
    except (campus_analysis.BadZipFile, campus_analysis.InvalidFileException):
        raise HTTPException(422, "无法打开工作簿") from None
    key = os.getenv("DIFY_TABLE_SCHEMA_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "信息 Agent 的表格识别工作流尚未部署")
    schema = {"headers": headers, "types": table_types()}
    try:
        proposal, run_ref = campus_intake.run_workflow(schema, api_key=key, schema_only=True)
    except campus_intake.IntakeTimedOut:
        raise HTTPException(504, "表格识别超时") from None
    except (campus_intake.IntakeUnavailable, campus_intake.IntakeRejected):
        raise HTTPException(502, "信息 Agent 未返回可核对的映射") from None
    if not isinstance(proposal, dict) or set(proposal) != {"kind", "mapping"}:
        raise HTTPException(502, "信息 Agent 返回格式有误")
    kind, mapping = proposal["kind"], proposal["mapping"]
    if kind == "unknown" and mapping == {}:
        return {"kind": kind, "mapping": mapping, "headers": headers}
    if (not isinstance(kind, str) or kind not in campus_analysis.FIELDS or not isinstance(mapping, dict)
            or not all(isinstance(value, str) for value in mapping.values())):
        raise HTTPException(502, "信息 Agent 返回的表型或字段不受支持")
    try:
        campus_analysis.mapped_fields(headers, kind, mapping)
    except ValueError:
        raise HTTPException(502, "信息 Agent 建议的表头无法通过核验") from None
    proposal_id = uuid4()
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        if campus_store.profile(db, user, insights=True)["department"] != scope["department"]:
            raise HTTPException(409, "学院权限已变化，请重新识别")
        db.execute("DELETE FROM campus_table_schema_runs WHERE created_at <= now() - interval '1 day'")
        db.execute("""
            INSERT INTO campus_table_schema_runs(id,account_id,department,fingerprint,sheet,proposal,run_ref)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (proposal_id, scope["account_id"], scope["department"], sha256(content).hexdigest(), title,
              Jsonb(proposal), run_ref))
    return dict(proposal, proposal_id=proposal_id, headers=headers)


@app.post("/api/staff/data/versions")
def import_data_version(request: Request,
                        kind: Literal["roster", "activities", "registrations", "attendance", "scholarships"] = Form(),
                        month: str = Form(default="", pattern="^(?:" + campus_analysis.MONTH + ")?$"),
                        mapping: str = Form(max_length=4000), sheet: str = Form(default="", max_length=100),
                        proposal_id: UUID | None = Form(default=None),
                        file: UploadFile | None = File(None), attachment_id: UUID | None = Form(None),
                        preview: bool = False, user=Depends(staff_member)):
    material_review.check_origin(request)
    if not month and kind != "scholarships":
        raise HTTPException(422, "请选择表格的统计月份")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        filename, content = table_input(db, user, scope, file, attachment_id)
        try:
            fields = json.loads(mapping)
            if not isinstance(fields, dict) or not all(isinstance(value, str) and value for value in fields.values()):
                raise ValueError("请填写字段对应的表头")
            title, rows = campus_analysis.parse(filename, content, kind, fields, sheet, scope["department"])
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from None
        except (campus_analysis.BadZipFile, campus_analysis.InvalidFileException):
            raise HTTPException(422, "无法打开工作簿") from None
        locked_session(db, request, user)
        if campus_store.profile(db, user, insights=True)["department"] != scope["department"]:
            raise HTTPException(409, "学院权限已变化，请重新上传")
        if preview:
            return {"filename": filename, "sheet": title, "count": len(rows), "sample": campus_analysis.preview_rows(kind, rows)}
        try:
            receipt = campus_analysis.publish(db, scope, kind, month, filename, content, title, fields, rows, proposal_id)
            if attachment_id:
                db.execute("UPDATE chat_attachments SET data_version_id=%s WHERE id=%s",
                           (receipt["version"], attachment_id))
            return receipt
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None


@app.get("/api/staff/data/versions/{version_id}/reference")
def data_version_reference(version_id: int, request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        return campus_analysis.reference(db, scope, version_id)


@app.delete("/api/staff/data/versions/{version_id}")
def revoke_data_version(version_id: int, request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        campus_analysis.revoke(db, scope, version_id)
    return {"revoked": True}


@app.get("/api/staff/data/results/{result_id}/excel")
def export_data_result(result_id: UUID, request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        content = campus_analysis.excel(campus_analysis.result(db, scope, result_id))
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="analysis.xlsx"'})


class ReportEdit(BaseModel):
    text: str = Field(max_length=20000)
    revision: int = Field(ge=0)


@app.get("/api/staff/data/results/{result_id}/report")
def read_analysis_report(result_id: UUID, request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        campus_analysis.result(db, scope, result_id)
        text, revision = db.execute("""
            SELECT report,report_revision FROM campus_analysis_results WHERE id=%s
        """, (result_id,)).fetchone()
    return {"text": text, "revision": revision}


@app.put("/api/staff/data/results/{result_id}/report")
def save_analysis_report(result_id: UUID, item: ReportEdit, request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        campus_analysis.result(db, scope, result_id)
        row = db.execute("""
            UPDATE campus_analysis_results SET report=%s,report_revision=report_revision+1
            WHERE id=%s AND report_revision=%s RETURNING report_revision
        """, (item.text, result_id, item.revision)).fetchone()
        if not row:
            raise HTTPException(409, "报告已更新，请重新打开后编辑")
    return {"text": item.text, "revision": row[0]}


class StudentAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=campus_files.MAX_TEXT)
    kind: Literal["document", "ocr"]


class Question(BaseModel):
    text: str = Field(min_length=2, max_length=4000, pattern=r"\S")
    event_id: UUID | None = None
    conversation_id: UUID | None = None
    save_history: bool = False
    document: str = Field(default="", max_length=64)
    analysis: AnalysisRequest | None = None
    attachments: list[StudentAttachment] = Field(default_factory=list, max_length=3)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=3)


def ask_via_dify(item, request, user, question):
    """Dify Chatflow owns classification, retrieval and generation.

    This function only does what Dify must never do: session binding, citation
    re-check against the platform's authorized versions, history and audit.
    """
    dify_chat = request.app.state.dify_chat
    attachments = item.attachments
    provider_item = item
    attachment_dependencies = []
    unavailable = {"mode": "unavailable", "status": "unavailable", "answer": campus_dify_chat.UNAVAILABLE_ANSWER}
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        initial_scope = campus_store.profile(db, user)
        if item.attachment_ids and not item.conversation_id:
            raise HTTPException(422, "请选择附件对应的对话")
        if item.conversation_id:
            session_files = campus_chat_files.active(db, user, initial_scope, item.conversation_id,
                                                    item.attachment_ids or None)
            if session_files and not attachments:
                attachment_dependencies = [row["id"] for row in session_files]
                attachments = [StudentAttachment.model_validate(row) for row in session_files]
        if attachments:
            campus_progress.report("正在读取本轮附件")
            excerpts = [{"name": attachment.name, "method": attachment.kind,
                         "excerpt": campus_attachments.excerpt(attachment.text, question)} for attachment in attachments]
            provider_item = item.model_copy(update={"text": "【本轮附件摘录】" + json.dumps(
                {"question": question, "attachments": excerpts}, ensure_ascii=False)})
        remote_conv = (campus_history.dify_conversation(db, user, item.conversation_id, initial_scope)
                       if item.conversation_id and not attachments else "")
        if dify_chat is None or not dify_chat.keys.get(user["role"]):
            result = unavailable
        else:
            try:
                result = campus_dify_chat.chat(db, request, user, provider_item, remote_conv, ephemeral=bool(attachments))
            except campus_dify_chat.ChatError as error:
                logger.warning("Dify chat 失败：%s", error)
                result = unavailable
        remote_conv = result.pop("dify_conversation_id", "")
        result.pop("dify_message_id", None)
        agent_status = result.pop("agent_status", None)
        context_hash = result.pop("context_hash", "")
        run = result.pop("run", None) or {}
        stopped_answer = result["answer"]
        if run.get("usage"):
            campus_admin.record_usage(db, "Dify", user["role"], run["usage"], account=user, kind="chat",
                                      app=user["role"] + "_chat")
        elapsed = result.pop("elapsed", 0.0)
        ttft = result.pop("ttft", None)
        reason = result.pop("reason", "")
        budget = result.pop("budget", None) or {}
        stopped = bool(budget.get("rule"))
        dependencies = set(result.pop("version_ids", []))
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        if campus_history.access_scope(scope) != campus_history.access_scope(initial_scope):
            raise HTTPException(409, "访问权限已变化，请重新提问")
        if attachment_dependencies:
            campus_chat_files.active(db, user, scope, item.conversation_id, attachment_dependencies)
        # Three separate checks: (1) the cited version must still be visible to this
        # account under the platform's authorization rule, (2) it must have come back
        # from a retrieval tool *this* turn and been authorized by the platform, and
        # (3) a positive status needs at least one such citation. A version that merely
        # exists in the database is not a valid citation for this turn.
        audit = campus_audit.summarize(db, context_hash) if context_hash else {}
        authorized = set(audit.get("authorized_version_ids") or [])
        allowed = campus_store.allowed_ids(db, scope, dependencies, lock=True)
        dependencies &= allowed & authorized
        history_dependencies = campus_store.allowed_ids(db, scope, authorized, lock=True)
        if history_dependencies != authorized:
            dependencies.clear()
            remote_conv = ""
            result = dict(unavailable)
        # A statistics answer is evidenced by the metrics it cites, a material answer by a
        # version this turn's tools returned and the platform authorized. Neither may stand in
        # for the other, and with no completed tool at all nothing can be cited.
        metrics = [m for m in (result.get("metrics_used") or []) if isinstance(m, str)]
        used_statistics_tool = any(invocation["status"] == "succeeded"
                                   and invocation["tool_name"] in ("ssap_anonymous_insights_query", "ssap_topic_analysis")
                                   for invocation in audit.get("invocations", []))
        statistics_department = scope["department"] if used_statistics_tool and scope["insights"] else ""
        statistical = bool(metrics and statistics_department and user["role"] == "teacher")
        attachment_only = bool(attachments and metrics == ["student_attachment"] and result["status"] == "partial"
                               and not dependencies)
        # A turn the budget stopped keeps its own explanation: it says why there is no answer.
        if not stopped and (audit.get("succeeded", 0) == 0 or (
                not dependencies and not statistical and not attachment_only
                and not (context_hash and any(m.startswith("structured:") for m in metrics))
                and result["status"] in ("answered", "partial", "conflict"))):
            dependencies.clear()
            result = {"mode": "unanswered", "status": "no_evidence",
                      "answer": "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。"}
        elif dependencies:
            campus_audit.mark_used(db, context_hash=context_hash, version_ids=dependencies)
        if statistical and audit.get("succeeded"):
            db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('tool_result_used', %s, %s)",
                       (json.dumps({"context": context_hash, "metrics": metrics[:20]}, ensure_ascii=False),
                        "dify-audit"))
        sources = campus_store.materials(db, scope, version_ids=sorted(dependencies)) if dependencies else []
        result["sources"] = [campus_store.source_metadata(row) for row in sources]
        if user["role"] == "student" and sources:
            history = campus_store.replacement_history(db, scope, dependencies)
            result["answer"] = campus_store.answer_validity(result["answer"], question, sources, history)
        notices = [campus_store.reference_notice(row) for row in sources if row["state"] == "archived"]
        if notices:
            remote_conv = ""
            result["answer"] = "\n\n".join([*(f"**{notice}**" for notice in notices), result["answer"]])
            result["status"] = "partial"
        # A turn the budget stopped keeps its own explanation through every fallback above.
        if stopped:
            result.update(mode="unavailable", status="unavailable", answer=stopped_answer, route="")
        # Result log per turn: inputs (role, route) + outcome (status, agent node, latency). No question text.
        logger.info("dify_turn role=%s route=%s status=%s mode=%s agent=%s reason=%s elapsed=%.3f ttft=%s versions=%d tools=%s budget=%s",
                    user["role"], result.get("route", ""), result["status"], result["mode"],
                    json.dumps(agent_status, ensure_ascii=False) if agent_status else None, reason, elapsed,
                    f"{ttft:.3f}" if ttft is not None else None, len(dependencies),
                    f"{audit.get('started', 0)}/{audit.get('succeeded', 0)}",
                    f"{budget.get('rule')}/{budget.get('callbacks')}/{budget.get('rejected')}" if stopped else "-")
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('dify_turn', %s, %s)",
                   (json.dumps({"role": user["role"], "route": result.get("route", ""), "status": result["status"],
                                "reason": reason, "elapsed": round(elapsed, 3), "tools": audit.get("started"),
                                "tools_completed": audit.get("succeeded"),
                                "workflow_run_id": run.get("workflow_run_id"), "workflow_status": run.get("status"),
                                "nodes": {key: {"status": value.get("status"), "elapsed_time": value.get("elapsed_time")}
                                          for key, value in (run.get("nodes") or {}).items()},
                                "agent": agent_status, **({"budget": budget} if stopped else {})},
                               ensure_ascii=False), str(user["account_id"])))
        structured_requested = any(value.startswith("structured:") for value in metrics)
        # A statistic that found nothing does not overrule material the platform authorized in this
        # turn: the Agent's answer and its citations stay, with a note naming the empty statistic
        # (2026-12-17: a personal question lost its explanation to 「奖学金记录数。期间未标注，缺少数据或分母。」).
        empty_statistic = ""
        if context_hash and user["role"] == "teacher" and scope.get("insights"):
            for marker in metrics:
                matched = re.fullmatch(r"structured:([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", marker)
                if matched and db.execute("""
                    SELECT 1 FROM campus_analysis_results WHERE id=%s AND tool_context_hash=%s
                    AND account_id=%s AND department=%s
                """, (UUID(matched[1]), context_hash, scope["account_id"], scope["department"])).fetchone():
                    verified = campus_analysis.result(db, scope, matched[1])
                    if verified["coverage"] == 0 and dependencies:
                        empty_statistic = verified["label"]
                        break
                    result.update(mode="statistics", status="answered" if verified["coverage"] == len(verified["periods"])
                                  else "partial" if verified["coverage"] else "no_evidence",
                                  analysis=verified, answer=campus_analysis.describe_result(verified))
                    catalog_ids = [source["catalog_id"] for source in verified["sources"] if source["catalog_id"]]
                    if catalog_ids:
                        result["sources"] += [campus_store.source_metadata(row) for row in
                                              campus_store.materials(db, scope, version_ids=catalog_ids)]
                    db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('tool_result_used',%s,%s)",
                               (json.dumps({"context": context_hash, "result_id": verified["id"]}), "dify-audit"))
                    statistics_department = scope["department"]
                    remote_conv = ""
                    break
        if structured_requested and "analysis" not in result and not (empty_statistic and dependencies):
            result = dict(unavailable, sources=[])
            remote_conv = ""
        elif empty_statistic and dependencies:
            result["answer"] += f"\n\n（授权查数：{empty_statistic}暂无可用的统计数据。）"
        if attachment_only and result["status"] == "partial":
            result["answer"] = "以下内容来自本轮附件，知识库尚未核实。\n\n" + result["answer"]
        if attachments:
            result["attachment_names"] = [attachment.name for attachment in attachments]
        if (item.save_history or item.conversation_id) and (not attachments or attachment_dependencies):
            result["conversation_id"] = campus_history.append(
                db, user, item.conversation_id, question, result, history_dependencies, statistics_department,
                dify_conversation_id=remote_conv if result["status"] in ("answered", "partial", "clarify") else "",
                scope=scope, attachment_ids=attachment_dependencies)
        if user["role"] == "student" and item.event_id and not attachments and scope["department"]:
            db.execute("""
                INSERT INTO campus_events(department, source, external_id, topic, event_day, unanswered)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (scope["department"], campus_insights.QA_SOURCE, item.event_id, campus_store.classify(question),
                  campus_store.today(), result["mode"] in ("unanswered", "unavailable")))
    return result



def configured_insights_tokens(variable="DIFY_INSIGHTS_TOKENS"):
    entries = (entry.strip() for entry in os.getenv(variable, "").split(","))
    tokens = []
    for entry in filter(None, entries):
        token, separator, department = entry.partition(":")
        if not separator or not token or not department:
            raise ValueError(f"{variable} 须按 token:院系 配置")
        tokens.append((token.encode(), department))
    return tuple(tokens)


def _dify_scopes(request):
    """Departments the calling Dify workspace credential may read; 401 if unknown.

    ``DIFY_INSIGHTS_TOKENS="token:院系,..."`` binds a token to named departments.
    The deployment's own workspace token is configured as ``token:*``: it may read
    every department the platform actually has (``identity_spaces`` plus the
    demo access table), never a department nobody is assigned to. Authorization
    for a specific teacher still comes from that teacher's own profile.
    """
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value:
        raise HTTPException(401, "无效的统计访问凭据")
    scopes = {
        scope for token, scope in request.app.state.dify_insights_tokens
        if compare_digest(token, value.encode())
    }
    if not scopes:
        raise HTTPException(401, "无效的统计访问凭据")
    if "*" in scopes:
        with connect() as db:
            known = {row[0] for row in db.execute(
                "SELECT DISTINCT department FROM ssap_departments WHERE department <> ''").fetchall()}
        scopes = known
    return scopes


def _dify_insights_authorized(request, department):
    return department in _dify_scopes(request)


# Maximum candidate versions one tool call may submit for authorization.
MAX_CANDIDATES = 20
# Maximum characters of body text returned per authorized candidate.
MAX_EXCERPT = campus_store.MAX_EXCERPT


class Passage(BaseModel):
    """Where the index's hit sat: a hint the platform verifies against its own body before use."""
    version_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    texts: list[Annotated[str, Field(max_length=2000)]] = Field(default_factory=list, max_length=4)


class AuthorizeRequest(BaseModel):
    archive: bool = False
    query: str = Field(default="", max_length=600)
    request_context_id: str = Field(min_length=16, max_length=64)
    tool_name: str = Field(min_length=1, max_length=120)
    candidate_version_ids: list[str] = Field(default_factory=list, max_length=MAX_CANDIDATES)
    passages: list[Passage] = Field(default_factory=list, max_length=MAX_CANDIDATES)
    sys: dict = Field(default_factory=dict)


def _accepted_values(field):
    return [value for value in get_args(AnalysisRequest.model_fields[field].annotation) if value]


AUTHORIZED_DATA_HINT = (
    "参数未被接受，不要改名重试：metric 只能是 " + "、".join(_accepted_values("metric"))
    + "；months 为 YYYY-MM，多个用逗号分隔；review_status 留空或为 " + "、".join(_accepted_values("review_status"))
    + "。该工具只返回汇总统计，不提供学生名单或个人获奖情况；参数仍不合适时请直接说明无法统计。")


@app.get("/api/dify/authorized-data")
def dify_authorized_data(request: Request,
                         request_context_id: str = Query(..., min_length=16, max_length=64),
                         metric: str = Query(..., max_length=80), months: str = Query("", max_length=100),
                         category: str = Query("", max_length=80), review_status: str = Query("", max_length=30),
                         major: str = Query("", max_length=80), group_by: Literal["", "review_status"] = ""):
    from pydantic import ValidationError

    parameters = {"request_context_id", "metric", "months", "category", "review_status", "major", "group_by"}
    if set(request.query_params) - parameters:
        raise HTTPException(422, "查询含有未登记参数")
    with connect() as db:
        context = campus_context.resolve(db, context_id=request_context_id, app="teacher_chat",
                                         token_scopes=_dify_scopes(request))
        if not context.get("valid") or context.get("role") != "teacher":
            raise HTTPException(403, "查询授权已失效")
        scope = campus_store.profile(db, context, insights=True)
        if scope["department"] != context["department"]:
            raise HTTPException(403, "查询范围已变化")
        fingerprint = campus_context.hash_of(request_context_id)
        try:
            settings = AnalysisRequest(metric=metric, months=[m.strip() for m in months.split(",") if m.strip()],
                                       category=category, review_status=review_status, major=major)
        except ValidationError:
            # The Agent reads this text: naming the accepted values ends the guessing that
            # made it repeat refused calls on 2026-12-17.
            raise HTTPException(422, AUTHORIZED_DATA_HINT) from None
        db.execute("SET LOCAL statement_timeout = '5s'")
        campus_audit.record_start(db, context_hash=fingerprint, account_id=scope["account_id"],
                                  app="teacher_chat", tool_name="ssap_authorized_data")
        result = campus_tasks.calculate(db, scope, settings.metric, sorted(set(settings.months)) or [""],
                                           settings.category.strip(), settings.review_status, settings.major.strip(),
                                           group_by=group_by, protected=True)
        db.execute("UPDATE campus_analysis_results SET tool_context_hash=%s WHERE id=%s", (fingerprint, result["id"]))
        campus_audit.record_completion(db, context_hash=fingerprint, tool_name="ssap_authorized_data",
                                       result_count=result["coverage"], version_ids=[])
    return {**{field: result[field] for field in ("id", "label", "unit", "definition", "definition_version",
                 "category", "major", "review_status", "periods", "comparison", "coverage")},
            "data_versions": [source["version"] for source in result["sources"]]}


@app.get("/api/dify/profile-query")
def dify_profile_query(request: Request, request_context_id: str = Query(min_length=16, max_length=64)):
    scopes = _dify_scopes(request)
    with connect() as db:
        scope = campus_context.resolve(db, context_id=request_context_id, app=None, token_scopes=scopes)
        if not scope.get("valid") or scope["app"] != scope["role"] + "_chat":
            raise HTTPException(403, "档案查询凭据无效")
        fingerprint = campus_context.hash_of(request_context_id)
        row = db.execute("""SELECT profile_query FROM request_contexts WHERE id=%s
                          AND profile_receipt IS NULL FOR UPDATE""", (fingerprint,)).fetchone()
        if not row or not row[0]:
            raise HTTPException(403, "个人查询已使用或未授权")
        campus_profiles.lookup(db, scope, row[0])
        receipt = uuid4().hex
        db.execute("UPDATE request_contexts SET profile_receipt=%s WHERE id=%s", (receipt, fingerprint))
        return {"receipt": receipt}


def ask_profile(request, user, plan):
    """One records question through the one-time profile handle; None when the named student is not
    one the teacher may ask about, so the question goes on to the other paths."""
    target = plan["target"]
    if user["role"] != "student" and not (target.get("name") or target.get("login")):
        return None   # a teacher or an administrator has no record of their own to read here
    if target.get("name") and not target.get("login"):
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            # 「已通过的奖学金金额有多少」 asks for a figure, not for a student called 已通过: a name that
            # none of the teacher's granted students bears is not a records question. A 学号 is always
            # taken as named, and the lookup then says whether it may be read.
            if not db.execute("SELECT 1 FROM ssap_students(NULL,%s) LIMIT 1", (target["name"],)).fetchone():
                return None
    if plan.get("term_error"):
        raise HTTPException(422, plan["term_error"])
    key = os.getenv("DIFY_PROFILE_QUERY_KEY")
    base = os.getenv("DIFY_CHAT_BASE_URL", "").rstrip("/")
    if not key or not base:
        raise HTTPException(503, "个人档案查询工作流尚未部署")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        handle = campus_context.issue(db, user=user, app=user["role"] + "_chat")
        fingerprint = campus_context.hash_of(handle)
        db.execute("UPDATE request_contexts SET profile_query=%s WHERE id=%s", (Jsonb(plan), fingerprint))
    try:
        response = httpx.post(base + "/workflows/run", headers={"Authorization": "Bearer " + key},
                              json={"inputs": {"request_context_id": handle}, "response_mode": "blocking",
                                    "user": "ssap-profile"}, timeout=20, trust_env=False)
        response.raise_for_status()
        data = response.json()["data"]
        output = data["outputs"]
        if output["status"] == 403:
            raise HTTPException(403, "无法核实查询对象或查档权限")
        if data["status"] != "succeeded" or output["status"] != 200:
            raise HTTPException(502, "个人档案工作流查询失败")
        receipt = json.loads(output["result"])["receipt"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, "个人档案工作流未返回有效凭据") from exc
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        row = db.execute("""DELETE FROM request_contexts WHERE id=%s AND account_id=%s
                            AND profile_receipt=%s AND expires_at>now() RETURNING department""",
                         (fingerprint,user["account_id"],receipt)).fetchone()
        scope = campus_store.profile(db,user)
        if not row or row[0] != scope["department"]:
            raise HTTPException(403, "档案查询授权已失效")
        answer = campus_profiles.lookup(db, scope, plan)
        db.execute("INSERT INTO campus_audit(action,target,operator) VALUES('profile-read',%s,%s)",
                   (json.dumps({"fields":plan["fields"],"term":plan["term"],"context":fingerprint}), user["login"]))
        return answer


@app.get("/api/dify/context")
def dify_context(request: Request, request_context_id: str = "", app: str = ""):
    """Resolve an opaque request_context_id into the scope a Workflow Tool may use.

    Called by the retrieval / insights tools with the workspace bearer. Only the
    role, department and position the platform already decided for the signed-in
    account are returned; the handle itself carries nothing. Invalid or expired
    handles return ``valid=false`` so the tool retrieves nothing.

    No version list is returned. The tool searches its knowledge bases, hands a
    bounded candidate list to ``POST /api/dify/retrieval/authorize``, and only
    then receives authorized bodies. Enumerating every approved version per
    request would grow with the corpus and is deliberately not done.
    """
    scopes = _dify_scopes(request)
    if app not in campus_dify_chat.APP_KEYS:
        raise HTTPException(400, "未知的 Dify 应用")
    with connect() as db:
        result = campus_context.resolve(db, context_id=request_context_id, app=app, token_scopes=scopes)
    if result.get("valid") and app == "student_chat":
        result["department"] = ""
    return result


@app.post("/api/dify/retrieval/authorize")
def dify_retrieval_authorize(item: AuthorizeRequest, request: Request):
    """Authorize the candidate versions a retrieval tool actually found.

    The tool sends the opaque handle, its own logical name, the platform version
    ids it found in the knowledge-base metadata and whatever ``sys.*`` run
    identifiers its workflow could read. The platform re-checks each candidate
    against the same visibility rule used for citations (published, in effect,
    source active, audience, department, position), records the invocation as
    started → succeeded, and returns only the authorized bodies: the start of each
    material and, when the tool also sends ``passages`` (where the index's hits sat),
    that passage where it occurs in the body.

    A second call from the same empty regular retrieval may search the historical
    directory. This call ignores supplied version ids and enforces the same permissions.
    """
    scopes = _dify_scopes(request)
    context_hash = campus_context.hash_of(item.request_context_id)
    with connect() as db:
        # The same endpoint serves both retrieval tools: the handle itself says which
        # Dify app issued it, so a student handle can never authorize teacher material.
        scope = campus_context.resolve(db, context_id=item.request_context_id, app=None, token_scopes=scopes)
        if not scope.get("valid"):
            raise HTTPException(403, "请求上下文无效或无权访问")
        app = scope["app"]
        current = campus_store.profile(db, scope)
        scope["insights"] = current["insights"] and current["department"] == scope["department"]
        campus_audit.record_start(db, context_hash=context_hash, account_id=scope["account_id"],
                                  app=app, tool_name=item.tool_name, sys=item.sys)
        candidates = _candidate_ids(item.candidate_version_ids)
        if item.archive:
            run_id = str(item.sys.get("workflow_run_id") or "")
            if not run_id or not db.execute("""
                SELECT 1 FROM dify_tool_invocations WHERE request_context_hash=%s AND tool_name=%s
                AND tool_workflow_run_id=%s AND status='succeeded' AND result_count=0
            """, (context_hash,item.tool_name,run_id)).fetchone():
                raise HTTPException(403, "常规检索尚未确认无匹配结果")
            # The archive library returned what is still indexed; the directory knows the rest. Both
            # lists go through the same archived-state and audience check below.
            candidates = list(dict.fromkeys(candidates + campus_store.archive_candidates(db, scope, item.query)))
        rows = campus_store.authorized_candidates(db, scope, candidates, archive=item.archive)
        history = campus_store.replacement_history(db, scope, {row["id"] for row in rows})
        campus_audit.record_completion(db, context_hash=context_hash, tool_name=item.tool_name,
                                       result_count=len(rows), version_ids=[row["id"] for row in rows], sys=item.sys)
        # The index's own hits, grouped by version. A passage is used only for a row authorized below,
        # and only where it occurs in that row's body: the Agent reads the platform's text, never the index's.
        hits = {}
        for passage in item.passages:
            hits.setdefault(passage.version_id, []).extend(text for text in passage.texts if text.strip())
        return {"authorized": [{
            "version_id": row["id"], "title": row["title"], "category": row["category"],
            "department": row["department"] if "department" in row else scope["department"],
            "keywords": row["keywords"], "search_summary": row["search_summary"],
            "publisher": row["publisher"], "audience": row["audience"], "version": row["version"],
            "effective_on": row["effective_on"], "expires_on": row["expires_on"],
            "reference_notice": campus_store.reference_notice(row),
            "superseded_versions": history.get(row["id"], []),
            "body": campus_store.excerpt(row["body"], hits.get(str(row["id"]), ())),
        } for row in rows], "rejected": sorted(set(candidates) - {row["id"] for row in rows})}


def _candidate_ids(values):
    ids = []
    for value in values:
        text = str(value).strip()
        if text.isdigit() and 0 < int(text) <= 2**63 - 1 and int(text) not in ids:
            ids.append(int(text))
    return ids[:MAX_CANDIDATES]


@app.get("/api/dify/insights")
def dify_insights(request: Request, department: str = "", request_context_id: str = "", period: str = "weekly",
                  tool_name: str = ""):
    """Read-only anonymous aggregates for Dify workflows (teacher tools, scheduled report).

    Bearer tokens are configured as ``DIFY_INSIGHTS_TOKENS="token:department,..."``.
    With ``request_context_id`` the department comes from the resolved context
    (the teacher's own department, checked against the credential's scope);
    without it the explicit ``department`` must be inside the credential scope.
    No account, student identity or conversation is ever returned. Small-sample
    merging is applied by ``campus_insights`` before anything leaves the platform.
    """
    scopes = _dify_scopes(request)
    if period not in ("weekly", "monthly"):
        raise HTTPException(400, "period 须为 weekly 或 monthly")
    audit_hash, audit_account, audit_app = "", 0, ""
    if request_context_id:
        with connect() as db:
            scope = campus_context.resolve(db, context_id=request_context_id, app="teacher_chat", token_scopes=scopes)
        if not scope.get("valid"):
            raise HTTPException(403, "请求上下文无效或无权访问")
        with connect() as db:
            current_scope = campus_store.profile(db, scope, insights=True)
        if current_scope["department"] != scope["department"]:
            raise HTTPException(403, "请求上下文已失效")
        department = scope["department"]
        audit_hash = campus_context.hash_of(request_context_id)
        audit_account, audit_app = scope.get("account_id") or 0, scope.get("app") or "teacher_chat"
    elif not _dify_insights_authorized(request, department):
        raise HTTPException(403, "该凭据无权访问此院系统计")
    with connect() as db:
        # A department is real when any account holds it: campus_access carries the primary
        # teacher grant, identity_spaces a second space. Both must count, or a department whose
        # teachers were granted through campus_access looks nonexistent to the Dify tools.
        row = db.execute("""
            SELECT 1 FROM ssap_departments WHERE department=%s LIMIT 1
        """, (department,)).fetchone()
        if not row:
            raise HTTPException(404, "院系不存在")
        reports = campus_insights.reports(db, department, period=period)
        if tool_name:
            # The statistics callers report themselves so the turn has a completed tool.
            campus_audit.record_start(db, context_hash=audit_hash, account_id=audit_account, app=audit_app,
                                      tool_name=tool_name)
            campus_audit.record_completion(db, context_hash=audit_hash, tool_name=tool_name,
                                           result_count=len(reports), version_ids=[], error_code="")
        return {
            "reports": reports,
            "threshold": campus_insights.MIN_EVENTS,
            "definitions": campus_insights.DEFINITIONS,
            "period": period,
        }


def ingest_scopes(request):
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    scopes = {scope for secret, scope in request.app.state.dify_ingest_tokens
              if scheme.lower() == "bearer" and token and compare_digest(secret, token.encode())}
    if not scopes:
        raise HTTPException(401, "无效的资料整理服务凭据")
    return scopes


@app.get("/api/dify/ingest/check")
def dify_ingest_check(request: Request, source_id: str = Query(min_length=1, max_length=64),
                      document: str = Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$"),
                      version: str = Query(min_length=1, max_length=60), position: str = Query("", max_length=120)):
    scopes = ingest_scopes(request)
    with connect() as db:
        source = material_review.registered_source(db, source_id, scopes)
        return material_review.lookup_versions(db, source_id, document, source, position=position)


@app.post("/api/dify/ingest/check")
def dify_ingest_compare_candidates(item: material_review.LineageRequest, request: Request):
    scopes = ingest_scopes(request)
    with connect() as db:
        source = material_review.registered_source(db, item.source_id, scopes)
        return material_review.lineage_for_run(db, item.source_id, item.document, source, item)


@app.post("/api/dify/ingest/tickets")
def dify_ingest_ticket(item: material_review.Submission, request: Request):
    scopes = ingest_scopes(request)
    with connect() as db:
        return material_review.submit(db, item, scopes)


@app.post("/api/dify/ingest/tickets/{ticket_id}/runtime")
def dify_ingest_runtime(item: material_review.RuntimeReceipt, request: Request,
                        ticket_id: int = Path(ge=1, le=material_review.MAX_ID)):
    scopes = ingest_scopes(request)
    with connect() as db:
        material_review.registered_source(db, item.source_id, scopes)
        row = material_review.record_runtime(db, ticket_id, item.source_id, item.document,
                                             item.version, item.run_id, item.metrics)
        if row is None:
            raise HTTPException(404, "未找到本次运行创建的工单")
        return {"extraction_ok": row[0]}


@app.post("/api/dify/ingest/review", status_code=410)
def legacy_dify_ingest_review():
    raise HTTPException(410, "请在智绘学工工作资料库处理审核工单")


@app.get("/api/staff/files")
def staff_files(search: str = Query("", max_length=120), user=Depends(teacher)):
    with security.connect_as(user) as db:
        rows = db.execute("""SELECT ticket_id,filename,title,status,school FROM ssap_teacher_files()
                             WHERE strpos(lower(filename || ' ' || title),lower(%s))>0
                             ORDER BY ticket_id DESC""", (search.strip(),))
        return [dict(id=str(key), filename=name, title=title, status=status, school=school)
                for key, name, title, status, school in rows]


def teacher_file(db, ticket_id, workbook=None):
    row = db.execute("""SELECT filename,body FROM ssap_teacher_files(%s)
                        WHERE %s::boolean IS NULL OR workbook=%s""", (ticket_id, workbook, workbook)).fetchone()
    if not row:
        raise HTTPException(404, "文件不存在或不可见")
    db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('teacher-file-read',%s,ssap_uid()::text)",
               (str(ticket_id),))
    return Response(bytes(row[1]), media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row[0], safe=""),
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/api/staff/files/{ticket_id}")
def download_teacher_file(ticket_id: int = Path(ge=1, le=material_review.MAX_ID), user=Depends(teacher)):
    with security.connect_as(user) as db:
        return teacher_file(db, ticket_id)


@app.get("/api/staff/material-catalog")
def material_catalog(request: Request, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        knowledge = campus_dify.configuration()
        targets = {c: str(knowledge.dataset_for(c)) for c in campus_dify.INDEXABLE
                   if knowledge and knowledge.manages(c)}
        rows = db.execute("""
            SELECT v.id,v.document,v.version,v.title,v.category,v.effective_on,v.expires_on,
                s.name,s.owner,v.department,v.audience_roles,
                CASE WHEN v.state='published' AND v.expires_on<%(today)s THEN 'expired' ELSE v.state END,
                CASE WHEN v.state='archived' THEN 'directory' WHEN i.ready THEN 'ready' WHEN coalesce(i.last_error,'')<>''
                     THEN 'retrying' ELSE 'pending' END,
                t.id,d.id,d.period,d.source,t.run_id
            FROM campus_versions v JOIN campus_documents doc ON doc.key=v.document
            JOIN campus_sources s ON s.key=doc.source
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            LEFT JOIN campus_data_versions d ON d.catalog_id=v.id
            LEFT JOIN campus_dify_index i ON i.version_id=v.id
                AND i.dataset_id=(%(targets)s::jsonb->>v.category)::uuid
            WHERE (v.department='' OR v.department=%(department)s OR
               (%(role)s='teacher' AND v.id IN (SELECT version_id FROM ssap_teacher_files() WHERE version_id IS NOT NULL)))
              AND v.audience_roles && ARRAY['teacher','student']::text[] AND (v.position='' OR v.position=%(position)s)
              AND (%(insights)s OR (v.wall_observation_id IS NULL AND d.id IS NULL AND NOT EXISTS (
                   SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)))
            AND (v.wall_observation_id IS NULL OR v.state='published')
            ORDER BY v.wall_observation_id IS NOT NULL, v.id DESC LIMIT 100
        """, dict(scope, today=campus_store.today(), targets=json.dumps(targets))).fetchall()
        return [dict(zip(("id","document","version","title","category","effective_on","expires_on","source",
                          "owner","department","roles","state","index","ticket_id","data_version","period",
                          "data_source","run_id"), row)) for row in rows]


@app.get("/api/staff/material-reviews")
def staff_material_review_queue(request: Request, status: material_review.Status = "pending",
                                limit: int = Query(30, ge=1, le=100),
                                cursor: int | None = Query(None, ge=1, le=material_review.MAX_ID),
                                user=Depends(staff_member)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return material_review.list_tickets(db, user["account_id"], status, limit, cursor)


@app.get("/api/staff/material-reviews/{ticket_id}")
def staff_material_review_detail(request: Request, ticket_id: int = Path(ge=1, le=material_review.MAX_ID),
                                 user=Depends(staff_member)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        detail = material_review.detail(db, user["account_id"], ticket_id, request.app.state.knowledge)
        if detail["version_evidence"].get("workbook"):
            detail["workbook"] = workbooks.inspect(db, user, ticket_id)
        return detail


@app.get("/api/staff/material-reviews/{ticket_id}/workbook")
def review_workbook(request: Request, ticket_id: int = Path(ge=1, le=material_review.MAX_ID),
                    user=Depends(staff_member)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        if user["role"] == "teacher":
            return teacher_file(db, ticket_id, workbook=True)
        scope = campus_store.profile(db, user, insights=True)
        row = db.execute("""
            SELECT w.filename,w.original FROM campus_workbooks w JOIN material_review_tickets t ON t.id=w.ticket_id
            WHERE t.id=%(ticket)s AND w.department=%(department)s AND """ + material_review.VISIBLE,
            dict(ticket=ticket_id, account=user["account_id"], department=scope["department"])).fetchone()
        if not row:
            raise HTTPException(404, "表格不存在或不在当前审核范围")
        db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('workbook-download',%s,%s)",
                   (str(ticket_id), str(user["account_id"])))
        return Response(bytes(row[1]), media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row[0], safe=""),
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/api/staff/material-reviews/{ticket_id}/decision")
def staff_material_review_decision(item: material_review.Decision, request: Request,
                                   ticket_id: int = Path(ge=1, le=material_review.MAX_ID), user=Depends(staff_member)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return material_review.decide(db, user["account_id"], ticket_id, item, request.app.state.knowledge,
                                      reviewer=user)


@app.get("/api/staff/material-sources")
def staff_material_sources(request: Request, document: str = Query(default="", max_length=64),
                           user=Depends(staff_member)):
    """Registered sources a teacher may submit material under, for the 工作资料库 upload form."""
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        material_review.grants(db, user["account_id"])
        next_version_document = document if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", document or "") else ""
        with db.cursor() as query:
            rows = query.execute("""
                SELECT s.key, s.name, s.department, s.homepage FROM campus_sources s
                WHERE s.active AND s.kind NOT IN ('校园墙','匿名问卷','匿名反馈')
                  AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                              AND (s.department='' OR g.department='' OR g.department=s.department))
                ORDER BY s.department, s.name
            """, (user["account_id"],)).fetchall()
        # Departments this teacher may review, for registering a source from the same form.
        with db.cursor() as query:
            scope = [row[0] for row in query.execute(
                "SELECT DISTINCT department FROM material_review_grants WHERE account_id=%s ORDER BY 1",
                (user["account_id"],)).fetchall()]
            if "" in scope:
                scope = [row[0] for row in query.execute("""
                    SELECT DISTINCT department FROM campus_sources WHERE department <> ''
                    UNION SELECT DISTINCT department FROM ssap_departments WHERE department <> ''
                    ORDER BY 1
                """).fetchall()]
        with db.cursor() as query:
            used = [row[0] for row in query.execute(
                "SELECT version FROM material_review_tickets WHERE document=%s"
                " UNION SELECT version FROM campus_versions WHERE document=%s",
                (next_version_document, next_version_document)).fetchall()] if next_version_document else []
    return {"items": [{"source_id": r[0], "name": r[1], "department": r[2], "homepage": r[3]} for r in rows],
            "departments": scope, "intake_configured": campus_intake.configured(),
            "next_version": campus_intake.next_version(campus_store.today().isoformat(), used)}


class SourceDraft(BaseModel):
    """A source a teacher registers while submitting material, within their own review scope."""
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    owner: str = Field(min_length=1, max_length=120)
    homepage: HttpUrl
    department: str = Field(min_length=1, max_length=120)


@app.post("/api/staff/material-sources")
def staff_material_source_register(item: SourceDraft, request: Request, user=Depends(staff_member)):
    """Register a source the teacher may submit under.

    The department comes from the teacher's own review grant, so a teacher cannot open a source for
    a department they are not authorized to review.
    """
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        material_review.grants(db, user["account_id"])
        grants = [row[0] for row in db.execute(
            "SELECT department FROM material_review_grants WHERE account_id=%s", (user["account_id"],)).fetchall()]
        if "" not in grants and item.department not in grants:
            raise HTTPException(403, "只能为本人审核范围内的院系登记资料来源")
        if db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (item.key,)).fetchone():
            raise HTTPException(409, "该来源标识已登记，请直接选用")
        db.execute("""
            INSERT INTO campus_sources(key, name, kind, owner, homepage, department, cadence)
            VALUES (%s,%s,'官方数据',%s,%s,%s,'按需更新')
        """, (item.key, item.name, item.owner, str(item.homepage), item.department))
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('register-source', %s, %s)",
                   (item.key, str(user["account_id"])))
        return {"source_id": item.key, "name": item.name, "department": item.department,
                "homepage": str(item.homepage)}


@app.get("/api/admin/tasks")
def staff_tasks(request: Request, selected: int | None = None, user=Depends(admin)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.queue(db, campus_store.profile(db, user), selected)


@app.post("/api/admin/tasks")
def collect_directory(item: campus_tasks.Directory, request: Request, user=Depends(admin)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.create(db, user["account_id"], item, str(request.base_url).rstrip("/"))


@app.post("/api/admin/tasks/{job}/{action}")
def control_collection(job: int, action: Literal["pause", "resume", "restart", "daily", "cancel"],
                       request: Request, user=Depends(admin)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.control(db, user["account_id"], job, action, administrator=True)


@app.get("/api/staff/tasks")
def teacher_collections(request: Request, selected: int | None = None, user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.queue(db, dict(campus_store.profile(db, user), collections_only=True), selected)


@app.post("/api/staff/tasks")
def teacher_collect(item: campus_tasks.Directory, request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.create(db, user["account_id"], item, str(request.base_url).rstrip("/"),
                                   manual_review=True)


@app.post("/api/staff/tasks/{job}/{action}")
def teacher_control(job: int, action: Literal["pause", "resume", "restart", "daily", "cancel"],
                    request: Request, user=Depends(teacher)):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return campus_tasks.control(db, user["account_id"], job, action)


class BatchEntry(BaseModel):
    number: int = Field(ge=1, le=40)
    ticket: int | None = Field(default=None, ge=1, le=material_review.MAX_ID)
    table: UUID | None = None


class BatchReview(BaseModel):
    entries: list[BatchEntry] = Field(min_length=2, max_length=40)


def batch_evidence(db, user, entries):
    tickets = {entry.ticket for entry in entries if entry.ticket}
    tables = {entry.table for entry in entries if entry.table}
    if (len({entry.number for entry in entries}) != len(entries)
            or len(tickets) + len(tables) != len(entries)
            or any((entry.ticket is None) == (entry.table is None) for entry in entries)):
        raise HTTPException(422, "每个序号须对应一份不同的工单或表格识别记录")
    items = {}
    if tickets:
        rows = db.execute("""
            SELECT t.id, t.material->>'title', t.summary, t.version, t.material->>'effective_on',
                   t.material->>'audience', s.name, t.version_note, t.revision
            FROM material_review_tickets t JOIN campus_sources s ON s.key=t.source_id
            WHERE t.id=ANY(%(ids)s) AND """ + material_review.VISIBLE,
            {"ids": list(tickets), "account": user["account_id"]}).fetchall()
        for key, title, summary, version, effective, audience, source, note, revision in rows:
            items[key] = dict(title=title, summary=summary[:400], version=version, effective_on=effective,
                              audience=audience, source=source, changes=note[:200], revision=revision)
    if tables:
        scope = campus_store.profile(db, user, insights=True)
        rows = db.execute("""
            SELECT id,proposal FROM campus_table_schema_runs WHERE id=ANY(%s) AND account_id=%s
              AND department=%s AND created_at > now() - interval '1 day'
        """, (list(tables), user["account_id"], scope["department"])).fetchall()
        for key, proposal in rows:
            items[key] = dict(table=campus_analysis.KIND_LABELS[proposal["kind"]],
                              fields=[campus_analysis.FIELD_LABELS[k] for k in proposal["mapping"]])
    if len(items) != len(entries):
        raise HTTPException(404, "审核工单不可查看或表格识别记录已失效")
    evidence = [dict(number=entry.number, **items[entry.ticket or entry.table]) for entry in entries]
    return evidence


@app.post("/api/staff/materials/batch-review")
def review_batch(item: BatchReview, request: Request, user=Depends(staff_member)):
    material_review.check_origin(request)
    key = os.getenv("DIFY_BATCH_REVIEW_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "混合资料归纳工作流尚未部署")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        evidence = batch_evidence(db, user, item.entries)
    try:
        result, run_id = campus_intake.run_workflow({"items": evidence}, api_key=key, schema_only=True)
    except (campus_intake.IntakeUnavailable, campus_intake.IntakeRejected, campus_intake.IntakeTimedOut):
        raise HTTPException(502, "本批归纳失败，已生成的工单仍可审核") from None
    if (not isinstance(result, dict) or set(result) != {"summary", "review"}
            or not all(isinstance(v, str) and v.strip() and len(v) <= 1500 for v in result.values())):
        raise HTTPException(502, "批次归纳格式无效")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        if evidence != batch_evidence(db, user, item.entries):
            raise HTTPException(409, "资料已修改，请重新归纳")
    return dict(result, run_id=run_id)


@app.post("/api/staff/materials/route")
def route_upload(file: UploadFile = File(), user=Depends(staff_member)):
    """What each sheet of an uploaded table is (account roster, records, or plain material), so the one
    upload entry can send it where it belongs. Reads the file only: no database, no model."""
    raw = file.file.read(campus_files.MAX_FILE + 1)
    if len(raw) > campus_files.MAX_FILE:
        raise HTTPException(413, f"文件不能超过 {campus_files.MAX_FILE // 1024 // 1024} MiB")
    return campus_records.classify_upload(raw, file.filename or "")


@app.post("/api/staff/materials/unpack")
def unpack_materials(request: Request, file: UploadFile = File(), limit: int = Form(40, ge=1, le=40),
                     user=Depends(staff_member)):
    import campus_archives
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        material_review.grants(db, user["account_id"])
    filename, content = read_table_upload(file)
    try:
        files, ignored = campus_archives.unpack(filename, content, limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    chunks, media = campus_archives.multipart(files, ignored)
    return StreamingResponse(chunks, media_type=media, headers={"Cache-Control": "private, no-store"})


def record_sheets(filename, content, route):
    """Keep account data out of the teacher review file, including hidden workbook content."""
    titles = {sheet["sheet"] for sheet in route["records"]}
    book = Workbook()
    book.remove(book.active)
    for title, rows in campus_records.sheets(filename, content):
        if title in titles:
            tab = book.create_sheet(title)
            for index, row in enumerate(rows, 1):
                tab.append(row)
                for cell in tab[index]:
                    if cell.data_type == "f":
                        cell.data_type = "s"
    buffer = BytesIO()
    book.save(buffer)
    buffer.seek(0)
    return UploadFile(buffer, filename=filename.rsplit(".", 1)[0] + "-成长记录.xlsx")


@app.post("/api/staff/materials/submit")
def staff_material_submit(request: Request,
                          version: str = Form(min_length=1, max_length=60),
                          source_id: str = Form("", pattern=r"^$|^[a-z0-9][a-z0-9_-]{0,63}$"),
                          document: str = Form("", pattern=r"^$|^[a-z0-9][a-z0-9_-]{0,63}$"),
                          confirmation: str = Form("", max_length=1024),
                          default_department: str = Form("", max_length=120),
                          route_kind: str = Form("", max_length=20),
                          version_explicit: str = Form(default="", pattern=r"^$|^(true|false)$"),
                          url: str = Form(default="", max_length=2000),
                          text: str = Form(default="", max_length=campus_files.MAX_TEXT),
                          file: UploadFile | None = File(default=None), user=Depends(staff_member)):
    """Submit material to the deployed information Agent for teacher review.

    A teacher may attach a file, paste the text, or name a URL. The platform stores the original and
    hands it to the Agent, which decides the source, category and scope; the teacher can correct any
    of that in the review ticket. Nothing is published here.
    """
    material_review.check_origin(request)
    if file and (file.filename or "").lower().endswith((".xlsx", ".xls", ".xlsm", ".csv")):
        if text.strip() or url.strip():
            raise HTTPException(422, "每项资料只能包含一个来源")
        filename, content = read_table_upload(file)
        route = campus_records.classify_upload(content, filename)
        if route["reason"]:
            raise HTTPException(422, "表格无法识别，请检查文件后重试")
        if route_kind and route_kind != route["kind"]:
            raise HTTPException(409, "识别结果已变化，请重新确认")
        if route["kind"] != "material":
            if not route_kind:
                raise HTTPException(409, "请核对学生数据的导入范围后确认提交")
            file.file.seek(0)
            if route["roster"] and (not confirmation or route["roster"]["sheet"] != route["sheets"][0]["title"]
                                    or sum(t["kind"] == "roster" for t in route["sheets"]) != 1):
                raise HTTPException(422, "请将唯一的账号名册放在首个工作表，预览后确认")
            if route["roster"] and any(t["kind"] == "material" for t in route["sheets"]):
                raise HTTPException(422, "名册中含有未识别的工作表，请将普通资料单独放入同一批次")
            records_file = record_sheets(filename, content, route) if route["kind"] == "mixed" else file
            notices = []
            if user["role"] == "admin":
                with security.connect_as(user) as db:
                    locked_session(db, request, user)
                    ctx = (db, user)
                    if route["roster"]:
                        imported = campus_admin.import_accounts(file, False, default_department, ctx, confirmation)
                        notices.append(f"名册已处理 {imported['count']} 人")
                    if route["records"]:
                        staged = campus_records.intake_workbook(records_file, "", "", "", ctx)
                        notices.append(f"已生成 {1 + len(staged['others'])} 份变更清单，请到档案入库核对")
                        notices.extend(staged["unread"])
                return {"intake": " · ".join(notices)}
            if route["roster"]:
                imported = campus_admin.teacher_roster_import(request, file, False, confirmation, user)
                notices.append(f"本院名册已处理 {imported['count']} 人")
                if not route["records"]:
                    return {"intake": notices[0]}
                filename, content = read_table_upload(records_file)
            # Teacher record sheets retain the existing approval and student-record intake flow.
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            repeat = campus_intake.match_upload(db, content, workbook=True)
            if repeat:
                return repeat
            scope = campus_store.profile(db, user, insights=True)
            college = scope["department"]
            source_id, _ = workbooks.source_for(db, scope, source_id)
            base_name = re.sub(r"\s*[（(]\d+[）)](?=\.(?:csv|xlsx|xls)$)", "", filename, flags=re.I)
            identity_key = "\n".join((college, source_id, base_name))
            document = document or "workbook-" + sha256(identity_key.encode()).hexdigest()[:32]
            repeat = workbooks.duplicate(db, college, source_id, sha256(content).hexdigest(), document)
            if repeat:
                return repeat
        try:
            sheets, skipped = campus_workbook.parse(filename, content)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        proposals, runs = workbooks.classify(sheets, table_types())
        descriptors = workbooks.describe(sheets, proposals, college)
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            scope = campus_store.profile(db, user, insights=True)
            if scope["department"] != college:
                raise HTTPException(409, "学院权限已变化，请重新提交")
            repeat = campus_intake.match_upload(db, content, workbook=True)
            if repeat:
                return repeat
            return workbooks.file_ticket(db, scope, source_id, filename, content, document,
                                         version if version_explicit == "true" else "",
                                         sheets, skipped, descriptors, runs)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        if file and user["role"] == "teacher":
            content = file.file.read(campus_intake.MAX_FILE + 1)
            file.file.seek(0)
            if 0 < len(content) <= campus_intake.MAX_FILE:
                repeat = campus_intake.match_upload(db, content, session_lock=True)
                if repeat:
                    return repeat
        material_review.grants(db, user["account_id"])
        if not (file is not None or url.strip() or text.strip()):
            raise HTTPException(422, "请上传附件、粘贴正文或提供资料网址")
        if source_id:
            row = db.execute("""
                SELECT 1 FROM campus_sources s WHERE s.key=%s AND s.active
                  AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                              AND (s.department='' OR g.department='' OR g.department=s.department))
            """, (source_id, user["account_id"])).fetchone()
            if not row:
                raise HTTPException(404, "资料来源不可用或不在您的审核范围内")
        else:
            # The information Agent judges the source; the platform still needs one registered source
            # to file the ticket under, so use the registered source of the teacher's own department,
            # or register the named site itself.
            source_id = campus_intake.default_source(db, user["account_id"])
            if not source_id and url.strip():
                source_id = campus_intake.site_source(db, user["account_id"], url.strip())
            if not source_id:
                raise HTTPException(403, "当前没有可提交资料的已登记来源，请先登记一个来源")
        origin = str(request.base_url).rstrip("/")
        if not file and campus_oa.supported(url.strip()):
            task = campus_tasks.create(db, user["account_id"], campus_tasks.Directory(
                root=url.strip(), source_id=source_id), origin, manual_review=True)
            return {"collection_id": task["id"], "auth_required": True}
        files = {}
        try:
            original = campus_intake.read_url(url.strip(), attachments=files) if url.strip() and not file else None
        except campus_crawler.AuthenticationRequired as exc:
            if not campus_oa.school(url.strip()):
                raise HTTPException(422, "尚未配置该网站的身份认证") from exc
            task = campus_tasks.create(db, user["account_id"], campus_tasks.Directory(
                root=url.strip(), source_id=source_id, page_limit=1), origin, manual_review=True)
            db.execute("UPDATE web_collections SET state='paused',message=%s WHERE id=%s",
                       (campus_oa.WAIT, task["id"]))
            return {"collection_id": task["id"], "auth_required": True}
        task = {}
        if files:
            job = campus_tasks.collect_files(db, user["account_id"], source_id, origin, url.strip(), files)
            task = {"collection_id": job, "attachment_count": len(files)}
            if not original[2]:
                return task
        result = campus_intake.submit(db, user["account_id"], source_id=source_id, version=version,
                                    document=document or "", origin=origin, original=original,
                                    upload=file, text=text, url=url.strip(),
                                    version_explicit=version_explicit == "true")
        return {**result, **task}


class InsightDraft(BaseModel):
    """Draft the scheduled-insights Workflow hands to the platform for teacher review."""
    department: str = Field(min_length=1, max_length=120)
    period: str = Field(min_length=1, max_length=64)
    period_kind: str = Field(default="weekly", pattern=r"^(weekly|monthly)$")
    report_md: str = Field(min_length=1, max_length=8000)
    to_verify: list[str] = Field(default_factory=list, max_length=40)
    suggestions: list[str] = Field(default_factory=list, max_length=40)
    metrics_used: list[str] = Field(default_factory=list, max_length=40)
    numbers_verified: bool = True
    unverified_numbers: list[str] = Field(default_factory=list, max_length=40)
    run_id: str = Field(default="", max_length=64)


@app.get("/api/dify/insights/departments")
def dify_insight_departments(request: Request):
    """Departments the calling Dify credential may run scheduled analysis for.

    The scheduled-insights Workflow asks this first and runs one independent
    analysis per department, so no fixed environment variable can pin every
    run to a single department. Each department is still authorized separately
    when its statistics are fetched and when its draft is saved.
    """
    scopes = sorted(_dify_scopes(request))
    with connect() as db:
        known = {row[0] for row in db.execute("""
            SELECT DISTINCT department FROM ssap_departments WHERE department <> ''
        """).fetchall()}
    return {"departments": [name for name in scopes if name in known], "scope": scopes}


@app.post("/api/dify/insights/drafts")
def save_insight_draft(item: InsightDraft, request: Request):
    """Store a scheduled-insights report as a pending draft (bearer-authenticated).

    The Workflow runs unattended; its report is not published here. It is kept
    as a draft for a teacher of that department to review and save through
    ``POST /api/staff/insights/reports`` with their own session.
    """
    scopes = _dify_scopes(request)
    if item.department not in scopes:
        raise HTTPException(403, "该凭据无权保存该院系研判草稿")
    with connect() as db:
        row = db.execute("""
            SELECT 1 FROM ssap_departments WHERE department=%s LIMIT 1
        """, (item.department,)).fetchone()
        if not row:
            raise HTTPException(404, "院系不存在")
        db.execute("""
            INSERT INTO insight_drafts(department, period, period_kind, report_md, to_verify, suggestions,
                                       metrics_used, numbers_verified, unverified_numbers, run_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (item.department, item.period, item.period_kind, item.report_md, item.to_verify, item.suggestions,
              item.metrics_used, item.numbers_verified, item.unverified_numbers, item.run_id))
        draft_id = db.fetchone()[0]
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('insight_draft', %s, %s)",
                   (json.dumps({"department": item.department, "period": item.period, "run_id": item.run_id,
                                "draft": draft_id}, ensure_ascii=False), "dify-schedule"))
        return {"draft_id": draft_id}


@app.get("/api/staff/insights/drafts")
def list_insight_drafts(user=Depends(teacher)):
    """Pending scheduled-insights drafts for the teacher's own department."""
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user, insights=True)
        rows = db.execute("""
            SELECT id, period, period_kind, report_md, to_verify, suggestions, metrics_used,
                   numbers_verified, unverified_numbers, run_id, created_at
            FROM insight_drafts WHERE department=%s AND status='pending' ORDER BY created_at DESC LIMIT 20
        """, (scope["department"],)).fetchall()
        return [{"id": r[0], "period": r[1], "period_kind": r[2], "report_md": r[3], "to_verify": r[4],
                 "suggestions": r[5], "metrics_used": r[6], "numbers_verified": r[7], "unverified_numbers": r[8],
                 "run_id": r[9], "created_at": r[10]} for r in rows]


class InsightReport(BaseModel):
    report_md: str = Field(min_length=1, max_length=8000)
    period: str = Field(default="", max_length=64)
    period_kind: str = Field(default="weekly", pattern=r"^(weekly|monthly)$")
    to_verify: list[str] = Field(default_factory=list, max_length=40)
    suggestions: list[str] = Field(default_factory=list, max_length=40)
    metrics_used: list[str] = Field(default_factory=list, max_length=40)
    numbers_verified: bool = True
    unverified_numbers: list[str] = Field(default_factory=list, max_length=40)
    run_id: str = Field(default="", max_length=64)
    draft_id: int | None = None


@app.post("/api/staff/insights/reports")
def save_insight_report(item: InsightReport, request: Request, user=Depends(teacher)):
    """Save a human-reviewed insight report for the teacher's own department.

    The Workflow output is only saved after a teacher confirms it; numbers that
    the Workflow could not verify are recorded so the dashboard can flag them.
    When ``draft_id`` names a scheduled-insights draft of this department, the
    draft is marked saved so it leaves the pending list.
    """
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        if not item.numbers_verified:
            raise HTTPException(422, "报告中存在无法对应到统计结果的数字，请修正后再保存")
        db.execute("""
            INSERT INTO insight_reports(department, period, period_kind, report_md, to_verify, suggestions,
                                        metrics_used, numbers_verified, unverified_numbers, run_id, reviewed_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (scope["department"], item.period, item.period_kind, item.report_md, item.to_verify, item.suggestions,
              item.metrics_used, item.numbers_verified, item.unverified_numbers, item.run_id, user["account_id"]))
        row = db.fetchone()
        if item.draft_id is not None:
            changed = db.execute("""
                UPDATE insight_drafts SET status='saved' WHERE id=%s AND department=%s AND status='pending'
            """, (item.draft_id, scope["department"])).rowcount
            if not changed:
                raise HTTPException(404, "研判草稿不存在或不属于本院系")
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('insight_report.saved', %s, %s)",
                   (f"insight_report:{row[0]}", str(user["account_id"])))
        return {"id": row[0]}


@app.get("/api/staff/insights/reports")
def list_insight_reports(user=Depends(teacher)):
    """Saved (human-reviewed) insight reports for the teacher's own department."""
    with security.connect_as(user) as db:
        scope = campus_store.profile(db, user, insights=True)
        rows = db.execute("""
            SELECT id, period, period_kind, report_md, to_verify, suggestions, metrics_used, numbers_verified, run_id, reviewed_at
            FROM insight_reports WHERE department = %s ORDER BY reviewed_at DESC, id DESC LIMIT 50
        """, (scope["department"],)).fetchall()
        return [{"id": r[0], "period": r[1], "period_kind": r[2], "report_md": r[3], "to_verify": r[4], "suggestions": r[5],
                 "metrics_used": r[6], "numbers_verified": r[7], "run_id": r[8], "reviewed_at": r[9]} for r in rows]

@app.post("/api/questions")
def ask(item: Question, request: Request, user=Depends(signed_in)):
    if "application/x-ndjson" in request.headers.get("accept", ""):
        return campus_progress.stream(answer_question, item, request, user)
    return answer_question(item, request, user)


LIBRARY_WORDS = re.compile(r"如何|怎么|规定|政策|要求|流程|需要注意|安排|时间|地点|什么时候|在哪|申请|办理|材料|条件|截止|区别|影响")


# When only the router saw who is asked about, every field the caller may read is read; the ones without a
# record are not mentioned (campus_profiles.lookup, quiet).
STRUCTURED_DEFAULT = [key for key in campus_profiles.ALL_KINDS
                      if key not in campus_profiles.RESTRICTED and key not in ("contact", "roster")]


def combined_plan(user, question, rule, semantic):
    """规则计划与语义计划的并集。规则定下的对象、字段和类别一定保留，语义计划只增不减：它认出的对象和
    字段并进来，它认为还要读知识库或统计的也并进来。只有语义计划认出对象时，把该人所有可读字段查一遍。
    Returns ``{"plan", "library", "statistics"}``; ``plan`` is a personal plan, a list plan, or None."""
    target = semantic.get("target") or {}
    library = bool(semantic.get("library")) or bool(LIBRARY_WORDS.search(question))
    statistics = bool(semantic.get("statistics"))
    if rule is not None and rule.get("kind") == "list":
        # A list question: the award it names is the router's reading, carried into the list.
        return {"plan": dict(rule, **({"item": semantic["item"]} if semantic.get("item") else {})),
                "library": library, "statistics": statistics}
    # Who is asked about is the router's reading (the rule's regex only knows a name at the head of a
    # sentence); whether that person may be read is decided here by role, as always.
    if user["role"] == "student" and target.get("kind") in ("name", "login"):
        raise HTTPException(403, "只能查看本人档案")
    semantic_target = None
    if target.get("kind") == "login" and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", target.get("login") or ""):
        semantic_target = {"login": target["login"]}
    elif target.get("kind") == "name" and target.get("name"):
        semantic_target = {"name": target["name"], "weak": False}
    elif target.get("kind") == "self" and user["role"] == "student":
        semantic_target = {}
    plan = dict(rule) if rule is not None else None
    if plan is not None and semantic_target is not None:
        plan["target"] = semantic_target   # the router's reading, for a name anywhere in the sentence
        plan.pop("term_error", None)
    if plan is None and semantic_target is not None:
        # No field word matched, but the router saw who is asked about: every readable field is read and
        # only what has a record is told.
        plan = {"target": semantic_target, "fields": list(semantic.get("fields") or []),
                "term": semantic.get("term") or "", "quiet": True}
    if plan is not None:
        plan["fields"] = [key for key in plan["fields"] if key in campus_profiles.ALL_KINDS]
        for key in [*(semantic.get("fields") or []), *(["activities"] if semantic.get("activities") else [])]:
            if key not in plan["fields"]:
                plan["fields"].append(key)
        if not plan["fields"]:
            plan["fields"] = list(STRUCTURED_DEFAULT)
        if semantic.get("term") and not plan.get("term"):
            plan["term"] = semantic["term"]
        # The award the question names, as the router read it; the rule has no word list for this.
        if semantic.get("item"):
            plan["item"] = semantic["item"]
    return {"plan": plan, "library": library, "statistics": statistics}


def compose_answer(parts, checked, skipped):
    """The parts of one answer, each under its own heading, and a last line saying which sources were read
    and which were not, so that a missing one can be seen and said."""
    last = parts[-1][1]
    states = {part.get("status") for _, part in parts}
    status = "answered" if states <= {"answered"} else "partial" if states & {"answered", "partial"} else last.get("status")
    answer = (last.get("answer") or "").rstrip() if len(parts) == 1 else "\n\n".join(
        f"【{name}】\n{(part.get('answer') or '').rstrip()}" for name, part in parts)
    note = "已查：" + "、".join(checked) + "。" + ("未查：" + "、".join(skipped) + "。" if skipped else "")
    return {**last, "status": status, "answer": answer + "\n\n---\n" + note}


def answer_question(item, request, user):
    campus_progress.report("正在检查提问与访问权限")
    question = item.text.strip()
    if len(question) < 2:
        raise HTTPException(422, "请输入至少两个字符")
    if "【平台统计结果】" in question or "【本轮附件摘录】" in question:
        raise HTTPException(422, "问题使用了平台保留标记")
    if item.attachments and user["role"] != "student":
        raise HTTPException(403, "教师附件须使用对话上传接口")
    attached = bool(item.attachments or item.attachment_ids)
    # The question router reads the question first (the question text and the catalogue alone, never a
    # student's data): whether a growth portrait is being asked for is its reading, not a list of words.
    routed = {} if attached or item.analysis is not None else campus_profiles.semantic_plan(question)
    if user["role"] == "teacher" and routed.get("college_query"):
        result = campus_teacher_sql.answer(request, user, question, locked_session)
        if routed.get("library") and result["status"] != "clarify":
            policy = ask_via_dify(item, request, user, question)
            return compose_answer([("本院数据", result), ("政策与公开资料", policy)], ["本院数据库", "知识库"], [])
        return result
    # Who may be asked about is decided here, by rule, before any record is read; those refusals stand.
    rule = campus_profiles.query_plan(user, question, campus_store.today(), routed=routed or None)
    if routed:
        # The words the rule knows only corroborate the router (「成长档案怎么写」 names no student). Who may
        # be read is decided after, by role and by grant, as always; for a student that is the router's
        # reading of whom the question names.
        asked = routed.get("portrait") or routed.get("chart") or (
            rule is not None and rule.get("portrait")
            and (routed.get("target") or {}).get("kind") in ("self", "name", "login"))
        read = campus_portrait.routed(question, user["role"], routed) if asked else None
        if read:
            rule = dict(read, portrait=True)
    if rule and rule.get("portrait"):
        if item.analysis is not None:
            raise HTTPException(422, "成长画像仅使用已入档记录，请单独提问。")
        # An attachment joined to the question is not refused (2026-12-19): the portrait is drawn from the records alone.
        if user["role"] == "student" and routed and (routed.get("target") or {}).get("kind") in ("name", "login"):
            raise HTTPException(403, "只能查询本人记录")
        campus_progress.report("正在核实学生身份和可查阅的成长记录")
        snapshot = ask_profile(request, user, rule)
        if snapshot is None:
            raise HTTPException(403, "无法核实查询对象或查档权限")
        if snapshot.get("status") == "clarify":
            return snapshot
        proposal = campus_portrait.analyse(snapshot)
        campus_progress.report("正在核对分析依据和资料来源")
        with security.connect_as(user) as db:
            locked_session(db, request, user)
            if campus_profiles.lookup(db, campus_store.profile(db, user), rule) != snapshot:
                raise HTTPException(409, "档案或查阅权限已变化，请重新查询。")
        result = campus_portrait.render(snapshot, proposal)
        if (snapshot["evidence"] and "application/x-ndjson" in request.headers.get("accept", "")
                and not request.headers.get("X-SSAP-Portrait")):
            result["answer"] = ("**成长图表已生成。请刷新当前页面后重新提问，以加载新版图表。**\n\n"
                                + result["answer"])
        return result
    if rule and rule.get("full_profile") and not attached and item.analysis is None:
        # An explicit dossier request has one authoritative source. A name miss or a
        # clarification must never trigger a search of unrelated knowledge bases.
        answer = ask_profile(request, user, rule)
        if answer is None:
            raise HTTPException(403, "无法核实查询对象或查档权限")
        return answer
    # What the question needs is judged by the router from the question text; it only adds to the rule.
    semantic = routed
    combined = combined_plan(user, question, rule, semantic)
    plan = combined["plan"]
    chat = request.app.state.dify_chat
    dify_ready = bool(chat and chat.keys.get(user["role"]))
    if plan is not None or (semantic and dify_ready):
        # 按需多路: the records answer from PostgreSQL under the caller's grants, a list from the classes the
        # teacher may list, and the library when the question also asks about rules or arrangements, when a
        # figure is wanted, or when the records did not answer it completely. Each part keeps to its own
        # permissions; the answer says which sources were read.
        parts, checked, skipped = [], [], []
        if plan is not None and not attached:
            if plan.get("kind") == "list":
                with security.connect_as(user) as db:
                    locked_session(db, request, user)
                    parts.append(("学生档案（名单）", campus_profiles.list_records(db, campus_store.profile(db, user), plan)))
            else:
                answered = ask_profile(request, user, plan)
                if answered is None:
                    skipped.append("学生档案（授权范围内没有这名学生）")
                else:
                    parts.append(("学生档案", answered))
            if parts:
                checked.append("学生档案" + ("（含活动安排）" if "activities" in plan.get("fields", []) else ""))
        if item.analysis is not None:
            return ask_about_data(item, request, user, question)
        if not parts and not dify_ready:
            pass   # nothing from the records and no library to read: the paths below (figures by keyword, table metrics)
        else:
            # Complete: everything asked was answered, or nothing was on record for a question about records
            # alone (the library holds no personal facts, so reading it would only cost time). A question that
            # also asked about arrangements, or got only part of what it asked, goes on to the library.
            signals = combined["library"] or combined["statistics"] or "activities" in (plan or {}).get("fields", [])
            complete = bool(parts) and all(part.get("status") == "answered" or (part.get("status") == "no_evidence" and not signals)
                                           for _, part in parts)
            if attached or combined["library"] or combined["statistics"] or not complete:
                parts.append(("知识库", ask_via_dify(item, request, user, question)))
                checked.append("知识库")
            elif parts[0][1].get("status") == "no_evidence":
                skipped.append("知识库（档案里没有相关记录，知识库不含个人事实）")
            else:
                skipped.append("知识库（学生档案已完整回答）")
            return compose_answer(parts, checked, skipped)
    if item.analysis is not None:
        return ask_about_data(item, request, user, question)
    if item.attachment_ids:
        return ask_via_dify(item, request, user, question)
    if user["role"] == "teacher" and (semantic.get("stats") or semantic.get("unsupported")):
        return ask_about_statistics(item, request, user, question, semantic)
    if user["role"] == "teacher" and not semantic and "奖学金" in question and any(
            word in question for word in ("金额", "人数", "多少", "条数", "记录数", "跨期", "对比")):
        # No router deployed (CI, or the workflow is down): the figures are read from the words, as before.
        return ask_about_statistics(item, request, user, question, keyword_statistics(question))
    if user["role"] == "teacher" and not semantic and any(word in question for word in ("表格", "数据表", "名册", "报名表", "签到表")):
        months = sorted({f"{year}-{int(month):02d}" for year, month in
                         re.findall(r"(20[0-9]{2})(?:-|年)(1[0-2]|0?[1-9])(?=月|\D|$)", question)})
        metric = next((key for name, key in (
            ("到场率", "attendance_rate"), ("签到率", "attendance_rate"),
            ("到场人次", "attendance"), ("签到人次", "attendance"), ("报名人次", "registrations"),
            ("活动场次", "activities"), ("学生人数", "students"),
        ) if name in question), None)
        if metric is not None:
            if 1 <= len(months) <= 12:
                query = AnalysisRequest(metric=metric, months=months)
                return ask_about_data(item.model_copy(update={"analysis": query}), request, user, question)
            return {"mode": "unanswered", "status": "clarify", "sources": [],
                    "pending_fields": ["统计月份"], "answer": "请提供完整的统计月份，例如 2026-10 和 2026-11。"}
    if user["role"] == "teacher" and request.app.state.dify_chat and request.app.state.dify_chat.keys.get("teacher"):
        return ask_via_dify(item, request, user, question)
    return ask_via_dify(item, request, user, question)


def keyword_statistics(question):
    """The statistics parameters read from the words of the question, for a deployment without the
    question router. Only the奖学金 figures are recognised; everything else asks the caller to say."""
    stats = {"metric": "", "months": sorted({f"{year}-{int(month):02d}" for year, month in
                                              re.findall(r"(20[0-9]{2})(?:-|年)(1[0-2]|0?[1-9])(?=月|\D|$)", question)}),
             "status": next((state for state in campus_analysis.REVIEW_STATES if state in question),
                            "已通过" if any(word in question for word in ("审核通过", "通过审核", "审批通过")) else ""),
             "basis": "申请" if any(word in question for word in ("申请人数", "申请了", "提交", "待审核")) else ""}
    people = any(word in question for word in ("人数", "多少人", "几个人", "几人"))
    money = any(word in question for word in ("金额", "多少钱", "多少元", "总额"))
    if people and not money:
        stats["metric"] = "scholarship_students"
    elif money and not people:
        stats["metric"] = "scholarship_amount"
    elif any(word in question for word in ("记录", "几条", "条数", "记录数", "多少条")):
        stats["metric"] = "scholarship_records"
    return {"stats": stats, "unsupported": False}


def ask_about_statistics(item, request, user, question, semantic):
    """Figures with the parameters the question router read from the question, checked against the
    platform's own metric catalogue (campus_analysis.METRICS: students, activities, registrations,
    attendance, scholarships…; a new metric is a line there, not here). The platform decides what may be
    computed and for whom; the router only says what was asked."""
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        campus_store.profile(db, user, insights=True)

    def notice(status, answer, fields=()):
        return {"mode": "unanswered", "status": status, "answer": answer, "sources": [], "pending_fields": list(fields)}

    plan = campus_profiles.statistics_plan(semantic)
    if plan["unsupported"] or not plan["metric"]:
        offered = "、".join(label for label, _, _ in campus_analysis.METRICS.values())
        return notice("clarify", "平台可核验的统计有：" + offered + "。请说明要其中哪一项、哪个统计月份。", ("统计指标", "统计月份"))
    metric = plan["metric"]
    basis = (semantic.get("stats") or {}).get("basis") or ""
    if metric == "scholarship_students" and any(word in basis for word in ("申请", "提交", "报名")):
        return notice("no_evidence", "目前去重人数按审核通过且评定获奖的记录核验，没有申请或提交人数。", ("统计口径",))
    if metric in ("scholarship_amount", "scholarship_approved_amount") and any(
            word in question for word in ("实发", "实际发放", "到账", "已打款")):
        return notice("no_evidence", "奖学金评定表提供记录金额，核验实际发放需要财务发放记录。")
    months = plan["months"]
    if len(months) > 12:
        return notice("clarify", "一次最多核验 12 个完整的统计月份。", ("统计月份",))
    if not months and re.search(r"20[0-9]{2}|[0-9一二三四五六七八九十]+月|上月|本月|今年|去年|学期", question):
        # A period was asked for but could not be pinned down to months.
        return notice("clarify", "请明确统计月份，例如 2026-10。", ("统计月份",))
    # No period at all: the tables that carry no period label are checked, as before.
    scholarship = metric.startswith("scholarship_")
    category, status = plan["category"], plan["status"]
    if not scholarship:
        category, status = "", ""
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        if scholarship:
            names = campus_analysis.mentioned_awards(db, scope, question, months)
            if category and category not in names:
                category = ""   # not a category the caller's tables hold: the platform decides, not the model
            if not category and len(names) > 1:
                return notice("clarify", "请指定一个奖学金名称进行核验。", ("奖学金名称",))
            category = category or next(iter(names), "")
    analysis = AnalysisRequest(metric=metric, months=months, category=category, review_status=status, major=plan["major"])
    answer = ask_about_data(item.model_copy(update={"analysis": analysis}), request, user, question)
    if plan["unknown_months"]:
        answer["answer"] = "（有些月份没能识别：" + "、".join(plan["unknown_months"]) + "，已按能识别的月份核验）\n" + answer.get("answer", "")
    return answer


def ask_about_data(item, request, user, question):
    material_review.check_origin(request)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user, insights=True)
        continuation = (campus_history.dify_conversation(db, user, item.conversation_id, scope)
                        if item.conversation_id else "")
        settings = item.analysis
        campus_progress.report("正在计算授权范围内的表格数据")
        result = campus_tasks.calculate(db, scope, settings.metric, sorted(set(settings.months)) or [""],
                                           settings.category.strip(), settings.review_status, settings.major.strip())
        coverage, total = result["coverage"], len(result["periods"])
        text = f'{result["label"]}已计算 {coverage} 个期间，共选择 {total} 个期间。统计口径：{result["definition"]}。'
        if coverage < total:
            text += "缺少可用数据或分母的期间留空。"
        if not settings.months:
            text += " 仅核验未标注统计期间的奖学金表，无法用于跨期比较。"
        reasons = sorted({entry["reason"] for entry in result["periods"] if entry["reason"]})
        if reasons:
            text += " " + "。".join(reasons) + "。"
        if settings.metric in ("scholarship_amount", "scholarship_approved_amount"):
            text += " 金额为来源表中的记录金额，表格缺少实际发放凭证。"
        comparison = result["comparison"]
        if comparison is not None:
            details = {key: result[key] for key in ("metric", "label", "periods", "comparison")}
            client = request.app.state.dify_chat
            if client is not None and client.keys.get("teacher"):
                message = item.model_copy(update={"text": "【平台统计结果】" + json.dumps(
                    {"question": question, "result": details}, ensure_ascii=False)})
                try:
                    explanation = campus_dify_chat.chat(db, request, user, message)
                except campus_dify_chat.ChatError:
                    explanation = {}
                direction = "上升" if comparison > 0 else "下降" if comparison < 0 else "持平"
                if (explanation.get("status") == "answered" and explanation.get("metrics_used") == ["platform_analysis"]
                        and explanation.get("answer", "").strip() == direction):
                    text += f" 首期至末期的变化方向为{direction}，已用同一份计算结果核验。"
        locked_session(db, request, user)
        if campus_history.access_scope(campus_store.profile(db, user, insights=True)) != campus_history.access_scope(scope):
            raise HTTPException(409, "访问权限已变化，请重新提问")
        campus_analysis.result(db, scope, result["id"])
        catalog_ids = {source["catalog_id"] for source in result["sources"] if source.get("catalog_id")}
        catalog = campus_store.materials(db, scope, version_ids=sorted(catalog_ids)) if catalog_ids else []
        answer = {"mode": "statistics", "status": "answered" if coverage == total else (
            "partial" if coverage else "no_evidence"), "answer": text, "analysis": result,
                  "sources": [campus_store.source_metadata(row) for row in catalog]}
        if item.save_history or item.conversation_id:
            answer["conversation_id"] = campus_history.append(
                db, user, item.conversation_id, question, answer, set(), scope["department"],
                dify_conversation_id=continuation, scope=scope)
    return answer


app.mount("/assets", StaticFiles(directory="static/assets"), name="assets")

@app.get("/login")
def login_page(user=Depends(identity.current)):
    if user:
        return RedirectResponse(user["home"], status_code=303)
    return FileResponse("static/login/index.html")

@app.get("/{path:path}")
def page(path: str, user=Depends(identity.current)):
    if not user:
        return RedirectResponse("/login", status_code=303)
    home = user["home"]
    if path in ("password", "profile") or user["role"] == "admin" and path == "admin/":
        if user.get("must_change") and path != "password":
            return RedirectResponse("/password", status_code=303)
        return FileResponse("static/index.html")
    if user["role"] == "admin":
        return RedirectResponse(home, status_code=303)
    student_paths = {"", "ask"}
    if path == "staff/definitions" and user["role"] == "teacher":
        return RedirectResponse("/staff/reports?view=method#statistical-method", status_code=303)
    staff_paths = {"staff/", "staff/topic", "staff/ask", "staff/materials", "staff/reports"}
    allowed = student_paths if user["role"] == "student" else staff_paths
    if path not in allowed:
        return RedirectResponse(home, status_code=303)
    return FileResponse("static" + home + "index.html")




# ---- Dev tooling: rendered Dify graphs for the Studio deployment script ----
# Read-only. The Studio tab (same origin via the local nginx) fetches these and
# posts them to the Console API, which only accepts the browser JWT. Guarded by
# DEMO_ACCOUNTS_ENABLED so the endpoint is absent outside CI / local QA.
@app.get("/api/dev/dify-graphs/{which}")
def dev_dify_graph(which: str):
    if os.getenv("DEMO_ACCOUNTS_ENABLED", "true") != "true":
        raise HTTPException(404)
    from dify.apps import build_graphs as bg
    graphs = {"student": bg.student_graph, "staff": bg.staff_graph, "student-retrieval": bg.student_retrieval_graph,
              "staff-retrieval": bg.staff_retrieval_graph, "staff-insights": bg.staff_insights_graph,
              "topic-analysis": bg.topic_analysis_graph, "insights": bg.insights_report_graph, "ingest": bg.ingest_review_graph}
    if which not in graphs:
        raise HTTPException(404)
    # Agent bindings come from the deployment record, never from a baked-in workspace id.
    graph = graphs[which]()
    return {"graph": graph, "features": bg.FEATURES, "env_vars": bg.STAFF_ENV_VARS}
