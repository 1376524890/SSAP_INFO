"""Knowledge-base checkpoints: a recorded state of the libraries to return to.

The platform approves some review tickets itself (campus_material_review.settle_automatically), and
nobody read those pages. So a bulk import of them starts from a checkpoint that lists every version
the libraries held at that moment. Restoring the checkpoint takes the libraries back to it: exactly
the automatic approvals the checkpoint did not contain are undone — their documents leave Dify,
their versions are removed and their tickets return to the queue — while every other change made
since, approvals and withdrawals by people included, is left alone.

PostgreSQL is the source of truth and Dify holds derived copies, so a checkpoint is a list of
version ids. Operators reach this through ``scripts/auto_approve_reviews.py``.
"""
from psycopg.types.json import Jsonb

import campus.indexing as campus_indexing
import campus.operations as operations
from campus.dify import INDEX_LOCK


def snapshot(db):
    """The versions the libraries hold or are about to hold — published, or approved and waiting
    for their index — with their state, the same counted per source and category, and the size of
    each library as the platform last verified it."""
    rows = db.execute("""
        SELECT v.id, v.state, s.name, v.category FROM campus_versions v
        JOIN campus_documents d ON d.key=v.document JOIN campus_sources s ON s.key=d.source
        WHERE v.state='published' OR (v.state='pending' AND EXISTS (
            SELECT 1 FROM material_review_tickets t WHERE t.version_id=v.id AND t.status='approved'))
        ORDER BY v.id
    """).fetchall()
    counts = {}
    for _, _, source, category in rows:
        counts.setdefault(source, {}).setdefault(category, 0)
        counts[source][category] += 1
    libraries = dict(db.execute("""
        SELECT dataset_id::text, count(*) FROM campus_dify_index WHERE ready GROUP BY dataset_id
    """).fetchall())
    return {"versions": {str(row[0]): row[1] for row in rows}, "counts": counts, "libraries": libraries}


def create(db, account_id, name, note=""):
    """Record the libraries as they are now and return the checkpoint's id. The caller commits."""
    state = snapshot(db)
    checkpoint = db.execute("""
        INSERT INTO knowledge_checkpoints(name, note, created_by, versions, counts)
        VALUES (%s,%s,%s,%s,%s) RETURNING id
    """, (name, note, account_id, Jsonb(state["versions"]),
          Jsonb({"by_source": state["counts"], "libraries": state["libraries"]}))).fetchone()[0]
    operations.audit(db, "knowledge-checkpoint", str(checkpoint), str(account_id))
    return checkpoint


def get(db, checkpoint_id):
    row = db.execute("""
        SELECT id, name, note, created_at, versions, counts FROM knowledge_checkpoints WHERE id=%s
    """, (checkpoint_id,)).fetchone()
    if not row:
        raise LookupError(f"知识库检查点 {checkpoint_id} 不存在")
    return row


def automatic_since(db, checkpoint):
    """The automatic approvals the checkpoint does not hold, latest first."""
    return db.execute("""
        SELECT t.id, t.document, t.version_id, v.state, t.material->>'title', v.category, s.name
        FROM material_review_tickets t JOIN campus_versions v ON v.id=t.version_id
        JOIN campus_documents d ON d.key=t.document JOIN campus_sources s ON s.key=d.source
        WHERE t.auto_approved AND t.status='approved'
          AND NOT (v.id = ANY(%s))
        ORDER BY t.reviewed_at DESC, t.id DESC
    """, ([int(key) for key in checkpoint[4]],)).fetchall()


