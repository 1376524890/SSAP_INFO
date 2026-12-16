"""Publish and retire indexed versions without making Dify a source of authorization."""
import asyncio
import logging
import campus_freshness
from datetime import datetime, time

from psycopg import OperationalError
from psycopg.rows import dict_row

from campus_dify import (
    DIFY_ERRORS, EFFECTIVE_DAY, EXPIRES_DAY, INDEXABLE, INDEX_LOCK, METADATA, NEVER_EXPIRES, VERSION_ID_METADATA,
    KnowledgeError, matched_segments, review_index_category,
)
from campus_operations import activate_version, audit, queue_index
from campus_store import CAMPUS_TIME, today
from identity import connect

logger = logging.getLogger(__name__)


def wanted(job):
    if job["state"] == "archived":
        return job["active"] and job["category"] in INDEXABLE
    return (job["active"] and (job["valid"] or job.get("scheduled", False)) and review_index_category(job["category"]) in INDEXABLE
            and (job["state"] == "published" or (
                job["state"] in ("pending", "superseded") and job["requested_by"] is not None
            )))


def queue_approved_review(db, knowledge, categories):
    """Recover pending publication requests after startup or a configuration change."""
    review_categories = categories
    with db.transaction():
        ticket = db.execute("""
            SELECT t.id, t.version_id, t.document, t.version, t.reviewed_by, v.category
            FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id
            JOIN campus_sources s ON s.key=t.source_id
            WHERE NOT t.index_requested AND v.state='pending' AND s.active
              AND v.category=ANY(%s) AND (v.effective_on<=%s OR t.publication_mode='scheduled')
              AND (v.expires_on IS NULL OR v.expires_on>=%s)
            ORDER BY v.effective_on,t.id LIMIT 1
        """, (review_categories, today(), today())).fetchone()
        if not ticket:
            return
        ticket_id, version_id, document, version, reviewer, category = ticket
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
        db.execute("SELECT 1 FROM campus_documents WHERE key=%s FOR UPDATE", (document,))
        if not db.execute("""
            UPDATE material_review_tickets t SET index_requested=true
            WHERE t.id=%s AND NOT t.index_requested AND t.status='approved'
        """, (ticket_id,)).rowcount:
            return
        queue_index(db, knowledge.dataset_for(review_index_category(category)),
                    version_id, document, version, str(reviewer), cancel_others=False)


def next_job(db, knowledge):
    """Register every published, currently valid version in its category's dataset, then take one due job."""
    categories = [category for category in INDEXABLE if knowledge.manages(category)]
    datasets = sorted({knowledge.dataset_for(category) for category in categories})
    with db.transaction():
        campus_freshness.refresh(db, today())
    if "过期资料" in knowledge.datasets:
        archive = knowledge.dataset_for("过期资料")
        datasets.append(archive)
        db.execute("""
            INSERT INTO campus_dify_index(dataset_id, version_id)
            SELECT %s,v.id FROM campus_versions v JOIN campus_documents d ON d.key=v.document
            JOIN campus_sources s ON s.key=d.source
            WHERE s.active AND v.state='archived' AND v.category=ANY(%s)
            ON CONFLICT DO NOTHING
        """, (archive, categories))
    queue_approved_review(db, knowledge, categories)
    for category in categories:
        dataset = knowledge.dataset_for(category)
        db.execute("""
            INSERT INTO campus_dify_index(dataset_id, version_id)
            SELECT %s, v.id FROM campus_versions v JOIN campus_documents d ON d.key = v.document
            JOIN campus_sources s ON s.key = d.source
            WHERE s.active AND v.state = 'published' AND v.category = %s
              AND v.effective_on <= %s AND (v.expires_on IS NULL OR v.expires_on >= %s)
            ON CONFLICT DO NOTHING
        """, (dataset, category, today(), today()))
    with db.cursor(row_factory=dict_row) as cursor:
        return cursor.execute("""
            SELECT i.*, v.document, v.version, v.category, v.state, v.title, v.body, v.audience_roles, v.department, v.position,
                   v.keywords, v.search_summary, v.effective_on, v.expires_on, s.active,
                   v.effective_on <= %(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s) AS valid,
                   COALESCE(t.publication_mode='scheduled' AND v.effective_on>%(day)s AND v.state='pending',false) AS scheduled
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
            JOIN campus_documents d ON d.key = v.document JOIN campus_sources s ON s.key = d.source
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            WHERE i.dataset_id = ANY(%(datasets)s) AND i.next_attempt <= now()
              AND NOT (
                  NOT i.ready AND s.active AND v.state='published'
                  AND v.effective_on<=%(day)s AND (v.expires_on IS NULL OR v.expires_on>=%(day)s)
                  AND EXISTS (
                      SELECT 1 FROM campus_wall_observations w
                      WHERE w.catalog_id=i.version_id AND w.index_timed_out_at IS NOT NULL
                  )
              )
            ORDER BY (i.ready AND i.requested_by IS NULL AND s.active AND v.state IN ('published','archived')
                      AND (v.state='archived' OR v.expires_on IS NULL OR v.expires_on >= %(day)s)),
                     i.next_attempt, i.version_id LIMIT 1
        """, {"day": today(), "datasets": [str(d) for d in datasets]}).fetchone()


