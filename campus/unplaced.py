"""The queue of what no entry knew what to do with.

A column nobody recognises, a sheet that reads as no record table, a collected file that could not be
read: none of it is dropped. It is registered here with its own text (``intake_unplaced``), the
information Agent says what it most likely is, and an administrator places it: the column's words are
learned for the next sheet of that kind, the sheet is read again, or the item is dismissed. The Agent
proposes; the platform does what it can verify and leaves the rest to a person.
"""
import logging
import os
import re
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from typing import Literal
from psycopg.types.json import Jsonb

import campus.material_review as campus_material_review
import campus.security as campus_security
import identity
import campus.intake as campus_intake
import campus.profiles as campus_profiles
import campus.records as campus_records
import campus.store as campus_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")
admin_router = APIRouter(prefix="/api/admin")
staff_router = APIRouter(prefix="/api/staff")
ORIGINS = {"record_column": "记录表里不认识的列", "record_sheet": "读不出记录的工作表",
           "collection_failure": "采集失败的页面或附件", "upload": "上传后未能归置"}
# What the Agent is told about each placement it may propose.
PLACEMENTS = {
    "records": "成长记录表（获奖、成绩、学分、选课、竞赛、科研、学生工作、实习实践、处分、困难认定、资助、发放）",
    "activities": "时效性活动安排（考场、考试时间地点、重修上课安排、讲座、日程）",
    "contact": "联系方式（手机、邮箱、QQ）",
    "roster": "账号名册或名册扩展字段（性别、民族、生源地、政治面貌等）",
    "library": "知识资料（政策、规定、通知、办事指引、新闻、通用知识、工作资料）",
    "ignore": "不是资料：合计行、说明文字、页码、填写说明、空白",
}


def register(db, *, origin, filename="", department="", ticket_id=None, job_id=None, locator="", evidence="",
             seen=None, reason="", operator="system"):
    """Put one thing nobody could place on the queue; the same thing twice is one item. The write goes
    through ``ssap_unplaced_register``, which fixes the college to the caller's for a teacher and lets
    the collection loop (no session) register."""
    evidence = (evidence or "")[:4000]
    print_ = sha256(f"{origin}|{filename}|{locator}|{evidence[:500]}".encode()).hexdigest()
    row = db.execute("SELECT ssap_unplaced_register(%s)", (Jsonb({
        "origin": origin, "department": department or "", "filename": (filename or "")[:300],
        "ticket_id": str(ticket_id) if ticket_id else "", "job_id": str(job_id) if job_id else "",
        "locator": (locator or "")[:200], "evidence": evidence, "seen": seen or {}, "reason": (reason or "")[:500],
        "fingerprint": print_, "operator": operator}),)).fetchone()
    return row[0] if row else None


def suggest(item):
    """What the information Agent thinks an item is, asked with the item's own words and the placements it
    may propose; only filtered header names are sent, never cell values."""
    key = os.getenv("DIFY_TABLE_SCHEMA_KEY", "")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        return {}
    headers = (item.get("seen") or {}).get("headers") or []
    sent = [str(h)[:64] for h in headers if h and len(str(h)) <= 64 and not re.search(r"\d{7,}|@", str(h))]
    # Keep cell values and source URLs out of the workflow.
    header = item["evidence"].partition("：")[0] if item["origin"] == "record_column" else ""
    sample = header if header in sent else ""
    try:
        proposal, _ = campus_intake.run_workflow({"mode": "unplaced", "origin": ORIGINS.get(item["origin"], item["origin"]),
                                                 "headers": sent, "placements": PLACEMENTS, "sample": sample},
                                                api_key=key, schema_only=True)
    except (campus_intake.IntakeTimedOut, campus_intake.IntakeRejected, campus_intake.IntakeUnavailable) as error:
        logger.info("待归置 %s 未能得到 Agent 建议：%s", item["id"], error)
        return {}
    if not isinstance(proposal, dict):
        return {}
    placement = proposal.get("placement") if proposal.get("placement") in PLACEMENTS else ""
    kind = proposal.get("kind") if proposal.get("kind") in campus_profiles.ALL_KINDS else ""
    header = proposal.get("header") if proposal.get("header") == sample else ""
    role = proposal.get("role")
    if role not in ("item", "value", "attrs", "login", "name", "term"):
        role = "attrs"
    return {"role": role, "placement": placement, "kind": kind, "header": header,
            "confidence": str(proposal.get("confidence") or "")[:12], "reason": str(proposal.get("reason") or "")[:300]}



