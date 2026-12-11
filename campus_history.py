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
    # Chatflow apps are separate Dify applications per identity space.
    env_names = {
        "student_chat": "DIFY_STUDENT_CHAT_APP_ID", "teacher_chat": "DIFY_TEACHER_CHAT_APP_ID",
    }
    if app not in env_names:
        raise ValueError("unknown Dify app: " + app)
    env_name = env_names[app]
    logical_app = os.getenv(env_name, "").strip() or "default"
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


def access_scope(profile):
    return {key: profile[key] for key in ("department", "position", "insights")}


def checked_turns(db, user, conversation_id, profile):
    rows = db.execute("""
        SELECT t.question,t.answer,t.version_ids,t.insights_department,t.access_scope,
          (NOT EXISTS (
              SELECT 1 FROM unnest(t.attachment_ids) AS aid LEFT JOIN chat_attachments a
              ON a.id=aid AND a.conversation_id=c.id AND NOT a.revoked AND a.expires_at>now()
              WHERE a.id IS NULL
          )) AND (NOT (t.answer ? 'analysis') OR EXISTS (
              SELECT 1 FROM campus_analysis_results r WHERE r.id::text=t.answer->'analysis'->>'id'
                AND r.account_id=c.account_id AND r.department=%s
                AND NOT EXISTS (SELECT 1 FROM campus_data_versions v WHERE v.id=ANY(r.version_ids) AND v.revoked)
          )) as data_visible
        FROM conversation_turns t JOIN conversations c ON c.id=t.conversation_id
        WHERE c.id=%s AND c.account_id=%s AND c.role=%s ORDER BY t.id
    """, (profile["department"], *owner(user, conversation_id))).fetchall()
    current = access_scope(profile)
    ids = {i for _, _, items, _, _, _ in rows for i in items}
    allowed = campus_store.allowed_ids(db, profile, ids, lock=True)
    return [
        (question, answer, data_visible and set(deps) <= allowed
         and (prior == current or (prior is None and user["role"] == "student"))
         and (not department or (profile["insights"] and profile["department"] == department)),
         prior is not None)
        for question, answer, deps, department, prior, data_visible in rows
    ]


def read(db, user, conversation_id):
    require(db, user, conversation_id)
    profile = campus_store.profile(db, user)
    return {"id": str(conversation_id), "turns": [
        {"question": question, "answer": answer} if allowed else {
            "question": "此轮对话已隐藏",
            "answer": {"mode": "unavailable", "status": "unavailable",
                       "answer": "资料或权限已变化，请重新查询。", "sources": []},
        }
        for question, answer, allowed, _ in checked_turns(db, user, conversation_id, profile)
    ]}


def dify_conversation(db, user, conversation_id, profile):
    require(db, user, conversation_id, lock=True)
    if not all(allowed and bound for _, _, allowed, bound in checked_turns(db, user, conversation_id, profile)):
        return ""
    row = db.execute("SELECT dify_conversation_id FROM conversations WHERE id=%s AND account_id=%s AND role=%s",
                     owner(user, conversation_id)).fetchone()
    return (row[0] or "") if row else ""


def delete(db, user, conversation_id):
    if not db.execute("DELETE FROM conversations WHERE id=%s AND account_id=%s AND role=%s",
                      owner(user, conversation_id)).rowcount:
        raise HTTPException(404, "对话不可查看")


def json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def append(db, user, conversation_id, question, result, versions, insights_department, dify_conversation_id="", *, scope=None, attachment_ids=()):
    import json

    if conversation_id is None:
        conversation_id = uuid4()
        db.execute("INSERT INTO conversations(id,account_id,role,dify_conversation_id) VALUES(%s,%s,%s,%s)",
                   (*owner(user, conversation_id), dify_conversation_id or None))
    else:
        require(db, user, conversation_id, lock=True)
        db.execute("UPDATE conversations SET updated_at=now(), dify_conversation_id=%s WHERE id=%s",
                   (dify_conversation_id or None, conversation_id))
    if db.execute("SELECT count(*) FROM conversation_turns WHERE conversation_id=%s",
                  (conversation_id,)).fetchone()[0] >= MAX_TURNS:
        raise HTTPException(409, "此对话已满，请开始新对话。")
    db.execute("""
        INSERT INTO conversation_turns(conversation_id,question,answer,version_ids,insights_department,access_scope,attachment_ids)
        VALUES(%s,%s,%s,%s,%s,%s,%s::uuid[])
    """, (conversation_id, question, Jsonb(result, dumps=lambda value: json.dumps(value, default=json_default)),
          sorted(versions), insights_department, Jsonb(access_scope(scope)) if scope is not None else None, list(attachment_ids)))
    return str(conversation_id)
