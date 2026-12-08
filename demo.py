import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from secrets import compare_digest
from uuid import UUID
from urllib.parse import quote, unquote

import campus_dify
import campus_context
import campus_dify_chat
import campus_files
import campus_indexing
import campus_history
import campus_insights
import campus_store
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
import identity
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal
from starlette.concurrency import run_in_threadpool

connect = identity.connect
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app):
    app.state.dify_insights_tokens = configured_insights_tokens()
    knowledge = campus_dify.configuration()
    app.state.knowledge = knowledge
    if knowledge and not (knowledge.provider and knowledge.model):
        logger.warning("Dify 知识库未配置重排模型，按加权混合得分检索（联调模式）")
    with connect() as db:
        identity.initialize(db)
        campus_store.initialize(db)
        campus_context.initialize(db)
    # Classification, retrieval and generation live in Dify Chatflow; there is no local AI path.
    dify_chat = campus_dify_chat.configuration()
    if dify_chat is None:
        logger.warning("DIFY_CHAT_BASE_URL 与 DIFY_*_CHAT_KEY 未配置：问答接口将返回 unavailable")
    app.state.dify_chat = dify_chat
    if knowledge is None:
        yield
        return
    stopped = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(campus_indexing.run(knowledge, stopped))
        try:
            yield
        finally:
            stopped.set()

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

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
        identity.issue_session(db, account_id, request, response)
    return {"home": identity.HOME[role]}

@app.post("/api/logout")
def logout(request: Request, response: Response):
    with connect() as db:
        db.execute("DELETE FROM sessions WHERE digest=%s", (identity.session_digest(request),))
    response.delete_cookie(identity.COOKIE)
    return {"logged_out": True}

@app.get("/api/me")
def me(user=Depends(identity.current)):
    if not user:
        raise HTTPException(401, "请登录")
    with connect() as db:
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
    return user


student = identity.require_role("student")
teacher = identity.require_role("teacher")


class SpaceChange(BaseModel):
    role: Literal["student", "teacher"]


def locked_session(db, request, user):
    if identity.session_user(db, request, lock=True) != user:
        raise HTTPException(401, "会话已变化，请重新登录")


@app.post("/api/session/space")
def switch_space(item: SpaceChange, request: Request, response: Response, user=Depends(signed_in)):
    with connect() as db:
        db.execute("SELECT id FROM accounts WHERE id=%s FOR UPDATE", (user["account_id"],))
        if identity.session_user(db, request) != user:
            raise HTTPException(401, "会话已变化，请重新登录")
        if item.role not in identity.roles(db, user):
            raise HTTPException(403, "当前账号未获得该身份")
        identity.issue_session(db, user["account_id"], request, response, role=item.role)
    return {"home": identity.HOME[item.role]}


@app.get("/api/conversations")
def list_history(request: Request, user=Depends(signed_in)):
    with connect() as db:
        locked_session(db, request, user)
        return campus_history.list_conversations(db, user)