def update_index(db, job, document_id, ready, delay, error=None):
    db.execute("""
        UPDATE campus_dify_index SET document_id = %s, ready = %s, validity_tagged = validity_tagged AND %s,
            next_attempt = now() + make_interval(secs => %s), last_error = %s
        WHERE dataset_id = %s AND version_id = %s
    """, (document_id, ready, ready, delay, error, job["dataset_id"], job["version_id"]))


def version_metadata(job):
    role = "teacher" if job["audience_roles"] == ["teacher"] else "student"
    return {
        "role": role, "publish_status": "archived" if job["state"] == "archived" else "published", "department": job["department"] or "public",
        "position": job["position"] or "public", "category": job["category"],
        "effective_on": job["effective_on"].isoformat(), "expires_on": job["expires_on"].isoformat() if job["expires_on"] else "",
        EFFECTIVE_DAY: job["effective_on"].toordinal(),
        EXPIRES_DAY: job["expires_on"].toordinal() if job["expires_on"] else NEVER_EXPIRES,
    }


def version_retrievable(knowledge, job, document_id, *, day, scope=None, legacy=False):
    marker = str(job["marker"])
    records = knowledge.retrieve(job["title"], [marker], dataset=job["dataset_id"], on_day=day, scope=scope, legacy=legacy)
    return any(matched_segments(records, {str(document_id): (job["version_id"], marker)}))


def retire(db, knowledge, version_id):
    """Take a version out of its libraries: remove its documents, then forget its index rows.

    ``synchronize`` does the same over a few rounds once a version is no longer wanted. A rollback
    to a knowledge checkpoint removes the version row itself, so it calls this while it holds the
    index lock and the indexing loop is not running.
    """
    for marker, dataset, document_id in db.execute(
            "SELECT marker, dataset_id, document_id FROM campus_dify_index WHERE version_id=%s",
            (version_id,)).fetchall():
        matches = set(knowledge.find_documents(f"ssap-{marker}", dataset=dataset))
        if document_id:
            matches.add(document_id)
        for match in matches:
            knowledge.remove_document(match, dataset=dataset)
    db.execute("DELETE FROM campus_dify_index WHERE version_id=%s", (version_id,))


