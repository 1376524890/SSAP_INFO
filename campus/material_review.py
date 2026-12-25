"""Create, authorize and decide platform-owned material review tickets."""
from datetime import date
from hashlib import sha256
import logging
import os
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, ValidationError

import campus.files as campus_files
from campus.dify import review_index_category
import campus.operations as operations
import campus.freshness as campus_freshness
from campus.version_governance import shingles, similarity, comparison, normalize
from campus.files import OMISSION
from campus.version_payload import WORK_INFORMATION, work_information
from campus.store import today

logger = logging.getLogger(__name__)

MAX_ID = 2**63 - 1
DecisionName = Literal["approved", "needs_edit", "rejected"]
Status = Literal["pending", "approved", "needs_edit", "rejected", "all"]
CATEGORIES = Literal["政策", "办事指引", "活动", "就业实习", "工作资料", "官方入口", "新闻", "学工数据", "通用知识", "学生信息"]

# Route the platform serves an uploaded original on; see demo.material_original.
UPLOADED_ORIGINAL_ROUTE = "/api/materials/originals/"


Relation = Literal["new_material", "new_version", "duplicate", "supersede_pending"]
Confidence = Literal["high", "medium", "low"]


class RunMetrics(BaseModel):
    rounds: int | None = Field(default=None, ge=0)
    llm_calls: int | None = Field(default=None, ge=0)
    elapsed_seconds: float | None = Field(default=None, ge=0)
    limit_reached: bool = False
    timed_out: bool = False


class Submission(BaseModel):
    usefulness: Literal["temporary", "durable", "uncertain"] = "uncertain"
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, max_length=64)
    document: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    version: str = Field(min_length=1, max_length=60)
    run_id: str = Field(min_length=1, max_length=128)
    source_url: HttpUrl
    document_text: str = Field(min_length=1, max_length=campus_files.MAX_TEXT)
    title: str = Field(min_length=1, max_length=180)
    category: CATEGORIES
    audience: Literal["student", "teacher", "all"]
    position: str = Field(default="", max_length=120)
    effective_on: date
    expires_on: date | None = None
    activity_at: AwareDatetime | None = None
    activity_end_at: AwareDatetime | None = None
    location: str | None = Field(default=None, max_length=300)
    summary: str = Field(max_length=400)
    search_summary: str = Field(max_length=400)
    keywords: list[str] = Field(min_length=1, max_length=20)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    entities: list[dict[str, str]] = Field(default_factory=list, max_length=40)
    extraction_confidence: Literal["high", "medium", "low"]
    quality_flags: list[str] = Field(default_factory=list, max_length=40)
    source_verification: str = Field(min_length=1, max_length=400)
    extraction_notes: str = Field(default="", max_length=1000)
    is_synthetic: bool = False
    extraction_ok: bool = True
    relation: Relation | None = None
    relation_confidence: Confidence | None = None
    relation_reason: str = Field(default="", max_length=1000)
    compared_with: str | None = None
    comparison_base_id: str | None = None
    effective_conflict: dict | None = None
    changes: list[dict[str, str]] | None = None
    relevance: Literal["core", "related", "off_topic", ""] = ""


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publication_scope: Literal["school", "college"] | None = None
    expected_revision: int = Field(ge=1, le=2**31 - 1, strict=True)
    decision: DecisionName
    reviewer_note: str = Field(default="", max_length=2000)
    publication_mode: Literal["immediate", "scheduled"] = "immediate"
    relation: Literal["new_material", "new_version", "supersede_pending"] | None = None
    corrected_document: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    effective_on: date | None = None
    category: CATEGORIES | None = None
    audience: Literal["student", "teacher", "all"] | None = None
    activity_at: AwareDatetime | None = None
    location: str | None = Field(default=None, max_length=300)
    title: str | None = Field(default=None, min_length=1, max_length=180)
    search_summary: str | None = Field(default=None, max_length=400)
    keywords: list[str] | None = Field(default=None, min_length=1, max_length=20)
    confirm_incomplete: bool = False
    expected_current_version: str | None = None


def registered_source(db, source_id, scopes, *, lock=False):
    source = db.execute(
        "SELECT name, kind, owner, homepage, department, active FROM campus_sources WHERE key=%s"
        + (" FOR SHARE" if lock else ""), (source_id,),
    ).fetchone()
    if (not source or not source[5] or source[1] in ("校园墙", "匿名反馈", "匿名问卷")
            or ("*" not in scopes and source[4] not in scopes)):
        raise HTTPException(404, "来源不可用")
    return source


class LineageRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=64)
    document: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    version: str = Field(min_length=1, max_length=60)
    position: str = Field(default="", max_length=120)
    # The run sends the start and the end of a long text, up to what fits its input (about 59,000 characters).
    document_text: str = Field(min_length=1, max_length=campus_files.MAX_TEXT)
    # The information run reads a long text in part; these tell which stored original and how.
    source_url: str = Field(default="", max_length=400)
    document_truncated: bool = False


def stored_text(db, source_id, source_url):
    """The whole text kept with an original the platform serves itself, or None."""
    if not str(source_url or "").startswith(tuple(
            scheme + "://" for scheme in ("http", "https"))) or UPLOADED_ORIGINAL_ROUTE not in str(source_url):
        return None
    key = urlsplit(str(source_url)).path.rsplit("/", 1)[-1]
    row = db.execute("SELECT body_text FROM ssap_upload_scope WHERE key=%s AND source_id=%s",
                     (key, source_id)).fetchone()
    return row[0] if row and row[0] else None


def lineage_for_run(db, source_id, document, source, item):
    """What the workflow's comparison step is told about a material's earlier versions.

    A long material reaches the run only in part. Candidates are found and scored against the whole
    text, and the bodies the run sees are cut to the same length, so an unchanged material still
    compares as unchanged."""
    whole = stored_text(db, source_id, item.source_url) or item.document_text
    lookup = lookup_versions(db, source_id, document, source, position=item.position, body=whole)
    if getattr(item, "document_truncated", False) and OMISSION in item.document_text:
        head, _, tail = item.document_text.partition(OMISSION)

        def as_run_read(body):
            body = body or ""
            return body[:len(head)] + OMISSION + body[-len(tail):] if len(body) > len(head) + len(tail) else body

        for name in ("lineage", "candidates"):
            lookup[name] = [dict(row, body=as_run_read(row["body"])) for row in lookup[name]]
        lookup["truncated"] = True
    return lookup


