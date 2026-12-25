"""Hand material a teacher submits in 工作资料库 to the deployed information Agent.

The platform stays authoritative for who may submit, what the original text is and which version this
is; the information Agent decides what the material is — its source, category, department and scope —
and the teacher can correct any of that in the review ticket. The workflow opens a review ticket and
a teacher decides it, so a teacher never needs the Studio. The one exception is a page the directory
collector read: the platform decides its ticket itself on the Agent's judgement
(campus_material_review.suggestion), and the teacher never sees it in the queue.
"""
import asyncio
import json
import logging
import os
import re
import secrets
from time import monotonic
from hashlib import sha256
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag
from urllib.request import Request as UrlRequest, build_opener

from fastapi import HTTPException
import httpx

import campus.crawler as campus_crawler
import campus.dify as campus_dify
import campus.material_review as review
from campus.version_governance import SENSITIVE, comparison, scan, ticket_decision
from campus.version_payload import ticket_payload

from campus.files import MAX_FILE, MAX_TEXT, OMISSION, extract
from campus.attachments import read as read_attachment

MAX_URL_BYTES = 8 * 1024 * 1024

logger = logging.getLogger(__name__)
MAX_REPLY = 12 * 1024 * 1024
# What one information run may read. The workflow takes the material as one paragraph variable
# capped at 62,000 characters on Dify's side, so a longer text reaches the Agent as its start.
# The platform keeps the whole text with the original (material_originals.body_text) and hands it
# back at the workflow's two callbacks: a long document is filed whole, not cut to what fits.
WORKFLOW_INPUT = 60000
# The run also reads the last part of a long text, so a change at its end is still a new version.
WORKFLOW_TAIL = 4000
RUN_TIMEOUT = 110
STOP_TIMEOUT = 4
WORKFLOW_USER = "ssap-material-submit"
# Route the platform serves a submitted original on; see demo.material_original.
ORIGINAL_ROUTE = "/api/materials/originals/"
VERSION_SUFFIX = re.compile(r"(?:[-_\s]v\s*\d+|[（(]v\s*\d+[）)]|第\s*\d+\s*版)$", re.I)
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class IntakeUnavailable(RuntimeError):
    """The deployed information workflow could not be reached or failed operationally."""


class IntakeRejected(RuntimeError):
    def __init__(self, code, reason, run_id):
        super().__init__(reason)
        self.code = code
        self.run_id = run_id


class IntakeTimedOut(RuntimeError):
    def __init__(self, run_id, metrics):
        super().__init__("资料整理运行超时")
        self.run_id = run_id
        self.metrics = metrics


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


def automatic_document(source_id, filename, body, url, uploaded):
    if url:
        kind, identity = "web", urldefrag(url).url
    elif uploaded:
        kind = "file"
        identity = VERSION_SUFFIX.sub("", os.path.splitext(filename)[0]).strip().casefold()
    else:
        kind = "text"
        identity = body.splitlines()[0].strip("# *")
        if len(identity) < 4 or len(identity) > 120:
            identity = body
    return kind + "-" + sha256((source_id + "\n" + identity).encode()).hexdigest()[:24]


def default_source(db, account_id, *, department=None):
    """The registered source a submission is filed under when the teacher does not name one.

    The information Agent judges what the material is, but a ticket still belongs to a registered
    source. Use the source of the department the teacher may review, so the choice stays inside the
    teacher's own scope.
    """
    row = db.execute("""
        SELECT s.key FROM campus_sources s
        WHERE s.active AND s.kind NOT IN ('校园墙','匿名问卷','匿名反馈')
          AND (%s::text IS NULL OR s.department IN ('',%s))
          AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                      AND (s.department='' OR g.department='' OR g.department=s.department))
        ORDER BY (s.department = '') , s.department, s.key LIMIT 1
    """, (department, department, account_id)).fetchone()
    return row[0] if row else ""


