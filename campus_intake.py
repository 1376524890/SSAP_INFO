"""Hand material a teacher submits in 工作资料库 to the deployed information Agent.

The platform stays authoritative for who may submit, what the original text is and which version this
is; the information Agent decides what the material is — its source, category, department and scope —
and the teacher can correct any of that in the review ticket. Nothing here publishes material: the
workflow opens a review ticket and a teacher decides it, so a teacher never needs the Studio.
"""
import json
import logging
import os
import re
import secrets
from hashlib import sha256
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest, build_opener

from fastapi import HTTPException

from campus_files import MAX_FILE, extract

logger = logging.getLogger(__name__)
MAX_REPLY = 512 * 1024
MAX_TEXT = 50000
RUN_TIMEOUT = 300
# Route the platform serves a submitted original on; see demo.material_original.
ORIGINAL_ROUTE = "/api/materials/originals/"
VERSION_SUFFIX = re.compile(r"-v\d+$")
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class IntakeUnavailable(RuntimeError):
    """The deployed information workflow could not be reached or did not finish."""


class IntakeRejected(IntakeUnavailable):
    """The workflow ran and refused the material: the document needs changing, not the service."""

    def __init__(self, run_id, reason):
        super().__init__(reason)
        self.run_id = run_id


def configured():
    """True when this deployment can run the ingest workflow itself."""
    return bool(os.getenv("DIFY_INGEST_WORKFLOW_KEY") and os.getenv("DIFY_CHAT_BASE_URL"))


def document_key(name):
    """A stable key for a submitted original, without a trailing version marker.

    ``guide-v2.md`` and ``guide.md`` are the same document at different versions, so the version
    suffix is dropped: the key identifies the material and the version field identifies the revision.
    """
    stem = VERSION_SUFFIX.sub("", re.sub(r"\.[^.]+$", "", name or "")).strip()
    key = re.sub(r"[^a-z0-9_-]+", "-", stem.lower()).strip("-_")
    if not key:
        # A name with no ASCII letters would collapse every such submission onto one key, so keep
        # them apart with a short digest of the name.
        key = "material-" + sha256(stem.encode()).hexdigest()[:12]
    return key[:64]


def default_source(db, account_id):
    """The registered source a submission is filed under when the teacher does not name one.

    The information Agent judges what the material is, but a ticket still belongs to a registered
    source. Use the source of the department the teacher may review, so the choice stays inside the
    teacher's own scope.
    """
    row = db.execute("""
        SELECT s.key FROM campus_sources s
        WHERE s.active AND s.kind NOT IN ('校园墙','匿名问卷','匿名反馈')
          AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                      AND (g.department='' OR g.department=s.department))
        ORDER BY (s.department = '') , s.department, s.key LIMIT 1
    """, (account_id,)).fetchone()
    return row[0] if row else ""


def next_version(day, used):
    """The date, plus a sequence number when that date is already taken for this document.

    The version defaults to the submission date. Submitting a second revision on the same day must
    not collide with the first, so the date is suffixed rather than replaced.
    """
    if day not in used:
        return day
    index = 2
    while f"{day}-{index}" in used:
        index += 1
    return f"{day}-{index}"


def refusal(error):
    """The reason the deployed workflow recorded, without its traceback."""
    for line in reversed(str(error or "").splitlines()):
        if line.startswith("ValueError:"):
            return line.partition(":")[2].strip()[:200]
    return "资料未通过信息 Agent 的校验，请核对正文与来源后重试。"