def matching_documents(db, source_id, document, position, body, threshold):
    if not body:
        return [], 0
    normalized = normalize(body)
    # One shingle set for the submitted text, however many versions it is compared with.
    left = shingles(normalized) if len(normalized) > 256 else None
    candidates, match_count = [], 0
    with db.cursor(name="material_similarity_candidates", row_factory=dict_row) as query:
        query.execute("""
            SELECT v.id::text AS version_id, v.document, v.version, v.title, v.state,
                   v.effective_on::text, v.expires_on::text, v.body, v.location, v.position
            FROM campus_versions v JOIN campus_documents d ON d.key=v.document
            WHERE d.source=%s AND v.document<>%s AND v.position=%s AND v.state='published'
            UNION ALL
            SELECT 'ticket:' || id, document, version, material->>'title', status,
                   material->>'effective_on', material->>'expires_on', material->>'body',
                   material->>'location', material->>'position'
            FROM material_review_tickets WHERE source_id=%s AND document<>%s
              AND material->>'position'=%s AND status='pending'
            ORDER BY version_id DESC
        """, (source_id, document, position, source_id, document, position))
        for row in query:
            score = similarity(normalized, normalize(row["body"]), known=left)
            if score < threshold:
                continue
            match_count += 1
            candidates.append((score, row))
            candidates.sort(key=lambda candidate: candidate[0], reverse=True)
            del candidates[12:]
    return [row for _, row in candidates], match_count


def lookup_versions(db, source_id, document, source, *, position="", body=""):
    name, kind, owner, homepage, department, active = source
    with db.cursor(row_factory=dict_row) as query:
        versions = query.execute("""
            SELECT v.id::text AS version_id, v.document, v.version, v.title,
                   CASE WHEN t.publication_mode='scheduled' AND v.state='pending'
                        THEN 'scheduled' ELSE v.state END AS state,
                   v.effective_on::text, v.expires_on::text, v.body, v.location, v.position
            FROM campus_versions v JOIN campus_documents d ON d.key=v.document
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            WHERE d.source=%s AND v.document=%s AND v.position=%s
            ORDER BY (v.state='published') DESC, v.id DESC
        """, (source_id, document, position)).fetchall()
        pending = query.execute("""
            SELECT 'ticket:' || id AS version_id, document, version, material->>'title' AS title,
                   status AS state, material->>'effective_on' AS effective_on, material->>'expires_on' AS expires_on,
                   material->>'body' AS body, material->>'position' AS position, material->>'location' AS location
            FROM material_review_tickets
            WHERE source_id=%s AND document=%s AND status='pending' AND material->>'position'=%s
            ORDER BY id DESC
        """, (source_id, document, position)).fetchall()
    duplicate_threshold = float(os.getenv("SSAP_MATERIAL_DUPLICATE_SIMILARITY", "0.98"))
    relation_threshold = float(os.getenv("SSAP_MATERIAL_RELATED_SIMILARITY", "0.7"))
    if not 0 < relation_threshold <= duplicate_threshold <= 1:
        raise ValueError("资料相似度阈值配置无效")
    candidates, matching_count = matching_documents(db, source_id, document, position, body, relation_threshold)
    return {
        "source": dict(name=name, kind=kind, owner=owner, homepage=homepage, department=department, active=active),
        "lineage": versions + pending, "candidates": candidates, "matching_count": matching_count,
        "first_record": not (versions or pending), "lineage_status": "已有版本" if versions or pending else "首次收录",
        "today": today().isoformat(),
        "duplicate_similarity": duplicate_threshold, "related_similarity": relation_threshold,
    }


def intake_error(status, code, message, suggestion):
    return HTTPException(status, {"code": code, "message": message, "suggestion": suggestion})


def check_origin(request: Request):
    origin = request.headers.get("origin")
    if origin != str(request.base_url).rstrip("/") or request.headers.get("sec-fetch-site") not in (None, "same-origin"):
        raise HTTPException(403, "审核请求必须来自智绘学工页面")


