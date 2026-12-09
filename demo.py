import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from secrets import compare_digest
from uuid import UUID
from urllib.parse import quote, unquote

import campus_dify
import campus_audit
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
        campus_audit.initialize(db)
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
        context_hash = result.pop("context_hash", "")
        run = result.pop("run", None) or {}
        elapsed = result.pop("elapsed", 0.0)
        ttft = result.pop("ttft", None)
        reason = result.pop("reason", "")
        dependencies = set(result.pop("version_ids", []))
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        # Three separate checks: (1) the cited version must still be visible to this
        # account under the platform's authorization rule, (2) it must have come back
        # from a retrieval tool *this* turn and been authorized by the platform, and
        # (3) a positive status needs at least one such citation. A version that merely
        # exists in the database is not a valid citation for this turn.
        audit = campus_audit.summarize(db, context_hash) if context_hash else {}
        authorized = set(audit.get("authorized_version_ids") or [])
        allowed = campus_store.allowed_ids(db, scope, dependencies, lock=True)
        dependencies &= allowed & authorized
        # A statistics answer is evidenced by the metrics it cites, a material answer by a
        # version this turn's tools returned and the platform authorized. Neither may stand in
        # for the other, and with no completed tool at all nothing can be cited.
        metrics = [m for m in (result.get("metrics_used") or []) if isinstance(m, str)]
        statistical = bool(metrics) and user["role"] == "teacher"
        if audit.get("succeeded", 0) == 0 or (
                not dependencies and not statistical
                and result["status"] in ("answered", "partial", "conflict")):
            dependencies.clear()
            result = {"mode": "unanswered", "status": "no_evidence",
                      "answer": "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。"}
        elif dependencies:
            campus_audit.mark_used(db, context_hash=context_hash, version_ids=dependencies)
        if statistical and audit.get("succeeded"):
            db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('tool_result_used', %s, %s)",
                       (json.dumps({"context": context_hash, "metrics": metrics[:20]}, ensure_ascii=False),
                        "dify-audit"))
        result["sources"] = [
            campus_store.source_metadata(row) for row in
            (campus_store.materials(db, scope, version_ids=sorted(dependencies)) if dependencies else [])
        ]
        # Result log per turn: inputs (role, route) + outcome (status, agent node, latency). No question text.
        logger.info("dify_turn role=%s route=%s status=%s mode=%s agent=%s reason=%s elapsed=%.3f ttft=%s versions=%d tools=%s",
                    user["role"], result.get("route", ""), result["status"], result["mode"],
                    json.dumps(agent_status, ensure_ascii=False) if agent_status else None, reason, elapsed,
                    f"{ttft:.3f}" if ttft is not None else None, len(dependencies),
                    f"{audit.get('started', 0)}/{audit.get('succeeded', 0)}")
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('dify_turn', %s, %s)",
                   (json.dumps({"role": user["role"], "route": result.get("route", ""), "status": result["status"],
                                "reason": reason, "elapsed": round(elapsed, 3), "tools": audit.get("started"),
                                "tools_completed": audit.get("succeeded"),
                                "workflow_run_id": run.get("workflow_run_id"), "workflow_status": run.get("status"),
                                "nodes": {key: {"status": value.get("status"), "elapsed_time": value.get("elapsed_time")}
                                          for key, value in (run.get("nodes") or {}).items()},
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
                "SELECT DISTINCT department FROM identity_spaces WHERE department <> '' "
                "UNION SELECT DISTINCT department FROM campus_access WHERE department <> ''").fetchall()}
        scopes = known
    return scopes


def _dify_insights_authorized(request, department):
    return department in _dify_scopes(request)


STUDENT_RETRIEVAL_CATEGORIES = ("活动", "政策", "办事指引", "就业实习")
# Maximum candidate versions one tool call may submit for authorization.
MAX_CANDIDATES = 20
# Maximum characters of body text returned per authorized candidate.
MAX_EXCERPT = 1500


class AuthorizeRequest(BaseModel):
    request_context_id: str = Field(min_length=16, max_length=64)
    tool_name: str = Field(min_length=1, max_length=120)
    candidate_version_ids: list[str] = Field(default_factory=list, max_length=MAX_CANDIDATES)
    sys: dict = Field(default_factory=dict)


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
    started → succeeded, and returns only the authorized bodies.

    A version that exists in the database but was not returned by this tool call
    never reaches this endpoint, so it cannot become a citation for this turn.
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
        campus_audit.record_start(db, context_hash=context_hash, account_id=scope["account_id"],
                                  app=app, tool_name=item.tool_name, sys=item.sys)
        candidates = _candidate_ids(item.candidate_version_ids)
        rows = campus_store.authorized_candidates(db, scope, candidates)
        campus_audit.record_completion(db, context_hash=context_hash, tool_name=item.tool_name,
                                       result_count=len(rows), version_ids=[row["id"] for row in rows], sys=item.sys)
        return {"authorized": [{
            "version_id": row["id"], "title": row["title"], "category": row["category"],
            "department": row["department"] if "department" in row else scope["department"],
            "keywords": row["keywords"], "search_summary": row["search_summary"],
            "publisher": row["publisher"], "audience": row["audience"], "version": row["version"],
            "effective_on": row["effective_on"], "expires_on": row["expires_on"],
            "body": row["body"][:MAX_EXCERPT],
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
        if scope.get("role") != "teacher" or not scope.get("department"):
            raise HTTPException(403, "当前账号没有研判数据权限")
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
            SELECT 1 FROM identity_spaces WHERE department=%s
            UNION ALL SELECT 1 FROM campus_access WHERE department=%s LIMIT 1
        """, (department, department)).fetchone()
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


class IngestReviewRecord(BaseModel):
    """Review outcome the ingest Workflow posts back after Human Input.

    The decision is final only because a reviewer pressed a button in Dify; the
    platform still re-validates the recorded fields, writes the audit row and
    only an ``approved`` decision stages a version for publication.
    """
    source_id: str = Field(min_length=1, max_length=64)
    dify_run_id: str = Field(default="", max_length=64)
    decision: str = Field(pattern=r"^(approved|needs_edit|rejected)$")
    reviewer_note: str = Field(default="", max_length=2000)
    problems: list[str] = Field(default_factory=list, max_length=40)
    quality_flags: list[str] = Field(default_factory=list, max_length=40)
    source_verification: str = Field(default="", max_length=400)
    extraction_notes: str = Field(default="", max_length=1000)
    category: str = Field(default="", max_length=32)
    title: str = Field(default="", max_length=180)
    summary: str = Field(default="", max_length=400)
    search_summary: str = Field(default="", max_length=400)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    entities: list[dict] = Field(default_factory=list, max_length=40)
    extraction_confidence: str = Field(default="", pattern=r"^(high|medium|low)?$")
    department: str = Field(default="", max_length=120)
    audience: str = Field(default="", max_length=32)
    effective_on: str = Field(default="", max_length=10)
    expires_on: str = Field(default="", max_length=10)
    is_synthetic: bool = False
    is_duplicate: bool = False
    has_version_change: bool = False
    document_text: str = Field(default="", max_length=50000)


@app.post("/api/dify/ingest/review")
def dify_ingest_review(item: IngestReviewRecord, request: Request, user=Depends(teacher)):
    """Save the human review decision of an ingest run and stage approved material.

    Called by the teacher account through the platform (session cookie), never by
    Dify itself: the Dify Human Input node records the reviewer's Dify identity,
    and the platform identity system re-checks that a teacher is signed in here.
    An ``approved`` decision stages the version with the Agent-proposed
    ``search_summary`` / keywords; rejected material never reaches the knowledge
    base. Publication itself still goes through ``campus_operations.publish`` so
    indexing and version retirement stay consistent.
    """
    with connect() as db:
        locked_session(db, request, user)
        campus_store.profile(db, user, insights=False)
        source = db.execute("SELECT active, department FROM campus_sources WHERE key=%s", (item.source_id,)).fetchone()
        if not source or not source[0]:
            raise HTTPException(404, "来源未登记或已停用")
        if item.decision == "approved" and (item.is_duplicate or not item.title or not item.category):
            raise HTTPException(422, "资料重复或缺少标题、类别，不能批准入库")
        db.execute("""
            INSERT INTO ingest_reviews(source_id, dify_run_id, decision, reviewer_note, problems, quality_flags,
                source_verification, extraction_notes, category, title, summary, keywords, department, audience,
                effective_on, expires_on, is_synthetic, is_duplicate, has_version_change, reviewed_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (item.source_id, item.dify_run_id, item.decision, item.reviewer_note, item.problems, item.quality_flags,
              item.source_verification, item.extraction_notes, item.category, item.title, item.summary, item.keywords,
              item.department, item.audience, item.effective_on, item.expires_on, item.is_synthetic, item.is_duplicate,
              item.has_version_change, user["account_id"]))
        review_id = db.fetchone()[0]
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('ingest_review', %s, %s)",
                   (json.dumps({"source_id": item.source_id, "decision": item.decision, "review": review_id,
                                "run_id": item.dify_run_id}, ensure_ascii=False), str(user["account_id"])))
        if item.decision != "approved" or not item.document_text.strip():
            return {"review_id": review_id, "staged": False, "decision": item.decision}
        import campus_operations
        category = item.category if item.category in ("政策", "办事指引", "活动", "就业实习", "工作资料", "官方入口") else ""
        if not category:
            raise HTTPException(422, "类别不在平台枚举内")
        material = campus_operations.Material(
            document="ingest-" + review_id.__str__(), source=item.source_id,
            version=time.strftime("v%Y%m%d%H%M%S"), title=item.title[:180], category=category,
            keywords=item.keywords or [item.title[:40]], publisher=item.department or source[1] or "平台登记",
            audience=item.audience or "在校师生", department=item.department or source[1] or "",
            audience_roles=["teacher"] if category == "工作资料" else ["student", "teacher"],
            body=item.document_text, effective_on=item.effective_on or campus_store.today().isoformat(),
            expires_on=item.expires_on or None, search_summary=item.search_summary, aliases=item.aliases,
            entities=item.entities, extraction_confidence=item.extraction_confidence,
        )
        campus_operations.stage(db, material)
        return {"review_id": review_id, "staged": True, "document": material.document, "version": material.version,
                "decision": item.decision}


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
            SELECT DISTINCT department FROM identity_spaces WHERE department <> ''
            UNION SELECT DISTINCT department FROM campus_access WHERE department <> ''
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
            SELECT 1 FROM identity_spaces WHERE department=%s
            UNION ALL SELECT 1 FROM campus_access WHERE department=%s LIMIT 1
        """, (item.department, item.department)).fetchone()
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
    with connect() as db:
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
    # Agent bindings come from the deployment record, never from a baked-in workspace id.
    graph = graphs[which]()
    return {"graph": graph, "features": bg.FEATURES, "env_vars": bg.STAFF_ENV_VARS}
