"""Collect ranked observations and publish evidence-backed Dify analyses."""
import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import logging
import os
import unicodedata
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from psycopg import OperationalError
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

import campus_dify
import campus_intake
import campus_operations
import campus_store
from campus_insights import MIN_EVENTS
from identity import connect

BOARDS = {"today": "校友圈今日榜", "week": "校友圈本周榜"}
SCHOOL = "全校"
TOPICS = (*campus_store.TOPICS, "其他议题")
COLORS = ("#235ec7", "#087d75", "#7049aa", "#a85d1b", "#52657b")
CLOCK = campus_store.CAMPUS_TIME
logger = logging.getLogger(__name__)


def clock():
    return datetime.now(CLOCK)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    external_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    rank: int = Field(strict=True, ge=1, le=2000)
    event_day: date
    text: str = Field(min_length=1, max_length=2000)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2]
    scope: str = Field(min_length=1, max_length=100)
    board: Literal["today", "week"]
    run_id: UUID
    observed_at: AwareDatetime
    limit: int = Field(strict=True, ge=1, le=2000)
    status: Literal["complete", "partial", "failed"]
    entries: list[Entry] = Field(max_length=2000)

    @model_validator(mode="after")
    def validate_snapshot(self):
        if self.observed_at > clock() + timedelta(minutes=5):
            raise ValueError("观测时间超出当前时间")
        if self.status == "failed" and self.entries:
            raise ValueError("失败观测须提交空列表")
        ranks = [entry.rank for entry in self.entries]
        if ranks != sorted(set(ranks)) or (ranks and ranks[-1] > self.limit):
            raise ValueError("名次须递增且在采样范围内")
        if len({entry.external_id for entry in self.entries}) != len(self.entries):
            raise ValueError("同一榜单观察中条目标识不能重复")
        if any(entry.event_day > self.observed_at.astimezone(CLOCK).date() for entry in self.entries):
            raise ValueError("发布日期不能晚于观察日期")
        return self


def receive(db, observation):
    if observation.scope != SCHOOL and not db.execute("""
        SELECT 1 FROM identity_spaces WHERE department=%s
        UNION ALL SELECT 1 FROM campus_access WHERE department=%s LIMIT 1
    """, (observation.scope, observation.scope)).fetchone():
        raise HTTPException(404, "校园墙数据范围不存在")
    data = observation.model_dump(mode="json")
    digest = sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    entries = []
    for entry in observation.entries:
        normalized = " ".join(unicodedata.normalize("NFKC", entry.text).casefold().split())
        topic = campus_store.classify(normalized)
        keywords = [word for word in campus_store.TOPICS.get(topic, ()) if word in normalized]
        entries.append({"id": entry.external_id, "rank": entry.rank, "day": entry.event_day.isoformat(),
                        "topic": topic, "keywords": keywords})
    inserted = db.execute("""
        INSERT INTO campus_wall_observations(scope,board,run_id,observed_at,sample_limit,status,digest,entries)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """, (observation.scope, observation.board, observation.run_id, observation.observed_at,
          observation.limit, observation.status, digest, Jsonb(entries))).fetchone()
    if not inserted:
        row = db.execute("""
            SELECT digest FROM campus_wall_observations WHERE scope=%s AND board=%s AND run_id=%s
        """, (observation.scope, observation.board, observation.run_id)).fetchone()
        if row[0] != digest:
            raise HTTPException(409, "同一运行与榜单已提交不同内容")
    return {"run_id": observation.run_id, "board": observation.board, "status": observation.status,
            "duplicate": not inserted}


def comparable(anchor, candidate):
    day = anchor["observed_at"].astimezone(CLOCK).date()
    other = candidate["observed_at"].astimezone(CLOCK).date()
    same_window = day == other if anchor["board"] == "today" else day.isocalendar()[:2] == other.isocalendar()[:2]
    return (candidate["scope"] == anchor["scope"] and candidate["board"] == anchor["board"]
            and candidate["status"] == "complete" and same_window
            and candidate["sample_limit"] == anchor["sample_limit"])


