"""Collect ranked observations and publish evidence-backed Dify analyses."""
import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import logging
import os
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
import campus_wall_details as details
import campus_wall_semantics as semantic
MIN_EVENTS = semantic.MIN_EVENTS
from identity import connect

BOARDS = {"today": "校友圈今日榜", "week": "校友圈本周榜"}
SCHOOL = "全校"
COLORS = ("#235ec7", "#087d75", "#7049aa", "#a85d1b", "#52657b")
CLOCK = campus_store.CAMPUS_TIME
INDEX_WAIT = timedelta(minutes=15)
TODAY_TREND_DAYS = 14
WEEK_TREND_DAYS = 60
NO_VISIBLE_TOPICS = {"summary": "本次采集没有达到展示门槛的议题，可继续观察后续榜单。", "details": {}}
logger = logging.getLogger(__name__)


def clock():
    return datetime.now(CLOCK)


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    external_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    rank: int = Field(strict=True, ge=1, le=2000)
    event_day: date
    text: str = Field(min_length=1, max_length=2000)


class CapturedEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    rank: int = Field(strict=True, ge=1, le=2000)
    source: Literal["campus-wall-alumni-circle"]
    content: str
    published_at: AwareDatetime | None
    published_precision: Literal["day", "minute"] | None
    view_count: int | None = Field(ge=0)
    like_count: int | None = Field(ge=0)
    comment_count: int | None = Field(ge=0)
    interaction_count: int | None = Field(ge=0)
    collected_at: AwareDatetime
    extraction_method: Literal["page_text", "ocr", "vision"]
    confidence: float = Field(ge=0, le=1)
    needs_review: bool
    flags: list[str]
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    page_text: dict[str, str | bool]
    verified_by: str


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2, 3]
    scope: str = Field(min_length=1, max_length=100)
    board: Literal["today", "week"]
    run_id: UUID
    observed_at: AwareDatetime
    limit: int = Field(strict=True, ge=1, le=2000)
    status: Literal["complete", "partial", "failed"]
    entries: list[Entry | CapturedEntry] = Field(max_length=2000)

    @model_validator(mode="after")
    def validate_snapshot(self):
        if self.observed_at > clock() + timedelta(minutes=5):
            raise ValueError("观测时间超出当前时间")
        if self.status == "failed" and self.entries:
            raise ValueError("失败观测须提交空列表")
        ranks = [entry.rank for entry in self.entries]
        if ranks != sorted(set(ranks)) or (ranks and ranks[-1] > self.limit):
            raise ValueError("名次须递增且在采样范围内")
        legacy = self.schema_version == 2
        if any(isinstance(entry, Entry) != legacy for entry in self.entries):
            raise ValueError("帖子字段与采集契约版本不符")
        if legacy:
            if len({entry.external_id for entry in self.entries}) != len(self.entries):
                raise ValueError("同一榜单观察中条目标识不能重复")
            if any(entry.event_day > self.observed_at.astimezone(CLOCK).date() for entry in self.entries):
                raise ValueError("发布日期不能晚于观察日期")
        elif self.entries:
            collected = [entry.collected_at for entry in self.entries]
            earliest, latest = min(collected), max(collected)
            if self.observed_at < earliest - timedelta(minutes=10) or self.observed_at > latest + timedelta(minutes=10):
                raise ValueError("观测时间须与帖子实际提取时间一致")
        return self


def receive(db, observation):
    if observation.scope != SCHOOL and not db.execute("""
        SELECT 1 FROM identity_spaces WHERE department=%s
        UNION ALL SELECT 1 FROM campus_access WHERE department=%s LIMIT 1
    """, (observation.scope, observation.scope)).fetchone():
        raise HTTPException(404, "校园墙数据范围不存在")
    data = observation.model_dump(mode="json")
    digest = sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    raw = data["entries"]
    if observation.schema_version == 2:
        raw = [dict(entry, content=entry["text"]) for entry in raw]
    # Keep the old column as a count-compatible list for rolling upgrades.
    entries = [{"id": entry["external_id"], "rank": entry["rank"]} for entry in raw]
    inserted = db.execute("""
        INSERT INTO campus_wall_observations(scope,board,run_id,observed_at,sample_limit,status,digest,entries,raw_entries)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id
    """, (observation.scope, observation.board, observation.run_id, observation.observed_at,
          observation.limit, observation.status, digest, Jsonb(entries), Jsonb(raw))).fetchone()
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
    span = (day - other).days
    max_days = TODAY_TREND_DAYS if anchor["board"] == "today" else WEEK_TREND_DAYS
    in_window = 0 <= span <= max_days
    return (candidate["scope"] == anchor["scope"] and candidate["board"] == anchor["board"]
            and candidate["status"] == "complete" and in_window
            and candidate["sample_limit"] == anchor["sample_limit"])


