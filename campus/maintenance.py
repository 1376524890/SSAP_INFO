"""Administrator jobs. Dify receives only batch positions and lifecycle flags."""
import asyncio
from datetime import datetime, timedelta
import json
import logging
import os

from psycopg import OperationalError

import campus.freshness as campus_freshness
import campus.intake as campus_intake
import campus.maintenance_plan as campus_maintenance_plan
from campus.store import CAMPUS_TIME, today
from identity import connect

logger = logging.getLogger(__name__)
LOCK = 7351129092
BATCH = 128


def configured():
    return bool(os.getenv("DIFY_MAINTENANCE_KEY") and os.getenv("DIFY_CHAT_BASE_URL"))


def next_run(frequency, weekday, at_time, now):
    if frequency == "off":
        return None
    local = now.astimezone(CAMPUS_TIME)
    target = datetime.combine(local.date(), at_time, CAMPUS_TIME)
    if frequency == "weekly":
        target += timedelta(days=(weekday - local.isoweekday()) % 7)
    if target <= local:
        target += timedelta(days=7 if frequency == "weekly" else 1)
    return target


def enqueue(db, operation, trigger):
    return db.execute("""INSERT INTO knowledge_runs(operation, trigger_kind)
        VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id""", (operation, trigger)).fetchone()


def claim(db):
    # Only the holder of the session lock can be running. Recover a terminated worker.
    db.execute("""UPDATE knowledge_runs SET state='queued',message='服务重启，复核未完成的资料'
                  WHERE state='running'""")
    schedule = db.execute("""SELECT frequency, weekday, at_time, now() FROM knowledge_schedule
        WHERE next_run<=now() AND frequency<>'off' FOR UPDATE""").fetchone()
    if schedule and configured() and enqueue(db, "both", "scheduled"):
        db.execute("UPDATE knowledge_schedule SET next_run=%s", (next_run(*schedule),))
    return db.execute("""UPDATE knowledge_runs SET state='running',message='核对有效期与索引状态'
        WHERE state='queued' RETURNING id,operation""").fetchone()


def candidates(db, operation):
    # Fetch no document bodies here. Re-read approved text only for due versions.
    return db.execute("""
        WITH checks AS (
            SELECT v.id, v.state,
                (v.freshness_due IS NULL OR v.freshness_due<=%(day)s
                 OR (v.state='published' AND (coalesce(v.expires_on<%(day)s,false)
                     OR coalesce(v.event_cutoff<=now(),false)))
                 OR (v.state='archived' AND v.archive_terms IS NULL)) AS due,
                (v.state<>'published' AND EXISTS (
                    SELECT 1 FROM campus_dify_index i WHERE i.version_id=v.id)) AS indexed
            FROM campus_versions v
            WHERE v.state IN ('published','archived','withdrawn') AND v.wall_observation_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)
              AND NOT EXISTS (SELECT 1 FROM ssap_catalog_links d WHERE d.catalog_id=v.id)
        )
        SELECT id,state,due,indexed FROM checks WHERE
            (state='published' AND due AND %(op)s<>'cleanup') OR
            (%(op)s<>'archive' AND ((state='archived' AND due) OR indexed))
        ORDER BY id
    """, {"op": operation, "day": today()}).fetchall()


def apply_batch(db, operation, rows, proposal):
    archived = removed = requeued = 0
    for offset in proposal["review"]:
        vid, state = rows[offset][:2]
        current = db.execute("SELECT state FROM campus_versions WHERE id=%s FOR UPDATE", (vid,)).fetchone()
        if not current or current[0] != state:
            continue
        campus_freshness.refresh(db, today(), version_id=vid, force=True, archive_only=operation == "archive")
        new = db.execute("SELECT state FROM campus_versions WHERE id=%s", (vid,)).fetchone()[0]
        archived += new == "archived" and state != new
        removed += new == "withdrawn" and state != new
    ids = [rows[i][0] for i in proposal["retire"]]
    if ids:
        requeued = db.execute("""UPDATE campus_dify_index i SET next_attempt=now(),requested_by=NULL
            FROM campus_versions v WHERE v.id=i.version_id AND v.id=ANY(%s)
            AND v.state IN ('archived','withdrawn')""", (ids,)).rowcount
    return archived, removed, requeued


def plan_batch(operation, batch):
    request = {"operation": operation, "items": [
        dict(state=state, due=due, indexed=indexed) for _, state, due, indexed in batch]}
    proposal, run_id = campus_intake.run_workflow(
        request, api_key=os.environ["DIFY_MAINTENANCE_KEY"], schema_only=True)
    expected = campus_maintenance_plan.main(json.dumps(request))
    if json.dumps(proposal, sort_keys=True) != json.dumps(json.loads(expected["proposal"]), sort_keys=True):
        raise ValueError("维护计划与本地权限检查不一致")
    return proposal, run_id


def verify_workflow():
    """Exercise the deployed workflow against a read-only batch of actual due items."""
    with connect() as db:
        rows = candidates(db, "both")[:BATCH]
    _, run_id = plan_batch("both", rows)
    print(run_id)


def execute_job(db, job, operation):
    if not configured():
        raise RuntimeError("缺少维护工作流配置")
    rows = candidates(db, operation)
    db.execute("UPDATE knowledge_runs SET completed=0,total=%s WHERE id=%s", (len(rows), job))
    for start in range(0, max(1, len(rows)), BATCH):
        batch = rows[start:start+BATCH]
        proposal, run_id = plan_batch(operation, batch)
        with db.transaction():
            counts = apply_batch(db, operation, batch, proposal)
            db.execute("""UPDATE knowledge_runs SET completed=completed+%s, archived=archived+%s,
                removed=removed+%s,requeued=requeued+%s,run_id=%s WHERE id=%s""",
                       (len(batch), *counts, run_id, job))
    db.execute("""UPDATE knowledge_runs SET state='done',finished=now(),
        message=CASE WHEN total=0 THEN '没有需要处理的资料'
          WHEN archived+removed+requeued>0 THEN '已更新资料状态，远程索引由同步任务移除'
          ELSE '已完成有效期复核' END WHERE id=%s""", (job,))


def step():
    with connect() as db:
        db.autocommit = True
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            return
        with db.transaction():
            job = claim(db)
        if not job:
            return
        try:
            execute_job(db, *job)
        except Exception:
            logger.exception("知识库维护失败，任务 %s", job[0])
            db.execute("""UPDATE knowledge_runs SET state='failed',finished=now(),
                message='维护未完成，请检查 Dify 工作流和服务日志后重试' WHERE id=%s""", (job[0],))


async def run(stopped):
    while not stopped.is_set():
        try:
            await asyncio.to_thread(step)
        except OperationalError:
            logger.exception("知识库维护暂时无法连接数据库")
        try:
            await asyncio.wait_for(stopped.wait(), timeout=5)
        except TimeoutError:
            continue