def submit(db, item, scopes):
    # The run read the start of a long text; the material is filed whole, from the platform's own copy.
    whole = stored_text(db, item.source_id, str(item.source_url))
    if whole and whole != item.document_text:
        item = item.model_copy(update={"document_text": whole})
    # Serialize submissions and approvals for the same document, including its first version.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (item.document,))
    source = registered_source(db, item.source_id, scopes, lock=True)
    name, _, owner, homepage, department, _ = source
    origin = urlsplit(homepage)
    supplied = urlsplit(str(item.source_url))
    # An original uploaded through 工作资料库 is stored and served by the platform, so its host is
    # the platform's own. It is still the authoritative text, so accept that one route and keep
    # rejecting every other link outside the registered source.
    uploaded = supplied.path.startswith(UPLOADED_ORIGINAL_ROUTE) and db.execute(
        "SELECT upload_department,manual_upload FROM ssap_upload_scope WHERE key=%s AND source_id=%s",
        (supplied.path.rsplit("/", 1)[-1], item.source_id)).fetchone()
    if (supplied.username or supplied.password or supplied.fragment
            or not uploaded and (supplied.scheme, supplied.hostname, supplied.port)
            != (origin.scheme, origin.hostname, origin.port)
            or any(key.lower() in {"token", "access_token", "api_key", "signature", "key", "auth"}
                   for key, _ in parse_qsl(supplied.query))):
        raise HTTPException(422, "原文链接必须属于已登记的公开来源")
    owner_college = uploaded[0] if uploaded and uploaded[1] else None
    school_source = not department
    if owner_college:
        department = owner_college
    if not item.document_text.strip() or not item.title.strip():
        raise HTTPException(422, "标题和资料正文不能为空")
    if item.expires_on and item.expires_on < item.effective_on:
        raise HTTPException(422, "失效日期早于生效日期")
    if item.category == "活动" and (not item.activity_at or not (item.location or "").strip()):
        raise HTTPException(422, "活动必须提供开始时间和地点")
    if item.activity_end_at and (not item.activity_at or item.activity_end_at < item.activity_at):
        raise HTTPException(422, "活动结束时间无效")
    try:
        material = operations.Material(
            document=item.document, source=item.source_id, version=item.version, title=item.title.strip(),
            category=item.category, keywords=item.keywords, publisher=owner or name,
            audience={"student": "学生", "teacher": "教师", "all": "在校师生"}[item.audience],
            audience_roles=["student", "teacher"] if item.audience == "all" else [item.audience],
            department=department, position=item.position, original_url=item.source_url,
            body=item.document_text, effective_on=item.effective_on, expires_on=item.expires_on,
            activity_at=item.activity_at, activity_end_at=item.activity_end_at, location=item.location,
            search_summary=item.search_summary, aliases=item.aliases, entities=item.entities,
            extraction_confidence=item.extraction_confidence,
        )
    except ValidationError:
        raise HTTPException(422, "资料字段或访问范围无效") from None
    # Agent wording can differ across runs. Identity uses the supplied original and
    # authoritative version/scope fields, so a retry never overwrites the first review.
    digest = sha256(item.model_dump_json(include={
        "source_id", "document_text", "source_url", "position", "is_synthetic",
    }).encode()).hexdigest()
    previous = db.execute("""
        SELECT id, payload_hash FROM material_review_tickets WHERE document=%s AND version=%s
    """, (item.document, item.version)).fetchone()
    if previous:
        if previous[1] != digest:
            raise HTTPException(409, "同一资料版本已登记其他原文或来源")
        return {"ticket_id": str(previous[0]), "created": False}
    registered = db.execute("SELECT source FROM campus_documents WHERE key=%s", (item.document,)).fetchone()
    if registered and registered[0] != item.source_id:
        raise HTTPException(409, "资料编号已归属另一来源")
    previous = db.execute("""
        SELECT version, source_id, material, status FROM material_review_tickets WHERE document=%s ORDER BY id DESC LIMIT 1
    """, (item.document,)).fetchone()
    if previous and previous[1] != item.source_id:
        raise HTTPException(409, "资料编号已归属另一来源")
    if db.execute("SELECT 1 FROM campus_versions WHERE document=%s AND version=%s",
                  (item.document, item.version)).fetchone():
        raise HTTPException(409, "资料版本已通过其他流程登记")
    values = material.model_dump(mode="json")
    evidence = comparison(item.model_dump(mode="json"),
                          lookup_versions(db, item.source_id, item.document, source, position=item.position, body=item.document_text))
    if evidence["relation"] == "duplicate":
        raise intake_error(409, "duplicate_material", f"正文与已有版本 {evidence['compared_version']} 重复",
                           "请查看已有版本")
    if evidence["readability"]:
        raise intake_error(422, "material_rejected", evidence["readability"],
                           "请修改资料后重新提交")
    # Recheck under the submission lock. A concurrent reviewer may have changed the comparison baseline.
    if evidence["compared_with"] == (item.comparison_base_id or item.compared_with) and item.changes == evidence["changes"]:
        evidence["relation"] = item.relation or evidence["relation"]
        evidence["relation_origin"] = "agent" if item.extraction_ok else "code"
        evidence["relation_confidence"] = item.relation_confidence or evidence["relation_confidence"]
        evidence["relation_reason"] = item.relation_reason
    elif item.relation:
        evidence["flags"].append("整理期间版本谱系发生变化，已重新计算，请核对比对结果")
    if owner_college:
        locked = item.category == "学生信息" or bool(item.position)
        school = (not locked and item.extraction_ok and item.extraction_confidence != "low"
                  and (school_source or "全校" in item.title or "全校" in item.document_text[:500])
                  and item.category not in ("工作资料", "学工数据"))
        evidence.update(review_department=department, scope_locked=locked,
                        suggested_scope="school" if school else "college")
    evidence["usefulness"] = item.usefulness
    evidence["comparison_base_id"] = evidence["compared_with"]
    if evidence["relation"] == "new_material":
        evidence["compared_with"] = None
    effective = values["effective_on"]
    if effective > today().isoformat() and evidence["relation"] == "new_version":
        evidence["relation"] = "supersede_pending"
    flags = list(dict.fromkeys([item.source_verification, *evidence["flags"], *item.quality_flags]))
    if item.extraction_notes:
        flags.append(item.extraction_notes)
    note = f"相对 {evidence['compared_version']}" if evidence["compared_version"] else "首次收录"
    if not evidence["compared_version"] and previous and previous[3] == "needs_edit":
        note = f"前一版本 {previous[0]}，本次提交 {item.version}。"
        if previous[2]["body"] != values["body"]:
            note += "已修改正文。"
    # Store the evidence itself. Raw source lookup and model inputs are unnecessary in the ticket.
    evidence.pop("source")
    ticket_id = db.execute("""
        INSERT INTO material_review_tickets
            (source_id, document, version, material, payload_hash, run_id, summary, quality_flags, version_note,
             is_synthetic, version_evidence, extraction_ok, relevance)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
    """, (item.source_id, item.document, item.version, Jsonb(values), digest, item.run_id,
          item.summary, flags, note, item.is_synthetic, Jsonb(evidence), item.extraction_ok,
          item.relevance)).fetchone()[0]
    operations.audit(db, "material-review-submit", str(ticket_id), "information-workflow")
    return {"ticket_id": str(ticket_id), "created": True}


def record_runtime(db, ticket_id, source_id, document, version, run_id, metrics):
    flags = []
    if metrics.timed_out:
        flags.append("信息 Agent 运行超时，请核对并补充资料字段")
    if metrics.limit_reached:
        flags.append("信息 Agent 达到轮次上限，结论可能不完整")
    return db.execute("""
        UPDATE material_review_tickets
        SET runtime_metrics=runtime_metrics || %s,
            quality_flags=ARRAY(SELECT DISTINCT flag FROM unnest(quality_flags || %s::text[]) AS flag),
            extraction_ok=extraction_ok AND NOT %s,
            material=CASE WHEN %s THEN jsonb_set(material, '{extraction_confidence}', '"low"')
                          ELSE material END
        WHERE id=%s AND source_id=%s AND document=%s AND version=%s AND run_id=%s
        RETURNING extraction_ok
    """, (Jsonb(metrics.model_dump(exclude_none=True)), flags, bool(flags), bool(flags),
          ticket_id, source_id, document, version, run_id)).fetchone()


