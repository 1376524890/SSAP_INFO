"""Publish and retire indexed versions without making Dify a source of authorization."""
import asyncio
import logging

from psycopg import OperationalError
from psycopg.rows import dict_row

from campus_dify import DIFY_ERRORS, INDEXABLE, INDEX_LOCK, KnowledgeError, matched_segments, review_index_category
from campus_operations import activate_version, audit, queue_index
from campus_store import today
from identity import connect

logger = logging.getLogger(__name__)


def wanted(job):
    return (job["active"] and job["valid"] and review_index_category(job["category"]) in INDEXABLE
            and (job["state"] == "published" or (
                job["state"] in ("pending", "superseded") and job["requested_by"] is not None
            )))


def queue_approved_review(db, knowledge, categories):
    """Recover pending publication requests after startup or a configuration change."""
    review_categories = categories + (["官方入口"] if "办事指引" in categories else [])
    with db.transaction():
        ticket = db.execute("""
            SELECT t.id, t.version_id, t.document, t.version, t.reviewed_by, v.category
            FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id
            JOIN campus_sources s ON s.key=t.source_id
            WHERE NOT t.index_requested AND v.state='pending' AND s.active
              AND v.category=ANY(%s) AND v.effective_on<=%s AND (v.expires_on IS NULL OR v.expires_on>=%s)
              AND NOT EXISTS (SELECT 1 FROM material_review_tickets newer
                  WHERE newer.document=t.document AND newer.id>t.id AND newer.status='approved')
            ORDER BY t.reviewed_at,t.id LIMIT 1
        """, (review_categories, today(), today())).fetchone()
        if not ticket:
            return
        ticket_id, version_id, document, version, reviewer, category = ticket
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
        db.execute("SELECT 1 FROM campus_documents WHERE key=%s FOR UPDATE", (document,))
        if not db.execute("""
            UPDATE material_review_tickets t SET index_requested=true
            WHERE t.id=%s AND NOT t.index_requested AND NOT EXISTS (
                SELECT 1 FROM material_review_tickets newer
                WHERE newer.document=t.document AND newer.id>t.id AND newer.status='approved')
        """, (ticket_id,)).rowcount:
            return
        queue_index(db, knowledge.dataset_for(review_index_category(category)),
                    version_id, document, version, str(reviewer))


def next_job(db, knowledge):
    """Register every published, currently valid version in its category's dataset, then take one due job."""
    categories = [category for category in INDEXABLE if knowledge.manages(category)]
    datasets = sorted({knowledge.dataset_for(category) for category in categories})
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
                   v.effective_on <= %(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s) AS valid
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
            JOIN campus_documents d ON d.key = v.document JOIN campus_sources s ON s.key = d.source
            WHERE i.dataset_id = ANY(%(datasets)s) AND i.next_attempt <= now()
            ORDER BY (i.ready AND i.requested_by IS NULL AND s.active AND v.state = 'published'
                      AND (v.expires_on IS NULL OR v.expires_on >= %(day)s)),
                     i.next_attempt, i.version_id LIMIT 1
        """, {"day": today(), "datasets": [str(d) for d in datasets]}).fetchone()


def update_index(db, job, document_id, ready, delay, error=None):
    db.execute("""
        UPDATE campus_dify_index SET document_id = %s, ready = %s,
            next_attempt = now() + make_interval(secs => %s), last_error = %s
        WHERE dataset_id = %s AND version_id = %s
    """, (document_id, ready, delay, error, job["dataset_id"], job["version_id"]))


def synchronize(db, knowledge, job):
    marker = job["marker"]
    name = f"ssap-{marker}"
    document_id = job["document_id"]
    if not wanted(job):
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

    if not job["ready"]:
        # Metadata the retrieval tool filters on. ``role`` and the scope fields come
        # from the platform row, never from a model; dates are strings because every
        # Dify document metadata field here is created as text.
        audience = job["audience_roles"] or []
        metadata = {
            "role": "teacher" if "teacher" in audience and "student" not in audience else "student",
            "publish_status": "published",
            "department": job["department"] or "public",
            "position": job["position"] or "public",
            "category": job["category"],
            "effective_on": job["effective_on"].isoformat() if job["effective_on"] else "",
            "expires_on": job["expires_on"].isoformat() if job["expires_on"] else "",
        }
        knowledge.set_marker(document_id, marker, dataset=dataset, version_id=job["version_id"], metadata=metadata)
        records = knowledge.retrieve(job["title"], [marker], dataset=dataset)
        if not list(matched_segments(records, {str(document_id): (job["version_id"], str(marker))})):
            raise KnowledgeError("Dify 已生成索引，但未通过带权限条件的混合检索验证")

    with db.transaction(), db.cursor(row_factory=dict_row) as cursor:
        # Lock in the same order as the publisher. Remote calls finish before taking these locks.
        cursor.execute("""
            SELECT s.active FROM campus_documents d JOIN campus_sources s ON s.key = d.source
            WHERE d.key = %s FOR UPDATE OF d FOR SHARE OF s
        """, (job["document"],))
        active = cursor.fetchone()["active"]
        current = cursor.execute("""
            SELECT i.requested_by, v.state, v.category,
                   v.effective_on <= %s AND (v.expires_on IS NULL OR v.expires_on >= %s) AS valid
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
            WHERE i.dataset_id = %s AND i.version_id = %s
        """, (today(), today(), job["dataset_id"], job["version_id"])).fetchone()
        if not wanted(dict(current, active=active)):
            update_index(db, job, document_id, False, 0)
            return
        if current["requested_by"]:
            activate_version(db, job["document"], job["version_id"])
            audit(db, "publish", f'{job["document"]}:{job["version"]}', current["requested_by"])
            db.execute("""
                UPDATE campus_dify_index SET requested_by = NULL, next_attempt = now()
                WHERE version_id IN (SELECT id FROM campus_versions WHERE document = %s)
            """, (job["document"],))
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
