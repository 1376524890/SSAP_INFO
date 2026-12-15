"""Prepare and verify published Dify indexes while the existing workflow still serves requests."""
import os
import sys
from time import monotonic, sleep

from psycopg.rows import dict_row

import campus_dify
from campus_dify import DIFY_ERRORS, EFFECTIVE_DAY, EXPIRES_DAY, INDEX_LOCK, VERSION_ID_METADATA, KnowledgeError
from campus_indexing import synchronize, update_index, version_metadata, version_retrievable
from campus_store import initialize, today
from identity import connect, initialize as initialize_identity

READY = "SSAP_VALIDITY_READY"
# Waiting for the index lock, and the floor for the check itself. The check then gets
# SECONDS_PER_VERSION more for every version it has to verify: each one costs three real
# retrievals on Dify, so a fixed budget runs out on a workspace that has grown past ~150
# versions and reports the version it happened to be on (seen live, 2026-12-15: 270 versions).
CHECK_SECONDS = 600
SECONDS_PER_VERSION = 6


def current_versions(db, knowledge, day):
    rows = db.execute("""
        SELECT v.id, v.document, v.version, v.category
        FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        JOIN campus_sources s ON s.key=d.source
        WHERE s.active AND v.state='published' AND v.effective_on<=%s
          AND (v.expires_on IS NULL OR v.expires_on>=%s)
        ORDER BY v.id
    """, (day, day)).fetchall()
    versions = []
    for version_id, document, version, category in rows:
        index_category = campus_dify.review_index_category(category)
        if knowledge.manages(index_category):
            versions.append((knowledge.dataset_for(index_category), version_id, document, version))
    return versions


def current_job(db, dataset_id, version_id, day):
    with db.cursor(row_factory=dict_row) as cursor:
        return cursor.execute("""
            SELECT i.*, v.document, v.version, v.category, v.state, v.title, v.body, v.audience_roles,
                   v.department, v.position, v.keywords, v.search_summary, v.effective_on, v.expires_on,
                   s.active, v.effective_on<=%(day)s AND (v.expires_on IS NULL OR v.expires_on>=%(day)s) AS valid
            FROM campus_dify_index i JOIN campus_versions v ON v.id=i.version_id
            JOIN campus_documents d ON d.key=v.document JOIN campus_sources s ON s.key=d.source
            WHERE i.dataset_id=%(dataset)s AND i.version_id=%(id)s
        """, {"dataset": dataset_id, "id": version_id, "day": day}).fetchone()


def verify_existing(db, knowledge, job, day, remote):
    dataset_id, document_id = job["dataset_id"], job["document_id"]
    metadata = version_metadata(job)
    scope_keys = ("role", "publish_status", "department", "position") if metadata["role"] == "teacher" else ("role", "publish_status")
    scope = {key: metadata[key] for key in scope_keys}
    if remote["name"] != f"ssap-{job['marker']}":
        raise KnowledgeError("索引记录指向了其他 Dify 文档")
    if not remote["enabled"] or remote["archived"]:
        raise KnowledgeError("Dify 文档已停用或归档")
    if not version_retrievable(knowledge, job, document_id, day=day, scope=scope, legacy=True):
        raise KnowledgeError("现行检索条件无法找到此版本")
    entries = remote.get("doc_metadata") or ()
    stored = {entry["name"]: entry["value"] for entry in entries}
    if str(stored.get(VERSION_ID_METADATA)) != str(job["version_id"]):
        raise KnowledgeError("Dify 文档缺少对应的平台版本编号")
    dates = {key: metadata[key] for key in (EFFECTIVE_DAY, EXPIRES_DAY)}
    if any(stored.get(field) != value for field, value in dates.items()):
        knowledge.set_marker(document_id, job["marker"], dataset=dataset_id, version_id=job["version_id"],
                             metadata=dates, existing=entries)
        if not version_retrievable(knowledge, job, document_id, day=day, scope=scope, legacy=True):
            raise KnowledgeError("补写后现行检索条件无法找到此版本")
    if not version_retrievable(knowledge, job, document_id, day=day, scope=scope):
        raise KnowledgeError("新有效期检索条件无法找到此版本")
    db.execute("UPDATE campus_dify_index SET validity_tagged=true WHERE dataset_id=%s AND version_id=%s",
               (dataset_id, job["version_id"]))
    update_index(db, job, document_id, True, 300)