def facts(db, row):
    with db.cursor(row_factory=dict_row) as cur:
        recent = cur.execute("""
            SELECT id,scope,board,run_id,observed_at,status,sample_limit,entries
            FROM campus_wall_observations
            WHERE scope=%s AND board=%s AND (observed_at,id) <= (%s,%s)
            ORDER BY observed_at DESC,id DESC LIMIT 8
        """, (row["scope"], row["board"], row["observed_at"], row["id"])).fetchall()
    current = Counter(item["topic"] for item in row["entries"])
    visible = [topic for topic in TOPICS if current[topic] >= MIN_EVENTS]
    total = len(row["entries"])
    points = []
    for item in reversed(recent):
        usable = comparable(row, item)
        counts = Counter(entry["topic"] for entry in item["entries"])
        values = {topic: counts[topic] if usable and counts[topic] >= MIN_EVENTS else
                  (0 if usable and not counts[topic] else None) for topic in visible}
        ranks = {topic: min(entry["rank"] for entry in item["entries"] if entry["topic"] == topic)
                 if values[topic] else None for topic in visible}
        points.append({"id": item["id"], "run_id": str(item["run_id"]), "at": item["observed_at"].isoformat(),
                       "status": item["status"], "limit": item["sample_limit"], "comparable": usable,
                       "counts": values, "ranks": ranks})
    keywords = Counter((entry["topic"], word) for entry in row["entries"] if entry["topic"] in visible
                       for word in entry["keywords"])
    return {"scope": row["scope"], "board": row["board"], "board_label": BOARDS[row["board"]],
            "at": row["observed_at"].isoformat(), "limit": row["sample_limit"],
            "sample_count": total, "threshold": MIN_EVENTS, "topics": {topic: current[topic] for topic in visible},
            "keywords": [{"topic": topic, "label": word, "count": count}
                         for (topic, word), count in keywords.most_common(24) if count >= MIN_EVENTS],
            "points": points}


def clean_text(text, maximum):
    # Metrics and evidence IDs are assigned by the platform, independently of prose.
    return (isinstance(text, str) and 4 <= len(text.strip()) <= maximum
            and len(text.splitlines()) == 1 and not any(c.isdecimal() for c in text)
            and not text.lstrip().startswith(("-", "*", "#", "•")))


def validate_information(output, fixed):
    if not isinstance(output, dict):
        raise ValueError("信息 Agent 输出格式无效")
    order, summary = output.get("topics"), output.get("summary")
    if (not isinstance(order, list) or not all(isinstance(topic, str) for topic in order)
            or len(order) != len(fixed["topics"]) or set(order) != set(fixed["topics"])
            or not clean_text(summary, 240)):
        raise ValueError("信息 Agent 输出未通过证据核验")
    return {"topics": order, "summary": summary.strip()}


def validate_result(output, fixed):
    if not isinstance(output, dict):
        raise ValueError("态势研判 Agent 输出格式无效")
    details, summary = output.get("details"), output.get("summary")
    if (not clean_text(summary, 600) or not isinstance(details, dict) or set(details) != set(fixed["topics"])
            or not all(clean_text(value, 500) for value in details.values())):
        raise ValueError("态势研判 Agent 输出未通过证据核验")
    return {"summary": summary.strip(), "details": {key: value.strip() for key, value in details.items()}}


