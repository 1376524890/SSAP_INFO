"""Suggested questions for the two chat pages, written from the latest campus-wall snapshot.

The welcome cards of the student and teacher chat used to carry fixed example questions
(「我的成长画像」「议题事件数是怎么算出来的？」). They now follow the campus wall: when a new
snapshot is published, the 热点选题 Agent reads the same evidence the teacher dashboard shows —
each visible topic's finding, the posts behind it — and writes the questions a student or a
teacher would actually ask about *those* events, down to the concrete matter (「英语期末试题是
出自教材还是视听说教材？」), never a broad theme (「学业压力」).

The Agent proposes; the platform verifies: every question must cite a rank that exists in the
snapshot, name a topic the platform computed, carry no digits, contacts or identity hints,
and fit one line. What passes is stored per board and audience and served to the chat pages
until the next snapshot replaces it.
"""
import asyncio
import json
import logging
import os

from psycopg import OperationalError
from psycopg.rows import dict_row

import campus.intake as campus_intake
import campus.operations as campus_operations
import campus.wall_details as details
import campus.wall_pipeline as wall
import campus.wall_semantics as semantic
from identity import connect

logger = logging.getLogger(__name__)
# The wall pipeline holds (861913, 21); this job takes its own key of the same family so the
# two never block each other.
LOCK = (861913, 77)
AUDIENCES = ("student", "teacher")
PER_AUDIENCE = 4
MIN_QUESTION, MAX_QUESTION = 6, 40
MAX_POSTS_PER_TOPIC = 8
EXCERPT = 160
# One Agent run carries one topic. The Agent node took a 2k-char topic in 4.6 s and stalled on the
# whole snapshot (12k+ chars, no model call at all); this keeps every run well inside what worked.
SLICE_CHARS = 2400
# How long a stored set may be served when the collector is quiet. The next published snapshot
# replaces it anyway; this only bounds how old a page may look.
KEEP_DAYS = 14
BACKOFF = "1 hour"


def configured():
    return bool(os.getenv("DIFY_QUESTION_SUGGESTIONS_KEY") and os.getenv("DIFY_CHAT_BASE_URL"))


# ---------------------------------------------------------------------------
# What the Agent reads
# ---------------------------------------------------------------------------

def material(row):
    """The evidence of one published snapshot as the dashboard shows it, without identities.

    Per visible topic: its finding (证据归纳), and the posts behind it with rank, summary and
    engagement. Posts go through the same cleaning rule as the teacher library volumes, and only
    the opening of each is given: the Agent writes a question, not a digest. The topic's 研判
    paragraph is left out on purpose — it restates the finding and, with the posts, made the
    Agent's input several times the size the Agent node accepts (2026-12-22: 12k–35k chars
    stalled with no model call; the same Agent answered a 2k-char topic in 4.6 s).
    """
    state = row["semantic_state"]
    tags = semantic.resolved_tags(state)
    entries = {entry["rank"]: entry for entry in row["raw_entries"]}
    findings = state.get("findings", {})
    topics = []
    for topic, count in semantic.visible_topics(tags).items():
        picked = sorted((tag for tag in tags if tag["topic"] == topic), key=lambda tag: tag["rank"])[:MAX_POSTS_PER_TOPIC]
        topics.append({
            "topic": topic, "count": count,
            "finding": details.clean(findings.get(topic, {}).get("text", "")),
            "keywords": [details.clean(word) for word in picked[0]["keywords"]] if picked else [],
            "posts": [{
                "rank": tag["rank"], "summary": details.clean(tag["summary"]),
                "excerpt": details.clean(entries[tag["rank"]]["content"])[:EXCERPT],
                "heat": sum(entries[tag["rank"]].get(key) or 0 for key in
                            ("view_count", "like_count", "comment_count", "interaction_count")),
            } for tag in picked],
        })
    observed = row["observed_at"].astimezone(wall.CLOCK)
    return {"board": row["board"], "board_label": wall.BOARDS[row["board"]], "snapshot": row["id"],
            "observed_on": observed.strftime("%Y-%m-%d"), "sample_count": len(row["raw_entries"]),
            "topics": topics}