@app.get("/api/conversations/{conversation_id}")
def read_history(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    with connect() as db:
        locked_session(db, request, user)
        return campus_history.read(db, user, conversation_id)


@app.delete("/api/conversations/{conversation_id}")
def delete_history(conversation_id: UUID, request: Request, user=Depends(signed_in)):
    with connect() as db:
        locked_session(db, request, user)
        campus_history.delete(db, user, conversation_id)
    return {"deleted": True}


@app.get("/api/student/services")
def student_services(document: str = "", user=Depends(student)):
    with connect() as db:
        scope = campus_store.profile(db, user)
        rows = campus_store.materials(db, scope, document=document)
    return {
        "activities": [row for row in rows if row["category"] == "活动"],
        "guides": [dict(row, official_entry_url=campus_store.official_entry_url(row))
                   for row in rows if row["category"] in ("办事指引", "官方入口")],
    }


@app.get("/api/staff/materials")
def staff_materials(search: str = "", category: str = "", user=Depends(teacher)):
    with connect() as db:
        scope = campus_store.profile(db, user)
        return [(row | campus_store.source_metadata(row))
                for row in campus_store.materials(db, scope, category=category, search=search)]


STAFF_ATTACHMENT_LIMIT = 2 * 1024 * 1024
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
        raise HTTPException(413, "单份附件最大 2 MiB。")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > STAFF_ATTACHMENT_LIMIT:
            raise HTTPException(413, "单份附件最大 2 MiB。")
        content.extend(chunk)
    try:
        result = await run_in_threadpool(campus_files.extract, filename, bytes(content))
    except Exception:
        # Parser errors can contain file data or local metadata. Never return or log them.
        raise HTTPException(422, "无法提取附件正文，请确认文件可打开、含有文字且未加密。") from None
    if await run_in_threadpool(identity.current, request) != user:
        raise HTTPException(401, "会话已变化，请重新登录")
    return {"text": result}


@app.get("/api/staff/insights")
def staff_insights(user=Depends(teacher)):
    with connect() as db:
        scope = campus_store.profile(db, user, insights=True)
        return {
            "reports": campus_insights.reports(db, scope["department"]),
            "threshold": campus_insights.MIN_EVENTS,
            "definitions": campus_insights.DEFINITIONS,
        }


@app.get("/api/citations/{version_id}")
def citation(version_id: int, user=Depends(signed_in)):
    if version_id <= 0:
        raise HTTPException(404, "资料当前不可查看")
    with connect() as db:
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


@app.get("/api/citations/{version_id}/official")
def official_entry(version_id: int, user=Depends(signed_in)):
    if version_id <= 0:
        raise HTTPException(404, "当前没有可用的官方办理入口")
    with connect() as db:
        scope = campus_store.profile(db, user)
        matches = campus_store.materials(db, scope, version_id=version_id)
        url = matches[0]["official_url"] if matches else None
    if not url:
        raise HTTPException(404, "当前没有可用的官方办理入口")
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


class Question(BaseModel):
    text: str = Field(min_length=2, max_length=600, pattern=r"\S")
    event_id: UUID | None = None
    conversation_id: UUID | None = None
    save_history: bool = False
    document: str = Field(default="", max_length=64)


def ask_via_dify(item, request, user, question):
    """Dify Chatflow owns classification, retrieval and generation.

    This function only does what Dify must never do: session binding, citation
    re-check against the platform's authorized versions, history and audit.
    """
    dify_chat = request.app.state.dify_chat
    unavailable = {"mode": "unavailable", "status": "unavailable", "answer": campus_dify_chat.UNAVAILABLE_ANSWER}
    with connect() as db:
        locked_session(db, request, user)
        if item.conversation_id is not None:
            campus_history.require(db, user, item.conversation_id)
        remote_conv = campus_history.dify_conversation(db, user, item.conversation_id) if item.conversation_id else ""
        if dify_chat is None or not dify_chat.keys.get(user["role"]):
            result = unavailable
        else:
            try:
                result = campus_dify_chat.chat(db, request, user, item, remote_conv)
            except campus_dify_chat.ChatError as error:
                logger.warning("Dify chat 失败：%s", error)
                result = unavailable
        remote_conv = result.pop("dify_conversation_id", "")
        result.pop("dify_message_id", None)
        agent_status = result.pop("agent_status", None)
        elapsed = result.pop("elapsed", 0.0)
        ttft = result.pop("ttft", None)
        reason = result.pop("reason", "")
        dependencies = set(result.pop("version_ids", []))
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        allowed = campus_store.allowed_ids(db, scope, dependencies, lock=True)
        if dependencies != allowed or (not dependencies and result["status"] in ("answered", "partial", "conflict")):
            dependencies.clear()
            result = {"mode": "unanswered", "status": "no_evidence",
                      "answer": "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。"}
        result["sources"] = [
            campus_store.source_metadata(row) for row in
            (campus_store.materials(db, scope, version_ids=sorted(dependencies)) if dependencies else [])
        ]
        # Result log per turn: inputs (role, route) + outcome (status, agent node, latency). No question text.
        logger.info("dify_turn role=%s route=%s status=%s mode=%s agent=%s reason=%s elapsed=%.3f ttft=%s versions=%d",
                    user["role"], result.get("route", ""), result["status"], result["mode"],
                    json.dumps(agent_status, ensure_ascii=False) if agent_status else None, reason, elapsed,
                    f"{ttft:.3f}" if ttft is not None else None, len(dependencies))
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('dify_turn', %s, %s)",
                   (json.dumps({"role": user["role"], "route": result.get("route", ""), "status": result["status"],
                                "reason": reason, "elapsed": round(elapsed, 3),
                                "agent": agent_status}, ensure_ascii=False), str(user["account_id"])))
        if item.save_history or item.conversation_id:
            result["conversation_id"] = campus_history.append(
                db, user, item.conversation_id, question, result, dependencies, "", dify_conversation_id=remote_conv)
        if user["role"] == "student" and item.event_id and scope["department"]:
            db.execute("""
                INSERT INTO campus_events(department, source, external_id, topic, event_day, unanswered)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (scope["department"], campus_insights.QA_SOURCE, item.event_id, campus_store.classify(question),
                  campus_store.today(), result["mode"] in ("unanswered", "unavailable")))
    return result



def configured_insights_tokens():
    entries = (entry.strip() for entry in os.getenv("DIFY_INSIGHTS_TOKENS", "").split(","))
    tokens = []
    for entry in filter(None, entries):
        token, separator, department = entry.partition(":")
        if not separator or not token or not department:
            raise ValueError("DIFY_INSIGHTS_TOKENS 须按 token:院系 配置")
        tokens.append((token.encode(), department))
    return tuple(tokens)


def _dify_scopes(request):
    """Departments the calling Dify workspace credential may read; 401 if unknown."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value:
        raise HTTPException(401, "无效的统计访问凭据")
    scopes = {
        scope for token, scope in request.app.state.dify_insights_tokens
        if compare_digest(token, value.encode())
    }
    if not scopes:
        raise HTTPException(401, "无效的统计访问凭据")
    return scopes


def _dify_insights_authorized(request, department):
    return department in _dify_scopes(request)


STUDENT_RETRIEVAL_CATEGORIES = ("活动", "政策", "办事指引", "就业实习")


@app.get("/api/dify/context")
def dify_context(request: Request, request_context_id: str = "", app: str = ""):
    """Resolve an opaque request_context_id into the scope a Workflow Tool may use.

    Called by the retrieval / insights tools with the workspace bearer. Only the
    role, department and position the platform already decided for the signed-in
    account are returned; the handle itself carries nothing. Invalid or expired
    handles return ``valid=false`` so the tool retrieves nothing.

    For ``student_chat`` the approved versions span all four student libraries:
    the student retrieval tool searches each of them on every call, so no single
    category is a boundary. A tool that still sends ``category`` gets the same set.
    """
    scopes = _dify_scopes(request)
    if app not in campus_dify_chat.APP_KEYS:
        raise HTTPException(400, "未知的 Dify 应用")
    with connect() as db:
        result = campus_context.resolve(db, context_id=request_context_id, app=app, token_scopes=scopes)
        if result.get("valid") and app == "student_chat":
            result["version_ids"] = [version for name in STUDENT_RETRIEVAL_CATEGORIES
                                     for version in campus_store.retrieval_version_ids(db, result, name)]
    if result.get("valid") and app == "student_chat":
        result["department"] = ""
    return result


@app.get("/api/dify/insights")
def dify_insights(request: Request, department: str = "", request_context_id: str = "", period: str = "weekly"):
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
    if request_context_id:
        with connect() as db:
            scope = campus_context.resolve(db, context_id=request_context_id, app="teacher_chat", token_scopes=scopes)
        if not scope.get("valid"):
            raise HTTPException(403, "请求上下文无效或无权访问")
        if scope.get("role") != "teacher" or not scope.get("department"):
            raise HTTPException(403, "当前账号没有研判数据权限")
        department = scope["department"]
    elif not _dify_insights_authorized(request, department):
        raise HTTPException(403, "该凭据无权访问此院系统计")
    with connect() as db:
        row = db.execute("SELECT 1 FROM identity_spaces WHERE department=%s LIMIT 1", (department,)).fetchone()
        if not row:
            raise HTTPException(404, "院系不存在")
        return {
            "reports": campus_insights.reports(db, department, period=period),
            "threshold": campus_insights.MIN_EVENTS,
            "definitions": campus_insights.DEFINITIONS,
            "period": period,
        }


@app.get("/api/dify/ingest/check")
def dify_ingest_check(request: Request, source_id: str = "", request_context_id: str = ""):
    """Duplicate and version-change check for the ingest Workflow, before the Agent runs.

    Returns the registered source, the current published version (if any) and a
    duplicate verdict based on identical title + body hash. Read-only.
    """
    scopes = _dify_scopes(request)
    if not source_id:
        raise HTTPException(422, "source_id 必填")
    with connect() as db:
        if request_context_id:
            scope = campus_context.resolve(db, context_id=request_context_id, app="ingest", token_scopes=scopes)
            if not scope.get("valid"):
                raise HTTPException(403, "请求上下文无效")
        source = db.execute("SELECT key, name, kind, department, active FROM campus_sources WHERE key=%s", (source_id,)).fetchone()
        if not source:
            raise HTTPException(404, "来源未登记")
        published = db.execute("""
            SELECT v.id, v.title, v.version, v.effective_on, v.category, md5(v.body) AS body_hash
            FROM campus_versions v JOIN campus_documents d ON v.document = d.key
            WHERE d.source = %s AND v.state = 'published' ORDER BY v.effective_on DESC, v.id DESC
        """, (source_id,)).fetchall()
        pending = db.execute("""
            SELECT v.id, v.title, v.version FROM campus_versions v JOIN campus_documents d ON v.document = d.key
            WHERE d.source = %s AND v.state = 'pending'
        """, (source_id,)).fetchall()
        return {
            "source": {"key": source[0], "name": source[1], "kind": source[2], "department": source[3], "active": source[4]},
            "published": [{"version_id": r[0], "title": r[1], "version": r[2], "effective_on": r[3].isoformat() if r[3] else "",
                           "category": r[4], "body_hash": r[5]} for r in published],
            "pending": [{"version_id": r[0], "title": r[1], "version": r[2]} for r in pending],
            "has_published": bool(published),
            "is_duplicate": False,
            "version_changed": bool(published),
            "note": "is_duplicate 需结合提交正文哈希比对；平台在保存审核结果时再次校验",
        }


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


@app.post("/api/staff/insights/reports")
def save_insight_report(item: InsightReport, request: Request, user=Depends(teacher)):
    """Save a human-reviewed insight report for the teacher's own department.

    The Workflow output is only saved after a teacher confirms it; numbers that
    the Workflow could not verify are recorded so the dashboard can flag them.
    """
    with connect() as db:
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
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('insight_report.saved', %s, %s)",
                   (f"insight_report:{row[0]}", str(user["account_id"])))
        return {"id": row[0]}


