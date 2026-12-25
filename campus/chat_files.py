"""Short-lived conversation materials, and authorized handoff to the existing archive."""
import asyncio
from hashlib import sha256
from pathlib import PurePath
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

import campus.history as campus_history
import campus.intake as campus_intake
import campus.material_review as review
from identity import connect

TABLES = {".xlsx", ".csv"}


def is_table(filename):
    return PurePath(filename).suffix.lower() in TABLES


def add(db, user, scope, conversation_id, filename, content, body, kind, archive_requested):
    if conversation_id is None:
        conversation_id = uuid4()
        db.execute("INSERT INTO conversations(id,account_id,role) VALUES(%s,%s,%s)",
                   campus_history.owner(user, conversation_id))
    else:
        campus_history.require(db, user, conversation_id, lock=True)
    count = db.execute("""
        SELECT count(*) FROM chat_attachments WHERE conversation_id=%s AND expires_at>now()
        AND access_scope=%s AND NOT revoked
    """, (conversation_id, Jsonb(campus_history.access_scope(scope)))).fetchone()[0]
    if count >= 3:
        raise HTTPException(409, "每个对话最多三份有效附件，请先移除已有附件")
    fingerprint = sha256(content).hexdigest()
    attachment_id = uuid4()
    db.execute("""
        INSERT INTO chat_attachments(id,conversation_id,department,access_scope,filename,fingerprint,kind,body,original,archive_requested)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (attachment_id, conversation_id, scope["department"], Jsonb(campus_history.access_scope(scope)),
          filename, fingerprint, kind, body, content if archive_requested else None, archive_requested))
    return {"id": str(attachment_id), "conversation_id": str(conversation_id), "filename": filename,
            "kind": kind, "table": is_table(filename)}


def active(db, user, scope, conversation_id, ids=None):
    campus_history.require(db, user, conversation_id, lock=True)
    rows = db.execute("""
        SELECT id, filename, kind, body FROM chat_attachments
        WHERE conversation_id=%s AND access_scope=%s AND expires_at>now() AND NOT revoked
          AND (%s::uuid[] IS NULL OR id=ANY(%s::uuid[]))
        ORDER BY expires_at DESC,id LIMIT 3
    """, (conversation_id, Jsonb(campus_history.access_scope(scope)), ids, ids)).fetchall()
    if ids and len(rows) != len(ids):
        raise HTTPException(404, "附件不存在、已过期或当前账号无权使用")
    return [dict(id=str(key), name=name, kind=kind, text=body) for key, name, kind, body in rows]


def original(db, user, scope, attachment_id, *, for_archive=False):
    row = db.execute("""
        SELECT a.id,a.filename,a.fingerprint,a.original
        FROM chat_attachments a JOIN conversations c ON c.id=a.conversation_id
        WHERE a.id=%s AND c.account_id=%s AND c.role=%s AND a.access_scope=%s
          AND a.expires_at>now() AND NOT a.revoked AND (NOT %s OR a.archive_requested)
    """, (attachment_id, user["account_id"], user["role"], Jsonb(campus_history.access_scope(scope)), for_archive)).fetchone()
    if not row:
        raise HTTPException(404, "附件不存在、已过期或当前账号无权使用")
    return row


def archive(db, user, scope, row, origin):
    from io import BytesIO
    from fastapi import UploadFile

    attachment_id, filename, fingerprint, content = row
    account = user["account_id"]
    department = scope["department"]
    if is_table(filename):
        raise HTTPException(422, "请在表格导入区确认字段与统计期间")
    identity = f"chat-archive:{account}:{department}:{fingerprint}"
    # A session lock spans intake's commit and its bounded Dify request.
    db.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (identity,))
    try:
        receipt = db.execute("""
            SELECT document,ticket_id FROM chat_archive_receipts
            WHERE account_id=%s AND department=%s AND fingerprint=%s
        """, (account, department, fingerprint)).fetchone()
        if receipt:
            document, ticket_id = receipt
            if ticket_id is None:
                pending = db.execute("""
                    SELECT id FROM material_review_tickets WHERE document=%s ORDER BY id DESC LIMIT 1
                """, (document,)).fetchone()
                ticket_id = pending[0] if pending else None
            if ticket_id is not None:
                complete_archive(db, account, department, fingerprint, attachment_id, ticket_id)
                return {"ticket_id": str(ticket_id), "created": False}
        if content is None:
            raise HTTPException(422, "此附件只授权用于当前对话")
        source = campus_intake.default_source(db, account, department=department)
        if not source:
            raise HTTPException(403, "当前没有可提交资料的已登记来源")
        if not receipt:
            document = "chat-" + sha256(identity.encode()).hexdigest()[:40]
            db.execute("""
                INSERT INTO chat_archive_receipts(account_id,department,fingerprint,document)
                VALUES(%s,%s,%s,%s)
            """, (account, department, fingerprint, document))
        result = campus_intake.submit(db, account, source_id=source, version="v1", document=document,
                                     origin=origin, upload=UploadFile(BytesIO(content), filename=filename), version_explicit=True)
        complete_archive(db, account, department, fingerprint, attachment_id, result["ticket_id"])
        return result
    finally:
        # The request-level connection owns the lock. Closing also releases it after SQL failures.
        if db.info.transaction_status.name != "INERROR":
            db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (identity,))


def complete_archive(db, account, department, fingerprint, attachment_id, ticket_id):
    db.execute("""
        UPDATE chat_archive_receipts SET ticket_id=%s WHERE account_id=%s AND department=%s AND fingerprint=%s
    """, (ticket_id, account, department, fingerprint))
    db.execute("UPDATE chat_attachments SET original=NULL WHERE id=%s", (attachment_id,))


def purge():
    with connect() as db:
        db.execute("DELETE FROM chat_attachments WHERE expires_at<=now() OR revoked")


async def cleanup(stopped):
    while not stopped.is_set():
        await asyncio.to_thread(purge)
        try:
            await asyncio.wait_for(stopped.wait(), timeout=600)
        except TimeoutError:
            continue