class RuntimeReceipt(BaseModel):
    source_id: str = Field(min_length=1, max_length=64)
    document: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    version: str = Field(min_length=1, max_length=60)
    run_id: str = Field(min_length=1, max_length=128)
    metrics: RunMetrics


def grants(db, account_id):
    if not db.execute("SELECT 1 WHERE ssap_review_lock(%s)", (account_id,)).fetchone():
        raise HTTPException(403, "当前账号没有资料审核权限")


ROW_FIELDS = """
    t.id::text AS id, t.material->>'title' AS title, t.material->>'category' AS category,
    s.name AS source_name, t.submitted_at, t.status, t.relevance, t.extraction_ok, t.auto_approved
"""
# Core pages first: the Agent judges them the source's own material for its readers, so they
# are the ones the reviewer can approve with a glance. Pages of unclear place follow, then ones
# the Agent calls unrelated. Every sort key runs downward, so one row comparison pages through.
RANK = "CASE relevance WHEN 'core' THEN 2 WHEN 'related' THEN 0 ELSE 1 END"
RANKED = RANK.replace("relevance", "t.relevance")
VISIBLE = """
    EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%(account)s
       AND (g.department='' OR (g.department=t.material->>'department'
            AND (g.position='' OR g.position=t.material->>'position')))
       AND (NOT (t.version_evidence ? 'review_department') OR ssap_principal()->>'role'='admin'
            OR t.material->>'department'=ssap_principal()->>'department'))
"""


def list_tickets(db, account_id, status, limit, cursor):
    grants(db, account_id)
    if cursor and not db.execute(
        "SELECT 1 FROM material_review_tickets t WHERE t.id=%(cursor)s AND " + VISIBLE,
        {"account": account_id, "cursor": cursor},
    ).fetchone():
        raise HTTPException(422, "分页位置无效")
    with db.cursor(row_factory=dict_row) as query:
        rows = query.execute(f"""
            SELECT {ROW_FIELDS} FROM material_review_tickets t JOIN campus_sources s ON s.key=t.source_id
             WHERE {VISIBLE} AND (%(status)s='all' OR t.status=%(status)s)
               AND (%(cursor)s::bigint IS NULL OR ({RANKED}, t.submitted_at, t.id) <
                    (SELECT ({RANK}), submitted_at, id FROM material_review_tickets WHERE id=%(cursor)s))
             ORDER BY {RANKED} DESC, t.submitted_at DESC, t.id DESC LIMIT %(size)s
        """, {"account": account_id, "status": status, "cursor": cursor, "size": limit + 1}).fetchall()
    ids = [int(row["id"]) for row in rows[:limit] if row["status"] == "pending"]
    if ids:
        # Only fetch decision fields for the visible page. Never return the private inputs.
        with db.cursor(row_factory=dict_row) as query:
            decisions = {r["id"]: r for r in query.execute("""
                SELECT t.id,t.status,t.relevance,t.is_synthetic,t.summary,t.runtime_metrics,t.version_evidence,
                       t.quality_flags,t.document,t.source_id,jsonb_build_object('title',t.material->>'title') AS material,
                       EXISTS (SELECT FROM web_pages WHERE ticket=t.id) OR
                       EXISTS (SELECT FROM web_revisions WHERE ticket=t.id) AS collected
                FROM material_review_tickets t WHERE t.id=ANY(%s)
            """, (ids,))}
    for row in rows[:limit]:
        if row["status"] == "pending":
            decision = decisions.get(int(row["id"]))
            if not decision or decision["status"] != "pending":
                continue
            action, reason = suggestion(db, decision, collected=decision["collected"])
            row["suggestion"] = {"action": action, "reason": reason}
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def detail(db, account_id, ticket_id, knowledge, *, lock=False):
    grants(db, account_id)
    dataset = None
    with db.cursor(row_factory=dict_row) as query:
        row = query.execute(f"""
            SELECT {ROW_FIELDS}, t.revision, t.material, v.expires_on AS indexed_end, t.version_note, t.quality_flags,
                   t.reviewer_note, t.summary, s.active, v.state,
                   t.version_id, t.document, t.version, t.index_requested, t.version_evidence, t.reviewer_relation,
                   t.runtime_metrics, t.publication_mode, t.extraction_ok,
                   (SELECT jsonb_build_object('id', current.id::text, 'version', current.version,
                          'effective_on', current.effective_on) FROM campus_versions current
                     WHERE current.document=t.document AND current.state='published'
                       AND current.position=t.material->>'position') AS current_version,
                   v.state='superseded' AS superseded
              FROM material_review_tickets t JOIN campus_sources s ON s.key=t.source_id
              LEFT JOIN campus_versions v ON v.id=t.version_id
             WHERE t.id=%(id)s AND {VISIBLE}
        """ + (" FOR UPDATE OF t FOR SHARE OF s" if lock else ""),
            {"account": account_id, "id": ticket_id}).fetchone()
    if row is None:
        raise HTTPException(404, "工单不存在或不可见")
    if lock:
        return row
    material = row.pop("material")
    indexed_end = row.pop("indexed_end")
    if row["version_id"]:
        material["expires_on"] = indexed_end.isoformat() if indexed_end else None
    state = row.pop("state")
    active = row.pop("active")
    version_id = row.pop("version_id")
    attempted = row.pop("index_requested")
    superseded = row.pop("superseded")
    publication = "not_published"
    day = today().isoformat()
    in_effect = material["effective_on"] <= day and (not material["expires_on"] or material["expires_on"] >= day)
    if row["status"] == "approved" and active and row["publication_mode"] == "scheduled" and material["effective_on"] > day:
        publication = "scheduled"
    if state == "archived":
        publication = "archived"
    if row["status"] == "approved" and active and in_effect and state in ("pending", "published"):
        category = review_index_category(row["category"])
        if knowledge and knowledge.manages(category):
            dataset = knowledge.dataset_for(category)
        index = db.execute("""
            SELECT ready, last_error, requested_by FROM campus_dify_index WHERE version_id=%s AND dataset_id=%s
        """, (version_id, dataset)).fetchone() if dataset else None
        if state == "published" and index and index[0]:
            publication = "published"
        elif superseded:
            publication = "not_published"
        elif not dataset or (index and index[1]) or (attempted and not index):
            publication = "index_failed"
        elif state == "pending" and index and not index[2]:
            publication = "not_published"
        else:
            publication = "indexing"
    return dict(row, department=material["department"], audience=material["audience"],
                effective_on=material["effective_on"], expires_on=material["expires_on"],
                source_url=material["original_url"], document_text=material["body"],
                location=material["location"], activity_at=material["activity_at"],
                search_summary=material.get("search_summary", ""), keywords=material.get("keywords", []),
                can_decide=active and row["status"] == "pending", publication_status=publication)


