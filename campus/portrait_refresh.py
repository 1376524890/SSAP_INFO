"""Commit notifications wake one consumer per app. Dify schedules recovery of missed work."""
import asyncio
import logging
import os
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException
import psycopg
from psycopg.types.json import Jsonb

import campus.portrait as campus_portrait
import campus.security as campus_security
import identity

logger = logging.getLogger(__name__)


@contextmanager
def worker():
    with identity.connect() as db:
        campus_security.bind_portrait_worker(db)
        yield db


def refresh(wanted=None):
    ticket = uuid4()
    with worker() as db:
        row = db.execute("""
            WITH next_job AS (
                SELECT person_id FROM campus_student_data_state
                WHERE portrait_version<data_version AND retry_at<=now()
                  AND (lease_until IS NULL OR lease_until<=now())
                  AND (%s::bigint IS NULL OR person_id=%s)
                ORDER BY retry_at,person_id LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE campus_student_data_state s SET lease=%s,lease_until=now()+interval '10 minutes'
            FROM next_job j WHERE j.person_id=s.person_id RETURNING s.person_id,s.data_version
        """, (wanted, wanted, ticket)).fetchone()
        if not row:
            return False
        uid, version = row
        source = db.execute("SELECT ssap_portrait_input(%s,%s)", (uid, ticket)).fetchone()[0]
        if source is None:
            raise RuntimeError("无法读取本次档案更新的授权数据")
    # No connection or row lock is held while the workflow is running.
    key = (uid, version, ticket)
    try:
        snapshot = campus_portrait.assemble(uid, source, list(campus_portrait.FIELDS),
                                           ["经历之间的联系与证据局限"], "teacher", False, source["records"],
                                           source.get("activities") or [])
        result = campus_portrait.render(snapshot, campus_portrait.analyse(snapshot))
    except Exception as exc:
        with worker() as db:
            db.execute("""
                UPDATE campus_student_data_state SET lease=NULL,lease_until=NULL,failures=failures+1,
                    last_error=%s,retry_at=now()+interval '1 hour' * (1 << least(failures,4))
                WHERE person_id=%s AND data_version=%s AND lease=%s
            """, (type(exc).__name__, *key))
        raise
    with worker() as db:
        db.execute("""
            UPDATE campus_student_data_state SET portrait=%s,portrait_version=data_version,
                generated_at=clock_timestamp(),lease=NULL,lease_until=NULL,failures=0,last_error=NULL
            WHERE person_id=%s AND data_version=%s AND lease=%s AND lease_until>now()
        """, (Jsonb(result), *key))
    return True


def cached(db, login):
    row = db.execute("""
        SELECT r.person_id,s.state,s.portrait,s.generated_at
        FROM ssap_college_roster() r JOIN LATERAL ssap_portrait_status(r.person_id) s ON true
        WHERE r.login=%s
    """, (login,)).fetchone()
    if not row:
        raise HTTPException(403, "学生不在本院有效名册中")
    return row


async def listen(wake):
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"], autocommit=True) as db:
                await db.execute("LISTEN ssap_portrait_dirty")
                wake.set()
                async for _ in db.notifies():
                    wake.set()
        except psycopg.OperationalError:
            logger.exception("成长档案通知连接中断，等待重新连接")
            await asyncio.sleep(15)


async def run(stopped, wake):
    listener = asyncio.create_task(listen(wake))
    try:
        while not stopped.is_set():
            await wake.wait()
            wake.clear()
            if stopped.is_set():
                break
            await asyncio.sleep(2)
            while not stopped.is_set():
                try:
                    if not await asyncio.to_thread(refresh):
                        break
                except psycopg.Error:
                    logger.exception("成长档案队列读写失败，等待调度恢复")
                    break
                except Exception as exc:
                    logger.error("成长档案生成失败，已登记重试，错误类型 %s", type(exc).__name__)
                    await asyncio.sleep(2)
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
