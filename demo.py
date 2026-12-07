import asyncio
import logging
import os
from contextlib import asynccontextmanager
from uuid import UUID
from urllib.parse import quote

import campus_dify
import campus_dify_chat
import campus_indexing
import campus_history
import campus_insights
import campus_store
import campus_student_answer
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
import identity
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

connect = identity.connect
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app):
    knowledge = campus_dify.configuration()
    app.state.knowledge = knowledge
    if knowledge and not (knowledge.provider and knowledge.model):
        logger.warning("Dify 知识库未配置重排模型，按加权混合得分检索（联调模式）")
    with connect() as db:
        identity.initialize(db)
        campus_store.initialize(db)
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


def provider_alias(request, user, app):
    with connect() as db:
        locked_session(db, request, user)
        return campus_history.provider_user(db, user, app)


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
    if dify_chat is None or not dify_chat.keys.get(user["role"]):
        logger.warning("Dify Chatflow 未配置，返回 unavailable（role=%s）", user["role"])
        return {"mode": "unavailable", "status": "unavailable",
                "answer": "问答服务暂不可用，请使用官方办事入口。", "sources": []}
    with connect() as db:
        locked_session(db, request, user)
        scope = campus_store.profile(db, user)
        if item.conversation_id is not None:
            campus_history.require(db, user, item.conversation_id)
        remote_conv = campus_history.dify_conversation(db, user, item.conversation_id) if item.conversation_id else ""
        try:
            result = campus_dify_chat.chat(db, request, user, item, remote_conv)
        except campus_dify_chat.ChatError as error:
            logger.warning("Dify chat 失败：%s", error)
            result = {"mode": "unavailable", "status": "unavailable",
                      "answer": "问答服务暂不可用，请使用官方办事入口。", "raw_citations": []}
        # Re-check every cited version against what this account may read right now.
        # version_id is campus_versions.id; non-numeric markers have no platform record.
        cited = {campus_dify_chat._platform_version_id(c["version_id"])
                 for c in result.get("raw_citations", []) if c.get("version_id")}
        cited.discard(None)
        allowed = {str(v) for v in campus_store.allowed_ids(db, scope, [int(v) for v in cited])} if cited else set()
        result["sources"] = campus_dify_chat.verified_sources(db, user, result.pop("raw_citations", []), allowed)
        if result["status"] in ("answered", "partial", "conflict") and not result["sources"]:
            # Dify claimed an answer but nothing it cited is authorized here: do not show it.
            result = {"mode": "unanswered", "status": "no_evidence",
                      "answer": "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。", "sources": []}
        dependencies = {int(s["version_id"]) for s in result["sources"]}
        locked_session(db, request, user)
        if dependencies and not dependencies <= campus_store.allowed_ids(db, scope, dependencies, lock=True):
            dependencies.clear()
            result = {"mode": "unanswered", "status": "no_evidence", "answer": "资料已更新，请重新查询。", "sources": []}
        remote_conv = result.pop("dify_conversation_id", "")
        result.pop("dify_message_id", None)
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


DIFY_INSIGHTS_TOKENS = frozenset(t.strip() for t in os.getenv("DIFY_INSIGHTS_TOKENS", "").split(",") if t.strip())


def _dify_insights_authorized(request, department):
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token or token not in DIFY_INSIGHTS_TOKENS:
        raise HTTPException(401, "无效的统计访问凭据")
    # Token scope is a single department: the Dify env var SSAP_DEPARTMENT must match.
    scope = {t.split(":", 1)[1] for t in DIFY_INSIGHTS_TOKENS if t.startswith(token + ":")}
    return not scope or department in scope


@app.get("/api/dify/insights")
def dify_insights(department: str = "", request: Request = None):
    """Read-only anonymous aggregates for Dify workflows (teacher chatflow, scheduled report).

    Bearer tokens are configured as ``DIFY_INSIGHTS_TOKENS="token:department,..."``.
    No account, student identity or conversation is ever returned.
    """
    if not _dify_insights_authorized(request, department):
        raise HTTPException(403, "该凭据无权访问此院系统计")
    with connect() as db:
        row = db.execute("SELECT 1 FROM identity_spaces WHERE department=%s LIMIT 1", (department,)).fetchone()
        if not row:
            raise HTTPException(404, "院系不存在")
        return {
            "reports": campus_insights.reports(db, department),
            "threshold": campus_insights.MIN_EVENTS,
            "definitions": campus_insights.DEFINITIONS,
        }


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
    staff_paths = {"staff/", "staff/topic", "staff/ask", "staff/materials", "staff/reports", "staff/definitions"}
    allowed = student_paths if user["role"] == "student" else staff_paths
    if path not in allowed:
        return RedirectResponse(home, status_code=303)
    return FileResponse("static" + home + "index.html")
