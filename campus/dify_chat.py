"""Dify Chatflow proxy: understanding, routing, retrieval and generation live in Dify.

FastAPI keeps what Dify must never own: the short-lived request context,
session ownership, permission re-check on returned citations, conversation
mapping and audit. Dify's ``user`` is the per-account, per-app random alias
campus.history.provider_user — never a student number, name or login.

Transport is **streaming** (verified on Dify 1.20.0): the blocking response
returns ``data: null`` and never exposes Answer-node variables, whereas each
``node_finished`` event carries the node's structured ``outputs``. The
platform reads ``status / pending_fields / evidence / sub_questions`` from the
Code node titled ``最终答复`` and the Chinese prose from the ``message`` events.
The Answer node only renders prose, so the user never sees the JSON envelope.

SSE events kept for audit (shape recorded from a live 1.20.0 stream):
``workflow_started`` (workflow_run_id), ``node_started`` / ``node_finished``
(node_id, node_type, title, status, elapsed_time, outputs), ``message``,
``message_end`` (usage), ``workflow_finished`` and ``error``. ``agent_log``
is optional: the Agent Node v2 of 1.20.0 does not stream per-call tool events,
so per-invocation proof comes from the platform's own tool callbacks
(``dify_tool_invocations``), never from the Agent log alone.
"""
import json
import campus.progress as campus_progress
import logging
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from http.client import HTTPException as HTTPProtocolError
from urllib.request import HTTPRedirectHandler, build_opener

import campus.context as campus_context
import campus.turn_budget as campus_turn_budget
from threading import Thread


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Shared opener: never follow redirects (a redirected Dify call could leak the bearer key).
opener = build_opener(NoRedirect())

STATUSES = frozenset(("answered", "clarify", "partial", "conflict", "no_evidence", "unavailable"))
UNAVAILABLE_ANSWER = "问答服务暂不可用，请前往官方办事入口。"
MAX_REPLY = 2 * 1024 * 1024
TIMEOUT = 180
# Stopping a runaway run: how long one stop request may take and how often it is repeated.
STOP_TIMEOUT = 10
STOP_RETRIES = 3
STOP_RETRY_PAUSE = 0.5
# The Code node whose structured outputs the platform trusts (see build_graphs.py).
FINAL_NODE_TITLE = "最终答复"
APP_KEYS = {"student_chat": "student", "teacher_chat": "teacher"}
# SSE events retained with their run identifiers, node status and timings.
AUDIT_EVENTS = frozenset(("workflow_started", "node_started", "node_finished", "message_end",
                          "workflow_finished", "error", "agent_log"))


class ChatError(RuntimeError):
    """An actionable Dify chat failure without response bodies or credentials."""