def site_source(db, account_id, url):
    """The registered source a URL submission is filed under when the teacher left the choice blank.

    The information Agent judges the material, but a ticket still belongs to a registered source. When
    the teacher's scope holds none, register the site itself, so submitting a page or collecting a
    directory needs no manual registration first. The teacher's review department keeps the tickets
    inside their own scope. Returns '' for an address that does not name a public site.
    """
    from urllib.parse import urlsplit
    source = default_source(db, account_id)
    if source:
        return source
    parts = urlsplit(url)
    try:
        host = (parts.hostname or "").encode("idna").decode().lower()
    except UnicodeError:
        return ""
    if (parts.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host)
            or re.fullmatch(r"[0-9.]+", host)):
        return ""
    grants = [row[0] for row in db.execute(
        "SELECT department FROM material_review_grants WHERE account_id=%s ORDER BY department",
        (account_id,)).fetchall()]
    if not grants:
        raise HTTPException(403, "当前账号没有资料审核权限")
    key = "web-" + re.sub(r"[^a-z0-9_-]+", "-", host)[:60]
    port = parts.port if parts.port and parts.port != (443 if parts.scheme == "https" else 80) else None
    homepage = f"{parts.scheme}://{host}{':' + str(port) if port else ''}/"
    # An empty department is a grant for every department.
    department = next((item for item in grants if item), "")
    registered = db.execute("""
        INSERT INTO campus_sources(key, name, kind, owner, homepage, department, cadence)
        VALUES (%s,%s,'官方数据',%s,%s,%s,'按需更新') ON CONFLICT (key) DO NOTHING RETURNING key
    """, (key, host, host, homepage, department)).fetchone()
    if registered:
        db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('register-source', %s, %s)",
                   (key, str(account_id)))
        return key
    # The site is registered already, under a source this teacher may not use.
    if not db.execute("""
        SELECT 1 FROM campus_sources s WHERE s.key=%s AND s.active
          AND s.kind NOT IN ('校园墙','匿名问卷','匿名反馈')
          AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                      AND (s.department='' OR g.department='' OR g.department=s.department))
    """, (key, account_id)).fetchone():
        raise HTTPException(403, "该网站已登记的来源不可用或不在您的审核范围内，请选择有权限的资料来源")
    return key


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


def failure(error, run_id, metrics):
    message = str(error or "")
    lower = message.lower()
    if any(term in lower for term in ("timeout", "timed out", "max execution time", "maximum execution time",
                                      "time limit", "执行超时", "execution exceeded")):
        raise IntakeTimedOut(run_id, dict(metrics, timed_out=True))
    for code in ("duplicate_material", "material_rejected"):
        if code + ":" in message:
            raise IntakeRejected(code, message.rsplit(code + ":", 1)[1].splitlines()[0].strip()[:200], run_id)
    raise IntakeUnavailable("资料整理服务未能完成工作流")


def record_agent(metrics, event):
    data = event.get("data") or {}
    if event.get("event") != "node_finished" or data.get("node_id") != "ssap_material_information":
        return
    metadata = data.get("metadata") or data.get("execution_metadata") or {}
    log = metadata.get("agent_log") or metadata.get("AGENT_LOG") or {}
    backend = log.get("agent_backend") or metadata.get("agent_backend") or {}
    usage = backend.get("usage") or {}
    error = str(data.get("error") or backend.get("error") or "").lower()
    metrics.update(rounds=usage.get("model_rounds"), llm_calls=usage.get("llm_calls"),
                   limit_reached=any(term in error for term in ("request_limit", "request limit", "iteration limit",
                                                                "max iterations", "usage limit")),
                   timed_out="configured limit" in error and "seconds" in error)


class WallWorkflowError(IntakeUnavailable):
    """Only a safe category and run identifier may leave the workflow client."""

    def __init__(self, category, run_id):
        super().__init__(category)
        self.category = category
        self.run_id = run_id


def wall_failure(message, run_id):
    detail = str(message or "").lower()
    for category, patterns in (
        ("credentials", ("unauthorized", "api key required", "invalid api key", "forbidden", "401 unauthorized")),
        ("limit", ("request_limit", "request limit", "usage limit", "iteration limit")),
        ("busy", ("503", "429", "too busy", "rate limit")),
        ("timeout", ("timeout", "timed out", "time limit", "configured limit", "执行超时")),
    ):
        if any(term in detail for term in patterns):
            raise WallWorkflowError(category, run_id)
    raise WallWorkflowError("workflow", run_id)


def wall_proposal(receipt, run_id, node_error):
    if receipt.get("status") != "succeeded" or node_error:
        wall_failure(node_error or receipt.get("error"), run_id)
    proposal = (receipt.get("outputs") or {}).get("proposal")
    if not run_id or not isinstance(proposal, str) or not proposal or len(proposal) > 10000:
        raise WallWorkflowError("format", run_id)
    try:
        return json.loads(proposal), run_id
    except json.JSONDecodeError as exc:
        raise WallWorkflowError("format", run_id) from exc


