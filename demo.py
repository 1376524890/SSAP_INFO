import asyncio
import logging
import os
from contextlib import asynccontextmanager
from uuid import UUID
from urllib.parse import quote

import campus_ai
import campus_dify
import campus_dify_chat
import campus_indexing
import campus_history
import campus_insights
import campus_router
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
    campus_ai.validate_configuration()
    knowledge = campus_dify.configuration()
    app.state.knowledge = knowledge
    if knowledge and not (knowledge.provider and knowledge.model):
        logger.warning("Dify 知识库未配置重排模型，按加权混合得分检索（联调模式）")
    with connect() as db:
        identity.initialize(db)
        campus_store.initialize(db)
    router = campus_router.configuration()
    app.state.student_router = router
    dify_chat = campus_dify_chat.configuration()
    app.state.dify_chat = dify_chat
    try:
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
    finally:
        if router:
            router.close()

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


def statistics_response(report, topic):
    topics = report["topics"]
    if topic != "其他议题":
        topics = [item for item in topics if item["topic"] == topic]
    if not topics:
        return {"mode": "unanswered", "answer": "当前统计窗口内没有达到展示门槛的匹配议题。", "sources": []}
    details = [
        f"{item['topic']}：{item['count']} 个事件。{item['work']}" for item in topics
    ]
    return {"mode": "statistics", "answer": "\n".join(details), "sources": [{
        "title": "本院议题统计", "publisher": "智汇学工", "audience": "按本院研判授权",
        "version": f"{report['start']} 至 {report['end']}", "original_url": "/staff/definitions",
    }]}


def evidence_is_current(db, request, user, document, evidence):
    current = identity.current(request)
    if not current or current != user:
        raise HTTPException(401, "会话已变化，请重新登录")
    scope = campus_store.profile(db, current)
    allowed = {row["id"] for row in campus_store.materials(db, scope, document=document)}
    return all(row["id"] in allowed for row in evidence)