def facts(db, row):
    with db.cursor(row_factory=dict_row) as cur:
        recent = cur.execute("""
            SELECT id,scope,board,run_id,observed_at,status,sample_limit,semantic_state,result
            FROM campus_wall_observations
            WHERE scope=%s AND board=%s AND (observed_at,id) <= (%s,%s)
            ORDER BY observed_at DESC,id DESC LIMIT 8
        """, (row["scope"], row["board"], row["observed_at"], row["id"])).fetchall()
    tags = semantic.resolved_tags(row["semantic_state"])
    visible = semantic.visible_topics(tags)
    points = []
    for item in reversed(recent):
        current = item["id"] == row["id"]
        prior_tags = tags if current else semantic.resolved_tags(item["semantic_state"])
        real_result = bool(item["result"] and item["result"].get("run_id") != "simulated-local")
        usable = comparable(row, item) and (current or (real_result and bool(prior_tags)))
        # A model may name a topic differently across snapshots. Compare only exact
        # shared labels with sufficient evidence; an absent label is missing, not zero.
        counts = Counter(tag["topic"] for tag in prior_tags)
        values = {topic: counts[topic] if usable and counts[topic] >= MIN_EVENTS else None
                  for topic in visible}
        ranks = {topic: min(tag["rank"] for tag in prior_tags if tag["topic"] == topic)
                 if values[topic] else None for topic in visible}
        points.append({"id": item["id"], "run_id": str(item["run_id"]), "at": item["observed_at"].isoformat(),
                       "status": item["status"], "limit": item["sample_limit"], "comparable": usable,
                       "counts": values, "ranks": ranks})
    keywords = Counter((tag["topic"], word) for tag in tags if tag["topic"] in visible
                       for word in tag["keywords"])
    return {"scope": row["scope"], "board": row["board"], "board_label": BOARDS[row["board"]],
            "at": row["observed_at"].isoformat(), "limit": row["sample_limit"],
            "sample_count": len(row["raw_entries"]), "classified_count": len(tags),
            "threshold": MIN_EVENTS, "topics": visible,
            "keywords": [{"topic": topic, "label": word, "count": count}
                         for (topic, word), count in keywords.most_common(24) if count >= MIN_EVENTS],
            "points": points}


def clean_text(text, maximum):
    # Metrics and evidence IDs are assigned by the platform, independently of prose.
    return (isinstance(text, str) and 4 <= len(text.strip()) <= maximum
            and len(text.splitlines()) == 1 and not any(c.isdecimal() for c in text)
            and not text.lstrip().startswith(("-", "*", "#", "•")))


REPORT_REF_LIMIT = 1900