def _process_next():
    with identity.connect() as db:
        campus_security._sign(db, "unplaced", "suggest")
        return _one(db)


def _one(db):
    row = db.execute("""SELECT id, origin, filename, locator, evidence, seen, reason FROM intake_unplaced
                        WHERE state='pending' AND suggestion='{}'::jsonb ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
    if not row:
        return False
    item = dict(zip(("id", "origin", "filename", "locator", "evidence", "seen", "reason"), row))
    proposal = suggest(item)
    db.execute("UPDATE intake_unplaced SET suggestion=%s WHERE id=%s", (Jsonb(proposal or {"asked": True}), item["id"]))
    return True


async def run(stopped):
    """Ask the Agent about one pending item per round, in the background."""
    import asyncio
    if os.getenv("SSAP_UNPLACED", "on").strip().lower() in ("off", "false", "0", "no"):
        return
    if not os.getenv("DIFY_TABLE_SCHEMA_KEY") or not os.getenv("DIFY_CHAT_BASE_URL"):
        return
    while not stopped.is_set():
        worked = False
        try:
            worked = await asyncio.to_thread(_process_next)
        except Exception:  # noqa: BLE001 - logged with its trace; the next round reads on
            logger.exception("待归置循环异常")
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1 if worked else 30)
        except TimeoutError:
            continue


def listing(db, state="pending", offset=0, limit=100):
    rows = db.execute("""
        SELECT u.id, u.created_at, u.origin, u.department, u.filename, u.ticket_id, u.job_id, u.locator, u.evidence, u.seen, u.reason,
               u.suggestion, u.state, u.note, u.decided_at, a.login AS decided_by
        FROM intake_unplaced u LEFT JOIN accounts a ON a.id=u.decided_by
        WHERE (%s='' OR u.state=%s) ORDER BY u.id DESC LIMIT %s OFFSET %s""", (state, state, min(limit, 500), offset)).fetchall()
    counts = {name: n for name, n in db.execute("SELECT state, count(*) FROM intake_unplaced GROUP BY state").fetchall()}
    return {"items": [dict(zip(("id", "created_at", "origin", "department", "filename", "ticket_id", "job_id", "locator",
                                "evidence", "seen", "reason", "suggestion", "state", "note", "decided_at", "decided_by"), row),
                         origin_label=ORIGINS.get(row[2], row[2])) for row in rows], "counts": counts}


# ---- Entry points: the administrator sees all, a teacher the items of their own college ------------------

def staff_or_admin(user=Depends(identity.current)):
    if not user:
        raise HTTPException(401, "请登录")
    if user["role"] not in ("teacher", "admin"):
        raise HTTPException(403, "需要教师或管理权限")
    return user


@admin_router.get("/unplaced")
@staff_router.get("/unplaced")
def unplaced(request: Request, state: str = Query("pending", pattern=r"^(|pending|accepted|dismissed)$"),
             offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500), user=Depends(staff_or_admin)):
    with campus_security.connect_as(user) as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "登录已失效")
        return listing(db, state, offset, limit)


class Decide(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    action: Literal["accept", "dismiss", "reask"] = "accept"
    note: str = Field(default="", max_length=500)


@admin_router.post("/unplaced")
@staff_router.post("/unplaced")
def decide(item: Decide, request: Request, user=Depends(staff_or_admin)):
    """Place the chosen items as the Agent suggested (a column's words are learned), dismiss them, or ask
    the Agent again. A teacher may do this for the items of their own college only."""
    campus_material_review.check_origin(request)
    with campus_security.connect_as(user) as db:
        if identity.session_user(db, request, lock=True) != user:
            raise HTTPException(401, "登录已失效")
        ids = sorted(set(item.ids))
        visible = db.execute("""SELECT id FROM intake_unplaced WHERE state='pending' AND id=ANY(%s)
                              ORDER BY id""", (ids,)).fetchall()
        if len(visible) != len(ids):
            raise HTTPException(409, "资料状态已变化，请刷新后重试")
        result = db.execute("SELECT ssap_unplaced_decide(%s,%s,%s)", (ids, item.action, item.note)).fetchone()[0]
        if result["decided"] != len(ids):
            raise HTTPException(409, "资料状态已变化，请刷新后重试")
        counts = listing(db, "pending", 0, 1)["counts"]
    return dict(result, **counts)