def reader_college(db, account_id, values):
    """The college whose members may read a version, as far as colleges go.

    Only 学生信息 is scoped to a college: the one that filed it, else the reviewer's. Every other
    material is for the whole school, whichever college's source filed it.
    """
    if values["category"] != "学生信息":
        return ""
    if values["department"]:
        return values["department"]
    row = db.execute("""
        SELECT department FROM ssap_staff_departments WHERE account_id=%s AND department<>''
        ORDER BY 1 LIMIT 1
    """, (account_id,)).fetchone()
    return row[0] if row else ""


def decide(db, account_id, ticket_id, item, knowledge, *, automatic=False, reviewer=None):
    """Record a decision. ``automatic`` marks an approval the platform gave without a reviewer."""
    grants(db, account_id)
    selected = db.execute("SELECT t.document FROM material_review_tickets t WHERE t.id=%(id)s AND " + VISIBLE,
                          {"id": ticket_id, "account": account_id}).fetchone()
    if selected is None:
        raise HTTPException(404, "工单不存在或不可见")
    targets = sorted({selected[0], item.corrected_document or selected[0]})
    for document in targets:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
    row = detail(db, account_id, ticket_id, knowledge, lock=True)
    if row["status"] != "pending" or row["revision"] != item.expected_revision:
        raise HTTPException(409, "工单已更新")
    workbook = row["version_evidence"].get("workbook")
    if workbook:
        import campus.workbook_intake as workbooks
        if automatic or not reviewer or reviewer["account_id"] != account_id:
            raise HTTPException(403, "请在表格工单中人工确认")
        if item.model_fields_set - {"expected_revision", "decision", "reviewer_note", "publication_mode",
                                    "expected_current_version", "publication_scope"} or item.publication_mode != "immediate":
            raise HTTPException(422, "表格工单仅支持确认、退回或拒绝")
        row["workbook"] = workbooks.inspect(db, reviewer, ticket_id)
    note = item.reviewer_note.strip()
    if (item.decision != "approved" or item.relation or item.corrected_document) and not note:
        raise HTTPException(422, "请填写审核意见或关系修正依据")
    if item.corrected_document and not item.relation:
        raise HTTPException(422, "更改资料编号时须选择资料关系")
    version_id, correction = None, None
    publication_mode = item.publication_mode if item.decision == "approved" else "immediate"
    if item.decision == "approved":
        if not row["active"]:
            raise HTTPException(409, "资料来源已停用")
        values = row["material"]
        document = item.corrected_document or values["document"]
        latest = db.execute("""
            SELECT v.id::text, v.version, v.position, d.source FROM campus_versions v
            JOIN campus_documents d ON d.key=v.document
            WHERE d.key=%s AND v.state='published'
        """, (document,)).fetchone()
        if latest and (latest[3] != values["source"] or latest[2] != values["position"]):
            raise HTTPException(409, "目标资料来源或岗位范围不同")
        if document == row["document"] and item.expected_current_version is not None:
            if item.expected_current_version != (latest[0] if latest else ""):
                raise HTTPException(409, "当前可查版本已变化，请重新加载工单")
        if item.relation == "new_material" and latest:
            raise HTTPException(422, "请为独立资料填写尚未使用的编号")
        if item.relation in ("new_version", "supersede_pending") and not latest:
            raise HTTPException(422, "请选择已有可查版本的资料编号")
        agent_relation = row["version_evidence"].get("relation")
        compared = row["version_evidence"].get("comparison_base_id")
        if latest and compared and compared != latest[0] and not item.relation:
            raise HTTPException(422, "比对后已有版本生效，请核对现行版本并修正资料关系，或退回后重新提交")
        if agent_relation == "new_material" and latest and not item.relation:
            raise HTTPException(422, "同编号已有现行版本，请修正关系或填写独立资料编号")
        if document != row["document"] and db.execute(
            "SELECT 1 FROM material_review_tickets WHERE document=%s AND version=%s", (document, row["version"]),
        ).fetchone():
            raise HTTPException(409, "目标资料已登记此版本编号")
        if item.relation:
            correction = {"relation": item.relation, "original_relation": agent_relation,
                          "original_document": row["document"], "document": document, "reason": note,
                          "compared_with": latest[0] if latest else None, "compared_version": latest[1] if latest else None}
            if latest and (document != row["document"] or compared != latest[0]):
                source = registered_source(db, values["source"], {"*"})
                corrected = comparison(
                    {"document": document, "version": values["version"], "document_text": values["body"],
                     "position": values["position"]},
                    lookup_versions(db, values["source"], document, source, position=values["position"]),
                )
                if corrected["relation"] == "duplicate":
                    raise HTTPException(409, "正文与目标资料已有版本重复")
                correction["changes"] = corrected["changes"]
        # An incomplete extraction needs the teacher to name the category and audience — or the
        # platform, when it approves a collected page on the Agent's suggestion and confirms the
        # fields as filed. The effective date no longer counts as missing: a page without one is
        # filed as long-lived.
        if not row["extraction_ok"] and not (item.confirm_incomplete and item.category and item.audience):
            raise HTTPException(422, "请核对并确认资料类别、适用对象和生效日期")
        values["document"] = document
        for key in ("effective_on", "category", "activity_at", "location", "title", "search_summary", "keywords"):
            if (value := getattr(item, key)) is not None:
                values[key] = value
        if item.audience:
            values["audience"] = {"student": "学生", "teacher": "教师", "all": "在校师生"}[item.audience]
            values["audience_roles"] = ["student", "teacher"] if item.audience == "all" else [item.audience]
        if values["category"] != "活动":
            values["activity_at"] = values["activity_end_at"] = None
        evidence = row["version_evidence"]
        choice = item.publication_scope
        if evidence.get("review_department") or workbook or choice:
            locked = (evidence.get("scope_locked", bool(workbook)) or values["category"] == "学生信息"
                      or row["category"] == "学生信息" or values.get("position"))
            if choice == "school" and (locked or automatic or not reviewer):
                raise HTTPException(403, "个人信息、业务明细或岗位资料不能扩大到全校")
            # A model suggestion never authorizes expansion without reviewer confirmation.
            if choice == "school":
                readers = ""
            else:
                readers = values["department"]
                if not readers:
                    raise HTTPException(422, "请确认资料所属学院")
            if workbook:
                values["audience"] = "本学院教师" if readers else "全校教师"
        else:
            readers = reader_college(db, account_id, values)
        try:
            material = operations.Material.model_validate(dict(values, department=readers))
        except ValidationError:
            raise HTTPException(422, "修正后的资料字段或访问范围无效") from None
        day = today()
        if material.expires_on and material.expires_on < material.effective_on:
            raise HTTPException(422, "资料失效日期无效")
        if material.category == "活动" and not (material.activity_at and material.location):
            raise HTTPException(422, "活动必须提供开始时间和地点")
        if material.effective_on > day and publication_mode != "scheduled":
            raise HTTPException(422, "未来生效的资料须选择定时生效")
        if material.effective_on <= day and publication_mode == "scheduled":
            raise HTTPException(422, "定时生效日期须晚于今天")
        if db.execute("""
            SELECT 1 FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id
            WHERE t.document=%s AND t.status='approved' AND v.state='pending'
              AND (v.effective_on<=%s OR t.publication_mode=%s)
        """, (document, day, publication_mode)).fetchone():
            raise HTTPException(409, "已有待发布版本，请等待该版本发布后再审核")
        try:
            if not operations.stage(db, material, review=True):
                raise ValueError("该资料版本已通过其他流程登记")
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        version_id = db.execute(
            "SELECT id FROM campus_versions WHERE document=%s AND version=%s",
            (document, material.version),
        ).fetchone()[0]
        # The ticket keeps the college the material was filed under: that is who reviews it.
        row["material"] = dict(material.model_dump(mode="json"), department=values["department"])
        row["document"] = document
    if workbook and version_id:
        workbooks.approve(db, dict(reviewer, department=row["material"]["department"]), ticket_id)
    if version_id:
        # Keep the uploaded original with the version, so a citation serves the platform's own copy
        # instead of the address the Dify containers reach it on.
        original = db.execute("""
            INSERT INTO campus_attachments(version_id, filename, content)
            SELECT %s, o.filename, o.content FROM material_originals o
            WHERE o.key = split_part(%s, '/', -1)
            ON CONFLICT (version_id) DO NOTHING
        """, (version_id, row["material"].get("original_url") or "")).rowcount
        if row["version_evidence"].get("review_department") and not workbook and not original:
            raise HTTPException(403, "原件不可访问，请核对审核权限")
        if original:
            db.execute("UPDATE campus_versions SET original_url = %s WHERE id = %s",
                       (f"/api/citations/{version_id}", version_id))
    db.execute("""
        UPDATE material_review_tickets SET status=%s, revision=revision+1, reviewer_note=%s,
            reviewed_by=%s, reviewed_at=now(), version_id=%s, publication_mode=%s,
            reviewer_relation=%s, material=%s, document=%s, auto_approved=%s WHERE id=%s
    """, (item.decision, note or None, account_id, version_id, publication_mode,
          Jsonb(correction) if correction else None, Jsonb(row["material"]), row["document"],
          automatic and item.decision == "approved", ticket_id))
    if version_id and not workbook:
        campus_freshness.refresh(db, today(), version_id=version_id)
    operations.audit(db, "material-review-" + item.decision, str(ticket_id), str(account_id))
    result = detail(db, account_id, ticket_id, knowledge)
    if workbook:
        result["workbook"] = row["workbook"]
    return result