def split_report_inputs(payload):
    """Split Phase 4 report inputs into <2000-char slices matching the Dify phase Code node."""
    def dump(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    metrics = dict(payload.get("internal_metrics") or {})
    keywords = list(metrics.pop("keywords", []) or [])
    items = list((payload.get("evidence_findings") or {}).items())
    parts = {
        "internal_metrics": dump(metrics),
        "keywords_part_1": dump(keywords[:12]),
        "keywords_part_2": dump(keywords[12:]),
        "display_contract": dump(payload.get("display_contract") or {}),
        "evidence_part_1": dump(dict(items[0:4])),
        "evidence_part_2": dump(dict(items[4:8])),
        "evidence_part_3": dump(dict(items[8:])),
    }
    for name, value in parts.items():
        if len(value) > REPORT_REF_LIMIT:
            raise ValueError(f"研判输入分片超长: {name}={len(value)}")
    return parts


def comparable_snapshot_count(fixed):
    return sum(1 for point in fixed.get("points", []) if point.get("comparable"))


def report_payload(fixed, findings, evidence_batches):
    """Separate internal metrics, verified evidence findings, and teacher display contract."""
    comparable_points = [point for point in fixed.get("points", []) if point.get("comparable")]
    comparable_count = len(comparable_points)
    topic_order = list(fixed["topics"])
    topic_trends = {}
    for topic in topic_order:
        series = [point["counts"].get(topic) for point in comparable_points
                  if point.get("counts", {}).get(topic) is not None]
        if len(series) < 2:
            topic_trends[topic] = "single_snapshot"
        elif series[-1] > series[-2]:
            topic_trends[topic] = "rising"
        elif series[-1] < series[-2]:
            topic_trends[topic] = "falling"
        else:
            topic_trends[topic] = "steady"
    return {
        "phase": "report",
        "internal_metrics": {
            "scope": fixed["scope"],
            "board": fixed["board"],
            "board_label": fixed["board_label"],
            "observed_at": fixed["at"],
            "sample_limit": fixed["limit"],
            "sample_count": fixed["sample_count"],
            "classified_count": fixed["classified_count"],
            "display_threshold": fixed["threshold"],
            "topic_counts": fixed["topics"],
            "keywords": fixed.get("keywords", []),
            "comparable_snapshots": comparable_count,
            "topic_trends": topic_trends,
        },
        "evidence_findings": {
            topic: {
                "finding": (findings.get(topic) or {}).get("text", ""),
                "evidence_ranks": list((findings.get(topic) or {}).get("ranks", []))[:8],
                "evidence_batches": evidence_batches.get(topic, 0),
            }
            for topic in topic_order
        },
        "display_contract": {
            "required_topics": topic_order,
            "comparable": comparable_count >= 2,
            "prose_rules": "summary、details、trend_assessment.summary 仅用于教师端定性展示，"
                           "严禁包含阿拉伯数字、日期时间、样本数、阈值或名次；证据名次只写入 evidence_refs。",
        },
    }


def validate_result(output, fixed, findings=None):
    if not isinstance(output, dict):
        raise ValueError("态势研判 Agent 输出格式无效")
    details, summary = output.get("details"), output.get("summary")
    expected_topics = set(fixed["topics"])
    if (not clean_text(summary, 600) or not isinstance(details, dict) or set(details) != expected_topics
            or not all(clean_text(value, 500) for value in details.values())):
        raise ValueError("态势研判 Agent 输出未通过证据核验")
    trend = output.get("trend_assessment")
    expected_comparable = comparable_snapshot_count(fixed) >= 2
    if (not isinstance(trend, dict)
            or not isinstance(trend.get("comparable"), bool)
            or trend["comparable"] != expected_comparable
            or not clean_text(trend.get("summary"), 240)):
        raise ValueError("态势研判 Agent 趋势判断未通过校验")
    refs = output.get("evidence_refs")
    if not isinstance(refs, dict) or set(refs) != expected_topics:
        raise ValueError("态势研判 Agent 证据引用未覆盖展示议题")
    validated_refs = {}
    for topic, cited in refs.items():
        if (not isinstance(cited, list) or not cited or len(cited) > 8
                or not all(type(rank) is int and rank >= 1 for rank in cited)):
            raise ValueError("态势研判 Agent 证据引用格式无效")
        unique = sorted(set(cited))
        if findings is not None:
            allowed = set((findings.get(topic) or {}).get("ranks", []))
            if not allowed or set(unique) - allowed:
                raise ValueError("态势研判 Agent 证据引用超出核验范围")
        validated_refs[topic] = unique
    return {
        "summary": summary.strip(),
        "details": {key: value.strip() for key, value in details.items()},
        "trend_assessment": {"comparable": trend["comparable"], "summary": trend["summary"].strip()},
        "evidence_refs": validated_refs,
    }


def catalog(db, row, fixed):
    token = sha256(row["scope"].encode()).hexdigest()[:24]
    source = f"wall-{token}"
    doc = f"{source}-{row['board']}-{row['id']}"
    # School-wide observations are shared only with authorized teachers.
    department = "" if row["scope"] == SCHOOL else row["scope"]
    db.execute("""
        INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
        VALUES (%s,'校友圈榜单目录','人工补充','学校学工','',%s,'随观测更新') ON CONFLICT DO NOTHING
    """, (source, department))
    topics = []
    for topic, count in fixed["topics"].items():
        keywords = [word["label"] for word in fixed["keywords"] if word["topic"] == topic]
        topics.append(f"- {details.clean(topic)}：{count} 条" + (f"。关键词：{'、'.join(map(details.clean, keywords))}" if keywords else ""))
    body = "\n".join([
        f"授权范围：{row['scope']}。榜单：{fixed['board_label']}。观测时间：{fixed['at']}。",
        f"快照：{row['id']}。采集 {fixed['sample_count']} 条，可用于议题识别 {fixed['classified_count']} 条。",
        "匿名校园墙未经核实内容，仅作内部参考、不得用于识别个体。目录仅列达到展示门槛的议题。",
        *topics, "来源依据与研判见教师工作台的议题看板。",
    ])
    material = campus_operations.Material(document=doc, source=source, version="1",
        title=f"{fixed['board_label']} · 议题整理 {row['id']}", category="校园热点",
        keywords=["校园议题", fixed["board_label"], *map(details.clean, fixed["topics"])], publisher="学校学工",
        audience="授权教师", audience_roles=["teacher"], department=department, body=body,
        effective_on=min(campus_store.today(), row["observed_at"].astimezone(CLOCK).date()),
        expires_on=campus_store.today() + timedelta(days=30))
    campus_operations.stage(db, material, review=True)
    version = db.execute("SELECT id FROM campus_versions WHERE document=%s", (doc,)).fetchone()[0]
    db.execute("UPDATE campus_versions SET original_url=%s WHERE id=%s",
               (f"/staff/?board={row['board']}", version))
    if not campus_operations.activate_version(db, doc, version):
        raise RuntimeError("榜单目录发布失败")
    return version


RETRY_DELAYS = (30, 60, 120, 300, 600)
ERROR_MESSAGES = {
    "busy": "模型服务繁忙或请求频率受限",
    "connection": "工作流连接异常",
    "workflow": "工作流未成功完成",
    "timeout": "工作流执行超时",
    "credentials": "请检查工作流地址、模型权限和服务凭据",
    "limit": "研判智能体达到请求次数上限",
    "format": "返回结果未通过数据校验",
}
PHASE_NAMES = {"posts": "帖子分类", "taxonomy": "议题归并", "evidence": "证据整理", "report": "综合报告"}


def wall_call(payload, key, validate):
    run_id = ""
    try:
        output, run_id = campus_intake.run_workflow(payload, api_key=key, wall=True)
        return validate(output), run_id
    except campus_intake.WallWorkflowError as exc:
        exc.phase = payload["phase"]
        raise
    except (campus_intake.IntakeTimedOut, campus_intake.IntakeUnavailable, ValueError) as exc:
        category = "timeout" if isinstance(exc, campus_intake.IntakeTimedOut) else (
            "format" if isinstance(exc, ValueError) else "workflow")
        error = campus_intake.WallWorkflowError(category, getattr(exc, "run_id", run_id))
        error.phase = payload["phase"]
        raise error from exc


def batch_limit(row):
    error = row.get("analysis_error") or {}
    if error.get("category") in ("timeout", "format"):
        return max(1, semantic.MAX_POSTS >> min(row["attempts"], 3))
    return semantic.MAX_POSTS


def taxonomy_limit(row):
    error = row.get("analysis_error") or {}
    if error.get("category") in ("timeout", "format"):
        return max(5, 40 >> min(row["attempts"], 3))
    return 40


def tag_posts(db, scope, batch, raw_entries, info_key, state):
    """Reuse validated classifications and request only previously unseen content."""
    namespace = semantic.classification_namespace(os.getenv("DIFY_CHAT_BASE_URL", ""), info_key)
    contents = {entry["rank"]: entry["content"] for entry in raw_entries}
    keys = {post["rank"]: semantic.classification_key(namespace, post, contents[post["rank"]])
            for post in batch}
    cache = dict(db.execute("""
        SELECT cache_key,tag FROM campus_wall_post_tags
        WHERE scope=%s AND cache_key=ANY(%s) AND expires_at>now()
    """, (scope, list(keys.values()))).fetchall())
    missing = [semantic.classification_input(post) for post in batch if keys[post["rank"]] not in cache]
    if missing:
        tags, run = wall_call({"phase": "posts", "posts": missing}, info_key,
                              lambda output: semantic.tags_from(output, missing))
        fresh = {tag["rank"]: tag for tag in tags}
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO campus_wall_post_tags(scope,cache_key,tag,expires_at)
                VALUES (%s,%s,%s,now()+interval '7 days')
                ON CONFLICT (scope,cache_key) DO UPDATE
                SET tag=EXCLUDED.tag,expires_at=EXCLUDED.expires_at
            """, [(scope, keys[rank], Jsonb(tag)) for rank, tag in fresh.items()])
        state.setdefault("information_runs", []).append(run)
    else:
        fresh = {}
    state["reused_tags"] = state.get("reused_tags", 0) + len(batch) - len(missing)
    return [fresh[rank] if rank in fresh else dict(cache[key], rank=rank) for rank, key in keys.items()]


def retire_stale_catalogs(db, scope, board):
    """Keep only the newest published observation's catalog active in campus_versions and Dify KB."""
    stale = [item[0] for item in db.execute("""
        WITH published AS (
            SELECT id,catalog_id,row_number() OVER (ORDER BY observed_at DESC,id DESC) AS position
            FROM campus_wall_observations WHERE scope=%s AND board=%s AND result IS NOT NULL
        )
        SELECT v.id FROM campus_versions v JOIN published w
          ON v.id=w.catalog_id OR v.wall_observation_id=w.id
        WHERE w.position>1 AND v.state='published'
    """, (scope, board)).fetchall()]
    if not stale:
        return 0
    db.execute("UPDATE campus_versions SET state='superseded' WHERE id = ANY(%s)", (stale,))
    db.execute("""
        UPDATE campus_dify_index
        SET next_attempt=now(),requested_by=NULL
        WHERE version_id = ANY(%s)
    """, (stale,))
    return len(stale)


def publish_result(db, row, result):
    updated = db.execute(
        "UPDATE campus_wall_observations SET result=%s,published_at=now() WHERE id=%s RETURNING scope,board",
        (Jsonb(result), row["id"]),
    ).fetchone()
    if updated:
        retire_stale_catalogs(db, updated[0], updated[1])


def semantic_step(db, row, info_key, analysis_key):
    state = row["semantic_state"]
    posts = list(semantic.classify_posts(row["raw_entries"]))
    tags = state.setdefault("tags", [])
    taxonomy = state.setdefault("taxonomy", {})
    unmerged = Counter(tag["topic"] for tag in tags if tag["topic"] not in taxonomy)
    if len(tags) < len(posts):
        batch = next(semantic.batches(posts[len(tags):], batch_limit(row)))
        if not tags:
            prior = db.execute("""
                SELECT info->'facts'->'topics' FROM campus_wall_observations
                WHERE scope=%s AND board=%s AND (observed_at,id)<(%s,%s)
                  AND raw_entries IS NOT NULL AND result IS NOT NULL
                ORDER BY observed_at DESC,id DESC LIMIT 1
            """, (row["scope"], row["board"], row["observed_at"], row["id"])).fetchone()
            state["prior_topics"] = list(prior[0]) if prior else []
            db.execute("DELETE FROM campus_wall_post_tags WHERE expires_at<=now()")
        tags.extend(tag_posts(db, row["scope"], batch, row["raw_entries"], info_key, state))
    elif unmerged:
        names = dict(unmerged.most_common(taxonomy_limit(row)))
        previous = Counter(taxonomy.get(tag["topic"]) for tag in tags if tag["topic"] in taxonomy)
        hints = list(dict.fromkeys([*state["prior_topics"], *(name for name, _ in previous.most_common(32))]))
        payload = {"phase": "taxonomy", "labels": names, "topic_hints": hints}
        mapping, run = wall_call(payload, info_key, lambda output: semantic.taxonomy_from(output, names))
        taxonomy.update(mapping)
        state.setdefault("information_runs", []).append(run)
    elif not row["info"]:
        fixed = facts(db, row)
        version = catalog(db, row, fixed) if fixed["topics"] else None
        info = {"facts": fixed, "information": {"topics": list(fixed["topics"])}}
        db.execute("""
            UPDATE campus_wall_observations SET info=%s,catalog_id=%s,index_wait_until=now()+%s
            WHERE id=%s
        """, (Jsonb(info), version, INDEX_WAIT if version else None, row["id"]))
        if not fixed["topics"]:
            publish_result(db, row, NO_VISIBLE_TOPICS)
    elif not row["info"]["facts"]["topics"]:
        publish_result(db, row, NO_VISIBLE_TOPICS)
    else:
        fixed = row["info"]["facts"]
        by_rank = {tag["rank"]: tag for tag in semantic.resolved_tags(state)}
        visited = state.get("analyzed", 0)
        if visited < len(posts):
            enriched = (dict(post, **{field: by_rank[post["rank"]][field]
                                      for field in ("topic", "summary", "keywords")})
                        for post in posts[visited:])
            batch = next(semantic.batches(enriched, batch_limit(row)))
            selected = [post for post in batch if post["topic"] in fixed["topics"]]
            state["analyzed"] = visited + len(batch)
            if selected:
                findings = state.setdefault("findings", {})
                counts = state.setdefault("evidence_batches", {})
                topics = {post["topic"] for post in selected}
                history = semantic.history_reference(findings, topics)
                payload = {"phase": "evidence", "display_topics": sorted(topics),
                           "history_reference": history, "current_batch_posts": selected}
                validated, run = wall_call(payload, analysis_key,
                    lambda output: list(semantic.findings_from(output, selected, topics)))
                for finding in validated:
                    topic = finding["topic"]
                    findings[topic] = semantic.merge_finding(findings.get(topic), finding)
                    counts[topic] = counts.get(topic, 0) + 1
                state.setdefault("analysis_runs", []).append(run)
        else:
            findings = state.get("findings", {})
            payload = report_payload(fixed, findings, state.get("evidence_batches", {}))
            split_report_inputs(payload)
            result, run = wall_call(payload, analysis_key,
                                    lambda output: validate_result(output, fixed, findings))
            publish_result(db, row, dict(result, run_id=run))
    db.execute("UPDATE campus_wall_observations SET semantic_state=%s,attempts=0,analysis_error=NULL WHERE id=%s",
               (Jsonb(state), row["id"]))


def next_semantic_observation(db, dataset):
    # In-flight catalogs from earlier releases receive a deadline when the worker resumes.
    db.execute("""
        UPDATE campus_wall_observations SET index_wait_until=now()+%s
        WHERE status='complete' AND raw_entries IS NOT NULL AND catalog_id IS NOT NULL
          AND result IS NULL AND NOT failed AND index_wait_until IS NULL AND index_admitted_at IS NULL
    """, (INDEX_WAIT,))
    db.execute("""
        UPDATE campus_wall_observations w SET index_timed_out_at=now()
        WHERE w.status='complete' AND w.raw_entries IS NOT NULL AND w.result IS NULL AND NOT w.failed
          AND w.index_admitted_at IS NULL AND w.index_timed_out_at IS NULL AND w.index_wait_until<=now()
          AND NOT EXISTS (
              SELECT 1 FROM campus_dify_index i
              WHERE i.version_id=w.catalog_id AND i.dataset_id=%s AND i.ready
          )
    """, (dataset,))
    with db.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""
            SELECT w.* FROM campus_wall_observations w WHERE w.raw_entries IS NOT NULL
              AND w.status='complete' AND w.result IS NULL AND NOT w.failed
              AND w.index_timed_out_at IS NULL AND w.raw_entries <> '[]'::jsonb AND w.next_attempt<=now()
              AND (w.catalog_id IS NULL OR w.index_admitted_at IS NOT NULL OR EXISTS (
                  SELECT 1 FROM campus_dify_index i
                  WHERE i.version_id=w.catalog_id AND i.dataset_id=%s AND i.ready
              ))
            ORDER BY w.observed_at,w.id LIMIT 1
        """, (dataset,)).fetchone()
    if row and row["catalog_id"] and not row["index_admitted_at"]:
        db.execute("UPDATE campus_wall_observations SET index_admitted_at=now() WHERE id=%s", (row["id"],))
    return row


def retry_index(db, scope, board, run_id, dataset):
    row = db.execute("""
        UPDATE campus_wall_observations w
        SET index_timed_out_at=NULL,index_wait_until=now()+%s,next_attempt=now()
        WHERE w.id=(
            SELECT id FROM campus_wall_observations WHERE scope=%s AND board=%s AND status='complete'
            ORDER BY observed_at DESC,id DESC LIMIT 1
        ) AND w.run_id=%s AND w.result IS NULL AND w.index_timed_out_at IS NOT NULL
        RETURNING catalog_id,index_wait_until
    """, (INDEX_WAIT, scope, board, run_id)).fetchone()
    if not row:
        raise HTTPException(409, "当前快照已变化或已重试，请刷新查看最新状态")
    db.execute("""
        UPDATE campus_dify_index SET next_attempt=now()
        WHERE version_id=%s AND dataset_id=%s AND NOT ready
    """, (row[0], dataset))
    return {"runId": run_id, "deadline": row[1]}


def record_failure(db, row, category, phase, run_id):
    attempts = row["attempts"] + 1
    paused = category in ("credentials", "limit") or attempts > len(RETRY_DELAYS)
    delay = 0 if paused else RETRY_DELAYS[attempts - 1]
    error = {"category": category, "phase": phase, "runId": run_id or None}
    db.execute("""
        UPDATE campus_wall_observations SET attempts=%s,failed=%s,analysis_error=%s,
            next_attempt=clock_timestamp()+%s WHERE id=%s AND result IS NULL
    """, (attempts, paused, Jsonb(error), timedelta(seconds=delay), row["id"]))


def retry_analysis(db, scope, board, run_id):
    updated = db.execute("""
        UPDATE campus_wall_observations w
        SET failed=false,attempts=0,analysis_error=NULL,next_attempt=now()
        WHERE w.id=(
            SELECT id FROM campus_wall_observations WHERE scope=%s AND board=%s AND status='complete'
            ORDER BY observed_at DESC,id DESC LIMIT 1
        ) AND w.run_id=%s AND w.failed AND w.result IS NULL AND w.index_timed_out_at IS NULL
          AND w.raw_entries <> '[]'::jsonb
        RETURNING id
    """, (scope, board, run_id)).fetchone()
    if not updated:
        raise HTTPException(409, "当前快照已变化或已重试，请刷新查看最新状态")
    return {"runId": run_id}


def create_latest_details(db):
    """Run under the existing worker lock, also covering snapshots published before upgrade."""
    with db.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (scope,board) id FROM campus_wall_observations
                WHERE result IS NOT NULL ORDER BY scope,board,observed_at DESC,id DESC
            )
            SELECT w.* FROM latest JOIN campus_wall_observations w USING(id)
            WHERE w.details_created_at IS NULL AND w.raw_entries IS NOT NULL
              AND w.info->'facts' ? 'classified_count' AND w.semantic_state ? 'tags'
              AND w.result->>'run_id' IS DISTINCT FROM 'simulated-local'
              AND NOT EXISTS (
                  SELECT 1 FROM campus_wall_observations newer
                  WHERE newer.scope=w.scope AND newer.board=w.board AND newer.status='complete'
                    AND newer.raw_entries IS NOT NULL AND newer.raw_entries <> '[]'::jsonb
                    AND newer.result IS NULL AND NOT newer.failed AND newer.index_timed_out_at IS NULL
                    AND (newer.observed_at, newer.id) > (w.observed_at, w.id)
              )
            ORDER BY w.id LIMIT 1 FOR UPDATE OF w
        """).fetchone()
    if not row:
        return False
    details.publish(db, row, BOARDS[row["board"]])
    retire_stale_catalogs(db, row["scope"], row["board"])
    return True


