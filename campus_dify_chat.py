"""Dify Chatflow proxy: understanding, routing, retrieval and generation live in Dify.

FastAPI keeps what Dify must never own: the short-lived request context,
session ownership, permission re-check on returned citations, conversation
mapping and audit. Dify's ``user`` is the per-account, per-app random alias
from campus_history.provider_user — never a student number, name or login.

Transport is **streaming** (verified on Dify 1.20.0): the blocking response
returns ``data: null`` and never exposes Answer-node variables, whereas each
``node_finished`` event carries the node's structured ``outputs``. The
platform reads ``status / pending_fields / evidence / sub_questions`` from the
Code node titled ``最终答复`` and the Chinese prose from the ``message`` events.
The Answer node only renders prose, so the user never sees the JSON envelope.
"""
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from urllib.request import HTTPRedirectHandler, build_opener

import campus_context


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Shared opener: never follow redirects (a redirected Dify call could leak the bearer key).
opener = build_opener(NoRedirect())

STATUSES = frozenset(("answered", "clarify", "partial", "conflict", "no_evidence", "unavailable"))
UNAVAILABLE_ANSWER = "问答服务暂不可用，请前往官方办事入口。"
MAX_REPLY = 2 * 1024 * 1024
TIMEOUT = 90
# The Code node whose structured outputs the platform trusts (see build_graphs.py).
FINAL_NODE_TITLE = "最终答复"
APP_KEYS = {"student_chat": "student", "teacher_chat": "teacher"}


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

    def ask(self, role, question, alias, dify_conversation_id="", request_context_id=""):
        """One streaming Dify turn. Returns a dict with the merged events and timings."""
        request = Request(
            self.url + "/chat-messages",
            data=json.dumps({
                "inputs": {"request_context_id": request_context_id} if request_context_id else {},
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
                    kind = event.get("event")
                    if kind == "message" and isinstance(event.get("answer"), str):
                        if first_token_at is None and event["answer"]:
                            first_token_at = time.monotonic()
                        answer_text.append(event["answer"])
                    elif kind == "node_finished":
                        events.append(event)
                    elif kind in ("error", "workflow_finished", "message_end", "agent_log"):
                        events.append(event)
                    if kind == "error":
                        raise ChatError("Dify chat-messages: 流式返回错误事件")
        except ChatError:
            raise
        except (URLError, TimeoutError, OSError, ValueError):
            raise ChatError("Dify chat-messages: 流式读取失败") from None
        elapsed = time.monotonic() - started
        return {
            "events": events,
            "prose": "".join(answer_text),
            "elapsed": elapsed,
            "ttft": (first_token_at - started) if first_token_at is not None else None,
        }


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
    }


def _agent_status(events):
    """Summarise the Agent node outcome for audit: status, attempt, tool calls.

    The Agent node of Dify 1.20.0 streams no per-call ``agent_log`` events over the Service API
    (verified against a live stream: only workflow / node / message events arrive). Its
    ``node_finished`` event carries ``execution_metadata.agent_log`` with the Dify tools the Agent
    was given and a backend summary. Those names are *configured* tools, not proof of a call, so
    they are reported as ``configured_tools``; per-call names are still collected when an older
    Agent strategy streams them. Whether a tool really ran is established by the platform itself,
    see ``tool_evidence``.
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
                    "tool_calls": max(tool_calls, len(completed)), "completed_tools": sorted(completed.values()),
                    "configured_tools": [name for name in configured if isinstance(name, str)] if isinstance(configured, list) else [],
                    "error": data.get("error")}
    return None


def tool_evidence(agent_status, callbacks):
    """Add what the platform itself saw of this turn's tool calls to the Agent summary.

    Every workflow tool has to resolve the handle issued for the turn (``GET /api/dify/context``)
    before it may retrieve, and each resolution is counted. A positive count therefore proves that
    a tool was invoked with this handle. When the Agent was given exactly one Dify tool, that tool
    is the one that ran; with several tools the stream does not say which ones were called, so the
    names stay empty and only ``tool_callbacks`` is reported.
    """
    if not agent_status:
        return agent_status
    completed = list(agent_status.get("completed_tools") or [])
    configured = agent_status.get("configured_tools") or []
    if callbacks and not completed and len(configured) == 1:
        completed = list(configured)
    # Every resolved handle belongs to a call of a named tool; without a name the count stays as streamed.
    calls = max(agent_status.get("tool_calls") or 0, len(completed), callbacks if completed else 0)
    return dict(agent_status, tool_callbacks=callbacks, completed_tools=completed, tool_calls=calls)


def _unavailable(reason):
    return {
        "status": "unavailable", "answer": UNAVAILABLE_ANSWER, "route": "",
        "pending_fields": [], "sub_questions": [], "metrics_used": [], "version_ids": [],
        "elapsed": 0.0, "ttft": None, "agent_status": None, "reason": reason,
    }


def _platform_version_id(value):
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return None
    number = int(value)
    return number if number <= 2**63 - 1 else None


def chat(db, request, user, item, dify_conversation_id=""):
    """One Dify turn. Returns (result, dify_conversation_id). Caller enforces permissions."""
    from identity import connect
    from campus_history import provider_user  # psycopg-dependent; keep module importable without it

    chat_client = request.app.state.dify_chat
    app = "student_chat" if user["role"] == "student" else "teacher_chat"
    alias = provider_user(db, user, app)
    # Short-lived handle bound to this account / app / conversation; tools resolve it on the platform.
    # The workflow callback uses another database connection while this chat
    # transaction is open. Commit the handle before sending it to Dify.
    with connect() as context_db:
        context_id = campus_context.issue(context_db, user=user, app=app, conversation_id=item.conversation_id or "",
                                          dify_conversation_id=dify_conversation_id, alias=alias)
    stream = chat_client.ask(user["role"], item.text, alias, dify_conversation_id, context_id)
    parsed = parse_stream(stream)
    if parsed["agent_status"] is not None:
        with connect() as db:
            parsed["agent_status"] = tool_evidence(parsed["agent_status"], campus_context.uses(db, context_id))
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
        "reason": parsed.get("reason", ""),
    }
    return result
