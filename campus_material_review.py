"""Create, authorize and decide platform-owned material review tickets."""
from datetime import date
from hashlib import sha256
import os
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, ValidationError

from campus_dify import review_index_category
import campus_operations as operations
from campus_version_governance import comparison, normalize, similarity
from campus_store import today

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
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, max_length=64)
    document: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    version: str = Field(min_length=1, max_length=60)
    run_id: str = Field(min_length=1, max_length=128)
    source_url: HttpUrl
    document_text: str = Field(min_length=1, max_length=50000)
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
    document_text: str = Field(min_length=1, max_length=50000)


def matching_documents(db, source_id, document, position, body, threshold):
    if not body:
        return [], 0
    normalized = normalize(body)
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
            score = similarity(normalized, normalize(row["body"]))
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
        raise HTTPException(403, "审核请求必须来自智慧学工页面")


def submit(db, item, scopes):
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
        "SELECT 1 FROM material_originals WHERE key=%s AND source_id=%s",
        (supplied.path.rsplit("/", 1)[-1], item.source_id)).fetchone()
    if (supplied.username or supplied.password or supplied.fragment
            or not uploaded and (supplied.scheme, supplied.hostname, supplied.port)
            != (origin.scheme, origin.hostname, origin.port)
            or any(key.lower() in {"token", "access_token", "api_key", "signature", "key", "auth"}
                   for key, _ in parse_qsl(supplied.query))):
        raise HTTPException(422, "原文链接必须属于已登记的公开来源")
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
    if evidence["sensitive_hits"] or evidence["readability"]:
        raise intake_error(422, "material_rejected", evidence["readability"] or "正文疑似含个人信息",
                           "请修改资料后重新提交")
    # Recheck under the submission lock. A concurrent reviewer may have changed the comparison baseline.
    if evidence["compared_with"] == (item.comparison_base_id or item.compared_with) and item.changes == evidence["changes"]:
        evidence["relation"] = item.relation or evidence["relation"]
        evidence["relation_origin"] = "agent" if item.extraction_ok else "code"
        evidence["relation_confidence"] = item.relation_confidence or evidence["relation_confidence"]
        evidence["relation_reason"] = item.relation_reason
    elif item.relation:
        evidence["flags"].append("整理期间版本谱系发生变化，已重新计算，请核对比对结果")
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
    if not db.execute("SELECT 1 FROM material_review_grants WHERE account_id=%s FOR SHARE", (account_id,)).fetchone():
        raise HTTPException(403, "当前账号没有资料审核权限")


ROW_FIELDS = """
    t.id::text AS id, t.material->>'title' AS title, t.material->>'category' AS category,
    s.name AS source_name, t.submitted_at, t.status, t.relevance, t.extraction_ok
"""
# Core pages first: the Agent judges them the source's own material for its readers, so they
# are the ones the reviewer can approve with a glance. Pages of unclear place follow, then ones
# the Agent calls unrelated. Every sort key runs downward, so one row comparison pages through.
RANK = "CASE relevance WHEN 'core' THEN 2 WHEN 'related' THEN 0 ELSE 1 END"
RANKED = RANK.replace("relevance", "t.relevance")
VISIBLE = """
    EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%(account)s
       AND (g.department='' OR (g.department=t.material->>'department'
            AND (g.position='' OR g.position=t.material->>'position'))))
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
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def detail(db, account_id, ticket_id, knowledge, *, lock=False):
    grants(db, account_id)
    dataset = None
    with db.cursor(row_factory=dict_row) as query:
        row = query.execute(f"""
            SELECT {ROW_FIELDS}, t.revision, t.material, t.version_note, t.quality_flags,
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


def decide(db, account_id, ticket_id, item, knowledge):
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
        # An incomplete extraction still needs the teacher to name the category and audience. The
        # effective date no longer counts as missing: a page without one is filed as long-lived.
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
        try:
            material = operations.Material.model_validate(values)
        except ValidationError:
            raise HTTPException(422, "修正后的资料字段或访问范围无效") from None
        day = today()
        if material.expires_on and material.expires_on < max(day, material.effective_on):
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
        row["material"] = material.model_dump(mode="json")
        row["document"] = document
    if version_id:
        # Keep the uploaded original with the version, so a citation serves the platform's own copy
        # instead of the address the Dify containers reach it on.
        original = db.execute("""
            INSERT INTO campus_attachments(version_id, filename, content)
            SELECT %s, o.filename, o.content FROM material_originals o
            WHERE o.key = split_part(%s, '/', -1)
            ON CONFLICT (version_id) DO NOTHING
        """, (version_id, row["material"].get("original_url") or "")).rowcount
        if original:
            db.execute("UPDATE campus_versions SET original_url = %s WHERE id = %s",
                       (f"/api/citations/{version_id}", version_id))
    db.execute("""
        UPDATE material_review_tickets SET status=%s, revision=revision+1, reviewer_note=%s,
            reviewed_by=%s, reviewed_at=now(), version_id=%s, publication_mode=%s,
            reviewer_relation=%s, material=%s, document=%s WHERE id=%s
    """, (item.decision, note or None, account_id, version_id, publication_mode,
          Jsonb(correction) if correction else None, Jsonb(row["material"]), row["document"], ticket_id))
    operations.audit(db, "material-review-" + item.decision, str(ticket_id), str(account_id))
    return detail(db, account_id, ticket_id, knowledge)