def run_workflow(intake, *, service_url=None, api_key=None, schema_only=False, wall=False):
    return asyncio.run(stream_workflow(intake, service_url=service_url, api_key=api_key, schema_only=schema_only, wall=wall))


async def stream_workflow(intake, *, service_url=None, api_key=None, schema_only=False, wall=False):
    """Use an elapsed-time deadline, collect real Agent telemetry and stop abandoned work."""
    base = (service_url or os.getenv("DIFY_CHAT_BASE_URL", "")).rstrip("/")
    headers = {"Authorization": "Bearer " + (api_key or os.getenv("DIFY_INGEST_WORKFLOW_KEY", ""))}
    input_key = "schema" if schema_only or wall else "intake"
    deadline = 25 if schema_only and isinstance(intake, dict) and intake.get("task") == "route" else RUN_TIMEOUT
    node_error = None
    if wall:
        deadline = {"posts": 150, "taxonomy": 150, "evidence": 150, "report": 300,
                    "questions": 150}[intake["phase"]]
    payload = {"inputs": {input_key: json.dumps(intake, ensure_ascii=False)}, "response_mode": "streaming",
               "user": WORKFLOW_USER}
    started = monotonic()
    task_id, run_id, total = "", "", 0
    metrics = {}
    async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(deadline, connect=5),
                                 trust_env=False) as client:
        try:
            async with asyncio.timeout(deadline):
                async with client.stream("POST", base + "/workflows/run", json=payload,
                                         headers={"Accept": "text/event-stream"}) as response:
                    if response.status_code in (408, 504):
                        raise IntakeTimedOut(run_id, {"timed_out": True, "elapsed_seconds": monotonic() - started})
                    if wall and response.status_code in (401, 403, 404):
                        raise WallWorkflowError("credentials", run_id)
                    if wall and response.status_code in (429, 503):
                        raise WallWorkflowError("busy", run_id)
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        total += len(line.encode("utf-8"))
                        if total > MAX_REPLY:
                            raise IntakeUnavailable("资料整理服务返回超过大小限制")
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        task_id = event.get("task_id") or task_id
                        run_id = event.get("workflow_run_id") or run_id
                        if wall and event.get("event") == "node_finished":
                            data = event.get("data") or {}
                            if data.get("status") in ("failed", "exception", "stopped"):
                                node_error = data.get("error") or node_error or "node failed"
                        record_agent(metrics, event)
                        if event.get("event") == "error":
                            if wall:
                                wall_failure(node_error or event.get("message") or event.get("error"), run_id)
                            failure(event.get("message") or event.get("error"), run_id, metrics)
                        if event.get("event") != "workflow_finished":
                            continue
                        receipt = event.get("data") or {}
                        run_id = run_id or receipt.get("id") or ""
                        metrics["elapsed_seconds"] = monotonic() - started
                        if wall:
                            return wall_proposal(receipt, run_id, node_error)
                        if receipt.get("status") not in ("succeeded", "partial-succeeded", "partial_succeeded"):
                            failure(receipt.get("error"), run_id, metrics)
                        outputs = receipt.get("outputs") or {}
                        if schema_only:
                            proposal = outputs.get("proposal")
                            if not isinstance(proposal, str) or not proposal or len(proposal) > 10000 or not run_id:
                                raise IntakeUnavailable("表格 Agent 未返回可核对的映射")
                            return json.loads(proposal), run_id
                        if outputs.get("code") in ("duplicate_material", "material_rejected"):
                            raise IntakeRejected(outputs["code"], str(outputs.get("message") or "资料未通过检查"), run_id)
                        if not str(outputs.get("ticket_id", "")).isdigit() or type(outputs.get("created")) is not bool:
                            raise IntakeUnavailable("资料整理服务返回的工单格式不正确")
                        return outputs["ticket_id"], outputs["created"], run_id, review.RunMetrics.model_validate(metrics)
                    if wall:
                        raise WallWorkflowError("connection", run_id)
                    raise IntakeUnavailable("资料整理服务提前关闭了响应")
        except (TimeoutError, httpx.ReadTimeout) as error:
            if task_id:
                try:
                    response = await client.post(base + f"/workflows/tasks/{task_id}/stop",
                                                 json={"user": WORKFLOW_USER}, timeout=STOP_TIMEOUT)
                    response.raise_for_status()
                except httpx.HTTPError:
                    logger.warning("Dify 未确认停止资料整理运行 %s", run_id)
            raise IntakeTimedOut(run_id, dict(metrics, timed_out=True, elapsed_seconds=monotonic() - started)) from error
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            if wall:
                raise WallWorkflowError("connection" if isinstance(error, httpx.HTTPError) else "format", run_id) from error
            raise IntakeUnavailable("资料整理服务连接失败或返回格式无效") from error