def ask_via_dify(item, request, user, question):
    """Dify Chatflow owns classification, retrieval and generation.

    This function only does what Dify must never do: session binding, citation
    re-check against the platform's authorized versions, history and audit.
    """
    dify_chat = request.app.state.dify_chat
    if not dify_chat.keys.get(user["role"]):
        # No key for this identity space: fall through to the local path instead of failing.
        return None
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
        cited = {c["version_id"] for c in result.get("raw_citations", []) if c.get("version_id")}
        allowed = set(campus_store.allowed_ids(db, scope, [UUID(v) for v in cited])) if cited else set()
        result["sources"] = campus_dify_chat.verified_sources(db, user, result.pop("raw_citations", []), allowed)
        if result["status"] in ("answered", "partial", "conflict") and not result["sources"]:
            # Dify claimed an answer but nothing it cited is authorized here: do not show it.
            result = {"mode": "unanswered", "status": "no_evidence",
                      "answer": "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。", "sources": []}
        dependencies = {UUID(s["version_id"]) for s in result["sources"]}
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
    submitted = item.text.strip()
    question = submitted
    if len(question) < 2:
        raise HTTPException(422, "请输入至少两个字符")
    if request.app.state.dify_chat is not None:
        routed = ask_via_dify(item, request, user, submitted)
        if routed is not None:
            return routed
    if item.conversation_id is not None:
        with connect() as db:
            locked_session(db, request, user)
            campus_history.require(db, user, item.conversation_id)
            if user["role"] == "student" and not item.document:
                question = campus_student_answer.complete_clarification(
                    campus_history.latest_clarification(db, user, item.conversation_id),
                    submitted, campus_dify.MAX_QUERY)
    student_intent, inferred = (campus_router.plan(
        question, item.document, request.app.state.student_router,
        lambda: provider_alias(request, user, "route"),
    ) if user["role"] == "student" else (None, False))
    with connect() as db:
        scope = campus_store.profile(db, user)
        topic = campus_store.classify(question)
        dependencies = set()
        insights_department = ""
        if student_intent == "clarify":
            result = campus_student_answer.clarify()
            locked_session(db, request, user)
            if item.save_history or item.conversation_id:
                result["conversation_id"] = campus_history.append(
                    db, user, item.conversation_id, submitted, result, dependencies, insights_department)
            return result
        statistical_question = user["role"] == "teacher" and not item.document and any(
            word in question for word in ("议题", "统计", "环比", "趋势", "计算", "口径", "怎么算")
        )
        if statistical_question:
            campus_store.profile(db, user, insights=True)
            insights_department = scope["department"]
            report = campus_insights.weekly(db, scope["department"])
            if any(word in question for word in ("口径", "计算", "怎么算")):
                result = {"mode": "statistics", "answer": (
                    "按事件计数，按来源分别去重。环比使用对照周相同星期范围；覆盖来源变化时不计算环比。"
                    f"单独展示门槛为 {campus_insights.MIN_EVENTS} 个事件。"
                ), "sources": [{"title": "数据口径与来源", "publisher": "智汇学工",
                                "audience": "按本院研判授权", "version": str(report["end"]),
                                "original_url": "/staff/definitions"}]}
            else:
                if not any(word in question for words in campus_store.TOPICS.values() for word in words
                           if word not in ("就业", "政策", "活动")):
                    topic = "其他议题"
                result = statistics_response(report, topic)
        else:
            category = {"activity": "活动", "policy": "政策"}.get(student_intent, "")
            # Inferred intent changes order, never the authorized candidate pool.
            eligible = campus_store.materials(db, scope, document=item.document, category="" if inferred else category)
            if item.document and user["role"] == "student":
                eligible = [row for row in eligible if row["category"] == "办事指引"]
            if item.document and not eligible:
                raise HTTPException(404, "当前账号无法查看该资料")
            knowledge = request.app.state.knowledge
            retrieval_failed = False
            if knowledge is not None:
                if len(question) > campus_dify.MAX_QUERY:
                    raise HTTPException(422, f"知识库问题最多 {campus_dify.MAX_QUERY} 个字符")
                try:
                    rows = campus_dify.evidence(db, knowledge, eligible, question)
                except campus_dify.DIFY_ERRORS as error:
                    logger.warning("Dify 检索失败：%s", error if isinstance(error, campus_dify.KnowledgeError)
                                   else type(error).__name__)
                    rows = []
                    retrieval_failed = True
            elif item.document and user["role"] == "teacher":
                rows = [row for row in eligible if row["category"] != "官方入口"]
            else:
                rows = campus_store.evidence(eligible, question)
            if inferred:
                rows = sorted(rows, key=lambda row: row["category"] != category)
            if retrieval_failed:
                result = {"mode": "unavailable", "answer": "知识检索暂不可用，请使用官方办事入口。", "sources": []}
            elif not rows:
                result = {"mode": "unanswered", "answer": (
                    "暂未找到适用的已审核依据，请通过官方办事入口向负责部门确认。"
                ), "sources": []}
            else:
                result = {"mode": "unanswered", "answer": "资料已更新，请重新查询。", "sources": []}
                if knowledge is None or evidence_is_current(db, request, user, item.document, rows):
                    answer = campus_student_answer.structured_answer(question, rows) if user["role"] == "student" else None
                    if answer is None:
                        answer = campus_ai.answer(question, rows, lambda: provider_alias(request, user, "answer"))
                    if evidence_is_current(db, request, user, item.document, rows):
                        dependencies.update(row["id"] for row in rows)
                        result = answer
        if user["role"] == "student":
            # Model failure does not discard evidence, but only after a fresh version/permission check.
            result = campus_student_answer.outcome(result, rows if dependencies else [], retrieval_failed=retrieval_failed)
            if result["mode"] in ("generated", "evidence"):
                by_citation = {f"/api/citations/{row['id']}": row for row in rows}
                for source in result["sources"]:
                    row = by_citation.get(source.get("citation_url"))
                    if row and (row["category"] == "办事指引" or result["status"] in ("partial", "conflict")):
                        source["service_fields"] = campus_store.service_fields(row)
                    elif row and row["category"] == "活动":
                        source["activity"] = {key: row[key] for key in ("activity_at", "activity_end_at", "location")}
            if result["mode"] in ("unanswered", "unavailable"):
                current_guides = campus_store.materials(
                    db, scope, category="办事指引", document=item.document
                ) if item.document else []
                entry = campus_store.official_entry_url(current_guides[0]) if current_guides else None
                result["official_entry_url"] = entry
                if entry:
                    dependencies.add(current_guides[0]["id"])
                if entry is None and result["answer"] != "资料已更新，请重新查询。":
                    message = "问答服务暂不可用。" if result["mode"] == "unavailable" else "暂未找到适用的已审核依据。"
                    result["answer"] = message + ("暂无已核实的办理链接，请向负责部门核实。" if item.document
                                                else "可补充事项名称或适用对象后再问。")
        locked_session(db, request, user)
        if dependencies and not dependencies <= campus_store.allowed_ids(db, scope, dependencies, lock=True):
            dependencies.clear()
            result = {"mode": "unanswered", "answer": "资料已更新，请重新查询。", "sources": []}
            if user["role"] == "student":
                result = campus_student_answer.outcome(result, [])
        if item.save_history or item.conversation_id:
            result["conversation_id"] = campus_history.append(
                db, user, item.conversation_id, submitted, result, dependencies, insights_department)
        if user["role"] == "student" and item.event_id and scope["department"]:
            # No account, question text, session, or model response is stored with the event.
            db.execute("""
                INSERT INTO campus_events(department, source, external_id, topic, event_day, unanswered)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (scope["department"], campus_insights.QA_SOURCE, item.event_id, topic,
                  campus_store.today(), result["mode"] in ("unanswered", "unavailable")))
    return result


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
