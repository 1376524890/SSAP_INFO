"""Create, authorize and decide platform-owned material review tickets."""
from datetime import date
from hashlib import sha256
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, ValidationError

from campus_dify import review_index_category
import campus_operations as operations
from campus_store import today

MAX_ID = 2**63 - 1
DecisionName = Literal["approved", "needs_edit", "rejected"]
Status = Literal["pending", "approved", "needs_edit", "rejected", "all"]
CATEGORIES = Literal["政策", "办事指引", "活动", "就业实习", "工作资料", "官方入口"]

# Route the platform serves an uploaded original on; see demo.material_original.
UPLOADED_ORIGINAL_ROUTE = "/api/materials/originals/"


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


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1, le=2**31 - 1, strict=True)
    decision: DecisionName
    reviewer_note: str = Field(default="", max_length=2000)


def registered_source(db, source_id, scopes, *, lock=False):
    source = db.execute(
        "SELECT name, kind, owner, homepage, department, active FROM campus_sources WHERE key=%s"
        + (" FOR SHARE" if lock else ""), (source_id,),
    ).fetchone()
    if (not source or not source[5] or source[1] in ("校园墙", "匿名反馈", "匿名问卷")
            or ("*" not in scopes and source[4] not in scopes)):
        raise HTTPException(404, "来源不可用")
    return source


def check_origin(request: Request):
    origin = request.headers.get("origin")
    if origin != str(request.base_url).rstrip("/") or request.headers.get("sec-fetch-site") not in (None, "same-origin"):
        raise HTTPException(403, "审核请求必须来自智汇学工页面")


def submit(db, item, scopes):
    # Serialize submissions and approvals for the same document, including its first version.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (item.document,))
    name, _, owner, homepage, department, _ = registered_source(db, item.source_id, scopes, lock=True)
    origin = urlsplit(homepage)
    supplied = urlsplit(str(item.source_url))
    # An original uploaded through 工作资料库 is stored and served by the platform, so its host is
    # the platform's own. It is still the authoritative text, so accept that one route and keep
    # rejecting every other link outside the registered source.
    uploaded = supplied.path.startswith(UPLOADED_ORIGINAL_ROUTE) and db.execute(
        "SELECT 1 FROM material_originals WHERE key=%s", (supplied.path.rsplit("/", 1)[-1],)).fetchone()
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
        "activity_at", "activity_end_at", "location",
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
        SELECT version, source_id, material FROM material_review_tickets WHERE document=%s ORDER BY id DESC LIMIT 1
    """, (item.document,)).fetchone()
    if previous and previous[1] != item.source_id:
        raise HTTPException(409, "资料编号已归属另一来源")
    existing_version = db.execute("""
        SELECT version, to_jsonb(v) FROM campus_versions v
        WHERE document=%s ORDER BY (state='published') DESC, id DESC LIMIT 1
    """, (item.document,)).fetchone()
    if db.execute("SELECT 1 FROM campus_versions WHERE document=%s AND version=%s",
                  (item.document, item.version)).fetchone():
        raise HTTPException(409, "资料版本已通过其他流程登记")
    prior = (previous[0], previous[2]) if previous else existing_version
    values = material.model_dump(mode="json")
    note = f"首次提交 {item.version}"
    if prior:
        prior_version, prior_fields = prior
        change_fields = {"title": "标题", "category": "类别", "body": "正文",
                         "audience_roles": "适用身份", "position": "岗位", "effective_on": "生效日期",
                         "expires_on": "失效日期", "original_url": "原文链接", "location": "地点"}
        changes = [label for key, label in change_fields.items() if prior_fields.get(key) != values[key]]
        note = f"前一版本 {prior_version}，本次提交 {item.version}"
        if changes:
            note += "。有变化的字段包括" + "、".join(changes) + "。"
    flags = [item.source_verification, *item.quality_flags]
    if item.extraction_notes:
        flags.append(item.extraction_notes)
    ticket_id = db.execute("""
        INSERT INTO material_review_tickets
            (source_id, document, version, material, payload_hash, run_id, summary, quality_flags, version_note, is_synthetic)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
    """, (item.source_id, item.document, item.version, Jsonb(values),
          digest, item.run_id, item.summary, flags, note, item.is_synthetic)).fetchone()[0]
    operations.audit(db, "material-review-submit", str(ticket_id), "information-workflow")
    return {"ticket_id": str(ticket_id), "created": True}


def grants(db, account_id):
    if not db.execute("SELECT 1 FROM material_review_grants WHERE account_id=%s FOR SHARE", (account_id,)).fetchone():
        raise HTTPException(403, "当前账号没有资料审核权限")


ROW_FIELDS = """
    t.id::text AS id, t.material->>'title' AS title, t.material->>'category' AS category,
    s.name AS source_name, t.submitted_at, t.status