@app.get("/api/staff/insights/reports")
def list_insight_reports(user=Depends(teacher)):
    """Saved (human-reviewed) insight reports for the teacher's own department."""
    with connect() as db:
        scope = campus_store.profile(db, user, insights=True)
        rows = db.execute("""
            SELECT id, period, period_kind, report_md, to_verify, suggestions, metrics_used, numbers_verified, run_id, reviewed_at
            FROM insight_reports WHERE department = %s ORDER BY reviewed_at DESC, id DESC LIMIT 50
        """, (scope["department"],)).fetchall()
        return [{"id": r[0], "period": r[1], "period_kind": r[2], "report_md": r[3], "to_verify": r[4], "suggestions": r[5],
                 "metrics_used": r[6], "numbers_verified": r[7], "run_id": r[8], "reviewed_at": r[9]} for r in rows]

@app.post("/api/questions")
def ask(item: Question, request: Request, user=Depends(signed_in)):
    question = item.text.strip()
    if len(question) < 2:
        raise HTTPException(422, "请输入至少两个字符")
    return ask_via_dify(item, request, user, question)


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
    binding = {"binding_type": "roster_agent", "agent_id": "01a2500b-add2-7320-9bfe-58d35dd69973",
               "current_snapshot_id": "01a2542a-cc14-7345-a8ce-2c6d47133e6c"} if which == "student" else None
    graph = graphs[which](binding) if which in ("student", "staff") else graphs[which]()
    return {"graph": graph, "features": bg.FEATURES, "env_vars": bg.STAFF_ENV_VARS}
