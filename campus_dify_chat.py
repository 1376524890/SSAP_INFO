"""Dify Chatflow proxy: classification, retrieval and generation live in Dify.

FastAPI keeps what Dify must never own: session ownership, permission re-check
on returned citations, conversation mapping and audit. Dify's `user` is the
per-account, per-app random alias from campus_history.provider_user — never a
student number, name or login.
"""
import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request
from uuid import UUID

from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Shared opener: never follow redirects (a redirected Dify call could leak the bearer key).
opener = build_opener(NoRedirect())

logger = logging.getLogger(__name__)
CHAT_KEYS = ("DIFY_CHAT_BASE_URL", "DIFY_STUDENT_CHAT_KEY", "DIFY_TEACHER_CHAT_KEY")
STATUSES = frozenset(("answered", "clarify", "partial", "conflict", "no_evidence", "unavailable"))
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
        except (ValueError, UnicodeError):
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
    """Normalise Dify Answer-node outputs into the platform's reply shape.

    The Chatflow Answer node exposes ``status``, ``route``, ``evidence`` and
    ``pending_fields``; the plain ``answer`` string is what the LLM wrote.
    Anything missing is treated as ``unavailable`` — never guessed.
    """
    outputs = payload.get("data", {}).get("outputs") if isinstance(payload.get("data"), dict) else None
    outputs = outputs if isinstance(outputs, dict) else {}
    status = outputs.get("status")
    status = status if status in STATUSES else "unavailable"
    answer = payload["answer"].strip() or "问答服务暂不可用，请前往官方办事入口。"
    route = outputs.get("route") if isinstance(outputs.get("route"), str) else ""
    pending = outputs.get("pending_fields") if isinstance(outputs.get("pending_fields"), list) else []
    evidence = outputs.get("evidence") if isinstance(outputs.get("evidence"), list) else []
    citations = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        meta = item.get("doc_metadata") if isinstance(item.get("doc_metadata"), dict) else {}
        citations.append({
            "version_id": meta.get("version_id") or "",
            "document_id": meta.get("document_id") or "",
            "title": item.get("document_name") or item.get("title") or "",
            "department": meta.get("department") or "",
            "role": meta.get("role") or "",
            "content": (item.get("content") or "")[:400],
            "score": item.get("score"),
        })
    return {"status": status, "answer": answer, "route": route,
            "pending_fields": [str(x)[:120] for x in pending][:10], "citations": citations}


def verified_sources(db, user, citations, allowed_ids):
    """Keep only citations whose platform version is still authorized for this account.

    Dify's metadata is a claim; the platform's ``allowed_ids`` is the truth.
    """
    allowed = {str(v) for v in allowed_ids}
    sources, seen = [], set()
    for c in citations:
        try:
            version = str(UUID(str(c["version_id"])))
        except (ValueError, TypeError):
            continue
        if version not in allowed or version in seen:
            continue
        seen.add(version)
        sources.append({"version_id": version, "title": c["title"], "department": c["department"],
                        "role": c["role"], "excerpt": c["content"], "citation_url": f"/api/citations/{version}"})
    return sources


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
        "raw_citations": parsed["citations"],
        "dify_conversation_id": new_conv,
        "dify_message_id": payload.get("message_id") if isinstance(payload.get("message_id"), str) else "",
    }
    return result