def slices(evidence, limit=SLICE_CHARS):
    """One payload per topic, each under the Agent node's input budget, in the order the Agent
    should meet them (hottest first). A topic that alone exceeds the budget loses its excerpts
    first and then its posts until it fits; a topic that still does not fit is left out."""
    head = {key: evidence[key] for key in ("board", "board_label", "snapshot", "observed_on")}
    head["topics_on_board"] = [topic["topic"] for topic in evidence["topics"]]
    result = []
    for topic in sorted(evidence["topics"], key=lambda item: -item["count"]):
        item = dict(topic)
        while len(json.dumps(dict(head, topic=item), ensure_ascii=False)) > limit and item["posts"]:
            if any(post["excerpt"] for post in item["posts"]):
                for post in item["posts"]:
                    post["excerpt"] = ""
            else:
                item["posts"] = item["posts"][:-1]
        if item["posts"] and len(json.dumps(dict(head, topic=item), ensure_ascii=False)) <= limit:
            result.append(dict(head, topic=item))
    return result


def due(db):
    """The newest published snapshot of a board whose stored set is older than the snapshot.

    One row per call, both boards considered, as a dict row (the caller indexes it by name); a set
    is current for a snapshot when at least one audience was written after the snapshot was
    published. A snapshot whose run failed is held back through ``next_attempt`` so it is not
    retried every few seconds.
    """
    with db.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (board) id FROM campus_wall_observations
                WHERE scope=%s AND result IS NOT NULL AND raw_entries IS NOT NULL
                  AND info->'facts' ? 'topics'
                  AND result->>'run_id' IS DISTINCT FROM 'simulated-local'
                ORDER BY board, observed_at DESC, id DESC
            )
            SELECT w.* FROM latest JOIN campus_wall_observations w USING(id)
            WHERE w.next_attempt<=now() AND NOT EXISTS (
                SELECT 1 FROM campus_question_suggestions s
                WHERE s.observation_id=w.id AND s.created_at>=w.published_at)
            ORDER BY w.board LIMIT 1
        """, (wall.SCHOOL,)).fetchone()
    return row


# ---------------------------------------------------------------------------
# What the platform accepts back
# ---------------------------------------------------------------------------

def validated(proposal, evidence):
    """Keep only what the snapshot supports: real ranks, real topics, clean bounded one-liners.

    A question must cite one of its topic's own ranks; it carries no digits (counts, dates and
    prices read as facts the platform did not check), nothing the wall's redaction rule would
    mask (contacts, accounts, identity hints: ``details.clean`` puts 「（已脱敏）」 where it found
    one — it also normalises punctuation, so the marker is what is checked, not equality), and
    exactly one line ending in a question mark.
    """
    if not isinstance(proposal, dict) or not isinstance(proposal.get("questions"), list):
        raise ValueError("热点选题 Agent 未返回问题列表")
    ranks = {topic["topic"]: {post["rank"] for post in topic["posts"]} for topic in evidence["topics"]}
    kept, seen = [], set()
    for item in proposal["questions"]:
        if not isinstance(item, dict):
            continue
        audience, topic, rank = item.get("audience"), item.get("topic"), item.get("rank")
        if audience not in AUDIENCES or topic not in ranks or type(rank) is not int or rank not in ranks[topic]:
            continue
        question = item.get("question")
        if not isinstance(question, str):
            continue
        text = " ".join(question.split())
        if not MIN_QUESTION <= len(text) <= MAX_QUESTION or any(c.isdecimal() for c in text):
            continue
        if not text.isprintable() or details.MASK in details.clean(text):
            continue
        text = text.rstrip("？?") + "？"
        if text.casefold() in seen:
            continue
        seen.add(text.casefold())
        kept.append({"audience": audience, "topic": topic, "rank": rank, "question": text})
    return kept


def store(db, row, questions, run_id):
    """Both audiences' sets for this board in one write; the previous snapshot's set goes."""
    db.execute("DELETE FROM campus_question_suggestions WHERE board=%s", (row["board"],))
    for item in questions:
        db.execute("""
            INSERT INTO campus_question_suggestions(board,observation_id,audience,topic,rank,question,run_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (row["board"], row["id"], item["audience"], item["topic"], item["rank"], item["question"], run_id))
    campus_operations.audit(db, "wall-questions", f"{row['board']}:{row['id']}", f"run:{run_id}")