"""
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
               AND (%(cursor)s::bigint IS NULL OR (t.submitted_at,t.id) <
                    (SELECT submitted_at,id FROM material_review_tickets WHERE id=%(cursor)s))
             ORDER BY t.submitted_at DESC,t.id DESC LIMIT %(size)s
        """, {"account": account_id, "status": status, "cursor": cursor, "size": limit + 1}).fetchall()
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


def detail(db, account_id, ticket_id, knowledge, *, lock=False):
    grants(db, account_id)
    dataset = None
    with db.cursor(row_factory=dict_row) as query:
        row = query.execute(f"""
            SELECT {ROW_FIELDS}, t.revision, t.material, t.version_note, t.quality_flags,
                   t.reviewer_note, t.summary, s.active, v.state,
                   t.version_id, t.document, t.index_requested,
                   EXISTS(SELECT 1 FROM material_review_tickets newer WHERE newer.document=t.document
                          AND newer.id>t.id AND newer.status='approved') AS superseded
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
    row.pop("document")
    superseded = row.pop("superseded")
    publication = "not_published"
    day = today().isoformat()
    in_effect = material["effective_on"] <= day and (not material["expires_on"] or material["expires_on"] >= day)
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
                can_decide=active and row["status"] == "pending", publication_status=publication)


def decide(db, account_id, ticket_id, item, knowledge):
    grants(db, account_id)
    selected = db.execute("SELECT t.document FROM material_review_tickets t WHERE t.id=%(id)s AND " + VISIBLE,
                          {"id": ticket_id, "account": account_id}).fetchone()
    if selected is None:
        raise HTTPException(404, "工单不存在或不可见")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (selected[0],))
    row = detail(db, account_id, ticket_id, knowledge, lock=True)
    if row["status"] != "pending" or row["revision"] != item.expected_revision:
        raise HTTPException(409, "工单已更新")
    note = item.reviewer_note.strip()
    if item.decision != "approved" and not note:
        raise HTTPException(422, "退回或拒绝时请填写原因")
    version_id = None
    if item.decision == "approved":
        if not row["active"]:
            raise HTTPException(409, "资料来源已停用")
        if row["superseded"]:
            raise HTTPException(409, "已有更新版本获准发布")
        material = operations.Material.model_validate(row["material"])
        if material.expires_on and material.expires_on < today():
            raise HTTPException(422, "资料已经失效")
        try:
            if not operations.stage(db, material, review=True):
                raise ValueError("该资料版本已通过其他流程登记")
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        version_id = db.execute(
            "SELECT id FROM campus_versions WHERE document=%s AND version=%s",
            (material.document, material.version),
        ).fetchone()[0]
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
            reviewed_by=%s, reviewed_at=now(), version_id=%s WHERE id=%s
    """, (item.decision, note or None, account_id, version_id, ticket_id))
    operations.audit(db, "material-review-" + item.decision, str(ticket_id), str(account_id))
    return detail(db, account_id, ticket_id, knowledge)
