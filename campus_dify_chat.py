"""Dify Chatflow proxy: classification, retrieval and generation live in Dify.

FastAPI keeps what Dify must never own: session ownership, permission re-check
on returned citations, conversation mapping and audit. Dify's `user` is the
per-account, per-app random alias from campus_history.provider_user — never a
student number, name or login.
"""
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Shared opener: never follow redirects (a redirected Dify call could leak the bearer key).
opener = build_opener(NoRedirect())

STATUSES = frozenset(("answered", "clarify", "partial", "conflict", "no_evidence", "unavailable"))
UNAVAILABLE_ANSWER = "问答服务暂不可用，请前往官方办事入口。"
MAX_REPLY = 2 * 1024 * 1024
TIMEOUT = 60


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

    def ask(self, role, question, alias, dify_conversation_id=""):
        request = Request(
            self.url + "/chat-messages",
            data=json.dumps({
                "inputs": {},
                "query": question,
                "response_mode": "blocking",
                "conversation_id": dify_conversation_id or "",
                "user": alias,
                "auto_generate_name": False,
            }, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {self.key(role)}", "Content-Type": "application/json",
                     "Accept": "application/json"},
            method="POST",
        )
        try:
            with opener.open(request, timeout=TIMEOUT) as response:
                body = response.read(MAX_REPLY + 1)
        except HTTPError as error:
            code = error.code
            error.close()
            raise ChatError(f"Dify chat-messages: HTTP {code}") from None
        except (URLError, TimeoutError, OSError):
            raise ChatError("Dify chat-messages: 连接失败") from None
        if len(body) > MAX_REPLY:
            raise ChatError("Dify 回复超过大小限制")
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise ChatError("Dify 返回无效 JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("answer"), str):
            raise ChatError("Dify 返回的数据格式有误")
        return data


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


def parse_outputs(payload):
    """Read the envelope carried by Dify 1.20.0 blocking chat-messages."""
    envelope = _envelope(payload["answer"])
    if envelope is None:
        return _unavailable()
    answer = envelope.get("answer")
    status = envelope.get("status")
    route = envelope.get("route", "")
    pending = envelope.get("pending_fields", [])
    questions = envelope.get("sub_questions", [])
    evidence = envelope.get("evidence", [])
    if (not isinstance(answer, str) or not answer.strip()
            or answer.strip().startswith(("{", "[", "```"))
            or not isinstance(status, str) or status not in STATUSES or status == "unavailable"
            or not isinstance(route, str) or not isinstance(evidence, list)
            or not isinstance(pending, list) or not isinstance(questions, list)
            or len(questions) > 3 or not all(isinstance(value, str) for value in pending + questions)):
        return _unavailable()

    versions = set()
    for item in evidence:
        version = _platform_version_id(item.get("version_id")) if isinstance(item, dict) else None
        if version is None:
            return _unavailable()
        versions.add(version)
    return {
        "status": status, "answer": answer.strip(), "route": route,
        "pending_fields": [value[:120] for value in pending[:10]],
        "sub_questions": [value[:600] for value in questions],
        "version_ids": sorted(versions),
    }


def _unavailable():
    return {
        "status": "unavailable", "answer": UNAVAILABLE_ANSWER, "route": "",
        "pending_fields": [], "sub_questions": [], "version_ids": [],
    }


def _envelope(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _platform_version_id(value):
    if type(value) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return None
    number = int(value)
    return number if number <= 2**63 - 1 else None


def chat(db, request, user, item, dify_conversation_id=""):
    """One Dify turn. Returns (result, dify_conversation_id). Caller enforces permissions."""
    from campus_history import provider_user  # psycopg-dependent; keep module importable without it

    chat_client = request.app.state.dify_chat
    alias = provider_user(db, user, "student_chat" if user["role"] == "student" else "teacher_chat")
    payload = chat_client.ask(user["role"], item.text, alias, dify_conversation_id)
    parsed = parse_outputs(payload)
    new_conv = payload.get("conversation_id") if isinstance(payload.get("conversation_id"), str) else ""
    result = {
        "mode": "generated" if parsed["status"] in ("answered", "partial", "conflict") else
                ("unanswered" if parsed["status"] in ("clarify", "no_evidence") else "unavailable"),
        "status": parsed["status"],
        "answer": parsed["answer"],
        "route": parsed["route"],
        "pending_fields": parsed["pending_fields"],
        "sub_questions": parsed["sub_questions"],
        "version_ids": parsed["version_ids"],
        "dify_conversation_id": new_conv,
        "dify_message_id": payload.get("message_id") if isinstance(payload.get("message_id"), str) else "",
    }
    return result