def synchronize(db, knowledge, job):
    marker = job["marker"]
    name = f"ssap-{marker}"
    document_id = job["document_id"]
    # A version filed under another category belongs to another library. Its row here is left over
    # from the move and is dropped like a withdrawn one; the indexer registers the version in the
    # new library on its next round.
    target = "过期资料" if job["state"] == "archived" else job["category"]
    wrong_library = (target == "过期资料" and target not in knowledge.datasets
                     or job["dataset_id"] != knowledge.dataset_for(target))
    if wrong_library or not wanted(job):
        matches = set(knowledge.find_documents(name, dataset=job["dataset_id"]))
        if document_id:
            matches.add(document_id)
        for match in matches:
            knowledge.remove_document(match, dataset=job["dataset_id"])
        with db.transaction():
            # Keep a new publish request submitted while the remote deletion ran.
            db.execute("SELECT 1 FROM campus_documents WHERE key = %s FOR UPDATE", (job["document"],))
            if not db.execute("""
                DELETE FROM campus_dify_index
                WHERE dataset_id = %s AND version_id = %s
                  AND requested_by IS NOT DISTINCT FROM %s
            """, (job["dataset_id"], job["version_id"], job["requested_by"])).rowcount:
                update_index(db, job, None, False, 0)
        return

    dataset = job["dataset_id"]
    if not document_id:
        matches = knowledge.find_documents(name, dataset=dataset)
        if matches:
            document_id, *duplicates = matches
            for duplicate in duplicates:
                knowledge.remove_document(duplicate, dataset=dataset)
        else:
            document_id = knowledge.add_document(name, job["title"], job["body"], dataset=dataset,
                                                search_summary=job["search_summary"], keywords=job["keywords"])
        update_index(db, job, document_id, False, 2)
        return

    remote = knowledge.request("GET", f"/documents/{document_id}", missing=True, dataset=dataset)
    if remote is None:
        update_index(db, job, None, False, 2, "Dify 文档不存在，等待重新创建")
        return
    if remote["name"] != name:
        raise KnowledgeError("Dify 文档名称与索引记录不匹配")
    status = remote["indexing_status"]
    if status == "error":
        knowledge.remove_document(document_id, dataset=dataset)
        update_index(db, job, None, False, 60, "Dify 索引失败，请检查嵌入服务和文档索引日志")
        return
    if status != "completed":
        update_index(db, job, document_id, False, 5)
        return
    if not remote["enabled"] or remote["archived"]:
        update_index(db, job, document_id, False, 60, "Dify 文档已停用或归档")
        return

    metadata = version_metadata(job)
    current_metadata = remote.get("doc_metadata") or ()
    fields = {item["name"]: item["value"] for item in current_metadata}
    expected = dict(metadata, **{METADATA: str(marker), VERSION_ID_METADATA: str(job["version_id"])})
    changed = any(fields.get(key) != value for key, value in expected.items())
    if changed or not job["ready"] or not job["validity_tagged"] or (job["requested_by"] and job["valid"]):
        update_index(db, job, document_id, False, 60)
        knowledge.set_marker(document_id, marker, dataset=dataset, version_id=job["version_id"],
                             metadata=metadata, existing=current_metadata)
        if not version_retrievable(knowledge, job, document_id, day=max(today(), job["effective_on"]),
                                   legacy=job["state"] == "archived"):
            raise KnowledgeError("Dify 已生成索引，但未通过带权限条件的混合检索验证")

    with db.transaction(), db.cursor(row_factory=dict_row) as cursor:
        # Lock in the same order as the publisher. Remote calls finish before taking these locks.
        cursor.execute("""
            SELECT s.active FROM campus_documents d JOIN campus_sources s ON s.key = d.source
            WHERE d.key = %s FOR UPDATE OF d FOR SHARE OF s
        """, (job["document"],))
        active = cursor.fetchone()["active"]
        current = cursor.execute("""
            SELECT i.requested_by, v.state, v.category, v.effective_on,
                   v.effective_on <= %(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s) AS valid,
                   COALESCE(t.publication_mode='scheduled' AND v.effective_on>%(day)s AND v.state='pending',false) AS scheduled
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            WHERE i.dataset_id=%(dataset)s AND i.version_id=%(version_id)s
        """, dict(day=today(), dataset=job["dataset_id"], version_id=job["version_id"])).fetchone()
        if current["state"] != job["state"] or not wanted(dict(current, active=active)):
            update_index(db, job, document_id, False, 0)
            return
        db.execute("UPDATE campus_dify_index SET validity_tagged=true WHERE dataset_id=%s AND version_id=%s",
                   (dataset, job["version_id"]))
        if current["scheduled"]:
            db.execute("""
                UPDATE campus_dify_index SET ready=true, document_id=%s, last_error=NULL, next_attempt=%s
                WHERE dataset_id=%s AND version_id=%s
            """, (document_id, datetime.combine(current["effective_on"], time.min, CAMPUS_TIME), dataset, job["version_id"]))
            return
        if current["requested_by"] and activate_version(db, job["document"], job["version_id"]):
            audit(db, "publish", f'{job["document"]}:{job["version"]}', current["requested_by"])
            db.execute("""
                UPDATE campus_dify_index SET requested_by=NULL, next_attempt=now()
                WHERE dataset_id=%s AND version_id=%s
            """, (dataset, job["version_id"]))
            db.execute("""
                UPDATE campus_dify_index i SET next_attempt=now()
                FROM campus_versions v WHERE v.id=i.version_id AND v.superseded_by=%s
            """, (job["version_id"],))
        update_index(db, job, document_id, True, 300)


def synchronize_one(knowledge):
    with connect() as db:
        db.autocommit = True
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (INDEX_LOCK,)).fetchone()[0]:
            return False
        job = next_job(db, knowledge)
        if job is None:
            return False
        try:
            synchronize(db, knowledge, job)
        except DIFY_ERRORS as error:
            message = str(error) if isinstance(error, KnowledgeError) else "Dify API 回复格式与预期不一致"
            db.execute("""
                UPDATE campus_dify_index SET next_attempt = now() + interval '60 seconds', last_error = %s
                WHERE dataset_id = %s AND version_id = %s
            """, (message, job["dataset_id"], job["version_id"]))
            logger.warning("Dify 索引同步失败，资料版本 %s。%s", job["version_id"], message)
        return True


async def run(knowledge, stopped):
    while not stopped.is_set():
        try:
            worked = await asyncio.to_thread(synchronize_one, knowledge)
        except OperationalError:
            logger.warning("Dify 索引任务暂时无法连接 PostgreSQL")
            worked = False
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1 if worked else 3)
        except TimeoutError:
            continue