# ---------------------------------------------------------------------------------------------
# Decisions without a reviewer for pages the information Agent judged, and the one judgement
# that both the queue's label and that decision are made from.

AUTO_NOTE = "自动通过：信息整理判定为值得收录（建议通过），未经人工审核。"
AUTO_REJECT = "自动拒绝："
HELD = "待人工审核："
SUSPECTED = "疑似重复资料，资料编号不同，请核对相似版本"
# What the platform itself said about a page's place before its own rule settled it.
RECLASSIFIED = "分类口径修正：" + WORK_INFORMATION
OUTDATED = ("与来源职责无关，建议不予收录", "未能判断是否值得收录，请教师核对")
APPROVE, REJECT, REVIEW = "approve", "reject", "review"


class _Dry(Exception):
    """Ends a trial decision inside its savepoint, so that nothing is kept."""


def automatic():
    """Whether the platform decides by itself what the Agent judged.

    ``SSAP_REVIEW_AUTO_APPROVE`` is ``core``, the default, or one of off / false / 0 / no.
    """
    value = os.getenv("SSAP_REVIEW_AUTO_APPROVE", "core").strip().lower()
    return value not in ("off", "false", "0", "no")


def flag(db, ticket_id, text):
    db.execute("""
        UPDATE material_review_tickets
        SET quality_flags=array_append(quality_flags, %s) WHERE id=%s AND NOT (%s = ANY(quality_flags))
    """, (text, ticket_id, text))