def mask_personal(body):
    """Bare phone and identity numbers on a page read from a public site (2026-12-17: more than
    200 tender notices were refused for a contact number). The page stays filable and the number
    does not: enough is kept to see that there was one. A field that names a person (姓名：…,
    学号：…) is left as it is; personal information no longer blocks a page (2026-12-19)."""
    phones = identities = 0

    def phone(match):
        nonlocal phones
        phones += 1
        return match[0][:3] + "****" + match[0][7:]

    def identity(match):
        nonlocal identities
        identities += 1
        return match[0][:3] + "*" * (len(match[0]) - 5) + match[0][-2:]

    body = SENSITIVE["个人手机号码"].sub(phone, body)
    return SENSITIVE["身份证号码"].sub(identity, body), phones, identities


def workflow_text(text, part):
    """``text`` as one information run reads it: whole when it fits, else its start and its end with
    an omission mark between. ``part`` is the rest of the intake, which counts towards the limit."""
    if len(json.dumps(dict(part, document_text=text), ensure_ascii=False)) <= WORKFLOW_INPUT:
        return text
    tail = text[-WORKFLOW_TAIL:]
    low, high = 0, max(len(text) - WORKFLOW_TAIL - len(OMISSION), 1)
    while low < high:
        middle = (low + high + 1) // 2
        if len(json.dumps(dict(part, document_text=text[:middle] + OMISSION + tail), ensure_ascii=False)) <= WORKFLOW_INPUT:
            low = middle
        else:
            high = middle - 1
    end = text.rfind("\n", 0, low)
    head = text[:end if end > low * 0.8 else low]
    return head + OMISSION + tail


def workflow_intake(intake):
    """The intake of one information run: the same material, with a long text read in part."""
    part = {key: value for key, value in intake.items() if key != "document_text"}
    text = workflow_text(intake["document_text"], dict(part, document_length=len(intake["document_text"]),
                                                        document_truncated=True))
    if text == intake["document_text"]:
        return intake
    return dict(part, document_text=text, document_length=len(intake["document_text"]), document_truncated=True)


def read_upload(upload, ocr_pages=30, volumes=False):
    """The uploaded file's name, bytes and extracted text, within the platform's own limits.

    ``ocr_pages`` is how many scanned pages may be read by OCR: few while a teacher waits for the
    request, as many as the file has when the collector reads it. With ``volumes`` a text longer
    than one material may hold is returned as a list of volumes instead of being refused; the
    collector files them one by one (campus_tasks.file_volumes).
    """
    filename = upload.filename or "material.txt"
    content = upload.file.read(MAX_FILE + 1)
    if not content:
        raise HTTPException(422, "上传的文件为空")
    if len(content) > MAX_FILE:
        raise HTTPException(413, f"文件不能超过 {MAX_FILE // 1024 // 1024} MiB")
    try:
        text, kind = read_attachment(filename, content, ocr_pages, volumes)
        if kind == "ocr":
            text = "图片文字识别，请审核核对原件。\n" + text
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


def read_url(url, *, attachments=None):
    """The text of a page the teacher named, fetched here so the platform holds the original.

    The fetch is limited to http(s) and a bounded reply, and the page is stored rather than
    re-read later, so the reviewed text stays the text a student can open.
    """
    from urllib.parse import urlsplit
    url = reachable(url)
    parts = urlsplit(url)
    try:
        with build_opener().open(UrlRequest(url, headers={"Accept": "text/*,application/json"}), timeout=15) as r:
            content = r.read(MAX_URL_BYTES + 1)
            media_type = r.headers.get_content_type()
            final = r.geturl()
    except HTTPError as error:
        error.close()
        if error.code == 401:
            raise campus_crawler.AuthenticationRequired("该网站要求登录") from None
        raise HTTPException(422, f"网址无法读取（HTTP {error.code}）") from None
    except (URLError, TimeoutError, OSError):
        raise HTTPException(422, "网址无法读取，请确认它能从当前环境打开") from None
    if urlsplit(final).hostname == "authserver.cufe.edu.cn":
        raise campus_crawler.AuthenticationRequired("需要学校身份认证")
    if not content or len(content) > MAX_URL_BYTES:
        raise HTTPException(422, "网址内容为空或超过 8 MiB")
    filename = os.path.basename(parts.path) or "index.md"
    if "." not in filename:
        filename += ".html"
    if media_type in ("text/html", "application/xhtml+xml"):
        try:
            _, title, text, _ = campus_crawler.extract(content, final, final,
                attachments=attachments if attachments is not None and urlsplit(final).netloc == parts.netloc
                and urlsplit(final).scheme == parts.scheme else None)
        except campus_crawler.AuthenticationRequired:
            raise
        except ValueError as error:
            raise HTTPException(422, "网页正文解析失败") from error
        if attachments and text.strip(' 。.！!\n') in ('', '详见附件', '见附件', '请见附件', '请下载附件'):
            return filename, content, ""
        if not text:
            raise HTTPException(422, "未取得网页正文，请指定文章详情页或使用目录采集")
        text = title + "\n" + text
    elif media_type == "text/plain":
        text = content.decode("utf-8-sig")
    else:
        try:
            text = extract(filename, content, ocr_pages=30)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    return filename, content, (text or "").strip()[:MAX_TEXT]