def current(db, audience, board="today"):
    """The newest stored set for this audience on this board, newest first, or an empty list."""
    rows = db.execute("""
        SELECT question, topic FROM campus_question_suggestions
        WHERE audience=%s AND board=%s AND created_at >= now() - %s::interval
        ORDER BY id DESC LIMIT %s
    """, (audience, board, f"{KEEP_DAYS} days", PER_AUDIENCE)).fetchall()
    return [{"question": row[0], "topic": row[1]} for row in rows]


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def generate(db, row):
    """One Agent run per topic: the evidence is sliced small enough for the Agent node, the
    proposals are merged and checked against the whole snapshot. A topic whose run fails is
    skipped (logged) rather than failing the set — the other topics' questions still serve."""
    evidence = material(row)
    if not evidence["topics"]:
        store(db, row, [], "")
        return []
    proposals, run_ids, failed = [], [], 0
    for piece in slices(evidence):
        try:
            proposal, run_id = ask(piece)
        except campus_intake.WallWorkflowError as exc:
            logger.warning("热点选题失败 快照=%s 议题=%s 原因=%s 运行编号=%s",
                           row["id"], piece["topic"]["topic"], exc.category, exc.run_id)
            if exc.category == "credentials":
                raise
            failed += 1
            continue
        run_ids.append(run_id)
        proposals.extend(proposal.get("questions") or [] if isinstance(proposal, dict) else [])
    if failed and not run_ids:
        raise campus_intake.WallWorkflowError("workflow", "")
    questions = validated({"questions": proposals}, evidence)
    store(db, row, questions, ",".join(run_ids))
    return questions


def ask(piece):
    """One workflow run for one topic's evidence; errors leave as WallWorkflowError with the phase set."""
    try:
        return campus_intake.run_workflow(
            {"phase": "questions", **piece}, api_key=os.environ["DIFY_QUESTION_SUGGESTIONS_KEY"], wall=True)
    except campus_intake.WallWorkflowError as exc:
        exc.phase = "questions"
        raise
    except (campus_intake.IntakeTimedOut, campus_intake.IntakeUnavailable, ValueError, TypeError,
            AttributeError) as exc:
        error = campus_intake.WallWorkflowError(
            "timeout" if isinstance(exc, campus_intake.IntakeTimedOut) else
            "format" if isinstance(exc, (ValueError, TypeError, AttributeError)) else "workflow",
            getattr(exc, "run_id", ""))
        error.phase = "questions"
        raise error from exc


def refresh():
    """Write the sets of the snapshots that are due; returns how many snapshots were handled."""
    if not configured():
        return 0
    with connect() as db:
        if not db.execute("SELECT pg_try_advisory_lock(%s, %s)", LOCK).fetchone()[0]:
            return 0
        try:
            written = 0
            while row := due(db):
                db.commit()
                try:
                    with db.transaction():
                        generate(db, row)
                except campus_intake.WallWorkflowError as exc:
                    logger.warning("热点选题失败 快照=%s 原因=%s 运行编号=%s", row["id"], exc.category, exc.run_id)
                    hold_back(db, row["id"])
                except ValueError:
                    logger.warning("热点选题本地校验失败，快照=%s", row["id"])
                    hold_back(db, row["id"])
                else:
                    written += 1
            return written
        finally:
            db.execute("SELECT pg_advisory_unlock(%s, %s)", LOCK)


def hold_back(db, observation_id):
    """A snapshot whose run failed waits before it is tried again; the last good set stays served."""
    with db.transaction():
        db.execute("UPDATE campus_wall_observations SET next_attempt=now()+%s::interval WHERE id=%s",
                   (BACKOFF, observation_id))


async def run(stopped):
    """In the background: a newly published snapshot is read within seconds; otherwise sweep."""
    while not stopped.is_set():
        try:
            worked = await asyncio.to_thread(refresh)
        except OperationalError:
            logger.exception("热点选题暂时无法连接数据库")
            worked = 0
        try:
            await asyncio.wait_for(stopped.wait(), timeout=5 if worked else 120)
        except TimeoutError:
            continue