def prepare(db, knowledge, deadline):
    """Visit every applicable published version, with a common deadline for index creation."""
    day = today()
    pending = current_versions(db, knowledge, day)
    checked = 0
    while pending:
        waiting = []
        for dataset_id, version_id, document, version in pending:
            try:
                if monotonic() >= deadline:
                    raise KnowledgeError("等待索引可检索超时")
                db.execute("""
                    INSERT INTO campus_dify_index(dataset_id, version_id) VALUES (%s,%s) ON CONFLICT DO NOTHING
                """, (dataset_id, version_id))
                job = current_job(db, dataset_id, version_id, day)
                if not (job["active"] and job["valid"] and job["state"] == "published"):
                    continue
                remote = knowledge.request("GET", f"/documents/{job['document_id']}", missing=True,
                                           dataset=dataset_id) if job["document_id"] else None
                if remote and remote["indexing_status"] == "completed" and job["ready"]:
                    verify_existing(db, knowledge, job, day, remote)
                    checked += 1
                    continue
                # Repair or create this one published index using the normal indexing path.
                # Pending approvals and historical versions stay outside the migration.
                if job["requested_by"]:
                    raise KnowledgeError("已有发布请求正在处理，请核对发布状态后重试")
                synchronize(db, knowledge, job)
                waiting.append((dataset_id, version_id, document, version))
            except DIFY_ERRORS as error:
                detail = str(error) if isinstance(error, KnowledgeError) else "Dify 回复结构无效"
                raise KnowledgeError(f"资料 {document} 版本 {version}（{version_id}）：{detail}") from None
        pending = waiting
        if pending:
            sleep(2)
    return checked


def migrate_requests(db, knowledge):
    """Preserve approved and scheduled jobs when replacing managed libraries."""
    for category, target in knowledge.datasets.items():
        db.execute("""
            INSERT INTO campus_dify_index(dataset_id,version_id,requested_by)
            SELECT DISTINCT ON (v.id) %s,v.id,i.requested_by
            FROM campus_dify_index i JOIN campus_versions v ON v.id=i.version_id
            WHERE v.state IN ('pending','superseded') AND v.category=%s
              AND i.dataset_id<>%s AND i.requested_by IS NOT NULL
            ORDER BY v.id,i.next_attempt DESC
            ON CONFLICT (dataset_id,version_id) DO NOTHING
        """, (target, category, target))


def main():
    knowledge = campus_dify.configuration()
    if knowledge is None:
        raise SystemExit("存量索引检查需要已配置的 Dify 知识库")
    with connect() as db:
        db.autocommit = True
        deadline = monotonic() + CHECK_SECONDS
        while not db.execute("SELECT pg_try_advisory_lock(%s)", (INDEX_LOCK,)).fetchone()[0]:
            if monotonic() >= deadline:
                raise SystemExit("无法取得索引任务锁，现有索引仍可继续使用")
            sleep(1)
        with db.transaction():
            initialize_identity(db)
            initialize(db)
            migrate_requests(db, knowledge)
        # Verifying every published version costs three real retrievals each, half an hour on a
        # workspace of a few hundred versions. The operator asked for a plain start; set
        # SSAP_VALIDITY_CHECK=1 to run the full check (after replacing a library, say).
        if os.getenv("SSAP_VALIDITY_CHECK", "") != "1":
            print(f"存量索引检查已跳过（SSAP_VALIDITY_CHECK=1 可开启）；当前有效版本 "
                  f"{len(current_versions(db, knowledge, today()))} 个，索引循环会逐个核对可检索性", flush=True)
            print(READY, flush=True)
            sys.stdin.read()
            return
        try:
            versions = len(current_versions(db, knowledge, today()))
            deadline = monotonic() + CHECK_SECONDS + SECONDS_PER_VERSION * versions
            print(f"存量索引检查：{versions} 个当前有效版本，时限 {CHECK_SECONDS + SECONDS_PER_VERSION * versions} 秒", flush=True)
            checked = prepare(db, knowledge, deadline)
        except KnowledgeError as error:
            raise SystemExit(str(error)) from None
        print(f"存量索引检查通过，共验证 {checked} 个当前有效版本", flush=True)
        print(READY, flush=True)
        # Keep the older indexing worker from overwriting dates during publication.
        # The deployment controller closes stdin after replacing the old app.
        sys.stdin.read()


if __name__ == "__main__":
    main()
