"""Server-owned conversations and Dify aliases; never trusts ownership from input."""
from datetime import date, datetime
import os
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

import campus_store

MAX_TURNS = 100


def provider_user(db, user, app):
    # Separate database deployment = separate environment; logical key, not API secret.
    env_names = {
        "route": "DIFY_ROUTER_APP_ID", "answer": "DIFY_ANSWER_APP_ID",
        # Chatflow apps are separate Dify applications per identity space.
        "student_chat": "DIFY_STUDENT_CHAT_APP_ID", "teacher_chat": "DIFY_TEACHER_CHAT_APP_ID",
    }
    if app not in env_names:
        raise ValueError("unknown Dify app: " + app)
    logical_app = os.getenv(env_names[app], "").strip() or "default"
    if len(logical_app) > 128:
        raise ValueError(env_name + " must be at most 128 characters")
    key = (user["account_id"], app + ":" + logical_app)
    query = "SELECT alias FROM dify_end_users WHERE account_id=%s AND app=%s"
    row = db.execute(query, key).fetchone()
    if row is None:
        db.execute("INSERT INTO dify_end_users VALUES(%s,%s,%s) ON CONFLICT(account_id,app) DO NOTHING",
                   (*key, uuid4()))
        row = db.execute(query, key).fetchone()
    return str(row[0])


def owner(user, conversation_id):
    return (conversation_id, user["account_id"], user["role"])


def require(db, user, conversation_id, *, lock=False):
    row = db.execute(
        "SELECT id FROM conversations WHERE id=%s AND account_id=%s AND role=%s" +
        (" FOR UPDATE" if lock else ""), owner(user, conversation_id)).fetchone()
    if not row:
        raise HTTPException(404, "对话不可查看")


def list_conversations(db, user):
    return [{"id": str(i), "updated_at": t} for i, t in db.execute("""
        SELECT id,updated_at FROM conversations WHERE account_id=%s AND role=%s
        ORDER BY updated_at DESC,id LIMIT 50
    """, (user["account_id"], user["role"])).fetchall()]


def read(db, user, conversation_id):
    # Ownership is repeated on the row read to prevent accidental detached queries.
    require(db, user, conversation_id)
    scope = campus_store.profile(db, user)
    rows = db.execute("""
        SELECT t.question,t.answer,t.version_ids,t.insights_department FROM conversation_turns t
        JOIN conversations c ON c.id=t.conversation_id
        WHERE c.id=%s AND c.account_id=%s AND c.role=%s ORDER BY t.id
    """, owner(user, conversation_id)).fetchall()
    needs_evidence = any(ids for _, _, ids, _ in rows)
    # Only IDs are needed: do not read every document body on each history request.
    ids = {i for _, _, items, _ in rows for i in items}
    allowed = campus_store.allowed_ids(db, scope, ids, lock=True) if needs_evidence else set()
    return {"id": str(conversation_id), "turns": [
        {"question": q, "answer": result if set(deps) <= allowed and
         (not department or (scope["insights"] and scope["department"] == department)) else {
             "mode": "unavailable", "status": "unavailable", "answer": "资料或权限已变化，请重新查询。", "sources": [],
         }}
        for q, result, deps, department in rows
    ]}


def dify_conversation(db, user, conversation_id):
    row = db.execute("SELECT dify_conversation_id FROM conversations WHERE id=%s AND account_id=%s AND role=%s",
                     owner(user, conversation_id)).fetchone()
    return (row[0] or "") if row else ""


def latest_clarification(db, user, conversation_id):
    row = db.execute("""
        SELECT t.question, t.answer->>'status' FROM conversation_turns t
        JOIN conversations c ON c.id=t.conversation_id
        WHERE c.id=%s AND c.account_id=%s AND c.role=%s ORDER BY t.id DESC LIMIT 1
    """, owner(user, conversation_id)).fetchone()
    return row[0] if row and row[1] == "clarify" else None


def delete(db, user, conversation_id):
    if not db.execute("DELETE FROM conversations WHERE id=%s AND account_id=%s AND role=%s",
                      owner(user, conversation_id)).rowcount:
        raise HTTPException(404, "对话不可查看")


def json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def append(db, user, conversation_id, question, result, versions, insights_department, dify_conversation_id=""):
    import json

    if conversation_id is None:
        conversation_id = uuid4()
        db.execute("INSERT INTO conversations(id,account_id,role,dify_conversation_id) VALUES(%s,%s,%s,%s)",
                   (*owner(user, conversation_id), dify_conversation_id or None))
    else:
        require(db, user, conversation_id, lock=True)
        db.execute("UPDATE conversations SET updated_at=now(), dify_conversation_id=COALESCE(%s, dify_conversation_id) WHERE id=%s",
                   (dify_conversation_id or None, conversation_id))
    if db.execute("SELECT count(*) FROM conversation_turns WHERE conversation_id=%s",
                  (conversation_id,)).fetchone()[0] >= MAX_TURNS:
        raise HTTPException(409, "此对话已满，请开始新对话。")
    db.execute("""
        INSERT INTO conversation_turns(conversation_id,question,answer,version_ids,insights_department)
        VALUES(%s,%s,%s,%s,%s)
    """, (conversation_id, question, Jsonb(result, dumps=lambda value: json.dumps(value, default=json_default)),
          sorted(versions), insights_department))
    return str(conversation_id)
