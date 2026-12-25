"""Publish and retire indexed versions without making Dify a source of authorization."""
import asyncio
import logging
import campus.freshness as campus_freshness
from datetime import datetime, time, timedelta

from psycopg import OperationalError
from psycopg.rows import dict_row

from campus.dify import (
    DIFY_ERRORS, EFFECTIVE_DAY, EXPIRES_DAY, INDEXABLE, INDEX_LOCK, METADATA, NEVER_EXPIRES, VERSION_ID_METADATA,
    KnowledgeError, matched_segments, review_index_category,
)
from campus.operations import activate_version, audit, queue_index
from campus.store import CAMPUS_TIME, today
from identity import connect

logger = logging.getLogger(__name__)

# How long an archived version stays in the 过期资料 library. After that it is dropped from Dify
# and found only through the platform's own directory; campus_freshness withdraws it after ten years.
ARCHIVE_CATEGORY = "过期资料"
ARCHIVE_RETENTION_DAYS = 365


def archive_dataset(knowledge):
    """The archive library's id, when the deployment has one."""
    return knowledge.dataset_for(ARCHIVE_CATEGORY) if ARCHIVE_CATEGORY in knowledge.datasets else None


def recently_archived(state, archived_on, day):
    """The archive library keeps a version for a year from the day it was archived, that day included."""
    return state == "archived" and archived_on is not None and 0 <= (day - archived_on).days <= ARCHIVE_RETENTION_DAYS


def wanted(job, knowledge=None, day=None):
    if job["state"] == "archived":
        # Only in the archive library, and only for its first year.
        archive = archive_dataset(knowledge) if knowledge else None
        return bool(archive) and job["dataset_id"] == archive and recently_archived(
            "archived", job.get("archived_on"), day or today())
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
    queue_approved_review(db, knowledge, categories)
    for category in categories:
        dataset = knowledge.dataset_for(category)
        db.execute("""
            INSERT INTO campus_dify_index(dataset_id, version_id)
            SELECT %s, v.id FROM campus_versions v JOIN campus_documents d ON d.key = v.document
            JOIN campus_sources s ON s.key = d.source
            WHERE s.active AND v.state = 'published' AND v.category = %s
              AND NOT EXISTS (SELECT 1 FROM campus_dify_index i WHERE i.dataset_id=%s AND i.version_id=v.id)
              AND v.effective_on <= %s AND (v.expires_on IS NULL OR v.expires_on >= %s)
            ON CONFLICT DO NOTHING
        """, (dataset, category, dataset, today(), today()))
    # Archived material goes to its own library for a year, whatever category it had; after that the
    # synchronize loop removes the document and only the platform directory knows it.
    archive = archive_dataset(knowledge)
    if archive:
        datasets.append(archive)
        db.execute("""
            INSERT INTO campus_dify_index(dataset_id, version_id)
            SELECT %s, v.id FROM campus_versions v JOIN campus_documents d ON d.key = v.document
            JOIN campus_sources s ON s.key = d.source
            WHERE s.active AND v.state = 'archived' AND v.archived_on >= %s
              AND NOT EXISTS (SELECT 1 FROM campus_dify_index i WHERE i.dataset_id=%s AND i.version_id=v.id)
            ON CONFLICT DO NOTHING
        """, (archive, today() - timedelta(days=ARCHIVE_RETENTION_DAYS), archive))
    # One worker, one step per round. The periodic re-check of material that is indexed and wanted
    # comes after all waiting work: publication requests, rows still being indexed, and anything to
    # retire (expired, superseded, inactive source, an archive past its year). Before 2026-12-17 an
    # archived version ranked with new publications and, its re-check long overdue, ahead of it: 567
    # such rows took 30 of 37 rounds and an approved page waited 20 minutes to become searchable.
    # Within each class the row that has waited longest goes first. That order is what keeps the loop
    # fair: every touch moves a row's next turn ahead, so a row that is waiting on Dify (indexing,
    # polled every 5 seconds) cannot hold the loop, as ordering waiting work by version number did for
    # a few minutes on 2026-12-17 (about thirty archived versions moving to the expired library).
    with db.cursor(row_factory=dict_row) as cursor:
        return cursor.execute("""
            SELECT * FROM (
            SELECT i.*, v.document, v.version, v.category, v.state, v.title, v.body, v.audience_roles, v.department, v.position,
                   v.keywords, v.search_summary, v.effective_on, v.expires_on, v.archived_on, s.active,
                   v.effective_on <= %(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s) AS valid,
                   COALESCE(t.publication_mode='scheduled' AND v.effective_on>%(day)s AND v.state='pending',false) AS scheduled,
                   (i.ready AND i.requested_by IS NULL AND s.active
                    AND ((v.state='published' AND v.effective_on<=%(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s))
                         OR (v.state='archived' AND v.archived_on >= %(day)s::date - 365))) AS recheck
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
            ) j
            ORDER BY j.recheck, extract(epoch FROM j.next_attempt), j.version_id LIMIT 1
        """, {"day": today(), "datasets": [str(d) for d in datasets]}).fetchone()


def update_index(db, job, document_id, ready, delay, error=None):
    db.execute("""
        UPDATE campus_dify_index SET document_id = %s, ready = %s, validity_tagged = validity_tagged AND %s,
            next_attempt = now() + make_interval(secs => %s), last_error = %s
        WHERE dataset_id = %s AND version_id = %s
    """, (document_id, ready, ready, delay, error, job["dataset_id"], job["version_id"]))


def version_metadata(job):
    role = "teacher" if job["audience_roles"] == ["teacher"] else "student"
    archived = job["state"] == "archived"
    return {
        "role": role, "publish_status": "archived" if archived else "published", "department": job["department"] or "public",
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
    # A version's place is its category's library, or the archive library once it is archived.
    wrong_library = (knowledge.manages(job["category"])
                     and job["dataset_id"] != (archive_dataset(knowledge) if job["state"] == "archived" else knowledge.dataset_for(job["category"])))
    if wrong_library or not wanted(job, knowledge):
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
        # An archived document is retrieved without the date rule: its dates are in the past by design.
        archived = job["state"] == "archived"
        if not version_retrievable(knowledge, job, document_id, day=max(today(), job["effective_on"]), legacy=archived,
                                   scope={"publish_status": "archived"} if archived else None):
            raise KnowledgeError("Dify 已生成索引，但未通过带权限条件的混合检索验证")

    with db.transaction(), db.cursor(row_factory=dict_row) as cursor:
        # Lock in the same order as the publisher. Remote calls finish before taking these locks.
        cursor.execute("""
            SELECT s.active FROM campus_documents d JOIN campus_sources s ON s.key = d.source
            WHERE d.key = %s FOR UPDATE OF d FOR SHARE OF s
        """, (job["document"],))
        active = cursor.fetchone()["active"]
        current = cursor.execute("""
            SELECT i.requested_by, i.dataset_id, v.state, v.category, v.effective_on, v.archived_on,
                   v.effective_on <= %(day)s AND (v.expires_on IS NULL OR v.expires_on >= %(day)s) AS valid,
                   COALESCE(t.publication_mode='scheduled' AND v.effective_on>%(day)s AND v.state='pending',false) AS scheduled
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            WHERE i.dataset_id=%(dataset)s AND i.version_id=%(version_id)s
        """, dict(day=today(), dataset=job["dataset_id"], version_id=job["version_id"])).fetchone()
        if current["state"] != job["state"] or not wanted(dict(current, active=active), knowledge):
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