def run_workflow(intake):
    """Run the deployed 资料入库审核 workflow once and return its receipt."""
    payload = json.dumps({"inputs": {"intake": json.dumps(intake, ensure_ascii=False)},
                          "response_mode": "blocking", "user": "ssap-material-submit"},
                         ensure_ascii=False).encode()
    request = UrlRequest(
        os.getenv("DIFY_CHAT_BASE_URL", "").rstrip("/") + "/workflows/run", data=payload,
        headers={"Authorization": "Bearer " + os.getenv("DIFY_INGEST_WORKFLOW_KEY", ""),
                 "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with build_opener().open(request, timeout=RUN_TIMEOUT) as response:
            body = response.read(MAX_REPLY + 1)
    except HTTPError as error:
        error.close()
        raise IntakeUnavailable(f"资料整理服务返回 HTTP {error.code}") from None
    except (URLError, TimeoutError, OSError):
        raise IntakeUnavailable("资料整理服务连接失败或超时") from None
    if len(body) > MAX_REPLY:
        raise IntakeUnavailable("资料整理服务返回超过大小限制")
    try:
        result = json.loads(body)
        receipt = result["data"]
        run_id = result.get("workflow_run_id") or receipt["id"]
    except (ValueError, KeyError, TypeError):
        raise IntakeUnavailable("资料整理服务返回的数据格式不正确") from None
    if receipt.get("status") != "succeeded":
        # The workflow refuses material it cannot verify; surface the reason it recorded rather than
        # a generic service failure, so the teacher knows what to change.
        raise IntakeRejected(run_id, refusal(receipt.get("error")))
    outputs = receipt.get("outputs") or {}
    if not isinstance(outputs.get("ticket_id"), str) or type(outputs.get("created")) is not bool:
        raise IntakeUnavailable("资料整理服务返回的工单格式不正确")
    return outputs["ticket_id"], outputs["created"], run_id


def read_upload(upload):
    """The uploaded file's name, bytes and extracted text, within the platform's own limits."""
    filename = upload.filename or "material.txt"
    content = upload.file.read(MAX_FILE + 1)
    if not content:
        raise HTTPException(422, "上传的文件为空")
    if len(content) > MAX_FILE:
        raise HTTPException(422, "文件不能超过 8 MiB")
    try:
        text = extract(filename, content)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except Exception:
        raise HTTPException(422, "无法提取文件正文，请改用 Markdown、文本或 PDF") from None
    return filename, content, text


def read_text(name, text):
    """Text the teacher pasted, stored as a Markdown original."""
    text = (text or "").strip()
    if not text:
        raise HTTPException(422, "请粘贴资料正文")
    if len(text) > MAX_TEXT:
        raise HTTPException(422, f"正文不能超过 {MAX_TEXT} 字")
    return (name or "material.md").strip() or "material.md", text.encode(), text


def reachable(url):
    """The address the platform itself can open.

    A teacher gives a browser-facing URL, but this fetch runs inside the platform container, where
    127.0.0.1 is the container rather than the host. Rewrite a loopback host to the container-facing
    gateway the deployment records, so a local test page is readable from both places.
    """
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise HTTPException(422, "请提供可访问的 http(s) 资料网址")
    if parts.hostname in ("127.0.0.1", "localhost", "::1"):
        host = host_gateway()
        if host:
            netloc = f"{host}:{parts.port}" if parts.port else host
            url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    return url


def host_gateway():
    """The host's address as seen from this container, for a URL the teacher opened locally."""
    return os.getenv("SSAP_HOST_GATEWAY", "")


def read_url(url):
    """The text of a page the teacher named, fetched here so the platform holds the original.

    The fetch is limited to http(s) and a bounded reply, and the page is stored rather than
    re-read later, so the reviewed text stays the text a student can open.
    """
    from urllib.parse import urlsplit
    url = reachable(url)
    parts = urlsplit(url)
    try:
        with build_opener().open(UrlRequest(url, headers={"Accept": "text/*,application/json"}), timeout=15) as r:
            content = r.read(MAX_FILE + 1)
    except HTTPError as error:
        error.close()
        raise HTTPException(422, f"网址无法读取（HTTP {error.code}）") from None
    except (URLError, TimeoutError, OSError):
        raise HTTPException(422, "网址无法读取，请确认它能从当前环境打开") from None
    if not content or len(content) > MAX_FILE:
        raise HTTPException(422, "网址内容为空或超过 8 MiB")
    filename = os.path.basename(parts.path) or "index.md"
    if "." not in filename:
        filename += ".html"
    try:
        text = extract(filename, content)
    except Exception:
        text = content.decode("utf-8", "replace")
    return filename, content, (text or "").strip()[:MAX_TEXT]


def submit(db, account_id, *, source_id, version, document, origin, upload=None, text=None, url=None,
           version_explicit=False):
    """Store the submitted original, then open a review ticket through the real workflow."""
    if not configured():
        raise HTTPException(503, "未配置资料整理服务，请联系管理员完成 Dify 部署")
    if upload is not None:
        filename, content, body = read_upload(upload)
    elif url:
        filename, content, body = read_url(url)
    else:
        filename, content, body = read_text(document or "", text)
    if not (body or "").strip():
        raise HTTPException(422, "未能取得资料正文，请补充正文或改用其他提交方式")
    body = body.strip()[:MAX_TEXT]

    row = db.execute("""
        SELECT key, active FROM campus_sources
        WHERE key=%s AND active AND kind NOT IN ('校园墙','匿名问卷','匿名反馈')
    """, (source_id,)).fetchone()
    if not row:
        raise HTTPException(404, "资料来源不可用")
    source_id = row[0]
    # The key names the material, the version names the revision, so a resubmission of the same
    # document supersedes the earlier version instead of becoming a separate document.
    document = document or document_key(filename or url or "material")
    # The form suggests a version for a document the teacher names, but the suggestion can be stale
    # by the time the form is submitted. Take the next free one whenever the chosen version is taken
    # and the teacher did not type the version themselves; otherwise the platform answers 409 for a
    # submission the teacher had no way to predict.
    used = {row[0] for row in db.execute(
        "SELECT version FROM material_review_tickets WHERE document=%s"
        " UNION SELECT version FROM campus_versions WHERE document=%s", (document, document)).fetchall()}
    if version in used and not version_explicit:
        version = next_version(version, used)
    key = f"{document}-{secrets.token_hex(6)}"
    db.execute("""
        INSERT INTO material_originals(key, source_id, uploaded_by, filename, content)
        VALUES (%s,%s,%s,%s,%s)
    """, (key, source_id, account_id, filename, content))
    # The workflow calls back into the platform on its own connection, so the original must be
    # committed before the run: submit() looks it up to accept the link.
    db.commit()
    intake = {
        "source_id": source_id,
        "document": document,
        "version": version,
        # The original is served by the platform, so a student later opens exactly the text the
        # teacher reviewed. The information Agent reads it over the container-facing address, which
        # submit() accepts in place of the source's own homepage.
        "source_url": (os.getenv("SSAP_PLATFORM_URL") or origin).rstrip("/") + ORIGINAL_ROUTE + key,
        "document_text": body,
        "is_synthetic": False,
    }
    try:
        ticket_id, created, run_id = run_workflow(intake)
    except IntakeRejected as rejection:
        logger.info("资料提交被信息 Agent 退回，Dify 运行 %s：%s", rejection.run_id, rejection)
        raise HTTPException(422, str(rejection)) from None
    except IntakeUnavailable as error:
        logger.warning("资料提交提单失败：%s", error)
        raise HTTPException(503, f"智能体整理未完成：{error}") from None
    db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('material-submit', %s, %s)",
               (f"{document}:{version}", str(account_id)))
    return {"ticket_id": ticket_id, "created": created, "run_id": run_id, "document": document,
            "version": version, "original_key": key, "characters": len(body)}