def interrupted(row):
    """Whether the Agent's run ended without a result: by the metrics or by what the ticket says."""
    metrics = row["runtime_metrics"] or {}
    return bool(metrics.get("limit_reached") or metrics.get("timed_out")) or any(
        text.startswith("信息 Agent 整理中断") or "运行超时" in text or "轮次上限" in text
        for text in row["quality_flags"])


def interrupted_ticket(db, ticket_id):
    """Whether a run left this ticket with nothing judged."""
    row = db.execute("SELECT relevance, quality_flags FROM material_review_tickets WHERE id=%s",
                     (ticket_id,)).fetchone()
    return bool(row) and row[0] == "" and interrupted({"quality_flags": row[1], "runtime_metrics": {}})


def pending(db, ticket_id):
    """The fields a decision reads, or None."""
    with db.cursor(row_factory=dict_row) as query:
        return query.execute("""
            SELECT status, relevance, is_synthetic, summary, runtime_metrics, version_evidence, quality_flags,
                   material, revision, document, source_id, extraction_ok
              FROM material_review_tickets WHERE id=%s
        """, (ticket_id,)).fetchone()


def collected_page(db, ticket_id):
    """Whether a directory collection read this page, as opposed to a teacher handing material in."""
    return bool(db.execute("""
        SELECT 1 FROM web_pages WHERE ticket=%s
        UNION ALL SELECT 1 FROM web_revisions WHERE ticket=%s LIMIT 1
    """, (ticket_id, ticket_id)).fetchone())


def filed_look_alike(db, row):
    """Why an already filed version repeats this page, or None. The workflow noted a nearly
    identical body when the page was filed; a filed version with the same title is the same
    article under another column."""
    if SUSPECTED in row["quality_flags"]:
        return "与已入库的资料正文几乎相同"
    if db.execute(r"""
        SELECT 1 FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        WHERE d.source=%s AND v.document<>%s AND v.state IN ('published','pending')
          AND regexp_replace(v.title,'\s','','g')=regexp_replace(%s,'\s','','g') LIMIT 1
    """, (row["source_id"], row["document"], row["material"]["title"])).fetchone():
        return "已入库的资料里有标题相同的一份"
    return None


def suggestion(db, row, *, collected=True):
    """What the platform suggests for a pending ticket, and why.

    ``(APPROVE, None)`` files it, ``(REJECT, reason)`` closes it, ``(REVIEW, reason)`` leaves it to
    a person. The queue shows this judgement and the automatic decision follows it, so a label
    never promises what the platform will not do. The information Agent says whether a page is
    worth filing. Historical material follows the same quality checks before archival. What needs a person's
    judgement is said plainly: a revision replaces a version people approved, the Agent could not
    tell, its run was interrupted, or the material is a teacher's own submission.
    """
    if row["version_evidence"].get("workbook"):
        return REVIEW, "请确认工作表用途、字段和记录数"
    relevance = row["relevance"]
    unrelated = "信息整理判定与学生和教师的工作都无关"
    if relevance == "off_topic":
        # A teacher's own submission is never decided by the platform, so it is never told to reject.
        return (REVIEW, unrelated + "，请确认") if not collected else (REJECT, unrelated)
    if relevance == "related":
        return REVIEW, "信息整理未能判断是否值得收录"
    if relevance != "core":
        return REVIEW, "信息整理没有给出判定"
    if not collected:
        return REVIEW, "教师提交的资料，确认后入库"
    if row["is_synthetic"]:
        return REVIEW, "测试资料"
    if len((row["summary"] or "").strip()) < 20:
        return REVIEW, "信息整理没有给出摘要"
    if interrupted(row):
        return REVIEW, "信息整理的运行未完整结束"
    if row["version_evidence"].get("relation") != "new_material" or db.execute(
            "SELECT 1 FROM campus_versions WHERE document=%s LIMIT 1", (row["document"],)).fetchone():
        return REVIEW, "新版本会替换已审核的现行版本"
    alike = filed_look_alike(db, row)
    return (REJECT, alike) if alike else (APPROVE, None)


def decision(row, action, reason):
    """The decision a teacher would enter for ``action`` on this ticket, with the fields as filed."""
    material = row["material"]
    item = {"expected_revision": row["revision"], "decision": "approved" if action == APPROVE else "rejected",
            "reviewer_note": AUTO_NOTE if action == APPROVE else AUTO_REJECT + reason,
            "publication_mode": "scheduled" if material["effective_on"] > today().isoformat() else "immediate"}
    if action == APPROVE and not row["extraction_ok"]:
        # An incomplete extraction: the fields as filed stand in for the ones a teacher would confirm.
        roles = material["audience_roles"]
        item.update(confirm_incomplete=True, effective_on=material["effective_on"],
                    category=material["category"], audience=roles[0] if len(roles) == 1 else "all")
    return Decision(**item)


def settle_automatically(db, ticket_id, account_id, knowledge, *, dry=False):
    """Decide a collected page's ticket on ``suggestion``, as the teacher who filed it would have.

    Every decision goes through ``decide``, so versions, audit rows and index requests are written
    exactly as they are from the review page, and the submitter is the reviewer of record.
    Returns ``("approved", None)``, ``("rejected", reason)`` or ``(REVIEW, reason)``, and None when
    the ticket is not waiting. One left for a person carries the reason among its flags; ``dry``
    keeps nothing and only reports.
    """
    if not automatic():
        return None
    row = pending(db, ticket_id)
    if not row or row["status"] != "pending":
        return None
    action, reason = suggestion(db, row)
    if action != REVIEW:
        try:
            with db.transaction():
                decide(db, account_id, ticket_id, decision(row, action, reason), knowledge, automatic=True)
                if dry:
                    raise _Dry
            logger.info("资料工单 %s 已自动%s", ticket_id, "通过" if action == APPROVE else "拒绝")
            return ("approved" if action == APPROVE else "rejected"), reason
        except _Dry:
            return ("approved" if action == APPROVE else "rejected"), reason
        except HTTPException as error:
            action = REVIEW
            reason = error.detail if isinstance(error.detail, str) else "、".join(
                detail.get("msg", "") for detail in error.detail)
    if not dry:
        flag(db, ticket_id, HELD + reason)
    return action, reason


