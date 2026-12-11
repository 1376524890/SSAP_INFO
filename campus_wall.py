"""Receive collector snapshots and publish department-level counts."""
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
import json
import unicodedata
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

import campus_store
from campus_insights import MIN_EVENTS

WINDOWS = 4
MAX_BODY = 4 * 1024 * 1024


class Post(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    external_id: str = Field(min_length=1, max_length=160)
    event_day: date
    text: str = Field(min_length=1, max_length=2000)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    schema_version: Literal[1]
    batch_id: UUID
    department: str = Field(min_length=1, max_length=100)
    start: date
    end: date
    revision: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    status: Literal["complete", "partial", "failed"]
    posts: list[Post] = Field(max_length=2000)

    @model_validator(mode="after")
    def check_period(self):
        today = campus_store.today()
        current_week = today - timedelta(days=today.weekday())
        if (self.start.weekday() or not 0 <= (self.end - self.start).days <= 6
                or self.end > today or self.start.year < 2000):
            raise ValueError("批次须覆盖周一到同一周的统计截止日")
        if self.start < current_week and (self.end - self.start).days != 6:
            raise ValueError("已结束的统计周须覆盖完整七天")
        if self.status == "failed" and self.posts:
            raise ValueError("失败批次不得包含事件")
        if any(not self.start <= post.event_day <= self.end for post in self.posts):
            raise ValueError("事件日期超出批次范围")
        return self


def receive(db, batch):
    existing_department = db.execute("""
        SELECT 1 FROM identity_spaces WHERE department=%s
        UNION ALL SELECT 1 FROM campus_access WHERE department=%s LIMIT 1
    """, (batch.department, batch.department)).fetchone()
    if not existing_department:
        raise HTTPException(404, "学院不存在")
    counts = Counter()
    known_ids = {}
    known_text = set()
    for post in sorted(batch.posts, key=lambda row: (row.event_day, row.external_id)):
        normalized = " ".join(unicodedata.normalize("NFKC", post.text).casefold().split())
        if not normalized:
            raise HTTPException(422, "事件正文不能为空")
        item = (post.event_day, normalized)
        if post.external_id in known_ids:
            if known_ids[post.external_id] != item:
                raise HTTPException(422, "事件编号重复且内容冲突")
            continue
        known_ids[post.external_id] = item
        if normalized in known_text:
            continue
        known_text.add(normalized)
        counts[campus_store.classify(normalized)] += 1
    data = batch.model_dump(mode="json")
    data["posts"].sort(key=lambda item: (item["external_id"], item["event_day"], item["text"]))
    digest = sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    received = db.execute("""
        INSERT INTO campus_wall_batches(department,batch_id,period_start,period_end,revision,status,digest,counts)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING batch_id
    """, (batch.department, batch.batch_id, batch.start, batch.end, batch.revision,
          batch.status, digest, Jsonb(dict(counts)))).fetchone()
    if received:
        return {"batch_id": batch.batch_id, "status": batch.status, "duplicate": False}
    prior = db.execute("""
        SELECT digest FROM campus_wall_batches WHERE department=%s AND batch_id=%s
    """, (batch.department, batch.batch_id)).fetchone()
    if not prior or prior[0] != digest:
        raise HTTPException(409, "批次编号或周次修订号已被不同数据使用")
    return {"batch_id": batch.batch_id, "status": batch.status, "duplicate": True}


def overview(db, department):
    today = campus_store.today()
    current = today - timedelta(days=today.weekday())
    earliest = current - timedelta(weeks=WINDOWS - 1)
    rows = db.execute("""
        SELECT DISTINCT ON (period_start) period_start,period_end,status,received_at,counts
        FROM campus_wall_batches WHERE department=%s AND period_start BETWEEN %s AND %s
        ORDER BY period_start, revision DESC
    """, (department, earliest, current)).fetchall()
    by_start = {row[0]: row[1:] for row in rows}
    periods = []
    for idx in range(WINDOWS):
        start = earliest + timedelta(weeks=idx)
        end, status, received, counts = by_start.get(
            start, (min(start + timedelta(days=6), today), "missing", None, {}))
        topics = (sorted(
            ({"name": name, "count": count} for name, count in counts.items() if count >= MIN_EVENTS),
            key=lambda row: (-row["count"], row["name"])) if status == "complete" else [])
        if status == "complete":
            if not counts:
                status = "empty"
            elif not topics:
                status = "below_threshold"
        periods.append({"start": start, "end": end, "status": status, "received_at": received,
                        "topics": topics, "displayed_count": sum(row["count"] for row in topics) if topics
                        else (0 if status == "empty" else None)})
    return {"source": "校园墙", "threshold": MIN_EVENTS, "periods": periods}
