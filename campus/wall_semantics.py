"""Validate semantic workflow outputs and build evidence batches from captured posts."""
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# Display threshold for campus wall boards (separate from department weekly stats MIN_EVENTS=10)
# so 150-post snapshots consistently surface 6-8 substantive topics.
MIN_EVENTS = 6
MAX_TOPICS = 8
MAX_POSTS = 8
MAX_HISTORY_RANKS = 12
MAX_EVIDENCE_TEXT = 12000


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


TopicName = Annotated[str, Field(min_length=2, max_length=24, pattern=r"^[\w ·、（）()\-]+$")]


class Tag(EvidenceModel):
    rank: int = Field(strict=True)
    topic: TopicName
    keywords: list[str] = Field(max_length=4)
    summary: str = Field(min_length=2, max_length=110)


class TopicMapping(EvidenceModel):
    source: TopicName
    topic: TopicName


class Finding(EvidenceModel):
    topic: str
    text: str = Field(min_length=4, max_length=160)
    ranks: list[int] = Field(min_length=1, max_length=MAX_POSTS)


def classify_posts(raw):
    """Select one review-free copy per stable ID from the captured archive."""
    seen = set()
    for entry in raw:
        if entry.get("needs_review") or entry.get("flags"):
            continue
        text = entry["content"].strip()
        if not text or entry["external_id"] in seen:
            continue
        seen.add(entry["external_id"])
        published_at = entry.get("published_at")
        yield {"rank": entry["rank"], "content": text[:MAX_EVIDENCE_TEXT],
               "excerpt": len(text) > MAX_EVIDENCE_TEXT,
               "day": published_at[:10] if published_at else entry.get("event_day"),
               "observed_counts": {name: entry.get(name) for name in
                                   ("view_count", "like_count", "comment_count", "interaction_count")}}


def batches(posts, limit=MAX_POSTS):
    batch, size = [], 0
    for post in posts:
        length = len(json.dumps(post, ensure_ascii=False))
        if batch and (len(batch) == limit or size + length > 16000):
            yield batch
            batch, size = [], 0
        batch.append(post)
        size += length
    if batch:
        yield batch


def classification_input(post):
    return {field: post[field] for field in ("rank", "content", "excerpt", "day")}


@lru_cache(maxsize=8)
def classification_namespace(service_url, api_key):
    root = Path(__file__).resolve().parents[1] / "dify"
    digest = sha256(json.dumps([service_url, api_key]).encode())
    for name in ("apps/wall-information.app.yaml", "deploy/manifest.yml"):
        digest.update(sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()


def classification_key(namespace, post, full_content):
    """The rank and engagement counters belong to the current observation."""
    payload = [namespace, post["day"], full_content.strip()]
    return sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def tags_from(output, posts):
    if not isinstance(output, dict) or not isinstance(output.get("posts"), list):
        raise ValueError("信息 Agent 未返回帖子结构")
    tags = [Tag.model_validate(item) for item in output["posts"]]
    expected = {post["rank"] for post in posts}
    if len(tags) != len(expected) or {tag.rank for tag in tags} != expected:
        raise ValueError("信息 Agent 未覆盖本批帖子")
    for tag in tags:
        tag.keywords = list(dict.fromkeys(word.strip() for word in tag.keywords))
        if any(not 2 <= len(word) <= 20 or not word.isprintable() for word in tag.keywords):
            raise ValueError("信息 Agent 关键词无效")
        if not tag.summary.isprintable():
            raise ValueError("信息 Agent 摘要无效")
    return [tag.model_dump() for tag in tags]


def taxonomy_from(output, names):
    if not isinstance(output, dict) or not isinstance(output.get("topics"), list):
        raise ValueError("信息 Agent 未返回议题归并")
    mappings = [TopicMapping.model_validate(item) for item in output["topics"]]
    if len(mappings) != len(names) or {item.source for item in mappings} != set(names):
        raise ValueError("信息 Agent 未覆盖全部待归并议题")
    return {item.source: item.topic for item in mappings}


def resolved_tags(state):
    mapping = state.get("taxonomy", {})
    return [dict(tag, topic=mapping.get(tag["topic"], tag["topic"])) for tag in state.get("tags", [])]


def visible_topics(tags):
    counts = Counter(tag["topic"] for tag in tags)
    return {topic: count for topic, count in counts.most_common(MAX_TOPICS) if count >= MIN_EVENTS}


def history_reference(findings, topics):
    """Build read-only historical context per topic for the next evidence batch."""
    return {
        topic: {
            "summary": findings[topic]["text"],
            "historical_ranks": list(findings[topic].get("ranks", []))[:MAX_HISTORY_RANKS],
        }
        for topic in sorted(topics) if topic in findings
    }


def merge_finding(previous, current):
    """Merge verified current-batch evidence ranks onto platform-owned cumulative state."""
    prior_ranks = (previous or {}).get("ranks", [])
    return {
        "topic": current["topic"],
        "text": current["text"],
        "ranks": sorted(set(prior_ranks) | set(current["ranks"])),
        "latest_batch_ranks": list(current["ranks"]),
    }


def findings_from(output, evidence, topics, previous=None):
    """Validate one evidence batch strictly against real posts in the current batch."""
    if not isinstance(output, dict) or not isinstance(output.get("findings"), list):
        raise ValueError("态势 Agent 未返回本批研判")
    findings = [Finding.model_validate(item) for item in output["findings"]]
    if len(findings) != len(topics) or {finding.topic for finding in findings} != topics:
        raise ValueError("态势 Agent 未覆盖本批展示议题")
    for finding in findings:
        ranks = {post["rank"] for post in evidence if post["topic"] == finding.topic}
        cited = set(finding.ranks)
        # Current-batch output may only cite posts present in the current batch for this topic;
        # historical ranks belong to history_reference and are accumulated by the platform.
        if not cited or cited - ranks or not finding.text.isprintable():
            raise ValueError("态势 Agent 引用不属于对应议题")
        finding.ranks = sorted(cited)
    return [finding.model_dump() for finding in findings]