class DifyChat:
    def __init__(self, url, keys):
        self.url = url.rstrip("/")
        self.keys = keys  # {"student": key, "teacher": key}

    def key(self, role):
        key = self.keys.get(role, "")
        if not key:
            raise ChatError(f"Dify {role} chat key is not configured")
        return key

    def delete_conversation(self, role, conversation_id, alias):
        from urllib.parse import quote
        request = Request(self.url + "/conversations/" + quote(conversation_id, safe=""),
                          data=json.dumps({"user": alias}).encode(), method="DELETE",
                          headers={"Authorization": f"Bearer {self.key(role)}", "Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=5):
                pass
        except (HTTPError, URLError, TimeoutError, OSError):
            logging.getLogger(__name__).warning("Dify 临时对话删除未确认，平台将隔离该对话")

    def stop(self, role, task_id, alias):
        """Ask Dify to stop one streaming run of this app. True when Dify confirmed it.

        Dify checks that the run belongs to this app's key and to the same ``user``
        the question was sent under, so nothing else can be stopped this way.
        """
        from urllib.parse import quote
        request = Request(
            self.url + "/chat-messages/" + quote(task_id, safe="") + "/stop",
            data=json.dumps({"user": alias}).encode(),
            headers={"Authorization": f"Bearer {self.key(role)}", "Content-Type": "application/json"},
            method="POST")
        try:
            with opener.open(request, timeout=STOP_TIMEOUT):
                return True
        except (HTTPError, URLError, TimeoutError, OSError):
            return False

    def ask(self, role, question, alias, dify_conversation_id="", request_context_id="", profile=""):
        """One streaming Dify turn. Returns a dict with the merged events and timings.

        While the stream is read, ``campus_turn_budget`` counts the tool callbacks
        of this turn; a guard thread stops the Dify run when a rule trips, when the
        turn outlives its time limit, or when the platform has stopped reading.
        """
        budget_key = campus_context.hash_of(request_context_id)
        with campus_turn_budget.track(budget_key) as budget:
            if not budget_key:
                return self._ask(role, question, alias, dify_conversation_id, request_context_id, profile, None)
            guard = Thread(target=_guard, args=(budget, lambda: self._stop_run(role, budget, alias)),
                           name="chat-turn-budget", daemon=True)
            guard.start()
            try:
                stream = self._ask(role, question, alias, dify_conversation_id, request_context_id, profile, budget)
            finally:
                # The reader is gone, normally or not: freeze the counts and let the guard finish its stop.
                budget.close()
                guard.join(timeout=STOP_RETRIES * (STOP_TIMEOUT + STOP_RETRY_PAUSE) + 1)
            stream["budget"] = budget.summary()
            return stream

    def _stop_run(self, role, budget, alias):
        for _ in range(STOP_RETRIES):
            if self.stop(role, budget.task_id, alias):
                budget.stopped = True
                if budget.wake:
                    budget.wake()
                return
            time.sleep(STOP_RETRY_PAUSE)

    def _ask(self, role, question, alias, dify_conversation_id, request_context_id, profile, budget):
        request = Request(
            self.url + "/chat-messages",
            data=json.dumps({
                "inputs": {"request_context_id": request_context_id, "profile": profile} if request_context_id else {},
                "query": question,
                "response_mode": "streaming",
                "conversation_id": dify_conversation_id or "",
                "user": alias,
                "auto_generate_name": False,
            }, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {self.key(role)}", "Content-Type": "application/json",
                     "Accept": "text/event-stream"},
            method="POST",
        )
        started = time.monotonic()
        try:
            response = opener.open(request, timeout=TIMEOUT)
        except HTTPError as error:
            code = error.code
            error.close()
            raise ChatError(f"Dify chat-messages: HTTP {code}") from None
        except (URLError, TimeoutError, OSError):
            raise ChatError("Dify chat-messages: 连接失败") from None
        if budget is not None:
            budget.wake = lambda: _disconnect(response)
        events, answer_text, total = [], [], 0
        first_token_at = None
        try:
            with response:
                for raw in response:
                    total += len(raw)
                    if total > MAX_REPLY:
                        raise ChatError("Dify 回复超过大小限制")
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    try:
                        event = json.loads(payload)
                    except (ValueError, RecursionError):
                        continue
                    if budget is not None and not budget.task_id:
                        task_id = event.get("task_id") if isinstance(event, dict) else None
                        if isinstance(task_id, str) and 4 <= len(task_id) <= 80:
                            budget.task_id = task_id
                    kind = event.get("event")
                    campus_progress.event(kind, event.get("data") if isinstance(event.get("data"), dict) else {})
                    if kind == "message" and isinstance(event.get("answer"), str):
                        if first_token_at is None and event["answer"]:
                            first_token_at = time.monotonic()
                        answer_text.append(event["answer"])
                    if kind in AUDIT_EVENTS:
                        events.append(event)
                    if kind == "error":
                        raise ChatError("Dify chat-messages: 流式返回错误事件")
        except ChatError:
            if budget is not None:
                budget.abandon()
            raise
        except (URLError, TimeoutError, OSError, ValueError, HTTPProtocolError):
            if budget is not None and budget.trip:
                # The guard closed this stream after stopping the run: what was read is what there is.
                pass
            else:
                if budget is not None:
                    budget.abandon()
                raise ChatError("Dify chat-messages: 流式读取失败") from None
        elapsed = time.monotonic() - started
        return {
            "events": events,
            "prose": "".join(answer_text),
            "elapsed": elapsed,
            "ttft": (first_token_at - started) if first_token_at is not None else None,
        }


def _guard(budget, stop):
    """Runs beside the stream reader of one turn.

    Whenever a rule has tripped and the run is known, the run is stopped. The
    last check covers a reader that left on its own (it failed, or a rule tripped
    as the stream ended).
    """
    while not budget.done.wait(0.25):
        if budget.expire() and budget.pending_stop():
            stop()
    if budget.pending_stop():
        stop()


def _disconnect(response):
    """End a read that waits on a stopped run. Closing the response alone does not wake a blocked read."""
    import socket
    try:
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except (AttributeError, OSError, ValueError):
        pass


def configuration():
    student = os.getenv("DIFY_STUDENT_CHAT_KEY", "").strip()
    teacher = os.getenv("DIFY_TEACHER_CHAT_KEY", "").strip()
    url = os.getenv("DIFY_CHAT_BASE_URL", "").strip()
    if not any((url, student, teacher)):
        return None
    if not url or not (student or teacher):
        raise ValueError("DIFY_CHAT_BASE_URL 须与至少一个 DIFY_*_CHAT_KEY 同时配置")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not parsed.path.rstrip("/").endswith("/v1")):
        raise ValueError("DIFY_CHAT_BASE_URL 必须为以 /v1 结尾的校内 Dify API 地址")
    _ = parsed.port
    return DifyChat(url, {"student": student, "teacher": teacher})


def _node_outputs(events, title):
    for event in events:
        data = event.get("data") or {}
        if event.get("event") == "node_finished" and data.get("title") == title and isinstance(data.get("outputs"), dict):
            return data["outputs"], data
    return None, None


def parse_stream(stream):
    """Read the structured envelope from the streaming events.

    Source of truth is the ``最终答复`` Code node's outputs. The prose from the
    ``message`` events must match the node's ``answer`` (the Answer node renders
    exactly that); any drift, empty prose, JSON-looking prose or an unknown
    status yields ``unavailable``.
    """
    outputs, node = _node_outputs(stream["events"], FINAL_NODE_TITLE)
    if outputs is None:
        return _unavailable("final_node_missing")
    status = outputs.get("status")
    route = outputs.get("route", "")
    pending = outputs.get("pending_fields", [])
    questions = outputs.get("sub_questions", [])
    evidence = outputs.get("evidence", [])
    metrics = outputs.get("metrics_used", [])
    prose = (stream.get("prose") or "").strip()
    answer = outputs.get("answer")
    if (not isinstance(answer, str) or not answer.strip() or not prose or prose != answer.strip()
            or answer.strip().startswith(("{", "[", "```"))
            or not isinstance(status, str) or status not in STATUSES or status == "unavailable"
            or not isinstance(route, str) or not isinstance(evidence, list)
            or not isinstance(pending, list) or not isinstance(questions, list)
            or len(questions) > 3 or not all(isinstance(value, str) for value in pending + questions)):
        return _unavailable("contract_violation")
    versions = set()
    for item in evidence:
        version = _platform_version_id(item.get("version_id")) if isinstance(item, dict) else None
        if version is None:
            return _unavailable("bad_version_id")
        versions.add(version)
    return {
        "status": status, "answer": answer.strip(), "route": route,
        "pending_fields": [value[:120] for value in pending[:10]],
        "sub_questions": [value[:600] for value in questions],
        "metrics_used": [value[:120] for value in metrics[:20]] if isinstance(metrics, list) else [],
        "version_ids": sorted(versions),
        "elapsed": round(stream.get("elapsed", 0.0), 3),
        "ttft": round(stream["ttft"], 3) if stream.get("ttft") is not None else None,
        "agent_status": _agent_status(stream["events"]),
        "run": run_summary(stream["events"]),
    }


def _agent_status(events):
    """Summarise the Agent node outcome for audit: status, attempt, tool calls.

    The Agent node of Dify 1.20.0 streams no per-call ``agent_log`` events over the Service API
    (verified against a live stream: only workflow / node / message events arrive). Its
    ``node_finished`` event carries ``execution_metadata.agent_log`` with the Dify tools the Agent
    was given and a backend summary. Those names are *configured* tools, not proof of a call, so
    they are reported as ``configured_tools``; per-call names are still collected when an older
    Agent strategy streams them. Whether a tool really ran is established by the platform itself,
    see ``campus_audit`` and ``tool_evidence``.
    """
    completed = {}
    for event in events:
        if event.get("event") != "agent_log":
            continue
        activity = event.get("data") if isinstance(event.get("data"), dict) else {}
        log = activity if "status" in activity else event
        details = log.get("data") if isinstance(log.get("data"), dict) else {}
        call_id = log.get("id") or log.get("message_id") or details.get("tool_call_id")
        name = details.get("tool_name")
        if log.get("status") == "succeeded" and isinstance(call_id, str) and isinstance(name, str):
            completed[call_id] = name
    for event in events:
        data = event.get("data") or {}
        if event.get("event") == "node_finished" and data.get("node_type") == "agent":
            metadata = data.get("metadata") or data.get("execution_metadata") or {}
            metadata = metadata if isinstance(metadata, dict) else {}
            agent_log = metadata.get("agent_log") or metadata.get("AGENT_LOG") or {}
            agent_log = agent_log if isinstance(agent_log, dict) else {}
            backend = metadata.get("agent_backend") or agent_log.get("agent_backend") or {}
            tools = agent_log.get("agent_tools") if isinstance(agent_log.get("agent_tools"), dict) else {}
            configured = tools.get("dify_tool_names")
            tool_calls = 0
            # Count tool-call iterations in the agent log when present.
            for key in ("iterations", "steps", "tool_calls"):
                value = agent_log.get(key)
                if isinstance(value, list):
                    tool_calls = len(value)
                    break
            return {"status": data.get("status"), "attempt": metadata.get("attempt", agent_log.get("attempt")),
                    "backend_status": backend.get("status") if isinstance(backend, dict) else None,
                    "elapsed_time": data.get("elapsed_time"),
                    "tool_calls": max(tool_calls, len(completed)), "completed_tools": sorted(completed.values()),
                    "configured_tools": [name for name in configured if isinstance(name, str)] if isinstance(configured, list) else [],
                    "error": data.get("error")}
    return None


def run_summary(events):
    """Run identifiers, node states and timings kept from the real 1.20.0 stream."""
    run_id, workflow_id = "", ""
    nodes = {}
    usage, status, error = {}, "", ""
    for event in events:
        kind = event.get("event")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if kind == "workflow_started":
            run_id = run_id or str(data.get("workflow_run_id") or event.get("workflow_run_id") or "")
            workflow_id = workflow_id or str(data.get("workflow_id") or "")
        elif kind == "node_started":
            nodes.setdefault(str(data.get("node_id") or ""), {}).update(
                node_type=data.get("node_type"), title=data.get("title"), started=True)
        elif kind == "node_finished":
            entry = nodes.setdefault(str(data.get("node_id") or ""), {})
            entry.update(status=data.get("status"), elapsed_time=data.get("elapsed_time"),
                         error=data.get("error"), title=entry.get("title") or data.get("title"),
                         node_type=entry.get("node_type") or data.get("node_type"))
        elif kind == "message_end":
            usage = (event.get("metadata") or {}).get("usage") or {}
        elif kind == "workflow_finished":
            run_id = run_id or str(data.get("workflow_run_id") or event.get("workflow_run_id") or "")
            status, error = str(data.get("status") or ""), str(data.get("error") or "")
    return {"usage": usage, "workflow_run_id": run_id, "workflow_id": workflow_id, "status": status, "error": error,
            "nodes": {key: value for key, value in nodes.items() if key}}


def tool_evidence(agent_status, callbacks, audit=None):
    """Add what the platform itself saw of this turn's tool calls to the Agent summary.

    ``audit`` is the ``campus_audit.summarize`` result for this turn's handle: one
    ``started`` row per callback the platform received, one ``succeeded`` row per
    call that completed authorization. Those counts are reported as they are and
    never derived from ``configured_tools``. ``callbacks`` (handle resolutions) is
    kept as a secondary signal only.
    """
    if not agent_status:
        return agent_status
    completed = list(agent_status.get("completed_tools") or [])
    configured = agent_status.get("configured_tools") or []
    audit = audit or {}
    started = audit.get("started", 0)
    succeeded = audit.get("succeeded", 0)
    # The platform audit names the tools that actually completed; that list is
    # authoritative and does not depend on how many tools the Agent was given.
    recorded = [item["tool_name"] for item in audit.get("invocations", []) if item.get("status") == "succeeded"]
    if recorded:
        completed = recorded
    elif started and not completed and len(configured) == 1:
        completed = [configured[0]] * started if succeeded == started else completed
    calls = max(agent_status.get("tool_calls") or 0, len(completed), started, callbacks or 0)
    return dict(agent_status, tool_callbacks=callbacks, completed_tools=completed, tool_calls=calls,
                tools_started=started, tools_succeeded=succeeded,
                tools=[{"tool_name": item.get("tool_name"), "status": item.get("status"),
                        "result_count": item.get("result_count", 0), "elapsed_ms": item.get("elapsed_ms"),
                        "tool_workflow_run_id": item.get("tool_workflow_run_id")}
                       for item in audit.get("invocations", [])])


def _unavailable(reason):
    return {
        "status": "unavailable", "answer": UNAVAILABLE_ANSWER, "route": "",
        "pending_fields": [], "sub_questions": [], "metrics_used": [], "version_ids": [],
        "elapsed": 0.0, "ttft": None, "agent_status": None, "run": None, "reason": reason,
    }


def _platform_version_id(value):
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return None
    number = int(value)
    return number if number <= 2**63 - 1 else None


def chat(db, request, user, item, dify_conversation_id="", *, ephemeral=False, requested_context=()):
    """One Dify turn. Returns (result, dify_conversation_id). Caller enforces permissions."""
    from campus.security import connect_as
    from campus.history import provider_user  # psycopg-dependent; keep module importable without it
    import campus.audit as campus_audit
    import campus.profiles as campus_profiles

    chat_client = request.app.state.dify_chat
    app = "student_chat" if user["role"] == "student" else "teacher_chat"
    alias = provider_user(db, user, app)
    # Short-lived handle bound to this account / app / conversation; tools resolve it on the platform.
    # The workflow callback uses another database connection while this chat
    # transaction is open. Commit the handle before sending it to Dify.
    with connect_as(user) as context_db:
        context_id = campus_context.issue(context_db, user=user, app=app, conversation_id=item.conversation_id or "",
                                          dify_conversation_id=dify_conversation_id, alias=alias)
    context_hash = campus_context.hash_of(context_id)
    campus_progress.report("正在连接问答服务")
    with campus_progress.listening(context_hash):
        stream = chat_client.ask(user["role"], item.text, alias, dify_conversation_id, context_id,
                                 campus_profiles.context(db, user, requested_context))
    campus_progress.report("正在核验回答和引用来源")
    parsed = parse_stream(stream)
    budget = stream.get("budget") or {}
    if budget.get("rule"):
        # The turn was stopped on purpose; whatever the interrupted stream says is not an answer.
        parsed.update(status="unavailable", answer=campus_turn_budget.answer(budget),
                      reason="budget:" + budget["rule"], pending_fields=[], sub_questions=[],
                      metrics_used=[], version_ids=[])
        campus_progress.report("本轮问答超出调用上限，已停止")
    if parsed["agent_status"] is not None:
        with connect_as(user) as audit_db:
            audit = campus_audit.summarize(audit_db, context_hash)
            parsed["agent_status"] = tool_evidence(parsed["agent_status"], campus_context.uses(audit_db, context_id), audit)
    new_conv = ""
    for event in stream["events"]:
        if event.get("event") == "message_end" and isinstance(event.get("conversation_id"), str):
            new_conv = event["conversation_id"]
            break
    message_id = ""
    for event in stream["events"]:
        if isinstance(event.get("message_id"), str) and event.get("event") == "message":
            message_id = event["message_id"]
            break
    if ephemeral and new_conv:
        chat_client.delete_conversation(user["role"], new_conv, alias)
        new_conv = ""
    run = parsed.get("run") or {}
    # Link the tool invocations the platform recorded to the real Chatflow run id
    # the stream carried. The tool workflow's own run id is whatever sys.* exposed.
    if run.get("workflow_run_id"):
        with connect_as(user) as audit_db:
            audit_db.execute("""
                UPDATE dify_tool_invocations SET parent_workflow_run_id=%s
                WHERE request_context_hash=%s AND parent_workflow_run_id=''
            """, (run["workflow_run_id"], context_hash))
    result = {
        "mode": "generated" if parsed["status"] in ("answered", "partial", "conflict") else
                ("unanswered" if parsed["status"] in ("clarify", "no_evidence") else "unavailable"),
        "status": parsed["status"],
        "answer": parsed["answer"],
        "route": parsed["route"],
        "pending_fields": parsed["pending_fields"],
        "sub_questions": parsed["sub_questions"],
        "metrics_used": parsed["metrics_used"],
        "version_ids": parsed["version_ids"],
        "dify_conversation_id": new_conv,
        "dify_message_id": message_id,
        "elapsed": parsed["elapsed"],
        "ttft": parsed["ttft"],
        "agent_status": parsed["agent_status"],
        "run": run,
        "context_hash": context_hash,
        "reason": parsed.get("reason", ""),
        "budget": budget,
    }
    return result