def catalog(db, row, fixed, information):
    token = sha256(row["scope"].encode()).hexdigest()[:24]
    source = f"wall-{token}"
    doc = f"{source}-{row['board']}-{row['id']}"
    # School-wide observations are shared only with authorized teachers.
    department = "" if row["scope"] == SCHOOL else row["scope"]
    db.execute("""
        INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
        VALUES (%s,'校友圈榜单目录','人工补充','学校学工','',%s,'随观测更新') ON CONFLICT DO NOTHING
    """, (source, department))
    body = (f"授权范围：{row['scope']}。榜单：{fixed['board_label']}。"
            f"观测时间：{fixed['at']}。来源快照：{row['id']}。采样口径：去重上榜条目。"
            f"已核验议题：{'、'.join(information['topics']) or '无达到展示门槛的议题'}。"
            "请在校园议题观察查看同版指标及脱敏依据。")
    material = campus_operations.Material(document=doc, source=source, version="1",
        title=f"{fixed['board_label']} · 观测目录 {row['id']}", category="工作资料",
        keywords=["校园议题", fixed["board_label"]], publisher="学校学工", audience="授权教师",
        audience_roles=["teacher"], department=department, body=body,
        effective_on=campus_store.today(), expires_on=campus_store.today() + timedelta(days=30))
    campus_operations.stage(db, material, review=True)
    version = db.execute("SELECT id FROM campus_versions WHERE document=%s", (doc,)).fetchone()[0]
    db.execute("UPDATE campus_versions SET original_url='/staff/?view=campus-wall' WHERE id=%s", (version,))
    if not campus_operations.activate_version(db, doc, version):
        raise RuntimeError("榜单目录发布失败")
    return version


def process_one(info_key, analysis_key):
    # Session advisory lock keeps duplicate workers from publishing the same result.
    with connect() as db:
        if not db.execute("SELECT pg_try_advisory_lock(861913, 21)").fetchone()[0]:
            return False
        with db.cursor(row_factory=dict_row) as cur:
            row = cur.execute("""
                SELECT * FROM campus_wall_observations WHERE status='complete' AND result IS NULL AND NOT failed
                  AND entries <> '[]'::jsonb AND next_attempt<=now()
                  AND (info IS NULL OR EXISTS (
                    SELECT 1 FROM campus_dify_index i WHERE i.version_id=campus_wall_observations.catalog_id AND i.ready
                  ))
                ORDER BY next_attempt,id LIMIT 1
            """).fetchone()
        if not row:
            return False
        fixed = row["info"]["facts"] if row["info"] else facts(db, row)
        db.commit()
        try:
            if row["info"]:
                info = row["info"]
            else:
                output, run = campus_intake.run_workflow(fixed, api_key=info_key, schema_only=True)
                information = validate_information(output, fixed)
                info = {"facts": fixed, "information": information, "run_id": run}
                version = catalog(db, row, fixed, information)
                db.execute("UPDATE campus_wall_observations SET info=%s,catalog_id=%s WHERE id=%s",
                           (Jsonb(info), version, row["id"]))
                return True
            output, run = campus_intake.run_workflow(info, api_key=analysis_key, schema_only=True)
            result = dict(validate_result(output, fixed), run_id=run)
            db.execute("""
                UPDATE campus_wall_observations SET result=%s,published_at=now() WHERE id=%s
            """, (Jsonb(result), row["id"]))
        except (campus_intake.IntakeUnavailable, campus_intake.IntakeTimedOut,
                campus_intake.IntakeRejected, ValueError) as exc:
            logger.warning("校园墙分析未通过，快照=%s，类型=%s", row["id"], type(exc).__name__)
            db.execute("""
                UPDATE campus_wall_observations SET attempts=attempts+1,
                    failed=attempts>=2,next_attempt=now()+interval '1 minute' WHERE id=%s
            """, (row["id"],))
        return True


def configuration():
    keys = (os.getenv("DIFY_WALL_INFO_KEY"), os.getenv("DIFY_WALL_ANALYSIS_KEY"))
    if not os.getenv("DIFY_CHAT_BASE_URL") or not all(keys):
        return None
    knowledge = campus_dify.configuration()
    return keys if knowledge and knowledge.manages("工作资料") else None