def process_one(info_key, analysis_key, dataset):
    # Session advisory lock keeps duplicate workers from publishing the same result.
    with connect() as db:
        if not db.execute("SELECT pg_try_advisory_lock(861913, 21)").fetchone()[0]:
            return False
        if create_latest_details(db):
            return True
        row = next_semantic_observation(db, dataset)
        if not row:
            return False
        db.commit()
        try:
            with db.transaction():
                semantic_step(db, row, info_key, analysis_key)
        except campus_intake.WallWorkflowError as exc:
            logger.warning("校园墙快照=%s 阶段=%s 原因=%s 运行编号=%s",
                           row["id"], exc.phase, exc.category, exc.run_id)
            record_failure(db, row, exc.category, exc.phase, exc.run_id)
        except ValueError:
            logger.warning("校园墙本地数据校验失败，快照=%s", row["id"])
            record_failure(db, row, "format", "local", None)
        return True


def configuration():
    keys = (os.getenv("DIFY_WALL_INFO_KEY"), os.getenv("DIFY_WALL_ANALYSIS_KEY"))
    if not os.getenv("DIFY_CHAT_BASE_URL") or not all(keys):
        return None
    knowledge = campus_dify.configuration()
    return (*keys, knowledge.dataset_for("校园热点")) if knowledge and knowledge.manages("校园热点") else None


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
            SELECT id,run_id,observed_at,result,failed,catalog_id,entries,raw_entries IS NOT NULL AS has_content,
                   index_wait_until,index_timed_out_at,index_admitted_at,analysis_error,attempts,next_attempt
            FROM campus_wall_observations WHERE scope=%s AND board=%s AND status='complete'
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (scope, board)).fetchone()
        published = cur.execute("""
            SELECT id,run_id,observed_at,info,result,published_at,catalog_id,sample_limit
            FROM campus_wall_observations WHERE scope=%s AND board=%s AND result IS NOT NULL
              AND info->'facts' IS NOT NULL AND info->'information'->'topics' IS NOT NULL
              AND result->>'run_id' IS DISTINCT FROM 'simulated-local'
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (scope, board)).fetchone()
    status = latest["status"] if latest else "missing"
    index_wait = None
    if complete:
        if not complete["entries"]:
            status = "empty"
        elif complete["result"]:
            status = "published"
        else:
            if not complete["has_content"]:
                status = "needs_collection"
            elif complete["failed"]:
                status = "analysis_failed"
            elif complete["index_timed_out_at"]:
                status = "index_timeout"
                index_wait = {"runId": complete["run_id"], "deadline": complete["index_wait_until"]}
            elif not (config := configuration()):
                status = "unconfigured"
            elif complete["catalog_id"] and not complete["index_admitted_at"] and not db.execute("""
                SELECT 1 FROM campus_dify_index WHERE version_id=%s AND dataset_id=%s AND ready
            """, (complete["catalog_id"], config[2])).fetchone():
                status = "indexing"
                index_wait = {"runId": complete["run_id"], "deadline": complete["index_wait_until"]}
            else:
                status = "analyzing"
    response = {"status": status, "latestObservation": latest, "indexWait": index_wait, "data": None}
    if complete and (status == "analysis_failed" or (status == "analyzing" and complete["analysis_error"])):
        error = complete["analysis_error"] or {}
        response["analysisRetry"] = {
            "runId": complete["run_id"], "attempts": complete["attempts"],
            "phase": PHASE_NAMES.get(error.get("phase"), "研判处理"),
            "reason": ERROR_MESSAGES.get(error.get("category"), "此前研判失败"),
            "nextAttempt": None if complete["failed"] else complete["next_attempt"],
        }
    if not published:
        return response
    # Bucket by extraction time in Beijing. Never add together repeated captures.
    weekly = board == "week"
    step = timedelta(days=7 if weekly else 1)
    last = published["observed_at"].astimezone(CLOCK).date()
    if weekly:
        last -= timedelta(days=last.weekday())
    first = last - step * (3 if weekly else 4)
    with db.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""
            SELECT DISTINCT ON (bucket) date_trunc(%s, observed_at AT TIME ZONE 'Asia/Shanghai')::date AS bucket,
                   id,run_id,observed_at,info,result,published_at,catalog_id,sample_limit
            FROM campus_wall_observations
            WHERE scope=%s AND board=%s AND result IS NOT NULL
              AND info->'facts' IS NOT NULL AND info->'information'->'topics' IS NOT NULL
              AND result->>'run_id' IS DISTINCT FROM 'simulated-local'
              AND observed_at >= %s AND (observed_at,id) <= (%s,%s)
            ORDER BY bucket, observed_at DESC,id DESC
        """, ("week" if weekly else "day", scope, board, datetime.combine(first, datetime.min.time(), CLOCK),
              published["observed_at"], published["id"])).fetchall()
    by_date = {row["bucket"]: row for row in rows}
    response["periods"] = []
    for index in range(4 if weekly else 5):
        day = first + step * index
        row = by_date.get(day)
        reason = ""
        if not row:
            reason = "未发布"
        elif (row["sample_limit"] != published["sample_limit"]
              or row["info"]["facts"].get("threshold", MIN_EVENTS) != published["info"]["facts"].get("threshold", MIN_EVENTS)
              or ("classified_count" in row["info"]["facts"]) != ("classified_count" in published["info"]["facts"])):
            reason = "口径不同"
        response["periods"].append({
            "start": day.isoformat(), "reason": reason,
            "data": None if reason else snapshot_data(row, scope, board, ""),
        })
    response["data"] = snapshot_data(published, scope, board, topic)
    return response