def match_upload(db, content, *, workbook=False, session_lock=False):
    # Standard file intake commits before calling Dify. Its request connection
    # closes on exit, releasing the session lock even on workflow failure.
    digest = sha256(content).hexdigest()
    lock = "pg_advisory_lock" if session_lock else "pg_advisory_xact_lock"
    db.execute(f"SELECT {lock}(hashtextextended(%s, 723))", (digest,))
    row = db.execute("SELECT * FROM ssap_match_upload(%s,%s)", (content, workbook)).fetchone()
    if row:
        return dict(ticket_id=str(row[0]), document=row[1], version=row[2], created=False,
                    shared=True, suggestion="已复用相同文件，本学院教师可查看原件")


def submit(db, account_id, *, source_id, version, document, origin, upload=None, text=None, url=None,
           version_explicit=False, collected=False, original=None, background=False):
    """Store the submitted original, then open a review ticket through the real workflow.

    ``collected`` marks a page the directory collector read from a public site. Only such a page is
    approved without a reviewer; what a teacher hands in still gets one.
    """
    if original is not None:
        filename, content, body = original
    elif upload is not None:
        filename, content, body = read_upload(upload)
    elif url:
        filename, content, body = read_url(url)
    else:
        filename, content, body = read_text(document or "", text)
    if not (body or "").strip():
        raise HTTPException(422, "未能取得资料正文，请补充正文或改用其他提交方式")
    body = body.strip()[:MAX_TEXT]
    notes = []
    if collected:
        body, phones, identities = mask_personal(body)
        if phones or identities:
            notes.append("已遮蔽正文中的" + "和".join(name for name, count in (("手机号", phones), ("证件号", identities)) if count)
                         + f"共 {phones + identities} 处")
    # The same readability check the workflow makes, on the whole text and before a run is started:
    # a long material reaches the Agent only in part, and a refused one costs no run. Personal
    # information in the text is not a reason to refuse a material (2026-12-19, the owner).
    _, unreadable = scan(body)
    if unreadable:
        raise review.intake_error(422, "material_rejected", unreadable, "请按提示修改资料")
    if not collected and not background:
        duplicate = match_upload(db, content, session_lock=True)
        if duplicate:
            return duplicate
    if not configured():
        raise review.intake_error(503, "service_unreachable", "未配置资料整理服务", "请联系管理员")

    row = db.execute("""
        SELECT key, active FROM campus_sources
        WHERE key=%s AND active AND kind NOT IN ('校园墙','匿名问卷','匿名反馈')
    """, (source_id,)).fetchone()
    if not row:
        raise HTTPException(404, "资料来源不可用")
    source_id = row[0]
    # The key names the material, the version names the revision, so a resubmission of the same
    # document supersedes the earlier version instead of becoming a separate document.
    if not document:
        # Keep existing file lineages. New keys distinguish sources and preserve Chinese names.
        legacy = document_key(filename)
        existing = upload is not None and db.execute("""
            SELECT 1 FROM campus_documents WHERE key=%s AND source=%s
            UNION ALL SELECT 1 FROM material_review_tickets WHERE document=%s AND source_id=%s LIMIT 1
        """, (legacy, source_id, legacy, source_id)).fetchone()
        document = legacy if existing else automatic_document(source_id, filename, body, url, upload is not None)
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
        INSERT INTO material_originals(key, source_id, uploaded_by, filename, content, submitted_url,
                                       upload_department, manual_upload, body_text)
        VALUES (%s,%s,%s,%s,%s,%s,ssap_principal()->>'department',%s,%s)
    """, (key, source_id, account_id, filename, content, url or None, not collected and not background, body))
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
    intake = workflow_intake(intake)
    if intake.get("document_truncated"):
        notes.append(f"正文共 {intake['document_length']:,} 字，超过信息整理单次读取的长度，摘要、字段和差异按开头和结尾部分整理")

    def file():
        """Run the information workflow once: its ticket, whether this run created it, its run and metrics."""
        nonlocal timed_out
        try:
            return run_workflow(intake)
        except IntakeRejected as rejection:
            logger.info("资料提交被信息 Agent 退回，Dify 运行 %s，类别 %s", rejection.run_id, rejection.code)
            duplicate = rejection.code == "duplicate_material"
            raise review.intake_error(409 if duplicate else 422, rejection.code, str(rejection),
                                      "请查看已有版本" if duplicate else "请按提示修改资料") from None
        except IntakeTimedOut as timeout:
            timed_out = True
            run = timeout.run_id or f"timeout:{key}"
            measured = review.RunMetrics.model_validate(timeout.metrics)
            source = review.registered_source(db, source_id, {"*"})
            lookup = review.lookup_versions(db, source_id, document, source, body=body)
            whole = dict(intake, document_text=body)   # the run read a part; the ticket holds the whole text
            evidence = comparison(whole, lookup)
            submission = review.Submission.model_validate(ticket_payload(
                whole, ticket_decision(evidence, lookup["today"]), {}, run,
                failure="信息 Agent 运行超时，请核对并补充资料字段",
            ))
            receipt = review.submit(db, submission, {"*"})
            return receipt["ticket_id"], receipt["created"], run, measured
        except IntakeUnavailable as error:
            logger.warning("资料提交提单失败：%s", error)
            raise review.intake_error(503, "service_unreachable", str(error), "请联系管理员") from None

    timed_out = False
    for attempt in (1, 2):
        timed_out = False
        ticket_id, created, run_id, metrics = file()
        ticket = review.record_runtime(db, ticket_id, source_id, document, version, run_id, metrics)
        if not ticket:
            ticket = db.execute("""
                SELECT extraction_ok FROM material_review_tickets WHERE id=%s AND source_id=%s AND document=%s AND version=%s
            """, (ticket_id, source_id, document, version)).fetchone()
        if not ticket:
            raise review.intake_error(503, "service_unreachable", "无法核对工单回执", "请联系管理员")
        # A run that was interrupted leaves a ticket with nothing judged in it. Read the page once
        # more rather than leave it for a person. The interrupted ticket goes first: the workflow
        # would meet it again and take the page for a duplicate of itself.
        if attempt == 1 and created and review.interrupted_ticket(db, ticket_id):
            logger.info("资料整理中断，重新整理一次：%s", document)
            review.discard(db, ticket_id)
            db.commit()
            continue
        break
    for note in notes:
        review.flag(db, ticket_id, note)
    db.commit()
    if timed_out or metrics.timed_out:
        raise HTTPException(504, {"code": "workflow_timeout", "message": "资料整理运行超时，已保留审核工单",
                                  "suggestion": "请打开工单核对并补充资料。需要重新整理时可稍后重试。",
                                  "ticket_id": ticket_id})
    db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('material-submit', %s, %s)",
               (f"{document}:{version}", str(account_id)))
    settled = None
    if collected:
        # A failure in the decision must not lose the ticket or stop the collection: the savepoint
        # undoes its half, and the ticket waits in the queue for a person.
        try:
            with db.transaction():
                settled = review.settle_automatically(db, ticket_id, account_id, campus_dify.configuration())
        except Exception:  # noqa: BLE001 - logged with its trace; the ticket stays pending
            logger.exception("工单 %s 自动处理时出错，保留待审核", ticket_id)
            settled = None
    outcome = settled[0] if settled else None
    return {"ticket_id": ticket_id, "created": created, "run_id": run_id, "document": document,
            "version": version, "original_key": key, "characters": len(body),
            "decision": outcome, "reason": settled[1] if settled else None,
            "approved": outcome == "approved", "rejected": outcome == "rejected",
            "code": "auto_approved" if outcome == "approved" else "accepted" if ticket[0] else "extraction_incomplete",
            "suggestion": "" if outcome == "approved" or ticket[0] else "请打开工单核对并手动补充资料。"}