def reopen_rejected(db, ticket_ids, operator):
    """Put automatic rejections back to pending with an audit row each. Rejection has no undo on
    the review page, so this is the way back for a page the platform should have kept."""
    for ticket_id in ticket_ids:
        if db.execute("""
            UPDATE material_review_tickets SET status='pending', revision=revision+1, reviewed_by=NULL,
                reviewed_at=NULL, reviewer_note=NULL WHERE id=%s AND status='rejected' AND version_id IS NULL
              AND reviewer_note LIKE %s
        """, (ticket_id, AUTO_REJECT + "%")).rowcount:
            operations.audit(db, "material-review-reopen", str(ticket_id), operator)


def discard(db, ticket_id):
    """Remove the ticket of a run that was interrupted before anything was judged, so that the
    page can be filed again. False for any ticket that already carries a judgement."""
    with db.transaction():
        row = db.execute("""
            SELECT status, version_id, relevance FROM material_review_tickets
            WHERE id=%s AND status='pending' AND version_id IS NULL AND relevance='' FOR UPDATE
        """, (ticket_id,)).fetchone()
        if not row:
            return False
        db.execute("UPDATE web_pages SET ticket=NULL WHERE ticket=%s", (ticket_id,))
        db.execute("DELETE FROM web_revisions WHERE ticket=%s", (ticket_id,))
        db.execute("UPDATE chat_archive_receipts SET ticket_id=NULL WHERE ticket_id=%s", (ticket_id,))
        db.execute("DELETE FROM material_review_tickets WHERE id=%s", (ticket_id,))
        operations.audit(db, "material-review-discard", str(ticket_id), "platform")
    return True


def submitter(db, ticket_id):
    """The account a ticket was filed for: the one its intake was recorded for, else the owner of
    the collection that read the page."""
    row = db.execute("""
        SELECT a.operator FROM campus_audit a JOIN material_review_tickets t ON t.id=%s
        WHERE a.action='material-submit' AND a.target=t.document||':'||t.version ORDER BY a.id LIMIT 1
    """, (ticket_id,)).fetchone()
    if row:
        return int(row[0]) if row[0].isdigit() else None
    row = db.execute("""
        SELECT j.account_id FROM web_pages p JOIN web_collections j ON j.id=p.job
        WHERE p.ticket=%s ORDER BY p.id LIMIT 1
    """, (ticket_id,)).fetchone()
    return row[0] if row else None


def waiting(db, source_id=None):
    """Pending tickets of collected pages, oldest first, each with who filed them."""
    rows = db.execute("""
        SELECT t.id FROM material_review_tickets t
        WHERE t.status='pending' AND (%s::text IS NULL OR t.source_id=%s)
          AND (EXISTS (SELECT 1 FROM web_pages p WHERE p.ticket=t.id)
               OR EXISTS (SELECT 1 FROM web_revisions r WHERE r.ticket=t.id))
        ORDER BY t.id
    """, (source_id, source_id)).fetchall()
    return [(row[0], submitter(db, row[0])) for row in rows]


def reclassify_pending(db, source_id=None, *, apply=False):
    """File pending pages that the platform's rule calls work information under 工作资料.

    The rule (campus_version_payload.work_information) is applied as a ticket is filed; these were
    filed before it existed, mostly as 学工数据, which students search. Only the category, who may
    read the page and the suggestion change; a run that was interrupted stays unjudged.
    """
    with db.cursor(row_factory=dict_row) as query:
        rows = query.execute("""
            SELECT id, relevance, quality_flags, runtime_metrics, material FROM material_review_tickets
            WHERE status='pending' AND (%s::text IS NULL OR source_id=%s) ORDER BY id
        """, (source_id, source_id)).fetchall()
    changed = []
    for row in rows:
        material = row["material"]
        if not work_information(material["title"]):
            continue
        relevance = row["relevance"] if interrupted(row) else "core"
        if (relevance == row["relevance"] and material["category"] == "工作资料"
                and material["audience_roles"] == ["teacher"]):
            continue
        before = material["category"]
        material.update(category="工作资料", audience="教师", audience_roles=["teacher"])
        flags = [text for text in row["quality_flags"] if text not in OUTDATED and not text.startswith("类别未能识别")]
        changed.append({"id": row["id"], "title": material["title"], "before": before, "relevance": row["relevance"]})
        if apply:
            notes = flags if RECLASSIFIED in flags else flags + [RECLASSIFIED]
            db.execute("""
                UPDATE material_review_tickets SET material=%s, relevance=%s, quality_flags=%s,
                    revision=revision+1 WHERE id=%s
            """, (Jsonb(material), relevance, notes, row["id"]))
            operations.audit(db, "material-review-reclassify", str(row["id"]), "platform")
    return changed


def school_wide(db, *, apply=False):
    """Make material filed through review readable by the whole school, as new material is.

    Only 学生信息 keeps a college. These were filed when a material took its college from the
    source it was filed under, so pages of the school's own site were readable in one college only.
    Returns the versions that change; ``apply`` also asks the indexing loop to tag them again.
    """
    rows = db.execute("""
        SELECT v.id, v.title, v.department, v.category FROM campus_versions v
        WHERE v.department<>'' AND v.category<>'学生信息'
          AND EXISTS (SELECT 1 FROM material_review_tickets t WHERE t.version_id=v.id
              AND NOT (t.version_evidence ? 'review_department' OR t.version_evidence ? 'workbook'))
        ORDER BY v.id
    """).fetchall()
    if apply and rows:
        ids = [row[0] for row in rows]
        db.execute("UPDATE campus_versions SET department='' WHERE id = ANY(%s)", (ids,))
        db.execute("""
            UPDATE campus_dify_index SET ready=false, validity_tagged=false, next_attempt=now()
            WHERE version_id = ANY(%s)
        """, (ids,))
        operations.audit(db, "material-school-wide", f"{len(ids)} versions", "platform")
    return rows