def snapshot_data(published, scope, board, topic):
    fixed = published["info"]["facts"]
    paragraphs = published["result"]
    order = published["info"]["information"]["topics"]
    picked = topic if topic in order else (order[0] if order else "")
    points = fixed["points"]
    labels = [datetime.fromisoformat(p["at"]).astimezone(CLOCK).strftime("%m-%d %H:%M") for p in points]
    def color(name):
        return COLORS[int(sha256(name.encode()).hexdigest()[:8], 16) % len(COLORS)]
    evidence = [
        {"id": str(point["id"]), "time": point["at"], "board": BOARDS[board],
         "display": (f"议题最佳名次 {point['ranks'][picked]} · 去重条目 {point['counts'][picked]}"
                     if point["ranks"].get(picked) is not None else
                     "未达到展示门槛或未上榜" if point["comparable"] else "本次观测不可比")}
        for point in points if picked
    ]
    notice = f"采集 {fixed['sample_count']} 条，采集上限 {fixed['limit']} 条。"
    if "classified_count" in fixed:
        notice += f" 其中 {fixed['classified_count']} 条可用于议题识别。"
    prior = next((point for point in reversed(points) if point["id"] != published["id"]
                  and point["comparable"]), None)
    return {
        "observations": [{key: point[key] for key in ("id", "at", "comparable", "counts", "ranks")}
                         for point in points],
        "threshold": fixed.get("threshold", MIN_EVENTS),
        "previousAt": prior["at"] if prior else None,
        "analysisByTopic": {name: paragraphs["details"].get(name, "") for name in order},
        "previousCounts": {name: prior["counts"].get(name) if prior else None for name in order},
        "scope": scope, "notice": notice,
        "boards": [{"id": key, "label": label} for key, label in BOARDS.items()],
        "topics": [{"id": name, "label": name} for name in order], "labels": labels,
        "trend": [{"label": name, "color": color(name), "values": [point["counts"].get(name) for point in points]}
                  for name in order if not topic or topic == name],
        "keywords": [{"label": word["label"], "topicId": word["topic"], "weight": min(5, 1 + word["count"] // 10),
                      "tone": COLORS.index(color(word["topic"])) % 4} for word in fixed["keywords"]],
        "composition": [{"id": name, "label": name, "color": color(name), "count": fixed["topics"][name]}
                        for name in order if not topic or topic == name],
        "summary": paragraphs["summary"],
        "detail": {"topicId": picked, "title": picked or "暂无达到展示门槛的议题", "boardLabel": BOARDS[board],
                   "ranks": [{"label": picked, "color": color(picked),
                              "values": [p["ranks"].get(picked) for p in points]}] if picked else [],
                   "evidence": evidence, "analysis": paragraphs["details"].get(picked, "")},
        "resultId": published["id"], "updatedAt": published["published_at"], "catalogId": published["catalog_id"],
        "observedAt": published["observed_at"], "sourceRunId": published["run_id"],
        "method": "semantic" if "classified_count" in fixed else "legacy",
        "sourceObservations": [point["id"] for point in points],
    }