async def run(keys, stopped):
    while not stopped.is_set():
        try:
            if await asyncio.to_thread(process_one, *keys):
                continue
        except OperationalError:
            logger.exception("校园墙处理数据库暂不可用")
        try:
            await asyncio.wait_for(stopped.wait(), timeout=3)
        except TimeoutError:
            continue


def dashboard(db, scope, board, topic):
    with db.cursor(row_factory=dict_row) as cur:
        latest = cur.execute("""
            SELECT observed_at,status,run_id,sample_limit,jsonb_array_length(entries) AS sample_count
            FROM campus_wall_observations WHERE scope=%s AND board=%s
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (scope, board)).fetchone()
        complete = cur.execute("""
            SELECT id,run_id,observed_at,info,result,failed,published_at,catalog_id,entries
            FROM campus_wall_observations WHERE scope=%s AND board=%s AND status='complete'
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (scope, board)).fetchone()
        published = cur.execute("""
            SELECT id,run_id,observed_at,info,result,published_at,catalog_id
            FROM campus_wall_observations WHERE scope=%s AND board=%s AND result IS NOT NULL
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (scope, board)).fetchone()
    status = latest["status"] if latest else "missing"
    if complete:
        if not complete["entries"]:
            status = "empty"
        elif complete["result"]:
            status = "published"
        else:
            if complete["failed"]:
                status = "analysis_failed"
            elif not configuration():
                status = "unconfigured"
            elif complete["info"] and not db.execute(
                "SELECT 1 FROM campus_dify_index WHERE version_id=%s AND ready LIMIT 1", (complete["catalog_id"],)
            ).fetchone():
                status = "indexing"
            else:
                status = "analyzing"
    response = {"status": status, "latestObservation": latest, "data": None}
    if not published or status == "empty":
        return response
    fixed = published["info"]["facts"]
    paragraphs = published["result"]
    order = published["info"]["information"]["topics"]
    picked = topic if topic in order else (order[0] if order else "")
    points = fixed["points"]
    labels = [datetime.fromisoformat(p["at"]).astimezone(CLOCK).strftime("%m-%d %H:%M") for p in points]
    def color(name):
        return COLORS[TOPICS.index(name)]
    evidence = [
        {"id": str(point["id"]), "time": point["at"], "board": BOARDS[board],
         "display": (f"议题最佳名次 {point['ranks'][picked]} · 去重条目 {point['counts'][picked]}"
                     if point["ranks"].get(picked) is not None else
                     "未达到展示门槛或未上榜" if point["comparable"] else "本次观测不可比")}
        for point in points if picked
    ]
    response["data"] = {
        "scope": scope, "notice": f"样本 {fixed['sample_count']} 条，采样上限 {fixed['limit']} 条。",
        "boards": [{"id": key, "label": label} for key, label in BOARDS.items()],
        "topics": [{"id": name, "label": name} for name in order], "labels": labels,
        "trend": [{"label": name, "color": color(name), "values": [point["counts"].get(name) for point in points]}
                  for name in order if not topic or topic == name],
        "keywords": [{"label": word["label"], "topicId": word["topic"], "weight": min(5, 1 + word["count"] // 10),
                      "tone": TOPICS.index(word["topic"]) % 4} for word in fixed["keywords"]],
        "composition": [{"id": name, "label": name, "color": color(name), "count": fixed["topics"][name]}
                        for name in order if not topic or topic == name],
        "summary": paragraphs["summary"],
        "detail": {"topicId": picked, "title": picked or "暂无达到展示门槛的议题", "boardLabel": BOARDS[board],
                   "ranks": [{"label": picked, "color": color(picked),
                              "values": [p["ranks"].get(picked) for p in points]}] if picked else [],
                   "evidence": evidence, "analysis": paragraphs["details"].get(picked, "")},
        "resultId": published["id"], "updatedAt": published["published_at"], "catalogId": published["catalog_id"],
        "observedAt": published["observed_at"], "sourceRunId": published["run_id"],
        "sourceObservations": [point["id"] for point in points],
    }
    return response
