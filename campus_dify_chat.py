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
    """Normalise one Dify Chatflow reply into the platform's shape.

    Verified against the real Dify 1.20.0 blocking ``chat-messages`` response
    (see ``dify/reports/service-api-contract.md``): the body is
    ``{event, task_id, id, message_id, conversation_id, mode, answer,
    metadata{retriever_resources, usage}, created_at}`` and ``data`` is ``null``.
    Answer-node variables are *not* part of that payload, so the Answer node
    emits a machine-readable envelope as the ``answer`` text and this function
    parses it. Plain-text answers (an older graph, or a model that ignored the
    contract) still yield a usable ``answered`` reply without citations.
    """
    answer_text = payload["answer"].strip()
    status, route, pending, citations = "unavailable", "", [], []
    envelope = _envelope(answer_text)
    if envelope is not None:
        status = envelope.get("status") if envelope.get("status") in STATUSES else "unavailable"
        answer_text = envelope.get("answer") if isinstance(envelope.get("answer"), str) else ""
        route = envelope.get("route") if isinstance(envelope.get("route"), str) else ""
        pending = envelope.get("pending_fields") if isinstance(envelope.get("pending_fields"), list) else []
        citations = _citations(envelope.get("evidence"))
    else:
        status = "answered" if answer_text else "unavailable"
    answer_text = answer_text.strip() or "问答服务暂不可用，请前往官方办事入口。"
    if status == "unavailable":
        # A failed service must never surface generated text or claims of evidence.
        answer_text = "问答服务暂不可用，请前往官方办事入口。"
        citations = []
    # ``metadata.retriever_resources`` is the standard field; the graph emits it
    # only when the Answer node references retrieval output directly. Honour it
    # when present so a future graph change needs no platform change.
    resources = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if not citations and status != "unavailable" and isinstance(resources.get("retriever_resources"), list):
        citations = _citations(resources["retriever_resources"])
    return {"status": status, "answer": answer_text, "route": route,
            "pending_fields": [str(x)[:120] for x in pending][:10], "citations": citations}


def _envelope(text):
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get("answer"), str) else None


def _citations(items):
    """Keep only items that carry a version_id; anything else cannot be re-checked."""
    citations = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        meta = item.get("doc_metadata") if isinstance(item.get("doc_metadata"), dict) else {}
        version_id = item.get("version_id") or meta.get("version_id") or ""
        if not version_id:
            continue
        citations.append({
            "version_id": version_id,
            "document_id": item.get("document_id") or meta.get("document_id") or "",
            "title": item.get("title") or item.get("document_name") or "",
            "department": item.get("department") or meta.get("department") or "",
            "role": item.get("role") or meta.get("role") or "",
            "content": (item.get("content") or "")[:400],
            "score": item.get("score"),
        })
    return citations


def verified_sources(db, user, citations, allowed_ids):
    """Keep only citations whose platform version is still authorized for this account.

    Dify's metadata is a claim; the platform's ``allowed_ids`` is the truth.
    ``version_id`` is the platform's ``campus_versions.id`` (a positive integer
    that the indexer writes into Dify document metadata); anything else — the
    synthetic ``demo-v1-…`` markers, UUIDs, blanks — has no platform record and
    is dropped here.
    """
    allowed = {str(v) for v in allowed_ids}
    sources, seen = [], set()
    for c in citations:
        version = _platform_version_id(c["version_id"])
        if version is None or version not in allowed or version in seen:
            continue
        seen.add(version)
        sources.append({"version_id": version, "title": c["title"], "department": c["department"],
                        "role": c["role"], "excerpt": c["content"], "citation_url": f"/api/citations/{version}"})
    return sources


def _platform_version_id(value):
    try:
        number = int(str(value).strip())
    except (ValueError, TypeError):
        return None
    return str(number) if number > 0 else None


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
