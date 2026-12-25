"""Teacher-side manual editing of a college's student growth records.

The portrait page shows one student's growth records; a teacher of that student's college may add,
correct or delete a record there. Writes go through ``ssap_teacher_record_edit`` (migration
004), which checks the caller's college itself and logs every change in ``campus_record_changes``.
The trigger on ``campus_student_records`` marks the cached portrait dirty, so the next portrait view
regenerates instead of serving stale text.
"""
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

import campus.material_review as campus_material_review
import campus.security as security
import identity

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/staff/portraits/records")
teacher = identity.require_role("teacher")

# The record kinds a teacher may write here. Contact details and dated activities live elsewhere;
# the restricted business kinds are included because a teacher of the college holds the highest
# data permission of the college (2026-12-19).
RECORD_FIELDS = {
    "grades": "成绩", "credits": "学分", "courses": "选课", "research": "科研",
    "competitions": "竞赛", "awards": "获奖", "student_work": "学生工作", "practice": "实习实践",
    "discipline": "处分", "hardship": "困难认定", "funding": "资助申请与审核", "disbursement": "实际发放",
}
TERM_PATTERN = re.compile(r"^\d{4}-[12]$")
MAX_ITEM = 500
MAX_VALUE = 1000
MAX_ATTRS = 30
MAX_ATTR_KEY = 40
MAX_ATTR_VALUE = 500


class RecordKey(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    login: str = Field(min_length=1, max_length=128)
    field: str = Field(min_length=1, max_length=30)
    term: str = Field(min_length=1, max_length=20)
    item: str = Field(min_length=1, max_length=MAX_ITEM)


class RecordInput(RecordKey):
    value: str = Field(default="", max_length=MAX_VALUE)
    attrs: dict[str, str] = Field(default_factory=dict)


class RecordUpdate(RecordInput):
    original: RecordKey


def check_key(field, term, item, value="", attrs=None):
    if field not in RECORD_FIELDS:
        raise HTTPException(422, "记录类别不在可编辑范围内")
    if not TERM_PATTERN.fullmatch(term or ""):
        raise HTTPException(422, "学期应为 YYYY-1 或 YYYY-2")
    if not (item or "").strip() or len(item) > MAX_ITEM:
        raise HTTPException(422, f"请填写项目名称（不超过 {MAX_ITEM} 字）")
    if len(value or "") > MAX_VALUE:
        raise HTTPException(422, f"结果不超过 {MAX_VALUE} 字")
    attrs = attrs or {}
    if len(attrs) > MAX_ATTRS:
        raise HTTPException(422, f"属性最多 {MAX_ATTRS} 项")
    for key, val in attrs.items():
        if not isinstance(key, str) or not key.strip() or len(key) > MAX_ATTR_KEY:
            raise HTTPException(422, f"属性名称不超过 {MAX_ATTR_KEY} 字")
        if not isinstance(val, str) or len(val) > MAX_ATTR_VALUE:
            raise HTTPException(422, f"属性取值不超过 {MAX_ATTR_VALUE} 字")


def locked_session(db, request, user):
    if identity.session_user(db, request, lock=True) != user:
        raise HTTPException(401, "会话已变化，请重新登录")


def state(db, login):
    """One student's records and recent changes. The roster function limits the login to the
    teacher's own college (and active students)."""
    row = db.execute("""
        SELECT person_id, login, name, info FROM ssap_college_roster() WHERE login=%s
    """, (login,)).fetchone()
    if not row:
        raise HTTPException(403, "学生不在本学院有效名册中")
    person_id, student_login, name, info = row
    info = info or {}
    records = []
    with db.cursor(row_factory=dict_row) as cur:
        for record in cur.execute("""
            SELECT r.term, r.field, r.item, r.value, r.attrs, r.data_date,
                   coalesce(b.source, '') AS source
            FROM campus_student_records r
            LEFT JOIN campus_profile_batches b ON b.id=r.batch
            WHERE r.person_id=%s ORDER BY r.term DESC, r.field, r.item
        """, (person_id,)):
            records.append({
                "term": record["term"], "field": record["field"], "item": record["item"],
                "value": record["value"], "attrs": record["attrs"] or {},
                "data_date": record["data_date"], "source": record["source"],
            })
        history = cur.execute("SELECT * FROM ssap_record_history(%s)", (person_id,)).fetchall()
    return {
        "student": {
            "login": student_login, "name": name or "",
            "grade": info.get("grade") or "", "major": info.get("major") or "",
            "classroom": info.get("class_name") or "",
        },
        "fields": RECORD_FIELDS,
        "records": records,
        "history": history,
    }


def write(db, payload):
    try:
        return db.execute("SELECT ssap_teacher_record_edit(%s)", (Jsonb(payload),)).fetchone()[0]
    except psycopg.Error as exc:
        code = exc.sqlstate
        message = exc.diag.message_primary if exc.diag else ""
        if code == "42501":
            raise HTTPException(403, message or "没有修改权限") from None
        if code == "P0002":
            raise HTTPException(404, message or "记录不存在") from None
        if code == "23505":
            raise HTTPException(409, "该学生已有相同学期、类别和项目的记录") from None
        if code == "22023":
            raise HTTPException(422, message or "内容不符合要求") from None
        logger.exception("手动编辑学生档案失败")
        raise HTTPException(500, "保存失败，请稍后重试") from None


def respond(payload):
    return JSONResponse(jsonable_encoder(payload), headers={"Cache-Control": "private, no-store"})


@router.get("")
def records(request: Request, login: str = Query(min_length=1, max_length=128), user=Depends(teacher)):
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        return respond(state(db, login))


@router.post("")
def add(item: RecordInput, request: Request, user=Depends(teacher)):
    campus_material_review.check_origin(request)
    check_key(item.field, item.term, item.item, item.value, item.attrs)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        write(db, {"action": "insert", **item.model_dump()})
        return respond(state(db, item.login))


@router.put("")
def correct(item: RecordUpdate, request: Request, user=Depends(teacher)):
    campus_material_review.check_origin(request)
    check_key(item.field, item.term, item.item, item.value, item.attrs)
    check_key(item.original.field, item.original.term, item.original.item)
    if item.original.login != item.login:
        raise HTTPException(422, "修改前后必须是同一名学生")
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        write(db, {
            "action": "update", "login": item.login, "field": item.field, "term": item.term,
            "item": item.item, "value": item.value, "attrs": item.attrs,
            "original": item.original.model_dump(include={"field", "term", "item"}),
        })
        return respond(state(db, item.login))


@router.delete("")
def remove(request: Request, login: str = Query(min_length=1, max_length=128),
           field: str = Query(min_length=1, max_length=30), term: str = Query(min_length=1, max_length=20),
           item: str = Query(min_length=1, max_length=MAX_ITEM), user=Depends(teacher)):
    campus_material_review.check_origin(request)
    field, term, item = field.strip(), term.strip(), item.strip()
    check_key(field, term, item)
    with security.connect_as(user) as db:
        locked_session(db, request, user)
        write(db, {"action": "delete", "login": login, "field": field, "term": term, "item": item})
        return respond(state(db, login))