def compare(db, checkpoint):
    """What the libraries hold beyond the checkpoint, and what they held that is gone. Each entry
    is (source, category) with a count; among the additions, ``automatic`` tells how many the
    platform approved by itself."""
    held = {int(key) for key in checkpoint[4]}
    current = {int(key) for key in snapshot(db)["versions"]}
    facts = {row[0]: row[1:] for row in db.execute("""
        SELECT v.id, s.name, v.category, EXISTS (SELECT 1 FROM material_review_tickets t
            WHERE t.version_id=v.id AND t.auto_approved AND t.status='approved')
        FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        JOIN campus_sources s ON s.key=d.source WHERE v.id = ANY(%s)
    """, (sorted(current ^ held),)).fetchall()}
    added, removed = {}, {}
    for version_id in current - held:
        source, category, automatic = facts[version_id]
        added[(source, category, automatic)] = added.get((source, category, automatic), 0) + 1
    for version_id in held - current:
        source, category, _ = facts.get(version_id, ("已删除的版本", "", False))
        removed[(source, category)] = removed.get((source, category), 0) + 1
    return {"added": added, "removed": removed, "held": len(held), "current": len(current)}


def restore(db, knowledge, checkpoint_id, operator, *, only=None):
    """Undo the automatic approvals the checkpoint does not hold. The caller commits.

    One transaction under the index lock, so the indexing loop cannot be half way through a version
    while its documents are removed. Should Dify fail half way, nothing is committed, and the loop
    re-creates any document that is already gone.
    """
    db.execute("SELECT pg_advisory_xact_lock(%s)", (INDEX_LOCK,))
    checkpoint = get(db, checkpoint_id)
    note = f"已回滚到知识库检查点「{checkpoint[1]}」，等待人工审核"
    outcomes = []
    for ticket_id, document, version_id, state, title, _, _ in automatic_since(db, checkpoint):
        if only and ticket_id not in only:
            continue
        if state not in ("published", "pending"):
            outcomes.append({"id": ticket_id, "title": title, "undone": False, "reason": "已撤回或已被新版本替换"})
            continue
        if db.execute("""
            SELECT 1 FROM campus_versions WHERE superseded_by=%s
            UNION ALL SELECT 1 FROM campus_wall_observations WHERE catalog_id=%s
            UNION ALL SELECT 1 FROM ssap_catalog_links WHERE catalog_id=%s LIMIT 1
        """, (version_id, version_id, version_id)).fetchone():
            outcomes.append({"id": ticket_id, "title": title, "undone": False, "reason": "被其他版本或数据引用"})
            continue
        # The same lock a decision takes, so nobody approves this document while it is undone.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
        decided = db.execute("""
            SELECT status, auto_approved FROM material_review_tickets WHERE id=%s FOR UPDATE
        """, (ticket_id,)).fetchone()
        if not decided or decided != ("approved", True):
            continue
        campus_indexing.retire(db, knowledge, version_id)
        db.execute("""
            UPDATE material_review_tickets SET status='pending', revision=revision+1, reviewed_by=NULL,
                reviewed_at=NULL, reviewer_note=NULL, reviewer_relation=NULL, version_id=NULL,
                index_requested=false, publication_mode='immediate', auto_approved=false,
                quality_flags=CASE WHEN %s = ANY(quality_flags) THEN quality_flags
                                   ELSE array_append(quality_flags, %s) END
            WHERE id=%s
        """, (note, note, ticket_id))
        # Removed rather than withdrawn: the ticket is to be decided again, and an approval of it
        # must file the version afresh as it did the first time.
        db.execute("DELETE FROM campus_versions WHERE id=%s", (version_id,))
        operations.audit(db, "material-review-rollback", str(ticket_id), operator)
        outcomes.append({"id": ticket_id, "title": title, "undone": True})
    return checkpoint, outcomes


def libraries(knowledge, checkpoint):
    """Each library's live size in Dify beside the size the checkpoint recorded, or None where the
    platform cannot read that library."""
    sizes = {}
    for dataset, recorded in checkpoint[5].get("libraries", {}).items():
        try:
            live = knowledge.size(dataset=dataset) if knowledge else None
        except Exception as error:  # noqa: BLE001 - reported per library, the check is informative
            live = f"无法读取（{type(error).__name__}）"
        sizes[dataset] = (recorded, live)
    return sizes
